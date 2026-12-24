# @Time    : 2026-12-15 10:25:00
# @Author  : yangyuexiong
# @File    : automation_toolset.py

"""对话语义创建与管理定时自动化 Agent 任务的内置工具集（仅挂载于根交互对话，严禁在无人值守定时运行中递归挂载）。"""

from datetime import timedelta
from typing import Any

from pydantic import ValidationError
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.enums import AgentVisibility
from app.core.permissions import is_admin_disabled, is_platform_admin
from app.db.session import AsyncSessionLocal
from app.models.admin import Admin
from app.models.agents.agent_profile import AgentProfile
from app.models.automations.scheduled_task import ScheduledTask
from app.models.base import shanghai_now
from app.models.llm.model_config import ModelConfig
from app.models.teams.agent_team import AgentTeam
from app.schemas.automations.automation import ScheduledTaskCreateIn, ScheduledTaskUpdateIn
from app.services.agents.agent_service import assert_can_use_agent, assert_can_use_model
from app.services.automations.webhook_notifier import mask_webhook_url


def _get_automation_service():
    from app.services.automations import automation_service

    return automation_service

AUTOMATION_TOOL_NAMES = frozenset(
    {
        "create_scheduled_task",
        "list_scheduled_tasks",
        "update_scheduled_task",
        "delete_scheduled_task",
        "trigger_scheduled_task",
    }
)


def _format_schedule_text(task: dict[str, Any]) -> str:
    """将定时任务的触发规则格式化为简明中文描述。"""
    t_type = str(task.get("trigger_type") or "cron")
    if t_type == "cron":
        return f"Cron · {task.get('cron_expression') or '-'}"
    if t_type == "interval":
        return f"每 {task.get('interval_minutes') or '-'} 分钟"
    return f"单次 · {task.get('run_at') or '-'}"


def _compact_task_card(task: dict[str, Any]) -> dict[str, Any]:
    """提取适合聊天内联卡片与 RunToolInvocation.result_preview 持久化的紧凑任务摘要。"""
    return {
        "task_uid": task.get("task_uid"),
        "name": task.get("name"),
        "agent_name": task.get("agent_name"),
        "team_uid": task.get("team_uid"),
        "team_name": task.get("team_name"),
        "model_uid": task.get("model_uid"),
        "apply_model_to_subagents": bool(task.get("apply_model_to_subagents", True)),
        "trigger_type": task.get("trigger_type"),
        "schedule_text": _format_schedule_text(task),
        "cron_expression": task.get("cron_expression"),
        "interval_minutes": task.get("interval_minutes"),
        "run_at": task.get("run_at"),
        "next_run_at": task.get("next_run_at"),
        "is_enabled": bool(task.get("is_enabled")),
        "session_mode": task.get("session_mode"),
        "enable_web_search": bool(task.get("enable_web_search")),
        "webhook_type": task.get("webhook_type") or "none",
        "webhook_url_masked": task.get("webhook_url_masked"),
        "notify_policy": task.get("notify_policy") or "always",
        "auto_share_on_notify": bool(task.get("auto_share_on_notify")),
        "run_count": int(task.get("run_count") or 0),
        "last_run_state": task.get("last_run_state"),
        "last_run_at": task.get("last_run_at"),
    }


def sanitize_automation_tool_args(tool_name: str, parsed_args: dict[str, Any]) -> dict[str, Any]:
    """脱敏定时任务工具调用的入参快照，避免在工具审计表中明文落盘群机器人 URL 或签名密钥。"""
    if tool_name not in AUTOMATION_TOOL_NAMES or not isinstance(parsed_args, dict):
        return parsed_args
    cleaned = dict(parsed_args)
    raw_secret = cleaned.get("webhook_secret")
    if isinstance(raw_secret, str) and raw_secret.strip():
        cleaned["webhook_secret"] = "***"
    raw_url = cleaned.get("webhook_url")
    if isinstance(raw_url, str) and raw_url.strip():
        cleaned["webhook_url"] = mask_webhook_url(raw_url.strip())
    return cleaned


def _format_error(exc: Exception) -> str:
    if isinstance(exc, CustomException):
        return str(exc.detail or "操作失败")
    if isinstance(exc, ValidationError):
        msgs = []
        for err in exc.errors()[:3]:
            loc = ".".join(str(x) for x in err.get("loc") or [])
            msg = str(err.get("msg") or "")
            msgs.append(f"{loc}: {msg}" if loc else msg)
        return "参数校验失败：" + "；".join(msgs)
    return str(exc) or type(exc).__name__


