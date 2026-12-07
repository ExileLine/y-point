# -*- coding: utf-8 -*-
# @Time    : 2026-11-19 09:20:41
# @Author  : yangyuexiong
# @File    : test_mcp_connections.py

"""验证共享连接的固定版本、凭据撤销、权限与实际 stdio 调用。"""

import asyncio
import json
from pathlib import Path
import socket
import sys
from threading import Event, get_ident
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_config
from app.core.custom_exception import CustomException
from app.core.middleware import _mask_fields
from app.core.security import get_current_admin
from app.db.session import get_db_session
from app.main import app
from app.models.identity.admin import Admin
from app.models.base import Base
from app.models.mcp.mcp_connection import McpConnection
from app.models.tools.tool import UserTool, UserToolVersion, RunTool
from app.services.mcp import mcp_stdio, mcp_tools
from app.services.mcp.mcp_connections import connection_config
from app.services.mcp.mcp_policy import tool_callability
from app.services.models.provider_credentials import decrypt_credentials, encrypt_credentials
from app.services.runs.run_manager import create_run
from app.services.tools.user_tools import load_run_tools
from tests.mcp_helpers import http_snapshot

PROFILE = {
    "image": "sha256:" + "a" * 64,
    "command": ["python", "/app/server.py"],
    "env_keys": ["API_KEY"],
}
SCHEMA = {
    "type": "object",
    "properties": {
        "value": {
            "type": "string",
        },
    },
    "required": ["value"],
}
SERVER = Path(__file__).parent / "fixtures" / "mcp_stdio_server.py"


@pytest.mark.parametrize("matches", [True, False])
def test_discovery_checks_oauth_resource_without_forwarding_credentials(monkeypatch, matches):
    """使用正式 SDK 处理 401，并验证元数据请求独立解析且不携带连接认证。"""
    endpoint = "https://mcp.example.com/mcp"
    metadata = "https://auth.example.com/resource"
    requests = []
    resolved = []

    async def resolve(url):
        """记录需经过出站策略的地址，用本地传输替换实际网络。"""
        resolved.append(url)
        return "1.1.1.1"

    async def handle(request):
        """返回初始化挑战、绑定声明及真实失败时的回退响应。"""
        requests.append(request)
        assert request.url.host == "1.1.1.1"
        if request.method == "POST":
            assert json.loads(request.content)["method"] == "initialize"
            assert request.headers["Authorization"] == "Bearer test-secret"
            return httpx.Response(401, headers={"WWW-Authenticate": f'Bearer resource_metadata="{metadata}"'})
        assert "Authorization" not in request.headers
        assert "X-Private" not in request.headers
        if request.headers["Host"] == "auth.example.com":
            return httpx.Response(200, json={
                "resource": endpoint if matches else "https://unrelated.example.com/mcp",
                "authorization_servers": ["https://auth.example.com"],
            })
        return httpx.Response(404)

    monkeypatch.setattr(mcp_tools, "validate_mcp_url", resolve)
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kwargs: httpx.MockTransport(handle))
    config = {**http_snapshot(endpoint), "auth_type": "bearer", "headers": {"X-Private": "private"}}
    exc_type = mcp_tools.McpOAuthRequired if matches else ExceptionGroup
    with pytest.raises(exc_type):
        asyncio.run(mcp_tools.discover_mcp_tools(config, encrypt_credentials("test-secret", {})))
    assert [request.method for request in requests].count("POST") == 1
    assert resolved[:2] == [endpoint, metadata]
    assert resolved[2:] == ([] if matches else [
        "https://mcp.example.com/.well-known/oauth-protected-resource/mcp",
        "https://mcp.example.com/.well-known/oauth-protected-resource",
    ])


