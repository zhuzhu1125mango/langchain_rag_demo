"""离线采集「整节回填」的判据数据：每节的父块分数 + 铺开后答案是否变好。

为什么需要这个脚本
------------------
`KB_SECTION_EXPAND_MIN_SECTION_SCORE=0.4` 目前只有**一道题**的两组数据支撑：
0.5 的正文小节该铺（7 步完整）、0.338 的回滚小节不该铺（16 块里 9 块是它，答案缩成 3 行）。
一条从单题分数分布里切出来的线，经不起换题验证——它可能只是那道题的巧合。

要让它站得住，需要的是同一批题上的三列数：小节父块分数、铺开后的上下文规模、
以及**答案覆盖率有没有变好**。这三列现在只能手工拼，本脚本把它变成一条命令。

采集什么
--------
对每道题（走与线上一致的检索入口，只是把回填补丁临时关掉取原始 top-k）：

1. **小节表**：每个命中块所属的二级小节、该节的父块分数（节内最高重排分）、
   该节在文档里的总块数与总字符（按 heading 前缀直接查，不是估算）；
2. **每个阈值的模拟结果**：阈值取自 `--thresholds`，记录铺开后的块数/字符/
   新增了哪些小节。阈值是 `min_section_score`，`skip_score` 默认取线上配置
   （`--skip-score` 可覆盖；注意方向：分数高于它就不铺，调低只会让回填更少）；
3. **（可选）答案评估**：给了 `--answer` 且题面带 `facts` 时，按每个阈值真跑一次
   问答，算 facts 的命中率。没有 facts 就不做评判——宁可缺一列，也不要用
   「答案看起来更长」冒充「答案更好」。

输出是一张逐题的分数表 + 一张跨题汇总表，`--out` 另存 JSON 供后续分析。

两个口径必须交代
----------------
- **检索跟线上同一条多查询路径**：`KB_MULTI_QUERY_ENABLED` 开启时，脚本与管线
  一样调用 `QueryRewriter.rewrite_for_kb` 拆子问题，并把改写结果传给
  `KBRetrievalService.retrieve(..., queries=...)`；实际生效的开关与改写查询
  逐题记录在输出报告里（`runtime_config` / `rewritten_queries`），不再靠推断。
- **只改内存里的 settings**：`--answer` 需要按不同阈值跑，脚本会临时改
  `KB_SECTION_EXPAND_MIN_SECTION_SCORE` 并在结束时还原。不写 `.env`、不影响
  正在运行的服务进程（各自独立的内存）。

用法（生产容器内）
------------------
    python scripts/collect_section_scores.py --questions /tmp/q.json
    python scripts/collect_section_scores.py --questions /tmp/q.json --answer --out /tmp/s.json
    python scripts/collect_section_scores.py --q "备份怎么恢复？" --kb <kb_id> --answer

题目文件：

    {
      "kb_ids": ["b3bad7b2-..."],
      "thresholds": [0.0, 0.3, 0.4, 0.5, 0.6],
      "questions": [
        {"question": "数据库备份怎么恢复？恢复后要确认什么？",
         "facts": ["restore.sh", "停写", "rag:semcache", "EMBEDDING_DIMENSION"]}
      ]
    }

`facts` 是「答对就必须出现」的短字符串（大小写、空白、标点不敏感），
一般取文档原文里的关键词或命令，不要写整句——整句只在逐字复述时命中。

退出码：0 全部完成 / 1 有题目失败（其余仍会输出）/ 2 输入或前置条件不满足
"""

import argparse
import asyncio
import hashlib
import json
import math
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

# 将 backend 目录加入路径，以便导入 src 模块（沿用 scripts/ 下其他脚本的约定）
BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_DIR)

from src.config import settings  # noqa: E402
from src.services.chunk_expand import section_prefix  # noqa: E402

COLLECTOR_VERSION = "m3-03b-2"
VALID_SOURCE_KINDS = ("real", "synthetic", "historical_replay")
DEFAULT_THRESHOLDS = [0.0, 0.2, 0.3, 0.4, 0.5, 0.6]
# 样本少于这个数就不给「推荐阈值」——那是把观察冒充结论
MIN_SAMPLE_FOR_RECOMMENDATION = 5
# 覆盖率差距在这个范围内视为「一样好」，再比字符数
COVERAGE_TOLERANCE = 0.05

_NON_WORD = re.compile(r"[^\w\u4e00-\u9fff]+", re.UNICODE)
# 中文数字归一用：单字数词、单位、可转换的连续数词串
_CJK_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3,
    "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_CJK_UNITS = {"十": 10, "百": 100, "千": 1000}
_CJK_NUM_RUN = re.compile(r"[零〇一二两三四五六七八九十百千]+")


class InputError(RuntimeError):
    """输入不成立：缺题、缺 facts、阈值写错等，继续跑只会产出误导性的数字。"""


# --------------------------------------------------------------------------- #
# 纯函数（可单测，不碰网络与数据库）
# --------------------------------------------------------------------------- #
def stable_question_id(question: str) -> str:
    """无显式题号时的稳定回退标识；仅作为身份键，不替代显式 question_id。"""
    digest = hashlib.sha256((question or "").strip().encode("utf-8")).hexdigest()[:16]
    return f"q-{digest}"


