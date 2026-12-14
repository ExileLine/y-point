# @Time    : 2026-12-14 23:35:00
# @Author  : yangyuexiong
# @File    : test_text_sanitizer.py

"""流式与终态 LLM 协议标签清洗（<tool_call> 等）单元测试与真实 PydanticAI 流式端到端测试。"""

from collections.abc import AsyncIterator
import json
import os

from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo, DeltaThinkingPart, DeltaToolCall, FunctionModel

from app.core.enums import MessageRole
from app.main import create_app
from app.models.sessions.session_message import SessionMessage
from app.runtime.engine import pydantic_runner
from app.runtime.engine.text_sanitizer import StreamingProtocolTagFilter, sanitize_llm_output_text
from app.services.runs import run_service

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")


def _login_headers(client: TestClient, username: str = "admin", password: str = "admin123") -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    token = resp.json()["data"]["token"]
    return {"Authorization": f"Bearer {token}"}


def _parse_sse_events(body: str) -> list[dict]:
    events: list[dict] = []
    for line in body.splitlines():
        if line.startswith("data: "):
            raw = line[6:].strip()
            if raw:
                try:
                    events.append(json.loads(raw))
                except json.JSONDecodeError:
                    pass
    return events


def _patch_real_function_model(monkeypatch, model_obj):
    real_build_snapshot = run_service.build_agent_config_snapshot

    async def fake_snapshot(*args, **kwargs):
        snap = await real_build_snapshot(*args, **kwargs)
        snap["model"] = {
            **snap["model"],
            "provider_code": "openai_sanitizer",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19997/v1",
            "model_code": "fake-qwen-tool-call-leak",
            "supports_vision": False,
            "supports_reasoning": True,
        }
        snap["runtime_settings"] = {
            **(snap.get("runtime_settings") or {}),
            "enable_subagent_delegation": False,
            "max_subagent_depth": 1,
        }
        return snap

    async def fake_creds(_provider_uid: str):
        return "sk-test-san", "http://127.0.0.1:19997/v1", "openai_compatible"

    async def fake_cfg(_provider_uid: str):
        return {
            "provider_code": "openai_sanitizer",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19997/v1",
            "api_key": "sk-test-san",
            "timeout_seconds": 30,
            "max_retries": 1,
            "extra_headers": {},
        }

    async def noop_close(_model):
        return None

    monkeypatch.setattr(run_service, "build_agent_config_snapshot", fake_snapshot)
    monkeypatch.setattr(pydantic_runner, "resolve_provider_credentials", fake_creds)
    monkeypatch.setattr(pydantic_runner, "resolve_provider_runtime_config", fake_cfg)
    monkeypatch.setattr(pydantic_runner, "build_pydantic_ai_model", lambda **_kwargs: model_obj)
    monkeypatch.setattr(pydantic_runner, "close_pydantic_ai_model", noop_close)


def test_streaming_protocol_tag_filter_split_chunks_and_orphan_tags():
    """复现真实 Qwen/OpenAI 网关按 chunk 切分泄漏 <tool + _call> 的场景，并验证普通小于号/HTML 与边界截断。"""
    flt = StreamingProtocolTagFilter()

    # 1. 工具调用前连续泄漏空白与跨 chunk 孤立 <tool_call>
    pre_tool_out = "".join(flt.feed(c) for c in ["\n\n", "<tool", "_call>", "\n"])
    assert pre_tool_out == ""
    assert flt.on_tool_call_boundary() == ""

    # 2. 工具调用后恢复正常正文，前导空行应被清理，且绝不吞掉未闭合 <tool_call> 后的正文
    body_out = "".join(
        flt.feed(c)
        for c in [
            "\n\n> **前提说明**：当 a < b 且 x < 10 时，",
            "返回 <div>ok</div>。",
            "\n<|tool_",
            "call|>\n继续正文：",
            "<<<tool_call>",
            "保留左尖括号。",
            "<｜tool▁call▁begin｜>\n最终结论。",
        ]
    )
    body_out += flt.flush()

    assert "<tool_call>" not in body_out
    assert "<|tool_call|>" not in body_out
    assert "<｜tool▁call▁begin｜>" not in body_out
    assert body_out.startswith("> **前提说明**：当 a < b 且 x < 10 时，返回 <div>ok</div>。")
    assert "<<保留左尖括号。" in body_out
    assert body_out.endswith("最终结论。")

    # 3. 紧贴 ToolCallPart 边界出现残缺前缀 "<tool" 时，on_tool_call_boundary 应丢弃它
    flt2 = StreamingProtocolTagFilter()
    assert flt2.feed("先分析再调工具。<to") == "先分析再调工具。"
    assert flt2.on_tool_call_boundary() == ""
    assert flt2.feed("工具返回成功。") + flt2.flush() == "工具返回成功。"


