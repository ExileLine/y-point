# @Time    : 2026-12-14 17:35:00
# @Author  : yangyuexiong
# @File    : test_ask_user.py

"""Ask User（结构化提问澄清）端到端测试：覆盖真实 PydanticAI CallDeferred、单选/多选/文本/跳过、链式澄清、等待期补充上下文、Demo 模式与 RBAC 隔离。"""

import asyncio
from collections.abc import AsyncIterator
import json
import os

from fastapi.testclient import TestClient
from pydantic_ai import ModelMessage
from pydantic_ai.messages import ModelRequest, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, DeltaThinkingPart, DeltaToolCall, FunctionModel
import shortuuid
from sqlalchemy import select

from app.core.enums import InterruptKind, InterruptState, RunState, ToolInvocationState
from app.db.session import AsyncSessionLocal
from app.main import create_app
from app.models.runs.agent_run import AgentRun
from app.models.runs.run_interrupt import RunInterrupt
from app.models.runs.run_tool_invocation import RunToolInvocation
from app.models.sessions.session_message import SessionMessage
from app.runtime.engine import pydantic_runner
from app.services.runs import run_service

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")


def _login_headers(client: TestClient, username: str = "admin", password: str = "admin123") -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    token = resp.json()["data"]["token"]
    return {"Authorization": f"Bearer {token}"}


def _parse_sse_events(body_text: str) -> list[dict]:
    events: list[dict] = []
    for line in body_text.splitlines():
        if line.startswith("data: "):
            try:
                events.append(json.loads(line[6:]))
            except json.JSONDecodeError:
                pass
    return events


