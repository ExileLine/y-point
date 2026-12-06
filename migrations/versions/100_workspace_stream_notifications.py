# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 20:46:21
# @Author  : yangyuexiong
# @File    : 100_workspace_stream_notifications.py

"""提交主对话、派发和成员运行变更后唤醒工作区观察端。"""

from alembic import op

revision = "100"
down_revision = "099"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """复用运行事件通知通道，以前缀区分主对话和 Run 订阅。"""
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("""
        CREATE FUNCTION yp_notify_workspace() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            workspace_id text;
        BEGIN
            IF TG_TABLE_NAME = 'yp_agent_run_event' THEN
                SELECT COALESCE(s.workspace_thread_id, d.thread_id)
                  INTO workspace_id
                  FROM yp_agent_run r
                  LEFT JOIN yp_agent_session s ON s.id = r.session_id
                  LEFT JOIN yp_workspace_dispatch d ON d.fallback_run_id = r.id
                 WHERE r.id = NEW.run_id;
            ELSIF TG_TABLE_NAME = 'yp_workspace_thread' THEN
                workspace_id := NEW.id;
            ELSIF TG_OP = 'DELETE' THEN
                workspace_id := OLD.thread_id;
            ELSE
                workspace_id := NEW.thread_id;
            END IF;
            IF workspace_id IS NOT NULL THEN
                PERFORM pg_notify('yp_run_event', 'workspace:' || workspace_id);
            END IF;
            RETURN NULL;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER yp_notify_workspace_run AFTER INSERT ON yp_agent_run_event
        FOR EACH ROW WHEN (NEW.event_type = 'state') EXECUTE FUNCTION yp_notify_workspace()
    """)
    op.execute("""
        CREATE TRIGGER yp_notify_workspace_thread AFTER UPDATE ON yp_workspace_thread
        FOR EACH ROW EXECUTE FUNCTION yp_notify_workspace()
    """)
    op.execute("""
        CREATE TRIGGER yp_notify_workspace_dispatch
        AFTER INSERT OR DELETE OR UPDATE OF coordination, followup, summary, fallback_run_id, routing
        ON yp_workspace_dispatch FOR EACH ROW EXECUTE FUNCTION yp_notify_workspace()
    """)


def downgrade() -> None:
    """移除工作区通知，保留独立运行的通知触发器。"""
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("DROP TRIGGER yp_notify_workspace_dispatch ON yp_workspace_dispatch")
    op.execute("DROP TRIGGER yp_notify_workspace_thread ON yp_workspace_thread")
    op.execute("DROP TRIGGER yp_notify_workspace_run ON yp_agent_run_event")
    op.execute("DROP FUNCTION yp_notify_workspace()")
