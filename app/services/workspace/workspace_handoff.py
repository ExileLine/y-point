# -*- coding: utf-8 -*-
# @Time    : 2026-12-02 15:26:18
# @Author  : yangyuexiong
# @File    : workspace_handoff.py

"""读取同轮次顺序任务的已授权交付。"""

from collections import defaultdict

from langchain_core.tools import BaseTool, ToolException, tool
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import MessageRole, PromptDataSource, RunState
from app.models.agents.agent_config import AgentConfig
from app.models.runs.agent_run import AgentRun
from app.models.runs.agent_run_message import AgentRunMessage
from app.models.sessions.agent_session import AgentSession
from app.models.agents.agent_share import AgentShare
from app.models.workspace.workspace_thread import WorkspaceDispatch
from app.services.agents.agent_access import can_use_agent
from app.services.runs.prompt_assembly import wrap_prompt_data
from app.services.tools.tool_registry import ToolContext

MAX_HANDOFF_CHARACTERS_PER_STEP = 16384
MAX_HANDOFF_SUMMARY_CHARACTERS = 1200
MAX_HANDOFF_CHARACTERS = 24576
WORKSPACE_DELIVERY_PAGE_SIZE = 8192
WORKSPACE_DELIVERY_TOOL = "read_workspace_delivery"
WORKSPACE_RUN_LOOKUP_BATCH = 500


class WorkspaceHandoffUnavailable(ValueError):
    """前序阶段的来源或当前使用权限不可用。"""


def accessible_agent_ids(owner_id: int):
    """构造本人或获指定共享的可见成员查询。"""
    shares = select(AgentShare.agent_id).where(AgentShare.user_id == owner_id)
    return select(AgentConfig.id).where((AgentConfig.owner_id == owner_id) | AgentConfig.id.in_(shares), AgentConfig.is_deleted == 0)


async def visible_workspace_run_origins(
    db: AsyncSession,
    owner_id: int,
    run_ids: set[str],
    *,
    allowed_agent_ids: frozenset[int] | None = None,
) -> dict[str, tuple[str, int] | None]:
    """按层批量复核页面中的运行及历史来源，返回可见运行及其所属轮次。"""
    rows = {}
    requested = set()
    pending = set(run_ids)
    available_agents = accessible_agent_ids(owner_id) if allowed_agent_ids is None else allowed_agent_ids
    while pending:
        batch = list(pending)
        pending.clear()
        requested.update(batch)
        for start in range(0, len(batch), WORKSPACE_RUN_LOOKUP_BATCH):
            result = await db.execute(
                select(
                    AgentRun.id, AgentRun.agent_id, AgentRun.session_id,
                    AgentRun.workspace_predecessor_id, AgentRun.workspace_source_ids,
                    AgentSession.workspace_thread_id, AgentSession.workspace_turn,
                    AgentSession.is_deleted.label("session_deleted"),
                    WorkspaceDispatch.thread_id.label("fallback_thread"),
                    WorkspaceDispatch.turn.label("fallback_turn"),
                )
                .outerjoin(AgentSession, and_(AgentSession.id == AgentRun.session_id, AgentSession.owner_id == owner_id))
                .outerjoin(WorkspaceDispatch, WorkspaceDispatch.fallback_run_id == AgentRun.id)
                .where(
                    AgentRun.id.in_(batch[start:start + WORKSPACE_RUN_LOOKUP_BATCH]), AgentRun.owner_id == owner_id,
                    AgentRun.is_deleted == 0, or_(AgentRun.agent_id.is_(None), AgentRun.agent_id.in_(available_agents)),
                ),
            )
            for row in result:
                origin = None
                if row.session_id is None:
                    if row.fallback_thread is not None:
                        origin = (row.fallback_thread, row.fallback_turn)
                elif row.session_deleted == 0 and row.workspace_thread_id and row.workspace_turn is not None:
                    origin = (row.workspace_thread_id, row.workspace_turn)
                sources = set(row.workspace_source_ids or ())
                if row.workspace_predecessor_id:
                    sources.add(row.workspace_predecessor_id)
                rows[row.id] = (origin, sources, row.session_id is not None and row.agent_id is None)
                pending.update(sources - requested)

    dependants = defaultdict(set)
    hidden = set()
    for run_id, (origin, sources, _) in rows.items():
        for source_id in sources:
            source_origin, _, missing_agent = rows.get(source_id, (None, (), False))
            if (
                missing_agent or source_origin is None or origin is None
                or source_origin[0] != origin[0] or source_origin[1] > origin[1]
            ):
                hidden.add(run_id)
            dependants[source_id].add(run_id)

    pending = set(hidden)
    while pending:
        affected = dependants[pending.pop()] - hidden
        hidden.update(affected)
        pending.update(affected)
    return {run_id: rows[run_id][0] for run_id in (run_ids & rows.keys()) - hidden}


