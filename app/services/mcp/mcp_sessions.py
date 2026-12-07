# -*- coding: utf-8 -*-
# @Time    : 2026-11-23 22:00:00
# @Author  : yangyuexiong
# @File    : mcp_sessions.py

"""由 Worker 持有 Run 的 MCP 会话；持久化归属、串行调用并显式终止丢失状态的运行。"""

import asyncio
import base64
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import timedelta
import hashlib
import hmac
import json
import time

from sqlalchemy import and_, or_, select, update, delete
from cryptography.fernet import Fernet
from loguru import logger
from uuid import uuid4

from app.core.config import BaseConfig, get_config
from app.core.enums import McpTransport, RunState
from app.models.runs.agent_run import AgentRun
from app.models.runs.run_mcp_resource import RunMcpSessionLease
from app.models.base import shanghai_now
from app.services.mcp.mcp_policy import McpApprovalSettings
from app.services.runs.run_access_monitor import revalidate_run_access
from app.services.mcp.mcp_sdk import McpHttpSessionExpired, is_mcp_timeout
from app.services.mcp import mcp_tools
from app.services.models.provider_credentials import encrypt_credentials
from app.services.runs.run_manager import TERMINAL_STATES, RunConflictError, fail_lost_mcp_session
from app.services.tools.tool_delivery import ToolNotSentError
from app.services.tools.tool_registry import require_active_tool_run
from app.services.tools.user_tools import load_run_tool


_OWNER_LEASE = timedelta(seconds=30)
_CLEANUP_RETRY_WINDOW = timedelta(hours=24)


class McpSessionLostError(ToolNotSentError):
    """会话状态不可恢复；本次未发送业务请求，不能悄悄新建会话继续原任务。"""


@dataclass(frozen=True, kw_only=True)
class McpSessionSettings:
    """固定 Worker 会话池的配额、存活时限和签名密钥。"""

    idle_seconds: int
    lifetime_seconds: int
    max_per_run: int
    max_per_worker: int
    signing_key: bytes = field(repr=False)

    @classmethod
    def capture(cls, config: BaseConfig | None = None) -> "McpSessionSettings":
        """在建立会话池之前提取部署配置。"""
        source = config if config is not None else get_config()
        return cls(
            idle_seconds=source.MCP_SESSION_IDLE_SECONDS,
            lifetime_seconds=source.MCP_SESSION_MAX_SECONDS,
            max_per_run=source.MCP_SESSION_MAX_PER_RUN,
            max_per_worker=source.MCP_SESSION_MAX_PER_WORKER,
            signing_key=source.SECRET_KEY.encode(),
        )


@dataclass
class _Entry:
    """同一任务内进入与退出 SDK 传输上下文，避免跨任务取消作用域。"""

    run_id: str
    key: tuple
    stateful: bool
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=1))
    created: float = field(default_factory=time.monotonic)
    touched: float = field(default_factory=time.monotonic)
    approval_paused_at: float | None = None
    task: asyncio.Task | None = None
    operation_task: asyncio.Task | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    tool_ids: set[int] = field(default_factory=set)

    def exceeded_time_limit(self, settings: McpSessionSettings, now: float, *, check_idle: bool) -> bool:
        """判断启用的会话预算是否耗尽，调用进行中只检查累计存活预算。"""
        return (
            settings.lifetime_seconds > 0 and now - self.created >= settings.lifetime_seconds
            or check_idle and settings.idle_seconds > 0 and now - self.touched >= settings.idle_seconds
        )


