# @Time    : 2026-12-10 16:05:00
# @Author  : yangyuexiong
# @File    : tool_service.py

import json
import re
import time
from typing import Any
from urllib.parse import quote, urlparse

import httpx
import shortuuid
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.enums import McpHealthState, McpTransportType, ToolExecutionType
from app.core.permissions import (
    assert_owner_or_admin,
    can_manage_resource,
    is_platform_admin,
    require_platform_admin,
    resolve_resource_owner_id,
)
from app.core.security import encrypt_secret, mask_secret
from app.db.pagination import DEFAULT_PAGE, DEFAULT_PAGE_SIZE, build_page_result, paginate_scalars
from app.models.admin import Admin
from app.models.base import build_deleted_code, shanghai_now
from app.models.tools.mcp_server import McpServer
from app.models.tools.tool_definition import ToolDefinition
from app.runtime.harness.external_toolsets import probe_and_sync_mcp_server, validate_stdio_mcp_command
from app.runtime.harness.sandbox_governance import validate_sandbox_image
from app.runtime.harness.script_executor import execute_script_tool
from app.schemas.tools.tool import (
    McpServerCreateIn,
    McpServerUpdateIn,
    ToolCreateIn,
    ToolTestRunIn,
    ToolUpdateIn,
)

_URL_TEMPLATE_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


def _serialize_tool(item: ToolDefinition, *, actor: Admin | None = None) -> dict:
    """序列化工具定义记录；非管理员查看共享工具时剔除 HTTP headers 中的敏感请求头。"""
    is_shared = item.owner_id is None or bool(item.is_builtin)
    can_manage = can_manage_resource(actor, item.owner_id)
    exec_cfg = dict(item.execution_config_json or {})
    if not can_manage and isinstance(exec_cfg.get("headers"), dict):
        exec_cfg["headers"] = {}
    return {
        "tool_uid": item.tool_uid,
        "code": item.code,
        "name": item.name,
        "description": item.description,
        "source_type": item.source_type,
        "execution_type": item.execution_type,
        "risk_level": item.risk_level,
        "callability": item.callability,
        "input_schema_json": item.input_schema_json or {},
        "execution_config_json": exec_cfg,
        "default_requires_approval": item.default_requires_approval,
        "allow_auto_match": bool(item.allow_auto_match),
        "tags_json": list(item.tags_json or []),
        "timeout_seconds": item.timeout_seconds,
        "is_enabled": item.is_enabled,
        "is_builtin": item.is_builtin,
        "is_shared": is_shared,
        "can_manage": can_manage,
    }


def _serialize_mcp(item: McpServer, *, actor: Admin | None = None) -> dict:
    """序列化 MCP Server 配置并屏蔽密文字段；非管理员查看共享 MCP 时隐藏脱敏凭据。"""
    is_shared = item.owner_id is None
    can_manage = can_manage_resource(actor, item.owner_id)
    return {
        "mcp_uid": item.mcp_uid,
        "code": item.code,
        "name": item.name,
        "description": item.description,
        "transport_type": item.transport_type,
        "endpoint_url": item.endpoint_url,
        "command_json": item.command_json,
        "auth_type": item.auth_type,
        "auth_config_masked": item.auth_config_masked if can_manage else None,
        "has_auth_config": bool(item.auth_config_encrypted),
        "timeout_seconds": item.timeout_seconds,
        "health_state": item.health_state,
        "last_health_check_at": item.last_health_check_at.strftime("%Y-%m-%d %H:%M:%S") if item.last_health_check_at else None,
        "cached_tools_json": item.cached_tools_json or [],
        "default_requires_approval": item.default_requires_approval,
        "allow_auto_match": bool(item.allow_auto_match),
        "is_enabled": item.is_enabled,
        "is_shared": is_shared,
        "can_manage": can_manage,
    }


