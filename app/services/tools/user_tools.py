# -*- coding: utf-8 -*-
# @Time    : 2026-11-02 14:52:58
# @Author  : yangyuexiong
# @File    : user_tools.py

"""用户 Tool 版本校验、可见性及运行快照。"""

import ast
from collections import Counter
import hashlib
import json
import re

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import (
    McpTransport,
    RecoveryPolicy,
    RunState,
    ScriptLanguage,
    ToolApprovalMode,
    ToolBlockReason,
    ToolCallability,
    ToolEffect,
    ToolKind,
    Visibility,
)
from app.core.custom_exception import CustomException
from app.models.runs.agent_run import AgentRun
from app.models.mcp.mcp_connection import AgentMcpTool, McpConnection
from app.models.tools.tool import AgentTool, RunTool, UserTool, UserToolVersion
from app.services.agents.agent_mcp import connection_bindings, validate_binding_versions
from app.services.mcp.mcp_access import can_access_tool, can_borrow_credentials, connection_share, connection_valid, require_group_access
from app.services.mcp.mcp_policy import McpApprovalSettings, tool_callability
from app.services.tools.tool_environments import normalize_requirements

TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
MAX_SOURCE_BYTES = 64 * 1024
MAX_SCHEMA_BYTES = 16 * 1024


class ScriptEnvironmentNotReady(CustomException):
    """固定脚本版本的运行镜像或依赖环境尚未就绪。"""


def tool_display_name(tool: UserTool) -> str:
    """返回可读显示名称，兼容既有工具和 Skill 管理的脚本。"""
    return tool.display_name or tool.name


def model_tool_name(tool: UserTool) -> str:
    """生成跨所有者唯一、不会覆盖内置工具的模型可见名称。"""
    return f"user_tool_{tool.id}_{tool.name}"


def tool_name_aliases(tools: list[UserTool], reserved_names: set[str] | frozenset[str]) -> dict[str, str]:
    """仅为本轮唯一且不与注册名称冲突的工具生成自然名称别名。"""
    counts = Counter(tool.name for tool in tools)
    reserved = set(reserved_names) | {model_tool_name(tool) for tool in tools}
    return {tool.name: model_tool_name(tool) for tool in tools if counts[tool.name] == 1 and tool.name not in reserved}


def skill_tool_catalog(tools: list[UserTool], aliases: dict[str, str]) -> str:
    """生成本轮已授权工具名称映射，不将 Skill 描述视为新增授权。"""
    lines = [
        "\n\n## 本轮平台工具映射（由服务端生成）",
        "Skill 中的工具名称或同名 .py/.sh 脚本指向下列已注册 Tool；调用对应模型工具，不要尝试读取或执行不存在的脚本文件。",
        "Skill 的 allowed-tools 和文字描述不会新增工具权限。未列出的工具不可调用；重名时须根据明确的工具 ID/所有者选择，否则请用户澄清。",
    ]
    for tool in tools:
        status = "名称唯一" if tool.name in aliases else "名称冲突，必须明确工具 ID/所有者"
        lines.append(f"- {tool_display_name(tool)}（内部标识={tool.name}，Tool ID={tool.id}，所有者={tool.owner_id}，{status}）→ {model_tool_name(tool)}")
    if not tools:
        lines.append("- 本轮未关联可用的用户 Tool。")
    return "\n".join(lines)


