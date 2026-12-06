# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 17:25:00
# @Author  : yangyuexiong
# @File    : 121_prompt_datasets.py

"""加入可复用的私有指令评测数据集。"""

import sqlalchemy as sa
from alembic import op

revision = "121"
down_revision = "120"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """创建可被多份评测报告引用的固定样本集。"""
    op.create_table(
        "yp_prompt_dataset",
        sa.Column("id", sa.String(36), primary_key=True, comment="评测数据集 ID"),
        sa.Column("agent_id", sa.Integer(), nullable=False, comment="智能体 ID"),
        sa.Column("name", sa.String(120), nullable=False, comment="数据集名称"),
        sa.Column("samples", sa.JSON(), nullable=False, comment="样本及评估器参数"),
        sa.Column("saved_at", sa.DateTime(timezone=True), nullable=False, comment="数据集保存时间"),
        comment="智能体私有指令评测数据集",
    )
    op.create_index("ix_yp_prompt_dataset_agent_id", "yp_prompt_dataset", ["agent_id"])


def downgrade() -> None:
    """移除数据集，已完成报告仍保留输入和结果。"""
    op.drop_table("yp_prompt_dataset")
