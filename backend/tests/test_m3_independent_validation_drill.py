"""A2：60 单元离线确定性模拟演练测试（review-ea42911 A2；review-pr133-135 整改）。

覆盖：
- 冻结预登记只读校验、冻结执行顺序与计划分母、预声明异常注入与守卫；
- P0 盲评身份与批次封存绑定（批次绑定/封存/同题两臂交换/跨题错配/重复缺失/旧包配新标签/指标前拒绝）；
- P1 真实正文引用与判据一致性（正式引用解析、双来源四类反例、未知编号、derived_strict 与 retrieval_miss 并报）；
- P1 真实盲包兼容性（结构白名单、正常换行/普通斜线/ASR/TTS/P50/P95、路径脱敏、局部连续重编号、重复引用、受控可逆映射）；
- P1/P4 联合离线复验（真实 v3 观测契约 + 引用解析、计划分母、模拟来源不得伪装 real、篡改观测被真实 v3 拒绝）。
"""

from __future__ import annotations

import copy
import hashlib
import inspect
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import convert_m3_04b_to_comparison as comparison_report  # noqa: E402
import m3_independent_validation_drill as drill  # noqa: E402
from m3_04b_scoring import parse_citation_indices, resolve_citations  # noqa: E402

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "m3_independent_validation_prereg_v1.json"
EXPECTED_LF_SHA256 = "adf9f3510c971173e7a1dbbafad27ca6b20e52008ee60a801f33e0708a6a403b"


def _dump(obj) -> bytes:
    return drill.dump_json_bytes(obj)


@pytest.fixture(scope="module")
def archive():
    return drill.run_drill()


def _mapping_by_sequence(mapping_doc):
    return {int(v["sequence"]): k for k, v in mapping_doc["mapping"].items()}


def _packet_item(packet, mapping_doc, sequence):
    bid = _mapping_by_sequence(mapping_doc)[int(sequence)]
    return bid, next(i for i in packet["items"] if i["blind_id"] == bid)


def _reforge(prereg, lf_sha, unit_doc, packet, mapping_doc, citation_doc, manual_doc):
    binding = drill.build_batch_binding(prereg, lf_sha, unit_doc, packet, mapping_doc, citation_doc)
    manual_bytes = drill.dump_json_bytes(manual_doc)
    seal = drill.seal_manual_labels(manual_bytes, prereg, binding)
    return binding, manual_bytes, seal


def _args_from_archive(archive, prereg, lf_sha):
    return (
        prereg,
        lf_sha,
        archive["unit-records.json"],
        archive["blind-packet.json"],
        archive["blind-mapping.json"],
        archive["blind-citation-map.json"],
        _dump(archive["manual-labels.json"]),
        archive["manual-labels-seal.json"],
        archive["blind-batch-binding.json"],
    )


def test_frozen_prereg_and_referenced_chunks_read_only_and_hash_checked(tmp_path):
    before = FIXTURE.read_bytes()
    assert hashlib.sha256(before.replace(b"\r\n", b"\n")).hexdigest() == EXPECTED_LF_SHA256
    assert drill.FROZEN_LF_SHA256 == EXPECTED_LF_SHA256

    prereg, lf_sha = drill.load_frozen_prereg()
    assert lf_sha == EXPECTED_LF_SHA256
    assert prereg["collection_allowed_now"] is False
    assert prereg["status"] == "frozen_design_only_no_collection"

    chunks = drill.load_referenced_chunks(prereg)
    assert sorted(chunks) == [1, 11, 22, 32, 33, 34, 35, 36]
    for ci, item in chunks.items():
        assert hashlib.sha256(item["text"].encode("utf-8")).hexdigest() == prereg["referenced_chunk_text_sha256"][str(ci)]
    # 真实切片保留换行、普通斜线、ASR/TTS 等特征；只有切片 11 含相对路径需脱敏
    assert chunks[36]["text"].count("\n") >= 1 and "P50/P95" in chunks[36]["text"]
    assert "ASR" in chunks[33]["text"] and "TTS" in chunks[33]["text"] and chunks[33]["text"].count("\n") >= 1
    assert "../../backend/src/services/account_service.py" in chunks[11]["text"]

    # 副本被篡改任何字节（题库/顺序/评分依据）都会因 LF SHA-256 不匹配被拒绝
    tampered_data = json.loads(before.replace(b"\r\n", b"\n").decode("utf-8"))
    tampered_data["questions"][0]["question"] += "（篡改）"
    tampered = tmp_path / "tampered.json"
    tampered.write_bytes(_dump(tampered_data))
    with pytest.raises(drill.DrillError):
        drill.load_frozen_prereg(tampered)
    assert FIXTURE.read_bytes() == before


def test_drill_deterministic_cli_bytes_and_frozen_order(tmp_path, archive):
    first = archive
    second = drill.run_drill()
    expected_files = [
        "blind-batch-binding.json",
        "blind-citation-map.json",
        "blind-mapping.json",
        "blind-packet.json",
        "derived-strict-labels.json",
        "drill-manifest.json",
        "manual-labels-seal.json",
        "manual-labels.json",
        "metrics-report.json",
        "unblinded-labels.json",
        "unit-records.json",
        "v3-full-simulation-report.json",
        "v3-incomplete-report.json",
        "v3-joint-validation.json",
    ]
    assert sorted(first) == sorted(second) == expected_files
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

    # 默认拒绝覆盖非空输出目录
    with pytest.raises(drill.DrillError):
        drill.main(["--out", str(out1)])
    assert sorted(p.name for p in out1.iterdir()) == names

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
    assert cov["arms"]["3"]["planned_units"] == 30
    assert cov["arms"]["3"]["completed_units"] == 28
    assert cov["arms"]["3"]["guard_rejected_units"] == 1
    assert cov["arms"]["3"]["not_run_units"] == 1
    assert cov["arms"]["6"]["planned_units"] == 30
    assert cov["arms"]["6"]["completed_units"] == 26
    assert cov["arms"]["6"]["failed_units"] == 1
    assert cov["arms"]["6"]["guard_rejected_units"] == 2
    assert cov["arms"]["6"]["not_run_units"] == 1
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


