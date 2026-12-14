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
    """将已生成的分块向量同步写入 PostgreSQL pgvector 列（SQLite 下自动跳过）。"""
    if not chunk_vectors or not await ensure_pgvector_schema(db):
        return False
    try:
        stmt = text("UPDATE yp_kb_chunk SET embedding_vec = CAST(:vec AS vector) WHERE chunk_uid = :uid")
        async with db.begin_nested():
            for chunk_uid, vec in chunk_vectors:
                if not vec:
                    continue
                await db.execute(stmt, {"uid": chunk_uid, "vec": format_pgvector_literal(vec)})
        return True
    except Exception as exc:
        logger.warning(f"同步 pgvector 列失败（已保留 embedding_json 兜底）: {type(exc).__name__}: {exc}")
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
        sql = text(
            """
            SELECT chunk_uid, GREATEST(0.0, LEAST(1.0, 1.0 - (embedding_vec <=> CAST(:qvec AS vector)))) AS sim
            FROM yp_kb_chunk
            WHERE kb_uid = ANY(:kb_uids)
              AND is_deleted = 0
              AND embedding_vec IS NOT NULL
              AND embedding_dim = :dim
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
