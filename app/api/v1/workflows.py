# -*- coding: utf-8 -*-
# @Time    : 2026-12-04 15:15:25
# @Author  : yangyuexiong
# @File    : workflows.py

"""保存、发布并执行有序 Agent Workflow。"""

from hashlib import sha256
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.workspace.workspace_threads import require_workspace_dispatch
from app.api.dependencies import run_defaults, workspace_settings
from app.core.workspace_settings import WorkspaceSettings
from app.core.custom_exception import CustomException
from app.core.enums import AuditResourceType, WorkspaceCoordination, WorkspaceDeliveryContract, WorkspaceExecution, WorkspaceMode
from app.core.response import api_response
from app.core.security import get_current_admin
from app.db.session import get_db_session
from app.models.identity.admin import Admin
from app.models.agents.agent_config import AgentConfig
from app.models.workflows.workflow import Workflow
from app.models.workspace.workspace_thread import WorkspaceDispatch, WorkspaceThread
from app.services.agents.agent_access import can_use_agent
from app.services.identity.identity import audit
from app.services.runs.run_manager import RunConflictError, RunDefaults
from app.services.sessions.session_models import validate_session_model
from app.services.workspace.workspace_budget import initialize_workspace_budget
from app.services.workspace.workspace_coordination import MAX_MEMBER_MODEL_CALLS, create_workspace_run

router = APIRouter(prefix="/workflows", tags=["workflows"])


class WorkflowStepIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    agent_id: int = Field(gt=0, strict=True, description="执行该步骤的智能体 ID", examples=[1])
    task: str = Field(min_length=1, max_length=2000, description="交给该智能体的步骤指令", examples=["从知识库提取需要核对的数据"])


class WorkflowDraftIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=128, description="工作流草稿名称", examples=["两步对账"])
    delivery_contract: WorkspaceDeliveryContract = Field(
        default=WorkspaceDeliveryContract.GENERAL,
        description="工作流交付契约",
        examples=["reconciliation"],
    )
    steps: list[WorkflowStepIn] = Field(
        min_length=1,
        max_length=20,
        description="按执行顺序排列的智能体步骤",
        examples=[
            [
                {
                    "agent_id": 1,
                    "task": "从知识库提取需要核对的数据",
                },
            ],
        ],
    )


class WorkflowVersionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(ge=1, strict=True, description="客户端读取到的草稿版本", examples=[1])


class WorkflowEditIn(WorkflowDraftIn, WorkflowVersionIn):
    pass


class WorkflowExecuteIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    published_version: int = Field(ge=1, strict=True, description="指定执行的发布版本", examples=[1])
    request_id: UUID = Field(description="重试同一次执行时复用的请求 ID", examples=["550e8400-e29b-41d4-a716-446655440000"])
    input: str = Field(min_length=1, max_length=28000, description="本次工作流需要处理的用户需求", examples=["核对本月明细并说明差异"])


def _conflict(message: str) -> CustomException:
    """构造发布、保存或派发发生状态冲突时的业务异常。"""
    return CustomException(status_code=409, custom_code=10005, detail=message)


def _response(data: dict[str, object], *, created: bool = False) -> JSONResponse:
    """构造禁止缓存的私有工作流响应，并标明是否新建记录。"""
    code = 201 if created else 200
    response = api_response(http_code=code, code=code, data=data, datetime_format=False, is_pop=False)
    response.headers["Cache-Control"] = "private, no-store"
    return response


def _summary(workflow: Workflow) -> dict[str, object]:
    """生成目录使用的工作流摘要。"""
    return {
        "id": workflow.id,
        "name": workflow.name,
        "version": workflow.version,
        "published_version": workflow.published["version"] if workflow.published else None,
        "step_count": len(workflow.steps),
        "updated_at": workflow.updated_at.isoformat(),
    }


def _detail(workflow: Workflow, settings: WorkspaceSettings) -> dict[str, object]:
    """在摘要上补充草稿步骤和当前发布快照。"""
    budget_warning = None
    if workflow.published:
        limit = settings.workflow_max_calls
        step_count = len(workflow.published["steps"])
        summary_calls = int(workflow.published.get("delivery_contract") == WorkspaceDeliveryContract.RECONCILIATION)
        upper_bound = step_count * MAX_MEMBER_MODEL_CALLS + summary_calls
        if upper_bound > limit:
            budget_warning = f"发布版本最多可能使用 {upper_bound} 次模型调用，当前每轮上限为 {limit} 次。额度用尽时会保留已完成的步骤。"
    return {
        **_summary(workflow),
        "steps": workflow.steps,
        "delivery_contract": workflow.delivery_contract,
        "published": workflow.published,
        "budget_warning": budget_warning,
    }


