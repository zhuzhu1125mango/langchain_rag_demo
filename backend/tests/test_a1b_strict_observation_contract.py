"""A1b（review-ea42911）：版本化严格观测契约与四类反例（整批缺失模板哈希、空哈希、
登记实例与运行实例不一致、登记模型与运行身份映射），以及旧 A3 历史查看模式。"""

from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from convert_m3_04b_to_comparison import (  # noqa: E402
    CONTRACT_HISTORY_VIEW,
    CONTRACT_STRICT,
    ConversionError,
    HISTORY_VIEW_CONTRACT_VERSION,
    STRICT_CONTRACT_VERSION,
    build_comparison_report,
    main as adapter_main,
    validate_comparison_report,
)
from test_m3_04b_comparison_adapter import (  # noqa: E402
    APP_MODEL_ID,
    FIXTURE_INSTANCE_ID,
    UPSTREAM_MODEL_NAME,
    _canonical_trace_sha,
    _dict_digest,
    make_fixture,
)


def _sync(c: dict, t: dict, a: dict, b: dict) -> dict:
    c["inputs"]["trace_dumps_canonical_sha256"] = {k: _canonical_trace_sha(v) for k, v in t.items()}
    hashes = {str(i["arm_top_k"]): _dict_digest(i) for i in (a, b)}
    for f in c["inputs"]["raw_files"]:
        f["sha256"] = hashes[str(f["arm_top_k"])]
    return hashes


def _build(c: dict, a: dict, b: dict, t: dict, **kwargs):
    hashes = _sync(c, t, a, b)
    return build_comparison_report(
        c, a, b, t, raw_hashes=hashes, corrected_hash=_dict_digest(c), **kwargs
    )


def _obs_pair(arm: dict, t: dict, qid: str, rnd: int):
    for call in arm["calls"]:
        if call["question_id"] == qid and call["round"] == rnd:
            att = call["attempts"][0]
            return att, att["runtime_observed"], t[att["trace_id"]]["stages"][0]["detail"]
    raise AssertionError(f"unit not found: {qid} r{rnd}")


def _strip_eff_hash_all(c: dict, a: dict, b: dict, t: dict) -> None:
    for arm in (a, b):
        for call in arm["calls"]:
            att = call["attempts"][0]
            att["runtime_observed"].pop("effective_prompt_template_sha256", None)
            t[att["trace_id"]]["stages"][0]["detail"].pop("effective_prompt_template_sha256", None)


def test_clean_strict_fixture_contract_versioned_and_registry_mapped():
    c, a, b, t = make_fixture()
    o = _build(c, a, b, t)
    assert o["conversion_metadata"]["converter_version"] == "m3-04b-comparison-v3"
    assert o["contract_version"] == STRICT_CONTRACT_VERSION == "m3-04b-strict-observation-contract-v3"
    assert o["view_mode"] == "strict"
    assert o["conversion_metadata"]["view_mode"] == "strict"
    assert o["conversion_metadata"]["is_clean_real"] is True
    assert o["incomparable_reason"] == [] and o["attribution_conflicts"] == []
    obs = o["conversion_metadata"]["observed_runtime"]
    assert obs["status"] == "trace_and_raw_observed"
    assert obs["registered_instance_id"] == FIXTURE_INSTANCE_ID
    assert obs["preflight_instance_ids"] == [FIXTURE_INSTANCE_ID]
    assert obs["app_instance_ids"] == [FIXTURE_INSTANCE_ID]
    by_q = obs["effective_prompt_template_sha256_by_question"]
    assert set(by_q) == {"Q1", "Q2"}
    assert all(len(v) == 1 and len(v[0]) == 64 for v in by_q.values())
    reg = o["model_registry_verification"]
    # 应用内 ID qwen35-4b 与上游 qwen3.5-4b 不是字面相等，必须经冻结注册表映射
    assert reg["status"] == "mapped"
    assert reg["resolved_runtime_model_id"] == APP_MODEL_ID == "qwen35-4b"
    assert reg["registered_upstream_model"] == UPSTREAM_MODEL_NAME == "qwen3.5-4b"
    assert reg["declared_model"] == UPSTREAM_MODEL_NAME
    assert reg["answer_route_primary"] == APP_MODEL_ID
    assert reg["matched_route"] == "answer"
    validate_comparison_report(o, c, a, b)


