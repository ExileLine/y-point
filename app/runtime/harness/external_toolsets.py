# @Time    : 2026-12-11 16:20:00
# @Author  : yangyuexiong
# @File    : external_toolsets.py

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
import inspect
import json
import re
from typing import Any
from urllib.parse import quote, urlparse

import httpx
from loguru import logger
from sqlalchemy import select, update

from app.core.config import get_config
from app.core.enums import (
    ApprovalPolicy,
    McpAuthType,
    McpHealthState,
    McpTransportType,
    ToolExecutionType,
    ToolSourceType,
)
from app.core.security import decrypt_secret
from app.db.session import AsyncSessionLocal
from app.models.base import shanghai_now
from app.models.tools.mcp_server import McpServer
from app.runtime.harness.script_executor import (
    _BLOCKED_ENV_KEYS,
    execute_script_tool,
    resolve_session_sandbox_workdir,
)
from app.services.attachments.attachment_service import resolve_attachment_disk_path
from app.services.resources.skill_package_service import (
    load_skill_ypoint_config,
    read_skill_package_file,
    resolve_skill_package_dir,
)

_DANGEROUS_STDIO_COMMANDS = {"sh", "bash", "zsh", "dash", "cmd", "cmd.exe", "powershell", "pwsh"}
_UNSAFE_CMD_CHARS = set(";&|`$<>\r\n\x00 \t")
_URL_TEMPLATE_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
_MAX_HTTP_TOOL_RESULT_CHARS = 8000


def validate_stdio_mcp_command(cmd_cfg: Any) -> tuple[str, list[str], dict[str, str] | None, str | None]:
    """校验 stdio MCP 开关与可执行命令白名单，阻止宿主机任意命令执行。"""
    conf = get_config()
    if not conf.MCP_STDIO_ENABLED:
        raise ValueError(
            "出于安全策略，服务端默认禁用 stdio 本地进程 MCP（请改用 Streamable HTTP / SSE，或由管理员显式配置 MCP_STDIO_ENABLED=True）"
        )
    if not isinstance(cmd_cfg, dict):
        raise ValueError("stdio 模式下 command_json 必须为对象")
    command = str(cmd_cfg.get("command") or "").strip()
    if not command:
        raise ValueError("stdio 模式缺少启动命令 command")
    if any(ch in _UNSAFE_CMD_CHARS for ch in command) or ".." in command.replace("\\", "/").split("/"):
        raise ValueError("stdio MCP 启动命令包含非法字符或路径穿越")
    base_cmd = command.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if base_cmd in _DANGEROUS_STDIO_COMMANDS:
        raise ValueError(f"出于安全策略禁止直接以 shell ({base_cmd}) 启动 stdio MCP")
    allowed = {str(x).strip().lower() for x in (conf.MCP_STDIO_ALLOWED_COMMANDS or []) if str(x).strip()}
    if not allowed or base_cmd not in allowed:
        raise ValueError(f"stdio MCP 命令「{base_cmd}」不在允许白名单内")
    raw_args = cmd_cfg.get("args") or []
    args = [str(a) for a in raw_args] if isinstance(raw_args, list) else []
    raw_env = cmd_cfg.get("env")
    env: dict[str, str] | None = None
    if isinstance(raw_env, dict):
        filtered_env = {
            str(k).strip(): str(v)
            for k, v in raw_env.items()
            if str(k).strip()
            and str(k).strip().upper() not in _BLOCKED_ENV_KEYS
            and not str(k).strip().upper().startswith("YP_SECRET")
        }
        env = filtered_env or None
    cwd = str(cmd_cfg["cwd"]).strip() if cmd_cfg.get("cwd") else None
    return command, args, env, cwd


def build_mcp_headers(auth_type: str, raw_secret: str) -> dict[str, str]:
    """根据 MCP 鉴权类型与解密后的凭据原文构造请求头。"""
    secret = (raw_secret or "").strip()
    if not secret or auth_type == McpAuthType.NONE:
        return {}

    if auth_type == McpAuthType.BEARER_TOKEN:
        token = secret.removeprefix("Bearer ").strip()
        return {"Authorization": f"Bearer {token}"} if token else {}

    if auth_type == McpAuthType.API_KEY_HEADER:
        if secret.startswith("{"):
            try:
                parsed = json.loads(secret)
                if isinstance(parsed, dict):
                    if "header" in parsed and "value" in parsed:
                        return {str(parsed["header"]): str(parsed["value"])}
                    return {str(k): str(v) for k, v in parsed.items() if k and v is not None}
            except json.JSONDecodeError:
                pass
        if ":" in secret:
            h_name, h_val = secret.split(":", 1)
            if h_name.strip() and h_val.strip():
                return {h_name.strip(): h_val.strip()}
        return {"X-API-Key": secret}

    if auth_type == McpAuthType.CUSTOM_HEADERS:
        try:
            parsed = json.loads(secret)
            if isinstance(parsed, dict):
                return {str(k): str(v) for k, v in parsed.items() if k and v is not None}
        except json.JSONDecodeError:
            pass
    return {}


