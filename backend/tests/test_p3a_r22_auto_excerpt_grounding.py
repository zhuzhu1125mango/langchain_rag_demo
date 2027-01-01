"""P1-A：auto_excerpt 必须是可核验原文摘录，禁止追加断言冒充原文。

反例：在合法引文前添加引文完全没有的约会时间，旧实现用双向包含关系放行，
接口返回 201 且 provenance=auto_excerpt、review.status=ok。本回归要求：
- 自动摘录正文规范化后必须与某条 citation.quote 完全一致（或 citation 本身
  绑定准确子区间并逐字/哈希一致）；
- 更短片段、否定前缀、换数字、新增事实一律拒绝，整批失败、零草稿；
- 同文异源仍按 note_id/version/range/quote/hash 身份核对，不能靠文本相似；
- 正常摘录与仅空白/换行规范化差异继续通过。
"""

from __future__ import annotations

import json

import pytest

from src.models.personal_writing import PersonalWritingVersion
from src.services import personal_generation_config as gen_config
from src.services import personal_generation_provider as gen_provider
from src.services import personal_generation_validation as gen_validation
from src.services import personal_memory_service as mem_svc
from test_p3a_b2b01_generation_batches import (
    _enable_settings,
    _gen_payload,
    _setup_writing,
)
from test_p3a_b2b02_r12_r14 import _generate
from test_p3a_writing import _client, _confirm, _create_writing, _note, _snapshot, env  # noqa: F401


@pytest.fixture(autouse=True)
def _reset_globals():
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)
    yield
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)


SNAPSHOT = "snap-p1a"
BODY_A = "合成笔记A：会议定于下午3点开始，地点在二楼阅览室。"
BODY_B = "合成笔记B：会议定于下午3点开始，地点在二楼阅览室。"


def _material(note_id="note-a", text=BODY_A, pid="p-a1", start=0, end=None):
    end = len(text) if end is None else end
    return {
        "snapshot_id": SNAPSHOT,
        "note_id": note_id,
        "note_version": 1,
        "note_active": True,
        "note_text": text,
        "paragraphs": [
            {
                "paragraph_id": pid,
                "char_start": start,
                "char_end": end,
                "quote_hash": mem_svc.quote_hash(text[start:end]),
            }
        ],
    }


def _excerpt_output(text=None, *, cite=None, quote=None, start=0, end=None):
    quote_text = quote if quote is not None else BODY_A
    end = len(quote_text) if end is None else end
    citation = cite or {
        "snapshot_id": SNAPSHOT,
        "note_id": "note-a",
        "note_version": 1,
        "char_start": start,
        "char_end": end,
        "quote": quote_text,
        "quote_hash": mem_svc.quote_hash(quote_text),
        "paragraph_id": "p-a1",
    }
    return {
        "title": "合成标题",
        "status": "ok",
        "warnings": [],
        "missing_points": [],
        "paragraphs": [
            {
                "paragraph_id": "p-o1",
                "role": "heading",
                "text": "一、合成提纲",
                "provenance": "auto_heading",
                "citations": [],
                "review": {"status": "ok", "reason": None},
            },
            {
                "paragraph_id": "p-o2",
                "role": "paragraph",
                "text": BODY_A if text is None else text,
                "provenance": "auto_excerpt",
                "citations": [citation],
                "review": {"status": "ok", "reason": None},
            },
        ],
    }


def test_p1a_normal_excerpt_and_whitespace_normalization_pass():
    out = _excerpt_output()
    assert gen_validation.validate_output_schema(out, heading_base_ids={"o1"}) == []
    # 仅首尾空白 / 换行规范化差异不应误伤正常摘录。
    padded = _excerpt_output(text="\n  " + BODY_A + " \r\n")
    assert gen_validation.validate_output_schema(padded, heading_base_ids={"o1"}) == []


@pytest.mark.parametrize(
    "bad_text",
    [
        "新增事实：明天上午七点见面。" + BODY_A,  # 新增事实
        "并不是：" + BODY_A,  # 否定前缀
        BODY_A.replace("3点", "7点"),  # 换数字
        BODY_A[:8],  # 只引用片段，却沿用整段 citation 区间/引文
        BODY_A + "（另改到周五）",  # 追加断言
    ],
)
def test_p1a_auto_excerpt_rejects_extra_or_partial_claims(bad_text):
    out = _excerpt_output(text=bad_text)
    errors = gen_validation.validate_output_schema(out, heading_base_ids={"o1"})
    assert any("excerpt_text_not_grounded" in e for e in errors), (bad_text, errors)


def test_p1a_valid_shorter_excerpt_requires_exact_subrange_and_hash():
    # 合法更短摘录：citation 本身绑定准确子区间，quote/hash 与子区间一致，正文逐字一致。
    start, end = 6, 16
    short_quote = BODY_A[start:end]
    assert short_quote == "会议定于下午3点开始"
    material = _material(text=BODY_A)
    out = _excerpt_output(
        text=short_quote,
        quote=short_quote,
        start=start,
        end=end,
        cite={
            "snapshot_id": SNAPSHOT,
            "note_id": "note-a",
            "note_version": 1,
            "char_start": start,
            "char_end": end,
            "quote": short_quote,
            "quote_hash": mem_svc.quote_hash(short_quote),
            "paragraph_id": "p-a1",
        },
    )
    assert gen_validation.validate_output_schema(out, heading_base_ids={"o1"}) == []
    assert gen_validation.verify_citations(
        out, snapshot_id=SNAPSHOT, materials=[material]
    ) == []

    # 子区间 hash 不匹配仍拒绝。
    bad_hash = json.loads(json.dumps(out))
    bad_hash["paragraphs"][1]["citations"][0]["quote_hash"] = "0" * 64
    errors = gen_validation.verify_citations(
        bad_hash, snapshot_id=SNAPSHOT, materials=[material]
    )
    assert any("quote_hash_mismatch" in e for e in errors), errors


