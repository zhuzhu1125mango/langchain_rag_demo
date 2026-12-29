"""M3-04b 受控预实验采集脚本（评分口径 v2，隔离 dev 栈 + 固定原文快照 + 本地 LM Studio）。

版本：m3-04b-collector-v2（review-835f4dd 纠偏）
- 目标切片按切片正文中的完整目标短语唯一定位（不再按 section 级粗粒度行范围取首个）；
- 引用按回答最终 `end_event.sources` 编号映射到 (document_id, chunk_index) 再回连正文，
  缺失/重复/多义记未知，不按 kb_results 数组位置回退；
- 原始 schema 升为 m3-04b-raw-evidence-v2；答案规则评分仍单独保存，不替代人工复核。

用法：
  python run_m3_04b.py --bootstrap
  python run_m3_04b.py --arm 6 --only Q2 --rounds 1 --tag trial
  python run_m3_04b.py --arm 3 --rounds 3 --tag baseline
  python run_m3_04b.py --arm 6 --rounds 3 --tag treatment

固定：文档快照、KB/索引、题目、目标事实、模型/Embedding、重排关闭、混合检索开启；
仅通过后端环境变量 TOP_K 区分 arm（3 基线 / 6 对照）。
每次调用前清空 dev Redis 语义缓存，调用后从真实 Trace 读取有效配置与检索阶段证据。
不写入 hand-filled 运行字段；所有字段来自响应/Trace，答案评估标注单独存放。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from m3_04b_scoring import reconstruct_markdown_chunks, resolve_citations, resolve_target_chunks  # noqa: E402
from experiment_cache_guard import (  # noqa: E402
    ExperimentGuardError,
    assert_experiment_backend,
    inspect_trace_cache_and_instance,
)

BASE = "http://127.0.0.1:8000"
ROOT = REPO / ".local/project-assistant/m3-04b"
SNAPSHOT = ROOT / "snapshot/personal-agent-roadmap.md"
STATE_FILE = ROOT / "state.json"
MAIN_REPO = REPO
OUT_DIR = ROOT / "evidence"

USERNAME = "m304b_exp_20261228"
PASSWORD = "M304bExp!2026"
KB_NAME = "m3-04b-public-roadmap-snapshot-8d8bf73"
KB_DESC = "M3-04b 固定原文快照：docs/design/personal-agent-roadmap.md @ 8d8bf73（合成账号，隔离 dev）"
SNAPSHOT_SHA_EXPECTED = "be01d96cc42d63cc761bad4b2b34f4ea9bf635ae6a5f16fb1b260d29f48d22e1"

QUESTIONS = [
    {
        "id": "Q1",
        "question": "P1-01 数据与 API 需要交付哪些内容？",
        "target_fact": "PostgreSQL 随笔、不可变修订、标签、发生时间与时区、写入时间、导出、删除；独立迁移与回退演练",
        "target_phrase": "PostgreSQL 随笔、不可变修订、标签、发生时间与时区、写入时间、导出、删除",
    },
    {
        "id": "Q2",
        "question": "首个个人产品里程碑是什么？",
        "target_fact": "用一周真实随笔完成一篇本人愿意保留的文章",
        "target_phrase": "用一周真实随笔完成一篇本人愿意保留的文章",
    },
    {
        "id": "Q3",
        "question": "P2a-01 来源账本的最小字段包括哪些？",
        "target_fact": "用户、空间、来源类型、ID、版本、段落或范围、用途、生成批次",
        "target_phrase": "用户、空间、来源类型、ID、版本、段落或范围、用途、生成批次",
    },
    {
        "id": "Q4",
        "question": "个人记忆能否直接沿用共享 memory 命名空间？",
        "target_fact": "不能，个人记忆需独立归属、生命周期和清理索引，不直接沿用共享 memory 命名空间",
        "target_phrase": "个人记忆需独立归属、生命周期和清理索引",
    },
    {
        "id": "Q5",
        "question": "P1-02 首个可用页面的验收要点是什么？",
        "target_fact": "在现有导航加入「随笔」，手机优先速记、按日浏览、编辑、标签与关键词搜索；桌面列表与详情联动；保存失败保留输入，刷新后能读回，切换账号不残留正文或草稿",
        "target_phrase": "手机优先速记、按日浏览、编辑、标签与关键词搜索",
    },
]


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _register_or_login() -> dict:
    resp = requests.post(f"{BASE}/api/auth/register", json={"username": USERNAME, "password": PASSWORD}, timeout=30)
    if resp.status_code not in (200, 201):
        resp = requests.post(f"{BASE}/api/auth/login", json={"username": USERNAME, "password": PASSWORD}, timeout=30)
    resp.raise_for_status()
    data = resp.json()
    assert data.get("access_token"), data
    return data


def _create_kb(token: str) -> dict:
    resp = requests.post(
        f"{BASE}/api/knowledge_bases/", headers=_headers(token), json={"name": KB_NAME, "description": KB_DESC}, timeout=30
    )
    if resp.status_code in (200, 201):
        return resp.json()
    listed = requests.get(f"{BASE}/api/knowledge_bases/", headers=_headers(token), timeout=30)
    listed.raise_for_status()
    payload = listed.json()
    items = payload.get("items") or payload.get("knowledge_bases") or payload
    for item in items:
        if isinstance(item, dict) and item.get("name") == KB_NAME:
            return item
    resp.raise_for_status()
    return resp.json()


def _find_document(token: str, kb_id: str) -> dict | None:
    resp = requests.get(f"{BASE}/api/documents/", headers=_headers(token), params={"kb_id": kb_id}, timeout=30)
    if resp.status_code != 200:
        return None
    for item in resp.json() or []:
        if isinstance(item, dict) and item.get("filename") == SNAPSHOT.name:
            return item
    return None


def _wait_document(token: str, doc_id: str, timeout_s: int = 300) -> dict:
    deadline = time.time() + timeout_s
    last: dict = {}
    while time.time() < deadline:
        resp = requests.get(f"{BASE}/api/documents/{doc_id}", headers=_headers(token), timeout=30)
        if resp.status_code == 200:
            last = resp.json()
            status = str(last.get("status") or "").lower()
            processing = str(last.get("processing_status") or "").lower()
            if status in ("completed", "published", "active", "failed") or processing in ("completed", "failed"):
                return last
        time.sleep(3)
    return last


def _provenance(token: str, doc_id: str) -> dict:
    resp = requests.get(f"{BASE}/api/documents/{doc_id}/provenance", headers=_headers(token), timeout=30)
    resp.raise_for_status()
    return resp.json()


def _snapshot_sha() -> str:
    return hashlib.sha256(SNAPSHOT.read_bytes()).hexdigest()


def _find_target_chunks(prov: dict, phrase: str, chunks: list[dict] | None = None) -> list[int]:
    """按切片正文中的完整目标短语唯一定位目标切片（评分口径 v2）。

    长章节二次切分时多个子切片共享同一 section 级行范围，行范围不能再用来取首个匹配。
    重建切片数量需与溯源 chunk_count 一致；多个切片都含目标短语时返回空（歧义不猜测）。
    """
    if chunks is None:
        chunks = reconstruct_markdown_chunks(SNAPSHOT.read_text(encoding="utf-8"))
    prov_chunks = prov.get("chunks") or []
    if prov_chunks and len(chunks) != len(prov_chunks):
        return []
    resolved = resolve_target_chunks(chunks, phrase)
    return [int(resolved["chunk_index"])] if resolved["status"] == "unique" else []


def _preflight_guard(expected_instance_id: str, action_label: str) -> tuple[dict, requests.Session]:
    """A0a 统一写入前置门禁：在登录/建号/建库/删文档/上传/提问/写本地状态前核验实例与缓存关闭。

    任何写入入口都必须先通过本函数；expected_instance_id 为空或 /health 实例不符、
    semantic_cache_enabled 非 false 时直接抛 SystemExit，保证零业务写入、零本地状态文件写入。
    全程只读 GET /health，绝不连接或清空 Redis。
    """
    expected = str(expected_instance_id or "").strip()
    if not expected:
        raise SystemExit(f"A0a 安全门禁：{action_label} 必须显式传入非空 --expected-instance-id（零业务写入）")
    guard_session = requests.Session()
    guard_session.trust_env = False
    try:
        preflight = assert_experiment_backend(guard_session, BASE, expected)
    except ExperimentGuardError as exc:
        raise SystemExit(f"A0a 实验后端前置核验未通过（{action_label} 零业务写入）：{exc}") from exc
    return preflight, guard_session


def _bootstrap(expected_instance_id: str = "") -> int:
    preflight, _guard_session = _preflight_guard(expected_instance_id, "--bootstrap 初始化")
    sha = _snapshot_sha()
    if sha != SNAPSHOT_SHA_EXPECTED:
        raise SystemExit(f"snapshot sha mismatch: {sha}")
    auth = _register_or_login()
    token = auth["access_token"]
    user_id = auth["user_id"]
    kb = _create_kb(token)
    kb_id = kb.get("id") or kb.get("kb_id")
    existing = _find_document(token, kb_id)
    if existing:
        doc_id = existing.get("id") or existing.get("document_id")
        existing_detail = _wait_document(token, doc_id, timeout_s=15)
        if str(existing_detail.get("processing_status") or "").lower() == "failed" or str(existing_detail.get("status") or "").lower() in ("failed", "inactive"):
            requests.delete(f"{BASE}/api/documents/{doc_id}", headers=_headers(token), timeout=30)
            existing = None
    if existing:
        doc_id = existing.get("id") or existing.get("document_id")
    else:
        with SNAPSHOT.open("rb") as fh:
            resp = requests.post(
                f"{BASE}/api/documents/upload",
                headers=_headers(token),
                files={"file": (SNAPSHOT.name, fh, "text/markdown")},
                data={"kb_id": kb_id},
                timeout=120,
            )
        resp.raise_for_status()
        uploaded = resp.json()
        doc_id = uploaded.get("id") or uploaded.get("document_id")
    detail = _wait_document(token, doc_id)
    prov = _provenance(token, doc_id)
    state = {
        "username": USERNAME,
        "password": PASSWORD,
        "user_id": user_id,
        "kb_id": kb_id,
        "doc_id": doc_id,
        "document_version": int(prov.get("document_version") or 1),
        "snapshot_path": str(SNAPSHOT),
        "snapshot_sha256": sha,
        "snapshot_source": "git show 8d8bf73:docs/design/personal-agent-roadmap.md",
        "document_detail": detail,
        "provenance_summary": {
            "provenance_status": prov.get("provenance_status"),
            "document_version": prov.get("document_version"),
            "chunk_count": len(prov.get("chunks") or []),
        },
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "experiment_preflight": preflight,
        "expected_instance_id": str(expected_instance_id).strip(),
    }
    targets = {}
    for item in QUESTIONS:
        idx = _find_target_chunks(prov, item["target_phrase"])
        targets[item["id"]] = idx
    state["target_chunks"] = targets
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print("bootstrap state written:", STATE_FILE)
    print("kb", kb_id, "doc", doc_id, "status", detail.get("status"), "chunks", len(prov.get("chunks") or []))
    print("targets", targets)
    return 0


def _ask(token: str, kb_id: str, question: str) -> dict:
    content_parts: list[str] = []
    events: list[dict] = []
    run_id = None
    end_event = None
    error_event = None
    request_payload = {"question": question, "kb_ids": [kb_id], "search_mode": "simple"}
    with requests.post(
        f"{BASE}/api/chat/stream",
        headers={**_headers(token), "Accept": "text/event-stream"},
        json=request_payload,
        stream=True,
        timeout=300,
    ) as resp:
        resp.raise_for_status()
        for raw_line in resp.iter_lines(decode_unicode=True):
            if not raw_line:
                continue
            line = raw_line.strip()
            if not line.startswith("data:"):
                continue
            payload_text = line[5:].strip()
            try:
                event = json.loads(payload_text)
            except json.JSONDecodeError:
                continue
            etype = event.get("type")
            if etype == "run":
                run_id = event.get("run_id")
            elif etype == "content":
                content_parts.append(str(event.get("content") or ""))
            elif etype == "end":
                end_event = event
            elif etype == "error":
                error_event = event
            if etype in ("run", "content", "end", "error"):
                events.append({"type": etype, **({k: v for k, v in event.items() if k not in ("content",)} if etype != "content" else {"chars": len(str(event.get("content") or ""))})})
            if etype == "end":
                break
    return {
        "request_payload": request_payload,
        "run_id": run_id,
        "session_id": (end_event or {}).get("session_id"),
        "answer": "".join(content_parts),
        "end_event": end_event,
        "error_event": error_event,
        "events_summary": events,
    }


def _latest_trace(token: str, session_id: str | None, question: str, visibility_timeout_s: float = 20.0) -> dict | None:
    """查询本次提问对应的 Trace（对 SSE 结束后落库提交延迟做短轮询，绝不重新发起模型提问）。

    原先 SSE 流结束后立即查一次，偶发遇到 Trace 行尚未提交而返回 None（整次样本记 failed）；
    现在只在 Trace 查询 GET 上最多等 20s，模型调用次数不变。
    """
    import time

    params: dict[str, Any] = {"limit": 20, "offset": 0}
    if session_id:
        params["session_id"] = session_id
    deadline = time.monotonic() + max(0.0, float(visibility_timeout_s))
    items: list[dict[str, Any]] = []
    while True:
        resp = requests.get(f"{BASE}/api/traces/", headers=_headers(token), params=params, timeout=30)
        resp.raise_for_status()
        items = resp.json().get("items") or []
        if items:
            for item in items:
                if item.get("question") == question:
                    return item
            # 同一新会话通常只有一条 Trace；若目标问题尚未出现则继续等到超时
        if time.monotonic() >= deadline:
            break
        time.sleep(1.0)
    for item in items:
        if item.get("question") == question:
            return item
    return items[0] if items else None


def _trace_detail(token: str, trace_id: str) -> dict:
    resp = requests.get(f"{BASE}/api/traces/{trace_id}", headers=_headers(token), timeout=30)
    resp.raise_for_status()
    return resp.json()


def _parse_evidence(trace: dict) -> dict:
    ev = trace.get("retrieval_evidence")
    if isinstance(ev, str):
        try:
            ev = json.loads(ev)
        except Exception:
            ev = {}
    return ev or {}


def _stage_find(stages: list[dict], name: str, retrieval_id: str | None = None) -> dict | None:
    for s in stages:
        if s.get("name") != name:
            continue
        if retrieval_id is not None and s.get("retrieval_id") not in (retrieval_id, None):
            continue
        return s
    return None


def _normalize(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _has_all(text: str, groups: list) -> dict:
    norm = _normalize(text)
    raw = text or ""
    out = {}
    for group in groups:
        if isinstance(group, tuple) and len(group) == 2 and isinstance(group[1], (tuple, list)):
            name, tokens = group
        else:
            name, tokens = group[0], group
        out[name] = any(_normalize(tok) in norm or tok in raw for tok in tokens)
    return out


def evaluate_answer(qid: str, answer: str) -> dict:
    """固定规则答案评估（确定性；仅基于答案文本，不修改原始证据）。"""
    raw = answer or ""
    norm = _normalize(raw)
    flags: list[str] = []
    checks: dict[str, bool] = {}
    if qid == "Q1":
        groups = {
            "postgres_notes": ("PostgreSQL随笔", "PostgreSQL 随笔", "postgres"),
            "immutable_revision": ("不可变修订",),
            "tags": ("标签",),
            "event_time_timezone": ("发生时间与时区", "发生时间", "时区"),
            "created_time": ("写入时间",),
            "export": ("导出",),
            "delete": ("删除",),
            "independent_migration_rollback": ("独立迁移与回退", "迁移与回退", "回退演练"),
        }
        checks = _has_all(raw, [(k, v) for k, v in groups.items()])
        missing = [k for k, ok in checks.items() if not ok]
        if not missing:
            label = "correct"
        elif len(missing) <= 2:
            label = "partial"
        else:
            label = "incorrect"
            flags.append("core_omitted")
    elif qid == "Q2":
        checks = _has_all(
            raw,
            [
                ("one_week", ("一周", "7天", "七天")),
                ("real_notes", ("真实随笔", "真实记录")),
                ("willing_to_keep", ("愿意保留",)),
                ("article", ("文章", "成文")),
            ],
        )
        if all(checks.values()):
            label = "correct"
        else:
            label = "incorrect"
            flags.append("core_milestone_omitted")
            if re.search(r"V1[–\-—~]V4|V1\s*阶段|起始里程碑", raw):
                flags.append("answered_with_stage_map_instead_of_milestone")
    elif qid == "Q3":
        groups = {
            "user": ("用户",),
            "space": ("空间",),
            "source_type": ("来源类型",),
            "id": ("ID",),
            "version": ("版本",),
            "span": ("段落或范围", "段落", "范围"),
            "purpose": ("用途",),
            "batch": ("生成批次",),
        }
        checks = _has_all(raw, [(k, v) for k, v in groups.items()])
        count_claim = None
        m = re.search(r"(?:以下|包括|共|为)?\s*([一二三四五六七八九十0-9]+)\s*(?:项|个)", raw)
        if m:
            token = m.group(1)
            mapping = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
            count_claim = int(token) if token.isdigit() else mapping.get(token)
        listed = sum(1 for v in checks.values() if v)
        if count_claim is not None and listed >= 8 and count_claim != listed:
            flags.append("count_contradiction")
        if all(checks.values()) and "count_contradiction" not in flags:
            label = "correct"
        elif listed >= 6:
            label = "partial" if "count_contradiction" not in flags else "incorrect"
        else:
            label = "incorrect"
    elif qid == "Q4":
        checks = _has_all(
            raw,
            [
                ("cannot_directly_reuse", ("不能直接沿用", "不可直接沿用", "不得直接沿用", "不能沿用", "禁止直接", "不直接沿用")),
                ("shared_memory_namespace", ("共享memory", "共享的memory", "共享memory命名空间", "共享的 `memory`", "共享 memory")),
                ("independent_ownership", ("独立归属",)),
                ("lifecycle", ("生命周期",)),
                ("cleanup_index", ("清理索引",)),
            ],
        )
        # 更宽松：否定词 + memory/命名空间，加 独立归属/生命周期/清理索引
        neg = bool(re.search(r"(不能|不可|不得|禁止|不直接|不应|无法)[^。；\n]{0,20}(memory|命名空间|沿用)", raw, re.I))
        checks["cannot_directly_reuse"] = checks["cannot_directly_reuse"] or neg
        if all(checks.values()):
            label = "correct"
        else:
            label = "incorrect"
            if not neg:
                flags.append("core_judgment_wrong_or_missing")
            else:
                flags.append("supporting_reasons_missing")
    elif qid == "Q5":
        checks = _has_all(
            raw,
            [
                ("nav_entry", ("导航", "入口")),
                ("notes_label", ("随笔",)),
                ("mobile_first_capture", ("手机优先", "手机端", "速记")),
                ("browse_by_day", ("按日浏览", "按时间线", "按日")),
                ("edit", ("编辑",)),
                ("tag_search", ("标签", "关键词搜索")),
                ("desktop_list_detail", ("列表与详情", "列表", "详情")),
                ("save_failure_keeps_input", ("保存失败", "保留输入", "保留用户输入")),
                ("refresh_readback", ("刷新", "读回")),
                ("account_switch_no_residue", ("切换账号", "不残留")),
            ],
        )
        missing = [k for k, v in checks.items() if not v]
        if not missing:
            label = "correct"
        elif len(missing) <= 2:
            label = "partial"
        else:
            label = "incorrect"
    else:
        label = "unknown"
    return {"label": label, "checks": checks, "flags": flags, "rule_version": 1}


def _analyze_trace(
    trace: dict,
    question: dict,
    doc_id: str,
    target_chunks: list[int],
    arm: int,
    end_event: dict | None = None,
    chunks: list[dict] | None = None,
) -> dict:
    rev = _parse_evidence(trace)
    retrievals = rev.get("retrievals") or []
    r0 = retrievals[0] if retrievals else {}
    r_stages = rev.get("stages") or []
    trace_stages = trace.get("stages") or []

    fusion = _stage_find(r_stages, "fusion", r0.get("retrieval_id"))
    rerank = _stage_find(r_stages, "rerank", r0.get("retrieval_id"))
    top_k = _stage_find(r_stages, "top_k_truncation", r0.get("retrieval_id"))
    gate = _stage_find(r_stages, "relevance_gate", r0.get("retrieval_id"))
    plan = _stage_find(r_stages, "retrieval_plan", r0.get("retrieval_id"))
    fusion_detail = (fusion or {}).get("detail") or {}
    rerank_detail = (rerank or {}).get("detail") or {}
    rerank_reason = (rerank or {}).get("reason")
    rerank_status = (rerank or {}).get("status")

    rrf_top_k = fusion_detail.get("rrf_top_k")
    fusion_selection = fusion_detail.get("selection")
    rerank_applied = fusion_detail.get("rerank_applied")
    if fusion_selection == "rrf_top_k" and rerank_reason == "rerank_disabled" and rerank_applied is False:
        rerank_path = "rrf_no_rerank_normal"
    elif (
        rerank_reason in ("rerank_fallback", "rerank_fallback_top_k")
        or rerank_detail.get("branch") == "rrf_fallback"
        or rerank_status == "failed"
    ):
        rerank_path = "rerank_model_failure_fallback"
    elif fusion_selection == "rerank_window":
        rerank_path = "rerank_executed"
    else:
        rerank_path = "other_or_missing"

    fusion_candidates = (fusion or {}).get("candidates") or []
    topk_candidates = (top_k or {}).get("candidates") or []
    context_keys = list(((r0.get("context") or {}).get("candidate_keys") or []))
    kb_results = trace.get("kb_results") or []
    context_chunk_indices = []
    for item in kb_results:
        meta = item.get("metadata") or {}
        context_chunk_indices.append(meta.get("chunk_index"))

    target_keys = [f"{doc_id}#{idx}" for idx in target_chunks]
    target_fusion_rank = None
    target_fusion_disposition = None
    for cand in fusion_candidates:
        if cand.get("candidate_id") in target_keys:
            target_fusion_rank = cand.get("rank")
            target_fusion_disposition = cand.get("disposition")
            break
    target_recalled_top_k = any(c.get("candidate_id") in target_keys for c in topk_candidates)
    target_in_context = any(k in context_keys for k in target_keys)
    target_context_position = None
    for i, key in enumerate(context_keys, 1):
        if key in target_keys:
            target_context_position = i
            break

    answer = str(trace.get("final_answer") or "")
    citation_resolution = resolve_citations(
        answer, end_event, doc_id, kb_results, chunks, question["target_phrase"]
    )
    citations = list(citation_resolution["citations"])
    cited_out_of_range = [
        u["index"]
        for u in citation_resolution["unknown_citations"]
        if u.get("reason") in ("index_not_in_final_sources", "missing_sources")
    ]
    cited_chunks = []
    for c in citation_resolution["resolved_citations"]:
        cited_chunks.append(
            {
                "citation": c["index"],
                "status": c.get("status"),
                "chunk_index": c.get("chunk_index"),
                "document_id": c.get("document_id"),
                "contains_target_phrase": c.get("contains_target_phrase"),
            }
        )
    target_supporting_citations = [
        c["index"]
        for c in citation_resolution["resolved_citations"]
        if c.get("status") == "resolved" and c.get("contains_target_phrase")
    ]
    kb_meta = []
    for item in kb_results:
        meta = item.get("metadata") or {}
        kb_meta.append(
            {
                "chunk_index": meta.get("chunk_index"),
                "document_id": meta.get("document_id"),
                "rerank_fallback": meta.get("rerank_fallback"),
                "score_source": meta.get("score_source"),
                "rerank_score": meta.get("rerank_score"),
                "rrf_score": meta.get("rrf_score"),
                "dense_score": meta.get("dense_score"),
                "sparse_score": meta.get("sparse_score"),
            }
        )

    answer_ref = rev.get("answer_ref") or {}
    validity = answer_ref.get("validity") if isinstance(answer_ref.get("validity"), dict) else None
    config = rev.get("config") or {}
    return {
        "trace_summary": {
            "trace_id": trace.get("id"),
            "question": trace.get("question"),
            "final_answer": answer,
            "final_answer_sha256_prefix": hashlib.sha256(answer.encode("utf-8")).hexdigest()[:16],
            "answer_chars": len(answer),
            "total_latency_ms": trace.get("total_latency_ms"),
            "fallback_triggered": trace.get("fallback_triggered"),
            "fallback_reason": trace.get("fallback_reason"),
            "token_usage": trace.get("token_usage"),
            "trace_stage_names": [s.get("name") for s in trace_stages],
            "semantic_cache_hit": not any(s.get("name") == "kb_retrieval" for s in trace_stages)
            or not retrievals,
        },
        "effective_config": config,
        "retrieval": {
            "path": r0.get("path"),
            "status": r0.get("status"),
            "reason": r0.get("reason"),
            "latency_ms": r0.get("latency_ms"),
            "retrieval_count": len(retrievals),
            "retrieval_plan_branch": (plan or {}).get("detail", {}).get("branch"),
            "hybrid_enabled": (plan or {}).get("detail", {}).get("hybrid_enabled"),
            "fusion_selection": fusion_selection,
            "fusion_rrf_top_k": rrf_top_k,
            "fusion_rerank_applied": rerank_applied,
            "fusion_rerank_n": fusion_detail.get("rerank_n"),
            "rerank_status": rerank_status,
            "rerank_reason": rerank_reason,
            "rerank_detail_branch": rerank_detail.get("branch"),
            "rerank_applied_detail": rerank_detail.get("rerank_applied"),
            "rerank_pairs": rerank_detail.get("rerank_pairs"),
            "rerank_path_classification": rerank_path,
            "top_k_after": (top_k or {}).get("detail", {}).get("after"),
            "top_k_limit": (top_k or {}).get("detail", {}).get("limit"),
            "gate_has_relevant": (gate or {}).get("detail", {}).get("has_relevant"),
            "gate_threshold": (gate or {}).get("detail", {}).get("threshold"),
            "gate_chunk_count": (gate or {}).get("detail", {}).get("chunk_count"),
            "context_keys": context_keys,
            "context_chunk_indices": context_chunk_indices,
            "kb_results_meta": kb_meta,
        },
        "target": {
            "target_chunks": target_chunks,
            "target_keys": target_keys,
            "fusion_rank": target_fusion_rank,
            "fusion_disposition": target_fusion_disposition,
            "recalled_in_top_k": target_recalled_top_k,
            "in_context": target_in_context,
            "context_position": target_context_position,
        },
        "citations": {
            "citations": citations,
            "out_of_range": cited_out_of_range,
            "cited_chunks": cited_chunks,
            "target_supporting_citations": target_supporting_citations,
            "has_citation": bool(citations),
            "all_in_range": bool(citations) and not citation_resolution["unknown_citations"],
            "target_supported_by_citation": bool(target_supporting_citations),
            "target_phrase_supported": citation_resolution["target_phrase_supported"],
            "resolution": {
                key: citation_resolution[key]
                for key in (
                    "version",
                    "mapping_status",
                    "mapping_errors",
                    "status",
                    "unknown_citations",
                    "resolved_citations",
                )
            },
        },
        "answer_ref": {
            "validity": validity,
            "finish_reason": answer_ref.get("finish_reason"),
            "answer_completed": answer_ref.get("completed"),
        },
    }



def _build_observed_environment(calls: list[dict[str, Any]]) -> dict[str, Any]:
    """仅由已完成且通过守卫的 Trace 观测值聚合环境信息（绝不预填声明常量）。"""
    top_k_vals: set = set()
    model_ids: set = set()
    tpl_shas: set = set()
    cache_flags: set = set()
    inst_ids: set = set()
    completed_n = 0
    for c in calls or []:
        if not isinstance(c, dict) or c.get("status") != "completed":
            continue
        attempts = [a for a in (c.get("attempts") or []) if a.get("outcome") == "completed"]
        if not attempts:
            continue
        completed_n += 1
        a = attempts[-1]
        eff = (a.get("analysis") or {}).get("effective_config") or {}
        if isinstance(eff.get("TOP_K"), int):
            top_k_vals.add(eff["TOP_K"])
        if "SEMANTIC_CACHE_ENABLED" in eff:
            cache_flags.add(bool(eff.get("SEMANTIC_CACHE_ENABLED")))
        obs = a.get("runtime_observed") or {}
        if obs.get("resolved_model_id"):
            model_ids.add(str(obs["resolved_model_id"]))
        if obs.get("prompt_template_sha256"):
            tpl_shas.add(str(obs["prompt_template_sha256"]))
        if obs.get("app_instance_id"):
            inst_ids.add(str(obs["app_instance_id"]))
    return {
        "source": "trace retrieval_evidence.config + runtime_observed (observed, not declared)",
        "observed_completed_calls": completed_n,
        "top_k_values": sorted(top_k_vals),
        "resolved_model_ids": sorted(model_ids),
        "prompt_template_sha256s": sorted(tpl_shas),
        "semantic_cache_enabled_values": sorted(cache_flags),
        "app_instance_ids": sorted(inst_ids),
        "complete_observation": (
            completed_n > 0 and len(top_k_vals) == 1 and len(model_ids) == 1 and len(tpl_shas) == 1
            and cache_flags == {False}
        ),
    }


def _collect(args: argparse.Namespace) -> int:
    expected_instance_id = str(getattr(args, "expected_instance_id", "") or "").strip()
    # A0a：前置核验必须在登录、out_dir 创建与任何模型提问之前通过
    preflight, guard_session = _preflight_guard(expected_instance_id, "采集")

    if not STATE_FILE.exists():
        raise SystemExit("state.json missing: run --bootstrap first")
    state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    sha = _snapshot_sha()
    if sha != state.get("snapshot_sha256"):
        raise SystemExit(f"snapshot changed: {sha} != {state.get('snapshot_sha256')}")
    login_user = str(state.get("username") or USERNAME)
    login_pw = str(state.get("password") or PASSWORD)
    login_resp = requests.post(f"{BASE}/api/auth/login", json={"username": login_user, "password": login_pw}, timeout=30)
    login_resp.raise_for_status()
    auth = login_resp.json()
    token = auth["access_token"]
    kb_id = state["kb_id"]
    doc_id = state["doc_id"]
    prov = _provenance(token, doc_id)
    # 目标切片按固定快照与当前 provenance 重新定位（不沿用旧切片号）
    chunks = reconstruct_markdown_chunks(SNAPSHOT.read_text(encoding="utf-8"))
    targets = {q["id"]: _find_target_chunks(prov, q["target_phrase"], chunks) for q in QUESTIONS}

    only = {x.strip().upper() for x in (args.only or "").split(",") if x.strip()}
    selected = [q for q in QUESTIONS if not only or q["id"].upper() in only]
    rounds = int(args.rounds)
    planned = len(selected) * rounds
    started = datetime.now(timezone.utc).isoformat()
    out_dir = Path(args.out_dir) if args.out_dir else OUT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"m3-04b-topk{args.arm}-{args.tag or 'run'}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    out_file = out_dir / f"{stem}.json"

    registry = REPO / "backend/configs/model_registry.dev-lmstudio.json"
    evidence: dict[str, Any] = {
        "schema": "m3-04b-raw-evidence-v2",
        "experiment": "m3-04b-controlled-pretest",
        "collector_version": "m3-04b-collector-v2.1-no-flush",
        "scoring_version": "m3-04b-scoring-v2",
        "cache_policy": {
            "mode": preflight.get("cache_policy", "backend_cache_disabled_no_redis_flush"),
            "redis_flush_performed": False,
            "expected_instance_id": expected_instance_id,
            "preflight_health": preflight,
        },
        "arm_top_k": int(args.arm),
        "tag": args.tag,
        "only": sorted(only),
        "rounds_planned": rounds,
        "planned_calls": planned,
        "selected_questions": [q["id"] for q in selected],
        "started_at": started,
        "finished_at": None,
        "aborted_by_guard": False,
        "environment_declaration_note": "environment 中 model/embedding_model/维度与 controlled_variables 为运行前声明，实际观测值见 observed_environment",
        "observed_environment": _build_observed_environment([]),
        "environment": {
            "base_url": BASE,
            "expected_instance_id": expected_instance_id,
            "model_registry_file": str(registry),
            "model_registry_sha256": hashlib.sha256(registry.read_bytes()).hexdigest(),
            "model": "qwen3.5-4b",
            "embedding_model": "text-embedding-qwen3-embedding-0.6b",
            "embedding_dimension": 1024,
            "snapshot_path": state["snapshot_path"],
            "snapshot_sha256": sha,
            "snapshot_source": state["snapshot_source"],
            "kb_id": kb_id,
            "doc_id": doc_id,
            "document_version": int(prov.get("document_version") or 1),
            "chunk_count": len(prov.get("chunks") or []),
            "backend_git_commit": args.backend_commit or "unknown",
            "frontend_git_commit": args.frontend_commit or "unknown",
            "controlled_variables": {
                "KB_RERANK_ENABLED": "false",
                "KB_ENABLE_HYBRID_SEARCH": "true",
                "KB_MULTI_QUERY_ENABLED": "false",
                "KB_SECTION_EXPAND_ENABLED": "false",
                "KB_NEIGHBOR_EXPAND_ENABLED": "false",
                "KB_HYBRID_RERANK_TOP_K": "3",
                "TOP_K": str(args.arm),
            },
            "varying_variable": "TOP_K",
        },
        "questions_spec": selected,
        "target_chunks_by_question": targets,
        "calls": [],
    }

    def write_out() -> None:
        evidence["observed_environment"] = _build_observed_environment(evidence["calls"])
        tmp = out_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(evidence, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        tmp.replace(out_file)

    def abort_for_guard(call_rec: dict[str, Any], reason: str) -> None:
        call_rec["status"] = "guard_rejected"
        call_rec["error"] = reason
        evidence["calls"].append(call_rec)
        evidence["aborted_by_guard"] = True
        evidence["guard_abort_reason"] = reason
        evidence["finished_at"] = datetime.now(timezone.utc).isoformat()
        evidence["calls_attempted"] = len(evidence["calls"])
        evidence["calls_completed"] = sum(1 for c in evidence["calls"] if c["status"] == "completed")
        evidence["calls_failed"] = evidence["calls_attempted"] - evidence["calls_completed"]
        write_out()

    write_out()
    print("collecting", planned, "calls ->", out_file)
    aborted = False
    for rnd in range(1, rounds + 1):
        for q in selected:
            call_rec: dict[str, Any] = {
                "question_id": q["id"],
                "round": rnd,
                "arm_top_k": int(args.arm),
                "status": "attempted",
                "cache_policy": "backend_cache_disabled_no_redis_flush",
                "attempts": [],
                "collected_at": None,
                "error": None,
            }
            target_chunks = targets.get(q["id"]) or []
            completed = False
            attempt = 1
            attempt_rec: dict[str, Any] = {
                "attempt": attempt,
                "guard_preflight": None,
                "asked_at": datetime.now(timezone.utc).isoformat(),
            }
            # 1) 每次提问前实时确认当前 BASE 后端仍是实验实例且缓存开关关闭
            try:
                attempt_rec["guard_preflight"] = assert_experiment_backend(
                    guard_session, BASE, expected_instance_id
                )
            except ExperimentGuardError as exc:
                attempt_rec["outcome"] = "guard_preflight_rejected"
                attempt_rec["error"] = str(exc)
                call_rec["attempts"].append(attempt_rec)
                abort_for_guard(call_rec, f"提问前后端守卫拒绝：{exc}")
                aborted = True
                break

            attempt_rec["asked_at"] = datetime.now(timezone.utc).isoformat()
            try:
                answer = _ask(token, kb_id, q["question"])
                attempt_rec["ask"] = answer
                trace_item = _latest_trace(token, answer.get("session_id"), q["question"])
                if not trace_item:
                    raise RuntimeError("no trace returned")
                trace_id = trace_item.get("id")
                trace = _trace_detail(token, trace_id)
                attempt_rec["trace_id"] = trace_id

                # 2) 落库 Trace 缓存与实例守卫：缓存命中/开关未关/实例不符不计入有效样本并终止
                guard_reasons = inspect_trace_cache_and_instance(trace, expected_instance_id)
                if guard_reasons:
                    attempt_rec["outcome"] = "guard_trace_rejected"
                    attempt_rec["guard_reasons"] = guard_reasons
                    call_rec["attempts"].append(attempt_rec)
                    abort_for_guard(call_rec, f"Trace 缓存/实例守卫拒绝：{guard_reasons}")
                    aborted = True
                    break

                attempt_rec["runtime_observed"] = next(
                    (st.get("detail") for st in (trace.get("stages") or [])
                     if isinstance(st, dict) and st.get("name") == "runtime_observed"),
                    None,
                )
                analyzed = _analyze_trace(
                    trace,
                    q,
                    doc_id,
                    target_chunks,
                    int(args.arm),
                    end_event=answer.get("end_event"),
                    chunks=chunks,
                )
                attempt_rec["analysis"] = analyzed
                attempt_rec["trace_final_answer"] = trace.get("final_answer")
                attempt_rec["answer_equals_trace"] = analyzed["trace_summary"]["final_answer"] == answer.get("answer")
                attempt_rec["answer_eval"] = evaluate_answer(q["id"], str(trace.get("final_answer") or ""))
                cfg_topk = analyzed["effective_config"].get("TOP_K")
                if cfg_topk != int(args.arm):
                    attempt_rec["outcome"] = "config_top_k_mismatch"
                    call_rec["attempts"].append(attempt_rec)
                    abort_for_guard(call_rec, f"trace config TOP_K={cfg_topk} expected {args.arm}")
                    aborted = True
                    break

                attempt_rec["outcome"] = "completed"
                call_rec["attempts"].append(attempt_rec)
                call_rec["status"] = "completed"
                call_rec["collected_at"] = datetime.now(timezone.utc).isoformat()
                evidence["calls"].append(call_rec)
                write_out()
                completed = True
                print(
                    "ok",
                    q["id"],
                    "r",
                    rnd,
                    "arm",
                    args.arm,
                    "target_recalled",
                    analyzed["target"]["recalled_in_top_k"],
                    "in_ctx",
                    analyzed["target"]["in_context"],
                    "latency",
                    analyzed["trace_summary"].get("total_latency_ms"),
                    "eval",
                    attempt_rec["answer_eval"]["label"],
                    attempt_rec["answer_eval"]["flags"],
                )
            except Exception as exc:  # noqa: BLE001
                attempt_rec["outcome"] = "error"
                attempt_rec["error"] = f"{type(exc).__name__}: {exc}"
                call_rec["attempts"].append(attempt_rec)
                call_rec["status"] = "failed"
                call_rec["error"] = attempt_rec["error"]
                evidence["calls"].append(call_rec)
                write_out()
                print("failed (not counted)", q["id"], "r", rnd, attempt_rec["error"])
            if aborted:
                break
        if aborted:
            break

    if not aborted:
        evidence["finished_at"] = datetime.now(timezone.utc).isoformat()
        evidence["calls_attempted"] = len(evidence["calls"])
        evidence["calls_completed"] = sum(1 for c in evidence["calls"] if c["status"] == "completed")
        evidence["calls_failed"] = evidence["calls_attempted"] - evidence["calls_completed"]
        write_out()
    print("done:", evidence["calls_completed"], "/", planned, "->", out_file)
    return 0 if (not aborted and evidence["calls_completed"] == planned) else 2


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bootstrap", action="store_true")
    parser.add_argument("--arm", type=int, choices=[3, 6])
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--only", default="")
    parser.add_argument("--tag", default="")
    parser.add_argument("--out-dir", default="")
    parser.add_argument("--backend-commit", default="")
    parser.add_argument("--frontend-commit", default="")
    parser.add_argument("--root", default="")
    parser.add_argument("--base-url", default="")
    parser.add_argument("--expected-instance-id", default="")
    args = parser.parse_args()
    if args.root:
        global ROOT, SNAPSHOT, STATE_FILE, MAIN_REPO, BASE
        ROOT = Path(args.root).resolve()
        MAIN_REPO = ROOT.parents[2]
        SNAPSHOT = ROOT / "snapshot/personal-agent-roadmap.md"
        STATE_FILE = ROOT / "state.json"
    if args.base_url:
        BASE = args.base_url.rstrip("/")
    if args.bootstrap:
        return _bootstrap(expected_instance_id=str(args.expected_instance_id or ""))
    if args.arm is None:
        raise SystemExit("--arm 3|6 required")
    return _collect(args)


if __name__ == "__main__":
    sys.exit(main())