@pytest.mark.parametrize("mode", ["bearer", "api_key", "none"])
def test_admin_can_register_and_use_private_mcp_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    """管理员可保存并使用带静态凭据的 HTTP 连接，公网或未登记地址仍受校验。"""
    from app.core.enums import UserRole
    from tests.test_m51_governance import _database, _http_platform
    from tests.test_mcp_run_sessions import http_server

    monkeypatch.setattr(get_config(), "MCP_PRIVATE_ENDPOINTS", {})
    real_resolve = socket.getaddrinfo
    resolved_ip = "127.0.0.1"
    secret_value = "isolated-mcp-credential"
    credentials = {
        "auth_type": mode,
        "sensitive_headers": {
            "X-Private": secret_value,
        },
    }
    expected_headers = {
        b"x-private": secret_value.encode(),
    }
    if mode == "bearer":
        credentials["bearer_token"] = secret_value
        expected_headers[b"authorization"] = f"Bearer {secret_value}".encode()
    elif mode == "api_key":
        credentials["api_key"] = secret_value
        expected_headers[b"x-api-key"] = secret_value.encode()

    def resolve(host, port, *args, **kwargs):
        """测试域名才使用可切换地址，底层 HTTP 连接仍走真实回环。"""
        if host == "mcp.internal.test":
            host = resolved_ip
        return real_resolve(host, port, *args, **kwargs)

    async def exercise():
        """真实 HTTP 认证和 MCP 协议验证数据库中的固定连接配置。"""
        nonlocal resolved_ip
        monkeypatch.setattr(socket, "getaddrinfo", resolve)
        async with (
            _database(tmp_path) as sessions,
            _http_platform(sessions) as (client, headers),
            http_server(monkeypatch, verify_endpoint=True, expected_headers=expected_headers) as server,
        ):
            url, requests, _, _ = server
            admin, member = headers
            async with sessions.begin() as db:
                (await db.get(Admin, 1)).role = UserRole.ADMIN
            payload = {
                "name": "local-mcp",
                "transport": "streamable_http",
                "url": url.replace("127.0.0.1", "mcp.internal.test"),
                **credentials,
            }
            base = "/api/v1/mcp-connections"
            denied = await client.post(base, headers=member, json=payload)
            assert denied.status_code == 400 and "内网端点须由管理员批准" in denied.text
            injected = await client.post(base, headers=member, json={**payload, "registered_ips": ["127.0.0.1"]})
            assert injected.status_code == 400 and not requests
            public = await client.post(base, headers=admin, json={**payload, "url": "http://1.1.1.1/mcp"})
            assert public.status_code == 400 and "必须使用 HTTPS" in public.text
            oauth = await client.post(base, headers=admin, json={**payload, "auth_type": "oauth"})
            assert oauth.status_code == 400 and "OAuth 连接需要" in oauth.text
            created = await client.post(base, headers=admin, json=payload)
            assert created.status_code == 201, created.text
            connection_id = created.json()["data"]["id"]
            endpoint = f"{base}/{connection_id}"
            assert "registered_ips" not in created.json()["data"] and secret_value not in created.text
            discover = await client.post(endpoint + "/discover", headers=admin)
            assert discover.status_code == 200 and discover.json()["data"][0]["name"] == "inspect", discover.text
            published = await client.post("/api/v1/tools", headers=admin, json={
                "name": "inspect_local", "description": "检查已登记的本机服务", "kind": "mcp", "mcp_connection_id": connection_id, "mcp_tool_name": "inspect",
            })
            assert published.status_code == 201, published.text
            async with sessions() as db:
                version = await db.scalar(select(UserToolVersion).where(UserToolVersion.tool_id == published.json()["data"]["id"]))
                assert version.mcp_config["registered_ips"] == ["127.0.0.1"]
                output = await mcp_tools.invoke_mcp_tool(
                    version.mcp_config,
                    version.mcp_tool_name,
                    {"value": f"stored:{secret_value}"},
                    version.encrypted_credentials,
                    5,
                    version.input_schema,
                    expected_read_only=True,
                )
                assert "stored" in output and "已脱敏" in output and secret_value not in output
            sent = len(requests)
            with monkeypatch.context() as settings:
                # 即使旧连接已登记回环，当前优先规则包含公网地址时也不得发送凭据。
                settings.setattr(get_config(), "MCP_PRIVATE_ENDPOINTS", {payload["url"]: ["127.0.0.1", "1.1.1.1"]})
                denied = await client.post(endpoint + "/discover", headers=admin)
                assert denied.status_code == 409 and "必须使用 HTTPS" in denied.text and len(requests) == sent
            resolved_ip = "127.0.0.2"
            denied = await client.post(endpoint + "/discover", headers=admin)
            assert denied.status_code == 409 and "登记不一致" in denied.text and len(requests) == sent
            update_payload = {key: val for key, val in payload.items() if key not in {"bearer_token", "api_key", "sensitive_headers"}}
            updated = await client.put(endpoint, headers=admin, json={**update_payload, "expected_version": 1})
            assert updated.status_code == 200 and updated.json()["data"]["config_revoked_through"] == 1, updated.text
            async with sessions() as db:
                assert (await db.get(McpConnection, connection_id)).config["registered_ips"] == ["127.0.0.2"]
            denied = await client.post(base, headers=admin, json={**payload, "url": "http://169.254.0.1/mcp"})
            assert denied.status_code == 400 and "禁止访问" in denied.text

    asyncio.run(exercise())


def test_http_connection_dns_runs_once_before_version_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """模拟慢 DNS 和并发更新，验证每次发布只解析一次并重新核对版本。"""

    async def exercise() -> None:
        """在 DNS 线程等待时提交另一项 DB 更新，并验证旧版本发布被拒绝。"""
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'dns.db'}")
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        loop = asyncio.get_running_loop()
        loop_thread = get_ident()
        entered = asyncio.Event()
        release = Event()
        release.set()
        calls = []

        def resolve(host, port, *, type):
            """记录 DNS 调用线程，并模拟一个可以由测试释放的慢查询。"""
            calls.append((host, port, get_ident()))
            loop.call_soon_threadsafe(entered.set)
            if not release.wait(3):
                raise OSError("DNS 测试未收到释放信号")
            return [(socket.AF_INET, type, 6, "", ("1.1.1.1", port))]

        async def session_override():
            """为 HTTP 请求提供隔离业务会话。"""
            async with sessions() as db:
                yield db

        monkeypatch.setattr(socket, "getaddrinfo", resolve)
        app.dependency_overrides[get_current_admin] = lambda: Admin(id=1, username="dns-owner", password="unused")
        app.dependency_overrides[get_db_session] = session_override
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                draft = {
                    "name": "dns-probe",
                    "transport": "streamable_http",
                    "url": "https://mcp.example.com:8443/mcp",
                    "bearer_token": "test-secret",
                }
                created = await client.post("/api/v1/mcp-connections", json=draft)
                assert created.status_code == 201, created.text
                assert created.json()["data"]["stateful"] is True
                connection_id = created.json()["data"]["id"]
                endpoint = f"/api/v1/mcp-connections/{connection_id}"
                changed = await client.put(endpoint, json={**draft, "expected_version": 1})
                assert changed.status_code == 200, changed.text
                assert len(calls) == 2
                entered.clear()
                release.clear()
                pending = asyncio.create_task(client.put(endpoint, json={**draft, "expected_version": 2}))
                try:
                    await asyncio.wait_for(entered.wait(), 2)
                    async with sessions.begin() as db:
                        await db.execute(update(McpConnection).where(McpConnection.id == connection_id).values(version=3))
                finally:
                    release.set()
                stale = await pending
                assert stale.status_code == 409, stale.text
                assert len(calls) == 3
                stateless = await client.put(endpoint, json={**draft, "expected_version": 3, "stateful": False})
                assert stateless.status_code == 200 and stateless.json()["data"]["stateful"] is False
                renamed = await client.put(endpoint, json={**draft, "expected_version": 4, "name": "stateless"})
                assert renamed.status_code == 200 and renamed.json()["data"]["stateful"] is False
                stateful = await client.put(endpoint, json={**draft, "expected_version": 5, "stateful": True})
                assert stateful.status_code == 200 and stateful.json()["data"]["stateful"] is True
                assert stateful.json()["data"]["config_revoked_through"] == 5
                assert len(calls) == 6 and all((host, port) == ("mcp.example.com", 8443) and tid != loop_thread for host, port, tid in calls)
        finally:
            app.dependency_overrides.pop(get_current_admin, None)
            app.dependency_overrides.pop(get_db_session, None)
            await engine.dispose()

    asyncio.run(exercise())


