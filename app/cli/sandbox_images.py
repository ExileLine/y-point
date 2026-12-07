# -*- coding: utf-8 -*-
# @Time    : 2026-11-30 10:35:09
# @Author  : yangyuexiong
# @File    : sandbox_images.py

"""供部署入口读取沙箱镜像引用；查询失败即返回非零，不执行删除。"""

import asyncio
import json
import re

from time import time

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.session import AsyncSessionLocal, close_db
from app.core.config import get_config
from app.core.enums import RunState, SandboxJobState, ToolEnvironmentState, ToolKind
from app.models.runs.agent_run import AgentRun
from app.models.tools.script_test_job import ScriptTestJob
from app.models.base import shanghai_now
from app.models.tools.tool import RunTool, UserTool, UserToolVersion
from app.models.tools.tool_execution import ToolExecutionLease
from app.services.tools.tool_environments import docker_output


async def image_references(sessions: async_sessionmaker) -> dict:
    """保留明确的历史镜像引用，区分不可执行的未绑定旧版本与真正缺失的引用。"""
    metadata = json.loads(await docker_output("image", "inspect", get_config().SCRIPT_SANDBOX_IMAGE))
    current = metadata[0]["Id"]
    if re.fullmatch(r"sha256:[a-f0-9]{64}", current) is None:
        raise ValueError("配置沙箱镜像 ID 无效")
    images = {
        current: ["deployment-config"],
    }
    for profile in get_config().MCP_STDIO_PROFILES.values():
        metadata = json.loads(await docker_output("image", "inspect", profile["image"]))
        identifier = metadata[0]["Id"]
        if re.fullmatch(r"sha256:[a-f0-9]{64}", identifier) is None:
            raise ValueError("MCP stdio 镜像 ID 无效")
        images.setdefault(identifier, []).append("mcp-profile")
    unresolved = 0
    unresolved_details = []
    unbound_details = []
    async with sessions() as db:
        versions = (
            await db.scalars(
                select(UserToolVersion)
                .outerjoin(UserTool, UserTool.id == UserToolVersion.tool_id)
                .where(UserToolVersion.retired_at.is_(None), or_(UserTool.kind == ToolKind.SCRIPT, UserToolVersion.script_language.is_not(None)))
            )
        ).all()
        for version in versions:
            image = version.environment_image
            if image is None:
                # 执行层拒绝未绑定镜像的版本，不猜测原镜像，也不让它保护所有历史镜像。
                if version.verified or version.environment_state == ToolEnvironmentState.READY:
                    unbound_details.append(f"tool:{version.tool_id}:v{version.version}")
                continue
            if re.fullmatch(r"sha256:[a-f0-9]{64}", image) is None:
                raise ValueError("历史脚本镜像 ID 无效")
            images.setdefault(image, []).append(f"tool:{version.tool_id}:v{version.version}")
        missing = await db.scalar(
            select(RunTool.id)
            .outerjoin(UserToolVersion, (RunTool.tool_id == UserToolVersion.tool_id) & (RunTool.tool_version == UserToolVersion.version))
            .where(UserToolVersion.id.is_(None))
            .limit(1),
        )
        if missing is not None:
            unresolved += 1
            unresolved_details.append(f"run-tool:{missing}")
        busy_run = await db.scalar(
            select(AgentRun.id)
            .where(AgentRun.state.in_((RunState.QUEUED, RunState.RUNNING, RunState.WAITING_FOR_APPROVAL, RunState.CANCEL_REQUESTED)))
            .limit(1),
        )
        busy_lease = await db.scalar(select(ToolExecutionLease.id).where(ToolExecutionLease.expires_at > shanghai_now(naive=True)).limit(1))
        testing = await db.scalar(
            select(ScriptTestJob.id)
            .where(ScriptTestJob.state.in_((SandboxJobState.QUEUED, SandboxJobState.RUNNING)), ScriptTestJob.expires_at > int(time()))
            .limit(1),
        )
        building = await db.scalar(select(UserToolVersion.id).where(UserToolVersion.environment_state == ToolEnvironmentState.BUILDING).limit(1))
    return {
        "version": 2,
        "unbound_details": unbound_details,
        "images": images,
        "unresolved": unresolved,
        "unresolved_details": unresolved_details,
        "busy": busy_run is not None or busy_lease is not None or building is not None or testing is not None,
    }


def main() -> None:
    """仅输出结构化引用快照，数据库和 Docker 异常不能降级为空列表。"""

    async def collect() -> dict:
        """在成功与失败后关闭数据库连接。"""
        try:
            return await image_references(AsyncSessionLocal)
        finally:
            await close_db()

    print(json.dumps(asyncio.run(collect()), ensure_ascii=False))


if __name__ == "__main__":
    main()