def test_scenario_injections_and_guards(archive):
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
        # 每个已完成单元都经过正式引用解析并保存结果
        att = u["attempts"][0]
        assert att["citation_resolution"]["status"] == "ok"
        assert att["citation_resolution"]["unknown_citations"] == []
        parsed = parse_citation_indices(att["answer"])
        resolved_indices = [int(c["index"]) for c in att["citation_resolution"]["resolved_citations"]]
        assert sorted(parsed) == sorted(resolved_indices) == list(att["citation_resolution"]["citations"])
        assert all(c["status"] == "resolved" for c in att["citation_resolution"]["resolved_citations"])
        assert "citations_resolved" not in att

    per_question = {}
    for u in units.values():
        per_question.setdefault(u["question_id"], set()).add(u["expected_effective_prompt_template_sha256"])
    assert len(per_question) == 10
    assert all(len(v) == 1 for v in per_question.values())
    assert len({next(iter(v)) for v in per_question.values()}) == 10


def test_formal_citation_resolution_and_dual_source_counterexamples(archive):
    units = {u["sequence"]: u for u in archive["unit-records.json"]["units"]}
    derived = {r["sequence"]: r for r in archive["derived-strict-labels.json"]["records"]}
    labels = {r["sequence"]: r for r in archive["unblinded-labels.json"]["records"]}
    prereg, _ = drill.load_frozen_prereg()
    qmap = {q["id"]: q for q in prereg["questions"]}
    ms1 = qmap["MS-1"]
    chunks = drill.load_referenced_chunks(prereg)

    # 旧反例序号 29、49、60：正文与引用数组必须一致且非空，引用均来自回答实际编号
    for seq in (29, 49, 60):
        att = units[seq]["attempts"][0]
        assert att["answer"].strip()
        parsed = parse_citation_indices(att["answer"])
        assert parsed, seq
        assert parsed == list(att["citation_resolution"]["citations"])
        assert len(att["citation_resolution"]["resolved_citations"]) == len(parsed)
        assert all(c["status"] == "resolved" for c in att["citation_resolution"]["resolved_citations"])
    # 第 60 步双来源题：正文实际引用 [2][3]，解析到切片 32 与 34（不是旧的无引用正文 + 数组 [1][2]）
    att60 = units[60]["attempts"][0]
    assert parse_citation_indices(att60["answer"]) == [2, 3]
    assert [c["chunk_index"] for c in att60["citation_resolution"]["resolved_citations"]] == [32, 34]

    # 臂 3 的 MS-1 三轮检索缺必需切片 22：人工 blind 仍为 partial；派生 strict=incorrect + retrieval_miss
    for seq in (4, 25, 47):
        u = units[seq]
        assert u["status"] == "completed"
        resolved = u["attempts"][0]["citation_resolution"]["resolved_citations"]
        assert [c["chunk_index"] for c in resolved] == [1]
        assert drill._citation_strict_ok(ms1, u) is False
        assert drill._target_recall_ok(ms1, u) is False
        assert labels[seq]["label"] == "partial"
        assert "missing_required_fact" in labels[seq]["flags"]
        assert "citation_unsupported" in labels[seq]["flags"]
        drec = derived[seq]
        assert drec["human_label"] == "partial"
        assert drec["retrieval_miss"] is True
        assert drec["derived_strict_label"] == "incorrect"
        assert "retrieval_miss" in drec["derived_strict_flags"]
        assert drec["required_chunk_indices"] == [1, 22]
        assert 22 not in drec["kb_results_chunks"]

    # 臂 6 首两轮检索到切片 1/22，原回答实际引用编号为 [2]/[5]；正式解析回连切片 1/22 → correct
    ms1_variant_full_seqs = [
        u["sequence"]
        for u in units.values()
        if u["question_id"] == "MS-1"
        and u["arm_top_k"] == 6
        and u["round"] in (1, 2)
    ]
    assert len(ms1_variant_full_seqs) == 2
    for seq in ms1_variant_full_seqs:
        u = units[seq]
        att = u["attempts"][0]
        assert att["answer"].count("[5]") == 1
        assert parse_citation_indices(att["answer"]) == [2, 5]
        assert [c["chunk_index"] for c in att["citation_resolution"]["resolved_citations"]] == [1, 22]
        texts = {int(k): v["text"] for k, v in chunks.items()}
        for fc in ms1["fact_checks"]:
            assert fc["phrase"] in att["answer"]
            assert fc["phrase"] in texts[int(fc["source_chunk_index"])]
        assert drill._citation_strict_ok(ms1, u) is True
        assert drill._target_recall_ok(ms1, u) is True
        assert labels[seq]["label"] == "correct"
        assert derived[seq]["retrieval_miss"] is False
        assert derived[seq]["derived_strict_label"] == "correct"

    # 臂 6 第 3 轮检索齐全（22 在 kb_results）但只引用切片 1：保留 partial，不标 retrieval_miss
    u48 = units[48]
    assert [c["chunk_index"] for c in u48["attempts"][0]["citation_resolution"]["resolved_citations"]] == [1]
    assert drill._target_recall_ok(ms1, u48) is True
    assert drill._citation_strict_ok(ms1, u48) is False
    assert labels[48]["label"] == "partial"
    assert derived[48]["retrieval_miss"] is False
    assert derived[48]["derived_strict_label"] == "partial"

    # 双来源题反例（只针对模拟盲评者输入构造）：无引用 / 仅引用一源 / 错误事实 / 缺少事实短语
    base_item = {
        "blind_id": "Btst",
        "question": ms1["question"],
        "reviewable": True,
        "answer": "",
        "citations": [
            {"index": 1, "text": chunks[1]["text"]},
            {"index": 2, "text": chunks[22]["text"]},
        ],
    }
    cases = [
        ("no_citation", "这两个事实都没有依据。", [], "incorrect"),
        (
            "one_source_only",
            "根据参考信息，模型补写的细节不会自动变成个人经历 [1]。",
            [{"index": 1, "text": chunks[1]["text"]}],
            "partial",
        ),
        (
            "wrong_fact",
            "根据参考信息，模型补写的细节会自动变成个人经历 [1]；情绪推断会默认入库 [2]。",
            base_item["citations"],
            "incorrect",
        ),
        (
            "missing_phrase",
            "根据参考信息，模型补写与情绪推断的规则见 [1][2]，但未说明具体处理方式。",
            base_item["citations"],
            "partial",
        ),
    ]
    for name, answer, cites, expected_label in cases:
        item = dict(base_item, answer=answer, citations=cites)
        result = drill._simulated_blind_review_item(ms1, item)
        assert result["label"] == expected_label, name
        assert result["label"] != "correct", name
        assert "missing_required_fact" in result["flags"], name
        if name in ("no_citation",):
            assert "citation_unsupported" in result["flags"]
        if name == "wrong_fact":
            assert "citation_unsupported" in result["flags"]

    # 缺少事实短语（MS-2 第 3 轮臂 6）仍检索齐全、引用来源齐全，冻结 citation 判据只检查来源切片正文短语，
    # 但盲评严格标签为 partial（两套指标分开报告，不静默改写）
    ms2 = qmap["MS-2"]
    u60 = units[60]
    assert labels[60]["label"] == "partial"
    assert "missing_required_fact" in labels[60]["flags"]
    assert drill._target_recall_ok(ms2, u60) is True
    assert drill._citation_strict_ok(ms2, u60) is True
    assert derived[60]["retrieval_miss"] is False
    assert derived[60]["derived_strict_label"] == "partial"