def _patch_real_function_model(monkeypatch, model_obj):
    real_build_snapshot = run_service.build_agent_config_snapshot

    async def fake_snapshot(*args, **kwargs):
        snap = await real_build_snapshot(*args, **kwargs)
        snap["model"] = {
            **snap["model"],
            "provider_uid": "prv_fake_ask",
            "provider_code": "openai_ask",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19998/v1",
            "model_code": "fake-ask-model",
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
        return "sk-test-ask", "http://127.0.0.1:19998/v1", "openai_compatible"

    async def fake_cfg(_provider_uid: str):
        return {
            "provider_code": "openai_ask",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19998/v1",
            "api_key": "sk-test-ask",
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


def _patch_local_demo_snapshot(monkeypatch):
    real_build_snapshot = run_service.build_agent_config_snapshot

    async def demo_snapshot(*args, **kwargs):
        snap = await real_build_snapshot(*args, **kwargs)
        snap["model"] = {
            **snap["model"],
            "provider_code": "local_demo",
            "provider_type": "local_demo",
            "model_code": "yp-demo-multi-agent",
            "display_name": "Y-Point Demo",
        }
        return snap

    monkeypatch.setattr(run_service, "build_agent_config_snapshot", demo_snapshot)


def test_ask_user_helpers_normalize_and_format():
    """验证候选项规范化与用户回复格式化辅助函数覆盖字符串、对象、去重与跳过分支。"""
    opts = pydantic_runner._normalize_ask_user_options(
        [
            "FastAPI｜异步高性能",
            {"label": "Go + Gin", "description": "高并发低内存"},
            "FastAPI｜重复项应忽略",
            "Next.js — 全栈一体",
            "   ",
        ]
    )
    assert opts == [
        {"label": "FastAPI", "description": "异步高性能"},
        {"label": "Go + Gin", "description": "高并发低内存"},
        {"label": "Next.js", "description": "全栈一体"},
    ]

    ret_json, preview = pydantic_runner._format_ask_user_tool_result(
        {"selected_options": ["FastAPI", "PostgreSQL"], "custom_text": "部署到 K8s"},
        InterruptState.RESOLVED,
    )
    parsed = json.loads(ret_json)
    assert parsed["answered"] is True
    assert parsed["skipped"] is False
    assert parsed["selected_options"] == ["FastAPI", "PostgreSQL"]
    assert "FastAPI、PostgreSQL" in preview
    assert "部署到 K8s" in preview

    skip_json, skip_preview = pydantic_runner._format_ask_user_tool_result({"skipped": True}, InterruptState.CANCELLED)
    parsed_skip = json.loads(skip_json)
    assert parsed_skip["answered"] is False
    assert parsed_skip["skipped"] is True
    assert "跳过" in skip_preview


def test_real_pydantic_ask_user_single_choice_pause_and_resume(monkeypatch):
    """验证真实 PydanticAI ask_user 单选暂停、持久化、思考分段续接与 AG-UI resume 恢复完整闭环。"""
    turn_state = {"calls": 0, "received_tool_returns": []}

    async def stream_fn(
        messages: list[ModelMessage], _info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall] | dict[int, DeltaThinkingPart]]:
        turn_state["calls"] += 1
        if turn_state["calls"] == 1:
            yield {0: DeltaThinkingPart(content="需求存在多个技术栈路线，先调用 ask_user 向用户确认偏好。")}
            yield {
                1: DeltaToolCall(
                    name="ask_user",
                    json_args=json.dumps(
                        {
                            "title": "请选择后端框架",
                            "question": "你希望新服务采用哪种后端技术栈？",
                            "context": "不同框架在异步并发与团队上手成本上各有权衡。",
                            "options": ["FastAPI｜原生异步与类型校验", "Django｜内置后台与 ORM"],
                            "multi_select": False,
                            "allow_custom": True,
                        },
                        ensure_ascii=False,
                    ),
                    tool_call_id="tc_ask_stack_1",
                )
            }
            return

        for msg in messages:
            if isinstance(msg, ModelRequest):
                for part in msg.parts:
                    if isinstance(part, ToolReturnPart) and part.tool_name == "ask_user":
                        turn_state["received_tool_returns"].append(str(part.content))
        yield {0: DeltaThinkingPart(content="已收到用户选择的 FastAPI 与异步要求，开始输出架构方案。")}
        yield "好的！已按你确认的 **FastAPI**（需支持全异步）为你规划服务架构。"

    _patch_real_function_model(monkeypatch, FunctionModel(stream_function=stream_fn))

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "Ask User 单选测试"}).json()["data"]["session_uid"]

        resp1 = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={
                "threadId": sess_uid,
                "messages": [{"role": "user", "content": "帮我搭建一个新的 AI 后端服务"}],
                "forwardedProps": {"thinking_mode": "enabled"},
            },
        )
        assert resp1.status_code == 200, resp1.text
        run_uid = resp1.headers["X-Run-Uid"]
        events1 = _parse_sse_events(resp1.text)
        assert any(
            ev.get("type") == "RUN_FINISHED" and (ev.get("result") or {}).get("outcome") == "waiting_resume"
            for ev in events1
        )
        delta_interrupts = [
            patch["value"]
            for ev in events1
            if ev.get("type") == "STATE_DELTA"
            for patch in (ev.get("delta") or [])
            if patch.get("path") == "/interrupts"
        ]
        assert delta_interrupts and len(delta_interrupts[-1]) == 1
        intr_ui = delta_interrupts[-1][0]
        assert intr_ui["kind"] == InterruptKind.USER_INPUT
        assert intr_ui["title"] == "请选择后端框架"
        assert intr_ui["request_payload"]["options"][0]["label"] == "FastAPI"
        assert intr_ui["request_payload"]["options"][0]["description"] == "原生异步与类型校验"

        detail1 = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
        assert len(detail1["pending_interrupts"]) == 1
        intr_uid = detail1["pending_interrupts"][0]["interrupt_uid"]
        tc_id = detail1["pending_interrupts"][0]["tool_call_id"]
        assert tc_id == "tc_ask_stack_1"

        resp2 = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={
                "threadId": sess_uid,
                "runId": run_uid,
                "messages": [],
                "resume": [
                    {
                        "interruptId": intr_uid,
                        "toolCallId": tc_id,
                        "status": "resolved",
                        "payload": {
                            "selected_options": ["FastAPI"],
                            "custom_text": "需要全异步与 SSE",
                            "answer_text": "已选择：FastAPI；补充说明：需要全异步与 SSE",
                            "skipped": False,
                        },
                    }
                ],
            },
        )
        assert resp2.status_code == 200, resp2.text
        events2 = _parse_sse_events(resp2.text)
        assert any(
            ev.get("type") == "RUN_FINISHED" and (ev.get("result") or {}).get("outcome") == "completed"
            for ev in events2
        )
        assert turn_state["calls"] == 2
        assert len(turn_state["received_tool_returns"]) == 1
        tool_ret = json.loads(turn_state["received_tool_returns"][0])
        assert tool_ret["answered"] is True
        assert tool_ret["selected_options"] == ["FastAPI"]
        assert tool_ret["custom_text"] == "需要全异步与 SSE"

        async def _verify_db():
            async with AsyncSessionLocal() as db:
                run_row = (await db.execute(select(AgentRun).where(AgentRun.run_uid == run_uid))).scalars().first()
                assert run_row is not None and run_row.state == RunState.COMPLETED
                assert "deferred_messages_json" not in (run_row.input_payload_json or {})
                assert "deferred_reasoning_text" not in (run_row.input_payload_json or {})

                intr_row = (await db.execute(select(RunInterrupt).where(RunInterrupt.interrupt_uid == intr_uid))).scalars().first()
                assert intr_row is not None and intr_row.state == InterruptState.RESOLVED

                inv_row = (
                    await db.execute(
                        select(RunToolInvocation).where(
                            RunToolInvocation.run_uid == run_uid,
                            RunToolInvocation.tool_call_id == tc_id,
                        )
                    )
                ).scalars().first()
                assert inv_row is not None and inv_row.state == ToolInvocationState.COMPLETED
                assert "FastAPI" in (inv_row.result_preview or "")

                asst_msg = (
                    await db.execute(
                        select(SessionMessage)
                        .where(SessionMessage.run_uid == run_uid, SessionMessage.role == "assistant")
                        .order_by(SessionMessage.id.desc())
                    )
                ).scalars().first()
                assert asst_msg is not None
                assert "FastAPI" in (asst_msg.content_text or "")
                assert "收到用户回答后继续思考" in (asst_msg.reasoning_text or "")

        asyncio.run(_verify_db())


