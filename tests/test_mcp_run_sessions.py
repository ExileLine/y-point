# -*- coding: utf-8 -*-
# @Time    : 2026-11-23 22:00:00
# @Author  : yangyuexiong
# @File    : test_mcp_run_sessions.py

"""以实际协议和隔离业务库验证 Run MCP 会话跨审批、归属及资源清理。"""

import asyncio
from unittest.mock import AsyncMock
from contextlib import asynccontextmanager
from datetime import timedelta
from dataclasses import replace
import json
from ipaddress import ip_address
from pathlib import Path
import socket
import sys

import httpx
import pytest
from mcp.server.fastmcp import FastMCP, Context
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.responses import Response
import uvicorn

from tests.mcp_helpers import http_snapshot

from app.core.config import get_config
from app.core.enums import RunCallKind, ToolKind
from app.services.tools.call_timeouts import McpTransportLimits
from app.models.identity.admin import Admin
from app.models.runs.agent_run import AgentRun
from app.models.base import Base, shanghai_now
from app.services.mcp import mcp_tools, mcp_stdio
from app.services.mcp.mcp_sessions import McpSessionLostError, McpSessionSettings, RunMcpSessions, expire_mcp_owners
from app.services.models.provider_credentials import encrypt_credentials
from app.services.runs.run_manager import claim_run, create_run, create_approval_request, decide_approval, resume_approved_run, request_cancel
from app.services.tools.tool_delivery import ToolNotSentError
from app.services.tools.tool_observability import measure_tool_execution
from tests.test_tool_observability import profile_cache_authorization


@asynccontextmanager
async def database(path):
    """测试只创建临时数据库，不访问实际项目数据。"""
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with sessions.begin() as db:
        db.add_all([Admin(id=index, username=f"sessions-{index}", password="unused", status=1, is_deleted=0) for index in (1, 2)])
    try:
        yield sessions
    finally:
        await engine.dispose()


async def running(sessions, owner=1):
    """领取一个具有正常业务租约的独立 Run。"""
    async with sessions.begin() as db:
        run = await create_run(db, owner, input_text="检查浏览器状态")
        return await claim_run(db, run.id, lease_seconds=60)


def loopback_tls(directory, monkeypatch):
    """为带凭据的协议测试生成并信任一次性本机证书。"""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = shanghai_now()
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = directory / "mcp-cert.pem", directory / "mcp-key.pem"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    monkeypatch.setenv("SSL_CERT_FILE", str(cert_path))
    return {"ssl_certfile": str(cert_path), "ssl_keyfile": str(key_path)}


@asynccontextmanager
async def http_server(
    monkeypatch,
    *,
    change_notifications=False,
    structured_results=False,
    progress=False,
    elicitation=False,
    stateless=False,
    tls=None,
    verify_endpoint=False,
    expected_headers=None,
):
    """使用官方 MCP Server 记录实际握手、调用、取消与 DELETE。"""
    remote = FastMCP(
        "test-mcp", json_response=not progress, stateless_http=stateless,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    counters, requests, deleted = {}, [], []
    entered = asyncio.Event()
    entered.release = asyncio.Event()
    entered.expired_session = None
    entered.session_ids = []
    entered.reject_call = False

    if change_notifications:
        capabilities = remote._mcp_server.get_capabilities

        def report_capabilities(*args, **kwargs):
            """声明测试服务会主动报告工具列表变更。"""
            result = capabilities(*args, **kwargs)
            result.tools.listChanged = True
            return result

        remote._mcp_server.get_capabilities = report_capabilities

    def updated(required: int) -> str:
        """以不同请求结构替换原有工具。"""
        return str(required)

    class Destination(BaseModel):
        city: str

    @remote.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def inspect(value: str, ctx: Context) -> str:
        """用协议会话身份保留页面状态；慢调用模拟可能已经执行的远端操作。"""
        identity = id(ctx.session)
        counters[identity] = counters.get(identity, 0) + 1
        if elicitation:
            response = await ctx.elicit("请输入目的地", Destination)
            return f"{response.action}:{response.data.city if response.action == 'accept' else ''}"
        if progress:
            await ctx.report_progress(1, 3, "private-progress-text")
            await ctx.report_progress(0, 3, "invalid-progress")
            await ctx.report_progress(3, 3, "private-complete-text")
        if value == "yield":
            await asyncio.sleep(0.05)
        if value == "slow":
            entered.set()
            await entered.release.wait()
        if change_notifications and value == "change-definition":
            remote.remove_tool("inspect")
            remote.add_tool(updated, name="inspect", annotations=ToolAnnotations(readOnlyHint=True))
            await ctx.session.send_tool_list_changed()
        return f"{identity}:{counters[identity]}:{value}"

    if structured_results:
        remote.remove_tool("inspect")

        @remote.tool(name="inspect", structured_output=True)
        async def count(value: str) -> dict[str, int]:
            """声明每个数值均为整数的结构化工具。"""
            return dict(count=42)

        @remote._mcp_server.call_tool()
        async def structured_call(name, arguments):
            """模拟成功响应中的正确、错误类型和缺失的结构化结果。"""
            value = arguments["value"]
            if value == "valid":
                return await count(value)
            return CallToolResult(
                content=[TextContent(type="text", text="invalid-remote-payload")],
                structuredContent=dict(count="invalid-remote-payload") if value == "invalid" else None,
            )

    application = remote.streamable_http_app()

    async def observe(scope, receive, send):
        """观察真实收包，不替换 SDK 或协议消息。"""
        if scope["type"] != "http":
            return await application(scope, receive, send)
        headers = dict(scope["headers"])
        if expected_headers and any(headers.get(name) != value for name, value in expected_headers.items()):
            return await Response(status_code=401)(scope, receive, send)
        body = bytearray()

        async def traced_receive():
            message = await receive()
            body.extend(message.get("body", b""))
            if message["type"] == "http.request" and not message.get("more_body", False) and scope["method"] == "POST" and body:
                requests.append(json.loads(body))
            return message

        async def traced_send(message):
            if message["type"] == "http.response.start":
                session_id = dict(message["headers"]).get(b"mcp-session-id")
                if session_id is not None and session_id not in entered.session_ids:
                    entered.session_ids.append(session_id)
            await send(message)

        if scope["method"] == "POST" and entered.expired_session == dict(scope["headers"]).get(b"mcp-session-id") and entered.expired_session is not None:
            message = await traced_receive()
            if not entered.reject_call or json.loads(body)["method"] == "tools/call":
                await send(
                    {
                        "type": "http.response.start",
                        "status": 404,
                        "headers": [],
                    }
                )
                await send(
                    {
                        "type": "http.response.body",
                        "body": b"",
                    }
                )
                return

            async def replay_receive():
                """将已读取的请求正文交给真实 MCP 服务。"""
                nonlocal message
                if message is not None:
                    original, message = message, None
                    return original
                return await receive()

            await application(scope, replay_receive, traced_send)
            return
        if scope["method"] == "DELETE":
            deleted.append(dict(scope["headers"]).get(b"mcp-session-id"))
        await application(scope, traced_receive, traced_send)

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(observe, log_level="critical", lifespan="on", timeout_graceful_shutdown=0.5, **(tls or {})))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    async with asyncio.timeout(5):
        while not server.started:
            if task.done():
                await task
            await asyncio.sleep(0.01)
    if not verify_endpoint:
        monkeypatch.setattr(mcp_tools, "validate_mcp_url", AsyncMock(return_value="127.0.0.1"))
    try:
        scheme = "https" if tls else "http"
        yield f"{scheme}://127.0.0.1:{port}/mcp", requests, deleted, entered
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 5)
        sock.close()


