# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 18:12:27
# @Author  : yangyuexiong
# @File    : 122_run_interactions.py

"""记录运行的人工暂停、附件版本和分段读取模式。"""

import sqlalchemy as sa
from alembic import op

revision = "122"
down_revision = "121"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """增加人工暂停及版本化附件回读所需字段。"""
    op.add_column("yp_agent_run", sa.Column("human_pause", sa.JSON(none_as_null=True), comment="人工暂停请求、检查点等待计划和补充指示"))
    op.add_column("yp_agent_message_attachment", sa.Column("sha256", sa.String(64), comment="提交时文件内容 SHA-256 快照"))
    op.add_column("yp_agent_session", sa.Column("replayed_attachment", sa.JSON(none_as_null=True), comment="分支已重读附件的版本与覆盖范围"))
    op.add_column("yp_agent_run", sa.Column("paged_attachment_ids", sa.JSON(none_as_null=True), comment="本轮按需分段读取的附件 ID"))


def downgrade() -> None:
    """移除本次新增的运行与附件字段。"""
    op.drop_column("yp_agent_run", "human_pause")
    op.drop_column("yp_agent_run", "paged_attachment_ids")
    op.drop_column("yp_agent_session", "replayed_attachment")
    op.drop_column("yp_agent_message_attachment", "sha256")
