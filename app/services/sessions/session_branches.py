# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 20:19:13
# @Author  : yangyuexiong
# @File    : session_branches.py

"""从业务历史与指定终态检查点共同确认的纯文本前缀创建分支。"""

import asyncio
import json
from pathlib import Path
from uuid import uuid4

from deepagents import create_deep_agent
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.enums import MessageRole, PromptDataSource, RunEventType, RunState
from app.models.artifacts.agent_message_attachment import AgentMessageAttachment
from app.models.runs.agent_run import AgentRun
from app.models.runs.agent_run_event import AgentRunEvent
from app.models.runs.agent_run_message import AgentRunMessage
from app.models.sessions.agent_session import AgentSession
from app.models.artifacts.artifact import Artifact
from app.models.knowledge.knowledge import KnowledgeRetrieval
from app.models.runs.run_approval import RunApproval
from app.models.runs.run_event_cursor import RunEventCursor
from app.models.tools.tool import ToolInvocation
from app.services.artifacts.message_attachments import AttachmentContextUnavailable, load_model_attachment_context, load_submission_artifacts
from app.services.runs.run_reconciler import CheckpointReadModel
from app.services.runs.runtime_checkpoint import CheckpointSettings, open_async_checkpointer
from app.services.sessions.session_models import MAX_HANDOFF_CHARACTERS, MAX_HANDOFF_TURNS, inherited_messages


def branch_conflict(detail: str) -> CustomException:
    """返回可向会话用户展示的分支创建冲突。"""
    return CustomException(status_code=409, custom_code=10005, detail=detail)


async def verify_checkpoint(run: AgentRun, history: list[dict], path: Path, settings: CheckpointSettings, *, attachment: dict | None = None) -> None:
    """指定线程及检查点读取终态，逐条比对公开问答，拒绝不完整或含工具的历史。"""
    if settings.backend == "sqlite" and not path.is_file():
        raise branch_conflict("来源检查点文件不可用")
    key = {
        "configurable": {
            "thread_id": run.thread_id,
            "checkpoint_id": run.checkpoint_id,
        },
    }
    try:
        async with open_async_checkpointer(path, settings) as saver:
            graph = create_deep_agent(model=CheckpointReadModel(), tools=[], checkpointer=saver)
            snapshot = await graph.aget_state(key)
    except Exception as exc:
        raise branch_conflict("无法读取来源检查点，请核对检查点存储") from exc
    messages = snapshot.values.get("messages", []) if snapshot.values else []
    if (
        snapshot.next
        or (snapshot.metadata or {}).get("run_id") != run.id
        or snapshot.config.get("configurable", {}).get("checkpoint_id") != run.checkpoint_id
        or len(messages) != len(history)
    ):
        raise branch_conflict("来源终态检查点与会话历史不一致或已摘要")
    for index, (item, expected) in enumerate(zip(messages, history, strict=True)):
        if expected["role"] == MessageRole.USER:
            if attachment is not None and index == len(history) - 2:
                valid = isinstance(item, HumanMessage) and _matches_attachment(item, expected["content"], run, attachment)
            else:
                valid = isinstance(item, HumanMessage) and item.content == expected["content"]
        else:
            valid = isinstance(item, AIMessage) and not item.tool_calls and not item.invalid_tool_calls and item.text == expected["content"]
        if not valid:
            raise branch_conflict("检查点消息与可见的纯文本轮次不一致")


def _matches_attachment(message: HumanMessage, text: str, run: AgentRun, attachment: dict) -> bool:
    """核对检查点中唯一附件资料块的来源、正文和原始用户消息。"""
    blocks = message.content
    if not isinstance(blocks, list) or len(blocks) != 2 or any(not isinstance(block, dict) for block in blocks):
        return False
    first, second = blocks
    if first.get("type") != "text" or first.get("text") != text or second.get("type") != "text":
        return False
    try:
        start, body, end = second["text"].split("\n")
        tagged = start.startswith("<yp-data:") and end == "</" + start[1:]
        return tagged and json.loads(body) == {
            "source": PromptDataSource.ATTACHMENT,
            "run_id": run.id,
            "agent_id": run.agent_id,
            "owned_by_current_user": True,
            "content": [attachment],
        }
    except (AttributeError, KeyError, ValueError):
        return False


