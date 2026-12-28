"""M3-02 检索失败诊断：确定性首次缺失定位（不引入额外大模型）。

输入为请求级 ``retrieval_evidence``（兼容 v1 顶层 stages 与 v2 retrievals）与人工标注：
目标文档/切片/事实，以及可选的摄入溯源与阶段文本（原文/解析结果/切片文本/上下文/回答）。
输出按阶段顺序的第一处缺失；证据不足或中间阶段未观测时明确返回 ``unknown``，不推断未观测根因。
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from src.project_assistant.answer_quality import (
    assess_final_answer,
    is_complex_fact,
)

DIAGNOSTICS_SCHEMA_VERSION = 1
_WS_RE = re.compile(r"\s+")


def _norm(text: Any) -> str:
    if not isinstance(text, str):
        return ""
    return _WS_RE.sub(" ", text).strip().lower()


def _fact_in(fact: Optional[str], text: Any) -> Optional[bool]:
    if not isinstance(fact, str) or not fact.strip():
        return None
    if not isinstance(text, str):
        return None
    return _norm(fact) in _norm(text)


def _answer_validity(annotation: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """按最终可见回答判断有效性；无效/泄露过程/截断回答不得形成确定性生成归因。"""
    answer_text = annotation.get("answer_text")
    if not isinstance(answer_text, str):
        return None
    completed = annotation.get("answer_completed")
    if not isinstance(completed, bool):
        completed = True
    finish_reason = annotation.get("answer_finish_reason")
    return assess_final_answer(
        answer_text,
        completed=completed,
        finish_reason=finish_reason if isinstance(finish_reason, str) else None,
    )


def _retrieval_descriptor(entry: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "retrieval_id": entry.get("retrieval_id"),
        "path": entry.get("path"),
        "call_id": entry.get("call_id"),
        "round": entry.get("round"),
        "tool_name": entry.get("tool_name"),
        "query_preview": entry.get("query_preview"),
        "status": entry.get("status"),
        "reason": entry.get("reason"),
    }


def collect_retrievals(evidence: Dict[str, Any]) -> List[Dict[str, Any]]:
    stages = evidence.get("stages") if isinstance(evidence.get("stages"), list) else []
    raw_retrievals = evidence.get("retrievals")
    if isinstance(raw_retrievals, list) and raw_retrievals:
        result: List[Dict[str, Any]] = []
        for meta in raw_retrievals:
            if not isinstance(meta, dict):
                continue
            rid = meta.get("retrieval_id")
            own_stages = [
                stage
                for stage in stages
                if isinstance(stage, dict) and stage.get("retrieval_id") == rid
            ]
            if not own_stages and len(raw_retrievals) == 1:
                # 兼容只有顶层 stages、retrievals 仅作身份摘要的旧 v2 数据
                own_stages = [
                    stage
                    for stage in stages
                    if isinstance(stage, dict) and not stage.get("retrieval_id")
                ]
            entry = dict(meta)
            entry["stages"] = own_stages
            result.append(entry)
        return result
    # 没有 retrievals：按 stages 中的 retrieval_id 分组（兼容早期 v2）或 v1 顶层
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for stage in stages:
        if not isinstance(stage, dict):
            continue
        rid = stage.get("retrieval_id") or "legacy"
        grouped.setdefault(str(rid), []).append(stage)
    if grouped:
        result = []
        for rid, own_stages in grouped.items():
            result.append(
                {
                    "retrieval_id": rid,
                    "path": "legacy",
                    "stages": own_stages,
                    "context": evidence.get("context") if len(grouped) == 1 else None,
                    "status": "unknown",
                }
            )
        return result
    # 完全旧格式：顶层 stages + context
    if stages or evidence.get("context") is not None:
        return [
            {
                "retrieval_id": "legacy",
                "path": "legacy",
                "stages": [s for s in stages if isinstance(s, dict)],
                "context": evidence.get("context"),
                "status": "unknown",
            }
        ]
    return []


def resolve_retrieval_call(
    retrievals: Sequence[Dict[str, Any]],
    annotation: Optional[Dict[str, Any]] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """共享的检索调用选择规则（诊断与历史版本绑定必须使用同一套规则）。

    选择优先级：``retrieval_id`` → ``path`` → ``call_id`` → 仅一条时自动选中。
    返回 ``(selected, error)``：唯一命中时 error 为 None；否则 selected 为 None，
    error 包含与 unknown 结果一致的 ``reason`` / ``unobserved`` /
    ``available_retrievals`` / ``detail``。多调用未指定时保留歧义，不默认取首条。
    """
    annotation = annotation if isinstance(annotation, dict) else {}
    if not retrievals:
        return None, {
            "reason": "no_retrieval_records",
            "unobserved": ["retrieval_evidence"],
            "available_retrievals": [],
            "detail": None,
        }

    def _ambiguous(matches: Sequence[Dict[str, Any]], note: str) -> Tuple[None, Dict[str, Any]]:
        return None, {
            "reason": "ambiguous_retrieval_call",
            "unobserved": ["retrieval_id"],
            "available_retrievals": [_retrieval_descriptor(r) for r in matches],
            "detail": {"note": note},
        }

    rid = annotation.get("retrieval_id")
    if rid:
        rid_s = str(rid)
        matches = [r for r in retrievals if str(r.get("retrieval_id")) == rid_s]
        if not matches:
            return None, {
                "reason": "retrieval_not_found",
                "unobserved": [f"retrieval_id:{rid_s}"],
                "available_retrievals": [_retrieval_descriptor(r) for r in retrievals],
                "detail": None,
            }
        if len(matches) > 1:
            return _ambiguous(matches, "同一 retrieval_id 对应多条检索调用，无法唯一确定目标调用")
        return matches[0], None

    path = annotation.get("path")
    if path:
        path_s = str(path)
        matches = [r for r in retrievals if str(r.get("path")) == path_s]
        if not matches:
            return None, {
                "reason": "retrieval_path_not_found",
                "unobserved": [f"retrieval_path:{path_s}"],
                "available_retrievals": [_retrieval_descriptor(r) for r in retrievals],
                "detail": None,
            }
        if len(matches) > 1:
            return _ambiguous(matches, "同一路径存在多次检索调用，请指定 retrieval_id 或 call_id")
        return matches[0], None

    call_id = annotation.get("call_id")
    if call_id:
        call_id_s = str(call_id)
        matches = [r for r in retrievals if str(r.get("call_id")) == call_id_s]
        if len(matches) == 1:
            return matches[0], None
        if len(matches) > 1:
            return _ambiguous(matches, "同一 call_id 对应多条检索调用，无法唯一确定目标调用")
        return None, {
            "reason": "retrieval_call_not_found",
            "unobserved": [f"call_id:{call_id_s}"],
            "available_retrievals": [_retrieval_descriptor(r) for r in retrievals],
            "detail": None,
        }

    if len(retrievals) == 1:
        return retrievals[0], None
    return _ambiguous(retrievals, "请求包含多次检索调用，请指定 retrieval_id 或 path")


def _base_result(
    *,
    conclusion: str,
    first_missing: Optional[str],
    reason: str,
    evidence_status: str,
    detail: Any = None,
    retrieval: Optional[Dict[str, Any]] = None,
    target: Optional[Dict[str, Any]] = None,
    observations: Optional[List[Dict[str, Any]]] = None,
    observed: Optional[List[str]] = None,
    unobserved: Optional[List[str]] = None,
    available_retrievals: Optional[List[Dict[str, Any]]] = None,
    ingestion: Any = None,
) -> Dict[str, Any]:
    return {
        "schema_version": DIAGNOSTICS_SCHEMA_VERSION,
        "conclusion": conclusion,
        "first_missing": first_missing,
        "reason": reason,
        "evidence_status": evidence_status,
        "detail": detail,
        "retrieval": _retrieval_descriptor(retrieval) if isinstance(retrieval, dict) else None,
        "target": target or {},
        "stage_observations": observations or [],
        "observed": observed or [],
        "unobserved": unobserved or [],
        "available_retrievals": available_retrievals or [],
        "ingestion": ingestion,
    }


def _obs(
    stage: Optional[Dict[str, Any]],
    *,
    observed: bool,
    target_present: Optional[bool] = None,
    candidate: Optional[Dict[str, Any]] = None,
    note: Optional[str] = None,
) -> Dict[str, Any]:
    item: Dict[str, Any] = {
        "stage": stage.get("name") if isinstance(stage, dict) else None,
        "stage_key": stage.get("stage_key") if isinstance(stage, dict) else None,
        "observed": observed,
        "target_present": target_present,
    }
    if isinstance(stage, dict):
        item.update(
            {
                "status": stage.get("status"),
                "reason": stage.get("reason"),
                "candidate_count": stage.get("candidate_count"),
                "truncated": bool(stage.get("truncated")),
            }
        )
    if isinstance(candidate, dict):
        for field in ("rank", "disposition", "reason", "score_type"):
            if field in candidate:
                item[field] = candidate.get(field)
    if note:
        item["note"] = note
    return item


def _find_candidate(
    stage: Optional[Dict[str, Any]], target_key: str
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """返回 (匹配候选, 是否因证据上限被截断导致不可判定)。"""
    if not isinstance(stage, dict):
        return None, False
    for candidate in stage.get("candidates") or []:
        if isinstance(candidate, dict) and candidate.get("candidate_id") == target_key:
            return candidate, False
    if stage.get("truncated") and int(stage.get("omitted_count") or 0) > 0:
        return None, True
    return None, False


def _stage_list(stages: Sequence[Dict[str, Any]], name: str) -> List[Dict[str, Any]]:
    return [stage for stage in stages if isinstance(stage, dict) and stage.get("name") == name]


def _ingestion_summary(ingestion: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(ingestion, dict):
        return None
    chunking = ingestion.get("chunking") or {}
    vector = ingestion.get("vector") or {}
    parser = ingestion.get("parser") or {}
    return {
        "provenance_status": ingestion.get("provenance_status"),
        "document_version": ingestion.get("document_version"),
        "run_id": ingestion.get("run_id"),
        "status": ingestion.get("status"),
        "failure": ingestion.get("failure"),
        "parse_status": parser.get("parse_status"),
        "parser_type": parser.get("type"),
        "chunk_strategy": chunking.get("strategy"),
        "chunk_status": chunking.get("status"),
        "chunk_count": chunking.get("chunk_count"),
        "drop_reasons": chunking.get("drop_reasons") or [],
        "truncated": chunking.get("truncated"),
        "vector_write_status": vector.get("write_status"),
    }


def _ingestion_check(
    ingestion: Any,
    target: Dict[str, Any],
) -> Tuple[Optional[Tuple[str, str, str, Any]], List[str], Dict[str, Any]]:
    """检查摄入阶段是否已能确定首次缺失。

    Returns:
        (first_missing_tuple | None, notes, summary)
        first_missing_tuple = (stage, reason, detail_text, extra)
    """
    notes: List[str] = []
    summary = _ingestion_summary(ingestion) or {}
    if not isinstance(ingestion, dict):
        return None, ["ingestion_provenance"], summary
    if ingestion.get("provenance_status") == "unknown" or ingestion.get("status") == "unknown":
        # 历史文档没有溯源记录：明确标为未观测，不推断解析/切片缺失
        notes.append("ingestion_provenance_unknown")
        return None, notes, summary
    parser = ingestion.get("parser") or {}
    chunking = ingestion.get("chunking") or {}
    failure = ingestion.get("failure") or {}
    if parser.get("parse_status") == "failed" or failure.get("stage") == "parse":
        return (
            (
                "parse",
                failure.get("reason") or "parse_failed",
                "解析阶段失败，原文内容未进入后续流程",
                {"error_type": failure.get("error_type")},
            ),
            notes,
            summary,
        )
    if parser.get("parse_status") == "empty" or ingestion.get("outcome") == "empty_content":
        return (
            (
                "parse",
                "parse_empty_content",
                "解析结果为空内容，未产生可用文本",
                {"parsed_chars": parser.get("parsed_chars")},
            ),
            notes,
            summary,
        )
    if failure.get("stage") == "chunking":
        return (
            (
                "chunking",
                failure.get("reason") or "chunking_failed",
                "切片阶段失败，未产生切片",
                {"drop_reasons": chunking.get("drop_reasons"), "truncation_reasons": chunking.get("truncation_reasons")},
            ),
            notes,
            summary,
        )
    chunk_key = target.get("chunk_key")
    chunks = ingestion.get("chunks") if isinstance(ingestion.get("chunks"), list) else None
    if chunk_key:
        declared_chunks = int(chunking.get("chunk_count") or 0)
        if chunks is None or (declared_chunks > 0 and not chunks):
            notes.append("ingestion_chunk_manifest_unavailable")
            return None, notes, summary
        chunk_item = None
        for item in chunks:
            if isinstance(item, dict) and (
                item.get("chunk_key") == chunk_key
                or (
                    item.get("chunk_index") is not None
                    and target.get("chunk_index") is not None
                    and int(item.get("chunk_index")) == int(target.get("chunk_index"))
                )
            ):
                chunk_item = item
                break
        if chunk_item is None:
            if chunking.get("status") == "empty" or int(chunking.get("chunk_count") or 0) == 0:
                return (
                    (
                        "chunking",
                        "no_chunks_produced",
                        "切片阶段没有产出任何切片",
                        {"drop_reasons": chunking.get("drop_reasons")},
                    ),
                    notes,
                    summary,
                )
            drop_reasons = chunking.get("drop_reasons") or []
            if drop_reasons:
                first_reason = (
                    drop_reasons[0].get("reason")
                    if isinstance(drop_reasons[0], dict)
                    else str(drop_reasons[0])
                )
                return (
                    (
                        "chunking",
                        "chunk_dropped",
                        f"目标切片未进入切片清单，切片阶段记录了丢弃原因：{first_reason}",
                        {"drop_reasons": drop_reasons},
                    ),
                    notes,
                    summary,
                )
            if chunking.get("truncated"):
                return (
                    (
                        "chunking",
                        "chunk_truncated",
                        "目标切片未进入切片清单，切片阶段存在截断记录",
                        {"truncation_reasons": chunking.get("truncation_reasons")},
                    ),
                    notes,
                    summary,
                )
            # 清单已知且完整但目标不存在：仍属切片阶段未产出目标块
            if not ingestion.get("unknown_fields") or "chunk_count" not in (
                ingestion.get("unknown_fields") or []
            ):
                return (
                    (
                        "chunking",
                        "target_chunk_not_in_manifest",
                        "目标切片不在该文档版本的切片清单中",
                        {"chunk_count": chunking.get("chunk_count")},
                    ),
                    notes,
                    summary,
                )
            notes.append("ingestion_chunk_manifest_unknown")
            return None, notes, summary
        vector_status = (ingestion.get("vector") or {}).get("write_status")
        if not chunk_item.get("vector_id"):
            if vector_status in {"failed", "rolled_back", "rollback_failed"}:
                return (
                    (
                        "indexing",
                        f"vector_write_{vector_status}",
                        "目标切片已生成，但向量写入未完成/已回滚，未建立可检索的向量记录",
                        {"vector_write_status": vector_status},
                    ),
                    notes,
                    summary,
                )
            notes.append("vector_id_not_observed")
            return None, notes, summary
        # 溯源已有切片与向量 ID，后续由检索阶段判断
        return None, notes, summary
    # 只标注文档但无 chunk_key：ingestion 只能排除 parse/chunk 整体失败，交由检索阶段
    return None, notes, summary


def _summarize_stages(observations: List[Dict[str, Any]]) -> Tuple[List[str], List[str]]:
    observed: List[str] = []
    unobserved: List[str] = []
    for item in observations:
        label = item.get("stage_key") or item.get("stage") or "unknown"
        if item.get("observed"):
            observed.append(str(label))
        else:
            unobserved.append(str(label))
    return observed, unobserved


def _diagnose_target_chunk(
    retrieval: Dict[str, Any],
    target: Dict[str, Any],
    annotation: Dict[str, Any],
    *,
    ingestion_notes: List[str],
    ingestion_summary: Dict[str, Any],
) -> Dict[str, Any]:
    target_key = target["chunk_key"]
    stages = sorted(
        [s for s in retrieval.get("stages", []) if isinstance(s, dict)],
        key=lambda s: (int(s.get("order") or 0),),
    )
    observations: List[Dict[str, Any]] = []
    unobserved: List[str] = list(ingestion_notes)

    def finish(
        conclusion: str,
        first_missing: Optional[str],
        reason: str,
        status: str,
        *,
        detail: Any = None,
        extra_unobserved: Optional[Iterable[str]] = None,
    ) -> Dict[str, Any]:
        obs_list, auto_unobserved = _summarize_stages(observations)
        merged_unobserved = list(dict.fromkeys([*unobserved, *auto_unobserved, *(extra_unobserved or [])]))
        return _base_result(
            conclusion=conclusion,
            first_missing=first_missing,
            reason=reason,
            evidence_status=status,
            detail=detail,
            retrieval=retrieval,
            target=target,
            observations=observations,
            observed=obs_list,
            unobserved=merged_unobserved,
            ingestion=ingestion_summary,
        )

    rerank_stages_all = _stage_list(stages, "rerank")
    rerank_observed = bool(rerank_stages_all)
    fusion_stages_all = _stage_list(stages, "fusion")
    fusion_selection = None
    fusion_rerank_applied = None
    for fusion_probe in fusion_stages_all:
        probe_detail = fusion_probe.get("detail") or {}
        if isinstance(probe_detail.get("selection"), str):
            fusion_selection = str(probe_detail.get("selection"))
        if isinstance(probe_detail.get("rerank_applied"), bool):
            fusion_rerank_applied = bool(probe_detail.get("rerank_applied"))
    rerank_disabled = fusion_selection == "rrf_top_k" or fusion_rerank_applied is False or any(
        (
            stage.get("status") == "skipped"
            and (
                stage.get("reason") == "rerank_disabled"
                or (stage.get("detail") or {}).get("branch") == "rrf_no_rerank"
            )
        )
        for stage in rerank_stages_all
    )

    # 先看目标是否经由回填进入（它可能不在召回/重排/truncate 结果里）
    expansion_match: Optional[Dict[str, Any]] = None
    expansion_stage_name: Optional[str] = None
    for name in ("neighbor_expand", "section_expand"):
        for stage in _stage_list(stages, name):
            candidate, truncated = _find_candidate(stage, target_key)
            observations.append(
                _obs(stage, observed=True, target_present=bool(candidate), candidate=candidate)
            )
            if candidate is not None and not expansion_match:
                expansion_match = {
                    "stage": name,
                    "candidate": candidate,
                    "stage_obj": stage,
                }
                expansion_stage_name = name
            _ = truncated  # 回填阶段仅有新增候选；目标不在其中不能单独推断缺失
    expanded_present = expansion_match is not None

    # 1) 召回通道（dense + sparse；目标出现在任一通道即认为已召回）
    dense_stages = _stage_list(stages, "dense_recall")
    sparse_stages = _stage_list(stages, "sparse_recall")
    recall_match: Optional[Tuple[str, Dict[str, Any], Dict[str, Any]]] = None
    channel_observations: List[Dict[str, Any]] = []
    observed_channels: set[str] = set()
    errored_channels: set[str] = set()
    limit_channels: List[str] = []
    truncated_channels: List[str] = []
    for channel, channel_stages in (("dense", dense_stages), ("sparse", sparse_stages)):
        for stage in channel_stages:
            candidate, truncated = _find_candidate(stage, target_key)
            observations.append(
                _obs(stage, observed=True, target_present=bool(candidate), candidate=candidate)
            )
            channel_observations.append(
                {
                    "channel": channel,
                    "stage_key": stage.get("stage_key"),
                    "status": stage.get("status"),
                    "limit_reached": bool((stage.get("detail") or {}).get("limit_reached")),
                    "target_present": bool(candidate),
                }
            )
            if stage.get("status") == "error":
                errored_channels.add(channel)
                continue
            observed_channels.add(channel)
            if (stage.get("detail") or {}).get("limit_reached"):
                limit_channels.append(channel)
            if truncated:
                truncated_channels.append(channel)
            if candidate is not None and recall_match is None:
                recall_match = (channel, candidate, stage)
    if recall_match is not None:
        # 记录其他通道缺失以供审计（但不作为首次缺失）
        pass
    elif expanded_present:
        # 目标由邻块/整节回填补入，可能不在召回/重排池：直接进入门禁与上下文判断
        pass
    else:
        # 目标不在召回池；必须有通道观测证据才能下结论
        missing_channels = [c for c in ("dense", "sparse") if c not in observed_channels]
        if not observed_channels and not errored_channels:
            unobserved.extend(["dense_recall", "sparse_recall"])
            return finish(
                "unknown",
                None,
                "unobserved_recall_channels",
                "insufficient",
                detail={"reason": "没有观测到任何召回通道记录"},
            )
        if missing_channels or errored_channels:
            for name in missing_channels:
                unobserved.append(f"{name}_recall")
            if errored_channels:
                unobserved.extend(f"{name}_recall_error" for name in sorted(errored_channels))
            return finish(
                "unknown",
                None,
                "unobserved_recall_channel",
                "insufficient",
                detail={
                    "observed_channels": sorted(observed_channels),
                    "missing_channels": missing_channels,
                    "errored_channels": sorted(errored_channels),
                    "channel_observations": channel_observations,
                },
            )
        if truncated_channels:
            return finish(
                "unknown",
                None,
                "recall_candidate_cap_truncated",
                "insufficient",
                detail={"truncated_channels": sorted(set(truncated_channels)), "channel_observations": channel_observations},
            )
        if ingestion_notes and not expanded_present:
            # 目标未出现在召回池，但没有摄入溯源可确认它是否已生成/入库：
            # 不能把「未索引」误判成「未召回」
            unobserved.extend(ingestion_notes)
            reason = (
                "vector_id_not_observed"
                if "vector_id_not_observed" in ingestion_notes
                else "ingestion_provenance_unavailable"
            )
            return finish(
                "unknown",
                None,
                reason,
                "insufficient",
                detail={
                    "note": "目标块未出现在召回池；缺少完整摄入溯源/向量 ID，无法区分未生成、未索引与未召回",
                    "missing_provenance": list(ingestion_notes),
                    "observed_channels": sorted(observed_channels),
                    "channel_observations": channel_observations,
                },
            )
        reason = "recall_channel_limit" if limit_channels else "not_recalled_in_observed_channels"
        return finish(
            "first_missing",
            "not_recalled",
            reason,
            "sufficient",
            detail={
                "observed_channels": sorted(observed_channels),
                "limit_reached_channels": sorted(set(limit_channels)),
                "channel_observations": channel_observations,
            },
        )

    # 2) 融合阶段：找窗口截断
    fusion_stages = _stage_list(stages, "fusion")
    fusion_candidate: Optional[Dict[str, Any]] = None
    fusion_stage: Optional[Dict[str, Any]] = None
    for stage in fusion_stages:
        candidate, truncated = _find_candidate(stage, target_key)
        observations.append(
            _obs(stage, observed=True, target_present=bool(candidate), candidate=candidate)
        )
        if candidate is not None:
            fusion_candidate = candidate
            fusion_stage = stage
            break
    if fusion_candidate is None:
        if fusion_stages:
            last_stage = fusion_stages[-1]
            if last_stage.get("truncated") and int(last_stage.get("omitted_count") or 0) > 0:
                return finish(
                    "unknown",
                    None,
                    "fusion_stage_truncated",
                    "insufficient",
                    detail={"stage_key": last_stage.get("stage_key")},
                )
            if expanded_present:
                pass  # 目标由回填补入，可能不在融合池
            else:
                return finish(
                    "unknown",
                    None,
                    "fusion_target_missing_inconsistent",
                    "insufficient",
                    detail={"note": "目标出现在召回通道但融合阶段未见该候选；不推断原因"},
                )
        else:
            # 融合阶段缺失：若目标后续仍出现在 context 才可继续，否则未知
            if not expanded_present:
                observations.append(
                    _obs({"name": "fusion", "stage_key": "fusion"}, observed=False)
                )
                # 继续看后续阶段；若最终未进入上下文会返回未知，避免误判
                fusion_stage = None
    if fusion_candidate is not None and fusion_stage is not None:
        disposition = fusion_candidate.get("disposition")
        reason = fusion_candidate.get("reason")
        rank = fusion_candidate.get("rank")
        fusion_detail = fusion_stage.get("detail") or {}
        window = fusion_detail.get("rerank_window")
        rrf_top_k = fusion_detail.get("rrf_top_k")
        if not isinstance(rrf_top_k, int):
            rrf_top_k = window if isinstance(window, int) and rerank_disabled else None
        is_rrf_drop = disposition == "dropped_rrf_top_k" or reason == "rrf_top_k_truncation"
        claims_window_drop = disposition == "dropped_rerank_window" or reason == "rerank_window_truncation"
        outside_rank = isinstance(rank, int) and isinstance(window, int) and rank > window
        if is_rrf_drop or (rerank_disabled and (claims_window_drop or outside_rank)):
            # 关闭/未配置重排：实际路径是 RRF 分数取前 K（含旧证据中误记为
            # dropped_rerank_window 的兼容解释），不得报成重排窗口截断。
            detail = {
                "target_rank": rank,
                "rrf_top_k": rrf_top_k if isinstance(rrf_top_k, int) else window,
                "dropped_by_rrf_top_k": fusion_detail.get(
                    "dropped_by_rrf_top_k", fusion_detail.get("dropped_by_rerank_window")
                ),
                "selection": "rrf_top_k",
                "rerank_applied": False,
            }
            if claims_window_drop and not is_rrf_drop:
                detail["legacy_evidence_reinterpreted"] = True
                detail["original_disposition"] = disposition
                detail["original_reason"] = reason
            return finish(
                "first_missing",
                "top_k_truncation",
                "rrf_top_k_truncation",
                "sufficient",
                detail=detail,
            )
        if claims_window_drop or outside_rank:
            if not rerank_observed:
                return finish(
                    "unknown",
                    None,
                    "rerank_window_evidence_missing",
                    "insufficient",
                    detail={
                        "note": "融合阶段标记窗口外，但没有重排阶段记录证明重排实际执行，无法区分 RRF Top K 与重排窗口",
                        "target_rank": rank,
                        "window": window,
                    },
                )
            return finish(
                "first_missing",
                "rerank_window_truncation",
                "rerank_window_truncation",
                "sufficient",
                detail={
                    "target_rank": rank,
                    "rerank_window": window,
                    "dropped_by_rerank_window": fusion_detail.get("dropped_by_rerank_window"),
                },
            )

    # 3) 重排阶段
    rerank_stages = _stage_list(stages, "rerank")
    rerank_candidate: Optional[Dict[str, Any]] = None
    rerank_stage: Optional[Dict[str, Any]] = None
    rerank_truncated = False
    for stage in rerank_stages:
        candidate, truncated = _find_candidate(stage, target_key)
        observations.append(
            _obs(stage, observed=True, target_present=bool(candidate), candidate=candidate)
        )
        if truncated:
            rerank_truncated = True
        if candidate is not None:
            rerank_candidate = candidate
            rerank_stage = stage
            break
    if not rerank_stages:
        if not expanded_present:
            unobserved.append("rerank")
            # 若后续阶段明确有目标，可继续；否则最终会因无法解释而未知
    elif rerank_candidate is None:
        if rerank_truncated:
            return finish(
                "unknown",
                None,
                "rerank_stage_truncated",
                "insufficient",
            )
        if expanded_present:
            pass
        else:
            return finish(
                "unknown",
                None,
                "rerank_target_missing_inconsistent",
                "insufficient",
                detail={"note": "目标在融合窗口内但重排阶段未记录该候选；不推断原因"},
            )
    if rerank_candidate is not None and rerank_stage is not None:
        disposition = rerank_candidate.get("disposition")
        if disposition == "below_min_score":
            return finish(
                "first_missing",
                "rerank_below_min_score",
                "rerank_below_min_score",
                "sufficient",
                detail={
                    "rerank_score": rerank_candidate.get("rerank_score"),
                    "min_score": (rerank_stage.get("detail") or {}).get("min_score"),
                },
            )
        if disposition == "outside_top_k":
            stage_detail = rerank_stage.get("detail") or {}
            fallback_reason = (
                rerank_candidate.get("reason") == "rerank_fallback_top_k"
                or rerank_stage.get("status") == "fallback"
                or rerank_stage.get("reason") == "rerank_fallback"
                or stage_detail.get("branch") == "rrf_fallback"
                or bool(stage_detail.get("fallback"))
            )
            if fallback_reason:
                return finish(
                    "first_missing",
                    "top_k_truncation",
                    "rerank_fallback_top_k",
                    "sufficient",
                    detail={
                        "target_rank": rerank_candidate.get("rank"),
                        "rerank_window": stage_detail.get("rerank_window"),
                        "final_k": stage_detail.get("final_k"),
                        "rerank_fallback": True,
                    },
                )
            return finish(
                "first_missing",
                "rerank_outside_top_k",
                "rerank_outside_top_k",
                "sufficient",
                detail={
                    "rerank_score": rerank_candidate.get("rerank_score"),
                    "final_k": stage_detail.get("final_k"),
                },
            )
        if disposition != "selected":
            if expanded_present:
                pass
            else:
                return finish(
                    "unknown",
                    None,
                    "rerank_unknown_disposition",
                    "insufficient",
                    detail={"disposition": disposition, "reason": rerank_candidate.get("reason")},
                )

    # 4) top_k 截断阶段
    top_k_stages = _stage_list(stages, "top_k_truncation")
    top_k_candidate: Optional[Dict[str, Any]] = None
    top_k_stage: Optional[Dict[str, Any]] = None
    for stage in top_k_stages:
        candidate, truncated = _find_candidate(stage, target_key)
        observations.append(
            _obs(stage, observed=True, target_present=bool(candidate), candidate=candidate)
        )
        if candidate is not None:
            top_k_candidate = candidate
            top_k_stage = stage
            break
    if top_k_stages and top_k_candidate is not None:
        if top_k_candidate.get("disposition") == "dropped_top_k":
            return finish(
                "first_missing",
                "top_k_truncation",
                "top_k_truncation",
                "sufficient",
                detail=(top_k_stage.get("detail") or {}),
            )
    elif not top_k_stages:
        if not expanded_present:
            unobserved.append("top_k_truncation")
    elif top_k_candidate is None and not expanded_present:
        # 目标在重排选中但 top_k 阶段未见：无法确认是否被截断，标未知
        if top_k_stages[-1].get("truncated"):
            return finish("unknown", None, "top_k_stage_truncated", "insufficient")
        return finish(
            "unknown",
            None,
            "top_k_target_missing_inconsistent",
            "insufficient",
        )

    # 5) 相关性门禁与上下文
    gate_stages = _stage_list(stages, "relevance_gate")
    gate_candidate: Optional[Dict[str, Any]] = None
    gate_stage: Optional[Dict[str, Any]] = None
    gate_suppressed = False
    for stage in gate_stages:
        candidate, truncated = _find_candidate(stage, target_key)
        observations.append(
            _obs(stage, observed=True, target_present=bool(candidate), candidate=candidate)
        )
        if candidate is not None:
            gate_candidate = candidate
            gate_stage = stage
        if stage.get("status") == "suppressed" or stage.get("reason") == "relevance_gate_suppressed":
            gate_suppressed = True
        elif candidate is not None and candidate.get("disposition") == "gated_out":
            gate_suppressed = True
        if candidate is not None and candidate.get("disposition") == "in_context" and not gate_suppressed:
            gate_candidate = candidate
            gate_stage = stage
            break
    context = retrieval.get("context")
    if gate_suppressed:
        return finish(
            "first_missing",
            "relevance_gate_suppressed",
            "relevance_gate_suppressed",
            "sufficient",
            detail={
                "threshold": (gate_stage.get("detail") or {}).get("threshold") if gate_stage else None,
            },
        )
    if isinstance(context, dict) and context.get("status") == "gated_out":
        return finish(
            "first_missing",
            "relevance_gate_suppressed",
            context.get("reason") or "relevance_gate_suppressed",
            "sufficient",
            detail=context.get("reason"),
        )
    context_keys = []
    if isinstance(context, dict) and isinstance(context.get("candidate_keys"), list):
        context_keys = [str(k) for k in context.get("candidate_keys") or []]
    target_in_context = target_key in context_keys
    if isinstance(context, dict) and context.get("status") == "included":
        if not target_in_context:
            count = int(context.get("count") or 0)
            if count > len(context_keys):
                unobserved.append("context_candidate_keys_truncated")
                return finish(
                    "unknown",
                    None,
                    "context_candidate_keys_truncated",
                    "insufficient",
                    detail={"context_count": count, "listed_keys": len(context_keys)},
                )
            return finish(
                "first_missing",
                "context_omission",
                "target_missing_from_context",
                "sufficient",
                detail={"context_count": count, "target_key": target_key},
            )
    elif isinstance(context, dict) and context.get("status") == "empty":
        return finish(
            "unknown",
            None,
            "context_empty_after_selected_target",
            "insufficient",
            detail={"context": context},
        )
    elif context is None:
        unobserved.append("context")
        return finish(
            "unknown",
            None,
            "unobserved_context",
            "insufficient",
        )
    elif isinstance(context, dict) and context.get("status") == "not_attempted":
        unobserved.append("context")
        return finish("unknown", None, "context_not_attempted", "insufficient")
    elif not target_in_context:
        unobserved.append("context_membership")
        return finish(
            "unknown",
            None,
            "context_membership_unknown",
            "insufficient",
            detail={"context": context},
        )

    # 6) 已进入上下文：按事实/回答判断生成遗漏
    fact = annotation.get("fact")
    if not isinstance(fact, str) or not fact.strip():
        return finish(
            "reached_context",
            None,
            "reached_context_answer_not_evaluated",
            "partial",
            detail={"note": "目标切片已进入上下文；未提供事实文本，无法判断回答是否采用"},
        )

    chunk_texts = annotation.get("chunk_texts")
    target_chunk_text: Optional[str] = None
    if isinstance(chunk_texts, dict):
        value = chunk_texts.get(target_key)
        if isinstance(value, str):
            target_chunk_text = value
    elif isinstance(chunk_texts, list):
        chunks = (annotation.get("ingestion") or {}).get("chunks") if isinstance(annotation.get("ingestion"), dict) else None
        if isinstance(chunks, list):
            for idx, item in enumerate(chunks):
                if isinstance(item, dict) and item.get("chunk_key") == target_key and idx < len(chunk_texts):
                    value = chunk_texts[idx]
                    if isinstance(value, str):
                        target_chunk_text = value
                    break
    if target_chunk_text is not None and _fact_in(fact, target_chunk_text) is False:
        if is_complex_fact(fact):
            # 复合/长句标注可能不是原文逐字片段；逐字未命中不能证明切片阶段丢失。
            return finish(
                "unknown",
                None,
                "complex_fact_not_verbatim_in_target_chunk",
                "insufficient",
                detail={"chunk_key": target_key, "complex_fact": True},
            )
        return finish(
            "first_missing",
            "chunking",
            "fact_missing_in_target_chunk",
            "sufficient",
            detail={"chunk_key": target_key},
        )

    validity = _answer_validity(annotation)
    if validity is not None and not validity.get("is_valid"):
        return finish(
            "unknown",
            None,
            "answer_invalid",
            "insufficient",
            detail={"chunk_key": target_key, "answer_validity": validity},
        )

    context_text = annotation.get("context_text")
    if not isinstance(context_text, str):
        # 最终上下文正文未观测：即便回答缺失事实，也不能确定是生成遗漏（可能是上下文本身没带入）。
        return finish(
            "reached_context",
            None,
            "final_context_evidence_missing",
            "partial",
            detail={"chunk_key": target_key, "answer_validity": validity},
        )
    context_has_fact = _fact_in(fact, context_text)
    if context_has_fact is False:
        if is_complex_fact(fact):
            return finish(
                "unknown",
                None,
                "complex_fact_missing_in_context_unverifiable",
                "insufficient",
                detail={"chunk_key": target_key, "complex_fact": True},
            )
        return finish(
            "first_missing",
            "context_omission",
            "fact_missing_in_context_text",
            "sufficient",
            detail={"chunk_key": target_key},
        )
    answer_text = annotation.get("answer_text")
    if isinstance(answer_text, str):
        if _fact_in(fact, answer_text):
            return finish(
                "fact_present",
                None,
                "fact_in_answer",
                "sufficient",
                detail={"chunk_key": target_key, "answer_validity": validity},
            )
        if is_complex_fact(fact):
            # 复杂/复合事实逐字未命中，不能排除同义转述；降为不可评，不给确定性生成根因。
            return finish(
                "unknown",
                None,
                "complex_fact_missing_in_answer_unverifiable",
                "insufficient",
                detail={
                    "chunk_key": target_key,
                    "context_has_fact": True,
                    "complex_fact": True,
                    "answer_validity": validity,
                },
            )
        return finish(
            "first_missing",
            "answer_generation",
            "fact_missing_in_answer",
            "sufficient",
            detail={"chunk_key": target_key, "context_has_fact": True, "answer_validity": validity},
        )
    return finish(
        "reached_context",
        None,
        "answer_text_not_available",
        "partial",
        detail={"note": "目标切片已进入上下文；未提供回答正文，无法判断回答是否采用事实"},
    )


def _diagnose_fact_only(
    retrieval: Optional[Dict[str, Any]],
    annotation: Dict[str, Any],
    *,
    ingestion_notes: List[str],
    ingestion_summary: Dict[str, Any],
) -> Dict[str, Any]:
    fact = annotation.get("fact")
    source_text = annotation.get("source_text")
    parsed_text = annotation.get("parsed_text")
    chunk_texts = annotation.get("chunk_texts")
    unobserved: List[str] = list(ingestion_notes)
    observed: List[str] = []
    observations: List[Dict[str, Any]] = []

    def finish(conclusion: str, first_missing: Optional[str], reason: str, status: str, *, detail: Any = None, extra_unobs: Optional[Iterable[str]] = None) -> Dict[str, Any]:
        obs_list, auto_unobs = _summarize_stages(observations)
        merged_unobs = list(dict.fromkeys([*unobserved, *auto_unobs, *(extra_unobs or [])]))
        return _base_result(
            conclusion=conclusion,
            first_missing=first_missing,
            reason=reason,
            evidence_status=status,
            detail=detail,
            retrieval=retrieval,
            target={"fact": fact},
            observations=observations,
            observed=observed,
            unobserved=merged_unobs,
            ingestion=ingestion_summary,
        )

    if isinstance(ingestion_summary, dict) and ingestion_summary:
        failure = ingestion_summary.get("failure") or {}
        if ingestion_summary.get("parse_status") == "failed" or failure.get("stage") == "parse":
            return finish(
                "first_missing",
                "parse",
                failure.get("reason") or "parse_failed",
                "sufficient",
                detail={"ingestion": ingestion_summary},
            )
        if ingestion_summary.get("parse_status") == "empty":
            return finish(
                "first_missing",
                "parse",
                "parse_empty_content",
                "sufficient",
                detail={"ingestion": ingestion_summary},
            )
    if isinstance(source_text, str):
        source_has = _fact_in(fact, source_text)
        observed.append("source_text")
        if source_has is False:
            return finish("unknown", None, "fact_not_in_source_text", "sufficient", detail={"fact": fact})
        if isinstance(parsed_text, str):
            parsed_has = _fact_in(fact, parsed_text)
            observed.append("parsed_text")
            observations.append({"stage": "parse", "observed": True, "target_present": bool(parsed_has)})
            if parsed_has is False:
                return finish(
                    "first_missing",
                    "parse",
                    "fact_missing_after_parse",
                    "sufficient",
                    detail={"fact": fact, "source_has_fact": True, "parsed_has_fact": False},
                )
            if isinstance(chunk_texts, (dict, list)):
                if isinstance(chunk_texts, dict):
                    matching_keys = [key for key, text in chunk_texts.items() if _fact_in(fact, text)]
                else:
                    chunks = (annotation.get("ingestion") or {}).get("chunks") if isinstance(annotation.get("ingestion"), dict) else None
                    matching_keys = []
                    if isinstance(chunks, list):
                        for idx, text in enumerate(chunk_texts):
                            if idx < len(chunks) and isinstance(chunks[idx], dict) and _fact_in(fact, text):
                                matching_keys.append(chunks[idx].get("chunk_key"))
                observed.append("chunk_texts")
                observations.append({"stage": "chunking", "observed": True, "target_present": bool(matching_keys)})
                if not matching_keys:
                    return finish(
                        "first_missing",
                        "chunking",
                        "fact_missing_after_chunking",
                        "sufficient",
                        detail={"fact": fact, "source_has_fact": True, "parsed_has_fact": True, "chunks_have_fact": False},
                    )
                if len(matching_keys) > 1:
                    return finish(
                        "unknown",
                        None,
                        "fact_in_multiple_chunks",
                        "sufficient",
                        detail={"matching_chunk_keys": matching_keys, "note": "需要指定目标切片以继续定位检索阶段"},
                    )
                target_key = matching_keys[0]
                if isinstance(target_key, str) and retrieval is not None:
                    chunk_index = None
                    chunks = (annotation.get("ingestion") or {}).get("chunks") if isinstance(annotation.get("ingestion"), dict) else None
                    if isinstance(chunks, list):
                        for item in chunks:
                            if isinstance(item, dict) and item.get("chunk_key") == target_key:
                                chunk_index = item.get("chunk_index")
                                break
                    target = {
                        "chunk_key": target_key,
                        "document_id": annotation.get("document_id"),
                        "chunk_index": chunk_index,
                    }
                    return _diagnose_target_chunk(
                        retrieval,
                        target,
                        {**annotation, "chunk_key": target_key, "chunk_index": chunk_index},
                        ingestion_notes=ingestion_notes,
                        ingestion_summary=ingestion_summary,
                    )
            else:
                unobserved.append("chunk_texts")
                return finish(
                    "unknown",
                    None,
                    "chunk_text_not_available",
                    "insufficient",
                    detail={"note": "解析结果包含事实，但未提供切片文本/目标切片，无法判断切片阶段"},
                )
        else:
            unobserved.append("parsed_text")
            return finish(
                "unknown",
                None,
                "parsed_text_not_available",
                "insufficient",
                detail={"note": "已确认原文包含事实；未提供解析结果文本，不能判断解析阶段是否丢失"},
            )
    # 无原文/解析文本：若提供了上下文/回答文本，可判断回答阶段
    validity = _answer_validity(annotation)
    if validity is not None and not validity.get("is_valid"):
        return finish(
            "unknown",
            None,
            "answer_invalid",
            "insufficient",
            detail={"answer_validity": validity},
        )
    context_text = annotation.get("context_text")
    answer_text = annotation.get("answer_text")
    if isinstance(context_text, str):
        observed.append("context_text")
        context_has = _fact_in(fact, context_text)
        observations.append({"stage": "context", "observed": True, "target_present": bool(context_has)})
        if context_has and isinstance(answer_text, str):
            observed.append("answer_text")
            if _fact_in(fact, answer_text):
                return finish(
                    "fact_present", None, "fact_in_answer", "sufficient", detail={"fact": fact, "answer_validity": validity}
                )
            if is_complex_fact(fact):
                return finish(
                    "unknown",
                    None,
                    "complex_fact_missing_in_answer_unverifiable",
                    "insufficient",
                    detail={"fact": fact, "context_has_fact": True, "complex_fact": True, "answer_validity": validity},
                )
            return finish(
                "first_missing",
                "answer_generation",
                "fact_missing_in_answer",
                "sufficient",
                detail={"fact": fact, "context_has_fact": True, "answer_validity": validity},
            )
        if context_has and not isinstance(answer_text, str):
            unobserved.append("answer_text")
            return finish(
                "reached_context",
                None,
                "answer_text_not_available",
                "partial",
                detail={"fact": fact},
            )
    if isinstance(answer_text, str) and _fact_in(fact, answer_text):
        return finish("fact_present", None, "fact_in_answer", "sufficient", detail={"fact": fact})
    unobserved.extend(["source_text", "parsed_text", "chunk_texts"])
    return finish(
        "unknown",
        None,
        "evidence_insufficient_for_fact",
        "insufficient",
        detail={"note": "缺少原文/解析结果/切片文本对照，不能定位事实在哪个阶段缺失"},
    )


def diagnose_retrieval_failure(
    evidence: Optional[Dict[str, Any]],
    annotation: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """确定性定位目标（文档/切片/事实）首次缺失的阶段。

    Args:
        evidence: 请求级检索证据（``request_traces.retrieval_evidence``），可空。
        annotation: 人工标注/对照文本字典：
            - 选择检索调用：``retrieval_id`` 或 ``path``；
            - 目标：``document_id`` / ``chunk_key`` / ``chunk_index`` / ``fact``；
            - 摄入溯源：``ingestion``（provenance 响应或兼容结构）；
            - 事实对照：``source_text`` / ``parsed_text`` / ``chunk_texts`` /
              ``context_text`` / ``answer_text``（可选；不提供时返回 unknown 或 partial）。
    """
    annotation = annotation if isinstance(annotation, dict) else {}
    target: Dict[str, Any] = {}
    chunk_key = annotation.get("chunk_key")
    if isinstance(chunk_key, str) and chunk_key.strip():
        target["chunk_key"] = chunk_key.strip()
    else:
        document_id = annotation.get("document_id")
        chunk_index = annotation.get("chunk_index")
        if isinstance(document_id, str) and document_id and chunk_index is not None:
            try:
                target["chunk_key"] = f"{document_id}#{int(chunk_index)}"
                target["chunk_index"] = int(chunk_index)
            except (TypeError, ValueError):
                target["chunk_key"] = f"{document_id}#{chunk_index}"
        elif isinstance(document_id, str) and document_id:
            target["document_id"] = document_id
    if target.get("chunk_key"):
        target["document_id"] = annotation.get("document_id") or target["chunk_key"].split("#", 1)[0]
        if target.get("chunk_index") is None:
            suffix = target["chunk_key"].split("#", 1)[1] if "#" in target["chunk_key"] else ""
            try:
                target["chunk_index"] = int(suffix)
            except (TypeError, ValueError):
                pass
    fact = annotation.get("fact")
    if isinstance(fact, str) and fact.strip():
        target["fact"] = fact

    if evidence is None or not isinstance(evidence, dict) or not evidence:
        return _base_result(
            conclusion="unknown",
            first_missing=None,
            reason="retrieval_evidence_missing",
            evidence_status="insufficient",
            target=target,
            unobserved=["retrieval_evidence"],
        )

    retrievals = collect_retrievals(evidence)
    if not retrievals:
        return _base_result(
            conclusion="unknown",
            first_missing=None,
            reason="no_retrieval_records",
            evidence_status="insufficient",
            target=target,
            unobserved=["retrieval_evidence"],
        )

    selected, selection_error = resolve_retrieval_call(retrievals, annotation)
    if selection_error is not None or selected is None:
        error = selection_error or {
            "reason": "ambiguous_retrieval_call",
            "unobserved": ["retrieval_id"],
            "available_retrievals": [_retrieval_descriptor(r) for r in retrievals],
            "detail": None,
        }
        return _base_result(
            conclusion="unknown",
            first_missing=None,
            reason=error["reason"],
            evidence_status="insufficient",
            target=target,
            unobserved=error.get("unobserved") or [],
            available_retrievals=error.get("available_retrievals") or [],
            detail=error.get("detail"),
        )

    ingestion = annotation.get("ingestion") or annotation.get("provenance")
    ingestion_notes: List[str] = []
    ingestion_summary: Dict[str, Any] = {}
    first_ingestion: Optional[Tuple[str, str, str, Any]] = None
    if target.get("chunk_key"):
        first_ingestion, ingestion_notes, ingestion_summary = _ingestion_check(ingestion, target)
        if first_ingestion is not None:
            stage, reason, detail_text, extra = first_ingestion
            return _base_result(
                conclusion="first_missing",
                first_missing=stage,
                reason=reason,
                evidence_status="sufficient",
                detail={"message": detail_text, **(extra or {})},
                retrieval=selected,
                target=target,
                observed=[],
                unobserved=[],
                ingestion=ingestion_summary,
            )
        return _diagnose_target_chunk(
            selected,
            target,
            annotation,
            ingestion_notes=ingestion_notes,
            ingestion_summary=ingestion_summary,
        )

    if target.get("fact"):
        ingestion_summary = _ingestion_summary(ingestion) or {}
        if not isinstance(ingestion, dict):
            ingestion_notes = ["ingestion_provenance"]
        elif ingestion_summary.get("provenance_status") == "unknown":
            ingestion_notes = ["ingestion_provenance_unknown"]
        else:
            ingestion_notes = []
        return _diagnose_fact_only(
            selected,
            annotation,
            ingestion_notes=ingestion_notes,
            ingestion_summary=ingestion_summary,
        )

    if target.get("document_id"):
        # 只有文档 ID：不能定位具体切片，只汇总可观察到的阶段
        return _base_result(
            conclusion="unknown",
            first_missing=None,
            reason="target_chunk_not_specified",
            evidence_status="insufficient",
            retrieval=selected,
            target=target,
            observed=[s.get("name") for s in selected.get("stages", []) if isinstance(s, dict)],
            unobserved=["chunk_key_or_fact"],
            ingestion=_ingestion_summary(ingestion),
        )

    return _base_result(
        conclusion="unknown",
        first_missing=None,
        reason="missing_target_annotation",
        evidence_status="insufficient",
        retrieval=selected,
        target=target,
        observed=[s.get("name") for s in selected.get("stages", []) if isinstance(s, dict)],
        unobserved=["chunk_key_or_fact"],
        ingestion=_ingestion_summary(ingestion),
    )
