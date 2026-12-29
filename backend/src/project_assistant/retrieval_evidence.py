"""M3-01 请求级检索证据采集（纯数据结构 + 请求级收集器）。

边界：
- 只记录候选标识、排名、标量分数、长度/摘要与截断原因，默认不保存正文；
- 空上下文（非管线调用/未绑定 collector）全部 no-op，采集失败不影响检索；
- 同一请求一个 trace_id，通过 ContextVar 绑定；子任务共享同一 collector 对象；
- 输出有每阶段候选上限与总字节上限，超限标记截断原因，不静默丢弃阶段。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import uuid
from contextvars import ContextVar
from typing import Any, Dict, Iterable, List, Optional, Sequence

logger = logging.getLogger("rag_system")

SCHEMA_VERSION = 2
MAX_CANDIDATES_PER_STAGE = 50
MAX_EVIDENCE_BYTES = 64 * 1024
MAX_STAGE_DETAIL_ITEMS = 50
MAX_REWRITTEN_QUERIES = 8
MAX_REWRITTEN_CHARS = 200
MAX_ID_CHARS = 160
MAX_HEADING_CHARS = 160
MAX_REASON_CHARS = 120
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

STAGE_ORDER = {
    "query_parse": 10,
    "retrieval_plan": 15,
    "dense_recall": 20,
    "sparse_recall": 30,
    "fusion": 40,
    "rerank": 50,
    "top_k_truncation": 60,
    "neighbor_expand": 70,
    "section_expand": 80,
    "relevance_gate": 90,
    "context": 100,
    "chunk_identity": 110,
    "answer": 120,
}
_ALLOWED_STATUSES = {"done", "skipped", "error", "fallback", "suppressed"}
_ALLOWED_DISPOSITIONS = {
    "selected",
    "in_rerank_window",
    "in_rrf_top_k",
    "dropped_channel_limit",
    "dropped_rerank_window",
    "dropped_rrf_top_k",
    "below_min_score",
    "outside_top_k",
    "gated_out",
    "in_context",
    "expanded",
    "dropped_top_k",
}
_SCORE_FIELDS = {
    "dense_score",
    "sparse_score",
    "rrf_score",
    "rerank_score",
    "score",
}


def _clean_text(value: Any, limit: int) -> Optional[str]:
    if value is None:
        return None
    text = _CONTROL_RE.sub("", str(value)).strip()
    if not text:
        return None
    return text[:limit]


def _round_number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return round(number, 6)


def _sanitize_value(value: Any, depth: int = 0) -> Any:
    if depth > 4:
        return None
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return _round_number(value) if isinstance(value, float) else value
    if isinstance(value, str):
        return _clean_text(value, 200)
    if isinstance(value, (list, tuple)):
        items = [_sanitize_value(item, depth + 1) for item in list(value)[:MAX_STAGE_DETAIL_ITEMS]]
        return [item for item in items if item is not None]
    if isinstance(value, dict):
        cleaned: Dict[str, Any] = {}
        for key in list(value.keys())[:MAX_STAGE_DETAIL_ITEMS]:
            name = _clean_text(key, 64)
            if not name:
                continue
            item = _sanitize_value(value.get(key), depth + 1)
            if item is not None:
                cleaned[name] = item
        return cleaned
    return _clean_text(value, 200)


def _meta_get(item: Any, key: str, default: Any = None) -> Any:
    if isinstance(item, dict):
        if key in item:
            return item.get(key)
        metadata = item.get("metadata")
        if isinstance(metadata, dict) and key in metadata:
            return metadata.get(key)
        return default
    metadata = getattr(item, "metadata", None)
    if isinstance(metadata, dict) and key in metadata:
        return metadata.get(key)
    return getattr(item, key, default)


def _content_of(item: Any) -> str:
    if isinstance(item, dict):
        content = item.get("content")
        if content is None:
            content = item.get("page_content")
        return content if isinstance(content, str) else ""
    content = getattr(item, "page_content", None)
    return content if isinstance(content, str) else ""


def canonical_chunk_key(item: Any) -> Optional[str]:
    """稳定切片身份：document_id#chunk_index；缺失时退回向量 ID 或内容摘要。"""
    document_id = _meta_get(item, "document_id")
    chunk_index = _meta_get(item, "chunk_index")
    if document_id not in (None, "") and chunk_index is not None:
        try:
            index_text = str(int(chunk_index))
        except (TypeError, ValueError):
            index_text = str(chunk_index)
        return f"{document_id}#{index_text}"
    vector_id = item.get("id") if isinstance(item, dict) else _meta_get(item, "id")
    if vector_id not in (None, ""):
        return str(vector_id)
    content = _content_of(item)
    if content:
        digest = hashlib.sha256(content.encode("utf-8", errors="ignore")).hexdigest()[:16]
        return f"content:{digest}"
    return None


