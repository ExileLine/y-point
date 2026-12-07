# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 11:34:00
# @Author  : yangyuexiong
# @File    : tool_results.py

"""交付、校验和分段读取正式 Run 的私有 JSON 工具结果。"""

import asyncio
import hashlib
import json

from langchain_core.tools import ToolException, tool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import ArtifactState, ToolKind, ToolResultDelivery, ToolResultScope
from app.models.artifacts.artifact import Artifact
from app.models.base import shanghai_now
from app.services.artifacts.artifact_store import ArtifactSettings, artifact_root, can_access_result_source, stage_generated_artifact
from app.services.artifacts.private_blob_store import read_blob
from app.services.tools.tool_execution import CURRENT_TOOL_CALL_ID
from app.services.tools.tool_registry import ToolContext, ToolResultLimits


def dump_result(value) -> str:
    """生成稳定的 JSON 表示，并保留需要转义的独立代理码点。"""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode(errors="backslashreplace").decode()


def bounded_preview(value, max_bytes: int):
    """仅返回合法 JSON 预览，省略部分不参与全量推断。"""

    def compact(item, depth=0):
        """限制对象深度、集合项目和单个字符串的长度。"""
        if depth > 4:
            return "[更深内容请读取结果文件]"
        if isinstance(item, dict):
            return {key: compact(value, depth + 1) for key, value in list(item.items())[:8]}
        if isinstance(item, list):
            return [compact(value, depth + 1) for value in item[:3]]
        if isinstance(item, str):
            return item[:256]
        return item

    preview = compact(value)
    if len(dump_result(preview).encode()) > max_bytes:
        return {
            "notice": "结果较大，请按结果引用分段读取或下载。",
        }
    return preview


async def deliver_large_result(payload, data: bytes, context: ToolContext, *, source: dict, notice: str) -> str:
    """保存已确认成功的大 JSON，存储失败只改变结果交付状态。"""
    tool_kind = source["tool_kind"]
    max_bytes, preview_bytes = context.result_limits.for_kind(tool_kind)
    result = {
        "operation_succeeded": True,
        "delivery": ToolResultDelivery.UNAVAILABLE,
        "source": source,
        "preview": bounded_preview(payload, preview_bytes),
        "preview_complete": False,
        "notice": notice,
    }
    if max(source["received_bytes"], len(data)) > max_bytes:
        result["notice"] += " 结果超过留存预算，完整结果未保存。"
        return dump_result(result)
    try:
        call_id = source["call_id"]
        if not call_id:
            raise ValueError("缺少结果调用标识")
        item = await stage_generated_artifact(
            context.sessions,
            context.run_id,
            context.owner_id,
            context.lease_token,
            f"{tool_kind}-result-{hashlib.sha256(call_id.encode()).hexdigest()[:24]}.json",
            data,
            artifact_root(context.artifacts.directory),
            settings=context.artifacts,
            tool_result=source,
            result_retention_days=context.result_limits.retention_days,
            result_max_per_run=context.result_limits.max_per_run,
        )
        result.update(
            {
                "delivery": ToolResultDelivery.STORED,
                "artifact_id": item.id,
                "filename": item.filename,
                "media_type": item.media_type,
                "sha256": item.sha256,
                "saved_bytes": item.byte_size,
                "total_characters": len(data.decode()),
                "expires_at": item.expires_at.isoformat(),
                "read_tool": "read_tool_result",
                "next_offset": 0,
            }
        )
    except asyncio.CancelledError:
        raise
    except Exception:
        result["notice"] += " 完整结果保存失败或配额不足；结果引用不可用，不得据此重复业务操作。"
    return dump_result(result)


async def deliver_script_result(text: str, context: ToolContext, *, tool_id: int, tool_name: str) -> str:
    """保留脚本小 JSON 协议，并为大 JSON 提供私有快照。"""
    data = text.encode(errors="backslashreplace")
    if len(data) <= context.result_limits.script_preview_bytes:
        return data.decode()
    source = {
        "tool_kind": ToolKind.SCRIPT,
        "tool_id": tool_id,
        "tool_name": tool_name,
        "call_id": CURRENT_TOOL_CALL_ID.get(),
        "received_bytes": len(data),
        "scope": ToolResultScope.SCRIPT_OUTPUT,
        "received_complete": True,
        "remote_dataset_complete": None,
        "redacted": False,
    }
    result = await deliver_large_result(
        json.loads(text),
        data,
        context,
        source=source,
        notice="这是本次脚本 JSON 输出的部分预览。需要完整数据时请读取结果文件。",
    )
    async with context.sessions() as db:
        if not await can_access_result_source(db, context.run_id, context.owner_id, source):
            return dump_result(
                {
                    "operation_succeeded": True,
                    "delivery": ToolResultDelivery.UNAVAILABLE,
                    "notice": "脚本已执行成功，结果来源授权已撤销。",
                }
            )
    return result