class RunMcpSessions:
    """小接口封装连接归属、审批保活、资源配额、调用顺序与退出回收。"""

    def __init__(self, sessions, worker_id: str, *, settings: McpSessionSettings | None = None) -> None:
        """每个 Worker 启动身份只构造一个池；重启不能继承进程内协议状态。"""
        self.sessions = sessions
        self.worker_id = worker_id
        self.settings = settings if settings is not None else McpSessionSettings.capture()
        self.entries: dict[tuple, _Entry] = {}
        self.lost: set[str] = set()
        self.lock = asyncio.Lock()
        self.closed = False

    async def _own(self, run_id: str, owner_id: int, lease_token: str) -> None:
        """业务租约与资源归属分离；审批只释放业务租约，不转移 MCP 状态。"""
        async with self.sessions.begin() as db:
            run = await require_active_tool_run(db, run_id, owner_id, lease_token, enabled=lambda item: item.id == run_id)
            if run is None or run.owner_id != owner_id or run.state != RunState.RUNNING or run.lease_token != lease_token:
                raise RunConflictError("MCP 会话调用未持有运行租约")
            now = shanghai_now(naive=True)
            if run.mcp_worker_id is not None and (run.mcp_worker_id != self.worker_id or run.mcp_owner_expires_at is None or run.mcp_owner_expires_at <= now):
                raise McpSessionLostError("MCP 会话拥有者已失效；原业务状态不能自动转移")
            result = await db.execute(
                update(AgentRun)
                .where(
                    AgentRun.id == run_id,
                    AgentRun.state == RunState.RUNNING,
                    AgentRun.lease_token == lease_token,
                    AgentRun.lease_expires_at > now,
                    (AgentRun.mcp_worker_id.is_(None) | (AgentRun.mcp_owner_expires_at > now)),
                    (AgentRun.mcp_worker_id.is_(None)) | (AgentRun.mcp_worker_id == self.worker_id),
                )
                .values(mcp_worker_id=self.worker_id, mcp_owner_expires_at=now + _OWNER_LEASE)
            )
            if result.rowcount != 1:
                raise RunConflictError("MCP 会话归属竞争失败")

    async def _require_call_access(self, run_id: str, owner_id: int, lease_token: str, tool_id: int | None) -> None:
        """等待同连接上的调用完成后重新读取租约和指定工具授权。"""
        async with self.sessions() as db:
            run = await require_active_tool_run(db, run_id, owner_id, lease_token, enabled=lambda item: item.id == run_id)
            now = shanghai_now(naive=True)
            if run.mcp_worker_id != self.worker_id or run.mcp_owner_expires_at is None or run.mcp_owner_expires_at <= now:
                raise McpSessionLostError("MCP 会话拥有者已失效；原业务状态不能自动转移")
            if tool_id is not None:
                await load_run_tool(db, run_id, owner_id, tool_id)

    async def invoke(
        self,
        *,
        run_id: str,
        owner_id: int,
        lease_token: str,
        connection_id: int | str,
        config,
        credentials,
        factory,
        operation,
        config_version=None,
        tool_id: int | None = None,
    ):
        """按用户、Run、连接和配置凭据指纹隔离；同连接的业务请求串行执行。"""
        if self.closed or run_id in self.lost:
            raise McpSessionLostError("MCP 会话已关闭或过期，请核实已执行结果后发起新任务")
        await self._own(run_id, owner_id, lease_token)
        fingerprint = hmac.new(
            self.settings.signing_key, json.dumps([config, credentials, config_version], sort_keys=True).encode(), hashlib.sha256,
        ).hexdigest()
        key = (owner_id, run_id, connection_id, fingerprint)
        async with self.lock:
            if self.closed or run_id in self.lost:
                raise McpSessionLostError("MCP 会话已被清理，业务调用尚未发送")
            # 同一连接的执行配置或凭据版本变动不能继承原状态。
            if any(item.key[:3] == key[:3] and item.key != key for item in self.entries.values()):
                self.lost.add(run_id)
                raise McpSessionLostError("同一连接的配置或凭据已变化，不能复用原会话")
            entry = self.entries.get(key)
            if entry is None:
                if (
                    len(self.entries) >= self.settings.max_per_worker
                    or sum(item.run_id == run_id for item in self.entries.values()) >= self.settings.max_per_run
                ):
                    raise ToolNotSentError("MCP 会话资源已达上限，请结束其他任务后重试")
                entry = _Entry(run_id, key, config.get("stateful", True))
                self.entries[key] = entry
        async with entry.lock:
            await self._require_call_access(run_id, owner_id, lease_token, tool_id)
            if self.entries.get(key) is not entry or run_id in self.lost:
                raise McpSessionLostError("MCP 会话已被清理，业务调用尚未发送")
            if tool_id is not None:
                entry.tool_ids.add(tool_id)
            now = time.monotonic()
            self._resume_after_approval(run_id, now)
            if entry.task is not None and (
                entry.task.done()
                or entry.exceeded_time_limit(self.settings, now, check_idle=True)
            ):
                if entry.stateful:
                    await self.close_run(run_id, lost=True)
                    raise McpSessionLostError("MCP 会话已失效，不能自动重建浏览器等业务状态")
                await self._close_entries([entry])
            if entry.task is None:
                entry.created = now
                entry.task = asyncio.create_task(self._serve(entry, factory, config, credentials))
            future = asyncio.get_running_loop().create_future()
            entry.touched = now
            await entry.queue.put((operation, future))
            try:
                return await future
            except asyncio.CancelledError:
                call = entry.operation_task
                if call is not None and not call.done():
                    call.cancel()
                    while not call.done():
                        try:
                            await asyncio.shield(call)
                        except asyncio.CancelledError:
                            continue
                        except Exception:
                            break
                raise
            except McpHttpSessionExpired:
                if entry.stateful:
                    await self.close_run(run_id, lost=True)
                else:
                    await self._close_entries([entry])
                raise
            except Exception:
                if run_id in self.lost:
                    await self.close_run(run_id, lost=True)
                raise
            finally:
                entry.touched = time.monotonic()

    async def _serve(self, entry: _Entry, factory, config, credentials) -> None:
        """拥有者任务管理连接，每次业务操作独立响应超时与取消。"""
        pending = None
        resource_id = None
        control = None
        try:
            async with factory() as session:
                control = getattr(session, "remote_control", None)
                session_id = control.get_session_id() if hasattr(control, "get_session_id") else None
                if session_id:
                    now = shanghai_now(naive=True)
                    resource_id = str(uuid4())
                    payload = json.dumps(
                        {
                            "url": config,
                            "credentials": credentials,
                            "session_id": session_id,
                            "protocol_version": session.protocol_version,
                        }
                    )
                    async with self.sessions.begin() as db:
                        db.add(
                            RunMcpSessionLease(
                                id=resource_id,
                                run_id=entry.run_id,
                                encrypted_payload=_cipher(self.settings.signing_key).encrypt(payload.encode()).decode(),
                                retired=False,
                                expires_at=now + _OWNER_LEASE,
                                next_attempt_at=now,
                            )
                        )
                while True:
                    operation, pending = await entry.queue.get()
                    if pending.cancelled():
                        continue
                    call = entry.operation_task = asyncio.create_task(operation(session))
                    try:
                        result = await call
                    except asyncio.CancelledError:
                        if asyncio.current_task().cancelling():
                            raise
                        if not pending.done():
                            pending.set_exception(McpSessionLostError("MCP 请求已中断"))
                    except Exception as exc:
                        if not isinstance(exc, McpHttpSessionExpired) and not is_mcp_timeout(exc):
                            raise
                        if not pending.done():
                            pending.set_exception(exc)
                    else:
                        if not pending.done():
                            pending.set_result(result)
                    finally:
                        entry.operation_task = None
                    pending = None
        except BaseException as exc:
            if entry.stateful:
                self.lost.add(entry.run_id)
            if pending is not None and not pending.done():
                pending.set_exception(exc if isinstance(exc, Exception) else McpSessionLostError("MCP 会话被中断"))
            while not entry.queue.empty():
                _, waiting = entry.queue.get_nowait()
                if not waiting.done():
                    waiting.set_exception(McpSessionLostError("MCP 协议初始化失败或连接已丢失"))
            # 初始化期间队列尚未来到也必须让调用者看见 task.done()。
        finally:
            if resource_id is not None:
                # 已确认删除才丢弃凭单；数据库不可用时保留给其他 Worker，不覆盖业务结果。
                with suppress(Exception):
                    async with self.sessions.begin() as db:
                        if getattr(control, "terminated", False):
                            await db.execute(delete(RunMcpSessionLease).where(RunMcpSessionLease.id == resource_id))
                        else:
                            await db.execute(
                                update(RunMcpSessionLease)
                                .where(RunMcpSessionLease.id == resource_id)
                                .values(retired=True, expires_at=shanghai_now(naive=True))
                            )

    def pause_for_approval(self, run_id: str) -> None:
        """人工审批等待不消耗既有协议会话的空闲或累计预算。"""
        now = time.monotonic()
        for entry in self.entries.values():
            if entry.run_id == run_id and entry.approval_paused_at is None:
                entry.approval_paused_at = now

    def used_tool_ids(self, run_id: str) -> set[int]:
        """返回 Run 已建立会话的工具，供运行租约监视复核。"""
        return {tool_id for entry in self.entries.values() if entry.run_id == run_id for tool_id in entry.tool_ids}

    def _resume_after_approval(self, run_id: str, now: float) -> None:
        """恢复原连接的有效计时，不重建协议会话或清零此前已用预算。"""
        for entry in self.entries.values():
            if entry.run_id == run_id and entry.approval_paused_at is not None:
                waited = max(0.0, now - entry.approval_paused_at)
                entry.created += waited
                entry.touched += waited
                entry.approval_paused_at = None

    async def close_run(self, run_id: str, *, lost: bool = False) -> None:
        """取消会触发协议尽力通知及传输退出；不能撤回远端副作用。"""
        if lost:
            self.lost.add(run_id)
        async with self.lock:
            entries = [entry for entry in self.entries.values() if entry.run_id == run_id]
            for entry in entries:
                self.entries.pop(entry.key, None)
        await self._close_entries(entries)

    async def _close_entries(self, entries: list[_Entry]) -> None:
        """清理指定连接；无状态连接可保留归属并在下次调用时重建。"""
        tasks = [entry.task for entry in entries if entry.task is not None]
        for task in tasks:
            task.cancel()
        if tasks:
            closing = asyncio.gather(*tasks, return_exceptions=True)
            # 外层工具预算和 MCP 预算可能同时取消调用者，不能把第二次取消传给资源拥有者。
            while not closing.done():
                try:
                    await asyncio.shield(closing)
                except asyncio.CancelledError:
                    continue
        for entry in entries:
            entry.task = None

    async def sweep(self) -> None:
        """审批期间暂停资源计时并保活归属，持续检查撤权、连接丢失和终态。"""
        for run_id in list(self.lost):
            async with self.sessions.begin() as db:
                await fail_lost_mcp_session(db, run_id)
                run = await db.get(AgentRun, run_id)
                if run is None or run.state in TERMINAL_STATES:
                    self.lost.discard(run_id)
        run_ids = {entry.run_id for entry in self.entries.values()}
        for run_id in run_ids:
            entries = [entry for entry in self.entries.values() if entry.run_id == run_id]
            async with self.sessions() as db:
                run = await db.get(AgentRun, run_id)
                if run is None or run.state in TERMINAL_STATES or run.state == RunState.CANCEL_REQUESTED or run.mcp_worker_id != self.worker_id:
                    close = True
                elif run.state == RunState.WAITING_FOR_APPROVAL or run.state == RunState.QUEUED:

                    try:
                        close, _ = await revalidate_run_access(
                            db,
                            run,
                            {tool_id for entry in entries for tool_id in entry.tool_ids},
                            frozenset(),
                            None,
                            lambda: McpApprovalSettings.capture(get_config()),
                            running=False,
                        )
                    except Exception:
                        close = True
                else:
                    # 有活跃租约时，执行器监视任务负责复核权限。
                    close = False
            if close:
                await self.close_run(run_id, lost=True)
                async with self.sessions.begin() as db:
                    await fail_lost_mcp_session(db, run_id)
                continue
            now = time.monotonic()
            waiting = run.state == RunState.WAITING_FOR_APPROVAL
            if waiting:
                self.pause_for_approval(run_id)
            else:
                self._resume_after_approval(run_id, now)
            entries = [entry for entry in self.entries.values() if entry.run_id == run_id]
            expired = [
                entry for entry in entries
                if entry.task is not None
                and (
                    entry.task.done()
                    or not waiting
                    and (entry.stateful or not entry.lock.locked())
                    and entry.exceeded_time_limit(self.settings, now, check_idle=not entry.lock.locked())
                )
            ]
            if any(entry.stateful for entry in expired):
                await self.close_run(run_id, lost=True)
                async with self.sessions.begin() as db:
                    await fail_lost_mcp_session(db, run_id)
            else:
                for entry in expired:
                    async with entry.lock:
                        if entry.task is not None and (entry.task.done() or entry.touched <= now):
                            await self._close_entries([entry])
                async with self.sessions.begin() as db:
                    heartbeat_at = shanghai_now(naive=True)
                    await db.execute(
                        update(AgentRun)
                        .where(
                            AgentRun.id == run_id,
                            AgentRun.mcp_worker_id == self.worker_id,
                            AgentRun.state.in_((RunState.RUNNING, RunState.WAITING_FOR_APPROVAL)),
                        )
                        .values(mcp_owner_expires_at=heartbeat_at + _OWNER_LEASE)
                    )

    async def maintain(self) -> None:
        """独立于 Worker 执行循环轮询，长调用期间也核对资源状态。"""
        while True:
            try:
                async with self.sessions.begin() as db:
                    await expire_mcp_owners(db)
                await self.sweep()
            except Exception as exc:
                from loguru import logger

                logger.error("MCP 会话巡检失败：{}", type(exc).__name__)
            await asyncio.sleep(2)

    async def aclose(self) -> None:
        """进程正常退出时清理全部会话，等待中的 Run 明确结束。"""
        self.closed = True
        for run_id in {entry.run_id for entry in self.entries.values()}:
            await self.close_run(run_id, lost=True)
            with suppress(Exception):
                async with self.sessions.begin() as db:
                    await fail_lost_mcp_session(db, run_id)


