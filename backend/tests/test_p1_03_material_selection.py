"""P1-03 B 线：素材筛选/排除/预览/选集导出合成数据验收（不使用任何真实私人数据）。"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from src.api.personal_notes import router as personal_notes_router
from src.auth import CurrentUser, get_current_user
from src.database import Base, get_db
import src.models as _models  # noqa: F401
from src.models import User
from src.services import personal_notes_service as svc


@compiles(JSONB, "sqlite")
def _compile_jsonb_for_sqlite(type_, compiler, **kw):  # pragma: no cover
    return "JSON"


class _AsyncFacade:
    def __init__(self, session: Session):
        self._session = session

    async def execute(self, statement, *args, **kwargs):
        return self._session.execute(statement, *args, **kwargs)

    async def scalar(self, statement, *args, **kwargs):
        return self._session.scalar(statement, *args, **kwargs)

    def add(self, instance):
        self._session.add(instance)

    async def flush(self):
        self._session.flush()

    async def commit(self):
        self._session.commit()

    async def rollback(self):
        self._session.rollback()


@pytest.fixture()
def env():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def _fk(conn, _rec):
        conn.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    session = Session(engine)
    ua, ub = str(uuid.uuid4()), str(uuid.uuid4())
    session.add_all([
        User(id=uuid.UUID(ua), username="trial_a", password_hash="x"),
        User(id=uuid.UUID(ub), username="trial_b", password_hash="x"),
    ])
    session.commit()
    facade = _AsyncFacade(session)
    try:
        yield {"session": session, "db": facade, "ua": ua, "ub": ub}
    finally:
        session.close()
        engine.dispose()


def _api(env, user_id=None, auth_method="jwt"):
    app = FastAPI()
    app.include_router(personal_notes_router, prefix="/api")
    holder = {"user": CurrentUser(user_id=user_id or env["ua"], is_authenticated=True, auth_method=auth_method)}
    app.dependency_overrides[get_db] = lambda: env["db"]
    app.dependency_overrides[get_current_user] = lambda: holder["user"]
    return TestClient(app)


def _create(client: TestClient, tag: str, *, title: str, body: str, event_time: str, timezone: str = "Asia/Shanghai", tags=None, req=None):
    resp = client.post("/api/personal/notes", json={
        "client_request_id": req or f"req-{tag}-{uuid.uuid4().hex[:8]}",
        "title": title,
        "body": body,
        "event_time": event_time,
        "timezone": timezone,
        "tags": tags or [],
    })
    assert resp.status_code in (200, 201), resp.text
    return resp.json()["note"]["id"]


SHARED_KEYS = (
    "export_scope", "filter_timezone", "filters", "excluded_note_ids",
    "item_count", "total_word_count", "total_char_count", "total_non_ws_char_count",
    "word_count_definition", "selection_sha256", "items",
)


def test_cross_timezone_date_boundaries(env):
    c = _api(env)
    # 2026-12-28 16:30 UTC = 上海 12-29 00:30；纽约冬令时 12-28 11:30
    nid = _create(c, "tz", title="跨零点", body="跨时区正文唯一标记", event_time="2026-12-28T16:30:00Z")
    _create(c, "tz2", title="上海28日", body="上海28日正文", event_time="2026-12-28T12:00:00+08:00")

    sh29 = c.post("/api/personal/notes/material-preview", json={"date": "2026-12-29", "timezone": "Asia/Shanghai"}).json()
    sh28 = c.post("/api/personal/notes/material-preview", json={"date": "2026-12-28", "timezone": "Asia/Shanghai"}).json()
    ny28 = c.post("/api/personal/notes/material-preview", json={"date": "2026-12-28", "timezone": "America/New_York"}).json()
    ny29 = c.post("/api/personal/notes/material-preview", json={"date": "2026-12-29", "timezone": "America/New_York"}).json()
    assert nid in [x["note_id"] for x in sh29["items"]]
    assert nid not in [x["note_id"] for x in sh28["items"]]
    assert nid in [x["note_id"] for x in ny28["items"]]
    assert nid not in [x["note_id"] for x in ny29["items"]]
    assert sh29["filter_timezone"] == "Asia/Shanghai"
    # 跨零点选集导出同样只含对应时区当日素材
    md = c.post("/api/personal/notes/material-export?format=markdown", json={"date": "2026-12-29", "timezone": "Asia/Shanghai", "expected_selection_sha256": sh29["selection_sha256"]})
    assert md.status_code == 200 and "跨时区正文唯一标记" in md.text and "上海28日正文" not in md.text
    bad_tz = c.post("/api/personal/notes/material-preview", json={"date": "2026-12-29", "timezone": "Mars/Phobos"})
    assert bad_tz.status_code == 400


def test_tag_filter_exclusion_and_word_counts(env):
    c = _api(env)
    a = _create(c, "a", title="项目复盘A", body="你好世界 hello world\n123 测试", event_time="2026-12-26T09:00:00+08:00", tags=["工作", "项目"])
    b = _create(c, "b", title="项目备忘B", body="第二条素材正文", event_time="2026-12-27T09:00:00+08:00", tags=["工作"])
    other = _create(c, "c", title="生活随笔C", body="周末买菜做饭", event_time="2026-12-28T09:00:00+08:00", tags=["生活"])

    # 多标签 all / any
    all_w = c.post("/api/personal/notes/material-preview", json={"tags": ["工作", "项目"], "tag_mode": "all"}).json()
    assert [i["note_id"] for i in all_w["items"]] == [a]
    any_w = c.post("/api/personal/notes/material-preview", json={"tags": ["项目", "生活"], "tag_mode": "any", "order": "asc"}).json()
    assert [i["note_id"] for i in any_w["items"]] == [a, other]

    # 排除优先 + 字数口径（你好世界测试=6 汉字；hello, world, 123=3 词 → 9）
    prev = c.post("/api/personal/notes/material-preview", json={
        "tags": ["工作"], "include_note_ids": [a, b], "exclude_note_ids": [b], "order": "asc",
    }).json()
    assert prev["item_count"] == 1 and [i["note_id"] for i in prev["items"]] == [a]
    assert prev["excluded_note_ids"] == [b]
    assert prev["total_word_count"] == 9 and prev["items"][0]["word_count"] == 9
    assert prev["items"][0]["non_ws_char_count"] == sum(1 for ch in "你好世界 hello world\n123 测试" if not ch.isspace())

    # JSON 与 Markdown 选集导出和预览严格一致
    exp_j = c.post("/api/personal/notes/material-export", json={"tags": ["工作"], "exclude_note_ids": [b], "expected_selection_sha256": prev["selection_sha256"]})
    assert exp_j.status_code == 200
    j = exp_j.json()
    assert j["export_scope"] == "selection" and j["mode"] == "material_selection" and j["revisions_mode"] == "current_only"
    for k in SHARED_KEYS:
        assert j[k] == prev[k], k
    assert "personal-notes-selection-" in exp_j.headers.get("content-disposition", "")
    raw_json_text = json.dumps(j, ensure_ascii=False)
    assert "第二条素材正文" not in raw_json_text and "周末买菜做饭" not in raw_json_text

    md_resp = c.post("/api/personal/notes/material-export?format=markdown", json={"tags": ["工作"], "exclude_note_ids": [b], "expected_selection_sha256": prev["selection_sha256"]})
    md = md_resp.text
    assert md_resp.status_code == 200
    assert "导出范围：选集（非整库" in md and j["selection_sha256"] in md
    assert "你好世界 hello world\n123 测试" in md and f"字数：{j['total_word_count']}（去空白字符 " in md
    assert "第二条素材正文" not in md and "周末买菜做饭" not in md


def test_deleted_notes_never_in_selection_and_purged_safe(env):
    c = _api(env)
    keep = _create(c, "k", title="保留", body="保留正文标记", event_time="2026-12-28T10:00:00+08:00", tags=["素材"])
    gone = _create(c, "g", title="待删", body="已删除正文秘密标记XYZ", event_time="2026-12-28T11:00:00+08:00", tags=["素材"])
    r = c.request("DELETE", f"/api/personal/notes/{gone}", json={"client_request_id": f"del-{uuid.uuid4().hex[:8]}", "expected_version": 1})
    assert r.status_code in (200, 202), r.text

    prev = c.post("/api/personal/notes/material-preview", json={"tags": ["素材"], "exclude_note_ids": [gone]}).json()
    assert [i["note_id"] for i in prev["items"]] == [keep]
    assert "已删除正文秘密标记XYZ" not in json.dumps(prev, ensure_ascii=False)

    # 显式点名包含已删笔记 → 404；未指定 include 仅 exclude 含已删本账号笔记 → 200
    assert c.post("/api/personal/notes/material-preview", json={"include_note_ids": [gone]}).status_code == 404
    assert c.post("/api/personal/notes/material-preview", json={"exclude_note_ids": [gone]}).status_code == 200

    # 后台彻底清理后仍不泄正文，选集导出不含
    asyncio.run(svc.purge_pending_cleanup_note(env["db"], user_id=env["ua"], note_id=gone))
    exp_q = {"tags": ["素材"]}
    exp_sha = c.post("/api/personal/notes/material-preview", json=exp_q).json()["selection_sha256"]
    exp = c.post("/api/personal/notes/material-export?format=markdown", json={**exp_q, "expected_selection_sha256": exp_sha}).text
    assert "保留正文标记" in exp and "已删除正文秘密标记XYZ" not in exp
    assert c.post("/api/personal/notes/material-preview", json={"include_note_ids": [gone]}).status_code == 404


def test_account_isolation_and_forbidden_fields(env):
    ca, cb = _api(env, env["ua"]), _api(env, env["ub"])
    na = _create(ca, "ua", title="A私密", body="A的私密正文AAA", event_time="2026-12-28T10:00:00+08:00", tags=["共有标签"])
    nb = _create(cb, "ub", title="B私密", body="B的私密正文BBB", event_time="2026-12-28T10:00:00+08:00", tags=["共有标签"])

    prev_b = cb.post("/api/personal/notes/material-preview", json={"tags": ["共有标签"]}).json()
    assert [i["note_id"] for i in prev_b["items"]] == [nb]
    assert "A的私密正文AAA" not in json.dumps(prev_b, ensure_ascii=False)

    for bad_body in ({"include_note_ids": [nb]}, {"exclude_note_ids": [nb]}, {"include_note_ids": [str(uuid.uuid4())]}):
        r = ca.post("/api/personal/notes/material-preview", json=bad_body)
        assert r.status_code == 404 and "B的私密正文BBB" not in r.text
        r2 = ca.post("/api/personal/notes/material-export?format=markdown", json={**bad_body, "expected_selection_sha256": "0" * 64})
        assert r2.status_code == 404 and "B的私密正文BBB" not in r2.text

    assert ca.post("/api/personal/notes/material-preview", json={"user_id": env["ub"]}).status_code == 400
    assert ca.post("/api/personal/notes/material-preview", json={"date": "2026-12-28", "from": "2026-12-27"}).status_code == 400
    assert ca.post("/api/personal/notes/material-export?format=xml", json={}).status_code == 400
    for auth_method in ("anonymous", "global_api_key", "user_api_key"):
        assert _api(env, auth_method=auth_method).post("/api/personal/notes/material-preview", json={}).status_code in (401, 403)
    assert na


def test_selection_exports_current_revision_only_and_distinguishes_library(env):
    c = _api(env)
    nid = _create(c, "v", title="原题", body="第一版旧正文不应进选集", event_time="2026-12-28T08:00:00+08:00")
    upd = c.patch(f"/api/personal/notes/{nid}", json={
        "client_request_id": f"upd-{uuid.uuid4().hex[:8]}", "expected_version": 1,
        "body": "第二版当前正文应进选集", "title": "新题",
    })
    assert upd.status_code == 200, upd.text

    all_sha = c.post("/api/personal/notes/material-preview", json={}).json()["selection_sha256"]
    sel = c.post("/api/personal/notes/material-export", json={"expected_selection_sha256": all_sha}).json()
    assert sel["item_count"] == 1 and sel["items"][0]["body"] == "第二版当前正文应进选集"
    assert sel["items"][0]["version"] == 2
    assert "第一版旧正文不应进选集" not in json.dumps(sel, ensure_ascii=False)

    md = c.post("/api/personal/notes/material-export?format=markdown", json={"expected_selection_sha256": all_sha}).text
    assert "第二版当前正文应进选集" in md and "第一版旧正文不应进选集" not in md

    # 整库导出仍是 library、含全部历史修订，且 scope=selection 被明确拒绝
    lib_r = c.get("/api/personal/notes/export?format=json")
    lib = lib_r.json()
    assert lib["export_scope"] == "library" and lib["mode"] == "full_library"
    bodies = [rev["body"] for rev in lib["notes"][0]["revisions"]]
    assert "第一版旧正文不应进选集" in bodies and "第二版当前正文应进选集" in bodies
    assert "personal-notes-library-" in lib_r.headers.get("content-disposition", "")
    rej = c.get("/api/personal/notes/export?scope=selection&format=json")
    assert rej.status_code == 400

    # 显式空选集预览与导出
    empty = c.post("/api/personal/notes/material-preview", json={"include_note_ids": []}).json()
    assert empty["item_count"] == 0 and empty["items"] == []
    empty_md = c.post("/api/personal/notes/material-export?format=markdown", json={"include_note_ids": [], "expected_selection_sha256": empty["selection_sha256"]})
    assert empty_md.status_code == 200 and "选集为空" in empty_md.text


def test_date_upper_and_lower_bounds_do_not_500(env):
    """B2c（review-ea42911 + 收尾补充）：日期上/下界统一走安全边界，单日与区间一致且不 500。"""
    c = _api(env, env["ua"])
    _create(c, "ua", title="上界样本", body="普通年份正文", event_time="2026-12-28T10:00:00+08:00")

    for body in (
        {"date": "9999-12-31", "timezone": "Asia/Shanghai"},
        {"date": "9999-12-31"},
        {"date": "9999-12-31", "timezone": "America/New_York"},
    ):
        r = c.post("/api/personal/notes/material-preview", json=body)
        assert r.status_code == 200, (body, r.text)
        data = r.json()
        assert data["item_count"] == 0 and data["items"] == []
        assert data["filters"]["date"] == "9999-12-31" and data["filters"]["to"] is None
        assert data["filters"]["from"] is not None

    # 上界单日导出：空选集可正常导出而不是 500
    prev = c.post("/api/personal/notes/material-preview", json={"date": "9999-12-31", "timezone": "Asia/Shanghai"}).json()
    exp = c.post(
        "/api/personal/notes/material-export?format=markdown",
        json={"date": "9999-12-31", "timezone": "Asia/Shanghai", "expected_selection_sha256": prev["selection_sha256"]},
    )
    assert exp.status_code == 200 and "选集为空" in exp.text

    # 极端下界不 500：0001-01-01 在正向时区按可表示最早时刻收敛
    for tz in ("UTC", "Asia/Shanghai", "America/New_York"):
        r = c.post("/api/personal/notes/material-preview", json={"from": "0001-01-01", "timezone": tz})
        assert r.status_code == 200, (tz, r.text)
        assert r.json()["item_count"] == 1
    r = c.post("/api/personal/notes/material-preview", json={"from": "0001-01-01", "to": "0001-01-02", "timezone": "Asia/Shanghai"})
    assert r.status_code == 200 and r.json()["item_count"] == 0

    # 单日下界：0001-01-01 在正向时区换算 UTC 下溢时不再 500，与区间筛选使用同一收敛规则
    for tz in ("UTC", "Asia/Shanghai", "America/New_York"):
        single = c.post("/api/personal/notes/material-preview", json={"date": "0001-01-01", "timezone": tz})
        assert single.status_code == 200, (tz, single.text)
        assert single.json()["item_count"] == 0
    single_sh = c.post("/api/personal/notes/material-preview", json={"date": "0001-01-01", "timezone": "Asia/Shanghai"}).json()
    range_sh = c.post("/api/personal/notes/material-preview", json={"from": "0001-01-01", "to": "0001-01-02", "timezone": "Asia/Shanghai"}).json()
    assert single_sh["filters"]["from"] == range_sh["filters"]["from"]
    assert single_sh["filters"]["to"] == range_sh["filters"]["to"]
    assert single_sh["filters"]["date"] == "0001-01-01"

    # 单日下界导出同样使用统一归一化，不 500
    min_exp = c.post(
        "/api/personal/notes/material-export?format=markdown",
        json={"date": "0001-01-01", "timezone": "Asia/Shanghai", "expected_selection_sha256": single_sh["selection_sha256"]},
    )
    assert min_exp.status_code == 200 and "选集为空" in min_exp.text

    # 上界 0001-01-01 在正向时区没有可表示的 UTC 边界：统一 400 invalid_range，不 500
    to_min = c.post("/api/personal/notes/material-preview", json={"from": "0001-01-01", "to": "0001-01-01", "timezone": "Asia/Shanghai"})
    assert to_min.status_code == 400 and to_min.json()["detail"]["code"] == "invalid_range"

    # 非法日历日期仍为 400
    assert c.post("/api/personal/notes/material-preview", json={"date": "9999-02-30"}).status_code == 400
    assert c.post("/api/personal/notes/material-preview", json={"date": "2026-02-30"}).status_code == 400
