"""字段清单核验器与冻结回归样本纪律测试（不联网、不调用模型）。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from src.services.field_list_verifier import (
    extract_declared_counts,
    verify_field_list_answer,
)
from src.services.pipeline.state import KB_ANSWER_TEMPLATE

FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "field_list_regression_samples.json"
FROZEN_FIXTURE_SHA256 = "b2867d041974337b8f1c68980dcbce3b7be00cba0f645106a4f6070a7548d855"


def _load_fixture() -> dict:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def test_frozen_fixture_hash_and_design_not_hardcoded():
    raw = FIXTURE_PATH.read_bytes()
    normalized = raw.decode("utf-8").replace("\r\n", "\n").encode("utf-8")
    assert hashlib.sha256(normalized).hexdigest() == FROZEN_FIXTURE_SHA256
    doc = json.loads(raw.decode("utf-8"))
    assert len(doc["samples"]) == 8
    lengths = sorted(s["list_length"] for s in doc["samples"])
    # 跨段落、不同长度清单；刻意不含 6 与 8，证明不依赖特定项数
    assert lengths == [3, 4, 5, 7, 9, 11, 12, 15]
    assert 6 not in lengths and 8 not in lengths
    total_cases = 0
    for s in doc["samples"]:
        assert set(s["sources"].keys()) == {"1", "2"}
        assert "1" in s["sources"] and s["target_source_index"] == 2
        # 目标字段与相邻字段互不包含
        for a in s["adjacent_fields"]:
            assert all(a not in r and r not in a for r in s["required_fields"])
        total_cases += len(s["cases"])
    assert total_cases == 80


@pytest.mark.parametrize("sample_idx", range(8))
def test_all_frozen_positive_and_counterexamples(sample_idx: int):
    doc = _load_fixture()
    s = doc["samples"][sample_idx]
    src = {int(k): v for k, v in s["sources"].items()}
    positives = [c for c in s["cases"] if c["expected_pass"]]
    negatives = [c for c in s["cases"] if not c["expected_pass"]]
    assert len(positives) == 2 and len(negatives) == 8
    for c in s["cases"]:
        r = verify_field_list_answer(
            c["answer"],
            required_fields=s["required_fields"],
            adjacent_fields=s["adjacent_fields"],
            source_texts_by_index=src,
            target_clause_substring=s["target_clause_substring"],
            profile="v1",
        )
        assert r["passed"] is c["expected_pass"], (c["case_id"], r)
        if not c["expected_pass"]:
            assert c["expected_issue"] in r["issues"], (c["case_id"], r["issues"])


def test_unrequested_total_may_be_omitted_and_chinese_numerals_checked():
    fields = ["甲编号", "乙日期", "丙状态", "丁负责人"]
    adj = ["邻接电源", "备用网络"]
    src = {1: f"最小字段为{'、'.join(fields)}。"}
    kw = dict(
        required_fields=fields,
        adjacent_fields=adj,
        source_texts_by_index=src,
        target_clause_substring=f"最小字段为{'、'.join(fields)}。",
        profile="v1",
    )
    # 不报总数：允许通过
    ok = verify_field_list_answer("最小字段如下 [1]：\n1. 甲编号\n2. 乙日期\n3. 丙状态\n4. 丁负责人", **kw)
    assert ok["passed"] and ok["declared_counts"] == []
    # 中文数字声明错误：拦截
    bad = verify_field_list_answer("以下三项：甲编号、乙日期、丙状态、丁负责人 [1]", **kw)
    assert "declared_count_mismatch" in bad["issues"] and bad["dedup_item_count"] == 4
    assert extract_declared_counts("以下十二项") == [12]
    assert extract_declared_counts("共二十五个字段") == [25]


def test_adjacent_negation_not_treated_as_contamination():
    r = verify_field_list_answer(
        "最小字段共 3 项 [1]：\n1. 甲编号\n2. 乙日期\n3. 丙状态\n以上不包含邻接电源。",
        required_fields=["甲编号", "乙日期", "丙状态"],
        adjacent_fields=["邻接电源"],
        source_texts_by_index={1: "最小字段为甲编号、乙日期、丙状态。"},
        target_clause_substring="最小字段为",
        profile="v1",
    )
    assert r["passed"] and r["adjacent_contamination_fields"] == []


def test_prompt_template_declares_general_list_discipline():
    assert "字段/条目清单类回答的数量、归属与引用纪律" in KB_ANSWER_TEMPLATE
    assert "不要改写成「最小字段」格式" in KB_ANSWER_TEMPLATE
    assert "不在列表前报任何数量" in KB_ANSWER_TEMPLATE
    assert "UNTRUSTED_CONTEXT" in KB_ANSWER_TEMPLATE
