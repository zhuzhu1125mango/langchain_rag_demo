"""M2-04 会话/轮次持久化存储（PostgreSQL/异步 SQLAlchemy）。

所有会话读取强制带 user_id 条件；跨用户访问表现为不存在（API 返回 404）。
测试通过服务层注入内存 store，不依赖真实数据库。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.project_qa import ProjectQaConversation, ProjectQaTurn

MAX_TURNS_PER_CONVERSATION = 100


class ProjectQaTurnLimitError(RuntimeError):
    """单个会话轮次超过上限（API 返回 409）。"""


def _iso(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def conversation_to_dict(row: ProjectQaConversation) -> Dict[str, Any]:
    return {
        "id": row.id,
        "user_id": row.user_id,
        "project_id": row.project_id,
        "snapshot_id": row.snapshot_id,
        "report_id": row.report_id,
        "evidence": list(row.evidence or []),
        "model_id": row.model_id,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def turn_to_dict(row: ProjectQaTurn) -> Dict[str, Any]:
    return {
        "id": row.id,
        "conversation_id": row.conversation_id,
        "sequence": int(row.sequence or 0),
        "question": row.question,
        "evidence_ids": list(row.evidence_ids or []),
        "status": row.status,
        "answer": row.answer,
        "accepted": bool(row.accepted),
        "action": row.action,
        "cited_ids": list(row.cited_ids or []),
        "rejected_ids": list(row.rejected_ids or []),
        "citations": list(row.citations or []),
        "missing_evidence_hint": bool(row.missing_evidence_hint),
        "model_id": row.model_id,
        "trace_id": row.trace_id,
        "reason": row.reason,
        "created_at": _iso(row.created_at),
    }


class SqlProjectQAStore:
    """SQLAlchemy 会话存储实现；每次操作独立提交并刷新返回字段。"""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def create_conversation(
        self,
        *,
        user_id: str,
        project_id: str,
        snapshot_id: str,
        report_id: Optional[str],
        evidence: List[Dict[str, Any]],
        model_id: Optional[str],
    ) -> Dict[str, Any]:
        row = ProjectQaConversation(
            user_id=user_id,
            project_id=project_id,
            snapshot_id=snapshot_id,
            report_id=report_id,
            evidence=list(evidence),
            model_id=model_id,
        )
        self.db.add(row)
        try:
            await self.db.commit()
            await self.db.refresh(row)
        except Exception:
            await self.db.rollback()
            raise
        return conversation_to_dict(row)

    async def get_conversation(
        self, conversation_id: str, *, user_id: str
    ) -> Optional[Dict[str, Any]]:
        result = await self.db.execute(
            select(ProjectQaConversation).where(
                ProjectQaConversation.id == conversation_id,
                ProjectQaConversation.user_id == user_id,
            )
        )
        row = result.scalar_one_or_none()
        return conversation_to_dict(row) if row is not None else None

    async def list_turns(
        self, conversation_id: str, *, limit: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        stmt = (
            select(ProjectQaTurn)
            .where(ProjectQaTurn.conversation_id == conversation_id)
            .order_by(ProjectQaTurn.sequence.asc())
        )
        if limit is not None and limit > 0:
            stmt = (
                select(ProjectQaTurn)
                .where(ProjectQaTurn.conversation_id == conversation_id)
                .order_by(ProjectQaTurn.sequence.desc())
                .limit(limit)
            )
            rows = list((await self.db.execute(stmt)).scalars().all())
            rows.reverse()
            return [turn_to_dict(row) for row in rows]
        rows = (await self.db.execute(stmt)).scalars().all()
        return [turn_to_dict(row) for row in rows]

    async def add_turn(
        self, conversation_id: str, **fields: Any
    ) -> Dict[str, Any]:
        # 锁定会话行，串行化同一会话的 sequence 分配（PostgreSQL 行锁）
        await self.db.execute(
            select(ProjectQaConversation.id)
            .where(ProjectQaConversation.id == conversation_id)
            .with_for_update()
        )
        max_seq = await self.db.scalar(
            select(func.coalesce(func.max(ProjectQaTurn.sequence), 0)).where(
                ProjectQaTurn.conversation_id == conversation_id
            )
        )
        sequence = int(max_seq or 0) + 1
        if sequence > MAX_TURNS_PER_CONVERSATION:
            await self.db.rollback()
            raise ProjectQaTurnLimitError("会话轮次超过上限，请新建会话")
        row = ProjectQaTurn(
            conversation_id=conversation_id,
            sequence=sequence,
            question=fields["question"],
            evidence_ids=list(fields.get("evidence_ids") or []),
            status=fields.get("status") or "unknown",
            answer=fields.get("answer") or "",
            accepted=bool(fields.get("accepted")),
            action=fields.get("action") or "",
            cited_ids=list(fields.get("cited_ids") or []),
            rejected_ids=list(fields.get("rejected_ids") or []),
            citations=list(fields.get("citations") or []),
            missing_evidence_hint=bool(fields.get("missing_evidence_hint")),
            model_id=fields.get("model_id"),
            trace_id=fields.get("trace_id"),
            reason=fields.get("reason"),
        )
        self.db.add(row)
        try:
            await self.db.commit()
            await self.db.refresh(row)
        except Exception:
            await self.db.rollback()
            raise
        return turn_to_dict(row)