async def _load_actor_or_error(db: AsyncSession, owner_id: int | None) -> Admin:
    if owner_id is None:
        raise CustomException(status_code=403, detail="当前上下文缺少登录用户身份，无法操作定时任务", custom_code=403)
    actor = (await db.execute(select(Admin).where(Admin.id == int(owner_id), Admin.is_deleted == 0))).scalars().first()
    if not actor or is_admin_disabled(actor):
        raise CustomException(status_code=403, detail="当前用户不存在或已被禁用", custom_code=403)
    return actor


async def _resolve_task_for_actor(db: AsyncSession, actor: Admin, task_ref: str) -> ScheduledTask:
    clean_ref = (task_ref or "").strip()
    if not clean_ref:
        raise CustomException(status_code=400, detail="请提供定时任务 UID 或名称", custom_code=10001)

    stmt = select(ScheduledTask).where(ScheduledTask.is_deleted == 0)
    if not is_platform_admin(actor):
        stmt = stmt.where(ScheduledTask.owner_id == actor.id)
    rows = (await db.execute(stmt.order_by(ScheduledTask.id.desc()))).scalars().all()

    for row in rows:
        if row.task_uid == clean_ref:
            return row

    lowered = clean_ref.lower()
    exact_name_matches = [r for r in rows if (r.name or "").strip().lower() == lowered]
    if len(exact_name_matches) == 1:
        return exact_name_matches[0]
    if len(exact_name_matches) > 1:
        hints = "、".join(f"{r.name}({r.task_uid})" for r in exact_name_matches[:5])
        raise CustomException(status_code=400, detail=f"存在多个同名定时任务（{hints}），请传入精确 task_uid", custom_code=10001)

    sub_matches = [r for r in rows if lowered in (r.name or "").lower()]
    if len(sub_matches) == 1:
        return sub_matches[0]
    if len(sub_matches) > 1:
        hints = "、".join(f"{r.name}({r.task_uid})" for r in sub_matches[:5])
        raise CustomException(status_code=400, detail=f"匹配到多个定时任务（{hints}），请传入精确 task_uid", custom_code=10001)

    raise CustomException(
        status_code=404,
        detail=f"未找到定时任务「{clean_ref}」，请先调用 list_scheduled_tasks 查看已有任务列表",
        custom_code=10002,
    )


async def _resolve_agent_uid(
    db: AsyncSession,
    actor: Admin,
    agent_ref: str | None,
    default_agent_uid: str,
) -> str:
    clean_ref = (agent_ref or "").strip()
    if not clean_ref:
        return default_agent_uid
    row = (
        await db.execute(
            select(AgentProfile).where(
                AgentProfile.is_deleted == 0,
                AgentProfile.is_enabled.is_(True),
                or_(
                    AgentProfile.agent_uid == clean_ref,
                    AgentProfile.code == clean_ref,
                    AgentProfile.name == clean_ref,
                ),
            )
        )
    ).scalars().first()
    if not row:
        raise CustomException(status_code=404, detail=f"未找到可用的目标 Agent「{clean_ref}」", custom_code=10002)
    assert_can_use_agent(row, actor)
    return row.agent_uid


async def _resolve_subagent_uids(
    db: AsyncSession,
    actor: Admin,
    refs: list[str] | None,
    *,
    exclude_uid: str,
    fallback_pinned_uids: list[str] | None = None,
) -> list[str]:
    if refs is None:
        return [uid for uid in (fallback_pinned_uids or []) if uid and uid != exclude_uid]
    resolved: list[str] = []
    seen: set[str] = {exclude_uid}
    for raw in refs:
        clean_ref = str(raw or "").strip().lstrip("@")
        if not clean_ref:
            continue
        row = (
            await db.execute(
                select(AgentProfile).where(
                    AgentProfile.is_deleted == 0,
                    AgentProfile.is_enabled.is_(True),
                    or_(
                        AgentProfile.agent_uid == clean_ref,
                        AgentProfile.code == clean_ref,
                        AgentProfile.name == clean_ref,
                    ),
                )
            )
        ).scalars().first()
        if not row:
            raise CustomException(status_code=404, detail=f"未找到可用的协同子 Agent「{clean_ref}」", custom_code=10002)
        assert_can_use_agent(row, actor)
        if row.agent_uid not in seen:
            seen.add(row.agent_uid)
            resolved.append(row.agent_uid)
    return resolved


