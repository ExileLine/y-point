# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 15:40:41
# @Author  : yangyuexiong
# @File    : skill_access.py

"""提供 Skill 所有权检查、当前版本和返回字段投影。"""

import unicodedata

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.models.skill import Skill, SkillVersion
from app.core.enums import Visibility


async def require_owned_skill(db: AsyncSession, skill_id: int, owner_id: int, lock: bool = False) -> Skill:
    """按所有者查找仍存在的 Skill。"""
    statement = select(Skill).where(Skill.id == skill_id, Skill.owner_id == owner_id, Skill.is_deleted == 0)
    item = await db.scalar(statement.with_for_update() if lock else statement)
    if item is None:
        raise CustomException(status_code=404, custom_code=10002, detail="Skill 不存在")
    return item


async def load_current_skill_version(db: AsyncSession, skill: Skill) -> SkillVersion:
    """读取当前完整包版本。"""
    return await db.scalar(select(SkillVersion).where(SkillVersion.skill_id == skill.id, SkillVersion.version == skill.current_version))


def template_key(filename: str) -> str:
    """规范化资源文件名，禁止目录路径并按不区分大小写的名称定位。"""
    key = unicodedata.normalize("NFC", filename).casefold()
    if not key.endswith(".docx") or len(key) > 255 or any(char in filename for char in ("/", "\\", "\x00")):
        raise ValueError("模板必须使用不含目录的 DOCX 文件名，最多 255 字符")
    return key


async def selected_skills(db: AsyncSession, skill_ids: list[int], owner_id: int, *, lock: bool = False) -> list[Skill]:
    """校验当前用户能关联的启用 Skill，阻止同名包冲突。"""
    if len(skill_ids) != len(set(skill_ids)) or len(skill_ids) > 16:
        raise CustomException(status_code=400, custom_code=10005, detail="最多关联 16 个不重复的 Skill")
    if not skill_ids:
        return []
    statement = select(Skill).where(Skill.id.in_(skill_ids))
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    skills = list(await db.scalars(statement))
    if len(skills) != len(skill_ids) or any(
        item.is_deleted != 0 or not item.enabled or (item.owner_id != owner_id and item.visibility != Visibility.PUBLIC) for item in skills
    ):
        raise CustomException(status_code=404, custom_code=10002, detail="Skill 不存在或不可用")
    if len({item.name for item in skills}) != len(skills):
        raise CustomException(status_code=409, custom_code=10005, detail="关联的 Skill 名称冲突")
    return skills


def skill_output(skill: Skill, version: SkillVersion | None = None) -> dict:
    """仅向所有者返回正文，公开列表只展示元数据。"""
    result = {
        "id": skill.id,
        "owner_id": skill.owner_id,
        "name": skill.name,
        "description": skill.description,
        "category": skill.category,
        "visibility": skill.visibility,
        "enabled": skill.enabled,
        "current_version": skill.current_version,
    }
    if version is not None:
        result.update(files=version.files, manifest=version.manifest, content_hash=version.content_hash)
        templates = [
            {
                **entry,
                "template_key": entry.get("template_key") or template_key(entry["filename"]),
            }
            for entry in version.manifest
            if entry.get("report_template") is True
        ]
        result["report_templates"] = templates
        result["report_template"] = templates[0] if len(templates) == 1 else None
    return result
