# -*- coding: utf-8 -*-
# @Time    : 2026-12-24 10:35:00
# @Author  : yangyuexiong
# @File    : test_scheduler_hardening.py

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import delete, update

import app.models as app_models
from app.core import lifespan
from app.db.session import AsyncSessionLocal
from app.main import create_app
from app.models.automations.scheduled_task import ScheduledTask
from app.services.automations import automation_service
from app.tasks import scheduler as scheduler_module

ROOT = Path(__file__).resolve().parents[1]


def test_legacy_scheduler_and_celery_dead_code_removed():
    """确认已彻底清理未使用的旧脚手架调度模型、示例任务与 Celery 依赖。"""
    assert not (ROOT / "app/models/aps_task.py").exists()
    assert not (ROOT / "app/tasks/tasks.py").exists()
    assert not (ROOT / "app/tasks/celery_app.py").exists()
    assert not hasattr(app_models, "ApsTask")
    assert not hasattr(scheduler_module, "TaskHandler")
    assert not hasattr(scheduler_module, "TriggerHandler")
    pyproject_text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert '"celery' not in pyproject_text


def test_scheduler_repeated_start_stop_and_builtin_storage_gc(tmp_path, monkeypatch):
    """验证调度器停机后二次重启创建全新实例、内置巡检作业不污染业务计数，且业务任务能准确重载。"""
    monkeypatch.setattr(scheduler_module, "scheduler_lock", scheduler_module.SchedulerLock())
    monkeypatch.setattr(scheduler_module, "_RECONCILE_INTERVAL_SECONDS", 60.0)
    task_uid = f"tsk_reinit_{uuid4().hex[:8]}"
    lock_file = str(tmp_path / "reinit.lock")
    settings = SimpleNamespace(
        APP_NAME="yp_test_reinit",
        REDIS_ENABLED=False,
        SCHEDULER_ENABLED=True,
        SCHEDULER_LOCK_TTL=30,
        SCHEDULER_LOCK_FILE=lock_file,
    )

    async def run():
        async with AsyncSessionLocal() as db:
            db.add(
                ScheduledTask(
                    task_uid=task_uid,
                    owner_id=1,
                    name="重启校验任务",
                    description="验证重复启停与内置巡检隔离",
                    agent_uid="ag_default",
                    prompt="生成简报",
                    trigger_type="cron",
                    cron_expression="30 8 * * *",
                    timezone="Asia/Shanghai",
                    is_enabled=True,
                )
            )
            await db.commit()

        try:
            assert await scheduler_module.scheduler_init(settings) is True
            first_instance = scheduler_module.scheduler
            assert first_instance is not None
            assert scheduler_module.is_scheduler_running() is True
            assert first_instance.get_job(scheduler_module._SYSTEM_STORAGE_GC_JOB_ID) is not None
            assert scheduler_module.count_scheduled_jobs() >= 1
            assert scheduler_module.get_scheduled_job_next_run(task_uid) is not None

            await scheduler_module.scheduler_shutdown()
            assert scheduler_module.is_scheduler_running() is False
            assert scheduler_module.scheduler is None

            assert await scheduler_module.scheduler_init(settings) is True
            second_instance = scheduler_module.scheduler
            assert second_instance is not None
            assert second_instance is not first_instance
            assert scheduler_module.is_scheduler_running() is True
            assert second_instance.get_job(scheduler_module._SYSTEM_STORAGE_GC_JOB_ID) is not None
            assert scheduler_module.get_scheduled_job_next_run(task_uid) is not None
        finally:
            await scheduler_module.scheduler_shutdown()
            async with AsyncSessionLocal() as db:
                await db.execute(delete(ScheduledTask).where(ScheduledTask.task_uid == task_uid))
                await db.commit()

    asyncio.run(run())


