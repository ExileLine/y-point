# -*- coding: utf-8 -*-
# @Time    : 2026-11-03 11:47:27
# @Author  : yangyuexiong
# @File    : knowledge_backend.py

"""跨数据库原生全文检索、中文稳定词项及可替换向量距离计算。"""

import json
import math
import re
import unicodedata

from sqlalchemy import bindparam, delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_config
from app.core.enums import KnowledgeFailure, KnowledgeVectorBackend
from app.models.knowledge.knowledge import KnowledgeChunk, KnowledgeDocument
from app.services.knowledge.knowledge_parser import KnowledgeProcessingError


def knowledge_tokens(content: str) -> list[str]:
    """中文按字符二元切分，词项编码避免各后端最小词长及停用词差异。"""
    tokens = set()
    normalized = unicodedata.normalize("NFKC", content).casefold()
    for part in re.findall(r"[\u3400-\u9fff]+|[a-z0-9_]+", normalized):
        if "\u3400" <= part[0] <= "\u9fff":
            pieces = [part[index : index + 2] for index in range(len(part) - 1)] if len(part) > 1 else [part]
        else:
            pieces = [part]
        bounded = [piece[start : start + 32] for piece in pieces for start in range(0, len(piece), 32)]
        for piece in bounded:
            tokens.add("t" + piece.encode().hex())
    return sorted(tokens)


async def write_keyword_rows(db: AsyncSession, chunks: list[KnowledgeChunk]) -> None:
    """SQLite 在同一发布事务写入 FTS，其他后端由原生索引自动维护。"""
    if db.bind.dialect.name == "sqlite" and chunks:
        await db.execute(
            text("INSERT INTO yp_knowledge_fts (terms, index_id, chunk_id) VALUES (:terms, :index_id, :chunk_id)"),
            [
                {
                    "terms": chunk.search_terms,
                    "index_id": chunk.index_id,
                    "chunk_id": chunk.id,
                }
                for chunk in chunks
            ],
        )


async def remove_keyword_rows(db: AsyncSession, index_id: int) -> None:
    """清除指定代的关键词和片段。"""
    if db.bind.dialect.name == "sqlite":
        await db.execute(
            text("DELETE FROM yp_knowledge_fts WHERE index_id = :index_id"),
            {
                "index_id": index_id,
            },
        )
    await db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.index_id == index_id))


async def remove_keyword_chunks(db: AsyncSession, chunk_ids: list[int]) -> None:
    """同事务批量清除片段与 SQLite 全文映射。"""
    if not chunk_ids:
        return
    if db.bind.dialect.name == "sqlite":
        statement = text("DELETE FROM yp_knowledge_fts WHERE chunk_id IN :ids").bindparams(bindparam("ids", expanding=True))
        await db.execute(
            statement,
            {
                "ids": chunk_ids,
            },
        )
    await db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.id.in_(chunk_ids)))


