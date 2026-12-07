# -*- coding: utf-8 -*-
# @Time    : 2026-10-22 21:43:29
# @Author  : yangyuexiong
# @File    : test_runtime_checkpoint.py

"""验证 DeepAgents 检查点可在独立进程之间恢复。"""

import asyncio
import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from deepagents import create_deep_agent
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain_anthropic import ChatAnthropic
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from app.core.enums import ProviderKind
from app.db.session import AsyncSessionLocal, close_db
from app.models.models.model_catalog import ModelCatalog
from app.models.models.provider_connection import ProviderConnection
from app.services.models.model_adapter import build_chat_model
from app.services.runs.run_executor import _reported_cache_read
from app.services.runs.runtime_checkpoint import CheckpointSettings, open_async_checkpointer, open_async_sqlite_checkpointer
from app.services.runs import runtime_adapter


def test_anthropic_prompt_cache_keeps_dynamic_context_after_breakpoint(monkeypatch):
    """使用 Anthropic 适配器实际生成请求体，比较两轮稳定前缀。"""
    model = ChatAnthropic(model="claude-sonnet-4-6", api_key="test-key", max_tokens=64)
    created = []

    def record_graph(**options):
        """保留 DeepAgents 收到的系统提示供编码检查。"""
        created.append((options["system_prompt"], options["middleware"][-1]))

    monkeypatch.setattr(runtime_adapter, "create_deep_agent", record_graph)
    for turn in ("first", "second"):
        config = runtime_adapter.RuntimeRunConfig(
            run_id=turn,
            owner_id=1,
            thread_id="continued",
            model_id=None,
            tool_names=(),
            recursion_limit=512,
            attachment_context_max_bytes=20 * 1024 * 1024,
            system_prompt="你是制度问答助手。",
            knowledge_mode=runtime_adapter.KnowledgeAnswerMode.KNOWLEDGE_ONLY,
            knowledge_scope=[
                {
                    "name": f"目录 {turn}",
                },
            ],
        )
        runtime_adapter.DeepAgentsRuntimeAdapter(config, model=model, tools=[], interrupt_on={}, checkpointer=None, middleware=[])

    async def encode(system, middleware):
        """经过摘要中间件编码一段旧历史、当前用户消息和工具结果。"""
        user = HumanMessage(content="请简要回答")
        history = [
            HumanMessage(content="上一轮用户原文"),
            AIMessage(content="上一轮答复"),
            user,
            AIMessage(
                content="",
                tool_calls=[dict(name="lookup", args={}, id="lookup-1")],
            ),
            ToolMessage(content="结果", tool_call_id="lookup-1"),
        ]
        request = ModelRequest(model=model, system_message=system, messages=history)
        payload = {}

        async def capture(outbound):
            """只读取 SDK 的出站编码，并核对工具调用与原始用户消息配对。"""
            assert outbound.messages[3] is user
            assert outbound.messages[-1].tool_call_id == "lookup-1"
            payload.update(model._get_request_payload([outbound.system_message, *outbound.messages]))
            return ModelResponse(result=[AIMessage(content="完成")])

        await middleware.awrap_model_call(request, capture)
        assert request.messages == history and len(request.messages) == 5
        return payload

    first, second = [asyncio.run(encode(*item)) for item in created]
    assert first["system"] == second["system"]
    assert len(first["system"]) == 1 and first["system"][0]["cache_control"]["type"] == "ephemeral"
    assert first["messages"][:2] == second["messages"][:2]
    first_text = first["messages"][2]["content"][0]["text"]
    second_text = second["messages"][2]["content"][0]["text"]
    assert "目录 first" in first_text and "目录 second" in second_text
    assert json.loads(first_text.splitlines()[-2])["source"] == "knowledge_scope"