def test_real_pydantic_ask_user_free_text_and_skip(monkeypatch):
    """验证开放式无选项 ask_user 与用户跳过（skipped=True / status=cancelled）后模型自主完成任务。"""
    turn_state = {"calls": 0, "received_returns": []}

    async def stream_fn(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        turn_state["calls"] += 1
        if turn_state["calls"] == 1:
            yield {
                0: DeltaToolCall(
                    name="ask_user",
                    json_args=json.dumps(
                        {
                            "title": "补充目标受众",
                            "question": "这份产品文档主要面向哪类读者？",
                            "placeholder": "例如：外部开发者、内部运维或管理层",
                        },
                        ensure_ascii=False,
                    ),
                    tool_call_id="tc_ask_skip_1",
                )
            }
            return

        for msg in messages:
            if isinstance(msg, ModelRequest):
                for part in msg.parts:
                    if isinstance(part, ToolReturnPart) and part.tool_name == "ask_user":
                        turn_state["received_returns"].append(str(part.content))
        yield "了解，已默认按研发与架构团队视角完成产品设计文档。"

    _patch_real_function_model(monkeypatch, FunctionModel(stream_function=stream_fn))

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "Ask User 跳过测试"}).json()["data"]["session_uid"]

        resp1 = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={"threadId": sess_uid, "messages": [{"role": "user", "content": "帮我写一份系统架构介绍"}]},
        )
        assert resp1.status_code == 200, resp1.text
        run_uid = resp1.headers["X-Run-Uid"]

        detail1 = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
        intr = detail1["pending_interrupts"][0]
        assert intr["request_payload"]["options"] == []
        assert intr["request_payload"]["allow_custom"] is True

        resp2 = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={
                "threadId": sess_uid,
                "runId": run_uid,
                "messages": [],
                "resume": [
                    {
                        "interruptId": intr["interrupt_uid"],
                        "toolCallId": intr["tool_call_id"],
                        "status": "cancelled",
                        "payload": {"selected_options": [], "custom_text": "", "answer_text": "", "skipped": True},
                    }
                ],
            },
        )
        assert resp2.status_code == 200, resp2.text
        assert turn_state["calls"] == 2
        parsed_ret = json.loads(turn_state["received_returns"][0])
        assert parsed_ret["skipped"] is True
        assert parsed_ret["answered"] is False

        async def _verify_skip():
            async with AsyncSessionLocal() as db:
                intr_row = (
                    await db.execute(select(RunInterrupt).where(RunInterrupt.interrupt_uid == intr["interrupt_uid"]))
                ).scalars().first()
                assert intr_row is not None and intr_row.state == InterruptState.CANCELLED
                run_row = (await db.execute(select(AgentRun).where(AgentRun.run_uid == run_uid))).scalars().first()
                assert run_row is not None and run_row.state == RunState.COMPLETED

        asyncio.run(_verify_skip())


