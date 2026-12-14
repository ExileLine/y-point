# @Time    : 2026-12-10 16:18:00
# @Author  : yangyuexiong
# @File    : resources.py

from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.permissions import assert_owner_or_admin
from app.core.response import api_response
from app.core.security import check_admin_existence
from app.db.session import get_db_session
from app.models.admin import Admin
from app.models.knowledge.knowledge_base import KnowledgeBase
from app.models.skills.skill_definition import SkillDefinition
from app.schemas.resources.resource import (
    KbRetrieveIn,
    KnowledgeBaseCreateIn,
    KnowledgeBaseUpdateIn,
    SkillCreateIn,
    SkillUpdateIn,
)
from app.services.knowledge import rag_service
from app.services.resources import resource_service, skill_package_service

router = APIRouter(tags=["技能与知识库"])


@router.get("/skills", summary="分页查询技能列表")
async def get_skills(
    q: str | None = Query(default=None, description="按名称、编码或说明搜索"),
    page: int = Query(default=1, ge=1, description="页码（从 1 开始）"),
    page_size: int = Query(default=20, ge=1, le=100, description="每页条数"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """分页返回技能注册列表（不含大体积 instructions_markdown）。"""
    return api_response(data=await resource_service.list_skills(db, q=q, page=page, page_size=page_size, actor=admin))


@router.post("/skills/import/preview", summary="预解析标准技能包（.zip 或文件夹）")
async def preview_import_skill(
    file: UploadFile | None = File(default=None),
    files: list[UploadFile] | None = File(default=None),
    relative_paths: list[str] | None = Form(default=None),
    _admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """预解析上传的 .zip 或目录文件，返回 SKILL.md 元数据、文件清单与同名冲突状态（不入库）。"""
    if file is not None:
        raw = await file.read()
        entries, root_hint = skill_package_service.extract_entries_from_zip(raw, filename_hint=file.filename or "")
    elif files:
        entries, root_hint = await skill_package_service.extract_entries_from_uploads(files, relative_paths)
    else:
        raise CustomException(status_code=400, detail="请上传 .zip 技能包或选择本地技能目录", custom_code=10001)
    data = await skill_package_service.preview_skill_package(db, entries=entries, root_hint=root_hint)
    return api_response(data=data)


@router.post("/skills/import", summary="导入标准技能包（.zip 或文件夹）")
async def import_skill(
    file: UploadFile | None = File(default=None),
    files: list[UploadFile] | None = File(default=None),
    relative_paths: list[str] | None = Form(default=None),
    on_conflict: str = Form(default="fail"),
    code_override: str | None = Form(default=None),
    name_override: str | None = Form(default=None),
    allow_auto_match: bool = Form(default=True),
    scripts_require_approval: bool = Form(default=True),
    is_shared: bool = Form(default=False),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """将符合 Agent Skills 标准的 .zip 或目录文件安全落盘并注册/覆盖为平台技能。"""
    if file is not None:
        raw = await file.read()
        entries, root_hint = skill_package_service.extract_entries_from_zip(raw, filename_hint=file.filename or "")
    elif files:
        entries, root_hint = await skill_package_service.extract_entries_from_uploads(files, relative_paths)
    else:
        raise CustomException(status_code=400, detail="请上传 .zip 技能包或选择本地技能目录", custom_code=10001)
    item = await skill_package_service.import_skill_package(
        db,
        owner_id=admin.id,
        entries=entries,
        root_hint=root_hint,
        on_conflict=on_conflict,
        code_override=code_override,
        name_override=name_override,
        allow_auto_match=allow_auto_match,
        scripts_require_approval=scripts_require_approval,
        is_shared=is_shared,
        actor=admin,
    )
    return api_response(http_code=201, code=201, data=resource_service._serialize_skill(item, include_instructions=True, actor=admin))


@router.get("/skills/{skill_uid}/export", summary="按业界标准导出技能 .zip 包")
async def export_skill(
    skill_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """导出标准 Agent Skills 目录结构（SKILL.md + references + scripts + assets）的 .zip 压缩包。"""
    filename, zip_bytes = await skill_package_service.export_skill_package_zip(db, skill_uid, actor=admin)
    encoded = quote(filename)
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename=\"{filename}\"; filename*=UTF-8''{encoded}"},
    )


@router.get("/skills/{skill_uid}/files/content", summary="预览技能包内文本文件")
async def get_skill_file_content(
    skill_uid: str,
    path: str = Query(..., description="技能包内相对路径，例如 references/sla-policy.md"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """读取指定技能包内单个文件的内容（文本截断 64 KB；二进制文件返回元信息）。"""
    item = (
        await db.execute(select(SkillDefinition).where(SkillDefinition.skill_uid == skill_uid, SkillDefinition.is_deleted == 0))
    ).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="技能不存在", custom_code=10002)
    assert_owner_or_admin(admin, item.owner_id, resource_name="技能", allow_shared_none=True)
    data = skill_package_service.read_skill_package_file(item.package_uri, item.package_manifest_json, path)
    return api_response(data=data)


@router.get("/skills/{skill_uid}/files/download", summary="下载技能包内指定文件")
async def download_skill_file(
    skill_uid: str,
    path: str = Query(..., description="技能包内相对路径，例如 assets/templates/management.docx"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """下载指定技能包内的原始文件（支持二进制模板如 .docx / .xlsx）。"""
    item = (
        await db.execute(select(SkillDefinition).where(SkillDefinition.skill_uid == skill_uid, SkillDefinition.is_deleted == 0))
    ).scalars().first()
    if not item:
        raise CustomException(status_code=404, detail="技能不存在", custom_code=10002)
    assert_owner_or_admin(admin, item.owner_id, resource_name="技能", allow_shared_none=True)
    filename, mime_type, content = skill_package_service.read_skill_package_file_bytes(item.package_uri, path)
    encoded = quote(filename)
    return Response(
        content=content,
        media_type=mime_type,
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded}",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'",
        },
    )


@router.get("/skills/{skill_uid}", summary="查询技能详情")
async def get_skill_detail(
    skill_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """返回指定技能完整详情（包含完整 instructions_markdown）。"""
    return api_response(data=await resource_service.get_skill_detail(db, skill_uid, actor=admin))


@router.post("/skills", summary="注册技能")
async def create_skill(
    payload: SkillCreateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """注册新技能定义。"""
    return api_response(http_code=201, code=201, data=await resource_service.create_skill(db, payload, admin.id, actor=admin))


@router.put("/skills/{skill_uid}", summary="更新技能")
async def update_skill(
    skill_uid: str,
    payload: SkillUpdateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """更新指定技能定义。"""
    return api_response(data=await resource_service.update_skill(db, skill_uid, payload, actor=admin))


@router.delete("/skills/{skill_uid}", summary="删除技能")
async def delete_skill(
    skill_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """逻辑删除指定技能。"""
    await resource_service.delete_skill(db, skill_uid, actor=admin)
    return api_response(code=204)


@router.get("/knowledge-bases", summary="分页查询知识库列表")
async def get_knowledge_bases(
    q: str | None = Query(default=None, description="按名称、编码或说明搜索"),
    page: int = Query(default=1, ge=1, description="页码（从 1 开始）"),
    page_size: int = Query(default=20, ge=1, le=100, description="每页条数"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """分页返回知识库注册列表。"""
    return api_response(data=await resource_service.list_knowledge_bases(db, q=q, page=page, page_size=page_size, actor=admin))


@router.post("/knowledge-bases", summary="注册知识库")
async def create_knowledge_base(
    payload: KnowledgeBaseCreateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """注册新知识库。"""
    return api_response(http_code=201, code=201, data=await resource_service.create_knowledge_base(db, payload, admin.id, actor=admin))


@router.put("/knowledge-bases/{kb_uid}", summary="更新知识库")
async def update_knowledge_base(
    kb_uid: str,
    payload: KnowledgeBaseUpdateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """更新知识库注册信息。"""
    return api_response(data=await resource_service.update_knowledge_base(db, kb_uid, payload, actor=admin))


@router.delete("/knowledge-bases/{kb_uid}", summary="删除知识库")
async def delete_knowledge_base(
    kb_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """逻辑删除指定知识库。"""
    await resource_service.delete_knowledge_base(db, kb_uid, actor=admin)
    return api_response(code=204)


@router.get("/knowledge-bases/{kb_uid}/documents", summary="分页查询知识库文档列表")
async def list_kb_documents(
    kb_uid: str,
    q: str | None = Query(default=None, description="按文件名关键词搜索"),
    page: int = Query(default=1, ge=1, description="页码（从 1 开始）"),
    page_size: int = Query(default=20, ge=1, le=100, description="每页条数"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """分页返回指定知识库下已入库的文档列表。"""
    return api_response(data=await rag_service.list_kb_documents(db, kb_uid, q=q, page=page, page_size=page_size, actor=admin))


@router.post("/knowledge-bases/{kb_uid}/documents", summary="上传知识库文档并自动切片索引")
async def upload_kb_document(
    kb_uid: str,
    file: UploadFile = File(..., description="文档文件（TXT/MD/HTML/CSV/TSV/DOCX/PPTX/XLSX/PDF）"),
    chunk_size: int = Form(default=650, ge=120, le=4000, description="切片目标字符数"),
    chunk_overlap: int = Form(default=100, ge=0, le=1000, description="切片重叠字符数"),
    enable_ocr: bool = Form(default=False, description="扫描件 PDF 是否自动调用视觉模型 OCR"),
    ocr_max_pages: int = Form(default=10, ge=1, le=20, description="扫描件单次最多 OCR 页数"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """解析文档、按段落滑窗切片并按知识库 Embedding 配置向量化入库。"""
    data = await rag_service.upload_kb_document(
        db,
        kb_uid=kb_uid,
        owner_id=admin.id,
        file=file,
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        enable_ocr=enable_ocr,
        ocr_max_pages=ocr_max_pages,
        actor=admin,
    )
    return api_response(http_code=201, code=201, data=data, message="文档已解析入库")


@router.get("/knowledge-bases/{kb_uid}/documents/{doc_uid}/chunks", summary="分页查看文档切片明细")
async def list_kb_document_chunks(
    kb_uid: str,
    doc_uid: str,
    page: int = Query(default=1, ge=1, description="页码（从 1 开始）"),
    page_size: int = Query(default=50, ge=1, le=200, description="每页条数"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """分页返回指定文档的切片文本与向量状态。"""
    return api_response(data=await rag_service.list_document_chunks(db, kb_uid, doc_uid, page=page, page_size=page_size, actor=admin))


@router.delete("/knowledge-bases/{kb_uid}/documents/{doc_uid}", summary="删除知识库文档")
async def delete_kb_document(
    kb_uid: str,
    doc_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """逻辑删除指定文档及其所有切片并更新知识库计数。"""
    await rag_service.delete_kb_document(db, kb_uid, doc_uid, actor=admin)
    return api_response(code=204)


@router.post("/knowledge-bases/{kb_uid}/reindex", summary="重建知识库向量索引")
async def reindex_knowledge_base(
    kb_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """使用知识库当前绑定的 Embedding 模型重新向量化全部切片。"""
    return api_response(data=await rag_service.reindex_knowledge_base(db, kb_uid, actor=admin))


@router.post("/knowledge-bases/{kb_uid}/retrieve", summary="知识库在线召回测试")
async def retrieve_knowledge_base(
    kb_uid: str,
    payload: KbRetrieveIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """执行混合（向量 + BM25）或关键词检索并返回带分数的命中切片。"""
    kb = (
        await db.execute(select(KnowledgeBase).where(KnowledgeBase.kb_uid == kb_uid, KnowledgeBase.is_deleted == 0))
    ).scalars().first()
    if not kb:
        raise CustomException(status_code=404, detail="知识库不存在", custom_code=10002)
    assert_owner_or_admin(admin, kb.owner_id, resource_name="知识库", allow_shared_none=True)
    data = await rag_service.retrieve_from_knowledge_bases(
        db,
        kb_uids=[kb_uid],
        query=payload.query,
        top_k=payload.top_k,
        score_threshold=payload.score_threshold,
        retrieval_mode=payload.retrieval_mode.value if payload.retrieval_mode else None,
    )
    return api_response(data=data)
