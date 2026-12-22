# @Time    : 2026-12-10 16:05:00
# @Author  : yangyuexiong
# @File    : resource_service.py

import asyncio
from typing import Any

import shortuuid
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.permissions import (
    assert_owner_or_admin,
    can_manage_resource,
    is_platform_admin,
    require_platform_admin,
    resolve_resource_owner_id,
)
from app.db.pagination import DEFAULT_PAGE, DEFAULT_PAGE_SIZE, build_page_result, paginate_scalars
from app.models.admin import Admin
from app.models.base import build_deleted_code
from app.models.knowledge.kb_chunk import KbChunk
from app.models.knowledge.kb_document import KbDocument
from app.models.knowledge.knowledge_base import KnowledgeBase
from app.models.skills.skill_definition import SkillDefinition
from app.schemas.resources.resource import (
    KnowledgeBaseCreateIn,
    KnowledgeBaseUpdateIn,
    SkillCreateIn,
    SkillUpdateIn,
)
from app.services.agents.agent_service import assert_can_use_model
from app.services.knowledge.pgvector_store import clear_chunk_vectors_pgvector
from app.services.resources.skill_package_service import summarize_package_manifest, sync_skill_md_to_package_disk
from app.services.system.storage_gc_service import cleanup_skill_package_storage


def _serialize_skill(item: SkillDefinition, *, include_instructions: bool = True, actor: Admin | None = None) -> dict[str, Any]:
    """序列化技能记录；列表态可裁剪 instructions_markdown 与完整清单大字段。"""
    manifest = list(item.package_manifest_json or [])
    summary = summarize_package_manifest(manifest)
    data: dict[str, Any] = {
        "skill_uid": item.skill_uid,
        "code": item.code,
        "name": item.name,
        "description": item.description,
        "version": item.version,
        "state": item.state,
        "allow_auto_match": bool(item.allow_auto_match),
        "scripts_require_approval": bool(item.scripts_require_approval),
        "is_enabled": item.is_enabled,
        "has_instructions": bool(item.instructions_markdown),
        "package_uri": item.package_uri,
        "has_package": bool(item.package_uri and manifest),
        "package_summary": summary,
        "tags_json": item.tags_json or [],
        "is_shared": item.owner_id is None,
        "can_manage": can_manage_resource(actor, item.owner_id),
    }
    if include_instructions:
        data["instructions_markdown"] = item.instructions_markdown
        data["package_manifest_json"] = manifest
    return data


def _serialize_kb(
    item: KnowledgeBase,
    *,
    actor: Admin | None = None,
    needs_reindex: bool = False,
) -> dict:
    """序列化知识库记录。"""
    return {
        "kb_uid": item.kb_uid,
        "code": item.code,
        "name": item.name,
        "description": item.description,
        "state": item.state,
        "allow_auto_match": bool(item.allow_auto_match),
        "is_enabled": item.is_enabled,
        "embedding_model_uid": item.embedding_model_uid,
        "default_retrieval_mode": item.default_retrieval_mode,
        "document_count": item.document_count,
        "needs_reindex": bool(needs_reindex),
        "is_shared": item.owner_id is None,
        "can_manage": can_manage_resource(actor, item.owner_id),
    }


async def _compute_kb_needs_reindex_set(db: AsyncSession, kb_rows: list[KnowledgeBase]) -> set[str]:
    """检测哪些知识库在切换或新绑定 Embedding 模型后存在未重建向量的历史文档。"""
    candidate_kbs = {kb.kb_uid: kb.embedding_model_uid for kb in kb_rows if kb.embedding_model_uid and (kb.document_count or 0) > 0}
    if not candidate_kbs:
        return set()
    rows = (
        await db.execute(
            select(KbDocument.kb_uid, KbDocument.embedding_model_uid)
            .where(
                KbDocument.kb_uid.in_(list(candidate_kbs.keys())),
                KbDocument.is_deleted == 0,
            )
            .distinct()
        )
    ).all()
    needs: set[str] = set()
    for kb_uid_val, doc_emb_uid in rows:
        kb_u = str(kb_uid_val)
        expected = candidate_kbs.get(kb_u)
        if expected and doc_emb_uid != expected:
            needs.add(kb_u)
    return needs


