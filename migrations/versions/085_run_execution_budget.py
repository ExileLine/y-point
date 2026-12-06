# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 14:50:30
# @Author  : yangyuexiong
# @File    : 085_run_execution_budget.py

"""持久化新运行的累计执行时限。"""

import sqlalchemy as sa
from alembic import op

from app.models.base import ShanghaiDateTime

revision = "085"
down_revision = "084"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """增加执行时限快照列，历史运行保留空值。"""
    op.add_column("yp_agent_run", sa.Column("execution_timeout_seconds", sa.Integer(), nullable=True, comment="提交时累计执行时限秒数，空值表示不限"))
    op.add_column("yp_agent_run", sa.Column("execution_deadline_at", ShanghaiDateTime(), nullable=True, comment="当前执行阶段的截止时间"))
    op.add_column("yp_agent_run", sa.Column("execution_remaining_ms", sa.Integer(), nullable=True, comment="暂停审批时剩余的执行毫秒数"))
    op.add_column(
        "yp_agent_run",
        sa.Column("requested_runtime_limits", sa.JSON(none_as_null=True), nullable=True, comment="提交时显式设置的模型时限及调用次数上限"),
    )


def downgrade() -> None:
    """移除执行时限快照列。"""
    op.drop_column("yp_agent_run", "requested_runtime_limits")
    op.drop_column("yp_agent_run", "execution_remaining_ms")
    op.drop_column("yp_agent_run", "execution_deadline_at")
    op.drop_column("yp_agent_run", "execution_timeout_seconds")
