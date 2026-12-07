# -*- coding: utf-8 -*-
# @Time    : 2026-12-03 01:24:01
# @Author  : yangyuexiong
# @File    : workspace_continuation.py

"""工作区续跑使用原轮次交付和持久化任务。"""

import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.enums import MessageRole, RunCallFailure, RunState, ToolEffect, ToolInvocationState
from app.models.artifacts.agent_message_attachment import AgentMessageAttachment
from app.models.runs.agent_run import AgentRun
from app.models.runs.agent_run_event import AgentRunEvent
from app.models.runs.agent_run_message import AgentRunMessage
from app.models.tools.tool import ToolInvocation, UserToolVersion


def is_workspace_continue(message: str) -> bool:
    """只识别独立的继续指令，含新任务的消息仍按正常流程派发。"""
    return re.fullmatch(
        r"(?:(?:请\s*)?继续(?:执行)?|(?:please\s+)?(?:continue|go\s+on)(?:[\s,，]+please)?)[。.!！?？\s]*",
        message.strip(),
        flags=re.IGNORECASE,
    ) is not None


async def workspace_retry_input(db: AsyncSession, run: AgentRun) -> tuple[str, list[str], list[str]]:
    """读取任务原始输入及授权附件引用，由新 Run 创建流程再次校验附件。"""
    message = await db.scalar(
        select(AgentRunMessage).where(AgentRunMessage.run_id == run.id, AgentRunMessage.owner_id == run.owner_id, AgentRunMessage.role == MessageRole.USER),
    )
    if message is None:
        raise CustomException(status_code=409, custom_code=10006, detail="原任务的输入已不可用，请重新提交")
    attachments = list(await db.scalars(
        select(AgentMessageAttachment).where(AgentMessageAttachment.message_id == message.id).order_by(AgentMessageAttachment.position),
    ))
    return message.content, [item.artifact_id for item in attachments], [item.artifact_id for item in attachments if item.included_in_context]


async def ensure_workspace_retry_safe(db: AsyncSession, runs: list[AgentRun]) -> None:
    """查验原调用结果，避免重跑未完成阶段时重复执行外部写入。"""
    retry_ids = [run.id for run in runs if run.state != RunState.COMPLETED]
    if not retry_ids:
        return
    unknown = await db.scalar(
        select(AgentRunEvent.id)
        .where(AgentRunEvent.run_id.in_(retry_ids), AgentRunEvent.failure_code == RunCallFailure.RESULT_UNKNOWN)
        .limit(1),
    )
    recorded_write = await db.scalar(
        select(ToolInvocation.id)
        .outerjoin(UserToolVersion, (UserToolVersion.tool_id == ToolInvocation.tool_id) & (UserToolVersion.version == ToolInvocation.tool_version))
        .where(
            ToolInvocation.run_id.in_(retry_ids),
            ToolInvocation.state.in_((ToolInvocationState.COMPLETED, ToolInvocationState.UNKNOWN, ToolInvocationState.RUNNING)),
            (UserToolVersion.effect == ToolEffect.WRITE) | UserToolVersion.id.is_(None),
        )
        .limit(1),
    )
    if unknown or recorded_write:
        raise CustomException(status_code=409, custom_code=10006, detail="未完成的阶段已有外部操作记录，请先核对实际结果，再提交具体的剩余任务")