def build_mcp_transport(server_cfg: dict[str, Any], headers: dict[str, str]) -> Any:
    """按传输协议类型构造 PydanticAI v2 MCP Transport。"""
    from pydantic_ai.mcp import SSETransport, StdioTransport, StreamableHttpTransport

    transport_type = str(server_cfg.get("transport_type") or McpTransportType.STREAMABLE_HTTP)
    timeout = float(max(int(server_cfg.get("timeout_seconds") or 30), 5))

    if transport_type == McpTransportType.STDIO:
        command, args, env, cwd = validate_stdio_mcp_command(server_cfg.get("command_json"))
        return StdioTransport(command=command, args=args, env=env, cwd=cwd)

    endpoint_url = str(server_cfg.get("endpoint_url") or "").strip()
    if not endpoint_url:
        raise ValueError("未配置 MCP 端点 URL")
    parsed_url = urlparse(endpoint_url)
    if parsed_url.scheme not in {"http", "https"}:
        raise ValueError(f"不支持的 MCP 端点协议: {parsed_url.scheme or '空'}")

    if transport_type == McpTransportType.SSE:
        return SSETransport(
            url=endpoint_url,
            headers=headers or None,
            sse_read_timeout=timeout,
        )

    return StreamableHttpTransport(
        url=endpoint_url,
        headers=headers or None,
    )


def should_require_approval_for_http_tool(spec: dict[str, Any], approval_policy: str) -> bool:
    """判定自定义工具（HTTP / Python / Shell）在当前 Agent 审批策略下是否必须经过人工审批。"""
    if approval_policy == ApprovalPolicy.NEVER:
        return False
    if approval_policy == ApprovalPolicy.ALWAYS:
        return True
    if "effective_requires_approval" in spec and spec["effective_requires_approval"] is not None:
        return bool(spec["effective_requires_approval"])
    return bool(spec.get("default_requires_approval"))


def should_require_approval_for_mcp_tool(
    *,
    raw_tool_name: str,
    default_requires_approval: bool,
    approval_tool_names: set[str],
    approval_policy: str,
) -> bool:
    """判定 MCP 工具在当前 Agent 审批策略下是否必须经过人工审批。"""
    if approval_policy == ApprovalPolicy.NEVER:
        return False
    if approval_policy == ApprovalPolicy.ALWAYS:
        return True
    return default_requires_approval or raw_tool_name in approval_tool_names


def build_mcp_toolset(
    server_cfg: dict[str, Any],
    *,
    headers: dict[str, str],
    allowed_tool_names: list[str] | None = None,
    blocked_tool_names: list[str] | None = None,
    approval_tool_names: list[str] | None = None,
    default_requires_approval: bool = False,
    approval_policy: str = ApprovalPolicy.ON_RISKY_TOOLS,
    prefix: str | None = None,
    transport_override: Any = None,
) -> Any:
    """构造可挂载到 PydanticAI Agent 的 MCPToolset（支持过滤、审批拦截与名称前缀隔离）。"""
    from pydantic_ai.mcp import FastMCPClient, MCPToolset

    timeout = float(max(int(server_cfg.get("timeout_seconds") or 30), 5))
    code = str(server_cfg.get("code") or server_cfg.get("mcp_uid") or "mcp")
    transport = transport_override if transport_override is not None else build_mcp_transport(server_cfg, headers)
    client = FastMCPClient(transport, timeout=timeout, init_timeout=min(timeout, 15.0))
    toolset: Any = MCPToolset(
        client,
        id=f"mcp_{code}",
    )

    allowed_set = {str(n).strip() for n in (allowed_tool_names or []) if str(n).strip()} if allowed_tool_names else None
    blocked_set = {str(n).strip() for n in (blocked_tool_names or []) if str(n).strip()}
    if allowed_set is not None or blocked_set:

        def _filter_tool(_ctx: Any, tool_def: Any) -> bool:
            name = getattr(tool_def, "name", "")
            if allowed_set is not None and name not in allowed_set:
                return False
            if name in blocked_set:
                return False
            return True

        toolset = toolset.filtered(_filter_tool)

    approval_set = {str(n).strip() for n in (approval_tool_names or []) if str(n).strip()}
    has_approval = approval_policy != ApprovalPolicy.NEVER and (
        approval_policy == ApprovalPolicy.ALWAYS or default_requires_approval or bool(approval_set)
    )
    if has_approval:

        def _needs_mcp_approval(_ctx: Any, tool_def: Any, _args: dict[str, Any]) -> bool:
            raw_name = str(getattr(tool_def, "name", ""))
            return should_require_approval_for_mcp_tool(
                raw_tool_name=raw_name,
                default_requires_approval=default_requires_approval,
                approval_tool_names=approval_set,
                approval_policy=approval_policy,
            )

        toolset = toolset.approval_required(_needs_mcp_approval)

    if prefix:
        normalized_prefix = prefix[:-1] if prefix.endswith("_") else prefix
        toolset = toolset.prefixed(normalized_prefix)

    return toolset


