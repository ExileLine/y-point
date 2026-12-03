# -*- coding: utf-8 -*-
# @Time    : 2026-12-02 13:28:56
# @Author  : yangyuexiong
# @File    : test_workspace_chat.py

"""主对话的授权、提交一致性及公开历史回归。"""

import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.core.enums import RunState
from app.models.agent_config import AgentConfig
from app.models.agent_run import AgentRun
from app.models.agent_session import AgentSession
from app.models.agent_share import AgentShare
from tests.test_ag_ui import environment
from tests.test_ag_ui_version_history import complete_on_stream, request_body


def test_workspace_turn_budget_is_shared_across_router_members_and_summary(tmp_path, monkeypatch):
    """路由和成员共用额度，两个独立 Worker 进程接手后仍能交付已完成部分。"""
    import os
    import subprocess
    import sys

    from langchain_core.messages import AIMessage

    from app.core.config import get_config
    from app.models.workspace_thread import WorkspaceTurnBudget
    from app.services import workspace_routing
    from app.services.run_executor import execute_text_run
    from tests.test_knowledge import KnowledgeModel

    class Router:
        """向正式路由返回两份分工。"""

        async def ainvoke(self, _messages):
            """消耗一个正式路由预算名额。"""
            return AIMessage(content='{"assignments":[{"agent_id":1,"task":"查账"},{"agent_id":2,"task":"复核"}],"question":""}')

    monkeypatch.setattr(get_config(), "WORKSPACE_CHAT_MAX_MODEL_CALLS", 2)
    monkeypatch.setattr(workspace_routing, "build_chat_model", lambda *args, **kwargs: Router())

    async def exercise():
        """并发执行两个成员，再以新 Worker 会话尝试汇总。"""
        async with environment(tmp_path) as (sessions, client, headers):
            async with sessions.begin() as db:
                db.add(AgentConfig(id=2, owner_id=1, name="复核", default_model_id=1))
            url, identity = await create(client, headers)
            response = await client.post(
                url + "/dispatch",
                headers=headers,
                json=dict(mode="collaborate", request_id=str(uuid4()), expected_version=1, message="部门账务核对"),
            )
            assert response.status_code == 201, response.text
            snapshot = (await client.get(url, headers=headers)).json()["data"]
            results = await asyncio.gather(*(
                execute_text_run(sessions, turn["run_id"], KnowledgeModel(responses=[AIMessage(content="已交付。")]), tmp_path / "checkpoint.db")
                for turn in snapshot["turns"]
            ))
            assert {run.state for run in results} == {RunState.COMPLETED, RunState.FAILED}
            failed = next(run for run in results if run.state == RunState.FAILED)
            assert failed.failure_code == "model_call_budget_exceeded"
            async with sessions() as db:
                budget = await db.get(WorkspaceTurnBudget, (identity, 1))
                assert budget.calls == budget.max_calls == 2
            worker_env = dict(
                os.environ,
                FAST_API_ENV="test",
                DB_BACKEND="sqlite",
                SQLITE_DATABASE=str(tmp_path / "ag-ui.db"),
                CHECKPOINT_BACKEND="sqlite",
                ARTIFACT_STORAGE_DIR=str(tmp_path / "artifacts"),
                WORKER_LOG_FILE=str(tmp_path / "worker.log"),
                REDIS_ENABLED="False",
            )
            command = [sys.executable, "-m", "app.cli.run_worker", "--once", "--checkpoint-db", str(tmp_path / "checkpoint.db")]
            delivered = None
            for _ in range(2):
                worker = await asyncio.to_thread(subprocess.run, command, env=worker_env, capture_output=True, text=True, timeout=45)
                assert worker.returncode == 0, worker.stderr
                snapshot = (await client.get(url, headers=headers)).json()["data"]
                summary = snapshot["coordination"]["1"]["summary"]
                assert len(summary["sources"]) == len(summary["missing"]) == 1
                assert "额度已用完" in summary["answer"]
                if delivered is None:
                    delivered = summary
                assert delivered == summary
                async with sessions() as db:
                    budget = await db.get(WorkspaceTurnBudget, (identity, 1))
                    assert budget.calls == budget.max_calls == 2

    asyncio.run(exercise())


def test_workspace_budget_allows_exact_sqlite_cost_boundary(tmp_path, monkeypatch):
    """SQLite 中连续预留到预算的精确边界时，最后一个名额仍可用。"""
    from decimal import Decimal

    from app.core.config import get_config
    from app.models.model_catalog import ModelCatalog
    from app.models.workspace_thread import WorkspaceTurnBudget
    from app.services.workspace_budget import WorkspaceBudgetExceeded, initialize_workspace_budget, reserve_workspace_model

    monkeypatch.setattr(get_config(), "WORKSPACE_CHAT_MAX_RESERVED_COST", Decimal("0.0048"))
    monkeypatch.setattr(get_config(), "WORKSPACE_CHAT_BUDGET_CURRENCY", "USD")

    async def exercise():
        """预留三次 0.0016，第四次超过成本上限。"""
        async with environment(tmp_path) as (sessions, client, headers):
            _, thread_id = await create(client, headers)
            identity = (thread_id, 1)
            model = ModelCatalog(context_window=400, input_price=Decimal(1), output_price=Decimal(3), price_currency="USD")
            async with sessions.begin() as db:
                assert await initialize_workspace_budget(db, *identity, before_claim=True)
            for _ in range(3):
                async with sessions.begin() as db:
                    await reserve_workspace_model(db, identity, model)
            with pytest.raises(WorkspaceBudgetExceeded):
                async with sessions.begin() as db:
                    await reserve_workspace_model(db, identity, model)
            async with sessions() as db:
                budget = await db.get(WorkspaceTurnBudget, identity)
                assert (budget.calls, budget.reserved_tokens, budget.reserved_cost) == (3, 2400, Decimal("0.0048"))

    asyncio.run(exercise())


def test_workspace_summary_rejects_invented_amount_and_recalculates_matching_records():
    """来源编号无法为虚构金额背书，差额仅由匹配期间与口径的来源计算。"""
    from langchain_core.messages import AIMessage

    from app.services.workspace_coordination import summarize_workspace

    class Summary:
        """模拟带真实来源编号的虚构摘录。"""

        async def ainvoke(self, _messages):
            """提供超出原文的金额。"""
            return AIMessage(content='[{"source":1,"quote":"合计 500 元。"}]')

    sources = [
        {"name": "验收｜销售台账", "answer": "对账项 | 已收收入 | 2026-11 | CNY | 已入账 | 12480"},
        {"answer": "2026-11 已收收入（财务台账原值） | 已收收入 | 2026-11 | CNY | 已入账 | 12300"},
        {"answer": "对账项 | 已收收入 | 2026-10 | CNY | 已入账 | 50"},
    ]
    answer = asyncio.run(summarize_workspace(Summary(), "核对账务", sources, []))
    assert "差额 180" in answer and "待核实" in answer and "500" not in answer
    sources[1] = {
        "name": "验收｜财务台账",
        "answer": "\n".join([
            '{"metric":"已收收入","period":"2026-11","unit":"CNY","scope":"已入账","value":12480,"source":"销售台账"}',
            '{"metric":"已收收入","period":"2026-11","unit":"CNY","scope":"已入账","value":12300,"source":"财务台账"}',
        ]),
    }
    answer = asyncio.run(summarize_workspace(Summary(), "核对账务", sources, []))
    assert "差额 180" in answer and "待核实" in answer
    sources[1]["name"] = "验收｜未明确负责的台账"
    answer = asyncio.run(summarize_workspace(Summary(), "核对账务", sources, []))
    assert "差额 180" not in answer and "待核实" in answer
    sources[1]["name"] = "验收｜财务台账"
    sources[2]["agent_id"] = 2
    sources.append({"agent_id": 1, "kind": "evidence", "answer": "对账项 | 已收收入 | 2026-10 | CNY | 已入账 | 50"})
    answer = asyncio.run(summarize_workspace(Summary(), "核对账务", sources, []))
    assert "差额 180" in answer and "差额 0" not in answer


