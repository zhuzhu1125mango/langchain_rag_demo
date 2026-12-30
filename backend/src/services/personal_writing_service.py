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
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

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

SPACE_KEY = "personal"
MAX_PARAGRAPHS = 200
MAX_TITLE_LEN = 200
_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_PARAGRAPH_ID_NAMESPACE = uuid.UUID("7c2f9a41-3b6e-4d8a-9f21-6e0c5b7a1d93")
_ACTIVE_STATUSES = {"draft", "ready", "archived"}
_ROLES = {"heading", "paragraph", "quote"}
_VARIANTS = {"original_voice", "literary_prose"}
_ALLOWED_MODEL_ROUTES = {None, "", "default", "local"}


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
        paragraphs.append(normalized)
    return paragraphs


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
    return {
        "id": row.id,
        "user_id": row.user_id,
        "space_key": row.space_key,
        "title": row.title,
        "status": row.status,
        "current_version": int(row.current_version or 0),
        "source_snapshot_id": row.source_snapshot_id,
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
    db: Any, writing: PersonalWriting
) -> tuple[Optional[Any], Dict[str, Any]]:
    if not writing.source_snapshot_id:
        return None, {"valid": False, "invalid_items": [], "reason": "snapshot_missing"}
    snapshot = await mem._load_snapshot_row(
        db, user_id=writing.user_id, snapshot_id=writing.source_snapshot_id
    )
    if snapshot is None:
        return None, {"valid": False, "invalid_items": [], "reason": "snapshot_missing"}
    validity, _items = await mem._resolve_snapshot_content(db, snapshot)
    return snapshot, validity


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
# 版本写入与来源继承
# ---------------------------------------------------------------------------


