# -*- coding: utf-8 -*-
# @Time    : 2026-11-03 12:00:48
# @Author  : yangyuexiong
# @File    : test_knowledge.py

"""通过真实 HTTP、原生全文检索和持久化 worker 验证知识库行为。"""

from tests.ag_ui_helpers import submit_agent_run

import asyncio
import io
import json
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from docx import Document
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, ToolMessage
from pypdf import PdfWriter
from sqlalchemy import func, select, text

from app.api.dependencies import deployment_config
from app.core.config import get_config
from app.core.enums import (
    KnowledgeFailure,
    KnowledgeIndexState,
    KnowledgeJobState,
    ModelCapability,
    ProviderKind,
    RunEventType,
    RunState,
    RunTimeoutReason,
    UserRole,
)
from app.models.identity.admin import Admin
from app.models.artifacts.artifact import Artifact
from app.models.runs.agent_run import AgentRun
from app.models.runs.agent_run_event import AgentRunEvent
from app.models.base import shanghai_now
from app.models.knowledge.knowledge import (
    KnowledgeBase,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeDocumentVersion,
    KnowledgeIndex,
    KnowledgeJob,
    KnowledgeRetrieval,
    RunKnowledgeBase,
)
from app.models.models.model_catalog import ModelCatalog
from app.models.models.provider_connection import ProviderConnection
from app.models.tools.tool_execution import ToolExecutionLease
from app.main import app
from app.schemas.knowledge.knowledge import KnowledgeSearchIn
from app.services.knowledge import knowledge as knowledge_service, knowledge_jobs, knowledge_rerank
from app.services.models.embedding_adapter import MAX_EMBEDDING_INPUT_BYTES, EmbeddingResult, embed_texts, normalize_vectors
from app.services.knowledge.knowledge import read_knowledge_citation, search_knowledge
from app.services.knowledge.knowledge_backend import write_keyword_rows
from app.services.knowledge.knowledge_jobs import process_next_knowledge_job, prune_deleted_knowledge_blobs, prune_stale_knowledge_indices
from app.services.knowledge.knowledge_parser import KnowledgeProcessingError, chunk_knowledge, parse_knowledge, parse_knowledge_isolated
from app.services.runs.run_executor import execute_text_run
from app.services.runs.run_manager import claim_run, create_run, fail_run, request_cancel
from app.services.tools.worker_tools import make_worker_tool_resolver
from tests.test_m51_governance import _database, _http_platform

EVALUATION = json.loads((Path(__file__).parent / "fixtures" / "m6_retrieval.json").read_text())


def test_prune_stale_knowledge_indices(tmp_path: Path) -> None:
    """保留活动代、两代历史和暂停前固定的索引，并在退役后提供明确提示。"""

    async def exercise() -> None:
        """覆盖回收、最后一条引用释放及新旧客户端读取。"""
        async with _database(tmp_path) as sessions, _http_platform(sessions) as (client, (owner, other)):
            async with sessions.begin() as db:
                db.add(KnowledgeBase(id=1, owner_id=1, name="历史索引", active_index_id=6))
                db.add(KnowledgeDocument(id=1, knowledge_base_id=1, filename="notes.txt"))
                db.add(
                    KnowledgeDocumentVersion(
                        id=1,
                        document_id=1,
                        version=1,
                        artifact_id="fixture",
                        filename="notes.txt",
                        sha256="a" * 64,
                        byte_size=4,
                        media_type="text/plain",
                    ),
                )
                chunks = []
                for generation in range(1, 7):
                    db.add(
                        KnowledgeIndex(
                            id=generation,
                            knowledge_base_id=1,
                            revision=generation,
                            state=KnowledgeIndexState.READY,
                            configuration={},
                            document_versions=[1],
                        ),
                    )
                    chunks.append(
                        KnowledgeChunk(
                            id=generation,
                            index_id=generation,
                            document_id=1,
                            document_version_id=1,
                            position=0,
                            content="notes",
                            search_terms="t6e6f746573",
                            start_offset=0,
                            end_offset=5,
                        ),
                    )
                db.add_all(chunks)
                await db.flush()
                await write_keyword_rows(db, chunks)
                run = await create_run(db, 1, input_text="查找旧代")
                db.add(RunKnowledgeBase(run_id=run.id, knowledge_base_id=1, index_id=1))
            assert await prune_stale_knowledge_indices(sessions) == (2, 2)
            async with sessions.begin() as db:
                assert list(await db.scalars(select(KnowledgeChunk.index_id).order_by(KnowledgeChunk.index_id))) == [1, 4, 5, 6]
                await request_cancel(db, run.id, 1)
            assert await prune_stale_knowledge_indices(sessions) == (1, 1)
            assert await prune_stale_knowledge_indices(sessions) == (0, 0)
            async with sessions() as db:
                assert list(await db.scalars(text("SELECT index_id FROM yp_knowledge_fts ORDER BY index_id"))) == [4, 5, 6]
            retired = "/api/v1/knowledge-bases/1/citations/1"
            response = await client.get(retired, headers=owner, params=dict(index_id=1))
            assert response.status_code == 410 and response.json()["data"]["reason"] == "index_retired"
            assert (await client.get(retired, headers=owner)).status_code == 404
            assert (await client.get(retired, headers=other, params=dict(index_id=1))).status_code == 404

    asyncio.run(exercise())


