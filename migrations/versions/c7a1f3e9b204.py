# -*- coding: utf-8 -*-
# @Time    : 2026-12-22 17:30:00
# @Author  : yangyuexiong
# @File    : c7a1f3e9b204.py

"""add_share_attachments_and_task_delivery_options"""

from alembic import op
import sqlalchemy as sa


revision = "c7a1f3e9b204"
down_revision = "4ac09f6e542f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """应用本次结构变更。"""
    with op.batch_alter_table("yp_session_share") as batch_op:
        batch_op.add_column(
            sa.Column(
                "include_attachments",
                sa.Boolean(),
                server_default=sa.false(),
                nullable=False,
                comment="是否公开展示用户上传附件（默认关闭防隐私泄露）",
            )
        )

    with op.batch_alter_table("yp_scheduled_task") as batch_op:
        batch_op.add_column(
            sa.Column(
                "apply_model_to_subagents",
                sa.Boolean(),
                server_default=sa.true(),
                nullable=False,
                comment="指定模型时是否同步覆盖子 Agent 与团队成员模型",
            )
        )
        batch_op.add_column(
            sa.Column(
                "auto_share_on_notify",
                sa.Boolean(),
                server_default=sa.false(),
                nullable=False,
                comment="触发群推送时是否自动生成免登录只读报告分享链接",
            )
        )
        batch_op.add_column(
            sa.Column(
                "share_expires_in_days",
                sa.Integer(),
                server_default=sa.text("7"),
                nullable=True,
                comment="自动生成只读分享链接的有效天数（空为永久）",
            )
        )


def downgrade() -> None:
    """回退本次结构变更。"""
    with op.batch_alter_table("yp_scheduled_task") as batch_op:
        batch_op.drop_column("share_expires_in_days")
        batch_op.drop_column("auto_share_on_notify")
        batch_op.drop_column("apply_model_to_subagents")

    with op.batch_alter_table("yp_session_share") as batch_op:
        batch_op.drop_column("include_attachments")
