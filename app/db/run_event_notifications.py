# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 17:01:48
# @Author  : yangyuexiong
# @File    : run_event_notifications.py

"""使用 PostgreSQL 通知唤醒同一 API 进程中的运行和工作区观察连接。"""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager

import asyncpg
from loguru import logger
from sqlalchemy.engine import make_url

CHANNEL = "yp_run_event"


class RunEventNotifications:
    """共享一条监听连接，按运行或工作区键分发唤醒信号。"""

    def __init__(self) -> None:
        """创建本进程的订阅表，连接就绪前由观察端定时检查。"""
        self.ready = False
        self._subscribers: dict[str, set[asyncio.Event]] = {}

    @contextmanager
    def subscribe(self, key: str, changed: asyncio.Event | None = None) -> Iterator[asyncio.Event]:
        """注册观察连接，在断开或完成时释放订阅。"""
        if changed is None:
            changed = asyncio.Event()
        subscribers = self._subscribers.setdefault(key, set())
        subscribers.add(changed)
        try:
            yield changed
        finally:
            subscribers.remove(changed)
            if not subscribers:
                self._subscribers.pop(key)

    def _notify(self, connection: asyncpg.Connection, pid: int, channel: str, key: str) -> None:
        """通知观察对应资源的连接从数据库续读。"""
        for changed in self._subscribers.get(key, ()):
            changed.set()

    async def listen(self, database_url: str) -> None:
        """维护 PostgreSQL 专用监听连接，重连时唤醒所有游标。"""
        dsn = make_url(database_url).set(drivername="postgresql").render_as_string(hide_password=False)
        while True:
            connection = None
            closed = asyncio.Event()

            def disconnected(_connection: asyncpg.Connection) -> None:
                """提示监听循环连接已关闭。"""
                closed.set()

            try:
                connection = await asyncpg.connect(dsn, timeout=3)
                connection.add_termination_listener(disconnected)
                await connection.add_listener(CHANNEL, self._notify)
                self.ready = True
                for subscribers in self._subscribers.values():
                    for changed in subscribers:
                        changed.set()
                await closed.wait()
            except (OSError, TimeoutError, asyncpg.PostgresError, asyncpg.InterfaceError) as exc:
                logger.warning("运行事件监听暂不可用：{}", type(exc).__name__)
            finally:
                self.ready = False
                if connection is not None and not connection.is_closed():
                    connection.terminate()
            await asyncio.sleep(1)
