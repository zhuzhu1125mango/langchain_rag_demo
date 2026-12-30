"""P1-01 个人随笔服务层（数据契约、修订、幂等、版本冲突、删除/清理与导出）。

不依赖模型、Milvus、Redis；只依赖关系数据库会话。
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import and_, delete, exists, or_, select
from sqlalchemy.exc import IntegrityError

from src.models.personal_note import (
    PersonalNote,
    PersonalNoteIdempotency,
    PersonalNoteRevision,
    PersonalTag,
)

SPACE_KEY = "personal"
MAX_TITLE = 200
MAX_BODY = 100_000
MAX_TAGS = 32
MAX_TAG_LEN = 32
MAX_REQUEST_ID = 64
DEFAULT_LIMIT = 50
MAX_LIMIT = 100

CREATE_KEYS = {"client_request_id", "title", "body", "event_time", "timezone", "tags", "source"}
UPDATE_KEYS = {
    "client_request_id",
    "expected_version",
    "title",
    "body",
    "event_time",
    "timezone",
    "tags",
}
DELETE_KEYS = {"client_request_id", "expected_version", "permanent"}
FORBIDDEN_KEYS = {"user_id", "space_key", "project_id", "kb_id"}


class PersonalNotesError(Exception):
    """业务错误：携带 HTTP 状态码、稳定错误码与可选附加字段。"""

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


@dataclass
class PersonalResult:
    status_code: int
    body: Dict[str, Any]
    replay: bool = False


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _format_iso(value: Optional[datetime]) -> Optional[str]:
    normalized = _ensure_utc(value)
    return normalized.isoformat() if normalized is not None else None


def _format_event_time(value: datetime, tz_name: str) -> str:
    normalized = _ensure_utc(value) or _utc_now()
    return normalized.astimezone(ZoneInfo(tz_name)).isoformat()


def _parse_timezone(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PersonalNotesError(400, "invalid_timezone", "timezone 必须是有效的 IANA 时区名称")
    name = value.strip()
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise PersonalNotesError(400, "invalid_timezone", f"无效的 IANA 时区：{name}")
    return name


def _parse_instant(value: Any, tz_name: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z") or text.endswith("z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            try:
                day = date.fromisoformat(text)
                parsed = datetime.combine(day, time.min)
            except ValueError:
                raise PersonalNotesError(400, "invalid_event_time", f"无效的时间格式：{value}")
    else:
        raise PersonalNotesError(400, "invalid_event_time", "event_time 必填且必须是 ISO 时间")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ZoneInfo(tz_name))
    return parsed.astimezone(timezone.utc)


def _local_date_bound_to_utc(day: date, tz_name: str, *, is_upper: bool) -> datetime:
    """把目标时区某日 00:00 转为 UTC，统一单日与区间筛选的日期边界规则。

    - 下界遇到极端正向时区（如 Asia/Shanghai 的 0001-01-01 00:00 换算后落到公元 0 年）
      收敛为 UTC 可表示最早时刻；
    - 上界遇到同样不可表示的边界则返回 400 invalid_range，而不是 500。
    """
    base = datetime.combine(day, time.min, tzinfo=ZoneInfo(tz_name))
    try:
        return base.astimezone(timezone.utc)
    except (OverflowError, ValueError):
        if not is_upper and day == date.min:
            # 极端正向时区下 0001-01-01 00:00 换算到 UTC 会落到公元 0 年：下界收敛为 UTC 可表示最早时刻
            return datetime.min.replace(tzinfo=timezone.utc)
        raise PersonalNotesError(400, "invalid_range", f"日期超出可表示范围：{day.isoformat()}") from None


def _parse_range_bound(value: Any, tz_name: str, *, is_to: bool) -> Optional[datetime]:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise PersonalNotesError(400, "invalid_range", "from/to 必须是 ISO 时间或日期")
    text = value.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        try:
            day = date.fromisoformat(text)
        except ValueError:
            raise PersonalNotesError(400, "invalid_range", f"无效的日期：{value}")
        # 半开区间 [from, to)：日期形式均按目标时区当日 00:00 解释，不擅自扩成包含次日
        return _local_date_bound_to_utc(day, tz_name, is_upper=is_to)
    return _parse_instant(text, tz_name)


def _validate_allowed_keys(payload: Any, allowed: set[str]) -> Dict[str, Any]:
    if payload is None:
        return {}
    if not isinstance(payload, dict):
        raise PersonalNotesError(400, "invalid_request", "请求体必须是 JSON 对象")
    forbidden = sorted(key for key in payload if key in FORBIDDEN_KEYS)
    if forbidden:
        raise PersonalNotesError(
            400,
            "invalid_request",
            "个人随笔接口不接受空间/归属覆盖字段：" + "、".join(forbidden),
        )
    unknown = sorted(key for key in payload if key not in allowed)
    if unknown:
        raise PersonalNotesError(400, "invalid_request", "存在未定义字段：" + "、".join(unknown))
    return payload


def _require_request_id(payload: Dict[str, Any]) -> str:
    value = payload.get("client_request_id")
    if not isinstance(value, str) or not value.strip():
        raise PersonalNotesError(400, "missing_client_request_id", "写请求必须提供 client_request_id")
    text = value.strip()
    if len(text) > MAX_REQUEST_ID:
        raise PersonalNotesError(400, "invalid_client_request_id", "client_request_id 过长")
    return text


def _validate_title(value: Any) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise PersonalNotesError(400, "invalid_title", "title 必须是字符串")
    text = value.strip()
    if len(text) > MAX_TITLE:
        raise PersonalNotesError(400, "invalid_title", f"title 不能超过 {MAX_TITLE} 字符")
    return text or None


def _validate_body(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PersonalNotesError(400, "invalid_body", "body 必须是非空字符串")
    if len(value) > MAX_BODY:
        raise PersonalNotesError(400, "body_too_large", f"body 不能超过 {MAX_BODY} 字符")
    return value


def normalize_tag(value: Any) -> str:
    if not isinstance(value, str):
        raise PersonalNotesError(400, "invalid_tags", "标签必须是字符串")
    normalized = unicodedata.normalize("NFKC", value)
    normalized = "".join(normalized.split()).lower()
    if len(normalized) > MAX_TAG_LEN:
        raise PersonalNotesError(400, "invalid_tags", f"单个标签不能超过 {MAX_TAG_LEN} 字符")
    return normalized


def normalize_tags(value: Any) -> List[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise PersonalNotesError(400, "invalid_tags", "tags 必须是字符串数组")
    if len(value) > MAX_TAGS:
        raise PersonalNotesError(400, "invalid_tags", f"标签最多 {MAX_TAGS} 个")
    result: List[str] = []
    for item in value:
        normalized = normalize_tag(item)
        if normalized and normalized not in result:
            result.append(normalized)
    return result


def _parse_expected_version(value: Any, *, required: bool = False) -> Optional[int]:
    if value is None:
        if required:
            raise PersonalNotesError(400, "invalid_expected_version", "expected_version 必填")
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise PersonalNotesError(400, "invalid_expected_version", "expected_version 必须是正整数")
    return value


def _request_digest(operation: str, target_id: str, payload: Dict[str, Any]) -> str:
    canonical_payload = {
        key: value for key, value in payload.items() if key != "client_request_id"
    }
    material = json.dumps(
        {"operation": operation, "target_id": target_id, "payload": canonical_payload},
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _encode_cursor(note: PersonalNote) -> str:
    raw = json.dumps(
        {
            "event_time": _format_iso(note.current_event_time),
            "id": note.id,
        },
        ensure_ascii=False,
        sort_keys=True,
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode_cursor(value: str) -> Tuple[datetime, str]:
    try:
        padded = value + "=" * (-len(value) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        event_time = _parse_instant(payload["event_time"], "UTC")
        note_id = str(payload["id"])
        if not note_id:
            raise ValueError("empty id")
        return event_time, note_id
    except PersonalNotesError:
        raise
    except Exception:
        raise PersonalNotesError(400, "invalid_cursor", "cursor 非法")


async def _load_note(
    db: Any, user_id: str, note_id: str, *, for_update: bool = False
) -> Optional[PersonalNote]:
    stmt = select(PersonalNote).where(
        PersonalNote.id == str(note_id),
        PersonalNote.user_id == str(user_id),
        PersonalNote.space_key == SPACE_KEY,
    )
    if for_update:
        try:
            stmt = stmt.with_for_update()
        except Exception:
            pass
    return await db.scalar(stmt)


async def _get_idempotency(
    db: Any, user_id: str, request_id: str
) -> Optional[PersonalNoteIdempotency]:
    return await db.scalar(
        select(PersonalNoteIdempotency).where(
            PersonalNoteIdempotency.user_id == str(user_id),
            PersonalNoteIdempotency.client_request_id == request_id,
        )
    )


async def _replay_or_conflict(
    db: Any,
    user_id: str,
    record: PersonalNoteIdempotency,
    operation: str,
    target_id: str,
    digest: str,
) -> PersonalResult:
    """按幂等记录的最小索引重建响应；绝不从幂等表读取正文。

    - 活动记录：按当前归属与记录中的修订号从主表重建响应；
    - 已软删除/待清理/已彻底删除：不返回任何标题/标签/正文，创建与修改重放返回 404；
    - 删除动作重放按当前删除状态返回最小状态体；
    - 历史错误重放只恢复错误码（版本冲突补当前版本号，不含敏感内容）。
    """
    if (
        record.operation != operation
        or record.target_id != target_id
        or record.request_digest != digest
    ):
        raise PersonalNotesError(
            409,
            "idempotency_conflict",
            "同一 client_request_id 不能用于不同的操作、目标或请求内容",
        )
    status_code = int(record.status_code)
    if status_code >= 400:
        code = str(record.error_code or "request_failed")
        if code == "version_conflict":
            note_ref = record.note_id or (target_id if target_id != "new" else None)
            note = await _load_note(db, user_id, note_ref) if note_ref else None
            extra: Dict[str, Any] = {}
            if note is not None and note.delete_state == "active":
                # 冲突重放必须回传当前版本，不能用记录时点的旧版本误导客户端再次冲突
                extra["current_version"] = int(note.current_revision)
            elif record.revision_version is not None:
                extra["current_version"] = int(record.revision_version)
            elif note is not None:
                extra["current_version"] = int(note.current_revision)
            if note is not None and note.updated_at is not None:
                extra["updated_at"] = _format_iso(note.updated_at)
            raise PersonalNotesError(
                409,
                "version_conflict",
                "随笔已有更新版本，请基于最新版本重试",
                extra,
            )
        raise PersonalNotesError(status_code, code, "请求失败")

    note_ref = record.note_id or (target_id if target_id != "new" else None)
    if not note_ref:
        raise PersonalNotesError(404, "not_found", "随笔不存在")
    note = await _load_note(db, user_id, note_ref)
    if note is None:
        raise PersonalNotesError(404, "not_found", "随笔不存在")

    if operation == "delete":
        if note.delete_state == "deleted":
            return PersonalResult(
                200,
                {
                    "note_id": note.id,
                    "delete_state": "deleted",
                    "purged": True,
                    "deleted_at": _format_iso(note.deleted_at),
                },
                replay=True,
            )
        if note.delete_state == "pending_cleanup":
            return PersonalResult(
                202,
                {
                    "note_id": note.id,
                    "delete_state": "pending_cleanup",
                    "deleted_at": _format_iso(note.deleted_at),
                },
                replay=True,
            )
        raise PersonalNotesError(404, "not_found", "随笔不存在")

    # create / update：仅活动记录可重建；待清理与已删除一律 404（不泄露正文）
    if note.delete_state != "active" or record.revision_version is None:
        raise PersonalNotesError(404, "not_found", "随笔不存在")
    revision = await db.scalar(
        select(PersonalNoteRevision).where(
            PersonalNoteRevision.note_id == note.id,
            PersonalNoteRevision.user_id == str(user_id),
            PersonalNoteRevision.version == int(record.revision_version),
        )
    )
    if revision is None:
        raise PersonalNotesError(404, "not_found", "随笔不存在")
    if int(note.current_revision) != int(record.revision_version):
        # 幂等重放时目标版本已不是当前版本：禁止返回「旧修订正文 + 新版本号」，
        # 否则客户端会把旧正文当作最新内容并可能覆盖后续版本。统一返回版本冲突。
        raise PersonalNotesError(
            409,
            "version_conflict",
            "随笔已有更新版本，请基于最新版本重试",
            {
                "current_version": int(note.current_revision),
                "updated_at": _format_iso(note.updated_at),
            },
        )
    return PersonalResult(200, _create_response(note, revision), replay=True)


def _idempotency_row(
    *,
    user_id: str,
    request_id: str,
    operation: str,
    target_id: str,
    digest: str,
    status_code: int,
    note_id: Optional[str] = None,
    revision_version: Optional[int] = None,
    error_code: Optional[str] = None,
) -> PersonalNoteIdempotency:
    return PersonalNoteIdempotency(
        id=str(uuid.uuid4()),
        user_id=str(user_id),
        client_request_id=request_id,
        operation=operation,
        target_id=target_id,
        request_digest=digest,
        status_code=status_code,
        note_id=note_id,
        revision_version=revision_version,
        error_code=error_code,
    )


async def _replace_tags(
    db: Any, user_id: str, note_id: str, version: int, tags: Iterable[str]
) -> None:
    await db.execute(
        delete(PersonalTag).where(
            PersonalTag.user_id == str(user_id),
            PersonalTag.note_id == str(note_id),
        )
    )
    for tag in tags:
        db.add(
            PersonalTag(
                id=str(uuid.uuid4()),
                user_id=str(user_id),
                tag_normalized=tag,
                note_id=str(note_id),
                revision_version=version,
            )
        )


def _revision_tags(revision: PersonalNoteRevision) -> List[str]:
    return list(revision.tags or [])


def _revision_full(revision: PersonalNoteRevision) -> Dict[str, Any]:
    tz_name = revision.timezone
    return {
        "id": revision.id,
        "note_id": revision.note_id,
        "version": int(revision.version),
        "parent_version": revision.parent_version,
        "title": revision.title,
        "body": revision.body,
        "event_time": _format_event_time(revision.event_time, tz_name),
        "timezone": tz_name,
        "tags": _revision_tags(revision),
        "source": revision.source,
        "created_at": _format_iso(revision.created_at),
    }


def _revision_summary(revision: PersonalNoteRevision) -> Dict[str, Any]:
    return {
        "version": int(revision.version),
        "parent_version": revision.parent_version,
        "title": revision.title,
        "event_time": _format_event_time(revision.event_time, revision.timezone),
        "timezone": revision.timezone,
        "tags": _revision_tags(revision),
        "source": revision.source,
        "created_at": _format_iso(revision.created_at),
        "content_chars": len(revision.body or ""),
    }


def _note_meta(note: PersonalNote) -> Dict[str, Any]:
    return {
        "id": note.id,
        "space_key": note.space_key,
        "current_version": int(note.current_revision),
        "created_at": _format_iso(note.created_at),
        "updated_at": _format_iso(note.updated_at),
        "delete_state": note.delete_state,
    }


def _note_summary(note: PersonalNote, revision: Optional[PersonalNoteRevision]) -> Dict[str, Any]:
    if note.delete_state == "pending_cleanup":
        return {
            "id": note.id,
            "delete_state": "pending_cleanup",
            "deleted_at": _format_iso(note.deleted_at),
            "version": int(note.current_revision),
        }
    if revision is None:
        return _note_meta(note)
    return {
        "id": note.id,
        "space_key": note.space_key,
        "title": revision.title,
        "event_time": _format_event_time(revision.event_time, revision.timezone),
        "timezone": revision.timezone,
        "tags": _revision_tags(revision),
        "current_version": int(note.current_revision),
        "created_at": _format_iso(note.created_at),
        "updated_at": _format_iso(note.updated_at),
        "delete_state": note.delete_state,
    }


def _create_response(note: PersonalNote, revision: PersonalNoteRevision) -> Dict[str, Any]:
    return {"note": _note_meta(note), "revision": _revision_full(revision)}


async def _commit_with_idempotency_replay(
    db: Any,
    *,
    user_id: str,
    request_id: str,
    operation: str,
    target_id: str,
    digest: str,
) -> Optional[PersonalResult]:
    """提交并在并发重复请求触发唯一约束时回滚后重放/报冲突。"""
    try:
        await db.commit()
        return None
    except IntegrityError:
        await db.rollback()
        existing = await _get_idempotency(db, user_id, request_id)
        if existing is not None:
            return await _replay_or_conflict(db, user_id, existing, operation, target_id, digest)
        raise


async def create_note(db: Any, *, user_id: str, payload: Any) -> PersonalResult:
    data = _validate_allowed_keys(payload, CREATE_KEYS)
    request_id = _require_request_id(data)
    tz_name = _parse_timezone(data.get("timezone"))
    event_time = _parse_instant(data.get("event_time"), tz_name)
    title = _validate_title(data.get("title"))
    body = _validate_body(data.get("body"))
    tags = normalize_tags(data.get("tags"))
    source = data.get("source") or "create"
    if source not in ("create", "edit", "import"):
        raise PersonalNotesError(400, "invalid_source", "source 必须是 create/edit/import")
    target_id = "new"
    digest = _request_digest("create", target_id, data)
    existing = await _get_idempotency(db, user_id, request_id)
    if existing is not None:
        return await _replay_or_conflict(db, user_id, existing, "create", target_id, digest)

    now = _utc_now()
    note_id = str(uuid.uuid4())
    revision_id = str(uuid.uuid4())
    note = PersonalNote(
        id=note_id,
        user_id=str(user_id),
        space_key=SPACE_KEY,
        current_revision=1,
        current_event_time=event_time,
        current_timezone=tz_name,
        created_at=now,
        updated_at=now,
        delete_state="active",
        cleanup_attempts=0,
        create_request_id=request_id,
    )
    revision = PersonalNoteRevision(
        id=revision_id,
        note_id=note_id,
        user_id=str(user_id),
        version=1,
        parent_version=None,
        title=title,
        body=body,
        event_time=event_time,
        timezone=tz_name,
        tags=tags,
        source=source,
        client_request_id=request_id,
        created_at=now,
    )
    body_payload = _create_response(note, revision)
    db.add(note)
    await db.flush()
    db.add(revision)
    await _replace_tags(db, user_id, note_id, 1, tags)
    db.add(
        _idempotency_row(
            user_id=user_id,
            request_id=request_id,
            operation="create",
            target_id=target_id,
            digest=digest,
            status_code=201,
            note_id=note_id,
            revision_version=1,
        )
    )
    replay = await _commit_with_idempotency_replay(
        db,
        user_id=user_id,
        request_id=request_id,
        operation="create",
        target_id=target_id,
        digest=digest,
    )
    if replay is not None:
        return replay
    return PersonalResult(201, body_payload, False)


async def update_note(db: Any, *, user_id: str, note_id: str, payload: Any) -> PersonalResult:
    data = _validate_allowed_keys(payload, UPDATE_KEYS)
    request_id = _require_request_id(data)
    expected_version = _parse_expected_version(data.get("expected_version"), required=True)
    assert expected_version is not None
    target_id = str(note_id)
    digest = _request_digest("update", target_id, data)
    existing = await _get_idempotency(db, user_id, request_id)
    if existing is not None:
        return await _replay_or_conflict(db, user_id, existing, "update", target_id, digest)

    note = await _load_note(db, user_id, note_id, for_update=True)
    if note is None or note.delete_state != "active":
        raise PersonalNotesError(404, "not_found", "随笔不存在")
    if expected_version != int(note.current_revision):
        conflict_body = {
            "code": "version_conflict",
            "message": "随笔已有更新版本，请基于最新版本重试",
            "current_version": int(note.current_revision),
            "updated_at": _format_iso(note.updated_at),
        }
        db.add(
            _idempotency_row(
                user_id=user_id,
                request_id=request_id,
                operation="update",
                target_id=target_id,
                digest=digest,
                status_code=409,
                note_id=note.id,
                revision_version=int(note.current_revision),
                error_code="version_conflict",
            )
        )
        replay = await _commit_with_idempotency_replay(
            db,
            user_id=user_id,
            request_id=request_id,
            operation="update",
            target_id=target_id,
            digest=digest,
        )
        if replay is not None:
            return replay
        raise PersonalNotesError(
            409,
            "version_conflict",
            conflict_body["message"],
            {
                "current_version": conflict_body["current_version"],
                "updated_at": conflict_body["updated_at"],
            },
        )

    current = await db.scalar(
        select(PersonalNoteRevision).where(
            PersonalNoteRevision.note_id == note.id,
            PersonalNoteRevision.user_id == str(user_id),
            PersonalNoteRevision.version == int(note.current_revision),
        )
    )
    if current is None:
        raise PersonalNotesError(404, "not_found", "随笔当前修订不存在")

    next_title = current.title
    next_body = current.body
    next_event_time = current.event_time
    next_timezone = current.timezone
    next_tags = _revision_tags(current)
    changed = False

    if "title" in data:
        candidate = _validate_title(data.get("title"))
        if candidate != next_title:
            next_title = candidate
            changed = True
    if "body" in data:
        candidate = _validate_body(data.get("body"))
        if candidate != next_body:
            next_body = candidate
            changed = True
    if "timezone" in data:
        candidate_tz = _parse_timezone(data.get("timezone"))
        if candidate_tz != next_timezone:
            next_timezone = candidate_tz
            changed = True
    if "event_time" in data:
        candidate_time = _parse_instant(data.get("event_time"), next_timezone)
        if candidate_time != _ensure_utc(next_event_time):
            next_event_time = candidate_time
            changed = True
    if "tags" in data:
        candidate_tags = normalize_tags(data.get("tags"))
        if candidate_tags != next_tags:
            next_tags = candidate_tags
            changed = True
    if not changed:
        raise PersonalNotesError(400, "no_changes", "没有任何可更新的字段变化")

    now = _utc_now()
    next_version = int(note.current_revision) + 1
    revision = PersonalNoteRevision(
        id=str(uuid.uuid4()),
        note_id=note.id,
        user_id=str(user_id),
        version=next_version,
        parent_version=int(note.current_revision),
        title=next_title,
        body=next_body,
        event_time=next_event_time,
        timezone=next_timezone,
        tags=next_tags,
        source="edit",
        client_request_id=request_id,
        created_at=now,
    )
    note.current_revision = next_version
    note.current_event_time = next_event_time
    note.current_timezone = next_timezone
    note.updated_at = now
    db.add(revision)
    await _replace_tags(db, user_id, note.id, next_version, next_tags)
    body_payload = _create_response(note, revision)
    db.add(
        _idempotency_row(
            user_id=user_id,
            request_id=request_id,
            operation="update",
            target_id=target_id,
            digest=digest,
            status_code=200,
            note_id=note.id,
            revision_version=next_version,
        )
    )
    try:
        replay = await _commit_with_idempotency_replay(
            db,
            user_id=user_id,
            request_id=request_id,
            operation="update",
            target_id=target_id,
            digest=digest,
        )
    except IntegrityError:
        await db.rollback()
        latest = await _load_note(db, user_id, note_id)
        if latest is not None and int(latest.current_revision) != expected_version:
            raise PersonalNotesError(
                409,
                "version_conflict",
                "随笔已有更新版本，请基于最新版本重试",
                {
                    "current_version": int(latest.current_revision),
                    "updated_at": _format_iso(latest.updated_at),
                },
            )
        raise
    if replay is not None:
        return replay
    return PersonalResult(200, body_payload, False)


async def delete_note(db: Any, *, user_id: str, note_id: str, payload: Any) -> PersonalResult:
    data = _validate_allowed_keys(payload, DELETE_KEYS)
    request_id = _require_request_id(data)
    expected_version = _parse_expected_version(data.get("expected_version"), required=False)
    permanent = data.get("permanent", False)
    if not isinstance(permanent, bool):
        raise PersonalNotesError(400, "invalid_request", "permanent 必须是布尔值")
    target_id = str(note_id)
    digest = _request_digest("delete", target_id, data)
    existing = await _get_idempotency(db, user_id, request_id)
    if existing is not None:
        return await _replay_or_conflict(db, user_id, existing, "delete", target_id, digest)

    note = await _load_note(db, user_id, note_id, for_update=True)
    if note is None or note.delete_state == "deleted":
        raise PersonalNotesError(404, "not_found", "随笔不存在")
    if expected_version is not None and expected_version != int(note.current_revision):
        conflict_body = {
            "code": "version_conflict",
            "message": "随笔已有更新版本，请基于最新版本重试",
            "current_version": int(note.current_revision),
            "updated_at": _format_iso(note.updated_at),
        }
        db.add(
            _idempotency_row(
                user_id=user_id,
                request_id=request_id,
                operation="delete",
                target_id=target_id,
                digest=digest,
                status_code=409,
                note_id=note.id,
                revision_version=int(note.current_revision),
                error_code="version_conflict",
            )
        )
        replay = await _commit_with_idempotency_replay(
            db,
            user_id=user_id,
            request_id=request_id,
            operation="delete",
            target_id=target_id,
            digest=digest,
        )
        if replay is not None:
            return replay
        raise PersonalNotesError(
            409,
            "version_conflict",
            conflict_body["message"],
            {
                "current_version": conflict_body["current_version"],
                "updated_at": conflict_body["updated_at"],
            },
        )

    now = _utc_now()
    # P1-04：随笔删除即让全部活跃/上传中附件进入待清理，内容接口立刻 404
    from src.services.personal_attachment_service import mark_note_attachments_pending_cleanup

    await mark_note_attachments_pending_cleanup(
        db, user_id=str(user_id), note_id=note.id, now=now
    )
    if permanent:
        note.delete_state = "deleted"
        note.deleted_at = note.deleted_at or now
        note.purged_at = now
        note.current_revision = 0
        note.updated_at = now
        await db.execute(
            delete(PersonalTag).where(
                PersonalTag.user_id == str(user_id), PersonalTag.note_id == note.id
            )
        )
        await db.execute(
            delete(PersonalNoteRevision).where(
                PersonalNoteRevision.user_id == str(user_id),
                PersonalNoteRevision.note_id == note.id,
            )
        )
        body_payload = {
            "note_id": note.id,
            "delete_state": "deleted",
            "purged": True,
            "deleted_at": _format_iso(note.deleted_at),
        }
        status_code = 200
    else:
        if note.delete_state != "pending_cleanup":
            note.delete_state = "pending_cleanup"
            note.deleted_at = now
            note.updated_at = now
            await db.execute(
                delete(PersonalTag).where(
                    PersonalTag.user_id == str(user_id), PersonalTag.note_id == note.id
                )
            )
        body_payload = {
            "note_id": note.id,
            "delete_state": "pending_cleanup",
            "deleted_at": _format_iso(note.deleted_at),
        }
        status_code = 202
    # A1b：删除事务内同步让所有引用该笔记的快照整批失效（权威标记），
    # 详情/分页/幂等重放/账号导出/生成前复核统一以 invalidated_at 判定，
    # 不再依赖“是否先读过详情”的读取顺序。惰性导入避免服务间循环依赖。
    from src.services.personal_memory_service import invalidate_snapshots_for_note

    invalidation = await invalidate_snapshots_for_note(
        db,
        user_id=str(user_id),
        note_id=note.id,
        reason="source_deleted",
        now=now,
    )
    # R1/R2：响应状态与派生清理实际结果对齐；笔记行/修订已删（purged 指笔记本体），
    # 但关联写作若 failed/pending_decision/pending，必须显式提示，不能声称全部彻底清理。
    writing_cleanup = (invalidation or {}).get("writing_cleanup") or []
    unfinished = [
        item for item in writing_cleanup if item.get("status") in {"failed", "pending_decision", "pending"}
    ]
    body_payload["derived_cleanup"] = {
        "snapshots_invalidated": int((invalidation or {}).get("marked") or 0),
        "writings": writing_cleanup,
        "all_derived_cleanup_complete": not unfinished,
    }
    if unfinished:
        body_payload["derived_cleanup_warning"] = (
            "笔记已删除，但部分关联作品的自动摘录清理未完成或等待显式决定；"
            "读取已立即脱敏，可在作品页重试清理或选择独立保留。"
        )
    db.add(
        _idempotency_row(
            user_id=user_id,
            request_id=request_id,
            operation="delete",
            target_id=target_id,
            digest=digest,
            status_code=status_code,
            note_id=note.id,
            revision_version=int(note.current_revision) if status_code == 202 else 0,
        )
    )
    replay = await _commit_with_idempotency_replay(
        db,
        user_id=user_id,
        request_id=request_id,
        operation="delete",
        target_id=target_id,
        digest=digest,
    )
    if replay is not None:
        return replay
    return PersonalResult(status_code, body_payload, False)


async def purge_pending_cleanup_note(db: Any, *, user_id: str, note_id: str) -> bool:
    """把待清理随笔彻底清理为 deleted；失败回滚并保持 pending_cleanup 供重试。"""
    note = await _load_note(db, user_id, note_id, for_update=True)
    if note is None or note.delete_state != "pending_cleanup":
        return False
    now = _utc_now()
    try:
        await db.execute(
            delete(PersonalTag).where(
                PersonalTag.user_id == str(user_id), PersonalTag.note_id == note.id
            )
        )
        await db.execute(
            delete(PersonalNoteRevision).where(
                PersonalNoteRevision.user_id == str(user_id),
                PersonalNoteRevision.note_id == note.id,
            )
        )
        note.delete_state = "deleted"
        note.purged_at = now
        note.updated_at = now
        note.cleanup_attempts = int(note.cleanup_attempts or 0) + 1
        note.cleanup_last_attempt_at = now
        note.cleanup_last_error = None
        note.current_revision = 0
        # A1b：后台彻底清理路径同样兜底标记关联快照（软删时通常已标记，此处幂等）。
        from src.services.personal_memory_service import invalidate_snapshots_for_note

        await invalidate_snapshots_for_note(
            db,
            user_id=str(user_id),
            note_id=note_id,
            reason="source_deleted",
            now=now,
        )
        await db.commit()
        return True
    except Exception:
        await db.rollback()
        raise


# 待清理任务闭环（P1）：持久化队列即 personal_notes.delete_state='pending_cleanup'，
# 进程重启后重新扫描即可恢复；失败记录次数/类别并指数退避重试，绝不写入正文。
CLEANUP_INTERVAL_S = 5.0
CLEANUP_BATCH_LIMIT = 20
CLEANUP_BACKOFF_BASE_S = 2.0
CLEANUP_BACKOFF_MAX_S = 300.0
CLEANUP_BACKOFF_EXP_CAP = 10


def _cleanup_backoff_seconds(attempts: int) -> float:
    if attempts <= 0:
        return 0.0
    return min(CLEANUP_BACKOFF_BASE_S * (2 ** min(attempts - 1, CLEANUP_BACKOFF_EXP_CAP)), CLEANUP_BACKOFF_MAX_S)


def _cleanup_due_condition(current: datetime) -> Any:
    """Portable SQL 条件：只在「到期」记录中选取，避免队首大量退避任务饿死新任务。"""
    conditions = [PersonalNote.cleanup_last_attempt_at.is_(None)]
    conditions.append(
        and_(
            or_(PersonalNote.cleanup_attempts.is_(None), PersonalNote.cleanup_attempts <= 0),
            PersonalNote.cleanup_last_attempt_at <= current,
        )
    )
    for attempts in range(1, CLEANUP_BACKOFF_EXP_CAP + 1):
        cutoff = current - timedelta(seconds=_cleanup_backoff_seconds(attempts))
        conditions.append(
            and_(PersonalNote.cleanup_attempts == attempts, PersonalNote.cleanup_last_attempt_at <= cutoff)
        )
    max_cutoff = current - timedelta(seconds=_cleanup_backoff_seconds(CLEANUP_BACKOFF_EXP_CAP + 1))
    conditions.append(
        and_(
            PersonalNote.cleanup_attempts >= CLEANUP_BACKOFF_EXP_CAP + 1,
            PersonalNote.cleanup_last_attempt_at <= max_cutoff,
        )
    )
    return or_(*conditions)


async def _record_cleanup_failure(
    session_factory: Any,
    *,
    user_id: str,
    note_id: str,
    error_class: str,
    attempted_at: datetime,
) -> None:
    """失败计数单独事务落库，保证重试退避与可见状态可持久恢复。"""
    try:
        async with session_factory() as db:
            note = await _load_note(db, user_id, note_id, for_update=True)
            if note is None or note.delete_state != "pending_cleanup":
                return
            note.cleanup_attempts = int(note.cleanup_attempts or 0) + 1
            note.cleanup_last_attempt_at = attempted_at
            # 只记异常类别，绝不记消息（可能含被清理内容）
            note.cleanup_last_error = (error_class or "Exception")[:120]
            note.updated_at = attempted_at
            await db.commit()
    except Exception:
        # 失败计数本身失败不阻塞下一轮扫描
        pass


async def run_pending_cleanup_once(
    session_factory: Any,
    *,
    limit: int = CLEANUP_BATCH_LIMIT,
    now: Optional[datetime] = None,
) -> Dict[str, int]:
    """扫描并清理到期的 pending_cleanup 随笔（后台任务单轮）。

    到期规则：从未尝试或距上次尝试超过指数退避；已 deleted 的记录不重复处理。
    每条记录独立事务，单条失败不影响同批其他记录。
    """
    current = _ensure_utc(now) or _utc_now()
    async with session_factory() as db:
        rows = list(
            (
                await db.execute(
                    select(
                        PersonalNote.id,
                        PersonalNote.user_id,
                        PersonalNote.cleanup_attempts,
                        PersonalNote.cleanup_last_attempt_at,
                    )
                    .where(PersonalNote.delete_state == "pending_cleanup")
                    .where(_cleanup_due_condition(current))
                    .order_by(PersonalNote.deleted_at.asc(), PersonalNote.id.asc())
                    .limit(limit)
                )
            ).all()
        )
    due: List[Tuple[str, str]] = []
    for note_id, user_id, attempts, last_attempt_at in rows:
        last_dt = _ensure_utc(last_attempt_at)
        if last_dt is not None:
            backoff = _cleanup_backoff_seconds(int(attempts or 0))
            if current < last_dt + timedelta(seconds=backoff):
                continue
        due.append((str(note_id), str(user_id)))

    purged = 0
    failed = 0
    for note_id, user_id in due:
        try:
            async with session_factory() as db:
                did = await purge_pending_cleanup_note(
                    db, user_id=user_id, note_id=note_id
                )
            if did:
                purged += 1
        except Exception as exc:  # noqa: BLE001 —— 单条失败进入重试
            failed += 1
            await _record_cleanup_failure(
                session_factory,
                user_id=user_id,
                note_id=note_id,
                error_class=type(exc).__name__,
                attempted_at=current,
            )
    # P1-04：同一后台周期顺带清理到期附件对象、元数据与过期上传占位
    attachment_summary: Dict[str, int] = {"deleted": 0, "failed": 0}
    try:
        from src.services.personal_attachment_service import (
            cleanup_expired_upload_placeholders,
            cleanup_pending_attachments,
        )

        async with session_factory() as db:
            att_result = await cleanup_pending_attachments(db, limit=limit, now=current)
            expired = await cleanup_expired_upload_placeholders(db, limit=limit, now=current)
            attachment_summary = {
                "deleted": int(att_result.get("deleted", 0)),
                "failed": int(att_result.get("failed", 0)),
                "expired": int(expired.get("reclaimed", 0)),
            }
    except Exception:  # noqa: BLE001
        pass
    # 账号注销遗留的私有对象清理任务（独立于已删除的用户/笔记/附件行，重启后可重试）
    account_cleanup_summary: Dict[str, int] = {
        "processed": 0,
        "cleaned": 0,
        "failed": 0,
        "skipped": 0,
    }
    try:
        from src.services.personal_cleanup_service import run_pending_account_cleanup_once

        async with session_factory() as db:
            account_cleanup_summary = await run_pending_account_cleanup_once(
                db, limit=limit, now=current
            )
    except Exception:  # noqa: BLE001
        pass
    return {
        "scanned": len(rows),
        "due": len(due),
        "purged": purged,
        "failed": failed,
        "attachments": attachment_summary,
        "account_cleanup": account_cleanup_summary,
    }


async def periodic_personal_notes_cleanup(
    interval_s: float = CLEANUP_INTERVAL_S,
    *,
    session_factory: Any = None,
) -> None:
    """后台周期清理个人随笔待清理记录；任何失败仅告警，不退出循环。"""
    import asyncio

    if session_factory is None:
        from src.database import async_session_maker as session_factory

    interval = max(0.05, float(interval_s or CLEANUP_INTERVAL_S))
    while True:
        await asyncio.sleep(interval)
        try:
            await run_pending_cleanup_once(session_factory)
        except Exception as exc:  # noqa: BLE001
            logger = logging.getLogger("rag_system")
            logger.warning(
                "个人随笔待清理任务本轮扫描失败，下轮重试: %s", type(exc).__name__
            )


async def list_notes(
    db: Any,
    *,
    user_id: str,
    cursor: Optional[str] = None,
    limit: Any = DEFAULT_LIMIT,
    from_value: Optional[str] = None,
    to_value: Optional[str] = None,
    tz: Optional[str] = None,
    tag: Optional[str] = None,
    q: Optional[str] = None,
    include_deleted: bool = False,
) -> Dict[str, Any]:
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > MAX_LIMIT:
        raise PersonalNotesError(400, "invalid_limit", f"limit 必须在 1..{MAX_LIMIT} 之间")
    tz_name = _parse_timezone(tz or "UTC")
    from_dt = _parse_range_bound(from_value, tz_name, is_to=False)
    to_dt = _parse_range_bound(to_value, tz_name, is_to=True)
    tag_value = normalize_tag(tag) if tag is not None and tag != "" else None
    query_text = q.strip() if isinstance(q, str) else ""

    stmt = select(PersonalNote).where(
        PersonalNote.user_id == str(user_id),
        PersonalNote.space_key == SPACE_KEY,
    )
    if include_deleted:
        stmt = stmt.where(PersonalNote.delete_state.in_(["active", "pending_cleanup"]))
    else:
        stmt = stmt.where(PersonalNote.delete_state == "active")
    if from_dt is not None:
        stmt = stmt.where(PersonalNote.current_event_time >= from_dt)
    if to_dt is not None:
        stmt = stmt.where(PersonalNote.current_event_time < to_dt)
    if tag_value:
        stmt = stmt.where(
            exists().where(
                PersonalTag.user_id == str(user_id),
                PersonalTag.note_id == PersonalNote.id,
                PersonalTag.tag_normalized == tag_value,
            )
        )
    if query_text:
        stmt = stmt.where(PersonalNote.delete_state == "active")
        escaped = (
            query_text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        )
        pattern = f"%{escaped}%"
        stmt = stmt.join(
            PersonalNoteRevision,
            and_(
                PersonalNoteRevision.note_id == PersonalNote.id,
                PersonalNoteRevision.user_id == str(user_id),
                PersonalNoteRevision.version == PersonalNote.current_revision,
            ),
        ).where(
            or_(
                PersonalNoteRevision.title.ilike(pattern, escape="\\"),
                PersonalNoteRevision.body.ilike(pattern, escape="\\"),
            )
        )
    if cursor:
        cursor_time, cursor_id = _decode_cursor(cursor)
        stmt = stmt.where(
            or_(
                PersonalNote.current_event_time < cursor_time,
                and_(
                    PersonalNote.current_event_time == cursor_time,
                    PersonalNote.id < cursor_id,
                ),
            )
        )
    stmt = stmt.order_by(
        PersonalNote.current_event_time.desc(), PersonalNote.id.desc()
    ).limit(limit + 1)
    rows = list((await db.execute(stmt)).scalars().all())
    has_more = len(rows) > limit
    page = rows[:limit]
    active_ids = [note.id for note in page if note.delete_state == "active"]
    revision_map: Dict[str, PersonalNoteRevision] = {}
    if active_ids:
        revisions = (
            await db.execute(
                select(PersonalNoteRevision).where(
                    PersonalNoteRevision.user_id == str(user_id),
                    PersonalNoteRevision.note_id.in_(active_ids),
                )
            )
        ).scalars().all()
        versions = {note.id: int(note.current_revision) for note in page}
        for revision in revisions:
            if int(revision.version) == versions.get(revision.note_id):
                revision_map[revision.note_id] = revision
    items = [
        _note_summary(note, revision_map.get(note.id))
        for note in page
    ]
    next_cursor = _encode_cursor(page[-1]) if has_more and page else None
    return {
        "items": items,
        "next_cursor": next_cursor,
        "tz": tz_name,
        "range": {
            "from": _format_iso(from_dt),
            "to": _format_iso(to_dt),
        },
    }


async def get_note_detail(db: Any, *, user_id: str, note_id: str) -> Dict[str, Any]:
    note = await _load_note(db, user_id, note_id)
    if note is None or note.delete_state == "deleted":
        raise PersonalNotesError(404, "not_found", "随笔不存在")
    if note.delete_state == "pending_cleanup":
        return {
            "note_id": note.id,
            "delete_state": "pending_cleanup",
            "deleted_at": _format_iso(note.deleted_at),
            "version": int(note.current_revision),
        }
    revisions = list(
        (
            await db.execute(
                select(PersonalNoteRevision)
                .where(
                    PersonalNoteRevision.user_id == str(user_id),
                    PersonalNoteRevision.note_id == note.id,
                )
                .order_by(PersonalNoteRevision.version.desc())
            )
        ).scalars().all()
    )
    current = next(
        (rev for rev in revisions if int(rev.version) == int(note.current_revision)), None
    )
    if current is None:
        raise PersonalNotesError(404, "not_found", "随笔不存在")
    return {
        "note": _note_meta(note),
        "current_revision": _revision_full(current),
        "revisions": [_revision_summary(rev) for rev in revisions],
    }


async def get_note_revision(
    db: Any, *, user_id: str, note_id: str, version: int
) -> Dict[str, Any]:
    note = await _load_note(db, user_id, note_id)
    if note is None or note.delete_state != "active":
        raise PersonalNotesError(404, "not_found", "随笔不存在")
    revision = await db.scalar(
        select(PersonalNoteRevision).where(
            PersonalNoteRevision.note_id == note.id,
            PersonalNoteRevision.user_id == str(user_id),
            PersonalNoteRevision.version == int(version),
        )
    )
    if revision is None:
        raise PersonalNotesError(404, "not_found", "随笔不存在")
    return _revision_full(revision)


async def export_notes(db: Any, *, user_id: str, fmt: str = "json") -> Dict[str, Any] | str:
    if fmt not in ("json", "markdown"):
        raise PersonalNotesError(400, "invalid_format", "format 仅支持 json 或 markdown")
    notes = list(
        (
            await db.execute(
                select(PersonalNote)
                .where(
                    PersonalNote.user_id == str(user_id),
                    PersonalNote.space_key == SPACE_KEY,
                    PersonalNote.delete_state == "active",
                )
                .order_by(PersonalNote.current_event_time.desc(), PersonalNote.id.desc())
            )
        ).scalars().all()
    )
    note_ids = [note.id for note in notes]
    revisions_by_note: Dict[str, List[PersonalNoteRevision]] = {}
    if note_ids:
        revisions = (
            await db.execute(
                select(PersonalNoteRevision)
                .where(
                    PersonalNoteRevision.user_id == str(user_id),
                    PersonalNoteRevision.note_id.in_(note_ids),
                )
                .order_by(PersonalNoteRevision.version.asc())
            )
        ).scalars().all()
        for revision in revisions:
            revisions_by_note.setdefault(revision.note_id, []).append(revision)
    exported_at = _format_iso(_utc_now())
    if fmt == "json":
        return {
            "format": "json",
            "export_scope": "library",
            "mode": "full_library",
            "exported_at": exported_at,
            "user_id": str(user_id),
            "notes": [
                {
                    "id": note.id,
                    "space_key": note.space_key,
                    "current_version": int(note.current_revision),
                    "created_at": _format_iso(note.created_at),
                    "updated_at": _format_iso(note.updated_at),
                    "revisions": [
                        _revision_full(revision)
                        for revision in revisions_by_note.get(note.id, [])
                    ],
                    "tags": sorted(
                        {
                            tag
                            for revision in revisions_by_note.get(note.id, [])
                            for tag in _revision_tags(revision)
                        }
                    ),
                }
                for note in notes
            ],
        }
    lines = ["# 个人随笔导出（整库，含全部历史修订）", "", "导出范围：整库（非选集）", f"导出时间：{exported_at}", ""]
    if not notes:
        lines.append("（暂无随笔）")
        return "\n".join(lines) + "\n"
    for note in notes:
        revisions = revisions_by_note.get(note.id, [])
        current = next(
            (rev for rev in revisions if int(rev.version) == int(note.current_revision)),
            revisions[-1] if revisions else None,
        )
        title = (current.title if current and current.title else "未命名随笔")
        lines.append(f"## {title}")
        lines.append("")
        if current is not None:
            lines.append(f"- 事件时间：{_format_event_time(current.event_time, current.timezone)}")
            lines.append(f"- 时区：{current.timezone}")
            lines.append(f"- 标签：{('、'.join(_revision_tags(current))) or '（无）'}")
            lines.append("")
        for revision in revisions:
            lines.append(
                f"### 版本 {revision.version}（{_format_iso(revision.created_at)}）"
            )
            lines.append("")
            lines.append(revision.body or "")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"



# ---------------------------------------------------------------------------
# P1-03 B 线：素材筛选、排除、预览与选集导出（与整库导出显式区分）
# ---------------------------------------------------------------------------

MATERIAL_MAX_ITEMS = 500
_MATERIAL_ALLOWED_KEYS = {
    "from", "to", "date", "timezone", "tags", "tag_mode", "q",
    "include_note_ids", "exclude_note_ids", "order",
}
_WORD_COUNT_DEFINITION = "字数 = 汉字字符数 + 英文/数字词数；另给 non_ws_char_count（不含空白字符数）与 char_count（含空白总字符数）"


def _count_text_metrics(text: str) -> Dict[str, int]:
    text = text or ""
    cjk_count = len(re.findall(r"[\u3400-\u4dbf\u4e00-\u9fff]", text))
    alnum_words = len(re.findall(r"[A-Za-z0-9]+(?:[.'’\-][A-Za-z0-9]+)*", text))
    non_ws = sum(1 for ch in text if not ch.isspace())
    return {
        "word_count": cjk_count + alnum_words,
        "char_count": len(text),
        "non_ws_char_count": non_ws,
    }


def _validate_note_id_list(value: Any, field: str) -> Optional[List[str]]:
    if value is None:
        return None
    if not isinstance(value, list):
        raise PersonalNotesError(400, "invalid_selection", f"{field} 必须是字符串数组")
    if len(value) > MATERIAL_MAX_ITEMS * 2:
        raise PersonalNotesError(400, "invalid_selection", f"{field} 数量过多")
    result: List[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip() or len(item.strip()) > 64:
            raise PersonalNotesError(400, "invalid_selection", f"{field} 含非法 ID")
        s = item.strip()
        if s not in result:
            result.append(s)
    return result


def _normalize_material_params(payload: Any) -> Dict[str, Any]:
    data = _validate_allowed_keys(payload, _MATERIAL_ALLOWED_KEYS)
    tz_name = _parse_timezone(data.get("timezone") or "UTC")
    date_value = data.get("date")
    from_raw = data.get("from")
    to_raw = data.get("to")
    if date_value is not None and (from_raw is not None or to_raw is not None):
        raise PersonalNotesError(400, "invalid_range", "date（单日）与 from/to（区间）不能同时指定")
    if date_value is not None:
        if not isinstance(date_value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_value.strip()):
            raise PersonalNotesError(400, "invalid_range", "date 必须是 YYYY-MM-DD")
        try:
            day = date.fromisoformat(date_value.strip())
        except ValueError:
            raise PersonalNotesError(400, "invalid_range", "date 不是有效日历日期") from None
        from_dt = _local_date_bound_to_utc(day, tz_name, is_upper=False)
        if day == date.max:
            # 9999-12-31 没有可表示的次日（旧实现 toordinal()+1 越界 → 500）。
            # 单日筛选语义等价于开放上界 [该日 00:00, +∞)，与区间筛选 to=None 的既有路径一致。
            to_dt = None
        else:
            next_day = day.fromordinal(day.toordinal() + 1)
            to_dt = _local_date_bound_to_utc(next_day, tz_name, is_upper=True)
    else:
        from_dt = _parse_range_bound(from_raw, tz_name, is_to=False)
        to_dt = _parse_range_bound(to_raw, tz_name, is_to=True)
    if from_dt is not None and to_dt is not None and from_dt > to_dt:
        raise PersonalNotesError(400, "invalid_range", "from 不能晚于 to")

    tags = normalize_tags(data.get("tags")) if data.get("tags") is not None else []
    tag_mode = data.get("tag_mode", "any")
    if tag_mode not in ("any", "all"):
        raise PersonalNotesError(400, "invalid_tags", "tag_mode 仅支持 any 或 all")
    q_raw = data.get("q")
    if q_raw is not None and not isinstance(q_raw, str):
        raise PersonalNotesError(400, "invalid_request", "q 必须是字符串")
    q_text = (q_raw or "").strip()
    if len(q_text) > 200:
        raise PersonalNotesError(400, "invalid_request", "q 不能超过 200 字符")
    include_ids = _validate_note_id_list(data.get("include_note_ids"), "include_note_ids")
    exclude_ids = _validate_note_id_list(data.get("exclude_note_ids"), "exclude_note_ids") or []
    order = data.get("order", "asc")
    if order not in ("asc", "desc"):
        raise PersonalNotesError(400, "invalid_request", "order 仅支持 asc 或 desc")

    return {
        "tz_name": tz_name,
        "from_dt": from_dt,
        "to_dt": to_dt,
        "date_value": date_value.strip() if isinstance(date_value, str) else None,
        "tags": tags,
        "tag_mode": tag_mode,
        "q": q_text,
        "include_ids": include_ids,
        "exclude_ids": exclude_ids,
        "order": order,
    }


async def _build_material_selection(db: Any, *, user_id: str, payload: Any) -> Dict[str, Any]:
    p = _normalize_material_params(payload)
    uid = str(user_id)
    include_ids = p["include_ids"]
    exclude_ids = p["exclude_ids"]
    exclude_set = set(exclude_ids)

    # 显式传入（包含或排除）的所有 ID 必须归属当前账号，防止跨账号探测或静默漏排
    requested_ids = sorted(set(include_ids or []) | set(exclude_ids))
    state_by_id: Dict[str, str] = {}
    if requested_ids:
        rows = (
            await db.execute(
                select(PersonalNote.id, PersonalNote.delete_state).where(
                    PersonalNote.user_id == uid,
                    PersonalNote.space_key == SPACE_KEY,
                    PersonalNote.id.in_(requested_ids),
                )
            )
        ).all()
        state_by_id = {row[0]: row[1] for row in rows}
        if set(requested_ids) - set(state_by_id.keys()):
            raise PersonalNotesError(404, "not_found", "指定排除/包含的随笔不存在或不属于当前账号")
    # 显式包含的笔记必须是活动状态；已删除笔记不可作为素材被点名包含
    if include_ids:
        for nid in include_ids:
            if state_by_id.get(nid) != "active":
                raise PersonalNotesError(404, "not_found", "指定包含的随笔不存在或已删除")

    stmt = select(PersonalNote).where(
        PersonalNote.user_id == uid,
        PersonalNote.space_key == SPACE_KEY,
        PersonalNote.delete_state == "active",
    )
    if p["from_dt"] is not None:
        stmt = stmt.where(PersonalNote.current_event_time >= p["from_dt"])
    if p["to_dt"] is not None:
        stmt = stmt.where(PersonalNote.current_event_time < p["to_dt"])
    if include_ids is not None:
        stmt = stmt.where(PersonalNote.id.in_(include_ids))
    if exclude_set:
        stmt = stmt.where(~PersonalNote.id.in_(sorted(exclude_set)))
    if p["order"] == "asc":
        stmt = stmt.order_by(PersonalNote.current_event_time.asc(), PersonalNote.id.asc())
    else:
        stmt = stmt.order_by(PersonalNote.current_event_time.desc(), PersonalNote.id.desc())
    stmt = stmt.limit(MATERIAL_MAX_ITEMS + 1)
    notes = list((await db.execute(stmt)).scalars().all())
    if len(notes) > MATERIAL_MAX_ITEMS:
        raise PersonalNotesError(
            400, "material_limit_exceeded", f"选集最多 {MATERIAL_MAX_ITEMS} 条，请先缩小筛选或增加排除"
        )

    rev_map: Dict[str, PersonalNoteRevision] = {}
    note_ids = [n.id for n in notes]
    if note_ids:
        revisions = (
            await db.execute(
                select(PersonalNoteRevision).where(
                    PersonalNoteRevision.user_id == uid,
                    PersonalNoteRevision.note_id.in_(note_ids),
                )
            )
        ).scalars().all()
        versions = {n.id: int(n.current_revision) for n in notes}
        for rev in revisions:
            if int(rev.version) == versions.get(rev.note_id):
                rev_map[rev.note_id] = rev

    tags_filter = set(p["tags"])
    q_lower = p["q"].lower()
    items: List[Dict[str, Any]] = []
    for note in notes:
        rev = rev_map.get(note.id)
        if rev is None:
            raise PersonalNotesError(409, "material_revision_missing", "随笔当前修订缺失，请刷新后重试")
        rev_tags = _revision_tags(rev)
        norm_tags = {normalize_tag(t) for t in rev_tags if isinstance(t, str)}
        if tags_filter:
            if p["tag_mode"] == "all" and not tags_filter.issubset(norm_tags):
                continue
            if p["tag_mode"] == "any" and not (norm_tags & tags_filter):
                continue
        if q_lower and q_lower not in (rev.title or "").lower() and q_lower not in (rev.body or "").lower():
            continue
        item = {
            "note_id": note.id,
            "title": rev.title,
            "body": rev.body,
            "version": int(note.current_revision),
            "event_time": _format_event_time(rev.event_time, rev.timezone),
            "timezone": rev.timezone,
            "tags": rev_tags,
            **_count_text_metrics(rev.body),
        }
        items.append(item)

    canonical = [
        {
            "note_id": it["note_id"], "version": it["version"], "event_time": it["event_time"],
            "title": it["title"], "body": it["body"], "tags": it["tags"],
        }
        for it in items
    ]
    digest = hashlib.sha256(
        json.dumps(canonical, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    filters = {
        "date": p["date_value"],
        "from": _format_iso(p["from_dt"]),
        "to": _format_iso(p["to_dt"]),
        "timezone": p["tz_name"],
        "tags": p["tags"],
        "tag_mode": p["tag_mode"],
        "q": p["q"],
    }
    return {
        "export_scope": "selection",
        "filter_timezone": p["tz_name"],
        "filters": filters,
        "excluded_note_ids": sorted(exclude_set),
        "item_count": len(items),
        "total_word_count": sum(it["word_count"] for it in items),
        "total_char_count": sum(it["char_count"] for it in items),
        "total_non_ws_char_count": sum(it["non_ws_char_count"] for it in items),
        "word_count_definition": _WORD_COUNT_DEFINITION,
        "selection_sha256": digest,
        "items": items,
    }


async def preview_material_selection(db: Any, *, user_id: str, payload: Any) -> Dict[str, Any]:
    sel = await _build_material_selection(db, user_id=user_id, payload=payload)
    return {"mode": "material_preview", **sel}


async def export_material_selection(
    db: Any, *, user_id: str, payload: Any, fmt: str = "json"
) -> Dict[str, Any] | str:
    if fmt not in ("json", "markdown"):
        raise PersonalNotesError(400, "invalid_format", "format 仅支持 json 或 markdown")
    expected_sha_raw = payload.get("expected_selection_sha256") if isinstance(payload, dict) else None
    filter_payload = (
        {k: v for k, v in payload.items() if k != "expected_selection_sha256"}
        if isinstance(payload, dict)
        else payload
    )
    sel = await _build_material_selection(db, user_id=user_id, payload=filter_payload)
    if not isinstance(expected_sha_raw, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", expected_sha_raw.strip()):
        raise PersonalNotesError(
            400,
            "expected_selection_sha256_required",
            "选集导出必须携带预览返回的 expected_selection_sha256（64 位十六进制指纹），请先预览确认后再导出",
        )
    if sel["selection_sha256"] != expected_sha_raw.strip().lower():
        raise PersonalNotesError(
            409,
            "selection_changed",
            "选集素材自预览后已发生变化（新增、修改、删除或条件/排除不符），当前导出范围与预览指纹不一致，请重新预览确认后再导出",
        )
    exported_at = _format_iso(_utc_now())
    if fmt == "json":
        return {
            "format": "json",
            "mode": "material_selection",
            "revisions_mode": "current_only",
            "exported_at": exported_at,
            "user_id": str(user_id),
            **sel,
        }
    lines = ["# 个人随笔选集素材（仅选中范围）", "", "导出范围：选集（非整库；仅当前修订正文）"]
    lines.append(f"导出时间：{exported_at}")
    lines.append(f"筛选时区：{sel['filter_timezone']}")
    f = sel["filters"]
    cond_parts = []
    if f["date"]:
        cond_parts.append(f"单日 {f['date']}")
    elif f["from"] or f["to"]:
        cond_parts.append(f"区间 [{f['from'] or '-∞'}, {f['to'] or '+∞'})")
    if f["tags"]:
        cond_parts.append(f"标签（{f['tag_mode']}）：{'、'.join(f['tags'])}")
    if f["q"]:
        cond_parts.append(f"关键词：{f['q']}")
    if cond_parts:
        lines.append("- 筛选条件：" + "；".join(cond_parts))
    lines.append(f"- 排除条目数：{len(sel['excluded_note_ids'])}")
    lines.append(
        f"- 素材条数：{sel['item_count']}｜总字数：{sel['total_word_count']}"
        f"｜去空白字符数：{sel['total_non_ws_char_count']}"
    )
    lines.append(f"- 选集指纹（selection_sha256）：{sel['selection_sha256']}")
    lines.append("")
    if not sel["items"]:
        lines.append("（选集为空：无符合条件的素材）")
        return "\n".join(lines) + "\n"
    for it in sel["items"]:
        title = it["title"] or "未命名随笔"
        lines.append(f"## {title}")
        lines.append("")
        lines.append(f"- 事件时间：{it['event_time']}")
        lines.append(f"- 时区：{it['timezone']}")
        lines.append(f"- 版本：{it['version']}")
        lines.append(f"- 标签：{('、'.join(it['tags'])) or '（无）'}")
        lines.append(f"- 字数：{it['word_count']}（去空白字符 {it['non_ws_char_count']}）")
        lines.append("")
        lines.append(it["body"])
        lines.append("")
        lines.append("---")
        lines.append("")
    return "\n".join(lines[:-2]).rstrip() + "\n"