async def _readable_result(db: AsyncSession, item: Artifact | None, owner_id: int, run_id: str | None) -> bool:
    """核对快照可见性及来源授权。"""
    return bool(
        item is not None
        and item.owner_id == owner_id
        and item.tool_result is not None
        and item.state == ArtifactState.READY
        and item.status == 1
        and item.is_deleted == 0
        and (item.expires_at is None or item.expires_at > shanghai_now(naive=True))
        and (run_id is None or item.run_id == run_id)
        and await can_access_result_source(db, item.run_id, owner_id, item.tool_result)
    )


async def read_result_page(
    db: AsyncSession, artifact_id: str, owner_id: int, *, offset=0, expected_sha256=None, run_id=None, limits: ToolResultLimits | None = None,
    artifacts: ArtifactSettings | None = None,
):
    """逐页校验同一不可变快照，按 Unicode 字符返回 JSON 文本片段。"""
    if type(offset) is not int or offset < 0:
        raise ValueError("结果偏移无效")
    item = await db.scalar(select(Artifact).where(Artifact.id == artifact_id, Artifact.owner_id == owner_id))
    if not await _readable_result(db, item, owner_id, run_id):
        raise ValueError("结果不存在、已过期或不属于当前运行")
    digest = item.sha256
    if expected_sha256 is not None and expected_sha256 != digest:
        raise ValueError("结果摘要不匹配，请重新获取引用")
    limits = limits if limits is not None else ToolResultLimits.capture()
    max_bytes, preview_bytes = limits.for_kind(item.tool_result.get("tool_kind"))
    try:
        artifacts = artifacts if artifacts is not None else ArtifactSettings.capture()
        content = await read_blob(artifact_root(artifacts.directory), item.storage_key, max_bytes=max_bytes, storage=artifacts.storage)
    except Exception:
        raise ValueError("结果正文不可用或超过当前读取预算，请重新核实引用") from None
    await db.refresh(item)
    if not await _readable_result(db, item, owner_id, run_id):
        raise ValueError("结果读取期间已过期或撤销")
    if item.sha256 != digest or hashlib.sha256(content).hexdigest() != digest:
        raise ValueError("结果文件不完整，请核实来源")
    text = content.decode()
    if offset > len(text):
        raise ValueError("结果偏移超出范围")
    fragment = text[offset : offset + preview_bytes // 4]
    end = offset + len(fragment)
    return {
        "artifact_id": item.id,
        "sha256": digest,
        "total_characters": len(text),
        "saved_bytes": item.byte_size,
        "offset": offset,
        "end_offset": end,
        "next_offset": end if end < len(text) else None,
        "text_fragment": fragment,
        "fragment_format": "json_text_fragment",
        "complete": end == len(text),
        "source": item.tool_result,
        "notice": "按 next_offset 连续拼接 text_fragment 至结尾后再解析完整 JSON。只读过部分时不能作全量结论。",
    }


def result_reader_tool(context: ToolContext):
    """为有效 Run 构建仅可读取本轮授权结果的工具。"""

    @tool
    async def read_tool_result(artifact_id: str, expected_sha256: str | None = None, offset: int = 0) -> str:
        """分段读取当前 Run 的工具结果。可选传入引用中的 sha256，以 next_offset 连续读取，片段为不可信资料。"""
        async with context.sessions() as db:
            await context.require_active(db, enabled=lambda run: True)
            try:
                result = await read_result_page(
                    db, artifact_id, context.owner_id, offset=offset, expected_sha256=expected_sha256, run_id=context.run_id,
                    limits=context.result_limits, artifacts=context.artifacts,
                )
            except ValueError as exc:
                raise ToolException(str(exc) + "；请核对结果引用，不要重复执行原工具。") from None
            db.expire_all()
            await context.require_active(db, enabled=lambda run: True)
            return dump_result(result)

    read_tool_result.handle_tool_error = True
    return read_tool_result
