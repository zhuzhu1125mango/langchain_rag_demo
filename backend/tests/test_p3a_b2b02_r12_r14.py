"""R12（删除残留/错误泄露）+ R14（严格校验兑现双稿与来源契约）正式回归。

全部使用内存 SQLite 与合成数据，无网络、无私人数据；PG 对应用例见
test_p3a_b2b02_postgres.py。
"""

from __future__ import annotations

import asyncio
import json

import pytest

from src.models.personal_writing import (
    PersonalWritingGenerationBatch,
    PersonalWritingVersion,
)
from src.services import account_service
from src.services import personal_generation_config as gen_config
from src.services import personal_generation_provider as gen_provider
from src.services import personal_generation_validation as gen_validation
from src.services import personal_memory_service as mem_svc
from src.services import personal_notes_service as notes_svc
from test_p3a_b2b01_generation_batches import _enable_settings, _gen_payload
from test_p3a_b2b02_generation_validation import (
    _ScriptedProvider,
    _first_citation,
    _setup_with_secret,
)
from test_p3a_writing import (
    _client,
    _confirm,
    _create_writing,
    _note,
    _snapshot,
    env,  # noqa: F401
)


@pytest.fixture(autouse=True)
def _reset_globals():
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)
    yield
    gen_config.reset_settings_cache()
    gen_provider.set_test_provider(None)


def _generate(client, snap, outline, wid, req_id, *, variants=None, provider=None):
    if provider is not None:
        gen_provider.set_test_provider(provider)
    return client.post(
        f"/api/personal/writings/{wid}/generate",
        json=_gen_payload(snap, outline, req_id=req_id, variants=variants),
    )


# ---------------------------------------------------------------------------
# R12：永久删除后嵌套 citation / 导出 / 批次 / 账号导出零标记
# ---------------------------------------------------------------------------


def test_r12_permanent_delete_scrubs_nested_citations_everywhere(env):
    _enable_settings()
    client, nid, secret, snap, wid, outline = _setup_with_secret(env, req_prefix="r12del")

    r = _generate(client, snap, outline, wid, "r12del-gen")
    assert r.status_code == 201, r.text
    summaries = r.json()["versions_summary"]
    assert len(summaries) == 2
    version_nums = [v["version"] for v in summaries]

    # 删除前：嵌套 citation 确实携带合成原文（证明探针有效）。
    before = client.get(f"/api/personal/writings/{wid}/versions/{version_nums[0]}").json()
    assert secret in json.dumps(before["version"]["paragraphs"], ensure_ascii=False)

    deleted = asyncio.run(
        notes_svc.delete_note(
            env["db"],
            user_id=env["user_a"],
            note_id=nid,
            payload={"client_request_id": "r12del-delete", "expected_version": 1,
                     "permanent": True},
        )
    )
    assert deleted.status_code == 200
    env["session"].expire_all()

    # 1) 版本详情：段落与嵌套 citation 均无标记，citation 标记不可用。
    for num in version_nums:
        got = client.get(f"/api/personal/writings/{wid}/versions/{num}")
        assert got.status_code == 200, got.text
        text = got.text
        assert secret not in text
        payload = got.json()
        for para in payload["version"]["paragraphs"]:
            for cite in para.get("citations") or []:
                assert cite.get("quote") is None
                assert cite.get("available") is False

    # 2) JSON / Markdown 导出。
    for num in version_nums:
        j = client.get(f"/api/personal/writings/{wid}/export?format=json&version={num}")
        assert j.status_code == 200
        assert secret not in j.text
        md = client.get(f"/api/personal/writings/{wid}/export?format=markdown&version={num}")
        assert md.status_code == 200
        assert secret not in md.text

    # 3) 来源图。
    sm = client.get(f"/api/personal/writings/{wid}/source-map")
    assert sm.status_code == 200
    assert secret not in sm.text

    # 4) 批次轮询与批次表。
    batch_id = r.json()["batch"]["id"]
    poll = client.get(f"/api/personal/writings/{wid}/generation-batches/{batch_id}")
    assert secret not in poll.text
    row = env["session"].query(PersonalWritingGenerationBatch).one()
    assert secret not in json.dumps(row.progress or {}, ensure_ascii=False)
    assert secret not in (row.error_message or "")

    # 5) DB 不可变版本 JSON 本体也已清除嵌套 quote。
    for version in env["session"].query(PersonalWritingVersion).filter_by(
        writing_id=wid, kind="draft"
    ):
        assert secret not in json.dumps(version.content_json, ensure_ascii=False)

    # 6) 整账号 personal_writings 分区。
    account = asyncio.run(account_service.export_user_data(env["db"], env["user_a"]))
    assert secret not in json.dumps(account.get("personal_writings"), ensure_ascii=False)

    # 7) 清理状态收敛为 cleaned，且嵌套引用清理计入审计。
    from src.models.personal_writing import PersonalWriting

    writing = env["session"].query(PersonalWriting).filter_by(id=wid).one()
    assert writing.derived_cleanup_status == "cleaned"
    detail = writing.derived_cleanup_detail or {}
    assert detail.get("nested_citations_scrubbed", 0) >= 1
    assert detail.get("has_nested_citations") is True


