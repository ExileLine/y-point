# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 20:21:04
# @Author  : yangyuexiong
# @File    : test_session_branches.py

"""通过 AG-UI 和真实 SQLite 检查点验证会话分支。"""

import asyncio
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.core.config import get_config
from app.models.runs.agent_run import AgentRun
from tests.test_ag_ui import environment
from tests.test_knowledge import KnowledgeModel
from tests.test_memory_extraction import complete_turn

ROOT = "/api/v1/agents/1/sessions"
HISTORY = "/api/v1/agents/1/ag-ui/threads"


def test_branch_from_earlier_checkpoint(tmp_path, monkeypatch):
    """从旧轮次分叉，分别验证上下文、公开历史、并发幂等及来源引用。"""
    checkpoint = tmp_path / "worker.sqlite"
    monkeypatch.setattr(get_config(), "CHECKPOINT_SQLITE_PATH", checkpoint)

    async def exercise():
        """经正式路由建立两条独立线程并读取其历史。"""
        async with environment(tmp_path) as (sessions, client, headers):
            path = f"{ROOT}/session/runs"
            anchor = await complete_turn(client, headers, sessions, checkpoint, path, "共同条件：六周。")
            later = await complete_turn(client, headers, sessions, checkpoint, path, "仅原会话：自研。")
            original = (await client.get(f"{HISTORY}/session", headers=headers)).json()["data"]
            url = f"{path}/{anchor}/branches"
            branch_id = str(uuid4())
            body = {
                "branch_id": branch_id,
            }
            first, retry = await asyncio.gather(*(client.post(url, headers=headers, json=body) for _ in range(2)))
            assert sorted([first.status_code, retry.status_code]) == [200, 201], [first.text, retry.text]
            assert first.json()["data"]["source_run_id"] == anchor
            assert first.json()["data"]["thread_id"] != "checkpoint-thread"
            history = (await client.get(f"{HISTORY}/{branch_id}", headers=headers)).json()["data"]
            assert [item["content"] for item in history["messages"]] == ["共同条件：六周。", "收到。"]
            assert (await client.post(f"{path}/{later}/branches", headers=headers, json=body)).status_code == 409
            assert (await client.delete(f"{ROOT}/session", headers=headers)).status_code == 409

            class Probe(KnowledgeModel):
                """观察新线程实际发送的用户消息。"""

                async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
                    """确认新请求保留分支前缀，并在新问题前附上当前接入信息。"""
                    prior, route, current = [message.content for message in messages if isinstance(message, HumanMessage)]
                    assert [prior, current] == ["共同条件：六周。", "分支方案：采购。"]
                    assert "当前模型接入配置" in route
                    assert any(isinstance(m, AIMessage) and m.text == "收到。" for m in messages)
                    return ChatResult(generations=[ChatGeneration(message=AIMessage(content="采购计划。"))])

            await complete_turn(client, headers, sessions, checkpoint, f"{ROOT}/{branch_id}/runs", "分支方案：采购。", Probe(responses=[]))
            assert (await client.get(f"{HISTORY}/session", headers=headers)).json()["data"] == original
            await complete_turn(client, headers, sessions, checkpoint, path, "继续自研。")
            assert (await client.delete(f"{ROOT}/{branch_id}", headers=headers)).status_code == 200
            async with sessions.begin() as db:
                run = await db.get(AgentRun, anchor)
                run.checkpoint_id = str(uuid4())
            assert (await client.post(url, headers=headers, json=dict(branch_id=str(uuid4())))).status_code == 409
            assert (await client.delete(f"{ROOT}/session", headers=headers)).status_code == 200
            assert (await client.post(url, headers=headers, json=dict(branch_id=str(uuid4())))).status_code == 404

    asyncio.run(exercise())


def test_branch_rejects_unproven_history_and_revoked_access(tmp_path, monkeypatch):
    """逐项验证跨用户、共享撤权、配置版本、早期副作用和审计缺口。"""
    from sqlalchemy import delete, func, select

    from app.core.enums import RunCallFailure, RunEventType
    from app.models.agents.agent_config import AgentConfig
    from app.models.runs.agent_run_event import AgentRunEvent
    from app.models.sessions.agent_session import AgentSession
    from app.models.agents.agent_share import AgentShare

    checkpoint = tmp_path / "worker.sqlite"
    monkeypatch.setattr(get_config(), "CHECKPOINT_SQLITE_PATH", checkpoint)

    async def exercise():
        """每次拒绝均检查 HTTP 语义并确认没有残留分支。"""
        async with environment(tmp_path) as (sessions, client, headers):
            path = f"{ROOT}/session/runs"
            first = await complete_turn(client, headers, sessions, checkpoint, path, "预算六万元")
            last = await complete_turn(client, headers, sessions, checkpoint, path, "期限六周")
            url = f"{path}/{last}/branches"
            body = {
                "branch_id": str(uuid4()),
            }
            async with sessions.begin() as db:
                agent = await db.get(AgentConfig, 1)
                agent.owner_id = 2
            login = await client.post("/api/v1/auth/login", json=dict(identifier="ag-ui-other", password="StrongPassword123"))
            other = {
                "Authorization": f"Bearer {login.json()['data']['access_token']}",
            }
            assert (await client.post(url, headers=other, json=body)).status_code == 404
            assert (await client.post(url, headers=headers, json=body)).status_code == 404
            async with sessions.begin() as db:
                db.add(AgentShare(agent_id=1, user_id=1))
                agent = await db.get(AgentConfig, 1)
                agent.version += 1
            assert (await client.post(url, headers=headers, json=body)).status_code == 409
            async with sessions.begin() as db:
                agent = await db.get(AgentConfig, 1)
                agent.version -= 1
                row = await db.scalar(select(AgentRunEvent).where(AgentRunEvent.run_id == first, AgentRunEvent.sequence == 2))
                row.event_type = RunEventType.TOOL_FAILED
                row.failure_code = RunCallFailure.RESULT_UNKNOWN
            assert (await client.post(url, headers=headers, json=body)).status_code == 409
            async with sessions.begin() as db:
                await db.execute(delete(AgentRunEvent).where(AgentRunEvent.run_id == first, AgentRunEvent.sequence == 2))
            assert (await client.post(url, headers=headers, json=body)).status_code == 409
            async with sessions() as db:
                assert await db.scalar(select(func.count()).select_from(AgentSession)) == 1

    asyncio.run(exercise())
