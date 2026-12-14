# @Time    : 2026-12-14 14:55:00
# @Author  : yangyuexiong
# @File    : test_context_supplement.py

"""运行中动态补充上下文（Mid-Run Steering）端到端测试：覆盖原生 agent.iter 热注入、撤回、审批恢复、竞态兜底与 RBAC 隔离。"""

import asyncio
from collections.abc import AsyncIterator
import json
import os
from types import SimpleNamespace

from fastapi.testclient import TestClient
from pydantic_ai import ModelMessage
from pydantic_ai.messages import ModelRequest, ModelResponse
from pydantic_ai.models.function import AgentInfo, DeltaThinkingPart, DeltaToolCall, FunctionModel
import shortuuid
from sqlalchemy import select

from app.core.enums import MessageRole, RunKind, RunState, RunTriggerType, ThinkingMode
from app.db.session import AsyncSessionLocal
from app.main import create_app
from app.models.admin import Admin
from app.models.runs.agent_run import AgentRun
from app.models.runs.run_event import RunEvent
from app.models.sessions.agent_session import AgentSession
from app.models.sessions.session_message import SessionMessage
from app.runtime.engine import pydantic_runner
from app.runtime.executor.run_executor import ContextSupplementItem, run_executor
from app.services.runs import run_service

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")


def _login_headers(client: TestClient, username: str = "admin", password: str = "admin123") -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    token = resp.json()["data"]["token"]
    return {"Authorization": f"Bearer {token}"}


def _build_real_snapshot() -> dict:
    return {
        "agent": {"agent_uid": "agt_steer", "code": "steer_agent", "name": "热注入测试助手"},
        "model": {
            "provider_uid": "prv_fake_steer",
            "provider_code": "openai_steer",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19999/v1",
            "model_code": "fake-steer-model",
            "supports_vision": False,
        },
        "instructions": {"system_prompt": "你是热注入测试助手。", "prompt_merge_strategy": "append_harness"},
        "runtime_settings": {"max_subagent_depth": 1, "enable_subagent_delegation": False},
        "subagents": [],
        "skills": [],
        "knowledge_bases": [],
        "tools": [],
        "mcp_servers": [],
    }


def _patch_real_provider(monkeypatch, model_obj):
    async def fake_creds(_provider_uid: str):
        return "sk-test-steer", "http://127.0.0.1:19999/v1", "openai_compatible"

    async def fake_cfg(_provider_uid: str):
        return {
            "provider_code": "openai_steer",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19999/v1",
            "api_key": "sk-test-steer",
            "timeout_seconds": 30,
            "max_retries": 1,
            "extra_headers": {},
        }

    async def noop_close(_model):
        return None

    monkeypatch.setattr(pydantic_runner, "resolve_provider_credentials", fake_creds)
    monkeypatch.setattr(pydantic_runner, "resolve_provider_runtime_config", fake_cfg)
    monkeypatch.setattr(pydantic_runner, "build_pydantic_ai_model", lambda **_kwargs: model_obj)
    monkeypatch.setattr(pydantic_runner, "close_pydantic_ai_model", noop_close)


def test_build_pydantic_history_skips_cancelled_and_merges_injected_supplements():
    """验证历史规整会跳过已撤回/取消的补充消息，并将已注入补充合并进同一 ModelRequest。"""
    msgs = [
        SimpleNamespace(
            role=MessageRole.USER,
            run_uid="run_1",
            content_text="原始任务：分析华东仓 SLA",
            parts_json=[{"type": "text", "content": "原始任务：分析华东仓 SLA"}],
        ),
        SimpleNamespace(
            role=MessageRole.USER,
            run_uid="run_1",
            content_text="已撤回的误输入",
            parts_json=[{"type": "context_supplement", "mode": "steer", "status": "cancelled"}],
        ),
        SimpleNamespace(
            role=MessageRole.USER,
            run_uid="run_1",
            content_text="补充：仅看华东二号仓",
            parts_json=[{"type": "context_supplement", "mode": "steer", "status": "injected"}],
        ),
        SimpleNamespace(
            role=MessageRole.ASSISTANT,
            run_uid="run_1",
            content_text="已完成华东二号仓 SLA 排查。",
            parts_json=[],
        ),
        SimpleNamespace(
            role=MessageRole.USER,
            run_uid="run_2",
            content_text="继续输出行动计划",
            parts_json=[{"type": "text", "content": "继续输出行动计划"}],
        ),
    ]
    history = pydantic_runner._build_pydantic_history(msgs, exclude_run_uid="run_2")
    assert len(history) == 2
    assert isinstance(history[0], ModelRequest)
    assert isinstance(history[1], ModelResponse)
    req_text = str(history[0].parts[0].content)
    assert "原始任务：分析华东仓 SLA" in req_text
    assert "补充：仅看华东二号仓" in req_text
    assert "已撤回的误输入" not in req_text


