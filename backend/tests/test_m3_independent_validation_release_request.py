"""M3 真实 60 次采集放行申请测试：只读引用冻结预登记，保持未授权/未采集状态。

review-pr133-135 整改后，并按 review-pr134-135-v2 更新 A2 提交引用与授权申请绑定：
同步 A1b 合并提交、A2 最终提交与 14 文件重跑证据摘要（逐字节一致，保留原摘要）；
额外绑定盲包/受控引用映射/批次绑定/封存摘要；保留冻结 v1、题目、判据、执行顺序与授权开关不变；
申请状态与授权记录分开，granted 仍为 false。
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
FIXTURE = TESTS_DIR / "fixtures" / "m3_independent_validation_prereg_v1.json"
REQUEST = TESTS_DIR / "fixtures" / "m3_independent_validation_collection_request_v1.json"
DOC = TESTS_DIR.parents[1] / "docs" / "design" / "m3-independent-validation-collection-release-request.md"

EXPECTED_LF_SHA256 = "adf9f3510c971173e7a1dbbafad27ca6b20e52008ee60a801f33e0708a6a403b"
EXPECTED_A1B_MERGE = "3747783c850a516f7c42821b111820e8af020050"
EXPECTED_A2_COMMIT = "8da17b365fb9a0413229114e98d90bb8b10977f4"
EXPECTED_A2_MERGE_COMMIT = "d416a8eeceba70b634e6d894cb9e3ab53cd3311a"
EXPECTED_EVIDENCE_DIR = ".local/project-assistant/m3-ind-validation-drill-sim-v2-20261229"
EXPECTED_EVIDENCE_HASHES = {
    "blind-batch-binding.json": "c9a627d8b107dae5561254de524c4c0f8e6de9b4fb9991d603083e92805f9849",
    "blind-citation-map.json": "69f679c65c21d36c3e3d0b742dc2a5d75cbc657807bde9d376b5bc4c1101c1dd",
    "blind-mapping.json": "5ed7eaa43d0951745e52166e56834c26d10ffe86b8781d99e2d6f13a52087c89",
    "blind-packet.json": "2a865eb1ee1cb40afdc68419dfc31a1403f0c1a78e4047caac12c62c84d6ae01",
    "derived-strict-labels.json": "0b50f2f8a78eb0d2a223f43be5ebb16e0d259b2fad531d2a8823d8fcdb363671",
    "drill-manifest.json": "6bc30f1614538eedec0e3c23668f74d376410838c2a2003b357e9ee234766266",
    "manual-labels-seal.json": "281e51e396e6d6158b7679b9613a7577cd128d9eb74e7e2019e5a217b205aa91",
    "manual-labels.json": "4644c1949b9a2ad1bd12ed21539b89cdd982fb0e7587a83d5d0315ebe68bb2d5",
    "metrics-report.json": "fc133666fa054d456ff4980aa57b18d88f73422e050c3d02f20d130c209c8bec",
    "unblinded-labels.json": "31bbcc378e11d9605eef17de51b369e0deb351270ba87a3d7b41b169fc9f9cb7",
    "unit-records.json": "6f64728d2e3f0cfa69bbf1915c7673c477a6034d5048b8b22837f45852125825",
    "v3-full-simulation-report.json": "c6dceee54e634681ff834dad178eab0f3e082195262013f4990c8b3476b708c9",
    "v3-incomplete-report.json": "5cdc1e5dcac06bd2ea54f5552b63953c39aadf146e4e59bd58c06e478f23150c",
    "v3-joint-validation.json": "f7f658bfc490e2f87b5747ebf34aab68f8619a4bf1b350f39d674242852e97de",
}


def _canonical_sha(obj) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _load_prereg():
    raw = FIXTURE.read_bytes().replace(b"\r\n", b"\n")
    return raw, json.loads(raw.decode("utf-8"))


def test_request_is_pending_and_references_unchanged_frozen_prereg():
    before = FIXTURE.read_bytes()
    raw_lf, prereg = _load_prereg()
    req = json.loads(REQUEST.read_text(encoding="utf-8"))

    assert hashlib.sha256(raw_lf).hexdigest() == EXPECTED_LF_SHA256
    assert req["schema"] == "m3-independent-validation-collection-request-v1"
    assert req["request_id"] == "m3-ind-val-collection-request-2026-12-29-v1"
    assert req["review_round"] == "review-pr134-135-v2"
    assert req["status"] == "pending_independent_authorization"
    assert req["collection_allowed_now"] is False
    assert req["real_collection_started"] is False
    assert prereg["collection_allowed_now"] is False
    assert prereg["status"] == "frozen_design_only_no_collection"

    frozen_ref = req["prereg"]
    assert frozen_ref["prereg_id"] == prereg["prereg_id"]
    assert frozen_ref["fixture_path"] == "backend/tests/fixtures/m3_independent_validation_prereg_v1.json"
    assert frozen_ref["frozen_lf_sha256"] == EXPECTED_LF_SHA256
    assert frozen_ref["immutable_original"] is True
    assert frozen_ref["snapshot_sha256"] == prereg["snapshot_sha256"]
    assert frozen_ref["model_registry_sha256"] == prereg["model"]["model_registry_sha256"]
    assert frozen_ref["execution_order_canonical_sha256"] == _canonical_sha(prereg["design"]["execution_order"])
    assert frozen_ref["questions_canonical_sha256"] == _canonical_sha(prereg["questions"])
    assert frozen_ref["metrics_and_scoring_canonical_sha256"] == _canonical_sha(prereg["metrics_and_scoring"])

    # 申请是独立文件，不是冻结原件本身；测试前后冻结原件字节未变
    assert REQUEST.resolve() != FIXTURE.resolve()
    assert FIXTURE.read_bytes() == before
    assert json.loads(REQUEST.read_text(encoding="utf-8"))["schema"] != prereg["schema"]


def test_requested_scope_matches_frozen_design_without_modification():
    _, prereg = _load_prereg()
    req = json.loads(REQUEST.read_text(encoding="utf-8"))
    scope = req["requested_scope"]
    design = prereg["design"]
    assert scope["planned_calls_total"] == design["planned_calls_total"] == 60
    assert scope["planned_calls_per_arm"] == design["planned_calls_per_arm"] == 30
    assert scope["rounds_per_cell"] == design["rounds_per_cell"] == 3
    assert scope["questions_count"] == len(prereg["questions"]) == 10
    assert scope["baseline_arm_top_k"] == design["baseline_arm_top_k"] == 3
    assert scope["variant_arm_top_k"] == design["variant_arm_top_k"] == 6
    assert scope["single_changed_switch"] == design["single_changed_switch"] == "top_k"
    assert scope["seed"] == design["seed"] == 20261229
    assert design["repo_default_top_k_unchanged"] is True
    assert scope["repo_default_top_k_modification_allowed"] is False
    assert scope["model"]["chat_model"] == prereg["model"]["chat_model"]
    assert scope["model"]["embedding_model"] == prereg["model"]["embedding_model"]
    assert scope["model"]["model_registry_sha256"] == prereg["model"]["model_registry_sha256"]
    assert "P1-03" in scope["isolation"] and "禁止操作" in scope["isolation"]

    protocol = req["predeclared_execution_protocol"]
    assert all(
        protocol[key] is True
        for key in (
            "keep_failed_rejected_and_not_run_in_planned_denominator",
            "not_run_listed_separately",
            "coverage_and_anomaly_reported_together",
            "no_replacement_reruns_or_question_swaps",
            "blind_review_required",
            "blind_batch_binding_required",
            "blind_packet_contains_no_arm_or_rank_or_order_or_path",
            "blind_review_local_continuous_citations_and_controlled_map",
            "unblind_only_after_manual_labels_sealed_with_sha256",
            "real_citation_resolution_in_drill_and_collection",
            "derived_strict_retrieval_miss_reported_separately_from_human_labels",
            "official_v3_contract_validation_in_drill",
        )
    )
    assert set(protocol["audit_guards_required"]) == {
        "expected_instance_id",
        "semantic_cache_enabled_is_false",
        "effective_prompt_template_sha256_binding",
        "model_registry_mapping",
    }

    prereqs = req["prerequisites"]
    a1b = prereqs["a1b"]
    assert a1b["pr"] == 133
    assert a1b["commit"] == "93ff114b86016f567b1aa409de2b83831f9ca8c2"
    assert a1b["merged"] is True
    assert a1b["merge_commit"] == EXPECTED_A1B_MERGE
    a2 = prereqs["a2_drill"]
    assert a2["pr"] == 134
    assert a2["branch"] == "feat/m3-a2-validation-drill"
    assert a2["commit"] == EXPECTED_A2_COMMIT
    assert a2["merged"] is True
    assert a2["merge_commit"] == EXPECTED_A2_MERGE_COMMIT
    assert a2["base_main_commit"] == EXPECTED_A1B_MERGE
    assert a2["drill_evidence_directory"] == EXPECTED_EVIDENCE_DIR
    assert a2["simulated_only"] is True
    assert a2["real_collection_performed"] is False
    hashes = a2["drill_evidence_sha256"]
    assert hashes == EXPECTED_EVIDENCE_HASHES
    assert len(hashes) == 14
    for name, digest in hashes.items():
        assert name.endswith(".json")
        assert re.fullmatch(r"[0-9a-f]{64}", digest), name
    # 本地生成的新演练档案若存在，则文件字节哈希必须与申请逐项一致（不读取/触碰旧档案）
    archive_dir = TESTS_DIR.parents[2] / EXPECTED_EVIDENCE_DIR
    if archive_dir.is_dir():
        for name, digest in hashes.items():
            assert hashlib.sha256((archive_dir / name).read_bytes()).hexdigest() == digest, name

    binding = a2["evidence_binding"]
    assert binding["batch_id"] == "m3-ind-batch-3f1e0606fdecb4a5"
    assert binding["frozen_lf_sha256"] == EXPECTED_LF_SHA256
    assert binding["blind_batch_binding_sha256"] == hashes["blind-batch-binding.json"]
    assert binding["blind_packet_sha256"] == hashes["blind-packet.json"]
    assert binding["blind_mapping_sha256"] == hashes["blind-mapping.json"]
    assert binding["blind_citation_map_sha256"] == hashes["blind-citation-map.json"]
    assert binding["manual_labels_sha256"] == hashes["manual-labels.json"]
    assert binding["manual_labels_seal_sha256"] == hashes["manual-labels-seal.json"]
    assert binding["derived_strict_labels_sha256"] == hashes["derived-strict-labels.json"]
    assert binding["v3_joint_validation_sha256"] == hashes["v3-joint-validation.json"]
    assert re.fullmatch(r"[0-9a-f]{64}", binding["manual_labels_canonical_sha256"])


def test_authorization_record_is_not_granted_and_prohibitions_explicit():
    req = json.loads(REQUEST.read_text(encoding="utf-8"))
    auth = req["required_authorization_record"]
    assert auth["record_type"] == "independent_authorization_record"
    assert auth["granted"] is False
    assert auth["separate_file_from_frozen_prereg"] is True
    assert auth["must_reference_frozen_lf_sha256"] == EXPECTED_LF_SHA256
    assert auth["must_reference_request_id"] == req["request_id"]
    assert auth["must_reference_a2_commit"] == EXPECTED_A2_COMMIT
    assert auth["must_reference_a2_merge_commit"] == EXPECTED_A2_MERGE_COMMIT
    assert auth["must_reference_blind_batch_binding_and_citation_map_sha256"] is True
    assert auth["must_reference_drill_evidence_sha256"] is True
    assert auth["must_state_authorized_scope_and_limits"] is True
    assert auth["must_state_authorizer_identity_and_date"] is True
    assert "collection_allowed_now" in auth["note"] and "false" in auth["note"]
    assert "独立授权记录" in auth["note"] and "分文件保存" in auth["note"]
    assert req["status"] == "pending_independent_authorization"

    prohibited = set(req["prohibited_actions"])
    assert {
        "modify_frozen_prereg_original_or_any_question_scoring_or_execution_order",
        "tune_prompts_based_on_old_five_questions",
        "change_default_TOP_K",
        "hide_or_replace_failed_guard_rejected_or_not_run_units",
        "publish_formal_causal_conclusion_from_drill_simulation",
        "overwrite_previous_drill_archive_or_claim_simulated_evidence_as_real",
        "touch_p1_03_seven_day_trial_data_accounts_content_exports_or_instance",
        "start_VIS_11A_P2_plus_M4_M5_voice_or_digital_human",
    }.issubset(prohibited)

    doc = DOC.read_text(encoding="utf-8")
    assert EXPECTED_LF_SHA256 in doc
    assert "PR #133" in doc and "PR #134" in doc
    assert EXPECTED_A1B_MERGE in doc and EXPECTED_A2_COMMIT in doc and EXPECTED_A2_MERGE_COMMIT in doc
    assert "review-pr133-135" in doc and "review-pr134-135-v2" in doc
    assert "blind-batch-binding.json" in doc and "blind-citation-map.json" in doc
    assert "v3-joint-validation.json" in doc
    assert EXPECTED_EVIDENCE_HASHES["blind-packet.json"] in doc
    assert EXPECTED_EVIDENCE_HASHES["blind-citation-map.json"] in doc
    assert EXPECTED_EVIDENCE_HASHES["manual-labels.json"] in doc
    assert "放行申请" in doc and "pending_independent_authorization" in doc
    assert "collection_allowed_now = false" in doc
    assert "不按既有五题调整提示词" in doc
    assert "P1-03 七天试用" in doc
    assert "不启动 VIS-11A、P2+、M4/M5、语音与数字人" in doc
    assert "granted: true" in doc