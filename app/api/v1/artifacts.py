# -*- coding: utf-8 -*-
# @Time    : 2026-10-23 15:24:18
# @Author  : yangyuexiong
# @File    : artifacts.py

"""提供私有附件上传、查询与授权下载。"""

import asyncio
from pathlib import Path

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from botocore.exceptions import BotoCoreError, ClientError
from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from urllib.parse import quote

from app.core.enums import ArtifactOrigin, ArtifactState
from app.core.custom_exception import CustomException
from app.core.response import api_response
from app.core.security import get_current_admin, require_admin
from app.db.session import get_db_session
from app.models.admin import Admin
from app.models.agent_run import AgentRun
from app.models.artifact import Artifact
from app.models.knowledge import KnowledgeDocumentVersion
from app.models.base import shanghai_now
from app.schemas.artifact import ArtifactOut
from app.schemas.artifact_cleanup import ArtifactCleanupIn
from app.services.artifact_cleanup import cleanup_files, list_cleanup_files
from app.services.artifact_store import (
    MAX_FILES,
    artifact_read_max_bytes,
    upload_max_bytes,
    ArtifactValidationError,
    artifact_root,
    can_access_result_source,
    enforce_owner_quota,
    save_upload,
    storage_path,
)
from app.services.artifact_sources import load_read_source_artifact_ids
from app.services.artifact_preview import PREVIEW_MEDIA_TYPES, build_artifact_preview
from app.services.message_attachments import load_run_context_artifact_ids
from app.services.private_blob_store import delete_blob, read_blob, using_s3
from app.services.tool_results import read_result_page
from app.services.workspace_handoff import workspace_origin, workspace_run_visible

router = APIRouter(prefix="/artifacts", tags=["artifacts"])


async def _owned_artifact(db: AsyncSession, artifact_id: str, owner_id: int, *, check_result_source: bool = True) -> Artifact:
    """将不存在、过期和跨用户文件统一隐藏为 404。"""
    artifact = await db.get(Artifact, artifact_id)
    if (
        artifact is None
        or artifact.owner_id != owner_id
        or artifact.state != ArtifactState.READY
        or artifact.status != 1
        or artifact.is_deleted != 0
        or artifact.expires_at is not None
        and artifact.expires_at <= shanghai_now(naive=True)
        or check_result_source
        and artifact.tool_result is not None
        and not await can_access_result_source(db, artifact.run_id, owner_id, artifact.tool_result)
    ):
        raise CustomException(status_code=404, custom_code=10002, detail="文件不存在")
    if artifact.run_id is not None:
        run = await db.get(AgentRun, artifact.run_id)
        if run and await workspace_origin(db, run) and not await workspace_run_visible(db, run):
            raise CustomException(status_code=404, custom_code=10002, detail="文件不存在")
    return artifact


async def _cleanup_failed_uploads(saved: list[tuple[Artifact, Path]], root: Path) -> None:
    """逐项尝试清理整批文件，保留上传或提交时的原始错误。"""
    for item, path in saved:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("上传回滚后的本地清理失败：{}", type(exc).__name__)
        try:
            await delete_blob(root, item.storage_key)
        except Exception as exc:
            logger.warning("上传回滚后的对象清理失败：{}", type(exc).__name__)