async def list_tools(
    db: AsyncSession,
    *,
    q: str | None = None,
    page: int = DEFAULT_PAGE,
    page_size: int = DEFAULT_PAGE_SIZE,
    actor: Admin | None = None,
) -> dict[str, Any]:
    """分页查询未删除工具定义。"""
    stmt = select(ToolDefinition).where(ToolDefinition.is_deleted == 0)
    if actor is not None and not is_platform_admin(actor):
        stmt = stmt.where(
            or_(
                ToolDefinition.owner_id == actor.id,
                ToolDefinition.owner_id.is_(None),
                ToolDefinition.is_builtin.is_(True),
            )
        )
    keyword = (q or "").strip()
    if keyword:
        pat = f"%{keyword}%"
        stmt = stmt.where(
            or_(
                ToolDefinition.name.ilike(pat),
                ToolDefinition.code.ilike(pat),
                ToolDefinition.description.ilike(pat),
            )
        )
    stmt = stmt.order_by(ToolDefinition.create_time.desc(), ToolDefinition.id.desc())
    rows, total, safe_page, safe_size = await paginate_scalars(db, stmt, page=page, page_size=page_size)
    return build_page_result([_serialize_tool(r, actor=actor) for r in rows], total=total, page=safe_page, page_size=safe_size)


async def create_tool(db: AsyncSession, payload: ToolCreateIn, owner_id: int, *, actor: Admin | None = None) -> dict:
    """新增自定义工具定义（仅平台管理员可设为团队共享）。"""
    resolved_owner_id = resolve_resource_owner_id(actor, owner_id, payload.is_shared)
    dup = (await db.execute(select(ToolDefinition).where(ToolDefinition.code == payload.code, ToolDefinition.is_deleted == 0))).scalars().first()
    if dup:
        raise CustomException(status_code=400, detail=f"工具编码 {payload.code} 已存在", custom_code=10003)

    exec_cfg = payload.execution_config_json if isinstance(payload.execution_config_json, dict) else {}
    raw_img = str(exec_cfg.get("sandbox_image") or "").strip()
    if raw_img:
        validate_sandbox_image(raw_img)

    item = ToolDefinition(
        tool_uid=f"tol_{shortuuid.uuid()[:16]}",
        code=payload.code.strip(),
        name=payload.name.strip(),
        description=payload.description,
        source_type=payload.source_type.value,
        execution_type=payload.execution_type.value,
        risk_level=payload.risk_level.value,
        callability=payload.callability.value,
        input_schema_json=payload.input_schema_json,
        execution_config_json=payload.execution_config_json,
        default_requires_approval=payload.default_requires_approval,
        allow_auto_match=payload.allow_auto_match,
        tags_json=list(payload.tags_json or []),
        timeout_seconds=payload.timeout_seconds,
        is_enabled=payload.is_enabled,
        is_builtin=False,
        owner_id=resolved_owner_id,
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return _serialize_tool(item, actor=actor)


async def update_tool(db: AsyncSession, tool_uid: str, payload: ToolUpdateIn, *, actor: Admin | None = None) -> dict:
    """更新工具定义。"""
    item = (await db.execute(select(ToolDefinition).where(ToolDefinition.tool_uid == tool_uid, ToolDefinition.is_deleted == 0))).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="工具不存在", custom_code=10002)
    assert_owner_or_admin(actor, item.owner_id, resource_name="工具")

    updates = payload.model_dump(exclude_unset=True)
    is_shared = updates.pop("is_shared", None)
    if is_shared is True:
        require_platform_admin(actor, action_desc="设置工具为团队共享")
        item.owner_id = None
    elif is_shared is False:
        if item.is_builtin:
            raise CustomException(status_code=400, detail="系统内置工具不支持取消团队共享", custom_code=10005)
        if item.owner_id is None:
            require_platform_admin(actor, action_desc="取消工具团队共享")
            if actor is not None:
                item.owner_id = actor.id
    if isinstance(updates.get("execution_config_json"), dict):
        raw_img = str(updates["execution_config_json"].get("sandbox_image") or "").strip()
        if raw_img:
            validate_sandbox_image(raw_img)

    for key, value in updates.items():
        setattr(item, key, value.value if hasattr(value, "value") else value)

    await db.commit()
    await db.refresh(item)
    return _serialize_tool(item, actor=actor)


