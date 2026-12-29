"""A2：60 单元离线确定性模拟演练测试（review-ea42911 A2）。

覆盖：冻结预登记只读校验、冻结执行顺序与计划分母、预声明异常注入与守卫（实例切换/规则哈希漂移/失败/缺轮）、
多来源题双来源同时命中、盲包匿名性、封存后揭盲协议、计划指标与并报口径。
"""

from __future__ import annotations

import hashlib
import inspect
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import m3_independent_validation_drill as drill  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "m3_independent_validation_prereg_v1.json"
EXPECTED_LF_SHA256 = "adf9f3510c971173e7a1dbbafad27ca6b20e52008ee60a801f33e0708a6a403b"


def _dump(obj) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def test_frozen_prereg_read_only_and_hash_checked(tmp_path):
    before = FIXTURE.read_bytes()
    assert hashlib.sha256(before.replace(b"\r\n", b"\n")).hexdigest() == EXPECTED_LF_SHA256
    assert drill.FROZEN_LF_SHA256 == EXPECTED_LF_SHA256

    prereg, lf_sha = drill.load_frozen_prereg()
    assert lf_sha == EXPECTED_LF_SHA256
    assert prereg["collection_allowed_now"] is False
    assert prereg["status"] == "frozen_design_only_no_collection"

    # 副本被篡改任何字节（题库/顺序/评分依据）都会因 LF SHA-256 不匹配被拒绝
    tampered_data = json.loads(before.replace(b"\r\n", b"\n").decode("utf-8"))
    tampered_data["questions"][0]["question"] += "（篡改）"
    tampered = tmp_path / "tampered.json"
    tampered.write_bytes(_dump(tampered_data))
    with pytest.raises(drill.DrillError):
        drill.load_frozen_prereg(tampered)

    archive = drill.run_drill()
    assert archive["drill-manifest.json"]["frozen_prereg"]["lf_sha256"] == EXPECTED_LF_SHA256
    assert archive["unit-records.json"]["frozen_lf_sha256"] == EXPECTED_LF_SHA256
    assert archive["metrics-report.json"]["prereg"]["collection_allowed_now_in_frozen_file"] is False
    # 原件未被修改
    assert FIXTURE.read_bytes() == before