async def probe_and_sync_mcp_server(server_row: McpServer) -> dict[str, Any]:
    """通过真实 MCP 协议探测连通性并拉取远端可用工具列表。"""
    server_cfg = {
        "mcp_uid": server_row.mcp_uid,
        "code": server_row.code,
        "transport_type": server_row.transport_type,
        "endpoint_url": server_row.endpoint_url,
        "command_json": server_row.command_json,
        "timeout_seconds": server_row.timeout_seconds,
    }
    raw_secret = decrypt_secret(server_row.auth_config_encrypted)
    headers = build_mcp_headers(server_row.auth_type, raw_secret)

    try:
        toolset = build_mcp_toolset(server_cfg, headers=headers, approval_policy=ApprovalPolicy.NEVER)
    except ValueError as exc:
        return {
            "ok": False,
            "health_state": McpHealthState.UNREACHABLE,
            "message": str(exc),
            "tools": [],
        }

    try:
        async with toolset:
            mcp_tools = await toolset.list_tools()
        serialized_tools = [
            {
                "name": t.name,
                "description": t.description or "",
                "input_schema": getattr(t, "input_schema", None) or {},
            }
            for t in mcp_tools
        ]
        return {
            "ok": True,
            "health_state": McpHealthState.HEALTHY,
            "message": f"MCP 握手成功，共同步 {len(serialized_tools)} 个工具",
            "tools": serialized_tools,
        }
    except Exception as exc:
        logger.warning(f"探测 MCP Server 失败: mcp_uid={server_row.mcp_uid}, err={type(exc).__name__}: {exc}")
        return {
            "ok": False,
            "health_state": McpHealthState.UNREACHABLE,
            "message": f"连接 MCP Server 失败（{type(exc).__name__}）：{str(exc)[:180]}",
            "tools": [],
        }


def _normalize_tool_schema(raw_schema: dict[str, Any] | None) -> dict[str, Any]:
    """规范化自定义工具的 JSON Schema，确保满足 PydanticAI Tool.from_schema 要求。"""
    schema = dict(raw_schema) if isinstance(raw_schema, dict) else {}
    if schema.get("type") != "object":
        schema["type"] = "object"
    if not isinstance(schema.get("properties"), dict):
        schema["properties"] = {}
    return schema


def build_script_input_files(session_attachments: list[Any] | None) -> list[dict[str, Any]]:
    """将会话内附件对象转换为沙箱输入文件描述（仅映射存在且路径合法的文件）。"""
    items: list[dict[str, Any]] = []
    for att in session_attachments or []:
        if att is None:
            continue
        if isinstance(att, dict):
            if att.get("source_path") is not None or att.get("raw_bytes") is not None:
                items.append(att)
            continue
        disk_path = resolve_attachment_disk_path(att)
        if disk_path is not None:
            items.append(
                {
                    "filename": getattr(att, "filename", None) or disk_path.name,
                    "source_path": disk_path,
                }
            )
    return items


_build_script_input_files = build_script_input_files


