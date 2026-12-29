"""A2 冻结样本完整性测试（先于核验器修改提交，证明样本未事后调宽）。"""

import hashlib
import json
from pathlib import Path

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "field_list_and_scope_regression_v2.json"
MANIFEST = Path(__file__).resolve().parent / "fixtures" / "field_list_and_scope_regression_v2.manifest.json"


def test_v2_frozen_fixture_sha256_and_counts_match_manifest():
    raw = FIXTURE.read_bytes()
    norm = raw.decode("utf-8").replace("\r\n", "\n").encode("utf-8")
    sha = hashlib.sha256(norm).hexdigest()
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert sha == manifest["sha256_lf"]
    doc = json.loads(raw.decode("utf-8"))
    assert len(doc["field_cases"]) == manifest["field_cases_count"] == 45
    assert len(doc["scope_cases"]) == manifest["scope_cases_count"] == 8
    assert manifest["frozen_before_implementation"] is True
    # 复核报告的 5 个原反例原样在内，且全部预期失败
    rev = [c for c in doc["field_cases"] if c["group"] == "review_exact"]
    assert len(rev) == 5 and all(not c["expected_pass"] for c in rev)