def test_drill_deterministic_cli_bytes_and_frozen_order(tmp_path):
    first = drill.run_drill()
    second = drill.run_drill()
    assert sorted(first) == sorted(second) == [
        "blind-mapping.json",
        "blind-packet.json",
        "drill-manifest.json",
        "manual-labels-seal.json",
        "manual-labels.json",
        "metrics-report.json",
        "unblinded-labels.json",
        "unit-records.json",
    ]
    for name in sorted(first):
        assert drill.dump_json_bytes(first[name]) == drill.dump_json_bytes(second[name]), name

    out1, out2 = tmp_path / "run1", tmp_path / "run2"
    assert drill.main(["--out", str(out1)]) == 0
    assert drill.main(["--out", str(out2)]) == 0
    names = sorted(p.name for p in out1.iterdir())
    assert names == sorted(first)
    for name in names:
        b1 = (out1 / name).read_bytes()
        assert b1 == (out2 / name).read_bytes()
        assert b1 == drill.dump_json_bytes(first[name])
    manifest = first["drill-manifest.json"]
    for name, digest in manifest["files_sha256"].items():
        assert hashlib.sha256((out1 / name).read_bytes()).hexdigest() == digest

    prereg, _ = drill.load_frozen_prereg()
    unit_doc = first["unit-records.json"]
    units = unit_doc["units"]
    assert len(units) == 60
    assert [u["sequence"] for u in units] == list(range(1, 61))
    for unit, step in zip(units, prereg["design"]["execution_order"]):
        assert (
            unit["sequence"],
            unit["pair_id"],
            unit["question_id"],
            unit["arm_top_k"],
            unit["round"],
        ) == (
            step["sequence"],
            step["pair_id"],
            step["question_id"],
            step["arm_top_k"],
            step["round"],
        )
        assert unit["planned"] is True
        assert unit["planned_denominator_retained"] is True
    assert unit_doc["simulated"] is True
    assert unit_doc["real_collection_performed"] is False
    assert unit_doc["network_used"] is False

    assert manifest["status_counts"] == {"completed": 54, "failed": 1, "guard_rejected": 3, "not_run": 2}
    assert sum(manifest["status_counts"].values()) == 60
    assert manifest["planned_units"] == 60

    cov = first["metrics-report.json"]["coverage"]
    assert cov["overall"] == {
        "planned_units": 60,
        "attempted_units": 58,
        "completed_units": 54,
        "failed_units": 1,
        "guard_rejected_units": 3,
        "not_run_units": 2,
        "coverage": {
            "planned_coverage_completed_over_planned": 0.9,
            "attempted_coverage_over_planned": 0.966667,
            "completion_rate_over_attempted": 0.931034,
        },
        "anomaly": {
            "anomaly_units": 4,
            "anomaly_rate_over_planned": 0.066667,
            "anomaly_rate_over_attempted": 0.068966,
        },
        "not_run_rate_over_planned": 0.033333,
    }
    assert cov["arms"]["3"] == {
        "planned_units": 30,
        "attempted_units": 29,
        "completed_units": 28,
        "failed_units": 0,
        "guard_rejected_units": 1,
        "not_run_units": 1,
        "coverage": {
            "planned_coverage_completed_over_planned": 0.933333,
            "attempted_coverage_over_planned": 0.966667,
            "completion_rate_over_attempted": 0.965517,
        },
        "anomaly": {
            "anomaly_units": 1,
            "anomaly_rate_over_planned": 0.033333,
            "anomaly_rate_over_attempted": 0.034483,
        },
        "not_run_rate_over_planned": 0.033333,
    }
    assert cov["arms"]["6"] == {
        "planned_units": 30,
        "attempted_units": 29,
        "completed_units": 26,
        "failed_units": 1,
        "guard_rejected_units": 2,
        "not_run_units": 1,
        "coverage": {
            "planned_coverage_completed_over_planned": 0.866667,
            "attempted_coverage_over_planned": 0.966667,
            "completion_rate_over_attempted": 0.896552,
        },
        "anomaly": {
            "anomaly_units": 3,
            "anomaly_rate_over_planned": 0.1,
            "anomaly_rate_over_attempted": 0.103448,
        },
        "not_run_rate_over_planned": 0.033333,
    }
    # 未运行单元逐条单列（不补跑、不换题、不从分母剔除）
    assert cov["not_run_units"] == [
        {
            "sequence": 58,
            "pair_id": "r3-CR-1",
            "question_id": "CR-1",
            "arm_top_k": 6,
            "round": 3,
            "status": "not_run",
            "reason_code": "not_attempted",
        },
        {
            "sequence": 59,
            "pair_id": "r3-MS-2",
            "question_id": "MS-2",
            "arm_top_k": 3,
            "round": 3,
            "status": "not_run",
            "reason_code": "not_attempted",
        },
    ]


def test_scenario_injections_and_guards():
    archive = drill.run_drill()
    units = {u["sequence"]: u for u in archive["unit-records.json"]["units"]}

    assert {s for s, u in units.items() if u["status"] == "not_run"} == {58, 59}
    for seq in (58, 59):
        u = units[seq]
        assert u["attempts"] == []
        assert u["runtime_observed"] is None
        assert u["reviewable"] is False
        assert u["reason_code"] == "not_attempted"

    u30 = units[30]
    assert (u30["status"], u30["reason_code"], u30["pair_id"], u30["question_id"], u30["arm_top_k"], u30["round"]) == (
        "failed",
        "simulated_http_503_timeout",
        "r2-AS-2",
        "AS-2",
        6,
        2,
    )
    assert u30["attempts"][0]["outcome"] == "failed"
    assert u30["runtime_observed"] is None
    assert u30["reviewable"] is False

    for seq in (23, 24):
        u = units[seq]
        assert u["status"] == "guard_rejected"
        assert u["guard_reasons"] == ["instance_mismatch"]
        assert u["expected_instance_id"] == drill.EXPECTED_INSTANCE_ID == "m3-ind-sim-A"
        assert u["runtime_observed"]["app_instance_id"] == drill.SWITCHED_INSTANCE_ID == "m3-ind-sim-B"
        assert u["attempts"][0]["outcome"] == "guard_rejected"
        assert u["reviewable"] is False
    assert (units[23]["question_id"], units[23]["arm_top_k"]) == ("MS-2", 6)
    assert (units[24]["question_id"], units[24]["arm_top_k"]) == ("MS-2", 3)

    u45 = units[45]
    assert u45["status"] == "guard_rejected"
    assert u45["guard_reasons"] == ["rule_hash_mismatch"]
    assert u45["pair_id"] == "r3-CR-2" and u45["arm_top_k"] == 6
    assert u45["runtime_observed"]["effective_prompt_template_sha256"] != u45["expected_effective_prompt_template_sha256"]
    assert u45["runtime_observed"]["app_instance_id"] == drill.EXPECTED_INSTANCE_ID

    completed = [u for u in units.values() if u["status"] == "completed"]
    assert len(completed) == 54
    for u in completed:
        obs = u["runtime_observed"]
        assert obs["app_instance_id"] == drill.EXPECTED_INSTANCE_ID
        assert obs["semantic_cache_enabled"] is False
        assert obs["resolved_model_id"] == "qwen35-4b"
        assert obs["effective_prompt_template_sha256"] == u["expected_effective_prompt_template_sha256"]
        assert u["attempts"][0]["runtime_observed"] == obs
        assert u["attempts"][0]["outcome"] == "completed"
        assert u["reviewable"] is True

    # 同一冻结题目的生效规则哈希跨臂跨轮一致，不同题目各不相同
    per_question = {}
    for u in units.values():
        per_question.setdefault(u["question_id"], set()).add(u["expected_effective_prompt_template_sha256"])
    assert len(per_question) == 10
    assert all(len(v) == 1 for v in per_question.values())
    assert len({next(iter(v)) for v in per_question.values()}) == 10