def test_p1a_same_text_other_source_not_grounded_by_text_similarity():
    # 快照只有 note-a；模型伪造同文的 note-b 身份。文本完全一样也不能放行。
    material = _material(note_id="note-a", text=BODY_B)
    out = _excerpt_output(
        text=BODY_B,
        quote=BODY_B,
        cite={
            "snapshot_id": SNAPSHOT,
            "note_id": "note-b",
            "note_version": 1,
            "char_start": 0,
            "char_end": len(BODY_B),
            "quote": BODY_B,
            "quote_hash": mem_svc.quote_hash(BODY_B),
            "paragraph_id": "p-b1",
        },
    )
    assert gen_validation.validate_output_schema(out, heading_base_ids={"o1"}) == []
    errors = gen_validation.verify_citations(
        out, snapshot_id=SNAPSHOT, materials=[material]
    )
    assert any("note_not_in_snapshot" in e for e in errors), errors


def _setup_with_body(env, body: str, prefix: str):
    client, _ = _client(env, env["user_a"])
    nid = _note(env, env["user_a"], f"{prefix}-note", title="P1A 合成素材", body=body)
    snap = _snapshot(client, [nid], f"{prefix}-snap")
    created = _create_writing(client, snap["snapshot"]["id"], f"{prefix}-w")
    wid = created["writing"]["id"]
    outline = created["version"]
    conf = _confirm(client, wid, outline["version"], f"{prefix}-conf")
    assert conf.status_code == 201, conf.text
    return client, nid, snap, wid, outline


@pytest.mark.parametrize("mode", ["new_fact", "negation", "number", "partial"])
def test_p1a_service_rejects_mislabeled_excerpt_atomically(env, mode):
    _enable_settings()
    body = "合成记录：会议定于下午3点开始，地点在二楼阅览室。\n\n第二段合成说明。"

    class _BadExcerptProvider(gen_provider.SimulatedGenerationModel):
        async def generate(self, *, request):
            result = await super().generate(request=request)
            for variant_output in result.variants.values():
                for para in variant_output["paragraphs"]:
                    if para.get("provenance") != "auto_excerpt" or not para.get("citations"):
                        continue
                    quote = para["citations"][0]["quote"]
                    if mode == "new_fact":
                        para["text"] = "新增事实：明天上午七点见面。" + quote
                    elif mode == "negation":
                        para["text"] = "并不是：" + quote
                    elif mode == "number":
                        para["text"] = quote.replace("3点", "7点")
                    else:
                        para["text"] = quote[:8]
                    break
            return result

    client, _nid, snap, wid, outline = _setup_with_body(env, body, f"p1a-{mode}")
    r = _generate(
        client, snap, outline, wid, f"p1a-{mode}-gen",
        variants=["original_voice", "literary_prose"],
        provider=_BadExcerptProvider(),
    )
    assert r.status_code == 409, (mode, r.text)
    detail = r.json()["detail"]
    assert detail["code"] == "output_schema_invalid", (mode, detail)
    assert detail["versions_summary"] == []
    errors = (detail["batch"].get("progress") or {}).get("validation_errors") or []
    assert any("excerpt_text_not_grounded" in e for e in errors), (mode, errors)
    assert env["session"].query(PersonalWritingVersion).filter_by(
        writing_id=wid, kind="draft"
    ).count() == 0
    # 响应与批次 progress 只返回安全错误码，不回显新增断言正文。
    assert "明天上午七点" not in r.text
    assert "并不是" not in r.text


def test_p1a_service_normal_excerpt_still_succeeds(env):
    _enable_settings()
    client, _nid, snap, _created, wid, outline = _setup_writing(
        env, req_prefix="p1a-ok"
    )
    r = _generate(
        client, snap, outline, wid, "p1a-ok-gen",
        provider=gen_provider.SimulatedGenerationModel(),
    )
    assert r.status_code == 201, r.text
    summaries = r.json()["versions_summary"]
    assert len(summaries) == 2
    for summary in summaries:
        detail = client.get(
            f"/api/personal/writings/{wid}/versions/{summary['version']}"
        ).json()["version"]
        facts = [p for p in detail["paragraphs"] if p.get("provenance") == "auto_excerpt"]
        assert facts
        for para in facts:
            quotes = [c.get("quote") for c in para.get("citations") or []]
            normalized_text = mem_svc.normalize_quote_text(para["text"])
            assert any(
                normalized_text == mem_svc.normalize_quote_text(q)
                for q in quotes
                if isinstance(q, str)
            ), para
            assert (para.get("review") or {}).get("status") == "ok"
