# @Time    : 2026-12-22 21:00:00
# @Author  : yangyuexiong
# @File    : storage_gc_service.py

import asyncio
from datetime import timedelta
from pathlib import Path
import re
import shutil
import time
from typing import Any

from loguru import logger
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_config
from app.core.enums import ArtifactStorageType, RunState
from app.models.base import shanghai_now
from app.models.runs.agent_run import AgentRun
from app.models.runs.run_artifact import RunArtifact
from app.models.sessions.agent_session import AgentSession
from app.models.sessions.attachment import Attachment
from app.models.sessions.session_message import SessionMessage
from app.models.sessions.session_share import SessionShare
from app.runtime.harness.artifact_toolset import _ARTIFACT_STORAGE_ROOT, resolve_artifact_file_path
from app.runtime.harness.script_executor import _SANDBOX_WORKSPACES_ROOT
from app.services.attachments.document_indexer import cleanup_attachment_sidecars
from app.services.resources.skill_package_service import _SKILL_STORAGE_ROOT, resolve_skill_package_dir

_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_UPLOAD_ROOT = _PROJECT_ROOT / "storage" / "uploads"


def _safe_session_dir_name(session_uid: str | None) -> str | None:
    """按与沙箱工作区一致的规则将 session_uid 规整为安全目录名。"""
    clean = (session_uid or "").strip()
    if not clean:
        return None
    safe_uid = re.sub(r"[^A-Za-z0-9_.-]", "_", clean)[:96]
    if not safe_uid or safe_uid in {".", ".."}:
        return None
    return safe_uid


def _resolve_within_root(root: Path, rel_path: str) -> Path | None:
    """安全解析根目录下的相对路径，阻止路径穿越。"""
    if not rel_path:
        return None
    safe_root = root.resolve()
    target = (safe_root / rel_path).resolve()
    try:
        target.relative_to(safe_root)
    except ValueError:
        return None
    if target == safe_root:
        return None
    return target


def _cleanup_empty_parents(path: Path, stop_root: Path) -> None:
    """自底向上清理空父目录（最多清理到 stop_root 之下）。"""
    safe_root = stop_root.resolve()
    cur = path.parent.resolve()
    while cur != safe_root:
        try:
            cur.relative_to(safe_root)
        except ValueError:
            break
        try:
            if cur.is_dir() and not any(cur.iterdir()):
                cur.rmdir()
                cur = cur.parent.resolve()
                continue
        except Exception:
            break
        break


def _safe_unlink_file(target: Path | None, root: Path) -> bool:
    """在指定根目录下安全删除单个文件（不越界、忽略缺失）。"""
    if target is None:
        return False
    safe_root = root.resolve()
    resolved = target.resolve()
    try:
        resolved.relative_to(safe_root)
    except ValueError:
        return False
    if resolved == safe_root:
        return False
    if not resolved.exists() and not resolved.is_symlink():
        return False
    try:
        resolved.unlink(missing_ok=True)
        _cleanup_empty_parents(resolved, safe_root)
        return True
    except Exception as exc:
        logger.warning(f"删除磁盘文件失败: path={resolved}, err={exc}")
        return False


def _safe_rmtree_dir(target: Path | None, root: Path) -> bool:
    """在指定根目录下安全递归删除目录（绝不删除根目录本身）。"""
    if target is None:
        return False
    safe_root = root.resolve()
    resolved = target.resolve()
    try:
        resolved.relative_to(safe_root)
    except ValueError:
        return False
    if resolved == safe_root or not resolved.is_dir():
        return False
    try:
        shutil.rmtree(resolved, ignore_errors=False)
        return True
    except Exception as exc:
        logger.warning(f"删除磁盘目录失败: path={resolved}, err={exc}")
        return False


def _dir_latest_mtime(directory: Path) -> float:
    """获取目录及其内部文件的最新修改时间戳（用于判断工作区空闲时长）。"""
    try:
        latest = directory.stat().st_mtime
    except OSError:
        return 0.0
    try:
        for child in directory.rglob("*"):
            try:
                mt = child.stat().st_mtime
                if mt > latest:
                    latest = mt
            except OSError:
                continue
    except OSError:
        pass
    return latest