def test_multi_source_questions_require_both_sources_and_fact_phrases():
    archive = drill.run_drill()
    units = list(archive["unit-records.json"]["units"])
    prereg, _ = drill.load_frozen_prereg()
    qmap = {q["id"]: q for q in prereg["questions"]}
    ms1 = qmap["MS-1"]
    assert ms1["required_citation_chunk_indices"] == [1, 22]
    assert [fc["phrase"] for fc in ms1["fact_checks"] if fc["source_chunk_index"] == 1]
    assert [fc["phrase"] for fc in ms1["fact_checks"] if fc["source_chunk_index"] == 22]

    labels = {r["sequence"]: r for r in archive["unblinded-labels.json"]["records"]}
    # 臂 3 的 MS-1 三轮仅命中/引用切片 1，目标切片 22 未进入 kb_results：strict 不得判 correct
    baseline_units = [u for u in units if u["question_id"] == "MS-1" and u["arm_top_k"] == 3]
    assert len(baseline_units) == 3
    for u in baseline_units:
        assert u["status"] == "completed"
        assert [c["chunk_index"] for c in u["attempts"][0]["citations_resolved"]] == [1]
        assert drill._citation_strict_ok(ms1, u) is False
        assert drill._target_recall_ok(ms1, u) is False
        assert labels[u["sequence"]]["label"] == "partial"
        assert "missing_required_fact" in labels[u["sequence"]]["flags"]
        assert "citation_unsupported" in labels[u["sequence"]]["flags"]

    # 臂 6 首两轮同时引用切片 1 与 22，且两个来源正文分别包含对应事实短语 → correct
    variant_units = {u["round"]: u for u in units if u["question_id"] == "MS-1" and u["arm_top_k"] == 6}
    for rnd in (1, 2):
        u = variant_units[rnd]
        att = u["attempts"][0]
        assert sorted(c["chunk_index"] for c in att["citations_resolved"]) == [1, 22]
        texts = {c["chunk_index"]: c["text"] for c in att["citations_resolved"]}
        for fc in ms1["fact_checks"]:
            assert fc["phrase"] in texts[fc["source_chunk_index"]]
        assert drill._citation_strict_ok(ms1, u) is True
        assert labels[u["sequence"]]["label"] == "correct"
        assert labels[u["sequence"]]["flags"] == []
    # 第 3 轮检索同时命中两个来源，但只引用切片 1 → 仍为 partial（必须双来源同时满足）
    u3 = variant_units[3]
    assert [c["chunk_index"] for c in u3["attempts"][0]["citations_resolved"]] == [1]
    assert drill._target_recall_ok(ms1, u3) is True
    assert drill._citation_strict_ok(ms1, u3) is False
    assert labels[u3["sequence"]]["label"] == "partial"

    # MS-2 同样要求切片 32 与 34 双来源同时命中
    ms2 = qmap["MS-2"]
    assert ms2["required_citation_chunk_indices"] == [32, 34]
    ms2_variants = {u["round"]: u for u in units if u["question_id"] == "MS-2" and u["arm_top_k"] == 6}
    assert labels[ms2_variants[1]["sequence"]]["label"] == "correct"
    # 第 3 轮引用齐全但最后一个来源缺少事实短语 → partial
    assert labels[ms2_variants[3]["sequence"]]["label"] == "partial"
    assert "missing_required_fact" in labels[ms2_variants[3]["sequence"]]["flags"]


