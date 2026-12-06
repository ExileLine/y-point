# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 00:48:55
# @Author  : yangyuexiong
# @File    : 105_audit_event_context.py

"""为操作审计增加 HTTP 请求与业务资源关联。"""

import sqlalchemy as sa
from alembic import op

revision = "105"
down_revision = "104"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """增加可空上下文字段，历史事件保留空值。"""
    op.add_column("yp_audit_event", sa.Column("ip", sa.String(45), comment="请求来源 IP 地址"))
    op.add_column("yp_audit_event", sa.Column("request_id", sa.String(64), comment="关联的 HTTP 请求 ID"))
    op.add_column("yp_audit_event", sa.Column("resource_type", sa.String(32), comment="业务资源类型"))
    op.add_column("yp_audit_event", sa.Column("resource_id", sa.String(128), comment="业务资源标识"))


def downgrade() -> None:
    """移除审计上下文，保留事件本身。"""
    with op.batch_alter_table("yp_audit_event") as batch:
        batch.drop_column("resource_id")
        batch.drop_column("resource_type")
        batch.drop_column("request_id")
        batch.drop_column("ip")