@pytest.mark.parametrize("transport,scheme", [("streamable_http", "https"), ("stdio", None)])
def test_shared_connection_api_and_revocation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, transport: str, scheme: str | None) -> None:
    """两个工具复用连接；普通更新固定旧版，权限和凭据收紧影响已有运行。"""
    monkeypatch.setattr(
        get_config(),
        "MCP_STDIO_PROFILES",
        {
            "test": PROFILE,
        },
    )
    monkeypatch.setattr("app.services.mcp.mcp_connections.validate_mcp_url", AsyncMock(return_value="1.1.1.1"))
    received = []

    async def discover(target, secret):
        """记录实际发现的固定配置，凭据必须以密文传递。"""
        received.append((target, secret))
        return [
            {
                "name": name,
                "input_schema": SCHEMA,
                "read_only": True,
            }
            for name in ("echo", "lookup")
        ]

    monkeypatch.setattr("app.api.v1.tools.discover_mcp_tools", discover)
    monkeypatch.setattr("app.api.v1.mcp_connections.discover_mcp_tools", discover)

    async def exercise():
        """通过应用接口与隔离数据库执行连接创建、发布和撤销。"""
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'connections.db'}")
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        actor = Admin(id=1, username="connection-owner", password="unused", role="user")

        async def session_override():
            """为 HTTP 请求提供隔离业务会话。"""
            async with sessions() as db:
                yield db

        app.dependency_overrides[get_current_admin] = lambda: actor
        app.dependency_overrides[get_db_session] = session_override
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            async with sessions.begin() as db:
                db.add(actor)
                db.add(Admin(id=2, username="connection-other", password="unused", role="user"))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                draft = {
                    "name": "shared",
                    "transport": transport,
                    "share_credentials": True,
                }
                draft.update(
                    {
                        "url": f"{scheme}://mcp.example.com:8080/mcp",
                        "bearer_token": "private-first",
                    }
                    if transport == "streamable_http"
                    else {
                        "stdio_profile": "test",
                        "env": {
                            "API_KEY": "private-first",
                        },
                    }
                )
                response = await client.post("/api/v1/mcp-connections", json=draft)
                assert response.status_code == 201, response.text
                connection_id = response.json()["data"]["id"]
                assert "private-first" not in response.text
                assert (await client.post("/api/v1/mcp-connections", json=draft)).status_code == 409
                assert (await client.get("/api/v1/tools/catalog")).json()["data"]["user_tools"] == []
                tool_ids = []
                for name in ("echo", "lookup"):
                    response = await client.post(
                        "/api/v1/tools",
                        json={
                            "name": name,
                            "description": "读取",
                            "kind": "mcp",
                            "visibility": "public",
                            "mcp_connection_id": connection_id,
                            "mcp_tool_name": name,
                        },
                    )
                    assert response.status_code == 201, response.text
                    assert response.json()["data"]["mcp_connection_version"] == 1
                    tool_ids.append(response.json()["data"]["id"])
                catalog = (await client.get("/api/v1/tools/catalog")).json()["data"]["user_tools"]
                assert {item["id"] for item in catalog} == set(tool_ids)
                assert {item["name"] for item in catalog} == {"echo", "lookup"}
                assert len(received) == 2 and all(target["transport"] == transport for target, _ in received)
                token, env = decrypt_credentials(received[0][1])
                assert (token if transport == "streamable_http" else env["API_KEY"]) == "private-first"
                assert (await client.post(f"/api/v1/mcp-connections/{connection_id}/discover")).status_code == 200
                public = (await client.get(f"/api/v1/tools/{tool_ids[0]}")).json()["data"]
                assert public["mcp_connection_id"] == connection_id
                app.dependency_overrides[get_current_admin] = lambda: Admin(id=2, username="connection-other", password="unused")
                assert (await client.get("/api/v1/mcp-connections")).json()["data"] == []
                assert (await client.post(f"/api/v1/mcp-connections/{connection_id}/discover")).status_code == 404
                assert (
                    await client.put(
                        f"/api/v1/mcp-connections/{connection_id}",
                        json={
                            **draft,
                            "expected_version": 1,
                        },
                    )
                ).status_code == 404
                hidden = (await client.get(f"/api/v1/tools/{tool_ids[0]}")).json()["data"]
                assert "mcp_connection_id" not in hidden and "mcp_url" not in hidden
                assert (
                    await client.post(
                        "/api/v1/tools",
                        json={
                            "name": "stolen",
                            "description": "跨用户",
                            "kind": "mcp",
                            "mcp_connection_id": connection_id,
                            "mcp_tool_name": "echo",
                        },
                    )
                ).status_code == 404
                app.dependency_overrides[get_current_admin] = lambda: actor
                # 不提交新凭据，普通更新不能改动已发布 Tool 的连接快照。
                edited = {key: value for key, value in draft.items() if key not in ("bearer_token", "env")}
                if transport == "streamable_http":
                    edited["url"] = "https://next.example.com/mcp"
                else:
                    edited["args"] = ["--new"]
                response = await client.put(
                    f"/api/v1/mcp-connections/{connection_id}",
                    json={
                        **edited,
                        "expected_version": 1,
                    },
                )
                assert response.status_code == 200, response.text
                assert response.json()["data"]["version"] == 2
                assert (
                    await client.put(
                        f"/api/v1/mcp-connections/{connection_id}",
                        json={
                            **edited,
                            "expected_version": 1,
                        },
                    )
                ).status_code == 409
                async with sessions() as db:
                    old = await db.scalar(select(UserToolVersion).where(UserToolVersion.tool_id == tool_ids[0]))
                    assert old.mcp_connection_version == 1
                    assert old.mcp_config.get("url") == draft.get("url")
                    assert old.mcp_config.get("user_args", []) == []
                    assert old.encrypted_credentials and "private-first" not in old.encrypted_credentials
                # 显式发布工具采用连接 v2，仍不影响旧版 Agent 绑定。
                response = await client.put(
                    f"/api/v1/tools/{tool_ids[0]}",
                    json={
                        "expected_version": 1,
                        "mcp_connection_id": connection_id,
                    },
                )
                assert response.status_code == 200, response.text
                assert response.json()["data"]["mcp_connection_version"] == 2
                async with sessions.begin() as db:
                    run = await create_run(db, actor.id, input_text="执行")
                    version = await db.scalar(select(UserToolVersion).where(UserToolVersion.tool_id == tool_ids[0], UserToolVersion.version == 1))
                    db.add(RunTool(run_id=run.id, tool_id=tool_ids[0], tool_version=1, content_hash=version.content_hash))
                    run_id = run.id
                # 撤销共享只阻止其他人使用，不阻止所有者。
                response = await client.put(
                    f"/api/v1/mcp-connections/{connection_id}",
                    json={
                        **edited,
                        "share_credentials": False,
                        "expected_version": 2,
                    },
                )
                assert response.status_code == 200, response.text
                async with sessions() as db:
                    tool = await db.get(UserTool, tool_ids[0])
                    version = await db.scalar(select(UserToolVersion).where(UserToolVersion.tool_id == tool.id, UserToolVersion.version == 1))
                    assert (await tool_callability(db, tool, version, 1))["status"] != "blocked"
                    assert (await tool_callability(db, tool, version, 2))["status"] == "blocked"
                # 轮换凭据撤销旧快照并取消已排队运行。
                rotated = (
                    {
                        "bearer_token": "private-second",
                    }
                    if transport == "streamable_http"
                    else {
                        "env": {
                            "API_KEY": "private-second",
                        },
                    }
                )
                response = await client.put(
                    f"/api/v1/mcp-connections/{connection_id}",
                    json={
                        **edited,
                        **rotated,
                        "expected_version": 3,
                    },
                )
                assert response.status_code == 200, response.text
                assert "private-second" not in response.text
                async with sessions() as db:
                    with pytest.raises(CustomException):
                        await load_run_tools(db, run_id, 1)
                    from app.models.runs.agent_run import AgentRun

                    assert (await db.get(AgentRun, run_id)).state == "cancelled"
                # 保存新 Tool 版本后恢复授权，禁用和删除仍会阻止执行。
                response = await client.put(
                    f"/api/v1/tools/{tool_ids[0]}",
                    json={
                        "expected_version": 2,
                        "mcp_connection_id": connection_id,
                    },
                )
                assert response.status_code == 200, response.text
                response = await client.put(
                    f"/api/v1/mcp-connections/{connection_id}",
                    json={
                        **edited,
                        "enabled": False,
                        "expected_version": 4,
                    },
                )
                assert response.status_code == 200, response.text
                assert (await client.post(f"/api/v1/mcp-connections/{connection_id}/discover")).status_code == 409
                assert (await client.delete(f"/api/v1/mcp-connections/{connection_id}")).status_code == 200
                assert (await client.get("/api/v1/mcp-connections")).json()["data"] == []
        finally:
            app.dependency_overrides.clear()
            await engine.dispose()

    asyncio.run(exercise())