async def delete_tool(db: AsyncSession, tool_uid: str, *, actor: Admin | None = None) -> None:
    """逻辑删除自定义工具（内置工具不可删除）。"""
    item = (await db.execute(select(ToolDefinition).where(ToolDefinition.tool_uid == tool_uid, ToolDefinition.is_deleted == 0))).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="工具不存在", custom_code=10002)
    assert_owner_or_admin(actor, item.owner_id, resource_name="工具")
    if item.is_builtin:
        raise CustomException(status_code=400, detail="系统内置工具不可删除", custom_code=10005)
    item.code = build_deleted_code(item.code, item.id, max_len=64)
    item.is_deleted = 1
    item.is_enabled = False
    await db.commit()


async def test_custom_tool(
    db: AsyncSession,
    tool_uid: str,
    payload: ToolTestRunIn,
    *,
    owner_id: int | None = None,
    actor: Admin | None = None,
) -> dict[str, Any]:
    """在线试运行自定义工具（支持 Python 脚本、Shell 脚本与 HTTP Webhook）。"""
    item = (await db.execute(select(ToolDefinition).where(ToolDefinition.tool_uid == tool_uid, ToolDefinition.is_deleted == 0))).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="工具不存在", custom_code=10002)
    assert_owner_or_admin(actor, item.owner_id, resource_name="工具", allow_shared_none=True)

    exec_cfg = item.execution_config_json or {}
    if item.execution_type in {ToolExecutionType.PYTHON_SCRIPT, ToolExecutionType.SHELL_SCRIPT}:
        script_content = str(exec_cfg.get("script_content") or "")
        allowed_env = exec_cfg.get("allowed_env") if isinstance(exec_cfg.get("allowed_env"), dict) else None
        sandbox_mode = (payload.sandbox_mode or str(exec_cfg.get("sandbox_mode") or "")).strip() or None
        sandbox_image = str(exec_cfg.get("sandbox_image") or "").strip() or None
        res = await execute_script_tool(
            execution_type=item.execution_type,
            script_content=script_content,
            arguments=payload.arguments or {},
            timeout_seconds=int(item.timeout_seconds or 30),
            allowed_env=allowed_env,
            sandbox_mode=sandbox_mode,
            sandbox_image=sandbox_image,
            owner_id=owner_id,
            source_type="tool_test",
            target_name=item.code,
        )
        out = res.to_dict()
        out["tool_uid"] = item.tool_uid
        out["code"] = item.code
        out["execution_type"] = item.execution_type
        return out

    if item.execution_type == ToolExecutionType.HTTP_WEBHOOK:
        url_tpl = str(exec_cfg.get("url") or "").strip()
        parsed = urlparse(url_tpl)
        if not url_tpl or parsed.scheme not in {"http", "https"}:
            raise CustomException(status_code=400, detail="HTTP 工具未配置合法 URL", custom_code=10005)
        method = str(exec_cfg.get("method") or "POST").upper()
        if method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
            method = "POST"
        headers = {str(k): str(v) for k, v in (exec_cfg.get("headers") or {}).items()} if isinstance(exec_cfg.get("headers"), dict) else {}
        args = dict(payload.arguments or {})
        used: set[str] = set()

        def _repl(m: re.Match[str]) -> str:
            k = m.group(1)
            if k in args:
                used.add(k)
                return quote(str(args[k]), safe="")
            return m.group(0)

        final_url = _URL_TEMPLATE_RE.sub(_repl, url_tpl)
        remaining = {k: v for k, v in args.items() if k not in used}
        req_kwargs: dict[str, Any] = {"headers": headers}
        if method in {"GET", "DELETE"}:
            if remaining:
                req_kwargs["params"] = remaining
        elif remaining:
            req_kwargs["json"] = remaining

        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=float(max(int(item.timeout_seconds or 30), 1))) as client:
                resp = await client.request(method, final_url, **req_kwargs)
            body = (resp.text or "")[:16000]
            return {
                "ok": resp.status_code < 400,
                "tool_uid": item.tool_uid,
                "code": item.code,
                "execution_type": item.execution_type,
                "sandbox_mode": "http",
                "exit_code": resp.status_code,
                "duration_ms": int((time.perf_counter() - started) * 1000),
                "timed_out": False,
                "truncated": len(resp.text or "") > 16000,
                "stdout": body,
                "stderr": "" if resp.status_code < 400 else json.dumps({"status_code": resp.status_code, "url": final_url}, ensure_ascii=False),
                "error_message": None if resp.status_code < 400 else f"HTTP 状态码 {resp.status_code}",
            }
        except Exception as exc:
            return {
                "ok": False,
                "tool_uid": item.tool_uid,
                "code": item.code,
                "execution_type": item.execution_type,
                "sandbox_mode": "http",
                "exit_code": None,
                "duration_ms": int((time.perf_counter() - started) * 1000),
                "timed_out": isinstance(exc, httpx.TimeoutException),
                "truncated": False,
                "stdout": "",
                "stderr": str(exc)[:500],
                "error_message": f"HTTP 调用失败（{type(exc).__name__}）：{str(exc)[:200]}",
            }

    raise CustomException(status_code=400, detail=f"工具类型 {item.execution_type} 不支持在线试运行", custom_code=10005)


