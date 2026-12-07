# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 18:13:38
# @Author  : yangyuexiong
# @File    : session_preflight.py

"""在提交事务中核对无法通过摘要历史腾出空间的模型载荷。"""

import asyncio
import json

from deepagents.backends import StateBackend
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import StructuredTool
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.session_settings import SessionPreflightSettings
from app.core.custom_exception import CustomException
from app.core.enums import ContextBudgetScope, McpToolSchemaMode, ModelCapability, RunCallKind, RunModelFailureReason, ToolKind
from app.models.runs.agent_run import AgentRun
from app.models.models.model_catalog import ModelCatalog
from app.schemas.runs.runtime_file import RuntimeTextFileReadIn
from app.services.runs.context_budget import estimate_context_budget
from app.services.knowledge.knowledge_policy import load_knowledge_scope
from app.services.mcp.mcp_tool_search import make_tool_search
from app.services.artifacts.message_attachments import (
    AttachmentContextUnavailable,
    attachment_prompt_block,
    load_model_attachment_context,
    load_model_image_context,
)
from app.services.runs.runtime_adapter import RuntimeRunConfig, assemble_runtime_prompts, run_skills_middleware
from app.services.skills.skills import load_run_skill_files
from app.services.tools.tool_registry import ToolContext
from app.services.tools.user_tools import load_run_tools, model_tool_name


def _read_file_schema():
    """提供与执行器一致的读取参数，供预检估算 Schema。"""


async def check_session_request(
    db: AsyncSession,
    run: AgentRun,
    model: ModelCatalog,
    input_text: str,
    *,
    allow_paging: bool = True,
    settings: SessionPreflightSettings | None = None,
) -> dict | None:
    """估算初始模型请求，并在允许时把过长文本替换为分页目录。"""
    if model.context_window is None:
        return None

    # 延迟导入：工具注册经工作区协调器和会话提交依赖此处。
    from app.services.tools.worker_tools import make_worker_tool_resolver

    settings = settings if settings is not None else SessionPreflightSettings.capture()
    sessions = async_sessionmaker(db.bind, expire_on_commit=False)
    execution = ToolContext(sessions, run.id, run.owner_id, "")
    authorized = await load_run_tools(db, run.id, run.owner_id)
    resolve = make_worker_tool_resolver(sessions)
    skill_files = await load_run_skill_files(db, run.id, run.owner_id)
    skill_prompt = run_skills_middleware(StateBackend()).submission_prompt(skill_files) if skill_files else ""
    try:
        attachment_text, images = await asyncio.wait_for(_load_attachments(db, run, settings.attachment_context_max_bytes), timeout=10)
    except (AttachmentContextUnavailable, TimeoutError) as exc:
        raise CustomException(status_code=409, custom_code=10005, detail="模型上下文附件无法读取") from exc

    async def estimate() -> dict:
        """使用运行时同一工具规格、提示词和输入额度计算首请求。"""
        tools, _ = await resolve.resolve_authorized(db, run, authorized, execution=execution, preflight=True)
        if settings.schema_mode == McpToolSchemaMode.DYNAMIC:
            names = {model_tool_name(tool) for tool, _ in authorized if tool.kind == ToolKind.MCP}
            deferred = {tool.name: tool for tool in tools if tool.name in names}
            if deferred:
                tools.append(make_tool_search(execution, deferred, authorized))
                visible = [tool for tool in tools if tool.name not in deferred]
            else:
                visible = tools[:]
        else:
            visible = tools[:]
        knowledge = any((tool.metadata or {}).get("trace_kind") == RunCallKind.KNOWLEDGE for tool in tools)
        config = RuntimeRunConfig.from_run(
            run,
            tools,
            context_window=model.context_window,
            model_name=model.display_name,
            model_external_id=model.external_id,
            knowledge_scope=await load_knowledge_scope(db, run) if knowledge else None,
            recursion_limit=settings.recursion_limit,
            attachment_context_max_bytes=settings.attachment_context_max_bytes,
        )
        system, route = assemble_runtime_prompts(config, tools)
        if skill_files:
            visible.append(
                StructuredTool.from_function(
                    _read_file_schema,
                    name="read_file",
                    description="读取已授权的 Skill 文本或当前会话历史。历史文件每页最多 8192 字符，使用 next_offset 继续直到 EOF。",
                    args_schema=RuntimeTextFileReadIn,
                ),
            )
        block = attachment_prompt_block(attachment_text, run.paged_attachment_ids or [], run_id=run.id, agent_id=run.agent_id)
        data = ([block] if block else []) + images
        current = [
            {
                "type": "text",
                "text": input_text,
            },
            *data,
        ] if data else input_text
        output = config.max_output_tokens if config.max_output_tokens is not None else model.context_window // 4
        try:
            config.input_budget()
            input_limit = config.request_input_budget()
        except ValueError:
            input_limit = 0
        budget = estimate_context_budget(
            ([HumanMessage(content=route)] if route else []) + [HumanMessage(content=current)],
            SystemMessage(content=system + skill_prompt),
            visible,
            context_window=model.context_window,
            output_reserve=output,
            input_limit=input_limit,
        )
        budget["scope"] = ContextBudgetScope.SUBMISSION_PREFLIGHT
        budget["notice"] += " 提交估算包含初始可用工具和不可省略的本轮输入。历史及执行中新增的工具、记忆与交付资料由 Worker 再核对。"
        return budget

    budget = await estimate()
    if allow_paging and budget["fits"] is False and attachment_text and ModelCapability.TOOLS in (model.verified_capabilities or []):
        records = [json.loads(line) for line in attachment_text.split("\n")]
        paged = [item["artifact_id"] for item in records if len(item["content"]) > 2048]
        if paged:
            run.paged_attachment_ids = paged
            budget = await estimate()
    if budget["fits"] is False:
        raise CustomException(
            status_code=413,
            custom_code=10005,
            detail=(
                f"本轮请求预计需要 {budget['estimated_input_tokens']} 个输入 Token，"
                f"模型可用额度为 {budget['input_limit_tokens']}。请缩短输入、附件或工具配置。"
            ),
            data={
                "reason": RunModelFailureReason.CONTEXT,
                "context_budget": budget,
            },
        )
    return budget


async def _load_attachments(db: AsyncSession, run: AgentRun, max_bytes: int) -> tuple[str | None, list[dict]]:
    """复用 Worker 的附件完整性校验和图片请求结构。"""
    text = await load_model_attachment_context(db, run.id, run.owner_id, max_bytes=max_bytes)
    images = await load_model_image_context(db, run.id, run.owner_id, agent_id=run.agent_id)
    return text, images
