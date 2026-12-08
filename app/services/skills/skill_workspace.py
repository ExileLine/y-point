# -*- coding: utf-8 -*-
# @Time    : 2026-12-07 09:34:56
# @Author  : yangyuexiong
# @File    : skill_workspace.py

"""Skill 工作区的草稿事务、文件权限和脚本准备。"""

import asyncio
import hashlib
import json
import zipfile
from pathlib import PurePosixPath
import yaml
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from app.services.skills.skill_access import require_owned_skill, selected_skills, skill_output
from app.core.custom_exception import CustomException
from app.core.enums import ToolEnvironmentState, Visibility
from app.models.identity.admin import Admin
from app.models.skills.skill import Skill, SkillVersion
from app.models.skills.skill_package import SkillDraft, SkillScript
from app.models.tools.tool import UserToolVersion
from app.schemas.skills.skill_package import SkillPackageCreateIn, SkillDraftStartIn, SkillDraftUpdateIn, SkillDraftRevisionIn, SkillScriptTestIn
from app.services.identity.identity import audit
from app.services.tools.script_test_jobs import submit_script_test
from app.services.skills.skill_packages import (
    MAX_PACKAGE_BYTES,
    MAX_RESOURCE_BYTES,
    check_entries,
    draft_texts,
    execution_config,
    package_digest,
    package_path,
    read_resource,
    replace_draft,
    require_skill_draft,
    resource_transaction,
    script_fields,
    store_resource,
    unpack_package,
    validate_draft,
    version_entries,
    file_kind,
)
from app.services.skills.skill_package_runtime import create_script_binding, renew_retired_script
from app.services.skills.skill_publish import publish_skill_draft
from app.services.skills.skills import validate_package
from app.services.tools.tool_environments import initial_environment_fields, environment_output
from app.services.artifacts.artifact_preview import PREVIEW_MEDIA_TYPES, build_artifact_preview
from starlette.datastructures import UploadFile


def draft_output(draft: SkillDraft) -> dict:
    """仅输出逻辑清单，隐藏私有文件存储键。"""
    return {
        "revision": draft.revision,
        "base_version": draft.base_version,
        "content_hash": package_digest(draft.files),
        "files": [dict(entry, path=path) for path, entry in sorted(draft.files.items())],
        "settings": {key: value for key, value in draft.settings.items() if key != "auto_publish_revision"},
    }


async def _create_package(db: AsyncSession, owner_id: int, files: dict[str, bytes]) -> Skill:
    """创建尚未发布的私有 Skill，初始资源只属于草稿。"""
    name, description, _, _ = validate_package(
        {
            "SKILL.md": files.get("SKILL.md", b"").decode("utf-8"),
        },
    )
    async with resource_transaction(db, owner_id) as saved:
        item = Skill(
            owner_id=owner_id,
            name=name,
            description=description,
            visibility=Visibility.PRIVATE,
            enabled=False,
            current_version=0,
            status=1,
            is_deleted=0,
        )
        db.add(item)
        await db.flush()
        entries = {path: await store_resource(db, owner_id, path, data, saved) for path, data in files.items()}
        check_entries(entries)
        db.add(
            SkillDraft(
                skill_id=item.id,
                revision=1,
                base_version=0,
                files=entries,
                settings={
                    "category": None,
                    "visibility": Visibility.PRIVATE,
                    "enabled": True,
                },
            ),
        )
        audit(db, "skill.draft_created", actor_id=owner_id, target_id=item.id)
    return item


async def create_package(body: SkillPackageCreateIn, actor: Admin, db: AsyncSession):
    """使用标准入口文件创建 Skill，根据请求保存可用版本。"""
    text = (
        "---\n"
        + yaml.safe_dump(
            {
                "name": body.name,
                "description": body.description,
            },
            allow_unicode=True,
        )
        + "---\n\n"
        + (body.instructions or "# 执行步骤\n\n")
    )
    try:
        item = await _create_package(
            db,
            actor.id,
            {
                "SKILL.md": text.encode(),
            },
        )
    except ValueError as exc:
        raise CustomException(status_code=400, custom_code=10006, detail=str(exc)) from None
    if body.publish_when_ready:
        return await publish_skill_draft(db, item.id, actor.id, 1, return_readiness=True)
    return skill_output(item)


