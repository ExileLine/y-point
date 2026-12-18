# -*- coding: utf-8 -*-
# @Time    : 2026-12-10 11:51:49
# @Author  : yangyuexiong
# @File    : scheduler.py

import asyncio
from contextlib import suppress
from datetime import datetime
import os
from pathlib import Path
import secrets
import socket
import tempfile

try:
    import fcntl
except ImportError:
    fcntl = None

import pytz

from apscheduler.jobstores.base import ConflictingIdError
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.schedulers.base import SchedulerNotRunningError
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger
from loguru import logger
from sqlalchemy import select

from app.core.config import get_config
from app.core.enums import TriggerType
from app.db.redis_client import get_redis_pool
from app.db.session import AsyncSessionLocal
from app.models.aps_task import ApsTask
from app.models.automations.scheduled_task import ScheduledTask
from app.tasks import tasks as TaskDict

scheduler = AsyncIOScheduler()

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


def _stop_scheduler() -> bool:
    """在调度器处于运行状态时停止调度，并返回是否执行了停止操作。"""
    if getattr(scheduler, "running", False):
        with suppress(SchedulerNotRunningError):
            scheduler.shutdown(wait=False)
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
                    _stop_scheduler()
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


class TriggerHandler:
    def __init__(
        self,
        task_id: str,
        trigger_type: TriggerType,
        trigger_time: str = None,
        interval_kw: dict = None,
        cron_expression: str = None,
        timezone=pytz.timezone("Asia/Shanghai"),
        task_function_name: str = None,
        skip_function_check: bool = False,
        task_function=None,
        task_function_args: list = None,
        task_function_kwargs: dict = None,
    ):
        """保存任务标识、触发配置、执行函数和调用参数。"""
        self.task_id = task_id
        self.trigger_type = trigger_type
        self.trigger = None
        self.trigger_param = {}
        self.trigger_time = trigger_time
        self.interval_kw = interval_kw
        self.cron_expression = cron_expression
        self.timezone = timezone
        self.task_function_name = task_function_name
        self.skip_function_check = skip_function_check
        self.task_function = task_function
        self.task_function_args = task_function_args
        self.task_function_kwargs = task_function_kwargs

    def date_trigger(self):
        """校验一次性执行时间并构建日期触发器。"""
        if not self.trigger_time:
            raise TypeError("DateTrigger 缺少 trigger_time")

        run_date = datetime.strptime(self.trigger_time, "%Y-%m-%d %H:%M:%S")
        trigger = DateTrigger(run_date=run_date, timezone=self.timezone)
        self.trigger_param = {
            "trigger_time": run_date,
        }
        return trigger

    def interval_trigger(self):
        """校验间隔参数并构建周期触发器。"""
        if not isinstance(self.interval_kw, dict):
            raise TypeError("IntervalTrigger 参数 interval_kw 错误")

        trigger = IntervalTrigger(timezone=self.timezone, **self.interval_kw)
        self.trigger_param = {
            "interval_kw": self.interval_kw,
        }
        return trigger

    def cron_trigger(self):
        """校验 Cron 表达式并构建定时触发器。"""
        if not self.cron_expression:
            raise TypeError("CronTrigger 缺少 cron_expression")

        trigger = CronTrigger.from_crontab(expr=self.cron_expression, timezone=self.timezone)
        self.trigger_param = {
            "cron_expression": self.cron_expression,
        }
        return trigger

    def get_trigger(self):
        """按配置的触发类型构建并保存任务触发器。"""
        trigger_dict = {
            TriggerType.date: self.date_trigger,
            TriggerType.interval: self.interval_trigger,
            TriggerType.cron: self.cron_trigger,
        }
        self.trigger = trigger_dict.get(self.trigger_type)()
        return self.trigger

    def get_task_function(self):
        """返回显式传入或按名称查找的任务函数。"""
        if self.skip_function_check:
            return self.task_function

        if hasattr(TaskDict, self.task_function_name):
            self.task_function = getattr(TaskDict, self.task_function_name)
            return self.task_function
        raise AttributeError(f"任务函数 '{self.task_function_name}' 不存在")


