# @Time    : 2026-12-14 20:54:00
# @Author  : yangyuexiong
# @File    : openai_compat.py

"""OpenAI 兼容网关（Agent-as-a-Model）：将 Y-Point 多 Agent 暴露为标准 /v1/models 与 /v1/chat/completions 接口。"""

from collections.abc import AsyncGenerator
import json
import time
from typing import Any

from fastapi import APIRouter, Depends, Header
from fastapi.responses import JSONResponse, StreamingResponse
import shortuuid
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.enums import InterruptKind, InterruptState, MessageRole, MessageState, MessageVisibility, ThinkingMode
from app.core.permissions import is_platform_admin
from app.core.security import check_admin_existence
from app.db.session import AsyncSessionLocal, get_db_session
from app.models.admin import Admin
from app.models.agents.agent_profile import AgentProfile
from app.models.runs.agent_run import AgentRun
from app.models.runs.run_interrupt import RunInterrupt
from app.models.sessions.agent_session import AgentSession
from app.models.sessions.session_message import SessionMessage
from app.runtime.events.event_bus import run_event_bus
from app.schemas.openai_compat import OpenAiChatCompletionRequest, OpenAiChatMessageIn
from app.schemas.sessions.session import SessionCreateIn
from app.services.agents.agent_service import assert_can_use_agent
from app.services.runs import run_service
from app.services.sessions import session_service

router = APIRouter(tags=["OpenAI 兼容网关"])

OPENAI_MODEL_PREFIX = "yp-agent/"


def _openai_error_response(
    status_code: int,
    message: str,
    *,
    err_type: str = "invalid_request_error",
    code: str | None = None,
) -> JSONResponse:
    """构造标准 OpenAI 错误响应结构，便于官方 SDK 与第三方客户端直接解析。"""
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "message": message,
                "type": err_type,
                "param": None,
                "code": code,
            }
        },
    )


