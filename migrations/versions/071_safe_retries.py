# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 10:24:55
# @Author  : yangyuexiong
# @File    : 071_safe_retries.py

"""持久化知识索引重试时间及供应商操作冷却窗口。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import DATETIME

revision = "071"
down_revision = "070"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """添加可空队列时间和隔离范围，不改写已有任务。"""
    precise_datetime = sa.DateTime(timezone=True).with_variant(DATETIME(fsp=6), "mysql")
    op.add_column("yp_knowledge_job", sa.Column("retry_at", precise_datetime, nullable=True, comment="自动重试最早领取时间"))
    op.add_column("yp_knowledge_job", sa.Column("retry_deadline_at", precise_datetime, nullable=True, comment="自动恢复窗口截止时间"))
    op.create_table(
        "yp_provider_retry_cooldown",
        sa.Column("provider_id", sa.Integer(), primary_key=True, comment="供应商连接 ID"),
        sa.Column("operation", sa.String(24), primary_key=True, comment="独立的模型请求操作"),
        sa.Column("blocked_until", precise_datetime, nullable=False, comment="冷却或探测窗口到期时间"),
        sa.Column("upstream_status", sa.Integer(), nullable=False, comment="最近的脱敏瞬时失败状态"),
        comment="供应商操作故障冷却和探测窗口",
    )


def downgrade() -> None:
    """回退队列时间和冷却窗口，保留索引、任务及其历史。"""
    with op.batch_alter_table("yp_knowledge_job") as batch:
        batch.drop_column("retry_deadline_at")
        batch.drop_column("retry_at")
    op.drop_table("yp_provider_retry_cooldown")
