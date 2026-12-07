# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 18:17:16
# @Author  : yangyuexiong
# @File    : run_pause.py

"""在图的模型及工具边界保存可恢复的人工暂停。"""

from datetime import timedelta
from uuid import UUID, uuid4, uuid5

from langchain.tools import ToolRuntime
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.runtime import Runtime
from langgraph.types import interrupt
from langchain_core.tools import ToolException, tool
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.enums import HumanPauseBoundary, HumanPauseStatus, RunEventType, RunState, RunTimeoutReason
from app.models.runs.agent_run import AgentRun
from app.models.runs.agent_run_event import AgentRunEvent
from app.models.sessions.agent_session import AgentSession
from app.models.base import shanghai_now
from app.services.identity.identity import audit
from app.services.tools.tool_registry import ToolContext
from app.services.runs.run_event_cursor import reserve_event_sequences
from app.services.runs.run_manager import RunConflictError, change_run_state, append_running_event, pause_for_approval


async def update_human_pause(db: AsyncSession, run: AgentRun, *, version: str | None, instruction: str | None, skip_tools: bool = False) -> AgentRun:
    """按同一等待版本提交补充指示，或在会话运行中提出暂停请求。"""
    session = await db.get(AgentSession, run.session_id) if run.session_id else None
    if session is None or session.workspace_thread_id or session.is_deleted or session.archived:
        raise RunConflictError("只有普通对话中的有效运行支持人工暂停")
    current = run.human_pause or {}
    phase = current.get("status")
    if version is None:
        if run.state not in {RunState.QUEUED, RunState.RUNNING} or phase not in {None, HumanPauseStatus.RESUMED}:
            raise RunConflictError("当前运行无法请求暂停")
        changed = {
            "status": HumanPauseStatus.REQUESTED,
            "version": str(uuid4()),
            "instructions": current.get("instructions", []),
        }
        action = "run.pause_requested"
    else:
        if (run.state, phase, current.get("version")) != (RunState.WAITING_FOR_APPROVAL, HumanPauseStatus.WAITING, version):
            raise RunConflictError("暂停版本已变化，请刷新后重试")
        if current["expires_at"] <= shanghai_now(naive=True).isoformat():
            raise RunConflictError("暂停已过期")
        if skip_tools and (current["boundary"] != HumanPauseBoundary.BEFORE_TOOLS or not instruction):
            raise RunConflictError("改写下一步需要在工具前暂停并提供补充指示")
        asking = current["boundary"] == HumanPauseBoundary.ASK_USER
        if asking and not (instruction or "").strip():
            raise RunConflictError("请填写问题的答复")
        notes = current.get("instructions", [])
        if asking:
            current = {**current, "answer": instruction}
            instruction = None
        if instruction and sum(map(len, notes)) + len(instruction) > 4000:
            raise RunConflictError("本轮累计补充指示超过 4000 字符")
        changed = {
            **current,
            "status": HumanPauseStatus.READY,
            "instructions": [*notes, instruction] if instruction else notes,
            "protocol_run_id": str(uuid4()),
            "skip_tools": skip_tools,
        }
        action = "run.pause_resumed"
    guard = AgentRun.human_pause.is_(None) if not current else AgentRun.human_pause["version"].as_string() == current["version"]
    phase_guard = AgentRun.human_pause.is_(None) if not current else AgentRun.human_pause["status"].as_string() == phase
    result = await db.execute(
        update(AgentRun)
        .where(AgentRun.id == run.id, AgentRun.state == run.state, guard, phase_guard)
        .values(human_pause=changed, version=AgentRun.version + 1)
        .execution_options(synchronize_session=False),
    )
    if result.rowcount != 1:
        raise RunConflictError("运行或暂停版本已变化，请刷新后重试")
    db.add(
        AgentRunEvent(
            run_id=run.id,
            sequence=await reserve_event_sequences(db, run.id),
            protocol_version=1,
            event_type=RunEventType.HUMAN_PAUSE_UPDATED,
            state=run.state,
        ),
    )
    audit(db, action, actor_id=run.owner_id, subject=run.id)
    await db.flush()
    await db.refresh(run)
    return run


