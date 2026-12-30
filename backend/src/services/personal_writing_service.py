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
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.models.personal_memory import PersonalSourceLink
from src.models.personal_writing import (
    PersonalOutlineConfirmation,
    PersonalWriting,
    PersonalWritingGenerationBatch,
    PersonalWritingVersion,
)
from src.services import personal_memory_service as mem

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


def _batch_dict(row: PersonalWritingGenerationBatch) -> Dict[str, Any]:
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
        "error_code": row.error_code,
        "started_at": _iso(row.started_at),
        "completed_at": _iso(row.completed_at),
        "created_at": _iso(row.created_at),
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


async def _guard_replay_visibility(db: Any, writing: PersonalWriting) -> None:
    """P0-1/P1-2：失效来源后的幂等重放不得返回旧正文；显式保留独立稿除外。"""
    if writing.preservation_decision == "keep_independent":
        return
    _snapshot, validity = await _snapshot_state(db, writing)
    if _snapshot_invalid(validity):
        raise PersonalWritingError(
            409,
            "source_invalidated",
            "来源已撤回或删除，幂等重放已被封存；请重新选择素材，或先处理派生内容",
            {"validity": validity},
        )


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
        result.append(
            {
                "id": link.id,
                "paragraph_index": link.target_ordinal,
                "source_note_id": link.source_note_id,
                "source_note_version": int(link.source_note_version),
                "source_char_start": int(link.source_char_start),
                "source_char_end": int(link.source_char_end),
                "quote_hash": link.quote_hash,
                "snapshot_id": link.snapshot_id,
                "relation": link.relation,
                "origin": link.origin,
                "available": bool(resolution.get("available")),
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


def _apply_read_redaction(
    paragraphs: List[Dict[str, Any]],
    links: List[Dict[str, Any]],
    validity: Dict[str, Any],
    *,
    preserved: bool,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], bool]:
    """读取/导出统一脱敏：失效快照且未显式保留时，逐字自动摘录替换为墓碑文本。

    - auto_heading/auto_excerpt 与仍挂证据链接的未改段落：立即遮蔽（自动稿清理同源）；
    - rewritten_pending_review 是用户改写段，不得静默销毁：保留文本但带待核对标记，
      由作品级显式决定（purge_auto / keep_independent）收口；
    - user/user_stated 纯手写段保留；
    - 任何来源链接的 quote 强制清空，即使笔记仍存在（withdraw 只撤授权不删笔记）。
    """
    if preserved or validity.get("valid"):
        return paragraphs, links, False
    by_ordinal = _links_by_ordinal(links)
    redacted_paragraphs: List[Dict[str, Any]] = []
    changed = False
    for index, paragraph in enumerate(paragraphs):
        provenance = paragraph.get("provenance")
        verbatim_auto = provenance in {PROV_AUTO_HEADING, PROV_AUTO_EXCERPT}
        linked_unchanged = index in by_ordinal and provenance != PROV_REWRITTEN
        if verbatim_auto or linked_unchanged:
            copy = dict(paragraph)
            copy["text"] = TOMBSTONE_TEXT
            copy["redacted"] = True
            copy["redaction_reason"] = (
                validity.get("invalid_reason") or "source_invalidated"
            )
            redacted_paragraphs.append(copy)
            changed = True
        elif provenance == PROV_REWRITTEN:
            copy = dict(paragraph)
            copy["review_pending"] = True
            redacted_paragraphs.append(copy)
        else:
            redacted_paragraphs.append(paragraph)
    for link in links:
        if link.get("quote") is not None or link.get("available") is not False:
            changed = True
        link["quote"] = None
        link["available"] = False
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
) -> Dict[str, Any]:
    """持久清除所有自动派生段落副本并删除写作侧来源链接（可重试、留最小审计元信息）。

    只处理 auto_* / rewritten 段落与带链接段落；纯用户手写段落保留。
    版本 content_sha256 保留为原始审计指纹，清理记录写入 writing.derived_cleanup_detail。
    """
    purged_paragraphs = 0
    removed_links = 0
    per_version: List[Dict[str, Any]] = []
    now = _now()
    for version in versions:
        content = dict(version.content_json or {})
        paragraphs = list(content.get("paragraphs", []) or [])
        link_rows = await _load_version_links(db, version)
        linked_ordinals = {int(link.target_ordinal) for link in link_rows if link.target_ordinal is not None}
        version_purged = 0
        for index, paragraph in enumerate(paragraphs):
            if not isinstance(paragraph, dict):
                continue
            derived = (
                paragraph.get("provenance") in AUTO_DERIVED_PROVENANCE
                or index in linked_ordinals
            )
            if derived and paragraph.get("text") != TOMBSTONE_TEXT:
                paragraph["text"] = TOMBSTONE_TEXT
                paragraph["redacted"] = True
                paragraph["redaction_reason"] = reason
                paragraph["redacted_at"] = _iso(now)
                version_purged += 1
        if version_purged:
            content["paragraphs"] = paragraphs
            content["derived_cleanup"] = {
                "cleaned_at": _iso(now),
                "reason": reason,
                "paragraphs_purged": version_purged,
                "original_content_sha256": version.content_sha256,
            }
            # 重新赋值以触发 JSON 变更跟踪（不可变版本的唯一特许 UPDATE）。
            version.content_json = content
        for link in link_rows:
            await db.delete(link)
            removed_links += 1
        purged_paragraphs += version_purged
        per_version.append(
            {
                "version": int(version.version),
                "paragraphs_purged": version_purged,
                "links_removed": len(link_rows),
            }
        )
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
            "links_removed": removed_links,
            "versions": per_version,
        }
    )
    writing.derived_cleanup_detail = detail
    return {
        "paragraphs_purged": purged_paragraphs,
        "links_removed": removed_links,
        "versions": per_version,
    }


