# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 19:25:38
# @Author  : yangyuexiong
# @File    : 095_workspace_ledger.py

"""保存智能体台账配置和派发时的归属快照。"""

import sqlalchemy as sa
from alembic import op

revision = "095"
down_revision = "094"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """新增可选台账归属，历史运行保留未知归属。"""
    op.add_column("yp_agent_config", sa.Column("workspace_ledger", sa.String(128), nullable=True, comment="财务对账时由智能体负责的台账"))
    op.add_column("yp_agent_run", sa.Column("workspace_ledger", sa.String(128), nullable=True, comment="工作区任务派发时绑定的台账"))


def downgrade() -> None:
    """移除台账声明和运行快照。"""
    op.drop_column("yp_agent_run", "workspace_ledger")
    op.drop_column("yp_agent_config", "workspace_ledger")
