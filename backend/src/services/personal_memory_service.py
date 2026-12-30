"""P2a-01 来源账本服务：不可变素材快照、段落映射与来源解析。

段落口径（后端唯一实现，前端只消费映射）：
- 输入为修订原文（Python Unicode 码点字符串，emoji 按码点计数，不按 UTF-16 代理对）；
- 以“空行”（仅含空白字符的行）分段，跳过空段；
- 段落首尾空白（空格/Tab/换行）被裁掉，段落内部换行保留；
- char_start / char_end 为原始正文零基、左闭右开的码点范围，end 指向最后一个
  非空白字符之后；
- quote_hash 对摘录做 CRLF/CR→LF、NFC、首尾 strip 后按 UTF-8 计算 SHA-256。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from src.models.personal_memory import (
    PersonalMaterialSnapshot,
    PersonalMaterialSnapshotItem,
    PersonalMaterialSnapshotParagraph,
)
from src.models.personal_note import PersonalNote, PersonalNoteRevision
from src.services import personal_notes_service as notes_service

SPACE_KEY = "personal"
logger = logging.getLogger("rag_system")
SNAPSHOT_PURPOSES = {"writing", "memory_extraction", "selection_export"}
SELECTION_MODES = {"include_ids", "filters"}

# 快照失效原因码（权威枚举，删除事务/撤回授权/读取复核共用同一口径）
REASON_SOURCE_DELETED = "source_deleted"
REASON_SOURCE_REVISION_MISSING = "source_revision_missing"
REASON_SOURCE_CONTENT_MISMATCH = "source_content_mismatch"
REASON_WITHDRAWN = "withdrawn"
# 失效响应中允许回传的非敏感元数据字段；selection/filters/q 等筛选值一律最小化隐藏。
_REDACTED_SPEC_FIELDS = ("selection", "filters", "excluded_note_ids")
PARAGRAPH_ID_NAMESPACE = uuid.UUID("c5f9a5b3-7d3b-4f74-8e0a-8f9e1b7b6a10")
_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_LINE_RE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n|$)")


class PersonalMemoryError(Exception):
    def __init__(self, status_code: int, code: str, message: str, extra: Optional[Dict[str, Any]] = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.extra = extra or {}


@dataclass
class MemoryResult:
    status_code: int
    body: Dict[str, Any]
    replay: bool = False


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _require_request_id(payload: Dict[str, Any]) -> str:
    value = payload.get("client_request_id")
    if not isinstance(value, str) or not value.strip():
        raise PersonalMemoryError(400, "client_request_id_required", "client_request_id 必填")
    value = value.strip()
    if len(value) > 64 or any(c.isspace() for c in value):
        raise PersonalMemoryError(400, "invalid_client_request_id", "client_request_id 非法")
    return value


def _request_digest(payload: Dict[str, Any]) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def normalize_quote_text(text: str) -> str:
    normalized = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    return unicodedata.normalize("NFC", normalized).strip()


def quote_hash(text: str) -> str:
    return hashlib.sha256(normalize_quote_text(text).encode("utf-8")).hexdigest()


def stable_paragraph_id(note_id: str, note_version: int, paragraph_index: int) -> str:
    return str(uuid.uuid5(PARAGRAPH_ID_NAMESPACE, f"{note_id}:{int(note_version)}:{int(paragraph_index)}"))


def split_paragraphs(body: str) -> List[Dict[str, Any]]:
    """将原文切成带码点范围的段落映射（不写回正文）。"""
    text = body or ""
    spans: List[Tuple[int, int]] = []
    group_start: Optional[int] = None
    group_end: Optional[int] = None

    for match in _LINE_RE.finditer(text):
        if match.start() == match.end():
            break
        raw_line = match.group(0)
        content = raw_line.rstrip("\r\n")
        line_start = match.start()
        line_end = line_start + len(content)
        if not content.strip():
            if group_start is not None and group_end is not None:
                spans.append((group_start, group_end))
            group_start = group_end = None
            continue
        if group_start is None:
            group_start = line_start
        group_end = line_end
    if group_start is not None and group_end is not None:
        spans.append((group_start, group_end))

    paragraphs: List[Dict[str, Any]] = []
    for raw_start, raw_end in spans:
        raw = text[raw_start:raw_end]
        if not raw.strip():
            continue
        leading = len(raw) - len(raw.lstrip())
        trailing = len(raw) - len(raw.rstrip())
        start = raw_start + leading
        end = raw_end - trailing if trailing else raw_end
        if end <= start:
            continue
        excerpt = text[start:end]
        index = len(paragraphs)
        paragraphs.append(
            {
                "paragraph_index": index,
                "char_start": start,
                "char_end": end,
                "quote": excerpt,
                "quote_hash": quote_hash(excerpt),
            }
        )
    return paragraphs


def _normalize_expected_sha(value: Any) -> str:
    if not isinstance(value, str) or not _HEX64_RE.fullmatch(value.strip()):
        raise PersonalMemoryError(
            400,
            "expected_selection_sha256_required",
            "创建快照必须携带预览返回的 expected_selection_sha256（64 位十六进制指纹）",
        )
    return value.strip().lower()


def _validate_selection_mode(mode: Any, selection: Dict[str, Any]) -> None:
    if mode not in SELECTION_MODES:
        raise PersonalMemoryError(
            400, "selection_mode_required", "selection_mode 仅支持 include_ids 或 filters"
        )
    try:
        # 与预览/列表共用同一套规范化与类型校验，避免空白标签/空白 q/非法类型绕过。
        normalized = notes_service._normalize_material_params(selection)
        if mode == "include_ids":
            include_ids = normalized.get("include_ids")
            if not include_ids:
                raise PersonalMemoryError(
                    400,
                    "empty_selection",
                    "按勾选创建快照时必须明确选择至少一条素材，不能静默扩为整库",
                )
            return
        # filters：明确采用过滤结果，不接受隐式空过滤扩为整库
        if normalized.get("include_ids") not in (None, []):
            raise PersonalMemoryError(
                400, "invalid_selection", "filters 模式不能同时指定 include_note_ids"
            )
        has_filter = any(
            (
                normalized.get("date_value") is not None,
                normalized.get("from_dt") is not None,
                normalized.get("to_dt") is not None,
                bool(normalized.get("tags")),
                bool(normalized.get("q")),
                bool(normalized.get("exclude_ids")),
            )
        )
        if not has_filter:
            raise PersonalMemoryError(
                400, "filter_required", "按过滤结果创建快照必须至少提供一个明确筛选条件"
            )
    except notes_service.PersonalNotesError as exc:
        raise PersonalMemoryError(exc.status_code, exc.code, exc.message, exc.extra) from None


def _snapshot_canonical(
    items: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    canonical = []
    for item in items:
        canonical.append(
            {
                "item_index": item["item_index"],
                "note_id": item["note_id"],
                "note_version": item["note_version"],
                "paragraphs": [
                    {
                        "paragraph_id": p["paragraph_id"],
                        "paragraph_index": p["paragraph_index"],
                        "char_start": p["char_start"],
                        "char_end": p["char_end"],
                        "quote_hash": p["quote_hash"],
                    }
                    for p in item["paragraphs"]
                ],
            }
        )
    return canonical


def snapshot_sha256(items: Sequence[Dict[str, Any]]) -> str:
    payload = json.dumps(
        _snapshot_canonical(items), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def _load_snapshot_row(db: Any, *, user_id: str, snapshot_id: str) -> Optional[PersonalMaterialSnapshot]:
    result = await db.execute(
        select(PersonalMaterialSnapshot).where(
            PersonalMaterialSnapshot.id == snapshot_id,
            PersonalMaterialSnapshot.user_id == user_id,
            PersonalMaterialSnapshot.space_key == SPACE_KEY,
        )
    )
    return result.scalars().first()


async def _load_snapshot_parts(db: Any, snapshot: PersonalMaterialSnapshot):
    item_rows = list(
        (
            await db.execute(
                select(PersonalMaterialSnapshotItem)
                .where(PersonalMaterialSnapshotItem.snapshot_id == snapshot.id)
                .order_by(PersonalMaterialSnapshotItem.item_index.asc())
            )
        )
        .scalars()
        .all()
    )
    paragraph_rows = list(
        (
            await db.execute(
                select(PersonalMaterialSnapshotParagraph)
                .where(PersonalMaterialSnapshotParagraph.user_id == snapshot.user_id)
                .order_by(
                    PersonalMaterialSnapshotParagraph.snapshot_item_id.asc(),
                    PersonalMaterialSnapshotParagraph.paragraph_index.asc(),
                )
            )
        )
        .scalars()
        .all()
    )
    by_item: Dict[str, List[PersonalMaterialSnapshotParagraph]] = {}
    item_ids = {row.id for row in item_rows}
    for row in paragraph_rows:
        if row.snapshot_item_id in item_ids:
            by_item.setdefault(row.snapshot_item_id, []).append(row)
    return item_rows, by_item


def _batch_invalid_view(
    snapshot: PersonalMaterialSnapshot,
    item_rows: Sequence[PersonalMaterialSnapshotItem],
    reason: str,
    *,
    snapshot_level: bool,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """整批失效视图：所有 item 均不返回段落/原文。

    快照中任一来源被删除/撤回/失配时整批失效，避免同快照内其他仍存在的来源
    片段经分页或详情泄露；item 级仅保留非敏感的引用定位元数据与原因码。
    """
    withdrawn = reason == REASON_WITHDRAWN
    invalid_items: List[Dict[str, Any]] = []
    resolved: List[Dict[str, Any]] = []
    for item in item_rows:
        invalid_items.append(
            {
                "item_index": int(item.item_index),
                "note_id": item.note_id,
                "note_version": int(item.note_version),
                "reason": reason,
            }
        )
        resolved.append(
            {
                "item_index": int(item.item_index),
                "note_id": item.note_id,
                "note_version": int(item.note_version),
                "valid": False,
                "reason": reason,
                "withdrawn": withdrawn,
                "paragraphs": [],
            }
        )
    validity = {
        "valid": False,
        "invalid_items": invalid_items,
        "invalidated_at": _iso(snapshot.invalidated_at),
        "invalid_reason": snapshot.invalid_reason or reason,
        "withdrawn": withdrawn,
        "snapshot_level": snapshot_level,
    }
    return validity, resolved


async def _resolve_snapshot_content(
    db: Any, snapshot: PersonalMaterialSnapshot
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """按当前数据库状态解析快照；无效时整批不回传已删除/失配/已撤回正文。"""
    item_rows, paragraphs_by_item = await _load_snapshot_parts(db, snapshot)
    # 快照级失效/撤回优先于逐项解析：详情、分页、创建响应与重放统一拒绝使用其内容。
    if snapshot.invalidated_at is not None:
        reason = snapshot.invalid_reason or "snapshot_invalidated"
        return _batch_invalid_view(snapshot, item_rows, reason, snapshot_level=True)

    note_ids = [row.note_id for row in item_rows]
    note_map: Dict[str, PersonalNote] = {}
    rev_map: Dict[Tuple[str, int], PersonalNoteRevision] = {}
    if note_ids:
        notes = (
            await db.execute(
                select(PersonalNote).where(
                    PersonalNote.user_id == snapshot.user_id,
                    PersonalNote.space_key == SPACE_KEY,
                    PersonalNote.id.in_(note_ids),
                )
            )
        ).scalars().all()
        note_map = {n.id: n for n in notes}
        revisions = (
            await db.execute(
                select(PersonalNoteRevision).where(
                    PersonalNoteRevision.user_id == snapshot.user_id,
                    PersonalNoteRevision.note_id.in_(note_ids),
                )
            )
        ).scalars().all()
        rev_map = {(r.note_id, int(r.version)): r for r in revisions}

    # 第一阶段：仅判定每项来源当前是否有效，不构建任何原文摘录。
    # 只要有一项失效，整批按快照级失效处理（含其他仍存在的来源），
    # 避免“删一篇、分页仍返回另一篇原文”的读取顺序依赖。
    evaluations: List[Dict[str, Any]] = []
    invalid_items: List[Dict[str, Any]] = []
    first_reason: Optional[str] = None

    for item in item_rows:
        note = note_map.get(item.note_id)
        reason: Optional[str] = None
        rev: Optional[PersonalNoteRevision] = None
        if note is None or note.delete_state != "active":
            reason = REASON_SOURCE_DELETED
        else:
            rev = rev_map.get((item.note_id, int(item.note_version)))
            if rev is None:
                reason = REASON_SOURCE_REVISION_MISSING
            else:
                live = split_paragraphs(rev.body)
                stored = paragraphs_by_item.get(item.id, [])
                if len(live) != len(stored):
                    reason = REASON_SOURCE_CONTENT_MISMATCH
                else:
                    for live_p, stored_p in zip(live, stored):
                        if (
                            int(stored_p.char_start) != live_p["char_start"]
                            or int(stored_p.char_end) != live_p["char_end"]
                            or stored_p.quote_hash != live_p["quote_hash"]
                        ):
                            reason = REASON_SOURCE_CONTENT_MISMATCH
                            break
        evaluations.append({"item": item, "note": note, "rev": rev, "reason": reason})
        if reason is not None:
            first_reason = first_reason or reason
            invalid_items.append(
                {
                    "item_index": int(item.item_index),
                    "note_id": item.note_id,
                    "note_version": int(item.note_version),
                    "reason": reason,
                }
            )

    if invalid_items:
        # 动态发现的失效（例如绕过删除事务的历史数据）：先返回整批空视图，
        # 由 resolve_snapshot_view 统一落权威标记后再以快照级口径重解析。
        return _batch_invalid_view(
            snapshot, item_rows, first_reason or REASON_SOURCE_DELETED, snapshot_level=False
        )

    # 第二阶段：全部来源有效时才回传段落原文。
    resolved: List[Dict[str, Any]] = []
    for evaluation in evaluations:
        item = evaluation["item"]
        rev = evaluation["rev"]
        assert rev is not None
        body = rev.body or ""
        paragraphs = []
        for stored_p in paragraphs_by_item.get(item.id, []):
            start = int(stored_p.char_start)
            end = int(stored_p.char_end)
            excerpt = body[start:end]
            paragraphs.append(
                {
                    "paragraph_id": stored_p.paragraph_id,
                    "paragraph_index": int(stored_p.paragraph_index),
                    "char_start": start,
                    "char_end": end,
                    "quote_hash": stored_p.quote_hash,
                    "quote": excerpt,
                }
            )
        resolved.append(
            {
                "item_index": int(item.item_index),
                "note_id": item.note_id,
                "note_version": int(item.note_version),
                "valid": True,
                "title": rev.title,
                "event_time": rev.event_time.astimezone(timezone.utc).isoformat()
                if rev.event_time.tzinfo
                else rev.event_time.isoformat() + "+00:00",
                "event_timezone": rev.timezone,
                "paragraphs": paragraphs,
            }
        )

    validity = {
        "valid": True,
        "invalid_items": [],
        "invalidated_at": _iso(snapshot.invalidated_at),
        "invalid_reason": snapshot.invalid_reason,
        "withdrawn": False,
        "snapshot_level": snapshot.invalidated_at is not None,
    }
    return validity, resolved


def _public_selection_spec(
    snapshot: PersonalMaterialSnapshot, validity: Dict[str, Any]
) -> Dict[str, Any]:
    """有效快照返回完整筛选规格；失效快照最小化返回，绝不回传检索词/原文片段。"""
    if validity.get("valid"):
        return snapshot.selection_spec
    reason = (
        snapshot.invalid_reason
        or validity.get("invalid_reason")
        or "snapshot_invalidated"
    )
    return {
        "redacted": True,
        "selection_mode": snapshot.selection_mode,
        "invalid_reason": reason,
        "hidden_fields": list(_REDACTED_SPEC_FIELDS),
    }


async def resolve_snapshot_view(
    db: Any, snapshot: PersonalMaterialSnapshot, *, persist: bool = True
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """详情/分页/重放共用的权威解析编排。

    动态发现来源失效但快照尚无标记时（历史数据或绕过删除事务的路径），在此统一
    落 invalidated_at/invalid_reason，再按快照级口径重解析，保证后续任意入口、
    任意读取顺序都得到同一结果，且整批不返回摘录。
    """
    validity, items = await _resolve_snapshot_content(db, snapshot)
    if persist and not validity["valid"] and snapshot.invalidated_at is None:
        invalid_items = validity.get("invalid_items") or []
        reason = (
            invalid_items[0].get("reason") if invalid_items else None
        ) or REASON_SOURCE_DELETED
        snapshot.invalidated_at = _now()
        snapshot.invalid_reason = reason
        await db.commit()
        await db.refresh(snapshot)
        validity, items = await _resolve_snapshot_content(db, snapshot)
        # 动态发现的失效（历史数据/绕过删除事务）同样收敛写作派生副本。
        try:
            from src.services import personal_writing_service as writing_service

            await writing_service.handle_snapshots_invalidated(
                db, user_id=snapshot.user_id, snapshot_ids=[snapshot.id], reason=reason
            )
            await db.commit()
        except Exception:  # noqa: BLE001
            logger.warning(
                "writing.resolve_hook_failed snapshot_id=%s", snapshot.id, exc_info=True
            )
    return validity, items


async def invalidate_snapshots_for_note(
    db: Any,
    *,
    user_id: str,
    note_id: str,
    reason: str = REASON_SOURCE_DELETED,
    now: Optional[datetime] = None,
) -> int:
    """删除事务内调用：把所有引用该笔记的未失效快照整批标记失效。

    只写快照权威标记，不删除快照/段落引用行（元数据与导出边界仍需保留）；
    已失效（含 withdrawn 授权撤回）的快照不覆盖既有原因与时间。返回新标记数。
    """
    uid = str(user_id)
    nid = str(note_id)
    snapshot_ids = list(
        (
            await db.execute(
                select(PersonalMaterialSnapshotItem.snapshot_id)
                .where(
                    PersonalMaterialSnapshotItem.user_id == uid,
                    PersonalMaterialSnapshotItem.note_id == nid,
                )
                .distinct()
            )
        )
        .scalars()
        .all()
    )
    if not snapshot_ids:
        return 0
    timestamp = now or _now()
    result = await db.execute(
        update(PersonalMaterialSnapshot)
        .where(
            PersonalMaterialSnapshot.id.in_(snapshot_ids),
            PersonalMaterialSnapshot.user_id == uid,
            PersonalMaterialSnapshot.invalidated_at.is_(None),
        )
        .values(invalidated_at=timestamp, invalid_reason=reason)
    )
    rowcount = getattr(result, "rowcount", None)
    marked = int(rowcount) if isinstance(rowcount, int) and rowcount >= 0 else len(snapshot_ids)

    # P0-1/A3：来源删除事务内同步收敛写作派生副本（自动稿清除、手改稿待决定）。
    # 惰性导入避免服务间循环依赖；清理失败只落 failed 状态，不阻断来源删除主事务。
    writing_cleanup: list = []
    try:
        from src.services import personal_writing_service as writing_service

        writing_cleanup = await writing_service.handle_snapshots_invalidated(
            db, user_id=uid, snapshot_ids=snapshot_ids, reason=reason
        )
    except Exception:  # noqa: BLE001
        logger.warning("writing.invalidation_hook_failed note_id=%s", nid, exc_info=True)
    return {
        "marked": marked,
        "snapshot_ids": snapshot_ids,
        "writing_cleanup": writing_cleanup,
    }


async def withdraw_snapshot_authorization(
    db: Any,
    *,
    user_id: str,
    snapshot_id: str,
    reason: str = REASON_WITHDRAWN,
    now: Optional[datetime] = None,
) -> PersonalMaterialSnapshot:
    """撤回快照使用授权（保留笔记与快照行）：仅写 withdrawn 失效标记。

    与永久删除分开验收：本函数不触碰 PersonalNote 及其修订，笔记仍可在随笔库
    导出；快照在详情/分页/重放/账号导出/生成前复核中一律按失效处理且无摘录。
    幂等：已存在失效标记时保留原原因与时间，不覆盖 source_deleted 等状态。
    """
    snapshot = await _load_snapshot_row(
        db, user_id=str(user_id), snapshot_id=str(snapshot_id)
    )
    if snapshot is None:
        raise PersonalMemoryError(404, "not_found", "快照不存在")
    if snapshot.invalidated_at is None:
        snapshot.invalidated_at = now or _now()
        snapshot.invalid_reason = reason
        await db.commit()
        await db.refresh(snapshot)
    # P0-1：授权撤回同样封住写作派生内容（详情/历史/导出/重放/生成输入）。
    try:
        from src.services import personal_writing_service as writing_service

        await writing_service.handle_snapshots_invalidated(
            db, user_id=str(user_id), snapshot_ids=[snapshot.id], reason=reason
        )
        await db.commit()
    except Exception:  # noqa: BLE001
        logger.warning(
            "writing.withdraw_hook_failed snapshot_id=%s", snapshot.id, exc_info=True
        )
    return snapshot


async def ensure_snapshot_usable(
    db: Any, *, user_id: str, snapshot_id: str
) -> PersonalMaterialSnapshot:
    """B2a 等生成链路“生成前复核”的统一权威入口。

    与详情/分页/幂等重放/账号导出共用同一失效状态与解析口径；失效时惰性落标记
    并抛出 409，调用方不得继续使用快照摘录。有效时返回快照行。
    """
    snapshot = await _load_snapshot_row(
        db, user_id=str(user_id), snapshot_id=str(snapshot_id)
    )
    if snapshot is None:
        raise PersonalMemoryError(404, "not_found", "快照不存在")
    validity, _items = await resolve_snapshot_view(db, snapshot)
    if not validity["valid"]:
        reason = (
            snapshot.invalid_reason
            or validity.get("invalid_reason")
            or "snapshot_invalidated"
        )
        code = (
            "snapshot_withdrawn"
            if reason == REASON_WITHDRAWN
            else "snapshot_invalidated"
        )
        raise PersonalMemoryError(
            409,
            code,
            "素材快照已失效或来源已删除/撤回，请重新选择素材后再生成",
            {"invalid_reason": reason},
        )
    return snapshot


async def _snapshot_response(
    db: Any,
    snapshot: PersonalMaterialSnapshot,
    *,
    replay: bool = False,
    status_code: int = 201,
) -> MemoryResult:
    validity, items = await resolve_snapshot_view(db, snapshot)
    body = {
        "snapshot": {
            "id": snapshot.id,
            "purpose": snapshot.purpose,
            "selection_mode": snapshot.selection_mode,
            "selection_spec": _public_selection_spec(snapshot, validity),
            "selection_sha256": snapshot.selection_sha256,
            "snapshot_sha256": snapshot.snapshot_sha256,
            "item_count": int(snapshot.item_count),
            "created_at": _iso(snapshot.created_at),
            "invalidated_at": _iso(snapshot.invalidated_at),
            "invalid_reason": snapshot.invalid_reason,
        },
        "items": items,
        "validity": validity,
    }
    return MemoryResult(200 if replay else status_code, body, replay=replay)


async def _lock_and_verify_selected_notes(
    db: Any, *, user_id: str, sel: Dict[str, Any]
) -> None:
    """按稳定 ID 顺序锁定所选笔记，核对活动状态与当前修订版本。"""
    selected_ids = sorted(str(item["note_id"]) for item in sel.get("items", []))
    if not selected_ids:
        raise PersonalMemoryError(400, "empty_selection", "快照不能为空；请重新选择素材或调整筛选条件")
    stmt = (
        select(PersonalNote)
        .where(
            PersonalNote.user_id == str(user_id),
            PersonalNote.space_key == SPACE_KEY,
            PersonalNote.id.in_(selected_ids),
        )
        .order_by(PersonalNote.id.asc())
    )
    try:
        stmt = stmt.with_for_update()
    except Exception:  # noqa: BLE001 - 某些方言/测试引擎不支持 FOR UPDATE
        pass
    rows = list((await db.execute(stmt)).scalars().all())
    by_id = {str(row.id): row for row in rows}
    for item in sel.get("items", []):
        note = by_id.get(str(item["note_id"]))
        if (
            note is None
            or note.delete_state != "active"
            or int(note.current_revision) != int(item["version"])
        ):
            raise PersonalMemoryError(
                409,
                "selection_changed",
                "所选素材在创建期间已失效或修订发生变化，请重新预览确认",
            )


async def create_snapshot(db: Any, *, user_id: str, payload: Any) -> MemoryResult:
    if not isinstance(payload, dict):
        raise PersonalMemoryError(400, "invalid_request", "请求体必须是对象")
    allowed = {
        "client_request_id",
        "purpose",
        "selection_mode",
        "selection",
        "expected_selection_sha256",
        "include_paragraphs",
    }
    unknown = sorted(set(payload) - allowed)
    if unknown:
        raise PersonalMemoryError(400, "invalid_request", f"不支持的字段：{', '.join(unknown)}")
    request_id = _require_request_id(payload)
    purpose = payload.get("purpose")
    if purpose not in SNAPSHOT_PURPOSES:
        raise PersonalMemoryError(400, "invalid_purpose", "purpose 必须是 writing/memory_extraction/selection_export")
    selection_mode = payload.get("selection_mode")
    selection = payload.get("selection")
    if not isinstance(selection, dict):
        raise PersonalMemoryError(400, "invalid_selection", "selection 必须是对象")
    _validate_selection_mode(selection_mode, selection)
    expected_sha = _normalize_expected_sha(payload.get("expected_selection_sha256"))
    if "include_paragraphs" in payload and not isinstance(payload["include_paragraphs"], bool):
        raise PersonalMemoryError(400, "invalid_request", "include_paragraphs 必须是布尔值")

    normalized_request = {
        "purpose": purpose,
        "selection_mode": selection_mode,
        "selection": selection,
        "expected_selection_sha256": expected_sha,
    }
    digest = _request_digest(normalized_request)

    existing = (
        await db.execute(
            select(PersonalMaterialSnapshot).where(
                PersonalMaterialSnapshot.user_id == str(user_id),
                PersonalMaterialSnapshot.client_request_id == request_id,
                PersonalMaterialSnapshot.space_key == SPACE_KEY,
            )
        )
    ).scalars().first()
    if existing is not None:
        if existing.request_digest != digest:
            raise PersonalMemoryError(409, "idempotency_conflict", "同一 client_request_id 的请求内容不一致")
        return await _snapshot_response(db, existing, replay=True)

    try:
        sel = await notes_service._build_material_selection(
            db, user_id=str(user_id), payload=selection
        )
    except notes_service.PersonalNotesError as exc:
        raise PersonalMemoryError(exc.status_code, exc.code, exc.message, exc.extra) from None

    current_sha = str(sel["selection_sha256"]).lower()
    if current_sha != expected_sha:
        raise PersonalMemoryError(
            409,
            "selection_changed",
            "素材自预览后已发生变化（新增、修改、删除或排除变化），请重新预览确认",
            {"current_selection_sha256": current_sha},
        )
    if sel["item_count"] == 0:
        raise PersonalMemoryError(
            400, "empty_selection", "快照不能为空；请重新选择素材或调整筛选条件"
        )
    await _lock_and_verify_selected_notes(db, user_id=str(user_id), sel=sel)

    snapshot_id = str(uuid.uuid4())
    now = _now()
    item_payloads: List[Dict[str, Any]] = []
    item_rows: List[PersonalMaterialSnapshotItem] = []
    paragraph_rows: List[PersonalMaterialSnapshotParagraph] = []
    for index, sel_item in enumerate(sel["items"]):
        note_id = sel_item["note_id"]
        version = int(sel_item["version"])
        paras = split_paragraphs(sel_item["body"])
        item_id = str(uuid.uuid4())
        stored_paragraphs = []
        for p in paras:
            pid = stable_paragraph_id(note_id, version, p["paragraph_index"])
            row = PersonalMaterialSnapshotParagraph(
                id=str(uuid.uuid4()),
                snapshot_item_id=item_id,
                user_id=str(user_id),
                paragraph_id=pid,
                paragraph_index=p["paragraph_index"],
                char_start=p["char_start"],
                char_end=p["char_end"],
                quote_hash=p["quote_hash"],
                created_at=now,
            )
            paragraph_rows.append(row)
            stored_paragraphs.append(
                {
                    "paragraph_id": pid,
                    "paragraph_index": p["paragraph_index"],
                    "char_start": p["char_start"],
                    "char_end": p["char_end"],
                    "quote_hash": p["quote_hash"],
                }
            )
        item_row = PersonalMaterialSnapshotItem(
            id=item_id,
            snapshot_id=snapshot_id,
            user_id=str(user_id),
            item_index=index,
            note_id=note_id,
            note_version=version,
            created_at=now,
        )
        item_rows.append(item_row)
        item_payloads.append(
            {
                "item_index": index,
                "note_id": note_id,
                "note_version": version,
                "paragraphs": stored_paragraphs,
            }
        )

    snap_sha = snapshot_sha256(item_payloads)
    snapshot = PersonalMaterialSnapshot(
        id=snapshot_id,
        user_id=str(user_id),
        space_key=SPACE_KEY,
        purpose=purpose,
        selection_mode=selection_mode,
        selection_spec={
            "mode": selection_mode,
            "selection": selection,
            "filters": sel["filters"],
            "excluded_note_ids": sel["excluded_note_ids"],
        },
        selection_sha256=current_sha,
        snapshot_sha256=snap_sha,
        item_count=len(item_payloads),
        client_request_id=request_id,
        request_digest=digest,
        created_at=now,
    )
    try:
        db.add(snapshot)
        await db.flush()
        db.add_all(item_rows)
        await db.flush()
        db.add_all(paragraph_rows)
        await db.flush()
        # 写入后在提交前再次核对所选笔记状态、修订版本与指纹，防止校验后被并发删除/修改。
        await _lock_and_verify_selected_notes(db, user_id=str(user_id), sel=sel)
        try:
            sel_after = await notes_service._build_material_selection(
                db, user_id=str(user_id), payload=selection
            )
        except notes_service.PersonalNotesError:
            raise PersonalMemoryError(
                409,
                "selection_changed",
                "所选素材在创建期间已失效或变更，请重新预览确认",
            ) from None
        sel_after_sha = str(sel_after["selection_sha256"]).lower()
        before_scope = sorted(
            (str(it["note_id"]), int(it["version"])) for it in sel["items"]
        )
        after_scope = sorted(
            (str(it["note_id"]), int(it["version"])) for it in sel_after["items"]
        )
        if (
            sel_after_sha != current_sha
            or int(sel_after["item_count"]) != len(sel["items"])
            or before_scope != after_scope
        ):
            raise PersonalMemoryError(
                409,
                "selection_changed",
                "所选素材在创建期间已失效或变更，请重新预览确认",
                {"current_selection_sha256": sel_after_sha},
            )
        await db.commit()
    except IntegrityError:
        await db.rollback()
        replay = (
            await db.execute(
                select(PersonalMaterialSnapshot).where(
                    PersonalMaterialSnapshot.user_id == str(user_id),
                    PersonalMaterialSnapshot.client_request_id == request_id,
                    PersonalMaterialSnapshot.space_key == SPACE_KEY,
                )
            )
        ).scalars().first()
        if replay is None:
            # 非幂等键冲突（或其他数据库完整性错误）不伪装为并发重试冲突
            raise
        if replay.request_digest != digest:
            raise PersonalMemoryError(409, "idempotency_conflict", "同一 client_request_id 的请求内容不一致")
        return await _snapshot_response(db, replay, replay=True)
    except Exception:
        await db.rollback()
        raise
    await db.refresh(snapshot)
    return await _snapshot_response(db, snapshot, replay=False, status_code=201)


async def get_snapshot(db: Any, *, user_id: str, snapshot_id: str) -> MemoryResult:
    snapshot = await _load_snapshot_row(db, user_id=str(user_id), snapshot_id=snapshot_id)
    if snapshot is None:
        raise PersonalMemoryError(404, "not_found", "快照不存在")
    return await _snapshot_response(db, snapshot, replay=False, status_code=200)


async def get_snapshot_items(
    db: Any,
    *,
    user_id: str,
    snapshot_id: str,
    cursor: Optional[str] = None,
    limit: int = 20,
) -> Dict[str, Any]:
    snapshot = await _load_snapshot_row(db, user_id=str(user_id), snapshot_id=snapshot_id)
    if snapshot is None:
        raise PersonalMemoryError(404, "not_found", "快照不存在")
    if limit < 1 or limit > 100:
        raise PersonalMemoryError(400, "invalid_limit", "limit 需在 1–100 之间")
    # 与详情/重放同一权威口径：失效快照整批无摘录，并惰性收敛失效标记。
    validity, resolved = await resolve_snapshot_view(db, snapshot)
    start = 0
    if cursor is not None and cursor != "":
        try:
            start = int(cursor)
            if start < 0:
                raise ValueError
        except (TypeError, ValueError):
            raise PersonalMemoryError(400, "invalid_cursor", "cursor 非法") from None
    page = resolved[start : start + limit]
    next_cursor = str(start + limit) if start + limit < len(resolved) else None
    return {
        "items": page,
        "next_cursor": next_cursor,
        "validity": validity,
        "selection_spec": _public_selection_spec(snapshot, validity),
        "snapshot_sha256": snapshot.snapshot_sha256,
    }


async def locate_paragraphs(
    db: Any, *, user_id: str, payload: Any
) -> Dict[str, Any]:
    if not isinstance(payload, dict) or set(payload) - {"note_id", "note_version"}:
        raise PersonalMemoryError(400, "invalid_request", "仅支持 note_id 与 note_version")
    note_id = payload.get("note_id")
    version = payload.get("note_version")
    if not isinstance(note_id, str) or not note_id.strip():
        raise PersonalMemoryError(400, "invalid_request", "note_id 必填")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise PersonalMemoryError(400, "invalid_request", "note_version 必须是正整数")
    note = (
        await db.execute(
            select(PersonalNote).where(
                PersonalNote.id == note_id.strip(),
                PersonalNote.user_id == str(user_id),
                PersonalNote.space_key == SPACE_KEY,
                PersonalNote.delete_state == "active",
            )
        )
    ).scalars().first()
    if note is None:
        raise PersonalMemoryError(404, "not_found", "随笔修订不存在")
    revision = (
        await db.execute(
            select(PersonalNoteRevision).where(
                PersonalNoteRevision.note_id == note.id,
                PersonalNoteRevision.user_id == str(user_id),
                PersonalNoteRevision.version == version,
            )
        )
    ).scalars().first()
    if revision is None:
        raise PersonalMemoryError(404, "not_found", "随笔修订不存在")
    paragraphs = []
    for p in split_paragraphs(revision.body):
        paragraphs.append(
            {
                "paragraph_id": stable_paragraph_id(note.id, version, p["paragraph_index"]),
                "paragraph_index": p["paragraph_index"],
                "char_start": p["char_start"],
                "char_end": p["char_end"],
                "quote_hash": p["quote_hash"],
                "quote": p["quote"],
            }
        )
    return {
        "note_id": note.id,
        "note_version": version,
        "title": revision.title,
        "event_time": revision.event_time.astimezone(timezone.utc).isoformat()
        if revision.event_time.tzinfo
        else revision.event_time.isoformat() + "+00:00",
        "event_timezone": revision.timezone,
        "paragraphs": paragraphs,
    }


async def _resolve_one_source(
    db: Any, *, user_id: str, link: Dict[str, Any]
) -> Dict[str, Any]:
    note_id = link.get("note_id")
    version = link.get("note_version")
    start = link.get("char_start")
    end = link.get("char_end")
    expected_hash = link.get("quote_hash")
    if (
        not isinstance(note_id, str)
        or not note_id.strip()
        or not isinstance(version, int)
        or isinstance(version, bool)
        or version < 1
        or not isinstance(start, int)
        or isinstance(start, bool)
        or not isinstance(end, int)
        or isinstance(end, bool)
        or not isinstance(expected_hash, str)
    ):
        raise PersonalMemoryError(400, "invalid_reference", "来源引用字段非法")
    note = (
        await db.execute(
            select(PersonalNote).where(
                PersonalNote.id == note_id.strip(),
                PersonalNote.user_id == str(user_id),
                PersonalNote.space_key == SPACE_KEY,
                PersonalNote.delete_state == "active",
            )
        )
    ).scalars().first()
    if note is None:
        return {"available": False, "reason": "unavailable"}
    revision = (
        await db.execute(
            select(PersonalNoteRevision).where(
                PersonalNoteRevision.note_id == note.id,
                PersonalNoteRevision.user_id == str(user_id),
                PersonalNoteRevision.version == version,
            )
        )
    ).scalars().first()
    if revision is None:
        return {"available": False, "reason": "unavailable"}
    body = revision.body or ""
    if start < 0 or end <= start or end > len(body):
        return {"available": False, "reason": "invalid_range"}
    excerpt = body[start:end]
    if quote_hash(excerpt) != expected_hash.strip().lower():
        return {"available": False, "reason": "source_version_mismatch"}
    return {
        "available": True,
        "quote": excerpt,
        "note_title": revision.title,
        "event_time": revision.event_time.astimezone(timezone.utc).isoformat()
        if revision.event_time.tzinfo
        else revision.event_time.isoformat() + "+00:00",
        "event_timezone": revision.timezone,
        "revision_version": int(version),
        "char_start": start,
        "char_end": end,
        "quote_hash": quote_hash(excerpt),
    }


async def resolve_sources(db: Any, *, user_id: str, payload: Any) -> Dict[str, Any]:
    if not isinstance(payload, dict) or set(payload) - {"links"}:
        raise PersonalMemoryError(400, "invalid_request", "仅支持 links")
    links = payload.get("links")
    if not isinstance(links, list) or len(links) > 200:
        raise PersonalMemoryError(400, "invalid_request", "links 必须是数组且不超过 200 条")
    results = []
    for link in links:
        if not isinstance(link, dict):
            raise PersonalMemoryError(400, "invalid_reference", "来源引用必须是对象")
        results.append(await _resolve_one_source(db, user_id=str(user_id), link=link))
    return {"results": results}