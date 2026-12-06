# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 15:45:21
# @Author  : yangyuexiong
# @File    : workspace_threads.py

"""工作区对话生命周期、轮次查询与授权检查。"""

import asyncio
import json
from collections import OrderedDict
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
from typing import NamedTuple
from uuid import UUID, uuid4, uuid5
from weakref import WeakKeyDictionary

from ag_ui.core import RunAgentInput
from fastapi.encoders import jsonable_encoder
from sqlalchemy import and_, func, null, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as insert_postgresql
from sqlalchemy.dialects.sqlite import insert as insert_sqlite
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.pool import StaticPool

from app.core.config import get_config
from app.core.custom_exception import CustomException
from app.core.enums import AuditResourceType, RunState, WorkspaceCoordination
from app.models.admin import Admin
from app.models.agent_config import AgentConfig
from app.models.agent_run import AgentRun
from app.models.agent_session import AgentSession
from app.models.model_catalog import ModelCatalog
from app.models.workspace_thread import (
    WorkspaceDispatch,
    WorkspaceDispatchProjection,
    WorkspaceMemberProjection,
    WorkspacePageProjection,
    WorkspaceSnapshotRevision,
    WorkspaceThread,
    WorkspaceTurnProjection,
)
from app.schemas.workspace_chat import ThreadUpdateIn, WorkspaceApprovalIn
from app.services.ag_ui_history import protocol_conflict
from app.services.agent_access import can_use_agent
from app.services.identity import audit
from app.services.personal_memory import purge_session_memories
from app.services.run_manager import TERMINAL_STATES, RunConflictError, decide_approval, request_cancel
from app.services.workspace_budget import initialize_workspace_budget
from app.services.workspace_coordination import workspace_runs
from app.services.workspace_handoff import accessible_agent_ids, visible_workspace_run_origins, workspace_history, workspace_run_visible
from app.services.workspace_routing import workspace_text_models

WORKSPACE_HISTORY_PAGE_SIZE = 20
WORKSPACE_DIRECTORY_PAGE_SIZE = 30
WORKSPACE_CATALOG_REVISION_SCOPE = "$catalog"
WORKSPACE_TURN_PROJECTION_SCOPE = "$turns"
WORKSPACE_DISPATCH_PROJECTION_SCOPE = "$dispatch"
WORKSPACE_MEMBER_PROJECTION_SCOPE = "$members"
WORKSPACE_AUTHORIZATION_CACHE_USERS = 128
WORKSPACE_AUTHORIZATION_CACHE_AGENTS = 256
WORKSPACE_PAGE_CACHE_ENTRIES = 32
WORKSPACE_PAGE_CACHE_ENTRY_BYTES = 128 * 1024
WORKSPACE_PAGE_PROJECTION_SLOTS = 8
WORKSPACE_PAGE_PROJECTION_FORMAT = 1
_workspace_authorizations: WeakKeyDictionary[Engine, OrderedDict[int, tuple[tuple[int, int], frozenset[int]]]] = WeakKeyDictionary()
_workspace_pages: WeakKeyDictionary[Engine, OrderedDict[str, dict]] = WeakKeyDictionary()


class WorkspaceProjectionRevision(NamedTuple):
    """描述本次分页绑定的修订号及已安装的读模型。"""

    fingerprint: str
    authorization: tuple[int, int]
    turns: bool
    dispatch: bool
    members: bool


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


