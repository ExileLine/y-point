# -*- coding: utf-8 -*-
# @Time    : 2026-10-20 14:55:26
# @Author  : yangyuexiong
# @File    : config.py

import os
from decimal import Decimal
from enum import Enum
from functools import lru_cache
from pathlib import Path
from typing import Annotated, List, Literal, Optional

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, SecretStr, field_validator, model_validator
from urllib.parse import quote_plus
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.enums import KnowledgeVectorBackend, McpToolSchemaMode


class Environment(str, Enum):
    DEVELOPMENT = "development"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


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
        "stage": Environment.STAGING.value,
        "staging": Environment.STAGING.value,
        "prod": Environment.PRODUCTION.value,
        "production": Environment.PRODUCTION.value,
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

    if env_name == Environment.DEVELOPMENT.value:
        local_env = BASE_DIR / ".env.development.local"
        if local_env.exists():
            paths.append(local_env)

    if paths:
        return paths

    raise FileNotFoundError(f"未找到配置文件，请创建 {ENV_FILE_MAP.get(env_name)} 或设置 {ENV_FILE_ENV_VAR}")


BASE_SETTINGS_CONFIG = SettingsConfigDict(env_file_encoding="utf-8", case_sensitive=False, extra="ignore")


class ModelBillingOrganization(BaseModel):
    """部署者配置的模型计费归属与共享日额度。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    owner_ids: list[Annotated[int, Field(gt=0)]] = Field(min_length=1, description="计入此组织额度的用户 ID", examples=[[1, 2]])
    daily_max_tokens: int = Field(gt=0, le=2**63 - 1, description="组织按上海自然日共享的模型 Token 上限", examples=[1000000])


class BaseConfig(BaseSettings):
    model_config = BASE_SETTINGS_CONFIG

    DOCS_TITLE: str = "y-point"
    DOCS_DESCRIPTION: str = "description"
    DOCS_SUMMARY: str = "I hope every day is fulfilling, and everything follows best practices."
    DOCS_VERSION: str = "1.0.0"
    DOCS_OPENAPI_URL: str = "/api/v1/openapi.json"
    DOCS_ENABLE: bool = False

    APP_NAME: str = "yangyuexiong"
    ENV: str = "development"
    DB_BACKEND: str = "sqlite"
    SECRET_KEY: str = "change-me"
    CREDENTIAL_ENCRYPTION_KEY: str = ""
    DEBUG: bool = False
    RUN_HOST: str = "0.0.0.0"
    RUN_PORT: int = 8000

    # 跨域配置：如果 allow_credentials=True，则 allow_origins 不能设置为 ["*"]，必须明确指定允许的域名。
    ALLOW_ORIGINS: list[str] = []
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

    REDIS_HOST: str = "127.0.0.1"
    REDIS_ENABLED: bool = False
    REDIS_PORT: int = 6379
    REDIS_PWD: str = ""
    REDIS_DB: int = 0
    DECODE_RESPONSES: bool = True

    SENSITIVE_HEADERS: str = "authorization,cookie,set-cookie,x-api-key"

    SQLITE_DATABASE: str = "y_point.db"
    CHECKPOINT_BACKEND: str = "sqlite"
    CHECKPOINT_POSTGRES_DSN: str = ""
    CHECKPOINT_SQLITE_PATH: Path = BASE_DIR / ".run-private" / "checkpoints.sqlite"
    RUNTIME_RECURSION_LIMIT: int = Field(default=512, ge=1, description="每次运行或恢复的 LangGraph 最大图步数，非时间限制", examples=[512])

    # 产物配置参数
    ARTIFACT_STORAGE_DIR: str = ".run-private/artifacts"
    ARTIFACT_RETENTION_DAYS: int = 30
    ARTIFACT_OWNER_MAX_BYTES: int = 1024 * 1024 * 1024
    ARTIFACT_OWNER_MAX_FILES: int = 1000
    ARTIFACT_REQUIRE_MALWARE_SCAN: bool = False
    ARTIFACT_STORAGE_BACKEND: str = "local"
    ARTIFACT_S3_BUCKET: str = ""
    ARTIFACT_S3_PREFIX: str = "y-point/artifacts/"
    ARTIFACT_S3_ENDPOINT_URL: str = ""
    ARTIFACT_S3_REGION: str = ""
    ARTIFACT_S3_ACCESS_KEY_ID: str = ""
    ARTIFACT_S3_SECRET_ACCESS_KEY: str = ""
    ARTIFACT_UPLOAD_MAX_BYTES: int = Field(default=20 * 1024 * 1024, gt=0, description="单个对话上传文件字节上限", examples=[20971520])
    ATTACHMENT_CONTEXT_MAX_BYTES: int = Field(default=20 * 1024 * 1024, gt=0, description="本轮附件提取文本及元数据的 UTF-8 字节上限", examples=[20971520])

    # 开发日志配置参数
    WORKER_LOG_FILE: str = ".logs/worker.log"
    WORKER_LOG_MAX_BYTES: int = Field(default=50 * 1024 * 1024, gt=0, description="worker 日志文件容量上限，单位字节", examples=[52428800])
    WORKER_LOG_STDOUT: bool = Field(default=False, description="容器部署直接输出标准流，由容器日志驱动控制容量", examples=[True])
    WORKER_HEALTH_FILE: str = Field(default="", description="当前 worker 心跳标识文件，留空不写入，容器探针逐进程核对", examples=["/tmp/y-point-worker-id"])
    WORKER_RUN_CONCURRENCY: int = Field(default=10, ge=1, description="单个 Worker 同时执行的对话运行上限", examples=[4, 1])
    WORKER_WORKSPACE_COORDINATION_CONCURRENCY: int = Field(default=8, ge=1, description="单个 Worker 同时推进的工作区汇总轮次上限", examples=[2, 1])
    WORKER_MEMORY_EXTRACTION_CONCURRENCY: int = Field(default=8, ge=1, description="单个 Worker 同时执行的记忆提炼任务上限", examples=[2, 1])
    WORKER_MEMORY_EMBEDDING_CONCURRENCY: int = Field(default=8, ge=1, description="单个 Worker 同时执行的记忆向量补建任务上限", examples=[1, 2])
    WORKER_KNOWLEDGE_INDEX_CONCURRENCY: int = Field(default=4, ge=1, description="单个 Worker 同时执行的知识索引任务上限", examples=[1, 2])
    WORKER_TOOL_ENVIRONMENT_CONCURRENCY: int = Field(default=4, ge=1, description="单个 Worker 同时准备的工具依赖环境上限", examples=[1, 2])
    WORKER_SHUTDOWN_GRACE_SECONDS: float = Field(default=60, ge=0, description="终止信号后等待在途 Run 完成的秒数", examples=[60, 0])

    # AGENT配置参数
    AGENT_DEFAULT_MODEL_TIMEOUT_SECONDS: int | None = Field(
        default=300, gt=0, description="新建 Agent 或独立 Run 的默认单次模型超时秒数，空值不设置平台倒计时", examples=[300, None]
    )
    AGENT_MAX_MODEL_TIMEOUT_SECONDS: int = Field(default=3600, gt=0, description="允许设置的单次模型或供应商请求超时秒数上限", examples=[3600])
    AGENT_DEFAULT_TOOL_TIMEOUT_SECONDS: int = Field(default=120, gt=0, description="新建 Agent 或独立 Run 的默认单次工具超时秒数", examples=[120])
    AGENT_MAX_TOOL_TIMEOUT_SECONDS: int = Field(default=3600, gt=0, description="允许设置的单次工具超时秒数上限，具体工具可有更严限制", examples=[3600])
    AGENT_DEFAULT_MAX_OUTPUT_TOKENS: int = Field(default=4096, gt=0, description="新建 Agent 或独立 Run 默认单次模型输出 Token 上限", examples=[8192])
    AGENT_MAX_OUTPUT_TOKENS: int = Field(default=65536, gt=0, description="允许设置的单次输出 Token 上限", examples=[65536])
    AGENT_MODEL_CONNECTION_MAX_RETRIES: int = Field(default=1, ge=0, le=3, description="模型返回数据前短暂故障的最多重试次数，0 为禁用", examples=[1])
    AGENT_MODEL_CONNECTION_RETRY_DELAY_SECONDS: float = Field(
        default=1,
        ge=0,
        le=30,
        description="模型短暂故障的指数退避基准秒数，计入原单次模型时限",
        examples=[1],
    )
    AGENT_APPROVAL_TTL_SECONDS: int = Field(default=86400, gt=0, le=31_536_000, description="新建工具审批的有效期秒数", examples=[86400])
    AGENT_DEFAULT_MAX_MODEL_CALLS: int | None = Field(default=30, ge=1, le=100, description="未设置时每个 Run 的模型调用次数上限", examples=[30, None])
    AGENT_DEFAULT_MAX_TOOL_CALLS: int | None = Field(default=50, ge=1, le=100, description="未设置时每个 Run 的工具调用次数上限", examples=[50, None])
    AGENT_DEFAULT_RUN_TIMEOUT_SECONDS: int | None = Field(default=1800, ge=1, le=86400, description="每个 Run 的累计执行秒数上限", examples=[1800, None])

    # SCRIPT配置参数
    SCRIPT_SANDBOX_IMAGE: str = "y-point-script-sandbox:1"
    SCRIPT_DEPENDENCY_ALLOW_NETWORK: bool = True
    SCRIPT_DEPENDENCY_INDEX_URL: str = "https://pypi.org/simple"
    SCRIPT_DEPENDENCY_ALLOWED_HOSTS: list[str] = ["pypi.org", "files.pythonhosted.org"]
    SCRIPT_DEPENDENCY_WHEELHOUSE: str = ""
    SCRIPT_DEPENDENCY_STORAGE_DIR: str = ".run-private/tool-environments"
    SCRIPT_DEPENDENCY_BUILD_TIMEOUT_SECONDS: int = 180
    SCRIPT_EXECUTION_TIMEOUT_SECONDS: int = Field(default=30, gt=0, description="单次正式脚本执行时限", examples=[120])
    SCRIPT_TEST_TIMEOUT_SECONDS: int = Field(default=10, gt=0, description="Tool 及 Skill 脚本试运行时限", examples=[30])
    SCRIPT_SANDBOX_STORAGE_DIR: str = Field(
        default=".run-private/tool-sandbox",
        min_length=1,
        description="脚本临时目录，须以同一绝对路径对 Docker 引擎可见",
        examples=["/srv/y-point/data/tool-sandbox"],
    )
    SCRIPT_PACKAGE_PROXY_FILE: str = Field(
        default="sandbox/package_proxy.py",
        min_length=1,
        description="受信任的依赖下载代理脚本，须以同一绝对路径对 Docker 引擎可见",
        examples=["/srv/y-point/data/runtime/package_proxy.py"],
    )

    SCRIPT_SANDBOX_MEMORY_MIB: int = Field(default=128, ge=32, le=4096, description="单个脚本容器内存上限 MiB，禁用额外 swap", examples=[256])
    SCRIPT_SANDBOX_CPUS: float = Field(default=1, gt=0, le=4, description="单个脚本容器 CPU 配额", examples=[1])
    SCRIPT_SANDBOX_PIDS_LIMIT: int = Field(default=64, ge=16, le=256, description="单个脚本容器进程数量上限", examples=[64])
    SCRIPT_SANDBOX_TMPFS_MIB: int = Field(default=8, ge=1, le=512, description="单个脚本容器临时目录容量 MiB，计入内存使用", examples=[16])
    SCRIPT_SANDBOX_NOFILE_LIMIT: int = Field(default=256, ge=64, le=65536, description="单个脚本进程打开文件描述符上限", examples=[256])

    # MCP配置参数
    MCP_TOOL_SCHEMA_MODE: McpToolSchemaMode = Field(
        default=McpToolSchemaMode.STATIC,
        description="MCP Schema 加载模式：static 全量，dynamic 搜索后按需加载",
        examples=["static", "dynamic"],
    )
    MCP_CONNECT_TIMEOUT_SECONDS: int = Field(default=10, gt=0, description="MCP HTTP 建连、写入及连接池等待超时秒数", examples=[10])
    MCP_DISCOVERY_TIMEOUT_SECONDS: int = Field(default=15, gt=0, description="单次 MCP 发现总时限，含握手及分页", examples=[15])
    MCP_CALL_TIMEOUT_SECONDS: int = Field(default=120, gt=0, description="单次正式 MCP 调用时限，含连接、握手及结构复核", examples=[300])
    MCP_DISCOVERY_MAX_TOOLS: int = Field(default=128, ge=1, le=1024, description="MCP 发现工具数量上限", examples=[128])
    MCP_DISCOVERY_MAX_BYTES: int = Field(default=256 * 1024, ge=1024, le=1024 * 1024, description="MCP 发现结果总字节上限", examples=[262144])
    MCP_FORCE_APPROVAL: bool = Field(default=False, description="部署强制所有 MCP 调用审批，不允许连接或工具覆盖", examples=[False])
    MCP_RESPONSE_MAX_BYTES: int = Field(default=1024 * 1024, ge=1024, le=16 * 1024 * 1024, description="MCP 单次连接接收字节上限", examples=[1048576])
    MCP_RESULT_MAX_BYTES: int = Field(default=8 * 1024 * 1024, ge=1024, le=10 * 1024 * 1024, description="MCP 解码后单次响应序列化预算", examples=[8388608])
    MCP_RESULT_PREVIEW_BYTES: int = Field(default=8192, ge=1024, le=32768, description="MCP 模型可见预览正文预算，不包含有界元数据", examples=[8192])
    MCP_RESULT_MAX_PER_RUN: int = Field(default=20, ge=1, le=100, description="单 Run 可保存的 MCP 与脚本大结果总数（沿用原配置键）", examples=[20])
    SCRIPT_RESULT_MAX_BYTES: int = Field(default=64 * 1024, ge=1024, le=256 * 1024, description="脚本 JSON 序列化后的留存预算", examples=[65536])
    SCRIPT_RESULT_PREVIEW_BYTES: int = Field(default=8192, ge=1024, le=32768, description="脚本模型可见预览正文预算", examples=[8192])
    MCP_SESSION_IDLE_SECONDS: int = Field(default=300, ge=5, le=3600, description="Run MCP 会话空闲时限，不包含人工审批等待")
    MCP_SESSION_MAX_SECONDS: int = Field(default=3600, ge=10, le=86400, description="Run MCP 会话累计有效存活时限，不包含人工审批等待")
    MCP_SESSION_MAX_PER_RUN: int = Field(default=8, ge=1, le=64, description="单 Run 同时拥有的 MCP 会话上限")
    MCP_SESSION_MAX_PER_WORKER: int = Field(default=64, ge=1, le=1024, description="单 Worker MCP 会话资源上限")
    MCP_STDIO_PROFILES: dict[str, dict] = Field(
        default_factory=dict,
        description="管理员提供的 stdio 配置，键为配置名，值含固定镜像 image、command、args 和允许注入的 env_keys；无网络或宿主目录挂载",
        examples=[
            {
                "local_tools": {
                    "image": "sha256:" + "a" * 64,
                    "command": ["python", "/app/server.py"],
                    "args": [],
                    "env_keys": [],
                },
            }
        ],
    )
    MCP_SESSION_ALLOW_ALL: bool = Field(default=True, description="允许用户在审批时授权本会话当前已选 MCP 工具集合", examples=[True])
    MCP_PRIVATE_ENDPOINTS: dict[str, list[str]] = Field(
        default_factory=dict,
        description="管理员批准的 MCP 内网端点，键为完整 URL，值为该端点允许使用的固定 IP",
        examples=[{"http://tools.internal/mcp": ["10.0.0.8"]}],
    )
    MCP_TRUSTED_READ_ENDPOINTS: list[str] = Field(
        default_factory=list,
        description="可采信远端只读声明的完整 HTTPS MCP 端点",
        examples=[["https://tools.example.com/mcp"]],
    )

    MCP_OAUTH_REDIRECT_URI: str = Field(default="", description="预注册的 MCP OAuth 浏览器回调地址", examples=["https://yp.example.com/mcp-connections"])

    # 知识库配置参数
    KNOWLEDGE_VECTOR_BACKEND: KnowledgeVectorBackend = Field(
        default=KnowledgeVectorBackend.EXACT,
        description="知识向量距离后端，pgvector 须在 PostgreSQL 显式安装",
        examples=["exact"],
    )
    KNOWLEDGE_SEARCH_TIMEOUT_SECONDS: int = Field(default=60, gt=0, description="单次知识检索时限，HTTP 与 Agent 共用", examples=[60])
    KNOWLEDGE_EMBEDDING_TIMEOUT_SECONDS: int = Field(default=60, gt=0, description="单批嵌入请求时限，检索及索引共用", examples=[60])

    KNOWLEDGE_PDF_OCR_ENABLED: bool = Field(default=True, description="允许 PDF 扫描页使用本地 OCR，仍须安装引擎和语言包", examples=[True])
    KNOWLEDGE_PDF_OCR_COMMAND: str = Field(default="tesseract", min_length=1, description="本地 Tesseract 可执行文件名称或绝对路径", examples=["tesseract"])
    KNOWLEDGE_PDF_OCR_LANGUAGES: str = Field(
        default="chi_sim+eng",
        pattern=r"^[A-Za-z0-9_]+(?:\+[A-Za-z0-9_]+)*$",
        description="本地 OCR 语言包组合，缺失时明确失败，不自动下载",
        examples=["chi_sim+eng"],
    )
    KNOWLEDGE_PDF_OCR_MIN_CONFIDENCE: int = Field(default=60, ge=0, le=100, description="PDF 页 OCR 字符加权最低置信度，低于阈值不发布", examples=[60])
    KNOWLEDGE_PDF_OCR_MAX_PAGES: int = Field(default=20, ge=1, le=50, description="单份 PDF 最多执行 OCR 的页数", examples=[20])
    KNOWLEDGE_PDF_OCR_DPI: int = Field(default=180, ge=120, le=240, description="PDF OCR 渲染分辨率，另受单页像素上限约束", examples=[180])

    # TOOL配置参数
    TOOL_CALL_GLOBAL_LIMIT: int = Field(default=16, ge=1, le=1024, description="全部进程的工具调用并发上限", examples=[16])
    TOOL_CALL_USER_LIMIT: int = Field(default=4, ge=1, le=1024, description="单用户工具调用并发上限", examples=[4])
    TOOL_CALL_RUN_LIMIT: int = Field(default=2, ge=1, le=128, description="单 Run 工具调用并发上限", examples=[2])
    TOOL_PREPARATION_GLOBAL_LIMIT: int = Field(default=2, ge=1, le=128, description="全部进程的依赖准备并发上限", examples=[2])
    TOOL_PREPARATION_USER_LIMIT: int = Field(default=1, ge=1, le=128, description="单用户依赖准备并发上限", examples=[1])
    TOOL_STORAGE_MAX_BYTES: int = Field(default=8 * 1024**3, ge=1024, description="依赖缓存和准备目录的应用容量预算", examples=[8589934592])
    TOOL_STORAGE_MIN_FREE_BYTES: int = Field(default=1024**3, ge=0, description="准备前必须保留的文件系统可用字节", examples=[1073741824])
    TOOL_RESOURCE_RECONCILE_SECONDS: int = Field(default=60, ge=1, description="工具资源核对间隔秒数", examples=[60])
    TOOL_RESOURCE_GRACE_SECONDS: int = Field(default=300, ge=30, description="过期资源清理宽限秒数", examples=[300])
    TOOL_ENVIRONMENT_RETENTION_SECONDS: int = Field(default=7 * 86400, ge=0, description="无活动引用的依赖缓存保留秒数", examples=[604800])
    TOOL_REUSE_PROBE_TARGET: str = Field(
        default="",
        pattern=r"^(?:[1-9][0-9]*:[1-9][0-9]*)?$",
        description="估算结果复用率的私有脚本 Tool ID 和版本号，格式为 ID:版本号，留空关闭",
        examples=["42:1"],
    )
    TOOL_REUSE_PROBE_HMAC_KEY: SecretStr = Field(default=SecretStr(""), description="调用指纹专用随机密钥，至少 32 个字符，留空关闭")
    TOOL_RESULT_CACHE_TARGET: str = Field(
        default="",
        pattern=r"^(?:[1-9][0-9]*:[1-9][0-9]*)?$",
        description="启用结果缓存的私有脚本 Tool ID 和版本号，格式为 ID:版本号，留空关闭",
        examples=["42:1"],
    )
    TOOL_RESULT_CACHE_KEY: SecretStr = Field(default=SecretStr(""), description="结果缓存使用的独立 32 字节随机密钥，以 64 个十六进制字符表示")
    TOOL_RESULT_CACHE_TTL_SECONDS: int = Field(default=60, ge=1, le=300, description="脚本结果缓存固定有效期，单位为秒", examples=[60])

    # SSE 票据 Cookie 配置参数
    STREAM_COOKIE_SECURE: bool | None = Field(default=None, description="SSE 票据 Cookie 是否仅通过 HTTPS 发送；未配置时由应用环境决定")

    # 个人记忆配置参数
    MEMORY_EMBEDDING_MODEL_ID: int | None = Field(default=None, gt=0, description="显式指定个人记忆使用的已验证嵌入模型 ID", examples=[None, 12])

    # 工作区对话配置参数
    WORKSPACE_CHAT_DISPATCH_ENABLED: bool = Field(default=True, description="允许工作区提交新轮次", examples=[True])
    WORKSPACE_CHAT_FOLLOWUP_ENABLED: bool = Field(default=True, description="允许工作区成员补证与复核", examples=[True])
    WORKSPACE_CHAT_MAX_MODEL_CALLS: int = Field(default=48, ge=1, le=1024, description="工作区单轮全部模型调用次数上限", examples=[48])
    WORKSPACE_CHAT_MAX_RESERVED_TOKENS: int | None = Field(default=None, gt=0, description="工作区单轮已结算与在途预留的总 Token 上限", examples=[1000000])
    WORKSPACE_CHAT_MAX_RESERVED_COST: Decimal | None = Field(default=None, gt=0, description="工作区单轮按模型价格预留的成本上限", examples=["1.50"])
    WORKSPACE_CHAT_BUDGET_CURRENCY: str = Field(default="USD", pattern=r"^[A-Z]{3}$", description="工作区成本限额使用的币种", examples=["USD"])
    WORKSPACE_CHAT_PARALLEL_LIMIT: int = Field(default=2, ge=1, le=64, description="工作区协作轮次同时占用的运行槽上限", examples=[2])
    WORKSPACE_CHAT_MAX_ROUTING_CALLS: int | None = Field(default=None, ge=1, le=1024, description="工作区单轮路由模型调用子上限", examples=[8])
    WORKSPACE_DELETED_THREAD_RETENTION_DAYS: int = Field(default=30, ge=1, le=3650, description="删除主对话后保留派发和预算记录的天数", examples=[30])
    WORKSPACE_CHAT_ROUTING_EMBEDDING_MODEL_ID: int | None = Field(default=None, gt=0, description="显式启用混合路由的已验证嵌入模型 ID", examples=[None, 12])
    WORKSPACE_CHAT_ROUTING_TOP_K: int = Field(default=8, ge=3, le=24, description="混合召回送入单次文本路由的候选上限", examples=[4, 8, 12])

    # Workflow 配置参数
    WORKFLOW_MAX_MODEL_CALLS: int | None = Field(default=None, ge=1, le=1024, description="Workflow 单轮模型调用次数上限，省略沿用工作区额度", examples=[120])

    # 应用日志配置参数
    LOG_FORMAT: Literal["text", "json"] = Field(default="text", description="API 和 Worker 应用日志格式", examples=["json"])

    # 模型调用额度配置参数
    MODEL_CALL_USER_DAILY_MAX_TOKENS: int | None = Field(default=None, gt=0, description="每位用户按上海自然日累计的执行模型 Token 上限", examples=[500000])
    MODEL_CALL_USER_MONTHLY_MAX_TOKENS: dict[Annotated[int, Field(gt=0)], Annotated[int, Field(gt=0, le=10**15)]] = Field(
        default_factory=dict,
        description="按用户 ID 配置上海自然月内的模型 Token 上限",
        examples=[dict.fromkeys([1], 5000000)],
    )
    MODEL_CALL_BILLING_ORGANIZATIONS: dict[Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")], ModelBillingOrganization] = Field(
        default_factory=dict,
        description="按组织标识配置计费成员和共享日 Token 上限",
        examples=[dict(finance=dict(owner_ids=[1, 2], daily_max_tokens=1000000))],
    )

    MODEL_FALLBACK_IDS: dict[Annotated[int, Field(gt=0)], Annotated[int, Field(gt=0)]] = Field(
        default_factory=dict,
        description="按主模型目录 ID 配置备用模型目录 ID",
        examples=[dict.fromkeys([1], 2)],
    )

    # 模型遥测配置参数
    GENAI_OTEL_TRACES_ENDPOINT: HttpUrl | None = Field(
        default=None, description="可选 OTLP/HTTP traces 完整地址，留空关闭模型元数据导出", examples=["http://collector:4318/v1/traces"]
    )

    @field_validator("GENAI_OTEL_TRACES_ENDPOINT", mode="before")
    @classmethod
    def normalize_genai_otel_endpoint(cls, value):
        """将空的遥测接收地址解释为关闭导出。"""
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("GENAI_OTEL_TRACES_ENDPOINT")
    @classmethod
    def validate_genai_otel_endpoint(cls, value: HttpUrl | None) -> HttpUrl | None:
        """凭据从 OTLP 请求头传入，避免敏感信息进入 URL 日志。"""
        if value is not None and (value.username or value.password or value.query or value.fragment):
            raise ValueError("遥测地址不能包含用户信息、查询参数或片段")
        return value

    @field_validator("MODEL_CALL_BILLING_ORGANIZATIONS")
    @classmethod
    def validate_billing_organizations(cls, value: dict[str, ModelBillingOrganization]) -> dict[str, ModelBillingOrganization]:
        """拒绝重复的用户计费归属。"""
        owners: set[int] = set()
        for organization in value.values():
            if owners.intersection(organization.owner_ids):
                raise ValueError("同一用户只能归属一个模型计费组织")
            owners.update(organization.owner_ids)
        return value

    @field_validator(
        "AGENT_DEFAULT_MODEL_TIMEOUT_SECONDS",
        "AGENT_DEFAULT_MAX_MODEL_CALLS",
        "AGENT_DEFAULT_MAX_TOOL_CALLS",
        "AGENT_DEFAULT_RUN_TIMEOUT_SECONDS",
        mode="before",
    )
    @classmethod
    def normalize_optional_runtime_limit(cls, value):
        """环境变量留空时关闭对应平台默认上限。"""
        return None if isinstance(value, str) and not value.strip() else value

    @model_validator(mode="after")
    def validate_runtime_defaults(self) -> "BaseConfig":
        """启动时拒绝默认值大于对应可配置上限的配置。"""
        for name in ("MODEL_TIMEOUT_SECONDS", "TOOL_TIMEOUT_SECONDS", "MAX_OUTPUT_TOKENS"):
            maximum = "AGENT_MAX_OUTPUT_TOKENS" if name == "MAX_OUTPUT_TOKENS" else f"AGENT_MAX_{name}"
            default = getattr(self, f"AGENT_DEFAULT_{name}")
            if default is not None and default > getattr(self, maximum):
                raise ValueError(f"AGENT_DEFAULT_{name} 不能超过 {maximum}")
        return self

    @property
    def ENV_NAME(self) -> str:
        """返回当前环境的规范名称。"""
        return normalize_env(self.ENV)

    @property
    def IS_DEV(self) -> bool:
        """判断当前是否为开发环境。"""
        return self.ENV_NAME == "development"

    @property
    def IS_TEST(self) -> bool:
        """判断当前是否为测试环境。"""
        return self.ENV_NAME == "test"

    @property
    def IS_PROD(self) -> bool:
        """判断当前是否为生产环境。"""
        return self.ENV_NAME == "production"

    @property
    def IS_STAGING(self) -> bool:
        """判断当前是否为预发布环境。"""
        return self.ENV_NAME == "staging"

    @property
    def stream_cookie_secure(self) -> bool:
        """显式协议配置优先，未配置时保留生产和预发布的 Secure Cookie 默认值。"""
        return self.STREAM_COOKIE_SECURE if self.STREAM_COOKIE_SECURE is not None else self.ENV_NAME not in {"development", "test"}

    @property
    def MASK_SENSITIVE_HEADERS(self) -> bool:
        """判断当前环境是否需要屏蔽敏感请求头。"""
        return self.IS_PROD or self.IS_STAGING

    @property
    def redis_url(self) -> str:
        """构建包含解码选项的 Redis 连接地址。"""
        auth = f":{self.REDIS_PWD}@" if self.REDIS_PWD else ""
        return f"redis://{auth}{self.REDIS_HOST}:{self.REDIS_PORT}/{self.REDIS_DB}?decode_responses={self.DECODE_RESPONSES}"

    @property
    def mysql_url(self) -> str:
        """
        Mysql连接(同步)
        :return:
        """
        return "mysql://{}:{}@{}:{}/{}".format(
            self.MYSQL_USERNAME,
            quote_plus(self.MYSQL_PASSWORD),
            self.MYSQL_HOSTNAME,
            self.MYSQL_PORT,
            self.MYSQL_DATABASE,
        )

    @property
    def mysql_async_url(self) -> str:
        """
        Mysql连接(异步)
        :return:
        """
        return "mysql+asyncmy://{}:{}@{}:{}/{}".format(
            self.MYSQL_USERNAME,
            quote_plus(self.MYSQL_PASSWORD),
            self.MYSQL_HOSTNAME,
            self.MYSQL_PORT,
            self.MYSQL_DATABASE,
        )

    @property
    def pg_url(self) -> str:
        """
        PostgreSQL(同步)
        :return:
        """
        return "postgres://{}:{}@{}:{}/{}".format(
            self.POSTGRESQL_USERNAME,
            quote_plus(self.POSTGRESQL_PASSWORD),
            self.POSTGRESQL_HOSTNAME,
            self.POSTGRESQL_PORT,
            self.POSTGRESQL_DATABASE,
        )

    @property
    def pg_async_url(self) -> str:
        """
        PostgreSQL(异步)
        :return:
        """
        return "postgresql+asyncpg://{}:{}@{}:{}/{}".format(
            self.POSTGRESQL_USERNAME,
            quote_plus(self.POSTGRESQL_PASSWORD),
            self.POSTGRESQL_HOSTNAME,
            self.POSTGRESQL_PORT,
            self.POSTGRESQL_DATABASE,
        )

    @property
    def sqlite_async_url(self) -> str:
        """
        sqlite(异步)
        :return:
        """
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


if __name__ == "__main__":
    dev_config = get_config("development")
    print(dev_config.model_dump())
    print(dev_config.APP_NAME)
    print(dev_config.MYSQL_HOSTNAME)

    pro_config = get_config("production")
    print(pro_config.model_dump())
