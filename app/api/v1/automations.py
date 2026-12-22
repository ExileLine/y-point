# @Time    : 2026-12-15 10:15:00
# @Author  : yangyuexiong
# @File    : automations.py

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import api_response
from app.core.security import check_admin_existence
from app.db.session import get_db_session
from app.models.admin import Admin
from app.schemas.automations.automation import ScheduledTaskCreateIn, ScheduledTaskUpdateIn, WebhookTestIn
from app.services.automations import automation_service

router = APIRouter(prefix="/automations", tags=["定时自动化任务"])


@router.get("/status", summary="查询定时调度器状态")
async def get_automation_status(
    _admin: Admin = Depends(check_admin_existence),
):
    """返回后端 APScheduler 调度器启用状态与当前已挂载任务数。"""
    return api_response(data=await automation_service.get_automation_scheduler_status_async())


@router.get("", summary="查询定时自动化 Agent 任务列表")
async def get_scheduled_tasks(
    q: str | None = Query(default=None, description="按名称、说明或指令关键词搜索"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """返回当前用户可见的定时自动化 Agent 任务列表（遵循多租户 RBAC 隔离）。"""
    return api_response(data=await automation_service.list_scheduled_tasks(db, actor=admin, q=q))


@router.post("", summary="创建定时自动化 Agent 任务")
async def create_scheduled_task(
    payload: ScheduledTaskCreateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """创建新的定时自动化 Agent 任务并自动同步至运行中的调度器。"""
    return api_response(
        http_code=201,
        code=201,
        data=await automation_service.create_scheduled_task(db, payload, admin),
    )


@router.put("/{task_uid}", summary="更新定时自动化 Agent 任务")
async def update_scheduled_task(
    task_uid: str,
    payload: ScheduledTaskUpdateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """更新定时任务调度规则、Agent 指令或群机器人 Webhook 推送配置。"""
    return api_response(data=await automation_service.update_scheduled_task(db, task_uid, payload, admin))


@router.delete("/{task_uid}", summary="删除定时自动化 Agent 任务")
async def delete_scheduled_task(
    task_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """逻辑删除定时任务并立即从调度器注销。"""
    await automation_service.delete_scheduled_task(db, task_uid, admin)
    return api_response(code=204)


@router.post("/{task_uid}/trigger", summary="立即试跑一次定时自动化任务")
async def trigger_scheduled_task(
    task_uid: str,
    wait: bool = Query(default=False, description="是否等待本次任务执行与推送完成后返回"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """手动立即触发一次指定定时任务（用于调试验证 Agent 输出与 Webhook 推送）。"""
    return api_response(data=await automation_service.trigger_scheduled_task(db, task_uid, admin, wait=wait))


@router.post("/{task_uid}/test-webhook", summary="测试群机器人 Webhook 推送")
async def test_scheduled_task_webhook(
    task_uid: str,
    payload: WebhookTestIn | None = None,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """向任务已配置或临时传入的群机器人地址发送一条测试通知卡片。"""
    return api_response(
        data=await automation_service.test_scheduled_task_webhook(db, task_uid, payload or WebhookTestIn(), admin)
    )


@router.post("/{task_uid}/rotate-inbound-token", summary="重置 Inbound Webhook 触发令牌")
async def rotate_inbound_token(
    task_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """重新生成事件触发任务的专属回调令牌（旧回调地址立即失效）。"""
    return api_response(
        data=await automation_service.rotate_inbound_webhook_token(db, task_uid, admin),
        message="回调令牌已重置，旧地址已立即失效",
    )


@router.get("/{task_uid}/runs", summary="查询定时任务的最近执行记录")
async def get_scheduled_task_runs(
    task_uid: str,
    limit: int = Query(default=20, ge=1, le=100, description="返回条数上限"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """返回由该定时自动化任务触发的最近 AgentRun 执行记录。"""
    return api_response(data=await automation_service.list_scheduled_task_runs(db, task_uid, admin, limit=limit))