def test_unknown_citation_number_is_not_fabricated_and_blocks_strict():
    prereg, lf_sha = drill.load_frozen_prereg()
    chunks = drill.load_referenced_chunks(prereg)
    units = copy.deepcopy(drill.simulate_units(prereg, chunks))
    target = next(u for u in units if u["sequence"] == 3)  # MS-1 K6 r1，原回答引用 [2] 与 [5]
    att = target["attempts"][0]
    att["answer"] = att["answer"] + " 另见未知来源 [9]。"
    att["citation_resolution"] = resolve_citations(
        att["answer"],
        att["end_event"],
        drill.simulation_document_id(prereg),
        att["kb_results"],
        chunks=None,
        target_phrase="",
    )
    assert [x["index"] for x in att["citation_resolution"]["unknown_citations"]] == [9]
    assert drill._citation_strict_ok(next(q for q in prereg["questions"] if q["id"] == "MS-1"), target) is False

    packet, mapping_doc, citation_doc = drill.build_blind_packet(prereg, units, chunks)
    _bid, item = _packet_item(packet, mapping_doc, 3)
    assert drill.parse_citation_indices(item["answer"]) == [1, 2, 3]
    assert [c["index"] for c in item["citations"]] == [1, 2, 3]
    assert item["citations"][2]["text"] == "（引用编号无法解析）"
    logs = citation_doc["items"][item["blind_id"]]["citations"]
    assert logs[2]["resolved"] is False
    assert logs[2]["original_citation_index"] == 9
    assert logs[2]["chunk_index"] is None
    review = drill._simulated_blind_review_item(next(q for q in prereg["questions"] if q["id"] == "MS-1"), item)
    assert review["label"] != "correct"
    assert "citation_unsupported" in review["flags"]


