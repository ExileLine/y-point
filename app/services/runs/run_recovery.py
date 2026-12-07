# -*- coding: utf-8 -*-
# @Time    : 2026-11-11 23:29:59
# @Author  : yangyuexiong
# @File    : run_recovery.py

"""核对中断轮次的工具审计，从持久化的公开内容重建对话上下文。"""

from collections import Counter
import json

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import ArtifactOrigin, ArtifactState, MessageRole, RunEventType, RunState, ToolEffect, ToolInvocationState
from app.models.runs.agent_run import AgentRun
from app.models.runs.agent_run_event import AgentRunEvent
from app.models.runs.agent_run_message import AgentRunMessage
from app.models.artifacts.artifact import Artifact
from app.models.skills.skill import RunSkill
from app.models.tools.tool import RunTool, ToolInvocation, UserTool, UserToolVersion
from app.services.tools.user_tools import model_tool_name


MAX_CANCELLED_CONTEXT_TURNS = 100
MAX_CANCELLED_CONTEXT_CHARACTERS = 262144
CANCELLED_CONTEXT_NOTE = (
    "[本轮由用户主动取消，以上仅为已向用户公开的未完成正文，不代表最终回答或任务已完成。"
    "尚未闭合的中间工具调用已从上下文移除，不得自动续跑旧调用。"
    "取消不撤销已发生的操作；涉及外部写入时先核实结果，结果未确认时不得重做。"
    "用户随后要求继续或追问时，结合原提问与上述正文衔接；没有生成文件不等于没有对话上下文。]"
)


async def can_rewind_failed_run(db: AsyncSession, failed_run: AgentRun, *, allow_completed_effects: bool = False) -> bool:
    """核对可放弃的读取和可确认的已完成副作用，未知结果继续阻止检查点回退。"""
    events = (
        await db.scalars(
            select(AgentRunEvent)
            .where(
                AgentRunEvent.run_id == failed_run.id,
                AgentRunEvent.event_type.in_((RunEventType.TOOL_STARTED, RunEventType.TOOL_COMPLETED, RunEventType.TOOL_FAILED)),
            )
            .order_by(AgentRunEvent.sequence),
        )
    ).all()
    if failed_run.tool_call_count == 0:
        return not events
    has_skills = bool(await db.scalar(select(RunSkill.id).where(RunSkill.run_id == failed_run.id).limit(1)))
    definitions = (
        await db.execute(
            select(UserTool, RunTool.tool_version, UserToolVersion.effect)
            .join(
                RunTool,
                RunTool.tool_id == UserTool.id,
            )
            .join(
                UserToolVersion,
                and_(UserToolVersion.tool_id == RunTool.tool_id, UserToolVersion.version == RunTool.tool_version),
            )
            .where(
                RunTool.run_id == failed_run.id,
                UserToolVersion.effect.in_((ToolEffect.READ, ToolEffect.WRITE) if allow_completed_effects else (ToolEffect.READ,)),
                UserToolVersion.verified.is_(True),
                UserToolVersion.content_hash == RunTool.content_hash,
            ),
        )
    ).all()
    audited_tools = {model_tool_name(tool): (tool.id, version, effect) for tool, version, effect in definitions}
    calls = {}
    for event in events:
        if not event.tool_call_id or not event.tool_name:
            return False
        if event.event_type == RunEventType.TOOL_STARTED:
            if event.tool_call_id in calls:
                return False
            calls[event.tool_call_id] = [event.tool_name, None]
        else:
            current = calls.get(event.tool_call_id)
            if current is None or current[0] != event.tool_name or current[1] is not None:
                return False
            current[1] = event.event_type
    if len(calls) != failed_run.tool_call_count:
        return False
    expected_audits = Counter()
    completed_writes = {}
    has_failed_report = False
    for call_id, (name, ending) in calls.items():
        if name in {"list_session_artifacts", "list_session_files"} or has_skills and name.startswith("skill:"):
            continue
        # 历史/产物回读和知识检索只产生读取或检索审计；成功或明确失败均不会产生外部写副作用。
        if ending is not None and name in {
            "read_file", "read_generated_artifact", "read_session_file", "read_attachment_page",
            "search_knowledge_base", "read_knowledge_context", "search_personal_memory",
        }:
            continue
        if name in audited_tools and ending is not None:
            tool_id, version, effect = audited_tools[name]
            if effect == ToolEffect.WRITE:
                if ending != RunEventType.TOOL_COMPLETED:
                    return False
                completed_writes[call_id] = (tool_id, version, ToolInvocationState.COMPLETED)
            expected_state = ToolInvocationState.COMPLETED if ending == RunEventType.TOOL_COMPLETED else ToolInvocationState.FAILED
            expected_audits[(tool_id, version, expected_state)] += 1
        elif allow_completed_effects and ending == RunEventType.TOOL_COMPLETED and name in {
            "create_text_artifact", "create_document_artifact", "create_presentation_artifact",
        }:
            continue
        elif has_skills and name == "render_skill_document" and ending == RunEventType.TOOL_FAILED:
            has_failed_report = True
        else:
            return False
    audits = (await db.scalars(select(ToolInvocation).where(ToolInvocation.run_id == failed_run.id))).all()
    if any(item.state not in (ToolInvocationState.COMPLETED, ToolInvocationState.FAILED) for item in audits):
        return False
    actual_audits = Counter((item.tool_id, item.tool_version, item.state) for item in audits)
    if actual_audits != expected_audits:
        return False
    if completed_writes:
        actual_calls = {item.call_id: (item.tool_id, item.tool_version, item.state) for item in audits}
        if any(actual_calls.get(call_id) != expected for call_id, expected in completed_writes.items()):
            return False
    if has_failed_report:
        artifact = await db.scalar(select(Artifact.id).where(Artifact.run_id == failed_run.id, Artifact.source == ArtifactOrigin.GENERATED).limit(1))
        if artifact is not None:
            return False
    return True


