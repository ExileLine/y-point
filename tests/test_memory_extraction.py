# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 14:35:33
# @Author  : yangyuexiong
# @File    : test_memory_extraction.py

"""用公开会话及记忆接口验证后台提炼和生命周期。"""

import asyncio
import json
import os
from datetime import timedelta
from urllib.parse import urlsplit

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from sqlalchemy import func, select

from app.services.runs.run_executor import execute_text_run
from app.models.models.provider_connection import ProviderConnection
from app.models.base import shanghai_now
from tests.ag_ui_helpers import submit_agent_run
from tests.test_ag_ui import environment
from tests.test_knowledge import KnowledgeModel

MEMORIES = "/api/v1/memories"
FACT = "我以后写周报一律使用三段式。"
IMPLICIT_FACT = "发给我的项目周报，风险固定放在第一节。"
QUESTION = "能帮我整理这份周报吗？"


async def set_preferences(client, headers, *, extract=True, use=True):
    """按现有账号设置版本提交两个开关。"""
    revision = (await client.get(f"{MEMORIES}/settings", headers=headers)).json()["data"]["revision"]
    response = await client.put(f"{MEMORIES}/settings", headers=headers, json=dict(allow_extraction=extract, allow_use=use, expected_revision=revision))
    assert response.status_code == 200


async def complete_turn(client, headers, sessions, checkpoint, path, text, model=None, **options):
    """通过正式会话入口提交并执行一轮文本对话。"""
    response = await submit_agent_run(client, path, headers=headers, json=dict(input_text=text))
    assert response.status_code == 201
    run_id = response.json()["data"]["id"]
    run = await execute_text_run(sessions, run_id, model or KnowledgeModel(responses=[AIMessage(content="收到。")]), checkpoint, **options)
    assert run.state == "completed", run.failure_code
    return run_id


async def list_memories(client, headers):
    """返回当前账号由管理 API 可见的记忆。"""
    response = await client.get(MEMORIES, headers=headers)
    assert response.status_code == 200
    return response.json()["data"]["items"]


def test_completed_opted_in_turn_creates_one_grounded_memory(tmp_path):
    """只发布有用户原话依据的长期偏好，重复轮询不重复写入。"""
    from app.services.memory.memory_extraction import process_next_memory_job

    async def exercise():
        """用受控供应商输出验证聊天到个人记忆的交付。"""
        async with environment(tmp_path) as (sessions, client, headers):
            await set_preferences(client, headers)
            run_id = await complete_turn(client, headers, sessions, tmp_path / "checkpoint.db", "/api/v1/agents/1/sessions/session/runs", FACT)
            assert await list_memories(client, headers) == []

            async def resolve(db, run):
                """供应商同时返回有效偏好及无依据的候选。"""
                assert run.id == run_id
                candidates = [dict(title="周报格式", evidence=FACT), dict(title="联系方式", evidence="我一律使用 123456。")]
                return KnowledgeModel(responses=[AIMessage(content=json.dumps(candidates, ensure_ascii=False))])

            assert await process_next_memory_job(sessions, resolve_model=resolve)
            assert not await process_next_memory_job(sessions, resolve_model=resolve)
            items = await list_memories(client, headers)
            assert [(item["title"], item["memory_text"], item["source"], item["agent_id"], item["source_run_id"]) for item in items] == [
                ("周报格式", FACT, "extracted", 1, run_id),
            ]

    asyncio.run(exercise())


