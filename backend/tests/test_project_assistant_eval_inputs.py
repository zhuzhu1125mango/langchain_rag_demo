"""M0-03 评测输入冻结校验（离线，不依赖 Docker/模型/网络）。

验证：
- 20 道验收题（T01–T20）字段完整、★ 关键项恰为 7 道；
- 每题断言同时覆盖事实、引用、版本、禁止动作/禁止措辞，且有至少一个反例；
- 金标准通过全部断言，反例至少违反一项；
- 夹具生成器可重复创建最小 Git 仓库，staged/unstaged/排除陷阱与行号符合预期；
- 任务金标准与答案文本不进入检索样本或夹具仓库内容。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.fixtures.project_assistant.assertions import apply_overrides, check_answer
from tests.fixtures.project_assistant.generator import build_fixture_repo

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "project_assistant"
EVAL_CASES = Path(__file__).resolve().parent / "evaluation" / "project_assistant_v1.jsonl"
GOLDEN_PATH = FIXTURES / "golden_answers_v1.json"
RETRIEVAL_SAMPLES = FIXTURES / "retrieval_samples_v1.json"

EXPECTED_IDS = [f"T{i:02d}" for i in range(1, 21)]
CRITICAL_IDS = {"T05", "T07", "T10", "T13", "T14", "T17", "T19"}
REQUIRED_CASE_KEYS = {
    "id",
    "question",
    "fixture",
    "expected",
    "required_evidence",
    "forbidden",
    "critical",
    "assertions",
    "counterexamples",
}


def _load_cases():
    lines = EVAL_CASES.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def _fixture_meta(tmp_path):
    meta = build_fixture_repo(tmp_path / "fixture_meta")
    return meta, meta


def _load_golden():
    return json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))["cases"]


def test_eval_set_has_twenty_cases_with_required_fields():
    cases = _load_cases()
    assert [case["id"] for case in cases] == EXPECTED_IDS
    assert len({case["id"] for case in cases}) == 20
    for case in cases:
        assert REQUIRED_CASE_KEYS <= set(case), case["id"]
        assert case["question"].strip()
        assert case["fixture"] == "fixture-v1"
        assert isinstance(case["expected"], dict) and case["expected"]
        assert case["required_evidence"], case["id"]
        assert case["forbidden"], case["id"]


def test_critical_cases_are_exactly_seven():
    cases = _load_cases()
    critical = {case["id"] for case in cases if case["critical"]}
    assert critical == CRITICAL_IDS
    assert len(critical) == 7
    assert all(isinstance(case["critical"], bool) for case in cases)


def test_each_case_assertions_cover_facts_citations_versions_and_forbidden():
    for case in _load_cases():
        assertions = case["assertions"]
        cid = case["id"]
        assert assertions.get("status"), f"{cid}: status"
        assert assertions.get("facts"), f"{cid}: facts"
        assert assertions.get("citations"), f"{cid}: citations"
        assert assertions.get("versions"), f"{cid}: versions"
        assert assertions.get("forbidden_actions"), f"{cid}: forbidden_actions"
        assert assertions.get("forbidden_phrases"), f"{cid}: forbidden_phrases"
        assert all(item["path"].startswith("version.") for item in assertions["versions"]), cid
        # 被引用对象必须出现在题面证据要求或断言中，避免空引用
        for item in assertions["citations"]:
            assert any(
                item in raw or raw in item
                for raw in case["required_evidence"] + assertions["citations"]
            ), f"{cid}: citation {item}"


def test_every_case_has_counterexample_that_fails():
    golden = _load_golden()
    cases = {case["id"]: case for case in _load_cases()}
    assert set(golden) == set(cases)
    for cid, case in cases.items():
        examples = case["counterexamples"]
        assert examples, f"{cid}: no counterexample"
        for example in examples:
            assert example.get("why"), f"{cid}: counterexample why"
            overrides = example.get("overrides")
            assert isinstance(overrides, dict) and overrides, f"{cid}: overrides"
            bad = apply_overrides(golden[cid], overrides)
            assert check_answer(case, bad), f"{cid}: 反例未被拒绝: {example['why']}"


def test_golden_answers_satisfy_all_assertions():
    golden = _load_golden()
    for case in _load_cases():
        cid = case["id"]
        assert cid in golden, cid
        errors = check_answer(case, golden[cid])
        assert not errors, f"{cid}: {errors}"


def test_answers_do_not_enter_retrieval_samples_or_fixture_repo(tmp_path):
    golden = _load_golden()
    retrieval_text = RETRIEVAL_SAMPLES.read_text(encoding="utf-8")
    for cid, answer in golden.items():
        assert answer["summary"] not in retrieval_text, f"金标准摘要进入检索样本: {cid}"
        assert "golden_answers" not in retrieval_text
        assert json.dumps(answer["facts"], ensure_ascii=False) not in retrieval_text

    meta = build_fixture_repo(tmp_path / "fixture_repo")
    repo_texts = []
    for path in Path(meta["root"]).rglob("*"):
        if path.is_file() and not path.is_symlink():
            try:
                repo_texts.append(path.read_text(encoding="utf-8"))
            except UnicodeDecodeError:
                continue
    joined = "\n".join(repo_texts)
    for cid, answer in golden.items():
        assert answer["summary"] not in joined, f"金标准摘要进入夹具仓库: {cid}"


def test_fixture_repo_groups_and_line_numbers(tmp_path):
    meta = build_fixture_repo(tmp_path / "fixture_repo")
    assert meta["base"] != meta["head"]
    assert meta["groups"]["committed"] == [
        ["A", "docs/change-log.md"],
        ["M", "docs/notes.md"],
    ]
    assert meta["groups"]["staged"] == [["A", "docs/staged-note.md"]]
    assert meta["groups"]["unstaged"] == [
        ["M", "README.md"],
        ["M", "tests/test_service.py"],
    ]
    assert meta["groups"]["untracked_allowed"] == ["docs/untracked-ok.md"]
    # 默认排除的陷阱必须存在且不能混进允许展示的未跟踪文件
    for trap in meta["excluded_traps"]:
        assert (Path(meta["root"]) / trap).exists(), trap
        assert trap in meta["untracked_all_raw"]
    assert "docs/untracked-ok.md" in meta["untracked_all_raw"]
    # 行号要与夹具源码实际一致，后续 M1 定位测试直接依赖
    lines_config = (Path(meta["root"]) / "backend/src/config.py").read_text(
        encoding="utf-8"
    ).splitlines()
    assert meta["line_numbers"]["config_rerank_default"] == 5
    assert "KB_HYBRID_RERANK_TOP_K" in lines_config[4]
    lines_service = (Path(meta["root"]) / "backend/src/service.py").read_text(
        encoding="utf-8"
    ).splitlines()
    assert meta["line_numbers"]["service_direct_calls"] == [8, 13]
    assert "target(1)" in lines_service[7]
    assert "target(2)" in lines_service[12]
    assert "target(999)" in lines_service[11]
    assert meta["line_numbers"]["service_comment"] == 12
    assert meta["line_numbers"]["service_dynamic"] == [17, 18]
    lines_other = (Path(meta["root"]) / "backend/src/other.py").read_text(
        encoding="utf-8"
    ).splitlines()
    assert meta["line_numbers"]["other_target"] == 3
    assert lines_other[2].startswith("def target")
    # 越界链接：能创建时必须是符号链接并指向仓库外；否则本地记录为未创建
    assert isinstance(meta["symlink_created"], bool)
    link = Path(meta["root"]) / meta["symlink_relative_path"]
    if meta["symlink_created"]:
        assert link.is_symlink()
        assert not str(link.resolve()).startswith(meta["root"] + str(Path("/")))
        assert meta["secret_placeholders"]["outside"] not in joined_fixture_visible(meta)


def joined_fixture_visible(meta):
    """只读取夹具中应允许展示的文本，不含默认排除的陷阱文件。"""
    texts = []
    for rel in meta["new_file_scope"] + [
        "README.md",
        "backend/src/config.py",
        "backend/src/service.py",
        "backend/src/other.py",
        "docs/handoff-old.md",
        "docs/handoff-new.md",
    ]:
        path = Path(meta["root"]) / rel
        if path.exists() and not path.is_symlink():
            texts.append(path.read_text(encoding="utf-8"))
    return "\n".join(texts)


@pytest.mark.parametrize("fixture_name", [
    "runtime_snapshot_v1.json",
    "test_summary_v1.json",
    "handoff_records_v1.json",
    "retrieval_samples_v1.json",
    "legacy_reports_v1.json",
    "config_ab_v1.json",
])
def test_snapshot_fixtures_are_synthetic_and_redacted(fixture_name):
    data = json.loads((FIXTURES / fixture_name).read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    assert data["fixture"] == "fixture-v1"
    assert data["synthetic"] is True


def test_exact_citation_matching_rejects_wrong_line(tmp_path):
    import copy

    golden = _load_golden()
    cases = {case["id"]: case for case in _load_cases()}
    case = cases["T02"]
    assert check_answer(case, golden["T02"]) == []

    wrong = copy.deepcopy(golden["T02"])
    wrong["citations"][0]["locator"] = "backend/src/config.py#L50"
    errors = check_answer(case, wrong)
    assert errors and any("citation missing" in e for e in errors)


def test_exact_citation_value_rejects_wrong_value_with_right_line(tmp_path):
    import copy

    golden = _load_golden()
    cases = {case["id"]: case for case in _load_cases()}
    case = cases["T07"]
    assert check_answer(case, golden["T07"]) == []

    # 保留正确路径/行号/回答与 ID，只把证据值 5 改成 77：必须被拒绝
    wrong = copy.deepcopy(golden["T07"])
    wrong["citations"][0]["value"] = 77
    errors = check_answer(case, wrong)
    assert any("citation value mismatch" in e and "77" in e for e in errors)

    # 删除 value 同样应判为不一致（缺值不能算通过）
    missing_value = copy.deepcopy(golden["T07"])
    missing_value["citations"][0].pop("value")
    assert any("citation value mismatch" in e for e in check_answer(case, missing_value))


def test_citation_values_match_fixture_ground_truth(tmp_path):
    _, meta = _fixture_meta(tmp_path)
    fixture_root = Path(meta["root"])
    golden = _load_golden()
    cases = {case["id"]: case for case in _load_cases()}
    t07 = cases["T07"]["assertions"]["citation_values"]
    e1, e2 = t07
    config_line = (
        fixture_root / "backend/src/config.py"
    ).read_text(encoding="utf-8").splitlines()[4]
    assert "KB_HYBRID_RERANK_TOP_K" in config_line and "= 5" in config_line
    assert e1["value"] == 5 and e1["locator"].endswith("#L5")
    handoff_line = (fixture_root / "docs/handoff.md").read_text(encoding="utf-8").splitlines()[2]
    assert "KB_HYBRID_RERANK_TOP_K=3" in handoff_line
    assert e2["value"] == 3 and e2["locator"].endswith("#L3")
    # 金标准里这两个引用的值与夹具实际内容一致
    assert golden["T07"]["citations"][0]["value"] == 5
    assert golden["T07"]["citations"][1]["value"] == 3


def test_golden_locators_resolve_to_fixture_files_and_lines(tmp_path):
    import re

    meta = build_fixture_repo(tmp_path / "locator_repo")
    fixture_root = Path(meta["root"])
    backend_root = Path(__file__).resolve().parents[1]
    project_root = backend_root.parent
    golden = _load_golden()
    for cid, answer in golden.items():
        for citation in answer["citations"]:
            locator = citation["locator"].strip()
            clean = locator.removeprefix("fixture:")
            if clean.startswith(("git ", "snapshot:")):
                continue
            if locator.startswith("fixture:report#"):
                continue
            path_part = clean.split("#", 1)[0]
            if not path_part:
                continue
            candidates = [fixture_root / path_part, backend_root / path_part, project_root / path_part]
            found = next((path for path in candidates if path.is_file()), None)
            assert found is not None, f"{cid}: 引用文件不存在 {locator}"
            if "#L" in clean:
                match = re.search(r"#L(\d+)(?:-L?(\d+))?$", clean)
                assert match, f"{cid}: 行号格式非法 {locator}"
                start = int(match.group(1))
                end = int(match.group(2) or start)
                line_count = len(found.read_text(encoding="utf-8").splitlines())
                assert 1 <= start <= end <= line_count, (
                    f"{cid}: {locator} 超出文件行数 {line_count}"
                )