def test_real_pydantic_ai_mid_tool_gap_hot_injection(monkeypatch):
    """验证真实 PydanticAI agent.iter() 在工具执行间隙热注入补充上下文，触发第二轮模型请求与 DB/SSE 状态流转。"""
    seen_calls: list[list[str]] = []
    tool_entered = asyncio.Event()
    supplement_pushed = asyncio.Event()

    async def fake_stream(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        part_texts = [
            str(getattr(part, "content", getattr(part, "tool_name", "")))
            for msg in messages
            for part in msg.parts
        ]
        seen_calls.append(part_texts)
        if len(seen_calls) == 1:
            yield {
                0: DeltaToolCall(
                    name="create_plan",
                    json_args=json.dumps({"titles": ["检查仓配指标"]}, ensure_ascii=False),
                    tool_call_id="call_steer_plan_1",
                )
            }
        else:
            yield "已结合补充要求，聚焦华东二号仓完成 SLA 复盘。"

    orig_create_plan = pydantic_runner.create_plan_tasks

    async def slow_create_plan_tasks(*args, **kwargs):
        tool_entered.set()
        await asyncio.wait_for(supplement_pushed.wait(), timeout=5.0)
        return await orig_create_plan(*args, **kwargs)

    _patch_real_provider(monkeypatch, FunctionModel(stream_function=fake_stream))
    monkeypatch.setattr(pydantic_runner, "create_plan_tasks", slow_create_plan_tasks)

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "工具间隙热注入"}).json()["data"]["session_uid"]
        run_uid = f"run_steer_{shortuuid.uuid()[:10]}"

        async def _run_scenario():
            async with AsyncSessionLocal() as db:
                admin = (await db.execute(select(Admin).where(Admin.username == "admin"))).scalars().first()
                assert admin is not None
                user_id = admin.id
                sess = (await db.execute(select(AgentSession).where(AgentSession.session_uid == sess_uid))).scalars().first()
                assert sess is not None
                sess.last_message_seq = 1
                sess.active_run_uid = run_uid
                sess.last_run_uid = run_uid
                db.add(
                    AgentRun(
                        run_uid=run_uid,
                        session_uid=sess_uid,
                        root_run_uid=run_uid,
                        agent_uid="agt_steer",
                        agent_name="热注入测试助手",
                        run_kind=RunKind.ROOT,
                        depth=0,
                        trigger_type=RunTriggerType.USER_MESSAGE,
                        state=RunState.RUNNING,
                        thinking_mode=ThinkingMode.AUTO,
                        input_payload_json={"message": "分析 Q4 全网仓配 SLA"},
                        agent_config_snapshot_json=_build_real_snapshot(),
                    )
                )
                await db.commit()

            task = asyncio.create_task(
                pydantic_runner._execute_real_pydantic_ai(
                    run_uid=run_uid,
                    session_uid=sess_uid,
                    root_run_uid=run_uid,
                    snapshot=_build_real_snapshot(),
                    user_prompt="分析 Q4 全网仓配 SLA",
                    thinking_mode=ThinkingMode.AUTO,
                    depth=0,
                    is_subagent=False,
                    history_messages=[],
                )
            )
            await asyncio.wait_for(tool_entered.wait(), timeout=5.0)

            async with AsyncSessionLocal() as db:
                res = await run_service.append_run_context(
                    db,
                    user_id=user_id,
                    run_uid=run_uid,
                    message="补充：只看华东二号仓，并对比 97.5% SLA 红线",
                    mode="steer",
                )
            assert res["action"] == "queued"
            assert res["enqueue_id"]
            supp_msg_uid = res["message_uid"]
            supplement_pushed.set()

            final_text, _arts, waiting = await asyncio.wait_for(task, timeout=10.0)
            assert waiting is False
            assert "华东二号仓" in final_text

            async with AsyncSessionLocal() as db:
                sm = (
                    await db.execute(select(SessionMessage).where(SessionMessage.message_uid == supp_msg_uid))
                ).scalars().first()
                assert sm is not None
                assert sm.is_deleted == 0
                supp_meta = next(p for p in (sm.parts_json or []) if p.get("type") == "context_supplement")
                assert supp_meta["status"] == "injected"
                assert supp_meta["enqueue_id"] == res["enqueue_id"]

                events = (
                    await db.execute(
                        select(RunEvent).where(RunEvent.root_run_uid == run_uid).order_by(RunEvent.seq.asc())
                    )
                ).scalars().all()
                custom_names = [
                    (ev.payload_json or {}).get("name")
                    for ev in events
                    if (ev.payload_json or {}).get("type") == "CUSTOM"
                ]
                assert "CONTEXT_SUPPLEMENT_QUEUED" in custom_names
                assert "CONTEXT_SUPPLEMENT_INJECTED" in custom_names

        asyncio.run(_run_scenario())

    assert len(seen_calls) == 2
    assert any("只看华东二号仓" in txt for txt in seen_calls[1])


