"""R11 作品列表数据库级分页与批量汇总回归（隔离 SQLite，合成数据）。

验证：
- 主查询在数据库层 LIMIT/OFFSET（首条 SELECT 含 LIMIT），不再全量载入后切片；
- limit=1/10/20 的 SELECT 次数不随页大小线性增长（固定为 1 主查询 + 批量汇总）；
- cursor 翻页完整、不重不漏，过滤/搜索仍可用；
- 列表项汇总字段（outline/final/confirmation）保持可用。
"""

from __future__ import annotations

from sqlalchemy import event

from tests import test_p3a_writing as tw
from tests.test_p3a_writing import env  # noqa: F401  # 复用内存 SQLite 夹具


def _seed_writings(client, env, count: int = 25):
    user_id = env["user_a"]
    note_id = tw._note(env, user_id, "r11-note", title="R11 素材", body="R11 列表性能合成素材正文。")
    snapshot_id = tw._snapshot(client, [note_id], "r11-snap")["snapshot"]["id"]
    ids = []
    for index in range(count):
        body = tw._create_writing(
            client,
            snapshot_id,
            f"r11-create-{index:02d}",
            title=f"R11列表性能作品{index:02d}",
        )
        ids.append(body["writing"]["id"])
    return ids


def _record_selects(engine):
    statements: list[str] = []

    def _record(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", _record)
    return statements, _record


def test_list_pagination_completeness_and_filters(env):
    client, _ = tw._client(env, env["user_a"])
    seeded = _seed_writings(client, env, 25)

    # limit=10 游标翻页：25 条 → 10/10/5，不重不漏。
    seen: list[str] = []
    cursor = None
    page_sizes: list[int] = []
    for _ in range(10):
        params = {"limit": 10}
        if cursor:
            params["cursor"] = cursor
        resp = client.get("/api/personal/writings", params=params)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        page_sizes.append(len(data["items"]))
        seen.extend(item["id"] for item in data["items"])
        cursor = data["next_cursor"]
        if not cursor:
            break
    assert page_sizes == [10, 10, 5]
    assert len(seen) == 25
    assert len(set(seen)) == 25
    assert set(seen) == set(seeded)

    # 首页与第二页不重叠，cursor 为 offset 字符串。
    first = client.get("/api/personal/writings", params={"limit": 1}).json()
    assert len(first["items"]) == 1
    assert first["next_cursor"] == "1"
    second = client.get(
        "/api/personal/writings", params={"limit": 1, "cursor": first["next_cursor"]}
    ).json()
    assert second["items"][0]["id"] != first["items"][0]["id"]

    # 搜索过滤（LIKE 转义由服务端处理）。
    searched = client.get(
        "/api/personal/writings", params={"q": "R11列表性能作品01", "limit": 20}
    ).json()
    assert len(searched["items"]) == 1
    assert searched["items"][0]["title"] == "R11列表性能作品01"

    # has_final=false 仍返回全部（新建作品尚无 final 版本）。
    no_final = client.get(
        "/api/personal/writings", params={"has_final": "false", "limit": 50}
    ).json()
    assert len(no_final["items"]) == 25
    assert all(item["has_final"] is False for item in no_final["items"])

    # 汇总字段存在且类型稳定。
    item = first["items"][0]
    for key in (
        "latest_outline_version",
        "latest_final_version",
        "latest_final_version_id",
        "has_final",
        "has_confirmation",
    ):
        assert key in item

    # 非法 cursor 400。
    bad = client.get("/api/personal/writings", params={"cursor": "not-an-int"})
    assert bad.status_code == 400
    assert bad.json()["detail"]["code"] == "invalid_cursor"


def test_list_select_count_constant_across_page_sizes(env):
    client, _ = tw._client(env, env["user_a"])
    _seed_writings(client, env, 25)

    counts: dict[int, int] = {}
    first_sql: dict[int, str] = {}
    for limit in (1, 10, 20):
        statements, recorder = _record_selects(env["engine"])
        try:
            resp = client.get("/api/personal/writings", params={"limit": limit})
            assert resp.status_code == 200, resp.text
        finally:
            event.remove(env["engine"], "before_cursor_execute", recorder)
        assert len(resp.json()["items"]) == limit
        counts[limit] = len(statements)
        # 鉴权依赖会先查 users；定位作品列表主查询（非版本汇总查询）。
        main_index = next(
            i
            for i, statement in enumerate(statements)
            if "FROM personal_writings" in statement
            and "personal_writing_versions" not in statement
        )
        first_sql[limit] = statements[main_index]
        # 列表主查询必须在数据库层带 LIMIT（首页 offset=0 不渲染 OFFSET）。
        assert "LIMIT" in statements[main_index].upper(), statements[main_index]

    # 固定 1 主查询 + 2 批量汇总（版本/确认），不随页大小线性增长。
    assert counts[1] == counts[10] == counts[20], counts
    assert counts[20] <= 4, counts