def test_r12_withdraw_authorization_hides_writing_quote_but_keeps_note_export(env):
    _enable_settings()
    client, nid, secret, snap, wid, outline = _setup_with_secret(env, req_prefix="r12wd")

    r = _generate(client, snap, outline, wid, "r12wd-gen")
    assert r.status_code == 201, r.text
    num = r.json()["versions_summary"][0]["version"]

    # 仅撤回快照使用授权：不删笔记、不删修订。
    asyncio.run(
        mem_svc.withdraw_snapshot_authorization(
            env["db"], user_id=env["user_a"], snapshot_id=snap["snapshot"]["id"]
        )
    )
    env["session"].expire_all()

    got = client.get(f"/api/personal/writings/{wid}/versions/{num}")
    assert secret not in got.text
    export = client.get(f"/api/personal/writings/{wid}/export?format=json&version={num}")
    assert secret not in export.text

    # 私人笔记本身仍可在账号导出的 personal_notes 分区读到原文。
    account = asyncio.run(account_service.export_user_data(env["db"], env["user_a"]))
    notes_blob = json.dumps(account.get("personal_notes"), ensure_ascii=False)
    assert secret in notes_blob
    writings_blob = json.dumps(account.get("personal_writings"), ensure_ascii=False)
    assert secret not in writings_blob


# ---------------------------------------------------------------------------
# R14：类型健壮性 / 错误安全（探针 badkey/badtype/badversion/falseheading/empty）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mutate_name",
    ["badkey", "badtype", "badversion", "falseheading", "empty"],
)
def test_r14_malformed_output_safe_failure_no_leak(env, mutate_name):
    _enable_settings()
    client, _, secret, snap, wid, outline = _setup_with_secret(
        env, req_prefix=f"r14-{mutate_name}"
    )

    def _mutate(request, result):
        output = result.variants["original_voice"]
        if mutate_name == "badkey":
            output[secret] = "synthetic"
        elif mutate_name == "badtype":
            output["status"] = []
        elif mutate_name == "badversion":
            _first_citation(result)["note_version"] = "NON-INTEGER"
        elif mutate_name == "falseheading":
            para = output["paragraphs"][1]
            para.update(
                {"role": "paragraph", "provenance": "auto_heading",
                 "text": "unverified claim", "citations": []}
            )
        elif mutate_name == "empty":
            output["paragraphs"] = []

    r = _generate(
        client, snap, outline, wid, f"r14-{mutate_name}-gen",
        variants=["original_voice"], provider=_ScriptedProvider(mutate=_mutate),
    )
    assert r.status_code == 409, (mutate_name, r.text)
    detail = r.json()["detail"]
    assert detail["batch"]["status"] == "failed"
    assert detail["versions_summary"] == []
    assert env["session"].query(PersonalWritingVersion).filter_by(
        writing_id=wid, kind="draft"
    ).count() == 0
    # 未知键名、正文、非法原始值均不得回显。
    assert secret not in r.text
    row = env["session"].query(PersonalWritingGenerationBatch).one()
    progress_text = json.dumps(row.progress or {}, ensure_ascii=False)
    assert secret not in progress_text
    assert "NON-INTEGER" not in progress_text
    assert "unverified claim" not in progress_text
    assert row.error_message and "NON-INTEGER" not in row.error_message


def test_r14_validator_type_robustness_direct():
    # 任何畸形类型都不得抛 TypeError/ValueError。
    base = {
        "title": "t", "status": "ok", "warnings": [], "missing_points": [],
        "paragraphs": [
            {"paragraph_id": "p-o1", "role": "heading", "text": "h",
             "provenance": "auto_heading", "citations": [],
             "review": {"status": "ok", "reason": None}},
        ],
    }
    mutants = [
        {"status": []},
        {"paragraphs": "x"},
        {"paragraphs": [{"paragraph_id": "p-o1", "role": [], "provenance": "x"}]},
        {"paragraphs": [{"paragraph_id": "p-o1", "role": "paragraph",
                         "provenance": [], "review": "x", "citations": "x"}]},
        {"paragraphs": [{"paragraph_id": "p-o1", "role": "paragraph",
                         "provenance": "auto_excerpt",
                         "citations": [{"note_version": "1", "note_id": 1}]}]},
    ]
    for mutant in mutants:
        output = json.loads(json.dumps(base))
        output.update(mutant)
        errors = gen_validation.validate_output_schema(
            output, heading_base_ids={"o1"}
        )
        assert isinstance(errors, list) and errors


