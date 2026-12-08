# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 15:40:41
# @Author  : yangyuexiong
# @File    : skill_publish.py

"""原子发布 Skill 模板与文件资源。"""

import json
from pathlib import PurePosixPath

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.enums import ToolEnvironmentState
from app.models.skills.skill import Skill, SkillVersion
from app.models.skills.skill_package import SkillDraft, SkillScript, SkillVersionFile
from app.models.skills.skill_template import SkillTemplate
from app.models.tools.tool import UserTool, UserToolVersion
from app.services.identity.identity import audit
from app.services.skills.skill_access import skill_output
from app.services.skills.skill_packages import (
    community_script_fields, draft_texts, package_digest, replace_draft, require_skill_draft, resource_transaction, script_fields, validate_draft,
)
from app.services.skills.skill_package_runtime import create_script_binding, renew_retired_script
from app.services.skills.skills import validate_package
from app.services.skills.skill_reports import validate_fields_schema
from app.services.tools.tool_environments import environment_output


async def publish_skill_draft(
    db: AsyncSession, skill_id: int, owner_id: int, expected_revision: int, *, return_readiness: bool = False,
) -> dict:
    """校验并发布固定版本，依赖准备期间保留完整草稿。"""
    item, draft = await require_skill_draft(db, skill_id, owner_id, expected_revision)
    async with resource_transaction(db, owner_id):
        report = await validate_draft(db, item, draft)
        if report["valid"]:
            texts = await draft_texts(db, item, draft.files)
            bindings = await prepare_publish_scripts(db, item, report, texts)
            if report["valid"]:
                await publish_version(db, item, draft, report, texts, bindings, expected_revision)
            elif return_readiness and any(
                (status["environment"] or {}).get("state") in {ToolEnvironmentState.PENDING, ToolEnvironmentState.BUILDING}
                for status in report["scripts"]
            ):
                await db.execute(
                    update(SkillDraft).where(SkillDraft.id == draft.id, SkillDraft.revision == expected_revision)
                    .values(settings={**draft.settings, "auto_publish_revision": expected_revision})
                )
    await db.refresh(item)
    if not report["valid"] and not return_readiness:
        raise CustomException(status_code=409, custom_code=10005, detail="发布校验未通过：" + "；".join(report["errors"]))
    result = skill_output(item)
    if return_readiness:
        result["readiness"] = report
    return result


async def prepare_publish_scripts(db: AsyncSession, item: Skill, report: dict, texts: dict) -> list[SkillScript]:
    """登记通过静态校验的脚本，并由 Worker 准备声明的依赖。"""
    digest = report["content_hash"]
    explicit = report["config"]["scripts"]
    paths = [*explicit, *report["community_scripts"]]
    query = select(SkillScript).where(
        SkillScript.skill_id == item.id, SkillScript.package_hash == digest, SkillScript.path.in_(paths),
    )
    existing = {binding.path: binding for binding in await db.scalars(query)}
    bindings = []
    statuses = {status["path"]: status for status in report["scripts"]}
    for path in paths:
        binding = existing.get(path)
        if binding is None:
            fields = script_fields(path, explicit[path], texts) if path in explicit else community_script_fields(path, texts)
            binding, fixed = await create_script_binding(db, item, digest, path, fields, verified=True)
        else:
            fixed = await db.scalar(select(UserToolVersion).where(
                UserToolVersion.tool_id == binding.tool_id, UserToolVersion.version == binding.tool_version,
            ))
            if fixed.retired_at is not None:
                fixed = await renew_retired_script(db, binding, fixed)
            fixed.verified = True
        bindings.append(binding)
        if path in statuses:
            statuses[path]["verified"] = True
            if fixed.requirements:
                statuses[path]["environment"] = environment_output(fixed)
        if fixed.requirements and fixed.environment_state != ToolEnvironmentState.READY:
            report["errors"].append(f"{path}: " + (
                "依赖准备失败，请重试" if fixed.environment_state == ToolEnvironmentState.FAILED else "正在准备脚本依赖"
            ))
    report["valid"] = not report["errors"]
    return bindings


