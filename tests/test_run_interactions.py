# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 18:19:48
# @Author  : yangyuexiong
# @File    : test_run_interactions.py

"""验证持久人工暂停、附件重演及提交预检。"""

import asyncio
import io
from uuid import uuid4

from fastapi import UploadFile
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool
from sqlalchemy import func, select

from app.core.config import get_config
from app.core.enums import RunState
from app.models.agents.agent_config import AgentConfig
from app.models.runs.agent_run import AgentRun
from app.models.sessions.agent_session import AgentSession
from app.models.artifacts.artifact import Artifact
from app.services.artifacts.artifact_store import save_upload
from app.services.runs.run_dispatcher import dispatch_next_run
from app.services.runs.run_executor import execute_text_run
from app.services.tools.worker_tools import make_worker_tool_resolver
from tests.test_ag_ui import environment
from tests.test_knowledge import KnowledgeModel, submit_agent_run

SESSION = "/api/v1/agents/1/sessions/session"
RUNS = f"{SESSION}/runs"


async def upload(sessions, root, content: str) -> str:
    """保存可由正式附件读取链访问的测试文件。"""
    root.mkdir(mode=0o700, exist_ok=True)
    artifact, _ = await save_upload(UploadFile(file=io.BytesIO(content.encode()), filename="plan.txt"), 1, root)
    async with sessions.begin() as db:
        db.add(artifact)
    return artifact.id


def test_model_boundary_pause_survives_worker_change(tmp_path):
    """验证模型未发出、跨执行实例恢复、重复确认冲突及取消。"""

    async def exercise():
        """通过 HTTP 改变等待状态并用新的执行实例恢复检查点。"""
        async with environment(tmp_path) as (sessions, client, headers):
            checkpoint = tmp_path / "graph.sqlite"
            response = await submit_agent_run(client, RUNS, headers=headers, json=dict(input_text="初始任务"))
            url = f"/api/v1/runs/{response.json()['data']['id']}"
            requested = await client.post(f"{url}/pause", headers=headers)
            assert requested.status_code == 200, requested.text
            run_id = requested.json()["data"]["id"]
            paused = await execute_text_run(sessions, run_id, KnowledgeModel(responses=[]), checkpoint)
            assert paused.state == RunState.WAITING_FOR_APPROVAL, paused.failure_code
            assert paused.lease_token is None and paused.model_call_count == 0
            snapshot = (await client.get(url, headers=headers)).json()["data"]
            plan = snapshot["human_pause"]
            assert plan["boundary"] == "before_model"
            body = dict(version=plan["version"], instruction="只输出摘要")
            responses = await asyncio.gather(*(client.post(f"{url}/pause/resume", headers=headers, json=body) for _ in range(2)))
            assert sorted(item.status_code for item in responses) == [200, 409]

            class Probe(KnowledgeModel):
                """检查补充指示已进入模型请求。"""

                async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
                    """确认原用户消息仍在且补充指示同轮生效。"""
                    assert any(isinstance(message, HumanMessage) and "只输出摘要" in str(message.content) for message in messages)
                    return await super()._agenerate(messages, stop=stop, run_manager=run_manager, **kwargs)

            async def resolve_model(db, run):
                """在新一轮 Worker 调用中构造模型。"""
                return Probe(responses=[AIMessage(content="摘要。")])

            final = await dispatch_next_run(
                sessions, checkpoint, resolve_model=resolve_model, resolve_tools=make_worker_tool_resolver(sessions),
            )
            assert final.state == RunState.COMPLETED, final.failure_code
            assert final.model_call_count == 1

            response = await submit_agent_run(client, RUNS, headers=headers, json=dict(input_text="下一轮"))
            run_id = response.json()["data"]["id"]
            url = f"/api/v1/runs/{run_id}"
            assert (await client.post(f"{url}/pause", headers=headers)).status_code == 200
            paused = await execute_text_run(sessions, run_id, KnowledgeModel(responses=[]), checkpoint)
            assert paused.state == RunState.WAITING_FOR_APPROVAL, paused.failure_code
            assert (await client.post(f"{url}/cancel", headers=headers)).json()["data"]["state"] == RunState.CANCELLED
            assert (await client.post(f"{url}/pause/resume", headers=headers, json=dict(version=paused.human_pause["version"]))).status_code == 409

    asyncio.run(exercise())