def test_chained_ask_user_and_waiting_resume_context_supplement(monkeypatch):
    """验证两轮连续 ask_user 链式澄清（不串扰旧 tool_call_id）及等待期间 Mid-Run Steering 补充上下文联动。"""
    turn_state = {"calls": 0, "turn3_texts": []}

    async def stream_fn(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        turn_state["calls"] += 1
        if turn_state["calls"] == 1:
            yield {
                0: DeltaToolCall(
                    name="ask_user",
                    json_args=json.dumps(
                        {"question": "第 1 步：选择部署方式？", "options": ["Docker Compose", "Kubernetes"], "multi_select": False},
                        ensure_ascii=False,
                    ),
                    tool_call_id="tc_chain_1",
                )
            }
            return
        if turn_state["calls"] == 2:
            yield {
                0: DeltaToolCall(
                    name="ask_user",
                    json_args=json.dumps(
                        {"question": "第 2 步：需要哪些可观测组件？", "options": ["Prometheus", "OpenTelemetry", "Loki"], "multi_select": True},
                        ensure_ascii=False,
                    ),
                    tool_call_id="tc_chain_2",
                )
            }
            return

        for msg in messages:
            if isinstance(msg, ModelRequest):
                for part in msg.parts:
                    content = getattr(part, "content", "")
                    turn_state["turn3_texts"].append(str(content))
        yield "已完成 Kubernetes + Prometheus/Loki 部署方案，并纳入你补充的零停机发布约束。"

    _patch_real_function_model(monkeypatch, FunctionModel(stream_function=stream_fn))

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "链式 Ask User + Steering"}).json()["data"]["session_uid"]

        r1 = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={"threadId": sess_uid, "messages": [{"role": "user", "content": "规划生产部署方案"}]},
        )
        assert r1.status_code == 200
        run_uid = r1.headers["X-Run-Uid"]

        d1 = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
        intr1 = d1["pending_interrupts"][0]
        assert intr1["tool_call_id"] == "tc_chain_1"

        r2 = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={
                "threadId": sess_uid,
                "runId": run_uid,
                "messages": [],
                "resume": [
                    {
                        "interruptId": intr1["interrupt_uid"],
                        "toolCallId": intr1["tool_call_id"],
                        "status": "resolved",
                        "payload": {"selected_options": ["Kubernetes"], "custom_text": "", "answer_text": "已选择：Kubernetes", "skipped": False},
                    }
                ],
            },
        )
        assert r2.status_code == 200
        ev2 = _parse_sse_events(r2.text)
        assert any(ev.get("type") == "RUN_FINISHED" and (ev.get("result") or {}).get("outcome") == "waiting_resume" for ev in ev2)

        d2 = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
        assert len(d2["pending_interrupts"]) == 1
        intr2 = d2["pending_interrupts"][0]
        assert intr2["tool_call_id"] == "tc_chain_2"
        assert intr2["request_payload"]["multi_select"] is True

        # 在第 2 次 WAITING_RESUME 期间通过 Mid-Run Steering 追加补充要求
        steer_resp = client.post(
            f"/api/v1/runs/{run_uid}/context",
            headers=headers,
            json={"message": "补充要求：必须支持零停机灰度发布", "mode": "steer"},
        )
        assert steer_resp.status_code == 200, steer_resp.text
        assert steer_resp.json()["data"]["action"] == "queued"

        r3 = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={
                "threadId": sess_uid,
                "runId": run_uid,
                "messages": [],
                "resume": [
                    {
                        "interruptId": intr2["interrupt_uid"],
                        "toolCallId": intr2["tool_call_id"],
                        "status": "resolved",
                        "payload": {
                            "selected_options": ["Prometheus", "Loki"],
                            "custom_text": "",
                            "answer_text": "已选择：Prometheus、Loki",
                            "skipped": False,
                        },
                    }
                ],
            },
        )
        assert r3.status_code == 200
        ev3 = _parse_sse_events(r3.text)
        assert any(ev.get("type") == "RUN_FINISHED" and (ev.get("result") or {}).get("outcome") == "completed" for ev in ev3)
        assert turn_state["calls"] == 3
        combined_turn3 = "\n".join(turn_state["turn3_texts"])
        assert "Prometheus" in combined_turn3 and "Loki" in combined_turn3
        assert "零停机灰度发布" in combined_turn3


