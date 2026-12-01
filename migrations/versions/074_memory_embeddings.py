# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 16:12:08
# @Author  : yangyuexiong
# @File    : 074_memory_embeddings.py

"""为个人记忆增加可重建的语义检索向量。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import DATETIME

revision = "074"
down_revision = "073"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """保留现有记忆，启用语义检索后由 Worker 按需生成向量。"""
    instant = sa.DateTime(timezone=True).with_variant(DATETIME(fsp=6), "mysql")
    op.add_column("yp_personal_memory", sa.Column("embedding", sa.JSON(none_as_null=True), comment="当前记忆版本的归一化向量"))
    op.add_column("yp_personal_memory", sa.Column("embedding_space", sa.String(64), comment="向量使用的嵌入模型与连接指纹"))
    op.add_column("yp_personal_memory", sa.Column("embedding_available_at", instant, comment="嵌入任务可领取时间或租约截止"))


def downgrade() -> None:
    """只移除可重建的检索数据。"""
    op.drop_column("yp_personal_memory", "embedding_available_at")
    op.drop_column("yp_personal_memory", "embedding_space")
    op.drop_column("yp_personal_memory", "embedding")