@router.post("/uploads", summary="上传多个私有文件")
async def upload_artifacts(
    request: Request,
    files: list[UploadFile] = File(description="本批上传文件，最多 5 个，单文件上限由 /agents/runtime-limits 返回"),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """校验并持久化本批文件；任一失败时清理本批写入。"""
    length = request.headers.get("content-length")
    if length is not None and length.isdecimal() and int(length) > MAX_FILES * upload_max_bytes() + 1024 * 1024:
        raise CustomException(status_code=413, custom_code=10005, detail="上传请求超过大小限制")
    if not 1 <= len(files) <= MAX_FILES:
        raise CustomException(status_code=400, custom_code=10006, detail="每批只允许上传 1 到 5 个文件")
    root = artifact_root()
    saved: list[tuple[Artifact, Path]] = []
    try:
        for file in files:
            saved.append(await save_upload(file, actor.id, root))
        await enforce_owner_quota(db, actor.id, add_count=len(saved), add_bytes=sum((item.byte_size for item, _ in saved)))
        db.add_all([item for item, _ in saved])
        await db.commit()
    except ArtifactValidationError as exc:
        await db.rollback()
        await _cleanup_failed_uploads(saved, root)
        raise CustomException(status_code=400, custom_code=10006, detail=str(exc)) from None
    except BaseException:
        await db.rollback()
        await _cleanup_failed_uploads(saved, root)
        raise
    return api_response(
        http_code=201,
        code=201,
        data=[ArtifactOut.model_validate(item).model_dump(mode="json") for item, _ in saved],
        is_pop=False,
    )


@router.get("/dev-files", summary="开发环境按智能体或会话盘点本地文件")
async def list_development_files(
    agent_id: int | None = Query(None, ge=1, description="智能体 ID，与 session_id 二选一", examples=[11]),
    session_id: str | None = Query(
        None,
        min_length=1,
        max_length=36,
        description="会话 ID，与 agent_id 二选一",
        examples=["3c180865-bbbf-42b1-a484-e588d29a9152"],
    ),
    page: int = Query(1, ge=1, description="页码", examples=[1]),
    page_size: int = Query(100, ge=1, le=200, description="每页数量", examples=[100]),
    actor: Admin = Depends(require_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """仅开发环境管理员可盘点自己的上传物及产物，返回原名与磁盘名而不返回绝对路径。"""
    result = await list_cleanup_files(db, actor.id, agent_id=agent_id, session_id=session_id, page=page, page_size=page_size)
    response = api_response(data=result.model_dump(mode="json"), is_pop=False)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/dev-files/delete", summary="开发环境按名称批量物理删除本地文件")
async def delete_development_files(body: ArtifactCleanupIn, actor: Admin = Depends(require_admin), db: AsyncSession = Depends(get_db_session)):
    """清理本人文件并撤销记录访问；原名歧义、受保护资源及未结束任务在整批删除前拒绝。"""
    result = await cleanup_files(db, actor.id, body.filenames)
    response = api_response(data=result.model_dump(mode="json"))
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/{artifact_id}", summary="查询私有文件元数据")
async def read_artifact(artifact_id: str, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """仅文件所有者可以查看不含存储路径的元数据。"""
    item = await _owned_artifact(db, artifact_id, actor.id)
    data = ArtifactOut.model_validate(item).model_dump(mode="json")
    if item.source == ArtifactOrigin.GENERATED and item.run_id is not None:
        data["context_artifact_ids"] = (await load_run_context_artifact_ids(db, actor.id, [item.run_id])).get(item.run_id, [])
        data["read_source_artifact_ids"] = (await load_read_source_artifact_ids(db, actor.id, [item.id])).get(item.id, [])
    return api_response(data=data, datetime_format=False)


@router.get("", summary="查询运行产物列表")
async def list_run_artifacts(run_id: str, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """只向运行所有者列出仍有效的已发布产物引用。"""
    run = await db.get(AgentRun, run_id)
    if run is None or run.owner_id != actor.id or (await workspace_origin(db, run) and not await workspace_run_visible(db, run)):
        raise CustomException(status_code=404, custom_code=10002, detail="运行不存在")
    statement = (
        select(Artifact)
        .where(
            Artifact.run_id == run_id,
            Artifact.owner_id == actor.id,
            Artifact.source == ArtifactOrigin.GENERATED,
            Artifact.state == ArtifactState.READY,
            Artifact.status == 1,
            Artifact.is_deleted == 0,
            (Artifact.expires_at.is_(None) | (Artifact.expires_at > shanghai_now(naive=True))),
        )
        .order_by(Artifact.create_time, Artifact.id)
    )
    items = (await db.scalars(statement)).all()
    items = [item for item in items if item.tool_result is None or await can_access_result_source(db, item.run_id, actor.id, item.tool_result)]
    context_ids = (await load_run_context_artifact_ids(db, actor.id, [run_id])).get(run_id, [])
    read_sources = await load_read_source_artifact_ids(db, actor.id, [item.id for item in items])
    return api_response(
        data=[
            {
                **ArtifactOut.model_validate(item).model_dump(mode="json"),
                "context_artifact_ids": context_ids,
                "read_source_artifact_ids": read_sources.get(item.id, []),
            }
            for item in items
        ],
        is_pop=False,
    )


@router.get("/{artifact_id}/preview", summary="预览私有文档内容")
async def preview_artifact(artifact_id: str, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """逐次校验文件所有权和有效期，返回有界静态内容，不执行脚本或公式。"""
    item = await _owned_artifact(db, artifact_id, actor.id)
    if item.media_type not in PREVIEW_MEDIA_TYPES:
        raise CustomException(status_code=415, custom_code=10006, detail="暂不支持该类型的预览，请下载原件查看")
    try:
        content = await read_blob(artifact_root(), item.storage_key, max_bytes=artifact_read_max_bytes())
    except (OSError, ValueError, BotoCoreError, ClientError):
        raise CustomException(status_code=404, custom_code=10002, detail="文件不存在") from None
    try:
        preview = await asyncio.to_thread(build_artifact_preview, item.id, item.filename, item.media_type, content)
    except Exception as exc:
        logger.warning("文件预览解析失败：{}", type(exc).__name__)
        raise CustomException(status_code=422, custom_code=10006, detail="文件内容无法预览，请下载原件查看") from None
    response = api_response(data=preview.model_dump(mode="json"), is_pop=False)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@router.get("/{artifact_id}/download", summary="下载私有文件")
async def download_artifact(artifact_id: str, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """逐次校验所有权后返回文件字节流，下载响应保留文件媒体类型。"""
    item = await _owned_artifact(db, artifact_id, actor.id)
    if using_s3():
        try:
            content = await read_blob(artifact_root(), item.storage_key, max_bytes=artifact_read_max_bytes())
        except (OSError, ValueError, BotoCoreError, ClientError):
            raise CustomException(status_code=404, custom_code=10002, detail="文件不存在") from None
        return Response(
            content,
            media_type=item.media_type,
            headers={
                "Content-Disposition": f"attachment; filename*=utf-8''{quote(item.filename)}",
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, no-store",
            },
        )
    path = storage_path(artifact_root(), item.storage_key)
    if not path.is_file() or path.is_symlink():
        raise CustomException(status_code=404, custom_code=10002, detail="文件不存在")
    return FileResponse(
        path,
        media_type=item.media_type,
        filename=item.filename,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.delete("/{artifact_id}", summary="删除私有文件")
async def delete_artifact(artifact_id: str, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """先撤销访问，再尽力移除私有文件正文。"""
    item = await _owned_artifact(db, artifact_id, actor.id, check_result_source=False)
    if item.source == ArtifactOrigin.SKILL_RESOURCE:
        raise CustomException(status_code=409, custom_code=10005, detail="Skill 模板是不可变版本资源，不能单独删除")
    knowledge_version = await db.scalar(select(KnowledgeDocumentVersion.id).where(KnowledgeDocumentVersion.artifact_id == artifact_id).limit(1))
    if knowledge_version is not None:
        raise CustomException(status_code=409, custom_code=10005, detail="知识库原始文件须通过知识文档删除接口管理")
    item.state = ArtifactState.DELETED
    item.is_deleted = 1
    await db.commit()
    try:
        await delete_blob(artifact_root(), item.storage_key)
    except (OSError, BotoCoreError, ClientError) as exc:
        logger.warning("已撤销文件 {} 的访问，但文件清理失败：{}", artifact_id, type(exc).__name__)
    return api_response(
        data={
            "id": artifact_id,
        },
    )


@router.get("/{artifact_id}/result-page", summary="分段读取私有工具结果快照")
async def read_tool_result_page(
    artifact_id: str,
    offset: int = Query(default=0, ge=0, description="已保存 JSON 的 Unicode 字符偏移", examples=[0]),
    expected_sha256: str = Query(min_length=64, max_length=64, description="结果引用中的固定 SHA-256", examples=["a" * 64]),
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
):
    """每页重验所有者、保留期限及摘要，不访问远端也不公开存储键。"""
    await _owned_artifact(db, artifact_id, actor.id)
    try:
        page = await read_result_page(db, artifact_id, actor.id, offset=offset, expected_sha256=expected_sha256)
    except ValueError:
        raise CustomException(status_code=409, custom_code=10003, detail="结果不可读取、摘要不符或偏移无效") from None
    response = api_response(data=page, is_pop=False)
    response.headers["Cache-Control"] = "private, no-store"
    return response