def test_sanitizer_preserves_code_blocks_and_strips_complete_blocks():
    """验证围栏代码块与行内代码中的 <tool_call> 原样保留，正文中的完整/孤立协议块均被清除。"""
    sample = (
        "\n\n<tool_call>\n\n\n"
        "正文中若出现 `<tool_call>` 行内说明应保留。\n"
        '<tool_call>\n{"name": "sql_query", "arguments": {"sql": "SELECT 1"}}\n</tool_call>\n'
        "以及代码块示例也必须保留：\n"
        "```xml\n"
        "<tool_call>\n"
        '{"name": "demo"}\n'
        "</tool_call>\n"
        "```\n"
        "</tool_call>\n"
        "结尾总结。"
    )
    cleaned = sanitize_llm_output_text(sample)
    assert cleaned.startswith("正文中若出现 `<tool_call>` 行内说明应保留。")
    assert '{"name": "sql_query"' not in cleaned
    assert "```xml\n<tool_call>\n" in cleaned
    assert '{"name": "demo"}' in cleaned
    assert cleaned.endswith("结尾总结。")

    # 流式过滤器同样保留围栏代码块与行内反引号中的 <tool_call>
    flt = StreamingProtocolTagFilter()
    streamed = "".join(flt.feed(sample[i : i + 5]) for i in range(0, len(sample), 5)) + flt.flush()
    assert streamed.startswith("正文中若出现 `<tool_call>` 行内说明应保留。")
    assert "```xml\n<tool_call>\n" in streamed


def test_hardened_tags_four_backtick_fence_blank_lines_and_history_sanitization():
    """验证扩展协议标签（<think>/EOS/<tool_response>/<function=>）、4反引号围栏、中段空行折叠与历史回灌清洗。"""
    # 1. Qwen3 关闭思考空 <think>、EOS 特殊 token、<tool_response> 与裸 XML <function=> 块
    raw = (
        "<think>\n\n</think>\n\n"
        "核心结论：已完成排查。<|im_end|>\n"
        "<tool_response>raw</tool_response>\n"
        "<function=run_sql><parameter=sql>SELECT 1</parameter></function>\n"
        "参考代码块：\n"
        "````markdown\n"
        "```xml\n"
        "<tool_call>\n"
        "<|im_end|>\n"
        "```\n"
        "````\n"
        "<tool_call>\n"
        "代码块外必须继续清洗。<|eot_id|><｜end▁of▁sentence｜>"
    )
    cleaned = sanitize_llm_output_text(raw)
    assert cleaned.startswith("核心结论：已完成排查。")
    assert "<think>" not in cleaned and "</think>" not in cleaned
    assert "<|eot_id|>" not in cleaned and "<｜end▁of▁sentence｜>" not in cleaned
    assert "<function=run_sql>" not in cleaned
    assert "````markdown\n```xml\n<tool_call>\n<|im_end|>\n```\n````" in cleaned
    assert cleaned.endswith("代码块外必须继续清洗。")

    # 2. 流式 4 反引号闭合围栏不污染后续行为行内代码，且后续 <tool_call> 正常剔除
    flt = StreamingProtocolTagFilter()
    streamed_4 = "".join(flt.feed(raw[i : i + 4]) for i in range(0, len(raw), 4)) + flt.flush()
    assert "````markdown\n```xml\n<tool_call>\n<|im_end|>\n```\n````" in streamed_4
    assert "代码块外必须继续清洗。" in streamed_4
    assert "<|eot_id|>" not in streamed_4
    assert streamed_4.count("<tool_call>") == 1  # 仅代码块内那 1 个保留

    # 3. 中段剔除标签不产生三连空行
    flt_mid = StreamingProtocolTagFilter()
    mid_out = (
        flt_mid.feed("第一段。\n\n")
        + flt_mid.feed("<tool")
        + flt_mid.feed("_call>\n\n")
        + flt_mid.feed("第二段。")
        + flt_mid.flush()
    )
    assert mid_out == "第一段。\n\n第二段。"

    # 4. _build_pydantic_history 清洗历史助手脏消息，防止回灌 few-shot 诱导复发
    hist = [
        SessionMessage(role=MessageRole.USER, content_text="你好", run_uid="r1"),
        SessionMessage(role=MessageRole.ASSISTANT, content_text="\n\n<tool_call>\n\n> 历史回答<|im_end|>", run_uid="r1"),
        SessionMessage(role=MessageRole.USER, content_text="继续", run_uid="r2"),
    ]
    built = pydantic_runner._build_pydantic_history(hist, exclude_run_uid="r2")
    assert len(built) == 2
    assert built[1].parts[0].content == "> 历史回答"


