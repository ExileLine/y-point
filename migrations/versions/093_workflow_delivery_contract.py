# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 19:10:12
# @Author  : yangyuexiong
# @File    : 093_workflow_delivery_contract.py

"""保存 Workflow 草稿的交付契约，存量草稿默认使用通用交付。"""

import sqlalchemy as sa
from alembic import op

revision = "093"
down_revision = "092"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """为已有草稿补齐通用交付契约。"""
    op.add_column(
        "yp_workflow",
        sa.Column("delivery_contract", sa.String(20), nullable=False, server_default="general", comment="工作流草稿的交付契约"),
    )


def downgrade() -> None:
    """移除草稿交付契约列。"""
    op.drop_column("yp_workflow", "delivery_contract")
