# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 16:37:14
# @Author  : yangyuexiong
# @File    : 118_personal_memory_conflict.py

"""持久化待用户确认的记忆提炼候选。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import DATETIME

revision = "118"
down_revision = "117"
branch_labels = None
depends_on = None

TABLE = "yp_personal_memory_conflict"


def _conflict_count_comment(comment: str) -> None:
    """同步支持列注释的数据库中的冲突计数含义。"""
    if op.get_context().dialect.name in {"postgresql", "mysql"}:
        op.alter_column("yp_memory_extraction_job", "conflict_count", existing_type=sa.Integer(), existing_nullable=False, comment=comment)


def upgrade() -> None:
    """创建独立候选表，历史记忆无需回填。"""
    instant = sa.DateTime(timezone=True).with_variant(DATETIME(fsp=6), "mysql")
    op.create_table(
        TABLE,
        sa.Column("memory_id", sa.String(36), primary_key=True, comment="候选对应的个人记忆 ID"),
        sa.Column("id", sa.String(36), nullable=False, comment="用于校验用户看过的候选 ID"),
        sa.Column("owner_id", sa.Integer(), nullable=False, comment="记忆所有者账号 ID"),
        sa.Column("memory_text", sa.Text(), nullable=False, comment="待确认的提炼原话"),
        sa.Column("source_run_id", sa.String(36), nullable=False, comment="提炼候选的来源运行 ID"),
        sa.Column("expires_at", instant, nullable=False, comment="待确认候选的到期时间"),
        comment="个人记忆待确认的冲突候选",
    )
    op.create_index("ix_yp_memory_conflict_owner", TABLE, ["owner_id"])
    op.create_index("ix_yp_memory_conflict_origin", TABLE, ["source_run_id"])
    _conflict_count_comment("与现有记忆冲突的候选数量")


def downgrade() -> None:
    """删除待确认候选表，保留已生效的记忆及更正历史。"""
    op.drop_table(TABLE)
    _conflict_count_comment("与现有记忆冲突而舍弃的数量")