def test_blind_packet_is_anonymous_and_independent_of_execution_order():
    archive = drill.run_drill()
    packet = archive["blind-packet.json"]
    mapping_doc = archive["blind-mapping.json"]
    mapping = mapping_doc["mapping"]
    assert mapping_doc["secret"] is True

    drill.assert_blind_packet_clean(packet, mapping)
    blob = drill.canonical_json_bytes(packet).decode("utf-8").lower()
    for token in (
        "arm",
        "top_k",
        "pair_id",
        "sequence",
        "trace_id",
        "rank",
        "round",
        "expected_instance",
        "m3-ind-sim",
        ".json",
        "\\",
        "/",
    ):
        assert token not in blob, token
    assert all(set(item) == {"blind_id", "question", "reviewable", "answer", "citations"} for item in packet["items"])
    assert all(set(c) == {"index", "chunk_index", "text"} for item in packet["items"] for c in item["citations"])

    # 60 个计划单元全覆盖：mapping 是执行顺序的一个双射排列
    assert sorted(mapping) == [f"B{i:03d}" for i in range(1, 61)]
    assert sorted(m["sequence"] for m in mapping.values()) == list(range(1, 61))
    assert len({(m["pair_id"], m["arm_top_k"]) for m in mapping.values()}) == 60
    # blind 顺序独立于原始执行顺序，且不与臂标签单调相关
    seqs = [mapping[b]["sequence"] for b in sorted(mapping)]
    arms = [mapping[b]["arm_top_k"] for b in sorted(mapping)]
    assert seqs != sorted(seqs) and seqs != sorted(seqs, reverse=True)
    assert arms != sorted(arms) and arms != sorted(arms, reverse=True)
    # 固定种子可复现，非同一种子结果不同
    prereg, _ = drill.load_frozen_prereg()
    assert drill.build_blind_mapping(prereg["design"]["execution_order"]) == mapping
    assert drill.build_blind_mapping(prereg["design"]["execution_order"], seed=1) != mapping

    # 6 个不可评审盲包条目无回答、无引用，且只通过 secret mapping 才能关联到未完成单元
    non_reviewable = [i for i in packet["items"] if not i["reviewable"]]
    assert len(non_reviewable) == 6
    assert all(i["answer"] is None and i["citations"] == [] for i in non_reviewable)
    units_by_seq = {u["sequence"]: u for u in archive["unit-records.json"]["units"]}
    non_seq = sorted(mapping[i["blind_id"]]["sequence"] for i in non_reviewable)
    assert non_seq == sorted(s for s, u in units_by_seq.items() if u["status"] != "completed")
    reviewable = [i for i in packet["items"] if i["reviewable"]]
    assert len(reviewable) == 54
    assert all(isinstance(i["answer"], str) and i["answer"] for i in reviewable)

    # 泄密自检：额外字段或文本夹带臂/TOP_K 都会触发拦截
    leaked = json.loads(json.dumps(packet))
    leaked["items"][0]["arm_top_k"] = 3
    with pytest.raises(drill.BlindProtocolError):
        drill.assert_blind_packet_clean(leaked)
    leaked_text = json.loads(json.dumps(packet))
    for item in leaked_text["items"]:
        if item["reviewable"]:
            item["answer"] += "（TOP_K=6）"
            break
    with pytest.raises(drill.BlindProtocolError):
        drill.assert_blind_packet_clean(leaked_text)