async def call(pool, run, url, schema, value="page", timeout=5, connection=11, *, read_only=True, limits=None):
    """走正式 MCP 调用入口，使用真实 Schema 校验和会话池。"""
    return await mcp_tools.invoke_mcp_tool(
        http_snapshot(url) if isinstance(url, str) else url,
        "inspect",
        {
            "value": value,
        },
        None,
        timeout,
        schema,
        expected_read_only=read_only,
        session_pool=pool,
        limits=limits,
        session_identity={
            "run_id": run.id,
            "owner_id": run.owner_id,
            "lease_token": run.lease_token,
            "connection_id": connection,
        },
    )


def text(result):
    """提取远端受控结果以判断状态是否延续。"""
    return json.loads(result)["content"][0]["text"]


def test_http_mcp_progress_uses_request_token_and_omits_remote_text(tmp_path, monkeypatch):
    """真实 HTTP SSE 进度与原调用关联，日志只保留递增数值。"""
    logs = []

    async def exercise():
        """经过实际 MCP 会话确认业务只调用一次。"""
        monkeypatch.setattr(mcp_tools.logger, "info", lambda message, *values: logs.append((message, values)))
        async with database(tmp_path / "progress.db") as sessions:
            run = await running(sessions)
            async with http_server(monkeypatch, progress=True) as (url, requests, _, _):
                schema = (await mcp_tools.discover_mcp_tools(http_snapshot(url)))[0]["input_schema"]
                result = await call(None, run, url, schema)
                tools = [request for request in requests if request.get("method") == "tools/call"]
                assert len(tools) == 1 and "progressToken" in tools[0]["params"]["_meta"]
                assert text(result).endswith(":1:page")

    asyncio.run(exercise())
    progress_logs = [(message, values) for message, values in logs if "MCP 工具进度" in message]
    assert [values[-2:] for _, values in progress_logs] == [(1, 3), (3, 3)]
    assert "private-progress-text" not in str(logs) and "private-complete-text" not in str(logs)


def test_mcp_sdk_contract_validates_structured_output(tmp_path, monkeypatch):
    """用真实 MCP SDK 和 HTTP 服务校验成功输出，错误结果不重复发送写操作。"""

    async def exercise():
        """在同一真实会话中依次发送有效、错误类型和缺失的结果。"""
        async with database(tmp_path / "structured-result.db") as sessions, http_server(monkeypatch, structured_results=True) as (url, requests, _, _):
            schema = (await mcp_tools.discover_mcp_tools(http_snapshot(url)))[0]["input_schema"]
            requests.clear()
            run = await running(sessions)
            pool = RunMcpSessions(sessions, "structured-result-worker")
            try:
                valid = json.loads(await call(pool, run, url, schema, "valid", read_only=False))
                assert valid["structuredContent"] == dict(count=42)
                for value in ("invalid", "missing"):
                    invalid = await call(pool, run, url, schema, value, read_only=False)
                    result = json.loads(invalid)
                    assert result["operation_succeeded"] is True and result["delivery"] == "unavailable"
                    assert "invalid-remote-payload" not in invalid and "structuredContent" not in result
                assert [item["params"]["arguments"]["value"] for item in requests if item["method"] == "tools/call"] == ["valid", "invalid", "missing"]
                assert sum(item["method"] == "initialize" for item in requests) == 1
            finally:
                await pool.aclose()

    asyncio.run(exercise())


