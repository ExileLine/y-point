# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 15:07:05
# @Author  : yangyuexiong
# @File    : benchmark_knowledge_retrieval.py

"""使用固定语料、真实模型向量与正式检索入口评估三种召回通道。"""

import argparse
import asyncio
import gzip
import hashlib
import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.enums import KnowledgeIndexState, KnowledgeSearchMode, KnowledgeVectorBackend, ModelCapability, ProviderKind
from app.core.retrieval_settings import RetrievalSettings
from app.models.identity.admin import Admin
from app.models.base import Base
from app.models.knowledge.knowledge import KnowledgeBase, KnowledgeChunk, KnowledgeDocument, KnowledgeDocumentVersion, KnowledgeIndex
from app.models.models.model_catalog import ModelCatalog
from app.models.models.provider_connection import ProviderConnection
from app.schemas.knowledge.knowledge import KnowledgeSearchIn
from app.services.models.embedding_adapter import EMBEDDING_BATCH_SIZE, EmbeddingResult, embed_texts, embedding_identity
from app.services.knowledge.knowledge import search_knowledge
from app.services.knowledge.knowledge_backend import knowledge_tokens, vector_candidates, write_keyword_rows


FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
CORPUS_PATH = FIXTURES / "knowledge-retrieval.json"
VECTORS_PATH = FIXTURES / "knowledge-retrieval-vectors.json.gz"
MODEL_NAME = "embeddinggemma:latest"
DIMENSIONS = 768
OWNER_ID = 1
TOP_K = 5
MINIMUM_SCORES = {
    "keyword": (0.89, 0.88, 0.5),
    "vector": (0.12, 0.12, 1.0),
    "hybrid": (0.89, 0.88, 0.5),
}


async def regenerate_vectors(texts: list[str], model: ModelCatalog, provider: ProviderConnection) -> None:
    """借助本地 Ollama 重建评测夹具，固定输入摘要以发现语料和向量不匹配。"""
    vectors = {}
    for offset in range(0, len(texts), EMBEDDING_BATCH_SIZE):
        batch = texts[offset : offset + EMBEDDING_BATCH_SIZE]
        result = await embed_texts(model, provider, batch, dimensions=DIMENSIONS)
        for item, vector in zip(batch, result.vectors, strict=True):
            vectors[hashlib.sha256(item.encode()).hexdigest()] = [round(value, 7) for value in vector]
    fixture = {
        "model": MODEL_NAME,
        "dimensions": DIMENSIONS,
        "vectors": vectors,
    }
    VECTORS_PATH.write_bytes(gzip.compress(json.dumps(fixture, separators=(",", ":")).encode(), mtime=0))


