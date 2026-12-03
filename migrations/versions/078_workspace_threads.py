# -*- coding: utf-8 -*-
# @Time    : 2026-12-02 13:25:17
# @Author  : yangyuexiong
# @File    : 078_workspace_threads.py

"""建立主对话及其与正式 Agent 会话的关联。"""

import sqlalchemy as sa
from alembic import op

revision = "078"
down_revision = "077"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """创建主对话目录并为既有会话增加可空的工作区来源。"""
    op.create_table(
        "yp_workspace_thread",
        sa.Column("id", sa.String(36), primary_key=True, comment="主对话 ID"),
        sa.Column("owner_id", sa.Integer(), nullable=False, comment="主对话所属用户 ID"),
        sa.Column("title", sa.String(128), nullable=False, comment="主对话标题"),
        sa.Column("version", sa.Integer(), nullable=False, comment="主对话提交版本"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, comment="最近更新时间"),
        comment="工作区私有主对话",
    )
    op.create_index("ix_yp_workspace_thread_owner_id", "yp_workspace_thread", ["owner_id"])
    op.add_column("yp_agent_session", sa.Column("workspace_thread_id", sa.String(36), comment="所属工作区主对话 ID"))
    op.add_column("yp_agent_session", sa.Column("workspace_turn", sa.Integer(), comment="所属主对话中的轮次序号"))
    op.create_index("ix_yp_agent_session_workspace_thread_id", "yp_agent_session", ["workspace_thread_id"])


def downgrade() -> None:
    """已有主对话时保护其历史，空库允许回退。"""
    if op.get_bind().execute(sa.text("SELECT 1 FROM yp_workspace_thread LIMIT 1")).first():
        raise RuntimeError("请先备份并迁出工作区主对话")
    op.drop_index("ix_yp_agent_session_workspace_thread_id", table_name="yp_agent_session")
    op.drop_column("yp_agent_session", "workspace_turn")
    op.drop_column("yp_agent_session", "workspace_thread_id")
    op.drop_table("yp_workspace_thread")