def test_real_pydantic_ai_text_redirect_and_dequeue_withdrawal(monkeypatch):
    """验证纯文本流式期间补充触发自动续跑，且注入前撤回（dequeue）的消息不会送入模型并会被软删除。"""
    seen_calls: list[list[str]] = []
    first_chunk_emitted = asyncio.Event()
    supplements_processed = asyncio.Event()

    async def fake_stream(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        part_texts = [
            str(getattr(part, "content", getattr(part, "tool_name", "")))
            for msg in messages
            for part in msg.parts
        ]
        seen_calls.append(part_texts)
        if len(seen_calls) == 1:
            yield "第一段初步结论。"
            first_chunk_emitted.set()
            await asyncio.wait_for(supplements_processed.wait(), timeout=5.0)
            yield "（第一段收尾）"
        else:
            yield "第二段续跑：已纳入保留的补充约束。"

    _patch_real_provider(monkeypatch, FunctionModel(stream_function=fake_stream))

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "文本续跑与撤回"}).json()["data"]["session_uid"]
        run_uid = f"run_redir_{shortuuid.uuid()[:10]}"

        async def _run_scenario():
            async with AsyncSessionLocal() as db:
                admin = (await db.execute(select(Admin).where(Admin.username == "admin"))).scalars().first()
                assert admin is not None
                user_id = admin.id
                sess = (await db.execute(select(AgentSession).where(AgentSession.session_uid == sess_uid))).scalars().first()
                assert sess is not None
                sess.last_message_seq = 1
                sess.active_run_uid = run_uid
                sess.last_run_uid = run_uid
                db.add(
                    AgentRun(
                        run_uid=run_uid,
                        session_uid=sess_uid,
                        root_run_uid=run_uid,
                        agent_uid="agt_steer",
                        agent_name="热注入测试助手",
                        run_kind=RunKind.ROOT,
                        depth=0,
                        trigger_type=RunTriggerType.USER_MESSAGE,
                        state=RunState.RUNNING,
                        thinking_mode=ThinkingMode.AUTO,
                        input_payload_json={"message": "写一段简要分析"},
                        agent_config_snapshot_json=_build_real_snapshot(),
                    )
                )
                await db.commit()

            task = asyncio.create_task(
                pydantic_runner._execute_real_pydantic_ai(
                    run_uid=run_uid,
                    session_uid=sess_uid,
                    root_run_uid=run_uid,
                    snapshot=_build_real_snapshot(),
                    user_prompt="写一段简要分析",
                    thinking_mode=ThinkingMode.AUTO,
                    depth=0,
                    is_subagent=False,
                    history_messages=[],
                )
            )
            await asyncio.wait_for(first_chunk_emitted.wait(), timeout=5.0)

            async with AsyncSessionLocal() as db:
                keep_res = await run_service.append_run_context(
                    db,
                    user_id=user_id,
                    run_uid=run_uid,
                    message="保留约束：补充量化扣罚金额",
                    mode="steer",
                )
                drop_res = await run_service.append_run_context(
                    db,
                    user_id=user_id,
                    run_uid=run_uid,
                    message="误发送内容：绝不应进入模型",
                    mode="steer",
                )
                cancel_res = await run_service.cancel_run_context(
                    db,
                    user_id=user_id,
                    run_uid=run_uid,
                    message_uid=drop_res["message_uid"],
                )
            assert cancel_res["cancelled"] is True
            assert cancel_res["already_injected"] is False
            supplements_processed.set()

            final_text, _arts, waiting = await asyncio.wait_for(task, timeout=10.0)
            assert waiting is False
            assert "第一段初步结论" in final_text
            assert "第二段续跑" in final_text

            async with AsyncSessionLocal() as db:
                kept = (
                    await db.execute(select(SessionMessage).where(SessionMessage.message_uid == keep_res["message_uid"]))
                ).scalars().first()
                dropped = (
                    await db.execute(select(SessionMessage).where(SessionMessage.message_uid == drop_res["message_uid"]))
                ).scalars().first()
                assert kept is not None and kept.is_deleted == 0
                assert next(p for p in (kept.parts_json or []) if p.get("type") == "context_supplement")["status"] == "injected"
                assert dropped is not None and dropped.is_deleted == 1
                assert next(p for p in (dropped.parts_json or []) if p.get("type") == "context_supplement")["status"] == "cancelled"

        asyncio.run(_run_scenario())

    assert len(seen_calls) == 2
    assert any("保留约束：补充量化扣罚金额" in txt for txt in seen_calls[1])
    assert not any("绝不应进入模型" in txt for txt in seen_calls[1])


