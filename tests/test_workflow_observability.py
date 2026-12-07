# -*- coding: utf-8 -*-
# @Time    : 2026-12-04 15:23:16
# @Author  : yangyuexiong
# @File    : test_workflow_observability.py

"""验证工作流发布、原子派发及受权限约束的运行观测。"""

import asyncio
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import func, select

from app.core.config import get_config
from app.core.enums import AuditResourceType, PlatformRunWindow, RunEventType, RunModelAttemptStatus, RunState, UpstreamRetryOperation, UserRole
from app.models.identity.admin import Admin
from app.models.agents.agent_config import AgentConfig
from app.models.runs.agent_run import AgentRun
from app.models.sessions.agent_session import AgentSession
from app.models.agents.agent_share import AgentShare
from app.models.identity.audit_event import AuditEvent
from app.models.base import shanghai_now
from app.models.workspace.workspace_thread import WorkspaceDispatch, WorkspaceThread, WorkspaceTurnBudget
from app.services.runs.run_manager import append_model_attempt, claim_run, complete_run, create_run, reserve_model_call
from app.services.workspace.workspace_handoff import workspace_handoff_text
from tests.test_ag_ui import environment


async def login(client, username):
    """使用测试账号登录并返回授权请求头。"""
    credentials = {
        "identifier": username,
        "password": "StrongPassword123",
    }
    response = await client.post("/api/v1/auth/login", json=credentials)
    assert response.status_code == 200
    return {
        "Authorization": "Bearer " + response.json()["data"]["access_token"],
    }


