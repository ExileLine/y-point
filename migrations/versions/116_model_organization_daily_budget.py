# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 14:17:32
# @Author  : yangyuexiong
# @File    : 116_model_organization_daily_budget.py

"""为统一模型请求账本增加组织共享日额度。"""

import sqlalchemy as sa
from alembic import op

revision = "116"
down_revision = "115"
branch_labels = None
depends_on = None

BUDGET_TABLE = "yp_model_organization_daily_budget"
RESERVATION_TABLE = "yp_workspace_model_reservation"


def upgrade() -> None:
    """创建组织额度，并记录发出请求时的计费组织和日期。"""
    op.create_table(
        BUDGET_TABLE,
        sa.Column("organization_id", sa.String(64), primary_key=True, comment="模型计费组织标识"),
        sa.Column("budget_date", sa.Date(), primary_key=True, comment="上海记账日期"),
        sa.Column("tokens", sa.BigInteger(), nullable=False, comment="已结算和仍占用的预留 Token 总数"),
        comment="组织模型调用日额度",
    )
    op.add_column(RESERVATION_TABLE, sa.Column("billing_organization_id", sa.String(64), comment="预留时的模型计费组织标识，未占用时为空"))
    op.add_column(RESERVATION_TABLE, sa.Column("organization_budget_date", sa.Date(), comment="占用组织额度的上海日期，未占用时为空"))


def downgrade() -> None:
    """删除组织额度，保留模型请求、用户额度和轮次结算记录。"""
    op.drop_column(RESERVATION_TABLE, "organization_budget_date")
    op.drop_column(RESERVATION_TABLE, "billing_organization_id")
    op.drop_table(BUDGET_TABLE)