def _compute_run_at_from_delay(delay_minutes: int) -> str:
    minutes = int(delay_minutes)
    if minutes < 1 or minutes > 43200:
        raise CustomException(status_code=400, detail="delay_minutes 必须在 1 到 43200 分钟（30 天）之间", custom_code=10001)
    target = shanghai_now(naive=True) + timedelta(minutes=minutes)
    return target.strftime("%Y-%m-%d %H:%M:%S")


async def _resolve_team_uid(
    db: AsyncSession,
    actor: Admin,
    team_ref: str | None,
    default_team_uid: str | None = None,
) -> tuple[str | None, str | None]:
    clean_ref = (team_ref or "").strip()
    if not clean_ref:
        if not default_team_uid:
            return None, None
        clean_ref = default_team_uid
    row = (
        await db.execute(
            select(AgentTeam).where(
                AgentTeam.is_deleted == 0,
                AgentTeam.is_enabled.is_(True),
                or_(
                    AgentTeam.team_uid == clean_ref,
                    AgentTeam.code == clean_ref,
                    AgentTeam.name == clean_ref,
                ),
            )
        )
    ).scalars().first()
    if not row:
        if team_ref:
            raise CustomException(status_code=404, detail=f"未找到可用的智能体团队「{clean_ref}」", custom_code=10002)
        return None, None
    if not is_platform_admin(actor) and not row.is_builtin:
        if row.owner_id != actor.id and row.visibility not in {AgentVisibility.WORKSPACE, AgentVisibility.PUBLIC}:
            raise CustomException(status_code=403, detail=f"无权使用智能体团队「{row.name}」", custom_code=403)
    return row.team_uid, row.coordinator_agent_uid


async def _resolve_model_uid(
    db: AsyncSession,
    actor: Admin,
    model_ref: str | None,
    default_model_uid: str | None = None,
) -> str | None:
    clean_ref = (model_ref or "").strip()
    if not clean_ref:
        return default_model_uid
    row = (
        await db.execute(
            select(ModelConfig).where(
                ModelConfig.is_deleted == 0,
                ModelConfig.is_enabled.is_(True),
                or_(
                    ModelConfig.model_uid == clean_ref,
                    ModelConfig.model_code == clean_ref,
                    ModelConfig.display_name == clean_ref,
                ),
            )
        )
    ).scalars().first()
    if not row:
        raise CustomException(status_code=404, detail=f"未找到可用的模型「{clean_ref}」", custom_code=10002)
    await assert_can_use_model(db, row.model_uid, actor)
    return row.model_uid


