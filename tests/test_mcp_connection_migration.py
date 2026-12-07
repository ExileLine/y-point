# -*- coding: utf-8 -*-
# @Time    : 2026-11-19 09:34:17
# @Author  : yangyuexiong
# @File    : test_mcp_connection_migration.py

"""验证 058 的升级、结构一致性、空使用回退和已引用版本保护。"""

import asyncio
import hashlib
import hmac
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from app.core.enums import ToolBlockReason, ToolKind, Visibility
from app.models.mcp.mcp_connection import McpConnection
from app.models.tools.tool import AgentTool, RunTool, UserTool, UserToolVersion
from app.services.mcp.mcp_access import can_borrow_credentials, connection_valid
from app.services.mcp.mcp_auth import assemble_headers
from app.services.models.provider_credentials import encrypt_credentials
from app.services.runs.run_approval_policy import bind_actions


def test_mcp_connection_migration_roundtrip(tmp_path: Path) -> None:
    """隔离 SQLite 完成升级、回退和重升；已引用的连接快照不能被静默丢弃。"""
    path = tmp_path / "migration.db"
    env = {
        **os.environ,
        "DB_BACKEND": "sqlite",
        "SQLITE_DATABASE": str(path),
    }

    def migrate(*args, success=True):
        """运行真实 Alembic，失败时仅报告受控测试输出。"""
        result = subprocess.run([sys.executable, "-m", "alembic", *args], env=env, text=True, capture_output=True, timeout=90)
        assert (result.returncode == 0) == success, result.stdout + result.stderr
        return result

    migrate("upgrade", "head")
    migrate("check")
    migrate("downgrade", "057")
    with sqlite3.connect(path) as db:
        assert db.execute("select count(*) from sqlite_master where name='yp_mcp_connection'").fetchone()[0] == 0
        assert "mcp_config" not in {row[1] for row in db.execute("pragma table_info(yp_user_tool_version)")}
    migrate("upgrade", "head")

    async def add_reference():
        """写入最小执行快照，验证降级不会悄悄丢失传输或固定版本。"""
        engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
        try:
            async with async_sessionmaker(engine).begin() as db:
                db.add(
                    McpConnection(
                        id=1,
                        owner_id=1,
                        name="test",
                        config={
                            "transport": "stdio",
                        },
                    )
                )
                db.add(
                    UserToolVersion(
                        tool_id=1,
                        version=1,
                        content_hash="a" * 64,
                        input_schema={
                            "type": "object",
                        },
                        effect="read",
                        requires_approval=False,
                        mcp_connection_id=1,
                        mcp_connection_version=1,
                        mcp_config={
                            "transport": "stdio",
                        },
                    )
                )
        finally:
            await engine.dispose()

    asyncio.run(add_reference())
    result = migrate("downgrade", "057", success=False)
    assert "已有工具引用 MCP 连接" in result.stderr
    with sqlite3.connect(path) as db:
        assert db.execute("select version_num from alembic_version").fetchone()[0] == "058"
        assert db.execute("select mcp_connection_id from yp_user_tool_version").fetchone()[0] == 1
        assert db.execute("pragma quick_check").fetchone()[0] == "ok"


def test_legacy_mcp_binding_preserves_versions_sharing_and_revocation(tmp_path: Path) -> None:
    """验证地址绑定迁移时保留历史凭据隔离、审批配置和 Agent 固定版本。"""
    path = tmp_path / "legacy.sqlite"
    env = {**os.environ, "DB_BACKEND": "sqlite", "SQLITE_DATABASE": str(path)}

    def migrate(*args):
        """在隔离库执行迁移命令并提供错误上下文。"""
        result = subprocess.run([sys.executable, "-m", "alembic", *args], env=env, text=True, capture_output=True, timeout=90)
        assert result.returncode == 0, result.stdout + result.stderr

    migrate("upgrade", "088")
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    sessions = async_sessionmaker(engine)

    async def seed():
        """创建已有工具、两代密文和固定到第一版的 Agent 关联。"""
        async with sessions.begin() as db:
            db.add(UserTool(
                id=1, owner_id=1, name="legacy_lookup", description="查询", kind=ToolKind.MCP,
                visibility=Visibility.PUBLIC, current_version=2, credentials_revoked_through=1,
            ))
            db.add(AgentTool(agent_id=2, tool_id=1, tool_version=1))
            db.add(RunTool(run_id="legacy-approval-run", tool_id=1, tool_version=2, content_hash="2" * 64))
            for version in (1, 2):
                await db.execute(insert(UserToolVersion.__table__).values(
                    tool_id=1, version=version, content_hash=str(version) * 64,
                    input_schema={"type": "object"}, effect="read", requires_approval=False, verified=True,
                    mcp_url=f"https://example.com/mcp/{version}", mcp_tool_name="lookup",
                    encrypted_credentials=encrypt_credentials(f"test-key-{version}", {}),
                    share_credentials=version == 2,
                ))
        await engine.dispose()

    async def verify():
        """检查凭据仍为版本固定的密文，旧版撤权及公开借用约束仍生效。"""
        async with sessions.begin() as db:
            old, new = (await db.scalars(select(UserToolVersion).order_by(UserToolVersion.version))).all()
            assert old.mcp_connection_id == new.mcp_connection_id
            connection = await db.get(McpConnection, old.mcp_connection_id)
            tool = await db.get(UserTool, 1)
            assert connection.version == 2 and connection.share_credentials
            assert connection_valid(old, connection, owner_id=1) == ToolBlockReason.CREDENTIALS_REVOKED
            assert connection_valid(new, connection, owner_id=1) is None
            assert await can_borrow_credentials(db, tool, new, 2)
            assert (await db.scalar(select(AgentTool))).tool_version == 1
            for item in (old, new):
                assert item.content_hash == str(item.version) * 64
                assert item.mcp_connection_version == item.version
                assert item.mcp_config["url"].endswith(f"/{item.version}")
                assert assemble_headers(item.mcp_config, item.encrypted_credentials) == {"authorization": f"Bearer test-key-{item.version}"}
            action = {
                "name": "user_tool_1_legacy_lookup",
                "arguments_hash": "a" * 64,
            }
            saved = {
                **action,
                "tool_id": 1,
                "tool_version": 2,
                "content_hash": "2" * 64,
                "connection_id": None,
                "remote_name": "lookup",
                "remote_scope": hashlib.sha256(json.dumps("https://example.com/mcp/2").encode()).hexdigest(),
            }
            key = b"test-signing-key"
            identity = json.dumps(["legacy-approval-run", "checkpoint", 0, saved], sort_keys=True)
            saved["action_id"] = hmac.new(key, identity.encode(), hashlib.sha256).hexdigest()
            assert await bind_actions(db, "legacy-approval-run", "checkpoint", [action], signing_key=key, saved_actions=[saved]) == [saved]
            current = await bind_actions(db, "legacy-approval-run", "checkpoint", [action], signing_key=key)
            assert current[0]["connection_id"] == connection.id
            assert current[0]["action_id"] != saved["action_id"]
        await engine.dispose()

    asyncio.run(seed())
    migrate("upgrade", "head")
    migrate("check")
    asyncio.run(verify())
    migrate("downgrade", "088")
    with sqlite3.connect(path) as db:
        assert db.execute("select count(*) from yp_mcp_connection").fetchone()[0] == 0
        assert db.execute("select count(*) from yp_user_tool_version where mcp_connection_id is not null").fetchone()[0] == 0
    migrate("upgrade", "head")
    asyncio.run(verify())
