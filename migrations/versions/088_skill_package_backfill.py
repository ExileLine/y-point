# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 16:01:10
# @Author  : yangyuexiong
# @File    : 088_skill_package_backfill.py

"""为旧 Skill 发布版本补齐文件包资源，并保留回退所需的原始数据。"""

import json
from pathlib import PurePosixPath

import sqlalchemy as sa
import yaml
from alembic import op
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.models.artifacts.artifact import Artifact
from app.core.enums import SkillFileKind
from app.models.base import shanghai_now
from app.models.skills.skill import Skill, SkillVersion
from app.models.skills.skill_package import SkillDraft, SkillVersionFile
from app.models.skills.skill_template import SkillTemplate
from app.services.skills.skill_packages import CONFIG_PATH, check_entries, cleanup_resources, package_digest, package_path, read_resource, store_resource

revision = "088"
down_revision = "087"
branch_labels = None
depends_on = None


async def _materialize(db: AsyncSession, owner_id: int, version: SkillVersion, saved: list) -> tuple[dict, dict, list, dict]:
    """固定正文和模板文件，保留旧配置文本及模板记录的回退键。"""
    texts = dict(version.files)
    legacy_config = texts.pop(CONFIG_PATH, None)
    if legacy_config is not None:
        index = 1
        occupied = {path.casefold() for path in texts}
        while f"legacy-y-point-{index}.yaml" in occupied:
            index += 1
        texts[f"legacy-y-point-{index}.yaml"] = legacy_config
    check_entries({path: {"bytes": len(content.encode())} for path, content in texts.items()})
    files = {
        path: await store_resource(db, owner_id, path, content.encode(), saved, legacy_text=True)
        for path, content in texts.items()
    }
    templates, template_keys, schema_paths = [], {}, {}
    rows = (await db.execute(
        sa.select(SkillTemplate, Artifact)
        .outerjoin(Artifact, Artifact.id == SkillTemplate.artifact_id)
        .where(SkillTemplate.skill_id == version.skill_id, SkillTemplate.skill_version == version.version),
    )).all()
    for template, artifact in rows:
        if artifact is None:
            raise ValueError("历史模板的私有文件记录缺失")
        path = package_path(f"assets/templates/{artifact.filename}")
        schema_path = package_path(f"assets/schemas/{PurePosixPath(path).stem}.schema.json")
        if {path.casefold(), schema_path.casefold()} & {name.casefold() for name in files}:
            raise ValueError("历史模板路径与文本冲突，请为冲突文件更名后迁移")
        entry = {
            "artifact_id": artifact.id,
            "sha256": artifact.sha256,
            "bytes": artifact.byte_size,
            "media_type": artifact.media_type,
            "is_text": False,
            "kind": SkillFileKind.TEMPLATE,
        }
        await read_resource(db, owner_id, entry)
        files[path] = entry
        texts[schema_path] = json.dumps(template.fields_schema, ensure_ascii=False, indent=2)
        files[schema_path] = await store_resource(db, owner_id, schema_path, texts[schema_path].encode(), saved)
        schema_paths[path] = schema_path
        new_key = path.casefold()
        template_keys[new_key] = template.template_key
        template.template_key = new_key
        templates.append(
            {
                "path": path,
                "filename": PurePosixPath(path).name,
                "bytes": entry["bytes"],
                "sha256": entry["sha256"],
                "report_template": True,
                "template_key": new_key,
                "artifact_id": artifact.id,
                "fields_schema": template.fields_schema,
            },
        )
    if schema_paths:
        texts[CONFIG_PATH] = yaml.safe_dump({"templates": schema_paths, "scripts": {}, "required_tools": []}, allow_unicode=True)
        files[CONFIG_PATH] = await store_resource(db, owner_id, CONFIG_PATH, texts[CONFIG_PATH].encode(), saved)
    check_entries(files)
    return files, texts, templates, template_keys