def _has_user_authored_content(versions: Sequence[PersonalWritingVersion]) -> bool:
    """是否存在用户手改/定稿：manual final 或 v1 之后的人工提纲版本。"""
    for version in versions:
        if version.kind == "final" and version.variant == "manual":
            return True
        if version.kind == "outline" and int(version.version) > 1:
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
    try:
        if _has_user_authored_content(versions):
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
        else:
            await _purge_auto_derived(db, writing, versions, reason=invalid_reason)
        await db.flush()
        if commit:
            await db.commit()
    except Exception as exc:  # noqa: BLE001 - 清理失败必须落状态而非静默留存
        logger.warning(
            "writing.derived_cleanup_failed writing_id=%s error=%s",
            writing.id,
            type(exc).__name__,
        )
        # 不得贸然 rollback：本函数可能运行在来源删除的外层事务中，回滚会撤销删除。
        # 先尝试在当前事务登记 failed；若事务已被数据库中止，再回滚并由读取脱敏兜底。
        try:
            writing.derived_cleanup_status = "failed"
            writing.derived_cleanup_attempts = int(writing.derived_cleanup_attempts or 0) + 1
            writing.derived_cleanup_last_error = str(exc)[:120]
            await db.flush()
            if commit:
                await db.commit()
        except Exception:  # noqa: BLE001
            await db.rollback()
    return writing