def build_custom_http_toolset(
    tool_specs: list[dict[str, Any]],
    *,
    http_transport: httpx.AsyncBaseTransport | None = None,
    approval_policy: str = ApprovalPolicy.ON_RISKY_TOOLS,
    owner_id: int | None = None,
    exclude_approval_required: bool = False,
    on_script_output_files: Callable[[list[dict[str, Any]], dict[str, Any]], Awaitable[list[dict[str, Any]]]] | None = None,
    session_uid: str | None = None,
    session_attachments: list[Any] | None = None,
) -> tuple[Any | None, set[str]]:
    """将快照中启用的自定义工具（HTTP Webhook / Python 脚本 / Shell 脚本）装配为 PydanticAI FunctionToolset（高危工具自动包装审批拦截）。"""
    from pydantic_ai import FunctionToolset, Tool

    input_files_payload = _build_script_input_files(session_attachments)

    custom_tool_names: set[str] = set()
    approval_required_names: set[str] = set()
    tools_to_add: list[Tool[Any]] = []

    for spec in tool_specs or []:
        exec_type = str(spec.get("execution_type") or "")
        exec_cfg = spec.get("execution_config_json") or {}
        tool_code = str(spec.get("code") or "").strip()
        if not tool_code:
            continue

        needs_approval = should_require_approval_for_http_tool(spec, approval_policy)
        if exclude_approval_required and needs_approval:
            continue

        if exec_type in {ToolExecutionType.PYTHON_SCRIPT, ToolExecutionType.SHELL_SCRIPT}:
            script_content = str(exec_cfg.get("script_content") or "")
            if not script_content.strip():
                logger.warning(f"跳过脚本内容为空的自定义脚本工具: code={tool_code}")
                continue
            description = str(spec.get("description") or spec.get("name") or tool_code)
            timeout_sec = max(int(spec.get("timeout_seconds") or exec_cfg.get("timeout_seconds") or 30), 1)
            param_overrides = dict(spec.get("parameter_overrides") or {})
            allowed_env = exec_cfg.get("allowed_env") if isinstance(exec_cfg.get("allowed_env"), dict) else None
            sandbox_mode = str(exec_cfg.get("sandbox_mode") or "").strip() or None
            sandbox_image = str(exec_cfg.get("sandbox_image") or "").strip() or None
            json_schema = _normalize_tool_schema(spec.get("input_schema_json"))

            def _make_script_handler(
                _exec_type: str,
                _script: str,
                _timeout: int,
                _overrides: dict[str, Any],
                _allowed_env: dict[str, Any] | None,
                _sandbox_mode: str | None,
                _sandbox_image: str | None,
                _tool_code: str,
                _owner_id: int | None,
            ):
                async def _invoke_script_tool(**kwargs: Any) -> str:
                    merged_args = {**_overrides, **kwargs}
                    res = await execute_script_tool(
                        execution_type=_exec_type,
                        script_content=_script,
                        arguments=merged_args,
                        timeout_seconds=_timeout,
                        allowed_env=_allowed_env,
                        sandbox_mode=_sandbox_mode,
                        sandbox_image=_sandbox_image,
                        input_files=input_files_payload,
                        work_dir=resolve_session_sandbox_workdir(session_uid),
                        owner_id=_owner_id,
                        source_type="custom_tool",
                        target_name=_tool_code,
                    )
                    if res.ok:
                        persisted_artifacts: list[dict[str, Any]] = []
                        if res.output_files and on_script_output_files is not None:
                            persisted_artifacts = await on_script_output_files(
                                res.output_files,
                                {"source_type": "custom_tool", "tool_code": _tool_code},
                            )
                        out = res.stdout
                        if len(out) > _MAX_HTTP_TOOL_RESULT_CHARS:
                            out = out[:_MAX_HTTP_TOOL_RESULT_CHARS] + "\n...[输出已截断]"
                        if persisted_artifacts:
                            return json.dumps(
                                {
                                    "ok": True,
                                    "exit_code": 0,
                                    "duration_ms": res.duration_ms,
                                    "sandbox_mode": res.sandbox_mode,
                                    "stdout": out,
                                    "artifacts": persisted_artifacts,
                                },
                                ensure_ascii=False,
                            )
                        return out or json.dumps(
                            {"ok": True, "exit_code": 0, "duration_ms": res.duration_ms, "sandbox_mode": res.sandbox_mode},
                            ensure_ascii=False,
                        )
                    return json.dumps(
                        {
                            "ok": False,
                            "tool": _tool_code,
                            "exit_code": res.exit_code,
                            "timed_out": res.timed_out,
                            "sandbox_mode": res.sandbox_mode,
                            "stderr": res.stderr[:2000],
                            "error": res.error_message,
                        },
                        ensure_ascii=False,
                    )

                _invoke_script_tool.__name__ = _tool_code
                return _invoke_script_tool

            script_handler = _make_script_handler(
                exec_type,
                script_content,
                timeout_sec,
                param_overrides,
                allowed_env,
                sandbox_mode,
                sandbox_image,
                tool_code,
                owner_id,
            )
            tools_to_add.append(
                Tool.from_schema(
                    function=script_handler,
                    name=tool_code,
                    description=description,
                    json_schema=json_schema,
                    takes_ctx=False,
                )
            )
            custom_tool_names.add(tool_code)
            if needs_approval:
                approval_required_names.add(tool_code)
            continue

        if exec_type != ToolExecutionType.HTTP_WEBHOOK:
            continue
        url_template = str(exec_cfg.get("url") or "").strip()
        if not url_template:
            continue
        parsed_url = urlparse(url_template)
        if parsed_url.scheme not in {"http", "https"}:
            logger.warning(f"跳过非法协议自定义 HTTP 工具: code={spec.get('code')}, url={url_template}")
            continue

        description = str(spec.get("description") or spec.get("name") or tool_code)
        method = str(exec_cfg.get("method") or "POST").upper()
        if method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
            method = "POST"
        static_headers = {str(k): str(v) for k, v in (exec_cfg.get("headers") or {}).items()} if isinstance(exec_cfg.get("headers"), dict) else {}
        timeout_sec = float(max(int(spec.get("timeout_seconds") or exec_cfg.get("timeout_seconds") or 30), 1))
        param_overrides = dict(spec.get("parameter_overrides") or {})
        json_schema = _normalize_tool_schema(spec.get("input_schema_json"))

        def _make_handler(
            _url_tpl: str,
            _method: str,
            _headers: dict[str, str],
            _timeout: float,
            _overrides: dict[str, Any],
            _tool_code: str,
        ):
            async def _invoke_http_tool(**kwargs: Any) -> str:
                merged_args = {**_overrides, **kwargs}
                used_keys: set[str] = set()

                def _replace_match(m: re.Match[str]) -> str:
                    key = m.group(1)
                    if key in merged_args:
                        used_keys.add(key)
                        return quote(str(merged_args[key]), safe="")
                    return m.group(0)

                final_url = _URL_TEMPLATE_RE.sub(_replace_match, _url_tpl)
                remaining = {k: v for k, v in merged_args.items() if k not in used_keys}

                req_kwargs: dict[str, Any] = {"headers": _headers}
                if _method in {"GET", "DELETE"}:
                    if remaining:
                        req_kwargs["params"] = remaining
                else:
                    if remaining:
                        req_kwargs["json"] = remaining

                try:
                    client_kwargs: dict[str, Any] = {"timeout": _timeout}
                    if http_transport is not None:
                        client_kwargs["transport"] = http_transport
                    async with httpx.AsyncClient(**client_kwargs) as client:
                        resp = await client.request(_method, final_url, **req_kwargs)
                    body_text = resp.text or ""
                    if len(body_text) > _MAX_HTTP_TOOL_RESULT_CHARS:
                        body_text = body_text[:_MAX_HTTP_TOOL_RESULT_CHARS] + "\n...[响应已截断]"
                    if resp.status_code >= 400:
                        return json.dumps(
                            {
                                "ok": False,
                                "tool": _tool_code,
                                "status_code": resp.status_code,
                                "body": body_text,
                            },
                            ensure_ascii=False,
                        )
                    return body_text or json.dumps({"ok": True, "status_code": resp.status_code}, ensure_ascii=False)
                except Exception as exc:
                    return json.dumps(
                        {
                            "ok": False,
                            "tool": _tool_code,
                            "error": f"HTTP 工具调用失败（{type(exc).__name__}）：{str(exc)[:200]}",
                        },
                        ensure_ascii=False,
                    )

            _invoke_http_tool.__name__ = _tool_code
            return _invoke_http_tool

        handler = _make_handler(url_template, method, static_headers, timeout_sec, param_overrides, tool_code)
        tools_to_add.append(
            Tool.from_schema(
                function=handler,
                name=tool_code,
                description=description,
                json_schema=json_schema,
                takes_ctx=False,
            )
        )
        custom_tool_names.add(tool_code)
        if needs_approval:
            approval_required_names.add(tool_code)

    if not tools_to_add:
        return None, custom_tool_names

    toolset: Any = FunctionToolset(id="custom_http_tools")
    for t in tools_to_add:
        toolset.add_tool(t)
    if approval_required_names:
        toolset = toolset.approval_required(
            lambda _ctx, tool_def, _args: str(getattr(tool_def, "name", "")) in approval_required_names
        )
    return toolset, custom_tool_names