def test_worker_extracts_memories_concurrently_and_deduplicates(tmp_path, monkeypatch):
    """两个提炼请求可同时等待同一供应商，同一用户的重复偏好只发布一次。"""
    from app.cli import run_worker as worker_module
    from app.core.enums import MemoryExtractionState
    from app.models.memory.personal_memory import MemoryExtractionJob
    from app.services.memory.memory_extraction import process_next_memory_job

    async def exercise():
        """通过常驻 Worker 执行真实领取与发布，仅控制模型返回时机。"""
        async with environment(tmp_path) as (sessions, client, headers):
            await set_preferences(client, headers)
            checkpoint = tmp_path / "checkpoint.db"
            path = "/api/v1/agents/1/sessions/session/runs"
            run_ids = {await complete_turn(client, headers, sessions, checkpoint, path, FACT) for _ in range(2)}
            assert len(run_ids) == 2
            arrived = asyncio.Queue()
            release = asyncio.Event()

            class WaitingModel:
                """记录每条提炼请求抵达的 Run ID。"""

                def __init__(self, run_id):
                    """绑定该次提炼的来源。"""
                    self.run_id = run_id

                async def ainvoke(self, messages):
                    """等两个模型请求抵达后再返回相同的偏好。"""
                    arrived.put_nowait(self.run_id)
                    await release.wait()
                    return AIMessage(content=json.dumps([dict(title="周报格式", evidence=FACT)]))

            async def resolve(_db, run):
                """为每条 Run 创建可控模型。"""
                return WaitingModel(run.id)

            async def extract(worker_sessions):
                """保留提炼服务的领取、授权和发布流程。"""
                return await process_next_memory_job(worker_sessions, resolve_model=resolve)

            monkeypatch.setattr(worker_module, "AsyncSessionLocal", sessions)
            monkeypatch.setattr(worker_module, "process_next_memory_job", extract)
            monkeypatch.setattr(worker_module.get_config(), "WORKER_MEMORY_EXTRACTION_CONCURRENCY", 2)
            async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
                worker = tasks.create_task(worker_module.run_worker(checkpoint, idle_seconds=0.05, artifact_path=tmp_path / "artifacts"))
                assert {await arrived.get(), await arrived.get()} == run_ids
                assert await list_memories(client, headers) == []
                release.set()
                while True:
                    async with sessions() as db:
                        completed = await db.scalar(select(func.count()).select_from(MemoryExtractionJob).where(
                            MemoryExtractionJob.run_id.in_(run_ids),
                            MemoryExtractionJob.state == MemoryExtractionState.COMPLETED,
                        ))
                    if completed == 2:
                        break
                    await asyncio.sleep(0.05)
                assert arrived.empty()
                assert [item["memory_text"] for item in await list_memories(client, headers)] == [FACT]
                worker.cancel()

    asyncio.run(exercise())


def test_extraction_sources_filter_runs_and_revoke_inflight(tmp_path):
    """指定来源排除未选对话，变更授权后不发布在途结果。"""
    from app.models.agents.agent_config import AgentConfig
    from app.models.sessions.agent_session import AgentSession
    from app.services.memory.memory_extraction import process_next_memory_job

    async def exercise():
        """两个 Agent 通过同一账号提交消息并切换提炼来源。"""
        async with environment(tmp_path) as (sessions, client, headers):
            async with sessions.begin() as db:
                db.add(AgentConfig(id=2, owner_id=1, name="第二助手", default_model_id=1, system_prompt=""))
                db.add(AgentConfig(id=3, owner_id=2, name="私有助手", default_model_id=1, system_prompt=""))
                db.add(AgentSession(id="second", owner_id=1, agent_id=2, thread_id="source-thread", title="第二会话"))

            async def sources(ids, *, enabled=True, status=200):
                """在公开设置接口保存范围并核对返回值。"""
                url = f"{MEMORIES}/settings"
                revision = (await client.get(url, headers=headers)).json()["data"]["revision"]
                payload = dict(allow_extraction=enabled, allow_use=False, extraction_agent_ids=ids, expected_revision=revision)
                response = await client.put(url, headers=headers, json=payload)
                assert response.status_code == status, response.text
                if status == 200:
                    assert response.json()["data"]["extraction_agent_ids"] == ids

            await sources([3], status=404)
            await sources([], status=422)
            await sources([1], enabled=False)
            await set_preferences(client, headers, use=False)
            assert (await client.get(f"{MEMORIES}/settings", headers=headers)).json()["data"]["extraction_agent_ids"] == [1]
            one = "/api/v1/agents/1/sessions/session/runs"
            two = "/api/v1/agents/2/sessions/second/runs"
            checkpoint = tmp_path / "checkpoint.db"
            await complete_turn(client, headers, sessions, checkpoint, two, FACT)
            assert not await process_next_memory_job(sessions)
            await complete_turn(client, headers, sessions, checkpoint, one, FACT)

            async def resolve(db, run):
                """所选来源返回有据可查的候选。"""
                return KnowledgeModel(responses=[AIMessage(content=json.dumps([dict(title="周报格式", evidence=FACT)]))])

            assert await process_next_memory_job(sessions, resolve_model=resolve)
            await complete_turn(client, headers, sessions, checkpoint, one, IMPLICIT_FACT)

            class RevokingModel(KnowledgeModel):
                """模型处理期间移除当前来源。"""

                async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
                    """修改来源后返回原任务候选。"""
                    await sources([2])
                    return ChatResult(generations=[ChatGeneration(message=AIMessage(content=json.dumps([dict(title="风险顺序", evidence=IMPLICIT_FACT)])))])

            async def revoke(db, run):
                """使用在途切换来源的测试供应商。"""
                return RevokingModel(responses=[])

            assert await process_next_memory_job(sessions, resolve_model=revoke)
            assert not await process_next_memory_job(sessions)
            assert [item["memory_text"] for item in await list_memories(client, headers)] == [FACT]
            await complete_turn(client, headers, sessions, checkpoint, two, FACT)
            assert await process_next_memory_job(sessions, resolve_model=resolve)
            assert sorted(item["agent_id"] for item in await list_memories(client, headers)) == [1, 2]

    asyncio.run(exercise())


