# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 13:09:26
# @Author  : yangyuexiong
# @File    : 072_personal_memory.py

"""添加本人记忆、旧版本及账号开关和清除边界。"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import DATETIME

revision = "072"
down_revision = "071"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """创建独立存储，按账号分页并支持物理清除。"""
    instant = sa.DateTime(timezone=True).with_variant(DATETIME(fsp=6), "mysql")
    op.create_table(
        "yp_memory_settings",
        sa.Column("owner_id", sa.Integer(), primary_key=True, autoincrement=False, comment="记忆所有者账号 ID"),
        sa.Column("allow_extraction", sa.Boolean(), nullable=False, comment="允许后台提炼"),
        sa.Column("allow_use", sa.Boolean(), nullable=False, comment="允许检索和注入"),
        sa.Column("revision", sa.Integer(), nullable=False, comment="个人记忆管理集合版本"),
        sa.Column("generation", sa.Integer(), nullable=False, comment="后台提炼的失效代次"),
        sa.Column("cleared_at", instant, nullable=True, comment="最近彻底清除的时间"),
        comment="个人记忆设置与清除边界",
    )
    op.create_table(
        "yp_personal_memory",
        sa.Column("id", sa.String(36), primary_key=True, comment="记忆 ID"),
        sa.Column("owner_id", sa.Integer(), nullable=False, comment="记忆所有者账号 ID"),
        sa.Column("title", sa.String(100), nullable=False, comment="记忆标题"),
        sa.Column("memory_text", sa.Text(), nullable=False, comment="个人记忆正文"),
        sa.Column("scope", sa.String(16), nullable=False, comment="账号或指定 Agent 范围"),
        sa.Column("agent_id", sa.Integer(), nullable=True, comment="范围绑定的 Agent ID"),
        sa.Column("source", sa.String(16), nullable=False, comment="记忆创建来源"),
        sa.Column("version", sa.Integer(), nullable=False, comment="当前记忆版本"),
        sa.Column("updated_at", instant, nullable=False, comment="当前版本保存时间"),
        comment="个人记忆当前版本",
    )
    op.create_index("ix_yp_personal_memory_owner_updated", "yp_personal_memory", ["owner_id", "updated_at", "id"])
    op.create_table(
        "yp_personal_memory_version",
        sa.Column("memory_id", sa.String(36), primary_key=True, comment="记忆 ID"),
        sa.Column("version", sa.Integer(), primary_key=True, comment="被替换的版本号"),
        sa.Column("owner_id", sa.Integer(), nullable=False, comment="记忆所有者账号 ID"),
        sa.Column("title", sa.String(100), nullable=False, comment="旧版记忆标题"),
        sa.Column("memory_text", sa.Text(), nullable=False, comment="旧版记忆正文"),
        sa.Column("scope", sa.String(16), nullable=False, comment="旧版记忆作用域"),
        sa.Column("agent_id", sa.Integer(), nullable=True, comment="旧版范围绑定的 Agent ID"),
        sa.Column("updated_at", instant, nullable=False, comment="旧版本保存时间"),
        comment="个人记忆更正历史",
    )
    op.create_index("ix_yp_personal_memory_version_owner", "yp_personal_memory_version", ["owner_id"])


def downgrade() -> None:
    """仅在没有记忆、设置或清除边界时允许回退。"""
    bind = op.get_bind()
    tables = ("yp_personal_memory_version", "yp_personal_memory", "yp_memory_settings")
    if any(bind.execute(sa.select(sa.literal(1)).select_from(sa.table(table)).limit(1)).first() for table in tables):
        raise RuntimeError("个人记忆已有内容、开关或清除记录，请先备份并迁出个人记忆数据")
    for table in tables:
        op.drop_table(table)