def test_context_supplement_api_waiting_resume_toctou_and_rbac(monkeypatch):
    """验证补充上下文 HTTP 接口：WAITING_RESUME 排队与撤回、恢复后消化、终态 TOCTOU 回退以及跨用户 403 隔离。"""
    orig_build = run_service.build_agent_config_snapshot

    async def _wrapped_demo(db, agent_uid: str, **kwargs):
        snap = await orig_build(db, agent_uid, **kwargs)
        snap["model"]["provider_code"] = "local_demo"
        snap["model"]["model_code"] = "yp-demo-multi-agent"
        return snap

    monkeypatch.setattr(run_service, "build_agent_config_snapshot", _wrapped_demo)
    monkeypatch.setattr(pydantic_runner, "build_agent_config_snapshot", _wrapped_demo)

    with TestClient(create_app()) as client:
        admin_headers = _login_headers(client)
        other_user = f"steer_u_{shortuuid.uuid()[:6].lower()}"
        create_u = client.post(
            "/api/v1/users",
            headers=admin_headers,
            json={"username": other_user, "password": "UserPass123!", "nickname": "隔离测试员"},
        )
        assert create_u.status_code == 201, create_u.text
        other_headers = _login_headers(client, other_user, "UserPass123!")

        sess_uid = client.post("/api/v1/sessions", headers=admin_headers, json={"title": "审批补充测试"}).json()["data"]["session_uid"]

        # 1. 触发演示模式审批暂停（WAITING_RESUME）
        with client.stream(
            "POST",
            "/api/v1/ag-ui/runs",
            headers=admin_headers,
            json={
                "threadId": sess_uid,
                "messages": [{"id": "m_app_1", "role": "user", "content": "请写入报告并触发审批"}],
                "forwardedProps": {"thinking_mode": "disabled"},
            },
        ) as resp:
            assert resp.status_code == 200
            waiting_run_uid = resp.headers["X-Run-Uid"]
            _ = resp.read()

        # 2. 跨用户无权补充或撤回
        forbidden_post = client.post(
            f"/api/v1/runs/{waiting_run_uid}/context",
            headers=other_headers,
            json={"message": "越权补充"},
        )
        assert forbidden_post.status_code == 403

        # 3. 审批暂停期间提交两条补充并撤回第一条
        supp1 = client.post(
            f"/api/v1/runs/{waiting_run_uid}/context",
            headers=admin_headers,
            json={"message": "这条审批前撤回"},
        )
        assert supp1.status_code == 200
        supp1_data = supp1.json()["data"]
        assert supp1_data["action"] == "queued"

        forbidden_del = client.delete(
            f"/api/v1/runs/{waiting_run_uid}/context/{supp1_data['message_uid']}",
            headers=other_headers,
        )
        assert forbidden_del.status_code == 403

        del1 = client.delete(
            f"/api/v1/runs/{waiting_run_uid}/context/{supp1_data['message_uid']}",
            headers=admin_headers,
        )
        assert del1.status_code == 200
        assert del1.json()["data"]["cancelled"] is True

        supp2 = client.post(
            f"/api/v1/runs/{waiting_run_uid}/context",
            headers=admin_headers,
            json={"message": "审批通过后补充：请附带执行时间戳"},
        )
        assert supp2.status_code == 200
        supp2_uid = supp2.json()["data"]["message_uid"]

        # 4. 批准审批恢复运行，验证第二条补充被自动消费吸收
        detail_before = client.get(f"/api/v1/sessions/{sess_uid}", headers=admin_headers).json()["data"]
        intr = detail_before["pending_interrupts"][0]
        with client.stream(
            "POST",
            "/api/v1/ag-ui/runs",
            headers=admin_headers,
            json={
                "threadId": sess_uid,
                "runId": waiting_run_uid,
                "messages": [],
                "resume": [
                    {
                        "interruptId": intr["interrupt_uid"],
                        "toolCallId": intr.get("tool_call_id"),
                        "status": "resolved",
                        "payload": {"approved": True},
                    }
                ],
            },
        ) as resume_resp:
            assert resume_resp.status_code == 200
            sse_body = resume_resp.read().decode("utf-8")
        assert "CONTEXT_SUPPLEMENT_INJECTED" in sse_body
        assert "请附带执行时间戳" in sse_body

        # 5. 已注入后再次撤回返回 already_injected=True
        late_del = client.delete(
            f"/api/v1/runs/{waiting_run_uid}/context/{supp2_uid}",
            headers=admin_headers,
        )
        assert late_del.status_code == 200
        assert late_del.json()["data"]["cancelled"] is False
        assert late_del.json()["data"]["already_injected"] is True

        # 6. 终态 TOCTOU 兜底：Run 已完成时提交补充不报 409，返回 run_already_finished
        toctou = client.post(
            f"/api/v1/runs/{waiting_run_uid}/context",
            headers=admin_headers,
            json={"message": "Run 结束后的边界提交"},
        )
        assert toctou.status_code == 200
        assert toctou.json()["data"]["action"] == "run_already_finished"
        assert toctou.json()["data"]["run_state"] == RunState.COMPLETED


