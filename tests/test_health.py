# -*- coding: utf-8 -*-
# @Time    : 2026-12-10 11:51:49
# @Author  : yangyuexiong
# @File    : test_health.py

import os
import re
import sqlite3
import subprocess
import sys
from io import StringIO
from pathlib import Path

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from loguru import logger
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.schema import CreateTable

from app.core.custom_exception import CustomException
from app.core.response import api_response
from app.db import session
from app.main import create_app, project_config
from app.models.base import Base

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    """迁移独立的临时数据库，并检查模型与迁移一致。"""
    path = tmp_path_factory.mktemp("schema") / "test.db"
    env = os.environ | {
        "FAST_API_ENV": "test",
        "DB_BACKEND": "sqlite",
        "SQLITE_DATABASE": str(path),
    }
    for command in (["upgrade", "head"], ["check"]):
        subprocess.run([sys.executable, "-m", "alembic", *command], cwd=ROOT, env=env, check=True)
    with sqlite3.connect(path) as db:
        for table in Base.metadata.sorted_tables:
            columns = db.execute(f'PRAGMA table_info("{table.name}")').fetchall()
            assert {row[1] for row in columns} == set(table.columns.keys())
            assert not db.execute(f'PRAGMA foreign_key_list("{table.name}")').fetchall()
            assert table.comment and all(column.comment for column in table.columns)
    return path


@pytest.fixture
def app(database, monkeypatch):
    """为每次应用生命周期提供独立连接池。"""
    monkeypatch.setattr(session, "engine", create_async_engine(f"sqlite+aiosqlite:///{database}"))
    monkeypatch.setattr(project_config, "REDIS_ENABLED", False)
    monkeypatch.setattr(project_config, "SCHEDULER_ENABLED", False)
    monkeypatch.setattr(project_config, "DEBUG", True)
    monkeypatch.setattr(project_config, "DOCS_ENABLE", True)
    return create_app()


def test_health(app):
    """验证根入口和版本化路由使用统一成功响应。"""
    with TestClient(app) as client:
        for path in ("/", "/api/v1/health"):
            response = client.get(path)
            assert response.status_code == 200
            assert response.json() == {
                "code": 200,
                "message": "操作成功",
                "data": {
                    "status": "ok",
                },
            }
            assert response.headers["x-request-id"]


def test_errors(app):
    """校验错误、缺失路由和业务异常均保留正确的 HTTP 状态。"""

    @app.get("/errors", summary="测试错误响应")
    def error(value: int):
        """触发业务校验异常。"""
        raise CustomException(status_code=409, custom_code=10003, detail="记录冲突")

    with TestClient(app) as client:
        for url, status, code in [("/errors", 400, 400), ("/errors?value=1", 409, 10003), ("/missing", 404, 404)]:
            response = client.get(url)
            assert response.status_code == status and response.json()["code"] == code
            assert response.json()["request_id"] == response.headers["x-request-id"]


def test_swagger(app, monkeypatch):
    """验证文档资产地址及文档开关。"""
    static_dir = ROOT / "app/static"
    local = all((static_dir / name).exists() for name in ("swagger-ui.css", "swagger-ui-bundle.js"))
    with TestClient(app) as client:
        html = client.get("/docs").text
        assert ("/static/swagger-ui-bundle.js" if local else "cdn.jsdelivr.net/npm/swagger-ui-dist") in html
        assert client.get(project_config.DOCS_OPENAPI_URL).status_code == 200
    monkeypatch.setattr(project_config, "DOCS_ENABLE", False)
    with TestClient(create_app()) as client:
        assert client.get("/docs").status_code == client.get(project_config.DOCS_OPENAPI_URL).status_code == 404


@pytest.mark.parametrize(
    "media,body",
    [("application/json", '{"users":[{"password":"body-value"}]}'), ("application/x-www-form-urlencoded", "token=body-value")],
)
def test_request_log(app, media, body):
    """敏感值从日志中移除，下游仍收到完整原文。"""

    @app.post("/echo", summary="测试请求体读取")
    async def echo(request: Request):
        """回传测试请求的字节内容。"""
        return api_response(data=(await request.body()).decode())

    log = StringIO()
    sink = logger.add(log, format="{message}")
    try:
        with TestClient(app) as client:
            response = client.post(
                "/echo?access_token=query-value",
                headers={
                    "content-type": media,
                    "authorization": "header-value",
                },
                content=body,
            )
            assert response.json()["data"] == body
    finally:
        logger.remove(sink)
    output = log.getvalue()
    assert "***" in output and all(secret not in output for secret in ("body-value", "header-value", "query-value"))


def test_boolean_server_defaults_are_postgresql_compatible():
    """确保所有模型与 Alembic 迁移中的 Boolean 列默认值均使用跨方言 true()/false()，避免 PostgreSQL 报 integer default 异常。"""
    pg_dialect = postgresql.dialect()
    bad_ddl_re = re.compile(r"\bBOOLEAN\s+DEFAULT\s+[01]\b", re.IGNORECASE)
    for table in Base.metadata.sorted_tables:
        ddl = str(CreateTable(table).compile(dialect=pg_dialect))
        assert not bad_ddl_re.search(ddl), f"模型表 {table.name} 生成了不兼容 PostgreSQL 的布尔整型默认值:\n{ddl}"

    bad_mig_re = re.compile(
        r"sa\.Boolean\(\)[^)\n]*server_default\s*=\s*(?:sa\.text\(\s*['\"][01]['\"]\s*\)|['\"][01]['\"])",
        re.DOTALL,
    )
    for mig_file in sorted((ROOT / "migrations" / "versions").glob("*.py")):
        content = mig_file.read_text(encoding="utf-8")
        assert not bad_mig_re.search(content), f"迁移文件 {mig_file.name} 包含不兼容 PostgreSQL 的 Boolean 整型 server_default，请改用 sa.true()/sa.false()"