def task(thread_id: str, version: int = 1) -> dict:
    """构造可重放的指定成员发言。"""
    body = request_body(text="生成本月销售报表")
    body["threadId"] = thread_id
    body["forwardedProps"] = {
        "agent_id": 1,
        "expected_thread_version": version,
    }
    return body


async def create(client, headers):
    """幂等创建测试主对话并返回快照地址与 ID。"""
    identity = {
        "id": str(uuid4()),
    }
    base = "/api/v1/workspace/threads"
    assert (await client.post(base, headers=headers, json=identity)).status_code == 201
    assert (await client.post(base, headers=headers, json=identity)).status_code == 200
    return f"{base}/{identity['id']}", identity["id"]


def test_workspace_submit_and_recover(tmp_path, monkeypatch):
    """覆盖父子关联、幂等、旧会话隔离、正文回读和多个轮次。"""

    async def exercise():
        """在隔离 HTTP 服务中验证已提交的任务可恢复。"""
        async with environment(tmp_path) as (sessions, client, headers):
            complete_on_stream(monkeypatch, sessions)
            url, identity = await create(client, headers)
            body = task(identity)
            response = await client.post(url + "/ag-ui", headers=headers, json=body)
            assert response.status_code == 200, response.text
            assert "服务器回答" in response.text
            replay = await client.post(url + "/ag-ui", headers=headers, json=body)
            assert replay.headers["X-Y-Point-Run-ID"] == response.headers["X-Y-Point-Run-ID"]
            changed = deepcopy(body)
            changed["messages"][0]["content"] += "2"
            assert (await client.post(url + "/ag-ui", headers=headers, json=changed)).status_code == 409
            assert (await client.post(url + "/ag-ui", headers=headers, json=task(identity))).status_code == 409
            snapshot = (await client.get(url, headers=headers)).json()["data"]
            assert snapshot["version"] == 2 and snapshot["title"] == body["messages"][0]["content"]
            (turn,) = snapshot["turns"]
            assert turn["run_id"] == replay.headers["X-Y-Point-Run-ID"] and turn["state"] == RunState.COMPLETED
            agent_url = "/api/v1/agents/1"
            child = turn["session_id"]
            history = (await client.get(f"{agent_url}/ag-ui/threads/{child}", headers=headers)).json()["data"]
            assert history["messages"][-1]["content"] == "服务器回答"
            assert (await client.get(f"{agent_url}/sessions", headers=headers)).json()["data"]["total"] == 1
            direct = request_body(2)
            direct["threadId"] = child
            assert (await client.post(f"{agent_url}/ag-ui", headers=headers, json=direct)).status_code == 409
            second = task(identity, 2)
            assert (await client.post(url + "/ag-ui", headers=headers, json=second)).status_code == 200
            assert [t["turn"] for t in (await client.get(url, headers=headers)).json()["data"]["turns"]] == [1, 2]
            latest = (await client.get(url, headers=headers, params={"limit": 1})).json()["data"]
            assert [t["turn"] for t in latest["turns"]] == [2]
            assert latest["next_before"] == 2
            unchanged = (await client.get(url, headers=headers, params={"limit": 1, "cursor": latest["cursor"]})).json()["data"]
            assert unchanged == {"cursor": latest["cursor"], "unchanged": True}
            earlier = (await client.get(url, headers=headers, params={"limit": 1, "before_turn": 2})).json()["data"]
            assert [t["turn"] for t in earlier["turns"]] == [1] and earlier["next_before"] is None
            async with sessions() as db:
                assert await db.scalar(select(func.count()).select_from(AgentRun)) == 2

    asyncio.run(exercise())


def test_workspace_concurrent_claim_and_revocation(tmp_path, monkeypatch):
    """同一版本竞争仅产生一个 Run，撤权后历史与候选同时过滤。"""

    async def exercise():
        """以两个用户验证共享、竞争、回滚和隔离。"""
        async with environment(tmp_path) as (sessions, client, headers):
            complete_on_stream(monkeypatch, sessions)
            async with sessions.begin() as db:
                (await db.get(AgentConfig, 1)).owner_id = 2
                db.add(AgentShare(agent_id=1, user_id=1))
            url, identity = await create(client, headers)
            malformed = task(identity)
            malformed["forwardedProps"]["invalid"] = 1
            assert (await client.post(url + "/ag-ui", headers=headers, json=malformed)).status_code == 409
            assert [item["id"] for item in (await client.get("/api/v1/workspace/agents", headers=headers)).json()["data"]] == [1]
            races = await asyncio.gather(*(client.post(url + "/ag-ui", headers=headers, json=task(identity)) for _ in range(2)))
            assert sorted(item.status_code for item in races) == [200, 409]
            other = await client.post(
                "/api/v1/auth/login",
                json={
                    "identifier": "ag-ui-other",
                    "password": "StrongPassword123",
                },
            )
            foreign = {
                "Authorization": f"Bearer {other.json()['data']['access_token']}",
            }
            assert (await client.get(url, headers=foreign)).status_code == 404
            async with sessions.begin() as db:
                assert await db.scalar(select(func.count()).select_from(AgentSession).where(AgentSession.workspace_thread_id == identity)) == 1
                await db.delete(await db.scalar(select(AgentShare).where(AgentShare.user_id == 1)))
            assert (await client.get(url, headers=headers)).json()["data"]["turns"] == []
            assert (await client.get("/api/v1/workspace/agents", headers=headers)).json()["data"] == []
            assert (await client.post(url + "/ag-ui", headers=headers, json=task(identity, 2))).status_code == 404

    asyncio.run(exercise())


def test_workspace_sales_spreadsheet_tool(tmp_path, monkeypatch):
    """通过真实执行图、Worker 工具和检查点生成可下载的销售月报。"""
    from io import BytesIO

    from langchain_core.messages import AIMessage
    from openpyxl import load_workbook

    from app.api.v1 import ag_ui
    from app.core.config import get_config
    from app.services.run_executor import execute_text_run
    from app.services.worker_tools import make_worker_tool_resolver
    from tests.test_knowledge import KnowledgeModel

    monkeypatch.setattr(get_config(), "ARTIFACT_STORAGE_DIR", str(tmp_path / "files"))

    async def exercise():
        """只替换供应商回复，其余走工作区正式 API 和文件存储。"""
        async with environment(tmp_path) as (sessions, client, headers):
            original_stream = ag_ui.build_run_stream
            sheet = {
                "name": "本月",
                "rows": [["部门", "销售额"], ["A销售部门", 1200]],
            }
            call = {
                "name": "create_spreadsheet_artifact",
                "args": {
                    "filename": "销售月报.xlsx",
                    "sheets": [sheet],
                },
                "id": str(uuid4()),
            }
            model = KnowledgeModel(responses=[AIMessage(content="", tool_calls=[call]), AIMessage(content="月报已完成")])

            async def stream(run_id, request, actor, db, **kwargs):
                """由生产执行器消费工作区生成的 Run，再连接真实公开事件流。"""
                run = await execute_text_run(sessions, run_id, model, tmp_path / "checkpoint.db", resolve_tools=make_worker_tool_resolver(sessions))
                assert run.state == RunState.COMPLETED, run.failure_code
                await db.rollback()
                await db.refresh(actor)
                return await original_stream(run_id, request, actor, db, **kwargs)

            monkeypatch.setattr(ag_ui, "build_run_stream", stream)
            url, identity = await create(client, headers)
            response = await client.post(url + "/ag-ui", headers=headers, json=task(identity))
            assert response.status_code == 200 and "create_spreadsheet_artifact" in response.text
            turn = (await client.get(url, headers=headers)).json()["data"]["turns"][0]
            history = (await client.get(f"/api/v1/agents/1/ag-ui/threads/{turn['session_id']}", headers=headers)).json()["data"]
            files = [file for item in history["messageDetails"].values() for file in item["artifacts"]]
            assert [file["filename"] for file in files] == ["销售月报.xlsx"]
            artifact_id = files[0]["artifact_id"]
            download = await client.get(f"/api/v1/artifacts/{artifact_id}/download", headers=headers)
            assert download.status_code == 200
            assert list(load_workbook(BytesIO(download.content), read_only=True).active.values) == [("部门", "销售额"), ("A销售部门", 1200)]

    asyncio.run(exercise())


