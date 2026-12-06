# -*- coding: utf-8 -*-
# @Time    : 2026-10-21 08:52:04
# @Author  : yangyuexiong
# @File    : test_m0.py

import asyncio
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from loguru import logger

from app.core.middleware import RequestLoggingMiddleware
from app.main import app
from app.models.base import Base
from app.core import config


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_health() -> None:
    """验证基础健康检查接口可访问。"""
    with TestClient(app) as client:
        response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {
        "code": 200,
        "message": "操作成功",
        "data": {
            "status": "ok",
        },
    }


def test_initial_migration(tmp_path: Path) -> None:
    """验证迁移后的表字段与模型一致且不包含外键约束。"""
    database = tmp_path / "platform.db"
    env = os.environ.copy()
    env.update(
        {
            "DB_BACKEND": "sqlite",
            "SQLITE_DATABASE": str(database),
        },
    )
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=PROJECT_ROOT, env=env, check=True, capture_output=True, text=True)
    subprocess.run([sys.executable, "-m", "alembic", "check"], cwd=PROJECT_ROOT, env=env, check=True, capture_output=True, text=True)
    with sqlite3.connect(database) as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"alembic_version", *Base.metadata.tables} <= tables
        for table in Base.metadata.sorted_tables:
            columns = {row[1] for row in connection.execute(f'PRAGMA table_info("{table.name}")')}
            assert {column.name for column in table.columns} == columns
            assert connection.execute(f'PRAGMA foreign_key_list("{table.name}")').fetchall() == []
            assert table.comment and all(column.comment for column in table.columns)


def test_development_local_secret_overrides_example(tmp_path: Path, monkeypatch) -> None:
    """验证未跟踪的开发配置可覆盖仓库内的占位密钥。"""
    (tmp_path / ".env.development").write_text("SECRET_KEY=your-secret-key\n", encoding="utf-8")
    (tmp_path / ".env.development.local").write_text("SECRET_KEY=local-testing-secret-with-more-than-32-bytes\n", encoding="utf-8")
    monkeypatch.setattr(config, "BASE_DIR", tmp_path)
    monkeypatch.delenv("ENV_FILE", raising=False)
    monkeypatch.delenv("SECRET_KEY", raising=False)
    files = config.resolve_env_files("development")
    settings = config.BaseConfig(_env_file=[str(path) for path in files])
    assert settings.SECRET_KEY == "local-testing-secret-with-more-than-32-bytes"


@pytest.mark.parametrize("setting", ["DEBUG", "DOCS_ENABLE"])
def test_production_rejects_development_features(setting: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """默认关闭调试、文档和跨域来源，生产启动会拒绝调试和文档开关。"""
    from app.core import lifespan

    defaults = config.BaseConfig(_env_file=None)
    assert not defaults.DEBUG and not defaults.DOCS_ENABLE and defaults.ALLOW_ORIGINS == []
    production = config.BaseConfig(ENV="production", SECRET_KEY="test-production-secret-32-characters", **{setting: True})
    monkeypatch.setattr(lifespan, "project_config", production)
    with pytest.raises(RuntimeError, match="生产环境必须关闭"):
        asyncio.run(lifespan.startup_event(FastAPI()))


@pytest.mark.parametrize("debug", [False, True])
def test_chat_request_logging_keeps_correlation_without_body(debug: bool) -> None:
    """对话请求在调试和部署日志中都保留关联标识，且可被处理器完整读取。"""
    test_app = FastAPI()
    test_app.add_middleware(RequestLoggingMiddleware, log_body=debug, log_headers=debug)
    marker = "synthetic-chat-log-marker-8a142e"

    @test_app.post("/{path:path}")
    async def receive(request: Request) -> dict:
        """确认中间件没有消费处理器需要读取的正文。"""
        assert (await request.json())["message"] == marker
        return {"run_id": request.state.request_id}

    async def exercise():
        """用同一个探针验证 Agent、工作区分发和工作区指定成员提交。"""
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=test_app), base_url="http://test") as client:
            for index, path in enumerate((
                "/api/v1/agents/1/ag-ui",
                "/api/v1/workspace/threads/test/dispatch",
                "/api/v1/workspace/threads/test/ag-ui",
            )):
                request_id = f"chat-log-test-{index}"
                response = await client.post(path, headers={"x-request-id": request_id}, json={"message": marker})
                assert response.headers["x-request-id"] == response.json()["run_id"] == request_id
            for invalid in (b"", b"x" * 65, b"bad id", b"bad\xff"):
                response = await client.post(
                    "/api/v1/workspace/threads/test/dispatch",
                    headers=[(b"x-request-id", invalid), (b"x-log-uuid", b"legacy-7")],
                    json={"message": marker},
                )
                assert response.headers["x-request-id"] == response.json()["run_id"] == "legacy-7"
            response = await client.post(
                "/api/v1/workspace/threads/test/dispatch",
                headers={"x-request-id": "bad id", "x-log-uuid": "also invalid"},
                json={"message": marker},
            )
            generated = response.headers["x-request-id"]
            assert generated == response.json()["run_id"]
            assert generated.isascii() and generated.isalnum() and 1 <= len(generated) <= 64

    logs = []
    sink = logger.add(logs.append, format="{message}")
    try:
        asyncio.run(exercise())
    finally:
        logger.remove(sink)
    assert all(f"rid=chat-log-test-{index}" in "".join(logs) for index in range(3))
    assert all(invalid not in "".join(logs) for invalid in ("bad id", "also invalid", "badÿ", "x" * 65))
    assert marker not in "".join(logs)
