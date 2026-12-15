# @Time    : 2026-12-15 10:10:00
# @Author  : yangyuexiong
# @File    : automation_service.py

"""定时自动化 Agent 任务管理、无人值守执行编排与 Webhook 推送服务。"""

from datetime import datetime
from typing import Any

from loguru import logger
import shortuuid
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_config
from app.core.custom_exception import CustomException
from app.core.enums import RunTriggerType
from app.core.permissions import assert_owner_or_admin, can_manage_resource, is_admin_disabled, is_platform_admin
from app.core.security import decrypt_secret, encrypt_secret
from app.db.session import AsyncSessionLocal
from app.models.admin import Admin
from app.models.agents.agent_profile import AgentProfile
from app.models.automations.scheduled_task import ScheduledTask
from app.models.base import shanghai_now
from app.models.runs.agent_run import AgentRun
from app.models.runs.run_artifact import RunArtifact
from app.models.sessions.agent_session import AgentSession
from app.runtime.engine.pydantic_runner import execute_root_run
from app.runtime.engine.text_sanitizer import sanitize_llm_output_text
from app.runtime.executor.run_executor import run_executor
from app.runtime.harness.web_toolset import validate_public_http_url
from app.schemas.automations.automation import ScheduledTaskCreateIn, ScheduledTaskUpdateIn, WebhookTestIn
from app.schemas.sessions.session import SessionCreateIn
from app.services.agents.agent_service import assert_can_use_agent, assert_can_use_model
from app.services.automations.webhook_notifier import (
    mask_webhook_url,
    send_webhook_notification,
    should_send_notification,
)
from app.services.runs import run_service
from app.services.sessions import session_service
from app.tasks import scheduler as scheduler_module

_active_task_uids: set[str] = set()


