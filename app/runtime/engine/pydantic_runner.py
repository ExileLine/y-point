# @Time    : 2026-12-10 16:12:00
# @Author  : yangyuexiong
# @File    : pydantic_runner.py

import asyncio
import json
import re
import time
from contextlib import AsyncExitStack, suppress
from typing import Any

import shortuuid
from loguru import logger
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.core.config import get_config
from app.core.enums import (
    ArtifactKind,
    InterruptKind,
    InterruptState,
    MessageRole,
    MessageState,
    MessageVisibility,
    ModelProviderType,
    PlanTaskState,
    RunFailureCode,
    RunKind,
    RunState,
    RunTriggerType,
    ThinkingMode,
    ToolInvocationState,
    ToolSourceType,
)
from app.core.permissions import is_platform_admin
from app.db.session import AsyncSessionLocal
from app.models.admin import Admin
from app.models.base import shanghai_now
from app.models.llm.model_config import ModelConfig
from app.models.llm.model_provider import ModelProvider
from app.models.runs.agent_run import AgentRun
from app.models.runs.run_interrupt import RunInterrupt
from app.models.runs.run_tool_invocation import RunToolInvocation
from app.models.sessions.agent_session import AgentSession
from app.models.sessions.attachment import Attachment
from app.models.sessions.session_message import SessionMessage
from app.services.attachments import document_indexer
from app.services.attachments.attachment_service import load_session_file_attachments, read_attachment_bytes
from app.services.knowledge import rag_service
from app.services.resources.skill_package_service import (
    load_skill_ypoint_config,
    read_skill_package_file,
    render_skill_docx_template,
)
from app.runtime.engine.agent_factory import (
    build_pydantic_ai_model,
    close_pydantic_ai_model,
    compose_system_instructions,
    resolve_provider_credentials,
    resolve_provider_runtime_config,
)
from app.runtime.engine.subagent_matcher import load_available_subagents, match_subagents_for_message
from app.runtime.engine.text_sanitizer import StreamingProtocolTagFilter, sanitize_llm_output_text
from app.runtime.events import ag_ui_mapper
from app.runtime.events.event_bus import run_event_bus
from app.runtime.executor.run_executor import ContextSupplementItem, run_executor
from app.runtime.harness.artifact_toolset import (
    XLSX_MIME_TYPE,
    build_xlsx_bytes,
    build_xlsx_bytes_from_text,
    create_binary_run_artifact,
    create_run_artifact,
    guess_artifact_mime_type,
)
from app.runtime.harness.automation_toolset import (
    AUTOMATION_TOOL_NAMES,
    execute_create_scheduled_task_tool,
    execute_delete_scheduled_task_tool,
    execute_list_scheduled_tasks_tool,
    execute_trigger_scheduled_task_tool,
    execute_update_scheduled_task_tool,
    sanitize_automation_tool_args,
)
from app.runtime.harness.external_toolsets import (
    assemble_runtime_external_toolsets,
    enter_external_toolsets,
    resolve_tool_source,
)
from app.runtime.harness.planning_toolset import create_plan_tasks, update_plan_task
from app.runtime.harness.team_toolset import (
    execute_activate_team_template_tool,
    execute_create_agent_team_tool,
    execute_delete_agent_team_tool,
    execute_list_agent_teams_tool,
    execute_update_agent_team_tool,
)
from app.runtime.harness.web_toolset import execute_fetch_webpage, execute_web_search
from app.runtime.recovery.context_compactor import compact_session_context
from app.runtime.recovery.history_repair import repair_session_history
from app.services.agents.agent_service import build_agent_config_snapshot


async def _load_actor(db, owner_id: int | None) -> Admin | None:
    """按会话所属用户主键加载操作者实体，确保子 Agent 发现与快照继承多用户权限边界。"""
    if owner_id is None:
        return None
    return (await db.execute(select(Admin).where(Admin.id == owner_id, Admin.is_deleted == 0))).scalars().first()


def _format_supplement_prompt(content: str) -> str:
    """为运行中动态补充的上下文添加清晰语义引导，避免模型忽略或重复已输出内容。"""
    return f"[用户在执行过程中补充了以下上下文与要求，请结合此前已获得的工具结果与新要求继续处理]：\n{content}"


def _find_supplement_part(parts: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    """提取 SessionMessage.parts_json 中的 context_supplement 元数据项。"""
    for item in parts or []:
        if isinstance(item, dict) and item.get("type") == "context_supplement":
            return item
    return None


async def _load_queued_supplements_from_db(root_run_uid: str) -> list[ContextSupplementItem]:
    """加载数据库中属于指定根 Run 且状态仍为 queued 的补充上下文条目（支持审批恢复与早到达缓冲）。"""
    async with AsyncSessionLocal() as db:
        rows = (
            (
                await db.execute(
                    select(SessionMessage)
                    .where(
                        SessionMessage.root_run_uid == root_run_uid,
                        SessionMessage.role == MessageRole.USER,
                        SessionMessage.is_deleted == 0,
                    )
                    .order_by(SessionMessage.seq.asc(), SessionMessage.id.asc())
                )
            )
            .scalars()
            .all()
        )

    items: list[ContextSupplementItem] = []
    for row in rows:
        supp = _find_supplement_part(row.parts_json)
        if not supp or supp.get("status") != "queued":
            continue
        att_uids = [
            str(p["attachment_uid"]) for p in (row.parts_json or []) if isinstance(p, dict) and p.get("type") == "attachment" and p.get("attachment_uid")
        ]
        items.append(
            ContextSupplementItem(
                message_uid=row.message_uid,
                content=(row.content_text or "").strip(),
                attachment_uids=att_uids,
                mode=str(supp.get("mode") or "steer"),
                enqueue_id=supp.get("enqueue_id"),
            )
        )
    return items


async def _mark_supplement_status(
    message_uid: str,
    *,
    status: str | None = None,
    enqueue_id: str | None = None,
    soft_delete: bool = False,
) -> None:
    """持久化更新补充消息的状态与 enqueue_id（创建新列表确保 SQLAlchemy 捕获 JSON 变更）。"""
    try:
        async with AsyncSessionLocal() as db:
            row = (await db.execute(select(SessionMessage).where(SessionMessage.message_uid == message_uid))).scalars().first()
            if not row:
                return
            next_parts: list[dict[str, Any]] = []
            changed = False
            for part in row.parts_json or []:
                if isinstance(part, dict) and part.get("type") == "context_supplement":
                    updated = dict(part)
                    if status is not None and updated.get("status") != status:
                        updated["status"] = status
                        changed = True
                    if enqueue_id is not None and updated.get("enqueue_id") != enqueue_id:
                        updated["enqueue_id"] = enqueue_id
                        changed = True
                    next_parts.append(updated)
                else:
                    next_parts.append(dict(part) if isinstance(part, dict) else part)
            if changed:
                row.parts_json = next_parts
            if soft_delete and row.is_deleted == 0:
                row.is_deleted = 1
                changed = True
            if changed:
                await db.commit()
    except Exception as exc:
        logger.warning(f"更新补充上下文状态失败已忽略: message_uid={message_uid}, err={type(exc).__name__}: {exc}")


async def _cancel_unconsumed_supplements(session_uid: str, root_run_uid: str, *, reason: str) -> None:
    """在 Run 取消或异常终止时清理仍处于 queued 状态的补充消息并通知前端。"""
    try:
        queued = await _load_queued_supplements_from_db(root_run_uid)
        for item in queued:
            await _mark_supplement_status(item.message_uid, status="cancelled", soft_delete=True)
            await run_event_bus.publish(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=root_run_uid,
                payload=ag_ui_mapper.context_supplement_cancelled(
                    message_id=item.message_uid,
                    enqueue_id=item.enqueue_id,
                    reason=reason,
                ),
            )
    except Exception as exc:
        logger.warning(f"清理未消费补充消息失败已忽略: root_run_uid={root_run_uid}, err={type(exc).__name__}: {exc}")


async def _emit_text_chunks(
    *,
    session_uid: str,
    root_run_uid: str,
    run_uid: str,
    message_id: str,
    text: str,
    is_reasoning: bool,
    subagent_run_id: str | None = None,
    chunk_size: int = 24,
    delay: float = 0.015,
) -> None:
    """按块流式推送文本或思考内容事件。"""
    if is_reasoning:
        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            payload=ag_ui_mapper.reasoning_start(message_id, subagent_run_id=subagent_run_id),
        )
        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            payload=ag_ui_mapper.reasoning_message_start(message_id, subagent_run_id=subagent_run_id),
        )
    else:
        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            payload=ag_ui_mapper.text_message_start(message_id, subagent_run_id=subagent_run_id),
        )

    for idx in range(0, len(text), chunk_size):
        if run_executor.is_cancelled(root_run_uid):
            raise asyncio.CancelledError()
        piece = text[idx : idx + chunk_size]
        ev = (
            ag_ui_mapper.reasoning_message_content(message_id, piece, subagent_run_id=subagent_run_id)
            if is_reasoning
            else ag_ui_mapper.text_message_content(message_id, piece, subagent_run_id=subagent_run_id)
        )
        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            payload=ev,
        )
        if delay > 0:
            await asyncio.sleep(delay)

    if is_reasoning:
        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            payload=ag_ui_mapper.reasoning_message_end(message_id, subagent_run_id=subagent_run_id),
        )
        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            payload=ag_ui_mapper.reasoning_end(message_id, subagent_run_id=subagent_run_id),
        )
    else:
        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            payload=ag_ui_mapper.text_message_end(message_id, subagent_run_id=subagent_run_id),
        )


async def _record_tool_call_and_emit(
    *,
    session_uid: str,
    root_run_uid: str,
    run_uid: str,
    message_uid: str,
    tool_name: str,
    tool_source: ToolSourceType,
    arguments: dict[str, Any],
    result_data: dict[str, Any],
    subagent_run_id: str | None = None,
) -> tuple[str, str]:
    """执行工具审计落库并按标准 AG-UI 顺序推送 TOOL_CALL_* 事件。"""
    tool_call_id = f"call_{shortuuid.uuid()[:12]}"
    invocation_uid = f"inv_{shortuuid.uuid()[:12]}"
    args_str = json.dumps(arguments, ensure_ascii=False)
    result_str = json.dumps(result_data, ensure_ascii=False)
    started = shanghai_now(naive=True)
    t0 = time.perf_counter()

    await run_event_bus.publish(
        session_uid=session_uid,
        root_run_uid=root_run_uid,
        run_uid=run_uid,
        payload=ag_ui_mapper.tool_call_start(tool_call_id, tool_name, message_uid, subagent_run_id=subagent_run_id),
    )
    await run_event_bus.publish(
        session_uid=session_uid,
        root_run_uid=root_run_uid,
        run_uid=run_uid,
        payload=ag_ui_mapper.tool_call_args(tool_call_id, args_str, subagent_run_id=subagent_run_id),
    )
    await run_event_bus.publish(
        session_uid=session_uid,
        root_run_uid=root_run_uid,
        run_uid=run_uid,
        payload=ag_ui_mapper.tool_call_end(tool_call_id, subagent_run_id=subagent_run_id),
    )
    await asyncio.sleep(0.05)

    duration_ms = int((time.perf_counter() - t0) * 1000)
    finished = shanghai_now(naive=True)

    async with AsyncSessionLocal() as db:
        db.add(
            RunToolInvocation(
                invocation_uid=invocation_uid,
                tool_call_id=tool_call_id,
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=run_uid,
                message_uid=message_uid,
                tool_name=tool_name,
                tool_source=tool_source.value,
                state=ToolInvocationState.COMPLETED,
                requires_approval=False,
                arguments_json=arguments,
                result_json=result_data,
                result_preview=result_str[:500],
                duration_ms=duration_ms,
                started_at=started,
                finished_at=finished,
            )
        )
        await db.commit()

    tool_msg_id = f"msg_{shortuuid.uuid()[:12]}"
    await run_event_bus.publish(
        session_uid=session_uid,
        root_run_uid=root_run_uid,
        run_uid=run_uid,
        payload=ag_ui_mapper.tool_call_result(tool_msg_id, tool_call_id, result_str, subagent_run_id=subagent_run_id),
    )
    return tool_call_id, invocation_uid


def _estimate_bytes(text: str) -> int:
    """计算文本的 UTF-8 字节长度。"""
    if not text:
        return 0
    return len(text.encode("utf-8"))


def _estimate_tokens(text: str) -> int:
    """中英混合文本的轻量 Token 估算器（CJK 约 0.68 token/字，ASCII 约 0.25 token/字符）。"""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uffef")
    other = len(text) - cjk
    est = int(round(cjk * 0.68 + other * 0.25))
    return max(1, est)


def _prepare_multimodal_turn_input(
    user_prompt: str,
    attachments: list[Attachment] | None,
    *,
    supports_vision: bool,
) -> tuple[Any, dict[str, int]]:
    """将文本输入、参考文档正文与图片 BinaryContent 组装为 PydanticAI 多模态入参，并统计真实字节与 Token。"""
    stats: dict[str, int] = {
        "att_tokens": 0,
        "att_bytes": 0,
        "att_count": 0,
        "img_tokens": 0,
        "img_bytes": 0,
        "img_count": 0,
    }
    if not attachments:
        return user_prompt, stats

    doc_blocks: list[str] = []
    image_parts: list[Any] = []
    unsupported_vision_notes: list[str] = []
    total_doc_chars = 0
    max_single_doc_chars = 16_000
    max_total_doc_chars = 36_000

    for att in attachments:
        if att.kind == "image":
            stats["img_count"] += 1
            stats["img_bytes"] += int(att.size_bytes or 0)
            stats["img_tokens"] += 768
            if supports_vision:
                try:
                    from pydantic_ai import BinaryContent

                    raw_bytes = read_attachment_bytes(att)
                    image_parts.append(BinaryContent(data=raw_bytes, media_type=att.mime_type or "image/png"))
                except Exception as exc:
                    logger.warning(f"读取图片附件失败: attachment_uid={att.attachment_uid}, err={exc}")
                    unsupported_vision_notes.append(f"[图片 {att.filename} 读取失败，已跳过]")
            else:
                unsupported_vision_notes.append(
                    f"[系统提示：用户上传了图片「{att.filename}」，但当前模型未在「模型管理」开启支持视觉理解（Vision），请提示用户切换视觉模型或在模型目录中开启支持视觉理解。]"
                )
        else:
            stats["att_count"] += 1
            idx = document_indexer.read_attachment_index(att)
            full_body = document_indexer.read_attachment_full_text(att)
            total_chars = len(full_body)
            page_count = int(idx.get("page_count") or 0)
            sections = list(idx.get("sections") or [])
            scanned_pages = list(idx.get("scanned_pages") or [])
            is_long_doc = total_chars > document_indexer.LONG_DOCUMENT_THRESHOLD_CHARS

            if att.parse_status in {"needs_ocr", "partial_ocr"} and scanned_pages:
                scanned_preview = ", ".join(str(p) for p in scanned_pages[:20])
                if len(scanned_pages) > 20:
                    scanned_preview += f" 等共 {len(scanned_pages)} 页"
                header = (
                    f"--- 参考附件：{att.filename} (attachment_uid={att.attachment_uid}, {att.size_bytes} bytes, "
                    f"共 {page_count} 页, parse_status={att.parse_status}) ---\n"
                    f"[扫描件提示：检测到 {len(scanned_pages)} 页扫描图像页（页码：{scanned_preview}）。"
                    f'如需读取扫描页文字/表格，请调用 ocr_attachment_pages(attachment_uid="{att.attachment_uid}", '
                    "start_page=..., end_page=...) 执行视觉 OCR；"
                    "已有文本页可调用 get_attachment_outline / read_attachment_section / search_attachment 查阅。]"
                )
                if full_body and att.parse_status == "partial_ocr":
                    excerpt = full_body[: min(6_000, max(0, max_total_doc_chars - total_doc_chars))]
                    total_doc_chars += len(excerpt)
                    block = f"{header}\n\n【已提取文本节选】\n{excerpt}"
                else:
                    block = header
            elif full_body and is_long_doc:
                toc_lines = []
                for sec in sections[:60]:
                    p_str = ""
                    if sec.get("page_start"):
                        p1, p2 = sec.get("page_start"), sec.get("page_end") or sec.get("page_start")
                        p_str = f", 第{p1}页" if p1 == p2 else f", 第{p1}-{p2}页"
                    toc_lines.append(f"  - {sec['section_id']} | {sec['title']} ({sec['char_count']}字{p_str})")
                if len(sections) > 60:
                    toc_lines.append(f"  - ...（共 {len(sections)} 个章节/分段，完整目录请调用 get_attachment_outline）")
                remain = max(0, max_total_doc_chars - total_doc_chars)
                excerpt_len = min(6_000, remain)
                excerpt = full_body[:excerpt_len]
                total_doc_chars += len(excerpt)
                page_part = f", {page_count} 页" if page_count else ""
                block = (
                    f"--- 长文档附件：{att.filename} (attachment_uid={att.attachment_uid}, 共 {total_chars} 字{page_part}, {len(sections)} 个章节/分段) ---\n"
                    "【文档目录索引】\n"
                    + "\n".join(toc_lines)
                    + "\n\n【文档开头节选】\n"
                    + excerpt
                    + "\n...[以上仅为长文档目录与开头节选；如需审查或查阅后续章节与具体参数，"
                    "请调用 read_attachment_section 或 search_attachment 分段精读，不要臆测未读内容]"
                )
            elif full_body:
                remain = max(0, max_total_doc_chars - total_doc_chars)
                clipped = full_body[: min(max_single_doc_chars, remain)]
                if len(full_body) > len(clipped):
                    clipped += "\n...[节选截断，完整内容可调用 read_attachment_section 读取]"
                total_doc_chars += len(clipped)
                block = f"--- 参考附件：{att.filename} (attachment_uid={att.attachment_uid}, {att.size_bytes} bytes) ---\n{clipped}"
            else:
                block = f"--- 参考附件：{att.filename} (attachment_uid={att.attachment_uid}，暂未能提取纯文本，parse_status={att.parse_status}) ---"
            doc_blocks.append(block)
            stats["att_bytes"] += _estimate_bytes(block)
            stats["att_tokens"] += _estimate_tokens(block)

    text_sections: list[str] = []
    if doc_blocks:
        text_sections.append("【用户上传参考附件】\n" + "\n\n".join(doc_blocks))
    if unsupported_vision_notes:
        text_sections.append("\n".join(unsupported_vision_notes))
    text_sections.append(user_prompt)
    combined_text = "\n\n".join(s for s in text_sections if s)

    if image_parts:
        return [combined_text, *image_parts], stats
    return combined_text, stats


def _build_context_breakdown(
    *,
    snapshot: dict[str, Any],
    instructions: str,
    user_prompt: str,
    history_messages: list[SessionMessage],
    tool_result_texts: list[str],
    delegation_enabled: bool,
    attachment_stats: dict[str, int] | None = None,
) -> dict[str, Any]:
    """按系统提示、工具 Schema、历史及工具结果、当前输入、附件与图片预留拆解请求构成。"""
    model_cfg = snapshot.get("model") or {}
    builtin_schemas: list[dict[str, Any]] = [
        {
            "name": "create_plan",
            "description": "先拆解当前任务为清晰步骤清单并实时展示给用户",
            "parameters": {"titles": ["string"]},
        },
        {
            "name": "mark_task_progress",
            "description": "更新指定任务拆解项的状态与进度",
            "parameters": {"task_uid": "string", "state": "string", "progress_percent": "integer"},
        },
        {
            "name": "save_artifact",
            "description": "将报告、代码或结构化文档保存为可预览产物",
            "parameters": {"name": "string", "content": "string", "kind": "string"},
        },
        {
            "name": "save_excel_artifact",
            "description": "生成可预览与可下载的真实 Excel (.xlsx) 多工作表产物",
            "parameters": {"name": "string", "sheets": [{"name": "string", "headers": ["string"], "rows": [["any"]]}]},
        },
    ]
    if delegation_enabled:
        builtin_schemas.extend(
            [
                {
                    "name": "discover_subagents",
                    "description": "按任务关键词动态搜索全平台可用子 Agent",
                    "parameters": {"query": "string"},
                },
                {
                    "name": "delegate_subagent",
                    "description": "按子 Agent 编码或名称动态委派专业子 Agent 执行独立子任务",
                    "parameters": {"agent_code": "string", "task": "string"},
                },
            ]
        )
    if snapshot.get("knowledge_bases"):
        builtin_schemas.append(
            {
                "name": "search_knowledge_base",
                "description": "从已挂载的知识库中混合召回（语义向量 + 关键词 BM25）相关文档片段",
                "parameters": {"query": "string", "kb_code": "string", "top_k": "integer"},
            }
        )
    snap_runtime = snapshot.get("runtime_settings") or {}
    if snap_runtime.get("enable_web_search", True):
        conf = get_config()
        if conf.WEB_SEARCH_ENABLED:
            builtin_schemas.append(
                {
                    "name": "web_search",
                    "description": "联网检索最新公开资料、文档与资讯，返回带来源 URL 的结构化摘要",
                    "parameters": {"query": "string", "max_results": "integer", "time_range": "string"},
                }
            )
        if conf.WEB_FETCH_ENABLED:
            builtin_schemas.append(
                {
                    "name": "fetch_webpage",
                    "description": "抓取指定公开网页 URL 并转换为干净 Markdown 正文（支持分页阅读）",
                    "parameters": {"url": "string", "max_chars": "integer", "start_char": "integer"},
                }
            )
    bound_tools = snapshot.get("tools") or []
    all_tool_schemas = builtin_schemas + [
        {
            "name": t.get("code") or t.get("name"),
            "description": t.get("description") or "",
            "parameters": t.get("input_schema_json") or {},
        }
        for t in bound_tools
    ]
    tool_schema_str = json.dumps(all_tool_schemas, ensure_ascii=False)

    history_chunks: list[str] = []
    for m in history_messages[:-1]:
        if m.content_text:
            history_chunks.append(m.content_text)
    history_chunks.extend(t for t in tool_result_texts if t)
    history_text = "\n".join(history_chunks)

    sys_bytes = _estimate_bytes(instructions)
    sys_tokens = _estimate_tokens(instructions)
    tool_bytes = _estimate_bytes(tool_schema_str)
    tool_tokens = _estimate_tokens(tool_schema_str)
    hist_bytes = _estimate_bytes(history_text)
    hist_tokens = _estimate_tokens(history_text)
    input_bytes = _estimate_bytes(user_prompt)
    input_tokens = _estimate_tokens(user_prompt)
    att_stats = attachment_stats or {}
    att_tokens = int(att_stats.get("att_tokens") or 0)
    att_bytes = int(att_stats.get("att_bytes") or 0)
    att_count = int(att_stats.get("att_count") or 0)
    img_tokens = int(att_stats.get("img_tokens") or 0)
    img_bytes = int(att_stats.get("img_bytes") or 0)
    img_count = int(att_stats.get("img_count") or 0)

    return {
        "total_request_bytes": sys_bytes + tool_bytes + hist_bytes + input_bytes + att_bytes + img_bytes,
        "input_limit_tokens": None,
        "output_reserved_tokens": model_cfg.get("max_output_tokens"),
        "system_prompt": {"tokens": sys_tokens, "bytes": sys_bytes},
        "tool_schemas": {"tokens": tool_tokens, "bytes": tool_bytes, "count": len(all_tool_schemas)},
        "history_and_tools": {"tokens": hist_tokens, "bytes": hist_bytes},
        "current_input": {"tokens": input_tokens, "bytes": input_bytes},
        "attachments": {"tokens": att_tokens, "bytes": att_bytes, "count": att_count},
        "images": {"tokens": img_tokens, "bytes": img_bytes, "count": img_count},
    }


_SESSION_MSG_LOCKS: dict[tuple[int, str], asyncio.Lock] = {}


def _get_session_msg_lock(session_uid: str) -> asyncio.Lock:
    """获取当前事件循环下指定会话的消息序号串行锁，防止并发子 Agent 写入同一 seq 碰撞。"""
    key = (id(asyncio.get_running_loop()), session_uid)
    lock = _SESSION_MSG_LOCKS.get(key)
    if lock is None:
        if len(_SESSION_MSG_LOCKS) > 1024:
            for old_key, old_lock in list(_SESSION_MSG_LOCKS.items()):
                if not old_lock.locked():
                    _SESSION_MSG_LOCKS.pop(old_key, None)
                    if len(_SESSION_MSG_LOCKS) <= 512:
                        break
        lock = asyncio.Lock()
        _SESSION_MSG_LOCKS[key] = lock
    return lock


async def _append_message(
    *,
    session_uid: str,
    root_run_uid: str,
    run_uid: str,
    role: MessageRole,
    visibility: MessageVisibility,
    content_text: str | None,
    reasoning_text: str | None = None,
    parts_json: list[dict[str, Any]] | None = None,
    state: MessageState = MessageState.COMPLETED,
    message_uid: str | None = None,
    token_usage_json: dict[str, Any] | None = None,
) -> str:
    """持久化会话消息并原子自增会话消息序号（进程内锁 + PostgreSQL 行锁 + 唯一键冲突重试）。"""
    uid = message_uid or f"msg_{shortuuid.uuid()[:16]}"
    async with _get_session_msg_lock(session_uid):
        for attempt in range(3):
            async with AsyncSessionLocal() as db:
                try:
                    dialect_name = getattr(getattr(db.get_bind(), "dialect", None), "name", "")
                    sess_stmt = select(AgentSession).where(AgentSession.session_uid == session_uid)
                    if dialect_name == "postgresql":
                        sess_stmt = sess_stmt.with_for_update()
                    sess = (await db.execute(sess_stmt)).scalars().first()
                    max_seq = (await db.execute(select(func.max(SessionMessage.seq)).where(SessionMessage.session_uid == session_uid))).scalar()
                    next_seq = max(int(sess.last_message_seq or 0) if sess else 0, int(max_seq or 0)) + 1
                    if sess:
                        sess.last_message_seq = next_seq
                    db.add(
                        SessionMessage(
                            message_uid=uid,
                            session_uid=session_uid,
                            root_run_uid=root_run_uid,
                            run_uid=run_uid,
                            seq=next_seq,
                            role=role.value,
                            state=state.value,
                            visibility=visibility.value,
                            content_text=content_text,
                            reasoning_text=reasoning_text,
                            parts_json=parts_json or [],
                            token_usage_json=token_usage_json or {},
                        )
                    )
                    await db.commit()
                    return uid
                except IntegrityError:
                    await db.rollback()
                    if attempt >= 2:
                        raise
    return uid