def test_workflow_publication_and_idempotent_serial_execution(tmp_path, monkeypatch):
    """验证发布快照、并发派发去重、顺序交付以及共享撤销。"""
    from app.services.workspace.workspace_coordination import RECONCILIATION_INSTRUCTION, workspace_prompt_context

    monkeypatch.setattr(get_config(), "WORKFLOW_MAX_MODEL_CALLS", 24)

    async def exercise():
        """以两个测试账号验证共享步骤、版本冲突和权限回收。"""
        async with environment(tmp_path) as (sessions, client, owner):
            async with sessions.begin() as db:
                db.add(AgentConfig(id=2, owner_id=2, name="共享复核助手", default_model_id=1))
                db.add(AgentShare(agent_id=2, user_id=1))
            other = await login(client, "ag-ui-other")
            owner["X-Request-ID"] = "workflow-audit-1"
            owner["X-Forwarded-For"] = "203.0.113.8"
            root = "/api/v1/workflows"
            workflow = {
                "name": "两步流程",
                "delivery_contract": "reconciliation",
                "steps": [
                    {
                        "agent_id": 1,
                        "task": "取数",
                    },
                    {
                        "agent_id": 2,
                        "task": "复核",
                    },
                ],
            }
            created = await client.post(root, headers=owner, json=workflow)
            assert created.status_code == 201, created.text
            record = created.json()["data"]
            path = root + "/" + str(record["id"])
            assert (await client.get(path, headers=other)).status_code == 404
            assert (await client.get(root, headers=other)).json()["data"]["items"] == []
            version = {
                "expected_version": 1,
            }
            published = await client.post(path + "/publish", headers=owner, json=version)
            assert published.status_code == 200, published.text
            assert "25 次模型调用" in published.json()["data"]["budget_warning"]
            assert "每轮上限为 24 次" in published.json()["data"]["budget_warning"]
            changed = {
                "name": "下一版",
                "delivery_contract": "general",
                "steps": list(reversed(workflow["steps"])),
                **version,
            }
            edited = await client.put(path, headers=owner, json=changed)
            assert edited.status_code == 200, edited.text
            assert edited.json()["data"]["published"]["steps"] == workflow["steps"]
            assert edited.json()["data"]["delivery_contract"] == "general"
            assert edited.json()["data"]["published"]["delivery_contract"] == "reconciliation"
            assert (await client.put(path, headers=owner, json=changed)).status_code == 409
            assert (await client.post(path + "/publish", headers=owner, json=version)).status_code == 409
            body = {
                "input": "验证",
                "published_version": 1,
                "request_id": str(uuid4()),
            }
            responses = await asyncio.gather(*(client.post(path + "/execute", headers=owner, json=body) for _ in range(2)))
            assert sorted(response.status_code for response in responses) == [200, 201], [response.text for response in responses]
            result = responses[0].json()["data"]
            assert result == responses[1].json()["data"]
            thread = result["thread_id"]
            async with sessions.begin() as db:
                events = (await db.scalars(
                    select(AuditEvent)
                    .where(AuditEvent.resource_type == AuditResourceType.WORKFLOW, AuditEvent.resource_id == str(record["id"]))
                    .order_by(AuditEvent.id),
                )).all()
                assert [event.action for event in events] == ["workflow.create", "workflow.publish", "workflow.update", "workflow.execute"]
                assert all(event.actor_id == 1 and event.request_id == "workflow-audit-1" and event.ip == "127.0.0.1" for event in events)
                dispatch = await db.get(WorkspaceDispatch, (thread, 1))
                assert dispatch.routing["workflow"]["steps"] == workflow["steps"]
                assert dispatch.routing["delivery_contract"] == "reconciliation" and dispatch.coordination == "pending"
                assert (await db.get(WorkspaceTurnBudget, (thread, 1))).max_calls == 24
                children = select(AgentSession.id).where(AgentSession.workspace_thread_id == thread)
                runs = (await db.scalars(select(AgentRun).where(AgentRun.session_id.in_(children)).order_by(AgentRun.workspace_step))).all()
                first, second = runs
                user_text, guidance, data = await workspace_prompt_context(db, first, body["input"])
                assert user_text == body["input"] and RECONCILIATION_INSTRUCTION in guidance and "取数" in data
                assert [first.agent_id, second.agent_id] == [1, 2]
                assert second.workspace_predecessor_id == first.id
                started = await claim_run(db, first.id)
                await complete_run(db, first.id, started.lease_token, final_text="已交付的取数结果")
                assert "已交付的取数结果" in await workspace_handoff_text(db, second)
                shared = await db.scalar(select(AgentShare).where(AgentShare.agent_id == 2))
                await db.delete(shared)
            snapshot = (await client.get("/api/v1/workspace/threads/" + thread, headers=owner)).json()["data"]
            assert snapshot["workflows"]["1"] == {
                "id": record["id"],
                "name": workflow["name"],
                "version": 1,
                "steps": 2,
            }
            conflict = {
                **body,
                "input": "不同输入",
            }
            assert (await client.post(path + "/execute", headers=owner, json=conflict)).status_code == 409
            assert (await client.get("/api/v1/runs/" + second.id + "/model-calls", headers=owner)).status_code == 404
            fresh = {
                **body,
                "request_id": str(uuid4()),
            }
            blocked = await client.post(path + "/execute", headers=owner, json=fresh)
            assert blocked.status_code == 409, blocked.text
            async with sessions() as db:
                assert await db.scalar(select(func.count()).select_from(WorkspaceThread)) == 1
                assert await db.scalar(select(func.count()).select_from(WorkspaceDispatch)) == 1
                assert await db.scalar(select(func.count()).select_from(AgentRun)) == 2
            monkeypatch.setattr(get_config(), "WORKSPACE_CHAT_DISPATCH_ENABLED", False)
            assert (await client.post(path + "/execute", headers=owner, json=fresh)).status_code == 503
            retry = await client.post(path + "/execute", headers=owner, json=body)
            assert retry.status_code == 200 and retry.json()["data"] == result

    asyncio.run(exercise())