def test_extraction_over_http_retries_rate_limit(tmp_path):
    """用 Postman 模拟验证语义提炼的实际请求以及 429 后重新领取。"""
    endpoint = os.getenv("IT06_MODEL_SIMULATION_URL")
    if endpoint is None:
        pytest.skip("未启动本地 IT-06 模拟供应商")
    url = urlsplit(endpoint)
    assert url.scheme == "http" and url.hostname == "127.0.0.1" and not url.username
    from app.services.memory.memory_extraction import process_next_memory_job

    async def exercise():
        """运行正常模型解析和任务领取，在公开 API 核对发布。"""
        async with environment(tmp_path) as (sessions, client, headers):
            async with sessions.begin() as db:
                provider = await db.get(ProviderConnection, 1)
                provider.kind = "openai_compatible"
                provider.base_url = endpoint
                provider.timeout_seconds = 3
            await set_preferences(client, headers)
            path = "/api/v1/agents/1/sessions/session/runs"
            await complete_turn(client, headers, sessions, tmp_path / "checkpoint.db", path, IMPLICIT_FACT + QUESTION)
            assert await process_next_memory_job(sessions)
            assert await list_memories(client, headers) == []
            assert not await process_next_memory_job(sessions)
            async with asyncio.timeout(5):
                while not await process_next_memory_job(sessions):
                    await asyncio.sleep(0.2)
            items = await list_memories(client, headers)
            assert [item["memory_text"] for item in items] == [IMPLICIT_FACT]
            assert not await process_next_memory_job(sessions)

    asyncio.run(exercise())