def test_workspace_busy_cancel_and_duplicate_submit(tmp_path, monkeypatch):
    """并发重复提交复用同一在途任务，取消后可在原主对话继续。"""
    from fastapi.responses import StreamingResponse

    from app.api.v1 import ag_ui

    async def pending_stream(*args, **kwargs):
        """结束测试客户端的观察连接，让已提交的正式 Run 保持排队。"""
        return StreamingResponse(iter(()), media_type="text/event-stream")

    monkeypatch.setattr(ag_ui, "build_run_stream", pending_stream)

    async def exercise():
        """验证断线不取消任务以及主对话的忙碌边界。"""
        async with environment(tmp_path) as (_, client, headers):
            url, identity = await create(client, headers)
            original = task(identity)
            first, second = await asyncio.gather(*(client.post(url + "/ag-ui", headers=headers, json=original) for _ in range(2)))
            assert first.status_code == second.status_code == 200, (first.text, second.text)
            run_id = first.headers["X-Y-Point-Run-ID"]
            assert second.headers["X-Y-Point-Run-ID"] == run_id
            snapshot = (await client.get(url, headers=headers)).json()["data"]
            assert len(snapshot["turns"]) == 1 and snapshot["turns"][0]["state"] == RunState.QUEUED
            rejected = await client.post(url + "/ag-ui", headers=headers, json=task(identity, 2))
            assert rejected.status_code == 409
            assert (await client.post(f"/api/v1/runs/{run_id}/cancel", headers=headers)).status_code == 200
            assert (await client.post(url + "/ag-ui", headers=headers, json=task(identity, 2))).status_code == 200

    asyncio.run(exercise())


def test_semantic_dispatch_single_multiple_and_clarification(tmp_path, monkeypatch):
    """以受控路由模型验证无成员 ID 的发送、澄清、批量落库、撤权与重试。"""
    import json

    from langchain_core.messages import AIMessage

    from app.models.workspace_thread import WorkspaceThread
    from app.services import workspace_routing

    class Router:
        """采集模型实际收到的候选及模式，回复预定分工。"""

        async def ainvoke(self, messages):
            """只接受已授权成员资料，模拟语义模型返回。"""
            payload = json.loads(messages[-1].content)
            assert {item["id"] for item in payload["candidates"]} == {1, 2}
            assert all("system_prompt" not in item for item in payload["candidates"])
            if payload["request"] == "帮财务统计一下":
                return AIMessage(content='{"assignments":[],"question":"请说明你要统计的业务指标。","clarify_agent_id":1}')
            assigned = [dict(agent_id=1, task="计算分地区收入")]
            if payload["mode"] == "多方协作":
                assigned.append(dict(agent_id=2, task="计算退款后的净额"))
            return AIMessage(content=json.dumps(dict(assignments=assigned, question="")))

    monkeypatch.setattr(workspace_routing, "build_chat_model", lambda *args, **kwargs: Router())

    async def exercise():
        """通过 HTTP 入口验证一条消息可以按模式选择一位或多位成员。"""
        async with environment(tmp_path) as (sessions, client, headers):
            async with sessions.begin() as db:
                db.add(AgentConfig(id=2, owner_id=1, name="财务", default_model_id=1))
                db.add(AgentConfig(id=3, owner_id=2, name="其他用户私有成员", default_model_id=1))
            for mode, count in (("auto", 1), ("collaborate", 2)):
                url, identity = await create(client, headers)
                body = dict(mode=mode, expected_version=1, request_id=str(uuid4()), message="分地区统计收入并核算退款后的净额")
                clarification = await client.post(url + "/dispatch", headers=headers, json=dict(body, message="帮财务统计一下"))
                assert clarification.json()["data"]["question"]
                assert (await client.get(url, headers=headers)).json()["data"]["turns"] == []
                result = await client.post(url + "/dispatch", headers=headers, json=body)
                assert result.status_code == 201, result.text
                assert (await client.post(url + "/dispatch", headers=headers, json=body)).status_code == 200
                assert (await client.post(url + "/dispatch", headers=headers, json=dict(body, message="替换消息"))).status_code == 409
                turns = (await client.get(url, headers=headers)).json()["data"]["turns"]
                assert len(turns) == count and {t["turn"] for t in turns} == {1}
                assert {t["mode"] for t in turns} == {mode} and {t["message"] for t in turns} == {body["message"]}
                assert len({t["run_id"] for t in turns}) == count
                async with sessions() as db:
                    assert (await db.get(WorkspaceThread, identity)).version == 2

    asyncio.run(exercise())


def test_semantic_dispatch_rolls_back_partial_batch(tmp_path, monkeypatch):
    """第二个成员在派发前失去授权时，首个子任务也不可见或执行。"""
    from app.api.v1 import workspace_chat
    from app.services.workspace_routing import Assignment, Decision
    from app.models.workspace_thread import WorkspaceDispatch, WorkspaceThread

    async def exercise():
        """在独立事务撤销第二个成员，验证整轮回滚后可以重试。"""
        async with environment(tmp_path) as (sessions, client, headers):
            async with sessions.begin() as db:
                db.add(AgentConfig(id=2, owner_id=2, name="复核", default_model_id=1))
                db.add(AgentShare(agent_id=2, user_id=1))

            async def choose(db, mode, message, candidates, recent, **kwargs):
                """模拟路由推理期间发生共享撤销。"""
                assert {item["id"] for item in candidates} == {1, 2}
                async with sessions.begin() as other:
                    await other.delete(await other.scalar(select(AgentShare).where(AgentShare.agent_id == 2)))
                return Decision(assignments=[Assignment(agent_id=1, task="统计"), Assignment(agent_id=2, task="核对")], question="")

            monkeypatch.setattr(workspace_chat, "plan_workspace_tasks", choose)
            url, identity = await create(client, headers)
            body = dict(mode="collaborate", expected_version=1, request_id=str(uuid4()), message="分别统计和核对")
            result = await client.post(url + "/dispatch", headers=headers, json=body)
            assert result.status_code == 409
            async with sessions() as db:
                assert await db.scalar(select(func.count()).select_from(AgentRun)) == 0
                assert await db.scalar(select(func.count()).select_from(WorkspaceDispatch)) == 0
                assert (await db.get(WorkspaceThread, identity)).version == 1

    asyncio.run(exercise())


def test_router_large_catalog_and_unknown_candidates(tmp_path, monkeypatch):
    """验证远端页语义候选进入最终选择，伪造 ID 会阻止执行。"""
    import json

    import pytest
    from langchain_core.messages import AIMessage

    from app.core.custom_exception import CustomException
    from app.core.enums import WorkspaceMode
    from app.services import workspace_routing

    class Router:
        """模拟从大目录末页命中抽象名称的角色。"""

        invalid = False

        async def ainvoke(self, messages):
            """记录每个批次，只保留职责合适的成员。"""
            candidates = json.loads(messages[1].content)["candidates"]
            assert len(candidates) <= workspace_routing.BATCH_SIZE
            selected = [item["id"] for item in candidates if item["description"] == "负责核账"]
            if self.invalid:
                selected = [999]
            assignments = [dict(agent_id=i, task="核对到账") for i in selected]
            return AIMessage(content=json.dumps(dict(assignments=assignments, question="")))

    async def exercise():
        """在隔离目录中检查逐批筛选以及模型越界返回。"""
        async with environment(tmp_path) as (sessions, _, _), sessions() as db:
            router = Router()
            monkeypatch.setattr(workspace_routing, "build_chat_model", lambda *args, **kwargs: router)
            members = [dict(id=i, name=f"角色{i}", description="编写文案" if i < 100 else "负责核账") for i in range(1, 101)]
            result = await workspace_routing.plan_workspace_tasks(db, WorkspaceMode.AUTO, "帮我看下实收款对不对", members, [])
            assert [item.agent_id for item in result.assignments] == [100]
            router.invalid = True
            with pytest.raises(CustomException):
                await workspace_routing.plan_workspace_tasks(db, WorkspaceMode.AUTO, "核对到账", members[:1], [])

    asyncio.run(exercise())


