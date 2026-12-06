# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 07:57:15
# @Author  : yangyuexiong
# @File    : 110_run_authorization_revision.py

"""在同一事务发布 Tool、Skill 与 MCP 授权代次。"""

import sqlalchemy as sa
from alembic import op

revision = "110"
down_revision = "109"
branch_labels = None
depends_on = None

TABLE = "yp_run_authorization_revision"
ADVANCE = f"UPDATE {TABLE} SET revision = revision + 1 WHERE id = 1"
TRIGGERS = {
    "user_tool": ("INSERT", "UPDATE", "DELETE"),
    "user_tool_version": ("INSERT", "UPDATE", "DELETE"),
    "mcp_connection": ("INSERT", "UPDATE", "DELETE"),
    "mcp_connection_share": ("INSERT", "UPDATE", "DELETE"),
    "skill": ("INSERT", "UPDATE", "DELETE"),
    "skill_version": ("INSERT", "UPDATE", "DELETE"),
    "skill_script": ("INSERT", "UPDATE", "DELETE"),
    # 新 Run 的绑定在首次复核前已经落库。
    "run_tool": ("UPDATE", "DELETE"),
    "run_skill": ("UPDATE", "DELETE"),
}


def _install_triggers(dialect: str) -> None:
    """安装事务触发器，PostgreSQL 在提交时合并同一事务的写入。"""
    if dialect == "postgresql":
        op.execute(f"""
            CREATE FUNCTION yp_run_authorization_advance() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF current_setting('yp.run_authorization_advanced', true) IS DISTINCT FROM '1' THEN
                    {ADVANCE};
                    PERFORM set_config('yp.run_authorization_advanced', '1', true);
                END IF;
                RETURN NULL;
            END;
            $$
        """)
        for table, actions in TRIGGERS.items():
            op.execute(f"""
                CREATE CONSTRAINT TRIGGER yp_authz_{table}
                AFTER {" OR ".join(actions)} ON yp_{table}
                DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION yp_run_authorization_advance()
            """)
        return
    for table, actions in TRIGGERS.items():
        for action in actions:
            name = f"yp_authz_{table}_{action.lower()}"
            body = f"BEGIN {ADVANCE}; END" if dialect == "sqlite" else ADVANCE
            op.execute(f"CREATE TRIGGER {name} AFTER {action} ON yp_{table} FOR EACH ROW {body}")


def upgrade() -> None:
    """创建授权代次并注册会影响运行快照的写入来源。"""
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False, comment="全局代次记录 ID，固定为 1"),
        sa.Column("revision", sa.BigInteger(), nullable=False, comment="已提交的授权变化代次"),
        comment="运行资源授权代次",
    )
    op.execute(f"INSERT INTO {TABLE} (id, revision) VALUES (1, 0)")
    _install_triggers(op.get_context().dialect.name)


def downgrade() -> None:
    """移除触发器及可重建的授权代次。"""
    dialect = op.get_context().dialect.name
    for table, actions in TRIGGERS.items():
        if dialect == "postgresql":
            op.execute(f"DROP TRIGGER yp_authz_{table} ON yp_{table}")
        else:
            for action in actions:
                op.execute(f"DROP TRIGGER yp_authz_{table}_{action.lower()}")
    if dialect == "postgresql":
        op.execute("DROP FUNCTION yp_run_authorization_advance()")
    op.drop_table(TABLE)