async def import_package(file: UploadFile, actor: Admin, db: AsyncSession, *, publish_when_ready: bool = False):
    """导入包含一个根目录的标准包；同名对象明确冲突，不覆盖已有草稿。"""
    try:
        files = unpack_package(await file.read(MAX_PACKAGE_BYTES + 1))
        item = await _create_package(db, actor.id, files)
    except (ValueError, zipfile.BadZipFile, yaml.YAMLError) as exc:
        raise CustomException(status_code=400, custom_code=10006, detail=str(exc)) from None
    finally:
        await file.close()
    if publish_when_ready:
        return await publish_skill_draft(db, item.id, actor.id, 1, return_readiness=True)
    return skill_output(item)


async def workspace(skill_id: int, actor: Admin, db: AsyncSession):
    """所有者可读取草稿与历史；其他用户只能查看公开启用的当前包。"""
    item = (
        (await selected_skills(db, [skill_id], actor.id))[0]
        if await db.scalar(select(Skill.owner_id).where(Skill.id == skill_id)) != actor.id
        else await require_owned_skill(db, skill_id, actor.id)
    )
    versions = list(await db.scalars(select(SkillVersion).where(SkillVersion.skill_id == skill_id).order_by(SkillVersion.version.desc())))
    if item.owner_id != actor.id:
        versions = [version for version in versions if version.version == item.current_version]
    draft = await db.scalar(select(SkillDraft).where(SkillDraft.skill_id == skill_id)) if item.owner_id == actor.id else None
    current = next((version for version in versions if version.version == item.current_version), None)
    return {
        "skill": skill_output(item, current),
        "draft": draft_output(draft) if draft else None,
        "versions": [
            {
                "version": version.version,
                "content_hash": version.content_hash,
                "manifest": version.manifest,
                "create_time": version.create_time.isoformat() if version.create_time else None,
            }
            for version in versions
        ],
        "readonly": item.owner_id != actor.id,
    }


async def start_draft(skill_id: int, body: SkillDraftStartIn, actor: Admin, db: AsyncSession):
    """普通打开复用草稿；显式恢复历史必须携带当前草稿修订号。"""
    item = await require_owned_skill(db, skill_id, actor.id)
    draft = await db.scalar(select(SkillDraft).where(SkillDraft.skill_id == skill_id))
    if draft is not None and body.from_version is None:
        return draft_output(draft)
    if draft is not None and draft.revision != body.expected_revision:
        raise CustomException(status_code=409, custom_code=10005, detail="恢复版本前须确认当前草稿修订号")
    async with resource_transaction(db, actor.id):
        files = await version_entries(db, item, body.from_version or item.current_version)
        if draft is None:
            draft = SkillDraft(
                skill_id=skill_id,
                revision=1,
                base_version=item.current_version,
                files=files,
                settings={
                    "category": item.category,
                    "visibility": item.visibility,
                    "enabled": item.enabled,
                },
            )
            db.add(draft)
        else:
            await replace_draft(db, draft, files, body.expected_revision)
            draft.base_version = item.current_version
    await db.refresh(draft)
    return draft_output(draft)


async def save_draft(skill_id: int, body: SkillDraftUpdateIn, actor: Admin, db: AsyncSession):
    """只修改工作区，以修订号保护整批编辑，不改变已发布版本。"""
    item, draft = await require_skill_draft(db, skill_id, actor.id, body.expected_revision)
    async with resource_transaction(db, actor.id) as saved:
        files = dict(draft.files)
        for path in body.delete_paths:
            files.pop(package_path(path), None)
        for old, new in body.renames.items():
            old, new = package_path(old), package_path(new)
            if old == "SKILL.md" or old not in files or (new != old and new in files):
                raise ValueError("重命名目标已存在、源不存在或试图移动核心文件")
            if PurePosixPath(old).suffix.lower() != PurePosixPath(new).suffix.lower():
                raise ValueError("重命名须保留文件扩展名，修改文件类型请重新上传")
            files[new] = dict(files.pop(old))
            files[new]["kind"] = file_kind(new)
        for path, text in body.files.items():
            path = package_path(path)
            data = text.encode()
            if files.get(path, {}).get("sha256") != hashlib.sha256(data).hexdigest():
                files[path] = await store_resource(db, actor.id, path, data, saved)
        settings = {
            **draft.settings,
            **body.model_dump(exclude_unset=True, include={"category", "visibility", "enabled"}),
        }
        if settings.get("visibility") is None or settings.get("enabled") is None:
            raise ValueError("可见性和启用设置不能为空")
        await replace_draft(db, draft, files, body.expected_revision, settings)
    await db.refresh(draft)
    return draft_output(draft)