async def cancelled_run_messages(
    db: AsyncSession,
    run: AgentRun,
    user_message: AgentRunMessage,
    *,
    max_characters: int = MAX_CANCELLED_CONTEXT_CHARACTERS,
) -> list[BaseMessage]:
    """仅将取消轮的原提问、已公开正文及中断说明转换为普通文字消息，不导入检查点或工具消息。"""
    if run.state != RunState.CANCELLED:
        return []
    return await _interrupted_run_messages(db, run, user_message, CANCELLED_CONTEXT_NOTE, max_characters=max_characters)


async def failed_run_messages(db: AsyncSession, run: AgentRun) -> list[BaseMessage]:
    """从已结束失败轮次重建原提问、公开正文及生成文件状态。"""
    if run.state not in {RunState.FAILED, RunState.TIMED_OUT}:
        return []
    user_message = await db.scalar(
        select(AgentRunMessage).where(
            AgentRunMessage.run_id == run.id,
            AgentRunMessage.owner_id == run.owner_id,
            AgentRunMessage.role == MessageRole.USER,
        ),
    )
    if user_message is None:
        return []
    artifacts = (
        await db.execute(
            select(Artifact.filename, Artifact.state)
            .where(
                Artifact.run_id == run.id,
                Artifact.owner_id == run.owner_id,
                Artifact.source == ArtifactOrigin.GENERATED,
                Artifact.state.in_((ArtifactState.PENDING, ArtifactState.READY)),
                Artifact.is_deleted == 0,
            )
            .order_by(Artifact.create_time.desc(), Artifact.id.desc())
            .limit(20),
        )
    ).all()
    note = (
        "[先前一轮执行中断。请结合原问题和已公开正文理解当前请求。"
        "已完成的外部操作和文件生成不得因续聊而重复执行。待发布文件尚未交付给用户。]"
    )
    if artifacts:
        note += "\n生成文件记录：" + json.dumps(
            [{"文件名": name, "状态": "已发布" if state == ArtifactState.READY else "待发布"} for name, state in artifacts],
            ensure_ascii=False,
        )
    return await _interrupted_run_messages(db, run, user_message, note, max_characters=MAX_CANCELLED_CONTEXT_CHARACTERS)


