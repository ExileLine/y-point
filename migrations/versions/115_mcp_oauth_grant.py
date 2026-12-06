# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 12:50:33
# @Author  : yangyuexiong
# @File    : 115_mcp_oauth_grant.py

"""增加 MCP 连接的用户授权和一次性授权请求。"""

import sqlalchemy as sa
from alembic import op

revision = "115"
down_revision = "114"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """保存用户授权密文及授权状态。"""
    op.create_table(
        "yp_mcp_oauth_grant",
        sa.Column("id", sa.Integer(), primary_key=True, comment="主键 ID"),
        sa.Column("connection_id", sa.Integer(), nullable=False, comment="资源连接 ID"),
        sa.Column("user_id", sa.Integer(), nullable=False, comment="实际使用凭据的用户 ID"),
        sa.Column("connection_version", sa.Integer(), nullable=False, comment="授权绑定的连接版本"),
        sa.Column("state_hash", sa.String(64), comment="一次性授权状态摘要"),
        sa.Column("pending", sa.Text(), comment="加密的 PKCE 验证码及授权上下文"),
        sa.Column("pending_until", sa.DateTime(), comment="授权请求截止时间"),
        sa.Column("token", sa.Text(), comment="加密的 OAuth 令牌"),
        sa.Column("token_until", sa.DateTime(), comment="访问令牌过期时间"),
        sa.UniqueConstraint("connection_id", "user_id", name="uq_yp_mcp_oauth_grant_user"),
        comment="MCP 用户 OAuth 授权",
    )

    op.create_table(
        "yp_mcp_elicitation",
        sa.Column("id", sa.String(36), primary_key=True, comment="表单 ID"),
        sa.Column("run_id", sa.String(36), nullable=False, comment="发起调用的运行 ID"),
        sa.Column("lease_token", sa.String(36), nullable=False, comment="所属运行租约"),
        sa.Column("tool_name", sa.String(128), nullable=False, comment="发起询问的工具名称"),
        sa.Column("message", sa.String(1024), nullable=False, comment="远端提供的表单提示"),
        sa.Column("schema", sa.JSON(), nullable=False, comment="字段与限制"),
        sa.Column("response", sa.JSON(none_as_null=True), comment="已提交的答复"),
        sa.Column("expires_at", sa.DateTime(), nullable=False, comment="表单截止时间"),
        comment="MCP 在途用户表单",
    )
    op.create_index("ix_yp_mcp_elicitation_run", "yp_mcp_elicitation", ["run_id", "expires_at"])


def downgrade() -> None:
    """删除 OAuth 授权及未完成的握手。"""
    op.drop_table("yp_mcp_elicitation")
    op.drop_table("yp_mcp_oauth_grant")
