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
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from sqlalchemy import select
from sqlalchemy.orm import undefer

from app.core.config import get_config
from app.core.enums import KnowledgeFailure, ModelCapability, ProviderKind
from app.models.models.model_catalog import ModelCatalog
from app.models.memory.personal_memory import PersonalMemory
from app.models.models.provider_connection import ProviderConnection
from app.services.memory import memory_embeddings
from app.services.models.embedding_adapter import EmbeddingResult
from app.services.knowledge.knowledge_parser import KnowledgeProcessingError
from app.services.memory.memory_extraction import process_next_memory_job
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
PARTIAL_TITLE = "下次项目复盘在哪里开会？"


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

    async def embed(model, provider, texts, *, dimensions, timeout_limit=None):
        """按输入控制相似性与故障。"""
        assert dimensions == 2
        if texts == [TITLE]:
            raise KnowledgeProcessingError(KnowledgeFailure.UPSTREAM)
        return EmbeddingResult([[0, 1] if texts[0].startswith("发布日志") else [1, 0]], None, None)

    async def exercise():
        """检查工具实际收到的内容与 HTTP 失败后的命中。"""
        async with environment(tmp_path) as (sessions, client, headers):
            await configure_model(sessions, monkeypatch, endpoint)
            async with sessions.begin() as db:
                (await db.get(ModelCatalog, 1)).context_window = 16_384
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

            async def embed(model, provider, texts, *, dimensions, timeout_limit=None):
                """为近似主题返回低于自动注入门槛的向量。"""
                if revoke:
                    await set_preferences(client, headers, use=False)
                vector = [0.8, 0.6] if texts[0] in (NEARBY, PARTIAL_TITLE) else [1, 0]
                return EmbeddingResult([vector], None, None)

            class ProbeModel(KnowledgeModel):
                """从最终用户消息的资料块检查记忆。"""

                async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
                    """记录当前请求中的注入，不读取历史工具返回。"""
                    system = " ".join(str(message.content) for message in messages if isinstance(message, SystemMessage))
                    assert manual not in system and FACT not in system
                    current = next(message for message in reversed(messages) if isinstance(message, HumanMessage))
                    content = str(current.content)
                    assert manual not in content
                    delivered.append(FACT in content and "<yp-data:" in content)
                    return ChatResult(generations=[ChatGeneration(message=AIMessage(content="完成。"))])

            monkeypatch.setattr(memory_embeddings, "embed_texts", embed)
            assert await memory_embeddings.process_next_memory_embedding(sessions)
            assert await memory_embeddings.process_next_memory_embedding(sessions)
            for question in (PARAPHRASE, NEARBY, PARTIAL_TITLE, PARAPHRASE):
                await complete_turn(
                    client,
                    headers,
                    sessions,
                    tmp_path / "target.db",
                    f"{SESSION_ROOT}/{target_session}/runs",
                    question,
                    ProbeModel(responses=[]),
                )
                revoke = len(delivered) == 3
            assert delivered == [True, False, False, False]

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

            async def embed(model, provider, texts, *, dimensions, timeout_limit=None):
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