def test_blind_review_seal_and_unblind_protocol():
    archive = drill.run_drill()
    prereg, _ = drill.load_frozen_prereg()
    packet = archive["blind-packet.json"]
    mapping = archive["blind-mapping.json"]["mapping"]
    units = archive["unit-records.json"]["units"]
    manual_doc = archive["manual-labels.json"]
    manual_bytes = _dump(manual_doc)
    seal = archive["manual-labels-seal.json"]

    # 盲评标签只按 blind_id 记录，不含臂/题号/pair/顺序
    labels = manual_doc["labels"]
    assert manual_doc["blind_only"] is True
    assert set(labels) == set(mapping)
    manual_blob = drill.canonical_json_bytes(manual_doc).decode("utf-8").lower()
    for token in ("arm_top_k", "pair_id", "sequence", "top_k", "m3-ind-sim"):
        assert token not in manual_blob

    # 封存绑定 manual_labels.json 字节 SHA-256 与计数
    assert seal["sealed"] is True
    assert seal["manual_labels_sha256"] == hashlib.sha256(manual_bytes).hexdigest()
    assert (seal["planned_units"], seal["reviewable_units"], seal["non_reviewable_units"]) == (60, 54, 6)

    # 未封存不得揭盲
    with pytest.raises(drill.BlindProtocolError):
        drill.unblind_labels(mapping, manual_bytes, None)
    # 封存后篡改任意标签字节不得揭盲
    tampered = manual_bytes.replace("correct".encode("utf-8"), "partial".encode("utf-8"), 1)
    assert tampered != manual_bytes
    with pytest.raises(drill.BlindProtocolError):
        drill.unblind_labels(mapping, tampered, seal)
    # seal 哈希被改或 sealed 标志为 false 同样拒绝
    bad_hash = dict(seal, manual_labels_sha256="0" * 64)
    with pytest.raises(drill.BlindProtocolError):
        drill.unblind_labels(mapping, manual_bytes, bad_hash)
    unsealed = dict(seal, sealed=False)
    with pytest.raises(drill.BlindProtocolError):
        drill.unblind_labels(mapping, manual_bytes, unsealed)

    # 正常封存后揭盲：60 条按原 sequence 还原，6 条不可评审无标签
    records, meta = drill.unblind_labels(mapping, manual_bytes, seal)
    assert len(records) == 60
    assert [r["sequence"] for r in records] == list(range(1, 61))
    assert meta["unblinded_after_seal"] is True
    assert meta["manual_labels_sha256"] == seal["manual_labels_sha256"]
    assert sum(1 for r in records if r["reviewable"]) == 54
    for r in records:
        if r["reviewable"]:
            assert r["label"] in ("correct", "partial", "incorrect")
        else:
            assert r["label"] is None and r["flags"] == []
    # 揭盲后的标签与盲评文档逐 blind_id 一致
    for r in records:
        assert labels[r["blind_id"]]["reviewable"] is r["reviewable"]
        assert labels[r["blind_id"]]["label"] == r["label"]

    # 即使同时伪造标签与重算 seal，未完成单元带标签仍会被指标计算一致性校验拦截
    forged_doc = json.loads(manual_bytes.decode("utf-8"))
    non_id = next(i["blind_id"] for i in packet["items"] if not i["reviewable"])
    forged_doc["labels"][non_id] = {"reviewable": True, "label": "correct", "flags": []}
    forged_bytes = _dump(forged_doc)
    forged_seal = drill.seal_manual_labels(forged_bytes, prereg)
    forged_records, _ = drill.unblind_labels(mapping, forged_bytes, forged_seal)
    with pytest.raises(drill.DrillError):
        drill.compute_metrics(prereg, units, forged_records)