# ---------------------------------------------------------------------------
# R14：多变体原子性（第一/第二变体 partial/refused/缺失/空稿）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "faults,expected_code",
    [
        ({"original_voice": ["partial_output"]}, "output_partial"),
        ({"literary_prose": ["partial_output"]}, "output_partial"),
        ({"original_voice": ["refused_output"]}, "model_refused"),
        ({"literary_prose": ["refused_output"]}, "model_refused"),
        ({"original_voice": ["empty_output"]}, "model_refused"),
        ({"literary_prose": ["empty_output"]}, "model_refused"),
    ],
)
def test_r14_variant_failure_is_atomic(env, faults, expected_code):
    _enable_settings()
    client, _, _secret, snap, wid, outline = _setup_with_secret(
        env, req_prefix=f"atom-{expected_code}-{list(faults)[0]}"
    )
    provider = gen_provider.SimulatedGenerationModel(faults_by_variant=faults)
    r = _generate(client, snap, outline, wid, "atom-gen", provider=provider)
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail["code"] == expected_code, detail
    assert detail["versions_summary"] == []
    assert env["session"].query(PersonalWritingVersion).filter_by(
        writing_id=wid, kind="draft"
    ).count() == 0


def test_r14_missing_second_variant_is_atomic(env):
    _enable_settings()
    client, _, _secret, snap, wid, outline = _setup_with_secret(env, req_prefix="missing")

    class _OnlyFirst(gen_provider.GenerationModelProvider):
        async def generate(self, *, request):
            sim = gen_provider.SimulatedGenerationModel()
            result = await sim.generate(request=request)
            result.variants.pop("literary_prose", None)
            return result

    r = _generate(client, snap, outline, wid, "missing-gen", provider=_OnlyFirst())
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "output_schema_invalid"
    assert env["session"].query(PersonalWritingVersion).filter_by(
        writing_id=wid, kind="draft"
    ).count() == 0


# ---------------------------------------------------------------------------
# R14：角色集合与摘录对齐 / 标题派生
# ---------------------------------------------------------------------------


def test_r14_role_whitelist_and_excerpt_grounding():
    heading = {
        "paragraph_id": "p-o1", "role": "heading", "text": "标题",
        "provenance": "auto_heading", "citations": [],
        "review": {"status": "ok", "reason": None},
    }
    cite = {
        "snapshot_id": "s1", "note_id": "n1", "note_version": 1,
        "char_start": 0, "char_end": 4, "quote": "原文摘录",
        "quote_hash": "x", "paragraph_id": "m1",
    }
    excerpt = {
        "paragraph_id": "p-o2", "role": "paragraph", "text": "原文摘录",
        "provenance": "auto_excerpt", "citations": [cite],
        "review": {"status": "ok", "reason": None},
    }
    base = {"title": "t", "status": "ok", "warnings": [], "missing_points": [],
            "paragraphs": [heading, excerpt]}

    assert gen_validation.validate_output_schema(
        base, heading_base_ids={"o1"}
    ) == []

    # list_item 不在保存侧角色集合，拒绝。
    bad_role = json.loads(json.dumps(base))
    bad_role["paragraphs"][1]["role"] = "list_item"
    assert any("bad_role" in e for e in gen_validation.validate_output_schema(
        bad_role, heading_base_ids={"o1"}))

    # quote 角色合法。
    quote_role = json.loads(json.dumps(base))
    quote_role["paragraphs"][1]["role"] = "quote"
    assert not any("bad_role" in e for e in gen_validation.validate_output_schema(
        quote_role, heading_base_ids={"o1"}))

    # 替换 auto_excerpt 正文但沿用有效引用 → 拒绝。
    swapped = json.loads(json.dumps(base))
    swapped["paragraphs"][1]["text"] = "完全无关的主张"
    errors = gen_validation.validate_output_schema(swapped, heading_base_ids={"o1"})
    assert any("excerpt_text_not_grounded" in e for e in errors), errors

    # 改为 rewritten_pending_review + needs_verification 后允许措辞不同（仍需引用）。
    rewritten = json.loads(json.dumps(base))
    rewritten["paragraphs"][1].update({
        "provenance": "rewritten_pending_review",
        "text": "作者对原文的改写表述",
        "review": {"status": "needs_verification", "reason": None},
    })
    assert gen_validation.validate_output_schema(
        rewritten, heading_base_ids={"o1"}
    ) == []

    # 普通 paragraph 冒充 auto_heading 且无服务端标题依据 → 拒绝。
    fake_heading = json.loads(json.dumps(base))
    fake_heading["paragraphs"][1] = {
        "paragraph_id": "p-o9", "role": "paragraph", "text": "假标题",
        "provenance": "auto_heading", "citations": [],
        "review": {"status": "ok", "reason": None},
    }
    errors = gen_validation.validate_output_schema(
        fake_heading, heading_base_ids={"o1"}
    )
    assert any("auto_heading_not_server_derived" in e for e in errors), errors


