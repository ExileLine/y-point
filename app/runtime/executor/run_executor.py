# @Time    : 2026-12-10 16:08:00
# @Author  : yangyuexiong
# @File    : run_executor.py

import asyncio
from collections.abc import Awaitable, Callable

from loguru import logger

from app.db import redis_client

REDIS_CANCEL_KEY_PREFIX = "yp:run:cancel:"
REDIS_CANCEL_CHANNEL = "yp:run:cancel:broadcast"
REDIS_CANCEL_TTL_SECONDS = 3600


class RunExecutor:
    """与 HTTP 连接解耦的后台 Run 任务调度器与跨节点级联取消信号注册表。"""

    def __init__(self) -> None:
        """初始化活跃后台任务表、本地取消事件与跨节点 Redis 取消监听协程句柄。"""
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._cancel_events: dict[str, asyncio.Event] = {}
        self._cancel_listener_task: asyncio.Task[None] = None

    def get_cancel_event(self, root_run_uid: str) -> asyncio.Event:
        """获取或创建指定根 Run 的级联取消事件。"""
        ev = self._cancel_events.get(root_run_uid)
        if ev is None:
            ev = asyncio.Event()
            self._cancel_events[root_run_uid] = ev
        return ev

    def is_cancelled(self, root_run_uid: str) -> bool:
        """判断指定根 Run 是否已在本地触发取消信号。"""
        ev = self._cancel_events.get(root_run_uid)
        return bool(ev and ev.is_set())

    async def is_cancelled_async(self, root_run_uid: str) -> bool:
        """检查本地与 Redis 跨节点取消标志，若已取消则同步回本地状态。"""
        if self.is_cancelled(root_run_uid):
            return True
        pool = redis_client.redis_pool
        if pool is not None:
            try:
                if await pool.exists(f"{REDIS_CANCEL_KEY_PREFIX}{root_run_uid}"):
                    self._cancel_local(root_run_uid)
                    return True
            except Exception:
                logger.warning(f"检查 Redis 取消标志失败: root_run_uid={root_run_uid}")
        return False

    def has_active_local_task(self, root_run_uid: str) -> bool:
        """判断当前进程内是否存在尚未结束的对应根 Run 后台协程。"""
        task = self._tasks.get(root_run_uid)
        return bool(task is not None and not task.done())

    def submit(self, root_run_uid: str, coro_factory: Callable[[], Awaitable[None]]) -> asyncio.Task[None]:
        """提交解耦的后台异步执行任务。"""
        self._cancel_events[root_run_uid] = asyncio.Event()

        async def _runner() -> None:
            try:
                await coro_factory()
            except asyncio.CancelledError:
                logger.info(f"后台 Run 协程已取消: root_run_uid={root_run_uid}")
            except Exception:
                logger.exception(f"后台 Run 执行未捕获异常: root_run_uid={root_run_uid}")
            finally:
                current = asyncio.current_task()
                if self._tasks.get(root_run_uid) is current:
                    self._tasks.pop(root_run_uid, None)
                    self._cancel_events.pop(root_run_uid, None)

        task = asyncio.create_task(_runner(), name=f"yp-run-{root_run_uid}")
        self._tasks[root_run_uid] = task
        return task

    def _cancel_local(self, root_run_uid: str) -> bool:
        """在当前进程内触发级联取消事件并取消对应后台协程。"""
        ev = self._cancel_events.get(root_run_uid)
        if ev:
            ev.set()
        task = self._tasks.get(root_run_uid)
        if task and not task.done():
            task.cancel()
            return True
        return ev is not None

    def request_cancel(self, root_run_uid: str) -> bool:
        """同步触发本地级联取消信号（单进程或兼容调用方使用）。"""
        return self._cancel_local(root_run_uid)

    async def request_cancel_async(self, root_run_uid: str) -> bool:
        """触发本地取消并在启用 Redis 时写入取消标志并向所有 Worker 广播取消信号。"""
        local_hit = self._cancel_local(root_run_uid)
        pool = redis_client.redis_pool
        if pool is not None:
            try:
                await pool.set(f"{REDIS_CANCEL_KEY_PREFIX}{root_run_uid}", "1", ex=REDIS_CANCEL_TTL_SECONDS)
                await pool.publish(REDIS_CANCEL_CHANNEL, root_run_uid)
                return True
            except Exception:
                logger.warning(f"Redis 跨节点取消广播失败: root_run_uid={root_run_uid}")
        return local_hit

    async def start_cancel_listener(self) -> None:
        """在启用 Redis 时启动后台取消信号监听协程（断线自动指数退避重连），接收其他 Worker 发起的取消广播。"""
        if redis_client.redis_pool is None:
            return
        if self._cancel_listener_task is not None and not self._cancel_listener_task.done():
            return

        async def _listen() -> None:
            backoff = 1.0
            while True:
                active_pool = redis_client.redis_pool
                if active_pool is None:
                    return
                pubsub = active_pool.pubsub()
                try:
                    await pubsub.subscribe(REDIS_CANCEL_CHANNEL)
                    backoff = 1.0
                    while True:
                        msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                        if msg and msg.get("type") == "message":
                            raw = msg.get("data")
                            target_uid = raw.decode("utf-8", errors="ignore") if isinstance(raw, bytes) else str(raw or "")
                            if target_uid:
                                self._cancel_local(target_uid)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning(f"Redis 取消广播监听协程异常，将在 {backoff:.1f}s 后自动重连: {type(exc).__name__}: {exc}")
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2.0, 15.0)
                finally:
                    try:
                        await pubsub.unsubscribe(REDIS_CANCEL_CHANNEL)
                    except Exception:
                        pass
                    try:
                        close_fn = getattr(pubsub, "aclose", None) or getattr(pubsub, "close", None)
                        if close_fn:
                            await close_fn()
                    except Exception:
                        pass

        self._cancel_listener_task = asyncio.create_task(_listen(), name="yp-redis-cancel-listener")

    async def stop_cancel_listener(self) -> None:
        """停止并清理 Redis 取消广播监听协程。"""
        task = self._cancel_listener_task
        self._cancel_listener_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def shutdown_all(self, timeout: float = 5.0) -> None:
        """优雅停机：先停止取消监听并取消所有在途后台 Run 协程，等待清理完成。"""
        await self.stop_cancel_listener()
        for ev in list(self._cancel_events.values()):
            ev.set()
        pending = [t for t in list(self._tasks.values()) if not t.done()]
        for task in pending:
            task.cancel()
        if pending:
            _, still_pending = await asyncio.wait(pending, timeout=max(0.5, float(timeout)))
            if still_pending:
                logger.warning(f"停机等待超时，仍有 {len(still_pending)} 个后台 Run 协程未退出")


run_executor = RunExecutor()