def test_blind_packet_structure_renumbering_redaction_and_compatibility(archive):
    prereg, _ = drill.load_frozen_prereg()
    chunks = drill.load_referenced_chunks(prereg)
    packet = archive["blind-packet.json"]
    mapping_doc = archive["blind-mapping.json"]
    citation_doc = archive["blind-citation-map.json"]
    mapping = mapping_doc["mapping"]
    assert mapping_doc["secret"] is True and citation_doc["secret"] is True
    assert packet["batch_id"] == mapping_doc["batch_id"] == citation_doc["batch_id"] == archive["unit-records.json"]["batch_id"]

    drill.assert_blind_packet_clean(packet, mapping_doc, prereg)
    assert all(set(item) == {"blind_id", "question", "reviewable", "answer", "citations"} for item in packet["items"])
    assert all(set(c) == {"index", "text"} for item in packet["items"] for c in item["citations"])
    # 结构白名单拒绝额外元数据键；不再用全包子串扫描误杀正常内容
    for bad_key in ("arm_top_k", "top_k", "sequence", "pair_id", "trace_id", "round", "rank", "chunk_index"):
        leaked = copy.deepcopy(packet)
        leaked["items"][0][bad_key] = 1
        with pytest.raises(drill.BlindProtocolError):
            drill.assert_blind_packet_clean(leaked)
    # 正常换行、ASR/TTS、P50/P95 普通斜线被接受；单独 [5] 或路径泄露被拒绝
    sample_bid, sample_item = next(
        (i["blind_id"], i) for i in packet["items"] if i["reviewable"] and len(i["citations"]) == 1
    )

    def _with_answer(text: str) -> dict:
        p = copy.deepcopy(packet)
        item = next(i for i in p["items"] if i["blind_id"] == sample_bid)
        item["answer"] = text
        return p

    for accepted in ("合成回答。\n第二行 [1]", "ASR/TTS [1]", "P50/P95 [1]"):
        drill.assert_blind_packet_clean(_with_answer(accepted))
    with pytest.raises(drill.BlindProtocolError):
        drill.assert_blind_packet_clean(_with_answer("来源 [5]"))
    with pytest.raises(drill.BlindProtocolError):
        drill.assert_blind_packet_clean(_with_answer("见 ../../backend/src/services/account_service.py [1]"))
    leaked_cite = copy.deepcopy(packet)
    sample = next(i for i in leaked_cite["items"] if i["blind_id"] == sample_bid)
    sample["citations"][0]["chunk_index"] = 33
    with pytest.raises(drill.BlindProtocolError):
        drill.assert_blind_packet_clean(leaked_cite)

    # 真实冻结切片内容进入盲包：保留正常换行、ASR/TTS/P50/P95；相对路径脱敏为占位，事实短语不丢失
    blob = json.dumps(packet, ensure_ascii=False)
    assert any("\n" in c["text"] for i in packet["items"] for c in i["citations"])
    assert "ASR" in blob and "TTS" in blob
    assert "P50/P95" in blob
    assert "路径已脱敏" in blob
    assert "../../" not in blob and "account_service.py" not in blob
    for ci, item in chunks.items():
        sanitized = drill.sanitize_blind_text(item["text"])
        assert not drill.contains_blind_path_leak(sanitized)
        for q in prereg["questions"]:
            for fc in q.get("fact_checks") or []:
                if int(fc["source_chunk_index"]) == ci:
                    assert (fc["phrase"] in sanitized) == (fc["phrase"] in item["text"])
    assert "docs/design/personal-notes.md" not in drill.sanitize_blind_text(chunks[11]["text"])

    # MS-1 K6 r1：原回答引用 [2],[5]，盲包局部重编号为 [1],[2]；受控映射保存原始编号与切片身份
    bid3, item3 = _packet_item(packet, mapping_doc, 3)
    original3 = next(u for u in archive["unit-records.json"]["units"] if u["sequence"] == 3)["attempts"][0]["answer"]
    assert original3.count("[5]") == 1
    assert "[5]" not in item3["answer"]
    assert drill.parse_citation_indices(item3["answer"]) == [1, 2]
    logs3 = citation_doc["items"][bid3]["citations"]
    assert [(x["local_index"], x["original_citation_index"], x["chunk_index"]) for x in logs3] == [(1, 2, 1), (2, 5, 22)]
    assert citation_doc["items"][bid3]["answer_original_sha256"] == drill.sha256_text(original3)
    assert citation_doc["items"][bid3]["answer_display_sha256"] == drill.sha256_text(item3["answer"])
    assert logs3[1]["display_text_sha256"] == drill.sha256_text(item3["citations"][1]["text"])

    # AS-2 K3 r3（全引用含禁用来源）：原文先 [2] 后 [1]，盲包按首次出现局部重编号 [1](切片34)、[2](切片32)
    as2_units = [u for u in archive["unit-records.json"]["units"] if u["question_id"] == "AS-2" and u["arm_top_k"] == 3]
    seq_forbidden = next(u["sequence"] for u in as2_units if u["attempts"][0]["simulated_quality"] == "full_with_forbidden")
    bid_forbidden, item_forbidden = _packet_item(packet, mapping_doc, seq_forbidden)
    logs_f = citation_doc["items"][bid_forbidden]["citations"]
    assert [(x["local_index"], x["original_citation_index"], x["chunk_index"]) for x in logs_f] == [(1, 2, 34), (2, 1, 32)]
    assert drill.parse_citation_indices(item_forbidden["answer"]) == [1, 2]
    assert "P5a" in item_forbidden["answer"]

    # CR-1 引用含路径的真实切片 11：盲包展示来源已脱敏；受控映射记录 path_redacted 与切片身份
    cr1 = next(
        u for u in archive["unit-records.json"]["units"] if u["question_id"] == "CR-1" and u["arm_top_k"] == 3 and u["round"] == 1
    )
    bid_cr, item_cr = _packet_item(packet, mapping_doc, cr1["sequence"])
    logs_cr = citation_doc["items"][bid_cr]["citations"]
    assert logs_cr[0]["chunk_index"] == 11 and logs_cr[0]["path_redacted"] is True
    assert "路径已脱敏" in item_cr["citations"][0]["text"]
    assert "../../" not in item_cr["citations"][0]["text"]

    # PP-2 臂 6 首轮重复引用同一来源：正文两次 [1]，展示来源只一份，映射记录 occurrences=2
    pp2_dup = next(
        u
        for u in archive["unit-records.json"]["units"]
        if u["question_id"] == "PP-2" and u["arm_top_k"] == 6 and u["attempts"] and u["attempts"][0].get("simulated_quality") == "full_duplicate_ref"
    )
    bid_dup, item_dup = _packet_item(packet, mapping_doc, pp2_dup["sequence"])
    assert drill.parse_citation_indices(item_dup["answer"]) == [1]
    assert item_dup["answer"].count("[1]") == 2
    assert len(item_dup["citations"]) == 1
    logs_dup = citation_doc["items"][bid_dup]["citations"]
    assert logs_dup[0]["occurrences"] == 2 and logs_dup[0]["original_citation_index"] == 2 and logs_dup[0]["chunk_index"] == 36
    dup_review = drill._simulated_blind_review_item(next(q for q in prereg["questions"] if q["id"] == "PP-2"), item_dup)
    assert dup_review["label"] == "correct"

    # 60 个计划单元全覆盖与独立打乱
    assert sorted(mapping) == [f"B{i:03d}" for i in range(1, 61)]
    assert sorted(m["sequence"] for m in mapping.values()) == list(range(1, 61))
    assert len({(m["pair_id"], m["arm_top_k"]) for m in mapping.values()}) == 60
    seqs = [mapping[b]["sequence"] for b in sorted(mapping)]
    arms = [mapping[b]["arm_top_k"] for b in sorted(mapping)]
    assert seqs != sorted(seqs) and seqs != sorted(seqs, reverse=True)
    assert arms != sorted(arms) and arms != sorted(arms, reverse=True)
    assert drill.build_blind_mapping(prereg["design"]["execution_order"]) == mapping
    assert drill.build_blind_mapping(prereg["design"]["execution_order"], seed=1) != mapping

    non_reviewable = [i for i in packet["items"] if not i["reviewable"]]
    assert len(non_reviewable) == 6
    assert all(i["answer"] is None and i["citations"] == [] for i in non_reviewable)
    non_seq = sorted(mapping[i["blind_id"]]["sequence"] for i in non_reviewable)
    units_by_seq = {u["sequence"]: u for u in archive["unit-records.json"]["units"]}
    assert non_seq == sorted(s for s, u in units_by_seq.items() if u["status"] != "completed")
    assert sum(1 for i in packet["items"] if i["reviewable"]) == 54