def test_tool_boundary_pause_replans_before_dispatch(tmp_path):
    """模型已发出时请求暂停，在派发工具前撤下原批次并重新规划。"""

    async def exercise():
        """控制模型响应时序，验证工具计数与重规划的模型输入。"""
        async with environment(tmp_path) as (sessions, client, headers):
            checkpoint = tmp_path / "graph.sqlite"
            started, release = asyncio.Event(), asyncio.Event()
            response = await submit_agent_run(client, RUNS, headers=headers, json=dict(input_text="查看清单"))
            run_id = response.json()["data"]["id"]
            url = f"/api/v1/runs/{run_id}"

            @tool
            def lookup() -> str:
                """读取清单。"""
                raise AssertionError("待派发的批次应被撤下")

            async def tools(db, run):
                """返回当前运行可用的只读工具。"""
                return [lookup], {}

            class Probe(KnowledgeModel):
                """模拟已发出的模型调用返回一批工具。"""

                async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
                    """阻塞在可观测的模型请求内，直到暂停请求提交。"""
                    started.set()
                    await release.wait()
                    return await super()._agenerate(messages, stop=stop, run_manager=run_manager, **kwargs)

            call = dict(id="lookup-1", name="lookup", args={})
            running = asyncio.create_task(execute_text_run(
                sessions, run_id, Probe(responses=[AIMessage(content="", tool_calls=[call])]), checkpoint, resolve_tools=tools,
            ))
            await asyncio.wait_for(started.wait(), timeout=10)
            request = await client.post(f"{url}/pause", headers=headers)
            release.set()
            assert request.status_code == 200, request.text
            paused = await running
            assert paused.state == RunState.WAITING_FOR_APPROVAL, paused.failure_code
            assert paused.human_pause["boundary"] == "before_tools" and paused.human_pause["tool_names"] == ["lookup"]
            assert paused.model_call_count == 1 and paused.tool_call_count == 0
            ready = await client.post(
                f"{url}/pause/resume", headers=headers, json=dict(version=paused.human_pause["version"], instruction="直接汇总", skip_tools=True),
            )
            assert ready.status_code == 200, ready.text

            class Replan(KnowledgeModel):
                """检查重新规划所需的补充指示及原计划的取消记录。"""

                async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
                    """确认原工具调用有一条未执行的反馈。"""
                    assert any(isinstance(message, ToolMessage) and message.tool_call_id == "lookup-1" for message in messages)
                    assert any("直接汇总" in str(message.content) for message in messages)
                    return await super()._agenerate(messages, stop=stop, run_manager=run_manager, **kwargs)

            final = await execute_text_run(sessions, run_id, Replan(responses=[AIMessage(content="已汇总。")]), checkpoint, resolve_tools=tools, resume=True)
            assert final.state == RunState.COMPLETED, final.failure_code
            assert final.tool_call_count == 0 and final.model_call_count == 2

    asyncio.run(exercise())


def test_submission_rejects_oversized_system_and_pages_text(tmp_path, monkeypatch):
    """通过正常提交与 Trace 验证超窗回滚、分段正文和字符范围。"""
    root = tmp_path / "artifacts"
    monkeypatch.setattr(get_config(), "ARTIFACT_STORAGE_DIR", str(root))

    async def exercise():
        """使用落盘文件、实际工具解析及运行事件测试分页。"""
        async with environment(tmp_path) as (sessions, client, headers):
            async with sessions.begin() as db:
                agent = await db.get(AgentConfig, 1)
                agent.system_prompt = "规则" * 5500
            rejected = await submit_agent_run(client, RUNS, headers=headers, json=dict(input_text="一句话"))
            assert rejected.status_code == 413, rejected.text
            assert rejected.json()["data"]["reason"] == "context_window_exceeded"
            async with sessions.begin() as db:
                assert await db.scalar(select(func.count()).select_from(AgentRun)) == 0
                assert (await db.get(AgentSession, "session")).version == 1
                (await db.get(AgentConfig, 1)).system_prompt = ""
            content = "甲乙丙丁" * 2400
            artifact_id = await upload(sessions, root, content)
            response = await submit_agent_run(
                client, RUNS, headers=headers, json=dict(input_text="查阅附件", artifact_ids=[artifact_id], context_artifact_ids=[artifact_id]),
            )
            assert response.status_code == 201, response.text
            run_id = response.json()["data"]["id"]
            call = dict(id="attachment-1", name="read_attachment_page", args=dict(artifact_id=artifact_id, offset=5, limit=9))
            model = KnowledgeModel(responses=[AIMessage(content="", tool_calls=[call]), AIMessage(content="已查阅。")])
            run = await execute_text_run(sessions, run_id, model, tmp_path / "graph.sqlite", resolve_tools=make_worker_tool_resolver(sessions))
            assert run.state == RunState.COMPLETED, run.failure_code
            assert run.paged_attachment_ids == [artifact_id]
            trace = (await client.get(f"/api/v1/runs/{run_id}/calls", headers=headers)).json()["data"]
            assert trace[0]["attachment_range"] == dict(artifact_id=artifact_id, start=5, end=14, total_characters=len(content))

    asyncio.run(exercise())