async def list_mcp_servers(
    db: AsyncSession,
    *,
    q: str | None = None,
    page: int = DEFAULT_PAGE,
    page_size: int = DEFAULT_PAGE_SIZE,
    actor: Admin | None = None,
) -> dict[str, Any]:
    """分页查询未删除 MCP Server。"""
    stmt = select(McpServer).where(McpServer.is_deleted == 0)
    if actor is not None and not is_platform_admin(actor):
        stmt = stmt.where(or_(McpServer.owner_id == actor.id, McpServer.owner_id.is_(None)))
    keyword = (q or "").strip()
    if keyword:
        pat = f"%{keyword}%"
        stmt = stmt.where(
            or_(
                McpServer.name.ilike(pat),
                McpServer.code.ilike(pat),
                McpServer.description.ilike(pat),
            )
        )
    stmt = stmt.order_by(McpServer.create_time.desc(), McpServer.id.desc())
    rows, total, safe_page, safe_size = await paginate_scalars(db, stmt, page=page, page_size=page_size)
    return build_page_result([_serialize_mcp(r, actor=actor) for r in rows], total=total, page=safe_page, page_size=safe_size)


async def create_mcp_server(db: AsyncSession, payload: McpServerCreateIn, owner_id: int, *, actor: Admin | None = None) -> dict:
    """注册新的 MCP Server（仅平台管理员可设为团队共享）。"""
    resolved_owner_id = resolve_resource_owner_id(actor, owner_id, payload.is_shared)
    dup = (await db.execute(select(McpServer).where(McpServer.code == payload.code, McpServer.is_deleted == 0))).scalars().first()
    if dup:
        raise CustomException(status_code=400, detail=f"MCP 编码 {payload.code} 已存在", custom_code=10003)

    if payload.transport_type == McpTransportType.STDIO:
        try:
            validate_stdio_mcp_command(payload.command_json)
        except ValueError as exc:
            raise CustomException(status_code=400, detail=str(exc), custom_code=10005) from exc

    item = McpServer(
        mcp_uid=f"mcp_{shortuuid.uuid()[:16]}",
        code=payload.code.strip(),
        name=payload.name.strip(),
        description=payload.description,
        transport_type=payload.transport_type.value,
        endpoint_url=payload.endpoint_url.strip() if payload.endpoint_url else None,
        command_json=payload.command_json,
        auth_type=payload.auth_type.value,
        auth_config_encrypted=encrypt_secret(payload.auth_config_raw) if payload.auth_config_raw else None,
        auth_config_masked=mask_secret(payload.auth_config_raw) if payload.auth_config_raw else None,
        timeout_seconds=payload.timeout_seconds,
        health_state=McpHealthState.UNKNOWN,
        cached_tools_json=[],
        default_requires_approval=payload.default_requires_approval,
        allow_auto_match=payload.allow_auto_match,
        is_enabled=payload.is_enabled,
        owner_id=resolved_owner_id,
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return _serialize_mcp(item, actor=actor)


async def update_mcp_server(
    db: AsyncSession,
    mcp_uid: str,
    payload: McpServerUpdateIn,
    *,
    actor: Admin | None = None,
) -> dict:
    """更新 MCP Server 配置（变更服务端点或传输协议时必须重填鉴权凭据）。"""
    item = (await db.execute(select(McpServer).where(McpServer.mcp_uid == mcp_uid, McpServer.is_deleted == 0))).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="MCP Server 不存在", custom_code=10002)
    assert_owner_or_admin(actor, item.owner_id, resource_name="MCP Server")

    data = payload.model_dump(exclude_unset=True)
    is_shared = data.pop("is_shared", None)
    if is_shared is True:
        require_platform_admin(actor, action_desc="设置 MCP Server 为团队共享")
        item.owner_id = None
    elif is_shared is False and item.owner_id is None:
        require_platform_admin(actor, action_desc="取消 MCP Server 团队共享")
        if actor is not None:
            item.owner_id = actor.id
    raw_auth = data.pop("auth_config_raw", None)
    next_transport = data.get("transport_type", item.transport_type)
    next_transport_val = next_transport.value if hasattr(next_transport, "value") else str(next_transport)
    next_command_json = data.get("command_json", item.command_json)
    if next_transport_val == McpTransportType.STDIO:
        try:
            validate_stdio_mcp_command(next_command_json)
        except ValueError as exc:
            raise CustomException(status_code=400, detail=str(exc), custom_code=10005) from exc

    has_stored_auth = bool(item.auth_config_encrypted)
    replacing_auth = bool(raw_auth is not None and raw_auth.strip())
    old_endpoint = (item.endpoint_url or "").strip().rstrip("/")
    next_endpoint = (data["endpoint_url"] or "").strip().rstrip("/") if "endpoint_url" in data else old_endpoint
    if has_stored_auth and not replacing_auth and (next_endpoint != old_endpoint or next_transport_val != str(item.transport_type or "")):
        raise CustomException(
            status_code=400,
            detail="修改 MCP 服务端点或传输协议时必须重新填写鉴权凭据，防止既有凭据发往新端点",
            custom_code=10005,
        )

    if replacing_auth and raw_auth is not None:
        item.auth_config_encrypted = encrypt_secret(raw_auth.strip())
        item.auth_config_masked = mask_secret(raw_auth.strip())

    for key, value in data.items():
        setattr(item, key, value.value if hasattr(value, "value") else value)

    await db.commit()
    await db.refresh(item)
    return _serialize_mcp(item, actor=actor)


