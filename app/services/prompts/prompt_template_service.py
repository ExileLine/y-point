# @Time    : 2026-12-14 22:45:00
# @Author  : yangyuexiong
# @File    : prompt_template_service.py

from typing import Any

import shortuuid
from sqlalchemy import case, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.permissions import assert_owner_or_admin, can_manage_resource, is_platform_admin, resolve_resource_owner_id
from app.models.admin import Admin
from app.models.prompts.prompt_template import PromptTemplate
from app.schemas.prompts.prompt_template import PromptTemplateCreateIn, PromptTemplateUpdateIn


def _serialize_template(row: PromptTemplate, actor: Admin | None) -> dict[str, Any]:
    """序列化单条快捷 Prompt 模板记录，附带共享与管理权限标识。"""
    return {
        "template_uid": row.template_uid,
        "command": row.command,
        "name": row.name,
        "description": row.description or "",
        "category": row.category or "通用",
        "content": row.content or "",
        "default_subagent_uids": list(row.default_subagent_uids_json or []),
        "default_thinking_mode": row.default_thinking_mode,
        "usage_count": int(row.usage_count or 0),
        "is_enabled": bool(row.is_enabled),
        "is_shared": row.owner_id is None,
        "can_manage": can_manage_resource(actor, row.owner_id),
        "update_time": row.update_time.strftime("%Y-%m-%d %H:%M:%S") if row.update_time else None,
    }


async def _ensure_command_unique_in_scope(
    db: AsyncSession,
    *,
    command: str,
    owner_id: int | None,
    exclude_uid: str | None = None,
) -> None:
    """校验同一归属范围（共享作用域或个人作用域）内未删除模板的 command 不重复。"""
    stmt = select(PromptTemplate).where(
        PromptTemplate.command == command,
        PromptTemplate.is_deleted == 0,
    )
    if owner_id is None:
        stmt = stmt.where(PromptTemplate.owner_id.is_(None))
    else:
        stmt = stmt.where(PromptTemplate.owner_id == owner_id)
    if exclude_uid:
        stmt = stmt.where(PromptTemplate.template_uid != exclude_uid)
    existing = (await db.execute(stmt)).scalars().first()
    if existing:
        scope_label = "团队共享模板" if owner_id is None else "你的个人模板"
        raise CustomException(status_code=409, detail=f"{scope_label}中已存在 /{command} 命令", custom_code=409)


async def list_prompt_templates(
    db: AsyncSession,
    *,
    q: str | None = None,
    category: str | None = None,
    include_disabled: bool = False,
    actor: Admin | None = None,
) -> dict[str, Any]:
    """查询当前用户可见的快捷斜杠 Prompt 模板列表（高频优先，个人私有模板同频优先于共享）。"""
    stmt = select(PromptTemplate).where(PromptTemplate.is_deleted == 0)
    if actor is not None and not is_platform_admin(actor):
        stmt = stmt.where(or_(PromptTemplate.owner_id == actor.id, PromptTemplate.owner_id.is_(None)))
    if not include_disabled:
        stmt = stmt.where(PromptTemplate.is_enabled.is_(True))

    cat = (category or "").strip()
    if cat:
        stmt = stmt.where(PromptTemplate.category == cat)

    keyword = (q or "").strip()
    if keyword:
        pat = f"%{keyword}%"
        stmt = stmt.where(
            or_(
                PromptTemplate.command.ilike(pat),
                PromptTemplate.name.ilike(pat),
                PromptTemplate.description.ilike(pat),
                PromptTemplate.category.ilike(pat),
                PromptTemplate.content.ilike(pat),
            )
        )

    personal_first = case((PromptTemplate.owner_id.is_not(None), 1), else_=0)
    stmt = stmt.order_by(PromptTemplate.usage_count.desc(), personal_first.desc(), PromptTemplate.id.asc())
    rows = (await db.execute(stmt)).scalars().all()
    items = [_serialize_template(r, actor) for r in rows]
    return {"items": items, "total": len(items)}


