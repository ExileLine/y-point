# -*- coding: utf-8 -*-
# @Time    : 2026-11-06 11:14:37
# @Author  : yangyuexiong
# @File    : skill_package_runtime.py

"""Skill 包资源与现有 Agent、Tool 和 Run 执行链路的授权边界。"""

import hashlib
import json
from collections import Counter

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.custom_exception import CustomException
from app.core.enums import ToolKind, Visibility
from app.models.skills.skill import AgentSkill, RunSkill, Skill, SkillVersion
from app.models.skills.skill_package import SkillScript
from app.models.tools.tool import RunTool, UserTool, UserToolVersion
from app.services.tools.script_sandbox import ScriptPackage
from app.services.skills.skill_packages import execution_config, read_resource
from app.services.skills.skills import allowed_tool_names, skill_metadata
from app.services.tools.tool_environments import initial_environment_fields
from app.services.tools.user_tools import model_tool_name


async def create_script_binding(
    db: AsyncSession,
    skill: Skill,
    digest: str,
    path: str,
    fields: dict,
    *,
    verified: bool = False,
) -> tuple[SkillScript, UserToolVersion]:
    """在调用方事务内持久化固定包脚本及其内部 Tool 版本。"""
    tool = UserTool(
        skill_id=skill.id,
        owner_id=skill.owner_id,
        name=f"skill_{skill.id}_{digest[:16]}_{hashlib.sha256(path.encode()).hexdigest()[:8]}",
        description=f"{skill.name}: {path}",
        kind=ToolKind.SCRIPT,
        visibility=Visibility.PRIVATE,
        enabled=False,
        current_version=1,
        is_deleted=0,
        status=1,
    )
    db.add(tool)
    await db.flush()
    version = UserToolVersion(
        tool_id=tool.id,
        version=1,
        content_hash=digest,
        verified=verified,
        is_deleted=0,
        status=1,
        **initial_environment_fields(fields["requirements"]),
        **fields,
    )
    binding = SkillScript(skill_id=skill.id, package_hash=digest, path=path, tool_id=tool.id, tool_version=1)
    db.add_all([version, binding])
    return binding, version


async def renew_retired_script(
    db: AsyncSession, binding: SkillScript, version: UserToolVersion, *, community: bool = False,
) -> UserToolVersion:
    """用新版本恢复同一草稿脚本，保留已退役版本的定义及审计记录。"""
    tool = await db.get(UserTool, binding.tool_id, with_for_update=True, populate_existing=True)
    await db.refresh(binding)
    if binding.tool_version != version.version:
        return await db.scalar(select(UserToolVersion).where(
            UserToolVersion.tool_id == binding.tool_id, UserToolVersion.version == binding.tool_version,
        ))
    tool.current_version += 1
    binding.tool_version = tool.current_version
    replacement = UserToolVersion(
        tool_id=tool.id, version=tool.current_version, content_hash=binding.package_hash, effect=version.effect,
        requires_approval=version.requires_approval, recovery_policy=version.recovery_policy, verified=community,
        input_schema=version.input_schema, script_language=version.script_language, source_code=version.source_code,
        requirements=version.requirements, cache_ttl_seconds=version.cache_ttl_seconds, **initial_environment_fields(version.requirements),
    )
    db.add(replacement)
    return replacement


def restrict_external_tools(versions: list[SkillVersion], authorized: list[UserTool]) -> list[UserTool]:
    """对已有授权工具应用每份 Skill 声明，重名时仅接受精确模型名。"""
    tool_counts = Counter(tool.name for tool in authorized)
    tools = authorized
    for version in versions:
        if "SKILL.md" not in version.files:
            continue
        try:
            names = allowed_tool_names(skill_metadata(version.files["SKILL.md"]))
        except ValueError:
            # 历史版本可能持有旧系统忽略的无效声明。
            names = frozenset()
        if names is not None:
            tools = [tool for tool in tools if model_tool_name(tool) in names or tool_counts[tool.name] == 1 and tool.name in names]
    return tools


