# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 09:39:58
# @Author  : yangyuexiong
# @File    : 070_run_diagnostics_indexes.py

"""为运行诊断的有序检索及时间窗口统计添加索引。"""

from alembic import op

revision = "070"
down_revision = "069"
branch_labels = None
depends_on = None

TABLE = "yp_agent_run_event"
INDEXES = (
    ("ix_run_event_run_type_state_seq", ["run_id", "event_type", "state", "sequence"]),
    ("ix_run_event_run_call_type_seq", ["run_id", "tool_call_id", "event_type", "sequence"]),
    ("ix_run_event_type_created", ["event_type", "create_time"]),
)


def upgrade() -> None:
    """建立索引并保留现有运行和事件。"""
    for name, columns in INDEXES:
        op.create_index(name, TABLE, columns)


def downgrade() -> None:
    """移除诊断查询索引。"""
    for name, _ in reversed(INDEXES):
        op.drop_index(name, table_name=TABLE)
