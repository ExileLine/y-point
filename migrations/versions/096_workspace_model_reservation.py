# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 19:34:38
# @Author  : yangyuexiong
# @File    : 096_workspace_model_reservation.py

"""保存工作区模型请求的逐次额度预留和结算。"""

import sqlalchemy as sa
from alembic import op

revision = "096"
down_revision = "095"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """创建与整轮预算同事务更新的调用明细。"""
    op.create_table(
        "yp_workspace_model_reservation",
        sa.Column("id", sa.String(36), primary_key=True, comment="模型调用预留 ID"),
        sa.Column("thread_id", sa.String(36), nullable=False, comment="主对话 ID"),
        sa.Column("turn", sa.Integer(), nullable=False, comment="主轮次序号"),
        sa.Column("tokens", sa.BigInteger(), nullable=False, comment="当前记账的 Token 数"),
        sa.Column("cost", sa.Numeric(24, 12), nullable=False, comment="当前记账的估算成本"),
        sa.Column("input_price", sa.Numeric(14, 6), comment="预留时每百万输入 Token 价格"),
        sa.Column("output_price", sa.Numeric(14, 6), comment="预留时每百万输出 Token 价格"),
        sa.Column("settled", sa.Boolean(), server_default=sa.false(), nullable=False, comment="是否已经按供应商用量结算"),
        comment="工作区模型请求预留明细",
    )
    op.create_index("ix_yp_workspace_model_reservation_turn", "yp_workspace_model_reservation", ["thread_id", "turn"])


def downgrade() -> None:
    """移除逐次明细，保留已记入整轮的累计额度。"""
    op.drop_table("yp_workspace_model_reservation")
