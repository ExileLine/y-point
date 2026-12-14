# @Time    : 2026-12-10 16:18:00
# @Author  : yangyuexiong
# @File    : runs.py

from urllib.parse import quote

from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import Response, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.enums import ArtifactStorageType
from app.core.response import api_response
from app.core.security import check_admin_existence
from app.db.session import get_db_session
from app.models.admin import Admin
from app.runtime.harness.artifact_toolset import resolve_artifact_file_path
from app.runtime.events.event_bus import run_event_bus
from app.schemas.sessions.session import RunContextSupplementIn
from app.services.artifacts.artifact_service import get_artifact_for_user
from app.services.runs import observability_service, run_service
from app.services.runs.artifact_preview_service import build_artifact_preview

router = APIRouter(tags=["运行与产物"])


@router.get("/runs", summary="分页查询历史运行列表")
async def list_runs(
    state: str | None = Query(default=None, description="按运行状态筛选"),
    session_uid: str | None = Query(default=None, description="按所属会话 UID 筛选"),
    q: str | None = Query(default=None, description="按 Run UID、Agent 名称或摘要搜索"),
    page: int = Query(default=1, ge=1, description="页码（从 1 开始）"),
    page_size: int = Query(default=20, ge=1, le=100, description="每页条数"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """分页查询当前用户的顶层运行实例列表。"""
    return api_response(
        data=await run_service.list_runs(
            db,
            admin.id,
            state=state,
            session_uid=session_uid,
            q=q,
            page=page,
            page_size=page_size,
        )
    )


@router.get("/runs/analytics", summary="查询运行成本、延迟与反馈质量分析")
async def get_runs_analytics(
    days: int = Query(default=7, ge=1, le=90, description="统计时间窗口天数"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """聚合最近 N 天的运行成功率、Token 用量、P95 延迟、工具健康度、差评复盘与 OTel 状态。"""
    return api_response(data=await observability_service.get_runs_analytics(db, admin.id, days=days))


@router.get("/runs/{run_uid}/tree", summary="查询主/子 Run 树详情")
async def get_run_tree(
    run_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """返回指定 Run 所属的完整父子 Run 树、任务拆解、工具调用审计与产物列表。"""
    return api_response(data=await run_service.get_run_tree(db, admin.id, run_uid))


@router.post("/runs/{run_uid}/cancel", summary="取消运行")
async def cancel_run(
    run_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """级联取消指定根 Run 及其全部活跃子 Run。"""
    return api_response(data=await run_service.cancel_run(db, admin.id, run_uid))


@router.post("/runs/{run_uid}/context", summary="运行中动态补充上下文")
async def append_run_context(
    run_uid: str,
    payload: RunContextSupplementIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """向正在执行或等待审批的 Run 热注入补充上下文；若 Run 已结束则返回 run_already_finished 供前端无感转新轮次。"""
    return api_response(
        data=await run_service.append_run_context(
            db,
            user_id=admin.id,
            run_uid=run_uid,
            message=payload.message,
            attachment_uids=payload.attachment_uids,
            mode=payload.mode,
        )
    )


@router.delete("/runs/{run_uid}/context/{message_uid}", summary="撤回尚未注入的补充上下文")
async def cancel_run_context(
    run_uid: str,
    message_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """撤回尚未被模型消费的补充消息（支持运行中原生 dequeue 与审批等待期撤回）。"""
    return api_response(
        data=await run_service.cancel_run_context(
            db,
            user_id=admin.id,
            run_uid=run_uid,
            message_uid=message_uid,
        )
    )


@router.get("/runs/{run_uid}/events", summary="SSE 订阅与 Last-Event-ID 断线恢复")
async def stream_run_events(
    run_uid: str,
    after_seq: int = Query(default=0, ge=0, description="回放起始事件序号游标"),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """凭 Last-Event-ID 或 after_seq 回放历史 AG-UI 事件并无缝切入实时 SSE 流。"""
    tree = await run_service.get_run_tree(db, admin.id, run_uid)
    root_run_uid = tree["root_run_uid"]
    await db.close()
    cursor = after_seq
    if last_event_id and last_event_id.isdigit():
        cursor = max(cursor, int(last_event_id))

    return StreamingResponse(
        run_event_bus.stream_events(root_run_uid=root_run_uid, after_seq=cursor),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "X-Run-Uid": root_run_uid,
        },
    )


@router.get("/artifacts/{artifact_uid}/preview", summary="在线预览产物结构化内容")
async def preview_artifact(
    artifact_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """校验归属权限后返回产物在线预览数据（支持 docx/pdf/pptx/html/xlsx/csv/image/md/code）。"""
    art = await get_artifact_for_user(db, admin.id, artifact_uid)
    return api_response(data=build_artifact_preview(art))


@router.get("/artifacts/{artifact_uid}/download", summary="授权查看或下载产物")
async def download_artifact(
    artifact_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """校验归属权限后返回产物原始内容（Content-Disposition 兼容中文文件名）。"""
    art = await get_artifact_for_user(db, admin.id, artifact_uid)
    clean_name = (art.name or "").replace("\r", "").replace("\n", "").replace('"', "").strip() or f"{art.artifact_uid}.txt"
    ascii_fallback = clean_name.encode("ascii", "ignore").decode("ascii").strip()
    if not ascii_fallback or ascii_fallback.startswith("."):
        ext = ascii_fallback if ascii_fallback.startswith(".") else ".txt"
        ascii_fallback = f"{art.artifact_uid}{ext}"
    encoded_name = quote(clean_name, safe="")

    if art.storage_type == ArtifactStorageType.LOCAL_FS and art.storage_uri:
        disk_path = resolve_artifact_file_path(art.storage_uri)
        if not disk_path:
            raise CustomException(status_code=404, detail="产物文件不存在或已被清理", custom_code=10002)
        return Response(
            content=disk_path.read_bytes(),
            media_type=art.mime_type or "application/octet-stream",
            headers={
                "Content-Disposition": f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded_name}",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "sandbox; default-src 'none'",
            },
        )

    content = art.content_text or ""
    media_type = art.mime_type or "text/plain; charset=utf-8"
    base_mime = media_type.split(";", 1)[0].strip().lower()
    lower_name = clean_name.lower()
    is_active = base_mime in {
        "text/html",
        "application/xhtml+xml",
        "image/svg+xml",
        "application/xml",
        "text/xml",
        "text/javascript",
        "application/javascript",
    } or lower_name.endswith((".html", ".htm", ".svg", ".xml", ".xhtml", ".js", ".mjs"))
    disposition = "attachment" if is_active else "inline"
    return Response(
        content=content.encode("utf-8"),
        media_type=media_type,
        headers={
            "Content-Disposition": f"{disposition}; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded_name}",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'",
        },
    )