async def read_replay_attachment(db: AsyncSession, run: AgentRun, artifact_id: str, *, max_bytes: int | None = None) -> tuple[dict, dict]:
    """重读唯一允许的上传文本附件并核对提交时的原始字节版本。"""
    reference = await db.scalar(
        select(AgentMessageAttachment)
        .join(AgentRunMessage, AgentRunMessage.id == AgentMessageAttachment.message_id)
        .where(
            AgentRunMessage.run_id == run.id,
            AgentRunMessage.owner_id == run.owner_id,
            AgentRunMessage.role == MessageRole.USER,
            AgentMessageAttachment.artifact_id == artifact_id,
            AgentMessageAttachment.included_in_context.is_(True),
        ),
    )
    if reference is None or reference.sha256 is None or artifact_id in (run.paged_attachment_ids or []):
        raise branch_conflict("所选附件没有可核对的全文版本")
    try:
        [artifact] = await load_submission_artifacts(db, run.owner_id, [artifact_id])
        if artifact.sha256 != reference.sha256:
            raise branch_conflict("来源文件版本已变化")
        extracted = await asyncio.wait_for(load_model_attachment_context(db, run.id, run.owner_id, artifact_id=artifact_id, max_bytes=max_bytes), timeout=10)
    except (AttachmentContextUnavailable, TimeoutError) as exc:
        raise branch_conflict("无法重读来源文件，请核对文件版本和保留状态") from exc
    if extracted is None:
        raise branch_conflict("只有已进入来源检查点的文本附件可以重读")
    attachment = json.loads(extracted)
    total = len(attachment["content"])
    return attachment, {
        "artifact_id": artifact_id,
        "filename": artifact.filename,
        "sha256": reference.sha256,
        "start": 0,
        "end": total,
        "total_characters": total,
    }


