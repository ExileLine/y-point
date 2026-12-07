# -*- coding: utf-8 -*-
# @Time    : 2026-11-02 14:52:58
# @Author  : yangyuexiong
# @File    : tools.py

"""用户脚本与 MCP Tool 的发布、可见性和试运行接口。"""

import hashlib
import os
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_config
from app.core.enums import McpAuthType, McpTransport, RecoveryPolicy, ToolEffect, ToolEnvironmentState, ToolKind, ToolLeaseKind, Visibility
from app.core.custom_exception import CustomException
from app.core.response import api_response
from app.core.security import get_current_admin, require_admin
from app.db.session import get_db_session
from app.models.identity.admin import Admin
from app.models.runs.agent_run import AgentRun
from app.models.tools.tool import ToolInvocation, UserTool, UserToolVersion
from app.schemas.tools.tool import ToolCreateIn, ToolTestIn, ToolUpdateIn, ToolEnvironmentRetryIn, ToolCredentialRevokeIn
from app.schemas.tools.tool import ToolWriteContractVerifyIn
from app.services.identity.identity import audit
from app.services.mcp.mcp_oauth import oauth_token
from app.services.mcp.mcp_tools import discover_mcp_tools
from app.services.mcp.mcp_access import can_access_tool, shared_tool_ids
from app.services.mcp.mcp_connections import bind_connection
from app.services.tools.script_test_jobs import discover_stdio_on_worker, script_test_status, submit_script_test
from app.services.tools.tool_environments import environment_output, initial_environment_fields
from app.services.tools.user_tools import cancel_tool_runs, model_tool_name, tool_display_name, validate_tool_definition, version_fields
from app.services.tools.tool_execution import ToolCapacityError, tool_execution_slot
from app.services.mcp.mcp_policy import cancel_tightened_tool_runs, prepare_mcp_effect, tool_callability_snapshot

from app.services.tools.worker_tools import builtin_tool_catalog

router = APIRouter(prefix="/tools", tags=["tools"])

async def _version(db: AsyncSession, tool: UserTool) -> UserToolVersion:
    """读取用户 Tool 当前不可变版本。"""
    return await db.scalar(
        select(UserToolVersion).where(UserToolVersion.tool_id == tool.id, UserToolVersion.version == tool.current_version),
    )


def _output(tool: UserTool, version: UserToolVersion | None = None) -> dict:
    """向他人隐藏脚本源码、MCP 连接地址和凭据。"""
    data = {
        "id": tool.id,
        "owner_id": tool.owner_id,
        "name": tool.name,
        "display_name": tool_display_name(tool),
        "model_name": model_tool_name(tool),
        "description": tool.description,
        "kind": tool.kind,
        "visibility": tool.visibility,
        "enabled": tool.enabled,
        "current_version": tool.current_version,
        "credentials_revoked_through": tool.credentials_revoked_through,
    }
    if version is not None:
        data.update(
            {
                "input_schema": version.input_schema,
                "effect": version.effect,
                "effect_source": version.effect_source or "legacy",
                "approval_mode": version.approval_mode or ("always" if version.requires_approval else "inherit"),
                "mcp_annotations": version.mcp_annotations,
                "read_confirmation": version.read_confirmation,
                "recovery_policy": version.recovery_policy,
                "write_contract_verified": version.write_contract_verified,
                "idempotency_key_field": version.idempotency_key_field,
                "requires_approval": version.requires_approval,
                "script_language": version.script_language,
                "source_code": version.source_code,
                "mcp_connection_id": version.mcp_connection_id,
                "mcp_connection_version": version.mcp_connection_version,
                "mcp_transport": (version.mcp_config or {}).get("transport", McpTransport.STREAMABLE_HTTP) if tool.kind == ToolKind.MCP else None,
                "mcp_url": version.mcp_url,
                "mcp_tool_name": version.mcp_tool_name,
                "has_credentials": bool(version.encrypted_credentials),
                "share_credentials": version.share_credentials,
                "content_hash": version.content_hash,
                "cache_ttl_seconds": version.cache_ttl_seconds,
                "verified": version.verified,
                "requirements": version.requirements,
                "environment": environment_output(version),
            },
        )
    return data