def candidate_from_item(
    item: Any,
    *,
    rank: int,
    score_type: str,
    score: Any = None,
    disposition: Optional[str] = None,
    reason: Optional[str] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """把原始检索结果/Document 归一为诊断候选（不含正文）。"""
    content = _content_of(item)
    vector_id = item.get("id") if isinstance(item, dict) else _meta_get(item, "id")
    document_id = _meta_get(item, "document_id")
    chunk_index = _meta_get(item, "chunk_index")
    candidate_id = canonical_chunk_key(item)
    if score is None:
        score = _meta_get(item, "score")
    candidate: Dict[str, Any] = {
        "candidate_id": _clean_text(candidate_id, MAX_ID_CHARS),
        "rank": int(rank),
        "score_type": _clean_text(score_type, 32) or "unknown",
        "score": _round_number(score),
    }
    vector_text = _clean_text(vector_id, MAX_ID_CHARS)
    if vector_text:
        candidate["vector_id"] = vector_text
    document_text = _clean_text(document_id, MAX_ID_CHARS)
    if document_text:
        candidate["document_id"] = document_text
    if chunk_index is not None:
        try:
            candidate["chunk_index"] = int(chunk_index)
        except (TypeError, ValueError):
            candidate["chunk_index"] = _clean_text(chunk_index, 40)
    for field in ("dense_score", "sparse_score", "rrf_score", "rerank_score"):
        value = _meta_get(item, field)
        if value is not None:
            rounded = _round_number(value)
            if rounded is not None:
                candidate[field] = rounded
    score_source = _clean_text(_meta_get(item, "score_source"), 32)
    if score_source:
        candidate["score_source"] = score_source
    structure_kind = _clean_text(_meta_get(item, "structure_kind"), 32)
    if structure_kind:
        candidate["structure_kind"] = structure_kind
    heading = _clean_text(_meta_get(item, "heading_path"), MAX_HEADING_CHARS)
    if heading:
        candidate["heading_path"] = heading
    source_kind = _clean_text(_meta_get(item, "source_kind"), 32)
    if source_kind:
        candidate["source_kind"] = source_kind
    if content:
        candidate["content_chars"] = len(content)
        candidate["content_sha256_prefix"] = hashlib.sha256(
            content.encode("utf-8", errors="ignore")
        ).hexdigest()[:16]
    if disposition:
        candidate["disposition"] = (
            disposition if disposition in _ALLOWED_DISPOSITIONS else _clean_text(disposition, 40)
        )
    clean_reason = _clean_text(reason, MAX_REASON_CHARS)
    if clean_reason:
        candidate["reason"] = clean_reason
    if extra:
        for key, value in extra.items():
            if key in _SCORE_FIELDS or key in candidate:
                continue
            name = _clean_text(key, 64)
            if not name:
                continue
            sanitized = _sanitize_value(value)
            if sanitized is not None:
                candidate[name] = sanitized
    return candidate


def candidate_keys(items: Sequence[Any]) -> List[str]:
    keys: List[str] = []
    for item in items:
        key = canonical_chunk_key(item)
        if key and key not in keys:
            keys.append(key)
    return keys


def snapshot_retrieval_config() -> Dict[str, Any]:
    """读取当前进程实际生效的检索配置（含请求级 A/B 覆盖）。"""
    config: Dict[str, Any] = {}
    try:
        from src.config import settings

        processing = settings.processing
        fields = (
            "TOP_K",
            "KB_HYBRID_SEARCH_TOP_K",
            "KB_HYBRID_RERANK_TOP_K",
            "KB_RRF_K",
            "KB_RERANK_ENABLED",
            "KB_RERANK_MODEL",
            "KB_RERANK_MIN_SCORE",
            "KB_RERANK_TABLE_TIE_EPS",
            "KB_TABLE_FOLD_ENABLED",
            "KB_MULTI_QUERY_ENABLED",
            "KB_MULTI_QUERY_CHANNEL_TOP_K",
            "KB_MULTI_QUERY_PER_QUERY_QUOTA",
            "KB_MULTI_QUERY_RERANK_MAX_SUBQUERY",
            "KB_NEIGHBOR_EXPAND_ENABLED",
            "KB_NEIGHBOR_EXPAND_BUDGET_CHARS",
            "KB_SECTION_EXPAND_ENABLED",
            "KB_SECTION_EXPAND_BUDGET_CHARS",
            "KB_SECTION_EXPAND_MAX_SECTIONS",
            "KB_SECTION_EXPAND_MAX_DISTANCE",
            "KB_SECTION_EXPAND_SKIP_SCORE",
            "KB_SECTION_EXPAND_MIN_SECTION_SCORE",
            "KB_SECTION_EXPAND_TITLE_GAP",
            "KB_SECTION_EXPAND_MAX_BLOCKS_PER_SECTION",
            "KB_RELEVANCE_SCORE_THRESHOLD",
        )
        for field in fields:
            if hasattr(processing, field):
                value = getattr(processing, field)
                config[field] = _sanitize_value(value)
        # 记录语义/精确缓存开关实际生效值（关闭时 lookup_exact/lookup/store 全部跳过）
        config["SEMANTIC_CACHE_ENABLED"] = _sanitize_value(
            bool(settings.semantic_cache.SEMANTIC_CACHE_ENABLED)
        )
        try:
            from src.services.milvus_common import _ab_rerank_top_k

            config["rerank_window_effective"] = _sanitize_value(_ab_rerank_top_k())
        except Exception:  # noqa: BLE001 —— 配置快照失败不影响采集
            pass
    except Exception as exc:  # noqa: BLE001
        logger.debug("读取检索配置快照失败: %s", exc)
    return config


class RetrievalSpan:
    """一次检索调用的独立身份（管线检索 / Agent 工具单次调用）。"""

    def __init__(self, collector: "RetrievalEvidenceCollector", meta: Dict[str, Any]) -> None:
        self._collector = collector
        self._meta = meta
        self._started = time.perf_counter()
        self.finished = False

    @property
    def retrieval_id(self) -> str:
        return str(self._meta["retrieval_id"])

    @property
    def meta(self) -> Dict[str, Any]:
        return self._meta

    def record_stage(
        self,
        name: str,
        *,
        stage_key: Optional[str] = None,
        status: str = "done",
        latency_ms: Any = 0,
        reason: Optional[str] = None,
        candidates: Optional[Sequence[Dict[str, Any]]] = None,
        candidate_count: Optional[int] = None,
        detail: Optional[Dict[str, Any]] = None,
        order: Optional[int] = None,
    ) -> Dict[str, Any]:
        return self._collector._record_stage_entry(
            name,
            retrieval=self._meta,
            stage_key=stage_key,
            status=status,
            latency_ms=latency_ms,
            reason=reason,
            candidates=candidates,
            candidate_count=candidate_count,
            detail=detail,
            order=order,
        )

    def record_context(
        self,
        status: str,
        *,
        candidates: Optional[Sequence[Any]] = None,
        reason: Optional[str] = None,
        count: Optional[int] = None,
    ) -> None:
        self._collector._record_context_entry(
            self.retrieval_id,
            self._meta,
            status,
            candidates=candidates,
            reason=reason,
            count=count,
        )

    def record_chunk_identity(self) -> None:
        self._collector.record_chunk_identity(retrieval_id=self.retrieval_id)

    def update(self, **fields: Any) -> None:
        for key in (
            "call_id",
            "round",
            "tool_name",
            "query_preview",
            "kb_scope",
            "permission_check",
            "status",
            "reason",
            "error_type",
        ):
            if key in fields:
                value = fields[key]
                if key in {"kb_scope", "round", "call_id", "tool_name", "permission_check"}:
                    self._meta[key] = _sanitize_value(value) if isinstance(value, (dict, list)) else value
                else:
                    self._meta[key] = _clean_text(value, 200) if isinstance(value, str) else value

    def finish(
        self,
        status: str = "done",
        *,
        reason: Optional[str] = None,
        error_type: Optional[str] = None,
        latency_ms: Optional[int] = None,
    ) -> None:
        if self.finished:
            return
        self._meta["status"] = status if status in {
            "done", "empty", "error", "denied", "skipped", "suppressed", "fallback", "incomplete"
        } else "done"
        self._meta["reason"] = _clean_text(reason, MAX_REASON_CHARS)
        self._meta["error_type"] = _clean_text(error_type, 120)
        if latency_ms is None:
            elapsed = int((time.perf_counter() - self._started) * 1000)
        else:
            try:
                elapsed = max(0, int(latency_ms))
            except (TypeError, ValueError):
                elapsed = 0
        self._meta["latency_ms"] = elapsed
        self.finished = True


class RetrievalEvidenceCollector:
    """单请求检索证据收集器（内存对象，由请求上下文持有）。

    支持同一请求下多次独立检索（管线检索 / Agent kb_search 多轮多调用）：
    - 顶层 ``stages`` 仍是扁平阶段列表，每个阶段带 ``retrieval_id``（兼容旧消费方）；
    - 顶层 ``retrievals`` 列出每次检索的身份、路径、调用轮次、范围、权限校验与上下文；
    - 无 span 的直接 ``record_stage`` 仍记录为根阶段（兼容单测/旧调用方）。
    """

    def __init__(
        self,
        trace_id: str,
        *,
        config: Optional[Dict[str, Any]] = None,
        max_bytes: int = MAX_EVIDENCE_BYTES,
    ) -> None:
        self.trace_id = str(trace_id or uuid.uuid4())
        self.config = _sanitize_value(config if config is not None else snapshot_retrieval_config())
        if not isinstance(self.config, dict):
            self.config = {}
        self.max_bytes = max(1024, int(max_bytes))
        self._started = time.time()
        self._stages: List[Dict[str, Any]] = []
        self._retrievals: List[Dict[str, Any]] = []
        self._retrieval_by_id: Dict[str, Dict[str, Any]] = {}
        self._retrieval_seq = 0
        self._root_context: Optional[Dict[str, Any]] = None
        self._contexts: Dict[str, Optional[Dict[str, Any]]] = {}
        self._answer_ref: Optional[Dict[str, Any]] = None
        self._seq = 0

    # ------------------------------------------------------------------
    # 检索调用身份
    # ------------------------------------------------------------------
    def begin_retrieval(
        self,
        path: str,
        *,
        query: Optional[str] = None,
        call_id: Optional[str] = None,
        round: Any = None,
        tool_name: Optional[str] = None,
        kb_scope: Optional[Dict[str, Any]] = None,
        permission_check: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> RetrievalSpan:
        self._retrieval_seq += 1
        retrieval_id = f"r{self._retrieval_seq}"
        try:
            round_value = int(round) if round is not None else None
        except (TypeError, ValueError):
            round_value = None
        meta: Dict[str, Any] = {
            "_seq": self._retrieval_seq,
            "retrieval_id": retrieval_id,
            "path": _clean_text(path, 64) or "unknown",
            "call_id": _clean_text(call_id, 120),
            "round": round_value,
            "tool_name": _clean_text(tool_name, 64),
            "query_preview": _clean_text(query, 200),
            "kb_scope": _sanitize_value(kb_scope) if isinstance(kb_scope, dict) else None,
            "permission_check": _clean_text(permission_check, 32),
            "status": "running",
            "reason": None,
            "error_type": None,
            "latency_ms": None,
        }
        if isinstance(metadata, dict):
            cleaned = _sanitize_value(metadata)
            if isinstance(cleaned, dict):
                meta["detail"] = cleaned
        self._retrievals.append(meta)
        self._retrieval_by_id[retrieval_id] = meta
        self._contexts[retrieval_id] = None
        return RetrievalSpan(self, meta)

    # ------------------------------------------------------------------
    # 阶段/上下文/切片身份记录
    # ------------------------------------------------------------------
    def _record_stage_entry(
        self,
        name: str,
        *,
        retrieval: Optional[Dict[str, Any]] = None,
        stage_key: Optional[str] = None,
        status: str = "done",
        latency_ms: Any = 0,
        reason: Optional[str] = None,
        candidates: Optional[Sequence[Dict[str, Any]]] = None,
        candidate_count: Optional[int] = None,
        detail: Optional[Dict[str, Any]] = None,
        order: Optional[int] = None,
    ) -> Dict[str, Any]:
        stage_name = _clean_text(name, 64) or "unknown"
        normalized = [dict(item) for item in (candidates or []) if isinstance(item, dict)]
        total = int(candidate_count) if candidate_count is not None else len(normalized)
        capped = normalized[:MAX_CANDIDATES_PER_STAGE]
        omitted = max(int(total) - len(capped), len(normalized) - len(capped), 0)
        truncated = omitted > 0
        try:
            latency_value = max(0, int(latency_ms or 0))
        except (TypeError, ValueError):
            latency_value = 0
        clean_status = status if status in _ALLOWED_STATUSES else "done"
        entry: Dict[str, Any] = {
            "name": stage_name,
            "stage_key": _clean_text(stage_key, 80) or stage_name,
            "order": int(order if order is not None else STAGE_ORDER.get(stage_name, 999)),
            "status": clean_status,
            "latency_ms": latency_value,
            "reason": _clean_text(reason, MAX_REASON_CHARS),
            "candidate_count": total,
            "returned_count": len(capped),
            "omitted_count": omitted,
            "truncated": truncated,
            "truncated_reason": "evidence_candidate_cap" if truncated else None,
            "candidates": capped,
            "detail": _sanitize_value(detail) if isinstance(detail, dict) else None,
        }
        if retrieval is not None:
            entry["retrieval_id"] = retrieval["retrieval_id"]
        self._seq += 1
        self._stages.append(
            {
                "_seq": self._seq,
                "_rseq": int(retrieval["_seq"]) if retrieval is not None else 0,
                **entry,
            }
        )
        return entry

    def record_stage(
        self,
        name: str,
        *,
        stage_key: Optional[str] = None,
        status: str = "done",
        latency_ms: Any = 0,
        reason: Optional[str] = None,
        candidates: Optional[Sequence[Dict[str, Any]]] = None,
        candidate_count: Optional[int] = None,
        detail: Optional[Dict[str, Any]] = None,
        order: Optional[int] = None,
    ) -> Dict[str, Any]:
        return self._record_stage_entry(
            name,
            retrieval=None,
            stage_key=stage_key,
            status=status,
            latency_ms=latency_ms,
            reason=reason,
            candidates=candidates,
            candidate_count=candidate_count,
            detail=detail,
            order=order,
        )

    @staticmethod
    def _build_context(
        status: str,
        *,
        candidates: Optional[Sequence[Any]] = None,
        reason: Optional[str] = None,
        count: Optional[int] = None,
    ) -> Dict[str, Any]:
        keys: List[str] = []
        if candidates:
            for item in candidates:
                key = item.get("candidate_id") if isinstance(item, dict) else canonical_chunk_key(item)
                key_text = _clean_text(key, MAX_ID_CHARS)
                if key_text and key_text not in keys:
                    keys.append(key_text)
        total = int(count) if count is not None else len(keys)
        return {
            "status": _clean_text(status, 32) or "unknown",
            "count": total,
            "candidate_keys": keys[:MAX_CANDIDATES_PER_STAGE],
            "reason": _clean_text(reason, MAX_REASON_CHARS),
        }

    def _record_context_entry(
        self,
        retrieval_id: Optional[str],
        retrieval: Optional[Dict[str, Any]],
        status: str,
        *,
        candidates: Optional[Sequence[Any]] = None,
        reason: Optional[str] = None,
        count: Optional[int] = None,
    ) -> None:
        context = self._build_context(
            status, candidates=candidates, reason=reason, count=count
        )
        if retrieval_id is None:
            self._root_context = context
        else:
            self._contexts[retrieval_id] = context
        if retrieval is not None:
            retrieval["context"] = context

    def record_context(
        self,
        status: str,
        *,
        candidates: Optional[Sequence[Any]] = None,
        reason: Optional[str] = None,
        count: Optional[int] = None,
    ) -> None:
        self._record_context_entry(
            None, None, status, candidates=candidates, reason=reason, count=count
        )

    def record_answer(
        self,
        answer: Optional[str],
        *,
        completed: bool = True,
        reason: Optional[str] = None,
        finish_reason: Optional[str] = None,
    ) -> None:
        from src.project_assistant.answer_quality import assess_final_answer

        text = answer if isinstance(answer, str) else ""
        validity = assess_final_answer(
            text,
            completed=completed,
            finish_reason=finish_reason,
            reason=reason,
        )
        self._answer_ref = {
            "field": "final_answer",
            "chars": len(text),
            "sha256_prefix": hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()[:16] if text else None,
            "completed": bool(completed),
            "finish_reason": validity.get("finish_reason"),
            "validity": validity,
            "reason": _clean_text(reason if reason else (None if completed else "generation_incomplete"), MAX_REASON_CHARS),
        }
        self.record_stage(
            "answer",
            status="done" if completed else "error",
            latency_ms=0,
            reason=None if completed else (reason or "generation_incomplete"),
            detail=self._answer_ref,
        )

    def record_chunk_identity(self, *, retrieval_id: Optional[str] = None) -> None:
        """汇总本次（或指定检索调用）出现过的切片身份（仅元数据/摘要，不含正文）。"""
        target_root = retrieval_id is None
        scoped_stages = [
            stage
            for stage in self._stages
            if (
                (stage.get("retrieval_id") is None)
                if target_root
                else (stage.get("retrieval_id") == retrieval_id)
            )
        ]
        if any(stage.get("name") == "chunk_identity" for stage in scoped_stages):
            return
        seen: Dict[str, Dict[str, Any]] = {}
        for stage in scoped_stages:
            for candidate in stage.get("candidates") or []:
                if not isinstance(candidate, dict):
                    continue
                key = candidate.get("candidate_id")
                if not key or key in seen:
                    continue
                identity: Dict[str, Any] = {
                    "candidate_id": key,
                    "rank": len(seen) + 1,
                    "score_type": "identity",
                    "score": None,
                }
                for field in (
                    "vector_id",
                    "document_id",
                    "chunk_index",
                    "heading_path",
                    "source_kind",
                    "content_chars",
                    "content_sha256_prefix",
                ):
                    if field in candidate:
                        identity[field] = candidate[field]
                seen[str(key)] = identity
                if len(seen) >= MAX_CANDIDATES_PER_STAGE:
                    break
            if len(seen) >= MAX_CANDIDATES_PER_STAGE:
                break
        if seen:
            if target_root:
                self.record_stage(
                    "chunk_identity",
                    candidate_count=len(seen),
                    candidates=list(seen.values()),
                    detail={"unique_chunk_count": len(seen)},
                )
            else:
                retrieval = self._retrieval_by_id.get(str(retrieval_id))
                if retrieval is not None:
                    self._record_stage_entry(
                        "chunk_identity",
                        retrieval=retrieval,
                        candidate_count=len(seen),
                        candidates=list(seen.values()),
                        detail={"unique_chunk_count": len(seen)},
                    )

    def _serialize_size(self, data: Dict[str, Any]) -> int:
        return len(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    def finalize(self) -> Dict[str, Any]:
        ordered_stages = sorted(
            self._stages,
            key=lambda item: (int(item.get("_rseq") or 0), int(item.get("order") or 0), int(item["_seq"])),
        )
        stages: List[Dict[str, Any]] = []
        for stage in ordered_stages:
            copy = {k: v for k, v in stage.items() if k not in ("_seq", "_rseq")}
            copy["candidates"] = [dict(c) for c in (stage.get("candidates") or [])]
            copy["detail"] = dict(stage["detail"]) if isinstance(stage.get("detail"), dict) else None
            stages.append(copy)
        retrievals: List[Dict[str, Any]] = []
        retrieval_contexts: List[Dict[str, Any]] = []
        for meta in self._retrievals:
            rid = meta["retrieval_id"]
            stage_count = sum(1 for stage in stages if stage.get("retrieval_id") == rid)
            entry = {k: v for k, v in meta.items() if k not in ("_seq", "context")}
            context = self._contexts.get(rid)
            if isinstance(context, dict):
                entry["context"] = dict(context)
                retrieval_contexts.append({**entry, "context": dict(context)})
            else:
                entry["context"] = None
            entry["stage_count"] = stage_count
            if entry.get("status") == "running":
                entry["status"] = "incomplete"
                entry["reason"] = entry.get("reason") or "retrieval_not_finished"
            retrievals.append(entry)
        if self._root_context is not None:
            legacy_context = dict(self._root_context)
        elif retrieval_contexts:
            pipeline = next(
                (item for item in retrieval_contexts if item.get("path") == "pipeline_kb"),
                retrieval_contexts[0],
            )
            legacy_context = pipeline["context"]
        else:
            legacy_context = None
        answer_ref = dict(self._answer_ref) if isinstance(self._answer_ref, dict) else None
        trimmed = False

        def _payload(evidence_bytes: int = 0) -> Dict[str, Any]:
            return {
                "schema_version": SCHEMA_VERSION,
                "trace_id": self.trace_id,
                "config": self.config,
                "stages": stages,
                "retrievals": retrievals,
                "context": legacy_context,
                "answer_ref": answer_ref,
                "evidence_bytes": int(evidence_bytes),
                "trimmed": bool(trimmed),
            }

        while True:
            data = _payload(0)
            current = self._serialize_size(data)
            if current <= self.max_bytes:
                data = _payload(current)
                final_size = self._serialize_size(data)
                if final_size <= self.max_bytes:
                    return data
            # 先裁剪候选最多的阶段（对半），并标注截断原因
            trimmable = [stage for stage in stages if stage.get("candidates")]
            if trimmable:
                target = max(trimmable, key=lambda stage: len(stage["candidates"]))
                before = len(target["candidates"])
                keep = before // 2 if before > 1 else 0
                removed = before - keep
                target["candidates"] = target["candidates"][:keep]
                target["returned_count"] = keep
                target["omitted_count"] = int(target.get("omitted_count") or 0) + removed
                target["truncated"] = True
                target["truncated_reason"] = "evidence_size_cap"
                trimmed = True
                continue
            detail_stages = [stage for stage in stages if stage.get("detail")]
            if detail_stages:
                detail_stages[-1]["detail"] = None
                trimmed = True
                continue
            # 最后兜底：移除检索调用的 scope/context 大字段，保留阶段名与最小骨架
            for entry in retrievals:
                if entry.get("detail"):
                    entry["detail"] = None
                    trimmed = True
                    break
            else:
                for entry in retrievals:
                    if entry.get("kb_scope"):
                        entry["kb_scope"] = None
                        trimmed = True
                        break
                else:
                    data = _payload(0)
                    data["trimmed"] = bool(trimmed)
                    data["evidence_bytes"] = self._serialize_size(data)
                    return data
                continue
            continue


_current_collector: ContextVar[Optional[RetrievalEvidenceCollector]] = ContextVar(
    "retrieval_evidence_collector", default=None
)
_current_span: ContextVar[Optional[RetrievalSpan]] = ContextVar(
    "retrieval_evidence_span", default=None
)


def bind_collector(collector: Optional[RetrievalEvidenceCollector]):
    return _current_collector.set(collector)


def reset_collector(token) -> None:
    _current_collector.reset(token)


def get_collector() -> Optional[RetrievalEvidenceCollector]:
    return _current_collector.get()


def bind_span(span: Optional[RetrievalSpan]):
    return _current_span.set(span)


def reset_span(token) -> None:
    _current_span.reset(token)


def get_span() -> Optional[RetrievalSpan]:
    return _current_span.get()


class retrieval_span:
    """同步上下文管理器：为一次检索调用创建/绑定独立身份（无收集器时 no-op）。

    用法（async 函数内）::

        with retrieval_span("agent_kb_search", query=..., call_id=...) as span:
            ...
    """

    def __init__(
        self,
        path: str,
        *,
        query: Optional[str] = None,
        call_id: Optional[str] = None,
        round: Any = None,
        tool_name: Optional[str] = None,
        kb_scope: Optional[Dict[str, Any]] = None,
        permission_check: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        self._kwargs = {
            "path": path,
            "query": query,
            "call_id": call_id,
            "round": round,
            "tool_name": tool_name,
            "kb_scope": kb_scope,
            "permission_check": permission_check,
            "metadata": metadata,
        }
        self._token = None
        self._span_token = None
        self.span: Optional[RetrievalSpan] = None

    def __enter__(self) -> Optional[RetrievalSpan]:
        collector = _current_collector.get()
        if collector is None:
            return None
        self.span = collector.begin_retrieval(**self._kwargs)
        self._span_token = _current_span.set(self.span)
        return self.span

    def __exit__(self, exc_type, exc, tb) -> bool:
        span = self.span
        if span is not None:
            if exc_type is not None:
                span.finish(
                    status="error",
                    reason="retrieval_exception",
                    error_type=getattr(exc_type, "__name__", "Exception"),
                )
            elif not span.finished:
                span.finish(status="done")
            if self._span_token is not None:
                _current_span.reset(self._span_token)
        return False


def record_stage(
    name: str,
    *,
    stage_key: Optional[str] = None,
    status: str = "done",
    latency_ms: Any = 0,
    reason: Optional[str] = None,
    candidates: Optional[Sequence[Dict[str, Any]]] = None,
    candidate_count: Optional[int] = None,
    detail: Optional[Dict[str, Any]] = None,
    order: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """向当前请求阶段（优先当前检索调用 span）追加阶段；无收集器或采集失败时静默 no-op。"""
    collector = _current_collector.get()
    if collector is None:
        return None
    try:
        span = _current_span.get()
        if span is not None:
            return span.record_stage(
                name,
                stage_key=stage_key,
                status=status,
                latency_ms=latency_ms,
                reason=reason,
                candidates=candidates,
                candidate_count=candidate_count,
                detail=detail,
                order=order,
            )
        return collector.record_stage(
            name,
            stage_key=stage_key,
            status=status,
            latency_ms=latency_ms,
            reason=reason,
            candidates=candidates,
            candidate_count=candidate_count,
            detail=detail,
            order=order,
        )
    except Exception as exc:  # noqa: BLE001 —— 观测失败不影响检索主链路
        logger.debug("检索证据阶段记录失败（忽略）: %s", exc)
        return None


def record_context(
    status: str,
    *,
    candidates: Optional[Sequence[Any]] = None,
    reason: Optional[str] = None,
    count: Optional[int] = None,
) -> None:
    collector = _current_collector.get()
    if collector is None:
        return
    try:
        span = _current_span.get()
        if span is not None:
            span.record_context(status, candidates=candidates, reason=reason, count=count)
        else:
            collector.record_context(status, candidates=candidates, reason=reason, count=count)
    except Exception as exc:  # noqa: BLE001
        logger.debug("检索证据上下文记录失败（忽略）: %s", exc)


def record_chunk_identity() -> None:
    collector = _current_collector.get()
    if collector is None:
        return
    try:
        span = _current_span.get()
        if span is not None:
            span.record_chunk_identity()
        else:
            collector.record_chunk_identity()
    except Exception as exc:  # noqa: BLE001
        logger.debug("检索证据切片身份记录失败（忽略）: %s", exc)


def record_candidates(
    items: Sequence[Any],
    *,
    score_type: str,
    score_field: Optional[str] = "score",
    disposition: Optional[str] = None,
    reason: Optional[str] = None,
    start_rank: int = 1,
    limit: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """把一组原始结果转成候选列表（按顺序排名，可按 limit 截断并保留 total）。"""
    result: List[Dict[str, Any]] = []
    source = list(items or [])
    cap = len(source) if limit is None else max(0, min(len(source), int(limit)))
    for index, item in enumerate(source[:cap], start=start_rank):
        score = None
        if score_field:
            score = item.get(score_field) if isinstance(item, dict) else _meta_get(item, score_field)
        result.append(
            candidate_from_item(
                item,
                rank=index,
                score_type=score_type,
                score=score,
                disposition=disposition,
                reason=reason,
            )
        )
    return result
