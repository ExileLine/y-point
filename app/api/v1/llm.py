# @Time    : 2026-12-10 16:18:00
# @Author  : yangyuexiong
# @File    : llm.py

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import api_response
from app.core.security import check_admin_existence
from app.db.session import get_db_session
from app.models.admin import Admin
from app.schemas.llm.llm import (
    ModelApplyAgentsIn,
    ModelConfigCreateIn,
    ModelConfigUpdateIn,
    ModelProviderCreateIn,
    ModelProviderUpdateIn,
    ProviderBatchImportIn,
)
from app.services.llm import llm_service

router = APIRouter(prefix="/llm", tags=["模型与供应商"])


@router.get("/providers", summary="分页查询模型供应商列表")
async def get_providers(
    q: str | None = Query(default=None, description="按名称、编码或地址搜索"),
    page: int = Query(default=1, ge=1, description="页码（从 1 开始）"),
    page_size: int = Query(default=20, ge=1, le=100, description="每页条数"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """分页返回未删除的模型供应商配置（密钥已脱敏）。"""
    return api_response(data=await llm_service.list_providers(db, q=q, page=page, page_size=page_size, actor=admin))


@router.post("/providers", summary="新增模型供应商")
async def create_provider(
    payload: ModelProviderCreateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """创建模型供应商并加密保存 API Key。"""
    return api_response(http_code=201, code=201, data=await llm_service.create_provider(db, payload, admin.id, actor=admin))


@router.put("/providers/{provider_uid}", summary="更新模型供应商")
async def update_provider(
    provider_uid: str,
    payload: ModelProviderUpdateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """更新模型供应商配置；留空 API Key 时保留原密文。"""
    return api_response(data=await llm_service.update_provider(db, provider_uid, payload, actor=admin))


@router.delete("/providers/{provider_uid}", summary="删除模型供应商")
async def delete_provider(
    provider_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """逻辑删除指定模型供应商。"""
    await llm_service.delete_provider(db, provider_uid, actor=admin)
    return api_response(code=204)


@router.post("/providers/{provider_uid}/test", summary="测试模型供应商连通性")
async def test_provider(
    provider_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """探测模型供应商上游端点是否可正常访问。"""
    return api_response(data=await llm_service.test_provider_connection(db, provider_uid, actor=admin))


@router.get("/providers/{provider_uid}/discover-models", summary="发现供应商可用模型")
async def discover_provider_models(
    provider_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """调用供应商上游模型目录接口，自动发现可添加的模型列表。"""
    return api_response(data=await llm_service.discover_provider_models(db, provider_uid, actor=admin))


@router.post("/providers/{provider_uid}/batch-import-models", summary="批量导入供应商模型并按需设为默认与应用到 Agent")
async def batch_import_provider_models(
    provider_uid: str,
    payload: ProviderBatchImportIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """一次性批量导入多个模型，并可选自动设为默认模型及同步替换演示 Agent 模型。"""
    return api_response(
        http_code=201,
        code=201,
        data=await llm_service.batch_import_provider_models(db, provider_uid, payload, actor=admin),
    )


@router.get("/models", summary="分页查询模型目录列表")
async def get_models(
    provider_uid: str | None = Query(default=None, description="按供应商 UID 筛选"),
    q: str | None = Query(default=None, description="按展示名称或模型编码搜索"),
    page: int = Query(default=1, ge=1, description="页码（从 1 开始）"),
    page_size: int = Query(default=20, ge=1, le=100, description="每页条数"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """分页返回未删除的模型目录配置。"""
    return api_response(data=await llm_service.list_models(db, provider_uid, q=q, page=page, page_size=page_size, actor=admin))


@router.post("/models", summary="新增模型目录配置")
async def create_model(
    payload: ModelConfigCreateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """新增模型目录项与能力元数据。"""
    return api_response(http_code=201, code=201, data=await llm_service.create_model(db, payload, actor=admin))


@router.put("/models/{model_uid}", summary="更新模型目录配置")
async def update_model(
    model_uid: str,
    payload: ModelConfigUpdateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """更新指定模型目录配置。"""
    return api_response(data=await llm_service.update_model(db, model_uid, payload, actor=admin))


@router.delete("/models/{model_uid}", summary="删除模型目录配置")
async def delete_model(
    model_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """逻辑删除指定模型目录配置。"""
    await llm_service.delete_model(db, model_uid, actor=admin)
    return api_response(code=204)


@router.post("/models/{model_uid}/apply-to-agents", summary="批量将模型应用到可管理的 Agent")
async def apply_model_to_agents(
    model_uid: str,
    payload: ModelApplyAgentsIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """将指定对话模型批量设置为可管理 Agent（含主协调与子 Agent）的默认主模型。"""
    return api_response(data=await llm_service.apply_model_to_agents(db, model_uid, payload, actor=admin))