def test_local_demo_ask_user_and_rbac_isolation(monkeypatch):
    """验证 local_demo 离线模式 Ask User 暂停/恢复，以及非会话所有者无法越权 resume 他人的 USER_INPUT 中断。"""
    _patch_local_demo_snapshot(monkeypatch)
    other_username = f"ask_other_{shortuuid.uuid()[:6].lower()}"

    with TestClient(create_app()) as client:
        admin_headers = _login_headers(client)
        create_u = client.post(
            "/api/v1/users",
            headers=admin_headers,
            json={"username": other_username, "password": "UserPass123!", "nickname": "AskUser隔离测试"},
        )
        assert create_u.status_code == 201, create_u.text
        other_headers = _login_headers(client, username=other_username, password="UserPass123!")

        sess_uid = client.post("/api/v1/sessions", headers=admin_headers, json={"title": "Demo Ask User"}).json()["data"]["session_uid"]

        r1 = client.post(
            "/api/v1/ag-ui/runs",
            headers=admin_headers,
            json={"threadId": sess_uid, "messages": [{"role": "user", "content": "请先向我提问澄清技术方案"}]},
        )
        assert r1.status_code == 200, r1.text
        run_uid = r1.headers["X-Run-Uid"]
        ev1 = _parse_sse_events(r1.text)
        assert any(ev.get("type") == "RUN_FINISHED" and (ev.get("result") or {}).get("outcome") == "waiting_resume" for ev in ev1)

        detail1 = client.get(f"/api/v1/sessions/{sess_uid}", headers=admin_headers).json()["data"]
        assert len(detail1["pending_interrupts"]) == 1
        intr = detail1["pending_interrupts"][0]
        assert intr["kind"] == InterruptKind.USER_INPUT
        assert len(intr["request_payload"]["options"]) == 3

        # 越权用户尝试 resume 管理员的 USER_INPUT 中断应被拒绝（404）
        forbidden = client.post(
            "/api/v1/ag-ui/runs",
            headers=other_headers,
            json={
                "threadId": sess_uid,
                "runId": run_uid,
                "messages": [],
                "resume": [
                    {
                        "interruptId": intr["interrupt_uid"],
                        "toolCallId": intr["tool_call_id"],
                        "status": "resolved",
                        "payload": {"selected_options": ["Go + Gin + Redis"], "custom_text": "", "skipped": False},
                    }
                ],
            },
        )
        assert forbidden.status_code == 404, forbidden.text

        # 会话所有者提交回答正常恢复完成
        r2 = client.post(
            "/api/v1/ag-ui/runs",
            headers=admin_headers,
            json={
                "threadId": sess_uid,
                "runId": run_uid,
                "messages": [],
                "resume": [
                    {
                        "interruptId": intr["interrupt_uid"],
                        "toolCallId": intr["tool_call_id"],
                        "status": "resolved",
                        "payload": {
                            "selected_options": ["Go + Gin + Redis"],
                            "custom_text": "吞吐优先",
                            "answer_text": "已选择：Go + Gin + Redis；补充说明：吞吐优先",
                            "skipped": False,
                        },
                    }
                ],
            },
        )
        assert r2.status_code == 200, r2.text
        ev2 = _parse_sse_events(r2.text)
        assert any(ev.get("type") == "RUN_FINISHED" and (ev.get("result") or {}).get("outcome") == "completed" for ev in ev2)

        detail2 = client.get(f"/api/v1/sessions/{sess_uid}", headers=admin_headers).json()["data"]
        assert detail2["pending_interrupts"] == []
        last_asst = [m for m in detail2["messages"] if m["role"] == "assistant"][-1]
        assert "Go + Gin + Redis" in (last_asst["content_text"] or "")
        assert "吞吐优先" in (last_asst["content_text"] or "")