async def _callable_output(db: AsyncSession, tool: UserTool, actor_id: int) -> dict:
    """管理详情和目录共享同一预检，非所有者仅得到安全元数据。"""
    version = await _version(db, tool)
    data = _output(tool, version if tool.owner_id == actor_id else None)
    data.update(await tool_callability_snapshot(db, tool, version, actor_id))
    if version is not None:
        data["effect"] = version.effect
        data["effect_source"] = version.effect_source or "legacy"
        if data["callability"]["policy"]:
            data["requires_approval"] = data["callability"]["policy"]["requires_approval"]
    return data


async def _owned(db: AsyncSession, tool_id: int, actor_id: int, lock: bool = False) -> UserTool:
    """查找由当前用户创建且尚未删除的 Tool。"""
    statement = select(UserTool).where(UserTool.id == tool_id, UserTool.owner_id == actor_id, UserTool.is_deleted == 0, UserTool.skill_id.is_(None))
    tool = await db.scalar(statement.with_for_update() if lock else statement)
    if tool is None:
        raise CustomException(status_code=404, custom_code=10002, detail="Tool 不存在")
    return tool


async def _prepare(
    kind: ToolKind,
    name: str,
    fields: dict,
    db: AsyncSession,
    owner_id: int,
    previous: UserToolVersion | None = None,
    credentials_revoked_through: int = 0,
) -> tuple[dict, str, bool, str]:
    """验证 Tool 执行定义，MCP 输入结构从远端发现结果取得。"""
    if kind == ToolKind.MCP:
        if fields["mcp_connection_id"] is None or not fields["mcp_tool_name"]:
            raise CustomException(status_code=400, custom_code=10005, detail="MCP Tool 需要已保存的连接和远端工具名")
        await bind_connection(db, fields, owner_id, previous=previous, credentials_revoked_through=credentials_revoked_through)
        credentials = fields["encrypted_credentials"]
        if fields["mcp_config"].get("auth_type") == McpAuthType.OAUTH:
            credentials = await oauth_token(db, fields["mcp_connection_id"], fields["mcp_connection_version"], owner_id)
        try:
            sessions = async_sessionmaker(db.bind, expire_on_commit=False)
            async with tool_execution_slot(sessions, owner_id, None, ToolLeaseKind.CALL, get_config().MCP_DISCOVERY_TIMEOUT_SECONDS):
                if os.getenv("YPOINT_MCP_STDIO_WORKER_DISCOVERY") == "1" and fields["mcp_config"]["transport"] == McpTransport.STDIO:
                    found = await discover_stdio_on_worker(sessions, owner_id, fields["mcp_config"], credentials)
                else:
                    found = await discover_mcp_tools(fields["mcp_config"], credentials)
        except ToolCapacityError as exc:
            raise CustomException(status_code=429, custom_code=10005, detail=str(exc)) from exc
        except Exception as exc:
            raise CustomException(status_code=409, custom_code=10005, detail="MCP 连接或工具发现失败") from exc
        remote = next((item for item in found if item["name"] == fields["mcp_tool_name"]), None)
        if remote is None:
            raise CustomException(status_code=409, custom_code=10005, detail="MCP 工具不存在")
        try:
            prepare_mcp_effect(fields, remote, owner_id, previous)
        except ValueError as exc:
            raise CustomException(status_code=400, custom_code=10005, detail=str(exc)) from exc
    try:
        effect, _, approval, digest = validate_tool_definition(kind, name, fields)
    except ValueError as exc:
        raise CustomException(status_code=400, custom_code=10005, detail=str(exc)) from exc
    fields.pop("visibility")
    fields.pop("effect", None)
    fields.pop("requires_approval", None)
    return fields, effect, approval, digest