async def _find_inherited_attachment_owners(
    db: AsyncSession,
    *,
    user_id: int,
    deleting_session_uid: str,
    candidate_att_uids: set[str],
) -> dict[str, str]:
    """查找仍被同用户其他未删除分叉会话引用的附件，返回 {attachment_uid: target_session_uid}。"""
    if not candidate_att_uids:
        return {}
    other_sessions = (
        await db.execute(
            select(AgentSession.session_uid, AgentSession.metadata_json).where(
                AgentSession.user_id == user_id,
                AgentSession.session_uid != deleting_session_uid,
                AgentSession.is_deleted == 0,
            )
        )
    ).all()
    if not other_sessions:
        return {}

    inherited: dict[str, str] = {}
    other_session_uids: list[str] = []
    for sess_uid, meta in other_sessions:
        other_session_uids.append(str(sess_uid))
        if isinstance(meta, dict):
            for uid in meta.get("forked_attachment_uids") or []:
                clean_uid = str(uid).strip()
                if clean_uid in candidate_att_uids and clean_uid not in inherited:
                    inherited[clean_uid] = str(sess_uid)

    if len(inherited) < len(candidate_att_uids) and other_session_uids:
        msg_rows = (
            await db.execute(
                select(SessionMessage.session_uid, SessionMessage.parts_json).where(
                    SessionMessage.session_uid.in_(other_session_uids),
                    SessionMessage.is_deleted == 0,
                    SessionMessage.parts_json.is_not(None),
                )
            )
        ).all()
        for sess_uid, parts in msg_rows:
            if not isinstance(parts, list):
                continue
            for part in parts:
                if isinstance(part, dict) and part.get("type") == "attachment":
                    clean_uid = str(part.get("attachment_uid") or "").strip()
                    if clean_uid in candidate_att_uids and clean_uid not in inherited:
                        inherited[clean_uid] = str(sess_uid)
    return inherited


async def prepare_session_storage_cleanup(
    db: AsyncSession,
    *,
    user_id: int,
    session_uid: str,
) -> dict[str, Any]:
    """在数据库事务内级联标记会话关联消息、产物、分享与非共享附件删除，并返回待执行的磁盘清理计划。"""
    now = shanghai_now(naive=True)

    # 1. 级联逻辑删除会话消息，并撤销与逻辑删除所有公开分享链接
    await db.execute(
        update(SessionMessage)
        .where(SessionMessage.session_uid == session_uid, SessionMessage.is_deleted == 0)
        .values(is_deleted=1)
    )
    await db.execute(
        update(SessionShare)
        .where(SessionShare.session_uid == session_uid, SessionShare.is_deleted == 0)
        .values(is_revoked=True, revoked_at=now, is_deleted=1)
    )

    # 2. 收集并逻辑删除会话产物，筛选出已无其他活跃引用的 LOCAL_FS 物理文件
    artifacts = (
        await db.execute(
            select(RunArtifact).where(
                RunArtifact.session_uid == session_uid,
                RunArtifact.is_deleted == 0,
            )
        )
    ).scalars().all()
    candidate_artifact_uris: set[str] = set()
    for art in artifacts:
        art.is_deleted = 1
        if art.storage_type == ArtifactStorageType.LOCAL_FS and art.storage_uri:
            candidate_artifact_uris.add(art.storage_uri)

    # 3. 收集会话附件，保护仍被分叉子会话引用的附件（将其 session_uid 迁移给存活子会话）
    attachments = (
        await db.execute(
            select(Attachment).where(
                Attachment.session_uid == session_uid,
                Attachment.is_deleted == 0,
            )
        )
    ).scalars().all()
    candidate_att_uids = {att.attachment_uid for att in attachments}
    inherited_map = await _find_inherited_attachment_owners(
        db,
        user_id=user_id,
        deleting_session_uid=session_uid,
        candidate_att_uids=candidate_att_uids,
    )
    candidate_att_rel_paths: set[str] = set()
    preserved_attachments = 0
    for att in attachments:
        if att.attachment_uid in inherited_map:
            att.session_uid = inherited_map[att.attachment_uid]
            preserved_attachments += 1
        else:
            att.is_deleted = 1
            if att.storage_rel_path:
                candidate_att_rel_paths.add(att.storage_rel_path)

    await db.flush()

    # 4. 二次校验磁盘路径是否仍被其他未删除记录引用
    artifact_uris_to_remove: list[str] = []
    if candidate_artifact_uris:
        still_used_uris = set(
            (
                await db.execute(
                    select(RunArtifact.storage_uri)
                    .where(
                        RunArtifact.storage_uri.in_(list(candidate_artifact_uris)),
                        RunArtifact.is_deleted == 0,
                    )
                    .distinct()
                )
            )
            .scalars()
            .all()
        )
        artifact_uris_to_remove = [u for u in candidate_artifact_uris if u not in still_used_uris]

    att_rel_paths_to_remove: list[str] = []
    if candidate_att_rel_paths:
        still_used_rel_paths = set(
            (
                await db.execute(
                    select(Attachment.storage_rel_path)
                    .where(
                        Attachment.storage_rel_path.in_(list(candidate_att_rel_paths)),
                        Attachment.is_deleted == 0,
                    )
                    .distinct()
                )
            )
            .scalars()
            .all()
        )
        att_rel_paths_to_remove = [p for p in candidate_att_rel_paths if p not in still_used_rel_paths]

    return {
        "session_uid": session_uid,
        "artifact_uris": artifact_uris_to_remove,
        "attachment_rel_paths": att_rel_paths_to_remove,
        "preserved_attachments": preserved_attachments,
        "workspace_dir_name": _safe_session_dir_name(session_uid),
    }


