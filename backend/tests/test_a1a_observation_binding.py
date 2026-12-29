"""A1a（review-40f2312）：有效模板哈希、问题规则画像、实例、模型与缓存观测逐轮绑定。"""

import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from convert_m3_04b_to_comparison import (  # noqa: E402
    ConversionError,
    build_comparison_report,
    validate_comparison_report,
)
from test_m3_04b_comparison_adapter import make_fixture  # noqa: E402

from src.services.pipeline.question_rule_policy import (  # noqa: E402
    build_kb_answer_prompt_with_meta,
    build_kb_answer_template,
)
from src.services.pipeline.state import KB_ANSWER_TEMPLATE  # noqa: E402
from src.services.pipeline.generation_stages import _record_runtime_observation  # noqa: E402


def _canon(t: dict) -> str:
    import json
    return hashlib.sha256(json.dumps(t, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _sync_canonical(c: dict, t: dict) -> None:
    c["inputs"]["trace_dumps_canonical_sha256"] = {tid: _canon(tr) for tid, tr in t.items()}


def _obs_stage(tr: dict) -> dict:
    return next(s for s in tr["stages"] if s.get("name") == "runtime_observed")


def _attempt_obs(a: dict, tid: str) -> dict:
    c = next(c for c in a["calls"] if any(x.get("trace_id") == tid for x in c["attempts"]))
    return next(x for x in c["attempts"] if x.get("trace_id") == tid)["runtime_observed"]


def test_template_hash_recorded_after_rule_substitution_before_format_and_profile_not_reclassified(monkeypatch):
    q_goal = "首个产品里程碑是什么？"
    tpl_goal, profile_goal = build_kb_answer_template(q_goal)
    prompt, p2, tpl2 = build_kb_answer_prompt_with_meta(q_goal, history="H", context="CTX")
    assert p2 == profile_goal and tpl2 == tpl_goal
    assert prompt == tpl_goal.format(history="H", context="CTX", question=q_goal)
    eff_sha = hashlib.sha256(tpl_goal.encode("utf-8")).hexdigest()
    base_sha = hashlib.sha256(KB_ANSWER_TEMPLATE.encode("utf-8")).hexdigest()
    assert eff_sha != base_sha  # 规则被替换，生效模板哈希必须不同于基础模板

    q_field = "配置参数 包括哪些字段？"
    tpl_field, _ = build_kb_answer_template(q_field)
    assert tpl_field == KB_ANSWER_TEMPLATE

    # 记录时显式传入生成返回的 profile：即使问题本身会被分类为 goal_single，也不得重新分类覆盖
    class _Trace:
        def __init__(self):
            self.stages = []

        def add_stage(self, name, status, latency_ms=0, detail=None):
            self.stages.append({"name": name, "detail": detail})

    class _State:
        resolved_question = q_goal
        resolved_model_id = "model-actual"
        trace = _Trace()

    from src.config import settings
    monkeypatch.setattr(settings.semantic_cache, "SEMANTIC_CACHE_ENABLED", False)
    _record_runtime_observation(
        _State(), prompt,
        question_rule_profile="general",
        effective_prompt_template_sha256=eff_sha,
    )
    detail = _State.trace.stages[-1]["detail"]
    assert detail["question_rule_profile"] == "general"
    assert detail["effective_prompt_template_sha256"] == eff_sha
    assert detail["prompt_template_sha256"] == base_sha
    assert detail["semantic_cache_enabled"] is False


def test_clean_fixture_has_no_incomparable_reason_and_allows_different_rules_across_questions():
    c, a, b, t = make_fixture()
    assert {obs["question_rule_profile"] for obs in [tr["stages"][0]["detail"] for tr in t.values()]} == {"goal_single", "field_list"}
    o = build_comparison_report(c, a, b, t)
    assert o["incomparable_reason"] == []
    assert o["attribution_conflicts"] == []
    validate_comparison_report(o, c, a, b)


@pytest.mark.parametrize("mode", ["rule_changed", "instance_changed", "model_changed", "cache_changed", "raw_only_changed"])
def test_a3_counterexample_variants_rejected_with_synced_trace_hash(mode):
    c, a, b, t = make_fixture()
    # 找 K6 臂 Q1 某轮
    row = next(r for r in c["rows"] if r["arm_top_k"] == 6 and r["question_id"] == "Q1")
    tid = row["trace_id"]
    tr = t[tid]
    if mode == "rule_changed":
        _obs_stage(tr)["detail"]["question_rule_profile"] = "field_list"
        _sync_canonical(c, t)
    elif mode == "instance_changed":
        _obs_stage(tr)["detail"]["app_instance_id"] = "other-experiment"
        _sync_canonical(c, t)
    elif mode == "model_changed":
        _obs_stage(tr)["detail"]["resolved_model_id"] = "other-model"
        _sync_canonical(c, t)
    elif mode == "cache_changed":
        _obs_stage(tr)["detail"]["semantic_cache_enabled"] = True
        _sync_canonical(c, t)
    elif mode == "raw_only_changed":
        # 只改原始 attempt 的观测，Trace 与 canonical 哈希不动
        ro = _attempt_obs(b, tid)
        ro["question_rule_profile"] = "field_list"

    with pytest.raises(ConversionError):
        o = build_comparison_report(c, a, b, t)
        validate_comparison_report(o, c, a, b)


def test_runtime_missing_allows_history_view_but_sets_incomparable_reason():
    c, a, b, t = make_fixture()
    row = next(r for r in c["rows"] if r["arm_top_k"] == 6 and r["question_id"] == "Q1")
    tid = row["trace_id"]
    tr = t[tid]
    tr["stages"] = [s for s in tr["stages"] if s.get("name") != "runtime_observed"]
    _sync_canonical(c, t)

    # 原始 attempt 观测仍在，Trace 缺观测 → 不抛错、validate 通过、历史可查看，但 incomparable_reason 非空
    o = build_comparison_report(c, a, b, t)
    validate_comparison_report(o, c, a, b)
    assert o["incomparable_reason"] and "缺运行时观测" in o["incomparable_reason"][0]
    assert o["conversion_metadata"]["is_clean_real"] is False


def test_coordinated_edit_of_both_trace_and_raw_still_caught_by_same_question_consistency():
    c, a, b, t = make_fixture()
    # 攻击者同时改 Trace 和原始 attempt 的 Q1 K6 某一轮规则/生效模板哈希，并同步 canonical 哈希
    row = next(r for r in c["rows"] if r["arm_top_k"] == 6 and r["question_id"] == "Q1")
    tid = row["trace_id"]
    _obs_stage(t[tid])["detail"]["question_rule_profile"] = "field_list"
    _obs_stage(t[tid])["detail"]["effective_prompt_template_sha256"] = "f" * 64
    ro = _attempt_obs(b, tid)
    ro["question_rule_profile"] = "field_list"
    ro["effective_prompt_template_sha256"] = "f" * 64
    _sync_canonical(c, t)

    o = build_comparison_report(c, a, b, t)
    assert o["attribution_conflicts"]
    with pytest.raises(ConversionError):
        validate_comparison_report(o, c, a, b)