def test_auto_chat_with_model_switch_history_and_file(tmp_path, monkeypatch):
    """未匹配和候选为空都能聊天，切换模型后保留上下文并生成真实文件。"""
    from io import BytesIO

    from langchain_core.messages import AIMessage
    from openpyxl import load_workbook

    from app.core.config import get_config
    from app.models.model_catalog import ModelCatalog
    from app.services import workspace_routing
    from app.services.run_executor import execute_text_run
    from app.services.worker_tools import make_worker_tool_resolver
    from tests.test_knowledge import KnowledgeModel

    class Router:
        """模拟之前将问候误判为业务澄清的模型返回。"""

        async def ainvoke(self, messages):
            """返回没有对应成员的通用澄清。"""
            assert "在吗？" in messages[-1].content
            return AIMessage(content='{"assignments":[],"question":"请说明需要办理的具体业务事项。"}')

    class FileModel(KnowledgeModel):
        """保留正常工具调用并核对实际模型收到的对话历史。"""

        def _generate(self, messages, *args, **kwargs):
            """核对切换模型后仍有首轮问题和回答。"""
            contents = [item.content for item in messages]
            assert "在吗？" in contents and "在的，随时可以聊天。" in contents
            return super()._generate(messages, *args, **kwargs)

    monkeypatch.setattr(workspace_routing, "build_chat_model", lambda *args, **kwargs: Router())
    monkeypatch.setattr(get_config(), "ARTIFACT_STORAGE_DIR", str(tmp_path / "files"))

    async def exercise():
        """通过工作区 HTTP 入口、执行图及下载接口验证两轮普通对话。"""
        async with environment(tmp_path) as (sessions, client, headers):
            url, identity = await create(client, headers)
            selected = (await client.get("/api/v1/workspace/models", headers=headers)).json()["data"]
            assert [item["id"] for item in selected] == [1]
            body = dict(mode="auto", expected_version=1, request_id=str(uuid4()), message="在吗？")
            response = await client.post(url + "/dispatch", headers=headers, json=body)
            assert response.status_code == 201, response.text
            assert (await client.post(url + "/dispatch", headers=headers, json=body)).status_code == 200
            chat = (await client.get(url, headers=headers)).json()["data"]
            (first,) = chat["turns"]
            assert first["agent_id"] is None and first["model_id"] == 1
            assert (await client.delete(url, headers=headers, params=dict(expected_version=2))).status_code == 409
            assert (await client.post(url + "/ag-ui", headers=headers, json=task(identity, 2))).status_code == 409
            tools = make_worker_tool_resolver(sessions)
            checkpoint = tmp_path / "checkpoint.db"
            model = KnowledgeModel(responses=[AIMessage(content="在的，随时可以聊天。")])
            run = await execute_text_run(sessions, first["run_id"], model, checkpoint, resolve_tools=tools)
            assert run.state == RunState.COMPLETED, run.failure_code
            async with sessions.begin() as db:
                (await db.get(AgentConfig, 1)).enabled = False
                db.add(
                    ModelCatalog(
                        id=2,
                        provider_id=1,
                        external_id="second",
                        display_name="第二个模型",
                        capabilities=["text", "tools"],
                        verified_capabilities=["text", "tools"],
                        context_window=8192,
                        creator_id=1,
                    ),
                )
            changed = await client.put(url, headers=headers, json=dict(expected_version=2, model_id=2))
            assert changed.status_code == 200, changed.text
            assert (await client.get(url, headers=headers)).json()["data"]["model_id"] == 2
            follow_up = dict(body, expected_version=3, request_id=str(uuid4()), message="把刚才的问答整理成可下载的 Excel 文件")
            submitted = await client.post(url + "/dispatch", headers=headers, json=follow_up)
            assert submitted.status_code == 201, submitted.text
            turns = (await client.get(url, headers=headers)).json()["data"]["turns"]
            assert [item["model_id"] for item in turns] == [1, 2]
            call = {
                "name": "create_spreadsheet_artifact",
                "id": str(uuid4()),
                "args": dict(filename="对话.xlsx", sheets=[dict(name="问答", rows=[["问题", "在吗？"], ["回答", "在的，随时可以聊天。"]])]),
            }
            file_model = FileModel(responses=[AIMessage(content="", tool_calls=[call]), AIMessage(content="已生成问答文件。")])
            run = await execute_text_run(sessions, turns[-1]["run_id"], file_model, checkpoint, resolve_tools=tools)
            assert run.state == RunState.COMPLETED, run.failure_code
            history = await client.get(f"/api/v1/runs/{run.id}/messages", headers=headers)
            files = history.json()["data"][-1]["artifacts"]
            assert [item["filename"] for item in files] == ["对话.xlsx"]
            download = await client.get(f"/api/v1/artifacts/{files[0]['artifact_id']}/download", headers=headers)
            assert download.status_code == 200
            assert list(load_workbook(BytesIO(download.content), read_only=True).active.values) == [
                ("问题", "在吗？"),
                ("回答", "在的，随时可以聊天。"),
            ]

    asyncio.run(exercise())


def test_workspace_conversation_lifecycle(tmp_path, monkeypatch):
    """会话管理受所有权和版本约束，归档可恢复，删除保留运行记录。"""

    async def exercise():
        """验证归档列表、两种发送入口、恢复、删除及已命名首轮。"""
        async with environment(tmp_path) as (sessions, client, headers):
            complete_on_stream(monkeypatch, sessions)
            url, identity = await create(client, headers)
            sign_in = await client.post("/api/v1/auth/login", json=dict(identifier="ag-ui-other", password="StrongPassword123"))
            foreign = {"Authorization": f"Bearer {sign_in.json()['data']['access_token']}"}
            assert (await client.put(url, headers=foreign, json=dict(expected_version=1, title="越权修改"))).status_code == 404
            assert (await client.delete(url, headers=foreign, params=dict(expected_version=1))).status_code == 404
            renamed = await client.put(url, headers=headers, json=dict(expected_version=1, title="  业务记录  "))
            assert renamed.status_code == 200 and renamed.json()["data"]["title"] == "业务记录"
            assert (await client.put(url, headers=headers, json=dict(expected_version=1, archived=True))).status_code == 409
            assert (await client.put(url, headers=headers, json=dict(expected_version=2, archived=True))).status_code == 200
            base = "/api/v1/workspace/threads"
            assert (await client.get(base, headers=headers)).json()["data"] == []
            assert (await client.get(base + "?archived=true", headers=headers)).json()["data"][0]["id"] == identity
            dispatch = dict(mode="auto", expected_version=3, request_id=str(uuid4()), message="在吗？")
            assert (await client.post(url + "/dispatch", headers=headers, json=dispatch)).status_code == 409
            assert (await client.post(url + "/ag-ui", headers=headers, json=task(identity, 3))).status_code == 409
            assert (await client.put(url, headers=headers, json=dict(expected_version=3, archived=False))).status_code == 200
            assert (await client.post(url + "/ag-ui", headers=headers, json=task(identity, 4))).status_code == 200
            snapshot = (await client.get(url, headers=headers)).json()["data"]
            assert snapshot["title"] == "业务记录"
            session_id = snapshot["turns"][0]["session_id"]
            run_id = snapshot["turns"][0]["run_id"]
            assert (await client.delete(url, headers=headers, params=dict(expected_version=4))).status_code == 409
            assert (await client.delete(url, headers=headers, params=dict(expected_version=5))).status_code == 200
            assert (await client.get(url, headers=headers)).status_code == 404
            assert (await client.get(base + "?archived=true", headers=headers)).json()["data"] == []
            assert (await client.get(f"/api/v1/agents/1/ag-ui/threads/{session_id}", headers=headers)).status_code == 404
            assert (await client.get(f"/api/v1/runs/{run_id}/messages", headers=headers)).status_code == 200

    asyncio.run(exercise())


