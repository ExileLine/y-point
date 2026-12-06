# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 08:00:11
# @Author  : yangyuexiong
# @File    : 111_unify_model_reservations.py

"""让普通 Run 和工作区共同使用模型调用账本。"""

import sqlalchemy as sa
from alembic import op

revision = "111"
down_revision = "110"
branch_labels = None
depends_on = None

TABLE = "yp_workspace_model_reservation"


def upgrade() -> None:
    """增加用户归属和记账币种，允许无工作区的 Run 预留。"""
    with op.batch_alter_table(TABLE) as batch:
        batch.add_column(sa.Column("owner_id", sa.BigInteger(), comment="费用归属用户 ID，无法追溯的历史记录为空"))
        batch.add_column(sa.Column("currency", sa.String(3), comment="记账币种，无法追溯时为空"))
        batch.alter_column("thread_id", existing_type=sa.String(36), nullable=True, existing_comment="主对话 ID")
        batch.alter_column("turn", existing_type=sa.Integer(), nullable=True, existing_comment="主轮次序号")
        batch.create_index("ix_yp_workspace_model_reservation_owner", ["owner_id"])
        batch.create_index("ix_yp_workspace_model_reservation_run", ["run_id"])
    op.execute(f"""
        UPDATE {TABLE}
        SET owner_id = (SELECT thread.owner_id FROM yp_workspace_thread thread WHERE thread.id = {TABLE}.thread_id),
            currency = (SELECT budget.currency FROM yp_workspace_turn_budget budget
                        WHERE budget.thread_id = {TABLE}.thread_id AND budget.turn = {TABLE}.turn)
    """)


def downgrade() -> None:
    """恢复仅容纳工作区记录的旧结构。"""
    op.execute(f"DELETE FROM {TABLE} WHERE thread_id IS NULL")
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_index("ix_yp_workspace_model_reservation_run")
        batch.drop_index("ix_yp_workspace_model_reservation_owner")
        batch.alter_column("thread_id", existing_type=sa.String(36), nullable=False, existing_comment="主对话 ID")
        batch.alter_column("turn", existing_type=sa.Integer(), nullable=False, existing_comment="主轮次序号")
        batch.drop_column("currency")
        batch.drop_column("owner_id")