@pytest.mark.skipif(os.getenv("IT06_LIVE_EMBEDDING") != "1", reason="按需运行已配置 Embedding 模型的固定样本评测")
@pytest.mark.parametrize("with_alias", [True, False], ids=["configured-alias", "without-alias"])
def test_live_memory_injection_quality(tmp_path, monkeypatch, with_alias):
    """对固定改写和近主题任务测量实际注入率、查询耗时及供应商完成数。"""
    from time import perf_counter

    from app.db.session import AsyncSessionLocal
    from app.services.memory import memory_retrieval
    from app.services.models.embedding_adapter import embed_texts

    facts = (
        (TITLE, FACT),
        ("会议纪要格式", "整理会议纪要时，我习惯开头先列出已定事项和负责人。"),
        ("缺陷报告模板", "我写缺陷报告时总是附上最短复现步骤和预期结果。"),
        ("周报签名", "我的周报签名一直是北岸运营组。"),
    )
    paraphrases = (
        (PARAPHRASE, TITLE),
        ("把会后笔记整理成我常用的记录版式。", "会议纪要格式"),
        ("按我的习惯把这个软件问题写成可提交的错误单。", "缺陷报告模板"),
        ("请把我固定的每周汇报落款也放进去。", "周报签名"),
        ("例会结束后按我常用的顺序记下决定和责任人。", "会议纪要格式"),
        ("照我以前的样子填上那份七天工作总结末尾的署名。", "周报签名"),
    )
    nearby_tasks = (
        ("项目复盘定在下周几合适？", None),
        ("会议纪要存在哪个文件夹？", None),
        ("统计上个月提交的缺陷报告数量。", None),
        ("每周汇报应该在哪个群发？", None),
        ("总结产品上线后的监控指标，不需要跟进安排。", None),
        ("财务合同签名的电子印章在哪里开通？", None),
    )

    async def exercise():
        """只从当前配置库读取模型连接，所有样本、Run、租约和事件使用临时数据库。"""
        async with AsyncSessionLocal() as db:
            target = await memory_embeddings.memory_embedding_model(db)
        assert target is not None, "请先配置并验证 MEMORY_EMBEDDING_MODEL_ID"
        timings = []

        async def live_target(db):
            """在隔离库流程中复用只读加载的目标连接和向量空间。"""
            return target

        monkeypatch.setattr(memory_embeddings, "memory_embedding_model", live_target)
        monkeypatch.setattr(memory_retrieval, "memory_embedding_model", live_target)

        async def live_embed(model, provider, texts, *, dimensions, timeout_limit=None):
            """向实际供应商提交本次虚构样本并记录请求耗时，包含超时退出。"""
            start = perf_counter()
            completed = False
            try:
                result = await embed_texts(model, provider, texts, dimensions=dimensions)
                completed = True
                return result
            finally:
                timings.append((round((perf_counter() - start) * 1000), completed))

        async with environment(tmp_path) as (sessions, client, headers):
            monkeypatch.setattr(memory_embeddings, "embed_texts", live_embed)
            await set_preferences(client, headers, use=False)
            checkpoint = tmp_path / "live.db"
            for title, fact in facts:
                await complete_turn(client, headers, sessions, checkpoint, RUN_PATH, fact)

                async def resolve(db, run, title=title, fact=fact):
                    """用固定候选消除聊天模型提炼波动，单独测量真实向量召回。"""
                    return KnowledgeModel(responses=[AIMessage(content=json.dumps([dict(title=title, evidence=fact)]))])

                assert await process_next_memory_job(sessions, resolve_model=resolve)
            await set_preferences(client, headers)
            for _ in facts:
                assert await memory_embeddings.process_next_memory_embedding(sessions), "固定样本向量未就绪"
            if with_alias:
                listed = (await client.get(MEMORIES, headers=headers)).json()["data"]["items"]
                item = next(memory for memory in listed if memory["title"] == "周报签名")
                update = await client.put(
                    f"{MEMORIES}/{item['id']}", headers=headers,
                    json=dict(title=item["title"], memory_text=item["memory_text"], expected_version=item["version"], aliases=["每周汇报落款"]),
                )
                assert update.status_code == 200, update.text
            controls = [(f"请按我的{title}写一份草稿。", title) for title, _ in facts]
            results = []
            for query, expected in (*paraphrases, *nearby_tasks, *controls):
                session = (await client.post(SESSION_ROOT, headers=headers, json=dict(title="独立样本"))).json()["data"]["id"]
                timings.clear()
                run_id = await complete_turn(client, headers, sessions, checkpoint, f"{SESSION_ROOT}/{session}/runs", query)
                response = await client.get(f"/api/v1/runs/{run_id}/memory-retrievals", headers=headers)
                assert response.status_code == 200
                titles = [ref["title"] for event in response.json()["data"] for ref in event["references"]]
                assert len(timings) == 1, "查询未进入真实 Embedding 调用"
                elapsed, completed = timings[0]
                results.append(dict(query=query, expected=expected, injected=titles, embedding_ms=elapsed, completed=completed))
            positives = results[: len(paraphrases)]
            negatives = results[len(paraphrases) : len(paraphrases) + len(nearby_tasks)]
            direct = results[-len(controls) :]
            report = {
                "model": target.model.external_id,
                "dimensions": target.model.embedding_dimensions,
                "with_alias": with_alias,
                "paraphrase_hits": sum(row["expected"] in row["injected"] for row in positives),
                "paraphrase_count": len(positives),
                "near_topic_false_injections": sum(bool(row["injected"]) for row in negatives),
                "near_topic_count": len(negatives),
                "direct_title_hits": sum(row["expected"] in row["injected"] for row in direct),
                "direct_title_count": len(direct),
                "results": results,
            }
            print(json.dumps(report, ensure_ascii=False))
            assert all(row["completed"] for row in results), "存在向量查询超时或失败，详见逐条结果"
            assert all(row["expected"] in row["injected"] for row in direct), "直接指定标题的对照未能命中"
            assert report["near_topic_false_injections"] == 0
            if with_alias:
                assert "周报签名" in positives[3]["injected"]
                assert report["paraphrase_hits"] >= 1
            else:
                assert "周报签名" not in positives[3]["injected"]

    asyncio.run(exercise())