def test_explicit_stateless_mcp_cache_uses_fixed_version_and_credentials(tmp_path, monkeypatch):
    """通过 Tool HTTP 更新和正式 MCP Provider 验证缓存声明、命中及撤权。"""
    from pydantic import SecretStr

    from app.models.agents.agent_config import AgentConfig
    from app.models.mcp.mcp_connection import McpConnection
    from app.models.tools.tool import RunTool, UserTool, UserToolVersion
    from app.services.mcp import mcp_tool_provider
    from app.services.tools import script_result_cache
    from app.services.mcp.mcp_tool_provider import McpToolProvider
    from app.services.models.provider_credentials import encrypt_credentials
    from app.services.tools.tool_registry import ToolContext
    from tests.test_knowledge import _seed_models
    from tests.test_m51_governance import _database, _http_platform

    async def exercise():
        """对相同输入计数实际 HTTP 业务调用，缓存存储由进程内测试替身提供。"""
        config = get_config()
        monkeypatch.setattr(config, "REDIS_ENABLED", True)
        monkeypatch.setattr(config, "TOOL_RESULT_CACHE_KEY", SecretStr("d1" * 32))
        pending = {}
        redis = AsyncMock()
        redis.get.side_effect = pending.get

        async def store(key, value, *, ex, nx):
            """记录加密负载，复现 Redis SET NX 的行为。"""
            assert ex == 60 and nx
            pending.setdefault(key, value)

        redis.set.side_effect = store
        monkeypatch.setattr(script_result_cache, "get_redis_pool", AsyncMock(return_value=redis))
        tls = loopback_tls(tmp_path, monkeypatch)
        async with _database(tmp_path) as sessions, _http_platform(sessions) as (client, headers), http_server(monkeypatch, stateless=True, tls=tls) as server:
            url, requests, _, _ = server
            owner, other = headers
            snapshot = {**http_snapshot(url), "stateful": False, "auth_type": "bearer"}
            await _seed_models(sessions)
            async with sessions.begin() as db:
                db.add(AgentConfig(id=7, owner_id=1, name="MCP cache Agent", default_model_id=1, enabled=True, version=1))
                db.add(McpConnection(
                    id=11, owner_id=1, name="Read only", config=snapshot, version=1, enabled=True,
                    encrypted_credentials=encrypt_credentials("isolated-token-1", {}),
                ))
            response = await client.post("/api/v1/tools", headers=owner, json={
                "name": "snapshot", "description": "查询固定快照", "kind": "mcp", "mcp_connection_id": 11, "mcp_tool_name": "inspect",
            })
            assert response.status_code == 201, response.text
            tool_id = response.json()["data"]["id"]
            path = f"/api/v1/tools/{tool_id}"
            assert response.json()["data"]["cache_ttl_seconds"] is None

            async def context(version_number):
                """为测试建立正式执行所需的固定版本与运行租约。"""
                async with sessions.begin() as db:
                    version = await db.scalar(select(UserToolVersion).where(UserToolVersion.tool_id == tool_id, UserToolVersion.version == version_number))
                    run = await create_run(db, 1, agent_id=7, input_text="查询快照")
                    db.add(RunTool(run_id=run.id, tool_id=tool_id, tool_version=version_number, content_hash=version.content_hash))
                    await db.flush()
                    run = await claim_run(db, run.id, lease_seconds=60)
                    return ToolContext(sessions, run.id, run.owner_id, run.lease_token)

            provider = McpToolProvider()

            async def invoke(current):
                """通过实际客户端与固定工具检查查询远端。"""
                with measure_tool_execution(ToolKind.MCP, RunCallKind.MCP):
                    return await provider.call(current, tool_id, "snapshot", {"value": "snapshot"})

            unconfigured = await context(1)
            await invoke(unconfigured)
            await invoke(unconfigured)
            assert redis.get.await_count == 0
            assert (await client.put(path, headers=other, json={"expected_version": 1, "cache_ttl_seconds": 60})).status_code == 404
            update = await client.put(path, headers=owner, json={"expected_version": 1, "cache_ttl_seconds": 60})
            assert update.status_code == 200 and update.json()["data"]["cache_ttl_seconds"] == 60, update.text
            configured = await context(2)
            with monkeypatch.context() as changes:
                phases = profile_cache_authorization(sessions.kw["bind"], changes, mcp_tool_provider)
                first = await invoke(configured)
                (cold,) = phases
                phases.clear()
                assert await invoke(configured) == first and redis.set.await_count == 1
                initial, recheck = phases
                assert cold[0] == initial[0] == recheck[0] > 0
                print(f"SKL-13 MCP SELECTs: miss {cold[0]}, hit {initial[0]}+{recheck[0]}; recheck {recheck[1]:.2f} ms")
            assert sum(request.get("method") == "tools/call" for request in requests) == 3

            original_read = script_result_cache.ScriptResultCache.read

            async def revoke_during_read(cache):
                """在 Redis 已返回旧结果时停用工具，验证该结果不会交付。"""
                result = await original_read(cache)
                assert result[1] is not None
                async with sessions.begin() as db:
                    (await db.get(UserTool, tool_id)).enabled = False
                return result

            with monkeypatch.context() as changes:
                changes.setattr(script_result_cache.ScriptResultCache, "read", revoke_during_read)
                with pytest.raises(ToolNotSentError):
                    await invoke(configured)
            assert sum(request.get("method") == "tools/call" for request in requests) == 3
            async with sessions.begin() as db:
                (await db.get(UserTool, tool_id)).enabled = True
                version = await db.scalar(select(UserToolVersion).where(UserToolVersion.tool_id == tool_id, UserToolVersion.version == 2))
                version.encrypted_credentials = encrypt_credentials("isolated-token-2", {})
            await invoke(configured)
            assert redis.set.await_count == 2 and len(pending) == 2
            assert sum(request.get("method") == "tools/call" for request in requests) == 4
            upgraded = await client.put(path, headers=owner, json={"expected_version": 2, "cache_ttl_seconds": 60})
            assert upgraded.status_code == 200, upgraded.text
            await invoke(await context(3))
            assert redis.set.await_count == 3
            reset = await client.put(path, headers=owner, json={"expected_version": 3, "description": "新版本"})
            assert reset.status_code == 200 and reset.json()["data"]["cache_ttl_seconds"] is None, reset.text
            disabled = await client.put(path, headers=owner, json={"expected_version": 4, "cache_ttl_seconds": None})
            assert disabled.status_code == 200 and disabled.json()["data"]["cache_ttl_seconds"] is None, disabled.text
            async with sessions.begin() as db:
                (await db.get(UserTool, tool_id)).enabled = False
            with pytest.raises(ToolNotSentError):
                await invoke(configured)
            assert sum(request.get("method") == "tools/call" for request in requests) == 5

    asyncio.run(exercise())


def test_http_session_catalog_reuses_and_refreshes_after_tool_list_changed(tmp_path, monkeypatch):
    """真实 HTTP 会话缓存工具定义，通知与新会话均触发发送前重新核对。"""

    async def exercise():
        """统计远端列表和业务调用数量，拒绝被替换结构的固定工具。"""
        notified = asyncio.Event()
        original_receive = mcp_tools._SessionToolCatalog.receive

        async def receive(catalog, message):
            """在真正收到并处理 SDK 通知后唤醒断言。"""
            before = catalog.generation
            await original_receive(catalog, message)
            if catalog.generation > before:
                notified.set()

        monkeypatch.setattr(mcp_tools._SessionToolCatalog, "receive", receive)
        async with database(tmp_path / "catalog-notify.db") as sessions, http_server(monkeypatch, change_notifications=True) as (url, requests, _, _):
            schema = (await mcp_tools.discover_mcp_tools(http_snapshot(url)))[0]["input_schema"]
            requests.clear()
            run = await running(sessions)
            pool = RunMcpSessions(sessions, "catalog-worker")
            try:
                for value in ("one", "two", "change-definition"):
                    assert text(await call(pool, run, url, schema, value)).endswith(f":{value}")
                await asyncio.wait_for(notified.wait(), timeout=2)
                assert sum(item["method"] == "tools/list" for item in requests) == 1
                with pytest.raises(ToolNotSentError, match="MCP 业务调用尚未发送"):
                    await call(pool, run, url, schema)
                fresh = await running(sessions)
                with pytest.raises(ToolNotSentError, match="MCP 业务调用尚未发送"):
                    await call(pool, fresh, url, schema)
                assert sum(item["method"] == "tools/list" for item in requests) == 3
                assert sum(item["method"] == "tools/call" for item in requests) == 3
                assert sum(item["method"] == "initialize" for item in requests) == 2
            finally:
                await pool.aclose()

    asyncio.run(exercise())


def test_http_sessions_survive_approval_and_isolate_users_runs(tmp_path, monkeypatch):
    """同 Run 跨租约保留状态；同用户其他 Run、不同用户均不能继承。"""

    async def exercise():
        async with database(tmp_path / "sessions.db") as sessions, http_server(monkeypatch) as (url, requests, deleted, _):
            schema = (await mcp_tools.discover_mcp_tools(http_snapshot(url)))[0]["input_schema"]
            deleted.clear()
            pool = RunMcpSessions(sessions, "worker-a")
            other = RunMcpSessions(sessions, "worker-b")
            try:
                run = await running(sessions)
                first = text(await call(pool, run, url, schema))
                second = text(await call(pool, run, url, schema, "opened"))
                assert first.split(":")[0] == second.split(":")[0] and ":2:opened" in second
                async with sessions.begin() as db:
                    approval = await create_approval_request(
                        db,
                        run.id,
                        run.lease_token,
                        "checkpoint",
                        [
                            {
                                "name": "inspect",
                                "arguments_hash": "a" * 64,
                            }
                        ],
                    )
                    await decide_approval(db, run.id, 1, "reject_continue", expected_approval_id=approval.id)
                await pool.sweep()
                async with sessions.begin() as db:
                    run = await resume_approved_run(db, run.id)
                third = text(await call(pool, run, url, schema, "read"))
                assert ":3:read" in third and third.split(":")[0] == first.split(":")[0]
                with pytest.raises(ToolNotSentError):
                    await call(other, run, url, schema)
                run2, run3 = await running(sessions), await running(sessions, 2)
                assert ":1:page" in text(await call(pool, run2, url, schema))
                assert ":1:page" in text(await call(pool, run3, url, schema))
                assert len(pool.entries) == 3
                async with sessions.begin() as db:
                    await request_cancel(db, run.id, 1)
                await pool.sweep()
                assert len(pool.entries) == 2 and len(deleted) == 1
                # 一次独立发现 + 三个隔离 Run，审批不增加握手。
                assert sum(item.get("method") == "initialize" for item in requests) == 4
            finally:
                await pool.aclose()
                await other.aclose()
            assert len(deleted) == 3

    asyncio.run(exercise())


