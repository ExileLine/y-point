# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 15:01:18
# @Author  : yangyuexiong
# @File    : 087_auth_refresh_rotation.py

"""记录刷新令牌的上一代哈希和最近轮换时间。"""

import sqlalchemy as sa
from alembic import op

from app.models.base import ShanghaiDateTime

revision = "087"
down_revision = "086"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """为并发刷新和会话撤销保存必要的轮换状态。"""
    op.add_column("yp_auth_session", sa.Column("previous_refresh_hash", sa.String(64), nullable=True, comment="上一代刷新令牌哈希"))
    op.add_column("yp_auth_session", sa.Column("rotated_at", ShanghaiDateTime(), nullable=True, comment="最近一次刷新令牌轮换时间"))


def downgrade() -> None:
    """移除轮换历史，保留当前会话及最新令牌哈希。"""
    op.drop_column("yp_auth_session", "rotated_at")
    op.drop_column("yp_auth_session", "previous_refresh_hash")