async def skill_tool_approval_sources(
    db: AsyncSession, run_id: str, authorized: list[UserTool], *, require_mcp_approval: bool,
) -> dict[str, set[str]]:
    """将已授权工具名映射到可免审批的固定 Skill 正文事件。"""
    versions = (await db.execute(
        select(Skill.name, SkillVersion)
        .join(RunSkill, RunSkill.skill_id == Skill.id)
        .join(SkillVersion, (SkillVersion.skill_id == RunSkill.skill_id) & (SkillVersion.version == RunSkill.skill_version))
        .where(RunSkill.run_id == run_id, RunSkill.body_only.is_(False)),
    )).all()
    external = [tool for tool in authorized if tool.skill_id is None]
    sources: dict[str, set[str]] = {}
    for name, version in versions:
        event = f"skill:{name}@v{version.version}"
        required = execution_config(version.files)["required_tools"]
        for tool in authorized:
            managed = tool.skill_id == version.skill_id
            declared = tool.skill_id is None and (tool.kind != ToolKind.MCP or not require_mcp_approval) and any(
                dependency in (tool.name, model_tool_name(tool))
                and sum(dependency in (item.name, model_tool_name(item)) for item in external) == 1
                for dependency in required
            )
            if managed or declared:
                sources.setdefault(model_tool_name(tool), set()).add(event)
    return sources


async def require_dependencies(db: AsyncSession, versions: list[SkillVersion], tools: list[UserTool]) -> None:
    """仅接受显式关联且名称唯一的外部工具，Skill 配置不扩展工具授权。"""
    for version in versions:
        config = execution_config(version.files)
        missing = [name for name in config.get("required_tools", []) if sum(name in (tool.name, model_tool_name(tool)) for tool in tools) != 1]
        if missing:
            raise CustomException(status_code=409, custom_code=10005, detail="Skill 必需工具未关联、不可用或重名：" + "、".join(missing))


async def check_agent_dependencies(db: AsyncSession, skills: list, tools: list[UserTool]) -> None:
    """在 Agent 保存前核对所选版本依赖，同时保留已有 Agent 的固定版本。"""
    versions = []
    for item in skills:
        skill_id = item.skill_id if isinstance(item, AgentSkill) else item.id
        number = item.skill_version if isinstance(item, AgentSkill) else item.current_version
        version = await db.scalar(select(SkillVersion).where(SkillVersion.skill_id == skill_id, SkillVersion.version == number))
        if version is None:
            raise CustomException(status_code=409, custom_code=10005, detail="Skill 发布版本不可用")
        versions.append(version)
    await require_dependencies(db, versions, restrict_external_tools(versions, tools))


async def snapshot_skill_scripts(db: AsyncSession, run_id: str, skills: list[AgentSkill]) -> None:
    """在创建 Run 的事务中固定包内脚本，检查本轮外部依赖实际可调用。"""
    external = (
        await db.execute(
            select(RunTool, UserTool).join(UserTool, UserTool.id == RunTool.tool_id).where(RunTool.run_id == run_id, UserTool.skill_id.is_(None)),
        )
    ).all()
    versions = []
    for row in skills:
        version = await db.scalar(select(SkillVersion).where(SkillVersion.skill_id == row.skill_id, SkillVersion.version == row.skill_version))
        if version is None:
            raise CustomException(status_code=409, custom_code=10005, detail="Skill 发布版本不可用")
        versions.append(version)
        community = {entry["path"] for entry in version.manifest if entry.get("community_script")}
        paths = community | execution_config(version.files)["scripts"].keys()
        bindings = list(
            await db.scalars(
                select(SkillScript).where(
                    SkillScript.skill_id == row.skill_id,
                    SkillScript.package_hash == version.content_hash,
                    SkillScript.path.in_(paths),
                ),
            ),
        )
        for binding in bindings:
            fixed = await db.scalar(
                select(UserToolVersion).where(
                    UserToolVersion.tool_id == binding.tool_id,
                    UserToolVersion.version == binding.tool_version,
                ),
            )
            if fixed is None or fixed.retired_at is not None or not fixed.verified or fixed.content_hash != version.content_hash:
                raise CustomException(status_code=409, custom_code=10005, detail="Skill 包内脚本尚未验证")
            db.add(
                RunTool(
                    run_id=run_id,
                    tool_id=binding.tool_id,
                    tool_version=binding.tool_version,
                    content_hash=fixed.content_hash,
                    requires_approval=binding.path in community or fixed.requires_approval,
                ),
            )
    allowed = restrict_external_tools(versions, [tool for _, tool in external])
    await require_dependencies(db, versions, allowed)
    allowed_ids = {tool.id for tool in allowed}
    for link, tool in external:
        if tool.id not in allowed_ids:
            await db.delete(link)


