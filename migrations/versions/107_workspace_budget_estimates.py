# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 03:05:06
# @Author  : yangyuexiong
# @File    : 107_workspace_budget_estimates.py

"""在工作区账本中独立保留结算前的估算依据。"""

import sqlalchemy as sa
from alembic import op

revision = "107"
down_revision = "106"
branch_labels = None
depends_on = None

TABLE = "yp_workspace_model_reservation"


def upgrade() -> None:
    """新增原始预留字段，回填仍按估算扣账的历史调用。"""
    op.add_column(TABLE, sa.Column("estimated_tokens", sa.BigInteger(), comment="调用开始时预留的 Token 数"))
    op.add_column(TABLE, sa.Column("estimated_cost", sa.Numeric(24, 12), comment="调用开始时预留的估算成本"))
    op.execute(sa.text(f"UPDATE {TABLE} SET estimated_tokens = tokens, estimated_cost = cost WHERE settled = false"))


def downgrade() -> None:
    """移除估算留存字段，保留已有扣账及结算状态。"""
    op.drop_column(TABLE, "estimated_cost")
    op.drop_column(TABLE, "estimated_tokens")
