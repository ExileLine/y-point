# -*- coding: utf-8 -*-
# @Time    : 2026-12-06
# @Author  : yangyuexiong
# @File    : 124_mcp_tool_description.py

"""为 MCP 工具保存可对照的远端描述。"""

import sqlalchemy as sa
from alembic import op

revision = "124"
down_revision = "123"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """新增远端描述快照，已有版本使用本地描述作为首次比较基准。"""
    op.add_column("yp_user_tool_version", sa.Column("mcp_description", sa.Text(), comment="发布时脱敏后的远端 MCP 工具描述"))


def downgrade() -> None:
    """移除远端描述快照。"""
    op.drop_column("yp_user_tool_version", "mcp_description")