@pytest.mark.parametrize("expiry", ["idle", "lifetime", "crash", "credentials", "quota"])
def test_http_session_loss_and_quota_never_replay(tmp_path, monkeypatch, expiry):
    """过期与失主不自动新建；资源上限在业务发送之前拒绝。"""

    async def exercise():
        async with database(tmp_path / "loss.db") as sessions, http_server(monkeypatch) as (url, requests, deleted, _):
            schema = (await mcp_tools.discover_mcp_tools(http_snapshot(url)))[0]["input_schema"]
            settings = replace(McpSessionSettings.capture(), max_per_run=1, idle_seconds=20, lifetime_seconds=30)
            pool = RunMcpSessions(sessions, "worker-a", settings=settings)
            run = await running(sessions)
            try:
                await call(pool, run, url, schema)
                if expiry == "quota":
                    with pytest.raises(ToolNotSentError):
                        await call(pool, run, url, schema, connection=22)
                    assert len(pool.entries) == 1
                    return
                if expiry in {"idle", "lifetime"}:
                    entry = next(iter(pool.entries.values()))
                    if expiry == "idle":
                        entry.touched -= settings.idle_seconds + 1
                    else:
                        entry.created -= settings.lifetime_seconds + 1
                    await pool.sweep()
                elif expiry == "crash":
                    async with sessions.begin() as db:
                        row = await db.get(AgentRun, run.id)
                        row.mcp_owner_expires_at = shanghai_now(naive=True) - timedelta(seconds=1)
                    async with sessions.begin() as db:
                        assert await expire_mcp_owners(db) == 1
                    await pool.sweep()
                else:
                    with pytest.raises(McpSessionLostError):
                        await pool.invoke(
                            run_id=run.id,
                            owner_id=1,
                            lease_token=run.lease_token,
                            connection_id=11,
                            config=url,
                            credentials="changed",
                            factory=None,
                            operation=None,
                        )
                    return
                with pytest.raises(Exception):
                    await call(pool, run, url, schema)
                async with sessions() as db:
                    row = await db.get(AgentRun, run.id)
                    assert row.state == "failed" and row.failure_code == "mcp_session_lost"
                assert sum(item.get("method") == "tools/call" for item in requests) == 1
                assert deleted
            finally:
                await pool.aclose()

    asyncio.run(exercise())


def test_mcp_sdk_contract_cancels_actual_request_id(tmp_path, monkeypatch):
    """真实慢调用超时后取消对应请求，同一会话仍可继续执行。"""

    async def exercise():
        async with database(tmp_path / "timeout.db") as sessions, http_server(monkeypatch) as (url, requests, deleted, entered):
            schema = (await mcp_tools.discover_mcp_tools(http_snapshot(url)))[0]["input_schema"]
            deleted.clear()
            pool = RunMcpSessions(sessions, "worker-a")
            run = await running(sessions)
            try:
                with pytest.raises(TimeoutError):
                    await call(pool, run, url, schema, "slow", timeout=0.3)
                assert entered.is_set()
                calls = [item for item in requests if item.get("method") == "tools/call"]
                cancelled = [item for item in requests if item.get("method") == "notifications/cancelled"]
                assert len(calls) == len(cancelled) == 1 and cancelled[0]["params"]["requestId"] == calls[0]["id"]
                assert len(deleted) == 0 and len(pool.entries) == 1
                assert ":2:next" in text(await call(pool, run, url, schema, "next"))
                assert sum(item["method"] == "initialize" for item in requests) == 2
            finally:
                await pool.aclose()

    asyncio.run(exercise())


@pytest.mark.parametrize("stop", ["cancel", "timeout", "expired", "revoked"])
def test_stdio_run_reuse_and_protocol_cleanup(tmp_path, monkeypatch, stop):
    """真实子进程跨审批延续状态；取消/超时真实收包且进程、管道、临时凭据均回收。"""
    from app.services.mcp.mcp_connections import connection_config

    profile = {
        "image": "sha256:" + "a" * 64,
        "command": ["python", "/app/server.py"],
        "env_keys": [],
    }
    monkeypatch.setattr(
        get_config(),
        "MCP_STDIO_PROFILES",
        {
            "session": profile,
        },
    )
    limits = McpTransportLimits.capture(get_config().model_copy(update={
        "SCRIPT_SANDBOX_STORAGE_DIR": str(tmp_path / "sandbox"),
        "SCRIPT_DEPENDENCY_STORAGE_DIR": str(tmp_path / "dependencies"),
    }))
    processes, removed, commands = [], [], []
    log = tmp_path / "protocol.jsonl"

    async def spawn(command, limit):
        """替换容器客户端，保留真实子进程管道和正式所有回收逻辑。"""
        commands.append(command)
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(Path(__file__).parent / "fixtures" / "mcp_session_server.py"),
            str(log),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=limit + 1,
        )
        processes.append(process)
        return process

    async def remove(name):
        """记录容器删除调用，不访问实际 Docker。"""
        removed.append(name)

    monkeypatch.setattr(mcp_stdio, "_spawn_stdio", spawn)
    monkeypatch.setattr(mcp_stdio, "_remove_container", remove)
    url = connection_config(
        {
            "transport": "stdio",
            "stdio_profile": "session",
            "args": [],
        }
    )
    schema = {
        "type": "object",
        "properties": {
            "value": {
                "type": "string",
            },
        },
        "required": ["value"],
    }

    async def exercise():
        async with database(tmp_path / "stdio.db") as sessions:
            settings = replace(McpSessionSettings.capture(), lifetime_seconds=60) if stop == "expired" else None
            pool = RunMcpSessions(sessions, "stdio-worker", settings=settings)
            run = await running(sessions)
            try:
                assert text(await call(pool, run, url, schema, "open", limits=limits)) == "stdio:1:open"
                async with sessions.begin() as db:
                    approval = await create_approval_request(
                        db,
                        run.id,
                        run.lease_token,
                        "paused",
                        [
                            {
                                "name": "inspect",
                                "arguments_hash": "a" * 64,
                            }
                        ],
                    )
                    await decide_approval(db, run.id, 1, "approve", expected_approval_id=approval.id)
                async with sessions.begin() as db:
                    run = await resume_approved_run(db, run.id)
                assert text(await call(pool, run, url, schema, "read", limits=limits)) == "stdio:2:read"
                assert len(processes) == 1
                if stop == "timeout":
                    with pytest.raises(TimeoutError):
                        await call(pool, run, url, schema, "slow", timeout=0.2, limits=limits)
                elif stop == "cancel":
                    pending = asyncio.create_task(call(pool, run, url, schema, "slow", limits=limits))
                    async with asyncio.timeout(3):
                        while '"slow"' not in log.read_text():
                            await asyncio.sleep(0.01)
                    pending.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await pending
                elif stop == "revoked":
                    async with sessions.begin() as db:
                        await create_approval_request(
                            db,
                            run.id,
                            run.lease_token,
                            "revoked",
                            [
                                {
                                    "name": "inspect",
                                    "arguments_hash": "a" * 64,
                                }
                            ],
                        )
                        (await db.get(Admin, 1)).status = 0
                    await pool.sweep()
                else:
                    next(iter(pool.entries.values())).created -= pool.settings.lifetime_seconds + 1
                    await pool.sweep()
                if stop in {"timeout", "cancel"}:
                    assert len(pool.entries) == 1 and processes[0].returncode is None
                    await pool.close_run(run.id)
                assert not pool.entries and processes[0].returncode is not None and len(removed) == 1
                assert not list((tmp_path / "sandbox").glob("mcp-*"))
                env_file = Path(commands[0][commands[0].index("--env-file") + 1])
                assert env_file.parent.parent == tmp_path / "sandbox"
                assert (tmp_path / "dependencies" / ".capacity.lock").is_file()
                requests = [json.loads(line) for line in log.read_text().splitlines()]
                assert sum(item["method"] == "initialize" for item in requests) == 1
                if stop in {"timeout", "cancel"}:
                    calls = [item for item in requests if item["method"] == "tools/call"]
                    cancellations = [item for item in requests if item["method"] == "notifications/cancelled"]
                    assert len(calls) == 3 and cancellations[0]["params"]["requestId"] == calls[-1]["id"]
                assert "--network=none" in commands[0] and "--pull=never" in commands[0]
                deadline = next(item for item in commands[0] if item.startswith("y-point.deadline="))
                assert int(deadline.split("=")[1]) > __import__("time").time()
            finally:
                await pool.aclose()

    asyncio.run(exercise())