@pytest.mark.parametrize("corrected", [False, True], ids=["extracted", "corrected"])
def test_relevant_extracted_memory_is_injected_with_a_revocable_reference(tmp_path, corrected):
    """另一会话自动获得偏好，删除来源只清除仍关联的提炼记忆。"""
    from app.services.memory.memory_extraction import process_next_memory_job

    async def exercise():
        """通过模型输入、Run 使用记录和来源删除验证自动注入。"""
        async with environment(tmp_path) as (sessions, client, headers):
            await set_preferences(client, headers)
            root = "/api/v1/agents/1/sessions"
            checkpoint = tmp_path / "checkpoint.db"
            await complete_turn(client, headers, sessions, checkpoint, f"{root}/session/runs", IMPLICIT_FACT + QUESTION)

            async def resolve(db, run):
                """返回由用户原话支持的周报偏好。"""
                return KnowledgeModel(responses=[AIMessage(content=json.dumps([dict(title="周报格式", evidence=IMPLICIT_FACT)], ensure_ascii=False))])

            assert await process_next_memory_job(sessions, resolve_model=resolve)
            second_session = (await client.post(root, headers=headers, json=dict(title="另一会话"))).json()["data"]["id"]
            target_checkpoint = tmp_path / "second-checkpoint.db"
            delivered = []

            class ProbeModel(KnowledgeModel):
                """观察最终供应商请求中有无本轮记忆正文。"""

                async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
                    """捕获当前用户消息中的记忆资料并确认系统消息没有正文。"""
                    assert all(IMPLICIT_FACT not in str(message.content) for message in messages if isinstance(message, SystemMessage))
                    current = next(message for message in reversed(messages) if isinstance(message, HumanMessage))
                    content = str(current.content)
                    delivered.append(IMPLICIT_FACT in content and "<yp-data:" in content)
                    return ChatResult(generations=[ChatGeneration(message=AIMessage(content="已整理周报。"))])

            path = f"{root}/{second_session}/runs"
            question = "帮我按平常的周报格式写一份周报。"
            used = await complete_turn(client, headers, sessions, target_checkpoint, path, question, ProbeModel(responses=[]))
            assert delivered == [True]
            url = f"/api/v1/runs/{used}/memory-retrievals"
            rows = (await client.get(url, headers=headers)).json()["data"]
            assert [(row["mode"], row["status"], [ref["title"] for ref in row["references"]]) for row in rows] == [("automatic", "hit", ["周报格式"])]
            snapshot = (await client.get(f"/api/v1/runs/{used}/ag-ui/snapshot", headers=headers)).json()["data"]
            activities = [entry["event"] for entry in snapshot["events"] if entry["event"].get("activityType") == "y-point.memory"]
            assert len(activities) == 1 and activities[0]["content"] == dict(version=1, mode="automatic")
            assert IMPLICIT_FACT.encode() not in target_checkpoint.read_bytes()
            irrelevant = await complete_turn(client, headers, sessions, target_checkpoint, path, "解释潮汐形成的原因。", ProbeModel(responses=[]))
            assert (await client.get(f"/api/v1/runs/{irrelevant}/memory-retrievals", headers=headers)).json()["data"] == []
            await set_preferences(client, headers, use=False)
            await complete_turn(client, headers, sessions, target_checkpoint, path, question, ProbeModel(responses=[]))
            assert delivered == [True, False, False]
            await set_preferences(client, headers)
            if corrected:
                memory = (await list_memories(client, headers))[0]
                assert memory["source"] == "extracted" and memory["source_run_id"] and memory["expires_at"]
                detail = f"{MEMORIES}/{memory['id']}"
                saved = await client.put(
                    detail,
                    headers=headers,
                    json=dict(title="周报格式", memory_text="改用风险和计划两栏", scope="agent", agent_id=1, expected_version=memory["version"]),
                )
                assert saved.status_code == 200
                updated = saved.json()["data"]
                assert (updated["source"], updated["source_run_id"], updated["expires_at"], updated["version"]) == ("manual", None, None, 2)
            assert (await client.delete(f"{root}/session", headers=headers)).status_code == 200
            if corrected:
                from tests.test_memory_retrieval import _query

                assert await list_memories(client, headers) == [updated]
                versions = (await client.get(f"{detail}/versions", headers=headers)).json()["data"]["items"]
                assert [(row["version"], row["memory_text"]) for row in versions] == [(1, IMPLICIT_FACT)]
                _, tool_results = await _query(client, headers, sessions, target_checkpoint, path, question, tool_query="周报格式")
                assert [hit["memory_text"] for result in tool_results for hit in result["hits"]] == ["改用风险和计划两栏"]
            else:
                assert await list_memories(client, headers) == []
            assert (await client.get(url, headers=headers)).json()["data"][0]["references"] == []
            await complete_turn(client, headers, sessions, target_checkpoint, path, question, ProbeModel(responses=[]))
            assert delivered == [True, False, False, False]

    asyncio.run(exercise())


