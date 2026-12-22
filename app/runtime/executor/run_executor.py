# @Time    : 2026-12-10 16:08:00
# @Author  : yangyuexiong
# @File    : run_executor.py

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import asdict, dataclass, field
import json

from loguru import logger

from app.db import redis_client

REDIS_CANCEL_KEY_PREFIX = "yp:run:cancel:"
REDIS_CANCEL_CHANNEL = "yp:run:cancel:broadcast"
REDIS_CANCEL_TTL_SECONDS = 3600

REDIS_ALIVE_KEY_PREFIX = "yp:run:alive:"
REDIS_ALIVE_TTL_SECONDS = 45
REDIS_ALIVE_REFRESH_SECONDS = 15

REDIS_STEER_QUEUE_PREFIX = "yp:run:steer:q:"
REDIS_STEER_CHANNEL = "yp:run:steer:broadcast"
REDIS_STEER_CANCEL_CHANNEL = "yp:run:steer:cancel"
REDIS_STEER_CANCEL_TOMBSTONE_PREFIX = "yp:run:steer:cancel_req:"
REDIS_STEER_CANCEL_ACK_PREFIX = "yp:run:steer:cancel_ack:"
REDIS_STEER_CANCEL_STATE_TTL_SECONDS = 60
REDIS_STEER_TTL_SECONDS = 3600


@dataclass
class ContextSupplementItem:
    """运行中动态补充上下文条目（支持文本、多模态附件与注入优先级）。"""

    message_uid: str
    content: str
    attachment_uids: list[str] = field(default_factory=list)
    mode: str = "steer"
    enqueue_id: str | None = None