@router.get("/catalog", summary="列出当前用户可选 Tool")
async def list_tool_catalog(actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """内置 Tool 对所有用户可见，用户 Tool 按私有或公开策略筛选。"""
    granted_ids = await shared_tool_ids(db, actor.id)
    items = (
        await db.scalars(
            select(UserTool)
            .where(
                UserTool.is_deleted == 0,
                UserTool.skill_id.is_(None),
                or_(UserTool.owner_id == actor.id, (UserTool.visibility == Visibility.PUBLIC) & UserTool.enabled.is_(True), UserTool.id.in_(granted_ids)),
            )
            .order_by(UserTool.id.desc()),
        )
    ).all()
    builtins = [
        {
            "model_name": name,
            "description": description,
            "kind": "builtin",
            "visibility": "builtin",
        }
        for name, description in builtin_tool_catalog()
    ]
    return api_response(
        data={
            "builtin": builtins,
            "user_tools": [await _callable_output(db, item, actor.id) for item in items],
        },
        datetime_format=False,
    )


@router.get("/runs/{run_id}/calls", summary="查询本轮 Tool 调用记录")
async def list_tool_calls(run_id: str, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """仅向 Run 所有者返回脱敏的用户 Tool 调用状态。"""
    run = await db.get(AgentRun, run_id)
    if run is None or run.owner_id != actor.id:
        raise CustomException(status_code=404, custom_code=10002, detail="运行不存在")
    calls = (await db.scalars(select(ToolInvocation).where(ToolInvocation.run_id == run_id).order_by(ToolInvocation.id))).all()
    return api_response(
        data=[
            {
                "call_id": item.call_id,
                "tool_id": item.tool_id,
                "tool_version": item.tool_version,
                "state": item.state,
                "failure_code": item.failure_code,
                "create_time": item.create_time.isoformat(),
                "update_time": item.update_time.isoformat(),
            }
            for item in calls
        ],
        is_pop=False,
    )


@router.post("", summary="创建 Tool")
async def create_tool(body: ToolCreateIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """脚本先私有试运行；MCP 发现成功后可直接发布。"""
    if body.kind == ToolKind.SCRIPT and body.visibility != Visibility.PRIVATE:
        raise CustomException(status_code=409, custom_code=10005, detail="脚本需先私有创建并试运行")
    try:
        fields = version_fields(
            {
                **body.model_dump(exclude_unset=True),
                "visibility": body.visibility,
            },
            None,
        )
    except ValueError as exc:
        raise CustomException(status_code=400, custom_code=10005, detail=str(exc)) from exc
    name = body.name or f"tool_{uuid4().hex[:16]}"
    fields, effect, approval, digest = await _prepare(body.kind, name, fields, db, actor.id)
    tool = UserTool(
        owner_id=actor.id,
        name=name,
        display_name=body.display_name or name,
        description=body.description,
        kind=body.kind,
        visibility=body.visibility,
        enabled=body.kind == ToolKind.MCP,
        current_version=1,
        is_deleted=0,
        status=1,
    )
    db.add(tool)
    try:
        await db.flush()
        db.add(
            UserToolVersion(
                tool_id=tool.id,
                version=1,
                effect=effect,
                requires_approval=approval,
                verified=body.kind == ToolKind.MCP,
                content_hash=digest,
                is_deleted=0,
                status=1,
                **initial_environment_fields(fields["requirements"]),
                **fields,
            ),
        )
        audit(db, "tool.created", actor_id=actor.id, target_id=tool.id)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise CustomException(status_code=409, custom_code=10005, detail="同名 Tool 已存在") from None
    return api_response(http_code=201, code=201, data=await _callable_output(db, tool, actor.id), datetime_format=False)


@router.get("/{tool_id}", summary="查询 Tool 详情")
async def get_tool(tool_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """公开 Tool 对所有用户可见，但源码和连接配置仅返回创建者。"""
    tool = await db.get(UserTool, tool_id)
    if (
        tool is None
        or tool.skill_id is not None
        or tool.is_deleted != 0
        or tool.owner_id != actor.id
        and (not tool.enabled or not await can_access_tool(db, tool, await _version(db, tool), actor.id))
    ):
        raise CustomException(status_code=404, custom_code=10002, detail="Tool 不存在")
    return api_response(data=await _callable_output(db, tool, actor.id), datetime_format=False)


@router.put("/{tool_id}", summary="更新 Tool 并发布新版本")
async def update_tool(tool_id: int, body: ToolUpdateIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """使用期望版本保护并发编辑，旧版 Agent 关联保持固定。"""
    tool = await _owned(db, tool_id, actor.id, lock=True)
    if tool.current_version != body.expected_version:
        raise CustomException(status_code=409, custom_code=10005, detail="Tool 版本已变化")
    changes = body.model_dump(exclude_unset=True, exclude={"expected_version"})
    if any(value is None for key, value in changes.items() if key != "cache_ttl_seconds"):
        raise CustomException(status_code=400, custom_code=10005, detail="更新字段不能为空")
    if tool.kind == ToolKind.MCP:
        # 所有者按固定版本声明缓存，发布新版本时重新确认。
        changes.setdefault("cache_ttl_seconds", None)
    previous = await _version(db, tool)
    visibility = changes.get("visibility", tool.visibility)
    try:
        fields = version_fields(
            {
                **changes,
                "visibility": visibility,
            },
            previous,
        )
    except ValueError as exc:
        raise CustomException(status_code=400, custom_code=10005, detail=str(exc)) from exc
    fields, effect, approval, digest = await _prepare(tool.kind, tool.name, fields, db, actor.id, previous, tool.credentials_revoked_through or 0)
    if (tool.visibility == Visibility.PUBLIC and visibility == Visibility.PRIVATE) or (
        previous.encrypted_credentials and previous.share_credentials and not fields["share_credentials"]
    ):
        await cancel_tool_runs(db, tool, others_only=True)
    if changes.get("enabled") is False:
        await cancel_tool_runs(db, tool)
    execution_changed = any(
        fields[key] != getattr(previous, key)
        for key in ("requirements", "input_schema", "script_language", "source_code", "mcp_url", "mcp_tool_name", "encrypted_credentials")
    )
    verified = tool.kind == ToolKind.MCP or previous.verified and not execution_changed
    if tool.kind == ToolKind.SCRIPT and not verified:
        visibility = Visibility.PRIVATE
    if "display_name" in changes:
        tool.display_name = changes["display_name"]
    if "description" in changes:
        tool.description = changes["description"]
    tool.visibility = visibility
    tool.enabled = changes.get("enabled", tool.enabled) if verified else False
    tool.current_version += 1
    db.add(
        UserToolVersion(
            tool_id=tool.id,
            version=tool.current_version,
            effect=effect,
            requires_approval=approval,
            verified=verified,
            content_hash=digest,
            is_deleted=0,
            status=1,
            **initial_environment_fields(fields["requirements"], previous),
            **fields,
        ),
    )
    audit(db, "tool.updated", actor_id=actor.id, target_id=tool.id)
    try:
        await db.flush()
        await cancel_tightened_tool_runs(db, tool_id=tool.id)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise CustomException(status_code=409, custom_code=10005, detail="同名 Tool 已存在") from None
    return api_response(data=await _callable_output(db, tool, actor.id), datetime_format=False)


@router.delete("/{tool_id}", summary="删除我的 Tool")
async def delete_tool(tool_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """逻辑删除并立即禁止新的 Tool 调用。"""
    tool = await _owned(db, tool_id, actor.id, lock=True)
    await cancel_tool_runs(db, tool)
    tool.is_deleted = 1
    tool.enabled = False
    tool.name = f"_deleted_{tool.id}"
    tool.display_name = None
    audit(db, "tool.deleted", actor_id=actor.id, target_id=tool.id)
    await db.commit()
    return api_response(message="Tool 已删除")


@router.post("/{tool_id}/test", status_code=202, summary="提交 Tool 沙箱试运行")
async def test_tool(tool_id: int, body: ToolTestIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """校验固定版本，提交给 Worker 执行。"""
    tool = await _owned(db, tool_id, actor.id, lock=True)
    if tool.kind != ToolKind.SCRIPT:
        raise CustomException(status_code=409, custom_code=10005, detail="MCP Tool 请在 Agent 对话中审批调用")
    data = await submit_script_test(db, actor.id, await _version(db, tool), body.arguments)
    return api_response(http_code=202, code=202, message="试运行已提交", data=data)


@router.get("/script-tests/{job_id}", summary="查询本人提交的脚本试运行")
async def get_script_test(job_id: UUID, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """查询 Tool 或 Skill 草稿试运行的状态与结果。"""
    response = api_response(data=await script_test_status(db, str(job_id), actor.id))
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/{tool_id}/environment/retry", summary="重试或重新准备我的 Tool 依赖环境")
async def retry_tool_environment(
    tool_id: int,
    body: ToolEnvironmentRetryIn,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """失败版本重新排队；已就绪环境通过新版本重建，保留旧版依赖锁。"""
    tool = await _owned(db, tool_id, actor.id, lock=True)
    if tool.current_version != body.expected_version:
        raise CustomException(status_code=409, custom_code=10005, detail="Tool 版本已变化")
    version = await _version(db, tool)
    if version.environment_state == ToolEnvironmentState.READY or (not version.requirements and (version.environment_image is not None or version.verified)):
        fields = version_fields(
            {
                "visibility": Visibility.PRIVATE,
            },
            version,
        )
        fields, effect, approval, digest = await _prepare(tool.kind, tool.name, fields, db, actor.id)
        tool.current_version += 1
        tool.visibility = Visibility.PRIVATE
        tool.enabled = False
        version = UserToolVersion(
            tool_id=tool.id,
            version=tool.current_version,
            effect=effect,
            requires_approval=approval,
            verified=False,
            content_hash=digest,
            is_deleted=0,
            status=1,
            **initial_environment_fields(fields["requirements"]),
            **fields,
        )
        db.add(version)
    elif version.environment_state == ToolEnvironmentState.FAILED:
        version.environment_state = ToolEnvironmentState.PENDING
        version.environment_error_code = None
        version.environment_error_detail = None
    else:
        raise CustomException(status_code=409, custom_code=10005, detail="依赖环境无需准备或正在准备，请稍后查看")
    audit(db, "tool.environment_retried", actor_id=actor.id, target_id=tool.id)
    await db.commit()
    return api_response(data=await _callable_output(db, tool, actor.id), datetime_format=False)


@router.post("/{tool_id}/credentials/revoke", summary="撤销我的 MCP Tool 历史凭据")
async def revoke_tool_credentials(
    tool_id: int,
    body: ToolCredentialRevokeIn,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """不访问远端即可禁用凭据并取消关联运行，恢复须显式替换或清除密钥。"""
    tool = await _owned(db, tool_id, actor.id, lock=True)
    if tool.kind != ToolKind.MCP:
        raise CustomException(status_code=400, custom_code=10005, detail="仅 MCP Tool 支持凭据撤销")
    if tool.current_version != body.expected_version:
        raise CustomException(status_code=409, custom_code=10005, detail="Tool 版本已变化")
    tool.credentials_revoked_through = tool.current_version
    tool.enabled = False
    cancelled = await cancel_tool_runs(db, tool, credentials_only=True)
    audit(db, "tool.credentials_revoked", actor_id=actor.id, target_id=tool.id)
    await db.commit()
    return api_response(
        data={
            "tool_id": tool.id,
            "credentials_revoked_through": tool.credentials_revoked_through,
            "cancelled_runs": cancelled,
        },
        datetime_format=False,
    )


@router.post("/{tool_id}/write-contract/verify", summary="验收指定版本的外部写恢复契约")
async def verify_tool_write_contract(
    tool_id: int,
    body: ToolWriteContractVerifyIn,
    actor: Admin = Depends(require_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """管理员核对重复写入与返回丢失证据后，允许该固定版本执行幂等写操作。"""
    tool = await db.scalar(select(UserTool).where(UserTool.id == tool_id, UserTool.is_deleted == 0).with_for_update())
    if tool is None:
        raise CustomException(status_code=404, custom_code=10002, detail="Tool 不存在")
    if tool.current_version != body.expected_version:
        raise CustomException(status_code=409, custom_code=10005, detail="Tool 版本已变化")
    version = await _version(db, tool)
    if (
        tool.kind != ToolKind.MCP
        or version.effect != ToolEffect.WRITE
        or (version.recovery_policy != RecoveryPolicy.IDEMPOTENT or not version.idempotency_key_field)
    ):
        raise CustomException(status_code=400, custom_code=10005, detail="当前版本未声明完整的外部写幂等契约")
    version.write_contract_verified = True
    version.write_contract_evidence_hash = hashlib.sha256(body.evidence_reference.encode()).hexdigest()
    audit(db, "tool.write_contract_verified", actor_id=actor.id, target_id=tool.id)
    await db.commit()
    return api_response(
        data={
            "tool_id": tool.id,
            "version": version.version,
            "write_contract_verified": True,
        },
        datetime_format=False,
    )
