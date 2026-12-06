# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 16:47:53
# @Author  : yangyuexiong
# @File    : 090_run_queue_indexes.py

"""为排队领取与过期租约回收增加组合索引。"""

import sqlalchemy as sa
from alembic import op

revision = "090"
down_revision = "089"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """增加通用状态索引及仅 PostgreSQL 使用的排队部分索引。"""
    op.create_index("ix_yp_agent_run_state_created_id", "yp_agent_run", ["state", "create_time", "id"])
    op.create_index("ix_yp_agent_run_state_lease_expires", "yp_agent_run", ["state", "lease_expires_at"])
    if op.get_bind().dialect.name == "postgresql":
        op.create_index(
            "ix_yp_agent_run_queued_created_id",
            "yp_agent_run",
            ["create_time", "id"],
            postgresql_where=sa.text("state = 'queued'"),
        )


def downgrade() -> None:
    """删除队列索引，保留全部已存在的运行及事件。"""
    if op.get_bind().dialect.name == "postgresql":
        op.drop_index("ix_yp_agent_run_queued_created_id", table_name="yp_agent_run")
    op.drop_index("ix_yp_agent_run_state_lease_expires", table_name="yp_agent_run")
    op.drop_index("ix_yp_agent_run_state_created_id", table_name="yp_agent_run")