@pytest.mark.skipif(not os.environ.get("YPOINT_TEST_ANTHROPIC_CACHE_MODEL_ID"), reason="需指定已配置的真实 Anthropic 模型 ID")
def test_live_anthropic_cache_second_turn() -> None:
    """用同一线程的两次实际调用比较缓存命中和首个文本 Token 耗时。"""

    async def exercise() -> None:
        """从开发库读取模型配置，用合成前缀和内存检查点完成两轮请求。"""
        try:
            async with AsyncSessionLocal() as db:
                catalog = await db.get(ModelCatalog, int(os.environ["YPOINT_TEST_ANTHROPIC_CACHE_MODEL_ID"]))
                assert catalog is not None
                provider = await db.get(ProviderConnection, catalog.provider_id)
                assert provider is not None and provider.kind == ProviderKind.ANTHROPIC
                model = build_chat_model(catalog, provider, max_output_tokens=64)
        finally:
            await close_db()
        assert isinstance(model, ChatAnthropic)
        checkpointer = InMemorySaver()
        fixed_rules = "\n".join(f"测试编号 {index:04d} 的标记为合成数据，仅用于测量稳定的提示前缀。" for index in range(700))
        prefix = f"你正在进行缓存验收。回复用户要求的数字。\n{fixed_rules}"
        thread_id = str(uuid4())
        samples = []
        for turn in (1, 2):
            config = runtime_adapter.RuntimeRunConfig(
                run_id=f"{thread_id}-{turn}",
                owner_id=1,
                thread_id=thread_id,
                model_id=catalog.id,
                tool_names=(),
                recursion_limit=12,
                attachment_context_max_bytes=1024,
                system_prompt=prefix,
                workspace_guidance=f"缓存实验阶段 {turn}。",
            )
            adapter = runtime_adapter.DeepAgentsRuntimeAdapter(config, model=model, tools=[], interrupt_on={}, checkpointer=checkpointer, middleware=[])
            started = time.perf_counter()
            first_token_ms = None
            async for mode, payload in adapter.events(dict(messages=[HumanMessage(content=f"只回复数字 {turn}。")])):
                if mode == "messages" and first_token_ms is None and isinstance(payload[0], AIMessage) and payload[0].text:
                    first_token_ms = round((time.perf_counter() - started) * 1000)
            reply = (await adapter.state()).values["messages"][-1]
            assert isinstance(reply, AIMessage) and first_token_ms is not None and str(reply.text).strip() == str(turn)
            samples.append(dict(turn=turn, cache_read_tokens=_reported_cache_read(reply), first_token_ms=first_token_ms))
        print(json.dumps(dict(model=catalog.external_id, samples=samples), ensure_ascii=False))
        assert (samples[1]["cache_read_tokens"] or 0) > 0

    asyncio.run(exercise())


@contextmanager
def open_sqlite_checkpointer(database_path: Path) -> Iterator[SqliteSaver]:
    """为独立测试进程打开同步 SQLite 检查点文件。"""
    if database_path == Path(":memory:"):
        raise ValueError("持久化检查点必须使用文件路径")
    database_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with SqliteSaver.from_conn_string(str(database_path)) as checkpointer:
        yield checkpointer


class ScriptedModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, *, tool_choice=None, **kwargs):
        """让假模型接受工具绑定并保留预置回答。"""
        return self


@tool
def echo(text: str) -> str:
    """返回输入文本，供审批恢复验证。"""
    return text


def run_phase(phase: str, database_path: Path) -> dict:
    """在一个进程内运行指定阶段并返回不含对话正文的验证结果。"""
    responses = {
        "start": AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "echo",
                    "args": {
                        "text": "hello",
                    },
                    "id": "call-1",
                },
            ],
        ),
        "resume": AIMessage(content="finished"),
        "followup": AIMessage(content="second answer"),
        "read": AIMessage(content="unused"),
    }
    model = ScriptedModel(responses=[responses[phase]])
    config = {
        "configurable": {
            "thread_id": "persistent-approval",
        },
    }
    with open_sqlite_checkpointer(database_path) as checkpointer:
        agent = create_deep_agent(
            model=model,
            tools=[echo],
            interrupt_on={
                "echo": True,
            },
            checkpointer=checkpointer,
        )
        if phase == "start":
            result = agent.invoke(
                {
                    "messages": [
                        {
                            "role": "user",
                            "content": "say hello",
                        },
                    ],
                },
                config,
            )
            assert result["__interrupt__"]
        elif phase == "resume":
            result = agent.invoke(
                Command(
                    resume={
                        "decisions": [
                            {
                                "type": "approve",
                            },
                        ],
                    },
                ),
                config,
            )
            assert not result.get("__interrupt__")
        elif phase == "followup":
            events = list(
                agent.stream(
                    {
                        "messages": [
                            {
                                "role": "user",
                                "content": "one more",
                            },
                        ],
                    },
                    config,
                    stream_mode=["updates", "messages"],
                ),
            )
            assert any(mode == "messages" for mode, _ in events)
        state = agent.get_state(config)
        messages = state.values["messages"]
        return {
            "checkpoint_id": state.config["configurable"]["checkpoint_id"],
            "has_tool_result": any(isinstance(message, ToolMessage) and message.content == "hello" for message in messages),
            "last_message": messages[-1].content,
            "message_count": len(messages),
            "pending": bool(state.next),
        }


