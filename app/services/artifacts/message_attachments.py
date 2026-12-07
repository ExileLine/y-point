# -*- coding: utf-8 -*-
# @Time    : 2026-10-26 22:35:00
# @Author  : yangyuexiong
# @File    : message_attachments.py
"""批量读取消息中的上传文件引用及当前可用状态。"""

import asyncio
import base64
import hashlib
import io
import json

from PIL import Image
from boto3.exceptions import Boto3Error
from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.enums import ArtifactOrigin, ArtifactState, MessageRole, ModelCapability, PromptDataSource
from app.models.artifacts.agent_message_attachment import AgentMessageAttachment
from app.models.runs.agent_run_message import AgentRunMessage
from app.models.artifacts.artifact import Artifact
from app.models.base import shanghai_now
from app.models.models.model_catalog import ModelCatalog
from app.services.artifacts.attachment_text import CONTEXT_MEDIA_TYPES, context_max_bytes, extract_context_text
from app.services.artifacts.artifact_store import ArtifactSettings, MAX_IMAGE_BYTES, artifact_root, can_access_result_source
from app.services.artifacts.artifact_sources import load_read_source_artifact_ids
from app.services.artifacts.private_blob_store import read_blob
from app.services.runs.prompt_assembly import wrap_prompt_data


class AttachmentContextUnavailable(ValueError):
    """已选择的模型上下文附件在执行前失效或内容不匹配。"""


IMAGE_CONTEXT_MEDIA_TYPES = frozenset({"image/png", "image/jpeg"})


def attachment_prompt_block(context: str | None, paged_ids: list[str], *, run_id: str, agent_id: int | None) -> dict | None:
    """为分段附件提供定位和总字符数，其余附件保留全文。"""
    if context is None:
        return None
    records = [json.loads(line) for line in context.split("\n")]
    for record in records:
        if record["artifact_id"] in paged_ids:
            record["total_characters"] = len(record.pop("content"))
            record["reader"] = "read_attachment_page"
    return {
        "type": "text",
        "text": wrap_prompt_data(records, PromptDataSource.ATTACHMENT, run_id=run_id, agent_id=agent_id, owned=True),
    }


async def load_model_attachment_context(
    db: AsyncSession, run_id: str, owner_id: int, *, max_bytes: int | None = None, artifacts: ArtifactSettings | None = None, artifact_id: str | None = None,
) -> str | None:
    """按提交顺序验证并提取选中文件；原始字节不写入公开消息。"""
    references = (
        await db.scalars(
            select(AgentMessageAttachment)
            .join(AgentRunMessage, AgentRunMessage.id == AgentMessageAttachment.message_id)
            .where(
                AgentRunMessage.run_id == run_id,
                AgentRunMessage.owner_id == owner_id,
                AgentRunMessage.role == MessageRole.USER,
                AgentMessageAttachment.included_in_context.is_(True),
                AgentMessageAttachment.media_type.in_(CONTEXT_MEDIA_TYPES),
                *([AgentMessageAttachment.artifact_id == artifact_id] if artifact_id is not None else []),
            )
            .order_by(AgentMessageAttachment.position),
        )
    ).all()
    if not references:
        return None
    if len(references) > 5:
        raise AttachmentContextUnavailable("模型上下文附件超出限制")
    items = (
        await db.scalars(
            select(Artifact).where(
                Artifact.id.in_([item.artifact_id for item in references]),
                Artifact.owner_id == owner_id,
                Artifact.source == ArtifactOrigin.UPLOAD,
                Artifact.run_id.is_(None),
                Artifact.state == ArtifactState.READY,
                Artifact.status == 1,
                Artifact.is_deleted == 0,
                Artifact.media_type.in_(CONTEXT_MEDIA_TYPES),
                (Artifact.expires_at.is_(None) | (Artifact.expires_at > shanghai_now(naive=True))),
            ),
        )
    ).all()
    by_id = {item.id: item for item in items}
    if len(by_id) != len(references):
        raise AttachmentContextUnavailable("模型上下文附件不可用")
    for reference in references:
        item = by_id[reference.artifact_id]
        if (
            item.byte_size != reference.byte_size
            or item.filename != reference.filename
            or item.media_type != reference.media_type
            or reference.sha256 is not None and item.sha256 != reference.sha256
        ):
            raise AttachmentContextUnavailable("模型上下文附件已变化")
    return await build_attachment_context([by_id[reference.artifact_id] for reference in references], max_bytes=max_bytes, artifacts=artifacts)


