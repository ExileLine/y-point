# @Time    : 2026-12-14 22:45:00
# @Author  : yangyuexiong
# @File    : prompt_templates.py

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import api_response
from app.core.security import check_admin_existence
from app.db.session import get_db_session
from app.models.admin import Admin
from app.schemas.prompts.prompt_template import PromptTemplateCreateIn, PromptTemplateUpdateIn
from app.services.prompts import prompt_template_service

router = APIRouter(prefix="/prompt-templates", tags=["快捷 Prompt 模板"])


@router.get("", summary="查询可见的快捷斜杠 Prompt 模板列表")
async def get_prompt_templates(
    q: str | None = Query(default=None, description="按命令词、标题、说明或正文搜索"),
    category: str | None = Query(default=None, description="按分类筛选"),
    include_disabled: bool = Query(default=False, description="是否包含已停用模板（管理弹窗使用）"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """返回当前用户可见的团队共享及个人私有快捷 Prompt 模板。"""
    data = await prompt_template_service.list_prompt_templates(
        db,
        q=q,
        category=category,
        include_disabled=include_disabled,
        actor=admin,
    )
    return api_response(data=data)


@router.post("", summary="创建快捷 Prompt 模板")
async def create_prompt_template(
    payload: PromptTemplateCreateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """创建个人私有模板，或由平台管理员创建全员共享模板。"""
    data = await prompt_template_service.create_prompt_template(db, payload, admin)
    return api_response(http_code=201, code=201, data=data)


@router.put("/{template_uid}", summary="更新快捷 Prompt 模板")
async def update_prompt_template(
    template_uid: str,
    payload: PromptTemplateUpdateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """更新指定快捷 Prompt 模板配置。"""
    data = await prompt_template_service.update_prompt_template(db, template_uid, payload, admin)
    return api_response(data=data)


@router.delete("/{template_uid}", summary="删除快捷 Prompt 模板")
async def delete_prompt_template(
    template_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """逻辑删除指定快捷 Prompt 模板。"""
    await prompt_template_service.delete_prompt_template(db, template_uid, admin)
    return api_response(code=204)


@router.post("/{template_uid}/use", summary="记录模板选用次数")
async def use_prompt_template(
    template_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """原子递增指定快捷模板的使用次数，用于高频排序。"""
    data = await prompt_template_service.track_prompt_template_usage(db, template_uid, admin)
    return api_response(data=data)