async def _create_kb(client, headers, **configuration):
    """使用正式接口创建私有知识库并检查统一响应。"""
    response = await client.post(
        "/api/v1/knowledge-bases",
        headers=headers,
        json={
            "name": "测试知识库",
            **configuration,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]


async def _upload(client, headers, kb, filename, content, *, document_id=None):
    """通过 multipart 上传到指定知识库，更新时使用显式文档 ID。"""
    endpoint = f"/api/v1/knowledge-bases/{kb['id']}/documents"
    method = client.post
    if document_id is not None:
        endpoint += f"/{document_id}"
        method = client.put
    response = await method(
        endpoint,
        headers=headers,
        data={
            "expected_revision": str(kb["revision"]),
        },
        files={
            "file": (filename, content),
        },
    )
    assert response.status_code == 202, response.text
    data = response.json()["data"]
    kb["revision"] = data["revision"]
    return data


async def _drain(sessions):
    """使用正式任务执行函数处理本测试的有界队列。"""
    for _ in range(30):
        if not await process_next_knowledge_job(sessions):
            return
    raise AssertionError("知识任务未在预算内排空")


async def _search(client, headers, kb_id, query, **options):
    """执行正式检索接口，返回包含固定引用的结果。"""
    response = await client.post(
        f"/api/v1/knowledge-bases/{kb_id}/search",
        headers=headers,
        json={
            "query": query,
            **options,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def _seed_models(sessions):
    """向隔离库放入已验证的聊天模型和测试用独立嵌入模型。"""
    async with sessions.begin() as db:
        owner = await db.get(Admin, 1)
        owner.role = UserRole.ADMIN
        db.add(ProviderConnection(id=1, name="m6-local", name_key="m6-local", kind=ProviderKind.OLLAMA, base_url="http://127.0.0.1:11434/v1", creator_id=1))
        db.add(
            ModelCatalog(
                id=1,
                provider_id=1,
                external_id="gemma4:31b-cloud",
                display_name="M6 chat",
                capabilities=[ModelCapability.TEXT, ModelCapability.TOOLS],
                verified_capabilities=[ModelCapability.TEXT, ModelCapability.TOOLS],
                capabilities_verified=True,
                creator_id=1,
            ),
        )
        db.add(
            ModelCatalog(
                id=2,
                provider_id=1,
                external_id="embeddinggemma",
                display_name="M6 embedding",
                capabilities=[ModelCapability.EMBEDDING],
                verified_capabilities=[ModelCapability.EMBEDDING],
                embedding_dimensions=2,
                capabilities_verified=True,
                creator_id=1,
            ),
        )


def test_parser_formats_exact_offsets_and_scanned_pdf() -> None:
    """TXT、Markdown、DOCX 结构、超长重叠及扫描 PDF 的失败类别保持明确。"""
    text = "# 制度\r\n差旅报销" + "规定" * 700 + "\n## 审批\n负责人审批。"
    parsed = parse_knowledge(text.encode(), "text/markdown")
    chunks = chunk_knowledge(parsed, 300, 50)
    assert len(chunks) > 3
    for chunk in chunks:
        assert chunk["content"] == parsed.text[chunk["start_offset"] : chunk["end_offset"]]
        assert len(chunk["content"]) <= 300
    assert chunks[-1]["heading"] == "审批"
    document = Document()
    document.add_heading("报销流程", 1)
    document.add_paragraph("先填写申请")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "金额", "五千元"
    output = io.BytesIO()
    document.save(output)
    parsed = parse_knowledge(output.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    assert "金额 | 五千元" in parsed.text and parsed.blocks[-1]["heading"] == "报销流程"
    assert all(block["page"] is None for block in parsed.blocks)
    writer, output = PdfWriter(), io.BytesIO()
    writer.add_blank_page(width=300, height=300)
    writer.write(output)
    with pytest.raises(KnowledgeProcessingError) as failure:
        parse_knowledge(output.getvalue(), "application/pdf")
    assert failure.value.code == KnowledgeFailure.OCR_REQUIRED
    parsed = asyncio.run(parse_knowledge_isolated("中文子进程解析".encode(), "text/plain"))
    assert parsed.text == "中文子进程解析"


def test_fixed_chinese_evaluation_permissions_citations_and_budgets(tmp_path, monkeypatch) -> None:
    """先验固定中文集达到 Recall@3、引用精确和零越权/无答案误命中阈值。"""
    monkeypatch.setattr(get_config(), "ARTIFACT_STORAGE_DIR", str(tmp_path / "files"))

    async def exercise():
        """使用真实上传和 worker 构建 SQLite FTS5，并验证完整管理接口。"""
        async with _database(tmp_path) as sessions, _http_platform(sessions) as (client, headers):
            alice, bob = headers
            kb, secret = await _create_kb(client, alice), await _create_kb(client, bob)
            documents = {}
            for sample in EVALUATION["documents"]:
                target, actor = (kb, alice) if sample["owner"] == "alice" else (secret, bob)
                documents[sample["name"]] = await _upload(client, actor, target, sample["name"], sample["content"].encode())
            assert (await _search(client, alice, kb["id"], "差旅报销"))["no_answer"]
            await _drain(sessions)
            correct = 0
            for question in EVALUATION["questions"]:
                result = await _search(client, alice, kb["id"], question["query"], top_k=3)
                assert any(hit["filename"] == question["expected_document"] and question["expected_text"] in hit["content"] for hit in result["hits"]), question
                correct += 1
                async with sessions() as db:
                    for hit in result["hits"]:
                        chunk = await db.get(KnowledgeChunk, hit["chunk_id"])
                        version = await db.get(KnowledgeDocumentVersion, chunk.document_version_id)
                        assert hit["content"] == version.extracted_text[hit["start_offset"] : hit["end_offset"]]
                        assert (await read_knowledge_citation(db, 1, kb["id"], hit["chunk_id"]))["content"] == hit["content"]
            assert correct / len(EVALUATION["questions"]) >= EVALUATION["thresholds"]["keyword_recall_at_3"]
            for query in EVALUATION["unanswerable"]:
                assert (await _search(client, alice, kb["id"], query))["no_answer"]
            assert (await _search(client, alice, kb["id"], EVALUATION["permission_query"]))["no_answer"]
            assert (await client.get(f"/api/v1/knowledge-bases/{kb['id']}", headers=bob)).status_code == 404
            shared = await client.post(
                f"/api/v1/knowledge-bases/{kb['id']}/shares",
                headers=alice,
                json={
                    "user_id": 2,
                },
            )
            assert shared.status_code == 200
            result = await _search(client, bob, kb["id"], "差旅报销", top_k=1, max_bytes=512)
            assert len(result["hits"]) == 1 and result["byte_count"] <= 512
            citation = result["hits"][0]["chunk_id"]
            assert (
                await client.post(
                    f"/api/v1/knowledge-bases/{kb['id']}/rebuild",
                    headers=bob,
                    json={
                        "expected_revision": kb["revision"],
                    },
                )
            ).status_code == 404
            assert (await client.delete(f"/api/v1/knowledge-bases/{kb['id']}/shares/2", headers=alice)).status_code == 200
            assert (await client.get(f"/api/v1/knowledge-bases/{kb['id']}/citations/{citation}", headers=bob)).status_code == 404
            assert (
                await client.post(
                    f"/api/v1/knowledge-bases/{kb['id']}/search",
                    headers=bob,
                    json={
                        "query": "报销",
                    },
                )
            ).status_code == 404

    asyncio.run(exercise())


def test_index_update_dedup_failure_retry_delete_and_history(tmp_path, monkeypatch) -> None:
    """更新原子切代、哈希去重、失败保留旧代、旧引用与删除即时失效。"""
    monkeypatch.setattr(get_config(), "ARTIFACT_STORAGE_DIR", str(tmp_path / "files"))

    async def exercise():
        """同时检查文件计数、租约释放及删除后物理清理。"""
        async with _database(tmp_path) as sessions, _http_platform(sessions) as (client, headers):
            owner = headers[0]
            kb = await _create_kb(client, owner)
            first = await _upload(client, owner, kb, "规则.txt", "报销期限为十五天。".encode())
            await _drain(sessions)
            old_hit = (await _search(client, owner, kb["id"], "报销期限"))["hits"][0]
            duplicate = await _upload(client, owner, kb, "规则.txt", "报销期限为十五天。".encode())
            assert duplicate["deduplicated"] and duplicate["job_id"] is None
            async with sessions() as db:
                assert await db.scalar(select(func.count()).select_from(Artifact)) == 1
            document_id = first["document"]["id"]
            changed = await _upload(client, owner, kb, "规则.txt", "报销期限为三十天。".encode(), document_id=document_id)
            assert "十五天" in (await _search(client, owner, kb["id"], "报销期限"))["hits"][0]["content"]
            await _drain(sessions)
            new_hit = (await _search(client, owner, kb["id"], "报销期限"))["hits"][0]
            assert new_hit["document_version"] == 2 and "三十天" in new_hit["content"]
            async with sessions() as db:
                old = await read_knowledge_citation(db, 1, kb["id"], old_hit["chunk_id"])
                assert "十五天" in old["content"]
            broken = await _upload(client, owner, kb, "规则.txt", "报销期限为四十天。".encode(), document_id=document_id)

            async def unavailable_parser(*args):
                """模拟合法上传后解析子进程失败，旧索引应持续提供服务。"""
                raise KnowledgeProcessingError(KnowledgeFailure.PARSE_FAILED)

            with monkeypatch.context() as parser_patch:
                parser_patch.setattr(knowledge_jobs, "parse_knowledge_isolated", unavailable_parser)
                await _drain(sessions)
            state = (await client.get(f"/api/v1/knowledge-bases/jobs/{broken['job_id']}", headers=owner)).json()["data"]
            assert state["state"] == KnowledgeJobState.FAILED and state["failure_code"] == KnowledgeFailure.PARSE_FAILED
            assert "lease_token" not in state
            assert (await _search(client, owner, kb["id"], "报销期限"))["hits"][0]["index_id"] == new_hit["index_id"]
            retry = await client.post(f"/api/v1/knowledge-bases/jobs/{broken['job_id']}/retry?expected_attempts=1", headers=owner)
            assert retry.status_code == 200
            await _drain(sessions)
            assert (await client.get(f"/api/v1/knowledge-bases/jobs/{broken['job_id']}", headers=owner)).json()["data"]["attempts"] == 2
            removed = await client.delete(f"/api/v1/knowledge-bases/{kb['id']}/documents/{document_id}?expected_revision={kb['revision']}", headers=owner)
            assert removed.status_code == 200, removed.text
            assert (await _search(client, owner, kb["id"], "报销期限"))["no_answer"]
            assert (await client.get(f"/api/v1/knowledge-bases/{kb['id']}/citations/{old_hit['chunk_id']}", headers=owner)).status_code == 404
            await _drain(sessions)
            assert await prune_deleted_knowledge_blobs(sessions) == 3
            async with sessions() as db:
                assert await db.scalar(select(func.count()).select_from(ToolExecutionLease)) == 0
                assert (await db.get(KnowledgeIndex, old_hit["index_id"])).state == KnowledgeIndexState.READY
                assert (await db.get(KnowledgeJob, changed["job_id"])).state == KnowledgeJobState.COMPLETED

    asyncio.run(exercise())


def test_cancel_expired_lease_and_superseded_job(tmp_path, monkeypatch) -> None:
    """排队取消、过期租约重试、旧代超越及最大尝试次数有界且不覆盖旧索引。"""
    monkeypatch.setattr(get_config(), "ARTIFACT_STORAGE_DIR", str(tmp_path / "files"))

    async def exercise():
        """持久化模拟进程失联并经正式领取入口恢复。"""
        async with _database(tmp_path) as sessions, _http_platform(sessions) as (client, headers):
            owner = headers[0]
            kb = await _create_kb(client, owner)
            first = await _upload(client, owner, kb, "规则.txt", "知识租约恢复验证。".encode())
            assert (await client.post(f"/api/v1/knowledge-bases/jobs/{first['job_id']}/cancel", headers=owner)).status_code == 200
            await _drain(sessions)
            assert (await client.get(f"/api/v1/knowledge-bases/jobs/{first['job_id']}", headers=owner)).json()["data"]["state"] == KnowledgeJobState.CANCELLED
            rebuilt = await client.post(
                f"/api/v1/knowledge-bases/{kb['id']}/rebuild",
                headers=owner,
                json={
                    "expected_revision": kb["revision"],
                },
            )
            assert rebuilt.status_code == 202
            target = rebuilt.json()["data"]
            kb["revision"] = target["revision"]
            async with sessions.begin() as db:
                job = await db.get(KnowledgeJob, target["job_id"])
                job.state, job.attempts, job.lease_token = KnowledgeJobState.PARSING, 1, "lost-host"
                job.lease_expires_at = shanghai_now(naive=True) - timedelta(seconds=1)
            await _drain(sessions)
            state = (await client.get(f"/api/v1/knowledge-bases/jobs/{target['job_id']}", headers=owner)).json()["data"]
            assert state["state"] == KnowledgeJobState.COMPLETED and state["attempts"] == 2
            assert not (await _search(client, owner, kb["id"], "知识租约恢复"))["no_answer"]

    asyncio.run(exercise())


@pytest.mark.parametrize("invalid", [[[0.0, 0.0]], [[float("nan"), 1]], [[True, 1]], [[1]], [], [[1, 2], [3, 4]]])
def test_embedding_rejects_invalid_vectors(invalid) -> None:
    """非有限、零范数、布尔、数量及维度不匹配全部拒绝。"""
    with pytest.raises(KnowledgeProcessingError):
        normalize_vectors(invalid, 1, 2)


def test_embedding_http_protocol_errors_and_shape() -> None:
    """独立适配验证真实 HTTP 形状、无截断、限流、鉴权及超时脱敏。"""
    model = ModelCatalog(id=2, external_id="embeddinggemma")
    provider = ProviderConnection(kind=ProviderKind.OLLAMA, base_url="http://embedding.test/v1", timeout_seconds=3)

    async def exercise():
        """模拟最底层 HTTP，保持正式响应解析与向量校验。"""
        for status, expected in [
            (401, KnowledgeFailure.AUTHENTICATION),
            (429, KnowledgeFailure.RATE_LIMIT),
            (500, KnowledgeFailure.UPSTREAM),
        ]:

            async def fail(request):
                """错误正文含敏感文本，不能流入公开异常。"""
                return httpx.Response(status, text="secret upstream credential")

            async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as client:
                with pytest.raises(KnowledgeProcessingError) as failure:
                    await embed_texts(model, provider, ["查询"], dimensions=2, client=client)
                assert failure.value.code == expected and "secret" not in str(failure.value)

        async def success(request):
            """检查 Ollama 嵌入协议与禁用静默截断。"""
            payload = json.loads(request.content)
            assert request.url.path == "/api/embed" and payload["truncate"] is False
            return httpx.Response(
                200,
                json={
                    "embeddings": [[3, 4]],
                    "prompt_eval_count": 2,
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(success)) as client:
            result = await embed_texts(model, provider, ["查询"], dimensions=2, client=client)
        assert result.vectors == [[0.6, 0.8]] and result.tokens == 2

        async def timeout(request):
            """触发真实 httpx 超时类别。"""
            raise httpx.ReadTimeout("secret", request=request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(timeout)) as client:
            with pytest.raises(KnowledgeProcessingError) as failure:
                await embed_texts(model, provider, ["查询"], dimensions=2, client=client)
            assert failure.value.code == KnowledgeFailure.TIMEOUT

    asyncio.run(exercise())


def test_hybrid_fixed_space_budget_and_revocation_during_embedding(tmp_path, monkeypatch) -> None:
    """混合召回绑定固定模型空间，预算拒绝保留旧代，嵌入等待时撤权不泄漏结果。"""
    monkeypatch.setattr(get_config(), "ARTIFACT_STORAGE_DIR", str(tmp_path / "files"))

    async def fake_embedding(model, provider, texts, *, dimensions, timeout_limit=None):
        """受控单位向量只测试融合和事务，不能当作真实上游验收。"""
        return EmbeddingResult([[1.0, 0.0] for _ in texts], len(texts), None)

    monkeypatch.setattr(knowledge_jobs, "embed_texts", fake_embedding)
    monkeypatch.setattr(knowledge_service, "embed_texts", fake_embedding)

    async def exercise():
        """分别核对成本保护、共享撤销与模型身份变化。"""
        async with _database(tmp_path) as sessions, _http_platform(sessions) as (client, headers):
            alice, bob = headers
            await _seed_models(sessions)
            kb = await _create_kb(client, alice, search_mode="hybrid", embedding_model_id=2)
            await _upload(client, alice, kb, "制度.txt", "差旅报销提交期限为十五个工作日。".encode())
            await _drain(sessions)
            result = await _search(client, alice, kb["id"], "差旅报销期限", rerank="coverage")
            assert len(result["hits"]) == 1
            old_index = result["hits"][0]["index_id"]
            with monkeypatch.context() as backend:
                backend.setattr(get_config(), "KNOWLEDGE_VECTOR_BACKEND", "pgvector")
                response = await client.post(f"/api/v1/knowledge-bases/{kb['id']}/search", headers=alice, json=dict(query="差旅报销期限"))
                assert response.status_code == 409
                assert "vector_backend_unavailable" in response.json()["message"]
            assert (
                await client.post(
                    f"/api/v1/knowledge-bases/{kb['id']}/shares",
                    headers=alice,
                    json={
                        "user_id": 2,
                    },
                )
            ).status_code == 200
            started, continue_embedding = asyncio.Event(), asyncio.Event()

            async def waiting(model, provider, texts, *, dimensions, timeout_limit=None):
                """模拟远端等待，允许中途撤销知识库授权。"""
                started.set()
                await continue_embedding.wait()
                return await fake_embedding(model, provider, texts, dimensions=dimensions)

            monkeypatch.setattr(knowledge_service, "embed_texts", waiting)
            pending = asyncio.create_task(search_knowledge(sessions, 2, [old_index], KnowledgeSearchIn(query="报销")))
            await started.wait()
            assert (await client.delete(f"/api/v1/knowledge-bases/{kb['id']}/shares/2", headers=alice)).status_code == 200
            continue_embedding.set()
            assert (await pending)["no_answer"]
            monkeypatch.setattr(knowledge_service, "embed_texts", fake_embedding)
            async with sessions.begin() as db:
                (await db.get(ModelCatalog, 2)).external_id = "other-space"
            changed = await client.put(
                f"/api/v1/knowledge-bases/{kb['id']}",
                headers=alice,
                json={
                    "name": "预算不足",
                    "expected_revision": kb["revision"],
                    "search_mode": "hybrid",
                    "embedding_model_id": 2,
                    "embedding_token_budget": 1,
                },
            )
            assert changed.status_code == 200, changed.text
            await _drain(sessions)
            state = (await client.get(f"/api/v1/knowledge-bases/jobs/{changed.json()['data']['job_id']}", headers=alice)).json()["data"]
            assert state["failure_code"] == KnowledgeFailure.BUDGET_EXCEEDED
            assert (await _search(client, alice, kb["id"], "报销", keyword_only=True))["hits"][0]["index_id"] == old_index
            failed = await client.post(
                f"/api/v1/knowledge-bases/{kb['id']}/search",
                headers=alice,
                json={
                    "query": "报销",
                },
            )
            assert failed.status_code == 409
            assert not (await _search(client, alice, kb["id"], "报销", keyword_only=True))["no_answer"]

    asyncio.run(exercise())


def test_embedding_reuses_active_generation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """部分文档变化只消耗新增嵌入并保留原文。"""
    monkeypatch.setattr(get_config(), "ARTIFACT_STORAGE_DIR", str(tmp_path / "files"))
    sent = []
    chunked = []

    def record_chunking(parsed, *args):
        """记录进入分块的原文，确保未修改文档直接复制。"""
        chunked.append(parsed.text)
        return chunk_knowledge(parsed, *args)

    async def embed(_model, _provider, values, *, dimensions, timeout_limit=None):
        """记录每次上游请求的内容并返回受控单位向量。"""
        assert dimensions == 2
        assert all(0 < len(value.encode()) <= MAX_EMBEDDING_INPUT_BYTES for value in values)
        sent.extend(values)
        return EmbeddingResult([[1.0, 0.0] for _ in values], len(values), None)

    monkeypatch.setattr(knowledge_jobs, "embed_texts", embed)
    monkeypatch.setattr(knowledge_jobs, "chunk_knowledge", record_chunking)

    async def exercise() -> None:
        """用真实上传、索引、预算与检索路径完成多代构建。"""
        async with _database(tmp_path) as sessions, _http_platform(sessions) as (client, (owner, _)):
            await _seed_models(sessions)
            kb = await _create_kb(client, owner, search_mode="hybrid", embedding_model_id=2)
            original = "仓库同一条记录提醒：" + "货" * 1900 + "尾部证据"
            first = await _upload(client, owner, kb, "shipping.csv", f"物料\n{original}\n".encode())
            await _drain(sessions)
            first_job = (await client.get(f"/api/v1/knowledge-bases/jobs/{first['job_id']}", headers=owner)).json()["data"]
            assert first_job["state"] == "completed", first_job
            assert len(sent) == 1 and "尾部证据" in sent[0]
            async with sessions() as db:
                saved = await db.scalar(select(KnowledgeChunk).where(KnowledgeChunk.index_id == first_job["index_id"]))
                assert original in saved.content and saved.embedding == [1.0, 0.0]
            sent.clear()
            second = await _upload(client, owner, kb, "notes.txt", "供应商人工确认送货日期。".encode())
            await _drain(sessions)
            second_job = (await client.get(f"/api/v1/knowledge-bases/jobs/{second['job_id']}", headers=owner)).json()["data"]
            assert second_job["state"] == "completed" and second_job["progress"][-1]["embedding_reused_chunks"] == 1
            assert len(sent) == 1 and "供应商" in sent[0]
            assert second_job["embedding_tokens"] == 1 and second_job["reserved_tokens"] == len(sent[0].encode())
            sent.clear()
            chunked.clear()
            third = await _upload(
                client,
                owner,
                kb,
                "notes.txt",
                "供应商改为周三送货。".encode(),
                document_id=second["document"]["id"],
            )
            await _drain(sessions)
            third_job = (await client.get(f"/api/v1/knowledge-bases/jobs/{third['job_id']}", headers=owner)).json()["data"]
            assert third_job["state"] == "completed"
            assert third_job["progress"][-1]["reused_documents"] == third_job["progress"][-1]["reused_chunks"] == 1
            assert len(sent) == len(chunked) == 1 and "周三" in sent[0] and "周三" in chunked[0]
            for index_id in (first_job["index_id"], third_job["index_id"]):
                async with sessions() as db:
                    preserved = await db.scalar(
                        select(KnowledgeChunk).where(
                            KnowledgeChunk.index_id == index_id,
                            KnowledgeChunk.document_id == first["document"]["id"],
                        )
                    )
                    assert preserved.document_version_id == saved.document_version_id
                    assert preserved.content == saved.content and preserved.source_locator == saved.source_locator

    asyncio.run(exercise())


def test_keyword_floor_and_opt_in_model_rerank(tmp_path, monkeypatch) -> None:
    """关键词过滤在融合前生效，模型重排只接受当前候选的完整排列。"""
    monkeypatch.setattr(get_config(), "ARTIFACT_STORAGE_DIR", str(tmp_path / "files"))
    config = get_config().model_copy(update={
        "KNOWLEDGE_KEYWORD_MIN_COVERAGE": 0.5,
        "KNOWLEDGE_RERANK_MODEL_ID": 1,
        "KNOWLEDGE_PDF_OCR_DPI": 144,
    })
    calls = []

    def chat_model(*_args, **_options):
        """受控模型记录调用并逆序重排两条证据。"""
        calls.append(True)
        return FakeMessagesListChatModel(responses=[AIMessage(content='{"order":[1,0]}')])

    monkeypatch.setattr(knowledge_rerank, "build_chat_model", chat_model)

    def injected_config():
        """为知识 API 提供与进程默认值独立的部署配置。"""
        return config

    async def exercise():
        """从真实 API 验证默认召回以及显式重排返回的原文引用。"""
        async with _database(tmp_path) as sessions, _http_platform(sessions) as (client, (owner, _)):
            app.dependency_overrides[deployment_config] = injected_config
            await _seed_models(sessions)
            kb = await _create_kb(client, owner)
            for title, content in (("weak.txt", "refund"), ("one.txt", "refund april sales"), ("two.txt", "refund april amount explanation")):
                await _upload(client, owner, kb, title, content.encode())
            await _drain(sessions)
            async with sessions() as db:
                index_id = await db.scalar(select(KnowledgeBase.active_index_id).where(KnowledgeBase.id == kb["id"]))
                index = await db.get(KnowledgeIndex, index_id)
                assert index.configuration["pdf_runtime"]["dpi"] == 144
            query = "refund april sales amount"
            original = (await _search(client, owner, kb["id"], query))["hits"]
            assert not calls
            assert {hit["filename"] for hit in original} == {"one.txt", "two.txt"}
            reranked = (await _search(client, owner, kb["id"], query, rerank="model"))["hits"]
            assert len(calls) == 1 and reranked == original[::-1]

    asyncio.run(exercise())


def test_long_retrieval_explanation_preserves_source() -> None:
    """只截断传给嵌入供应商的解释，保留用于引用的原文及完整解释。"""
    original = "仓" * 2600
    full = original + "\n检索解释：" + "库" * 300
    chunk = KnowledgeChunk(content=original, retrieval_text=full)
    parts, truncated = knowledge_jobs._embedding_input_parts(chunk)
    assert truncated and len(parts) == 1 and parts[0].startswith(original)
    assert len(parts[0].encode()) <= MAX_EMBEDDING_INPUT_BYTES
    assert chunk.content == original and chunk.retrieval_text == full

    long_original = "仓" * 2900 + "尾部证据"
    parts, truncated = knowledge_jobs._embedding_input_parts(KnowledgeChunk(content=long_original))
    assert not truncated and len(parts) == 2
    assert all(len(part.encode()) <= MAX_EMBEDDING_INPUT_BYTES for part in parts)
    assert "".join(parts) == long_original


class KnowledgeModel(FakeMessagesListChatModel):
    """通过真实运行图调用已注册知识检索工具。"""

    def bind_tools(self, tools, *, tool_choice=None, **kwargs):
        """接收正式 Registry 工具并保持预定消息序列。"""
        return self


def test_agent_shared_permissions_run_snapshot_and_retrieval_audit(tmp_path, monkeypatch) -> None:
    """共享 Agent 不共享知识库；显式授权后固定代、记录审计且 SSE 不含原文。"""
    monkeypatch.setattr(get_config(), "ARTIFACT_STORAGE_DIR", str(tmp_path / "files"))

    async def exercise():
        """用正式会话接口和 DeepAgents 执行器验证授权与检索闭环。"""
        async with _database(tmp_path) as sessions, _http_platform(sessions) as (client, headers):
            alice, bob = headers
            await _seed_models(sessions)
            kb = await _create_kb(client, alice)
            await _upload(client, alice, kb, "制度.txt", "报销机密期限为十五个工作日。".encode())
            await _drain(sessions)
            created = await client.post(
                "/api/v1/agents",
                headers=alice,
                json={
                    "name": "知识助手",
                    "default_model_id": 1,
                    "knowledge_base_ids": [kb["id"]],
                },
            )
            assert created.status_code == 201, created.text
            agent_id = created.json()["data"]["id"]
            assert created.json()["data"]["knowledge_base_ids"] == [kb["id"]]
            assert (
                await client.post(
                    f"/api/v1/agents/{agent_id}/shares",
                    headers=alice,
                    json={
                        "user_id": 2,
                    },
                )
            ).status_code == 200
            session = await client.post(
                f"/api/v1/agents/{agent_id}/sessions",
                headers=bob,
                json={
                    "title": "检索验证",
                },
            )
            assert session.status_code == 201
            base = f"/api/v1/agents/{agent_id}/sessions/{session.json()['data']['id']}"
            submitted = await submit_agent_run(
                client,
                f"{base}/runs",
                headers=bob,
                json={
                    "input_text": "报销期限？",
                    "request_key": "knowledge-no-access",
                },
            )
            assert submitted.status_code == 201, submitted.text
            run_id = submitted.json()["data"]["id"]
            async with sessions.begin() as db:
                run = await claim_run(db, run_id)
            async with sessions() as db:
                tools, _ = await make_worker_tool_resolver(sessions)(db, run)
                assert "search_knowledge_base" not in {tool.name for tool in tools}
                assert not (await db.scalars(select(RunKnowledgeBase).where(RunKnowledgeBase.run_id == run_id))).all()
            from app.services.runs.run_manager import fail_run

            async with sessions.begin() as db:
                await fail_run(db, run_id, run.lease_token, "runtime_error")
            assert (
                await client.post(
                    f"/api/v1/knowledge-bases/{kb['id']}/shares",
                    headers=alice,
                    json={
                        "user_id": 2,
                    },
                )
            ).status_code == 200
            submitted = await submit_agent_run(
                client,
                f"{base}/runs",
                headers=bob,
                json={
                    "input_text": "报销期限？",
                    "request_key": "knowledge-allowed",
                },
            )
            assert submitted.status_code == 201, submitted.text
            run_id = submitted.json()["data"]["id"]
            old_index = (await _search(client, bob, kb["id"], "报销期限"))["hits"][0]["index_id"]
            listed = (await client.get(f"/api/v1/knowledge-bases/{kb['id']}/documents", headers=alice)).json()["data"]
            await _upload(client, alice, kb, "制度.txt", "报销机密期限改为三十个工作日。".encode(), document_id=listed[0]["id"])
            await _drain(sessions)
            assert (await _search(client, bob, kb["id"], "报销期限"))["hits"][0]["index_id"] != old_index
            model = KnowledgeModel(
                responses=[
                    AIMessage(
                        content="",
                        tool_calls=[
                            {
                                "id": "knowledge-1",
                                "name": "search_knowledge_base",
                                "args": {
                                    "query": "报销期限",
                                },
                            },
                        ],
                    ),
                    AIMessage(content="应在十五个工作日内提交，请核对返回的知识引用。"),
                ],
            )
            result = await execute_text_run(sessions, run_id, model, tmp_path / "checkpoints.db", resolve_tools=make_worker_tool_resolver(sessions))
            assert result.state == "completed", result.failure_code
            async with sessions() as db:
                audit = await db.scalar(select(KnowledgeRetrieval).where(KnowledgeRetrieval.run_id == run_id))
                assert audit.hit_count == 1 and audit.references[0]["knowledge_base_id"] == kb["id"]
                assert audit.references[0]["index_id"] == old_index and audit.references[0]["document_version"] == 1
                assert "报销" not in audit.query_hash and "content" not in json.dumps(audit.references)
            audit_api = await client.get(f"/api/v1/runs/{run_id}/knowledge-retrievals", headers=bob)
            assert audit_api.status_code == 200 and audit_api.json()["data"][0]["hit_count"] == 1
            assert "报销机密" not in audit_api.text
            assert (await client.get(f"/api/v1/runs/{run_id}/knowledge-retrievals", headers=alice)).status_code == 404
            snapshot = (await client.get(f"/api/v1/runs/{run_id}/ag-ui/snapshot", headers=bob)).json()["data"]
            tool_events = [frame["event"] for frame in snapshot["events"] if frame["event"]["type"].startswith("TOOL_CALL_")]
            assert tool_events and "报销机密" not in json.dumps(tool_events, ensure_ascii=False)
            pending = await submit_agent_run(
                client,
                f"{base}/runs",
                headers=bob,
                json={
                    "input_text": "报销期限？",
                    "request_key": "knowledge-revoked",
                },
            )
            assert pending.status_code == 201
            pending_id = pending.json()["data"]["id"]
            assert (await client.delete(f"/api/v1/knowledge-bases/{kb['id']}/shares/2", headers=alice)).status_code == 200
            snapshot = (await client.get(f"/api/v1/runs/{pending_id}/ag-ui/snapshot", headers=bob)).json()["data"]
            assert snapshot["run"]["state"] == "cancelled"

    asyncio.run(exercise())


@pytest.mark.parametrize("has_successful_turn", [True, False])
def test_knowledge_no_hit_timeout_does_not_poison_following_turn(tmp_path, monkeypatch, has_successful_turn: bool) -> None:
    """真实知识检索无命中后模型超时，已有或没有成功历史时后续两轮均可继续且不重放失败轮次。"""
    monkeypatch.setattr(get_config(), "ARTIFACT_STORAGE_DIR", str(tmp_path / "files"))
    observations = []

    class NoHitTimeoutModel(KnowledgeModel):
        """让正式知识工具先返回无命中，再触发真实模型调用时限。"""

        async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
            """确认工具正常返回无命中后挂起模型，由正式执行器取消。"""
            if isinstance(messages[-1], ToolMessage):
                envelope = json.loads(messages[-1].content.splitlines()[1])
                assert envelope["source"] == "knowledge"
                result = envelope["content"]
                assert result["no_answer"] is True and not result["hits"]
                observations.append("no_hit_then_timeout")
                await asyncio.Event().wait()
            return await super()._agenerate(messages, stop=stop, run_manager=run_manager, **kwargs)

    class FollowupModel(KnowledgeModel):
        """核对恢复只保留成功历史，不携带失败输入或重放工具。"""

        async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
            """检查旧检查点上下文后通过正常模型接口回答新问题。"""
            history = "\n".join(str(message.content) for message in messages)
            assert "郭嘉在三国的地位" not in history
            assert "此前被检查点阻断" not in history
            assert ("十五个工作日" in history) is has_successful_turn
            observations.append("followup")
            return await super()._agenerate(messages, stop=stop, run_manager=run_manager, **kwargs)

    async def exercise():
        """通过正式上传、索引、会话提交、工具解析和检查点链路复现本地故障。"""
        async with _database(tmp_path) as sessions, _http_platform(sessions) as (client, headers):
            owner = headers[0]
            await _seed_models(sessions)
            kb = await _create_kb(client, owner)
            await _upload(client, owner, kb, "制度.txt", "报销期限为十五个工作日。".encode())
            await _drain(sessions)
            created = await client.post(
                "/api/v1/agents",
                headers=owner,
                json={
                    "name": "知识恢复验证",
                    "default_model_id": 1,
                    "knowledge_base_ids": [kb["id"]],
                },
            )
            assert created.status_code == 201, created.text
            agent_id = created.json()["data"]["id"]
            session = await client.post(
                f"/api/v1/agents/{agent_id}/sessions",
                headers=owner,
                json={
                    "title": "知识无命中超时恢复",
                },
            )
            assert session.status_code == 201, session.text
            base = f"/api/v1/agents/{agent_id}/sessions/{session.json()['data']['id']}"
            checkpoint = tmp_path / "checkpoints.db"
            resolver = make_worker_tool_resolver(sessions)

            async def submit(text: str, key: str) -> str:
                """用独立幂等键提交同一会话的新轮次。"""
                response = await submit_agent_run(
                    client,
                    f"{base}/runs",
                    headers=owner,
                    json={
                        "input_text": text,
                        "request_key": key,
                    },
                )
                assert response.status_code == 201, response.text
                return response.json()["data"]["id"]

            def search_response(query: str) -> AIMessage:
                """构造模型发出的知识检索调用，执行仍由正式工具完成。"""
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "knowledge-search",
                            "name": "search_knowledge_base",
                            "args": {
                                "query": query,
                            },
                        },
                    ],
                )

            if has_successful_turn:
                successful_id = await submit("报销期限？", "knowledge-hit")
                successful = await execute_text_run(
                    sessions,
                    successful_id,
                    KnowledgeModel(responses=[search_response("报销期限"), AIMessage(content="报销期限为十五个工作日。")]),
                    checkpoint,
                    resolve_tools=resolver,
                )
                assert successful.state == RunState.COMPLETED, successful.failure_code
                async with sessions() as db:
                    audit = await db.scalar(select(KnowledgeRetrieval).where(KnowledgeRetrieval.run_id == successful_id))
                    assert audit.hit_count == 1
            failed_id = await submit("郭嘉在三国的地位？", "knowledge-no-hit-timeout")
            async with sessions.begin() as db:
                run = await db.get(AgentRun, failed_id)
                run.model_timeout_seconds = 1
            failed = await execute_text_run(
                sessions,
                failed_id,
                NoHitTimeoutModel(responses=[search_response("郭嘉在三国的地位")]),
                checkpoint,
                resolve_tools=resolver,
            )
            assert failed.state == RunState.TIMED_OUT and failed.failure_code == RunTimeoutReason.MODEL
            assert failed.model_call_count == 2 and failed.tool_call_count == 1
            rejected_id = await submit("此前被检查点阻断的提问", "knowledge-previously-blocked")
            async with sessions.begin() as db:
                rejected = await claim_run(db, rejected_id)
                await fail_run(db, rejected_id, rejected.lease_token, "checkpoint_mismatch")
            for index, text in enumerate(("你好", "继续聊聊")):
                run_id = await submit(text, f"knowledge-followup-{index}")
                recovered = await execute_text_run(
                    sessions,
                    run_id,
                    FollowupModel(responses=[AIMessage(content="你好，我们可以继续交流。")]),
                    checkpoint,
                    resolve_tools=resolver,
                )
                assert recovered.state == RunState.COMPLETED, recovered.failure_code
                assert recovered.model_call_count == 1 and recovered.tool_call_count == 0
            assert observations == ["no_hit_then_timeout", "followup", "followup"]
            async with sessions() as db:
                stored = await db.get(AgentRun, failed_id)
                assert stored.state == RunState.TIMED_OUT and stored.failure_code == RunTimeoutReason.MODEL
                events = (await db.scalars(select(AgentRunEvent).where(AgentRunEvent.run_id == failed_id))).all()
                tool_events = [event for event in events if event.event_type in (RunEventType.TOOL_STARTED, RunEventType.TOOL_COMPLETED)]
                assert len(tool_events) == 2 and all(event.tool_name == "search_knowledge_base" for event in tool_events)
                audit = await db.scalar(select(KnowledgeRetrieval).where(KnowledgeRetrieval.run_id == failed_id))
                assert audit.hit_count == 0

    asyncio.run(exercise())


def test_gemini_embedding_batch_contract(monkeypatch) -> None:
    """核对 Gemini 请求顺序、凭据头、归一化向量和未知用量。"""
    from app.services.models import embedding_adapter

    monkeypatch.setattr(embedding_adapter, "provider_request_headers", lambda _: dict({"x-goog-api-key": "test-key"}))
    provider = ProviderConnection(kind=ProviderKind.GEMINI, base_url="https://gemini.test", api_version="v1beta", timeout_seconds=3)
    model = ModelCatalog(id=2, external_id="gemini-embedding-001")

    def respond(request: httpx.Request) -> httpx.Response:
        """模拟官方批量接口返回有序向量。"""
        assert request.url.path == "/v1beta/models/gemini-embedding-001:batchEmbedContents"
        assert request.url.query == b"" and request.headers["x-goog-api-key"] == "test-key"
        records = json.loads(request.content)["requests"]
        assert [row["model"] for row in records] == ["models/gemini-embedding-001"] * 2
        assert [row["content"]["parts"][0]["text"] for row in records] == ["手册甲", "手册乙"]
        return httpx.Response(200, json=dict(embeddings=[dict(values=[3, 4]), dict(values=[0, 1])]))

    async def exercise() -> None:
        """在正式适配器中走完 HTTP 与向量校验。"""
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            result = await embed_texts(model, provider, ["手册甲", "手册乙"], dimensions=2, client=client)
        assert result.vectors == [[0.6, 0.8], [0, 1]]
        assert result.tokens is None and result.cost is None

    asyncio.run(exercise())


def test_bedrock_embedding_uses_titan_protocol_and_reports_tokens(monkeypatch) -> None:
    """用实际 Boto 客户端校验 Titan V2 请求参数和用量归并。"""
    import io
    from decimal import Decimal

    from boto3.session import Session
    from botocore.response import StreamingBody
    from botocore.stub import Stubber

    from app.services.models import embedding_adapter

    model = ModelCatalog(id=2, external_id=embedding_adapter.BEDROCK_TITAN_V2, input_price=Decimal(1))
    provider = ProviderConnection(kind=ProviderKind.BEDROCK, region="us-east-1", timeout_seconds=3)

    def session():
        """使用仅供协议测试的本地 AWS 凭据。"""
        return Session(aws_access_key_id="fixture", aws_secret_access_key="fixture")

    class FixtureSession:
        """供嵌入线程创建带参数校验的 Bedrock 客户端。"""

        def client(self, service, **kwargs):
            """把 InvokeModel 请求接到 SDK 的 Stubber。"""
            bedrock = session().client(service, **kwargs)
            stubber = Stubber(bedrock)
            text, token_count = samples.pop(0)
            assert kwargs["region_name"] == "us-east-1"
            encoded = json.dumps(dict(embedding=[1] * 1024, inputTextTokenCount=token_count)).encode()
            stubber.add_response(
                "invoke_model",
                dict(body=StreamingBody(io.BytesIO(encoded), len(encoded)), contentType="application/json"),
                dict(
                    modelId=model.external_id,
                    contentType="application/json",
                    accept="application/json",
                    body=json.dumps(dict(inputText=text, dimensions=1024, normalize=True)),
                ),
            )
            stubber.activate()
            return bedrock

    samples = [("文档甲", 4), ("文档乙", 5)]
    monkeypatch.setattr(embedding_adapter, "Session", FixtureSession)
    result = asyncio.run(embed_texts(model, provider, ["文档甲", "文档乙"], dimensions=1024))
    assert len(result.vectors) == 2 and len(result.vectors[0]) == 1024 and not samples
    assert result.tokens == 9 and result.cost == Decimal("0.000009")
