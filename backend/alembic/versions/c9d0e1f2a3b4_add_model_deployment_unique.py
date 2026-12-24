"""add model_deployments (provider_id, model_name) 唯一约束

模型发现支持一键注册未注册模型，并可能被多个管理员/标签页并发触发。
应用层的「先查后插」在并发下会双写同名部署，导致同一模型在列表/路由里
出现重复记录，因此由数据库联合唯一约束兜底，服务层捕获 IntegrityError
后回滚再查，实现幂等注册。

Revision ID: c9d0e1f2a3b4
Revises: b8c9d0e1f2a3
Create Date: 2026-12-24
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c9d0e1f2a3b4"
down_revision: Union[str, Sequence[str], None] = "b8c9d0e1f2a3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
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