async def keyword_candidates(
    db: AsyncSession,
    index_ids: list[int],
    query: str,
    limit: int,
    *,
    min_coverage: float | None = None,
) -> list[tuple[int, float]]:
    """在已授权索引和未删除文档内执行原生全文检索，返回有界候选。"""
    terms = knowledge_tokens(query)[:128]
    if not terms or not index_ids:
        return []
    dialect = db.bind.dialect.name
    if dialect == "sqlite":
        expression = "bm25(yp_knowledge_fts)"
        source = "yp_knowledge_fts JOIN yp_knowledge_chunk c ON c.id = yp_knowledge_fts.chunk_id"
        predicate = "yp_knowledge_fts MATCH :query"
        query_value = " OR ".join(terms)
        order = "ASC"
    elif dialect == "postgresql":
        expression = "ts_rank_cd(to_tsvector('simple', c.search_terms), to_tsquery('simple', :query))"
        source = "yp_knowledge_chunk c"
        predicate = "to_tsvector('simple', c.search_terms) @@ to_tsquery('simple', :query)"
        query_value = " | ".join(terms)
        order = "DESC"
    else:
        expression = "MATCH(c.search_terms) AGAINST (:query IN BOOLEAN MODE)"
        source = "yp_knowledge_chunk c"
        predicate = f"{expression} > 0"
        query_value = " ".join(terms)
        order = "DESC"
    if min_coverage is None:
        min_coverage = get_config().KNOWLEDGE_KEYWORD_MIN_COVERAGE
    minimum_matches = math.ceil(len(terms) * min_coverage)
    coverage_clause = ""
    coverage_parameters = {}
    if minimum_matches > 1:
        search_terms = "concat(' ', c.search_terms, ' ')" if dialect == "mysql" else "' ' || c.search_terms || ' '"
        locate = "strpos" if dialect == "postgresql" else "instr"
        for position, term in enumerate(terms):
            coverage_parameters[f"term_{position}"] = f" {term} "
        counts = " + ".join(f"CASE WHEN {locate}({search_terms}, :{name}) > 0 THEN 1 ELSE 0 END" for name in coverage_parameters)
        coverage_clause = f" AND ({counts}) >= :minimum_matches"
        coverage_parameters["minimum_matches"] = minimum_matches
    statement = text(
        f"SELECT c.id, {expression} AS score FROM {source} JOIN yp_knowledge_document d ON d.id = c.document_id "
        f"WHERE c.index_id IN :index_ids AND d.is_deleted = 0 AND {predicate}{coverage_clause} ORDER BY score {order}, c.id ASC LIMIT :limit",
    ).bindparams(bindparam("index_ids", expanding=True))
    rows = (
        await db.execute(
            statement,
            {
                "query": query_value,
                "index_ids": index_ids,
                "limit": limit,
                **coverage_parameters,
            },
        )
    ).all()
    return [(int(row[0]), float(row[1])) for row in rows]


PGVECTOR_HNSW_MAX_DIMENSIONS = 2000


async def _require_pgvector(db: AsyncSession) -> None:
    """选用 pgvector 时核对 PostgreSQL 扩展是否已启用。"""
    if db.bind.dialect.name != "postgresql" or not await db.scalar(text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")):
        raise KnowledgeProcessingError(KnowledgeFailure.VECTOR_BACKEND_UNAVAILABLE)


async def _has_native_vector_column(db: AsyncSession) -> bool:
    """判断是否已为片段表安装可选的原生列。"""
    return bool(
        await db.scalar(
            text("SELECT 1 FROM pg_attribute WHERE attrelid = 'yp_knowledge_chunk'::regclass AND attname = 'embedding_vector' AND NOT attisdropped")
        )
    )


async def prepare_native_vectors(db: AsyncSession, dimensions: int) -> None:
    """在显式选择 pgvector 时，为此维度创建原生列和 HNSW 索引。"""
    await _require_pgvector(db)
    can_index = 0 < dimensions <= PGVECTOR_HNSW_MAX_DIMENSIONS
    index_name = f"ix_yp_knowledge_hnsw_{dimensions}"
    exists = await db.scalar(text("SELECT to_regclass(:name) IS NOT NULL"), {"name": index_name}) if can_index else True
    if exists and await _has_native_vector_column(db):
        return
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtext('yp_knowledge_pgvector_layout'))"))
    if not await _has_native_vector_column(db):
        await db.execute(text("ALTER TABLE yp_knowledge_chunk ADD COLUMN embedding_vector vector"))
        await db.execute(text("COMMENT ON COLUMN yp_knowledge_chunk.embedding_vector IS '可选 pgvector 原生向量，按维度建立检索索引'"))
    if can_index:
        await db.execute(
            text(
                f"CREATE INDEX IF NOT EXISTS {index_name} ON yp_knowledge_chunk USING hnsw "
                f"((embedding_vector::vector({dimensions})) vector_cosine_ops) WHERE vector_dims(embedding_vector) = {dimensions}",
            )
        )


async def write_native_vectors(db: AsyncSession, index_id: int) -> None:
    """发布事务内从同批 JSON 向量写入原生列，旧代可继续从 JSON 查询。"""
    await db.execute(
        text(
            "UPDATE yp_knowledge_chunk SET embedding_vector = CAST(CAST(embedding AS text) AS vector) "
            "WHERE index_id = :index_id AND json_typeof(embedding) = 'array'"
        ),
        {"index_id": index_id},
    )


