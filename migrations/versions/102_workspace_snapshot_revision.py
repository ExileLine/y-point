# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 21:27:33
# @Author  : yangyuexiong
# @File    : 102_workspace_snapshot_revision.py

"""为工作区历史游标记录提交后的授权与快照变更。"""

from secrets import randbits

import sqlalchemy as sa
from alembic import op

revision = "102"
down_revision = "101"
branch_labels = None
depends_on = None

REVISION_TABLE = "yp_workspace_snapshot_revision"
CATALOG_SCOPE = "'$catalog'"
OWNER_SCOPE = "'$owner:'"

RUN_SCOPE = """COALESCE(
    (SELECT workspace_thread_id FROM yp_agent_session WHERE id = {row}.session_id),
    (SELECT thread_id FROM yp_workspace_dispatch WHERE fallback_run_id = {row}.id)
)"""

# 租约续期、事件分片和预算使用量不影响历史页内容。
SOURCES = {
    "agent_session": ("id, workspace_thread_id, workspace_turn, owner_id, is_deleted, agent_id, title", "SELECT {row}.workspace_thread_id AS scope"),
    "agent_run": (
        "id, session_id, agent_id, owner_id, is_deleted, model_id, state, failure_code, workspace_predecessor_id, workspace_source_ids, workspace_step",
        f"SELECT {RUN_SCOPE} AS scope",
    ),
    "workspace_dispatch": ("thread_id, turn, message, mode, fallback_run_id, coordination, routing, summary, followup", "SELECT {row}.thread_id AS scope"),
    # Agent 配置与新建共享可并发提交，目录变更覆盖尚未建成的共享关系。
    "agent_config": ("id, owner_id, is_deleted, name, description, enabled", f"SELECT {CATALOG_SCOPE} AS scope"),
    "agent_share": ("agent_id, user_id", f"SELECT {OWNER_SCOPE} || {{row}}.user_id AS scope"),
    "model_catalog": ("id, display_name", f"SELECT {CATALOG_SCOPE} AS scope"),
}


def _advance_from(scopes: str) -> str:
    """对本次写入影响的每个作用域只记录一次修订。"""
    return f"""
        INSERT INTO {REVISION_TABLE} (scope, revision)
        SELECT DISTINCT scope, 1 FROM ({scopes}) AS changed
        WHERE scope LIKE '$%' OR EXISTS (
            SELECT 1 FROM yp_workspace_thread AS thread WHERE thread.id = changed.scope AND thread.is_deleted = 0
        )
        ORDER BY scope
        ON CONFLICT (scope) DO UPDATE SET revision = {REVISION_TABLE}.revision + 1
    """


def _install_postgresql() -> None:
    """在 PostgreSQL 写事务结束阶段发布修订，减少与业务行锁的交叉。"""
    setting = "'yp.workspace_revision_scopes'"
    read_scopes = f"COALESCE(NULLIF(current_setting({setting}, true), ''), '{{}}')::text[]"
    advance = _advance_from("SELECT unnest(pending) AS scope")
    op.execute(f"""
        CREATE FUNCTION yp_workspace_revision_flush() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            pending text[] := {read_scopes};
        BEGIN
            IF cardinality(pending) > 0 THEN
                {advance};
                PERFORM set_config({setting}, '', true);
            END IF;
            RETURN NULL;
        END;
        $$
    """)
    for table, (columns, expression) in SOURCES.items():
        name = f"yp_workspace_revision_{table}"
        old_scope = expression.format(row="OLD")
        new_scope = expression.format(row="NEW")
        op.execute(f"""
            CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$
            DECLARE
                pending text[] := {read_scopes};
                affected text[] := '{{}}'::text[];
            BEGIN
                IF TG_OP <> 'INSERT' THEN
                    affected := ARRAY(SELECT scope FROM ({old_scope}) AS previous WHERE scope IS NOT NULL);
                END IF;
                IF TG_OP <> 'DELETE' THEN
                    affected := affected || ARRAY(SELECT scope FROM ({new_scope}) AS current_rows WHERE scope IS NOT NULL);
                END IF;
                IF NOT pending @> affected THEN
                    pending := ARRAY(SELECT DISTINCT unnest(pending || affected));
                    PERFORM set_config({setting}, pending::text, true);
                END IF;
                RETURN NULL;
            END;
            $$
        """)
        op.execute(f"""
            CREATE TRIGGER {name}
            AFTER INSERT OR UPDATE OF {columns} OR DELETE ON yp_{table}
            FOR EACH ROW EXECUTE FUNCTION {name}()
        """)
        op.execute(f"""
            CREATE CONSTRAINT TRIGGER {name}_flush
            AFTER INSERT OR UPDATE OF {columns} OR DELETE ON yp_{table}
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION yp_workspace_revision_flush()
        """)


def _install_sqlite() -> None:
    """在 SQLite 的同一写事务中累计修订。"""
    for table, (columns, expression) in SOURCES.items():
        old_scope = expression.format(row="OLD")
        new_scope = expression.format(row="NEW")
        for action, scopes in (
            ("INSERT", new_scope),
            (f"UPDATE OF {columns}", f"{old_scope} UNION ALL {new_scope}"),
            ("DELETE", old_scope),
        ):
            name = f"yp_workspace_revision_{table}_{action.split()[0].lower()}"
            op.execute(f"""
                CREATE TRIGGER {name} AFTER {action} ON yp_{table} FOR EACH ROW
                BEGIN {_advance_from(scopes)}; END
            """)


def upgrade() -> None:
    """安装快照修订表并在支持的数据库启用写入触发器。"""
    op.create_table(
        REVISION_TABLE,
        sa.Column("scope", sa.String(36), primary_key=True, comment="主对话 ID、用户授权或全局资源目录作用域"),
        sa.Column("revision", sa.BigInteger(), nullable=False, comment="提交后可见的累计修订号"),
        comment="工作区快照修订号",
    )
    dialect = op.get_bind().dialect.name
    if dialect == "postgresql":
        _install_postgresql()
    elif dialect == "sqlite":
        _install_sqlite()
    else:
        return
    op.execute(f"INSERT INTO {REVISION_TABLE} (scope, revision) VALUES ({CATALOG_SCOPE}, {randbits(52) + 1})")


def downgrade() -> None:
    """移除查询加速用的修订数据，保留原有对话与运行。"""
    dialect = op.get_bind().dialect.name
    for table in SOURCES:
        name = f"yp_workspace_revision_{table}"
        if dialect == "postgresql":
            op.execute(f"DROP TRIGGER IF EXISTS {name}_flush ON yp_{table}")
            op.execute(f"DROP TRIGGER {name} ON yp_{table}")
            op.execute(f"DROP FUNCTION {name}()")
        elif dialect == "sqlite":
            for action in ("insert", "update", "delete"):
                op.execute(f"DROP TRIGGER {name}_{action}")
    if dialect == "postgresql":
        op.execute("DROP FUNCTION IF EXISTS yp_workspace_revision_flush()")
    op.drop_table(REVISION_TABLE)