async def publish_version(
    db: AsyncSession, item: Skill, draft: SkillDraft, report: dict, texts: dict, bindings: list[SkillScript], expected_revision: int,
) -> None:
    """以草稿和当前版本的 CAS 保证完整包只发布一次。"""
    skill_id, owner_id = item.id, item.owner_id
    name, description, _, _ = validate_package(
        {
            "SKILL.md": texts["SKILL.md"],
        },
    )
    next_version = draft.base_version + 1
    settings = {key: value for key, value in draft.settings.items() if key != "auto_publish_revision"}
    result = await db.execute(
        update(Skill)
        .where(Skill.id == skill_id, Skill.current_version == draft.base_version, Skill.is_deleted == 0)
        .values(**settings, name=name, description=description, current_version=next_version)
        .execution_options(synchronize_session=False),
    )
    if result.rowcount != 1:
        raise CustomException(status_code=409, custom_code=10005, detail="已发布版本发生变化，请基于最新版创建草稿")
    # 草稿 CAS 与发布版本 CAS 位于同一事务；过期发布不会留下半个版本。
    await replace_draft(db, draft, draft.files, expected_revision, settings)
    draft.base_version = next_version
    community = set(report["community_scripts"])
    manifest = [dict(entry, path=path, package_file=True) for path, entry in sorted(draft.files.items())]
    for entry in manifest:
        if entry["path"] in community:
            entry["community_script"] = True
        elif entry["path"] in report["config"]["scripts"]:
            entry["auto_pin_script"] = True
    for path, entry in draft.files.items():
        db.add(SkillVersionFile(skill_id=skill_id, skill_version=next_version, path=path, artifact_id=entry["artifact_id"], sha256=entry["sha256"]))
    for path, schema_path in report["config"].get("templates", {}).items():
        entry = draft.files[path]
        schema = validate_fields_schema(json.loads(texts[schema_path]))
        manifest.append(
            {
                "path": path,
                "filename": PurePosixPath(path).name,
                "bytes": entry["bytes"],
                "sha256": entry["sha256"],
                "report_template": True,
                "template_key": path.casefold(),
                "artifact_id": entry["artifact_id"],
                "fields_schema": schema,
            },
        )
        db.add(
            SkillTemplate(
                skill_id=skill_id,
                skill_version=next_version,
                template_key=path.casefold(),
                artifact_id=entry["artifact_id"],
                fields_schema=schema,
            ),
        )
    for binding in bindings:
        tool = await db.get(UserTool, binding.tool_id)
        tool.visibility, tool.enabled = draft.settings["visibility"], True
    db.add(
        SkillVersion(
            skill_id=skill_id,
            version=next_version,
            files=texts,
            manifest=manifest,
            content_hash=report["content_hash"],
            status=1,
            is_deleted=0,
        ),
    )
    audit(db, "skill.package_published", actor_id=owner_id, target_id=skill_id)


async def publish_prepared_skill(db: AsyncSession, tool_version_id: int) -> None:
    """依赖准备成功后继续保存用户提交的草稿修订。"""
    target = (await db.execute(
        select(Skill, SkillDraft, SkillScript.package_hash)
        .join(SkillDraft, SkillDraft.skill_id == Skill.id)
        .join(SkillScript, SkillScript.skill_id == Skill.id)
        .join(UserToolVersion, (UserToolVersion.tool_id == SkillScript.tool_id) & (UserToolVersion.version == SkillScript.tool_version))
        .where(UserToolVersion.id == tool_version_id, Skill.is_deleted == 0)
    )).first()
    if target is None:
        return
    item, draft, digest = target
    if draft.settings.get("auto_publish_revision") != draft.revision or package_digest(draft.files) != digest:
        return
    await publish_skill_draft(db, item.id, item.owner_id, draft.revision, return_readiness=True)