async def _owned_workflow(db: AsyncSession, workflow_id: int, owner_id: int) -> Workflow:
    """读取当前用户拥有的工作流，统一处理不存在和不可访问的记录。"""
    workflow = await db.get(Workflow, workflow_id, populate_existing=True)
    if workflow is None or workflow.owner_id != owner_id:
        raise CustomException(status_code=404, custom_code=10002, detail="Workflow 不存在")
    return workflow


async def _available_agents(db: AsyncSession, owner_id: int, steps: list[dict], *, runnable: bool = False) -> dict[int, AgentConfig]:
    """锁定步骤涉及的智能体，核对使用权限并按需检查模型是否可运行。"""
    agents = {}
    # 所有工作区派发都按 Agent ID 加锁。
    for agent_id in sorted({step["agent_id"] for step in steps}):
        agent = await db.get(AgentConfig, agent_id, with_for_update=True, populate_existing=True)
        if agent is None or agent.is_deleted or not agent.enabled or not await can_use_agent(db, agent_id, owner_id):
            raise _conflict("流程含有已停用或失去权限的 Agent，请重新选择")
        if runnable:
            await validate_session_model(db, agent, agent.default_model_id)
        agents[agent_id] = agent
    return agents


async def _update(db: AsyncSession, workflow: Workflow, expected_version: int, *, action: str, **changes: object) -> None:
    """按预期版本原子更新工作流，并刷新提交后的记录。"""
    scope = (Workflow.id == workflow.id, Workflow.owner_id == workflow.owner_id, Workflow.version == expected_version)
    statement = update(Workflow).where(*scope).values(**changes).execution_options(synchronize_session=False)
    claimed = await db.execute(statement)
    if claimed.rowcount != 1:
        raise _conflict("Workflow 草稿已更新，请重新打开后操作")
    audit(db, action, actor_id=workflow.owner_id, resource_type=AuditResourceType.WORKFLOW, resource_id=str(workflow.id))
    await db.commit()
    await db.refresh(workflow)


@router.get("", summary="读取我的 Workflow 目录")
async def list_workflows(
    before: int | None = Query(None, ge=1),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
) -> JSONResponse:
    """按工作流 ID 倒序分页读取当前用户的工作流摘要。"""
    query = select(Workflow).where(Workflow.owner_id == actor.id)
    if before is not None:
        query = query.where(Workflow.id < before)
    rows = (await db.scalars(query.order_by(Workflow.id.desc()).limit(21))).all()
    data = {
        "items": [_summary(row) for row in rows[:20]],
        "next_before": rows[19].id if len(rows) > 20 else None,
    }
    return _response(data)


@router.get("/{workflow_id}", summary="读取 Workflow 草稿和当前发布版本")
async def read_workflow(
    workflow_id: int,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
    settings: WorkspaceSettings = Depends(workspace_settings),
) -> JSONResponse:
    """读取当前用户的工作流草稿和最新发布版本。"""
    return _response(_detail(await _owned_workflow(db, workflow_id, actor.id), settings))


@router.post("", summary="新建 Workflow 草稿")
async def create_workflow(
    body: WorkflowDraftIn,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
    settings: WorkspaceSettings = Depends(workspace_settings),
) -> JSONResponse:
    """验证步骤的智能体访问权限并创建初始草稿。"""
    data = body.model_dump()
    await _available_agents(db, actor.id, data["steps"])
    workflow = Workflow(owner_id=actor.id, **data)
    db.add(workflow)
    await db.flush()
    audit(db, "workflow.create", actor_id=actor.id, resource_type=AuditResourceType.WORKFLOW, resource_id=str(workflow.id))
    await db.commit()
    await db.refresh(workflow)
    return _response(_detail(workflow, settings), created=True)


@router.put("/{workflow_id}", summary="按草稿版本保存 Workflow")
async def update_workflow(
    workflow_id: int,
    body: WorkflowEditIn,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
    settings: WorkspaceSettings = Depends(workspace_settings),
) -> JSONResponse:
    """校验草稿预期版本及步骤权限，保存修改并推进草稿版本。"""
    workflow = await _owned_workflow(db, workflow_id, actor.id)
    data = body.model_dump(exclude={"expected_version"}, exclude_unset=True)
    await _available_agents(db, actor.id, data["steps"])
    await _update(db, workflow, body.expected_version, action="workflow.update", version=body.expected_version + 1, **data)
    return _response(_detail(workflow, settings))


