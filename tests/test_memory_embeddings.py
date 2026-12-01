# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 16:18:59
# @Author  : yangyuexiong
# @File    : test_memory_embeddings.py

"""验证个人记忆向量的生成、融合排序、降级和权限复核。"""

import asyncio
import json
import os
from urllib.parse import urlsplit

import pytest
from langchain_core.messages import AIMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from sqlalchemy import select
from sqlalchemy.orm import undefer

from app.core.config import get_config
from app.core.enums import KnowledgeFailure, ModelCapability, ProviderKind
from app.models.model_catalog import ModelCatalog
from app.models.personal_memory import PersonalMemory
from app.models.provider_connection import ProviderConnection
from app.services import memory_embeddings
from app.services.embedding_adapter import EmbeddingResult
from app.services.knowledge_parser import KnowledgeProcessingError
from app.services.memory_extraction import process_next_memory_job
from tests.test_ag_ui import environment
from tests.test_knowledge import KnowledgeModel
from tests.test_memory_extraction import MEMORIES, complete_turn, set_preferences
from tests.test_memory_retrieval import NO_MATCH_RESULT, _query

SESSION_ROOT = "/api/v1/agents/1/sessions"
RUN_PATH = f"{SESSION_ROOT}/session/runs"
TITLE = "项目复盘报告"
FACT = "团队做项目复盘报告时，我习惯用固定的行动项三列表格。"
PARAPHRASE = "照惯用版式写上线后的经验总结和跟进安排"
NEARBY = "整理这次故障的时间线"


async def configure_model(sessions, monkeypatch, endpoint=None):
    """在隔离库登记已探测的嵌入模型。"""
    async with sessions.begin() as db:
        provider = await db.get(ProviderConnection, 1)
        if endpoint:
            provider.kind = ProviderKind.OPENAI_COMPATIBLE
            provider.base_url = endpoint
        db.add(
            ModelCatalog(
                id=2,
                provider_id=1,
                external_id="it06-embedding",
                display_name="受控嵌入",
                capabilities=[ModelCapability.EMBEDDING],
                verified_capabilities=[ModelCapability.EMBEDDING],
                embedding_dimensions=2,
                creator_id=1,
                status=1,
                is_deleted=0,
            ),
        )
    monkeypatch.setattr(get_config(), "MEMORY_EMBEDDING_MODEL_ID", 2)


async def create_memory(client, headers, title, text):
    """通过公开 API 创建一条测试记忆。"""
    response = await client.post(MEMORIES, headers=headers, json=dict(title=title, memory_text=text))
    assert response.status_code == 201, response.text
    return response.json()["data"]["id"]


async def _stored_vector(sessions, memory_id):
    """验证当前版本向量，不经过公开接口。"""
    async with sessions() as db:
        row = await db.scalar(select(PersonalMemory).where(PersonalMemory.id == memory_id).options(undefer(PersonalMemory.embedding)))
        return row.embedding, row.version


@pytest.mark.parametrize("use_http", [False, True])
def test_hybrid_tool_search_and_keyword_fallback(tmp_path, monkeypatch, use_http):
    """语义召回改写，融合两个候选集合，供应商故障时回到词项结果。"""
    endpoint = os.getenv("IT06_MODEL_SIMULATION_URL") if use_http else None
    if use_http and endpoint is None:
        pytest.skip("未启动本地 IT-06 模拟供应商")
    if endpoint:
        url = urlsplit(endpoint)
        assert url.scheme == "http" and url.hostname == "127.0.0.1" and not url.username

    async def embed(model, provider, texts, *, dimensions):
        """按输入控制相似性与故障。"""
        assert dimensions == 2
        if texts == [TITLE]:
            raise KnowledgeProcessingError(KnowledgeFailure.UPSTREAM)
        return EmbeddingResult([[0, 1] if texts[0].startswith("发布日志") else [1, 0]], None, None)

    async def exercise():
        """检查工具实际收到的内容与 HTTP 失败后的命中。"""
        async with environment(tmp_path) as (sessions, client, headers):
            await configure_model(sessions, monkeypatch, endpoint)
            if not use_http:
                monkeypatch.setattr(memory_embeddings, "embed_texts", embed)
            memory_id = await create_memory(client, headers, TITLE, FACT)
            other_id = await create_memory(client, headers, "发布日志", "每次上线后的经验总结要归档。")
            assert not await memory_embeddings.process_next_memory_embedding(sessions)
            await set_preferences(client, headers, extract=False)
            checkpoint = tmp_path / "hybrid.db"

            async def search(text):
                """观察本轮显式记忆工具返回。"""
                _, observed = await _query(client, headers, sessions, checkpoint, RUN_PATH, "请查询个人记忆", tool_query=text)
                return observed[0]

            assert (await search("惯用版式")) == NO_MATCH_RESULT
            assert await memory_embeddings.process_next_memory_embedding(sessions)
            assert await memory_embeddings.process_next_memory_embedding(sessions)
            assert (await _stored_vector(sessions, memory_id)) == ([1, 0], 1)
            assert [hit["id"] for hit in (await search("惯用版式"))["hits"]] == [memory_id]
            assert {hit["id"] for hit in (await search(PARAPHRASE))["hits"]} == {memory_id, other_id}
            assert [hit["id"] for hit in (await search(TITLE))["hits"]] == [memory_id]
            monkeypatch.setattr(get_config(), "MEMORY_EMBEDDING_MODEL_ID", 999)
            assert [hit["id"] for hit in (await search(PARAPHRASE))["hits"]] == [other_id]

    asyncio.run(exercise())