async def execute_create_scheduled_task_tool(
    *,
    owner_id: int | None,
    default_agent_uid: str,
    default_enable_web_search: bool,
    default_thinking_mode: str,
    pinned_subagent_uids: list[str] | None,
    default_team_uid: str | None = None,
    default_model_uid: str | None = None,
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
) -> dict[str, Any]:
    """执行对话内创建定时自动化 Agent 任务工具。"""
    try:
        t_type = (trigger_type or "cron").strip().lower()
        effective_run_at = (run_at or "").strip() or None
        if delay_minutes is not None and not effective_run_at:
            t_type = "date"
            effective_run_at = _compute_run_at_from_delay(delay_minutes)

        w_type = (webhook_type or "none").strip().lower()
        clean_wurl = (webhook_url or "").strip()
        if w_type != "none" and not clean_wurl:
            return {
                "ok": False,
                "error": (
                    "启用群机器人推送需要提供有效的 webhook_url；请先向用户询问群机器人 Webhook 地址，"
                    "或将 webhook_type 设为 none 先创建任务后再引导用户到 /automations 补充推送配置。"
                ),
            }

        eff_thinking = (thinking_mode or default_thinking_mode or "auto").strip().lower()
        if eff_thinking not in {"disabled", "auto", "enabled"}:
            eff_thinking = "auto"

        async with AsyncSessionLocal() as db:
            actor = await _load_actor_or_error(db, owner_id)
            resolved_team_uid, team_coord_uid = await _resolve_team_uid(db, actor, team_code_or_uid, default_team_uid)
            fallback_agent = team_coord_uid or default_agent_uid
            target_agent_uid = await _resolve_agent_uid(db, actor, agent_code_or_uid, fallback_agent)
            resolved_model_uid = await _resolve_model_uid(db, actor, model_code_or_uid, default_model_uid)
            sub_uids = await _resolve_subagent_uids(
                db,
                actor,
                extra_subagent_codes,
                exclude_uid=target_agent_uid,
                fallback_pinned_uids=pinned_subagent_uids,
            )
            payload = ScheduledTaskCreateIn(
                name=(name or "").strip(),
                description=(description or "").strip(),
                agent_uid=target_agent_uid,
                team_uid=resolved_team_uid,
                model_uid=resolved_model_uid,
                apply_model_to_subagents=bool(apply_model_to_subagents),
                prompt=(prompt or "").strip(),
                thinking_mode=eff_thinking,  # type: ignore[arg-type]
                enable_web_search=default_enable_web_search if enable_web_search is None else bool(enable_web_search),
                extra_subagent_uids=sub_uids,
                trigger_type=t_type,  # type: ignore[arg-type]
                cron_expression=(cron_expression or "").strip() or None,
                interval_minutes=interval_minutes,
                run_at=effective_run_at,
                timezone=(timezone or "Asia/Shanghai").strip() or "Asia/Shanghai",
                session_mode=(session_mode or "new_session").strip().lower(),  # type: ignore[arg-type]
                webhook_type=w_type,  # type: ignore[arg-type]
                webhook_url=clean_wurl or None,
                webhook_secret=(webhook_secret or "").strip() or None,
                notify_policy=(notify_policy or "always").strip().lower(),  # type: ignore[arg-type]
                notify_keywords=list(notify_keywords or []),
                auto_share_on_notify=bool(auto_share_on_notify),
                share_expires_in_days=share_expires_in_days,
                is_enabled=bool(is_enabled),
            )
            automation_service = _get_automation_service()
            created = await automation_service.create_scheduled_task(db, payload, actor)

        st = await automation_service.get_automation_scheduler_status_async()
        return {
            "ok": True,
            "action": "created",
            "manage_url": "/automations",
            "scheduler_running": bool(st.get("scheduler_running")),
            "task": _compact_task_card(created),
        }
    except Exception as exc:
        return {"ok": False, "error": _format_error(exc)}


async def execute_list_scheduled_tasks_tool(
    *,
    owner_id: int | None,
    query: str | None = None,
) -> dict[str, Any]:
    """查询当前用户可见的定时自动化 Agent 任务列表。"""
    try:
        automation_service = _get_automation_service()
        async with AsyncSessionLocal() as db:
            actor = await _load_actor_or_error(db, owner_id)
            res = await automation_service.list_scheduled_tasks(db, actor=actor, q=query)
        st = await automation_service.get_automation_scheduler_status_async()
        compact_items = [
            {**_compact_task_card(t), "prompt_preview": (t.get("prompt") or "")[:120]}
            for t in (res.get("items") or [])[:20]
        ]
        return {
            "ok": True,
            "action": "listed",
            "total": int(res.get("total") or len(compact_items)),
            "current_time": shanghai_now(naive=True).strftime("%Y-%m-%d %H:%M:%S"),
            "scheduler_running": bool(st.get("scheduler_running")),
            "manage_url": "/automations",
            "tasks": compact_items,
        }
    except Exception as exc:
        return {"ok": False, "error": _format_error(exc)}