@pytest.mark.parametrize("mode", ["stateful", "stateless-list", "stateless-read", "stateless-write"])
def test_http_session_404_rebuilds_only_safe_operations(tmp_path, monkeypatch, mode):
    """真实 HTTP 404 仅允许无状态连接重做读取或尚未发送的业务调用。"""

    async def exercise():
        """记录旧会话失效后的实际握手和业务请求。"""
        async with database(tmp_path / "404.db") as sessions, http_server(monkeypatch) as (url, requests, _, entered):
            config = http_snapshot(url)
            schema = (await mcp_tools.discover_mcp_tools(config))[0]["input_schema"]
            config["stateful"] = mode == "stateful"
            pool = RunMcpSessions(sessions, "worker-404")
            run = await running(sessions)
            try:
                await call(pool, run, config, schema)
                entered.expired_session = entered.session_ids[-1]
                entered.reject_call = mode in {"stateless-read", "stateless-write"}
                requests.clear()
                if mode == "stateful":
                    with pytest.raises(ToolNotSentError):
                        await call(pool, run, config, schema)
                    await pool.sweep()
                    async with sessions() as db:
                        assert (await db.get(AgentRun, run.id)).failure_code == "mcp_session_lost"
                    assert [item["method"] for item in requests] == ["tools/list"]
                elif mode == "stateless-write":
                    with pytest.raises(mcp_tools.McpHttpSessionExpired):
                        await call(pool, run, config, schema, read_only=False)
                    assert [item["method"] for item in requests] == ["tools/list", "tools/call"]
                    assert run.id not in pool.lost
                else:
                    read_only = mode == "stateless-read"
                    assert ":1:page" in text(await call(pool, run, config, schema, read_only=read_only))
                    assert entered.session_ids[-1] != entered.expired_session
                    assert sum(item["method"] == "initialize" for item in requests) == 1
                    assert sum(item["method"] == "tools/call" for item in requests) == (2 if read_only else 1)
            finally:
                await pool.aclose()

    asyncio.run(exercise())


@pytest.mark.parametrize("stateful", [True, False])
@pytest.mark.parametrize("limited", [True, False])
def test_http_session_idle_400_seconds(tmp_path, monkeypatch, stateful, limited):
    """使用真实 HTTP 会话验证默认长期复用与显式空闲回收。"""

    async def exercise():
        """让巡检处理空闲会话，再通过正式调用入口验证结果。"""
        async with database(tmp_path / "idle-400.db") as sessions, http_server(monkeypatch) as (url, requests, deleted, _):
            config = http_snapshot(url)
            schema = (await mcp_tools.discover_mcp_tools(config))[0]["input_schema"]
            config["stateful"] = stateful
            settings = McpSessionSettings.capture()
            if limited:
                settings = replace(settings, idle_seconds=300)
            pool = RunMcpSessions(sessions, "worker-idle", settings=settings)
            run = await running(sessions)
            try:
                await call(pool, run, config, schema)
                deleted.clear()
                entry = next(iter(pool.entries.values()))
                entry.touched -= 400
                entry.created -= 7200
                await pool.sweep()
                if not limited:
                    assert len(deleted) == 0
                    entry.touched -= 400
                    assert ":2:page" in text(await call(pool, run, config, schema))
                    assert sum(item["method"] == "initialize" for item in requests) == 2
                    return
                assert len(deleted) == 1
                if stateful:
                    with pytest.raises(ToolNotSentError) as lost:
                        await call(pool, run, config, schema)
                    assert isinstance(lost.value.__cause__, McpSessionLostError)
                    async with sessions() as db:
                        assert (await db.get(AgentRun, run.id)).failure_code == "mcp_session_lost"
                else:
                    assert ":1:page" in text(await call(pool, run, config, schema))
                    assert sum(item["method"] == "initialize" for item in requests) == 3
            finally:
                await pool.aclose()

    asyncio.run(exercise())


