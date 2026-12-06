# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 14:55:15
# @Author  : yangyuexiong
# @File    : 086_align_mcp_run_schema.py

"""同步历史 Run 和 MCP 字段的 PostgreSQL 时间类型及注释。"""

import sqlalchemy as sa
from alembic import op


TIME_COLUMNS = (
    ("yp_agent_run", "mcp_owner_expires_at"),
    ("yp_run_mcp_resource", "expires_at"),
    ("yp_run_mcp_resource", "next_attempt_at"),
    ("yp_run_mcp_resource", "create_time"),
    ("yp_run_mcp_resource", "update_time"),
)
COMMENTS = (
    ("yp_agent_run", "ag_ui_run_id", "首轮 AG-UI 协议运行 ID", "标准 AG-UI 请求指定的首轮协议运行 ID"),
    ("yp_agent_run_event", "details", "版本化公开事件结构数据", "公开事件的版本化结构数据，不含原始工具参数或私有思考"),
    ("yp_agent_run_message", "ag_ui_message_id", "公开 AG-UI 消息 ID", "公开 AG-UI 消息 ID，用于完整历史一致性校验"),
    ("yp_mcp_connection", "encrypted_credentials", "加密的 Bearer 或环境变量凭据", "加密的 HTTP 密钥、敏感 Headers 或 stdio 环境变量"),
    ("yp_run_approval", "ag_ui_run_id", "审批恢复协议运行 ID", "审批恢复请求的新 AG-UI 协议运行 ID"),
    ("yp_run_mcp_resource", "create_time", None, "创建时间"),
    ("yp_run_mcp_resource", "update_time", None, "更新时间"),
    ("yp_run_mcp_resource", "create_timestamp", None, "创建时间戳"),
    ("yp_run_mcp_resource", "update_timestamp", None, "更新时间戳"),
    ("yp_run_mcp_resource", "is_deleted", None, "逻辑删除标识"),
    ("yp_run_mcp_resource", "status", None, "状态(通用字段)"),
)

revision = "086"
down_revision = "085"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """将历史无时区字段按应用原有上海本地时间转换。"""
    dialect = op.get_context().dialect.name
    if dialect == "postgresql":
        for table, column in TIME_COLUMNS:
            op.alter_column(table, column, type_=sa.DateTime(timezone=True), postgresql_using=f"{column} AT TIME ZONE 'Asia/Shanghai'")
        for table, column, _, comment in COMMENTS:
            op.alter_column(table, column, comment=comment)
    if dialect in {"postgresql", "mysql", "mariadb"}:
        op.create_table_comment("yp_run_mcp_resource", "MCP 远端会话回收凭单")


def downgrade() -> None:
    """还原注释和 PostgreSQL 本地时间字段。"""
    dialect = op.get_context().dialect.name
    if dialect == "postgresql":
        for table, column, comment, _ in COMMENTS:
            op.alter_column(table, column, comment=comment)
        for table, column in TIME_COLUMNS:
            op.alter_column(table, column, type_=sa.DateTime(timezone=False), postgresql_using=f"{column} AT TIME ZONE 'Asia/Shanghai'")
    if dialect in {"postgresql", "mysql", "mariadb"}:
        op.drop_table_comment("yp_run_mcp_resource", existing_comment="MCP 远端会话回收凭单")