def test_demo_pipeline_consumes_pending_supplement():
    """验证本地演示模式可消费 RunExecutor 中缓冲的补充上下文并落库注入事件。"""
    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "Demo 补充测试"}).json()["data"]["session_uid"]
        run_uid = f"run_demo_s_{shortuuid.uuid()[:8]}"
        msg_uid = f"msg_demo_s_{shortuuid.uuid()[:8]}"

        async def _run_demo():
            async with AsyncSessionLocal() as db:
                db.add(
                    SessionMessage(
                        message_uid=msg_uid,
                        session_uid=sess_uid,
                        root_run_uid=run_uid,
                        run_uid=run_uid,
                        seq=2,
                        role=MessageRole.USER,
                        state="completed",
                        visibility="public",
                        content_text="演示补充：增加华南冷链对比维度",
                        parts_json=[
                            {"type": "context_supplement", "mode": "steer", "status": "queued", "enqueue_id": None},
                            {"type": "text", "content": "演示补充：增加华南冷链对比维度"},
                        ],
                    )
                )
                await db.commit()

            run_executor._pending_steers[run_uid] = [
                ContextSupplementItem(
                    message_uid=msg_uid,
                    content="演示补充：增加华南冷链对比维度",
                    attachment_uids=[],
                    mode="steer",
                )
            ]
            snapshot = {
                "agent": {"agent_uid": "agt_demo", "code": "demo_coord", "name": "Y-Point 演示助手"},
                "model": {"provider_code": "local_demo", "model_code": "yp-demo-multi-agent", "display_name": "Demo"},
                "instructions": {"system_prompt": "演示", "prompt_merge_strategy": "append_harness"},
                "runtime_settings": {"enable_subagent_delegation": False},
                "subagents": [],
                "skills": [],
            }
            final_text, _arts, waiting = await pydantic_runner._execute_demo_pipeline(
                run_uid=run_uid,
                session_uid=sess_uid,
                root_run_uid=run_uid,
                snapshot=snapshot,
                user_prompt="分析区域仓履约情况",
                thinking_mode=ThinkingMode.ENABLED,
                depth=0,
                is_subagent=False,
            )
            assert waiting is False
            assert "增加华南冷链对比维度" in final_text

            async with AsyncSessionLocal() as db:
                sm = (await db.execute(select(SessionMessage).where(SessionMessage.message_uid == msg_uid))).scalars().first()
                assert sm is not None
                assert next(p for p in (sm.parts_json or []) if p.get("type") == "context_supplement")["status"] == "injected"
                asst = (
                    await db.execute(
                        select(SessionMessage).where(
                            SessionMessage.root_run_uid == run_uid,
                            SessionMessage.role == MessageRole.ASSISTANT,
                        )
                    )
                ).scalars().first()
                assert asst is not None
                assert "--- 结合补充上下文继续思考 ---" in (asst.reasoning_text or "")
                assert "增加华南冷链对比维度" in (asst.reasoning_text or "")

        asyncio.run(_run_demo())


