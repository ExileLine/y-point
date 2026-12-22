# -*- coding: utf-8 -*-
# @Time    : 2026-12-22 21:40:00
# @Author  : yangyuexiong
# @File    : d8e4a2b7c901.py

"""add_inbox_item_state"""

from alembic import op
import sqlalchemy as sa


revision = "d8e4a2b7c901"
down_revision = "c7a1f3e9b204"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """创建收件箱事项用户级已读与归档状态表。"""
    op.create_table(
        "yp_inbox_item_state",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False, comment="主键 ID"),
        sa.Column("user_id", sa.BigInteger(), nullable=False, comment="归属用户 ID"),
        sa.Column(
            "item_key",
            sa.String(length=128),
            nullable=False,
            comment="收件箱事项唯一键（如 delivery:run_xxx / alert:run_xxx）",
        ),
        sa.Column(
            "category",
            sa.String(length=32),
            nullable=False,
            comment="事项分类（automation_delivery / run_alert）",
        ),
        sa.Column("is_read", sa.Boolean(), server_default=sa.false(), nullable=False, comment="是否已读"),
        sa.Column("is_archived", sa.Boolean(), server_default=sa.false(), nullable=False, comment="是否已归档隐藏"),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True, comment="标记已读时间"),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True, comment="归档时间"),
        sa.Column("create_time", sa.DateTime(timezone=True), nullable=False, comment="创建时间"),
        sa.Column("update_time", sa.DateTime(timezone=True), nullable=False, comment="更新时间"),
        sa.Column("create_timestamp", sa.BigInteger(), nullable=False, comment="创建时间戳"),
        sa.Column("update_timestamp", sa.BigInteger(), nullable=False, comment="更新时间戳"),
        sa.Column("is_deleted", sa.BigInteger(), nullable=True, comment="逻辑删除标识"),
        sa.Column("status", sa.BigInteger(), nullable=True, comment="状态(通用字段)"),
        sa.PrimaryKeyConstraint("id"),
        comment="收件箱事项用户已读与归档状态表",
    )
    op.create_index("uq_yp_inbox_item_user_key", "yp_inbox_item_state", ["user_id", "item_key"], unique=True)
    op.create_index(
        "idx_yp_inbox_item_user_cat",
        "yp_inbox_item_state",
        ["user_id", "category", "is_archived", "is_read"],
        unique=False,
    )


def downgrade() -> None:
    """回退删除收件箱状态表。"""
    op.drop_index("idx_yp_inbox_item_user_cat", table_name="yp_inbox_item_state")
    op.drop_index("uq_yp_inbox_item_user_key", table_name="yp_inbox_item_state")
    op.drop_table("yp_inbox_item_state")
