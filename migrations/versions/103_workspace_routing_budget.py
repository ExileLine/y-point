# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 00:40:31
# @Author  : yangyuexiong
# @File    : 103_workspace_routing_budget.py

"""为新工作区轮次记录路由请求数量及其独立上限。"""

import sqlalchemy as sa
from alembic import op

revision = "103"
down_revision = "102"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """现有轮次保留原有额度，新轮次由服务初始化路由上限。"""
    op.add_column("yp_workspace_turn_budget", sa.Column("max_routing_calls", sa.Integer(), comment="路由模型请求数量子上限"))
    op.add_column(
        "yp_workspace_turn_budget",
        sa.Column("routing_calls", sa.Integer(), nullable=False, server_default="0", comment="已预留的路由模型请求数量"),
    )


def downgrade() -> None:
    """移除路由计数及子上限，保留整轮请求及用量。"""
    with op.batch_alter_table("yp_workspace_turn_budget") as batch:
        batch.drop_column("routing_calls")
        batch.drop_column("max_routing_calls")