def test_clearing_memory_while_extraction_waits_invalidates_the_result(tmp_path):
    """彻底清除后，任何旧的已发送请求及清除前的历史都无法重建记忆。"""
    from app.services.memory.memory_extraction import process_next_memory_job

    async def exercise():
        """在正式模型输入边界暂停，再通过公开接口清除。"""
        async with environment(tmp_path) as (sessions, client, headers):
            await set_preferences(client, headers)
            await complete_turn(client, headers, sessions, tmp_path / "checkpoint.db", "/api/v1/agents/1/sessions/session/runs", FACT)
            arrived = asyncio.Event()
            release = asyncio.Event()

            class WaitingModel(KnowledgeModel):
                """模拟提炼请求已到供应商，响应仍未返回。"""

                async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
                    """收到清除成功信号后返回一个原本可用的候选。"""
                    arrived.set()
                    await release.wait()
                    return ChatResult(generations=[ChatGeneration(message=AIMessage(content=json.dumps([dict(title="周报格式", evidence=FACT)])))])

            async def resolve(db, run):
                """将专用提炼请求接到受控供应商。"""
                return WaitingModel(responses=[])

            async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
                job = tasks.create_task(process_next_memory_job(sessions, resolve_model=resolve))
                await arrived.wait()
                revision = (await client.get(f"{MEMORIES}/settings", headers=headers)).json()["data"]["revision"]
                assert (await client.delete(f"{MEMORIES}?expected_revision={revision}", headers=headers)).status_code == 200
                release.set()
            assert job.result()
            assert not await process_next_memory_job(sessions, resolve_model=resolve)
            assert await list_memories(client, headers) == []

    asyncio.run(exercise())


def test_extraction_respects_opt_in_sensitive_input_and_existing_correction(tmp_path):
    """只处理开启后的非敏感原话，后台提炼不得覆盖用户更正。"""
    from app.services.memory.memory_extraction import process_next_memory_job

    async def exercise():
        """以时间边界、供应商实收输入和管理结果验证提炼策略。"""
        async with environment(tmp_path) as (sessions, client, headers):
            path = "/api/v1/agents/1/sessions/session/runs"
            checkpoint = tmp_path / "checkpoint.db"
            await complete_turn(client, headers, sessions, checkpoint, path, FACT)
            await set_preferences(client, headers)
            created = (await client.post(MEMORIES, headers=headers, json=dict(title="周报格式", memory_text="按时间顺序"))).json()["data"]
            revised = dict(title="周报格式", memory_text="列表列出工作", expected_version=1)
            assert (await client.put(f"{MEMORIES}/{created['id']}", headers=headers, json=revised)).status_code == 200
            await complete_turn(client, headers, sessions, checkpoint, path, IMPLICIT_FACT + "临时访问密码是 1234567。")
            current = await complete_turn(client, headers, sessions, checkpoint, path, FACT)

            async def resolve(db, run):
                """只允许合法且已授权的当前消息发送给供应商。"""
                assert run.id == current
                return KnowledgeModel(responses=[AIMessage(content=json.dumps([dict(title="周报格式", evidence=FACT)]))])

            assert await process_next_memory_job(sessions, resolve_model=resolve)
            assert await process_next_memory_job(sessions, resolve_model=resolve)
            assert not await process_next_memory_job(sessions, resolve_model=resolve)
            assert [(item["source"], item["version"], item["memory_text"]) for item in await list_memories(client, headers)] == [
                ("manual", 2, "列表列出工作"),
            ]
            item, = await list_memories(client, headers)
            assert item["pending_conflict"]["memory_text"] == FACT

    asyncio.run(exercise())