def test_a1b_counterexample_batch_missing_effective_template_hash_viewable_but_not_attributable():
    c, a, b, t = make_fixture()
    _strip_eff_hash_all(c, a, b, t)
    o = _build(c, a, b, t)
    # 缺失可看：构建与 validate 均不抛错；但绝不允许归因为干净真实
    validate_comparison_report(o, c, a, b)
    assert o["conversion_metadata"]["is_clean_real"] is False
    assert o["attribution_conflicts"] == []
    assert o["incomparable_reason"]
    joined = "；".join(o["incomparable_reason"])
    assert "严格契约证据不足" in joined and "effective_prompt_template_sha256" in joined
    # 计数：12 个计划单元两侧都没有生效模板哈希
    assert "（12 项）" in joined
    assert o["conversion_metadata"]["observed_runtime"]["effective_prompt_template_sha256_by_question"] == {}


def test_a1b_counterexample_blank_hash_on_both_sides_does_not_skip_check():
    c, a, b, t = make_fixture()
    _, raw_obs, trace_obs = _obs_pair(b, t, "Q1", 1)
    raw_obs["effective_prompt_template_sha256"] = ""
    trace_obs["effective_prompt_template_sha256"] = ""
    o = _build(c, a, b, t)
    validate_comparison_report(o, c, a, b)
    assert o["conversion_metadata"]["is_clean_real"] is False
    assert o["attribution_conflicts"] == []
    assert any("非完整 64 位小写十六进制" in x and "arm=6 Q1 r1" in x for x in o["incomparable_reason"])


def test_a1b_short_or_malformed_hash_on_one_side_is_gap_not_skip():
    c, a, b, t = make_fixture()
    short = "ab" * 16  # 32 位，非 64 位；整题 Q2 两侧一致地写成短哈希，专测格式校验而非同题冲突
    for arm in (a, b):
        for call in arm["calls"]:
            if call["question_id"] == "Q2":
                att = call["attempts"][0]
                att["runtime_observed"]["effective_prompt_template_sha256"] = short
                t[att["trace_id"]]["stages"][0]["detail"]["effective_prompt_template_sha256"] = short
    o = _build(c, a, b, t)
    validate_comparison_report(o, c, a, b)
    assert o["conversion_metadata"]["is_clean_real"] is False
    assert any("严格契约证据不足（6 项）" in x for x in o["incomparable_reason"])
    assert any("arm=3 Q2 r2" in x for x in o["incomparable_reason"])


def test_a1b_effective_hash_raw_trace_conflict_is_rejected():
    c, a, b, t = make_fixture()
    call = next(x for x in b["calls"] if x["question_id"] == "Q1" and x["round"] == 2)
    call["attempts"][0]["runtime_observed"]["effective_prompt_template_sha256"] = "e" * 64
    o = _build(c, a, b, t)
    assert any("effective_prompt_template_sha256" in x for x in o["attribution_conflicts"])
    with pytest.raises(ConversionError):
        validate_comparison_report(o, c, a, b)


def test_a1b_counterexample_plan_instance_vs_observed_instance_rejected():
    c, a, b, t = make_fixture()
    # 1) 仅登记计划实例改成另一个实例（其余证据仍一致）→ 预检/登记与计划不符，冲突拒绝
    for arm in (a, b):
        arm["environment"]["expected_instance_id"] = "expected-other"
    o = _build(c, a, b, t)
    assert o["conversion_metadata"]["is_clean_real"] is False
    assert any("expected_instance_id" in x and "exp-fixture-1" in x for x in o["attribution_conflicts"])
    with pytest.raises(ConversionError):
        validate_comparison_report(o, c, a, b)

    # 2) 计划（登记/缓存策略/预检/每轮守卫）全部指向另一个实例，而 Trace 与 raw 观测仍是原实例
    c, a, b, t = make_fixture()
    for arm in (a, b):
        arm["environment"]["expected_instance_id"] = "expected-other"
        arm["cache_policy"]["expected_instance_id"] = "expected-other"
        arm["cache_policy"]["preflight_health"]["app_instance_id"] = "expected-other"
        for call in arm["calls"]:
            call["attempts"][0]["guard_preflight"]["app_instance_id"] = "expected-other"
    o = _build(c, a, b, t)
    assert any("登记实例与运行实例不一致" in x for x in o["attribution_conflicts"])
    with pytest.raises(ConversionError):
        validate_comparison_report(o, c, a, b)

    # 3) 预检 guard_preflight 实例与登记不一致 → 冲突拒绝
    c, a, b, t = make_fixture()
    a["calls"][0]["attempts"][0]["guard_preflight"]["app_instance_id"] = "other-instance"
    o = _build(c, a, b, t)
    assert any("guard_preflight.app_instance_id" in x for x in o["attribution_conflicts"])
    with pytest.raises(ConversionError):
        validate_comparison_report(o, c, a, b)


