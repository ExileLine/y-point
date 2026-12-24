# -*- coding: utf-8 -*-
# @Time    : 2026-12-10 11:51:49
# @Author  : yangyuexiong
# @File    : scheduler.py

import asyncio
from contextlib import suppress
from datetime import datetime
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import tempfile
import time
from types import SimpleNamespace

try:
    import fcntl
except ImportError:
    fcntl = None

import pytz

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.schedulers.base import SchedulerNotRunningError
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger
from loguru import logger
from sqlalchemy import select

from app.core.config import get_config
from app.db import redis_client
from app.db.redis_client import get_redis_pool
from app.db.session import AsyncSessionLocal
from app.models.automations.scheduled_task import ScheduledTask

scheduler: AsyncIOScheduler | None = None
_leader_sync_task: asyncio.Task | None = None
_standby_election_task: asyncio.Task | None = None
_active_scheduler_settings = None
_RECONCILE_INTERVAL_SECONDS: float = 15.0
_SYSTEM_STORAGE_GC_JOB_ID = "sys:storage_gc"

_REDIS_LOCK_RENEW_SCRIPT = """
if redis.call("GET", KEYS[1]) == ARGV[1] then
    return redis.call("EXPIRE", KEYS[1], tonumber(ARGV[2]))
end
return 0
"""

_REDIS_LOCK_RELEASE_SCRIPT = """
if redis.call("GET", KEYS[1]) == ARGV[1] then
    return redis.call("DEL", KEYS[1])
end
return 0
"""


def _new_scheduler() -> AsyncIOScheduler:
    """创建全新 AsyncIOScheduler 实例，避免 APScheduler 3.x 停机后复用旧实例导致的假活问题。"""
    return AsyncIOScheduler(
        job_defaults={
            "coalesce": True,
            "max_instances": 1,
            "misfire_grace_time": 300,
        }
    )


def _cancel_leader_sync_task() -> None:
    """在失去调度锁时取消 Leader 同步与对账协程。"""
    global _leader_sync_task
    task = _leader_sync_task
    _leader_sync_task = None
    if task is not None and not task.done():
        task.cancel()


def _stop_scheduler() -> bool:
    """在调度器处于运行状态时停止调度并释放实例，返回是否执行了停止操作。"""
    global scheduler
    current = scheduler
    scheduler = None
    if current is not None and getattr(current, "running", False):
        with suppress(SchedulerNotRunningError, RuntimeError):
            current.shutdown(wait=False)
        return True
    return False