def test_real_pydantic_ai_supplement_triggers_second_round_reasoning_with_divider(monkeypatch):
    """验证补充上下文触发第二轮模型推理时，会产生二次深度思考流并自动插入分段提示。"""
    call_count = 0
    first_text_emitted = asyncio.Event()
    supplement_sent = asyncio.Event()

    async def fake_stream(
        messages: list[ModelMessage], _info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall] | dict[int, DeltaThinkingPart]]:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            yield {0: DeltaThinkingPart(content="第一轮思考：先梳理全网区域仓概览。")}
            yield "第一段回答：已完成初步概览。"
            first_text_emitted.set()
            await asyncio.wait_for(supplement_sent.wait(), timeout=5.0)
        else:
            yield {0: DeltaThinkingPart(content="第二轮思考：结合补充要求，重点对比华东二号仓 97.5% 红线。")}
            yield "第二段回答：已聚焦华东二号仓输出差异结论。"

    _patch_real_provider(monkeypatch, FunctionModel(stream_function=fake_stream))

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "二次思考分段测试"}).json()["data"]["session_uid"]
        run_uid = f"run_rsn2_{shortuuid.uuid()[:10]}"

        async def _run_scenario():
            async with AsyncSessionLocal() as db:
                admin = (await db.execute(select(Admin).where(Admin.username == "admin"))).scalars().first()
                assert admin is not None
                user_id = admin.id
                sess = (await db.execute(select(AgentSession).where(AgentSession.session_uid == sess_uid))).scalars().first()
                assert sess is not None
                sess.last_message_seq = 1
                sess.active_run_uid = run_uid
                sess.last_run_uid = run_uid
                db.add(
                    AgentRun(
                        run_uid=run_uid,
                        session_uid=sess_uid,
                        root_run_uid=run_uid,
                        agent_uid="agt_steer",
                        agent_name="热注入测试助手",
                        run_kind=RunKind.ROOT,
                        depth=0,
                        trigger_type=RunTriggerType.USER_MESSAGE,
                        state=RunState.RUNNING,
                        thinking_mode=ThinkingMode.ENABLED,
                        input_payload_json={"message": "分析仓配 SLA"},
                        agent_config_snapshot_json=_build_real_snapshot(),
                    )
                )
                await db.commit()

            task = asyncio.create_task(
                pydantic_runner._execute_real_pydantic_ai(
                    run_uid=run_uid,
                    session_uid=sess_uid,
                    root_run_uid=run_uid,
                    snapshot=_build_real_snapshot(),
                    user_prompt="分析仓配 SLA",
                    thinking_mode=ThinkingMode.ENABLED,
                    depth=0,
                    is_subagent=False,
                    history_messages=[],
                )
            )
            await asyncio.wait_for(first_text_emitted.wait(), timeout=5.0)

            async with AsyncSessionLocal() as db:
                res = await run_service.append_run_context(
                    db,
                    user_id=user_id,
                    run_uid=run_uid,
                    message="补充：重点对比华东二号仓 97.5% 红线",
                    mode="steer",
                )
            assert res["action"] == "queued"
            supplement_sent.set()

            final_text, _arts, waiting = await asyncio.wait_for(task, timeout=10.0)
            assert waiting is False
            assert "第一段回答" in final_text
            assert "第二段回答" in final_text

            async with AsyncSessionLocal() as db:
                asst = (
                    await db.execute(
                        select(SessionMessage).where(
                            SessionMessage.root_run_uid == run_uid,
                            SessionMessage.role == MessageRole.ASSISTANT,
                        )
                    )
                ).scalars().first()
                assert asst is not None
                rsn = asst.reasoning_text or ""
                assert "第一轮思考：先梳理全网区域仓概览。" in rsn
                assert "--- 结合补充上下文继续思考 ---" in rsn
                assert "第二轮思考：结合补充要求，重点对比华东二号仓 97.5% 红线。" in rsn

                events = (
                    await db.execute(
                        select(RunEvent).where(RunEvent.root_run_uid == run_uid).order_by(RunEvent.seq.asc())
                    )
                ).scalars().all()
                ev_types = [ev.event_type for ev in events]
                assert ev_types.count("REASONING_START") == 2
                assert ev_types.count("REASONING_END") == 2

        asyncio.run(_run_scenario())
