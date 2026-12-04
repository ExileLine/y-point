# -*- coding: utf-8 -*-
# @Time    : 2026-12-02 13:26:09
# @Author  : yangyuexiong
# @File    : workspace_chat.py

"""工作区主对话、指定成员和单任务 AG-UI 提交。"""

import json
from hashlib import sha256
from typing import Literal
from uuid import UUID, uuid4, uuid5

from ag_ui.core import RunAgentInput
from fastapi import APIRouter, Depends, Query, Request
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import aliased
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.agent_sessions import _check_context_files, _uploaded_artifacts, save_run_attachments
from app.core.config import get_config
from app.core.enums import ApprovalDecision, ModelCapability, RunState, WorkspaceCoordination, WorkspaceExecution, WorkspaceMode
from app.schemas.agent_session import ArtifactId
from app.models.model_catalog import ModelCatalog
from app.models.provider_connection import ProviderConnection
from app.services.workspace_routing import Assignment, Decision, is_workspace_catalog_request, plan_workspace_tasks, workspace_text_models
from app.services.workspace_continuation import ensure_workspace_retry_safe, is_workspace_continue, workspace_retry_input
from app.services.workspace_coordination import RECONCILIATION_INSTRUCTION, create_workspace_run, workspace_runs
from app.services.workspace_handoff import workspace_history, workspace_origin, workspace_run_visible
from app.api.v1.ag_ui import protocol_conflict, submit_agent_input
from app.core.custom_exception import CustomException
from app.core.response import api_response
from app.core.security import get_current_admin
from app.db.session import get_db_session
from app.models.admin import Admin
from app.models.agent_config import AgentConfig
from app.models.agent_run import AgentRun
from app.models.agent_session import AgentSession
from app.models.agent_share import AgentShare
from app.models.workspace_thread import WorkspaceDispatch, WorkspaceThread
from app.services.agent_access import can_use_agent
from app.services.identity import audit
from app.services.personal_memory import purge_session_memories
from app.services.run_manager import TERMINAL_STATES, RunConflictError, create_run, decide_approval, request_cancel
from app.services.workspace_budget import initialize_workspace_budget

router = APIRouter(prefix="/workspace", tags=["workspace-chat"])


class ThreadCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID = Field(description="客户端生成的主对话 ID，重试沿用", examples=["550e8400-e29b-41d4-a716-446655440000"])


class ThreadUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    expected_version: int = Field(ge=1, strict=True, description="预期主对话版本", examples=[1])
    title: str | None = Field(default=None, min_length=1, max_length=128, description="主对话标题", examples=["十二月业务沟通"])
    archived: bool | None = Field(default=None, strict=True, description="归档或恢复主对话", examples=[True])
    model_id: int | None = Field(default=None, gt=0, strict=True, description="普通对话使用的模型 ID", examples=[1])


class WorkspaceApprovalAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_id: str = Field(min_length=1, max_length=128, description="待审批的动作标识", examples=["action-1"])
    decision: Literal[ApprovalDecision.APPROVE, ApprovalDecision.REJECT] = Field(description="单项批准或拒绝", examples=["approve"])


class WorkspaceApprovalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approval_id: UUID = Field(description="本次待审批请求 ID", examples=["550e8400-e29b-41d4-a716-446655440000"])
    decision: ApprovalDecision = Field(description="本次审批决定", examples=["approve"])
    decisions: list[WorkspaceApprovalAction] | None = Field(default=None, description="按原顺序提交的逐项决定", examples=[[]])


def thread_header(thread: WorkspaceThread) -> dict:
    """返回所属用户可见的主对话目录字段。"""
    return {
        "id": thread.id,
        "title": thread.title,
        "version": thread.version,
        "archived": thread.archived,
        "model_id": thread.model_id,
    }


async def owned_thread(db: AsyncSession, thread_id: str, owner_id: int) -> WorkspaceThread:
    """仅允许本人读取主对话，隐藏其他用户的资源存在性。"""
    thread = await db.get(WorkspaceThread, thread_id)
    if thread is None or thread.owner_id != owner_id or thread.is_deleted:
        raise CustomException(status_code=404, custom_code=10002, detail="主对话不存在")
    return thread


async def claim_thread(db: AsyncSession, thread: WorkspaceThread, version: int, *, require_active: bool = True, **changes) -> bool:
    """用同一版本更新串行化发言、模型切换和会话管理。"""
    conditions = [
        WorkspaceThread.id == thread.id,
        WorkspaceThread.owner_id == thread.owner_id,
        WorkspaceThread.version == version,
        WorkspaceThread.is_deleted == 0,
    ]
    if require_active:
        conditions.append(WorkspaceThread.archived.is_(False))
    result = await db.execute(
        update(WorkspaceThread).where(*conditions).values(**changes, version=version + 1).execution_options(synchronize_session=False),
    )
    return bool(result.rowcount)


async def ensure_idle(db: AsyncSession, thread: WorkspaceThread) -> None:
    """检查主对话及其授权范围内的全部普通对话和 Agent Run。"""
    children = select(AgentSession.id).where(AgentSession.workspace_thread_id == thread.id, AgentSession.owner_id == thread.owner_id)
    fallback = select(WorkspaceDispatch.fallback_run_id).where(WorkspaceDispatch.thread_id == thread.id, WorkspaceDispatch.fallback_run_id.is_not(None))
    busy = await db.scalar(
        select(AgentRun.id)
        .where(AgentRun.owner_id == thread.owner_id, AgentRun.state.not_in(TERMINAL_STATES), or_(AgentRun.session_id.in_(children), AgentRun.id.in_(fallback)))
        .limit(1),
    )
    coordinating = await db.scalar(select(WorkspaceDispatch.turn).where(
        WorkspaceDispatch.thread_id == thread.id,
        WorkspaceDispatch.coordination == WorkspaceCoordination.PENDING,
    ).limit(1))
    if busy or coordinating is not None:
        raise protocol_conflict("请先完成或取消当前轮次")


