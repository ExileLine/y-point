# @Time    : 2026-12-11 21:35:00
# @Author  : yangyuexiong
# @File    : pgvector_store.py

from typing import Any

from loguru import logger
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_PGVECTOR_READY: bool | None = None


def format_pgvector_literal(vec: list[float]) -> str:
    """将浮点向量数组格式化为 pgvector 标准字面量 '[0.1,0.2,...]'。"""
    return "[" + ",".join(f"{float(v):.8g}" for v in vec) + "]"


def is_postgres_session(db: AsyncSession) -> bool:
    """检测当前 AsyncSession 底层方言是否为 PostgreSQL。"""
    try:
        bind = db.get_bind()
        return getattr(getattr(bind, "dialect", None), "name", "") == "postgresql"
    except Exception:
        return False


async def ensure_pgvector_schema(db: AsyncSession) -> bool:
    """在 PostgreSQL 环境下幂等启用 vector 扩展并为 yp_kb_chunk 补齐 embedding_vec 列。"""
    global _PGVECTOR_READY
    if not is_postgres_session(db):
        return False
    if _PGVECTOR_READY is True:
        return True
    if _PGVECTOR_READY is False:
        return False
    try:
        async with db.begin_nested():
            await db.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            await db.execute(text("ALTER TABLE yp_kb_chunk ADD COLUMN IF NOT EXISTS embedding_vec vector"))
            await db.flush()
        _PGVECTOR_READY = True
        return True
    except Exception as exc:
        logger.warning(f"pgvector 扩展初始化失败，自动降级为 Python 余弦相似度检索: {type(exc).__name__}: {exc}")
        _PGVECTOR_READY = False
        return False


async def sync_chunk_vectors_pgvector(db: AsyncSession, chunk_vectors: list[tuple[str, list[float]]]) -> bool:
    """将已生成的分块向量批量同步写入 PostgreSQL pgvector 列（SQLite 下自动跳过）。"""
    if not chunk_vectors or not await ensure_pgvector_schema(db):
        return False
    payload_rows = [
        {"uid": chunk_uid, "vec": format_pgvector_literal(vec)}
        for chunk_uid, vec in chunk_vectors
        if vec
    ]
    if not payload_rows:
        return False
    try:
        stmt = text("UPDATE yp_kb_chunk SET embedding_vec = CAST(:vec AS vector) WHERE chunk_uid = :uid")
        async with db.begin_nested():
            await db.execute(stmt, payload_rows)
        return True
    except Exception as exc:
        logger.warning(f"同步 pgvector 列失败（已保留 embedding_json 兜底）: {type(exc).__name__}: {exc}")
        return False


async def clear_chunk_vectors_pgvector(
    db: AsyncSession,
    *,
    kb_uid: str,
    doc_uid: str | None = None,
) -> bool:
    """清空已逻辑删除文档或知识库在 PostgreSQL 中的 pgvector 向量列以回收空间。"""
    if not kb_uid or not await ensure_pgvector_schema(db):
        return False
    try:
        async with db.begin_nested():
            if doc_uid:
                await db.execute(
                    text("UPDATE yp_kb_chunk SET embedding_vec = NULL WHERE kb_uid = :kb_uid AND doc_uid = :doc_uid"),
                    {"kb_uid": kb_uid, "doc_uid": doc_uid},
                )
            else:
                await db.execute(
                    text("UPDATE yp_kb_chunk SET embedding_vec = NULL WHERE kb_uid = :kb_uid"),
                    {"kb_uid": kb_uid},
                )
        return True
    except Exception as exc:
        logger.warning(f"清理 pgvector 向量列失败: {type(exc).__name__}: {exc}")
        return False