def validate_tool_definition(kind: str, name: str, fields: dict) -> tuple[str, str, bool, str]:
    """校验脚本或 MCP 执行定义，并返回读写属性、审批策略及摘要。"""
    if TOOL_NAME_RE.fullmatch(name) is None:
        raise ValueError("Tool 内部调用标识只能使用小写字母、数字和下划线，且以字母开头")
    schema = fields.get("input_schema")
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise ValueError("Tool 参数结构必须是对象型 JSON Schema（type: object），不能提交示例参数或返回结果")
    if len(json.dumps(schema).encode()) > MAX_SCHEMA_BYTES:
        raise ValueError("Tool 参数结构不能超过 16 KiB")
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise ValueError("Tool 参数 JSON Schema 无效") from exc
    ttl = fields.get("cache_ttl_seconds")
    if ttl is not None and (type(ttl) is not int or not 1 <= ttl <= 300):
        raise ValueError("缓存有效期必须是 1 至 300 秒的整数")
    requirements = normalize_requirements(fields.get("requirements"))
    if requirements and (kind != ToolKind.SCRIPT or fields.get("script_language") != ScriptLanguage.PYTHON):
        raise ValueError("只有 Python 脚本 Tool 可以声明 pip 依赖")
    if kind == ToolKind.SCRIPT:
        if ttl is not None and fields.get("visibility") != Visibility.PRIVATE:
            raise ValueError("独立脚本启用结果缓存时须为私有")
        language, source = fields.get("script_language"), fields.get("source_code")
        if language not in ScriptLanguage or not isinstance(source, str) or not 1 <= len(source.encode()) <= MAX_SOURCE_BYTES:
            raise ValueError("脚本需提供 64 KiB 内的 Python 或 Bash 源码")
        if any(fields.get(key) for key in ("mcp_url", "mcp_connection_id", "mcp_tool_name", "encrypted_credentials")):
            raise ValueError("脚本 Tool 不能包含 MCP 连接配置")
        if language == ScriptLanguage.PYTHON:
            try:
                ast.parse(source)
            except SyntaxError as exc:
                raise ValueError("Python 脚本语法无效") from exc
        effect, approval = ToolEffect.READ, fields.get("requires_approval", False)
        fields["recovery_policy"] = RecoveryPolicy.SAFE
        fields["idempotency_key_field"] = None
    elif kind == ToolKind.MCP:
        remote_name = fields.get("mcp_tool_name")
        if not fields.get("mcp_config") or not isinstance(remote_name, str) or not remote_name or len(remote_name) > 128:
            raise ValueError("MCP Tool 需要连接配置与远端工具名")
        if fields.get("source_code") or fields.get("script_language"):
            raise ValueError("MCP Tool 不能包含脚本源码")
        if fields.get("visibility") == Visibility.PUBLIC and fields.get("encrypted_credentials") and not fields.get("share_credentials"):
            raise ValueError("公开 MCP Tool 需明确授权共享连接凭据")
        effect = fields.get("effect") or ToolEffect.WRITE
        if ttl is not None and (
            effect != ToolEffect.READ
            or fields.get("mcp_connection_id") is None
            or fields["mcp_config"].get("transport") != McpTransport.STREAMABLE_HTTP
            or fields["mcp_config"].get("stateful", True)
        ):
            raise ValueError("MCP 缓存须由连接所有者确认只读，并绑定无状态 HTTP 连接")
        mode = fields.get("approval_mode")
        if mode in (None, ToolApprovalMode.INHERIT):
            mode = fields.get("connection_approval_mode", ToolApprovalMode.WRITES)
            if fields.get("approval_mode") is None and fields.get("requires_approval"):
                mode = ToolApprovalMode.ALWAYS
        approval = mode == ToolApprovalMode.ALWAYS or mode == ToolApprovalMode.WRITES and effect != ToolEffect.READ
        policy = fields.get("recovery_policy") or (RecoveryPolicy.SAFE if effect == ToolEffect.READ else RecoveryPolicy.MANUAL)
        key = fields.get("idempotency_key_field")
        if effect == ToolEffect.READ and policy != RecoveryPolicy.SAFE:
            raise ValueError("只读 MCP 使用 safe 恢复策略")
        if effect == ToolEffect.WRITE and policy not in (RecoveryPolicy.MANUAL, RecoveryPolicy.IDEMPOTENT):
            raise ValueError("外部写 MCP 仅支持人工核对或已声明幂等键的策略")
        if policy == RecoveryPolicy.IDEMPOTENT and (not key or schema.get("properties", {}).get(key, {}).get("type") != "string"):
            raise ValueError("幂等写工具必须声明顶层字符串幂等键参数")
        fields["recovery_policy"] = policy
        if policy != RecoveryPolicy.IDEMPOTENT:
            fields["idempotency_key_field"] = None
    else:
        raise ValueError("Tool 类型不受支持")
    fields["requires_approval"] = bool(approval)
    fields["effect"] = effect
    fields.pop("effect_explicit", None)
    fields.pop("read_only_reason", None)
    fields.pop("connection_approval_mode", None)
    digest = hashlib.sha256(json.dumps(fields, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()
    return effect, kind, approval, digest


def version_fields(body: dict, previous: UserToolVersion | None = None) -> dict:
    """构造新版本的完整执行定义，连接绑定时固定其加密凭据。"""
    keys = (
        "requirements",
        "cache_ttl_seconds",
        "input_schema",
        "script_language",
        "source_code",
        "mcp_url",
        "mcp_connection_id",
        "mcp_connection_version",
        "mcp_config",
        "mcp_tool_name",
        "share_credentials",
        "encrypted_credentials",
        "recovery_policy",
        "idempotency_key_field",
        "requires_approval",
        "approval_mode",
        "effect_source",
        "mcp_annotations",
        "read_confirmation",
    )
    fields = {key: getattr(previous, key) if previous is not None else None for key in keys}
    fields.update({key: value for key, value in body.items() if key in keys})
    if "approval_mode" in body and "requires_approval" in body:
        raise ValueError("审批覆盖与兼容审批开关不能同时提交")
    if "approval_mode" in body:
        fields["approval_mode"] = body["approval_mode"]
    elif "requires_approval" in body:
        fields["approval_mode"] = ToolApprovalMode.ALWAYS if body["requires_approval"] else ToolApprovalMode.WRITES
    elif fields["approval_mode"] is None:
        fields["approval_mode"] = ToolApprovalMode.ALWAYS if fields["requires_approval"] else ToolApprovalMode.INHERIT
    if previous is None and "requires_approval" not in body:
        fields["requires_approval"] = False
    fields["read_only_reason"] = body.get("read_only_reason")
    fields["effect_explicit"] = "effect" in body
    fields["effect"] = body.get("effect", previous.effect if previous is not None else None)
    fields["requirements"] = normalize_requirements(fields.get("requirements"))
    fields["share_credentials"] = bool(fields["share_credentials"])
    fields["visibility"] = body["visibility"]
    return fields


async def selected_tools(db: AsyncSession, tool_ids: list[int], actor_id: int, *, versions: dict[int, int] | None = None) -> list[UserTool]:
    """确认 Agent 可直接关联的工具，明确共享与公开授权均按实际使用者检查。"""
    if len(tool_ids) != len(set(tool_ids)):
        raise CustomException(status_code=400, custom_code=10005, detail="关联的 Tool 不能重复")
    items = list(await db.scalars(select(UserTool).where(UserTool.id.in_(tool_ids)).with_for_update())) if tool_ids else []
    if len(items) != len(tool_ids):
        raise CustomException(status_code=404, custom_code=10002, detail="Tool 不存在或不可用")
    for item in items:
        number = item.current_version if versions is None else versions[item.id]
        version = await db.scalar(select(UserToolVersion).where(UserToolVersion.tool_id == item.id, UserToolVersion.version == number))
        if versions is not None and (
            item.skill_id is not None or (await tool_callability(db, item, version, actor_id))["status"] == ToolCallability.BLOCKED
        ):
            raise CustomException(status_code=409, custom_code=10005, detail=f"工具 #{item.id} 的历史版本不可用")
        if (
            item.is_deleted != 0
            or item.skill_id is not None
            or not item.enabled
            or version is None
            or not version.verified
            or not await can_access_tool(db, item, version, actor_id)
        ):
            raise CustomException(status_code=404, custom_code=10002, detail="Tool 不存在或不可用")
        if not await can_borrow_credentials(db, item, version, actor_id):
            raise CustomException(status_code=409, custom_code=10005, detail=f"工具 #{item.id} 未获凭据借用权限，请所有者授权后再关联")
    return items


async def agent_tool_rows(db: AsyncSession, agent_id: int, *, direct_only: bool = False, include_deleted_tools: bool = False) -> list:
    """展开直接关联与连接选择；相同版本去重，不同版本明确拒绝。"""
    statement = select(AgentTool).where(AgentTool.agent_id == agent_id).order_by(AgentTool.id)
    if not include_deleted_tools:
        statement = statement.join(UserTool, UserTool.id == AgentTool.tool_id).where(UserTool.is_deleted == 0)
    rows = list(await db.scalars(statement))
    if direct_only:
        return rows
    grouped = await connection_bindings(db, agent_id, include_deleted_tools=include_deleted_tools)
    validate_binding_versions({row.tool_id: row.tool_version for row in rows}, grouped)
    merged = {row.tool_id: row for row in rows}
    for row in grouped:
        merged.setdefault(row.tool_id, row)
    return list(merged.values())


async def _select_run_connections(
    db: AsyncSession, agent_id: int, actor_id: int, connection_ids: list[int], shared_agent: bool
) -> tuple[list[AgentTool], list[AgentMcpTool]]:
    """筛选固定工具，允许所有者按授权挂载尚未绑定的连接。"""
    requested = set(connection_ids)
    direct = []
    # 保留已删除工具对应的连接，避免把原有固定子集当成新连接挂载。
    grouped = [row for row in await connection_bindings(db, agent_id, include_deleted_tools=True) if row.connection_id in requested]
    for row in await agent_tool_rows(db, agent_id, direct_only=True, include_deleted_tools=True):
        tool = await db.get(UserTool, row.tool_id)
        if tool is None:
            continue
        if tool.kind != ToolKind.MCP:
            direct.append(row)
            continue
        version = await db.scalar(select(UserToolVersion).where(UserToolVersion.tool_id == row.tool_id, UserToolVersion.version == row.tool_version))
        if version is not None and version.mcp_connection_id in requested:
            grouped.append(AgentMcpTool(connection_id=version.mcp_connection_id, tool_id=row.tool_id, tool_version=row.tool_version))
    unbound = requested - {row.connection_id for row in grouped}
    if shared_agent and unbound:
        raise CustomException(status_code=403, custom_code=10005, detail="共享智能体本轮仅可选择已绑定的 MCP 连接")
    for connection_id in sorted(unbound):
        connection = await db.get(McpConnection, connection_id)
        if connection_valid(None, connection) is not None:
            raise CustomException(status_code=404, custom_code=10002, detail="MCP 连接不存在或不可用")
        share = None if connection.owner_id == actor_id else await connection_share(db, connection_id, actor_id)
        if connection.owner_id != actor_id and share is None:
            raise CustomException(status_code=404, custom_code=10002, detail="MCP 连接不存在或不可用")
        statement = (
            select(UserTool.id, UserToolVersion.version)
            .join(UserToolVersion, (UserToolVersion.tool_id == UserTool.id) & (UserToolVersion.version == UserTool.current_version))
            .where(
                UserTool.owner_id == connection.owner_id,
                UserTool.kind == ToolKind.MCP,
                UserTool.skill_id.is_(None),
                UserTool.is_deleted == 0,
                UserTool.enabled.is_(True),
                UserToolVersion.verified.is_(True),
                UserToolVersion.mcp_connection_id == connection_id,
            )
            .order_by(UserTool.id)
        )
        if share is not None:
            statement = statement.where(UserTool.id.in_(share.tool_ids))
        published = (await db.execute(statement)).all()
        if not published:
            raise CustomException(status_code=409, custom_code=10005, detail="所选 MCP 连接没有已授权且已验证的工具")
        grouped.extend(AgentMcpTool(connection_id=connection_id, tool_id=tool_id, tool_version=version) for tool_id, version in published)
    return direct, grouped


async def shared_run_connection_ids(db: AsyncSession, agent_id: int, actor_id: int) -> list[int]:
    """只展示调用方对固定连接工具拥有分组授权的共享 Agent 连接。"""
    groups = {}
    for row in await connection_bindings(db, agent_id):
        groups.setdefault(row.connection_id, set()).add(row.tool_id)
    direct = (
        await db.execute(
            select(UserToolVersion.mcp_connection_id, AgentTool.tool_id)
            .join(UserToolVersion, (UserToolVersion.tool_id == AgentTool.tool_id) & (UserToolVersion.version == AgentTool.tool_version))
            .join(UserTool, UserTool.id == AgentTool.tool_id)
            .where(AgentTool.agent_id == agent_id, UserToolVersion.mcp_connection_id.is_not(None), UserTool.is_deleted == 0)
        )
    ).all()
    for connection_id, tool_id in direct:
        groups.setdefault(connection_id, set()).add(tool_id)
    allowed = []
    for connection_id, tool_ids in groups.items():
        try:
            for tool_id in tool_ids:
                await require_group_access(db, connection_id, tool_id, actor_id)
        except CustomException:
            continue
        allowed.append(connection_id)
    return sorted(allowed)


async def snapshot_run_tools(
    db: AsyncSession, run_id: str, agent_id: int, actor_id: int, *, connection_ids: list[int] | None = None, shared_agent: bool = False
) -> None:
    """固定明确选择的工具版本；连接选择缺权时返回修复提示，不静默丢弃。"""
    if connection_ids is None:
        rows = await agent_tool_rows(db, agent_id)
        grouped_rows = await connection_bindings(db, agent_id)
    else:
        direct, grouped_rows = await _select_run_connections(db, agent_id, actor_id, connection_ids, shared_agent)
        rows = list({row.tool_id: row for row in [*direct, *grouped_rows]}.values())
    if not rows:
        return
    items = (
        await db.scalars(
            select(UserTool).where(
                UserTool.id.in_([row.tool_id for row in rows]),
                UserTool.is_deleted == 0,
            ),
        )
    ).all()
    by_id = {item.id: item for item in items}
    grouped_rows = [row for row in grouped_rows if row.tool_id in by_id]
    grouped_ids = {row.tool_id for row in grouped_rows}
    if connection_ids is not None:
        validate_binding_versions({row.tool_id: row.tool_version for row in direct if row.tool_id in by_id}, grouped_rows)
    for grouped in grouped_rows:
        await require_group_access(db, grouped.connection_id, grouped.tool_id, actor_id)
    for row in rows:
        tool = by_id.get(row.tool_id)
        if tool is None:
            continue
        if tool.skill_id is not None or not tool.enabled:
            if row.tool_id in grouped_ids:
                raise CustomException(status_code=409, custom_code=10005, detail=f"连接工具 #{row.tool_id} 已停用或移除，请修复关联后重试")
            continue
        version = await db.scalar(select(UserToolVersion).where(UserToolVersion.tool_id == row.tool_id, UserToolVersion.version == row.tool_version))
        if version is None or not version.verified or not await can_access_tool(db, tool, version, actor_id):
            if row.tool_id in grouped_ids:
                raise CustomException(status_code=409, custom_code=10005, detail=f"连接工具 #{row.tool_id} 的授权或固定版本已失效，请修复关联后重试")
            continue
        current_number = tool.current_version
        policy = (
            version
            if version.version == current_number
            else await db.scalar(
                select(UserToolVersion).where(UserToolVersion.tool_id == row.tool_id, UserToolVersion.version == current_number),
            )
        )
        if policy is None:
            raise CustomException(status_code=409, custom_code=10005, detail="Tool 当前审批配置不可用")
        run = await db.get(AgentRun, run_id)
        decision = await tool_callability(db, tool, version, actor_id, policy_version=policy, require_all=run.require_mcp_approval)
        if decision["status"] == ToolCallability.BLOCKED:
            raise CustomException(status_code=409, custom_code=10005, detail=decision["message"])
        db.add(
            RunTool(
                run_id=run_id,
                tool_id=row.tool_id,
                tool_version=row.tool_version,
                mcp_connection_id=getattr(row, "connection_id", None),
                content_hash=version.content_hash,
                requires_approval=decision["policy"]["requires_approval"],
                approval_policy=decision["policy"],
                is_deleted=0,
                status=1,
            ),
        )


async def load_run_tools(
    db: AsyncSession,
    run_id: str,
    actor_id: int,
    *,
    tool_ids: set[int] | None = None,
    approval_settings: McpApprovalSettings | None = None,
) -> list[tuple[UserTool, UserToolVersion]]:
    """批量取得固定版本与工具状态，再逐个复核当前权限。"""
    if tool_ids is not None and not tool_ids:
        return []
    statement = (
        select(RunTool, UserTool, UserToolVersion)
        .outerjoin(UserTool, UserTool.id == RunTool.tool_id)
        .outerjoin(UserToolVersion, (UserToolVersion.tool_id == RunTool.tool_id) & (UserToolVersion.version == RunTool.tool_version))
        .where(RunTool.run_id == run_id)
        .execution_options(populate_existing=True)
    )
    if tool_ids is None:
        statement = statement.order_by(RunTool.id)
    else:
        statement = statement.where(RunTool.tool_id.in_(tool_ids))
    rows = (await db.execute(statement)).all()
    if tool_ids is not None and len(rows) != len(tool_ids):
        raise CustomException(status_code=409, custom_code=10005, detail="Tool 未在本轮授权")
    return [await _validate_run_tool(db, row, actor_id, tool, version, approval_settings) for row, tool, version in rows]


async def load_run_tool(
    db: AsyncSession,
    run_id: str,
    actor_id: int,
    tool_id: int,
    *,
    approval_settings: McpApprovalSettings | None = None,
) -> tuple[UserTool, UserToolVersion]:
    """只复核当前调用使用的固定工具。"""
    (fixed,) = await load_run_tools(db, run_id, actor_id, tool_ids={tool_id}, approval_settings=approval_settings)
    return fixed


async def _validate_run_tool(
    db: AsyncSession,
    row: RunTool,
    actor_id: int,
    tool: UserTool | None,
    version: UserToolVersion | None,
    approval_settings: McpApprovalSettings | None,
) -> tuple[UserTool, UserToolVersion]:
    """按本轮记录核对工具状态、固定版本、凭据及审批规则。"""
    if row.mcp_connection_id is not None:
        await require_group_access(db, row.mcp_connection_id, row.tool_id, actor_id)
    if (
        tool is None
        or tool.is_deleted != 0
        or not tool.enabled
        or not await can_access_tool(db, tool, version, actor_id)
        or version is None
        or not version.verified
        or version.encrypted_credentials is not None
        and version.version <= (tool.credentials_revoked_through or 0)
        or not await can_borrow_credentials(db, tool, version, actor_id)
        or version.content_hash != row.content_hash
    ):
        raise CustomException(status_code=409, custom_code=10005, detail="Tool 授权或版本已失效")
    allow_unpinned_script = False
    if tool.skill_id is not None:
        # 延迟导入：Skill 脚本运行时依赖用户工具的验证和版本字段。
        from app.services.skills.skill_package_runtime import managed_script_resources

        script_options = await managed_script_resources(db, row.run_id, actor_id, tool, version, read_files=False)
        allow_unpinned_script = script_options.get("auto_pin_image", False)
    run = await db.get(AgentRun, row.run_id)
    decision = await tool_callability(
        db,
        tool,
        version,
        actor_id,
        require_all=bool(run and run.require_mcp_approval),
        settings=approval_settings,
        allow_unpinned_script=allow_unpinned_script,
    )
    if decision["status"] == ToolCallability.BLOCKED:
        error = ScriptEnvironmentNotReady if decision["reason"] == ToolBlockReason.ENVIRONMENT_NOT_READY else CustomException
        raise error(status_code=409, custom_code=10005, detail=decision["message"])
    if tool.kind == ToolKind.MCP and row.requires_approval is False and decision["policy"]["requires_approval"]:
        raise CustomException(status_code=409, custom_code=10005, detail="Tool 审批策略已收紧，请重新提交运行")
    return tool, version


async def _credentials_shared(db: AsyncSession, tool: UserTool) -> bool:
    """凭据共享以当前发布规则为准，历史快照不能绕过撤销。"""
    current = await db.scalar(select(UserToolVersion).where(UserToolVersion.tool_id == tool.id, UserToolVersion.version == tool.current_version))
    return current is not None and current.share_credentials


async def cancel_tool_runs(db: AsyncSession, tool: UserTool, *, credentials_only: bool = False, others_only: bool = False) -> int:
    """取消受禁用、撤权或密钥轮换影响的运行，等待审批的运行同步关闭。"""
    # 延迟导入：Run 管理器经会话审批查询用户工具。
    from app.services.runs.run_manager import request_cancel

    query = select(AgentRun).join(RunTool, RunTool.run_id == AgentRun.id).where(RunTool.tool_id == tool.id)
    if credentials_only:
        query = query.join(
            UserToolVersion,
            (UserToolVersion.tool_id == RunTool.tool_id) & (UserToolVersion.version == RunTool.tool_version),
        ).where(UserToolVersion.encrypted_credentials.is_not(None), RunTool.tool_version <= tool.credentials_revoked_through)
    if others_only:
        query = query.where(AgentRun.owner_id != tool.owner_id)
    count = 0
    for run in (await db.scalars(query)).all():
        if run.state not in (RunState.COMPLETED, RunState.FAILED, RunState.CANCELLED, RunState.TIMED_OUT):
            await request_cancel(db, run.id, run.owner_id)
            count += 1
    return count