async def build_attachment_context(items: list[Artifact], *, max_bytes: int | None = None, artifacts: ArtifactSettings | None = None) -> str | None:
    """对已授权文件执行与 worker 一致的完整文本提取、摘要校验和总预算核对。"""
    if not items:
        return None
    artifacts = artifacts if artifacts is not None else ArtifactSettings.capture()
    byte_limit = max_bytes if max_bytes is not None else context_max_bytes()
    chunks = []
    for item in items:
        try:
            content = await read_blob(
                artifact_root(artifacts.directory), item.storage_key, max_bytes=artifacts.max_read_bytes, storage=artifacts.storage,
            )
            if len(content) != item.byte_size or hashlib.sha256(content).hexdigest() != item.sha256:
                raise AttachmentContextUnavailable("模型上下文附件校验失败")
            decoded = await asyncio.to_thread(extract_context_text, content, item.media_type, max_bytes=byte_limit)
        except (OSError, UnicodeError, ValueError, Boto3Error, BotoCoreError, ClientError):
            raise AttachmentContextUnavailable("模型上下文附件不可读取") from None
        except Exception:  # noqa: BLE001 - 第三方解析器的损坏文件错误统一归类。
            raise AttachmentContextUnavailable("模型上下文附件不可解析") from None
        chunks.append(
            json.dumps(
                {
                    "artifact_id": item.id,
                    "filename": item.filename,
                    "media_type": item.media_type,
                    "content": decoded,
                },
                ensure_ascii=False,
            ),
        )
    if sum(len(chunk.encode("utf-8")) for chunk in chunks) + len(chunks) - 1 > byte_limit:
        raise AttachmentContextUnavailable(f"模型上下文附件提取文本超过 {byte_limit / (1024 * 1024):g} MiB 限制")
    return "\n".join(chunks)


async def load_model_image_context(
    db: AsyncSession, run_id: str, owner_id: int, *, agent_id: int | None = None, artifacts: ArtifactSettings | None = None,
) -> list[dict]:
    """复核图片上传引用，并以剥除元数据的内嵌图片块交给视觉模型。"""
    references = (
        await db.scalars(
            select(AgentMessageAttachment)
            .join(AgentRunMessage, AgentRunMessage.id == AgentMessageAttachment.message_id)
            .where(
                AgentRunMessage.run_id == run_id,
                AgentRunMessage.owner_id == owner_id,
                AgentRunMessage.role == MessageRole.USER,
                AgentMessageAttachment.included_in_context.is_(True),
                AgentMessageAttachment.media_type.in_(IMAGE_CONTEXT_MEDIA_TYPES),
            )
            .order_by(AgentMessageAttachment.position),
        )
    ).all()
    if not references:
        return []
    if len(references) > 2:
        raise AttachmentContextUnavailable("单轮最多读取两张图片")
    items = (
        await db.scalars(
            select(Artifact).where(
                Artifact.id.in_([item.artifact_id for item in references]),
                Artifact.owner_id == owner_id,
                Artifact.source == ArtifactOrigin.UPLOAD,
                Artifact.run_id.is_(None),
                Artifact.state == ArtifactState.READY,
                Artifact.status == 1,
                Artifact.is_deleted == 0,
                Artifact.media_type.in_(IMAGE_CONTEXT_MEDIA_TYPES),
                (Artifact.expires_at.is_(None) | (Artifact.expires_at > shanghai_now(naive=True))),
            ),
        )
    ).all()
    by_id = {item.id: item for item in items}
    if len(by_id) != len(references):
        raise AttachmentContextUnavailable("模型上下文图片不可用")
    blocks = []
    for reference in references:
        item = by_id[reference.artifact_id]
        if (
            item.byte_size != reference.byte_size
            or item.filename != reference.filename
            or item.media_type != reference.media_type
            or reference.sha256 is not None and item.sha256 != reference.sha256
        ):
            raise AttachmentContextUnavailable("模型上下文图片已变化")
        try:
            artifacts = artifacts if artifacts is not None else ArtifactSettings.capture()
            content = await read_blob(artifact_root(artifacts.directory), item.storage_key, max_bytes=MAX_IMAGE_BYTES, storage=artifacts.storage)
            if len(content) != item.byte_size or hashlib.sha256(content).hexdigest() != item.sha256:
                raise AttachmentContextUnavailable("模型上下文图片校验失败")
            with Image.open(io.BytesIO(content)) as image:
                if image.format != ("PNG" if item.media_type == "image/png" else "JPEG") or getattr(image, "n_frames", 1) != 1:
                    raise ValueError("图片格式无效")
                if not 1 <= image.width <= 2048 or not 1 <= image.height <= 2048:
                    raise ValueError("图片尺寸无效")
                output = io.BytesIO()
                image.convert("RGB").save(output, format="PNG" if item.media_type == "image/png" else "JPEG")
            if output.tell() > MAX_IMAGE_BYTES:
                raise ValueError("图片编码超过限制")
        except Exception:  # noqa: BLE001 - 存储和图片解析错误统一归类。
            raise AttachmentContextUnavailable("模型上下文图片不可读取") from None
        blocks.append(
            {
                "type": "text",
                "text": wrap_prompt_data(
                    {
                        "filename": reference.filename,
                        "artifact_id": item.id,
                        "media_type": item.media_type,
                    },
                    PromptDataSource.ATTACHMENT,
                    run_id=run_id,
                    agent_id=agent_id,
                    owned=True,
                ),
            },
        )
        blocks.append(
            {
                "type": "image_url",
                "image_url": {
                    "url": f"data:{item.media_type};base64,{base64.b64encode(output.getvalue()).decode('ascii')}",
                },
            },
        )
    return blocks