class HumanPauseMiddleware(AgentMiddleware):
    """中断由图检查点持久化，已派发的调用依照原契约结束。"""

    def __init__(self, sessions: async_sessionmaker[AsyncSession], run_id: str, lease_token: str):
        """固定当前运行身份与租约。"""
        self.sessions = sessions
        self.run_id = run_id
        self.lease_token = lease_token

    async def abefore_model(self, state: AgentState, runtime: Runtime) -> None:
        """在本轮调用模型前检查人工暂停请求。"""
        await self._gate(HumanPauseBoundary.BEFORE_MODEL, [])

    async def aafter_model(self, state: AgentState, runtime: Runtime) -> dict | None:
        """在工具节点派发整批计划前检查人工暂停请求。"""
        messages = state["messages"]
        model_index = next((index for index in range(len(messages) - 1, -1, -1) if isinstance(messages[index], AIMessage)), None)
        if model_index is None:
            return None
        answered = {item.tool_call_id for item in messages[model_index + 1 :] if isinstance(item, ToolMessage)}
        calls = [call for call in messages[model_index].tool_calls if call["id"] not in answered]
        if not calls:
            return None
        if len(calls) == 1 and calls[0]["name"] == "ask_user":
            question = calls[0]["args"].get("question")
            if isinstance(question, str) and 0 < len(question.strip()) <= 500 and len(question) <= 500:
                await self._gate(HumanPauseBoundary.ASK_USER, calls, question=question.strip())
                return None
        skipped = await self._gate(HumanPauseBoundary.BEFORE_TOOLS, calls)
        if not skipped:
            return None
        return {
            "messages": [
                ToolMessage(
                    name=call["name"],
                    tool_call_id=call["id"],
                    status="error",
                    content="用户已撤下待派发的这批工具，请根据补充指示重新规划。",
                )
                for call in calls
            ],
        }

    async def _gate(self, boundary: HumanPauseBoundary, calls: list[dict], *, question: str | None = None) -> bool:
        """仅恢复原检查点对应的版本，随后消费确认。"""
        async with self.sessions() as db:
            run = await db.get(AgentRun, self.run_id)
            if run is None or run.state != RunState.RUNNING or run.lease_token != self.lease_token:
                raise RunConflictError("人工暂停检查时运行租约已失效")
            pause = run.human_pause or {}
            if question is not None:
                session = await db.get(AgentSession, run.session_id) if run.session_id else None
                if session is None or session.workspace_thread_id or session.is_deleted or session.archived:
                    return False
        if question is None and pause.get("status") not in {HumanPauseStatus.REQUESTED, HumanPauseStatus.READY}:
            return False
        if question is not None:
            question_version = str(uuid5(UUID(self.run_id), calls[0]["id"]))
            if pause.get("version") != question_version:
                pause = {**pause, "status": HumanPauseStatus.REQUESTED, "version": question_version}
        plan = {
            "type": "human_pause",
            "version": pause["version"],
            "boundary": boundary,
            "tool_names": [call["name"] for call in calls],
        }
        if question is not None:
            plan["question"] = question
        confirmation = interrupt(plan)
        if pause["status"] != HumanPauseStatus.READY or confirmation != pause["version"] or pause["boundary"] != boundary:
            raise RunConflictError("暂停确认与检查点不一致")
        async with self.sessions.begin() as db:
            result = await db.execute(
                update(AgentRun)
                .where(AgentRun.id == self.run_id, AgentRun.lease_token == self.lease_token, AgentRun.state == RunState.RUNNING)
                .values(
                    human_pause={
                        **pause,
                        "status": HumanPauseStatus.RESUMED,
                    }
                ),
            )
            if result.rowcount != 1:
                raise RunConflictError("运行已取消或租约已失效")
            if pause.get("skip_tools"):
                await append_running_event(
                    db,
                    self.run_id,
                    self.lease_token,
                    RunEventType.HUMAN_PAUSE_UPDATED,
                    details={
                        "skipped_tools": plan["tool_names"],
                    },
                )
        return bool(pause.get("skip_tools"))


