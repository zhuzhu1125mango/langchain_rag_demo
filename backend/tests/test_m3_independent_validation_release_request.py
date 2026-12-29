"""M3 真实 60 次采集放行申请测试：只读引用冻结预登记，保持未授权/未采集状态。"""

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
            "blind_packet_contains_no_arm_or_rank_or_order_or_path",
            "unblind_only_after_manual_labels_sealed_with_sha256",
        )
    )
    assert set(protocol["audit_guards_required"]) == {
        "expected_instance_id",
        "semantic_cache_enabled_is_false",
        "effective_prompt_template_sha256_binding",
        "model_registry_mapping",
    }

    prereqs = req["prerequisites"]
    assert prereqs["a1b"]["pr"] == 133 and prereqs["a1b"]["commit"] == "93ff114"
    assert prereqs["a2_drill"]["pr"] == 134 and prereqs["a2_drill"]["commit"] == "5de8987"
    assert prereqs["a2_drill"]["simulated_only"] is True
    assert prereqs["a2_drill"]["real_collection_performed"] is False
    hashes = prereqs["a2_drill"]["drill_evidence_sha256"]
    assert len(hashes) == 6
    for name, digest in hashes.items():
        assert name.endswith(".json")
        assert re.fullmatch(r"[0-9a-f]{64}", digest), name
    assert hashes["manual-labels.json"] == "55c91ec251a025c86bd1e4fc1924a33b0c68edfc2922cf29525c411704299621"


def test_authorization_record_is_not_granted_and_prohibitions_explicit():
    req = json.loads(REQUEST.read_text(encoding="utf-8"))
    auth = req["required_authorization_record"]
    assert auth["record_type"] == "independent_authorization_record"
    assert auth["granted"] is False
    assert auth["separate_file_from_frozen_prereg"] is True
    assert auth["must_reference_frozen_lf_sha256"] == EXPECTED_LF_SHA256
    assert auth["must_reference_request_id"] == req["request_id"]
    assert auth["must_state_authorized_scope_and_limits"] is True
    assert auth["must_state_authorizer_identity_and_date"] is True
    assert "collection_allowed_now" in auth["note"] and "false" in auth["note"]

    prohibited = set(req["prohibited_actions"])
    assert {
        "modify_frozen_prereg_original_or_any_question_scoring_or_execution_order",
        "tune_prompts_based_on_old_five_questions",
        "change_default_TOP_K",
        "hide_or_replace_failed_guard_rejected_or_not_run_units",
        "publish_formal_causal_conclusion_from_drill_simulation",
        "touch_p1_03_seven_day_trial_data_accounts_content_exports_or_instance",
        "start_VIS_11A_P2_plus_M4_M5_voice_or_digital_human",
    }.issubset(prohibited)

    doc = DOC.read_text(encoding="utf-8")
    assert EXPECTED_LF_SHA256 in doc
    assert "PR #133" in doc and "PR #134" in doc
    assert "放行申请" in doc and "pending_independent_authorization" in doc
    assert "collection_allowed_now = false" in doc
    assert "不按既有五题调整提示词" in doc
    assert "P1-03 七天试用" in doc
    assert "不启动 VIS-11A、P2+、M4/M5、语音与数字人" in doc
    assert "granted: true" in doc