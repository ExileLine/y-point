# -*- coding: utf-8 -*-
# @Time    : 2026-12-02 14:25:21
# @Author  : yangyuexiong
# @File    : 080_workspace_conversation.py

"""增加工作区会话管理、模型偏好及普通对话运行关联。"""

import sqlalchemy as sa
from alembic import op

revision = "080"
down_revision = "079"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """保留现有会话和轮次，并加入普通模型运行引用。"""
    op.add_column("yp_workspace_thread", sa.Column("title_pending", sa.Boolean(), nullable=False, server_default=sa.false(), comment="是否等待首轮生成标题"))
    op.add_column("yp_workspace_thread", sa.Column("archived", sa.Boolean(), nullable=False, server_default=sa.false(), comment="是否归档"))
    op.add_column("yp_workspace_thread", sa.Column("is_deleted", sa.Integer(), nullable=False, server_default=sa.text("0"), comment="逻辑删除标记"))
    op.add_column("yp_workspace_thread", sa.Column("model_id", sa.Integer(), comment="普通对话选定的模型 ID"))
    op.execute(sa.text("UPDATE yp_workspace_thread SET title_pending = true WHERE version = 1"))
    op.add_column("yp_workspace_dispatch", sa.Column("fallback_run_id", sa.String(36), comment="普通对话使用的独立 Run ID"))
    op.create_index("uq_yp_workspace_dispatch_fallback_run", "yp_workspace_dispatch", ["fallback_run_id"], unique=True)


def downgrade() -> None:
    """确认没有新功能产生的数据后再移除字段。"""
    db = op.get_bind()
    if db.execute(sa.text("SELECT 1 FROM yp_workspace_dispatch WHERE fallback_run_id IS NOT NULL LIMIT 1")).first() or db.execute(
        sa.text("SELECT 1 FROM yp_workspace_thread WHERE archived = true OR is_deleted != 0 OR model_id IS NOT NULL LIMIT 1"),
    ).first():
        raise RuntimeError("请先备份并迁出普通对话运行及会话管理数据")
    op.drop_index("uq_yp_workspace_dispatch_fallback_run", table_name="yp_workspace_dispatch")
    op.drop_column("yp_workspace_dispatch", "fallback_run_id")
    for name in ("model_id", "is_deleted", "archived", "title_pending"):
        op.drop_column("yp_workspace_thread", name)