@pytest.mark.parametrize("mode", ["normal", "malformed", "large_output", "large_logs", "nonzero", "stall", "cancel"])
def test_stdio_sdk_transport_and_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    """实际 SDK 与子进程交互，验证协议、错误边界、超时及取消清理。"""
    monkeypatch.setattr(
        get_config(),
        "MCP_STDIO_PROFILES",
        {
            "test": PROFILE,
        },
    )
    monkeypatch.setattr(get_config(), "MCP_RESPONSE_MAX_BYTES", 4096)
    monkeypatch.setattr(get_config(), "MCP_DISCOVERY_TIMEOUT_SECONDS", 1)
    monkeypatch.setattr(get_config(), "SCRIPT_SANDBOX_STORAGE_DIR", str(tmp_path))
    processes, commands, removed = [], [], []

    async def spawn(command, limit):
        """用受控程序替代 Docker 客户端，真实建立协议管道。"""
        commands.append(command)
        assert command[0:2] == ["docker", "run"]
        assert "--network=none" in command and "--pull=never" in command and "--read-only" in command
        assert not any("private-key" in part for part in command)
        env_path = Path(command[command.index("--env-file") + 1])
        assert env_path.read_text() == "API_KEY=private-key\n"
        assert env_path.stat().st_mode & 0o777 == 0o600
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(SERVER),
            "stall" if mode == "cancel" else mode,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=limit + 1,
        )
        processes.append(process)
        return process

    async def remove(name):
        """记录回收操作，不访问真实 Docker。"""
        removed.append(name)

    monkeypatch.setattr(mcp_stdio, "_spawn_stdio", spawn)
    monkeypatch.setattr(mcp_stdio, "_remove_container", remove)

    async def exercise():
        """通过生产发现和调用接口验证换行分帧及响应处理。"""
        config = connection_config(
            {
                "transport": "stdio",
                "stdio_profile": "test",
            }
        )
        secret = encrypt_credentials(
            None,
            {
                "API_KEY": "private-key",
            },
        )
        if mode == "normal":
            found = await mcp_tools.discover_mcp_tools(config, secret)
            assert [tool["name"] for tool in found] == ["echo", "lookup"]
            result = await mcp_tools.invoke_mcp_tool(
                config,
                "echo",
                {
                    "value": "中文内容",
                },
                secret,
                3,
                SCHEMA,
                expected_read_only=True,
            )
            assert "中文内容" in result
            from app.services.tools.tool_arguments import MCPReadToolError

            with pytest.raises(MCPReadToolError):
                await mcp_tools.invoke_mcp_tool(
                    config,
                    "echo",
                    {
                        "value": "error",
                    },
                    secret,
                    3,
                    SCHEMA,
                    expected_read_only=True,
                )
        elif mode == "cancel":
            task = asyncio.create_task(mcp_tools.discover_mcp_tools(config, secret))
            while not processes and not task.done():
                await asyncio.sleep(0)
            if not processes:
                await task
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            with pytest.raises(Exception) as caught:
                await mcp_tools.discover_mcp_tools(config, secret)
            assert "private-secret" not in str(caught.value)
            assert removed, repr(caught.value)
        assert commands and processes, "场景必须实际启动子进程，不能被配置错误提前阻断"
        assert len(removed) == len(commands) and all(process.returncode is not None for process in processes)
        assert not list(tmp_path.glob("mcp-*"))

    asyncio.run(exercise())