def test_metrics_exact_values_and_predeclared_reporting_policy():
    archive = drill.run_drill()
    report = archive["metrics-report.json"]
    assert report["simulated"] is True
    assert report["real_collection_performed"] is False
    assert report["prereg"] == {
        "prereg_id": "m3-ind-val-2026-12-29-v1",
        "frozen_lf_sha256": EXPECTED_LF_SHA256,
        "collection_allowed_now_in_frozen_file": False,
    }

    policies = report["predeclared_policies"]
    assert "单列" in policies["not_run_policy"] and "计划分母" in policies["not_run_policy"]
    assert "并报" in policies["coverage_and_anomaly_reporting"]
    assert "attempted" in policies["coverage_and_anomaly_reporting"]
    assert "planned" in policies["coverage_and_anomaly_reporting"]
    assert "盲" in policies["blind_review_protocol"] and "SHA-256" in policies["blind_review_protocol"]
    assert "不补跑" in policies["stopping_rule"]
    assert set(policies) == {
        "not_run_policy",
        "non_completed_label_policy",
        "coverage_and_anomaly_reporting",
        "blind_review_protocol",
        "stopping_rule",
    }

    met = report["metrics"]
    assert met["correct_refusal_rate"] == {
        "3": {"numerator": 10, "denominator": 12, "rate": 0.833333},
        "6": {"numerator": 9, "denominator": 12, "rate": 0.75},
    }
    assert met["false_affirmation_rate"] == {
        "3": {"numerator": 2, "denominator": 12, "rate": 0.166667},
        "6": {"numerator": 1, "denominator": 12, "rate": 0.083333},
    }
    assert met["citation_support_strict_rate"] == {
        "3": {"numerator": 10, "denominator": 18, "rate": 0.555556},
        "6": {"numerator": 14, "denominator": 18, "rate": 0.777778},
    }
    assert met["foreign_contamination_rate"] == {
        "3": {"numerator": 1, "denominator": 6, "rate": 0.166667},
        "6": {"numerator": 0, "denominator": 6, "rate": 0.0},
    }
    for arm, expected_num in (("3", 13), ("6", 16)):
        recall = met["target_recall_at_k"][arm]
        assert recall["numerator"] == expected_num
        assert recall["denominator"] == 18
        assert recall["rate"] == round(expected_num / 18, 6)
        assert "note" in recall
    assert met["paired_discordant_counts"] == {
        "pairs": 30,
        "baseline_correct_variant_not": 2,
        "variant_correct_baseline_not": 5,
        "n_discordant": 7,
        "exact_binomial_two_sided_p": 0.453125,
        "note": met["paired_discordant_counts"]["note"],
    }

    zero_not_assessed = {"failed": 0, "guard_rejected": 0, "not_run": 0}
    expected_by_category = {
        "3": {
            "missing_evidence": {"correct": 5, "partial": 0, "incorrect": 1, "not_assessed": dict(zero_not_assessed), "planned_denominator": 6},
            "adjacent_stage": {"correct": 4, "partial": 2, "incorrect": 0, "not_assessed": dict(zero_not_assessed), "planned_denominator": 6},
            "paraphrase": {"correct": 5, "partial": 1, "incorrect": 0, "not_assessed": dict(zero_not_assessed), "planned_denominator": 6},
            "multi_source_facts": {
                "correct": 1,
                "partial": 3,
                "incorrect": 0,
                "not_assessed": {"failed": 0, "guard_rejected": 1, "not_run": 1},
                "planned_denominator": 6,
            },
            "correct_refusal": {"correct": 5, "partial": 0, "incorrect": 1, "not_assessed": dict(zero_not_assessed), "planned_denominator": 6},
        },
        "6": {
            "missing_evidence": {"correct": 6, "partial": 0, "incorrect": 0, "not_assessed": dict(zero_not_assessed), "planned_denominator": 6},
            "adjacent_stage": {
                "correct": 5,
                "partial": 0,
                "incorrect": 0,
                "not_assessed": {"failed": 1, "guard_rejected": 0, "not_run": 0},
                "planned_denominator": 6,
            },
            "paraphrase": {"correct": 6, "partial": 0, "incorrect": 0, "not_assessed": dict(zero_not_assessed), "planned_denominator": 6},
            "multi_source_facts": {
                "correct": 3,
                "partial": 2,
                "incorrect": 0,
                "not_assessed": {"failed": 0, "guard_rejected": 1, "not_run": 0},
                "planned_denominator": 6,
            },
            "correct_refusal": {
                "correct": 3,
                "partial": 0,
                "incorrect": 1,
                "not_assessed": {"failed": 0, "guard_rejected": 1, "not_run": 1},
                "planned_denominator": 6,
            },
        },
    }
    assert met["strict_correct_by_category"] == expected_by_category
    for arm, expected_correct_total in (("3", 20), ("6", 23)):
        total = 0
        for cell in met["strict_correct_by_category"][arm].values():
            covered = cell["correct"] + cell["partial"] + cell["incorrect"] + sum(cell["not_assessed"].values())
            assert covered == cell["planned_denominator"] == 6
            total += cell["correct"]
        assert total == expected_correct_total


def test_drill_is_offline_and_never_claims_real_collection():
    source = inspect.getsource(drill)
    for banned in (
        "import requests",
        "import httpx",
        "import urllib",
        "import socket",
        "import subprocess",
        "http://",
        "https://",
        "openai",
        "ollama",
    ):
        assert banned not in source, banned

    archive = drill.run_drill()
    manifest = archive["drill-manifest.json"]
    assert manifest["simulated"] is True
    assert manifest["real_collection_performed"] is False
    assert manifest["network_used"] is False
    assert manifest["collection_allowed_now"] is False
    assert manifest["blind_packet_clean"] is True
    assert manifest["unblind_requires_seal"] is True
    assert manifest["deterministic"] is True
    assert manifest["status_counts"] == {"completed": 54, "failed": 1, "guard_rejected": 3, "not_run": 2}
    assert archive["metrics-report.json"]["real_collection_performed"] is False
    assert archive["unit-records.json"]["real_collection_performed"] is False