class SchedulerLock:
    def __init__(self) -> None:
        """初始化多 Worker 定时任务调度锁状态。"""
        self._mode: str | None = None
        self._lock_key: str | None = None
        self._lock_token: str | None = None
        self._lock_ttl: int = 60
        self._renew_task: asyncio.Task | None = None
        self._lock_file = None

    async def acquire(self, *, use_redis: bool, app_name: str, lock_ttl: int = 60, lock_file: str | None = None) -> bool:
        """按运行模式抢占分布式 Redis 锁或本机文件锁，防止多 Worker 重复调度。"""
        if self._mode is not None:
            return True

        if use_redis:
            ttl = max(int(lock_ttl), 15)
            lock_key = f"{app_name}:scheduler:leader"
            lock_token = f"{socket.gethostname()}:{os.getpid()}:{secrets.token_hex(8)}"
            pool = await get_redis_pool()
            acquired = await pool.set(lock_key, lock_token, nx=True, ex=ttl)
            if not acquired:
                return False
            self._mode = "redis"
            self._lock_key = lock_key
            self._lock_token = lock_token
            self._lock_ttl = ttl
            self._renew_task = asyncio.create_task(self._renew_loop())
            return True

        path = Path(lock_file) if lock_file else Path(tempfile.gettempdir()) / f"{app_name}_scheduler.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        fp = path.open("a+", encoding="utf-8")
        if fcntl is not None:
            try:
                fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                fp.close()
                return False
        fp.seek(0)
        fp.truncate()
        fp.write(f"{os.getpid()}\n")
        fp.flush()
        self._mode = "file"
        self._lock_file = fp
        return True

    async def _renew_loop(self) -> None:
        """定期续期 Redis 调度锁，锁失效时立即停止本地调度器以避免脑裂。"""
        interval = max(self._lock_ttl / 3, 5)
        while self._mode == "redis":
            await asyncio.sleep(interval)
            try:
                pool = await get_redis_pool()
                renewed = await pool.eval(_REDIS_LOCK_RENEW_SCRIPT, 1, self._lock_key, self._lock_token, self._lock_ttl)
                if not renewed:
                    logger.warning("定时任务调度锁已失效，自动停止当前进程调度器")
                    self._mode = None
                    self._lock_key = None
                    self._lock_token = None
                    _cancel_leader_sync_task()
                    _stop_scheduler()
                    if _active_scheduler_settings is not None:
                        _ensure_standby_election_task(_active_scheduler_settings)
                    return
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("续期定时任务调度锁失败")

    async def release(self) -> None:
        """取消续期任务并释放已持有的 Redis 锁或本机文件锁。"""
        renew_task = self._renew_task
        self._renew_task = None
        if renew_task is not None:
            renew_task.cancel()
            with suppress(asyncio.CancelledError):
                await renew_task

        if self._mode == "redis" and self._lock_key and self._lock_token:
            lock_key = self._lock_key
            lock_token = self._lock_token
            self._mode = None
            self._lock_key = None
            self._lock_token = None
            try:
                pool = await get_redis_pool()
                await pool.eval(_REDIS_LOCK_RELEASE_SCRIPT, 1, lock_key, lock_token)
            except Exception:
                logger.exception("释放 Redis 定时任务调度锁失败")
        elif self._mode == "file" and self._lock_file is not None:
            fp = self._lock_file
            self._mode = None
            self._lock_file = None
            try:
                if fcntl is not None:
                    fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
            finally:
                fp.close()
        else:
            self._mode = None
            self._lock_key = None
            self._lock_token = None


scheduler_lock = SchedulerLock()


def _scheduled_job_id(task_uid: str) -> str:
    return f"sched:{task_uid}"


def _sync_channel_name(app_name: str) -> str:
    return f"{app_name}:scheduler:sync"


def _status_key_name(app_name: str) -> str:
    return f"{app_name}:scheduler:status"


def _local_status_file_path(config=None) -> Path:
    """返回无 Redis 模式下本机多 Worker 与独立调度进程共享的状态快照文件路径。"""
    settings = config or _active_scheduler_settings or get_config()
    lock_file = getattr(settings, "SCHEDULER_LOCK_FILE", None)
    if lock_file:
        return Path(f"{lock_file}.status.json")
    app_name = getattr(settings, "APP_NAME", "y-point") or "y-point"
    return Path(tempfile.gettempdir()) / f"{app_name}_scheduler.status.json"


def _write_local_status(settings, payload: str) -> None:
    """以原子替换方式写入本机调度器状态快照文件，供无 Redis 模式下的非 Leader 进程读取。"""
    status_path = _local_status_file_path(settings)
    tmp_path = status_path.with_name(f"{status_path.name}.{os.getpid()}.tmp")
    with suppress(Exception):
        status_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, status_path)


def is_scheduler_running() -> bool:
    """判断当前进程内 APScheduler 调度器是否处于运行状态。"""
    return bool(scheduler is not None and getattr(scheduler, "running", False))


def count_scheduled_jobs() -> int:
    """返回当前调度器中已挂载的定时自动化 Agent 任务数量（不含内置系统巡检作业）。"""
    current = scheduler
    if current is None or not is_scheduler_running():
        return 0
    return sum(1 for j in current.get_jobs() if str(j.id).startswith("sched:"))