async def _inherit_source_links(
    db: Any,
    *,
    parent: PersonalWritingVersion,
    new_version: PersonalWritingVersion,
    paragraphs: List[Dict[str, Any]],
    origin: str,
) -> None:
    parent_content = parent.content_json or {}
    parent_paragraphs = (
        parent_content.get("paragraphs", []) if isinstance(parent_content, dict) else []
    )
    pid_to_ordinal = {
        p.get("paragraph_id"): index for index, p in enumerate(parent_paragraphs) if p.get("paragraph_id")
    }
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

    for new_index, paragraph in enumerate(paragraphs):
        matched_ordinal: Optional[int] = None
        pid = paragraph.get("paragraph_id")
        if pid and pid in pid_to_ordinal:
            matched_ordinal = pid_to_ordinal[pid]
        else:
            derived = paragraph.get("derived_from_paragraph_id")
            if derived and derived in pid_to_ordinal:
                matched_ordinal = pid_to_ordinal[derived]
        if matched_ordinal is None:
            continue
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
) -> PersonalWritingVersion:
    now = _now()
    next_version = int(writing.current_version or 0) + 1
    _fill_paragraph_ids(paragraphs, writing.id, next_version)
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
        created_at=now,
    )
    db.add(row)
    await db.flush()
    if outline_refs:
        await _add_outline_source_links(db, version=row, refs_by_ordinal=outline_refs)
    if inherit_links and parent is not None:
        await _inherit_source_links(
            db,
            parent=parent,
            new_version=row,
            paragraphs=paragraphs,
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
            {"paragraph_id": str(uuid.uuid4()), "role": "heading", "text": f"素材：{title}"}
        )
        for source_paragraph in item.get("paragraphs", []):
            ordinal = len(paragraphs)
            paragraphs.append(
                {
                    "paragraph_id": source_paragraph.get("paragraph_id") or str(uuid.uuid4()),
                    "role": "paragraph",
                    "text": source_paragraph.get("quote", ""),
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
    existing_version = (
        await db.execute(
            select(PersonalWritingVersion).where(
                PersonalWritingVersion.user_id == str(user_id),
                PersonalWritingVersion.client_request_id == request_id,
            )
        )
    ).scalars().first()
    if existing_version is not None:
        if existing_version.request_digest != digest:
            raise PersonalWritingError(
                409, "idempotency_conflict", "同一 client_request_id 的请求内容不一致"
            )
        writing = await _load_writing(db, user_id=user_id, writing_id=existing_version.writing_id)
        return WritingResult(
            200,
            {
                "writing": _writing_dict(writing),
                "version": _version_dict(existing_version),
                "outline": _version_dict(existing_version),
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
        if replay.request_digest != digest:
            raise PersonalWritingError(
                409, "idempotency_conflict", "同一 client_request_id 的请求内容不一致"
            )
        writing = await _load_writing(db, user_id=user_id, writing_id=replay.writing_id)
        return WritingResult(
            200,
            {
                "writing": _writing_dict(writing),
                "version": _version_dict(replay),
                "outline": _version_dict(replay),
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
    snapshot, validity = await _snapshot_state(db, writing)
    matched, reasons = _confirmation_match(confirmation, outline, snapshot, validity)
    return {
        "writing": _writing_dict(writing),
        "current_version": int(writing.current_version),
        "current_version_detail": _version_dict(current) if current else None,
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
    links = await _resolved_links_for_version(db, row)
    available = sum(1 for link in links if link["available"])
    return {
        "version": _version_dict(row),
        "paragraphs": (row.content_json or {}).get("paragraphs", []),
        "source_links": links,
        "source_availability": {
            "total": len(links),
            "available": available,
            "unavailable": len(links) - available,
        },
    }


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
    links = await _resolved_links_for_version(db, row)
    by_ordinal: Dict[int, List[Dict[str, Any]]] = {}
    for link in links:
        ordinal = link["paragraph_index"]
        by_ordinal.setdefault(ordinal if ordinal is not None else -1, []).append(link)
    paragraphs = (row.content_json or {}).get("paragraphs", [])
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

    existing = (
        await db.execute(
            select(PersonalWritingVersion).where(
                PersonalWritingVersion.user_id == str(user_id),
                PersonalWritingVersion.client_request_id == request_id,
            )
        )
    ).scalars().first()
    if existing is not None:
        if existing.request_digest != digest:
            raise PersonalWritingError(409, "idempotency_conflict", "同一 client_request_id 的请求内容不一致")
        return WritingResult(200, {"version": _version_dict(existing), "replay": True}, replay=True)

    writing = await _load_writing(db, user_id=user_id, writing_id=writing_id, lock=True)
    expected = payload.get("expected_version")
    if expected is not None:
        if not isinstance(expected, int) or isinstance(expected, bool):
            raise PersonalWritingError(400, "invalid_expected_version", "expected_version 必须是整数")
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
        return WritingResult(200, {"version": _version_dict(replay), "replay": True}, replay=True)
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

    existing = (
        await db.execute(
            select(PersonalOutlineConfirmation).where(
                PersonalOutlineConfirmation.user_id == str(user_id),
                PersonalOutlineConfirmation.client_request_id == request_id,
            )
        )
    ).scalars().first()
    if existing is not None:
        if existing.request_digest != digest:
            raise PersonalWritingError(409, "idempotency_conflict", "同一 client_request_id 的请求内容不一致")
        return WritingResult(
            200, {"confirmation": _confirmation_dict(existing), "replay": True}, replay=True
        )

    writing = await _load_writing(db, user_id=user_id, writing_id=writing_id, lock=True)
    outline = await _load_version(db, writing, version=version)
    if outline.kind != "outline":
        raise PersonalWritingError(400, "outline_version_required", "只能确认提纲版本")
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

    existing = (
        await db.execute(
            select(PersonalWritingVersion).where(
                PersonalWritingVersion.user_id == str(user_id),
                PersonalWritingVersion.client_request_id == request_id,
            )
        )
    ).scalars().first()
    if existing is not None:
        if existing.request_digest != digest:
            raise PersonalWritingError(409, "idempotency_conflict", "同一 client_request_id 的请求内容不一致")
        return WritingResult(200, {"version": _version_dict(existing), "replay": True}, replay=True)

    writing = await _load_writing(db, user_id=user_id, writing_id=writing_id, lock=True)
    expected = payload.get("expected_version")
    if not isinstance(expected, int) or isinstance(expected, bool):
        raise PersonalWritingError(400, "expected_version_required", "保存必须携带 expected_version 乐观锁版本号")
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
        return WritingResult(200, {"version": _version_dict(replay), "replay": True}, replay=True)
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

    existing_batch = (
        await db.execute(
            select(PersonalWritingGenerationBatch).where(
                PersonalWritingGenerationBatch.user_id == str(user_id),
                PersonalWritingGenerationBatch.client_request_id == request_id,
            )
        )
    ).scalars().first()
    if existing_batch is not None:
        if existing_batch.request_digest != digest:
            raise PersonalWritingError(409, "idempotency_conflict", "同一 client_request_id 的请求内容不一致")
        await _replay_batch(db, existing_batch)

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
) -> str:
    title = (version.content_json or {}).get("title") or writing.title or "未命名文章"
    lines = [f"# {title}", ""]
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

    paragraphs = (row.content_json or {}).get("paragraphs", [])
    links = await _resolved_links_for_version(db, row)
    slug = _slugify((row.content_json or {}).get("title") or writing.title)
    if fmt == "json":
        payload = {
            "exported_at": _iso(_now()),
            "format": "json",
            "writing": _writing_dict(writing),
            "version": _version_dict(row),
            "content": {"title": (row.content_json or {}).get("title"), "paragraphs": paragraphs},
            "source_links": links,
            "source_availability": {
                "total": len(links),
                "available": sum(1 for link in links if link["available"]),
                "unavailable": sum(1 for link in links if not link["available"]),
            },
            "privacy": "来源失效项仅保留不可用标记，不包含已删除/撤回原文。",
        }
        content = json.dumps(payload, ensure_ascii=False, indent=2)
        return content, "application/json; charset=utf-8", f"zhilan-writing-{slug}-v{row.version}.json"

    markdown = _render_markdown(writing, row, paragraphs, links)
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
        result.append(
            {
                "writing": _writing_dict(writing),
                "versions": [_version_dict(v) for v in versions],
                "confirmations": [_confirmation_dict(c) for c in confirmations],
                "generation_batches": [_batch_dict(b) for b in batches],
            }
        )
    return {
        "boundary": "仅导出本人写作对象、不可变版本、提纲确认与批次元数据；来源引文按当前权限解析，不含已删来源正文。",
        "writings": result,
    }