async def create_prompt_template(
    db: AsyncSession,
    payload: PromptTemplateCreateIn,
    actor: Admin,
) -> dict[str, Any]:
    """创建个人私有或团队共享快捷 Prompt 模板。"""
    owner_id = resolve_resource_owner_id(actor, int(actor.id), payload.is_shared)
    await _ensure_command_unique_in_scope(db, command=payload.command, owner_id=owner_id)

    row = PromptTemplate(
        template_uid=f"tpl_{shortuuid.uuid()[:14]}",
        command=payload.command,
        name=payload.name,
        description=payload.description,
        category=payload.category,
        content=payload.content,
        default_subagent_uids_json=list(payload.default_subagent_uids),
        default_thinking_mode=payload.default_thinking_mode,
        usage_count=0,
        is_enabled=payload.is_enabled,
        owner_id=owner_id,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return _serialize_template(row, actor)


async def update_prompt_template(
    db: AsyncSession,
    template_uid: str,
    payload: PromptTemplateUpdateIn,
    actor: Admin,
) -> dict[str, Any]:
    """更新快捷 Prompt 模板配置（遵循多租户 RBAC 归属校验）。"""
    row = (
        await db.execute(
            select(PromptTemplate).where(PromptTemplate.template_uid == template_uid, PromptTemplate.is_deleted == 0)
        )
    ).scalars().first()
    if not row:
        raise CustomException(status_code=404, detail="快捷模板不存在", custom_code=10002)

    assert_owner_or_admin(actor, row.owner_id, resource_name="快捷模板")
    fields_set = payload.model_fields_set

    target_owner_id = row.owner_id
    if "is_shared" in fields_set and payload.is_shared is not None:
        target_owner_id = resolve_resource_owner_id(actor, int(actor.id), payload.is_shared)

    target_command = payload.command if ("command" in fields_set and payload.command is not None) else row.command
    if target_command != row.command or target_owner_id != row.owner_id:
        await _ensure_command_unique_in_scope(
            db,
            command=target_command,
            owner_id=target_owner_id,
            exclude_uid=row.template_uid,
        )

    row.command = target_command
    row.owner_id = target_owner_id
    if "name" in fields_set and payload.name is not None:
        row.name = payload.name
    if "description" in fields_set and payload.description is not None:
        row.description = payload.description
    if "category" in fields_set and payload.category is not None:
        row.category = payload.category
    if "content" in fields_set and payload.content is not None:
        row.content = payload.content
    if "default_subagent_uids" in fields_set and payload.default_subagent_uids is not None:
        row.default_subagent_uids_json = list(payload.default_subagent_uids)
    if "default_thinking_mode" in fields_set:
        row.default_thinking_mode = payload.default_thinking_mode
    if "is_enabled" in fields_set and payload.is_enabled is not None:
        row.is_enabled = payload.is_enabled

    await db.commit()
    await db.refresh(row)
    return _serialize_template(row, actor)


async def delete_prompt_template(db: AsyncSession, template_uid: str, actor: Admin) -> None:
    """逻辑删除快捷 Prompt 模板。"""
    row = (
        await db.execute(
            select(PromptTemplate).where(PromptTemplate.template_uid == template_uid, PromptTemplate.is_deleted == 0)
        )
    ).scalars().first()
    if not row:
        raise CustomException(status_code=404, detail="快捷模板不存在", custom_code=10002)

    assert_owner_or_admin(actor, row.owner_id, resource_name="快捷模板")
    row.is_deleted = 1
    await db.commit()


async def track_prompt_template_usage(db: AsyncSession, template_uid: str, actor: Admin) -> dict[str, Any]:
    """记录模板选用次数（共享模板允许所有登录用户调用）。"""
    row = (
        await db.execute(
            select(PromptTemplate).where(PromptTemplate.template_uid == template_uid, PromptTemplate.is_deleted == 0)
        )
    ).scalars().first()
    if not row:
        raise CustomException(status_code=404, detail="快捷模板不存在", custom_code=10002)

    assert_owner_or_admin(actor, row.owner_id, resource_name="快捷模板", allow_shared_none=True)
    await db.execute(
        update(PromptTemplate)
        .where(PromptTemplate.template_uid == template_uid)
        .values(usage_count=PromptTemplate.usage_count + 1)
    )
    await db.commit()
    await db.refresh(row)
    return {"template_uid": row.template_uid, "usage_count": int(row.usage_count or 0)}
