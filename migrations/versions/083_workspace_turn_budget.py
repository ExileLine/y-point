# -*- coding: utf-8 -*-
# @Time    : 2026-12-03 14:18:00
# @Author  : yangyuexiong
# @File    : 083_workspace_turn_budget.py

"""持久化工作区整轮模型请求额度。"""

import sqlalchemy as sa
from alembic import op

revision = "083"
down_revision = "082"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """创建工作区预算表，历史轮次继续使用原有执行契约。"""
    op.create_table(
        "yp_workspace_turn_budget",
        sa.Column("thread_id", sa.String(36), primary_key=True, comment="主对话 ID"),
        sa.Column("turn", sa.Integer(), primary_key=True, autoincrement=False, comment="主轮次序号"),
        sa.Column("max_calls", sa.Integer(), nullable=False, comment="模型请求数量上限"),
        sa.Column("calls", sa.Integer(), nullable=False, comment="已预留的模型请求数量"),
        sa.Column("max_tokens", sa.BigInteger(), comment="预留 Token 上限"),
        sa.Column("reserved_tokens", sa.BigInteger(), nullable=False, comment="已预留 Token 上界"),
        sa.Column("max_cost", sa.Numeric(24, 12), comment="预留估算成本上限"),
        sa.Column("reserved_cost", sa.Numeric(24, 12), nullable=False, comment="已预留估算成本上界"),
        sa.Column("currency", sa.String(3), nullable=False, comment="估算成本币种"),
        comment="工作区整轮模型请求额度",
    )


def downgrade() -> None:
    """移除预算表。"""
    op.drop_table("yp_workspace_turn_budget")
