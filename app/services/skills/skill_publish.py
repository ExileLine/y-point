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
from app.models.skills.skill import Skill, SkillVersion
from app.models.skills.skill_package import SkillScript, SkillVersionFile
from app.models.skills.skill_template import SkillTemplate
from app.models.tools.tool import UserTool, UserToolVersion
from app.services.identity.identity import audit
from app.services.skills.skill_access import skill_output
from app.services.skills.skill_packages import community_script_fields, draft_texts, replace_draft, require_skill_draft, resource_transaction, validate_draft
from app.services.skills.skill_package_runtime import create_script_binding, renew_retired_script
from app.services.skills.skills import validate_package
from app.services.skills.skill_reports import validate_fields_schema


async def publish_skill_draft(db: AsyncSession, skill_id: int, owner_id: int, expected_revision: int) -> dict:
    """固定正文、模板和脚本绑定；同时检查草稿修订号与当前发布版本。"""
    item, draft = await require_skill_draft(db, skill_id, owner_id, expected_revision)
    async with resource_transaction(db, owner_id):
        report = await validate_draft(db, item, draft)
        if not report["valid"]:
            raise CustomException(status_code=409, custom_code=10005, detail="发布校验未通过：" + "；".join(report["errors"]))
        texts = await draft_texts(db, item, draft.files)
        name, description, _, _ = validate_package(
            {
                "SKILL.md": texts["SKILL.md"],
            },
        )
        next_version = draft.base_version + 1
        result = await db.execute(
            update(Skill)
            .where(Skill.id == skill_id, Skill.current_version == draft.base_version, Skill.is_deleted == 0)
            .values(**draft.settings, name=name, description=description, current_version=next_version)
            .execution_options(synchronize_session=False),
        )
        if result.rowcount != 1:
            raise CustomException(status_code=409, custom_code=10005, detail="已发布版本发生变化，请基于最新版创建草稿")
        # 草稿 CAS 与发布版本 CAS 位于同一事务；过期发布不会留下半个版本。
        await replace_draft(db, draft, draft.files, expected_revision)
        draft.base_version = next_version
        community = set(report["community_scripts"])
        manifest = [dict(entry, path=path, package_file=True) for path, entry in sorted(draft.files.items())]
        digest = report["content_hash"]
        query = select(SkillScript).where(SkillScript.skill_id == skill_id, SkillScript.package_hash == digest)
        bindings = list(await db.scalars(query))
        bound_paths = {binding.path: binding for binding in bindings}
        for entry in manifest:
            path = entry["path"]
            if path in community:
                entry["community_script"] = True
                if path not in bound_paths:
                    binding, _ = await create_script_binding(db, item, digest, path, community_script_fields(path, texts), verified=True)
                    bindings.append(binding)
                else:
                    binding = bound_paths[path]
                    fixed = await db.scalar(select(UserToolVersion).where(
                        UserToolVersion.tool_id == binding.tool_id, UserToolVersion.version == binding.tool_version,
                    ))
                    if fixed is not None and fixed.retired_at is not None:
                        await renew_retired_script(db, binding, fixed, community=True)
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
    await db.refresh(item)
    return skill_output(item)