async def list_skills(
    db: AsyncSession,
    *,
    q: str | None = None,
    page: int = DEFAULT_PAGE,
    page_size: int = DEFAULT_PAGE_SIZE,
    actor: Admin | None = None,
) -> dict[str, Any]:
    """分页查询未删除技能列表（列表态裁剪 instructions_markdown）。"""
    stmt = select(SkillDefinition).where(SkillDefinition.is_deleted == 0)
    if actor is not None and not is_platform_admin(actor):
        stmt = stmt.where(or_(SkillDefinition.owner_id == actor.id, SkillDefinition.owner_id.is_(None)))
    keyword = (q or "").strip()
    if keyword:
        pat = f"%{keyword}%"
        stmt = stmt.where(
            or_(
                SkillDefinition.name.ilike(pat),
                SkillDefinition.code.ilike(pat),
                SkillDefinition.description.ilike(pat),
            )
        )
    stmt = stmt.order_by(SkillDefinition.create_time.desc(), SkillDefinition.id.desc())
    rows, total, safe_page, safe_size = await paginate_scalars(db, stmt, page=page, page_size=page_size)
    return build_page_result(
        [_serialize_skill(r, include_instructions=False, actor=actor) for r in rows],
        total=total,
        page=safe_page,
        page_size=safe_size,
    )


async def get_skill_detail(db: AsyncSession, skill_uid: str, *, actor: Admin | None = None) -> dict[str, Any]:
    """查询单个技能完整详情（包含完整 instructions_markdown）。"""
    item = (await db.execute(select(SkillDefinition).where(SkillDefinition.skill_uid == skill_uid, SkillDefinition.is_deleted == 0))).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="技能不存在", custom_code=10002)
    assert_owner_or_admin(actor, item.owner_id, resource_name="技能", allow_shared_none=True)
    return _serialize_skill(item, include_instructions=True, actor=actor)


async def create_skill(db: AsyncSession, payload: SkillCreateIn, owner_id: int, *, actor: Admin | None = None) -> dict:
    """注册新技能（仅平台管理员可设为团队共享）。"""
    resolved_owner_id = resolve_resource_owner_id(actor, owner_id, payload.is_shared)
    dup = (await db.execute(select(SkillDefinition).where(SkillDefinition.code == payload.code, SkillDefinition.is_deleted == 0))).scalars().first()
    if dup:
        raise CustomException(status_code=400, detail=f"技能编码 {payload.code} 已存在", custom_code=10003)

    item = SkillDefinition(
        skill_uid=f"skl_{shortuuid.uuid()[:16]}",
        code=payload.code.strip(),
        name=payload.name.strip(),
        description=payload.description,
        version=payload.version,
        state=payload.state.value,
        allow_auto_match=payload.allow_auto_match,
        scripts_require_approval=payload.scripts_require_approval,
        is_enabled=payload.is_enabled,
        instructions_markdown=payload.instructions_markdown,
        tags_json=payload.tags_json,
        owner_id=resolved_owner_id,
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return _serialize_skill(item, actor=actor)


async def update_skill(db: AsyncSession, skill_uid: str, payload: SkillUpdateIn, *, actor: Admin | None = None) -> dict:
    """更新技能定义。"""
    item = (await db.execute(select(SkillDefinition).where(SkillDefinition.skill_uid == skill_uid, SkillDefinition.is_deleted == 0))).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="技能不存在", custom_code=10002)
    assert_owner_or_admin(actor, item.owner_id, resource_name="技能")

    data = payload.model_dump(exclude_unset=True)
    is_shared = data.pop("is_shared", None)
    if is_shared is True:
        require_platform_admin(actor, action_desc="设置技能为团队共享")
        item.owner_id = None
    elif is_shared is False and item.owner_id is None:
        require_platform_admin(actor, action_desc="取消技能团队共享")
        if actor is not None:
            item.owner_id = actor.id

    for key, value in data.items():
        setattr(item, key, value.value if hasattr(value, "value") else value)

    if item.package_uri:
        sync_skill_md_to_package_disk(item)

    await db.commit()
    await db.refresh(item)
    return _serialize_skill(item, actor=actor)


async def delete_skill(db: AsyncSession, skill_uid: str, *, actor: Admin | None = None) -> None:
    """逻辑删除技能并同步回收落盘技能包目录。"""
    item = (await db.execute(select(SkillDefinition).where(SkillDefinition.skill_uid == skill_uid, SkillDefinition.is_deleted == 0))).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="技能不存在", custom_code=10002)
    assert_owner_or_admin(actor, item.owner_id, resource_name="技能")
    old_package_uri = item.package_uri
    old_skill_uid = item.skill_uid
    item.code = build_deleted_code(item.code, item.id, max_len=64)
    item.is_deleted = 1
    item.is_enabled = False
    await db.commit()
    if old_package_uri:
        await asyncio.to_thread(cleanup_skill_package_storage, old_package_uri, old_skill_uid)


