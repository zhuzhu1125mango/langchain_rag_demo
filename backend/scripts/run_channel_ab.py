"""检索通道对比：sparse / dense / hybrid / hybrid+rerank（离线优先，需 embedding 服务）。

回答的问题只有一个：**每条通道到底贡献了多少召回**。
在此之前，项目里说「混合检索更好」只有配置与直觉，没有数字；这个脚本给出同数据集、
同指标口径下的四臂对比，并按题型拆开看（制度问法 / 口语化 / 多跳）。

四臂：
  A sparse        BM25（与生产同一套 jieba 分析器）
  B dense         embedding 服务（Ollama / OpenAI 兼容）的 bge-m3 余弦相似度
  C hybrid        A、B 各取 channel_top_k 后 RRF 融合（与生产同 k）
  D hybrid+rerank  C 的候选池交给 bge-reranker-base 交叉编码器重排

指标：hit@K / MRR@K / recall@K（文档级，只统计有答案题）；另报无答案题的 top1 分数，
看各通道「能不能区分没有答案」。

口径注意（2026-11-10 补）：BM25 是**在评测语料本体上 fit** 的（`build_index`），
不读生产 Milvus 的稀疏索引。所以本脚本测的是「通道的算法差异」，**测不到**
「生产词表冻结」这类部署故障。要复现后者，用 `--sparse-vocab <旧词表文件>`：
脚本会按生产语义「查询向量为空 → 整条稀疏通道跳过」计算，不会用全零向量排出
一堆并列 0 分的无关文档。

用法（先确保 embedding 服务可用；当前部署是 LM Studio 的 `http://127.0.0.1:1234/v1`）：
    cd backend && EVAL_EMBED_BASE_URL=http://127.0.0.1:1234/v1 \
        uv run python scripts/run_channel_ab.py --report ../docs/benchmarks/channel-ab.json
    uv run python scripts/run_channel_ab.py --skip-rerank          # 只比 A/B/C
    uv run python scripts/run_channel_ab.py --arms sparse         # 单臂自检（不需要 embedding 服务）

注意：本脚本**不进 CI**。它依赖 embedding 服务与 1GB 级重排模型，跑一次几十秒到几分钟；
CI 里的卡点仍然是 run_eval.py（纯离线 BM25）。这里产出的是「通道增量」这类一次性结论。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

from run_eval import (  # noqa: E402
    DEFAULT_CORPUS,
    DEFAULT_DATASET,
    build_index,
    load_jsonl,
    rank_with_index,
)
from run_multiquery_ab import RRF_K, rrf_fuse  # noqa: E402

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CACHE = BASE_DIR / "data" / "cache" / "eval_embeddings"
# embedding 服务地址：优先 EVAL_EMBED_BASE_URL（当前部署是 LM Studio 的 OpenAI 兼容
# `http://127.0.0.1:1234/v1`），其次沿用旧的 OLLAMA_HOST_URL。变量名保留是为了
# 不破坏现有脚本的 `--ollama` 参数；它现在表示「embedding 服务 base_url」。
DEFAULT_OLLAMA = (
    os.environ.get("EVAL_EMBED_BASE_URL")
    or os.environ.get("OLLAMA_HOST_URL")
    or "http://127.0.0.1:11434"
)
DEFAULT_EMBED_MODEL = os.environ.get("EVAL_EMBED_MODEL", "bge-m3:latest")
DEFAULT_RERANK_MODEL = os.environ.get("EVAL_RERANK_MODEL", "BAAI/bge-reranker-base")


# ---------------------------------------------------------------------------
# 指标（与 run_eval 同口径，另加按题型拆分）
# ---------------------------------------------------------------------------

def hit_at(ranked: Sequence[str], golden: Sequence[str], k: int = 5) -> float:
    if not golden:
        return 0.0
    return 1.0 if set(golden) & set(ranked[:k]) else 0.0


def mrr_at(ranked: Sequence[str], golden: Sequence[str], k: int = 5) -> float:
    for rank, doc_id in enumerate(ranked[:k], start=1):
        if doc_id in golden:
            return 1.0 / rank
    return 0.0


def recall_at(ranked: Sequence[str], golden: Sequence[str], k: int = 5) -> float:
    if not golden:
        return 0.0
    return len(set(golden) & set(ranked[:k])) / len(golden)


def score_arm(
    rankings: Dict[str, List[str]],
    dataset: List[Dict],
    top_k: int = 5,
) -> Dict:
    """按题型汇总一个臂的指标。rankings: question -> 排序后的 doc_id 列表。"""
    buckets: Dict[str, List[Dict]] = {}

    for sample in dataset:
        question = sample["question"]
        ranked = rankings.get(question, [])
        golden = sample.get("golden_documents") or []
        category = sample.get("category") or ("multi_hop" if len(golden) > 1 else "policy")
        if not golden:
            continue  # 无答案题不进 hit/mrr；它们的分数口径见 run_eval.py
        buckets.setdefault(category, []).append(
            {
                "hit": hit_at(ranked, golden, top_k),
                "mrr": mrr_at(ranked, golden, top_k),
                "recall": recall_at(ranked, golden, top_k),
            }
        )

    def _mean(rows: List[Dict], key: str) -> float:
        return sum(r[key] for r in rows) / len(rows) if rows else 0.0

    all_rows = [row for rows in buckets.values() for row in rows]
    result = {
        # 逐题命中：事后做配对检验（McNemar）与翻转题定位靠它，
        # 只有汇总值的话「0.938 vs 0.922」这种 1 题之差永远说不清。
        "per_question": [
            {"question": sample["question"], "hit": hit_at(rankings.get(sample["question"], []), sample["golden_documents"], top_k)}
            for sample in dataset
            if sample.get("golden_documents")
        ],
        "num_answerable": len(all_rows),
        "hit_rate": round(_mean(all_rows, "hit"), 4),
        "mrr": round(_mean(all_rows, "mrr"), 4),
        "recall": round(_mean(all_rows, "recall"), 4),
        "by_category": {
            cat: {
                "n": len(rows),
                "hit_rate": round(_mean(rows, "hit"), 4),
                "mrr": round(_mean(rows, "mrr"), 4),
            }
            for cat, rows in sorted(buckets.items())
        },
    }
    return result


# ---------------------------------------------------------------------------
# dense：embedding 服务（Ollama / OpenAI 兼容，带磁盘缓存，重跑不重复付费）
# ---------------------------------------------------------------------------

def _cache_path(cache_dir: Path, model: str, texts: List[str]) -> Path:
    digest = hashlib.sha256(("\x00".join([model] + texts)).encode("utf-8")).hexdigest()[:16]
    return cache_dir / f"{digest}.json"


def _is_openai_compatible(base_url: str) -> bool:
    """base_url 形如 `http://host:1234/v1` 时走 OpenAI 兼容 `/embeddings`。

    只认结尾的 `/v1`（或 `/v1/`）这一个判据：Ollama 的根地址不会以它结尾，
    而 LM Studio / vLLM / OpenAI 都把兼容接口挂在 `/v1` 下。多一个「猜协议」
    的分支只会让「到底调了哪个接口」更难查。
    """
    return base_url.rstrip("/").endswith("/v1")


def _parse_embeddings(payload: Dict, *, openai: bool) -> List[List[float]]:
    """解析两种响应：OpenAI `{"data":[{"index","embedding"}]}` / Ollama `{"embeddings"}`。"""
    if openai:
        items = sorted(payload.get("data") or [], key=lambda item: item.get("index", 0))
        return [item["embedding"] for item in items]
    return payload["embeddings"]


def embed_texts(
    texts: List[str],
    model: str = DEFAULT_EMBED_MODEL,
    base_url: str = DEFAULT_OLLAMA,
    cache_dir: Path = DEFAULT_CACHE,
    batch_size: int = 16,
) -> List[List[float]]:
    """批量取向量，结果按「模型 + 全文」哈希落盘缓存。

    支持两种服务：Ollama `/api/embed` 与 OpenAI 兼容 `/v1/embeddings`
    （LM Studio / vLLM / OpenAI）。`EVAL_EMBED_API_KEY` 可选，仅 OpenAI 兼容需要。
    """
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = _cache_path(cache_dir, model, texts)
    if cache_file.exists():
        return json.loads(cache_file.read_text(encoding="utf-8"))

    import urllib.request

    openai = _is_openai_compatible(base_url)
    url = f"{base_url.rstrip('/')}/embeddings" if openai else f"{base_url.rstrip('/')}/api/embed"
    headers = {"Content-Type": "application/json"}
    api_key = os.environ.get("EVAL_EMBED_API_KEY", "")
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    vectors: List[List[float]] = []
    for start in range(0, len(texts), batch_size):
        batch = texts[start : start + batch_size]
        payload = json.dumps({"model": model, "input": batch}).encode("utf-8")
        req = urllib.request.Request(url, data=payload, headers=headers)
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        vectors.extend(_parse_embeddings(data, openai=openai))

    cache_file.write_text(json.dumps(vectors), encoding="utf-8")
    return vectors


def cosine_rank(
    doc_vectors: List[List[float]],
    query_vector: List[float],
    ids: List[str],
    top_k: int = 20,
) -> List[str]:
    def _norm(v: List[float]) -> float:
        return math.sqrt(sum(x * x for x in v)) or 1.0

    qn = _norm(query_vector)
    scored = []
    for doc_id, vec in zip(ids, doc_vectors):
        dot = sum(a * b for a, b in zip(vec, query_vector))
        scored.append((doc_id, dot / (qn * _norm(vec))))
    scored.sort(key=lambda item: item[1], reverse=True)
    return [doc_id for doc_id, _ in scored[:top_k]]


def cosine_rank_scored(
    doc_vectors: List[List[float]],
    query_vector: List[float],
    ids: List[str],
    top_k: int = 20,
) -> List[Tuple[str, float]]:
    """与 cosine_rank 同算法，但**保留相似度分数**。

    融合策略需要分数而不只是名次：RRF 只看排名，会丢掉「这条到底有多像」，
    而丢掉的那部分正是 dense 通道强于 sparse 的原因。
    """
    def _norm(v: List[float]) -> float:
        return math.sqrt(sum(x * x for x in v)) or 1.0

    qn = _norm(query_vector)
    scored = []
    for doc_id, vec in zip(ids, doc_vectors):
        dot = sum(a * b for a, b in zip(vec, query_vector))
        scored.append((doc_id, dot / (qn * _norm(vec))))
    scored.sort(key=lambda item: item[1], reverse=True)
    return scored[:top_k]


# ---------------------------------------------------------------------------
# 各臂
# ---------------------------------------------------------------------------

def _ids_only(ranked: Dict[str, List[Tuple[str, float]]]) -> Dict[str, List[str]]:
    return {q: [doc_id for doc_id, _ in rows] for q, rows in ranked.items()}


def arm_sparse_scored(
    corpus: List[Dict],
    dataset: List[Dict],
    channel_top_k: int,
    vocab_path: Optional[Path] = None,
) -> Dict[str, List[Tuple[str, float]]]:
    """BM25 通道。

    ``vocab_path`` 用于**复现「冻结词表」事故**：2026-11-09 生产词表是在 5 条演练文本上
    fit 的，真实提问的词全部落在表外。此时生产 `search_sparse` 会直接跳过整条通道，
    而这里若照常排序，全零查询向量会让所有文档并列 0 分、按数组下标返回一堆无关文档，
    反而比生产更糟。所以空查询向量必须显式返回 []——**模拟要模拟得像**，
    否则算出来的不是事故损失，是另一种故障。
    """
    if vocab_path is not None:
        from pymilvus.model.sparse import BM25EmbeddingFunction
        from pymilvus.model.sparse.bm25.tokenizers import build_default_analyzer

        bm25_ef = BM25EmbeddingFunction(build_default_analyzer(language="zh"))
        bm25_ef.load(str(vocab_path))
        doc_texts = [f"{doc['title']} {doc['text']}" for doc in corpus]
        doc_matrix = bm25_ef.encode_documents(doc_texts)
        rankings: Dict[str, List[Tuple[str, float]]] = {}
        for sample in dataset:
            query_vec = bm25_ef.encode_queries([sample["question"]])
            flat_query = query_vec.toarray().ravel() if hasattr(query_vec, "toarray") else query_vec.ravel()
            if not (flat_query > 0).any():
                rankings[sample["question"]] = []
                continue
            scores = doc_matrix @ query_vec.T
            flat = scores.toarray().ravel() if hasattr(scores, "toarray") else scores.ravel()
            order = flat.argsort()[::-1][:channel_top_k]
            rankings[sample["question"]] = [(corpus[int(i)]["id"], float(flat[int(i)])) for i in order]
        return rankings

    bm25_ef, doc_matrix = build_index(corpus)
    return {
        s["question"]: rank_with_index(bm25_ef, doc_matrix, corpus, s["question"], channel_top_k)
        for s in dataset
    }


def arm_sparse(
    corpus: List[Dict],
    dataset: List[Dict],
    channel_top_k: int,
    vocab_path: Optional[Path] = None,
) -> Dict[str, List[str]]:
    return _ids_only(arm_sparse_scored(corpus, dataset, channel_top_k, vocab_path))


def arm_dense_scored(
    corpus: List[Dict],
    dataset: List[Dict],
    channel_top_k: int,
    embed: Callable[[List[str]], List[List[float]]],
) -> Dict[str, List[Tuple[str, float]]]:
    ids = [doc["id"] for doc in corpus]
    doc_vectors = embed([f"{doc['title']} {doc['text']}" for doc in corpus])
    query_vectors = embed([s["question"] for s in dataset])
    return {
        s["question"]: cosine_rank_scored(doc_vectors, qv, ids, channel_top_k)
        for s, qv in zip(dataset, query_vectors)
    }


def arm_dense(
    corpus: List[Dict],
    dataset: List[Dict],
    channel_top_k: int,
    embed: Callable[[List[str]], List[List[float]]],
) -> Dict[str, List[str]]:
    return _ids_only(arm_dense_scored(corpus, dataset, channel_top_k, embed))


def arm_hybrid(
    sparse: Dict[str, List[str]],
    dense: Dict[str, List[str]],
    channel_top_k: int,
) -> Dict[str, List[str]]:
    return {
        question: rrf_fuse([sparse.get(question, []), dense.get(question, [])], k=RRF_K)[:channel_top_k]
        for question in sparse
    }


def weighted_rrf_fuse(
    sparse_ids: List[str],
    dense_ids: List[str],
    w_dense: float,
    top_k: int,
    k: int = RRF_K,
) -> List[str]:
    """加权 RRF：``score = w_d/(k+rank_d) + w_s/(k+rank_s)``。

    等权 RRF（0.5/0.5）有个隐含假设：两路「共同认可」的文档更可信。
    当弱通道本身的头部就是错的，这个假设反而变成负信号——错的文档被两路
    「共同认可」顶到第一。本函数就是用来验证这个假设的。
    """
    scores: Dict[str, float] = {}
    for rank, doc_id in enumerate(sparse_ids, start=1):
        scores[doc_id] = scores.get(doc_id, 0.0) + (1.0 - w_dense) / (k + rank)
    for rank, doc_id in enumerate(dense_ids, start=1):
        scores[doc_id] = scores.get(doc_id, 0.0) + w_dense / (k + rank)
    return [doc_id for doc_id, _ in sorted(scores.items(), key=lambda kv: kv[1], reverse=True)][:top_k]


def _minmax(values: List[float]) -> List[float]:
    """把一路分数映射到 [0.5, 1]。

    为什么不映射到 [0, 1]：那样每路的最低分都是 0，而「只出现在另一路」的文档
    在合并时也是 0 分，两者并列——谁排在前面由字典插入顺序决定。真实表现是
    dense 权重拉到 1.0 时，sparse 的第 1 名仍会挤掉 dense 的第 3 名。
    留一个 0.5 的下限等于声明「进过候选池的，都优于没进过的」，并列消失。
    """
    lo, hi = min(values), max(values)
    if hi - lo < 1e-12:
        return [1.0 for _ in values]
    return [0.5 + 0.5 * (v - lo) / (hi - lo) for v in values]


def minmax_fuse(
    sparse_scored: List[Tuple[str, float]],
    dense_scored: List[Tuple[str, float]],
    w_dense: float,
    top_k: int,
) -> List[str]:
    """分数融合：两路各自 min-max 归一化到 [0,1] 后加权求和再截断。

    与 RRF 的差别：RRF 把第 1 名与第 10 名的差距压成 1/61 与 1/70（差 13%），
    分数融合保留「这条到底有多像」。代价是弱通道的头也会被拉到 1.0。
    """
    scores: Dict[str, float] = {}
    for (doc_id, _s), norm in zip(sparse_scored, _minmax([sc for _, sc in sparse_scored])):
        scores[doc_id] = scores.get(doc_id, 0.0) + (1.0 - w_dense) * norm
    for (doc_id, _s), norm in zip(dense_scored, _minmax([sc for _, sc in dense_scored])):
        scores[doc_id] = scores.get(doc_id, 0.0) + w_dense * norm
    return [doc_id for doc_id, _ in sorted(scores.items(), key=lambda kv: kv[1], reverse=True)][:top_k]


def arm_rerank(
    hybrid: Dict[str, List[str]],
    dataset: List[Dict],
    corpus_by_id: Dict[str, Dict],
    rerank_fn: Callable[[str, List[str]], List[str]],
) -> Dict[str, List[str]]:
    return {s["question"]: rerank_fn(s["question"], hybrid.get(s["question"], [])) for s in dataset}


def arm_rerank_union(
    sparse: Dict[str, List[str]],
    dense: Dict[str, List[str]],
    dataset: List[Dict],
    corpus_by_id: Dict[str, Dict],
    rerank_fn: Callable[[str, List[str]], List[str]],
    limit: int,
) -> Dict[str, List[str]]:
    """两通道候选**取并集**后直接交给重排（不做 RRF）。

    用来区分两种失败：RRF 把候选压扁/挤掉了，还是候选池本身就没捞到。
    若并集重排的 hit 高于 RRF 重排，说明瓶颈在融合策略而不是重排模型。
    """
    result = {}
    for s in dataset:
        question = s["question"]
        seen, merged = set(), []
        for doc_id in sparse.get(question, []) + dense.get(question, []):
            if doc_id not in seen:
                seen.add(doc_id)
                merged.append(doc_id)
        result[question] = rerank_fn(question, merged[:limit])
    return result


def build_reranker(model_name: str = DEFAULT_RERANK_MODEL, max_length: int = 256):
    """加载本地交叉编码器（离线，CPU）。返回 (query, candidate_texts) -> scores 的函数。"""
    hf_home = os.environ.get("HF_HOME") or str(BASE_DIR / "data" / "model_cache" / "huggingface")
    os.environ.setdefault("HF_HOME", hf_home)
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

    from sentence_transformers import CrossEncoder

    model = CrossEncoder(model_name, max_length=max_length, device="cpu")

    def _predict(query: str, candidates: List[str]) -> List[float]:
        if not candidates:
            return []
        scores = model.predict([(query, text) for text in candidates])
        return [float(x) for x in scores]

    return _predict


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description="检索通道 A/B（sparse / dense / hybrid / hybrid+rerank）")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    parser.add_argument("--top-k", type=int, default=5, help="最终截断的 K（与 CI 口径一致）")
    parser.add_argument("--channel-top-k", type=int, default=20, help="融合前各通道保留的候选数")
    parser.add_argument(
        "--sparse-vocab",
        type=Path,
        default=None,
        help="用指定 BM25 词表文件编码（复现「冻结词表」事故）；默认在评测语料上 fit",
    )
    parser.add_argument(
        "--arms",
        default="sparse,dense,hybrid,rerank",
        help="要跑的臂：sparse,dense,hybrid,rerank,union,dense_rerank,weighted,scorefuse",
    )
    parser.add_argument(
        "--dense-weights",
        default="0.5,0.7,0.85",
        help="融合臂中 dense 的权重（逗号分隔）；0.5 等价于等权 RRF，仅对 weighted/scorefuse 生效",
    )
    parser.add_argument("--skip-rerank", action="store_true")
    parser.add_argument(
        "--ollama",
        "--embed-base-url",
        dest="ollama",
        default=DEFAULT_OLLAMA,
        help="embedding 服务 base_url：Ollama 用根地址，OpenAI 兼容（LM Studio/vLLM）用 .../v1",
    )
    parser.add_argument("--embed-model", default=DEFAULT_EMBED_MODEL)
    parser.add_argument("--rerank-model", default=DEFAULT_RERANK_MODEL)
    parser.add_argument("--report", type=Path, default=None)
    args = parser.parse_args()

    arms = {a.strip() for a in args.arms.split(",") if a.strip()}
    if args.skip_rerank:
        arms.discard("rerank")

    dataset = load_jsonl(args.dataset)
    corpus = load_jsonl(args.corpus)
    corpus_by_id = {doc["id"]: doc for doc in corpus}
    print(f"[ab] 题目 {len(dataset)} / 语料 {len(corpus)} / K={args.top_k} / 通道候选 {args.channel_top_k}")

    results: Dict[str, Dict] = {}
    rankings: Dict[str, Dict[str, List[str]]] = {}
    timings: Dict[str, float] = {}

    def _run(name: str, fn: Callable[[], Dict[str, List[str]]]) -> None:
        started = time.perf_counter()
        rankings[name] = fn()
        timings[name] = round(time.perf_counter() - started, 2)
        # 无答案题的 top1 分数无法从 doc_id 列表反推，这里只统计有答案题
        results[name] = score_arm(rankings[name], dataset, args.top_k)
        print(f"[ab] {name:<7} done {timings[name]:>6.2f}s")

    if args.sparse_vocab is not None:
        print(f"[ab] BM25 使用外部词表（复现冻结事故）: {args.sparse_vocab}")

    if "sparse" in arms:
        _run("sparse", lambda: arm_sparse(corpus, dataset, args.channel_top_k, args.sparse_vocab))

    need_dense = arms & {"dense", "hybrid", "rerank", "union", "dense_rerank", "weighted", "scorefuse"}
    if need_dense:
        def _embed(texts: List[str]) -> List[List[float]]:
            return embed_texts(texts, model=args.embed_model, base_url=args.ollama)

        try:
            _embed(["ping"])
        except Exception as exc:  # noqa: BLE001 - 这里就要把所有连接问题拦成一句话
            print(f"[ab] Ollama 不可用（{args.ollama}）：{exc}")
            print("[ab] dense/hybrid/rerank 无法评估；先 `ollama serve` 并 pull 嵌入模型，或只用 --arms sparse")
            return 2

        if "dense" in arms:
            _run("dense", lambda: arm_dense(corpus, dataset, args.channel_top_k, _embed))
        if arms & {"hybrid", "rerank", "union", "dense_rerank", "weighted", "scorefuse"}:
            if "sparse" not in rankings:
                _run("sparse", lambda: arm_sparse(corpus, dataset, args.channel_top_k, args.sparse_vocab))
            if "dense" not in rankings:
                _run("dense", lambda: arm_dense(corpus, dataset, args.channel_top_k, _embed))
        if arms & {"hybrid", "rerank"}:
            _run("hybrid", lambda: arm_hybrid(rankings["sparse"], rankings["dense"], args.channel_top_k))

        if arms & {"weighted", "scorefuse"}:
            # 融合臂只做纯计算，嵌入/BM25 已算过（dense 二次调用走磁盘缓存），
            # 因此一次跑多个权重几乎不增加耗时——扫描比反复跑脚本划算。
            weights = [float(w) for w in args.dense_weights.split(",") if w.strip()]
            sparse_scored = (
                arm_sparse_scored(corpus, dataset, args.channel_top_k, args.sparse_vocab)
                if "scorefuse" in arms
                else {}
            )
            dense_scored = (
                arm_dense_scored(corpus, dataset, args.channel_top_k, _embed) if "scorefuse" in arms else {}
            )
            for w in weights:
                tag = f"{int(round(w * 100)):02d}"
                if "weighted" in arms:
                    _run(
                        f"wrrf{tag}",
                        lambda w=w: {
                            q: weighted_rrf_fuse(
                                rankings["sparse"].get(q, []), rankings["dense"].get(q, []), w, args.top_k
                            )
                            for q in rankings["sparse"]
                        },
                    )
                if "scorefuse" in arms:
                    _run(
                        f"sfuse{tag}",
                        lambda w=w: {
                            q: minmax_fuse(sparse_scored.get(q, []), dense_scored.get(q, []), w, args.top_k)
                            for q in sparse_scored
                        },
                    )

        if arms & {"rerank", "union", "dense_rerank"}:
            predict = build_reranker(args.rerank_model)

            def _rerank(question: str, candidates: List[str]) -> List[str]:
                texts = [f"{corpus_by_id[c]['title']} {corpus_by_id[c]['text']}" for c in candidates]
                scores = predict(question, texts)
                order = sorted(range(len(candidates)), key=lambda i: scores[i], reverse=True)
                return [candidates[i] for i in order][: args.top_k]

            if "rerank" in arms:
                _run("rerank", lambda: arm_rerank(rankings["hybrid"], dataset, corpus_by_id, _rerank))
            if "dense_rerank" in arms:
                _run("dense_rerank", lambda: arm_rerank(rankings["dense"], dataset, corpus_by_id, _rerank))
            if "union" in arms:
                _run(
                    "union",
                    lambda: arm_rerank_union(
                        rankings["sparse"],
                        rankings["dense"],
                        dataset,
                        corpus_by_id,
                        _rerank,
                        limit=args.channel_top_k * 2,
                    ),
                )

    # ---- 汇总 ----
    # 类别列必须动态取：写死 policy/colloquial/multi_hop 时，新增的 exact_match
    # 会静默不显示——第一版就这样把 20 道精确匹配题藏在了汇总表外面。
    cat_names = sorted({c for r in results.values() for c in r["by_category"]})
    width = 8 + 10 + 8 + 8 + 3 + 13 * len(cat_names)
    print("=" * width)
    print(
        f"{'arm':<8}{'hit@' + str(args.top_k):>10}{'mrr':>8}{'recall':>8}   "
        + "".join(f"{c:>13}" for c in cat_names)
    )
    for name, r in results.items():
        if not r:
            continue
        line = f"{name:<8}{r['hit_rate']:>10.3f}{r['mrr']:>8.3f}{r['recall']:>8.3f}   "
        line += "".join(f"{r['by_category'].get(c, {}).get('hit_rate', float('nan')):>13.3f}" for c in cat_names)
        print(line)
    print("-" * width)
    print("注：dense/rerank 的耗时包含模型加载与网络，不代表单次查询延迟。")

    if args.report:
        payload = {
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "config": {
                "top_k": args.top_k,
                "channel_top_k": args.channel_top_k,
                "rrf_k": RRF_K,
                "embed_model": args.embed_model,
                "rerank_model": args.rerank_model if "rerank" in results else None,
                "corpus_docs": len(corpus),
                "questions": len(dataset),
            },
            "arms": results,
            "timings_seconds": timings,
        }
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[ab] 报告已写入: {args.report}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