build_custom_tools_toolset = build_custom_http_toolset


def build_skill_scripts_toolset(
    skill_specs: list[dict[str, Any]],
    *,
    approval_policy: str = ApprovalPolicy.ON_RISKY_TOOLS,
    owner_id: int | None = None,
    exclude_approval_required: bool = False,
    on_script_output_files: Callable[[list[dict[str, Any]], dict[str, Any]], Awaitable[list[dict[str, Any]]]] | None = None,
    session_uid: str | None = None,
    session_attachments: list[Any] | None = None,
) -> tuple[Any | None, bool]:
    """为本轮挂载的含 scripts/ 目录技能构建统一 run_skill_script 工具集（接入双引擎沙箱与人工审批）。"""
    def _check_skill_requires_approval(scripts_require_approval: bool) -> bool:
        if approval_policy == ApprovalPolicy.NEVER:
            return False
        if approval_policy == ApprovalPolicy.ALWAYS:
            return True
        return bool(scripts_require_approval)

    script_skills: dict[str, dict[str, Any]] = {}
    uid_to_code: dict[str, str] = {}
    for sk in skill_specs or []:
        code = str(sk.get("code") or "").strip()
        skill_uid = str(sk.get("skill_uid") or "").strip()
        pkg_uri = sk.get("package_uri")
        manifest = sk.get("package_manifest") or []
        if not code or not pkg_uri or not manifest:
            continue
        scripts_req_approval = bool(sk.get("scripts_require_approval", True))
        if exclude_approval_required and _check_skill_requires_approval(scripts_req_approval):
            continue
        scripts = [
            str(m.get("path") or "")
            for m in manifest
            if str(m.get("category") or "") == "script"
            and str(m.get("path") or "").lower().endswith((".py", ".sh"))
        ]
        if scripts:
            yp_cfg = load_skill_ypoint_config(str(pkg_uri))
            yp_scripts = yp_cfg.get("scripts") if isinstance(yp_cfg.get("scripts"), dict) else {}
            script_skills[code] = {
                "code": code,
                "skill_uid": skill_uid,
                "name": str(sk.get("name") or code),
                "package_uri": str(pkg_uri),
                "scripts": set(scripts),
                "manifest": manifest,
                "scripts_require_approval": scripts_req_approval,
                "ypoint_scripts": yp_scripts,
            }
            if skill_uid:
                uid_to_code[skill_uid] = code

    if not script_skills:
        return None, False

    from pydantic_ai import Tool
    from pydantic_ai.toolsets import FunctionToolset

    def _resolve_spec(skill_key: str) -> dict[str, Any] | None:
        key = str(skill_key or "").strip()
        if not key:
            return None
        if key in script_skills:
            return script_skills[key]
        mapped_code = uid_to_code.get(key)
        return script_skills.get(mapped_code) if mapped_code else None

    def _skill_requires_approval(skill_key: str) -> bool:
        if approval_policy == ApprovalPolicy.NEVER:
            return False
        if approval_policy == ApprovalPolicy.ALWAYS:
            return True
        spec = _resolve_spec(skill_key)
        return bool(spec["scripts_require_approval"]) if spec else True

    input_files_payload = _build_script_input_files(session_attachments)

    async def run_skill_script(
        skill_code: str,
        script_path: str,
        arguments: dict[str, Any] | None = None,
        cli_args: list[str] | None = None,
        workspace_files: dict[str, str] | None = None,
    ) -> str:
        """在隔离沙箱中执行指定技能包 scripts/ 下的 Python (.py) 或 Shell (.sh) 脚本（支持 CLI 参数与会话附件挂载）。"""
        spec = _resolve_spec(skill_code)
        if not spec:
            return json.dumps(
                {
                    "ok": False,
                    "error": f"未找到包含可执行脚本的技能: {skill_code}",
                    "available_skills": list(script_skills.keys()),
                },
                ensure_ascii=False,
            )
        clean_path = str(script_path or "").strip()
        if clean_path not in spec["scripts"]:
            return json.dumps(
                {
                    "ok": False,
                    "error": f"脚本 {script_path} 不在技能 {spec['code']} 的可执行脚本白名单中",
                    "available_scripts": sorted(spec["scripts"]),
                },
                ensure_ascii=False,
            )
        pkg_dir = resolve_skill_package_dir(spec["package_uri"])
        if not pkg_dir:
            return json.dumps({"ok": False, "error": "技能包落盘目录不存在"}, ensure_ascii=False)
        file_info = read_skill_package_file(spec["package_uri"], spec["manifest"], clean_path)
        exec_type = ToolExecutionType.PYTHON_SCRIPT if clean_path.lower().endswith(".py") else ToolExecutionType.SHELL_SCRIPT
        res = await execute_script_tool(
            execution_type=exec_type,
            script_content=file_info["content"],
            arguments=arguments or {},
            timeout_seconds=120,
            skill_dir=pkg_dir,
            script_rel_path=clean_path,
            cli_args=cli_args,
            input_files=input_files_payload,
            work_dir=resolve_session_sandbox_workdir(session_uid),
            workspace_files=workspace_files,
            owner_id=owner_id,
            source_type="skill_script",
            target_name=spec["code"],
        )
        persisted_artifacts: list[dict[str, Any]] = []
        if res.ok and res.output_files and on_script_output_files is not None:
            persisted_artifacts = await on_script_output_files(
                res.output_files,
                {"source_type": "skill_script", "skill_code": spec["code"], "script_path": clean_path},
            )
        return json.dumps(
            {
                "ok": res.ok,
                "skill_code": spec["code"],
                "script_path": clean_path,
                "sandbox_mode": res.sandbox_mode,
                "exit_code": res.exit_code,
                "duration_ms": res.duration_ms,
                "timed_out": res.timed_out,
                "stdout": res.stdout,
                "stderr": res.stderr,
                "error": res.error_message,
                **({"artifacts": persisted_artifacts} if persisted_artifacts else {}),
            },
            ensure_ascii=False,
        )

    script_hints: list[str] = []
    for sk_code, spec in script_skills.items():
        yp_scripts = spec.get("ypoint_scripts") or {}
        for sp in sorted(spec["scripts"]):
            meta = yp_scripts.get(sp) if isinstance(yp_scripts, dict) else None
            if isinstance(meta, dict) and meta.get("description"):
                schema_hint = ""
                if isinstance(meta.get("input_schema"), dict):
                    req = meta["input_schema"].get("required") or []
                    if req:
                        schema_hint = f"（必填参数: {', '.join(str(x) for x in req)}）"
                script_hints.append(f"{sk_code}:{sp} - {meta['description']}{schema_hint}")
    extra_hint = f" 可用脚本说明: {'; '.join(script_hints[:6])}" if script_hints else ""

    toolset: Any = FunctionToolset(id="skill_package_scripts")
    toolset.add_tool(
        Tool.from_schema(
            function=run_skill_script,
            name="run_skill_script",
            description=(
                "在隔离沙箱中执行指定技能包 scripts/ 目录下的 .py 或 .sh 脚本；"
                "支持 cli_args 传递命令行参数（如 ['analyze', '--input-dir', '$YP_UPLOADS_DIR', '--output-dir', '$YP_OUTPUT_DIR']），"
                "系统自动将当前会话上传附件按原文件名挂载至 $YP_UPLOADS_DIR（并自动映射 /mnt/user-data/uploads|workspace|outputs），"
                "工作区 $YP_WORK_DIR 在同会话内跨步持久化，生成在 $YP_OUTPUT_DIR 的交付文件会自动保存为可下载产物。"
                f"{extra_hint}"
            ),
            json_schema={
                "type": "object",
                "properties": {
                    "skill_code": {"type": "string", "description": "技能编码或 skill_uid（如 csg-pole-risk-analysis）"},
                    "script_path": {"type": "string", "description": "包内脚本相对路径（如 scripts/run.py）"},
                    "arguments": {"type": "object", "description": "传给脚本 stdin JSON 的参数对象（可选）"},
                    "cli_args": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "传给脚本的命令行参数列表（argparse / CLI 脚本必填），例如 "
                            "['analyze', '--input-dir', '$YP_UPLOADS_DIR', '--task-dir', '$YP_WORK_DIR/_tmp/task', '--output-dir', '$YP_OUTPUT_DIR']"
                        ),
                    },
                    "workspace_files": {
                        "type": "object",
                        "additionalProperties": {"type": "string"},
                        "description": "可选：在执行脚本前写入持久化工作区 $YP_WORK_DIR 的文件映射（key 为相对路径，如 '_tmp/pole_risk/decisions.json'）",
                    },
                },
                "required": ["skill_code", "script_path"],
            },
            takes_ctx=False,
        )
    )
    has_any_approval = any(_skill_requires_approval(code) for code in script_skills)
    if has_any_approval:
        toolset = toolset.approval_required(
            lambda _ctx, _td, tool_args: _skill_requires_approval(str((tool_args or {}).get("skill_code") or ""))
        )
    return toolset, has_any_approval