def test_workspace_model_tool_read_requires_approval(tmp_path, monkeypatch):
    """普通对话默认启用的上传文件读取仍需单次审批，且审批必须属于当前主对话。"""
    from langchain_core.messages import AIMessage

    from app.core.config import get_config
    from app.services.run_executor import execute_text_run
    from app.services.worker_tools import make_worker_tool_resolver
    from tests.test_knowledge import KnowledgeModel

    monkeypatch.setattr(get_config(), "ARTIFACT_STORAGE_DIR", str(tmp_path / "files"))

    async def exercise():
        """上传文本、等待审批、拒绝错误会话提交并恢复运行。"""
        async with environment(tmp_path) as (sessions, client, headers):
            async with sessions.begin() as db:
                (await db.get(AgentConfig, 1)).enabled = False
            upload = await client.post("/api/v1/artifacts/uploads", headers=headers, files=[("files", ("note.txt", b"private note", "text/plain"))])
            assert upload.status_code == 201, upload.text
            artifact_id = upload.json()["data"][0]["id"]
            url, _ = await create(client, headers)
            other_url, _ = await create(client, headers)
            body = dict(mode="auto", expected_version=1, request_id=str(uuid4()), message="帮我读取 note.txt")
            assert (await client.post(url + "/dispatch", headers=headers, json=body)).status_code == 201
            (turn,) = (await client.get(url, headers=headers)).json()["data"]["turns"]
            run_id = turn["run_id"]
            call = {
                "name": "read_text_artifact",
                "args": dict(artifact_id=artifact_id),
                "id": str(uuid4()),
            }
            model = KnowledgeModel(responses=[AIMessage(content="", tool_calls=[call]), AIMessage(content="文件已读取")])
            checkpoint = tmp_path / "checkpoint.db"
            tools = make_worker_tool_resolver(sessions)
            run = await execute_text_run(sessions, run_id, model, checkpoint, resolve_tools=tools)
            assert run.state == RunState.WAITING_FOR_APPROVAL and run.tool_call_count == 0
            approval = (await client.get(f"/api/v1/runs/{run_id}/approval", headers=headers)).json()["data"]
            assert approval["actions"][0]["resource_id"] == artifact_id and "private note" not in str(approval)
            payload = dict(approval_id=approval["id"], decision="approve")
            suffix = f"/runs/{run_id}/approval"
            assert (await client.post(other_url + suffix, headers=headers, json=payload)).status_code == 404
            assert (await client.post(url + suffix, headers=headers, json=payload)).status_code == 200
            run = await execute_text_run(sessions, run_id, model, checkpoint, resolve_tools=tools, resume=True)
            assert run.state == RunState.COMPLETED and run.tool_call_count == 1

    asyncio.run(exercise())


def test_workspace_runs_dependent_roles_in_order(tmp_path, monkeypatch):
    """同一轮按需求、实现、测试依次运行，并把产出传给后续 Agent。"""
    import json

    import pytest
    from langchain_core.messages import AIMessage

    from app.services import workspace_routing
    from app.services.run_dispatcher import dispatch_next_run
    from app.services.run_manager import RunConflictError, claim_run
    from tests.test_knowledge import KnowledgeModel

    class Router:
        """模拟路由模型按业务职责返回有依赖的成员。"""

        async def ainvoke(self, messages):
            """返回按任务顺序排列的分工，成员编号与顺序不同。"""
            data = json.loads(messages[-1].content)
            assert {agent["id"] for agent in data["candidates"]} == {1, 2, 3}
            return AIMessage(
                content=json.dumps(dict(
                    execution="sequential",
                    assignments=[dict(agent_id=3, task="整理需求"), dict(agent_id=1, task="实现代码"), dict(agent_id=2, task="测试代码")],
                    question="",
                )),
            )

    class StageModel(KnowledgeModel):
        """检查本阶段收到的上下文并返回固定结果。"""

        required_text: list[str]

        def _generate(self, messages, *args, **kwargs):
            """验证上游原文实际进入模型请求。"""
            content = str([item.content for item in messages])
            assert all(text in content for text in self.required_text)
            return super()._generate(messages, *args, **kwargs)

    monkeypatch.setattr(workspace_routing, "build_chat_model", lambda *args, **kwargs: Router())

    async def exercise():
        """两种模式均经 HTTP 提交，并由正式 Worker 调度逐个执行。"""
        async with environment(tmp_path) as (sessions, client, headers):
            async with sessions.begin() as db:
                (await db.get(AgentConfig, 1)).name = "开发工程师"
                db.add_all([
                    AgentConfig(id=2, owner_id=1, name="测试工程师", default_model_id=1),
                    AgentConfig(id=3, owner_id=1, name="产品经理", default_model_id=1),
                ])
            for mode in ("auto", "collaborate"):
                url, _ = await create(client, headers)
                body = dict(mode=mode, expected_version=1, request_id=str(uuid4()), message="现在收到一个需求，需要开发一个登录功能。")
                response = await client.post(url + "/dispatch", headers=headers, json=body)
                assert response.status_code == 201, response.text
                assert (await client.post(url + "/dispatch", headers=headers, json=body)).status_code == 200
                snapshot = (await client.get(url, headers=headers)).json()["data"]
                assert [item["name"] for item in snapshot["turns"]] == ["产品经理", "开发工程师", "测试工程师"]
                assert [item["step"] for item in snapshot["turns"]] == [1, 2, 3]
                assert [item["waiting_for_predecessor"] for item in snapshot["turns"]] == [False, True, True]
                async with sessions.begin() as db:
                    with pytest.raises(RunConflictError, match="前置任务尚未完成"):
                        await claim_run(db, snapshot["turns"][-1]["run_id"])

                async def resolve_model(db, run, **kwargs):
                    """用包含唯一标记的文本验证交接方向和顺序。"""
                    results = {
                        3: ("验收要求：总额为 42", []),
                        1: ("实现代码：def total(): return 42", ["验收要求：总额为 42"]),
                        2: ("测试完成", ["验收要求：总额为 42", "def total(): return 42"]),
                    }
                    answer, required = results[run.agent_id]
                    return StageModel(responses=[AIMessage(content=answer)], required_text=required)

                for agent_id in (3, 1, 2):
                    run = await dispatch_next_run(sessions, tmp_path / "checkpoint.db", resolve_model=resolve_model)
                    assert run and (run.agent_id, run.state) == (agent_id, RunState.COMPLETED), run and run.failure_code
                assert await dispatch_next_run(sessions, tmp_path / "checkpoint.db", resolve_model=resolve_model) is None

            url, _ = await create(client, headers)
            cancelled = dict(body, request_id=str(uuid4()))
            assert (await client.post(url + "/dispatch", headers=headers, json=cancelled)).status_code == 201
            steps = (await client.get(url, headers=headers)).json()["data"]["turns"]
            assert (await client.post(f"/api/v1/runs/{steps[0]['run_id']}/cancel", headers=headers)).status_code == 200
            steps = (await client.get(url, headers=headers)).json()["data"]["turns"]
            assert all(step["state"] == RunState.CANCELLED for step in steps)
            assert all(step["failure_code"] == "workspace_dependency_failed" for step in steps[1:])
            assert await dispatch_next_run(sessions, tmp_path / "checkpoint.db", resolve_model=resolve_model) is None

    asyncio.run(exercise())