async def _publish_cluster_status(config=None) -> None:
    """由 Leader 进程将当前调度器运行态与任务计数上报到 Redis 或本机状态文件，供多 Worker 一致查询。"""
    settings = config or _active_scheduler_settings or get_config()
    if not is_scheduler_running():
        return
    ttl = max(int(getattr(settings, "SCHEDULER_LOCK_TTL", 60) or 60), 45)
    payload = json.dumps(
        {
            "running": True,
            "active_jobs_count": count_scheduled_jobs(),
            "leader_pid": os.getpid(),
            "updated_at": time.time(),
        },
        ensure_ascii=False,
    )
    pool = redis_client.redis_pool
    if getattr(settings, "REDIS_ENABLED", False) and pool is not None:
        with suppress(Exception):
            await pool.set(_status_key_name(settings.APP_NAME), payload, ex=ttl)
    else:
        _write_local_status(settings, payload)


async def _clear_cluster_status(config=None) -> None:
    """在 Leader 退出时清理 Redis 状态键与本机状态快照文件。"""
    settings = config or _active_scheduler_settings or get_config()
    pool = redis_client.redis_pool
    if getattr(settings, "REDIS_ENABLED", False) and pool is not None:
        with suppress(Exception):
            await pool.delete(_status_key_name(settings.APP_NAME))
    with suppress(Exception):
        _local_status_file_path(settings).unlink(missing_ok=True)


async def broadcast_scheduler_sync(task_uid: str, *, action: str = "sync") -> None:
    """广播定时任务变更事件，确保多 Worker 或独立进程架构下增删改停及时同步到 Leader 调度器。"""
    settings = _active_scheduler_settings or get_config()
    if is_scheduler_running():
        await _publish_cluster_status(settings)
    pool = redis_client.redis_pool
    if not getattr(settings, "REDIS_ENABLED", False) or pool is None:
        return
    payload = json.dumps(
        {
            "task_uid": task_uid,
            "action": action,
            "sender_pid": os.getpid(),
        },
        ensure_ascii=False,
    )
    try:
        await pool.publish(_sync_channel_name(settings.APP_NAME), payload)
    except Exception as exc:
        logger.warning(f"广播定时任务同步事件失败（将由 Leader 周期对账兜底）: task_uid={task_uid}, err={exc}")


async def get_cluster_scheduler_status() -> tuple[bool, int]:
    """返回多 Worker / 独立调度进程集群一致的调度器运行状态与已挂载任务数。"""
    if is_scheduler_running():
        return True, count_scheduled_jobs()
    settings = _active_scheduler_settings or get_config()
    pool = redis_client.redis_pool
    if getattr(settings, "REDIS_ENABLED", False) and pool is not None:
        try:
            raw = await pool.get(_status_key_name(settings.APP_NAME))
            if raw:
                text = raw.decode("utf-8", errors="ignore") if isinstance(raw, bytes) else str(raw)
                parsed = json.loads(text)
                return bool(parsed.get("running", False)), int(parsed.get("active_jobs_count", 0))
        except Exception as exc:
            logger.warning(f"读取 Redis 调度器集群状态失败: err={exc}")
        return False, 0

    status_path = _local_status_file_path(settings)
    if status_path.exists():
        try:
            parsed = json.loads(status_path.read_text(encoding="utf-8"))
            updated_at = float(parsed.get("updated_at") or 0)
            max_age = max(int(getattr(settings, "SCHEDULER_LOCK_TTL", 60) or 60) * 2, 60)
            if time.time() - updated_at <= max_age:
                return bool(parsed.get("running", False)), int(parsed.get("active_jobs_count", 0))
        except Exception as exc:
            logger.warning(f"读取本机调度器状态快照失败: err={exc}")
    return False, 0


async def _sync_single_task_from_db(task_uid: str, action: str = "sync") -> None:
    """在 Leader 进程内按 task_uid 重新加载数据库任务并热同步到 APScheduler。"""
    if not is_scheduler_running():
        return
    if action == "remove":
        remove_scheduled_task_job(task_uid)
        return
    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(
                select(ScheduledTask).where(
                    ScheduledTask.task_uid == task_uid,
                    ScheduledTask.is_deleted == 0,
                )
            )
        ).scalars().first()
    if row and row.is_enabled and (row.trigger_type or "").strip().lower() != "webhook":
        try:
            sync_scheduled_task_job(row)
        except Exception as exc:
            logger.warning(f"Leader 同步定时任务失败: task_uid={task_uid}, err={exc}")
    else:
        remove_scheduled_task_job(task_uid)


