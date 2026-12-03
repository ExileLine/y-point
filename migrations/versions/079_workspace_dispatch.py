# -*- coding: utf-8 -*-
# @Time    : 2026-12-02 13:59:02
# @Author  : yangyuexiong
# @File    : 079_workspace_dispatch.py

"""登记一次语义分发的原始消息、模式和幂等身份。"""

import sqlalchemy as sa
from alembic import op

revision = "079"
down_revision = "078"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """增加主轮次记录，保留已存在的指定成员会话。"""
    op.create_table(
        "yp_workspace_dispatch",
        sa.Column("thread_id", sa.String(36), primary_key=True, comment="主对话 ID"),
        sa.Column("turn", sa.Integer(), primary_key=True, autoincrement=False, comment="主轮次序号"),
        sa.Column("request_id", sa.String(36), nullable=False, comment="客户端提交 UUID"),
        sa.Column("fingerprint", sa.String(64), nullable=False, comment="完整请求摘要"),
        sa.Column("mode", sa.String(24), nullable=False, comment="协同模式"),
        sa.Column("message", sa.Text(), nullable=False, comment="用户原始问题"),
        sa.UniqueConstraint("thread_id", "request_id", name="uq_yp_workspace_dispatch_request"),
        comment="主对话语义分发记录",
    )


def downgrade() -> None:
    """已有协作轮次时保护来源记录。"""
    if op.get_bind().execute(sa.text("SELECT 1 FROM yp_workspace_dispatch LIMIT 1")).first():
        raise RuntimeError("请先备份并迁出语义分发记录")
    op.drop_table("yp_workspace_dispatch")