async def load_run_context_artifact_ids(db: AsyncSession, owner_id: int, run_ids: list[str]) -> dict[str, list[str]]:
    """返回各 Run 用户消息曾选入模型上下文的上传文件 ID。"""
    if not run_ids:
        return {}
    rows = (
        await db.execute(
            select(AgentRunMessage.run_id, AgentMessageAttachment.artifact_id)
            .join(AgentMessageAttachment, AgentMessageAttachment.message_id == AgentRunMessage.id)
            .where(
                AgentRunMessage.run_id.in_(run_ids),
                AgentRunMessage.owner_id == owner_id,
                AgentRunMessage.role == MessageRole.USER,
                AgentMessageAttachment.included_in_context.is_(True),
            )
            .order_by(AgentRunMessage.id, AgentMessageAttachment.position),
        )
    ).all()
    by_run: dict[str, list[str]] = {}
    for run_id, artifact_id in rows:
        by_run.setdefault(run_id, []).append(artifact_id)
    return by_run


async def load_message_attachments(db: AsyncSession, owner_id: int, message_ids: list[int]) -> dict[int, list[dict]]:
    """返回历史快照；文件是否可下载仍由下载接口逐次核对。"""
    if not message_ids:
        return {}
    references = (
        await db.scalars(
            select(AgentMessageAttachment)
            .where(AgentMessageAttachment.message_id.in_(message_ids))
            .order_by(AgentMessageAttachment.message_id, AgentMessageAttachment.position),
        )
    ).all()
    if not references:
        return {}
    available = set(
        (
            await db.scalars(
                select(Artifact.id).where(
                    Artifact.id.in_([item.artifact_id for item in references]),
                    Artifact.owner_id == owner_id,
                    Artifact.source == ArtifactOrigin.UPLOAD,
                    Artifact.state == ArtifactState.READY,
                    Artifact.is_deleted == 0,
                    (Artifact.expires_at.is_(None) | (Artifact.expires_at > shanghai_now(naive=True))),
                ),
            )
        ).all(),
    )
    by_message: dict[int, list[dict]] = {}
    for item in references:
        by_message.setdefault(item.message_id, []).append(
            {
                "artifact_id": item.artifact_id,
                "filename": item.filename,
                "media_type": item.media_type,
                "byte_size": item.byte_size,
                "included_in_context": item.included_in_context,
                "available": item.artifact_id in available,
            },
        )
    return by_message


async def load_message_artifacts(db: AsyncSession, owner_id: int, assistant_messages: list[AgentRunMessage]) -> dict[int, list[dict]]:
    """按 Run 批量关联生成产物，保留已删除产物的历史位置。"""
    if not assistant_messages:
        return {}
    message_by_run = {message.run_id: message.id for message in assistant_messages if message.role == MessageRole.ASSISTANT}
    if not message_by_run:
        return {}
    items = (
        await db.scalars(
            select(Artifact)
            .where(
                Artifact.run_id.in_(message_by_run),
                Artifact.owner_id == owner_id,
                Artifact.source == ArtifactOrigin.GENERATED,
                Artifact.state != ArtifactState.PENDING,
            )
            .order_by(Artifact.create_time, Artifact.id),
        )
    ).all()
    context_by_run = await load_run_context_artifact_ids(db, owner_id, list(message_by_run))
    read_sources = await load_read_source_artifact_ids(db, owner_id, [item.id for item in items])
    now = shanghai_now(naive=True)
    by_message: dict[int, list[dict]] = {}
    for item in items:
        by_message.setdefault(message_by_run[item.run_id], []).append(
            {
                "artifact_id": item.id,
                "filename": item.filename,
                "media_type": item.media_type,
                "byte_size": item.byte_size,
                "context_artifact_ids": context_by_run.get(item.run_id, []),
                "read_source_artifact_ids": read_sources.get(item.id, []),
                "template_source": item.template_source,
                **(
                    {
                        "tool_result": item.tool_result,
                        "sha256": item.sha256,
                    }
                    if item.tool_result is not None
                    else {}
                ),
                "available": item.state == ArtifactState.READY
                and item.is_deleted == 0
                and item.status == 1
                and (item.expires_at is None or item.expires_at > now)
                and (item.tool_result is None or await can_access_result_source(db, item.run_id, owner_id, item.tool_result)),
            },
        )
    return by_message


