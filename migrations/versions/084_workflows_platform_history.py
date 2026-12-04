# -*- coding: utf-8 -*-
# @Time    : 2026-12-04 15:15:13
# @Author  : yangyuexiong
# @File    : 084_workflows_platform_history.py

"""添加私有 Workflow 草稿与发布快照，支持按创建时间查询平台历史。"""

import sqlalchemy as sa
from alembic import op

revision = "084"
down_revision = "083"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """创建工作流定义表及平台执行历史索引。"""
    op.create_table(
        "yp_workflow",
        sa.Column("id", sa.Integer(), primary_key=True, comment="主键 ID"),
        sa.Column("owner_id", sa.Integer(), nullable=False, comment="工作流所有者用户 ID"),
        sa.Column("name", sa.String(128), nullable=False, comment="工作流草稿名称"),
        sa.Column("steps", sa.JSON(), nullable=False, comment="按执行顺序保存的草稿步骤"),
        sa.Column("version", sa.Integer(), nullable=False, comment="草稿版本，用于并发更新校验"),
        sa.Column("published", sa.JSON(none_as_null=True), nullable=True, comment="当前发布版本的工作流快照，未发布时为空"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, comment="最后更新时间"),
        comment="用户私有工作流定义表",
    )
    op.create_index("ix_yp_workflow_owner_id", "yp_workflow", ["owner_id", "id"])
    op.create_index("ix_yp_agent_run_created_id", "yp_agent_run", ["create_time", "id"])


def downgrade() -> None:
    """移除工作流定义表及本次迁移新增的索引。"""
    op.drop_index("ix_yp_agent_run_created_id", table_name="yp_agent_run")
    op.drop_index("ix_yp_workflow_owner_id", table_name="yp_workflow")
    op.drop_table("yp_workflow")