async def _reconcile_scheduled_jobs_from_db() -> None:
    """周期性将内存 APScheduler 任务与数据库启用态全量对账，兜底跨 Worker 变更与 Redis 瞬断。"""
    current = scheduler
    if current is None or not is_scheduler_running():
        return
    async with AsyncSessionLocal() as db:
        sched_tasks = (
            await db.execute(
                select(ScheduledTask).where(
                    ScheduledTask.is_deleted == 0,
                    ScheduledTask.is_enabled.is_(True),
                )
            )
        ).scalars().all()
    active_job_ids: set[str] = set()
    for st in sched_tasks:
        if (st.trigger_type or "").strip().lower() == "webhook":
            continue
        active_job_ids.add(_scheduled_job_id(st.task_uid))
        try:
            sync_scheduled_task_job(st)
        except Exception as exc:
            logger.warning(f"对账同步定时任务失败已跳过: task_uid={st.task_uid}, err={exc}")
    for job in list(current.get_jobs()):
        if str(job.id).startswith("sched:") and str(job.id) not in active_job_ids:
            with suppress(Exception):
                current.remove_job(job.id)


async def _leader_sync_and_reconcile_loop(settings) -> None:
    """Leader 常驻协程：Redis 模式秒级 Pub/Sub 热同步 + 周期对账；无 Redis 模式按固定周期执行 DB 对账与本机状态心跳。"""
    channel = _sync_channel_name(settings.APP_NAME)
    last_reconcile = time.monotonic()
    backoff = 1.0
    while is_scheduler_running():
        reconcile_interval = max(float(_RECONCILE_INTERVAL_SECONDS), 0.05)
        pool = redis_client.redis_pool
        if not getattr(settings, "REDIS_ENABLED", False) or pool is None:
            await asyncio.sleep(reconcile_interval)
            if not is_scheduler_running():
                return
            try:
                await _reconcile_scheduled_jobs_from_db()
                await _publish_cluster_status(settings)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(f"定时任务本地周期对账异常: err={exc}")
            last_reconcile = time.monotonic()
            continue

        pubsub = pool.pubsub()
        try:
            await pubsub.subscribe(channel)
            backoff = 1.0
            await _publish_cluster_status(settings)
            while is_scheduler_running():
                msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if msg and msg.get("type") == "message":
                    raw = msg.get("data")
                    text = raw.decode("utf-8", errors="ignore") if isinstance(raw, bytes) else str(raw or "")
                    try:
                        parsed = json.loads(text)
                        sender_pid = parsed.get("sender_pid")
                        t_uid = str(parsed.get("task_uid") or "").strip()
                        action = str(parsed.get("action") or "sync").strip()
                        if t_uid and sender_pid != os.getpid():
                            await _sync_single_task_from_db(t_uid, action=action)
                            await _publish_cluster_status(settings)
                    except Exception:
                        pass
                reconcile_interval = max(float(_RECONCILE_INTERVAL_SECONDS), 0.05)
                if time.monotonic() - last_reconcile >= reconcile_interval:
                    try:
                        await _reconcile_scheduled_jobs_from_db()
                        await _publish_cluster_status(settings)
                    except Exception as exc:
                        logger.warning(f"定时任务周期对账异常: err={exc}")
                    last_reconcile = time.monotonic()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(f"Leader 定时任务同步监听异常，{backoff:.1f}s 后重连: {type(exc).__name__}: {exc}")
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2.0, 15.0)
        finally:
            with suppress(Exception):
                await pubsub.unsubscribe(channel)
            with suppress(Exception):
                close_fn = getattr(pubsub, "aclose", None) or getattr(pubsub, "close", None)
                if close_fn:
                    await close_fn()


