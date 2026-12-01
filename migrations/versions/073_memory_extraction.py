# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 14:35:33
# @Author  : yangyuexiong
# @File    : 073_memory_extraction.py

"""为个人记忆增加后台任务、来源和到期时间。"""

from datetime import datetime
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import DATETIME

revision = "073"
down_revision = "072"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """保留现有记忆，为已开启的用户从当前时间建立提炼边界。"""
    instant = sa.DateTime(timezone=True).with_variant(DATETIME(fsp=6), "mysql")
    op.add_column("yp_memory_settings", sa.Column("extraction_since", instant, comment="当前代次允许提炼的对话时间下界"))
    settings = sa.table("yp_memory_settings", sa.column("allow_extraction", sa.Boolean()), sa.column("extraction_since", instant))
    op.execute(settings.update().where(settings.c.allow_extraction.is_(True)).values(extraction_since=datetime.now(ZoneInfo("Asia/Shanghai"))))
    op.add_column("yp_personal_memory", sa.Column("source_run_id", sa.String(36), comment="历史提炼的来源运行 ID"))
    op.add_column("yp_personal_memory", sa.Column("expires_at", instant, comment="自动提炼内容的到期时间"))
    op.create_index("ix_yp_personal_memory_origin", "yp_personal_memory", ["source_run_id"])
    op.create_index("ix_yp_personal_memory_expires", "yp_personal_memory", ["expires_at"])
    op.create_table(
        "yp_memory_extraction_job",
        sa.Column("run_id", sa.String(36), primary_key=True, comment="来源运行 ID，同时作为幂等键"),
        sa.Column("owner_id", sa.Integer(), nullable=False, comment="记忆所有者账号 ID"),
        sa.Column("generation", sa.Integer(), nullable=False, comment="入队时的记忆提炼代次"),
        sa.Column("state", sa.String(16), nullable=False, comment="任务状态"),
        sa.Column("attempts", sa.Integer(), nullable=False, comment="已领取次数"),
        sa.Column("available_at", instant, nullable=False, comment="下次可领取时间，运行中为租约截止"),
        sa.Column("lease", sa.String(36), comment="本次任务租约标识"),
        sa.Column("outcome", sa.String(32), comment="脱敏任务结果或失败原因"),
        sa.Column("candidate_count", sa.Integer(), nullable=False, comment="校验后的候选数量"),
        sa.Column("conflict_count", sa.Integer(), nullable=False, comment="与现有记忆冲突而舍弃的数量"),
        comment="个人记忆提炼任务和每轮提炼结果",
    )
    op.create_index("ix_yp_memory_extract_ready", "yp_memory_extraction_job", ["state", "available_at", "run_id"])
    op.create_index("ix_yp_memory_extract_owner", "yp_memory_extraction_job", ["owner_id"])


def downgrade() -> None:
    """存在自动提炼正文时阻止有损降级。"""
    memory = sa.table("yp_personal_memory", sa.column("source_run_id"))
    if op.get_bind().execute(sa.select(sa.literal(1)).select_from(memory).where(memory.c.source_run_id.is_not(None)).limit(1)).first():
        raise RuntimeError("存在提炼记忆，请先备份并迁出后再降级")
    op.drop_table("yp_memory_extraction_job")
    op.drop_index("ix_yp_personal_memory_expires", table_name="yp_personal_memory")
    op.drop_index("ix_yp_personal_memory_origin", table_name="yp_personal_memory")
    op.drop_column("yp_personal_memory", "expires_at")
    op.drop_column("yp_personal_memory", "source_run_id")
    op.drop_column("yp_memory_settings", "extraction_since")
