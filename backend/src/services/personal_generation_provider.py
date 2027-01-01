"""B2b-01 生成模型 provider 接口与离线确定性模拟器。

- 默认 ``DisabledProvider``：不发起任何网络调用；
- ``SimulatedGenerationModel`` 仅在显式允许 mock（APP_ENV=test 或
  PERSONAL_WRITING_ALLOW_MOCK=true）且路由别名为 mock 时使用，纯本地、确定性；
- 真实模型 provider 本轮只保留接口，调用即失败（NotImplemented/503），禁止 lib 网络调用。

provider 输出只包含合成正文结构；引用校验与严格 Schema 在 B2b-02 服务端落地。
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional

from src.services.personal_generation_config import GenerationSettings
from src.services.personal_memory_service import quote_hash


class ProviderError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        http_status: int = 502,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.http_status = http_status


class VariantGateRejected(ProviderError):
    """服务端单变体门禁拒绝：用于在变体之间中止后续模型请求。

    只携带固定错误码/受控文案/固定终态与白名单校验错误，绝不携带模型正文、
    异常原文或来源内容；服务层据此把批次收敛为对应终态并返回受控响应。
    """

    def __init__(
        self,
        code: str,
        message: str,
        *,
        terminal_status: str = "failed",
        http_status: int = 409,
        stage: str = "validation_failed",
        validation_errors: Optional[List[str]] = None,
        extra: Optional[Dict[str, Any]] = None,
        cancelled: bool = False,
    ):
        super().__init__(code, message, http_status=http_status)
        self.terminal_status = terminal_status
        self.stage = stage
        self.validation_errors = list(validation_errors or [])
        self.extra = extra
        self.cancelled = cancelled


@dataclass
class ProviderResult:
    # variant -> {"title": str, "paragraphs": list[dict]}
    variants: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    token_usage: Dict[str, int] = field(default_factory=dict)
    status: str = "ok"  # ok | partial | refused
    error_code: Optional[str] = None


CancelCheck = Callable[[], Awaitable[bool]]


# ---------------------------------------------------------------------------
# 结果契约与持久化范围（适配器与服务层共用同一套校验，禁止各写一份）
# ---------------------------------------------------------------------------

# 与 models/personal_writing.py 的列类型对齐：三个 token 计数是 Integer
# （PG int4，上限 2147483647），estimated_cost_micros 是 BigInteger（int8）。
TOKEN_COUNT_MIN = 0
TOKEN_COUNT_MAX = 2_147_483_647
COST_MICROS_MIN = 0
COST_MICROS_MAX = 9_223_372_036_854_775_807
TOKEN_COUNT_KEYS = frozenset({"prompt_tokens", "completion_tokens", "total_tokens"})
COST_KEYS = frozenset({"estimated_cost_micros"})
ALLOWED_RESULT_STATUSES = frozenset({"ok", "partial", "refused"})


def validate_token_usage(token_usage: Any) -> Dict[str, int]:
    """校验 token/费用用量并返回归一化 dict。

    - ``None`` 视为未提供（``{}``）；
    - 必须是 dict，键为字符串，值为非负整数（显式拒绝 bool/float/字符串）；
    - 三个 token 计数不得超过 PG Integer 上界，费用不得超过 BigInteger 上界；
    - 未知键按 BigInteger 上界保守限制（服务端只持久化已知四键）。

    非法时抛 :class:`ProviderError`（固定码 ``model_invalid_response``）。
    """

    if token_usage is None:
        return {}
    if not isinstance(token_usage, dict):
        raise ProviderError(
            "model_invalid_response",
            "本地模型返回 token_usage 结构非法",
            http_status=502,
        )
    normalized: Dict[str, int] = {}
    for key, value in token_usage.items():
        if not isinstance(key, str):
            raise ProviderError(
                "model_invalid_response",
                "本地模型 token_usage 键名非法",
                http_status=502,
            )
        # bool 是 int 子类，必须显式拒绝（True/False 不是 token 数）。
        if isinstance(value, bool) or not isinstance(value, int):
            raise ProviderError(
                "model_invalid_response",
                "本地模型 token_usage 必须为整数",
                http_status=502,
            )
        if value < 0:
            raise ProviderError(
                "model_invalid_response",
                "本地模型 token_usage 不得为负数",
                http_status=502,
            )
        if key in TOKEN_COUNT_KEYS and value > TOKEN_COUNT_MAX:
            raise ProviderError(
                "model_invalid_response",
                "本地模型 token 计数超出持久化整数范围",
                http_status=502,
            )
        if key in COST_KEYS and value > COST_MICROS_MAX:
            raise ProviderError(
                "model_invalid_response",
                "本地模型费用超出持久化 BigInteger 范围",
                http_status=502,
            )
        if key not in TOKEN_COUNT_KEYS and key not in COST_KEYS:
            if value > COST_MICROS_MAX:
                raise ProviderError(
                    "model_invalid_response",
                    "本地模型 token_usage 数值超出持久化范围",
                    http_status=502,
                )
        normalized[key] = value
    return normalized


def validate_result_envelope(raw: Any) -> tuple:
    """在第一次读取结果字段之前完成统一结构校验。

    同时接受 :class:`ProviderResult` 对象与 dict；``None``/其他类型、非字符串
    status、非法 variants 信封、非法 token 用量均抛
    ``model_invalid_response``。返回 ``(status, variants, token_usage,
    raw_error_code)`` 纯值，调用方不得再用 ``.get``/属性访问试探结构。
    """

    if isinstance(raw, ProviderResult):
        status = raw.status
        variants = raw.variants
        token_usage = raw.token_usage
        raw_error_code = raw.error_code
    elif isinstance(raw, dict):
        status = raw.get("status", "ok")
        variants = raw.get("variants")
        token_usage = raw.get("token_usage")
        raw_error_code = raw.get("error_code")
    else:
        raise ProviderError(
            "model_invalid_response",
            "本地模型返回结构非法",
            http_status=502,
        )

    # 先确认 status 是字符串，再做枚举匹配（list/None 不可哈希，不能直接 in set）。
    if not isinstance(status, str) or status not in ALLOWED_RESULT_STATUSES:
        raise ProviderError(
            "model_invalid_response",
            "本地模型返回状态非法",
            http_status=502,
        )

    if not isinstance(variants, dict):
        raise ProviderError(
            "model_invalid_response",
            "本地模型返回结构缺少 variants 对象",
            http_status=502,
        )
    for variant_name, variant_output in variants.items():
        if (
            not isinstance(variant_name, str)
            or not variant_name
            or not isinstance(variant_output, dict)
        ):
            raise ProviderError(
                "model_invalid_response",
                "本地模型 variants 信封结构非法",
                http_status=502,
            )

    normalized_usage = validate_token_usage(token_usage)
    return status, variants, normalized_usage, raw_error_code


def coerce_provider_result(raw: Any) -> ProviderResult:
    """校验并归一化 provider 结果；不信任任何自由文本 error_code。"""

    status, variants, token_usage, raw_error_code = validate_result_envelope(raw)

    if status == "refused":
        # 固定拒答码；合成自由文本 error_code（可能含 marker/密钥片段）不得进入结果。
        normalized_error_code: Optional[str] = "model_refused"
    elif status == "partial":
        normalized_error_code = (
            "model_partial_output"
            if raw_error_code == "model_partial_output"
            else None
        )
    else:
        normalized_error_code = None

    return ProviderResult(
        variants=variants,
        token_usage=token_usage,
        status=status,
        error_code=normalized_error_code,
    )


class GenerationModelProvider:
    """可替换 provider 接口；真实实现后续 PR 接入受信服务端路由。"""

    async def generate(self, *, request: Dict[str, Any]) -> ProviderResult:  # pragma: no cover
        raise ProviderError(
            "model_unavailable",
            "生成模型尚未接入；当前仅开放离线模拟路由",
            http_status=503,
        )


class DisabledProvider(GenerationModelProvider):
    async def generate(self, *, request: Dict[str, Any]) -> ProviderResult:
        raise ProviderError(
            "model_unavailable",
            "生成服务未启用或未配置可用路由，未调用模型、未产生草稿版本",
            http_status=503,
        )


def _stable_pid(seed: str) -> str:
    return "b2b-p-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]


class SimulatedGenerationModel(GenerationModelProvider):
    """纯本地确定性合成稿，支持测试注入故障。

    fault:
    - timeout：抛 model_timeout（可重试）
    - invalid_json：抛 model_invalid_response
    - refused：返回 status=refused 空稿
    - partial：只返回第一个变体
    - block_until_cancel：轮询 cancel_check，取消后抛 cancelled_by_user
    - delayed：按 delay_sec 等待（期间响应取消）
    """

    def __init__(
        self,
        *,
        fault: Optional[str] = None,
        delay_sec: float = 0.0,
        faults_by_variant: Optional[Dict[str, List[str]]] = None,
    ):
        self.fault = fault
        self.delay_sec = delay_sec
        self.faults_by_variant = faults_by_variant or {}
        self.calls = 0

    @staticmethod
    def _cite(material: Dict[str, Any], member: Dict[str, Any], quote: str) -> Dict[str, Any]:
        return {
            "snapshot_id": material["snapshot_id"],
            "note_id": material["note_id"],
            "note_version": material["note_version"],
            "char_start": member["char_start"],
            "char_end": member["char_end"],
            "quote": quote,
            "quote_hash": member.get("quote_hash") or quote_hash(quote),
            "paragraph_id": member.get("paragraph_id"),
        }

    @staticmethod
    def _find_material(
        materials: List[Dict[str, Any]], note_id: Any, note_version: Any
    ) -> Optional[Dict[str, Any]]:
        for material in materials:
            if material.get("note_id") == note_id and material.get("note_version") == note_version:
                return material
        return None

    @classmethod
    def _citation_for_locator(
        cls, material: Dict[str, Any], locator: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """按服务端提纲定位（note_id/version/区间）构造 citation，禁止文本兜底。"""
        try:
            start = int(locator["char_start"])
            end = int(locator["char_end"])
        except (KeyError, TypeError, ValueError):
            return None
        note_text = material.get("note_text") or ""
        if not (0 <= start < end <= len(note_text)):
            return None
        quote = note_text[start:end]
        member = next(
            (
                m
                for m in material.get("paragraphs", []) or []
                if int(m.get("char_start", -1)) <= start and end <= int(m.get("char_end", -1))
            ),
            None,
        )
        return {
            "snapshot_id": material["snapshot_id"],
            "note_id": material["note_id"],
            "note_version": material["note_version"],
            "char_start": start,
            "char_end": end,
            "quote": quote,
            "quote_hash": (member or {}).get("quote_hash") or quote_hash(quote),
            "paragraph_id": (member or {}).get("paragraph_id"),
        }

    @classmethod
    def _citations_for_outline_paragraph(
        cls,
        materials: List[Dict[str, Any]],
        *,
        base_pid: str,
        outline_text: str,
        bindings: Dict[str, List[Dict[str, Any]]],
    ) -> List[Dict[str, Any]]:
        # 1) 服务端提纲绑定优先：逐定位复制真实区间，多来源全部引用。
        locators = bindings.get(base_pid) if isinstance(bindings, dict) else None
        if locators:
            citations: List[Dict[str, Any]] = []
            for locator in locators:
                if not isinstance(locator, dict):
                    continue
                material = cls._find_material(
                    materials, locator.get("note_id"), locator.get("note_version")
                )
                if material is None:
                    continue
                citation = cls._citation_for_locator(material, locator)
                if citation is not None:
                    citations.append(citation)
            return citations

        # 2) 无绑定信息时仅允许“唯一文本命中”，歧义/无命中一律不引用（由服务端拒绝），
        #    严禁回退到首个非空片段（R14）。
        matches: List[Dict[str, Any]] = []
        seen = set()
        for material in materials:
            note_text = material.get("note_text") or ""
            for member in material.get("paragraphs", []) or []:
                try:
                    start, end = int(member["char_start"]), int(member["char_end"])
                except (KeyError, TypeError, ValueError):
                    continue
                quote = note_text[start:end]
                if not quote or not outline_text:
                    continue
                if outline_text in quote or quote in outline_text:
                    identity = (material["note_id"], material["note_version"], start, end)
                    if identity in seen:
                        continue
                    seen.add(identity)
                    matches.append(cls._cite(material, member, quote))
        return matches if len(matches) == 1 else []

    @staticmethod
    def _ghost_citation(snapshot_id: str) -> Dict[str, Any]:
        quote = "不存在的合成引用片段"
        return {
            "snapshot_id": snapshot_id,
            "note_id": "note-does-not-exist",
            "note_version": 99,
            "char_start": 0,
            "char_end": len(quote),
            "quote": quote,
            "quote_hash": quote_hash(quote),
            "paragraph_id": "p-ghost",
        }

    async def _sleep_or_cancel(self, request: Dict[str, Any], seconds: float) -> None:
        cancel_check: Optional[CancelCheck] = request.get("cancel_check")
        waited = 0.0
        step = 0.05
        while waited < seconds:
            if cancel_check is not None and await cancel_check():
                raise ProviderError("cancelled_by_user", "生成已被用户取消")
            await asyncio.sleep(min(step, seconds - waited))
            waited += step

    async def generate(self, *, request: Dict[str, Any]) -> ProviderResult:
        self.calls += 1
        variants: List[str] = list(request.get("variants") or [])
        cancel_check = request.get("cancel_check")

        if self.fault == "timeout":
            await self._sleep_or_cancel(request, 0.05)
            raise ProviderError(
                "model_timeout", "模拟模型超时", retryable=True, http_status=504
            )
        if self.fault == "invalid_json":
            raise ProviderError("model_invalid_response", "模拟模型返回非法结构")
        if self.fault == "block_until_cancel":
            deadline = float(request.get("timeout_sec", 60))
            waited = 0.0
            while waited < deadline:
                if cancel_check is not None and await cancel_check():
                    raise ProviderError("cancelled_by_user", "生成已被用户取消")
                await asyncio.sleep(0.05)
                waited += 0.05
            raise ProviderError("model_timeout", "等待取消超时", retryable=True, http_status=504)
        if self.delay_sec:
            await self._sleep_or_cancel(request, self.delay_sec)

        if self.fault == "refused":
            return ProviderResult(status="refused", error_code="model_refused", variants={})

        outline = request.get("outline") or {}
        outline_paragraphs = list(
            outline.get("paragraphs") or request.get("outline_paragraphs") or []
        )
        materials = list(request.get("materials") or request.get("snapshot_items") or [])
        snapshot_id = str(
            request.get("snapshot_id")
            or (materials[0].get("snapshot_id") if materials else "")
        )
        user_stated_basis = set(request.get("user_stated_base_ids") or [])
        outline_bindings = request.get("outline_bindings") or {}
        heading_basis = set(request.get("heading_base_ids") or [])
        global_faults = {self.fault} if self.fault else set()

        result_variants: Dict[str, Dict[str, Any]] = {}
        for index, variant in enumerate(variants):
            vfaults = global_faults | set(self.faults_by_variant.get(variant, []))
            if "partial" in vfaults and index > 0:
                break

            # R18：变体标题只能来自服务端受信作品名/固定中性值，禁止取提纲 heading
            # （其旧实现可能含笔记标题）或模型自由输出。
            title = request.get("trusted_title") or "自动生成草稿"
            paragraphs: List[Dict[str, Any]] = []

            for ordinal, op in enumerate(outline_paragraphs):
                if not isinstance(op, dict):
                    continue
                raw_role = op.get("role")
                role = raw_role if raw_role in {"heading", "paragraph", "quote"} else "paragraph"
                base_pid = str(op.get("paragraph_id") or f"o{ordinal + 1}")
                pid = f"p-{base_pid}"
                text = str(op.get("text") or "")
                server_user_stated = (
                    op.get("user_stated") is True
                    or op.get("user_authored") is True
                    or op.get("source") == "user_stated"
                    or op.get("provenance") == "user_stated"
                )

                if role == "heading" or base_pid in heading_basis:
                    provenance = "auto_heading"
                    citations: List[Dict[str, Any]] = []
                    review_status = "ok"
                elif server_user_stated and base_pid in user_stated_basis:
                    provenance = "user_stated"
                    citations = []
                    review_status = "ok"
                else:
                    citations = self._citations_for_outline_paragraph(
                        materials,
                        base_pid=base_pid,
                        outline_text=text,
                        bindings=outline_bindings,
                    )
                    if op.get("provenance") == "auto_excerpt" and citations:
                        provenance = "auto_excerpt"
                        review_status = "ok"
                        # 摘录段正文必须与引用原文对齐：使用首个定位原文作为合成摘录。
                        text = citations[0]["quote"]
                    else:
                        # 措辞为改写：即使有引用也标待人工复核措辞；无引用时由服务端拒绝。
                        provenance = "rewritten_pending_review"
                        review_status = "needs_verification"

                paragraphs.append(
                    {
                        "paragraph_id": pid,
                        "role": role,
                        "text": text,
                        "provenance": provenance,
                        "citations": citations,
                        "review": {"status": review_status, "reason": None},
                    }
                )

            # 故障注入：严格 schema / 引用 / 身份类，供服务端校验回归。
            if "unknown_citation" in vfaults:
                target = next((p for p in paragraphs if p["role"] != "heading"), None)
                if target is not None:
                    target["citations"] = [self._ghost_citation(snapshot_id)]
                    target["provenance"] = "auto_excerpt"
            if "duplicate_pid" in vfaults and len(paragraphs) >= 2:
                paragraphs[1]["paragraph_id"] = paragraphs[0]["paragraph_id"]
            if "forged_user_stated" in vfaults:
                target = next((p for p in paragraphs if p["role"] != "heading"), None)
                if target is not None:
                    target["provenance"] = "user_stated"
                    target["citations"] = []

            output: Dict[str, Any] = {
                "title": title,
                "status": "ok",
                "warnings": [],
                "missing_points": [],
                "paragraphs": paragraphs,
            }
            if "malformed_schema" in vfaults:
                output.pop("status", None)
                output["paragraphs"] = "not-a-list"
            if "partial_output" in vfaults:
                # 结构合法但业务状态为 partial，且段落非空：服务端必须整批拒绝。
                output["status"] = "partial"
            if "refused_output" in vfaults:
                output["status"] = "refused"
                output["paragraphs"] = []
            if "empty_output" in vfaults:
                output["paragraphs"] = []
            result_variants[variant] = output

        if "partial" in global_faults and len(result_variants) < len(variants):
            return ProviderResult(
                status="partial",
                error_code="model_partial_output",
                variants=result_variants,
                token_usage={"prompt_tokens": 12, "completion_tokens": 34, "total_tokens": 46},
            )
        return ProviderResult(
            status="ok",
            variants=result_variants,
            token_usage={"prompt_tokens": 12, "completion_tokens": 34, "total_tokens": 46},
        )


_test_provider: Optional[GenerationModelProvider] = None


def set_test_provider(provider: Optional[GenerationModelProvider]) -> None:
    """测试注入脚本化 provider；传 None 恢复按配置解析。"""
    global _test_provider
    _test_provider = provider


def get_provider(settings: GenerationSettings, route: Optional[str]) -> GenerationModelProvider:
    if _test_provider is not None:
        return _test_provider
    alias = (route or settings.default_route or "default").strip() or "default"
    if alias == "mock":
        if settings.allow_mock:
            return SimulatedGenerationModel()
        return DisabledProvider()
    if alias == "local":
        # 深度防御：服务层已做总开关/白名单预检，工厂再次确认；默认关闭时不构造
        # 可调用 adapter，更不会访问 endpoint 或 transport。
        if (
            settings.enabled
            and settings.route_allowed("local")
            and getattr(settings, "local_adapter_enabled", False)
        ):
            protocol = str(getattr(settings, "local_protocol", "") or "").strip().lower()
            if protocol == "lms":
                # 默认空协议保持下方无 transport 的 503 行为；显式 lms 才装配
                # LM Studio 非流式协议映射器（仍受回环 endpoint/模型名校验约束）。
                from src.services.personal_lmstudio_protocol import (
                    LmStudioNonStreamingProvider,
                )

                return LmStudioNonStreamingProvider(
                    endpoint=settings.local_endpoint,
                    model=settings.local_model,
                    timeout_sec=settings.timeout_sec,
                )
            if protocol:
                raise ProviderError(
                    "model_invalid_request",
                    "不支持的本地模型协议（当前仅支持空或 lms）",
                    http_status=400,
                )
            from src.services.personal_local_model_adapter import LocalModelAdapter

            return LocalModelAdapter(
                endpoint=settings.local_endpoint,
                model=settings.local_model,
                timeout_sec=settings.timeout_sec,
            )
        return DisabledProvider()
    # 其他别名保持默认禁用；当前不接入任何真实网络 provider。
    return DisabledProvider()
