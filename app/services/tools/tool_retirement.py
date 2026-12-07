# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 20:20:55
# @Author  : yangyuexiong
# @File    : tool_retirement.py

"""标记已过保留期且没有执行引用的脚本版本。"""

from time import time

from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_config
from app.core.enums import RunState, SandboxJobState, ToolEnvironmentState, ToolKind
from app.models.agents.agent_config import AgentConfig
from app.models.runs.agent_run import AgentRun
from app.models.tools.script_test_job import ScriptTestJob
from app.models.skills.skill import AgentSkill, RunSkill, Skill, SkillVersion
from app.models.skills.skill_package import SkillDraft, SkillScript
from app.models.tools.tool import AgentTool, RunTool, UserTool, UserToolVersion

ENDED_RUN_STATES = (RunState.COMPLETED, RunState.FAILED, RunState.CANCELLED, RunState.TIMED_OUT)


async def retire_script_versions(db: AsyncSession, *, retention_seconds: int | None = None) -> int:
    """在 Tool 和 Skill 更新使用的行锁下复核引用，保留历史版本行。"""
    # 延迟导入：包服务经报表、工具注册和资源清理依赖版本回收。
    from app.services.skills.skill_packages import package_digest

    now = int(time())
    if retention_seconds is None:
        retention_seconds = get_config().TOOL_ENVIRONMENT_RETENTION_SECONDS
    cutoff = now - retention_seconds
    direct_agent = (
        select(AgentTool.id)
        .join(AgentConfig, AgentConfig.id == AgentTool.agent_id)
        .where(
            AgentTool.tool_id == UserToolVersion.tool_id,
            AgentTool.tool_version == UserToolVersion.version,
            AgentTool.is_deleted == 0,
            AgentConfig.is_deleted == 0,
        )
        .exists()
    )
    direct_run = (
        select(RunTool.id)
        .join(AgentRun, AgentRun.id == RunTool.run_id)
        .where(
            RunTool.tool_id == UserToolVersion.tool_id,
            RunTool.tool_version == UserToolVersion.version,
            AgentRun.state.not_in(ENDED_RUN_STATES),
        )
        .exists()
    )
    in_test = (
        select(ScriptTestJob.id)
        .where(
            ScriptTestJob.tool_id == UserToolVersion.tool_id,
            ScriptTestJob.tool_version == UserToolVersion.version,
            ScriptTestJob.state.in_((SandboxJobState.QUEUED, SandboxJobState.RUNNING)),
            ScriptTestJob.expires_at > now,
        )
        .exists()
    )
    active_skill_agent = (
        select(AgentSkill.id)
        .join(AgentConfig, AgentConfig.id == AgentSkill.agent_id)
        .where(
            AgentSkill.skill_id == SkillVersion.skill_id,
            AgentSkill.skill_version == SkillVersion.version,
            AgentSkill.is_deleted == 0,
            AgentConfig.is_deleted == 0,
        )
        .exists()
    )
    active_skill_run = (
        select(RunSkill.id)
        .join(AgentRun, AgentRun.id == RunSkill.run_id)
        .where(
            RunSkill.skill_id == SkillVersion.skill_id,
            RunSkill.skill_version == SkillVersion.version,
            AgentRun.state.not_in(ENDED_RUN_STATES),
        )
        .exists()
    )
    active_skill = (
        select(SkillScript.id)
        .join(
            SkillVersion,
            and_(SkillVersion.skill_id == SkillScript.skill_id, SkillVersion.content_hash == SkillScript.package_hash),
        )
        .join(Skill, Skill.id == SkillVersion.skill_id)
        .where(
            SkillScript.tool_id == UserToolVersion.tool_id,
            SkillScript.tool_version == UserToolVersion.version,
            or_(
                and_(Skill.is_deleted == 0, or_(Skill.current_version == SkillVersion.version, active_skill_agent)),
                active_skill_run,
            ),
        )
        .exists()
    )
    eligible = (
        UserToolVersion.retired_at.is_(None),
        UserToolVersion.update_timestamp <= cutoff,
        UserToolVersion.environment_state != ToolEnvironmentState.BUILDING,
        ~direct_agent,
        ~direct_run,
        ~in_test,
        ~active_skill,
    )
    historical = or_(UserTool.skill_id.is_not(None), UserTool.is_deleted != 0, UserTool.current_version != UserToolVersion.version)
    candidates = (
        await db.execute(
            select(UserToolVersion.id, UserTool.id, UserTool.skill_id)
            .join(UserTool, UserTool.id == UserToolVersion.tool_id)
            .where(UserTool.kind == ToolKind.SCRIPT, UserTool.update_timestamp <= cutoff, historical, *eligible)
            .order_by(UserToolVersion.id)
        )
    ).all()
    retired = 0
    for version_id, tool_id, skill_id in candidates:
        if skill_id is not None:
            skill = await db.get(Skill, skill_id, with_for_update=True, populate_existing=True)
            draft = await db.scalar(select(SkillDraft).where(SkillDraft.skill_id == skill_id).with_for_update())
            if skill and not skill.is_deleted and draft and not draft.is_deleted:
                draft_binding = await db.scalar(
                    select(SkillScript.id)
                    .join(
                        UserToolVersion,
                        and_(UserToolVersion.tool_id == SkillScript.tool_id, UserToolVersion.version == SkillScript.tool_version),
                    )
                    .where(UserToolVersion.id == version_id, SkillScript.package_hash == package_digest(draft.files))
                )
                if draft_binding is not None:
                    continue
        tool = await db.get(UserTool, tool_id, with_for_update=True, populate_existing=True)
        if tool is None or tool.update_timestamp > cutoff:
            continue
        result = await db.execute(
            update(UserToolVersion)
            .where(
                UserToolVersion.id == version_id,
                *eligible,
                select(UserTool.id).where(UserTool.id == tool_id, historical).exists(),
            )
            .values(
                retired_at=now,
                update_time=UserToolVersion.update_time,
                update_timestamp=UserToolVersion.update_timestamp,
            )
        )
        retired += result.rowcount
    return retired
