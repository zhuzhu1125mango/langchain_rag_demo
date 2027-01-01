"""用户数据导出与账号注销（SEC-14）。

导出返回可移植 JSON（不含密码哈希、API Key 明文/哈希）；
注销按 owner 级联清理数据库记录，并尽力删除向量与 MinIO 原文件。
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Dict, Optional

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import (
    Badcase,
    Document,
    DocumentChunkProvenance,
    DocumentIngestionRun,
    Experiment,
    Feedback,
    KnowledgeBase,
    PersonalMaterialSnapshot,
    PersonalMaterialSnapshotItem,
    PersonalMaterialSnapshotParagraph,
    PersonalNote,
    PersonalNoteAttachment,
    PersonalMemoryCandidate,
    PersonalMemoryIdempotency,
    PersonalMemoryItem,
    PersonalMemoryItemVersion,
    PersonalMemoryStatusTransition,
    PersonalNoteIdempotency,
    PersonalNoteRevision,
    PersonalSourceLink,
    PersonalOutlineConfirmation,
    PersonalWriting,
    PersonalWritingGenerationBatch,
    PersonalWritingVersion,
    PersonalTag,
    ProjectQaConversation,
    ProjectQaTurn,
    RequestTrace,
    Session,
    StrategyExecution,
    StrategyFeedback,
    User,
    UserApiKey,
    WikiPage,
)

from src.utils.error_handling import ErrorSeverity, log_exception

logger = logging.getLogger("rag_system")


def _iso(value: Any) -> Optional[str]:
    return value.isoformat() if hasattr(value, "isoformat") else (str(value) if value is not None else None)


async def export_user_data(db: AsyncSession, user_id: str) -> Dict[str, Any]:
    """导出指定用户的可携带数据（SEC-14）。"""
    uid = uuid.UUID(user_id)
    user = await db.scalar(select(User).where(User.id == uid))
    if user is None:
        raise ValueError("用户不存在")

    kbs = (await db.execute(select(KnowledgeBase).where(KnowledgeBase.owner_id == user_id))).scalars().all()
    docs = (await db.execute(select(Document).where(Document.owner_id == user_id))).scalars().all()
    sessions = (await db.execute(select(Session).where(Session.user_id == user_id))).scalars().all()
    feedbacks = (await db.execute(select(Feedback).where(Feedback.owner_id == user_id))).scalars().all()
    experiments = (await db.execute(select(Experiment).where(Experiment.owner_id == user_id))).scalars().all()
    wiki_pages = (await db.execute(select(WikiPage).where(WikiPage.owner_id == user_id))).scalars().all()
    traces = (await db.execute(select(RequestTrace).where(RequestTrace.user_id == user_id))).scalars().all()
    badcases = (await db.execute(select(Badcase).where(Badcase.user_id == user_id))).scalars().all()
    executions = (
        await db.execute(select(StrategyExecution).where(StrategyExecution.user_id == user_id))
    ).scalars().all()
    api_keys = (await db.execute(select(UserApiKey).where(UserApiKey.user_id == uid))).scalars().all()
    qa_conversations = (
        await db.execute(
            select(ProjectQaConversation)
            .where(ProjectQaConversation.user_id == user_id)
            .order_by(ProjectQaConversation.created_at.asc())
        )
    ).scalars().all()
    qa_turns = []
    qa_conv_ids = [str(conv.id) for conv in qa_conversations]
    if qa_conv_ids:
        qa_turns = (
            await db.execute(
                select(ProjectQaTurn)
                .where(ProjectQaTurn.conversation_id.in_(qa_conv_ids))
                .order_by(ProjectQaTurn.sequence.asc())
            )
        ).scalars().all()
    qa_turns_by_conv: Dict[str, list[Dict[str, Any]]] = {}
    for turn in qa_turns:
        qa_turns_by_conv.setdefault(str(turn.conversation_id), []).append(
            {
                "id": str(turn.id),
                "sequence": int(turn.sequence or 0),
                "question": turn.question,
                "evidence_ids": list(turn.evidence_ids or []),
                "status": turn.status,
                "answer": turn.answer,
                "accepted": bool(turn.accepted),
                "action": turn.action,
                "cited_ids": list(turn.cited_ids or []),
                "rejected_ids": list(turn.rejected_ids or []),
                "citations": list(turn.citations or []),
                "missing_evidence_hint": bool(turn.missing_evidence_hint),
                "model_id": turn.model_id,
                "trace_id": turn.trace_id,
                "reason": turn.reason,
                "created_at": _iso(turn.created_at),
            }
        )

    from src.services.personal_notes_service import export_notes as _export_personal_notes

    personal_export = await _export_personal_notes(db, user_id=user_id, fmt="json")
    from src.services.personal_attachment_service import list_user_attachment_metadata

    personal_attachments = await list_user_attachment_metadata(db, user_id=user_id)
    from src.services.personal_ledger_export import export_personal_source_ledger

    personal_source_ledger = await export_personal_source_ledger(db, user_id=user_id)
    # P3a 文章/提纲/版本/确认/批次：结构化导出，来源引文按当前权限解析
    from src.services.personal_writing_service import export_personal_writings

    personal_writings = await export_personal_writings(db, user_id=user_id)
    # P0-2：记忆确认域实体栏目（候选/条目/版本/状态转换/记忆来源关系），
    # 含撤回等历史状态与导出边界说明；不复制来源笔记正文。
    from src.services.personal_memory_confirm_service import export_memory_confirmation

    personal_memory_confirmation = await export_memory_confirmation(db, user_id=user_id)

    return {
        "exported_at": _iso(__import__("datetime").datetime.now(__import__("datetime").timezone.utc)),
        "user": {
            "id": str(user.id),
            "username": user.username,
            "created_at": _iso(user.created_at),
        },
        "knowledge_bases": [
            {
                "id": str(kb.id),
                "name": kb.name,
                "description": kb.description,
                "created_at": _iso(kb.created_at),
            }
            for kb in kbs
        ],
        "documents": [
            {
                "id": str(doc.id),
                "filename": doc.filename,
                "file_type": doc.file_type,
                "size": doc.size,
                "kb_id": str(doc.kb_id) if doc.kb_id else None,
                "status": doc.status,
                "created_at": _iso(doc.created_at),
            }
            for doc in docs
        ],
        "sessions": [
            {
                "id": str(s.id),
                "title": s.title,
                "messages": s.messages or [],
                "created_at": _iso(s.created_at),
            }
            for s in sessions
        ],
        "feedbacks": [
            {
                "id": str(f.id),
                "session_id": str(f.session_id) if f.session_id else None,
                "rating": f.rating,
                "reason": f.reason,
                "created_at": _iso(f.created_at),
            }
            for f in feedbacks
        ],
        "experiments": [
            {"id": str(e.id), "name": e.name, "status": e.status, "created_at": _iso(e.created_at)}
            for e in experiments
        ],
        "wiki_pages": [
            {"id": str(p.id), "title": p.title, "created_at": _iso(p.created_at)} for p in wiki_pages
        ],
        "traces": [
            {"id": str(t.id), "question": t.question, "created_at": _iso(t.created_at)} for t in traces
        ],
        "badcases": [
            {"id": str(b.id), "question": b.question, "created_at": _iso(b.created_at)} for b in badcases
        ],
        "strategy_executions": [
            {"id": str(x.id), "question": x.question, "created_at": _iso(x.created_at)} for x in executions
        ],
        "api_keys": [
            {"id": str(k.id), "name": k.name, "prefix": k.key_prefix, "created_at": _iso(k.created_at)}
            for k in api_keys
        ],
        "project_qa_conversations": [
            {
                "id": str(conv.id),
                "project_id": conv.project_id,
                "snapshot_id": conv.snapshot_id,
                "report_id": conv.report_id,
                "evidence": list(conv.evidence or []),
                "model_id": conv.model_id,
                "created_at": _iso(conv.created_at),
                "updated_at": _iso(conv.updated_at),
                "turns": qa_turns_by_conv.get(str(conv.id), []),
            }
            for conv in qa_conversations
        ],
        # P1-01：个人空间随笔（仅 active，含不可变修订；不含待清理/已删除正文）
        "personal_notes": personal_export.get("notes", []),
        # P1-04：附件仅导出元数据，不内嵌二进制、存储键或 URL
        "personal_attachments": personal_attachments,
        # P2a 来源账本：仅导出未失效快照与来源关系元数据，边界说明见 boundary
        "personal_source_ledger": personal_source_ledger,
        # P3a 文章/提纲/版本/确认/批次：结构化导出，来源引文按当前权限解析
        "personal_writings": personal_writings,
        # P0-2 记忆确认域：含撤回/暂停历史与撤回边界，不构成生成授权
        "personal_memory_confirmation": personal_memory_confirmation,
    }


async def delete_user_account(db: AsyncSession, user_id: str) -> Dict[str, int]:
    """注销账号并级联清理用户资源（SEC-14）。返回删除计数摘要。"""
    uid = uuid.UUID(user_id)
    summary: Dict[str, int] = {}

    docs = (await db.execute(select(Document).where(Document.owner_id == user_id))).scalars().all()
    kbs = (await db.execute(select(KnowledgeBase).where(KnowledgeBase.owner_id == user_id))).scalars().all()
    # 会话摘要的向量（kb_id="memory"）既不属于任何文档也不属于任何知识库，
    # 只能由会话 ID 反推 document_id；必须在这里先快照，注销后 DB 行就没了。
    session_ids = [
        str(sid)
        for sid in (
            await db.execute(select(Session.id).where(Session.user_id == user_id))
        ).scalars().all()
    ]

    # 向量与对象存储清理：best-effort，失败仅告警，不阻断数据库注销。
    # 但「残留」是永久性的（DB 行删掉后再无任何记录指向这些向量），
    # 所以严重度按后果定：REPORTABLE，而非「等下次重试就好」的 RECOVERABLE。
    # R17：先计算待清理 ID；没有任何文档/知识库向量资源时完全不获取向量库连接，
    # 避免空账号注销也无谓连接 localhost:19530 并产生连接失败 REPORTABLE 噪音。
    doc_ids = [str(doc.id) for doc in docs]
    kb_ids = [str(kb.id) for kb in kbs]
    if doc_ids or kb_ids:
        try:
            from src.services.vector_store import VectorStoreManager

            vector_store = await VectorStoreManager.get_instance()
            if doc_ids:
                try:
                    await vector_store.delete_by_document_ids(doc_ids)
                except Exception as exc:
                    log_exception(
                        logger, exc,
                        action="account.delete.vectors.document",
                        severity=ErrorSeverity.REPORTABLE,
                        message="注销清理文档向量失败：已注销用户的内容仍留在向量库，可被检索命中",
                        user_id=user_id,
                        documents=len(doc_ids),
                    )
            if kb_ids:
                try:
                    await vector_store.delete_by_kb_ids(kb_ids)
                except Exception as exc:
                    log_exception(
                        logger, exc,
                        action="account.delete.vectors.kb",
                        severity=ErrorSeverity.REPORTABLE,
                        message="注销清理知识库向量失败：已注销用户的内容仍留在向量库，可被检索命中",
                        user_id=user_id,
                        knowledge_bases=len(kb_ids),
                    )
        except Exception as exc:
            log_exception(
                logger, exc,
                action="account.delete.vectors.connect",
                severity=ErrorSeverity.REPORTABLE,
                message="注销时向量库不可用，本次注销的全部向量未清理（数据残留）",
                user_id=user_id,
                documents=len(doc_ids),
                knowledge_bases=len(kb_ids),
            )

    try:
        from src.services.minio_service import MinioService

        minio = await MinioService.get_instance()
        for doc in docs:
            if doc.file_path:
                try:
                    await minio.delete_file_async(doc.file_path)
                except Exception as exc:
                    log_exception(
                        logger, exc,
                        action="account.delete.objects.document",
                        severity=ErrorSeverity.RECOVERABLE,
                        message="注销删除原文件失败，继续其余清理",
                        doc_id=doc.id,
                    )
    except Exception as exc:
        log_exception(
            logger, exc,
            action="account.delete.objects.connect",
            severity=ErrorSeverity.RECOVERABLE,
            message="注销时 MinIO 不可用，跳过原文件清理",
            user_id=user_id,
        )

    # P1-04 / P2a：账号注销清理 personal/{user_id}/ 对象前缀。
    # 附件行会随账号事务删除，因此清理任务必须独立持久登记在同一事务中；存储删除在提交后执行，
    # 失败时任务留存、可观察、退避并可由后台/进程重启后重试。
    account_cleanup_task_id: Optional[str] = None
    existing_attachments = (
        await db.execute(
            select(PersonalNoteAttachment.id)
            .where(PersonalNoteAttachment.user_id == user_id)
            .limit(1)
        )
    ).scalars().all()
    # 附件占位可能尚未提交/已被级联删除，但首个对象写入前登记的在途上传证据仍在。
    from src.models.personal_inflight_upload import PersonalInflightUpload

    existing_inflight_uploads = (
        await db.execute(
            select(PersonalInflightUpload.id)
            .where(PersonalInflightUpload.user_id == user_id)
            .limit(1)
        )
    ).scalars().all()
    if existing_attachments or existing_inflight_uploads:
        from src.services.personal_cleanup_service import register_account_cleanup_task

        account_cleanup_task_id = await register_account_cleanup_task(
            db, user_id=user_id, storage_prefix=f"personal/{user_id}/"
        )
        summary["personal_cleanup_tasks_registered"] = 1

    # P0-2：全部数据库清理在同一事务内；先锁 users 行，与迟到的记忆写操作
    # （confirm/PATCH/withdraw 等也会对同一行 FOR UPDATE）互斥。任一步失败整体
    # 回滚，不留下半清理状态，任务可安全重试。
    try:
        locked_user = (
            await db.execute(select(User.id).where(User.id == uid).with_for_update())
        ).first()
        if locked_user is None:
            raise ValueError("用户不存在或已注销")

        execution_ids = select(StrategyExecution.id).where(StrategyExecution.user_id == user_id)
        result = await db.execute(delete(StrategyFeedback).where(StrategyFeedback.execution_id.in_(execution_ids)))
        summary["strategy_feedbacks"] = result.rowcount or 0
        for model, column, label in (
            (Feedback, Feedback.owner_id, "feedbacks"),
            (Experiment, Experiment.owner_id, "experiments"),
            (Session, Session.user_id, "sessions"),
            (Document, Document.owner_id, "documents"),
            (KnowledgeBase, KnowledgeBase.owner_id, "knowledge_bases"),
            (WikiPage, WikiPage.owner_id, "wiki_pages"),
            (RequestTrace, RequestTrace.user_id, "traces"),
            (Badcase, Badcase.user_id, "badcases"),
            (StrategyExecution, StrategyExecution.user_id, "strategy_executions"),
        ):
            result = await db.execute(delete(model).where(column == user_id))
            summary[label] = result.rowcount or 0

        # M3-01c 文档摄入溯源：随用户文档一并清理（含切片映射，避免注销后残留）
        doc_ids_for_prov = [str(doc.id) for doc in docs]
        if doc_ids_for_prov:
            result = await db.execute(
                delete(DocumentChunkProvenance).where(
                    DocumentChunkProvenance.document_id.in_(doc_ids_for_prov)
                )
            )
            summary["document_chunk_provenance"] = result.rowcount or 0
            result = await db.execute(
                delete(DocumentIngestionRun).where(
                    DocumentIngestionRun.document_id.in_(doc_ids_for_prov)
                )
            )
            summary["document_ingestion_runs"] = result.rowcount or 0

        # 项目助手带引用追问：先删轮次再删会话，确保用户注销后证据与问答不残留
        qa_conversation_ids = select(ProjectQaConversation.id).where(
            ProjectQaConversation.user_id == user_id
        )
        result = await db.execute(
            delete(ProjectQaTurn).where(ProjectQaTurn.conversation_id.in_(qa_conversation_ids))
        )
        summary["project_qa_turns"] = result.rowcount or 0
        result = await db.execute(
            delete(ProjectQaConversation).where(ProjectQaConversation.user_id == user_id)
        )
        summary["project_qa_conversations"] = result.rowcount or 0

        # P3a 写作持久化：先删批次/确认/版本，再删写作聚合根
        # （写作来源链接随后由 PersonalSourceLink 按 user_id 统一清理）。
        result = await db.execute(
            delete(PersonalWritingGenerationBatch).where(
                PersonalWritingGenerationBatch.user_id == user_id
            )
        )
        summary["personal_writing_batches"] = result.rowcount or 0
        result = await db.execute(
            delete(PersonalOutlineConfirmation).where(
                PersonalOutlineConfirmation.user_id == user_id
            )
        )
        summary["personal_outline_confirmations"] = result.rowcount or 0
        result = await db.execute(
            delete(PersonalWritingVersion).where(PersonalWritingVersion.user_id == user_id)
        )
        summary["personal_writing_versions"] = result.rowcount or 0
        result = await db.execute(
            delete(PersonalWriting).where(PersonalWriting.user_id == user_id)
        )
        summary["personal_writings"] = result.rowcount or 0

        # P0-2 A2 记忆确认域：先删状态转换/幂等/不可变版本/条目/候选，
        # 再删指向 memory_candidate / memory_item_version 的来源关系。
        result = await db.execute(
            delete(PersonalMemoryStatusTransition).where(
                PersonalMemoryStatusTransition.user_id == user_id
            )
        )
        summary["personal_memory_status_transitions"] = result.rowcount or 0
        result = await db.execute(
            delete(PersonalMemoryIdempotency).where(
                PersonalMemoryIdempotency.user_id == user_id
            )
        )
        summary["personal_memory_idempotency"] = result.rowcount or 0
        result = await db.execute(
            delete(PersonalMemoryItemVersion).where(
                PersonalMemoryItemVersion.user_id == user_id
            )
        )
        summary["personal_memory_item_versions"] = result.rowcount or 0
        result = await db.execute(
            delete(PersonalMemoryItem).where(PersonalMemoryItem.user_id == user_id)
        )
        summary["personal_memory_items"] = result.rowcount or 0
        result = await db.execute(
            delete(PersonalMemoryCandidate).where(
                PersonalMemoryCandidate.user_id == user_id
            )
        )
        summary["personal_memory_candidates"] = result.rowcount or 0
        result = await db.execute(
            delete(PersonalSourceLink).where(
                PersonalSourceLink.user_id == user_id,
                PersonalSourceLink.target_type.in_(
                    ["memory_candidate", "memory_item_version"]
                ),
            )
        )
        summary["personal_memory_source_links"] = result.rowcount or 0

        # P2a-01 来源账本：同事务删除其余来源关系、快照段落、素材项与快照
        # （含 selection_spec 查询词/标签/ID）；上面的记忆目标链接在此作为兜底。
        result = await db.execute(
            delete(PersonalSourceLink).where(PersonalSourceLink.user_id == user_id)
        )
        summary["personal_source_links"] = result.rowcount or 0
        result = await db.execute(
            delete(PersonalMaterialSnapshotParagraph).where(
                PersonalMaterialSnapshotParagraph.user_id == user_id
            )
        )
        summary["personal_material_snapshot_paragraphs"] = result.rowcount or 0
        result = await db.execute(
            delete(PersonalMaterialSnapshotItem).where(
                PersonalMaterialSnapshotItem.user_id == user_id
            )
        )
        summary["personal_material_snapshot_items"] = result.rowcount or 0
        result = await db.execute(
            delete(PersonalMaterialSnapshot).where(
                PersonalMaterialSnapshot.user_id == user_id
            )
        )
        summary["personal_material_snapshots"] = result.rowcount or 0

        # P1-01 个人随笔：幂等记录、标签、修订与主记录全部清理（不残留私人内容）
        result = await db.execute(
            delete(PersonalNoteIdempotency).where(
                PersonalNoteIdempotency.user_id == user_id
            )
        )
        summary["personal_note_idempotency"] = result.rowcount or 0
        result = await db.execute(delete(PersonalTag).where(PersonalTag.user_id == user_id))
        summary["personal_tags"] = result.rowcount or 0
        result = await db.execute(
            delete(PersonalNoteRevision).where(PersonalNoteRevision.user_id == user_id)
        )
        summary["personal_note_revisions"] = result.rowcount or 0
        result = await db.execute(
            delete(PersonalNoteAttachment).where(PersonalNoteAttachment.user_id == user_id)
        )
        summary["personal_attachments"] = result.rowcount or 0
        summary["personal_note_attachments_remaining"] = result.rowcount or 0
        result = await db.execute(
            delete(PersonalNote).where(PersonalNote.user_id == user_id)
        )
        summary["personal_notes"] = result.rowcount or 0

        # UserApiKey.user_id 是 UUID 列，需用 UUID 绑定避免类型不匹配
        result = await db.execute(delete(UserApiKey).where(UserApiKey.user_id == uid))
        summary["api_keys"] = result.rowcount or 0

        result = await db.execute(delete(User).where(User.id == uid))
        summary["users"] = result.rowcount or 0
        await db.commit()
    except Exception:
        # 清理失败整体回滚：已删行恢复，账号仍在，任务可重试，不留半清理。
        await db.rollback()
        raise

    # 账号事务提交后立即尝试对象前缀清理；失败保留独立任务并记录 REPORTABLE，供退避/重启重试。
    if account_cleanup_task_id is not None:
        try:
            from src.services.personal_cleanup_service import process_account_cleanup_task

            cleanup_outcome = await process_account_cleanup_task(
                db, task_id=account_cleanup_task_id
            )
            summary["personal_attachment_objects_removed"] = int(
                cleanup_outcome.get("objects_removed", 0)
            )
            if cleanup_outcome.get("failed"):
                summary["personal_attachment_cleanup_failed"] = 1
                log_exception(
                    logger,
                    RuntimeError("account_attachment_cleanup_failed"),
                    action="account.delete.attachments",
                    severity=ErrorSeverity.REPORTABLE,
                    message="注销清理个人图片附件对象失败：持久清理任务已保留，可退避重试",
                    user_id=user_id,
                    cleanup_task_id=account_cleanup_task_id,
                )
        except Exception as exc:  # noqa: BLE001
            # 任务已在注销事务中持久化；此处只记录，不能回滚已提交的注销。
            summary["personal_attachment_cleanup_failed"] = 1
            log_exception(
                logger, exc,
                action="account.delete.attachments",
                severity=ErrorSeverity.REPORTABLE,
                message="注销后立即清理图片对象失败，持久清理任务等待后台/重启重试",
                user_id=user_id,
                cleanup_task_id=account_cleanup_task_id,
            )

    # 会话记忆向量：注销后这批摘要再无任何元数据指向，也无法按库删除
    # （kb_id="memory" 不是 UUID，会被 _safe_id 白名单拒绝），只能按会话清。
    from src.services.agent_memory import delete_session_memories

    await delete_session_memories(
        session_ids, action="account.delete.memory_vectors", user_id=user_id
    )

    # 内容删除后失效语义缓存与知识库列表缓存
    from src.services.semantic_cache_service import schedule_invalidation

    for kb in kbs:
        try:
            schedule_invalidation(str(kb.id))
        except Exception as exc:
            log_exception(
                logger, exc,
                action="account.delete.invalidate_semantic_cache",
                severity=ErrorSeverity.RECOVERABLE,
                message="注销后失效语义缓存失败，旧答案将按 TTL 自然过期",
                kb_id=kb.id,
            )
    try:
        # 注意：invalidate_kb_list_cache 属 api.knowledge_base，不在 services.cache_service；
        # 此前写错模块导致 ImportError 被静默吞掉，注销后列表缓存从未失效。
        from src.api.knowledge_base import invalidate_kb_list_cache

        await invalidate_kb_list_cache(user_id)
    except Exception as exc:
        log_exception(
            logger, exc,
            action="account.delete.invalidate_kb_list_cache",
            severity=ErrorSeverity.RECOVERABLE,
            message="注销后失效知识库列表缓存失败，前端可能短暂显示已删除知识库",
            user_id=user_id,
        )
    return summary
