"""M3-04b 真实实验报告 → VIS-7C 单变量对照报告适配器（转换器 m3-04b-comparison-v3）。

v2（review-bcb6e37 A1）：严格绑定原始计划分母、原始 calls、唯一 Trace ID、回答/耗时/问题文本、
输入文件与 Trace canonical 哈希、来源类型与模型注册表哈希；声明环境与实际观测分离，缺独立
证据标 unknown。

v3（review-ea42911 A1b）：新批次改用版本化严格契约 `m3-04b-strict-observation-contract-v3`：
- 逐单元要求 raw attempt 与 Trace runtime_observed 两侧都带完整 64 位小写十六进制
  `effective_prompt_template_sha256`，空串/缺字段/格式非法一律记为证据缺口（可看不可归因），
  两侧不一致为冲突（拒绝）；
- 逐单元核验登记实验实例 `environment.expected_instance_id`、`cache_policy.expected_instance_id`、
  `cache_policy.preflight_health`、每轮 `attempts[].guard_preflight` 与 Trace 实际观测的
  `app_instance_id` 一致（缺失→不可归因；不一致/缓存未关→冲突拒绝）；
- 按 `environment.model_registry_sha256` 核验冻结模型注册表内容，把 Trace 实际观测的
  `resolved_model_id`（应用内 ID，如 `qwen35-4b`）经注册表 `models[].model` 解析为上游模型名
  （如 `qwen3.5-4b`）与 `environment.model` 比较，并解析 `routes.answer` / `routes.answer_direct`
  的实际主路由；不能解析、只做字面字符串比较或路由不符均不得归因；
- 旧 A3 证据（早于生效模板哈希等字段采集）仅通过显式历史查看模式 `contract_mode="history_view"`
  保留：输出 `view_mode="historical_view"`，强制 `is_clean_real=false` 并在 `incomparable_reason`
  写明仅允许历史查看、禁止真实归因。

输入：
- `corrected-report.json`：`reevaluate_m3_04b.py` 输出的评分口径 v2 报告（含 30 轮
  strict 复核、目标切片、引用解析与耗时）；
- 两份原始 evidence JSON（baseline / variant）：用于取问题集、运行环境与输入哈希；
- Trace 转储目录：用于取每轮**实际生效配置**（`retrieval_evidence.config`）、
  检索/重排路径与文档 ID，交叉核对而非手填。

输出符合 `frontend/src/utils/comparisonReport.ts` 的 `schema_version: 1` 结构化对照契约：
- 单变量：`effective_switches` 由 30 份 Trace 的实际 config 推导；缺失/臂内不一致的
  配置项不猜测（记入冲突并阻止归因）；
- 结果：`strict_label == correct => hit`，`partial/incorrect => miss`（partial 不记为 hit，
  详情写在 evidence）；逐题逐轮对齐；
- 固定证据：dataset（问题集哈希）、model、index（doc_id/version/snapshot）均取自已记录的
  运行环境与 Trace，并写入两侧 `actual_fixed_evidence`；
- 分母/耗时：从逐轮记录计算，输出后由 `validate_comparison_report` 与原始报告逐项核对。

脚本只读输入，默认拒绝覆盖已有输出文件；不修改原始证据/报告。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
from m3_04b_scoring import SCORING_VERSION  # noqa: E402

CONVERTER_VERSION = "m3-04b-comparison-v3"
REPORT_SCHEMA_VERSION = 1
CORRECTED_REPORT_SCHEMA = "m3-04b-corrected-report-v2"
OUTCOME_MAPPING_NOTE = "strict_label == correct => hit；partial/incorrect => miss（partial 单独写入 evidence，不按 hit 计）"

# A1b（review-ea42911）：版本化严格观测契约；旧 A3 历史查看必须显式选择 history_view
STRICT_CONTRACT_VERSION = "m3-04b-strict-observation-contract-v3"
HISTORY_VIEW_CONTRACT_VERSION = "m3-04b-history-view-v2"
CONTRACT_STRICT = "strict"
CONTRACT_HISTORY_VIEW = "history_view"
CONTRACT_MODES = (CONTRACT_STRICT, CONTRACT_HISTORY_VIEW)
REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MODEL_REGISTRY_PATH = REPO_ROOT / "backend" / "configs" / "model_registry.dev-lmstudio.json"
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_ANSWER_ROUTE_NAMES = ("answer", "answer_direct")


class ConversionError(ValueError):
    pass


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha_text(text: str) -> str:
    return _sha_bytes(text.encode("utf-8"))


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _switch_map(config: Dict[str, Any]) -> Dict[str, Any]:
    return {str(k).lower(): v for k, v in config.items()}


def _trace_config(trace: Dict[str, Any]) -> Dict[str, Any]:
    ev = trace.get("retrieval_evidence") or {}
    cfg = ev.get("config")
    if not isinstance(cfg, dict) or not cfg:
        raise ConversionError(f"trace {trace.get('id')} 缺少 retrieval_evidence.config")
    return _switch_map(cfg)


def _trace_path_flags(trace: Dict[str, Any]) -> Dict[str, Any]:
    ev = trace.get("retrieval_evidence") or {}
    stages = {s.get("name"): s for s in ev.get("stages") or []}
    fusion = stages.get("fusion") or {}
    rerank = stages.get("rerank") or {}
    fd = fusion.get("detail") or {}
    rd = rerank.get("detail") or {}
    retrievals = ev.get("retrievals") or []
    return {
        "fusion_selection": fd.get("selection"),
        "rrf_top_k": fd.get("rrf_top_k"),
        "rerank_status": rerank.get("status"),
        "rerank_reason": rerank.get("reason"),
        "rerank_branch": rd.get("branch"),
        "semantic_cache_hit": not retrievals,
        "retrieval_present": bool(retrievals),
    }


def _derive_effective_switches(
    side_rows: Sequence[tuple[str, Dict[str, Any]]],
    side_label: str,
    conflicts: List[str],
) -> Dict[str, Any]:
    """从一侧全部 Trace 推导该侧生效开关；缺失/臂内不一致不猜测。"""
    per_key: Dict[str, List[Any]] = defaultdict(list)
    missing_keys: List[str] = []
    for trace_id, cfg in side_rows:
        if not cfg:
            conflicts.append(f"{side_label} trace {trace_id} 缺少实际生效配置")
            continue
        for key in cfg:
            per_key[key].append(cfg[key])
    all_keys = sorted(per_key)
    if not all_keys:
        return {}
    result: Dict[str, Any] = {}
    for key in all_keys:
        values = per_key[key]
        if len(values) != len(side_rows):
            missing_keys.append(key)
            continue
        distinct = {_canonical(v) for v in values}
        if len(distinct) > 1:
            conflicts.append(f"{side_label} 配置项 {key} 在臂内不一致：{sorted(distinct)}")
            continue
        val = values[0]
        if val is None:
            conflicts.append(f"{side_label} 配置项 {key} 值为空（未知）")
            continue
        result[key] = val
    if missing_keys:
        conflicts.append(f"{side_label} 部分 trace 缺少配置项：{missing_keys}")
    return result


def _trace_canonical_sha(trace: Dict[str, Any]) -> str:
    return _sha_bytes(json.dumps(trace, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def _raw_json_digest(raw: Dict[str, Any]) -> str:
    return _sha_bytes(json.dumps(raw, ensure_ascii=False).encode("utf-8"))


def _raw_source_kind(raw: Dict[str, Any]) -> str:
    if raw.get("synthetic") is True:
        return "synthetic"
    sk = raw.get("source_kind")
    if sk is None or sk == "":
        return "real"
    return str(sk).strip().lower() or "unknown"


def _declared_raw_sha_by_arm(corrected: Dict[str, Any]) -> Dict[int, str]:
    result: Dict[int, str] = {}
    for item in (corrected.get("inputs", {}) or {}).get("raw_files") or []:
        if not isinstance(item, dict) or item.get("arm_top_k") is None:
            continue
        arm = int(item["arm_top_k"])
        sha = str(item.get("sha256") or "")
        if arm in result and result[arm] != sha:
            raise ConversionError(f"更正报告 inputs.raw_files 中 arm={arm} 的 sha256 重复且冲突")
        result[arm] = sha
    return result


def _runtime_observation_from_trace(trace: Dict[str, Any]) -> Dict[str, Any]:
    obs: Dict[str, Any] = {}
    for st in trace.get("stages") or []:
        if isinstance(st, dict) and st.get("name") == "runtime_observed" and isinstance(st.get("detail"), dict):
            obs = st["detail"]
    return obs


def _side_fixed(env: Dict[str, Any], q_sha: str) -> Dict[str, Any]:
    doc_id = env.get("doc_id")
    version = int(env.get("document_version") or 1)
    return {
        "dataset": {"id": "m3-04b-question-set", "version": q_sha[:16]},
        "model": env.get("model"),
        "embedding_model": env.get("embedding_model"),
        "index": {
            "id": doc_id,
            "version": f"{doc_id}@v{version}",
            "chunk_count": int(env.get("chunk_count") or 0),
            "snapshot_sha256": env.get("snapshot_sha256"),
        },
        "other": {
            "embedding_dimension": env.get("embedding_dimension"),
            "model_registry_sha256": env.get("model_registry_sha256"),
            "document_version": version,
            "snapshot_sha256": env.get("snapshot_sha256"),
        },
    }


def _is_full_hex64(value: Any) -> bool:
    """严格要求 64 位小写十六进制摘要（sha256().hexdigest() 形式）。"""
    return isinstance(value, str) and bool(_HEX64_RE.match(value))


def _resolve_frozen_registry_source(model_registry: Any, env: Dict[str, Any]) -> tuple[Optional[bytes], str, str]:
    """定位冻结模型注册表字节内容：显式参数 > evidence.environment.model_registry_file > 仓库默认配置。"""
    if model_registry is not None:
        if isinstance(model_registry, (bytes, bytearray)):
            return bytes(model_registry), "argument:bytes", ""
        if isinstance(model_registry, dict):
            return _canonical(model_registry).encode("utf-8"), "argument:dict", ""
        if isinstance(model_registry, str):
            p = Path(model_registry)
            try:
                if p.is_file():
                    return p.read_bytes(), f"argument:path:{p}", ""
            except OSError:
                pass
            return model_registry.encode("utf-8"), "argument:text", ""
        return None, "argument:unsupported", f"model_registry 参数类型不支持：{type(model_registry).__name__}"
    candidates: List[Path] = []
    env_file = env.get("model_registry_file")
    if isinstance(env_file, str) and env_file.strip():
        p = Path(env_file)
        candidates.append(p if p.is_absolute() else REPO_ROOT / p)
    candidates.append(DEFAULT_MODEL_REGISTRY_PATH)
    for p in candidates:
        try:
            if p.is_file():
                return p.read_bytes(), f"path:{p}", ""
        except OSError:
            continue
    return None, "path:none", f"未找到冻结模型注册表文件（尝试：{[str(c) for c in candidates]}）"


def _load_frozen_registry(model_registry: Any, env: Dict[str, Any]) -> tuple[Optional[Dict[str, Any]], str, str]:
    """加载冻结注册表并校验字节 SHA256 等于 environment.model_registry_sha256。

    返回 (registry, status, detail)，status ∈ {"ok", "missing", "conflict"}：
    - missing：没有可读取的注册表内容（证据缺口，可看不可归因）；
    - conflict：注册表内容与登记哈希不符或结构非法（冲突，拒绝）。
    """
    raw_bytes, source, problem = _resolve_frozen_registry_source(model_registry, env)
    if raw_bytes is None:
        return None, "missing", problem or f"未找到冻结模型注册表（{source}）"
    digest = _sha_bytes(raw_bytes)
    declared = env.get("model_registry_sha256")
    if not isinstance(declared, str) or not declared.strip():
        return None, "missing", "environment.model_registry_sha256 缺失"
    if digest != declared.strip():
        return None, "conflict", f"冻结注册表字节 SHA256={digest} 与登记 model_registry_sha256={declared.strip()} 不一致（来源 {source}）"
    try:
        registry = json.loads(raw_bytes.decode("utf-8-sig"))
    except Exception as exc:  # noqa: BLE001
        return None, "conflict", f"冻结模型注册表不是合法 JSON：{type(exc).__name__}: {exc}"
    if not isinstance(registry, dict) or not isinstance(registry.get("models"), list) or not isinstance(registry.get("routes"), dict):
        return None, "conflict", "冻结模型注册表缺少 models 列表或 routes 对象"
    return registry, "ok", f"source={source}; sha256={digest}"


def _route_primary(routes: Dict[str, Any], route_name: str) -> Optional[str]:
    route = routes.get(route_name)
    if isinstance(route, dict):
        primary = route.get("primary")
        if isinstance(primary, str) and primary.strip():
            return primary.strip()
    return None


def build_comparison_report(
    corrected: Dict[str, Any],
    baseline_raw: Dict[str, Any],
    variant_raw: Dict[str, Any],
    traces: Dict[str, Dict[str, Any]],
    *,
    raw_hashes: Optional[Dict[str, str]] = None,
    corrected_hash: Optional[str] = None,
    contract_mode: str = CONTRACT_STRICT,
    model_registry: Any = None,
) -> Dict[str, Any]:
    if contract_mode not in CONTRACT_MODES:
        raise ConversionError(f"不支持的契约模式：{contract_mode!r}（允许值：{CONTRACT_MODES}）")
    strict_contract = contract_mode == CONTRACT_STRICT
    contract_version = STRICT_CONTRACT_VERSION if strict_contract else HISTORY_VIEW_CONTRACT_VERSION
    view_mode = "strict" if strict_contract else "historical_view"
    if corrected.get("schema") != CORRECTED_REPORT_SCHEMA:
        raise ConversionError(f"不支持的更正报告 schema：{corrected.get('schema')!r}")
    rows: List[Dict[str, Any]] = corrected.get("rows") or []
    if not rows:
        raise ConversionError("更正报告没有 rows")

    raw_by_arm: Dict[int, Dict[str, Any]] = {}
    for label, raw in (("baseline_raw", baseline_raw), ("variant_raw", variant_raw)):
        if not isinstance(raw, dict) or raw.get("arm_top_k") is None:
            raise ConversionError(f"{label} 不是合法 evidence 或缺少 arm_top_k")
        raw_by_arm[int(raw["arm_top_k"])] = raw
    if len(raw_by_arm) != 2:
        raise ConversionError("基线/对照两份原始 evidence 的 arm_top_k 相同，无法形成单变量对照")
    arms = sorted(raw_by_arm)
    baseline_arm, variant_arm = arms[0], arms[1]
    base_raw, var_raw = raw_by_arm[baseline_arm], raw_by_arm[variant_arm]
    base_env = base_raw.get("environment") or {}
    var_env = var_raw.get("environment") or {}

    config_conflicts: List[str] = []
    attribution_conflicts: List[str] = []
    round_conflicts: List[str] = []
    fixed_conflicts: List[str] = []
    question_conflicts: List[str] = []

    # 1. 来源类型：synthetic/回放/混合一律拒绝伪装 real
    base_sk, var_sk = _raw_source_kind(base_raw), _raw_source_kind(var_raw)
    if base_sk != "real" or var_sk != "real":
        attribution_conflicts.append(
            f"原始来源非真实采集：baseline={base_sk!r} variant={var_sk!r}（禁止合成/回放源参与真实归因）"
        )
    combined_sk = "real" if (base_sk == "real" and var_sk == "real") else (
        "mixed" if base_sk == "real" or var_sk == "real" else base_sk
    )

    # 1b. 若 evidence 带有采集器聚合的实际观测环境（新采集器），校验其与臂身份自洽
    for label, raw, arm in (("baseline", base_raw, baseline_arm), ("variant", var_raw, variant_arm)):
        obs_env = raw.get("observed_environment")
        if isinstance(obs_env, dict):
            tk_vals = obs_env.get("top_k_values")
            if isinstance(tk_vals, list) and tk_vals and tk_vals != [int(arm)]:
                config_conflicts.append(f"{label} 观测到的 TOP_K={tk_vals} 与臂 {arm} 不一致")
            cache_vals = obs_env.get("semantic_cache_enabled_values")
            if isinstance(cache_vals, list) and True in cache_vals:
                attribution_conflicts.append(f"{label} 实际观测到 semantic_cache_enabled=True，不符合关闭缓存实验")

    # 2. 原始固定环境一致性（含模型注册表哈希、维度、KB 身份）
    if not base_env.get("doc_id") or not base_env.get("snapshot_sha256"):
        raise ConversionError("原始 evidence 缺少 doc_id/snapshot_sha256")
    fixed_env_fields = (
        "doc_id", "document_version", "snapshot_sha256", "chunk_count",
        "model", "embedding_model", "embedding_dimension", "kb_id", "model_registry_sha256",
    )
    for field in fixed_env_fields:
        bv, vv = base_env.get(field), var_env.get(field)
        if not bv or not vv or bv != vv:
            fixed_conflicts.append(f"两侧固定环境 {field} 缺失或不一致：{bv!r} vs {vv!r}")
            config_conflicts.append(f"固定环境 {field} 冲突：{bv!r} vs {vv!r}")
    # 模型注册表哈希硬冲突直接拒绝构造真实报告
    if base_env.get("model_registry_sha256") != var_env.get("model_registry_sha256") or not base_env.get("model_registry_sha256"):
        raise ConversionError("两侧 model_registry_sha256 缺失或不一致，拒绝生成真实归因报告")
    for field in ("doc_id", "document_version", "snapshot_sha256", "model"):
        if base_env.get(field) != var_env.get(field) or not base_env.get(field):
            raise ConversionError(f"两侧运行固定项 {field} 不一致：{base_env.get(field)!r} vs {var_env.get(field)!r}")

    questions_spec = base_raw.get("questions_spec") or []
    if not questions_spec or questions_spec != (var_raw.get("questions_spec") or []):
        raise ConversionError("两份 evidence 的 questions_spec 缺失或不一致")
    question_ids = [str(q.get("id")) for q in questions_spec]
    if any(not q or q == "None" for q in question_ids) or len(set(question_ids)) != len(question_ids):
        raise ConversionError("questions_spec 的 id 为空或重复")
    question_by_id = {str(q.get("id")): q for q in questions_spec}

    # 3. 原始计划分母只取 raw rounds_planned/planned_calls，绝不按剩余 rows 最大轮号推断
    b_rounds, v_rounds = base_raw.get("rounds_planned"), var_raw.get("rounds_planned")
    if not isinstance(b_rounds, int) or isinstance(b_rounds, bool) or b_rounds < 1 or b_rounds != v_rounds:
        raise ConversionError(f"两侧 rounds_planned 缺失或不一致：{b_rounds!r} vs {v_rounds!r}")
    rounds_planned = int(b_rounds)
    planned_total = len(question_ids) * rounds_planned
    for label, raw in (("baseline", base_raw), ("variant", var_raw)):
        if raw.get("planned_calls") is not None and int(raw.get("planned_calls")) != planned_total:
            raise ConversionError(f"{label} planned_calls={raw.get('planned_calls')} 与计划 {planned_total} 不符")
        sel_q = raw.get("selected_questions")
        if sel_q is not None and list(sel_q) != question_ids:
            question_conflicts.append(f"{label} selected_questions 与 questions_spec 不一致")

    planned_keys = {(arm, q, r) for arm in arms for q in question_ids for r in range(1, rounds_planned + 1)}
    row_by_key: Dict[tuple, Dict[str, Any]] = {}
    for r in rows:
        if not isinstance(r, dict) or r.get("arm_top_k") is None or r.get("round") is None:
            raise ConversionError("更正报告 row 缺少 arm_top_k/round")
        key = (int(r["arm_top_k"]), str(r.get("question_id")), int(r["round"]))
        if key in row_by_key:
            raise ConversionError(f"更正报告存在重复轮次：{key}")
        row_by_key[key] = r
    extra_rows = sorted(set(row_by_key) - planned_keys)
    if extra_rows:
        raise ConversionError(f"更正报告包含计划外单元：{extra_rows}")

    # 4. 原始 calls 逐一绑定（question_id, round）→ trace_id / answer，与报告行核对
    raw_calls_by_arm: Dict[int, Dict[tuple, Dict[str, Any]]] = {baseline_arm: {}, variant_arm: {}}
    for arm in arms:
        raw = raw_by_arm[arm]
        raw_label = "baseline" if arm == baseline_arm else "variant"
        calls = raw.get("calls")
        if not isinstance(calls, list):
            raise ConversionError(f"{raw_label} 原始 evidence 缺少 calls 数组")
        if raw.get("calls_completed") is not None and int(raw.get("calls_completed")) != sum(
            1 for c in calls if isinstance(c, dict) and c.get("status") == "completed"
        ):
            round_conflicts.append(f"{raw_label} calls_completed 声明与实际 completed 调用数不一致")
        for c in calls:
            if not isinstance(c, dict) or c.get("round") is None:
                raise ConversionError(f"{raw_label} calls 含非法记录")
            key = (str(c.get("question_id")), int(c["round"]))
            if key in raw_calls_by_arm[arm]:
                raise ConversionError(f"{raw_label} 原始 calls 存在重复单元 {key}")
            raw_calls_by_arm[arm][key] = c

    # 输入哈希核对：调用方传入哈希必须等于传入字典 JSON 摘要或更正报告声明的文件 sha256
    declared_sha = _declared_raw_sha_by_arm(corrected)
    verified_hashes: Dict[int, str] = {}
    for arm, raw in ((baseline_arm, base_raw), (variant_arm, var_raw)):
        dict_digest = _raw_json_digest(raw)
        given = (raw_hashes or {}).get(str(arm))
        if given is not None:
            if given != dict_digest and given != declared_sha.get(arm):
                raise ConversionError(f"arm={arm} raw_hashes 与传入原始内容/报告声明哈希均不一致")
            verified_hashes[arm] = given
        else:
            verified_hashes[arm] = declared_sha.get(arm) or dict_digest
        declared = declared_sha.get(arm)
        if not declared:
            attribution_conflicts.append(f"arm={arm} 更正报告缺少声明的原始文件 sha256（缺独立输入哈希证据）")
        # 若传入的是文件字节 sha（与声明一致）或 dict 摘要均可；另检查 dict 摘要一致防 hash 张冠李戴

    if (corrected.get("inputs", {}) or {}).get("snapshot_sha256") != base_env.get("snapshot_sha256"):
        fixed_conflicts.append("更正报告 snapshot_sha256 与原始 evidence 不一致")
    trace_meta = (corrected.get("inputs", {}) or {}).get("trace_dumps_canonical_sha256")
    if not isinstance(trace_meta, dict) or not trace_meta:
        attribution_conflicts.append("更正报告缺少 trace_dumps_canonical_sha256（缺独立 Trace 哈希证据）")

    # 全局 Trace ID 唯一性（防止两题/两轮复用同一 Trace）
    row_trace_ids = [str(r.get("trace_id")) for r in rows if r.get("trace_id")]
    if len(row_trace_ids) != len(set(row_trace_ids)):
        raise ConversionError("更正报告中存在被复用的 Trace ID（不同单元共用同一 Trace）")

    # 5. 逐计划单元绑定 corrected row ↔ raw call ↔ Trace 三方身份、回答、耗时、题目
    trace_by_row: Dict[tuple, Optional[Dict[str, Any]]] = {}
    side_traces: Dict[int, List[tuple[str, Dict[str, Any]]]] = {baseline_arm: [], variant_arm: []}
    seen_actual_trace_ids = set()
    for key in sorted(planned_keys):
        arm, qid, rnd = key
        row = row_by_key.get(key)
        rc = raw_calls_by_arm[arm].get((qid, rnd))
        side_name = "baseline" if arm == baseline_arm else "variant"
        unit_label = f"{side_name}(arm={arm}) {qid} r{rnd}"
        if row is None or rc is None:
            msg = f"{unit_label} 计划内单元缺失（row={'有' if row else '缺'}, raw_call={'有' if rc else '缺'}），保留原分母"
            round_conflicts.append(msg)
            attribution_conflicts.append(msg)
            trace_by_row[key] = None
            continue
        attempts = rc.get("attempts") or []
        raw_tid = attempts[0].get("trace_id") if attempts and isinstance(attempts[0], dict) else None
        raw_answer = (attempts[0].get("ask") or {}).get("answer") if attempts and isinstance(attempts[0], dict) else None
        tid = row.get("trace_id")
        if rc.get("status") != "completed" or not raw_tid:
            round_conflicts.append(f"{unit_label} 原始调用未完成或无 Trace ID")
            attribution_conflicts.append(f"{unit_label} 原始调用状态={rc.get('status')!r}")
        if not tid or tid != raw_tid:
            raise ConversionError(f"{unit_label} 更正报告 trace_id={tid!r} 与原始调用 trace_id={raw_tid!r} 不一致")
        if tid in seen_actual_trace_ids:
            raise ConversionError(f"{unit_label} Trace ID {tid} 重复绑定")
        seen_actual_trace_ids.add(tid)
        t = traces.get(str(tid))
        if t is None:
            raise ConversionError(f"缺少 Trace 转储：{tid}")
        if t.get("id") and t.get("id") != tid:
            raise ConversionError(f"Trace id 不匹配：{tid} vs {t.get('id')}")
        answer = row.get("answer")
        if raw_answer is not None and answer != raw_answer:
            raise ConversionError(f"{unit_label} 报告回答与原始 evidence 回答不一致")
        if t.get("final_answer") != answer:
            raise ConversionError(f"{unit_label} Trace final_answer 与报告回答不一致")
        if row.get("answer_sha256") and _sha_text(str(answer)) != row.get("answer_sha256"):
            raise ConversionError(f"{unit_label} 报告 answer_sha256 与 answer 正文不符")
        if t.get("total_latency_ms") != row.get("total_latency_ms"):
            raise ConversionError(f"{unit_label} Trace 耗时与更正报告不一致")
        expected_question = str(question_by_id[qid].get("question") or "")
        if t.get("question") != expected_question:
            raise ConversionError(f"{unit_label} Trace 问题文本与计划题目不符：{t.get('question')!r} vs {expected_question!r}")
        if isinstance(trace_meta, dict) and trace_meta:
            expected_th = trace_meta.get(str(tid))
            if expected_th != _trace_canonical_sha(t):
                raise ConversionError(f"{unit_label} Trace {tid} canonical 哈希与更正报告记录不符")
        trace_by_row[key] = t
        side_traces[arm].append((str(tid), _trace_config(t)))

    # 若原始证据集与报告引用的 Trace 集合不一致（如混入其他批次 Trace），拒绝
    if isinstance(trace_meta, dict) and trace_meta and len(row_by_key) == len(planned_keys):
        row_tid_set = {str(r.get("trace_id")) for r in row_by_key.values()}
        extra_trace_dumps = set(trace_meta.keys()) - row_tid_set
        if extra_trace_dumps:
            raise ConversionError(f"更正报告 inputs 记录的 Trace 未被当前 rows 引用：{sorted(extra_trace_dumps)}")

    # 6. 逐轮原始 runtime_observed 与 Trace runtime_observed 绑定（A1a review-40f2312；A1b 严格契约）
    core_obs_keys = ("resolved_model_id", "prompt_template_sha256", "question_rule_profile", "semantic_cache_enabled", "app_instance_id")
    pair_obs_keys = core_obs_keys + ("effective_prompt_template_sha256",)
    observed_model_ids = set()
    observed_tpl_shas = set()
    observed_instance_ids = set()
    observed_cache_flags = set()
    question_profiles: Dict[str, set] = {}
    question_eff_tpl_shas: Dict[str, set] = {}
    missing_obs_labels: List[str] = []
    strict_gaps: List[str] = []
    # 严格契约：计划（登记）实例、预检结果必须先可核验；缺失→证据缺口（可看不可归因），不一致→冲突拒绝
    plan_expected_instance: Optional[str] = None
    preflight_instance_ids: set = set()
    if strict_contract:
        expected_declared: Dict[int, Optional[str]] = {}
        for arm, env, raw, side_label in (
            (baseline_arm, base_env, base_raw, "baseline"),
            (variant_arm, var_env, var_raw, "variant"),
        ):
            exp_raw = env.get("expected_instance_id")
            exp_val = exp_raw.strip() if isinstance(exp_raw, str) and exp_raw.strip() else None
            expected_declared[arm] = exp_val
            if exp_val is None:
                strict_gaps.append(f"{side_label} environment.expected_instance_id 缺失（无法核验登记实验实例）")
            cp = raw.get("cache_policy") if isinstance(raw.get("cache_policy"), dict) else {}
            cp_exp = cp.get("expected_instance_id")
            if cp_exp is not None and exp_val is not None and str(cp_exp).strip() != exp_val:
                attribution_conflicts.append(
                    f"{side_label} cache_policy.expected_instance_id={cp_exp!r} 与 environment.expected_instance_id={exp_val!r} 不一致"
                )
            preflight = cp.get("preflight_health")
            if not isinstance(preflight, dict) or not preflight:
                strict_gaps.append(f"{side_label} cache_policy.preflight_health 缺失（无法核验预检结果）")
            else:
                pf_id = preflight.get("app_instance_id")
                pf_id_str = pf_id.strip() if isinstance(pf_id, str) else ""
                if pf_id_str:
                    preflight_instance_ids.add(pf_id_str)
                else:
                    strict_gaps.append(f"{side_label} cache_policy.preflight_health.app_instance_id 缺失")
                if preflight.get("semantic_cache_enabled") is not False:
                    attribution_conflicts.append(
                        f"{side_label} preflight_health.semantic_cache_enabled={preflight.get('semantic_cache_enabled')!r}（预检未证明缓存关闭）"
                    )
                if exp_val is not None and pf_id_str != exp_val:
                    attribution_conflicts.append(
                        f"{side_label} preflight_health.app_instance_id={pf_id!r} 与登记实例 expected_instance_id={exp_val!r} 不一致"
                    )
        declared_ids = {v for v in expected_declared.values() if v}
        if len(declared_ids) > 1:
            attribution_conflicts.append(
                f"两侧登记实验实例 expected_instance_id 不一致：{expected_declared.get(baseline_arm)!r} vs {expected_declared.get(variant_arm)!r}"
            )
        elif len(declared_ids) == 1 and all(expected_declared.get(a) for a in arms):
            plan_expected_instance = next(iter(declared_ids))

    eff_tpl_seen_any = (not strict_contract) and any(
        t is not None and bool(_runtime_observation_from_trace(t).get("effective_prompt_template_sha256"))
        for t in trace_by_row.values()
    )

    for key in sorted(planned_keys):
        t = trace_by_row.get(key)
        if t is None:
            missing_obs_labels.append(f"arm={key[0]} {key[1]} r{key[2]}（Trace 缺失）")
            continue
        arm, qid, rnd = key
        label = f"arm={arm} {qid} r{rnd}"
        rc = raw_calls_by_arm[arm].get((qid, rnd)) or {}
        attempts = rc.get("attempts") or []
        row_ref = row_by_key.get(key) or {}
        tid = str(row_ref.get("trace_id") or t.get("id") or "")
        att_match = next(
            (a for a in attempts if isinstance(a, dict) and str(a.get("trace_id") or "") == tid),
            attempts[0] if attempts and isinstance(attempts[0], dict) else {},
        )
        raw_obs = att_match.get("runtime_observed") if isinstance(att_match.get("runtime_observed"), dict) else {}
        trace_obs = _runtime_observation_from_trace(t)

        pair_incomplete = not raw_obs or not trace_obs
        if not pair_incomplete:
            for k in core_obs_keys:
                if trace_obs.get(k) is None or trace_obs.get(k) == "" or raw_obs.get(k) is None or raw_obs.get(k) == "":
                    pair_incomplete = True
                    break
            if eff_tpl_seen_any and (trace_obs.get("effective_prompt_template_sha256") is None or raw_obs.get("effective_prompt_template_sha256") is None):
                pair_incomplete = True
        if pair_incomplete:
            missing_obs_labels.append(label)
        else:
            if strict_contract:
                # A1b：逐单元要求两侧都带完整 64 位小写十六进制生效模板摘要；空串/缺字段/格式非法不再跳过
                raw_eff = raw_obs.get("effective_prompt_template_sha256")
                trace_eff = trace_obs.get("effective_prompt_template_sha256")
                if isinstance(raw_eff, str) and raw_eff and isinstance(trace_eff, str) and trace_eff and raw_eff != trace_eff:
                    attribution_conflicts.append(
                        f"{label} 原始 attempt 观测与 Trace runtime_observed 不一致：effective_prompt_template_sha256 raw={raw_eff!r} trace={trace_eff!r}"
                    )
                if not _is_full_hex64(raw_eff) or not _is_full_hex64(trace_eff):
                    strict_gaps.append(
                        f"{label} effective_prompt_template_sha256 非完整 64 位小写十六进制（raw={raw_eff!r} trace={trace_eff!r}）"
                    )
                if raw_obs.get("semantic_cache_enabled") is not False:
                    attribution_conflicts.append(
                        f"{label} 原始 attempt 观测 semantic_cache_enabled={raw_obs.get('semantic_cache_enabled')!r}（未证明缓存关闭）"
                    )
                guard_pf = att_match.get("guard_preflight")
                if not isinstance(guard_pf, dict) or not guard_pf:
                    strict_gaps.append(f"{label} 原始 attempt 缺少 guard_preflight 预检结果")
                else:
                    gp_id = guard_pf.get("app_instance_id")
                    gp_id_str = gp_id.strip() if isinstance(gp_id, str) else ""
                    if plan_expected_instance is not None and gp_id_str != plan_expected_instance:
                        attribution_conflicts.append(
                            f"{label} guard_preflight.app_instance_id={gp_id!r} 与登记实例 expected_instance_id={plan_expected_instance!r} 不一致"
                        )
                    if guard_pf.get("semantic_cache_enabled") is not False:
                        attribution_conflicts.append(
                            f"{label} guard_preflight.semantic_cache_enabled={guard_pf.get('semantic_cache_enabled')!r}（预检未证明缓存关闭）"
                        )
            # 逐轮把原始请求证据中的观测与 Trace 观测绑定，任一字段不一致即硬冲突拒绝
            for k in pair_obs_keys:
                if strict_contract and k == "effective_prompt_template_sha256":
                    continue  # 严格契约已在上方单独核对（缺失/非法为缺口，不一致为冲突）
                if k in trace_obs and k in raw_obs and trace_obs.get(k) != raw_obs.get(k):
                    attribution_conflicts.append(
                        f"{label} 原始 attempt 观测与 Trace runtime_observed 不一致：{k} raw={raw_obs.get(k)!r} trace={trace_obs.get(k)!r}"
                    )

        if trace_obs.get("resolved_model_id"):
            observed_model_ids.add(str(trace_obs["resolved_model_id"]))
        if trace_obs.get("prompt_template_sha256"):
            observed_tpl_shas.add(str(trace_obs["prompt_template_sha256"]))
        if trace_obs.get("app_instance_id"):
            observed_instance_ids.add(str(trace_obs["app_instance_id"]))
        if trace_obs.get("semantic_cache_enabled") is not None:
            observed_cache_flags.add(bool(trace_obs["semantic_cache_enabled"]))
        if trace_obs.get("question_rule_profile"):
            question_profiles.setdefault(qid, set()).add(str(trace_obs["question_rule_profile"]))
        if trace_obs.get("effective_prompt_template_sha256"):
            question_eff_tpl_shas.setdefault(qid, set()).add(str(trace_obs["effective_prompt_template_sha256"]))

    # 6b. A1b 严格契约：登记实例 vs 运行实例；冻结模型注册表映射与路由解析
    registry_verification: Dict[str, Any] = {
        "status": "not_checked",
        "note": "历史查看模式（history_view）不做严格注册表映射核验，仅用于旧 A3 证据查看",
    }
    if strict_contract:
        if plan_expected_instance is not None and observed_instance_ids and plan_expected_instance not in observed_instance_ids:
            attribution_conflicts.append(
                f"登记实例与运行实例不一致：登记 expected_instance_id={plan_expected_instance!r}，Trace 实际观测 app_instance_id={sorted(observed_instance_ids)}"
            )
        registry, reg_status, reg_detail = _load_frozen_registry(model_registry, base_env)
        if registry is None:
            if reg_status == "conflict":
                attribution_conflicts.append(f"冻结模型注册表核验失败：{reg_detail}")
                registry_verification = {"status": "conflict", "reason": reg_detail}
            else:
                strict_gaps.append(f"冻结模型注册表不可用：{reg_detail}")
                registry_verification = {"status": "unavailable", "reason": reg_detail}
        elif len(observed_model_ids) != 1:
            registry_verification = {
                "status": "not_evaluated_model_unknown",
                "registry_sha256": base_env.get("model_registry_sha256"),
                "reason": f"运行模型 ID 不唯一或缺失：{sorted(observed_model_ids)}",
            }
            if not observed_model_ids:
                strict_gaps.append("Trace 未观测到任何运行模型 ID（无法完成冻结注册表映射）")
        else:
            runtime_model_id = next(iter(observed_model_ids))
            declared_model = str(base_env.get("model") or "").strip()
            models_list = registry.get("models") or []
            routes = registry.get("routes") or {}
            entry = next(
                (m for m in models_list if isinstance(m, dict) and str(m.get("id") or "").strip() == runtime_model_id),
                None,
            )
            upstream_model = str(entry.get("model") or "").strip() if isinstance(entry, dict) else ""
            answer_primary = _route_primary(routes, "answer")
            answer_direct_primary = _route_primary(routes, "answer_direct")
            if not upstream_model:
                attribution_conflicts.append(
                    f"登记模型与运行身份映射无法建立：运行模型 ID {runtime_model_id!r} 不在冻结注册表 models 中"
                    "（禁止仅做字面字符串比较；映射缺失/不符不得归因）"
                )
                registry_verification = {
                    "status": "unmapped",
                    "registry_sha256": base_env.get("model_registry_sha256"),
                    "resolved_runtime_model_id": runtime_model_id,
                    "declared_model": declared_model,
                    "reason": f"冻结注册表 models 中无 id={runtime_model_id!r} 的注册模型",
                }
            elif not answer_primary:
                strict_gaps.append("冻结注册表缺少 routes.answer.primary（无法核验实际回答路由）")
                registry_verification = {
                    "status": "route_missing",
                    "registry_sha256": base_env.get("model_registry_sha256"),
                    "resolved_runtime_model_id": runtime_model_id,
                    "registered_upstream_model": upstream_model,
                }
            elif upstream_model != declared_model:
                attribution_conflicts.append(
                    f"登记模型与运行身份映射不一致：运行模型 ID {runtime_model_id!r} 经冻结注册表映射为上游模型 {upstream_model!r}，"
                    f"与登记 environment.model={declared_model!r} 不一致"
                )
                registry_verification = {
                    "status": "model_conflict",
                    "registry_sha256": base_env.get("model_registry_sha256"),
                    "resolved_runtime_model_id": runtime_model_id,
                    "registered_upstream_model": upstream_model,
                    "declared_model": declared_model,
                    "answer_route_primary": answer_primary,
                }
            elif runtime_model_id not in {answer_primary, answer_direct_primary}:
                attribution_conflicts.append(
                    f"运行模型 ID {runtime_model_id!r} 不是冻结注册表回答路由（answer / answer_direct）的主模型："
                    f"answer.primary={answer_primary!r} answer_direct.primary={answer_direct_primary!r}"
                )
                registry_verification = {
                    "status": "route_conflict",
                    "registry_sha256": base_env.get("model_registry_sha256"),
                    "resolved_runtime_model_id": runtime_model_id,
                    "registered_upstream_model": upstream_model,
                    "declared_model": declared_model,
                    "answer_route_primary": answer_primary,
                    "answer_direct_route_primary": answer_direct_primary,
                }
            else:
                registry_verification = {
                    "status": "mapped",
                    "registry_sha256": base_env.get("model_registry_sha256"),
                    "resolved_runtime_model_id": runtime_model_id,
                    "registered_upstream_model": upstream_model,
                    "declared_model": declared_model,
                    "answer_route_primary": answer_primary,
                    "answer_direct_route_primary": answer_direct_primary,
                    "matched_route": "answer" if runtime_model_id == answer_primary else "answer_direct",
                }

    observed_runtime_meta: Dict[str, Any]
    model_or_base_tpl_mismatch = False
    if not missing_obs_labels and len(observed_model_ids) == 1 and len(observed_tpl_shas) == 1:
        observed_runtime_meta = {
            "status": "trace_and_raw_observed",
            "resolved_model_id": next(iter(observed_model_ids)),
            "prompt_template_sha256": next(iter(observed_tpl_shas)),
            "question_rule_profiles": {q: sorted(v) for q, v in sorted(question_profiles.items())},
            "app_instance_ids": sorted(observed_instance_ids),
            "effective_prompt_template_sha256_by_question": {q: sorted(v) for q, v in sorted(question_eff_tpl_shas.items())},
        }
        if strict_contract:
            observed_runtime_meta["registered_instance_id"] = plan_expected_instance
            observed_runtime_meta["preflight_instance_ids"] = sorted(preflight_instance_ids)
            observed_runtime_meta["registry_mapping"] = registry_verification
    else:
        model_or_base_tpl_mismatch = (len(observed_model_ids) > 1 or len(observed_tpl_shas) > 1)
        if model_or_base_tpl_mismatch:
            attribution_conflicts.append(
                f"Trace 实际观测到多个运行模型/基础模板：models={sorted(observed_model_ids)} templates={sorted(observed_tpl_shas)}"
            )
            config_conflicts.append("运行模型或提示模板在批次内不一致")
            fixed_conflicts.append("Trace 观测到运行模型不一致")
        observed_runtime_meta = {
            "status": "incomplete_observation" if missing_obs_labels else ("unknown" if not observed_model_ids else "partial_observed"),
            "resolved_model_id": sorted(observed_model_ids)[0] if len(observed_model_ids) == 1 else "unknown",
            "prompt_template_sha256": sorted(observed_tpl_shas)[0] if len(observed_tpl_shas) == 1 else "unknown",
            "missing_observation_units": len(missing_obs_labels),
            "note": "缺少完整的逐轮原始/Trace 运行时观测：仅允许历史查看，不支持真实归因",
        }

    # 同题跨臂/跨轮规则类型与实际生效模板哈希必须一致（不同题允许使用不同规则与生效模板）
    for qid, vals in sorted(question_profiles.items()):
        if len(vals) > 1:
            attribution_conflicts.append(f"同题 {qid} 实际生效 question_rule_profile 跨臂/跨轮不一致：{sorted(vals)}")
    for qid, vals in sorted(question_eff_tpl_shas.items()):
        if len(vals) > 1:
            attribution_conflicts.append(f"同题 {qid} effective_prompt_template_sha256 跨臂/跨轮不一致（同题规则模板应一致）")
    if len(observed_instance_ids) > 1:
        attribution_conflicts.append(f"Trace 实际观测到多个实验实例 app_instance_id：{sorted(observed_instance_ids)}")
    if True in observed_cache_flags:
        attribution_conflicts.append("Trace 实际观测到 semantic_cache_enabled=True，不符合关闭缓存实验")

    # 缺观测不追加冲突（允许历史查看、validate 不抛错），但通过 incomparable_reason 使前端禁止真实归因
    incomparable_reason: List[str] = []
    if missing_obs_labels:
        incomparable_reason.append(
            f"缺运行时观测：{len(missing_obs_labels)} 个计划单元缺少完整的逐轮原始 attempt 与 Trace runtime_observed 证据（实例/缓存/规则/模型/模板哈希），仅允许历史查看，不允许真实归因"
        )
    if strict_gaps:
        preview = "；".join(strict_gaps[:6]) + ("；…" if len(strict_gaps) > 6 else "")
        incomparable_reason.append(
            f"严格契约证据不足（{len(strict_gaps)} 项）：{preview}。仅允许查看，不允许真实归因"
        )
    if not strict_contract:
        incomparable_reason.append(
            "历史查看模式（history_view，旧 A3 兼容）：本报告未按 "
            f"{STRICT_CONTRACT_VERSION} 严格契约核验（生效模板哈希/登记实例与预检/冻结注册表路由映射），仅允许历史查看，不允许真实归因"
        )

    # 7. Trace 实际生效配置
    base_switches = _derive_effective_switches(side_traces[baseline_arm], f"baseline(TOP_K={baseline_arm})", config_conflicts)
    var_switches = _derive_effective_switches(side_traces[variant_arm], f"variant(TOP_K={variant_arm})", config_conflicts)
    missing_base = sorted(set(var_switches) - set(base_switches))
    missing_var = sorted(set(base_switches) - set(var_switches))
    if missing_base:
        config_conflicts.append(f"baseline 缺少配置项：{missing_base}")
    if missing_var:
        config_conflicts.append(f"variant 缺少配置项：{missing_var}")

    for key in sorted(planned_keys):
        t = trace_by_row.get(key)
        if t is None:
            continue
        row = row_by_key[key]
        try:
            cfg = _trace_config(t)
        except ConversionError as exc:
            config_conflicts.append(str(exc))
            continue
        arm = int(row["arm_top_k"])
        label = f"arm={arm} {key[1]} r{key[2]}"
        if cfg.get("top_k") != arm:
            config_conflicts.append(f"{label} Trace TOP_K={cfg.get('top_k')} 与 arm={arm} 不一致")
        flags = _trace_path_flags(t)
        if flags["fusion_selection"] != "rrf_top_k":
            attribution_conflicts.append(f"{label} fusion.selection={flags['fusion_selection']!r}（非 rrf_top_k）")
        if not (flags["rerank_status"] == "skipped" and flags["rerank_reason"] == "rerank_disabled"):
            attribution_conflicts.append(
                f"{label} 重排阶段状态={flags['rerank_status']!r}/{flags['rerank_reason']!r}（非关闭重排正常 RRF 路径）"
            )
        if flags["semantic_cache_hit"]:
            attribution_conflicts.append(f"{label} 疑似语义缓存命中（无 retrieval 证据）")
        kb = t.get("kb_results") or []
        doc_id = base_env["doc_id"]
        for item in kb:
            if ((item.get("metadata") or {}).get("document_id")) != doc_id:
                attribution_conflicts.append(f"{label} kb_results 含非固定文档切片")
                break

    # 固定证据：两侧 actual 分别由各自原始环境构造；正常相等时完全一致
    q_sha = _sha_text(_canonical(questions_spec))
    base_fixed_obj = _side_fixed(base_env, q_sha)
    var_fixed_obj = _side_fixed(var_env, q_sha)
    fixed = base_fixed_obj
    actual_base_fixed = {
        "dataset": base_fixed_obj["dataset"], "model": base_fixed_obj["model"], "index": base_fixed_obj["index"],
    }
    actual_var_fixed = {
        "dataset": var_fixed_obj["dataset"], "model": var_fixed_obj["model"], "index": var_fixed_obj["index"],
    }

    # 结果行与耗时（缺失单元保留计划分母并以 not_run 表示）
    results: List[Dict[str, Any]] = []
    latencies: Dict[int, List[float]] = {baseline_arm: [], variant_arm: []}
    executed: Dict[int, int] = {baseline_arm: 0, variant_arm: 0}
    for rnd in range(1, rounds_planned + 1):
        for qid in question_ids:
            b = row_by_key.get((baseline_arm, qid, rnd))
            v = row_by_key.get((variant_arm, qid, rnd))
            outcomes: Dict[int, str] = {}
            statuses: Dict[int, str] = {}
            sides_evidence: List[str] = []
            for arm, row in ((baseline_arm, b), (variant_arm, v)):
                if row is None or trace_by_row.get((arm, qid, rnd)) is None:
                    outcomes[arm] = ""
                    statuses[arm] = "not_run"
                    sides_evidence.append(f"arm{arm}: not_run（计划内缺失，保留分母）")
                    continue
                se = row.get("strict_eval") or {}
                label = se.get("label")
                latency = row.get("total_latency_ms")
                if isinstance(latency, (int, float)):
                    latencies[arm].append(float(latency))
                if label not in ("correct", "partial", "incorrect"):
                    outcomes[arm] = ""
                    statuses[arm] = "incomparable"
                    attribution_conflicts.append(f"{qid} r{rnd} arm={arm} 缺少人工严格复核标签（未知）")
                else:
                    outcomes[arm] = "hit" if label == "correct" else "miss"
                    statuses[arm] = "completed"
                    executed[arm] += 1
                target = row.get("target") or {}
                cites = row.get("citations") or {}
                flags = ",".join(se.get("flags") or []) or "-"
                sides_evidence.append(
                    f"arm{arm}: strict={label} flags={flags}; target={target.get('matches')} "
                    f"rank={target.get('rank_in_fusion')} in_top_k={target.get('in_top_k')} "
                    f"in_context={target.get('in_context')}; citation_support={cites.get('target_phrase_supported')}; "
                    f"latency_ms={latency}; trace={row.get('trace_id')}"
                )
            question = str((question_by_id.get(qid) or {}).get("question") or "")
            results.append(
                {
                    "question_id": qid,
                    "question": question,
                    "round": rnd,
                    "baseline": outcomes[baseline_arm],
                    "variant": outcomes[variant_arm],
                    "baseline_status": statuses[baseline_arm],
                    "variant_status": statuses[variant_arm],
                    "reason": f"{question} 第 {rnd} 轮严格复核结果",
                    "evidence": " | ".join(sides_evidence),
                }
            )

    def round_configs(arm: int) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for key in sorted(planned_keys, key=lambda k: (k[0], question_ids.index(k[1]), k[2])):
            if key[0] != arm or trace_by_row.get(key) is None:
                continue
            row = row_by_key[key]
            t = trace_by_row[key]
            cfg = _trace_config(t)
            out.append(
                {
                    "question_id": key[1],
                    "round": key[2],
                    "runtime_present": True,
                    "status": "completed",
                    "actual_switches": cfg,
                    "run_path": _trace_path_flags(t),
                }
            )
        return out

    timings = {}
    for arm in arms:
        vals = latencies.get(arm, [])
        timings[str(arm)] = {
            "calls": len(vals),
            "mean_latency_ms": round(statistics.mean(vals), 2) if vals else None,
            "total_latency_ms": round(sum(vals), 2) if vals else None,
            "min_latency_ms": min(vals) if vals else None,
            "max_latency_ms": max(vals) if vals else None,
        }

    if combined_sk != "real" and not any("非 real" in x or "非真实采集" in x for x in fixed_conflicts):
        fixed_conflicts.append(f"原始来源类型非纯 real（{combined_sk}），固定实验来源不可确认")
    is_clean_real = (
        strict_contract
        and not incomparable_reason
        and combined_sk == "real"
        and not config_conflicts
        and not attribution_conflicts
        and not round_conflicts
        and not fixed_conflicts
        and not question_conflicts
    )
    side_verified = not fixed_conflicts and base_sk == "real" and var_sk == "real"

    def runtime_meta(raw: Dict[str, Any], arm: int, file_name: str, raw_sk: str) -> Dict[str, Any]:
        env = raw.get("environment") or {}
        return {
            "file_name": file_name,
            "sha256": verified_hashes.get(arm, "unknown"),
            "declared_file_sha256": declared_sha.get(arm) or "unknown",
            "bytes": None,
            "script": "backend/scripts/run_m3_04b.py",
            "collector_version": raw.get("collector_version") or "m3-04b-collector-unknown",
            "source_kind": raw_sk,
            "collected_at": raw.get("started_at"),
            "cell_mode": "baseline" if arm == baseline_arm else "variant",
            "threshold": None,
            "runtime_config": base_switches if arm == baseline_arm else var_switches,
            "matrix_summary": {
                "arm_top_k": arm,
                "model": env.get("model"),
                "embedding_model": env.get("embedding_model"),
                "snapshot_sha256": env.get("snapshot_sha256"),
                "doc_id": env.get("doc_id"),
                "document_version": env.get("document_version"),
                "chunk_count": env.get("chunk_count"),
                "model_registry_sha256": env.get("model_registry_sha256"),
            },
        }

    file_by_arm = {
        int(item.get("arm_top_k")): item.get("file_name")
        for item in (corrected.get("inputs", {}).get("raw_files") or [])
        if item.get("arm_top_k") is not None
    }
    baseline_name = file_by_arm.get(baseline_arm) or "baseline.json"
    variant_name = file_by_arm.get(variant_arm) or "variant.json"

    def exec_block(arm: int) -> Dict[str, Any]:
        side_name = "baseline" if arm == baseline_arm else "variant"
        ok_q = sum(
            1
            for qid in question_ids
            if all((arm, qid, r) in row_by_key and trace_by_row.get((arm, qid, r)) is not None for r in range(1, rounds_planned + 1))
        )
        return {
            "answer_enabled": True,
            "planned_rounds": rounds_planned,
            "question_count": len(question_ids),
            "answered_questions": ok_q,
            "coverage_questions": ok_q,
            "failed_questions": len(question_ids) - ok_q,
            "skipped_expansion_questions": 0,
            "failed_runs": (len(question_ids) - ok_q) * rounds_planned,
            "execution_status": "completed" if ok_q == len(question_ids) else "partial",
        }

    report = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "report_id": f"m3-04b-topk{baseline_arm}-vs-topk{variant_arm}-{q_sha[:8]}",
        "title": "M3-04b 受控预实验：TOP_K 3 基线 vs 6 对照（VIS-7C 结构化对照）",
        "synthetic": combined_sk != "real",
        "source_kind": combined_sk,
        "contract_version": contract_version,
        "view_mode": view_mode,
        "model_registry_verification": registry_verification,
        "source": {"baseline": base_sk, "variant": var_sk, "combined": combined_sk, "synthetic_any": combined_sk != "real"},
        "fixed": fixed,
        "declared_fixed": base_fixed_obj,
        "baseline": {
            "fixed": base_fixed_obj,
            "effective_switches": base_switches,
            "actual_fixed_evidence": actual_base_fixed,
            "fixed_verification": {
                "status": "verified" if side_verified else ("conflict" if fixed_conflicts else "unverified"),
                "verified": bool(side_verified), "actual": actual_base_fixed,
                "missing_required": [], "conflicts": list(fixed_conflicts),
            },
        },
        "variant": {
            "fixed": var_fixed_obj,
            "effective_switches": var_switches,
            "actual_fixed_evidence": actual_var_fixed,
            "fixed_verification": {
                "status": "verified" if side_verified else ("conflict" if fixed_conflicts else "unverified"),
                "verified": bool(side_verified), "actual": actual_var_fixed,
                "missing_required": [], "conflicts": list(fixed_conflicts),
            },
        },
        "fixed_conflicts": fixed_conflicts,
        "config_conflicts": config_conflicts,
        "attribution_conflicts": attribution_conflicts,
        "question_conflicts": question_conflicts,
        "round_conflicts": round_conflicts,
        "round_warnings": [],
        "questions": question_ids,
        "rounds": rounds_planned,
        "rounds_planned": rounds_planned,
        "planned_unit_count": planned_total,
        "results": results,
        "denominators": {
            "baseline": {"answered": executed[baseline_arm], "total": planned_total},
            "variant": {"answered": executed[variant_arm], "total": planned_total},
        },
        "config_evidence": {
            "baseline": {
                "runtime_config_switches": base_switches,
                "round_configs": round_configs(baseline_arm),
                "actual_fixed_evidence": actual_base_fixed,
            },
            "variant": {
                "runtime_config_switches": var_switches,
                "round_configs": round_configs(variant_arm),
                "actual_fixed_evidence": actual_var_fixed,
            },
        },
        "timings": timings,
        "model": fixed["model"],
        "index": fixed["index"],
        "dataset": fixed["dataset"],
        "question_set": [
            {
                "question_id": qid,
                "stable_id": qid,
                "question_identity": f"id:{qid}",
                "question": str(question_by_id[qid].get("question") or ""),
                "facts": [str(question_by_id[qid].get("target_fact") or "")],
                "kb_ids": [str(base_env.get("kb_id"))] if base_env.get("kb_id") else [],
                "baseline_occurrences": sum(1 for r in rows if r["question_id"] == qid and int(r["arm_top_k"]) == baseline_arm),
                "variant_occurrences": sum(1 for r in rows if r["question_id"] == qid and int(r["arm_top_k"]) == variant_arm),
            }
            for qid in question_ids
        ],
        "execution_status": {"baseline": exec_block(baseline_arm), "variant": exec_block(variant_arm)},
        "incomparable_reason": incomparable_reason,
        "source_reports": {
            "baseline": runtime_meta(base_raw, baseline_arm, baseline_name, base_sk),
            "variant": runtime_meta(var_raw, variant_arm, variant_name, var_sk),
        },
        "timings_detail": {
            "per_arm": timings,
            "source": "Trace total_latency_ms（逐轮）",
            "baseline_arm": baseline_arm,
            "variant_arm": variant_arm,
        },
        "conversion_metadata": {
            "tool": "backend/scripts/convert_m3_04b_to_comparison.py",
            "converter_version": CONVERTER_VERSION,
            "contract_mode": contract_mode,
            "contract_version": contract_version,
            "view_mode": view_mode,
            "converted_at": datetime.now(timezone.utc).isoformat(),
            "scoring_version": SCORING_VERSION,
            "input_hashes": {
                "baseline_raw": verified_hashes.get(baseline_arm, "unknown"),
                "variant_raw": verified_hashes.get(variant_arm, "unknown"),
                "corrected_report": corrected_hash or "unknown",
            },
            "declared_input_file_hashes": {
                "baseline_raw": declared_sha.get(baseline_arm, "unknown"),
                "variant_raw": declared_sha.get(variant_arm, "unknown"),
            },
            "observed_runtime": observed_runtime_meta,
            "model_registry_verification": registry_verification,
            "is_clean_real": is_clean_real,
            "snapshot_sha256": base_env["snapshot_sha256"],
            "outcome_definition": OUTCOME_MAPPING_NOTE,
        },
        "conversion_contract": {
            "tool": "backend/scripts/convert_m3_04b_to_comparison.py",
            "converter_version": CONVERTER_VERSION,
            "contract_mode": contract_mode,
            "contract_version": contract_version,
            "view_mode": view_mode,
            "coverage_to_outcome": OUTCOME_MAPPING_NOTE,
            "round_pairing": "计划分母取自原始 rounds_planned×题目数；原始 calls、更正报告 rows 与 Trace 按单元逐一绑定唯一 trace_id/回答/耗时/问题文本；缺轮保留原分母但拒绝归因。",
            "config_checks": "effective_switches 只取 Trace 实际 config 且臂内一致、两侧键集相同；TOP_K 必须等于 arm；模型注册表哈希、快照、文档与运行模型/模板观测（若有）跨臂核对。",
            "trigger_path_checks": "逐轮要求 fusion.selection=rrf_top_k、rerank skipped/rerank_disabled、存在 retrieval 证据（非缓存）、kb_results 文档为固定 doc_id。",
            "strict_observation_checks": (
                f"{STRICT_CONTRACT_VERSION}：逐单元要求 raw attempt 与 Trace 两侧 effective_prompt_template_sha256 为完整 64 位小写十六进制"
                "（空串/缺失/非法为证据缺口，可看不可归因；两侧不一致为冲突拒绝）；逐单元核验 environment.expected_instance_id、"
                "cache_policy.expected_instance_id、cache_policy.preflight_health 与 attempts[].guard_preflight 的 app_instance_id 及缓存关闭证据；"
                "按 environment.model_registry_sha256 核验冻结注册表字节，把运行 resolved_model_id 经注册表 models[].model 映射为上游模型名"
                "与 environment.model 比较，并核对 routes.answer / routes.answer_direct 主路由；注册表不可读/缺路由→证据缺口不可归因，"
                "运行 ID 无法映射、映射模型或路由与登记不符、注册表哈希不符→冲突拒绝。"
            ),
            "legacy_history_view": (
                "旧 A3 证据仅可通过 contract_mode=history_view 显式查看：view_mode=historical_view、is_clean_real 恒为 false、"
                "incomparable_reason 写明仅允许历史查看，禁止真实归因。"
            ),
            "source_status": f"原始来源核验 baseline={base_sk}, variant={var_sk}；非 real 一律不允许真实归因。",
            "fixed_evidence": "两侧 actual_fixed_evidence 分别由各自原始环境生成并与顶层 fixed 核对。",
            "timing": "耗时来自每轮 Trace total_latency_ms 并与更正报告逐行核对。",
            "source_warnings": [],
            "round_warnings": [],
        },
    }
    return report


def validate_comparison_report(
    report: Dict[str, Any],
    corrected: Dict[str, Any],
    baseline_raw: Optional[Dict[str, Any]] = None,
    variant_raw: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """对适配结果做独立一致性核验（导入前/测试共用），返回核验摘要。"""
    rows = corrected.get("rows") or []
    results = report.get("results") or []
    meta = report.get("conversion_metadata") or {}
    contract_version = (report.get("conversion_contract") or {}).get("contract_version")
    if contract_version not in (STRICT_CONTRACT_VERSION, HISTORY_VIEW_CONTRACT_VERSION):
        raise ConversionError(
            f"对照报告缺少受支持的版本化契约标识：{contract_version!r}（允许：{STRICT_CONTRACT_VERSION} / {HISTORY_VIEW_CONTRACT_VERSION}）"
        )
    if contract_version == STRICT_CONTRACT_VERSION:
        if report.get("view_mode") != "strict" or meta.get("view_mode") != "strict":
            raise ConversionError("严格契约报告 view_mode 必须为 strict")
        if meta.get("is_clean_real"):
            if report.get("incomparable_reason"):
                raise ConversionError("严格契约下存在 incomparable_reason 的报告不得标记 is_clean_real")
            obs_meta = meta.get("observed_runtime") or {}
            registry_verification = report.get("model_registry_verification") or {}
            if obs_meta.get("status") != "trace_and_raw_observed":
                raise ConversionError("严格契约下干净真实报告必须带完整逐轮运行时观测（trace_and_raw_observed）")
            by_q = obs_meta.get("effective_prompt_template_sha256_by_question") or {}
            if not isinstance(by_q, dict) or set(by_q.keys()) != set(report.get("questions") or []):
                raise ConversionError("严格契约下干净真实报告缺少逐题完整生效模板摘要")
            for qid, vals in by_q.items():
                if not isinstance(vals, list) or len(vals) != 1 or not _is_full_hex64(vals[0]):
                    raise ConversionError(f"严格契约下干净真实报告题目 {qid} 生效模板摘要不合法：{vals!r}")
            if registry_verification.get("status") != "mapped":
                raise ConversionError("严格契约下干净真实报告缺少冻结注册表模型/路由映射核验（mapped）")
            registered_instance = obs_meta.get("registered_instance_id")
            app_ids = obs_meta.get("app_instance_ids") or []
            if not registered_instance or app_ids != [registered_instance]:
                raise ConversionError(f"严格契约下干净真实报告的运行实例与登记实例不一致：{app_ids!r} vs {registered_instance!r}")
            if obs_meta.get("preflight_instance_ids") != [registered_instance]:
                raise ConversionError("严格契约下干净真实报告的预检实例与登记实例不一致")
    elif contract_version == HISTORY_VIEW_CONTRACT_VERSION:
        if report.get("view_mode") != "historical_view" or meta.get("view_mode") != "historical_view":
            raise ConversionError("历史查看模式报告 view_mode 必须为 historical_view")
        if meta.get("is_clean_real") is not False:
            raise ConversionError("历史查看模式报告 is_clean_real 必须为 false（仅允许历史查看，禁止真实归因）")
        if not any("历史查看模式" in str(x) for x in (report.get("incomparable_reason") or [])):
            raise ConversionError("历史查看模式报告 incomparable_reason 必须写明历史查看模式限制")
    base = report["baseline"]["effective_switches"]
    var = report["variant"]["effective_switches"]
    changed = [k for k in sorted(set(base) | set(var)) if _canonical(base.get(k)) != _canonical(var.get(k))]
    if changed != ["top_k"]:
        raise ConversionError(f"单变量核验失败：变化键={changed}")
    if base.get("top_k") != report["timings_detail"]["baseline_arm"] or var.get("top_k") != report["timings_detail"]["variant_arm"]:
        raise ConversionError("effective_switches.top_k 与臂不一致")
    if len(results) != len(rows) // 2:
        raise ConversionError(f"结果行数 {len(results)} 不等于实际报告行/2={len(rows)//2}")

    expected_total = len(report.get("questions") or []) * int(report.get("rounds_planned") or 0)
    if baseline_raw is not None and variant_raw is not None:
        raw_rounds = int(baseline_raw.get("rounds_planned") or 0)
        spec_q = len(baseline_raw.get("questions_spec") or [])
        if raw_rounds != int(report.get("rounds_planned") or 0) or int(variant_raw.get("rounds_planned") or 0) != raw_rounds:
            raise ConversionError("输出 rounds_planned 与原始计划不一致")
        if spec_q * raw_rounds != expected_total:
            raise ConversionError("计划分母与原始题目×轮次不一致")

    for arm in (report["timings_detail"]["baseline_arm"], report["timings_detail"]["variant_arm"]):
        side_name = "baseline" if arm == report["timings_detail"]["baseline_arm"] else "variant"
        expected = [r for r in rows if int(r["arm_top_k"]) == arm]
        if report["timings"][str(arm)]["calls"] != len(expected) or report["timings"][str(arm)]["calls"] != expected_total:
            raise ConversionError(f"arm={arm} 调用数 {report['timings'][str(arm)]['calls']} 与计划/记录不符（计划 {expected_total}）")
        if report["denominators"][side_name]["answered"] != expected_total or report["denominators"][side_name]["total"] != expected_total:
            raise ConversionError(f"{side_name} 分母与计划不一致")
        mean = round(statistics.mean([float(r["total_latency_ms"]) for r in expected]), 2) if expected else None
        if mean is None or abs(float(report["timings"][str(arm)]["mean_latency_ms"]) - mean) > 0.01:
            raise ConversionError(f"arm={arm} 平均耗时与逐轮不一致")
        corrected_arm = (corrected.get("summary", {}).get("per_arm") or {}).get(str(arm)) or {}
        if corrected_arm.get("mean_latency_ms") is not None and abs(float(corrected_arm["mean_latency_ms"]) - mean) > 0.011:
            raise ConversionError(
                f"arm={arm} 平均耗时与更正报告不一致：{report['timings'][str(arm)]['mean_latency_ms']} vs {corrected_arm['mean_latency_ms']}"
            )
    for side in ("baseline", "variant"):
        switches = report[side]["effective_switches"]
        if not switches or any(v is None for v in switches.values()):
            raise ConversionError(f"{side} effective_switches 存在缺失值")
    if report.get("config_conflicts") or report.get("attribution_conflicts") or report.get("round_conflicts") or report.get("fixed_conflicts") or report.get("question_conflicts"):
        raise ConversionError(
            f"存在冲突，不能作为干净对照：config={report.get('config_conflicts')}, "
            f"attribution={report.get('attribution_conflicts')}, round={report.get('round_conflicts')}, fixed={report.get('fixed_conflicts')}"
        )
    if report.get("source_kind") != "real" or report.get("synthetic") is not False:
        raise ConversionError("来源不是纯 real，禁止作为真实实验归因")
    if report["denominators"]["baseline"]["answered"] != expected_total or report["denominators"]["variant"]["answered"] != expected_total:
        raise ConversionError("声明 answered 分母未达到完整计划")
    executed = {
        "baseline": sum(1 for r in results if r.get("baseline") in ("hit", "miss")),
        "variant": sum(1 for r in results if r.get("variant") in ("hit", "miss")),
    }
    if executed["baseline"] != expected_total or executed["variant"] != expected_total:
        raise ConversionError("有效结果数与计划分母不一致")
    hits = {
        "baseline": sum(1 for r in results if r.get("baseline") == "hit"),
        "variant": sum(1 for r in results if r.get("variant") == "hit"),
    }
    return {
        "results_rows": len(results),
        "denominators": report["denominators"],
        "changed_switches": changed,
        "top_k": {report["timings_detail"]["baseline_arm"]: base["top_k"], report["timings_detail"]["variant_arm"]: var["top_k"]},
        "mean_latency_ms": {k: v["mean_latency_ms"] for k, v in report["timings"].items()},
        "trials_per_arm": {k: v["calls"] for k, v in report["timings"].items()},
        "source_kind": report["source_kind"],
        "outcomes": {
            "baseline_hits": hits["baseline"],
            "variant_hits": hits["variant"],
            "baseline_misses": executed["baseline"] - hits["baseline"],
            "variant_misses": executed["variant"] - hits["variant"],
        },
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--corrected-report", required=True)
    parser.add_argument("--baseline-raw", required=True)
    parser.add_argument("--variant-raw", required=True)
    parser.add_argument("--traces-dir", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--force", action="store_true", help="允许覆盖已有输出（默认拒绝）")
    parser.add_argument(
        "--contract-mode",
        choices=list(CONTRACT_MODES),
        default=CONTRACT_STRICT,
        help="契约模式：strict（默认，新批次 m3-04b-comparison-v3 严格契约）；history_view（仅旧 A3 历史查看，禁止真实归因）",
    )
    parser.add_argument(
        "--model-registry",
        default=None,
        help="冻结模型注册表文件路径（默认取 evidence.environment.model_registry_file，其次仓库 backend/configs/model_registry.dev-lmstudio.json）",
    )
    args = parser.parse_args(argv)

    corrected_path = Path(args.corrected_report)
    base_path = Path(args.baseline_raw)
    var_path = Path(args.variant_raw)
    out_path = Path(args.out)
    if out_path.exists() and not args.force:
        raise SystemExit(f"输出文件已存在（默认拒绝覆盖）：{out_path}")
    if any(out_path.resolve() == p.resolve() for p in (corrected_path, base_path, var_path)):
        raise SystemExit("输出路径不得指向输入文件")
    corrected = _load_json(corrected_path)
    baseline = _load_json(base_path)
    variant = _load_json(var_path)
    traces: Dict[str, Dict[str, Any]] = {}
    for r in corrected.get("rows") or []:
        tid = str(r.get("trace_id"))
        tp = Path(args.traces_dir) / f"{tid}.json"
        if not tp.exists():
            raise SystemExit(f"缺少 Trace 转储：{tp}")
        traces[tid] = _load_json(tp)
    declared_shas = _declared_raw_sha_by_arm(corrected)
    base_file_sha = _sha_bytes(base_path.read_bytes())
    var_file_sha = _sha_bytes(var_path.read_bytes())
    if declared_shas.get(int(baseline["arm_top_k"])) != base_file_sha or declared_shas.get(int(variant["arm_top_k"])) != var_file_sha:
        raise SystemExit("输入文件字节 SHA256 与更正报告 inputs.raw_files 声明不一致（疑似跨批次混配）")
    report = build_comparison_report(
        corrected,
        baseline,
        variant,
        traces,
        raw_hashes={
            str(int(baseline["arm_top_k"])): _sha_bytes(base_path.read_bytes()),
            str(int(variant["arm_top_k"])): _sha_bytes(var_path.read_bytes()),
        },
        corrected_hash=_sha_bytes(corrected_path.read_bytes()),
        contract_mode=args.contract_mode,
        model_registry=args.model_registry,
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # 先核验再落盘：存在冲突（含严格契约冲突、注册表不符）时拒绝写出任何报告文件
    summary = validate_comparison_report(report, corrected, baseline, variant)
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(out_path)
    print("comparison report:", out_path)
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