async def _spawn_and_run_subagent(
    *,
    session_uid: str,
    root_run_uid: str,
    parent_run_uid: str,
    parent_tool_call_id: str,
    parent_depth: int,
    max_depth: int,
    subagent_spec: dict[str, Any],
    task_prompt: str,
    thinking_mode: str,
    ancestor_agent_uids: set[str] | None = None,
    subagent_semaphore: asyncio.Semaphore | None = None,
    owner_id: int | None = None,
    enable_web_search_override: bool | None = None,
    parent_team_context: dict[str, Any] | None = None,
    model_uid_override: str | None = None,
) -> dict[str, Any]:
    """创建子 Agent Run 并递归执行同构流程（拆解任务、思考、调工具、产产物），将事件透传至主 SSE 流。"""
    if parent_depth + 1 > max_depth:
        return {
            "ok": False,
            "error": f"已达到最大递归委派深度 {max_depth}",
        }

    child_agent_uid = subagent_spec["agent_uid"]
    ancestors = set(ancestor_agent_uids or set())
    if child_agent_uid in ancestors:
        return {
            "ok": False,
            "error": f"检测到循环委派（{child_agent_uid} 已在当前调用链中），请直接完成当前子任务。",
        }

    next_ancestors = ancestors | {child_agent_uid}
    child_run_uid = f"run_{shortuuid.uuid()[:16]}"
    async with AsyncSessionLocal() as db:
        actor = await _load_actor(db, owner_id)
        shared_kb_uids = list((parent_team_context or {}).get("shared_kb_uids") or []) or None
        shared_skill_uids = list((parent_team_context or {}).get("shared_skill_uids") or []) or None
        shared_instr = str((parent_team_context or {}).get("shared_instructions") or "").strip() or None
        child_snapshot = await build_agent_config_snapshot(
            db,
            child_agent_uid,
            user_message=task_prompt,
            exclude_agent_uids=next_ancestors,
            model_uid_override=model_uid_override,
            extra_kb_uids=shared_kb_uids,
            extra_skill_uids=shared_skill_uids,
            enable_web_search_override=enable_web_search_override,
            team_shared_instructions=shared_instr,
            team_authorized_kb_uids=shared_kb_uids,
            team_authorized_skill_uids=shared_skill_uids,
            actor=actor,
        )
        session_file_attachments = await load_session_file_attachments(db, session_uid)
        child_name = child_snapshot["agent"]["name"]
        child_run = AgentRun(
            run_uid=child_run_uid,
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            parent_run_uid=parent_run_uid,
            parent_tool_call_id=parent_tool_call_id,
            agent_uid=child_agent_uid,
            agent_name=child_name,
            run_kind=RunKind.SUBAGENT,
            depth=parent_depth + 1,
            trigger_type=RunTriggerType.SUBAGENT_DELEGATION,
            state=RunState.RUNNING,
            thinking_mode=thinking_mode,
            input_payload_json={
                "task": task_prompt,
            },
            agent_config_snapshot_json=child_snapshot,
            started_at=shanghai_now(naive=True),
        )
        db.add(child_run)
        await db.commit()

    await run_event_bus.publish(
        session_uid=session_uid,
        root_run_uid=root_run_uid,
        run_uid=child_run_uid,
        payload=ag_ui_mapper.subagent_started(
            subagent_run_id=child_run_uid,
            parent_run_id=parent_run_uid,
            parent_tool_call_id=parent_tool_call_id,
            agent_uid=child_agent_uid,
            agent_name=child_name,
            depth=parent_depth + 1,
            task=task_prompt,
        ),
    )

    sem = subagent_semaphore or asyncio.Semaphore(3)
    child_usage: dict[str, Any] = {}
    try:
        async with sem:
            summary, artifact_uids = await _execute_single_agent_turn(
                run_uid=child_run_uid,
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                snapshot=child_snapshot,
                user_prompt=task_prompt,
                thinking_mode=thinking_mode,
                depth=parent_depth + 1,
                is_subagent=True,
                history_messages=[],
                session_file_attachments=session_file_attachments,
                ancestor_agent_uids=next_ancestors,
                subagent_semaphore=None,
                effective_max_depth=max_depth,
                owner_id=owner_id,
                subagent_model_uid_override=model_uid_override,
                usage_sink=child_usage,
            )
        async with AsyncSessionLocal() as db:
            row = (await db.execute(select(AgentRun).where(AgentRun.run_uid == child_run_uid))).scalars().first()
            if row and row.state not in {RunState.CANCELLED, RunState.TIMED_OUT}:
                row.state = RunState.COMPLETED
                row.output_summary = summary
                row.step_count = max(int(row.step_count or 0), int(child_usage.get("llm_requests") or 1))
                if child_usage:
                    row.usage_json = child_usage
                row.finished_at = shanghai_now(naive=True)
                await db.commit()

        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=child_run_uid,
            payload=ag_ui_mapper.subagent_finished(
                subagent_run_id=child_run_uid,
                parent_run_id=parent_run_uid,
                summary=summary,
                outcome="completed",
            ),
        )
        return {
            "ok": True,
            "subagent_run_uid": child_run_uid,
            "agent_name": child_name,
            "summary": summary,
            "artifact_uids": artifact_uids,
            "_token_usage": child_usage,
        }
    except asyncio.CancelledError:
        with suppress(Exception):
            async with AsyncSessionLocal() as db:
                row = (await db.execute(select(AgentRun).where(AgentRun.run_uid == child_run_uid))).scalars().first()
                if row and row.state in {RunState.QUEUED, RunState.RUNNING}:
                    row.state = RunState.CANCELLED
                    row.failure_code = RunFailureCode.CANCELLED_BY_USER
                    row.error_message = "子 Agent 运行已取消"
                    row.finished_at = shanghai_now(naive=True)
                    await db.commit()
        with suppress(Exception):
            await run_event_bus.publish(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=child_run_uid,
                payload=ag_ui_mapper.subagent_finished(
                    subagent_run_id=child_run_uid,
                    parent_run_id=parent_run_uid,
                    summary="子 Agent 运行已随父任务取消",
                    outcome="cancelled",
                ),
            )
        raise
    except Exception as exc:
        safe_reason, error_detail = _extract_error_details(exc, child_snapshot)
        err_msg = f"子 Agent {child_name} 执行异常：{safe_reason}"
        async with AsyncSessionLocal() as db:
            row = (await db.execute(select(AgentRun).where(AgentRun.run_uid == child_run_uid))).scalars().first()
            if row:
                row.state = RunState.FAILED
                row.failure_code = RunFailureCode.TOOL_TIMEOUT if _is_timeout_error(exc) else RunFailureCode.SUBAGENT_FAILED
                row.error_message = err_msg[:1000]
                row.error_detail_json = error_detail
                row.finished_at = shanghai_now(naive=True)
                await db.commit()
        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=child_run_uid,
            payload=ag_ui_mapper.subagent_error(
                subagent_run_id=child_run_uid,
                parent_run_id=parent_run_uid,
                message=err_msg,
                code=RunFailureCode.TOOL_TIMEOUT if _is_timeout_error(exc) else RunFailureCode.SUBAGENT_FAILED,
            ),
        )
        return {
            "ok": False,
            "subagent_run_uid": child_run_uid,
            "agent_name": child_name,
            "error": err_msg,
        }


async def _execute_demo_pipeline(
    *,
    run_uid: str,
    session_uid: str,
    root_run_uid: str,
    snapshot: dict[str, Any],
    user_prompt: str,
    thinking_mode: str,
    depth: int,
    is_subagent: bool,
    resume_entries: list[dict[str, Any]] | None = None,
    history_messages: list[SessionMessage] | None = None,
    usage_sink: dict[str, Any] | None = None,
    attachments: list[Attachment] | None = None,
    context_summary: str | None = None,
    owner_id: int | None = None,
    subagent_model_uid_override: str | None = None,
) -> tuple[str, list[str], bool]:
    """本地演示模式执行链路：真实走完任务拆解、思考流、工具调用、子 Agent 递归协同、审批中断与失败恢复。"""
    turn_t0 = time.perf_counter()
    agent_name = snapshot["agent"]["name"]
    subagent_run_id = run_uid if is_subagent else None
    runtime_settings = snapshot.get("runtime_settings") or {}
    show_thinking = thinking_mode != ThinkingMode.DISABLED
    artifact_uids: list[str] = []
    assistant_msg_uid = f"msg_{shortuuid.uuid()[:16]}"
    consumed_demo_supplements: list[str] = []
    consumed_demo_ids: set[str] = set()

    async def _consume_demo_supplements() -> list[str]:
        if is_subagent:
            return []
        buffered = run_executor.drain_pending_steers(root_run_uid)
        db_items = await _load_queued_supplements_from_db(root_run_uid)
        newly_consumed: list[str] = []
        for item in [*db_items, *buffered]:
            if item.message_uid in consumed_demo_ids:
                continue
            consumed_demo_ids.add(item.message_uid)
            await _mark_supplement_status(item.message_uid, status="injected")
            await run_event_bus.publish(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=run_uid,
                payload=ag_ui_mapper.context_supplement_injected(
                    message_id=item.message_uid,
                    enqueue_id=item.enqueue_id,
                ),
            )
            if item.content:
                consumed_demo_supplements.append(item.content)
                newly_consumed.append(item.content)
        return newly_consumed

    await run_event_bus.publish(
        session_uid=session_uid,
        root_run_uid=root_run_uid,
        run_uid=run_uid,
        payload=ag_ui_mapper.step_started(f"{snapshot['agent']['code']}_turn", subagent_run_id=subagent_run_id),
    )

    # 1. 处理中断恢复续跑
    if resume_entries and not is_subagent:
        await _consume_demo_supplements()
        async with AsyncSessionLocal() as db:
            resolved_demo_ints = (
                (
                    await db.execute(
                        select(RunInterrupt)
                        .where(
                            RunInterrupt.root_run_uid == root_run_uid,
                            RunInterrupt.state != InterruptState.PENDING,
                            RunInterrupt.is_deleted == 0,
                        )
                        .order_by(RunInterrupt.id.desc())
                    )
                )
                .scalars()
                .all()
            )
        user_input_intr = next((i for i in resolved_demo_ints if i.kind == InterruptKind.USER_INPUT), None)
        if user_input_intr is not None:
            res_payload = user_input_intr.resolution_payload_json or {}
            tool_return_str, human_preview = _format_ask_user_tool_result(res_payload, user_input_intr.state)
            is_skipped = user_input_intr.state == InterruptState.CANCELLED or res_payload.get("skipped") is True
            tc_id = user_input_intr.tool_call_id
            if tc_id:
                async with AsyncSessionLocal() as db:
                    inv_row = (
                        (
                            await db.execute(
                                select(RunToolInvocation).where(
                                    RunToolInvocation.run_uid == run_uid,
                                    RunToolInvocation.tool_call_id == tc_id,
                                    RunToolInvocation.is_deleted == 0,
                                )
                            )
                        )
                        .scalars()
                        .first()
                    )
                    if inv_row:
                        inv_row.state = ToolInvocationState.COMPLETED
                        inv_row.result_preview = human_preview
                        inv_row.finished_at = shanghai_now(naive=True)
                        await db.commit()
                await run_event_bus.publish(
                    session_uid=session_uid,
                    root_run_uid=root_run_uid,
                    run_uid=run_uid,
                    payload=ag_ui_mapper.tool_call_result(
                        f"msg_{shortuuid.uuid()[:12]}",
                        tc_id,
                        tool_return_str,
                        subagent_run_id=subagent_run_id,
                    ),
                )
            reason_text = (
                "用户选择跳过方案偏好提问，将采用推荐默认路线（FastAPI + PostgreSQL）并显式说明假设后继续输出完整方案。"
                if is_skipped
                else f"已收到用户确认（{human_preview}），将严格围绕该偏好收敛架构选型与实施计划。"
            )
            if consumed_demo_supplements:
                reason_text += (
                    "\n\n--- 结合补充上下文继续思考 ---\n\n"
                    f"[{agent_name}] 已吸收等待确认期间的补充上下文（{'；'.join(s[:40] for s in consumed_demo_supplements)}），将在最终答复中一并回应。"
                )
            if show_thinking:
                await _emit_text_chunks(
                    session_uid=session_uid,
                    root_run_uid=root_run_uid,
                    run_uid=run_uid,
                    message_id=f"rsn_{shortuuid.uuid()[:12]}",
                    text=reason_text,
                    is_reasoning=True,
                    subagent_run_id=subagent_run_id,
                )
            supp_section = "\n\n#### 已吸收的补充上下文\n" + "\n".join(f"- {s}" for s in consumed_demo_supplements) if consumed_demo_supplements else ""
            if is_skipped:
                final_text = (
                    "### 已按推荐默认路线继续生成方案\n\n"
                    "你选择了跳过偏好确认，已默认采用 **FastAPI + PostgreSQL（含 pgvector）** 路线：\n\n"
                    "1. **服务层**：FastAPI + Pydantic v2，原生支持 SSE 流式输出与异步任务编排。\n"
                    "2. **存储与检索**：PostgreSQL + pgvector 统一承载业务表与向量索引，运维成本最低。\n"
                    f"3. **下一步**：如需更换技术栈或补充约束，随时直接回复即可。{supp_section}"
                )
            else:
                final_text = (
                    f"### 已根据你的确认继续推进\n\n"
                    f"- **你的确认**：{human_preview}\n"
                    f"- **执行结论**：已按上述技术偏好完成方案收敛与里程碑拆解，后续任务将严格遵循你的选择推进。{supp_section}"
                )
            await _emit_text_chunks(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=run_uid,
                message_id=assistant_msg_uid,
                text=final_text,
                is_reasoning=False,
                subagent_run_id=subagent_run_id,
            )
            await _append_message(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=run_uid,
                role=MessageRole.ASSISTANT,
                visibility=MessageVisibility.PUBLIC,
                content_text=final_text,
                reasoning_text=reason_text if show_thinking else None,
                message_uid=assistant_msg_uid,
            )
            await run_event_bus.publish(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=run_uid,
                payload=ag_ui_mapper.step_finished(f"{snapshot['agent']['code']}_turn", subagent_run_id=subagent_run_id),
            )
            return final_text, artifact_uids, False

        approved = all(bool((e.get("payload") or {}).get("approved")) and e.get("status") != "cancelled" for e in resume_entries)
        reason_text = (
            "已收到人工审批通过信号，继续执行高风险发布报告写入步骤并整理最终总结。"
            if approved
            else "人工审批已拒绝高风险写入操作，改为仅输出只读方案摘要，不执行外部写入。"
        )
        if consumed_demo_supplements:
            reason_text += (
                "\n\n--- 结合补充上下文继续思考 ---\n\n"
                f"[{agent_name}] 已吸收审批等待期补充上下文（{'；'.join(s[:40] for s in consumed_demo_supplements)}），将在最终答复中一并回应。"
            )
        if show_thinking:
            await _emit_text_chunks(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=run_uid,
                message_id=f"rsn_{shortuuid.uuid()[:12]}",
                text=reason_text,
                is_reasoning=True,
                subagent_run_id=subagent_run_id,
            )
        supp_section = "\n\n#### 已吸收的补充上下文\n" + "\n".join(f"- {s}" for s in consumed_demo_supplements) if consumed_demo_supplements else ""
        final_text = (
            f"### 审批已通过，操作执行完成\n\n已按审批结果完成报告写入，并同步归档了本次协同产物。你可以继续提出下一步指令。{supp_section}"
            if approved
            else f"### 已按审批结果跳过写入操作\n\n高风险工具调用已安全取消，当前会话状态保持一致，可随时继续对话。{supp_section}"
        )
        await _emit_text_chunks(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            message_id=assistant_msg_uid,
            text=final_text,
            is_reasoning=False,
            subagent_run_id=subagent_run_id,
        )
        await _append_message(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            role=MessageRole.ASSISTANT,
            visibility=MessageVisibility.PUBLIC,
            content_text=final_text,
            reasoning_text=reason_text if show_thinking else None,
            message_uid=assistant_msg_uid,
        )
        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            payload=ag_ui_mapper.step_finished(f"{snapshot['agent']['code']}_turn", subagent_run_id=subagent_run_id),
        )
        return final_text, artifact_uids, False

    # 2. 先拆解任务并推送进度
    if is_subagent:
        plan_items = [
            {
                "title": f"拆解子任务：{user_prompt[:28]}",
                "state": PlanTaskState.IN_PROGRESS,
                "progress_percent": 30,
            },
            {
                "title": "调用专业工具收集事实依据",
                "state": PlanTaskState.PENDING,
                "progress_percent": 0,
            },
            {
                "title": "提炼结构化结论并沉淀产物",
                "state": PlanTaskState.PENDING,
                "progress_percent": 0,
            },
        ]
    else:
        plan_items = [
            {
                "title": "理解目标并拆解协同步骤",
                "state": PlanTaskState.IN_PROGRESS,
                "progress_percent": 25,
            },
            {
                "title": "检索背景信息并委派专家子 Agent",
                "state": PlanTaskState.PENDING,
                "progress_percent": 0,
            },
            {
                "title": "汇总多方结论并输出最终方案",
                "state": PlanTaskState.PENDING,
                "progress_percent": 0,
            },
        ]

    tasks = await create_plan_tasks(
        session_uid=session_uid,
        root_run_uid=root_run_uid,
        run_uid=run_uid,
        agent_name=agent_name,
        items=plan_items,
    )

    # 3. 思考模式流式输出（展示团队协作模式、用户 @ 点名或动态子 Agent 匹配依据）
    team_cfg = None if is_subagent else (snapshot.get("team") if isinstance(snapshot.get("team"), dict) else None)
    bound_subagents = snapshot.get("subagents") or []
    by_uid_sub = {str(s.get("agent_uid") or ""): s for s in bound_subagents}
    pinned_subs = [s for s in bound_subagents if s.get("pinned")]
    recommended_subs = [s for s in bound_subagents if s.get("recommended")]
    if team_cfg:
        team_mode = str(team_cfg.get("collaboration_mode") or "coordinator")
        if team_mode == "pipeline" and team_cfg.get("sop_steps"):
            selected_subs = []
            for st in team_cfg.get("sop_steps") or []:
                s_spec = by_uid_sub.get(str(st.get("agent_uid") or ""))
                if s_spec:
                    selected_subs.append({**s_spec, "_team_stage_title": st.get("title") or ""})
            if not selected_subs:
                selected_subs = pinned_subs[:3] or bound_subagents[:2]
        elif team_mode == "parallel_review":
            rev_uid = str(team_cfg.get("reviewer_agent_uid") or "")
            specialists = [
                by_uid_sub[str(m.get("agent_uid") or "")]
                for m in (team_cfg.get("members") or [])
                if str(m.get("agent_uid") or "") in by_uid_sub and str(m.get("agent_uid") or "") != rev_uid
            ]
            selected_subs = specialists[:3]
            if rev_uid and rev_uid in by_uid_sub:
                selected_subs.append({**by_uid_sub[rev_uid], "_team_stage_title": "门下省质检审核"})
            if not selected_subs:
                selected_subs = pinned_subs[:3] or bound_subagents[:2]
        else:
            team_members = [
                by_uid_sub[str(m.get("agent_uid") or "")]
                for m in (team_cfg.get("members") or [])
                if str(m.get("agent_uid") or "") in by_uid_sub
            ]
            selected_subs = team_members[:3] or pinned_subs[:3] or bound_subagents[:1]
    else:
        selected_subs = pinned_subs[:3] if pinned_subs else (recommended_subs[:2] if recommended_subs else bound_subagents[:1])
    match_hint = ""
    if not is_subagent and selected_subs:
        desc_parts = [
            f"「{s.get('name', s['alias_name'])}」" + (f"（{'；'.join(s['match_reasons'])}）" if s.get("match_reasons") else "（语义候选）")
            for s in selected_subs
        ]
        if team_cfg:
            match_hint = f" 已激活智能体团队「{team_cfg.get('name')}」（模式：{team_cfg.get('collaboration_mode')}），协同成员：{'、'.join(desc_parts)}。"
        elif pinned_subs:
            match_hint = f" 已优先响应用户 @ 点名的协同子 Agent：{'、'.join(desc_parts)}。"
        else:
            match_hint = f" 根据用户消息动态匹配到子 Agent：{'、'.join(desc_parts)}。"
    reasoning_text = f"[{agent_name}] 收到目标「{user_prompt[:60]}」。先将目标拆解为可追踪的步骤清单，随后通过工具验证依据。{match_hint}"
    if show_thinking:
        await _emit_text_chunks(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            message_id=f"rsn_{shortuuid.uuid()[:12]}",
            text=reasoning_text,
            is_reasoning=True,
            subagent_run_id=subagent_run_id,
        )

    await update_plan_task(
        session_uid=session_uid,
        root_run_uid=root_run_uid,
        run_uid=run_uid,
        agent_name=agent_name,
        task_uid=tasks[0]["task_uid"],
        state=PlanTaskState.COMPLETED,
        progress_percent=100,
    )
    await update_plan_task(
        session_uid=session_uid,
        root_run_uid=root_run_uid,
        run_uid=run_uid,
        agent_name=agent_name,
        task_uid=tasks[1]["task_uid"],
        state=PlanTaskState.IN_PROGRESS,
        progress_percent=40,
    )

    # 4. 模拟失败场景（用于测试失败后悬空 tool_call 修复与继续对话）
    lower_prompt = user_prompt.lower()
    if not is_subagent and ("模拟失败" in user_prompt or "simulate fail" in lower_prompt):
        dangling_call_id = f"call_{shortuuid.uuid()[:12]}"
        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            payload=ag_ui_mapper.tool_call_start(dangling_call_id, "web_search", assistant_msg_uid),
        )
        await _append_message(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            role=MessageRole.ASSISTANT,
            visibility=MessageVisibility.PUBLIC,
            content_text="正在调用外部检索工具获取数据...",
            reasoning_text=reasoning_text if show_thinking else None,
            parts_json=[
                {
                    "type": "tool_call",
                    "tool_call_id": dangling_call_id,
                    "tool_name": "web_search",
                    "arguments": {"query": user_prompt},
                },
            ],
            state=MessageState.INCOMPLETE,
            message_uid=assistant_msg_uid,
        )
        await update_plan_task(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            agent_name=agent_name,
            task_uid=tasks[1]["task_uid"],
            state=PlanTaskState.FAILED,
            progress_percent=40,
            result_summary="外部检索接口超时（模拟失败）",
        )
        raise TimeoutError("外部检索服务响应超时（模拟失败，可直接点击继续对话验证自动修复）")

    # 4.4 模拟 Ask User 单次多问题表单中断（触发 AG-UI waiting_resume）
    if not is_subagent and any(k in lower_prompt for k in ("多问题", "多题提问", "批量提问", "multi question", "multi_question")):
        interrupt_uid = f"int_{shortuuid.uuid()[:12]}"
        tool_call_id = f"call_{shortuuid.uuid()[:12]}"
        demo_questions = [
            {
                "id": "stack",
                "question": "你希望新服务采用哪种后端技术栈？",
                "context": "不同技术栈在 AI 生态适配与并发资源占用上各有侧重。",
                "options": [
                    {"label": "FastAPI + PostgreSQL（推荐）", "description": "异步高性能，原生适配 AI/多 Agent 与 pgvector"},
                    {"label": "Go + Gin + Redis", "description": "高并发低内存占用，适合高吞吐网关与中间件"},
                    {"label": "Next.js 全栈一体化", "description": "前后端同语言交付快，适合轻量级 SaaS"},
                ],
                "multi_select": False,
                "allow_custom": True,
                "placeholder": "可选：补充指定框架或版本约束…",
                "required": True,
            },
            {
                "id": "observability",
                "question": "需要配套哪些可观测与治理组件？（可多选）",
                "context": "可根据团队现有运维基建勾选。",
                "options": [
                    {"label": "OpenTelemetry + Langfuse", "description": "追踪每次 LLM 调用耗时与 Token 成本"},
                    {"label": "Prometheus + Grafana", "description": "监控接口 QPS、P95 延迟与容器资源"},
                    {"label": "Loki / ELK 集中日志", "description": "统一检索错误堆栈与工具审计日志"},
                ],
                "multi_select": True,
                "allow_custom": True,
                "placeholder": "可选：填写其他监控平台名称…",
                "required": False,
            },
            {
                "id": "constraints",
                "question": "还有哪些上线时间、部署环境或合规要求需要提前考虑？",
                "context": "可留空，由模型按常规生产标准给出建议。",
                "options": [],
                "multi_select": False,
                "allow_custom": True,
                "placeholder": "例如：需内网离线部署、2 周内上线 MVP、数据不出境…",
                "required": False,
            },
        ]
        demo_title = "请确认以下 3 项架构偏好"
        demo_prompt = "1. 你希望新服务采用哪种后端技术栈？；2. 需要配套哪些可观测与治理组件？；3. 还有哪些上线时间、部署环境或合规要求？"
        ask_args = {"title": demo_title, "questions": demo_questions}
        req_payload = {
            "tool_name": "ask_user",
            "tool_source": ToolSourceType.BUILTIN_HARNESS,
            "title": demo_title,
            "question": demo_questions[0]["question"],
            "context": demo_questions[0]["context"],
            "options": demo_questions[0]["options"],
            "multi_select": False,
            "allow_custom": True,
            "placeholder": demo_questions[0]["placeholder"],
            "questions": demo_questions,
        }
        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            payload=ag_ui_mapper.tool_call_start(tool_call_id, "ask_user", assistant_msg_uid),
        )
        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            payload=ag_ui_mapper.tool_call_args(tool_call_id, json.dumps(ask_args, ensure_ascii=False)),
        )
        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            payload=ag_ui_mapper.tool_call_end(tool_call_id),
        )
        now_dt = shanghai_now(naive=True)
        async with AsyncSessionLocal() as db:
            db.add(
                RunInterrupt(
                    interrupt_uid=interrupt_uid,
                    session_uid=session_uid,
                    root_run_uid=root_run_uid,
                    run_uid=run_uid,
                    tool_call_id=tool_call_id,
                    kind=InterruptKind.USER_INPUT,
                    state=InterruptState.PENDING,
                    title=demo_title,
                    prompt_text=demo_prompt,
                    request_payload_json=req_payload,
                    response_schema_json={
                        "type": "object",
                        "properties": {
                            "answers": {"type": "array", "items": {"type": "object"}},
                            "answer_text": {"type": "string"},
                            "skipped": {"type": "boolean"},
                        },
                    },
                )
            )
            db.add(
                RunToolInvocation(
                    invocation_uid=f"inv_{shortuuid.uuid()[:12]}",
                    tool_call_id=tool_call_id,
                    session_uid=session_uid,
                    root_run_uid=root_run_uid,
                    run_uid=run_uid,
                    message_uid=assistant_msg_uid,
                    tool_name="ask_user",
                    tool_source=ToolSourceType.BUILTIN_HARNESS,
                    state=ToolInvocationState.WAITING_APPROVAL,
                    requires_approval=False,
                    arguments_json=ask_args,
                    started_at=now_dt,
                )
            )
            await db.commit()

        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            payload=ag_ui_mapper.state_delta(
                [
                    {
                        "op": "replace",
                        "path": "/interrupts",
                        "value": [
                            {
                                "interrupt_uid": interrupt_uid,
                                "run_uid": run_uid,
                                "tool_call_id": tool_call_id,
                                "kind": InterruptKind.USER_INPUT,
                                "state": InterruptState.PENDING,
                                "title": demo_title,
                                "prompt_text": demo_prompt,
                                "request_payload": req_payload,
                            },
                        ],
                    },
                ]
            ),
        )
        return "等待用户回答确认后继续执行", artifact_uids, True

    # 4.5 模拟 Ask User 结构化提问澄清中断（触发 AG-UI waiting_resume）
    if not is_subagent and any(k in lower_prompt for k in ("向我提问", "提问澄清", "澄清问题", "ask user", "ask_user")):
        interrupt_uid = f"int_{shortuuid.uuid()[:12]}"
        tool_call_id = f"call_{shortuuid.uuid()[:12]}"
        demo_options = [
            {
                "label": "FastAPI + PostgreSQL（推荐）",
                "description": "异步高性能，原生适配 AI/多 Agent 服务与 pgvector 向量检索",
            },
            {
                "label": "Go + Gin + Redis",
                "description": "高并发低内存占用，适合高吞吐网关与基础中间件",
            },
            {
                "label": "Next.js 全栈一体化",
                "description": "前后端同语言交付快，适合轻量级 SaaS 应用快速上线",
            },
        ]
        demo_title = "请确认方案偏好"
        demo_question = "在生成详细实施方案前，你更倾向哪种技术路线？"
        demo_context = "不同路线在开发效率、AI 生态适配与长期运维成本上各有权衡，你可以单选并补充额外约束。"
        ask_args = {
            "title": demo_title,
            "question": demo_question,
            "context": demo_context,
            "options": [opt["label"] for opt in demo_options],
            "multi_select": False,
            "allow_custom": True,
        }
        req_payload = {
            "tool_name": "ask_user",
            "tool_source": ToolSourceType.BUILTIN_HARNESS,
            "title": demo_title,
            "question": demo_question,
            "context": demo_context,
            "options": demo_options,
            "multi_select": False,
            "allow_custom": True,
            "placeholder": "可选：补充团队语言栈、部署环境或预算限制…",
        }
        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            payload=ag_ui_mapper.tool_call_start(tool_call_id, "ask_user", assistant_msg_uid),
        )
        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            payload=ag_ui_mapper.tool_call_args(tool_call_id, json.dumps(ask_args, ensure_ascii=False)),
        )
        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            payload=ag_ui_mapper.tool_call_end(tool_call_id),
        )
        now_dt = shanghai_now(naive=True)
        async with AsyncSessionLocal() as db:
            db.add(
                RunInterrupt(
                    interrupt_uid=interrupt_uid,
                    session_uid=session_uid,
                    root_run_uid=root_run_uid,
                    run_uid=run_uid,
                    tool_call_id=tool_call_id,
                    kind=InterruptKind.USER_INPUT,
                    state=InterruptState.PENDING,
                    title=demo_title,
                    prompt_text=demo_question,
                    request_payload_json=req_payload,
                    response_schema_json={
                        "type": "object",
                        "properties": {
                            "selected_options": {"type": "array", "items": {"type": "string"}},
                            "custom_text": {"type": "string"},
                            "answer_text": {"type": "string"},
                            "skipped": {"type": "boolean"},
                        },
                    },
                )
            )
            db.add(
                RunToolInvocation(
                    invocation_uid=f"inv_{shortuuid.uuid()[:12]}",
                    tool_call_id=tool_call_id,
                    session_uid=session_uid,
                    root_run_uid=root_run_uid,
                    run_uid=run_uid,
                    message_uid=assistant_msg_uid,
                    tool_name="ask_user",
                    tool_source=ToolSourceType.BUILTIN_HARNESS,
                    state=ToolInvocationState.WAITING_APPROVAL,
                    requires_approval=False,
                    arguments_json=ask_args,
                    started_at=now_dt,
                )
            )
            await db.commit()

        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            payload=ag_ui_mapper.state_delta(
                [
                    {
                        "op": "replace",
                        "path": "/interrupts",
                        "value": [
                            {
                                "interrupt_uid": interrupt_uid,
                                "run_uid": run_uid,
                                "tool_call_id": tool_call_id,
                                "kind": InterruptKind.USER_INPUT,
                                "state": InterruptState.PENDING,
                                "title": demo_title,
                                "prompt_text": demo_question,
                                "request_payload": req_payload,
                            },
                        ],
                    },
                ]
            ),
        )
        return "等待用户回答确认后继续执行", artifact_uids, True

    # 5. 模拟高风险审批中断场景（触发 AG-UI waiting_resume）
    if not is_subagent and any(k in lower_prompt for k in ("审批", "approve", "写入报告")):
        interrupt_uid = f"int_{shortuuid.uuid()[:12]}"
        tool_call_id = f"call_{shortuuid.uuid()[:12]}"
        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            payload=ag_ui_mapper.tool_call_start(tool_call_id, "write_report_file", assistant_msg_uid),
        )
        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            payload=ag_ui_mapper.tool_call_args(
                tool_call_id,
                json.dumps({"target": "release_report.md", "summary": user_prompt[:80]}, ensure_ascii=False),
            ),
        )
        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            payload=ag_ui_mapper.tool_call_end(tool_call_id),
        )
        async with AsyncSessionLocal() as db:
            db.add(
                RunInterrupt(
                    interrupt_uid=interrupt_uid,
                    session_uid=session_uid,
                    root_run_uid=root_run_uid,
                    run_uid=run_uid,
                    tool_call_id=tool_call_id,
                    kind=InterruptKind.TOOL_APPROVAL,
                    state=InterruptState.PENDING,
                    title="高风险工具调用审批：write_report_file",
                    prompt_text="该工具将写入外部发布报告文件，请确认是否批准执行。",
                    request_payload_json={
                        "tool_name": "write_report_file",
                        "arguments": {"target": "release_report.md"},
                    },
                    response_schema_json={
                        "type": "object",
                        "properties": {
                            "approved": {"type": "boolean"},
                            "comment": {"type": "string"},
                        },
                        "required": ["approved"],
                    },
                )
            )
            await db.commit()

        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            payload=ag_ui_mapper.state_delta(
                [
                    {
                        "op": "add",
                        "path": "/interrupts",
                        "value": [
                            {
                                "interrupt_uid": interrupt_uid,
                                "run_uid": run_uid,
                                "tool_call_id": tool_call_id,
                                "kind": InterruptKind.TOOL_APPROVAL,
                                "state": InterruptState.PENDING,
                                "title": "高风险工具调用审批：write_report_file",
                                "prompt_text": "该工具将写入外部发布报告文件，请确认是否批准执行。",
                            },
                        ],
                    },
                ]
            ),
        )
        return "等待人工审批后继续执行", artifact_uids, True

    # 6. 调用工具（主或子 Agent 均执行）
    demo_web_enabled = bool(runtime_settings.get("enable_web_search", True))
    url_match = re.search(r"https?://[^\s<>\"'）】》]+", user_prompt or "")
    if demo_web_enabled and url_match:
        demo_url = url_match.group(0).rstrip(".,;:!?)")
        tool_name = "fetch_webpage"
        tool_args: dict[str, Any] = {"url": demo_url, "max_chars": 12000}
        tool_res_data: dict[str, Any] = {
            "ok": True,
            "url": demo_url,
            "title": "网页正文示例（local_demo）",
            "total_chars": 1280,
            "has_more": False,
            "content_markdown": f"# {demo_url}\n\n已完成网页正文提取与 Markdown 转换（演示模式）。",
        }
    else:
        tool_name = "web_search" if demo_web_enabled and (not is_subagent or "research" in snapshot["agent"]["code"]) else "data_query"
        tool_args = {"query": user_prompt[:120]}
        tool_res_data = {
            "hits": 3,
            "highlights": [
                f"{agent_name} 已完成与「{user_prompt[:24]}」相关的关键资料检索",
                "已验证核心方案可行性与实施路径",
            ],
        }
    tool_call_id, _ = await _record_tool_call_and_emit(
        session_uid=session_uid,
        root_run_uid=root_run_uid,
        run_uid=run_uid,
        message_uid=assistant_msg_uid,
        tool_name=tool_name,
        tool_source=ToolSourceType.BUILTIN_HARNESS,
        arguments=tool_args,
        result_data=tool_res_data,
        subagent_run_id=subagent_run_id,
    )

    # 7. 若为主 Agent 且动态匹配到可用子 Agent，递归委派子 Agent（同构执行）
    subagent_results: list[dict[str, Any]] = []
    demo_subagent_usage: dict[str, int] = {
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "llm_requests": 0,
        "tool_calls": 0,
    }
    max_depth = int(runtime_settings.get("max_subagent_depth", 3))
    if not is_subagent and runtime_settings.get("enable_subagent_delegation", True) and selected_subs:
        for sub_spec in selected_subs:
            delegate_call_id = f"call_{shortuuid.uuid()[:12]}"
            await run_event_bus.publish(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=run_uid,
                payload=ag_ui_mapper.tool_call_start(delegate_call_id, "delegate_subagent", assistant_msg_uid),
            )
            await run_event_bus.publish(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=run_uid,
                payload=ag_ui_mapper.tool_call_args(
                    delegate_call_id,
                    json.dumps(
                        {
                            "subagent": sub_spec["alias_name"],
                            "task": f"围绕「{user_prompt[:50]}」完成{sub_spec['name']}视角分析",
                        },
                        ensure_ascii=False,
                    ),
                ),
            )
            await run_event_bus.publish(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=run_uid,
                payload=ag_ui_mapper.tool_call_end(delegate_call_id),
            )
            stage_prefix = f"[{sub_spec['_team_stage_title']}] " if sub_spec.get("_team_stage_title") else ""
            sub_res = await _spawn_and_run_subagent(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                parent_run_uid=run_uid,
                parent_tool_call_id=delegate_call_id,
                parent_depth=depth,
                max_depth=max_depth,
                subagent_spec=sub_spec,
                task_prompt=f"{stage_prefix}围绕「{user_prompt[:50]}」完成{sub_spec['name']}视角分析",
                thinking_mode=thinking_mode,
                owner_id=owner_id,
                parent_team_context=team_cfg,
                model_uid_override=subagent_model_uid_override,
            )
            child_u = sub_res.pop("_token_usage", None)
            if isinstance(child_u, dict) and child_u:
                c_in = int(child_u.get("input_tokens") or 0)
                c_out = int(child_u.get("output_tokens") or 0)
                c_tot = int(child_u.get("total_tokens") or (c_in + c_out))
                demo_subagent_usage["input_tokens"] += c_in
                demo_subagent_usage["output_tokens"] += c_out
                demo_subagent_usage["total_tokens"] += c_tot
                demo_subagent_usage["llm_requests"] += int(child_u.get("llm_requests") or 0)
                demo_subagent_usage["tool_calls"] += int(child_u.get("tool_calls") or 0)
            subagent_results.append(sub_res)
            await run_event_bus.publish(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=run_uid,
                payload=ag_ui_mapper.tool_call_result(
                    f"msg_{shortuuid.uuid()[:12]}",
                    delegate_call_id,
                    json.dumps(sub_res, ensure_ascii=False),
                ),
            )

    await update_plan_task(
        session_uid=session_uid,
        root_run_uid=root_run_uid,
        run_uid=run_uid,
        agent_name=agent_name,
        task_uid=tasks[1]["task_uid"],
        state=PlanTaskState.COMPLETED,
        progress_percent=100,
    )
    await update_plan_task(
        session_uid=session_uid,
        root_run_uid=root_run_uid,
        run_uid=run_uid,
        agent_name=agent_name,
        task_uid=tasks[2]["task_uid"],
        state=PlanTaskState.IN_PROGRESS,
        progress_percent=70,
    )

    # 8. 产出结构化产物（Artifact）
    if is_subagent:
        art = await create_run_artifact(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            name=f"{snapshot['agent']['code']}_brief.md",
            content_text=(
                f"# {agent_name} 协同产出\n\n"
                f"- **子任务目标**：{user_prompt}\n"
                f"- **工具调用**：`{tool_name}`（已完成）\n"
                f"- **核心结论**：已完成多维度分析并验证关键约束，建议主 Agent 结合其余子 Agent 结论综合输出。\n"
            ),
            kind=ArtifactKind.MARKDOWN,
            mime_type="text/markdown",
            message_uid=assistant_msg_uid,
        )
        artifact_uids.append(art["artifact_uid"])
        final_text = f"{agent_name} 已完成子任务拆解、工具核验与结论沉淀（产物 `{art['name']}`）。"
    else:
        newly_consumed = await _consume_demo_supplements()
        if newly_consumed and show_thinking:
            followup_reasoning = (
                "\n\n--- 结合补充上下文继续思考 ---\n\n"
                f"[{agent_name}] 已吸收运行中补充上下文（{'；'.join(s[:40] for s in newly_consumed)}），"
                "重新校准分析维度并整合进最终方案。"
            )
            reasoning_text += followup_reasoning
            await _emit_text_chunks(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=run_uid,
                message_id=f"rsn_{shortuuid.uuid()[:12]}",
                text=followup_reasoning,
                is_reasoning=True,
                subagent_run_id=subagent_run_id,
            )
        sub_lines = "\n".join(
            f"- **{r.get('agent_name', '子 Agent')}**（`{r.get('subagent_run_uid', '-')}`）：{r.get('summary') or r.get('error')}" for r in subagent_results
        )
        supp_block = "\n\n#### 已吸收的运行中补充上下文\n" + "\n".join(f"- {s}" for s in consumed_demo_supplements) if consumed_demo_supplements else ""
        team_header = ""
        if team_cfg:
            t_mode = str(team_cfg.get("collaboration_mode") or "coordinator")
            mode_cn = {"coordinator": "自由协调", "pipeline": "顺序接力 SOP", "parallel_review": "并行 + 质检审核（门下省）"}.get(t_mode, t_mode)
            team_header = f"> 当前激活团队：**{team_cfg.get('name')}** · 协作模式：`{mode_cn}`\n\n"
        final_text = (
            f"### 协同结论\n\n"
            f"{team_header}"
            f"已围绕你的请求 **「{user_prompt[:80]}」** 完成任务拆解、工具核验与多 Agent 协同分析：\n\n"
            f"{sub_lines or '- 已由当前主 Agent 独立完成分析。'}{supp_block}\n\n"
            f"#### 下一步建议\n"
            f"1. 如需切换真实大模型，可在左侧 **模型管理** 中配置 OpenAI / Anthropic / Gemini / DeepSeek 供应商与 API Key。\n"
            f"2. 发送包含「**审批**」的消息可体验 AG-UI 高风险工具审批暂停与 `resume` 恢复。\n"
            f"3. 发送包含「**模拟失败**」的消息可体验失败后悬空 `tool_call` 自动修复与继续对话。"
        )
        art = await create_run_artifact(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            name="final_summary.md",
            content_text=final_text,
            kind=ArtifactKind.MARKDOWN,
            mime_type="text/markdown",
            message_uid=assistant_msg_uid,
        )
        artifact_uids.append(art["artifact_uid"])

    await _emit_text_chunks(
        session_uid=session_uid,
        root_run_uid=root_run_uid,
        run_uid=run_uid,
        message_id=assistant_msg_uid,
        text=final_text,
        is_reasoning=False,
        subagent_run_id=subagent_run_id,
    )

    await update_plan_task(
        session_uid=session_uid,
        root_run_uid=root_run_uid,
        run_uid=run_uid,
        agent_name=agent_name,
        task_uid=tasks[2]["task_uid"],
        state=PlanTaskState.COMPLETED,
        progress_percent=100,
    )

    model_cfg = snapshot.get("model") or {}
    _, demo_att_stats = _prepare_multimodal_turn_input(
        user_prompt,
        attachments,
        supports_vision=bool(model_cfg.get("supports_vision", True)),
    )
    demo_instructions = compose_system_instructions(snapshot, is_subagent=is_subagent, context_summary=context_summary)
    demo_breakdown = _build_context_breakdown(
        snapshot=snapshot,
        instructions=demo_instructions,
        user_prompt=user_prompt,
        history_messages=history_messages or [],
        tool_result_texts=[],
        delegation_enabled=bool(runtime_settings.get("enable_subagent_delegation", True) and not is_subagent),
        attachment_stats=demo_att_stats,
    )
    est_in = (
        demo_breakdown["system_prompt"]["tokens"]
        + demo_breakdown["tool_schemas"]["tokens"]
        + demo_breakdown["history_and_tools"]["tokens"]
        + demo_breakdown["current_input"]["tokens"]
        + demo_breakdown["attachments"]["tokens"]
        + demo_breakdown["images"]["tokens"]
    )
    est_out = _estimate_tokens(final_text) + (_estimate_tokens(reasoning_text) if show_thinking else 0)
    self_demo_total = est_in + est_out
    demo_sub_in = demo_subagent_usage["input_tokens"]
    demo_sub_out = demo_subagent_usage["output_tokens"]
    demo_sub_tot = demo_subagent_usage["total_tokens"]
    demo_usage = {
        "model_code": model_cfg.get("model_code") or "yp-demo-multi-agent",
        "model_display_name": model_cfg.get("display_name") or model_cfg.get("model_code") or "Y-Point Demo",
        "thinking_mode": thinking_mode,
        "duration_ms": max(1, int((time.perf_counter() - turn_t0) * 1000)),
        "ttft_ms": 60,
        "input_tokens": est_in + demo_sub_in,
        "output_tokens": est_out + demo_sub_out,
        "total_tokens": self_demo_total + demo_sub_tot,
        "self_input_tokens": est_in,
        "self_output_tokens": est_out,
        "self_total_tokens": self_demo_total,
        "subagent_input_tokens": demo_sub_in,
        "subagent_output_tokens": demo_sub_out,
        "subagent_total_tokens": demo_sub_tot,
        "is_estimated": True,
        "llm_requests": 1 + demo_subagent_usage["llm_requests"],
        "tool_calls": 1 + len(subagent_results) + demo_subagent_usage["tool_calls"],
        "subagent_count": len(subagent_results),
        "context_breakdown": demo_breakdown,
    }
    if usage_sink is not None:
        usage_sink.update(demo_usage)

    await _append_message(
        session_uid=session_uid,
        root_run_uid=root_run_uid,
        run_uid=run_uid,
        role=MessageRole.ASSISTANT,
        visibility=MessageVisibility.INTERNAL if is_subagent else MessageVisibility.PUBLIC,
        content_text=final_text,
        reasoning_text=reasoning_text if show_thinking else None,
        parts_json=[
            {
                "type": "tool_call",
                "tool_call_id": tool_call_id,
                "tool_name": tool_name,
            },
            {
                "type": "tool_return",
                "tool_call_id": tool_call_id,
                "tool_name": tool_name,
                "content": "ok",
            },
            {
                "type": "text",
                "content": final_text,
            },
        ],
        message_uid=assistant_msg_uid,
        token_usage_json=demo_usage,
    )

    await run_event_bus.publish(
        session_uid=session_uid,
        root_run_uid=root_run_uid,
        run_uid=run_uid,
        payload=ag_ui_mapper.step_finished(f"{snapshot['agent']['code']}_turn", subagent_run_id=subagent_run_id),
    )
    return final_text, artifact_uids, False


