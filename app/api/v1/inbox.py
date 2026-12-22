# @Time    : 2026-12-22 21:45:00
# @Author  : yangyuexiong
# @File    : inbox.py

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import api_response
from app.core.security import check_admin_existence
from app.db.session import get_db_session
from app.models.admin import Admin
from app.schemas.inbox.inbox import InboxBatchStateIn, InboxReadAllIn, InboxResolveInterruptIn
from app.services.inbox import inbox_service

router = APIRouter(prefix="/inbox", tags=["批阅收件箱"])


@router.get("/summary", summary="获取收件箱待办与未读角标统计")
async def get_inbox_summary(
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """返回当前用户的待批拍板数、未读自动化早报数、未读异常告警数与导航角标总数。"""
    return api_response(data=await inbox_service.get_inbox_summary(db, admin.id))


@router.get("/items", summary="分页查询收件箱事项列表")
async def list_inbox_items(
    tab: str = Query(
        default="all",
        description="分类筛选：all / pending_action / automation_delivery / run_alert / archived",
    ),
    unread_only: bool = Query(default=False, description="是否仅查看未读项"),
    q: str | None = Query(default=None, description="按标题、摘要、会话或任务名搜索"),
    page: int = Query(default=1, ge=1, description="页码（从 1 开始）"),
    page_size: int = Query(default=20, ge=1, le=100, description="每页条数"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """聚合返回跨会话待批拍板（审批/提问/SOP阶段确认）、自动化早报交付、异常告警及归档记录。"""
    return api_response(
        data=await inbox_service.list_inbox_items(
            db,
            admin.id,
            tab=tab,
            unread_only=unread_only,
            q=q,
            page=page,
            page_size=page_size,
        )
    )


@router.post("/interrupts/{interrupt_uid}/resolve", summary="在收件箱中原地批复挂起中断并唤醒后台执行")
async def resolve_inbox_interrupt(
    interrupt_uid: str,
    payload: InboxResolveInterruptIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """批准/拒绝高危工具、提交 ask_user 答案或确认 SOP 阶段后，立即在后台恢复对应的 Agent Run。"""
    return api_response(
        data=await inbox_service.resolve_inbox_interrupt(
            db,
            user_id=admin.id,
            actor=admin,
            interrupt_uid=interrupt_uid,
            payload=payload.payload,
            status=payload.status,
        )
    )


@router.post("/items/state", summary="批量更新收件箱早报/告警的已读或归档状态")
async def update_inbox_items_state(
    payload: InboxBatchStateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """支持单条或批量标记已读、未读、归档或取消归档。"""
    return api_response(
        data=await inbox_service.update_inbox_items_state(
            db,
            user_id=admin.id,
            item_keys=payload.item_keys,
            is_read=payload.is_read,
            is_archived=payload.is_archived,
        )
    )


@router.post("/read-all", summary="一键全部标为已读（可选同步归档）")
async def mark_all_inbox_read(
    payload: InboxReadAllIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """一键将当前未读的早报与异常告警标记为已读。"""
    return api_response(
        data=await inbox_service.mark_all_inbox_read(
            db,
            user_id=admin.id,
            category=payload.category,
            archive=payload.archive,
        )
    )