def test_a1b_instance_or_preflight_evidence_missing_is_gap_not_clean():
    # 预检结果缺失：可看不可归因
    c, a, b, t = make_fixture()
    a["cache_policy"].pop("preflight_health")
    b["cache_policy"].pop("preflight_health")
    o = _build(c, a, b, t)
    validate_comparison_report(o, c, a, b)
    assert o["conversion_metadata"]["is_clean_real"] is False
    assert any("preflight_health 缺失" in x for x in o["incomparable_reason"])

    # 每轮 guard_preflight 缺失：可看不可归因
    c, a, b, t = make_fixture()
    for call in a["calls"]:
        call["attempts"][0].pop("guard_preflight")
    o = _build(c, a, b, t)
    validate_comparison_report(o, c, a, b)
    assert o["conversion_metadata"]["is_clean_real"] is False
    assert sum("guard_preflight 预检结果" in x for x in o["incomparable_reason"]) == 1

    # 登记实例字段整体缺失：可看不可归因
    c, a, b, t = make_fixture()
    a["environment"].pop("expected_instance_id")
    b["environment"].pop("expected_instance_id")
    o = _build(c, a, b, t)
    validate_comparison_report(o, c, a, b)
    assert o["conversion_metadata"]["is_clean_real"] is False
    assert any("environment.expected_instance_id 缺失" in x for x in o["incomparable_reason"])


def test_a1b_counterexample_registered_model_vs_runtime_identity_mapping():
    # 1) 运行身份是未登记的模型 ID → 无法映射，冲突拒绝
    c, a, b, t = make_fixture()
    for arm in (a, b):
        for call in arm["calls"]:
            att = call["attempts"][0]
            att["runtime_observed"]["resolved_model_id"] = "some-other-model"
            t[att["trace_id"]]["stages"][0]["detail"]["resolved_model_id"] = "some-other-model"
    o = _build(c, a, b, t)
    assert o["model_registry_verification"]["status"] == "unmapped"
    assert any("不在冻结注册表 models 中" in x for x in o["attribution_conflicts"])
    with pytest.raises(ConversionError):
        validate_comparison_report(o, c, a, b)

    # 2) 直接写上游名称 qwen3.5-4b（与登记 model 字面相等，但不是注册表应用内 ID）→ 禁止字面比较，拒绝
    c, a, b, t = make_fixture()
    for arm in (a, b):
        for call in arm["calls"]:
            att = call["attempts"][0]
            att["runtime_observed"]["resolved_model_id"] = UPSTREAM_MODEL_NAME
            t[att["trace_id"]]["stages"][0]["detail"]["resolved_model_id"] = UPSTREAM_MODEL_NAME
    o = _build(c, a, b, t)
    assert o["model_registry_verification"]["status"] == "unmapped"
    assert o["attribution_conflicts"]
    with pytest.raises(ConversionError):
        validate_comparison_report(o, c, a, b)

    # 3) 登记的上游模型被改成应用内 ID（字面相等）→ 经注册表映射出的上游模型与登记不一致，拒绝
    c, a, b, t = make_fixture()
    for arm in (a, b):
        arm["environment"]["model"] = APP_MODEL_ID
    o = _build(c, a, b, t)
    assert o["model_registry_verification"]["status"] == "model_conflict"
    assert any("登记模型与运行身份映射不一致" in x for x in o["attribution_conflicts"])
    with pytest.raises(ConversionError):
        validate_comparison_report(o, c, a, b)

    # 4) 运行身份映射到注册表里的另一个模型（embedding，不在回答路由上）→ 拒绝
    c, a, b, t = make_fixture()
    for arm in (a, b):
        for call in arm["calls"]:
            att = call["attempts"][0]
            att["runtime_observed"]["resolved_model_id"] = "qwen3-embedding-0.6b"
            t[att["trace_id"]]["stages"][0]["detail"]["resolved_model_id"] = "qwen3-embedding-0.6b"
    o = _build(c, a, b, t)
    assert o["attribution_conflicts"]
    with pytest.raises(ConversionError):
        validate_comparison_report(o, c, a, b)


