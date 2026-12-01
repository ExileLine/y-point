# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 20:16:55
# @Author  : yangyuexiong
# @File    : 077_session_branches.py

"""为会话保存分支来源和经检查点核对的文本。"""

import sqlalchemy as sa
from alembic import op

revision = "077"
down_revision = "076"
branch_labels = None
depends_on = None
TABLE = "yp_agent_session"


def upgrade() -> None:
    """为既有会话添加可空的来源字段。"""
    op.add_column(TABLE, sa.Column("source_session_id", sa.String(36), comment="分支来源会话 ID"))
    op.add_column(TABLE, sa.Column("source_run_id", sa.String(36), comment="分支来源运行 ID"))
    op.add_column(TABLE, sa.Column("source_checkpoint_id", sa.String(128), comment="分支来源终态检查点 ID"))
    op.add_column(TABLE, sa.Column("branch_messages", sa.JSON(none_as_null=True), comment="分支继承的公开纯文本轮次"))
    op.create_index("ix_yp_agent_session_source_session_id", TABLE, ["source_session_id"])


def downgrade() -> None:
    """检测到分支时阻止丢失历史来源的降级。"""
    if op.get_bind().execute(sa.text("SELECT COUNT(*) FROM yp_agent_session WHERE source_run_id IS NOT NULL")).scalar():
        raise RuntimeError("已存在分支会话，请恢复升级前备份")
    op.drop_index("ix_yp_agent_session_source_session_id", table_name=TABLE)
    for column in ("branch_messages", "source_checkpoint_id", "source_run_id", "source_session_id"):
        op.drop_column(TABLE, column)
