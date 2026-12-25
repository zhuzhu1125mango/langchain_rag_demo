"""add model_deployments (provider_id, model_name) 唯一约束

模型发现支持一键注册未注册模型，并可能被多个管理员/标签页并发触发。
应用层的「先查后插」在并发下会双写同名部署，导致同一模型在列表/路由里
出现重复记录，因此由数据库联合唯一约束兜底，服务层捕获 IntegrityError
后回滚再查，实现幂等注册。

Revision ID: c9d0e1f2a3b4
Revises: b8c9d0e1f2a3
Create Date: 2026-12-24
"""

import json
from typing import Any, Dict, List, Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c9d0e1f2a3b4"
down_revision: Union[str, Sequence[str], None] = "b8c9d0e1f2a3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def preflight_duplicate_deployments(connection: Any) -> Dict[str, Any]:
    """升级前只读盘点：同 Provider 同名部署分组 + 主备路由引用，绝不自动删记录。

    联合唯一约束在存在历史重复数据时会直接失败；更糟的是若用「自动去重」补洞，
    会静默删掉仍被 model_routes 主/备引用的记录。这里先给出完整处理清单，
    由维护者确认合并/改路由后再升级。
    """
    dup_rows = connection.execute(
        sa.text(
            "SELECT provider_id, model_name, COUNT(*) AS cnt "
            "FROM model_deployments "
            "GROUP BY provider_id, model_name "
            "HAVING COUNT(*) > 1 "
            "ORDER BY provider_id, model_name"
        )
    ).fetchall()
    duplicates: List[Dict[str, Any]] = [
        {"provider_id": str(row[0]), "model_name": str(row[1]), "count": int(row[2])}
        for row in dup_rows
    ]
    duplicate_rows: List[List[str]] = []
    route_references: List[Dict[str, Any]] = []
    issues: List[str] = []
    if duplicates:
        rows = connection.execute(
            sa.text(
                "SELECT d.id, d.provider_id, d.model_name "
                "FROM model_deployments d "
                "JOIN (SELECT provider_id, model_name FROM model_deployments "
                "      GROUP BY provider_id, model_name HAVING COUNT(*) > 1) x "
                "  ON d.provider_id = x.provider_id AND d.model_name = x.model_name "
                "ORDER BY d.provider_id, d.model_name, d.id"
            )
        ).fetchall()
        duplicate_rows = [[str(r[0]), str(r[1]), str(r[2])] for r in rows]
        dup_ids = {row[0] for row in duplicate_rows}
        try:
            route_rows = connection.execute(
                sa.text("SELECT task, primary_model_id, fallback_model_ids FROM model_routes")
            ).fetchall()
        except Exception as exc:  # noqa: BLE001 —— 预检不能因路由表缺失漏掉重复清单
            route_rows = []
            issues.append(f"读取 model_routes 失败（需人工核对主备引用）: {exc}")
        for task, primary_id, fallback_ids in route_rows:
            refs: List[Dict[str, str]] = []
            if str(primary_id) in dup_ids:
                refs.append({"role": "primary", "model_id": str(primary_id)})
            if isinstance(fallback_ids, str):
                try:
                    parsed = json.loads(fallback_ids or "[]")
                except ValueError:
                    parsed = []
            else:
                parsed = fallback_ids or []
            for fid in parsed if isinstance(parsed, list) else []:
                if str(fid) in dup_ids:
                    refs.append({"role": "fallback", "model_id": str(fid)})
            if refs:
                route_references.append({"task": str(task), "references": refs})
        for dup in duplicates:
            ids = [row[0] for row in duplicate_rows if row[1] == dup["provider_id"] and row[2] == dup["model_name"]]
            issues.append(
                f"provider_id={dup['provider_id']} model_name={dup['model_name']} "
                f"重复 {dup['count']} 条 (id={','.join(ids)})"
            )
        for ref in route_references:
            issues.append(
                f"route {ref['task']} 引用重复部署: "
                + ",".join(f"{r['role']}={r['model_id']}" for r in ref["references"])
            )
    return {
        "duplicates": duplicates,
        "duplicate_rows": duplicate_rows,
        "route_references": route_references,
        "issues": issues,
    }


def upgrade() -> None:
    preflight = preflight_duplicate_deployments(op.get_bind())
    if preflight["issues"]:
        listing = "；".join(preflight["issues"])
        raise RuntimeError(
            "升级中止：model_deployments 存在同一 Provider 下同名模型重复记录或路由引用，"
            "未删除任何数据。请按清单合并/改路由后重跑迁移: " + listing
        )
    op.create_unique_constraint(
        "uq_model_deployments_provider_model",
        "model_deployments",
        ["provider_id", "model_name"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_model_deployments_provider_model",
        "model_deployments",
        type_="unique",
    )
