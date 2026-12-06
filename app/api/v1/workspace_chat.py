# -*- coding: utf-8 -*-
# @Time    : 2026-12-02 13:26:09
# @Author  : yangyuexiong
# @File    : workspace_chat.py

"""工作区主对话、指定成员和单任务 AG-UI 提交。"""

import asyncio
import json
import time
from contextlib import ExitStack, nullcontext
from datetime import datetime
from typing import Annotated
from uuid import UUID

from ag_ui.core import RunAgentInput
from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.ag_ui import submit_agent_input
from app.core.custom_exception import CustomException
from app.core.response import api_response
from app.core.security import get_current_admin, stream_session_active
from app.db.session import get_db_session
from app.models.admin import Admin
from app.schemas.workspace_chat import DispatchIn, ThreadCreateIn, ThreadUpdateIn, WorkspaceApprovalIn
from app.services.workspace_dispatch import dispatch_workspace_turn
from app.services.workspace_handoff import visible_workspace_run_origins
from app.services.workspace_process_stream import WorkspaceProcessStream
from app.services.workspace_routing import workspace_text_models
from app.services.workspace_threads import (
    WORKSPACE_HISTORY_PAGE_SIZE,
    approve_workspace_run as record_workspace_approval,
    cancel_workspace_turn as request_workspace_turn_cancellation,
    create_workspace_thread,
    delete_workspace_thread,
    list_workspace_threads,
    load_workspace_page,
    owned_thread,
    prepare_workspace_agent_input,
    thread_header,
    update_workspace_thread,
    workspace_agent_catalog,
)

router = APIRouter(prefix="/workspace", tags=["workspace-chat"])


