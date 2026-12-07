# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 19:13:40
# @Author  : yangyuexiong
# @File    : test_credential_rotation.py

"""验证轮换可退回、可复跑，并保留工具和 MCP 凭据使用关系。"""

import asyncio
import json

import pytest
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import BaseConfig, get_config
from app.models.base import Base, shanghai_now
from app.models.mcp.mcp_connection import McpConnection, McpOAuthGrant
from app.models.models.provider_connection import ProviderConnection
from app.models.runs.run_mcp_resource import RunMcpSessionLease
from app.models.tools.tool import UserToolVersion
from app.services.mcp.mcp_policy import mcp_definition_fingerprint
from app.services.mcp.mcp_sessions import _cipher as cleanup_cipher
from app.services.models.provider_credentials import decrypt_credentials, encrypt_credentials
from ypoint_cli.rotate_credentials import rotate_credentials


def test_credential_rotation_preserves_shared_snapshots_and_is_atomic(tmp_path, monkeypatch):
    """旧密钥兼容、新密钥写入、坏数据整体回滚和退役旧密钥均走实际数据库。"""
    previous_key, primary_key = (Fernet.generate_key().decode() for _ in range(2))
    old, new = Fernet(previous_key.encode()), Fernet(primary_key.encode())
    settings = BaseConfig(
        SQLITE_DATABASE=str(tmp_path / "credentials.db"),
        CREDENTIAL_ENCRYPTION_KEY=primary_key,
        CREDENTIAL_ENCRYPTION_PREVIOUS_KEYS=[previous_key],
    )
    monkeypatch.setattr(get_config(), "CREDENTIAL_ENCRYPTION_KEY", primary_key)
    monkeypatch.setattr(get_config(), "CREDENTIAL_ENCRYPTION_PREVIOUS_KEYS", settings.CREDENTIAL_ENCRYPTION_PREVIOUS_KEYS)
    payload = b'{"api_key":"fixture-token","custom_headers":{}}'
    legacy = old.encrypt(payload).decode()
    cleanup = cleanup_cipher(settings.SECRET_KEY.encode())
    receipt = cleanup.encrypt(json.dumps(dict(url={}, credentials=legacy, session_id="fixture")).encode()).decode()
    definition = dict(input_schema={}, encrypted_credentials=legacy)
    fingerprint = mcp_definition_fingerprint(definition)
    assert decrypt_credentials(legacy) == ("fixture-token", {})
    issued = encrypt_credentials("new-token", {})
    assert b"new-token" in new.decrypt(issued.encode())
    with pytest.raises(InvalidToken):
        old.decrypt(issued.encode())

    async def exercise():
        """生成五种持久化记录，运行预检、原子迁移和主密钥复验。"""
        engine = create_async_engine(settings.database_url)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            async with sessions.begin() as db:
                db.add_all(
                    [
                        ProviderConnection(
                            id=1, name="provider", name_key="provider", kind="ollama", base_url="http://localhost", creator_id=1, encrypted_credentials=legacy
                        ),
                        McpConnection(id=1, owner_id=1, name="mcp", config={}, encrypted_credentials=legacy),
                        UserToolVersion(
                            id=1,
                            tool_id=1,
                            version=2,
                            input_schema={},
                            content_hash="a" * 64,
                            effect="read",
                            requires_approval=False,
                            encrypted_credentials=legacy,
                            read_confirmation=dict(definition_hash=fingerprint),
                        ),
                        McpOAuthGrant(id=1, connection_id=1, user_id=1, connection_version=1, pending=legacy, token=legacy),
                        RunMcpSessionLease(id="lease", run_id="run", encrypted_payload="damaged", expires_at=shanghai_now(), next_attempt_at=shanghai_now()),
                    ]
                )
            with pytest.raises(RuntimeError, match="run_mcp_resource.encrypted_payload"):
                await rotate_credentials(settings, apply=True)
            async with sessions.begin() as db:
                assert (await db.get(ProviderConnection, 1)).encrypted_credentials == legacy
                (await db.get(RunMcpSessionLease, "lease")).encrypted_payload = receipt
            assert sum((await rotate_credentials(settings)).values()) == 6
            async with sessions() as db:
                assert (await db.get(McpConnection, 1)).encrypted_credentials == legacy
            assert sum((await rotate_credentials(settings, apply=True)).values()) == 6
            primary_only = settings.model_copy(update=dict(CREDENTIAL_ENCRYPTION_PREVIOUS_KEYS=[]))
            assert sum((await rotate_credentials(primary_only)).values()) == 0
            async with sessions() as db:
                provider = await db.get(ProviderConnection, 1)
                mcp = await db.get(McpConnection, 1)
                tool = await db.get(UserToolVersion, 1)
                oauth = await db.get(McpOAuthGrant, 1)
                lease = await db.get(RunMcpSessionLease, "lease")
                rotated = provider.encrypted_credentials
                assert mcp.encrypted_credentials == tool.encrypted_credentials == oauth.pending == oauth.token == rotated
                assert new.decrypt(rotated.encode()) == payload
                assert new.extract_timestamp(rotated.encode()) == old.extract_timestamp(legacy.encode())
                assert json.loads(cleanup.decrypt(lease.encrypted_payload.encode()))["credentials"] == rotated
                assert tool.version == 2 and tool.content_hash == "a" * 64
                definition["encrypted_credentials"] = rotated
                assert tool.read_confirmation["definition_hash"] == mcp_definition_fingerprint(definition)
        finally:
            await engine.dispose()

    asyncio.run(exercise())