def test_a1b_registry_hash_conflict_rejected_and_unavailable_registry_is_gap():
    # 传入与登记哈希不符的注册表字节 → 冲突拒绝
    c, a, b, t = make_fixture()
    o = build_comparison_report(
        c, a, b, t,
        raw_hashes=_sync(c, t, a, b), corrected_hash=_dict_digest(c),
        model_registry=b'{"models": [], "routes": {}}',
    )
    assert o["model_registry_verification"]["status"] == "conflict"
    assert any("冻结模型注册表核验失败" in x for x in o["attribution_conflicts"])
    with pytest.raises(ConversionError):
        validate_comparison_report(o, c, a, b)

    # 注册表不可读（参数类型不支持且无法从环境读取）→ 证据缺口，可看不可归因
    c, a, b, t = make_fixture()
    o = build_comparison_report(
        c, a, b, t,
        raw_hashes=_sync(c, t, a, b), corrected_hash=_dict_digest(c),
        model_registry=123,
    )
    validate_comparison_report(o, c, a, b)
    assert o["conversion_metadata"]["is_clean_real"] is False
    assert o["model_registry_verification"]["status"] == "unavailable"
    assert any("冻结模型注册表不可用" in x for x in o["incomparable_reason"])


def test_a1b_history_view_mode_is_explicit_and_never_attributable():
    # 旧形态证据（整批没有生效模板哈希）：显式历史查看模式可读可校验，但强制非干净、禁止归因
    c, a, b, t = make_fixture()
    _strip_eff_hash_all(c, a, b, t)
    o = _build(c, a, b, t, contract_mode=CONTRACT_HISTORY_VIEW)
    validate_comparison_report(o, c, a, b)
    assert o["view_mode"] == "historical_view"
    assert o["contract_version"] == HISTORY_VIEW_CONTRACT_VERSION
    assert o["conversion_metadata"]["contract_mode"] == CONTRACT_HISTORY_VIEW
    assert o["conversion_metadata"]["is_clean_real"] is False
    assert o["model_registry_verification"]["status"] == "not_checked"
    assert any("历史查看模式" in x for x in o["incomparable_reason"])
    # 即使证据本身是新形态干净证据，历史查看模式也绝不标记为干净真实
    c, a, b, t = make_fixture()
    o = _build(c, a, b, t, contract_mode=CONTRACT_HISTORY_VIEW)
    validate_comparison_report(o, c, a, b)
    assert o["conversion_metadata"]["is_clean_real"] is False
    assert any("历史查看模式" in x for x in o["incomparable_reason"])
    # 默认契约模式就是严格契约；未知模式直接拒绝
    with pytest.raises(ConversionError):
        build_comparison_report(c, a, b, t, contract_mode="legacy_loose")
    # 历史查看模式仍然保留原有冲突拒绝能力（模型/模板观测跨臂不一致）
    c, a, b, t = make_fixture()
    _, _, trace_obs_a = _obs_pair(a, t, "Q1", 1)
    _, _, trace_obs_b = _obs_pair(b, t, "Q1", 1)
    trace_obs_a["prompt_template_sha256"] = "1" * 64
    trace_obs_b["prompt_template_sha256"] = "2" * 64
    o = _build(c, a, b, t, contract_mode=CONTRACT_HISTORY_VIEW)
    assert any("多个运行模型/基础模板" in x for x in o["attribution_conflicts"])
    with pytest.raises(ConversionError):
        validate_comparison_report(o, c, a, b)