def test_real_worker_routing_preserves_http_state_across_approval(tmp_path, monkeypatch):
    """Worker 可在已登记的 HTTP 端点使用 Bearer 凭据，并跨审批复用会话。"""
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage
    from app.models.tools.tool import RunTool, UserTool, UserToolVersion
    from app.services.runs.run_dispatcher import dispatch_next_run
    from app.services.tools.worker_tools import make_worker_tool_resolver

    class Model(FakeMessagesListChatModel):
        """仅替换模型上游，MCP 与调度均使用正式实现。"""

        def bind_tools(self, tools, **kwargs):
            """绑定正式 Worker 工具。"""
            return self

    async def exercise():
        headers = {
            b"authorization": b"Bearer isolated-worker-token",
        }
        secret = encrypt_credentials("isolated-worker-token", {})
        async with database(tmp_path / "worker.db") as sessions, http_server(monkeypatch, verify_endpoint=True, expected_headers=headers) as server:
            url, requests, deleted, _ = server
            snapshot = {
                **http_snapshot(url),
                "registered_ips": ["127.0.0.1"],
                "auth_type": "bearer",
            }
            schema = (await mcp_tools.discover_mcp_tools(snapshot, secret))[0]["input_schema"]
            async with sessions.begin() as db:
                # 两个固定 Tool 共享同一远端连接，但审批策略不同。
                from app.models.mcp.mcp_connection import McpConnection

                db.add(
                    McpConnection(
                        id=11,
                        owner_id=1,
                        name="browser",
                        config=snapshot,
                        encrypted_credentials=secret,
                        version=1,
                        enabled=True,
                    )
                )
                for index in (7, 8):
                    db.add(
                        UserTool(
                            id=index,
                            owner_id=1,
                            name=f"inspect_{index}",
                            description="检查页面",
                            kind="mcp",
                            visibility="private",
                            enabled=True,
                            current_version=1,
                        )
                    )
                    db.add(
                        UserToolVersion(
                            tool_id=index,
                            version=1,
                            content_hash=str(index) * 64,
                            input_schema=schema,
                            effect="read",
                            recovery_policy="safe",
                            requires_approval=index == 8,
                            verified=True,
                            mcp_connection_id=11,
                            mcp_connection_version=1,
                            mcp_config=snapshot,
                            encrypted_credentials=secret,
                            mcp_tool_name="inspect",
                        )
                    )
                run = await create_run(db, 1, input_text="检查并打开页面")
                for index in (7, 8):
                    db.add(RunTool(run_id=run.id, tool_id=index, tool_version=1, content_hash=str(index) * 64, requires_approval=index == 8))
            responses = [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "user_tool_7_inspect_7",
                            "args": {
                                "value": "inspect",
                            },
                            "id": "one",
                        }
                    ],
                ),
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "user_tool_8_inspect_8",
                            "args": {
                                "value": "open",
                            },
                            "id": "two",
                        }
                    ],
                ),
                AIMessage(content="已检查并打开页面"),
            ]
            model = Model(responses=responses)

            async def resolve_model(db, current):
                """跨调度重建运行时，保留受控模型响应序列。"""
                return model

            pool = RunMcpSessions(sessions, "original-worker")
            other = RunMcpSessions(sessions, "new-worker")
            checkpoint = tmp_path / "checkpoint.db"
            try:
                paused = await dispatch_next_run(
                    sessions,
                    checkpoint,
                    resolve_model=resolve_model,
                    resolve_tools=make_worker_tool_resolver(sessions, mcp_sessions=pool),
                    mcp_worker_id=pool.worker_id,
                )
                assert paused.state == "waiting_for_approval", paused.failure_code
                assert len(pool.entries) == 1 and len(requests) > 0
                async with sessions.begin() as db:
                    from app.services.runs.run_manager import get_owned_approval

                    saved_approval = await get_owned_approval(db, run.id, 1)
                    assert (saved_approval.expires_at - saved_approval.create_time).total_seconds() == pytest.approx(86400, abs=2)
                # 用已经过去一年的本地计时模拟长时间人工等待，连接本身保持真实。
                from sqlalchemy import select
                from app.models.runs.run_mcp_resource import RunMcpSessionLease
                from app.services.mcp.mcp_sessions import cleanup_abandoned_sessions

                entry = next(iter(pool.entries.values()))
                assert entry.approval_paused_at is not None
                deletions_before_wait = len(deleted)
                waited = 365 * 86400
                entry.created -= waited
                entry.touched -= waited
                entry.approval_paused_at -= waited
                async with sessions.begin() as db:
                    receipt = await db.scalar(select(RunMcpSessionLease))
                    receipt.expires_at = shanghai_now(naive=True) - timedelta(days=365)
                await pool.sweep()
                assert len(pool.entries) == 1 and len(deleted) == deletions_before_wait
                assert await cleanup_abandoned_sessions(sessions) == 0
                async with sessions.begin() as db:
                    stored_run = await db.get(AgentRun, run.id)
                    assert stored_run.mcp_owner_expires_at > shanghai_now(naive=True)
                    assert stored_run.state == "waiting_for_approval"
                    await decide_approval(db, run.id, 1, "approve")
                assert (
                    await dispatch_next_run(
                        sessions,
                        checkpoint,
                        resolve_model=resolve_model,
                        resolve_tools=make_worker_tool_resolver(sessions, mcp_sessions=other),
                        mcp_worker_id=other.worker_id,
                    )
                    is None
                )
                completed = await dispatch_next_run(
                    sessions,
                    checkpoint,
                    resolve_model=resolve_model,
                    resolve_tools=make_worker_tool_resolver(sessions, mcp_sessions=pool),
                    mcp_worker_id=pool.worker_id,
                )
                assert completed.state == "completed", completed.failure_code
                await pool.sweep()
                assert not pool.entries
                assert sum(item.get("method") == "initialize" for item in requests) == 2
                assert sum(item.get("method") == "tools/call" for item in requests) == 2
            finally:
                await pool.aclose()
                await other.aclose()

    asyncio.run(exercise())


def test_real_write_timeout_keeps_unknown_result_and_never_replays(tmp_path, monkeypatch):
    """正式审批后的外部写已送达才超时，UNKNOWN 审计不因清理会话变成可自动重试。"""
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage
    from sqlalchemy import select
    from app.models.tools.tool import RunTool, UserTool, UserToolVersion, ToolInvocation
    from app.services.runs.run_dispatcher import dispatch_next_run
    from app.services.tools.worker_tools import make_worker_tool_resolver

    class Model(FakeMessagesListChatModel):
        """调用慢写工具，然后应由平台终止。"""

        def bind_tools(self, tools, **kwargs):
            """接受正式工具绑定。"""
            return self

    async def exercise():
        async with database(tmp_path / "write.db") as sessions, http_server(monkeypatch) as (url, requests, deleted, entered):
            schema = (await mcp_tools.discover_mcp_tools(http_snapshot(url)))[0]["input_schema"]
            monkeypatch.setattr(get_config(), "MCP_CALL_TIMEOUT_SECONDS", 0.3)
            async with sessions.begin() as db:
                db.add(
                    UserTool(
                        id=9, owner_id=1, name="external_write", description="外部写操作", kind="mcp", visibility="private", enabled=True, current_version=1
                    )
                )
                db.add(
                    UserToolVersion(
                        tool_id=9,
                        version=1,
                        content_hash="9" * 64,
                        input_schema=schema,
                        effect="write",
                        recovery_policy="manual",
                        requires_approval=True,
                        verified=True,
                        mcp_config=http_snapshot(url),
                        mcp_tool_name="inspect",
                    )
                )
                run = await create_run(db, 1, input_text="执行外部写操作")
                db.add(RunTool(run_id=run.id, tool_id=9, tool_version=1, content_hash="9" * 64, requires_approval=True))
            model = Model(
                responses=[
                    AIMessage(
                        content="",
                        tool_calls=[
                            {
                                "name": "user_tool_9_external_write",
                                "args": {
                                    "value": "slow",
                                },
                                "id": "write-one",
                            }
                        ],
                    )
                ]
            )

            async def resolve_model(db, current):
                """只生成一次写调用。"""
                return model

            pool = RunMcpSessions(sessions, "write-worker")
            resolver = make_worker_tool_resolver(sessions, mcp_sessions=pool)
            checkpoint = tmp_path / "write-checkpoint.db"
            try:
                paused = await dispatch_next_run(sessions, checkpoint, resolve_model=resolve_model, resolve_tools=resolver, mcp_worker_id=pool.worker_id)
                assert paused.state == "waiting_for_approval"
                async with sessions.begin() as db:
                    await decide_approval(db, run.id, 1, "approve")
                result = await dispatch_next_run(sessions, checkpoint, resolve_model=resolve_model, resolve_tools=resolver, mcp_worker_id=pool.worker_id)
                assert result.state in {"failed", "timed_out"} and entered.is_set()
                async with sessions() as db:
                    invocations = (await db.scalars(select(ToolInvocation).where(ToolInvocation.run_id == run.id))).all()
                    assert len(invocations) == 1 and invocations[0].state == "unknown" and invocations[0].failure_code == "external_result_unknown"
                assert sum(item.get("method") == "tools/call" for item in requests) == 1
                assert any(item.get("method") == "notifications/cancelled" for item in requests)
                await pool.sweep()
                assert not pool.entries
            finally:
                await pool.aclose()

    asyncio.run(exercise())