def _cipher(signing_key: bytes) -> Fernet:
    """回收凭单使用部署 SECRET_KEY 派生的独立用途密钥，所有 Worker 需保持一致。"""
    key = hashlib.sha256(signing_key + b":mcp-cleanup-v1").digest()
    return Fernet(base64.urlsafe_b64encode(key))


async def cleanup_abandoned_sessions(sessions, *, signing_key: bytes | None = None) -> int:
    """其他 Worker 可回收失主 HTTP 会话，只做控制请求，不继承或重放业务。"""
    now = shanghai_now(naive=True)
    async with sessions() as db:
        rows = (
            await db.execute(
                select(RunMcpSessionLease, AgentRun.state, AgentRun.update_time, AgentRun.mcp_owner_expires_at)
                .join(AgentRun, AgentRun.id == RunMcpSessionLease.run_id)
                .where(
                    RunMcpSessionLease.next_attempt_at <= now,
                    or_(
                        RunMcpSessionLease.retired.is_(True),
                        and_(RunMcpSessionLease.expires_at <= now, AgentRun.mcp_owner_expires_at.is_(None)),
                        AgentRun.state.in_(TERMINAL_STATES),
                        AgentRun.mcp_owner_expires_at <= now,
                    ),
                )
                .limit(8)
            )
        ).all()
    cleaned = 0
    cipher = _cipher(signing_key if signing_key is not None else get_config().SECRET_KEY.encode())

    for resource, run_state, run_updated_at, owner_expires_at in rows:
        # 正常退役记录退役时间，崩溃和终态使用 Run 的时间，即使连接已存活多日。
        cleanup_started_at = resource.expires_at
        if not resource.retired:
            if run_state in TERMINAL_STATES:
                cleanup_started_at = run_updated_at
            elif owner_expires_at is not None:
                cleanup_started_at = owner_expires_at
        succeeded = False
        try:
            payload = json.loads(cipher.decrypt(resource.encrypted_payload.encode()))
            config, credentials = payload["url"], payload["credentials"]
            if (resource.retired or resource.expires_at <= now) and (not isinstance(config, dict) or config.get("stateful", True)):
                async with sessions.begin() as db:
                    await fail_lost_mcp_session(db, resource.run_id)
            if isinstance(config, str):
                # 旧资源收据保留原远端会话的回收信息，业务执行已统一使用固定连接。
                config = {
                    "transport": McpTransport.STREAMABLE_HTTP,
                    "url": config,
                }
                credentials = encrypt_credentials(credentials, {}) if credentials else None
            succeeded = await mcp_tools.terminate_mcp_session(config, credentials, payload["session_id"], payload["protocol_version"])
        except Exception:
            pass
        async with sessions.begin() as db:
            if succeeded or cleanup_started_at + _CLEANUP_RETRY_WINDOW <= now:
                if not succeeded:
                    logger.warning("MCP 远端会话回收已超过重试期限 run_id={} resource_id={}", resource.run_id, resource.id)
                await db.execute(delete(RunMcpSessionLease).where(RunMcpSessionLease.id == resource.id))
                cleaned += 1
            else:
                await db.execute(update(RunMcpSessionLease).where(RunMcpSessionLease.id == resource.id).values(next_attempt_at=now + timedelta(seconds=60)))
    return cleaned


async def maintain_abandoned_sessions(sessions, *, signing_key: bytes) -> None:
    """独立回收控制循环；远端不可达时按凭单节流，不影响资源拥有者的心跳。"""
    while True:
        with suppress(Exception):
            await cleanup_abandoned_sessions(sessions, signing_key=signing_key)
        await asyncio.sleep(2)


async def expire_mcp_owners(db) -> int:
    """任意健康 Worker 回收崩溃拥有者的 Run；绝不接管并重放其业务调用。"""
    ids = (
        await db.scalars(
            select(AgentRun.id)
            .where(
                AgentRun.mcp_worker_id.is_not(None),
                AgentRun.mcp_owner_expires_at <= shanghai_now(naive=True),
                AgentRun.state.in_((RunState.RUNNING, RunState.WAITING_FOR_APPROVAL)),
            )
            .limit(100)
        )
    ).all()
    for run_id in ids:
        with suppress(RunConflictError):
            await fail_lost_mcp_session(db, run_id, expired_only=True)
    return len(ids)