def _fmt_dt(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _compute_task_next_run_str(row: ScheduledTask) -> str | None:
    if not row.is_enabled or row.is_deleted:
        return None
    live_next = scheduler_module.get_scheduled_job_next_run(row.task_uid)
    if live_next is not None:
        return _fmt_dt(live_next)
    try:
        estimated = scheduler_module.compute_next_run_time(
            row.trigger_type,
            cron_expression=row.cron_expression,
            interval_minutes=row.interval_minutes,
            run_at=row.run_at,
            timezone_name=row.timezone or "Asia/Shanghai",
        )
        return _fmt_dt(estimated)
    except Exception:
        return None


def _serialize_task(
    row: ScheduledTask,
    *,
    actor: Admin | None,
    agent_map: dict[str, AgentProfile] | None = None,
) -> dict[str, Any]:
    raw_url = decrypt_secret(row.webhook_url_encrypted) if row.webhook_url_encrypted else ""
    ag = (agent_map or {}).get(row.agent_uid)
    return {
        "task_uid": row.task_uid,
        "owner_id": row.owner_id,
        "name": row.name,
        "description": row.description or "",
        "agent_uid": row.agent_uid,
        "agent_name": ag.name if ag else row.agent_uid,
        "model_uid": row.model_uid,
        "prompt": row.prompt,
        "thinking_mode": row.thinking_mode or "auto",
        "enable_web_search": bool(row.enable_web_search),
        "extra_subagent_uids": list(row.extra_subagent_uids_json or []),
        "trigger_type": row.trigger_type,
        "cron_expression": row.cron_expression,
        "interval_minutes": row.interval_minutes,
        "run_at": _fmt_dt(row.run_at),
        "timezone": row.timezone or "Asia/Shanghai",
        "session_mode": row.session_mode or "new_session",
        "fixed_session_uid": row.fixed_session_uid,
        "webhook_type": row.webhook_type or "none",
        "webhook_url_masked": mask_webhook_url(raw_url) if raw_url else None,
        "has_webhook_url": bool(raw_url),
        "has_webhook_secret": bool(row.webhook_secret_encrypted),
        "notify_policy": row.notify_policy or "always",
        "notify_keywords": list(row.notify_keywords_json or []),
        "is_enabled": bool(row.is_enabled),
        "is_running_now": row.task_uid in _active_task_uids,
        "next_run_at": _compute_task_next_run_str(row),
        "run_count": int(row.run_count or 0),
        "last_run_uid": row.last_run_uid,
        "last_session_uid": row.last_session_uid,
        "last_run_state": row.last_run_state,
        "last_run_at": _fmt_dt(row.last_run_at),
        "last_run_summary": sanitize_llm_output_text(row.last_run_summary) if row.last_run_summary else None,
        "last_notify_status": row.last_notify_status,
        "last_notify_error": row.last_notify_error,
        "can_manage": can_manage_resource(actor, row.owner_id),
        "update_time": _fmt_dt(row.update_time),
    }


def get_automation_scheduler_status() -> dict[str, Any]:
    """返回调度器运行状态与已挂载任务计数。"""
    conf = get_config()
    return {
        "scheduler_enabled": bool(conf.SCHEDULER_ENABLED),
        "scheduler_running": scheduler_module.is_scheduler_running(),
        "active_jobs_count": scheduler_module.count_scheduled_jobs(),
        "timezone": "Asia/Shanghai",
    }


async def _validate_agent_and_model(
    db: AsyncSession,
    *,
    agent_uid: str,
    model_uid: str | None,
    actor: Admin,
) -> AgentProfile:
    ag = (
        await db.execute(
            select(AgentProfile).where(
                AgentProfile.agent_uid == agent_uid,
                AgentProfile.is_deleted == 0,
            )
        )
    ).scalars().first()
    if not ag:
        raise CustomException(status_code=404, detail="目标 Agent 不存在", custom_code=10002)
    assert_can_use_agent(ag, actor)
    if model_uid:
        await assert_can_use_model(db, model_uid, actor)
    return ag


async def _validate_trigger_fields(
    *,
    trigger_type: str,
    cron_expression: str | None,
    interval_minutes: int | None,
    run_at: datetime | str | None,
    timezone_name: str,
) -> datetime | None:
    parsed_run_at: datetime | None = None
    if isinstance(run_at, str) and run_at.strip():
        try:
            parsed_run_at = datetime.strptime(run_at.strip(), "%Y-%m-%d %H:%M:%S")
        except ValueError as exc:
            raise CustomException(status_code=400, detail="run_at 格式必须为 YYYY-MM-DD HH:MM:SS", custom_code=10001) from exc
    elif isinstance(run_at, datetime):
        parsed_run_at = run_at
    try:
        scheduler_module.build_scheduled_trigger(
            trigger_type,
            cron_expression=cron_expression,
            interval_minutes=interval_minutes,
            run_at=parsed_run_at,
            timezone_name=timezone_name,
        )
    except ValueError as exc:
        raise CustomException(status_code=400, detail=str(exc), custom_code=10001) from exc
    return parsed_run_at


async def list_scheduled_tasks(
    db: AsyncSession,
    *,
    actor: Admin,
    q: str | None = None,
) -> dict[str, Any]:
    """查询当前用户可见的定时自动化 Agent 任务列表。"""
    stmt = select(ScheduledTask).where(ScheduledTask.is_deleted == 0)
    if not is_platform_admin(actor):
        stmt = stmt.where(ScheduledTask.owner_id == actor.id)
    keyword = (q or "").strip()
    if keyword:
        pat = f"%{keyword}%"
        stmt = stmt.where(
            or_(
                ScheduledTask.name.ilike(pat),
                ScheduledTask.description.ilike(pat),
                ScheduledTask.prompt.ilike(pat),
            )
        )
    stmt = stmt.order_by(ScheduledTask.is_enabled.desc(), ScheduledTask.id.desc())
    rows = (await db.execute(stmt)).scalars().all()

    agent_uids = {r.agent_uid for r in rows}
    agent_map: dict[str, AgentProfile] = {}
    if agent_uids:
        ag_rows = (
            await db.execute(select(AgentProfile).where(AgentProfile.agent_uid.in_(agent_uids)))
        ).scalars().all()
        agent_map = {a.agent_uid: a for a in ag_rows}

    items = [_serialize_task(r, actor=actor, agent_map=agent_map) for r in rows]
    return {"items": items, "total": len(items)}


async def create_scheduled_task(
    db: AsyncSession,
    payload: ScheduledTaskCreateIn,
    actor: Admin,
) -> dict[str, Any]:
    """创建新的定时自动化 Agent 任务并注册到运行中调度器。"""
    ag = await _validate_agent_and_model(db, agent_uid=payload.agent_uid, model_uid=payload.model_uid, actor=actor)
    parsed_run_at = await _validate_trigger_fields(
        trigger_type=payload.trigger_type,
        cron_expression=payload.cron_expression,
        interval_minutes=payload.interval_minutes,
        run_at=payload.run_at,
        timezone_name=payload.timezone,
    )

    clean_webhook_url = (payload.webhook_url or "").strip()
    if payload.webhook_type != "none" and clean_webhook_url:
        ok, err = await validate_public_http_url(clean_webhook_url)
        if not ok:
            raise CustomException(status_code=400, detail=f"Webhook URL 校验未通过：{err}", custom_code=10001)

    row = ScheduledTask(
        task_uid=f"auto_{shortuuid.uuid()[:14]}",
        owner_id=int(actor.id),
        name=payload.name,
        description=(payload.description or "").strip(),
        agent_uid=payload.agent_uid,
        model_uid=(payload.model_uid or "").strip() or None,
        prompt=payload.prompt,
        thinking_mode=payload.thinking_mode,
        enable_web_search=bool(payload.enable_web_search),
        extra_subagent_uids_json=list(payload.extra_subagent_uids),
        trigger_type=payload.trigger_type,
        cron_expression=(payload.cron_expression or "").strip() if payload.trigger_type == "cron" else None,
        interval_minutes=payload.interval_minutes if payload.trigger_type == "interval" else None,
        run_at=parsed_run_at if payload.trigger_type == "date" else None,
        timezone=(payload.timezone or "Asia/Shanghai").strip() or "Asia/Shanghai",
        session_mode=payload.session_mode,
        webhook_type=payload.webhook_type,
        webhook_url_encrypted=encrypt_secret(clean_webhook_url) if clean_webhook_url else None,
        webhook_secret_encrypted=encrypt_secret(payload.webhook_secret.strip()) if (payload.webhook_secret or "").strip() else None,
        notify_policy=payload.notify_policy,
        notify_keywords_json=list(payload.notify_keywords),
        is_enabled=bool(payload.is_enabled),
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)

    try:
        scheduler_module.sync_scheduled_task_job(row)
    except Exception as exc:
        logger.warning(f"同步定时任务到调度器失败: task_uid={row.task_uid}, err={exc}")

    return _serialize_task(row, actor=actor, agent_map={ag.agent_uid: ag})


async def update_scheduled_task(
    db: AsyncSession,
    task_uid: str,
    payload: ScheduledTaskUpdateIn,
    actor: Admin,
) -> dict[str, Any]:
    """更新定时自动化 Agent 任务配置并热同步调度器。"""
    row = (
        await db.execute(select(ScheduledTask).where(ScheduledTask.task_uid == task_uid, ScheduledTask.is_deleted == 0))
    ).scalars().first()
    if not row:
        raise CustomException(status_code=404, detail="定时任务不存在", custom_code=10002)
    assert_owner_or_admin(actor, row.owner_id, resource_name="定时任务")

    fields = payload.model_fields_set
    target_agent_uid = payload.agent_uid if ("agent_uid" in fields and payload.agent_uid) else row.agent_uid
    target_model_uid = payload.model_uid if "model_uid" in fields else row.model_uid
    ag = await _validate_agent_and_model(db, agent_uid=target_agent_uid, model_uid=target_model_uid, actor=actor)

    target_trigger_type = payload.trigger_type if ("trigger_type" in fields and payload.trigger_type) else row.trigger_type
    target_cron = payload.cron_expression if "cron_expression" in fields else row.cron_expression
    target_interval = payload.interval_minutes if "interval_minutes" in fields else row.interval_minutes
    target_run_at_raw: datetime | str | None = payload.run_at if "run_at" in fields else row.run_at
    target_tz = (payload.timezone if ("timezone" in fields and payload.timezone) else row.timezone) or "Asia/Shanghai"
    parsed_run_at = await _validate_trigger_fields(
        trigger_type=target_trigger_type,
        cron_expression=target_cron,
        interval_minutes=target_interval,
        run_at=target_run_at_raw,
        timezone_name=target_tz,
    )

    target_webhook_type = payload.webhook_type if ("webhook_type" in fields and payload.webhook_type) else row.webhook_type
    if "webhook_url" in fields and payload.webhook_url is not None:
        clean_url = payload.webhook_url.strip()
        if clean_url:
            ok, err = await validate_public_http_url(clean_url)
            if not ok:
                raise CustomException(status_code=400, detail=f"Webhook URL 校验未通过：{err}", custom_code=10001)
            row.webhook_url_encrypted = encrypt_secret(clean_url)
        else:
            row.webhook_url_encrypted = None

    if target_webhook_type != "none" and not row.webhook_url_encrypted:
        raise CustomException(status_code=400, detail="启用群机器人推送时必须提供有效的 webhook_url", custom_code=10001)

    if payload.clear_webhook_secret:
        row.webhook_secret_encrypted = None
    elif "webhook_secret" in fields and payload.webhook_secret is not None and payload.webhook_secret.strip():
        row.webhook_secret_encrypted = encrypt_secret(payload.webhook_secret.strip())

    row.agent_uid = target_agent_uid
    row.model_uid = (target_model_uid or "").strip() or None
    row.trigger_type = target_trigger_type
    row.cron_expression = (target_cron or "").strip() if target_trigger_type == "cron" else None
    row.interval_minutes = target_interval if target_trigger_type == "interval" else None
    row.run_at = parsed_run_at if target_trigger_type == "date" else None
    row.timezone = target_tz
    row.webhook_type = target_webhook_type

    if "name" in fields and payload.name is not None:
        row.name = payload.name
    if "description" in fields and payload.description is not None:
        row.description = payload.description.strip()
    if "prompt" in fields and payload.prompt is not None:
        row.prompt = payload.prompt
    if "thinking_mode" in fields and payload.thinking_mode is not None:
        row.thinking_mode = payload.thinking_mode
    if "enable_web_search" in fields and payload.enable_web_search is not None:
        row.enable_web_search = bool(payload.enable_web_search)
    if "extra_subagent_uids" in fields and payload.extra_subagent_uids is not None:
        row.extra_subagent_uids_json = list(payload.extra_subagent_uids)
    if "session_mode" in fields and payload.session_mode is not None:
        row.session_mode = payload.session_mode
    if "notify_policy" in fields and payload.notify_policy is not None:
        row.notify_policy = payload.notify_policy
    if "notify_keywords" in fields and payload.notify_keywords is not None:
        row.notify_keywords_json = list(payload.notify_keywords)
    if "is_enabled" in fields and payload.is_enabled is not None:
        row.is_enabled = bool(payload.is_enabled)

    await db.commit()
    await db.refresh(row)

    try:
        scheduler_module.sync_scheduled_task_job(row)
    except Exception as exc:
        logger.warning(f"热同步定时任务失败: task_uid={row.task_uid}, err={exc}")

    return _serialize_task(row, actor=actor, agent_map={ag.agent_uid: ag})


async def delete_scheduled_task(db: AsyncSession, task_uid: str, actor: Admin) -> None:
    """逻辑删除定时自动化任务并从调度器注销。"""
    row = (
        await db.execute(select(ScheduledTask).where(ScheduledTask.task_uid == task_uid, ScheduledTask.is_deleted == 0))
    ).scalars().first()
    if not row:
        raise CustomException(status_code=404, detail="定时任务不存在", custom_code=10002)
    assert_owner_or_admin(actor, row.owner_id, resource_name="定时任务")

    row.is_deleted = 1
    row.is_enabled = False
    await db.commit()
    scheduler_module.remove_scheduled_task_job(task_uid)


async def _prepare_task_run(task_uid: str) -> tuple[str, str, str, str]:
    """在独立数据库会话中校验归属、准备目标会话并创建定时 AgentRun，返回 (run_uid, session_uid, task_name, agent_name)。"""
    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(select(ScheduledTask).where(ScheduledTask.task_uid == task_uid, ScheduledTask.is_deleted == 0))
        ).scalars().first()
        if not row:
            raise CustomException(status_code=404, detail="定时任务不存在", custom_code=10002)

        owner = (await db.execute(select(Admin).where(Admin.id == row.owner_id, Admin.is_deleted == 0))).scalars().first()
        if not owner or is_admin_disabled(owner):
            raise CustomException(status_code=403, detail="任务归属用户不存在或已被禁用", custom_code=403)

        session_uid: str | None = None
        if row.session_mode == "fixed_session" and row.fixed_session_uid:
            existing_sess = (
                await db.execute(
                    select(AgentSession).where(
                        AgentSession.session_uid == row.fixed_session_uid,
                        AgentSession.user_id == owner.id,
                        AgentSession.is_deleted == 0,
                    )
                )
            ).scalars().first()
            if existing_sess:
                session_uid = existing_sess.session_uid

        if not session_uid:
            now_tag = shanghai_now(naive=True).strftime("%m-%d %H:%M")
            title = f"[定时] {row.name}" if row.session_mode == "fixed_session" else f"[定时] {row.name} · {now_tag}"
            created_sess = await session_service.create_session(
                db,
                int(owner.id),
                SessionCreateIn(default_agent_uid=row.agent_uid, title=title[:64]),
                actor=owner,
            )
            session_uid = created_sess["session_uid"]
            if row.session_mode == "fixed_session":
                row.fixed_session_uid = session_uid

        run_row, _ = await run_service.submit_or_resume_run(
            db,
            user_id=int(owner.id),
            session_uid=session_uid,
            user_message=row.prompt,
            agent_uid=row.agent_uid,
            model_uid=row.model_uid,
            thinking_mode=row.thinking_mode or "auto",
            trigger_type=RunTriggerType.SCHEDULED.value,
            extra_subagent_uids=list(row.extra_subagent_uids_json or []),
            enable_web_search=bool(row.enable_web_search),
            scheduled_task_uid=row.task_uid,
            auto_submit=False,
            actor=owner,
        )

        row.run_count = int(row.run_count or 0) + 1
        row.last_run_uid = run_row.run_uid
        row.last_session_uid = session_uid
        row.last_run_state = "running"
        row.last_run_at = shanghai_now(naive=True)
        await db.commit()
        return run_row.run_uid, session_uid, row.name, run_row.agent_name