def worker(phase: str, database_path: Path) -> dict:
    """在全新 Python 进程中执行一个检查点阶段。"""
    result = subprocess.run(
        [sys.executable, "-m", "tests.test_runtime_checkpoint", phase, str(database_path)],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_sqlite_checkpoint_recovers_approval_and_next_turn(tmp_path: Path) -> None:
    """验证审批中断、跨进程恢复和后续流式对话均使用同一持久化线程。"""
    database_path = tmp_path / "runtime-checkpoints.db"
    started = worker("start", database_path)
    assert started["pending"] is True
    assert started["has_tool_result"] is False

    resumed = worker("resume", database_path)
    assert resumed["pending"] is False
    assert resumed["has_tool_result"] is True
    assert resumed["last_message"] == "finished"
    assert resumed["checkpoint_id"] != started["checkpoint_id"]

    followed_up = worker("followup", database_path)
    assert followed_up["last_message"] == "second answer"
    assert followed_up["message_count"] > resumed["message_count"]
    assert worker("read", database_path) == followed_up


def test_sqlite_checkpoint_requires_file() -> None:
    """拒绝内存数据库，以免错误地声称运行状态可在重启后恢复。"""
    with pytest.raises(ValueError, match="文件路径"), open_sqlite_checkpointer(Path(":memory:")):
        pass


def test_async_sqlite_checkpoint_recovers_approval(tmp_path: Path) -> None:
    """验证异步运行时在检查点连接重开后恢复待审批工具。"""

    async def exercise() -> None:
        """在两次独立的异步检查点连接中完成审批恢复。"""
        database_path = tmp_path / "async-checkpoints.db"
        config = {
            "configurable": {
                "thread_id": "async-approval",
            },
        }
        tool_call = AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "echo",
                    "args": {
                        "text": "hello",
                    },
                    "id": "call-async",
                },
            ],
        )
        async with open_async_sqlite_checkpointer(database_path) as checkpointer:
            agent = create_deep_agent(
                model=ScriptedModel(responses=[tool_call]),
                tools=[echo],
                interrupt_on={
                    "echo": True,
                },
                checkpointer=checkpointer,
            )
            paused = await agent.ainvoke(
                {
                    "messages": [
                        {
                            "role": "user",
                            "content": "say hello",
                        },
                    ],
                },
                config,
            )
            assert paused["__interrupt__"]
        async with open_async_sqlite_checkpointer(database_path) as checkpointer:
            agent = create_deep_agent(
                model=ScriptedModel(responses=[AIMessage(content="finished")]),
                tools=[echo],
                interrupt_on={
                    "echo": True,
                },
                checkpointer=checkpointer,
            )
            resumed = await agent.ainvoke(
                Command(
                    resume={
                        "decisions": [
                            {
                                "type": "approve",
                            },
                        ],
                    },
                ),
                config,
            )
            assert any(isinstance(message, ToolMessage) and message.content == "hello" for message in resumed["messages"])
            assert resumed["messages"][-1].content == "finished"

    asyncio.run(exercise())


def test_postgres_checkpoint_requires_connection(tmp_path: Path) -> None:
    """配置错误必须在 worker 领取运行前暴露。"""
    settings = CheckpointSettings(backend="postgres")

    async def exercise() -> None:
        """在隔离环境执行异步场景：配置错误必须在 worker 领取运行前暴露。"""
        with pytest.raises(ValueError, match="独立连接地址"):
            async with open_async_checkpointer(tmp_path / "unused.sqlite", settings):
                pass

    asyncio.run(exercise())