def test_stdio_configuration_and_redaction(monkeypatch: pytest.MonkeyPatch) -> None:
    """拒绝未授权镜像与环境变量，并把凭据整体从请求日志中抹除。"""
    monkeypatch.setattr(
        get_config(),
        "MCP_STDIO_PROFILES",
        {
            "test": PROFILE,
        },
    )
    for fields in [
        {
            "transport": "stdio",
            "stdio_profile": "unknown",
        },
        {
            "transport": "stdio",
            "stdio_profile": "test",
            "env": {
                "LD_PRELOAD": "evil",
            },
        },
        {
            "transport": "stdio",
            "stdio_profile": "test",
            "env": {
                "API_KEY": "x\ny",
            },
        },
        {
            "transport": "stdio",
            "stdio_profile": "test",
            "url": "https://example.com",
        },
        {
            "transport": "streamable_http",
            "url": "https://example.com",
            "stdio_profile": "test",
        },
    ]:
        with pytest.raises(ValueError):
            connection_config(fields)
    monkeypatch.setattr(
        get_config(),
        "MCP_STDIO_PROFILES",
        {
            "test": {
                **PROFILE,
                "image": "mutable:latest",
            },
        },
    )
    with pytest.raises(ValueError):
        connection_config(
            {
                "transport": "stdio",
                "stdio_profile": "test",
            }
        )
    masked = _mask_fields(
        {
            "env": {
                "API_KEY": "private-key",
            },
            "bearer_token": "private-token",
        },
        set(),
    )
    assert "private-" not in json.dumps(masked)