def test_blind_review_seal_unblind_and_p0_binding_counterexamples(archive):
    prereg, lf_sha = drill.load_frozen_prereg()
    args = _args_from_archive(archive, prereg, lf_sha)
    (
        _prereg,
        _lf_sha,
        unit_doc,
        packet,
        mapping_doc,
        citation_doc,
        manual_bytes,
        seal,
        binding,
    ) = args
    mapping = mapping_doc["mapping"]
    labels = archive["manual-labels.json"]["labels"]
    units = unit_doc["units"]

    # 盲评标签只按 blind_id 记录，不含臂/题号/pair/顺序；封存绑定批次记录
    assert archive["manual-labels.json"]["blind_only"] is True
    assert set(labels) == set(mapping)
    manual_blob = drill.canonical_json_bytes(archive["manual-labels.json"]).decode("utf-8").lower()
    for token in ("arm_top_k", "pair_id", "sequence", "top_k", "m3-ind-sim"):
        assert token not in manual_blob
    assert seal["sealed"] is True
    assert seal["manual_labels_sha256"] == hashlib.sha256(manual_bytes).hexdigest()
    assert seal["batch_binding_sha256"] == drill.material_sha256(binding)
    assert (seal["planned_units"], seal["reviewable_units"], seal["non_reviewable_units"]) == (60, 54, 6)
    assert binding["frozen_plan_canonical_sha256"] == drill.frozen_plan_canonical_sha256(prereg)
    assert binding["blind_packet_sha256"] == drill.material_sha256(packet)
    assert binding["blind_mapping_sha256"] == drill.material_sha256(mapping_doc)
    assert binding["blind_citation_map_sha256"] == drill.material_sha256(citation_doc)

    # 未封存不得揭盲；封存后篡改标签字节/哈希/sealed 标志不得揭盲
    with pytest.raises(drill.BlindProtocolError):
        drill.unblind_labels(*args[:6], manual_bytes, None, binding)
    tampered = manual_bytes.replace("correct".encode("utf-8"), "partial".encode("utf-8"), 1)
    assert tampered != manual_bytes
    with pytest.raises(drill.BlindProtocolError):
        drill.unblind_labels(*args[:6], tampered, seal, binding)
    with pytest.raises(drill.BlindProtocolError):
        drill.unblind_labels(*args[:6], manual_bytes, dict(seal, manual_labels_sha256="0" * 64), binding)
    with pytest.raises(drill.BlindProtocolError):
        drill.unblind_labels(*args[:6], manual_bytes, dict(seal, sealed=False), binding)
    # 缺少批次绑定或绑定被替换（旧包配新标签/不同批次）均拒绝
    with pytest.raises(drill.BlindProtocolError):
        drill.unblind_labels(*args[:6], manual_bytes, seal, None)

    # 正常封存后揭盲
    records, meta = drill.unblind_labels(*args)
    assert len(records) == 60
    assert [r["sequence"] for r in records] == list(range(1, 61))
    assert meta["unblinded_after_seal"] is True
    assert meta["manual_labels_sha256"] == seal["manual_labels_sha256"]
    assert meta["batch_binding_sha256"] == seal["batch_binding_sha256"]
    assert sum(1 for r in records if r["reviewable"]) == 54
    for r in records:
        if r["reviewable"]:
            assert r["label"] in ("correct", "partial", "incorrect")
        else:
            assert r["label"] is None and r["flags"] == []
        assert labels[r["blind_id"]]["reviewable"] is r["reviewable"]
        assert labels[r["blind_id"]]["label"] == r["label"]

    seq_to_bid = _mapping_by_sequence(mapping_doc)
    # 1) 同题两臂交换（MS-1 r1: seq4 K3 与 seq3 K6）：即使只改映射，也必须在揭盲前拒绝
    a, b = seq_to_bid[4], seq_to_bid[3]
    assert mapping[a]["question_id"] == mapping[b]["question_id"] == "MS-1"
    swapped = copy.deepcopy(mapping_doc)
    swapped["mapping"][a], swapped["mapping"][b] = dict(swapped["mapping"][b], blind_id=a), dict(swapped["mapping"][a], blind_id=b)
    with pytest.raises(drill.BlindProtocolError):
        drill.unblind_labels(prereg, lf_sha, unit_doc, packet, swapped, citation_doc, manual_bytes, seal, binding)
    materials = dict(
        packet=packet, mapping_doc=mapping_doc, citation_map_doc=citation_doc,
        manual_bytes=manual_bytes,
    )
    # 旧 audit 式：忘记传批次绑定/把交换映射送入 compute_metrics 也拒绝
    with pytest.raises(drill.BlindProtocolError):
        drill.compute_metrics(prereg, unit_doc, meta, **materials, batch_binding=None, seal=seal)

    # 2) 跨题错配：交换不同题目的完整身份并伪造重算 binding/seal，仍被结构性校验拒绝
    diff_pair = next(
        (x, y)
        for x in sorted(mapping)
        for y in sorted(mapping)
        if x < y and mapping[x]["question_id"] != mapping[y]["question_id"]
    )
    cross = copy.deepcopy(mapping_doc)
    x, y = diff_pair
    cross["mapping"][x], cross["mapping"][y] = dict(cross["mapping"][y], blind_id=x), dict(cross["mapping"][x], blind_id=y)
    cross_binding, cross_bytes, cross_seal = _reforge(
        prereg, lf_sha, unit_doc, packet, cross, citation_doc, archive["manual-labels.json"]
    )
    with pytest.raises(drill.BlindProtocolError):
        drill.unblind_labels(prereg, lf_sha, unit_doc, packet, cross, citation_doc, cross_bytes, cross_seal, cross_binding)

    # 3) 重复身份与缺失身份：伪造绑定/封存也被拒绝
    dup = copy.deepcopy(mapping_doc)
    dup["mapping"][b] = dict(dup["mapping"][a], blind_id=b)
    dup_binding, dup_bytes, dup_seal = _reforge(
        prereg, lf_sha, unit_doc, packet, dup, citation_doc, archive["manual-labels.json"]
    )
    with pytest.raises(drill.BlindProtocolError):
        drill.unblind_labels(prereg, lf_sha, unit_doc, packet, dup, citation_doc, dup_bytes, dup_seal, dup_binding)
    missing = copy.deepcopy(mapping_doc)
    missing["mapping"].pop(a)
    missing_binding, missing_bytes, missing_seal = _reforge(
        prereg, lf_sha, unit_doc, packet, missing, citation_doc, archive["manual-labels.json"]
    )
    with pytest.raises(drill.BlindProtocolError):
        drill.unblind_labels(prereg, lf_sha, unit_doc, packet, missing, citation_doc, missing_bytes, missing_seal, missing_binding)

    # 4) 旧包配新标签：重新生成种子不同的盲包/标签/绑定，混用旧盲包时摘要不匹配拒绝
    chunks = drill.load_referenced_chunks(prereg)
    packet2, mapping2, citation2 = drill.build_blind_packet(prereg, units, chunks, seed=drill.BLIND_SHUFFLE_SEED + 1)
    assert drill.material_sha256(packet2) != drill.material_sha256(packet)
    manual2 = drill.simulated_blind_review(packet2, prereg)
    binding2, manual2_bytes, seal2 = _reforge(prereg, lf_sha, unit_doc, packet2, mapping2, citation2, manual2)
    with pytest.raises(drill.BlindProtocolError):
        drill.unblind_labels(prereg, lf_sha, unit_doc, packet, mapping2, citation2, manual2_bytes, seal2, binding2)
    # 旧标签 + 新包（seal 与 binding2 不匹配）也拒绝
    with pytest.raises(drill.BlindProtocolError):
        drill.unblind_labels(prereg, lf_sha, unit_doc, packet2, mapping2, citation2, manual_bytes, seal, binding2)

    # 5) 伪造封存：不可评审单元被强赋标签在封存/揭盲一致性校验处被拒绝
    forged_doc = copy.deepcopy(archive["manual-labels.json"])
    non_id = next(i["blind_id"] for i in packet["items"] if not i["reviewable"])
    forged_doc["labels"][non_id] = {"reviewable": True, "label": "correct", "flags": []}
    forged_bytes = drill.dump_json_bytes(forged_doc)
    forged_seal = drill.seal_manual_labels(forged_bytes, prereg, binding)
    with pytest.raises(drill.BlindProtocolError):
        drill.unblind_labels(prereg, lf_sha, unit_doc, packet, mapping_doc, citation_doc, forged_bytes, forged_seal, binding)
    # 结构上 reviewable=false 却携带标签，封存阶段直接拒绝
    malformed_doc = copy.deepcopy(archive["manual-labels.json"])
    malformed_doc["labels"][non_id] = {"reviewable": False, "label": "correct", "flags": []}
    with pytest.raises(drill.BlindProtocolError):
        drill.seal_manual_labels(drill.dump_json_bytes(malformed_doc), prereg, binding)

    # 6) 统计前拒绝：改动揭盲文档 records（即使重算 records_canonical_sha256）/ 修改执行记录身份 / 缺 seal 都必须拒绝
    tampered_meta = copy.deepcopy(meta)
    tampered_meta["records"][0]["label"] = "correct" if tampered_meta["records"][0]["label"] != "correct" else "partial"
    tampered_meta["records_canonical_sha256"] = drill.sha256_bytes(drill.canonical_json_bytes(tampered_meta["records"]))
    with pytest.raises(drill.BlindProtocolError):
        drill.compute_metrics(prereg, unit_doc, tampered_meta, **materials, batch_binding=binding, seal=seal)
    with pytest.raises(drill.BlindProtocolError):
        drill.compute_metrics(prereg, unit_doc, meta, **materials, batch_binding=binding, seal=None)
    bad_units = copy.deepcopy(units)
    bad_units[0]["arm_top_k"] = 6 if bad_units[0]["arm_top_k"] == 3 else 3
    with pytest.raises(drill.BlindProtocolError):
        drill.compute_metrics(
            prereg, dict(unit_doc, units=bad_units), meta, **materials,
            batch_binding=binding, seal=seal,
        )