async def handle_snapshots_invalidated(
    db: Any,
    *,
    user_id: str,
    snapshot_ids: Sequence[str],
    reason: str,
) -> int:
    """删除/撤回事务内挂钩：对绑定这些快照的全部写作执行派生清理收敛（best-effort）。"""
    if not snapshot_ids:
        return 0
    writings = list(
        (
            await db.execute(
                select(PersonalWriting).where(
                    PersonalWriting.user_id == str(user_id),
                    PersonalWriting.space_key == SPACE_KEY,
                    PersonalWriting.source_snapshot_id.in_([str(s) for s in snapshot_ids]),
                )
            )
        )
        .scalars()
        .all()
    )
    handled = 0
    for writing in writings:
        try:
            await reconcile_derived_cleanup(
                db, writing, reason=reason, commit=False
            )
            handled += 1
        except Exception as exc:  # noqa: BLE001 - 不阻断来源删除主事务
            logger.warning(
                "writing.invalidation_hook_failed writing_id=%s error=%s",
                writing.id,
                type(exc).__name__,
            )
    return handled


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
    if decision == "purge_auto":
        summary = await _purge_auto_derived(
            db, writing, versions, reason=validity.get("invalid_reason") or "user_decision"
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
    paragraphs, links, redacted = _apply_read_redaction(
        paragraphs, links, validity, preserved=preserved
    )
    version_dict = _version_dict(row)
    version_dict["paragraphs"] = paragraphs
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
) -> Dict[int, int]:
    """P1-3：在落库前判定每段来源属性，并给出可继承证据的 新序号→父序号 计划。

    - 沿用同一 paragraph_id（或显式 derived_from）且文案未变：视为同一段落，可继承证据；
      rename/reorder 保留 ID 仍属同段。
    - 同 ID 但文案改变（事实被修改）：不继承原文 evidence，标记“由原文改写，待核对”；
      用户显式 user_stated 时标记为本人陈述。
    - 无匹配：用户手写段落。
    同时拒绝版本内重复 ID 与相互矛盾的衍生关系（重复 ID 已在规范化阶段拦截）。
    """
    if parent is None:
        return {}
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
    inherit_plan: Dict[int, int] = {}
    for new_index, paragraph in enumerate(paragraphs):
        if paragraph.get("user_stated") is True:
            paragraph["provenance"] = PROV_USER_STATED
            paragraph.pop("review", None)
            continue
        matched_ordinal: Optional[int] = None
        pid = paragraph.get("paragraph_id")
        if pid and pid in pid_to_ordinal:
            matched_ordinal = pid_to_ordinal[pid]
        else:
            derived = paragraph.get("derived_from_paragraph_id")
            if derived and derived in pid_to_ordinal:
                matched_ordinal = pid_to_ordinal[derived]
        if matched_ordinal is None:
            paragraph["provenance"] = PROV_USER
            continue
        parent_paragraph = parent_paragraphs[matched_ordinal]
        parent_text = parent_paragraph.get("text", "") if isinstance(parent_paragraph, dict) else ""
        if paragraph.get("text") == parent_text:
            # 同一段落（允许 rename/reorder）：保留来源属性并继承证据链接。
            inherited_provenance = (
                parent_paragraph.get("provenance") if isinstance(parent_paragraph, dict) else None
            )
            paragraph["provenance"] = inherited_provenance or PROV_USER
            inherit_plan[new_index] = matched_ordinal
        else:
            # 事实文案已改变：来源可访问不证明新陈述正确，必须降级为待核对，不复制 evidence。
            paragraph["provenance"] = PROV_REWRITTEN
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
    parent: PersonalWritingVersion,
    new_version: PersonalWritingVersion,
    inherit_plan: Dict[int, int],
    origin: str,
) -> None:
    if not inherit_plan:
        return
    parent_links = list(
        (
            await db.execute(
                select(PersonalSourceLink).where(
                    PersonalSourceLink.target_type == "writing_version",
                    PersonalSourceLink.target_id == parent.id,
                )
            )
        )
        .scalars()
        .all()
    )
    links_by_ordinal: Dict[Optional[int], List[PersonalSourceLink]] = {}
    for link in parent_links:
        links_by_ordinal.setdefault(link.target_ordinal, []).append(link)

    for new_index, matched_ordinal in inherit_plan.items():
        for old_link in links_by_ordinal.get(matched_ordinal, []):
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


