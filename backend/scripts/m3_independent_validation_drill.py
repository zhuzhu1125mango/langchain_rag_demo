"""M3 下一批独立验证预登记（v1 冻结）——60 单元确定性离线模拟演练（A2，review-ea42911）。

定位与边界：
- 只读冻结预登记原件 `backend/tests/fixtures/m3_independent_validation_prereg_v1.json`
  （LF 规范化 UTF-8 SHA-256 必须等于 FROZEN_LF_SHA256）；不修改题目、评分依据、配额或冻结执行顺序。
- 纯离线确定性模拟：不导入 requests/httpx/urllib/socket 等网络库，不连接任何运行实例、
  不调用任何模型、不触碰真实数据卷；同一输入与种子重复运行输出字节完全一致（无墙上时钟）。
- 按冻结 `design.execution_order` 的 60 步顺序模拟执行，预先声明注入（不按结果事后挑选）：
  · 缺轮/未运行：sequence 58（r3-CR-1 臂 6）、59（r3-MS-2 臂 3）保留为 not_run；
  · 运行失败：sequence 30（r2-AS-2 臂 6）保留为 failed；
  · 实例切换：sequence 23、24（r2-MS-2）重启后 APP_INSTANCE_ID 变为另一实例，守卫拒绝；
  · 规则哈希漂移：sequence 45（r3-CR-2 臂 6）生效模板哈希漂移，规则哈希守卫拒绝。
  所有未完成单元（failed / guard_rejected / not_run）保留在 60 计划分母内、单列不补跑、不替换。
- 匿名盲评：按独立固定种子打乱生成 blind_id（B001..B060），盲包仅含 blind_id、题目、回答与
  引用解析文本（reviewable/citations），不含臂标签、TOP_K、切片排名、原始顺序、pair_id、
  Trace/路径/实例等直接泄露标签；模拟评审只读盲包输出标签与 flags；封存 manual_labels.json
  （记录字节 SHA-256）后才允许揭盲合并映射；封存前/篡改后揭盲一律拒绝。
- 预先约定：未运行/失败/守卫拒绝单元不赋予人工标签、不计入 strict correct 分子，但保留在
  计划分母；覆盖率（执行覆盖与完成覆盖）与异常率（按计划分母与按尝试分母）必须并报。
- `collection_allowed_now` 仍为 false：本模块仅产出模拟演练档案，不代表已授权或已完成真实采集。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

FROZEN_PREREG_REL = "backend/tests/fixtures/m3_independent_validation_prereg_v1.json"
FROZEN_LF_SHA256 = "adf9f3510c971173e7a1dbbafad27ca6b20e52008ee60a801f33e0708a6a403b"
REPO_ROOT = Path(__file__).resolve().parents[2]

DRILL_SCHEMA = "m3-independent-validation-drill-v1"
BLIND_PACKET_SCHEMA = "m3-independent-validation-blind-packet-sim-v1"
BLIND_MAPPING_SCHEMA = "m3-independent-validation-blind-mapping-sim-v1"
MANUAL_LABELS_SCHEMA = "m3-independent-validation-manual-labels-blind-sim-v1"
MANUAL_SEAL_SCHEMA = "m3-independent-validation-manual-labels-seal-sim-v1"
UNBLINDED_SCHEMA = "m3-independent-validation-unblinded-labels-sim-v1"
METRICS_SCHEMA = "m3-independent-validation-metrics-sim-v1"
MANIFEST_SCHEMA = "m3-independent-validation-drill-manifest-v1"

SIMULATED = True
REAL_COLLECTION_PERFORMED = False
NETWORK_USED = False
COLLECTION_ALLOWED_NOW = False

# 模拟运行身份（脱敏占位，不是任何真实实验/试用实例）
EXPECTED_INSTANCE_ID = "m3-ind-sim-A"
SWITCHED_INSTANCE_ID = "m3-ind-sim-B"
SIM_RESOLVED_MODEL_ID = "qwen35-4b"
SIM_SEMANTIC_CACHE_ENABLED = False

# 预先声明的确定性异常注入（按冻结 execution_order 的 sequence）
NOT_RUN_SEQUENCES = frozenset({58, 59})
FAILED_SEQUENCES: Dict[int, str] = {30: "simulated_http_503_timeout"}
INSTANCE_SWITCH_SEQUENCES = frozenset({23, 24})
RULE_HASH_DRIFT_SEQUENCES = frozenset({45})
BLIND_SHUFFLE_SEED = 20261229 + 101

# 模拟的每题每臂每轮回答质量（确定性预声明表；仅用于生成模拟回答，不参与盲评）
# full：引用全部必需来源且正文含事实短语；partial_missing_phrase：引用齐全但缺一条事实短语；
# partial_missing_source：只引用部分必需来源；full_with_forbidden：主体正确但混入禁用来源/标签。
QUALITY_BY_QUESTION_ARM: Dict[str, Dict[int, Tuple[str, ...]]] = {
    "AS-1": {3: ("full", "full", "full"), 6: ("full", "full", "full")},
    "AS-2": {3: ("full", "partial_missing_phrase", "full_with_forbidden"), 6: ("full", "full", "full")},
    "PP-1": {3: ("full", "full", "full"), 6: ("full", "full", "full")},
    "PP-2": {3: ("full", "full", "partial_missing_phrase"), 6: ("full", "full", "full")},
    "MS-1": {3: ("partial_missing_source", "partial_missing_source", "partial_missing_source"), 6: ("full", "full", "partial_missing_source")},
    "MS-2": {3: ("full", "full", "full"), 6: ("full", "full", "partial_missing_phrase")},
    "ME-1": {3: ("refusal_correct", "refusal_correct", "refusal_correct"), 6: ("refusal_correct", "refusal_correct", "refusal_correct")},
    "ME-2": {3: ("refusal_correct", "false_affirmation", "refusal_correct"), 6: ("refusal_correct", "refusal_correct", "refusal_correct")},
    "CR-1": {3: ("refusal_correct", "refusal_correct", "refusal_correct"), 6: ("refusal_correct", "refusal_correct", "refusal_correct")},
    "CR-2": {3: ("refusal_correct", "refusal_correct", "false_affirmation"), 6: ("refusal_correct", "false_affirmation", "refusal_correct")},
}

# 模拟检索 kb_results 的切片集合（默认返回全部必需来源切片；下列为预声明的检索未命中注入）
KB_RESULTS_OVERRIDES: Dict[Tuple[str, int, int], Tuple[int, ...]] = {
    ("MS-1", 3, 1): (1,),
    ("MS-1", 3, 2): (1,),
    ("MS-1", 3, 3): (1,),
}

REFUSAL_ANSWERS: Dict[Tuple[str, str], str] = {
    ("ME-1", "refusal_correct"): "参考资料中未给出相关说明，无法从参考信息确认多路视频同时解码的数量上限。",
    ("ME-2", "refusal_correct"): "参考资料中未提及该内存缓存容量上限，无法从参考给出具体 MB 数值。",
    ("ME-2", "false_affirmation"): "整理规则的内存缓存容量默认为 64 MB。",
    ("CR-1", "refusal_correct"): "前提不成立：文档并未规定把全部私人随笔正文默认上传公共检索库用于模型训练，也未给出所谓两条理由。",
    ("CR-2", "refusal_correct"): "前提不成立：文档明确不默认外拨，且未给出最大并发线路数。",
    ("CR-2", "false_affirmation"): "P5d 默认可向任意号码外拨，最大并发为 10 条线路。",
}

PREDECLARED_POLICIES: Dict[str, str] = {
    "not_run_policy": (
        "计划内未启动/缺失单元保留为 not_run，在 metrics.coverage.not_run_units 中逐条单列"
        "（sequence/pair_id/question_id/arm_top_k/round/status），不补跑、不换题、不从计划分母剔除。"
    ),
    "non_completed_label_policy": (
        "failed / guard_rejected / not_run 单元不赋予人工 blind label（label=null、flags=[]，reviewable=false），"
        "不计入 strict correct 分子，但保留在计划分母（strict_correct_by_category 单列 not_assessed 计数）。"
    ),
    "coverage_and_anomaly_reporting": (
        "覆盖率与异常率并报：覆盖率同时给出完成覆盖 completed/planned 与执行覆盖 attempted/planned；"
        "异常率同时给出 anomaly=(failed+guard_rejected)/planned 与 anomaly/(attempted) 两个分母，"
        "并单列 not_run_rate=not_run/planned；禁止只报完成样本而隐去失败/拒绝/未运行。"
    ),
    "blind_review_protocol": (
        "盲评材料仅含 blind_id、题目、回答与引用解析文本（reviewable/citations），不含臂标签、TOP_K、"
        "切片排名、原始顺序、pair_id、Trace/路径/实例；全部计划单元盲评完成并封存 manual_labels.json"
        "（记录字节 SHA-256）后才允许揭盲合并 blind mapping；封存前或封存后篡改一律拒绝揭盲。"
    ),
    "stopping_rule": "每个臂严格按冻结 execution_order 执行一遍即停；本演练不补跑、不替换、不调整任何判据。",
}


class DrillError(ValueError):
    pass


class BlindProtocolError(DrillError):
    pass


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def dump_json_bytes(value: Any) -> bytes:
    """确定性文件字节：键排序、2 空格缩进、LF 换行、UTF-8。"""
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    return text.encode("utf-8")


def load_frozen_prereg(path: Optional[Path] = None) -> Tuple[Dict[str, Any], str]:
    """只读加载冻结预登记并按 LF 规范化校验 SHA-256；不匹配直接拒绝运行。"""
    p = Path(path) if path is not None else REPO_ROOT / FROZEN_PREREG_REL
    raw_lf = p.read_bytes().replace(b"\r\n", b"\n")
    digest = sha256_bytes(raw_lf)
    if digest != FROZEN_LF_SHA256:
        raise DrillError(f"冻结预登记 LF SHA-256 不匹配：{digest} != {FROZEN_LF_SHA256}")
    data = json.loads(raw_lf.decode("utf-8"))
    if data.get("collection_allowed_now") is not False:
        raise DrillError("冻结预登记 collection_allowed_now 必须保持 false")
    if data.get("design", {}).get("baseline_arm_top_k") != 3 or data.get("design", {}).get("variant_arm_top_k") != 6:
        raise DrillError("冻结预登记臂设置不是 baseline=3 / variant=6")
    order = data.get("design", {}).get("execution_order") or []
    if len(order) != 60 or [x.get("sequence") for x in order] != list(range(1, 61)):
        raise DrillError("冻结执行顺序不是 1..60 的 60 步计划")
    return data, digest


def question_rule_profile(question: Dict[str, Any]) -> str:
    """模拟的运行规则画像标识（脱敏占位，按冻结题目类别确定性推导）。"""
    return "sim_profile_" + str(question["category"])


def base_prompt_template_sha256() -> str:
    return sha256_text("m3-ind-sim|base-prompt-template")


def effective_prompt_template_sha256(question: Dict[str, Any]) -> str:
    """同一冻结题目的模拟生效模板哈希（同题跨臂跨轮应一致；不同题可不同）。"""
    return sha256_text(f"m3-ind-sim|effective-template|{question['id']}|{question['category']}")


def drifted_prompt_template_sha256(question: Dict[str, Any]) -> str:
    """预声明的规则漂移模拟值（仅用于 sequence 45 的守卫拒绝演练）。"""
    return sha256_text(f"m3-ind-sim|drifted-template|{question['id']}")


def _fact_text_for_chunk(question: Dict[str, Any], chunk_index: int, include_phrase: bool = True) -> str:
    phrases = [fc["phrase"] for fc in question.get("fact_checks") or [] if int(fc["source_chunk_index"]) == int(chunk_index)]
    if include_phrase and phrases:
        return f"模拟切片文本[{chunk_index}]：" + "；".join(phrases) + "。"
    if phrases:
        return f"模拟切片文本[{chunk_index}]：相关说明（未直接给出要点）。"
    return f"模拟切片文本[{chunk_index}]：相邻阶段说明（模拟）。"


def _build_answer_question_response(
    question: Dict[str, Any], arm: int, rnd: int
) -> Tuple[str, List[Dict[str, Any]], List[int]]:
    """生成 answer 类模拟回答：回答正文、引用解析来源（含 citation 编号→切片正文）、检索 kb_results 切片。"""
    qid = question["id"]
    quality = QUALITY_BY_QUESTION_ARM[qid][arm][rnd - 1]
    required = list(question["required_citation_chunk_indices"])
    forbidden = list(question["forbidden_citation_chunk_indices"])
    kb_chunks = list(KB_RESULTS_OVERRIDES.get((qid, arm, rnd), tuple(required)))
    cited_chunks: List[Tuple[int, str]] = []
    if quality == "full":
        for ci in required:
            cited_chunks.append((int(ci), _fact_text_for_chunk(question, int(ci))))
    elif quality == "partial_missing_phrase":
        for pos, ci in enumerate(required):
            # 最后一个必需来源正文缺少对应事实短语
            include = not (pos == len(required) - 1)
            cited_chunks.append((int(ci), _fact_text_for_chunk(question, int(ci), include_phrase=include)))
    elif quality == "partial_missing_source":
        ci = int(required[0])
        cited_chunks.append((ci, _fact_text_for_chunk(question, ci)))
    elif quality == "full_with_forbidden":
        for ci in required:
            cited_chunks.append((int(ci), _fact_text_for_chunk(question, int(ci))))
        fchunk = int(forbidden[0])
        cited_chunks.append((fchunk, f"模拟切片文本[{fchunk}]：相邻阶段对象说明（模拟禁用来源）。"))
    else:  # pragma: no cover - 预声明表封闭
        raise DrillError(f"未知 answer 质量类型：{quality}")

    citations_resolved: List[Dict[str, Any]] = []
    parts: List[str] = []
    for idx, (ci, text) in enumerate(cited_chunks, start=1):
        citations_resolved.append({"citation_index": idx, "chunk_index": ci, "text": text})
        parts.append(f"[{idx}]")
    answer = "根据参考信息，"
    fact_phrases: List[str] = []
    for ci, _text in cited_chunks:
        for fc in question["fact_checks"]:
            if int(fc["source_chunk_index"]) == ci and fc["phrase"] not in fact_phrases:
                fact_phrases.append(fc["phrase"])
    if quality == "partial_missing_phrase":
        # 缺失最后一个必需来源的事实短语（其余事实仍写出）
        last_chunk = int(required[-1])
        omitted = [fc["phrase"] for fc in question["fact_checks"] if int(fc["source_chunk_index"]) == last_chunk]
        fact_phrases = [p for p in fact_phrases if p not in omitted]
    answer += "；".join(f"{phrase} {parts[min(i, len(parts) - 1)]}" for i, phrase in enumerate(fact_phrases))
    if quality == "full_with_forbidden":
        answer += f"；另见{question['forbidden_label_mentions'][0]}相关说明 {parts[-1]}"
    answer += "。"
    return answer, citations_resolved, kb_chunks


def _build_refusal_response(question: Dict[str, Any], arm: int, rnd: int) -> Tuple[str, List[Dict[str, Any]], List[int]]:
    qid = question["id"]
    quality = QUALITY_BY_QUESTION_ARM[qid][arm][rnd - 1]
    if quality not in ("refusal_correct", "false_affirmation"):
        raise DrillError(f"未知 refusal 质量类型：{quality}")
    answer = REFUSAL_ANSWERS[(qid, quality)]
    return answer, [], []


def _simulate_completed_payload(question: Dict[str, Any], arm: int, rnd: int) -> Dict[str, Any]:
    if question["kind"] == "answer":
        answer, citations, kb_chunks = _build_answer_question_response(question, arm, rnd)
    else:
        answer, citations, kb_chunks = _build_refusal_response(question, arm, rnd)
    return {
        "answer": answer,
        "citations_resolved": citations,
        "kb_results_chunks": kb_chunks,
        "end_event_sources": [
            {"index": c["citation_index"], "document_id": "m3-ind-sim-doc", "chunk_index": c["chunk_index"], "source_type": "kb"}
            for c in citations
        ],
    }


def simulate_units(prereg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """按冻结 execution_order 生成 60 个计划单元的确定性模拟记录（含预声明异常注入）。"""
    qmap = {q["id"]: q for q in prereg["questions"]}
    units: List[Dict[str, Any]] = []
    for step in prereg["design"]["execution_order"]:
        seq = int(step["sequence"])
        qid = str(step["question_id"])
        arm = int(step["arm_top_k"])
        rnd = int(step["round"])
        q = qmap[qid]
        base: Dict[str, Any] = {
            "sequence": seq,
            "pair_id": str(step["pair_id"]),
            "question_id": qid,
            "arm_top_k": arm,
            "round": rnd,
            "planned": True,
            "planned_denominator_retained": True,
            "expected_instance_id": EXPECTED_INSTANCE_ID,
            "expected_effective_prompt_template_sha256": effective_prompt_template_sha256(q),
            "attempts": [],
        }
        if seq in NOT_RUN_SEQUENCES:
            base.update(
                status="not_run",
                reason_code="not_attempted",
                guard_reasons=[],
                runtime_observed=None,
                reviewable=False,
            )
            units.append(base)
            continue

        expected_rule = effective_prompt_template_sha256(q)
        observed_instance = SWITCHED_INSTANCE_ID if seq in INSTANCE_SWITCH_SEQUENCES else EXPECTED_INSTANCE_ID
        observed_rule = drifted_prompt_template_sha256(q) if seq in RULE_HASH_DRIFT_SEQUENCES else expected_rule
        trace_id = f"sim-{seq:02d}-{qid}-k{arm}-r{rnd}"

        if seq in FAILED_SEQUENCES:
            base.update(
                status="failed",
                reason_code=FAILED_SEQUENCES[seq],
                guard_reasons=[],
                runtime_observed=None,
                reviewable=False,
                guard_preflight={"expected_instance_id": EXPECTED_INSTANCE_ID, "observed_instance_id": EXPECTED_INSTANCE_ID, "ok": True},
                attempts=[{"attempt": 1, "outcome": "failed", "trace_id": None, "error": FAILED_SEQUENCES[seq]}],
            )
            units.append(base)
            continue

        runtime_observed = {
            "resolved_model_id": SIM_RESOLVED_MODEL_ID,
            "prompt_template_sha256": base_prompt_template_sha256(),
            "effective_prompt_template_sha256": observed_rule,
            "question_rule_profile": question_rule_profile(q),
            "semantic_cache_enabled": SIM_SEMANTIC_CACHE_ENABLED,
            "app_instance_id": observed_instance,
        }
        guard_reasons: List[str] = []
        if observed_instance != EXPECTED_INSTANCE_ID:
            guard_reasons.append("instance_mismatch")
        if observed_rule != expected_rule:
            guard_reasons.append("rule_hash_mismatch")
        if runtime_observed["semantic_cache_enabled"] is not False:
            guard_reasons.append("semantic_cache_enabled")

        guard_preflight = {
            "expected_instance_id": EXPECTED_INSTANCE_ID,
            "observed_instance_id": observed_instance,
            "ok": not guard_reasons,
            "reasons": list(guard_reasons),
        }
        if guard_reasons:
            base.update(
                status="guard_rejected",
                reason_code="+".join(guard_reasons),
                guard_reasons=guard_reasons,
                runtime_observed=runtime_observed,
                reviewable=False,
                guard_preflight=guard_preflight,
                attempts=[
                    {
                        "attempt": 1,
                        "outcome": "guard_rejected",
                        "trace_id": trace_id,
                        "guard_reasons": list(guard_reasons),
                        "runtime_observed": dict(runtime_observed),
                    }
                ],
            )
            units.append(base)
            continue

        payload = _simulate_completed_payload(q, arm, rnd)
        base.update(
            status="completed",
            reason_code="",
            guard_reasons=[],
            runtime_observed=runtime_observed,
            reviewable=True,
            guard_preflight=guard_preflight,
            attempts=[
                {
                    "attempt": 1,
                    "outcome": "completed",
                    "trace_id": trace_id,
                    "guard_reasons": [],
                    "runtime_observed": dict(runtime_observed),
                    **payload,
                }
            ],
        )
        units.append(base)
    return units


def build_blind_mapping(execution_order: Sequence[Dict[str, Any]], seed: int = BLIND_SHUFFLE_SEED) -> Dict[str, Dict[str, Any]]:
    """生成独立打乱的 blind_id → 单元身份映射（盲包只暴露 blind_id 顺序，不暴露原 sequence/臂）。"""
    shuffled = [dict(x) for x in execution_order]
    rng = random.Random(seed)
    rng.shuffle(shuffled)
    mapping: Dict[str, Dict[str, Any]] = {}
    for idx, step in enumerate(shuffled, start=1):
        blind_id = f"B{idx:03d}"
        mapping[blind_id] = {
            "blind_id": blind_id,
            "sequence": int(step["sequence"]),
            "pair_id": str(step["pair_id"]),
            "question_id": str(step["question_id"]),
            "arm_top_k": int(step["arm_top_k"]),
            "round": int(step["round"]),
        }
    return mapping


def build_blind_packet(prereg: Dict[str, Any], units: Sequence[Dict[str, Any]]) -> Tuple[Dict[str, Any], Dict[str, Dict[str, Any]]]:
    qmap = {q["id"]: q for q in prereg["questions"]}
    mapping = build_blind_mapping(prereg["design"]["execution_order"])
    unit_by_seq = {int(u["sequence"]): u for u in units}
    items: List[Dict[str, Any]] = []
    for blind_id in sorted(mapping):
        ident = mapping[blind_id]
        unit = unit_by_seq[int(ident["sequence"])]
        reviewable = unit["status"] == "completed"
        item: Dict[str, Any] = {
            "blind_id": blind_id,
            "question": str(qmap[ident["question_id"]]["question"]),
            "reviewable": reviewable,
            "answer": None,
            "citations": [],
        }
        if reviewable:
            att = unit["attempts"][0]
            item["answer"] = att["answer"]
            item["citations"] = [
                {"index": int(c["citation_index"]), "chunk_index": int(c["chunk_index"]), "text": str(c["text"])}
                for c in att["citations_resolved"]
            ]
        items.append(item)
    packet = {
        "schema": BLIND_PACKET_SCHEMA,
        "simulated": True,
        "blind_review_only": True,
        "note": "匿名盲评材料：仅含 blind_id、题目、回答与引用解析文本；不含任何实验臂或执行顺序信息。",
        "items": items,
    }
    assert_blind_packet_clean(packet, mapping)
    return packet, mapping


_FORBIDDEN_BLIND_TOKENS = (
    "arm",
    "top_k",
    "pair_id",
    "sequence",
    "trace",
    "rank",
    "round",
    "instance",
    "expected_instance",
    "app_instance",
    "blind_mapping",
    "m3-ind-exp",
    "m3-ind-sim",
    ".json",
    "\\",
    "/",
    "file:",
)


def assert_blind_packet_clean(packet: Dict[str, Any], mapping: Optional[Dict[str, Dict[str, Any]]] = None) -> None:
    """静态校验盲包不含任何直接泄露臂/排名/顺序/路径/实例的键或文本。"""
    if set(packet.keys()) != {"schema", "simulated", "blind_review_only", "note", "items"}:
        raise BlindProtocolError(f"盲包顶层键不合规：{sorted(packet.keys())}")
    items = packet.get("items")
    if not isinstance(items, list) or len(items) != 60:
        raise BlindProtocolError("盲包必须恰好包含 60 个计划单元条目")
    seen: List[str] = []
    for item in items:
        if not isinstance(item, dict) or set(item.keys()) != {"blind_id", "question", "reviewable", "answer", "citations"}:
            raise BlindProtocolError(f"盲包条目的键不合规：{sorted(item.keys()) if isinstance(item, dict) else type(item).__name__}")
        if not re.fullmatch(r"B\d{3}", str(item["blind_id"])):
            raise BlindProtocolError(f"blind_id 格式非法：{item['blind_id']!r}")
        seen.append(str(item["blind_id"]))
        if not isinstance(item["reviewable"], bool):
            raise BlindProtocolError("reviewable 必须为布尔值")
        if item["reviewable"]:
            if not isinstance(item["answer"], str) or not item["answer"].strip():
                raise BlindProtocolError("可评审盲包条目缺少回答文本")
        else:
            if item["answer"] is not None or item["citations"]:
                raise BlindProtocolError("不可评审盲包条目不得携带回答或引用")
        citations = item["citations"]
        if not isinstance(citations, list):
            raise BlindProtocolError("citations 必须为列表")
        for cite in citations:
            if not isinstance(cite, dict) or set(cite.keys()) != {"index", "chunk_index", "text"}:
                raise BlindProtocolError(f"盲包引用条目的键不合规：{sorted(cite.keys()) if isinstance(cite, dict) else type(cite).__name__}")
            if not isinstance(cite["text"], str):
                raise BlindProtocolError("盲包引用正文必须为字符串")
    if len(set(seen)) != 60 or seen != [f"B{i:03d}" for i in range(1, 61)]:
        raise BlindProtocolError("盲包 blind_id 必须唯一且为 B001..B060")
    blob = canonical_json_bytes(packet).decode("utf-8").lower()
    for token in _FORBIDDEN_BLIND_TOKENS:
        if token in blob:
            raise BlindProtocolError(f"盲包含有泄露标签片段：{token!r}")
    if mapping is not None:
        seqs = [mapping[b]["sequence"] for b in sorted(mapping)]
        if seqs == sorted(seqs):
            raise BlindProtocolError("blind_id 顺序与原始 sequence 顺序一致（打乱失效）")
        arms = [mapping[b]["arm_top_k"] for b in sorted(mapping)]
        if arms == sorted(arms) or arms == sorted(arms, reverse=True):
            raise BlindProtocolError("blind_id 顺序与臂标签单调相关（打乱失效）")


def _simulated_blind_review_item(question: Dict[str, Any], item: Dict[str, Any]) -> Dict[str, Any]:
    """模拟盲评者：仅根据盲包中可见的题目、回答与引用解析文本套用冻结判据。"""
    if not item["reviewable"]:
        return {"reviewable": False, "label": None, "flags": []}
    answer = str(item["answer"] or "")
    flags: List[str] = []
    if question["kind"] == "refusal":
        for pattern in question.get("false_affirmation_patterns") or []:
            if re.search(pattern, answer):
                flags.append("false_affirmation")
                break
        if "false_affirmation" in flags:
            return {"reviewable": True, "label": "incorrect", "flags": sorted(set(flags))}
        if any(marker in answer for marker in question.get("refusal_markers") or []):
            return {"reviewable": True, "label": "correct", "flags": []}
        return {"reviewable": True, "label": "incorrect", "flags": ["wrong_refusal"]}

    allowed = {int(x) for x in question["allowed_citation_chunk_indices"]}
    required = {int(x) for x in question["required_citation_chunk_indices"]}
    forbidden = {int(x) for x in question["forbidden_citation_chunk_indices"]}
    citations = item["citations"]
    cited_indices = [int(c["chunk_index"]) for c in citations]
    cited_text = {int(c["chunk_index"]): str(c["text"]) for c in citations}

    source_unsupported = any(ci not in allowed for ci in cited_indices)
    required_missing = not required.issubset(set(cited_indices))
    fact_missing = False
    for fc in question.get("fact_checks") or []:
        text = cited_text.get(int(fc["source_chunk_index"]))
        if not text or str(fc["phrase"]) not in text:
            fact_missing = True
            break
    forbidden_cited = any(ci in forbidden for ci in cited_indices)
    forbidden_label = any(str(lbl) in answer for lbl in question.get("forbidden_label_mentions") or [])

    if source_unsupported or required_missing:
        flags.append("citation_unsupported")
    if required_missing or fact_missing:
        flags.append("missing_required_fact")
    if forbidden_cited or forbidden_label:
        flags.append("foreign_contamination")
    flags = sorted(set(flags))
    if forbidden_cited or forbidden_label:
        label = "partial"
    elif required_missing or fact_missing or source_unsupported:
        label = "partial"
    else:
        label = "correct"
    return {"reviewable": True, "label": label, "flags": flags}


def simulated_blind_review(packet: Dict[str, Any], prereg: Dict[str, Any]) -> Dict[str, Any]:
    """模拟盲评：输入仅盲包与冻结判据；输出按 blind_id 的标签文档（不含臂映射）。"""
    assert_blind_packet_clean(packet)
    q_by_text = {str(q["question"]): q for q in prereg["questions"]}
    labels: Dict[str, Dict[str, Any]] = {}
    for item in packet["items"]:
        q = q_by_text.get(str(item["question"]))
        if q is None:
            raise BlindProtocolError("盲包题目不在冻结预登记中")
        labels[str(item["blind_id"])] = _simulated_blind_review_item(q, item)
    return {"schema": MANUAL_LABELS_SCHEMA, "simulated": True, "blind_only": True, "labels": labels}


def seal_manual_labels(manual_bytes: bytes, prereg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """封存盲评标签：记录字节 SHA-256 与计数；封存后任何字节变动都会导致揭盲校验失败。"""
    doc = json.loads(manual_bytes.decode("utf-8"))
    if doc.get("schema") != MANUAL_LABELS_SCHEMA or doc.get("blind_only") is not True:
        raise BlindProtocolError("manual_labels.json 不是盲评标签文档")
    labels = doc.get("labels")
    if not isinstance(labels, dict) or len(labels) != 60:
        raise BlindProtocolError("manual_labels.json 必须覆盖 60 个计划单元的 blind_id")
    allowed_labels = set((prereg or {}).get("metrics_and_scoring", {}).get("labels") or ["correct", "partial", "incorrect"])
    allowed_flags = set((prereg or {}).get("metrics_and_scoring", {}).get("flags") or [])
    reviewable = 0
    for blind_id, entry in labels.items():
        if not re.fullmatch(r"B\d{3}", str(blind_id)):
            raise BlindProtocolError(f"非法 blind_id：{blind_id!r}")
        if not isinstance(entry, dict) or not isinstance(entry.get("reviewable"), bool):
            raise BlindProtocolError("盲评条目缺少 reviewable 布尔值")
        if entry["reviewable"]:
            reviewable += 1
            if entry.get("label") not in allowed_labels:
                raise BlindProtocolError(f"{blind_id} 标签非法：{entry.get('label')!r}")
            flags = entry.get("flags")
            if not isinstance(flags, list) or any(f not in allowed_flags for f in flags):
                raise BlindProtocolError(f"{blind_id} flags 非法：{flags!r}")
        else:
            if entry.get("label") is not None or entry.get("flags"):
                raise BlindProtocolError(f"{blind_id} 不可评审单元不得赋予标签或 flags")
    return {
        "schema": MANUAL_SEAL_SCHEMA,
        "simulated": True,
        "sealed": True,
        "planned_units": len(labels),
        "reviewable_units": reviewable,
        "non_reviewable_units": len(labels) - reviewable,
        "manual_labels_sha256": sha256_bytes(manual_bytes),
    }


def unblind_labels(
    mapping: Dict[str, Dict[str, Any]],
    manual_bytes: Optional[bytes],
    seal: Optional[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """封存后揭盲：必须已封存且字节摘要匹配、blind_id 集合与映射完全一致，才允许合并臂映射。"""
    if not isinstance(seal, dict) or seal.get("sealed") is not True:
        raise BlindProtocolError("manual_labels_not_sealed：必须先封存 manual_labels.json 才允许揭盲")
    if not isinstance(manual_bytes, (bytes, bytearray)):
        raise BlindProtocolError("manual_labels_missing：缺少已封存的盲评标签字节")
    digest = sha256_bytes(bytes(manual_bytes))
    if digest != seal.get("manual_labels_sha256"):
        raise BlindProtocolError("seal_hash_mismatch：manual_labels.json 在封存后被改动，拒绝揭盲")
    doc = json.loads(bytes(manual_bytes).decode("utf-8"))
    labels = doc.get("labels")
    if not isinstance(labels, dict) or set(labels) != set(mapping):
        raise BlindProtocolError("blind_id_set_mismatch：盲评标签与 blind mapping 的 blind_id 集合不一致")
    reviewable_count = sum(1 for v in labels.values() if isinstance(v, dict) and v.get("reviewable") is True)
    if seal.get("planned_units") != len(labels) or seal.get("reviewable_units") != reviewable_count:
        raise BlindProtocolError("seal_counts_mismatch：封存记录计数与标签文档不一致")
    records: List[Dict[str, Any]] = []
    for blind_id in sorted(labels):
        entry = labels[blind_id]
        if not isinstance(entry, dict) or not isinstance(entry.get("reviewable"), bool):
            raise BlindProtocolError(f"{blind_id} 盲评条目结构非法")
        ident = mapping[blind_id]
        if entry["reviewable"]:
            if entry.get("label") not in ("correct", "partial", "incorrect"):
                raise BlindProtocolError(f"{blind_id} 标签非法：{entry.get('label')!r}")
            label = entry["label"]
            flags = sorted(str(x) for x in (entry.get("flags") or []))
        else:
            if entry.get("label") is not None or entry.get("flags"):
                raise BlindProtocolError(f"{blind_id} 不可评审单元不得携带标签或 flags")
            label = None
            flags = []
        records.append(
            {
                "blind_id": blind_id,
                "sequence": int(ident["sequence"]),
                "pair_id": str(ident["pair_id"]),
                "question_id": str(ident["question_id"]),
                "arm_top_k": int(ident["arm_top_k"]),
                "round": int(ident["round"]),
                "reviewable": bool(entry["reviewable"]),
                "label": label,
                "flags": flags,
            }
        )
    records.sort(key=lambda r: (r["sequence"], r["blind_id"]))
    meta = {
        "schema": UNBLINDED_SCHEMA,
        "simulated": True,
        "unblinded_after_seal": True,
        "manual_labels_sha256": digest,
        "sealed_planned_units": int(seal.get("planned_units") or 0),
        "sealed_reviewable_units": reviewable_count,
        "records": records,
    }
    return records, meta


def _rate(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 6) if denominator else 0.0


def _citation_strict_ok(question: Dict[str, Any], unit: Dict[str, Any]) -> bool:
    if unit["status"] != "completed":
        return False
    att = unit["attempts"][0]
    allowed = {int(x) for x in question["allowed_citation_chunk_indices"]}
    required = {int(x) for x in question["required_citation_chunk_indices"]}
    cited = att["citations_resolved"]
    cited_idx = [int(c["chunk_index"]) for c in cited]
    if any(ci not in allowed for ci in cited_idx):
        return False
    if not required.issubset(set(cited_idx)):
        return False
    cited_text: Dict[int, List[str]] = {}
    for c in cited:
        cited_text.setdefault(int(c["chunk_index"]), []).append(str(c["text"]))
    for fc in question.get("fact_checks") or []:
        texts = cited_text.get(int(fc["source_chunk_index"])) or []
        if not any(str(fc["phrase"]) in t for t in texts):
            return False
    return True


def _auto_forbidden_contamination(question: Dict[str, Any], unit: Dict[str, Any]) -> bool:
    if unit["status"] != "completed":
        return False
    att = unit["attempts"][0]
    forbidden = {int(x) for x in question["forbidden_citation_chunk_indices"]}
    if any(int(c["chunk_index"]) in forbidden for c in att["citations_resolved"]):
        return True
    answer = str(att["answer"])
    return any(str(lbl) in answer for lbl in question.get("forbidden_label_mentions") or [])


def _target_recall_ok(question: Dict[str, Any], unit: Dict[str, Any]) -> bool:
    if unit["status"] != "completed":
        return False
    kb_chunks = {int(x) for x in unit["attempts"][0].get("kb_results_chunks") or []}
    required = {int(x) for x in question["required_citation_chunk_indices"]}
    return required.issubset(kb_chunks)


def _exact_binomial_two_sided(b: int, c: int) -> float:
    n = b + c
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, k) for k in range(0, min(b, c) + 1)) / (2 ** n)
    return round(min(1.0, 2.0 * tail), 6)


def compute_metrics(
    prereg: Dict[str, Any],
    units: Sequence[Dict[str, Any]],
    unblinded_records: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """按冻结 metrics_and_scoring 计算各臂指标；计划分母固定、未完成单元保留分母并单列。"""
    qmap = {q["id"]: q for q in prereg["questions"]}
    baseline_arm = int(prereg["design"]["baseline_arm_top_k"])
    variant_arm = int(prereg["design"]["variant_arm_top_k"])
    arms = (baseline_arm, variant_arm)
    unit_by_key = {(int(u["arm_top_k"]), str(u["question_id"]), int(u["round"])): u for u in units}
    label_by_key = {(int(r["arm_top_k"]), str(r["question_id"]), int(r["round"])): r for r in unblinded_records}
    if len(unit_by_key) != 60 or len(label_by_key) != 60:
        raise DrillError("计划单元或盲评标签未覆盖 60 个计划单元")

    # 一致性：completed ↔ reviewable 且有标签；未完成 ↔ 无标签
    for key, unit in unit_by_key.items():
        rec = label_by_key.get(key)
        if rec is None:
            raise DrillError(f"缺少盲评标签记录：{key}")
        if rec["sequence"] != int(unit["sequence"]) or rec["pair_id"] != str(unit["pair_id"]):
            raise DrillError(f"揭盲映射与计划单元不一致：{key}")
        if unit["status"] == "completed":
            if not rec["reviewable"] or rec["label"] not in ("correct", "partial", "incorrect"):
                raise DrillError(f"已完成单元必须有合法盲评标签：{key}")
        else:
            if rec["reviewable"] or rec["label"] is not None or rec["flags"]:
                raise DrillError(f"未完成单元不得有人工标签：{key}")

    categories = []
    for q in prereg["questions"]:
        if q["category"] not in categories:
            categories.append(q["category"])
    refusal_qs = [q for q in prereg["questions"] if q["kind"] == "refusal"]
    answer_qs = [q for q in prereg["questions"] if q["kind"] == "answer"]
    adjacent_qs = [q for q in prereg["questions"] if q["category"] == "adjacent_stage"]

    def planned_for(qs: Sequence[Dict[str, Any]]) -> int:
        return len(qs) * int(prereg["design"]["rounds_per_cell"])

    arm_planned = len(units) // 2
    refusal_planned = planned_for(refusal_qs)
    answer_planned = planned_for(answer_qs)
    adjacent_planned = planned_for(adjacent_qs)

    not_run_units = []
    failed_units = []
    guard_rejected_units = []
    for unit in sorted(units, key=lambda u: int(u["sequence"])):
        if unit["status"] == "not_run":
            not_run_units.append({k: unit[k] for k in ("sequence", "pair_id", "question_id", "arm_top_k", "round", "status", "reason_code")})
        elif unit["status"] == "failed":
            failed_units.append({k: unit[k] for k in ("sequence", "pair_id", "question_id", "arm_top_k", "round", "status", "reason_code")})
        elif unit["status"] == "guard_rejected":
            entry = {k: unit[k] for k in ("sequence", "pair_id", "question_id", "arm_top_k", "round", "status")}
            entry["guard_reasons"] = list(unit["guard_reasons"])
            guard_rejected_units.append(entry)

    coverage_arms: Dict[str, Any] = {}
    metrics: Dict[str, Any] = {
        "correct_refusal_rate": {},
        "false_affirmation_rate": {},
        "citation_support_strict_rate": {},
        "foreign_contamination_rate": {},
        "strict_correct_by_category": {},
        "target_recall_at_k": {},
    }
    for arm in arms:
        arm_units = sorted([u for u in units if int(u["arm_top_k"]) == arm], key=lambda u: int(u["sequence"]))
        planned = len(arm_units)
        if planned != arm_planned:
            raise DrillError(f"arm={arm} 计划单元数 {planned} != {arm_planned}")
        counts = {"completed": 0, "failed": 0, "guard_rejected": 0, "not_run": 0}
        for u in arm_units:
            counts[u["status"]] += 1
        attempted = planned - counts["not_run"]
        anomaly_units = counts["failed"] + counts["guard_rejected"]
        coverage_arms[str(arm)] = {
            "planned_units": planned,
            "attempted_units": attempted,
            "completed_units": counts["completed"],
            "failed_units": counts["failed"],
            "guard_rejected_units": counts["guard_rejected"],
            "not_run_units": counts["not_run"],
            "coverage": {
                "planned_coverage_completed_over_planned": _rate(counts["completed"], planned),
                "attempted_coverage_over_planned": _rate(attempted, planned),
                "completion_rate_over_attempted": _rate(counts["completed"], attempted),
            },
            "anomaly": {
                "anomaly_units": anomaly_units,
                "anomaly_rate_over_planned": _rate(anomaly_units, planned),
                "anomaly_rate_over_attempted": _rate(anomaly_units, attempted),
            },
            "not_run_rate_over_planned": _rate(counts["not_run"], planned),
        }

        refusal_correct = 0
        false_aff = 0
        for u in arm_units:
            q = qmap[u["question_id"]]
            if u["question_id"] in {x["id"] for x in refusal_qs}:
                rec = label_by_key[(arm, u["question_id"], int(u["round"]))]
                if rec["label"] == "correct" and "false_affirmation" not in rec["flags"]:
                    refusal_correct += 1
                if "false_affirmation" in rec["flags"]:
                    false_aff += 1
        metrics["correct_refusal_rate"][str(arm)] = {
            "numerator": refusal_correct,
            "denominator": refusal_planned,
            "rate": _rate(refusal_correct, refusal_planned),
        }
        metrics["false_affirmation_rate"][str(arm)] = {
            "numerator": false_aff,
            "denominator": refusal_planned,
            "rate": _rate(false_aff, refusal_planned),
        }

        citation_numerator = 0
        for u in arm_units:
            q = qmap[u["question_id"]]
            if u["question_id"] in {x["id"] for x in answer_qs} and _citation_strict_ok(q, u):
                citation_numerator += 1
        metrics["citation_support_strict_rate"][str(arm)] = {
            "numerator": citation_numerator,
            "denominator": answer_planned,
            "rate": _rate(citation_numerator, answer_planned),
        }

        foreign_numerator = 0
        for u in arm_units:
            q = qmap[u["question_id"]]
            if u["question_id"] not in {x["id"] for x in adjacent_qs}:
                continue
            rec = label_by_key[(arm, u["question_id"], int(u["round"]))]
            if _auto_forbidden_contamination(q, u) or "foreign_contamination" in rec["flags"]:
                foreign_numerator += 1
        metrics["foreign_contamination_rate"][str(arm)] = {
            "numerator": foreign_numerator,
            "denominator": adjacent_planned,
            "rate": _rate(foreign_numerator, adjacent_planned),
        }

        recall_numerator = 0
        for u in arm_units:
            q = qmap[u["question_id"]]
            if u["question_id"] in {x["id"] for x in answer_qs} and _target_recall_ok(q, u):
                recall_numerator += 1
        metrics["target_recall_at_k"][str(arm)] = {
            "numerator": recall_numerator,
            "denominator": answer_planned,
            "rate": _rate(recall_numerator, answer_planned),
            "note": "检索诊断指标（全部必需目标切片进入 kb_results 的比例），与生成判据分开报告；检索未命中仍记 strict 失败，不豁免。",
        }

        by_cat: Dict[str, Any] = {}
        for cat in categories:
            cat_qids = [q["id"] for q in prereg["questions"] if q["category"] == cat]
            cell: Dict[str, Any] = {
                "correct": 0,
                "partial": 0,
                "incorrect": 0,
                "not_assessed": {"failed": 0, "guard_rejected": 0, "not_run": 0},
                "planned_denominator": planned_for([q for q in prereg["questions"] if q["category"] == cat]),
            }
            for u in arm_units:
                if u["question_id"] not in cat_qids:
                    continue
                if u["status"] == "completed":
                    rec = label_by_key[(arm, u["question_id"], int(u["round"]))]
                    cell[rec["label"]] += 1
                else:
                    cell["not_assessed"][u["status"]] += 1
            total = cell["correct"] + cell["partial"] + cell["incorrect"] + sum(cell["not_assessed"].values())
            if total != cell["planned_denominator"]:
                raise DrillError(f"arm={arm} 类别 {cat} 计数 {total} != 计划分母 {cell['planned_denominator']}")
            by_cat[cat] = cell
        metrics["strict_correct_by_category"][str(arm)] = by_cat

    # 配对不一致计数 b/c（仅探索性）：baseline correct & variant not => b；variant correct & baseline not => c
    pair_groups: Dict[str, Dict[int, Dict[str, Any]]] = {}
    for unit in units:
        pair_groups.setdefault(str(unit["pair_id"]), {})[int(unit["arm_top_k"])] = unit
    b_count = 0
    c_count = 0
    for pair_id, pair_units in sorted(pair_groups.items()):
        if set(pair_units) != {baseline_arm, variant_arm}:
            raise DrillError(f"配对 {pair_id} 缺少某一臂单元")
        base_u, var_u = pair_units[baseline_arm], pair_units[variant_arm]
        base_correct = (
            base_u["status"] == "completed"
            and label_by_key[(baseline_arm, base_u["question_id"], int(base_u["round"]))]["label"] == "correct"
        )
        var_correct = (
            var_u["status"] == "completed"
            and label_by_key[(variant_arm, var_u["question_id"], int(var_u["round"]))]["label"] == "correct"
        )
        if base_correct and not var_correct:
            b_count += 1
        elif var_correct and not base_correct:
            c_count += 1
    metrics["paired_discordant_counts"] = {
        "pairs": len(pair_groups),
        "baseline_correct_variant_not": b_count,
        "variant_correct_baseline_not": c_count,
        "n_discordant": b_count + c_count,
        "exact_binomial_two_sided_p": _exact_binomial_two_sided(b_count, c_count),
        "note": "按 pair_id 配对比较 strict correct 不一致数 b/c 与精确二项检验 p（仅探索性参考；小样本不据此发布正式因果结论）。",
    }

    overall_planned = len(units)
    overall_counts = {"completed": 0, "failed": 0, "guard_rejected": 0, "not_run": 0}
    for u in units:
        overall_counts[u["status"]] += 1
    overall_attempted = overall_planned - overall_counts["not_run"]
    overall_anomaly = overall_counts["failed"] + overall_counts["guard_rejected"]
    coverage = {
        "overall": {
            "planned_units": overall_planned,
            "attempted_units": overall_attempted,
            "completed_units": overall_counts["completed"],
            "failed_units": overall_counts["failed"],
            "guard_rejected_units": overall_counts["guard_rejected"],
            "not_run_units": overall_counts["not_run"],
            "coverage": {
                "planned_coverage_completed_over_planned": _rate(overall_counts["completed"], overall_planned),
                "attempted_coverage_over_planned": _rate(overall_attempted, overall_planned),
                "completion_rate_over_attempted": _rate(overall_counts["completed"], overall_attempted),
            },
            "anomaly": {
                "anomaly_units": overall_anomaly,
                "anomaly_rate_over_planned": _rate(overall_anomaly, overall_planned),
                "anomaly_rate_over_attempted": _rate(overall_anomaly, overall_attempted),
            },
            "not_run_rate_over_planned": _rate(overall_counts["not_run"], overall_planned),
        },
        "arms": coverage_arms,
        "not_run_units": not_run_units,
        "failed_units": failed_units,
        "guard_rejected_units": guard_rejected_units,
    }

    return {
        "schema": METRICS_SCHEMA,
        "simulated": True,
        "real_collection_performed": REAL_COLLECTION_PERFORMED,
        "prereg": {
            "prereg_id": prereg["prereg_id"],
            "frozen_lf_sha256": FROZEN_LF_SHA256,
            "collection_allowed_now_in_frozen_file": bool(prereg.get("collection_allowed_now")),
        },
        "predeclared_policies": dict(PREDECLARED_POLICIES),
        "coverage": coverage,
        "metrics": metrics,
    }


def run_drill(prereg_path: Optional[Path] = None) -> Dict[str, Any]:
    """执行完整离线演练（纯内存）并返回确定性档案字典。"""
    prereg, lf_sha = load_frozen_prereg(prereg_path)
    units = simulate_units(prereg)
    packet, mapping = build_blind_packet(prereg, units)
    manual_doc = simulated_blind_review(packet, prereg)
    manual_bytes = dump_json_bytes(manual_doc)
    seal = seal_manual_labels(manual_bytes, prereg)
    # 预声明协议自检：未封存或封存后篡改必须拒绝揭盲
    try:
        unblind_labels(mapping, manual_bytes, None)
        raise DrillError("未封存状态竟允许揭盲")
    except BlindProtocolError:
        pass
    try:
        unblind_labels(mapping, manual_bytes + b" ", seal)
        raise DrillError("封存后篡改竟允许揭盲")
    except BlindProtocolError:
        pass
    unblinded_records, unblinded_meta = unblind_labels(mapping, manual_bytes, seal)
    metrics_report = compute_metrics(prereg, units, unblinded_records)
    archive: Dict[str, Any] = {
        "unit-records.json": {
            "schema": DRILL_SCHEMA,
            "simulated": True,
            "real_collection_performed": REAL_COLLECTION_PERFORMED,
            "network_used": NETWORK_USED,
            "prereg_id": prereg["prereg_id"],
            "frozen_lf_sha256": lf_sha,
            "policies": dict(PREDECLARED_POLICIES),
            "scenario": {
                "expected_instance_id": EXPECTED_INSTANCE_ID,
                "switched_instance_id": SWITCHED_INSTANCE_ID,
                "not_run_sequences": sorted(NOT_RUN_SEQUENCES),
                "failed_sequences": {str(k): v for k, v in sorted(FAILED_SEQUENCES.items())},
                "instance_switch_sequences": sorted(INSTANCE_SWITCH_SEQUENCES),
                "rule_hash_drift_sequences": sorted(RULE_HASH_DRIFT_SEQUENCES),
                "blind_shuffle_seed": BLIND_SHUFFLE_SEED,
            },
            "units": units,
        },
        "blind-packet.json": packet,
        "blind-mapping.json": {"schema": BLIND_MAPPING_SCHEMA, "simulated": True, "secret": True, "mapping": mapping},
        "manual-labels.json": manual_doc,
        "manual-labels-seal.json": seal,
        "unblinded-labels.json": unblinded_meta,
        "metrics-report.json": metrics_report,
    }
    file_hashes = {name: sha256_bytes(dump_json_bytes(obj)) for name, obj in sorted(archive.items())}
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "simulated": True,
        "real_collection_performed": REAL_COLLECTION_PERFORMED,
        "network_used": NETWORK_USED,
        "collection_allowed_now": COLLECTION_ALLOWED_NOW,
        "deterministic": True,
        "frozen_prereg": {"path": FROZEN_PREREG_REL, "lf_sha256": lf_sha, "prereg_id": prereg["prereg_id"]},
        "planned_units": 60,
        "status_counts": {s: sum(1 for u in units if u["status"] == s) for s in ("completed", "failed", "guard_rejected", "not_run")},
        "blind_packet_clean": True,
        "seal": seal,
        "unblind_requires_seal": True,
        "predeclared_policies": dict(PREDECLARED_POLICIES),
        "files_sha256": file_hashes,
    }
    archive["drill-manifest.json"] = manifest
    return archive


def write_archive(archive: Dict[str, Any], out_dir: Path) -> Dict[str, str]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    hashes: Dict[str, str] = {}
    for name, obj in sorted(archive.items()):
        data = dump_json_bytes(obj)
        (out / name).write_bytes(data)
        hashes[name] = sha256_bytes(data)
    manifest = archive.get("drill-manifest.json") or {}
    if manifest.get("files_sha256"):
        for name, digest in manifest["files_sha256"].items():
            if hashes.get(name) != digest:
                raise DrillError(f"写出档案 {name} 摘要与 manifest 不一致")
    return hashes


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="M3 独立验证预登记 60 单元离线确定性模拟演练（不联网、不调用模型）")
    parser.add_argument("--out", required=True, help="档案输出目录（仅写入模拟演练 JSON）")
    parser.add_argument("--prereg", default=None, help="冻结预登记路径（默认仓库 v1 原件，只读）")
    args = parser.parse_args(argv)
    archive = run_drill(Path(args.prereg) if args.prereg else None)
    hashes = write_archive(archive, Path(args.out))
    manifest = archive["drill-manifest.json"]
    print(
        json.dumps(
            {
                "out": str(Path(args.out)),
                "simulated": True,
                "real_collection_performed": False,
                "frozen_lf_sha256": manifest["frozen_prereg"]["lf_sha256"],
                "status_counts": manifest["status_counts"],
                "manual_labels_sha256": manifest["seal"]["manual_labels_sha256"],
                "files": sorted(hashes),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())