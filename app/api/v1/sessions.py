# @Time    : 2026-12-10 16:18:00
# @Author  : yangyuexiong
# @File    : sessions.py

from urllib.parse import quote

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import api_response
from app.core.security import check_admin_existence
from app.db.session import get_db_session
from app.models.admin import Admin
from app.schemas.sessions.session import (
    MessageFeedbackIn,
    SessionCompactIn,
    SessionCreateIn,
    SessionForkIn,
    SessionRunCreateIn,
    SessionUpdateIn,
)
from app.schemas.sessions.share import SessionShareCreateIn
from app.services.runs import run_service
from app.services.sessions import session_service, share_service

router = APIRouter(prefix="/sessions", tags=["会话"])


@router.get("", summary="分页查询会话列表")
async def get_sessions(
    agent_uid: str | None = Query(default=None, description="按归属 Agent UID 筛选"),
    team_uid: str | None = Query(default=None, description="按绑定智能体团队 UID 筛选"),
    q: str | None = Query(default=None, description="按会话标题关键词搜索"),
    page: int = Query(default=1, ge=1, description="页码（从 1 开始）"),
    page_size: int = Query(default=20, ge=1, le=100, description="每页条数"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """分页返回当前登录用户的会话列表（附带归属 Agent 与绑定团队标识）。"""
    return api_response(
        data=await session_service.list_sessions(
            db,
            admin.id,
            agent_uid=agent_uid,
            team_uid=team_uid,
            q=q,
            page=page,
            page_size=page_size,
        )
    )


@router.post("", summary="创建新会话")
async def create_session(
    payload: SessionCreateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """创建绑定默认主 Agent 的新对话会话。"""
    return api_response(http_code=201, code=201, data=await session_service.create_session(db, admin.id, payload, actor=admin))


@router.get("/{session_uid}", summary="查询会话详情快照")
async def get_session(
    session_uid: str,
    message_limit: int = Query(default=50, ge=1, le=200, description="首屏返回的最近公开消息条数"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """返回会话最近消息历史、任务拆解进度、产物与待处理中断。"""
    return api_response(data=await session_service.get_session_detail(db, admin.id, session_uid, message_limit=message_limit))


@router.get("/{session_uid}/messages", summary="游标分页加载更早会话消息")
async def get_session_messages(
    session_uid: str,
    before_seq: int | None = Query(default=None, ge=1, description="加载序号严格小于该值的更早消息"),
    limit: int = Query(default=50, ge=1, le=200, description="本次加载条数"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """按 seq 游标向上懒加载历史消息，返回按 seq 升序排列的消息列表与下一页游标。"""
    return api_response(
        data=await session_service.list_session_messages(
            db,
            admin.id,
            session_uid,
            before_seq=before_seq,
            limit=limit,
        )
    )


@router.put("/{session_uid}", summary="更新会话信息")
async def update_session(
    session_uid: str,
    payload: SessionUpdateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """更新会话标题、状态或默认 Agent。"""
    return api_response(data=await session_service.update_session(db, admin.id, session_uid, payload, actor=admin))


@router.delete("/{session_uid}", summary="删除会话")
async def delete_session(
    session_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """逻辑删除指定会话。"""
    await session_service.delete_session(db, admin.id, session_uid)
    return api_response(code=204)


@router.post("/{session_uid}/runs", summary="解耦提交运行实例")
async def create_session_run(
    session_uid: str,
    payload: SessionRunCreateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """在指定会话下异步提交运行实例并立即返回 run_uid，前端可随后通过 SSE 订阅事件流。"""
    run_row, _ = await run_service.submit_or_resume_run(
        db,
        user_id=admin.id,
        session_uid=session_uid,
        user_message=payload.message,
        agent_uid=payload.agent_uid,
        team_uid=payload.team_uid,
        thinking_mode=payload.thinking_mode.value,
        idempotency_key=payload.idempotency_key,
        trigger_type=payload.trigger_type.value,
        resumed_from_run_uid=payload.resumed_from_run_uid,
        actor=admin,
    )
    return api_response(
        http_code=201,
        code=201,
        data={
            "run_uid": run_row.run_uid,
            "session_uid": run_row.session_uid,
            "state": run_row.state,
        },
    )


@router.put("/{session_uid}/messages/{message_uid}/feedback", summary="提交或清除助手回复反馈")
async def update_message_feedback(
    session_uid: str,
    message_uid: str,
    payload: MessageFeedbackIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """保存用户对某轮助手回复的点赞/点踩与原因说明。"""
    data = await session_service.update_message_feedback(db, admin.id, session_uid, message_uid, payload)
    return api_response(data=data, message="反馈已保存")


@router.post("/{session_uid}/compact", summary="手动压缩会话上下文")
async def compact_session(
    session_uid: str,
    payload: SessionCompactIn | None = None,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """将当前会话较早轮次提炼为结构化压缩摘要，保留最近完整轮次以降低 Token 消耗。"""
    keep = payload.keep_recent_turns if payload else 2
    data = await session_service.compact_session(db, admin.id, session_uid, keep_recent_turns=keep)
    return api_response(data=data, message="上下文压缩完成" if data.get("compacted") else str(data.get("reason") or "暂无需压缩"))


@router.delete("/{session_uid}/compact", summary="清除会话上下文压缩")
async def clear_session_compaction(
    session_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """清除已生成的上下文压缩摘要与锚点，恢复向模型发送完整历史消息。"""
    await session_service.clear_compaction(db, admin.id, session_uid)
    return api_response(message="已恢复完整上下文")


@router.post("/{session_uid}/fork", summary="从指定消息节点分叉新会话")
async def fork_session(
    session_uid: str,
    payload: SessionForkIn | None = None,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """无损复制截至目标消息节点的历史消息至新分支会话（支持编辑重发与平行探索）。"""
    data = await session_service.fork_session(
        db,
        admin.id,
        session_uid,
        payload or SessionForkIn(),
        actor=admin,
    )
    return api_response(http_code=201, code=201, data=data, message="已创建分支会话")


@router.get("/{session_uid}/export", summary="导出整段会话为 Markdown 文件")
async def export_session_markdown(
    session_uid: str,
    include_reasoning: bool = Query(default=True, description="是否包含助手思考过程"),
    include_tools: bool = Query(default=False, description="是否附带工具调用摘要清单"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """将整段会话全部公开消息、可选思考/工具摘要与产物汇总导出为 Markdown 文件。"""
    filename, md_text = await session_service.export_session_markdown(
        db,
        admin.id,
        session_uid,
        include_reasoning=include_reasoning,
        include_tools=include_tools,
    )
    return Response(
        content=md_text.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
            "Cache-Control": "no-store",
        },
    )


@router.get("/{session_uid}/artifacts/archive", summary="打包下载当前会话全部产物 (.zip)")
async def download_session_artifacts_archive(
    session_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """将当前会话下全部未删除产物打包为 ZIP 压缩包下载。"""
    filename, zip_bytes = await session_service.export_session_artifacts_zip(db, admin.id, session_uid)
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
            "Cache-Control": "no-store",
        },
    )


@router.get("/{session_uid}/shares", summary="查询会话只读分享链接列表")
async def get_session_shares(
    session_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """返回该会话已生成的全部只读分享链接及访问统计。"""
    return api_response(data=await share_service.list_session_shares(db, session_uid, admin))


@router.post("/{session_uid}/shares", summary="创建会话只读分享链接")
async def create_session_share(
    session_uid: str,
    payload: SessionShareCreateIn | None = None,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """为当前会话创建免登录只读分享链接（支持有效期、快照锁定与思考/工具脱敏开关）。"""
    data = await share_service.create_session_share(db, session_uid, payload or SessionShareCreateIn(), admin)
    return api_response(http_code=201, code=201, data=data, message="只读分享链接已生成")


@router.delete("/{session_uid}/shares/{share_uid}", summary="撤销会话只读分享链接")
async def revoke_session_share(
    session_uid: str,
    share_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """立即撤销指定分享链接，外部访问将返回 404。"""
    data = await share_service.revoke_session_share(db, session_uid, share_uid, admin)
    return api_response(data=data, message="分享链接已撤销")