def _extract_message_text(content: Any) -> str:
    """从字符串或 OpenAI 多段内容块中提取可读文本。"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                if item.strip():
                    parts.append(item.strip())
            elif isinstance(item, dict):
                item_type = str(item.get("type") or "")
                if item_type in {"text", "input_text", ""}:
                    txt = str(item.get("text") or item.get("content") or "").strip()
                    if txt:
                        parts.append(txt)
        return "\n".join(parts).strip()
    return str(content).strip()


def _format_openai_model_card(agent: AgentProfile) -> dict[str, Any]:
    """将启用的 Agent 序列化为 OpenAI /v1/models 兼容条目。"""
    created_ts = int(agent.create_timestamp or 0)
    if created_ts <= 0:
        created_ts = int(time.time())
    return {
        "id": f"{OPENAI_MODEL_PREFIX}{agent.code}",
        "object": "model",
        "created": created_ts,
        "owned_by": "y-point",
        "y_point": {
            "agent_uid": agent.agent_uid,
            "code": agent.code,
            "name": agent.name,
            "description": agent.description or "",
            "is_default": bool(agent.is_default),
        },
    }


async def _list_accessible_agents(db: AsyncSession, admin: Admin) -> list[AgentProfile]:
    """查询当前用户有权通过 OpenAI 兼容网关调用的全部已启用 Agent。"""
    stmt = (
        select(AgentProfile)
        .where(AgentProfile.is_enabled.is_(True), AgentProfile.is_deleted == 0)
        .order_by(AgentProfile.is_default.desc(), AgentProfile.id.asc())
    )
    if not is_platform_admin(admin):
        stmt = stmt.where(
            or_(
                AgentProfile.is_default.is_(True),
                AgentProfile.visibility.in_(["workspace", "public"]),
                AgentProfile.owner_id == admin.id,
            )
        )
    return list((await db.execute(stmt)).scalars().all())


async def _resolve_target_agent(db: AsyncSession, admin: Admin, model_id: str) -> AgentProfile | None:
    """按 yp-agent/<code>、<code>、<agent_uid> 或 default 解析目标 Agent 并校验访问权限。"""
    raw = (model_id or "").strip()
    if not raw:
        return None
    base_filter = (AgentProfile.is_enabled.is_(True), AgentProfile.is_deleted == 0)
    agent: AgentProfile | None = None

    if raw in {"default", f"{OPENAI_MODEL_PREFIX}default"}:
        agent = (
            await db.execute(
                select(AgentProfile).where(*base_filter, AgentProfile.is_default.is_(True)).limit(1)
            )
        ).scalars().first()
    else:
        stripped = raw[len(OPENAI_MODEL_PREFIX) :] if raw.startswith(OPENAI_MODEL_PREFIX) else raw
        agent = (
            await db.execute(
                select(AgentProfile).where(
                    *base_filter,
                    or_(AgentProfile.code == stripped, AgentProfile.agent_uid == raw),
                )
            )
        ).scalars().first()

    if not agent:
        return None
    try:
        assert_can_use_agent(agent, admin)
    except CustomException:
        return None
    return agent


def _split_openai_messages(
    messages: list[OpenAiChatMessageIn],
) -> tuple[str, list[tuple[str, str]], str]:
    """拆分 system/developer 指令、前序多轮 (role, text) 历史与末尾最新用户输入。"""
    system_parts: list[str] = []
    last_user_idx: int | None = None
    for idx in range(len(messages) - 1, -1, -1):
        role = (messages[idx].role or "").strip().lower()
        if role == "user" and _extract_message_text(messages[idx].content):
            last_user_idx = idx
            break
    if last_user_idx is None:
        return "", [], ""

    prior_turns: list[tuple[str, str]] = []
    for idx, msg in enumerate(messages):
        role = (msg.role or "").strip().lower()
        text = _extract_message_text(msg.content)
        if not text:
            continue
        if role in {"system", "developer"}:
            system_parts.append(text)
            continue
        if idx < last_user_idx and role in {"user", "assistant"}:
            prior_turns.append((role, text))

    latest_user_text = _extract_message_text(messages[last_user_idx].content)
    return "\n\n".join(system_parts).strip(), prior_turns, latest_user_text


async def _load_run_usage(root_run_uid: str) -> dict[str, int]:
    """读取已完成 Run 的 Token 用量并转换为标准 OpenAI usage 结构。"""
    async with AsyncSessionLocal() as db:
        run_row = (await db.execute(select(AgentRun).where(AgentRun.run_uid == root_run_uid))).scalars().first()
    usage = (run_row.usage_json or {}) if run_row else {}
    prompt_tokens = int(usage.get("input_tokens") or 0)
    completion_tokens = int(usage.get("output_tokens") or 0)
    total_tokens = int(usage.get("total_tokens") or (prompt_tokens + completion_tokens))
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
    }


async def _format_waiting_resume_fallback_text(root_run_uid: str, session_uid: str) -> str:
    """当 Run 在无交互按钮的 OpenAI 协议下暂停（Ask User 或高风险审批）时，生成清晰的 Markdown 提示文本。"""
    async with AsyncSessionLocal() as db:
        pending_ints = (
            await db.execute(
                select(RunInterrupt)
                .where(
                    RunInterrupt.root_run_uid == root_run_uid,
                    RunInterrupt.state == InterruptState.PENDING,
                    RunInterrupt.is_deleted == 0,
                )
                .order_by(RunInterrupt.id.asc())
            )
        ).scalars().all()

    if not pending_ints:
        return f"当前运行（`{root_run_uid}`）已暂停等待确认，请前往 Y-Point 会话 `{session_uid}` 继续处理。"

    lines: list[str] = []
    for intr in pending_ints:
        req = intr.request_payload_json or {}
        if intr.kind == InterruptKind.USER_INPUT:
            raw_qs = req.get("questions")
            if isinstance(raw_qs, list) and len(raw_qs) > 1:
                lines.append(f"### 需要你确认：{intr.title}")
                for q_idx, q_item in enumerate(raw_qs, start=1):
                    if not isinstance(q_item, dict):
                        continue
                    q_text = str(q_item.get("question") or f"问题 {q_idx}").strip()
                    q_mode = "多选" if q_item.get("multi_select") else ("单选" if q_item.get("options") else "文本回答")
                    block: list[str] = [f"#### {q_idx}. {q_text}（{q_mode}）"]
                    q_ctx = str(q_item.get("context") or "").strip()
                    if q_ctx:
                        block.append(f"> {q_ctx}")
                    q_opts = q_item.get("options") or []
                    if isinstance(q_opts, list) and q_opts:
                        opt_lines_q: list[str] = []
                        for opt in q_opts:
                            if isinstance(opt, dict):
                                lbl = str(opt.get("label") or "").strip()
                                desc = str(opt.get("description") or "").strip()
                                opt_lines_q.append(f"- **{lbl}**{f' — {desc}' if desc else ''}")
                            else:
                                opt_lines_q.append(f"- **{opt}**")
                        block.append("\n".join(opt_lines_q))
                    lines.append("\n\n".join(block))
            else:
                question = str(req.get("question") or intr.prompt_text or intr.title).strip()
                lines.append(f"### 需要你确认：{intr.title}\n\n{question}")
                context_text = str(req.get("context") or "").strip()
                if context_text:
                    lines.append(f"> {context_text}")
                raw_opts = req.get("options") or []
                if isinstance(raw_opts, list) and raw_opts:
                    opt_lines: list[str] = []
                    for idx, opt in enumerate(raw_opts, start=1):
                        if isinstance(opt, dict):
                            lbl = str(opt.get("label") or "").strip()
                            desc = str(opt.get("description") or "").strip()
                            opt_lines.append(f"{idx}. **{lbl}**{f' — {desc}' if desc else ''}")
                        else:
                            opt_lines.append(f"{idx}. **{opt}**")
                    lines.append("\n".join(opt_lines))
        else:
            tool_name = str(req.get("tool_name") or "高风险工具")
            lines.append(f"### 等待人工审批：{intr.title}\n\n{intr.prompt_text or f'工具 `{tool_name}` 需要人工批准后执行。'}")

    lines.append(f"（当前 Run `{root_run_uid}` 已暂停，可在 Y-Point 会话 `{session_uid}` 或通过 AG-UI `resume` 接口提交确认。）")
    return "\n\n".join(lines)


def _build_stream_chunk(
    *,
    completion_id: str,
    created: int,
    model_id: str,
    delta: dict[str, Any] | None = None,
    finish_reason: str | None = None,
    usage: dict[str, int] | None = None,
) -> str:
    """构造单条 OpenAI SSE chat.completion.chunk 帧。"""
    payload: dict[str, Any] = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model_id,
        "choices": (
            []
            if delta is None and finish_reason is None and usage is not None
            else [
                {
                    "index": 0,
                    "delta": delta or {},
                    "finish_reason": finish_reason,
                }
            ]
        ),
    }
    if usage is not None:
        payload["usage"] = usage
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.get("/models", summary="OpenAI 兼容：列出可用 Agent 模型")
async def list_openai_models(
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """返回当前用户有权调用的已启用 Y-Point Agent 列表（格式严格兼容 OpenAI /v1/models）。"""
    agents = await _list_accessible_agents(db, admin)
    return JSONResponse(
        content={
            "object": "list",
            "data": [_format_openai_model_card(a) for a in agents],
        }
    )


@router.get("/models/{model_id:path}", summary="OpenAI 兼容：查询单个 Agent 模型详情")
async def retrieve_openai_model(
    model_id: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """按模型 ID（如 yp-agent/default_coordinator）返回单个 OpenAI 兼容模型元数据。"""
    agent = await _resolve_target_agent(db, admin, model_id)
    if not agent:
        return _openai_error_response(404, f"Model '{model_id}' does not exist or is not accessible.", code="model_not_found")
    return JSONResponse(content=_format_openai_model_card(agent))


@router.post("/chat/completions", summary="OpenAI 兼容：Agent 对话补全（支持流式与非流式）")
async def create_openai_chat_completion(
    payload: OpenAiChatCompletionRequest,
    x_session_uid: str | None = Header(default=None, alias="X-Session-Uid"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """将标准 OpenAI /v1/chat/completions 请求路由至 Y-Point 多 Agent 运行时，完整复用知识库、MCP、Skill 与可观测链路。"""
    if not payload.messages:
        return _openai_error_response(400, "messages must be a non-empty list.", code="invalid_messages")

    agent = await _resolve_target_agent(db, admin, payload.model)
    if not agent:
        return _openai_error_response(
            404,
            f"Model '{payload.model}' does not exist or is not accessible. Call GET /v1/models to list available Y-Point agents.",
            code="model_not_found",
        )

    system_text, prior_turns, latest_user_text = _split_openai_messages(payload.messages)
    if not latest_user_text:
        return _openai_error_response(400, "No non-empty user message found in messages.", code="empty_user_message")

    canonical_model_id = f"{OPENAI_MODEL_PREFIX}{agent.code}"
    requested_session_uid = (x_session_uid or payload.session_uid or payload.thread_id or "").strip()

    if requested_session_uid:
        sess_row = (
            await db.execute(
                select(AgentSession).where(
                    AgentSession.session_uid == requested_session_uid,
                    AgentSession.user_id == admin.id,
                    AgentSession.is_deleted == 0,
                )
            )
        ).scalars().first()
        if not sess_row:
            return _openai_error_response(404, f"Session '{requested_session_uid}' not found.", code="session_not_found")
        session_uid = sess_row.session_uid
    else:
        first_user_preview = next((txt for role, txt in prior_turns if role == "user"), latest_user_text)
        auto_title = first_user_preview[:30] or "OpenAI API 会话"
        created_session = await session_service.create_session(
            db,
            admin.id,
            SessionCreateIn(default_agent_uid=agent.agent_uid, title=auto_title),
            actor=admin,
        )
        session_uid = created_session["session_uid"]

        if system_text or prior_turns:
            sess_row = (
                await db.execute(select(AgentSession).where(AgentSession.session_uid == session_uid))
            ).scalars().first()
            if sess_row:
                sess_meta = dict(sess_row.metadata_json or {})
                sess_meta.update({"source": "openai_compat", "model": canonical_model_id})
                sess_row.metadata_json = sess_meta
                if system_text:
                    sess_row.context_summary = f"【外部客户端附带系统指令】\n{system_text}"
                seq_num = int(sess_row.last_message_seq or 0)
                for hist_role, hist_text in prior_turns:
                    seq_num += 1
                    db.add(
                        SessionMessage(
                            message_uid=f"msg_{shortuuid.uuid()[:16]}",
                            session_uid=session_uid,
                            root_run_uid=None,
                            run_uid=None,
                            seq=seq_num,
                            role=MessageRole.USER if hist_role == "user" else MessageRole.ASSISTANT,
                            state=MessageState.COMPLETED,
                            visibility=MessageVisibility.PUBLIC,
                            content_text=hist_text,
                            parts_json=[{"type": "text", "content": hist_text}],
                        )
                    )
                sess_row.last_message_seq = seq_num
                await db.commit()

    try:
        run_row, start_after_seq = await run_service.submit_or_resume_run(
            db,
            user_id=admin.id,
            session_uid=session_uid,
            user_message=latest_user_text,
            agent_uid=agent.agent_uid,
            model_uid=payload.model_uid,
            thinking_mode=payload.thinking_mode.value,
            extra_skill_uids=payload.extra_skill_uids,
            extra_mcp_uids=payload.extra_mcp_uids,
            extra_kb_uids=payload.extra_kb_uids,
            extra_tool_uids=payload.extra_tool_uids,
            actor=admin,
        )
    except CustomException as exc:
        err_type = "conflict_error" if exc.status_code == 409 else "invalid_request_error"
        return _openai_error_response(exc.status_code, str(exc.detail), err_type=err_type, code=str(exc.custom_code))

    resolved_session_uid = run_row.session_uid
    resolved_root_run_uid = run_row.root_run_uid
    await db.close()

    completion_id = f"chatcmpl-{resolved_root_run_uid}"
    created_ts = int(time.time())
    include_reasoning = payload.thinking_mode != ThinkingMode.DISABLED
    include_usage = bool(payload.stream_options and payload.stream_options.include_usage)

    if payload.stream:

        async def _openai_sse_generator() -> AsyncGenerator[str, None]:
            role_sent = False
            has_text = False
            finished_sent = False

            def _ensure_role() -> str | None:
                nonlocal role_sent
                if not role_sent:
                    role_sent = True
                    return _build_stream_chunk(
                        completion_id=completion_id,
                        created=created_ts,
                        model_id=canonical_model_id,
                        delta={"role": "assistant", "content": ""},
                    )
                return None

            async for _seq, ev in run_event_bus.iter_event_payloads(
                root_run_uid=resolved_root_run_uid,
                after_seq=start_after_seq,
            ):
                if ev is None:
                    continue
                if ev.get("subagentRunId"):
                    continue
                ev_type = str(ev.get("type") or "")

                if ev_type == "REASONING_MESSAGE_CONTENT" and include_reasoning:
                    delta_text = str(ev.get("delta") or "")
                    if delta_text:
                        first_chunk = _ensure_role()
                        if first_chunk:
                            yield first_chunk
                        yield _build_stream_chunk(
                            completion_id=completion_id,
                            created=created_ts,
                            model_id=canonical_model_id,
                            delta={"reasoning_content": delta_text},
                        )
                elif ev_type == "TEXT_MESSAGE_CONTENT":
                    delta_text = str(ev.get("delta") or "")
                    if delta_text:
                        has_text = True
                        first_chunk = _ensure_role()
                        if first_chunk:
                            yield first_chunk
                        yield _build_stream_chunk(
                            completion_id=completion_id,
                            created=created_ts,
                            model_id=canonical_model_id,
                            delta={"content": delta_text},
                        )
                elif ev_type == "RUN_FINISHED":
                    outcome = str((ev.get("result") or {}).get("outcome") or "completed")
                    if outcome == "waiting_resume" and not has_text:
                        wait_text = await _format_waiting_resume_fallback_text(resolved_root_run_uid, resolved_session_uid)
                        first_chunk = _ensure_role()
                        if first_chunk:
                            yield first_chunk
                        yield _build_stream_chunk(
                            completion_id=completion_id,
                            created=created_ts,
                            model_id=canonical_model_id,
                            delta={"content": wait_text},
                        )
                    elif not role_sent:
                        first_chunk = _ensure_role()
                        if first_chunk:
                            yield first_chunk

                    yield _build_stream_chunk(
                        completion_id=completion_id,
                        created=created_ts,
                        model_id=canonical_model_id,
                        delta={},
                        finish_reason="stop",
                    )
                    if include_usage:
                        usage_data = await _load_run_usage(resolved_root_run_uid)
                        yield _build_stream_chunk(
                            completion_id=completion_id,
                            created=created_ts,
                            model_id=canonical_model_id,
                            usage=usage_data,
                        )
                    finished_sent = True
                    yield "data: [DONE]\n\n"
                    return
                elif ev_type == "RUN_ERROR":
                    err_msg = str(ev.get("message") or "Agent run failed")
                    first_chunk = _ensure_role()
                    if first_chunk:
                        yield first_chunk
                    yield _build_stream_chunk(
                        completion_id=completion_id,
                        created=created_ts,
                        model_id=canonical_model_id,
                        delta={"content": f"\n\n[Error] {err_msg}"},
                        finish_reason="stop",
                    )
                    finished_sent = True
                    yield "data: [DONE]\n\n"
                    return

            if not finished_sent:
                first_chunk = _ensure_role()
                if first_chunk:
                    yield first_chunk
                yield _build_stream_chunk(
                    completion_id=completion_id,
                    created=created_ts,
                    model_id=canonical_model_id,
                    delta={},
                    finish_reason="stop",
                )
                yield "data: [DONE]\n\n"

        return StreamingResponse(
            _openai_sse_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
                "X-Session-Uid": resolved_session_uid,
                "X-Run-Uid": resolved_root_run_uid,
            },
        )

    # 非流式模式：消费事件流直至终态并组装标准 chat.completion 响应
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    run_outcome = "completed"
    run_error_msg: str | None = None

    async for _seq, ev in run_event_bus.iter_event_payloads(
        root_run_uid=resolved_root_run_uid,
        after_seq=start_after_seq,
    ):
        if ev is None or ev.get("subagentRunId"):
            continue
        ev_type = str(ev.get("type") or "")
        if ev_type == "REASONING_MESSAGE_CONTENT" and include_reasoning:
            reasoning_parts.append(str(ev.get("delta") or ""))
        elif ev_type == "TEXT_MESSAGE_CONTENT":
            content_parts.append(str(ev.get("delta") or ""))
        elif ev_type == "RUN_FINISHED":
            run_outcome = str((ev.get("result") or {}).get("outcome") or "completed")
            break
        elif ev_type == "RUN_ERROR":
            run_error_msg = str(ev.get("message") or "Agent run failed")
            break

    if run_error_msg is not None:
        return _openai_error_response(502, run_error_msg, err_type="server_error", code="run_failed")

    final_content = "".join(content_parts)
    final_reasoning = "".join(reasoning_parts).strip()
    if run_outcome == "waiting_resume" and not final_content.strip():
        final_content = await _format_waiting_resume_fallback_text(resolved_root_run_uid, resolved_session_uid)

    usage_data = await _load_run_usage(resolved_root_run_uid)
    assistant_message: dict[str, Any] = {
        "role": "assistant",
        "content": final_content,
    }
    if final_reasoning:
        assistant_message["reasoning_content"] = final_reasoning

    resp_headers = {
        "X-Session-Uid": resolved_session_uid,
        "X-Run-Uid": resolved_root_run_uid,
    }
    if run_outcome == "waiting_resume":
        resp_headers["X-Run-Outcome"] = "waiting_resume"

    return JSONResponse(
        content={
            "id": completion_id,
            "object": "chat.completion",
            "created": created_ts,
            "model": canonical_model_id,
            "choices": [
                {
                    "index": 0,
                    "message": assistant_message,
                    "finish_reason": "stop",
                }
            ],
            "usage": usage_data,
        },
        headers=resp_headers,
    )
