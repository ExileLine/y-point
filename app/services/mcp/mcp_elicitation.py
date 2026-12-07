# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 12:57:02
# @Author  : yangyuexiong
# @File    : mcp_elicitation.py

"""在同一个 MCP 工具请求内接收运行所有者的显式表单答复。"""

import asyncio
import json
from datetime import timedelta
from uuid import uuid4

import anyio
from jsonschema import Draft202012Validator, FormatChecker, SchemaError, ValidationError
from mcp.types import ElicitRequestFormParams, ElicitResult
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.enums import RunState
from app.models.runs.agent_run import AgentRun
from app.models.base import shanghai_now
from app.models.mcp.mcp_elicitation import McpElicitation
from app.services.tools.tool_registry import ToolContext

FORM_MAX_BYTES = 8192
FORM_MAX_SECONDS = 90
_FIELD_TYPES = {"string", "integer", "number", "boolean", "array"}
_FIELD_KEYS = {"type", "title", "description", "default", "enum", "enumNames", "oneOf", "anyOf",
               "format", "minimum", "maximum", "minLength", "maxLength", "minItems", "maxItems", "items"}


def _normalize_schema(raw: dict) -> dict | None:
    """接受有界的平面表单，并禁止 Schema 引入外部引用或嵌套对象。"""
    try:
        if len(json.dumps(raw, ensure_ascii=False, allow_nan=False).encode()) > FORM_MAX_BYTES:
            return None
        properties = raw.get("properties")
        if raw.get("type") != "object" or not isinstance(properties, dict) or not 1 <= len(properties) <= 16:
            return None
        required = raw.get("required", [])
        if not isinstance(required, list) or any(not isinstance(name, str) or name not in properties for name in required):
            return None
        for name, field in properties.items():
            if not 1 <= len(name) <= 80 or not isinstance(field, dict) or set(field) - _FIELD_KEYS or field.get("type") not in _FIELD_TYPES:
                return None
            variants = [field]
            if field["type"] == "array":
                items = field.get("items")
                if not isinstance(items, dict) or set(items) - {"type", "enum", "anyOf"} or items.get("type") != "string":
                    return None
                variants.append(items)
            elif "items" in field:
                return None
            for variant in variants:
                for key in ("oneOf", "anyOf"):
                    if key in variant and (not isinstance(variant[key], list) or any(
                        not isinstance(choice, dict) or set(choice) - {"const", "title"} or not isinstance(choice.get("const"), str)
                        for choice in variant[key]
                    )):
                        return None
        schema = {"type": "object", "properties": properties, "required": required, "additionalProperties": False}
        Draft202012Validator.check_schema(schema)
        return schema
    except (ValueError, TypeError, SchemaError, RecursionError):
        return None


async def elicit_form(context: ToolContext, tool_name: str, params, timeout: float) -> ElicitResult:
    """仅处理平面表单，等待期间占用原调用时限，结束后删除临时答复。"""
    if not isinstance(params, ElicitRequestFormParams) or len(params.message) > 1024:
        return ElicitResult(action="decline")
    schema = _normalize_schema(params.requestedSchema)
    if schema is None:
        return ElicitResult(action="decline")
    form_id = str(uuid4())
    expires_at = shanghai_now(naive=True) + timedelta(seconds=min(FORM_MAX_SECONDS, timeout))
    try:
        async with context.sessions.begin() as db:
            await context.require_active(db, enabled=lambda run: run.id == context.run_id)
            db.add(McpElicitation(
                id=form_id, run_id=context.run_id, lease_token=context.lease_token,
                tool_name=tool_name[:128], message=params.message, schema=schema, expires_at=expires_at,
            ))
        while shanghai_now(naive=True) < expires_at:
            async with context.sessions() as db:
                await context.require_active(db, enabled=lambda run: run.id == context.run_id)
                response = await db.scalar(select(McpElicitation.response).where(McpElicitation.id == form_id))
            if response is not None:
                return ElicitResult.model_validate(response)
            await asyncio.sleep(0.5)
    except ValueError:
        return ElicitResult(action="cancel")
    finally:
        with anyio.move_on_after(2, shield=True):
            async with context.sessions.begin() as db:
                await db.execute(delete(McpElicitation).where(McpElicitation.id == form_id))
    return ElicitResult(action="cancel")


def _pending(run: AgentRun) -> tuple:
    """只允许在当前运行租约下查看和填写仍未提交的表单。"""
    now = shanghai_now(naive=True)
    return (
        McpElicitation.run_id == run.id, McpElicitation.lease_token == run.lease_token,
        McpElicitation.response.is_(None), McpElicitation.expires_at > now,
        AgentRun.id == run.id, AgentRun.state == RunState.RUNNING,
        AgentRun.lease_token == run.lease_token, AgentRun.lease_expires_at > now,
    )


async def pending_forms(db: AsyncSession, run: AgentRun) -> list[dict]:
    """只返回当前运行有效表单的字段与提示。"""
    rows = await db.scalars(
        select(McpElicitation).join(AgentRun, AgentRun.id == McpElicitation.run_id).where(*_pending(run)).order_by(McpElicitation.expires_at)
    )
    return [
        {"id": row.id, "tool_name": row.tool_name, "message": row.message, "schema": row.schema}
        for row in rows
    ]


async def answer_form(db: AsyncSession, run: AgentRun, form_id: str, action: str, values: dict | None) -> None:
    """服务端验证字段，并以条件更新消费当前租约下的一次答复。"""
    check = (McpElicitation.id == form_id, *_pending(run))
    schema = await db.scalar(select(McpElicitation.schema).join(AgentRun, AgentRun.id == McpElicitation.run_id).where(*check))
    if schema is None:
        raise CustomException(status_code=409, custom_code=10005, detail="MCP 表单已结束或已提交")
    try:
        if action == "accept":
            if len(json.dumps(values, ensure_ascii=False, allow_nan=False).encode()) > FORM_MAX_BYTES:
                raise ValueError("form size")
            Draft202012Validator(schema, format_checker=FormatChecker()).validate(values)
        elif values is not None:
            raise ValueError("unexpected form data")
    except (ValueError, ValidationError, RecursionError):
        raise CustomException(status_code=400, custom_code=10006, detail="填写内容不符合 MCP 表单要求") from None
    authorized = select(AgentRun.id).where(*_pending(run)[4:]).exists()
    result = await db.execute(
        update(McpElicitation).where(McpElicitation.id == form_id, *_pending(run)[:4], authorized)
        .values(response={"action": action, "content": values})
    )
    if result.rowcount != 1:
        raise CustomException(status_code=409, custom_code=10005, detail="MCP 表单已结束或已提交")
    await db.commit()


async def prune_expired_forms(db: AsyncSession) -> None:
    """回收 Worker 强制退出后留下的临时表单。"""
    await db.execute(delete(McpElicitation).where(McpElicitation.expires_at <= shanghai_now(naive=True)))