def test_no_redis_local_status_snapshot_and_db_reconciliation(tmp_path, monkeypatch):
    """验证无 Redis 模式下本机状态快照供非 Leader 查询，且 Leader 周期对账能感知跨进程新增与停用任务。"""
    monkeypatch.setattr(scheduler_module, "scheduler_lock", scheduler_module.SchedulerLock())
    monkeypatch.setattr(scheduler_module, "_RECONCILE_INTERVAL_SECONDS", 0.05)
    task_uid = f"tsk_recon_{uuid4().hex[:8]}"
    lock_file = str(tmp_path / "recon.lock")
    settings = SimpleNamespace(
        APP_NAME="yp_test_recon",
        REDIS_ENABLED=False,
        SCHEDULER_ENABLED=True,
        SCHEDULER_LOCK_TTL=30,
        SCHEDULER_LOCK_FILE=lock_file,
    )

    async def run():
        try:
            assert await scheduler_module.scheduler_init(settings) is True
            status_file = scheduler_module._local_status_file_path(settings)
            assert status_file.exists()

            # 模拟另一台非 Leader Worker 直接写入新启用任务（无 Redis 广播）
            async with AsyncSessionLocal() as db:
                db.add(
                    ScheduledTask(
                        task_uid=task_uid,
                        owner_id=1,
                        name="无Redis对账任务",
                        description="测试周期对账",
                        agent_uid="ag_default",
                        prompt="检查状态",
                        trigger_type="interval",
                        interval_minutes=10,
                        timezone="Asia/Shanghai",
                        is_enabled=True,
                    )
                )
                await db.commit()

            for _ in range(40):
                if scheduler_module.get_scheduled_job_next_run(task_uid) is not None:
                    break
                await asyncio.sleep(0.05)
            assert scheduler_module.get_scheduled_job_next_run(task_uid) is not None

            # 模拟非 Leader Worker 读取本机状态快照（且即使 Web 配置 SCHEDULER_ENABLED=False 也返回运行中）
            real_is_running = scheduler_module.is_scheduler_running
            monkeypatch.setattr(scheduler_module, "is_scheduler_running", lambda: False)
            monkeypatch.setattr(automation_service, "get_config", lambda: SimpleNamespace(SCHEDULER_ENABLED=False))
            running, active_cnt = await scheduler_module.get_cluster_scheduler_status()
            assert running is True
            assert active_cnt >= 1
            status_payload = await automation_service.get_automation_scheduler_status_async()
            assert status_payload["scheduler_running"] is True
            assert status_payload["scheduler_enabled"] is True
            monkeypatch.setattr(scheduler_module, "is_scheduler_running", real_is_running)

            # 模拟另一 Worker 停用该任务，等待 Leader 对账自动卸载
            async with AsyncSessionLocal() as db:
                await db.execute(
                    update(ScheduledTask).where(ScheduledTask.task_uid == task_uid).values(is_enabled=False)
                )
                await db.commit()

            for _ in range(40):
                if scheduler_module.get_scheduled_job_next_run(task_uid) is None:
                    break
                await asyncio.sleep(0.05)
            assert scheduler_module.get_scheduled_job_next_run(task_uid) is None
        finally:
            await scheduler_module.scheduler_shutdown()
            async with AsyncSessionLocal() as db:
                await db.execute(delete(ScheduledTask).where(ScheduledTask.task_uid == task_uid))
                await db.commit()

    asyncio.run(run())


def test_lifespan_isolates_scheduler_startup_failure(monkeypatch):
    """验证调度器初始化异常不会拖垮整个 FastAPI Web 服务启动。"""
    monkeypatch.setattr(lifespan.project_config, "REDIS_ENABLED", False)
    monkeypatch.setattr(lifespan.project_config, "SCHEDULER_ENABLED", True)
    shutdown_spy = AsyncMock()
    monkeypatch.setattr(lifespan, "_init_scheduler", AsyncMock(side_effect=RuntimeError("scheduler lock denied")))
    monkeypatch.setattr(lifespan, "_shutdown_scheduler", shutdown_spy)

    with TestClient(create_app()) as client:
        resp = client.get("/api/v1/health")
        assert resp.status_code == 200
        assert resp.json()["data"]["status"] == "ok"

    assert shutdown_spy.await_count >= 1


def test_standalone_scheduler_worker_lifecycle(tmp_path, monkeypatch):
    """验证独立调度进程入口在共享配置 SCHEDULER_ENABLED=False 时仍可强制启动并优雅退出。"""
    monkeypatch.setattr(scheduler_module, "scheduler_lock", scheduler_module.SchedulerLock())
    monkeypatch.setattr(scheduler_module, "_RECONCILE_INTERVAL_SECONDS", 60.0)
    lock_file = str(tmp_path / "standalone.lock")
    shared_web_config = SimpleNamespace(
        APP_NAME="yp_test_standalone",
        REDIS_ENABLED=False,
        SCHEDULER_ENABLED=False,
        SCHEDULER_LOCK_TTL=30,
        SCHEDULER_LOCK_FILE=lock_file,
    )

    async def run():
        stop_event = asyncio.Event()
        worker_task = asyncio.create_task(
            scheduler_module.run_standalone_scheduler(
                stop_event=stop_event,
                config=shared_web_config,
                manage_resources=False,
            )
        )
        try:
            for _ in range(40):
                if scheduler_module.is_scheduler_running():
                    break
                await asyncio.sleep(0.05)
            assert scheduler_module.is_scheduler_running() is True
            assert scheduler_module._local_status_file_path(shared_web_config).exists()
        finally:
            stop_event.set()
            await worker_task

        assert scheduler_module.is_scheduler_running() is False
        assert not scheduler_module._local_status_file_path(shared_web_config).exists()

        # 退出后锁应已彻底释放，其他进程可立即抢占
        probe_lock = scheduler_module.SchedulerLock()
        try:
            assert await probe_lock.acquire(use_redis=False, app_name="yp_test_standalone", lock_file=lock_file) is True
        finally:
            await probe_lock.release()

    asyncio.run(run())