async def load_submission_artifacts(db: AsyncSession, owner_id: int, artifact_ids: list[str]) -> list[Artifact]:
    """提交前检查全部引用，避免混入其他用户或已失效文件。"""
    if len(set(artifact_ids)) != len(artifact_ids):
        raise CustomException(status_code=400, custom_code=10006, detail="附件 ID 不能重复")
    if not artifact_ids:
        return []
    items = (
        await db.scalars(
            select(Artifact)
            .where(
                Artifact.id.in_(artifact_ids),
                Artifact.owner_id == owner_id,
                Artifact.source == ArtifactOrigin.UPLOAD,
                Artifact.run_id.is_(None),
                Artifact.state == ArtifactState.READY,
                Artifact.status == 1,
                Artifact.is_deleted == 0,
                (Artifact.expires_at.is_(None) | (Artifact.expires_at > shanghai_now(naive=True))),
            )
            .with_for_update(),
        )
    ).all()
    by_id = {item.id: item for item in items}
    if len(by_id) != len(artifact_ids):
        raise CustomException(status_code=404, custom_code=10002, detail="附件不存在或已失效")
    return [by_id[item_id] for item_id in artifact_ids]


async def check_context_files(artifacts: list[Artifact], context_ids: set[str], model: ModelCatalog, *, max_bytes: int | None = None) -> int:
    """在提交前复用完整文本提取预算；图片能力与格式分别核对。"""
    context = [item for item in artifacts if item.id in context_ids]
    images = [item for item in context if item.media_type in IMAGE_CONTEXT_MEDIA_TYPES]
    if any(item.media_type not in CONTEXT_MEDIA_TYPES | IMAGE_CONTEXT_MEDIA_TYPES for item in context):
        raise CustomException(status_code=400, custom_code=10006, detail="附件格式不能进入模型上下文")
    if images and ModelCapability.VISION not in (model.verified_capabilities or []):
        raise CustomException(status_code=409, custom_code=10005, detail="当前模型未验证视觉能力，请切换模型或取消图片上下文")
    if len(images) > 2:
        raise CustomException(status_code=400, custom_code=10006, detail="单轮最多读取两张图片")
    max_bytes = max_bytes if max_bytes is not None else context_max_bytes()
    if sum(item.byte_size for item in context if item.media_type in {"text/plain", "text/markdown"}) > max_bytes:
        raise CustomException(status_code=413, custom_code=10005, detail=f"文本上下文附件超过 {max_bytes / (1024 * 1024):g} MiB 限制")
    try:
        text = await asyncio.wait_for(
            build_attachment_context([item for item in context if item.media_type in CONTEXT_MEDIA_TYPES], max_bytes=max_bytes),
            timeout=10,
        )
    except (ValueError, TimeoutError) as exc:
        raise CustomException(
            status_code=400,
            custom_code=10006,
            detail=f"附件正文无法读取或超过 {max_bytes / (1024 * 1024):g} MiB，请拆分文档或改用知识库",
        ) from exc
    return len((text or "").encode())


async def save_run_attachments(db: AsyncSession, run_id: str, artifacts: list[Artifact], context_ids: set[str]) -> None:
    """按提交顺序保存用户消息的已授权附件。"""
    message_id = await db.scalar(select(AgentRunMessage.id).where(AgentRunMessage.run_id == run_id, AgentRunMessage.role == MessageRole.USER))
    db.add_all(
        [
            AgentMessageAttachment(
                message_id=message_id,
                artifact_id=item.id,
                position=position,
                filename=item.filename,
                media_type=item.media_type,
                byte_size=item.byte_size,
                sha256=item.sha256,
                included_in_context=item.id in context_ids,
            )
            for position, item in enumerate(artifacts)
        ],
    )