async def _execute_and_finalize_scheduled_run(
    task_uid: str,
    run_uid: str,
    session_uid: str,
    task_name: str,
    agent_name: str,
) -> dict[str, Any]:
    """执行根 Run、回写定时任务最新状态并根据策略触发群机器人 Webhook 推送。"""
    try:
        await execute_root_run(root_run_uid=run_uid)
    except Exception as exc:
        logger.exception(f"定时任务执行异常: task_uid={task_uid}, run_uid={run_uid}, err={exc}")
    finally:
        _active_task_uids.discard(task_uid)

    async with AsyncSessionLocal() as db:
        row = (
            await db.execute(select(ScheduledTask).where(ScheduledTask.task_uid == task_uid, ScheduledTask.is_deleted == 0))
        ).scalars().first()
        run_obj = (await db.execute(select(AgentRun).where(AgentRun.run_uid == run_uid))).scalars().first()
        art_rows = (
            await db.execute(
                select(RunArtifact)
                .where(RunArtifact.root_run_uid == run_uid, RunArtifact.is_deleted == 0)
                .order_by(RunArtifact.id.asc())
            )
        ).scalars().all()
        if not row:
            return {"task_uid": task_uid, "run_uid": run_uid, "state": run_obj.state if run_obj else "failed"}

        final_state = run_obj.state if run_obj else "failed"
        raw_summary = (
            (run_obj.output_summary or run_obj.error_message or "")
            if run_obj
            else "定时任务执行记录缺失"
        )
        clean_summary = sanitize_llm_output_text(raw_summary).strip()[:4000]
        duration_ms = (run_obj.usage_json or {}).get("duration_ms") if run_obj else None
        artifacts = [{"artifact_uid": a.artifact_uid, "name": a.name, "kind": a.kind} for a in art_rows]

        row.last_run_state = final_state
        row.last_run_summary = clean_summary or None

        webhook_type = (row.webhook_type or "none").strip().lower()
        webhook_url = decrypt_secret(row.webhook_url_encrypted) if row.webhook_url_encrypted else ""
        webhook_secret = decrypt_secret(row.webhook_secret_encrypted) if row.webhook_secret_encrypted else ""

        if webhook_type == "none" or not webhook_url:
            row.last_notify_status = "none"
            row.last_notify_error = None
        else:
            should_send, _reason = should_send_notification(
                row.notify_policy or "always",
                run_state=final_state,
                summary=clean_summary,
                keywords=list(row.notify_keywords_json or []),
            )
            if not should_send:
                row.last_notify_status = "skipped"
                row.last_notify_error = None
            else:
                res = await send_webhook_notification(
                    webhook_type=webhook_type,
                    webhook_url=webhook_url,
                    task_uid=row.task_uid,
                    task_name=task_name,
                    agent_name=agent_name,
                    run_uid=run_uid,
                    session_uid=session_uid,
                    run_state=final_state,
                    summary=clean_summary,
                    duration_ms=duration_ms,
                    artifacts=artifacts,
                    triggered_at=_fmt_dt(row.last_run_at),
                    secret=webhook_secret or None,
                )
                row.last_notify_status = "sent" if res["ok"] else "failed"
                row.last_notify_error = (res.get("error") or "")[:500] or None

        await db.commit()
        return {
            "task_uid": row.task_uid,
            "run_uid": run_uid,
            "session_uid": session_uid,
            "state": final_state,
            "summary": clean_summary,
            "notify_status": row.last_notify_status,
            "notify_error": row.last_notify_error,
        }