async def branch_history(
    db: AsyncSession,
    session: AgentSession,
    run: AgentRun,
    *,
    checkpoint_path: Path,
    checkpoint: CheckpointSettings,
    attachment: dict | None = None,
) -> list[dict]:
    """按用户消息的服务器顺序固定边界，检查前缀内每轮的文本、审计和外部操作。"""
    cutoff = await db.scalar(select(AgentRunMessage.id).where(AgentRunMessage.run_id == run.id, AgentRunMessage.role == MessageRole.USER))
    if cutoff is None or not run.checkpoint_id or run.state != RunState.COMPLETED:
        raise branch_conflict("只能从有终态检查点的已完成回复创建分支")
    turns = (
        await db.execute(
            select(AgentRun.id, AgentRun.state, AgentRun.tool_call_count, AgentRun.checkpoint_id, AgentRun.publish_answer_artifact)
            .join(AgentRunMessage, AgentRunMessage.run_id == AgentRun.id)
            .where(
                AgentRun.session_id == session.id,
                AgentRun.owner_id == session.owner_id,
                AgentRunMessage.role == MessageRole.USER,
                AgentRunMessage.id <= cutoff,
            )
            .order_by(AgentRunMessage.id)
            .limit(MAX_HANDOFF_TURNS + 1),
        )
    ).all()
    history = list(await inherited_messages(db, session.id, session.owner_id))
    if len(history) // 2 + len(turns) > MAX_HANDOFF_TURNS:
        raise branch_conflict("来源历史超过可完整继承的轮数")
    if any(row.state != RunState.COMPLETED or row.tool_call_count or not row.checkpoint_id or row.publish_answer_artifact for row in turns):
        raise branch_conflict("所选轮次及之前的历史包含未完成、工具或文件操作")
    ids = [row.id for row in turns]
    plain_events = (
        RunEventType.STATE,
        RunEventType.TEXT_DELTA,
        RunEventType.REASONING_DELTA,
        RunEventType.MODEL_STARTED,
        RunEventType.MODEL_FINISHED,
        RunEventType.MODEL_ATTEMPT_STARTED,
        RunEventType.MODEL_ATTEMPT_RESPONDING,
        RunEventType.MODEL_ATTEMPT_FINISHED,
        RunEventType.DELIVERY_COMPLETED,
    )
    references = (
        await db.execute(
            select(AgentRunMessage.run_id, AgentMessageAttachment.artifact_id)
            .join(AgentRunMessage, AgentRunMessage.id == AgentMessageAttachment.message_id)
            .where(AgentRunMessage.run_id.in_(ids))
            .limit(2),
        )
    ).all()
    expected = [(run.id, attachment["artifact_id"])] if attachment is not None else []
    if references != expected:
        raise branch_conflict("来源历史含未选择的文件操作，请核对历史或选择更早的纯文本回复")
    for statement in (
        select(Artifact.id).where(Artifact.run_id.in_(ids)),
        select(ToolInvocation.id).where(ToolInvocation.run_id.in_(ids)),
        select(KnowledgeRetrieval.id).where(KnowledgeRetrieval.run_id.in_(ids)),
        select(RunApproval.id).where(RunApproval.run_id.in_(ids)),
    ):
        if await db.scalar(statement.limit(1)) is not None:
            raise branch_conflict("来源历史含工具、审批、知识或文件操作，请选择更早的纯文本回复")
    terminal_delivery = (
        (AgentRunEvent.sequence == RunEventCursor.sequence)
        & (AgentRunEvent.state == RunState.COMPLETED)
        & (AgentRunEvent.event_type == RunEventType.DELIVERY_COMPLETED)
    )
    audited = await db.scalars(
        select(AgentRun.id)
        .join(AgentRunEvent, AgentRunEvent.run_id == AgentRun.id)
        .join(RunEventCursor, RunEventCursor.run_id == AgentRun.id)
        .where(AgentRun.id.in_(ids))
        .group_by(AgentRun.id, RunEventCursor.sequence)
        .having(
            func.min(AgentRunEvent.sequence) == 1,
            func.max(AgentRunEvent.sequence) == RunEventCursor.sequence,
            func.count(AgentRunEvent.id) == RunEventCursor.sequence,
            func.count(case((terminal_delivery, 1))) == 1,
            func.count(case((AgentRunEvent.event_type.not_in(plain_events), 1))) == 0,
        ),
    )
    if set(audited) != set(ids):
        raise branch_conflict("来源审计不完整或包含纯文本以外的操作")
    filters = (AgentRunMessage.run_id.in_(ids), AgentRunMessage.owner_id == session.owner_id, AgentRunMessage.is_deleted == 0)
    size = await db.scalar(select(func.sum(func.length(AgentRunMessage.content))).where(*filters))
    if (size or 0) + sum(len(item["content"]) for item in history) > MAX_HANDOFF_CHARACTERS:
        raise branch_conflict("来源历史超过可完整继承的文字容量")
    rows = list(await db.scalars(select(AgentRunMessage).where(*filters).order_by(AgentRunMessage.id)))
    if [(row.run_id, row.role) for row in rows] != [(rid, role) for rid in ids for role in (MessageRole.USER, MessageRole.ASSISTANT)]:
        raise branch_conflict("来源运行缺少完整的可见问答")
    for row in rows:
        history.append(
            {
                "id": str(uuid4()),
                "role": row.role,
                "content": row.content,
            },
        )
    await verify_checkpoint(run, history, checkpoint_path, checkpoint, attachment=attachment)
    return history