@pytest.mark.parametrize("change", ["retrieved_source", "answer", "status", "resolution"])
def test_statistics_reject_changed_execution_content(archive, change):
    prereg, lf_sha = drill.load_frozen_prereg()
    args = _args_from_archive(archive, prereg, lf_sha)
    _, _, original, packet, mapping, citations, labels, seal, binding = args
    _, meta = drill.unblind_labels(*args)
    doc = copy.deepcopy(original)
    opts = dict(packet=packet, mapping_doc=mapping, citation_map_doc=citations,
                manual_bytes=labels, batch_binding=binding, seal=seal)
    assert drill.compute_metrics(prereg, doc, meta, **opts) == archive["metrics-report.json"]
    step = next(u for u in doc["units"] if u["sequence"] == 3)
    att = step["attempts"][0]
    if change == "retrieved_source":
        att["kb_results"] = [i for i in att["kb_results"] if i["metadata"]["chunk_index"] != 22]
    elif change == "answer":
        att["answer"] = "无可用资料。"
    elif change == "resolution":
        att["citation_resolution"]["resolved_citations"] = []
    else:
        next(u for u in doc["units"] if u["sequence"] == 30)["status"] = "not_run"
    with pytest.raises(drill.BlindProtocolError, match="execution_records_sha256"):
        drill.compute_metrics(prereg, doc, meta, **opts)