async def execute_scheduled_task_job(task_uid: str) -> None:
    """APScheduler 定时到点回调入口（带单任务防重入并发保护）。"""
    if task_uid in _active_task_uids:
        logger.warning(f"定时任务上一次执行尚未结束，本次触发已跳过: task_uid={task_uid}")
        return
    _active_task_uids.add(task_uid)
    try:
        run_uid, session_uid, task_name, agent_name = await _prepare_task_run(task_uid)
    except Exception as exc:
        _active_task_uids.discard(task_uid)
        logger.warning(f"定时任务触发准备失败: task_uid={task_uid}, err={exc}")
        async with AsyncSessionLocal() as db:
            row = (
                await db.execute(select(ScheduledTask).where(ScheduledTask.task_uid == task_uid, ScheduledTask.is_deleted == 0))
            ).scalars().first()
            if row:
                row.last_run_state = "failed"
                row.last_run_at = shanghai_now(naive=True)
                row.last_run_summary = str(exc)[:1000]
                await db.commit()
        return
    await _execute_and_finalize_scheduled_run(task_uid, run_uid, session_uid, task_name, agent_name)


async def trigger_scheduled_task(
    db: AsyncSession,
    task_uid: str,
    actor: Admin,
    *,
    wait: bool = False,
) -> dict[str, Any]:
    """手动立即执行一次定时自动化任务（支持后台异步执行或同步等待结果）。"""
    row = (
        await db.execute(select(ScheduledTask).where(ScheduledTask.task_uid == task_uid, ScheduledTask.is_deleted == 0))
    ).scalars().first()
    if not row:
        raise CustomException(status_code=404, detail="定时任务不存在", custom_code=10002)
    assert_owner_or_admin(actor, row.owner_id, resource_name="定时任务")

    if task_uid in _active_task_uids:
        raise CustomException(status_code=409, detail="该定时任务正在运行中，请等待本次执行完成", custom_code=409)

    _active_task_uids.add(task_uid)
    try:
        run_uid, session_uid, task_name, agent_name = await _prepare_task_run(task_uid)
    except Exception:
        _active_task_uids.discard(task_uid)
        raise

    if wait:
        return await _execute_and_finalize_scheduled_run(task_uid, run_uid, session_uid, task_name, agent_name)

    run_executor.submit(
        run_uid,
        lambda: _execute_and_finalize_scheduled_run(task_uid, run_uid, session_uid, task_name, agent_name),
    )
    return {
        "task_uid": task_uid,
        "run_uid": run_uid,
        "session_uid": session_uid,
        "state": "running",
    }


