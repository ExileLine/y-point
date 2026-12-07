# -*- coding: utf-8 -*-
# @Time    : 2026-10-22 21:43:29
# @Author  : yangyuexiong
# @File    : runtime_checkpoint.py

"""运行时的持久化检查点入口。"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from app.core.config import BaseConfig


@dataclass(frozen=True, kw_only=True)
class CheckpointSettings:
    """保存检查点后端及其独立连接配置。"""

    backend: str = "sqlite"
    postgres_dsn: str = field(default="", repr=False)

    @classmethod
    def capture(cls, config: BaseConfig) -> "CheckpointSettings":
        """从部署配置提取检查点后端和连接地址。"""
        return cls(backend=config.CHECKPOINT_BACKEND.lower(), postgres_dsn=config.CHECKPOINT_POSTGRES_DSN)


@asynccontextmanager
async def open_async_sqlite_checkpointer(database_path: Path) -> AsyncIterator[AsyncSqliteSaver]:
    """为异步运行时打开文件检查点，并在退出时关闭连接。"""
    if database_path == Path(":memory:"):
        raise ValueError("持久化检查点必须使用文件路径")
    database_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    async with AsyncSqliteSaver.from_conn_string(str(database_path)) as checkpointer:
        yield checkpointer


@asynccontextmanager
async def open_async_checkpointer(
    database_path: Path,
    settings: CheckpointSettings,
) -> AsyncIterator[AsyncSqliteSaver | AsyncPostgresSaver]:
    """按部署配置打开检查点；业务库后端与检查点后端相互独立。"""
    if settings.backend == "sqlite":
        async with open_async_sqlite_checkpointer(database_path) as checkpointer:
            yield checkpointer
    elif settings.backend == "postgres":
        if not settings.postgres_dsn:
            raise ValueError("PostgreSQL 检查点必须配置独立连接地址")
        async with AsyncPostgresSaver.from_conn_string(settings.postgres_dsn) as checkpointer:
            yield checkpointer
    else:
        raise ValueError("不支持的检查点存储后端")



async def setup_async_checkpointer(checkpointer: AsyncSqliteSaver | AsyncPostgresSaver) -> None:
    """在调用方提供的短连接上串行执行 PostgreSQL 检查点启动迁移。"""
    if isinstance(checkpointer, AsyncPostgresSaver):
        # 此连接只在初始化期间存活，关闭时 PostgreSQL 自动释放会话锁。
        # LangGraph 含 CREATE INDEX CONCURRENTLY，等待方不能持有一个阻塞该 DDL 的活动事务。
        while True:
            async with checkpointer.conn.cursor() as cursor:
                await cursor.execute("SELECT pg_try_advisory_lock(%s) AS acquired", (0x59504F494E544350,))
                result = await cursor.fetchone()
            if result["acquired"]:
                break
            await asyncio.sleep(0.1)
    await checkpointer.setup()