async def _backfill(connection: AsyncConnection) -> None:
    """一次性固定旧版的文件资源，保留 Agent 和 Run 引用的版本号。"""
    saved = []
    try:
        async with AsyncSession(bind=connection, expire_on_commit=False) as db:
            last_id = 0
            while True:
                rows = (await db.execute(
                    sa.select(SkillVersion, Skill.owner_id)
                    .join(Skill, Skill.id == SkillVersion.skill_id)
                    .where(SkillVersion.id > last_id)
                    .order_by(SkillVersion.id)
                    .limit(100),
                )).all()
                if not rows:
                    break
                for version, owner_id in rows:
                    last_id = version.id
                    if any(entry.get("package_file") for entry in version.manifest):
                        continue
                    start = len(saved)
                    try:
                        files, texts, templates, template_keys = await _materialize(db, owner_id, version, saved)
                    except ValueError as exc:
                        raise ValueError(f"Skill {version.skill_id} v{version.version} 迁移失败：{exc}") from exc
                    version.legacy_package = {
                        "manifest": version.manifest,
                        "files": version.files,
                        "content_hash": version.content_hash,
                        "created_artifacts": [item.id for item, _ in saved[start:]],
                        "template_keys": template_keys,
                    }
                    version.manifest = [dict(entry, path=path, package_file=True) for path, entry in sorted(files.items())] + templates
                    version.files = texts
                    version.content_hash = package_digest(files)
                    db.add_all([item for item, _ in saved[start:]])
                    db.add_all(
                        [
                            SkillVersionFile(
                                skill_id=version.skill_id,
                                skill_version=version.version,
                                path=path,
                                artifact_id=entry["artifact_id"],
                                sha256=entry["sha256"],
                            )
                            for path, entry in files.items()
                        ],
                    )
                await db.flush()
    except BaseException:
        await cleanup_resources(saved)
        raise


async def _restore(connection: AsyncConnection) -> None:
    """恢复旧版正文和清单，已被后续草稿或发布版引用的资源继续保留。"""
    async with AsyncSession(bind=connection) as db:
        versions = list(await db.scalars(sa.select(SkillVersion).where(SkillVersion.legacy_package.is_not(None))))
        draft_resources = {
            entry["artifact_id"]
            for draft in await db.scalars(sa.select(SkillDraft.files))
            for entry in draft.values()
        }
        generated = set()
        for version in versions:
            old = version.legacy_package
            version.manifest = old["manifest"]
            version.files = old["files"]
            version.content_hash = old["content_hash"]
            generated.update(old["created_artifacts"])
            for new_key, old_key in old.get("template_keys", {}).items():
                await db.execute(
                    sa.update(SkillTemplate)
                    .where(
                        SkillTemplate.skill_id == version.skill_id,
                        SkillTemplate.skill_version == version.version,
                        SkillTemplate.template_key == new_key,
                    )
                    .values(template_key=old_key),
                )
            await db.execute(
                sa.delete(SkillVersionFile).where(
                    SkillVersionFile.skill_id == version.skill_id,
                    SkillVersionFile.skill_version == version.version,
                ),
            )
        for artifact_id in generated - draft_resources:
            retained = await db.scalar(sa.select(SkillVersionFile.id).where(SkillVersionFile.artifact_id == artifact_id).limit(1))
            if retained is None:
                artifact = await db.get(Artifact, artifact_id)
                if artifact is not None:
                    artifact.expires_at = shanghai_now(naive=True)
        await db.flush()


def _begin_sqlite_write() -> None:
    """在 SQLite 中先打开写事务，使列变更与数据变更一并回滚。"""
    if op.get_bind().dialect.name == "sqlite":
        op.execute("UPDATE yp_skill_version SET version = version WHERE 1 = 0")


def upgrade() -> None:
    """在线创建回退快照，并将历史版本转为文件包。"""
    if op.get_context().as_sql:
        raise RuntimeError("Skill 文件包迁移需要在线数据库及配置的私有文件存储")
    _begin_sqlite_write()
    op.add_column(
        "yp_skill_version",
        sa.Column("legacy_package", sa.JSON(none_as_null=True), nullable=True, comment="旧文字包迁移前的版本数据，用于回退"),
    )
    op.run_async(_backfill)


def downgrade() -> None:
    """恢复迁移前的发布数据，交由现有回收器处理无引用的副本。"""
    if op.get_context().as_sql:
        raise RuntimeError("Skill 文件包回退需要在线数据库")
    _begin_sqlite_write()
    op.run_async(_restore)
    op.drop_column("yp_skill_version", "legacy_package")
