# @Time    : 2026-12-10 16:05:00
# @Author  : yangyuexiong
# @File    : ag_ui_mapper.py

import time
from typing import Any


def _with_meta(event: dict[str, Any], *, subagent_run_id: str | None = None) -> dict[str, Any]:
    """为 AG-UI 事件附加时间戳及可选的子 Agent 归属标识。"""
    event.setdefault("timestamp", int(time.time() * 1000))
    if subagent_run_id:
        event["subagentRunId"] = subagent_run_id
    return event


def run_started(thread_id: str, run_id: str) -> dict[str, Any]:
    """构造 RUN_STARTED 事件。"""
    return _with_meta(
        {
            "type": "RUN_STARTED",
            "threadId": thread_id,
            "runId": run_id,
        }
    )


def run_finished(thread_id: str, run_id: str, result: Any = None) -> dict[str, Any]:
    """构造 RUN_FINISHED 事件。"""
    payload: dict[str, Any] = {
        "type": "RUN_FINISHED",
        "threadId": thread_id,
        "runId": run_id,
    }
    if result is not None:
        payload["result"] = result
    return _with_meta(payload)


def run_error(message: str, code: str | None = None) -> dict[str, Any]:
    """构造 RUN_ERROR 事件。"""
    payload: dict[str, Any] = {
        "type": "RUN_ERROR",
        "message": message,
    }
    if code:
        payload["code"] = code
    return _with_meta(payload)


def step_started(step_name: str, *, subagent_run_id: str | None = None) -> dict[str, Any]:
    """构造 STEP_STARTED 事件。"""
    return _with_meta(
        {
            "type": "STEP_STARTED",
            "stepName": step_name,
        },
        subagent_run_id=subagent_run_id,
    )


def step_finished(step_name: str, *, subagent_run_id: str | None = None) -> dict[str, Any]:
    """构造 STEP_FINISHED 事件。"""
    return _with_meta(
        {
            "type": "STEP_FINISHED",
            "stepName": step_name,
        },
        subagent_run_id=subagent_run_id,
    )


def reasoning_start(message_id: str, *, subagent_run_id: str | None = None) -> dict[str, Any]:
    """构造 REASONING_START 事件。"""
    return _with_meta(
        {
            "type": "REASONING_START",
            "messageId": message_id,
        },
        subagent_run_id=subagent_run_id,
    )


def reasoning_message_start(message_id: str, *, subagent_run_id: str | None = None) -> dict[str, Any]:
    """构造 REASONING_MESSAGE_START 事件。"""
    return _with_meta(
        {
            "type": "REASONING_MESSAGE_START",
            "messageId": message_id,
            "role": "reasoning",
        },
        subagent_run_id=subagent_run_id,
    )


def reasoning_message_content(message_id: str, delta: str, *, subagent_run_id: str | None = None) -> dict[str, Any]:
    """构造 REASONING_MESSAGE_CONTENT 事件。"""
    return _with_meta(
        {
            "type": "REASONING_MESSAGE_CONTENT",
            "messageId": message_id,
            "delta": delta,
        },
        subagent_run_id=subagent_run_id,
    )


def reasoning_message_end(message_id: str, *, subagent_run_id: str | None = None) -> dict[str, Any]:
    """构造 REASONING_MESSAGE_END 事件。"""
    return _with_meta(
        {
            "type": "REASONING_MESSAGE_END",
            "messageId": message_id,
        },
        subagent_run_id=subagent_run_id,
    )


def reasoning_end(message_id: str, *, subagent_run_id: str | None = None) -> dict[str, Any]:
    """构造 REASONING_END 事件。"""
    return _with_meta(
        {
            "type": "REASONING_END",
            "messageId": message_id,
        },
        subagent_run_id=subagent_run_id,
    )


def text_message_start(message_id: str, role: str = "assistant", *, subagent_run_id: str | None = None) -> dict[str, Any]:
    """构造 TEXT_MESSAGE_START 事件。"""
    return _with_meta(
        {
            "type": "TEXT_MESSAGE_START",
            "messageId": message_id,
            "role": role,
        },
        subagent_run_id=subagent_run_id,
    )


def text_message_content(message_id: str, delta: str, *, subagent_run_id: str | None = None) -> dict[str, Any]:
    """构造 TEXT_MESSAGE_CONTENT 事件。"""
    return _with_meta(
        {
            "type": "TEXT_MESSAGE_CONTENT",
            "messageId": message_id,
            "delta": delta,
        },
        subagent_run_id=subagent_run_id,
    )


def text_message_end(message_id: str, *, subagent_run_id: str | None = None) -> dict[str, Any]:
    """构造 TEXT_MESSAGE_END 事件。"""
    return _with_meta(
        {
            "type": "TEXT_MESSAGE_END",
            "messageId": message_id,
        },
        subagent_run_id=subagent_run_id,
    )


def tool_call_start(
    tool_call_id: str,
    tool_call_name: str,
    parent_message_id: str | None = None,
    *,
    subagent_run_id: str | None = None,
) -> dict[str, Any]:
    """构造 TOOL_CALL_START 事件。"""
    payload: dict[str, Any] = {
        "type": "TOOL_CALL_START",
        "toolCallId": tool_call_id,
        "toolCallName": tool_call_name,
    }
    if parent_message_id:
        payload["parentMessageId"] = parent_message_id
    return _with_meta(payload, subagent_run_id=subagent_run_id)