def _ensure_leader_sync_task(settings) -> None:
    """在当前进程为 Leader 时（无论是否启用 Redis）均启动同步与周期对账后台协程。"""
    global _leader_sync_task
    if not is_scheduler_running():
        return
    if _leader_sync_task is not None and not _leader_sync_task.done():
        return
    _leader_sync_task = asyncio.create_task(_leader_sync_and_reconcile_loop(settings), name="yp-scheduler-leader-sync")


async def _standby_election_loop(settings) -> None:
    """非 Leader 进程备选接管循环：原 Leader 宕机或锁过期后自动接管调度，避免集群出现零调度器空窗。"""
    retry_interval = max(min(int(getattr(settings, "SCHEDULER_LOCK_TTL", 60) or 60) / 4, 20.0), 10.0)
    while not is_scheduler_running():
        await asyncio.sleep(retry_interval)
        if is_scheduler_running():
            return
        try:
            promoted = await _acquire_and_start_scheduler(settings)
            if promoted:
                logger.info(">>> 备选 Worker 已成功接管定时任务调度锁并启动调度器")
                return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(f"备选 Worker 尝试接管调度锁异常: err={exc}")


def _ensure_standby_election_task(settings) -> None:
    """在未持有调度锁的 Worker 上启动低频备选接管循环。"""
    global _standby_election_task
    if not getattr(settings, "SCHEDULER_ENABLED", False):
        return
    if _standby_election_task is not None and not _standby_election_task.done():
        return
    _standby_election_task = asyncio.create_task(_standby_election_loop(settings), name="yp-scheduler-standby-election")


async def _run_periodic_storage_gc() -> None:
    """每日低峰定时执行过期存储与孤立沙箱目录回收，避免常驻服务长期运行积累磁盘垃圾。"""
    try:
        from app.services.system.storage_gc_service import cleanup_expired_storage

        async with AsyncSessionLocal() as db:
            stats = await cleanup_expired_storage(db)
        if any(stats.values()):
            logger.info(f">>> 定时存储巡检完成: {stats}")
    except Exception as exc:
        logger.warning(f">>> 定时存储巡检异常已忽略: {type(exc).__name__}: {exc}")


def _register_builtin_maintenance_jobs() -> None:
    """向运行中的调度器挂载平台内置低峰巡检任务（不影响业务定时任务计数）。"""
    current = scheduler
    if current is None or not is_scheduler_running():
        return
    current.add_job(
        _run_periodic_storage_gc,
        trigger=CronTrigger(hour=3, minute=30, timezone=pytz.timezone("Asia/Shanghai")),
        id=_SYSTEM_STORAGE_GC_JOB_ID,
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=3600,
    )


def build_scheduled_trigger(
    trigger_type: str,
    *,
    cron_expression: str | None = None,
    interval_minutes: int | None = None,
    run_at: datetime | str | None = None,
    timezone_name: str = "Asia/Shanghai",
):
    """按调度配置构造并校验 APScheduler Trigger 对象。"""
    try:
        tz = pytz.timezone((timezone_name or "Asia/Shanghai").strip() or "Asia/Shanghai")
    except Exception as exc:
        raise ValueError(f"无效的调度时区：{timezone_name}") from exc

    ttype = (trigger_type or "cron").strip().lower()
    if ttype == "cron":
        expr = (cron_expression or "").strip()
        if not expr:
            raise ValueError("Cron 模式必须提供 5 段表达式（例如 30 8 * * *）")
        try:
            return CronTrigger.from_crontab(expr=expr, timezone=tz)
        except Exception as exc:
            raise ValueError(f"Cron 表达式格式非法（需标准 5 段，如 30 8 * * *）：{exc}") from exc

    if ttype == "interval":
        mins = int(interval_minutes or 0)
        if mins < 1 or mins > 10080:
            raise ValueError("固定间隔分钟数须在 1 到 10080 之间")
        return IntervalTrigger(minutes=mins, timezone=tz)

    if ttype == "date":
        if run_at is None:
            raise ValueError("一次性定时模式必须提供执行时间 run_at")
        if isinstance(run_at, str):
            dt = datetime.strptime(run_at.strip(), "%Y-%m-%d %H:%M:%S")
        else:
            dt = run_at
        if dt.tzinfo is None:
            dt = tz.localize(dt)
        return DateTrigger(run_date=dt, timezone=tz)

    raise ValueError(f"不支持的调度类型：{trigger_type}")


