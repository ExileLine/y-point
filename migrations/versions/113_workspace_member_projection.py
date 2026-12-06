# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 08:13:06
# @Author  : yangyuexiong
# @File    : 113_workspace_member_projection.py

"""随成员运行和会话写入更新历史状态。"""

import sqlalchemy as sa
from alembic import op

revision = "113"
down_revision = "112"
branch_labels = None
depends_on = None

TABLE = "yp_workspace_member_projection"
MARKER = "$members"
COLUMNS = ("id", "session_id", "state", "model_id", "workspace_step", "workspace_predecessor_id", "failure_code")
SOURCES = ("agent_run", "agent_session")


def _project_members(condition: str) -> str:
    """只复制工作区成员状态，复用同一选择条件回填并更新。"""
    columns = ", ".join(COLUMNS)
    values = ", ".join(f"run.{field}" for field in COLUMNS)
    changes = ", ".join(f"{field} = excluded.{field}" for field in COLUMNS[1:])
    return f"""
        INSERT INTO {TABLE} ({columns})
        SELECT {values}
        FROM yp_agent_run AS run JOIN yp_agent_session AS session ON session.id = run.session_id
        WHERE session.workspace_thread_id IS NOT NULL AND session.workspace_turn IS NOT NULL AND ({condition})
        ON CONFLICT (id) DO UPDATE SET {changes}
    """


def _install_triggers(dialect: str) -> None:
    """在来源的同一事务维护成员，跳过心跳、Token 和普通对话写入。"""
    sources = (
        (
            "agent_run",
            ", ".join(COLUMNS),
            "id = OLD.id",
            "OLD.id <> NEW.id OR OLD.session_id IS DISTINCT FROM NEW.session_id",
            "run.id = NEW.id AND NEW.session_id IS NOT NULL",
        ),
        (
            "agent_session",
            "id, workspace_thread_id, workspace_turn",
            "session_id = OLD.id",
            "OLD.id <> NEW.id OR NEW.workspace_thread_id IS NULL OR NEW.workspace_turn IS NULL",
            "run.session_id = NEW.id AND NEW.workspace_thread_id IS NOT NULL AND NEW.workspace_turn IS NOT NULL",
        ),
    )
    for source, fields, old_key, removed, condition in sources:
        name = f"yp_workspace_member_{source}"
        delete = f"DELETE FROM {TABLE} WHERE {old_key}"
        upsert = _project_members(condition)
        if dialect == "postgresql":
            op.execute(f"""
                CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF TG_OP = 'DELETE' THEN {delete}; RETURN NULL; END IF;
                    IF TG_OP = 'UPDATE' THEN
                        IF {removed} THEN {delete}; END IF;
                    END IF;
                    {upsert};
                    RETURN NULL;
                END;
                $$
            """)
            op.execute(f"""
                CREATE TRIGGER {name} AFTER INSERT OR UPDATE OF {fields} OR DELETE ON yp_{source}
                FOR EACH ROW EXECUTE FUNCTION {name}()
            """)
        else:
            for suffix, event, body in (
                ("insert", "INSERT", upsert),
                ("update", f"UPDATE OF {fields}", f"{delete} AND ({removed}); {upsert}"),
                ("delete", "DELETE", delete),
            ):
                op.execute(f"CREATE TRIGGER {name}_{suffix} AFTER {event} ON yp_{source} FOR EACH ROW BEGIN {body}; END")


def upgrade() -> None:
    """回填成员运行并启用按来源事务更新的历史读模型。"""
    op.create_table(
        TABLE,
        sa.Column("id", sa.String(36), primary_key=True, comment="成员运行 ID"),
        sa.Column("session_id", sa.String(36), nullable=False, comment="成员子会话 ID"),
        sa.Column("state", sa.String(32), nullable=False, comment="成员运行状态"),
        sa.Column("model_id", sa.Integer(), comment="运行时模型 ID"),
        sa.Column("workspace_step", sa.Integer(), comment="工作区串行步骤序号"),
        sa.Column("workspace_predecessor_id", sa.String(36), comment="需要成功完成的前序运行 ID"),
        sa.Column("failure_code", sa.String(32), comment="脱敏运行故障类别"),
        comment="工作区历史成员运行投影",
    )
    op.create_index("ix_yp_workspace_member_projection_session", TABLE, ["session_id"])
    dialect = op.get_context().dialect.name
    if dialect not in ("postgresql", "sqlite"):
        return
    if dialect == "postgresql":
        op.execute("LOCK TABLE yp_agent_run, yp_agent_session IN SHARE ROW EXCLUSIVE MODE")
    _install_triggers(dialect)
    op.execute(_project_members("TRUE"))
    op.execute(f"INSERT INTO yp_workspace_snapshot_revision (scope, revision) VALUES ('{MARKER}', 1)")


def downgrade() -> None:
    """移除可重建的成员读模型，恢复从运行源表读取。"""
    op.execute(f"DELETE FROM yp_workspace_snapshot_revision WHERE scope = '{MARKER}'")
    dialect = op.get_context().dialect.name
    for source in SOURCES:
        name = f"yp_workspace_member_{source}"
        if dialect == "postgresql":
            op.execute(f"DROP TRIGGER {name} ON yp_{source}")
            op.execute(f"DROP FUNCTION {name}()")
        elif dialect == "sqlite":
            for suffix in ("insert", "update", "delete"):
                op.execute(f"DROP TRIGGER {name}_{suffix}")
    op.drop_table(TABLE)
