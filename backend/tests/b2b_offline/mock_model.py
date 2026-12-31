"""B2b-00a 确定性模拟生成模型 + 内存批次账本（仅离线验收，不属于仓库业务代码）。

用途
----
在不调用真实模型、不访问网络、不连接数据库的前提下，演练 B2b 目标契约：

- 输入：已确认提纲 + 授权快照素材（合成数据）；
- 输出：符合 PROMPTS.md JSON Schema 的合成稿，引用全部来自输入素材；
- 故障注入：timeout / rate_limited / partial_failure / invalid_json /
  unknown_citation / malformed_schema / block_until_cancel；
- 内存批次账本：幂等重放、摘要冲突、作用域冲突、并发锁、取消、
  来源失效门禁、提纲门禁、路由白名单、开关关闭 503、配额 429、
  执行中撤回/取消的检查点与提交前权威复核、重启恢复。

B2b-00a 修正（review-f139676 第 4 节）
--------------------------------------
1. allowed_routes=None 才回退默认白名单；显式 set() 表示任何路由都不允许。
2. context 缺少 snapshot_validity（授权/部署信息缺失）直接停止，不默认有效。
3. 模型执行期间与最终提交前重新读取权威状态：撤回→invalidated，取消→cancelled。
4. refused 空稿 / partial 非 ok 整批失败，不产生版本；多变体全部 ok 才整体成功。
5. 严格 Schema：顶层/段落/引用/复核对象的未知字段拒绝；重复 paragraph_id 拒绝。
6. user_stated 只能由服务端从提纲中明确标记的用户段落派生，模型无权自行声明。

安全约束
--------
- 纯 Python 标准库；无网络、无文件写入、无真实模型；
- 批次审计字段不含提示词/生成正文/素材原文；
- 本文件位于 git 外证据目录；正式测试副本在 backend/tests/b2b_offline/。
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
import unicodedata
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

PROMPT_TEMPLATE_VERSION = "b2b-prompt-v1-mock"
SUPPORTED_VARIANTS = ("original_voice", "literary_prose")
ALLOWED_ROUTES = ("default", "local")
ALLOWED_PAYLOAD_FIELDS = {
    "client_request_id",
    "snapshot_id",
    "outline_version_id",
    "outline_sha256",
    "variants",
    "model_route",
    "idempotency_scope",
    "estimated_max_tokens",
}
ACTIVE_STATUSES = {"pending", "running"}
TERMINAL_STATUSES = {"succeeded", "failed", "cancelled", "invalidated"}
HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
PID_RE = re.compile(r"^p-[A-Za-z0-9_-]{1,64}$")

# 严格输出 Schema 的允许字段（additionalProperties=false）。
TOP_LEVEL_FIELDS = {"title", "status", "warnings", "missing_points", "paragraphs"}
TOP_LEVEL_REQUIRED = {"title", "status", "paragraphs"}
PARAGRAPH_FIELDS = {
    "paragraph_id",
    "role",
    "text",
    "provenance",
    "citations",
    "review",
}
PARAGRAPH_REQUIRED = {
    "paragraph_id",
    "role",
    "text",
    "provenance",
    "citations",
    "review",
}
CITATION_FIELDS = {
    "snapshot_id",
    "note_id",
    "note_version",
    "char_start",
    "char_end",
    "quote",
    "quote_hash",
    "paragraph_id",
}
CITATION_REQUIRED = {
    "snapshot_id",
    "note_id",
    "note_version",
    "char_start",
    "char_end",
    "quote",
    "quote_hash",
}
REVIEW_FIELDS = {"status", "reason"}
ALLOWED_WARNINGS = {
    "possible_prompt_injection",
    "input_truncated",
    "some_paragraphs_unverified",
    "insufficient_material",
    "style_adjusted",
}
ALLOWED_PROVENANCE = {
    "auto_heading",
    "auto_excerpt",
    "rewritten_pending_review",
    "user_stated",
}
# 哨兵：区分“未提供 snapshot_validity”与显式 {"valid": False}。
_MISSING = object()


# ---------------------------------------------------------------------------
# 通用工具（quote_hash 算法与 backend personal_memory_service 保持一致）
# ---------------------------------------------------------------------------


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def normalize_quote_text(text: str) -> str:
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    return unicodedata.normalize("NFC", normalized).strip()


def quote_hash(text: str) -> str:
    return hashlib.sha256(normalize_quote_text(text).encode("utf-8")).hexdigest()


def canonical_digest(payload: Dict[str, Any], exclude: Set[str] | None = None) -> str:
    exclude = exclude or {"client_request_id"}
    body = {k: v for k, v in payload.items() if k not in exclude}
    raw = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _hex64(value: Any) -> bool:
    return isinstance(value, str) and bool(HEX64_RE.fullmatch(value.strip()))


# ---------------------------------------------------------------------------
# 错误类型（code 与 API-CONTRACT.md 对齐；message 为安全文案，不含正文）
# ---------------------------------------------------------------------------


class MockHttpError(Exception):
    def __init__(self, status_code: int, code: str, message: str, extra: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.extra = extra or {}


class MockModelError(Exception):
    def __init__(self, code: str, message: str, *, retryable: bool = False, partial: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.partial = partial


class ModelTimeout(MockModelError):
    def __init__(self) -> None:
        super().__init__("model_timeout", "模拟模型调用超时", retryable=True)


class ModelRateLimited(MockModelError):
    def __init__(self) -> None:
        super().__init__("model_rate_limited", "模拟模型限流", retryable=True)


class ModelPartialFailure(MockModelError):
    def __init__(self, partial: Any = None) -> None:
        super().__init__("model_partial", "模拟模型部分失败", retryable=True, partial=partial)


class ModelInvalidResponse(MockModelError):
    def __init__(self) -> None:
        super().__init__("model_invalid_response", "模拟模型返回非法 JSON")


class ModelCancelled(MockModelError):
    def __init__(self) -> None:
        super().__init__("cancelled_by_user", "批次已被用户取消")


# ---------------------------------------------------------------------------
# 合成素材构造辅助（测试与 demo 共用）
# ---------------------------------------------------------------------------


def make_material(
    *,
    snapshot_id: str,
    note_id: str,
    note_version: int = 1,
    note_text: str,
    paragraph_id: str = "p-note-1",
    char_start: Optional[int] = None,
    char_end: Optional[int] = None,
    quote: Optional[str] = None,
) -> Dict[str, Any]:
    """构造一个快照素材项；默认整段为一个快照段落。"""
    if char_start is None:
        char_start = 0
    if char_end is None:
        char_end = len(note_text)
    if quote is None:
        quote = note_text[char_start:char_end]
    return {
        "snapshot_id": snapshot_id,
        "note_id": note_id,
        "note_version": note_version,
        "note_text": note_text,  # 仅模拟校验用；真实服务端从笔记表读取，不进批次表
        "paragraphs": [
            {
                "paragraph_id": paragraph_id,
                "char_start": char_start,
                "char_end": char_end,
                "quote": quote,
                "quote_hash": quote_hash(quote),
            }
        ],
    }


# ---------------------------------------------------------------------------
# 确定性模拟模型
# ---------------------------------------------------------------------------


class MockGenerationModel:
    """根据提纲与素材生成符合 schema 的合成稿。

    faults 支持（全局，测试可按请求 id 覆盖）：
    - timeout / rate_limited / partial_failure / invalid_json /
      unknown_citation / malformed_schema / block_until_cancel
    faults_by_variant: {variant: set(faults)} 用于双版本第二版失败等场景。
    """

    def __init__(self, faults: Optional[Set[str]] = None, delay_seconds: float = 0.0):
        self.faults: Set[str] = set(faults or [])
        self.faults_by_request: Dict[str, Set[str]] = {}
        self.faults_by_variant: Dict[str, Set[str]] = {}
        self.delay_seconds = delay_seconds
        self.calls: List[Dict[str, Any]] = []

    def _faults_for(self, request: Dict[str, Any], variant: str) -> Set[str]:
        rid = request.get("client_request_id", "")
        return (
            set(self.faults)
            | self.faults_by_request.get(rid, set())
            | self.faults_by_variant.get(variant, set())
        )

    def generate(
        self,
        request: Dict[str, Any],
        variant: str,
        cancel_event: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        faults = self._faults_for(request, variant)
        self.calls.append({"request_id": request.get("client_request_id"), "variant": variant})

        if "block_until_cancel" in faults:
            # 模拟运行中的长调用：等待取消事件，最多 30s（测试会立即 set）。
            if cancel_event is not None and cancel_event.wait(timeout=30):
                raise ModelCancelled()
            raise ModelTimeout()

        if self.delay_seconds:
            if cancel_event is not None and cancel_event.wait(timeout=self.delay_seconds):
                raise ModelCancelled()

        if "timeout" in faults:
            raise ModelTimeout()
        if "rate_limited" in faults:
            raise ModelRateLimited()
        if "partial_failure" in faults:
            raise ModelPartialFailure(partial={"variant": variant, "paragraphs": []})
        if "invalid_json" in faults:
            raise ModelInvalidResponse()

        outline = request["outline"]
        materials = request.get("materials", [])
        snapshot_id = request["snapshot_id"]
        material_index = {(m["note_id"], m["note_version"]): m for m in materials}

        paragraphs: List[Dict[str, Any]] = []
        outline_paragraphs = outline.get("paragraphs", [])
        for idx, op in enumerate(outline_paragraphs):
            ordinal = idx + 1
            role = op.get("role", "paragraph")
            base_id = op.get("paragraph_id") or f"o{ordinal}"
            text = op.get("text", "")
            citations: List[Dict[str, Any]] = []
            review_status = "ok"

            # user_stated 只能来自服务端提纲中明确标记的用户段落。
            server_user_stated = bool(
                op.get("user_stated") is True
                or op.get("user_authored") is True
                or op.get("source") == "user_stated"
                or op.get("provenance") == "user_stated"
            )
            hints = op.get("source_hints") or []

            if role == "heading":
                # 标题/结构由服务端提纲派生，不挂原文引用，也不是模型自行声明的 user_stated。
                provenance = "auto_heading"
            elif hints:
                for hint in hints:
                    key = (hint.get("note_id"), int(hint.get("note_version", 1)))
                    material = material_index.get(key)
                    if material is None:
                        continue
                    para = self._pick_paragraph(material, hint.get("paragraph_id"))
                    if para is None:
                        continue
                    citations.append(
                        {
                            "snapshot_id": snapshot_id,
                            "note_id": material["note_id"],
                            "note_version": material["note_version"],
                            "char_start": para["char_start"],
                            "char_end": para["char_end"],
                            "quote": para["quote"],
                            "quote_hash": para["quote_hash"],
                            "paragraph_id": para.get("paragraph_id"),
                        }
                    )
                provenance = "auto_excerpt" if citations else "rewritten_pending_review"
                if not citations:
                    review_status = "needs_verification"
            elif server_user_stated:
                provenance = "user_stated"
            else:
                # 无证据且无服务端用户声明：不得冒充 user_stated，标记待复核（校验器会拒绝无引述事实段）。
                provenance = "rewritten_pending_review"
                review_status = "needs_verification"

            paragraphs.append(
                {
                    "paragraph_id": f"p-{base_id}",
                    "role": role,
                    "text": f"【B2B00合成·{variant}·{ordinal}】{text}",
                    "provenance": provenance,
                    "citations": citations,
                    "review": {"status": review_status, "reason": None},
                }
            )

        if "unknown_citation" in faults and paragraphs:
            paragraphs[0]["citations"] = [
                {
                    "snapshot_id": snapshot_id,
                    "note_id": "note-does-not-exist",
                    "note_version": 99,
                    "char_start": 0,
                    "char_end": 10,
                    "quote": "不存在的合成引用",
                    "quote_hash": quote_hash("不存在的合成引用"),
                    "paragraph_id": "p-ghost",
                }
            ]
            paragraphs[0]["provenance"] = "auto_excerpt"

        output = {
            "title": outline.get("title") or f"B2B00 合成稿 {variant}",
            "status": "ok",
            "warnings": [],
            "missing_points": [],
            "paragraphs": paragraphs,
        }

        if "malformed_schema" in faults:
            output.pop("status", None)
            output["paragraphs"] = "not-a-list"
        return output

    @staticmethod
    def _pick_paragraph(material: Dict[str, Any], paragraph_id: Optional[str]) -> Optional[Dict[str, Any]]:
        paras = material.get("paragraphs", [])
        if paragraph_id:
            for p in paras:
                if p.get("paragraph_id") == paragraph_id:
                    return p
        return paras[0] if paras else None


# ---------------------------------------------------------------------------
# 输出校验器（与 PROMPTS.md 4.1 对齐；返回错误码列表，空列表表示通过）
# ---------------------------------------------------------------------------


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def validate_generation_output(
    output: Any,
    *,
    snapshot_id: str,
    materials: List[Dict[str, Any]],
    user_stated_base_ids: Optional[Set[str]] = None,
) -> List[str]:
    """严格 Schema + 业务语义校验。

    user_stated_base_ids：服务端提纲中明确标记为用户手述的段落 base_id 集合；
    为 None 时跳过 user_stated 依据检查（仅用于校验器单测），正式账本始终传入。
    """
    errors: List[str] = []
    if not isinstance(output, dict):
        return ["output_not_object"]

    unknown_top = sorted(set(output) - TOP_LEVEL_FIELDS)
    if unknown_top:
        errors.append(f"unknown_top_level_fields:{','.join(unknown_top)}")
    missing_top = sorted(TOP_LEVEL_REQUIRED - set(output))
    if missing_top:
        errors.append(f"missing_top_level:{','.join(missing_top)}")

    if "title" in output and (not isinstance(output["title"], str) or len(output["title"]) > 200):
        errors.append("bad_title")
    if output.get("status") not in {"ok", "partial", "refused"}:
        errors.append("bad_status")
    warnings = output.get("warnings")
    if warnings is not None:
        if not isinstance(warnings, list) or any(w not in ALLOWED_WARNINGS for w in warnings):
            errors.append("bad_warnings")
    missing_points = output.get("missing_points")
    if missing_points is not None and (
        not isinstance(missing_points, list) or any(not isinstance(x, str) for x in missing_points)
    ):
        errors.append("bad_missing_points")

    paragraphs = output.get("paragraphs")
    if not isinstance(paragraphs, list):
        errors.append("paragraphs_not_list")
        return errors

    index = {(m["note_id"], m["note_version"]): m for m in materials}
    seen_pids: Set[str] = set()

    for i, para in enumerate(paragraphs):
        where = f"paragraph[{i}]"
        if not isinstance(para, dict):
            errors.append(f"{where}_not_object")
            continue

        unknown_p = sorted(set(para) - PARAGRAPH_FIELDS)
        if unknown_p:
            errors.append(f"{where}_unknown_fields:{','.join(unknown_p)}")
        missing_p = sorted(PARAGRAPH_REQUIRED - set(para))
        if missing_p:
            errors.append(f"{where}_missing:{','.join(missing_p)}")

        pid = para.get("paragraph_id")
        if not isinstance(pid, str) or not PID_RE.fullmatch(pid):
            errors.append(f"{where}_bad_paragraph_id")
        elif pid in seen_pids:
            # 跨段重复 ID（即使文本不同）也拒绝，防止谱系串段。
            errors.append(f"{where}_duplicate_paragraph_id:{pid}")
        else:
            seen_pids.add(pid)

        if para.get("role") not in {"heading", "paragraph", "list_item"}:
            errors.append(f"{where}_bad_role")
        provenance = para.get("provenance")
        if provenance not in ALLOWED_PROVENANCE:
            errors.append(f"{where}_bad_provenance")
        text = para.get("text")
        if not isinstance(text, str) or len(text) > 12000:
            errors.append(f"{where}_bad_text")

        review = para.get("review")
        if not isinstance(review, dict):
            errors.append(f"{where}_review_not_object")
        else:
            unknown_r = sorted(set(review) - REVIEW_FIELDS)
            if unknown_r:
                errors.append(f"{where}_review_unknown_fields:{','.join(unknown_r)}")
            if review.get("status") not in {"ok", "needs_verification", "insufficient_evidence"}:
                errors.append(f"{where}_bad_review_status")
            if review.get("reason") is not None and not isinstance(review.get("reason"), str):
                errors.append(f"{where}_bad_review_reason")

        citations = para.get("citations")
        if not isinstance(citations, list):
            errors.append(f"{where}_citations_not_list")
            continue

        # user_stated 必须有服务端依据（提纲显式用户段落），模型不得自行声明。
        if provenance == "user_stated":
            base_id = pid[2:] if isinstance(pid, str) and pid.startswith("p-") else pid
            if user_stated_base_ids is not None and base_id not in user_stated_base_ids:
                errors.append(f"{where}_user_stated_without_server_basis")
            if citations:
                errors.append(f"{where}_user_stated_must_not_cite")

        # 结构标题（auto_heading）允许无引用；事实/改写段必须有有效引用。
        if provenance in {"auto_excerpt", "rewritten_pending_review"} and not citations:
            errors.append(f"{where}_fact_paragraph_without_citation")

        for j, cite in enumerate(citations):
            cwhere = f"{where}.citation[{j}]"
            if not isinstance(cite, dict):
                errors.append(f"{cwhere}_not_object")
                continue
            unknown_c = sorted(set(cite) - CITATION_FIELDS)
            if unknown_c:
                errors.append(f"{cwhere}_unknown_fields:{','.join(unknown_c)}")
            missing_c = sorted(CITATION_REQUIRED - set(cite))
            if missing_c:
                errors.append(f"{cwhere}_missing:{','.join(missing_c)}")
                continue
            if cite["snapshot_id"] != snapshot_id:
                errors.append(f"{cwhere}_snapshot_identity_mismatch")
            material = index.get((cite["note_id"], cite["note_version"]))
            if material is None:
                errors.append(f"{cwhere}_note_not_in_snapshot")
                continue
            if material.get("snapshot_id") != snapshot_id:
                errors.append(f"{cwhere}_material_snapshot_mismatch")
            start, end = cite["char_start"], cite["char_end"]
            if not (_is_int(start) and _is_int(end) and 0 <= start < end):
                errors.append(f"{cwhere}_bad_range")
                continue
            note_text = material.get("note_text")
            if isinstance(note_text, str):
                if end > len(note_text) or note_text[start:end] != cite["quote"]:
                    errors.append(f"{cwhere}_quote_range_mismatch")
            if quote_hash(cite["quote"]) != cite["quote_hash"]:
                errors.append(f"{cwhere}_quote_hash_mismatch")
            contained = False
            for sp in material.get("paragraphs", []):
                if sp["char_start"] <= start and end <= sp["char_end"]:
                    if sp.get("quote_hash") == quote_hash(cite["quote"]):
                        contained = True
                        break
            if not contained:
                errors.append(f"{cwhere}_snapshot_membership_denied")
    return errors


# ---------------------------------------------------------------------------
# 内存批次账本（模拟 personal_writing_generation_batches + 服务端门禁）
# ---------------------------------------------------------------------------


class MockBatchStore:
    """线程安全的最小批次账本，行为对齐 API-CONTRACT.md。

    真实实现应使用 PostgreSQL 行锁/advisory lock 与持久化；这里仅用于离线验收。
    """

    def __init__(
        self,
        *,
        model: Optional[MockGenerationModel] = None,
        enabled: bool = True,
        allowed_routes: Optional[Set[str]] = None,
        daily_limit: int = 50,
        token_limit: int = 200_000,
    ):
        self.model = model or MockGenerationModel()
        self.enabled = enabled
        # 关键：None 才回退默认；显式 set() 表示空名单，任何路由都不允许。
        self.allowed_routes = set(ALLOWED_ROUTES) if allowed_routes is None else set(allowed_routes)
        self.daily_limit = daily_limit
        self.token_limit = token_limit
        self._lock = threading.RLock()
        self.batches: Dict[str, Dict[str, Any]] = {}
        self._user_request_index: Dict[Tuple[str, str], str] = {}
        self._cancel_request_index: Dict[Tuple[str, str], str] = {}
        self._cancel_events: Dict[str, threading.Event] = {}
        self._user_daily_batches: Dict[str, int] = {}

    # -- 内部工具 -----------------------------------------------------------

    def _get_batch_for_user(self, batch_id: str, user_id: str, writing_id: str) -> Dict[str, Any]:
        batch = self.batches.get(batch_id)
        if batch is None or batch["user_id"] != user_id or batch["writing_id"] != writing_id:
            raise MockHttpError(404, "batch_not_found", "生成批次不存在")
        return batch

    def _active_batch(self, writing_id: str) -> Optional[Dict[str, Any]]:
        for batch in self.batches.values():
            if batch["writing_id"] == writing_id and batch["status"] in ACTIVE_STATUSES:
                return batch
        return None

    @staticmethod
    def _require_validity(ctx: Dict[str, Any]) -> Dict[str, Any]:
        """授权/部署信息缺失必须停止，禁止默认 {"valid": True} 兜底。"""
        validity = ctx.get("snapshot_validity", _MISSING)
        if validity is _MISSING or not isinstance(validity, dict):
            raise MockHttpError(
                409,
                "source_invalidated",
                "快照授权状态缺失，生成已停止；请重新选择素材并确认提纲",
                {"reason": "snapshot_validity_unavailable"},
            )
        if not validity.get("valid"):
            raise MockHttpError(
                409,
                "source_invalidated",
                "素材快照已失效，生成被拒绝；请重新选择素材并确认提纲",
                {"validity": validity},
            )
        return validity

    def _user_stated_basis(self, ctx: Dict[str, Any]) -> Set[str]:
        outline = ctx.get("outline_content") or {}
        basis: Set[str] = set()
        for op in outline.get("paragraphs", []):
            if bool(
                op.get("user_stated") is True
                or op.get("user_authored") is True
                or op.get("source") == "user_stated"
                or op.get("provenance") == "user_stated"
            ):
                pid = op.get("paragraph_id")
                if isinstance(pid, str):
                    basis.add(pid)
        return basis

    def _public_batch(self, batch: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": batch["id"],
            "writing_id": batch["writing_id"],
            "client_request_id": batch["client_request_id"],
            "snapshot_id": batch["snapshot_id"],
            "snapshot_sha256": batch["snapshot_sha256"],
            "outline_version_id": batch["outline_version_id"],
            "outline_sha256": batch["outline_sha256"],
            "variants": list(batch["variants"]),
            "model_route_id": batch["model_route_id"],
            "status": batch["status"],
            "status_alias": "completed" if batch["status"] == "succeeded" else batch["status"],
            "cancelable": batch["status"] in ACTIVE_STATUSES,
            "progress": batch.get("progress"),
            "attempt_count": batch["attempt_count"],
            "error_code": batch["error_code"],
            "error_message": batch["error_message"],
            "retry_after_seconds": batch.get("retry_after_seconds"),
            "token_usage": batch["token_usage"],
            "started_at": batch["started_at"],
            "completed_at": batch["completed_at"],
            "created_at": batch["created_at"],
            "cancel_requested_at": batch["cancel_requested_at"],
            "cancelled_at": batch["cancelled_at"],
            "versions_summary": copy.deepcopy(batch.get("versions_summary", [])),
            # 仅含错误字段名/枚举（不含正文、quote、SQL 参数），便于前端与验收定位。
            "validation_errors": list(batch.get("validation_errors", [])),
        }

    def _new_batch(
        self,
        *,
        user_id: str,
        writing_id: str,
        payload: Dict[str, Any],
        digest: str,
        snapshot_sha: str,
        outline_sha: str,
        route: str,
    ) -> Dict[str, Any]:
        batch_id = "bat_" + uuid.uuid4().hex
        now = now_iso()
        batch = {
            "id": batch_id,
            "user_id": user_id,
            "writing_id": writing_id,
            "client_request_id": payload["client_request_id"],
            "request_digest": digest,
            "snapshot_id": payload["snapshot_id"],
            "snapshot_sha256": snapshot_sha,
            "outline_version_id": payload["outline_version_id"],
            "outline_sha256": outline_sha,
            "variants": list(payload.get("variants") or ["original_voice", "literary_prose"]),
            "model_route_id": route or "default",
            "status": "pending",
            "error_code": None,
            "error_message": None,
            "attempt_count": 0,
            "token_usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            "progress": {"stage": "queued", "done": 0, "total": len(payload.get("variants") or [])},
            "started_at": None,
            "completed_at": None,
            "created_at": now,
            "cancel_requested_at": None,
            "cancelled_at": None,
            "cancel_client_request_id": None,
            "versions_summary": [],
            "_cancel_event": threading.Event(),
            "_request": copy.deepcopy(payload),
        }
        self.batches[batch_id] = batch
        self._user_request_index[(user_id, payload["client_request_id"])] = batch_id
        self._cancel_events[batch_id] = batch["_cancel_event"]
        return batch

    def _fail(self, batch: Dict[str, Any], code: str, message: str, *, retry_after: Optional[int] = None) -> None:
        batch["status"] = "failed"
        batch["error_code"] = code
        batch["error_message"] = message
        batch["completed_at"] = now_iso()
        if retry_after is not None:
            batch["retry_after_seconds"] = retry_after

    def _terminate(self, batch: Dict[str, Any], status: str, code: str, message: str) -> None:
        batch["status"] = status
        batch["error_code"] = code
        batch["error_message"] = message
        batch["completed_at"] = now_iso()
        if status == "cancelled":
            batch["cancelled_at"] = now_iso()

    # -- 权威状态检查点（执行中 + 提交前） ----------------------------------

    def _checkpoint(self, batch: Dict[str, Any], ctx: Dict[str, Any]) -> Optional[Tuple[str, str, str]]:
        """返回 (status, code, message) 表示必须终止；None 表示可继续。

        每次模型调用后、每个变体开始前、最终提交前都必须调用。
        权威状态来自服务端重读（真实实现为 DB 行锁/当前事务查询），
        内存模拟器中 ctx 即该权威状态的可变镜像。
        """
        # 1) 取消意图优先（用户显式取消）。
        if batch.get("cancel_requested_at") or batch["_cancel_event"].is_set():
            return ("cancelled", "cancelled_by_user", "批次已被用户取消，未保存草稿版本")

        # 2) 账号生命周期。
        if ctx.get("account_active", True) is False or ctx.get("account_locked"):
            return ("invalidated", "account_unavailable", "账号状态已变化，批次终止且未保存草稿")

        # 3) 作品状态。
        if ctx.get("writing_status", "active") in {"deleted", "pending_cleanup"}:
            return ("invalidated", "writing_deleted", "作品已删除或进入清理，批次终止")

        # 4) 快照有效性/绑定（缺失同样视为授权不可用）。
        validity = ctx.get("snapshot_validity", _MISSING)
        if validity is _MISSING or not isinstance(validity, dict) or not validity.get("valid"):
            return ("invalidated", "source_invalidated", "素材快照在生成期间失效，批次终止且未保存草稿")
        if ctx.get("writing_snapshot_id") and ctx["writing_snapshot_id"] != batch["snapshot_id"]:
            return ("invalidated", "snapshot_mismatch", "作品绑定快照已变化，批次终止")

        # 5) 提纲版本与确认。
        outline = ctx.get("outline") or {}
        if (
            outline.get("id") != batch["outline_version_id"]
            or outline.get("sha256") != batch["outline_sha256"]
            or outline.get("is_latest") is False
            or outline.get("kind") != "outline"
        ):
            return ("failed", "outline_stale", "提纲在生成期间发生变化，批次终止，请重新确认")
        confirmation = ctx.get("confirmation") or {}
        if not confirmation.get("matched"):
            return ("failed", "outline_not_confirmed", "提纲确认在生成期间失效，批次终止")
        return None

    # -- 生成入口 -----------------------------------------------------------

    def submit(
        self,
        *,
        user_id: str,
        writing_id: str,
        payload: Dict[str, Any],
        context: Optional[Dict[str, Any]] = None,
    ) -> Tuple[int, Dict[str, Any], bool]:
        """返回 (http_status, body, replay)。context 模拟服务端预检与权威状态。"""
        ctx = context or {}
        with self._lock:
            if not isinstance(payload, dict):
                raise MockHttpError(400, "invalid_request", "请求体必须是对象")
            unknown = sorted(set(payload) - ALLOWED_PAYLOAD_FIELDS)
            if unknown:
                raise MockHttpError(400, "invalid_request", f"不支持的字段：{', '.join(unknown)}")

            request_id = payload.get("client_request_id")
            if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", request_id):
                raise MockHttpError(400, "invalid_request", "client_request_id 不合法")
            digest = canonical_digest(payload)

            # 账号生命周期（A2 同口径）：注销后迟到写拒绝；该类 4xx 不落批次。
            if ctx.get("account_active", True) is False:
                raise MockHttpError(403, "account_not_found", "账号不存在或已注销")
            if ctx.get("account_locked"):
                raise MockHttpError(423, "account_locked", "账号操作进行中，请稍后重试")

            # 幂等重放（先于大部分预检，对齐现有服务顺序：归属→查重→参数）。
            existing_id = self._user_request_index.get((user_id, request_id))
            if existing_id:
                existing = self.batches[existing_id]
                if existing["writing_id"] != writing_id or existing["outline_version_id"] != payload.get(
                    "outline_version_id"
                ):
                    raise MockHttpError(
                        409, "idempotency_scope_conflict", "同一 client_request_id 已用于其他作品或提纲版本"
                    )
                if existing["request_digest"] != digest:
                    raise MockHttpError(409, "idempotency_conflict", "同一 client_request_id 的请求内容不一致")
                # P0-1：来源失效后重放封存，不返回原批次结果。
                self._require_validity(ctx)
                # 开关关闭时的 503 失败批次，同键重放保持同一错误语义。
                if (
                    existing["status"] == "failed"
                    and existing["error_code"] == "model_unavailable"
                    and not self.enabled
                ):
                    raise MockHttpError(
                        503,
                        "model_unavailable",
                        "模型生成当前未开放，未产生草稿版本；提纲与人工编辑仍可保存和导出",
                        {"batch": self._public_batch(existing), "replay": True},
                    )
                return 200, {"batch": self._public_batch(existing), "replay": True}, True

            # 参数校验。
            snapshot_id = payload.get("snapshot_id")
            outline_version_id = payload.get("outline_version_id")
            outline_sha = payload.get("outline_sha256")
            if not isinstance(snapshot_id, str) or not snapshot_id.strip():
                raise MockHttpError(400, "snapshot_required", "生成必须绑定 snapshot_id")
            if not isinstance(outline_version_id, str) or not outline_version_id.strip():
                raise MockHttpError(400, "outline_version_required", "生成必须绑定 outline_version_id")
            if not _hex64(outline_sha):
                raise MockHttpError(400, "invalid_sha256", "outline_sha256 必须是 64 位十六进制摘要")

            variants = payload.get("variants") or list(SUPPORTED_VARIANTS)
            if (
                not isinstance(variants, list)
                or not variants
                or any(v not in SUPPORTED_VARIANTS for v in variants)
            ):
                raise MockHttpError(400, "invalid_variants", "variants 仅支持 original_voice / literary_prose")

            # 路由白名单：显式空集合也必须拒绝（不得回退默认）。
            route = payload.get("model_route") or "default"
            if route not in self.allowed_routes:
                raise MockHttpError(400, "external_provider_not_allowed", "当前仅允许受控本地路由；外部模型路由未开放")

            # 作品状态与快照绑定。
            if ctx.get("writing_status", "active") in {"deleted", "pending_cleanup"}:
                raise MockHttpError(409, "generation_not_allowed_in_state", "作品当前状态不允许生成",
                                    {"writing_status": ctx.get("writing_status")})
            if ctx.get("writing_snapshot_id") and ctx["writing_snapshot_id"] != snapshot_id:
                raise MockHttpError(409, "snapshot_mismatch", "请求快照与写作绑定快照不一致")

            # 授权/部署信息缺失或失效：停止且不调用模型。
            self._require_validity(ctx)

            outline = ctx.get("outline") or {}
            if outline.get("kind", "outline") != "outline":
                raise MockHttpError(409, "outline_not_current", "只能基于提纲版本生成")
            if outline.get("id") != outline_version_id or outline.get("sha256") != outline_sha:
                raise MockHttpError(409, "outline_stale", "提纲内容已变化，请重新确认最新提纲",
                                    {"current_outline_version": outline.get("version")})
            if outline.get("is_latest") is False:
                raise MockHttpError(409, "outline_stale", "提纲版本不是最新版本，请重新确认")

            confirmation = ctx.get("confirmation") or {"matched": True, "reasons": []}
            if not confirmation.get("matched"):
                code = "outline_not_confirmed"
                if "source_invalidated" in confirmation.get("reasons", []):
                    code = "source_invalidated"
                raise MockHttpError(409, code, "提纲确认已失效或尚未确认，不能生成；请重新确认提纲",
                                    {"reasons": confirmation.get("reasons", [])})

            # 配额（在创建批次前）。
            used = ctx.get("quota_used")
            if used is None:
                used = self._user_daily_batches.get(user_id, 0)
            if used >= self.daily_limit:
                raise MockHttpError(429, "generation_quota_exceeded", "今日生成批次配额已用尽",
                                    {"quota_scope": "personal_user", "reset_at": "next-day"})

            # 并发锁：同作品仅一个非终态批次。
            active = self._active_batch(writing_id)
            if active is not None:
                raise MockHttpError(
                    409,
                    "generation_in_progress",
                    "该作品已有生成批次进行中，请先等待或取消",
                    {"batch_id": active["id"],
                     "poll_url": f"/api/personal/writings/{writing_id}/generation-batches/{active['id']}"},
                )

            # 开关关闭：兼容现状——落 failed 批次后 503，不调用模型、不产版本。
            batch = self._new_batch(
                user_id=user_id,
                writing_id=writing_id,
                payload=payload,
                digest=digest,
                snapshot_sha=ctx.get("snapshot_sha256", "0" * 64),
                outline_sha=outline_sha,
                route=route,
            )
            self._user_daily_batches[user_id] = used + 1
            if not self.enabled:
                self._fail(batch, "model_unavailable",
                           "模型生成当前未开放，未产生草稿版本；提纲与人工编辑仍可保存和导出")
                raise MockHttpError(503, "model_unavailable",
                                    "模型生成当前未开放，未产生草稿版本；提纲与人工编辑仍可保存和导出",
                                    {"batch": self._public_batch(batch), "replay": False})

        # 模型调用在锁外执行（模拟真实 worker/协程事务外调用），避免阻塞取消与查询。
        self._run_batch(batch, ctx)
        with self._lock:
            status = 202 if batch["status"] in ACTIVE_STATUSES else 200
            return status, {"batch": self._public_batch(batch), "replay": False}, False

    # -- 执行（同步模拟；真实实现为 worker/协程，事务外调用模型） -------------

    def _run_batch(self, batch: Dict[str, Any], ctx: Dict[str, Any]) -> None:
        batch["status"] = "running"
        batch["started_at"] = now_iso()
        batch["attempt_count"] += 1
        batch["progress"] = {"stage": "generating", "done": 0, "total": len(batch["variants"])}
        cancel_event = batch["_cancel_event"]
        request = {
            **batch["_request"],
            "outline": ctx.get("outline_content") or {"title": "合成提纲", "paragraphs": []},
            "materials": ctx.get("materials", []),
        }
        user_stated_basis = self._user_stated_basis(ctx)
        try:
            outputs: Dict[str, Dict[str, Any]] = {}
            for idx, variant in enumerate(batch["variants"]):
                # 变体开始前检查点（取消/撤回/提纲变化）。
                terminal = self._checkpoint(batch, ctx)
                if terminal is not None:
                    self._terminate(batch, *terminal)
                    return

                output = self.model.generate(request, variant, cancel_event=cancel_event)

                # 模型返回后、校验前再次检查点（覆盖“调用期间撤回/取消”）。
                terminal = self._checkpoint(batch, ctx)
                if terminal is not None:
                    self._terminate(batch, *terminal)
                    return

                errors = validate_generation_output(
                    output,
                    snapshot_id=batch["snapshot_id"],
                    materials=ctx.get("materials", []),
                    user_stated_base_ids=user_stated_basis,
                )
                if errors:
                    code = "citation_invalid" if any(
                        "citation" in e or "membership" in e or "user_stated" in e for e in errors
                    ) else "output_schema_invalid"
                    self._fail(batch, code, "生成结果未通过来源或结构校验，未保存草稿版本")
                    batch["validation_errors"] = errors[:20]  # 仅错误字段名/枚举，不含正文
                    return

                # refused/partial 规则：只有顶层 status=ok 且通过校验的变体才算成功。
                # 任一变体失败/拒绝，整批原子失败，不产生任何版本。
                if output.get("status") == "refused":
                    self._fail(batch, "generation_refused", "模型拒答或素材不足，未生成草稿版本")
                    return
                if output.get("status") != "ok":
                    self._fail(batch, "output_partial", "生成结果为部分完成，按整批原子规则不保存草稿版本")
                    return

                outputs[variant] = output
                batch["progress"] = {"stage": "generating", "done": idx + 1, "total": len(batch["variants"])}

            # 最终提交前权威复核（账号/作品/快照/提纲/确认/取消）。
            terminal = self._checkpoint(batch, ctx)
            if terminal is not None:
                self._terminate(batch, *terminal)
                return

            # 全部变体成功：统一构建版本摘要（真实实现同一事务 INSERT 全部版本+links）。
            versions = []
            for v_idx, variant in enumerate(batch["variants"]):
                output = outputs[variant]
                versions.append(
                    {
                        "id": f"ver_{batch['id']}_{v_idx}",
                        "version": 3 + v_idx,
                        "kind": "draft",
                        "variant": variant,
                        "parent_version_id": batch["outline_version_id"],
                        "paragraph_count": len(output["paragraphs"]),
                        "content_sha256": hashlib.sha256(
                            json.dumps(output, ensure_ascii=False, sort_keys=True).encode("utf-8")
                        ).hexdigest(),
                        "generation_batch_id": batch["id"],
                        "created_at": now_iso(),
                    }
                )
            batch["versions_summary"] = versions
            batch["status"] = "succeeded"
            batch["completed_at"] = now_iso()
            batch["progress"] = {"stage": "completed", "done": len(batch["variants"]),
                                  "total": len(batch["variants"])}
            batch["token_usage"] = {"prompt_tokens": 1200, "completion_tokens": 800, "total_tokens": 2000}
        except ModelCancelled:
            self._terminate(batch, "cancelled", "cancelled_by_user", "批次已取消，未保存草稿版本")
        except MockModelError as exc:
            retry_after = 30 if exc.code == "model_rate_limited" else None
            self._fail(batch, exc.code, exc.message, retry_after=retry_after)
        finally:
            batch.pop("_cancel_event", None)

    # -- 查询与取消 ---------------------------------------------------------

    def get_batch(self, *, user_id: str, writing_id: str, batch_id: str) -> Dict[str, Any]:
        with self._lock:
            batch = self._get_batch_for_user(batch_id, user_id, writing_id)
            return {"batch": self._public_batch(batch),
                    "versions_summary": copy.deepcopy(batch.get("versions_summary", []))}

    def cancel_batch(
        self,
        *,
        user_id: str,
        writing_id: str,
        batch_id: str,
        client_request_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            # 取消请求自身的幂等键：同键重放同一取消结果。
            if client_request_id:
                indexed_id = self._cancel_request_index.get((user_id, client_request_id))
                if indexed_id is not None:
                    replay_batch = self._get_batch_for_user(indexed_id, user_id, writing_id)
                    return {"batch": self._public_batch(replay_batch), "replay": True}

            batch = self._get_batch_for_user(batch_id, user_id, writing_id)

            if batch["status"] in TERMINAL_STATUSES:
                # 兼容旧调用：取消键与生成键相同视为同意图重放；异键取消终态 409。
                if client_request_id and batch.get("client_request_id") == client_request_id:
                    return {"batch": self._public_batch(batch), "replay": True}
                raise MockHttpError(409, "batch_not_cancelable", "批次已结束，不能取消",
                                    {"status": batch["status"]})

            if client_request_id:
                self._cancel_request_index[(user_id, client_request_id)] = batch_id
                batch["cancel_client_request_id"] = client_request_id
            batch["cancel_requested_at"] = now_iso()
            event = self._cancel_events.get(batch_id)
            if event is not None:
                event.set()
            if batch["status"] == "pending":
                self._terminate(batch, "cancelled", "cancelled_by_user", "批次已取消，未保存草稿版本")
            # running：由 _run_batch 检查点收敛为 cancelled。
            return {"batch": self._public_batch(batch), "replay": False}

    # -- 重启/中断恢复（模拟新实例从持久化账本收敛） -------------------------

    def export_state(self) -> Dict[str, Any]:
        """导出可序列化账本（去除线程事件与内存执行态），用于模拟进程重启。"""
        with self._lock:
            batches = []
            for batch in self.batches.values():
                item = {k: v for k, v in batch.items() if not k.startswith("_")}
                batches.append(item)
            return {
                "batches": batches,
                "user_request_index": [list(k) + [v] for k, v in self._user_request_index.items()],
                "cancel_request_index": [list(k) + [v] for k, v in self._cancel_request_index.items()],
                "user_daily_batches": dict(self._user_daily_batches),
            }

    @classmethod
    def restore_state(
        cls,
        state: Dict[str, Any],
        *,
        model: Optional[MockGenerationModel] = None,
        enabled: bool = True,
        allowed_routes: Optional[Set[str]] = None,
    ) -> "MockBatchStore":
        store = cls(model=model, enabled=enabled, allowed_routes=allowed_routes)
        for item in state.get("batches", []):
            batch = copy.deepcopy(item)
            batch["_cancel_event"] = threading.Event()
            batch["_request"] = {}
            store.batches[batch["id"]] = batch
            store._cancel_events[batch["id"]] = batch["_cancel_event"]
        for row in state.get("user_request_index", []):
            user_id, request_id, batch_id = row
            store._user_request_index[(user_id, request_id)] = batch_id
        for row in state.get("cancel_request_index", []):
            user_id, request_id, batch_id = row
            store._cancel_request_index[(user_id, request_id)] = batch_id
        store._user_daily_batches = dict(state.get("user_daily_batches", {}))
        return store

    def recover_interrupted(self) -> int:
        """启动/惰性回收：pending/running 等不到执行协程的批次置 failed/stale。

        已终态批次（含 failed/cancelled/invalidated/succeeded）保持不变。
        返回回收数量。
        """
        recovered = 0
        with self._lock:
            for batch in self.batches.values():
                if batch["status"] in ACTIVE_STATUSES:
                    self._fail(batch, "stale_batch_reclaimed",
                               "批次因进程中断被回收，请使用新的请求幂等键重试")
                    recovered += 1
        return recovered


# ---------------------------------------------------------------------------
# 离线 demo
# ---------------------------------------------------------------------------


def _demo() -> int:
    snapshot_id = "snap-b2b00-demo"
    materials = [
        make_material(
            snapshot_id=snapshot_id,
            note_id="note-a",
            note_version=1,
            note_text="合成笔记A：周末在南京老门东散步，看到城墙下的梧桐叶。",
            paragraph_id="p-a1",
        ),
        make_material(
            snapshot_id=snapshot_id,
            note_id="note-b",
            note_version=2,
            note_text="合成笔记B：咖啡馆的手冲带有柑橘和蜂蜜香气。",
            paragraph_id="p-b1",
        ),
    ]
    outline = {
        "title": "合成周末随笔",
        "paragraphs": [
            {"paragraph_id": "o1", "role": "heading", "text": "一、城墙与梧桐"},
            {"paragraph_id": "o2", "role": "paragraph", "text": "老门东的午后", "source_hints": [
                {"note_id": "note-a", "note_version": 1, "paragraph_id": "p-a1"}
            ]},
            {"paragraph_id": "o3", "role": "paragraph", "text": "咖啡与香气", "source_hints": [
                {"note_id": "note-b", "note_version": 2, "paragraph_id": "p-b1"}
            ]},
        ],
    }
    store = MockBatchStore()
    payload = {
        "client_request_id": "gen-demo-0001",
        "snapshot_id": snapshot_id,
        "outline_version_id": "ver-outline-1",
        "outline_sha256": "a" * 64,
        "variants": ["original_voice"],
        "model_route": "default",
    }
    context = {
        "snapshot_validity": {"valid": True},
        "snapshot_sha256": "b" * 64,
        "writing_snapshot_id": snapshot_id,
        "outline": {"id": "ver-outline-1", "sha256": "a" * 64, "is_latest": True,
                    "kind": "outline", "version": 1},
        "confirmation": {"matched": True, "reasons": []},
        "materials": materials,
        "outline_content": outline,
    }
    status, body, replay = store.submit(user_id="u-a", writing_id="wri-demo", payload=payload, context=context)
    print("HTTP", status, "replay=", replay)
    print(json.dumps(body, ensure_ascii=False, indent=2))
    detail = store.get_batch(user_id="u-a", writing_id="wri-demo", batch_id=body["batch"]["id"])
    print("versions:", [v["variant"] for v in detail["versions_summary"]])
    print("mock_model demo OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(_demo())