async def execute_update_scheduled_task_tool(
    *,
    owner_id: int | None,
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
) -> dict[str, Any]:
    """修改、暂停或恢复已有定时自动化任务（支持按 task_uid 或任务名称匹配）。"""
    try:
        update_fields: dict[str, Any] = {}
        if name is not None:
            update_fields["name"] = name.strip()
        if prompt is not None:
            update_fields["prompt"] = prompt.strip()
        if description is not None:
            update_fields["description"] = description.strip()
        if trigger_type is not None:
            update_fields["trigger_type"] = trigger_type.strip().lower()
        if cron_expression is not None:
            update_fields["cron_expression"] = cron_expression.strip()
        if interval_minutes is not None:
            update_fields["interval_minutes"] = int(interval_minutes)
        if delay_minutes is not None and run_at is None:
            update_fields.setdefault("trigger_type", "date")
            update_fields["run_at"] = _compute_run_at_from_delay(delay_minutes)
        elif run_at is not None:
            update_fields["run_at"] = run_at.strip()
        if timezone is not None:
            update_fields["timezone"] = timezone.strip()
        if session_mode is not None:
            update_fields["session_mode"] = session_mode.strip().lower()
        if enable_web_search is not None:
            update_fields["enable_web_search"] = bool(enable_web_search)
        if thinking_mode is not None:
            update_fields["thinking_mode"] = thinking_mode.strip().lower()
        if is_enabled is not None:
            update_fields["is_enabled"] = bool(is_enabled)
        if webhook_type is not None:
            update_fields["webhook_type"] = webhook_type.strip().lower()
        if webhook_url is not None:
            update_fields["webhook_url"] = webhook_url.strip()
        if webhook_secret is not None:
            update_fields["webhook_secret"] = webhook_secret.strip()
        if clear_webhook_secret:
            update_fields["clear_webhook_secret"] = True
        if notify_policy is not None:
            update_fields["notify_policy"] = notify_policy.strip().lower()
        if notify_keywords is not None:
            update_fields["notify_keywords"] = list(notify_keywords)
        if apply_model_to_subagents is not None:
            update_fields["apply_model_to_subagents"] = bool(apply_model_to_subagents)
        if auto_share_on_notify is not None:
            update_fields["auto_share_on_notify"] = bool(auto_share_on_notify)
        if share_expires_in_days is not None:
            update_fields["share_expires_in_days"] = int(share_expires_in_days)

        if not update_fields and team_code_or_uid is None and model_code_or_uid is None:
            return {"ok": False, "error": "未提供任何需要更新的字段"}

        automation_service = _get_automation_service()
        async with AsyncSessionLocal() as db:
            actor = await _load_actor_or_error(db, owner_id)
            if team_code_or_uid is not None:
                if team_code_or_uid.strip():
                    resolved_tuid, team_coord_uid = await _resolve_team_uid(db, actor, team_code_or_uid)
                    update_fields["team_uid"] = resolved_tuid
                    if team_coord_uid:
                        update_fields["agent_uid"] = team_coord_uid
                else:
                    update_fields["team_uid"] = None
            if model_code_or_uid is not None:
                if model_code_or_uid.strip():
                    update_fields["model_uid"] = await _resolve_model_uid(db, actor, model_code_or_uid)
                else:
                    update_fields["model_uid"] = None
            row = await _resolve_task_for_actor(db, actor, task_uid)
            payload = ScheduledTaskUpdateIn(**update_fields)
            updated = await automation_service.update_scheduled_task(db, row.task_uid, payload, actor)

        return {
            "ok": True,
            "action": "updated",
            "manage_url": "/automations",
            "task": _compact_task_card(updated),
        }
    except Exception as exc:
        return {"ok": False, "error": _format_error(exc)}


async def execute_delete_scheduled_task_tool(
    *,
    owner_id: int | None,
    task_uid: str,
) -> dict[str, Any]:
    """删除指定定时自动化任务并从调度器注销（支持按 task_uid 或任务名称匹配）。"""
    try:
        automation_service = _get_automation_service()
        async with AsyncSessionLocal() as db:
            actor = await _load_actor_or_error(db, owner_id)
            row = await _resolve_task_for_actor(db, actor, task_uid)
            deleted_uid = row.task_uid
            deleted_name = row.name
            await automation_service.delete_scheduled_task(db, deleted_uid, actor)

        return {
            "ok": True,
            "action": "deleted",
            "manage_url": "/automations",
            "task": {"task_uid": deleted_uid, "name": deleted_name},
        }
    except Exception as exc:
        return {"ok": False, "error": _format_error(exc)}


async def execute_trigger_scheduled_task_tool(
    *,
    owner_id: int | None,
    task_uid: str,
) -> dict[str, Any]:
    """立即在后台异步试跑一次指定定时自动化任务（支持按 task_uid 或任务名称匹配）。"""
    try:
        automation_service = _get_automation_service()
        async with AsyncSessionLocal() as db:
            actor = await _load_actor_or_error(db, owner_id)
            row = await _resolve_task_for_actor(db, actor, task_uid)
            task_name = row.name
            target_uid = row.task_uid
            res = await automation_service.trigger_scheduled_task(db, target_uid, actor, wait=False)

        return {
            "ok": True,
            "action": "triggered",
            "manage_url": "/automations",
            "task": {
                "task_uid": target_uid,
                "name": task_name,
                "run_uid": res.get("run_uid"),
                "session_uid": res.get("session_uid"),
                "state": res.get("state") or "running",
            },
        }
    except Exception as exc:
        return {"ok": False, "error": _format_error(exc)}