def valid_coverage(value: Any) -> Optional[float]:
    """仅接受有限且在 [0, 1] 内的数值覆盖率；其余一律视为无效。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0.0 or number > 1.0:
        return None
    return number


def _run_path_from_runtime(runtime: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """提取真实触发路径证据：改写查询、重排分支、分数来源、缓存/生成失败。"""
    if not isinstance(runtime, dict):
        return {}
    keys = (
        "rewritten_queries",
        "multi_query_enabled",
        "multi_query_attempted",
        "multi_query_rewrite_error",
        "multi_query_rerank_max_subquery",
        "rerank_enabled",
        "rerank_top_k",
        "rerank_branch",
        "rerank_candidates",
        "score_sources",
        "rerank_fallback",
        "semantic_cache_hit",
        "generation_failed",
    )
    return {key: runtime.get(key) for key in keys if key in runtime}


def normalize(text: str) -> str:
    """归一化到「只比字面」的形式：NFKC + 小写 + 去标点空白 + 中文数字归一。

    为什么去掉标点：文档里写 `清空 `rag:semcache:*``，答案里常写成
    「清空 rag:semcache 缓存」，冒号星号的有无不该决定这条 fact 算不算命中。

    为什么归一中文数字：`3 种字符类型` 与「三种不同类型的字符」是同一个意思，
    纯粹的字面比对会把它判成没答对（2026-11-26 实测：两道题的覆盖率被这条低估）。
    只转换**独立成数**的写法——单字（三 → 3）或含单位（十三 → 13、二十三 → 23）；
    「三四种」这类多字无单位的模糊写法保持原样，避免把相邻数字并成一个数。
    NFKC 顺带折叠全角数字与括号。
    """
    s = unicodedata.normalize("NFKC", text or "").lower()
    return _CJK_NUM_RUN.sub(_cjk_num_to_digits, _NON_WORD.sub("", s))


def _cjk_num_to_digits(match: "re.Match[str]") -> str:
    run = match.group(0)
    if len(run) == 1:
        if run in _CJK_UNITS:  # 「十种」也要能和「10 种」对上
            return str(_CJK_UNITS[run])
        value = _CJK_DIGITS.get(run)
        return str(value) if value is not None else run
    if not any(ch in _CJK_UNITS for ch in run):
        return run
    value = _parse_cjk_number(run)
    return str(value) if value is not None else run


def _parse_cjk_number(run: str) -> Optional[int]:
    """把 `十三` / `二十三` / `一百二十` 这类带单位的写法解析成整数。"""
    total = 0
    section = 0
    has_unit = False
    for ch in run:
        if ch in _CJK_DIGITS:
            section = _CJK_DIGITS[ch]
        elif ch in _CJK_UNITS:
            has_unit = True
            section = (section or 1) * _CJK_UNITS[ch]
            total += section
            section = 0
        else:
            return None
    if not has_unit:
        return None
    return total + section


def fact_coverage(
    answer: str,
    facts: Sequence[str],
) -> Dict[str, Any]:
    """答案命中了多少条 fact。

    Returns:
        `{"ratio": 0~1, "matched": [...], "missing": [...]}`；facts 为空时 ratio 为 0
        且 matched/missing 都为空 —— 调用方应据此跳过评判，而不是把 0 当成「答错」。
    """
    flat = normalize(answer)
    matched, missing = [], []
    for fact in facts:
        (matched if normalize(fact) and normalize(fact) in flat else missing).append(fact)
    total = len(matched) + len(missing)
    return {
        "ratio": round(len(matched) / total, 3) if total else 0.0,
        "matched": matched,
        "missing": missing,
    }


def load_questions(
    path: Optional[str],
    inline: Sequence[str],
    kb_ids: Sequence[str],
) -> Tuple[List[Dict[str, Any]], List[str], List[float]]:
    """读题目文件或命令行题目，返回 (题目列表, 默认 kb_ids, 阈值列表)。

    题目项统一成 `{"question", "kb_ids", "facts"}`；kb_ids 逐题覆盖文件级默认值，
    文件级再覆盖命令行。阈值以文件里的 `thresholds` 为准（没有就用默认扫描）。
    """
    payload: Dict[str, Any] = {}
    if path:
        raw = Path(path).read_text(encoding="utf-8")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as e:
            raise InputError(f"题目文件不是合法 JSON：{path}（{e}）") from e
        if isinstance(payload, list):  # 允许直接给数组
            payload = {"questions": payload}
        if not isinstance(payload, dict):
            raise InputError("题目文件应为对象或数组")

    items: List[Dict[str, Any]] = list(payload.get("questions") or [])
    for q in inline:
        items.append({"question": q})
    if not items:
        raise InputError("没有题目：用 --questions 给文件，或用 --q 逐条给")

    default_kb = [str(x) for x in (payload.get("kb_ids") or list(kb_ids))]
    out: List[Dict[str, Any]] = []
    for i, item in enumerate(items, 1):
        if isinstance(item, str):
            item = {"question": item}
        question = (item.get("question") or "").strip()
        if not question:
            raise InputError(f"第 {i} 题缺少 question")
        facts = item.get("facts") or []
        if not isinstance(facts, list) or any(not isinstance(f, str) for f in facts):
            raise InputError(f"第 {i} 题的 facts 必须是字符串数组")
        explicit_id = str(
            item.get("question_id") or item.get("id") or item.get("question_key") or ""
        ).strip()
        out.append(
            {
                "question_id": explicit_id or stable_question_id(question),
                "question": question,
                "kb_ids": [str(x) for x in (item.get("kb_ids") or default_kb)],
                "facts": [f for f in facts if f.strip()],
            }
        )

    thresholds = payload.get("thresholds") or DEFAULT_THRESHOLDS
    try:
        parsed = sorted({float(t) for t in thresholds})
    except (TypeError, ValueError) as e:
        raise InputError(f"thresholds 必须是数字数组：{thresholds}") from e
    if any(t < 0 or t > 1 for t in parsed):
        raise InputError("thresholds 应在 0~1 之间（它就是重排分的下限）")
    return out, default_kb, parsed


def section_table(docs: Sequence[Any]) -> Tuple[List[Dict[str, Any]], int]:
    """把命中块按「二级小节」归档，返回 (小节列表, 无法归类的块数)。

    父块分数取节内**原始命中块**的最高重排分：邻块回填会复制父块分数，让它一起
    参与取最大值不改变结果，但统计「命中几个块」时必须区分，否则会以为一节命中了
    五六块，其实只有一块带进来四个邻块。
    """
    buckets: Dict[Tuple[str, str], Dict[str, Any]] = {}
    unclassified = 0
    for d in docs:
        meta = d.metadata
        doc_id = str(meta.get("document_id") or "")
        prefix = section_prefix(str(meta.get("heading_path") or ""))
        if not doc_id or not prefix:
            unclassified += 1
            continue
        key = (doc_id, prefix)
        row = buckets.setdefault(
            key,
            {
                "document_id": doc_id,
                "prefix": prefix,
                # 名字取**小节**（H2）本身，不是命中块的 H3：这个桶代表整节，
                # 用 H3 命名会让人以为「4.1 恢复顺序」有 0.34 分，其实是「4. 恢复」这一节。
                "title": prefix.split(" > ")[-1],
                "children": set(),
                "score": 0.0,
                "hits": [],
                "originals": 0,
                "inherited": 0,
                "chars": 0,
            },
        )
        child = str(meta.get("heading_path") or "").split(" > ")[-1]
        if child and child != row["title"]:
            row["children"].add(child)
        idx = meta.get("chunk_index")
        if idx is not None:
            row["hits"].append(int(idx))
        row["chars"] += len(d.page_content or "")
        if meta.get("neighbor_expand") or meta.get("section_expand"):
            row["inherited"] += 1
        else:
            row["originals"] += 1
            row["score"] = max(row["score"], float(meta.get("rerank_score") or 0.0))

    rows = list(buckets.values())
    for row in rows:
        row["hits"].sort()
        row["children"] = sorted(row["children"])
        row["score"] = round(row["score"], 3)
    rows.sort(key=lambda r: (-r["score"], r["prefix"]))
    return rows, unclassified


def _sim_at(sims: Dict[Any, Any], t: float) -> Optional[Dict[str, Any]]:
    """按阈值取单元格，兼容 JSON 回放时的字符串键。

    实时运行时键是 float；`json.load` 之后同一份报告里的键会变成 "0.4"。
    不做这个兼容，回放历史报告会把所有阈值判成同一个空签名，合并成一整组。
    """
    cell = sims.get(t)
    if cell is None:
        cell = sims.get(str(t))
    return cell


def pool_thresholds(
    records: Sequence[Dict[str, Any]],
    thresholds: Sequence[float],
) -> List[Dict[str, Any]]:
    """把「上下文完全相同」的阈值合并成一组，并把组内所有运行合并计算覆盖率。

    为什么必须合并：0.40 与 0.50 在这批题上产出的块数、字符、新增小节逐一相同，
    也就是说它们对模型是**同一个输入**。分开算时 0.40 得 0.717、0.50 得 0.778，
    差异全部来自生成抽样——合并 6 次运行后是 0.747，这才是这两个阈值共同的真值。

    合并还有第二个好处：同一组内轮次翻倍，噪声按 sqrt 收缩。
    """
    def _sig(t: float) -> tuple:
        return tuple(
            (r["question"], s["chunks"], s["chars"], tuple(s["added_sections"]))
            for r in records
            for s in [_sim_at(r["simulations"], t)]
            if s
        )

    buckets: Dict[tuple, List[float]] = {}
    for t in thresholds:
        buckets.setdefault(_sig(t), []).append(t)

    out: List[Dict[str, Any]] = []
    for members in buckets.values():
        runs: List[float] = []
        chars: List[int] = []
        for t in members:
            for r in records:
                s = _sim_at(r["simulations"], t)
                if not s:
                    continue
                runs.extend(s.get("coverage_runs") or [])
                chars.append(int(s.get("chars") or 0))
        out.append(
            {
                "thresholds": sorted(members),
                "runs": len(runs),
                "coverage": round(sum(runs) / len(runs), 3) if runs else None,
                "avg_chars": round(sum(chars) / len(chars)) if chars else None,
            }
        )
    return out


def pick_group(
    groups: Sequence[Dict[str, Any]],
    tolerance: float,
) -> Optional[Dict[str, Any]]:
    """在覆盖率不差于最优（容差内）的组里挑上下文最省的一个；并列取较小阈值。

    「取较小阈值」是保守选择：等价意味着这批题上看不出差别，那就别用更严的那档
    ——更严的阈值在没测到的题上更容易把该铺的小节挡掉。
    """
    scored = [g for g in groups if g.get("coverage") is not None]
    if not scored:
        return None
    best = max(g["coverage"] for g in scored)
    near = [g for g in scored if g["coverage"] >= best - tolerance]
    return min(near, key=lambda g: (g.get("avg_chars") or 0, g["thresholds"][0]))


def summarize(records: Sequence[Dict[str, Any]], thresholds: Sequence[float]) -> List[Dict[str, Any]]:
    """跨题汇总：每个阈值下「平均覆盖率 / 平均块数 / 平均字符」。

    覆盖率只在**有 facts 且跑过答案**的题上平均——把没评估的题按 0 计入，
    会让「题少」看起来像「答得差」。
    """
    out: List[Dict[str, Any]] = []
    for t in thresholds:
        sims = [_sim_at(r["simulations"], t) for r in records]
        sims = [s for s in sims if s]
        covered = [s for s in sims if s.get("coverage") is not None]
        spreads = [
            round((s["coverage_max"] - s["coverage_min"]), 3)
            for s in covered
            if s.get("coverage_max") is not None and s.get("coverage_min") is not None
        ]
        out.append(
            {
                "threshold": t,
                "questions": len(sims),
                "answered": len(covered),
                "avg_coverage": (
                    round(sum(s["coverage"] for s in covered) / len(covered), 3)
                    if covered else None
                ),
                "avg_spread": (
                    round(sum(spreads) / len(spreads), 3) if spreads else None
                ),
                "avg_chunks": (
                    round(sum(s["chunks"] for s in sims) / len(sims), 1) if sims else None
                ),
                "avg_chars": (
                    round(sum(s["chars"] for s in sims) / len(sims)) if sims else None
                ),
            }
        )
    return out


# --------------------------------------------------------------------------- #
# 运行时（碰检索与模型）
# --------------------------------------------------------------------------- #
# 脚本以匿名用户身份跑问答（chain.run 不传 user_id → 管线用 anonymous），
# 只清这一份缓存即可；原先 `rag:semcache:*` 会把线上所有用户的语义缓存一起删光。
EVAL_USER_ID = "anonymous"
EVAL_CACHE_PATTERN = f"rag:semcache:{EVAL_USER_ID}:*"


def clear_semantic_cache(pattern: str = EVAL_CACHE_PATTERN) -> int:
    """清**本脚本评估用户**的语义缓存，返回删除条数。

    不做这一步会拿到**改配置前**的答案和来源（2026-11-23 实测被骗过一轮）：
    每条答案的 `reasoning` 只剩一条 `cache_hit`，看起来像「配置改了没用」。
    只匹配 `rag:semcache:anonymous:*`（评估用户 + kb/model 隔离键），不碰其他
    用户与 `rag:semcache:index:*` 反向索引。
    """
    try:
        import redis

        r = redis.Redis(
            host=settings.redis.REDIS_HOST,
            port=settings.redis.REDIS_PORT,
            db=settings.redis.REDIS_DB,
            password=settings.redis.REDIS_PASSWORD,
        )
        keys = list(r.scan_iter(pattern))
        return int(r.delete(*keys)) if keys else 0
    except Exception as e:  # noqa: BLE001 —— 清不掉就让用户知道，别静默
        print(f"[warn] 清语义缓存失败：{e}", file=sys.stderr)
        return 0


def apply_cli_overrides(args: Any, p: Any = None) -> Dict[str, Any]:
    """先把命令行覆盖写进运行配置，再由 runtime_config_snapshot 记录。

    原实现先记录快照、后覆盖 skip_score，且 --top-k 只影响探针不影响问答链：
    报告会显示「7」，真实生成仍读线上 TOP_K=3。这里统一在采集前应用并记下
    overrides 清单，后续探针与问答链读同一份生效配置。
    """
    p = p or settings.processing
    applied: Dict[str, Any] = {}
    top_k = getattr(args, "top_k", None)
    if top_k is not None:
        p.TOP_K = int(top_k)
        applied["TOP_K"] = int(p.TOP_K)
    skip_score = getattr(args, "skip_score", None)
    if skip_score is not None:
        p.KB_SECTION_EXPAND_SKIP_SCORE = skip_score
        applied["KB_SECTION_EXPAND_SKIP_SCORE"] = skip_score
    return applied


def runtime_config_snapshot(top_k: Optional[int] = None, *, title_gap: Optional[float] = None) -> Dict[str, Any]:
    """记录本次运行真实生效的检索/回填配置（在命令行覆盖应用之后调用）。

    为什么要落盘：报告里的覆盖率差异必须能对应到当时的开关组合（多查询、重排、
    rereank 候选数、子查询重排、回填开关、阈值）。只存 `vars(args)` 会漏掉从
    env/settings 生效的开关；子查询感知重排此前未记录，开/关两份快照完全相同，
    复盘时无法判断两组结果到底差在哪个维度。
    """
    p = settings.processing
    q = settings.search
    actual_top_k = int(top_k if top_k is not None else getattr(p, "TOP_K", 0))
    return {
        "top_k": actual_top_k,
        "kb_enable_hybrid_search": bool(getattr(p, "KB_ENABLE_HYBRID_SEARCH", False)),
        "kb_rerank_enabled": bool(getattr(p, "KB_RERANK_ENABLED", False)),
        "kb_rerank_top_k": getattr(p, "KB_HYBRID_RERANK_TOP_K", None),
        "kb_rerank_provider": getattr(p, "KB_RERANK_PROVIDER", None),
        "kb_rerank_model": getattr(p, "KB_RERANK_MODEL", None),
        "kb_multi_query_enabled": bool(getattr(p, "KB_MULTI_QUERY_ENABLED", False)),
        "kb_multi_query_rerank_max_subquery": bool(
            getattr(p, "KB_MULTI_QUERY_RERANK_MAX_SUBQUERY", False)
        ),
        "kb_multi_query_channel_top_k": getattr(p, "KB_MULTI_QUERY_CHANNEL_TOP_K", None),
        "search_enable_multi_query": bool(getattr(q, "SEARCH_ENABLE_MULTI_QUERY", False)),
        "kb_neighbor_expand_enabled": bool(getattr(p, "KB_NEIGHBOR_EXPAND_ENABLED", False)),
        "kb_section_expand_enabled": bool(getattr(p, "KB_SECTION_EXPAND_ENABLED", False)),
        "kb_table_fold_enabled": bool(getattr(p, "KB_TABLE_FOLD_ENABLED", False)),
        "kb_section_expand_min_section_score": getattr(p, "KB_SECTION_EXPAND_MIN_SECTION_SCORE", None),
        "kb_section_expand_skip_score": getattr(p, "KB_SECTION_EXPAND_SKIP_SCORE", None),
        "kb_section_expand_title_gap": (
            title_gap if title_gap is not None else getattr(p, "KB_SECTION_EXPAND_TITLE_GAP", None)
        ),
        "thresholds": None,
    }


VALID_RERANK_BRANCHES = {"single", "multi_max_subquery"}

# 归因所需的最小观测字段（每轮必须都有；缺任何一项都不能用该轮数据做因果结论）
REQUIRED_ROUND_RUNTIME_FIELDS = (
    "top_k",
    "rewritten_queries",
    "multi_query_enabled",
    "multi_query_attempted",
    "multi_query_rewrite_error",
    "rerank_enabled",
    "rerank_top_k",
    "multi_query_rerank_max_subquery",
    "score_sources",
    "rerank_fallback",
    "rerank_branch",
    "rerank_candidates",
    "generation_failed",
    "semantic_cache_hit",
)

# 归因缺口分类：让「哪类证据缺失」可统计，而不是一长串自由文本
GAP_CATEGORY_RULES = (
    ("missing_fields", ("missing:", "runtime_missing")),
    ("rewrite_failed", ("multi_query_rewrite_failed",)),
    ("no_subquery", ("multi_query_not_effective", "subquery_rerank_not_triggered")),
    ("retrieval_degraded", ("retrieval_degraded", "score_sources_missing")),
    ("rerank_failed", ("rerank_fallback", "rerank_not_executed", "invalid_rerank_candidates")),
    ("generation_failed", ("generation_failed",)),
    ("missing_rounds", ("runtime_runs_missing", "question_failed_missing_rounds", "rounds_incomplete")),
    ("config_mismatch", ("mismatch:", "branch_mismatch")),
    ("semantic_cache", ("semantic_cache_hit",)),
    ("experiment_not_triggered", ("experiment_not_triggered",)),
    ("evidence_contradiction", ("answer_disabled_with_coverage",)),
)


def classify_gap_codes(codes: Sequence[str]) -> List[str]:
    cats: List[str] = []
    for code in codes:
        for category, prefixes in GAP_CATEGORY_RULES:
            if any(code == p or code.startswith(p) for p in prefixes):
                if category not in cats:
                    cats.append(category)
                break
        else:
            if "other" not in cats:
                cats.append("other")
    return cats


def round_attribution_gaps(runtime: Optional[Dict[str, Any]], runtime_config: Dict[str, Any]) -> List[str]:
    """检查一轮实际问答路径记录是否足以支撑实验归因。

    不只比对字段存在与参数一致，还要证明实验动作**确实执行**：
    多查询是否真的拆出子查询、子查询重排是否进入 multi_max_subquery 分支、
    是否走到 dense/RRF 降级、重排是否回退、生成是否失败。
    """
    if not isinstance(runtime, dict):
        return ["runtime_missing"]
    gaps = [
        f"missing:{field}"
        for field in REQUIRED_ROUND_RUNTIME_FIELDS
        if field not in runtime
        or (field != "multi_query_rewrite_error" and runtime.get(field) is None)
    ]
    if runtime.get("semantic_cache_hit") is True:
        gaps.append("semantic_cache_hit")
    if runtime.get("generation_failed") is True:
        gaps.append("generation_failed")

    expected_map = {
        "top_k": "top_k",
        "multi_query_enabled": "kb_multi_query_enabled",
        "rerank_enabled": "kb_rerank_enabled",
        "rerank_top_k": "kb_rerank_top_k",
        "multi_query_rerank_max_subquery": "kb_multi_query_rerank_max_subquery",
    }
    for actual_key, expected_key in expected_map.items():
        if expected_key in runtime_config and runtime.get(actual_key) != runtime_config.get(expected_key):
            gaps.append(f"mismatch:{actual_key}")

    rewritten = runtime.get("rewritten_queries") or []
    subquery_count = len(rewritten) if isinstance(rewritten, list) else 0
    if runtime.get("multi_query_rewrite_error"):
        gaps.append("multi_query_rewrite_failed")
    if runtime_config.get("kb_multi_query_enabled") and subquery_count <= 1:
        gaps.append("multi_query_not_effective")

    sources_raw = runtime.get("score_sources")
    sources = set(sources_raw) if isinstance(sources_raw, (list, tuple)) else set()
    if not sources:
        gaps.append("score_sources_missing")
    if "dense" in sources:
        gaps.append("retrieval_degraded:dense")
    rerank_enabled = bool(runtime_config.get("kb_rerank_enabled"))
    branch = runtime.get("rerank_branch")
    if runtime.get("rerank_fallback") is True or (rerank_enabled and "rrf" in sources):
        gaps.append("rerank_fallback")
    if rerank_enabled:
        # 开关开启 ≠ 重排真的执行：必须看到有效分支与正数候选数，空/未知都算未执行
        if branch not in VALID_RERANK_BRANCHES:
            gaps.append("rerank_not_executed")
        candidates = runtime.get("rerank_candidates")
        if not isinstance(candidates, int) or candidates <= 0:
            gaps.append("invalid_rerank_candidates")

    if runtime_config.get("kb_multi_query_rerank_max_subquery"):
        if subquery_count <= 1:
            gaps.append("subquery_rerank_not_triggered")
        elif rerank_enabled and branch != "multi_max_subquery":
            gaps.append("branch_mismatch:rerank_branch")
    return list(dict.fromkeys(gaps))


def _iter_runtime_runs(record: Dict[str, Any]):
    cells = [("baseline", record.get("baseline"))]
    cells.extend((f"threshold:{t}", cell) for t, cell in (record.get("simulations") or {}).items())
    for label, cell in cells:
        if not isinstance(cell, dict) or cell.get("skipped_expansion"):
            continue
        for idx, runtime in enumerate(cell.get("runtime_runs") or []):
            yield label, idx, runtime


def _planned_rounds(runtime_config: Dict[str, Any]) -> int:
    raw = runtime_config.get("planned_rounds", runtime_config.get("rounds"))
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return 0
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 0


def collect_attribution_gaps(
    records: Sequence[Dict[str, Any]], runtime_config: Dict[str, Any], *, answer_enabled: bool
) -> List[Dict[str, Any]]:
    """从每题/每格的实际问答轮次收集归因缺口。"""
    if not answer_enabled:
        return []
    gaps: List[Dict[str, Any]] = []
    for record in records:
        if record.get("error"):
            gaps.append(
                {
                    "question": record.get("question"),
                    "cell": "question",
                    "round": None,
                    "gaps": ["question_failed_missing_rounds"],
                    "categories": ["missing_rounds"],
                }
            )
            continue
        cells = [("baseline", record.get("baseline"))]
        cells.extend((f"threshold:{t}", cell) for t, cell in (record.get("simulations") or {}).items())
        for label, cell in cells:
            if not isinstance(cell, dict):
                continue
            if cell.get("skipped_expansion"):
                continue
            runtime_runs = cell.get("runtime_runs") or []
            if not runtime_runs:
                if cell.get("coverage") is not None or label == "baseline":
                    gaps.append(
                        {
                            "question": record.get("question"),
                            "cell": label,
                            "round": None,
                            "gaps": ["runtime_runs_missing"],
                            "categories": ["missing_rounds"],
                        }
                    )
                continue
            planned = _planned_rounds(runtime_config)
            if planned > 1 and len(runtime_runs) < planned:
                gaps.append(
                    {
                        "question": record.get("question"),
                        "cell": label,
                        "round": None,
                        "gaps": ["rounds_incomplete"],
                        "categories": ["missing_rounds"],
                    }
                )
            for idx, runtime in enumerate(runtime_runs):
                round_gaps = round_attribution_gaps(runtime, runtime_config)
                if round_gaps:
                    gaps.append(
                        {
                            "question": record.get("question"),
                            "cell": label,
                            "round": idx,
                            "gaps": round_gaps,
                            "categories": classify_gap_codes(round_gaps),
                        }
                    )
    return gaps


def _round_triggers_experiment(runtime: Dict[str, Any], runtime_config: Dict[str, Any]) -> bool:
    """该轮是否确实执行了被评估的实验动作（无降级、非缓存、生成成功）。"""
    if not isinstance(runtime, dict) or runtime.get("generation_failed"):
        return False
    if runtime.get("semantic_cache_hit"):
        return False
    if "dense" in set(runtime.get("score_sources") or []):
        return False
    if runtime.get("rerank_fallback"):
        return False
    rewritten = runtime.get("rewritten_queries") or []
    subquery_count = len(rewritten) if isinstance(rewritten, list) else 0
    if runtime_config.get("kb_multi_query_enabled") and subquery_count <= 1:
        return False
    if runtime_config.get("kb_multi_query_rerank_max_subquery"):
        if subquery_count <= 1 or runtime.get("rerank_branch") != "multi_max_subquery":
            return False
    return round_attribution_gaps(runtime, runtime_config) == []


def summarize_attribution(
    records: Sequence[Dict[str, Any]], runtime_config: Dict[str, Any], *, answer_enabled: bool
) -> Dict[str, Any]:
    """汇总归因缺口 + 真正触发实验的子集；全题结果仍保留在 records 里。"""
    planned_rounds = _planned_rounds(runtime_config)
    if not answer_enabled:
        has_coverage = False
        for record in records:
            cells = [record.get("baseline")]
            cells.extend((record.get("simulations") or {}).values())
            for cell in cells:
                if not isinstance(cell, dict):
                    continue
                if cell.get("coverage") is not None or cell.get("coverage_runs"):
                    has_coverage = True
                    break
                for run in cell.get("round_runs") or []:
                    if isinstance(run, dict) and run.get("coverage") is not None:
                        has_coverage = True
                        break
                if has_coverage:
                    break
            if has_coverage:
                break
        gaps = []
        if has_coverage:
            gaps.append(
                {
                    "question": None,
                    "cell": "answer",
                    "round": None,
                    "gaps": ["answer_disabled_with_coverage"],
                    "categories": ["evidence_contradiction"],
                }
            )
        return {
            "ready": not gaps,
            "gaps": gaps,
            "counts": {"evidence_contradiction": 1} if gaps else {},
            "triggered_questions": [],
            "untriggered_questions": [],
            "triggered_rounds": 0,
            "total_rounds": 0,
            "planned_rounds": planned_rounds,
            "actual_branches": [],
            "actual_candidates": [],
            "experiment_requested": False,
        }
    gaps = collect_attribution_gaps(records, runtime_config, answer_enabled=True)
    experiment_requested = bool(
        runtime_config.get("kb_multi_query_enabled")
        or runtime_config.get("kb_multi_query_rerank_max_subquery")
    )
    counts: Dict[str, int] = {}
    for gap in gaps:
        for cat in gap.get("categories") or classify_gap_codes(gap.get("gaps") or []):
            counts[cat] = counts.get(cat, 0) + 1

    triggered_questions: List[str] = []
    untriggered_questions: List[str] = []
    triggered_rounds = 0
    total_rounds = 0
    branches: set = set()
    candidates: set = set()
    for record in records:
        q_triggered = False
        for _label, _idx, runtime in _iter_runtime_runs(record):
            total_rounds += 1
            if isinstance(runtime, dict):
                if runtime.get("rerank_branch"):
                    branches.add(str(runtime.get("rerank_branch")))
                if isinstance(runtime.get("rerank_candidates"), int):
                    candidates.add(runtime["rerank_candidates"])
                if _round_triggers_experiment(runtime, runtime_config):
                    triggered_rounds += 1
                    q_triggered = True
        if q_triggered:
            triggered_questions.append(str(record.get("question") or ""))
        else:
            untriggered_questions.append(str(record.get("question") or ""))

    if experiment_requested and not triggered_questions:
        if not any(g["cell"] == "question" and "experiment_not_triggered" in g["gaps"] for g in gaps):
            gaps.append(
                {
                    "question": None,
                    "cell": "experiment",
                    "round": None,
                    "gaps": ["experiment_not_triggered"],
                    "categories": ["experiment_not_triggered"],
                }
            )
        counts["experiment_not_triggered"] = counts.get("experiment_not_triggered", 0) + 1

    return {
        "ready": not gaps,
        "gaps": gaps,
        "counts": counts,
        "triggered_questions": triggered_questions,
        "untriggered_questions": untriggered_questions,
        "triggered_rounds": triggered_rounds,
        "total_rounds": total_rounds,
        "planned_rounds": planned_rounds,
        "actual_branches": sorted(branches),
        "actual_candidates": sorted(candidates),
        "experiment_requested": experiment_requested,
    }


def branch_signature(summary: Dict[str, Any]) -> Tuple[Any, ...]:
    """实验组实际执行分支签名：用于判断对照组是否真的走了不同分支。

    只比较实际分支与候选数；完成轮次/触发轮次不同只说明样本量不同，
    不能证明两组实验真的走了不同代码路径（完成 1 轮与 3 轮不是 A/B 差异）。
    """
    return (
        tuple(summary.get("actual_branches") or []),
        tuple(summary.get("actual_candidates") or []),
    )


def branch_groups_distinguishable(summary_a: Dict[str, Any], summary_b: Dict[str, Any]) -> bool:
    """两组（A/B）是否可区分：只有实际分支或候选数不同才算真的做了对照。"""
    return branch_signature(summary_a) != branch_signature(summary_b)


async def raw_hits(
    service,
    question: str,
    kb_ids: Sequence[str],
    top_k: int,
    queries: Optional[Sequence[str]] = None,
):
    """取「未经任何回填」的原始命中：临时关掉两个回填开关走线上检索入口。

    为什么不信手调 search_hybrid：线上还有混合/稠密回退、wiki 退池、TOP_K 截断
    这些行为，自己拼一遍就会和线上漂移。这里只把补丁关掉，其余完全同一条路
    （包含多查询：调用方传入与线上相同方式改写出的 ``queries``）。
    """
    p = settings.processing
    snapshot = (p.KB_NEIGHBOR_EXPAND_ENABLED, p.KB_SECTION_EXPAND_ENABLED, p.TOP_K)
    p.KB_NEIGHBOR_EXPAND_ENABLED = False
    p.KB_SECTION_EXPAND_ENABLED = False
    p.TOP_K = top_k
    try:
        kwargs: Dict[str, Any] = {"kb_ids": list(kb_ids) or None}
        if queries and len(queries) > 1:
            kwargs["queries"] = list(queries)
        return await service.retrieve(question, **kwargs)
    finally:
        p.KB_NEIGHBOR_EXPAND_ENABLED, p.KB_SECTION_EXPAND_ENABLED, p.TOP_K = snapshot


async def resolve_kb_queries(question: str, rewriter: Any) -> List[str]:
    """复现管线多查询改写：仅当 KB_MULTI_QUERY_ENABLED 开启时调用 rewrite_for_kb。

    返回实际传给检索的查询列表（首项始终是原问题；失败/关闭/未拆出子问题时
    长度为 1，即退回单查询）。调用方把返回值原样记录到报告，避免「以为开了
    多查询，其实改写为空或开关没开」的误读。
    """
    if not getattr(settings.processing, "KB_MULTI_QUERY_ENABLED", False):
        return [question]
    if rewriter is None:
        return [question]
    try:
        rewritten = await rewriter.rewrite_for_kb(question)
        if rewritten and len(rewritten) > 1:
            return [str(q) for q in rewritten]
    except Exception as exc:  # noqa: BLE001 —— 与管线一致：改写失败回退单查询
        print(f"[warn] 多查询改写失败，回退单查询：{exc}", file=sys.stderr)
    return [question]


async def section_sizes(vs, rows: Sequence[Dict[str, Any]]) -> Dict[Tuple[str, str], Dict[str, int]]:
    """按 heading 前缀查每个小节在文档里的真实块数与字符数。

    这是「铺开会带来多少上下文」的分母：只统计命中块数会严重低估——实测 §4 命中
    2 块，整节却有 6 块 2255 字符。
    """
    pairs = [(r["document_id"], r["prefix"]) for r in rows]
    try:
        fetched = await vs.milvus_service.fetch_chunks_by_heading_prefix(pairs)
    except Exception as e:  # noqa: BLE001 —— 采集脚本，查不到就标缺失
        print(f"[warn] 查小节块数失败：{e}", file=sys.stderr)
        return {}
    tally: Dict[Tuple[str, str], Dict[str, int]] = {}
    for item in fetched:
        key = (
            str(item.get("document_id") or ""),
            section_prefix(str(item.get("heading_path") or "")),
        )
        slot = tally.setdefault(key, {"chunks": 0, "chars": 0})
        slot["chunks"] += 1
        slot["chars"] += len(item.get("content") or "")
    return tally


async def simulate(vs, docs, threshold: float, p, query=None, title_gap=None) -> Dict[str, Any]:
    """按某个小节分数下限模拟一次整节回填，返回上下文规模与新增小节。

    `title_gap` 透传给 `expand_sections`：带上它就是「开了子节标题闸门」的那一档，
    不带就是现状。脚本不把它做成扫描维度——两个维度一起扫会让组合数翻倍，而
    闸门的正确用法是「开关前后各跑一遍同批题」。
    """
    out = await vs.expand_sections(
        list(docs),
        budget_chars=p.KB_SECTION_EXPAND_BUDGET_CHARS,
        max_sections=p.KB_SECTION_EXPAND_MAX_SECTIONS,
        max_distance=p.KB_SECTION_EXPAND_MAX_DISTANCE,
        skip_score=p.KB_SECTION_EXPAND_SKIP_SCORE,
        min_section_score=threshold,
        query=query,
        title_gap=title_gap,
    )
    added = [d for d in out if d.metadata.get("section_expand")]
    # 只留小节名（H2）：完整 heading_path 会把 H1 顶到前面，截断后看不出补的是哪一节
    sections = sorted(
        {
            (section_prefix(str(d.metadata.get("heading_path") or "")) or "（未分级）").split(" > ")[-1]
            for d in added
        }
    )
    return {
        "chunks": len(out),
        "chars": sum(len(d.page_content or "") for d in out),
        "added_chunks": len(added),
        "added_sections": sections,
        "coverage": None,
        "answer_len": None,
        "elapsed_s": None,
    }


def aggregate_runs(
    per_run: Sequence[Dict[str, Any]],
    facts: Sequence[str],
) -> Dict[str, Any]:
    """把同一格的多次运行合并成「平均覆盖率 + 完整逐轮明细 + 每个 fact 的命中率」。

    保留原聚合统计（coverage/coverage_runs/coverage_min/coverage_max/fact_hit_rate/
    unstable_facts/answer_len/elapsed_s/failed_runs/total_runs/runtime_runs），同时新增
    `round_runs`：逐轮保留真实轮号、执行状态、覆盖率、实际运行配置（runtime）与真实
    触发路径（run_path）。失败轮不再被压缩掉，后续转换器按真实轮号配对，不会把
    「第 1 轮失败、第 2 轮未命中」误配成有效改善。

    覆盖率只接受有限且落在 [0, 1] 的数值；非法值单独标记 status=invalid，
    不参与命中/未命中统计，避免负数、NaN、Inf 或 >1 被误判为 hit。
    """
    if not per_run:
        raise ValueError("aggregate_runs 需要至少一次运行结果")
    total = len(per_run)
    round_runs: List[Dict[str, Any]] = []
    ok_runs: List[Dict[str, Any]] = []
    ok_covs: List[float] = []
    failed_count = 0
    invalid_count = 0
    not_run_count = 0
    for index, run in enumerate(per_run, 1):
        raw_round = run.get("round")
        if isinstance(raw_round, bool) or not isinstance(raw_round, int) or raw_round < 1:
            round_number = index
        else:
            round_number = raw_round
        runtime = run.get("runtime") if isinstance(run.get("runtime"), dict) else None
        run_path = _run_path_from_runtime(runtime)
        if run.get("failed"):
            failed_count += 1
            round_runs.append(
                {
                    "round": round_number,
                    "status": "failed",
                    "coverage": None,
                    "error": str(run.get("error") or ""),
                    "elapsed_s": run.get("elapsed_s"),
                    "runtime": runtime,
                    "run_path": run_path,
                }
            )
            continue
        raw_coverage = run.get("coverage")
        if raw_coverage is None:
            not_run_count += 1
            round_runs.append(
                {
                    "round": round_number,
                    "status": "not_run",
                    "coverage": None,
                    "reason": str(run.get("reason") or "缺少覆盖率记录"),
                    "elapsed_s": run.get("elapsed_s"),
                    "runtime": runtime,
                    "run_path": run_path,
                }
            )
            continue
        coverage = valid_coverage(raw_coverage)
        if coverage is None:
            invalid_count += 1
            round_runs.append(
                {
                    "round": round_number,
                    "status": "invalid",
                    "coverage": None,
                    "reason": f"无效覆盖率：{raw_coverage!r}",
                    "elapsed_s": run.get("elapsed_s"),
                    "runtime": runtime,
                    "run_path": run_path,
                }
            )
            continue
        ok_runs.append(run)
        ok_covs.append(coverage)
        round_runs.append(
            {
                "round": round_number,
                "status": "completed",
                "coverage": coverage,
                "matched": list(run.get("matched") or []),
                "missing": list(run.get("missing") or []),
                "elapsed_s": run.get("elapsed_s"),
                "runtime": runtime,
                "run_path": run_path,
            }
        )

    if not ok_runs:
        out: Dict[str, Any] = {
            "coverage": None,
            "coverage_runs": [],
            "coverage_min": None,
            "coverage_max": None,
            "fact_hit_rate": {},
            "unstable_facts": [],
            "answer_len": None,
            "elapsed_s": round(sum(float(r.get("elapsed_s") or 0.0) for r in per_run), 1),
            "failed_runs": failed_count,
            "invalid_runs": invalid_count,
            "not_run_runs": not_run_count,
            "total_runs": total,
            "round_runs": round_runs,
        }
    else:
        n = len(ok_runs)
        rates = {
            f: round(sum(1 for r in ok_runs if f in (r.get("matched") or [])) / n, 2)
            for f in facts
        }
        out = {
            "coverage": round(sum(ok_covs) / n, 3),
            "coverage_runs": ok_covs,
            "coverage_min": min(ok_covs),
            "coverage_max": max(ok_covs),
            "fact_hit_rate": rates,
            # 介于 0 和 1 之间 = 有时命中有时不命中，最该被看见的那类
            "unstable_facts": [f for f, v in rates.items() if 0 < v < 1],
            "answer_len": round(sum(int(r.get("answer_len") or 0) for r in ok_runs) / n),
            "elapsed_s": round(sum(float(r.get("elapsed_s") or 0.0) for r in per_run), 1),
            "failed_runs": failed_count,
            "invalid_runs": invalid_count,
            "not_run_runs": not_run_count,
            "total_runs": total,
            "round_runs": round_runs,
        }
    runtime_runs = [r.get("runtime") for r in per_run if isinstance(r.get("runtime"), dict)]
    if runtime_runs:
        out["runtime_runs"] = runtime_runs
    return out


async def answer_with_threshold(
    chain,
    question: str,
    kb_ids: Sequence[str],
    threshold: Optional[float],
    facts: Sequence[str],
    *,
    expand: bool = True,
    title_gap: Optional[float] = None,
    round_number: Optional[int] = None,
) -> Dict[str, Any]:
    """按指定阈值真跑一次问答（`expand=False` 时不回填，作为基准）。

    临时改内存里的 `KB_SECTION_EXPAND_MIN_SECTION_SCORE` 并强制开启整节回填：
    要衡量「这个阈值下的答案」，就得让线上那条路真的按这个阈值走。

    为什么必须有 `expand=False` 的基准：小节分数普遍在 0.8 以上时，0~0.5 的所有阈值
    都放行，四行结果一模一样——看起来「阈值无所谓」，其实是**对照组缺失**。
    没有基准就回答不了「回填让答案变好还是变坏」，只能看到「都一样」。
    """
    p = settings.processing
    snapshot = (
        p.KB_SECTION_EXPAND_ENABLED,
        p.KB_SECTION_EXPAND_MIN_SECTION_SCORE,
        p.KB_SECTION_EXPAND_TITLE_GAP,
    )
    p.KB_SECTION_EXPAND_ENABLED = expand
    p.KB_SECTION_EXPAND_TITLE_GAP = title_gap
    if threshold is not None:
        p.KB_SECTION_EXPAND_MIN_SECTION_SCORE = threshold
    clear_semantic_cache()
    started = time.time()
    runtime_holder: Dict[str, Any] = {}
    failed = False
    failure_error: Optional[str] = None
    try:
        try:
            answer, _sources, _meta, _type = await chain.run(
                question,
                kb_ids=list(kb_ids) or None,
                deep_thinking="off",
                runtime_holder=runtime_holder,
            )
        except Exception as exc:  # noqa: BLE001 —— 生成失败必须单独计数，不能当低覆盖答案
            from src.services.rag_chain import GenerationFailedError

            if not isinstance(exc, GenerationFailedError):
                raise
            failed = True
            failure_error = str(exc)
            answer = exc.partial_answer or ""
            runtime_holder.setdefault("generation_failed", True)
            runtime_holder.setdefault("generation_error", failure_error)
    finally:
        (
            p.KB_SECTION_EXPAND_ENABLED,
            p.KB_SECTION_EXPAND_MIN_SECTION_SCORE,
            p.KB_SECTION_EXPAND_TITLE_GAP,
        ) = snapshot
    cov = None if failed else fact_coverage(answer, facts)
    runtime = {
        "top_k": int(p.TOP_K),
        "multi_query_enabled": bool(p.KB_MULTI_QUERY_ENABLED),
        "multi_query_rerank_max_subquery": bool(
            getattr(p, "KB_MULTI_QUERY_RERANK_MAX_SUBQUERY", False)
        ),
        "rerank_enabled": bool(p.KB_RERANK_ENABLED),
        "rerank_top_k": p.KB_HYBRID_RERANK_TOP_K,
        "section_expand_enabled": bool(expand),
        "section_expand_title_gap": title_gap,
        "section_expand_skip_score": p.KB_SECTION_EXPAND_SKIP_SCORE,
        "section_expand_min_section_score": threshold,
    }
    runtime.update(runtime_holder)
    runtime.setdefault("generation_failed", failed)
    if failed:
        result: Dict[str, Any] = {
            "coverage": None,
            "matched": [],
            "missing": list(facts),
            "answer_len": len(answer or ""),
            "elapsed_s": round(time.time() - started, 1),
            "failed": True,
            "error": failure_error,
            "runtime": runtime,
            "run_path": _run_path_from_runtime(runtime),
        }
        if round_number is not None:
            result["round"] = round_number
        return result
    result = {
        "coverage": cov["ratio"],
        "matched": cov["matched"],
        "missing": cov["missing"],
        "answer_len": len(answer or ""),
        "elapsed_s": round(time.time() - started, 1),
        "failed": False,
        "runtime": runtime,
        "run_path": _run_path_from_runtime(runtime),
    }
    if round_number is not None:
        result["round"] = round_number
    return result


async def answer_averaged(
    chain,
    question: str,
    kb_ids: Sequence[str],
    threshold: Optional[float],
    facts: Sequence[str],
    rounds: int,
    *,
    expand: bool = True,
    title_gap: Optional[float] = None,
) -> Dict[str, Any]:
    """同一格跑 `rounds` 次取平均；每次都先清语义缓存，否则第二次起拿到的是缓存答案。

    不清缓存时重复运行会得到**完全相同**的答案，方差恒为 0，
    「多次取平均」就变成了自欺欺人——所以清缓存这一步由 `answer_with_threshold` 负责，
    这里只是把同一格多跑几次再聚合。
    """
    per_run = [
        await answer_with_threshold(
            chain, question, kb_ids, threshold, facts,
            expand=expand, title_gap=title_gap, round_number=index,
        )
        for index in range(1, max(1, rounds) + 1)
    ]
    return aggregate_runs(per_run, facts)


def _cov_text(cell: Dict[str, Any]) -> str:
    """把覆盖率渲染成「均值(最小值~最大值)」；多次运行不一致时才显示区间。

    只显示均值会把「三次里有一次掉到 0.33」藏起来，而那种不稳定恰恰是
    选阈值时最该看的东西。
    """
    if cell.get("coverage") is None:
        return "-"
    text = f"{cell['coverage']:.2f}"
    lo, hi = cell.get("coverage_min"), cell.get("coverage_max")
    if lo is not None and hi is not None and abs(hi - lo) > 1e-9:
        text += f"({lo:.2f}~{hi:.2f})"
    return text


def format_summary_row(row: Dict[str, Any]) -> str:
    """单行阈值汇总；缺失指标显示为 `-`，避免对 None 做数字格式化导致整份报告崩溃。"""
    cov = f"{row['avg_coverage']:.3f}" if row.get("avg_coverage") is not None else "-"
    spread = f"{row['avg_spread']:.2f}" if row.get("avg_spread") is not None else "-"
    chunks = f"{row['avg_chunks']:>6}" if row.get("avg_chunks") is not None else f"{'-':>6}"
    chars = f"{row['avg_chars']:>8}" if row.get("avg_chars") is not None else f"{'-':>8}"
    return (
        f"  {row['threshold']:>5.2f} {row['questions']:>4} {row['answered']:>4}"
        f" {cov:>8} {spread:>6} {chunks} {chars}"
    )


def format_gap_line(gap: Dict[str, Any]) -> str:
    """归因缺口行；question 可能为 None（实验级缺口），切片前必须转成字符串。"""
    question = str(gap.get("question") or "（全局）")[:18]
    return (
        f"    - {question} / {gap.get('cell')} / "
        f"round={gap.get('round')}: {', '.join(gap.get('gaps') or [])}"
    )


def print_question(idx: int, record: Dict[str, Any]) -> None:
    print(f"\n=== Q{idx} {record['question']}")
    rewritten = record.get("rewritten_queries") or []
    if len(rewritten) > 1:
        print(
            f"    多查询（{len(rewritten)} 条，生效={record.get('multi_query_effective', False)}）: "
            + " | ".join(rewritten)
        )
    top1 = record.get("top1")
    top1_text = f"{top1:.3f}" if isinstance(top1, (int, float)) else "-"
    skip_score = record.get("skip_score")
    if record.get("skip_triggered") and isinstance(skip_score, (int, float)):
        skip_text = f"被跳过（≥{skip_score:.2f}）"
    else:
        skip_text = "会执行"
    print(
        f"    原始命中 {record.get('raw_hits', 0)} 块 / 首块分 {top1_text}"
        f" / 整节回填{skip_text}"
        f" / 无法归类 {record.get('unclassified', 0)} 块"
    )
    if record["error"]:
        print(f"    [FAIL] {record['error']}")
        return
    print(f"    {'小节':<28} {'父块分':>6} {'命中':>4} {'节内块':>6} {'节内字符':>8}")
    for row in record["sections"]:
        size = row.get("section_chunks")
        chars = row.get("section_chars")
        print(
            f"    {row['title'][:26]:<28} {row['score']:>6.3f} {len(row['hits']):>4}"
            f" {(size if size is not None else '-'):>6} {(chars if chars is not None else '-'):>8}"
        )
        if row.get("children"):
            # 这一节里实际命中了哪些 H3：判定「该不该铺」时要看它，
            # 分数只说明整节相关，不说明铺开的是 4.1 还是 4.2
            print(f"      └ {'、'.join(row['children'])[:64]}")
    print(f"    {'阈值':>5} {'块':>4} {'字符':>6} {'新增':>4}  新增小节 / 覆盖率")
    bl = record.get("baseline")
    if bl:
        print(f"    {'基准':>5} {bl['chunks']:>4} {bl['chars']:>6} {0:>4}  （不回填） {_cov_text(bl)}")
    for t in record["threshold_order"]:
        s = record["simulations"][t]
        secs = "、".join(s["added_sections"]) if s["added_sections"] else "（无）"
        print(f"    {t:>5.2f} {s['chunks']:>4} {s['chars']:>6} {s['added_chunks']:>4}  {secs[:46]} {_cov_text(s)}")


async def main_async(args) -> int:
    questions, default_kb, thresholds = load_questions(args.questions, args.q, args.kb)
    question_file_meta: Dict[str, Any] = {}
    if args.questions:
        try:
            raw_questions = json.loads(Path(args.questions).read_text(encoding="utf-8"))
            if isinstance(raw_questions, dict):
                for key in (
                    "dataset",
                    "dataset_version",
                    "question_set",
                    "question_set_version",
                    "version",
                ):
                    if raw_questions.get(key) is not None:
                        question_file_meta[key] = raw_questions[key]
        except (OSError, json.JSONDecodeError):
            question_file_meta = {}
    title_gap = args.title_gap
    if not default_kb and any(not q["kb_ids"] for q in questions):
        raise InputError("没有 kb_ids：用 --kb 或题目文件的 kb_ids 指定知识库，避免全库检索")
    if args.answer and any(not q["facts"] for q in questions):
        raise InputError("--answer 需要每题都给 facts（没有参照就无法判断「答案是否变好」）")

    from src.services.kb_retrieval_service import KBRetrievalService
    from src.services.model_manager import model_manager
    from src.services.query_rewriter import QueryRewriter
    from src.services.vector_store import VectorStoreManager

    # 与 reingest 脚本同一个坑：脚本进程不复用 Web 进程的在线 registry，
    # 不先加载 DB 配置就会退回 legacy env（2026-11-24 因此灌空过一篇文档）。
    try:
        await model_manager.load_from_db()
    except Exception as e:  # noqa: BLE001
        raise InputError(f"加载数据库模型配置失败：{e}") from e

    vs = await VectorStoreManager.get_instance()
    service = KBRetrievalService(vs)
    kb_rewriter = QueryRewriter()
    p = settings.processing
    # 先应用全部命令行覆盖，再记录配置快照；探针与问答链读同一份生效配置
    overrides = apply_cli_overrides(args, p)
    runtime_config = runtime_config_snapshot(p.TOP_K, title_gap=title_gap)
    runtime_config["thresholds"] = thresholds
    runtime_config["overrides"] = overrides
    runtime_config["planned_rounds"] = max(1, int(args.rounds))
    runtime_config["answer_enabled"] = bool(args.answer)
    runtime_config.update(question_file_meta)
    if "KB_SECTION_EXPAND_SKIP_SCORE" in overrides:
        print(f"  [覆盖] skip_score → {args.skip_score}（默认取线上配置）")
    if "TOP_K" in overrides:
        print(f"  [覆盖] TOP_K → {args.top_k}（默认取线上配置）")
    chain = None
    if args.answer:
        from src.services.rag_chain import RAGChain

        chain = await RAGChain.get_instance(vs)

    print("采集整节回填判据")
    print(
        f"  题数 {len(questions)} / 阈值 {thresholds} / "
        f"答案评估 {'开' if args.answer else '关'}"
        + (f"（每格 {args.rounds} 次取平均）" if args.answer else "")
    )
    print(
        f"  当前配置：TOP_K={runtime_config['top_k']} 预算={p.KB_SECTION_EXPAND_BUDGET_CHARS} "
        f"skip={p.KB_SECTION_EXPAND_SKIP_SCORE} min_section={p.KB_SECTION_EXPAND_MIN_SECTION_SCORE} "
        f"max_distance={p.KB_SECTION_EXPAND_MAX_DISTANCE}"
        + (f" title_gap={title_gap}" if title_gap is not None else "")
    )
    print(
        f"  生效开关：hybrid={runtime_config['kb_enable_hybrid_search']} "
        f"rerank={runtime_config['kb_rerank_enabled']} "
        f"rerank_top_k={runtime_config['kb_rerank_top_k']} "
        f"multi_query={runtime_config['kb_multi_query_enabled']} "
        f"neighbor_expand={runtime_config['kb_neighbor_expand_enabled']}"
    )
    if not args.answer:
        print("  提示：未开 --answer，只采集分数分布；「答案是否变好」这一列会是空的。")

    records: List[Dict[str, Any]] = []
    failures = 0
    for i, item in enumerate(questions, 1):
        record: Dict[str, Any] = {
            "question_id": item.get("question_id"),
            "question": item["question"],
            "kb_ids": item["kb_ids"],
            "facts": item["facts"],
            "rewritten_queries": [item["question"]],
            "multi_query_applied": False,
            "multi_query_effective": False,
            "raw_hits": 0,
            "top1": 0.0,
            "skip_score": p.KB_SECTION_EXPAND_SKIP_SCORE,
            "skip_triggered": False,
            "unclassified": 0,
            "sections": [],
            "simulations": {},
            "baseline": None,
            "threshold_order": list(thresholds),
            "error": None,
        }
        try:
            rewritten_queries = await resolve_kb_queries(item["question"], kb_rewriter)
            record["rewritten_queries"] = rewritten_queries
            record["multi_query_applied"] = len(rewritten_queries) > 1
            record["multi_query_effective"] = bool(
                len(rewritten_queries) > 1
                and getattr(p, "KB_ENABLE_HYBRID_SEARCH", False)
            )
            hits = await raw_hits(
                service,
                item["question"],
                item["kb_ids"],
                args.top_k,
                queries=rewritten_queries if len(rewritten_queries) > 1 else None,
            )
            record["raw_hits"] = len(hits)
            if not hits:
                record["error"] = "检索无命中（这个阈值扫描没有意义）"
                failures += 1
                records.append(record)
                print_question(i, record)
                continue

            score0 = max(float(d.metadata.get("rerank_score") or 0.0) for d in hits)
            record["top1"] = round(score0, 3)
            record["skip_triggered"] = bool(
                p.KB_SECTION_EXPAND_SKIP_SCORE is not None
                and score0 >= p.KB_SECTION_EXPAND_SKIP_SCORE
            )

            # 复现线上顺序：邻块回填 → 整节回填。邻块也要在，否则小节归属和
            # 「命中几块」都与线上不同（线上先补 ±1，再按小节铺开）。
            docs = list(hits)
            if p.KB_NEIGHBOR_EXPAND_ENABLED:
                docs = await vs.expand_neighbors(
                    docs, budget_chars=p.KB_NEIGHBOR_EXPAND_BUDGET_CHARS
                )

            rows, unclassified = section_table(docs)
            record["unclassified"] = unclassified
            sizes = await section_sizes(vs, rows) if rows else {}
            for row in rows:
                size = sizes.get((row["document_id"], row["prefix"])) or {}
                row["section_chunks"] = size.get("chunks")
                row["section_chars"] = size.get("chars")
            record["sections"] = rows

            # 基准：完全不回填（等价于整节回填关闭）。没有这一行，当所有阈值都放行时
            # 四行结果一样，会被误读成「阈值无所谓」，其实是缺了对照组。
            baseline: Dict[str, Any] = {
                "chunks": len(docs),
                "chars": sum(len(d.page_content or "") for d in docs),
                "added_chunks": 0,
                "added_sections": [],
                "coverage": None,
                "answer_len": None,
                "elapsed_s": None,
            }
            if args.answer and item["facts"]:
                baseline.update(
                    await answer_averaged(
                        chain,
                        item["question"],
                        item["kb_ids"],
                        None,
                        item["facts"],
                        args.rounds,
                        expand=False,
                    )
                )
            record["baseline"] = baseline

            for t in thresholds:
                sim = await simulate(vs, docs, t, p, query=item["question"], title_gap=title_gap)
                if args.answer and item["facts"] and not record["skip_triggered"]:
                    sim.update(
                        await answer_averaged(
                            chain,
                            item["question"],
                            item["kb_ids"],
                            t,
                            item["facts"],
                            args.rounds,
                            title_gap=title_gap,
                        )
                    )
                elif args.answer and record["skip_triggered"]:
                    # 首块够高时线上根本不回填，阈值改成什么都不影响结果：
                    # 重跑是浪费，也不能留空——否则汇总的覆盖率只统计了
                    # 「没被 skip 的题」，分母悄悄换人。直接复用基准结果并标注。
                    sim["note"] = "首块分高于 skip，回填未触发，阈值不影响结果"
                    sim["skipped_expansion"] = True
                    if baseline.get("coverage") is not None:
                        for key in (
                            "coverage",
                            "coverage_runs",
                            "coverage_min",
                            "coverage_max",
                            "fact_hit_rate",
                            "unstable_facts",
                            "answer_len",
                            "elapsed_s",
                            "runtime_runs",
                        ):
                            if key in baseline:
                                sim[key] = baseline[key]
                        if isinstance(baseline.get("round_runs"), list):
                            sim["round_runs"] = [
                                {
                                    **run,
                                    "status": "reused",
                                    "original_status": run.get("status"),
                                    "reused_from": "baseline",
                                }
                                if isinstance(run, dict)
                                else run
                                for run in baseline["round_runs"]
                            ]
                record["simulations"][t] = sim
            print_question(i, record)
        except Exception as e:  # noqa: BLE001 —— 单题失败不拖垮整批
            record["error"] = f"{type(e).__name__}: {e}"
            failures += 1
            print_question(i, record)
        records.append(record)

    summary = summarize(records, thresholds)
    print("\n=== 汇总（按阈值）")
    print(
        f"  {'阈值':>5} {'题数':>4} {'评估':>4} {'平均覆盖':>8} {'波动':>6}"
        f" {'平均块':>6} {'平均字符':>8}"
    )
    for row in summary:
        print(format_summary_row(row))

    attribution = summarize_attribution(
        records, runtime_config, answer_enabled=bool(args.answer)
    )
    attribution_gaps = attribution["gaps"]
    attribution_ready = attribution["ready"]
    if not attribution_ready:
        counts_text = "，".join(
            f"{cat}={n}" for cat, n in sorted((attribution.get("counts") or {}).items())
        )
        print(
            f"\n  [warn] 实际问答路径归因证据不完整（{len(attribution_gaps)} 处；{counts_text}），"
            "本次数据只能作描述性记录，不给出阈值推荐或因果结论："
        )
        for gap in attribution_gaps[:5]:
            print(format_gap_line(gap))
        if len(attribution_gaps) > 5:
            print(f"    ... 其余 {len(attribution_gaps) - 5} 处见输出 JSON 的 attribution")
    if args.answer:
        print(
            f"\n  实际触发实验的子集：{len(attribution['triggered_questions'])}/"
            f"{len(records)} 题，实际分支={attribution['actual_branches']}，"
            f"候选数={attribution['actual_candidates']}，"
            f"触发轮次={attribution['triggered_rounds']}/{attribution['total_rounds']}"
        )
    answered = [r for r in summary if r["answered"]]
    sample = max((r["answered"] for r in answered), default=0)

    # 基准行：不回填。必须**只和评估过阈值的题**比——基准跑的是全部题（含被 skip 的），
    # 阈值行只统计有覆盖率的题；分母不同的时候相减，等于把「题不一样」当成「效果不同」。
    evaluated = [
        r for r in records
        if any(s.get("coverage") is not None for s in r["simulations"].values())
    ]
    bl_rows = [
        r["baseline"] for r in evaluated
        if r.get("baseline") and r["baseline"].get("coverage") is not None
    ]
    if bl_rows:
        print(
            f"\n  基准（不回填，同 {len(bl_rows)} 题）: 平均覆盖 "
            f"{sum(r['coverage'] for r in bl_rows) / len(bl_rows):.3f}"
            f" / 平均块 {sum(r['chunks'] for r in bl_rows) / len(bl_rows):.1f}"
            f" / 平均字符 {round(sum(r['chars'] for r in bl_rows) / len(bl_rows))}"
        )
        worse = [
            str(r.get("question") or "")[:18] for r in evaluated
            if r.get("baseline") and r["baseline"].get("coverage") is not None
            and any(
                s.get("coverage") is not None and s["coverage"] < r["baseline"]["coverage"]
                for s in r["simulations"].values()
            )
        ]
        if worse:
            print(
                "  回填后覆盖率低于基准的题：" + "、".join(worse)
                + "（分数高不等于该铺：小节块数多时，铺开只是把答案挤出注意力中心）"
            )
        else:
            print("  没有任何题因回填而低于基准。")

    if answered and args.rounds == 1:
        print(
            "\n  注意：每格只跑了 1 次。实测同一份上下文的覆盖率可差 0.33，"
            "小于这个幅度的差异不可信；要定论请加 --rounds 3。"
        )

    # 上下文等价分组：不同阈值可能在这批题上产出**完全相同**的检索结果。
    # 此时它们之间任何覆盖率差异都只可能来自生成噪声（实测：同一 12 块 2902 字符，
    # 0.4 三次得 0.67、0.5 三次得 1.00/1.00/0.67），拿它选阈值就是把噪声当信号。
    pooled = pool_thresholds(records, thresholds)
    for group in pooled:
        if len(group["thresholds"]) > 1:
            cov = f"{group['coverage']:.3f}" if group["coverage"] is not None else "-"
            print(
                f"\n  阈值 {' / '.join(f'{t:.2f}' for t in group['thresholds'])} "
                "在这批题上产出的上下文完全相同（块数、字符、新增小节一致），"
                f"合并 {group['runs']} 次运行后覆盖 {cov}；"
                "分开比较只会比出抽样噪声。"
            )

    if not answered:
        print("\n没有答案数据，得不出阈值；分数分布见上表。")
    elif not attribution_ready:
        print("\n归因字段不完整：先修复采集/清缓存，再跑同口径对照，本次不推荐阈值。")
    elif sample < MIN_SAMPLE_FOR_RECOMMENDATION:
        print(
            f"\n样本只有 {sample} 题（< {MIN_SAMPLE_FOR_RECOMMENDATION}），**不给推荐阈值**。"
            "这个样本量只能看趋势，换个题就可能反过来。"
        )
    else:
        pick = pick_group(pooled, COVERAGE_TOLERANCE)
        if pick is None:
            print("\n没有可用的分组覆盖率，无法推荐。")
        else:
            names = " / ".join(f"{t:.2f}" for t in pick["thresholds"])
            print(
                f"\n按「上下文等价则合并」后的分组比较（容差 {COVERAGE_TOLERANCE}）："
                f"推荐 {pick['thresholds'][0]:.2f}"
                f"（组内 {names}，合并 {pick['runs']} 次运行覆盖 {pick['coverage']:.3f}、"
                f"平均 {pick['avg_chars']} 字符）。等价时取较小阈值，避免在没测到的题上误挡小节。"
            )

    if args.out:
        source_kind = getattr(args, "source_kind", "real") or "real"
        Path(args.out).write_text(
            json.dumps(
                {
                    "config": vars(args),
                    "runtime_config": runtime_config,
                    "thresholds": thresholds,
                    "records": records,
                    "summary": summary,
                    "attribution": attribution,
                    "collected_at": datetime.now(timezone.utc).isoformat(),
                    "collector_version": COLLECTOR_VERSION,
                    "source": {
                        "kind": source_kind,
                        "origin": "collect_section_scores.py",
                    },
                    "question_set_meta": question_file_meta,
                },
                ensure_ascii=False,
                indent=2,
                default=str,
            ),
            encoding="utf-8",
        )
        print(f"\n报告已写入：{args.out}")

    if failures:
        print(f"\n{failures} 题失败，其余结果仍有效（见各题 [FAIL]）。", file=sys.stderr)
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="采集整节回填的判据：小节父块分数 + 各阈值下的上下文与答案覆盖率",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "题目文件示例：\n"
            '  {"kb_ids": ["<kb_id>"], "thresholds": [0, 0.3, 0.4, 0.5],\n'
            '   "questions": [{"question": "...", "facts": ["restore.sh", "停写"]}]}\n'
        ),
    )
    ap.add_argument("--questions", help="题目 JSON 文件（见上方格式）")
    ap.add_argument("--q", action="append", default=[], help="直接给一道题，可重复")
    ap.add_argument("--kb", action="append", default=[], help="知识库 id，可重复（题面未指定时用）")
    ap.add_argument("--top-k", type=int, default=None, help="检索窗口，默认取线上 TOP_K")
    ap.add_argument(
        "--answer",
        action="store_true",
        help="真跑问答并按 facts 算覆盖率（慢，每题每阈值一次生成）",
    )
    ap.add_argument(
        "--rounds",
        type=int,
        default=1,
        help=(
            "每格跑几次取平均。同一份上下文实测可差 0.33（生成噪声），"
            "要比较相差 0.33 以内的阈值必须 ≥3；每轮都会先清语义缓存"
        ),
    )
    ap.add_argument("--out", help="把完整结果另存为 JSON")
    ap.add_argument(
        "--source-kind",
        choices=VALID_SOURCE_KINDS,
        default="real",
        help="数据来源标记：real（真实采集）/ synthetic（合成）/ historical_replay（历史回放）",
    )
    ap.add_argument(
        "--title-gap",
        type=float,
        default=None,
        help="启用子节标题闸门（如 0.15）。不带则测现状；与不带的那次对比即为该闸门的 A/B",
    )
    ap.add_argument(
        "--skip-score",
        type=float,
        default=None,
        help=(
            "覆盖 KB_SECTION_EXPAND_SKIP_SCORE（默认取线上值）。注意方向：分数**高于**它就不铺，"
            "所以调低是让回填更少发生、调高是让更多题进入回填"
        ),
    )
    return ap


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.top_k is None:
        args.top_k = settings.processing.TOP_K
    try:
        return asyncio.run(main_async(args))
    except InputError as e:
        print(f"[FAIL] {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