def test_joint_offline_v3_contract_and_citation_integration(archive):
    joint = archive["v3-joint-validation.json"]
    assert joint["schema"] == drill.V3_JOINT_SCHEMA
    assert joint["simulated"] is True and joint["real_collection_performed"] is False
    assert joint["contract_version"] == comparison_report.STRICT_CONTRACT_VERSION
    assert joint["converter_version"] == comparison_report.CONVERTER_VERSION
    assert joint["view_mode"] == "strict"
    assert joint["citation_resolution"]["all_completed_answers_reference_consistent"] is True
    assert joint["citation_resolution"]["completed_units_checked"] == 54
    assert joint["citation_resolution"]["status_counts"] == {"ok": 54}

    inc = joint["incomplete_scenario"]
    assert inc["planned_denominators"] == {
        "baseline": {"answered": 28, "total": 30},
        "variant": {"answered": 26, "total": 30},
    }
    assert inc["results_count"] == 30
    assert inc["round_conflicts_count"] == 6
    assert inc["incomparable_reason"]
    assert inc["is_clean_real"] is False and inc["source_kind"] == "synthetic"
    assert inc["validate_rejected_as_expected"] is True and inc["validate_error"]
    inc_report = archive["v3-incomplete-report.json"]
    assert inc_report["conversion_metadata"]["converted_at"] == drill.SIM_CONVERTED_AT
    assert inc_report["conversion_metadata"]["is_clean_real"] is False
    assert inc_report["denominators"]["baseline"] == {"answered": 28, "total": 30}
    assert inc_report["denominators"]["variant"] == {"answered": 26, "total": 30}
    assert len(inc_report["results"]) == 30

    full = joint["full_observation_simulation"]
    assert full["planned_denominators"] == {
        "baseline": {"answered": 30, "total": 30},
        "variant": {"answered": 30, "total": 30},
    }
    assert full["observed_runtime_status"] == "trace_and_raw_observed"
    assert full["registered_instance_id"] == drill.EXPECTED_INSTANCE_ID
    assert full["app_instance_ids"] == [drill.EXPECTED_INSTANCE_ID]
    assert full["preflight_instance_ids"] == [drill.EXPECTED_INSTANCE_ID]
    assert full["effective_prompt_template_sha256_by_question_count"] == 10
    assert full["model_registry_verification"] == {
        "status": "mapped",
        "resolved_runtime_model_id": "qwen35-4b",
        "registered_upstream_model": "qwen3.5-4b",
        "matched_route": "answer",
    }
    assert full["strict_gaps_absent"] is True
    assert full["source_kind"] == "synthetic" and full["is_clean_real"] is False
    assert any("非真实采集" in c for c in full["attribution_conflicts"])
    assert full["validate_rejected_as_expected"] is True and full["validate_error"]
    full_report = archive["v3-full-simulation-report.json"]
    assert full_report["conversion_metadata"]["converted_at"] == drill.SIM_CONVERTED_AT
    assert full_report["conversion_metadata"]["is_clean_real"] is False
    assert full_report["source_kind"] == "synthetic"
    assert len(full_report["results"]) == 30
    assert full_report["denominators"]["baseline"] == {"answered": 30, "total": 30}

    # 真实 v3 观测契约反向校验：篡改实例或规则哈希被版本化观测契约自身捕获
    tamper = joint["v3_tamper_checks"]
    assert tamper["instance_switch_detected"]["detected"] is True
    assert any("多个实验实例" in c for c in tamper["instance_switch_detected"]["conflicts"])
    assert tamper["rule_hash_drift_detected"]["detected"] is True
    assert any("effective_prompt_template_sha256" in c and "不一致" in c for c in tamper["rule_hash_drift_detected"]["conflicts"])


