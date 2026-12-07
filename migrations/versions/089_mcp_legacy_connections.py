# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 16:13:02
# @Author  : yangyuexiong
# @File    : 089_mcp_legacy_connections.py

"""为历史 MCP Tool 补齐独立连接和固定配置版本。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession
from sqlalchemy.orm import load_only

from app.core.enums import McpTransport, ToolApprovalMode, ToolKind
from app.models.mcp.mcp_connection import AgentMcpTool, McpConnection, McpConnectionShare
from app.models.tools.tool import UserTool, UserToolVersion

revision = "089"
down_revision = "088"
branch_labels = None
depends_on = None


_VERSION_FIELDS = load_only(
    UserToolVersion.tool_id,
    UserToolVersion.version,
    UserToolVersion.mcp_config,
    UserToolVersion.mcp_url,
    UserToolVersion.encrypted_credentials,
    UserToolVersion.share_credentials,
    UserToolVersion.legacy_mcp_binding,
    UserToolVersion.mcp_connection_id,
    UserToolVersion.mcp_connection_version,
)


def _connection_config(version: UserToolVersion) -> dict:
    """优先复用旧快照，早期地址记录沿用 HTTP Bearer 默认语义。"""
    if version.mcp_config:
        return dict(version.mcp_config)
    if not version.mcp_url:
        raise ValueError(f"MCP Tool {version.tool_id} v{version.version} 缺少连接地址")
    return {"transport": McpTransport.STREAMABLE_HTTP, "url": version.mcp_url}


async def _backfill(connection: AsyncConnection) -> None:
    """每个旧 Tool 独立绑定连接，历史版本保留各自的执行定义和密文。"""
    async with AsyncSession(bind=connection, expire_on_commit=False) as db:
        last_id = 0
        legacy = sa.select(UserToolVersion.tool_id).where(UserToolVersion.mcp_connection_id.is_(None))
        while True:
            tools = (await db.scalars(
                sa.select(UserTool)
                .where(UserTool.id > last_id, UserTool.kind == ToolKind.MCP, UserTool.id.in_(legacy))
                .order_by(UserTool.id)
                .limit(100),
            )).all()
            if not tools:
                break
            for tool in tools:
                last_id = tool.id
                versions = (await db.scalars(
                    sa.select(UserToolVersion).options(_VERSION_FIELDS)
                    .where(UserToolVersion.tool_id == tool.id, UserToolVersion.mcp_connection_id.is_(None))
                    .order_by(UserToolVersion.version),
                )).all()
                current = await db.scalar(
                    sa.select(UserToolVersion).options(_VERSION_FIELDS).where(
                        UserToolVersion.tool_id == tool.id,
                        UserToolVersion.version == tool.current_version,
                    ),
                )
                newest = versions[-1]
                name = f"历史工具-{tool.id}"
                suffix = 0
                while await db.scalar(sa.select(McpConnection.id).where(McpConnection.owner_id == tool.owner_id, McpConnection.name == name)):
                    suffix += 1
                    name = f"历史工具-{tool.id}-{suffix}"
                item = McpConnection(
                    owner_id=tool.owner_id,
                    name=name,
                    version=newest.version,
                    config=_connection_config(newest),
                    encrypted_credentials=newest.encrypted_credentials,
                    share_credentials=bool(current and current.share_credentials),
                    approval_mode=ToolApprovalMode.WRITES,
                    credentials_revoked_through=min(tool.credentials_revoked_through or 0, newest.version),
                    is_deleted=tool.is_deleted,
                    status=tool.status,
                )
                db.add(item)
                await db.flush()
                for version in versions:
                    version.legacy_mcp_binding = {
                        "connection_id": item.id,
                        "connection_version": version.mcp_connection_version,
                        "config": version.mcp_config,
                        "initial_generation": item.version,
                        "initial_revoked_through": item.credentials_revoked_through,
                        "initial_deleted": item.is_deleted,
                    }
                    version.mcp_connection_id = item.id
                    version.mcp_connection_version = version.version
                    version.mcp_config = _connection_config(version)
            await db.flush()


async def _restore(connection: AsyncConnection) -> None:
    """恢复历史绑定，防止回退取消已经生效的连接撤权或共享。"""
    async with AsyncSession(bind=connection) as db:
        versions = (await db.scalars(sa.select(UserToolVersion).options(_VERSION_FIELDS).where(UserToolVersion.legacy_mcp_binding.is_not(None)))).all()
        generated = {}
        for version in versions:
            snapshot = version.legacy_mcp_binding
            generated[snapshot["connection_id"]] = snapshot
            version.mcp_connection_id = None
            version.mcp_connection_version = snapshot["connection_version"]
            version.mcp_config = snapshot["config"]
        await db.flush()
        for connection_id, snapshot in generated.items():
            item = await db.get(McpConnection, connection_id)
            if (
                item is None
                or item.version != snapshot["initial_generation"]
                or item.credentials_revoked_through != snapshot["initial_revoked_through"]
                or item.config_revoked_through != 0
                or item.is_deleted != snapshot["initial_deleted"]
                or not item.enabled
            ):
                raise RuntimeError(f"历史迁移连接 #{connection_id} 的策略已变化，不能安全回退，请恢复升级前备份")
            for model in (UserToolVersion, AgentMcpTool, McpConnectionShare):
                column = model.mcp_connection_id if model is UserToolVersion else model.connection_id
                if await db.scalar(sa.select(model.id).where(column == connection_id).limit(1)) is not None:
                    raise RuntimeError(f"历史迁移连接 #{connection_id} 已建立新引用，不能安全回退，请恢复升级前备份")
            await db.delete(item)
        await db.flush()


def _begin_write() -> None:
    """确保在线迁移可用，SQLite 中让清单与列变更随事务一并回滚。"""
    if op.get_context().as_sql:
        raise RuntimeError("历史 MCP 连接回填需要在线数据库")
    if op.get_bind().dialect.name == "sqlite":
        op.execute("UPDATE yp_user_tool_version SET version = version WHERE 1 = 0")


def upgrade() -> None:
    """生成可管理的连接，无需访问远端地址或解密密钥。"""
    _begin_write()
    op.add_column(
        "yp_user_tool_version",
        sa.Column("legacy_mcp_binding", sa.JSON(none_as_null=True), nullable=True, comment="旧 MCP 地址绑定的迁移回退数据"),
    )
    op.run_async(_backfill)


def downgrade() -> None:
    """还原地址绑定，处理完成后移除回退数据列。"""
    _begin_write()
    op.run_async(_restore)
    op.drop_column("yp_user_tool_version", "legacy_mcp_binding")