def execute_storage_cleanup_plan(plan: dict[str, Any]) -> dict[str, int]:
    """按事务提交后生成的清理计划安全回收本地磁盘文件与目录（可在线程池中执行）。"""
    artifacts_removed = 0
    attachments_removed = 0
    workspaces_removed = 0

    for uri in plan.get("artifact_uris") or []:
        art_path = resolve_artifact_file_path(uri)
        if _safe_unlink_file(art_path, _ARTIFACT_STORAGE_ROOT):
            artifacts_removed += 1

    for rel_path in plan.get("attachment_rel_paths") or []:
        disk_path = _resolve_within_root(_UPLOAD_ROOT, rel_path)
        if disk_path is not None:
            removed_main = _safe_unlink_file(disk_path, _UPLOAD_ROOT)
            cleanup_attachment_sidecars(disk_path)
            _cleanup_empty_parents(disk_path, _UPLOAD_ROOT)
            if removed_main:
                attachments_removed += 1

    ws_name = plan.get("workspace_dir_name")
    if ws_name:
        ws_dir = _resolve_within_root(_SANDBOX_WORKSPACES_ROOT, str(ws_name))
        if _safe_rmtree_dir(ws_dir, _SANDBOX_WORKSPACES_ROOT):
            workspaces_removed += 1

    return {
        "artifacts_removed": artifacts_removed,
        "attachments_removed": attachments_removed,
        "workspaces_removed": workspaces_removed,
        "preserved_attachments": int(plan.get("preserved_attachments") or 0),
    }


async def cleanup_session_storage(
    db: AsyncSession,
    *,
    user_id: int,
    session_uid: str,
) -> dict[str, int]:
    """执行会话级联清理（提交数据库事务并物理回收关联磁盘资源）。"""
    plan = await prepare_session_storage_cleanup(db, user_id=user_id, session_uid=session_uid)
    await db.commit()
    return await asyncio.to_thread(execute_storage_cleanup_plan, plan)


def cleanup_skill_package_storage(package_uri: str | None, skill_uid: str | None = None) -> bool:
    """在技能被删除时安全移除 storage/skills/{skill_uid} 下的全部落盘包文件。"""
    removed = False
    clean_uid = (skill_uid or "").strip()
    if clean_uid and "/" not in clean_uid and "\\" not in clean_uid and clean_uid not in {".", ".."}:
        uid_dir = _resolve_within_root(_SKILL_STORAGE_ROOT, clean_uid)
        if _safe_rmtree_dir(uid_dir, _SKILL_STORAGE_ROOT):
            removed = True

    if package_uri:
        pkg_dir = resolve_skill_package_dir(package_uri)
        if pkg_dir is not None and _safe_rmtree_dir(pkg_dir, _SKILL_STORAGE_ROOT):
            _cleanup_empty_parents(pkg_dir, _SKILL_STORAGE_ROOT)
            removed = True
    return removed