def test_concurrent_calls_share_one_session_and_serialize_state(tmp_path, monkeypatch):
    """同连接按授权校验完成后的入队顺序串行，不承诺并行任务的创建顺序。"""

    async def exercise():
        async with database(tmp_path / "ordered.db") as sessions, http_server(monkeypatch) as (url, requests, _, _):
            schema = (await mcp_tools.discover_mcp_tools(http_snapshot(url)))[0]["input_schema"]
            pool = RunMcpSessions(sessions, "ordered-worker")
            run = await running(sessions)
            try:
                # 预先建立会话，随后并发提交四项，SDK 同连接只运行一项。
                await call(pool, run, url, schema)
                results = await asyncio.gather(*(call(pool, run, url, schema, "yield") for _ in range(4)))
                assert sorted(int(text(result).split(":")[1]) for result in results) == [2, 3, 4, 5]
                assert len(pool.entries) == 1
                assert sum(item.get("method") == "initialize" for item in requests) == 2
            finally:
                await pool.aclose()

    asyncio.run(exercise())


@pytest.mark.parametrize("mode", ["crash", "retired", "retry", "legacy"])
def test_other_worker_cleans_encrypted_http_resource_without_business_replay(tmp_path, monkeypatch, mode):
    """失主会话由其他 Worker 用加密凭单 DELETE；失败节流后重试，不重新握手或执行业务。"""
    from sqlalchemy import select
    from app.models.runs.run_mcp_resource import RunMcpSessionLease
    from app.services.mcp.mcp_sessions import _cipher, cleanup_abandoned_sessions

    async def exercise():
        tls = loopback_tls(tmp_path, monkeypatch) if mode == "legacy" else None
        async with database(tmp_path / "orphan.db") as sessions, http_server(monkeypatch, tls=tls) as (url, requests, deleted, _):
            schema = (await mcp_tools.discover_mcp_tools(http_snapshot(url)))[0]["input_schema"]
            deleted.clear()
            settings = replace(McpSessionSettings.capture(), signing_key=b"isolated-test-cleanup-key")
            pool = RunMcpSessions(sessions, "crashed-worker", settings=settings)
            run = await running(sessions)
            try:
                await call(pool, run, url, schema)
                async with sessions.begin() as db:
                    receipt = await db.scalar(select(RunMcpSessionLease))
                    assert receipt is not None and url not in receipt.encrypted_payload and '"session_id"' not in receipt.encrypted_payload
                    if mode == "legacy":
                        cipher = _cipher(pool.settings.signing_key)
                        payload = json.loads(cipher.decrypt(receipt.encrypted_payload.encode()))
                        payload["url"] = url
                        payload["credentials"] = "legacy-bearer"
                        receipt.encrypted_payload = cipher.encrypt(json.dumps(payload).encode()).decode()
                    if mode == "retired":
                        receipt.retired = True
                    else:
                        if mode == "retry":
                            receipt.expires_at = shanghai_now(naive=True) - timedelta(days=2)
                        row = await db.get(AgentRun, run.id)
                        row.mcp_owner_expires_at = shanghai_now(naive=True) - timedelta(seconds=1)
                        await db.flush()
                        assert await expire_mcp_owners(db) == 1
                if mode == "retry":
                    original = mcp_tools.terminate_mcp_session

                    async def unreachable(*args):
                        """仅控制清理响应，业务请求始终没有再次发送。"""
                        raise TimeoutError("controlled cleanup failure")

                    monkeypatch.setattr(mcp_tools, "terminate_mcp_session", unreachable)
                    assert await cleanup_abandoned_sessions(sessions, signing_key=settings.signing_key) == 0
                    async with sessions.begin() as db:
                        pending = await db.get(RunMcpSessionLease, receipt.id)
                        assert pending.next_attempt_at > shanghai_now(naive=True)
                        pending.next_attempt_at = shanghai_now(naive=True) - timedelta(seconds=1)
                    monkeypatch.setattr(mcp_tools, "terminate_mcp_session", original)
                assert await cleanup_abandoned_sessions(sessions, signing_key=settings.signing_key) == 1
                async with sessions() as db:
                    assert await db.scalar(select(RunMcpSessionLease)) is None
                assert len(deleted) == 1
                assert sum(item.get("method") == "tools/call" for item in requests) == 1
                assert sum(item.get("method") == "initialize" for item in requests) == 2
            finally:
                await pool.aclose()

    asyncio.run(exercise())


def test_connection_receive_budget_is_cumulative_without_reinitializing(tmp_path, monkeypatch):
    """连续小结果也受同一会话累计字节预算限制，耗尽后不重连清零补做。"""

    async def exercise():
        async with database(tmp_path / "budget.db") as sessions, http_server(monkeypatch) as (url, requests, _, _):
            schema = (await mcp_tools.discover_mcp_tools(http_snapshot(url)))[0]["input_schema"]
            limits = replace(McpTransportLimits.capture(), response_bytes=2048)
            pool = RunMcpSessions(sessions, "budget-worker")
            run = await running(sessions)
            try:
                delivered = 0
                for _ in range(20):
                    try:
                        await call(pool, run, url, schema, limits=limits)
                    except Exception:
                        break
                    delivered += 1
                assert 0 < delivered < 20
                assert sum(item.get("method") == "initialize" for item in requests) == 2
                assert sum(item.get("method") == "tools/call" for item in requests) <= delivered + 1
                await pool.sweep()
                async with sessions() as db:
                    assert (await db.get(AgentRun, run.id)).failure_code == "mcp_session_lost"
            finally:
                await pool.aclose()

    asyncio.run(exercise())


def test_queued_call_rechecks_cancellation_before_sending(tmp_path, monkeypatch):
    """排队时仍获准的调用，在前一调用完成后必须重验取消，不能沿用旧授权发出。"""

    async def exercise():
        async with database(tmp_path / "queued.db") as sessions, http_server(monkeypatch) as (url, requests, _, entered):
            schema = (await mcp_tools.discover_mcp_tools(http_snapshot(url)))[0]["input_schema"]
            pool = RunMcpSessions(sessions, "queued-worker")
            run = await running(sessions)
            first = second = None
            try:
                first = asyncio.create_task(call(pool, run, url, schema, "slow"))
                await asyncio.wait_for(entered.wait(), 2)
                second = asyncio.create_task(call(pool, run, url, schema, "must-not-send"))
                async with asyncio.timeout(2):
                    # 等到第二项确实通过首次授权并进入连接队列，再撤销运行。
                    while not next(iter(pool.entries.values())).lock._waiters:
                        await asyncio.sleep(0.01)
                async with sessions.begin() as db:
                    await request_cancel(db, run.id, 1)
                entered.release.set()
                await first
                with pytest.raises(ToolNotSentError):
                    await second
                assert sum(item.get("method") == "tools/call" for item in requests) == 1
            finally:
                for task in (first, second):
                    if task is not None and not task.done():
                        task.cancel()
                await asyncio.gather(*(task for task in (first, second) if task is not None), return_exceptions=True)
                await pool.aclose()

    asyncio.run(exercise())


