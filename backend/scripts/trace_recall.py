"""把一道题的召回路径摊开：候选池里都有谁、金标块在不在池子里、被压到第几名。

为什么需要它
------------
覆盖率低的时候，`collect_section_scores.py` 只能告诉你「答案少了哪几个事实」，
不能告诉你**事实是在哪一步丢的**：

1. 金标块根本没被召回（dense 语义不近 / 稀疏通道失效 / RRF 截断在 20 名之外）；
2. 金标块进了池子，但重排把它压到 3 名之后；
3. 金标块就在 top-3 里，是生成阶段没用上。

这三种情况的修法完全不同（换 embedding / 调 rerank / 改提示词），所以先把路径打出来。

输出什么
--------
逐题打印候选表（名次、重排分、dense 分、sparse 分、RRF 分、所属小节、命中哪些 fact），
再对每个 fact 找它在全库里的落点，给出：

- `in_pool`：这个 fact 所在的块有没有进候选池，最好名次是多少；
- 判定：`召回缺失`（不在池）/ `重排压低`（在池但 >top_k）/ `正常`（在池且 ≤top_k）。

口径
----
- 走 `search_hybrid(k=--top)`，与线上同一条路径，只是把 k 放大到池子大小；
- 线上是 `rerank_n = max(k, KB_HYBRID_RERANK_TOP_K)`（默认 5），池子就是 RRF 截断后的那
  `rerank_n` 条——这里放大到 20 是为了看清「被截断在门外的金标」；
- fact 命中按「小写 + 去标点空白」比对，与采集脚本一致。

用法（生产容器内，源码需先 docker cp 进去）：

    python scripts/trace_recall.py --questions /tmp/q2.json --kb <kb_id> --top 20
    python scripts/trace_recall.py --q "备份怎么恢复？" --kb <kb_id> --out /tmp/trace.json
"""

import argparse
import asyncio
import json
import sys
from typing import Any, Dict, List, Optional, Sequence

from src.config import settings


def norm(text: str) -> str:
    """与采集脚本共用一个归一化（中文数字、全角、标点），避免两处口径漂移。"""
    try:  # 直接执行脚本时 sys.path[0] 就是本目录
        from collect_section_scores import normalize
    except ImportError:  # 作为包导入时（单测里）
        from scripts.collect_section_scores import normalize
    return normalize(text)


class InputError(RuntimeError):
    pass


def load_questions(path: Optional[str], inline: Sequence[str], kb: Sequence[str]):
    questions: List[Dict[str, Any]] = []
    if path:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        default_kb = data.get("kb_ids") or list(kb)
        for item in data.get("questions", []):
            questions.append(
                {
                    "question": item["question"],
                    "facts": item.get("facts") or [],
                    "kb_ids": item.get("kb_ids") or default_kb,
                }
            )
    else:
        for q in inline:
            questions.append({"question": q, "facts": [], "kb_ids": list(kb)})
    return questions


def best_rank(rows: List[Dict[str, Any]], fact: str) -> Optional[int]:
    """该 fact 在候选池里的最好名次（1 起）。"""
    nf = norm(fact)
    for i, row in enumerate(rows, 1):
        if nf and nf in norm(row.get("content")):
            return i
    return None


async def main_async(args) -> int:
    questions = load_questions(args.questions, args.q, args.kb)
    if not questions:
        raise InputError("没有题目：用 --questions 或 --q")
    if any(not q["kb_ids"] for q in questions):
        raise InputError("没有 kb_ids：用 --kb 或题目文件的 kb_ids 指定知识库")

    from src.services.milvus_service import MilvusService
    from src.services.model_manager import model_manager
    from src.services.vector_store import VectorStoreManager

    try:
        await model_manager.load_from_db()
    except Exception as e:  # noqa: BLE001
        raise InputError(f"加载数据库模型配置失败：{e}") from e

    vs = await VectorStoreManager.get_instance()
    milvus = await MilvusService.get_instance()

    reports = []
    for item in questions:
        kb_id = item["kb_ids"][0]
        q = item["question"]
        print("=" * 100)
        print(f"Q: {q}")
        print(f"   kb={kb_id}  facts={item['facts']}")

        pool = await milvus.search_hybrid(q, k=args.top, kb_ids=[kb_id])
        rows = [r for r in pool if r.get("kb_id") in (None, kb_id)] or pool

        # 全库落点：一次查询把这个 KB 的切片都拉下来，用来回答「金标到底在不在池子里」
        corpus = await milvus.client.query(
            collection_name=settings.milvus.MILVUS_COLLECTION_NAME,
            filter=f"kb_id == '{kb_id}'",
            output_fields=["id", "document_id", "chunk_index", "content", "heading_path"],
        )

        sparse_hits = sum(1 for r in rows if (r.get("sparse_score") or 0) > 0)
        print(f"   候选池 {len(rows)} 条 / 有 sparse 分的 {sparse_hits} 条 / 全库 {len(corpus)} 块")
        print(f"   {'名':>3} {'重排':>7} {'dense':>7} {'sparse':>7} {'rrf':>8}  小节")
        for i, r in enumerate(rows, 1):
            heading = (r.get("heading_path") or "").split(" > ")[-1][:34]
            hits = [f for f in item["facts"] if norm(f) in norm(r.get("content"))]
            mark = "  ← " + "、".join(hits) if hits else ""
            print(
                f"   {i:>3} {r.get('rerank_score', 0):>7.3f} {r.get('dense_score', 0) or 0:>7.3f}"
                f" {r.get('sparse_score', 0) or 0:>7.3f} {r.get('rrf_score', 0) or 0:>8.4f}"
                f"  {heading}{mark}"
            )

        findings = []
        for fact in item["facts"]:
            in_pool = best_rank(rows, fact)
            hits = [c for c in corpus if norm(fact) in norm(c.get("content"))]
            if not hits:
                verdict = "全库无此事实"
            elif in_pool is None:
                verdict = "召回缺失"
            elif in_pool > args.final_k:
                verdict = f"重排压低（池内第 {in_pool}）"
            else:
                verdict = f"正常（池内第 {in_pool}）"
            findings.append(
                {
                    "fact": fact,
                    "pool_rank": in_pool,
                    "corpus_chunks": len(hits),
                    "corpus_sections": sorted(
                        {(c.get("heading_path") or "").split(" > ")[-1] for c in hits}
                    )[:4],
                    "verdict": verdict,
                }
            )
            print(
                f"   · {fact:<28} 全库 {len(hits):>2} 块  "
                f"{('池内第 %d' % in_pool) if in_pool else '不在池内':<10} → {verdict}"
            )

        reports.append({"question": q, "pool": len(rows), "findings": findings})
        print()

    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump({"questions": reports}, f, ensure_ascii=False, indent=2)
        print(f"报告已写入：{args.out}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="召回路径追踪：候选池 + 金标块落点")
    ap.add_argument("--questions", help="题目 JSON（含 facts 与 kb_ids）")
    ap.add_argument("--q", action="append", default=[], help="直接给一道题，可重复")
    ap.add_argument("--kb", action="append", default=[], help="知识库 id，可重复")
    ap.add_argument("--top", type=int, default=20, help="候选池大小（默认 20，即线上 RRF 截断后的条数）")
    ap.add_argument("--final-k", type=int, default=None, help="最终进上下文的条数，默认取线上 TOP_K")
    ap.add_argument("--out", help="把结论另存为 JSON")
    return ap


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.final_k is None:
        args.final_k = settings.processing.TOP_K
    try:
        return asyncio.run(main_async(args))
    except InputError as e:
        print(f"[FAIL] {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
