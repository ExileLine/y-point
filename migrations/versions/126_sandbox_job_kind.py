# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 20:22:13
# @Author  : yangyuexiong
# @File    : 126_sandbox_job_kind.py

"""允许受管 MCP stdio 发现与脚本在同一个 Worker 队列中处理。"""

import sqlalchemy as sa
from alembic import op

revision = "126"
down_revision = "125"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """为沙箱任务增加操作类型。"""
    op.add_column("yp_script_test_job", sa.Column("kind", sa.String(16), nullable=False, server_default="script", comment="沙箱操作类型"))


def downgrade() -> None:
    """清除新版发现任务后移除类型列。"""
    op.execute("DELETE FROM yp_script_test_job WHERE kind = 'mcp_stdio'")
    op.drop_column("yp_script_test_job", "kind")
