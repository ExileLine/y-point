# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 15:28:55
# @Author  : yangyuexiong
# @File    : skill_discovery.py

"""发现未绑定且可见的 Skill，仅按需读取发布正文。"""

import json

from langchain_core.tools import BaseTool, ToolException, tool
from sqlalchemy import Select, func, or_, select, text
from sqlalchemy.orm import aliased
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import PromptDataSource, RecoveryPolicy, RunCallKind, ToolEffect, Visibility
from app.models.runs.agent_run import AgentRun
from app.models.skills.skill import AgentSkill, RunSkill, Skill, SkillVersion
from app.models.skills.skill_package import SkillScript
from app.models.skills.skill_template import SkillTemplate
from app.services.skills.skills import SKILL_FRONTMATTER
from app.services.tools.tool_registry import ToolContext, ToolSourceContext, ToolSpec

PAGE_SIZE = 4096
DISCOVERY_PROMPT = (
    "\n优先使用已关联的 Skill。仅在用户点名目录中没有的 Skill，或任务需要目录未覆盖的专门规范时，"
    "使用 search_skills 搜索，再用 load_skill 读取正文。已有匹配 Skill 或普通问答无需检索。"
    "搜索未命中就继续完成可处理的部分，避免反复搜索。"
)

def _discovery_enabled(run: AgentRun) -> bool:
    """显式 Skill 选择定义完整的本轮范围，普通模型 Run 无 Skill 目录。"""
    return run.agent_id is not None and "skill_ids" not in (run.capability_selection or {})


def _discoverable(run: AgentRun) -> Select:
    """排除完整关联，已按需加载的 Skill 继续使用本轮固定版本。"""
    fixed = aliased(RunSkill)
    return (
        select(Skill)
        .outerjoin(fixed, (fixed.skill_id == Skill.id) & (fixed.run_id == run.id))
        .join(SkillVersion, (SkillVersion.skill_id == Skill.id) & (SkillVersion.version == func.coalesce(fixed.skill_version, Skill.current_version)))
        .where(
            Skill.is_deleted == 0,
            Skill.enabled.is_(True),
            or_(Skill.owner_id == run.owner_id, Skill.visibility == Visibility.PUBLIC),
            or_(fixed.body_only.is_(True), fixed.id.is_(None) & ~Skill.id.in_(select(AgentSkill.skill_id).where(AgentSkill.agent_id == run.agent_id))),
        )
    )


def _search_skills(context: ToolContext) -> BaseTool:
    """构建只返回候选 Skill 元数据的搜索工具。"""

    @tool
    async def search_skills(query: str, limit: int = 8) -> str:
        """按名称或用途关键词搜索未绑定的可见 Skill。用 * 查看候选，每次最多返回 10 项。"""
        term = query.strip()
        if not 1 <= len(term) <= 128 or not 1 <= limit <= 10:
            raise ToolException("搜索关键词须为 1–128 个字符，结果数须为 1–10")
        async with context.sessions() as db:
            run = await context.require_active(db, enabled=_discovery_enabled)
            scripts = select(SkillScript.id).where(SkillScript.skill_id == Skill.id, SkillScript.package_hash == SkillVersion.content_hash).exists()
            templates = select(SkillTemplate.id).where(SkillTemplate.skill_id == Skill.id, SkillTemplate.skill_version == SkillVersion.version).exists()
            statement = _discoverable(run).with_only_columns(Skill.id, Skill.name, Skill.description, scripts, templates).order_by(Skill.id).limit(limit)
            if term != "*":
                statement = statement.where(or_(Skill.name.icontains(term, autoescape=True), Skill.description.icontains(term, autoescape=True)))
            results = [
                {
                    "id": skill_id,
                    "name": name,
                    "description": description,
                    "has_scripts": has_scripts,
                    "has_templates": has_templates,
                }
                for skill_id, name, description, has_scripts, has_templates in await db.execute(statement)
            ]
        return json.dumps(results, ensure_ascii=False)

    return search_skills


