# @Time    : 2026-12-10 16:05:00
# @Author  : yangyuexiong
# @File    : event_bus.py

import asyncio
import json
import time
from collections.abc import AsyncGenerator
from typing import Any

from loguru import logger
from sqlalchemy import func, select

from app.core.enums import RunState
from app.db import redis_client
from app.db.session import AsyncSessionLocal
from app.models.runs.agent_run import AgentRun
from app.models.runs.run_event import RunEvent

TERMINAL_EVENT_TYPES = {
    "RUN_FINISHED",
    "RUN_ERROR",
}

TERMINAL_RUN_STATES = {
    RunState.COMPLETED,
    RunState.FAILED,
    RunState.CANCELLED,
    RunState.TIMED_OUT,
    RunState.WAITING_RESUME,
}

REDIS_SEQ_KEY_PREFIX = "yp:run:seq:"
REDIS_EVENT_CHANNEL_PREFIX = "yp:run:ev:"
REDIS_SEQ_TTL_SECONDS = 86400

_REDIS_ALLOC_SEQ_SCRIPT = """
if redis.call("EXISTS", KEYS[1]) == 0 then
    redis.call("SET", KEYS[1], tonumber(ARGV[1]), "EX", tonumber(ARGV[2]))
end
local next_val = redis.call("INCR", KEYS[1])
redis.call("EXPIRE", KEYS[1], tonumber(ARGV[2]))
return next_val
"""


def format_sse_frame(seq: int, payload: dict[str, Any]) -> str:
    """将 AG-UI 事件封装为带递增 ID 的标准 SSE 帧。"""
    encoded = json.dumps(payload, ensure_ascii=False)
    return f"id: {seq}\nevent: message\ndata: {encoded}\n\n"


def _get_active_redis() -> Any:
    """返回当前活跃的共享 Redis 客户端；未启用 Redis 时返回 None。"""
    return redis_client.redis_pool


async def _close_pubsub(pubsub: Any, channel: str) -> None:
    """安全退订并关闭 Redis Pub/Sub 连接。"""
    try:
        await pubsub.unsubscribe(channel)
    except Exception:
        pass
    try:
        close_fn = getattr(pubsub, "aclose", None) or getattr(pubsub, "close", None)
        if close_fn:
            await close_fn()
    except Exception:
        pass