@pytest.mark.parametrize("transport", ["streamable_http", "stdio"])
def test_worker_uses_pinned_connection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, transport: str) -> None:
    """实际 DeepAgents 图经 Worker 读取固定连接配置，保留审批和调用审计。"""
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage
    from app.services.runs.run_executor import execute_text_run
    from app.services.tools.worker_tools import make_worker_tool_resolver
    from app.models.tools.tool import ToolInvocation

    observed = []
    config = (
        {
            "transport": transport,
            "url": "https://fixed.example.com/mcp",
        }
        if transport == "streamable_http"
        else {
            "transport": transport,
            "stdio_profile": "test",
            "image": PROFILE["image"],
            "command": PROFILE["command"],
            "args": [],
            "env_keys": ["API_KEY"],
        }
    )

    async def invoke(target, name, arguments, secret, timeout, schema, **kwargs):
        """核对传输配置和远端名，不能在运行时跟随连接的普通更新。"""
        observed.append(target)
        assert (
            target == config
            and name == "echo"
            and arguments
            == {
                "value": "真实工具链",
            }
        )
        return "工具执行成功"

    monkeypatch.setattr("app.services.mcp.mcp_tool_provider.invoke_mcp_tool", invoke)

    class Model(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            """绑定真正注册的用户 Tool，模型标识与显示名称分别使用。"""
            registered = next(tool for tool in tools if tool.name == "user_tool_3_reader")
            assert "资料读取 Reader" in registered.description
            return self

    async def exercise():
        """在隔离数据库与检查点中运行完整模型、工具及完成事务。"""
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'worker.db'}")
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            async with sessions.begin() as db:
                db.add_all(
                    [
                        Admin(id=1, username="owner", password="unused"),
                        McpConnection(
                            id=1,
                            owner_id=1,
                            name="shared",
                            version=2,
                            config={
                                **config,
                                "url": "https://new.example.com/mcp",
                            },
                        ),
                        UserTool(
                            id=3,
                            owner_id=1,
                            name="reader",
                            display_name="资料读取 Reader",
                            description="读取",
                            kind="mcp",
                            visibility="private",
                            enabled=True,
                        ),
                        UserToolVersion(
                            tool_id=3,
                            version=1,
                            content_hash="a" * 64,
                            input_schema=SCHEMA,
                            effect="read",
                            recovery_policy="safe",
                            requires_approval=False,
                            verified=True,
                            mcp_connection_id=1,
                            mcp_connection_version=1,
                            mcp_config=config,
                            mcp_tool_name="echo",
                        ),
                    ]
                )
                run = await create_run(db, 1, input_text="读取资料")
                db.add(RunTool(run_id=run.id, tool_id=3, tool_version=1, content_hash="a" * 64, requires_approval=False))
            model = Model(
                responses=[
                    AIMessage(
                        content="",
                        tool_calls=[
                            {
                                "name": "user_tool_3_reader",
                                "args": {
                                    "value": "真实工具链",
                                },
                                "id": "echo-call",
                            }
                        ],
                    ),
                    AIMessage(content="已完成读取"),
                ]
            )
            result = await execute_text_run(
                sessions,
                run.id,
                model,
                tmp_path / "checkpoints.db",
                resolve_tools=make_worker_tool_resolver(sessions),
                lease_seconds=10,
                poll_seconds=0.05,
            )
            assert result.state == "completed", result.failure_code
            async with sessions() as db:
                invocation = await db.scalar(select(ToolInvocation).where(ToolInvocation.run_id == run.id))
                assert invocation.state == "completed"
                from app.models.runs.agent_run_event import AgentRunEvent
                from app.core.enums import RunEventType
                from app.services.runs.run_calls import load_run_calls

                event = await db.scalar(select(AgentRunEvent).where(AgentRunEvent.run_id == run.id, AgentRunEvent.event_type == RunEventType.TOOL_STARTED))
                assert event.tool_name == "user_tool_3_reader"
                assert event.details["display_name"] == "资料读取 Reader"
                definition = await db.get(UserTool, 3)
                definition.display_name = "运行后修改的名称"
                await db.commit()
                summary = await load_run_calls(db, 1, [run.id])
                assert next(call for call in summary[run.id] if call.call_id == event.tool_call_id).name == "资料读取 Reader"
                definition.name = "_deleted_3"
                definition.display_name = None
                definition.is_deleted = 1
                await db.commit()
                deleted_summary = await load_run_calls(db, 1, [run.id])
                recorded = next(call for call in deleted_summary[run.id] if call.call_id == event.tool_call_id)
                assert recorded.name == "资料读取 Reader" and recorded.kind == "mcp"
            assert observed == [config]
        finally:
            await engine.dispose()

    asyncio.run(exercise())


@pytest.mark.parametrize("mode", ["normal", "worker", "malformed", "large_output", "large_logs", "nonzero", "stall", "cancel"])
def test_stdio_real_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    """可选真实容器验收，镜像只含受控标准库 Server，不访问真实上游。"""
    import os
    import subprocess

    image = os.environ.get("YPOINT_TEST_MCP_STDIO_IMAGE")
    if not image:
        pytest.skip("需指定包含 tests/fixtures/mcp_stdio_server.py 的固定镜像 ID")
    profile = {
        **PROFILE,
        "image": image,
    }
    monkeypatch.setattr(
        get_config(),
        "MCP_STDIO_PROFILES",
        {
            "docker_test": profile,
        },
    )
    monkeypatch.setattr(get_config(), "MCP_RESPONSE_MAX_BYTES", 4096)
    monkeypatch.setattr(get_config(), "MCP_DISCOVERY_TIMEOUT_SECONDS", 3)
    monkeypatch.setattr(get_config(), "SCRIPT_SANDBOX_STORAGE_DIR", str(tmp_path))

    def containers():
        """只比较本次测试涉及的 MCP 容器，不处理其他工作负载。"""
        return set(subprocess.check_output(["docker", "ps", "-a", "--filter", "name=yp-mcp-", "--format", "{{.Names}}"], text=True).splitlines())

    async def discover_through_worker():
        """保存受管连接，通过 API 提交发现任务，并让 Worker 使用真实 Docker 发现。"""
        from app.api.v1 import mcp_connections as api
        from app.services.tools.script_test_jobs import process_next_script_test

        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'stdio-worker.db'}")
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        actor = Admin(id=1, username="stdio-worker")
        direct_discovery = AsyncMock(side_effect=AssertionError("API 不应访问 Docker"))
        monkeypatch.setenv("YPOINT_MCP_STDIO_WORKER_DISCOVERY", "1")
        monkeypatch.setattr(get_config(), "MCP_DISCOVERY_TIMEOUT_SECONDS", 12)
        monkeypatch.setattr(api, "discover_mcp_tools", direct_discovery)

        async def db_override():
            """让 API 和 Worker 使用同一隔离数据库。"""
            async with sessions() as db:
                yield db

        async def serve_job():
            """等待并处理 API 发出的单个任务。"""
            async with asyncio.timeout(12):
                while not await process_next_script_test(sessions):
                    await asyncio.sleep(0.05)

        try:
            async with engine.begin() as db:
                await db.run_sync(Base.metadata.create_all)
            app.dependency_overrides[get_db_session] = db_override
            app.dependency_overrides[get_current_admin] = lambda: actor
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                created = await client.post("/api/v1/mcp-connections", json={
                    "name": "Worker stdio", "transport": "stdio", "stdio_profile": "docker_test", "args": ["normal"],
                })
                assert created.status_code == 201, created.text
                connection_id = created.json()["data"]["id"]
                async with asyncio.TaskGroup() as group:
                    group.create_task(serve_job())
                    discovered = await client.post(f"/api/v1/mcp-connections/{connection_id}/discover")
                assert discovered.status_code == 200, discovered.text
                assert {item["name"] for item in discovered.json()["data"]} == {"echo", "lookup"}
                direct_discovery.assert_not_called()
        finally:
            app.dependency_overrides.pop(get_db_session, None)
            app.dependency_overrides.pop(get_current_admin, None)
            await engine.dispose()

    async def exercise():
        """通过生产容器传输验证发现、调用和失败后回收。"""
        config = connection_config(
            {
                "transport": "stdio",
                "stdio_profile": "docker_test",
                "args": ["stall" if mode == "cancel" else mode],
            }
        )
        before = containers()
        if mode == "worker":
            await discover_through_worker()
        elif mode == "normal":
            tools = await mcp_tools.discover_mcp_tools(config)
            assert {tool["name"] for tool in tools} == {"echo", "lookup"}
            result = await mcp_tools.invoke_mcp_tool(
                config,
                "echo",
                {
                    "value": "Docker 真实调用",
                },
                None,
                5,
                SCHEMA,
                expected_read_only=True,
            )
            assert "Docker 真实调用" in result
        elif mode == "cancel":
            task = asyncio.create_task(mcp_tools.discover_mcp_tools(config))
            await asyncio.sleep(0.4)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            with pytest.raises(Exception):
                await mcp_tools.discover_mcp_tools(config)
        assert containers() == before
        assert not list(tmp_path.glob("mcp-*"))

    asyncio.run(exercise())