async def test_scheduled_task_webhook(
    db: AsyncSession,
    task_uid: str,
    payload: WebhookTestIn,
    actor: Admin,
) -> dict[str, Any]:
    """向任务已配置或临时传入的群机器人 Webhook 发送测试消息。"""
    row = (
        await db.execute(select(ScheduledTask).where(ScheduledTask.task_uid == task_uid, ScheduledTask.is_deleted == 0))
    ).scalars().first()
    if not row:
        raise CustomException(status_code=404, detail="定时任务不存在", custom_code=10002)
    assert_owner_or_admin(actor, row.owner_id, resource_name="定时任务")

    wtype = (payload.webhook_type or row.webhook_type or "none").strip().lower()
    wurl = (payload.webhook_url or "").strip() or (decrypt_secret(row.webhook_url_encrypted) if row.webhook_url_encrypted else "")
    wsecret = (payload.webhook_secret or "").strip() or (
        decrypt_secret(row.webhook_secret_encrypted) if row.webhook_secret_encrypted else ""
    )
    if wtype == "none" or not wurl:
        raise CustomException(status_code=400, detail="请先配置推送通道类型与 Webhook URL", custom_code=10001)

    ag = (await db.execute(select(AgentProfile).where(AgentProfile.agent_uid == row.agent_uid))).scalars().first()
    return await send_webhook_notification(
        webhook_type=wtype,
        webhook_url=wurl,
        task_uid=row.task_uid,
        task_name=row.name,
        agent_name=ag.name if ag else row.agent_uid,
        run_uid=row.last_run_uid,
        session_uid=row.last_session_uid,
        run_state="completed",
        summary="这是一条来自 Y-Point 定时自动化任务的连通性测试推送。群机器人配置验证通过！",
        duration_ms=120,
        triggered_at=_fmt_dt(shanghai_now(naive=True)),
        secret=wsecret or None,
        is_test=True,
    )


async def list_scheduled_task_runs(
    db: AsyncSession,
    task_uid: str,
    actor: Admin,
    *,
    limit: int = 20,
) -> dict[str, Any]:
    """查询指定定时自动化任务的最近执行历史记录。"""
    row = (
        await db.execute(select(ScheduledTask).where(ScheduledTask.task_uid == task_uid, ScheduledTask.is_deleted == 0))
    ).scalars().first()
    if not row:
        raise CustomException(status_code=404, detail="定时任务不存在", custom_code=10002)
    assert_owner_or_admin(actor, row.owner_id, resource_name="定时任务")

    safe_limit = max(1, min(int(limit or 20), 100))
    rows = (
        await db.execute(
            select(AgentRun)
            .where(
                AgentRun.trigger_type == RunTriggerType.SCHEDULED,
                AgentRun.is_deleted == 0,
            )
            .order_by(AgentRun.id.desc())
            .limit(300)
        )
    ).scalars().all()

    matched = [
        r
        for r in rows
        if (r.input_payload_json or {}).get("scheduled_task_uid") == task_uid or r.run_uid == row.last_run_uid
    ][:safe_limit]

    items = [run_service._serialize_run(r) for r in matched]
    return {"items": items, "total": len(items)}
