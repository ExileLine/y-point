# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 20:21:00
# @Author  : yangyuexiong
# @File    : 099_workspace_retention.py

"""索引已删除工作区并保留普通模型运行的轮次归属。"""

from alembic import op
import sqlalchemy as sa

revision = "099"
down_revision = "098"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """为保留期清理与归属迁移准备结构。"""
    op.add_column("yp_agent_run", sa.Column("workspace_fallback_thread_id", sa.String(36), comment="派发回收后保留的普通模型主对话 ID"))
    op.add_column("yp_agent_run", sa.Column("workspace_fallback_turn", sa.Integer(), comment="派发回收后保留的普通模型轮次"))
    op.create_index("ix_yp_workspace_thread_retention", "yp_workspace_thread", ["is_deleted", "updated_at", "id"])


def downgrade() -> None:
    """为旧版恢复最小轮次归属，已回收的原文与预算继续清除。"""
    runs = sa.table(
        "yp_agent_run",
        sa.column("id", sa.String(36)),
        sa.column("workspace_fallback_thread_id", sa.String(36)),
        sa.column("workspace_fallback_turn", sa.Integer()),
    )
    dispatch = sa.table(
        "yp_workspace_dispatch",
        sa.column("thread_id", sa.String(36)),
        sa.column("turn", sa.Integer()),
        sa.column("request_id", sa.String(36)),
        sa.column("fingerprint", sa.String(64)),
        sa.column("mode", sa.String(24)),
        sa.column("message", sa.Text()),
        sa.column("fallback_run_id", sa.String(36)),
    )
    origin_exists = sa.select(dispatch.c.thread_id).where(
        dispatch.c.thread_id == runs.c.workspace_fallback_thread_id,
        dispatch.c.turn == runs.c.workspace_fallback_turn,
    ).exists()
    origins = sa.select(
        runs.c.workspace_fallback_thread_id,
        runs.c.workspace_fallback_turn,
        runs.c.id,
        sa.literal("0" * 64),
        sa.literal("auto"),
        sa.literal(""),
        runs.c.id,
    ).where(runs.c.workspace_fallback_thread_id.is_not(None), runs.c.workspace_fallback_turn.is_not(None), ~origin_exists)
    op.execute(dispatch.insert().from_select(list(dispatch.c), origins))
    op.drop_index("ix_yp_workspace_thread_retention", table_name="yp_workspace_thread")
    op.drop_column("yp_agent_run", "workspace_fallback_turn")
    op.drop_column("yp_agent_run", "workspace_fallback_thread_id")