def test_ask_user_multi_question_helpers():
    """验证多问题规范化（去重 ID、单选/多选/文本、最多 6 题）与多题回答格式化（含部分跳过）。"""
    norm = pydantic_runner._normalize_ask_user_questions(
        [
            {"id": "stack", "question": "选择语言栈？", "options": ["Python｜AI 生态强", "Go｜高并发"]},
            {"id": "obs", "question": "监控组件？", "options": ["Prometheus", "Loki"], "multi_select": True},
            {"question": "额外约束？"},
        ]
    )
    assert len(norm) == 3
    assert [q["id"] for q in norm] == ["stack", "obs", "q3"]
    assert norm[0]["options"][0] == {"label": "Python", "description": "AI 生态强"}
    assert norm[1]["multi_select"] is True
    assert norm[2]["options"] == [] and norm[2]["allow_custom"] is True

    ret_json, preview = pydantic_runner._format_ask_user_tool_result(
        {
            "answers": [
                {"id": "stack", "question": "选择语言栈？", "selected_options": ["Python"], "custom_text": "用 FastAPI"},
                {"id": "obs", "question": "监控组件？", "selected_options": ["Prometheus", "Loki"], "custom_text": ""},
                {"id": "q3", "question": "额外约束？", "selected_options": [], "custom_text": "", "skipped": True},
            ],
            "skipped": False,
        },
        InterruptState.RESOLVED,
    )
    parsed = json.loads(ret_json)
    assert parsed["answered"] is True
    assert len(parsed["answers"]) == 3
    assert parsed["answers"][0]["selected_options"] == ["Python"]
    assert parsed["answers"][1]["selected_options"] == ["Prometheus", "Loki"]
    assert parsed["answers"][2]["skipped"] is True
    assert "Python" in preview and "Prometheus、Loki" in preview and "跳过" in preview


def test_real_pydantic_ask_user_multi_question_form_and_openai_fallback(monkeypatch):
    """验证真实 PydanticAI 单次调用 ask_user 多问题表单（单选 + 多选 + 文本）暂停、恢复及 OpenAI 兼容网关多题提示格式化。"""
    turn_state = {"calls": 0, "received_returns": []}

    async def stream_fn(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        turn_state["calls"] += 1
        if turn_state["calls"] == 1:
            yield {
                0: DeltaToolCall(
                    name="ask_user",
                    json_args=json.dumps(
                        {
                            "title": "请确认 3 项架构偏好",
                            "questions": [
                                {
                                    "id": "framework",
                                    "question": "首选后端框架？",
                                    "options": ["FastAPI｜异步高性能", "Django｜开箱即用"],
                                    "multi_select": False,
                                },
                                {
                                    "id": "obs",
                                    "question": "需要哪些监控组件？",
                                    "options": ["Prometheus", "Langfuse", "Loki"],
                                    "multi_select": True,
                                },
                                {
                                    "id": "deadline",
                                    "question": "期望上线周期或合规要求？",
                                    "placeholder": "例如：2 周内 MVP",
                                },
                            ],
                        },
                        ensure_ascii=False,
                    ),
                    tool_call_id="tc_multi_q_1",
                )
            }
            return

        for msg in messages:
            if isinstance(msg, ModelRequest):
                for part in msg.parts:
                    if isinstance(part, ToolReturnPart) and part.tool_name == "ask_user":
                        turn_state["received_returns"].append(str(part.content))
        yield "收到你的 3 项确认！已按 FastAPI + Prometheus/Langfuse（2 周内 MVP）生成完整实施方案。"

    _patch_real_function_model(monkeypatch, FunctionModel(stream_function=stream_fn))

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "Ask User 多问题表单"}).json()["data"]["session_uid"]

        r1 = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={"threadId": sess_uid, "messages": [{"role": "user", "content": "从零设计微服务架构"}]},
        )
        assert r1.status_code == 200, r1.text
        run_uid = r1.headers["X-Run-Uid"]

        detail1 = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
        assert len(detail1["pending_interrupts"]) == 1
        intr = detail1["pending_interrupts"][0]
        assert intr["kind"] == InterruptKind.USER_INPUT
        assert intr["title"] == "请确认 3 项架构偏好"
        qs = intr["request_payload"]["questions"]
        assert len(qs) == 3
        assert qs[0]["id"] == "framework" and qs[0]["options"][0]["label"] == "FastAPI"
        assert qs[1]["id"] == "obs" and qs[1]["multi_select"] is True
        assert qs[2]["id"] == "deadline" and qs[2]["options"] == []

        # 顺带验证 OpenAI 兼容网关暂停格式化支持多问题渲染
        from app.api.v1.openai_compat import _format_waiting_resume_fallback_text

        oai_text = asyncio.run(_format_waiting_resume_fallback_text(run_uid, sess_uid))
        assert "1. 首选后端框架？" in oai_text
        assert "2. 需要哪些监控组件？（多选）" in oai_text
        assert "3. 期望上线周期或合规要求？（文本回答）" in oai_text

        # 提交多问题表单回答（第 3 题留空由模型默认决策）
        r2 = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={
                "threadId": sess_uid,
                "runId": run_uid,
                "messages": [],
                "resume": [
                    {
                        "interruptId": intr["interrupt_uid"],
                        "toolCallId": intr["tool_call_id"],
                        "status": "resolved",
                        "payload": {
                            "selected_options": ["FastAPI", "Prometheus", "Langfuse"],
                            "custom_text": "2 周内 MVP",
                            "answer_text": (
                                "1. 首选后端框架？ -> 已选择：FastAPI；"
                                "2. 需要哪些监控组件？ -> 已选择：Prometheus、Langfuse；"
                                "3. 期望上线周期或合规要求？ -> 2 周内 MVP"
                            ),
                            "skipped": False,
                            "answers": [
                                {
                                    "id": "framework",
                                    "question": "首选后端框架？",
                                    "selected_options": ["FastAPI"],
                                    "custom_text": "",
                                    "skipped": False,
                                },
                                {
                                    "id": "obs",
                                    "question": "需要哪些监控组件？",
                                    "selected_options": ["Prometheus", "Langfuse"],
                                    "custom_text": "",
                                    "skipped": False,
                                },
                                {
                                    "id": "deadline",
                                    "question": "期望上线周期或合规要求？",
                                    "selected_options": [],
                                    "custom_text": "2 周内 MVP",
                                    "skipped": False,
                                },
                            ],
                        },
                    }
                ],
            },
        )
        assert r2.status_code == 200, r2.text
        ev2 = _parse_sse_events(r2.text)
        assert any(ev.get("type") == "RUN_FINISHED" and (ev.get("result") or {}).get("outcome") == "completed" for ev in ev2)
        assert turn_state["calls"] == 2
        ret_obj = json.loads(turn_state["received_returns"][0])
        assert ret_obj["answered"] is True
        assert len(ret_obj["answers"]) == 3
        assert ret_obj["answers"][0]["selected_options"] == ["FastAPI"]
        assert ret_obj["answers"][1]["selected_options"] == ["Prometheus", "Langfuse"]
        assert ret_obj["answers"][2]["custom_text"] == "2 周内 MVP"