async def list_knowledge_bases(
    db: AsyncSession,
    *,
    q: str | None = None,
    page: int = DEFAULT_PAGE,
    page_size: int = DEFAULT_PAGE_SIZE,
    actor: Admin | None = None,
) -> dict[str, Any]:
    """分页查询未删除知识库列表。"""
    stmt = select(KnowledgeBase).where(KnowledgeBase.is_deleted == 0)
    if actor is not None and not is_platform_admin(actor):
        stmt = stmt.where(or_(KnowledgeBase.owner_id == actor.id, KnowledgeBase.owner_id.is_(None)))
    keyword = (q or "").strip()
    if keyword:
        pat = f"%{keyword}%"
        stmt = stmt.where(
            or_(
                KnowledgeBase.name.ilike(pat),
                KnowledgeBase.code.ilike(pat),
                KnowledgeBase.description.ilike(pat),
            )
        )
    stmt = stmt.order_by(KnowledgeBase.create_time.desc(), KnowledgeBase.id.desc())
    rows, total, safe_page, safe_size = await paginate_scalars(db, stmt, page=page, page_size=page_size)
    needs_reindex_set = await _compute_kb_needs_reindex_set(db, list(rows))
    return build_page_result(
        [_serialize_kb(r, actor=actor, needs_reindex=r.kb_uid in needs_reindex_set) for r in rows],
        total=total,
        page=safe_page,
        page_size=safe_size,
    )


async def create_knowledge_base(
    db: AsyncSession,
    payload: KnowledgeBaseCreateIn,
    owner_id: int,
    *,
    actor: Admin | None = None,
) -> dict:
    """注册新知识库（仅平台管理员可设为团队共享，并校验 Embedding 模型归属权限）。"""
    resolved_owner_id = resolve_resource_owner_id(actor, owner_id, payload.is_shared)
    await assert_can_use_model(db, payload.embedding_model_uid, actor)
    dup = (await db.execute(select(KnowledgeBase).where(KnowledgeBase.code == payload.code, KnowledgeBase.is_deleted == 0))).scalars().first()
    if dup:
        raise CustomException(status_code=400, detail=f"知识库编码 {payload.code} 已存在", custom_code=10003)

    item = KnowledgeBase(
        kb_uid=f"kb_{shortuuid.uuid()[:16]}",
        code=payload.code.strip(),
        name=payload.name.strip(),
        description=payload.description,
        state=payload.state.value,
        allow_auto_match=payload.allow_auto_match,
        is_enabled=payload.is_enabled,
        embedding_model_uid=payload.embedding_model_uid,
        default_retrieval_mode=payload.default_retrieval_mode.value,
        document_count=0,
        owner_id=resolved_owner_id,
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return _serialize_kb(item, actor=actor)


async def update_knowledge_base(
    db: AsyncSession,
    kb_uid: str,
    payload: KnowledgeBaseUpdateIn,
    *,
    actor: Admin | None = None,
) -> dict:
    """更新知识库注册信息。"""
    item = (await db.execute(select(KnowledgeBase).where(KnowledgeBase.kb_uid == kb_uid, KnowledgeBase.is_deleted == 0))).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="知识库不存在", custom_code=10002)
    assert_owner_or_admin(actor, item.owner_id, resource_name="知识库")

    data = payload.model_dump(exclude_unset=True)
    is_shared = data.pop("is_shared", None)
    if is_shared is True:
        require_platform_admin(actor, action_desc="设置知识库为团队共享")
        item.owner_id = None
    elif is_shared is False and item.owner_id is None:
        require_platform_admin(actor, action_desc="取消知识库团队共享")
        if actor is not None:
            item.owner_id = actor.id
    if "embedding_model_uid" in data:
        await assert_can_use_model(db, data.get("embedding_model_uid"), actor)

    for key, value in data.items():
        setattr(item, key, value.value if hasattr(value, "value") else value)

    await db.commit()
    await db.refresh(item)
    needs_reindex_set = await _compute_kb_needs_reindex_set(db, [item])
    return _serialize_kb(item, actor=actor, needs_reindex=item.kb_uid in needs_reindex_set)


async def delete_knowledge_base(db: AsyncSession, kb_uid: str, *, actor: Admin | None = None) -> None:
    """逻辑删除知识库，级联清理其全部文档与切片向量。"""
    item = (await db.execute(select(KnowledgeBase).where(KnowledgeBase.kb_uid == kb_uid, KnowledgeBase.is_deleted == 0))).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="知识库不存在", custom_code=10002)
    assert_owner_or_admin(actor, item.owner_id, resource_name="知识库")
    item.code = build_deleted_code(item.code, item.id, max_len=64)
    item.is_deleted = 1
    item.is_enabled = False
    item.document_count = 0
    await db.execute(
        update(KbDocument)
        .where(KbDocument.kb_uid == kb_uid, KbDocument.is_deleted == 0)
        .values(is_deleted=1)
    )
    await db.execute(
        update(KbChunk)
        .where(KbChunk.kb_uid == kb_uid, KbChunk.is_deleted == 0)
        .values(is_deleted=1, embedding_json=None, embedding_dim=0)
    )
    await clear_chunk_vectors_pgvector(db, kb_uid=kb_uid)
    await db.commit()