_TIMEOUT_ERROR_NAMES = frozenset(
    {
        "ModelTimeoutError",
        "APITimeoutError",
        "ReadTimeout",
        "ConnectTimeout",
        "PoolTimeout",
    }
)

_TRANSIENT_CONNECTION_ERROR_NAMES = frozenset(
    {
        "ModelConnectionError",
        "ModelTimeoutError",
        "APIConnectionError",
        "APITimeoutError",
        "RemoteProtocolError",
        "ConnectError",
        "ConnectTimeout",
        "ReadError",
        "WriteError",
        "ReadTimeout",
        "PoolTimeout",
        "EndOfStream",
        "ClosedResourceError",
    }
)


def _is_timeout_error(exc: BaseException) -> bool:
    """判断异常或其根因链是否属于请求超时。"""
    cur: BaseException | None = exc
    seen: set[int] = set()
    depth = 0
    while cur is not None and id(cur) not in seen and depth < 6:
        seen.add(id(cur))
        if isinstance(cur, TimeoutError) or type(cur).__name__ in _TIMEOUT_ERROR_NAMES:
            return True
        cur = cur.__cause__ or cur.__context__
        depth += 1
    return False


def _is_transient_connection_error(exc: BaseException) -> bool:
    """判断异常或其根因链是否属于瞬时网络连接/超时中断。"""
    cur: BaseException | None = exc
    seen: set[int] = set()
    depth = 0
    while cur is not None and id(cur) not in seen and depth < 6:
        seen.add(id(cur))
        if isinstance(cur, (TimeoutError, ConnectionError)) or type(cur).__name__ in _TRANSIENT_CONNECTION_ERROR_NAMES:
            return True
        cur = cur.__cause__ or cur.__context__
        depth += 1
    return False


_FALLBACK_HTTP_STATUS_CODES = frozenset({401, 402, 403, 408, 429, 500, 502, 503, 504, 529})

_FALLBACK_ERROR_NAME_MARKERS = (
    "RateLimit",
    "Overloaded",
    "ServiceUnavailable",
    "InternalServer",
    "BadGateway",
    "GatewayTimeout",
    "ModelHTTPError",
    "APIStatusError",
    "AuthenticationError",
    "PermissionDenied",
    "Quota",
    "InsufficientBalance",
)


def _is_fallback_eligible_error(exc: BaseException) -> bool:
    """判断主模型异常是否适合自动切换至备用模型（排除用户取消与外部 MCP 连接故障）。"""
    if isinstance(exc, asyncio.CancelledError):
        return False
    if "client failed to connect" in str(exc).lower():
        return False
    if _is_transient_connection_error(exc) or _is_timeout_error(exc):
        return True
    cur: BaseException | None = exc
    seen: set[int] = set()
    depth = 0
    while cur is not None and id(cur) not in seen and depth < 6:
        seen.add(id(cur))
        status_code = getattr(cur, "status_code", None)
        if isinstance(status_code, int) and status_code in _FALLBACK_HTTP_STATUS_CODES:
            return True
        cls_name = type(cur).__name__
        if any(marker in cls_name for marker in _FALLBACK_ERROR_NAME_MARKERS):
            return True
        cur = cur.__cause__ or cur.__context__
        depth += 1
    return False


def _summarize_fallback_reason(exc: BaseException) -> str:
    """提取面向用户与审计面板的简短模型降级原因说明。"""
    if isinstance(exc, ValueError) and "API Key" in str(exc):
        return "主模型未配置 API Key"
    if _is_timeout_error(exc):
        return "主模型请求超时"
    cur: BaseException | None = exc
    seen: set[int] = set()
    depth = 0
    while cur is not None and id(cur) not in seen and depth < 6:
        seen.add(id(cur))
        status_code = getattr(cur, "status_code", None)
        if isinstance(status_code, int):
            if status_code == 429:
                return "HTTP 429 限流"
            if status_code in {401, 403}:
                return f"HTTP {status_code} 鉴权失败"
            if status_code == 402:
                return "HTTP 402 余额不足"
            if status_code >= 500:
                return f"HTTP {status_code} 上游服务异常"
            return f"HTTP {status_code} 请求失败"
        cur = cur.__cause__ or cur.__context__
        depth += 1
    if _is_transient_connection_error(exc):
        return "主模型上游连接中断"
    brief = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    return brief[:120]


async def _load_fallback_model_cfg_from_db(
    fallback_model_uid: str | None,
    *,
    owner_id: int | None = None,
) -> dict[str, Any] | None:
    """按备用模型 UID 从数据库兜底解析可用备用模型配置（含启用态与多用户权限隔离校验）。"""
    clean_uid = (fallback_model_uid or "").strip()
    if not clean_uid:
        return None
    async with AsyncSessionLocal() as db:
        actor = await _load_actor(db, owner_id)
        non_admin_actor = actor if (actor is not None and not is_platform_admin(actor)) else None
        fb_model = (
            (
                await db.execute(
                    select(ModelConfig).where(
                        ModelConfig.model_uid == clean_uid,
                        ModelConfig.is_enabled.is_(True),
                        ModelConfig.is_deleted == 0,
                    )
                )
            )
            .scalars()
            .first()
        )
        if not fb_model:
            return None
        caps = list(fb_model.capabilities_json or [])
        if "embedding" in caps and "chat" not in caps:
            return None
        fb_provider = (
            (
                await db.execute(
                    select(ModelProvider).where(
                        ModelProvider.provider_uid == fb_model.provider_uid,
                        ModelProvider.is_enabled.is_(True),
                        ModelProvider.is_deleted == 0,
                    )
                )
            )
            .scalars()
            .first()
        )
        if not fb_provider:
            return None
        if (
            non_admin_actor is not None
            and fb_provider.owner_id is not None
            and fb_provider.code != "local_demo"
            and int(fb_provider.owner_id) != int(non_admin_actor.id)
        ):
            return None
        return {
            "model_uid": fb_model.model_uid,
            "provider_uid": fb_provider.provider_uid,
            "provider_code": fb_provider.code,
            "provider_type": fb_provider.provider_type,
            "base_url": fb_provider.base_url,
            "model_code": fb_model.model_code,
            "display_name": fb_model.display_name,
            "supports_reasoning": fb_model.supports_reasoning,
            "supports_tools": fb_model.supports_tools,
            "supports_vision": fb_model.supports_vision,
            "max_output_tokens": fb_model.max_output_tokens,
            "effective_params": dict(fb_model.default_params_json or {}),
        }