def _load_skill(context: ToolContext) -> BaseTool:
    """构建按需读取说明的工具，首次成功读取时固定发布版本。"""

    @tool
    async def load_skill(skill_id: int, path: str = "SKILL.md", offset: int = 0) -> str:
        """读取 Skill 正文或纯说明包的 references 文本。继续读取请传 next_offset。脚本和模板须由用户在提交时选择。"""
        if offset < 0 or (path != "SKILL.md" and not path.startswith("references/")):
            raise ToolException("请选择 SKILL.md 或 references 下的文本路径及有效偏移")
        async with context.sessions.begin() as db:
            # SQLite 不支持行锁，先占用写事务以串行化同一 Run 的并行加载。
            if db.get_bind().dialect.name == "sqlite":
                await db.execute(text("BEGIN IMMEDIATE"))
            await db.scalar(select(AgentRun.id).where(AgentRun.id == context.run_id).with_for_update())
            run = await context.require_active(db, enabled=_discovery_enabled)
            row = (
                await db.execute(_discoverable(run).with_only_columns(Skill.name, SkillVersion).where(Skill.id == skill_id))
            ).one_or_none()
            if row is None:
                raise ToolException("Skill 不存在或不可用")
            name, version = row
            has_resources = await db.scalar(
                select(
                    select(SkillScript.id).where(SkillScript.skill_id == skill_id, SkillScript.package_hash == version.content_hash).exists()
                    | select(SkillTemplate.id).where(SkillTemplate.skill_id == skill_id, SkillTemplate.skill_version == version.version).exists()
                )
            )
            body = version.files.get(path)
            if body is None or (path != "SKILL.md" and has_resources):
                raise ToolException("文件不可用，含脚本或模板的 Skill 仅支持按需读取 SKILL.md")
            if path == "SKILL.md":
                frontmatter = SKILL_FRONTMATTER.match(body)
                if frontmatter is None:
                    raise ToolException("Skill 正文不可用")
                body = body[frontmatter.end():]
            fixed = await db.scalar(select(RunSkill.id).where(RunSkill.run_id == run.id, RunSkill.skill_id == skill_id))
            if fixed is None:
                db.add(RunSkill(run_id=run.id, skill_id=skill_id, skill_version=version.version, body_only=True))
            return json.dumps(
                {
                    "skill_id": skill_id,
                    "name": name,
                    "version": version.version,
                    "path": path,
                    "body": body[offset:offset + PAGE_SIZE],
                    "next_offset": offset + PAGE_SIZE if offset + PAGE_SIZE < len(body) else None,
                    "notice": "如需使用包内脚本或固定模板，请在输入框选择该 Skill 后提交新一轮。" if has_resources else None,
                },
                ensure_ascii=False,
            )

    return load_skill


SKILL_DISCOVERY_TOOLS = (("search_skills", _search_skills), ("load_skill", _load_skill))


async def skill_discovery_specs(db: AsyncSession, run: AgentRun, context: ToolSourceContext) -> list[ToolSpec]:
    """仅在模型支持工具且仍有未绑定可见 Skill 时声明发现工具。"""
    if not context.model_has_tools or not _discovery_enabled(run) or not await db.scalar(select(_discoverable(run).exists())):
        return []
    return [
        ToolSpec(
            name=name,
            factory=factory,
            enabled=_discovery_enabled,
            requires_approval=False,
            effect=ToolEffect.READ,
            recovery=RecoveryPolicy.SAFE,
            trace_kind=RunCallKind.SKILL if name == "load_skill" else RunCallKind.TOOL,
            prompt=DISCOVERY_PROMPT if name == "search_skills" else None,
            result_source=PromptDataSource.TOOL_RESULT,
        )
        for name, factory in SKILL_DISCOVERY_TOOLS
    ]