def test_hybrid_auto_injection_threshold_and_revocation(tmp_path, monkeypatch):
    """只有高相关的提炼记忆可被自动注入，查询在途关闭开关会丢弃候选。"""
    async def exercise():
        """通过正常提炼流程、新会话和最终模型输入观察注入。"""
        async with environment(tmp_path) as (sessions, client, headers):
            await configure_model(sessions, monkeypatch)
            await set_preferences(client, headers)
            checkpoint = tmp_path / "origin.db"
            await complete_turn(client, headers, sessions, checkpoint, RUN_PATH, FACT)

            async def resolve(db, run):
                """返回由原话支持的候选。"""
                return KnowledgeModel(responses=[AIMessage(content=json.dumps([dict(title=TITLE, evidence=FACT)]))])

            assert await process_next_memory_job(sessions, resolve_model=resolve)
            manual = "手动录入样本"
            await create_memory(client, headers, manual, "附带格式说明")
            target_session = (await client.post(SESSION_ROOT, headers=headers, json=dict(title="目标会话"))).json()["data"]["id"]
            delivered = []
            revoke = False

            async def embed(model, provider, texts, *, dimensions):
                """为近似主题返回低于自动注入门槛的向量。"""
                if revoke:
                    await set_preferences(client, headers, use=False)
                vector = [0.8, 0.6] if texts == [NEARBY] else [1, 0]
                return EmbeddingResult([vector], None, None)

            class ProbeModel(KnowledgeModel):
                """从最终系统消息中检查记忆。"""

                async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
                    """记录当前请求中的注入，不读取历史工具返回。"""
                    system = " ".join(str(message.content) for message in messages if isinstance(message, SystemMessage))
                    assert manual not in system
                    delivered.append(FACT in system)
                    return ChatResult(generations=[ChatGeneration(message=AIMessage(content="完成。"))])

            monkeypatch.setattr(memory_embeddings, "embed_texts", embed)
            assert await memory_embeddings.process_next_memory_embedding(sessions)
            assert await memory_embeddings.process_next_memory_embedding(sessions)
            for question in (PARAPHRASE, NEARBY, PARAPHRASE):
                await complete_turn(
                    client,
                    headers,
                    sessions,
                    tmp_path / "target.db",
                    f"{SESSION_ROOT}/{target_session}/runs",
                    question,
                    ProbeModel(responses=[]),
                )
                revoke = len(delivered) == 2
            assert delivered == [True, False, False]

    asyncio.run(exercise())


def test_stale_embedding_result_cannot_publish_over_a_correction(tmp_path, monkeypatch):
    """在途更正使旧领取失效，并让新版本立即可被领取。"""
    async def exercise():
        """暂停嵌入响应，在任务不持有数据库事务时更正。"""
        async with environment(tmp_path) as (sessions, client, headers):
            await configure_model(sessions, monkeypatch)
            await set_preferences(client, headers, extract=False)
            memory_id = await create_memory(client, headers, TITLE, FACT)
            started = asyncio.Event()
            release = asyncio.Event()

            async def embed(model, provider, texts, *, dimensions):
                """旧版本等待更正，新版本响应另一向量。"""
                if FACT in texts[0]:
                    started.set()
                    await release.wait()
                    return EmbeddingResult([[1, 0]], None, None)
                return EmbeddingResult([[0, 1]], None, None)

            monkeypatch.setattr(memory_embeddings, "embed_texts", embed)
            async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
                old = tasks.create_task(memory_embeddings.process_next_memory_embedding(sessions))
                await started.wait()
                assert not await memory_embeddings.process_next_memory_embedding(sessions)
                response = await client.put(
                    f"{MEMORIES}/{memory_id}",
                    headers=headers,
                    json=dict(title=TITLE, memory_text="使用四个分栏", expected_version=1),
                )
                assert response.status_code == 200, response.text
                assert await memory_embeddings.process_next_memory_embedding(sessions)
                release.set()
            assert not old.result()
            assert (await _stored_vector(sessions, memory_id)) == ([0, 1], 2)

    asyncio.run(exercise())
