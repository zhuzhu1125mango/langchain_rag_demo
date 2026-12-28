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
    re.compile(r"(?:包括|包含|分为|共有|共|总计|合计|一共|列出|罗列|需填写|包含以下)\s*(?:以下|如下)?\s*" + _NUM + r"\s*(?:项|个|条)"),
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


def extract_main_items(answer: str) -> List[str]:
    """提取主清单条目：优先编号/项目符号列表；无列表（或仅重复内联）时取引导句冒号后的顿号内联项，并按规范化文本去重。"""
    raw_items: List[str] = []
    for line in (answer or "").splitlines():
        m = _LIST_LINE_RE.match(line)
        if m and not _EXTRA_PREFIX_RE.match(_MD_STRIP_RE.sub("", m.group(1))):
            raw_items.append(m.group(1))

    # 纯换行清单块（无项目符号/编号）：连续 >=3 行、去掉引用后为短标签且不含句读的块
    plain_block_items: List[str] = []
    block: List[str] = []
    for line in (answer or "").splitlines() + [""]:
        stripped = _norm_item(line)
        if line.strip() and not _LIST_LINE_RE.match(line):
            block.append(stripped)
            continue
        if len(block) >= 3 and all(1 <= len(x) <= 24 and "，" not in x and "。" not in x and "、" not in x for x in block):
            plain_block_items.extend(block)
        block = []

    inline_candidates: List[str] = []
    # 支持「包括以下六项：A、B、C。」或「最小字段为 A、B」两种句式
    for m in re.finditer(r"[：:]\s*([^。\n：:]{2,400})", answer or ""):
        seg = m.group(1)
        if "、" in seg:
            inline_candidates.extend(_split_inline_items(seg))

    dedup: List[str] = []
    seen = set()
    for item in raw_items + inline_candidates + plain_block_items:
        key = _norm_item(item)
        if not key:
            continue
        # 若条目是「字段名：解释」，用整段规范化键去重；同一字段在列表与内联各出现一次时按字段名合并
        label = re.split(r"[：:（(]", key, maxsplit=1)[0]
        dedup_key = label or key
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        dedup.append(item)
    return dedup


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
) -> Dict[str, Any]:
    answer = answer or ""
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
