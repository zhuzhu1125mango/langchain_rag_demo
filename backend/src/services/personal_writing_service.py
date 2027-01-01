"""P3a 文章与提纲持久化服务（本轮不调用任何模型）。

职责：
- 写作对象、不可变版本、提纲确认审计、生成批次的持久化与幂等重放；
- 从 P2a 素材快照确定性整理提纲 v1（不调用模型）；
- 保存/编辑永远新增版本，父版本与来源链接可追溯，不原地覆盖；
- 确认与生成前统一重算快照有效性、提纲版本一致性；
- 版本读取、来源可用性解析与 Markdown/JSON 导出（失效来源不返回已删原文）。

隐私：只处理合成/本人数据；不把正文写入日志或通用 Trace。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from src.models.personal_memory import PersonalMaterialSnapshotItem, PersonalSourceLink
from src.models.personal_note import PersonalNote, PersonalNoteRevision
from src.models.personal_writing import (
    PersonalOutlineConfirmation,
    PersonalWriting,
    PersonalWritingGenerationBatch,
    PersonalWritingVersion,
)
from src.services import personal_generation_config as gen_config
from src.services import personal_generation_provider as gen_provider
from src.services import personal_generation_validation as gen_validation
from src.services import personal_memory_service as mem
from src.services import personal_source_governance as governance

logger = logging.getLogger("rag_system")

SPACE_KEY = "personal"
MAX_PARAGRAPHS = 200
MAX_TITLE_LEN = 200
_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_PARAGRAPH_ID_NAMESPACE = uuid.UUID("7c2f9a41-3b6e-4d8a-9f21-6e0c5b7a1d93")
_ACTIVE_STATUSES = {"draft", "ready", "archived"}
_ROLES = {"heading", "paragraph", "quote"}
_VARIANTS = {"original_voice", "literary_prose"}
_ALLOWED_MODEL_ROUTES = {None, "", "default", "local"}

# P0-1 段落来源属性：
# - auto_heading/auto_excerpt：由快照确定性生成的自动派生内容（标题/原句摘录）；
# - rewritten_pending_review：沿用段落 ID 但事实文案已被用户改写，证据不自动继承；
# - user：用户手写；user_stated：用户显式声明为本人陈述（不挂原文证据）。
PROV_AUTO_HEADING = "auto_heading"
PROV_AUTO_EXCERPT = "auto_excerpt"
PROV_REWRITTEN = "rewritten_pending_review"
PROV_USER = "user"
PROV_USER_STATED = "user_stated"
AUTO_DERIVED_PROVENANCE = {
    PROV_AUTO_HEADING,
    PROV_AUTO_EXCERPT,
    PROV_REWRITTEN,
}
TOMBSTONE_TEXT = "［来源已撤回或删除，自动摘录已清除］"
PRESERVE_WARNING = (
    "该作品已由你明确选择保留为独立稿，可能包含已撤回或删除来源的原文内容；"
    "如不再需要，请再次执行清除或删除作品。"
)
PENDING_DECISION_WARNING = (
    "关联来源已撤回或删除：自动摘录已在读取与导出时遮蔽。"
    "请选择“清除自动副本”或“解除引用并保留为独立稿”。"
)
CLEANUP_STATUSES = {
    "none",
    "pending",
    "cleaned",
    "failed",
    "pending_decision",
    "preserved",
}
OP_CREATE = "create_writing"
OP_OUTLINE = "save_outline"
OP_VERSION = "save_version"
OP_CONFIRM = "confirm_outline"
OP_GENERATE = "generate"


class PersonalWritingError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        extra: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.extra = extra or {}


class WritingResult:
    def __init__(self, status_code: int, body: Dict[str, Any], replay: bool = False):
        self.status_code = status_code
        self.body = body
        self.replay = replay


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: Optional[datetime]) -> Optional[str]:
    return mem._iso(value)


def _require_request_id(payload: Dict[str, Any]) -> str:
    return mem._require_request_id(payload)


def _request_digest(payload: Dict[str, Any]) -> str:
    return mem._request_digest(payload)


def _require_hex64(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _HEX64_RE.fullmatch(value.strip()):
        raise PersonalWritingError(400, "invalid_sha256", f"{field} 必须是 64 位十六进制摘要")
    return value.strip().lower()


# ---------------------------------------------------------------------------
# 规范化与摘要
# ---------------------------------------------------------------------------


def _normalize_title(value: Any) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise PersonalWritingError(400, "invalid_title", "title 必须是字符串")
    title = value.strip()
    if not title:
        return None
    if len(title) > MAX_TITLE_LEN:
        raise PersonalWritingError(400, "invalid_title", f"title 最长 {MAX_TITLE_LEN} 字符")
    return title


def _normalize_paragraphs(raw: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise PersonalWritingError(400, "empty_paragraphs", "正文/提纲段落不能为空")
    if len(raw) > MAX_PARAGRAPHS:
        raise PersonalWritingError(
            400, "too_many_paragraphs", f"最多 {MAX_PARAGRAPHS} 段，请拆分或精简"
        )
    paragraphs: List[Dict[str, Any]] = []
    seen_ids: Dict[str, int] = {}
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise PersonalWritingError(400, "invalid_paragraph", f"第 {index + 1} 段必须是对象")
        text = item.get("text")
        if not isinstance(text, str) or not text.strip():
            raise PersonalWritingError(
                400, "paragraph_text_required", f"第 {index + 1} 段文本不能为空"
            )
        role = item.get("role") or "paragraph"
        if role not in _ROLES:
            raise PersonalWritingError(400, "invalid_role", f"第 {index + 1} 段 role 非法")
        paragraph_id = item.get("paragraph_id")
        if paragraph_id is not None:
            if not isinstance(paragraph_id, str) or not paragraph_id.strip() or len(paragraph_id) > 64:
                raise PersonalWritingError(
                    400, "invalid_paragraph_id", f"第 {index + 1} 段 paragraph_id 非法"
                )
            paragraph_id = paragraph_id.strip()
            # P1-3：同一版本内禁止重复 paragraph_id（含把两段映射到同一父段落的矛盾身份）。
            if paragraph_id in seen_ids:
                raise PersonalWritingError(
                    400,
                    "duplicate_paragraph_id",
                    f"第 {seen_ids[paragraph_id] + 1} 段与第 {index + 1} 段使用了相同的 "
                    "paragraph_id；每段必须有唯一身份，不能把两段合并到同一来源段落",
                )
            seen_ids[paragraph_id] = index
        normalized = {
            "paragraph_id": paragraph_id,
            "role": role,
            "text": text.strip(),
        }
        derived = item.get("derived_from_paragraph_id")
        if derived is not None:
            if not isinstance(derived, str) or not derived.strip() or len(derived) > 64:
                raise PersonalWritingError(
                    400, "invalid_paragraph_id", "derived_from_paragraph_id 非法"
                )
            normalized["derived_from_paragraph_id"] = derived.strip()
        # 用户显式声明该段为本人陈述：即使沿用旧 ID 也不继承原文 evidence。
        if item.get("user_stated") is True or item.get("statement_type") == "user_stated":
            normalized["user_stated"] = True
        # R20：逐段采纳可携带“来源草稿版本 + 链接 ID”定位提示；仅作服务端复核输入，
        # 不代表客户端可指定来源原文。保存前由 _resolve_adoption_lineage_hints 校验，
        # 随后从持久化段落中移除，绝不原样存入 content_json。
        source_version_id = item.get("source_version_id")
        if isinstance(source_version_id, str) and source_version_id.strip():
            normalized["source_version_id"] = source_version_id.strip()[:36]
        source_link_id = item.get("source_link_id")
        if isinstance(source_link_id, str) and source_link_id.strip():
            normalized["source_link_id"] = source_link_id.strip()[:64]
        paragraphs.append(normalized)
    return paragraphs


def _validate_paragraph_identity(
    paragraphs: List[Dict[str, Any]],
    parent_paragraphs: Sequence[Dict[str, Any]],
) -> None:
    """P1-3：拒绝相互矛盾的衍生关系（同段同时声明两个不同父段落身份）。"""
    parent_ids = {
        p.get("paragraph_id")
        for p in parent_paragraphs
        if isinstance(p, dict) and p.get("paragraph_id")
    }
    for index, paragraph in enumerate(paragraphs):
        pid = paragraph.get("paragraph_id")
        derived = paragraph.get("derived_from_paragraph_id")
        if pid and derived and pid != derived and pid in parent_ids and derived in parent_ids:
            raise PersonalWritingError(
                400,
                "contradictory_paragraph_relation",
                f"第 {index + 1} 段同时以 paragraph_id 与 derived_from_paragraph_id "
                "指向两个不同的父段落，衍生关系矛盾；请只保留一个身份",
            )


def _fill_paragraph_ids(
    paragraphs: List[Dict[str, Any]], writing_id: str, version: int
) -> None:
    for index, paragraph in enumerate(paragraphs):
        if not paragraph.get("paragraph_id"):
            paragraph["paragraph_id"] = str(
                uuid.uuid5(_PARAGRAPH_ID_NAMESPACE, f"{writing_id}:{version}:{index}")
            )


def content_sha256(title: Optional[str], paragraphs: Sequence[Dict[str, Any]]) -> str:
    canonical = {
        "title": (title or "").strip(),
        "paragraphs": [
            {
                "paragraph_id": p.get("paragraph_id"),
                "role": p.get("role", "paragraph"),
                "text": p.get("text", ""),
            }
            for p in paragraphs
        ],
    }
    raw = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 序列化
# ---------------------------------------------------------------------------


def _writing_dict(row: PersonalWriting) -> Dict[str, Any]:
    warning = None
    if row.preservation_decision == "keep_independent":
        warning = PRESERVE_WARNING
    elif row.derived_cleanup_status == "pending_decision":
        warning = PENDING_DECISION_WARNING
    return {
        "id": row.id,
        "user_id": row.user_id,
        "space_key": row.space_key,
        "title": row.title,
        "status": row.status,
        "current_version": int(row.current_version or 0),
        "source_snapshot_id": row.source_snapshot_id,
        "derived_cleanup_status": row.derived_cleanup_status or "none",
        "derived_cleanup_attempts": int(row.derived_cleanup_attempts or 0),
        "derived_cleanup_last_error": row.derived_cleanup_last_error,
        "derived_cleaned_at": _iso(row.derived_cleaned_at),
        "preservation_decision": row.preservation_decision,
        "derived_cleanup_detail": row.derived_cleanup_detail,
        "warning": warning,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
        "deleted_at": _iso(row.deleted_at),
    }


def _version_dict(row: PersonalWritingVersion) -> Dict[str, Any]:
    content = row.content_json or {}
    paragraphs = content.get("paragraphs", []) if isinstance(content, dict) else []
    return {
        "id": row.id,
        "writing_id": row.writing_id,
        "version": int(row.version),
        "parent_version_id": row.parent_version_id,
        "kind": row.kind,
        "variant": row.variant,
        "title": content.get("title"),
        "paragraphs": paragraphs,
        "content_sha256": row.content_sha256,
        "source_snapshot_id": row.source_snapshot_id,
        "generation_batch_id": row.generation_batch_id,
        "created_at": _iso(row.created_at),
    }


def _version_summary(row: PersonalWritingVersion) -> Dict[str, Any]:
    content = row.content_json or {}
    return {
        "id": row.id,
        "version": int(row.version),
        "parent_version_id": row.parent_version_id,
        "kind": row.kind,
        "variant": row.variant,
        "title": content.get("title") if isinstance(content, dict) else None,
        "paragraph_count": len(content.get("paragraphs", [])) if isinstance(content, dict) else 0,
        "content_sha256": row.content_sha256,
        "generation_batch_id": row.generation_batch_id,
        "created_at": _iso(row.created_at),
    }


def _confirmation_dict(row: PersonalOutlineConfirmation) -> Dict[str, Any]:
    return {
        "id": row.id,
        "writing_id": row.writing_id,
        "outline_version_id": row.outline_version_id,
        "outline_version": int(row.outline_version),
        "outline_sha256": row.outline_sha256,
        "snapshot_id": row.snapshot_id,
        "snapshot_sha256": row.snapshot_sha256,
        "confirmed_at": _iso(row.confirmed_at),
    }


_BATCH_STATUS_ALIAS = {"succeeded": "completed", "pending": "queued"}
_BATCH_ACTIVE_STATUSES = {"pending", "running"}
# 输出类失败按 API-CONTRACT 统一为 409（批次仍落 failed 账本）。
_BATCH_OUTPUT_HTTP = {
    "model_refused": 409,
    "generation_refused": 409,
    "output_partial": 409,
    "output_schema_invalid": 409,
    "citation_invalid": 409,
    "model_invalid_response": 409,
    "model_persist_failed": 502,
}


def _batch_dict(row: PersonalWritingGenerationBatch) -> Dict[str, Any]:
    token_usage = {
        "prompt_tokens": row.prompt_tokens or 0,
        "completion_tokens": row.completion_tokens or 0,
        "total_tokens": row.total_tokens or 0,
    }
    if row.estimated_cost_micros is not None:
        token_usage["estimated_cost_micros"] = row.estimated_cost_micros
    return {
        "id": row.id,
        "writing_id": row.writing_id,
        "client_request_id": row.client_request_id,
        "snapshot_id": row.snapshot_id,
        "snapshot_sha256": row.snapshot_sha256,
        "outline_version_id": row.outline_version_id,
        "outline_sha256": row.outline_sha256,
        "variants": list(row.variants or []),
        "model_route_id": row.model_route_id,
        "status": row.status,
        "status_alias": _BATCH_STATUS_ALIAS.get(row.status, row.status),
        "cancelable": row.status in _BATCH_ACTIVE_STATUSES,
        "progress": row.progress if isinstance(row.progress, dict) else None,
        "attempt_count": int(row.attempt_count or 0),
        "error_code": row.error_code,
        "error_message": row.error_message,
        "retry_after_seconds": None,
        "token_usage": token_usage,
        "poll_url": (
            f"/api/personal/writings/{row.writing_id}/generation-batches/{row.id}"
        ),
        "started_at": _iso(row.started_at),
        "completed_at": _iso(row.completed_at),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
        "cancel_request_id": row.cancel_request_id,
        "cancel_requested_at": _iso(row.cancel_requested_at),
        "cancelled_at": _iso(row.cancelled_at),
        "cancel_reason_code": row.cancel_reason_code,
        # 仅允许错误字段名/枚举（B2b-02 填充），绝不放正文/quote/SQL 参数。
        "validation_errors": list((row.progress or {}).get("validation_errors", []))
        if isinstance(row.progress, dict)
        else [],
    }


# ---------------------------------------------------------------------------
# 加载与校验
# ---------------------------------------------------------------------------


async def _load_writing(
    db: Any,
    *,
    user_id: str,
    writing_id: str,
    lock: bool = False,
) -> PersonalWriting:
    stmt = select(PersonalWriting).where(
        PersonalWriting.id == str(writing_id),
        PersonalWriting.user_id == str(user_id),
        PersonalWriting.space_key == SPACE_KEY,
    )
    if lock:
        try:
            stmt = stmt.with_for_update()
        except Exception:  # noqa: BLE001 - SQLite 等方言不支持行锁
            pass
    row = (await db.execute(stmt)).scalars().first()
    if row is None or row.status not in _ACTIVE_STATUSES:
        # 跨账号、不存在、pending_cleanup/deleted 统一 404，不泄露存在性
        raise PersonalWritingError(404, "not_found", "写作对象不存在")
    return row


async def _load_version(
    db: Any,
    writing: PersonalWriting,
    *,
    version: Optional[int] = None,
    version_id: Optional[str] = None,
) -> PersonalWritingVersion:
    stmt = select(PersonalWritingVersion).where(
        PersonalWritingVersion.writing_id == writing.id,
        PersonalWritingVersion.user_id == writing.user_id,
    )
    if version is not None:
        stmt = stmt.where(PersonalWritingVersion.version == int(version))
    elif version_id is not None:
        stmt = stmt.where(PersonalWritingVersion.id == str(version_id))
    else:
        raise PersonalWritingError(400, "version_required", "必须指定版本")
    row = (await db.execute(stmt)).scalars().first()
    if row is None:
        raise PersonalWritingError(404, "version_not_found", "版本不存在")
    return row


async def _resolve_request_parent(
    db: Any, writing: PersonalWriting, payload: Dict[str, Any]
) -> Optional[PersonalWritingVersion]:
    """解析本次保存的实际编辑底稿：显式 parent_version_id 优先，缺省最新版本。"""
    parent_id = payload.get("parent_version_id") if isinstance(payload, dict) else None
    if parent_id:
        return await _load_version(db, writing, version_id=parent_id)
    return await _latest_version(db, writing)


async def _latest_version(db: Any, writing: PersonalWriting) -> Optional[PersonalWritingVersion]:
    return (
        await db.execute(
            select(PersonalWritingVersion)
            .where(PersonalWritingVersion.writing_id == writing.id)
            .order_by(PersonalWritingVersion.version.desc())
            .limit(1)
        )
    ).scalars().first()


async def _latest_outline(db: Any, writing: PersonalWriting) -> Optional[PersonalWritingVersion]:
    return (
        await db.execute(
            select(PersonalWritingVersion)
            .where(
                PersonalWritingVersion.writing_id == writing.id,
                PersonalWritingVersion.kind == "outline",
            )
            .order_by(PersonalWritingVersion.version.desc())
            .limit(1)
        )
    ).scalars().first()


async def _latest_confirmation(
    db: Any, writing_id: str
) -> Optional[PersonalOutlineConfirmation]:
    return (
        await db.execute(
            select(PersonalOutlineConfirmation)
            .where(PersonalOutlineConfirmation.writing_id == str(writing_id))
            .order_by(
                PersonalOutlineConfirmation.confirmed_at.desc(),
                PersonalOutlineConfirmation.id.desc(),
            )
            .limit(1)
        )
    ).scalars().first()


async def _snapshot_state(
    db: Any, writing: PersonalWriting, *, persist: bool = True
) -> tuple[Optional[Any], Dict[str, Any]]:
    if not writing.source_snapshot_id:
        # R7 安全恢复产生的独立手稿不绑定任何来源快照，视为无来源约束，
        # 不能被当作“快照缺失/来源失效”再次封锁。
        detail = writing.derived_cleanup_detail or {}
        if isinstance(detail, dict) and detail.get("independent_manual") is True:
            return None, {"valid": True, "invalid_items": [], "reason": "independent_manual"}
        return None, {"valid": False, "invalid_items": [], "reason": "snapshot_missing"}
    snapshot = await mem._load_snapshot_row(
        db, user_id=writing.user_id, snapshot_id=writing.source_snapshot_id
    )
    if snapshot is None:
        return None, {"valid": False, "invalid_items": [], "reason": "snapshot_missing"}
    if persist:
        # 与快照详情/删除事务共用权威解析：动态失效先落标记，再按快照级口径解析。
        validity, _items = await mem.resolve_snapshot_view(db, snapshot)
    else:
        validity, _items = await mem._resolve_snapshot_content(db, snapshot)
    return snapshot, validity


def _snapshot_invalid(validity: Dict[str, Any]) -> bool:
    return not bool(validity.get("valid"))


async def _collect_source_titles(
    db: Any,
    writing: PersonalWriting,
    versions: Optional[Sequence[PersonalWritingVersion]] = None,
) -> set:
    """收集本作品来源笔记标题（含已删除/修订历史与旧提纲 ``素材：标题`` 兜底）。

    仅用于读时/清理时的来源标题匹配；收集不到时，生成草稿标题仍按结构规则无条件治理。
    """
    titles: set = set()
    note_ids: set = set()
    if writing.source_snapshot_id:
        item_rows = (
            await db.execute(
                select(PersonalMaterialSnapshotItem.note_id).where(
                    PersonalMaterialSnapshotItem.snapshot_id == writing.source_snapshot_id,
                    PersonalMaterialSnapshotItem.user_id == str(writing.user_id),
                )
            )
        ).scalars().all()
        note_ids.update(str(nid) for nid in item_rows if nid)
    if note_ids:
        # 笔记主表不存标题；标题只在不可变修订中。永久删除会清除修订行，
        # 此时由下方旧提纲/旧版本标题兜底。
        for value in (
            await db.execute(
                select(PersonalNoteRevision.title).where(
                    PersonalNoteRevision.note_id.in_(note_ids)
                )
            )
        ).scalars().all():
            if isinstance(value, str) and value.strip():
                titles.add(value.strip())
    if versions is None:
        versions = list(
            (
                await db.execute(
                    select(PersonalWritingVersion)
                    .where(PersonalWritingVersion.writing_id == writing.id)
                    .order_by(PersonalWritingVersion.version.asc())
                )
            )
            .scalars()
            .all()
        )
    # 旧版初始提纲把笔记标题拼进 auto_heading（“素材：{title}”），删除后作为兜底来源。
    trusted_title = governance.trusted_work_title(getattr(writing, "title", None))
    for version in versions or []:
        content = version.content_json if isinstance(version.content_json, dict) else {}
        # 旧版本可能已把来源标题存为 content_json.title（R18 前的泄漏路径）；
        # 仅把“非受信、非固定中性”的旧生成标题作为已知来源标题，避免误遮蔽安全枚举。
        legacy_title = content.get("title")
        if (
            governance.is_generated_version(version)
            and isinstance(legacy_title, str)
            and legacy_title.strip()
            and legacy_title.strip() not in {trusted_title, governance.NEUTRAL_DRAFT_TITLE}
        ):
            titles.add(legacy_title.strip())
        for paragraph in _paragraphs_of(version):
            text = paragraph.get("text")
            if (
                paragraph.get("provenance") == PROV_AUTO_HEADING
                and isinstance(text, str)
                and text.startswith("素材：")
            ):
                candidate = text.split("：", 1)[1].strip()
                if candidate and candidate != "未命名素材":
                    titles.add(candidate)
    return titles


async def _writing_title_candidates(
    versions: Sequence[PersonalWritingVersion],
) -> List[str]:
    candidates: List[str] = []
    for version in sorted(versions, key=lambda item: int(item.version or 0)):
        content = version.content_json if isinstance(version.content_json, dict) else {}
        title = content.get("title")
        if isinstance(title, str) and title.strip():
            candidates.append(title.strip())
    return candidates


async def _resolve_writing_display_title(
    db: Any,
    writing: PersonalWriting,
    *,
    validity: Optional[Dict[str, Any]] = None,
    source_titles: Optional[set] = None,
    versions: Optional[Sequence[PersonalWritingVersion]] = None,
) -> str:
    """返回作品表标题在当前来源状态下的安全值（读遮蔽与持久清理共用）。"""
    preserved = writing.preservation_decision == "keep_independent"
    if preserved:
        return governance.trusted_work_title(writing.title)
    if validity is None:
        _snapshot, validity = await _snapshot_state(db, writing)
    invalid = not bool((validity or {}).get("valid", False))
    if not invalid:
        return governance.trusted_work_title(writing.title)
    if source_titles is None:
        source_titles = await _collect_source_titles(db, writing, versions)
    if versions is None:
        versions = list(
            (
                await db.execute(
                    select(PersonalWritingVersion)
                    .where(PersonalWritingVersion.writing_id == writing.id)
                    .order_by(PersonalWritingVersion.version.asc())
                )
            )
            .scalars()
            .all()
        )
    candidates = await _writing_title_candidates(versions)
    return governance.derive_safe_writing_title(
        writing.title,
        candidates,
        source_titles=source_titles,
        source_invalid=invalid,
        preserved=preserved,
    )


async def _govern_writing_dict(
    db: Any,
    writing: PersonalWriting,
    *,
    validity: Optional[Dict[str, Any]] = None,
    source_titles: Optional[set] = None,
    versions: Optional[Sequence[PersonalWritingVersion]] = None,
) -> Dict[str, Any]:
    data = _writing_dict(writing)
    if writing.preservation_decision == "keep_independent":
        return data
    data["title"] = await _resolve_writing_display_title(
        db,
        writing,
        validity=validity,
        source_titles=source_titles,
        versions=versions,
    )
    return data


async def _govern_version_summary(
    db: Any,
    writing: PersonalWriting,
    row: PersonalWritingVersion,
    summary: Dict[str, Any],
    *,
    validity: Dict[str, Any],
    source_titles: set,
    trusted_title: Optional[str] = None,
) -> Dict[str, Any]:
    if trusted_title is None:
        trusted_title = await _resolve_writing_display_title(
            db,
            writing,
            validity=validity,
            source_titles=source_titles,
        )
    safe_title, _changed = governance.govern_version_title(
        summary.get("title"),
        trusted_title=trusted_title,
        generated=governance.is_generated_version(row),
        source_titles=source_titles,
        source_invalid=not bool(validity.get("valid", False)),
    )
    summary["title"] = safe_title
    return summary


async def _govern_version_dict(
    db: Any,
    writing: PersonalWriting,
    row: PersonalWritingVersion,
    version_dict: Dict[str, Any],
    *,
    validity: Optional[Dict[str, Any]] = None,
    source_titles: Optional[set] = None,
) -> Dict[str, Any]:
    """读时治理版本摘要/详情字典：标题来源化 + review 自由文本枚举收敛。"""
    if source_titles is None:
        source_titles = await _collect_source_titles(db, writing)
    invalid = not bool((validity or {}).get("valid", False))
    trusted_title = await _resolve_writing_display_title(
        db,
        writing,
        validity=validity,
        source_titles=source_titles,
    )
    governed, _changed = governance.govern_content_json(
        version_dict,
        trusted_title=trusted_title,
        generated=governance.is_generated_version(row),
        source_titles=source_titles,
        source_invalid=invalid,
    )
    if isinstance(governed, dict):
        version_dict.clear()
        version_dict.update(governed)
    return version_dict


def _available_actions_for_cleanup(status: str) -> List[str]:
    if status == "pending_decision":
        return ["keep_independent", "purge_auto"]
    if status in {"failed", "pending"}:
        return ["retry_cleanup", "keep_independent", "recover_manual_only"]
    if status == "cleaned":
        return ["recover_manual_only", "keep_independent_if_not_cleaned"]
    return ["keep_independent", "purge_auto", "recover_manual_only"]


async def _assert_writable(
    db: Any,
    writing: PersonalWriting,
    *,
    parent: Optional[PersonalWritingVersion] = None,
) -> None:
    """R7 统一写入门禁：保存提纲/定稿、确认、生成（含幂等重放）前在作品行锁内调用。

    显式 keep_independent 作品按已授权独立稿放行（风险提示仍由读取/导出层保留）。
    其余作品在来源失效、清理待决定/失败/已清理、或编辑底稿已被脱敏时一律 409，
    响应只含结构化状态，不回显任何旧段落原文/标题旧文，也不允许先改标题或状态。
    """
    if writing.preservation_decision == "keep_independent":
        return

    # persist=True：动态发现的失效在此落权威标记（与删除/撤回事务同一解析口径）。
    _snapshot, validity = await _snapshot_state(db, writing, persist=True)
    # persist 路径可能提交并使 ORM 属性过期；refresh 后再安全读取标量。
    try:
        await db.refresh(writing)
    except Exception:  # noqa: BLE001 - 刷新失败不掩盖后续门禁判定
        pass

    status = writing.derived_cleanup_status or "none"
    snapshot_valid = not _snapshot_invalid(validity)
    parent_redacted = False
    if parent is not None:
        parent_redacted = any(
            isinstance(p, dict) and p.get("text") == TOMBSTONE_TEXT
            for p in _paragraphs_of(parent)
        )

    reasons: List[str] = []
    if not snapshot_valid:
        reasons.append("source_invalidated")
    if status == "pending_decision":
        reasons.append("cleanup_pending_decision")
    elif status in {"failed", "pending"}:
        reasons.append("cleanup_failed_or_pending")
    elif status == "cleaned":
        reasons.append("cleanup_completed")
    if parent_redacted:
        reasons.append("stale_draft_after_cleanup")

    if not reasons:
        return

    primary_reason = (
        "stale_draft_after_cleanup"
        if parent_redacted
        else ("source_invalidated" if not snapshot_valid else f"cleanup_{status}")
    )
    raise PersonalWritingError(
        409,
        "source_invalidated",
        "来源已撤回/删除或派生内容已清理，旧编辑器草稿不能写回；"
        "请刷新作品，或使用安全恢复仅保留本人手写段落。",
        {
            "reason": primary_reason,
            "reasons": reasons,
            "derived_cleanup_status": status,
            "snapshot_valid": snapshot_valid,
            "validity": validity,
            "recovery_required": True,
            "available_actions": _available_actions_for_cleanup(status),
            "current_version": int(writing.current_version or 0),
        },
    )


async def _guard_replay_visibility(db: Any, writing: PersonalWriting) -> None:
    """兼容旧调用点：幂等重放统一走 R7 门禁（无底稿上下文时按状态/快照判定）。"""
    await _assert_writable(db, writing)


def _scope_mismatch(
    existing: PersonalWritingVersion,
    *,
    operation: str,
    writing_id: str,
    target_version: Optional[int],
    parent_version_id: Optional[str],
    explicit_parent: bool,
) -> bool:
    if existing.operation != operation:
        return True
    if existing.writing_id != str(writing_id):
        return True
    if target_version is not None and existing.idem_target_version != target_version:
        return True
    # 仅当本次请求显式携带 parent_version_id 时严格比对；省略时由规范化载荷摘要绑定同意图。
    if explicit_parent and existing.idem_parent_version_id != parent_version_id:
        return True
    return False


def _confirmation_match(
    confirmation: Optional[PersonalOutlineConfirmation],
    outline: Optional[PersonalWritingVersion],
    snapshot: Optional[Any],
    validity: Dict[str, Any],
) -> tuple[bool, List[str]]:
    reasons: List[str] = []
    if confirmation is None:
        reasons.append("outline_not_confirmed")
    else:
        if outline is None or confirmation.outline_version_id != outline.id:
            reasons.append("outline_stale")
        elif confirmation.outline_sha256 != outline.content_sha256:
            reasons.append("outline_stale")
        if snapshot is None or confirmation.snapshot_id != snapshot.id:
            reasons.append("snapshot_changed")
        elif confirmation.snapshot_sha256 != snapshot.snapshot_sha256:
            reasons.append("snapshot_changed")
    if not validity.get("valid"):
        reasons.append("source_invalidated")
    return not reasons, reasons


async def _resolved_links_for_version(
    db: Any, version: PersonalWritingVersion
) -> List[Dict[str, Any]]:
    rows = list(
        (
            await db.execute(
                select(PersonalSourceLink)
                .where(
                    PersonalSourceLink.target_type == "writing_version",
                    PersonalSourceLink.target_id == version.id,
                )
                .order_by(
                    PersonalSourceLink.target_ordinal.asc(),
                    PersonalSourceLink.id.asc(),
                )
            )
        )
        .scalars()
        .all()
    )
    paragraphs = _paragraphs_of(version)
    result: List[Dict[str, Any]] = []
    for link in rows:
        resolution = await mem._resolve_one_source(
            db,
            user_id=version.user_id,
            link={
                "note_id": link.source_note_id,
                "note_version": link.source_note_version,
                "char_start": link.source_char_start,
                "char_end": link.source_char_end,
                "quote_hash": link.quote_hash,
            },
        )
        paragraph = (
            paragraphs[link.target_ordinal]
            if link.target_ordinal is not None
            and 0 <= int(link.target_ordinal) < len(paragraphs)
            else {}
        )
        available = bool(resolution.get("available"))
        lineage_status = paragraph.get("lineage_status")
        if not lineage_status:
            provenance = paragraph.get("provenance")
            if provenance in {PROV_USER, PROV_USER_STATED}:
                lineage_status = "manual"
            elif provenance == PROV_REWRITTEN or not available:
                lineage_status = "needs_review"
            else:
                lineage_status = "confirmed"
        result.append(
            {
                "id": link.id,
                "paragraph_index": link.target_ordinal,
                "paragraph_id": paragraph.get("paragraph_id"),
                "lineage_status": lineage_status,
                "source_note_id": link.source_note_id,
                "source_note_version": int(link.source_note_version),
                "source_char_start": int(link.source_char_start),
                "source_char_end": int(link.source_char_end),
                "quote_hash": link.quote_hash,
                "snapshot_id": link.snapshot_id,
                "relation": link.relation,
                "origin": link.origin,
                "available": available,
                "reason": resolution.get("reason"),
                "quote": resolution.get("quote"),
                "note_title": resolution.get("note_title"),
                "event_time": resolution.get("event_time"),
            }
        )
    return result


# ---------------------------------------------------------------------------
# P0-1：来源撤回/删除后的派生内容失效、读取脱敏与最小 A3 可重试清理
# ---------------------------------------------------------------------------


def _paragraphs_of(row: PersonalWritingVersion) -> List[Dict[str, Any]]:
    content = row.content_json or {}
    paragraphs = content.get("paragraphs", []) if isinstance(content, dict) else []
    return [p for p in paragraphs if isinstance(p, dict)]


def _links_by_ordinal(links: Sequence[Dict[str, Any]]) -> Dict[int, List[Dict[str, Any]]]:
    grouped: Dict[int, List[Dict[str, Any]]] = {}
    for link in links:
        ordinal = link.get("paragraph_index")
        if ordinal is None:
            continue
        grouped.setdefault(int(ordinal), []).append(link)
    return grouped


def _normalize_excerpt_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", value).strip()


def _matches_known_auto_text(normalized_text: str, known_auto_texts: Dict[str, Any]) -> bool:
    """精确相等，或段落仍大段包含已知自动摘录（改写时仅追加少量文字的情形）。"""
    if not normalized_text:
        return False
    if normalized_text in known_auto_texts:
        return True
    for excerpt in known_auto_texts:
        # 过短片段（如标题）不做子串判定，避免误伤正常手写。
        if len(excerpt) >= 12 and excerpt in normalized_text:
            return True
    return False


async def _known_auto_excerpts(
    db: Any,
    writing: PersonalWriting,
    versions: Optional[Sequence[PersonalWritingVersion]] = None,
) -> Dict[str, List[Dict[str, Any]]]:
    """收集本作品已知自动摘录原文（v1 自动段落 + 来源链接可解析引文）。

    用于父版本缺失/谱系被写错时按**内容**保守识别自动派生内容，不依赖
    “与最新版本文本不同即用户手写”的不可靠推断。

    R9：同一规范化文本可能来自多篇笔记/多个段落，返回 ``文本 -> 定位列表``，
    调用方不得在多定位时擅自取第一条作为来源证据；文本匹配只用于保守遮蔽与
    自动摘录判定，来源继承以稳定段落身份（paragraph_id + 实际链接）为主。
    """
    if versions is None:
        versions = list(
            (
                await db.execute(
                    select(PersonalWritingVersion)
                    .where(PersonalWritingVersion.writing_id == writing.id)
                    .order_by(PersonalWritingVersion.version.asc())
                )
            )
            .scalars()
            .all()
        )
    known: Dict[str, List[Dict[str, Any]]] = {}

    def _put(text: Any, locator: Dict[str, Any]) -> None:
        key = _normalize_excerpt_text(text)
        if not key:
            return
        bucket = known.setdefault(key, [])
        fingerprint = (
            locator.get("version_id"),
            locator.get("ordinal"),
            locator.get("source_note_id"),
            locator.get("source_link_id"),
        )
        if not any(
            (
                item.get("version_id"),
                item.get("ordinal"),
                item.get("source_note_id"),
                item.get("source_link_id"),
            )
            == fingerprint
            for item in bucket
        ):
            bucket.append(locator)

    for version in versions:
        for index, paragraph in enumerate(_paragraphs_of(version)):
            if not isinstance(paragraph, dict):
                continue
            if paragraph.get("provenance") in {PROV_AUTO_HEADING, PROV_AUTO_EXCERPT}:
                _put(
                    paragraph.get("text"),
                    {
                        "version_id": version.id,
                        "version": int(version.version),
                        "ordinal": index,
                        "paragraph_id": paragraph.get("paragraph_id"),
                        "provenance": paragraph.get("provenance"),
                    },
                )
    # 来源仍可访问时，链接解析出的原文引文同样作为已知自动摘录。
    for version in versions:
        for link in await _load_version_links(db, version):
            resolution = await mem._resolve_one_source(
                db,
                user_id=writing.user_id,
                link={
                    "note_id": link.source_note_id,
                    "note_version": link.source_note_version,
                    "char_start": link.source_char_start,
                    "char_end": link.source_char_end,
                    "quote_hash": link.quote_hash,
                },
            )
            if resolution.get("quote"):
                paragraph = (
                    _paragraphs_of(version)[link.target_ordinal]
                    if link.target_ordinal is not None
                    and link.target_ordinal < len(_paragraphs_of(version))
                    else {}
                )
                _put(
                    resolution["quote"],
                    {
                        "version_id": version.id,
                        "version": int(version.version),
                        "ordinal": link.target_ordinal,
                        "paragraph_id": paragraph.get("paragraph_id"),
                        "provenance": PROV_AUTO_EXCERPT,
                        "source_link_id": link.id,
                        "source_note_id": link.source_note_id,
                    },
                )
    return known


async def _build_paragraph_identity_index(
    db: Any,
    versions: Sequence[PersonalWritingVersion],
) -> Dict[str, Dict[str, Any]]:
    """R9：以稳定 paragraph_id 聚合跨版本的真实来源链接（最早版本为准）。

    文本可能在多篇笔记间完全相同，不能用“规范化文本→第一条来源”定位；
    段落 ID 与实际证据链接才是稳定身份。返回 pid -> {links, source_note_ids}。
    """
    index: Dict[str, Dict[str, Any]] = {}
    for version in versions:  # 版本升序：首次出现的链接作为权威基线
        paragraphs = _paragraphs_of(version)
        links = await _load_version_links(db, version)
        links_by_ordinal: Dict[int, List[PersonalSourceLink]] = {}
        for link in links:
            if link.target_ordinal is not None:
                links_by_ordinal.setdefault(int(link.target_ordinal), []).append(link)
        for ordinal, paragraph in enumerate(paragraphs):
            if not isinstance(paragraph, dict):
                continue
            pid = paragraph.get("paragraph_id")
            if not pid:
                continue
            is_first_occurrence = pid not in index
            entry = index.setdefault(
                pid,
                {
                    "links": [],
                    "source_note_ids": set(),
                    "locations": [],
                    "texts": set(),
                },
            )
            entry["locations"].append((version.id, int(version.version), ordinal))
            if isinstance(paragraph.get("text"), str):
                entry["texts"].add(_normalize_excerpt_text(paragraph.get("text")))
            # 权威证据只取该 paragraph_id 首次出现版本的实际链接；后续版本（可能已被
            # R9 错链 bug 污染）不得并入基线。新段落首次出现于后续版本时同样适用。
            if not is_first_occurrence:
                continue
            for row in links_by_ordinal.get(ordinal, []):
                if row.source_note_id in entry["source_note_ids"]:
                    continue
                entry["source_note_ids"].add(row.source_note_id)
                entry["links"].append(row)
    return index


def _pid_locator_map(identity: Dict[str, Dict[str, Any]]) -> Dict[str, List[Tuple[str, int]]]:
    """paragraph_id -> 跨版本稳定位置 [(version_id, ordinal), ...]（升序）。"""
    result: Dict[str, List[Tuple[str, int]]] = {}
    for pid, entry in identity.items():
        result[pid] = [(version_id, ordinal) for version_id, _v, ordinal in entry.get("locations", [])]
    return result


def _link_snapshot_fields(link: PersonalSourceLink) -> Dict[str, Any]:
    return {
        "source_note_id": link.source_note_id,
        "source_note_version": link.source_note_version,
        "source_char_start": link.source_char_start,
        "source_char_end": link.source_char_end,
        "quote_hash": link.quote_hash,
        "snapshot_id": link.snapshot_id,
        "relation": link.relation,
    }


async def _repair_stored_links(
    db: Any,
    writing: PersonalWriting,
    versions: Sequence[PersonalWritingVersion],
    identity: Dict[str, Dict[str, Any]],
) -> int:
    """R9：按 paragraph_id 身份修复历史错链（如标题保存后同文段落串到首篇来源）。

    仅当某段落现有链接的 source_note_id 集合与同 pid 权威基线不一致时，删除该段
    旧链接并按基线复制；不触碰无身份/无基线的链接。返回修复的链接行数。
    """
    repaired = 0
    now = _now()
    for version in versions:
        paragraphs = _paragraphs_of(version)
        links = await _load_version_links(db, version)
        by_ordinal: Dict[int, List[PersonalSourceLink]] = {}
        for link in links:
            if link.target_ordinal is not None:
                by_ordinal.setdefault(int(link.target_ordinal), []).append(link)
        for ordinal, paragraph in enumerate(paragraphs):
            if not isinstance(paragraph, dict):
                continue
            pid = paragraph.get("paragraph_id")
            canonical = identity.get(pid) if pid else None
            current_links = by_ordinal.get(ordinal, [])
            if not canonical or not canonical["links"]:
                continue
            # 只修复“同一段落文本”的错链；已被用户改写（文本变化）的段落不得
            # 借身份索引重新挂回原文证据。
            current_text = _normalize_excerpt_text(paragraph.get("text"))
            if not current_text or current_text not in canonical.get("texts", set()):
                continue
            expected_note_ids = set(canonical["source_note_ids"])
            current_note_ids = {link.source_note_id for link in current_links}
            if current_note_ids == expected_note_ids:
                continue
            for old_link in current_links:
                await db.delete(old_link)
            if current_links:
                # 先落删除，避免与待插入的同唯一键链接在同一 flush 中冲突。
                await db.flush()
            for canonical_link in canonical["links"]:
                db.add(
                    PersonalSourceLink(
                        id=str(uuid.uuid4()),
                        user_id=version.user_id,
                        space_key=SPACE_KEY,
                        target_type="writing_version",
                        target_id=version.id,
                        target_version=int(version.version),
                        target_ordinal=ordinal,
                        origin="rule",
                        batch_id=None,
                        created_at=now,
                        **_link_snapshot_fields(canonical_link),
                    )
                )
                repaired += 1
            paragraph["lineage_repair"] = {
                "repaired_at": _iso(now),
                "basis": "stable_paragraph_id_links",
                "expected_source_note_ids": sorted(expected_note_ids),
            }
    return repaired


def _annotate_paragraph_lineage_status(
    paragraph: Dict[str, Any],
    *,
    linked: bool,
    source_available: bool,
    ambiguous_text: bool,
) -> None:
    """为段落/链接补充稳定 lineage_status：confirmed|needs_review|manual。"""
    if paragraph.get("user_stated") is True or paragraph.get("provenance") == PROV_USER_STATED:
        paragraph["lineage_status"] = "manual"
        return
    if paragraph.get("provenance") == PROV_REWRITTEN or paragraph.get("review"):
        paragraph["lineage_status"] = "needs_review"
        return
    if ambiguous_text or (linked and not source_available):
        paragraph["lineage_status"] = "needs_review"
        return
    if linked or paragraph.get("provenance") in {PROV_AUTO_HEADING, PROV_AUTO_EXCERPT}:
        paragraph["lineage_status"] = "confirmed"
    else:
        paragraph.setdefault("lineage_status", "manual")


async def _correct_stored_lineage(
    db: Any,
    writing: PersonalWriting,
    versions: Sequence[PersonalWritingVersion],
    known: Dict[str, List[Dict[str, Any]]],
) -> int:
    """按内容对照 + 段落身份纠正已落库的错误谱系与错链（读取/清理/导出前调用）。

    曾被误标为 rewritten_pending_review/user 的段落，只要文本仍等于已知自动摘录，
    一律纠正为 auto_excerpt/auto_heading；用户显式 user_stated 不覆盖。
    R9：同时按 paragraph_id 修复跨来源错链；同文多来源时不擅自指定第一条。
    """
    corrected = 0
    identity = await _build_paragraph_identity_index(db, versions)
    for version in versions:
        content = dict(version.content_json or {})
        paragraphs = list(content.get("paragraphs", []) or [])
        changed = False
        for paragraph in paragraphs:
            if not isinstance(paragraph, dict) or paragraph.get("user_stated") is True:
                continue
            provenance = paragraph.get("provenance")
            if provenance not in {PROV_REWRITTEN, PROV_USER, None}:
                continue
            key = _normalize_excerpt_text(paragraph.get("text"))
            if not key or key not in known:
                continue
            old_provenance = provenance
            paragraph["provenance"] = (
                PROV_AUTO_HEADING
                if paragraph.get("role") == "heading"
                else PROV_AUTO_EXCERPT
            )
            paragraph["lineage_correction"] = {
                "corrected_at": _iso(_now()),
                "from_provenance": old_provenance,
                "basis": "content_match_known_auto_excerpt",
            }
            paragraph.pop("review", None)
            changed = True
            corrected += 1
        if changed:
            content["paragraphs"] = paragraphs
            version.content_json = content
    # 错链修复独立于文本谱系纠正：即使 provenance 已正确，来源串号也要修。
    repaired_links = await _repair_stored_links(db, writing, versions, identity)
    if corrected or repaired_links:
        await db.flush()
    return corrected


def _safe_cleanup_error(exc: BaseException) -> Dict[str, str]:
    """清理失败只持久化类别/错误类型，不保存原始 SQL 参数或私人文本。"""
    return {
        "category": "derived_cleanup_write_failed",
        "code": "derived_cleanup_write_failed",
        "error_type": type(exc).__name__[:80],
    }


def _apply_read_redaction(
    paragraphs: List[Dict[str, Any]],
    links: List[Dict[str, Any]],
    validity: Dict[str, Any],
    *,
    preserved: bool,
    known_auto_texts: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], bool]:
    """读取/导出统一脱敏：失效快照且未显式保留时，逐字自动摘录替换为墓碑文本。

    - auto_heading/auto_excerpt、仍挂证据链接的未改段落、以及文本仍命中已知自动摘录
      的历史段落（含被错标 rewritten/user 的旧谱系）：立即遮蔽；
    - rewritten_pending_review 且内容不等于任何自动摘录：属于真实改写，不静默销毁，
      保留文本但带待核对标记，由作品级显式决定（purge_auto / keep_independent）收口；
    - user/user_stated 纯手写段保留；
    - 任何来源链接的 quote 强制清空，即使笔记仍存在（withdraw 只撤授权不删笔记）。
    """
    if validity.get("valid"):
        return paragraphs, links, False

    # R12：来源失效时，嵌套在 paragraphs[].citations[] 内的 quote 同样必须遮蔽。
    # 先复制段落与 citation 字典，避免只读路径污染 ORM 已加载 JSON。
    nested_changed = False
    copied_paragraphs: List[Any] = []
    for paragraph in paragraphs:
        if not isinstance(paragraph, dict):
            copied_paragraphs.append(paragraph)
            continue
        para_copy = dict(paragraph)
        citations = para_copy.get("citations")
        if isinstance(citations, list):
            new_citations: List[Any] = []
            for citation in citations:
                if isinstance(citation, dict):
                    cite_copy = dict(citation)
                    if cite_copy.get("quote") is not None or cite_copy.get("available") is not False:
                        nested_changed = True
                    cite_copy["quote"] = None
                    cite_copy["available"] = False
                    cite_copy["redacted"] = True
                    cite_copy["lineage_status"] = "needs_review"
                    cite_copy["reason"] = (
                        cite_copy.get("reason")
                        or validity.get("invalid_reason")
                        or "snapshot_invalidated"
                    )
                    new_citations.append(cite_copy)
                else:
                    new_citations.append(citation)
            para_copy["citations"] = new_citations
        copied_paragraphs.append(para_copy)
    paragraphs = copied_paragraphs

    # 显式 keep_independent：保留段落正文与独立稿警示边界，但失效来源的嵌套原文
    # 仍在读取路径立即遮蔽（来源授权已撤回），不允许随导出/版本详情回显。
    if preserved:
        for link in links:
            if link.get("quote") is not None or link.get("available") is not False:
                nested_changed = True
            link["quote"] = None
            link["available"] = False
            link["lineage_status"] = "needs_review"
            link["reason"] = link.get("reason") or validity.get("invalid_reason") or "snapshot_invalidated"
        return paragraphs, links, nested_changed

    known_auto_texts = known_auto_texts or {}
    by_ordinal = _links_by_ordinal(links)
    redacted_paragraphs: List[Dict[str, Any]] = []
    changed = nested_changed
    for index, paragraph in enumerate(paragraphs):
        provenance = paragraph.get("provenance")
        normalized_text = _normalize_excerpt_text(paragraph.get("text"))
        content_matches_auto = _matches_known_auto_text(normalized_text, known_auto_texts)
        verbatim_auto = provenance in {PROV_AUTO_HEADING, PROV_AUTO_EXCERPT}
        linked_unchanged = index in by_ordinal and provenance != PROV_REWRITTEN
        if verbatim_auto or linked_unchanged or content_matches_auto:
            copy = dict(paragraph)
            copy["text"] = TOMBSTONE_TEXT
            copy["redacted"] = True
            copy["lineage_status"] = "needs_review"
            copy["redaction_reason"] = (
                validity.get("invalid_reason") or "source_invalidated"
            )
            redacted_paragraphs.append(copy)
            changed = True
        elif provenance == PROV_REWRITTEN:
            copy = dict(paragraph)
            copy["review_pending"] = True
            copy["lineage_status"] = "needs_review"
            redacted_paragraphs.append(copy)
        else:
            redacted_paragraphs.append(paragraph)
    for link in links:
        if link.get("quote") is not None or link.get("available") is not False:
            changed = True
        link["quote"] = None
        link["available"] = False
        link["lineage_status"] = "needs_review"
        link["reason"] = link.get("reason") or validity.get("invalid_reason") or "snapshot_invalidated"
    return redacted_paragraphs, links, changed


async def _load_version_links(db: Any, version: PersonalWritingVersion) -> List[PersonalSourceLink]:
    return list(
        (
            await db.execute(
                select(PersonalSourceLink).where(
                    PersonalSourceLink.target_type == "writing_version",
                    PersonalSourceLink.target_id == version.id,
                )
            )
        )
        .scalars()
        .all()
    )


async def _purge_auto_derived(
    db: Any,
    writing: PersonalWriting,
    versions: Sequence[PersonalWritingVersion],
    *,
    reason: str,
    known_auto_texts: Optional[Dict[str, Dict[str, Any]]] = None,
    include_rewritten: bool = False,
) -> Dict[str, Any]:
    """持久清除所有自动派生段落副本并删除写作侧来源链接（可重试、留最小审计元信息）。

    默认只处理 auto_* 段落、带证据链接段落与内容命中已知自动摘录的段落；
    显式 purge_auto 决定（include_rewritten=True）时，连仍大段包含自动摘录原文的
    rewritten 派生段一并清除；不命中任何摘录的独立手写段落始终保留。
    版本 content_sha256 保留为原始审计指纹，清理记录写入 writing.derived_cleanup_detail。
    """
    known_auto_texts = known_auto_texts or {}
    # R18：来源标题集合用于 title/批次字段匹配；旧作品表标题也可能是整版采纳写入的
    # 来源派生标题，必须先做谱系判定，不能无条件当作手写受信标题。
    source_titles = await _collect_source_titles(db, writing, versions)
    trusted_title = await _resolve_writing_display_title(
        db,
        writing,
        validity={"valid": False, "reason": reason},
        source_titles=source_titles,
        versions=versions,
    )
    if writing.title != trusted_title:
        writing.title = trusted_title
    purged_paragraphs = 0
    nested_citations_total = 0
    titles_scrubbed = 0
    reviews_scrubbed = 0
    batches_scrubbed = 0
    removed_links = 0
    per_version: List[Dict[str, Any]] = []
    now = _now()
    for version in versions:
        content = dict(version.content_json or {})
        paragraphs = list(content.get("paragraphs", []) or [])
        link_rows = await _load_version_links(db, version)
        linked_ordinals = {int(link.target_ordinal) for link in link_rows if link.target_ordinal is not None}
        version_purged = 0
        nested_citations_scrubbed = 0
        for index, paragraph in enumerate(paragraphs):
            if not isinstance(paragraph, dict):
                continue
            # R12：无论段落正文是否被墓碑化，嵌套 citations 中的来源原文都必须清除；
            # 仅嵌套引用被清也计入本版本清理（has_nested_citations）。
            nested_citations = paragraph.get("citations")
            if isinstance(nested_citations, list):
                for citation in nested_citations:
                    if not isinstance(citation, dict):
                        continue
                    if citation.get("quote") is not None or citation.get("available") is not False:
                        nested_citations_scrubbed += 1
                    citation["quote"] = None
                    citation["available"] = False
                    citation["redacted"] = True
                    citation["lineage_status"] = "needs_review"
                    citation["redaction_reason"] = reason
            normalized_text = _normalize_excerpt_text(paragraph.get("text"))
            content_matches_auto = _matches_known_auto_text(normalized_text, known_auto_texts)
            rewritten_with_excerpt = (
                include_rewritten
                and paragraph.get("provenance") == PROV_REWRITTEN
                and content_matches_auto
            )
            derived = (
                paragraph.get("provenance") in {PROV_AUTO_HEADING, PROV_AUTO_EXCERPT}
                or index in linked_ordinals
                or content_matches_auto
                or rewritten_with_excerpt
            )
            if derived and paragraph.get("text") != TOMBSTONE_TEXT:
                paragraph["text"] = TOMBSTONE_TEXT
                paragraph["redacted"] = True
                paragraph["redaction_reason"] = reason
                paragraph["redacted_at"] = _iso(now)
                version_purged += 1
        # R18：title 与 review 自由文本同样属于派生/审核字段，必须持久治理，
        # 不能只清理段落正文与嵌套 citation。
        governed_content, governance_changed = governance.govern_content_json(
            content,
            trusted_title=trusted_title,
            generated=governance.is_generated_version(version),
            source_titles=source_titles,
            source_invalid=True,
        )
        if governance_changed:
            if governed_content.get("title") != content.get("title"):
                titles_scrubbed += 1
            old_reviews = [p.get("review") for p in paragraphs if isinstance(p, dict)]
            new_paragraphs = governed_content.get("paragraphs")
            if isinstance(new_paragraphs, list):
                new_reviews = [
                    p.get("review") for p in new_paragraphs if isinstance(p, dict)
                ]
                if old_reviews != new_reviews:
                    reviews_scrubbed += 1
            content = governed_content
            paragraphs = content.get("paragraphs", paragraphs)
        if version_purged or nested_citations_scrubbed or governance_changed:
            content["paragraphs"] = paragraphs
            content["derived_cleanup"] = {
                "cleaned_at": _iso(now),
                "reason": reason,
                "paragraphs_purged": version_purged,
                "nested_citations_scrubbed": nested_citations_scrubbed,
                "titles_scrubbed": titles_scrubbed,
                "reviews_scrubbed": reviews_scrubbed,
                "has_nested_citations": nested_citations_scrubbed > 0,
                "original_content_sha256": version.content_sha256,
            }
            # 重新赋值以触发 JSON 变更跟踪（不可变版本的唯一特许 UPDATE）。
            version.content_json = content
        for link in link_rows:
            await db.delete(link)
            removed_links += 1
        purged_paragraphs += version_purged
        nested_citations_total += nested_citations_scrubbed
        per_version.append(
            {
                "version": int(version.version),
                "paragraphs_purged": version_purged,
                "nested_citations_scrubbed": nested_citations_scrubbed,
                "links_removed": len(link_rows),
            }
        )
    # R18：批次进度/错误消息中的来源标题一并持久清理（批次审计只保留安全字段）。
    batch_rows = list(
        (
            await db.execute(
                select(PersonalWritingGenerationBatch).where(
                    PersonalWritingGenerationBatch.writing_id == writing.id
                )
            )
        )
        .scalars()
        .all()
    )
    for batch_row in batch_rows:
        new_progress = governance.scrub_source_strings(
            batch_row.progress, source_titles
        )
        new_error = governance.scrub_source_strings(
            batch_row.error_message, source_titles
        )
        if new_progress != batch_row.progress:
            batch_row.progress = new_progress
            batches_scrubbed += 1
        if new_error != batch_row.error_message:
            batch_row.error_message = new_error
            batches_scrubbed += 1

    await db.flush()
    # R18：不能只以段落计数判定 cleaned——重新读取 DB 字段核实 title/review/批次 JSON。
    residual = await _verify_purge_clean(
        db,
        versions,
        batch_rows,
        writing=writing,
        source_titles=source_titles,
        trusted_title=trusted_title,
    )
    if residual:
        # 抛出后由 reconcile 保存点回滚并落 failed（可重试）；读路径仍会即时遮蔽。
        raise _PurgeVerificationError(residual)

    writing.derived_cleanup_status = "cleaned"
    writing.derived_cleanup_attempts = int(writing.derived_cleanup_attempts or 0) + 1
    writing.derived_cleanup_last_error = None
    writing.derived_cleaned_at = now
    detail = dict(writing.derived_cleanup_detail or {})
    detail.update(
        {
            "last_cleaned_at": _iso(now),
            "reason": reason,
            "paragraphs_purged": purged_paragraphs,
            "nested_citations_scrubbed": nested_citations_total,
            "titles_scrubbed": titles_scrubbed,
            "reviews_scrubbed": reviews_scrubbed,
            "batches_scrubbed": batches_scrubbed,
            "has_nested_citations": nested_citations_total > 0,
            "links_removed": removed_links,
            "verified": True,
            "versions": per_version,
        }
    )
    writing.derived_cleanup_detail = detail
    return {
        "paragraphs_purged": purged_paragraphs,
        "nested_citations_scrubbed": nested_citations_total,
        "titles_scrubbed": titles_scrubbed,
        "reviews_scrubbed": reviews_scrubbed,
        "batches_scrubbed": batches_scrubbed,
        "links_removed": removed_links,
        "verified": True,
        "versions": per_version,
    }


class _PurgeVerificationError(Exception):
    """清理后 DB 字段核实失败（只携带安全字段名，不含来源原文）。"""

    def __init__(self, residual: List[str]):
        self.residual = residual[:20]
        super().__init__("purge_verification_failed:" + ",".join(self.residual[:5]))


async def _verify_purge_clean(
    db: Any,
    versions: Sequence[PersonalWritingVersion],
    batches: Sequence[PersonalWritingGenerationBatch],
    *,
    source_titles: set,
    trusted_title: str,
    writing: Optional[PersonalWriting] = None,
) -> List[str]:
    """重新加载并序列化 DB 行，核实来源标题/非法 review 已从字段中清除。"""
    residual: List[str] = []
    titles = [t for t in source_titles if isinstance(t, str) and t.strip()]
    if writing is not None:
        await db.refresh(writing)
        writing_title = writing.title if isinstance(writing.title, str) else ""
        for title in titles:
            if title in writing_title:
                residual.append("writing:title_source_residual")
                break
        if writing_title != trusted_title:
            residual.append("writing:title_not_safe")

    version_ids = [version.id for version in versions]
    if version_ids:
        link_rows = (
            await db.execute(
                select(PersonalSourceLink).where(
                    PersonalSourceLink.target_type == "writing_version",
                    PersonalSourceLink.target_id.in_(version_ids),
                )
            )
        ).scalars().all()
        if link_rows:
            residual.append("source_links:writing_version_residual")

    for version in versions:
        await db.refresh(version)
        content = version.content_json if isinstance(version.content_json, dict) else {}
        serialized = json.dumps(content, ensure_ascii=False, default=str)
        for title in titles:
            if title in serialized:
                residual.append(f"version[{version.version}]:source_title_residual")
                break
        if governance.is_generated_version(version):
            if content.get("title") != trusted_title:
                residual.append(f"version[{version.version}]:title_not_safe")
        for paragraph in content.get("paragraphs", []) or []:
            if not isinstance(paragraph, dict):
                continue
            review = paragraph.get("review")
            if isinstance(review, dict):
                if set(review) - governance.REVIEW_ALLOWED_KEYS:
                    residual.append(f"version[{version.version}]:review_unknown_field")
                reason = review.get("reason")
                if reason is not None and reason not in governance.ALLOWED_REVIEW_REASONS:
                    residual.append(f"version[{version.version}]:review_reason_not_enum")
    for batch in batches:
        await db.refresh(batch)
        for field_name, value in (
            ("progress", batch.progress),
            ("error_message", batch.error_message),
        ):
            serialized = json.dumps(value, ensure_ascii=False, default=str)
            for title in titles:
                if title in serialized:
                    residual.append(f"batch[{batch.id}]:{field_name}_source_title_residual")
                    break
    return residual


def _version_has_genuine_user_text(
    version: PersonalWritingVersion,
    known_auto_texts: Optional[Dict[str, Dict[str, Any]]] = None,
) -> bool:
    """该版本是否含真正的用户手写/改写段落（内容不等于任何已知自动摘录）。"""
    known_auto_texts = known_auto_texts or {}
    for paragraph in _paragraphs_of(version):
        if not isinstance(paragraph, dict):
            continue
        provenance = paragraph.get("provenance")
        if provenance in {PROV_USER, PROV_USER_STATED}:
            return True
        if provenance in {PROV_AUTO_HEADING, PROV_AUTO_EXCERPT}:
            continue
        # rewritten_pending_review 或缺失谱系：以内容对照为准。
        if _normalize_excerpt_text(paragraph.get("text")) in known_auto_texts:
            continue
        return True
    return False


def _paragraphs_match_ignoring_title(
    left: Sequence[Dict[str, Any]], right: Sequence[Dict[str, Any]]
) -> bool:
    if len(left) != len(right):
        return False
    for left_para, right_para in zip(left, right):
        if not isinstance(left_para, dict) or not isinstance(right_para, dict):
            return False
        if left_para.get("paragraph_id") != right_para.get("paragraph_id"):
            return False
        if left_para.get("role", "paragraph") != right_para.get("role", "paragraph"):
            return False
        if _normalize_excerpt_text(left_para.get("text")) != _normalize_excerpt_text(
            right_para.get("text")
        ):
            return False
    return True


def _is_legacy_whole_adopted_generated_final(
    version: PersonalWritingVersion,
    parent: Optional[PersonalWritingVersion],
    *,
    source_titles: Optional[set] = None,
) -> bool:
    """旧数据整版采纳生成草稿形成的 manual final 不应被误判为独立手写定稿。

    判定要求：父版本是生成草稿、段落身份/角色/正文与父版本一致，且标题与父草稿
    相同或命中已知来源标题。任何实质性段落改写或独立标题改名都不满足该保守条件。
    """
    if version.kind != "final" or version.variant != "manual":
        return False
    if parent is None or not governance.is_generated_version(parent):
        return False
    child_paragraphs = _paragraphs_of(version)
    parent_paragraphs = _paragraphs_of(parent)
    if not child_paragraphs or not _paragraphs_match_ignoring_title(
        child_paragraphs, parent_paragraphs
    ):
        return False
    child_title = (version.content_json or {}).get("title")
    parent_title = (parent.content_json or {}).get("title")
    if isinstance(child_title, str) and isinstance(parent_title, str):
        if child_title.strip() == parent_title.strip():
            return True
    return governance.title_matches_source(child_title, source_titles or set())


def _has_user_authored_content(
    versions: Sequence[PersonalWritingVersion],
    known_auto_texts: Optional[Dict[str, Dict[str, Any]]] = None,
    *,
    source_titles: Optional[set] = None,
) -> bool:
    """是否存在用户手改/定稿：manual final 或 v1 之后的人工提纲版本，且含真实手写段。

    仅把自动摘录复制进 manual final（如恢复旧稿或旧客户端整版采纳）不算用户创作，
    避免错误谱系把纯自动稿挡在 pending_decision 而无法自动清除。
    """
    by_id = {version.id: version for version in versions}
    for version in versions:
        if version.kind == "final" and version.variant == "manual":
            parent = by_id.get(version.parent_version_id or "")
            if _is_legacy_whole_adopted_generated_final(
                version, parent, source_titles=source_titles
            ):
                continue
            if _version_has_genuine_user_text(version, known_auto_texts):
                return True
        if version.kind == "outline" and int(version.version) > 1:
            if _version_has_genuine_user_text(version, known_auto_texts):
                return True
    return False


async def reconcile_derived_cleanup(
    db: Any,
    writing: PersonalWriting,
    *,
    snapshot: Optional[Any] = None,
    validity: Optional[Dict[str, Any]] = None,
    commit: bool = False,
    reason: Optional[str] = None,
) -> PersonalWriting:
    """按当前快照有效性收敛派生内容状态。

    - 有效/已显式保留：不处理；
    - 失效且无用户手改：自动持久清除（失败落 failed，可重试，读取仍动态脱敏）；
    - 失效且有用户手改：pending_decision，不静默破坏手改，等待显式选择。
    """
    if writing.preservation_decision == "keep_independent":
        return writing
    if validity is None:
        snapshot, validity = await _snapshot_state(db, writing, persist=True)
    if validity.get("valid"):
        return writing
    invalid_reason = reason or validity.get("invalid_reason") or "source_invalidated"
    if writing.derived_cleanup_status == "cleaned":
        return writing

    versions = list(
        (
            await db.execute(
                select(PersonalWritingVersion)
                .where(PersonalWritingVersion.writing_id == writing.id)
                .order_by(PersonalWritingVersion.version.asc())
            )
        )
        .scalars()
        .all()
    )
    # 只读准备：已知自动摘录（文本→多定位）。所有写入变更都必须在下方保存点内完成。
    known_auto_texts = await _known_auto_excerpts(db, writing, versions)

    # R8：谱系纠正、pending_decision 状态写入、自动清理 purge 全部放进同一个
    # SAVEPOINT 隔离边界；保存点外不得提前 flush 这些变更。内层失败只回滚保存点，
    # 绝不 rollback 调用者的来源删除外层事务。
    # 预先捕获标量：保存点失败后 ORM 属性会过期，异常分支不得再触发同步懒加载。
    writing_id = writing.id
    previous_attempts = int(writing.derived_cleanup_attempts or 0)
    previous_detail = dict(writing.derived_cleanup_detail or {})
    try:
        async with db.begin_nested():
            # R1/R9：先按内容对照 + 段落身份纠正历史错误谱系与错链，再决定分支。
            await _correct_stored_lineage(db, writing, versions, known_auto_texts)
            source_titles = await _collect_source_titles(db, writing, versions)

            if _has_user_authored_content(
                versions, known_auto_texts, source_titles=source_titles
            ):
                if writing.derived_cleanup_status != "pending_decision":
                    writing.derived_cleanup_status = "pending_decision"
                    detail = dict(writing.derived_cleanup_detail or {})
                    detail.update(
                        {
                            "detected_at": _iso(_now()),
                            "reason": invalid_reason,
                            "awaiting_decision": True,
                        }
                    )
                    writing.derived_cleanup_detail = detail
                await db.flush()
            else:
                await _purge_auto_derived(
                    db,
                    writing,
                    versions,
                    reason=invalid_reason,
                    known_auto_texts=known_auto_texts,
                )
                await db.flush()
    except Exception as exc:  # noqa: BLE001 - 清理失败必须落可观察状态而非静默留存
        logger.warning(
            "writing.derived_cleanup_failed writing_id=%s error_type=%s",
            writing_id,
            type(exc).__name__,
        )
        # 保存点已回滚；只刷新本作品对象以丢弃清理过程的 ORM 脏状态。
        # 禁止 db.expire_all()：会连带过期调用方外层事务中的笔记等对象，
        # 在异步会话中触发同步懒加载（MissingGreenlet）。版本/链接对象由
        # SAVEPOINT 回滚机制自动过期，且异常分支不再访问它们。
        try:
            await db.refresh(writing)
        except Exception:  # noqa: BLE001
            pass
        safe_error = _safe_cleanup_error(exc)
        writing.derived_cleanup_status = "failed"
        writing.derived_cleanup_attempts = previous_attempts + 1
        writing.derived_cleanup_last_error = safe_error["code"]
        detail = previous_detail
        detail["last_error"] = {**safe_error, "at": _iso(_now())}
        detail["last_failed_reason"] = invalid_reason
        writing.derived_cleanup_detail = detail
        await db.flush()
        if commit:
            await db.commit()
        return writing

    if commit:
        await db.commit()
    return writing


async def handle_snapshots_invalidated(
    db: Any,
    *,
    user_id: str,
    snapshot_ids: Sequence[str],
    reason: str,
) -> List[Dict[str, str]]:
    """删除/撤回事务内挂钩：对绑定这些快照的全部写作执行派生清理收敛（best-effort）。

    返回每篇作品的最终清理状态，供删除响应与可观察任务对齐；绝不向上抛清理异常，
    也绝不回滚调用者事务（单篇失败已在 reconcile 内用保存点隔离并落 failed）。
    """
    if not snapshot_ids:
        return []
    # R7：与保存路径使用一致的作品行锁顺序（按 writing id 升序），避免
    # “先删后存 / 先存后删 / 同时提交”在 PG 行锁上形成死锁或写回竞争。
    writings_stmt = (
        select(PersonalWriting)
        .where(
            PersonalWriting.user_id == str(user_id),
            PersonalWriting.space_key == SPACE_KEY,
            PersonalWriting.source_snapshot_id.in_([str(s) for s in snapshot_ids]),
        )
        .order_by(PersonalWriting.id.asc())
        .with_for_update()
    )
    writings = list((await db.execute(writings_stmt)).scalars().all())
    outcomes: List[Dict[str, str]] = []
    for writing in writings:
        writing_id = writing.id
        try:
            await reconcile_derived_cleanup(
                db, writing, reason=reason, commit=False
            )
            outcomes.append(
                {"writing_id": writing_id, "status": writing.derived_cleanup_status}
            )
        except Exception as exc:  # noqa: BLE001 - 不阻断来源删除主事务
            logger.warning(
                "writing.invalidation_hook_failed writing_id=%s error_type=%s",
                writing_id,
                type(exc).__name__,
            )
            # 单篇意外失败也尽量在外层事务登记 failed，且不影响其余作品收敛。
            try:
                writing.derived_cleanup_status = "failed"
                writing.derived_cleanup_last_error = "derived_cleanup_write_failed"
                await db.flush()
            except Exception:  # noqa: BLE001
                pass
            outcomes.append({"writing_id": writing_id, "status": "failed"})
    return outcomes


async def decide_derived_cleanup(
    db: Any, *, user_id: str, writing_id: str, payload: Dict[str, Any]
) -> WritingResult:
    writing = await _load_writing(db, user_id=user_id, writing_id=writing_id, lock=True)
    decision = payload.get("decision")
    if decision not in {"purge_auto", "keep_independent"}:
        raise PersonalWritingError(
            400, "invalid_decision", "decision 仅支持 purge_auto / keep_independent"
        )
    request_id = payload.get("client_request_id")
    if request_id is not None:
        request_id = str(request_id).strip() or None

    snapshot, validity = await _snapshot_state(db, writing, persist=True)
    if validity.get("valid") and writing.derived_cleanup_status not in {
        "pending_decision",
        "failed",
        "pending",
    }:
        raise PersonalWritingError(
            409, "source_still_valid", "来源快照当前有效，无需处理派生内容"
        )

    # 幂等：同一决定（含同一 client_request_id）重放返回当前状态；改决定需显式新请求。
    if writing.preservation_decision is not None:
        if writing.preservation_decision == decision and (
            not request_id
            or (writing.derived_cleanup_detail or {}).get("decision_request_id") == request_id
        ):
            return WritingResult(
                200,
                {
                    "writing": _writing_dict(writing),
                    "decision": writing.preservation_decision,
                    "replay": True,
                },
                replay=True,
            )
        raise PersonalWritingError(
            409,
            "decision_locked",
            "已作出派生内容处理决定；如需更改请先清除保留标记或联系支持",
        )

    versions = list(
        (
            await db.execute(
                select(PersonalWritingVersion)
                .where(PersonalWritingVersion.writing_id == writing.id)
                .order_by(PersonalWritingVersion.version.asc())
            )
        )
        .scalars()
        .all()
    )
    now = _now()
    known_auto_texts = await _known_auto_excerpts(db, writing, versions)
    await _correct_stored_lineage(db, writing, versions, known_auto_texts)
    if decision == "purge_auto":
        summary = await _purge_auto_derived(
            db,
            writing,
            versions,
            reason=validity.get("invalid_reason") or "user_decision",
            known_auto_texts=known_auto_texts,
            include_rewritten=True,
        )
        writing.preservation_decision = "purge_auto"
        detail = dict(writing.derived_cleanup_detail or {})
        detail.update(
            {
                "decision": "purge_auto",
                "decision_at": _iso(now),
                "decision_request_id": request_id,
                "decision_summary": summary,
            }
        )
        writing.derived_cleanup_detail = detail
    else:
        # 显式保留为独立稿：解除写作侧来源链接（最小审计计数），正文保留并带警示。
        removed_links = 0
        for version in versions:
            for link in await _load_version_links(db, version):
                await db.delete(link)
                removed_links += 1
        writing.preservation_decision = "keep_independent"
        writing.derived_cleanup_status = "preserved"
        writing.derived_cleaned_at = now
        detail = dict(writing.derived_cleanup_detail or {})
        detail.update(
            {
                "decision": "keep_independent",
                "decision_at": _iso(now),
                "decision_request_id": request_id,
                "links_detached": removed_links,
                "warning": PRESERVE_WARNING,
            }
        )
        writing.derived_cleanup_detail = detail
    await db.commit()
    await db.refresh(writing)
    return WritingResult(
        200,
        {"writing": _writing_dict(writing), "decision": decision, "replay": False},
    )


async def retry_derived_cleanup(
    db: Any, *, user_id: str, writing_id: str
) -> WritingResult:
    writing = await _load_writing(db, user_id=user_id, writing_id=writing_id, lock=True)
    if writing.preservation_decision == "keep_independent":
        return WritingResult(200, {"writing": _writing_dict(writing), "replay": True})
    if writing.derived_cleanup_status == "cleaned":
        return WritingResult(200, {"writing": _writing_dict(writing), "replay": True})
    snapshot, validity = await _snapshot_state(db, writing, persist=True)
    if validity.get("valid"):
        raise PersonalWritingError(409, "source_still_valid", "来源快照当前有效，无需清理")
    writing.derived_cleanup_status = "pending"
    writing.derived_cleanup_attempts = int(writing.derived_cleanup_attempts or 0) + 1
    await db.flush()
    writing = await reconcile_derived_cleanup(
        db, writing, snapshot=snapshot, validity=validity, commit=True
    )
    return WritingResult(200, {"writing": _writing_dict(writing)})


_RECOVERY_ID_NAMESPACE = uuid.UUID("8b2f9a41-3b6e-4d8a-9f21-6e0c5b7a1d94")
RECOVERY_DETAIL_KEY = "independent_manual"
RECOVERY_REQUEST_KEY = "recovery_request_id"
RECOVERY_SOURCE_KEY = "recovery_from_writing_id"


async def _find_recovery_by_request(
    db: Any, user_id: str, request_id: str
) -> Optional[PersonalWriting]:
    """按 recovery client_request_id 查找已创建的独立恢复稿（JSON 列跨库兼容）。"""
    rows = list(
        (
            await db.execute(
                select(PersonalWriting).where(
                    PersonalWriting.user_id == str(user_id),
                    PersonalWriting.space_key == SPACE_KEY,
                )
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        detail = row.derived_cleanup_detail or {}
        if isinstance(detail, dict) and detail.get(RECOVERY_REQUEST_KEY) == request_id:
            return row
    return None


async def recover_manual_from_writing(
    db: Any,
    *,
    user_id: str,
    writing_id: str,
    payload: Any,
) -> WritingResult:
    """R7 安全恢复：从服务端脱敏后的底稿中仅抽取用户手写段，创建无来源绑定的新作品。

    - 幂等：同 client_request_id 重放返回 200 与同一新作品，不重复创建；
    - pending_decision 未显式决定前拒绝（要求先 purge_auto/keep_independent）；
    - keep_independent 旧作已可直接编辑，不再走恢复；
    - 新作品不绑定旧快照/旧来源链接，绝不把旧来源正文拼回；旧作品保持原状态且
      旧编辑器保存仍被 409 门禁封锁。
    """
    if not isinstance(payload, dict):
        raise PersonalWritingError(400, "invalid_request", "请求体必须是对象")
    request_id = _require_request_id(payload)
    if payload.get("confirm") is not True:
        raise PersonalWritingError(
            400,
            "confirmation_required",
            "安全恢复必须显式确认 confirm=true（仅保留本人手写段落并创建独立新稿）",
        )

    source_writing = await _load_writing(
        db, user_id=user_id, writing_id=writing_id, lock=True
    )

    existing = await _find_recovery_by_request(db, user_id, request_id)
    if existing is not None:
        existing_source = (existing.derived_cleanup_detail or {}).get(RECOVERY_SOURCE_KEY)
        if existing_source != source_writing.id:
            raise PersonalWritingError(
                409,
                "idempotency_scope_conflict",
                "同一 client_request_id 已用于其他作品的安全恢复",
            )
        view = await _build_version_view(db, existing, await _latest_version(db, existing))
        return WritingResult(
            200,
            {
                "writing": _writing_dict(existing),
                "version": view["version"],
                "recovery": {
                    "source_writing_id": source_writing.id,
                    "kept_paragraphs": (existing.derived_cleanup_detail or {}).get(
                        "kept_paragraphs", 0
                    ),
                    "excluded_auto_paragraphs": (
                        existing.derived_cleanup_detail or {}
                    ).get("excluded_auto_paragraphs", 0),
                    "replay": True,
                },
                "replay": True,
            },
            replay=True,
        )

    if source_writing.preservation_decision == "keep_independent":
        raise PersonalWritingError(
            409,
            "already_independent",
            "该作品已显式保留为独立稿，可直接继续保存；无需安全恢复。",
            {
                "derived_cleanup_status": source_writing.derived_cleanup_status,
                "available_actions": ["save_directly"],
            },
        )

    status = source_writing.derived_cleanup_status or "none"
    if status == "pending_decision":
        raise PersonalWritingError(
            409,
            "decision_required",
            "该作品仍有待决定的派生内容；请先选择清除自动副本或保留为独立稿，再执行安全恢复。",
            {
                "derived_cleanup_status": status,
                "recovery_required": True,
                "available_actions": ["purge_auto", "keep_independent"],
            },
        )

    snapshot, validity = await _snapshot_state(db, source_writing, persist=False)
    snapshot_valid = not _snapshot_invalid(validity)
    if snapshot_valid and status == "none":
        raise PersonalWritingError(
            409,
            "recovery_not_available",
            "来源快照当前有效且无清理记录，无需安全恢复；可直接在原作品保存。",
            {"derived_cleanup_status": status, "snapshot_valid": True},
        )

    versions = list(
        (
            await db.execute(
                select(PersonalWritingVersion)
                .where(PersonalWritingVersion.writing_id == source_writing.id)
                .order_by(PersonalWritingVersion.version.asc())
            )
        )
        .scalars()
        .all()
    )
    if not versions:
        raise PersonalWritingError(409, "recovery_not_available", "原作品没有可恢复的版本")
    latest_version = versions[-1]
    known_auto_texts = await _known_auto_excerpts(db, source_writing, versions)
    raw_paragraphs = _paragraphs_of(latest_version)
    if snapshot_valid:
        safe_paragraphs = raw_paragraphs
    else:
        safe_paragraphs, _safe_links, _changed = _apply_read_redaction(
            raw_paragraphs,
            await _resolved_links_for_version(db, latest_version),
            validity,
            preserved=False,
            known_auto_texts=known_auto_texts,
        )

    kept_paragraphs: List[Dict[str, Any]] = []
    excluded = 0
    for paragraph in safe_paragraphs:
        if not isinstance(paragraph, dict):
            continue
        text = paragraph.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        if paragraph.get("redacted") is True or text == TOMBSTONE_TEXT:
            excluded += 1
            continue
        if paragraph.get("provenance") in {PROV_AUTO_HEADING, PROV_AUTO_EXCERPT}:
            excluded += 1
            continue
        if _matches_known_auto_text(
            _normalize_excerpt_text(text), known_auto_texts
        ):
            excluded += 1
            continue
        kept_paragraphs.append(
            {
                key: paragraph[key]
                for key in ("paragraph_id", "role", "text", "provenance")
                if key in paragraph
            }
        )

    if not kept_paragraphs:
        raise PersonalWritingError(
            409,
            "no_manual_paragraphs",
            "脱敏后的底稿中没有可保留的本人手写段落；为避免把来源原文拼回新作品，未创建恢复稿。",
            {
                "derived_cleanup_status": status,
                "excluded_auto_paragraphs": excluded,
                "available_actions": ["keep_independent", "purge_auto"],
            },
        )

    new_writing_id = str(
        uuid.uuid5(_RECOVERY_ID_NAMESPACE, f"{user_id}:{source_writing.id}:{request_id}")
    )
    now = _now()
    new_writing = PersonalWriting(
        id=new_writing_id,
        user_id=str(user_id),
        space_key=SPACE_KEY,
        title="手动恢复手稿",
        status="draft",
        current_version=0,
        source_snapshot_id=None,
        derived_cleanup_status="none",
        preservation_decision=None,
        derived_cleanup_attempts=0,
        derived_cleanup_detail={
            RECOVERY_DETAIL_KEY: True,
            RECOVERY_REQUEST_KEY: request_id,
            RECOVERY_SOURCE_KEY: source_writing.id,
            "recovered_at": _iso(now),
            "kept_paragraphs": len(kept_paragraphs),
            "excluded_auto_paragraphs": excluded,
            "independent_manual": True,
        },
        created_at=now,
        updated_at=now,
    )
    db.add(new_writing)
    await db.flush()

    new_version = await _insert_version(
        db,
        writing=new_writing,
        kind="final",
        variant="manual",
        title="手动恢复手稿",
        paragraphs=kept_paragraphs,
        parent=None,
        source_snapshot_id=None,
        client_request_id=request_id,
        request_digest=_request_digest({"recovery": request_id, "confirm": True}),
        inherit_links=False,
        operation=OP_VERSION,
        idem_target_version=1,
    )
    await db.commit()
    await db.refresh(new_writing)
    view = await _build_version_view(db, new_writing, new_version)
    return WritingResult(
        201,
        {
            "writing": _writing_dict(new_writing),
            "version": view["version"],
            "recovery": {
                "source_writing_id": source_writing.id,
                "kept_paragraphs": len(kept_paragraphs),
                "excluded_auto_paragraphs": excluded,
            },
        },
    )


async def preview_derived_cleanup(
    db: Any,
    *,
    user_id: str,
    writing_id: str,
) -> Dict[str, Any]:
    """只读影响预览：统计将被清除的自动段落/链接与将保留的手写段落，不触发写入。"""
    writing = await _load_writing(db, user_id=user_id, writing_id=writing_id)
    _snapshot, validity = await _snapshot_state(db, writing, persist=False)
    versions = list(
        (
            await db.execute(
                select(PersonalWritingVersion)
                .where(PersonalWritingVersion.writing_id == writing.id)
                .order_by(PersonalWritingVersion.version.asc())
            )
        )
        .scalars()
        .all()
    )
    known_auto_texts = await _known_auto_excerpts(db, writing, versions)
    auto_paragraphs = 0
    hand_paragraphs = 0
    source_links = 0
    for version in versions:
        links = await _load_version_links(db, version)
        source_links += len(links)
        linked_ordinals = {
            int(link.target_ordinal) for link in links if link.target_ordinal is not None
        }
        for index, paragraph in enumerate(_paragraphs_of(version)):
            if not isinstance(paragraph, dict) or paragraph.get("text") == TOMBSTONE_TEXT:
                continue
            is_auto = (
                paragraph.get("provenance") in {PROV_AUTO_HEADING, PROV_AUTO_EXCERPT}
                or index in linked_ordinals
                or _matches_known_auto_text(
                    _normalize_excerpt_text(paragraph.get("text")), known_auto_texts
                )
            )
            if is_auto:
                auto_paragraphs += 1
            else:
                hand_paragraphs += 1
    preserved = writing.preservation_decision == "keep_independent"
    return {
        "writing_id": writing.id,
        "status": writing.derived_cleanup_status,
        "source_valid": bool(validity.get("valid")),
        "invalid_reason": validity.get("invalid_reason"),
        "preservation_decision": writing.preservation_decision,
        "preserved_with_risk_warning": preserved,
        "warning": PRESERVE_WARNING if preserved else None,
        "counts": {
            "versions": len(versions),
            "auto_paragraphs": auto_paragraphs,
            "handwritten_paragraphs": hand_paragraphs,
            "source_links": source_links,
        },
        "requires_explicit_decision": hand_paragraphs > 0 and not preserved,
        "available_actions": (
            ["retry"]
            if writing.derived_cleanup_status == "failed"
            else ["purge_auto", "keep_independent"]
        ),
    }


async def _build_version_view(
    db: Any,
    writing: PersonalWriting,
    row: PersonalWritingVersion,
    *,
    validity: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    if validity is None:
        _snapshot, validity = await _snapshot_state(db, writing)
    links = await _resolved_links_for_version(db, row)
    preserved = writing.preservation_decision == "keep_independent"
    paragraphs = _paragraphs_of(row)
    known_auto_texts = await _known_auto_excerpts(db, writing)
    paragraphs, links, redacted = _apply_read_redaction(
        paragraphs,
        links,
        validity,
        preserved=preserved,
        known_auto_texts=known_auto_texts,
    )
    version_dict = _version_dict(row)
    version_dict["paragraphs"] = paragraphs
    # R18：标题/review 字段统一来源治理（旧数据读时兜底，清理失败也不回显来源标记）。
    await _govern_version_dict(
        db, writing, row, version_dict, validity=validity
    )
    # 治理可能复制 paragraphs（review 收敛），同步回视图顶层。
    paragraphs = version_dict.get("paragraphs", paragraphs)
    if preserved:
        warning = PRESERVE_WARNING
    elif writing.derived_cleanup_status == "pending_decision":
        warning = PENDING_DECISION_WARNING
    elif redacted:
        warning = PENDING_DECISION_WARNING
    else:
        warning = None
    return {
        "version": version_dict,
        "paragraphs": paragraphs,
        "source_links": links,
        "source_availability": {
            "total": len(links),
            "available": sum(1 for link in links if link["available"]),
            "unavailable": sum(1 for link in links if not link["available"]),
        },
        "redacted": redacted,
        "preserved_independent": preserved,
        "warning": warning,
    }


# ---------------------------------------------------------------------------
# 版本写入与来源继承
# ---------------------------------------------------------------------------


def _classify_paragraph_lineage(
    parent: Optional[PersonalWritingVersion],
    paragraphs: List[Dict[str, Any]],
    known_auto_texts: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    pid_locators: Optional[Dict[str, List[Tuple[str, int]]]] = None,
    preferred_version_ids: Optional[set] = None,
    version_paragraphs: Optional[Dict[str, List[Dict[str, Any]]]] = None,
) -> Dict[int, Tuple[str, int]]:
    """P1-3/R1/R9：落库前判定每段来源属性，并给出可继承证据的 新序号→(来源版本,序号) 计划。

    判定优先级（R9 起身份优先于文本）：
    1. 用户显式 user_stated：本人陈述，不继承原文 evidence；
    2. 与父版本同 paragraph_id 且文案未变：稳定同一段落（允许 rename/reorder），
       继承父段落 provenance 与实际来源链接——即使文本与其他来源完全相同，也不串号；
    3. 文案命中已知自动摘录（含恢复旧稿/父版本被错选）：保守认定 auto_excerpt，
       证据定位优先取同 paragraph_id 的跨版本稳定位置；无身份且多来源同文时不默认
       第一条，只做保守遮蔽并标 needs_review；
    4. 同 ID 但文案改变且不命中自动摘录：rewritten_pending_review，不复制 evidence；
    5. 无匹配：用户手写段落。
    """
    known_auto_texts = known_auto_texts or {}
    pid_locators = pid_locators or {}
    version_paragraphs = version_paragraphs or {}
    parent_paragraphs: List[Dict[str, Any]] = []
    pid_to_ordinal: Dict[str, int] = {}
    if parent is not None:
        parent_content = parent.content_json or {}
        parent_paragraphs = (
            parent_content.get("paragraphs", []) if isinstance(parent_content, dict) else []
        )
        _validate_paragraph_identity(paragraphs, parent_paragraphs)
        pid_to_ordinal = {
            p.get("paragraph_id"): index
            for index, p in enumerate(parent_paragraphs)
            if isinstance(p, dict) and p.get("paragraph_id")
        }
    inherit_plan: Dict[int, Tuple[str, int]] = {}

    def _mark_auto(new_index: int, paragraph: Dict[str, Any], locator: Optional[Dict[str, Any]], ambiguous: bool) -> None:
        paragraph["provenance"] = (
            PROV_AUTO_HEADING if paragraph.get("role") == "heading" else PROV_AUTO_EXCERPT
        )
        paragraph.pop("review", None)
        if locator and locator.get("version_id") and locator.get("ordinal") is not None:
            inherit_plan[new_index] = (str(locator["version_id"]), int(locator["ordinal"]))
            paragraph["lineage_status"] = "confirmed"
        elif ambiguous:
            # 同文命中多个来源且无稳定身份：保守按自动摘录遮蔽，但不指定证据。
            paragraph["lineage_status"] = "needs_review"
            paragraph["review"] = {
                "status": "pending_review",
                "reason": "ambiguous_source_match",
                "message": "相同文本来自多个来源，无法自动确定出处，请在来源图中核对。",
                "evidence_detached": True,
            }
        else:
            paragraph["lineage_status"] = "confirmed"

    for new_index, paragraph in enumerate(paragraphs):
        if paragraph.get("user_stated") is True:
            paragraph["provenance"] = PROV_USER_STATED
            paragraph["lineage_status"] = "manual"
            paragraph.pop("review", None)
            continue

        pid = paragraph.get("paragraph_id")
        matched_ordinal: Optional[int] = None
        if pid and pid in pid_to_ordinal:
            matched_ordinal = pid_to_ordinal[pid]
        else:
            derived = paragraph.get("derived_from_paragraph_id")
            if derived and derived in pid_to_ordinal:
                matched_ordinal = pid_to_ordinal[derived]

        parent_paragraph = (
            parent_paragraphs[matched_ordinal] if matched_ordinal is not None else None
        )
        parent_text = (
            parent_paragraph.get("text", "") if isinstance(parent_paragraph, dict) else ""
        )
        same_as_parent = (
            matched_ordinal is not None and paragraph.get("text") == parent_text
        )

        # 2) 稳定段落身份且文本未变：优先继承，避免同文异篇串号（R9）。
        if same_as_parent and parent is not None:
            inherited_provenance = (
                parent_paragraph.get("provenance") if isinstance(parent_paragraph, dict) else None
            )
            paragraph["provenance"] = inherited_provenance or PROV_USER
            inherit_plan[new_index] = (parent.id, int(matched_ordinal))
            parent_lineage_status = (
                parent_paragraph.get("lineage_status")
                if isinstance(parent_paragraph, dict)
                else None
            )
            parent_review = (
                parent_paragraph.get("review")
                if isinstance(parent_paragraph, dict)
                else None
            )
            if (
                parent_lineage_status == "needs_review"
                or (isinstance(parent_review, dict) and parent_review)
                or inherited_provenance == PROV_REWRITTEN
            ):
                # R20：原样继承改写/待核对段时保留待核对语义，不得升级为 confirmed。
                paragraph["lineage_status"] = "needs_review"
                if isinstance(parent_review, dict) and parent_review:
                    paragraph["review"] = {
                        key: parent_review[key]
                        for key in ("status", "reason", "message", "evidence_detached")
                        if key in parent_review
                    }
                else:
                    paragraph["review"] = {
                        "status": "pending_review",
                        "reason": "fact_changed",
                        "message": "该段由原文改写，待核对；如确为本人陈述，可显式标记为本人陈述。",
                        "evidence_detached": True,
                    }
            elif inherited_provenance in {PROV_AUTO_HEADING, PROV_AUTO_EXCERPT}:
                paragraph["lineage_status"] = "confirmed"
            else:
                paragraph["lineage_status"] = "manual"
            continue

        # 3) 内容对照：保守识别自动摘录（即使父版本被错选成最新版）。
        locators = known_auto_texts.get(_normalize_excerpt_text(paragraph.get("text"))) or []
        if locators:
            stable = pid_locators.get(pid) if pid else None
            # R20：同 id 跨批次/跨变体时，优先在当前父草稿所属批次内定位，
            # 避免把其他批次同 pid 的来源串到本次采纳。
            if stable and preferred_version_ids:
                scoped = [
                    loc for loc in stable if loc[0] in preferred_version_ids
                ]
                if scoped:
                    stable = scoped
            # R20 阻断修复：pid 稳定定位只有在“定位版本该序号段落的正文与当前
            # 正文完全一致”时才可作为证据。正文已被换成另一段摘录时，旧 pid 定位
            # （旧 hash/旧区间）必须废弃，禁止把新正文挂到旧引用。
            verified_stable: Optional[Tuple[str, int]] = None
            if stable:
                for candidate_version_id, candidate_ordinal in stable:
                    source_paragraphs = version_paragraphs.get(candidate_version_id)
                    if not source_paragraphs:
                        continue
                    if not (0 <= candidate_ordinal < len(source_paragraphs)):
                        continue
                    candidate_paragraph = source_paragraphs[candidate_ordinal]
                    if not isinstance(candidate_paragraph, dict):
                        continue
                    if _normalize_excerpt_text(
                        candidate_paragraph.get("text")
                    ) != _normalize_excerpt_text(paragraph.get("text")):
                        continue
                    verified_stable = (candidate_version_id, candidate_ordinal)
                    break
            if verified_stable is not None:
                stable_version_id, stable_ordinal = verified_stable
                stable_locator = {
                    "version_id": stable_version_id,
                    "ordinal": stable_ordinal,
                    "paragraph_id": pid,
                }
                _mark_auto(new_index, paragraph, stable_locator, ambiguous=False)
            elif len(locators) == 1:
                _mark_auto(new_index, paragraph, locators[0], ambiguous=False)
            else:
                _mark_auto(new_index, paragraph, None, ambiguous=True)
            continue

        if parent is None or matched_ordinal is None:
            paragraph["provenance"] = PROV_USER
            paragraph["lineage_status"] = "manual"
            continue

        # 4) 同 ID 但文案改变且不命中已知自动摘录：改写待核对，不复制 evidence。
        paragraph["provenance"] = PROV_REWRITTEN
        paragraph["lineage_status"] = "needs_review"
        paragraph["review"] = {
            "status": "pending_review",
            "reason": "fact_changed",
            "message": "该段由原文改写，待核对；如确为本人陈述，可显式标记为本人陈述。",
            "evidence_detached": True,
        }
    return inherit_plan


async def _copy_inherited_links(
    db: Any,
    *,
    parent: Optional[PersonalWritingVersion],
    new_version: PersonalWritingVersion,
    inherit_plan: Dict[int, Tuple[str, int]],
    origin: str,
) -> None:
    if not inherit_plan:
        return
    # 证据可能来自真实底稿版本（恢复旧稿时不一定是当前 parent），按来源版本缓存链接。
    links_cache: Dict[str, List[PersonalSourceLink]] = {}

    async def _links_for(version_id: str) -> List[PersonalSourceLink]:
        if version_id not in links_cache:
            links_cache[version_id] = list(
                (
                    await db.execute(
                        select(PersonalSourceLink).where(
                            PersonalSourceLink.target_type == "writing_version",
                            PersonalSourceLink.target_id == version_id,
                        )
                    )
                )
                .scalars()
                .all()
            )
        return links_cache[version_id]

    for new_index, (source_version_id, source_ordinal) in inherit_plan.items():
        for old_link in await _links_for(source_version_id):
            if old_link.target_ordinal != source_ordinal:
                continue
            db.add(
                PersonalSourceLink(
                    id=str(uuid.uuid4()),
                    user_id=new_version.user_id,
                    space_key=SPACE_KEY,
                    target_type="writing_version",
                    target_id=new_version.id,
                    target_version=int(new_version.version),
                    target_ordinal=new_index,
                    source_note_id=old_link.source_note_id,
                    source_note_version=old_link.source_note_version,
                    source_char_start=old_link.source_char_start,
                    source_char_end=old_link.source_char_end,
                    quote_hash=old_link.quote_hash,
                    snapshot_id=old_link.snapshot_id,
                    relation=old_link.relation,
                    origin=origin,
                    batch_id=None,
                    created_at=_now(),
                )
            )


def _normalize_link_refs(
    refs_by_ordinal: Dict[int, Any],
) -> Dict[int, List[Dict[str, Any]]]:
    """把 ``{ordinal: ref | [ref, ...]}`` 统一为每段多条引用（同文异篇）。"""
    normalized: Dict[int, List[Dict[str, Any]]] = {}
    for ordinal, value in refs_by_ordinal.items():
        if value is None:
            continue
        refs = value if isinstance(value, list) else [value]
        cleaned = [ref for ref in refs if isinstance(ref, dict)]
        if cleaned:
            normalized[int(ordinal)] = cleaned
    return normalized


def _hint_version_in_adoptable_lineage(
    source_version: PersonalWritingVersion,
    parent: Optional[PersonalWritingVersion],
    writing: PersonalWriting,
) -> bool:
    """R20/P1-B：显式所选草稿必须属于本作品可采纳谱系。

    P1-B：来源身份只取决于“来源版本本身”是否合法——同一作品（``_load_version``
    已校验用户与作品）当前来源快照下、有生成批次记录的 draft。编辑底稿
    （``parent``）可以是手写定稿、提纲、同批次草稿或其他批次草稿；不得因
    底稿不是同批次/同草稿而静默忽略逐段采纳来源，否则会丢来源证据。
    非草稿（outline/final）、跨快照或无批次草稿仍不可作为来源。
    """
    if source_version.kind != "draft":
        return False
    if source_version.source_snapshot_id != writing.source_snapshot_id:
        return False
    if not getattr(source_version, "generation_batch_id", None):
        return False
    return True


def _source_paragraph_lineage_meta(source_paragraph: Dict[str, Any]) -> Dict[str, Any]:
    """从已存储草稿段落提取需要原样保留的 provenance/lineage/review 语义。"""
    source_review = source_paragraph.get("review")
    source_status = source_paragraph.get("lineage_status")
    source_provenance = source_paragraph.get("provenance")
    if not source_status:
        if source_provenance in {PROV_AUTO_HEADING, PROV_AUTO_EXCERPT}:
            source_status = "confirmed"
        elif source_provenance == PROV_REWRITTEN:
            source_status = "needs_review"
        else:
            source_status = "manual"
    return {
        "provenance": source_provenance,
        "lineage_status": source_status,
        "review": source_review if isinstance(source_review, dict) else None,
    }


def _raise_invalid_source_lineage(reason: str, message: str, **extra: Any) -> None:
    body = {"reason": reason}
    body.update(extra)
    raise PersonalWritingError(400, "invalid_source_lineage", message, body)


async def _resolve_adoption_lineage_hints(
    db: Any,
    *,
    writing: PersonalWriting,
    paragraphs: List[Dict[str, Any]],
    parent: Optional[PersonalWritingVersion] = None,
    validity: Optional[Dict[str, Any]] = None,
) -> tuple[Dict[int, Tuple[str, int]], Dict[int, Dict[str, Any]]]:
    """R20/P1-B：复核逐段采纳携带的 ``source_version_id/source_link_id`` 定位提示。

    客户端只允许提供段落 ID/角色/正文与来源版本定位；来源原文、引用字段一律不被
    信任。服务端始终复核用户、作品、当前快照、来源草稿身份、段落身份/角色/正文
    与来源链接：
    - 合法来源草稿 + 段落/角色匹配 + 正文完全一致 + 有链接：返回精确继承计划，
      保留来源证据与源审核语义（改写段仍 needs_review，不升级 confirmed）；
    - 合法来源草稿 + 段落/角色匹配 + 正文已由用户修改：不继承任何证据，但显式
      归类为 rewritten_pending_review / needs_review，绝不冒充普通手写；
    - 非法组合（非草稿、跨快照、无生成批次、来源段落缺失/角色不符、显式链接 ID
      伪造）：明确 400 invalid_source_lineage 拒绝，不写入新版本、不破坏旧版本；
    - 来源段落无独立链接但正文完全一致：保留源 provenance/审核语义，不复制启发式
      证据，也不降级为手写。

    返回 ``(hints, meta)``，meta 额外携带 ``adoption_mode`` 供落库时区分
    exact / exact_no_links / modified。
    """
    hints: Dict[int, Tuple[str, int]] = {}
    meta: Dict[int, Dict[str, Any]] = {}
    if not any(isinstance(p, dict) and p.get("source_version_id") for p in paragraphs):
        return hints, meta
    if validity is not None and not validity.get("valid"):
        # 来源已失效：写入门禁会阻止普通保存；这里不继承任何证据。
        return hints, meta

    for new_index, paragraph in enumerate(paragraphs):
        if not isinstance(paragraph, dict):
            continue
        source_version_id = paragraph.get("source_version_id")
        if not source_version_id:
            continue
        source_version = await _load_version(
            db, writing, version_id=str(source_version_id)
        )
        if not _hint_version_in_adoptable_lineage(source_version, parent, writing):
            if source_version.kind != "draft":
                reason = "source_version_not_draft"
            elif source_version.source_snapshot_id != writing.source_snapshot_id:
                reason = "source_snapshot_mismatch"
            else:
                reason = "source_version_missing_batch"
            _raise_invalid_source_lineage(
                reason,
                "来源版本不是本作品当前快照的可采纳生成草稿，已拒绝该来源定位",
            )
        source_paragraphs = _paragraphs_of(source_version)
        pid = paragraph.get("paragraph_id")
        source_ordinal: Optional[int] = None
        for ordinal, candidate in enumerate(source_paragraphs):
            if isinstance(candidate, dict) and candidate.get("paragraph_id") == pid:
                source_ordinal = ordinal
                break
        if source_ordinal is None:
            _raise_invalid_source_lineage(
                "source_paragraph_missing",
                "指定的来源段落不存在于该草稿版本，已拒绝该来源定位",
            )
        source_paragraph = source_paragraphs[source_ordinal]
        if not isinstance(source_paragraph, dict):
            _raise_invalid_source_lineage(
                "source_paragraph_missing",
                "指定的来源段落不存在于该草稿版本，已拒绝该来源定位",
            )
        if paragraph.get("role") and source_paragraph.get("role"):
            if paragraph.get("role") != source_paragraph.get("role"):
                _raise_invalid_source_lineage(
                    "source_role_mismatch",
                    "来源段落角色与草稿存储内容不一致，已拒绝该来源定位",
                )

        link_rows = list(
            (
                await db.execute(
                    select(PersonalSourceLink).where(
                        PersonalSourceLink.target_type == "writing_version",
                        PersonalSourceLink.target_id == source_version.id,
                        PersonalSourceLink.target_ordinal == source_ordinal,
                    )
                )
            )
            .scalars()
            .all()
        )
        explicit_link_id = paragraph.get("source_link_id")
        if explicit_link_id and not any(
            row.id == str(explicit_link_id) for row in link_rows
        ):
            _raise_invalid_source_lineage(
                "explicit_source_link_mismatch",
                "指定的来源链接不存在或不属于该段落，已拒绝该来源定位",
            )

        if paragraph.get("text") != source_paragraph.get("text"):
            # 用户修改了采纳段正文：不复制旧 hash/区间，且强制待核对改写语义，
            # 即使新正文碰巧等于其他已知自动摘录也不得冒充普通手写或已核实原文。
            meta[new_index] = {
                "adoption_mode": "modified",
                "provenance": PROV_REWRITTEN,
                "lineage_status": "needs_review",
                "review": {
                    "status": "pending_review",
                    "reason": "fact_changed",
                    "message": "该段由原文改写，待核对；如确为本人陈述，可显式标记为本人陈述。",
                    "evidence_detached": True,
                },
            }
            continue

        source_meta = _source_paragraph_lineage_meta(source_paragraph)
        if not link_rows:
            # 原样采纳但来源段本身无独立证据（如纯手写/标题）：保留其来源属性，
            # 不复制分类器可能启发式匹配到的其他证据。
            meta[new_index] = {**source_meta, "adoption_mode": "exact_no_links"}
            continue

        hints[new_index] = (source_version.id, source_ordinal)
        meta[new_index] = {**source_meta, "adoption_mode": "exact"}
    return hints, meta


async def _add_outline_source_links(
    db: Any,
    *,
    version: PersonalWritingVersion,
    refs_by_ordinal: Dict[int, Any],
    relation: str = "evidence",
    origin: str = "rule",
    batch_id: Optional[str] = None,
) -> None:
    for ordinal, refs in _normalize_link_refs(refs_by_ordinal).items():
        for ref in refs:
            db.add(
                PersonalSourceLink(
                    id=str(uuid.uuid4()),
                    user_id=version.user_id,
                    space_key=SPACE_KEY,
                    target_type="writing_version",
                    target_id=version.id,
                    target_version=int(version.version),
                    target_ordinal=ordinal,
                    source_note_id=ref["note_id"],
                    source_note_version=int(ref["note_version"]),
                    source_char_start=int(ref["char_start"]),
                    source_char_end=int(ref["char_end"]),
                    quote_hash=ref["quote_hash"],
                    snapshot_id=ref.get("snapshot_id") or version.source_snapshot_id,
                    relation=relation,
                    origin=origin,
                    batch_id=batch_id,
                    created_at=_now(),
                )
            )


def _generation_citation_refs(
    paragraphs: Sequence[Dict[str, Any]],
) -> Dict[int, List[Dict[str, Any]]]:
    """R20：从已通过服务端校验的生成段落 citations 提取可落库引用。

    只复制核验字段（note/版本/区间/hash/snapshot），不保存 quote 原文到链接表；
    任何缺字段/类型异常的 citation 一律跳过（校验层已拦截，这里是纵深防御）。
    """
    refs_by_ordinal: Dict[int, List[Dict[str, Any]]] = {}
    for ordinal, paragraph in enumerate(paragraphs or []):
        if not isinstance(paragraph, dict):
            continue
        citations = paragraph.get("citations")
        if not isinstance(citations, list):
            continue
        seen: set[tuple] = set()
        rows: List[Dict[str, Any]] = []
        for cite in citations:
            if not isinstance(cite, dict):
                continue
            try:
                note_id = str(cite["note_id"])
                note_version = int(cite["note_version"])
                char_start = int(cite["char_start"])
                char_end = int(cite["char_end"])
                quote_hash = str(cite["quote_hash"]).strip().lower()
            except (KeyError, TypeError, ValueError):
                continue
            if (
                not note_id
                or not quote_hash
                or char_start < 0
                or char_end <= char_start
            ):
                continue
            dedupe_key = (
                note_id,
                note_version,
                char_start,
                char_end,
                quote_hash,
            )
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            rows.append(
                {
                    "note_id": note_id,
                    "note_version": note_version,
                    "char_start": char_start,
                    "char_end": char_end,
                    "quote_hash": quote_hash,
                    "snapshot_id": cite.get("snapshot_id"),
                }
            )
        if rows:
            refs_by_ordinal[ordinal] = rows
    return refs_by_ordinal


async def _insert_version(
    db: Any,
    *,
    writing: PersonalWriting,
    kind: str,
    variant: str,
    title: Optional[str],
    paragraphs: List[Dict[str, Any]],
    parent: Optional[PersonalWritingVersion],
    source_snapshot_id: Optional[str],
    generation_batch_id: Optional[str] = None,
    client_request_id: Optional[str] = None,
    request_digest: Optional[str] = None,
    inherit_links: bool = False,
    outline_refs: Optional[Dict[int, Any]] = None,
    source_link_refs: Optional[Dict[int, Any]] = None,
    inherit_plan_overrides: Optional[Dict[int, Tuple[str, int]]] = None,
    inherit_plan_meta: Optional[Dict[int, Dict[str, Any]]] = None,
    preferred_source_version_ids: Optional[set] = None,
    operation: Optional[str] = None,
    idem_target_version: Optional[int] = None,
) -> PersonalWritingVersion:
    now = _now()
    next_version = int(writing.current_version or 0) + 1
    _fill_paragraph_ids(paragraphs, writing.id, next_version)
    inherit_plan: Dict[int, Tuple[str, int]] = {}
    if inherit_links:
        # 必须在构造 content_json/flush 前完成段落属性判定，JSON 列才能持久化 provenance。
        # R1：即使 parent 缺省/选错，也按已知自动摘录内容保守识别。
        # R9：同时构建 paragraph_id 稳定身份索引，来源继承以身份为主、文本匹配仅兜底。
        all_versions = list(
            (
                await db.execute(
                    select(PersonalWritingVersion)
                    .where(PersonalWritingVersion.writing_id == writing.id)
                    .order_by(PersonalWritingVersion.version.asc())
                )
            )
            .scalars()
            .all()
        )
        known_auto_texts = await _known_auto_excerpts(db, writing, all_versions)
        identity = await _build_paragraph_identity_index(db, all_versions)
        pid_locators = _pid_locator_map(identity)
        version_paragraphs = {
            candidate.id: _paragraphs_of(candidate) for candidate in all_versions
        }
        if preferred_source_version_ids is None and parent is not None:
            # R20：父版本属于某生成批次时，跨版本稳定定位优先限定在同批变体，
            # 防止同 pid 不同批次/变体串来源。
            parent_batch_id = getattr(parent, "generation_batch_id", None)
            if parent_batch_id:
                preferred_source_version_ids = {
                    candidate.id
                    for candidate in all_versions
                    if candidate.generation_batch_id == parent_batch_id
                }
                preferred_source_version_ids.add(parent.id)
        inherit_plan = _classify_paragraph_lineage(
            parent,
            paragraphs,
            known_auto_texts=known_auto_texts,
            pid_locators=pid_locators,
            preferred_version_ids=preferred_source_version_ids,
            version_paragraphs=version_paragraphs,
        )
        # R20：逐段采纳时服务端复核过的精确来源定位（本批变体 + pid + 原 draft id）
        # 覆盖文本/身份启发式判定；只允许指向已核验的存储版本与序号。
        if inherit_plan_overrides:
            inherit_plan.update(inherit_plan_overrides)
        # R20/P1-B：逐段采纳的精确来源定位与三种模式：
        # exact 覆盖启发式并继承源证据；exact_no_links 保留源属性但不继承启发式证据；
        # modified 表示用户已改正文，强制 rewritten/needs_review 且移除任何不匹配证据。
        for meta_index, meta in (inherit_plan_meta or {}).items():
            if not (0 <= meta_index < len(paragraphs)):
                continue
            target_paragraph = paragraphs[meta_index]
            if not isinstance(target_paragraph, dict):
                continue
            adoption_mode = meta.get("adoption_mode")
            if adoption_mode == "modified":
                inherit_plan.pop(meta_index, None)
                target_paragraph["provenance"] = PROV_REWRITTEN
                target_paragraph["lineage_status"] = "needs_review"
                modified_review = meta.get("review") or {}
                target_paragraph["review"] = {
                    key: modified_review[key]
                    for key in ("status", "reason", "message", "evidence_detached")
                    if key in modified_review
                }
                continue
            if adoption_mode == "exact_no_links":
                # 原样采纳但源段无独立证据：不得保留分类器启发式派生的其他证据计划。
                inherit_plan.pop(meta_index, None)
            if meta.get("lineage_status"):
                target_paragraph["lineage_status"] = meta["lineage_status"]
            if meta.get("provenance"):
                target_paragraph["provenance"] = meta["provenance"]
            source_review = meta.get("review")
            if isinstance(source_review, dict) and source_review:
                target_paragraph["review"] = {
                    key: source_review[key]
                    for key in ("status", "reason", "message", "evidence_detached")
                    if key in source_review
                }
            elif meta.get("lineage_status") == "needs_review":
                target_paragraph["review"] = {
                    "status": "pending_review",
                    "reason": "fact_changed",
                    "message": "该段由原文改写，待核对；如确为本人陈述，可显式标记为本人陈述。",
                    "evidence_detached": True,
                }
            elif meta.get("lineage_status") in {"confirmed", "manual"}:
                target_paragraph.pop("review", None)
    sha = content_sha256(title, paragraphs)
    row = PersonalWritingVersion(
        id=str(uuid.uuid4()),
        writing_id=writing.id,
        user_id=writing.user_id,
        version=next_version,
        parent_version_id=parent.id if parent is not None else None,
        kind=kind,
        variant=variant,
        content_json={"title": title, "paragraphs": paragraphs},
        content_sha256=sha,
        source_snapshot_id=source_snapshot_id,
        generation_batch_id=generation_batch_id,
        client_request_id=client_request_id,
        request_digest=request_digest,
        operation=operation,
        idem_target_version=idem_target_version,
        idem_parent_version_id=parent.id if parent is not None else None,
        created_at=now,
    )
    db.add(row)
    await db.flush()
    if outline_refs:
        await _add_outline_source_links(db, version=row, refs_by_ordinal=outline_refs)
    if source_link_refs:
        # R20：生成草稿双稿同事务落独立来源链接（与草稿版本原子提交）。
        await _add_outline_source_links(
            db,
            version=row,
            refs_by_ordinal=source_link_refs,
            relation="evidence",
            # CHECK 约束仅允许 model/user_edit/rule；引用由模型产出并经服务端核验。
            origin="model",
            batch_id=generation_batch_id,
        )
    if inherit_links and inherit_plan:
        await _copy_inherited_links(
            db,
            parent=parent,
            new_version=row,
            inherit_plan=inherit_plan,
            origin="user_edit",
        )
    writing.current_version = next_version
    writing.updated_at = now
    return row


# ---------------------------------------------------------------------------
# 写作对象创建 / 列表 / 详情
# ---------------------------------------------------------------------------


def _build_initial_outline(
    snapshot_body: Dict[str, Any],
) -> tuple[List[Dict[str, Any]], Dict[int, Dict[str, Any]]]:
    """从已解析快照确定性生成提纲 v1（不调用模型）。"""
    paragraphs: List[Dict[str, Any]] = []
    refs: Dict[int, Dict[str, Any]] = {}
    for item in snapshot_body.get("items", []):
        if not item.get("valid"):
            continue
        # R18：自动 heading 不得拼接笔记标题/来源片段（删除来源后会成为残留标记），
        # 只使用固定中性枚举；段落身份由稳定 paragraph_id 与来源链接承载。
        paragraphs.append(
            {
                "paragraph_id": str(uuid.uuid4()),
                "role": "heading",
                "text": governance.NEUTRAL_SOURCE_HEADING,
                "provenance": PROV_AUTO_HEADING,
            }
        )
        for source_paragraph in item.get("paragraphs", []):
            ordinal = len(paragraphs)
            paragraphs.append(
                {
                    "paragraph_id": source_paragraph.get("paragraph_id") or str(uuid.uuid4()),
                    "role": "paragraph",
                    "text": source_paragraph.get("quote", ""),
                    "provenance": PROV_AUTO_EXCERPT,
                }
            )
            refs[ordinal] = {
                "note_id": item["note_id"],
                "note_version": int(item["note_version"]),
                "char_start": source_paragraph["char_start"],
                "char_end": source_paragraph["char_end"],
                "quote_hash": source_paragraph["quote_hash"],
            }
    if len(paragraphs) > MAX_PARAGRAPHS:
        raise PersonalWritingError(
            400, "outline_too_large", "快照段落过多，无法生成提纲，请缩小素材范围后重试"
        )
    if not paragraphs:
        raise PersonalWritingError(400, "empty_snapshot", "快照没有可用段落，无法创建写作")
    return paragraphs, refs


async def create_writing(db: Any, *, user_id: str, payload: Any) -> WritingResult:
    if not isinstance(payload, dict):
        raise PersonalWritingError(400, "invalid_request", "请求体必须是对象")
    allowed = {"client_request_id", "title", "snapshot_id"}
    unknown = sorted(set(payload) - allowed)
    if unknown:
        raise PersonalWritingError(400, "invalid_request", f"不支持的字段：{', '.join(unknown)}")
    request_id = _require_request_id(payload)
    digest = _request_digest(payload)

    # personal_writings 表不保存请求键；创建幂等由首个提纲版本的 client_request_id 承载。
    # P1-2：查重前先做操作身份核对，跨操作复用同键一律 409，不返回其他操作的结果。
    existing_version = (
        await db.execute(
            select(PersonalWritingVersion).where(
                PersonalWritingVersion.user_id == str(user_id),
                PersonalWritingVersion.client_request_id == request_id,
            )
        )
    ).scalars().first()
    if existing_version is not None:
        if existing_version.operation not in (None, OP_CREATE):
            raise PersonalWritingError(
                409,
                "idempotency_scope_conflict",
                "该 client_request_id 已用于其他写操作，不能作为创建写作请求重放",
            )
        if existing_version.request_digest != digest:
            raise PersonalWritingError(
                409, "idempotency_conflict", "同一 client_request_id 的请求内容不一致"
            )
        writing = await _load_writing(db, user_id=user_id, writing_id=existing_version.writing_id)
        await _guard_replay_visibility(db, writing)
        view = await _build_version_view(db, writing, existing_version)
        return WritingResult(
            200,
            {
                "writing": _writing_dict(writing),
                "version": view["version"],
                "outline": view["version"],
                "replay": True,
            },
            replay=True,
        )

    snapshot_id = payload.get("snapshot_id")
    if not isinstance(snapshot_id, str) or not snapshot_id.strip():
        raise PersonalWritingError(400, "snapshot_required", "创建写作必须绑定素材快照 snapshot_id")
    snapshot_id = snapshot_id.strip()

    # 复用快照服务：跨账号/不存在 404；失效快照统一标记并拒绝。
    snapshot_result = await mem.get_snapshot(
        db, user_id=str(user_id), snapshot_id=snapshot_id
    )
    snapshot_body = snapshot_result.body
    validity = snapshot_body.get("validity", {})
    if not validity.get("valid"):
        raise PersonalWritingError(
            409,
            "source_invalidated",
            "素材快照已失效（来源删除、撤回或内容变化），请重新选择素材并生成快照",
            {"validity": validity},
        )
    if int(snapshot_body["snapshot"].get("item_count") or 0) == 0:
        raise PersonalWritingError(400, "empty_snapshot", "空快照不能创建写作")

    title = _normalize_title(payload.get("title"))
    outline_paragraphs, outline_refs = _build_initial_outline(snapshot_body)

    now = _now()
    writing = PersonalWriting(
        id=str(uuid.uuid4()),
        user_id=str(user_id),
        space_key=SPACE_KEY,
        title=title,
        status="draft",
        current_version=0,
        source_snapshot_id=snapshot_id,
        created_at=now,
        updated_at=now,
    )
    try:
        db.add(writing)
        await db.flush()
        outline_version = await _insert_version(
            db,
            writing=writing,
            kind="outline",
            variant="none",
            title=title,
            paragraphs=outline_paragraphs,
            parent=None,
            source_snapshot_id=snapshot_id,
            client_request_id=request_id,
            request_digest=digest,
            outline_refs=outline_refs,
            operation=OP_CREATE,
            idem_target_version=0,
        )
        await db.commit()
    except IntegrityError:
        await db.rollback()
        replay = (
            await db.execute(
                select(PersonalWritingVersion).where(
                    PersonalWritingVersion.user_id == str(user_id),
                    PersonalWritingVersion.client_request_id == request_id,
                )
            )
        ).scalars().first()
        if replay is None:
            raise
        if replay.request_digest != digest or replay.operation not in (None, OP_CREATE):
            raise PersonalWritingError(
                409, "idempotency_conflict", "同一 client_request_id 的请求内容或操作不一致"
            )
        writing = await _load_writing(db, user_id=user_id, writing_id=replay.writing_id)
        await _guard_replay_visibility(db, writing)
        view = await _build_version_view(db, writing, replay)
        return WritingResult(
            200,
            {
                "writing": _writing_dict(writing),
                "version": view["version"],
                "outline": view["version"],
                "replay": True,
            },
            replay=True,
        )
    except Exception:
        await db.rollback()
        raise
    await db.refresh(writing)
    return WritingResult(
        201,
        {
            "writing": _writing_dict(writing),
            "version": _version_dict(outline_version),
            "outline": _version_dict(outline_version),
        },
    )


_LIST_SORTS = {"updated_desc", "created_desc", "title_asc"}


async def list_writings(
    db: Any,
    *,
    user_id: str,
    cursor: Optional[str] = None,
    limit: int = 20,
    status: Optional[str] = None,
    q: Optional[str] = None,
    sort: str = "updated_desc",
    has_final: Optional[bool] = None,
) -> Dict[str, Any]:
    """我的作品列表：分页（offset cursor）、状态/定稿过滤、标题搜索与排序。

    - status: draft/ready/archived（默认仅活跃状态）；
    - has_final=true/false：是否存在 final 版本（区分草稿与已定稿）；
    - q：标题模糊搜索（服务端转义 LIKE 通配符）；
    - sort：updated_desc（最近编辑，默认）/ created_desc / title_asc。
    """
    if limit < 1 or limit > 100:
        raise PersonalWritingError(400, "invalid_limit", "limit 需在 1–100 之间")
    if status is not None and status not in _ACTIVE_STATUSES:
        raise PersonalWritingError(400, "invalid_status", "status 过滤值非法")
    if sort not in _LIST_SORTS:
        raise PersonalWritingError(400, "invalid_sort", f"sort 仅支持 {', '.join(sorted(_LIST_SORTS))}")
    keyword = (q or "").strip()
    if len(keyword) > 100:
        raise PersonalWritingError(400, "invalid_query", "搜索词最长 100 字符")

    stmt = select(PersonalWriting).where(
        PersonalWriting.user_id == str(user_id),
        PersonalWriting.space_key == SPACE_KEY,
        PersonalWriting.status.in_(_ACTIVE_STATUSES),
    )
    if status:
        stmt = stmt.where(PersonalWriting.status == status)
    if keyword:
        escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        stmt = stmt.where(PersonalWriting.title.ilike(f"%{escaped}%", escape="\\"))
    if has_final is not None:
        final_exists = (
            select(PersonalWritingVersion.id)
            .where(
                PersonalWritingVersion.writing_id == PersonalWriting.id,
                PersonalWritingVersion.kind == "final",
            )
            .exists()
        )
        stmt = stmt.where(final_exists if has_final else ~final_exists)
    if sort == "created_desc":
        stmt = stmt.order_by(PersonalWriting.created_at.desc(), PersonalWriting.id.desc())
    elif sort == "title_asc":
        stmt = stmt.order_by(PersonalWriting.title.asc(), PersonalWriting.id.desc())
    else:
        stmt = stmt.order_by(PersonalWriting.updated_at.desc(), PersonalWriting.id.desc())

    start = 0
    if cursor:
        try:
            start = int(cursor)
            if start < 0:
                raise ValueError
        except (TypeError, ValueError):
            raise PersonalWritingError(400, "invalid_cursor", "cursor 非法") from None

    # R11：数据库级 OFFSET/LIMIT 分页（多取 1 行判断是否有下一页），
    # 不再把全部匹配作品载入内存后在 Python 切片。
    stmt = stmt.offset(start).limit(limit + 1)
    fetched = list((await db.execute(stmt)).scalars().all())
    has_next = len(fetched) > limit
    page = fetched[:limit]
    next_cursor = str(start + limit) if has_next else None

    # R11：提纲/定稿/确认汇总按本页 writing_id 批量查询，固定 2 条 SQL，
    # 消除逐作品 N+1（查询次数不随页大小线性增长）。
    writing_ids = [row.id for row in page]
    latest_versions: Dict[tuple, PersonalWritingVersion] = {}
    latest_confirmations: Dict[str, PersonalOutlineConfirmation] = {}
    if writing_ids:
        version_rows = list(
            (
                await db.execute(
                    select(PersonalWritingVersion)
                    .where(
                        PersonalWritingVersion.writing_id.in_(writing_ids),
                        PersonalWritingVersion.kind.in_(("outline", "final")),
                    )
                    .order_by(
                        PersonalWritingVersion.writing_id.asc(),
                        PersonalWritingVersion.kind.asc(),
                        PersonalWritingVersion.version.desc(),
                    )
                )
            )
            .scalars()
            .all()
        )
        for version in version_rows:
            key = (version.writing_id, version.kind)
            latest_versions.setdefault(key, version)

        confirmation_rows = list(
            (
                await db.execute(
                    select(PersonalOutlineConfirmation)
                    .where(PersonalOutlineConfirmation.writing_id.in_(writing_ids))
                    .order_by(
                        PersonalOutlineConfirmation.writing_id.asc(),
                        PersonalOutlineConfirmation.confirmed_at.desc(),
                        PersonalOutlineConfirmation.id.desc(),
                    )
                )
            )
            .scalars()
            .all()
        )
        for confirmation in confirmation_rows:
            latest_confirmations.setdefault(confirmation.writing_id, confirmation)

    items = []
    for row in page:
        outline = latest_versions.get((row.id, "outline"))
        latest_final = latest_versions.get((row.id, "final"))
        confirmation = latest_confirmations.get(row.id)
        items.append(
            {
                **_writing_dict(row),
                "latest_outline_version": int(outline.version) if outline else None,
                "latest_final_version": int(latest_final.version) if latest_final else None,
                "latest_final_version_id": latest_final.id if latest_final else None,
                "has_final": latest_final is not None,
                "has_confirmation": confirmation is not None,
            }
        )
    return {
        "items": items,
        "next_cursor": next_cursor,
        "page": {"limit": limit, "cursor": cursor, "next_cursor": next_cursor},
        "filters": {"status": status, "q": keyword or None, "sort": sort, "has_final": has_final},
    }


async def get_writing_detail(db: Any, *, user_id: str, writing_id: str) -> Dict[str, Any]:
    writing = await _load_writing(db, user_id=user_id, writing_id=writing_id)
    snapshot, validity = await _snapshot_state(db, writing)
    # 读取即对账：覆盖绕过删除事务直接改失效标记等路径；自动稿持久清理，手改稿进入待决定。
    writing = await reconcile_derived_cleanup(
        db, writing, snapshot=snapshot, validity=validity, commit=True
    )
    versions = list(
        (
            await db.execute(
                select(PersonalWritingVersion)
                .where(PersonalWritingVersion.writing_id == writing.id)
                .order_by(PersonalWritingVersion.version.asc())
            )
        )
        .scalars()
        .all()
    )
    current = next((v for v in versions if int(v.version) == int(writing.current_version)), None)
    outline = await _latest_outline(db, writing)
    confirmation = await _latest_confirmation(db, writing.id)
    matched, reasons = _confirmation_match(confirmation, outline, snapshot, validity)
    source_titles = await _collect_source_titles(db, writing, versions)
    writing_dict = await _govern_writing_dict(
        db,
        writing,
        validity=validity,
        source_titles=source_titles,
        versions=versions,
    )
    summaries = []
    for version in versions:
        summary = _version_summary(version)
        await _govern_version_summary(
            db,
            writing,
            version,
            summary,
            validity=validity,
            source_titles=source_titles,
        )
        summaries.append(summary)
    current_detail = None
    if current is not None:
        view = await _build_version_view(db, writing, current, validity=validity)
        current_detail = view["version"]
    return {
        "writing": writing_dict,
        "current_version": int(writing.current_version),
        "current_version_detail": current_detail,
        "versions_summary": summaries,
        "confirmation": _confirmation_dict(confirmation) if confirmation else None,
        "confirmation_status": {
            "current": matched,
            "reasons": reasons,
            "outline_version_id": outline.id if outline else None,
            "outline_version": int(outline.version) if outline else None,
        },
        "snapshot_validity": validity,
    }


async def get_version(
    db: Any, *, user_id: str, writing_id: str, version: int
) -> Dict[str, Any]:
    writing = await _load_writing(db, user_id=user_id, writing_id=writing_id)
    row = await _load_version(db, writing, version=version)
    snapshot, validity = await _snapshot_state(db, writing)
    writing = await reconcile_derived_cleanup(
        db, writing, snapshot=snapshot, validity=validity, commit=True
    )
    # 清理可能已更新该版本 JSON，重新加载避免过期属性。
    await db.refresh(row)
    return await _build_version_view(db, writing, row, validity=validity)


async def get_source_map(
    db: Any, *, user_id: str, writing_id: str, version: Optional[int] = None
) -> Dict[str, Any]:
    writing = await _load_writing(db, user_id=user_id, writing_id=writing_id)
    if version is None:
        row = await _latest_version(db, writing)
        if row is None:
            raise PersonalWritingError(404, "version_not_found", "暂无版本")
    else:
        row = await _load_version(db, writing, version=version)
    snapshot, validity = await _snapshot_state(db, writing)
    writing = await reconcile_derived_cleanup(
        db, writing, snapshot=snapshot, validity=validity, commit=True
    )
    await db.refresh(row)
    links = await _resolved_links_for_version(db, row)
    preserved = writing.preservation_decision == "keep_independent"
    known_auto_texts = await _known_auto_excerpts(db, writing)
    # source-map 同样封住失效来源引文（即使来源笔记仍存在）。
    _paragraphs, links, _changed = _apply_read_redaction(
        _paragraphs_of(row),
        links,
        validity,
        preserved=preserved,
        known_auto_texts=known_auto_texts,
    )
    by_ordinal: Dict[int, List[Dict[str, Any]]] = {}
    for link in links:
        ordinal = link["paragraph_index"]
        by_ordinal.setdefault(ordinal if ordinal is not None else -1, []).append(link)
    paragraphs = _paragraphs_of(row)
    items = []
    for index, paragraph in enumerate(paragraphs):
        items.append(
            {
                "paragraph_index": index,
                "paragraph_id": paragraph.get("paragraph_id"),
                "source_links": by_ordinal.get(index, []),
            }
        )
    return {"version": int(row.version), "items": items}


# ---------------------------------------------------------------------------
# 提纲保存与确认
# ---------------------------------------------------------------------------


async def save_outline(db: Any, *, user_id: str, writing_id: str, payload: Any) -> WritingResult:
    if not isinstance(payload, dict):
        raise PersonalWritingError(400, "invalid_request", "请求体必须是对象")
    allowed = {"client_request_id", "expected_version", "parent_version_id", "title", "paragraphs"}
    unknown = sorted(set(payload) - allowed)
    if unknown:
        raise PersonalWritingError(400, "invalid_request", f"不支持的字段：{', '.join(unknown)}")
    request_id = _require_request_id(payload)
    digest = _request_digest(payload)

    # P1-2：先核对作品归属（跨账号/不存在统一 404），再做幂等查重。
    writing = await _load_writing(db, user_id=user_id, writing_id=writing_id, lock=True)
    expected = payload.get("expected_version")
    if not isinstance(expected, int) or isinstance(expected, bool):
        # 裁决澄清：提纲保存与定稿保存一致，expected_version 必填，避免缺省静默覆盖并发编辑。
        raise PersonalWritingError(
            400, "expected_version_required", "保存提纲必须携带 expected_version 乐观锁版本号"
        )

    existing = (
        await db.execute(
            select(PersonalWritingVersion).where(
                PersonalWritingVersion.user_id == str(user_id),
                PersonalWritingVersion.client_request_id == request_id,
            )
        )
    ).scalars().first()
    if existing is not None:
        explicit_parent = bool(payload.get("parent_version_id"))
        if _scope_mismatch(
            existing,
            operation=OP_OUTLINE,
            writing_id=writing.id,
            target_version=int(expected),
            parent_version_id=payload.get("parent_version_id"),
            explicit_parent=explicit_parent,
        ):
            raise PersonalWritingError(
                409,
                "idempotency_scope_conflict",
                "同一 client_request_id 已用于其他操作、作品或目标版本，不能重放本请求",
            )
        if existing.request_digest != digest:
            raise PersonalWritingError(409, "idempotency_conflict", "同一 client_request_id 的请求内容不一致")
        replay_parent = await _resolve_request_parent(db, writing, payload)
        await _assert_writable(db, writing, parent=replay_parent)
        view = await _build_version_view(db, writing, existing)
        return WritingResult(200, {"version": view["version"], "replay": True}, replay=True)

    parent = await _resolve_request_parent(db, writing, payload)
    # R7：来源/清理/底稿门禁先于乐观锁冲突与任何标题、状态写入。
    await _assert_writable(db, writing, parent=parent)

    if int(expected) != int(writing.current_version or 0):
        raise PersonalWritingError(
            409,
            "version_conflict",
            "写作已被其他保存更新，请刷新后合并本地编辑",
            {"current_version": int(writing.current_version or 0)},
        )

    paragraphs = _normalize_paragraphs(payload.get("paragraphs"))
    title = _normalize_title(payload.get("title"))
    if title is None and parent is not None:
        title = (parent.content_json or {}).get("title")
    if title is not None:
        writing.title = title

    try:
        row = await _insert_version(
            db,
            writing=writing,
            kind="outline",
            variant="none",
            title=title,
            paragraphs=paragraphs,
            parent=parent,
            source_snapshot_id=writing.source_snapshot_id,
            client_request_id=request_id,
            request_digest=digest,
            inherit_links=True,
            operation=OP_OUTLINE,
            idem_target_version=int(expected),
        )
        await db.commit()
    except IntegrityError:
        await db.rollback()
        replay = (
            await db.execute(
                select(PersonalWritingVersion).where(
                    PersonalWritingVersion.user_id == str(user_id),
                    PersonalWritingVersion.client_request_id == request_id,
                )
            )
        ).scalars().first()
        if replay is None:
            raise
        if replay.request_digest != digest or replay.operation != OP_OUTLINE:
            raise PersonalWritingError(
                409, "idempotency_conflict", "同一 client_request_id 的请求内容或操作不一致"
            )
        writing = await _load_writing(db, user_id=user_id, writing_id=writing_id)
        await _guard_replay_visibility(db, writing)
        view = await _build_version_view(db, writing, replay)
        return WritingResult(200, {"version": view["version"], "replay": True}, replay=True)
    except Exception:
        await db.rollback()
        raise
    await db.refresh(row)
    return WritingResult(201, {"version": _version_dict(row)})


async def confirm_outline(
    db: Any, *, user_id: str, writing_id: str, version: int, payload: Any
) -> WritingResult:
    if not isinstance(payload, dict):
        payload = {}
    request_id = _require_request_id(payload)
    digest = _request_digest(payload)

    # P1-2：先核对作品归属与目标提纲版本，再做幂等查重，避免 A 的确认重放给 B。
    writing = await _load_writing(db, user_id=user_id, writing_id=writing_id, lock=True)
    outline = await _load_version(db, writing, version=version)
    if outline.kind != "outline":
        raise PersonalWritingError(400, "outline_version_required", "只能确认提纲版本")

    # R7：确认（含新建与幂等重放）在作品行锁内统一过门禁。
    await _assert_writable(db, writing)

    existing = (
        await db.execute(
            select(PersonalOutlineConfirmation).where(
                PersonalOutlineConfirmation.user_id == str(user_id),
                PersonalOutlineConfirmation.client_request_id == request_id,
            )
        )
    ).scalars().first()
    if existing is not None:
        if existing.writing_id != writing.id or existing.outline_version_id != outline.id:
            raise PersonalWritingError(
                409,
                "idempotency_scope_conflict",
                "同一 client_request_id 已用于其他作品或提纲版本，不能重放本确认",
            )
        if existing.request_digest != digest:
            raise PersonalWritingError(409, "idempotency_conflict", "同一 client_request_id 的请求内容不一致")
        # P0-1：来源失效后的确认重放同样封存，不返回旧确认记录。
        await _assert_writable(db, writing)
        return WritingResult(
            200, {"confirmation": _confirmation_dict(existing), "replay": True}, replay=True
        )

    current_outline = await _latest_outline(db, writing)
    if current_outline is None or outline.id != current_outline.id:
        raise PersonalWritingError(
            409,
            "outline_not_current",
            "该提纲版本已被更新，请确认最新提纲版本",
            {"current_outline_version": int(current_outline.version) if current_outline else None},
        )

    # 确认前统一重算快照有效性（同时承担失效标记落库，与详情/导出/生成一致）。
    if not writing.source_snapshot_id:
        raise PersonalWritingError(409, "source_invalidated", "写作未绑定素材快照，无法确认提纲")
    snapshot_result = await mem.get_snapshot(
        db, user_id=user_id, snapshot_id=writing.source_snapshot_id
    )
    validity = snapshot_result.body.get("validity", {})
    if not validity.get("valid"):
        raise PersonalWritingError(
            409,
            "source_invalidated",
            "素材快照已失效（来源删除、撤回或内容变化），请重新选择素材",
            {"validity": validity},
        )
    snapshot = await mem._load_snapshot_row(
        db, user_id=user_id, snapshot_id=writing.source_snapshot_id
    )

    confirmation = PersonalOutlineConfirmation(
        id=str(uuid.uuid4()),
        user_id=str(user_id),
        writing_id=writing.id,
        outline_version_id=outline.id,
        outline_version=int(outline.version),
        outline_sha256=outline.content_sha256,
        snapshot_id=snapshot.id,
        snapshot_sha256=snapshot.snapshot_sha256,
        client_request_id=request_id,
        request_digest=digest,
        confirmed_at=_now(),
    )
    try:
        db.add(confirmation)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        replay = (
            await db.execute(
                select(PersonalOutlineConfirmation).where(
                    PersonalOutlineConfirmation.user_id == str(user_id),
                    PersonalOutlineConfirmation.client_request_id == request_id,
                )
            )
        ).scalars().first()
        if replay is None:
            raise
        if (
            replay.request_digest != digest
            or replay.writing_id != writing.id
            or replay.outline_version_id != outline.id
        ):
            raise PersonalWritingError(
                409, "idempotency_conflict", "同一 client_request_id 的请求内容或目标不一致"
            )
        await _guard_replay_visibility(db, writing)
        return WritingResult(
            200, {"confirmation": _confirmation_dict(replay), "replay": True}, replay=True
        )
    except Exception:
        await db.rollback()
        raise
    await db.refresh(confirmation)
    return WritingResult(201, {"confirmation": _confirmation_dict(confirmation)})


# ---------------------------------------------------------------------------
# 人工保存新版本
# ---------------------------------------------------------------------------


async def save_version(db: Any, *, user_id: str, writing_id: str, payload: Any) -> WritingResult:
    if not isinstance(payload, dict):
        raise PersonalWritingError(400, "invalid_request", "请求体必须是对象")
    allowed = {
        "client_request_id",
        "expected_version",
        "parent_version_id",
        "title",
        "paragraphs",
    }
    unknown = sorted(set(payload) - allowed)
    if unknown:
        raise PersonalWritingError(400, "invalid_request", f"不支持的字段：{', '.join(unknown)}")
    request_id = _require_request_id(payload)
    digest = _request_digest(payload)

    # P1-2：先核对归属，再按复合幂等身份查重。
    writing = await _load_writing(db, user_id=user_id, writing_id=writing_id, lock=True)
    expected = payload.get("expected_version")
    if not isinstance(expected, int) or isinstance(expected, bool):
        raise PersonalWritingError(400, "expected_version_required", "保存必须携带 expected_version 乐观锁版本号")

    existing = (
        await db.execute(
            select(PersonalWritingVersion).where(
                PersonalWritingVersion.user_id == str(user_id),
                PersonalWritingVersion.client_request_id == request_id,
            )
        )
    ).scalars().first()
    if existing is not None:
        explicit_parent = bool(payload.get("parent_version_id"))
        if _scope_mismatch(
            existing,
            operation=OP_VERSION,
            writing_id=writing.id,
            target_version=int(expected),
            parent_version_id=payload.get("parent_version_id"),
            explicit_parent=explicit_parent,
        ):
            raise PersonalWritingError(
                409,
                "idempotency_scope_conflict",
                "同一 client_request_id 已用于其他操作、作品或目标版本，不能重放本保存",
            )
        if existing.request_digest != digest:
            raise PersonalWritingError(409, "idempotency_conflict", "同一 client_request_id 的请求内容不一致")
        replay_parent = await _resolve_request_parent(db, writing, payload)
        await _assert_writable(db, writing, parent=replay_parent)
        view = await _build_version_view(db, writing, existing)
        return WritingResult(200, {"version": view["version"], "replay": True}, replay=True)

    parent = await _resolve_request_parent(db, writing, payload)
    # R7：门禁先于乐观锁冲突与 writing.title/status 变更。
    await _assert_writable(db, writing, parent=parent)

    if int(expected) != int(writing.current_version or 0):
        raise PersonalWritingError(
            409,
            "version_conflict",
            "版本已被其他保存更新，当前编辑草稿已保留，请刷新后合并",
            {"current_version": int(writing.current_version or 0)},
        )

    paragraphs = _normalize_paragraphs(payload.get("paragraphs"))
    # R20：先复核逐段来源定位提示，再剥离仅用于服务端复核的客户端字段。
    _snapshot, hint_validity = await _snapshot_state(db, writing, persist=False)
    lineage_hints, lineage_hint_meta = await _resolve_adoption_lineage_hints(
        db,
        writing=writing,
        paragraphs=paragraphs,
        parent=parent,
        validity=hint_validity,
    )
    for paragraph in paragraphs:
        if isinstance(paragraph, dict):
            paragraph.pop("source_version_id", None)
            paragraph.pop("source_link_id", None)
    title = _normalize_title(payload.get("title"))
    if title is None and parent is not None:
        title = (parent.content_json or {}).get("title")
    if title is not None:
        writing.title = title
    writing.status = "ready"

    try:
        row = await _insert_version(
            db,
            writing=writing,
            kind="final",
            variant="manual",
            title=title,
            paragraphs=paragraphs,
            parent=parent,
            source_snapshot_id=writing.source_snapshot_id,
            client_request_id=request_id,
            request_digest=digest,
            inherit_links=True,
            inherit_plan_overrides=lineage_hints,
            inherit_plan_meta=lineage_hint_meta,
            operation=OP_VERSION,
            idem_target_version=int(expected),
        )
        await db.commit()
    except IntegrityError:
        await db.rollback()
        replay = (
            await db.execute(
                select(PersonalWritingVersion).where(
                    PersonalWritingVersion.user_id == str(user_id),
                    PersonalWritingVersion.client_request_id == request_id,
                )
            )
        ).scalars().first()
        if replay is None:
            raise
        if replay.request_digest != digest or replay.operation != OP_VERSION:
            raise PersonalWritingError(
                409, "idempotency_conflict", "同一 client_request_id 的请求内容或操作不一致"
            )
        writing = await _load_writing(db, user_id=user_id, writing_id=writing_id)
        await _guard_replay_visibility(db, writing)
        view = await _build_version_view(db, writing, replay)
        return WritingResult(200, {"version": view["version"], "replay": True}, replay=True)
    except Exception:
        await db.rollback()
        raise
    await db.refresh(row)
    return WritingResult(201, {"version": _version_dict(row)})


# ---------------------------------------------------------------------------
# 生成入口（本轮模型未开放：校验通过后落 failed 批次并返回 503，不产生有效稿）
# ---------------------------------------------------------------------------


async def _replay_batch(db: Any, batch: PersonalWritingGenerationBatch) -> None:
    raise PersonalWritingError(
        503,
        batch.error_code or "model_unavailable",
        "模型生成当前未开放，未产生草稿版本；提纲与人工编辑仍可保存和导出",
        {"batch": _batch_dict(batch), "replay": True},
    )


async def generate(db: Any, *, user_id: str, writing_id: str, payload: Any) -> WritingResult:
    if not isinstance(payload, dict):
        raise PersonalWritingError(400, "invalid_request", "请求体必须是对象")
    allowed = {
        "client_request_id",
        "snapshot_id",
        "outline_version_id",
        "outline_sha256",
        "variants",
        "model_route",
        "idempotency_scope",
        "estimated_max_tokens",
    }
    unknown = sorted(set(payload) - allowed)
    if unknown:
        raise PersonalWritingError(400, "invalid_request", f"不支持的字段：{', '.join(unknown)}")
    request_id = _require_request_id(payload)
    digest = _request_digest(payload)
    gen_settings = gen_config.get_settings()

    # P1-2：先核对账号与作品归属，再查重；跨作品/跨提纲复用键返回 409。
    # R7：生成同样在写入事务内持有作品行锁并过统一门禁。
    await _assert_account_active(db, user_id)
    writing = await _load_writing(db, user_id=user_id, writing_id=writing_id, lock=True)

    snapshot_id = payload.get("snapshot_id")
    outline_version_id = payload.get("outline_version_id")
    outline_sha256 = _require_hex64(payload.get("outline_sha256"), "outline_sha256")
    if not isinstance(snapshot_id, str) or not snapshot_id.strip():
        raise PersonalWritingError(400, "snapshot_required", "生成必须绑定 snapshot_id")
    if not isinstance(outline_version_id, str) or not outline_version_id.strip():
        raise PersonalWritingError(400, "outline_version_required", "生成必须绑定 outline_version_id")
    snapshot_id = snapshot_id.strip()
    outline_version_id = outline_version_id.strip()

    await _assert_writable(db, writing)

    # B2b-01 规则：keep_independent 仅表示解除来源引用、保留并允许手工编辑独立稿，
    # 不构成“基于素材快照重新生成”的授权。无绑定快照（或绑定已解除）时直接
    # source_invalidated 预检拒绝，不建批次、不调模型、不回显旧正文。
    if (
        writing.preservation_decision == "keep_independent"
        and not writing.source_snapshot_id
    ):
        raise PersonalWritingError(
            409,
            "source_invalidated",
            "独立保留稿未绑定有效素材快照，不能发起生成；请基于有效快照新建作品",
            {
                "reason": "keep_independent_without_snapshot",
                "available_actions": ["create_writing_from_valid_snapshot"],
            },
        )

    existing_batch = (
        await db.execute(
            select(PersonalWritingGenerationBatch).where(
                PersonalWritingGenerationBatch.user_id == str(user_id),
                PersonalWritingGenerationBatch.client_request_id == request_id,
            )
        )
    ).scalars().first()
    if existing_batch is not None:
        if (
            existing_batch.writing_id != writing.id
            or existing_batch.outline_version_id != outline_version_id
        ):
            raise PersonalWritingError(
                409,
                "idempotency_scope_conflict",
                "同一 client_request_id 已用于其他作品或提纲版本的生成请求",
            )
        if existing_batch.request_digest != digest:
            raise PersonalWritingError(409, "idempotency_conflict", "同一 client_request_id 的请求内容不一致")
        # P0-1：来源失效后生成重放被封存，不返回原批次结果。
        await _guard_replay_visibility(db, writing)
        route_alias = (
            existing_batch.model_route_id
            or payload.get("model_route")
            or gen_settings.default_route
            or "default"
        )
        if gen_settings.enabled and gen_settings.route_allowed(route_alias):
            return await _batch_replay_result(db, existing_batch)
        # 默认关闭/无可用路由：逐字保持现状 503 + failed 批次重放。
        await _replay_batch(db, existing_batch)

    variants = payload.get("variants") or ["original_voice", "literary_prose"]
    if not isinstance(variants, list) or not variants or any(v not in _VARIANTS for v in variants):
        raise PersonalWritingError(
            400, "invalid_variants", "variants 仅支持 original_voice / literary_prose"
        )
    model_route = payload.get("model_route")
    route_alias = (model_route or gen_settings.default_route or "default").strip()
    if (
        model_route is not None
        and model_route not in _ALLOWED_MODEL_ROUTES
        and not gen_settings.route_allowed(model_route)
    ):
        # 外部/未知路由显式拒绝，不静默降级到外部模型；配置白名单内的受信别名除外。
        raise PersonalWritingError(
            400,
            "external_provider_not_allowed",
            "当前仅允许受控本地路由；外部模型路由未开放",
            {"allowed_routes": sorted(gen_settings.effective_routes)},
        )
    if gen_settings.enabled and not gen_settings.route_allowed(route_alias):
        # 开关已开但白名单显式不含该路由（含显式空集合 set()）：预检 400，
        # 不落批次、不调用模型，且不得回退默认路由。
        raise PersonalWritingError(
            400,
            "external_provider_not_allowed",
            "当前模型路由不在服务端白名单内；显式空白名单下任何路由均不可用",
            {"allowed_routes": sorted(gen_settings.effective_routes)},
        )
    generation_enabled = gen_settings.enabled and gen_settings.route_allowed(route_alias)

    # 1) 快照有效性统一重算（失效同时落标记）。
    snapshot_result = await mem.get_snapshot(db, user_id=user_id, snapshot_id=snapshot_id)
    snapshot_body = snapshot_result.body or {}
    validity = snapshot_body.get("validity")
    if not isinstance(validity, dict):
        # 授权/部署状态缺失不得默认 valid=true（review-f139676 第 4 节反例）。
        raise PersonalWritingError(
            409,
            "source_invalidated",
            "快照授权状态缺失，生成已停止；请重新选择素材并确认提纲",
            {"reason": "snapshot_validity_unavailable"},
        )
    if not validity.get("valid"):
        raise PersonalWritingError(
            409,
            "source_invalidated",
            "素材快照已失效，生成被拒绝；请重新选择素材并确认提纲",
            {"validity": validity},
        )
    if writing.source_snapshot_id != snapshot_id:
        raise PersonalWritingError(
            409, "snapshot_mismatch", "请求快照与写作绑定快照不一致"
        )
    snapshot = await mem._load_snapshot_row(db, user_id=user_id, snapshot_id=snapshot_id)

    # 2) 提纲版本一致性。
    outline = await _load_version(db, writing, version_id=outline_version_id)
    if outline.kind != "outline":
        raise PersonalWritingError(409, "outline_not_current", "只能基于提纲版本生成")
    if outline.content_sha256 != outline_sha256:
        raise PersonalWritingError(
            409, "outline_stale", "提纲内容已变化，请重新确认最新提纲",
            {"current_outline_version": int(outline.version)},
        )
    current_outline = await _latest_outline(db, writing)
    if current_outline is None or outline.id != current_outline.id:
        raise PersonalWritingError(409, "outline_stale", "提纲版本不是最新版本，请重新确认")

    # 3) 确认记录匹配（最新确认 + 提纲/快照摘要 + 有效性）。
    confirmation = await _latest_confirmation(db, writing.id)
    matched, reasons = _confirmation_match(confirmation, outline, snapshot, validity)
    if not matched:
        code = "outline_not_confirmed" if "outline_not_confirmed" in reasons else "outline_stale"
        if "source_invalidated" in reasons:
            code = "source_invalidated"
        raise PersonalWritingError(
            409,
            code,
            "提纲确认已失效或尚未确认，不能生成；请重新确认提纲",
            {"reasons": reasons},
        )

    if not generation_enabled:
        # 4a) 默认关闭 / 显式空白名单 / 路由未授权：逐字保持现状——
        # 持久化 failed/model_unavailable 批次用于幂等重放，返回 503，不调模型、不产版本。
        now = _now()
        batch = PersonalWritingGenerationBatch(
            id=str(uuid.uuid4()),
            user_id=str(user_id),
            writing_id=writing.id,
            client_request_id=request_id,
            request_digest=digest,
            snapshot_id=snapshot.id,
            snapshot_sha256=snapshot.snapshot_sha256,
            outline_version_id=outline.id,
            outline_sha256=outline.content_sha256,
            variants=list(variants),
            model_route_id=model_route or "default",
            status="failed",
            error_code="model_unavailable",
            started_at=now,
            completed_at=now,
            created_at=now,
        )
        try:
            db.add(batch)
            await db.commit()
        except IntegrityError:
            await db.rollback()
            replay = (
                await db.execute(
                    select(PersonalWritingGenerationBatch).where(
                        PersonalWritingGenerationBatch.user_id == str(user_id),
                        PersonalWritingGenerationBatch.client_request_id == request_id,
                    )
                )
            ).scalars().first()
            if replay is None:
                raise
            if (
                replay.request_digest != digest
                or replay.writing_id != writing.id
                or replay.outline_version_id != outline_version_id
            ):
                raise PersonalWritingError(
                    409, "idempotency_conflict", "同一 client_request_id 的请求内容或目标不一致"
                )
            writing = await _load_writing(db, user_id=user_id, writing_id=writing_id)
            await _guard_replay_visibility(db, writing)
            await _replay_batch(db, replay)
        await db.refresh(batch)
        await _replay_batch(db, batch)
        # 不可达：_replay_batch 必定抛出。
        raise RuntimeError("unreachable")  # pragma: no cover

    # 4b) 显式启用且路由在服务端白名单：执行批次状态机（模型调用在事务外，提交前权威复核）。
    return await _execute_generation(
        db,
        user_id=user_id,
        writing=writing,
        request_id=request_id,
        digest=digest,
        snapshot_id=snapshot_id,
        outline_version_id=outline_version_id,
        outline_sha256=outline_sha256,
        snapshot=snapshot,
        snapshot_body=snapshot_body,
        validity=validity,
        outline=outline,
        confirmation=confirmation,
        variants=variants,
        route=route_alias,
        settings=gen_settings,
    )


async def _batch_versions(db: Any, batch_id: str) -> List[PersonalWritingVersion]:
    return list(
        (
            await db.execute(
                select(PersonalWritingVersion)
                .where(PersonalWritingVersion.generation_batch_id == str(batch_id))
                .order_by(PersonalWritingVersion.version.asc())
            )
        )
        .scalars()
        .all()
    )


async def _batch_result_body(
    db: Any,
    batch: PersonalWritingGenerationBatch,
    versions: List[PersonalWritingVersion],
    *,
    replay: bool = False,
) -> Dict[str, Any]:
    total = available = unavailable = 0
    for version in versions:
        links = await _resolved_links_for_version(db, version)
        total += len(links)
        available += sum(1 for link in links if link.get("available"))
        unavailable += sum(1 for link in links if not link.get("available"))
    progress = batch.progress if isinstance(batch.progress, dict) else {}
    # R18：批次轮询/重放/列表响应同样治理版本摘要标题与批次进度中的来源标题。
    writing = (
        await db.execute(
            select(PersonalWriting).where(PersonalWriting.id == batch.writing_id)
        )
    ).scalar_one_or_none()
    source_titles: set = set()
    validity: Dict[str, Any] = {"valid": True}
    if writing is not None:
        _snapshot, validity = await _snapshot_state(db, writing, persist=False)
        source_titles = await _collect_source_titles(db, writing, versions)
    trusted_title = governance.NEUTRAL_DRAFT_TITLE
    if writing is not None:
        trusted_title = await _resolve_writing_display_title(
            db,
            writing,
            validity=validity,
            source_titles=source_titles,
            versions=versions,
        )
    summaries = []
    for version in versions:
        summary = _version_summary(version)
        safe_title, _changed = governance.govern_version_title(
            summary.get("title"),
            trusted_title=trusted_title,
            generated=governance.is_generated_version(version),
            source_titles=source_titles,
            source_invalid=not bool(validity.get("valid")),
        )
        summary["title"] = safe_title
        summaries.append(summary)
    batch_dict = governance.scrub_source_strings(_batch_dict(batch), source_titles)
    return {
        "batch": batch_dict,
        "versions_summary": summaries,
        "validation_errors": list(progress.get("validation_errors") or []),
        "source_availability": {
            "total": total,
            "available": available,
            "unavailable": unavailable,
        },
        "replay": replay,
    }


async def _batch_replay_result(
    db: Any, batch: PersonalWritingGenerationBatch
) -> WritingResult:
    versions = await _batch_versions(db, batch.id)
    body = await _batch_result_body(db, batch, versions, replay=True)
    return WritingResult(200, body, replay=True)


async def get_batch(
    db: Any, *, user_id: str, writing_id: str, batch_id: str
) -> Dict[str, Any]:
    writing = await _load_writing(db, user_id=user_id, writing_id=writing_id)
    # 重启/崩溃恢复：读取时惰性回收过期僵死批次（仅本作品范围）。
    await reclaim_stale_batches(db, writing_id=writing.id)
    batch = (
        await db.execute(
            select(PersonalWritingGenerationBatch).where(
                PersonalWritingGenerationBatch.id == str(batch_id),
                PersonalWritingGenerationBatch.writing_id == writing.id,
                PersonalWritingGenerationBatch.user_id == str(user_id),
            )
        )
    ).scalars().first()
    if batch is None:
        raise PersonalWritingError(404, "batch_not_found", "生成批次不存在")
    versions = await _batch_versions(db, batch.id)
    return await _batch_result_body(db, batch, versions)


async def list_batches(
    db: Any, *, user_id: str, writing_id: str, limit: int = 20
) -> Dict[str, Any]:
    writing = await _load_writing(db, user_id=user_id, writing_id=writing_id)
    await reclaim_stale_batches(db, writing_id=writing.id)
    limit = max(1, min(100, int(limit or 20)))
    rows = list(
        (
            await db.execute(
                select(PersonalWritingGenerationBatch)
                .where(
                    PersonalWritingGenerationBatch.writing_id == writing.id,
                    PersonalWritingGenerationBatch.user_id == str(user_id),
                )
                .order_by(PersonalWritingGenerationBatch.created_at.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    items = []
    for row in rows:
        versions = await _batch_versions(db, row.id)
        items.append(await _batch_result_body(db, row, versions))
    return {
        "items": items,
        "limit": limit,
        "count": len(items),
        "next_cursor": None,
    }


async def cancel_batch(
    db: Any,
    *,
    user_id: str,
    writing_id: str,
    batch_id: str,
    payload: Any,
) -> WritingResult:
    if not isinstance(payload, dict):
        raise PersonalWritingError(400, "invalid_request", "请求体必须是对象")
    cancel_request_id = payload.get("client_request_id")
    if not isinstance(cancel_request_id, str) or not cancel_request_id.strip():
        raise PersonalWritingError(400, "invalid_request", "取消请求必须携带 client_request_id")
    cancel_request_id = cancel_request_id.strip()
    reason = payload.get("reason")
    if reason is not None and not isinstance(reason, str):
        raise PersonalWritingError(400, "invalid_request", "reason 必须是字符串")
    reason = (reason or "user_requested").strip()[:64]

    # 与生成/删除路径一致：先锁作品行，按 writing id 串行化取消与提交。
    writing = await _load_writing(db, user_id=user_id, writing_id=writing_id, lock=True)
    batch = (
        await db.execute(
            select(PersonalWritingGenerationBatch)
            .where(
                PersonalWritingGenerationBatch.id == str(batch_id),
                PersonalWritingGenerationBatch.writing_id == writing.id,
                PersonalWritingGenerationBatch.user_id == str(user_id),
            )
            .with_for_update()
        )
    ).scalars().first()
    if batch is None:
        raise PersonalWritingError(404, "batch_not_found", "生成批次不存在")

    # 取消键按用户唯一：同一取消键不得复用到其他批次（跨作品/跨批次 409）。
    prior_cancel = (
        await db.execute(
            select(PersonalWritingGenerationBatch).where(
                PersonalWritingGenerationBatch.user_id == str(user_id),
                PersonalWritingGenerationBatch.cancel_request_id == cancel_request_id,
                PersonalWritingGenerationBatch.id != batch.id,
            )
        )
    ).scalars().first()
    if prior_cancel is not None:
        raise PersonalWritingError(
            409,
            "idempotency_scope_conflict",
            "该取消请求键已用于其他生成批次",
            {"batch_id": prior_cancel.id},
        )

    if batch.status == "pending":
        # pending 尚无执行 worker：取消直接收敛为 cancelled，不产生版本。
        if batch.cancel_request_id and batch.cancel_request_id != cancel_request_id:
            raise PersonalWritingError(
                409,
                "batch_not_cancelable",
                "该批次已收到取消请求；请使用原取消键重放",
                {"batch_id": batch.id, "status": batch.status},
            )
        now = _now()
        batch.cancel_request_id = cancel_request_id
        batch.cancel_requested_at = now
        batch.cancelled_at = now
        batch.cancel_reason_code = reason
        batch.status = "cancelled"
        batch.error_code = "cancelled_by_user"
        batch.completed_at = now
        batch.updated_at = now
        batch.progress = {"stage": "cancelled"}
        await db.commit()
        versions = await _batch_versions(db, batch.id)
        body = await _batch_result_body(db, batch, versions, replay=True)
        return WritingResult(200, body, replay=True)

    if batch.status == "running":
        if batch.cancel_request_id and batch.cancel_request_id != cancel_request_id:
            raise PersonalWritingError(
                409,
                "batch_not_cancelable",
                "该批次已收到取消请求；请使用原取消键重放，或等待批次进入终态",
                {"batch_id": batch.id, "status": batch.status},
            )
        if not batch.cancel_request_id:
            now = _now()
            batch.cancel_request_id = cancel_request_id
            batch.cancel_requested_at = now
            batch.cancel_reason_code = reason
            batch.updated_at = now
            await db.commit()
        versions = await _batch_versions(db, batch.id)
        body = await _batch_result_body(db, batch, versions, replay=True)
        return WritingResult(200, body, replay=True)

    # 终态：同取消键重放幂等返回；兼容取消键与提交键相同的历史调用；异键 409。
    if (
        batch.cancel_request_id == cancel_request_id
        or batch.client_request_id == cancel_request_id
    ):
        versions = await _batch_versions(db, batch.id)
        body = await _batch_result_body(db, batch, versions, replay=True)
        return WritingResult(200, body, replay=True)
    raise PersonalWritingError(
        409,
        "batch_not_cancelable",
        "批次已进入终态，不能取消",
        {"batch_id": batch.id, "status": batch.status},
    )


def _as_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


async def reclaim_stale_batches(
    db: Any,
    *,
    writing_id: Optional[str] = None,
    settings: Optional[gen_config.GenerationSettings] = None,
) -> int:
    """把崩溃/重启后残留的 pending/running 批次惰性收敛为终态。

    回收与取消/晚到提交共用批次行锁：拿到锁后重新检查状态和租约，避免
    覆盖并发取消或旧 worker 已提交的终态。已写入取消意图的 running 批次
    收敛为 cancelled，其余过期活跃批次收敛为 failed/stale_batch_reclaimed。
    """
    settings = settings or gen_config.get_settings()
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=settings.stale_running_sec)
    id_stmt = select(PersonalWritingGenerationBatch.id).where(
        PersonalWritingGenerationBatch.status.in_(_BATCH_ACTIVE_STATUSES)
    )
    if writing_id is not None:
        id_stmt = id_stmt.where(
            PersonalWritingGenerationBatch.writing_id == str(writing_id)
        )
    id_stmt = id_stmt.order_by(PersonalWritingGenerationBatch.id.asc())
    candidate_ids = list((await db.execute(id_stmt)).scalars().all())
    changed = 0
    now = _now()
    for batch_id in candidate_ids:
        row = await _load_batch_fresh(db, str(batch_id), lock=True)
        if row is None or row.status not in _BATCH_ACTIVE_STATUSES:
            continue
        anchor = _as_utc(row.started_at) or _as_utc(row.created_at)
        if anchor is None or anchor >= cutoff:
            continue

        # 恢复兜底：清理该批次可能残留的草稿版本与来源链接（异常/驱动差异
        # 导致活动批次下残留草稿时同样保证回收后零稿）。
        draft_ids = list(
            (
                await db.execute(
                    select(PersonalWritingVersion.id).where(
                        PersonalWritingVersion.generation_batch_id == str(row.id),
                        PersonalWritingVersion.kind == "draft",
                    )
                )
            )
            .scalars()
            .all()
        )
        if draft_ids:
            await db.execute(
                delete(PersonalSourceLink).where(
                    PersonalSourceLink.target_type == "writing_version",
                    PersonalSourceLink.target_id.in_(draft_ids),
                )
            )
            await db.execute(
                delete(PersonalWritingVersion).where(
                    PersonalWritingVersion.id.in_(draft_ids)
                )
            )

        if row.cancel_request_id or row.cancel_requested_at is not None:
            row.status = "cancelled"
            row.error_code = "cancelled_by_user"
            row.error_message = "批次在回收前已收到取消请求，按取消终态收敛"
            row.progress = {"stage": "cancelled"}
            row.cancelled_at = row.cancelled_at or now
        else:
            row.status = "failed"
            row.error_code = "stale_batch_reclaimed"
            row.error_message = "批次因服务中断超过租约时间被回收，可使用新请求重试"
            row.progress = {"stage": "reclaimed"}
        row.completed_at = now
        row.updated_at = now
        changed += 1
    if changed:
        await db.commit()
    return changed


async def _assert_account_active(db: Any, user_id: str) -> None:
    from src.models.user import User

    try:
        uid = uuid.UUID(str(user_id))
    except (ValueError, TypeError):
        raise PersonalWritingError(404, "account_not_found", "账号不存在或已注销")
    user_id_row = await db.scalar(select(User.id).where(User.id == uid))
    if user_id_row is None:
        raise PersonalWritingError(404, "account_not_found", "账号不存在或已注销")


async def _load_batch_fresh(
    db: Any, batch_id: str, *, lock: bool = False
) -> Optional[PersonalWritingGenerationBatch]:
    stmt = (
        select(PersonalWritingGenerationBatch)
        .where(PersonalWritingGenerationBatch.id == str(batch_id))
        .execution_options(populate_existing=True)
    )
    if lock:
        stmt = stmt.with_for_update()
    return (await db.execute(stmt)).scalars().first()


async def _raise_batch_terminal_conflict(db: Any, batch_id: str) -> None:
    """回滚旧执行权在当前事务中写入的草稿，并返回数据库中的既有终态。"""
    await db.rollback()
    current = await _load_batch_fresh(db, batch_id)
    if current is None:  # pragma: no cover - 批次在同一请求内必然存在
        raise PersonalWritingError(500, "internal_error", "生成批次状态丢失")
    versions = await _batch_versions(db, current.id)
    body = await _batch_result_body(db, current, versions)
    raise PersonalWritingError(
        409,
        "batch_terminal_conflict",
        "生成批次已被回收、取消或由新的执行权接管，晚到结果未覆盖既有终态",
        body,
    )


async def _lock_batch_for_execution(
    db: Any, batch_id: str, expected_attempt_count: int
) -> PersonalWritingGenerationBatch:
    """在写入草稿前锁定批次行并确认当前 worker 仍持有执行权。"""
    batch = await _load_batch_fresh(db, batch_id, lock=True)
    if batch is None:  # pragma: no cover - 批次在同一请求内必然存在
        raise PersonalWritingError(500, "internal_error", "生成批次状态丢失")
    if batch.status != "running" or int(batch.attempt_count or 0) != int(
        expected_attempt_count
    ):
        await _raise_batch_terminal_conflict(db, batch_id)
    return batch


async def _persist_batch_terminal(
    db: Any,
    batch_id: str,
    *,
    status: str,
    expected_attempt_count: Optional[int] = None,
    error_code: Optional[str] = None,
    error_message: Optional[str] = None,
    progress: Optional[Dict[str, Any]] = None,
    token_usage: Optional[Dict[str, int]] = None,
    cancelled: bool = False,
) -> PersonalWritingGenerationBatch:
    batch = await _load_batch_fresh(db, batch_id, lock=True)
    if batch is None:  # pragma: no cover - 批次在同一请求内必然存在
        raise PersonalWritingError(500, "internal_error", "生成批次状态丢失")
    if expected_attempt_count is not None and (
        batch.status != "running"
        or int(batch.attempt_count or 0) != int(expected_attempt_count)
    ):
        await _raise_batch_terminal_conflict(db, batch_id)
    now = _now()
    batch.status = status
    batch.completed_at = now
    batch.updated_at = now
    if error_code is not None:
        batch.error_code = error_code
    if error_message is not None:
        batch.error_message = str(error_message)[:500]
    if progress is not None:
        batch.progress = progress
    if token_usage:
        # 落库前再次复用共享范围校验，避免任何调用方绕过守卫把越界整数写入
        # PG Integer/BigInteger 列（SQLite 不强制列范围，不能依赖数据库报错）。
        normalized_usage = gen_provider.validate_token_usage(token_usage)
        batch.prompt_tokens = normalized_usage.get("prompt_tokens")
        batch.completion_tokens = normalized_usage.get("completion_tokens")
        batch.total_tokens = normalized_usage.get("total_tokens")
        batch.estimated_cost_micros = normalized_usage.get("estimated_cost_micros")
    if cancelled:
        batch.cancelled_at = now
    await db.commit()
    await db.refresh(batch)
    return batch


async def _converge_batch_after_terminal_failure(
    db: Any,
    *,
    batch_id: str,
    expected_attempt_count: Optional[int] = None,
) -> Optional[PersonalWritingGenerationBatch]:
    """终态写入/提交失败后的事务收敛（故障注入回归 P4-3）。

    1. 先回滚外层事务：草稿 savepoint 内的版本行与失败的批次 UPDATE 全部撤销，
       杜绝“草稿已提交但批次仍 running”的中间状态；
    2. 用回滚后的独立短事务重新加锁复核批次与执行权：若批次已有
       cancelled/reclaimed/invalidated/succeeded 终态，或 attempt 已被新执行权
       接管，则绝不覆盖；否则把仍活动的批次收敛为固定码 failed 并单独提交；
    3. 复核发现既有终态/执行权已转移时，先释放行锁再重新异步读回（或由调用方
       使用重新读回的实例），禁止在 rollback 之后同步读取已过期 ORM 属性触发
       MissingGreenlet；提交成功则保留已落库的两稿并返回重新读回的实例。

    日志只记录固定错误码、阶段与批次关联 ID，不输出异常文本/正文。
    若收敛短事务本身因数据库持续不可用而失败，返回 None，由调用方返回受控
    502；残留的 pending/running 批次在数据库恢复后由 :func:`reclaim_stale_batches`
    （get_batch/list_batches/generate 读取时触发）在租约超时后惰性收敛为
    failed/stale_batch_reclaimed（或 cancelled），恢复机制不依赖原请求进程。
    """

    try:
        await db.rollback()
    except Exception:  # noqa: BLE001 - 回滚失败仍尝试后续短事务
        logger.warning(
            "writing.terminal_compensation_failed batch_id=%s stage=rollback code=model_persist_failed",
            batch_id,
        )

    try:
        batch = await _load_batch_fresh(db, batch_id, lock=True)
        if batch is None:
            await db.rollback()
            return None
        if batch.status not in _BATCH_ACTIVE_STATUSES:
            # 既有终态（取消/回收/失效/成功）优先，禁止晚到失败覆盖。
            await db.rollback()
            return await _load_batch_fresh(db, batch_id)
        if expected_attempt_count is not None and int(batch.attempt_count or 0) != int(
            expected_attempt_count
        ):
            # 执行权已转移给新 worker：不覆盖新执行权的批次。
            await db.rollback()
            return await _load_batch_fresh(db, batch_id)

        # 补偿清理：独立短事务中显式删除本批次草稿及其来源链接，保证“零稿”。
        # PG 上外层 rollback 通常已撤销 savepoint 内写入，这里影响 0 行；个别
        # 驱动/会话状态下外层回滚不彻底时，也不会留下已提交草稿与活动批次。
        draft_ids = list(
            (
                await db.execute(
                    select(PersonalWritingVersion.id).where(
                        PersonalWritingVersion.generation_batch_id == batch_id,
                        PersonalWritingVersion.kind == "draft",
                    )
                )
            )
            .scalars()
            .all()
        )
        if draft_ids:
            await db.execute(
                delete(PersonalSourceLink).where(
                    PersonalSourceLink.target_type == "writing_version",
                    PersonalSourceLink.target_id.in_(draft_ids),
                )
            )
            await db.execute(
                delete(PersonalWritingVersion).where(
                    PersonalWritingVersion.id.in_(draft_ids)
                )
            )

        now = _now()
        batch.status = "failed"
        batch.completed_at = now
        batch.updated_at = now
        batch.error_code = "model_persist_failed"
        batch.error_message = "生成结果终态写入失败，已回滚全部草稿版本"
        batch.progress = {"stage": "persist_failed"}
        await db.commit()
        await db.refresh(batch)
        return batch
    except Exception:  # noqa: BLE001 - 收敛失败不能掩盖原始终态异常
        logger.warning(
            "writing.terminal_compensation_failed batch_id=%s stage=converge code=model_persist_failed",
            batch_id,
        )
        try:
            await db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return None


async def _persist_batch_terminal_safe(
    db: Any,
    batch_id: str,
    *,
    status: str,
    expected_attempt_count: Optional[int] = None,
    error_code: Optional[str] = None,
    error_message: Optional[str] = None,
    progress: Optional[Dict[str, Any]] = None,
    token_usage: Optional[Dict[str, int]] = None,
    cancelled: bool = False,
) -> PersonalWritingGenerationBatch:
    """统一终态写入：所有终态（成功/拒答/校验失败/取消/失效）共用补偿。

    - 正常提交或 commit 实际成功但客户端确认丢失：收敛复核得到与预期一致的
      终态（同 status 且同固定 error_code）时返回重新读回的有效实例；成功路径
      因此保留已落库两稿并返回 201，同键重放只返回既有批次；
    - 提交确实失败：收敛短事务将活动批次落为 failed/model_persist_failed（零稿），
      抛出受控 502 ``model_persist_failed``，不把原始异常文本放入响应或日志；
    - 终态已被取消/回收/失效或执行权已转移：收敛不覆盖既有终态，交由调用方按
      既有围栏返回受控结果。
    """

    try:
        return await _persist_batch_terminal(
            db,
            batch_id,
            status=status,
            expected_attempt_count=expected_attempt_count,
            error_code=error_code,
            error_message=error_message,
            progress=progress,
            token_usage=token_usage,
            cancelled=cancelled,
        )
    except (PersonalWritingError, gen_provider.ProviderError):
        raise
    except Exception:  # noqa: BLE001 - 提交异常/确认丢失统一走补偿
        logger.warning(
            "writing.generation_terminal_commit_failed batch_id=%s stage=terminal_commit "
            "code=model_persist_failed status=%s",
            batch_id,
            status,
        )
        converged = await _converge_batch_after_terminal_failure(
            db,
            batch_id=batch_id,
            expected_attempt_count=expected_attempt_count,
        )
        intended_matches = (
            converged is not None
            and converged.status == status
            and (error_code is None or converged.error_code == error_code)
        )
        if intended_matches:
            return converged
        body: Optional[Dict[str, Any]] = None
        if converged is not None:
            try:
                versions = await _batch_versions(db, batch_id)
                body = await _batch_result_body(db, converged, versions)
            except Exception:  # noqa: BLE001 - 结果构造失败仍返回固定错误码
                body = None
        raise PersonalWritingError(
            502,
            "model_persist_failed",
            "生成结果终态写入失败，已回滚全部草稿版本，请稍后重试",
            body,
        ) from None


class _GenerationOutputError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


async def _revalidate_generation_authority(
    db: Any,
    *,
    user_id: str,
    writing: PersonalWriting,
    snapshot_id: str,
    outline_version_id: str,
    outline_sha256: str,
) -> Tuple[PersonalWriting, Any, PersonalWritingVersion, Any, Dict[str, Any]]:
    """模型调用结束、最终写版本前在作品行锁内重读全部权威状态。"""
    locked_writing = await _load_writing(
        db, user_id=user_id, writing_id=writing.id, lock=True
    )
    await _assert_account_active(db, user_id)
    # R7 统一门禁（来源失效/清理状态/底稿不可用/keep_independent 例外）。
    await _assert_writable(db, locked_writing)

    snapshot_result = await mem.get_snapshot(
        db, user_id=user_id, snapshot_id=snapshot_id
    )
    validity = (snapshot_result.body or {}).get("validity", {})
    if not validity.get("valid"):
        raise PersonalWritingError(
            409,
            "source_invalidated",
            "素材快照在生成期间失效，未创建草稿版本",
            {"validity": validity, "recovery_required": True},
        )
    if locked_writing.source_snapshot_id != snapshot_id:
        raise PersonalWritingError(
            409, "snapshot_mismatch", "请求快照与写作绑定快照不一致"
        )
    snapshot = await mem._load_snapshot_row(
        db, user_id=user_id, snapshot_id=snapshot_id
    )

    outline = await _load_version(
        db, locked_writing, version_id=outline_version_id
    )
    if outline.kind != "outline" or outline.content_sha256 != outline_sha256:
        raise PersonalWritingError(
            409, "outline_stale", "提纲在生成期间发生变化，未创建草稿版本"
        )
    current_outline = await _latest_outline(db, locked_writing)
    if current_outline is None or outline.id != current_outline.id:
        raise PersonalWritingError(
            409, "outline_stale", "提纲已不是最新版本，未创建草稿版本"
        )
    confirmation = await _latest_confirmation(db, locked_writing.id)
    matched, reasons = _confirmation_match(
        confirmation, outline, snapshot, validity
    )
    if not matched:
        code = "outline_not_confirmed" if "outline_not_confirmed" in reasons else "outline_stale"
        if "source_invalidated" in reasons:
            code = "source_invalidated"
        raise PersonalWritingError(
            409, code, "提纲确认在生成期间失效，未创建草稿版本", {"reasons": reasons}
        )
    return locked_writing, snapshot, outline, confirmation, validity


# P3c P1：建批次前 provider 构造故障的安全错误码/固定文案白名单。
_PREFLIGHT_SAFE_CODES = {
    "model_unavailable",
    "model_invalid_request",
    "model_invalid_response",
    "model_timeout",
    "cancelled_by_user",
}
_PREFLIGHT_MESSAGES = {
    "model_unavailable": "本地模型服务未就绪或未配置可用 transport",
    "model_invalid_request": "本地模型配置非法，请修正服务端配置后重试",
    "model_invalid_response": "本地模型返回结构非法",
    "model_timeout": "本地模型响应超时",
    "cancelled_by_user": "生成已被用户取消",
}


def _provider_preflight_error(
    exc: gen_provider.ProviderError,
) -> PersonalWritingError:
    """把 provider 构造期异常转成受控 4xx/5xx；不回显异常文本或 endpoint。"""

    raw_code = str(getattr(exc, "code", "") or "")
    code = raw_code if raw_code in _PREFLIGHT_SAFE_CODES else "model_provider_error"
    message = _PREFLIGHT_MESSAGES.get(code, "生成服务初始化失败，请稍后重试")
    if code == "model_invalid_request":
        status_code = 400
    elif code == "model_unavailable":
        status_code = 503
    elif code == "model_timeout":
        status_code = 504
    elif code == "model_invalid_response":
        status_code = _BATCH_OUTPUT_HTTP.get(code, 409)
    else:
        status_code = int(getattr(exc, "http_status", 502) or 502)
        if not (400 <= status_code < 600):
            status_code = 502
    return PersonalWritingError(status_code, code, message)


def _provider_result_contract_error(result: Any) -> Optional[str]:
    """服务端第一次读取结果字段前的统一契约守卫。

    不信任 adapter/注入 provider 已做校验：覆盖 ``None``、dict 与
    ProviderResult 对象，仅允许枚举状态、结构符合的 variants 信封与范围内的
    token/费用用量。返回固定错误码；合规返回 None。
    """

    try:
        gen_provider.validate_result_envelope(result)
    except gen_provider.ProviderError:
        return "model_invalid_response"
    return None


async def _execute_generation(
    db: Any,
    *,
    user_id: str,
    writing: PersonalWriting,
    request_id: str,
    digest: str,
    snapshot_id: str,
    outline_version_id: str,
    outline_sha256: str,
    snapshot: Any,
    snapshot_body: Dict[str, Any],
    validity: Dict[str, Any],
    outline: PersonalWritingVersion,
    confirmation: PersonalOutlineConfirmation,
    variants: List[str],
    route: str,
    settings: gen_config.GenerationSettings,
) -> WritingResult:
    # P3c P1：provider 路由构造（含本地 endpoint 校验）必须在建批次前受控预检。
    # 构造抛 ProviderError 时不写批次、不写草稿，避免批次遗留在 running；
    # 修正配置后同一请求键可立即重新提交（预检失败不落幂等批次）。
    try:
        provider = gen_provider.get_provider(settings, route)
    except gen_provider.ProviderError as exc:
        raise _provider_preflight_error(exc) from exc

    # 0) 频率/日配额预检（建批次前，429 不落批次行；0 表示关闭对应限制）。
    now = _now()
    user_batches = list(
        (
            await db.execute(
                select(PersonalWritingGenerationBatch).where(
                    PersonalWritingGenerationBatch.user_id == str(user_id)
                )
            )
        )
        .scalars()
        .all()
    )
    if settings.rate_limit_per_min and settings.rate_limit_per_min > 0:
        minute_ago = now - timedelta(minutes=1)
        recent = sum(
            1
            for row in user_batches
            if (_as_utc(row.created_at) or now) >= minute_ago
        )
        if recent >= settings.rate_limit_per_min:
            raise PersonalWritingError(
                429,
                "generation_rate_limited",
                "生成请求过于频繁，请稍后再试",
                {"retry_after_seconds": 60, "quota_scope": "personal_user_minute"},
            )
    if settings.daily_batch_limit and settings.daily_batch_limit > 0:
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        used_today = sum(
            1
            for row in user_batches
            if (_as_utc(row.created_at) or today_start) >= today_start
        )
        if used_today >= settings.daily_batch_limit:
            raise PersonalWritingError(
                429,
                "generation_quota_exceeded",
                "今日生成批次配额已用尽，请稍后或次日重试",
                {"quota_scope": "personal_user", "reset_at": "next-day"},
            )

    # 1) 同作品活跃批次互斥（DB 部分唯一索引兜底并发）。
    active = (
        await db.execute(
            select(PersonalWritingGenerationBatch).where(
                PersonalWritingGenerationBatch.writing_id == writing.id,
                PersonalWritingGenerationBatch.status.in_(_BATCH_ACTIVE_STATUSES),
            )
        )
    ).scalars().first()
    if active is not None:
        raise PersonalWritingError(
            409,
            "generation_in_progress",
            "该作品已有进行中的生成批次，请轮询或取消后再试",
            {
                "batch_id": active.id,
                "status": active.status,
                "poll_url": (
                    f"/api/personal/writings/{writing.id}"
                    f"/generation-batches/{active.id}"
                ),
            },
        )

    batch = PersonalWritingGenerationBatch(
        id=str(uuid.uuid4()),
        user_id=str(user_id),
        writing_id=writing.id,
        client_request_id=request_id,
        request_digest=digest,
        snapshot_id=snapshot.id,
        snapshot_sha256=snapshot.snapshot_sha256,
        outline_version_id=outline.id,
        outline_sha256=outline.content_sha256,
        variants=list(variants),
        model_route_id=route,
        status="pending",
        progress={"stage": "queued", "done": 0, "total": len(variants)},
        attempt_count=0,
        timeout_ms=settings.timeout_sec * 1000,
        created_at=now,
        updated_at=now,
    )
    db.add(batch)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        existing = (
            await db.execute(
                select(PersonalWritingGenerationBatch).where(
                    PersonalWritingGenerationBatch.user_id == str(user_id),
                    PersonalWritingGenerationBatch.client_request_id == request_id,
                )
            )
        ).scalars().first()
        if existing is not None and existing.request_digest == digest:
            await _guard_replay_visibility(db, writing)
            return await _batch_replay_result(db, existing)
        raise PersonalWritingError(
            409, "generation_in_progress", "该作品已有进行中的生成批次", {}
        )

    batch_id = batch.id
    # 2) pending -> running（独立事务提交，模型调用在事务外、不持有作品行锁）。
    batch = await _load_batch_fresh(db, batch_id)
    batch.status = "running"
    batch.attempt_count = int(batch.attempt_count or 0) + 1
    execution_token = int(batch.attempt_count or 0)
    batch.started_at = _now()
    batch.last_attempt_at = batch.started_at
    batch.progress = {"stage": "generating", "done": 0, "total": len(variants)}
    batch.updated_at = batch.started_at
    await db.commit()

    async def _cancel_check() -> bool:
        try:
            fresh = await _load_batch_fresh(db, batch_id)
            return bool(
                fresh is not None
                and (
                    fresh.cancel_requested_at is not None
                    or fresh.status == "cancelled"
                )
            )
        finally:
            # 取消探测只使用短读事务；读取后立即释放连接/行锁，避免模型调用期间占用。
            await db.rollback()

    # provider 已在 _execute_generation 入口完成受控预检构造，这里直接复用。
    outline_content = outline.content_json or {}
    outline_paragraphs = list(outline_content.get("paragraphs", []))
    # 服务端权威素材（含 note_text，仅在本次内存请求中使用，不落批次/日志）。
    materials = await gen_validation.load_snapshot_materials(
        db, user_id=user_id, snapshot_id=snapshot.id
    )
    user_stated_basis = gen_validation.derive_user_stated_base_ids(outline_content)
    heading_base_ids = {
        str(p.get("paragraph_id"))
        for p in outline_paragraphs
        if isinstance(p, dict)
        and p.get("role") == "heading"
        and p.get("paragraph_id")
    }
    # 提纲段 → 服务端来源定位（PersonalSourceLink，按 target_ordinal 对齐段落序号）。
    outline_bindings: Dict[str, List[Dict[str, Any]]] = {}
    for link in await _load_version_links(db, outline):
        ordinal = link.target_ordinal
        if ordinal is None or not (0 <= ordinal < len(outline_paragraphs)):
            continue
        op = outline_paragraphs[ordinal]
        if not isinstance(op, dict) or not op.get("paragraph_id"):
            continue
        outline_bindings.setdefault(str(op["paragraph_id"]), []).append(
            {
                "note_id": link.source_note_id,
                "note_version": int(link.source_note_version),
                "char_start": int(link.source_char_start),
                "char_end": int(link.source_char_end),
                "quote_hash": link.quote_hash,
            }
        )
    # R18：模型/模拟提供方只能拿到受信作品名作为标题候选，不得使用笔记标题或提纲 heading。
    trusted_draft_title = governance.trusted_work_title(writing.title)
    heading_text_by_pid = {
        str(p.get("paragraph_id")): p.get("text")
        for p in outline_paragraphs
        if isinstance(p, dict)
        and p.get("role") == "heading"
        and p.get("paragraph_id")
        and isinstance(p.get("text"), str)
    }
    # R21：取消探测/单版门禁的 rollback 会使 ORM 实例过期；此后禁止再触发
    # writing.id 这类同步懒加载（异步会话中会抛 MissingGreenlet）。提前固化纯值。
    persisted_writing_id = str(writing.id)

    async def _variant_gate(
        variant: str, output: Dict[str, Any], variant_index: int
    ) -> None:
        """单变体返回后立即执行的短事务门禁（发送下一变体请求前）。

        1. 重新核对账号/作品/快照授权/提纲确认/批次执行权与取消状态；
        2. 复用服务端单版严格 Schema + 来源引用 + 业务状态校验；
        3. 无论通过或失败都在 finally 中立即结束事务释放连接，绝不在后续
           网络等待期间持有数据库连接或行锁。
        """

        try:
            try:
                current_writing = await _load_writing(
                    db, user_id=user_id, writing_id=persisted_writing_id
                )
                (
                    locked_writing,
                    fresh_snapshot,
                    _fresh_outline,
                    _fresh_confirmation,
                    _fresh_validity,
                ) = await _revalidate_generation_authority(
                    db,
                    user_id=user_id,
                    writing=current_writing,
                    snapshot_id=snapshot_id,
                    outline_version_id=outline_version_id,
                    outline_sha256=outline_sha256,
                )
            except PersonalWritingError as exc:
                terminal_status = (
                    "failed"
                    if exc.code
                    in {"outline_stale", "outline_not_confirmed", "outline_not_current"}
                    else "invalidated"
                )
                raise gen_provider.VariantGateRejected(
                    exc.code,
                    exc.message,
                    terminal_status=terminal_status,
                    http_status=exc.status_code,
                    stage=terminal_status,
                    extra=exc.extra,
                ) from exc

            fresh_batch = await _load_batch_fresh(db, batch_id)
            if fresh_batch is None:
                raise gen_provider.VariantGateRejected(
                    "batch_terminal_conflict",
                    "生成批次状态丢失",
                    http_status=409,
                    stage="terminal_conflict",
                )
            if (
                fresh_batch.cancel_requested_at is not None
                or fresh_batch.status == "cancelled"
            ):
                raise gen_provider.VariantGateRejected(
                    "cancelled_by_user",
                    "生成在提交前被取消，未创建草稿版本",
                    terminal_status="cancelled",
                    http_status=409,
                    stage="cancelled",
                    cancelled=True,
                )
            if (
                fresh_batch.status != "running"
                or int(fresh_batch.attempt_count or 0) != execution_token
            ):
                raise gen_provider.VariantGateRejected(
                    "batch_terminal_conflict",
                    "生成批次已被回收、取消或由新的执行权接管，晚到结果未覆盖既有终态",
                    http_status=409,
                    stage="terminal_conflict",
                )

            fresh_trusted_title = governance.trusted_work_title(locked_writing.title)
            governance.sanitize_generation_output(
                output,
                trusted_title=fresh_trusted_title,
                heading_text_by_pid=heading_text_by_pid,
            )
            fresh_materials = await gen_validation.load_snapshot_materials(
                db, user_id=user_id, snapshot_id=fresh_snapshot.id
            )
            schema_errors, citation_errors = (
                await gen_validation.validate_generation_output(
                    db,
                    user_id=user_id,
                    snapshot_id=fresh_snapshot.id,
                    output=output,
                    materials=fresh_materials,
                    user_stated_base_ids=user_stated_basis,
                    heading_base_ids=heading_base_ids,
                    outline_bindings=outline_bindings,
                )
            )
            if schema_errors or citation_errors:
                if schema_errors:
                    code = "output_schema_invalid"
                    message = "生成结果未通过严格结构校验，整批未创建草稿版本"
                    raw_errors = list(schema_errors)
                else:
                    code = "citation_invalid"
                    message = "生成结果未通过来源引用核对，整批未创建草稿版本"
                    raw_errors = list(citation_errors)
                raise gen_provider.VariantGateRejected(
                    code,
                    message,
                    http_status=409,
                    stage="validation_failed",
                    validation_errors=[
                        f"variant[{variant_index}]:{err}" for err in raw_errors
                    ][:50],
                )
            output_status = output.get("status")
            paragraphs = output.get("paragraphs")
            if output_status == "partial":
                raise gen_provider.VariantGateRejected(
                    "output_partial",
                    "模型仅返回部分变体，整批未落任何草稿版本",
                    http_status=409,
                    stage="partial",
                )
            if (
                output_status == "refused"
                or not isinstance(paragraphs, list)
                or not paragraphs
            ):
                raise gen_provider.VariantGateRejected(
                    "model_refused",
                    "模型拒答或返回空稿，未创建草稿版本",
                    http_status=409,
                    stage="refused",
                )
        finally:
            await db.rollback()

    request_ctx = {
        "batch_id": batch_id,
        "variants": list(variants),
        "snapshot_id": snapshot.id,
        "trusted_title": trusted_draft_title,
        "outline": {"title": outline_content.get("title"), "paragraphs": outline_paragraphs},
        "outline_title": outline_content.get("title"),
        "outline_paragraphs": outline_paragraphs,
        "materials": materials,
        "snapshot_items": list(snapshot_body.get("items", [])),
        "user_stated_base_ids": sorted(user_stated_basis),
        "heading_base_ids": sorted(heading_base_ids),
        "outline_bindings": outline_bindings,
        "timeout_sec": settings.timeout_sec,
        "cancel_check": _cancel_check,
        "variant_gate": _variant_gate,
    }
    # R13/PG：不可变请求数据已取齐，提交只读事务释放连接；模型调用在事务外，
    # 取消查询/单版门禁各自使用短事务，完成后再重新加锁验权（见下方权威复核）。
    await db.commit()

    provider_result: Optional[gen_provider.ProviderResult] = None
    provider_error: Optional[Exception] = None
    try:
        provider_result = await provider.generate(request=request_ctx)
    except Exception as exc:  # noqa: BLE001 - 安全落批次，错误码白名单化
        provider_error = exc

    # 3) 最终写入前：行锁内重读权威状态。检查点顺序对齐修正契约：
    #    取消意图优先 → 账号/作品 → 快照有效性/绑定 → 提纲/确认。
    locked_writing = await _load_writing(
        db, user_id=user_id, writing_id=persisted_writing_id, lock=True
    )
    await _assert_account_active(db, user_id)
    fresh_batch = await _load_batch_fresh(db, batch_id)
    if fresh_batch is not None and (
        fresh_batch.cancel_requested_at is not None
        or fresh_batch.status == "cancelled"
    ):
        cancelled_batch = await _persist_batch_terminal_safe(
            db,
            batch_id,
            expected_attempt_count=execution_token,
            status="cancelled",
            error_code="cancelled_by_user",
            error_message="生成在提交前被取消，未创建草稿版本",
            progress={"stage": "cancelled"},
            cancelled=True,
        )
        versions = await _batch_versions(db, batch_id)
        body = await _batch_result_body(db, cancelled_batch, versions)
        raise PersonalWritingError(
            409,
            "batch_cancelled",
            "生成在提交前被取消，未创建草稿版本",
            body,
        )

    try:
        (
            locked_writing,
            fresh_snapshot,
            fresh_outline,
            fresh_confirmation,
            fresh_validity,
        ) = await _revalidate_generation_authority(
            db,
            user_id=user_id,
            writing=locked_writing,
            snapshot_id=snapshot_id,
            outline_version_id=outline_version_id,
            outline_sha256=outline_sha256,
        )
    except PersonalWritingError as exc:
        # 提纲/确认类复核失败落 failed；来源/账号/作品/绑定类落 invalidated。
        terminal_status = (
            "failed"
            if exc.code in {"outline_stale", "outline_not_confirmed", "outline_not_current"}
            else "invalidated"
        )
        await _persist_batch_terminal_safe(
            db,
            batch_id,
            expected_attempt_count=execution_token,
            status=terminal_status,
            error_code=exc.code,
            error_message="生成期间权威状态变化，未创建草稿版本",
            progress={"stage": terminal_status},
        )
        raise

    # 4) provider 故障 / 拒答 / 部分输出：整批失败，不产生任何版本。
    # R12：provider 消息不得原样进入批次 error_message/响应/日志，统一白名单固定文案。
    safe_provider_messages = {
        "model_unavailable": "生成服务未启用或未配置可用路由",
        "model_timeout": "生成服务响应超时，可稍后重试",
        "model_invalid_response": "生成服务返回结构非法",
        "model_refused": "模型拒绝生成或返回空稿",
        "model_partial_output": "模型仅返回部分变体",
        "cancelled_by_user": "生成已被用户取消",
    }
    if provider_error is not None:
        if isinstance(provider_error, gen_provider.VariantGateRejected):
            rejected = provider_error
            progress: Dict[str, Any] = {"stage": rejected.stage}
            if rejected.validation_errors:
                progress["validation_errors"] = list(rejected.validation_errors)[:50]
            failed_batch = await _persist_batch_terminal_safe(
                db,
                batch_id,
                expected_attempt_count=execution_token,
                status=rejected.terminal_status,
                error_code=rejected.code,
                error_message=rejected.message,
                progress=progress,
                cancelled=rejected.cancelled,
            )
            if rejected.extra is not None:
                # 权威状态类门禁保留既有结构化详情（validity/reasons），不附正文。
                raise PersonalWritingError(
                    rejected.http_status,
                    rejected.code,
                    rejected.message,
                    rejected.extra,
                )
            versions = await _batch_versions(db, batch_id)
            body = await _batch_result_body(db, failed_batch, versions)
            raise PersonalWritingError(
                rejected.http_status, rejected.code, rejected.message, body
            )
        if isinstance(provider_error, gen_provider.ProviderError):
            raw_code = str(provider_error.code or "")
            code = raw_code if raw_code in safe_provider_messages else "model_provider_error"
            message = safe_provider_messages.get(code, "生成服务调用失败")
            http_status = provider_error.http_status
        else:  # 未预期异常：只记安全错误码，绝不落原始异常文本/参数/正文。
            code = "internal_error"
            message = "生成服务内部错误"
            http_status = 502
        http_status = _BATCH_OUTPUT_HTTP.get(code, http_status)
        failed_batch = await _persist_batch_terminal_safe(
            db,
            batch_id,
            expected_attempt_count=execution_token,
            status="failed",
            error_code=code,
            error_message=message,
            progress={"stage": "failed"},
        )
        versions = await _batch_versions(db, batch_id)
        body = await _batch_result_body(db, failed_batch, versions)
        raise PersonalWritingError(http_status, code, message, body)

    # P4 P1：第一次读取结果字段之前完成统一结构检查（替代旧 assert）。
    # 覆盖 None / dict / ProviderResult 对象、全部变体信封与 token 范围；非法结果
    # 固定错误码落 failed、零稿、可轮询，同键重放稳定，新键可立即提交。
    contract_error = _provider_result_contract_error(provider_result)
    if contract_error is not None:
        failed_batch = await _persist_batch_terminal_safe(
            db,
            batch_id,
            expected_attempt_count=execution_token,
            status="failed",
            error_code=contract_error,
            error_message="模型返回结果未通过服务端契约校验，整批未创建草稿版本",
            progress={"stage": "invalid_response"},
        )
        versions = await _batch_versions(db, batch_id)
        body = await _batch_result_body(db, failed_batch, versions)
        raise PersonalWritingError(
            _BATCH_OUTPUT_HTTP.get(contract_error, 409),
            contract_error,
            "模型返回结果未通过服务端契约校验，未创建草稿版本",
            body,
        )

    # 合法 dict 结果归一化为 ProviderResult，保证后续属性访问与对象路径一致。
    if not isinstance(provider_result, gen_provider.ProviderResult):
        provider_result = gen_provider.coerce_provider_result(provider_result)

    if provider_result.status == "partial":
        failed_batch = await _persist_batch_terminal_safe(
            db,
            batch_id,
            expected_attempt_count=execution_token,
            status="failed",
            error_code="output_partial",
            error_message="模型仅返回部分变体，整批未落任何草稿版本",
            progress={"stage": "partial"},
        )
        versions = await _batch_versions(db, batch_id)
        body = await _batch_result_body(db, failed_batch, versions)
        raise PersonalWritingError(
            409, "output_partial", "模型仅返回部分变体，整批未落任何草稿版本", body
        )

    if provider_result.status == "refused" or not provider_result.variants:
        # P3c P1：只允许固定拒答码落库；禁止把 transport/provider 返回的自由文本
        # error_code（可能含合成 marker/密钥片段）直接赋给批次或进入响应/轮询/导出。
        failed_batch = await _persist_batch_terminal_safe(
            db,
            batch_id,
            expected_attempt_count=execution_token,
            status="failed",
            error_code="model_refused",
            error_message="模型拒答或返回空稿，未创建草稿版本",
            progress={"stage": "refused"},
        )
        versions = await _batch_versions(db, batch_id)
        body = await _batch_result_body(db, failed_batch, versions)
        raise PersonalWritingError(
            409,
            "model_refused",
            "模型拒绝生成或返回空稿，未创建草稿版本",
            body,
        )

    # 4.5) B2b-02/R14 严格 Schema + 服务端引用/语义 + 多变体原子校验。
    #      所有变体先全部校验通过，才进入保存点；任一失败（含 partial/refused/
    #      缺失/空稿/校验错误）整批 failed、零版本，绝不出现 succeeded。
    # R18：复核后以锁定的权威作品名为准，先做标题/heading/review 服务端治理再校验。
    trusted_draft_title = governance.trusted_work_title(locked_writing.title)
    fresh_materials = await gen_validation.load_snapshot_materials(
        db, user_id=user_id, snapshot_id=fresh_snapshot.id
    )
    all_schema_errors: List[str] = []
    all_citation_errors: List[str] = []
    business_errors: List[str] = []
    validated_outputs: Dict[str, Dict[str, Any]] = {}
    for variant_index, variant in enumerate(variants):
        variant_output = provider_result.variants.get(variant)
        if not isinstance(variant_output, dict):
            all_schema_errors.append(f"variant[{variant_index}]_missing_output")
            continue
        # R18：标题强制受信、auto_heading 正文按提纲身份服务端派生、review 枚举收敛。
        governance.sanitize_generation_output(
            variant_output,
            trusted_title=trusted_draft_title,
            heading_text_by_pid=heading_text_by_pid,
        )
        schema_errors, citation_errors = await gen_validation.validate_generation_output(
            db,
            user_id=user_id,
            snapshot_id=fresh_snapshot.id,
            output=variant_output,
            materials=fresh_materials,
            user_stated_base_ids=user_stated_basis,
            heading_base_ids=heading_base_ids,
            outline_bindings=outline_bindings,
        )
        all_schema_errors.extend(f"variant[{variant_index}]:{err}" for err in schema_errors)
        all_citation_errors.extend(f"variant[{variant_index}]:{err}" for err in citation_errors)
        validated_outputs[variant] = variant_output
        if not schema_errors:
            output_status = variant_output.get("status")
            paragraphs = variant_output.get("paragraphs")
            if output_status == "partial":
                business_errors.append(f"variant[{variant_index}]:partial_output_not_allowed")
            elif output_status == "refused" or not isinstance(paragraphs, list) or not paragraphs:
                business_errors.append(f"variant[{variant_index}]:model_refused_or_empty")

    # 错误码优先级：结构 > 引用 > partial > refused/空稿。
    if all_schema_errors or all_citation_errors or business_errors:
        if all_schema_errors:
            validation_code = "output_schema_invalid"
            stage = "validation_failed"
        elif all_citation_errors:
            validation_code = "citation_invalid"
            stage = "validation_failed"
        elif any("partial" in item for item in business_errors):
            validation_code = "output_partial"
            stage = "partial"
        else:
            validation_code = "model_refused"
            stage = "refused"
        safe_validation_errors = (
            all_schema_errors + all_citation_errors + business_errors
        )[:50]
        terminal_message = {
            "output_schema_invalid": "生成结果未通过严格结构校验，整批未创建草稿版本",
            "citation_invalid": "生成结果未通过来源引用核对，整批未创建草稿版本",
            "output_partial": "模型仅返回部分变体，整批未落任何草稿版本",
            "model_refused": "模型拒答或返回空稿，未创建草稿版本",
        }[validation_code]
        failed_batch = await _persist_batch_terminal_safe(
            db,
            batch_id,
            expected_attempt_count=execution_token,
            status="failed",
            error_code=validation_code,
            error_message=terminal_message,
            progress={
                "stage": stage,
                "validation_errors": safe_validation_errors,
            },
        )
        versions = await _batch_versions(db, batch_id)
        body = await _batch_result_body(db, failed_batch, versions)
        raise PersonalWritingError(
            409,
            validation_code,
            terminal_message,
            body,
        )

    # P3c P1：最终写入前契约守卫（在任何草稿 savepoint 之前）。即使 provider 被
    # 直接注入、绕过适配器 _coerce_result，未知状态/非法 variants/非法 token 用量
    # 也必须受控失败、整批零稿，绝不写两稿。
    contract_error = _provider_result_contract_error(provider_result)
    if contract_error is not None:
        failed_batch = await _persist_batch_terminal_safe(
            db,
            batch_id,
            expected_attempt_count=execution_token,
            status="failed",
            error_code=contract_error,
            error_message="模型返回结果未通过服务端契约校验，整批未创建草稿版本",
            progress={"stage": "invalid_response"},
        )
        versions = await _batch_versions(db, batch_id)
        body = await _batch_result_body(db, failed_batch, versions)
        raise PersonalWritingError(
            _BATCH_OUTPUT_HTTP.get(contract_error, 409),
            contract_error,
            "模型返回结果未通过服务端契约校验，未创建草稿版本",
            body,
        )

    # 5) 写草稿前先锁批次行并复核执行权；回收/取消若先提交，这里直接返回既有终态，
    #    不进入双稿 savepoint。随后批次行锁一直持有到终态提交，避免晚到结果覆盖。
    #    R12/R14 的全部 schema/citation/原子校验已在上方完成；此处围栏与 R13 终态保护共存。
    await _lock_batch_for_execution(db, batch_id, execution_token)

    # 两版共同成功才落库：savepoint 内逐版插入，任一失败整体回滚，不残留第一版。
    created_versions: List[PersonalWritingVersion] = []
    try:
        async with db.begin_nested():
            for variant in variants:
                variant_output = validated_outputs.get(variant)
                if not isinstance(variant_output, dict):
                    raise _GenerationOutputError(
                        "output_schema_invalid", f"缺少变体 {variant} 的输出"
                    )
                paragraphs = variant_output.get("paragraphs")
                if not isinstance(paragraphs, list) or not paragraphs:
                    raise _GenerationOutputError(
                        "output_schema_invalid", f"变体 {variant} 段落为空或结构非法"
                    )
                for para in paragraphs:
                    if not isinstance(para, dict) or not isinstance(para.get("text"), str) or not para["text"].strip():
                        raise _GenerationOutputError(
                            "output_schema_invalid", "段落必须包含非空 text 字符串"
                        )
                version_row = await _insert_version(
                    db,
                    writing=locked_writing,
                    kind="draft",
                    variant=variant,
                    # R18：版本标题只使用受信作品名/固定枚举，绝不使用模型或来源标题。
                    title=trusted_draft_title,
                    paragraphs=paragraphs,
                    parent=fresh_outline,
                    source_snapshot_id=fresh_snapshot.id,
                    generation_batch_id=batch_id,
                    client_request_id=f"{request_id}:{variant}",
                    request_digest=digest,
                    operation="generation_draft",
                    inherit_links=False,
                    # R20：已通过 citation 校验的来源同时落独立链接表，
                    # 与草稿版本在同一 savepoint/事务内原子提交。
                    source_link_refs=_generation_citation_refs(paragraphs),
                )
                created_versions.append(version_row)
    except _GenerationOutputError as exc:
        failed_batch = await _persist_batch_terminal_safe(
            db,
            batch_id,
            expected_attempt_count=execution_token,
            status="failed",
            error_code=exc.code,
            error_message=exc.message,
            progress={"stage": "validation_failed"},
        )
        versions = await _batch_versions(db, batch_id)
        body = await _batch_result_body(db, failed_batch, versions)
        raise PersonalWritingError(
            _BATCH_OUTPUT_HTTP.get(exc.code, 409), exc.code, exc.message, body
        )

    # 6) 全部成功：批次 succeeded 并提交（版本与批次同一外层事务）。
    # 提交实际成功但确认丢失时，统一补偿会复核并返回重新读回的 succeeded 实例；
    # 提交确实失败时统一补偿已回滚并受控抛出 502 model_persist_failed。
    completed_batch = await _persist_batch_terminal_safe(
        db,
        batch_id,
        expected_attempt_count=execution_token,
        status="succeeded",
        progress={"stage": "completed", "done": len(variants), "total": len(variants)},
        token_usage=provider_result.token_usage or None,
    )

    versions = await _batch_versions(db, batch_id)
    body = await _batch_result_body(db, completed_batch, versions, replay=False)
    # 同步模式（内联执行完毕）：契约允许 201 直接返回终态批次与版本摘要。
    return WritingResult(201, body, replay=False)


# ---------------------------------------------------------------------------
# 导出
# ---------------------------------------------------------------------------


def _slugify(title: Optional[str]) -> str:
    raw = (title or "").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", raw).strip("-")
    return slug[:60] or "untitled"


def _render_markdown(
    writing: PersonalWriting,
    version: PersonalWritingVersion,
    paragraphs: List[Dict[str, Any]],
    links: List[Dict[str, Any]],
    *,
    warning: Optional[str] = None,
    title_override: Optional[str] = None,
) -> str:
    title = (
        title_override
        or (version.content_json or {}).get("title")
        or writing.title
        or "未命名文章"
    )
    lines = [f"# {title}", ""]
    if warning:
        lines.extend([f"> ⚠️ {warning}", ""])
    for paragraph in paragraphs:
        role = paragraph.get("role", "paragraph")
        text = paragraph.get("text", "")
        if role == "heading":
            lines.extend([f"## {text}", ""])
        elif role == "quote":
            lines.extend([f"> {text}", ""])
        else:
            lines.extend([text, ""])

    lines.extend(["---", "", "## 来源附录", ""])
    if not links:
        lines.append("本版本无段落来源链接。")
    by_ordinal: Dict[Optional[int], List[Dict[str, Any]]] = {}
    for link in links:
        by_ordinal.setdefault(link["paragraph_index"], []).append(link)
    for ordinal in sorted(k for k in by_ordinal if k is not None):
        for link in by_ordinal[ordinal]:
            location = (
                f"笔记 {link['source_note_id']}@v{link['source_note_version']} "
                f"[{link['source_char_start']}:{link['source_char_end']}] "
                f"hash={link.get('quote_hash') or ''}"
            )
            if link["available"]:
                quote = (link.get("quote") or "").replace("\n", " ").strip()
                lines.append(f"- 段落 {ordinal + 1}：{location}（{link['relation']}）")
                if quote:
                    lines.append(f"  - 原文：{quote}")
            else:
                lines.append(
                    f"- 段落 {ordinal + 1}：{location}（来源不可用：{link.get('reason') or 'unavailable'}，"
                    "已不包含被删/失配原文）"
                )
    lines.extend(["", f"版本：v{version.version}（{version.kind}/{version.variant}）", ""])
    return "\n".join(lines)


async def export_writing(
    db: Any,
    *,
    user_id: str,
    writing_id: str,
    fmt: str = "markdown",
    version: Optional[int] = None,
) -> tuple[str, str, str]:
    """返回 (content, media_type, filename)。"""
    if fmt not in {"markdown", "json"}:
        raise PersonalWritingError(400, "invalid_format", "format 仅支持 markdown/json")
    writing = await _load_writing(db, user_id=user_id, writing_id=writing_id)
    if version is not None:
        row = await _load_version(db, writing, version=version)
    else:
        row = (
            await db.execute(
                select(PersonalWritingVersion)
                .where(
                    PersonalWritingVersion.writing_id == writing.id,
                    PersonalWritingVersion.kind == "final",
                )
                .order_by(PersonalWritingVersion.version.desc())
                .limit(1)
            )
        ).scalars().first()
        if row is None:
            row = await _latest_version(db, writing)
        if row is None:
            raise PersonalWritingError(404, "version_not_found", "暂无可导出的版本")

    snapshot, validity = await _snapshot_state(db, writing)
    writing = await reconcile_derived_cleanup(
        db, writing, snapshot=snapshot, validity=validity, commit=True
    )
    await db.refresh(row)
    view = await _build_version_view(db, writing, row, validity=validity)
    paragraphs = view["paragraphs"]
    links = view["source_links"]
    source_titles = await _collect_source_titles(db, writing)
    writing_dict = await _govern_writing_dict(
        db,
        writing,
        validity=validity,
        source_titles=source_titles,
    )
    # R18：导出标题/文件名只使用读时治理后的安全标题，绝不直接读 content_json.title。
    safe_title = (
        (view.get("version") or {}).get("title")
        or writing_dict.get("title")
        or governance.NEUTRAL_DRAFT_TITLE
    )
    slug = _slugify(safe_title)
    if fmt == "json":
        payload = {
            "exported_at": _iso(_now()),
            "format": "json",
            "writing": writing_dict,
            "version": view["version"],
            "content": {"title": safe_title, "paragraphs": paragraphs},
            "source_links": links,
            "source_availability": view["source_availability"],
            "redacted": view["redacted"],
            "warning": view["warning"],
            "privacy": "来源失效项仅保留不可用标记与墓碑占位，不包含已删除/撤回原文；显式保留的独立稿带警示。",
        }
        content = json.dumps(payload, ensure_ascii=False, indent=2)
        return content, "application/json; charset=utf-8", f"zhilan-writing-{slug}-v{row.version}.json"

    markdown = _render_markdown(
        writing,
        row,
        paragraphs,
        links,
        warning=view["warning"],
        title_override=safe_title,
    )
    return (
        markdown,
        "text/markdown; charset=utf-8",
        f"zhilan-writing-{slug}-v{row.version}.md",
    )


# ---------------------------------------------------------------------------
# 账号导出联动（不含随笔原文副本，只含写作内容与来源元数据）
# ---------------------------------------------------------------------------


async def export_personal_writings(db: Any, *, user_id: str) -> Dict[str, Any]:
    writings = list(
        (
            await db.execute(
                select(PersonalWriting)
                .where(
                    PersonalWriting.user_id == str(user_id),
                    PersonalWriting.space_key == SPACE_KEY,
                    PersonalWriting.status != "deleted",
                )
                .order_by(PersonalWriting.created_at.asc(), PersonalWriting.id.asc())
            )
        )
        .scalars()
        .all()
    )
    result = []
    for writing in writings:
        versions = list(
            (
                await db.execute(
                    select(PersonalWritingVersion)
                    .where(PersonalWritingVersion.writing_id == writing.id)
                    .order_by(PersonalWritingVersion.version.asc())
                )
            )
            .scalars()
            .all()
        )
        confirmations = list(
            (
                await db.execute(
                    select(PersonalOutlineConfirmation)
                    .where(PersonalOutlineConfirmation.writing_id == writing.id)
                    .order_by(PersonalOutlineConfirmation.confirmed_at.asc())
                )
            )
            .scalars()
            .all()
        )
        batches = list(
            (
                await db.execute(
                    select(PersonalWritingGenerationBatch)
                    .where(PersonalWritingGenerationBatch.writing_id == writing.id)
                    .order_by(PersonalWritingGenerationBatch.created_at.asc())
                )
            )
            .scalars()
            .all()
        )
        # P0-1：整账号导出同样按当前来源权限脱敏；只读导出不触发清理提交。
        _snapshot, validity = await _snapshot_state(db, writing, persist=False)
        preserved = writing.preservation_decision == "keep_independent"
        known_auto_texts = await _known_auto_excerpts(db, writing, versions)
        source_titles = await _collect_source_titles(db, writing, versions)
        # 账号导出同样按内容对照纠正内存中的错误谱系，避免把自动摘录当作已授权手写。
        await _correct_stored_lineage(db, writing, versions, known_auto_texts)
        exported_versions = []
        for version in versions:
            links = await _resolved_links_for_version(db, version)
            paragraphs, links, _changed = _apply_read_redaction(
                _paragraphs_of(version),
                links,
                validity,
                preserved=preserved,
                known_auto_texts=known_auto_texts,
            )
            version_dict = _version_dict(version)
            version_dict["paragraphs"] = paragraphs
            version_dict["source_links"] = links
            # R18：账号分区同样治理 title/review，覆盖旧数据与批次摘要。
            await _govern_version_dict(
                db,
                writing,
                version,
                version_dict,
                validity=validity,
                source_titles=source_titles,
            )
            exported_versions.append(version_dict)
        safe_batches = []
        for batch in batches:
            batch_dict = _batch_dict(batch)
            batch_dict = governance.scrub_source_strings(batch_dict, source_titles)
            safe_batches.append(batch_dict)
        writing_dict = await _govern_writing_dict(
            db,
            writing,
            validity=validity,
            source_titles=source_titles,
            versions=versions,
        )
        result.append(
            {
                "writing": writing_dict,
                "versions": exported_versions,
                "confirmations": [_confirmation_dict(c) for c in confirmations],
                "generation_batches": safe_batches,
                "warning": PRESERVE_WARNING if preserved else None,
            }
        )
    return {
        "boundary": (
            "仅导出本人写作对象、不可变版本、提纲确认与批次元数据；来源失效时自动摘录以墓碑占位、"
            "引文清空，不含已删/撤回来源原文；显式保留的独立稿带警示。"
        ),
        "writings": result,
    }
