# -*- coding: utf-8 -*-
# @Time    : 2026-12-10 11:51:49
# @Author  : yangyuexiong
# @File    : test_runtime.py

import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine

from app.core import config, lifespan, password, security
from app.db import redis_client, session
from app.main import create_app
from app.models.admin import Admin
from app.tasks import scheduler as scheduler_module


def test_missing_schema(tmp_path, monkeypatch):
    """空数据库在启动阶段返回可操作的迁移提示。"""
    monkeypatch.setattr(session, "engine", create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'empty.db'}"))
    with pytest.raises(RuntimeError, match="alembic upgrade head"), TestClient(create_app()):
        pass


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_weak_secret(environment, monkeypatch):
    """发布环境在连接外部服务前拒绝示例密钥。"""
    monkeypatch.setattr(lifespan.project_config, "ENV", environment)
    monkeypatch.setattr(lifespan.project_config, "SECRET_KEY", "your-secret-key")
    with pytest.raises(RuntimeError, match="SECRET_KEY"), TestClient(create_app()):
        pass


def test_partial_startup_cleanup(monkeypatch):
    """Redis 启动失败时回收已经获取的资源。"""
    monkeypatch.setattr(lifespan.project_config, "REDIS_ENABLED", True)
    monkeypatch.setattr(lifespan, "_init_db", AsyncMock())
    monkeypatch.setattr(lifespan, "_init_redis", AsyncMock(side_effect=RuntimeError("redis startup failed")))
    close_db, close_redis = AsyncMock(), AsyncMock()
    monkeypatch.setattr(lifespan, "_shutdown_db", close_db)
    monkeypatch.setattr(lifespan, "_shutdown_redis", close_redis)
    with pytest.raises(RuntimeError, match="redis startup failed"):
        asyncio.run(lifespan.startup_event(create_app()))
    close_db.assert_awaited_once()
    close_redis.assert_awaited_once()


def test_local_config_precedence(tmp_path, monkeypatch):
    """开发者本地配置覆盖共享文件，进程环境变量仍优先。"""
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    monkeypatch.delenv("ENV_FILE", raising=False)
    monkeypatch.delenv("SECRET_KEY", raising=False)
    (tmp_path / ".env.development").write_text("SECRET_KEY=shared")
    (tmp_path / ".env.development.local").write_text("SECRET_KEY=local")
    files = config.resolve_env_files("development")
    assert config.BaseConfig(_env_file=files).SECRET_KEY == "local"
    monkeypatch.setenv("SECRET_KEY", "process")
    assert config.BaseConfig(_env_file=files).SECRET_KEY == "process"


class _FakeRedis:
    def __init__(self):
        """初始化内存键值与集合存储，用于模拟异步 Redis 客户端。"""
        self.values: dict[str, str] = {}
        self.sets: dict[str, set[str]] = {}

    async def keys(self, pattern="*"):
        """禁止在业务路径调用阻塞的 KEYS 命令。"""
        raise AssertionError(f"不允许调用 Redis KEYS: {pattern}")

    async def set(self, key, value, ex=None, nx=False):
        """模拟写入键值，支持 nx 互斥条件。"""
        del ex
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True

    async def get(self, key):
        """模拟读取指定键的值。"""
        return self.values.get(key)

    async def sadd(self, key, *members):
        """模拟向集合索引写入成员。"""
        bucket = self.sets.setdefault(key, set())
        bucket.update(members)
        return len(members)

    async def smembers(self, key):
        """模拟读取集合索引中的所有成员。"""
        return set(self.sets.get(key, set()))

    async def expire(self, key, seconds):
        """模拟刷新键过期时间。"""
        del key, seconds
        return True

    async def delete(self, *keys):
        """模拟删除一个或多个键值或集合键。"""
        removed = 0
        for key in keys:
            if key in self.values:
                del self.values[key]
                removed += 1
            if key in self.sets:
                del self.sets[key]
                removed += 1
        return removed

    async def eval(self, script, numkeys, *args):
        """模拟锁续期与锁释放 Lua 脚本的原子语义。"""
        del numkeys
        lock_key, lock_token = args[0], args[1]
        if self.values.get(lock_key) != lock_token:
            return 0
        if "DEL" in script:
            del self.values[lock_key]
        return 1


