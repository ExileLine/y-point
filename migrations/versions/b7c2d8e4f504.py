# -*- coding: utf-8 -*-
# @Time    : 2026-12-24 10:30:00
# @Author  : yangyuexiong
# @File    : b7c2d8e4f504.py

"""drop_legacy_aps_tasks_table"""

from alembic import op
import sqlalchemy as sa


revision = "b7c2d8e4f504"
down_revision = "a9d4e7b2c103"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """清理历史遗留且未使用的旧定时任务表 yp_aps_tasks。"""
    inspector = sa.inspect(op.get_bind())
    if "yp_aps_tasks" in set(inspector.get_table_names()):
        op.drop_table("yp_aps_tasks")


def downgrade() -> None:
    """回退重建旧定时任务表 yp_aps_tasks。"""
    inspector = sa.inspect(op.get_bind())
    if "yp_aps_tasks" in set(inspector.get_table_names()):
        return
    op.create_table(
        "yp_aps_tasks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False, comment="主键 ID"),
        sa.Column("task_id", sa.String(length=64), nullable=False, comment="任务id"),
        sa.Column("trigger_type", sa.String(length=16), nullable=False, comment="触发器类型:date;interval;cron"),
        sa.Column("trigger_param", sa.JSON(), nullable=False, comment="触发器参数"),
        sa.Column("task_function_name", sa.String(length=255), nullable=True, comment="任务函数名称"),
        sa.Column("task_function_args", sa.JSON(), nullable=False, comment="任务参数:args"),
        sa.Column("task_function_kwargs", sa.JSON(), nullable=False, comment="任务参数:kwargs"),
        sa.Column("create_time", sa.DateTime(timezone=True), nullable=False, comment="创建时间"),
        sa.Column("update_time", sa.DateTime(timezone=True), nullable=False, comment="更新时间"),
        sa.Column("create_timestamp", sa.BigInteger(), nullable=False, comment="创建时间戳"),
        sa.Column("update_timestamp", sa.BigInteger(), nullable=False, comment="更新时间戳"),
        sa.Column("is_deleted", sa.BigInteger(), nullable=True, comment="逻辑删除标识"),
        sa.Column("status", sa.BigInteger(), nullable=True, comment="状态(通用字段)"),
        sa.PrimaryKeyConstraint("id"),
        comment="定时任务表",
    )