async def workspace_origin(db: AsyncSession, run: AgentRun) -> tuple[str, int] | None:
    """定位运行所属主对话和轮次，普通模型派发清理后仍可定位。"""
    if run.session_id is not None:
        session = await db.get(AgentSession, run.session_id)
        if session and session.owner_id == run.owner_id and session.workspace_thread_id and session.workspace_turn is not None:
            return session.workspace_thread_id, session.workspace_turn
        return None
    if run.workspace_fallback_thread_id is not None and run.workspace_fallback_turn is not None:
        return run.workspace_fallback_thread_id, run.workspace_fallback_turn
    row = (await db.execute(select(WorkspaceDispatch.thread_id, WorkspaceDispatch.turn).where(WorkspaceDispatch.fallback_run_id == run.id))).first()
    return (row.thread_id, row.turn) if row else None


async def can_read_workspace_sources(db: AsyncSession, run: AgentRun) -> bool:
    """逐层检查衍生结果的来源授权，撤销任一来源时隐藏衍生内容。"""
    pending = [run]
    checked = {run.id}
    while pending:
        current = pending.pop()
        source_ids = set(current.workspace_source_ids or ())
        if current.workspace_predecessor_id:
            source_ids.add(current.workspace_predecessor_id)
        source_ids -= checked
        if not source_ids:
            continue
        origin = await workspace_origin(db, current)
        if origin is None:
            return False
        for source_id in source_ids:
            source = await db.get(AgentRun, source_id)
            if source is None or source.owner_id != run.owner_id or source.is_deleted:
                return False
            source_origin = await workspace_origin(db, source)
            if source_origin is None or source_origin[0] != origin[0] or source_origin[1] > origin[1]:
                return False
            if source.session_id is not None:
                session = await db.get(AgentSession, source.session_id)
                agent = await db.get(AgentConfig, source.agent_id) if source.agent_id is not None else None
                if session is None or session.is_deleted or agent is None or agent.is_deleted or not await can_use_agent(db, agent.id, run.owner_id):
                    return False
            checked.add(source_id)
            pending.append(source)
    return True


async def workspace_run_visible(db: AsyncSession, run: AgentRun | None) -> bool:
    """同时验证运行成员和历史资料来源的可见性。"""
    if run is None or run.is_deleted:
        return False
    if run.agent_id is not None:
        agent = await db.get(AgentConfig, run.agent_id)
        if agent is None or agent.is_deleted or not await can_use_agent(db, run.agent_id, run.owner_id):
            return False
    return await can_read_workspace_sources(db, run)


async def workspace_answer(db: AsyncSession, run: AgentRun) -> str:
    """读取成功运行的最终公开答复。"""
    return await db.scalar(
        select(AgentRunMessage.content).where(
            AgentRunMessage.run_id == run.id,
            AgentRunMessage.owner_id == run.owner_id,
            AgentRunMessage.role == MessageRole.ASSISTANT,
        ),
    ) or ""