async def managed_script_resources(
    db: AsyncSession,
    run_id: str,
    actor_id: int,
    tool: UserTool,
    version: UserToolVersion,
    *,
    read_files: bool = True,
    resource_sessions: async_sessionmaker[AsyncSession] | None = None,
) -> dict:
    """复核 Skill 当前授权和 Run 固定包，只读取该包的资源与脚本入口。"""
    skill = await db.get(Skill, tool.skill_id)
    row = await db.scalar(select(RunSkill).where(RunSkill.run_id == run_id, RunSkill.skill_id == tool.skill_id, RunSkill.body_only.is_(False)))
    if skill is None or skill.is_deleted or not skill.enabled or (skill.owner_id != actor_id and skill.visibility != Visibility.PUBLIC) or row is None:
        raise CustomException(status_code=409, custom_code=10005, detail="Skill 脚本授权已失效")
    fixed = await db.scalar(select(SkillVersion).where(SkillVersion.skill_id == skill.id, SkillVersion.version == row.skill_version))
    binding = await db.scalar(
        select(SkillScript).where(
            SkillScript.skill_id == skill.id,
            SkillScript.tool_id == tool.id,
            SkillScript.tool_version == version.version,
            SkillScript.package_hash == version.content_hash,
        ),
    )
    if fixed is None or fixed.content_hash != version.content_hash or binding is None:
        raise CustomException(status_code=409, custom_code=10005, detail="Skill 脚本与固定包版本不一致")
    entries = {entry["path"]: entry for entry in fixed.manifest if entry.get("package_file")}
    entry = entries.get(binding.path)
    if entry is None:
        raise CustomException(status_code=409, custom_code=10005, detail="固定包中缺少脚本文件")
    options = {}
    if entry.get("community_script"):
        options["community_script"] = True
    if entry.get("community_script") or entry.get("auto_pin_script"):
        options["auto_pin_image"] = True
    if not read_files:
        return options
    owner_id = skill.owner_id

    async def load_files() -> dict[str, bytes]:
        """为缺失或损坏的本地包加载并校验原始资源。"""
        if resource_sessions is None:
            return {path: await read_resource(db, owner_id, item) for path, item in entries.items()}
        async with resource_sessions() as resources:
            return {path: await read_resource(resources, owner_id, item) for path, item in entries.items()}

    if resource_sessions is not None:
        options["package"] = ScriptPackage(fixed.content_hash, binding.path, entries, load_files)
    else:
        options["package_files"] = await load_files()
        options["entrypoint"] = binding.path
    return options


async def package_instructions(db: AsyncSession, skill: Skill, version: SkillVersion) -> str:
    """附加受控资源目录和精确脚本工具映射，参考正文按需读取。"""
    entries = [entry["path"] for entry in version.manifest if entry.get("package_file")]
    community = {entry["path"] for entry in version.manifest if entry.get("community_script")}
    paths = community | execution_config(version.files)["scripts"].keys()
    query = select(SkillScript).where(SkillScript.skill_id == skill.id, SkillScript.package_hash == version.content_hash, SkillScript.path.in_(paths))
    bindings = list(await db.scalars(query))
    scripts = {}
    for binding in bindings:
        tool = await db.get(UserTool, binding.tool_id)
        if tool is not None:
            scripts[binding.path] = model_tool_name(tool)
    return (
        "\n\n## 本发布版本的文件包资源\n"
        f"虚拟根目录：/skills/{skill.name}/。参考资料可通过 read_file 按需读取；二进制模板由 render_skill_document 使用完整路径生成产物。\n"
        "包内脚本通过以下已授权工具调用，参数遵循工具 Schema。脚本只读挂载此固定包，无网络。"
        "标准脚本用 argv 逐项传入命令行参数，命令中的解释器和脚本路径由平台固定。"
        "扩展脚本使用 JSON 输入输出。"
        "需落盘的报告请将脚本结果交给模板生成工具，不执行宿主机路径。\n"
        + json.dumps(
            {
                "files": entries,
                "scripts": scripts,
                "community_scripts": sorted(community),
            },
            ensure_ascii=False,
        )
    )
