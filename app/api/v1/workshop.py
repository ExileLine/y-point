# @Time    : 2026-12-23 10:22:00
# @Author  : yangyuexiong
# @File    : workshop.py

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import api_response
from app.core.security import check_admin_existence
from app.db.session import get_db_session
from app.models.admin import Admin
from app.schemas.workshop.workshop import (
    WorkshopOutlineGenerateIn,
    WorkshopProjectCreateIn,
    WorkshopProjectUpdateIn,
    WorkshopSectionUpdateIn,
)
from app.services.workshop import workshop_service

router = APIRouter(prefix="/workshop", tags=["长文工坊"])


@router.get("/projects", summary="分页查询长文工坊工程列表")
async def list_workshop_projects(
    state: str | None = Query(default=None, description="按工程状态筛选"),
    doc_type: str | None = Query(default=None, description="按文档类型筛选"),
    q: str | None = Query(default=None, description="按书名或主题关键词搜索"),
    page: int = Query(default=1, ge=1, description="页码"),
    page_size: int = Query(default=20, ge=1, le=100, description="每页条数"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """分页返回当前用户的长文工坊工程列表与实时完成进度。"""
    return api_response(
        data=await workshop_service.list_projects(
            db,
            actor=admin,
            state=state,
            doc_type=doc_type,
            q=q,
            page=page,
            page_size=page_size,
        )
    )


@router.post("/projects", summary="新建长文工坊工程")
async def create_workshop_project(
    payload: WorkshopProjectCreateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """创建新的长程文档/专著工程，可选附带初始大纲或立即触发后台大纲规划与逐节撰写。"""
    return api_response(
        data=await workshop_service.create_project(db, payload=payload, actor=admin),
        message="长文工程已创建",
    )


@router.get("/projects/{project_uid}", summary="获取长文工坊工程详情与章节目录")
async def get_workshop_project(
    project_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """返回指定工程的完整元数据、全局术语表、有序章节小节与最新合稿产物信息。"""
    return api_response(
        data=await workshop_service.get_project_detail(db, project_uid=project_uid, actor=admin)
    )


@router.put("/projects/{project_uid}", summary="更新长文工坊工程配置、术语表与章节大纲")
async def update_workshop_project(
    project_uid: str,
    payload: WorkshopProjectUpdateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """更新工程基础信息、全局术语表及大纲章节编排（保留已完成小节正文）。"""
    return api_response(
        data=await workshop_service.update_project(db, project_uid=project_uid, payload=payload, actor=admin),
        message="工程配置已保存",
    )


@router.delete("/projects/{project_uid}", summary="删除长文工坊工程")
async def delete_workshop_project(
    project_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """停止活跃流水线任务并逻辑删除长文工程及其全部小节。"""
    return api_response(
        data=await workshop_service.delete_project(db, project_uid=project_uid, actor=admin),
        message="长文工程已删除",
    )


@router.post("/projects/{project_uid}/generate-outline", summary="AI 规划多章结构大纲与统一术语表")
async def generate_workshop_outline(
    project_uid: str,
    payload: WorkshopOutlineGenerateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """根据主题与目标总字数生成完整章节大纲和全局术语表，可选自动启动逐节撰写。"""
    return api_response(
        data=await workshop_service.generate_outline(db, project_uid=project_uid, payload=payload, actor=admin),
        message="大纲规划已触发",
    )


@router.post("/projects/{project_uid}/start", summary="启动或从断点续跑逐节撰写流水线")
async def start_workshop_project(
    project_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """从首个待撰写或失败小节继续在后台逐节撰写，自动跳过已完成断点。"""
    return api_response(
        data=await workshop_service.start_or_resume_project(db, project_uid=project_uid, actor=admin),
        message="长文撰写流水线已启动",
    )


@router.post("/projects/{project_uid}/pause", summary="安全暂停长文撰写流水线")
async def pause_workshop_project(
    project_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """触发安全暂停信号，保护全部已完成小节，支持后续一键断点续跑。"""
    return api_response(
        data=await workshop_service.pause_project(db, project_uid=project_uid, actor=admin),
        message="长文流水线已暂停",
    )


@router.put("/projects/{project_uid}/sections/{section_uid}", summary="编辑单个小节提纲或正文")
async def update_workshop_section(
    project_uid: str,
    section_uid: str,
    payload: WorkshopSectionUpdateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """手动编辑单个小节的标题、提纲要点、目标字数或正文 Markdown。"""
    return api_response(
        data=await workshop_service.update_section(
            db,
            project_uid=project_uid,
            section_uid=section_uid,
            payload=payload,
            actor=admin,
        ),
        message="小节已保存",
    )


@router.post("/projects/{project_uid}/sections/{section_uid}/regenerate", summary="单独重写指定小节")
async def regenerate_workshop_section(
    project_uid: str,
    section_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """结合最新全局术语表与前序滚动记忆单独重写指定小节。"""
    return api_response(
        data=await workshop_service.regenerate_section(
            db,
            project_uid=project_uid,
            section_uid=section_uid,
            actor=admin,
        ),
        message="小节已完成重写",
    )


@router.post("/projects/{project_uid}/export", summary="一键合稿导出 Markdown 与 Word (.docx) 产物")
async def export_workshop_project(
    project_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """将工程全部已完成章节合稿编译为可预览与下载的 .md 与 .docx 双格式产物并登记至收件箱。"""
    return api_response(
        data=await workshop_service.export_project_deliverables(
            db,
            project_uid=project_uid,
            actor=admin,
            mark_completed=False,
        ),
        message="合稿产物已生成",
    )