def require_workspace_dispatch() -> None:
    """允许暂停新任务派发，历史及在途任务仍按现有权限处理。"""
    if not get_config().WORKSPACE_CHAT_DISPATCH_ENABLED:
        raise CustomException(status_code=503, custom_code=10005, detail="工作区暂时停止派发新任务")


def require_active_thread(thread: WorkspaceThread) -> None:
    """已归档的主对话可读取，发送前须恢复。"""
    if thread.archived:
        raise protocol_conflict("请先恢复已归档的主对话")


def title_from_first_message(thread: WorkspaceThread, content: str) -> None:
    """仅在仍等待自动命名时使用首轮消息。"""
    if thread.title_pending:
        thread.title = content[:64]
        thread.title_pending = False


def accessible_agent_ids(owner_id: int):
    """构造本人或获指定共享的可见成员查询。"""
    shares = select(AgentShare.agent_id).where(AgentShare.user_id == owner_id)
    return select(AgentConfig.id).where((AgentConfig.owner_id == owner_id) | AgentConfig.id.in_(shares), AgentConfig.is_deleted == 0)


@router.get("/agents", summary="查询可指定的工作区成员")
async def members(actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """返回可用成员的公开名称和职责。"""
    return api_response(data=await workspace_agent_catalog(db, actor.id, enabled_only=True), is_pop=False)


async def workspace_agent_catalog(db: AsyncSession, owner_id: int, *, enabled_only: bool = False) -> list[dict]:
    """读取授权目录的公开字段，停用成员可在目录中查看。"""
    conditions = [AgentConfig.id.in_(accessible_agent_ids(owner_id))]
    if enabled_only:
        conditions.append(AgentConfig.enabled.is_(True))
    rows = await db.execute(
        select(AgentConfig.id, AgentConfig.name, AgentConfig.description, AgentConfig.workspace_aliases, AgentConfig.enabled)
        .where(*conditions)
        .order_by(AgentConfig.name, AgentConfig.id),
    )
    return [dict(row) for row in rows.mappings()]


@router.post("/threads", summary="创建工作区主对话")
async def create_thread(body: ThreadCreateIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """按用户生成的稳定身份幂等创建空对话。"""
    owner_id = actor.id
    thread = WorkspaceThread(id=str(body.id), owner_id=owner_id, title="新对话")
    db.add(thread)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        thread = await owned_thread(db, str(body.id), owner_id)
        return api_response(data=thread_header(thread))
    return api_response(http_code=201, code=201, data=thread_header(thread))


@router.get("/threads", summary="查询我的主对话")
async def list_threads(
    offset: int = Query(0, ge=0, description="目录偏移", examples=[0]),
    archived: bool = Query(False, description="是否查询归档目录", examples=[False]),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """按最近更新顺序返回本人主对话，每页三十条。"""
    rows = await db.scalars(
        select(WorkspaceThread)
        .where(WorkspaceThread.owner_id == actor.id, WorkspaceThread.is_deleted == 0, WorkspaceThread.archived == archived)
        .order_by(WorkspaceThread.updated_at.desc(), WorkspaceThread.id)
        .offset(offset)
        .limit(30),
    )
    return api_response(data=[thread_header(row) for row in rows], is_pop=False)


@router.get("/models", summary="查询工作区普通对话可用模型")
async def list_workspace_models(actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """返回模型标识、供应商名称及已经验证的能力。"""
    models = await workspace_text_models(db)
    return api_response(
        data=[
            {
                "id": model.id,
                "display_name": model.display_name,
                "provider_name": provider.name,
                "verified_capabilities": model.verified_capabilities,
            }
            for model, provider in models
        ],
        is_pop=False,
    )


@router.put("/threads/{thread_id}", summary="重命名、归档、恢复或切换主对话模型")
async def update_thread(thread_id: str, body: ThreadUpdateIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """按版本保存会话属性，切换模型仅影响后续普通对话。"""
    thread = await owned_thread(db, thread_id, actor.id)
    changes = body.model_dump(exclude_unset=True, exclude={"expected_version"})
    if any(item is None for item in changes.values()):
        raise protocol_conflict("标题、归档状态和模型不能为空")
    if "model_id" in changes:
        require_active_thread(thread)
    if "title" in changes:
        changes["title_pending"] = False
    if not await claim_thread(db, thread, body.expected_version, require_active=False, **changes):
        raise protocol_conflict("主对话已更新，请刷新后操作")
    if body.archived is True or body.model_id is not None:
        await ensure_idle(db, thread)
    if body.model_id is not None and not await workspace_text_models(db, body.model_id, lock=True):
        raise protocol_conflict("所选模型暂不可用，请选择其他模型")
    audit(db, "workspace.thread_updated", actor_id=actor.id, subject=thread_id)
    await db.commit()
    await db.refresh(thread)
    return api_response(data=thread_header(thread))


@router.delete("/threads/{thread_id}", summary="删除工作区主对话")
async def delete_thread(
    thread_id: str,
    expected_version: int = Query(ge=1, description="预期主对话版本", examples=[1]),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """逻辑删除主对话及其子会话，保留运行记录和导出文件。"""
    thread = await owned_thread(db, thread_id, actor.id)
    if not await claim_thread(db, thread, expected_version, require_active=False, archived=True, is_deleted=1):
        raise protocol_conflict("主对话已更新，请刷新后操作")
    await ensure_idle(db, thread)
    conditions = (AgentSession.workspace_thread_id == thread_id, AgentSession.owner_id == actor.id, AgentSession.is_deleted == 0)
    for session_id in await db.scalars(select(AgentSession.id).where(*conditions)):
        await purge_session_memories(db, actor.id, session_id)
    await db.execute(
        update(AgentSession).where(*conditions).values(archived=True, is_deleted=1, version=AgentSession.version + 1),
    )
    audit(db, "workspace.thread_deleted", actor_id=actor.id, subject=thread_id)
    await db.commit()
    return api_response(message="主对话已删除")


@router.get("/threads/{thread_id}", summary="恢复工作区主对话及署名轮次")
async def thread_snapshot(
    thread_id: str,
    limit: int | None = Query(default=None, ge=1, le=50),
    before_turn: int | None = Query(default=None, ge=1),
    cursor: str | None = Query(default=None, pattern=r"^[0-9a-f]{64}$"),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """用版本上界固定可见轮次；文件、正文及过程继续由授权的 Run 与会话接口投影。"""
    thread = await owned_thread(db, thread_id, actor.id)
    if limit is None and before_turn is None and cursor is None:
        return api_response(data=await workspace_snapshot(db, thread, actor.id))
    upper = min(before_turn or thread.version, thread.version)
    limit = limit or 20
    # 指定成员通过 AgentSession 保存轮次，语义派发和目录查询另有 WorkspaceDispatch。
    all_turns = select(WorkspaceDispatch.turn.label("turn")).where(
        WorkspaceDispatch.thread_id == thread.id, WorkspaceDispatch.turn < upper,
    ).union(
        select(AgentSession.workspace_turn).where(
            AgentSession.workspace_thread_id == thread.id,
            AgentSession.workspace_turn < upper,
            AgentSession.owner_id == actor.id,
            AgentSession.is_deleted == 0,
        ),
    ).subquery()
    page = list(await db.scalars(
        select(all_turns.c.turn).order_by(all_turns.c.turn.desc()).limit(limit + 1),
    ))
    data = await workspace_snapshot(db, thread, actor.id, page_turns=page[:limit])
    data["next_before"] = page[limit - 1] if len(page) > limit else None
    data["before_turn"] = before_turn
    data["page_turns"] = page[:limit]
    # 先复核当前授权并投影，再比较游标。只看主对话版本会漏掉状态推进和撤权。
    encoded = json.dumps(jsonable_encoder(data), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    current = sha256(encoded.encode()).hexdigest()
    if current == cursor:
        return api_response(data=dict(cursor=current, unchanged=True))
    return api_response(data=dict(data, cursor=current))


async def workspace_snapshot(db: AsyncSession, thread: WorkspaceThread, owner_id: int, *, page_turns: list[int] | None = None) -> dict:
    """读取可访问的阶段、汇总结果及可继续的轮次。"""
    predecessor = aliased(AgentRun)
    query = (
        select(
            AgentSession.workspace_turn.label("turn"),
            AgentSession.title,
            WorkspaceDispatch.mode,
            WorkspaceDispatch.message,
            AgentSession.id.label("session_id"),
            AgentConfig.id.label("agent_id"),
            AgentConfig.name,
            AgentRun.id.label("run_id"),
            AgentRun.state,
            AgentRun.model_id,
            AgentRun.workspace_step.label("step"),
            (AgentRun.workspace_predecessor_id.is_not(None) & (predecessor.state != RunState.COMPLETED)).label("waiting_for_predecessor"),
            AgentRun.failure_code,
        )
        .join(AgentConfig, AgentConfig.id == AgentSession.agent_id)
        .join(AgentRun, AgentRun.session_id == AgentSession.id)
        .outerjoin(predecessor, predecessor.id == AgentRun.workspace_predecessor_id)
        .outerjoin(
            WorkspaceDispatch, (WorkspaceDispatch.thread_id == AgentSession.workspace_thread_id) & (WorkspaceDispatch.turn == AgentSession.workspace_turn)
        )
        .where(
            AgentSession.workspace_thread_id == thread.id,
            AgentSession.workspace_turn < thread.version,
            AgentSession.owner_id == owner_id,
            AgentSession.is_deleted == 0,
            AgentConfig.id.in_(accessible_agent_ids(owner_id)),
        )
        .order_by(AgentSession.workspace_turn, func.coalesce(AgentRun.workspace_step, 0), AgentSession.agent_id)
    )
    data = thread_header(thread)
    if page_turns is not None:
        query = query.where(AgentSession.workspace_turn.in_(page_turns))
    turns = []
    for row in (await db.execute(query)).mappings():
        run = await db.get(AgentRun, row.run_id)
        if await workspace_run_visible(db, run):
            turns.append(dict(row))
    fallback_query = (
        select(WorkspaceDispatch, AgentRun, ModelCatalog.display_name)
        .join(AgentRun, AgentRun.id == WorkspaceDispatch.fallback_run_id)
        .outerjoin(ModelCatalog, ModelCatalog.id == AgentRun.model_id)
        .where(WorkspaceDispatch.thread_id == thread.id, WorkspaceDispatch.turn < thread.version, AgentRun.owner_id == owner_id)
    )
    if page_turns is not None:
        fallback_query = fallback_query.where(WorkspaceDispatch.turn.in_(page_turns))
    fallback_rows = await db.execute(fallback_query.order_by(WorkspaceDispatch.turn))
    for dispatch, run, model_name in fallback_rows:
        if not await workspace_run_visible(db, run):
            continue
        turns.append(
            {
                "turn": dispatch.turn,
                "title": dispatch.message[:128],
                "mode": dispatch.mode,
                "message": dispatch.message,
                "session_id": None,
                "agent_id": None,
                "name": model_name or f"模型 #{run.model_id}",
                "run_id": run.id,
                "state": run.state,
                "model_id": run.model_id,
            },
        )
    data["turns"] = sorted(turns, key=lambda turn: turn["turn"])
    data["coordination"] = {}
    data["uncovered"] = {}
    data["resumed_from"] = {}
    dispatch_query = select(WorkspaceDispatch).where(
        WorkspaceDispatch.thread_id == thread.id,
        WorkspaceDispatch.turn < thread.version,
    ).order_by(WorkspaceDispatch.turn)
    if page_turns is not None:
        dispatch_query = dispatch_query.where(WorkspaceDispatch.turn.in_(page_turns))
    dispatches = await db.scalars(dispatch_query)
    visible = {row["run_id"] for row in turns}
    visible_turns = {row["turn"] for row in turns}
    active_turns = {row["turn"] for row in turns if row["state"] not in TERMINAL_STATES}
    unfinished = {row["turn"] for row in turns if row["state"] in TERMINAL_STATES and row["state"] != RunState.COMPLETED}
    external_visibility = {}
    catalog = None
    for dispatch in dispatches:
        routing = dispatch.routing or {}
        if routing.get("resumed_from") is not None:
            data["resumed_from"][dispatch.turn] = routing["resumed_from"]
        if routing.get("missing") and dispatch.turn in visible_turns:
            data["uncovered"][dispatch.turn] = routing["missing"]
        if routing.get("workflow") and not routing.get("resumed_from") and dispatch.turn in visible_turns:
            release = routing["workflow"]
            data.setdefault("workflows", {})[dispatch.turn] = {
                "id": routing["workflow_id"],
                "name": release["name"],
                "version": release["version"],
                "steps": len(release["steps"]),
            }
        if dispatch.coordination is None:
            continue
        if dispatch.coordination == WorkspaceCoordination.PENDING:
            active_turns.add(dispatch.turn)
        elif dispatch.coordination == WorkspaceCoordination.CANCELLED and (
            dispatch.turn in visible_turns or visible.intersection(routing.get("reused_run_ids", []))
        ):
            unfinished.add(dispatch.turn)
        followup = dispatch.followup
        if followup and (
            followup["requester_run_id"] not in visible
            or not await can_use_agent(db, followup["target_agent_id"], owner_id)
        ):
            followup = None
        summary = dispatch.summary
        if summary:
            if page_turns is not None:
                for item in [*summary["sources"], *summary["missing"]]:
                    run_id = item["run_id"]
                    if run_id in visible or item["turn"] in page_turns or run_id in external_visibility:
                        continue
                    run = await db.get(AgentRun, run_id)
                    session = await db.get(AgentSession, run.session_id) if run is not None and run.session_id else None
                    external_visibility[run_id] = (
                        run is not None and run.owner_id == owner_id
                        and await workspace_origin(db, run) == (thread.id, item["turn"])
                        and (run.session_id is None or (session is not None and not session.is_deleted))
                        and await workspace_run_visible(db, run)
                    )
            allowed = visible | {run_id for run_id, is_visible in external_visibility.items() if is_visible}
            sources = [item for item in summary["sources"] if item["run_id"] in allowed]
            missing = [item for item in summary["missing"] if item["run_id"] in allowed]
            summary = dict(
                answer=summary["answer"] if len(sources) == len(summary["sources"]) and len(missing) == len(summary["missing"]) else "",
                sources=sources,
                missing=missing,
                reconciliation=[item for item in summary.get("reconciliation", []) if item["run_id"] in allowed],
                followup_reason=summary.get("followup_reason") if followup else None,
            )
        data["coordination"][dispatch.turn] = dict(
            state=dispatch.coordination,
            summary=summary,
            followup=followup,
            message=dispatch.message,
            mode=dispatch.mode,
        )
        if routing.get("agent_catalog"):
            if catalog is None:
                catalog = await workspace_agent_catalog(db, owner_id)
            data["coordination"][dispatch.turn]["catalog"] = catalog
    resumed_parents = set(data["resumed_from"].values())
    if page_turns is not None:
        if unfinished:
            parent = WorkspaceDispatch.routing["resumed_from"].as_integer()
            resumed_parents.update(await db.scalars(select(parent).where(
                WorkspaceDispatch.thread_id == thread.id, WorkspaceDispatch.turn < thread.version, parent.in_(unfinished),
            )))
        # 分页浏览旧轮次时仍需知道是否有活跃工作，避免误启新轮次。
        active_child = select(AgentSession.workspace_turn).join(AgentRun, AgentRun.session_id == AgentSession.id).where(
            AgentSession.workspace_thread_id == thread.id,
            AgentSession.workspace_turn < thread.version,
            AgentSession.owner_id == owner_id,
            AgentRun.state.not_in(TERMINAL_STATES),
        )
        active_dispatch = select(WorkspaceDispatch.turn).outerjoin(AgentRun, AgentRun.id == WorkspaceDispatch.fallback_run_id).where(
            WorkspaceDispatch.thread_id == thread.id,
            WorkspaceDispatch.turn < thread.version,
            or_(WorkspaceDispatch.coordination == WorkspaceCoordination.PENDING, AgentRun.state.not_in(TERMINAL_STATES)),
        )
        active = active_child.union_all(active_dispatch).subquery()
        active_turn = await db.scalar(select(func.max(active.c[0])))
        if active_turn is not None:
            active_turns.add(active_turn)
    data["resumed_from"] = {turn: parent for turn, parent in data["resumed_from"].items() if turn in visible_turns or turn in data["coordination"]}
    data["active_turn"] = max(active_turns, default=None)
    data["continuable_turns"] = sorted(unfinished - active_turns - resumed_parents, reverse=True)
    return data


@router.post("/threads/{thread_id}/turns/{turn}/cancel", summary="停止工作区整轮任务")
async def cancel_workspace_turn(thread_id: str, turn: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """原子停止后续派发、汇总和本轮尚未结束的任务。"""
    await owned_thread(db, thread_id, actor.id)
    cancelled = await db.execute(
        update(WorkspaceDispatch)
        .where(WorkspaceDispatch.thread_id == thread_id, WorkspaceDispatch.turn == turn, WorkspaceDispatch.coordination == WorkspaceCoordination.PENDING)
        .values(coordination=WorkspaceCoordination.CANCELLED, lease_token=None, lease_until=None),
    )
    runs = await workspace_runs(db, thread_id, actor.id, turn, lock=True)
    if not runs and not cancelled.rowcount:
        raise CustomException(status_code=404, custom_code=10002, detail="工作区轮次不存在")
    for run in runs:
        if run.state not in TERMINAL_STATES:
            await request_cancel(db, run.id, actor.id)
    await db.commit()
    return api_response(message="已请求停止本轮")


@router.post("/threads/{thread_id}/runs/{run_id}/approval", summary="提交工作区普通对话的工具审批决定")
async def approve_workspace_run(
    thread_id: str,
    run_id: str,
    body: WorkspaceApprovalIn,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """仅允许在所属主对话处理普通模型 Run 的单次审批。"""
    thread = await owned_thread(db, thread_id, actor.id)
    require_active_thread(thread)
    run = await db.scalar(
        select(AgentRun)
        .join(WorkspaceDispatch, WorkspaceDispatch.fallback_run_id == AgentRun.id)
        .where(WorkspaceDispatch.thread_id == thread_id, AgentRun.id == run_id, AgentRun.owner_id == actor.id),
    )
    if run is None or not await workspace_run_visible(db, run):
        raise CustomException(status_code=404, custom_code=10002, detail="运行不存在")
    try:
        actions = [item.model_dump(mode="json") for item in body.decisions] if body.decisions is not None else None
        await decide_approval(db, run.id, actor.id, body.decision, expected_approval_id=str(body.approval_id), decisions=actions)
    except (RunConflictError, ValueError):
        raise protocol_conflict("审批已变化或逐项决定无效，请刷新后重试") from None
    await db.commit()
    return api_response(message="工具审批已记录")


@router.post("/threads/{thread_id}/ag-ui", summary="向指定工作区成员提交本轮任务")
async def submit_turn(
    thread_id: UUID,
    body: RunAgentInput,
    request: Request,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """原子占用主对话版本，建立子会话与正式 Run，并返回其公开协议流。"""
    thread = await owned_thread(db, str(thread_id), actor.id)
    require_active_thread(thread)
    if body.thread_id != thread.id or body.resume or len(body.messages) != 1 or not isinstance(body.forwarded_props, dict):
        raise protocol_conflict("工作区发言需要本轮用户消息、指定成员和主对话版本")
    props = dict(body.forwarded_props)
    agent_id = props.pop("agent_id", None)
    version = props.pop("expected_thread_version", None)
    if type(agent_id) is not int or agent_id < 1 or type(version) is not int or version < 1 or "expected_session_version" in props:
        raise protocol_conflict("指定成员或主对话版本无效")
    agent = await db.get(AgentConfig, agent_id)
    if agent is None or agent.is_deleted or not await can_use_agent(db, agent_id, actor.id):
        raise CustomException(status_code=404, custom_code=10002, detail="智能体不存在")
    session_id = str(uuid5(thread_id, body.run_id))
    source_ids = None
    # 条件更新串行化同一主对话的创建；失败的校验随请求事务一起回滚。
    claim = await claim_thread(db, thread, version)
    session = await db.get(AgentSession, session_id)
    if session is not None:
        if claim or session.agent_id != agent_id or session.workspace_turn != version or session.workspace_thread_id != thread.id:
            raise protocol_conflict("重复提交的轮次、成员或版本已变化")
        await db.rollback()
        await db.refresh(actor)
    else:
        require_workspace_dispatch()
        if not claim:
            raise protocol_conflict("主对话已更新，请刷新后提交")
        await ensure_idle(db, thread)
        await initialize_workspace_budget(db, thread.id, version)
        content = body.messages[0].content
        if not isinstance(content, str) or not content.strip():
            raise protocol_conflict("请输入本轮任务")
        title_from_first_message(thread, content.strip())
        recent = await workspace_history(db, thread.id, actor.id, version)
        source_ids = [item["run_id"] for item in recent if item["agent_id"] == agent_id][:1]
        session = AgentSession(
            id=session_id,
            workspace_thread_id=thread.id,
            workspace_turn=version,
            owner_id=actor.id,
            agent_id=agent_id,
            thread_id=str(uuid4()),
            title=content.strip()[:128],
            model_id=agent.default_model_id,
        )
        db.add(session)
        await db.flush()
    props["expected_session_version"] = 1
    child = body.model_copy(update=dict(thread_id=session_id, forwarded_props=props))
    return await submit_agent_input(agent_id, child, request, actor, db, workspace=True, workspace_source_ids=source_ids)


class DispatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    mode: Literal[WorkspaceMode.AUTO, WorkspaceMode.COLLABORATE] = Field(description="主对话协同模式", examples=["auto"])
    request_id: UUID = Field(description="本次请求的稳定 UUID", examples=["550e8400-e29b-41d4-a716-446655440000"])
    expected_version: int = Field(ge=1, strict=True, description="主对话版本", examples=[1])
    message: str = Field(min_length=1, max_length=32768, description="用户任务或问题", examples=["生成本月销售额明细"])
    artifact_ids: list[ArtifactId] = Field(default_factory=list, max_length=5, description="本轮用户上传的附件", examples=[[]])
    context_artifact_ids: list[ArtifactId] = Field(default_factory=list, max_length=5, description="允许读取正文的附件", examples=[[]])
    member_ids: list[int] = Field(default_factory=list, description="协作可使用的参与者范围", examples=[[1, 2]])
    consult_all: bool = Field(default=False, description="向所有指定成员发送同一问题", examples=[True])
    resume_turn: int | None = Field(default=None, ge=1, strict=True, description="显式继续的原轮次", examples=[1])


async def dispatch_response(db: AsyncSession, thread_id: str, body: DispatchIn, fingerprint: str):
    """重试时仅确认同一主轮次，子任务与内容通过当前授权快照读取。"""
    previous = await db.scalar(select(WorkspaceDispatch).where(WorkspaceDispatch.thread_id == thread_id, WorkspaceDispatch.request_id == str(body.request_id)))
    if previous is None:
        return None
    if previous.fingerprint != fingerprint:
        raise protocol_conflict("同一请求已用于另一条消息或模式")
    return api_response(
        data={
            "turn": previous.turn,
        },
    )


async def record_workspace_catalog(db: AsyncSession, thread: WorkspaceThread, body: DispatchIn, fingerprint: str):
    """在主对话记录目录查询，无需 Worker 执行。"""
    if not await claim_thread(db, thread, body.expected_version):
        existing = await dispatch_response(db, thread.id, body, fingerprint)
        if existing:
            return existing
        raise protocol_conflict("主对话已更新，请刷新后发送")
    title_from_first_message(thread, body.message)
    db.add(WorkspaceDispatch(
        thread_id=thread.id,
        turn=body.expected_version,
        request_id=str(body.request_id),
        fingerprint=fingerprint,
        mode=body.mode,
        message=body.message,
        coordination=WorkspaceCoordination.COMPLETED,
        routing=dict(agent_catalog=True),
    ))
    await db.commit()
    return api_response(code=201, http_code=201, data=dict(turn=body.expected_version))


async def continue_workspace_turn(db: AsyncSession, thread: WorkspaceThread, actor: Admin, body: DispatchIn, fingerprint: str, turn: int):
    """创建关联续跑轮次，保留已完成的阶段和匹配计划。"""
    if not await claim_thread(db, thread, body.expected_version):
        existing = await dispatch_response(db, thread.id, body, fingerprint)
        if existing:
            return existing
        raise protocol_conflict("主对话已更新，请刷新后继续")
    await ensure_idle(db, thread)
    original = await db.get(WorkspaceDispatch, (thread.id, turn))
    plan = (original.routing or {}) if original else {}
    runs = await workspace_runs(db, thread.id, actor.id, turn, lock=True)
    retries = [run for run in runs if run.state != RunState.COMPLETED]
    reuse_ids = list(dict.fromkeys([*plan.get("reused_run_ids", []), *(run.id for run in runs if run.state == RunState.COMPLETED)]))
    reused = [await db.get(AgentRun, run_id) for run_id in reuse_ids]
    for run in [*runs, *reused]:
        if run is None or run.owner_id != actor.id or not await workspace_run_visible(db, run):
            raise protocol_conflict("原任务或前序交付的访问权限已变化，请重新提交")
    await ensure_workspace_retry_safe(db, retries)
    if original is None and not retries:
        raise protocol_conflict("原轮次已经结束")
    original_message = original.message if original else (await workspace_retry_input(db, retries[0]))[0]
    ordinary = bool(original and original.fallback_run_id)
    source_ids = plan.get("source_run_ids", [])
    for source_id in source_ids:
        if not await workspace_run_visible(db, await db.get(AgentRun, source_id)):
            raise protocol_conflict("原轮次引用的交付权限已变化，请重新提交")
    coordinating = not ordinary and ((original is not None and original.coordination is not None) or len(retries) > 1 or bool(reuse_ids))
    dispatch = WorkspaceDispatch(
        thread_id=thread.id,
        turn=body.expected_version,
        request_id=str(body.request_id),
        fingerprint=fingerprint,
        mode=original.mode if original else WorkspaceMode.MANUAL,
        message=original_message,
        coordination=WorkspaceCoordination.PENDING if coordinating else None,
        routing=dict(plan, resumed_from=turn, reused_run_ids=reuse_ids),
    )
    db.add(dispatch)
    await initialize_workspace_budget(db, thread.id, dispatch.turn)
    if ordinary:
        if not retries:
            raise protocol_conflict("原轮次已经结束")
        text, attachments, context = await workspace_retry_input(db, retries[0])
        fallback = await create_fallback_run(
            db,
            thread,
            body.model_copy(update=dict(message=text, artifact_ids=attachments, context_artifact_ids=context)),
        )
        fallback.workspace_source_ids = retries[0].workspace_source_ids
        dispatch.fallback_run_id = fallback.id
    else:
        agents = {}
        for agent_id in sorted({run.agent_id for run in retries}):
            agent = await db.get(AgentConfig, agent_id, with_for_update=True, populate_existing=True)
            if agent is None or not agent.enabled or agent.is_deleted or not await can_use_agent(db, agent.id, actor.id):
                raise protocol_conflict("原成员当前不可用，请重新提交")
            agents[agent.id] = agent
        replacements = {}
        serial = plan.get("execution") == WorkspaceExecution.SEQUENTIAL
        for previous in sorted(retries, key=lambda run: run.workspace_step or 0):
            session = await db.get(AgentSession, previous.session_id)
            if session is None or session.is_deleted:
                raise protocol_conflict("原任务的会话已不可用")
            text, attachments, context = await workspace_retry_input(db, previous)
            prior = replacements.get(previous.workspace_predecessor_id)
            inputs = list(previous.workspace_source_ids or [])
            if serial and previous.workspace_step is not None:
                inputs.extend(run.id for run in reused if run.workspace_step is not None and run.workspace_step < previous.workspace_step)
            if prior is None and previous.workspace_predecessor_id is not None:
                if previous.workspace_predecessor_id not in reuse_ids:
                    raise protocol_conflict("原计划的前序阶段已不可用，请重新提交")
                inputs.append(previous.workspace_predecessor_id)
            new_run = await create_workspace_run(
                db,
                thread.id,
                dispatch.turn,
                actor,
                agents[previous.agent_id],
                session.title,
                text,
                source_ids=list(dict.fromkeys(inputs)),
                artifact_ids=attachments,
                context_artifact_ids=context,
                bounded=coordinating,
            )
            new_run.workspace_step = previous.workspace_step
            new_run.workspace_predecessor_id = prior.id if prior else None
            replacements[previous.id] = new_run
    await db.commit()
    return api_response(code=201, http_code=201, data=dict(turn=dispatch.turn))


@router.post("/threads/{thread_id}/dispatch", summary="按协同模式语义匹配并派发本轮任务")
async def route_turn(thread_id: str, body: DispatchIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """先完成只读语义决策，再原子保存全部子任务和执行快照。"""
    thread = await owned_thread(db, thread_id, actor.id)
    legacy_fields = {"member_ids", "consult_all"} if not body.member_ids and not body.consult_all else set()
    if body.resume_turn is None:
        legacy_fields.add("resume_turn")
    fingerprint = sha256(body.model_dump_json(exclude=legacy_fields).encode()).hexdigest()
    existing = await dispatch_response(db, thread.id, body, fingerprint)
    if existing:
        return existing
    require_active_thread(thread)
    if thread.version != body.expected_version:
        raise protocol_conflict("主对话已更新，请刷新后发送")
    if not body.artifact_ids and not body.context_artifact_ids and body.resume_turn is None and is_workspace_catalog_request(body.message):
        return await record_workspace_catalog(db, thread, body, fingerprint)
    require_workspace_dispatch()
    continuing = not body.artifact_ids and not body.context_artifact_ids and is_workspace_continue(body.message)
    source_ids_for_continue = None
    if body.resume_turn is not None and not continuing:
        raise protocol_conflict("继续原轮次时请使用「继续执行」")
    if continuing:
        snapshot = await workspace_snapshot(db, thread, actor.id)
        if snapshot["active_turn"] is not None:
            focus = snapshot["active_turn"]
            approvals = any(item["turn"] == focus and item["state"] == RunState.WAITING_FOR_APPROVAL for item in snapshot["turns"])
            notice = "本轮有待审批事项，请在任务卡片处理。" if approvals else "已定位当前轮次，可查看最新进度。"
            return api_response(data=dict(focus_turn=focus, notice=notice))
        targets = snapshot["continuable_turns"]
        if body.resume_turn is not None:
            if body.resume_turn not in targets:
                raise protocol_conflict("该轮次已继续或当前无法继续，请刷新后查看")
            return await continue_workspace_turn(db, thread, actor, body, fingerprint, body.resume_turn)
        if len(targets) > 1:
            return api_response(data=dict(question="有多个未完成的轮次，请展开对应轮次并选择「继续执行」。", continuation_options=targets))
        if targets:
            return await continue_workspace_turn(db, thread, actor, body, fingerprint, targets[0])
        history = await workspace_history(db, thread_id, actor.id, body.expected_version, limit=3)
        latest_model_turn = max(
            (item["turn"] for item in snapshot["turns"] if item["agent_id"] is None and item["state"] == RunState.COMPLETED),
            default=0,
        )
        if not history and not latest_model_turn:
            return api_response(data=dict(question="当前主对话没有可继续的任务或对话，请补充想继续的内容。"))
        latest_agent_turn = max((item["turn"] for item in history), default=0)
        source_ids_for_continue = [item["run_id"] for item in history if item["turn"] == latest_agent_turn and latest_agent_turn > latest_model_turn]
    await ensure_idle(db, thread)
    scope = set(body.member_ids)
    if (
        len(scope) != len(body.member_ids)
        or (scope and body.mode != WorkspaceMode.COLLABORATE)
        or (body.consult_all and len(scope) < 2)
    ):
        raise protocol_conflict("协作范围或同题征询选项无效")
    rows = await db.execute(
        select(
            AgentConfig.id,
            AgentConfig.name,
            AgentConfig.description,
            AgentConfig.workspace_aliases,
            AgentConfig.version,
            ModelCatalog.verified_capabilities,
        )
        .join(ModelCatalog, ModelCatalog.id == AgentConfig.default_model_id)
        .join(ProviderConnection, ProviderConnection.id == ModelCatalog.provider_id)
        .where(
            AgentConfig.id.in_(accessible_agent_ids(actor.id)),
            AgentConfig.enabled.is_(True),
            ModelCatalog.status == 1,
            ModelCatalog.is_deleted == 0,
            ModelCatalog.availability_failure.is_(None),
            ProviderConnection.is_deleted == 0,
            ProviderConnection.status == 1,
        )
        .order_by(AgentConfig.id),
    )
    candidates = []
    versions = {}
    for agent_id, name, description, aliases, version, capabilities in rows:
        if ModelCapability.TEXT in (capabilities or []) and (not scope or agent_id in scope):
            candidates.append(dict(id=agent_id, name=name, aliases=aliases or [], description=(description or "")[:500], model_capabilities=capabilities))
            versions[agent_id] = version
    if scope and scope != versions.keys():
        raise protocol_conflict("协作范围内有成员当前不可用，请重新选择")
    recent = await workspace_history(db, thread_id, actor.id, body.expected_version)
    if source_ids_for_continue is not None:
        decision = Decision(assignments=[], question="", source_run_ids=source_ids_for_continue)
    elif body.consult_all:
        decision = Decision(assignments=[Assignment(agent_id=agent_id, task="独立回答本轮问题") for agent_id in body.member_ids], question="")
    else:
        if not await initialize_workspace_budget(db, thread.id, body.expected_version, before_claim=True):
            existing = await dispatch_response(db, thread.id, body, fingerprint)
            if existing:
                return existing
            raise protocol_conflict("匹配期间主对话已更新，请刷新后发送")
        await db.commit()
        decision = await plan_workspace_tasks(
            db, body.mode, body.message, candidates, recent,
            budget_identity=(thread.id, body.expected_version), preferred_model_id=thread.model_id,
        )
    if decision.agent_catalog and not decision.assignments and not body.artifact_ids and not body.context_artifact_ids:
        return await record_workspace_catalog(db, thread, body, fingerprint)
    if decision.question or (not continuing and not decision.assignments and (body.mode == WorkspaceMode.COLLABORATE or decision.missing)):
        return api_response(
            data={
                "question": decision.question or ("未找到能处理以下阶段的 Agent：" + "、".join(decision.missing) if decision.missing
                    else "没有找到可参与协作的 Agent，可切换为自动匹配继续对话。"),
            },
        )
    if not await claim_thread(db, thread, body.expected_version):
        existing = await dispatch_response(db, thread.id, body, fingerprint)
        if existing:
            return existing
        raise protocol_conflict("匹配期间主对话已更新，请刷新后发送")
    await ensure_idle(db, thread)
    source_ids = decision.source_run_ids
    for source_id in source_ids:
        source = await db.get(AgentRun, source_id)
        if source is None or not await workspace_run_visible(db, source):
            raise protocol_conflict("引用的历史交付权限已变化，请重新发送")
    title_from_first_message(thread, body.message)
    multiple = len(decision.assignments) > 1
    sequential = multiple and decision.execution == WorkspaceExecution.SEQUENTIAL
    coordinating = multiple or bool(source_ids and decision.assignments)
    dispatch = WorkspaceDispatch(
        thread_id=thread_id,
        turn=body.expected_version,
        mode=WorkspaceMode.AUTO if continuing else body.mode,
        message=body.message,
        request_id=str(body.request_id),
        fingerprint=fingerprint,
        coordination=WorkspaceCoordination.PENDING if coordinating else None,
        allow_followup=len(decision.assignments) == 2 and decision.allow_followup and get_config().WORKSPACE_CHAT_FOLLOWUP_ENABLED,
        routing=dict(
            policy_version=3,
            agent_ids=[item.agent_id for item in decision.assignments],
            candidate_versions={item.agent_id: versions[item.agent_id] for item in decision.assignments},
            assignments=[item.model_dump() for item in decision.assignments],
            missing=decision.missing,
            source_run_ids=source_ids,
            member_ids=body.member_ids,
            consult_all=body.consult_all,
            execution=decision.execution,
        ),
    )
    db.add(dispatch)
    await initialize_workspace_budget(db, thread.id, dispatch.turn)
    if not decision.assignments:
        run = await create_fallback_run(db, thread, body)
        run.workspace_source_ids = source_ids or None
        dispatch.fallback_run_id = run.id
    agents = {}
    for assignment in sorted(decision.assignments, key=lambda item: item.agent_id):
        agent = await db.get(AgentConfig, assignment.agent_id, with_for_update=True, populate_existing=True)
        if (
            agent is None
            or agent.is_deleted
            or not agent.enabled
            or agent.version != versions.get(assignment.agent_id)
            or not await can_use_agent(db, assignment.agent_id, actor.id)
        ):
            raise protocol_conflict("匹配的成员配置或共享权限已变化，请重新发送")
        agents[agent.id] = agent
    predecessor_id = None
    for position, assignment in enumerate(decision.assignments, start=1):
        agent = agents[assignment.agent_id]
        text = body.message
        if multiple or assignment.deliverable:
            instruction = "请完成本阶段交付，后续成员会接收本轮产出。" if sequential else "请仅完成上述分工。"
            if assignment.deliverable:
                instruction += f"本阶段预期交付：{assignment.deliverable}。请注明未取得的产物和未实际执行的验证。"
            if dispatch.allow_followup:
                instruction += "确需另一成员的具体证据时，若补证工具可用，请用它提出问题，并继续交付已核实结果。"
            if multiple:
                instruction += RECONCILIATION_INSTRUCTION
            text = f"本轮你负责：{assignment.task}\n{instruction}\n用户原始需求：\n{body.message}"
            if len(text) > 32768:
                raise protocol_conflict("分工与消息合计超过输入上限，请拆分长文本或作为附件发送")
        run = await create_workspace_run(
            db,
            thread.id,
            body.expected_version,
            actor,
            agent,
            assignment.task,
            text,
            source_ids=source_ids,
            artifact_ids=body.artifact_ids,
            context_artifact_ids=body.context_artifact_ids,
            bounded=coordinating,
        )
        if sequential:
            run.workspace_step = position
            run.workspace_predecessor_id = predecessor_id
            predecessor_id = run.id
    await db.commit()
    return api_response(
        code=201,
        http_code=201,
        data={
            "turn": body.expected_version,
        },
    )


async def create_fallback_run(db: AsyncSession, thread: WorkspaceThread, body: DispatchIn) -> AgentRun:
    """创建普通模型 Run，沿用会话的附件校验和内置工具审批。"""
    models = await workspace_text_models(db, thread.model_id, lock=True)
    if not models:
        detail = "所选模型暂不可用，请选择其他模型" if thread.model_id else "缺少可用的已验证文本模型，请检查模型目录"
        raise protocol_conflict(detail)
    model, _ = models[0]
    context_ids = set(body.context_artifact_ids)
    if len(context_ids) != len(body.context_artifact_ids) or not context_ids <= set(body.artifact_ids):
        raise CustomException(status_code=400, custom_code=10006, detail="模型上下文附件必须是未重复的消息附件")
    artifacts = await _uploaded_artifacts(db, thread.owner_id, body.artifact_ids)
    if artifacts:
        await _check_context_files(artifacts, context_ids, model)
    run = await create_run(
        db,
        thread.owner_id,
        model_id=model.id,
        input_text=body.message,
        enable_text_artifact_tool=ModelCapability.TOOLS in (model.verified_capabilities or []),
    )
    run.ag_ui_run_id = str(body.request_id)
    if artifacts:
        await save_run_attachments(db, run.id, artifacts, context_ids)
    return run
