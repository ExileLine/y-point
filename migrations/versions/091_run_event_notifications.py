# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 17:02:00
# @Author  : yangyuexiong
# @File    : 091_run_event_notifications.py

"""在 PostgreSQL 的运行事件写入事务提交后通知观察端。"""

from alembic import op

revision = "091"
down_revision = "090"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """安装事件通知触发器，通知仅包含所属 Run ID。"""
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("""
        CREATE FUNCTION yp_notify_run_event() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            PERFORM pg_notify('yp_run_event', NEW.run_id);
            RETURN NULL;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER yp_notify_run_event
        AFTER INSERT ON yp_agent_run_event
        FOR EACH ROW EXECUTE FUNCTION yp_notify_run_event()
    """)


def downgrade() -> None:
    """移除 PostgreSQL 事件触发器和通知函数。"""
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TRIGGER yp_notify_run_event ON yp_agent_run_event")
        op.execute("DROP FUNCTION yp_notify_run_event()")