async def _interrupted_run_messages(
    db: AsyncSession, run: AgentRun, user_message: AgentRunMessage, note: str, *, max_characters: int,
) -> list[BaseMessage]:
    """保留已公开正文的顺序，并按字符预算截断中断轮次。"""
    if user_message.run_id != run.id or user_message.owner_id != run.owner_id or user_message.role != MessageRole.USER:
        return []
    truncated_note = "[较长的已公开正文因上下文容量限制截断。]"
    remaining = max_characters - len(user_message.content) - len(note) - len(truncated_note) - 2
    if remaining < 0:
        return []
    parts = []
    size = 0
    separated = False
    events = await db.stream_scalars(
        select(AgentRunEvent)
        .where(
            AgentRunEvent.run_id == run.id,
            AgentRunEvent.sequence <= run.event_seq,
            AgentRunEvent.event_type.in_((RunEventType.TEXT_DELTA, RunEventType.MODEL_STARTED)),
        )
        .order_by(AgentRunEvent.sequence),
    )
    try:
        async for event in events:
            if event.event_type == RunEventType.MODEL_STARTED:
                separated = bool(parts)
                continue
            if not event.content:
                continue
            content = ("\n\n" if separated else "") + event.content
            separated = False
            if size + len(content) > remaining:
                parts.append(content[: remaining - size])
                parts.append(truncated_note)
                break
            parts.append(content)
            size += len(content)
    finally:
        await events.close()
    public_text = "".join(parts)
    return [
        HumanMessage(content=user_message.content, id=f"{run.state}:{run.id}:user"),
        AIMessage(content=(public_text + "\n\n" if public_text else "") + note, id=f"{run.state}:{run.id}:assistant"),
    ]


async def cancelled_messages_since(db: AsyncSession, run: AgentRun, previous_run: AgentRun | None) -> list[BaseMessage]:
    """补回当前干净检查点之后、当前输入之前的同属主同线程取消轮，按整轮控制容量且避免重复。"""
    current_id = await db.scalar(select(AgentRunMessage.id).where(AgentRunMessage.run_id == run.id, AgentRunMessage.role == MessageRole.USER))
    if current_id is None:
        return []
    statement = (
        select(AgentRun, AgentRunMessage)
        .join(AgentRunMessage, AgentRunMessage.run_id == AgentRun.id)
        .where(
            AgentRun.owner_id == run.owner_id,
            AgentRun.agent_id == run.agent_id,
            AgentRun.session_id == run.session_id,
            AgentRun.thread_id == run.thread_id,
            AgentRun.state == RunState.CANCELLED,
            AgentRunMessage.owner_id == run.owner_id,
            AgentRunMessage.role == MessageRole.USER,
            AgentRunMessage.id < current_id,
        )
    )
    if previous_run is not None:
        previous_id = await db.scalar(
            select(AgentRunMessage.id).where(AgentRunMessage.run_id == previous_run.id, AgentRunMessage.role == MessageRole.USER),
        )
        if previous_id is None:
            return []
        statement = statement.where(AgentRunMessage.id > previous_id)
    rows = (await db.execute(statement.order_by(AgentRunMessage.id.desc()).limit(MAX_CANCELLED_CONTEXT_TURNS + 1))).all()
    omitted_note = "上下文容量限制：部分较早的取消轮次未携带，需要时请用户补充。"
    available_characters = MAX_CANCELLED_CONTEXT_CHARACTERS - len(omitted_note)
    selected = []
    size = 0
    for cancelled, message in rows[:MAX_CANCELLED_CONTEXT_TURNS]:
        messages = await cancelled_run_messages(db, cancelled, message, max_characters=available_characters - size)
        if not messages:
            break
        selected.append(messages)
        size += sum(len(item.content) for item in messages)
    result = []
    if len(selected) < len(rows):
        result.append(HumanMessage(content=omitted_note))
    for messages in reversed(selected):
        result.extend(messages)
    return result