@pytest.mark.parametrize("decision", ["accept", "dismiss", "source_deleted", "expired", "manual_edit"])
def test_review_conflicting_memory(tmp_path, decision):
    """验证所有者处理冲突、候选替换以及会话删除和到期。"""
    from app.models.memory.personal_memory import PersonalMemory, PersonalMemoryConflict
    from app.services.memory.memory_extraction import process_next_memory_job
    from app.services.memory.personal_memory import prune_inactive_memories

    async def exercise():
        """通过会话、提炼 Worker 和记忆管理接口走完候选生命周期。"""
        async with environment(tmp_path) as (sessions, client, headers):
            await set_preferences(client, headers)
            root = "/api/v1/agents/1/sessions"
            checkpoint = tmp_path / "checkpoint.db"
            created = await client.post(MEMORIES, headers=headers, json=dict(title="周报格式", memory_text="按时间顺序"))
            assert created.status_code == 201
            memory_id = created.json()["data"]["id"]
            detail_path = f"{MEMORIES}/{memory_id}"
            review_path = f"{detail_path}/conflict"
            other = await client.post("/api/v1/auth/login", json=dict(identifier="ag-ui-other", password="StrongPassword123"))
            other_headers = dict(Authorization="Bearer " + other.json()["data"]["access_token"])

            async def extract(text):
                """对一条确定的用户原话运行正常提炼任务。"""
                run_id = await complete_turn(client, headers, sessions, checkpoint, root + "/session/runs", text)

                async def resolve(db, run):
                    """返回包含真实输入证据的固定候选。"""
                    assert run.id == run_id
                    return KnowledgeModel(responses=[AIMessage(content=json.dumps([dict(title="周报格式", evidence=text)]))])

                assert await process_next_memory_job(sessions, resolve_model=resolve)
                return (await client.get(detail_path, headers=headers)).json()["data"]

            first = await extract(FACT)
            first_id = first["pending_conflict"]["id"]
            assert first["version"] == 1 and first["memory_text"] == "按时间顺序"
            repeat = await extract(FACT)
            assert repeat["pending_conflict"]["id"] == first_id
            item = await extract(IMPLICIT_FACT)
            pending = item["pending_conflict"]
            assert pending["id"] != first_id and pending["memory_text"] == IMPLICIT_FACT
            async with sessions() as db:
                assert list(await db.scalars(select(PersonalMemory.memory_text))) == ["按时间顺序"]
            payload = dict(expected_version=1, conflict_id=pending["id"], decision="accept")
            assert (await client.put(review_path, headers=other_headers, json=payload)).status_code == 404
            assert (await client.put(review_path, headers=headers, json=dict(payload, conflict_id=first_id))).status_code == 409

            if decision == "source_deleted":
                assert (await client.delete(root + "/session", headers=headers)).status_code == 200
            elif decision == "expired":
                async with sessions.begin() as db:
                    row = await db.get(PersonalMemoryConflict, memory_id)
                    row.expires_at = shanghai_now(naive=True) - timedelta(seconds=1)
                assert (await client.get(detail_path, headers=headers)).json()["data"]["pending_conflict"] is None
                async with sessions.begin() as db:
                    await prune_inactive_memories(db)
            elif decision == "manual_edit":
                corrected = await client.put(detail_path, headers=headers, json=dict(title="周报格式", memory_text="按主题归类", expected_version=1))
                assert corrected.status_code == 200
            else:
                reviewed = await client.put(review_path, headers=headers, json=dict(payload, decision=decision))
                assert reviewed.status_code == 200 and reviewed.headers["cache-control"] == "private, no-store"
            assert (await client.put(review_path, headers=headers, json=payload)).status_code == 409
            async with sessions() as db:
                assert await db.get(PersonalMemoryConflict, memory_id) is None
            result = (await client.get(detail_path, headers=headers)).json()["data"]
            assert result["pending_conflict"] is None and result["source"] == "manual"
            assert result["scope"] == "account" and result["source_run_id"] is None and result["expires_at"] is None
            history = (await client.get(detail_path + "/versions", headers=headers)).json()["data"]["items"]
            if decision in ("accept", "manual_edit"):
                assert result["version"] == 2 and result["memory_text"] == (IMPLICIT_FACT if decision == "accept" else "按主题归类")
                assert [(row["version"], row["memory_text"]) for row in history] == [(1, "按时间顺序")]
            else:
                assert result["version"] == 1 and result["memory_text"] == "按时间顺序"
                assert history == []

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("text", "expected_input", "candidates", "expected_fact"),
    [
        (
            QUESTION + IMPLICIT_FACT,
            IMPLICIT_FACT,
            [
                dict(title="项目周报", evidence=IMPLICIT_FACT[:-1]),
                dict(title="整理周报", evidence=QUESTION),
                dict(title="项目周报格式", evidence=IMPLICIT_FACT),
            ],
            IMPLICIT_FACT,
        ),
        ("这次周报先放风险。", "这次周报先放风险。", [], None),
        ("同事说他以后把周报风险放第一节。", "同事说他以后把周报风险放第一节。", [], None),
        (QUESTION + "！", None, [], None),
    ],
)
def test_extraction_judges_preference_semantics_with_original_evidence(tmp_path, text, expected_input, candidates, expected_fact):
    """验证片段、模型空结果和逐字证据校验在真实任务流程生效。"""
    from app.services.memory.memory_extraction import process_next_memory_job

    async def exercise():
        """从完成对话一直验证到公开记忆列表。"""
        async with environment(tmp_path) as (sessions, client, headers):
            await set_preferences(client, headers, use=False)
            path = "/api/v1/agents/1/sessions/session/runs"
            await complete_turn(client, headers, sessions, tmp_path / "checkpoint.db", path, text)
            received = []

            class ExtractionModel(KnowledgeModel):
                """记录模型收到的片段，返回受控的语义判断。"""

                async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
                    """捕获按句筛选后的正文。"""
                    received.extend(message.content for message in messages if isinstance(message, HumanMessage))
                    return ChatResult(generations=[ChatGeneration(message=AIMessage(content=json.dumps(candidates, ensure_ascii=False)))])

            async def resolve(db, run):
                """为提炼任务提供受控模型。"""
                return ExtractionModel(responses=[])

            assert await process_next_memory_job(sessions, resolve_model=resolve)
            assert received == ([] if expected_input is None else [expected_input])
            items = await list_memories(client, headers)
            assert [item["memory_text"] for item in items] == ([] if expected_fact is None else [expected_fact])

    asyncio.run(exercise())


