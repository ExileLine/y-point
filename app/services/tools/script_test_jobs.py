# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 20:15:18
# @Author  : yangyuexiong
# @File    : script_test_jobs.py

"""提交并处理固定脚本版本的沙箱验证任务。"""

import asyncio
import json
from dataclasses import dataclass
from time import time
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from jsonschema import Draft202012Validator, ValidationError
from loguru import logger
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import BaseConfig, get_config
from app.core.custom_exception import CustomException
from app.core.enums import SandboxJobKind, SandboxJobState, ToolEnvironmentState, ToolLeaseKind
from app.models.identity.admin import Admin
from app.models.tools.script_test_job import ScriptTestJob
from app.models.skills.skill import Skill
from app.models.skills.skill_package import SkillDraft
from app.models.tools.tool import UserTool, UserToolVersion
from app.services.identity.identity import audit
from app.services.mcp.mcp_tools import discover_mcp_tools
from app.services.models.provider_credentials import credential_ciphers
from app.services.tools.script_sandbox import SandboxConfigurationError, SandboxExecutionError, ScriptSandboxLimits, run_script
from app.services.skills.skill_packages import package_digest, read_resource
from app.services.tools.tool_environments import pin_script_image, require_script_environment
from app.services.tools.tool_execution import ToolAdmissionLimits, ToolCapacityError, tool_execution_slot

RESULT_RETENTION_SECONDS = 86400
QUEUE_TIMEOUT_SECONDS = 300


@dataclass(frozen=True, repr=False)
class ScriptJobSettings:
    """固定试运行时限和 API 与 Worker 共用的加解密配置。"""

    test_timeout: int
    discovery_timeout: int
    encrypt: Fernet
    decrypt: MultiFernet
    admission: ToolAdmissionLimits
    sandbox: ScriptSandboxLimits

    @classmethod
    def capture(cls, config: BaseConfig | None = None) -> "ScriptJobSettings":
        """从进程配置创建试运行和 MCP 发现任务共用的设置。"""
        config = config if config is not None else get_config()
        encrypt, decrypt = credential_ciphers(config)
        return cls(
            test_timeout=config.SCRIPT_TEST_TIMEOUT_SECONDS,
            discovery_timeout=config.MCP_DISCOVERY_TIMEOUT_SECONDS,
            encrypt=encrypt,
            decrypt=decrypt,
            admission=ToolAdmissionLimits.capture(config),
            sandbox=ScriptSandboxLimits.capture(config),
        )


async def submit_script_test(
    db: AsyncSession,
    owner_id: int,
    version: UserToolVersion,
    arguments: dict,
    *,
    draft_revision: int | None = None,
    package_hash: str | None = None,
    path: str | None = None,
    settings: ScriptJobSettings | None = None,
) -> dict:
    """先验证参数，再持久化可由独立 Worker 领取的任务。"""
    if version.requirements and version.environment_state != ToolEnvironmentState.READY:
        raise CustomException(status_code=409, custom_code=10005, detail="依赖环境尚未准备成功，请查看进度或重试")
    try:
        Draft202012Validator(version.input_schema).validate(arguments)
        encoded = json.dumps(arguments, ensure_ascii=False, allow_nan=False).encode()
        if len(encoded) > 64 * 1024:
            raise ValueError("试运行参数超过 64 KiB")
    except (ValidationError, ValueError, RecursionError):
        raise CustomException(status_code=400, custom_code=10005, detail="脚本试运行参数无效或超过大小上限") from None
    await db.scalar(select(Admin.id).where(Admin.id == owner_id).with_for_update())
    pending = await db.scalar(
        select(ScriptTestJob.id)
        .where(
            ScriptTestJob.owner_id == owner_id,
            ScriptTestJob.state.in_((SandboxJobState.QUEUED, SandboxJobState.RUNNING)),
            ScriptTestJob.expires_at > int(time()),
        )
        .offset(7)
        .limit(1)
    )
    if pending is not None:
        raise CustomException(status_code=429, custom_code=10005, detail="试运行任务过多，请等待现有任务结束")
    settings = settings or ScriptJobSettings.capture()
    job_id = str(uuid4())
    db.add(
        ScriptTestJob(
            id=job_id,
            owner_id=owner_id,
            tool_id=version.tool_id,
            tool_version=version.version,
            draft_revision=draft_revision,
            package_hash=package_hash,
            path=path,
            state=SandboxJobState.QUEUED,
            expires_at=int(time()) + QUEUE_TIMEOUT_SECONDS,
            payload=settings.encrypt.encrypt(encoded).decode(),
        )
    )
    await db.commit()
    return {"job_id": job_id, "state": SandboxJobState.QUEUED}


