# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 04:05:09
# @Author  : yangyuexiong
# @File    : 108_workspace_page_projection.py

"""持久化通过授权过滤的默认工作区历史页。"""

import sqlalchemy as sa
from alembic import op

revision = "108"
down_revision = "107"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """创建可按修订复用的页面投影，首次读取时再填充内容。"""
    op.create_table(
        "yp_workspace_page_projection",
        sa.Column("thread_id", sa.String(36), primary_key=True, comment="主对话 ID"),
        sa.Column("fingerprint", sa.String(64), nullable=False, comment="绑定用户、对话及授权修订的快照摘要"),
        sa.Column("payload", sa.JSON(), nullable=False, comment="已完成授权过滤的默认页"),
        comment="工作区默认历史页内容投影",
    )


def downgrade() -> None:
    """移除可重建的历史页内容投影。"""
    op.drop_table("yp_workspace_page_projection")