async def evaluate(refresh_vectors: bool) -> dict:
    """在内存数据库运行关键词、向量和混合检索，对照文档相关性标注。"""
    corpus = json.loads(CORPUS_PATH.read_text())
    questions = corpus["questions"]
    assert len(questions) >= 50 and any(not question["documents"] for question in questions)
    provider = ProviderConnection(
        id=1,
        name="Ollama",
        name_key="ollama",
        kind=ProviderKind.OLLAMA,
        base_url="http://127.0.0.1:11434",
        creator_id=OWNER_ID,
        timeout_seconds=60,
    )
    model = ModelCatalog(
        id=1,
        provider_id=provider.id,
        external_id=MODEL_NAME,
        display_name=MODEL_NAME,
        verified_capabilities=[ModelCapability.EMBEDDING],
        embedding_dimensions=DIMENSIONS,
        creator_id=OWNER_ID,
    )
    if refresh_vectors:
        await regenerate_vectors([*corpus["documents"].values(), *(question["query"] for question in questions)], model, provider)
    fixture = json.loads(gzip.decompress(VECTORS_PATH.read_bytes()))
    assert fixture["model"] == MODEL_NAME and fixture["dimensions"] == DIMENSIONS

    def vector_for(item: str) -> list[float]:
        """按精确输入摘要读取真实模型的固定向量。"""
        return fixture["vectors"][hashlib.sha256(item.encode()).hexdigest()]

    async def recorded_embedding(_model, _provider, texts, *, dimensions, timeout_limit=None):
        """从夹具返回同一嵌入响应，保证评测不依赖实时供应商。"""
        assert dimensions == DIMENSIONS
        return EmbeddingResult([vector_for(item) for item in texts], tokens=None, cost=None)

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    modes = ("keyword", "vector", "hybrid")
    scores = {mode: [] for mode in modes}
    no_answer = {mode: [] for mode in modes}
    settings = replace(RetrievalSettings.capture(), vector_backend=KnowledgeVectorBackend.EXACT)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with sessions.begin() as db:
            index = KnowledgeIndex(
                id=1,
                knowledge_base_id=1,
                revision=1,
                state=KnowledgeIndexState.READY,
                configuration={
                    "search_mode": KnowledgeSearchMode.HYBRID,
                    "embedding_identity": embedding_identity(model, provider),
                },
                document_versions=[],
            )
            db.add_all([
                Admin(id=OWNER_ID, username="retrieval-evaluation", password="unused"),
                provider,
                model,
                index,
                KnowledgeBase(id=1, owner_id=OWNER_ID, name="评测语料", active_index_id=index.id),
            ])
            names = list(corpus["documents"])
            chunks = []
            for identifier, (name, content) in enumerate(corpus["documents"].items(), 1):
                db.add(KnowledgeDocument(id=identifier, knowledge_base_id=1, filename=name))
                db.add(
                    KnowledgeDocumentVersion(
                        id=identifier,
                        document_id=identifier,
                        version=1,
                        artifact_id=f"fixture-{identifier}",
                        filename=name,
                        sha256=hashlib.sha256(content.encode()).hexdigest(),
                        byte_size=len(content.encode()),
                        media_type="text/plain",
                    ),
                )
                chunks.append(
                    KnowledgeChunk(
                        id=identifier,
                        index_id=index.id,
                        document_id=identifier,
                        document_version_id=identifier,
                        position=0,
                        content=content,
                        search_terms=" ".join(knowledge_tokens(content)),
                        start_offset=0,
                        end_offset=len(content),
                        embedding=vector_for(content),
                    ),
                )
            db.add_all(chunks)
            await db.flush()
            await write_keyword_rows(db, chunks)
        with patch("app.services.knowledge.knowledge.embed_texts", recorded_embedding):
            for question in questions:
                query = question["query"]
                expected = set(question["documents"])
                async with sessions() as db:
                    vectors = await vector_candidates(db, [index.id], vector_for(query), TOP_K, 0.7, KnowledgeVectorBackend.EXACT)
                keyword = await search_knowledge(
                    sessions,
                    OWNER_ID,
                    [index.id],
                    KnowledgeSearchIn(query=query, top_k=TOP_K, keyword_only=True),
                    settings=settings,
                )
                hybrid = await search_knowledge(sessions, OWNER_ID, [index.id], KnowledgeSearchIn(query=query, top_k=TOP_K), settings=settings)
                ranked = (
                    [hit["filename"] for hit in keyword["hits"]],
                    [names[identifier - 1] for identifier, _ in vectors],
                    [hit["filename"] for hit in hybrid["hits"]],
                )
                for mode, candidates in zip(modes, ranked, strict=True):
                    if expected:
                        positions = [rank for rank, name in enumerate(candidates, 1) if name in expected]
                        scores[mode].append((len(set(candidates) & expected) / len(expected), 1 / min(positions) if positions else 0))
                    else:
                        no_answer[mode].append(not candidates)
    finally:
        await engine.dispose()
    return {
        mode: {
            f"recall@{TOP_K}": sum(recall for recall, _ in scores[mode]) / len(scores[mode]),
            "mrr": sum(reciprocal for _, reciprocal in scores[mode]) / len(scores[mode]),
            "no_answer_accuracy": sum(no_answer[mode]) / len(no_answer[mode]),
        }
        for mode in modes
    }


def main() -> None:
    """输出可比较的检索指标，供本地复验和 CI 使用。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh-vectors", action="store_true", help="调用本地 Ollama 刷新固定语料向量")
    parser.add_argument("--check", action="store_true", help="有任一通道低于固定基线时返回非零状态")
    args = parser.parse_args()
    metrics = asyncio.run(evaluate(args.refresh_vectors))
    print(json.dumps(metrics, ensure_ascii=False, indent=2))
    if args.check:
        failed = []
        for mode, minimums in MINIMUM_SCORES.items():
            for (metric, value), minimum in zip(metrics[mode].items(), minimums, strict=True):
                if value < minimum:
                    failed.append(f"{mode}.{metric}={value:.4f} < {minimum:.4f}")
        if failed:
            raise SystemExit("\n".join(failed))


if __name__ == "__main__":
    main()