def test_attachment_replay_checks_file_version(tmp_path, monkeypatch):
    """从同一终态复读明确选择的文件，再拒绝替换版本和清理后的引用。"""
    root = tmp_path / "artifacts"
    checkpoint = tmp_path / "graph.sqlite"
    monkeypatch.setattr(get_config(), "ARTIFACT_STORAGE_DIR", str(root))
    monkeypatch.setattr(get_config(), "CHECKPOINT_SQLITE_PATH", checkpoint)

    async def exercise():
        """复查独立会话、源指针、幂等和对源文件的版本校验。"""
        async with environment(tmp_path) as (sessions, client, headers):
            artifact_id = await upload(sessions, root, "首版方案")
            response = await submit_agent_run(
                client, RUNS, headers=headers, json=dict(input_text="读方案", artifact_ids=[artifact_id], context_artifact_ids=[artifact_id]),
            )
            run_id = response.json()["data"]["id"]
            source = await execute_text_run(sessions, run_id, KnowledgeModel(responses=[AIMessage(content="收到。")]), checkpoint)
            assert source.state == RunState.COMPLETED, source.failure_code
            url = f"{RUNS}/{run_id}/branches"
            branch_id = str(uuid4())
            data = dict(branch_id=branch_id, replay_artifact_id=artifact_id)
            result = await client.post(url, headers=headers, json=data)
            assert result.status_code == 201, result.text
            branch = result.json()["data"]
            assert branch["source_run_id"] == run_id and branch["thread_id"] != source.thread_id
            assert branch["replayed_attachment"]["end"] == 4
            assert (await client.post(url, headers=headers, json=data)).status_code == 200
            assert (await client.post(url, headers=headers, json=dict(branch_id=branch_id))).status_code == 409
            async with sessions.begin() as db:
                file = await db.get(Artifact, artifact_id)
                file.sha256 = "0" * 64
            data["branch_id"] = str(uuid4())
            assert (await client.post(url, headers=headers, json=data)).status_code == 409
            async with sessions.begin() as db:
                (await db.get(Artifact, artifact_id)).is_deleted = 1
            assert (await client.post(url, headers=headers, json=data)).status_code == 404

    asyncio.run(exercise())


def test_pause_rechecks_shared_agent_after_confirmation(tmp_path):
    """暂停版本有效时允许确认，领取后发现撤权则停止在模型前。"""
    from sqlalchemy import delete

    from app.models.agents.agent_share import AgentShare

    async def exercise():
        """在已确认但尚未恢复的窗口撤销共享权限。"""
        async with environment(tmp_path) as (sessions, client, headers):
            checkpoint = tmp_path / "graph.sqlite"
            async with sessions.begin() as db:
                (await db.get(AgentConfig, 1)).owner_id = 2
                db.add(AgentShare(agent_id=1, user_id=1))
            response = await submit_agent_run(client, RUNS, headers=headers, json=dict(input_text="核对共享资料"))
            assert response.status_code == 201, response.text
            run_id = response.json()["data"]["id"]
            url = f"/api/v1/runs/{run_id}"
            assert (await client.post(f"{url}/pause", headers=headers)).status_code == 200
            paused = await execute_text_run(sessions, run_id, KnowledgeModel(responses=[]), checkpoint)
            assert paused.state == RunState.WAITING_FOR_APPROVAL
            body = dict(version=paused.human_pause["version"])
            assert (await client.post(f"{url}/pause/resume", headers=headers, json=body)).status_code == 200
            async with sessions.begin() as db:
                await db.execute(delete(AgentShare).where(AgentShare.agent_id == 1))
            assert (await client.post(f"{url}/pause/resume", headers=headers, json=body)).status_code == 404
            result = await execute_text_run(
                sessions, run_id, KnowledgeModel(responses=[]), checkpoint, resolve_tools=make_worker_tool_resolver(sessions), resume=True,
            )
            assert result.state == RunState.FAILED and result.failure_code == "agent_access_revoked"
            assert result.model_call_count == 0

    asyncio.run(exercise())