@router.post("/{workflow_id}/publish", summary="发布 Workflow 草稿")
async def publish_workflow(
    workflow_id: int,
    body: WorkflowVersionIn,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
    settings: WorkspaceSettings = Depends(workspace_settings),
) -> JSONResponse:
    """校验步骤可运行后，将指定草稿版本保存为发布快照。"""
    workflow = await _owned_workflow(db, workflow_id, actor.id)
    if workflow.version != body.expected_version:
        raise _conflict("Workflow 草稿已更新，请重新打开后发布")
    await _available_agents(db, actor.id, workflow.steps, runnable=True)
    snapshot = {
        "version": workflow.version,
        "name": workflow.name,
        "steps": workflow.steps,
        "delivery_contract": workflow.delivery_contract,
    }
    await _update(db, workflow, body.expected_version, action="workflow.publish", published=snapshot)
    return _response(_detail(workflow, settings))


async def _existing_execution(db: AsyncSession, owner_id: int, thread_id: str, fingerprint: str) -> bool:
    """确认同一请求是否已派发，拒绝复用请求 ID 执行不同内容。"""
    thread = await db.get(WorkspaceThread, thread_id)
    if thread is None:
        return False
    dispatch = await db.get(WorkspaceDispatch, (thread_id, 1))
    if thread.owner_id != owner_id or thread.is_deleted or dispatch is None or dispatch.fingerprint != fingerprint:
        raise _conflict("运行请求已使用，请重新发起")
    return True


@router.post("/{workflow_id}/execute", summary="按发布版本派发 Workflow")
async def execute_workflow(
    workflow_id: int,
    body: WorkflowExecuteIn,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
    settings: WorkspaceSettings = Depends(workspace_settings),
    defaults: RunDefaults = Depends(run_defaults),
) -> JSONResponse:
    """幂等派发指定的发布版本，并在同一事务中建立顺序依赖。"""
    owner_id = actor.id
    workflow = await _owned_workflow(db, workflow_id, owner_id)
    thread_id = str(uuid5(NAMESPACE_URL, f"y-point/workflows/{owner_id}/{workflow_id}/{body.request_id}"))
    fingerprint = sha256(body.model_dump_json().encode()).hexdigest()
    result = {
        "thread_id": thread_id,
        "turn": 1,
        "published_version": body.published_version,
    }
    if await _existing_execution(db, owner_id, thread_id, fingerprint):
        return _response(result)
    require_workspace_dispatch(settings.dispatch_enabled)
    snapshot = workflow.published
    if snapshot is None or snapshot["version"] != body.published_version:
        raise _conflict("Workflow 发布版本已更新，请刷新后运行")
    steps = snapshot["steps"]
    contract = WorkspaceDeliveryContract(snapshot.get("delivery_contract", WorkspaceDeliveryContract.GENERAL))
    try:
        db.add(WorkspaceThread(id=thread_id, owner_id=owner_id, title=snapshot["name"], title_pending=False, version=2))
        routing = {
            "policy_version": 3,
            "execution": WorkspaceExecution.SEQUENTIAL,
            "delivery_contract": contract,
            "workflow_id": workflow_id,
            "workflow": snapshot,
        }
        dispatch = WorkspaceDispatch(
            thread_id=thread_id,
            turn=1,
            request_id=str(body.request_id),
            fingerprint=fingerprint,
            mode=WorkspaceMode.COLLABORATE,
            message=body.input,
            routing=routing,
            coordination=WorkspaceCoordination.PENDING if contract == WorkspaceDeliveryContract.RECONCILIATION else None,
        )
        db.add(dispatch)
        await db.flush()
        await initialize_workspace_budget(db, thread_id, 1, workflow=True, settings=settings)
        agents = await _available_agents(db, owner_id, steps, runnable=True)
        assignments = [dict(step, workspace_ledger=agents[step["agent_id"]].workspace_ledger) for step in steps]
        dispatch.routing = dict(routing, assignments=assignments)
        predecessor_id = None
        for position, step in enumerate(assignments, 1):
            task = step["task"]
            run = await create_workspace_run(
                db,
                thread_id,
                1,
                actor,
                agents[step["agent_id"]],
                task,
                body.input,
                workspace_ledger=step["workspace_ledger"],
                bounded=True,
                defaults=defaults,
            )
            run.workspace_step = position
            run.workspace_predecessor_id = predecessor_id
            predecessor_id = run.id
        audit(db, "workflow.execute", actor_id=owner_id, resource_type=AuditResourceType.WORKFLOW, resource_id=str(workflow_id))
        await db.commit()
    except (IntegrityError, RunConflictError):
        await db.rollback()
        if await _existing_execution(db, owner_id, thread_id, fingerprint):
            return _response(result)
        raise _conflict("Workflow 派发冲突，请刷新后重试") from None
    return _response(result, created=True)