class RunExecutor:
    """与 HTTP 连接解耦的后台 Run 任务调度器、跨节点级联取消与动态补充上下文信号注册表。"""

    def __init__(self) -> None:
        """初始化活跃后台任务表、取消事件、补充上下文句柄表与跨节点 Redis 监听协程句柄。"""
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._cancel_events: dict[str, asyncio.Event] = {}
        self._cancel_listener_task: asyncio.Task[None] | None = None
        self._pending_steers: dict[str, list[ContextSupplementItem]] = {}
        self._steer_handlers: dict[
            str,
            tuple[Callable[[ContextSupplementItem], Awaitable[str | None]], Callable[[str], bool]],
        ] = {}
        self._steer_enqueue_ids: dict[tuple[str, str], str] = {}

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

    async def is_run_alive_async(self, root_run_uid: str) -> bool:
        """判断指定根 Run 在当前进程或集群其他 Worker 上是否仍在活跃执行。"""
        if self.has_active_local_task(root_run_uid):
            return True
        pool = redis_client.redis_pool
        if pool is not None:
            try:
                return bool(await pool.exists(f"{REDIS_ALIVE_KEY_PREFIX}{root_run_uid}"))
            except Exception:
                logger.warning(f"检查 Redis Run 存活心跳失败: root_run_uid={root_run_uid}")
                return True
        return False

    def register_steer_handler(
        self,
        root_run_uid: str,
        *,
        enqueue_fn: Callable[[ContextSupplementItem], Awaitable[str | None]],
        dequeue_fn: Callable[[str], bool],
    ) -> list[ContextSupplementItem]:
        """注册运行中 AgentRun 的热注入/撤回句柄，并弹出此前已缓冲的补充条目。"""
        self._steer_handlers[root_run_uid] = (enqueue_fn, dequeue_fn)
        return self._pending_steers.pop(root_run_uid, [])

    def record_enqueue_id(self, root_run_uid: str, message_uid: str, enqueue_id: str) -> None:
        """记录补充消息对应的 PydanticAI enqueue_id，供注入前撤回使用。"""
        if enqueue_id:
            self._steer_enqueue_ids[(root_run_uid, message_uid)] = enqueue_id

    def unregister_steer_handler(self, root_run_uid: str) -> list[ContextSupplementItem]:
        """注销运行中 AgentRun 的热注入句柄并清理对应 enqueue_id 映射。"""
        self._steer_handlers.pop(root_run_uid, None)
        for key in [k for k in self._steer_enqueue_ids if k[0] == root_run_uid]:
            self._steer_enqueue_ids.pop(key, None)
        return self._pending_steers.pop(root_run_uid, [])

    def drain_pending_steers(self, root_run_uid: str) -> list[ContextSupplementItem]:
        """弹出指定根 Run 尚未消费的本地缓冲补充条目（供演示引擎或初始化阶段使用）。"""
        return self._pending_steers.pop(root_run_uid, [])

    async def push_supplement_async(self, root_run_uid: str, item: ContextSupplementItem) -> tuple[bool, str | None]:
        """向活跃根 Run 投递动态补充上下文（优先本地实时注入，其次本地缓冲，最后 Redis 跨节点广播）。"""
        handler = self._steer_handlers.get(root_run_uid)
        if handler is not None:
            enqueue_fn, _ = handler
            try:
                enq_id = await enqueue_fn(item)
                if enq_id:
                    self._steer_enqueue_ids[(root_run_uid, item.message_uid)] = enq_id
                return True, enq_id
            except Exception as exc:
                logger.warning(f"本地实时热注入失败，回退检测任务状态: root_run_uid={root_run_uid}, err={type(exc).__name__}: {exc}")

        if self.has_active_local_task(root_run_uid):
            self._pending_steers.setdefault(root_run_uid, []).append(item)
            return True, None

        pool = redis_client.redis_pool
        if pool is not None:
            try:
                q_key = f"{REDIS_STEER_QUEUE_PREFIX}{root_run_uid}"
                await pool.rpush(q_key, json.dumps(asdict(item), ensure_ascii=False))
                await pool.expire(q_key, REDIS_STEER_TTL_SECONDS)
                await pool.publish(REDIS_STEER_CHANNEL, root_run_uid)
                return True, None
            except Exception as exc:
                logger.warning(f"Redis 跨节点补充上下文广播失败: root_run_uid={root_run_uid}, err={type(exc).__name__}: {exc}")

        return False, None

    def _cancel_supplement_local(self, root_run_uid: str, message_uid: str) -> bool:
        """在当前进程内撤回尚未进入模型上下文的补充条目。"""
        buffered = self._pending_steers.get(root_run_uid)
        if buffered:
            for idx, item in enumerate(buffered):
                if item.message_uid == message_uid:
                    buffered.pop(idx)
                    if not buffered:
                        self._pending_steers.pop(root_run_uid, None)
                    return True

        handler = self._steer_handlers.get(root_run_uid)
        enq_id = self._steer_enqueue_ids.get((root_run_uid, message_uid))
        if handler is not None and enq_id:
            _, dequeue_fn = handler
            try:
                ok = bool(dequeue_fn(enq_id))
            except Exception:
                ok = False
            if ok:
                self._steer_enqueue_ids.pop((root_run_uid, message_uid), None)
            return ok
        return False

    async def cancel_supplement_async(self, root_run_uid: str, message_uid: str) -> bool:
        """撤回尚未注入的补充上下文（本地优先，多 Worker 时写撤回墓碑、清理 Redis 队列并等待持锁 Worker 确认）。"""
        if self._cancel_supplement_local(root_run_uid, message_uid):
            return True

        pool = redis_client.redis_pool
        if pool is not None:
            removed_from_redis = False
            q_key = f"{REDIS_STEER_QUEUE_PREFIX}{root_run_uid}"
            tombstone_key = f"{REDIS_STEER_CANCEL_TOMBSTONE_PREFIX}{root_run_uid}:{message_uid}"
            ack_key = f"{REDIS_STEER_CANCEL_ACK_PREFIX}{root_run_uid}:{message_uid}"
            try:
                await pool.set(tombstone_key, "1", ex=REDIS_STEER_CANCEL_STATE_TTL_SECONDS)
                raw_items = await pool.lrange(q_key, 0, -1)
                for raw in raw_items or []:
                    text = raw.decode("utf-8", errors="ignore") if isinstance(raw, bytes) else str(raw)
                    try:
                        parsed = json.loads(text)
                    except Exception:
                        continue
                    if parsed.get("message_uid") == message_uid:
                        removed_cnt = await pool.lrem(q_key, 1, raw)
                        if removed_cnt:
                            removed_from_redis = True
                            break
                if removed_from_redis:
                    return True
                await pool.publish(
                    REDIS_STEER_CANCEL_CHANNEL,
                    json.dumps({"root_run_uid": root_run_uid, "message_uid": message_uid}, ensure_ascii=False),
                )
                for _ in range(12):
                    if await pool.exists(ack_key):
                        return True
                    await asyncio.sleep(0.025)
            except Exception as exc:
                logger.warning(f"Redis 跨节点撤回补充上下文失败: root_run_uid={root_run_uid}, err={type(exc).__name__}: {exc}")
            return removed_from_redis

        return False

    def submit(self, root_run_uid: str, coro_factory: Callable[[], Awaitable[None]]) -> asyncio.Task[None]:
        """提交解耦的后台异步执行任务，并在启用 Redis 时维护 Run 存活租约心跳。"""
        self._cancel_events[root_run_uid] = asyncio.Event()

        async def _alive_heartbeat(alive_key: str) -> None:
            while True:
                await asyncio.sleep(REDIS_ALIVE_REFRESH_SECONDS)
                pool = redis_client.redis_pool
                if pool is None:
                    return
                with suppress(Exception):
                    await pool.expire(alive_key, REDIS_ALIVE_TTL_SECONDS)

        async def _runner() -> None:
            alive_key = f"{REDIS_ALIVE_KEY_PREFIX}{root_run_uid}"
            hb_task: asyncio.Task[None] | None = None
            pool = redis_client.redis_pool
            if pool is not None:
                with suppress(Exception):
                    await pool.set(alive_key, "1", ex=REDIS_ALIVE_TTL_SECONDS)
                hb_task = asyncio.create_task(_alive_heartbeat(alive_key), name=f"yp-alive-{root_run_uid}")
            try:
                await coro_factory()
            except asyncio.CancelledError:
                logger.info(f"后台 Run 协程已取消: root_run_uid={root_run_uid}")
            except Exception:
                logger.exception(f"后台 Run 执行未捕获异常: root_run_uid={root_run_uid}")
            finally:
                if hb_task is not None and not hb_task.done():
                    hb_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await hb_task
                active_pool = redis_client.redis_pool
                if active_pool is not None:
                    with suppress(Exception):
                        await active_pool.delete(alive_key)
                current = asyncio.current_task()
                if self._tasks.get(root_run_uid) is current:
                    self._tasks.pop(root_run_uid, None)
                    self._cancel_events.pop(root_run_uid, None)
                    self.unregister_steer_handler(root_run_uid)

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

    async def _drain_redis_steer_queue(self, pool: object, root_run_uid: str) -> None:
        """从 Redis 补充队列弹出属于本进程活跃 Run 的条目并投递到本地句柄。"""
        if root_run_uid not in self._steer_handlers and not self.has_active_local_task(root_run_uid):
            return
        q_key = f"{REDIS_STEER_QUEUE_PREFIX}{root_run_uid}"
        while True:
            raw = await pool.lpop(q_key)  # type: ignore[attr-defined]
            if raw is None:
                break
            text = raw.decode("utf-8", errors="ignore") if isinstance(raw, bytes) else str(raw)
            try:
                data = json.loads(text)
                item = ContextSupplementItem(
                    message_uid=str(data.get("message_uid") or ""),
                    content=str(data.get("content") or ""),
                    attachment_uids=[str(x) for x in (data.get("attachment_uids") or []) if x],
                    mode=str(data.get("mode") or "steer"),
                    enqueue_id=data.get("enqueue_id"),
                )
            except Exception:
                continue
            if item.message_uid:
                tombstone_key = f"{REDIS_STEER_CANCEL_TOMBSTONE_PREFIX}{root_run_uid}:{item.message_uid}"
                cancelled_in_flight = False
                with suppress(Exception):
                    cancelled_in_flight = bool(await pool.exists(tombstone_key))  # type: ignore[attr-defined]
                if cancelled_in_flight:
                    ack_key = f"{REDIS_STEER_CANCEL_ACK_PREFIX}{root_run_uid}:{item.message_uid}"
                    with suppress(Exception):
                        await pool.set(ack_key, "1", ex=REDIS_STEER_CANCEL_STATE_TTL_SECONDS)  # type: ignore[attr-defined]
                    continue
                await self.push_supplement_async(root_run_uid, item)

    async def start_cancel_listener(self) -> None:
        """在启用 Redis 时启动后台控制信号监听协程（断线自动指数退避重连），接收取消与动态补充上下文广播。"""
        if redis_client.redis_pool is None:
            return
        if self._cancel_listener_task is not None and not self._cancel_listener_task.done():
            return

        async def _listen() -> None:
            backoff = 1.0
            channels = (REDIS_CANCEL_CHANNEL, REDIS_STEER_CHANNEL, REDIS_STEER_CANCEL_CHANNEL)
            while True:
                active_pool = redis_client.redis_pool
                if active_pool is None:
                    return
                pubsub = active_pool.pubsub()
                try:
                    await pubsub.subscribe(*channels)
                    backoff = 1.0
                    while True:
                        msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                        if msg and msg.get("type") == "message":
                            raw_ch = msg.get("channel")
                            ch = raw_ch.decode("utf-8", errors="ignore") if isinstance(raw_ch, bytes) else str(raw_ch or "")
                            raw = msg.get("data")
                            data_str = raw.decode("utf-8", errors="ignore") if isinstance(raw, bytes) else str(raw or "")
                            if ch == REDIS_CANCEL_CHANNEL and data_str:
                                self._cancel_local(data_str)
                            elif ch == REDIS_STEER_CHANNEL and data_str:
                                await self._drain_redis_steer_queue(active_pool, data_str)
                            elif ch == REDIS_STEER_CANCEL_CHANNEL and data_str:
                                try:
                                    payload = json.loads(data_str)
                                    r_uid = str(payload.get("root_run_uid") or "")
                                    m_uid = str(payload.get("message_uid") or "")
                                    if r_uid and m_uid:
                                        if self._cancel_supplement_local(r_uid, m_uid):
                                            ack_key = f"{REDIS_STEER_CANCEL_ACK_PREFIX}{r_uid}:{m_uid}"
                                            with suppress(Exception):
                                                await active_pool.set(ack_key, "1", ex=REDIS_STEER_CANCEL_STATE_TTL_SECONDS)
                                except Exception:
                                    pass
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning(f"Redis 控制广播监听协程异常，将在 {backoff:.1f}s 后自动重连: {type(exc).__name__}: {exc}")
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2.0, 15.0)
                finally:
                    try:
                        await pubsub.unsubscribe(*channels)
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
        """停止并清理 Redis 控制广播监听协程。"""
        task = self._cancel_listener_task
        self._cancel_listener_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def shutdown_all(self, timeout: float = 5.0) -> None:
        """优雅停机：先停止监听并取消所有在途后台 Run 协程，等待清理完成。"""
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