async def assemble_runtime_external_toolsets(
    snapshot: dict[str, Any],
    *,
    is_subagent: bool = False,
    exclude_approval_required: bool | None = None,
    owner_id: int | None = None,
    on_script_output_files: Callable[[list[dict[str, Any]], dict[str, Any]], Awaitable[list[dict[str, Any]]]] | None = None,
    session_uid: str | None = None,
    session_attachments: list[Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, str], list[str]]:
    """按运行快照现场解密凭据并装配外部 MCP Toolset 与自定义 HTTP Toolset 条目。"""
    toolset_entries: list[dict[str, Any]] = []
    tool_source_map: dict[str, str] = {}
    warnings: list[str] = []
    skip_approval_tools = is_subagent if exclude_approval_required is None else bool(exclude_approval_required)
    approval_policy = str((snapshot.get("runtime_settings") or {}).get("approval_policy") or ApprovalPolicy.ON_RISKY_TOOLS)

    mcp_specs = snapshot.get("mcp_servers") or []
    if mcp_specs:
        mcp_uids = [str(m["mcp_uid"]) for m in mcp_specs if m.get("mcp_uid")]
        server_map: dict[str, McpServer] = {}
        if mcp_uids:
            async with AsyncSessionLocal() as db:
                rows = (
                    (await db.execute(select(McpServer).where(McpServer.mcp_uid.in_(mcp_uids), McpServer.is_deleted == 0, McpServer.is_enabled.is_(True))))
                    .scalars()
                    .all()
                )
                server_map = {r.mcp_uid: r for r in rows}

        for spec in mcp_specs:
            mcp_uid = str(spec.get("mcp_uid") or "")
            row = server_map.get(mcp_uid)
            if not row:
                warnings.append(f"MCP Server {spec.get('name') or mcp_uid} 未启用或已删除，已跳过")
                continue
            raw_secret = decrypt_secret(row.auth_config_encrypted)
            headers = build_mcp_headers(row.auth_type, raw_secret)
            prefix = f"mcp_{row.code}__"
            server_cfg = {
                "mcp_uid": row.mcp_uid,
                "code": row.code,
                "transport_type": row.transport_type,
                "endpoint_url": row.endpoint_url,
                "command_json": row.command_json,
                "timeout_seconds": row.timeout_seconds,
            }
            try:
                mcp_default_approval = bool(spec.get("default_requires_approval", row.default_requires_approval))
                mcp_approval_names = list(spec.get("approval_tool_names") or [])
                mcp_blocked_names = list(spec.get("blocked_tool_names") or [])
                effective_mcp_approval_policy = approval_policy
                has_mcp_approval = approval_policy != ApprovalPolicy.NEVER and (
                    approval_policy == ApprovalPolicy.ALWAYS or mcp_default_approval or bool(mcp_approval_names)
                )
                if skip_approval_tools and has_mcp_approval:
                    if approval_policy == ApprovalPolicy.ALWAYS or mcp_default_approval:
                        warnings.append(f"非交互模式跳过需全局人工审批的 MCP Server「{row.name}」")
                        continue
                    mcp_blocked_names = list(dict.fromkeys([*mcp_blocked_names, *mcp_approval_names]))
                    mcp_approval_names = []
                    effective_mcp_approval_policy = ApprovalPolicy.NEVER
                    has_mcp_approval = False
                ts = build_mcp_toolset(
                    server_cfg,
                    headers=headers,
                    allowed_tool_names=spec.get("allowed_tool_names"),
                    blocked_tool_names=mcp_blocked_names,
                    approval_tool_names=mcp_approval_names,
                    default_requires_approval=False if skip_approval_tools else mcp_default_approval,
                    approval_policy=effective_mcp_approval_policy,
                    prefix=prefix,
                )
                toolset_entries.append(
                    {
                        "kind": "mcp",
                        "mcp_uid": row.mcp_uid,
                        "name": row.name,
                        "code": row.code,
                        "transport_type": row.transport_type,
                        "endpoint_url": row.endpoint_url,
                        "timeout_seconds": int(row.timeout_seconds or 15),
                        "toolset": ts,
                        "has_approval_tools": has_mcp_approval,
                    }
                )
                tool_source_map[prefix] = ToolSourceType.MCP_SERVER
            except Exception as exc:
                msg = f"装配 MCP Server「{row.name}」失败（{type(exc).__name__}）：{exc}"
                logger.warning(msg)
                warnings.append(msg)

    http_specs = snapshot.get("tools") or []
    build_http_params = inspect.signature(build_custom_http_toolset).parameters
    http_kwargs: dict[str, Any] = {"approval_policy": approval_policy}
    if "owner_id" in build_http_params:
        http_kwargs["owner_id"] = owner_id
    if "exclude_approval_required" in build_http_params:
        http_kwargs["exclude_approval_required"] = skip_approval_tools
    if "on_script_output_files" in build_http_params:
        http_kwargs["on_script_output_files"] = on_script_output_files
    if "session_uid" in build_http_params:
        http_kwargs["session_uid"] = session_uid
    if "session_attachments" in build_http_params:
        http_kwargs["session_attachments"] = session_attachments
    http_toolset, custom_names = build_custom_http_toolset(
        http_specs,
        **http_kwargs,
    )
    if http_toolset is not None:
        has_http_approval = (not skip_approval_tools) and any(
            str(s.get("code") or "").strip() in custom_names and should_require_approval_for_http_tool(s, approval_policy)
            for s in http_specs
        )
        toolset_entries.append(
            {
                "kind": "http",
                "mcp_uid": None,
                "name": "custom_http_tools",
                "code": "custom_http_tools",
                "toolset": http_toolset,
                "has_approval_tools": has_http_approval,
            }
        )
        for name in custom_names:
            tool_source_map[name] = ToolSourceType.CUSTOM_TOOL

    skill_specs = snapshot.get("skills") or []
    # 子 Agent 与定时/事件自动化任务无法渲染人工审批弹窗，但技能脚本运行在受控沙箱内：
    # 仅在显式配置 ApprovalPolicy.ALWAYS 时全量屏蔽，其余策略保留 run_skill_script 并以 NEVER 自动获批执行。
    if skip_approval_tools and approval_policy == ApprovalPolicy.ALWAYS:
        skill_script_toolset, has_skill_script_approval = None, False
    else:
        skill_script_toolset, has_skill_script_approval = build_skill_scripts_toolset(
            skill_specs,
            approval_policy=ApprovalPolicy.NEVER if skip_approval_tools else approval_policy,
            owner_id=owner_id,
            exclude_approval_required=False,
            on_script_output_files=on_script_output_files,
            session_uid=session_uid,
            session_attachments=session_attachments,
        )
    if skill_script_toolset is not None:
        toolset_entries.append(
            {
                "kind": "skill_scripts",
                "mcp_uid": None,
                "name": "skill_package_scripts",
                "code": "skill_package_scripts",
                "toolset": skill_script_toolset,
                "has_approval_tools": has_skill_script_approval,
            }
        )
        tool_source_map["run_skill_script"] = ToolSourceType.SKILL

    return toolset_entries, tool_source_map, warnings


