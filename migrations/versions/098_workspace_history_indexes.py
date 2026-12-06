# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 19:58:21
# @Author  : yangyuexiong
# @File    : 098_workspace_history_indexes.py

"""为工作区轮次和对话目录建立复合索引。"""

from alembic import op

revision = "098"
down_revision = "097"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """建立工作区轮次及目录游标的查询索引。"""
    op.create_index("ix_yp_agent_session_workspace_turn", "yp_agent_session", ["workspace_thread_id", "workspace_turn"])
    op.create_index(
        "ix_yp_workspace_thread_directory", "yp_workspace_thread", ["owner_id", "is_deleted", "archived", "updated_at", "id"],
    )


def downgrade() -> None:
    """移除工作区查询索引，保留全部数据。"""
    op.drop_index("ix_yp_workspace_thread_directory", table_name="yp_workspace_thread")
    op.drop_index("ix_yp_agent_session_workspace_turn", table_name="yp_agent_session")
