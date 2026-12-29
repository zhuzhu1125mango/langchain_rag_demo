"""字段/条目清单类回答的确定性核验（不调用模型，不硬编码题号或固定项数）。

核验五个独立维度（review-835f4dd §P1 生成质量）：
1. 字段集合：目标字段是否都出现在主清单（编号/项目符号列表，或冒号后的顿号内联列举）中；
   被移到「此外/另外」等非主清单段落的目标字段单独记入 misplaced_fields，不算主清单完整。
2. 去重数量：主清单按规范化条目文本去重后的条数（内联重复 + 编号重复只计一次）。
3. 声明总数：若回答声明了「以下 N 项 / 共 N 个字段」等总数，声明值必须等于去重后主清单条数；
   未要求总数时可以不声明总数（不扣分），但一旦声明就必须一致。
4. 相邻条款污染：仅属于相邻/其他条款的字段是否出现在非否定陈述中（尤其主清单或补充清单）。
5. 引用：回答的 [n] 经最终来源编号表解析后，是否至少一处指向包含目标清单句的来源；未知编号单列。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional, Sequence

_LIST_LINE_RE = re.compile(r"^\s*(?:[-*+•]\s+|\d+\s*[.、)]\s*)(.+?)\s*$")
_CITATION_RE = re.compile(r"\[(\d+)\]")
_MD_STRIP_RE = re.compile(r"[*_`#]+")
_EXTRA_PREFIX_RE = re.compile(r"^(?:此外|另外|同时|还有|其他|补充)\s*[，,：:]?\s*")
_NEGATION_RE = re.compile(r"(?:不包含|不包括|不含|不属于|不列入|无需|非)(?:[^。；\n]{0,12})$")

_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _cn_to_int(raw: str) -> Optional[int]:
    s = raw.strip()
    if s.isdigit():
        return int(s)
    if not s:
        return None
    if "十" in s:
        left, _, right = s.partition("十")
        tens = _CN_DIGITS.get(left, 1) if left else 1
        if left and left not in _CN_DIGITS:
            return None
        ones = _CN_DIGITS.get(right, 0) if right else 0
        if right and right not in _CN_DIGITS:
            return None
        return tens * 10 + ones
    if len(s) == 1 and s in _CN_DIGITS:
        return _CN_DIGITS[s]
    return None


_NUM = r"([0-9]{1,3}|[一二两三四五六七八九十]{1,3})"
_DECLARED_PATTERNS = [
    re.compile(r"以下\s*" + _NUM + r"\s*(?:项|个|条)"),
    re.compile(r"(?:包括|包含|分为|共有|共计|共|总计|合计|一共|列出|罗列|需填写|包含以下)\s*(?:以下|如下)?\s*" + _NUM + r"\s*(?:项|个|条)"),
    re.compile(_NUM + r"\s*(?:项|条|个)\s*(?:最小)?(?:字段|要素|条目|参数|采集项|检查项|必填项)"),
]


def extract_declared_counts(answer: str) -> List[int]:
    counts: List[int] = []
    for pat in _DECLARED_PATTERNS:
        for m in pat.finditer(answer or ""):
            val = _cn_to_int(m.group(1))
            if val is not None and val not in counts:
                counts.append(val)
    return counts


def _norm_item(text: str) -> str:
    s = _MD_STRIP_RE.sub("", text or "")
    s = _CITATION_RE.sub("", s)
    s = re.sub(r"\s+", "", s)
    return s.strip("。；;，,、：:（）()[]【】")


def _split_inline_items(segment: str) -> List[str]:
    seg = _CITATION_RE.sub("", segment or "").strip()
    seg = re.split(r"[。；\n]", seg, maxsplit=1)[0].strip()
    seg = seg.rstrip("。；;，,")
    parts = [p.strip() for p in seg.split("、") if p.strip()]
    if parts and ("与" in parts[-1] or "和" in parts[-1]):
        last = re.split(r"与|和", parts[-1])
        last_parts = [p.strip() for p in last if p.strip()]
        # 仅当「与/和」两侧都像独立字段（短名词，非「段落或范围」这种固定词）时才拆
        if len(last_parts) >= 2 and all(len(_norm_item(p)) <= 12 for p in last_parts):
            parts = parts[:-1] + last_parts
    return parts


def _extract_item_records(answer: str) -> List[Dict[str, Any]]:
    """提取主清单条目及其所在行/内联段落的引用编号（去重逻辑与 v1 extract_main_items 一致）。"""
    raw: List[tuple[str, List[int]]] = []
    for line in (answer or "").splitlines():
        m = _LIST_LINE_RE.match(line)
        if m and not _EXTRA_PREFIX_RE.match(_MD_STRIP_RE.sub("", m.group(1))):
            raw.append((m.group(1), sorted({int(x) for x in _CITATION_RE.findall(m.group(1))})))

    plain_block: List[tuple[str, List[int]]] = []
    block: List[tuple[str, List[int]]] = []
    for line in (answer or "").splitlines() + [""]:
        stripped = _norm_item(line)
        if line.strip() and not _LIST_LINE_RE.match(line):
            block.append((stripped, sorted({int(x) for x in _CITATION_RE.findall(line)})))
            continue
        if len(block) >= 3 and all(1 <= len(x[0]) <= 24 and "，" not in x[0] and "。" not in x[0] and "、" not in x[0] for x in block):
            plain_block.extend(block)
        block = []

    inline_records: List[tuple[str, List[int]]] = []
    for m in re.finditer(r"[：:]\s*([^。\n：:]{2,400})", answer or ""):
        seg = m.group(1)
        if "、" in seg:
            seg_cits = sorted({int(x) for x in _CITATION_RE.findall(seg)})
            inline_records.extend((item, seg_cits) for item in _split_inline_items(seg))

    dedup_items: List[str] = []
    records: List[Dict[str, Any]] = []
    seen = set()
    # 与 v1 顺序完全一致：先编号/项目符号，再内联，再纯换行块
    ordered = raw + inline_records + [(t, c) for t, c in plain_block]
    # plain_block 的 stripped 已经规范化，raw 保留原文 —— 与旧版行为对齐
    for text, cits in ordered:
        key = _norm_item(text)
        if not key:
            continue
        label = re.split(r"[：:（(]", key, maxsplit=1)[0]
        dedup_key = label or key
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        dedup_items.append(text)
        records.append({"text": text, "citations": cits, "norm_key": dedup_key})
    return records


def extract_main_items(answer: str) -> List[str]:
    """提取去重后的主清单条目文本（保持 v1 行为）。"""
    return [r["text"] for r in _extract_item_records(answer)]


def _contains_field(text: str, field: str) -> bool:
    norm_text = re.sub(r"\s+", "", _MD_STRIP_RE.sub("", text or ""))
    f = re.sub(r"\s+", "", field or "")
    if not f:
        return False
    if re.fullmatch(r"[A-Za-z0-9_]+", f):
        return re.search(r"(?<![A-Za-z0-9_])" + re.escape(f) + r"(?![A-Za-z0-9_])", norm_text) is not None
    return f in norm_text


def _non_negated_occurs(text: str, field: str) -> bool:
    if not _contains_field(text, field):
        return False
    norm_text = re.sub(r"\s+", "", _MD_STRIP_RE.sub("", text or ""))
    f = re.sub(r"\s+", "", field or "")
    for m in re.finditer(re.escape(f), norm_text):
        prefix = norm_text[max(0, m.start() - 14):m.start()]
        if _NEGATION_RE.search(prefix):
            continue
        return True
    return False


def verify_field_list_answer(
    answer: str,
    *,
    required_fields: Sequence[str],
    adjacent_fields: Sequence[str] = (),
    source_texts_by_index: Optional[Mapping[int, str]] = None,
    target_clause_substring: str = "",
    profile: str = "v1",
    count_requested: bool = False,
) -> Dict[str, Any]:
    answer = answer or ""
    if profile == "v2":
        return _verify_v2(
            answer,
            required_fields=required_fields,
            adjacent_fields=adjacent_fields,
            source_texts_by_index=source_texts_by_index,
            target_clause_substring=target_clause_substring,
            count_requested=count_requested,
        )
    items = extract_main_items(answer)
    items_blob = "\n".join(items)

    present_in_list = [f for f in required_fields if _contains_field(items_blob, f)]
    missing_from_list = [f for f in required_fields if not _contains_field(items_blob, f)]
    misplaced = [
        f for f in missing_from_list
        if _non_negated_occurs(answer, f)
    ]

    declared = extract_declared_counts(answer)
    dedup_count = len(items)
    count_mismatches = [c for c in declared if c != dedup_count]
    # 若声明总数与目标字段实际应有几项不符且主清单恰好被污染成该数，也单独标出
    expected_total = len(list(dict.fromkeys(required_fields)))

    # 相邻条款字段：出现在主清单或全文非否定位置均视为污染（排除同名的目标字段自身）
    required_set = set(required_fields)
    adjacent_hits = []
    for f in adjacent_fields:
        if f in required_set:
            continue
        if _non_negated_occurs(answer, f):
            adjacent_hits.append(f)

    cited_indices = sorted({int(x) for x in _CITATION_RE.findall(answer)})
    unknown_citations: List[int] = []
    citation_sources: List[Dict[str, Any]] = []
    citation_supported = False
    target_norm = re.sub(r"\s+", "", target_clause_substring or "")
    for idx in cited_indices:
        if source_texts_by_index is not None and idx not in source_texts_by_index:
            unknown_citations.append(idx)
            citation_sources.append({"index": idx, "status": "unknown"})
            continue
        content = (source_texts_by_index or {}).get(idx, "") if source_texts_by_index is not None else ""
        content_norm = re.sub(r"\s+", "", content)
        supports = bool(target_norm) and target_norm in content_norm
        citation_sources.append({"index": idx, "status": "resolved", "contains_target_clause": supports})
        if supports:
            citation_supported = True

    issues: List[str] = []
    if missing_from_list:
        issues.append("field_set_incomplete")
    if count_mismatches:
        issues.append("declared_count_mismatch")
    if adjacent_hits:
        issues.append("adjacent_clause_contamination")
    if unknown_citations:
        issues.append("unknown_citation")
    if not citation_supported:
        issues.append("target_citation_missing")

    return {
        "passed": not issues,
        "issues": issues,
        "listed_items": items,
        "dedup_item_count": dedup_count,
        "required_fields_total": expected_total,
        "present_in_list_fields": present_in_list,
        "missing_from_list_fields": missing_from_list,
        "misplaced_fields": misplaced,
        "declared_counts": declared,
        "count_mismatches": count_mismatches,
        "adjacent_contamination_fields": adjacent_hits,
        "cited_indices": cited_indices,
        "unknown_citation_indices": unknown_citations,
        "citations": citation_sources,
        "citation_supported": citation_supported,
        "checks": {
            "field_set_complete": not missing_from_list,
            "declared_count_consistent": not count_mismatches,
            "no_adjacent_contamination": not adjacent_hits,
            "citation_valid": citation_supported and not unknown_citations,
        },
    }


def _norm_compact(text: str) -> str:
    return re.sub(r"\s+", "", _MD_STRIP_RE.sub("", text or ""))


def _is_negated_field_in_item(item_text: str, field: str) -> bool:
    norm = _norm_compact(item_text)
    f = re.sub(r"\s+", "", field or "")
    if not f:
        return False
    return re.search(r"(?:非-?|不是)" + re.escape(f), norm) is not None


def _field_positively_present(item_text: str, field: str) -> bool:
    if _is_negated_field_in_item(item_text, field):
        return False
    return _contains_field(item_text, field)


def _verify_v2(
    answer: str,
    *,
    required_fields: Sequence[str],
    adjacent_fields: Sequence[str],
    source_texts_by_index: Optional[Mapping[int, str]],
    target_clause_substring: str,
    count_requested: bool,
) -> Dict[str, Any]:
    """v2 严格核验：拆分字段匹配/额外字段/实际数量/声明一致性/逐项引用与整段引用。"""
    records = _extract_item_records(answer)
    items = [r["text"] for r in records]
    expected_total = len(list(dict.fromkeys(required_fields)))
    dedup_count = len(items)

    # 1. 字段匹配与否定变形（非丙 / 不是丙 不算丙存在，且单独标为字段被否定/变形）
    distorted_fields = [
        f for f in dict.fromkeys(required_fields)
        if any(_is_negated_field_in_item(it, f) for it in items)
    ]
    present_fields = [
        f for f in dict.fromkeys(required_fields)
        if not _is_negated_field_in_item("\n".join(items), f) and any(_field_positively_present(it, f) for it in items)
    ]
    missing_fields = [f for f in dict.fromkeys(required_fields) if f not in present_fields]

    # 2. 额外字段（主清单中不含任何目标字段正名的条目，或条数超出目标集合）
    unmatched_items = [
        it for it in items
        if not any(_field_positively_present(it, f) for f in required_fields)
    ]
    extra_present = bool(unmatched_items) or dedup_count > expected_total
    actual_count_mismatch = dedup_count != expected_total

    # 3. 声明一致性（要求总数时漏报失败；未要求时可不报，报则必须一致）
    declared = extract_declared_counts(answer)
    count_mismatches = [c for c in declared if c != dedup_count]
    declared_missing = bool(count_requested and not declared)

    # 相邻条款污染（同 v1 非否定判断）
    required_set = set(required_fields)
    adjacent_hits = [
        f for f in adjacent_fields
        if f not in required_set and _non_negated_occurs(answer, f)
    ]

    # 4. 引用解析（按最终来源编号表）
    cited_indices = sorted({int(x) for x in _CITATION_RE.findall(answer)})
    unknown_citations: List[int] = []
    citation_supported = False
    target_norm = re.sub(r"\s+", "", target_clause_substring or "")
    src_map = source_texts_by_index or {}
    for idx in cited_indices:
        if source_texts_by_index is not None and idx not in src_map:
            unknown_citations.append(idx)
            continue
        content = src_map.get(idx, "")
        if target_norm and target_norm in re.sub(r"\s+", "", content):
            citation_supported = True
    overall_citation_hit = citation_supported

    # 5. 逐项引用：每条主清单项须引用来源，且至少一个所引来源正文包含该条目的目标字段
    per_item_missing: List[str] = []
    per_item_unsupported: List[str] = []
    item_citation_details: List[Dict[str, Any]] = []
    for rec in records:
        it = rec["text"]
        matched_f = [f for f in required_fields if _field_positively_present(it, f)]
        rec_cits = list(rec["citations"])
        if not rec_cits:
            per_item_missing.append(it)
            ok = False
            supported_cits: List[int] = []
        else:
            supported_cits = []
            for c in rec_cits:
                if source_texts_by_index is not None and c not in src_map:
                    continue
                content = src_map.get(c, "")
                if any(_contains_field(content, f) for f in matched_f):
                    supported_cits.append(c)
            ok = bool(supported_cits) and len(supported_cits) == len(rec_cits) and not unknown_citations
            # 若部分引用指向无关来源（即便另有一个正确引用）也视为该条引用不可靠
            bad_cits = [c for c in rec_cits if c not in supported_cits]
            if bad_cits or not supported_cits:
                per_item_unsupported.append(it)
                ok = False
        item_citation_details.append(
            {"item": _norm_item(it), "citations": rec_cits, "supporting_citations": supported_cits, "ok": ok}
        )
    per_item_citation_ok = (len(records) > 0 and not per_item_missing and not per_item_unsupported and not unknown_citations)

    issues: List[str] = []
    if missing_fields:
        issues.append("field_set_incomplete")
    if distorted_fields:
        issues.append("field_negated_or_distorted")
    if extra_present:
        issues.append("extra_fields_present")
    if actual_count_mismatch:
        issues.append("actual_count_mismatch")
    if count_mismatches:
        issues.append("declared_count_mismatch")
    if declared_missing:
        issues.append("declared_count_missing")
    if adjacent_hits:
        issues.append("adjacent_clause_contamination")
    if per_item_missing:
        issues.append("per_item_citation_missing")
    if per_item_unsupported:
        issues.append("per_item_citation_unsupported")
    if unknown_citations:
        issues.append("unknown_citation")
    if not citation_supported:
        issues.append("target_citation_missing")

    return {
        "profile": "v2",
        "passed": not issues,
        "issues": issues,
        "listed_items": items,
        "dedup_item_count": dedup_count,
        "required_fields_total": expected_total,
        "present_in_list_fields": present_fields,
        "missing_from_list_fields": missing_fields,
        "negated_or_distorted_fields": distorted_fields,
        "unmatched_extra_items": unmatched_items,
        "declared_counts": declared,
        "count_mismatches": count_mismatches,
        "declared_count_missing": declared_missing,
        "adjacent_contamination_fields": adjacent_hits,
        "cited_indices": cited_indices,
        "unknown_citation_indices": unknown_citations,
        "citation_supported": citation_supported,
        "item_citations": item_citation_details,
        "checks": {
            "field_set_complete": not missing_fields,
            "no_negated_fields": not distorted_fields,
            "no_extra_items": not extra_present,
            "actual_count_matches_expected": not actual_count_mismatch,
            "declared_count_consistent": not count_mismatches and not declared_missing,
            "no_adjacent_contamination": not adjacent_hits,
            "per_item_citation_ok": per_item_citation_ok,
            "overall_citation_hit": overall_citation_hit,
            "citation_valid": overall_citation_hit and not unknown_citations and per_item_citation_ok,
        },
    }