def compute_next_run_time(
    trigger_type: str,
    *,
    cron_expression: str | None = None,
    interval_minutes: int | None = None,
    run_at: datetime | str | None = None,
    timezone_name: str = "Asia/Shanghai",
) -> datetime | None:
    """预估下一次触发时间（即使调度器暂未启动也可向前端展示）。"""
    if (trigger_type or "").strip().lower() == "webhook":
        return None
    trigger = build_scheduled_trigger(
        trigger_type,
        cron_expression=cron_expression,
        interval_minutes=interval_minutes,
        run_at=run_at,
        timezone_name=timezone_name,
    )
    tz = pytz.timezone((timezone_name or "Asia/Shanghai").strip() or "Asia/Shanghai")
    now = datetime.now(tz)
    return trigger.get_next_fire_time(None, now)


def get_scheduled_job_next_run(task_uid: str) -> datetime | None:
    """查询运行中调度器记录的精确下次触发时间。"""
    current = scheduler
    if current is None or not is_scheduler_running():
        return None
    job = current.get_job(_scheduled_job_id(task_uid))
    return job.next_run_time if job else None


def remove_scheduled_task_job(task_uid: str) -> None:
    """从运行中的调度器移除指定自动化 Agent 任务。"""
    current = scheduler
    if current is None or not is_scheduler_running():
        return
    job_id = _scheduled_job_id(task_uid)
    if current.get_job(job_id):
        current.remove_job(job_id)


def sync_scheduled_task_job(task: ScheduledTask) -> datetime | None:
    """将数据库中的 ScheduledTask 同步到运行中的 APScheduler（停用/删除或事件触发模式时自动移除）。"""
    current = scheduler
    if current is None or not is_scheduler_running():
        return None
    job_id = _scheduled_job_id(task.task_uid)
    if task.is_deleted or not task.is_enabled or (task.trigger_type or "").strip().lower() == "webhook":
        remove_scheduled_task_job(task.task_uid)
        return None

    from app.services.automations.automation_service import execute_scheduled_task_job

    trigger = build_scheduled_trigger(
        task.trigger_type,
        cron_expression=task.cron_expression,
        interval_minutes=task.interval_minutes,
        run_at=task.run_at,
        timezone_name=task.timezone or "Asia/Shanghai",
    )
    job = current.add_job(
        execute_scheduled_task_job,
        trigger=trigger,
        id=job_id,
        args=[task.task_uid],
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=300,
    )
    return job.next_run_time


async def _acquire_and_start_scheduler(settings) -> bool:
    """抢占分布式/文件调度锁后创建全新 APScheduler 实例、挂载业务与内置巡检作业并拉起 Leader 同步协程。"""
    global scheduler
    if is_scheduler_running():
        return True

    acquired = await scheduler_lock.acquire(
        use_redis=bool(getattr(settings, "REDIS_ENABLED", False)),
        app_name=getattr(settings, "APP_NAME", "y-point"),
        lock_ttl=int(getattr(settings, "SCHEDULER_LOCK_TTL", 60) or 60),
        lock_file=getattr(settings, "SCHEDULER_LOCK_FILE", None),
    )
    if not acquired:
        return False

    try:
        async with AsyncSessionLocal() as db:
            sched_tasks = (
                await db.execute(
                    select(ScheduledTask).where(
                        ScheduledTask.is_deleted == 0,
                        ScheduledTask.is_enabled.is_(True),
                    )
                )
            ).scalars().all()

        _stop_scheduler()
        scheduler = _new_scheduler()
        scheduler.start()
        _register_builtin_maintenance_jobs()

        loaded_auto = 0
        for st in sched_tasks:
            if (st.trigger_type or "").strip().lower() == "webhook":
                continue
            try:
                sync_scheduled_task_job(st)
                loaded_auto += 1
            except Exception as exc:
                logger.warning(f"加载定时自动化 Agent 任务失败已跳过: task_uid={st.task_uid}, err={exc}")
        if loaded_auto:
            logger.info(f">>> 已加载 {loaded_auto} 条定时自动化 Agent 任务")
        await _publish_cluster_status(settings)
        _ensure_leader_sync_task(settings)
        return True
    except Exception:
        await scheduler_shutdown()
        raise