def ask_user_tool(context: ToolContext):
    """构建由人工暂停中间件提供确认答复的工具。"""

    @tool
    async def ask_user(question: str, runtime: ToolRuntime) -> str:
        """向用户提出一条简短的澄清问题，等候答复。请在单独一次工具调用中使用。"""
        async with context.sessions() as db:
            run = await context.require_active(db, enabled=lambda current: current.session_id is not None)
            pause = run.human_pause or {}
            version = str(uuid5(UUID(run.id), runtime.tool_call_id))
            if pause.get("version") != version or pause.get("status") != HumanPauseStatus.RESUMED or not pause.get("answer"):
                raise ToolException("请单独调用 ask_user，并提供 1 到 500 字符的问题")
            return pause["answer"]

    ask_user.handle_tool_error = True
    return ask_user


def human_pause_interrupt(snapshot) -> dict | None:
    """识别独立于工具审批的人工暂停检查点。"""
    pending = [item.value for task in snapshot.tasks for item in task.interrupts]
    if len(pending) == 1 and isinstance(pending[0], dict) and pending[0].get("type") == "human_pause":
        return pending[0]
    return None


async def save_human_pause(db: AsyncSession, run_id: str, lease_token: str, checkpoint_id: str, plan: dict, ttl_seconds: int) -> AgentRun:
    """在同一事务保存等待计划、到期时间、公开中断与检查点引用。"""
    run = await db.get(AgentRun, run_id)
    pause = run.human_pause if run else None
    if plan["boundary"] == HumanPauseBoundary.ASK_USER:
        pause = {"version": plan["version"], "instructions": (pause or {}).get("instructions", [])}
    elif not pause or (pause["status"], pause["version"]) != (HumanPauseStatus.REQUESTED, plan["version"]):
        raise RunConflictError("人工暂停请求已变化")
    run = await pause_for_approval(db, run_id, lease_token, checkpoint_id)
    run.human_pause = {
        **pause,
        "status": HumanPauseStatus.WAITING,
        "boundary": plan["boundary"],
        "tool_names": plan["tool_names"],
        "question": plan.get("question"),
        "expires_at": (shanghai_now(naive=True) + timedelta(seconds=ttl_seconds)).isoformat(),
    }
    event = await db.scalar(select(AgentRunEvent).where(AgentRunEvent.run_id == run_id, AgentRunEvent.sequence == run.event_seq))
    event.details = {
        "interrupt_id": plan["version"],
        "reason": "human_pause",
        "boundary": plan["boundary"],
        "question": plan.get("question"),
        "expires_at": run.human_pause["expires_at"],
    }
    return run


async def expire_human_pauses(db: AsyncSession, *, limit: int = 100) -> int:
    """关闭已到期的人工等待，释放线程占用。"""
    now = shanghai_now(naive=True)
    rows = await db.scalars(
        select(AgentRun)
        .where(
            AgentRun.state == RunState.WAITING_FOR_APPROVAL,
            AgentRun.human_pause["status"].as_string().in_((HumanPauseStatus.WAITING, HumanPauseStatus.READY)),
            AgentRun.human_pause["expires_at"].as_string() <= now.isoformat(),
        )
        .order_by(AgentRun.create_time, AgentRun.id)
        .limit(limit),
    )
    count = 0
    for run in rows:
        try:
            await change_run_state(db, run, RunState.TIMED_OUT, now=now, failure_code=RunTimeoutReason.HUMAN_PAUSE)
        except RunConflictError:
            continue
        count += 1
    return count
