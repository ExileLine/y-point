# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 21:03:43
# @Author  : yangyuexiong
# @File    : 101_run_request_id.py

"""保存首次提交运行的 HTTP 请求关联标识。"""

import sqlalchemy as sa
from alembic import op

revision = "101"
down_revision = "100"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """添加可空关联字段，历史运行保留空值。"""
    op.add_column("yp_agent_run", sa.Column("request_id", sa.String(64), comment="首次提交运行的 HTTP 请求关联标识"))


def downgrade() -> None:
    """删除仅用于日志关联的字段。"""
    op.drop_column("yp_agent_run", "request_id")