def test_worker_coordinates_independent_workspace_turns_concurrently(tmp_path, monkeypatch):
    """两轮汇总同时等待模型，第三轮在空出汇总槽位后继续。"""
    from app.cli import run_worker as worker_module
    from app.core.enums import WorkspaceCoordination
    from app.models.workspace_thread import WorkspaceDispatch, WorkspaceThread
    from app.services import workspace_coordination

    async def exercise():
        """用持久化轮次验证并发上限、补位及租约发布。"""
        async with environment(tmp_path) as (sessions, _client, _headers):
            turn_ids = ("summary-1", "summary-2", "summary-3")
            async with sessions.begin() as db:
                for turn_id in turn_ids:
                    db.add(WorkspaceThread(id=turn_id, owner_id=1, title=turn_id))
                    db.add(
                        WorkspaceDispatch(
                            thread_id=turn_id,
                            turn=1,
                            request_id=str(uuid4()),
                            fingerprint="0" * 64,
                            mode="collaborate",
                            message=turn_id,
                            coordination=WorkspaceCoordination.PENDING,
                        ),
                    )
            arrived = asyncio.Queue()
            release = {turn_id: asyncio.Event() for turn_id in turn_ids}

            async def summarize(_model, request, _sources, _missing):
                """在汇总调用边界暂停，并为每轮提供独立应答。"""
                arrived.put_nowait(request)
                await release[request].wait()
                return f"汇总 {request}"

            monkeypatch.setattr(workspace_coordination, "summarize_workspace", summarize)
            monkeypatch.setattr(worker_module, "AsyncSessionLocal", sessions)
            monkeypatch.setattr(worker_module.get_config(), "WORKER_WORKSPACE_COORDINATION_CONCURRENCY", 2)
            async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
                worker = tasks.create_task(worker_module.run_worker(tmp_path / "checkpoint.db", idle_seconds=0.05, artifact_path=tmp_path / "artifacts"))
                first, second, third = turn_ids
                assert {await arrived.get(), await arrived.get()} == {first, second}
                async with sessions() as db:
                    assert (await db.get(WorkspaceDispatch, (third, 1))).lease_token is None
                release[second].set()
                assert await arrived.get() == third
                async with sessions() as db:
                    assert (await db.get(WorkspaceDispatch, (first, 1))).lease_token is not None
                    assert (await db.get(WorkspaceDispatch, (second, 1))).coordination == WorkspaceCoordination.COMPLETED
                release[first].set()
                release[third].set()
                while True:
                    async with sessions() as db:
                        turns = (await db.scalars(select(WorkspaceDispatch).where(WorkspaceDispatch.thread_id.in_(turn_ids)))).all()
                        if all(turn.coordination == WorkspaceCoordination.COMPLETED for turn in turns):
                            for turn in turns:
                                assert turn.lease_token is None and turn.summary["answer"] == f"汇总 {turn.thread_id}"
                            break
                    await asyncio.sleep(0.05)
                assert arrived.empty()
                worker.cancel()

    asyncio.run(exercise())


def test_workspace_evidence_and_review_are_durable(tmp_path, monkeypatch):
    """用正式 Worker 工具验证补证、复核、租约竞争及结果汇总。"""
    from langchain_core.messages import AIMessage

    from app.services import workspace_coordination, workspace_routing
    from app.services.run_dispatcher import dispatch_next_run
    from app.services.worker_tools import make_worker_tool_resolver
    from tests.test_knowledge import KnowledgeModel

    async def plan(*args, **kwargs):
        """安排销售与财务，两方先独立交付。"""
        return workspace_routing.Decision(
            assignments=[workspace_routing.Assignment(agent_id=1, task="查销售额"), workspace_routing.Assignment(agent_id=2, task="对账")],
            question="",
            allow_followup=True,
        )

    class Summary:
        """返回带来源的汇总结果。"""

        async def ainvoke(self, messages):
            """确认补证和复核的实际交付进入汇总。"""
            assert "凭据 R17" in messages[-1].content and "差额核实为 20" in messages[-1].content
            return AIMessage(content='[{"source":4,"quote":"差额核实为 20。"}]')

    monkeypatch.setattr("app.api.v1.workspace_chat.plan_workspace_tasks", plan)
    monkeypatch.setattr(workspace_coordination, "build_chat_model", lambda *args, **kwargs: Summary())

    async def exercise():
        """验证重放只保留一对追加任务且整轮有序完成。"""
        async with environment(tmp_path) as (sessions, client, headers):
            async with sessions.begin() as db:
                (await db.get(AgentConfig, 1)).name = "销售"
                db.add(AgentConfig(id=2, owner_id=1, name="财务", default_model_id=1))
            url, _ = await create(client, headers)
            body = dict(mode="collaborate", expected_version=1, request_id=str(uuid4()), message="查明差额原因，需要时补证并复核")
            assert (await client.post(url + "/dispatch", headers=headers, json=body)).status_code == 201
            tool_call = dict(
                name="request_workspace_evidence",
                args=dict(target_agent_id=1, question="请提供退款入账日期和凭据。"),
                id="refund-evidence",
            )
            async def resolve(db, run, **kwargs):
                """为每个正式运行提供受控的供应商应答。"""
                if run.workspace_predecessor_id:
                    return KnowledgeModel(responses=[AIMessage(content="差额核实为 20。")])
                if run.workspace_step:
                    return KnowledgeModel(responses=[AIMessage(content="凭据 R17，退款于本月入账，退款额 20。")])
                if run.agent_id == 2:
                    return KnowledgeModel(responses=[AIMessage(content="", tool_calls=[tool_call]), AIMessage(content="初查差额为 20，等待退款凭证。")])
                return KnowledgeModel(responses=[AIMessage(content="初查销售额为 100。")])

            async def run_next():
                """由正常队列领取并执行一个工作区成员。"""
                run = await dispatch_next_run(sessions, tmp_path / "checkpoint.db", resolve_model=resolve, resolve_tools=make_worker_tool_resolver(sessions))
                assert run and run.state == RunState.COMPLETED, run and run.failure_code
                return run

            first, second = await run_next(), await run_next()
            pending = (await client.get(url, headers=headers)).json()["data"]["coordination"]["1"]
            requester = first if first.agent_id == 2 else second
            assert pending["followup"]["requester_run_id"] == requester.id
            assert pending["followup"]["state"] == "requested"
            assert (await client.post(url + "/dispatch", headers=headers, json=dict(body, expected_version=2, request_id=str(uuid4())))).status_code == 409
            results = await asyncio.gather(*(workspace_coordination.coordinate_workspace_turn(sessions) for _ in range(2)))
            assert results.count(True) == 1
            working = (await client.get(url, headers=headers)).json()["data"]
            assert len(working["turns"]) == 4
            assert working["turns"][-1]["waiting_for_predecessor"] is True
            evidence, review = await run_next(), await run_next()
            assert set(evidence.workspace_source_ids) == {first.id, second.id}
            assert review.workspace_predecessor_id == evidence.id
            results = await asyncio.gather(*(workspace_coordination.coordinate_workspace_turn(sessions) for _ in range(2)))
            assert results.count(True) == 1
            finished = (await client.get(url, headers=headers)).json()["data"]
            assert finished["coordination"]["1"]["state"] == "completed"
            assert "差额核实为 20" in finished["coordination"]["1"]["summary"]["answer"]
            assert {item["run_id"] for item in finished["coordination"]["1"]["summary"]["sources"]} == {first.id, second.id, evidence.id, review.id}

    asyncio.run(exercise())