async def script_test_status(db: AsyncSession, job_id: str, owner_id: int, *, settings: ScriptJobSettings | None = None) -> dict:
    """仅向提交者公开状态和结果。"""
    job = await db.get(ScriptTestJob, job_id)
    if job is None or job.owner_id != owner_id or job.kind != SandboxJobKind.SCRIPT:
        raise CustomException(status_code=404, custom_code=10002, detail="试运行任务不存在或已过期")
    if job.expires_at <= int(time()):
        if job.state in {SandboxJobState.COMPLETED, SandboxJobState.FAILED}:
            raise CustomException(status_code=404, custom_code=10002, detail="试运行任务不存在或已过期")
        return {"job_id": job_id, "state": SandboxJobState.FAILED, "error": "试运行排队或执行已超时，请重新提交"}
    data = {"job_id": job_id, "state": job.state, "path": job.path, "error": job.error}
    if job.state == SandboxJobState.COMPLETED:
        settings = settings or ScriptJobSettings.capture()
        try:
            result = settings.decrypt.decrypt(job.payload.encode()).decode()
        except InvalidToken:
            raise CustomException(status_code=410, custom_code=10005, detail="试运行结果无法解密，请重新试运行") from None
        data.update(result=result, verified=True)
    return data


async def _fixed_definition(db: AsyncSession, job: ScriptTestJob, *, lock: bool = False):
    """核对提交者、固定 Tool 版本和完整 Skill 草稿摘要。"""
    owner = await db.get(Admin, job.owner_id)
    tool = await db.get(UserTool, job.tool_id, populate_existing=True)
    skill = None
    if job.path is not None and tool is not None and tool.skill_id is not None:
        skill = await db.get(Skill, tool.skill_id, with_for_update=lock, populate_existing=True)
    if lock and tool is not None:
        tool = await db.get(UserTool, job.tool_id, with_for_update=True, populate_existing=True)
    if (
        owner is None
        or owner.status != 1
        or owner.is_deleted
        or tool is None
        or tool.owner_id != job.owner_id
        or tool.is_deleted
        or tool.current_version != job.tool_version
    ):
        raise ValueError("Tool 版本或授权已变化，请重新试运行")
    version = await db.scalar(
        select(UserToolVersion).where(
            UserToolVersion.tool_id == job.tool_id,
            UserToolVersion.version == job.tool_version,
            UserToolVersion.retired_at.is_(None),
        )
    )
    if version is None:
        raise ValueError("Tool 版本已失效，请重新试运行")
    draft = None
    if job.path is not None:
        statement = select(SkillDraft).where(SkillDraft.skill_id == tool.skill_id).execution_options(populate_existing=True)
        draft = await db.scalar(statement.with_for_update() if lock else statement)
        if (
            skill is None
            or skill.owner_id != job.owner_id
            or skill.is_deleted
            or draft is None
            or draft.revision != job.draft_revision
            or package_digest(draft.files) != job.package_hash
        ):
            raise ValueError("Skill 草稿已变化，请重新试运行")
    return tool, version, draft