async def workspace_predecessors(db: AsyncSession, run: AgentRun) -> list[AgentRun]:
    """沿步骤依赖读取当前用户同一主轮次内的成功运行。"""
    if run.workspace_predecessor_id is None:
        return []
    session = await db.get(AgentSession, run.session_id)
    if session is None or not session.workspace_thread_id or session.workspace_turn is None or session.owner_id != run.owner_id or session.is_deleted:
        raise WorkspaceHandoffUnavailable("当前工作区轮次不可用")
    results = []
    current = run
    while current.workspace_predecessor_id is not None:
        previous = await db.get(AgentRun, current.workspace_predecessor_id)
        if (
            previous is None
            or previous.owner_id != run.owner_id
            or previous.is_deleted
            or previous.agent_id is None
            or previous.session_id is None
            or previous.state != RunState.COMPLETED
            or current.workspace_step is None
            or current.workspace_step < 2
            or previous.workspace_step != current.workspace_step - 1
        ):
            raise WorkspaceHandoffUnavailable("前序阶段不可用")
        source = await db.get(AgentSession, previous.session_id)
        agent = await db.get(AgentConfig, previous.agent_id)
        if (
            source is None
            or source.owner_id != run.owner_id
            or source.is_deleted
            or source.workspace_thread_id != session.workspace_thread_id
            or source.workspace_turn != session.workspace_turn
            or agent is None
            or agent.is_deleted
            or not await can_use_agent(db, previous.agent_id, run.owner_id)
        ):
            raise WorkspaceHandoffUnavailable("前序阶段的访问权限已变化")
        results.append(previous)
        current = previous
    return list(reversed(results))


def _delivery_excerpt(source: AgentRun, answer: str, limit: int, budget: int) -> str:
    """按编码后的长度截取最长可用前缀，保留来源与截断标记。"""
    def encode(length: int) -> str:
        """封装指定长度的原文前缀。"""
        return wrap_prompt_data(
            {
                "step": source.workspace_step,
                "excerpt": answer[:length],
                "truncated": length < len(answer),
            },
            PromptDataSource.WORKSPACE_DELIVERY,
            run_id=source.id,
            agent_id=source.agent_id,
            owned=True,
        )

    low, high = 0, min(len(answer), limit)
    if len(block := encode(high)) <= budget:
        return block
    block = encode(0)
    while low < high:
        middle = (low + high + 1) // 2
        candidate = encode(middle)
        if len(candidate) <= budget:
            block = candidate
            low = middle
        else:
            high = middle - 1
    return block


async def workspace_handoff_text(db: AsyncSession, run: AgentRun) -> str:
    """按同一预算整理顺序交付和续跑材料，保存各份可查询的来源。"""
    predecessors = await workspace_predecessors(db, run)
    if not predecessors and not run.workspace_source_ids:
        return ""
    if not await can_read_workspace_sources(db, run):
        raise WorkspaceHandoffUnavailable("交付资料的访问权限已变化")
    selected = {previous.id: previous for previous in predecessors}
    for source_id in run.workspace_source_ids or ():
        if source_id not in selected:
            selected[source_id] = await db.get(AgentRun, source_id)
    previous_steps = [source for source in selected.values() if run.workspace_step and 0 < (source.workspace_step or 0) < run.workspace_step]
    if predecessors:
        direct = predecessors[-1]
    elif previous_steps:
        direct = max(previous_steps, key=lambda source: (source.workspace_step, source.create_time, source.id))
    else:
        direct = max(selected.values(), key=lambda source: (source.create_time, source.id))
    older = sorted((item for item in selected.values() if item.id != direct.id), key=lambda item: (item.create_time, item.id), reverse=True)
    title = "前序阶段的交付资料"
    guidance = "如工具可用，可按来源 Run ID 用 read_workspace_delivery 分页读原文，或通过 list_session_files 查找相关文件。"
    omitted = "其余前序交付已达到本轮资料上限。"
    parts = [title]
    remaining = MAX_HANDOFF_CHARACTERS - len(title) - len(guidance) - len(omitted) - 6
    predecessor_ids = {previous.id for previous in predecessors}
    sources = (direct, *older)
    excerpts = []
    for source in sources:
        stub = _delivery_excerpt(source, "", 0, 0)
        if len(stub) + 2 > remaining:
            break
        excerpts.append((source, len(stub)))
        remaining -= len(stub) + 2
    for source, stub_length in excerpts:
        answer = await workspace_answer(db, source)
        if not answer and source.id in predecessor_ids:
            raise WorkspaceHandoffUnavailable("前序阶段缺少最终答复")
        limit = MAX_HANDOFF_CHARACTERS_PER_STEP if source.id == direct.id else MAX_HANDOFF_SUMMARY_CHARACTERS
        block = _delivery_excerpt(source, answer, limit, stub_length + min(limit, remaining))
        parts.append(block)
        remaining -= len(block) - stub_length
    if len(excerpts) < len(sources):
        parts.append(omitted)
    parts.append(guidance)
    return "\n\n".join(parts)