def test_workspace_history_sources_redact_after_revocation(tmp_path, monkeypatch):
    """后续轮次读取历史答复，撤权时同时隐藏汇总、衍生答复和公开流。"""
    from langchain_core.messages import AIMessage

    from app.services import workspace_coordination, workspace_routing
    from app.services.run_executor import execute_text_run
    from tests.test_knowledge import KnowledgeModel

    async def plan(db, mode, message, candidates, recent, **kwargs):
        """仅在比较任务中引用此前已完成的销售结果。"""
        if not recent:
            return workspace_routing.Decision(assignments=[workspace_routing.Assignment(agent_id=1, task="取销售额")], question="")
        assert recent[0]["answer"] == "销售额 STABLE-713"
        return workspace_routing.Decision(
            assignments=[workspace_routing.Assignment(agent_id=2, task="比较财务与销售口径")],
            source_run_ids=[recent[0]["run_id"]],
            question="",
        )

    class Derived(KnowledgeModel):
        """确认已授权的历史原答进入后续运行。"""

        def _generate(self, messages, *args, **kwargs):
            """检查真实模型请求前的交接文本。"""
            assert "STABLE-713" in str([message.content for message in messages])
            return super()._generate(messages, *args, **kwargs)

    monkeypatch.setattr("app.api.v1.workspace_chat.plan_workspace_tasks", plan)
    monkeypatch.setattr(workspace_coordination, "build_chat_model", lambda *args, **kwargs: None)

    async def exercise():
        """执行两轮，验证当前和撤权后的主对话及直连运行接口。"""
        async with environment(tmp_path) as (sessions, client, headers):
            async with sessions.begin() as db:
                (await db.get(AgentConfig, 1)).owner_id = 2
                db.add(AgentShare(agent_id=1, user_id=1))
                db.add(AgentConfig(id=2, owner_id=1, name="财务", default_model_id=1))
            url, _ = await create(client, headers)
            body = dict(mode="auto", expected_version=1, request_id=str(uuid4()), message="获取销售额")
            assert (await client.post(url + "/dispatch", headers=headers, json=body)).status_code == 201
            initial = (await client.get(url, headers=headers)).json()["data"]["turns"][0]
            checkpoint = tmp_path / "checkpoint.db"
            model = KnowledgeModel(responses=[AIMessage(content="销售额 STABLE-713")])
            assert (await execute_text_run(sessions, initial["run_id"], model, checkpoint)).state == RunState.COMPLETED
            compare = dict(body, expected_version=2, request_id=str(uuid4()), message="和上次的数比较")
            assert (await client.post(url + "/dispatch", headers=headers, json=compare)).status_code == 201
            current = (await client.get(url, headers=headers)).json()["data"]["turns"][-1]
            model = Derived(responses=[AIMessage(content="比较结果 STABLE-713")])
            assert (await execute_text_run(sessions, current["run_id"], model, checkpoint)).state == RunState.COMPLETED
            assert await workspace_coordination.coordinate_workspace_turn(sessions)
            details = (await client.get(url, headers=headers)).json()["data"]["coordination"]["2"]["summary"]
            assert {item["run_id"] for item in details["sources"]} == {initial["run_id"], current["run_id"]}
            page = (await client.get(url, headers=headers, params={"limit": 1})).json()["data"]
            assert page["coordination"]["2"]["summary"] == details
            async with sessions.begin() as db:
                await db.delete(await db.scalar(select(AgentShare).where(AgentShare.agent_id == 1)))
            updated = (await client.get(url, headers=headers)).json()["data"]
            assert updated["turns"] == []
            assert updated["coordination"]["2"]["summary"]["sources"] == []
            redacted = (await client.get(url, headers=headers, params={"limit": 1, "cursor": page["cursor"]})).json()["data"]
            assert redacted["version"] == page["version"] and redacted["cursor"] != page["cursor"]
            assert redacted["coordination"]["2"]["summary"]["sources"] == []
            assert (await client.get(f"/api/v1/runs/{current['run_id']}", headers=headers)).status_code == 404
            assert (await client.get(f"/api/v1/agents/2/ag-ui/threads/{current['session_id']}", headers=headers)).status_code == 404

    asyncio.run(exercise())


def test_workspace_scoped_consultation_slots_and_round_cancel(tmp_path, monkeypatch):
    """限定同题征询范围，最多领取两个任务，并整轮终止所有后续处理。"""
    from app.services.run_manager import acknowledge_cancel, claim_run
    from app.services.run_dispatcher import dispatch_next_run
    from app.services.workspace_coordination import coordinate_workspace_turn

    async def invalid_router(*args, **kwargs):
        """同题征询直接使用参与者范围。"""
        raise AssertionError("同题征询不需要语义分流")

    monkeypatch.setattr("app.api.v1.workspace_chat.plan_workspace_tasks", invalid_router)

    async def exercise():
        """通过 HTTP 提交并用两个事务占用运行名额。"""
        async with environment(tmp_path) as (sessions, client, headers):
            async with sessions.begin() as db:
                db.add_all([AgentConfig(id=i, owner_id=1, name=f"成员 {i}", default_model_id=1) for i in range(2, 5)])
            url, _ = await create(client, headers)
            body = dict(
                mode="collaborate",
                expected_version=1,
                request_id=str(uuid4()),
                message="评估同一个方案",
                member_ids=[1, 2, 3],
                consult_all=True,
            )
            assert (await client.post(url + "/dispatch", headers=headers, json=body)).status_code == 201
            tasks = (await client.get(url, headers=headers)).json()["data"]["turns"]
            assert {item["agent_id"] for item in tasks} == {1, 2, 3}

            async def claim_one(run_id):
                """模拟不同执行器同时领取本轮成员。"""
                async with sessions.begin() as db:
                    return await claim_run(db, run_id)

            first, second = await asyncio.gather(*(claim_one(item["run_id"]) for item in tasks[:2]))
            assert await dispatch_next_run(sessions, tmp_path / "checkpoint.db") is None
            assert (await client.post(url + "/turns/1/cancel", headers=headers)).status_code == 200
            async with sessions.begin() as db:
                for run in (first, second):
                    await acknowledge_cancel(db, run.id, run.lease_token)
            assert not await coordinate_workspace_turn(sessions)
            snapshot = (await client.get(url, headers=headers)).json()["data"]
            assert snapshot["coordination"]["1"]["state"] == "cancelled"
            assert all(item["state"] == RunState.CANCELLED for item in snapshot["turns"])

    asyncio.run(exercise())


def test_workspace_continue_reuses_completed_steps(tmp_path, monkeypatch):
    """停止后输入继续，保留已交付的阶段并恢复剩余任务。"""
    from app.services.workspace_routing import Decision

    async def plan(db, mode, message, members, recent, **kwargs):
        """只接受原始需求，确保继续命令不进入语义路由。"""
        assert message == "现在收到一个需求，需要开发一个登录功能。"
        return Decision.model_validate(dict(
            execution="sequential",
            question="",
            assignments=[dict(agent_id=1, task="整理需求"), dict(agent_id=2, task="实现登录"), dict(agent_id=3, task="验证登录")],
        ))

    monkeypatch.setattr("app.api.v1.workspace_chat.plan_workspace_tasks", plan)

    async def exercise():
        """模拟第一阶段完成后停止，验证续跑轮次与原始交付关系。"""
        from langchain_core.messages import AIMessage

        from app.services.run_dispatcher import dispatch_next_run
        from app.services.workspace_coordination import coordinate_workspace_turn
        from tests.test_knowledge import KnowledgeModel

        class StepModel(KnowledgeModel):
            """检查续跑任务实际收到已完成阶段的交付。"""

            required_text: list[str]

            def _generate(self, messages, *args, **kwargs):
                """校验运行时模型正文中的交付内容。"""
                assert all(text in str([item.content for item in messages]) for text in self.required_text)
                return super()._generate(messages, *args, **kwargs)

        async def resolve_model(db, run, **kwargs):
            """根据运行角色交付需求、代码或测试结果。"""
            answer, required = {
                1: ("登录验收标准", []),
                2: ("登录实现代码", ["登录验收标准"]),
                3: ("登录验证结果", ["登录验收标准", "登录实现代码"]),
            }[run.agent_id]
            return StepModel(responses=[AIMessage(content=answer)], required_text=required)

        async with environment(tmp_path) as (sessions, client, headers):
            async with sessions.begin() as db:
                db.add_all([
                    AgentConfig(id=2, owner_id=1, name="开发工程师", default_model_id=1),
                    AgentConfig(id=3, owner_id=1, name="测试工程师", default_model_id=1),
                ])
            url, _ = await create(client, headers)
            body = dict(mode="auto", expected_version=1, request_id=str(uuid4()), message="现在收到一个需求，需要开发一个登录功能。")
            assert (await client.post(url + "/dispatch", headers=headers, json=body)).status_code == 201
            snapshot = (await client.get(url, headers=headers)).json()["data"]
            first, second, _ = snapshot["turns"]
            product = await dispatch_next_run(sessions, tmp_path / "checkpoint.db", resolve_model=resolve_model)
            assert product.id == first["run_id"] and product.state == RunState.COMPLETED
            ongoing = await client.post(url + "/dispatch", headers=headers, json=dict(body, expected_version=2, request_id=str(uuid4()), message="继续"))
            assert ongoing.status_code == 200 and ongoing.json()["data"]["focus_turn"] == 1
            assert (await client.post(url + "/turns/1/cancel", headers=headers)).status_code == 200
            repeat = dict(body, expected_version=2, request_id=str(uuid4()), message="继续")
            resumed = await client.post(url + "/dispatch", headers=headers, json=repeat)
            assert resumed.status_code == 201, resumed.text
            assert (await client.post(url + "/dispatch", headers=headers, json=repeat)).json()["data"]["turn"] == 2
            latest = (await client.get(url, headers=headers)).json()["data"]
            assert latest["resumed_from"] == {"2": 1}
            assert latest["continuable_turns"] == []
            development, verification = [item for item in latest["turns"] if item["turn"] == 2]
            assert (development["agent_id"], verification["agent_id"]) == (2, 3)
            assert development["run_id"] != second["run_id"] and verification["waiting_for_predecessor"]
            for step in (development, verification):
                run = await dispatch_next_run(sessions, tmp_path / "checkpoint.db", resolve_model=resolve_model)
                assert run.id == step["run_id"] and run.state == RunState.COMPLETED
            monkeypatch.setattr("app.services.workspace_coordination.build_chat_model", lambda *args, **kwargs: None)
            assert await coordinate_workspace_turn(sessions)
            completed = (await client.get(url, headers=headers)).json()["data"]
            summary = completed["coordination"]["2"]["summary"]
            assert [source["run_id"] for source in summary["sources"]] == [first["run_id"], development["run_id"], verification["run_id"]]

    asyncio.run(exercise())


