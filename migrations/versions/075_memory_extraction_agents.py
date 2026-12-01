# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 16:52:36
# @Author  : yangyuexiong
# @File    : 075_memory_extraction_agents.py

"""保存历史提炼允许的 Agent 范围。"""

import sqlalchemy as sa
from alembic import op

revision = "075"
down_revision = "074"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """已有账号沿用原有来源范围，保留提炼开关及记忆。"""
    op.add_column(
        "yp_memory_settings",
        sa.Column("extraction_all_agents", sa.Boolean(), server_default=sa.true(), nullable=False, comment="允许从全部可用 Agent 提炼"),
    )
    op.create_table(
        "yp_memory_extraction_agent",
        sa.Column("owner_id", sa.Integer(), primary_key=True, autoincrement=False, comment="记忆所有者账号 ID"),
        sa.Column("agent_id", sa.Integer(), primary_key=True, autoincrement=False, comment="已选择的提炼来源 Agent ID"),
        comment="个人记忆提炼来源 Agent",
    )


def downgrade() -> None:
    """回退到旧版前关闭受限账号的提炼，防止回退扩大授权。"""
    settings = sa.table(
        "yp_memory_settings",
        sa.column("extraction_all_agents", sa.Boolean()),
        sa.column("allow_extraction", sa.Boolean()),
        sa.column("extraction_since", sa.DateTime()),
        sa.column("generation", sa.Integer()),
        sa.column("revision", sa.Integer()),
    )
    op.execute(
        settings.update()
        .where(settings.c.extraction_all_agents.is_(False))
        .values(allow_extraction=False, extraction_since=None, generation=settings.c.generation + 1, revision=settings.c.revision + 1),
    )
    op.drop_table("yp_memory_extraction_agent")
    op.drop_column("yp_memory_settings", "extraction_all_agents")
