"""默认关闭的本机 LM Studio 非流式协议映射器（P4-C）。

边界与原则：
- 只实现 LM Studio（OpenAI 兼容）**非流式** ``POST /v1/chat/completions``；
  不做流式、不调用真实模型、不读取网络外任何主机；
- 复用 :class:`LoopbackHttpTransport` 的回环校验、禁重定向、无鉴权头、
  响应大小上限与可取消/线程生命周期机制，但重写其出站报文投影：
  **不发送内部测试信封**（batch/snapshot/note ID、materials、snapshot_items、
  outline_bindings、cancel_check、可信标题等）与任何鉴权/覆盖字段；
- 出站按 §4.2 最小化：只发送固定系统指令、变体枚举名、必要提纲段的
  role/text（控制字符清洗 + 长度上限）、顺序占位符 ``[Pn]`` 与来源占位
  ``[Sn]``；占位符到真实段落/来源定位的映射只存本次请求内存，不落日志/响应；
- 每个变体一次独立请求；任一变体拒答、超时、非法响应或来源占位非法时，
  整次 provider 生成抛固定错误（服务层整批 failed、零稿），不保留第一版；
- 模型输出按严格 JSON Schema 校验后，把 ``[Pn]`` 映射回稳定段落 ID，
  把 ``[Sn]`` 映射回服务端权威 citation（snapshot_id/note_id/note_version/
  char_start/char_end/quote/quote_hash/paragraph_id），再交给既有服务端
  Schema + 引用核对 + 双稿 savepoint 原子写入。
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
import socket
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlsplit

from src.services.personal_generation_provider import (
    GenerationModelProvider,
    ProviderError,
    ProviderResult,
    validate_token_usage,
)
from src.services.personal_local_model_adapter import (
    DEFAULT_LOCAL_MODEL,
    LoopbackHttpTransport,
    validate_loopback_endpoint,
)
from src.services.personal_memory_service import quote_hash as compute_quote_hash

LMSTUDIO_PROTOCOL_ID = "lms"
LMSTUDIO_CHAT_COMPLETIONS_PATH = "/v1/chat/completions"
LMSTUDIO_TEMPERATURE = 0.2
LMSTUDIO_SYSTEM_PROMPT = (
    "你是本地写作改写助手。只输出符合给定 JSON Schema 的结果；不要输出解释、引用或外部内容。"
)
LMSTUDIO_REVIEW_INSTRUCTION = (
    "要求：按提纲顺序输出全部段落，paragraph_id 使用对应 [Pn] 占位；"
    "只能引用该段提供的新源占位写入 source_refs；如措辞需要人工核对，"
    "将 review.status 标为 needs_verification。"
)

ALLOWED_WIRE_VARIANTS = frozenset({"original_voice", "literary_prose"})
ALLOWED_ROLES = frozenset({"heading", "paragraph", "quote"})
ALLOWED_PROVENANCE = frozenset(
    {"auto_heading", "auto_excerpt", "rewritten_pending_review", "user_stated"}
)
ALLOWED_REVIEW_STATUS = frozenset({"ok", "needs_verification", "insufficient_evidence"})
ALLOWED_MODEL_STATUS = frozenset({"ok", "refused"})
MAX_PARAGRAPHS = 100
MAX_PARAGRAPH_TEXT_CHARS = 12000
MAX_TOTAL_TEXT_CHARS = 48000
MAX_SOURCE_REFS = 16
_MAX_BASE_PID_RE = re.compile(r"^[A-Za-z0-9_-]{1,62}$")
_P_PLACEHOLDER_RE = re.compile(r"^\[P[0-9]{1,3}\]$")
_S_PLACEHOLDER_RE = re.compile(r"^\[S[0-9]{1,3}\]$")
MODEL_PLACEHOLDER_NAMES = frozenset({DEFAULT_LOCAL_MODEL})


def _invalid_request(message: str) -> ProviderError:
    return ProviderError("model_invalid_request", message, http_status=400)


def _invalid_response(message: str = "本地模型返回结构非法") -> ProviderError:
    return ProviderError("model_invalid_response", message, http_status=502)


def build_lmstudio_response_format_schema() -> Dict[str, Any]:
    """LM Studio structured output 的 JSON Schema（非空 properties，严格拒绝额外键）。"""

    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["status", "paragraphs"],
        "properties": {
            "status": {"type": "string", "enum": ["ok", "refused"]},
            "paragraphs": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "paragraph_id",
                        "role",
                        "text",
                        "provenance",
                        "source_refs",
                        "review",
                    ],
                    "properties": {
                        "paragraph_id": {
                            "type": "string",
                            "pattern": r"^\[P[0-9]{1,3}\]$",
                        },
                        "role": {
                            "type": "string",
                            "enum": ["heading", "paragraph", "quote"],
                        },
                        "text": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": MAX_PARAGRAPH_TEXT_CHARS,
                        },
                        "provenance": {
                            "type": "string",
                            "enum": [
                                "auto_heading",
                                "auto_excerpt",
                                "rewritten_pending_review",
                                "user_stated",
                            ],
                        },
                        "source_refs": {
                            "type": "array",
                            "uniqueItems": True,
                            "maxItems": MAX_SOURCE_REFS,
                            "items": {
                                "type": "string",
                                "pattern": r"^\[S[0-9]{1,3}\]$",
                            },
                        },
                        "review": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["status", "reason"],
                            "properties": {
                                "status": {
                                    "type": "string",
                                    "enum": [
                                        "ok",
                                        "needs_verification",
                                        "insufficient_evidence",
                                    ],
                                },
                                "reason": {
                                    "anyOf": [
                                        {"type": "string", "maxLength": 200},
                                        {"type": "null"},
                                    ]
                                },
                            },
                        },
                    },
                },
            },
        },
    }


def _sanitize_wire_text(raw: Any, *, label: str) -> str:
    if not isinstance(raw, str):
        raise _invalid_request(f"提纲字段 {label} 必须是字符串")
    cleaned_chars: List[str] = []
    for ch in raw.replace("\r\n", "\n").replace("\r", "\n"):
        code = ord(ch)
        if ch in ("\n", "\t"):
            cleaned_chars.append(ch)
        elif code < 32 or code == 127:
            continue
        else:
            cleaned_chars.append(ch)
    cleaned = "".join(cleaned_chars)
    if len(cleaned) > MAX_PARAGRAPH_TEXT_CHARS:
        raise _invalid_request("提纲段落文本超出请求长度上限，未发起模型调用")
    return cleaned


@dataclass
class _OutlinePlaceholder:
    placeholder: str
    internal_pid: str
    role: str
    text: str
    source_placeholders: List[str] = field(default_factory=list)


@dataclass
class _SourcePlaceholder:
    placeholder: str
    paragraph_placeholder: str
    citation: Dict[str, Any]


@dataclass
class _WireProjection:
    paragraphs: List[_OutlinePlaceholder]
    sources: Dict[str, _SourcePlaceholder]

    @property
    def paragraph_by_placeholder(self) -> Dict[str, _OutlinePlaceholder]:
        return {item.placeholder: item for item in self.paragraphs}


def _resolve_source_citations(
    request: Dict[str, Any],
    outline_entry: _OutlinePlaceholder,
    base_pid: str,
    materials_by_key: Dict[tuple, Dict[str, Any]],
    bindings: Dict[str, Any],
    sources: Dict[str, _SourcePlaceholder],
    next_source_index: List[int],
) -> None:
    locators = bindings.get(base_pid)
    if not isinstance(locators, list):
        return
    seen: set = set()
    for locator in locators:
        if not isinstance(locator, dict):
            continue
        note_id = locator.get("note_id")
        if not isinstance(note_id, str) or not note_id:
            continue
        try:
            note_version = int(locator.get("note_version"))
            start = int(locator.get("char_start"))
            end = int(locator.get("char_end"))
        except (TypeError, ValueError):
            continue
        material = materials_by_key.get((note_id, note_version))
        if not isinstance(material, dict):
            continue
        note_text = material.get("note_text")
        if not isinstance(note_text, str) or not (0 <= start < end <= len(note_text)):
            continue
        quote = note_text[start:end]
        if not quote:
            continue
        snapshot_id = material.get("snapshot_id") or request.get("snapshot_id")
        if not isinstance(snapshot_id, str) or not snapshot_id:
            continue
        member_pid = None
        for member in material.get("paragraphs") or []:
            if not isinstance(member, dict):
                continue
            try:
                m_start = int(member.get("char_start"))
                m_end = int(member.get("char_end"))
            except (TypeError, ValueError):
                continue
            if m_start <= start and end <= m_end:
                candidate_pid = member.get("paragraph_id")
                if isinstance(candidate_pid, str) and candidate_pid:
                    member_pid = candidate_pid
                break
        citation: Dict[str, Any] = {
            "snapshot_id": snapshot_id,
            "note_id": note_id,
            "note_version": note_version,
            "char_start": start,
            "char_end": end,
            "quote": quote,
            "quote_hash": compute_quote_hash(quote),
        }
        if member_pid is not None:
            citation["paragraph_id"] = member_pid
        dedupe_key = (
            note_id,
            note_version,
            start,
            end,
            citation["quote_hash"],
        )
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        placeholder = f"[S{next_source_index[0]}]"
        next_source_index[0] += 1
        sources[placeholder] = _SourcePlaceholder(
            placeholder=placeholder,
            paragraph_placeholder=outline_entry.placeholder,
            citation=citation,
        )
        outline_entry.source_placeholders.append(placeholder)


def build_wire_projection(request: Dict[str, Any]) -> _WireProjection:
    """把服务端内部请求投影成最小占位结构（不序列化，不含身份/来源定位 ID）。"""

    if not isinstance(request, dict):
        raise _invalid_request("生成请求必须是对象")
    outline_paragraphs = request.get("outline_paragraphs")
    if not isinstance(outline_paragraphs, list):
        outline = request.get("outline")
        outline_paragraphs = (
            outline.get("paragraphs") if isinstance(outline, dict) else None
        )
    if not isinstance(outline_paragraphs, list) or not outline_paragraphs:
        raise _invalid_request("生成请求缺少提纲段落，未发起模型调用")
    if len(outline_paragraphs) > MAX_PARAGRAPHS:
        raise _invalid_request("提纲段落数超出请求上限，未发起模型调用")

    materials_by_key: Dict[tuple, Dict[str, Any]] = {}
    for material in request.get("materials") or []:
        if not isinstance(material, dict):
            continue
        note_id = material.get("note_id")
        if not isinstance(note_id, str) or not note_id:
            continue
        try:
            version = int(material.get("note_version"))
        except (TypeError, ValueError):
            continue
        materials_by_key[(note_id, version)] = material
    bindings_raw = request.get("outline_bindings")
    bindings = bindings_raw if isinstance(bindings_raw, dict) else {}

    paragraphs: List[_OutlinePlaceholder] = []
    sources: Dict[str, _SourcePlaceholder] = {}
    used_base_ids: set = set()
    total_chars = 0
    next_source_index = [1]
    for index, op in enumerate(outline_paragraphs):
        if not isinstance(op, dict):
            raise _invalid_request("提纲段落结构非法，未发起模型调用")
        role = op.get("role")
        if not isinstance(role, str) or role not in ALLOWED_ROLES:
            raise _invalid_request("提纲段落角色非法，未发起模型调用")
        raw_base_pid = op.get("paragraph_id")
        base_pid = (
            str(raw_base_pid) if isinstance(raw_base_pid, str) and raw_base_pid else f"o{index + 1}"
        )
        if not _MAX_BASE_PID_RE.fullmatch(base_pid) or base_pid in used_base_ids:
            raise _invalid_request("提纲段落标识非法或重复，未发起模型调用")
        used_base_ids.add(base_pid)
        text = _sanitize_wire_text(op.get("text"), label="text")
        total_chars += len(text)
        if total_chars > MAX_TOTAL_TEXT_CHARS:
            raise _invalid_request("提纲文本总量超出请求上限，未发起模型调用")
        entry = _OutlinePlaceholder(
            placeholder=f"[P{index + 1}]",
            internal_pid=f"p-{base_pid}",
            role=role,
            text=text,
        )
        _resolve_source_citations(
            request,
            entry,
            base_pid,
            materials_by_key,
            bindings,
            sources,
            next_source_index,
        )
        paragraphs.append(entry)
    return _WireProjection(paragraphs=paragraphs, sources=sources)


def _build_user_prompt(projection: _WireProjection, *, variant: str) -> str:
    if variant not in ALLOWED_WIRE_VARIANTS:
        raise _invalid_request("生成变体非法，未发起模型调用")
    lines = [
        "任务：按提纲改写指定段落，只输出符合 JSON Schema 的 JSON。",
        f"变体：{variant}",
        "提纲：",
    ]
    for item in projection.paragraphs:
        lines.append(f"{item.placeholder} {item.role}: {item.text}")
        if item.source_placeholders:
            # 只给一次性顺序占位符；真实 note/version/range/hash 服务端内存映射。
            lines.append(f"  来源占位: {', '.join(item.source_placeholders)}")
    lines.append(LMSTUDIO_REVIEW_INSTRUCTION)
    return "\n".join(lines)


def build_lmstudio_wire_payload(
    projection: _WireProjection,
    *,
    variant: str,
    model: str,
) -> Dict[str, Any]:
    """构造严格最小的 LM Studio 非流式 wire body（顶层键固定 5 个）。"""

    model_name = str(model or "").strip()
    if not model_name or model_name in MODEL_PLACEHOLDER_NAMES:
        raise _invalid_request("LM Studio 协议需要显式配置模型名，未发起模型调用")
    schema = build_lmstudio_response_format_schema()
    return {
        "model": model_name,
        "stream": False,
        "temperature": LMSTUDIO_TEMPERATURE,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "writing_variant",
                "strict": True,
                "schema": schema,
            },
        },
        "messages": [
            {"role": "system", "content": LMSTUDIO_SYSTEM_PROMPT},
            {"role": "user", "content": _build_user_prompt(projection, variant=variant)},
        ],
    }


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_model_json_payload(payload: Any) -> Dict[str, Any]:
    """校验模型 content 解析后的 JSON 是否符合 LM Studio 输出 Schema。"""

    if not isinstance(payload, dict):
        raise _invalid_response("模型输出 JSON 顶层必须是对象")
    if set(payload.keys()) != {"status", "paragraphs"}:
        raise _invalid_response("模型输出包含缺失字段或额外字段")
    status = payload.get("status")
    if not isinstance(status, str) or status not in ALLOWED_MODEL_STATUS:
        raise _invalid_response("模型输出 status 非法")
    paragraphs = payload.get("paragraphs")
    if not isinstance(paragraphs, list):
        raise _invalid_response("模型输出 paragraphs 必须是数组")
    for para in paragraphs:
        if not isinstance(para, dict):
            raise _invalid_response("模型输出段落必须是对象")
        if set(para.keys()) != {
            "paragraph_id",
            "role",
            "text",
            "provenance",
            "source_refs",
            "review",
        }:
            raise _invalid_response("模型输出段落包含缺失字段或额外字段")
        pid = para.get("paragraph_id")
        if not isinstance(pid, str) or not _P_PLACEHOLDER_RE.fullmatch(pid):
            raise _invalid_response("模型输出 paragraph_id 必须是 [Pn] 占位符")
        role = para.get("role")
        if not isinstance(role, str) or role not in ALLOWED_ROLES:
            raise _invalid_response("模型输出 role 非法")
        text = para.get("text")
        if (
            not isinstance(text, str)
            or not text
            or len(text) > MAX_PARAGRAPH_TEXT_CHARS
        ):
            raise _invalid_response("模型输出 text 非法")
        provenance = para.get("provenance")
        if not isinstance(provenance, str) or provenance not in ALLOWED_PROVENANCE:
            raise _invalid_response("模型输出 provenance 非法")
        refs = para.get("source_refs")
        if not isinstance(refs, list) or len(refs) > MAX_SOURCE_REFS:
            raise _invalid_response("模型输出 source_refs 非法")
        seen_refs: set = set()
        for ref in refs:
            if (
                not isinstance(ref, str)
                or not _S_PLACEHOLDER_RE.fullmatch(ref)
                or ref in seen_refs
            ):
                raise _invalid_response("模型输出 source_refs 项非法或重复")
            seen_refs.add(ref)
        review = para.get("review")
        if not isinstance(review, dict) or set(review.keys()) != {"status", "reason"}:
            raise _invalid_response("模型输出 review 非法")
        review_status = review.get("status")
        if not isinstance(review_status, str) or review_status not in ALLOWED_REVIEW_STATUS:
            raise _invalid_response("模型输出 review.status 非法")
        reason = review.get("reason")
        if reason is not None and (not isinstance(reason, str) or len(reason) > 200):
            raise _invalid_response("模型输出 review.reason 非法")
    return payload


def _extract_usage(raw: Dict[str, Any]) -> Dict[str, int]:
    usage = raw.get("usage")
    if usage is None:
        return {}
    if not isinstance(usage, dict):
        raise _invalid_response("模型响应 usage 结构非法")
    selected: Dict[str, Any] = {}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        if key in usage:
            selected[key] = usage[key]
    if not selected:
        return {}
    try:
        return validate_token_usage(selected)
    except ProviderError as exc:
        raise _invalid_response(str(exc)) from exc


def _normalize_paragraphs(
    payload: Dict[str, Any],
    projection: _WireProjection,
    *,
    trusted_title: str,
) -> Dict[str, Any]:
    projection_by_ph = projection.paragraph_by_placeholder
    expected_order = [item.placeholder for item in projection.paragraphs]
    actual_order = [
        para.get("paragraph_id") if isinstance(para, dict) else None
        for para in payload["paragraphs"]
    ]
    if actual_order != expected_order:
        raise _invalid_response("模型输出段落顺序或数量与提纲不一致")
    seen_pids: set = set()
    paragraphs_out: List[Dict[str, Any]] = []
    for para in payload["paragraphs"]:
        placeholder = para["paragraph_id"]
        info = projection_by_ph.get(placeholder)
        if info is None:
            raise _invalid_response("模型输出包含未知段落占位符")
        if placeholder in seen_pids:
            raise _invalid_response("模型输出段落占位符重复")
        if para["role"] != info.role:
            raise _invalid_response("模型输出段落角色与提纲不一致")
        seen_pids.add(placeholder)
        citations: List[Dict[str, Any]] = []
        for ref in para["source_refs"]:
            source = projection.sources.get(ref)
            if source is None or source.paragraph_placeholder != placeholder:
                raise _invalid_response("模型输出包含未知或跨段来源占位符")
            citations.append(copy.deepcopy(source.citation))
        paragraphs_out.append(
            {
                "paragraph_id": info.internal_pid,
                "role": para["role"],
                "text": para["text"],
                "provenance": para["provenance"],
                "citations": citations,
                "review": {
                    "status": para["review"]["status"],
                    "reason": para["review"]["reason"],
                },
            }
        )
    if seen_pids != set(projection_by_ph.keys()):
        raise _invalid_response("模型输出未完整覆盖提纲段落")
    title = str(trusted_title or "自动生成草稿")[:200]
    return {
        "title": title,
        "status": "ok",
        "warnings": [],
        "missing_points": [],
        "paragraphs": paragraphs_out,
    }


def parse_lmstudio_response(
    raw: Any,
    projection: _WireProjection,
    *,
    trusted_title: str,
) -> tuple[str, Optional[Dict[str, Any]], Dict[str, int]]:
    """解析 OpenAI 兼容非流式响应，返回 (kind, variant_output, usage)。

    kind 为 ``ok`` / ``refused`` / ``partial``；异常均映射固定错误码 502。
    """

    if not isinstance(raw, dict):
        raise _invalid_response("本地模型 HTTP 响应结构非法")
    usage = _extract_usage(raw)
    choices = raw.get("choices")
    if not isinstance(choices, list) or len(choices) != 1:
        raise _invalid_response("模型响应必须恰好包含一个 choice")
    choice = choices[0]
    if not isinstance(choice, dict):
        raise _invalid_response("模型响应 choice 结构非法")
    if "index" in choice and (
        not _is_strict_int(choice.get("index")) or choice.get("index") != 0
    ):
        raise _invalid_response("模型响应 choice.index 非法")
    finish_reason = choice.get("finish_reason")
    if not isinstance(finish_reason, str):
        raise _invalid_response("模型响应缺少合法 finish_reason")
    message = choice.get("message")
    if not isinstance(message, dict):
        raise _invalid_response("模型响应缺少 message")
    if message.get("role") != "assistant":
        raise _invalid_response("模型响应 message.role 必须为 assistant")
    if message.get("tool_calls") not in (None, []) or message.get("function_call"):
        raise _invalid_response("模型响应不得包含工具调用")
    refusal = message.get("refusal")
    if refusal is not None:
        if not isinstance(refusal, str):
            raise _invalid_response("模型响应 message.refusal 非法")
        if refusal.strip():
            # 明示拒答优先于 content；即使同时带完整 JSON 也不得视为成功。
            return "refused", None, usage
    if finish_reason == "length":
        return "partial", None, usage
    if finish_reason == "content_filter":
        return "refused", None, usage
    if finish_reason != "stop":
        raise _invalid_response("模型响应 finish_reason 非正常结束")
    content = message.get("content")
    if content is None or (isinstance(content, str) and not content.strip()):
        return "refused", None, usage
    if not isinstance(content, str):
        raise _invalid_response("模型响应 content 必须是字符串")
    try:
        parsed_content = json.loads(content)
    except (ValueError, UnicodeDecodeError) as exc:
        raise _invalid_response("模型响应 content 不是合法 JSON") from exc
    payload = validate_model_json_payload(parsed_content)
    if payload["status"] == "refused":
        if payload["paragraphs"]:
            raise _invalid_response("拒答响应不得携带段落")
        return "refused", None, usage
    if not payload["paragraphs"]:
        # 空 variants 等价拒答（服务层固定 model_refused、零稿）。
        return "refused", None, usage
    output = _normalize_paragraphs(payload, projection, trusted_title=trusted_title)
    return "ok", output, usage


def _merge_usage(usages: List[Dict[str, int]]) -> Dict[str, int]:
    if not usages:
        return {}
    merged: Dict[str, int] = {}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        if all(key in usage for usage in usages):
            merged[key] = sum(int(usage[key]) for usage in usages)
    if not merged:
        return {}
    return validate_token_usage(merged)


class _RawJsonLoopbackTransport(LoopbackHttpTransport):
    """复用回环 HTTP 安全/cancel/大小上限，但原样发送已投影的协议 JSON 报文。"""

    def _build_wire_payload(self, request: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(request, dict):
            raise _invalid_request("生成请求必须是对象")
        return dict(request)


def lmstudio_chat_path(endpoint: str) -> str:
    parsed = urlsplit(endpoint)
    base_path = parsed.path.rstrip("/")
    if base_path.endswith("/v1"):
        return "/chat/completions"
    return LMSTUDIO_CHAT_COMPLETIONS_PATH


class LmStudioNonStreamingProvider(GenerationModelProvider):
    """默认关闭的 LM Studio 非流式协议 provider（每变体一次请求，双稿原子由服务层保证）。"""

    def __init__(
        self,
        *,
        endpoint: str,
        model: str,
        timeout_sec: float = 60,
        resolver: Callable[..., Any] = socket.getaddrinfo,
        transport: Optional[Any] = None,
    ) -> None:
        model_name = str(model or "").strip()
        if not model_name or model_name in MODEL_PLACEHOLDER_NAMES:
            raise _invalid_request("LM Studio 协议需要显式配置模型名，未发起模型调用")
        self.endpoint = validate_loopback_endpoint(endpoint, resolver=resolver)
        self.model = model_name
        try:
            self.timeout_sec = max(0.01, float(timeout_sec))
        except (TypeError, ValueError):
            self.timeout_sec = 60.0
        if transport is not None:
            self.transport = transport
        else:
            self.transport = _RawJsonLoopbackTransport(
                self.endpoint,
                model=self.model,
                path=lmstudio_chat_path(self.endpoint),
                timeout_sec=self.timeout_sec,
                resolver=resolver,
            )

    @staticmethod
    async def _quiet_cancel(task: asyncio.Task[Any]) -> None:
        if not task.done():
            task.cancel()
        try:
            await task
        except BaseException:  # noqa: BLE001 - 清理路径只负责回收任务
            pass

    async def _call_transport(
        self,
        payload: Dict[str, Any],
        *,
        cancel_check: Optional[Callable[[], Any]],
        deadline: float,
    ) -> Dict[str, Any]:
        loop = asyncio.get_running_loop()
        task = asyncio.create_task(self.transport(payload))
        try:
            while True:
                if cancel_check is not None:
                    cancelled = await cancel_check()
                    if cancelled:
                        await self._quiet_cancel(task)
                        raise ProviderError(
                            "cancelled_by_user",
                            "生成已被用户取消",
                            http_status=409,
                        )
                if task.done():
                    try:
                        result = task.result()
                    except ProviderError:
                        raise
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001 - 映射固定安全错误
                        raise _invalid_response("本地模型传输调用失败") from exc
                    if not isinstance(result, dict):
                        raise _invalid_response("本地模型 HTTP 响应结构非法")
                    return result
                remaining = deadline - loop.time()
                if remaining <= 0:
                    await self._quiet_cancel(task)
                    raise ProviderError(
                        "model_timeout",
                        "本地模型响应超时，可稍后重试",
                        retryable=True,
                        http_status=504,
                    )
                await asyncio.wait(
                    {task},
                    timeout=min(0.05, remaining),
                    return_when=asyncio.FIRST_COMPLETED,
                )
        except BaseException:
            if not task.done():
                await self._quiet_cancel(task)
            raise

    async def generate(self, *, request: Dict[str, Any]) -> ProviderResult:
        if not isinstance(request, dict):
            raise _invalid_request("生成请求必须是对象")
        # 纵深防御：内部请求同样不得携带连接/鉴权覆盖字段。
        from src.services.personal_local_model_adapter import LocalModelAdapter

        LocalModelAdapter._reject_client_overrides(request)
        variants_raw = request.get("variants")
        if (
            not isinstance(variants_raw, list)
            or not variants_raw
            or any(v not in ALLOWED_WIRE_VARIANTS for v in variants_raw)
            or len(set(variants_raw)) != len(variants_raw)
        ):
            raise _invalid_request("生成变体列表非法，未发起模型调用")
        projection = build_wire_projection(request)
        cancel_check = request.get("cancel_check")
        variant_gate = request.get("variant_gate")
        if variant_gate is not None and not callable(variant_gate):
            raise _invalid_request("生成请求门禁回调非法，未发起模型调用")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.timeout_sec

        result_variants: Dict[str, Dict[str, Any]] = {}
        usages: List[Dict[str, int]] = []
        trusted_title = str(request.get("trusted_title") or "自动生成草稿")
        for variant_index, variant in enumerate(variants_raw):
            if cancel_check is not None and await cancel_check():
                raise ProviderError(
                    "cancelled_by_user", "生成已被用户取消", http_status=409
                )
            wire = build_lmstudio_wire_payload(
                projection, variant=variant, model=self.model
            )
            raw = await self._call_transport(
                wire, cancel_check=cancel_check, deadline=deadline
            )
            kind, output, usage = parse_lmstudio_response(
                raw, projection, trusted_title=trusted_title
            )
            usages.append(usage)
            if kind == "refused":
                return ProviderResult(
                    status="refused",
                    variants={},
                    token_usage=_merge_usage(usages),
                    error_code="model_refused",
                )
            if kind == "partial":
                return ProviderResult(
                    status="partial",
                    variants={},
                    token_usage=_merge_usage(usages),
                    error_code="model_partial_output",
                )
            if output is None:  # pragma: no cover - 上述分支已覆盖
                raise _invalid_response()
            result_variants[variant] = output
            # 每个变体返回后立即执行服务端单变体业务校验与权威状态复核；
            # 第一版不合格/来源已撤回时在此中止，绝不发送下一变体的请求。
            if variant_gate is not None:
                outcome = variant_gate(variant, output, variant_index)
                if asyncio.iscoroutine(outcome) or hasattr(outcome, "__await__"):
                    await outcome
        return ProviderResult(
            status="ok",
            variants=result_variants,
            token_usage=_merge_usage(usages),
        )