def test_workspace_continue_asks_for_target_and_checks_unknown_writes(tmp_path, monkeypatch):
    """多轮未完成时待用户指定，外部结果未知时禁止重放。"""
    from app.core.enums import RunCallFailure, RunEventType
    from app.models.agent_run_event import AgentRunEvent
    from app.services.workspace_routing import Assignment, Decision

    async def plan(db, mode, message, members, recent, **kwargs):
        """每条原始任务派给同一个可用成员。"""
        return Decision(assignments=[Assignment(agent_id=1, task=message)], question="")

    monkeypatch.setattr("app.api.v1.workspace_chat.plan_workspace_tasks", plan)

    async def exercise():
        """通过真实接口覆盖无上下文、多个候选和外部操作结果未知。"""
        async with environment(tmp_path) as (sessions, client, headers):
            url, _ = await create(client, headers)
            body = dict(mode="auto", message="继续", expected_version=1, request_id=str(uuid4()))
            empty = await client.post(url + "/dispatch", headers=headers, json=body)
            assert "没有可继续" in empty.json()["data"]["question"]
            for version, task in enumerate(("核算收入", "核算退款"), start=1):
                original = dict(body, expected_version=version, message=task, request_id=str(uuid4()))
                assert (await client.post(url + "/dispatch", headers=headers, json=original)).status_code == 201
                assert (await client.post(f"{url}/turns/{version}/cancel", headers=headers)).status_code == 200
            prompt = dict(body, expected_version=3, request_id=str(uuid4()))
            ambiguous = await client.post(url + "/dispatch", headers=headers, json=prompt)
            assert ambiguous.json()["data"]["continuation_options"] == [2, 1]
            snapshot = (await client.get(url, headers=headers)).json()["data"]
            async with sessions.begin() as db:
                run = await db.get(AgentRun, snapshot["turns"][0]["run_id"])
                db.add(AgentRunEvent(
                    run_id=run.id,
                    sequence=run.event_seq + 1,
                    event_type=RunEventType.TOOL_FAILED,
                    state=RunState.CANCELLED,
                    failure_code=RunCallFailure.RESULT_UNKNOWN,
                ))
            blocked = await client.post(url + "/dispatch", headers=headers, json=dict(prompt, resume_turn=1))
            assert blocked.status_code == 409 and "核对实际结果" in blocked.text
            selected = await client.post(url + "/dispatch", headers=headers, json=dict(prompt, resume_turn=2))
            assert selected.status_code == 201
            snapshot = (await client.get(url, headers=headers)).json()["data"]
            assert snapshot["resumed_from"] == {"3": 2} and snapshot["continuable_turns"] == [1]

    asyncio.run(exercise())


def test_workspace_agent_catalog_is_authorized_and_needs_no_run(tmp_path, monkeypatch):
    """主对话直接查询本人及获共享的 Agent，并随权限变化刷新历史目录。"""

    async def unexpected_plan(*args, **kwargs):
        """目录查询直接使用业务数据。"""
        raise AssertionError("目录查询依赖了路由模型")

    monkeypatch.setattr("app.api.v1.workspace_chat.plan_workspace_tasks", unexpected_plan)

    async def exercise():
        """目录包含停用成员，过滤未共享和已删除成员。"""
        async with environment(tmp_path) as (sessions, client, headers):
            async with sessions.begin() as db:
                db.add_all([
                    AgentConfig(id=2, owner_id=1, name="已停用", enabled=False, default_model_id=1),
                    AgentConfig(id=3, owner_id=2, name="其他人私有", default_model_id=1),
                    AgentConfig(id=4, owner_id=2, name="获共享", default_model_id=1),
                    AgentConfig(id=5, owner_id=1, name="已删除", is_deleted=1, default_model_id=1),
                    AgentShare(agent_id=4, user_id=1),
                ])
            url, _ = await create(client, headers)
            body = dict(mode="auto", message="有什么Agent", expected_version=1, request_id=str(uuid4()))
            result = await client.post(url + "/dispatch", headers=headers, json=body)
            assert result.status_code == 201, result.text
            assert (await client.post(url + "/dispatch", headers=headers, json=body)).json()["data"]["turn"] == 1
            snapshot = (await client.get(url, headers=headers)).json()["data"]
            assert snapshot["turns"] == []
            agents = {agent["id"]: agent for agent in snapshot["coordination"]["1"]["catalog"]}
            assert set(agents) == {1, 2, 4} and not agents[2]["enabled"]
            async with sessions.begin() as db:
                share = await db.scalar(select(AgentShare).where(AgentShare.agent_id == 4))
                await db.delete(share)
            snapshot = (await client.get(url, headers=headers)).json()["data"]
            assert {agent["id"] for agent in snapshot["coordination"]["1"]["catalog"]} == {1, 2}

    asyncio.run(exercise())


def test_workspace_semantic_dispatch_accepts_more_than_three_assignments(tmp_path, monkeypatch):
    """语义路由可为同一轮派发超过三个授权成员。"""
    import json

    from langchain_core.messages import AIMessage
    from app.services import workspace_routing

    class Router:
        """为四个独立业务职责选择不同成员。"""

        async def ainvoke(self, messages):
            """附上各成员的任务分工。"""
            content = messages[-1].content
            if not content.startswith("{"):
                return AIMessage(content=json.dumps(dict(
                    execution="parallel",
                    phases=[dict(task="分别核对各自分管业务", multiple=True)],
                )))
            request = json.loads(content)
            assert len(request["candidates"]) <= workspace_routing.BATCH_SIZE
            return AIMessage(content=json.dumps(dict(
                assignments=[dict(agent_id=item["id"], task=item["name"], phase=1) for item in request["candidates"]],
                question="",
            )))

    monkeypatch.setattr(workspace_routing, "build_chat_model", lambda *args, **kwargs: Router())

    async def exercise():
        """通过工作区接口检查单批和跨批分工全部提交。"""
        async with environment(tmp_path) as (sessions, client, headers):
            previous = 1
            for count in (4, workspace_routing.BATCH_SIZE + 3):
                async with sessions.begin() as db:
                    db.add_all([AgentConfig(id=i, owner_id=1, name=f"业务{i}", default_model_id=1) for i in range(previous + 1, count + 1)])
                url, _ = await create(client, headers)
                body = dict(mode="auto", message=f"让 {count} 位业务成员分别核对各自分管业务", expected_version=1, request_id=str(uuid4()))
                result = await client.post(url + "/dispatch", headers=headers, json=body)
                assert result.status_code == 201, result.text
                snapshot = (await client.get(url, headers=headers)).json()["data"]
                assert {run["agent_id"] for run in snapshot["turns"]} == set(range(1, count + 1))
                previous = count

    asyncio.run(exercise())