def test_local_demo_ask_user_multi_question_form(monkeypatch):
    """验证 local_demo 离线模式通过「多问题」关键词触发 3 题表单并正常恢复。"""
    _patch_local_demo_snapshot(monkeypatch)
    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "Demo 多问题表单"}).json()["data"]["session_uid"]

        r1 = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={"threadId": sess_uid, "messages": [{"role": "user", "content": "请发一个多问题表单确认方案"}]},
        )
        assert r1.status_code == 200, r1.text
        run_uid = r1.headers["X-Run-Uid"]

        d1 = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
        assert len(d1["pending_interrupts"]) == 1
        intr = d1["pending_interrupts"][0]
        assert len(intr["request_payload"]["questions"]) == 3

        r2 = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={
                "threadId": sess_uid,
                "runId": run_uid,
                "messages": [],
                "resume": [
                    {
                        "interruptId": intr["interrupt_uid"],
                        "toolCallId": intr["tool_call_id"],
                        "status": "resolved",
                        "payload": {
                            "answers": [
                                {"id": "stack", "question": "技术栈", "selected_options": ["FastAPI + PostgreSQL（推荐）"], "custom_text": ""},
                                {"id": "observability", "question": "可观测组件", "selected_options": ["OpenTelemetry + Langfuse"], "custom_text": ""},
                                {"id": "constraints", "question": "合规要求", "selected_options": [], "custom_text": "内网离线部署"},
                            ],
                            "skipped": False,
                        },
                    }
                ],
            },
        )
        assert r2.status_code == 200, r2.text
        d2 = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
        assert d2["pending_interrupts"] == []
        last_asst = [m for m in d2["messages"] if m["role"] == "assistant"][-1]
        assert "FastAPI + PostgreSQL" in (last_asst["content_text"] or "")
        assert "内网离线部署" in (last_asst["content_text"] or "")