async def _add_outline_source_links(
    db: Any,
    *,
    version: PersonalWritingVersion,
    refs_by_ordinal: Dict[int, Dict[str, Any]],
) -> None:
    for ordinal, ref in refs_by_ordinal.items():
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
                snapshot_id=version.source_snapshot_id,
                relation="evidence",
                origin="rule",
                batch_id=None,
                created_at=_now(),
            )
        )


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
    outline_refs: Optional[Dict[int, Dict[str, Any]]] = None,
    operation: Optional[str] = None,
    idem_target_version: Optional[int] = None,
) -> PersonalWritingVersion:
    now = _now()
    next_version = int(writing.current_version or 0) + 1
    _fill_paragraph_ids(paragraphs, writing.id, next_version)
    inherit_plan: Dict[int, int] = {}
    if inherit_links and parent is not None:
        # 必须在构造 content_json/flush 前完成段落属性判定，JSON 列才能持久化 provenance。
        inherit_plan = _classify_paragraph_lineage(parent, paragraphs)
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
    if inherit_links and parent is not None:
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
        title = item.get("title") or "未命名素材"
        paragraphs.append(
            {
                "paragraph_id": str(uuid.uuid4()),
                "role": "heading",
                "text": f"素材：{title}",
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


async def list_writings(
    db: Any,
    *,
    user_id: str,
    cursor: Optional[str] = None,
    limit: int = 20,
    status: Optional[str] = None,
) -> Dict[str, Any]:
    if limit < 1 or limit > 100:
        raise PersonalWritingError(400, "invalid_limit", "limit 需在 1–100 之间")
    if status is not None and status not in _ACTIVE_STATUSES:
        raise PersonalWritingError(400, "invalid_status", "status 过滤值非法")
    stmt = select(PersonalWriting).where(
        PersonalWriting.user_id == str(user_id),
        PersonalWriting.space_key == SPACE_KEY,
        PersonalWriting.status.in_(_ACTIVE_STATUSES),
    )
    if status:
        stmt = stmt.where(PersonalWriting.status == status)
    stmt = stmt.order_by(PersonalWriting.updated_at.desc(), PersonalWriting.id.desc())
    rows = list((await db.execute(stmt)).scalars().all())

    start = 0
    if cursor:
        try:
            start = int(cursor)
            if start < 0:
                raise ValueError
        except (TypeError, ValueError):
            raise PersonalWritingError(400, "invalid_cursor", "cursor 非法") from None
    page = rows[start : start + limit]
    next_cursor = str(start + limit) if start + limit < len(rows) else None
    items = []
    for row in page:
        outline = await _latest_outline(db, row)
        confirmation = await _latest_confirmation(db, row.id)
        items.append(
            {
                **_writing_dict(row),
                "latest_outline_version": int(outline.version) if outline else None,
                "has_confirmation": confirmation is not None,
            }
        )
    return {"items": items, "next_cursor": next_cursor}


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
    current_detail = None
    if current is not None:
        view = await _build_version_view(db, writing, current, validity=validity)
        current_detail = view["version"]
    return {
        "writing": _writing_dict(writing),
        "current_version": int(writing.current_version),
        "current_version_detail": current_detail,
        "versions_summary": [_version_summary(v) for v in versions],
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
    # source-map 同样封住失效来源引文（即使来源笔记仍存在）。
    _paragraphs, links, _changed = _apply_read_redaction(
        _paragraphs_of(row), links, validity, preserved=preserved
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
        await _guard_replay_visibility(db, writing)
        view = await _build_version_view(db, writing, existing)
        return WritingResult(200, {"version": view["version"], "replay": True}, replay=True)

    if int(expected) != int(writing.current_version or 0):
        raise PersonalWritingError(
            409,
            "version_conflict",
            "写作已被其他保存更新，请刷新后合并本地编辑",
            {"current_version": int(writing.current_version or 0)},
        )

    parent: Optional[PersonalWritingVersion] = None
    parent_id = payload.get("parent_version_id")
    if parent_id:
        parent = await _load_version(db, writing, version_id=parent_id)
    else:
        parent = await _latest_version(db, writing)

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
        await _guard_replay_visibility(db, writing)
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
        await _guard_replay_visibility(db, writing)
        view = await _build_version_view(db, writing, existing)
        return WritingResult(200, {"version": view["version"], "replay": True}, replay=True)

    if int(expected) != int(writing.current_version or 0):
        raise PersonalWritingError(
            409,
            "version_conflict",
            "版本已被其他保存更新，当前编辑草稿已保留，请刷新后合并",
            {"current_version": int(writing.current_version or 0)},
        )

    parent: Optional[PersonalWritingVersion] = None
    parent_id = payload.get("parent_version_id")
    if parent_id:
        parent = await _load_version(db, writing, version_id=parent_id)
    else:
        parent = await _latest_version(db, writing)

    paragraphs = _normalize_paragraphs(payload.get("paragraphs"))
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
    }
    unknown = sorted(set(payload) - allowed)
    if unknown:
        raise PersonalWritingError(400, "invalid_request", f"不支持的字段：{', '.join(unknown)}")
    request_id = _require_request_id(payload)
    digest = _request_digest(payload)

    # P1-2：先核对作品归属与目标参数，再查重；跨作品/跨提纲复用键返回 409。
    writing = await _load_writing(db, user_id=user_id, writing_id=writing_id)

    snapshot_id = payload.get("snapshot_id")
    outline_version_id = payload.get("outline_version_id")
    outline_sha256 = _require_hex64(payload.get("outline_sha256"), "outline_sha256")
    if not isinstance(snapshot_id, str) or not snapshot_id.strip():
        raise PersonalWritingError(400, "snapshot_required", "生成必须绑定 snapshot_id")
    if not isinstance(outline_version_id, str) or not outline_version_id.strip():
        raise PersonalWritingError(400, "outline_version_required", "生成必须绑定 outline_version_id")
    snapshot_id = snapshot_id.strip()
    outline_version_id = outline_version_id.strip()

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
        await _replay_batch(db, existing_batch)

    variants = payload.get("variants") or ["original_voice", "literary_prose"]
    if not isinstance(variants, list) or not variants or any(v not in _VARIANTS for v in variants):
        raise PersonalWritingError(
            400, "invalid_variants", "variants 仅支持 original_voice / literary_prose"
        )
    model_route = payload.get("model_route")
    if model_route not in _ALLOWED_MODEL_ROUTES:
        # 外部/未知路由显式拒绝，不静默降级到外部模型。
        raise PersonalWritingError(
            400,
            "external_provider_not_allowed",
            "当前仅允许受控本地路由；外部模型路由未开放",
        )

    # 1) 快照有效性统一重算（失效同时落标记）。
    snapshot_result = await mem.get_snapshot(db, user_id=user_id, snapshot_id=snapshot_id)
    validity = snapshot_result.body.get("validity", {})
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

    # 4) 模型本轮未开放：持久化 failed 批次用于幂等重放，不落任何版本/草稿。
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


async def get_batch(
    db: Any, *, user_id: str, writing_id: str, batch_id: str
) -> Dict[str, Any]:
    writing = await _load_writing(db, user_id=user_id, writing_id=writing_id)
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
    versions = list(
        (
            await db.execute(
                select(PersonalWritingVersion)
                .where(PersonalWritingVersion.generation_batch_id == batch.id)
                .order_by(PersonalWritingVersion.version.asc())
            )
        )
        .scalars()
        .all()
    )
    return {"batch": _batch_dict(batch), "versions_summary": [_version_summary(v) for v in versions]}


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
) -> str:
    title = (version.content_json or {}).get("title") or writing.title or "未命名文章"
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
                f"[{link['source_char_start']}:{link['source_char_end']}]"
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
    slug = _slugify((row.content_json or {}).get("title") or writing.title)
    if fmt == "json":
        payload = {
            "exported_at": _iso(_now()),
            "format": "json",
            "writing": _writing_dict(writing),
            "version": view["version"],
            "content": {"title": (row.content_json or {}).get("title"), "paragraphs": paragraphs},
            "source_links": links,
            "source_availability": view["source_availability"],
            "redacted": view["redacted"],
            "warning": view["warning"],
            "privacy": "来源失效项仅保留不可用标记与墓碑占位，不包含已删除/撤回原文；显式保留的独立稿带警示。",
        }
        content = json.dumps(payload, ensure_ascii=False, indent=2)
        return content, "application/json; charset=utf-8", f"zhilan-writing-{slug}-v{row.version}.json"

    markdown = _render_markdown(writing, row, paragraphs, links, warning=view["warning"])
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
        exported_versions = []
        for version in versions:
            links = await _resolved_links_for_version(db, version)
            paragraphs, links, _changed = _apply_read_redaction(
                _paragraphs_of(version), links, validity, preserved=preserved
            )
            version_dict = _version_dict(version)
            version_dict["paragraphs"] = paragraphs
            version_dict["source_links"] = links
            exported_versions.append(version_dict)
        result.append(
            {
                "writing": _writing_dict(writing),
                "versions": exported_versions,
                "confirmations": [_confirmation_dict(c) for c in confirmations],
                "generation_batches": [_batch_dict(b) for b in batches],
            }
        )
    return {
        "boundary": (
            "仅导出本人写作对象、不可变版本、提纲确认与批次元数据；来源失效时自动摘录以墓碑占位、"
            "引文清空，不含已删/撤回来源原文；显式保留的独立稿带警示。"
        ),
        "writings": result,
    }
