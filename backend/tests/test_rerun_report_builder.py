"""build_m3_04b_rerun_report.py 离线纯函数校验（不触网、不调模型）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from build_m3_04b_rerun_report import (  # noqa: E402
    canonical_trace_sha,
    validate_manual_judgments,
)


def _keys() -> list[str]:
    return [f"{arm}:{q}:{r}" for arm in (3, 6) for q in ("Q1", "Q2", "Q3", "Q4", "Q5") for r in (1, 2, 3)]


def _doc() -> dict:
    return {
        "schema": "test-manual",
        "criteria": "原 strict 口径",
        "rounds": {k: {"strict_label": "correct", "flags": [], "rationale": "测试理由"} for k in _keys()},
    }


def test_manual_judgments_complete_and_valid():
    out = validate_manual_judgments(_doc(), _keys())
    assert len(out) == 30 and out["3:Q1:1"]["label"] == "correct"


def test_manual_judgments_reject_missing_extra_bad_label_or_empty_reason():
    d1 = _doc()
    d1["rounds"].pop("3:Q2:1")
    with pytest.raises(ValueError, match="missing"):
        validate_manual_judgments(d1, _keys())

    d2 = _doc()
    d2["rounds"]["6:Q5:3"]["strict_label"] = "maybe"
    with pytest.raises(ValueError, match="strict_label"):
        validate_manual_judgments(d2, _keys())

    d3 = _doc()
    d3["rounds"]["3:Q3:1"]["rationale"] = "   "
    with pytest.raises(ValueError, match="rationale"):
        validate_manual_judgments(d3, _keys())


def test_canonical_trace_sha_matches_adapter_formula():
    t = {"id": "x", "stages": [{"name": "b", "detail": {"z": 1}}], "final_answer": "回答"}
    import hashlib

    expected = hashlib.sha256(json.dumps(t, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    assert canonical_trace_sha(t) == expected
    # 键顺序不同但内容相同 → canonical 哈希不变
    t2 = {"final_answer": "回答", "stages": [{"detail": {"z": 1}, "name": "b"}], "id": "x"}
    assert canonical_trace_sha(t2) == expected
