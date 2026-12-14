# @Time    : 2026-12-14 15:52:00
# @Author  : yangyuexiong
# @File    : test_startup_latency_optimizations.py

"""首包延迟与连接准备阶段优化测试：验证 thinking_mode 透传、ToolCallPart 首包即时推送与 MCP 超时隔离。"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
import os

from fastapi.testclient import TestClient
from pydantic_ai import ModelMessage
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
import shortuuid
from sqlalchemy import select

from app.core.enums import ModelProviderType, ThinkingMode
from app.db.session import AsyncSessionLocal
from app.main import create_app
from app.models.runs.run_event import RunEvent
from app.runtime.engine import pydantic_runner
from app.runtime.harness.external_toolsets import enter_external_toolsets

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")


def _login_headers(client: TestClient) -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": "admin", "password": "admin123"})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['data']['token']}"}


def test_build_effective_model_settings_thinking_modes():
    """验证 thinking_mode 安全透传：关闭思考对 Qwen3 兼容端附加 enable_thinking=False，且绝不污染 GPT/Claude。"""
    qwen_disabled = pydantic_runner._build_effective_model_settings(
        provider_type=ModelProviderType.OPENAI_COMPATIBLE,
        model_cfg={"model_code": "qwen3.5-plus", "supports_reasoning": True, "params": {"temperature": 0.3}},
        thinking_mode=ThinkingMode.DISABLED,
    )
    assert qwen_disabled["thinking"] is False
    assert qwen_disabled["temperature"] == 0.3
    assert qwen_disabled["extra_body"] == {"enable_thinking": False}

    gpt_disabled = pydantic_runner._build_effective_model_settings(
        provider_type=ModelProviderType.OPENAI_COMPATIBLE,
        model_cfg={"model_code": "gpt-4.1", "supports_reasoning": False},
        thinking_mode=ThinkingMode.DISABLED,
    )
    assert gpt_disabled["thinking"] is False
    assert "extra_body" not in gpt_disabled

    claude_enabled = pydantic_runner._build_effective_model_settings(
        provider_type=ModelProviderType.ANTHROPIC,
        model_cfg={"model_code": "claude-sonnet-4", "supports_reasoning": True},
        thinking_mode=ThinkingMode.ENABLED,
    )
    assert claude_enabled == {"thinking": True}

    auto_mode = pydantic_runner._build_effective_model_settings(
        provider_type=ModelProviderType.OPENAI,
        model_cfg={"model_code": "gpt-4.1", "supports_reasoning": True},
        thinking_mode=ThinkingMode.AUTO,
    )
    assert "thinking" not in auto_mode


def test_early_tool_call_start_and_stage_step_events(monkeypatch):
    """验证模型流式吐出 ToolCallPart 时立即推送唯一一次 TOOL_CALL_START，并记录 waiting_model 阶段事件。"""
    call_count = 0

    async def fake_stream(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            yield {0: DeltaToolCall(name="create_plan", json_args='{"titles": ["步骤一"', tool_call_id="call_early_1")}
            await asyncio.sleep(0.05)
            yield {0: DeltaToolCall(name="create_plan", json_args=', "步骤二"]}', tool_call_id="call_early_1")}
        else:
            yield "已完成规划并输出结论。"

    async def fake_creds(_provider_uid: str):
        return "sk-fake", "http://127.0.0.1:19998/v1", "openai_compatible"

    async def fake_cfg(_provider_uid: str):
        return {
            "provider_code": "openai_early",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19998/v1",
            "api_key": "sk-fake",
            "timeout_seconds": 30,
            "max_retries": 1,
            "extra_headers": {},
        }

    async def noop_close(_model):
        return None

    monkeypatch.setattr(pydantic_runner, "resolve_provider_credentials", fake_creds)
    monkeypatch.setattr(pydantic_runner, "resolve_provider_runtime_config", fake_cfg)
    monkeypatch.setattr(pydantic_runner, "build_pydantic_ai_model", lambda **_kwargs: FunctionModel(stream_function=fake_stream))
    monkeypatch.setattr(pydantic_runner, "close_pydantic_ai_model", noop_close)

    snapshot = {
        "agent": {"agent_uid": "agt_early", "code": "early_agent", "name": "首包测试助手"},
        "model": {
            "provider_uid": "prv_early",
            "provider_code": "openai_early",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19998/v1",
            "model_code": "fake-early-model",
            "supports_vision": False,
        },
        "instructions": {"system_prompt": "测试", "prompt_merge_strategy": "append_harness"},
        "runtime_settings": {"max_subagent_depth": 1, "enable_subagent_delegation": False},
        "subagents": [],
        "skills": [],
        "knowledge_bases": [],
        "tools": [],
        "mcp_servers": [],
    }

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "首包阶段事件测试"}).json()["data"]["session_uid"]
        run_uid = f"run_early_{shortuuid.uuid()[:10]}"

        async def _run():
            final_text, _arts, waiting = await pydantic_runner._execute_real_pydantic_ai(
                run_uid=run_uid,
                session_uid=sess_uid,
                root_run_uid=run_uid,
                snapshot=snapshot,
                user_prompt="帮我拆解任务",
                thinking_mode=ThinkingMode.DISABLED,
                depth=0,
                is_subagent=False,
                history_messages=[],
            )
            assert waiting is False
            assert "已完成规划" in final_text

            async with AsyncSessionLocal() as db:
                events = (
                    await db.execute(
                        select(RunEvent).where(RunEvent.root_run_uid == run_uid).order_by(RunEvent.seq.asc())
                    )
                ).scalars().all()

            step_names = [
                (ev.payload_json or {}).get("stepName")
                for ev in events
                if ev.event_type == "STEP_STARTED"
            ]
            assert "waiting_model" in step_names

            tc_starts = [
                ev for ev in events if ev.event_type == "TOOL_CALL_START" and (ev.payload_json or {}).get("toolCallId") == "call_early_1"
            ]
            tc_args = [
                ev for ev in events if ev.event_type == "TOOL_CALL_ARGS" and (ev.payload_json or {}).get("toolCallId") == "call_early_1"
            ]
            assert len(tc_starts) == 1
            assert len(tc_args) == 1
            assert tc_starts[0].seq < tc_args[0].seq

        asyncio.run(_run())


def test_enter_external_toolsets_enforces_handshake_timeout_in_same_task():
    """验证挂起的 MCP 握手会在同任务内触发限时超时并优雅跳过，同时不影响健康 Toolset 激活。"""

    class _HangingToolset:
        async def __aenter__(self):
            await asyncio.sleep(5.0)
            return self

        async def __aexit__(self, _exc_type, _exc, _tb):
            return False

    class _HealthyToolset:
        def __init__(self):
            self.entered = False
            self.exited = False

        async def __aenter__(self):
            self.entered = True
            return self

        async def __aexit__(self, _exc_type, _exc, _tb):
            self.exited = True
            return False

    async def _run():
        healthy = _HealthyToolset()
        entries = [
            {
                "kind": "mcp",
                "mcp_uid": None,
                "name": "挂起 MCP",
                "code": "hang_mcp",
                "timeout_seconds": 0.15,
                "toolset": _HangingToolset(),
            },
            {
                "kind": "mcp",
                "mcp_uid": None,
                "name": "健康 MCP",
                "code": "ok_mcp",
                "timeout_seconds": 2.0,
                "toolset": healthy,
            },
        ]
        async with AsyncExitStack() as stack:
            active, warnings = await enter_external_toolsets(stack, entries)
            assert len(active) == 1
            assert healthy.entered is True
            assert len(warnings) == 1
            assert "连接超时" in warnings[0]
        assert healthy.exited is True

    asyncio.run(_run())