async def upload_files(skill_id: int, expected_revision: int, paths: str, files: list[UploadFile], actor: Admin, db: AsyncSession):
    """先限制实际文件读取，再一次性替换草稿并保留失败前的完整内容。"""
    item, draft = await require_skill_draft(db, skill_id, actor.id, expected_revision)
    try:
        async with resource_transaction(db, actor.id) as saved:
            names = json.loads(paths) or [file.filename for file in files]
            if not isinstance(names, list) or len(names) != len(files) or not 1 <= len(files) <= 128:
                raise ValueError("文件与逻辑路径必须一一对应，最多 128 个")
            if any(not isinstance(name, str) for name in names) or len(set(names)) != len(names):
                raise ValueError("本次上传包含重复路径")
            entries = dict(draft.files)
            for path, file in zip(names, files):
                path = package_path(path)
                entries[path] = await store_resource(db, actor.id, path, await file.read(MAX_RESOURCE_BYTES + 1), saved)
            await replace_draft(db, draft, entries, expected_revision)
    finally:
        for file in files:
            await file.close()
    await db.refresh(draft)
    return draft_output(draft)


async def replace_package(skill_id: int, expected_revision: int, file: UploadFile, actor: Admin, db: AsyncSession):
    """先校验单根 ZIP 再替换草稿，已发布内容不受影响。"""
    item, draft = await require_skill_draft(db, skill_id, actor.id, expected_revision)
    try:
        async with resource_transaction(db, actor.id) as saved:
            resources = unpack_package(await file.read(MAX_PACKAGE_BYTES + 1))
            entries = {path: await store_resource(db, actor.id, path, data, saved) for path, data in resources.items()}
            await replace_draft(db, draft, entries, expected_revision)
    finally:
        await file.close()
    await db.refresh(draft)
    return draft_output(draft)


async def read_package_file(skill_id: int, path: str, version: int | None, actor: Admin, db: AsyncSession):
    """授权逻辑路径后读取固定正文，不暴露本地目录或对象存储键。"""
    try:
        path = package_path(path)
        if version is None:
            item, draft = await require_skill_draft(db, skill_id, actor.id)
            entries = draft.files
        else:
            owner = await db.scalar(select(Skill.owner_id).where(Skill.id == skill_id))
            item = await require_owned_skill(db, skill_id, actor.id) if owner == actor.id else (await selected_skills(db, [skill_id], actor.id))[0]
            if item.owner_id != actor.id and version != item.current_version:
                raise CustomException(status_code=404, custom_code=10002, detail="版本不存在")
            fixed = await db.scalar(select(SkillVersion).where(SkillVersion.skill_id == skill_id, SkillVersion.version == version))
            if fixed is None:
                raise CustomException(status_code=404, custom_code=10002, detail="版本不存在")
            entries = {entry["path"]: entry for entry in fixed.manifest if entry.get("package_file")}
        if path not in entries:
            raise CustomException(status_code=404, custom_code=10002, detail="文件不存在")
        entry = entries[path]
        raw = await read_resource(db, item.owner_id, entry)
    except ValueError as exc:
        raise CustomException(status_code=400, custom_code=10006, detail=str(exc)) from None
    return raw, path, entry.get("is_text"), entry["media_type"]