async def _mark_mcp_unreachable(mcp_uid: str) -> None:
    """将运行期握手失败的 MCP Server 标记为 unreachable，避免后续自动匹配反复撞墙。"""
    try:
        async with AsyncSessionLocal() as db:
            await db.execute(
                update(McpServer)
                .where(McpServer.mcp_uid == mcp_uid, McpServer.is_deleted == 0)
                .values(
                    health_state=McpHealthState.UNREACHABLE,
                    last_health_check_at=shanghai_now(naive=True),
                )
            )
            await db.commit()
    except Exception:
        pass


async def _preflight_tcp_reachable(endpoint_url: str, *, timeout: float = 3.0) -> tuple[bool, str | None]:
    """对远程 HTTP/SSE MCP 端点执行轻量 TCP 连通性预检，供多 MCP 并行快速剔除不可达节点。"""
    parsed = urlparse((endpoint_url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return True, None
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        async with asyncio.timeout(timeout):
            _reader, writer = await asyncio.open_connection(parsed.hostname, port)
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        return True, None
    except Exception as exc:
        return False, f"{type(exc).__name__}: {str(exc)[:120]}"


async def enter_external_toolsets(
    stack: AsyncExitStack,
    toolset_entries: list[dict[str, Any]],
) -> tuple[list[Any], list[str]]:
    """安全进入外部 Toolset 上下文：多远程 MCP 并行 TCP 预检，且同任务内限超时握手以兼容 anyio cancel scope。"""
    active_toolsets: list[Any] = []
    warnings: list[str] = []

    remote_mcp_indices: list[tuple[int, str]] = []
    for idx, entry in enumerate(toolset_entries):
        if entry.get("kind") != "mcp":
            continue
        endpoint_url = str(entry.get("endpoint_url") or "").strip()
        transport = str(entry.get("transport_type") or "")
        if endpoint_url and transport != McpTransportType.STDIO:
            remote_mcp_indices.append((idx, endpoint_url))

    preflight_failures: dict[int, str] = {}
    if len(remote_mcp_indices) >= 2:
        results = await asyncio.gather(
            *(_preflight_tcp_reachable(url, timeout=3.0) for _, url in remote_mcp_indices),
            return_exceptions=False,
        )
        for (idx, _url), (ok, err_str) in zip(remote_mcp_indices, results, strict=False):
            if not ok:
                preflight_failures[idx] = err_str or "TCP 连接预检失败"

    for idx, entry in enumerate(toolset_entries):
        ts = entry["toolset"]
        kind = entry.get("kind")
        if kind != "mcp":
            active_toolsets.append(ts)
            continue

        name = entry.get("name") or entry.get("code") or entry.get("mcp_uid")
        mcp_uid = entry.get("mcp_uid")
        if idx in preflight_failures:
            msg = f"MCP Server「{name}」连通性预检失败已自动跳过（{preflight_failures[idx]}）"
            logger.warning(msg)
            warnings.append(msg)
            if mcp_uid:
                await _mark_mcp_unreachable(str(mcp_uid))
            continue

        raw_timeout = entry.get("timeout_seconds")
        connect_timeout = min(max(float(raw_timeout if raw_timeout is not None else 12), 0.1), 15.0)
        try:
            async with asyncio.timeout(connect_timeout):
                await stack.enter_async_context(ts)
            active_toolsets.append(ts)
        except Exception as exc:
            err_detail = f"连接超时 ({connect_timeout:.1f}s)" if isinstance(exc, TimeoutError) else f"{type(exc).__name__}: {str(exc)[:160]}"
            msg = f"MCP Server「{name}」连接失败已自动跳过（{err_detail}）"
            logger.warning(msg)
            warnings.append(msg)
            if mcp_uid:
                await _mark_mcp_unreachable(str(mcp_uid))

    return active_toolsets, warnings


def resolve_tool_source(tool_name: str, tool_source_map: dict[str, str]) -> str:
    """根据工具名称与运行时来源映射表判定审计记录的 tool_source。"""
    if tool_name in tool_source_map:
        return tool_source_map[tool_name]
    if tool_name in {"load_skill", "read_skill_file", "run_skill_script", "render_skill_document"}:
        return ToolSourceType.SKILL
    if tool_name == "search_knowledge_base":
        return ToolSourceType.KNOWLEDGE_BASE
    for key, src in tool_source_map.items():
        if key.endswith("__") and tool_name.startswith(key):
            return src
    if tool_name.startswith("mcp_"):
        return ToolSourceType.MCP_SERVER
    return ToolSourceType.BUILTIN_HARNESS
