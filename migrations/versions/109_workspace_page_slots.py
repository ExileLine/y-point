# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 07:45:26
# @Author  : yangyuexiong
# @File    : 109_workspace_page_slots.py

"""为工作区历史页增加有界的跨进程分页缓存。"""

import sqlalchemy as sa
from alembic import op

revision = "109"
down_revision = "108"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """重建可由历史源数据恢复的投影，为同一对话保留多个分页槽位。"""
    op.drop_table("yp_workspace_page_projection")
    op.create_table(
        "yp_workspace_page_projection",
        sa.Column("thread_id", sa.String(36), primary_key=True, comment="主对话 ID"),
        sa.Column("slot", sa.Integer(), primary_key=True, comment="分页缓存槽位，0 保留给默认首页"),
        sa.Column("fingerprint", sa.String(64), nullable=False, comment="绑定用户、对话及授权修订的快照摘要"),
        sa.Column("payload", sa.JSON(), nullable=False, comment="已完成授权过滤的历史页"),
        comment="工作区历史页内容投影",
    )


def downgrade() -> None:
    """恢复只保留默认首页的投影表，页面在下一次读取时重建。"""
    op.drop_table("yp_workspace_page_projection")
    op.create_table(
        "yp_workspace_page_projection",
        sa.Column("thread_id", sa.String(36), primary_key=True, comment="主对话 ID"),
        sa.Column("fingerprint", sa.String(64), nullable=False, comment="绑定用户、对话及授权修订的快照摘要"),
        sa.Column("payload", sa.JSON(), nullable=False, comment="已完成授权过滤的默认页"),
        comment="工作区默认历史页内容投影",
    )
