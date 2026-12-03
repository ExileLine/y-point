# -*- coding: utf-8 -*-
# @Time    : 2026-12-02 15:25:06
# @Author  : yangyuexiong
# @File    : 081_workspace_run_dependencies.py

"""记录工作区顺序执行的步骤与前序运行。"""

import sqlalchemy as sa
from alembic import op

revision = "081"
down_revision = "080"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """为 Run 增加可选工作区依赖，兼容既有运行。"""
    op.add_column("yp_agent_run", sa.Column("workspace_step", sa.Integer(), comment="工作区串行执行步骤序号"))
    op.add_column("yp_agent_run", sa.Column("workspace_predecessor_id", sa.String(36), comment="需要成功完成的前序工作区运行 ID"))
    op.create_index("uq_yp_agent_run_workspace_predecessor", "yp_agent_run", ["workspace_predecessor_id"], unique=True)


def downgrade() -> None:
    """防止回退后丢失已记录的任务交接。"""
    if op.get_bind().execute(sa.text("SELECT 1 FROM yp_agent_run WHERE workspace_step IS NOT NULL LIMIT 1")).first():
        raise RuntimeError("请先备份并迁出顺序执行记录")
    op.drop_index("uq_yp_agent_run_workspace_predecessor", table_name="yp_agent_run")
    op.drop_column("yp_agent_run", "workspace_predecessor_id")
    op.drop_column("yp_agent_run", "workspace_step")
