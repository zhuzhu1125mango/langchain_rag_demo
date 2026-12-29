"""冻结字段清单回归样本的离线 LLM 运行器（直接调用 OpenAI 兼容接口，不经检索）。

安全/纪律保证：
- 运行前强制核对样本文件 SHA256，防止看到模型结果后修改参考答案或样本；
- 使用与流水线一致的 KB_ANSWER_TEMPLATE、temperature=0.1、reasoning_effort=none 与关思考参数；
- 逐条用确定性 field_list_verifier 核验，原样保存模型回答与 usage/latency，不挑结果。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "backend"))

from src.services.field_list_verifier import verify_field_list_answer  # noqa: E402
from src.services.guardrails import wrap_untrusted_context  # noqa: E402
from src.services.pipeline.state import KB_ANSWER_TEMPLATE  # noqa: E402

FROZEN_FIXTURE_SHA256 = "b2867d041974337b8f1c68980dcbce3b7be00cba0f645106a4f6070a7548d855"


def sha256_file(path: Path) -> str:
    # 按 LF 规范化后的 UTF-8 字节计算，保证 Windows(CRLF) 与 Linux(CI) 哈希一致
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_context_text(sources: dict) -> str:
    parts = [f"[{k}] {sources[k]}" for k in sorted(sources, key=lambda x: int(x))]
    return "\n\n".join(parts)


def run_one(session: requests.Session, base_url: str, model: str, question: str, sources: dict) -> dict:
    prompt = KB_ANSWER_TEMPLATE.format(
        history="（无）",
        context=wrap_untrusted_context(build_context_text(sources), "retrieved"),
        question=question,
    )
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.1,
        "max_tokens": 2048,
        "stream": False,
        "reasoning_effort": "none",
        "chat_template_kwargs": {"enable_thinking": False},
    }
    t0 = time.time()
    resp = session.post(base_url.rstrip("/") + "/chat/completions", json=payload, timeout=120)
    latency_ms = round((time.time() - t0) * 1000, 1)
    resp.raise_for_status()
    body = resp.json()
    choice = (body.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    return {
        "answer": str(message.get("content") or ""),
        "reasoning_chars": len(str(message.get("reasoning_content") or "")),
        "finish_reason": choice.get("finish_reason"),
        "latency_ms": latency_ms,
        "usage": body.get("usage"),
        "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixture", default=str(REPO / "backend/tests/fixtures/field_list_regression_samples.json"))
    ap.add_argument("--expected-sha256", default=FROZEN_FIXTURE_SHA256)
    ap.add_argument("--out", required=True)
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--base-url", default="http://127.0.0.1:1234/v1")
    ap.add_argument("--model", default="qwen3.5-4b")
    ap.add_argument("--label", default="")
    ap.add_argument("--profile", choices=["v1", "v2"], default="v2")
    args = ap.parse_args()

    fixture_path = Path(args.fixture)
    actual_sha = sha256_file(fixture_path)
    if actual_sha != args.expected_sha256:
        raise SystemExit(f"冻结样本哈希不一致：期望 {args.expected_sha256}，实际 {actual_sha}（拒绝运行）")

    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    session = requests.Session()
    session.trust_env = False

    results = []
    for s in fixture["samples"]:
        for rnd in range(1, args.rounds + 1):
            call = run_one(session, args.base_url, args.model, s["question"], s["sources"])
            src = {int(k): v for k, v in s["sources"].items()}
            check = verify_field_list_answer(
                call["answer"],
                required_fields=s["required_fields"],
                adjacent_fields=s["adjacent_fields"],
                source_texts_by_index=src,
                target_clause_substring=s["target_clause_substring"],
                profile=args.profile,
                count_requested=bool(s.get("count_requested")) if args.profile == "v2" else False,
            )
            row = {
                "sample_id": s["sample_id"],
                "list_length": s["list_length"],
                "count_requested": s["count_requested"],
                "round": rnd,
                **call,
                "check": check,
            }
            results.append(row)
            print(f"{s['sample_id']} r{rnd} pass={check['passed']} dedup={check['dedup_item_count']}/{s['list_length']} decl={check['declared_counts']} issues={check['issues']}", flush=True)

    n = len(results)
    pass_n = sum(1 for r in results if r["check"]["passed"])
    dim_pass = {k: sum(1 for r in results if r["check"]["checks"][k]) for k in results[0]["check"]["checks"]} if results else {}
    out_doc = {
        "schema": "field-list-regression-run-v1",
        "label": args.label,
        "profile": args.profile,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model": args.model,
        "temperature": 0.1,
        "fixture_sha256": actual_sha,
        "rounds": args.rounds,
        "summary": {
            "total": n,
            "passed": pass_n,
            "pass_rate": round(pass_n / n, 4) if n else 0.0,
            "dimension_pass": dim_pass,
            "profile": args.profile,
            "mean_latency_ms": round(sum(r["latency_ms"] for r in results) / n, 1) if n else 0,
        },
        "results": results,
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out_doc["summary"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