def _extract_error_details(exc: BaseException, snapshot: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """提取异常根因链并生成面向用户的可读错误消息与结构化诊断详情（不含密钥）。"""
    cur: BaseException | None = exc
    seen: set[int] = set()
    root_cause: BaseException = exc
    depth = 0
    while cur is not None and id(cur) not in seen and depth < 6:
        seen.add(id(cur))
        root_cause = cur
        cur = cur.__cause__ or cur.__context__
        depth += 1

    model_cfg = snapshot.get("model") or {}
    cause_type = type(root_cause).__name__
    cause_msg = str(root_cause).strip()[:300]
    detail: dict[str, Any] = {
        "error_type": type(exc).__name__,
        "error_message": str(exc).strip()[:300],
        "cause_type": cause_type,
        "cause_message": cause_msg,
        "provider_code": model_cfg.get("provider_code"),
        "provider_type": model_cfg.get("provider_type"),
        "base_url": model_cfg.get("base_url"),
        "model_code": model_cfg.get("model_code"),
    }

    if "client failed to connect" in str(exc).lower():
        msg = f"外部 MCP 连接器连接失败（{cause_type}: {cause_msg}），请检查 MCP 端点网络配置后重试。"
        return msg[:500], detail

    if _is_transient_connection_error(exc):
        cause_hint = f"{cause_type}: {cause_msg}" if cause_msg and cause_msg != str(exc).strip() else cause_type
        base_url = model_cfg.get("base_url")
        endpoint_hint = f"（上游 {base_url}）" if base_url else ""
        msg = f"模型上游连接中断（{cause_hint}）{endpoint_hint}，请检查模型网关状态或点击「继续对话」重试。"
        return msg[:500], detail

    safe_msg = str(exc).strip()[:500] or "运行过程中发生异常，可重试或继续对话"
    return safe_msg, detail


def _build_pydantic_history(
    history_messages: list[SessionMessage],
    *,
    exclude_run_uid: str | None = None,
) -> list[Any]:
    """将历史会话消息规整为严格交替的 ModelRequest / ModelResponse，避免连续 user 消息或重复当前轮次输入。"""
    from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart

    if exclude_run_uid is not None:
        source_messages = [m for m in history_messages if not (m.role == MessageRole.USER and m.run_uid == exclude_run_uid)]
    else:
        skip_idx: int | None = None
        for idx in range(len(history_messages) - 1, -1, -1):
            role = history_messages[idx].role
            if role == MessageRole.USER:
                skip_idx = idx
                break
            if role == MessageRole.ASSISTANT:
                break
        if skip_idx is not None:
            source_messages = [m for i, m in enumerate(history_messages) if i != skip_idx]
        else:
            source_messages = list(history_messages[:-1])

    pydantic_history: list[Any] = []
    for m in source_messages:
        supp_part = _find_supplement_part(getattr(m, "parts_json", None))
        if supp_part and supp_part.get("status") == "cancelled":
            continue
        raw_content = m.content_text or ""
        content = sanitize_llm_output_text(raw_content).strip() if m.role == MessageRole.ASSISTANT else raw_content.strip()
        if not content:
            continue
        if m.role == MessageRole.USER:
            if pydantic_history and isinstance(pydantic_history[-1], ModelRequest):
                prev_part = pydantic_history[-1].parts[-1]
                if isinstance(prev_part, UserPromptPart) and isinstance(prev_part.content, str):
                    pydantic_history[-1] = ModelRequest(parts=[UserPromptPart(content=f"{prev_part.content}\n\n{content}")])
                    continue
            pydantic_history.append(ModelRequest(parts=[UserPromptPart(content=content)]))
        elif m.role == MessageRole.ASSISTANT:
            if pydantic_history and isinstance(pydantic_history[-1], ModelResponse):
                prev_part = pydantic_history[-1].parts[-1]
                if isinstance(prev_part, TextPart):
                    pydantic_history[-1] = ModelResponse(parts=[TextPart(content=f"{prev_part.content}\n\n{content}")])
                    continue
            pydantic_history.append(ModelResponse(parts=[TextPart(content=content)]))

    if pydantic_history and isinstance(pydantic_history[-1], ModelRequest):
        pydantic_history.append(ModelResponse(parts=[TextPart(content="（前次运行在生成回复时中断，请结合上下文继续处理用户的最新请求。）")]))
    return pydantic_history


def _build_effective_model_settings(
    *,
    provider_type: str,
    model_cfg: dict[str, Any],
    thinking_mode: str,
) -> dict[str, Any]:
    """按当前思考模式与供应商协议拼装安全的 PydanticAI model_settings，避免关闭思考时上游仍空耗推理时间。"""
    settings: dict[str, Any] = {}
    raw_params = model_cfg.get("params") or {}
    if isinstance(raw_params, dict):
        for k, v in raw_params.items():
            if v is not None:
                settings[str(k)] = v

    model_code_lower = str(model_cfg.get("model_code") or "").strip().lower()
    if thinking_mode == ThinkingMode.DISABLED:
        settings["thinking"] = False
        if provider_type == ModelProviderType.OPENAI_COMPATIBLE and any(marker in model_code_lower for marker in ("qwen3", "qwen-3", "qwq")):
            extra_body = dict(settings.get("extra_body") or {})
            extra_body.setdefault("enable_thinking", False)
            settings["extra_body"] = extra_body
    elif thinking_mode == ThinkingMode.ENABLED and bool(model_cfg.get("supports_reasoning")):
        settings["thinking"] = True
    return settings


class AskUserQuestionItem(BaseModel):
    """ask_user 多问题表单中的单个问题项定义（保持基础类型以兼容全协议 LLM 工具校验）。"""

    id: str | None = None
    question: str
    options: list[str] | None = None
    multi_select: bool = False
    allow_custom: bool = True
    context: str | None = None
    placeholder: str | None = None
    required: bool = True


def _normalize_ask_user_options(raw_options: Any) -> list[dict[str, str]]:
    """规范化 ask_user 候选项为统一的 [{label, description}] 列表，兼容字符串与对象格式。"""
    if not raw_options or not isinstance(raw_options, list):
        return []
    normalized: list[dict[str, str]] = []
    seen_labels: set[str] = set()
    for item in raw_options:
        label = ""
        description = ""
        if isinstance(item, dict):
            label = str(item.get("label") or item.get("title") or item.get("name") or item.get("value") or "").strip()
            description = str(item.get("description") or item.get("desc") or "").strip()
        elif isinstance(item, str):
            text = item.strip()
            if not text:
                continue
            for sep in ("｜", " | ", " — "):
                if sep in text:
                    left, right = text.split(sep, 1)
                    if left.strip() and right.strip():
                        label = left.strip()
                        description = right.strip()
                        break
            if not label:
                label = text
        else:
            label = str(item).strip()
        if not label or label in seen_labels:
            continue
        seen_labels.add(label)
        normalized.append({"label": label[:200], "description": description[:300]})
        if len(normalized) >= 12:
            break
    return normalized


def _normalize_ask_user_questions(
    raw_questions: Any,
    *,
    fallback_single: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """规范化单题或多题 ask_user 提问列表（最多 6 题），统一输出标准结构。"""
    source_items: list[dict[str, Any]] = []
    if isinstance(raw_questions, list) and raw_questions:
        for raw in raw_questions:
            if isinstance(raw, BaseModel):
                source_items.append(raw.model_dump())
            elif isinstance(raw, dict):
                source_items.append(raw)
    elif isinstance(fallback_single, dict) and str(fallback_single.get("question") or "").strip():
        source_items.append(fallback_single)

    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(source_items, start=1):
        clean_q = str(item.get("question") or "").strip()[:1000]
        if not clean_q:
            continue
        raw_id = str(item.get("id") or "").strip()[:48]
        q_id = raw_id if raw_id and raw_id not in seen_ids else f"q{idx}"
        while q_id in seen_ids:
            q_id = f"{q_id}_{len(normalized) + 1}"
        seen_ids.add(q_id)
        norm_opts = _normalize_ask_user_options(item.get("options"))
        normalized.append(
            {
                "id": q_id,
                "question": clean_q,
                "context": str(item.get("context") or "").strip()[:600] or None,
                "options": norm_opts,
                "multi_select": bool(item.get("multi_select", False)),
                "allow_custom": bool(item.get("allow_custom", True)) if norm_opts else True,
                "placeholder": str(item.get("placeholder") or "").strip()[:200] or None,
                "required": bool(item.get("required", True)),
            }
        )
        if len(normalized) >= 6:
            break
    return normalized


def _format_ask_user_tool_result(
    resolution_payload: dict[str, Any] | None,
    interrupt_state: str | None,
) -> tuple[str, str]:
    """将用户对 ask_user（单题或多问题表单）中断的回复格式化为 (工具返回 JSON 字符串, 审计可读摘要)。"""
    payload = resolution_payload if isinstance(resolution_payload, dict) else {}
    if interrupt_state == InterruptState.CANCELLED or payload.get("skipped") is True:
        skip_msg = "用户选择跳过该问题，请你根据最佳工程实践自行做出合理默认决策并简明说明假设，不要再次重复询问同一问题。"
        return (
            json.dumps({"answered": False, "skipped": True, "message": skip_msg}, ensure_ascii=False),
            "用户跳过（由模型自行决定）",
        )

    raw_answers = payload.get("answers")
    if isinstance(raw_answers, list) and raw_answers:
        normalized_answers: list[dict[str, Any]] = []
        summary_parts: list[str] = []
        for idx, item in enumerate(raw_answers, start=1):
            if not isinstance(item, dict):
                continue
            q_id = str(item.get("id") or f"q{idx}").strip()
            q_text = str(item.get("question") or f"问题 {idx}").strip()
            sel_opts: list[str] = []
            if isinstance(item.get("selected_options"), list):
                for opt in item["selected_options"]:
                    v = str(opt).strip()
                    if v and v not in sel_opts:
                        sel_opts.append(v)
            c_text = str(item.get("custom_text") or "").strip()
            item_skipped = bool(item.get("skipped")) or (not sel_opts and not c_text and not str(item.get("answer_text") or "").strip())
            if item_skipped:
                item_ans = "跳过（由模型自行决定）"
            else:
                explicit_item_ans = str(item.get("answer_text") or "").strip()
                if explicit_item_ans:
                    item_ans = explicit_item_ans
                else:
                    sub_parts: list[str] = []
                    if sel_opts:
                        sub_parts.append(f"已选择：{'、'.join(sel_opts)}")
                    if c_text:
                        sub_parts.append(f"补充说明：{c_text}" if sel_opts else c_text)
                    item_ans = "；".join(sub_parts) or "已确认"
            normalized_answers.append(
                {
                    "id": q_id,
                    "question": q_text,
                    "selected_options": sel_opts,
                    "custom_text": c_text,
                    "skipped": item_skipped,
                    "answer_text": item_ans,
                }
            )
            short_q = q_text[:28] + ("…" if len(q_text) > 28 else "")
            summary_parts.append(f"{idx}. {short_q} -> {item_ans}")

        explicit_summary = str(payload.get("answer_text") or "").strip()
        summary_text = explicit_summary or "；".join(summary_parts) or "用户已提交表单确认"
        result_obj: dict[str, Any] = {
            "answered": True,
            "skipped": False,
            "answers": normalized_answers,
            "answer_text": summary_text,
        }
        if len(normalized_answers) == 1:
            result_obj["selected_options"] = normalized_answers[0]["selected_options"]
            result_obj["custom_text"] = normalized_answers[0]["custom_text"]
        return json.dumps(result_obj, ensure_ascii=False), summary_text[:500]

    raw_selected = payload.get("selected_options")
    selected_options: list[str] = []
    if isinstance(raw_selected, list):
        for opt in raw_selected:
            val = str(opt).strip()
            if val and val not in selected_options:
                selected_options.append(val)
    custom_text = str(payload.get("custom_text") or "").strip()
    explicit_answer = str(payload.get("answer_text") or "").strip()

    if explicit_answer:
        summary_text = explicit_answer
    else:
        parts: list[str] = []
        if selected_options:
            parts.append(f"已选择：{'、'.join(selected_options)}")
        if custom_text:
            parts.append(f"补充说明：{custom_text}" if selected_options else custom_text)
        summary_text = "；".join(parts) or "用户已确认继续"

    result_obj = {
        "answered": True,
        "skipped": False,
        "selected_options": selected_options,
        "custom_text": custom_text,
        "answer_text": summary_text,
    }
    return json.dumps(result_obj, ensure_ascii=False), summary_text[:500]


_VERDICT_TAG_RE = re.compile(r"\[\s*VERDICT\s*:\s*(PASS|REJECT)\s*\]", re.IGNORECASE)


def _parse_review_verdict(summary_text: str) -> str:
    """解析门下省质检审核结论（优先匹配 [VERDICT: PASS|REJECT]，兼容中文退回关键词）。"""
    text = str(summary_text or "").strip()
    if not text:
        return "PASS"
    matches = _VERDICT_TAG_RE.findall(text)
    if matches:
        return matches[-1].upper()
    lower = text.lower()
    reject_markers = ("verdict: reject", "审核结论：不通过", "审核结论: 不通过", "审核不通过", "质检不通过", "打回重做", "拒绝通过")
    pass_markers = ("verdict: pass", "审核结论：通过", "审核结论: 通过", "审核通过", "质检通过")
    if any(m in lower for m in reject_markers):
        return "REJECT"
    if any(m in lower for m in pass_markers):
        return "PASS"
    return "PASS"


async def _execute_real_pydantic_ai(
    *,
    run_uid: str,
    session_uid: str,
    root_run_uid: str,
    snapshot: dict[str, Any],
    user_prompt: str,
    thinking_mode: str,
    depth: int,
    is_subagent: bool,
    history_messages: list[SessionMessage],
    ancestor_agent_uids: set[str] | None = None,
    subagent_semaphore: asyncio.Semaphore | None = None,
    usage_sink: dict[str, Any] | None = None,
    attachments: list[Attachment] | None = None,
    session_file_attachments: list[Attachment] | None = None,
    resume_entries: list[dict[str, Any]] | None = None,
    context_summary: str | None = None,
    effective_max_depth: int | None = None,
    owner_id: int | None = None,
    stage_timings: dict[str, int] | None = None,
    is_scheduled: bool = False,
    subagent_model_uid_override: str | None = None,
) -> tuple[str, list[str], bool]:
    """使用真实 PydanticAI Agent 执行流式推理、思考、任务拆解工具、子 Agent 委派与高风险工具人工审批暂停/恢复。"""
    turn_t0 = time.perf_counter()
    first_token_t: float | None = None
    captured_usage: dict[str, int] = {
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "requests": 0,
        "tool_calls": 0,
    }
    subagent_usage_totals: dict[str, int] = {
        "input_tokens": 0,
        "output_tokens": 0,
        "total_tokens": 0,
        "llm_requests": 0,
        "tool_calls": 0,
    }
    subagent_invoked_count = 0
    from pydantic_ai import (
        Agent,
        AgentRunResultEvent,
        CallDeferred,
        DeferredToolRequests,
        DeferredToolResults,
        ModelRetry,
        ToolApproved,
        ToolDenied,
    )
    from pydantic_ai.messages import (
        EnqueuedMessagesEvent,
        FunctionToolCallEvent,
        FunctionToolResultEvent,
        ModelMessagesTypeAdapter,
        ModelResponse,
        PartDeltaEvent,
        PartStartEvent,
        TextPart,
        TextPartDelta,
        ThinkingPart,
        ThinkingPartDelta,
        ToolCallPart,
    )

    async def _resolve_candidate_runtime(cfg: dict[str, Any]) -> tuple[dict[str, Any], str, str | None, str]:
        p_uid = cfg.get("provider_uid") or ""
        p_cfg = await resolve_provider_runtime_config(p_uid)
        key_val, url_val, p_type = await resolve_provider_credentials(p_uid)
        allow_keyless_local = p_type == ModelProviderType.OPENAI_COMPATIBLE and bool(url_val)
        if not key_val and not allow_keyless_local:
            raise ValueError("所选模型供应商尚未配置 API Key，请在「模型管理」页面填写或切换本地演示模型。")
        return p_cfg, key_val, url_val, p_type

    primary_model_cfg = snapshot["model"]
    active_model_cfg = primary_model_cfg
    fallback_used = False
    fallback_info: dict[str, Any] | None = None

    try:
        provider_cfg, api_key, base_url, provider_type = await _resolve_candidate_runtime(active_model_cfg)
    except ValueError as cred_exc:
        fb_candidate = snapshot.get("fallback_model")
        if not fb_candidate and primary_model_cfg.get("fallback_model_uid"):
            fb_candidate = await _load_fallback_model_cfg_from_db(
                primary_model_cfg.get("fallback_model_uid"),
                owner_id=owner_id,
            )
        if (
            isinstance(fb_candidate, dict)
            and fb_candidate.get("model_uid") != primary_model_cfg.get("model_uid")
            and fb_candidate.get("provider_code") != "local_demo"
        ):
            try:
                provider_cfg, api_key, base_url, provider_type = await _resolve_candidate_runtime(fb_candidate)
                active_model_cfg = fb_candidate
                fallback_used = True
                fallback_info = {
                    "from_model_uid": primary_model_cfg.get("model_uid") or "",
                    "from_model_code": primary_model_cfg.get("model_code") or "",
                    "from_display_name": primary_model_cfg.get("display_name") or primary_model_cfg.get("model_code") or "",
                    "to_model_uid": fb_candidate.get("model_uid") or "",
                    "to_model_code": fb_candidate.get("model_code") or "",
                    "to_display_name": fb_candidate.get("display_name") or fb_candidate.get("model_code") or "",
                    "reason": _summarize_fallback_reason(cred_exc),
                }
                logger.warning(
                    f"主模型凭据不可用，已自动切换备用模型: root_run_uid={root_run_uid}, "
                    f"from={fallback_info['from_model_code']}, to={fallback_info['to_model_code']}"
                )
                if not is_subagent:
                    await run_event_bus.publish(
                        session_uid=session_uid,
                        root_run_uid=root_run_uid,
                        run_uid=run_uid,
                        payload=ag_ui_mapper.step_started("switching_fallback_model"),
                    )
            except Exception:
                raise cred_exc from None
        else:
            raise

    instructions = compose_system_instructions(snapshot, is_subagent=is_subagent, context_summary=context_summary)
    if is_scheduled and not is_subagent:
        instructions = (
            instructions + "\n\n【后台定时自动化执行模式】当前为无人值守定时任务，无法向用户发起交互式确认；"
            "请基于已挂载工具与上下文自主完成分析，直接输出精炼、结构化的最终结论。"
        )
    agent_name = snapshot["agent"]["name"]
    current_agent_uid = snapshot["agent"]["agent_uid"]
    chain_uids = set(ancestor_agent_uids or set()) | {current_agent_uid}
    subagent_run_id = run_uid if is_subagent else None
    artifact_uids: list[str] = []
    created_artifacts_meta: list[dict[str, Any]] = []
    completed_tool_records: list[dict[str, str]] = []
    collected_citations: list[dict[str, Any]] = []
    citation_index_by_key: dict[tuple[str, int], int] = {}
    runtime_settings = snapshot.get("runtime_settings") or {}
    configured_max_depth = int(runtime_settings.get("max_subagent_depth", 3))
    max_depth = min(configured_max_depth, effective_max_depth) if effective_max_depth is not None else configured_max_depth
    max_concurrent = min(max(int(runtime_settings.get("max_concurrent_subagents", 3)), 1), 3)
    sem = subagent_semaphore or asyncio.Semaphore(max_concurrent)
    bound_subagents = {s["alias_name"]: s for s in (snapshot.get("subagents") or []) if s.get("agent_uid") not in chain_uids}
    pinned_subagent_uids = [str(s["agent_uid"]) for s in (snapshot.get("subagents") or []) if s.get("match_source") == "pinned_user" and s.get("agent_uid")]
    team_cfg: dict[str, Any] | None = (
        snapshot.get("team") if (not is_subagent and isinstance(snapshot.get("team"), dict)) else None
    )
    team_mode = str(team_cfg.get("collaboration_mode") or "coordinator") if team_cfg else "coordinator"
    team_sop_steps: list[dict[str, Any]] = list(team_cfg.get("sop_steps") or []) if team_cfg else []
    team_reviewer_uid = str(team_cfg.get("reviewer_agent_uid") or "").strip() if team_cfg else ""
    team_reviewer_code = str(team_cfg.get("reviewer_agent_code") or team_reviewer_uid) if team_cfg else ""
    team_max_review_rounds = max(1, int(team_cfg.get("max_review_rounds") or 1)) if team_cfg else 1
    team_has_non_reviewer_members = bool(
        team_cfg
        and any(
            str(m.get("agent_uid") or "").strip() not in {"", team_reviewer_uid}
            for m in (team_cfg.get("members") or [])
        )
    )
    team_workflow_state: dict[str, Any] = {
        "next_sop_index": 0,
        "completed_stages": [],
        "pipeline_aborted_by_user": False,
        "specialist_completed_count": 0,
        "specialist_outputs": [],
        "review_rounds": 0,
        "last_review_verdict": None,
        "last_review_summary": "",
        "reworked_after_last_reject": False,
    }
    workflow_retry_count = 0
    max_workflow_retries = (
        max(2, len(team_sop_steps) + 1)
        if team_mode == "pipeline"
        else max(2, team_max_review_rounds + 2)
    )
    pydantic_history = _build_pydantic_history(history_messages, exclude_run_uid=None if is_subagent else run_uid)

    assistant_msg_uid = f"msg_{shortuuid.uuid()[:16]}"
    reasoning_msg_uid = f"rsn_{shortuuid.uuid()[:12]}"
    text_started = False
    reasoning_started = False
    text_buf: list[str] = []
    text_filter = StreamingProtocolTagFilter()
    reasoning_buf: list[str] = []
    reasoning_filter = StreamingProtocolTagFilter()
    pending_reasoning_divider: str | None = None
    result_output = ""
    tool_starts: dict[str, tuple[str, str, float, Any]] = {}

    async def _persist_script_output_files(output_files: list[dict[str, Any]], source_meta: dict[str, Any]) -> list[dict[str, Any]]:
        persisted: list[dict[str, Any]] = []
        for item in output_files:
            raw_bytes = item.get("raw_bytes")
            if not isinstance(raw_bytes, (bytes, bytearray)) or not raw_bytes:
                continue
            fname = str(item.get("name") or "output.bin").strip() or "output.bin"
            mime = str(item.get("mime_type") or guess_artifact_mime_type(fname))
            art = await create_binary_run_artifact(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=run_uid,
                name=fname,
                raw_bytes=bytes(raw_bytes),
                kind=ArtifactKind.FILE,
                mime_type=mime,
                metadata={
                    **(source_meta or {}),
                    "rel_path": item.get("rel_path"),
                    "from_sandbox_script": True,
                },
            )
            artifact_uids.append(art["artifact_uid"])
            created_artifacts_meta.append(art)
            persisted.append(
                {
                    "artifact_uid": art["artifact_uid"],
                    "name": art["name"],
                    "mime_type": art["mime_type"],
                    "size_bytes": art["size_bytes"],
                    "download_url": f"/api/v1/artifacts/{art['artifact_uid']}/download",
                }
            )
        return persisted

    file_attachments_map: dict[str, Attachment] = {}
    for att_item in [*(attachments or []), *(session_file_attachments or [])]:
        if att_item.kind == "file" and att_item.attachment_uid not in file_attachments_map:
            file_attachments_map[att_item.attachment_uid] = att_item

    external_toolset_entries, tool_source_map, ext_warnings = await assemble_runtime_external_toolsets(
        snapshot,
        is_subagent=is_subagent,
        exclude_approval_required=is_subagent or is_scheduled,
        owner_id=owner_id,
        on_script_output_files=_persist_script_output_files,
        session_uid=session_uid,
        session_attachments=list(file_attachments_map.values()),
    )
    for warn in ext_warnings:
        logger.warning(f"外部工具装配告警: root_run_uid={root_run_uid}, msg={warn}")
    enable_deferred_requests = (not is_subagent) and (not is_scheduled)
    all_skills_map = {str(s["code"]): s for s in (snapshot.get("skills") or []) if s.get("code")}
    on_demand_skills_map = {code: s for code, s in all_skills_map.items() if s.get("load_mode") != "always_inject"}
    package_skills_map = {code: s for code, s in all_skills_map.items() if s.get("package_uri") and (s.get("package_manifest") or [])}
    bound_kbs = [kb for kb in (snapshot.get("knowledge_bases") or []) if kb.get("kb_uid")]

    async def _close_open_reasoning() -> None:
        nonlocal reasoning_started
        if reasoning_started:
            rem = reasoning_filter.flush()
            if rem:
                reasoning_buf.append(rem)
                await run_event_bus.publish(
                    session_uid=session_uid,
                    root_run_uid=root_run_uid,
                    run_uid=run_uid,
                    payload=ag_ui_mapper.reasoning_message_content(reasoning_msg_uid, rem, subagent_run_id=subagent_run_id),
                )
            reasoning_filter.reset()
            await run_event_bus.publish(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=run_uid,
                payload=ag_ui_mapper.reasoning_message_end(reasoning_msg_uid, subagent_run_id=subagent_run_id),
            )
            await run_event_bus.publish(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=run_uid,
                payload=ag_ui_mapper.reasoning_end(reasoning_msg_uid, subagent_run_id=subagent_run_id),
            )
            reasoning_started = False

    async def _publish_text_chunk(raw_chunk: str, *, already_filtered: bool = False) -> None:
        nonlocal first_token_t, text_started
        cleaned = raw_chunk if already_filtered else text_filter.feed(raw_chunk)
        if not cleaned:
            return
        if first_token_t is None:
            first_token_t = time.perf_counter()
        await _close_open_reasoning()
        if not text_started:
            text_started = True
            await run_event_bus.publish(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=run_uid,
                payload=ag_ui_mapper.text_message_start(assistant_msg_uid, subagent_run_id=subagent_run_id),
            )
        text_buf.append(cleaned)
        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            payload=ag_ui_mapper.text_message_content(assistant_msg_uid, cleaned, subagent_run_id=subagent_run_id),
        )

    def _build_agent(model_obj: Any, active_toolsets: list[Any]) -> Any:
        agent_kwargs: dict[str, Any] = {"model": model_obj, "instructions": instructions}
        effective_settings = _build_effective_model_settings(
            provider_type=provider_type,
            model_cfg=active_model_cfg,
            thinking_mode=thinking_mode,
        )
        if effective_settings:
            agent_kwargs["model_settings"] = effective_settings
        if active_toolsets:
            agent_kwargs["toolsets"] = active_toolsets
        if enable_deferred_requests:
            agent_kwargs["output_type"] = [str, DeferredToolRequests]
        if team_cfg is not None and team_mode in {"pipeline", "parallel_review"}:
            agent_kwargs["retries"] = max(2, max_workflow_retries)
        ag = Agent(**agent_kwargs)

        if not is_subagent and not is_scheduled:

            @ag.tool_plain
            async def ask_user(
                question: str | None = None,
                options: list[str] | None = None,
                multi_select: bool = False,
                allow_custom: bool = True,
                context: str | None = None,
                title: str | None = None,
                placeholder: str | None = None,
                questions: list[AskUserQuestionItem] | None = None,
            ) -> str:
                """向用户发起结构化提问以澄清需求、确认方案偏好或补充缺失参数；仅在确实存在关键歧义或需用户拍板时调用。
                若需同时确认 2-5 个关联前置问题，请优先通过 questions 列表一次性提交表单，减少多轮来回打断。

                Args:
                    question: 单题模式下的清晰具体问题文本（若已传 questions 可省略）。
                    options: 单题模式下的可选候选项列表（2-5 项为佳，可用「选项名｜简短说明」附带说明）；留空表示开放式文本输入。
                    multi_select: 单题模式下是否允许多选，默认 False（单选）。
                    allow_custom: 单题模式下存在选项时是否同时允许填写「其他 / 补充说明」，默认 True。
                    context: 单题模式下的可选背景说明或方案权衡提示。
                    title: 可选的卡片短标题，单题默认「需要你确认」，多题默认「请确认以下 N 个问题」。
                    placeholder: 单题模式下的自定义输入框提示文案。
                    questions: 多问题表单列表（2-6 题），每题可独立配置 question/options/multi_select/allow_custom/context/placeholder。
                """
                norm_questions = _normalize_ask_user_questions(
                    questions,
                    fallback_single={
                        "question": question,
                        "options": options,
                        "multi_select": multi_select,
                        "allow_custom": allow_custom,
                        "context": context,
                        "placeholder": placeholder,
                    },
                )
                if not norm_questions:
                    return json.dumps({"ok": False, "error": "question 或 questions 至少需提供一个非空问题"}, ensure_ascii=False)
                first_q = norm_questions[0]
                default_title = f"请确认以下 {len(norm_questions)} 个问题" if len(norm_questions) > 1 else "需要你确认"
                meta = {
                    "title": (title or "").strip()[:120] or default_title,
                    "question": first_q["question"],
                    "context": first_q["context"],
                    "options": first_q["options"],
                    "multi_select": first_q["multi_select"],
                    "allow_custom": first_q["allow_custom"],
                    "placeholder": first_q["placeholder"],
                    "questions": norm_questions,
                }
                raise CallDeferred(metadata=meta, kind="question")

        web_tools_enabled = bool(runtime_settings.get("enable_web_search", True))
        web_conf = get_config()
        if web_tools_enabled and web_conf.WEB_SEARCH_ENABLED and "web_search" not in tool_source_map:

            @ag.tool_plain
            async def web_search(
                query: str,
                max_results: int = 5,
                time_range: str | None = None,
                include_domains: list[str] | None = None,
            ) -> str:
                """联网搜索公开互联网资料、最新技术文档与实时资讯，返回带标题、摘要与可点击 URL 的结构化列表。

                Args:
                    query: 搜索关键词或问句（中英文均可）。
                    max_results: 期望返回条数（1-8，默认 5）。
                    time_range: 可选时效过滤：day / week / month / year。
                    include_domains: 可选限定检索域名列表（如 ["docs.python.org", "github.com"]）。
                """
                res = await execute_web_search(
                    query=query,
                    max_results=max_results,
                    time_range=time_range,
                    include_domains=include_domains,
                )
                return json.dumps(res, ensure_ascii=False)

        if web_tools_enabled and web_conf.WEB_FETCH_ENABLED and "fetch_webpage" not in tool_source_map:

            @ag.tool_plain
            async def fetch_webpage(
                url: str,
                max_chars: int = 12000,
                start_char: int = 0,
            ) -> str:
                """安全抓取指定公开 http/https 网页并提取干净 Markdown 正文（支持超长网页按 start_char 分页阅读）。

                Args:
                    url: 完整公开网页链接（必须以 http:// 或 https:// 开头）。
                    max_chars: 本次最多返回的正文字符数（默认 12000）。
                    start_char: 起始字符偏移量（当上一次返回 has_more=true 时传入 next_start_char 继续读取）。
                """
                res = await execute_fetch_webpage(
                    url=url,
                    max_chars=max_chars,
                    start_char=start_char,
                )
                return json.dumps(res, ensure_ascii=False)

        if not is_subagent and not is_scheduled and owner_id is not None:
            if "create_scheduled_task" not in tool_source_map:

                @ag.tool_plain
                async def create_scheduled_task(
                    name: str,
                    prompt: str,
                    trigger_type: str = "cron",
                    cron_expression: str | None = None,
                    interval_minutes: int | None = None,
                    run_at: str | None = None,
                    delay_minutes: int | None = None,
                    description: str = "",
                    agent_code_or_uid: str | None = None,
                    team_code_or_uid: str | None = None,
                    model_code_or_uid: str | None = None,
                    apply_model_to_subagents: bool = True,
                    extra_subagent_codes: list[str] | None = None,
                    session_mode: str = "new_session",
                    enable_web_search: bool | None = None,
                    thinking_mode: str | None = None,
                    webhook_type: str = "none",
                    webhook_url: str | None = None,
                    webhook_secret: str | None = None,
                    notify_policy: str = "always",
                    notify_keywords: list[str] | None = None,
                    auto_share_on_notify: bool = False,
                    share_expires_in_days: int | None = 7,
                    timezone: str = "Asia/Shanghai",
                    is_enabled: bool = True,
                ) -> str:
                    """在对话中直接创建定时自动化 Agent 任务并同步至后台调度器。

                    Args:
                        name: 简短清晰的任务名称（如「每日 AI 开源早报」）。
                        prompt: 每次定时到点时发给 Agent 自动执行的完整指令。
                        trigger_type: 触发类型：cron（周期表达式）/ interval（固定间隔分钟）/ date（单次执行）。
                        cron_expression: trigger_type='cron' 时的 5 段标准 Cron（分 时 日 月 周），如 '30 8 * * *'（每天 08:30）。
                        interval_minutes: trigger_type='interval' 时的间隔分钟数（1-10080）。
                        run_at: trigger_type='date' 时的本地执行时间（格式 'YYYY-MM-DD HH:MM:SS'）。
                        delay_minutes: trigger_type='date' 时可选：相对当前时间延迟多少分钟后执行（如 10 分钟后传 10，免自行推算日期）。
                        description: 可选任务用途说明。
                        agent_code_or_uid: 可选目标 Agent 编码/名称/UID，留空默认使用当前对话 Agent。
                        team_code_or_uid: 可选绑定执行的智能体团队编码/名称/UID，留空自动继承当前团队对话。
                        model_code_or_uid: 可选临时覆盖使用的模型编码/名称/UID，留空跟随 Agent 默认模型。
                        apply_model_to_subagents: 指定模型时是否同步覆盖团队成员/子 Agent 模型，默认 True。
                        extra_subagent_codes: 可选固定挂载的协同子 Agent 编码/名称列表，留空自动继承本轮 @ 点名的子 Agent。
                        session_mode: 会话模式：new_session（每次新建独立会话，默认）或 fixed_session（复用同一会话保留历史上下文）。
                        enable_web_search: 定时执行时是否开启内置联网搜索，留空默认跟随当前对话设置。
                        thinking_mode: 思考模式：auto / enabled / disabled。
                        webhook_type: 群机器人推送通道：none / feishu / wecom / dingtalk / slack / custom。
                        webhook_url: 群机器人 Webhook 地址（webhook_type 非 none 时必填）。
                        webhook_secret: 可选群机器人加签密钥（飞书/钉钉/自定义 HMAC）。
                        notify_policy: 推送策略：always（每次）/ on_error（仅失败告警）/ on_keyword（命中关键词）。
                        notify_keywords: notify_policy='on_keyword' 时的关键词列表。
                        auto_share_on_notify: 群推送时是否自动生成免登录只读报告分享链接（默认 False）。
                        share_expires_in_days: 自动生成的分享链接有效天数（1-365，默认 7，空为永久）。
                        timezone: IANA 时区名，默认 Asia/Shanghai。
                        is_enabled: 创建后是否立即启用调度，默认 True。
                    """
                    res = await execute_create_scheduled_task_tool(
                        owner_id=owner_id,
                        default_agent_uid=current_agent_uid,
                        default_team_uid=str(team_cfg.get("team_uid") or "") or None if team_cfg else None,
                        default_enable_web_search=web_tools_enabled,
                        default_thinking_mode=thinking_mode or "auto",
                        pinned_subagent_uids=pinned_subagent_uids,
                        name=name,
                        prompt=prompt,
                        trigger_type=trigger_type,
                        cron_expression=cron_expression,
                        interval_minutes=interval_minutes,
                        run_at=run_at,
                        delay_minutes=delay_minutes,
                        description=description,
                        agent_code_or_uid=agent_code_or_uid,
                        team_code_or_uid=team_code_or_uid,
                        model_code_or_uid=model_code_or_uid,
                        apply_model_to_subagents=apply_model_to_subagents,
                        extra_subagent_codes=extra_subagent_codes,
                        session_mode=session_mode,
                        enable_web_search=enable_web_search,
                        thinking_mode=thinking_mode,
                        webhook_type=webhook_type,
                        webhook_url=webhook_url,
                        webhook_secret=webhook_secret,
                        notify_policy=notify_policy,
                        notify_keywords=notify_keywords,
                        auto_share_on_notify=auto_share_on_notify,
                        share_expires_in_days=share_expires_in_days,
                        timezone=timezone,
                        is_enabled=is_enabled,
                    )
                    return json.dumps(res, ensure_ascii=False)

            if "list_scheduled_tasks" not in tool_source_map:

                @ag.tool_plain
                async def list_scheduled_tasks(query: str | None = None) -> str:
                    """查询当前用户的定时自动化 Agent 任务列表、下次执行时间与运行状态。"""
                    res = await execute_list_scheduled_tasks_tool(owner_id=owner_id, query=query)
                    return json.dumps(res, ensure_ascii=False)

            if "update_scheduled_task" not in tool_source_map:

                @ag.tool_plain
                async def update_scheduled_task(
                    task_uid: str,
                    name: str | None = None,
                    prompt: str | None = None,
                    description: str | None = None,
                    trigger_type: str | None = None,
                    cron_expression: str | None = None,
                    interval_minutes: int | None = None,
                    run_at: str | None = None,
                    delay_minutes: int | None = None,
                    timezone: str | None = None,
                    session_mode: str | None = None,
                    enable_web_search: bool | None = None,
                    thinking_mode: str | None = None,
                    is_enabled: bool | None = None,
                    webhook_type: str | None = None,
                    webhook_url: str | None = None,
                    webhook_secret: str | None = None,
                    clear_webhook_secret: bool = False,
                    notify_policy: str | None = None,
                    notify_keywords: list[str] | None = None,
                    team_code_or_uid: str | None = None,
                    model_code_or_uid: str | None = None,
                    apply_model_to_subagents: bool | None = None,
                    auto_share_on_notify: bool | None = None,
                    share_expires_in_days: int | None = None,
                ) -> str:
                    """修改、暂停（is_enabled=False）或恢复（is_enabled=True）已有定时任务；task_uid 支持传精确 UID 或任务名称。"""
                    res = await execute_update_scheduled_task_tool(
                        owner_id=owner_id,
                        task_uid=task_uid,
                        name=name,
                        prompt=prompt,
                        description=description,
                        trigger_type=trigger_type,
                        cron_expression=cron_expression,
                        interval_minutes=interval_minutes,
                        run_at=run_at,
                        delay_minutes=delay_minutes,
                        timezone=timezone,
                        session_mode=session_mode,
                        enable_web_search=enable_web_search,
                        thinking_mode=thinking_mode,
                        is_enabled=is_enabled,
                        webhook_type=webhook_type,
                        webhook_url=webhook_url,
                        webhook_secret=webhook_secret,
                        clear_webhook_secret=clear_webhook_secret,
                        notify_policy=notify_policy,
                        notify_keywords=notify_keywords,
                        team_code_or_uid=team_code_or_uid,
                        model_code_or_uid=model_code_or_uid,
                        apply_model_to_subagents=apply_model_to_subagents,
                        auto_share_on_notify=auto_share_on_notify,
                        share_expires_in_days=share_expires_in_days,
                    )
                    return json.dumps(res, ensure_ascii=False)

            if "delete_scheduled_task" not in tool_source_map:

                @ag.tool_plain
                async def delete_scheduled_task(task_uid: str) -> str:
                    """删除指定定时自动化任务并立即停止调度；task_uid 支持传精确 UID 或任务名称。"""
                    res = await execute_delete_scheduled_task_tool(owner_id=owner_id, task_uid=task_uid)
                    return json.dumps(res, ensure_ascii=False)

            if "trigger_scheduled_task" not in tool_source_map:

                @ag.tool_plain
                async def trigger_scheduled_task(task_uid: str) -> str:
                    """立即在后台异步试跑一次指定定时任务（不等待结束，适合调试或立即推送）；task_uid 支持传精确 UID 或任务名称。"""
                    res = await execute_trigger_scheduled_task_tool(owner_id=owner_id, task_uid=task_uid)
                    return json.dumps(res, ensure_ascii=False)

            if "create_agent_team" not in tool_source_map:

                @ag.tool_plain
                async def create_agent_team(
                    name: str,
                    description: str = "",
                    collaboration_mode: str = "coordinator",
                    members: list[dict[str, Any]] | None = None,
                    sop_steps: list[dict[str, Any]] | None = None,
                    reviewer_member_ref: str | None = None,
                    max_review_rounds: int = 1,
                    shared_kb_codes: list[str] | None = None,
                    shared_skill_codes: list[str] | None = None,
                    shared_instructions: str = "",
                    visibility: str = "private",
                    bind_current_session: bool = True,
                ) -> str:
                    """在对话中一键「招兵买马」组建智能体团队（可同步创建新专家 Agent 并关联进团队）。

                    Args:
                        name: 团队名称（如「电商经营分析团队」）。
                        description: 团队使命与适用场景简介。
                        collaboration_mode: 协作模式：coordinator（自由协调）/ pipeline（顺序接力 SOP）/ parallel_review（并行+质检审核/门下省）。
                        members: 成员清单，每项为对象，支持 name、role_title、role_kind（specialist 或 reviewer）、responsibility、
                            system_prompt（可选）、tags（可选）、agent_code_or_uid（可选：复用已有 Agent 时传入其编码/UID）。
                        sop_steps: pipeline 模式下的顺序接力阶段清单，每项含 title、member_name_or_code、instruction、require_confirmation。
                        reviewer_member_ref: parallel_review 模式下指定质检审核官（成员名称/岗位名/编码）。
                        max_review_rounds: 质检不通过时最大打回重做轮数（0-3，默认 1）。
                        shared_kb_codes: 可选团队共享知识库编码或名称列表。
                        shared_skill_codes: 可选团队共享技能编码或名称列表。
                        shared_instructions: 可选团队章程与统一交付规范。
                        visibility: 可见范围：private / workspace / public（默认 private）。
                        bind_current_session: 创建后是否立即将当前会话绑定至该新团队（默认 True）。
                    """
                    res = await execute_create_agent_team_tool(
                        owner_id=owner_id,
                        session_uid=session_uid,
                        default_coordinator_uid=current_agent_uid,
                        name=name,
                        description=description,
                        collaboration_mode=collaboration_mode,
                        members=members,
                        sop_steps=sop_steps,
                        reviewer_member_ref=reviewer_member_ref,
                        max_review_rounds=max_review_rounds,
                        shared_kb_codes=shared_kb_codes,
                        shared_skill_codes=shared_skill_codes,
                        shared_instructions=shared_instructions,
                        visibility=visibility,
                        bind_current_session=bind_current_session,
                    )
                    return json.dumps(res, ensure_ascii=False)

            if "list_agent_teams" not in tool_source_map:

                @ag.tool_plain
                async def list_agent_teams(
                    keyword: str | None = None,
                    collaboration_mode: str | None = None,
                ) -> str:
                    """查询当前用户可见的所有智能体团队与内置开箱团队模板。"""
                    res = await execute_list_agent_teams_tool(
                        owner_id=owner_id,
                        keyword=keyword,
                        collaboration_mode=collaboration_mode,
                    )
                    return json.dumps(res, ensure_ascii=False)

            if "update_agent_team" not in tool_source_map:

                @ag.tool_plain
                async def update_agent_team(
                    team_uid_or_name: str,
                    name: str | None = None,
                    description: str | None = None,
                    collaboration_mode: str | None = None,
                    add_members: list[dict[str, Any]] | None = None,
                    sop_steps: list[dict[str, Any]] | None = None,
                    reviewer_member_ref: str | None = None,
                    max_review_rounds: int | None = None,
                    shared_instructions: str | None = None,
                ) -> str:
                    """更新指定智能体团队配置、切换协作模式、更新 SOP 或追加招募新专家成员。"""
                    res = await execute_update_agent_team_tool(
                        owner_id=owner_id,
                        team_uid_or_name=team_uid_or_name,
                        name=name,
                        description=description,
                        collaboration_mode=collaboration_mode,
                        add_members=add_members,
                        sop_steps=sop_steps,
                        reviewer_member_ref=reviewer_member_ref,
                        max_review_rounds=max_review_rounds,
                        shared_instructions=shared_instructions,
                    )
                    return json.dumps(res, ensure_ascii=False)

            if "delete_agent_team" not in tool_source_map:

                @ag.tool_plain
                async def delete_agent_team(team_uid_or_name: str) -> str:
                    """删除指定智能体团队（保留底层专家 Agent）；支持传精确 team_uid、编码或名称。"""
                    res = await execute_delete_agent_team_tool(owner_id=owner_id, team_uid_or_name=team_uid_or_name)
                    return json.dumps(res, ensure_ascii=False)

            if "activate_team_template" not in tool_source_map:

                @ag.tool_plain
                async def activate_team_template(
                    template_ref: str,
                    custom_name: str | None = None,
                    clone_as_mine: bool = False,
                    bind_current_session: bool = True,
                ) -> str:
                    """激活一个内置开箱智能体团队模板（可直接绑定当前对话或克隆为个人团队）。"""
                    res = await execute_activate_team_template_tool(
                        owner_id=owner_id,
                        session_uid=session_uid,
                        template_ref=template_ref,
                        custom_name=custom_name,
                        clone_as_mine=clone_as_mine,
                        bind_current_session=bind_current_session,
                    )
                    return json.dumps(res, ensure_ascii=False)

        if on_demand_skills_map:

            @ag.tool_plain
            async def load_skill(skill_code: str) -> str:
                """按技能编码按需加载完整技能指南（Markdown）。"""
                sk = all_skills_map.get(skill_code)
                if not sk:
                    return json.dumps(
                        {
                            "ok": False,
                            "error": f"未找到技能 {skill_code}",
                            "available_skills": list(all_skills_map.keys()),
                        },
                        ensure_ascii=False,
                    )
                manifest = sk.get("package_manifest") or []
                payload: dict[str, Any] = {
                    "ok": True,
                    "skill_uid": sk.get("skill_uid") or "",
                    "code": sk["code"],
                    "name": sk.get("name") or sk["code"],
                    "instructions_markdown": sk.get("instructions_markdown") or "",
                }
                if manifest:
                    payload["package_files"] = [
                        {
                            "path": m.get("path"),
                            "category": m.get("category"),
                            "size_bytes": m.get("size_bytes", 0),
                            "is_binary": bool(m.get("is_binary", False)),
                        }
                        for m in manifest
                    ]
                    yp_cfg = load_skill_ypoint_config(sk.get("package_uri"))
                    if yp_cfg.get("templates") or yp_cfg.get("scripts"):
                        payload["ypoint_config"] = yp_cfg
                    payload["runtime_tool_mapping"] = {
                        "read_file": f"read_skill_file(skill_code='{sk['code']}', relative_path='<包内相对路径>')",
                        "run_script": (
                            f"run_skill_script(skill_code='{sk['code']}', script_path='<scripts/...>', "
                            "arguments={...}, cli_args=['<CLI子命令与参数>'], workspace_files={'<相对路径>': '<内容>'})"
                        ),
                        "render_document": (
                            f"render_skill_document(skill_id='{sk.get('skill_uid') or sk['code']}', "
                            "template_path='<assets/templates/...>', fields={...}, filename='<输出文件名.docx>')"
                        ),
                        "sandbox_env_paths": {
                            "uploads_dir": "$YP_UPLOADS_DIR（已自动挂载本会话上传的附件原文件，并自动兼容重写 /mnt/user-data/uploads）",
                            "work_dir": "$YP_WORK_DIR（同会话跨轮次持久化工作区，自动兼容重写 /mnt/user-data/workspace）",
                            "output_dir": "$YP_OUTPUT_DIR（脚本输出到此目录的文件自动存为可下载产物，自动兼容重写 /mnt/user-data/outputs）",
                        },
                        "note": "支持传 skill_code 或 skill_uid；路径必须使用包内相对路径（如 references/...、scripts/...、assets/...）",
                    }
                return json.dumps(payload, ensure_ascii=False)

        if package_skills_map:

            @ag.tool_plain
            async def read_skill_file(skill_code: str, relative_path: str) -> str:
                """按需读取技能包内的参考文档、JSON Schema、示例数据或脚本源码（不适用于二进制模板）。"""
                sk = package_skills_map.get(skill_code) or next(
                    (v for v in package_skills_map.values() if v.get("skill_uid") == skill_code),
                    None,
                )
                if not sk:
                    return json.dumps(
                        {
                            "ok": False,
                            "error": f"未找到含包文件的技能 {skill_code}",
                            "available_skills": list(package_skills_map.keys()),
                        },
                        ensure_ascii=False,
                    )
                try:
                    info = read_skill_package_file(sk.get("package_uri"), sk.get("package_manifest"), relative_path)
                    return json.dumps({"ok": True, "skill_code": sk["code"], **info}, ensure_ascii=False)
                except Exception as exc:
                    return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)

            docx_template_skills = {
                code: s
                for code, s in package_skills_map.items()
                if any(str(m.get("path") or "").lower().endswith(".docx") for m in (s.get("package_manifest") or []))
            }
            if docx_template_skills:

                @ag.tool_plain
                async def render_skill_document(
                    skill_id: str,
                    template_path: str,
                    fields: dict[str, Any],
                    filename: str,
                ) -> str:
                    """将结构化字段渲染进技能包内的 .docx Word 模板，并保存为对话可下载产物文件。"""
                    target_key = str(skill_id or "").strip()
                    sk = docx_template_skills.get(target_key) or next(
                        (v for v in docx_template_skills.values() if v.get("skill_uid") == target_key),
                        None,
                    )
                    if not sk:
                        return json.dumps(
                            {
                                "ok": False,
                                "error": f"未找到包含 .docx 模板的技能: {skill_id}",
                                "available_skills": [{"code": v["code"], "skill_uid": v.get("skill_uid")} for v in docx_template_skills.values()],
                            },
                            ensure_ascii=False,
                        )
                    safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(filename or "report.docx")).strip() or "report.docx"
                    if not safe_name.lower().endswith(".docx"):
                        safe_name = f"{safe_name}.docx"
                    try:
                        docx_bytes = render_skill_docx_template(
                            package_uri=sk.get("package_uri"),
                            template_path=template_path,
                            fields=fields,
                        )
                        art = await create_binary_run_artifact(
                            session_uid=session_uid,
                            root_run_uid=root_run_uid,
                            run_uid=run_uid,
                            name=safe_name,
                            raw_bytes=docx_bytes,
                            kind=ArtifactKind.FILE,
                            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                            metadata={
                                "skill_code": sk["code"],
                                "skill_uid": sk.get("skill_uid"),
                                "template_path": template_path,
                            },
                        )
                        artifact_uids.append(art["artifact_uid"])
                        created_artifacts_meta.append(art)
                        return json.dumps(
                            {
                                "ok": True,
                                "artifact_uid": art["artifact_uid"],
                                "name": art["name"],
                                "size_bytes": art["size_bytes"],
                                "download_url": f"/api/v1/artifacts/{art['artifact_uid']}/download",
                            },
                            ensure_ascii=False,
                        )
                    except Exception as exc:
                        detail = getattr(exc, "detail", str(exc))
                        return json.dumps({"ok": False, "error": str(detail)}, ensure_ascii=False)

        if file_attachments_map:

            def _resolve_att(att_key: str) -> Attachment | None:
                clean_k = str(att_key or "").strip()
                if clean_k in file_attachments_map:
                    return file_attachments_map[clean_k]
                for item in file_attachments_map.values():
                    if item.filename == clean_k:
                        return item
                if len(file_attachments_map) == 1 and not clean_k:
                    return next(iter(file_attachments_map.values()))
                return None

            @ag.tool_plain
            async def get_attachment_outline(attachment_uid: str) -> str:
                """获取用户上传长文档的完整目录索引、总字数、页数与扫描页信息。"""
                att_obj = _resolve_att(attachment_uid)
                if not att_obj:
                    return json.dumps(
                        {
                            "ok": False,
                            "error": f"未找到附件 {attachment_uid}",
                            "available_attachments": [{"attachment_uid": a.attachment_uid, "filename": a.filename} for a in file_attachments_map.values()],
                        },
                        ensure_ascii=False,
                    )
                return json.dumps({"ok": True, **document_indexer.get_attachment_outline(att_obj)}, ensure_ascii=False)

            @ag.tool_plain
            async def read_attachment_section(
                attachment_uid: str,
                section_id: str | None = None,
                start_page: int | None = None,
                end_page: int | None = None,
                start_char: int | None = None,
                max_chars: int = 12000,
            ) -> str:
                """按章节编号（section_id）、PDF 页码范围（start_page/end_page）或字符偏移（start_char）分段精读长文档正文。"""
                att_obj = _resolve_att(attachment_uid)
                if not att_obj:
                    return json.dumps(
                        {
                            "ok": False,
                            "error": f"未找到附件 {attachment_uid}",
                            "available_attachments": [{"attachment_uid": a.attachment_uid, "filename": a.filename} for a in file_attachments_map.values()],
                        },
                        ensure_ascii=False,
                    )
                res = document_indexer.read_attachment_section(
                    att_obj,
                    section_id=section_id,
                    start_page=start_page,
                    end_page=end_page,
                    start_char=start_char,
                    max_chars=max_chars,
                )
                return json.dumps(res, ensure_ascii=False)

            @ag.tool_plain
            async def search_attachment(attachment_uid: str, query: str, max_hits: int = 10) -> str:
                """在用户上传的长文档全文中按关键词检索，返回命中的章节、页码与上下文摘要。"""
                att_obj = _resolve_att(attachment_uid)
                if not att_obj:
                    return json.dumps(
                        {
                            "ok": False,
                            "error": f"未找到附件 {attachment_uid}",
                            "available_attachments": [{"attachment_uid": a.attachment_uid, "filename": a.filename} for a in file_attachments_map.values()],
                        },
                        ensure_ascii=False,
                    )
                res = document_indexer.search_attachment_text(att_obj, query, max_hits=max_hits)
                return json.dumps(res, ensure_ascii=False)

            @ag.tool_plain
            async def ocr_attachment_pages(attachment_uid: str, start_page: int = 1, end_page: int = 3) -> str:
                """对扫描 PDF 附件的指定页码范围（单次最多 5 页）执行视觉 OCR 识别并写回文档索引。"""
                att_obj = _resolve_att(attachment_uid)
                if not att_obj:
                    return json.dumps(
                        {
                            "ok": False,
                            "error": f"未找到附件 {attachment_uid}",
                            "available_attachments": [{"attachment_uid": a.attachment_uid, "filename": a.filename} for a in file_attachments_map.values()],
                        },
                        ensure_ascii=False,
                    )
                try:
                    async with AsyncSessionLocal() as db:
                        fresh_att = (
                            (
                                await db.execute(
                                    select(Attachment).where(
                                        Attachment.attachment_uid == att_obj.attachment_uid,
                                        Attachment.is_deleted == 0,
                                    )
                                )
                            )
                            .scalars()
                            .first()
                        )
                        if not fresh_att:
                            return json.dumps({"ok": False, "error": "附件不存在或已被删除"}, ensure_ascii=False)
                        ocr_res = await document_indexer.ocr_pdf_attachment_pages(
                            db,
                            fresh_att,
                            start_page=start_page,
                            end_page=end_page,
                            max_pages=5,
                            preferred_model_cfg=active_model_cfg,
                        )
                        file_attachments_map[fresh_att.attachment_uid] = fresh_att
                        return json.dumps(ocr_res, ensure_ascii=False)
                except Exception as exc:
                    detail = getattr(exc, "detail", str(exc))
                    return json.dumps({"ok": False, "error": str(detail)}, ensure_ascii=False)

        if bound_kbs:

            @ag.tool_plain
            async def search_knowledge_base(query: str, kb_code: str | None = None, top_k: int = 5) -> str:
                """从已挂载的知识库中检索与 query 最相关的文档片段（支持语义向量 + 关键词混合召回）。"""
                target_kbs = bound_kbs
                if kb_code:
                    filtered = [k for k in bound_kbs if kb_code in {k.get("code"), k.get("kb_uid"), k.get("name")}]
                    if filtered:
                        target_kbs = filtered
                target_uids = [str(k["kb_uid"]) for k in target_kbs]
                eff_top_k = max(1, min(int(top_k or target_kbs[0].get("top_k") or 5), 20))
                eff_mode = str(target_kbs[0].get("retrieval_mode") or "hybrid") if len(target_kbs) == 1 else "hybrid"
                eff_threshold = float(target_kbs[0].get("score_threshold") or 0.0) if len(target_kbs) == 1 else 0.0
                try:
                    async with AsyncSessionLocal() as db:
                        res = await rag_service.retrieve_from_knowledge_bases(
                            db,
                            kb_uids=target_uids,
                            query=query,
                            top_k=eff_top_k,
                            retrieval_mode=eff_mode,
                            score_threshold=min(eff_threshold, 0.2),
                        )
                    tool_hits: list[dict[str, Any]] = []
                    citations_updated = False
                    for h in res["hits"]:
                        key = (str(h["doc_uid"]), int(h["chunk_index"]))
                        c_idx = citation_index_by_key.get(key)
                        if c_idx is None:
                            c_idx = len(collected_citations) + 1
                            citation_index_by_key[key] = c_idx
                            collected_citations.append(
                                {
                                    "citation_index": c_idx,
                                    "kb_uid": h["kb_uid"],
                                    "kb_code": h["kb_code"],
                                    "kb_name": h["kb_name"],
                                    "doc_uid": h["doc_uid"],
                                    "filename": h["filename"],
                                    "doc_title": h.get("doc_title") or h["filename"],
                                    "section_title": h.get("section_title") or "",
                                    "chunk_uid": h["chunk_uid"],
                                    "chunk_index": h["chunk_index"],
                                    "score": h["score"],
                                    "semantic_score": h.get("semantic_score", 0.0),
                                    "keyword_score": h.get("keyword_score", 0.0),
                                    "content_text": h["content_text"],
                                }
                            )
                            citations_updated = True
                        tool_hits.append(
                            {
                                "citation_index": c_idx,
                                "kb_name": h["kb_name"],
                                "kb_code": h["kb_code"],
                                "filename": h["filename"],
                                "doc_title": h.get("doc_title") or h["filename"],
                                "section_title": h.get("section_title") or "",
                                "chunk_index": h["chunk_index"],
                                "score": h["score"],
                                "content_text": h["content_text"],
                            }
                        )
                    if citations_updated and not is_subagent:
                        await run_event_bus.publish(
                            session_uid=session_uid,
                            root_run_uid=root_run_uid,
                            run_uid=run_uid,
                            payload=ag_ui_mapper.state_delta([{"op": "replace", "path": "/citations", "value": list(collected_citations)}]),
                        )
                    return json.dumps(
                        {
                            "ok": True,
                            "query": res["query"],
                            "retrieval_mode": res["retrieval_mode"],
                            "used_vector": res["used_vector"],
                            "warning": res.get("warning"),
                            "hits": tool_hits,
                        },
                        ensure_ascii=False,
                    )
                except Exception as exc:
                    return json.dumps(
                        {
                            "ok": False,
                            "error": f"知识库检索失败（{type(exc).__name__}）：{str(exc)[:180]}",
                            "hits": [],
                        },
                        ensure_ascii=False,
                    )

        @ag.tool_plain
        async def create_plan(titles: list[str]) -> str:
            """先拆解当前任务为清晰步骤清单并实时展示给用户。"""
            items = [{"title": t, "state": PlanTaskState.PENDING, "progress_percent": 0} for t in titles]
            created = await create_plan_tasks(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=run_uid,
                agent_name=agent_name,
                items=items,
            )
            return json.dumps(created, ensure_ascii=False)

        @ag.tool_plain
        async def mark_task_progress(task_uid: str, state: str, progress_percent: int = 100) -> str:
            """更新指定任务拆解项的状态（in_progress / completed / failed）与进度。"""
            parsed = PlanTaskState(state) if state in PlanTaskState._value2member_map_ else PlanTaskState.IN_PROGRESS
            updated = await update_plan_task(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=run_uid,
                agent_name=agent_name,
                task_uid=task_uid,
                state=parsed,
                progress_percent=progress_percent,
            )
            if not any(t.get("task_uid") == task_uid for t in updated):
                return json.dumps(
                    {
                        "ok": False,
                        "error": f"未找到任务 {task_uid}，请先调用 create_plan 创建任务或使用已返回的 task_uid。",
                        "existing_tasks": updated,
                    },
                    ensure_ascii=False,
                )
            return json.dumps(updated, ensure_ascii=False)

        @ag.tool_plain
        async def save_artifact(name: str, content: str, kind: str = "markdown") -> str:
            """将报告、代码或结构化文档保存为可预览的产物（Artifact）。"""
            clean_name = str(name or "").strip() or "artifact.md"
            if clean_name.lower().endswith(".xlsx"):
                try:
                    xlsx_bytes, sheet_count, total_rows = build_xlsx_bytes_from_text(content)
                except Exception as exc:
                    return json.dumps(
                        {
                            "ok": False,
                            "error": f"转换为 .xlsx 二进制工作簿失败：{exc}；请改用 save_excel_artifact 传入结构化 sheets。",
                        },
                        ensure_ascii=False,
                    )
                safe_xlsx = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", clean_name).strip() or "report.xlsx"
                art = await create_binary_run_artifact(
                    session_uid=session_uid,
                    root_run_uid=root_run_uid,
                    run_uid=run_uid,
                    name=safe_xlsx,
                    raw_bytes=xlsx_bytes,
                    kind=ArtifactKind.FILE,
                    mime_type=XLSX_MIME_TYPE,
                    metadata={"sheet_count": sheet_count, "total_rows": total_rows, "converted_via": "save_artifact"},
                )
                artifact_uids.append(art["artifact_uid"])
                created_artifacts_meta.append(art)
                return json.dumps(
                    {
                        **art,
                        "ok": True,
                        "sheet_count": sheet_count,
                        "total_rows": total_rows,
                        "download_url": f"/api/v1/artifacts/{art['artifact_uid']}/download",
                    },
                    ensure_ascii=False,
                )

            art_kind = ArtifactKind(kind) if kind in ArtifactKind._value2member_map_ else ArtifactKind.MARKDOWN
            art = await create_run_artifact(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=run_uid,
                name=clean_name,
                content_text=content,
                kind=art_kind,
            )
            artifact_uids.append(art["artifact_uid"])
            created_artifacts_meta.append(art)
            return json.dumps(art, ensure_ascii=False)

        @ag.tool_plain
        async def save_excel_artifact(name: str, sheets: list[dict[str, Any]]) -> str:
            """生成结构化多工作表 Excel (.xlsx) 文件并保存为可在线表格预览和下载的产物。

            Args:
                name: 输出文件名（会自动补全 .xlsx 后缀），例如 '季度销售汇总.xlsx'。
                sheets: 工作表数组，每项支持 {"name": "工作表名", "headers": ["列1", "列2"], "rows": [[值1, 值2]]}，rows 也支持对象列表。
            """
            safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(name or "report.xlsx")).strip() or "report.xlsx"
            if not safe_name.lower().endswith(".xlsx"):
                safe_name = f"{safe_name}.xlsx"
            try:
                xlsx_bytes, sheet_count, total_rows = build_xlsx_bytes(sheets)
                art = await create_binary_run_artifact(
                    session_uid=session_uid,
                    root_run_uid=root_run_uid,
                    run_uid=run_uid,
                    name=safe_name,
                    raw_bytes=xlsx_bytes,
                    kind=ArtifactKind.FILE,
                    mime_type=XLSX_MIME_TYPE,
                    metadata={"sheet_count": sheet_count, "total_rows": total_rows},
                )
                artifact_uids.append(art["artifact_uid"])
                created_artifacts_meta.append(art)
                return json.dumps(
                    {
                        "ok": True,
                        "artifact_uid": art["artifact_uid"],
                        "name": art["name"],
                        "size_bytes": art["size_bytes"],
                        "sheet_count": sheet_count,
                        "total_rows": total_rows,
                        "download_url": f"/api/v1/artifacts/{art['artifact_uid']}/download",
                    },
                    ensure_ascii=False,
                )
            except Exception as exc:
                return json.dumps({"ok": False, "error": f"生成 Excel (.xlsx) 失败：{exc}"}, ensure_ascii=False)

        if runtime_settings.get("enable_subagent_delegation", True) and depth < max_depth:

            @ag.tool_plain
            async def discover_subagents(query: str) -> str:
                """按任务关键词动态搜索全平台可用子 Agent 及其擅长领域。"""
                async with AsyncSessionLocal() as db:
                    actor = await _load_actor(db, owner_id)
                    all_avail = await load_available_subagents(db, exclude_agent_uids=chain_uids, actor=actor)
                routing = match_subagents_for_message(query, all_avail, max_candidates=6)
                return json.dumps(
                    [
                        {
                            "code": c["alias_name"],
                            "name": c["name"],
                            "description": c["delegation_description"],
                            "tags": c.get("tags") or [],
                            "match_reasons": c.get("match_reasons") or [],
                        }
                        for c in routing["matched_candidates"]
                    ],
                    ensure_ascii=False,
                )

            @ag.tool_plain
            async def delegate_subagent(agent_code: str, task: str) -> str:
                """按子 Agent 编码或名称动态委派专业子 Agent 执行独立子任务并返回汇总结果。"""
                spec = bound_subagents.get(agent_code)
                if not spec:
                    for candidate in bound_subagents.values():
                        if candidate.get("agent_uid") == agent_code or candidate.get("name") == agent_code:
                            spec = candidate
                            break
                if not spec:
                    async with AsyncSessionLocal() as db:
                        actor = await _load_actor(db, owner_id)
                        all_avail = await load_available_subagents(db, exclude_agent_uids=chain_uids, actor=actor)
                    for candidate in all_avail:
                        if agent_code in {candidate["alias_name"], candidate["agent_uid"], candidate["name"]}:
                            spec = candidate
                            break
                if not spec:
                    return json.dumps(
                        {
                            "ok": False,
                            "error": f"未找到可用的子 Agent: {agent_code}（或该 Agent 已在当前调用链中），请直接完成当前任务或先调用 discover_subagents。",
                        },
                        ensure_ascii=False,
                    )

                effective_task = task
                active_sop_stage: tuple[int, dict[str, Any]] | None = None
                is_parallel_review_reviewer = False
                curr_review_round = 0

                if (
                    team_cfg is not None
                    and team_mode == "pipeline"
                    and team_sop_steps
                    and not team_workflow_state.get("pipeline_aborted_by_user")
                ):
                    next_idx = int(team_workflow_state.get("next_sop_index") or 0)
                    if next_idx < len(team_sop_steps):
                        expected_step = team_sop_steps[next_idx]
                        expected_uid = str(expected_step.get("agent_uid") or "")
                        if expected_uid and spec.get("agent_uid") != expected_uid:
                            exp_code = str(expected_step.get("agent_code") or expected_uid)
                            exp_title = str(expected_step.get("title") or f"阶段 {next_idx + 1}")
                            return json.dumps(
                                {
                                    "ok": False,
                                    "guardrail": "pipeline_order_violation",
                                    "expected_stage_index": next_idx + 1,
                                    "expected_step_id": str(expected_step.get("step_id") or f"step_{next_idx + 1}"),
                                    "expected_stage_title": exp_title,
                                    "expected_agent_code": exp_code,
                                    "error": (
                                        f"当前团队处于「顺序接力 SOP (pipeline)」模式，禁止跳步执行！"
                                        f"请先执行第 {next_idx + 1}/{len(team_sop_steps)} 阶段《{exp_title}》（委派 `{exp_code}`）。"
                                    ),
                                },
                                ensure_ascii=False,
                            )
                        active_sop_stage = (next_idx, expected_step)
                        stage_parts = [f"【SOP 阶段 {next_idx + 1}/{len(team_sop_steps)}：{expected_step.get('title') or f'阶段 {next_idx + 1}'}】"]
                        step_instr = str(expected_step.get("instruction") or "").strip()
                        if step_instr:
                            stage_parts.append(f"阶段执行规范：{step_instr}")
                        stage_parts.append(f"当前阶段任务：{task}")
                        completed_prior = list(team_workflow_state.get("completed_stages") or [])
                        if completed_prior:
                            handoff_lines = ["【前序已完成 SOP 阶段交接摘要】"]
                            for prev in completed_prior:
                                prev_arts = ", ".join(prev.get("artifact_uids") or [])
                                art_note = f"（关联产物：{prev_arts}）" if prev_arts else ""
                                handoff_lines.append(
                                    f"- 阶段 {int(prev.get('index', 0)) + 1}《{prev.get('title') or ''}》"
                                    f"（{prev.get('agent_name') or ''}）{art_note}：\n{str(prev.get('summary') or '')[:1500]}"
                                )
                            stage_parts.append("\n".join(handoff_lines))
                        effective_task = "\n\n".join(stage_parts)

                elif team_cfg is not None and team_mode == "parallel_review" and team_reviewer_uid:
                    if spec.get("agent_uid") == team_reviewer_uid:
                        is_parallel_review_reviewer = True
                        if team_has_non_reviewer_members and int(team_workflow_state.get("specialist_completed_count") or 0) == 0:
                            return json.dumps(
                                {
                                    "ok": False,
                                    "guardrail": "reviewer_before_specialist",
                                    "error": "门下省质检模式下，必须在至少一位执行专家完成初稿后才能调用质检审核官！请先调用 delegate_subagent 委派执行专家。",
                                },
                                ensure_ascii=False,
                            )
                        curr_review_round = int(team_workflow_state.get("review_rounds") or 0)
                        if curr_review_round >= team_max_review_rounds:
                            return json.dumps(
                                {
                                    "ok": False,
                                    "guardrail": "max_review_rounds_reached",
                                    "max_review_rounds": team_max_review_rounds,
                                    "last_review_verdict": team_workflow_state.get("last_review_verdict"),
                                    "error": (
                                        f"已达到最大质检审核轮次上限（{team_max_review_rounds} 轮），"
                                        "请勿继续循环送审，直接结合既有审核意见收敛输出最终答复。"
                                    ),
                                },
                                ensure_ascii=False,
                            )
                        rev_parts = [
                            f"【门下省质检审核 · 第 {curr_review_round + 1}/{team_max_review_rounds} 轮】",
                            "请严格审查以下方案/初稿的完整性、准确性、风险与可执行性。"
                            "在审核报告末尾必须显式输出唯一裁决标记：[VERDICT: PASS]（通过）或 [VERDICT: REJECT]（打回重做并列明整改清单）。",
                            f"待审核内容与要求：\n{task}",
                        ]
                        spec_outs = list(team_workflow_state.get("specialist_outputs") or [])
                        if spec_outs:
                            out_lines = ["【执行专家产出汇总】"]
                            for item in spec_outs[-6:]:
                                out_lines.append(f"- {item.get('agent_name') or ''}：\n{str(item.get('summary') or '')[:1200]}")
                            rev_parts.append("\n".join(out_lines))
                        effective_task = "\n\n".join(rev_parts)

                nonlocal subagent_invoked_count
                subagent_invoked_count += 1
                res = await _spawn_and_run_subagent(
                    session_uid=session_uid,
                    root_run_uid=root_run_uid,
                    parent_run_uid=run_uid,
                    parent_tool_call_id=f"call_{shortuuid.uuid()[:12]}",
                    parent_depth=depth,
                    max_depth=max_depth,
                    subagent_spec=spec,
                    task_prompt=effective_task,
                    thinking_mode=thinking_mode,
                    ancestor_agent_uids=chain_uids,
                    subagent_semaphore=sem,
                    owner_id=owner_id,
                    enable_web_search_override=bool(runtime_settings.get("enable_web_search", True)),
                    parent_team_context=snapshot.get("team") if isinstance(snapshot.get("team"), dict) else None,
                    model_uid_override=subagent_model_uid_override,
                )
                child_u = res.pop("_token_usage", None)
                if isinstance(child_u, dict) and child_u:
                    c_in = int(child_u.get("input_tokens") or 0)
                    c_out = int(child_u.get("output_tokens") or 0)
                    c_tot = int(child_u.get("total_tokens") or (c_in + c_out))
                    subagent_usage_totals["input_tokens"] += c_in
                    subagent_usage_totals["output_tokens"] += c_out
                    subagent_usage_totals["total_tokens"] += c_tot
                    subagent_usage_totals["llm_requests"] += int(child_u.get("llm_requests") or 0)
                    subagent_usage_totals["tool_calls"] += int(child_u.get("tool_calls") or 0)

                if res.get("ok"):
                    if active_sop_stage is not None:
                        st_idx, st_cfg = active_sop_stage
                        st_title = str(st_cfg.get("title") or f"阶段 {st_idx + 1}")
                        st_id = str(st_cfg.get("step_id") or f"step_{st_idx + 1}")
                        stage_rec = {
                            "index": st_idx,
                            "step_id": st_id,
                            "title": st_title,
                            "agent_uid": str(spec.get("agent_uid") or ""),
                            "agent_name": str(res.get("agent_name") or spec.get("name") or ""),
                            "summary": str(res.get("summary") or "")[:2000],
                            "artifact_uids": list(res.get("artifact_uids") or []),
                        }
                        team_workflow_state.setdefault("completed_stages", []).append(stage_rec)
                        team_workflow_state["next_sop_index"] = st_idx + 1
                        res["sop_stage"] = {
                            "stage_number": st_idx + 1,
                            "total_stages": len(team_sop_steps),
                            "step_id": st_id,
                            "title": st_title,
                        }
                        if bool(st_cfg.get("require_confirmation")) and not is_scheduled:
                            confirm_meta = {
                                "title": f"SOP 阶段确认（{st_idx + 1}/{len(team_sop_steps)}）：{st_title}",
                                "question": (
                                    f"第 {st_idx + 1}/{len(team_sop_steps)} 阶段《{st_title}》"
                                    f"（执行专家：{stage_rec['agent_name']}）已完成，请确认是否继续推进？"
                                ),
                                "context": stage_rec["summary"][:600] or "该阶段已执行完毕。",
                                "options": ["确认继续下一阶段", "补充修改意见后继续", "终止后续阶段直接汇总"],
                                "multi_select": False,
                                "allow_custom": True,
                                "placeholder": "可选：输入对后续阶段的补充指令或修改意见…",
                                "_sop_stage_result": res,
                            }
                            raise CallDeferred(metadata=confirm_meta, kind="question")
                    elif team_cfg is not None and team_mode == "parallel_review" and team_reviewer_uid:
                        if is_parallel_review_reviewer:
                            verdict = _parse_review_verdict(str(res.get("summary") or ""))
                            team_workflow_state["review_rounds"] = curr_review_round + 1
                            team_workflow_state["last_review_verdict"] = verdict
                            team_workflow_state["last_review_summary"] = str(res.get("summary") or "")[:1500]
                            team_workflow_state["reworked_after_last_reject"] = False
                            res["review_verdict"] = verdict
                            res["review_round"] = curr_review_round + 1
                            res["max_review_rounds"] = team_max_review_rounds
                        else:
                            team_workflow_state["specialist_completed_count"] = int(team_workflow_state.get("specialist_completed_count") or 0) + 1
                            team_workflow_state.setdefault("specialist_outputs", []).append(
                                {
                                    "agent_uid": str(spec.get("agent_uid") or ""),
                                    "agent_name": str(res.get("agent_name") or spec.get("name") or ""),
                                    "summary": str(res.get("summary") or "")[:1500],
                                    "artifact_uids": list(res.get("artifact_uids") or []),
                                }
                            )
                            if team_workflow_state.get("last_review_verdict") == "REJECT":
                                team_workflow_state["reworked_after_last_reject"] = True

                return json.dumps(res, ensure_ascii=False)

        if team_cfg is not None and team_mode in {"pipeline", "parallel_review"}:

            @ag.output_validator
            async def _enforce_team_workflow_guardrails(output: Any) -> Any:
                nonlocal workflow_retry_count
                if isinstance(output, DeferredToolRequests):
                    return output
                if workflow_retry_count >= max_workflow_retries:
                    return output

                if team_mode == "pipeline" and team_sop_steps and not team_workflow_state.get("pipeline_aborted_by_user"):
                    next_idx = int(team_workflow_state.get("next_sop_index") or 0)
                    if next_idx < len(team_sop_steps):
                        nxt = team_sop_steps[next_idx]
                        nxt_code = str(nxt.get("agent_code") or nxt.get("agent_uid") or "")
                        nxt_title = str(nxt.get("title") or f"阶段 {next_idx + 1}")
                        workflow_retry_count += 1
                        if text_buf:
                            await _publish_text_chunk("\n\n", already_filtered=True)
                        raise ModelRetry(
                            f"【SOP 流程守卫】当前团队为顺序接力 SOP 模式，尚有第 {next_idx + 1}/{len(team_sop_steps)} 阶段"
                            f"《{nxt_title}》未执行！请立即调用 delegate_subagent 委派 `{nxt_code}` 完成该阶段，严禁提前结束。"
                        )

                elif team_mode == "parallel_review" and team_reviewer_uid:
                    if team_has_non_reviewer_members and int(team_workflow_state.get("specialist_completed_count") or 0) == 0:
                        workflow_retry_count += 1
                        if text_buf:
                            await _publish_text_chunk("\n\n", already_filtered=True)
                        raise ModelRetry(
                            "【门下省质检守卫】当前团队为「并行 + 门下省质检」模式，尚未委派任何执行专家产出初稿。"
                            "请先调用 delegate_subagent 委派至少一位执行专家，再提交质检审核官审核。"
                        )
                    if int(team_workflow_state.get("review_rounds") or 0) == 0:
                        workflow_retry_count += 1
                        if text_buf:
                            await _publish_text_chunk("\n\n", already_filtered=True)
                        raise ModelRetry(
                            f"【门下省质检守卫】你尚未将初稿提交给质检审核官 `{team_reviewer_code}`！"
                            f"请立即调用 delegate_subagent 委派 `{team_reviewer_code}` 进行强制质检审核，通过后方可输出最终答复。"
                        )
                    curr_r = int(team_workflow_state.get("review_rounds") or 0)
                    if team_workflow_state.get("last_review_verdict") == "REJECT" and curr_r < team_max_review_rounds:
                        workflow_retry_count += 1
                        if text_buf:
                            await _publish_text_chunk("\n\n", already_filtered=True)
                        raise ModelRetry(
                            f"【门下省质检打回】第 {curr_r}/{team_max_review_rounds} 轮审核结论为 [VERDICT: REJECT]。"
                            "请先根据审核意见修正方案（可重新委派执行专家返工），"
                            f"然后再次调用 delegate_subagent 提交 `{team_reviewer_code}` 进行第 {curr_r + 1} 轮复审！"
                        )

                return output

        return ag

    multimodal_prompt, turn_att_stats = _prepare_multimodal_turn_input(
        user_prompt,
        attachments,
        supports_vision=bool(active_model_cfg.get("supports_vision", False)),
    )
    current_prompt: Any = multimodal_prompt
    deferred_results_obj: Any = None
    resumed_tool_call_ids: set[str] = set()
    denied_tool_call_ids: set[str] = set()

    if resume_entries and not is_subagent:
        async with AsyncSessionLocal() as db:
            run_obj = (await db.execute(select(AgentRun).where(AgentRun.run_uid == run_uid))).scalars().first()
            run_input_payload = (run_obj.input_payload_json or {}) if run_obj else {}
            saved_wf_state = run_input_payload.get("team_workflow_state")
            if isinstance(saved_wf_state, dict):
                team_workflow_state.update(saved_wf_state)
            deferred_raw = run_input_payload.get("deferred_messages_json")
            deferred_reasoning = str(run_input_payload.get("deferred_reasoning_text") or "")
            resolved_ints = (
                (
                    await db.execute(
                        select(RunInterrupt)
                        .where(
                            RunInterrupt.root_run_uid == root_run_uid,
                            RunInterrupt.state != InterruptState.PENDING,
                            RunInterrupt.is_deleted == 0,
                        )
                        .order_by(RunInterrupt.id.asc())
                    )
                )
                .scalars()
                .all()
            )

        if deferred_raw:
            if deferred_reasoning:
                reasoning_buf.append(deferred_reasoning)
            pydantic_history = list(ModelMessagesTypeAdapter.validate_python(deferred_raw))
            current_prompt = None
            pending_tc_ids: set[str] = set()
            for hist_msg in reversed(pydantic_history):
                if isinstance(hist_msg, ModelResponse):
                    for part in hist_msg.parts:
                        if isinstance(part, ToolCallPart) and getattr(part, "tool_call_id", None):
                            pending_tc_ids.add(str(part.tool_call_id))
                    break
            approvals_map: dict[str, Any] = {}
            calls_map: dict[str, Any] = {}
            intr_by_uid = {i.interrupt_uid: i for i in resolved_ints}
            for intr in resolved_ints:
                tc_id = intr.tool_call_id
                if not tc_id:
                    continue
                if pending_tc_ids and tc_id not in pending_tc_ids:
                    continue
                resumed_tool_call_ids.add(tc_id)
                res_payload = intr.resolution_payload_json or {}
                if intr.kind == InterruptKind.USER_INPUT:
                    tool_return_str, _ = _format_ask_user_tool_result(res_payload, intr.state)
                    saved_stage_res = (intr.request_payload_json or {}).get("_sop_stage_result")
                    if isinstance(saved_stage_res, dict):
                        try:
                            ans_obj = json.loads(tool_return_str)
                        except json.JSONDecodeError:
                            ans_obj = {"answer_text": tool_return_str}
                        if intr.state == InterruptState.CANCELLED or "终止后续阶段" in str(ans_obj.get("answer_text") or ""):
                            team_workflow_state["pipeline_aborted_by_user"] = True
                        calls_map[tc_id] = json.dumps(
                            {
                                **saved_stage_res,
                                "human_stage_confirmation": ans_obj,
                                "pipeline_aborted": bool(team_workflow_state.get("pipeline_aborted_by_user")),
                            },
                            ensure_ascii=False,
                        )
                    else:
                        calls_map[tc_id] = tool_return_str
                elif intr.state == InterruptState.APPROVED or res_payload.get("approved") is True:
                    approvals_map[tc_id] = ToolApproved()
                else:
                    denied_tool_call_ids.add(tc_id)
                    reason = str(res_payload.get("reason") or "").strip()
                    approvals_map[tc_id] = ToolDenied(message=reason or "用户拒绝执行该高风险工具调用，请勿再次尝试并向用户说明未执行原因。")
            for entry in resume_entries:
                tc_id = str(entry.get("toolCallId") or "").strip()
                if not tc_id or tc_id in approvals_map or tc_id in calls_map:
                    continue
                if pending_tc_ids and tc_id not in pending_tc_ids:
                    continue
                resumed_tool_call_ids.add(tc_id)
                p_obj = entry.get("payload") or {}
                matched_intr = intr_by_uid.get(str(entry.get("interruptId") or ""))
                is_user_input_entry = (matched_intr is not None and matched_intr.kind == InterruptKind.USER_INPUT) or (
                    "approved" not in p_obj and any(k in p_obj for k in ("selected_options", "custom_text", "answer_text", "skipped"))
                )
                if is_user_input_entry:
                    entry_state = InterruptState.CANCELLED if entry.get("status") == "cancelled" else InterruptState.RESOLVED
                    tool_return_str, _ = _format_ask_user_tool_result(p_obj, entry_state)
                    saved_stage_res = (matched_intr.request_payload_json or {}).get("_sop_stage_result") if matched_intr else None
                    if isinstance(saved_stage_res, dict):
                        try:
                            ans_obj = json.loads(tool_return_str)
                        except json.JSONDecodeError:
                            ans_obj = {"answer_text": tool_return_str}
                        if entry_state == InterruptState.CANCELLED or "终止后续阶段" in str(ans_obj.get("answer_text") or ""):
                            team_workflow_state["pipeline_aborted_by_user"] = True
                        calls_map[tc_id] = json.dumps(
                            {
                                **saved_stage_res,
                                "human_stage_confirmation": ans_obj,
                                "pipeline_aborted": bool(team_workflow_state.get("pipeline_aborted_by_user")),
                            },
                            ensure_ascii=False,
                        )
                    else:
                        calls_map[tc_id] = tool_return_str
                elif p_obj.get("approved") is True and entry.get("status") != "cancelled":
                    approvals_map[tc_id] = ToolApproved()
                else:
                    denied_tool_call_ids.add(tc_id)
                    reason = str(p_obj.get("reason") or "").strip()
                    approvals_map[tc_id] = ToolDenied(message=reason or "用户拒绝执行该高风险工具调用，请勿再次尝试并向用户说明未执行原因。")
            if reasoning_buf:
                pending_reasoning_divider = "\n\n--- 收到用户回答后继续思考 ---\n\n" if calls_map else "\n\n--- 收到审批结果后继续思考 ---\n\n"
            deferred_results_obj = DeferredToolResults(approvals=approvals_map, calls=calls_map)

    pending_deferred_req: Any = None
    deferred_all_messages: list[Any] = []
    enqueue_id_to_item: dict[str, ContextSupplementItem] = {}
    injected_msg_uids: set[str] = set()
    injected_supplement_texts: list[str] = []
    streamed_tool_start_ids: set[str] = set()
    mcp_connect_ms = 0

    def _build_checkpoint_recovery_prompt(reason_notice: str) -> str:
        tool_lines = "\n".join(f"- 工具 `{rec['tool_name']}` 已完成，返回摘要：{rec['result_preview']}" for rec in completed_tool_records[-8:])
        art_lines = "\n".join(f"- 产物 `{a['name']}`（artifact_uid={a['artifact_uid']}）已保存" for a in created_artifacts_meta)
        supp_lines = "\n".join(f"- 用户补充要求：{s}" for s in injected_supplement_texts)
        return (
            f"用户原始请求：{user_prompt}\n\n"
            f"本轮已成功完成以下工具调用、产物与补充要求：\n{tool_lines}\n{art_lines}\n{supp_lines}\n\n"
            f"{reason_notice}请不要重复调用已完成工具或重复保存同一产物，直接基于上述结果完成最终清晰回复。"
        )

    async def _try_activate_fallback(reason_exc: BaseException) -> bool:
        nonlocal active_model_cfg, provider_cfg, api_key, base_url, provider_type
        nonlocal fallback_used, fallback_info, current_prompt, turn_att_stats
        if fallback_used or run_executor.is_cancelled(root_run_uid):
            return False
        if "".join(text_buf).strip():
            return False
        fb_candidate = snapshot.get("fallback_model")
        if not fb_candidate and primary_model_cfg.get("fallback_model_uid"):
            fb_candidate = await _load_fallback_model_cfg_from_db(
                primary_model_cfg.get("fallback_model_uid"),
                owner_id=owner_id,
            )
        if (
            not isinstance(fb_candidate, dict)
            or fb_candidate.get("model_uid") == primary_model_cfg.get("model_uid")
            or fb_candidate.get("provider_code") == "local_demo"
        ):
            return False
        try:
            fb_provider_cfg, fb_api_key, fb_base_url, fb_provider_type = await _resolve_candidate_runtime(fb_candidate)
        except Exception as fb_cred_exc:
            logger.warning(f"备用模型凭据校验失败，放弃降级: root_run_uid={root_run_uid}, fallback_model={fb_candidate.get('model_code')}, err={fb_cred_exc}")
            return False

        active_model_cfg = fb_candidate
        provider_cfg = fb_provider_cfg
        api_key = fb_api_key
        base_url = fb_base_url
        provider_type = fb_provider_type
        fallback_used = True
        fallback_info = {
            "from_model_uid": primary_model_cfg.get("model_uid") or "",
            "from_model_code": primary_model_cfg.get("model_code") or "",
            "from_display_name": primary_model_cfg.get("display_name") or primary_model_cfg.get("model_code") or "",
            "to_model_uid": fb_candidate.get("model_uid") or "",
            "to_model_code": fb_candidate.get("model_code") or "",
            "to_display_name": fb_candidate.get("display_name") or fb_candidate.get("model_code") or "",
            "reason": _summarize_fallback_reason(reason_exc),
        }
        logger.warning(
            f"主模型调用失败，已自动降级切换至备用模型: root_run_uid={root_run_uid}, "
            f"from={fallback_info['from_model_code']}, to={fallback_info['to_model_code']}, "
            f"reason={fallback_info['reason']}"
        )
        if not is_subagent:
            await run_event_bus.publish(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=run_uid,
                payload=ag_ui_mapper.step_started("switching_fallback_model"),
            )
        if deferred_results_obj is None:
            if completed_tool_records or created_artifacts_meta or injected_supplement_texts:
                current_prompt = _build_checkpoint_recovery_prompt("刚才主模型调用异常，系统已自动切换至备用模型。")
            else:
                current_prompt, turn_att_stats = _prepare_multimodal_turn_input(
                    user_prompt,
                    attachments,
                    supports_vision=bool(active_model_cfg.get("supports_vision", False)),
                )
        return True

    model_execution_done = False
    while not model_execution_done:
        max_stream_attempts = min(max(int(provider_cfg.get("max_retries", 2)), 1), 2) + 1
        switched_to_fallback = False

        for attempt in range(max_stream_attempts):
            model = build_pydantic_ai_model(
                provider_type=provider_type,
                model_code=active_model_cfg["model_code"],
                api_key=api_key,
                base_url=base_url,
                provider_code=active_model_cfg.get("provider_code") or provider_cfg.get("provider_code"),
                timeout_seconds=int(provider_cfg.get("timeout_seconds", 120)),
                max_retries=int(provider_cfg.get("max_retries", 2)),
                extra_headers=provider_cfg.get("extra_headers") or {},
            )
            try:
                async with AsyncExitStack() as stack:
                    has_mcp_entries = any(e.get("kind") == "mcp" for e in external_toolset_entries)
                    if not is_subagent and has_mcp_entries:
                        await run_event_bus.publish(
                            session_uid=session_uid,
                            root_run_uid=root_run_uid,
                            run_uid=run_uid,
                            payload=ag_ui_mapper.step_started("connecting_mcp"),
                        )
                    mcp_t0 = time.perf_counter()
                    active_toolsets, enter_warnings = await enter_external_toolsets(stack, external_toolset_entries)
                    mcp_connect_ms = int((time.perf_counter() - mcp_t0) * 1000)
                    for w in enter_warnings:
                        logger.warning(f"外部 MCP 运行期隔离告警: root_run_uid={root_run_uid}, msg={w}")
                    agent = _build_agent(model, active_toolsets)
                    if active_toolsets and hasattr(agent, "__aenter__"):
                        await stack.enter_async_context(agent)
                    if not is_subagent:
                        await run_event_bus.publish(
                            session_uid=session_uid,
                            root_run_uid=root_run_uid,
                            run_uid=run_uid,
                            payload=ag_ui_mapper.step_started("waiting_model"),
                        )
                    stream_kwargs: dict[str, Any] = {"message_history": pydantic_history or None}
                    if deferred_results_obj is not None:
                        stream_kwargs["deferred_tool_results"] = deferred_results_obj

                    async def _handle_stream_event(event: Any) -> None:
                        nonlocal first_token_t, reasoning_started, text_started, pending_reasoning_divider
                        nonlocal pending_deferred_req, deferred_all_messages, result_output
                        if run_executor.is_cancelled(root_run_uid):
                            raise asyncio.CancelledError()
                        if isinstance(event, EnqueuedMessagesEvent):
                            enq_id = str(getattr(event, "enqueue_id", "") or "")
                            supp_item = enqueue_id_to_item.get(enq_id)
                            if supp_item and supp_item.message_uid not in injected_msg_uids:
                                injected_msg_uids.add(supp_item.message_uid)
                                if supp_item.content:
                                    injected_supplement_texts.append(supp_item.content)
                                if reasoning_buf:
                                    pending_reasoning_divider = "\n\n--- 结合补充上下文继续思考 ---\n\n"
                                await _mark_supplement_status(
                                    supp_item.message_uid,
                                    status="injected",
                                    enqueue_id=enq_id,
                                )
                                await run_event_bus.publish(
                                    session_uid=session_uid,
                                    root_run_uid=root_run_uid,
                                    run_uid=run_uid,
                                    payload=ag_ui_mapper.context_supplement_injected(
                                        message_id=supp_item.message_uid,
                                        enqueue_id=enq_id,
                                    ),
                                )
                                pending_tail = text_filter.flush()
                                if pending_tail:
                                    await _publish_text_chunk(pending_tail, already_filtered=True)
                                if text_started and text_buf and not "".join(text_buf).endswith("\n\n"):
                                    sep = "\n\n"
                                    text_buf.append(sep)
                                    await run_event_bus.publish(
                                        session_uid=session_uid,
                                        root_run_uid=root_run_uid,
                                        run_uid=run_uid,
                                        payload=ag_ui_mapper.text_message_content(assistant_msg_uid, sep, subagent_run_id=subagent_run_id),
                                    )
                            return

                        if isinstance(event, PartStartEvent):
                            if isinstance(event.part, ThinkingPart) and thinking_mode != ThinkingMode.DISABLED:
                                if first_token_t is None and event.part.content:
                                    first_token_t = time.perf_counter()
                                if not reasoning_started:
                                    reasoning_started = True
                                    await run_event_bus.publish(
                                        session_uid=session_uid,
                                        root_run_uid=root_run_uid,
                                        run_uid=run_uid,
                                        payload=ag_ui_mapper.reasoning_start(reasoning_msg_uid, subagent_run_id=subagent_run_id),
                                    )
                                    await run_event_bus.publish(
                                        session_uid=session_uid,
                                        root_run_uid=root_run_uid,
                                        run_uid=run_uid,
                                        payload=ag_ui_mapper.reasoning_message_start(reasoning_msg_uid, subagent_run_id=subagent_run_id),
                                    )
                                    if reasoning_buf:
                                        prefix = pending_reasoning_divider or "\n\n"
                                        pending_reasoning_divider = None
                                        reasoning_buf.append(prefix)
                                        await run_event_bus.publish(
                                            session_uid=session_uid,
                                            root_run_uid=root_run_uid,
                                            run_uid=run_uid,
                                            payload=ag_ui_mapper.reasoning_message_content(reasoning_msg_uid, prefix, subagent_run_id=subagent_run_id),
                                        )
                                elif pending_reasoning_divider:
                                    prefix = pending_reasoning_divider
                                    pending_reasoning_divider = None
                                    reasoning_buf.append(prefix)
                                    await run_event_bus.publish(
                                        session_uid=session_uid,
                                        root_run_uid=root_run_uid,
                                        run_uid=run_uid,
                                        payload=ag_ui_mapper.reasoning_message_content(reasoning_msg_uid, prefix, subagent_run_id=subagent_run_id),
                                    )
                                if event.part.content:
                                    cleaned_rsn = reasoning_filter.feed(event.part.content)
                                    if cleaned_rsn:
                                        reasoning_buf.append(cleaned_rsn)
                                        await run_event_bus.publish(
                                            session_uid=session_uid,
                                            root_run_uid=root_run_uid,
                                            run_uid=run_uid,
                                            payload=ag_ui_mapper.reasoning_message_content(reasoning_msg_uid, cleaned_rsn, subagent_run_id=subagent_run_id),
                                        )
                            elif isinstance(event.part, TextPart):
                                if event.part.content:
                                    await _publish_text_chunk(event.part.content)
                            elif isinstance(event.part, ToolCallPart):
                                boundary_tail = text_filter.on_tool_call_boundary()
                                if boundary_tail:
                                    await _publish_text_chunk(boundary_tail, already_filtered=True)
                                rsn_boundary_tail = reasoning_filter.on_tool_call_boundary()
                                if rsn_boundary_tail and reasoning_started:
                                    reasoning_buf.append(rsn_boundary_tail)
                                    await run_event_bus.publish(
                                        session_uid=session_uid,
                                        root_run_uid=root_run_uid,
                                        run_uid=run_uid,
                                        payload=ag_ui_mapper.reasoning_message_content(reasoning_msg_uid, rsn_boundary_tail, subagent_run_id=subagent_run_id),
                                    )
                                if first_token_t is None:
                                    first_token_t = time.perf_counter()
                                await _close_open_reasoning()
                                tc_id = str(getattr(event.part, "tool_call_id", "") or "")
                                tc_name = str(getattr(event.part, "tool_name", "") or "")
                                if tc_id and tc_name and tc_id not in streamed_tool_start_ids and tc_id not in resumed_tool_call_ids:
                                    streamed_tool_start_ids.add(tc_id)
                                    tool_starts[tc_id] = (tc_name, "", time.perf_counter(), shanghai_now(naive=True))
                                    await run_event_bus.publish(
                                        session_uid=session_uid,
                                        root_run_uid=root_run_uid,
                                        run_uid=run_uid,
                                        payload=ag_ui_mapper.tool_call_start(tc_id, tc_name, assistant_msg_uid, subagent_run_id=subagent_run_id),
                                    )
                        elif isinstance(event, PartDeltaEvent):
                            if isinstance(event.delta, ThinkingPartDelta) and event.delta.content_delta and reasoning_started:
                                cleaned_rsn_delta = reasoning_filter.feed(event.delta.content_delta)
                                if cleaned_rsn_delta:
                                    if first_token_t is None:
                                        first_token_t = time.perf_counter()
                                    reasoning_buf.append(cleaned_rsn_delta)
                                    await run_event_bus.publish(
                                        session_uid=session_uid,
                                        root_run_uid=root_run_uid,
                                        run_uid=run_uid,
                                        payload=ag_ui_mapper.reasoning_message_content(reasoning_msg_uid, cleaned_rsn_delta, subagent_run_id=subagent_run_id),
                                    )
                            elif isinstance(event.delta, TextPartDelta) and event.delta.content_delta:
                                await _publish_text_chunk(event.delta.content_delta)
                        elif isinstance(event, FunctionToolCallEvent):
                            tc_id = event.part.tool_call_id
                            tc_name = event.part.tool_name
                            tc_args = event.part.args_as_json_str()
                            tool_starts[tc_id] = (tc_name, tc_args or "", time.perf_counter(), shanghai_now(naive=True))
                            if tc_id not in resumed_tool_call_ids:
                                if tc_id not in streamed_tool_start_ids:
                                    streamed_tool_start_ids.add(tc_id)
                                    await run_event_bus.publish(
                                        session_uid=session_uid,
                                        root_run_uid=root_run_uid,
                                        run_uid=run_uid,
                                        payload=ag_ui_mapper.tool_call_start(tc_id, tc_name, assistant_msg_uid, subagent_run_id=subagent_run_id),
                                    )
                                if tc_args:
                                    await run_event_bus.publish(
                                        session_uid=session_uid,
                                        root_run_uid=root_run_uid,
                                        run_uid=run_uid,
                                        payload=ag_ui_mapper.tool_call_args(tc_id, tc_args, subagent_run_id=subagent_run_id),
                                    )
                                await run_event_bus.publish(
                                    session_uid=session_uid,
                                    root_run_uid=root_run_uid,
                                    run_uid=run_uid,
                                    payload=ag_ui_mapper.tool_call_end(tc_id, subagent_run_id=subagent_run_id),
                                )
                        elif isinstance(event, FunctionToolResultEvent):
                            tc_id = event.part.tool_call_id
                            raw_content = event.part.content
                            res_str = raw_content if isinstance(raw_content, str) else json.dumps(raw_content, ensure_ascii=False, default=str)
                            tc_name, raw_args_str, t0, started_at = tool_starts.pop(
                                tc_id, (event.part.tool_name, "", time.perf_counter(), shanghai_now(naive=True))
                            )
                            parsed_args: dict[str, Any] = {}
                            if raw_args_str:
                                try:
                                    loaded_args = json.loads(raw_args_str)
                                    if isinstance(loaded_args, dict):
                                        parsed_args = loaded_args
                                except json.JSONDecodeError:
                                    parsed_args = {"raw": raw_args_str[:500]}
                            duration_ms = int((time.perf_counter() - t0) * 1000)
                            if tc_name in AUTOMATION_TOOL_NAMES:
                                parsed_args = sanitize_automation_tool_args(tc_name, parsed_args)
                                preview_text = res_str[:950]
                            else:
                                preview_text = res_str[:500]
                            if tc_name == "ask_user":
                                try:
                                    parsed_ask = json.loads(res_str)
                                    if isinstance(parsed_ask, dict):
                                        if parsed_ask.get("skipped") is True:
                                            preview_text = "用户跳过（由模型自行决定）"
                                        elif parsed_ask.get("answer_text"):
                                            preview_text = str(parsed_ask["answer_text"])[:500]
                                except json.JSONDecodeError:
                                    pass
                            completed_tool_records.append({"tool_name": tc_name, "result_preview": preview_text[:240]})
                            final_inv_state = ToolInvocationState.REJECTED if tc_id in denied_tool_call_ids else ToolInvocationState.COMPLETED
                            async with AsyncSessionLocal() as db:
                                existing_inv = (
                                    (
                                        await db.execute(
                                            select(RunToolInvocation).where(
                                                RunToolInvocation.run_uid == run_uid,
                                                RunToolInvocation.tool_call_id == tc_id,
                                                RunToolInvocation.is_deleted == 0,
                                            )
                                        )
                                    )
                                    .scalars()
                                    .first()
                                )
                                if existing_inv:
                                    existing_inv.state = final_inv_state
                                    existing_inv.result_preview = preview_text
                                    existing_inv.duration_ms = duration_ms
                                    existing_inv.finished_at = shanghai_now(naive=True)
                                    if tc_id in denied_tool_call_ids:
                                        existing_inv.error_message = preview_text
                                else:
                                    db.add(
                                        RunToolInvocation(
                                            invocation_uid=f"inv_{shortuuid.uuid()[:12]}",
                                            tool_call_id=tc_id,
                                            session_uid=session_uid,
                                            root_run_uid=root_run_uid,
                                            run_uid=run_uid,
                                            message_uid=assistant_msg_uid,
                                            tool_name=tc_name,
                                            tool_source=resolve_tool_source(tc_name, tool_source_map),
                                            state=final_inv_state,
                                            requires_approval=tc_id in resumed_tool_call_ids and tc_name != "ask_user",
                                            arguments_json=parsed_args,
                                            result_preview=preview_text,
                                            duration_ms=duration_ms,
                                            started_at=started_at,
                                            finished_at=shanghai_now(naive=True),
                                        )
                                    )
                                await db.commit()
                            await run_event_bus.publish(
                                session_uid=session_uid,
                                root_run_uid=root_run_uid,
                                run_uid=run_uid,
                                payload=ag_ui_mapper.tool_call_result(
                                    f"msg_{shortuuid.uuid()[:12]}",
                                    tc_id,
                                    res_str,
                                    subagent_run_id=subagent_run_id,
                                ),
                            )
                        elif isinstance(event, AgentRunResultEvent):
                            if isinstance(event.result.output, DeferredToolRequests) and (event.result.output.approvals or event.result.output.calls):
                                pending_deferred_req = event.result.output
                                deferred_all_messages = list(event.result.all_messages())
                            else:
                                result_output = str(event.result.output or "")
                            raw_usage = getattr(event.result, "usage", None)
                            if callable(raw_usage) and not hasattr(raw_usage, "input_tokens"):
                                raw_usage = raw_usage()
                            if raw_usage is not None:
                                captured_usage["input_tokens"] += int(getattr(raw_usage, "input_tokens", 0) or 0)
                                captured_usage["output_tokens"] += int(getattr(raw_usage, "output_tokens", 0) or 0)
                                tot = int(getattr(raw_usage, "total_tokens", 0) or 0)
                                if tot <= 0:
                                    tot = int(getattr(raw_usage, "input_tokens", 0) or 0) + int(getattr(raw_usage, "output_tokens", 0) or 0)
                                captured_usage["total_tokens"] += tot
                                captured_usage["requests"] += int(getattr(raw_usage, "requests", 0) or 0)
                                captured_usage["tool_calls"] += int(getattr(raw_usage, "tool_calls", 0) or 0)

                    if hasattr(agent, "iter"):
                        async with agent.iter(current_prompt, **stream_kwargs) as agent_run:

                            async def _enqueue_supplement(item: ContextSupplementItem) -> str | None:
                                item_atts: list[Attachment] = []
                                if item.attachment_uids:
                                    async with AsyncSessionLocal() as att_db:
                                        rows = (
                                            (
                                                await att_db.execute(
                                                    select(Attachment).where(
                                                        Attachment.attachment_uid.in_(item.attachment_uids),
                                                        Attachment.is_deleted == 0,
                                                    )
                                                )
                                            )
                                            .scalars()
                                            .all()
                                        )
                                        by_uid = {a.attachment_uid: a for a in rows}
                                        item_atts = [by_uid[u] for u in item.attachment_uids if u in by_uid]
                                    for att_obj in item_atts:
                                        if att_obj.kind == "file" and att_obj.attachment_uid not in file_attachments_map:
                                            file_attachments_map[att_obj.attachment_uid] = att_obj

                                wrapped_text = _format_supplement_prompt(item.content)
                                prepared, extra_stats = _prepare_multimodal_turn_input(
                                    wrapped_text,
                                    item_atts,
                                    supports_vision=bool(active_model_cfg.get("supports_vision", False)),
                                )
                                for stat_k, stat_v in extra_stats.items():
                                    turn_att_stats[stat_k] = turn_att_stats.get(stat_k, 0) + stat_v
                                priority = "when_idle" if item.mode == "when_idle" else "asap"
                                if isinstance(prepared, list):
                                    enq_id = agent_run.enqueue(*prepared, priority=priority)
                                else:
                                    enq_id = agent_run.enqueue(prepared, priority=priority)
                                if enq_id:
                                    item.enqueue_id = enq_id
                                    enqueue_id_to_item[enq_id] = item
                                    await _mark_supplement_status(item.message_uid, enqueue_id=enq_id)
                                return enq_id

                            def _dequeue_supplement(enq_id: str) -> bool:
                                ok = bool(agent_run.dequeue(enq_id))
                                if ok:
                                    enqueue_id_to_item.pop(enq_id, None)
                                return ok

                            if not is_subagent:
                                buffered_items = run_executor.register_steer_handler(
                                    root_run_uid,
                                    enqueue_fn=_enqueue_supplement,
                                    dequeue_fn=_dequeue_supplement,
                                )
                                db_queued = await _load_queued_supplements_from_db(root_run_uid)
                                seen_muids: set[str] = set()
                                for item in [*db_queued, *buffered_items]:
                                    if item.message_uid in seen_muids or item.message_uid in injected_msg_uids:
                                        continue
                                    seen_muids.add(item.message_uid)
                                    enq_id = await _enqueue_supplement(item)
                                    if enq_id:
                                        run_executor.record_enqueue_id(root_run_uid, item.message_uid, enq_id)

                            try:
                                async for node in agent_run:
                                    if run_executor.is_cancelled(root_run_uid):
                                        raise asyncio.CancelledError()
                                    if Agent.is_model_request_node(node):
                                        async with node.stream(agent_run.ctx) as req_stream:
                                            async for event in req_stream:
                                                await _handle_stream_event(event)
                                    elif Agent.is_call_tools_node(node):
                                        async with node.stream(agent_run.ctx) as tool_stream:
                                            async for event in tool_stream:
                                                await _handle_stream_event(event)
                            finally:
                                if not is_subagent:
                                    run_executor.unregister_steer_handler(root_run_uid)

                            if agent_run.result is not None:
                                if isinstance(agent_run.result.output, DeferredToolRequests) and (
                                    agent_run.result.output.approvals or agent_run.result.output.calls
                                ):
                                    pending_deferred_req = agent_run.result.output
                                    deferred_all_messages = list(agent_run.all_messages())
                                else:
                                    result_output = str(agent_run.result.output or "")
                                raw_usage = getattr(agent_run, "usage", None)
                                if callable(raw_usage) and not hasattr(raw_usage, "input_tokens"):
                                    raw_usage = raw_usage()
                                if raw_usage is not None:
                                    captured_usage["input_tokens"] += int(getattr(raw_usage, "input_tokens", 0) or 0)
                                    captured_usage["output_tokens"] += int(getattr(raw_usage, "output_tokens", 0) or 0)
                                    tot = int(getattr(raw_usage, "total_tokens", 0) or 0)
                                    if tot <= 0:
                                        tot = int(getattr(raw_usage, "input_tokens", 0) or 0) + int(getattr(raw_usage, "output_tokens", 0) or 0)
                                    captured_usage["total_tokens"] += tot
                                    captured_usage["requests"] += int(getattr(raw_usage, "requests", 0) or 0)
                                    captured_usage["tool_calls"] += int(getattr(raw_usage, "tool_calls", 0) or 0)
                    else:
                        events = await stack.enter_async_context(
                            agent.run_stream_events(
                                current_prompt,
                                **stream_kwargs,
                            )
                        )
                        async for event in events:
                            await _handle_stream_event(event)
                model_execution_done = True
                break
            except Exception as exc:
                await _close_open_reasoning()
                can_retry = (
                    _is_transient_connection_error(exc)
                    and not _is_timeout_error(exc)
                    and not run_executor.is_cancelled(root_run_uid)
                    and attempt + 1 < max_stream_attempts
                    and not "".join(text_buf).strip()
                    and deferred_results_obj is None
                )
                if can_retry:
                    logger.warning(
                        f"模型流式调用出现瞬时连接中断，准备第 {attempt + 2}/{max_stream_attempts} 次重试: "
                        f"root_run_uid={root_run_uid}, err={type(exc).__name__}, cause={exc.__cause__!r}"
                    )
                    if completed_tool_records or created_artifacts_meta or injected_supplement_texts:
                        current_prompt = _build_checkpoint_recovery_prompt("刚才模型网络连接短暂中断。")
                    text_filter.reset()
                    reasoning_filter.reset()
                    await asyncio.sleep(1.5 * (attempt + 1))
                    continue

                if _is_fallback_eligible_error(exc) and await _try_activate_fallback(exc):
                    switched_to_fallback = True
                    break

                if text_started:
                    await run_event_bus.publish(
                        session_uid=session_uid,
                        root_run_uid=root_run_uid,
                        run_uid=run_uid,
                        payload=ag_ui_mapper.text_message_end(assistant_msg_uid, subagent_run_id=subagent_run_id),
                    )
                    text_started = False

                partial_text = sanitize_llm_output_text("".join(text_buf)).strip()
                partial_reasoning = sanitize_llm_output_text("".join(reasoning_buf)).strip() or None
                if partial_text or completed_tool_records or created_artifacts_meta:
                    checkpoint_parts: list[str] = []
                    if partial_text:
                        checkpoint_parts.append(partial_text)
                    if created_artifacts_meta:
                        art_names = "、".join(f"`{a['name']}`（{a['artifact_uid']}）" for a in created_artifacts_meta)
                        checkpoint_parts.append(f"已保存产物：{art_names}。")
                    checkpoint_parts.append("（因模型上游连接中断未能完成最终回复，可发送「继续」基于上述进展继续。）")
                    await _append_message(
                        session_uid=session_uid,
                        root_run_uid=root_run_uid,
                        run_uid=run_uid,
                        role=MessageRole.ASSISTANT,
                        visibility=MessageVisibility.INTERNAL if is_subagent else MessageVisibility.PUBLIC,
                        content_text="\n\n".join(checkpoint_parts),
                        reasoning_text=partial_reasoning,
                        parts_json=[{"type": "kb_citations", "items": collected_citations}] if collected_citations else None,
                        state=MessageState.INCOMPLETE,
                        message_uid=assistant_msg_uid,
                    )
                raise
            finally:
                await close_pydantic_ai_model(model)

        if not switched_to_fallback:
            break

    # 命中高风险工具延迟审批或 Ask User 结构化提问：持久化消息快照、RunInterrupt 与审计记录后暂停等待 resume
    if pending_deferred_req is not None and (pending_deferred_req.approvals or pending_deferred_req.calls):
        await _close_open_reasoning()
        if text_started:
            await run_event_bus.publish(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=run_uid,
                payload=ag_ui_mapper.text_message_end(assistant_msg_uid, subagent_run_id=subagent_run_id),
            )
            text_started = False
        serialized_msgs = ModelMessagesTypeAdapter.dump_python(deferred_all_messages, mode="json")
        saved_reasoning = "".join(reasoning_buf).strip()
        interrupt_items_for_ui: list[dict[str, Any]] = []
        now_dt = shanghai_now(naive=True)
        deferred_meta_map = getattr(pending_deferred_req, "metadata", None) or {}

        async with AsyncSessionLocal() as db:
            run_obj = (await db.execute(select(AgentRun).where(AgentRun.run_uid == run_uid))).scalars().first()
            if run_obj:
                new_payload = dict(run_obj.input_payload_json or {})
                new_payload["deferred_messages_json"] = serialized_msgs
                if saved_reasoning:
                    new_payload["deferred_reasoning_text"] = saved_reasoning
                if team_cfg is not None:
                    new_payload["team_workflow_state"] = team_workflow_state
                run_obj.input_payload_json = new_payload

            for call in pending_deferred_req.approvals:
                tc_id = str(call.tool_call_id)
                tc_name = str(call.tool_name)
                t_source = resolve_tool_source(tc_name, tool_source_map)
                args_dict: dict[str, Any] = {}
                try:
                    raw_args = call.args_as_dict() if hasattr(call, "args_as_dict") else {}
                    if isinstance(raw_args, dict):
                        args_dict = raw_args
                except Exception:
                    args_dict = {}

                interrupt_uid = f"int_{shortuuid.uuid()[:12]}"
                title = f"高风险工具调用审批：{tc_name}"
                prompt_text = f"Agent 请求调用高风险工具「{tc_name}」，请核对下方参数后决定是否批准执行。"
                req_payload = {
                    "tool_name": tc_name,
                    "tool_source": t_source,
                    "arguments": args_dict,
                }
                db.add(
                    RunInterrupt(
                        interrupt_uid=interrupt_uid,
                        session_uid=session_uid,
                        root_run_uid=root_run_uid,
                        run_uid=run_uid,
                        tool_call_id=tc_id,
                        kind=InterruptKind.TOOL_APPROVAL,
                        state=InterruptState.PENDING,
                        title=title,
                        prompt_text=prompt_text,
                        request_payload_json=req_payload,
                        response_schema_json={"type": "object", "properties": {"approved": {"type": "boolean"}, "reason": {"type": "string"}}},
                    )
                )
                db.add(
                    RunToolInvocation(
                        invocation_uid=f"inv_{shortuuid.uuid()[:12]}",
                        tool_call_id=tc_id,
                        session_uid=session_uid,
                        root_run_uid=root_run_uid,
                        run_uid=run_uid,
                        message_uid=assistant_msg_uid,
                        tool_name=tc_name,
                        tool_source=t_source,
                        state=ToolInvocationState.WAITING_APPROVAL,
                        requires_approval=True,
                        arguments_json=args_dict,
                        started_at=now_dt,
                    )
                )
                interrupt_items_for_ui.append(
                    {
                        "interrupt_uid": interrupt_uid,
                        "run_uid": run_uid,
                        "tool_call_id": tc_id,
                        "kind": InterruptKind.TOOL_APPROVAL,
                        "state": InterruptState.PENDING,
                        "title": title,
                        "prompt_text": prompt_text,
                        "request_payload": req_payload,
                    }
                )

            for call in pending_deferred_req.calls:
                tc_id = str(call.tool_call_id)
                tc_name = str(call.tool_name)
                t_source = resolve_tool_source(tc_name, tool_source_map)
                args_dict = {}
                try:
                    raw_args = call.args_as_dict() if hasattr(call, "args_as_dict") else {}
                    if isinstance(raw_args, dict):
                        args_dict = raw_args
                except Exception:
                    args_dict = {}
                call_meta = deferred_meta_map.get(tc_id) if isinstance(deferred_meta_map, dict) else None
                meta_obj = call_meta if isinstance(call_meta, dict) else {}

                raw_questions = meta_obj.get("questions") if "questions" in meta_obj else args_dict.get("questions")
                norm_questions = _normalize_ask_user_questions(
                    raw_questions,
                    fallback_single={
                        "question": meta_obj.get("question") or args_dict.get("question") or "请补充或确认以下信息以便继续执行。",
                        "context": meta_obj.get("context") or args_dict.get("context"),
                        "options": meta_obj.get("options") if "options" in meta_obj else args_dict.get("options"),
                        "multi_select": meta_obj.get("multi_select", args_dict.get("multi_select", False)),
                        "allow_custom": meta_obj.get("allow_custom", args_dict.get("allow_custom", True)),
                        "placeholder": meta_obj.get("placeholder") or args_dict.get("placeholder"),
                    },
                )
                first_q = norm_questions[0]
                default_title = f"请确认以下 {len(norm_questions)} 个问题" if len(norm_questions) > 1 else "需要你确认"
                ask_title = str(meta_obj.get("title") or args_dict.get("title") or "").strip()[:120] or default_title
                ask_question = (
                    "；".join(f"{idx}. {q['question']}" for idx, q in enumerate(norm_questions, start=1))[:1000]
                    if len(norm_questions) > 1
                    else first_q["question"]
                )

                interrupt_uid = f"int_{shortuuid.uuid()[:12]}"
                req_payload = {
                    "tool_name": tc_name,
                    "tool_source": t_source,
                    "title": ask_title,
                    "question": first_q["question"],
                    "context": first_q["context"],
                    "options": first_q["options"],
                    "multi_select": first_q["multi_select"],
                    "allow_custom": first_q["allow_custom"],
                    "placeholder": first_q["placeholder"],
                    "questions": norm_questions,
                }
                db_req_payload = (
                    {**req_payload, "_sop_stage_result": meta_obj["_sop_stage_result"]}
                    if isinstance(meta_obj.get("_sop_stage_result"), dict)
                    else req_payload
                )
                db.add(
                    RunInterrupt(
                        interrupt_uid=interrupt_uid,
                        session_uid=session_uid,
                        root_run_uid=root_run_uid,
                        run_uid=run_uid,
                        tool_call_id=tc_id,
                        kind=InterruptKind.USER_INPUT,
                        state=InterruptState.PENDING,
                        title=ask_title,
                        prompt_text=ask_question,
                        request_payload_json=db_req_payload,
                        response_schema_json={
                            "type": "object",
                            "properties": {
                                "answers": {"type": "array", "items": {"type": "object"}},
                                "selected_options": {"type": "array", "items": {"type": "string"}},
                                "custom_text": {"type": "string"},
                                "answer_text": {"type": "string"},
                                "skipped": {"type": "boolean"},
                            },
                        },
                    )
                )
                db.add(
                    RunToolInvocation(
                        invocation_uid=f"inv_{shortuuid.uuid()[:12]}",
                        tool_call_id=tc_id,
                        session_uid=session_uid,
                        root_run_uid=root_run_uid,
                        run_uid=run_uid,
                        message_uid=assistant_msg_uid,
                        tool_name=tc_name,
                        tool_source=t_source,
                        state=ToolInvocationState.WAITING_APPROVAL,
                        requires_approval=False,
                        arguments_json=args_dict,
                        started_at=now_dt,
                    )
                )
                interrupt_items_for_ui.append(
                    {
                        "interrupt_uid": interrupt_uid,
                        "run_uid": run_uid,
                        "tool_call_id": tc_id,
                        "kind": InterruptKind.USER_INPUT,
                        "state": InterruptState.PENDING,
                        "title": ask_title,
                        "prompt_text": ask_question,
                        "request_payload": req_payload,
                    }
                )
            await db.commit()

        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            payload=ag_ui_mapper.state_delta([{"op": "replace", "path": "/interrupts", "value": interrupt_items_for_ui}]),
        )
        wait_summary = "等待用户回答确认后继续执行" if pending_deferred_req.calls and not pending_deferred_req.approvals else "等待人工审批后继续执行"
        return wait_summary, artifact_uids, True

    if resume_entries and not is_subagent:
        async with AsyncSessionLocal() as db:
            run_obj = (await db.execute(select(AgentRun).where(AgentRun.run_uid == run_uid))).scalars().first()
            if (
                run_obj
                and run_obj.input_payload_json
                and ("deferred_messages_json" in run_obj.input_payload_json or "deferred_reasoning_text" in run_obj.input_payload_json)
            ):
                cleaned_payload = dict(run_obj.input_payload_json)
                cleaned_payload.pop("deferred_messages_json", None)
                cleaned_payload.pop("deferred_reasoning_text", None)
                run_obj.input_payload_json = cleaned_payload
                await db.commit()

    flushed_tail = text_filter.flush()
    if flushed_tail:
        await _publish_text_chunk(flushed_tail, already_filtered=True)

    if not text_started and result_output:
        cleaned_result_output = sanitize_llm_output_text(result_output)
        if cleaned_result_output:
            await _publish_text_chunk(cleaned_result_output, already_filtered=True)

    await _close_open_reasoning()
    if text_started:
        await run_event_bus.publish(
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            run_uid=run_uid,
            payload=ag_ui_mapper.text_message_end(assistant_msg_uid, subagent_run_id=subagent_run_id),
        )

    final_text = sanitize_llm_output_text("".join(text_buf)) or "已完成执行。"
    final_reasoning = sanitize_llm_output_text("".join(reasoning_buf)).strip() or None
    duration_ms = max(1, int((time.perf_counter() - turn_t0) * 1000))
    ttft_ms = max(1, int((first_token_t - turn_t0) * 1000)) if first_token_t is not None else None
    breakdown = _build_context_breakdown(
        snapshot=snapshot,
        instructions=instructions,
        user_prompt=user_prompt,
        history_messages=history_messages,
        tool_result_texts=[rec["result_preview"] for rec in completed_tool_records],
        delegation_enabled=bool(runtime_settings.get("enable_subagent_delegation", True) and depth < max_depth),
        attachment_stats=turn_att_stats,
    )
    est_input_tokens = (
        breakdown["system_prompt"]["tokens"]
        + breakdown["tool_schemas"]["tokens"]
        + breakdown["history_and_tools"]["tokens"]
        + breakdown["current_input"]["tokens"]
        + breakdown["attachments"]["tokens"]
        + breakdown["images"]["tokens"]
    )
    est_output_tokens = _estimate_tokens(final_text) + _estimate_tokens(final_reasoning or "")
    has_actual_usage = captured_usage["total_tokens"] > 0 or captured_usage["input_tokens"] > 0 or captured_usage["output_tokens"] > 0
    self_in_tokens = captured_usage["input_tokens"] if has_actual_usage else est_input_tokens
    self_out_tokens = captured_usage["output_tokens"] if has_actual_usage else est_output_tokens
    self_total_tokens = (
        captured_usage["total_tokens"]
        if has_actual_usage and captured_usage["total_tokens"] > 0
        else (self_in_tokens + self_out_tokens)
    )
    sub_in_tokens = subagent_usage_totals["input_tokens"]
    sub_out_tokens = subagent_usage_totals["output_tokens"]
    sub_total_tokens = subagent_usage_totals["total_tokens"]
    usage_payload: dict[str, Any] = {
        "model_code": active_model_cfg.get("model_code") or "",
        "model_display_name": active_model_cfg.get("display_name") or active_model_cfg.get("model_code") or "",
        "thinking_mode": thinking_mode,
        "duration_ms": duration_ms,
        "ttft_ms": ttft_ms,
        "input_tokens": self_in_tokens + sub_in_tokens,
        "output_tokens": self_out_tokens + sub_out_tokens,
        "total_tokens": self_total_tokens + sub_total_tokens,
        "self_input_tokens": self_in_tokens,
        "self_output_tokens": self_out_tokens,
        "self_total_tokens": self_total_tokens,
        "subagent_input_tokens": sub_in_tokens,
        "subagent_output_tokens": sub_out_tokens,
        "subagent_total_tokens": sub_total_tokens,
        "is_estimated": not has_actual_usage,
        "llm_requests": (captured_usage["requests"] or 1) + subagent_usage_totals["llm_requests"],
        "tool_calls": (captured_usage["tool_calls"] or len(completed_tool_records)) + subagent_usage_totals["tool_calls"],
        "subagent_count": subagent_invoked_count,
        "context_breakdown": breakdown,
    }
    if fallback_used and fallback_info:
        usage_payload["fallback_used"] = True
        usage_payload["fallback_from_model_code"] = fallback_info["from_model_code"]
        usage_payload["fallback_from_display_name"] = fallback_info["from_display_name"]
        usage_payload["fallback_reason"] = fallback_info["reason"]
    if usage_sink is not None:
        usage_sink.update(usage_payload)
    if not is_subagent:
        timings = stage_timings or {}
        logger.info(
            f"Run 阶段耗时: root_run_uid={root_run_uid}, model={active_model_cfg.get('model_code')}, "
            f"fallback={fallback_used}, thinking={thinking_mode}, history_ms={timings.get('history_ms', 0)}, "
            f"compact_ms={timings.get('compact_ms', 0)}, mcp_ms={mcp_connect_ms}, "
            f"ttft_ms={ttft_ms}, total_ms={duration_ms}"
        )

    await _append_message(
        session_uid=session_uid,
        root_run_uid=root_run_uid,
        run_uid=run_uid,
        role=MessageRole.ASSISTANT,
        visibility=MessageVisibility.INTERNAL if is_subagent else MessageVisibility.PUBLIC,
        content_text=final_text,
        reasoning_text=final_reasoning,
        parts_json=[{"type": "kb_citations", "items": collected_citations}] if collected_citations else None,
        message_uid=assistant_msg_uid,
        token_usage_json=usage_payload,
    )
    return final_text, artifact_uids, False