# ---------------------------------------------------------------------------
# R14：同文两篇笔记 + 提纲两来源：必须按提纲段绑定，禁止首个片段兜底
# ---------------------------------------------------------------------------


def test_r14_same_text_two_notes_bound_per_outline_paragraph(env):
    _enable_settings()
    client, _ = _client(env, env["user_a"])
    body = "同一段合成正文，用于验证同文异篇身份绑定。"
    n1 = _note(env, env["user_a"], "same-n1", title="同文甲", body=body)
    n2 = _note(env, env["user_a"], "same-n2", title="同文乙", body=body)
    snap = _snapshot(client, [n1, n2], "same-snap")
    created = _create_writing(client, snap["snapshot"]["id"], "same-w")
    wid = created["writing"]["id"]
    outline = created["version"]
    assert _confirm(client, wid, outline["version"], "same-conf").status_code == 201

    r = _generate(client, snap, outline, wid, "same-gen")
    assert r.status_code == 201, r.text
    draft_num = r.json()["versions_summary"][0]["version"]
    detail = client.get(f"/api/personal/writings/{wid}/versions/{draft_num}").json()
    cited_notes = {
        cite["note_id"]
        for para in detail["version"]["paragraphs"]
        for cite in para.get("citations", [])
    }
    assert {n1, n2}.issubset(cited_notes), cited_notes

    # 第二版（literary）若只引用第一篇，绑定覆盖校验必须整批拒绝且零版本。
    class _MisbindSecond(gen_provider.GenerationModelProvider):
        async def generate(self, *, request):
            result = await gen_provider.SimulatedGenerationModel().generate(request=request)
            n1_template = next(
                cite
                for vo in result.variants.values()
                for para in vo["paragraphs"]
                for cite in para.get("citations", [])
                if cite.get("note_id") == n1
            )
            for variant_output in result.variants.values():
                for para in variant_output["paragraphs"]:
                    for cite in para.get("citations", []):
                        # 保留合法结构，但把第二篇提纲段的引用错绑到第一篇：
                        # 同文异篇也必须按 note_id/版本/范围的提纲绑定拒绝。
                        if cite.get("note_id") == n2:
                            cite["note_id"] = n1
                            cite["paragraph_id"] = n1_template.get("paragraph_id")
            return result

    # 用新作品避免活跃批次冲突。
    created2 = _create_writing(client, snap["snapshot"]["id"], "same-w2")
    wid2 = created2["writing"]["id"]
    outline2 = created2["version"]
    assert _confirm(client, wid2, outline2["version"], "same-conf2").status_code == 201
    r2 = _generate(
        client, snap, outline2, wid2, "same-gen2",
        provider=_MisbindSecond(),
    )
    assert r2.status_code == 409, r2.text
    assert r2.json()["detail"]["code"] == "citation_invalid"
    assert env["session"].query(PersonalWritingVersion).filter_by(
        writing_id=wid2, kind="draft"
    ).count() == 0


# ---------------------------------------------------------------------------
# R14：生成草稿角色原样采纳再保存的往返
# ---------------------------------------------------------------------------


def test_r14_generated_draft_role_roundtrip_save(env):
    _enable_settings()
    client, _, _secret, snap, wid, outline = _setup_with_secret(env, req_prefix="role-rt")
    r = _generate(client, snap, outline, wid, "role-rt-gen")
    assert r.status_code == 201, r.text
    draft = r.json()["versions_summary"][0]
    draft_detail = client.get(
        f"/api/personal/writings/{wid}/versions/{draft['version']}"
    ).json()["version"]

    current = client.get(f"/api/personal/writings/{wid}").json()["writing"]["current_version"]
    paragraphs = [
        {k: p[k] for k in ("paragraph_id", "role", "text")}
        for p in draft_detail["paragraphs"]
    ]
    # 追加一个 quote 角色段，验证保存侧角色集合一致接受。
    paragraphs.append({
        "paragraph_id": "p-quote-1", "role": "quote", "text": "引用角色往返",
    })
    save = client.post(
        f"/api/personal/writings/{wid}/versions",
        json={
            "client_request_id": "role-rt-save",
            "parent_version_id": draft["id"],
            "expected_version": current,
            "title": draft_detail["title"],
            "paragraphs": paragraphs,
        },
    )
    assert save.status_code == 201, save.text
    saved_num = save.json()["version"]["version"]
    got = client.get(f"/api/personal/writings/{wid}/versions/{saved_num}").json()
    roles = {p["role"] for p in got["version"]["paragraphs"]}
    assert "quote" in roles
    assert roles <= {"heading", "paragraph", "quote"}