async def workspace_snapshot(
    db: AsyncSession,
    thread: WorkspaceThread,
    owner_id: int,
    *,
    page_turns: list[int],
    allowed_agent_ids: frozenset[int] | None = None,
    use_dispatch_projection: bool = False,
    use_member_projection: bool = False,
) -> dict:
    """读取可访问的阶段、汇总结果及可继续的轮次。"""
    available_agents = accessible_agent_ids(owner_id) if allowed_agent_ids is None else allowed_agent_ids
    dispatch_source = WorkspaceDispatchProjection if use_dispatch_projection else WorkspaceDispatch
    member_source = WorkspaceMemberProjection if use_member_projection else AgentRun
    predecessor = aliased(AgentRun)
    members = (
        select(
            AgentSession.workspace_turn.label("turn"),
            AgentSession.title,
            dispatch_source.mode,
            dispatch_source.message,
            AgentSession.id.label("session_id"),
            AgentConfig.id.label("agent_id"),
            AgentConfig.name,
            member_source.id.label("run_id"),
            member_source.state,
            member_source.model_id,
            member_source.workspace_step.label("step"),
            (member_source.workspace_predecessor_id.is_not(None) & (predecessor.state != RunState.COMPLETED)).label("waiting_for_predecessor"),
            member_source.failure_code,
        )
        .join(AgentConfig, AgentConfig.id == AgentSession.agent_id)
        .join(member_source, member_source.session_id == AgentSession.id)
        .outerjoin(predecessor, predecessor.id == member_source.workspace_predecessor_id)
        .outerjoin(
            dispatch_source,
            (dispatch_source.thread_id == AgentSession.workspace_thread_id) & (dispatch_source.turn == AgentSession.workspace_turn),
        )
        .where(
            AgentSession.workspace_thread_id == thread.id,
            AgentSession.workspace_turn < thread.version,
            AgentSession.workspace_turn.in_(page_turns),
            AgentSession.owner_id == owner_id,
            AgentSession.is_deleted == 0,
            AgentConfig.id.in_(available_agents),
        )
    )
    data = thread_header(thread)
    fallbacks = (
        select(
            dispatch_source.turn,
            null(),
            dispatch_source.mode,
            dispatch_source.message,
            null(),
            null(),
            ModelCatalog.display_name,
            AgentRun.id,
            AgentRun.state,
            AgentRun.model_id,
            null(),
            null(),
            null(),
        )
        .join(AgentRun, AgentRun.id == dispatch_source.fallback_run_id)
        .outerjoin(ModelCatalog, ModelCatalog.id == AgentRun.model_id)
        .where(dispatch_source.thread_id == thread.id, dispatch_source.turn.in_(page_turns), AgentRun.owner_id == owner_id)
    )
    page_runs = members.union_all(fallbacks).subquery()
    rows = (await db.execute(
        select(page_runs)
        .order_by(page_runs.c.turn, page_runs.c.session_id.is_(None), func.coalesce(page_runs.c.step, 0), page_runs.c.agent_id),
    )).mappings().all()
    dispatches = (await db.scalars(
        select(dispatch_source)
        .where(dispatch_source.thread_id == thread.id, dispatch_source.turn.in_(page_turns))
        .order_by(dispatch_source.turn),
    )).all()
    external_ids = {
        item["run_id"]
        for dispatch in dispatches if dispatch.summary
        for item in [*dispatch.summary["sources"], *dispatch.summary["missing"]]
        if item["turn"] not in page_turns
    }
    external_ids.update(
        run_id for dispatch in dispatches if dispatch.coordination == WorkspaceCoordination.CANCELLED
        for run_id in (dispatch.routing or {}).get("reused_run_ids", [])
    )
    run_ids = {row.run_id for row in rows}
    origins = await visible_workspace_run_origins(db, owner_id, run_ids | external_ids, allowed_agent_ids=allowed_agent_ids)
    turns = []
    for row in rows:
        if row.run_id not in origins:
            continue
        if row.session_id is not None:
            turns.append(dict(row))
            continue
        turns.append(
            {
                "turn": row.turn,
                "title": row.message[:128],
                "mode": row.mode,
                "message": row.message,
                "session_id": None,
                "agent_id": None,
                "name": row.name or f"模型 #{row.model_id}",
                "run_id": row.run_id,
                "state": row.state,
                "model_id": row.model_id,
            },
        )
    data["turns"] = turns
    data["coordination"] = {}
    data["uncovered"] = {}
    data["resumed_from"] = {}
    visible = {row["run_id"] for row in turns}
    visible_turns = {row["turn"] for row in turns}
    active_turns = {row["turn"] for row in turns if row["state"] not in TERMINAL_STATES}
    unfinished = {row["turn"] for row in turns if row["state"] in TERMINAL_STATES and row["state"] != RunState.COMPLETED}
    followup_agents = {dispatch.followup["target_agent_id"] for dispatch in dispatches if dispatch.followup}
    if allowed_agent_ids is not None:
        allowed_followups = followup_agents & allowed_agent_ids
    else:
        allowed_followups = set(await db.scalars(available_agents.where(AgentConfig.id.in_(followup_agents)))) if followup_agents else set()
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
        elif dispatch.coordination == WorkspaceCoordination.CANCELLED:
            reused = (origins.get(run_id) for run_id in routing.get("reused_run_ids", []))
            if dispatch.turn in visible_turns or any(origin and origin[0] == thread.id and origin[1] < dispatch.turn for origin in reused):
                unfinished.add(dispatch.turn)
        followup = dispatch.followup
        if followup and (
            followup["requester_run_id"] not in visible
            or followup["target_agent_id"] not in allowed_followups
        ):
            followup = None
        summary = dispatch.summary
        if summary:
            allowed = visible | {
                item["run_id"] for item in [*summary["sources"], *summary["missing"]]
                if item["turn"] not in page_turns and origins.get(item["run_id"]) == (thread.id, item["turn"])
            }
            sources = [item for item in summary["sources"] if item["run_id"] in allowed]
            missing = [item for item in summary["missing"] if item["run_id"] in allowed]
            all_sources_visible = len(sources) == len(summary["sources"]) and len(missing) == len(summary["missing"])
            summary = dict(
                answer=summary["answer"] if all_sources_visible else "",
                sources=sources,
                missing=missing,
                summary_status=summary.get("summary_status") if all_sources_visible else None,
                failure_code=summary.get("failure_code") if all_sources_visible else None,
                rejected_excerpts=summary.get("rejected_excerpts", 0) if all_sources_visible else 0,
                excerpt_refs=summary.get("excerpt_refs", []) if all_sources_visible else [],
                reconciliation=[item for item in summary.get("reconciliation", []) if item["run_id"] in allowed],
                reconciliation_missing=summary.get("reconciliation_missing", []) if all_sources_visible else [],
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
    resumed_parents.update(await resumed_workspace_parents(db, thread, unfinished))
    # 分页浏览旧轮次时仍需知道是否有活跃工作，避免误启新轮次。
    active_turn = await active_workspace_turn(db, thread)
    if active_turn is not None:
        active_turns.add(active_turn)
    data["resumed_from"] = {turn: parent for turn, parent in data["resumed_from"].items() if turn in visible_turns or turn in data["coordination"]}
    data["active_turn"] = max(active_turns, default=None)
    data["continuable_turns"] = sorted(unfinished - active_turns - resumed_parents, reverse=True)
    return data


def _workspace_run_states(thread: WorkspaceThread, condition, turn: int | None = None):
    """查询范围内的成员与普通模型运行，仅选择轮次、运行 ID 和状态。"""
    children = select(AgentSession.workspace_turn.label("turn"), AgentRun.id.label("run_id"), AgentRun.state).join(
        AgentRun, AgentRun.session_id == AgentSession.id,
    ).where(
        AgentSession.workspace_thread_id == thread.id, AgentSession.workspace_turn < thread.version,
        AgentSession.owner_id == thread.owner_id, AgentRun.owner_id == thread.owner_id, condition,
    )
    fallbacks = select(WorkspaceDispatch.turn, AgentRun.id.label("run_id"), AgentRun.state).join(
        AgentRun, AgentRun.id == WorkspaceDispatch.fallback_run_id,
    ).where(
        WorkspaceDispatch.thread_id == thread.id, WorkspaceDispatch.turn < thread.version,
        AgentRun.owner_id == thread.owner_id, condition,
    )
    if turn is not None:
        children = children.where(AgentSession.workspace_turn == turn)
        fallbacks = fallbacks.where(WorkspaceDispatch.turn == turn)
    return children.union_all(fallbacks).subquery()


async def active_workspace_turn(db: AsyncSession, thread: WorkspaceThread) -> int | None:
    """定位尚有运行或汇总任务的最新轮次。"""
    runs = _workspace_run_states(thread, AgentRun.state.not_in(TERMINAL_STATES))
    coordinating = select(WorkspaceDispatch.turn).where(
        WorkspaceDispatch.thread_id == thread.id, WorkspaceDispatch.turn < thread.version,
        WorkspaceDispatch.coordination == WorkspaceCoordination.PENDING,
    )
    active = select(runs.c.turn).union_all(coordinating).subquery()
    return await db.scalar(select(func.max(active.c.turn)))


async def resumed_workspace_parents(db: AsyncSession, thread: WorkspaceThread, turns: set[int]) -> set[int]:
    """查找已经创建续跑记录的原轮次。"""
    if not turns:
        return set()
    parent = WorkspaceDispatch.routing["resumed_from"].as_integer()
    return set(await db.scalars(select(parent).where(
        WorkspaceDispatch.thread_id == thread.id, WorkspaceDispatch.turn < thread.version, parent.in_(turns),
    )))


async def workspace_continuation_targets(
    db: AsyncSession, thread: WorkspaceThread, turn: int | None,
) -> tuple[int | None, bool, list[int]]:
    """查询当前活跃轮次与可续跑的原轮次，无需生成历史投影。"""
    active = await active_workspace_turn(db, thread)
    if active is not None:
        approvals = _workspace_run_states(thread, AgentRun.state == RunState.WAITING_FOR_APPROVAL, active)
        run_ids = set(await db.scalars(select(approvals.c.run_id)))
        visible = await visible_workspace_run_origins(db, thread.owner_id, run_ids)
        return active, bool(visible), []

    failed = _workspace_run_states(thread, AgentRun.state.in_(TERMINAL_STATES - {RunState.COMPLETED}), turn)
    failures = (await db.execute(select(failed.c.turn, failed.c.run_id))).all()
    cancelled = select(WorkspaceDispatch.turn, WorkspaceDispatch.routing).where(
        WorkspaceDispatch.thread_id == thread.id, WorkspaceDispatch.turn < thread.version,
        WorkspaceDispatch.coordination == WorkspaceCoordination.CANCELLED,
    )
    if turn is not None:
        cancelled = cancelled.where(WorkspaceDispatch.turn == turn)
    cancellations = (await db.execute(cancelled)).all()
    cancelled_turns = {row.turn for row in cancellations}
    members = _workspace_run_states(thread, AgentRun.is_deleted == 0, turn)
    cancelled_members = (await db.execute(select(members.c.turn, members.c.run_id).where(
        members.c.turn.in_(cancelled_turns),
    ))).all() if cancelled_turns else []
    reused = {row.turn: (row.routing or {}).get("reused_run_ids", []) for row in cancellations}
    visible = await visible_workspace_run_origins(
        db, thread.owner_id, {row.run_id for row in [*failures, *cancelled_members]} | {run for ids in reused.values() for run in ids},
    )
    unfinished = {
        row.turn for row in [*failures, *cancelled_members]
        if visible.get(row.run_id) == (thread.id, row.turn)
    }
    for cancelled_turn, ids in reused.items():
        origins = (visible.get(run_id) for run_id in ids)
        if any(origin and origin[0] == thread.id and origin[1] < cancelled_turn for origin in origins):
            unfinished.add(cancelled_turn)
    resumed = await resumed_workspace_parents(db, thread, unfinished)
    return None, False, sorted(unfinished - resumed, reverse=True)


async def latest_workspace_model_turn(db: AsyncSession, thread: WorkspaceThread, after: int) -> int | None:
    """仅查找新于最近成员交付且仍然可读的普通模型轮次。"""
    before = thread.version
    while before > after:
        rows = (await db.execute(
            select(WorkspaceDispatch.turn, AgentRun.id)
            .join(AgentRun, AgentRun.id == WorkspaceDispatch.fallback_run_id)
            .where(
                WorkspaceDispatch.thread_id == thread.id, WorkspaceDispatch.turn > after, WorkspaceDispatch.turn < before,
                AgentRun.owner_id == thread.owner_id, AgentRun.state == RunState.COMPLETED, AgentRun.is_deleted == 0,
            )
            .order_by(WorkspaceDispatch.turn.desc()).limit(WORKSPACE_HISTORY_PAGE_SIZE),
        )).all()
        visible = await visible_workspace_run_origins(db, thread.owner_id, {row.id for row in rows})
        for row in rows:
            if visible.get(row.id) == (thread.id, row.turn):
                return row.turn
        if len(rows) < WORKSPACE_HISTORY_PAGE_SIZE:
            break
        before = rows[-1].turn
    return None


async def create_workspace_thread(db: AsyncSession, thread_id: str, owner_id: int) -> tuple[WorkspaceThread, bool]:
    """按用户生成的稳定身份幂等创建空对话。"""
    thread = WorkspaceThread(id=thread_id, owner_id=owner_id, title="新对话")
    db.add(thread)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        thread = await owned_thread(db, thread_id, owner_id)
        return thread, False
    return thread, True


async def list_workspace_threads(
    db: AsyncSession, owner_id: int, archived: bool, *, offset: int | None = None, before: tuple[datetime, str] | None = None,
) -> list[dict] | dict:
    """按更新时间和 ID 查询目录，兼容旧客户端的偏移量请求。"""
    statement = select(WorkspaceThread).where(
        WorkspaceThread.owner_id == owner_id, WorkspaceThread.is_deleted == 0, WorkspaceThread.archived == archived,
    )
    if offset is not None:
        rows = await db.scalars(statement.order_by(WorkspaceThread.updated_at.desc(), WorkspaceThread.id)
                                .offset(offset).limit(WORKSPACE_DIRECTORY_PAGE_SIZE))
        return [thread_header(row) for row in rows]
    if before is not None:
        statement = statement.where(tuple_(WorkspaceThread.updated_at, WorkspaceThread.id) < before)
    rows = (await db.scalars(statement.order_by(WorkspaceThread.updated_at.desc(), WorkspaceThread.id.desc())
                             .limit(WORKSPACE_DIRECTORY_PAGE_SIZE + 1))).all()
    page = rows[:WORKSPACE_DIRECTORY_PAGE_SIZE]
    next_before = None
    if len(rows) > WORKSPACE_DIRECTORY_PAGE_SIZE:
        last = page[-1]
        next_before = {"updated_at": last.updated_at.isoformat(), "id": last.id}
    return {"items": [thread_header(row) for row in page], "next_before": next_before}


async def update_workspace_thread(db: AsyncSession, thread_id: str, owner_id: int, body: ThreadUpdateIn) -> WorkspaceThread:
    """按版本保存会话属性，切换模型仅影响后续普通对话。"""
    thread = await owned_thread(db, thread_id, owner_id)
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
    audit(db, "workspace.thread_updated", actor_id=owner_id, subject=thread_id)
    await db.commit()
    await db.refresh(thread)
    return thread


async def delete_workspace_thread(db: AsyncSession, thread_id: str, owner_id: int, expected_version: int) -> None:
    """逻辑删除主对话及其子会话，保留运行记录和导出文件。"""
    thread = await owned_thread(db, thread_id, owner_id)
    if not await claim_thread(db, thread, expected_version, require_active=False, archived=True, is_deleted=1):
        raise protocol_conflict("主对话已更新，请刷新后操作")
    await ensure_idle(db, thread)
    conditions = (AgentSession.workspace_thread_id == thread_id, AgentSession.owner_id == owner_id, AgentSession.is_deleted == 0)
    for session_id in await db.scalars(select(AgentSession.id).where(*conditions)):
        await purge_session_memories(db, owner_id, session_id)
    await db.execute(
        update(AgentSession).where(*conditions).values(archived=True, is_deleted=1, version=AgentSession.version + 1),
    )
    audit(db, "workspace.thread_deleted", actor_id=owner_id, subject=thread_id)
    await db.commit()


async def _projection_revision(
    db: AsyncSession, thread: WorkspaceThread, limit: int, before_turn: int | None,
) -> WorkspaceProjectionRevision | None:
    """读取创建快照所关联的对话和授权修订号。"""
    owner_scope = f"$owner:{thread.owner_id}"
    rows = await db.execute(
        select(WorkspaceSnapshotRevision.scope, WorkspaceSnapshotRevision.revision)
        .where(WorkspaceSnapshotRevision.scope.in_(
            (
                thread.id,
                owner_scope,
                WORKSPACE_CATALOG_REVISION_SCOPE,
                WORKSPACE_TURN_PROJECTION_SCOPE,
                WORKSPACE_DISPATCH_PROJECTION_SCOPE,
                WORKSPACE_MEMBER_PROJECTION_SCOPE,
            ),
        )),
    )
    revisions = dict(rows.all())
    if WORKSPACE_CATALOG_REVISION_SCOPE not in revisions:
        return None
    authorization = (revisions.get(owner_scope, 0), revisions[WORKSPACE_CATALOG_REVISION_SCOPE])
    use_turn_projection = WORKSPACE_TURN_PROJECTION_SCOPE in revisions
    use_dispatch_projection = WORKSPACE_DISPATCH_PROJECTION_SCOPE in revisions
    use_member_projection = WORKSPACE_MEMBER_PROJECTION_SCOPE in revisions
    fields = (
        WORKSPACE_PAGE_PROJECTION_FORMAT,
        thread_header(thread),
        thread.owner_id,
        limit,
        before_turn,
        revisions.get(thread.id, 0),
        *authorization,
        use_turn_projection,
        use_dispatch_projection,
        use_member_projection,
    )
    return WorkspaceProjectionRevision(
        sha256(json.dumps(fields, ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
        authorization,
        use_turn_projection,
        use_dispatch_projection,
        use_member_projection,
    )


def _workspace_turns(thread: WorkspaceThread, upper: int, *, use_projection: bool, page_only: bool):
    """为页序和连续编号共享同一轮次来源，保留存量兼容路径。"""
    if use_projection:
        projection = WorkspaceTurnProjection
        query = select(projection.turn).where(
            projection.thread_id == thread.id,
            projection.turn < upper,
            or_(projection.owner_id.is_(None), projection.owner_id == thread.owner_id),
        )
        if page_only:
            query = query.where(projection.page_visible.is_(True))
        return query.distinct().subquery()
    session_turns = select(AgentSession.workspace_turn).where(
        AgentSession.workspace_thread_id == thread.id,
        AgentSession.workspace_turn < upper,
        AgentSession.owner_id == thread.owner_id,
    )
    if page_only:
        session_turns = session_turns.where(AgentSession.is_deleted == 0)
    return select(WorkspaceDispatch.turn.label("turn")).where(
        WorkspaceDispatch.thread_id == thread.id,
        WorkspaceDispatch.turn < upper,
    ).union(session_turns).subquery()


async def _workspace_page_data(
    db: AsyncSession,
    thread: WorkspaceThread,
    limit: int,
    before_turn: int | None,
    allowed_agent_ids: frozenset[int] | None,
    *,
    use_projection: bool = False,
    use_dispatch_projection: bool = False,
    use_member_projection: bool = False,
) -> dict:
    """按固定版本和分页上界读取并编号，使用传入授权集合或直接查库。"""
    owner_id = thread.owner_id
    upper = min(before_turn or thread.version, thread.version)
    all_turns = _workspace_turns(thread, upper, use_projection=use_projection, page_only=True)
    page = list(await db.scalars(
        select(all_turns.c.turn).order_by(all_turns.c.turn.desc()).limit(limit + 1),
    ))
    data = await workspace_snapshot(
        db,
        thread,
        owner_id,
        page_turns=page[:limit],
        allowed_agent_ids=allowed_agent_ids,
        use_dispatch_projection=use_dispatch_projection,
        use_member_projection=use_member_projection,
    )
    data["next_before"] = page[limit - 1] if len(page) > limit else None
    data["before_turn"] = before_turn
    data["page_turns"] = page[:limit]
    referenced = set(data["page_turns"]) | set(data["resumed_from"].values())
    for coordination in data["coordination"].values():
        summary = coordination["summary"]
        if summary:
            referenced.update(source["turn"] for source in summary["sources"])
    data["round_numbers"] = await workspace_round_numbers(db, thread, referenced, use_projection=use_projection)
    return data


async def _store_projected_page(engine: AsyncEngine, thread_id: str, slot: int, fingerprint: str, payload: dict) -> None:
    """独立发布可重建投影，避免在历史读事务中升级锁。"""
    insert = insert_postgresql if engine.dialect.name == "postgresql" else insert_sqlite
    statement = insert(WorkspacePageProjection).values(thread_id=thread_id, slot=slot, fingerprint=fingerprint, payload=payload)
    statement = statement.on_conflict_do_update(
        index_elements=[WorkspacePageProjection.thread_id, WorkspacePageProjection.slot],
        set_=dict(fingerprint=statement.excluded.fingerprint, payload=statement.excluded.payload),
        where=WorkspacePageProjection.fingerprint != statement.excluded.fingerprint,
    )
    try:
        async with asyncio.timeout(0.2), engine.begin() as connection:
            await connection.execute(statement)
    except (OperationalError, TimeoutError):
        # 缓存写入遇到锁争用时，以本次已复核的历史为准。
        return


async def load_workspace_page(db: AsyncSession, thread_id: str, owner_id: int, limit: int, before_turn: int | None, cursor: str | None) -> dict:
    """按修订号复用历史页授权，发现同期变更时重新核对可见内容。"""
    thread = await owned_thread(db, thread_id, owner_id)
    revision = await _projection_revision(db, thread, limit, before_turn)
    if revision is not None and revision.fingerprint == cursor:
        return dict(cursor=cursor, unchanged=True)

    allowed_agent_ids = None
    cache = None
    pages = None
    bind = db.get_bind()
    projection_engine = db.bind if (
        revision is not None and revision.turns and isinstance(db.bind, AsyncEngine) and db.bind.dialect.name in ("postgresql", "sqlite")
        and not isinstance(db.bind.pool, StaticPool)
    ) else None
    slot = 0
    if projection_engine is not None and (before_turn is not None or limit != WORKSPACE_HISTORY_PAGE_SIZE):
        page_key = sha256(f"{limit}:{before_turn}".encode()).digest()
        slot = 1 + int.from_bytes(page_key[:4], "big") % (WORKSPACE_PAGE_PROJECTION_SLOTS - 1)
    if revision is not None and isinstance(bind, Engine):
        pages = _workspace_pages.setdefault(bind, OrderedDict())
        cached_page = pages.get(revision.fingerprint)
        if cached_page is not None:
            pages.move_to_end(revision.fingerprint)
            return dict(deepcopy(cached_page), cursor=revision.fingerprint)
        if projection_engine is not None:
            payload = await db.scalar(select(WorkspacePageProjection.payload).where(
                WorkspacePageProjection.thread_id == thread_id,
                WorkspacePageProjection.slot == slot,
                WorkspacePageProjection.fingerprint == revision.fingerprint,
            ))
            if payload is not None and revision == await _projection_revision(db, thread, limit, before_turn):
                for name in ("coordination", "uncovered", "resumed_from", "round_numbers", "workflows"):
                    if name in payload:
                        payload[name] = {int(turn): value for turn, value in payload[name].items()}
                pages[revision.fingerprint] = deepcopy(payload)
                if len(pages) > WORKSPACE_PAGE_CACHE_ENTRIES:
                    pages.popitem(last=False)
                return dict(payload, cursor=revision.fingerprint)
        cache = _workspace_authorizations.setdefault(bind, OrderedDict())
        cached = cache.get(owner_id)
        if cached is not None and cached[0] == revision.authorization:
            cache.move_to_end(owner_id)
            allowed_agent_ids = cached[1]
        else:
            ids = await db.scalars(accessible_agent_ids(owner_id).limit(WORKSPACE_AUTHORIZATION_CACHE_AGENTS + 1))
            allowed_agent_ids = frozenset(ids)
            if len(allowed_agent_ids) > WORKSPACE_AUTHORIZATION_CACHE_AGENTS:
                allowed_agent_ids = None

    data = await _workspace_page_data(
        db,
        thread,
        limit,
        before_turn,
        allowed_agent_ids,
        use_projection=revision is not None and revision.turns,
        use_dispatch_projection=revision is not None and revision.dispatch,
        use_member_projection=revision is not None and revision.members,
    )
    final_revision = await _projection_revision(db, thread, limit, before_turn) if revision is not None else None
    if revision is not None and revision == final_revision:
        if cache is not None and allowed_agent_ids is not None:
            cache[owner_id] = (revision.authorization, allowed_agent_ids)
            cache.move_to_end(owner_id)
            if len(cache) > WORKSPACE_AUTHORIZATION_CACHE_USERS:
                cache.popitem(last=False)
        current = revision.fingerprint
        if pages is not None:
            payload = jsonable_encoder(data)
            if len(json.dumps(payload, ensure_ascii=False).encode()) <= WORKSPACE_PAGE_CACHE_ENTRY_BYTES:
                pages[current] = deepcopy(data)
                pages.move_to_end(current)
                if len(pages) > WORKSPACE_PAGE_CACHE_ENTRIES:
                    pages.popitem(last=False)
                if projection_engine is not None:
                    await _store_projected_page(projection_engine, thread_id, slot, current, payload)
    else:
        used_projection = revision is not None and (revision.turns or revision.dispatch or revision.members)
        if used_projection or allowed_agent_ids is not None:
            data = await _workspace_page_data(db, thread, limit, before_turn, None)
        encoded = json.dumps(jsonable_encoder(data), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        current = sha256(encoded.encode()).hexdigest()
    if current == cursor:
        return dict(cursor=current, unchanged=True)
    return dict(data, cursor=current)


async def workspace_round_numbers(db: AsyncSession, thread: WorkspaceThread, turns: set[int], *, use_projection: bool = False) -> dict[int, int]:
    """给已发生的轮次连续编号，保留撤权、删除子会话之前的计数位置。"""
    if not turns:
        return {}
    upper = min(thread.version, max(turns) + 1)
    history = _workspace_turns(thread, upper, use_projection=use_projection, page_only=False)
    numbered = select(history.c.turn, func.row_number().over(order_by=history.c.turn).label("number")).subquery()
    return dict((await db.execute(select(numbered.c.turn, numbered.c.number).where(numbered.c.turn.in_(turns)))).all())


async def cancel_workspace_turn(db: AsyncSession, thread_id: str, owner_id: int, turn: int) -> None:
    """原子停止后续派发、汇总和本轮尚未结束的任务。"""
    await owned_thread(db, thread_id, owner_id)
    cancelled = await db.execute(
        update(WorkspaceDispatch)
        .where(WorkspaceDispatch.thread_id == thread_id, WorkspaceDispatch.turn == turn, WorkspaceDispatch.coordination == WorkspaceCoordination.PENDING)
        .values(coordination=WorkspaceCoordination.CANCELLED, lease_token=None, lease_until=None),
    )
    runs = await workspace_runs(db, thread_id, owner_id, turn, lock=True)
    if not runs and not cancelled.rowcount:
        raise CustomException(status_code=404, custom_code=10002, detail="工作区轮次不存在")
    for run in runs:
        if run.state not in TERMINAL_STATES:
            await request_cancel(db, run.id, owner_id)
    resource_id = f"{thread_id}:{turn}"
    audit(db, "workspace.turn_cancelled", actor_id=owner_id, subject=resource_id, resource_type=AuditResourceType.WORKSPACE_TURN, resource_id=resource_id)
    await db.commit()


async def approve_workspace_run(db: AsyncSession, thread_id: str, run_id: str, owner_id: int, body: WorkspaceApprovalIn) -> None:
    """只允许在所属主对话处理可见成员或普通模型的审批。"""
    thread = await owned_thread(db, thread_id, owner_id)
    require_active_thread(thread)
    run = await db.scalar(
        select(AgentRun)
        .outerjoin(WorkspaceDispatch, WorkspaceDispatch.fallback_run_id == AgentRun.id)
        .outerjoin(AgentSession, AgentSession.id == AgentRun.session_id)
        .where(
            AgentRun.id == run_id,
            AgentRun.owner_id == owner_id,
            or_(
                WorkspaceDispatch.thread_id == thread_id,
                and_(AgentSession.workspace_thread_id == thread_id, AgentSession.owner_id == owner_id, AgentSession.is_deleted == 0),
            ),
        ),
    )
    if run is None or not await workspace_run_visible(db, run):
        raise CustomException(status_code=404, custom_code=10002, detail="运行不存在")
    try:
        actions = [item.model_dump(mode="json") for item in body.decisions] if body.decisions is not None else None
        await decide_approval(
            db,
            run.id,
            owner_id,
            body.decision,
            expected_approval_id=str(body.approval_id),
            decisions=actions,
            scope=body.scope,
        )
    except (RunConflictError, ValueError):
        raise protocol_conflict("审批已变化或逐项决定无效，请刷新后重试") from None
    await db.commit()


async def prepare_workspace_agent_input(db: AsyncSession, thread_id: UUID, body: RunAgentInput, actor: Admin) -> tuple[int, RunAgentInput, list[str] | None]:
    """先占用主对话版本，再返回子会话协议输入供同一事务提交。"""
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
    return agent_id, child, source_ids