async def process_next_script_test(sessions: async_sessionmaker[AsyncSession], *, settings: ScriptJobSettings | None = None) -> bool:
    """原子领取一项任务，Worker 中断后的任务到期并要求重新提交。"""
    now = int(time())
    settings = settings or ScriptJobSettings.capture()
    timeout = settings.test_timeout
    async with sessions.begin() as db:
        await db.execute(
            delete(ScriptTestJob).where(
                ScriptTestJob.state.in_((SandboxJobState.COMPLETED, SandboxJobState.FAILED)),
                ScriptTestJob.expires_at <= now,
            )
        )
        await db.execute(
            update(ScriptTestJob)
            .where(
                ScriptTestJob.state.in_((SandboxJobState.QUEUED, SandboxJobState.RUNNING)),
                ScriptTestJob.expires_at <= now,
            )
            .values(state=SandboxJobState.FAILED, payload=None, error="试运行排队或执行已超时，请重新提交", expires_at=now + RESULT_RETENTION_SECONDS)
        )
        candidate = await db.scalar(
            select(ScriptTestJob)
            .where(ScriptTestJob.state == SandboxJobState.QUEUED)
            .order_by(ScriptTestJob.expires_at, ScriptTestJob.id)
            .limit(1)
            .with_for_update(skip_locked=True),
        )
        if candidate is None:
            return False
        job_id = candidate.id
        deadline = candidate.expires_at if candidate.kind == SandboxJobKind.MCP_STDIO else now + timeout + 120
        claimed = await db.execute(
            update(ScriptTestJob)
            .where(ScriptTestJob.id == job_id, ScriptTestJob.state == SandboxJobState.QUEUED)
            .values(state=SandboxJobState.RUNNING, expires_at=deadline),
        )
        if claimed.rowcount != 1:
            return False

    try:
        async with sessions() as db:
            job = await db.get(ScriptTestJob, job_id)
            if job.kind == SandboxJobKind.MCP_STDIO:
                await _process_stdio_discovery(db, job, settings)
                return True
            async with asyncio.timeout(timeout + 60):
                _, version, draft = await _fixed_definition(db, job)
                arguments = json.loads(settings.decrypt.decrypt(job.payload.encode()))
                async with tool_execution_slot(sessions, job.owner_id, None, ToolLeaseKind.CALL, timeout + 60, settings=settings.admission):
                    await pin_script_image(db, version, image_tag=settings.sandbox.image)
                    dependency_dir = settings.sandbox.storage.dependency_dir if settings.sandbox.storage is not None else None
                    environment = await require_script_environment(version, dependency_dir=dependency_dir)
                    options = {}
                    if draft is not None:
                        options = {
                            "package_files": {path: await read_resource(db, job.owner_id, entry) for path, entry in draft.files.items()},
                            "entrypoint": job.path,
                        }
                    async with asyncio.timeout(timeout):
                        result = await run_script(
                            version.script_language, version.source_code, arguments, timeout,
                            environment=environment, limits=settings.sandbox, **options,
                        )
            tool, version, _ = await _fixed_definition(db, job, lock=True)
            finished = await db.execute(
                update(ScriptTestJob)
                .where(
                    ScriptTestJob.id == job_id,
                    ScriptTestJob.state == SandboxJobState.RUNNING,
                    ScriptTestJob.expires_at > int(time()),
                )
                .values(
                    state=SandboxJobState.COMPLETED,
                    payload=settings.encrypt.encrypt(result.encode()).decode(),
                    expires_at=int(time()) + RESULT_RETENTION_SECONDS,
                )
            )
            if finished.rowcount != 1:
                return True
            version.verified = True
            if job.path is None:
                tool.enabled = True
            audit(db, "tool.verified" if job.path is None else "skill.script_tested", actor_id=job.owner_id, target_id=tool.skill_id or tool.id)
            await db.commit()
        return True
    except TimeoutError:
        error = "脚本试运行超时，请减少计算量或联系管理员"
    except (SandboxExecutionError, SandboxConfigurationError, ToolCapacityError, ValueError) as exc:
        error = str(exc)[:256]
    except Exception as exc:
        logger.warning("脚本试运行失败：{}", type(exc).__name__)
        error = "试运行失败，请重试"
    async with sessions.begin() as db:
        await db.execute(
            update(ScriptTestJob)
            .where(ScriptTestJob.id == job_id, ScriptTestJob.state == SandboxJobState.RUNNING)
            .values(
                state=SandboxJobState.FAILED,
                payload=None,
                error=error,
                expires_at=int(time()) + RESULT_RETENTION_SECONDS,
            )
        )
    return True


async def _process_stdio_discovery(db: AsyncSession, job: ScriptTestJob, settings: ScriptJobSettings) -> None:
    """执行 API 已校验的受管 MCP 配置，并短暂保存脱敏目录。"""
    config, credentials = json.loads(settings.decrypt.decrypt(job.payload.encode()))
    tools = await discover_mcp_tools(config, credentials)
    encoded = json.dumps(tools, ensure_ascii=False).encode()
    await db.execute(
        update(ScriptTestJob)
        .where(
            ScriptTestJob.id == job.id,
            ScriptTestJob.state == SandboxJobState.RUNNING,
            ScriptTestJob.expires_at > int(time()),
        )
        .values(state=SandboxJobState.COMPLETED, payload=settings.encrypt.encrypt(encoded).decode(), expires_at=int(time()) + 60)
    )
    await db.commit()


async def discover_stdio_on_worker(
    sessions: async_sessionmaker[AsyncSession],
    owner_id: int,
    config: dict,
    credentials: str | None,
    *,
    settings: ScriptJobSettings | None = None,
) -> list[dict]:
    """保留同步 MCP 管理 API 契约，Docker 操作交给持有 socket 的 Worker。"""
    settings = settings or ScriptJobSettings.capture()
    budget = settings.discovery_timeout
    job_id = str(uuid4())
    async with asyncio.timeout(budget):
        async with sessions.begin() as db:
            db.add(
                ScriptTestJob(
                    id=job_id,
                    owner_id=owner_id,
                    tool_id=0,
                    tool_version=0,
                    kind=SandboxJobKind.MCP_STDIO,
                    state=SandboxJobState.QUEUED,
                    expires_at=int(time()) + budget + 1,
                    payload=settings.encrypt.encrypt(json.dumps([config, credentials]).encode()).decode(),
                )
            )
        while True:
            async with sessions() as db:
                job = await db.get(ScriptTestJob, job_id)
                if job.state == SandboxJobState.COMPLETED:
                    result = json.loads(settings.decrypt.decrypt(job.payload.encode()))
                    await db.delete(job)
                    await db.commit()
                    return result
                if job.state == SandboxJobState.FAILED:
                    raise ValueError("Worker 的 MCP 发现失败")
            await asyncio.sleep(0.25)