def workspace_delivery_tool(context: ToolContext) -> BaseTool:
    """提供当前 Run 已授权交付的分页读取。"""

    @tool
    async def read_workspace_delivery(source_run_id: str, offset: int = 0) -> str:
        """分页查看前序交付资料。source_run_id 必须来自本轮交接资料，offset 传上次的 next_offset。"""
        if offset < 0:
            raise ToolException("原文偏移量不能为负数")
        async with context.sessions() as db:
            run = await context.require_active(db, enabled=lambda current: bool(current.workspace_predecessor_id or current.workspace_source_ids))
            candidates = set(run.workspace_source_ids or ())
            try:
                candidates.update(previous.id for previous in await workspace_predecessors(db, run))
            except WorkspaceHandoffUnavailable as exc:
                raise ToolException("前序交付未授权或来源不存在") from exc
            if source_run_id not in candidates or not await can_read_workspace_sources(db, run):
                raise ToolException("前序交付未授权或来源不存在")
            source = await db.get(AgentRun, source_run_id)
            answer = await workspace_answer(db, source)
        end = min(offset + WORKSPACE_DELIVERY_PAGE_SIZE, len(answer))
        return wrap_prompt_data(
            {
                "excerpt": answer[offset:end],
                "next_offset": end if end < len(answer) else None,
            },
            PromptDataSource.WORKSPACE_DELIVERY,
            run_id=source.id,
            agent_id=source.agent_id,
            owned=True,
        )

    read_workspace_delivery.handle_tool_error = True
    return read_workspace_delivery


async def workspace_history(db: AsyncSession, thread_id: str, owner_id: int, before: int, *, limit: int = 12) -> list[dict]:
    """给语义匹配提供少量同对话、已完成且仍获授权的交付资料。"""
    result = await db.execute(
        select(
            AgentRun.id, AgentRun.agent_id, AgentSession.workspace_turn, AgentConfig.name,
            AgentSession.title, WorkspaceDispatch.message, AgentRunMessage.content,
        )
        .join(AgentSession, AgentSession.id == AgentRun.session_id)
        .join(AgentConfig, AgentConfig.id == AgentRun.agent_id)
        .outerjoin(AgentRunMessage, and_(
            AgentRunMessage.run_id == AgentRun.id, AgentRunMessage.owner_id == owner_id,
            AgentRunMessage.role == MessageRole.ASSISTANT,
        ))
        .outerjoin(
            WorkspaceDispatch,
            (WorkspaceDispatch.thread_id == AgentSession.workspace_thread_id) & (WorkspaceDispatch.turn == AgentSession.workspace_turn),
        )
        .where(
            AgentRun.owner_id == owner_id,
            AgentRun.state == RunState.COMPLETED,
            AgentSession.workspace_thread_id == thread_id,
            AgentSession.workspace_turn < before,
            AgentSession.owner_id == owner_id,
            AgentSession.is_deleted == 0,
            AgentConfig.is_deleted == 0,
        )
        .order_by(AgentSession.workspace_turn.desc(), AgentRun.create_time.desc())
        .limit(limit * 3),
    )
    rows = result.all()
    visible = await visible_workspace_run_origins(db, owner_id, {row.id for row in rows})
    results = []
    for run_id, agent_id, turn, name, title, message, answer in rows:
        if run_id in visible and answer:
            results.append(dict(run_id=run_id, turn=turn, agent_id=agent_id, name=name, request=(message or title)[:1500], answer=answer[:2000]))
            if len(results) >= limit:
                break
    return results