async def _execute_single_agent_turn(
    *,
    run_uid: str,
    session_uid: str,
    root_run_uid: str,
    snapshot: dict[str, Any],
    user_prompt: str,
    thinking_mode: str,
    depth: int,
    is_subagent: bool,
    history_messages: list[SessionMessage],
    session_file_attachments: list[Attachment] | None = None,
    resume_entries: list[dict[str, Any]] | None = None,
    ancestor_agent_uids: set[str] | None = None,
    subagent_semaphore: asyncio.Semaphore | None = None,
    effective_max_depth: int | None = None,
    owner_id: int | None = None,
    subagent_model_uid_override: str | None = None,
    usage_sink: dict[str, Any] | None = None,
) -> tuple[str, list[str]]:
    """根据模型配置自动路由至本地演示引擎或真实 PydanticAI 执行引擎。"""
    model_cfg = snapshot.get("model") or {}
    is_demo = model_cfg.get("provider_code") == "local_demo" or model_cfg.get("model_code") == "yp-demo-multi-agent"
    if is_demo:
        summary, art_uids, _ = await _execute_demo_pipeline(
            run_uid=run_uid,
            session_uid=session_uid,
            root_run_uid=root_run_uid,
            snapshot=snapshot,
            user_prompt=user_prompt,
            thinking_mode=thinking_mode,
            depth=depth,
            is_subagent=is_subagent,
            resume_entries=resume_entries,
            usage_sink=usage_sink,
            owner_id=owner_id,
            subagent_model_uid_override=subagent_model_uid_override,
        )
        return summary, art_uids

    summary, art_uids, _ = await _execute_real_pydantic_ai(
        run_uid=run_uid,
        session_uid=session_uid,
        root_run_uid=root_run_uid,
        snapshot=snapshot,
        user_prompt=user_prompt,
        thinking_mode=thinking_mode,
        depth=depth,
        is_subagent=is_subagent,
        history_messages=history_messages,
        session_file_attachments=session_file_attachments,
        ancestor_agent_uids=ancestor_agent_uids,
        subagent_semaphore=subagent_semaphore,
        usage_sink=usage_sink,
        effective_max_depth=effective_max_depth,
        owner_id=owner_id,
        subagent_model_uid_override=subagent_model_uid_override,
    )
    return summary, art_uids