async def scheduler_init(config=None) -> bool:
    """抢占多 Worker 调度锁后加载数据库任务并启动调度器；未抢到锁的 Worker 自动进入备选接管模式。"""
    global _active_scheduler_settings
    settings = config or get_config()
    _active_scheduler_settings = settings
    if is_scheduler_running():
        return True

    started = await _acquire_and_start_scheduler(settings)
    if not started:
        logger.info("未获取到定时任务调度锁，当前进程进入备选待命模式（Leader 失联时自动接管）")
        _ensure_standby_election_task(settings)
        return False
    return True


async def scheduler_shutdown() -> None:
    """停止备选选举/同步协程、关闭已运行的调度器并释放调度锁。"""
    global _leader_sync_task, _standby_election_task
    for task_attr in ("_standby_election_task", "_leader_sync_task"):
        task = globals().get(task_attr)
        globals()[task_attr] = None
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    was_running = is_scheduler_running()
    stopped = _stop_scheduler()
    if stopped:
        await asyncio.sleep(0)
    if was_running:
        await _clear_cluster_status(_active_scheduler_settings)
    await scheduler_lock.release()


def _clone_standalone_settings(base_settings):
    """基于当前配置构造独立调度进程配置（强制开启 SCHEDULER_ENABLED，支持与 Web 共用 .env）。"""
    if hasattr(base_settings, "model_copy"):
        return base_settings.model_copy(update={"SCHEDULER_ENABLED": True})
    data = dict(vars(base_settings))
    data["SCHEDULER_ENABLED"] = True
    return SimpleNamespace(**data)


async def run_standalone_scheduler(
    *,
    stop_event: asyncio.Event | None = None,
    config=None,
    manage_resources: bool = True,
) -> None:
    """独立调度进程入口（python -m app.tasks.scheduler），可将定时任务与 Web 进程彻底解耦部署。"""
    base_settings = config or get_config()
    settings = _clone_standalone_settings(base_settings)
    own_stop_event = stop_event or asyncio.Event()

    if stop_event is None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with suppress(NotImplementedError):
                loop.add_signal_handler(sig, own_stop_event.set)

    if manage_resources:
        from app.core.telemetry import init_telemetry
        from app.db.redis_client import close_redis_connection_pool, create_redis_connection_pool
        from app.db.session import close_db, init_db
        from app.runtime.executor.run_executor import run_executor

        init_telemetry(settings)
        await init_db()
        if getattr(settings, "REDIS_ENABLED", False):
            pool = await create_redis_connection_pool()
            await pool.ping()
            await run_executor.start_cancel_listener()

    try:
        started = await scheduler_init(settings)
        if started:
            logger.info(">>> 独立定时任务调度进程启动完成（Leader）")
        else:
            logger.info(">>> 独立定时任务调度进程进入备选待命模式（Standby）")
        await own_stop_event.wait()
    finally:
        if manage_resources:
            with suppress(Exception):
                await run_executor.shutdown_all()
        await scheduler_shutdown()
        if manage_resources:
            if getattr(settings, "REDIS_ENABLED", False):
                with suppress(Exception):
                    await run_executor.stop_cancel_listener()
                with suppress(Exception):
                    await close_redis_connection_pool()
            with suppress(Exception):
                await close_db()
        logger.info(">>> 独立定时任务调度进程已优雅退出")


if __name__ == "__main__":
    asyncio.run(run_standalone_scheduler())
