# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 08:49:32
# @Author  : yangyuexiong
# @File    : 114_model_user_daily_budget.py

"""保存执行模型请求共享的用户日额度。"""

import sqlalchemy as sa
from alembic import op

revision = "114"
down_revision = "113"
branch_labels = None
depends_on = None

BUDGET_TABLE = "yp_model_user_daily_budget"
RESERVATION_TABLE = "yp_workspace_model_reservation"


def upgrade() -> None:
    """添加用户日额度及每次预留的原始记账日期。"""
    op.create_table(
        BUDGET_TABLE,
        sa.Column("owner_id", sa.BigInteger(), primary_key=True, comment="费用归属用户 ID"),
        sa.Column("budget_date", sa.Date(), primary_key=True, comment="上海记账日期"),
        sa.Column("tokens", sa.BigInteger(), nullable=False, comment="已结算和仍占用的预留 Token 总数"),
        comment="用户模型调用日额度",
    )
    op.add_column(RESERVATION_TABLE, sa.Column("owner_budget_date", sa.Date(), comment="占用用户额度的上海日期，未占用时为空"))


def downgrade() -> None:
    """去除用户日额度，保留原有模型请求账本及结算。"""
    op.drop_column(RESERVATION_TABLE, "owner_budget_date")
    op.drop_table(BUDGET_TABLE)
