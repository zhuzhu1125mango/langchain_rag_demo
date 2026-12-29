"""B0-2 选集导出必须绑定预览指纹（expected_selection_sha256），变化返回 409 且不输出正文。"""

import uuid

import pytest

from tests.test_p1_03_material_selection import _api, _create, env  # noqa: F401

EP_PREVIEW = "/api/personal/notes/material-preview"
EP_EXPORT = "/api/personal/notes/material-export"


def _sha(c, q):
    r = c.post(EP_PREVIEW, json=q)
    assert r.status_code == 200, r.text
    return r.json()["selection_sha256"]


def _export_both(c, q):
    return (
        c.post(f"{EP_EXPORT}?format=json", json=q),
        c.post(f"{EP_EXPORT}?format=markdown", json=q),
    )


def test_reviewer_counterexample_new_note_never_previewed_blocked():
    # 与 review-40f2312/selection.py 同构：预览 shared 只有 approved，随后新增同标签 never-previewed
    from tests.test_p1_03_material_selection import env as _env_fixture

    g = _env_fixture.__wrapped__()
    e = next(g)
    try:
        c = _api(e)

        def add(title):
            return _create(c, title, title=title, body=f"{title}-BODY-SECRET", event_time="2026-12-28T16:30:00Z", tags=["shared"])

        add("approved")
        q = {"tags": ["shared"], "timezone": "Asia/Shanghai"}
        before_sha = _sha(c, q)
        add("never-previewed")

        # 带旧指纹：JSON 与 Markdown 均 409 selection_changed，且不泄露任何正文
        rj, rm = _export_both(c, {**q, "expected_selection_sha256": before_sha})
        assert rj.status_code == 409 and rm.status_code == 409
        assert rj.json()["detail"]["code"] == "selection_changed"
        assert rm.json()["detail"]["code"] == "selection_changed"
        for resp in (rj, rm):
            assert "never-previewed-BODY-SECRET" not in resp.text
            assert "approved-BODY-SECRET" not in resp.text

        # 不带指纹或指纹格式非法：拒绝（400），不静默导出
        rj0, rm0 = _export_both(c, q)
        assert rj0.status_code == 400 and rm0.status_code == 400
        rj_bad = c.post(EP_EXPORT, json={**q, "expected_selection_sha256": "not-a-sha"})
        assert rj_bad.status_code == 400

        # 重新预览后再导出（传新指纹）→ 成功且范围与最新预览完全一致
        new_sha = _sha(c, q)
        assert new_sha != before_sha
        ok_j, ok_m = _export_both(c, {**q, "expected_selection_sha256": new_sha})
        assert ok_j.status_code == 200 and ok_m.status_code == 200
        assert ok_j.json()["item_count"] == 2
        assert ok_j.json()["selection_sha256"] == new_sha
        assert "never-previewed-BODY-SECRET" in ok_m.text

        # 日历非法日期统一 400（与 from=2026-02-30 一致），不报 500
        assert c.post(EP_PREVIEW, json={"date": "2026-02-30"}).status_code == 400
        assert c.post(EP_PREVIEW, json={"from": "2026-02-30"}).status_code == 400
        assert c.post(f"{EP_EXPORT}?format=json", json={"date": "2026-02-30"}).status_code == 400
    finally:
        g.close()


@pytest.mark.parametrize("change_kind", ["add", "edit", "delete", "replace_same_count", "tag_change"])
def test_selection_mutations_between_preview_and_export_return_409(env, change_kind):  # noqa: F811
    c = _api(env)
    a = _create(c, f"a-{change_kind}", title=f"标题A-{change_kind}", body=f"正文A-{change_kind}",
                event_time="2026-12-28T10:00:00Z", tags=["keep"])
    b = _create(c, f"b-{change_kind}", title=f"标题B-{change_kind}", body=f"正文B-{change_kind}",
                event_time="2026-12-28T11:00:00Z", tags=["keep"])
    q = {"tags": ["keep"], "timezone": "UTC"}
    sha = _sha(c, q)

    if change_kind == "add":
        _create(c, "added", title="新增标题", body="新增正文", event_time="2026-12-28T12:00:00Z", tags=["keep"])
    elif change_kind == "edit":
        r = c.patch(f"/api/personal/notes/{a}", json={
            "client_request_id": f"edit-{uuid.uuid4().hex[:8]}", "expected_version": 1,
            "body": f"正文A-{change_kind}-已修改", "title": f"标题A-{change_kind}",
        })
        assert r.status_code == 200, r.text
    elif change_kind == "delete":
        r = c.request("DELETE", f"/api/personal/notes/{a}", json={"client_request_id": f"del-{uuid.uuid4().hex[:8]}"})
        assert r.status_code in (200, 202, 204), r.text
    elif change_kind == "replace_same_count":
        # 同数量替换：删除 a 同时新增 c，条数仍为 2 但选集指纹必须变化
        c.request("DELETE", f"/api/personal/notes/{a}", json={"client_request_id": f"del-{uuid.uuid4().hex[:8]}"})
        _create(c, "replacement", title="替换者", body="同数量替换正文", event_time="2026-12-28T12:30:00Z", tags=["keep"])
    elif change_kind == "tag_change":
        r = c.patch(f"/api/personal/notes/{b}", json={
            "client_request_id": f"tag-{uuid.uuid4().hex[:8]}", "expected_version": 1,
            "tags": ["keep", "新标签"],
        })
        assert r.status_code == 200, r.text

    rj, rm = _export_both(c, {**q, "expected_selection_sha256": sha})
    assert rj.status_code == 409 and rm.status_code == 409
    assert rj.json()["detail"]["code"] == "selection_changed"
    assert b"items" not in rj.content

    # 稳定导出（不改动）：用当前预览指纹可成功
    cur_sha = _sha(c, q)
    ok_j, ok_m = _export_both(c, {**q, "expected_selection_sha256": cur_sha})
    assert ok_j.status_code == 200 and ok_m.status_code == 200


def test_filter_tag_and_exclusion_changes_change_sha(env):  # noqa: F811
    c = _api(env)
    a = _create(c, "f1", title="素材甲", body="甲正文", event_time="2026-12-28T10:00:00Z", tags=["t1"])
    _create(c, "f2", title="素材乙", body="乙正文", event_time="2026-12-28T11:00:00Z", tags=["t1", "t2"])
    base_q = {"tags": ["t1"], "timezone": "UTC"}
    sha = _sha(c, base_q)

    # 改变筛选标签（t2 只含 b，不含 a，选集内容变化）
    q_tags = {**base_q, "tags": ["t2"], "expected_selection_sha256": sha}
    assert c.post(EP_EXPORT, json=q_tags).status_code == 409
    # 改变排除项（排除 a 后选集内容变化）
    q_excl = {**base_q, "exclude_note_ids": [a], "expected_selection_sha256": sha}
    assert c.post(EP_EXPORT, json=q_excl).status_code == 409

    # 修改笔记使其离开 t1 标签集合，同样导致原预览指纹失效
    r = c.patch(f"/api/personal/notes/{a}", json={
        "client_request_id": f"ut-{uuid.uuid4().hex[:8]}", "expected_version": 1, "tags": ["t2"]
    })
    assert r.status_code == 200, r.text
    assert c.post(EP_EXPORT, json={**base_q, "expected_selection_sha256": sha}).status_code == 409
