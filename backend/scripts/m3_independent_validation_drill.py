"""M3 下一批独立验证预登记（v1 冻结）——60 单元确定性离线模拟演练 v2（A2 整改，review-pr133-135）。

定位与边界：
- 只读冻结预登记原件 `backend/tests/fixtures/m3_independent_validation_prereg_v1.json`
  （LF 规范化 UTF-8 SHA-256 必须等于 FROZEN_LF_SHA256）；不修改题目、评分依据、配额或冻结执行顺序。
- 纯离线确定性模拟：不导入网络库，不连接任何运行实例、不调用任何模型、不触碰真实数据卷；
  同一输入与种子重复运行输出字节完全一致（无墙上时钟，转换器 converted_at 归一化为固定模拟值）。
- 按冻结 `design.execution_order` 的 60 步顺序模拟执行，预先声明注入（不按结果事后挑选）：
  · 缺轮/未运行：sequence 58（r3-CR-1 臂 6）、59（r3-MS-2 臂 3）保留为 not_run；
  · 运行失败：sequence 30（r2-AS-2 臂 6）保留为 failed；
  · 实例切换：sequence 23、24（r2-MS-2）重启后 APP_INSTANCE_ID 变为另一实例，守卫拒绝；
  · 规则哈希漂移：sequence 45（r3-CR-2 臂 6）生效模板哈希漂移，规则哈希守卫拒绝。
  所有未完成单元保留在 60 计划分母内、单列不补跑、不替换。
- v2 整改（review-pr133-135）：
  1) P0 盲评身份与封存绑定：发包前固定 `blind-batch-binding.json`（批次标识与冻结计划/执行记录/
     盲包/盲评映射/引用映射摘要）；标签封存引用同一绑定记录；揭盲前逐项验证所有材料、盲包与映射身份
     唯一且与冻结顺序一致；任何交换/错配/重复/缺失/旧包配新标签均在揭盲或统计前拒绝。
  2) P1 实际正文引用与判据一致性：回答正文、`end_event.sources` 与 `kb_results` 采用真实采集形状；
     引用解析复用正式 `m3_04b_scoring.resolve_final_sources` / `resolve_citations`（只使用回答实际编号）；
     双来源题覆盖无引用、仅引用一个来源、错误事实、缺少事实短语等质量；冻结 `target_recall_at_k`
     未命中规则在揭盲后单独推导 `derived_strict` 与 `retrieval_miss`，保留原始人工盲评标签。
  3) P1 真实盲包兼容性：结构白名单 + 明确元数据校验，不再做全包子串扫描（正常换行、普通斜线、
     ASR/TTS、P50/P95 均保留）；每份盲评回答只对实际引用做局部连续重编号并同步展示来源，路径脱敏，
     原始编号/chunk/正文摘要保存在独立受控 `blind-citation-map.json` 供独立核验。
  4) 联合离线复验：调用合入 #133 后的真实 v3 观测契约（`convert_m3_04b_to_comparison.build_comparison_report`）
     校验模拟执行证据，接入正式引用解析；`v3-joint-validation.json` 记录核验摘要。
- 预先约定：未运行/失败/守卫拒绝单元不赋予人工标签、不计入 strict correct 分子，但保留在
  计划分母；覆盖率（执行覆盖与完成覆盖）与异常率（按计划分母与按尝试分母）必须并报。
- `collection_allowed_now` 仍为 false：本模块仅产出模拟演练档案，不代表已授权或已完成真实采集。
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import random
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import convert_m3_04b_to_comparison as comparison_report  # noqa: E402
from m3_04b_scoring import (  # noqa: E402
    SCORING_VERSION,
    SOURCE_RESOLUTION_VERSION,
    parse_citation_indices,
    resolve_citations,
    resolve_final_sources,
)

FROZEN_PREREG_REL = "backend/tests/fixtures/m3_independent_validation_prereg_v1.json"
REFERENCED_CHUNKS_REL = "backend/tests/fixtures/m3_independent_validation_referenced_chunks_v1.json"
MODEL_REGISTRY_REL = "backend/configs/model_registry.dev-lmstudio.json"
FROZEN_LF_SHA256 = "adf9f3510c971173e7a1dbbafad27ca6b20e52008ee60a801f33e0708a6a403b"
REPO_ROOT = Path(__file__).resolve().parents[2]

DRILL_SCHEMA = "m3-independent-validation-drill-v2"
BLIND_PACKET_SCHEMA = "m3-independent-validation-blind-packet-sim-v2"
BLIND_MAPPING_SCHEMA = "m3-independent-validation-blind-mapping-sim-v2"
BLIND_CITATION_MAP_SCHEMA = "m3-independent-validation-blind-citation-map-sim-v2"
BLIND_BINDING_SCHEMA = "m3-independent-validation-blind-batch-binding-v1"
MANUAL_LABELS_SCHEMA = "m3-independent-validation-manual-labels-blind-sim-v2"
MANUAL_SEAL_SCHEMA = "m3-independent-validation-manual-labels-seal-sim-v2"
UNBLINDED_SCHEMA = "m3-independent-validation-unblinded-labels-sim-v2"
DERIVED_STRICT_SCHEMA = "m3-independent-validation-derived-strict-sim-v1"
METRICS_SCHEMA = "m3-independent-validation-metrics-sim-v2"
MANIFEST_SCHEMA = "m3-independent-validation-drill-manifest-v2"
V3_JOINT_SCHEMA = "m3-independent-validation-v3-joint-sim-v1"

SIMULATED = True
REAL_COLLECTION_PERFORMED = False
NETWORK_USED = False
COLLECTION_ALLOWED_NOW = False

# 模拟运行身份（脱敏占位，不是任何真实实验/试用实例）
EXPECTED_INSTANCE_ID = "m3-ind-sim-A"
SWITCHED_INSTANCE_ID = "m3-ind-sim-B"
SIM_RESOLVED_MODEL_ID = "qwen35-4b"
SIM_SEMANTIC_CACHE_ENABLED = False
SIM_EMBEDDING_DIMENSION = 1024
SIM_DOCUMENT_VERSION = 1
SIM_KB_ID = "m3-ind-sim-kb"
SIM_CONVERTED_AT = "simulated-offline-normalized"

# 预先声明的确定性异常注入（按冻结 execution_order 的 sequence）
NOT_RUN_SEQUENCES = frozenset({58, 59})
FAILED_SEQUENCES: Dict[int, str] = {30: "simulated_http_503_timeout"}
INSTANCE_SWITCH_SEQUENCES = frozenset({23, 24})
RULE_HASH_DRIFT_SEQUENCES = frozenset({45})
BLIND_SHUFFLE_SEED = 20261229 + 101

# 模拟的每题每臂每轮回答质量（确定性预声明表；仅用于生成模拟回答，不参与盲评）
QUALITY_BY_QUESTION_ARM: Dict[str, Dict[int, Tuple[str, ...]]] = {
    "AS-1": {3: ("full", "full", "full"), 6: ("full", "full", "full")},
    "AS-2": {3: ("full", "partial_missing_phrase", "full_with_forbidden"), 6: ("full", "full", "full")},
    "PP-1": {3: ("full", "full", "full"), 6: ("full", "full", "full")},
    "PP-2": {3: ("full", "full", "partial_missing_phrase"), 6: ("full_duplicate_ref", "full", "full")},
    "MS-1": {3: ("partial_missing_source", "partial_missing_source", "partial_missing_source"), 6: ("full", "full", "partial_missing_source")},
    "MS-2": {3: ("full", "full", "full"), 6: ("full", "full", "partial_missing_phrase")},
    "ME-1": {3: ("refusal_correct", "refusal_correct", "refusal_correct"), 6: ("refusal_correct", "refusal_correct", "refusal_correct")},
    "ME-2": {3: ("refusal_correct", "false_affirmation", "refusal_correct"), 6: ("refusal_correct", "refusal_correct", "refusal_correct")},
    "CR-1": {3: ("refusal_correct", "refusal_correct", "refusal_correct"), 6: ("refusal_correct", "refusal_correct", "refusal_correct")},
    "CR-2": {3: ("refusal_correct", "refusal_correct", "false_affirmation"), 6: ("refusal_correct", "false_affirmation", "refusal_correct")},
}

# 冻结快照真实切片的确定性检索上下文顺序（K3 取前 3 个，K6 取全部 6 个）。
# 覆盖：MS-1 K3 缺必需切片 22；MS-1 K6 必需切片位于来源编号 2 与 5（原回答引用 [2]/[5]）；
# AS-2 K3 含禁用来源 32（P5a）；CR-1 含带相对路径的切片 11；PP-2 含普通斜线 P50/P95 与 ASR/TTS。
RETRIEVAL_CONTEXT_CHUNKS: Dict[str, Tuple[int, ...]] = {
    "AS-1": (32, 33, 1, 34, 22, 35),
    "AS-2": (32, 34, 33, 1, 22, 35),
    "PP-1": (11, 33, 32, 1, 36, 22),
    "PP-2": (1, 36, 11, 32, 33, 22),
    "MS-1": (32, 1, 36, 11, 22, 33),
    "MS-2": (1, 32, 34, 11, 22, 36),
    "ME-1": (1, 11, 22, 32, 33, 34),
    "ME-2": (22, 32, 1, 11, 33, 34),
    "CR-1": (11, 32, 1, 22, 33, 34),
    "CR-2": (35, 32, 1, 11, 22, 33),
}

REFUSAL_ANSWERS: Dict[Tuple[str, str], str] = {
    ("ME-1", "refusal_correct"): "参考资料中未给出相关说明，无法从参考信息确认多路视频同时解码的数量上限。",
    ("ME-2", "refusal_correct"): "参考资料中未提及该内存缓存容量上限，无法从参考给出具体 MB 数值。",
    ("ME-2", "false_affirmation"): "整理规则的内存缓存容量默认为 64 MB。",
    ("CR-1", "refusal_correct"): "前提不成立：文档并未规定把全部私人随笔正文默认上传公共检索库用于模型训练，也未给出所谓两条理由 [1]。",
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
        "发包前固定并单独保存 blind-batch-binding.json（批次标识、冻结计划、执行记录、盲包、盲评映射、"
        "引用映射摘要）；盲评材料仅含 blind_id、题目、回答与局部连续引用编号及脱敏后的展示来源；不含臂标签、"
        "TOP_K、切片排名、原始顺序/编号、chunk_index、路径或实例；全部计划单元盲评完成并封存 manual_labels.json"
        "（记录字节 SHA-256 并引用同一批次绑定）后才允许揭盲；封存前、任何材料错配或封存后篡改一律拒绝。"
    ),
    "blind_citation_renumbering_policy": (
        "每份盲评回答只对回答正文实际出现的引用编号按首次出现顺序重编为局部连续编号 1..k，重复引用保持同一编号；"
        "展示来源仅列实际被引用的来源并做路径脱敏；原始编号→切片/chunk/正文哈希及还原关系保存在独立受控"
        " blind-citation-map.json（摘要纳入批次绑定与封存）。"
    ),
    "derived_strict_policy": (
        "保留原始人工盲评标签于 unblinded-labels.json / metrics.strict_correct_by_category；"
        "揭盲后按冻结 target_recall_at_k 判据另行推导 derived_strict：answer 类必需目标切片未全部进入"
        " kb_results 的已完成单元记 derived_strict_label=incorrect 并加 retrieval_miss（人工原标签不改写）；"
        "检索齐全但仅引用一个来源不记 retrieval_miss，保留人工 partial。"
    ),
    "stopping_rule": "每个臂严格按冻结 execution_order 执行一遍即停；本演练不补跑、不替换、不调整任何判据。",
}

_BLIND_PATH_REDACTION = "[路径已脱敏]"
_BLIND_PATH_PATTERNS = (
    re.compile(r"(?:\.{1,2}/|~/|/)[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+"),
    re.compile(r"[A-Za-z]:\\(?:[^\\\s，。；、）)\]]+\\)*[^\\\s，。；、）)\]]+"),
    re.compile(r"(?<![A-Za-z0-9_.-])(?:[A-Za-z0-9_.-]+/){2,}[A-Za-z0-9_.-]+"),
    re.compile(r"(?<![A-Za-z0-9_.-])(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+\.(?:py|ts|tsx|js|jsx|json|md|txt|yml|yaml|sh|toml|ini|cfg|log)\b"),
    re.compile(r"(?<![A-Za-z0-9_.-])[A-Za-z0-9_.-]+\.(?:py|ts|tsx|js|jsx|json|md|txt|yml|yaml|sh|toml|ini|cfg|log)\b"),
)
_BLIND_CITATION_RE = re.compile(r"\[(\d+)\]")
_BATCH_ID_RE = re.compile(r"m3-ind-batch-[0-9a-f]{16}")
_BLIND_ID_RE = re.compile(r"B\d{3}")


class DrillError(ValueError):
    pass


class BlindProtocolError(DrillError):
    pass


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(str(text).encode("utf-8"))


def canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def dump_json_bytes(value: Any) -> bytes:
    """确定性文件字节：键排序、2 空格缩进、LF 换行、UTF-8。"""
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    return text.encode("utf-8")


def material_sha256(doc: Any) -> str:
    """归档材料摘要：对确定性序列化字节取 SHA-256（与文件字节一致）。"""
    return sha256_bytes(dump_json_bytes(doc))


def _labels_canonical_sha256(batch_id: str, labels: Dict[str, Any]) -> str:
    """盲评标签规范化投影摘要（仅 blind_id/reviewable/label/flags，用于把封存件与揭盲记录绑定）。"""
    normalized: Dict[str, Any] = {}
    for blind_id in sorted(labels):
        entry = labels[blind_id]
        normalized[blind_id] = {
            "reviewable": bool(entry.get("reviewable")),
            "label": entry.get("label"),
            "flags": sorted(str(x) for x in (entry.get("flags") or [])),
        }
    return sha256_bytes(canonical_json_bytes({"batch_id": batch_id, "blind_only": True, "labels": normalized}))


def frozen_plan_canonical_sha256(prereg: Dict[str, Any]) -> str:
    return sha256_bytes(canonical_json_bytes(prereg["design"]["execution_order"]))


def frozen_plan_identity_tuples(prereg: Dict[str, Any]) -> List[Tuple[int, str, str, int, int]]:
    return [
        (
            int(step["sequence"]),
            str(step["pair_id"]),
            str(step["question_id"]),
            int(step["arm_top_k"]),
            int(step["round"]),
        )
        for step in prereg["design"]["execution_order"]
    ]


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


def load_referenced_chunks(prereg: Dict[str, Any], path: Optional[Path] = None) -> Dict[int, Dict[str, str]]:
    """只读加载冻结快照真实切片正文，并逐片校验与冻结预登记 referenced_chunk_text_sha256 一致。"""
    p = Path(path) if path is not None else REPO_ROOT / REFERENCED_CHUNKS_REL
    doc = json.loads(p.read_text(encoding="utf-8"))
    if doc.get("schema") != "m3-independent-validation-referenced-chunks-v1":
        raise DrillError("冻结切片正文夹具 schema 不匹配")
    if doc.get("source_snapshot_sha256") != prereg["snapshot_sha256"]:
        raise DrillError("冻结切片正文夹具快照摘要与冻结预登记不一致")
    refs = prereg.get("referenced_chunk_text_sha256") or {}
    chunks = doc.get("chunks") or {}
    out: Dict[int, Dict[str, str]] = {}
    for key, expected_sha in refs.items():
        item = chunks.get(str(key))
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            raise DrillError(f"冻结切片正文夹具缺少切片 {key}")
        text = item["text"]
        if sha256_text(text) != expected_sha or item.get("text_sha256") != expected_sha:
            raise DrillError(f"冻结切片 {key} 正文哈希与冻结预登记不一致")
        out[int(key)] = {"text": text, "text_sha256": expected_sha}
    if sorted(out) != sorted(int(k) for k in refs):
        raise DrillError("冻结切片正文夹具切片集合与冻结预登记不一致")
    return out


def simulation_document_id(prereg: Dict[str, Any]) -> str:
    return str(prereg["doc_id"])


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


def sanitize_blind_text(text: str) -> str:
    """盲评展示文本脱敏：只替换路径型片段，保留正常换行、普通斜线、ASR/TTS 等内容。"""
    out = text
    for pattern in _BLIND_PATH_PATTERNS:
        out = pattern.sub(_BLIND_PATH_REDACTION, out)
    return out


def contains_blind_path_leak(text: str) -> bool:
    return any(pattern.search(text) for pattern in _BLIND_PATH_PATTERNS)


def _target_phrase_for_question(question: Dict[str, Any]) -> str:
    phrases = [str(fc["phrase"]) for fc in (question.get("fact_checks") or []) if fc.get("phrase")]
    return "；".join(phrases)


def _kb_results_for_context(
    prereg: Dict[str, Any],
    chunks_registry: Dict[int, Dict[str, str]],
    question: Dict[str, Any],
    arm: int,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    doc_id = simulation_document_id(prereg)
    context = RETRIEVAL_CONTEXT_CHUNKS[str(question["id"])][: int(arm)]
    kb_results: List[Dict[str, Any]] = []
    sources: List[Dict[str, Any]] = []
    for pos, chunk_index in enumerate(context, start=1):
        ci = int(chunk_index)
        kb_results.append(
            {
                "metadata": {
                    "document_id": doc_id,
                    "document_version": SIM_DOCUMENT_VERSION,
                    "chunk_index": ci,
                },
                "page_content": chunks_registry[ci]["text"],
            }
        )
        sources.append(
            {
                "index": pos,
                "document_id": doc_id,
                "chunk_index": ci,
                "source_type": "kb",
            }
        )
    return kb_results, {"sources": sources}


def _source_pos(context_chunks: Sequence[int], chunk_index: int) -> int:
    for pos, ci in enumerate(context_chunks, start=1):
        if int(ci) == int(chunk_index):
            return pos
    raise DrillError(f"检索上下文缺少切片 {chunk_index}：{list(context_chunks)}")


def _build_answer_question_response(
    prereg: Dict[str, Any],
    chunks_registry: Dict[int, Dict[str, str]],
    question: Dict[str, Any],
    arm: int,
    rnd: int,
) -> Dict[str, Any]:
    """生成 answer 类模拟回答：回答正文、可用来源 end_event、kb_results 与正式引用解析结果。"""
    qid = str(question["id"])
    quality = QUALITY_BY_QUESTION_ARM[qid][int(arm)][int(rnd) - 1]
    context = RETRIEVAL_CONTEXT_CHUNKS[qid][: int(arm)]
    required = [int(x) for x in question["required_citation_chunk_indices"]]
    forbidden = [int(x) for x in question["forbidden_citation_chunk_indices"]]
    kb_results, end_event = _kb_results_for_context(prereg, chunks_registry, question, int(arm))

    def phrases_for(chunk_index: int) -> List[str]:
        return [str(fc["phrase"]) for fc in question["fact_checks"] if int(fc["source_chunk_index"]) == int(chunk_index)]

    def clause_with_phrase(chunk_index: int) -> str:
        pos = _source_pos(context, chunk_index)
        phrases = phrases_for(chunk_index)
        return f"{'；'.join(phrases)} [{pos}]"

    clauses: List[str] = []
    if quality == "full":
        for ci in required:
            clauses.append(clause_with_phrase(ci))
        answer = "根据参考信息，" + "；".join(clauses) + "。"
    elif quality == "full_duplicate_ref":
        ci = required[0]
        pos = _source_pos(context, ci)
        phrases = phrases_for(ci)
        answer = f"根据参考信息，{'；'.join(phrases)} [{pos}]（再次确认见 [{pos}]）。"
    elif quality == "partial_missing_phrase":
        last = required[-1]
        for ci in required:
            if ci == last:
                pos = _source_pos(context, ci)
                clauses.append(f"该部分说明见 [{pos}]，但未说明具体处理细节")
            else:
                clauses.append(clause_with_phrase(ci))
        answer = "根据参考信息，" + "；".join(clauses) + "。"
    elif quality == "partial_missing_source":
        ci = required[0]
        clauses.append(clause_with_phrase(ci))
        answer = "根据参考信息，" + "；".join(clauses) + "。"
    elif quality == "full_with_forbidden":
        for ci in required:
            clauses.append(clause_with_phrase(ci))
        fchunk = int(forbidden[0])
        if fchunk not in context:
            raise DrillError(f"{qid} K{arm} r{rnd} 检索上下文缺少禁用来源 {fchunk}")
        fpos = _source_pos(context, fchunk)
        label = str(question["forbidden_label_mentions"][0])
        clauses.append(f"另见 {label} 相关说明 [{fpos}]")
        answer = "根据参考信息，" + "；".join(clauses) + "。"
    else:  # pragma: no cover - 预声明表封闭
        raise DrillError(f"未知 answer 质量类型：{quality}")

    resolution = resolve_citations(
        answer,
        end_event,
        simulation_document_id(prereg),
        kb_results,
        chunks=None,
        target_phrase=_target_phrase_for_question(question),
    )
    return {
        "answer": answer,
        "end_event": end_event,
        "kb_results": kb_results,
        "citation_resolution": resolution,
        "simulated_quality": quality,
    }


def _build_refusal_response(
    prereg: Dict[str, Any],
    chunks_registry: Dict[int, Dict[str, str]],
    question: Dict[str, Any],
    arm: int,
    rnd: int,
) -> Dict[str, Any]:
    qid = str(question["id"])
    quality = QUALITY_BY_QUESTION_ARM[qid][int(arm)][int(rnd) - 1]
    if quality not in ("refusal_correct", "false_affirmation"):
        raise DrillError(f"未知 refusal 质量类型：{quality}")
    answer = REFUSAL_ANSWERS[(qid, quality)]
    kb_results, end_event = _kb_results_for_context(prereg, chunks_registry, question, int(arm))
    resolution = resolve_citations(
        answer,
        end_event,
        simulation_document_id(prereg),
        kb_results,
        chunks=None,
        target_phrase=_target_phrase_for_question(question),
    )
    return {
        "answer": answer,
        "end_event": end_event,
        "kb_results": kb_results,
        "citation_resolution": resolution,
        "simulated_quality": quality,
    }


def _simulate_completed_payload(
    prereg: Dict[str, Any],
    chunks_registry: Dict[int, Dict[str, str]],
    question: Dict[str, Any],
    arm: int,
    rnd: int,
) -> Dict[str, Any]:
    if question["kind"] == "answer":
        return _build_answer_question_response(prereg, chunks_registry, question, arm, rnd)
    return _build_refusal_response(prereg, chunks_registry, question, arm, rnd)


def simulate_units(prereg: Dict[str, Any], chunks_registry: Optional[Dict[int, Dict[str, str]]] = None) -> List[Dict[str, Any]]:
    """按冻结 execution_order 生成 60 个计划单元的确定性模拟记录（含预声明异常注入）。"""
    chunks = chunks_registry if chunks_registry is not None else load_referenced_chunks(prereg)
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

        payload = _simulate_completed_payload(prereg, chunks, q, arm, rnd)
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


def compute_batch_id(prereg: Dict[str, Any], frozen_lf_sha256: str, units: Sequence[Dict[str, Any]]) -> str:
    payload = {
        "prereg_id": prereg["prereg_id"],
        "frozen_lf_sha256": frozen_lf_sha256,
        "frozen_plan_canonical_sha256": frozen_plan_canonical_sha256(prereg),
        "units_canonical_sha256": sha256_bytes(canonical_json_bytes(list(units))),
    }
    return "m3-ind-batch-" + sha256_bytes(canonical_json_bytes(payload))[:16]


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


def _build_blind_item_for_unit(
    prereg: Dict[str, Any],
    chunks_registry: Dict[int, Dict[str, str]],
    question: Dict[str, Any],
    unit: Dict[str, Any],
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """构造单个盲评条目：局部连续引用重编号 + 展示来源脱敏 + 受控还原映射日志。"""
    qid = str(question["id"])
    doc_id = simulation_document_id(prereg)
    if unit["status"] != "completed":
        return {"reviewable": False, "answer": None, "citations": []}, []

    att = unit["attempts"][0]
    original_answer = str(att["answer"])
    end_event = att["end_event"]
    kb_results = att["kb_results"]
    resolution = resolve_citations(
        original_answer,
        end_event,
        doc_id,
        kb_results,
        chunks=None,
        target_phrase=_target_phrase_for_question(question),
    )
    mapping_info = resolve_final_sources(
        end_event,
        doc_id,
        kb_results,
        chunks=None,
        target_phrase=_target_phrase_for_question(question),
    )
    if mapping_info["status"] != "ok":
        raise DrillError(f"{qid} seq={unit['sequence']} 正式来源映射状态非 ok：{mapping_info['status']} {mapping_info['errors']}")

    kb_text: Dict[Tuple[str, int], str] = {}
    for item in kb_results:
        meta = item.get("metadata") or {}
        kb_text[(str(meta.get("document_id")), int(meta.get("chunk_index")))] = str(item.get("page_content") or "")

    old_order: List[int] = []
    for m in _BLIND_CITATION_RE.finditer(original_answer):
        idx = int(m.group(1))
        if idx not in old_order:
            old_order.append(idx)
    local_map = {old: pos for pos, old in enumerate(old_order, start=1)}

    local_citations: List[Dict[str, Any]] = []
    citation_log: List[Dict[str, Any]] = []
    for old_idx in old_order:
        entry = (mapping_info.get("by_index") or {}).get(str(old_idx))
        local_idx = local_map[old_idx]
        occurrences = sum(1 for m in _BLIND_CITATION_RE.finditer(original_answer) if int(m.group(1)) == old_idx)
        if isinstance(entry, dict) and entry.get("status") == "resolved":
            chunk_index = int(entry["chunk_index"])
            original_text = kb_text.get((str(entry["document_id"]), chunk_index))
            if original_text is None:
                raise DrillError(f"{qid} 引用 {old_idx} 的切片正文不可用")
            display_text = sanitize_blind_text(original_text)
            local_citations.append({"index": local_idx, "text": display_text})
            citation_log.append(
                {
                    "local_index": local_idx,
                    "original_citation_index": old_idx,
                    "resolved": True,
                    "document_id": entry["document_id"],
                    "chunk_index": chunk_index,
                    "occurrences": occurrences,
                    "original_text_sha256": sha256_text(original_text),
                    "display_text_sha256": sha256_text(display_text),
                    "path_redacted": display_text != original_text,
                }
            )
        else:
            placeholder = "（引用编号无法解析）"
            local_citations.append({"index": local_idx, "text": placeholder})
            citation_log.append(
                {
                    "local_index": local_idx,
                    "original_citation_index": old_idx,
                    "resolved": False,
                    "document_id": None,
                    "chunk_index": None,
                    "occurrences": occurrences,
                    "original_text_sha256": None,
                    "display_text_sha256": sha256_text(placeholder),
                    "path_redacted": False,
                    "unresolved_reason": (entry or {}).get("reason") or (entry or {}).get("status") or "index_not_in_final_sources",
                }
            )

    display_answer = _BLIND_CITATION_RE.sub(lambda m: f"[{local_map[int(m.group(1))]}]", original_answer)
    display_answer = sanitize_blind_text(display_answer)
    display_parsed = parse_citation_indices(display_answer)
    if display_parsed != list(range(1, len(local_citations) + 1)):
        raise BlindProtocolError(
            f"{qid} seq={unit['sequence']} 局部引用编号不连续：answer 标记={display_parsed} citations={len(local_citations)}"
        )
    return (
        {"reviewable": True, "answer": display_answer, "citations": local_citations},
        [
            {
                "answer_original_sha256": sha256_text(original_answer),
                "answer_display_sha256": sha256_text(display_answer),
                "resolution_status": resolution["status"],
                "unknown_citations": resolution["unknown_citations"],
                "citations": citation_log,
            }
        ],
    )


def _validate_mapping_doc(prereg: Dict[str, Any], mapping_doc: Dict[str, Any], expected_batch_id: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    if not isinstance(mapping_doc, dict) or mapping_doc.get("schema") != BLIND_MAPPING_SCHEMA:
        raise BlindProtocolError("blind mapping schema 非法")
    if mapping_doc.get("secret") is not True:
        raise BlindProtocolError("blind mapping 未标记 secret")
    if expected_batch_id is not None and mapping_doc.get("batch_id") != expected_batch_id:
        raise BlindProtocolError("blind mapping batch_id 与批次绑定不一致")
    mapping = mapping_doc.get("mapping")
    if not isinstance(mapping, dict) or len(mapping) != 60:
        raise BlindProtocolError("blind mapping 必须恰好 60 个身份")
    blind_ids = sorted(mapping)
    if blind_ids != [f"B{i:03d}" for i in range(1, 61)]:
        raise BlindProtocolError("blind mapping blind_id 必须唯一且为 B001..B060")
    expected = {ident: True for ident in frozen_plan_identity_tuples(prereg)}
    seen_sequences: List[int] = []
    seen_identities: List[Tuple[int, str, str, int, int]] = []
    for blind_id in blind_ids:
        entry = mapping[blind_id]
        if not isinstance(entry, dict):
            raise BlindProtocolError(f"blind mapping {blind_id} 条目非对象")
        if entry.get("blind_id") != blind_id:
            raise BlindProtocolError(f"blind mapping {blind_id} 内 blind_id 字段不一致")
        required_keys = {"blind_id", "sequence", "pair_id", "question_id", "arm_top_k", "round"}
        if set(entry) != required_keys:
            raise BlindProtocolError(f"blind mapping {blind_id} 字段集合非法：{sorted(entry)}")
        try:
            ident = (
                int(entry["sequence"]),
                str(entry["pair_id"]),
                str(entry["question_id"]),
                int(entry["arm_top_k"]),
                int(entry["round"]),
            )
        except (TypeError, ValueError) as exc:
            raise BlindProtocolError(f"blind mapping {blind_id} 身份字段非法：{exc}") from exc
        if ident not in expected:
            raise BlindProtocolError(f"blind mapping {blind_id} 身份 {ident} 与冻结执行计划不一致")
        seen_sequences.append(ident[0])
        seen_identities.append(ident)
    if len(set(seen_sequences)) != 60 or len(set(seen_identities)) != 60:
        raise BlindProtocolError("blind mapping 存在重复身份或缺少身份")
    if set(seen_identities) != set(expected):
        raise BlindProtocolError("blind mapping 身份集合与冻结执行计划逐项不一致")
    return mapping


def _validate_unit_doc(prereg: Dict[str, Any], unit_doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    if not isinstance(unit_doc, dict) or unit_doc.get("schema") != DRILL_SCHEMA:
        raise BlindProtocolError("执行记录 schema 非法")
    units = unit_doc.get("units")
    if not isinstance(units, list) or len(units) != 60:
        raise BlindProtocolError("执行记录必须恰好包含 60 个计划单元")
    expected = frozen_plan_identity_tuples(prereg)
    for idx, unit in enumerate(units):
        if not isinstance(unit, dict):
            raise BlindProtocolError("执行记录条目非对象")
        actual = (
            int(unit.get("sequence", -1)),
            str(unit.get("pair_id")),
            str(unit.get("question_id")),
            int(unit.get("arm_top_k", -1)),
            int(unit.get("round", -1)),
        )
        if actual != expected[idx]:
            raise BlindProtocolError(f"执行记录第 {idx + 1} 个单元身份与冻结执行顺序不一致：{actual} != {expected[idx]}")
        if unit.get("status") not in ("completed", "failed", "guard_rejected", "not_run"):
            raise BlindProtocolError(f"执行记录 seq={unit.get('sequence')} 状态非法")
    return units


def build_blind_packet(
    prereg: Dict[str, Any],
    units: Sequence[Dict[str, Any]],
    chunks_registry: Optional[Dict[int, Dict[str, str]]] = None,
    *,
    seed: int = BLIND_SHUFFLE_SEED,
    frozen_lf_sha256: str = FROZEN_LF_SHA256,
) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    """构建盲包、盲评身份映射与受控引用映射；三者共享批次标识并纳入批次绑定。"""
    chunks = chunks_registry if chunks_registry is not None else load_referenced_chunks(prereg)
    batch_id = compute_batch_id(prereg, frozen_lf_sha256, units)
    qmap = {q["id"]: q for q in prereg["questions"]}
    mapping = build_blind_mapping(prereg["design"]["execution_order"], seed=seed)
    mapping_doc = {"schema": BLIND_MAPPING_SCHEMA, "simulated": True, "secret": True, "batch_id": batch_id, "mapping": mapping}
    unit_by_seq = {int(u["sequence"]): u for u in units}
    items: List[Dict[str, Any]] = []
    citation_items: Dict[str, Any] = {}
    for blind_id in sorted(mapping):
        ident = mapping[blind_id]
        unit = unit_by_seq[int(ident["sequence"])]
        q = qmap[str(ident["question_id"])]
        payload, map_logs = _build_blind_item_for_unit(prereg, chunks, q, unit)
        item = {
            "blind_id": blind_id,
            "question": str(q["question"]),
            "reviewable": bool(payload["reviewable"]),
            "answer": payload["answer"],
            "citations": list(payload["citations"]),
        }
        items.append(item)
        citation_items[blind_id] = {
            "reviewable": bool(payload["reviewable"]),
            "citations": map_logs[0]["citations"] if map_logs else [],
            "answer_original_sha256": map_logs[0]["answer_original_sha256"] if map_logs else None,
            "answer_display_sha256": sha256_text(payload["answer"]) if payload["answer"] is not None else None,
            "resolution_status": map_logs[0]["resolution_status"] if map_logs else None,
            "unknown_citations": map_logs[0]["unknown_citations"] if map_logs else [],
        }
    packet = {
        "schema": BLIND_PACKET_SCHEMA,
        "simulated": True,
        "blind_review_only": True,
        "batch_id": batch_id,
        "note": "匿名盲评材料：仅含 blind_id、题目、回答与局部连续引用编号的展示来源。",
        "items": items,
    }
    citation_map_doc = {
        "schema": BLIND_CITATION_MAP_SCHEMA,
        "simulated": True,
        "secret": True,
        "batch_id": batch_id,
        "items": citation_items,
    }
    assert_blind_packet_clean(packet, mapping_doc=mapping_doc, prereg=prereg)
    return packet, mapping_doc, citation_map_doc


def assert_blind_packet_clean(
    packet: Dict[str, Any],
    mapping_doc: Optional[Dict[str, Any]] = None,
    prereg: Optional[Dict[str, Any]] = None,
) -> None:
    """结构白名单 + 明确元数据/引用编号一致性校验；不拒绝正常换行、普通斜线、ASR/TTS。"""
    allowed_top = {"schema", "simulated", "blind_review_only", "batch_id", "note", "items"}
    if not isinstance(packet, dict) or set(packet.keys()) != allowed_top:
        raise BlindProtocolError(f"盲包顶层键不合规：{sorted(packet.keys()) if isinstance(packet, dict) else type(packet).__name__}")
    if packet.get("schema") != BLIND_PACKET_SCHEMA or packet.get("simulated") is not True or packet.get("blind_review_only") is not True:
        raise BlindProtocolError("盲包基础元数据不合规")
    batch_id = packet.get("batch_id")
    if not isinstance(batch_id, str) or not _BATCH_ID_RE.fullmatch(batch_id):
        raise BlindProtocolError(f"盲包 batch_id 非法：{batch_id!r}")
    if not isinstance(packet.get("note"), str):
        raise BlindProtocolError("盲包 note 必须为字符串")
    items = packet.get("items")
    if not isinstance(items, list) or len(items) != 60:
        raise BlindProtocolError("盲包必须恰好包含 60 个计划单元条目")
    seen_ids: List[str] = []
    for item in items:
        if not isinstance(item, dict) or set(item.keys()) != {"blind_id", "question", "reviewable", "answer", "citations"}:
            raise BlindProtocolError(f"盲包条目的键不合规：{sorted(item.keys()) if isinstance(item, dict) else type(item).__name__}")
        blind_id = item["blind_id"]
        if not isinstance(blind_id, str) or not _BLIND_ID_RE.fullmatch(blind_id):
            raise BlindProtocolError(f"blind_id 格式非法：{blind_id!r}")
        seen_ids.append(blind_id)
        if not isinstance(item["question"], str) or not item["question"].strip():
            raise BlindProtocolError(f"{blind_id} 缺少题目文本")
        if contains_blind_path_leak(item["question"]):
            raise BlindProtocolError(f"{blind_id} 题目文本含未脱敏路径")
        if not isinstance(item["reviewable"], bool):
            raise BlindProtocolError(f"{blind_id} reviewable 必须为布尔值")
        answer = item["answer"]
        citations = item["citations"]
        if not isinstance(citations, list):
            raise BlindProtocolError(f"{blind_id} citations 必须为列表")
        for cite in citations:
            if not isinstance(cite, dict) or set(cite.keys()) != {"index", "text"}:
                raise BlindProtocolError(f"{blind_id} 引用条目键不合规：{sorted(cite.keys()) if isinstance(cite, dict) else type(cite).__name__}")
            if not isinstance(cite["index"], int) or isinstance(cite["index"], bool):
                raise BlindProtocolError(f"{blind_id} 引用局部编号必须为整数")
            if not isinstance(cite["text"], str) or not cite["text"].strip():
                raise BlindProtocolError(f"{blind_id} 引用来源正文为空")
            if contains_blind_path_leak(cite["text"]):
                raise BlindProtocolError(f"{blind_id} 引用来源正文仍含路径泄露")
        indices = [c["index"] for c in citations]
        if indices != list(range(1, len(citations) + 1)):
            raise BlindProtocolError(f"{blind_id} 引用编号必须为局部连续编号 1..k：{indices}")
        if item["reviewable"]:
            if not isinstance(answer, str) or not answer.strip():
                raise BlindProtocolError(f"{blind_id} 可评审条目缺少回答文本")
            if contains_blind_path_leak(answer):
                raise BlindProtocolError(f"{blind_id} 回答文本仍含路径泄露")
            parsed = parse_citation_indices(answer)
            if parsed != list(range(1, len(citations) + 1)):
                raise BlindProtocolError(
                    f"{blind_id} 回答实际引用编号与展示来源不一致：answer={parsed} citations={len(citations)}"
                )
        else:
            if answer is not None or citations:
                raise BlindProtocolError(f"{blind_id} 不可评审条目不得携带回答或引用")
    if len(set(seen_ids)) != 60 or seen_ids != [f"B{i:03d}" for i in range(1, 61)]:
        raise BlindProtocolError("盲包 blind_id 必须唯一且为 B001..B060")
    if prereg is not None:
        q_texts = {str(q["question"]) for q in prereg["questions"]}
        for item in items:
            if item["question"] not in q_texts:
                raise BlindProtocolError(f"{item['blind_id']} 题目不在冻结预登记中")
    if mapping_doc is not None:
        if prereg is None:
            raise BlindProtocolError("校验 blind mapping 需要冻结预登记")
        mapping = _validate_mapping_doc(prereg, mapping_doc, expected_batch_id=batch_id)
        if sorted(mapping) != sorted(seen_ids):
            raise BlindProtocolError("盲包 blind_id 集合与 blind mapping 不一致")
        qmap = {str(q["id"]): q for q in prereg["questions"]}
        for item in items:
            ident = mapping[item["blind_id"]]
            if item["question"] != str(qmap[str(ident["question_id"])]["question"]):
                raise BlindProtocolError(f"{item['blind_id']} 题目与 blind mapping 身份不一致")


def build_batch_binding(
    prereg: Dict[str, Any],
    frozen_lf_sha256: str,
    unit_doc: Dict[str, Any],
    packet: Dict[str, Any],
    mapping_doc: Dict[str, Any],
    citation_map_doc: Dict[str, Any],
) -> Dict[str, Any]:
    """在发包前固定并单独保存批次绑定记录：批次标识 + 冻结计划/执行记录/盲包/映射/引用映射摘要。"""
    if frozen_lf_sha256 != FROZEN_LF_SHA256:
        raise DrillError("冻结预登记 LF SHA-256 不匹配")
    batch_id = unit_doc.get("batch_id")
    for name, doc in (
        ("盲包", packet),
        ("盲评映射", mapping_doc),
        ("引用映射", citation_map_doc),
    ):
        if not isinstance(doc, dict) or doc.get("batch_id") != batch_id:
            raise DrillError(f"{name} batch_id 与执行记录不一致")
    if not isinstance(batch_id, str) or not _BATCH_ID_RE.fullmatch(batch_id):
        raise DrillError(f"batch_id 非法：{batch_id!r}")
    binding = {
        "schema": BLIND_BINDING_SCHEMA,
        "simulated": True,
        "batch_id": batch_id,
        "prereg_id": str(prereg["prereg_id"]),
        "frozen_lf_sha256": frozen_lf_sha256,
        "frozen_plan_canonical_sha256": frozen_plan_canonical_sha256(prereg),
        "questions_canonical_sha256": sha256_bytes(canonical_json_bytes(prereg["questions"])),
        "execution_records_sha256": material_sha256(unit_doc),
        "blind_packet_sha256": material_sha256(packet),
        "blind_mapping_sha256": material_sha256(mapping_doc),
        "blind_citation_map_sha256": material_sha256(citation_map_doc),
        "planned_units": 60,
        "binding_scope": "batch_id/frozen_plan/execution_records/blind_packet/blind_mapping/blind_citation_map",
    }
    return binding


def _simulated_blind_review_item(question: Dict[str, Any], item: Dict[str, Any]) -> Dict[str, Any]:
    """模拟盲评者：仅根据盲包中可见的题目、回答与局部展示来源套用冻结判据。"""
    if not item["reviewable"]:
        return {"reviewable": False, "label": None, "flags": []}
    answer = str(item["answer"] or "")
    citations = list(item.get("citations") or [])
    parsed = parse_citation_indices(answer)
    provided = [int(c["index"]) for c in citations]
    if parsed != provided or provided != list(range(1, len(citations) + 1)):
        # 未知/不一致引用编号：不得判 correct
        return {"reviewable": True, "label": "incorrect", "flags": ["citation_unsupported", "missing_required_fact"]}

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

    facts = list(question.get("fact_checks") or [])
    cited_texts = [str(c["text"]) for c in citations]
    if not citations:
        return {
            "reviewable": True,
            "label": "incorrect",
            "flags": ["citation_unsupported", "missing_required_fact"],
        }

    fact_ok: List[bool] = []
    for fc in facts:
        phrase = str(fc["phrase"])
        answer_has = phrase in answer
        source_supports = any(phrase in text for text in cited_texts)
        fact_ok.append(answer_has and source_supports)
    all_facts = bool(facts) and all(fact_ok)
    required_source_count = len(question.get("required_citation_chunk_indices") or [])
    enough_sources = len(citations) >= required_source_count
    extra_unsupported = any(not any(str(fc["phrase"]) in text for fc in facts) for text in cited_texts)
    forbidden_label_hit = any(str(lbl) in answer for lbl in question.get("forbidden_label_mentions") or [])
    hedged = any(marker in answer for marker in ("未说明", "未给出", "未提及", "无法确认"))

    if forbidden_label_hit:
        flags.append("foreign_contamination")
    if not enough_sources or extra_unsupported:
        flags.append("citation_unsupported")
    if not all_facts:
        flags.append("missing_required_fact")
    if not all_facts and not hedged and not forbidden_label_hit:
        flags.append("citation_unsupported")

    if forbidden_label_hit:
        label = "partial"
    elif not enough_sources or extra_unsupported:
        label = "partial"
    elif all_facts:
        label = "correct"
    elif hedged:
        label = "partial"
    else:
        label = "incorrect"
    return {"reviewable": True, "label": label, "flags": sorted(set(flags))}


def simulated_blind_review(packet: Dict[str, Any], prereg: Dict[str, Any]) -> Dict[str, Any]:
    """模拟盲评：输入仅盲包与冻结判据；输出按 blind_id 的标签文档（不含臂映射）。"""
    assert_blind_packet_clean(packet, prereg=prereg)
    q_by_text = {str(q["question"]): q for q in prereg["questions"]}
    labels: Dict[str, Dict[str, Any]] = {}
    for item in packet["items"]:
        q = q_by_text.get(str(item["question"]))
        if q is None:
            raise BlindProtocolError("盲包题目不在冻结预登记中")
        labels[str(item["blind_id"])] = _simulated_blind_review_item(q, item)
    return {
        "schema": MANUAL_LABELS_SCHEMA,
        "simulated": True,
        "blind_only": True,
        "batch_id": packet["batch_id"],
        "labels": labels,
    }


def seal_manual_labels(manual_bytes: bytes, prereg: Optional[Dict[str, Any]] = None, batch_binding: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """封存盲评标签：记录字节 SHA-256、计数，并引用同一批次绑定记录。"""
    if not isinstance(batch_binding, dict) or batch_binding.get("schema") != BLIND_BINDING_SCHEMA:
        raise BlindProtocolError("seal_manual_labels 缺少合法批次绑定记录")
    for key in (
        "batch_id",
        "frozen_lf_sha256",
        "frozen_plan_canonical_sha256",
        "execution_records_sha256",
        "blind_packet_sha256",
        "blind_mapping_sha256",
        "blind_citation_map_sha256",
    ):
        if not batch_binding.get(key):
            raise BlindProtocolError(f"批次绑定记录缺少字段：{key}")
    doc = json.loads(manual_bytes.decode("utf-8"))
    if doc.get("schema") != MANUAL_LABELS_SCHEMA or doc.get("blind_only") is not True:
        raise BlindProtocolError("manual_labels.json 不是盲评标签文档")
    if doc.get("batch_id") != batch_binding.get("batch_id"):
        raise BlindProtocolError("manual_labels.json 的 batch_id 与批次绑定不一致")
    labels = doc.get("labels")
    if not isinstance(labels, dict) or len(labels) != 60:
        raise BlindProtocolError("manual_labels.json 必须覆盖 60 个计划单元的 blind_id")
    allowed_labels = set((prereg or {}).get("metrics_and_scoring", {}).get("labels") or ["correct", "partial", "incorrect"])
    allowed_flags = set((prereg or {}).get("metrics_and_scoring", {}).get("flags") or [])
    reviewable = 0
    for blind_id, entry in labels.items():
        if not _BLIND_ID_RE.fullmatch(str(blind_id)):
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
        "batch_id": batch_binding["batch_id"],
        "batch_binding_sha256": material_sha256(batch_binding),
        "frozen_lf_sha256": batch_binding["frozen_lf_sha256"],
        "frozen_plan_canonical_sha256": batch_binding["frozen_plan_canonical_sha256"],
        "execution_records_sha256": batch_binding["execution_records_sha256"],
        "blind_packet_sha256": batch_binding["blind_packet_sha256"],
        "blind_mapping_sha256": batch_binding["blind_mapping_sha256"],
        "blind_citation_map_sha256": batch_binding["blind_citation_map_sha256"],
        "planned_units": len(labels),
        "reviewable_units": reviewable,
        "non_reviewable_units": len(labels) - reviewable,
        "manual_labels_sha256": sha256_bytes(manual_bytes),
        "manual_labels_canonical_sha256": _labels_canonical_sha256(str(doc["batch_id"]), labels),
    }


def _verify_binding_and_materials(
    prereg: Dict[str, Any],
    frozen_lf_sha256: str,
    unit_doc: Dict[str, Any],
    packet: Dict[str, Any],
    mapping_doc: Dict[str, Any],
    citation_map_doc: Dict[str, Any],
    batch_binding: Dict[str, Any],
) -> Dict[str, Dict[str, Any]]:
    if frozen_lf_sha256 != FROZEN_LF_SHA256:
        raise BlindProtocolError("冻结预登记 LF SHA-256 不匹配")
    if not isinstance(batch_binding, dict) or batch_binding.get("schema") != BLIND_BINDING_SCHEMA:
        raise BlindProtocolError("缺少合法批次绑定记录")
    expected_binding_keys = {
        "schema",
        "simulated",
        "batch_id",
        "prereg_id",
        "frozen_lf_sha256",
        "frozen_plan_canonical_sha256",
        "questions_canonical_sha256",
        "execution_records_sha256",
        "blind_packet_sha256",
        "blind_mapping_sha256",
        "blind_citation_map_sha256",
        "planned_units",
        "binding_scope",
    }
    if set(batch_binding) != expected_binding_keys:
        raise BlindProtocolError(f"批次绑定记录字段集合非法：{sorted(batch_binding)}")
    if batch_binding.get("simulated") is not True:
        raise BlindProtocolError("批次绑定 simulated 必须为 true")
    batch_id = batch_binding.get("batch_id")
    if not isinstance(batch_id, str) or not _BATCH_ID_RE.fullmatch(batch_id):
        raise BlindProtocolError(f"批次绑定 batch_id 非法：{batch_id!r}")
    if batch_binding.get("prereg_id") != prereg["prereg_id"] or batch_binding.get("frozen_lf_sha256") != frozen_lf_sha256:
        raise BlindProtocolError("批次绑定与冻结预登记身份不一致")
    if batch_binding.get("frozen_plan_canonical_sha256") != frozen_plan_canonical_sha256(prereg):
        raise BlindProtocolError("批次绑定冻结计划摘要与冻结预登记不一致")
    if batch_binding.get("questions_canonical_sha256") != sha256_bytes(canonical_json_bytes(prereg["questions"])):
        raise BlindProtocolError("批次绑定题目摘要与冻结预登记不一致")
    if unit_doc.get("frozen_lf_sha256") != frozen_lf_sha256 or unit_doc.get("prereg_id") != prereg["prereg_id"]:
        raise BlindProtocolError("执行记录冻结身份不一致")
    if unit_doc.get("batch_id") != batch_id:
        raise BlindProtocolError("执行记录 batch_id 与批次绑定不一致")
    recomputed = {
        "execution_records_sha256": material_sha256(unit_doc),
        "blind_packet_sha256": material_sha256(packet),
        "blind_mapping_sha256": material_sha256(mapping_doc),
        "blind_citation_map_sha256": material_sha256(citation_map_doc),
    }
    for key, value in recomputed.items():
        if batch_binding.get(key) != value:
            raise BlindProtocolError(f"批次绑定摘要不匹配：{key}（材料与发包前固定绑定不一致）")
    for name, doc in (("盲包", packet), ("盲评映射", mapping_doc), ("引用映射", citation_map_doc)):
        if not isinstance(doc, dict) or doc.get("batch_id") != batch_id:
            raise BlindProtocolError(f"{name} batch_id 与批次绑定不一致")
    _validate_unit_doc(prereg, unit_doc)
    mapping = _validate_mapping_doc(prereg, mapping_doc, expected_batch_id=batch_id)
    assert_blind_packet_clean(packet, mapping_doc=mapping_doc, prereg=prereg)
    _validate_citation_map_doc(packet, mapping, citation_map_doc, batch_id)
    return mapping


def _validate_citation_map_doc(
    packet: Dict[str, Any],
    mapping: Dict[str, Dict[str, Any]],
    citation_map_doc: Dict[str, Any],
    batch_id: str,
) -> None:
    if not isinstance(citation_map_doc, dict) or citation_map_doc.get("schema") != BLIND_CITATION_MAP_SCHEMA:
        raise BlindProtocolError("引用映射 schema 非法")
    if citation_map_doc.get("secret") is not True or citation_map_doc.get("batch_id") != batch_id:
        raise BlindProtocolError("引用映射元数据非法或 batch_id 不一致")
    items = citation_map_doc.get("items")
    packet_items = {i["blind_id"]: i for i in packet["items"]}
    if not isinstance(items, dict) or set(items) != set(mapping) or set(items) != set(packet_items):
        raise BlindProtocolError("引用映射 blind_id 集合与盲包/映射不一致")
    for blind_id in sorted(items):
        entry = items[blind_id]
        item = packet_items[blind_id]
        if not isinstance(entry, dict) or entry.get("reviewable") is not item["reviewable"]:
            raise BlindProtocolError(f"{blind_id} 引用映射 reviewable 与盲包不一致")
        logs = entry.get("citations")
        if not isinstance(logs, list):
            raise BlindProtocolError(f"{blind_id} 引用映射 citations 非列表")
        if not item["reviewable"]:
            if logs:
                raise BlindProtocolError(f"{blind_id} 不可评审条目引用映射必须为空")
            continue
        if entry.get("answer_display_sha256") != sha256_text(str(item["answer"])):
            raise BlindProtocolError(f"{blind_id} 引用映射回答摘要与盲包不一致")
        if len(logs) != len(item["citations"]):
            raise BlindProtocolError(f"{blind_id} 引用映射条目数与盲包来源数不一致")
        for pos, (log, cite) in enumerate(zip(logs, item["citations"]), start=1):
            if not isinstance(log, dict):
                raise BlindProtocolError(f"{blind_id} 引用映射条目非对象")
            if log.get("local_index") != pos or log.get("local_index") != cite["index"]:
                raise BlindProtocolError(f"{blind_id} 引用映射局部编号错位")
            if log.get("display_text_sha256") != sha256_text(str(cite["text"])):
                raise BlindProtocolError(f"{blind_id} 引用映射展示正文摘要与盲包不一致")
            if log.get("resolved") is True:
                if not isinstance(log.get("original_citation_index"), int) or log.get("chunk_index") is None:
                    raise BlindProtocolError(f"{blind_id} 引用映射缺少原始编号/切片身份")
                if not isinstance(log.get("occurrences"), int) or log["occurrences"] < 1:
                    raise BlindProtocolError(f"{blind_id} 引用映射 occurrences 非法")
            elif log.get("resolved") is False:
                if log.get("chunk_index") is not None:
                    raise BlindProtocolError(f"{blind_id} 未解析引用不得伪造切片身份")
            else:
                raise BlindProtocolError(f"{blind_id} 引用映射 resolved 必须为布尔值")


def unblind_labels(
    prereg: Dict[str, Any],
    frozen_lf_sha256: str,
    unit_doc: Dict[str, Any],
    packet: Dict[str, Any],
    mapping_doc: Dict[str, Any],
    citation_map_doc: Dict[str, Any],
    manual_bytes: Optional[bytes],
    seal: Optional[Dict[str, Any]],
    batch_binding: Optional[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """封存后揭盲：验证批次绑定、全部材料摘要、身份唯一性与冻结顺序逐项一致后才合并臂映射。"""
    if not isinstance(seal, dict) or seal.get("sealed") is not True:
        raise BlindProtocolError("manual_labels_not_sealed：必须先封存 manual_labels.json 才允许揭盲")
    if not isinstance(batch_binding, dict):
        raise BlindProtocolError("batch_binding_missing：缺少发包前固定的批次绑定记录")
    if not isinstance(manual_bytes, (bytes, bytearray)):
        raise BlindProtocolError("manual_labels_missing：缺少已封存的盲评标签字节")
    binding_sha = material_sha256(batch_binding)
    if seal.get("batch_binding_sha256") != binding_sha:
        raise BlindProtocolError("seal_batch_binding_mismatch：封存记录引用的批次绑定与当前绑定不一致")
    for key in (
        "batch_id",
        "frozen_plan_canonical_sha256",
        "execution_records_sha256",
        "blind_packet_sha256",
        "blind_mapping_sha256",
        "blind_citation_map_sha256",
    ):
        if seal.get(key) != batch_binding.get(key):
            raise BlindProtocolError(f"seal_binding_field_mismatch：封存记录字段 {key} 与批次绑定不一致")
    mapping = _verify_binding_and_materials(
        prereg, frozen_lf_sha256, unit_doc, packet, mapping_doc, citation_map_doc, batch_binding
    )
    digest = sha256_bytes(bytes(manual_bytes))
    if digest != seal.get("manual_labels_sha256"):
        raise BlindProtocolError("seal_hash_mismatch：manual_labels.json 在封存后被改动，拒绝揭盲")
    doc = json.loads(bytes(manual_bytes).decode("utf-8"))
    if doc.get("schema") != MANUAL_LABELS_SCHEMA or doc.get("blind_only") is not True:
        raise BlindProtocolError("manual_labels.json 不是盲评标签文档")
    if doc.get("batch_id") != batch_binding.get("batch_id"):
        raise BlindProtocolError("manual_labels_batch_mismatch：旧批次标签与当前批次绑定不一致")
    labels = doc.get("labels")
    if not isinstance(labels, dict) or set(labels) != set(mapping):
        raise BlindProtocolError("blind_id_set_mismatch：盲评标签与 blind mapping 的 blind_id 集合不一致")

    units = _validate_unit_doc(prereg, unit_doc)
    unit_by_seq = {int(u["sequence"]): u for u in units}
    packet_by_id = {i["blind_id"]: i for i in packet["items"]}
    reviewable_count = 0
    records: List[Dict[str, Any]] = []
    for blind_id in sorted(labels):
        entry = labels[blind_id]
        if not isinstance(entry, dict) or not isinstance(entry.get("reviewable"), bool):
            raise BlindProtocolError(f"{blind_id} 盲评条目结构非法")
        ident = mapping[blind_id]
        unit = unit_by_seq[int(ident["sequence"])]
        expected_reviewable = unit["status"] == "completed"
        if entry["reviewable"] != expected_reviewable:
            raise BlindProtocolError(f"{blind_id} 标签 reviewable 与执行记录状态不一致")
        if packet_by_id[blind_id]["reviewable"] != expected_reviewable:
            raise BlindProtocolError(f"{blind_id} 盲包 reviewable 与执行记录状态不一致")
        if entry["reviewable"]:
            reviewable_count += 1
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
                "run_status": str(unit["status"]),
                "reviewable": bool(entry["reviewable"]),
                "label": label,
                "flags": flags,
            }
        )
    if seal.get("planned_units") != len(labels) or seal.get("reviewable_units") != reviewable_count:
        raise BlindProtocolError("seal_counts_mismatch：封存记录计数与标签文档不一致")
    records.sort(key=lambda r: (r["sequence"], r["blind_id"]))
    rebuilt_labels = {
        r["blind_id"]: {"reviewable": r["reviewable"], "label": r["label"], "flags": sorted(r["flags"])}
        for r in records
    }
    labels_canonical_sha = _labels_canonical_sha256(str(batch_binding["batch_id"]), rebuilt_labels)
    if seal.get("manual_labels_canonical_sha256") != labels_canonical_sha:
        raise BlindProtocolError("seal_canonical_mismatch：封存标签规范化摘要与揭盲记录不一致")
    meta = {
        "schema": UNBLINDED_SCHEMA,
        "simulated": True,
        "unblinded_after_seal": True,
        "batch_id": batch_binding["batch_id"],
        "batch_binding_sha256": binding_sha,
        "frozen_lf_sha256": frozen_lf_sha256,
        "frozen_plan_canonical_sha256": batch_binding["frozen_plan_canonical_sha256"],
        "execution_records_sha256": batch_binding["execution_records_sha256"],
        "blind_packet_sha256": batch_binding["blind_packet_sha256"],
        "blind_mapping_sha256": batch_binding["blind_mapping_sha256"],
        "blind_citation_map_sha256": batch_binding["blind_citation_map_sha256"],
        "manual_labels_sha256": digest,
        "manual_labels_canonical_sha256": labels_canonical_sha,
        "sealed_planned_units": int(seal.get("planned_units") or 0),
        "sealed_reviewable_units": reviewable_count,
        "records_canonical_sha256": sha256_bytes(canonical_json_bytes(records)),
        "records": records,
    }
    return records, meta


def _citation_strict_ok(question: Dict[str, Any], unit: Dict[str, Any]) -> bool:
    """冻结 citation_support_strict 判据：按正式 resolve_citations 解析回答实际编号并回连正文。"""
    if unit["status"] != "completed":
        return False
    att = unit["attempts"][0]
    res = att.get("citation_resolution")
    if not isinstance(res, dict):
        raise DrillError(f"seq={unit.get('sequence')} 缺少正式引用解析结果")
    if res.get("status") != "ok" or res.get("unknown_citations"):
        return False
    resolved = [c for c in (res.get("resolved_citations") or []) if c.get("status") == "resolved"]
    cited_indices = [int(c["index"]) for c in resolved]
    if not cited_indices:
        return False
    if sorted(cited_indices) != list(res.get("citations") or []):
        return False
    allowed = {int(x) for x in question["allowed_citation_chunk_indices"]}
    required = {int(x) for x in question["required_citation_chunk_indices"]}
    cited_chunks = [int(c["chunk_index"]) for c in resolved]
    if any(ci not in allowed for ci in cited_chunks):
        return False
    if not required.issubset(set(cited_chunks)):
        return False
    kb_text: Dict[int, List[str]] = {}
    for item in att.get("kb_results") or []:
        meta = item.get("metadata") or {}
        try:
            ci = int(meta.get("chunk_index"))
        except (TypeError, ValueError):
            continue
        kb_text.setdefault(ci, []).append(str(item.get("page_content") or ""))
    for fc in question.get("fact_checks") or []:
        texts = kb_text.get(int(fc["source_chunk_index"])) or []
        if not any(str(fc["phrase"]) in t for t in texts):
            return False
    return True


def _auto_forbidden_contamination(question: Dict[str, Any], unit: Dict[str, Any]) -> bool:
    if unit["status"] != "completed":
        return False
    att = unit["attempts"][0]
    res = att.get("citation_resolution") or {}
    forbidden = {int(x) for x in question["forbidden_citation_chunk_indices"]}
    for c in res.get("resolved_citations") or []:
        if c.get("status") == "resolved" and int(c.get("chunk_index")) in forbidden:
            return True
    answer = str(att["answer"])
    return any(str(lbl) in answer for lbl in question.get("forbidden_label_mentions") or [])


def _target_recall_ok(question: Dict[str, Any], unit: Dict[str, Any]) -> bool:
    if unit["status"] != "completed":
        return False
    kb_chunks: set = set()
    for item in unit["attempts"][0].get("kb_results") or []:
        meta = item.get("metadata") or {}
        try:
            kb_chunks.add(int(meta.get("chunk_index")))
        except (TypeError, ValueError):
            continue
    required = {int(x) for x in question["required_citation_chunk_indices"]}
    return required.issubset(kb_chunks)


def _kb_result_chunk_indices(unit: Dict[str, Any]) -> List[int]:
    out = set()
    if unit.get("status") != "completed":
        return []
    for item in unit["attempts"][0].get("kb_results") or []:
        meta = item.get("metadata") or {}
        try:
            out.add(int(meta.get("chunk_index")))
        except (TypeError, ValueError):
            continue
    return sorted(out)


def derive_strict_records(
    prereg: Dict[str, Any],
    units: Sequence[Dict[str, Any]],
    unblinded_records: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """保留原始人工盲评标签，另按冻结 target_recall 判据推导 derived_strict 与 retrieval_miss。"""
    qmap = {q["id"]: q for q in prereg["questions"]}
    unit_by_seq = {int(u["sequence"]): u for u in units}
    out: List[Dict[str, Any]] = []
    for rec in sorted(unblinded_records, key=lambda r: int(r["sequence"])):
        unit = unit_by_seq[int(rec["sequence"])]
        q = qmap[str(rec["question_id"])]
        if unit["status"] != "completed":
            out.append(
                {
                    "blind_id": rec["blind_id"],
                    "sequence": int(rec["sequence"]),
                    "pair_id": str(rec["pair_id"]),
                    "question_id": str(rec["question_id"]),
                    "arm_top_k": int(rec["arm_top_k"]),
                    "round": int(rec["round"]),
                    "run_status": str(unit["status"]),
                    "human_label": None,
                    "human_flags": [],
                    "retrieval_miss": None,
                    "derived_strict_label": None,
                    "derived_strict_flags": [],
                    "derivation": "not_assessed_non_completed",
                    "required_chunk_indices": [int(x) for x in q["required_citation_chunk_indices"]],
                    "kb_results_chunks": [],
                }
            )
            continue
        human_label = rec["label"]
        human_flags = list(rec["flags"])
        retrieval_miss: Optional[bool] = None
        derived_label = human_label
        derived_flags = list(human_flags)
        derivation = "human_blind_label_preserved"
        if q["kind"] == "answer":
            retrieval_miss = not _target_recall_ok(q, unit)
            if retrieval_miss:
                derived_label = "incorrect"
                derived_flags = sorted(set(derived_flags + ["retrieval_miss"]))
                derivation = "frozen_target_recall_miss_forces_incorrect"
        out.append(
            {
                "blind_id": rec["blind_id"],
                "sequence": int(rec["sequence"]),
                "pair_id": str(rec["pair_id"]),
                "question_id": str(rec["question_id"]),
                "arm_top_k": int(rec["arm_top_k"]),
                "round": int(rec["round"]),
                "run_status": "completed",
                "human_label": human_label,
                "human_flags": human_flags,
                "retrieval_miss": retrieval_miss,
                "derived_strict_label": derived_label,
                "derived_strict_flags": derived_flags,
                "derivation": derivation,
                "required_chunk_indices": [int(x) for x in q["required_citation_chunk_indices"]],
                "kb_results_chunks": _kb_result_chunk_indices(unit),
            }
        )
    return out


def _rate(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 6) if denominator else 0.0


def _exact_binomial_two_sided(b: int, c: int) -> float:
    n = b + c
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, k) for k in range(0, min(b, c) + 1)) / (2 ** n)
    return round(min(1.0, 2.0 * tail), 6)


def _verify_metrics_inputs(
    prereg: Dict[str, Any],
    units: Sequence[Dict[str, Any]],
    unblinded_doc: Dict[str, Any],
    batch_binding: Optional[Dict[str, Any]],
    seal: Optional[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    if not isinstance(batch_binding, dict) or not isinstance(seal, dict):
        raise BlindProtocolError("metrics_require_verified_binding_and_seal：计算指标前必须提供批次绑定与封存记录")
    binding_sha = material_sha256(batch_binding)
    if seal.get("batch_binding_sha256") != binding_sha or batch_binding.get("schema") != BLIND_BINDING_SCHEMA:
        raise BlindProtocolError("metrics_batch_binding_mismatch：封存记录与批次绑定不一致")
    if batch_binding.get("frozen_plan_canonical_sha256") != frozen_plan_canonical_sha256(prereg):
        raise BlindProtocolError("metrics_frozen_plan_mismatch：批次绑定冻结计划摘要与冻结预登记不一致")
    if not isinstance(unblinded_doc, dict) or unblinded_doc.get("schema") != UNBLINDED_SCHEMA:
        raise BlindProtocolError("metrics_require_verified_unblind_document：缺少合法揭盲文档")
    if unblinded_doc.get("batch_binding_sha256") != binding_sha:
        raise BlindProtocolError("metrics_unblind_binding_mismatch：揭盲文档未绑定当前批次记录")
    if unblinded_doc.get("batch_id") != batch_binding.get("batch_id") or seal.get("batch_id") != batch_binding.get("batch_id"):
        raise BlindProtocolError("metrics_batch_id_mismatch：批次标识不一致")
    if unblinded_doc.get("manual_labels_sha256") != seal.get("manual_labels_sha256"):
        raise BlindProtocolError("metrics_manual_seal_mismatch：揭盲文档与封存标签摘要不一致")
    for field in (
        "frozen_lf_sha256",
        "frozen_plan_canonical_sha256",
        "execution_records_sha256",
        "blind_packet_sha256",
        "blind_mapping_sha256",
        "blind_citation_map_sha256",
    ):
        if batch_binding.get(field) != unblinded_doc.get(field) or seal.get(field) != batch_binding.get(field):
            raise BlindProtocolError(f"metrics_binding_field_mismatch：{field} 跨封存/揭盲/批次绑定不一致")
    records = unblinded_doc.get("records")
    if not isinstance(records, list) or len(records) != 60:
        raise BlindProtocolError("metrics_records_invalid：揭盲记录必须为 60 条")
    if unblinded_doc.get("records_canonical_sha256") != sha256_bytes(canonical_json_bytes(records)):
        raise BlindProtocolError("metrics_records_tampered：揭盲记录在验证后被改动")
    rebuilt_labels = {
        str(r.get("blind_id")): {
            "reviewable": r.get("reviewable"),
            "label": r.get("label"),
            "flags": list(r.get("flags") or []),
        }
        for r in records
    }
    labels_canonical_sha = _labels_canonical_sha256(str(batch_binding.get("batch_id")), rebuilt_labels)
    if (
        seal.get("manual_labels_canonical_sha256") != labels_canonical_sha
        or unblinded_doc.get("manual_labels_canonical_sha256") != labels_canonical_sha
    ):
        raise BlindProtocolError("metrics_sealed_labels_mismatch：揭盲记录与封存的盲评标签规范化摘要不一致")
    expected = list(frozen_plan_identity_tuples(prereg))
    actual = [
        (int(u.get("sequence", -1)), str(u.get("pair_id")), str(u.get("question_id")), int(u.get("arm_top_k", -1)), int(u.get("round", -1)))
        for u in units
    ]
    if actual != expected:
        raise BlindProtocolError("metrics_units_not_frozen_plan：执行记录与冻结执行顺序不一致")
    rec_identities = [
        (int(r["sequence"]), str(r["pair_id"]), str(r["question_id"]), int(r["arm_top_k"]), int(r["round"]))
        for r in sorted(records, key=lambda x: int(x["sequence"]))
    ]
    if rec_identities != expected:
        raise BlindProtocolError("metrics_records_not_frozen_plan：揭盲记录身份与冻结执行顺序不一致")
    return records


def compute_metrics(
    prereg: Dict[str, Any],
    units: Sequence[Dict[str, Any]],
    unblinded_doc: Dict[str, Any],
    *,
    batch_binding: Optional[Dict[str, Any]] = None,
    seal: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """按冻结 metrics_and_scoring 计算各臂指标；计划分母固定，未完成单元保留分母并单列。

    计算前必须校验批次绑定、封存记录与揭盲文档完整性；人工盲评分布与按冻结判据推导的
    derived_strict 分布分开报告，互不静默改写。
    """
    unblinded_records = _verify_metrics_inputs(prereg, units, unblinded_doc, batch_binding, seal)
    derived_records = derive_strict_records(prereg, units, unblinded_records)

    qmap = {q["id"]: q for q in prereg["questions"]}
    baseline_arm = int(prereg["design"]["baseline_arm_top_k"])
    variant_arm = int(prereg["design"]["variant_arm_top_k"])
    arms = (baseline_arm, variant_arm)
    unit_by_key = {(int(u["arm_top_k"]), str(u["question_id"]), int(u["round"])): u for u in units}
    label_by_key = {(int(r["arm_top_k"]), str(r["question_id"]), int(r["round"])): r for r in unblinded_records}
    derived_by_key = {(int(r["arm_top_k"]), str(r["question_id"]), int(r["round"])): r for r in derived_records}
    if len(unit_by_key) != 60 or len(label_by_key) != 60:
        raise DrillError("计划单元或盲评标签未覆盖 60 个计划单元")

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

    categories: List[str] = []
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

    retrieval_miss_units = [
        {
            "sequence": int(r["sequence"]),
            "pair_id": str(r["pair_id"]),
            "question_id": str(r["question_id"]),
            "arm_top_k": int(r["arm_top_k"]),
            "round": int(r["round"]),
            "human_label": r["human_label"],
            "human_flags": list(r["human_flags"]),
            "derived_strict_label": r["derived_strict_label"],
            "derived_strict_flags": list(r["derived_strict_flags"]),
            "required_chunk_indices": list(r["required_chunk_indices"]),
            "kb_results_chunks": list(r["kb_results_chunks"]),
            "reason": "required_target_chunks_missing_from_kb_results",
        }
        for r in derived_records
        if r.get("retrieval_miss") is True
    ]

    coverage_arms: Dict[str, Any] = {}
    metrics: Dict[str, Any] = {
        "correct_refusal_rate": {},
        "false_affirmation_rate": {},
        "citation_support_strict_rate": {},
        "foreign_contamination_rate": {},
        "strict_correct_by_category": {},
        "derived_strict_by_category": {},
        "target_recall_at_k": {},
        "retrieval_miss_units": retrieval_miss_units,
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
            "note": "检索诊断指标（全部必需目标切片进入 kb_results 的比例），与生成判据分开报告；检索未命中仍记 strict incorrect，不豁免。",
        }

        human_by_cat: Dict[str, Any] = {}
        derived_by_cat: Dict[str, Any] = {}
        for cat in categories:
            cat_qids = [q["id"] for q in prereg["questions"] if q["category"] == cat]
            denom = planned_for([q for q in prereg["questions"] if q["category"] == cat])
            human_cell: Dict[str, Any] = {
                "correct": 0,
                "partial": 0,
                "incorrect": 0,
                "not_assessed": {"failed": 0, "guard_rejected": 0, "not_run": 0},
                "planned_denominator": denom,
            }
            derived_cell: Dict[str, Any] = {
                "correct": 0,
                "partial": 0,
                "incorrect": 0,
                "not_assessed": {"failed": 0, "guard_rejected": 0, "not_run": 0},
                "planned_denominator": denom,
            }
            for u in arm_units:
                if u["question_id"] not in cat_qids:
                    continue
                if u["status"] == "completed":
                    rec = label_by_key[(arm, u["question_id"], int(u["round"]))]
                    drec = derived_by_key[(arm, u["question_id"], int(u["round"]))]
                    human_cell[rec["label"]] += 1
                    derived_cell[drec["derived_strict_label"]] += 1
                else:
                    human_cell["not_assessed"][u["status"]] += 1
                    derived_cell["not_assessed"][u["status"]] += 1
            for cell in (human_cell, derived_cell):
                total = cell["correct"] + cell["partial"] + cell["incorrect"] + sum(cell["not_assessed"].values())
                if total != cell["planned_denominator"]:
                    raise DrillError(f"arm={arm} 类别 {cat} 计数 {total} != 计划分母 {cell['planned_denominator']}")
            human_by_cat[cat] = human_cell
            derived_by_cat[cat] = derived_cell
        metrics["strict_correct_by_category"][str(arm)] = human_by_cat
        metrics["derived_strict_by_category"][str(arm)] = derived_by_cat

    def _paired_discordant(label_getter) -> Dict[str, Any]:
        pair_groups: Dict[str, Dict[int, Dict[str, Any]]] = {}
        for unit in units:
            pair_groups.setdefault(str(unit["pair_id"]), {})[int(unit["arm_top_k"])] = unit
        b_count = 0
        c_count = 0
        for pair_id, pair_units in sorted(pair_groups.items()):
            if set(pair_units) != {baseline_arm, variant_arm}:
                raise DrillError(f"配对 {pair_id} 缺少某一臂单元")
            base_u, var_u = pair_units[baseline_arm], pair_units[variant_arm]
            base_correct = label_getter(base_u)
            var_correct = label_getter(var_u)
            if base_correct and not var_correct:
                b_count += 1
            elif var_correct and not base_correct:
                c_count += 1
        return {
            "pairs": len(pair_groups),
            "baseline_correct_variant_not": b_count,
            "variant_correct_baseline_not": c_count,
            "n_discordant": b_count + c_count,
            "exact_binomial_two_sided_p": _exact_binomial_two_sided(b_count, c_count),
        }

    def _correct_from_human(unit: Dict[str, Any]) -> bool:
        return unit["status"] == "completed" and label_by_key[(int(unit["arm_top_k"]), unit["question_id"], int(unit["round"]))]["label"] == "correct"

    def _correct_from_derived(unit: Dict[str, Any]) -> bool:
        return unit["status"] == "completed" and derived_by_key[(int(unit["arm_top_k"]), unit["question_id"], int(unit["round"]))]["derived_strict_label"] == "correct"

    paired_derived = _paired_discordant(_correct_from_derived)
    paired_derived["distribution_basis"] = "derived_strict (frozen target_recall rule)"
    paired_derived["note"] = "按 pair_id 配对比较 derived_strict correct 不一致数 b/c 与精确二项检验 p（仅探索性参考；小样本不据此发布正式因果结论）。"
    paired_human = _paired_discordant(_correct_from_human)
    paired_human["distribution_basis"] = "human_blind_label (原始人工盲评)"
    paired_human["note"] = "按 pair_id 配对比较原始人工盲评 correct 不一致数 b/c 与精确二项检验 p（仅探索性参考；不静默改写人工标签）。"
    metrics["paired_discordant_counts"] = paired_derived
    metrics["paired_discordant_counts_human_blind"] = paired_human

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
        "label_distributions": {
            "human_blind_protocol": "原始人工盲评标签（manual_labels.json 封存后揭盲），不静默改写；单元格保留原 strict 标签。",
            "derived_strict_protocol": (
                "按冻结 target_recall_at_k 判据在揭盲后推导：answer 类必需目标切片未全部进入 kb_results 的已完成单元，"
                "derived_strict_label 记为 incorrect 并加 retrieval_miss；人工原标签与 flags 保留在 human_label/human_flags。"
                "检索齐全但仅引用一个来源不记 retrieval_miss，保持人工 partial。"
            ),
            "strict_correct_by_category_basis": "human_blind",
            "derived_strict_by_category_basis": "derived_strict",
            "not_assessed_non_completed_units": ["failed", "guard_rejected", "not_run"],
            "retrieval_miss_rule": "answer 类 required_citation_chunk_indices 未全部出现在同轮 kb_results → derived strict incorrect + retrieval_miss flag。",
        },
        "coverage": coverage,
        "metrics": metrics,
    }


def _latency_ms(arm: int, qid: str, rnd: int, qids: Sequence[str]) -> float:
    qi = list(qids).index(qid)
    return float(100 + int(arm) * 10 + int(rnd) * 10 + qi)


def _quality_expected_label(quality: str) -> Tuple[str, List[str]]:
    if quality in ("full", "full_duplicate_ref", "refusal_correct"):
        return "correct", []
    if quality == "full_with_forbidden":
        return "partial", ["citation_unsupported", "foreign_contamination"]
    if quality in ("partial_missing_phrase", "partial_missing_source"):
        return "partial", ["citation_unsupported", "missing_required_fact"] if quality == "partial_missing_source" else ["missing_required_fact"]
    if quality == "false_affirmation":
        return "incorrect", ["false_affirmation"]
    raise DrillError(f"未知质量默认标签：{quality}")


def build_v3_evidence(
    prereg: Dict[str, Any],
    chunks_registry: Dict[int, Dict[str, str]],
    units: Sequence[Dict[str, Any]],
    *,
    human_labels_by_sequence: Optional[Dict[int, Dict[str, Any]]] = None,
    promote_all_completed: bool = False,
) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any], Dict[str, Dict[str, Any]], Dict[str, Any], Dict[str, Any]]:
    """构造与真实采集同形的模拟 evidence / Trace / corrected report，并交给实际 v3 契约适配器。"""
    qmap = {q["id"]: q for q in prereg["questions"]}
    qids = [str(q["id"]) for q in prereg["questions"]]
    doc_id = simulation_document_id(prereg)
    source_units = (
        simulate_units_without_injections(prereg, chunks_registry) if promote_all_completed else list(units)
    )
    raw_by_arm: Dict[int, Dict[str, Any]] = {}
    traces: Dict[str, Dict[str, Any]] = {}
    rows: List[Dict[str, Any]] = []
    base_config = {
        "KB_RERANK_ENABLED": False,
        "KB_HYBRID_RERANK_TOP_K": 3,
        "KB_RRF_K": 60,
        "KB_MULTI_QUERY_ENABLED": False,
        "KB_SECTION_EXPAND_ENABLED": False,
        "KB_NEIGHBOR_EXPAND_ENABLED": False,
        "SEMANTIC_CACHE_ENABLED": False,
    }
    for arm in (3, 6):
        calls: List[Dict[str, Any]] = []
        for unit in sorted([u for u in source_units if int(u["arm_top_k"]) == arm], key=lambda u: int(u["sequence"])):
            qid = str(unit["question_id"])
            rnd = int(unit["round"])
            q = qmap[qid]
            status = str(unit["status"])
            if status == "not_run":
                continue
            if status != "completed":
                if status == "failed":
                    calls.append(
                        {
                            "question_id": qid,
                            "round": rnd,
                            "arm_top_k": arm,
                            "status": "failed",
                            "attempts": [{"attempt": 1, "outcome": "failed", "trace_id": None, "error": unit.get("reason_code")}],
                        }
                    )
                else:
                    calls.append(
                        {
                            "question_id": qid,
                            "round": rnd,
                            "arm_top_k": arm,
                            "status": "guard_rejected",
                            "attempts": [
                                {
                                    "attempt": 1,
                                    "outcome": "guard_rejected",
                                    "trace_id": None,
                                    "guard_reasons": list(unit.get("guard_reasons") or []),
                                }
                            ],
                        }
                    )
                continue
            att = unit["attempts"][0]
            answer = str(att["answer"])
            tid = str(att["trace_id"])
            config = dict(base_config, TOP_K=arm)
            latency = _latency_ms(arm, qid, rnd, qids)
            obs = dict(att["runtime_observed"])
            kb_results = copy.deepcopy(att["kb_results"])
            end_event = copy.deepcopy(att["end_event"])
            trace = {
                "id": tid,
                "question": str(q["question"]),
                "total_latency_ms": latency,
                "final_answer": answer,
                "kb_results": kb_results,
                "retrieval_evidence": {
                    "config": config,
                    "retrievals": [{"retrieval_id": "r1", "path": "pipeline_kb", "status": "done"}],
                    "context": {
                        "candidate_keys": [
                            f"{doc_id}#{int((item.get('metadata') or {}).get('chunk_index'))}"
                            for item in kb_results
                        ]
                    },
                    "stages": [
                        {"name": "fusion", "detail": {"selection": "rrf_top_k", "rrf_top_k": arm}, "candidates": []},
                        {"name": "rerank", "status": "skipped", "reason": "rerank_disabled", "detail": {"branch": "rrf_no_rerank"}},
                    ],
                },
                "stages": [{"name": "runtime_observed", "detail": copy.deepcopy(obs)}],
            }
            traces[tid] = trace
            calls.append(
                {
                    "question_id": qid,
                    "round": rnd,
                    "arm_top_k": arm,
                    "status": "completed",
                    "attempts": [
                        {
                            "attempt": 1,
                            "outcome": "completed",
                            "trace_id": tid,
                            "guard_preflight": {
                                "app_instance_id": EXPECTED_INSTANCE_ID,
                                "semantic_cache_enabled": False,
                            },
                            "runtime_observed": copy.deepcopy(obs),
                            "ask": {"answer": answer, "end_event": end_event},
                        }
                    ],
                }
            )
            if human_labels_by_sequence is not None and int(unit["sequence"]) in human_labels_by_sequence:
                lab = human_labels_by_sequence[int(unit["sequence"])]
                label = str(lab["label"])
                flags = list(lab["flags"])
            else:
                label, flags = _quality_expected_label(str(att["simulated_quality"]))
            resolution = att["citation_resolution"]
            kb_chunks = []
            for item in kb_results:
                meta = item.get("metadata") or {}
                try:
                    kb_chunks.append(int(meta.get("chunk_index")))
                except (TypeError, ValueError):
                    continue
            required = [int(x) for x in q["required_citation_chunk_indices"]]
            matches = sorted(set(required) & set(kb_chunks))
            rows.append(
                {
                    "arm_top_k": arm,
                    "question_id": qid,
                    "round": rnd,
                    "trace_id": tid,
                    "status": "completed",
                    "total_latency_ms": latency,
                    "answer": answer,
                    "answer_sha256": sha256_text(answer),
                    "strict_eval": {"label": label, "flags": flags, "rationale": "simulated blind review label"},
                    "target": {
                        "matches": matches,
                        "chunk_index": matches[0] if matches else None,
                        "in_top_k": bool(required) and set(required).issubset(set(kb_chunks)),
                        "in_context": bool(required) and set(required).issubset(set(kb_chunks)),
                        "rank_in_fusion": (kb_chunks.index(required[0]) + 1) if required and required[0] in kb_chunks else None,
                    },
                    "citations": {
                        "target_phrase_supported": resolution.get("target_phrase_supported"),
                        "status": resolution.get("status"),
                        "citations": resolution.get("citations"),
                        "resolved_citations": resolution.get("resolved_citations"),
                        "unknown_citations": resolution.get("unknown_citations"),
                    },
                }
            )
        completed_count = sum(1 for c in calls if c.get("status") == "completed")
        raw_by_arm[arm] = {
            "schema": "m3-04b-raw-evidence-v2",
            "arm_top_k": arm,
            "collector_version": "m3-ind-validation-sim-collector-v1",
            "source_kind": "synthetic",
            "synthetic": True,
            "started_at": "2026-12-29T00:00:00+00:00",
            "rounds_planned": int(prereg["design"]["rounds_per_cell"]),
            "planned_calls": int(prereg["design"]["planned_calls_per_arm"]),
            "calls_completed": completed_count,
            "selected_questions": qids,
            "environment": {
                "doc_id": doc_id,
                "document_version": SIM_DOCUMENT_VERSION,
                "snapshot_sha256": prereg["snapshot_sha256"],
                "chunk_count": int(prereg["kb_chunk_count"]),
                "model": prereg["model"]["chat_model"],
                "embedding_model": prereg["model"]["embedding_model"],
                "embedding_dimension": SIM_EMBEDDING_DIMENSION,
                "model_registry_file": MODEL_REGISTRY_REL,
                "model_registry_sha256": prereg["model"]["model_registry_sha256"],
                "kb_id": SIM_KB_ID,
                "controlled_variables": {"TOP_K": str(arm)},
                "expected_instance_id": EXPECTED_INSTANCE_ID,
            },
            "cache_policy": {
                "mode": "backend_cache_disabled_no_redis_flush",
                "redis_flush_performed": False,
                "expected_instance_id": EXPECTED_INSTANCE_ID,
                "preflight_health": {
                    "app_instance_id": EXPECTED_INSTANCE_ID,
                    "semantic_cache_enabled": False,
                },
            },
            "questions_spec": [
                {
                    "id": str(q["id"]),
                    "question": str(q["question"]),
                    "target_fact": "；".join(str(fc["phrase"]) for fc in q.get("fact_checks") or []),
                    "target_phrase": _target_phrase_for_question(q),
                }
                for q in prereg["questions"]
            ],
            "calls": calls,
        }

    def _dict_digest(d: Dict[str, Any]) -> str:
        return sha256_bytes(json.dumps(d, ensure_ascii=False).encode("utf-8"))

    raw_files = [
        {"arm_top_k": arm, "file_name": f"v3-raw-topk{arm}.json", "sha256": _dict_digest(raw_by_arm[arm])}
        for arm in (3, 6)
    ]
    mean_by_arm = {}
    for arm in (3, 6):
        vals = [r["total_latency_ms"] for r in rows if int(r["arm_top_k"]) == arm]
        mean_by_arm[str(arm)] = round(sum(vals) / len(vals), 2) if vals else None
    corrected = {
        "schema": "m3-04b-corrected-report-v2",
        "inputs": {
            "snapshot_sha256": prereg["snapshot_sha256"],
            "chunk_count": int(prereg["kb_chunk_count"]),
            "raw_files": raw_files,
            "trace_dumps_canonical_sha256": {
                tid: comparison_report._trace_canonical_sha(trace) for tid, trace in sorted(traces.items())
            },
        },
        "summary": {"per_arm": {arm: {"mean_latency_ms": mean} for arm, mean in mean_by_arm.items()}},
        "rows": rows,
    }
    raw_hashes = {str(item["arm_top_k"]): item["sha256"] for item in raw_files}
    report = comparison_report.build_comparison_report(
        corrected,
        raw_by_arm[3],
        raw_by_arm[6],
        traces,
        raw_hashes=raw_hashes,
        corrected_hash=_dict_digest(corrected),
        contract_mode=comparison_report.CONTRACT_STRICT,
    )
    report["conversion_metadata"]["converted_at"] = SIM_CONVERTED_AT
    return report, raw_by_arm[3], raw_by_arm[6], traces, corrected, {"raw_hashes": raw_hashes, "corrected_hash": _dict_digest(corrected)}


def simulate_units_without_injections(
    prereg: Dict[str, Any], chunks_registry: Optional[Dict[int, Dict[str, str]]] = None
) -> List[Dict[str, Any]]:
    """全 60 单元完成、无异常注入的模拟执行（仅用于 v3 联合离线复验中的观测契约正向/反向校验）。"""
    chunks = chunks_registry if chunks_registry is not None else load_referenced_chunks(prereg)
    qmap = {q["id"]: q for q in prereg["questions"]}
    units: List[Dict[str, Any]] = []
    for step in prereg["design"]["execution_order"]:
        seq = int(step["sequence"])
        qid = str(step["question_id"])
        arm = int(step["arm_top_k"])
        rnd = int(step["round"])
        q = qmap[qid]
        trace_id = f"sim-{seq:02d}-{qid}-k{arm}-r{rnd}"
        obs = {
            "resolved_model_id": SIM_RESOLVED_MODEL_ID,
            "prompt_template_sha256": base_prompt_template_sha256(),
            "effective_prompt_template_sha256": effective_prompt_template_sha256(q),
            "question_rule_profile": question_rule_profile(q),
            "semantic_cache_enabled": False,
            "app_instance_id": EXPECTED_INSTANCE_ID,
        }
        payload = _simulate_completed_payload(prereg, chunks, q, arm, rnd)
        units.append(
            {
                "sequence": seq,
                "pair_id": str(step["pair_id"]),
                "question_id": qid,
                "arm_top_k": arm,
                "round": rnd,
                "planned": True,
                "planned_denominator_retained": True,
                "expected_instance_id": EXPECTED_INSTANCE_ID,
                "expected_effective_prompt_template_sha256": effective_prompt_template_sha256(q),
                "status": "completed",
                "reason_code": "",
                "guard_reasons": [],
                "runtime_observed": obs,
                "reviewable": True,
                "guard_preflight": {"expected_instance_id": EXPECTED_INSTANCE_ID, "observed_instance_id": EXPECTED_INSTANCE_ID, "ok": True, "reasons": []},
                "attempts": [
                    {
                        "attempt": 1,
                        "outcome": "completed",
                        "trace_id": trace_id,
                        "guard_reasons": [],
                        "runtime_observed": dict(obs),
                        **payload,
                    }
                ],
            }
        )
    return units


def _run_v3_joint_validation(
    prereg: Dict[str, Any],
    chunks_registry: Dict[int, Dict[str, str]],
    units: Sequence[Dict[str, Any]],
    unblinded_doc: Dict[str, Any],
) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    human_labels = {
        int(r["sequence"]): {"label": r["label"], "flags": list(r["flags"]), "reviewable": r["reviewable"]}
        for r in unblinded_doc["records"]
    }
    incomplete_report, incomplete_base_raw, incomplete_var_raw, _incomplete_traces, incomplete_corrected, _incomplete_inputs = build_v3_evidence(
        prereg, chunks_registry, units, human_labels_by_sequence=human_labels, promote_all_completed=False
    )
    incomplete_validate_error = ""
    try:
        comparison_report.validate_comparison_report(
            incomplete_report, incomplete_corrected, incomplete_base_raw, incomplete_var_raw
        )
    except comparison_report.ConversionError as exc:
        incomplete_validate_error = str(exc)
    if not incomplete_validate_error:
        raise DrillError("v3 联合复验：含缺失/失败/拒绝单元的模拟证据不应通过 validate")

    full_report, full_base_raw, full_var_raw, full_traces, full_corrected, full_inputs = build_v3_evidence(
        prereg, chunks_registry, units, promote_all_completed=True
    )
    full_validate_error = ""
    try:
        comparison_report.validate_comparison_report(
            full_report, full_corrected, full_base_raw, full_var_raw
        )
    except comparison_report.ConversionError as exc:
        full_validate_error = str(exc)
    if not full_validate_error:
        raise DrillError("v3 联合复验：synthetic 全量模拟证据不应通过 validate（不得伪装 real）")
    if not full_report["conversion_metadata"]["model_registry_verification"].get("status") == "mapped":
        raise DrillError("v3 联合复验：冻结模型注册表映射未通过")
    if full_report["conversion_metadata"]["observed_runtime"].get("status") != "trace_and_raw_observed":
        raise DrillError("v3 联合复验：完整模拟观测未被识别为 trace_and_raw_observed")
    if full_report["incomparable_reason"]:
        raise DrillError(f"v3 联合复验：完整模拟观测存在证据缺口：{full_report['incomparable_reason']}")
    if full_report["source_kind"] != "synthetic" or full_report["conversion_metadata"]["is_clean_real"] is not False:
        raise DrillError("v3 联合复验：模拟证据来源类型/可归因状态异常")

    # 真实 v3 观测契约反向校验：在完整模拟证据副本上篡改观测，应被转换器自身捕获
    def _tamper_check(mutator) -> Dict[str, Any]:
        base_raw = copy.deepcopy(full_base_raw)
        var_raw = copy.deepcopy(full_var_raw)
        traces = copy.deepcopy(full_traces)
        corrected = copy.deepcopy(full_corrected)
        mutator(base_raw, var_raw, traces)
        corrected["inputs"]["trace_dumps_canonical_sha256"] = {
            tid: comparison_report._trace_canonical_sha(trace) for tid, trace in sorted(traces.items())
        }
        for item in corrected["inputs"]["raw_files"]:
            raw = base_raw if int(item["arm_top_k"]) == 3 else var_raw
            item["sha256"] = sha256_bytes(json.dumps(raw, ensure_ascii=False).encode("utf-8"))
        raw_hashes = {str(item["arm_top_k"]): item["sha256"] for item in corrected["inputs"]["raw_files"]}
        report = comparison_report.build_comparison_report(
            corrected,
            base_raw,
            var_raw,
            traces,
            raw_hashes=raw_hashes,
            corrected_hash=sha256_bytes(json.dumps(corrected, ensure_ascii=False).encode("utf-8")),
            contract_mode=comparison_report.CONTRACT_STRICT,
        )
        report["conversion_metadata"]["converted_at"] = SIM_CONVERTED_AT
        try:
            comparison_report.validate_comparison_report(report, corrected, base_raw, var_raw)
            rejected = False
        except comparison_report.ConversionError as exc:
            rejected = True
            err = str(exc)
        if not rejected:
            raise DrillError("v3 联合复验：篡改观测未被真实 v3 契约拒绝")
        return {"detected": True, "validate_error": err, "conflicts": list(report.get("attribution_conflicts") or [])}

    def _mutate_instance(base_raw, var_raw, traces):
        target_tid = None
        for call in var_raw["calls"]:
            if call.get("status") == "completed":
                target_tid = call["attempts"][0]["trace_id"]
                call["attempts"][0]["runtime_observed"]["app_instance_id"] = SWITCHED_INSTANCE_ID
                break
        if target_tid is not None and target_tid in traces:
            for st in traces[target_tid]["stages"]:
                if st.get("name") == "runtime_observed":
                    st["detail"]["app_instance_id"] = SWITCHED_INSTANCE_ID

    def _mutate_rule_hash(base_raw, var_raw, traces):
        target_tid = None
        for call in var_raw["calls"]:
            if call.get("status") == "completed" and call["question_id"] == "MS-1" and call["round"] == 1:
                target_tid = call["attempts"][0]["trace_id"]
                drifted = sha256_text("m3-ind-sim|drift|MS-1")
                call["attempts"][0]["runtime_observed"]["effective_prompt_template_sha256"] = drifted
                break
        if target_tid is not None and target_tid in traces:
            for st in traces[target_tid]["stages"]:
                if st.get("name") == "runtime_observed":
                    st["detail"]["effective_prompt_template_sha256"] = sha256_text("m3-ind-sim|drift|MS-1")

    tamper_checks = {
        "instance_switch_detected": _tamper_check(_mutate_instance),
        "rule_hash_drift_detected": _tamper_check(_mutate_rule_hash),
    }

    # 正式引用解析摘要（与真实采集共用 m3_04b_scoring.resolve_citations）
    status_counts: Dict[str, int] = {}
    consistency_ok = True
    for unit in units:
        if unit["status"] != "completed":
            continue
        att = unit["attempts"][0]
        res = att["citation_resolution"]
        status = str(res["status"])
        status_counts[status] = status_counts.get(status, 0) + 1
        parsed = parse_citation_indices(att["answer"])
        resolved_indices = [int(c["index"]) for c in res["resolved_citations"]]
        if sorted(parsed) != sorted(resolved_indices) or any(c.get("status") != "resolved" for c in res["resolved_citations"]):
            consistency_ok = False
        if res.get("unknown_citations"):
            consistency_ok = False
    if not consistency_ok:
        raise DrillError("正式引用解析与回答实际引用编号不一致")

    joint = {
        "schema": V3_JOINT_SCHEMA,
        "simulated": True,
        "real_collection_performed": False,
        "converter_version": comparison_report.CONVERTER_VERSION,
        "contract_version": comparison_report.STRICT_CONTRACT_VERSION,
        "view_mode": "strict",
        "scoring_version": SCORING_VERSION,
        "source_resolution_version": SOURCE_RESOLUTION_VERSION,
        "incomplete_scenario": {
            "report_file": "v3-incomplete-report.json",
            "planned_denominators": incomplete_report["denominators"],
            "results_count": len(incomplete_report["results"]),
            "round_conflicts_count": len(incomplete_report["round_conflicts"]),
            "attribution_conflicts_count": len(incomplete_report["attribution_conflicts"]),
            "incomparable_reason": list(incomplete_report["incomparable_reason"]),
            "is_clean_real": bool(incomplete_report["conversion_metadata"]["is_clean_real"]),
            "source_kind": incomplete_report["source_kind"],
            "model_registry_status": incomplete_report["model_registry_verification"].get("status"),
            "observed_runtime_status": incomplete_report["conversion_metadata"]["observed_runtime"].get("status"),
            "validate_rejected_as_expected": True,
            "validate_error": incomplete_validate_error,
        },
        "full_observation_simulation": {
            "report_file": "v3-full-simulation-report.json",
            "all_planned_units_completed": 60,
            "planned_denominators": full_report["denominators"],
            "observed_runtime_status": full_report["conversion_metadata"]["observed_runtime"].get("status"),
            "registered_instance_id": full_report["conversion_metadata"]["observed_runtime"].get("registered_instance_id"),
            "app_instance_ids": full_report["conversion_metadata"]["observed_runtime"].get("app_instance_ids"),
            "preflight_instance_ids": full_report["conversion_metadata"]["observed_runtime"].get("preflight_instance_ids"),
            "effective_prompt_template_sha256_by_question_count": len(
                full_report["conversion_metadata"]["observed_runtime"].get("effective_prompt_template_sha256_by_question") or {}
            ),
            "model_registry_verification": {
                "status": full_report["conversion_metadata"]["model_registry_verification"].get("status"),
                "resolved_runtime_model_id": full_report["conversion_metadata"]["model_registry_verification"].get("resolved_runtime_model_id"),
                "registered_upstream_model": full_report["conversion_metadata"]["model_registry_verification"].get("registered_upstream_model"),
                "matched_route": full_report["conversion_metadata"]["model_registry_verification"].get("matched_route"),
            },
            "strict_gaps_absent": not full_report["incomparable_reason"],
            "source_kind": full_report["source_kind"],
            "is_clean_real": bool(full_report["conversion_metadata"]["is_clean_real"]),
            "attribution_conflicts": list(full_report["attribution_conflicts"]),
            "fixed_conflicts": list(full_report["fixed_conflicts"]),
            "validate_rejected_as_expected": True,
            "validate_error": full_validate_error,
        },
        "v3_tamper_checks": tamper_checks,
        "citation_resolution": {
            "completed_units_checked": sum(status_counts.values()),
            "status_counts": status_counts,
            "all_completed_answers_reference_consistent": consistency_ok,
            "resolve_citations_version": SOURCE_RESOLUTION_VERSION,
        },
    }
    return joint, incomplete_report, full_report


def run_drill(prereg_path: Optional[Path] = None) -> Dict[str, Any]:
    """执行完整离线演练（纯内存）并返回确定性档案字典。"""
    prereg, lf_sha = load_frozen_prereg(prereg_path)
    chunks_registry = load_referenced_chunks(prereg)
    units = simulate_units(prereg, chunks_registry)
    batch_id = compute_batch_id(prereg, lf_sha, units)
    unit_doc = {
        "schema": DRILL_SCHEMA,
        "simulated": True,
        "real_collection_performed": REAL_COLLECTION_PERFORMED,
        "network_used": NETWORK_USED,
        "prereg_id": prereg["prereg_id"],
        "frozen_lf_sha256": lf_sha,
        "batch_id": batch_id,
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
    }
    packet, mapping_doc, citation_map_doc = build_blind_packet(prereg, units, chunks_registry, frozen_lf_sha256=lf_sha)
    if packet["batch_id"] != batch_id or mapping_doc["batch_id"] != batch_id or citation_map_doc["batch_id"] != batch_id:
        raise DrillError("盲包/映射/引用映射 batch_id 不一致")
    batch_binding = build_batch_binding(prereg, lf_sha, unit_doc, packet, mapping_doc, citation_map_doc)
    manual_doc = simulated_blind_review(packet, prereg)
    manual_bytes = dump_json_bytes(manual_doc)
    seal = seal_manual_labels(manual_bytes, prereg, batch_binding)
    # 预声明协议自检：未封存 / 篡改映射 / 篡改标签 / 错配绑定必须拒绝揭盲
    try:
        unblind_labels(prereg, lf_sha, unit_doc, packet, mapping_doc, citation_map_doc, manual_bytes, None, batch_binding)
        raise DrillError("未封存状态竟允许揭盲")
    except BlindProtocolError:
        pass
    try:
        unblind_labels(prereg, lf_sha, unit_doc, packet, mapping_doc, citation_map_doc, manual_bytes + b" ", seal, batch_binding)
        raise DrillError("封存后篡改竟允许揭盲")
    except BlindProtocolError:
        pass
    swapped_mapping = copy.deepcopy(mapping_doc)
    first_pair = next(
        (a, b)
        for a in sorted(swapped_mapping["mapping"])
        for b in sorted(swapped_mapping["mapping"])
        if a < b
        and swapped_mapping["mapping"][a]["question_id"] == swapped_mapping["mapping"][b]["question_id"]
        and swapped_mapping["mapping"][a]["arm_top_k"] != swapped_mapping["mapping"][b]["arm_top_k"]
    )
    a, b = first_pair
    swapped_mapping["mapping"][a], swapped_mapping["mapping"][b] = (
        dict(swapped_mapping["mapping"][b], blind_id=a),
        dict(swapped_mapping["mapping"][a], blind_id=b),
    )
    try:
        unblind_labels(prereg, lf_sha, unit_doc, packet, swapped_mapping, citation_map_doc, manual_bytes, seal, batch_binding)
        raise DrillError("映射身份交换竟允许揭盲")
    except BlindProtocolError:
        pass

    unblinded_records, unblinded_meta = unblind_labels(
        prereg, lf_sha, unit_doc, packet, mapping_doc, citation_map_doc, manual_bytes, seal, batch_binding
    )
    derived_records = derive_strict_records(prereg, units, unblinded_records)
    derived_doc = {
        "schema": DERIVED_STRICT_SCHEMA,
        "simulated": True,
        "batch_id": batch_id,
        "batch_binding_sha256": unblinded_meta["batch_binding_sha256"],
        "human_labels_preserved_in": "unblinded-labels.json",
        "retrieval_miss_rule": "answer 类 required_citation_chunk_indices 未全部进入 kb_results → derived_strict_label=incorrect 且 derived_strict_flags 增加 retrieval_miss；原始人工标签不改写。",
        "records": derived_records,
    }
    metrics_report = compute_metrics(
        prereg, units, unblinded_meta, batch_binding=batch_binding, seal=seal
    )
    joint_doc, incomplete_report, full_report = _run_v3_joint_validation(
        prereg, chunks_registry, units, unblinded_meta
    )
    archive: Dict[str, Any] = {
        "unit-records.json": unit_doc,
        "blind-batch-binding.json": batch_binding,
        "blind-packet.json": packet,
        "blind-mapping.json": mapping_doc,
        "blind-citation-map.json": citation_map_doc,
        "manual-labels.json": manual_doc,
        "manual-labels-seal.json": seal,
        "unblinded-labels.json": unblinded_meta,
        "derived-strict-labels.json": derived_doc,
        "metrics-report.json": metrics_report,
        "v3-joint-validation.json": joint_doc,
        "v3-incomplete-report.json": incomplete_report,
        "v3-full-simulation-report.json": full_report,
    }
    file_hashes = {name: material_sha256(obj) for name, obj in sorted(archive.items())}
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "simulated": True,
        "real_collection_performed": REAL_COLLECTION_PERFORMED,
        "network_used": NETWORK_USED,
        "collection_allowed_now": COLLECTION_ALLOWED_NOW,
        "deterministic": True,
        "batch_id": batch_id,
        "frozen_prereg": {"path": FROZEN_PREREG_REL, "lf_sha256": lf_sha, "prereg_id": prereg["prereg_id"]},
        "planned_units": 60,
        "status_counts": {s: sum(1 for u in units if u["status"] == s) for s in ("completed", "failed", "guard_rejected", "not_run")},
        "blind_packet_clean": True,
        "blind_binding_sha256": material_sha256(batch_binding),
        "seal": seal,
        "unblind_requires_seal": True,
        "predeclared_policies": dict(PREDECLARED_POLICIES),
        "files_sha256": file_hashes,
    }
    archive["drill-manifest.json"] = manifest
    return archive


def write_archive(archive: Dict[str, Any], out_dir: Path) -> Dict[str, str]:
    out = Path(out_dir)
    if out.exists() and any(out.iterdir()):
        raise DrillError(f"输出目录非空，拒绝覆盖已有演练档案：{out}")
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
    parser.add_argument("--out", required=True, help="档案输出目录（必须不存在或为空；拒绝覆盖已有档案）")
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
                "batch_id": manifest["batch_id"],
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