# @Time    : 2026-12-23 14:44:00
# @Author  : yangyuexiong
# @File    : apps.py

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import api_response
from app.core.security import check_admin_existence
from app.db.session import get_db_session
from app.models.admin import Admin
from app.runtime.events.event_bus import run_event_bus
from app.schemas.apps.published_app import PublishedAppCreateIn, PublishedAppRunIn, PublishedAppUpdateIn
from app.services.apps import published_app_service

router = APIRouter(prefix="/apps", tags=["业务轻应用"])


@router.get("", summary="分页查询可用及我发布的业务轻应用列表")
async def list_published_apps(
    category: str | None = Query(default=None, description="按业务分类筛选"),
    target_type: str | None = Query(default=None, description="按封装类型筛选（agent / team / skill）"),
    mine_only: bool = Query(default=False, description="是否仅查看我发布的轻应用"),
    include_disabled: bool = Query(default=False, description="管理者是否包含已停用应用"),
    q: str | None = Query(default=None, description="按名称、短码或简介搜索"),
    page: int = Query(default=1, ge=1, description="页码"),
    page_size: int = Query(default=24, ge=1, le=100, description="每页条数"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """分页返回当前用户可访问的业务轻应用卡片列表。"""
    return api_response(
        data=await published_app_service.list_published_apps(
            db,
            actor=admin,
            category=category,
            target_type=target_type,
            mine_only=mine_only,
            include_disabled=include_disabled,
            q=q,
            page=page,
            page_size=page_size,
        )
    )


@router.post("", summary="发布新的业务轻应用")
async def create_published_app(
    payload: PublishedAppCreateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """将 Agent / Skill / 智能体团队封装发布为零门槛结构化表单轻应用。"""
    return api_response(
        data=await published_app_service.create_published_app(db, payload=payload, actor=admin),
        message="轻应用已发布",
    )


@router.get("/skill-schema-hint/{skill_uid}", summary="从技能包 y-point.yaml 自动推导轻应用表单草稿")
async def get_skill_schema_hint(
    skill_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """读取技能包定义并生成推荐表单字段、文件上传白名单及指令模板草稿。"""
    return api_response(
        data=await published_app_service.extract_skill_schema_hint(db, skill_uid=skill_uid, actor=admin)
    )


@router.get("/{app_ref}", summary="按短码或 UID 获取业务轻应用详情")
async def get_published_app(
    app_ref: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """返回指定轻应用的表单 Schema、上传约束与基础信息（非管理者隐藏底层 Prompt 模板）。"""
    return api_response(
        data=await published_app_service.get_published_app_detail(db, app_ref=app_ref, actor=admin)
    )


@router.put("/{app_ref}", summary="更新业务轻应用配置")
async def update_published_app(
    app_ref: str,
    payload: PublishedAppUpdateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """更新轻应用名称、可见性、封装目标、表单 Schema 及指令模板（仅发布者或管理员可操作）。"""
    return api_response(
        data=await published_app_service.update_published_app(db, app_ref=app_ref, payload=payload, actor=admin),
        message="轻应用配置已保存",
    )


@router.delete("/{app_ref}", summary="删除业务轻应用")
async def delete_published_app(
    app_ref: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """逻辑删除轻应用并释放原访问短码（仅发布者或管理员可操作）。"""
    return api_response(
        data=await published_app_service.delete_published_app(db, app_ref=app_ref, actor=admin),
        message="轻应用已删除",
    )


@router.get("/{app_ref}/my-runs", summary="查询当前用户在指定轻应用下的历史运行与产物")
async def list_my_published_app_runs(
    app_ref: str,
    limit: int = Query(default=20, ge=1, le=50, description="最多返回条数"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """仅返回当前登录用户本人的历史运行记录与可下载产物（严格跨用户隔离）。"""
    return api_response(
        data=await published_app_service.list_my_app_runs(db, app_ref=app_ref, caller=admin, limit=limit)
    )


@router.post("/{app_ref}/runs", summary="执行业务轻应用或恢复交互确认（AG-UI SSE 流）")
async def run_published_app(
    app_ref: str,
    payload: PublishedAppRunIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """校验表单入参与文件白名单，创建用户隔离会话并以标准 AG-UI SSE 流实时推送执行进度与产物。"""
    run_row, start_after_seq = await published_app_service.prepare_published_app_run(
        db,
        app_ref=app_ref,
        payload=payload,
        caller=admin,
    )
    resolved_session_uid = run_row.session_uid
    resolved_root_run_uid = run_row.root_run_uid
    await db.close()

    return StreamingResponse(
        run_event_bus.stream_events(root_run_uid=resolved_root_run_uid, after_seq=start_after_seq),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "X-Session-Uid": resolved_session_uid,
            "X-Run-Uid": resolved_root_run_uid,
        },
    )
