"""账号导出中的个人来源账本边界。

仅导出未失效（invalidated_at IS NULL）快照的元数据、段落范围引用和来源关系元数据；
不导出随笔正文副本、已删除/已失效快照内容或附件二进制。来源关系的原文摘录需通过
个人来源解析接口按当前权限与来源状态单独读取。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional


def _iso(value: Any) -> Optional[str]:
    return value.isoformat() if hasattr(value, "isoformat") else (str(value) if value is not None else None)


async def export_personal_source_ledger(db: Any, *, user_id: str) -> Dict[str, Any]:
    from sqlalchemy import select

    from src.models.personal_memory import (
        PersonalMaterialSnapshot,
        PersonalMaterialSnapshotItem,
        PersonalMaterialSnapshotParagraph,
        PersonalSourceLink,
    )

    # A1b：账号导出只认权威失效标记 invalidated_at（删除事务/授权撤回在同一标记
    # 上落库），不依赖“是否先读过详情/分页”的读取顺序；失效快照整批不出现。
    snapshots = list(
        (
            await db.execute(
                select(PersonalMaterialSnapshot)
                .where(
                    PersonalMaterialSnapshot.user_id == str(user_id),
                    PersonalMaterialSnapshot.space_key == "personal",
                    PersonalMaterialSnapshot.invalidated_at.is_(None),
                )
                .order_by(PersonalMaterialSnapshot.created_at.asc(), PersonalMaterialSnapshot.id.asc())
            )
        )
        .scalars()
        .all()
    )
    snapshot_ids = [str(row.id) for row in snapshots]
    items_by_snapshot: Dict[str, List[Dict[str, Any]]] = {sid: [] for sid in snapshot_ids}
    if snapshot_ids:
        items = list(
            (
                await db.execute(
                    select(PersonalMaterialSnapshotItem)
                    .where(PersonalMaterialSnapshotItem.snapshot_id.in_(snapshot_ids))
                    .order_by(
                        PersonalMaterialSnapshotItem.snapshot_id.asc(),
                        PersonalMaterialSnapshotItem.item_index.asc(),
                    )
                )
            )
            .scalars()
            .all()
        )
        item_ids = [str(row.id) for row in items]
        paragraphs_by_item: Dict[str, List[Dict[str, Any]]] = {}
        if item_ids:
            paragraphs = list(
                (
                    await db.execute(
                        select(PersonalMaterialSnapshotParagraph)
                        .where(PersonalMaterialSnapshotParagraph.snapshot_item_id.in_(item_ids))
                        .order_by(
                            PersonalMaterialSnapshotParagraph.snapshot_item_id.asc(),
                            PersonalMaterialSnapshotParagraph.paragraph_index.asc(),
                        )
                    )
                )
                .scalars()
                .all()
            )
            for p in paragraphs:
                paragraphs_by_item.setdefault(str(p.snapshot_item_id), []).append(
                    {
                        "paragraph_id": p.paragraph_id,
                        "paragraph_index": int(p.paragraph_index),
                        "char_start": int(p.char_start),
                        "char_end": int(p.char_end),
                        "quote_hash": p.quote_hash,
                    }
                )
        for item in items:
            items_by_snapshot.setdefault(str(item.snapshot_id), []).append(
                {
                    "item_index": int(item.item_index),
                    "note_id": item.note_id,
                    "note_version": int(item.note_version),
                    "paragraphs": paragraphs_by_item.get(str(item.id), []),
                }
            )

    link_stmt = select(PersonalSourceLink).where(PersonalSourceLink.user_id == str(user_id))
    if snapshot_ids:
        from sqlalchemy import or_

        link_stmt = link_stmt.where(
            or_(
                PersonalSourceLink.snapshot_id.is_(None),
                PersonalSourceLink.snapshot_id.in_(snapshot_ids),
            )
        )
    else:
        link_stmt = link_stmt.where(PersonalSourceLink.snapshot_id.is_(None))
    links = list(
        (
            await db.execute(
                link_stmt.order_by(PersonalSourceLink.created_at.asc(), PersonalSourceLink.id.asc())
            )
        )
        .scalars()
        .all()
    )

    return {
        "boundary": (
            "仅导出未失效快照的元数据、段落范围引用与来源关系元数据；"
            "不包含随笔正文副本、已失效/撤回快照内容、附件二进制或原文摘录。"
        ),
        "snapshots": [
            {
                "id": row.id,
                "purpose": row.purpose,
                "selection_mode": row.selection_mode,
                "selection_spec": row.selection_spec,
                "selection_sha256": row.selection_sha256,
                "snapshot_sha256": row.snapshot_sha256,
                "item_count": int(row.item_count),
                "created_at": _iso(row.created_at),
                "items": items_by_snapshot.get(str(row.id), []),
            }
            for row in snapshots
        ],
        "source_links": [
            {
                "id": link.id,
                "target_type": link.target_type,
                "target_id": link.target_id,
                "target_version": link.target_version,
                "target_ordinal": link.target_ordinal,
                "source_note_id": link.source_note_id,
                "source_note_version": link.source_note_version,
                "source_char_start": link.source_char_start,
                "source_char_end": link.source_char_end,
                "quote_hash": link.quote_hash,
                "snapshot_id": link.snapshot_id,
                "relation": link.relation,
                "origin": link.origin,
                "batch_id": link.batch_id,
                "created_at": _iso(link.created_at),
            }
            for link in links
        ],
    }