async def search_chunks_pgvector(
    db: AsyncSession,
    *,
    kb_uids: list[str],
    query_vec: list[float],
    top_k: int = 30,
) -> dict[str, float] | None:
    """在 PostgreSQL 上使用 pgvector 余弦距离运算符 (<=>) 执行原生向量检索，返回 {chunk_uid: similarity}。"""
    if not kb_uids or not query_vec or not await ensure_pgvector_schema(db):
        return None
    try:
        q_literal = format_pgvector_literal(query_vec)
        # 通过 MATERIALIZED CTE 先过滤维度完全一致的行，严防历史混维切片触发 pgvector different vector dimensions 错误
        sql = text(
            """
            WITH dim_matched AS MATERIALIZED (
                SELECT chunk_uid, embedding_vec
                FROM yp_kb_chunk
                WHERE kb_uid = ANY(:kb_uids)
                  AND is_deleted = 0
                  AND embedding_vec IS NOT NULL
                  AND embedding_dim = :dim
                  AND vector_dims(embedding_vec) = :dim
            )
            SELECT chunk_uid, GREATEST(0.0, LEAST(1.0, 1.0 - (embedding_vec <=> CAST(:qvec AS vector)))) AS sim
            FROM dim_matched
            ORDER BY embedding_vec <=> CAST(:qvec AS vector)
            LIMIT :lim
            """
        )
        async with db.begin_nested():
            rows = (
                await db.execute(
                    sql,
                    {
                        "qvec": q_literal,
                        "kb_uids": list(kb_uids),
                        "dim": len(query_vec),
                        "lim": max(int(top_k), 1),
                    },
                )
            ).all()
        return {str(r[0]): float(r[1] or 0.0) for r in rows}
    except Exception as exc:
        logger.warning(f"pgvector 原生检索失败，自动回退 Python 余弦相似度: {type(exc).__name__}: {exc}")
        return None


def _escape_ilike_pattern(token: str) -> str:
    """转义 SQL ILIKE 特殊通配符，防止用户输入 %/_ 造成全表通配。"""
    return token.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def search_chunks_keyword_pg(
    db: AsyncSession,
    *,
    kb_uids: list[str],
    query_tokens: list[str],
    limit: int = 80,
) -> list[str] | None:
    """在 PostgreSQL 下将关键词候选集粗召回下推到数据库，仅返回候选 chunk_uid 列表，避免全表读取切片与向量。"""
    if not kb_uids or not is_postgres_session(db):
        return None
    unique_tokens = [t for t in dict.fromkeys(query_tokens) if t and len(t.strip()) >= 1][:12]
    if not unique_tokens:
        return []
    try:
        params: dict[str, Any] = {
            "kb_uids": list(kb_uids),
            "lim": max(int(limit), 1),
        }
        conds: list[str] = []
        score_terms: list[str] = []
        for idx, tok in enumerate(unique_tokens):
            key = f"tok_{idx}"
            params[key] = f"%{_escape_ilike_pattern(tok)}%"
            conds.append(f"content_text ILIKE :{key} ESCAPE '\\\\'")
            score_terms.append(f"CASE WHEN content_text ILIKE :{key} ESCAPE '\\\\' THEN 1 ELSE 0 END")
        sql = text(
            f"""
            SELECT chunk_uid
            FROM yp_kb_chunk
            WHERE kb_uid = ANY(:kb_uids)
              AND is_deleted = 0
              AND ({" OR ".join(conds)})
            ORDER BY ({" + ".join(score_terms)}) DESC, id ASC
            LIMIT :lim
            """
        )
        async with db.begin_nested():
            rows = (await db.execute(sql, params)).all()
        return [str(r[0]) for r in rows]
    except Exception as exc:
        logger.warning(f"PostgreSQL 关键词下推召回失败，回退常规检索: {type(exc).__name__}: {exc}")
        return None


def reset_pgvector_cache() -> None:
    """重置 pgvector 探测缓存（仅用于测试）。"""
    global _PGVECTOR_READY
    _PGVECTOR_READY = None


def pgvector_status_summary(db: AsyncSession) -> dict[str, Any]:
    """返回当前数据库方言与 pgvector 状态摘要。"""
    is_pg = is_postgres_session(db)
    return {
        "is_postgresql": is_pg,
        "pgvector_ready": bool(_PGVECTOR_READY) if is_pg else False,
    }