def test_a1b_validate_rejects_tampered_clean_claim_without_strict_evidence():
    c, a, b, t = make_fixture()
    o = _build(c, a, b, t)
    tampered = copy.deepcopy(o)
    tampered["model_registry_verification"]["status"] = "unmapped"
    with pytest.raises(ConversionError):
        validate_comparison_report(tampered, c, a, b)
    tampered = copy.deepcopy(o)
    tampered["conversion_metadata"]["observed_runtime"]["effective_prompt_template_sha256_by_question"] = {"Q1": [""], "Q2": [""]}
    with pytest.raises(ConversionError):
        validate_comparison_report(tampered, c, a, b)
    tampered = copy.deepcopy(o)
    tampered["conversion_contract"]["contract_version"] = "unknown-v9"
    with pytest.raises(ConversionError):
        validate_comparison_report(tampered, c, a, b)
    # 历史查看模式报告若被篡改成 is_clean_real=True → validate 拒绝
    h = _build(*make_fixture(), contract_mode=CONTRACT_HISTORY_VIEW)
    h["conversion_metadata"]["is_clean_real"] = True
    with pytest.raises(ConversionError):
        validate_comparison_report(h, c, a, b)


def test_a1b_cli_supports_contract_mode_and_model_registry(tmp_path):
    c, a, b, t = make_fixture()
    pa, pb = tmp_path / "base.json", tmp_path / "var.json"
    pa.write_text(json_dumps(a), encoding="utf-8")
    pb.write_text(json_dumps(b), encoding="utf-8")
    import hashlib

    c["inputs"]["raw_files"][0]["sha256"] = hashlib.sha256(pa.read_bytes()).hexdigest()
    c["inputs"]["raw_files"][1]["sha256"] = hashlib.sha256(pb.read_bytes()).hexdigest()
    pc = tmp_path / "corr.json"
    pc.write_text(json_dumps(c), encoding="utf-8")
    tdir = tmp_path / "traces"
    tdir.mkdir()
    for tid, tr in t.items():
        (tdir / f"{tid}.json").write_text(json_dumps(tr), encoding="utf-8")

    out_strict = tmp_path / "out-strict.json"
    assert adapter_main([
        "--corrected-report", str(pc), "--baseline-raw", str(pa), "--variant-raw", str(pb),
        "--traces-dir", str(tdir), "--out", str(out_strict), "--contract-mode", CONTRACT_STRICT,
    ]) == 0
    import json

    strict_report = json.loads(out_strict.read_text(encoding="utf-8"))
    assert strict_report["view_mode"] == "strict"
    assert strict_report["conversion_metadata"]["is_clean_real"] is True
    assert strict_report["contract_version"] == STRICT_CONTRACT_VERSION

    out_history = tmp_path / "out-history.json"
    assert adapter_main([
        "--corrected-report", str(pc), "--baseline-raw", str(pa), "--variant-raw", str(pb),
        "--traces-dir", str(tdir), "--out", str(out_history), "--contract-mode", CONTRACT_HISTORY_VIEW,
    ]) == 0
    history_report = json.loads(out_history.read_text(encoding="utf-8"))
    assert history_report["view_mode"] == "historical_view"
    assert history_report["conversion_metadata"]["is_clean_real"] is False

    out_bad_registry = tmp_path / "out-bad-registry.json"
    # 不存在的注册表路径：按文本内容处理 → 字节哈希与登记不符，validate 冲突拒绝
    with pytest.raises((ConversionError, SystemExit)):
        adapter_main([
            "--corrected-report", str(pc), "--baseline-raw", str(pa), "--variant-raw", str(pb),
            "--traces-dir", str(tdir), "--out", str(out_bad_registry), "--model-registry", str(tmp_path / "no-such-registry.json"),
        ])
    # 冲突报告先核验再落盘：不留下任何输出文件
    assert not out_bad_registry.exists()


def json_dumps(value) -> str:
    import json

    return json.dumps(value, ensure_ascii=False)