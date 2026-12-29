"""预登记冻结完整性测试：保护下一批独立验证集设计不被采集前静默修改或顺序偏置。"""

import ast
import hashlib
import json
import random
from collections import Counter
from pathlib import Path

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "m3_independent_validation_prereg_v1.json"
OLD_QUESTIONS_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_m3_04b.py"
EXPECTED_LF_SHA256 = "adf9f3510c971173e7a1dbbafad27ca6b20e52008ee60a801f33e0708a6a403b"


def _load_old_five_questions():
    """直接读取旧五题（AST 静态解析 run_m3_04b.py 的 QUESTIONS，避免导入脚本产生副作用）。"""
    tree = ast.parse(OLD_QUESTIONS_SCRIPT.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "QUESTIONS" for target in node.targets
        ):
            questions = ast.literal_eval(node.value)
            return [item["question"] for item in questions]
    raise AssertionError("run_m3_04b.py 中未找到 QUESTIONS 常量")


def _load():
    raw = FIXTURE.read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(raw).hexdigest() == EXPECTED_LF_SHA256
    return json.loads(raw.decode("utf-8"))


def test_prereg_frozen_hash_and_no_collection_now():
    d = _load()
    assert d["schema"] == "m3-independent-validation-prereg-v1"
    assert d["status"] == "frozen_design_only_no_collection"
    assert d["collection_allowed_now"] is False
    assert d["design"]["repo_default_top_k_unchanged"] is True
    assert d["design"]["baseline_arm_top_k"] == 3 and d["design"]["variant_arm_top_k"] == 6
    assert d["model"]["change_allowed_after_freeze"] is False


def test_categories_and_fact_citation_contract():
    d = _load()
    qs = d["questions"]
    assert len(qs) == 10 and len({q["id"] for q in qs}) == 10
    cats = Counter(q["category"] for q in qs)
    assert cats == {
        "missing_evidence": 2, "adjacent_stage": 2, "paraphrase": 2,
        "multi_source_facts": 2, "correct_refusal": 2,
    }
    ref_hashes = d["referenced_chunk_text_sha256"]
    for q in qs:
        allowed = set(q["allowed_citation_chunk_indices"])
        required = set(q["required_citation_chunk_indices"])
        forbidden = set(q["forbidden_citation_chunk_indices"])
        assert required.issubset(allowed)
        assert not (allowed & forbidden)
        for ci in allowed | forbidden:
            assert str(ci) in ref_hashes
        if q["kind"] == "answer":
            assert q["fact_checks"] and required
            for fc in q["fact_checks"]:
                assert fc["source_chunk_index"] in required
                assert fc["phrase"]
        else:
            assert q["refusal_markers"]
            assert q["rubric_answer_points"]


def test_new_questions_do_not_repeat_old_five_questions():
    """直接读取旧五题，对全部 10 道新题逐题双向比较，禁止题干重复或包含关系。"""
    d = _load()
    old_questions = _load_old_five_questions()
    assert len(old_questions) == 5
    assert len({q.strip() for q in old_questions}) == 5

    def _norm(text: str) -> str:
        return "".join(str(text).split())

    new_questions = [q["question"] for q in d["questions"]]
    assert len(new_questions) == 10
    for new_q in new_questions:
        for old_q in old_questions:
            assert _norm(new_q) != _norm(old_q), f"新题与旧题重复：{new_q!r}"
            assert _norm(old_q) not in _norm(new_q), f"新题包含旧题：{new_q!r} ⊃ {old_q!r}"
            assert _norm(new_q) not in _norm(old_q), f"旧题包含新题：{old_q!r} ⊃ {new_q!r}"


def test_execution_order_counterbalanced_and_reproducible_from_seed():
    d = _load()
    order = d["design"]["execution_order"]
    assert len(order) == 60 and d["design"]["planned_calls_total"] == 60
    assert [x["sequence"] for x in order] == list(range(1, 61))

    rng = random.Random(20261229)
    expected = []
    seq = 0
    qids0 = [q["id"] for q in d["questions"]]
    for r in (1, 2, 3):
        qids = list(qids0)
        rng.shuffle(qids)
        for qid in qids:
            arms = [6, 3] if rng.random() < 0.5 else [3, 6]
            for arm in arms:
                seq += 1
                expected.append({
                    "sequence": seq, "pair_id": f"r{r}-{qid}",
                    "question_id": qid, "arm_top_k": arm, "round": r,
                })
    assert order == expected

    cell_counts = Counter((x["question_id"], x["arm_top_k"], x["round"]) for x in order)
    assert len(cell_counts) == 60 and all(v == 1 for v in cell_counts.values())
    arm_counts = Counter(x["arm_top_k"] for x in order)
    assert arm_counts == {3: 30, 6: 30}
    first_arm = Counter()
    for r in (1, 2, 3):
        seen_pairs = set()
        for item in [x for x in order if x["round"] == r]:
            if item["pair_id"] not in seen_pairs:
                first_arm[item["arm_top_k"]] += 1
                seen_pairs.add(item["pair_id"])
    assert sum(first_arm.values()) == 30
    assert 8 <= first_arm[3] <= 22 and 8 <= first_arm[6] <= 22
