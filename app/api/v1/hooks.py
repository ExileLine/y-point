# @Time    : 2026-12-18 15:58:00
# @Author  : yangyuexiong
# @File    : hooks.py

"""免登录 Inbound Webhook 外部事件触发路由（支持 64 KB 限流、HMAC-SHA256 验签与异步执行）。"""

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.response import api_response
from app.db.session import get_db_session
from app.services.automations import automation_service

router = APIRouter(prefix="/hooks", tags=["外部事件触发"])

_MAX_INBOUND_BODY_BYTES = 64 * 1024


async def _read_bounded_body(request: Request, max_bytes: int = _MAX_INBOUND_BODY_BYTES) -> bytes:
    """流式读取请求体并强制限制最大字节数，防止超大恶意请求撑爆内存。"""
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise CustomException(
                status_code=413,
                detail=f"Webhook 请求体超过最大限制（{max_bytes // 1024} KB）",
                custom_code=413,
            )
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("/tasks/{hook_token}", summary="外部事件 Webhook 触发自动化 Agent / 团队任务")
async def invoke_inbound_webhook_task(
    hook_token: str,
    request: Request,
    wait: bool = Query(default=False, description="是否等待任务执行完成后同步返回（默认后台异步执行并返回 202）"),
    db: AsyncSession = Depends(get_db_session),
):
    """接收外部系统（GitHub / CI / 监控告警 / 业务回调）事件，校验令牌、HMAC 签名与限流后触发对应自动化任务。"""
    raw_body = await _read_bounded_body(request, _MAX_INBOUND_BODY_BYTES)
    signature = (
        request.headers.get("x-ypoint-signature")
        or request.headers.get("x-hub-signature-256")
        or None
    )
    event_type = (
        request.headers.get("x-github-event")
        or request.headers.get("x-event-type")
        or "webhook"
    )
    content_type = request.headers.get("content-type") or ""

    data = await automation_service.trigger_inbound_webhook_task(
        db,
        hook_token=hook_token,
        raw_body=raw_body,
        content_type=content_type,
        event_type=event_type,
        signature_header=signature,
        wait=wait,
    )
    status = 200 if wait else 202
    return api_response(http_code=status, code=status, data=data, message="事件已接收并触发执行" if not wait else "事件任务执行完成")
