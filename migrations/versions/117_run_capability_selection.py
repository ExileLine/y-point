# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 15:27:19
# @Author  : yangyuexiong
# @File    : 117_run_capability_selection.py

"""持久化本轮显式能力选择，用于提交幂等和工作区续跑。"""

import sqlalchemy as sa
from alembic import op

revision = "117"
down_revision = "116"
branch_labels = None
depends_on = None

RUN_TABLE = "yp_agent_run"
RUN_SKILL_TABLE = "yp_run_skill"


def upgrade() -> None:
    """为运行增加可空能力选择，历史运行沿用缺省行为。"""
    op.add_column(
        RUN_TABLE,
        sa.Column("capability_selection", sa.JSON(none_as_null=True), comment="本轮明确选择的 Skill 和 MCP 连接 ID，保留空数组与缺省的区别"),
    )

    op.add_column(
        RUN_SKILL_TABLE,
        sa.Column("body_only", sa.Boolean(), nullable=False, server_default=sa.false(), comment="由模型按需加载，仅允许读取说明"),
    )


def downgrade() -> None:
    """移除提交选择字段，保留运行原有资源快照。"""
    op.drop_column(RUN_SKILL_TABLE, "body_only")
    op.drop_column(RUN_TABLE, "capability_selection")