def test_pause_waits_for_inflight_tool_then_expires(tmp_path):
    """已发出的工具继续到明确结束，下一模型请求暂停，到期释放线程。"""
    from datetime import timedelta

    from app.models.base import shanghai_now
    from app.services.runs.run_pause import expire_human_pauses

    async def exercise():
        """在工具持续执行时提出暂停请求，再验证等待到期后的线程回收。"""
        async with environment(tmp_path) as (sessions, client, headers):
            checkpoint = tmp_path / "graph.sqlite"
            started, release = asyncio.Event(), asyncio.Event()

            @tool
            async def lookup() -> str:
                """读取已许可的资料。"""
                started.set()
                await release.wait()
                return "已读取"

            async def tools(db, run):
                """注入可控制结束时点的只读工具。"""
                return [lookup], {}

            response = await submit_agent_run(client, RUNS, headers=headers, json=dict(input_text="读取资料"))
            run_id = response.json()["data"]["id"]
            url = f"/api/v1/runs/{run_id}"
            call = dict(id="lookup-2", name="lookup", args={})
            model = KnowledgeModel(responses=[AIMessage(content="", tool_calls=[call])])
            running = asyncio.create_task(execute_text_run(sessions, run_id, model, checkpoint, resolve_tools=tools))
            await asyncio.wait_for(started.wait(), timeout=10)
            request = await client.post(f"{url}/pause", headers=headers)
            release.set()
            assert request.status_code == 200, request.text
            paused = await running
            assert paused.state == RunState.WAITING_FOR_APPROVAL and paused.model_call_count == paused.tool_call_count == 1
            assert paused.human_pause["boundary"] == "before_model"
            trace = (await client.get(f"{url}/calls", headers=headers)).json()["data"]
            assert trace[0]["status"] == "succeeded"
            async with sessions.begin() as db:
                run = await db.get(AgentRun, run_id)
                run.human_pause = {
                    **run.human_pause,
                    "expires_at": (shanghai_now(naive=True) - timedelta(seconds=1)).isoformat(),
                }
                await db.flush()
                assert await expire_human_pauses(db) == 1
                assert run.state == RunState.TIMED_OUT and run.active_thread_id is None

    asyncio.run(exercise())


def test_ask_user_waits_for_answer_and_resumes(tmp_path):
    """验证模型提问持久化，空答复拦截，用户回答进入同一检查点。"""

    async def exercise():
        async with environment(tmp_path) as (sessions, client, headers):
            response = await submit_agent_run(client, RUNS, headers=headers, json=dict(input_text="对账"))
            run_id = response.json()["data"]["id"]
            url = f"/api/v1/runs/{run_id}"
            model = KnowledgeModel(responses=[
                AIMessage(content="", tool_calls=[{
                    "name": "ask_user", "args": {"question": "请选择对账月份"}, "id": "ask-month",
                }]),
                AIMessage(content="继续对账"),
            ])
            checkpoint = tmp_path / "ask.sqlite"
            resolver = make_worker_tool_resolver(sessions)
            paused = await execute_text_run(sessions, run_id, model, checkpoint, resolve_tools=resolver)
            assert paused.state == RunState.WAITING_FOR_APPROVAL, paused.failure_code
            plan = (await client.get(url, headers=headers)).json()["data"]["human_pause"]
            assert plan["question"] == "请选择对账月份"
            assert paused.tool_call_count == 0
            body = {"version": plan["version"]}
            assert (await client.post(f"{url}/pause/resume", headers=headers, json=body)).status_code == 409
            body["instruction"] = "十一月"
            assert (await client.post(f"{url}/pause/resume", headers=headers, json=body)).status_code == 200
            completed = await execute_text_run(sessions, run_id, model, checkpoint, resolve_tools=resolver, resume=True)
            assert completed.state == RunState.COMPLETED, completed.failure_code
            assert completed.tool_call_count == 1

    asyncio.run(exercise())