async def delete_mcp_server(db: AsyncSession, mcp_uid: str, *, actor: Admin | None = None) -> None:
    """逻辑删除 MCP Server。"""
    item = (await db.execute(select(McpServer).where(McpServer.mcp_uid == mcp_uid, McpServer.is_deleted == 0))).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="MCP Server 不存在", custom_code=10002)
    assert_owner_or_admin(actor, item.owner_id, resource_name="MCP Server")
    item.code = build_deleted_code(item.code, item.id, max_len=64)
    item.is_deleted = 1
    item.is_enabled = False
    await db.commit()


async def test_mcp_server(db: AsyncSession, mcp_uid: str, *, actor: Admin | None = None) -> dict:
    """通过真实 MCP 协议探测连通性、同步工具目录快照并更新健康状态。"""
    item = (await db.execute(select(McpServer).where(McpServer.mcp_uid == mcp_uid, McpServer.is_deleted == 0))).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="MCP Server 不存在", custom_code=10002)
    assert_owner_or_admin(actor, item.owner_id, resource_name="MCP Server")

    result = await probe_and_sync_mcp_server(item)
    item.last_health_check_at = shanghai_now(naive=True)
    item.health_state = result["health_state"]
    if result["ok"]:
        item.cached_tools_json = result.get("tools") or []
    await db.commit()
    return {
        "ok": result["ok"],
        "health_state": item.health_state,
        "message": result["message"],
        "tool_count": len(result.get("tools") or []),
        "tools": result.get("tools") or [],
    }
