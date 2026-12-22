# -*- coding: utf-8 -*-
# @Time    : 2026-12-10 11:51:49
# @Author  : yangyuexiong
# @File    : config.py

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any, List, Optional
from urllib.parse import quote

from loguru import logger
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.enums import Environment

BASE_DIR = Path(__file__).resolve().parents[2]
DEFAULT_ENV = Environment.DEVELOPMENT.value
ENV_FILE_ENV_VAR = "ENV_FILE"
ENV_FILE_MAP = {
    Environment.DEVELOPMENT.value: ".env.development",
    Environment.TEST.value: ".env.test",
    Environment.STAGING.value: ".env.staging",
    Environment.PRODUCTION.value: ".env.production",
}


def normalize_env(env: Optional[str]) -> str:
    """将环境名称或别名规范化为受支持的配置环境。"""
    value = (env or "").strip().lower()
    mapping = {
        "dev": Environment.DEVELOPMENT.value,
        "development": Environment.DEVELOPMENT.value,
        "test": Environment.TEST.value,
        "testing": Environment.TEST.value,
        "prod": Environment.PRODUCTION.value,
        "production": Environment.PRODUCTION.value,
        "stage": Environment.STAGING.value,
        "staging": Environment.STAGING.value,
    }
    return mapping.get(value, value or DEFAULT_ENV)


def resolve_env_files(env_name: str) -> List[Path]:
    """按优先级装载环境配置，开发者本地配置最后覆盖。"""
    if env_name not in ENV_FILE_MAP:
        raise ValueError(f"Unsupported ENV: {env_name}")

    paths: List[Path] = []

    explicit = os.getenv(ENV_FILE_ENV_VAR)
    if explicit:
        explicit_path = Path(explicit)
        if not explicit_path.is_absolute():
            explicit_path = BASE_DIR / explicit_path
        if explicit_path.exists():
            paths.append(explicit_path)
        else:
            raise FileNotFoundError(f"{ENV_FILE_ENV_VAR} 指定的文件不存在: {explicit_path}")

    base_env = BASE_DIR / ".env"
    if base_env.exists():
        paths.append(base_env)

    env_specific = BASE_DIR / ENV_FILE_MAP[env_name]
    if env_specific.exists():
        paths.append(env_specific)

    local_env = BASE_DIR / ".env.development.local"
    if env_name == Environment.DEVELOPMENT.value and local_env.exists():
        paths.append(local_env)

    if paths:
        return paths

    raise FileNotFoundError(f"未找到配置文件，请创建 {ENV_FILE_MAP.get(env_name)} 或设置 {ENV_FILE_ENV_VAR}")


BASE_SETTINGS_CONFIG = SettingsConfigDict(env_file_encoding="utf-8", case_sensitive=False, extra="ignore")