@pytest.mark.skipif(not os.environ.get("YPOINT_TEST_POSTGRES_CHECKPOINT_DSN"), reason="需显式提供隔离 PostgreSQL 检查点库")
def test_postgres_checkpoint_recovers_approval(tmp_path: Path) -> None:
    """真实 PostgreSQL 检查点在断开连接后恢复同一审批和工具结果。"""
    settings = CheckpointSettings(backend="postgres", postgres_dsn=os.environ["YPOINT_TEST_POSTGRES_CHECKPOINT_DSN"])

    async def exercise() -> None:
        """在隔离环境执行异步场景：真实 PostgreSQL 检查点在断开连接后恢复同一审批和工具结果。"""
        config = {
            "configurable": {
                "thread_id": f"checkpoint-{uuid4()}",
            },
        }
        tool_call = AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "echo",
                    "args": {
                        "text": "hello",
                    },
                    "id": "call-postgres",
                },
            ],
        )
        async with open_async_checkpointer(tmp_path / "unused.sqlite", settings) as checkpointer:
            await checkpointer.setup()
            agent = create_deep_agent(
                model=ScriptedModel(responses=[tool_call]),
                tools=[echo],
                interrupt_on={
                    "echo": True,
                },
                checkpointer=checkpointer,
            )
            paused = await agent.ainvoke(
                {
                    "messages": [
                        {
                            "role": "user",
                            "content": "say hello",
                        },
                    ],
                },
                config,
            )
            assert paused["__interrupt__"]
            paused_id = (await agent.aget_state(config)).config["configurable"]["checkpoint_id"]
        async with open_async_checkpointer(tmp_path / "unused.sqlite", settings) as checkpointer:
            agent = create_deep_agent(
                model=ScriptedModel(responses=[AIMessage(content="finished")]),
                tools=[echo],
                interrupt_on={
                    "echo": True,
                },
                checkpointer=checkpointer,
            )
            resumed = await agent.ainvoke(
                Command(
                    resume={
                        "decisions": [
                            {
                                "type": "approve",
                            },
                        ],
                    },
                ),
                config,
            )
            assert any(isinstance(message, ToolMessage) and message.content == "hello" for message in resumed["messages"])
            assert resumed["messages"][-1].content == "finished"
            assert (await agent.aget_state(config)).config["configurable"]["checkpoint_id"] != paused_id

    asyncio.run(exercise())


@pytest.mark.skipif(os.environ.get("YPOINT_TEST_OLLAMA_M3") != "1", reason="仅在显式启用本机 Ollama 集成验收时运行")
def test_live_ollama_deep_agent_tool_stream_and_usage() -> None:
    """使用本机真实模型验证 DeepAgents 工具编排、流式事件和 Token 用量。"""
    provider = ProviderConnection(
        id=999003,
        kind="ollama",
        base_url="http://127.0.0.1:11434/v1",
        encrypted_credentials=None,
        timeout_seconds=60,
        status=1,
        is_deleted=0,
    )
    model = ModelCatalog(id=999003, provider_id=provider.id, external_id="gemma4:31b-cloud", status=1, is_deleted=0)
    agent = create_deep_agent(
        model=build_chat_model(model, provider),
        tools=[echo],
        checkpointer=InMemorySaver(),
        system_prompt="Call the echo tool exactly once with text 'hello'. After the tool result, give a short final answer.",
    )
    config = {
        "configurable": {
            "thread_id": "live-ollama-m3",
        },
    }
    events = list(
        agent.stream(
            {
                "messages": [
                    {
                        "role": "user",
                        "content": "Use echo now.",
                    },
                ],
            },
            config,
            stream_mode=["updates", "messages"],
        ),
    )
    messages = agent.get_state(config).values["messages"]

    assert any(mode == "messages" for mode, _ in events)
    assert any(mode == "updates" and "tools" in payload for mode, payload in events)
    assert any(isinstance(message, ToolMessage) and message.content == "hello" for message in messages)
    assert any(isinstance(message, AIMessage) and message.usage_metadata for message in messages)
    assert isinstance(messages[-1], AIMessage) and bool(messages[-1].content)


if __name__ == "__main__":
    print(json.dumps(run_phase(sys.argv[1], Path(sys.argv[2]))))