def test_single_login_revokes_without_keys(monkeypatch):
    """验证单端登录通过 Set 索引撤销全部旧令牌，且不触发 Redis KEYS 扫描。"""
    fake_redis = _FakeRedis()
    monkeypatch.setattr(redis_client, "redis_pool", fake_redis)
    user_payload = json.dumps(
        {
            "id": 1,
            "username": "admin",
        },
    )

    async def run():
        """依次执行多端登录与单端登录并校验旧令牌撤销结果。"""
        token_a = security.Token()
        await token_a.many_login("admin:1:", user_payload)
        token_b = security.Token()
        await token_b.many_login("admin:1:", user_payload)
        assert await security.Token.get_user_info(token_a.token)
        assert await security.Token.get_user_info(token_b.token)

        token_c = security.Token()
        await token_c.single_login("admin:1:", user_payload)
        assert await security.Token.get_user_info(token_a.token) is False
        assert await security.Token.get_user_info(token_b.token) is False
        assert await security.Token.get_user_info(token_c.token) == {
            "id": 1,
            "username": "admin",
        }

    asyncio.run(run())


def test_admin_password_runs_in_worker_thread(monkeypatch):
    """验证管理员异步密码哈希与校验在工作线程中执行且结果准确。"""
    worker_threads: list[int] = []
    real_hash = password.hash_password
    real_verify = password.verify_password

    def tracked_hash(raw: str) -> str:
        """记录哈希计算所在线程并返回真实哈希结果。"""
        worker_threads.append(threading.get_ident())
        return real_hash(raw)

    def tracked_verify(raw: str, hashed: str) -> bool:
        """记录密码校验所在线程并返回真实校验结果。"""
        worker_threads.append(threading.get_ident())
        return real_verify(raw, hashed)

    monkeypatch.setattr(password, "hash_password", tracked_hash)
    monkeypatch.setattr(password, "verify_password", tracked_verify)

    async def run():
        """在事件循环中调用异步密码方法并核对执行线程。"""
        loop_thread = threading.get_ident()
        admin = Admin(username="tester", password="")
        await admin.set_password("StrongPass123!")
        assert await admin.verify_password("StrongPass123!") is True
        assert await admin.verify_password("WrongPass!") is False
        assert len(worker_threads) == 3
        assert all(tid != loop_thread for tid in worker_threads)

    asyncio.run(run())


def test_scheduler_file_lock_excludes_second_worker(tmp_path):
    """验证未启用 Redis 时本机文件锁阻止第二个 Worker 重复启动调度器。"""
    lock_file = str(tmp_path / "scheduler.lock")

    async def run():
        """模拟两个本地 Worker 竞争和释放文件锁。"""
        first = scheduler_module.SchedulerLock()
        second = scheduler_module.SchedulerLock()
        try:
            assert await first.acquire(use_redis=False, app_name="demo", lock_file=lock_file) is True
            assert await second.acquire(use_redis=False, app_name="demo", lock_file=lock_file) is False
            await first.release()
            assert await second.acquire(use_redis=False, app_name="demo", lock_file=lock_file) is True
        finally:
            await first.release()
            await second.release()

    asyncio.run(run())


def test_scheduler_redis_lock_excludes_second_worker(monkeypatch):
    """验证启用 Redis 时分布式调度锁互斥，且未抢到锁的 Worker 跳过启动调度器。"""
    fake_redis = _FakeRedis()
    monkeypatch.setattr(redis_client, "redis_pool", fake_redis)
    monkeypatch.setattr(scheduler_module, "scheduler_lock", scheduler_module.SchedulerLock())

    async def run():
        """模拟两个分布式 Worker 竞争 Redis 锁及调度器初始化跳过逻辑。"""
        leader = scheduler_module.SchedulerLock()
        follower = scheduler_module.SchedulerLock()
        settings = SimpleNamespace(
            REDIS_ENABLED=True,
            APP_NAME="demo",
            SCHEDULER_LOCK_TTL=30,
            SCHEDULER_LOCK_FILE=None,
        )
        try:
            assert await leader.acquire(use_redis=True, app_name="demo", lock_ttl=30) is True
            assert await follower.acquire(use_redis=True, app_name="demo", lock_ttl=30) is False
            assert await scheduler_module.scheduler_init(settings) is False
            assert getattr(scheduler_module.scheduler, "running", False) is False

            await leader.release()
            assert await follower.acquire(use_redis=True, app_name="demo", lock_ttl=30) is True
        finally:
            await leader.release()
            await follower.release()
            await scheduler_module.scheduler_shutdown()

    asyncio.run(run())