def tool_call_args(tool_call_id: str, delta: str, *, subagent_run_id: str | None = None) -> dict[str, Any]:
    """构造 TOOL_CALL_ARGS 事件。"""
    return _with_meta(
        {
            "type": "TOOL_CALL_ARGS",
            "toolCallId": tool_call_id,
            "delta": delta,
        },
        subagent_run_id=subagent_run_id,
    )


def tool_call_end(tool_call_id: str, *, subagent_run_id: str | None = None) -> dict[str, Any]:
    """构造 TOOL_CALL_END 事件。"""
    return _with_meta(
        {
            "type": "TOOL_CALL_END",
            "toolCallId": tool_call_id,
        },
        subagent_run_id=subagent_run_id,
    )


def tool_call_result(
    message_id: str,
    tool_call_id: str,
    content: str,
    *,
    subagent_run_id: str | None = None,
) -> dict[str, Any]:
    """构造 TOOL_CALL_RESULT 事件。"""
    return _with_meta(
        {
            "type": "TOOL_CALL_RESULT",
            "messageId": message_id,
            "toolCallId": tool_call_id,
            "content": content,
            "role": "tool",
        },
        subagent_run_id=subagent_run_id,
    )


def state_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    """构造 STATE_SNAPSHOT 事件。"""
    return _with_meta(
        {
            "type": "STATE_SNAPSHOT",
            "snapshot": snapshot,
        }
    )


def state_delta(delta: list[dict[str, Any]]) -> dict[str, Any]:
    """构造 STATE_DELTA（RFC 6902 JSON Patch）事件。"""
    return _with_meta(
        {
            "type": "STATE_DELTA",
            "delta": delta,
        }
    )


def subagent_started(
    *,
    subagent_run_id: str,
    parent_run_id: str,
    parent_tool_call_id: str | None,
    agent_uid: str,
    agent_name: str,
    depth: int,
    task: str,
) -> dict[str, Any]:
    """构造 SUBAGENT_STARTED 事件。"""
    return _with_meta(
        {
            "type": "SUBAGENT_STARTED",
            "subagentRunId": subagent_run_id,
            "parentRunId": parent_run_id,
            "parentToolCallId": parent_tool_call_id,
            "agentUid": agent_uid,
            "agentName": agent_name,
            "depth": depth,
            "task": task,
        }
    )


def subagent_finished(
    *,
    subagent_run_id: str,
    parent_run_id: str,
    summary: str,
    outcome: str = "completed",
) -> dict[str, Any]:
    """构造 SUBAGENT_FINISHED 事件。"""
    return _with_meta(
        {
            "type": "SUBAGENT_FINISHED",
            "subagentRunId": subagent_run_id,
            "parentRunId": parent_run_id,
            "summary": summary,
            "outcome": outcome,
        }
    )


def subagent_error(
    *,
    subagent_run_id: str,
    parent_run_id: str,
    message: str,
    code: str | None = None,
) -> dict[str, Any]:
    """构造 SUBAGENT_ERROR 事件。"""
    payload: dict[str, Any] = {
        "type": "SUBAGENT_ERROR",
        "subagentRunId": subagent_run_id,
        "parentRunId": parent_run_id,
        "message": message,
    }
    if code:
        payload["code"] = code
    return _with_meta(payload)


def custom_event(
    name: str,
    value: dict[str, Any],
    *,
    subagent_run_id: str | None = None,
) -> dict[str, Any]:
    """构造标准 AG-UI CUSTOM 事件。"""
    return _with_meta(
        {
            "type": "CUSTOM",
            "name": name,
            "value": value,
        },
        subagent_run_id=subagent_run_id,
    )


def context_supplement_queued(
    *,
    message_id: str,
    content: str,
    attachments: list[dict[str, Any]] | None = None,
    mode: str = "steer",
    enqueue_id: str | None = None,
) -> dict[str, Any]:
    """构造运行中补充上下文已入队（待注入）事件。"""
    return custom_event(
        "CONTEXT_SUPPLEMENT_QUEUED",
        {
            "messageId": message_id,
            "content": content,
            "attachments": attachments or [],
            "mode": mode,
            "enqueueId": enqueue_id,
        },
    )


def context_supplement_injected(
    *,
    message_id: str,
    enqueue_id: str | None = None,
) -> dict[str, Any]:
    """构造运行中补充上下文已被模型消费注入事件。"""
    return custom_event(
        "CONTEXT_SUPPLEMENT_INJECTED",
        {
            "messageId": message_id,
            "enqueueId": enqueue_id,
        },
    )


def context_supplement_cancelled(
    *,
    message_id: str,
    enqueue_id: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    """构造运行中补充上下文已撤回或因运行结束取消事件。"""
    return custom_event(
        "CONTEXT_SUPPLEMENT_CANCELLED",
        {
            "messageId": message_id,
            "enqueueId": enqueue_id,
            "reason": reason,
        },
    )
