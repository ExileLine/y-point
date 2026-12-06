# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 08:02:01
# @Author  : yangyuexiong
# @File    : 112_workspace_dispatch_projection.py

"""随工作区派发状态写入历史正文投影。"""

import sqlalchemy as sa
from alembic import op

revision = "112"
down_revision = "111"
branch_labels = None
depends_on = None

SOURCE = "yp_workspace_dispatch"
TABLE = "yp_workspace_dispatch_projection"
MARKER = "$dispatch"
COLUMNS = ("mode", "message", "fallback_run_id", "coordination", "routing", "followup", "summary")
NAME = "yp_workspace_project_dispatch"


def _install_triggers(dialect: str) -> None:
    """在发布、状态变更和删除的同一事务中维护对应轮次的正文。"""
    clauses = ", ".join(COLUMNS)
    values = ", ".join(f"NEW.{field}" for field in COLUMNS)
    changes = ", ".join(f"{field} = excluded.{field}" for field in COLUMNS)
    upsert = f"""
        INSERT INTO {TABLE} (thread_id, turn, {clauses})
        VALUES (NEW.thread_id, NEW.turn, {values})
        ON CONFLICT (thread_id, turn) DO UPDATE SET {changes}
    """
    delete = f"DELETE FROM {TABLE} WHERE thread_id = OLD.thread_id AND turn = OLD.turn"
    fields = f"thread_id, turn, {clauses}"
    moved = "OLD.thread_id <> NEW.thread_id OR OLD.turn <> NEW.turn"
    if dialect == "postgresql":
        op.execute(f"""
            CREATE FUNCTION {NAME}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF TG_OP = 'DELETE' THEN {delete}; RETURN NULL; END IF;
                IF TG_OP = 'UPDATE' THEN
                    IF {moved} THEN {delete}; END IF;
                END IF;
                {upsert};
                RETURN NULL;
            END;
            $$
        """)
        op.execute(f"""
            CREATE TRIGGER {NAME} AFTER INSERT OR UPDATE OF {fields} OR DELETE ON {SOURCE}
            FOR EACH ROW EXECUTE FUNCTION {NAME}()
        """)
    else:
        for event, body in (("INSERT", upsert), (f"UPDATE OF {fields}", f"{delete} AND ({moved}); {upsert}"), ("DELETE", delete)):
            suffix = event.split()[0].lower()
            op.execute(f"CREATE TRIGGER {NAME}_{suffix} AFTER {event} ON {SOURCE} FOR EACH ROW BEGIN {body}; END")


def upgrade() -> None:
    """回填存量派发内容，并在支持事务投影的后端启用正文读取。"""
    op.create_table(
        TABLE,
        sa.Column("thread_id", sa.String(36), primary_key=True, comment="主对话 ID"),
        sa.Column("turn", sa.Integer(), primary_key=True, autoincrement=False, comment="主轮次序号"),
        sa.Column("mode", sa.String(24), nullable=False, comment="协同模式"),
        sa.Column("message", sa.Text(), nullable=False, comment="用户原始问题"),
        sa.Column("fallback_run_id", sa.String(36), comment="普通对话使用的独立 Run ID"),
        sa.Column("coordination", sa.String(24), comment="本轮协作状态"),
        sa.Column("routing", sa.JSON(), comment="历史引用、目录和工作流信息"),
        sa.Column("followup", sa.JSON(), comment="成员补证记录"),
        sa.Column("summary", sa.JSON(), comment="综合答复及其来源"),
        comment="工作区历史派发内容投影",
    )
    dialect = op.get_context().dialect.name
    if dialect not in ("postgresql", "sqlite"):
        return
    if dialect == "postgresql":
        op.execute(f"LOCK TABLE {SOURCE} IN SHARE ROW EXCLUSIVE MODE")
    _install_triggers(dialect)
    fields = ", ".join(("thread_id", "turn", *COLUMNS))
    op.execute(f"INSERT INTO {TABLE} ({fields}) SELECT {fields} FROM {SOURCE}")
    op.execute(f"INSERT INTO yp_workspace_snapshot_revision (scope, revision) VALUES ('{MARKER}', 1)")


def downgrade() -> None:
    """切回直接读取派发源表并移除派生正文。"""
    dialect = op.get_context().dialect.name
    op.execute(f"DELETE FROM yp_workspace_snapshot_revision WHERE scope = '{MARKER}'")
    if dialect == "postgresql":
        op.execute(f"DROP TRIGGER {NAME} ON {SOURCE}")
        op.execute(f"DROP FUNCTION {NAME}()")
    elif dialect == "sqlite":
        for event in ("insert", "update", "delete"):
            op.execute(f"DROP TRIGGER {NAME}_{event}")
    op.drop_table(TABLE)