def test_connection_revocation_only_cancels_matching_run_versions(tmp_path: Path) -> None:
    """同一 Tool 改绑连接后，撤销旧连接不能取消已采用新连接的运行。"""
    from app.models.runs.agent_run import AgentRun
    from app.services.mcp.mcp_connections import cancel_connection_runs

    async def exercise():
        """按 Run 固定的 Tool 版本筛选，分别验证所有者及借用者的取消范围。"""
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'cancel-scope.db'}")
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            async with sessions.begin() as db:
                db.add_all(
                    [
                        Admin(id=1, username="owner", password="unused"),
                        Admin(id=2, username="borrower", password="unused"),
                        McpConnection(
                            id=1,
                            owner_id=1,
                            name="old",
                            config={
                                "transport": "stdio",
                            },
                        ),
                        McpConnection(
                            id=2,
                            owner_id=1,
                            name="new",
                            config={
                                "transport": "stdio",
                            },
                        ),
                        UserTool(id=3, owner_id=1, name="reader", description="读取", kind="mcp", visibility="public", enabled=True, current_version=2),
                    ]
                )
                ids = []
                for owner, version in [(1, 1), (1, 2), (2, 1)]:
                    run = await create_run(db, owner, input_text="读取资料")
                    ids.append(run.id)
                    db.add(RunTool(run_id=run.id, tool_id=3, tool_version=version, content_hash="a" * 64))
                for version in (1, 2):
                    db.add(
                        UserToolVersion(
                            tool_id=3,
                            version=version,
                            content_hash="a" * 64,
                            input_schema=SCHEMA,
                            effect="read",
                            requires_approval=False,
                            mcp_connection_id=version,
                            mcp_connection_version=1,
                        )
                    )
            async with sessions.begin() as db:
                old = await db.get(McpConnection, 1)
                await cancel_connection_runs(db, old, others_only=True)
            async with sessions() as db:
                assert [(await db.get(AgentRun, id_)).state for id_ in ids] == ["queued", "queued", "cancelled"]
            async with sessions.begin() as db:
                await cancel_connection_runs(db, await db.get(McpConnection, 1))
            async with sessions() as db:
                assert [(await db.get(AgentRun, id_)).state for id_ in ids] == ["cancelled", "queued", "cancelled"]
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_oauth_authorization_isolated_and_single_use(tmp_path, monkeypatch):
    """通过正式路由和 SDK 验证 PKCE、用户隔离、版本绑定及撤销。"""
    import base64
    import hashlib
    from urllib.parse import parse_qs, urlsplit

    from app.models.mcp.mcp_connection import McpConnectionShare, McpOAuthGrant
    from app.services.mcp import mcp_connections, mcp_oauth

    resource = "https://mcp.example.com/mcp"
    issuer = "https://auth.example.com/oauth"
    callback = "https://yp.example.com/mcp-connections"
    resource_metadata = "https://mcp.example.com/.well-known/oauth-protected-resource/mcp"
    exchanges = []
    verified = []
    user_id = 1

    async def resolve(_url):
        """在 HTTP 测试传输中保留出站固定 IP 的真实重写。"""
        return "1.1.1.1"

    async def handle(request):
        """提供受保护资源和 OAuth 授权服务器的最小协议响应。"""
        assert request.url.host == "1.1.1.1"
        if request.method == "GET":
            assert "Authorization" not in request.headers
            if request.url.path == urlsplit(resource_metadata).path:
                return httpx.Response(200, json={"resource": resource, "authorization_servers": [issuer]})
            assert request.url.path == "/.well-known/oauth-authorization-server/oauth"
            return httpx.Response(200, json={
                "issuer": issuer, "authorization_endpoint": issuer + "/authorize", "token_endpoint": issuer + "/token",
                "response_types_supported": ["code"], "token_endpoint_auth_methods_supported": ["none"],
                "code_challenge_methods_supported": ["S256"],
            })
        if request.url.path == "/oauth/token":
            assert "Authorization" not in request.headers
            values = {key: payload[0] for key, payload in parse_qs(request.content.decode()).items()}
            exchanges.append(values)
            return httpx.Response(200, json={"access_token": "token-" + values["code"], "token_type": "Bearer", "expires_in": 600})
        request_body = json.loads(request.content)
        authorization = request.headers.get("Authorization")
        if not authorization:
            return httpx.Response(401, headers={"WWW-Authenticate": f'Bearer resource_metadata="{resource_metadata}", scope="tool:read"'})
        verified.append(authorization)
        if "id" not in request_body:
            return httpx.Response(202)
        method = request_body["method"]
        result = {"protocolVersion": "2025-11-25", "capabilities": {"tools": {}}, "serverInfo": {"name": "oauth", "version": "1.0"}}
        if method == "tools/list":
            result = {"tools": [{"name": "inspect", "inputSchema": SCHEMA}]}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": request_body["id"], "result": result})

    async def exercise():
        """创建两个独立用户和一个连接，按顺序完成授权及拒绝场景。"""
        nonlocal user_id
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'oauth.db'}")
        sessions = async_sessionmaker(engine, expire_on_commit=False)

        async def dependency():
            """每次请求使用独立事务，模拟正式 API 生命周期。"""
            async with sessions() as db:
                yield db

        app.dependency_overrides[get_current_admin] = lambda: Admin(id=user_id, username=f"oauth-{user_id}", password="unused")
        app.dependency_overrides[get_db_session] = dependency
        try:
            async with engine.begin() as db:
                await db.run_sync(Base.metadata.create_all)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                draft = {
                    "name": "oauth", "transport": "streamable_http", "url": resource, "auth_type": "oauth",
                    "oauth_issuer": issuer, "oauth_client_id": "ypoint",
                }
                created = await client.post("/api/v1/mcp-connections", json=draft)
                assert created.status_code == 201, created.text
                connection_id = created.json()["data"]["id"]
                path = f"/api/v1/mcp-connections/{connection_id}"
                assert (await client.post(path + "/discover")).status_code == 409
                started = await client.post(path + "/oauth/start")
                assert started.status_code == 200, started.text
                assert started.headers["Cache-Control"] == "no-store"
                params = parse_qs(urlsplit(started.json()["data"]["authorization_url"]).query)
                data = {"oauth_code": "owner", "oauth_state": params["state"][0], "issuer": issuer}
                assert params["scope"] == ["tool:read"] and params["resource"] == [resource] and params["code_challenge_method"] == ["S256"]
                async with sessions.begin() as db:
                    db.add(McpConnectionShare(connection_id=connection_id, user_id=2, tool_ids=[1]))
                user_id = 2
                assert (await client.post(path + "/oauth/finish", json=data)).status_code == 409
                user_id = 1
                assert (await client.post(path + "/oauth/finish", json={**data, "issuer": issuer + "/wrong"})).status_code == 409
                assert (await client.post(path + "/oauth/finish", json=data)).status_code == 200
                assert (await client.post(path + "/oauth/finish", json=data)).status_code == 409
                assert len(exchanges) == 1
                form = exchanges[0]
                expected = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
                assert expected == params["code_challenge"][0] and form["redirect_uri"] == callback and form["resource"] == resource
                discovered = await client.post(path + "/discover")
                assert discovered.status_code == 200 and discovered.json()["data"][0]["name"] == "inspect"
                assert set(verified) == {"Bearer token-owner"}
                user_id = 2
                started = await client.post(path + "/oauth/start")
                shared_state = parse_qs(urlsplit(started.json()["data"]["authorization_url"]).query)["state"][0]
                assert (await client.post(path + "/oauth/finish", json={"oauth_state": shared_state, "oauth_code": "shared"})).status_code == 200
                async with sessions() as db:
                    first = await mcp_oauth.oauth_token(db, connection_id, 1, 1)
                    second = await mcp_oauth.oauth_token(db, connection_id, 1, 2)
                    assert first != second and decrypt_credentials(second)[0] == "token-shared"
                    stored = (await db.scalars(select(McpOAuthGrant))).all()
                    assert all(grant.pending is None and "token-" not in grant.token for grant in stored)
                assert (await client.delete(path + "/oauth")).status_code == 200
                async with sessions() as db:
                    with pytest.raises(CustomException):
                        await mcp_oauth.oauth_token(db, connection_id, 1, 2)
                    assert await mcp_oauth.oauth_token(db, connection_id, 1, 1) == first
                user_id = 1
                assert (await client.put(path, json={**draft, "expected_version": 1})).status_code == 200
                async with sessions() as db:
                    assert (await db.scalars(select(McpOAuthGrant))).first() is None
        finally:
            app.dependency_overrides.pop(get_current_admin, None)
            app.dependency_overrides.pop(get_db_session, None)
            await engine.dispose()

    monkeypatch.setattr(get_config(), "MCP_OAUTH_REDIRECT_URI", callback)
    monkeypatch.setattr(mcp_tools, "validate_mcp_url", resolve)
    monkeypatch.setattr(mcp_oauth, "validate_mcp_url", resolve)
    monkeypatch.setattr(mcp_connections, "validate_mcp_url", resolve)
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kwargs: httpx.MockTransport(handle))
    asyncio.run(exercise())