def test_metrics_exact_values_and_dual_distributions(archive):
    report = archive["metrics-report.json"]
    assert report["simulated"] is True
    assert report["real_collection_performed"] is False
    assert report["prereg"] == {
        "prereg_id": "m3-ind-val-2026-12-29-v1",
        "frozen_lf_sha256": EXPECTED_LF_SHA256,
        "collection_allowed_now_in_frozen_file": False,
    }
    policies = report["predeclared_policies"]
    assert set(policies) == {
        "not_run_policy",
        "non_completed_label_policy",
        "coverage_and_anomaly_reporting",
        "blind_review_protocol",
        "blind_citation_renumbering_policy",
        "derived_strict_policy",
        "stopping_rule",
    }
    assert "单列" in policies["not_run_policy"] and "计划分母" in policies["not_run_policy"]
    assert "并报" in policies["coverage_and_anomaly_reporting"]
    assert "blind-batch-binding.json" in policies["blind_review_protocol"]
    assert "局部连续" in policies["blind_citation_renumbering_policy"]
    assert "retrieval_miss" in policies["derived_strict_policy"]
    assert "不补跑" in policies["stopping_rule"]

    met = report["metrics"]
    assert met["correct_refusal_rate"] == {
        "3": {"numerator": 10, "denominator": 12, "rate": 0.833333},
        "6": {"numerator": 9, "denominator": 12, "rate": 0.75},
    }
    assert met["false_affirmation_rate"] == {
        "3": {"numerator": 2, "denominator": 12, "rate": 0.166667},
        "6": {"numerator": 1, "denominator": 12, "rate": 0.083333},
    }
    # 冻结判据：引用来源允许/必需覆盖 + 冻结来源切片正文含事实短语（按正式引用解析回连）
    assert met["citation_support_strict_rate"] == {
        "3": {"numerator": 12, "denominator": 18, "rate": 0.666667},
        "6": {"numerator": 15, "denominator": 18, "rate": 0.833333},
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

    expected_paired = {
        "pairs": 30,
        "baseline_correct_variant_not": 2,
        "variant_correct_baseline_not": 5,
        "n_discordant": 7,
        "exact_binomial_two_sided_p": 0.453125,
    }
    for key in ("paired_discordant_counts", "paired_discordant_counts_human_blind"):
        got = {k: met[key][k] for k in expected_paired}
        assert got == expected_paired
        assert "distribution_basis" in met[key] and "note" in met[key]
    assert "derived_strict" in met["paired_discordant_counts"]["distribution_basis"]
    assert "human_blind_label" in met["paired_discordant_counts_human_blind"]["distribution_basis"]

    # retrieval_miss 单列：仅 MS-1 K3 的三步（人工 partial 保留，派生 strict incorrect）
    miss = met["retrieval_miss_units"]
    assert [m["sequence"] for m in miss] == [4, 25, 47]
    for m in miss:
        assert (m["question_id"], m["arm_top_k"], m["human_label"], m["derived_strict_label"]) == (
            "MS-1",
            3,
            "partial",
            "incorrect",
        )
        assert "retrieval_miss" in m["derived_strict_flags"]
        assert m["required_chunk_indices"] == [1, 22]
        assert 22 not in m["kb_results_chunks"]
    # 检索齐全但只引一源（第 48 步）与缺短语（第 60 步）均不得混入 retrieval_miss
    assert 48 not in {m["sequence"] for m in miss}
    assert 60 not in {m["sequence"] for m in miss}
    derived = {r["sequence"]: r for r in archive["derived-strict-labels.json"]["records"]}
    assert derived[48]["retrieval_miss"] is False and derived[48]["derived_strict_label"] == "partial"
    assert derived[60]["retrieval_miss"] is False and derived[60]["derived_strict_label"] == "partial"

    zero_not_assessed = {"failed": 0, "guard_rejected": 0, "not_run": 0}
    expected_human = {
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
    assert met["strict_correct_by_category"] == expected_human
    expected_derived = copy.deepcopy(expected_human)
    expected_derived["3"]["multi_source_facts"].update(partial=0, incorrect=3)
    assert met["derived_strict_by_category"] == expected_derived
    for arm, expected_correct_total in (("3", 20), ("6", 23)):
        for field in ("strict_correct_by_category", "derived_strict_by_category"):
            total = 0
            for cell in met[field][arm].values():
                covered = cell["correct"] + cell["partial"] + cell["incorrect"] + sum(cell["not_assessed"].values())
                assert covered == cell["planned_denominator"] == 6
                total += cell["correct"]
            assert total == expected_correct_total
    assert report["label_distributions"]["strict_correct_by_category_basis"] == "human_blind"
    assert report["label_distributions"]["derived_strict_by_category_basis"] == "derived_strict"


def test_drill_is_offline_and_never_claims_real_collection(archive):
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
    # 联合复验使用的确为合入 #133 后的真实 v3 契约与正式引用解析版本
    joint = archive["v3-joint-validation.json"]
    assert joint["converter_version"] == comparison_report.CONVERTER_VERSION == "m3-04b-comparison-v3"
    assert joint["contract_version"] == comparison_report.STRICT_CONTRACT_VERSION == "m3-04b-strict-observation-contract-v3"
    assert joint["scoring_version"] == "m3-04b-scoring-v2"
    assert joint["source_resolution_version"] == "final-sources-v1"