def _sweep_sandbox_workspaces_sync(
    *,
    protected_dir_names: set[str],
    deleted_dir_names: set[str],
    active_dir_names: set[str],
    ttl_seconds: int,
) -> int:
    """在工作线程中扫描并回收过期或对应会话已删除的持久化沙箱工作区。"""
    if not _SANDBOX_WORKSPACES_ROOT.is_dir():
        return 0
    now_ts = time.time()
    removed = 0
    for entry in list(_SANDBOX_WORKSPACES_ROOT.iterdir()):
        if not entry.is_dir():
            continue
        name = entry.name
        if name in protected_dir_names:
            continue
        is_deleted_sess = name in deleted_dir_names and name not in active_dir_names
        latest_mt = _dir_latest_mtime(entry)
        is_expired = ttl_seconds >= 0 and (now_ts - latest_mt) >= ttl_seconds
        if is_deleted_sess or is_expired:
            if _safe_rmtree_dir(entry, _SANDBOX_WORKSPACES_ROOT):
                removed += 1
    return removed


async def cleanup_expired_storage(
    db: AsyncSession,
    *,
    workspace_ttl_hours: int | None = None,
    orphan_attachment_ttl_hours: int | None = None,
) -> dict[str, int]:
    """巡检回收过期空闲沙箱工作区及超时未发送的孤儿草稿附件（安全跳过活跃运行会话）。"""
    conf = get_config()
    ws_hours = (
        int(workspace_ttl_hours)
        if workspace_ttl_hours is not None
        else max(1, int(conf.SANDBOX_WORKSPACE_TTL_HOURS or 72))
    )
    orphan_hours = (
        int(orphan_attachment_ttl_hours)
        if orphan_attachment_ttl_hours is not None
        else max(1, int(conf.ORPHAN_ATTACHMENT_TTL_HOURS or 24))
    )

    active_run_sessions = set(
        (
            await db.execute(
                select(AgentRun.session_uid)
                .where(AgentRun.state.in_([RunState.QUEUED, RunState.RUNNING, RunState.WAITING_RESUME]))
                .distinct()
            )
        )
        .scalars()
        .all()
    )
    protected_dir_names = {
        safe for uid in active_run_sessions if (safe := _safe_session_dir_name(uid))
    }

    session_states = (await db.execute(select(AgentSession.session_uid, AgentSession.is_deleted))).all()
    active_dir_names: set[str] = set()
    deleted_dir_names: set[str] = set()
    for sess_uid, is_del in session_states:
        safe = _safe_session_dir_name(str(sess_uid))
        if not safe:
            continue
        if int(is_del or 0) == 0:
            active_dir_names.add(safe)
        else:
            deleted_dir_names.add(safe)

    workspaces_removed = await asyncio.to_thread(
        _sweep_sandbox_workspaces_sync,
        protected_dir_names=protected_dir_names,
        deleted_dir_names=deleted_dir_names,
        active_dir_names=active_dir_names,
        ttl_seconds=max(0, ws_hours) * 3600,
    )

    cutoff = shanghai_now(naive=True) - timedelta(hours=max(0, orphan_hours))
    orphan_atts = (
        await db.execute(
            select(Attachment).where(
                Attachment.session_uid.is_(None),
                Attachment.message_uid.is_(None),
                Attachment.is_deleted == 0,
                Attachment.create_time <= cutoff,
            )
        )
    ).scalars().all()

    orphan_rel_paths: set[str] = set()
    for att in orphan_atts:
        att.is_deleted = 1
        if att.storage_rel_path:
            orphan_rel_paths.add(att.storage_rel_path)

    att_paths_to_remove: list[str] = []
    if orphan_atts:
        await db.flush()
        still_used = set(
            (
                await db.execute(
                    select(Attachment.storage_rel_path)
                    .where(
                        Attachment.storage_rel_path.in_(list(orphan_rel_paths)),
                        Attachment.is_deleted == 0,
                    )
                    .distinct()
                )
            )
            .scalars()
            .all()
        )
        att_paths_to_remove = [p for p in orphan_rel_paths if p not in still_used]
        await db.commit()

    orphan_files_removed = 0
    if att_paths_to_remove:
        gc_res = await asyncio.to_thread(
            execute_storage_cleanup_plan,
            {"attachment_rel_paths": att_paths_to_remove},
        )
        orphan_files_removed = gc_res["attachments_removed"]

    return {
        "workspaces_removed": workspaces_removed,
        "orphan_attachments_marked": len(orphan_atts),
        "orphan_files_removed": orphan_files_removed,
    }