async def execute_root_run(
    *,
    root_run_uid: str,
    resume_entries: list[dict[str, Any]] | None = None,
) -> None:
    """后台执行顶层根 Run：完成历史修复、AG-UI 生命周期推送、审批暂停与终态清理。"""
    async with AsyncSessionLocal() as db:
        run_row = (await db.execute(select(AgentRun).where(AgentRun.run_uid == root_run_uid))).scalars().first()
        if not run_row:
            return
        session_uid = run_row.session_uid
        snapshot = run_row.agent_config_snapshot_json or {}
        thinking_mode = run_row.thinking_mode
        is_scheduled_run = run_row.trigger_type in {RunTriggerType.SCHEDULED, RunTriggerType.WEBHOOK}
        input_payload = run_row.input_payload_json or {}
        user_prompt = str(input_payload.get("message") or "")
        att_uids = list(input_payload.get("attachment_uids") or [])
        raw_subagent_model = input_payload.get("subagent_model_uid_override")
        subagent_model_uid_override = (
            str(raw_subagent_model).strip()
            if isinstance(raw_subagent_model, str) and raw_subagent_model.strip()
            else None
        )
        sess_owner_row = (await db.execute(select(AgentSession).where(AgentSession.session_uid == session_uid))).scalars().first()
        owner_id: int | None = int(sess_owner_row.user_id) if sess_owner_row and sess_owner_row.user_id is not None else None
        if run_row.state in {RunState.CANCELLED, RunState.TIMED_OUT}:
            if sess_owner_row and sess_owner_row.active_run_uid == root_run_uid:
                sess_owner_row.active_run_uid = None
                await db.commit()
            return
        run_row.state = RunState.RUNNING
        if not run_row.started_at:
            run_row.started_at = shanghai_now(naive=True)
        await db.commit()

    root_usage: dict[str, Any] = {}
    stage_timings: dict[str, int] = {}
    try:
        if not resume_entries:
            await run_event_bus.publish(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=root_run_uid,
                payload=ag_ui_mapper.run_started(session_uid, root_run_uid),
            )
            await run_event_bus.publish(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=root_run_uid,
                payload=ag_ui_mapper.state_snapshot(
                    {
                        "plans": {},
                        "artifacts": [],
                        "interrupts": [],
                    }
                ),
            )
            await run_event_bus.publish(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=root_run_uid,
                payload=ag_ui_mapper.step_started("preparing_context"),
            )

        async with AsyncSessionLocal() as db:
            hist_t0 = time.perf_counter()
            turn_attachments: list[Attachment] = []
            if att_uids:
                att_rows = (
                    (
                        await db.execute(
                            select(Attachment).where(
                                Attachment.attachment_uid.in_(att_uids),
                                Attachment.is_deleted == 0,
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                by_uid = {a.attachment_uid: a for a in att_rows}
                turn_attachments = [by_uid[u] for u in att_uids if u in by_uid]
            session_file_attachments = await load_session_file_attachments(db, session_uid)

            history = await repair_session_history(db, session_uid)
            stage_timings["history_ms"] = int((time.perf_counter() - hist_t0) * 1000)

            # 长会话自动上下文压缩（仅非 resume 轮次检查，失败绝不阻塞主流程）
            compact_t0 = time.perf_counter()
            if not resume_entries:
                if len(history) >= 6:
                    await run_event_bus.publish(
                        session_uid=session_uid,
                        root_run_uid=root_run_uid,
                        run_uid=root_run_uid,
                        payload=ag_ui_mapper.step_started("compacting_context"),
                    )
                try:
                    await compact_session_context(
                        db,
                        session_uid=session_uid,
                        snapshot=snapshot,
                        history_messages=history,
                        force=False,
                        exclude_latest_user=True,
                    )
                except Exception as exc:
                    logger.warning(f"自动上下文压缩异常已忽略: session_uid={session_uid}, err={type(exc).__name__}: {exc}")
            stage_timings["compact_ms"] = int((time.perf_counter() - compact_t0) * 1000)

            sess_for_ctx = (await db.execute(select(AgentSession).where(AgentSession.session_uid == session_uid))).scalars().first()
            active_context_summary = sess_for_ctx.context_summary if sess_for_ctx else None
            compacted_up_to_seq = int(((sess_for_ctx.metadata_json or {}).get("compaction") or {}).get("compacted_up_to_seq") or 0) if sess_for_ctx else 0
            if compacted_up_to_seq > 0 and history:
                latest_seq = history[-1].seq
                effective_history = [m for m in history if m.seq > compacted_up_to_seq or m.seq == latest_seq]
            else:
                effective_history = history

        model_cfg = snapshot.get("model") or {}
        is_demo = model_cfg.get("provider_code") == "local_demo" or model_cfg.get("model_code") == "yp-demo-multi-agent"
        if is_demo:
            summary, _, waiting_resume = await _execute_demo_pipeline(
                run_uid=root_run_uid,
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                snapshot=snapshot,
                user_prompt=user_prompt,
                thinking_mode=thinking_mode,
                depth=0,
                is_subagent=False,
                resume_entries=resume_entries,
                history_messages=effective_history,
                usage_sink=root_usage,
                attachments=turn_attachments,
                context_summary=active_context_summary,
                owner_id=owner_id,
                subagent_model_uid_override=subagent_model_uid_override,
            )
        else:
            summary, _, waiting_resume = await _execute_real_pydantic_ai(
                run_uid=root_run_uid,
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                snapshot=snapshot,
                user_prompt=user_prompt,
                thinking_mode=thinking_mode,
                depth=0,
                is_subagent=False,
                history_messages=effective_history,
                usage_sink=root_usage,
                attachments=turn_attachments,
                session_file_attachments=session_file_attachments,
                resume_entries=resume_entries,
                context_summary=active_context_summary,
                owner_id=owner_id,
                stage_timings=stage_timings,
                is_scheduled=is_scheduled_run,
                subagent_model_uid_override=subagent_model_uid_override,
            )

        if waiting_resume:
            cancelled_while_waiting = False
            async with AsyncSessionLocal() as db:
                row = (await db.execute(select(AgentRun).where(AgentRun.run_uid == root_run_uid))).scalars().first()
                if row and row.state in {RunState.CANCELLED, RunState.TIMED_OUT}:
                    cancelled_while_waiting = True
                    sess = (await db.execute(select(AgentSession).where(AgentSession.session_uid == session_uid))).scalars().first()
                    if sess and sess.active_run_uid == root_run_uid:
                        sess.active_run_uid = None
                    await db.commit()
                elif row:
                    row.state = RunState.WAITING_RESUME
                    await db.commit()
            if not cancelled_while_waiting:
                await run_event_bus.publish(
                    session_uid=session_uid,
                    root_run_uid=root_run_uid,
                    run_uid=root_run_uid,
                    payload=ag_ui_mapper.run_finished(
                        session_uid,
                        root_run_uid,
                        result={"outcome": "waiting_resume"},
                    ),
                )
            return

        already_cancelled = False
        async with AsyncSessionLocal() as db:
            row = (await db.execute(select(AgentRun).where(AgentRun.run_uid == root_run_uid))).scalars().first()
            if row and row.state in {RunState.CANCELLED, RunState.TIMED_OUT}:
                already_cancelled = True
            elif row:
                row.state = RunState.COMPLETED
                row.output_summary = summary
                row.step_count += 1
                if root_usage:
                    row.usage_json = root_usage
                row.finished_at = shanghai_now(naive=True)
            sess = (await db.execute(select(AgentSession).where(AgentSession.session_uid == session_uid))).scalars().first()
            if sess and sess.active_run_uid == root_run_uid:
                sess.active_run_uid = None
            await db.commit()

        if not already_cancelled:
            await run_event_bus.publish(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=root_run_uid,
                payload=ag_ui_mapper.run_finished(session_uid, root_run_uid, result={"outcome": "completed"}),
            )
    except asyncio.CancelledError:
        await _cancel_unconsumed_supplements(session_uid, root_run_uid, reason="run_cancelled")
        async with AsyncSessionLocal() as db:
            row = (await db.execute(select(AgentRun).where(AgentRun.run_uid == root_run_uid))).scalars().first()
            if row:
                row.state = RunState.CANCELLED
                row.failure_code = RunFailureCode.CANCELLED_BY_USER
                row.error_message = "运行已被用户取消"
                row.finished_at = shanghai_now(naive=True)
            sess = (await db.execute(select(AgentSession).where(AgentSession.session_uid == session_uid))).scalars().first()
            if sess and sess.active_run_uid == root_run_uid:
                sess.active_run_uid = None
            await db.commit()
        try:
            await run_event_bus.publish(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=root_run_uid,
                payload=ag_ui_mapper.run_error("运行已被用户取消", code=RunFailureCode.CANCELLED_BY_USER),
            )
        except Exception as pub_exc:
            logger.warning(f"发布取消终态事件失败（已更新 DB 状态）: root_run_uid={root_run_uid}, err={pub_exc}")
    except Exception as exc:
        logger.exception(f"根 Run 执行失败: root_run_uid={root_run_uid}")
        await _cancel_unconsumed_supplements(session_uid, root_run_uid, reason="run_failed")
        safe_msg, error_detail = _extract_error_details(exc, snapshot)
        failure_code = RunFailureCode.TOOL_TIMEOUT if _is_timeout_error(exc) else RunFailureCode.LLM_ERROR
        async with AsyncSessionLocal() as db:
            row = (await db.execute(select(AgentRun).where(AgentRun.run_uid == root_run_uid))).scalars().first()
            if row:
                row.state = RunState.FAILED
                row.failure_code = failure_code
                row.error_message = safe_msg
                row.error_detail_json = error_detail
                row.finished_at = shanghai_now(naive=True)
            sess = (await db.execute(select(AgentSession).where(AgentSession.session_uid == session_uid))).scalars().first()
            if sess and sess.active_run_uid == root_run_uid:
                sess.active_run_uid = None
            await db.commit()
        try:
            await run_event_bus.publish(
                session_uid=session_uid,
                root_run_uid=root_run_uid,
                run_uid=root_run_uid,
                payload=ag_ui_mapper.run_error(safe_msg, code=failure_code),
            )
        except Exception as pub_exc:
            logger.warning(f"发布失败终态事件失败（已更新 DB 状态）: root_run_uid={root_run_uid}, err={pub_exc}")
