"""行级表格块的识别与折叠（检索侧的「组合」修正）。

## 问题

生产切分器把 markdown 表格**按行切开**：每个块的正文是「heading_path + 表头 + 该行」。
这对点查（「X1 的重量是多少」）很友好，但对列举型问题（「监控哪些指标、有哪些告警」）
会出问题：同一张表的多行在重排里得分又平又高，把窗口占满，而答案在**另一张表**里。

实测（2026-11-11，24 题探针）该题 top-3 全是 `7.3 监控指标` 那张表的三行：
0.970 / 0.969 / 0.968，而 `4. 告警规则` 里的 `ScrapeTargetDown` 行只有 0.788 —— 名次 4，
结构上进不了上下文。

## 为什么折叠发生在融合之后、重排之前

生产 `search_hybrid` 里 `rerank_n = max(k, KB_HYBRID_RERANK_TOP_K)`，而线上
`KB_HYBRID_RERANK_TOP_K=3`、`k=3` —— **重排窗口等于最终块数，重排只能排序，不能换人**。
所以「谁进这 3 个名额」完全由 RRF 融合顺序决定。折叠必须插在 RRF 之后、截断之前，
才能改变候选身份；放在重排之后只是重新分配已有的 3 个名额（已实测为负收益）。

## 实测（离线 24 题，614 chunks）

- 基线（不折叠，窗口 3）：概览 0.556 / 细节 0.792，目标题覆盖 0.00
- 折叠（窗口 3）：概览 **0.598** / 细节 0.792，目标题覆盖 **0.50**，其余 23 题不变
- 放开窗口到 20：0.452（更差）—— 折叠腾出的名额会被「文档元信息块」这类
  字面相似但无答案的块占据，窗口越大越容易挤掉正确答案

## 边界

只折叠「表头 + 一行」形态的行级块。整表块不参与（没有可折叠的兄弟行），
普通段落不参与（相邻段落的重复是正当证据，例如优雅停机的连续步骤）。

## 结构信号（2026-11-30）

同一份文件还提供三个检索侧共用能力：

- ``table_structure_of``：把片段分成 ``table_row`` / ``table_block`` / ``text``；
- ``annotate_table_structure``：给候选挂 ``structure_kind`` 与 ``table_key``，
  让「同一张表的多行」可归并且可进 trace；
- ``apply_table_tie_break``：重排分接近（相邻分差 ≤ ε）时表格类优先。

第三条不是「表格加分」：实测端口题里表格行 0.031、启动强校验段落 0.917，
gap 0.84，任何温和的结构偏置都改不了次序；能改的只有 ε 内的次序噪声。
真正要救那种题得在打分层（子查询感知/结构化打分），不在排序层。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

# 结构信号取值：统一由内容判定，不依赖 Milvus schema。
# 生产集合的 output_fields 里没有 is_table_row（旧集合也不会有），所以结构信号必须在
# 检索结果渲染时从正文重新识别；改 schema 需要全量重灌，代价与收益不成比例。
TABLE_ROW = "table_row"      # 「表头 + 一行」的行级块（分片器 is_table_row=True 的形态）
TABLE_BLOCK = "table_block"  # 整表块（表头 + 多行），Word loader 的 Table 元素
TEXT = "text"                # 普通正文 / 标题 / 代码


def table_structure_of(text: str) -> Dict[str, Any]:
    """识别片段的结构类型，返回排序与折叠可共用的结构信号。

    判据与 ``table_header_of`` 同源，只是把「是否行级块」扩展为三分类：

    - ``table_row``：恰好两行以 ``|`` 开头、非空行不超过 3 行（heading_path + 表头 + 一行）；
    - ``table_block``：≥2 行以 ``|`` 开头但不是行级块（整表，或表 + 说明混排）；
    - ``text``：其余。

    Returns:
        ``{"kind": ..., "table_header": 表头行或 None, "table_lines": 表格行数}``
        ``table_header`` 非空时即「同一张表」的归并键（配合 document_id 使用）。
    """
    result: Dict[str, Any] = {"kind": TEXT, "table_header": None, "table_lines": 0}
    if not text:
        return result

    lines = [ln for ln in text.splitlines() if ln.strip()]
    table_lines = [ln for ln in lines if ln.strip().startswith("|")]
    if len(table_lines) < 2:
        return result

    header = table_lines[0]
    if len(table_lines) == 2 and len(lines) <= 3:
        kind = TABLE_ROW
    else:
        kind = TABLE_BLOCK
    return {"kind": kind, "table_header": header, "table_lines": len(table_lines)}


def is_table_structure(item: Dict[str, Any], *, structure_key: str = "structure_kind") -> bool:
    """候选是否属于「表格类」块（行级块或整表块）。"""
    return item.get(structure_key) in (TABLE_ROW, TABLE_BLOCK)


def annotate_table_structure(
    items: Sequence[Dict[str, Any]],
    *,
    content_key: str = "content",
    doc_key: str = "document_id",
    structure_key: str = "structure_kind",
    table_key_key: str = "table_key",
) -> List[Dict[str, Any]]:
    """给候选附加结构信号（原地写入并返回同一列表）。

    写入字段：
    - ``structure_kind``：``table_row`` / ``table_block`` / ``text``；
    - ``table_key``：``(document_id, 表头)`` 的字符串形式，非表格块为 ``None``。
      同一张表的多行共享同一个 key，可用于折叠与「同表行」诊断。

    只读取 ``content`` 与 ``document_id``，不依赖 Milvus 是否存过 ``is_table_row``。
    """
    for item in items:
        structure = table_structure_of(item.get(content_key) or "")
        item[structure_key] = structure["kind"]
        header = structure["table_header"]
        item[table_key_key] = f"{item.get(doc_key) or ''}::{header}" if header else None
    return list(items)


def apply_table_tie_break(
    items: Sequence[Dict[str, Any]],
    *,
    score_key: str = "rerank_score",
    eps: float = 0.0,
    structure_key: str = "structure_kind",
) -> List[Dict[str, Any]]:
    """按分数降序排序；**分数接近时表格类块优先**。

    为什么不是「表格加分」：结构不是相关性证据。能救的只有「分数接近、排序在噪声内」
    的题——实测 25 题里 gap ≤ 0.02 的只有 3 题；而端口题 gap 是 **0.84**（表行 0.031
    vs 启动强校验段落 0.917），任何温和加分都改不了次序，硬加到能翻盘就等于
    「表格永远第一」，会把 22 道有表格候选的题一起改掉。只在 ε 内交换，ε 外完全不动。

    实现用「相邻分差 ≤ ε 的连续段」而不是 ``floor(score/eps)`` 分桶：
    分桶会在 bucket 边界上出现 0.921 vs 0.911 明明差 0.01 却被拆开的反向不对称。
    段内排序键为 (表格优先, 分数降序)，段间顺序不变（段之间的分差 > ε）。

    Args:
        items: 已打好 ``rerank_score`` 的候选。
        score_key: 分数字段名。
        eps: 接近阈值；``<= 0`` 时退化为纯分数排序（关闭本策略）。
        structure_key: 结构信号字段名；缺失时按文本处理。

    Returns:
        新列表（不修改入参顺序）。
    """
    def _score(item: Dict[str, Any]) -> float:
        try:
            return float(item.get(score_key) or 0.0)
        except (TypeError, ValueError):
            return 0.0

    ranked = sorted(items, key=_score, reverse=True)
    if eps <= 0 or len(ranked) < 2:
        return ranked

    out: List[Dict[str, Any]] = []
    i = 0
    n = len(ranked)
    while i < n:
        j = i + 1
        # 浮点容差：0.92 - 0.90 实际是 0.020000000000000018，直接比 ε 会把
        # 「刚好等于阈值」的一对拆开，导致 ε=0.02 时边界行为取决于二进制误差。
        while j < n and (_score(ranked[j - 1]) - _score(ranked[j])) <= eps + 1e-9:
            j += 1
        group = ranked[i:j]
        if len(group) > 1:
            group.sort(key=lambda x: (0 if is_table_structure(x, structure_key=structure_key) else 1, -_score(x)))
        out.extend(group)
        i = j
    return out


def table_header_of(text: str) -> Optional[str]:
    """若片段是「heading_path + 表头 + 一行」的行级表格块，返回表头行；否则 None。

    判据与离线探针（`scripts/probe_retrieval_stages.py::_table_header_of`）保持一致：
    正文里恰好两行以 `|` 开头（表头 + 一行），且非空行不超过 3 行（第三行是 heading_path）。
    这个严格判据是有意的——放宽到「任意含表格的块」会把整表块也算进来，
    而整表块本来就没有可折叠的兄弟行。
    """
    if not text:
        return None
    lines = [ln for ln in text.splitlines() if ln.strip()]
    table_lines = [ln for ln in lines if ln.strip().startswith("|")]
    if len(table_lines) == 2 and len(lines) <= 3:
        return table_lines[0]
    return None


def fold_same_table_rows(
    items: Sequence[Dict[str, Any]],
    *,
    content_key: str = "content",
    doc_key: str = "document_id",
) -> List[Dict[str, Any]]:
    """同一 (文档, 表头) 的行级表格块只保留第一个，其余顺序后移。

    保持原有相对顺序（输入是 RRF 融合后的降序，折叠即「同表只占一席，把名额让给后面的块」）。
    非表格块原样保留。

    Args:
        items: 融合后的候选列表（每项含正文与文档 id）。
        content_key: 正文所在字段名。
        doc_key: 文档标识所在字段名。

    Returns:
        折叠后的新列表（不修改入参，长度 ≤ 原长度）。
    """
    seen: set[Tuple[Any, str]] = set()
    out: List[Dict[str, Any]] = []
    for item in items:
        header = table_header_of(item.get(content_key) or "")
        if header:
            key = (item.get(doc_key), header)
            if key in seen:
                continue
            seen.add(key)
        out.append(item)
    return out