async def _pgvector_candidates(
    db: AsyncSession,
    index_ids: list[int],
    vector: list[float],
    limit: int,
    threshold: float,
) -> list[tuple[int, float]]:
    """先取当前维度的 ANN 候选，稀疏过滤或旧代向量继续用精确距离。"""
    await _require_pgvector(db)
    native = await _has_native_vector_column(db)
    dimensions = len(vector)
    parameters = {
        "index_ids": index_ids,
        "vector": json.dumps(vector),
        "limit": limit,
    }

    async def candidates(expression: str, condition: str, *, approximate: bool = False):
        """将文档有效性和固定索引代都放入数据库候选查询。"""
        distance = f"{expression} <=> CAST(:vector AS vector)"
        order = "distance" if approximate else "distance, c.id"
        statement = text(
            f"SELECT c.id, {distance} AS distance FROM yp_knowledge_chunk c "
            "WHERE c.index_id IN :index_ids AND EXISTS ("
            "SELECT 1 FROM yp_knowledge_document d WHERE d.id = c.document_id AND d.is_deleted = 0"
            f") AND {condition} ORDER BY {order} LIMIT :limit",
        ).bindparams(bindparam("index_ids", expanding=True))
        return (await db.execute(statement, parameters)).all()

    legacy = "CAST(CAST(c.embedding AS text) AS vector)"
    if native and 0 < dimensions <= PGVECTOR_HNSW_MAX_DIMENSIONS:
        await db.execute(text("SET LOCAL hnsw.ef_search = 200"))
        await db.execute(text("SET LOCAL hnsw.iterative_scan = 'strict_order'"))
        # 在 ANN 子查询中排序并限制候选，再与已存在的文档做授权过滤会损失召回。
        native_rows = await candidates(
            f"c.embedding_vector::vector({dimensions})",
            f"vector_dims(c.embedding_vector) = {dimensions}",
            approximate=True,
        )
        if len(native_rows) >= limit:
            legacy_rows = await candidates(legacy, "c.embedding_vector IS NULL AND json_typeof(c.embedding) = 'array'")
            rows = [*native_rows, *legacy_rows]
        else:
            rows = await candidates(f"COALESCE(c.embedding_vector, {legacy})", "json_typeof(c.embedding) = 'array'")
    else:
        expression = f"COALESCE(c.embedding_vector, {legacy})" if native else legacy
        rows = await candidates(expression, "json_typeof(c.embedding) = 'array'")
    return sorted(
        [(int(row[0]), 1 - float(row[1])) for row in rows if row[1] is not None and math.isfinite(row[1]) and 1 - row[1] >= threshold],
        key=lambda item: (-item[1], item[0]),
    )[:limit]


async def vector_candidates(
    db: AsyncSession,
    index_ids: list[int],
    vector: list[float],
    limit: int,
    threshold: float,
    backend: KnowledgeVectorBackend,
) -> list[tuple[int, float]]:
    """在授权过滤后计算有界精确余弦，PostgreSQL 可显式使用 pgvector 距离。"""
    if not index_ids:
        return []
    if backend == KnowledgeVectorBackend.PGVECTOR:
        return await _pgvector_candidates(db, index_ids, vector, limit, threshold)
    rows = (
        await db.execute(
            select(KnowledgeChunk.id, KnowledgeChunk.embedding)
            .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
            .where(KnowledgeChunk.index_id.in_(index_ids), KnowledgeDocument.is_deleted == 0, KnowledgeChunk.embedding.is_not(None))
            .limit(16001),
        )
    ).all()
    if len(rows) > 16000:
        raise KnowledgeProcessingError(KnowledgeFailure.VECTOR_CANDIDATE_LIMIT)
    ranked = []
    for identifier, embedding in rows:
        if len(embedding) != len(vector):
            raise KnowledgeProcessingError(KnowledgeFailure.VECTOR_DIMENSION_MISMATCH)
        score = sum(left * right for left, right in zip(embedding, vector, strict=True))
        if math.isfinite(score) and score >= threshold:
            ranked.append((identifier, score))
    return sorted(ranked, key=lambda item: (-item[1], item[0]))[:limit]
