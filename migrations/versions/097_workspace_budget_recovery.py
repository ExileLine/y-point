# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 19:43:00
# @Author  : yangyuexiong
# @File    : 097_workspace_budget_recovery.py

"""固化历史轮次的预算边界，记录未返回用量的模型调用。"""

import sqlalchemy as sa
from alembic import op

revision = "097"
down_revision = "096"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """按已有预算记录确定老主对话的边界，新主对话从首轮开始扣账。"""
    op.add_column("yp_workspace_thread", sa.Column("budget_from_turn", sa.Integer(), server_default="1", nullable=False, comment="开始强制工作区预算的轮次"))
    op.execute(sa.text("""
        UPDATE yp_workspace_thread
        SET budget_from_turn = COALESCE(
            (SELECT MIN(b.turn) FROM yp_workspace_turn_budget b WHERE b.thread_id = yp_workspace_thread.id),
            version
        )
    """))
    table = "yp_workspace_model_reservation"
    op.add_column(table, sa.Column("conservative", sa.Boolean(), server_default=sa.false(), nullable=False, comment="已按预留额结束未知调用"))
    op.add_column(table, sa.Column("run_id", sa.String(36), comment="本次调用所属运行 ID"))
    op.add_column(table, sa.Column("lease_token", sa.String(36), comment="发起调用时的运行租约令牌"))
    op.add_column(table, sa.Column("expires_at", sa.DateTime(timezone=True), comment="独立路由和汇总的最晚结算时间"))
    op.execute(sa.text("UPDATE yp_workspace_model_reservation SET conservative = true WHERE settled = false"))
    op.create_index("ix_yp_workspace_model_reservation_pending", table, ["settled", "conservative", "expires_at"])


def downgrade() -> None:
    """移除历史边界与未知调用状态，保留此前已记入整轮的额度。"""
    table = "yp_workspace_model_reservation"
    op.drop_index("ix_yp_workspace_model_reservation_pending", table_name=table)
    for name in ("expires_at", "lease_token", "run_id", "conservative"):
        op.drop_column(table, name)
    op.drop_column("yp_workspace_thread", "budget_from_turn")
