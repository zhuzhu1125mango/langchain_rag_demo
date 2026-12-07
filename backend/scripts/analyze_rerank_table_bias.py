"""重排结构偏置分析：「端口汇总 vs 启动强校验」是个别现象还是大面积问题？

## 背景

2026-11-27 固定改写后，端口题（「开发环境和生产环境的端口分别是多少？」）从 0.58 掉到 0.00。
定性结论是：三条子查询都命中「附录：端口汇总」，但重排把 `6.4.2 启动强校验` 里的
**基础设施端口** 段落打到 0.917 排第一，端口表被压到第三。

在动手改排序之前，这个脚本先回答一个更基本的问题：**「高分窄块顶掉完整表格」是只有
这一题，还是普遍存在？** 如果只有这一题，任何全局的「表格优先」规则都是在拿其他题
的排序换这一题；如果普遍存在，才值得把结构信号写进排序。

## 三件事

1. **目标题的分数分布**：端口题候选池里，「端口汇总」表行 / `6.4.2` 文本块的
   重排分各是多少、名次如何；
2. **24 题的结构偏置面**：每题的 top-1 是表格还是文本、池内最好的表格块分数与
   top-1 的差距（gap），以及 gap ≤ ε 的题数；
3. **策略模拟**：在 24 题上按 ε ∈ {0.01, 0.02, 0.05} 做「分数接近时表格优先」，
   看事实点覆盖率变化 —— 收益/损失各在哪几题。

## 口径

与 `probe_retrieval_stages.py` / `analyze_table_combo.py` 一致：同一批 4 篇文档、
生产切分器（512/64）、BM25 一阶召回（池 20，对应 `KB_HYBRID_SEARCH_TOP_K`）、
同一个 bge-reranker-base（max_length=256，生产同款）。

**只算 BM25 一路**：dense 需要当前 embedding 服务（registry 指向 LM Studio 的
OpenAI 兼容接口），本脚本不替它做决定。目标题的定位问题（表 vs 文本谁分高）不依赖
dense；24 题的覆盖率绝对值会比探针低，但「策略前后差」可用。

## 用法

    cd backend
    HF_HOME=data/model_cache/huggingface .venv/Scripts/python.exe scripts/analyze_rerank_table_bias.py
    # 只跑结构面、不加载重排模型（秒级）：
    .venv/Scripts/python.exe scripts/analyze_rerank_table_bias.py --no-rerank

不进 CI：依赖 1GB 级重排模型。
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from probe_retrieval_stages import (  # noqa: E402
    DEFAULT_DOCS,
    QUESTIONS,
    chunk_docs,
    coverage,
)
from run_channel_ab import (  # noqa: E402
    DEFAULT_RERANK_MODEL,
    build_reranker,
)
from run_eval import build_index, rank_with_index  # noqa: E402
from src.services.table_chunks import (  # noqa: E402
    TABLE_BLOCK,
    TABLE_ROW,
    apply_table_tie_break,
    table_structure_of,
)

BASE_DIR = Path(__file__).resolve().parent.parent.parent

# 失败题：改写后的三条子查询（见 docs/guide/deployment.md §7.16.3）
PORT_QUESTION = {
    "q": "开发环境和生产环境的 PostgreSQL、Milvus、Redis 端口分别是多少？",
    "kind": "detail",
    "facts": ["5433", "5434", "19531", "6380"],
    "subqueries": ["PostgreSQL 端口", "Milvus 端口", "Redis 端口"],
}

TABLE_KINDS = (TABLE_ROW, TABLE_BLOCK)

# 供 _breadth / _policy_sim 复用的 BM25 索引（main 内初始化，避免层层传参）
_INDEX: Tuple = ()
_POOL = 20


def _is_table(item: Dict) -> bool:
    return table_structure_of(item["text"])["kind"] in TABLE_KINDS


def _tag(item: Dict) -> str:
    st = table_structure_of(item["text"])
    return "表格行" if st["kind"] == TABLE_ROW else ("整表" if st["kind"] == TABLE_BLOCK else "文本")


def _score_rows(predict, question: str, ids: Sequence[str], by_id: Dict[str, Dict]) -> List[Tuple[float, str]]:
    texts = [by_id[i]["text"] for i in ids]
    scores = predict(question, texts)
    return sorted(((float(s), i) for s, i in zip(scores, ids)), reverse=True)


def _print_target_section(
    question: str,
    ids: Sequence[str],
    by_id: Dict[str, Dict],
    predict,
) -> None:
    ranked = _score_rows(predict, question, ids, by_id)
    print(f"\n=== 目标题分数分布：{question}")
    print(f"    候选 {len(ranked)} 条（BM25 top20 ∪ 端口表/启动强校验相关块）")
    print(f"  {'分数':>7}  {'结构':<6}{'块 id':<20} heading")
    for score, cid in ranked:
        heading = by_id[cid]["heading_path"].split(" > ")[-1]
        print(f"  {score:>7.4f}  {_tag(by_id[cid]):<6}{cid:<20} {heading}")

    # 明确点名两组：端口表（附录 / §1.2）与 6.4.2 启动强校验
    groups = {
        "端口表（附录：端口汇总）": [cid for _s, cid in ranked if "附录：端口汇总" in by_id[cid]["heading_path"]],
        "端口表（1.2 数据库依赖）": [cid for _s, cid in ranked if "1.2 数据库依赖" in by_id[cid]["heading_path"]],
        "启动强校验（6.4.2）": [cid for _s, cid in ranked if "6.4.2 启动强校验" in by_id[cid]["heading_path"]],
    }
    score_of = {cid: s for s, cid in ranked}
    rank_of = {cid: i + 1 for i, (_s, cid) in enumerate(ranked)}
    print("\n  分组最高分 / 名次：")
    for label, members in groups.items():
        if not members:
            print(f"    {label:<24} 池内无候选")
            continue
        best = max(members, key=lambda c: score_of[c])
        print(
            f"    {label:<24} 最高 {score_of[best]:.4f}（{_tag(by_id[best])} {best}，名次 {rank_of[best]}）"
            f"；组内 {len(members)} 块，最低 {min(score_of[c] for c in members):.4f}"
        )


def _print_subquery_max(
    subqueries: Sequence[str],
    ids: Sequence[str],
    by_id: Dict[str, Dict],
    predict,
) -> None:
    """模拟「候选按子查询分别打分取 max」：复合问句下每个分句各投一票，取最强的那票。"""
    per_query = [dict((cid, s) for s, cid in _score_rows(predict, sub, ids, by_id)) for sub in subqueries]
    max_scores = {cid: max(scores[cid] for scores in per_query) for cid in ids}
    ranked = sorted(max_scores.items(), key=lambda kv: kv[1], reverse=True)
    print(f"\n=== 子查询 max 模拟（{len(subqueries)} 条子查询 × {len(ids)} 候选）")
    for i, (cid, score) in enumerate(ranked[:8], start=1):
        heading = by_id[cid]["heading_path"].split(" > ")[-1]
        print(f"  {i:>2}. {score:>7.4f}  {_tag(by_id[cid]):<6}{cid:<20} {heading}")
    top3 = [cid for cid, _s in ranked[:3]]
    print(f"  top3 结构：{' / '.join(_tag(by_id[c]) for c in top3)}（{', '.join(top3)}）")


def _breadth(questions: List[Dict], corpus: Sequence[Dict], by_id: Dict[str, Dict], predict, eps_list: Sequence[float]) -> Dict:
    """每题：top-1 类型、池内最佳表格块、gap；汇总 gap ≤ ε 的题数。"""
    rows = []
    for item in questions:
        q = item["q"]
        pool = [cid for cid, _ in rank_with_index(*_INDEX, q, _POOL)]  # type: ignore[name-defined]
        ranked = _score_rows(predict, q, pool, by_id)
        top_score, top_id = ranked[0]
        tables = [(s, cid) for s, cid in ranked if _is_table(by_id[cid])]
        best_table = tables[0] if tables else None
        rows.append(
            {
                "question": q,
                "kind": item["kind"],
                "top_kind": table_structure_of(by_id[top_id]["text"])["kind"],
                "top_score": round(top_score, 4),
                "top_id": top_id,
                "best_table_score": round(best_table[0], 4) if best_table else None,
                "best_table_id": best_table[1] if best_table else None,
                "best_table_rank": next((i + 1 for i, (_s, cid) in enumerate(ranked) if cid == best_table[1]), None)
                if best_table
                else None,
                "gap": round(top_score - best_table[0], 4) if best_table else None,
                "n_table_in_pool": len(tables),
            }
        )

    summary = {}
    for eps in eps_list:
        near = [r for r in rows if r["top_kind"] not in TABLE_KINDS and r["gap"] is not None and r["gap"] <= eps]
        summary[f"eps={eps}"] = {
            "top1_is_table": sum(1 for r in rows if r["top_kind"] in TABLE_KINDS),
            "top1_text_with_table_in_pool": sum(
                1 for r in rows if r["top_kind"] not in TABLE_KINDS and r["gap"] is not None
            ),
            "near_tie_text_beats_table": len(near),
            "near_tie_questions": [r["question"] for r in near],
        }
    return {"rows": rows, "summary": summary}


def _policy_sim(questions: List[Dict], corpus: Sequence[Dict], by_id: Dict[str, Dict], predict, eps_list: Sequence[float]) -> Dict:
    """24 题：按分数取 top3（基线）vs 分数接近时表格优先（各 ε）的事实点覆盖率。"""
    scored: Dict[str, List[Tuple[float, str]]] = {}
    for item in questions:
        q = item["q"]
        pool = [cid for cid, _ in rank_with_index(*_INDEX, q, _POOL)]  # type: ignore[name-defined]
        scored[q] = _score_rows(predict, q, pool, by_id)

    def evaluate(eps: float):
        out = {}
        for kind in ("overview", "detail"):
            vals = []
            for item in questions:
                if item["kind"] != kind:
                    continue
                q = item["q"]
                ranked = scored[q]
                if eps <= 0:
                    picked = [cid for _s, cid in ranked[:3]]
                else:
                    picked = [
                        item["id"]
                        for item in apply_table_tie_break(
                            [{"id": cid, "content": by_id[cid]["text"], "rerank_score": s} for s, cid in ranked],
                            score_key="rerank_score",
                            eps=eps,
                        )[:3]
                    ]
                vals.append(coverage([by_id[c]["text"] for c in picked], item["facts"])[0])
            out[kind] = round(statistics.mean(vals), 3) if vals else None
        return out

    base = evaluate(0.0)
    result = {"baseline": base, "by_eps": {}}
    for eps in eps_list:
        cur = evaluate(eps)
        changed = []
        for item in questions:
            q = item["q"]
            ranked = scored[q]
            a = [cid for _s, cid in ranked[:3]]
            b = [
                item["id"]
                for item in apply_table_tie_break(
                    [{"id": cid, "content": by_id[cid]["text"], "rerank_score": s} for s, cid in ranked],
                    score_key="rerank_score",
                    eps=eps,
                )[:3]
            ]
            if a != b:
                ca = coverage([by_id[c]["text"] for c in a], item["facts"])[0]
                cb = coverage([by_id[c]["text"] for c in b], item["facts"])[0]
                changed.append({"question": q, "before": round(ca, 2), "after": round(cb, 2)})
        result["by_eps"][f"eps={eps}"] = {"coverage": cur, "changed": changed}
    return result


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="重排结构偏置分析（端口表 vs 启动强校验）")
    parser.add_argument("--docs", nargs="*", type=Path, default=DEFAULT_DOCS)
    parser.add_argument("--chunk-size", type=int, default=512)
    parser.add_argument("--chunk-overlap", type=int, default=64)
    parser.add_argument("--pool", type=int, default=20, help="BM25 候选池（生产 KB_HYBRID_SEARCH_TOP_K=20）")
    parser.add_argument("--rerank-model", default=DEFAULT_RERANK_MODEL)
    parser.add_argument("--max-length", type=int, default=256)
    parser.add_argument("--eps", default="0.01,0.02,0.05", help="接近判定的 ε 扫描")
    parser.add_argument("--no-rerank", action="store_true", help="跳过重排，只打印表格结构统计")
    parser.add_argument("--report", type=Path, default=None)
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    paths = [p if p.is_absolute() else BASE_DIR / p for p in args.docs]
    corpus = chunk_docs(paths, args.chunk_size, args.chunk_overlap)
    by_id = {c["id"]: c for c in corpus}
    print(f"[bias] 语料 {len(corpus)} chunks（{args.chunk_size}/{args.chunk_overlap}）")

    kinds = [table_structure_of(c["text"])["kind"] for c in corpus]
    print(
        f"[bias] 结构统计：表格行 {kinds.count(TABLE_ROW)} / 整表 {kinds.count(TABLE_BLOCK)} / "
        f"文本 {len(kinds) - kinds.count(TABLE_ROW) - kinds.count(TABLE_BLOCK)}"
    )

    if args.no_rerank:
        return 0

    bm25_ef, doc_matrix = build_index(corpus)
    global _INDEX, _POOL  # noqa: PLW0603 —— 供 _breadth/_policy_sim 复用，避免层层传参
    _INDEX = (bm25_ef, doc_matrix, corpus)
    _POOL = args.pool

    raw_predict = build_reranker(args.rerank_model, max_length=args.max_length)
    # breadth 与 policy_sim 跑的是同一批 (问题, 候选)，不缓存会重复推理近一倍。
    _cache: Dict[Tuple[str, str], float] = {}

    def predict(question: str, texts: Sequence[str]) -> List[float]:
        missing = [(question, t) for t in texts if (question, t) not in _cache]
        if missing:
            for (_q, t), score in zip(missing, raw_predict(question, [t for _q, t in missing])):
                _cache[(_q, t)] = score
        return [_cache[(question, t)] for t in texts]

    eps_list = [float(x) for x in args.eps.split(",") if x.strip()]

    # 目标题候选：BM25 top20 ∪ 端口表 / 启动强校验相关块（后者可能不在 BM25 池里）
    target_pool = [cid for cid, _ in rank_with_index(bm25_ef, doc_matrix, corpus, PORT_QUESTION["q"], args.pool)]
    related = [
        c["id"]
        for c in corpus
        if any(
            k in c["heading_path"]
            for k in ("附录：端口汇总", "1.2 数据库依赖", "6.4.2 启动强校验")
        )
        or "端口汇总" in c["text"]
    ]
    target_ids = list(dict.fromkeys(target_pool + related))
    _print_target_section(PORT_QUESTION["q"], target_ids, by_id, predict)

    # 子查询也看一眼：改写固定后就是这三条在召回
    print("\n=== 子查询（同一批候选）")
    for sub in PORT_QUESTION["subqueries"]:
        ranked = _score_rows(predict, sub, target_ids, by_id)
        top3 = "，".join(f"{s:.3f}({by_id[cid]['heading_path'].split(' > ')[-1]})" for s, cid in ranked[:3])
        print(f"  {sub:<16} top3: {top3}")
    _print_subquery_max(PORT_QUESTION["subqueries"], target_ids, by_id, predict)

    all_questions = QUESTIONS + [PORT_QUESTION]
    breadth = _breadth(all_questions, corpus, by_id, predict, eps_list)
    print("\n=== 24+1 题的结构偏置面")
    print(f"  {'题':<34}{'top1':<8}{'分数':>7}{'最佳表格':>9}{'gap':>8}{'池内表格':>9}")
    for r in breadth["rows"]:
        top_kind = "表格" if r["top_kind"] in TABLE_KINDS else "文本"
        best = f"{r['best_table_score']:.3f}" if r["best_table_score"] is not None else "—"
        gap = f"{r['gap']:+.3f}" if r["gap"] is not None else "—"
        print(f"  {r['question'][:32]:<34}{top_kind:<8}{r['top_score']:>7.3f}{best:>9}{gap:>8}{r['n_table_in_pool']:>9}")
    print("\n  汇总：")
    for key, v in breadth["summary"].items():
        print(
            f"    {key}: top1 是表格 {v['top1_is_table']} 题；top1 文本且池内有表格 "
            f"{v['top1_text_with_table_in_pool']} 题，其中 gap≤ε {v['near_tie_text_beats_table']} 题"
            + (f"（{'; '.join(q[:16] for q in v['near_tie_questions'])}）" if v["near_tie_questions"] else "")
        )

    sim = _policy_sim(QUESTIONS, corpus, by_id, predict, eps_list)
    print("\n=== 24 题策略模拟（top3 事实点覆盖率）")
    print(f"  基线          概览 {sim['baseline']['overview']:.3f} / 细节 {sim['baseline']['detail']:.3f}")
    for key, v in sim["by_eps"].items():
        c = v["coverage"]
        delta = ""
        if c["overview"] is not None and sim["baseline"]["overview"] is not None:
            delta = f"  (概览 {(c['overview'] - sim['baseline']['overview']) * 100:+.1f}pp)"
        changed = "；".join(f"{x['question'][:14]} {x['before']:.2f}→{x['after']:.2f}" for x in v["changed"]) or "无变化"
        print(f"  {key:<12} 概览 {c['overview']:.3f} / 细节 {c['detail']:.3f}{delta}")
        print(f"      换块：{changed}")

    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(
            json.dumps(
                {"n_chunks": len(corpus), "pool": args.pool, "breadth": breadth, "policy_sim": sim},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"\n[bias] 报告已写入 {args.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