@pytest.mark.parametrize("ending", ["cancel", "owner_lost"])
def test_resource_reaper_preserves_waiting_mcp_owner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ending: str) -> None:
    """通用回收不误删待审批 MCP 容器和凭据目录，取消或失主后仍回收。"""
    import time
    from app.core.enums import RunState
    from app.services.tools import tool_resources

    async def exercise() -> None:
        """用隔离数据库和受控 Docker 元数据运行真实资源回收逻辑。"""
        root, sandbox = tmp_path / "dependencies", tmp_path / "sandbox"
        monkeypatch.setattr(get_config(), "SCRIPT_DEPENDENCY_STORAGE_DIR", str(root))
        monkeypatch.setattr(get_config(), "SCRIPT_SANDBOX_STORAGE_DIR", str(sandbox))
        directory = sandbox / "mcp-pending"
        directory.mkdir(parents=True)
        removed = []
        async with database(tmp_path / "resources.db") as sessions:
            run = await running(sessions)
            async with sessions.begin() as db:
                await create_approval_request(
                    db,
                    run.id,
                    run.lease_token,
                    "resource-checkpoint",
                    [
                        {
                            "name": "inspect",
                            "arguments_hash": "a" * 64,
                        },
                    ],
                )
                stored = await db.get(AgentRun, run.id)
                stored.mcp_worker_id = "resource-owner"
                stored.mcp_owner_expires_at = shanghai_now(naive=True) + timedelta(seconds=30)
            tool_resources.mark_resource_directory(directory, -int(time.time()), mcp_run_id=run.id)
            labels = {
                "y-point.managed": "tool",
                "y-point.scope": tool_resources.resource_scope(),
                "y-point.deadline": "1",
                "y-point.mcp-run-id": run.id,
            }

            async def docker_metadata(*arguments: str, **kwargs) -> bytes:
                """只替换 Docker IO，审批归属判断和回收决策均用正式实现。"""
                if arguments[:2] == ("ps", "-aq"):
                    return b"aaaaaaaaaaaa" if not removed else b""
                if arguments[0] == "inspect":
                    return json.dumps(
                        [
                            {
                                "Config": {
                                    "Labels": labels,
                                },
                            },
                        ],
                    ).encode()
                if arguments[:2] == ("rm", "-f"):
                    removed.append(arguments[-1])
                    return b"removed"
                return b""

            monkeypatch.setattr(tool_resources, "_docker_metadata", docker_metadata)
            result = await tool_resources.prune_tool_resources(sessions)
            assert result["containers"] == result["directories"] == 0
            assert directory.exists() and not removed
            async with sessions.begin() as db:
                if ending == "cancel":
                    await request_cancel(db, run.id, 1)
                    assert (await db.get(AgentRun, run.id)).state == RunState.CANCELLED
                else:
                    stored = await db.get(AgentRun, run.id)
                    stored.mcp_owner_expires_at = shanghai_now(naive=True) - timedelta(seconds=1)
            result = await tool_resources.prune_tool_resources(sessions)
            assert result["containers"] == result["directories"] == 1
            assert not directory.exists() and removed == ["aaaaaaaaaaaa"]

    asyncio.run(exercise())


@pytest.mark.parametrize("action", ["accept", "decline", "cancel", "timeout"])
def test_mcp_sdk_contract_advertises_form_and_continues_one_request(monkeypatch, tmp_path, action):
    """真实 MCP SSE 表单等待运行所有者，答复或超时后从同一请求退出。"""
    from app.core.security import get_current_admin
    from app.db.session import get_db_session
    from app.main import app
    from app.services.mcp import mcp_elicitation
    from app.services.tools.tool_registry import ToolContext

    async def exercise():
        """在两个 HTTP 入口之间验证隔离、字段校验、一次答复和清理。"""
        actor_id = 1
        async with database(tmp_path / "mcp-forms.db") as sessions, http_server(monkeypatch, elicitation=True, progress=True) as server:
            url, requests, _, _ = server
            run = await running(sessions)
            context = ToolContext(sessions, run.id, run.owner_id, run.lease_token)
            config = http_snapshot(url)
            schema = (await mcp_tools.discover_mcp_tools(config))[0]["input_schema"]
            if action == "timeout":
                monkeypatch.setattr(mcp_elicitation, "FORM_MAX_SECONDS", 1)

            async def session_override():
                """HTTP 请求与 MCP 调用通过独立的数据库事务互动。"""
                async with sessions() as db:
                    yield db

            async def on_elicitation(params):
                """接入正式表单服务，并保留当前运行与租约。"""
                return await mcp_elicitation.elicit_form(context, "inspect", params, 5)

            app.dependency_overrides[get_current_admin] = lambda: Admin(id=actor_id, username="form-test", password="unused")
            app.dependency_overrides[get_db_session] = session_override
            task = asyncio.create_task(mcp_tools.invoke_mcp_tool(
                config, "inspect", {"value": "form"}, None, 5, schema, elicitation_handler=on_elicitation,
            ))
            try:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                    path = f"/api/v1/runs/{run.id}/mcp-forms"
                    async with asyncio.timeout(3):
                        while not (response := (await client.get(path)).json()["data"]):
                            await asyncio.sleep(0.05)
                    form = response[0]
                    assert form["message"] == "请输入目的地" and form["schema"]["required"] == ["city"]
                    answer_path = f"{path}/{form['id']}"
                    if action != "timeout":
                        actor_id = 2
                        assert (await client.post(answer_path, json={"action": "decline"})).status_code == 404
                        actor_id = 1
                        assert (await client.post(answer_path, json={"action": "accept", "elicitation_values": {"wrong": 3}})).status_code == 400
                        payload = {"action": action}
                        if action == "accept":
                            payload["elicitation_values"] = {"city": "上海"}
                        assert (await client.post(answer_path, json=payload)).status_code == 200
                        assert (await client.post(answer_path, json=payload)).status_code == 409
                    result = await task
                    assert ("accept:上海" if action == "accept" else ("cancel:" if action == "timeout" else f"{action}:")) in result
                    assert (await client.get(path)).json()["data"] == []
                assert len([request for request in requests if request.get("method") == "tools/call"]) == 1
                initialization = [request for request in requests if request.get("method") == "initialize"][-1]
                assert set(initialization["params"]["capabilities"]["elicitation"]) == {"form"}
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                app.dependency_overrides.pop(get_current_admin, None)
                app.dependency_overrides.pop(get_db_session, None)

    asyncio.run(exercise())
