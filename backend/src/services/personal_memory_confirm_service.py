"""P2a-02 候选事实 / 本人确认 / 纠正 / 拒绝 / 暂停 / 撤回 / 过期替代 / 历史时点查询。

关键口径（与执行计划 §3.2、复核报告 §3 对齐）：

1. 候选永远是 ``candidate``，必须至少有一条指向有效来源修订范围的
   ``personal_source_links(relation='candidate_from')``，绝不直接进入生成输入；
2. 只有本人显式确认才创建 ``personal_memory_items`` 与 v1 版本；
3. 纠正只追加不可变版本，旧版本保留；撤回/拒绝/暂停/过期/被替代均不可用于生成；
4. 来源有效性在每次确认、恢复与生成查询时**按当前数据库状态实时判定**
   （笔记活动状态、修订存在、字符范围/哈希、快照失效标记），不依赖是否先读过
   某个详情接口，保证删除/失效顺序不同结果一致；
5. ``event_time`` / ``valid_from`` / ``valid_to`` / ``confirmed_at`` 分开保存；
   时点查询按查询时刻选择当时已创建且有效期覆盖该时刻的版本，不返回未来版本；
6. 不记录陈述正文到日志/幂等表/错误信息；所有响应只含本人数据。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.models import User
from src.models.personal_memory import (
    PersonalMaterialSnapshot,
    PersonalMaterialSnapshotItem,
    PersonalMaterialSnapshotParagraph,
    PersonalSourceLink,
)
from src.models.personal_memory_confirmation import (
    CANDIDATE_TYPES,
    PersonalMemoryCandidate,
    PersonalMemoryIdempotency,
    PersonalMemoryItem,
    PersonalMemoryItemVersion,
    PersonalMemoryStatusTransition,
)
from src.models.personal_note import PersonalNote, PersonalNoteRevision
from src.services.personal_memory_service import (
    SPACE_KEY,
    MemoryResult,
    PersonalMemoryError,
    ensure_snapshot_usable,
    quote_hash,
    resolve_snapshot_view,
)

# 允许把快照段落作为记忆候选证据的用途；selection_export 仅用于导出，不得充当证据。
_EVIDENCE_SNAPSHOT_PURPOSES = {"writing", "memory_extraction"}

MAX_STATEMENT_LEN = 4000
MAX_LINKS = 20
MAX_REQUEST_ID_LEN = 64
_PAGE_DEFAULT_LIMIT = 20
_PAGE_MAX_LIMIT = 100

_CANDIDATE_CREATE_KEYS = {
    "client_request_id",
    "candidate_type",
    "statement",
    "event_time",
    "valid_from",
    "valid_to",
    "source_links",
    "source_snapshot_id",
    "extraction_batch_id",
}
_CONFIRM_KEYS = {"client_request_id", "expected_status", "corrections"}
_REJECT_KEYS = {"client_request_id", "reason_code"}
_ITEM_PATCH_KEYS = {
    "client_request_id",
    "expected_version",
    "statement",
    "event_time",
    "valid_from",
    "valid_to",
    "status",
}
_VERSION_TIME_KEYS = {"statement", "event_time", "valid_from", "valid_to"}


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    return _as_utc(value).isoformat()


def _parse_dt(value: Any, field: str, *, allow_empty: bool = False) -> Optional[datetime]:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        if allow_empty and value == "":
            return None
        raise PersonalMemoryError(400, "invalid_datetime", f"{field} 必须是 ISO 8601 时间字符串")
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise PersonalMemoryError(400, "invalid_datetime", f"{field} 时间格式非法") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _require_request_id(payload: Dict[str, Any]) -> str:
    value = payload.get("client_request_id")
    if not isinstance(value, str) or not value.strip():
        raise PersonalMemoryError(400, "client_request_id_required", "client_request_id 必填")
    value = value.strip()
    if len(value) > MAX_REQUEST_ID_LEN or any(c.isspace() for c in value):
        raise PersonalMemoryError(400, "invalid_client_request_id", "client_request_id 非法")
    return value


def _digest(operation: str, target_id: Optional[str], payload: Any) -> str:
    canonical = json.dumps(
        {"op": operation, "target": target_id, "payload": payload},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _clean_statement(value: Any, *, required: bool = True) -> Optional[str]:
    if value is None:
        if required:
            raise PersonalMemoryError(400, "statement_required", "statement 不能为空")
        return None
    if not isinstance(value, str):
        raise PersonalMemoryError(400, "invalid_statement", "statement 必须是字符串")
    text = value.strip()
    if not text:
        raise PersonalMemoryError(400, "statement_required", "statement 不能为空")
    if len(text) > MAX_STATEMENT_LEN:
        raise PersonalMemoryError(400, "statement_too_long", "statement 长度超出限制")
    return text


def _validate_window(event_time: Any, valid_from: Any, valid_to: Any) -> None:
    if valid_from is not None and valid_to is not None and valid_from > valid_to:
        raise PersonalMemoryError(400, "invalid_validity_window", "valid_from 不能晚于 valid_to")


def _parse_positive_int(value: Any, field: str, *, required: bool = True) -> Optional[int]:
    if value is None:
        if required:
            raise PersonalMemoryError(400, "expected_version_required", f"{field} 必填")
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise PersonalMemoryError(400, "invalid_expected_version", f"{field} 必须是正整数")
    return value


async def _lock_active_user(db: Any, user_id: str) -> None:
    """写操作入口的账号生命周期屏障（P0-2）。

    与 ``account_service.delete_user_account`` 对 users 行的 ``FOR UPDATE``
    锁互斥：注销事务提交前，迟到的 confirm/PATCH/withdraw 阻塞；注销提交后，
    本查询查无此行并抛 404，保证注销完成后不能重新写入任何记忆数据。
    SQLite 不支持行锁时退化为“存在性检查”，注销提交后的顺序写同样被拒绝。
    """
    try:
        uid = uuid.UUID(str(user_id))
    except (ValueError, TypeError):
        raise PersonalMemoryError(404, "account_not_found", "账号不存在或已注销") from None
    row = (
        await db.execute(select(User.id).where(User.id == uid).with_for_update())
    ).first()
    if row is None:
        raise PersonalMemoryError(404, "account_not_found", "账号不存在或已注销")


# ---------------------------------------------------------------------------
# 来源实时有效性（权威判定，不依赖读取顺序）
# ---------------------------------------------------------------------------


def _parse_link_reference(link: Any) -> Dict[str, Any]:
    if not isinstance(link, dict):
        raise PersonalMemoryError(400, "invalid_reference", "source_links 每项必须是对象")
    note_id = link.get("note_id")
    version = link.get("note_version")
    start = link.get("char_start")
    end = link.get("char_end")
    expected_hash = link.get("quote_hash")
    if not isinstance(note_id, str) or not note_id.strip():
        raise PersonalMemoryError(400, "invalid_reference", "来源 note_id 非法")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise PersonalMemoryError(400, "invalid_reference", "来源 note_version 必须是正整数")
    if isinstance(start, bool) or not isinstance(start, int):
        raise PersonalMemoryError(400, "invalid_reference", "来源 char_start 非法")
    if isinstance(end, bool) or not isinstance(end, int):
        raise PersonalMemoryError(400, "invalid_reference", "来源 char_end 非法")
    if not isinstance(expected_hash, str) or len(expected_hash.strip()) != 64:
        raise PersonalMemoryError(400, "invalid_reference", "来源 quote_hash 非法")
    snapshot_id = link.get("snapshot_id")
    if snapshot_id is not None and (not isinstance(snapshot_id, str) or not snapshot_id.strip()):
        raise PersonalMemoryError(400, "invalid_reference", "来源 snapshot_id 非法")
    return {
        "note_id": note_id.strip(),
        "note_version": version,
        "char_start": start,
        "char_end": end,
        "quote_hash": expected_hash.strip().lower(),
        "snapshot_id": snapshot_id.strip() if isinstance(snapshot_id, str) else None,
    }


async def _source_state(db: Any, user_id: str, link: Dict[str, Any]) -> Dict[str, Any]:
    """按当前数据库状态解析一条来源引用；任何缺失/他人/删除都统一为不可用。"""
    note = (
        await db.execute(
            select(PersonalNote).where(
                PersonalNote.id == link["note_id"],
                PersonalNote.user_id == str(user_id),
                PersonalNote.space_key == SPACE_KEY,
            )
        )
    ).scalars().first()
    if note is None:
        return {"available": False, "reason": "source_not_found"}
    if note.delete_state != "active":
        return {"available": False, "reason": "source_deleted"}
    revision = (
        await db.execute(
            select(PersonalNoteRevision).where(
                PersonalNoteRevision.note_id == note.id,
                PersonalNoteRevision.user_id == str(user_id),
                PersonalNoteRevision.version == link["note_version"],
            )
        )
    ).scalars().first()
    if revision is None:
        return {"available": False, "reason": "source_revision_missing"}
    body = revision.body or ""
    start, end = link["char_start"], link["char_end"]
    if start < 0 or end <= start or end > len(body):
        return {"available": False, "reason": "invalid_range"}
    excerpt = body[start:end]
    if quote_hash(excerpt) != link["quote_hash"]:
        return {"available": False, "reason": "source_version_mismatch"}
    snapshot_id = link.get("snapshot_id")
    if snapshot_id:
        snapshot = (
            await db.execute(
                select(PersonalMaterialSnapshot).where(
                    PersonalMaterialSnapshot.id == snapshot_id,
                    PersonalMaterialSnapshot.user_id == str(user_id),
                    PersonalMaterialSnapshot.space_key == SPACE_KEY,
                )
            )
        ).scalars().first()
        if snapshot is None:
            return {"available": False, "reason": "source_snapshot_not_found"}
        # A1b 统一失效权威判定：动态发现失效（笔记删除/修订/范围/哈希/快照标记）
        # 与惰性落标记共用同一解析口径；只读路径 persist=False，不在这里写库。
        validity, _items = await resolve_snapshot_view(db, snapshot, persist=False)
        if not validity.get("valid"):
            return {
                "available": False,
                "reason": validity.get("invalid_reason") or "snapshot_invalidated",
                "invalid_reason": snapshot.invalid_reason or validity.get("invalid_reason"),
            }
        membership_reason = await _snapshot_membership_reason(db, user_id, link, snapshot)
        if membership_reason is not None:
            return {"available": False, "reason": membership_reason}
    return {"available": True, "reason": None}


async def _snapshot_membership_reason(
    db: Any, user_id: str, link: Dict[str, Any], snapshot: PersonalMaterialSnapshot
) -> Optional[str]:
    """P1-1：证明该段落确实属于该快照（笔记/版本/段落或合法子范围）。

    仅校验快照归属与 purpose 不够：顶层 snapshot_id 与每条 link 身份一致由
    调用方保证；这里再核对快照素材项与段落范围，拒绝“快照 A 只选 A 笔记，
    却引用 B 笔记有效段落”的越权证据。
    """
    if snapshot.purpose not in _EVIDENCE_SNAPSHOT_PURPOSES:
        return "snapshot_purpose_not_allowed"
    item = (
        await db.execute(
            select(PersonalMaterialSnapshotItem).where(
                PersonalMaterialSnapshotItem.snapshot_id == snapshot.id,
                PersonalMaterialSnapshotItem.user_id == str(user_id),
                PersonalMaterialSnapshotItem.note_id == link["note_id"],
                PersonalMaterialSnapshotItem.note_version == link["note_version"],
            )
        )
    ).scalars().first()
    if item is None:
        return "snapshot_membership_denied"
    paragraphs = list(
        (
            await db.execute(
                select(PersonalMaterialSnapshotParagraph).where(
                    PersonalMaterialSnapshotParagraph.snapshot_item_id == item.id
                )
            )
        )
        .scalars()
        .all()
    )
    start, end = link["char_start"], link["char_end"]
    contained = any(
        int(p.char_start) <= start and end <= int(p.char_end) for p in paragraphs
    )
    if not contained:
        return "snapshot_membership_denied"
    return None


async def _require_valid_source(db: Any, user_id: str, link: Dict[str, Any]) -> None:
    state = await _source_state(db, user_id, link)
    if not state["available"]:
        reason = state["reason"]
        if reason in {"source_not_found", "source_snapshot_not_found"}:
            raise PersonalMemoryError(404, "source_not_found", "来源不存在、不属于本人或已失效")
        raise PersonalMemoryError(
            409,
            "source_invalidated",
            "来源已删除、修订变化、范围失配、快照成员资格不符或快照失效，不能用于确认",
            {"reason": reason},
        )
    # 写路径再走 A1b 权威生成前复核（含惰性失效落标记），不得被只读判定绕过。
    if link.get("snapshot_id"):
        await ensure_snapshot_usable(db, user_id=str(user_id), snapshot_id=link["snapshot_id"])


async def _load_snapshot_owned(
    db: Any, user_id: str, snapshot_id: Optional[str]
) -> Optional[PersonalMaterialSnapshot]:
    if not snapshot_id:
        return None
    return (
        await db.execute(
            select(PersonalMaterialSnapshot).where(
                PersonalMaterialSnapshot.id == snapshot_id,
                PersonalMaterialSnapshot.user_id == str(user_id),
                PersonalMaterialSnapshot.space_key == SPACE_KEY,
            )
        )
    ).scalars().first()


def _link_to_payload(row: PersonalSourceLink) -> Dict[str, Any]:
    return {
        "note_id": row.source_note_id,
        "note_version": int(row.source_note_version),
        "char_start": int(row.source_char_start),
        "char_end": int(row.source_char_end),
        "quote_hash": row.quote_hash,
        "snapshot_id": row.snapshot_id,
    }


async def _candidate_source_states(
    db: Any, user_id: str, candidate: PersonalMemoryCandidate
) -> Tuple[bool, List[str], List[Dict[str, Any]]]:
    rows = list(
        (
            await db.execute(
                select(PersonalSourceLink).where(
                    PersonalSourceLink.user_id == str(user_id),
                    PersonalSourceLink.target_type == "memory_candidate",
                    PersonalSourceLink.target_id == candidate.id,
                    PersonalSourceLink.relation == "candidate_from",
                )
            )
        )
        .scalars()
        .all()
    )
    states: List[Dict[str, Any]] = []
    reasons: List[str] = []
    ok = True
    for row in rows:
        state = await _source_state(db, user_id, _link_to_payload(row))
        states.append(state)
        if not state["available"]:
            ok = False
            reasons.append(state["reason"] or "unavailable")
    if candidate.source_snapshot_id:
        snapshot = await _load_snapshot_owned(db, user_id, candidate.source_snapshot_id)
        if snapshot is None:
            ok = False
            reasons.append("source_snapshot_not_found")
        elif snapshot.invalidated_at is not None:
            ok = False
            reasons.append("snapshot_invalidated")
    return ok, sorted(set(reasons)), states


async def _version_source_states(
    db: Any,
    user_id: str,
    version: PersonalMemoryItemVersion,
    *,
    preloaded_links: Optional[List[PersonalSourceLink]] = None,
) -> Tuple[bool, List[str], List[Dict[str, Any]]]:
    if preloaded_links is not None:
        rows = list(preloaded_links)
    else:
        rows = list(
            (
                await db.execute(
                    select(PersonalSourceLink).where(
                        PersonalSourceLink.user_id == str(user_id),
                        PersonalSourceLink.target_type == "memory_item_version",
                        PersonalSourceLink.target_id == version.id,
                    )
                )
            )
            .scalars()
            .all()
        )
    if not rows:
        # 显式 user_stated 手写版本允许无原文链接；其余无来源版本不得进入生成。
        if version.confirmation_source == "user_stated":
            return True, [], []
        return False, ["missing_source"], []
    states: List[Dict[str, Any]] = []
    reasons: List[str] = []
    ok = True
    for row in rows:
        state = await _source_state(db, user_id, _link_to_payload(row))
        states.append(state)
        if not state["available"]:
            ok = False
            reasons.append(state["reason"] or "unavailable")
    return ok, sorted(set(reasons)), states


# ---------------------------------------------------------------------------
# 幂等记录
# ---------------------------------------------------------------------------


async def _find_idem(
    db: Any, user_id: str, request_id: str
) -> Optional[PersonalMemoryIdempotency]:
    return (
        await db.execute(
            select(PersonalMemoryIdempotency).where(
                PersonalMemoryIdempotency.user_id == str(user_id),
                PersonalMemoryIdempotency.client_request_id == request_id,
            )
        )
    ).scalars().first()


async def _idem_replay_or_conflict(
    db: Any, user_id: str, request_id: str, digest: str
) -> Optional[PersonalMemoryIdempotency]:
    row = await _find_idem(db, user_id, request_id)
    if row is None:
        return None
    if row.request_digest != digest:
        raise PersonalMemoryError(409, "idempotency_conflict", "同一 client_request_id 的请求内容不一致")
    return row


async def _save_idem(
    db: Any,
    *,
    user_id: str,
    request_id: str,
    operation: str,
    target_id: str,
    digest: str,
    status_code: int,
    error_code: Optional[str] = None,
) -> PersonalMemoryIdempotency:
    row = PersonalMemoryIdempotency(
        id=str(uuid.uuid4()),
        user_id=str(user_id),
        client_request_id=request_id,
        operation=operation,
        target_id=str(target_id),
        request_digest=digest,
        status_code=status_code,
        error_code=error_code,
    )
    db.add(row)
    return row


# ---------------------------------------------------------------------------
# 序列化
# ---------------------------------------------------------------------------


def _candidate_dict(
    candidate: PersonalMemoryCandidate,
    *,
    source_links: Optional[List[Dict[str, Any]]] = None,
    source_valid: Optional[bool] = None,
    source_reasons: Optional[List[str]] = None,
) -> Dict[str, Any]:
    return {
        "id": candidate.id,
        "candidate_type": candidate.candidate_type,
        "statement": candidate.statement,
        "event_time": _iso(candidate.event_time),
        "valid_from": _iso(candidate.valid_from),
        "valid_to": _iso(candidate.valid_to),
        "status": candidate.status,
        "source_snapshot_id": candidate.source_snapshot_id,
        "extraction_batch_id": candidate.extraction_batch_id,
        "confirmed_item_id": candidate.confirmed_item_id,
        "reject_reason": candidate.reject_reason,
        "created_at": _iso(candidate.created_at),
        "updated_at": _iso(candidate.updated_at),
        "source_links": source_links or [],
        "source_valid": source_valid,
        "source_reasons": source_reasons or [],
    }


def _version_dict(version: PersonalMemoryItemVersion) -> Dict[str, Any]:
    return {
        "id": version.id,
        "item_id": version.item_id,
        "version": int(version.version),
        "parent_version": version.parent_version,
        "statement": version.statement,
        "event_time": _iso(version.event_time),
        "valid_from": _iso(version.valid_from),
        "valid_to": _iso(version.valid_to),
        "confirmation_source": version.confirmation_source,
        "superseded_at": _iso(version.superseded_at),
        "created_at": _iso(version.created_at),
    }


def _item_dict(item: PersonalMemoryItem) -> Dict[str, Any]:
    return {
        "id": item.id,
        "kind": item.kind,
        "status": item.status,
        "current_version": int(item.current_version),
        "source_candidate_id": item.source_candidate_id,
        "confirmed_at": _iso(item.confirmed_at),
        "withdrawn_at": _iso(item.withdrawn_at),
        "created_at": _iso(item.created_at),
        "updated_at": _iso(item.updated_at),
    }


async def _load_candidate(
    db: Any, user_id: str, candidate_id: str
) -> PersonalMemoryCandidate:
    candidate = (
        await db.execute(
            select(PersonalMemoryCandidate).where(
                PersonalMemoryCandidate.id == candidate_id,
                PersonalMemoryCandidate.user_id == str(user_id),
                PersonalMemoryCandidate.space_key == SPACE_KEY,
            )
        )
    ).scalars().first()
    if candidate is None:
        raise PersonalMemoryError(404, "not_found", "候选事实不存在")
    return candidate


async def _load_item(db: Any, user_id: str, item_id: str) -> PersonalMemoryItem:
    item = (
        await db.execute(
            select(PersonalMemoryItem).where(
                PersonalMemoryItem.id == item_id,
                PersonalMemoryItem.user_id == str(user_id),
                PersonalMemoryItem.space_key == SPACE_KEY,
            )
        )
    ).scalars().first()
    if item is None:
        raise PersonalMemoryError(404, "not_found", "记忆条目不存在")
    return item


async def _load_versions(
    db: Any, item_id: str
) -> List[PersonalMemoryItemVersion]:
    return list(
        (
            await db.execute(
                select(PersonalMemoryItemVersion)
                .where(PersonalMemoryItemVersion.item_id == item_id)
                .order_by(PersonalMemoryItemVersion.version.asc())
            )
        )
        .scalars()
        .all()
    )


async def _current_version(
    db: Any, item: PersonalMemoryItem
) -> PersonalMemoryItemVersion:
    version = (
        await db.execute(
            select(PersonalMemoryItemVersion).where(
                PersonalMemoryItemVersion.item_id == item.id,
                PersonalMemoryItemVersion.version == int(item.current_version),
            )
        )
    ).scalars().first()
    if version is None:  # 数据完整性兜底，正常不会发生
        raise PersonalMemoryError(409, "version_missing", "当前版本缺失")
    return version


async def _record_status_transition(
    db: Any,
    *,
    user_id: str,
    item: PersonalMemoryItem,
    action: str,
    from_status: Optional[str],
    to_status: str,
    effective_at: datetime,
    request_id: Optional[str] = None,
) -> None:
    """记录 pause/resume/withdraw 的生效时间（P1-4），与不可变内容版本分离。"""
    db.add(
        PersonalMemoryStatusTransition(
            id=str(uuid.uuid4()),
            user_id=str(user_id),
            item_id=item.id,
            action=action,
            from_status=from_status,
            to_status=to_status,
            effective_at=effective_at,
            request_id=request_id,
            created_at=effective_at,
        )
    )


def _window_contains(version: PersonalMemoryItemVersion, moment: datetime) -> bool:
    if version.valid_from is not None and moment < _as_utc(version.valid_from):
        return False
    if version.valid_to is not None and moment >= _as_utc(version.valid_to):
        return False
    return True


def _effective_version(
    versions: List[PersonalMemoryItemVersion], moment: datetime
) -> Optional[PersonalMemoryItemVersion]:
    candidates = [
        v
        for v in versions
        if _as_utc(v.created_at) <= moment and _window_contains(v, moment)
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda v: int(v.version))


async def _evaluate_version(
    db: Any,
    user_id: str,
    item: PersonalMemoryItem,
    version: PersonalMemoryItemVersion,
    *,
    now: Optional[datetime] = None,
    status_override: Optional[str] = None,
    preloaded_links: Optional[List[PersonalSourceLink]] = None,
) -> Tuple[bool, List[str], List[Dict[str, Any]]]:
    moment = now or _now()
    reasons: List[str] = []
    effective_status = status_override or item.status
    if effective_status != "active":
        reasons.append(f"item_{effective_status}")
    if not _window_contains(version, moment):
        if version.valid_to is not None and moment >= _as_utc(version.valid_to):
            reasons.append("expired")
        else:
            reasons.append("not_yet_valid")
    source_ok, source_reasons, states = await _version_source_states(
        db, user_id, version, preloaded_links=preloaded_links
    )
    if not source_ok:
        reasons.extend(source_reasons)
    return (not reasons), sorted(set(reasons)), states


async def _item_detail(
    db: Any, item: PersonalMemoryItem, *, now: Optional[datetime] = None
) -> Dict[str, Any]:
    versions = await _load_versions(db, item.id)
    current = next(
        (v for v in versions if int(v.version) == int(item.current_version)),
        versions[-1] if versions else None,
    )
    version_payloads = []
    for version in versions:
        source_ok, source_reasons, states = await _version_source_states(
            db, item.user_id, version
        )
        payload = _version_dict(version)
        payload["source_available"] = source_ok
        payload["source_reasons"] = source_reasons
        payload["sources"] = states
        version_payloads.append(payload)
    eligible, reasons, _ = await _evaluate_version(
        db, item.user_id, item, current, now=now
    )
    body = _item_dict(item)
    body["current_version"] = _version_dict(current) if current else None
    body["versions"] = version_payloads
    body["generation_eligible"] = eligible
    body["eligibility_reasons"] = reasons
    return body


async def _item_summary(
    db: Any,
    item: PersonalMemoryItem,
    version: PersonalMemoryItemVersion,
    *,
    historical_status: Optional[str] = None,
    now: Optional[datetime] = None,
    preloaded_links: Optional[List[PersonalSourceLink]] = None,
) -> Dict[str, Any]:
    eligible, reasons, _ = await _evaluate_version(
        db,
        item.user_id,
        item,
        version,
        now=now,
        status_override=historical_status,
        preloaded_links=preloaded_links,
    )
    body = _item_dict(item)
    if historical_status is not None:
        body["status"] = historical_status
        body["historical"] = True
        # P1-4：as_of 仅为历史视图，不能授予当前生成资格；即使历史时点为
        # active 且来源有效，也恒为 false，防止历史查询被生成链路复用。
        eligible = False
        reasons = sorted(set(reasons + ["historical_view_not_generation_authorization"]))
    body["current_version"] = _version_dict(version)
    body["generation_eligible"] = eligible
    body["eligibility_reasons"] = reasons
    return body


# ---------------------------------------------------------------------------
# 候选事实
# ---------------------------------------------------------------------------


async def create_candidate(
    db: Any, *, user_id: str, payload: Any
) -> MemoryResult:
    if not isinstance(payload, dict):
        raise PersonalMemoryError(400, "invalid_request", "请求体必须是对象")
    await _lock_active_user(db, user_id)
    unknown = sorted(set(payload) - _CANDIDATE_CREATE_KEYS)
    if unknown:
        raise PersonalMemoryError(400, "invalid_request", f"不支持的字段：{', '.join(unknown)}")
    request_id = _require_request_id(payload)
    digest = _digest("candidate_create", None, payload)

    replay_row = await _idem_replay_or_conflict(db, user_id, request_id, digest)
    if replay_row is not None:
        candidate = await _load_candidate(db, user_id, replay_row.target_id)
        return MemoryResult(
            200, {"candidate": await _candidate_body(db, candidate)}, replay=True
        )

    candidate_type = payload.get("candidate_type")
    if candidate_type not in CANDIDATE_TYPES:
        raise PersonalMemoryError(
            400,
            "invalid_candidate_type",
            "candidate_type 必须是 fact/preference/goal/decision/event 之一",
        )
    statement = _clean_statement(payload.get("statement"))
    event_time = _parse_dt(payload.get("event_time"), "event_time")
    valid_from = _parse_dt(payload.get("valid_from"), "valid_from")
    valid_to = _parse_dt(payload.get("valid_to"), "valid_to")
    _validate_window(event_time, valid_from, valid_to)

    raw_links = payload.get("source_links")
    if not isinstance(raw_links, list) or not raw_links:
        raise PersonalMemoryError(
            400,
            "source_links_required",
            "候选事实必须至少携带一条指向有效来源修订范围的 source_links",
        )
    if len(raw_links) > MAX_LINKS:
        raise PersonalMemoryError(400, "invalid_request", f"source_links 最多 {MAX_LINKS} 条")
    links = [_parse_link_reference(link) for link in raw_links]

    # P1-1 快照身份一致性：顶层 source_snapshot_id 必须与每条 source_link 的
    # snapshot_id 完全一致；未显式给顶层时，由唯一的 link 快照身份回填。
    top_snapshot_raw = payload.get("source_snapshot_id")
    if top_snapshot_raw is not None and (
        not isinstance(top_snapshot_raw, str) or not top_snapshot_raw.strip()
    ):
        raise PersonalMemoryError(400, "invalid_request", "source_snapshot_id 非法")
    top_snapshot_id = top_snapshot_raw.strip() if top_snapshot_raw else None
    link_snapshot_ids = {link["snapshot_id"] for link in links if link["snapshot_id"]}
    if top_snapshot_id is not None:
        if any(link["snapshot_id"] != top_snapshot_id for link in links):
            raise PersonalMemoryError(
                400,
                "snapshot_identity_mismatch",
                "顶层 source_snapshot_id 必须与每条来源链接的 snapshot_id 一致",
            )
    elif len(link_snapshot_ids) > 1:
        raise PersonalMemoryError(
            400,
            "snapshot_identity_mismatch",
            "多条来源链接引用了不同快照，必须显式指定统一的 source_snapshot_id",
        )
    elif len(link_snapshot_ids) == 1:
        top_snapshot_id = next(iter(link_snapshot_ids))

    for link in links:
        await _require_valid_source(db, user_id, link)

    source_snapshot_id = top_snapshot_id
    if source_snapshot_id is not None:
        snapshot = await _load_snapshot_owned(db, user_id, source_snapshot_id)
        if snapshot is None:
            raise PersonalMemoryError(404, "source_not_found", "来源快照不存在或不属于本人")
        # A1b 权威复核（含动态失效惰性落标记），与链接级判定同一口径。
        await ensure_snapshot_usable(db, user_id=user_id, snapshot_id=snapshot.id)
        source_snapshot_id = snapshot.id

    extraction_batch_id = payload.get("extraction_batch_id")
    if extraction_batch_id is not None:
        if not isinstance(extraction_batch_id, str) or not extraction_batch_id.strip():
            raise PersonalMemoryError(400, "invalid_request", "extraction_batch_id 非法")
        extraction_batch_id = extraction_batch_id.strip()[:64]

    now = _now()
    candidate = PersonalMemoryCandidate(
        id=str(uuid.uuid4()),
        user_id=str(user_id),
        space_key=SPACE_KEY,
        candidate_type=candidate_type,
        statement=statement,
        event_time=event_time,
        valid_from=valid_from,
        valid_to=valid_to,
        status="candidate",
        source_snapshot_id=source_snapshot_id,
        extraction_batch_id=extraction_batch_id,
        client_request_id=request_id,
        request_digest=digest,
        created_at=now,
        updated_at=now,
    )
    try:
        db.add(candidate)
        await db.flush()
        for link in links:
            db.add(
                PersonalSourceLink(
                    id=str(uuid.uuid4()),
                    user_id=str(user_id),
                    space_key=SPACE_KEY,
                    target_type="memory_candidate",
                    target_id=candidate.id,
                    target_version=None,
                    target_ordinal=None,
                    source_note_id=link["note_id"],
                    source_note_version=link["note_version"],
                    source_char_start=link["char_start"],
                    source_char_end=link["char_end"],
                    quote_hash=link["quote_hash"],
                    snapshot_id=link.get("snapshot_id") or source_snapshot_id,
                    relation="candidate_from",
                    origin="user_edit",
                    batch_id=extraction_batch_id,
                    created_at=now,
                )
            )
        await _save_idem(
            db,
            user_id=user_id,
            request_id=request_id,
            operation="candidate_create",
            target_id=candidate.id,
            digest=digest,
            status_code=201,
        )
        await db.commit()
    except IntegrityError:
        await db.rollback()
        existing = await _find_idem(db, user_id, request_id)
        if existing is None or existing.request_digest != digest:
            raise
        candidate = await _load_candidate(db, user_id, existing.target_id)
        return MemoryResult(
            200, {"candidate": await _candidate_body(db, candidate)}, replay=True
        )
    await db.refresh(candidate)
    return MemoryResult(
        201, {"candidate": await _candidate_body(db, candidate)}, replay=False
    )


async def _candidate_body(
    db: Any, candidate: PersonalMemoryCandidate
) -> Dict[str, Any]:
    rows = list(
        (
            await db.execute(
                select(PersonalSourceLink)
                .where(
                    PersonalSourceLink.user_id == candidate.user_id,
                    PersonalSourceLink.target_type == "memory_candidate",
                    PersonalSourceLink.target_id == candidate.id,
                )
                .order_by(PersonalSourceLink.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    links = [_link_to_payload(row) for row in rows]
    source_ok, reasons, states = await _candidate_source_states(db, candidate.user_id, candidate)
    body = _candidate_dict(
        candidate,
        source_links=links,
        source_valid=source_ok,
        source_reasons=reasons,
    )
    body["source_states"] = states
    return body


async def list_candidates(
    db: Any,
    *,
    user_id: str,
    status: Optional[str] = None,
    cursor: Optional[str] = None,
    limit: int = _PAGE_DEFAULT_LIMIT,
) -> Dict[str, Any]:
    if limit < 1 or limit > _PAGE_MAX_LIMIT:
        raise PersonalMemoryError(400, "invalid_limit", "limit 需在 1–100 之间")
    if status is not None and status not in {
        "candidate",
        "confirmed",
        "rejected",
        "expired",
        "withdrawn",
        "superseded",
    }:
        raise PersonalMemoryError(400, "invalid_status", "status 非法")
    stmt = select(PersonalMemoryCandidate).where(
        PersonalMemoryCandidate.user_id == str(user_id),
        PersonalMemoryCandidate.space_key == SPACE_KEY,
    )
    if status:
        stmt = stmt.where(PersonalMemoryCandidate.status == status)
    stmt = stmt.order_by(PersonalMemoryCandidate.created_at.desc(), PersonalMemoryCandidate.id.desc())
    rows = list((await db.execute(stmt)).scalars().all())
    start = _parse_cursor(cursor)
    page_rows = rows[start : start + limit]
    items = [await _candidate_body(db, row) for row in page_rows]
    next_cursor = str(start + limit) if start + limit < len(rows) else None
    return {"items": items, "next_cursor": next_cursor}


async def get_candidate(db: Any, *, user_id: str, candidate_id: str) -> Dict[str, Any]:
    candidate = await _load_candidate(db, user_id, candidate_id)
    return await _candidate_body(db, candidate)


async def extract_candidates(db: Any, *, user_id: str, payload: Any) -> None:
    # B2b 模型生成本轮未放行：不调用模型、不写任何候选（含半成品）。
    raise PersonalMemoryError(
        503,
        "model_unavailable",
        "候选事实提取模型当前未开放；请使用 POST /candidates 手写候选",
    )


async def reject_candidate(
    db: Any, *, user_id: str, candidate_id: str, payload: Any
) -> MemoryResult:
    if not isinstance(payload, dict):
        raise PersonalMemoryError(400, "invalid_request", "请求体必须是对象")
    await _lock_active_user(db, user_id)
    unknown = sorted(set(payload) - _REJECT_KEYS)
    if unknown:
        raise PersonalMemoryError(400, "invalid_request", f"不支持的字段：{', '.join(unknown)}")
    request_id = _require_request_id(payload)
    digest = _digest("candidate_reject", candidate_id, payload)
    replay_row = await _idem_replay_or_conflict(db, user_id, request_id, digest)
    if replay_row is not None:
        candidate = await _load_candidate(db, user_id, replay_row.target_id)
        return MemoryResult(
            200, {"candidate": await _candidate_body(db, candidate)}, replay=True
        )

    candidate = await _load_candidate(db, user_id, candidate_id)
    if candidate.status == "rejected":
        # 状态幂等：重复拒绝直接返回当前候选。
        return MemoryResult(
            200, {"candidate": await _candidate_body(db, candidate)}, replay=True
        )
    if candidate.status != "candidate":
        raise PersonalMemoryError(
            409,
            "candidate_not_rejectable",
            "仅待确认候选可以拒绝；已确认/已过期/已撤回候选不能拒绝",
            {"status": candidate.status},
        )
    reason_code = payload.get("reason_code")
    if reason_code is not None:
        if not isinstance(reason_code, str) or not reason_code.strip():
            raise PersonalMemoryError(400, "invalid_request", "reason_code 非法")
        reason_code = reason_code.strip()[:64]
    candidate.status = "rejected"
    candidate.reject_reason = reason_code
    candidate.updated_at = _now()
    await _save_idem(
        db,
        user_id=user_id,
        request_id=request_id,
        operation="candidate_reject",
        target_id=candidate.id,
        digest=digest,
        status_code=200,
    )
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        existing = await _find_idem(db, user_id, request_id)
        if existing is None or existing.request_digest != digest:
            raise
        candidate = await _load_candidate(db, user_id, existing.target_id)
        return MemoryResult(
            200, {"candidate": await _candidate_body(db, candidate)}, replay=True
        )
    await db.refresh(candidate)
    return MemoryResult(
        200, {"candidate": await _candidate_body(db, candidate)}, replay=False
    )


# ---------------------------------------------------------------------------
# 确认候选 → 创建 item v1
# ---------------------------------------------------------------------------


def _apply_confirmation_corrections(
    candidate: PersonalMemoryCandidate, corrections: Any
) -> Dict[str, Any]:
    if corrections is None:
        return {
            "statement": candidate.statement,
            "event_time": candidate.event_time,
            "valid_from": candidate.valid_from,
            "valid_to": candidate.valid_to,
        }
    if not isinstance(corrections, dict):
        raise PersonalMemoryError(400, "invalid_corrections", "corrections 必须是对象")
    unknown = sorted(set(corrections) - _VERSION_TIME_KEYS)
    if unknown:
        raise PersonalMemoryError(400, "invalid_corrections", f"不支持的纠正字段：{', '.join(unknown)}")
    statement = (
        _clean_statement(corrections["statement"])
        if "statement" in corrections
        else candidate.statement
    )
    event_time = (
        _parse_dt(corrections["event_time"], "event_time")
        if "event_time" in corrections
        else candidate.event_time
    )
    valid_from = (
        _parse_dt(corrections["valid_from"], "valid_from")
        if "valid_from" in corrections
        else candidate.valid_from
    )
    valid_to = (
        _parse_dt(corrections["valid_to"], "valid_to")
        if "valid_to" in corrections
        else candidate.valid_to
    )
    _validate_window(event_time, valid_from, valid_to)
    return {
        "statement": statement,
        "event_time": event_time,
        "valid_from": valid_from,
        "valid_to": valid_to,
    }


async def confirm_candidate(
    db: Any, *, user_id: str, candidate_id: str, payload: Any
) -> MemoryResult:
    if not isinstance(payload, dict):
        raise PersonalMemoryError(400, "invalid_request", "请求体必须是对象")
    await _lock_active_user(db, user_id)
    unknown = sorted(set(payload) - _CONFIRM_KEYS)
    if unknown:
        raise PersonalMemoryError(400, "invalid_request", f"不支持的字段：{', '.join(unknown)}")
    request_id = _require_request_id(payload)
    digest = _digest("candidate_confirm", candidate_id, payload)
    replay_row = await _idem_replay_or_conflict(db, user_id, request_id, digest)
    if replay_row is not None:
        item = await _load_item(db, user_id, replay_row.target_id)
        return MemoryResult(200, await _confirm_body(db, item), replay=True)

    candidate = await _load_candidate(db, user_id, candidate_id)
    expected_status = payload.get("expected_status", "candidate")
    if expected_status != "candidate":
        raise PersonalMemoryError(400, "invalid_expected_status", "expected_status 必须为 candidate")

    if candidate.status == "confirmed":
        # 同一 client_request_id 的重放已在上方处理；新键重复确认不重复建条目。
        raise PersonalMemoryError(
            409,
            "candidate_not_confirmable",
            "候选已确认，不能重复确认；如需纠正请使用记忆条目 PATCH 接口",
            {"status": candidate.status, "item_id": candidate.confirmed_item_id},
        )
    if candidate.status != "candidate":
        raise PersonalMemoryError(
            409,
            "candidate_not_confirmable",
            "候选当前状态不可确认（已拒绝/已撤回/已过期/已替代）",
            {"status": candidate.status},
        )

    # 权威来源复核：删除/快照失效/修订失配一律拒绝，且不产生 item/version。
    source_ok, reasons, _ = await _candidate_source_states(db, user_id, candidate)
    if not source_ok:
        raise PersonalMemoryError(
            409,
            "source_invalidated",
            "候选来源已失效，不能确认；请重新提供有效来源或拒绝该候选",
            {"reasons": reasons},
        )

    values = _apply_confirmation_corrections(candidate, payload.get("corrections"))

    now = _now()
    item = PersonalMemoryItem(
        id=str(uuid.uuid4()),
        user_id=str(user_id),
        space_key=SPACE_KEY,
        current_version=1,
        kind=candidate.candidate_type,
        status="active",
        source_candidate_id=candidate.id,
        confirmed_at=now,
        confirm_request_id=request_id,
        created_at=now,
        updated_at=now,
    )
    version = PersonalMemoryItemVersion(
        id=str(uuid.uuid4()),
        item_id=item.id,
        user_id=str(user_id),
        version=1,
        parent_version=None,
        statement=values["statement"],
        event_time=values["event_time"],
        valid_from=values["valid_from"],
        valid_to=values["valid_to"],
        confirmation_source="candidate_confirm",
        change_request_id=request_id,
        created_at=now,
    )
    try:
        db.add(item)
        await db.flush()
        db.add(version)
        await db.flush()
        # 复制候选来源链接到 v1 版本（证据关系），保持可审计。
        candidate_links = list(
            (
                await db.execute(
                    select(PersonalSourceLink).where(
                        PersonalSourceLink.user_id == str(user_id),
                        PersonalSourceLink.target_type == "memory_candidate",
                        PersonalSourceLink.target_id == candidate.id,
                        PersonalSourceLink.relation == "candidate_from",
                    )
                )
            )
            .scalars()
            .all()
        )
        for link in candidate_links:
            db.add(
                PersonalSourceLink(
                    id=str(uuid.uuid4()),
                    user_id=str(user_id),
                    space_key=SPACE_KEY,
                    target_type="memory_item_version",
                    target_id=version.id,
                    target_version=1,
                    target_ordinal=None,
                    source_note_id=link.source_note_id,
                    source_note_version=link.source_note_version,
                    source_char_start=link.source_char_start,
                    source_char_end=link.source_char_end,
                    quote_hash=link.quote_hash,
                    snapshot_id=link.snapshot_id,
                    relation="evidence",
                    origin=link.origin,
                    batch_id=link.batch_id,
                    created_at=now,
                )
            )
        candidate.status = "confirmed"
        candidate.confirmed_item_id = item.id
        candidate.updated_at = now
        await _save_idem(
            db,
            user_id=user_id,
            request_id=request_id,
            operation="candidate_confirm",
            target_id=item.id,
            digest=digest,
            status_code=201,
        )
        await db.commit()
    except IntegrityError:
        await db.rollback()
        existing = await _find_idem(db, user_id, request_id)
        if existing is not None and existing.request_digest == digest:
            item = await _load_item(db, user_id, existing.target_id)
            return MemoryResult(200, await _confirm_body(db, item), replay=True)
        # 并发确认同一候选：以候选当前 confirmed_item_id 为准。
        candidate = await _load_candidate(db, user_id, candidate_id)
        if candidate.status == "confirmed" and candidate.confirmed_item_id:
            item = await _load_item(db, user_id, candidate.confirmed_item_id)
            return MemoryResult(200, await _confirm_body(db, item), replay=True)
        raise
    await db.refresh(item)
    return MemoryResult(201, await _confirm_body(db, item), replay=False)


async def _patch_body(db: Any, item: PersonalMemoryItem) -> Dict[str, Any]:
    version = await _current_version(db, item)
    return {"item": _item_dict(item), "version": _version_dict(version)}


async def _confirm_body(db: Any, item: PersonalMemoryItem) -> Dict[str, Any]:
    detail = await _item_detail(db, item)
    candidate = None
    if item.source_candidate_id:
        candidate = await _load_candidate(db, item.user_id, item.source_candidate_id)
    return {
        "item": _item_dict(item),
        "version": detail["current_version"],
        "candidate": _candidate_dict(candidate) if candidate else None,
    }


# ---------------------------------------------------------------------------
# 记忆条目查询 / 纠正 / 撤回 / 暂停 / 恢复
# ---------------------------------------------------------------------------


def _parse_cursor(cursor: Optional[str]) -> int:
    if cursor is None or cursor == "":
        return 0
    try:
        start = int(cursor)
        if start < 0:
            raise ValueError
        return start
    except (TypeError, ValueError):
        raise PersonalMemoryError(400, "invalid_cursor", "cursor 非法") from None


async def _load_links_for_versions(
    db: Any, user_id: str, version_ids: List[str]
) -> Dict[str, List[PersonalSourceLink]]:
    if not version_ids:
        return {}
    rows = list(
        (
            await db.execute(
                select(PersonalSourceLink).where(
                    PersonalSourceLink.user_id == str(user_id),
                    PersonalSourceLink.target_type == "memory_item_version",
                    PersonalSourceLink.target_id.in_(list(version_ids)),
                )
            )
        )
        .scalars()
        .all()
    )
    grouped: Dict[str, List[PersonalSourceLink]] = {}
    for row in rows:
        grouped.setdefault(row.target_id, []).append(row)
    return grouped


async def _load_transitions_for_items(
    db: Any, user_id: str, item_ids: List[str]
) -> Dict[str, List[PersonalMemoryStatusTransition]]:
    if not item_ids:
        return {}
    rows = list(
        (
            await db.execute(
                select(PersonalMemoryStatusTransition)
                .where(
                    PersonalMemoryStatusTransition.user_id == str(user_id),
                    PersonalMemoryStatusTransition.item_id.in_(list(item_ids)),
                )
                .order_by(
                    PersonalMemoryStatusTransition.effective_at.asc(),
                    PersonalMemoryStatusTransition.created_at.asc(),
                    PersonalMemoryStatusTransition.id.asc(),
                )
            )
        )
        .scalars()
        .all()
    )
    grouped: Dict[str, List[PersonalMemoryStatusTransition]] = {}
    for row in rows:
        grouped.setdefault(row.item_id, []).append(row)
    return grouped


def _historical_status_at(
    item: PersonalMemoryItem,
    transitions: List[PersonalMemoryStatusTransition],
    moment: datetime,
) -> str:
    """按状态转换历史重建某一时点的状态；无转换行时回退到 withdrawn_at 列。"""
    applicable = [t for t in transitions if _as_utc(t.effective_at) <= moment]
    if applicable:
        last = applicable[-1]
        return {
            "pause": "paused",
            "resume": "active",
            "withdraw": "withdrawn",
        }[last.action]
    if item.withdrawn_at is not None and _as_utc(item.withdrawn_at) <= moment:
        return "withdrawn"
    return "active"


async def list_items(
    db: Any,
    *,
    user_id: str,
    status: Optional[str] = None,
    as_of: Optional[str] = None,
    cursor: Optional[str] = None,
    limit: int = _PAGE_DEFAULT_LIMIT,
) -> Dict[str, Any]:
    if limit < 1 or limit > _PAGE_MAX_LIMIT:
        raise PersonalMemoryError(400, "invalid_limit", "limit 需在 1–100 之间")
    moment = _parse_dt(as_of, "as_of") if as_of else None
    if status is not None and status not in {"active", "paused", "withdrawn", "superseded"}:
        raise PersonalMemoryError(400, "invalid_status", "status 非法")
    if status is None:
        status = "active"
    start = _parse_cursor(cursor)

    if moment is None:
        # 主路径：SQL 先按 status/游标分页（LIMIT/OFFSET），再仅对本页批量加载
        # 当前版本与来源链接，SELECT 数与用户记忆总数无关（仅与页大小线性相关）。
        stmt = (
            select(PersonalMemoryItem)
            .where(
                PersonalMemoryItem.user_id == str(user_id),
                PersonalMemoryItem.space_key == SPACE_KEY,
                PersonalMemoryItem.status == status,
            )
            .order_by(PersonalMemoryItem.updated_at.desc(), PersonalMemoryItem.id.desc())
            .limit(limit + 1)
            .offset(start)
        )
        page_rows = list((await db.execute(stmt)).scalars().all())
        has_more = len(page_rows) > limit
        items = page_rows[:limit]
        if not items:
            return {"items": [], "next_cursor": None, "as_of": None}

        item_ids = [item.id for item in items]
        versions = list(
            (
                await db.execute(
                    select(PersonalMemoryItemVersion).where(
                        PersonalMemoryItemVersion.item_id.in_(item_ids)
                    )
                )
            )
            .scalars()
            .all()
        )
        current_by_item: Dict[str, PersonalMemoryItemVersion] = {}
        for version in versions:
            owner = next((it for it in items if it.id == version.item_id), None)
            if owner is not None and int(version.version) == int(owner.current_version):
                current_by_item[version.item_id] = version
        links_map = await _load_links_for_versions(
            db, user_id, [v.id for v in current_by_item.values()]
        )
        summaries = []
        for item in items:
            version = current_by_item.get(item.id)
            if version is None:  # 数据完整性兜底
                continue
            summaries.append(
                await _item_summary(
                    db,
                    item,
                    version,
                    now=None,
                    preloaded_links=links_map.get(version.id),
                )
            )
        next_cursor = str(start + limit) if has_more else None
        return {"items": summaries, "next_cursor": next_cursor, "as_of": None}

    # 时点路径：as_of 需按状态转换历史与版本生效时间重建，先一次性批量加载
    # 全部候选条目的版本/转换/来源，再在 Python 内过滤与游标分页（仍避免 N+1）。
    stmt = (
        select(PersonalMemoryItem)
        .where(
            PersonalMemoryItem.user_id == str(user_id),
            PersonalMemoryItem.space_key == SPACE_KEY,
        )
        .order_by(PersonalMemoryItem.created_at.asc(), PersonalMemoryItem.id.asc())
    )
    all_items = list((await db.execute(stmt)).scalars().all())
    item_ids = [item.id for item in all_items]
    transitions_map = await _load_transitions_for_items(db, user_id, item_ids)
    all_versions = list(
        (
            await db.execute(
                select(PersonalMemoryItemVersion).where(
                    PersonalMemoryItemVersion.item_id.in_(item_ids)
                )
            )
        )
        .scalars()
        .all()
    ) if item_ids else []
    versions_by_item: Dict[str, List[PersonalMemoryItemVersion]] = {}
    for version in all_versions:
        versions_by_item.setdefault(version.item_id, []).append(version)

    matched: List[Tuple[PersonalMemoryItem, str, PersonalMemoryItemVersion]] = []
    for item in all_items:
        if _as_utc(item.confirmed_at) > moment:
            continue
        historical_status = _historical_status_at(
            item, transitions_map.get(item.id, []), moment
        )
        if historical_status != status:
            continue
        effective = _effective_version(versions_by_item.get(item.id, []), moment)
        if effective is None:
            continue
        matched.append((item, historical_status, effective))
    matched.sort(key=lambda triple: _as_utc(triple[0].confirmed_at) or datetime.min, reverse=True)

    page = matched[start : start + limit]
    page_version_ids = [version.id for _, _, version in page]
    links_map = await _load_links_for_versions(db, user_id, page_version_ids)
    summaries = []
    for item, historical_status, effective in page:
        summaries.append(
            await _item_summary(
                db,
                item,
                effective,
                historical_status=historical_status,
                now=moment,
                preloaded_links=links_map.get(effective.id),
            )
        )
    has_more = start + limit < len(matched)
    next_cursor = str(start + limit) if has_more else None
    return {"items": summaries, "next_cursor": next_cursor, "as_of": _iso(moment)}


async def get_item(db: Any, *, user_id: str, item_id: str) -> Dict[str, Any]:
    item = await _load_item(db, user_id, item_id)
    return await _item_detail(db, item)


async def _check_expected_version(item: PersonalMemoryItem, expected: Any) -> None:
    expected_version = _parse_positive_int(expected, "expected_version")
    if expected_version != int(item.current_version):
        raise PersonalMemoryError(
            409,
            "version_conflict",
            "条目已有新版本，请基于当前版本重试",
            {"current_version": int(item.current_version)},
        )


async def _validate_current_sources_for_resume(
    db: Any, user_id: str, item: PersonalMemoryItem
) -> None:
    version = await _current_version(db, item)
    ok, reasons, _ = await _version_source_states(db, user_id, version)
    if not ok:
        raise PersonalMemoryError(
            409,
            "source_invalidated",
            "来源已失效，恢复暂停前必须重新提供有效来源",
            {"reasons": reasons},
        )


async def patch_item(
    db: Any, *, user_id: str, item_id: str, payload: Any
) -> MemoryResult:
    if not isinstance(payload, dict):
        raise PersonalMemoryError(400, "invalid_request", "请求体必须是对象")
    await _lock_active_user(db, user_id)
    unknown = sorted(set(payload) - _ITEM_PATCH_KEYS)
    if unknown:
        raise PersonalMemoryError(400, "invalid_request", f"不支持的字段：{', '.join(unknown)}")
    request_id = _require_request_id(payload)
    digest = _digest("item_patch", item_id, payload)
    replay_row = await _idem_replay_or_conflict(db, user_id, request_id, digest)
    if replay_row is not None:
        item = await _load_item(db, user_id, replay_row.target_id)
        return MemoryResult(200, await _patch_body(db, item), replay=True)

    item = await _load_item(db, user_id, item_id)
    if item.status == "withdrawn":
        raise PersonalMemoryError(
            409,
            "item_withdrawn",
            "条目已撤回且不可恢复；如需继续使用请新建候选并重新确认",
        )
    await _check_expected_version(item, payload.get("expected_version"))

    content_keys = _VERSION_TIME_KEYS & set(payload)
    status_value = payload.get("status")
    if not content_keys and status_value is None:
        raise PersonalMemoryError(400, "no_changes", "至少提供一个要修改的字段")

    now = _now()
    new_version: Optional[PersonalMemoryItemVersion] = None

    if content_keys:
        current = await _current_version(db, item)
        statement = (
            _clean_statement(payload["statement"])
            if "statement" in payload
            else current.statement
        )
        event_time = (
            _parse_dt(payload["event_time"], "event_time")
            if "event_time" in payload
            else current.event_time
        )
        valid_from = (
            _parse_dt(payload["valid_from"], "valid_from")
            if "valid_from" in payload
            else current.valid_from
        )
        valid_to = (
            _parse_dt(payload["valid_to"], "valid_to")
            if "valid_to" in payload
            else current.valid_to
        )
        _validate_window(event_time, valid_from, valid_to)

        next_no = int(item.current_version) + 1
        new_version = PersonalMemoryItemVersion(
            id=str(uuid.uuid4()),
            item_id=item.id,
            user_id=str(user_id),
            version=next_no,
            parent_version=int(current.version),
            statement=statement,
            event_time=event_time,
            valid_from=valid_from,
            valid_to=valid_to,
            confirmation_source="user_correct",
            change_request_id=request_id,
            created_at=now,
        )
        current.superseded_at = now
        db.add(new_version)
        await db.flush()
        # 复制旧版本来源链接到新版本，保持证据链连续。
        old_links = list(
            (
                await db.execute(
                    select(PersonalSourceLink).where(
                        PersonalSourceLink.user_id == str(user_id),
                        PersonalSourceLink.target_type == "memory_item_version",
                        PersonalSourceLink.target_id == current.id,
                    )
                )
            )
            .scalars()
            .all()
        )
        for link in old_links:
            db.add(
                PersonalSourceLink(
                    id=str(uuid.uuid4()),
                    user_id=str(user_id),
                    space_key=SPACE_KEY,
                    target_type="memory_item_version",
                    target_id=new_version.id,
                    target_version=next_no,
                    target_ordinal=link.target_ordinal,
                    source_note_id=link.source_note_id,
                    source_note_version=link.source_note_version,
                    source_char_start=link.source_char_start,
                    source_char_end=link.source_char_end,
                    quote_hash=link.quote_hash,
                    snapshot_id=link.snapshot_id,
                    relation=link.relation,
                    origin=link.origin,
                    batch_id=link.batch_id,
                    created_at=now,
                )
            )
        item.current_version = next_no

    if status_value is not None:
        if status_value not in {"active", "paused"}:
            raise PersonalMemoryError(
                400,
                "invalid_status",
                "PATCH 仅支持 active/paused；撤回请使用 /withdraw 接口",
            )
        if status_value == "active" and item.status == "paused":
            await _validate_current_sources_for_resume(db, user_id, item)
            old_status = item.status
            item.status = "active"
            await _record_status_transition(
                db, user_id=user_id, item=item, action="resume",
                from_status=old_status, to_status="active",
                effective_at=now, request_id=request_id,
            )
        elif status_value == "paused" and item.status == "active":
            old_status = item.status
            item.status = "paused"
            await _record_status_transition(
                db, user_id=user_id, item=item, action="pause",
                from_status=old_status, to_status="paused",
                effective_at=now, request_id=request_id,
            )
        # 相同状态为幂等 no-op

    item.updated_at = now
    await _save_idem(
        db,
        user_id=user_id,
        request_id=request_id,
        operation="item_patch",
        target_id=item.id,
        digest=digest,
        status_code=200,
    )
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        existing = await _find_idem(db, user_id, request_id)
        if existing is None or existing.request_digest != digest:
            raise
        item = await _load_item(db, user_id, existing.target_id)
        return MemoryResult(200, await _patch_body(db, item), replay=True)
    await db.refresh(item)
    return MemoryResult(200, await _patch_body(db, item), replay=False)


async def withdraw_item(
    db: Any, *, user_id: str, item_id: str, payload: Any
) -> MemoryResult:
    if not isinstance(payload, dict):
        raise PersonalMemoryError(400, "invalid_request", "请求体必须是对象")
    await _lock_active_user(db, user_id)
    request_id = _require_request_id(payload)
    digest = _digest("item_withdraw", item_id, payload)
    replay_row = await _idem_replay_or_conflict(db, user_id, request_id, digest)
    if replay_row is not None:
        item = await _load_item(db, user_id, replay_row.target_id)
        return MemoryResult(200, {"item": _item_dict(item)}, replay=True)

    item = await _load_item(db, user_id, item_id)
    if item.status == "withdrawn":
        return MemoryResult(200, {"item": _item_dict(item)}, replay=True)
    await _check_expected_version(item, payload.get("expected_version"))
    if item.status not in {"active", "paused"}:
        raise PersonalMemoryError(409, "item_not_withdrawable", "当前状态不可撤回")

    old_status = item.status
    withdrawn_at = _now()
    item.status = "withdrawn"
    item.withdrawn_at = withdrawn_at
    item.updated_at = withdrawn_at
    await _record_status_transition(
        db, user_id=user_id, item=item, action="withdraw",
        from_status=old_status, to_status="withdrawn",
        effective_at=withdrawn_at, request_id=request_id,
    )
    await _save_idem(
        db,
        user_id=user_id,
        request_id=request_id,
        operation="item_withdraw",
        target_id=item.id,
        digest=digest,
        status_code=200,
    )
    await db.commit()
    await db.refresh(item)
    return MemoryResult(200, {"item": _item_dict(item)}, replay=False)


async def pause_item(
    db: Any, *, user_id: str, item_id: str, payload: Any
) -> MemoryResult:
    return await _transition_item(
        db,
        user_id=user_id,
        item_id=item_id,
        payload=payload,
        operation="item_pause",
        target_status="paused",
    )


async def resume_item(
    db: Any, *, user_id: str, item_id: str, payload: Any
) -> MemoryResult:
    return await _transition_item(
        db,
        user_id=user_id,
        item_id=item_id,
        payload=payload,
        operation="item_resume",
        target_status="active",
    )


async def _transition_item(
    db: Any,
    *,
    user_id: str,
    item_id: str,
    payload: Any,
    operation: str,
    target_status: str,
) -> MemoryResult:
    if not isinstance(payload, dict):
        raise PersonalMemoryError(400, "invalid_request", "请求体必须是对象")
    await _lock_active_user(db, user_id)
    request_id = _require_request_id(payload)
    digest = _digest(operation, item_id, payload)
    replay_row = await _idem_replay_or_conflict(db, user_id, request_id, digest)
    if replay_row is not None:
        item = await _load_item(db, user_id, replay_row.target_id)
        return MemoryResult(200, {"item": _item_dict(item)}, replay=True)

    item = await _load_item(db, user_id, item_id)
    if item.status == "withdrawn":
        raise PersonalMemoryError(409, "item_withdrawn", "已撤回条目不可暂停或恢复")
    if item.status == target_status:
        # 状态幂等：重复暂停/恢复直接返回当前条目。
        return MemoryResult(200, {"item": _item_dict(item)}, replay=True)
    await _check_expected_version(item, payload.get("expected_version"))

    now = _now()
    if target_status == "paused":
        if item.status != "active":
            raise PersonalMemoryError(409, "invalid_status_transition", "仅 active 条目可暂停")
        old_status = item.status
        item.status = "paused"
        await _record_status_transition(
            db, user_id=user_id, item=item, action="pause",
            from_status=old_status, to_status="paused",
            effective_at=now, request_id=request_id,
        )
    else:
        if item.status != "paused":
            raise PersonalMemoryError(409, "invalid_status_transition", "仅 paused 条目可恢复")
        await _validate_current_sources_for_resume(db, user_id, item)
        old_status = item.status
        item.status = "active"
        await _record_status_transition(
            db, user_id=user_id, item=item, action="resume",
            from_status=old_status, to_status="active",
            effective_at=now, request_id=request_id,
        )
    item.updated_at = now
    await _save_idem(
        db,
        user_id=user_id,
        request_id=request_id,
        operation=operation,
        target_id=item.id,
        digest=digest,
        status_code=200,
    )
    await db.commit()
    await db.refresh(item)
    return MemoryResult(200, {"item": _item_dict(item)}, replay=False)


# ---------------------------------------------------------------------------
# 生成链路可用集合（供 B2a / 后续生成服务调用）
# ---------------------------------------------------------------------------


async def list_generation_ready_items(
    db: Any, *, user_id: str, now: Optional[datetime] = None
) -> List[Dict[str, Any]]:
    """返回当前可进入生成输入的记忆条目。

    口径：status=active、当前版本在有效期内、来源实时有效（或显式 user_stated
    无来源版本）。candidate/rejected/withdrawn/paused/expired/superseded 以及
    来源失效条目一律排除；撤回/失效后立即生效，不依赖是否读过详情。
    """
    moment = now or _now()
    items = list(
        (
            await db.execute(
                select(PersonalMemoryItem).where(
                    PersonalMemoryItem.user_id == str(user_id),
                    PersonalMemoryItem.space_key == SPACE_KEY,
                    PersonalMemoryItem.status == "active",
                )
            )
        )
        .scalars()
        .all()
    )
    ready: List[Dict[str, Any]] = []
    for item in items:
        version = await _current_version(db, item)
        eligible, reasons, _ = await _evaluate_version(
            db, item.user_id, item, version, now=moment
        )
        if not eligible:
            continue
        ready.append(
            {
                "item_id": item.id,
                "kind": item.kind,
                "version": int(version.version),
                "statement": version.statement,
                "event_time": _iso(version.event_time),
                "valid_from": _iso(version.valid_from),
                "valid_to": _iso(version.valid_to),
                "confirmed_at": _iso(item.confirmed_at),
                "source": "user_stated"
                if version.confirmation_source == "user_stated"
                else "evidence",
            }
        )
    return ready


async def get_generation_inputs(
    db: Any, *, user_id: str, now: Optional[datetime] = None
) -> List[Dict[str, Any]]:
    """B2a 别名：与 list_generation_ready_items 同口径。"""
    return await list_generation_ready_items(db, user_id=user_id, now=now)


async def ensure_item_generation_ready(
    db: Any, *, user_id: str, item_id: str, now: Optional[datetime] = None
) -> Dict[str, Any]:
    """供生成链路在使用单个条目前复核；不可用时抛 404/409，不返回正文。"""
    item = await _load_item(db, user_id, item_id)
    version = await _current_version(db, item)
    eligible, reasons, _ = await _evaluate_version(
        db, item.user_id, item, version, now=now
    )
    if not eligible:
        if item.status != "active":
            raise PersonalMemoryError(
                409, "item_not_generation_ready", "条目当前状态不可用于生成", {"reasons": reasons}
            )
        raise PersonalMemoryError(
            409, "source_invalidated", "条目来源已失效或不在有效期，不能用于生成", {"reasons": reasons}
        )
    return {
        "item_id": item.id,
        "kind": item.kind,
        "version": int(version.version),
        "statement": version.statement,
        "event_time": _iso(version.event_time),
        "valid_from": _iso(version.valid_from),
        "valid_to": _iso(version.valid_to),
    }


# ---------------------------------------------------------------------------
# 整账号导出：记忆实体栏目（P0-2）
# ---------------------------------------------------------------------------


async def export_memory_confirmation(db: Any, *, user_id: str) -> Dict[str, Any]:
    """导出记忆确认域全部实体（含撤回/暂停等历史状态），供账号导出携带。

    边界：只导出本人记忆陈述与来源关系元数据，不复制来源笔记正文（见
    ``personal_notes`` / ``personal_source_ledger`` 栏目）；withdrawn/paused/
    rejected/expired/superseded 记录仅作审计，不构成生成授权。
    """
    uid = str(user_id)
    candidates = list(
        (
            await db.execute(
                select(PersonalMemoryCandidate)
                .where(PersonalMemoryCandidate.user_id == uid)
                .order_by(PersonalMemoryCandidate.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    items = list(
        (
            await db.execute(
                select(PersonalMemoryItem)
                .where(PersonalMemoryItem.user_id == uid)
                .order_by(PersonalMemoryItem.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    versions = list(
        (
            await db.execute(
                select(PersonalMemoryItemVersion)
                .where(PersonalMemoryItemVersion.user_id == uid)
                .order_by(
                    PersonalMemoryItemVersion.item_id.asc(),
                    PersonalMemoryItemVersion.version.asc(),
                )
            )
        )
        .scalars()
        .all()
    )
    transitions = list(
        (
            await db.execute(
                select(PersonalMemoryStatusTransition)
                .where(PersonalMemoryStatusTransition.user_id == uid)
                .order_by(PersonalMemoryStatusTransition.effective_at.asc())
            )
        )
        .scalars()
        .all()
    )
    links = list(
        (
            await db.execute(
                select(PersonalSourceLink).where(
                    PersonalSourceLink.user_id == uid,
                    PersonalSourceLink.target_type.in_(
                        ["memory_candidate", "memory_item_version"]
                    ),
                )
            )
        )
        .scalars()
        .all()
    )
    links_by_target: Dict[str, List[Dict[str, Any]]] = {}
    for row in links:
        links_by_target.setdefault(row.target_id, []).append(_link_to_payload(row))

    return {
        "scope": (
            "本人候选事实、记忆条目、不可变版本、状态转换历史与记忆来源关系元数据；"
            "不包含来源笔记正文副本（见 personal_notes/personal_source_ledger）。"
        ),
        "withdrawal_boundary": (
            "withdrawn/paused/rejected/expired/superseded 记录仅作审计导出，"
            "generation_eligible 恒为 false；已撤回内容不得被任何生成接口自动使用，"
            "as_of 历史视图不授予当前生成资格。"
        ),
        "candidates": [
            _candidate_dict(
                candidate,
                source_links=links_by_target.get(candidate.id, []),
            )
            for candidate in candidates
        ],
        "items": [_item_dict(item) for item in items],
        "versions": [_version_dict(version) for version in versions],
        "status_transitions": [
            {
                "id": row.id,
                "item_id": row.item_id,
                "action": row.action,
                "from_status": row.from_status,
                "to_status": row.to_status,
                "effective_at": _iso(row.effective_at),
                "request_id": row.request_id,
            }
            for row in transitions
        ],
        "source_links": [
            {
                **_link_to_payload(row),
                "target_type": row.target_type,
                "target_id": row.target_id,
                "relation": row.relation,
            }
            for row in links
        ],
    }