def test_real_pydantic_streaming_strips_leaked_tool_call_tags(monkeypatch):
    """端到端验证思考流与正文流泄漏的跨 chunk 协议标签在 SSE、落库消息、Run 摘要与导出中全部干净。"""
    turn_state = {"calls": 0}

    async def stream_fn(
        _messages: list[ModelMessage], _info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall] | dict[int, DeltaThinkingPart]]:
        turn_state["calls"] += 1
        if turn_state["calls"] == 1:
            yield {0: DeltaThinkingPart(content="先分析查询结构，准备调用计划工具。<tool")}
            yield {0: DeltaThinkingPart(content="_call></think>")}
            yield "\n\n"
            yield "<tool"
            yield "_call>"
            yield "\n"
            yield {
                1: DeltaToolCall(
                    name="create_plan",
                    json_args=json.dumps({"titles": ["分析查询瓶颈"]}, ensure_ascii=False),
                    tool_call_id="tc_plan_san_1",
                )
            }
            return
        yield "<think>\n\n</think>\n\n<tool"
        yield "_call>\n"
        yield "> **前提说明**：已完成 SQL 审计，关键条件 `a < b` 正常。<|im_end|>"

    _patch_real_function_model(monkeypatch, FunctionModel(stream_function=stream_fn))

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "协议标签清洗测试"}).json()["data"][
            "session_uid"
        ]
        resp = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={
                "threadId": sess_uid,
                "messages": [{"role": "user", "content": "帮我审计 SQL"}],
                "forwardedProps": {"thinking_mode": "enabled"},
            },
        )
        assert resp.status_code == 200, resp.text
        run_uid = resp.headers["X-Run-Uid"]
        events = _parse_sse_events(resp.text)
        assert any(ev.get("type") == "RUN_FINISHED" for ev in events)

        streamed_text = "".join(
            str(ev.get("delta") or "")
            for ev in events
            if ev.get("type") == "TEXT_MESSAGE_CONTENT" and not ev.get("subagentRunId")
        )
        streamed_reasoning = "".join(
            str(ev.get("delta") or "")
            for ev in events
            if ev.get("type") == "REASONING_MESSAGE_CONTENT" and not ev.get("subagentRunId")
        )
        assert "<tool_call>" not in streamed_text
        assert "<tool" not in streamed_text
        assert "<think>" not in streamed_text
        assert "<|im_end|>" not in streamed_text
        assert streamed_text == "> **前提说明**：已完成 SQL 审计，关键条件 `a < b` 正常。"
        assert "<tool_call>" not in streamed_reasoning
        assert "</think>" not in streamed_reasoning
        assert "准备调用计划工具。" in streamed_reasoning

        detail = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
        assistant_msgs = [m for m in detail["messages"] if m["role"] == "assistant"]
        assert len(assistant_msgs) == 1
        assert assistant_msgs[0]["content_text"] == "> **前提说明**：已完成 SQL 审计，关键条件 `a < b` 正常。"
        assert "<tool_call>" not in (assistant_msgs[0]["reasoning_text"] or "")
        assert "</think>" not in (assistant_msgs[0]["reasoning_text"] or "")

        tree = client.get(f"/api/v1/runs/{run_uid}/tree", headers=headers).json()["data"]
        root_run = next(r for r in tree["runs"] if r["run_uid"] == run_uid)
        assert "<tool_call>" not in (root_run["output_summary"] or "")
        assert "<|im_end|>" not in (root_run["output_summary"] or "")

        exp = client.get(f"/api/v1/sessions/{sess_uid}/export?include_reasoning=true", headers=headers)
        assert exp.status_code == 200
        assert "<tool_call>" not in exp.text
        assert "</think>" not in exp.text
        assert "已完成 SQL 审计" in exp.text