async def check_draft(skill_id: int, body: SkillDraftRevisionIn, actor: Admin, db: AsyncSession):
    """校验结构、资源引用、模板及脚本验证状态，不修改已发布内容。"""
    item, draft = await require_skill_draft(db, skill_id, actor.id, body.expected_revision)
    try:
        report = await validate_draft(db, item, draft)
    except ValueError as exc:
        raise CustomException(status_code=400, custom_code=10006, detail=str(exc)) from None
    return report


async def _script_binding(db: AsyncSession, item: Skill, draft: SkillDraft, path: str) -> tuple[SkillScript, UserToolVersion]:
    """为精确包摘要创建内部 Tool，复用既有依赖准备队列和试运行状态。"""
    texts = await draft_texts(db, item, draft.files)
    config = execution_config(texts)
    if path not in config["scripts"]:
        raise ValueError("脚本未在 y-point.yaml 中登记")
    fields = script_fields(path, config["scripts"][path], texts)
    digest = package_digest(draft.files)
    binding = await db.scalar(select(SkillScript).where(SkillScript.skill_id == item.id, SkillScript.package_hash == digest, SkillScript.path == path))
    if binding:
        version = await db.scalar(select(UserToolVersion).where(UserToolVersion.tool_id == binding.tool_id, UserToolVersion.version == binding.tool_version))
        if version.retired_at is None:
            return binding, version
        replacement = await renew_retired_script(db, binding, version)
        await db.commit()
        return binding, replacement
    binding, version = await create_script_binding(db, item, digest, path, fields)
    await db.commit()
    return binding, version


async def prepare_script(skill_id: int, body: SkillScriptTestIn, actor: Admin, db: AsyncSession):
    """把包内脚本接入已有 worker 依赖准备队列，不执行用户代码。"""
    item, draft = await require_skill_draft(db, skill_id, actor.id, body.expected_revision)
    try:
        binding, version = await _script_binding(db, item, draft, body.path)
        if version.environment_state == ToolEnvironmentState.FAILED:
            for key, value in initial_environment_fields(version.requirements).items():
                setattr(version, key, value)
            await db.commit()
    except IntegrityError:
        await db.rollback()
        raise CustomException(status_code=409, custom_code=10005, detail="脚本准备状态已变化，请刷新后重试") from None
    except (ValueError, yaml.YAMLError) as exc:
        raise CustomException(status_code=400, custom_code=10006, detail=str(exc)) from None
    return {
        "path": binding.path,
        "environment": environment_output(version),
        "verified": version.verified,
    }


async def queue_script_test(skill_id: int, body: SkillScriptTestIn, actor: Admin, db: AsyncSession):
    """把草稿修订、完整包摘要和固定脚本提交给 Worker。"""
    item, draft = await require_skill_draft(db, skill_id, actor.id, body.expected_revision)
    try:
        binding, version = await _script_binding(db, item, draft, body.path)
        data = await submit_script_test(
            db, actor.id, version, body.arguments, draft_revision=body.expected_revision,
            package_hash=binding.package_hash, path=body.path,
        )
    except IntegrityError:
        await db.rollback()
        raise CustomException(status_code=409, custom_code=10005, detail="脚本准备状态已变化，请刷新后重试") from None
    except (ValueError, yaml.YAMLError) as exc:
        raise CustomException(status_code=400, custom_code=10006, detail=str(exc)) from None
    return data


async def preview_file(skill_id: int, path: str, version: int | None, actor: Admin, db: AsyncSession):
    """复用同一文件授权和完整性检查，以隔离内容预览呈现模板和参考文档。"""
    raw, path, is_text, original_type = await read_package_file(skill_id, path, version, actor, db)
    media_type = "text/plain" if is_text else original_type
    if media_type not in PREVIEW_MEDIA_TYPES:
        raise CustomException(status_code=415, custom_code=10006, detail="该资源暂不支持内容预览，请下载原件查看")
    try:
        preview = await asyncio.to_thread(build_artifact_preview, "skill-resource", PurePosixPath(path).name, media_type, raw)
    except Exception:
        raise CustomException(status_code=422, custom_code=10006, detail="资源无法预览，请下载原件查看") from None
    return preview.model_dump(mode="json")
