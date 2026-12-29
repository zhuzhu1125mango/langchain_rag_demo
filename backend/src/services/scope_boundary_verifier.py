"""通用跨阶段/跨条款范围与日期语义核验（确定性规则，不读题号、不硬编码具体切片号或字段名）。

判定依据全部来自调用方给定的运行证据：
- `target_chunk_indices`：按目标事实短语唯一定位到的目标切片集合；
- `source_index_to_chunk`：该轮回答 `end_event.sources` 最终编号映射到的切片号；
- `chunk_texts_by_index`：切片正文。

三条独立规则：
1. cross_stage_source_contamination：某个实质陈述句/列表项的引用**全部**指向非目标切片，
   且内容不是纯汇总/计数行 → 视为混入了非目标阶段/条款的内容（记录该引用切片所属的阶段编号标签）。
2. uncited_foreign_stage_mention：无引用的陈述行出现提问中未提及、且不属于目标阶段编号的版本/条款编号
   （如其他阶段编号 P1-00、V1 等）。
3. date_role_distortion：把非目标切片中属于计划/提交窗口的日期（原文含「前提交/前完成/计划/需于」）
   在回答里改述成已完成状态或完成证据条件（「截至…已提交」「完成证据需…前提交」等）。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Sequence

_STAGE_RE = re.compile(r"\bP\d+[a-z]?-\d+\b|\bV\d+(?:\.\d+)?\b")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_CIT_RE = re.compile(r"\[(\d+)\]")
_MD_RE = re.compile(r"[*_`#]+")
_LIST_PREFIX_RE = re.compile(r"^(?:[-*+•]|\d+[.、)])\s*")
_SUMMARY_ONLY_RE = re.compile(r"^(?:以上|上述)?\s*共\s*[0-9一二两三四五六七八九十]+\s*(?:项|条|个)[。.]?$")
_CLAIM_DATE_RE = re.compile(r"已提交|已完成|已通过|完成证据|需于|需满足|截至|截止")
_PLAN_DATE_RE = re.compile(r"前提交|前完成|计划|预计|需于")
_ANSWER_DEADLINE_RE = re.compile(r"前提交|前完成|截止|需于[^。；]{0,12}前")
_SOURCE_DONE_RE = re.compile(r"已提交|已完成|已通过")


def _clean(text: str) -> str:
    return _MD_RE.sub("", text or "").strip()


def _split_units(answer: str) -> List[str]:
    units: List[str] = []
    for line in (answer or "").splitlines():
        s = line.strip()
        if not s:
            continue
        if _LIST_PREFIX_RE.match(s):
            units.append(s)
        else:
            for part in re.split(r"(?<=[。！？])", s):
                p = part.strip()
                if p:
                    units.append(p)
    return units


def _is_meta_line(clean_text: str) -> bool:
    compact = re.sub(r"\s+", "", clean_text).rstrip("。.")
    if _SUMMARY_ONLY_RE.match(clean_text):
        return True
    if compact.startswith(("以上", "上述")) and ("整理" in compact or "参考" in compact) and len(compact) <= 24 and not _STAGE_RE.search(compact):
        return True
    return False


def verify_scope_boundary(
    answer: str,
    *,
    question: str,
    target_chunk_indices: Sequence[int],
    source_index_to_chunk: Mapping[int, int],
    chunk_texts_by_index: Mapping[int, str],
) -> Dict[str, Any]:
    tset = {int(c) for c in target_chunk_indices}
    q_labels = set(_STAGE_RE.findall(question or ""))
    cits_to_chunks = {int(k): int(v) for k, v in (source_index_to_chunk or {}).items()}

    off_units: List[Dict[str, Any]] = []
    uncited_units: List[Dict[str, Any]] = []
    date_issues: List[Dict[str, Any]] = []
    foreign_labels_all = set()

    for unit in _split_units(answer):
        clean = _clean(unit)
        compact = re.sub(r"\s+", "", clean)
        if not compact or _is_meta_line(clean):
            continue
        cits = sorted({int(x) for x in _CIT_RE.findall(unit)})
        cited_chunks = [cits_to_chunks[i] for i in cits if i in cits_to_chunks]

        # 规则 1：整句引用全部来自非目标切片
        if cited_chunks and all(c not in tset for c in cited_chunks):
            text_len = len(_CIT_RE.sub("", compact))
            if text_len >= 8:
                fl: set[str] = set()
                for c in cited_chunks:
                    fl |= set(_STAGE_RE.findall(chunk_texts_by_index.get(c, "")))
                fl -= q_labels
                fl -= set(_STAGE_RE.findall(" ".join(chunk_texts_by_index.get(tc, "") for tc in tset)))
                foreign_labels_all |= fl
                off_units.append(
                    {
                        "text": clean[:160],
                        "cited_chunks": sorted(set(cited_chunks)),
                        "foreign_stage_labels": sorted(fl),
                    }
                )
        elif not cits:
            # 规则 2：无引用行里的外部阶段/版本编号（排除所问对象标签与目标切片所属标签）
            target_labels = set(_STAGE_RE.findall(" ".join(chunk_texts_by_index.get(tc, "") for tc in tset)))
            u_labels = set(_STAGE_RE.findall(clean)) - q_labels - target_labels
            if u_labels:
                foreign_labels_all |= u_labels
                uncited_units.append({"text": clean[:160], "labels": sorted(u_labels)})

        # 规则 3：日期出处与角色双重核对——所引来源中必须有该日期且角色（完成事实 vs 计划/截止窗口）一致
        dates = sorted(set(_DATE_RE.findall(clean)))
        for d in dates:
            if not _CLAIM_DATE_RE.search(clean):
                continue
            ans_mode = None
            if _ANSWER_DEADLINE_RE.search(clean):
                ans_mode = "plan_or_deadline"
            elif re.search(r"已提交|已完成|已通过", clean):
                ans_mode = "completed_fact"
            if ans_mode is None:
                continue

            # 该日期在全部来源块中出现的位置与模式
            anywhere_has_date = False
            cited_supports = False
            role_mismatch_clauses: List[Dict[str, Any]] = []
            for ci, ct in (chunk_texts_by_index or {}).items():
                ci_int = int(ci)
                for sc in re.split(r"[。；\n]", str(ct)):
                    if d not in sc:
                        continue
                    anywhere_has_date = True
                    src_plan = bool(_PLAN_DATE_RE.search(sc)) and not bool(_SOURCE_DONE_RE.search(sc))
                    src_done = bool(_SOURCE_DONE_RE.search(sc))
                    mode_ok = (src_plan if ans_mode == "plan_or_deadline" else (src_done or src_plan is False))
                    if ci_int in cited_chunks and mode_ok:
                        cited_supports = True
                    elif src_plan != (ans_mode == "plan_or_deadline"):
                        role_mismatch_clauses.append({"chunk_index": ci_int, "source_clause": sc.strip()[:120]})
            if not cited_supports and anywhere_has_date:
                reason = (
                    "cited_source_lacks_date_or_role_reversed"
                    if role_mismatch_clauses else "date_from_uncited_source_block"
                )
                date_issues.append(
                    {
                        "date": d,
                        "reason": reason,
                        "text": clean[:160],
                        "source_clauses": (role_mismatch_clauses or [])[:3],
                    }
                )
    issues: List[str] = []
    if off_units:
        issues.append("cross_stage_source_contamination")
    if uncited_units:
        issues.append("uncited_foreign_stage_mention")
    if date_issues:
        issues.append("date_role_distortion")

    return {
        "passed": not issues,
        "issues": issues,
        "off_target_units": off_units,
        "uncited_foreign_label_units": uncited_units,
        "date_issues": date_issues,
        "foreign_stage_labels": sorted(foreign_labels_all),
        "question_stage_labels": sorted(q_labels),
        "target_chunk_indices": sorted(tset),
    }