def test_platform_window_and_model_attempt_pagination_are_scoped(tmp_path):
    """验证平台统计口径和逐次模型记录的授权与分页。"""

    async def exercise():
        """构造跨窗口记录及缺少结果的旧尝试，并核对接口输出。"""
        async with environment(tmp_path) as (sessions, client, owner):
            now = shanghai_now(naive=True)
            async with sessions.begin() as db:
                admin = await db.get(Admin, 2)
                admin.role = UserRole.ADMIN
                history = [
                    ("owner-completed", 1, RunState.COMPLETED, timedelta(minutes=3), 42),
                    ("owner-failed", 1, RunState.FAILED, timedelta(minutes=3), 8),
                    ("cancelled", 2, RunState.CANCELLED, timedelta(hours=1), 0),
                    ("older", 2, RunState.TIMED_OUT, timedelta(days=2), 0),
                ]
                runs = [
                    AgentRun(id=run_id, owner_id=user, thread_id=run_id, state=state, create_time=now - age, reported_total_tokens=tokens)
                    for run_id, user, state, age, tokens in history
                ]
                db.add_all(runs)
                trace = await create_run(db, 1, agent_id=1, model_id=1)
                claimed = await claim_run(db, trace.id)
                for status in (RunModelAttemptStatus.FAILED, RunModelAttemptStatus.SUCCEEDED, None):
                    token = claimed.lease_token
                    await reserve_model_call(db, trace.id, token)
                    start_trace = {
                        "operation": UpstreamRetryOperation.CHAT,
                    }
                    finish_trace = {
                        "status": status,
                        "elapsed_ms": 22,
                        "total_tokens": 5,
                        "cache_read_tokens": 3,
                        "first_token_ms": 12,
                    }
                    seq = await append_model_attempt(db, trace.id, token, RunEventType.MODEL_ATTEMPT_STARTED, trace=start_trace if status is not None else None)
                    if status == RunModelAttemptStatus.SUCCEEDED:
                        await append_model_attempt(db, trace.id, token, RunEventType.MODEL_ATTEMPT_RESPONDING, seq, trace=dict(first_data_ms=6))
                    await append_model_attempt(
                        db,
                        trace.id,
                        token,
                        RunEventType.MODEL_ATTEMPT_FINISHED,
                        seq,
                        trace=finish_trace if status is not None else None,
                    )
                await complete_run(db, trace.id, claimed.lease_token, final_text="必须保密的回答")
                live_id = trace.id
            admin = await login(client, "ag-ui-other")
            url = "/api/v1/runs/platform"
            assert (await client.get(url, headers=owner)).status_code == 403
            filters = {
                "state": RunState.FAILED,
                "size": 1,
            }
            response = await client.get(url, headers=admin, params=filters)
            assert response.status_code == 200, response.text
            data = response.json()["data"]
            assert response.headers["Cache-Control"] == "private, no-store"
            assert data["total"] == 1
            assert data["totals"] == {
                "runs": 4,
                "successes": 2,
                "eligible": 3,
                "reported_tokens": 50,
            }
            assert set(data["items"][0]) == {"id", "state", "create_time", "owned"}
            assert data["items"][0]["owned"] is False
            week_params = {
                "window": PlatformRunWindow.WEEK,
                "through": data["through"],
            }
            week = await client.get(url, headers=admin, params=week_params)
            assert week.json()["data"]["totals"]["eligible"] == 4
            failures = "/api/v1/runs/" + live_id + "/model-calls"
            assert (await client.get(failures, headers=admin)).status_code == 404
            first_params = {
                "limit": 1,
            }
            first = await client.get(failures, headers=owner, params=first_params)
            assert first.status_code == 200, first.text
            data = first.json()["data"]
            assert data["model_call_count"] == 3
            assert data["items"][0]["status"] == RunModelAttemptStatus.FAILED
            assert data["items"][0]["first_data_ms"] is None
            after = data["next_after"]
            second_params = {
                "after": after,
            }
            second = await client.get(failures, headers=owner, params=second_params)
            data = second.json()["data"]
            assert [item["status"] for item in data["items"]] == [RunModelAttemptStatus.SUCCEEDED, RunModelAttemptStatus.UNKNOWN]
            assert data["items"][1]["elapsed_ms"] is None
            assert data["items"][1]["first_data_ms"] is None
            assert data["items"][1]["cache_read_tokens"] is None
            assert data["items"][0]["elapsed_ms"] == 22
            assert data["items"][0]["cache_read_tokens"] == 3
            assert data["items"][0]["first_token_ms"] == 12
            assert data["items"][0]["first_data_ms"] == 6
            assert data["next_after"] is None
            assert "必须保密" not in second.text

    asyncio.run(exercise())