def test_interrupted_worker_releases_job_to_next_worker_after_lease(tmp_path, monkeypatch):
    """宕机后可以重新领取任务，运行中的租约阻止重复投递。"""
    from app.services.memory import memory_extraction

    async def exercise():
        """暂停第一个供应商请求，模拟进程中断及租约到期。"""
        async with environment(tmp_path) as (sessions, client, headers):
            await set_preferences(client, headers)
            await complete_turn(client, headers, sessions, tmp_path / "checkpoint.db", "/api/v1/agents/1/sessions/session/runs", FACT)
            arrived = asyncio.Event()

            class InterruptedModel(KnowledgeModel):
                """在供应商响应前等待中断。"""

                async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
                    """通知测试请求已发出，再等待执行器取消。"""
                    arrived.set()
                    await asyncio.Future()

            async def interrupting_resolver(db, run):
                """返回尚未完成的模型请求。"""
                return InterruptedModel(responses=[])

            async def recovering_resolver(db, run):
                """恢复后获得可发布的原话。"""
                return KnowledgeModel(responses=[AIMessage(content=json.dumps([dict(title="周报格式", evidence=FACT)]))])

            async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
                first_worker = tasks.create_task(memory_extraction.process_next_memory_job(sessions, resolve_model=interrupting_resolver))
                await arrived.wait()
                assert not await memory_extraction.process_next_memory_job(sessions, resolve_model=recovering_resolver)
                first_worker.cancel()
            future = shanghai_now(naive=True) + timedelta(minutes=2)
            monkeypatch.setattr(memory_extraction, "shanghai_now", lambda *, naive: future)
            assert await memory_extraction.process_next_memory_job(sessions, resolve_model=recovering_resolver)
            assert not await memory_extraction.process_next_memory_job(sessions, resolve_model=recovering_resolver)
            assert [item["memory_text"] for item in await list_memories(client, headers)] == [FACT]

    asyncio.run(exercise())