class RunEventBus:
    """写前落库（Write-Ahead）+ 双模式事件总线（InMemory / Redis PubSub + INCR），支撑 SSE Last-Event-ID 断线恢复。"""

    def __init__(self) -> None:
        """初始化本地模式序号锁、序号缓存与活跃订阅队列映射。"""
        self._seq_locks: dict[tuple[int, str], asyncio.Lock] = {}
        self._seq_counters: dict[str, int] = {}
        self._subscribers: dict[str, set[asyncio.Queue[tuple[int, dict[str, Any]]]]] = {}

    def _get_lock(self, root_run_uid: str) -> asyncio.Lock:
        """获取当前事件循环下指定根 Run 的序号分配锁（仅本地内存模式使用）。"""
        loop_key = (id(asyncio.get_running_loop()), root_run_uid)
        lock = self._seq_locks.get(loop_key)
        if lock is None:
            lock = asyncio.Lock()
            self._seq_locks[loop_key] = lock
        return lock

    async def _allocate_seq_redis(self, pool: Any, db: Any, root_run_uid: str) -> int:
        """通过 Redis 原子 Lua 脚本分配严格递增序号，消除冷启动初始化与 TTL 过期竞态。"""
        seq_key = f"{REDIS_SEQ_KEY_PREFIX}{root_run_uid}"
        seed_seq = 0
        if not await pool.exists(seq_key):
            max_seq = (
                await db.execute(select(func.max(RunEvent.seq)).where(RunEvent.root_run_uid == root_run_uid))
            ).scalar()
            seed_seq = int(max_seq or 0)
        if hasattr(pool, "eval"):
            next_seq = int(await pool.eval(_REDIS_ALLOC_SEQ_SCRIPT, 1, seq_key, seed_seq, REDIS_SEQ_TTL_SECONDS))
            return next_seq
        if seed_seq or not await pool.exists(seq_key):
            await pool.set(seq_key, seed_seq, nx=True, ex=REDIS_SEQ_TTL_SECONDS)
        next_seq = int(await pool.incr(seq_key))
        await pool.expire(seq_key, REDIS_SEQ_TTL_SECONDS)
        return next_seq

    async def publish(
        self,
        *,
        session_uid: str,
        root_run_uid: str,
        run_uid: str,
        payload: dict[str, Any],
    ) -> int:
        """先持久化写入 yp_run_event，再按当前模式经 Redis Pub/Sub 或内存队列扇出推送。"""
        event_type = str(payload.get("type", "CUSTOM"))
        is_terminal = event_type in TERMINAL_EVENT_TYPES
        lock = self._get_lock(root_run_uid)
        pool = _get_active_redis()
        if pool is not None:
            async with lock:
                async with AsyncSessionLocal() as db:
                    next_seq = await self._allocate_seq_redis(pool, db, root_run_uid)
                    event_row = RunEvent(
                        session_uid=session_uid,
                        root_run_uid=root_run_uid,
                        run_uid=run_uid,
                        seq=next_seq,
                        event_type=event_type,
                        payload_json=payload,
                    )
                    db.add(event_row)
                    await db.commit()

                channel = f"{REDIS_EVENT_CHANNEL_PREFIX}{root_run_uid}"
                envelope = json.dumps({"seq": next_seq, "payload": payload}, ensure_ascii=False)
                try:
                    await pool.publish(channel, envelope)
                except Exception:
                    logger.warning(f"Redis Pub/Sub 发布失败，事件已安全落库: root_run_uid={root_run_uid}, seq={next_seq}")

                for queue in list(self._subscribers.get(root_run_uid, set())):
                    try:
                        queue.put_nowait((next_seq, payload))
                    except asyncio.QueueFull:
                        pass

            if is_terminal and not lock.locked():
                self._seq_locks.pop((id(asyncio.get_running_loop()), root_run_uid), None)
            return next_seq

        async with lock:
            async with AsyncSessionLocal() as db:
                if root_run_uid not in self._seq_counters:
                    max_seq = (
                        await db.execute(select(func.max(RunEvent.seq)).where(RunEvent.root_run_uid == root_run_uid))
                    ).scalar()
                    self._seq_counters[root_run_uid] = int(max_seq or 0)
                next_seq = self._seq_counters[root_run_uid] + 1
                self._seq_counters[root_run_uid] = next_seq

                event_row = RunEvent(
                    session_uid=session_uid,
                    root_run_uid=root_run_uid,
                    run_uid=run_uid,
                    seq=next_seq,
                    event_type=event_type,
                    payload_json=payload,
                )
                db.add(event_row)
                await db.commit()

            for queue in list(self._subscribers.get(root_run_uid, set())):
                try:
                    queue.put_nowait((next_seq, payload))
                except asyncio.QueueFull:
                    pass

            if is_terminal:
                self._seq_counters.pop(root_run_uid, None)

        if is_terminal and not lock.locked():
            self._seq_locks.pop((id(asyncio.get_running_loop()), root_run_uid), None)
        return next_seq

    async def _iter_payloads_redis(
        self,
        *,
        pool: Any,
        root_run_uid: str,
        after_seq: int = 0,
        heartbeat_seconds: float = 15.0,
    ) -> AsyncGenerator[tuple[int | None, dict[str, Any] | None], None]:
        """Redis 模式：先订阅 Pub/Sub 频道，再回放数据库历史帧，最后去重切入实时流并周期性兜底校验终态。"""
        channel = f"{REDIS_EVENT_CHANNEL_PREFIX}{root_run_uid}"
        pubsub = pool.pubsub()
        await pubsub.subscribe(channel)
        last_sent_seq = max(0, after_seq)
        terminal_seen = False

        try:
            async with AsyncSessionLocal() as db:
                stmt = (
                    select(RunEvent)
                    .where(RunEvent.root_run_uid == root_run_uid, RunEvent.seq > after_seq)
                    .order_by(RunEvent.seq.asc())
                )
                history = (await db.execute(stmt)).scalars().all()
                run_row = (await db.execute(select(AgentRun).where(AgentRun.run_uid == root_run_uid))).scalars().first()
                run_state = run_row.state if run_row else None

            for row in history:
                last_sent_seq = row.seq
                yield row.seq, row.payload_json
                if row.event_type in TERMINAL_EVENT_TYPES:
                    terminal_seen = True

            if terminal_seen or run_state in TERMINAL_RUN_STATES:
                return

            last_activity = time.monotonic()
            poll_slice = min(1.0, max(0.05, heartbeat_seconds))

            while True:
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=poll_slice)
                if msg and msg.get("type") == "message":
                    raw_data = msg.get("data")
                    if isinstance(raw_data, bytes):
                        raw_text = raw_data.decode("utf-8", errors="ignore")
                    else:
                        raw_text = str(raw_data or "")
                    try:
                        parsed = json.loads(raw_text)
                        seq = int(parsed["seq"])
                        payload = parsed["payload"]
                    except Exception:
                        continue

                    if seq <= last_sent_seq:
                        continue
                    if seq > last_sent_seq + 1:
                        for gap_attempt in range(4):
                            async with AsyncSessionLocal() as db:
                                missed = (
                                    await db.execute(
                                        select(RunEvent)
                                        .where(RunEvent.root_run_uid == root_run_uid, RunEvent.seq > last_sent_seq)
                                        .order_by(RunEvent.seq.asc())
                                    )
                                ).scalars().all()
                            for row in missed:
                                if row.seq <= last_sent_seq:
                                    continue
                                if row.seq >= seq and last_sent_seq < seq - 1 and gap_attempt < 3:
                                    break
                                last_sent_seq = row.seq
                                last_activity = time.monotonic()
                                yield row.seq, row.payload_json
                                if row.event_type in TERMINAL_EVENT_TYPES:
                                    return
                            if last_sent_seq >= seq - 1 or gap_attempt >= 3:
                                break
                            await asyncio.sleep(0.03)
                        if seq <= last_sent_seq:
                            continue
                    last_sent_seq = seq
                    last_activity = time.monotonic()
                    yield seq, payload
                    if payload.get("type") in TERMINAL_EVENT_TYPES:
                        return
                    continue

                if time.monotonic() - last_activity >= heartbeat_seconds:
                    async with AsyncSessionLocal() as db:
                        missed = (
                            await db.execute(
                                select(RunEvent)
                                .where(RunEvent.root_run_uid == root_run_uid, RunEvent.seq > last_sent_seq)
                                .order_by(RunEvent.seq.asc())
                            )
                        ).scalars().all()
                        run_row = (await db.execute(select(AgentRun).where(AgentRun.run_uid == root_run_uid))).scalars().first()
                        run_state = run_row.state if run_row else None

                    for row in missed:
                        last_sent_seq = row.seq
                        yield row.seq, row.payload_json
                        if row.event_type in TERMINAL_EVENT_TYPES:
                            return

                    if run_state in TERMINAL_RUN_STATES:
                        return

                    last_activity = time.monotonic()
                    yield None, None
        finally:
            await _close_pubsub(pubsub, channel)

    async def iter_event_payloads(
        self,
        *,
        root_run_uid: str,
        after_seq: int = 0,
        heartbeat_seconds: float = 15.0,
    ) -> AsyncGenerator[tuple[int | None, dict[str, Any] | None], None]:
        """以结构化 (seq, payload) 形式回放并实时订阅事件流；心跳帧返回 (None, None)。"""
        pool = _get_active_redis()
        if pool is not None:
            async for item in self._iter_payloads_redis(
                pool=pool,
                root_run_uid=root_run_uid,
                after_seq=after_seq,
                heartbeat_seconds=heartbeat_seconds,
            ):
                yield item
            return

        queue: asyncio.Queue[tuple[int, dict[str, Any]]] = asyncio.Queue(maxsize=2048)
        bucket = self._subscribers.setdefault(root_run_uid, set())
        bucket.add(queue)
        last_sent_seq = max(0, after_seq)
        terminal_seen = False

        try:
            async with AsyncSessionLocal() as db:
                stmt = (
                    select(RunEvent)
                    .where(RunEvent.root_run_uid == root_run_uid, RunEvent.seq > after_seq)
                    .order_by(RunEvent.seq.asc())
                )
                history = (await db.execute(stmt)).scalars().all()
                run_row = (await db.execute(select(AgentRun).where(AgentRun.run_uid == root_run_uid))).scalars().first()
                run_state = run_row.state if run_row else None

            for row in history:
                last_sent_seq = row.seq
                yield row.seq, row.payload_json
                if row.event_type in TERMINAL_EVENT_TYPES:
                    terminal_seen = True

            if terminal_seen or run_state in TERMINAL_RUN_STATES:
                return

            while True:
                try:
                    seq, payload = await asyncio.wait_for(queue.get(), timeout=heartbeat_seconds)
                except asyncio.TimeoutError:
                    async with AsyncSessionLocal() as db:
                        missed = (
                            await db.execute(
                                select(RunEvent)
                                .where(RunEvent.root_run_uid == root_run_uid, RunEvent.seq > last_sent_seq)
                                .order_by(RunEvent.seq.asc())
                            )
                        ).scalars().all()
                        run_row = (await db.execute(select(AgentRun).where(AgentRun.run_uid == root_run_uid))).scalars().first()
                        run_state = run_row.state if run_row else None

                    for row in missed:
                        last_sent_seq = row.seq
                        yield row.seq, row.payload_json
                        if row.event_type in TERMINAL_EVENT_TYPES:
                            return

                    if run_state in TERMINAL_RUN_STATES:
                        return
                    yield None, None
                    continue

                if seq <= last_sent_seq:
                    continue
                if seq > last_sent_seq + 1:
                    async with AsyncSessionLocal() as db:
                        missed = (
                            await db.execute(
                                select(RunEvent)
                                .where(RunEvent.root_run_uid == root_run_uid, RunEvent.seq > last_sent_seq)
                                .order_by(RunEvent.seq.asc())
                            )
                        ).scalars().all()
                    for row in missed:
                        last_sent_seq = row.seq
                        yield row.seq, row.payload_json
                        if row.event_type in TERMINAL_EVENT_TYPES:
                            return
                    if seq <= last_sent_seq:
                        continue
                last_sent_seq = seq
                yield seq, payload
                if payload.get("type") in TERMINAL_EVENT_TYPES:
                    return
        finally:
            bucket.discard(queue)
            if not bucket:
                self._subscribers.pop(root_run_uid, None)

    async def stream_events(
        self,
        *,
        root_run_uid: str,
        after_seq: int = 0,
        heartbeat_seconds: float = 15.0,
    ) -> AsyncGenerator[str, None]:
        """先订阅实时缓冲（Redis Pub/Sub 或内存队列），再按游标回放数据库历史事件，最后去重无缝切换实时流。"""
        async for seq, payload in self.iter_event_payloads(
            root_run_uid=root_run_uid,
            after_seq=after_seq,
            heartbeat_seconds=heartbeat_seconds,
        ):
            if seq is None or payload is None:
                yield ": heartbeat\n\n"
            else:
                yield format_sse_frame(seq, payload)


run_event_bus = RunEventBus()