class TaskHandler(TriggerHandler):
    def add_task(self):
        """注册任务并返回成功状态及中文结果消息。"""
        self.get_trigger()
        self.get_task_function()

        try:
            scheduler.add_job(self.task_function, trigger=self.trigger, id=self.task_id, args=self.task_function_args, kwargs=self.task_function_kwargs)
            return True, f"定时任务: {self.task_id} 新增成功"
        except ConflictingIdError as e:
            return False, f"定时任务: {self.task_id} 已存在: {e}"

    def update_task(self):
        """删除旧任务后重新注册，并返回更新结果。"""
        remove_result, remove_message = self.remove_task(task_id=self.task_id)
        add_result, add_message = self.add_task()
        del remove_message, add_message

        if not remove_result or not add_result:
            return False, f"定时任务: {self.task_id} 更新失败"
        return True, f"定时任务: {self.task_id} 更新成功"

    @classmethod
    def remove_task(cls, task_id):
        """按任务 ID 删除已注册任务并返回结果。"""
        if scheduler.get_job(task_id):
            scheduler.remove_job(task_id)
            return True, f"定时任务: {task_id} 删除成功"
        return False, f"定时任务: {task_id} 不存在"

    @classmethod
    def get_task_state(cls, task_id):
        """返回指定任务的 ID 与下次执行时间，不存在时返回空字典。"""
        job = scheduler.get_job(task_id)
        if job:
            res = {
                "id": job.id,
                "next_run_time": job.next_run_time,
            }
            return res
        return {}

    @staticmethod
    def get_all_task_states():
        """返回全部已注册任务的 ID 与下次执行时间。"""
        all_jobs = scheduler.get_jobs()
        task_states = []
        for job in all_jobs:
            d = {
                "id": job.id,
                "next_run_time": job.next_run_time,
            }
            task_states.append(d)
        return task_states


def _scheduled_job_id(task_uid: str) -> str:
    return f"sched:{task_uid}"


def is_scheduler_running() -> bool:
    """判断当前进程内 APScheduler 调度器是否处于运行状态。"""
    return bool(getattr(scheduler, "running", False))


def count_scheduled_jobs() -> int:
    """返回当前调度器中已挂载的定时自动化 Agent 任务数量。"""
    if not is_scheduler_running():
        return 0
    return sum(1 for j in scheduler.get_jobs() if str(j.id).startswith("sched:"))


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
    if not is_scheduler_running():
        return None
    job = scheduler.get_job(_scheduled_job_id(task_uid))
    return job.next_run_time if job else None


def remove_scheduled_task_job(task_uid: str) -> None:
    """从运行中的调度器移除指定自动化 Agent 任务。"""
    job_id = _scheduled_job_id(task_uid)
    if scheduler.get_job(job_id):
        scheduler.remove_job(job_id)


def sync_scheduled_task_job(task: ScheduledTask) -> datetime | None:
    """将数据库中的 ScheduledTask 同步到运行中的 APScheduler（停用/删除或事件触发模式时自动移除）。"""
    job_id = _scheduled_job_id(task.task_uid)
    if not is_scheduler_running():
        return None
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
    job = scheduler.add_job(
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


async def scheduler_init(config=None) -> bool:
    """抢占多 Worker 调度锁后加载数据库任务并启动调度器。"""
    if getattr(scheduler, "running", False):
        return True

    settings = config or get_config()
    acquired = await scheduler_lock.acquire(
        use_redis=settings.REDIS_ENABLED,
        app_name=settings.APP_NAME,
        lock_ttl=settings.SCHEDULER_LOCK_TTL,
        lock_file=settings.SCHEDULER_LOCK_FILE,
    )
    if not acquired:
        logger.info("未获取到定时任务调度锁，当前进程跳过启动调度器")
        return False

    try:
        async with AsyncSessionLocal() as db:
            stmt = select(ApsTask).where(ApsTask.is_deleted == 0)
            tasks = (await db.execute(stmt)).scalars().all()
            sched_tasks = (
                await db.execute(
                    select(ScheduledTask).where(
                        ScheduledTask.is_deleted == 0,
                        ScheduledTask.is_enabled.is_(True),
                    )
                )
            ).scalars().all()

        for task in tasks:
            task_id = task.task_id
            trigger_type = task.trigger_type
            trigger_param: dict = task.trigger_param
            task_function_name = task.task_function_name
            task_function_args = task.task_function_args
            task_function_kwargs = task.task_function_kwargs

            if trigger_param:
                task_handler = TaskHandler(
                    task_id=task_id,
                    trigger_type=trigger_type,
                    task_function_name=task_function_name,
                    task_function_args=task_function_args,
                    task_function_kwargs=task_function_kwargs,
                )

                for k, v in trigger_param.items():
                    setattr(task_handler, k, v)

                task_handler.add_task()

        scheduler.start()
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
        return True
    except Exception:
        await scheduler_shutdown()
        raise


async def scheduler_shutdown() -> None:
    """停止已运行的调度器并释放调度锁。"""
    stopped = _stop_scheduler()
    if stopped:
        await asyncio.sleep(0)
    await scheduler_lock.release()
