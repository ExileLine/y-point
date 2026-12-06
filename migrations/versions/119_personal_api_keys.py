# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 16:55:55
# @Author  : yangyuexiong
# @File    : 119_personal_api_keys.py

"""加入个人 API Key 和共享模型账本的用户月额度。"""

import sqlalchemy as sa
from alembic import op

revision = "119"
down_revision = "118"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """创建 Key、用户月额度行，并记录每次调用原始归属月份。"""
    op.create_table(
        "yp_personal_api_key",
        sa.Column("id", sa.String(36), primary_key=True, comment="公开的 Key ID"),
        sa.Column("owner_id", sa.Integer(), nullable=False, comment="所属账号 ID"),
        sa.Column("name", sa.String(80), nullable=False, comment="用途名称"),
        sa.Column("digest", sa.String(64), nullable=False, comment="Key 的 SHA-256 摘要"),
        sa.Column("token_version", sa.Integer(), nullable=False, comment="签发时账号的凭据版本"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False, comment="有效期截止时间"),
        sa.Column("revoked_at", sa.DateTime(timezone=True), comment="吊销时间"),
        sa.Column("create_time", sa.DateTime(timezone=True), nullable=False, comment="创建时间"),
        comment="个人 API Key",
    )
    op.create_index("uq_yp_personal_api_key_digest", "yp_personal_api_key", ["digest"], unique=True)
    op.create_index("ix_yp_personal_api_key_owner", "yp_personal_api_key", ["owner_id"])
    op.create_table(
        "yp_model_user_monthly_budget",
        sa.Column("owner_id", sa.BigInteger(), primary_key=True, comment="费用归属用户 ID"),
        sa.Column("budget_date", sa.Date(), primary_key=True, comment="上海自然月首日"),
        sa.Column("tokens", sa.BigInteger(), nullable=False, comment="已结算和仍占用的预留 Token 总数"),
        comment="用户模型调用月额度",
    )
    op.add_column("yp_workspace_model_reservation", sa.Column("owner_budget_month", sa.Date(), comment="占用用户额度的上海自然月首日"))


def downgrade() -> None:
    """移除个人 Key 和月额度，保留历史 Run 及日额度。"""
    op.drop_column("yp_workspace_model_reservation", "owner_budget_month")
    op.drop_table("yp_model_user_monthly_budget")
    op.drop_table("yp_personal_api_key")
