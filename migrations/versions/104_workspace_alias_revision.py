# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 00:44:00
# @Author  : yangyuexiong
# @File    : 104_workspace_alias_revision.py

"""Agent 别名修改后刷新历史轮次中的可用成员目录。"""

from alembic import op

revision = "104"
down_revision = "103"
branch_labels = None
depends_on = None

TRIGGER = "yp_workspace_revision_agent_config_alias"
REVISION_TRIGGER = "yp_workspace_revision_agent_config"


def upgrade() -> None:
    """让别名更新与现有目录字段使用同一个修订号。"""
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        op.execute(f"""
            CREATE TRIGGER {TRIGGER}
            AFTER UPDATE OF workspace_aliases ON yp_agent_config
            FOR EACH ROW WHEN NEW.workspace_aliases IS NOT OLD.workspace_aliases
            BEGIN
                UPDATE yp_workspace_snapshot_revision SET revision = revision + 1 WHERE scope = '$catalog';
            END
        """)
    elif dialect == "postgresql":
        op.execute(f"""
            CREATE TRIGGER {TRIGGER}
            AFTER UPDATE OF workspace_aliases ON yp_agent_config
            FOR EACH ROW WHEN (NEW.workspace_aliases::text IS DISTINCT FROM OLD.workspace_aliases::text)
            EXECUTE FUNCTION {REVISION_TRIGGER}()
        """)
        op.execute(f"""
            CREATE CONSTRAINT TRIGGER {TRIGGER}_flush
            AFTER UPDATE OF workspace_aliases ON yp_agent_config
            DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW WHEN (NEW.workspace_aliases::text IS DISTINCT FROM OLD.workspace_aliases::text)
            EXECUTE FUNCTION yp_workspace_revision_flush()
        """)
    else:
        return
    op.execute("UPDATE yp_workspace_snapshot_revision SET revision = revision + 1 WHERE scope = '$catalog'")


def downgrade() -> None:
    """移除别名修订触发器并推进游标，保留当前 Agent 别名。"""
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        op.execute(f"DROP TRIGGER {TRIGGER}")
    elif dialect == "postgresql":
        op.execute(f"DROP TRIGGER {TRIGGER}_flush ON yp_agent_config")
        op.execute(f"DROP TRIGGER {TRIGGER} ON yp_agent_config")
    else:
        return
    op.execute("UPDATE yp_workspace_snapshot_revision SET revision = revision + 1 WHERE scope = '$catalog'")