class BaseConfig(BaseSettings):
    model_config = BASE_SETTINGS_CONFIG

    DOCS_TITLE: str = "y-point"
    DOCS_DESCRIPTION: str = "description"
    DOCS_SUMMARY: str = "I hope every day is fulfilling, and everything follows best practices."
    DOCS_VERSION: str = "1.0.0"
    DOCS_OPENAPI_URL: str = "/api/v1/openapi.json"
    DOCS_ENABLE: bool = True

    APP_NAME: str = "y-point"
    ENV: str = "development"
    DB_BACKEND: str = "sqlite"
    SECRET_KEY: str = "change-me"
    CREDENTIAL_ENCRYPTION_KEY: Optional[str] = None
    DEV_SEED_ENABLED: bool = False
    DEBUG: bool = True
    RUN_HOST: str = "0.0.0.0"
    RUN_PORT: int = 8000
    PUBLIC_BASE_URL: Optional[str] = None

    ALLOW_ORIGINS: list[str] = ["*"]
    ALLOW_CREDENTIALS: bool = False
    ALLOW_METHODS: list[str] = ["*"]
    ALLOW_HEADERS: list[str] = ["*"]

    MYSQL_HOSTNAME: str = "127.0.0.1"
    MYSQL_USERNAME: str = "root"
    MYSQL_PASSWORD: str = "password"
    MYSQL_PORT: int = 3306
    MYSQL_DATABASE: str = "y_point"

    POSTGRESQL_HOSTNAME: str = "127.0.0.1"
    POSTGRESQL_USERNAME: str = "postgres"
    POSTGRESQL_PASSWORD: str = "password"
    POSTGRESQL_PORT: int = 5432
    POSTGRESQL_DATABASE: str = "y_point"

    SQLITE_DATABASE: str = "y_point.db"

    REDIS_HOST: str = "127.0.0.1"
    REDIS_PORT: int = 6379
    REDIS_PWD: str = ""
    REDIS_DB: int = 0
    REDIS_ENABLED: bool = False
    DECODE_RESPONSES: bool = True
    CELERY_BROKER_URL: Optional[str] = None
    CELERY_RESULT_BACKEND: Optional[str] = None
    CELERY_TASK_QUEUE: str = "y_point_task_queue"

    SENSITIVE_HEADERS: str = "authorization,cookie,set-cookie,x-api-key"

    AUTH_TOKEN_TTL_SECONDS: int = 3600 * 24 * 7
    AUTH_COOKIE_NAME: str = "yp_session"
    AUTH_COOKIE_SECURE: bool = False

    SCHEDULER_ENABLED: bool = False
    SCHEDULER_LOCK_TTL: int = 60
    SCHEDULER_LOCK_FILE: Optional[str] = None

    # 自定义脚本工具执行沙箱配置（subprocess 默认零依赖开箱即用；opensandbox 连接 OpenSandbox 控制面）
    SCRIPT_SANDBOX_MODE: str = "subprocess"
    OPENSANDBOX_DOMAIN: str = "127.0.0.1:8080"
    OPENSANDBOX_API_KEY: Optional[str] = None
    OPENSANDBOX_DEFAULT_IMAGE: str = "python:3.12-slim"
    OPENSANDBOX_USE_SERVER_PROXY: bool = False
    OPENSANDBOX_TIMEOUT_SECONDS: int = 120

    # 沙箱治理配置（并发限流、镜像白名单、单用户配额与硬超时上限）
    SANDBOX_MAX_CONCURRENCY: int = 4
    SANDBOX_ACQUIRE_TIMEOUT_SECONDS: int = 15
    SANDBOX_MAX_TIMEOUT_SECONDS: int = 120
    SANDBOX_MAX_SCRIPT_BYTES: int = 128_000
    SANDBOX_ALLOWED_IMAGES: List[str] = [
        "python:3.12-slim",
        "python:3.12-alpine",
        "python:3.11-slim",
        "alpine:3.20",
        "yp-sandbox-py:3.12",
    ]
    SANDBOX_RATE_LIMIT_PER_MINUTE: int = 30
    SANDBOX_DAILY_QUOTA_PER_USER: int = 500
    SANDBOX_ALLOW_FALLBACK_TO_SUBPROCESS: bool = False

    # 内置通用 Python 代码解释器（Code Interpreter / Data Analyst）配置（零迁移，复用沙箱治理）
    CODE_INTERPRETER_ENABLED: bool = True
    CODE_INTERPRETER_DEFAULT_TIMEOUT_SECONDS: int = 60
    CODE_INTERPRETER_REQUIRE_APPROVAL: bool = False

    # 平台超级管理员用户名列表与登录暴力破解限流配置
    SUPERADMIN_USERNAMES: List[str] = ["admin"]
    LOGIN_RATE_LIMIT_MAX_ATTEMPTS: int = 10
    LOGIN_RATE_LIMIT_WINDOW_SECONDS: int = 300

    # 是否允许注册和执行本机进程 stdio MCP（默认关闭，防止宿主机任意命令执行）
    MCP_STDIO_ENABLED: bool = False
    MCP_STDIO_ALLOWED_COMMANDS: List[str] = [
        "uvx",
        "npx",
        "mcp-server-fetch",
        "mcp-server-filesystem",
    ]

    # 大附件与长文档解析/OCR 及本地磁盘生命周期 GC 配置
    ATTACHMENT_MAX_FILE_MB: int = 50
    ATTACHMENT_MAX_FULL_CHARS: int = 500_000
    ATTACHMENT_OCR_ENABLED: bool = True
    SANDBOX_WORKSPACE_TTL_HOURS: int = 72
    ORPHAN_ATTACHMENT_TTL_HOURS: int = 24

    # 内置联网搜索与网页正文抓取配置（零数据库迁移，支持多搜索引擎与 SSRF 防护）
    WEB_SEARCH_ENABLED: bool = True
    WEB_SEARCH_PROVIDER: str = "auto"
    WEB_SEARCH_TAVILY_API_KEY: Optional[str] = None
    WEB_SEARCH_BRAVE_API_KEY: Optional[str] = None
    WEB_SEARCH_SERPER_API_KEY: Optional[str] = None
    WEB_SEARCH_SEARXNG_URL: Optional[str] = None
    WEB_SEARCH_TIMEOUT_SECONDS: int = 15
    WEB_SEARCH_MAX_RESULTS: int = 8
    WEB_FETCH_ENABLED: bool = True
    WEB_FETCH_TIMEOUT_SECONDS: int = 15
    WEB_FETCH_MAX_BYTES: int = 2_000_000
    WEB_FETCH_MAX_CHARS: int = 16_000
    WEB_FETCH_ALLOW_PRIVATE_NETWORKS: bool = False

    # 可选 OpenTelemetry / Langfuse 全链路观测导出（默认关闭，零额外开销）
    OTEL_ENABLED: bool = False
    OTEL_SERVICE_NAME: str = "y-point"
    OTEL_EXPORTER_OTLP_ENDPOINT: Optional[str] = None
    OTEL_EXPORTER_OTLP_HEADERS: Optional[str] = None
    LANGFUSE_HOST: Optional[str] = None
    LANGFUSE_PUBLIC_KEY: Optional[str] = None
    LANGFUSE_SECRET_KEY: Optional[str] = None

    @field_validator("SANDBOX_ALLOWED_IMAGES", "MCP_STDIO_ALLOWED_COMMANDS", "SUPERADMIN_USERNAMES", mode="before")
    @classmethod
    def _parse_sandbox_allowed_images(cls, value: Any) -> Any:
        if isinstance(value, str):
            raw = value.strip()
            if not raw:
                return []
            if raw.startswith("["):
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, list):
                        return [str(x).strip() for x in parsed if str(x).strip()]
                except Exception:
                    pass
            return [item.strip() for item in raw.split(",") if item.strip()]
        return value

    @property
    def ENV_NAME(self) -> str:
        """返回当前环境的规范名称。"""
        return normalize_env(self.ENV)

    @property
    def IS_DEV(self) -> bool:
        """判断当前是否为开发环境。"""
        return self.ENV_NAME == Environment.DEVELOPMENT

    @property
    def IS_TEST(self) -> bool:
        """判断当前是否为测试环境。"""
        return self.ENV_NAME == Environment.TEST

    @property
    def IS_PROD(self) -> bool:
        """判断当前是否为生产环境。"""
        return self.ENV_NAME == Environment.PRODUCTION

    @property
    def IS_STAGING(self) -> bool:
        """判断当前是否为预发布环境。"""
        return self.ENV_NAME == Environment.STAGING

    @property
    def MASK_SENSITIVE_HEADERS(self) -> bool:
        """判断当前环境是否需要屏蔽敏感请求头。"""
        return True

    @property
    def redis_url(self) -> str:
        """构建包含解码选项的 Redis 连接地址。"""
        auth = f":{quote(self.REDIS_PWD, safe='')}@" if self.REDIS_PWD else ""
        return f"redis://{auth}{self.REDIS_HOST}:{self.REDIS_PORT}/{self.REDIS_DB}?decode_responses={self.DECODE_RESPONSES}"

    @property
    def redis_transport_url(self) -> str:
        """构建供任务传输层使用的 Redis 连接地址。"""
        auth = f":{quote(self.REDIS_PWD, safe='')}@" if self.REDIS_PWD else ""
        return f"redis://{auth}{self.REDIS_HOST}:{self.REDIS_PORT}/{self.REDIS_DB}"

    @property
    def celery_broker_url(self) -> str:
        """返回显式配置或基于 Redis 的任务代理地址。"""
        return self.CELERY_BROKER_URL or self.redis_transport_url

    @property
    def celery_result_backend(self) -> str:
        """返回显式配置或基于 Redis 的任务结果存储地址。"""
        return self.CELERY_RESULT_BACKEND or self.redis_transport_url

    @property
    def mysql_url(self) -> str:
        """Mysql连接(同步)"""
        return "mysql://{}:{}@{}:{}/{}".format(
            self.MYSQL_USERNAME,
            quote(self.MYSQL_PASSWORD, safe=""),
            self.MYSQL_HOSTNAME,
            self.MYSQL_PORT,
            self.MYSQL_DATABASE,
        )

    @property
    def mysql_async_url(self) -> str:
        """Mysql连接(异步)"""
        return "mysql+asyncmy://{}:{}@{}:{}/{}".format(
            self.MYSQL_USERNAME,
            quote(self.MYSQL_PASSWORD, safe=""),
            self.MYSQL_HOSTNAME,
            self.MYSQL_PORT,
            self.MYSQL_DATABASE,
        )

    @property
    def pg_url(self) -> str:
        """PostgreSQL(同步)"""
        return "postgres://{}:{}@{}:{}/{}".format(
            self.POSTGRESQL_USERNAME,
            quote(self.POSTGRESQL_PASSWORD, safe=""),
            self.POSTGRESQL_HOSTNAME,
            self.POSTGRESQL_PORT,
            self.POSTGRESQL_DATABASE,
        )

    @property
    def pg_async_url(self) -> str:
        """PostgreSQL(异步)"""
        return "postgresql+asyncpg://{}:{}@{}:{}/{}".format(
            self.POSTGRESQL_USERNAME,
            quote(self.POSTGRESQL_PASSWORD, safe=""),
            self.POSTGRESQL_HOSTNAME,
            self.POSTGRESQL_PORT,
            self.POSTGRESQL_DATABASE,
        )

    @property
    def sqlite_async_url(self) -> str:
        """sqlite(异步)"""
        if self.SQLITE_DATABASE == ":memory:":
            return "sqlite+aiosqlite:///:memory:"
        path = Path(self.SQLITE_DATABASE).expanduser()
        if not path.is_absolute():
            path = BASE_DIR / path
        return f"sqlite+aiosqlite:///{path}"

    @property
    def database_url(self) -> str:
        """数据库连接"""
        backend = (self.DB_BACKEND or "mysql").lower()
        if backend == "mysql":
            return self.mysql_async_url
        if backend in {"postgres", "postgresql"}:
            return self.pg_async_url
        if backend == "sqlite":
            return self.sqlite_async_url
        raise ValueError(f"Unsupported DB_BACKEND: {self.DB_BACKEND}")


@lru_cache
def get_config(env: Optional[str] = None) -> BaseConfig:
    """按环境和本地覆盖文件加载并缓存应用配置。"""
    fast_api_env = normalize_env(env or os.getenv("FAST_API_ENV", DEFAULT_ENV))
    env_files = resolve_env_files(fast_api_env)
    logger.info(f"加载配置: env={fast_api_env}, files={[str(p) for p in env_files]}")
    conf = BaseConfig(_env_file=[str(p) for p in env_files])
    if conf.ENV_NAME != fast_api_env:
        logger.warning(f"ENV 不一致：FAST_API_ENV={fast_api_env}, 配置 ENV={conf.ENV_NAME}")
    return conf
