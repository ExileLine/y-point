# -*- coding: utf-8 -*-
# @Time    : 2026-10-22 22:18:34
# @Author  : yangyuexiong
# @File    : run_worker.py

"""运行独立的 M3 持久化文本任务执行器。"""

# ruff: noqa: E402

import argparse
import asyncio
import os
import signal
import sys
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import replace
from functools import partial
from pathlib import Path
from uuid import uuid4

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import BASE_DIR, BaseConfig, get_config, normalize_env, resolve_env_files
from app.core.logging import configure_application_logging
from app.core.worker_logging import WorkerLogCapture
from app.core.workspace_settings import WorkspaceSettings


def _exit_on_termination(signum: int, _frame: object) -> None:
    """将启动器的终止信号转为正常异常展开，执行退出时的日志排空。"""
    raise SystemExit(128 + signum)


def _redirect_output_to_log() -> None:
    """在加载业务模块前收集执行器输出，按容量循环保留最新日志。"""
    env_name = normalize_env(os.getenv("FAST_API_ENV"))
    config = BaseConfig(_env_file=[str(path) for path in resolve_env_files(env_name)])
    if not config.WORKER_LOG_STDOUT:
        log_path = Path(config.WORKER_LOG_FILE).expanduser()
        if not log_path.is_absolute():
            log_path = BASE_DIR / log_path
        WorkerLogCapture(log_path, config.WORKER_LOG_MAX_BYTES)
    configure_application_logging(config.LOG_FORMAT, "worker")
    signal.signal(signal.SIGTERM, _exit_on_termination)


# 业务模块导入时会初始化数据库日志，因此先重定向输出。
if __name__ == "__main__" and not {"-h", "--help"}.intersection(sys.argv[1:]):
    _redirect_output_to_log()

from app.db.session import AsyncSessionLocal, close_db
from app.db.redis_client import close_redis_connection_pool, create_redis_connection_pool
from app.services.artifacts.artifact_store import ArtifactSettings, artifact_root, prune_artifacts, publish_pending_answers
from app.models.runs.agent_run import AgentRun
from app.services.runs.run_dispatcher import QueuedRun, RunQueue, dispatch_next_run, dispatch_run
from app.services.runs.run_executor import RunExecutionSettings, ToolResolver
from app.services.workspace.workspace_coordination import coordinate_workspace_turn
from app.services.workspace.workspace_retention import prune_deleted_workspace_threads
from app.services.runs.run_pause import expire_human_pauses
from app.services.runs.run_manager import RunDefaults, expire_approvals, expire_queued_runs, recover_expired_runs
from app.services.workspace.workspace_budget import close_unknown_workspace_model_calls
from app.services.runs.run_reconciler import reconcile_expired_runs
from app.services.runs.runtime_checkpoint import open_async_checkpointer, setup_async_checkpointer
from app.services.runs.worker_monitor import WORKER_STALE_SECONDS, prune_worker_heartbeats, register_worker, stop_worker, touch_worker
from app.services.tools.worker_tools import make_worker_tool_resolver
from app.services.mcp.mcp_elicitation import prune_expired_forms
from app.services.mcp.mcp_sessions import McpSessionSettings, RunMcpSessions, cleanup_abandoned_sessions, expire_mcp_owners, maintain_abandoned_sessions
from app.services.mcp.mcp_tool_provider import McpToolProvider
from app.services.tools.script_test_jobs import ScriptJobSettings, process_next_script_test
from app.services.tools.tool_environments import ToolEnvironmentSettings, prepare_next_tool_environment
from app.services.tools.tool_resources import ToolResourceSettings, prune_tool_resources
from app.services.knowledge.knowledge_jobs import process_next_knowledge_job, prune_deleted_knowledge_blobs, prune_stale_knowledge_indices
from app.services.knowledge.knowledge_pdf import pdf_runtime_configuration
from app.services.memory.memory_embeddings import process_next_memory_embedding
from app.services.memory.memory_extraction import process_next_memory_job, prune_memory_job_metadata
from app.services.memory.personal_memory import prune_inactive_memories

