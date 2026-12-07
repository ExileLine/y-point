# -*- coding: utf-8 -*-
# @Time    : 2026-11-03 11:55:04
# @Author  : yangyuexiong
# @File    : knowledge.py

"""知识库、文档、持久化索引任务、检索及引用接口。"""


from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import knowledge_pdf_settings, retrieval_settings
from app.core.response import api_response
from app.core.retrieval_settings import RetrievalSettings
from app.core.security import get_current_admin, require_admin
from app.db.session import get_db_session
from app.services.knowledge import knowledge_management
from app.models.identity.admin import Admin
from app.schemas.knowledge.knowledge import KnowledgeCreateIn, KnowledgeRevisionIn, KnowledgeSearchIn, KnowledgeShareIn, KnowledgeUpdateIn

router = APIRouter(prefix="/knowledge-bases", tags=["knowledge"])
embedding_router = APIRouter(prefix="/models", tags=["models"])
retrieval_router = APIRouter(prefix="/runs", tags=["knowledge"])


@router.post("", summary="创建私有知识库")
async def create_knowledge_base(body: KnowledgeCreateIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """校验分块和嵌入配置，创建默认私有且尚无索引的知识库。"""
    return api_response(http_code=201, code=201, datetime_format=False, data=await knowledge_management.create_knowledge_base(body, actor, db))


@router.get("", summary="列出本人和指定共享的知识库")
async def list_knowledge_bases(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """分页返回实际用户有权访问的知识库，不通过 Agent 共享推导权限。"""
    return api_response(datetime_format=False, data=await knowledge_management.list_knowledge_bases(page, page_size, actor, db))


@router.get("/jobs/{job_id}", summary="查询知识索引处理阶段")
async def get_knowledge_job(job_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """返回脱敏阶段、尝试次数及嵌入用量，不返回租约令牌。"""
    return api_response(datetime_format=False, data=await knowledge_management.get_knowledge_job(job_id, actor, db))


@router.post("/jobs/{job_id}/cancel", summary="取消知识索引任务")
async def cancel_knowledge_job(job_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """幂等请求取消任务，保留既有完整活动索引。"""
    await knowledge_management.cancel_knowledge_job(job_id, actor, db)
    return api_response(message='知识索引任务已请求取消')


@router.post("/jobs/{job_id}/retry", summary="重试失败或取消的知识索引任务")
async def retry_knowledge_job(
    job_id: int,
    expected_attempts: int = Query(ge=1),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """仅重试仍是最新期望代的任务，过期配置必须创建新代，最多三次尝试。"""
    await knowledge_management.retry_knowledge_job(job_id, expected_attempts, actor, db)
    return api_response(message='知识索引任务已重新排队')


@router.get("/{knowledge_base_id}", summary="查询知识库详情")
async def get_knowledge_base(knowledge_base_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """返回当前配置及活动代，构建中配置不覆盖可用旧代。"""
    return api_response(datetime_format=False, data=await knowledge_management.get_knowledge_base(knowledge_base_id, actor, db))


@router.put("/{knowledge_base_id}", summary="更新知识库配置并重建新索引代")
async def update_knowledge_base(
    knowledge_base_id: int,
    body: KnowledgeUpdateIn,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
    pdf_runtime: dict = Depends(knowledge_pdf_settings),
):
    """完整替换配置，模型或维度改变时必须成功构建新代后切换。"""
    result = await knowledge_management.update_knowledge_base(knowledge_base_id, body, actor, db, pdf_runtime=pdf_runtime)
    return api_response(datetime_format=False, data=result)


@router.delete("/{knowledge_base_id}", summary="删除知识库并立即阻断所有检索")
async def delete_knowledge_base(
    knowledge_base_id: int,
    expected_revision: int = Query(ge=1),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """逻辑删除先于后台文件清理，并取消任务和受影响运行。"""
    await knowledge_management.delete_knowledge_base(knowledge_base_id, expected_revision, actor, db)
    return api_response(message='知识库已删除，文件等待后台清理')


@router.post("/{knowledge_base_id}/shares", summary="向指定用户只读共享知识库")
async def share_knowledge_base(
    knowledge_base_id: int,
    body: KnowledgeShareIn,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """共享仅授予知识查询，不授予文档或配置管理权限。"""
    await knowledge_management.share_knowledge_base(knowledge_base_id, body, actor, db)
    return api_response(message='知识库已向指定用户只读共享')


@router.get("/{knowledge_base_id}/shares", summary="列出知识库指定共享用户")
async def list_knowledge_shares(knowledge_base_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """仅创建者可查看授权名单。"""
    return api_response(data=await knowledge_management.list_knowledge_shares(knowledge_base_id, actor, db))


@router.delete("/{knowledge_base_id}/shares/{user_id}", summary="撤销指定用户的知识库权限")
async def revoke_knowledge_share(
    knowledge_base_id: int,
    user_id: int,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """当前权限即时生效，旧运行快照不能绕过撤销。"""
    await knowledge_management.revoke_knowledge_share(knowledge_base_id, user_id, actor, db)
    return api_response(message='知识库共享已撤销')


@router.post("/{knowledge_base_id}/documents", summary="上传知识文档并排队建立索引")
async def upload_knowledge_document(
    knowledge_base_id: int,
    file: UploadFile = File(description="单个 TXT、Markdown、PDF、DOCX、XLSX 或 UTF-8 CSV，最大 10 MiB"),
    expected_revision: int = Form(ge=1, description="当前知识库版本"),
    processing_options: str | None = Form(default=None, max_length=4096, description="文档处理覆盖选项 JSON：策略、工作表列表、表头行数及 PDF 页面提取方式"),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
    pdf_runtime: dict = Depends(knowledge_pdf_settings),
):
    """上传接口只保存私有文件和任务，不在 HTTP 请求内调用模型或解析大文件。"""
    result = await knowledge_management.upload_knowledge_document(
        db,
        actor.id,
        knowledge_base_id,
        file,
        expected_revision,
        processing_options=processing_options,
        pdf_runtime=pdf_runtime,
    )
    return api_response(http_code=202, code=202, data=result, datetime_format=False)


@router.put("/{knowledge_base_id}/documents/{document_id}", summary="上传知识文档的新版本")
async def update_knowledge_document(
    knowledge_base_id: int,
    document_id: int,
    file: UploadFile = File(description="该文档的新版本原始文件"),
    expected_revision: int = Form(ge=1, description="当前知识库版本"),
    processing_options: str | None = Form(default=None, max_length=4096, description="文档处理覆盖选项 JSON：策略、工作表列表、表头行数及 PDF 页面提取方式"),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
    pdf_runtime: dict = Depends(knowledge_pdf_settings),
):
    """旧代在新版本完整索引成功前继续可用，Run 已固定代保持不变。"""
    result = await knowledge_management.upload_knowledge_document(
        db,
        actor.id,
        knowledge_base_id,
        file,
        expected_revision,
        document_id,
        processing_options,
        pdf_runtime=pdf_runtime,
    )
    return api_response(http_code=202, code=202, data=result, datetime_format=False)


@router.get("/{knowledge_base_id}/documents", summary="列出知识库文档及当前上传版本")
async def list_knowledge_documents(knowledge_base_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """知识库最多一百份文档，列表不返回原文或内部文件存储键。"""
    return api_response(is_pop=False, datetime_format=False, data=await knowledge_management.list_knowledge_documents(knowledge_base_id, actor, db))


@router.get("/{knowledge_base_id}/citations/{chunk_id}/page-image", summary="查看 PDF 引用对应的原始页面图片")
async def read_knowledge_pdf_page(
    knowledge_base_id: int,
    chunk_id: int,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """按片段定位不可变版本，渲染前后鉴权，不暴露存储键且不缓存图片。"""
    image = await knowledge_management.read_knowledge_pdf_page(knowledge_base_id, chunk_id, actor, db)
    return Response(
        image,
        media_type="image/png",
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{knowledge_base_id}/documents/{document_id}/processing-preview", summary="分页预览已发布文档的原文证据及加工解释")
async def preview_knowledge_document(
    knowledge_base_id: int,
    document_id: int,
    after: int = Query(default=-1, ge=-1, description="上次已读取的片段位置，首次为 -1"),
    limit: int = Query(default=20, ge=1, le=50, description="本次最多返回的证据片段数"),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """只读取活动代，原文、模型解释和表格来源分别返回，不触发解析或模型请求。"""
    result = await knowledge_management.preview_knowledge_document(knowledge_base_id, document_id, after, limit, actor, db)
    response = api_response(data=result, datetime_format=False)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.delete("/{knowledge_base_id}/documents/{document_id}", summary="删除知识文档并阻断所有旧代引用")
async def delete_knowledge_document(
    knowledge_base_id: int,
    document_id: int,
    expected_revision: int = Query(ge=1),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
    pdf_runtime: dict = Depends(knowledge_pdf_settings),
):
    """逻辑删除立即阻断旧代访问；模型无效时保留删除结果并提示修复后重建。"""
    result = await knowledge_management.delete_knowledge_document(knowledge_base_id, document_id, expected_revision, actor, db, pdf_runtime=pdf_runtime)
    return api_response(data=result)


@router.post("/{knowledge_base_id}/rebuild", summary="重建完整知识库索引代")
async def rebuild_knowledge_index(
    knowledge_base_id: int,
    body: KnowledgeRevisionIn,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
    pdf_runtime: dict = Depends(knowledge_pdf_settings),
):
    """保存当前配置和完整文档版本清单，构建失败不替换既有活动代。"""
    result = await knowledge_management.rebuild_knowledge_index(knowledge_base_id, body, actor, db, pdf_runtime=pdf_runtime)
    return api_response(http_code=202, code=202, data=result)


@router.get("/{knowledge_base_id}/jobs", summary="列出知识库最近处理任务")
async def list_knowledge_jobs(knowledge_base_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """只向创建者返回最近五十项脱敏任务状态。"""
    return api_response(is_pop=False, datetime_format=False, data=await knowledge_management.list_knowledge_jobs(knowledge_base_id, actor, db))


@router.post("/{knowledge_base_id}/search", summary="有界检索知识库并返回固定原文引用")
async def search_knowledge_base(
    knowledge_base_id: int,
    body: KnowledgeSearchIn,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
    settings: RetrievalSettings = Depends(retrieval_settings),
):
    """按当前活动代查询，混合检索失败时可显式选择只用关键词，不静默改变策略。"""
    result = await knowledge_management.search_knowledge_base(knowledge_base_id, body, actor, db, settings=settings)
    return api_response(is_pop=False, datetime_format=False, data=result)


@router.get("/{knowledge_base_id}/citations/{chunk_id}", summary="按固定引用读取授权知识片段")
async def get_knowledge_citation(
    knowledge_base_id: int,
    chunk_id: int,
    index_id: int | None = Query(default=None, gt=0, description="引用中的固定索引代，传入可识别已退役的引用"),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """每次读取重新验证当前权限和文档删除状态。"""
    return api_response(
        is_pop=False,
        datetime_format=False,
        data=await knowledge_management.get_knowledge_citation(knowledge_base_id, chunk_id, index_id, actor, db),
    )


@embedding_router.post("/{model_id}/embedding-test", summary="独立验证模型嵌入能力与实际维度")
async def test_embedding_model(
    model_id: int,
    actor: Admin = Depends(require_admin),
    db: AsyncSession = Depends(get_db_session),
    settings: RetrievalSettings = Depends(retrieval_settings),
):
    """文本能力不能替代嵌入验证，只保存实际通过的维度，不返回向量或凭据。"""
    return api_response(data=await knowledge_management.verify_embedding_model(model_id, actor, db, settings=settings))


@retrieval_router.get("/{run_id}/knowledge-retrievals", summary="查询本轮实际使用的脱敏知识引用")
async def list_run_knowledge_retrievals(
    run_id: str,
    after_id: int = Query(default=0, ge=0),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """仅运行所有者读取有界审计，不返回查询正文、向量、文档原文或凭据。"""
    return api_response(is_pop=False, datetime_format=False, data=await knowledge_management.list_run_knowledge_retrievals(run_id, after_id, actor, db))
