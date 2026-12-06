# -*- coding: utf-8 -*-
# @Time    : 2026-10-20 14:55:26
# @Author  : yangyuexiong
# @File    : lifespan.py

import asyncio
import datetime
import hashlib
import os
import platform
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from loguru import logger

import app.db.redis_client as redis_module
from app.core.config import get_config
from app.core.logging import configure_application_logging
from app.db.redis_client import close_redis_connection_pool, create_redis_connection_pool
from app.db.run_event_notifications import RunEventNotifications
from app.db.session import close_db, init_db

project_config = get_config()


def _log_startup_info() -> None:
    """记录应用启动时的环境、进程和线程信息。"""
    fast_api_env = os.getenv("FAST_API_ENV", "development")
    logger.info(">>> startup")
    logger.info("<" + "-" * 66 + ">")
    logger.info(f"时间: {datetime.datetime.now()}")
    logger.info(f"操作系统: {platform.system()}")
    logger.info(f"项目路径: {os.getcwd()}")
    logger.info(f"当前环境: {fast_api_env} (config: {project_config.ENV})")
    logger.info(f"父进程id: {os.getppid()}")
    logger.info(f"子进程id: {os.getpid()}")
    logger.info(f"线程id: {threading.get_ident()}")
    logger.info("<" + "-" * 66 + ">")


async def _init_db() -> None:
    """初始化数据库连接池并检查迁移结构。"""
    logger.info(">>> 数据库连接池初始化")
    await init_db()


async def _init_redis() -> None:
    """初始化 Redis 连接池并记录连接状态。"""
    logger.info(">>> Redis连接池初始化")
    await create_redis_connection_pool()
    logger.debug(f"redis_pool: {redis_module.redis_pool!r}")
    logger.info(">>> Redis 连接池初始化完成")


async def _shutdown_redis() -> None:
    """关闭 Redis 连接池并记录关闭异常。"""
    try:
        await close_redis_connection_pool()
        logger.info(">>> Redis 连接池已关闭")
    except Exception:
        logger.exception(">>> Redis 连接池关闭失败")


async def _shutdown_db() -> None:
    """关闭数据库连接池并记录关闭异常。"""
    try:
        await close_db()
        logger.info(">>> 数据库连接已关闭")
    except Exception:
        logger.exception(">>> 数据库连接关闭失败")


async def startup_event(app: FastAPI) -> None:
    """应用启动事件"""

    _log_startup_info()
    logger.info(f">>> Config初始化: {project_config.ENV}")

    if project_config.ENV_NAME in {"production", "staging"}:
        secret = project_config.SECRET_KEY
        # 只保留已公开过的开发密钥的摘要，用于拒绝旧配置。
        if len(secret) < 32 or hashlib.sha256(secret.encode()).hexdigest() == "5faccb452ab2ece763c9a4bec685947a996b17783a11cf3c7698b5c0f2a7cdc5":
            raise RuntimeError("生产和预发布环境必须配置独立的 SECRET_KEY，且至少 32 字符")
    if project_config.IS_PROD and (project_config.DEBUG or project_config.DOCS_ENABLE):
        raise RuntimeError("生产环境必须关闭 DEBUG 和 DOCS_ENABLE")

    try:
        app.state.project_config = project_config.model_dump()
        await _init_db()
        if project_config.REDIS_ENABLED:
            await _init_redis()
    except Exception:
        logger.exception("应用启动失败，开始回收资源")
        await _shutdown_redis()
        await _shutdown_db()
        raise


async def shutdown_event(app: FastAPI) -> None:
    """应用关闭事件"""

    logger.info(">>> shutdown")
    await _shutdown_redis()
    await _shutdown_db()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期"""

    configure_application_logging(project_config.LOG_FORMAT, "api")
    await startup_event(app)
    listener = None
    if project_config.DB_BACKEND.lower() in {"postgres", "postgresql"}:
        notifications = RunEventNotifications()
        app.state.run_event_notifications = notifications
        listener = asyncio.create_task(notifications.listen(project_config.database_url))
    try:
        yield
    finally:
        if listener is not None:
            listener.cancel()
            await asyncio.gather(listener, return_exceptions=True)
            del app.state.run_event_notifications
        await shutdown_event(app)