HEARTBEAT_PRUNE_INTERVAL_SECONDS = 3600


async def _heartbeat_loop(worker_id: str, heartbeat_seconds: float) -> None:
    """在空闲和执行模型期间持续更新独立进程心跳。"""
    while True:
        await asyncio.sleep(heartbeat_seconds)
        try:
            async with AsyncSessionLocal.begin() as db:
                await touch_worker(db, worker_id)
        except Exception as exc:
            logger.error("执行器心跳写入失败：{}", type(exc).__name__)


async def _background_job_loop(
    process_job: Callable[[async_sessionmaker[AsyncSession]], Awaitable[bool]],
    job_name: str,
    idle_seconds: float,
) -> None:
    """在一个执行槽内逐个领取后台任务，无可用任务时按间隔轮询。"""
    while True:
        try:
            if await process_job(AsyncSessionLocal):
                continue
        except Exception as exc:
            logger.error("{}调度失败：{}", job_name, type(exc).__name__)
        await asyncio.sleep(idle_seconds)


async def _tool_resource_loop(settings: ToolResourceSettings, interval_seconds: float) -> None:
    """定期核对强杀残留与容量，不依赖对话队列是否空闲。"""
    while True:
        try:
            resources = await prune_tool_resources(AsyncSessionLocal, settings=settings)
            if any(resources[key] for key in ("containers", "networks", "directories", "unknown_invocations", "retired_versions")):
                logger.info("工具资源核对完成：{}", resources)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("工具资源核对失败：{}", type(exc).__name__)
        await asyncio.sleep(interval_seconds)


async def _knowledge_cleanup_loop(idle_seconds: float) -> None:
    """定期清理已删除的知识库原文。"""
    while True:
        try:
            await prune_deleted_knowledge_blobs(AsyncSessionLocal)
            await prune_stale_knowledge_indices(AsyncSessionLocal)
        except Exception as exc:
            logger.error("知识库原文清理失败：{}", type(exc).__name__)
        await asyncio.sleep(idle_seconds)


async def _memory_cleanup_loop(idle_seconds: float) -> None:
    """定期清理失效记忆及历史提炼任务元数据。"""
    while True:
        try:
            async with AsyncSessionLocal.begin() as db:
                await prune_inactive_memories(db)
            await prune_memory_job_metadata(AsyncSessionLocal)
        except Exception as exc:
            logger.error("个人记忆清理失败：{}", type(exc).__name__)
            await asyncio.sleep(idle_seconds)
        else:
            await asyncio.sleep(60)


async def _workspace_cleanup_loop(retention_days: int) -> None:
    """分批清理工作区到期元数据，避免影响 Run 调度。"""
    while True:
        try:
            removed = await prune_deleted_workspace_threads(AsyncSessionLocal, retention_days=retention_days)
            if removed:
                logger.info("已清理 {} 个已删除主对话的派发和预算记录", removed)
        except Exception as exc:
            logger.error("工作区到期清理失败：{}", type(exc).__name__)
        await asyncio.sleep(60)