@router.get("/agents", summary="查询可指定的工作区成员")
async def members(actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """返回可用成员的公开名称和职责。"""
    return api_response(data=await workspace_agent_catalog(db, actor.id, enabled_only=True), is_pop=False)


@router.post("/threads", summary="创建工作区主对话")
async def create_thread(body: ThreadCreateIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """按用户生成的稳定身份幂等创建空对话。"""
    thread, created = await create_workspace_thread(db, str(body.id), actor.id)
    status = 201 if created else 200
    return api_response(http_code=status, code=status, data=thread_header(thread))


@router.get("/threads", summary="查询我的主对话")
async def list_threads(
    offset: int = Query(0, ge=0, description="目录偏移", examples=[0]),
    archived: bool = Query(False, description="是否查询归档目录", examples=[False]),
    keyset: bool = Query(False, description="是否使用游标分页", examples=[True]),
    before_updated_at: datetime | None = Query(None, description="上一页末条记录的更新时间", examples=["2026-12-05T10:00:00"]),
    before_id: UUID | None = Query(None, description="上一页末条记录的 ID", examples=["00000000-0000-0000-0000-000000000001"]),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """按最近更新顺序返回本人主对话，每页三十条。"""
    if (before_updated_at is None) != (before_id is None) or (before_id is not None and not keyset):
        raise CustomException(status_code=422, custom_code=422, detail="请在游标分页时同时提供更新时间和对话 ID")
    before = (before_updated_at, str(before_id)) if before_updated_at is not None and before_id is not None else None
    data = await list_workspace_threads(db, actor.id, archived, offset=None if keyset else offset, before=before)
    return api_response(data=data, is_pop=False)


@router.get("/models", summary="查询工作区普通对话可用模型")
async def list_workspace_models(actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """返回模型标识、供应商名称及已经验证的能力。"""
    models = await workspace_text_models(db)
    return api_response(
        data=[
            {
                "id": model.id,
                "display_name": model.display_name,
                "provider_name": provider.name,
                "verified_capabilities": model.verified_capabilities,
            }
            for model, provider in models
        ],
        is_pop=False,
    )


@router.put("/threads/{thread_id}", summary="重命名、归档、恢复或切换主对话模型")
async def update_thread(thread_id: str, body: ThreadUpdateIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """按版本保存会话属性，切换模型仅影响后续普通对话。"""
    thread = await update_workspace_thread(db, thread_id, actor.id, body)
    return api_response(data=thread_header(thread))


@router.delete("/threads/{thread_id}", summary="删除工作区主对话")
async def delete_thread(
    thread_id: str,
    expected_version: int = Query(ge=1, description="预期主对话版本", examples=[1]),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """逻辑删除主对话及其子会话，保留运行记录和导出文件。"""
    await delete_workspace_thread(db, thread_id, actor.id, expected_version)
    return api_response(message="主对话已删除")


@router.get("/threads/{thread_id}", summary="恢复工作区主对话及署名轮次")
async def thread_snapshot(
    thread_id: str,
    limit: int = Query(default=WORKSPACE_HISTORY_PAGE_SIZE, ge=1, le=50, description="每页轮次数", examples=[20]),
    before_turn: int | None = Query(default=None, ge=1),
    cursor: str | None = Query(default=None, pattern=r"^[0-9a-f]{64}$"),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """用版本上界固定可见轮次；文件、正文及过程继续由授权的 Run 与会话接口投影。"""
    data = await load_workspace_page(db, thread_id, actor.id, limit, before_turn, cursor)
    return api_response(data=data)


@router.get(
    "/threads/{thread_id}/stream",
    summary="订阅工作区轮次状态",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def stream_workspace(
    thread_id: str,
    request: Request,
    limit: int = Query(default=WORKSPACE_HISTORY_PAGE_SIZE, ge=1, le=50, description="每页轮次数", examples=[20]),
    before_turn: int | None = Query(default=None, ge=1, description="历史页的轮次上界", examples=[21]),
    last_event_id: str | None = Header(None, pattern=r"^[0-9a-f]{64}$", description="上次收到的轮次快照游标"),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
    include_process: Annotated[bool, Query(description="同时订阅本页展开轮次的公开运行过程", examples=[True])] = False,
    process_turn: Annotated[list[int] | None, Query(max_length=50, description="额外订阅的本页轮次", examples=[[18, 19]])] = None,
):
    """订阅当前历史页的轮次状态，重连时补发最新的授权快照。"""
    owner_id = actor.id
    await owned_thread(db, thread_id, owner_id)
    notifications = getattr(request.app.state, "run_event_notifications", None)

    async def snapshots():
        """等待轮次变化，每次出帧前复核会话和对话的授权。"""
        cursor = last_event_id
        active = False
        selected_turns = set(process_turn or ())
        expires_at = request.state.auth_token_expires_at
        deadline = time.monotonic() + min(3600, max(0, expires_at - time.time()))
        heartbeat = time.monotonic()
        subscription = notifications.subscribe(f"workspace:{thread_id}") if notifications is not None else nullcontext()
        try:
            with ExitStack() as stack:
                changed = stack.enter_context(subscription)
                process = WorkspaceProcessStream(notifications, changed) if include_process else None
                if process is not None:
                    stack.enter_context(process.subscriptions)
                scope_ready = False
                while time.monotonic() < deadline and not await request.is_disconnected():
                    if changed is not None:
                        changed.clear()
                    if not await stream_session_active(request, db, owner_id):
                        yield "event: workspace.closed\ndata: 401\n\n"
                        return
                    try:
                        snapshot = await load_workspace_page(
                            db,
                            thread_id,
                            owner_id,
                            limit,
                            before_turn,
                            None if process is not None and not scope_ready else cursor,
                        )
                    except CustomException as exc:
                        if exc.status_code != 404:
                            raise
                        yield "event: workspace.closed\ndata: 404\n\n"
                        return
                    updates, has_more = [], False
                    if process is not None:
                        if not snapshot.get("unchanged"):
                            process.update_scope(snapshot, selected_turns)
                            scope_ready = True
                        updates, has_more = await process.read(db, owner_id)
                    await db.rollback()
                    if time.time() >= expires_at:
                        return
                    if updates:
                        if not await stream_session_active(request, db, owner_id):
                            yield "event: workspace.closed\ndata: 401\n\n"
                            return
                        origins = await visible_workspace_run_origins(db, owner_id, {update["run_id"] for update in updates})
                        await db.rollback()
                        if any((origins.get(update["run_id"]) or (None,))[0] != thread_id for update in updates):
                            # 投影期间的撤权会改变快照，重连可从已应用的线序号恢复。
                            return
                    if not snapshot.get("unchanged") and (snapshot["cursor"] != cursor or include_process):
                        cursor = snapshot["cursor"]
                        active = snapshot["active_turn"] is not None
                        data = json.dumps(jsonable_encoder(snapshot), ensure_ascii=False, separators=(",", ":"))
                        yield f"id: {cursor}\nevent: workspace.snapshot\ndata: {data}\n\n"
                    for update in updates:
                        if time.time() >= expires_at or await request.is_disconnected():
                            return
                        data = json.dumps(update, ensure_ascii=False, separators=(",", ":"))
                        yield f"event: workspace.run\ndata: {data}\n\n"
                    if time.monotonic() - heartbeat >= 10:
                        heartbeat = time.monotonic()
                        yield ": heartbeat\n\n"
                    fallback = changed is None or not notifications.ready
                    interval = (0.2 if include_process else 1) if active and fallback else 5
                    if has_more:
                        continue
                    delay = max(0, min(interval, deadline - time.monotonic()))
                    if fallback:
                        await asyncio.sleep(delay)
                    else:
                        try:
                            async with asyncio.timeout(delay):
                                await changed.wait()
                        except TimeoutError:
                            pass
        finally:
            await db.rollback()

    return StreamingResponse(
        snapshots(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/threads/{thread_id}/turns/{turn}/cancel", summary="停止工作区整轮任务")
async def cancel_workspace_turn(thread_id: str, turn: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """原子停止后续派发、汇总和本轮尚未结束的任务。"""
    await request_workspace_turn_cancellation(db, thread_id, actor.id, turn)
    return api_response(message="已请求停止本轮")


@router.post("/threads/{thread_id}/runs/{run_id}/approval", summary="提交工作区运行的工具审批决定")
async def approve_workspace_run(
    thread_id: str,
    run_id: str,
    body: WorkspaceApprovalIn,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """在所属主对话处理工具审批，由轮次状态流推送后续运行。"""
    await record_workspace_approval(db, thread_id, run_id, actor.id, body)
    return api_response(message="工具审批已记录")


@router.post("/threads/{thread_id}/ag-ui", summary="向指定工作区成员提交本轮任务")
async def submit_turn(
    thread_id: UUID,
    body: RunAgentInput,
    request: Request,
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """原子占用主对话版本，建立子会话与正式 Run，并返回其公开协议流。"""
    agent_id, child, source_ids = await prepare_workspace_agent_input(db, thread_id, body, actor)
    return await submit_agent_input(agent_id, child, request, actor, db, workspace=True, workspace_source_ids=source_ids)


@router.post("/threads/{thread_id}/dispatch", summary="识别工作区意图并派发本轮任务")
async def route_turn(thread_id: str, body: DispatchIn, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """先完成只读语义决策，再原子保存全部子任务和执行快照。"""
    data, created = await dispatch_workspace_turn(db, thread_id, actor, body)
    status = 201 if created else 200
    return api_response(http_code=status, code=status, data=data)
