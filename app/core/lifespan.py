# -*- coding: utf-8 -*-
# @Time    : 2026-12-10 11:51:49
# @Author  : yangyuexiong
# @File    : lifespan.py

import datetime
import os
import platform
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from loguru import logger
from sqlalchemy.exc import IntegrityError

from app.core.config import get_config, normalize_env
from app.core.enums import Environment
from app.core.telemetry import init_telemetry
from app.db.redis_client import close_redis_connection_pool, create_redis_connection_pool
from app.db.session import AsyncSessionLocal, close_db, init_db
from app.runtime.executor.run_executor import run_executor
from app.services.runs.run_service import recover_orphaned_runs
from app.services.workshop.workshop_service import (
    recover_interrupted_workshop_projects,
    shutdown_workshop_tasks,
)
from app.services.system.seed_service import (
    ensure_default_agent_teams,
    ensure_default_coordinator_agent,
    ensure_default_prompt_templates,
    seed_dev_defaults,
)
from app.services.system.storage_gc_service import cleanup_expired_storage
from app.tasks.scheduler import scheduler_init, scheduler_shutdown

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
    """初始化数据库连接池、核对迁移结构并保证全局唯一默认主 Agent 已就绪。"""
    logger.info(">>> 数据库连接池初始化")
    await init_db()
    async with AsyncSessionLocal() as db:
        try:
            if project_config.DEV_SEED_ENABLED:
                if project_config.IS_PROD or project_config.IS_STAGING:
                    logger.warning(
                        "警告：生产/预发布环境已开启 DEV_SEED_ENABLED=True，首次初始化后请立即修改默认管理员密码并将 DEV_SEED_ENABLED 设为 False！"
                    )
                await seed_dev_defaults(db)
            await ensure_default_coordinator_agent(db)
            await ensure_default_prompt_templates(db)
            await ensure_default_agent_teams(db)
        except IntegrityError:
            await db.rollback()
            logger.info(">>> 检测到多 Worker 并发初始化，已跳过重复种子写入")


async def _init_redis() -> None:
    """初始化 Redis 连接池并启动多节点取消信号监听。"""
    logger.info(">>> Redis连接池初始化")
    pool = await create_redis_connection_pool()
    await pool.ping()
    await run_executor.start_cancel_listener()
    logger.info(">>> Redis 连接池初始化完成")


async def _init_scheduler() -> None:
    """加载并启动定时任务调度器。"""
    started = await scheduler_init(project_config)
    if started:
        logger.info(">>> 定时任务初始化完成（已获取调度锁）")
    else:
        logger.info(">>> 定时任务跳过启动（由其他进程持有调度锁）")


async def _shutdown_scheduler() -> None:
    """关闭已启动的调度器并释放调度锁。"""
    try:
        await scheduler_shutdown()
        logger.info(">>> 定时任务已关闭")
    except Exception:
        logger.exception(">>> 定时任务关闭失败")


async def _shutdown_redis() -> None:
    """停止跨节点取消监听、关闭 Redis 连接池并记录关闭异常。"""
    try:
        await run_executor.stop_cancel_listener()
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

    protected = {Environment.PRODUCTION, Environment.STAGING}
    if protected.intersection((project_config.ENV_NAME, normalize_env(os.getenv("FAST_API_ENV")))) and len(project_config.SECRET_KEY.strip()) < 32:
        raise RuntimeError("生产和预发布环境必须配置至少 32 字符的 SECRET_KEY")

    try:
        app.state.project_config = project_config.model_dump()
        init_telemetry(project_config)
        await _init_db()
        if project_config.REDIS_ENABLED:
            await _init_redis()
        await recover_orphaned_runs(grace_seconds=15 if project_config.REDIS_ENABLED else 0)
        try:
            await recover_interrupted_workshop_projects()
        except Exception as wkp_exc:
            logger.warning(f">>> 长文工坊中断工程启动恢复跳过: {type(wkp_exc).__name__}: {wkp_exc}")
        try:
            async with AsyncSessionLocal() as gc_db:
                gc_stats = await cleanup_expired_storage(gc_db)
            if any(gc_stats.values()):
                logger.info(f">>> 启动存储巡检完成: {gc_stats}")
        except Exception as gc_exc:
            logger.warning(f">>> 启动存储巡检跳过: {type(gc_exc).__name__}: {gc_exc}")
        if project_config.SCHEDULER_ENABLED:
            try:
                await _init_scheduler()
            except Exception as sched_exc:
                logger.warning(f">>> 定时任务调度器初始化异常，已降级跳过（不影响 Web 服务启动）: {type(sched_exc).__name__}: {sched_exc}")
                await _shutdown_scheduler()
    except Exception:
        logger.exception("应用启动失败，开始回收资源")
        await _shutdown_scheduler()
        await _shutdown_redis()
        await _shutdown_db()
        raise


async def shutdown_event(app: FastAPI) -> None:
    """应用关闭事件"""

    logger.info(">>> shutdown")
    try:
        await run_executor.shutdown_all()
    except Exception:
        logger.exception(">>> 后台 Run 协程优雅停机失败")
    try:
        await shutdown_workshop_tasks()
    except Exception:
        logger.exception(">>> 长文工坊后台协程停机失败")
    await _shutdown_scheduler()
    await _shutdown_redis()
    await _shutdown_db()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期"""

    await startup_event(app)
    try:
        yield
    finally:
        await shutdown_event(app)
