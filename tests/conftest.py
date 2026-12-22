# @Time    : 2026-12-14 11:35:00
# @Author  : yangyuexiong
# @File    : conftest.py

"""Pytest 全局隔离配置：默认使用独立临时 SQLite 测试库并禁用外部 Redis/定时调度依赖，避免污染主库 y_point.db。"""

import asyncio
import atexit
import os
from pathlib import Path
import shutil
import tempfile

# 在首次导入 app.core.config / app.db.session / app.main 前注入隔离测试环境变量，
# 确保直接执行 pytest 不会读写工作区开发数据库 y_point.db。
os.environ.setdefault("REDIS_ENABLED", "False")
os.environ.setdefault("SCHEDULER_ENABLED", "False")
os.environ.setdefault("DEV_SEED_ENABLED", "True")

_PYTEST_TMP_DIR: Path | None = None
_PYTEST_DB_PATH: Path | None = None
if os.environ.get("DB_BACKEND", "sqlite").strip().lower() == "sqlite":
    os.environ["DB_BACKEND"] = "sqlite"
    if os.environ.get("SQLITE_DATABASE", "y_point.db").strip() in {"", "y_point.db"}:
        _PYTEST_TMP_DIR = Path(tempfile.mkdtemp(prefix="yp_pytest_"))
        _PYTEST_DB_PATH = _PYTEST_TMP_DIR / "pytest.db"
        os.environ["SQLITE_DATABASE"] = str(_PYTEST_DB_PATH)
        atexit.register(shutil.rmtree, _PYTEST_TMP_DIR, ignore_errors=True)

import pytest  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402

import app.models  # noqa: E402, F401 - 注册全部 ORM 模型到 Base.metadata
from app.db.session import AsyncSessionLocal, engine  # noqa: E402
from app.models.base import Base  # noqa: E402
from app.services.auth.auth_service import reset_login_rate_limit_for_tests  # noqa: E402
from app.services.system.seed_service import (  # noqa: E402
    ensure_default_agent_teams,
    ensure_default_coordinator_agent,
    ensure_default_prompt_templates,
    seed_dev_defaults,
)


def _bootstrap_isolated_sqlite_db() -> None:
    """为临时 SQLite 测试库初始化完整表结构与默认种子数据，确保未触发 lifespan 的用例也能直接运行。"""
    if _PYTEST_DB_PATH is None:
        return
    sync_engine = create_engine(f"sqlite:///{_PYTEST_DB_PATH}")
    try:
        Base.metadata.create_all(sync_engine)
    finally:
        sync_engine.dispose()

    async def _seed_defaults() -> None:
        try:
            async with AsyncSessionLocal() as db:
                await seed_dev_defaults(db)
                await ensure_default_coordinator_agent(db)
                await ensure_default_prompt_templates(db)
                await ensure_default_agent_teams(db)
        finally:
            await engine.dispose()

    asyncio.run(_seed_defaults())


_bootstrap_isolated_sqlite_db()


@pytest.fixture(autouse=True)
def _reset_auth_rate_limits():
    """在每条测试前后清空进程内登录限流计数器，避免跨用例触发 429 干扰。"""
    reset_login_rate_limit_for_tests()
    yield
    reset_login_rate_limit_for_tests()
