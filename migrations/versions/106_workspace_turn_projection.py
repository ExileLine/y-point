# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 02:08:15
# @Author  : yangyuexiong
# @File    : 106_workspace_turn_projection.py

"""在来源写入时维护工作区历史轮次与分页索引。"""

import sqlalchemy as sa
from alembic import op

revision = "106"
down_revision = "105"
branch_labels = None
depends_on = None

TABLE = "yp_workspace_turn_projection"
MARKER = "$turns"
SOURCES = {
    "workspace_dispatch": ("thread_id", "turn", "'dispatch'", "NULL", "TRUE", "thread_id, turn"),
    "agent_session": ("workspace_thread_id", "workspace_turn", "'session:' || {row}.id", "{row}.owner_id", "({row}.is_deleted = 0)",
                      "id, workspace_thread_id, workspace_turn, owner_id, is_deleted"),
}


def _insert(table: str, row: str) -> str:
    """投影有效轮次来源，支持同一事务稍后再插入主对话。"""
    thread, turn, key, owner, visible, _ = SOURCES[table]
    return f"""
        INSERT INTO {TABLE} (thread_id, turn, source_id, owner_id, page_visible)
        SELECT {row}.{thread}, {row}.{turn}, {key.format(row=row)}, {owner.format(row=row)}, {visible.format(row=row)}
        WHERE {row}.{thread} IS NOT NULL AND {row}.{turn} IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM yp_workspace_thread WHERE id = {row}.{thread} AND is_deleted <> 0
        )
        ON CONFLICT (thread_id, turn, source_id)
        DO UPDATE SET owner_id = excluded.owner_id, page_visible = excluded.page_visible
    """


def _delete(table: str) -> str:
    """移除被更新或物理删除的旧来源键。"""
    thread, turn, key, _, _, _ = SOURCES[table]
    return f"DELETE FROM {TABLE} WHERE thread_id = OLD.{thread} AND turn = OLD.{turn} AND source_id = {key.format(row='OLD')}"


def _create_triggers(dialect: str) -> None:
    """为来源表安装事务内增量维护，来源之间无需共享计数器。"""
    for table, (_, _, _, _, _, columns) in SOURCES.items():
        name = f"yp_workspace_turn_projection_{table}"
        insert, delete = _insert(table, "NEW"), _delete(table)
        if dialect == "postgresql":
            op.execute(f"""
                CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF TG_OP <> 'INSERT' THEN {delete}; END IF;
                    IF TG_OP <> 'DELETE' THEN {insert}; END IF;
                    RETURN NULL;
                END;
                $$
            """)
            op.execute(f"""
                CREATE TRIGGER {name} AFTER INSERT OR UPDATE OF {columns} OR DELETE ON yp_{table}
                FOR EACH ROW EXECUTE FUNCTION {name}()
            """)
        else:
            for action, statement in (("INSERT", insert), (f"UPDATE OF {columns}", f"{delete}; {insert}"), ("DELETE", delete)):
                op.execute(f"""
                    CREATE TRIGGER {name}_{action.split()[0].lower()} AFTER {action} ON yp_{table}
                    FOR EACH ROW BEGIN {statement}; END
                """)


def upgrade() -> None:
    """回填已有历史键并启用后续来源的增量投影。"""
    op.create_table(
        TABLE,
        sa.Column("thread_id", sa.String(36), primary_key=True, comment="主对话 ID"),
        sa.Column("turn", sa.Integer(), primary_key=True, autoincrement=False, comment="主轮次序号"),
        sa.Column("source_id", sa.String(48), primary_key=True, comment="轮次中派发或子会话的来源键"),
        sa.Column("owner_id", sa.Integer(), comment="子会话所有者 ID，派发由主对话所有者继承"),
        sa.Column("page_visible", sa.Boolean(), nullable=False, comment="本来源是否仍出现在历史页"),
        comment="工作区历史轮次分页投影",
    )
    dialect = op.get_bind().dialect.name
    if dialect not in ("sqlite", "postgresql"):
        return
    if dialect == "postgresql":
        op.execute("LOCK TABLE yp_agent_session, yp_workspace_dispatch IN SHARE ROW EXCLUSIVE MODE")
    _create_triggers(dialect)
    for table, (thread, turn, key, owner, visible, _) in SOURCES.items():
        op.execute(f"""
            INSERT INTO {TABLE} (thread_id, turn, source_id, owner_id, page_visible)
            SELECT source.{thread}, source.{turn}, {key.format(row='source')}, {owner.format(row='source')}, {visible.format(row='source')}
            FROM yp_{table} AS source JOIN yp_workspace_thread AS thread ON thread.id = source.{thread}
            WHERE source.{turn} IS NOT NULL AND thread.is_deleted = 0
        """)
    op.execute(f"INSERT INTO yp_workspace_snapshot_revision (scope, revision) VALUES ('{MARKER}', 1)")


def downgrade() -> None:
    """移除派生索引，历史查询切回来源表。"""
    op.execute(f"DELETE FROM yp_workspace_snapshot_revision WHERE scope = '{MARKER}'")
    dialect = op.get_bind().dialect.name
    for table in SOURCES:
        name = f"yp_workspace_turn_projection_{table}"
        if dialect == "postgresql":
            op.execute(f"DROP TRIGGER {name} ON yp_{table}")
            op.execute(f"DROP FUNCTION {name}()")
        elif dialect == "sqlite":
            for action in ("insert", "update", "delete"):
                op.execute(f"DROP TRIGGER {name}_{action}")
    op.drop_table(TABLE)
