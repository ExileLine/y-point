# -*- coding: utf-8 -*-
# @Time    : 2026-12-03 00:42:16
# @Author  : yangyuexiong
# @File    : 082_workspace_coordination.py

"""持久化工作区结果引用、补证请求与汇总租约。"""

import sqlalchemy as sa
from alembic import op

from app.models.base import ShanghaiDateTime

revision = "082"
down_revision = "081"
branch_labels = None
depends_on = None

TABLE = "yp_workspace_dispatch"


def upgrade() -> None:
    """增加可选协作字段，保留所有历史轮次和 Run。"""
    op.add_column(TABLE, sa.Column("coordination", sa.String(24), comment="待处理、已完成或已取消的协作状态"))
    op.add_column(TABLE, sa.Column("allow_followup", sa.Boolean(), nullable=False, server_default=sa.false(), comment="是否允许本轮成员发起补证"))
    op.add_column(TABLE, sa.Column("routing", sa.JSON(), comment="路由版本、选中成员与历史引用"))
    op.add_column(TABLE, sa.Column("followup", sa.JSON(), comment="成员补证请求及追加任务记录"))
    op.add_column(TABLE, sa.Column("summary", sa.JSON(), comment="附来源的综合答复与缺项"))
    op.add_column(TABLE, sa.Column("lease_token", sa.String(36), comment="汇总 Worker 的租约令牌"))
    op.add_column(TABLE, sa.Column("lease_until", ShanghaiDateTime(), comment="汇总租约截止时间"))
    op.create_index("ix_yp_workspace_dispatch_coordination", TABLE, ["coordination", "lease_until"])
    op.add_column("yp_agent_run", sa.Column("workspace_source_ids", sa.JSON(), comment="工作区授权交付资料的来源运行 ID"))
    op.add_column("yp_agent_config", sa.Column("workspace_aliases", sa.JSON(), comment="用于工作区匹配的智能体别名"))


def downgrade() -> None:
    """仅在没有新增交接记录时移除协作字段。"""
    if op.get_bind().execute(sa.text(f"SELECT 1 FROM {TABLE} WHERE routing IS NOT NULL OR coordination IS NOT NULL LIMIT 1")).first():
        raise RuntimeError("请先备份并迁出工作区协作记录")
    if op.get_bind().execute(sa.text("SELECT 1 FROM yp_agent_config WHERE workspace_aliases IS NOT NULL LIMIT 1")).first():
        raise RuntimeError("请先备份并迁出工作区别名")
    op.drop_column("yp_agent_config", "workspace_aliases")
    op.drop_column("yp_agent_run", "workspace_source_ids")
    op.drop_index("ix_yp_workspace_dispatch_coordination", table_name=TABLE)
    for column in ("lease_until", "lease_token", "summary", "followup", "routing", "allow_followup", "coordination"):
        op.drop_column(TABLE, column)
