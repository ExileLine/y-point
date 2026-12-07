# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 13:06:27
# @Author  : yangyuexiong
# @File    : memories.py

"""当前账号的个人记忆管理接口。"""

from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import api_response
from app.core.security import get_current_admin
from app.db.session import get_db_session
from app.models.identity.admin import Admin
from app.schemas.memory.personal_memory import MemoryConflictReview, MemoryCorrection, MemoryExport, MemoryFields, MemoryPreferencesUpdate
from app.services.memory import personal_memory

router = APIRouter(prefix="/memories", tags=["个人记忆"])


def _reply(data, status: int = 200):
    """返回禁止缓存的本人记忆响应。"""
    response = api_response(http_code=status, code=status, data=data.model_dump(mode="json"), datetime_format=False, is_pop=False)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@router.get("/settings", summary="读取个人记忆开关")
async def read_settings(actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """读取本人开关及最近清除边界。"""
    return _reply(await personal_memory.settings_for_owner(db, actor.id))


@router.put("/settings", summary="保存两项个人记忆开关")
async def update_settings(payload: MemoryPreferencesUpdate, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """核对集合版本并持久化两项设置。"""
    settings = await personal_memory.save_settings(db, actor.id, payload)
    await db.commit()
    return _reply(settings)


@router.get("", summary="分页查询本人的个人记忆")
async def list_memories(
    page: int = Query(1, ge=1, le=100000, description="页码", examples=[1]),
    page_size: int = Query(20, ge=1, le=100, description="每页条数", examples=[20]),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """返回本人当前版本的个人记忆。"""
    return _reply(await personal_memory.list_memories(db, actor.id, page, page_size))


@router.post("", summary="手动创建个人记忆", status_code=201)
async def create_memory(payload: MemoryFields, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """从登录身份确定所有者并保存手录内容。"""
    item = await personal_memory.create_memory(db, actor.id, payload)
    await db.commit()
    response = _reply(item, 201)
    response.headers["Location"] = f"/api/v1/memories/{item.id}"
    return response


@router.delete("", summary="彻底清除本人的全部记忆")
async def clear_memories(
    expected_revision: int = Query(ge=0, description="确认时看到的个人记忆集合版本", examples=[1]),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """清除当前记忆和旧版，保留最新清除边界。"""
    settings = await personal_memory.clear_memories(db, actor.id, expected_revision)
    await db.commit()
    return _reply(settings)


@router.get("/export", summary="下载本人的当前个人记忆", response_model=MemoryExport)
async def export_memories(response: Response, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)) -> MemoryExport:
    """下载仅当前登录账号可读取的有效记忆 JSON。"""
    response.headers["Content-Disposition"] = 'attachment; filename="personal-memories.json"'
    response.headers["Cache-Control"] = "private, no-store"
    return await personal_memory.export_memories(db, actor.id)


@router.get("/{memory_id}", summary="查看本人记忆")
async def read_memory(memory_id: UUID, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """读取记忆正文、来源和当前范围状态。"""
    return _reply(await personal_memory.read_memory(db, actor.id, str(memory_id)))


@router.put("/{memory_id}", summary="更正个人记忆")
async def correct_memory(
    memory_id: UUID,
    payload: MemoryCorrection,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """保存手动更正的版本并保留旧内容，解除当前记录的来源会话和到期时间。"""
    item = await personal_memory.correct_memory(db, actor.id, str(memory_id), payload)
    await db.commit()
    return _reply(item)


@router.put("/{memory_id}/conflict", summary="处理待确认的个人记忆建议")
async def review_conflict(
    memory_id: UUID,
    payload: MemoryConflictReview,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """仅所有者可采用建议或保留当前记忆，并校验所见候选与版本。"""
    item = await personal_memory.review_memory_conflict(db, actor.id, str(memory_id), payload)
    await db.commit()
    return _reply(item)


@router.delete("/{memory_id}", summary="删除单条个人记忆")
async def delete_memory(
    memory_id: UUID,
    expected_version: int = Query(ge=1, description="确认时看到的记忆版本", examples=[1]),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """删除本条记忆和全部更正历史。"""
    settings = await personal_memory.delete_memory(db, actor.id, str(memory_id), expected_version)
    await db.commit()
    return _reply(settings)


@router.get("/{memory_id}/versions", summary="分页查看记忆的更正历史")
async def list_versions(
    memory_id: UUID,
    page: int = Query(1, ge=1, le=100000, description="历史版本页码", examples=[1]),
    page_size: int = Query(20, ge=1, le=100, description="每页版本数", examples=[20]),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """仅返回本人的历史版本。"""
    return _reply(await personal_memory.list_versions(db, actor.id, str(memory_id), page, page_size))