async def _dispatch_runs(
    checkpoint_path: Path,
    *,
    resolve_tools: ToolResolver,
    mcp_worker_id: str,
    concurrency: int,
    idle_seconds: float,
    stop_dispatch: asyncio.Event,
    shutdown_grace_seconds: float,
    settings: RunExecutionSettings,
) -> None:
    """填充本进程的执行槽，任务释放槽位时立即检查持久化队列。"""
    running: dict[asyncio.Task[AgentRun | None], QueuedRun] = {}
    deferred_ids: set[str] = set()
    retry_at = 0.0
    queue = RunQueue(AsyncSessionLocal, policies=settings.model_retry.run_policies)
    worker_shutdown = asyncio.Event()
    try:
        while not stop_dispatch.is_set():
            if time.monotonic() >= retry_at:
                deferred_ids.clear()
                retry_at = time.monotonic() + idle_seconds
            exclude_ids = deferred_ids.union(candidate.id for candidate in running.values())
            try:
                candidates = await queue.claim_batch(
                    concurrency - len(running),
                    include_approved=True,
                    mcp_worker_id=mcp_worker_id,
                    exclude_ids=exclude_ids,
                )
                for candidate in candidates:
                    if stop_dispatch.is_set() and candidate.claimed is None:
                        break
                    run_id, state = candidate.id, candidate.previous_state
                    task = asyncio.create_task(
                        dispatch_run(
                            AsyncSessionLocal,
                            checkpoint_path,
                            run_id,
                            state,
                            resolve_tools=resolve_tools,
                            mcp_worker_id=mcp_worker_id,
                            worker_shutdown=worker_shutdown,
                            claimed_run=candidate.claimed,
                            settings=settings,
                            request_id=candidate.request_id,
                        ),
                    )
                    running[task] = candidate
            except Exception as exc:
                logger.error("运行队列扫描失败：{}", type(exc).__name__)

            if not running:
                await asyncio.sleep(idle_seconds)
                continue
            done, _ = await asyncio.wait(running, timeout=idle_seconds, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                candidate = running.pop(task)
                try:
                    run = task.result()
                except (Exception, asyncio.CancelledError) as exc:
                    logger.bind(run_id=candidate.id, request_id=candidate.request_id).error("运行 {} 调度失败：{}", candidate.id, type(exc).__name__)
                    run = None
                if run is None:
                    deferred_ids.add(candidate.id)
                else:
                    _log_run_result(run)
    finally:
        if running:
            _, pending = await asyncio.wait(running, timeout=shutdown_grace_seconds)
            worker_shutdown.set()
            for task in pending:
                task.cancel()
            results = await asyncio.gather(*running, return_exceptions=True)
            for candidate, result in zip(running.values(), results, strict=True):
                if isinstance(result, BaseException):
                    logger.bind(run_id=candidate.id, request_id=candidate.request_id).error(
                        "退出时无法确认运行 {} 结果：{}",
                        candidate.id,
                        type(result).__name__,
                    )
                elif result is not None:
                    _log_run_result(result)


def _log_run_result(run: AgentRun) -> None:
    """记录本次执行结束时的状态和提交请求标识。"""
    logger.bind(run_id=run.id, run_state=run.state, request_id=run.request_id).info("运行 {} 结束，状态 {}", run.id, run.state)


async def _publish_answers(root: Path, settings: ArtifactSettings) -> None:
    """发布待交付的最终回答产物。"""
    published = await publish_pending_answers(AsyncSessionLocal, root, settings=settings)
    if published:
        logger.info("已发布 {} 个最终回答产物", published)


async def _answer_publication_loop(root: Path, idle_seconds: float, settings: ArtifactSettings) -> None:
    """在独立协程补发产物，同一进程只启动一个发布循环。"""
    while True:
        try:
            await _publish_answers(root, settings)
        except Exception as exc:
            logger.error("最终回答产物补发失败：{}", type(exc).__name__)
        await asyncio.sleep(idle_seconds)


async def run_worker(
    checkpoint_path: Path,
    *,
    once: bool = False,
    idle_seconds: float = 2,
    heartbeat_seconds: float = 5,
    artifact_path: Path | None = None,
    stop_dispatch: asyncio.Event | None = None,
    config: BaseConfig | None = None,
) -> None:
    """回收遗留租约并按进程配置并发执行排队任务。"""
    if idle_seconds <= 0 or not 0 < heartbeat_seconds < WORKER_STALE_SECONDS / 2:
        raise ValueError("空闲轮询间隔或执行器心跳间隔无效")
    config = config if config is not None else get_config()
    settings = RunExecutionSettings.capture(config)
    coordinate_turn = partial(coordinate_workspace_turn, defaults=RunDefaults.capture(config), settings=WorkspaceSettings.capture(config))
    process_knowledge_job = partial(process_next_knowledge_job, settings=settings.retrieval, pdf_runtime=pdf_runtime_configuration(config))
    process_memory_embedding = partial(process_next_memory_embedding, settings=settings.retrieval)
    process_script_job = partial(process_next_script_test, settings=ScriptJobSettings.capture(config))
    prepare_environment = partial(prepare_next_tool_environment, settings=ToolEnvironmentSettings.capture(config))
    if artifact_path is not None:
        settings = replace(settings, artifacts=replace(settings.artifacts, directory=str(artifact_path)))
    async with open_async_checkpointer(checkpoint_path, settings.checkpoint) as checkpointer:
        await setup_async_checkpointer(checkpointer)
    worker_id = str(uuid4()) if not once else None
    mcp_pool = RunMcpSessions(AsyncSessionLocal, worker_id or str(uuid4()), settings=McpSessionSettings.capture(config))
    mcp_provider = McpToolProvider(mcp_pool)
    health_file = Path(config.WORKER_HEALTH_FILE) if config.WORKER_HEALTH_FILE and not once else None
    root = artifact_path or artifact_root(config.ARTIFACT_STORAGE_DIR)
    resolve_tools = make_worker_tool_resolver(AsyncSessionLocal, mcp_provider=mcp_provider)
    heartbeat_task = None
    resource_task = None
    if worker_id is not None:
        async with AsyncSessionLocal.begin() as db:
            await register_worker(db, worker_id)
        if health_file is not None:
            health_file.write_text(worker_id, encoding="utf-8")
        heartbeat_task = asyncio.create_task(_heartbeat_loop(worker_id, heartbeat_seconds))
        resource_task = asyncio.create_task(_tool_resource_loop(ToolResourceSettings.capture(config), config.TOOL_RESOURCE_RECONCILE_SECONDS))
    mcp_task = None
    mcp_cleanup_task = None
    dispatch_task = None
    background_tasks: list[asyncio.Task[None]] = []
    stop_dispatch = stop_dispatch if stop_dispatch is not None else asyncio.Event()
    try:
        last_prune_at = None
        while True:
            try:
                reconciled = await reconcile_expired_runs(AsyncSessionLocal, checkpoint_path, checkpoint=settings.checkpoint)
                if mcp_task is None:
                    mcp_task = asyncio.create_task(mcp_pool.maintain())
                    mcp_cleanup_task = asyncio.create_task(maintain_abandoned_sessions(AsyncSessionLocal, signing_key=mcp_pool.settings.signing_key))
                if once:
                    await prepare_environment(AsyncSessionLocal)
                    await prune_deleted_knowledge_blobs(AsyncSessionLocal)
                    await prune_stale_knowledge_indices(AsyncSessionLocal)
                    await process_knowledge_job(AsyncSessionLocal)
                    await process_next_memory_job(AsyncSessionLocal)
                    await process_memory_embedding(AsyncSessionLocal)
                prune_due = last_prune_at is None or time.monotonic() - last_prune_at >= HEARTBEAT_PRUNE_INTERVAL_SECONDS
                async with AsyncSessionLocal.begin() as db:
                    await expire_mcp_owners(db)
                    recovered = await recover_expired_runs(db)
                    expired = await expire_approvals(db) + await expire_human_pauses(db)
                    queue_expired = await expire_queued_runs(db)
                    pruned = await prune_worker_heartbeats(db) if prune_due else 0
                    closed_budgets = await close_unknown_workspace_model_calls(db) if prune_due else 0
                    if prune_due:
                        await prune_expired_forms(db)
                if prune_due:
                    last_prune_at = time.monotonic()
                if recovered:
                    logger.warning("已回收 {} 个过期运行", recovered)
                if reconciled:
                    logger.info("已从检查点补偿 {} 个已完成运行", reconciled)
                if expired:
                    logger.info("已关闭 {} 个到期审批", expired)
                if queue_expired:
                    logger.info("已关闭 {} 个排队超时运行", queue_expired)
                if pruned:
                    logger.info("已清理 {} 条过期执行器心跳", pruned)
                if closed_budgets:
                    logger.info("已按预留额结束 {} 次工作区模型调用", closed_budgets)
                if prune_due and not once:
                    try:
                        root.mkdir(mode=0o700, parents=True, exist_ok=True)
                        expired_files, orphan_files = await prune_artifacts(AsyncSessionLocal, root, settings=settings.artifacts)
                        if expired_files or orphan_files:
                            logger.info("已清理 {} 个到期文件及 {} 个孤儿文件", expired_files, orphan_files)
                    except Exception as exc:
                        logger.error("文件清理失败：{}", type(exc).__name__)
                if once:
                    run = await dispatch_next_run(
                        AsyncSessionLocal, checkpoint_path, resolve_tools=resolve_tools, mcp_worker_id=mcp_pool.worker_id, settings=settings,
                    )
                    await mcp_pool.sweep()
                    if run is not None:
                        _log_run_result(run)
                    await process_script_job(AsyncSessionLocal)
                    await _publish_answers(root, settings.artifacts)
                    await coordinate_turn(AsyncSessionLocal)
                    return
                if dispatch_task is None:
                    dispatch_task = asyncio.create_task(
                        _dispatch_runs(
                            checkpoint_path,
                            resolve_tools=resolve_tools,
                            mcp_worker_id=mcp_pool.worker_id,
                            concurrency=config.WORKER_RUN_CONCURRENCY,
                            idle_seconds=idle_seconds,
                            stop_dispatch=stop_dispatch,
                            shutdown_grace_seconds=config.WORKER_SHUTDOWN_GRACE_SECONDS,
                            settings=settings,
                        ),
                    )
                    background_tasks.extend((
                        asyncio.create_task(_answer_publication_loop(root, idle_seconds, settings.artifacts)),
                        asyncio.create_task(_knowledge_cleanup_loop(idle_seconds)),
                        asyncio.create_task(_memory_cleanup_loop(idle_seconds)),
                        asyncio.create_task(_workspace_cleanup_loop(config.WORKSPACE_DELETED_THREAD_RETENTION_DAYS)),
                    ))
                    queues = [
                        (coordinate_turn, "工作区汇总", config.WORKER_WORKSPACE_COORDINATION_CONCURRENCY),
                        (process_next_memory_job, "记忆提炼", config.WORKER_MEMORY_EXTRACTION_CONCURRENCY),
                        (process_knowledge_job, "知识索引", config.WORKER_KNOWLEDGE_INDEX_CONCURRENCY),
                        (process_script_job, "脚本试运行", 1),
                        (prepare_environment, "依赖环境", config.WORKER_TOOL_ENVIRONMENT_CONCURRENCY),
                    ]
                    if config.MEMORY_EMBEDDING_MODEL_ID is not None:
                        queues.append((process_memory_embedding, "记忆向量补建", config.WORKER_MEMORY_EMBEDDING_CONCURRENCY))
                    for process_job, job_name, concurrency in queues:
                        for _ in range(concurrency):
                            background_tasks.append(asyncio.create_task(_background_job_loop(process_job, job_name, idle_seconds)))
                        logger.info("{}并发上限 {}", job_name, concurrency)
                    logger.info("执行器已启动，运行并发上限 {}", config.WORKER_RUN_CONCURRENCY)
            except Exception as exc:
                # 独立执行器只记录异常类别，避免将凭据或消息正文写入日志。
                logger.error("运行调度失败：{}", type(exc).__name__)
                if once:
                    raise
            await asyncio.sleep(idle_seconds)
    finally:
        stop_dispatch.set()
        for task in background_tasks:
            task.cancel()
        if dispatch_task is not None:
            with suppress(asyncio.CancelledError):
                await dispatch_task
        await asyncio.gather(*background_tasks, return_exceptions=True)
        if mcp_task is not None:
            mcp_task.cancel()
            with suppress(asyncio.CancelledError):
                await mcp_task
        await mcp_provider.close()
        if mcp_cleanup_task is not None:
            mcp_cleanup_task.cancel()
            with suppress(asyncio.CancelledError):
                await mcp_cleanup_task
            try:
                await cleanup_abandoned_sessions(AsyncSessionLocal, signing_key=mcp_pool.settings.signing_key)
            except Exception as exc:
                logger.error("MCP 退出回收失败：{}", type(exc).__name__)
        if health_file is not None:
            health_file.unlink(missing_ok=True)
        if resource_task is not None:
            resource_task.cancel()
            with suppress(asyncio.CancelledError):
                await resource_task
        if heartbeat_task is not None:
            heartbeat_task.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat_task
        if worker_id is not None:
            try:
                async with AsyncSessionLocal.begin() as db:
                    await stop_worker(db, worker_id)
            except Exception as exc:
                logger.error("执行器退出状态写入失败：{}", type(exc).__name__)


async def _serve(checkpoint_path: Path, *, once: bool, idle_seconds: float, heartbeat_seconds: float, config: BaseConfig) -> None:
    """按需初始化 Redis，并在同一事件循环内释放连接池。"""
    loop = asyncio.get_running_loop()
    main_task = asyncio.current_task()
    assert main_task is not None
    terminating = False
    stop_dispatch = asyncio.Event()

    def request_shutdown() -> None:
        """收到终止信号时，让运行循环先清理执行中的任务。"""
        nonlocal terminating
        if not terminating:
            terminating = True
            stop_dispatch.set()
            main_task.cancel()

    loop.add_signal_handler(signal.SIGTERM, request_shutdown)
    try:
        if config.REDIS_ENABLED and config.TOOL_RESULT_CACHE_KEY.get_secret_value():
            try:
                await create_redis_connection_pool()
            except (ValueError, RuntimeError) as exc:
                logger.warning("脚本结果缓存连接初始化失败：{}", type(exc).__name__)
        await run_worker(checkpoint_path, once=once, idle_seconds=idle_seconds, heartbeat_seconds=heartbeat_seconds, stop_dispatch=stop_dispatch, config=config)
    except asyncio.CancelledError:
        if terminating:
            raise SystemExit(128 + signal.SIGTERM) from None
        raise
    finally:
        try:
            try:
                await close_redis_connection_pool()
            finally:
                await close_db()
        finally:
            loop.remove_signal_handler(signal.SIGTERM)


def main() -> None:
    """解析检查点文件位置并启动独立执行进程。"""
    config = get_config()
    parser = argparse.ArgumentParser(description="运行 M3 持久化文本任务执行器")
    parser.add_argument(
        "--checkpoint-db",
        type=Path,
        default=config.CHECKPOINT_SQLITE_PATH,
        help="SQLite 私有检查点文件，默认使用 CHECKPOINT_SQLITE_PATH",
    )
    parser.add_argument("--once", action="store_true", help="只扫描并处理一轮")
    parser.add_argument("--idle-seconds", type=float, default=2, help="无任务时的轮询间隔秒数")
    parser.add_argument("--heartbeat-seconds", type=float, default=5, help="执行器写入存活心跳的间隔秒数")
    args = parser.parse_args()
    asyncio.run(
        _serve(
            args.checkpoint_db,
            once=args.once,
            idle_seconds=args.idle_seconds,
            heartbeat_seconds=args.heartbeat_seconds,
            config=config,
        ),
    )


if __name__ == "__main__":
    main()
