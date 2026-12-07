# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 15:45:21
# @Author  : yangyuexiong
# @File    : workspace_dispatch.py

"""工作区任务匹配、派发与续跑事务。"""

from hashlib import sha256

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.workspace_settings import WorkspaceSettings
from app.core.custom_exception import CustomException
from app.core.enums import ModelCapability, RunState, WorkspaceCoordination, WorkspaceExecution, WorkspaceMode, WorkspaceRoutingReason
from app.models.identity.admin import Admin
from app.models.agents.agent_config import AgentConfig
from app.models.runs.agent_run import AgentRun
from app.models.sessions.agent_session import AgentSession
from app.models.models.model_catalog import ModelCatalog
from app.models.models.provider_connection import ProviderConnection
from app.models.workspace.workspace_thread import WorkspaceDispatch, WorkspaceThread
from app.schemas.workspace.workspace_chat import DispatchIn
from app.services.ag_ui.ag_ui_history import protocol_conflict
from app.services.agents.agent_access import can_use_agent
from app.services.artifacts.message_attachments import check_context_files, load_submission_artifacts, save_run_attachments
from app.services.runs.run_manager import RunDefaults, create_run
from app.services.workspace.workspace_budget import initialize_workspace_budget
from app.services.workspace.workspace_continuation import ensure_workspace_retry_safe, is_workspace_continue, workspace_retry_input
from app.services.workspace.workspace_coordination import create_workspace_run, workspace_followup_input, workspace_runs
from app.services.workspace.workspace_handoff import accessible_agent_ids, visible_workspace_run_origins, workspace_history
from app.services.workspace.workspace_routing import (
    Assignment, Decision, exact_workspace_mention, is_workspace_catalog_request, plan_workspace_tasks, workspace_text_models,
)
from app.services.workspace.workspace_threads import (
    claim_thread,
    ensure_idle,
    latest_workspace_model_turn,
    owned_thread,
    require_active_thread,
    require_workspace_dispatch,
    title_from_first_message,
    workspace_continuation_targets,
)


async def dispatch_response(db: AsyncSession, thread_id: str, body: DispatchIn, fingerprint: str) -> tuple[dict, bool] | None:
    """重试时仅确认同一主轮次，子任务与内容通过当前授权快照读取。"""
    previous = await db.scalar(select(WorkspaceDispatch).where(WorkspaceDispatch.thread_id == thread_id, WorkspaceDispatch.request_id == str(body.request_id)))
    if previous is None:
        return None
    if previous.fingerprint != fingerprint:
        raise protocol_conflict("同一请求已用于另一条消息或模式")
    return dict(turn=previous.turn), False


def workspace_route_candidate_query(owner_id: int):
    """构造派发与目录评测共享的候选查询，调用方复核默认模型的文本能力。"""
    return (
        select(
            AgentConfig.id,
            AgentConfig.name,
            AgentConfig.description,
            AgentConfig.workspace_aliases,
            AgentConfig.version,
            ModelCatalog.verified_capabilities,
        )
        .join(ModelCatalog, ModelCatalog.id == AgentConfig.default_model_id)
        .join(ProviderConnection, ProviderConnection.id == ModelCatalog.provider_id)
        .where(
            AgentConfig.id.in_(accessible_agent_ids(owner_id)),
            AgentConfig.enabled.is_(True),
            ModelCatalog.status == 1,
            ModelCatalog.is_deleted == 0,
            ModelCatalog.availability_failure.is_(None),
            ProviderConnection.is_deleted == 0,
            ProviderConnection.status == 1,
        )
    )


async def workspace_route_candidates(
    db: AsyncSession,
    owner_id: int,
    *,
    agent_id: int | None = None,
    scope: set[int] | None = None,
) -> tuple[list[dict], dict[int, int]]:
    """读取派发和路由评测共用的候选摘要及版本。"""
    statement = workspace_route_candidate_query(owner_id).order_by(AgentConfig.id)
    if agent_id is not None:
        statement = statement.where(AgentConfig.id == agent_id)
    candidates = []
    versions = {}
    for current_id, name, description, aliases, version, capabilities in await db.execute(statement):
        if ModelCapability.TEXT in (capabilities or []) and (not scope or current_id in scope):
            candidates.append(dict(id=current_id, name=name, aliases=aliases or [], description=(description or "")[:500], model_capabilities=capabilities))
            versions[current_id] = version
    return candidates, versions


async def record_workspace_catalog(db: AsyncSession, thread: WorkspaceThread, body: DispatchIn, fingerprint: str) -> tuple[dict, bool]:
    """在主对话记录目录查询，无需 Worker 执行。"""
    if not await claim_thread(db, thread, body.expected_version):
        existing = await dispatch_response(db, thread.id, body, fingerprint)
        if existing:
            return existing
        raise protocol_conflict("主对话已更新，请刷新后发送")
    title_from_first_message(thread, body.message)
    db.add(WorkspaceDispatch(
        thread_id=thread.id,
        turn=body.expected_version,
        request_id=str(body.request_id),
        fingerprint=fingerprint,
        mode=WorkspaceMode.AUTO if body.mode == WorkspaceMode.MANUAL else body.mode,
        message=body.message,
        coordination=WorkspaceCoordination.COMPLETED,
        routing=dict(agent_catalog=True, reason_type=WorkspaceRoutingReason.AGENT_CATALOG, reason="查询当前账号可查看的成员目录"),
    ))
    await db.commit()
    return dict(turn=body.expected_version), True


async def continue_workspace_turn(
    db: AsyncSession,
    thread: WorkspaceThread,
    actor: Admin,
    body: DispatchIn,
    fingerprint: str,
    turn: int,
    *,
    defaults: RunDefaults | None = None,
    settings: WorkspaceSettings | None = None,
) -> tuple[dict, bool]:
    """创建关联续跑轮次，保留已完成的阶段和匹配计划。"""
    if not await claim_thread(db, thread, body.expected_version):
        existing = await dispatch_response(db, thread.id, body, fingerprint)
        if existing:
            return existing
        raise protocol_conflict("主对话已更新，请刷新后继续")
    await ensure_idle(db, thread)
    original = await db.get(WorkspaceDispatch, (thread.id, turn))
    plan = (original.routing or {}) if original else {}
    runs = await workspace_runs(db, thread.id, actor.id, turn, lock=True)
    retries = [run for run in runs if run.state != RunState.COMPLETED]
    reuse_ids = list(dict.fromkeys([*plan.get("reused_run_ids", []), *(run.id for run in runs if run.state == RunState.COMPLETED)]))
    source_ids = set(plan.get("source_run_ids", []))
    original_ids = {run.id for run in runs} | set(reuse_ids)
    visible = await visible_workspace_run_origins(db, actor.id, original_ids | source_ids)
    if original_ids - visible.keys():
        raise protocol_conflict("原任务或前序交付的访问权限已变化，请重新提交")
    if source_ids - visible.keys():
        raise protocol_conflict("原轮次引用的交付权限已变化，请重新提交")
    by_id = {run.id: run for run in runs}
    missing_reused = set(reuse_ids) - by_id.keys()
    if missing_reused:
        by_id.update((run.id, run) for run in await db.scalars(select(AgentRun).where(AgentRun.id.in_(missing_reused))))
        if missing_reused - by_id.keys():
            raise protocol_conflict("原任务或前序交付的访问权限已变化，请重新提交")
    reused = [by_id[run_id] for run_id in reuse_ids]
    await ensure_workspace_retry_safe(db, retries)
    if original is None and not retries:
        raise protocol_conflict("原轮次已经结束")
    original_message = original.message if original else (await workspace_retry_input(db, retries[0]))[0]
    ordinary = bool(original and original.fallback_run_id)
    coordinating = not ordinary and ((original is not None and original.coordination is not None) or len(retries) > 1 or bool(reuse_ids))
    dispatch = WorkspaceDispatch(
        thread_id=thread.id,
        turn=body.expected_version,
        request_id=str(body.request_id),
        fingerprint=fingerprint,
        mode=original.mode if original else WorkspaceMode.MANUAL,
        message=original_message,
        coordination=WorkspaceCoordination.PENDING if coordinating else None,
        routing=dict(
            plan, resumed_from=turn, reused_run_ids=reuse_ids,
            reason_type=WorkspaceRoutingReason.CONTINUATION, reason="按原轮次的分工恢复未完成任务",
        ),
    )
    db.add(dispatch)
    await initialize_workspace_budget(db, thread.id, dispatch.turn, workflow=bool(plan.get("workflow")), settings=settings)
    if ordinary:
        if not retries:
            raise protocol_conflict("原轮次已经结束")
        text, attachments, context = await workspace_retry_input(db, retries[0])
        fallback = await create_fallback_run(
            db,
            thread,
            body.model_copy(update=dict(message=text, artifact_ids=attachments, context_artifact_ids=context)),
            defaults=defaults,
        )
        fallback.workspace_source_ids = retries[0].workspace_source_ids
        dispatch.fallback_run_id = fallback.id
    else:
        agents = {}
        followup_inputs = {}
        for agent_id in sorted({run.agent_id for run in retries}):
            agent = await db.get(AgentConfig, agent_id, with_for_update=True, populate_existing=True)
            if agent is None or not agent.enabled or agent.is_deleted or not await can_use_agent(db, agent.id, actor.id):
                raise protocol_conflict("原成员当前不可用，请重新提交")
            agents[agent.id] = agent
        replacements = {}
        serial = plan.get("execution") == WorkspaceExecution.SEQUENTIAL
        for previous in sorted(retries, key=lambda run: run.workspace_step or 0):
            session = await db.get(AgentSession, previous.session_id)
            if session is None or session.is_deleted:
                raise protocol_conflict("原任务的会话已不可用")
            text, attachments, context = await workspace_retry_input(db, previous)
            prior = replacements.get(previous.workspace_predecessor_id)
            inputs = list(previous.workspace_source_ids or [])
            if serial and previous.workspace_step is not None:
                inputs.extend(run.id for run in reused if run.workspace_step is not None and run.workspace_step < previous.workspace_step)
            if prior is None and previous.workspace_predecessor_id is not None:
                if previous.workspace_predecessor_id not in reuse_ids:
                    raise protocol_conflict("原计划的前序阶段已不可用，请重新提交")
                inputs.append(previous.workspace_predecessor_id)
            new_run = await create_workspace_run(
                db,
                thread.id,
                dispatch.turn,
                actor,
                agents[previous.agent_id],
                session.title,
                text,
                workspace_ledger=previous.workspace_ledger,
                source_ids=list(dict.fromkeys(inputs)),
                artifact_ids=attachments,
                context_artifact_ids=context,
                capability_selection={
                    **(previous.capability_selection or {}),
                    **body.model_dump(include={"skill_ids", "mcp_connection_ids"}, exclude_none=True),
                },
                bounded=coordinating,
                defaults=defaults,
            )
            new_run.workspace_step = previous.workspace_step
            new_run.workspace_predecessor_id = prior.id if prior else None
            replacements[previous.id] = new_run
            if original is not None and (followup_input := workspace_followup_input(original, previous.id)):
                followup_inputs[new_run.id] = followup_input
        if followup_inputs or "followup_inputs" in plan:
            dispatch.routing = dict(dispatch.routing, followup_inputs=followup_inputs)
    await db.commit()
    return dict(turn=dispatch.turn), True


async def dispatch_workspace_turn(
    db: AsyncSession,
    thread_id: str,
    actor: Admin,
    body: DispatchIn,
    *,
    defaults: RunDefaults | None = None,
    settings: WorkspaceSettings | None = None,
) -> tuple[dict, bool]:
    """先完成只读语义决策，再原子保存全部子任务和执行快照。"""
    thread = await owned_thread(db, thread_id, actor.id)
    legacy_fields = {"member_ids", "consult_all"} if not body.member_ids and not body.consult_all else set()
    if body.resume_turn is None:
        legacy_fields.add("resume_turn")
    if body.agent_id is None:
        legacy_fields.add("agent_id")
    legacy_fields.update(field for field in ("skill_ids", "mcp_connection_ids") if getattr(body, field) is None)
    fingerprint = sha256(body.model_dump_json(exclude=legacy_fields).encode()).hexdigest()
    existing = await dispatch_response(db, thread.id, body, fingerprint)
    if existing:
        return existing
    require_active_thread(thread)
    if thread.version != body.expected_version:
        raise protocol_conflict("主对话已更新，请刷新后发送")
    if not body.artifact_ids and not body.context_artifact_ids and body.resume_turn is None and is_workspace_catalog_request(body.message):
        return await record_workspace_catalog(db, thread, body, fingerprint)
    settings = settings if settings is not None else WorkspaceSettings.capture()
    require_workspace_dispatch(settings.dispatch_enabled)
    continuing = not body.artifact_ids and not body.context_artifact_ids and is_workspace_continue(body.message)
    source_ids_for_continue = None
    if body.resume_turn is not None and not continuing:
        raise protocol_conflict("继续原轮次时请使用「继续执行」")
    if continuing:
        focus, approvals, targets = await workspace_continuation_targets(db, thread, body.resume_turn)
        if focus is not None:
            notice = "本轮有待审批事项，请在任务卡片处理。" if approvals else "已定位当前轮次，可查看最新进度。"
            return dict(focus_turn=focus, notice=notice), False
        if body.resume_turn is not None:
            if body.resume_turn not in targets:
                raise protocol_conflict("该轮次已继续或当前无法继续，请刷新后查看")
            return await continue_workspace_turn(db, thread, actor, body, fingerprint, body.resume_turn, defaults=defaults, settings=settings)
        if len(targets) > 1:
            return dict(question="有多个未完成的轮次，请展开对应轮次并选择「继续执行」。", continuation_options=targets), False
        if targets:
            return await continue_workspace_turn(db, thread, actor, body, fingerprint, targets[0], defaults=defaults, settings=settings)
        history = await workspace_history(db, thread_id, actor.id, body.expected_version, limit=3)
        latest_agent_turn = max((item["turn"] for item in history), default=0)
        latest_model_turn = await latest_workspace_model_turn(db, thread, latest_agent_turn)
        if not history and not latest_model_turn:
            return dict(question="当前主对话没有可继续的任务或对话，请补充想继续的内容。"), False
        source_ids_for_continue = [item["run_id"] for item in history if item["turn"] == latest_agent_turn] if latest_model_turn is None else []
    await ensure_idle(db, thread)
    manual = not continuing and body.mode == WorkspaceMode.MANUAL
    scope = set(body.member_ids)
    if (
        len(scope) != len(body.member_ids)
        or (scope and body.mode != WorkspaceMode.COLLABORATE)
        or (body.consult_all and len(scope) < 2)
        or (not continuing and not manual and body.agent_id is not None)
    ):
        raise protocol_conflict("协作范围或同题征询选项无效")
    if manual and body.agent_id is None:
        return dict(question="请选择处理本轮任务的 Agent。"), False
    candidates, versions = await workspace_route_candidates(db, actor.id, agent_id=body.agent_id if manual else None, scope=scope)
    if scope and scope != versions.keys():
        raise protocol_conflict("协作范围内有成员当前不可用，请重新选择")
    if source_ids_for_continue is not None:
        decision = Decision(assignments=[], question="", source_run_ids=source_ids_for_continue)
        reason_type, reason = WorkspaceRoutingReason.CONTINUATION, "依据最近可读对话或成员交付继续"
    elif manual:
        agent_id = body.agent_id
        if agent_id not in versions:
            raise CustomException(status_code=404, custom_code=10002, detail="智能体当前不可用")
        recent = await workspace_history(db, thread_id, actor.id, body.expected_version)
        source_ids = [item["run_id"] for item in recent if item["agent_id"] == agent_id][:1]
        decision = Decision(assignments=[Assignment(agent_id=agent_id, task=body.message[:128])], question="", source_run_ids=source_ids)
        reason_type, reason = WorkspaceRoutingReason.MANUAL_SELECTION, "由用户指定的成员处理"
    elif body.consult_all:
        decision = Decision(assignments=[Assignment(agent_id=agent_id, task="独立回答本轮问题") for agent_id in body.member_ids], question="")
        reason_type, reason = WorkspaceRoutingReason.CONSULT_ALL, "向用户选中的成员发起同题征询"
    elif (direct := exact_workspace_mention(body.message, candidates)) is not None:
        decision = direct
        reason_type, reason = WorkspaceRoutingReason.EXACT_MENTION, "消息开头与可用成员的名称或别名精确匹配"
    else:
        recent = await workspace_history(db, thread_id, actor.id, body.expected_version)
        if not await initialize_workspace_budget(db, thread.id, body.expected_version, before_claim=True, settings=settings):
            existing = await dispatch_response(db, thread.id, body, fingerprint)
            if existing:
                return existing
            raise protocol_conflict("匹配期间主对话已更新，请刷新后发送")
        await db.commit()
        decision = await plan_workspace_tasks(
            db,
            body.mode,
            body.message,
            candidates,
            recent,
            budget_identity=(thread.id, body.expected_version),
            preferred_model_id=thread.model_id,
            actor_id=actor.id,
            settings=settings,
        )
        if decision.assignments:
            reason_type, reason = WorkspaceRoutingReason.SEMANTIC_MATCH, "按任务所需职责匹配可用成员"
        else:
            reason_type, reason = WorkspaceRoutingReason.MODEL_FALLBACK, "由工作区的普通模型处理"
    if decision.agent_catalog and not decision.assignments and not body.artifact_ids and not body.context_artifact_ids:
        return await record_workspace_catalog(db, thread, body, fingerprint)
    if decision.question or (not continuing and not decision.assignments and (body.mode == WorkspaceMode.COLLABORATE or decision.missing)):
        question = decision.question or (
            "未找到能处理以下阶段的 Agent：" + "、".join(decision.missing)
            if decision.missing
            else "没有找到可参与协作的 Agent，可切换为自动匹配继续对话。"
        )
        return dict(question=question), False
    if not await claim_thread(db, thread, body.expected_version):
        existing = await dispatch_response(db, thread.id, body, fingerprint)
        if existing:
            return existing
        raise protocol_conflict("匹配期间主对话已更新，请刷新后发送")
    await ensure_idle(db, thread)
    source_ids = decision.source_run_ids
    if set(source_ids) - (await visible_workspace_run_origins(db, actor.id, set(source_ids))).keys():
        raise protocol_conflict("引用的历史交付权限已变化，请重新发送")
    title_from_first_message(thread, body.message)
    multiple = len(decision.assignments) > 1
    sequential = multiple and decision.execution == WorkspaceExecution.SEQUENTIAL
    coordinating = multiple or bool(not manual and source_ids and decision.assignments)
    dispatch = WorkspaceDispatch(
        thread_id=thread_id,
        turn=body.expected_version,
        mode=WorkspaceMode.AUTO if continuing else body.mode,
        message=body.message,
        request_id=str(body.request_id),
        fingerprint=fingerprint,
        coordination=WorkspaceCoordination.PENDING if coordinating else None,
        allow_followup=len(decision.assignments) == 2 and decision.allow_followup and settings.followup_enabled,
        routing=dict(
            policy_version=3,
            reason_type=reason_type,
            reason=reason,
            agent_ids=[item.agent_id for item in decision.assignments],
            candidate_versions={item.agent_id: versions[item.agent_id] for item in decision.assignments},
            missing=decision.missing,
            source_run_ids=source_ids,
            member_ids=body.member_ids,
            consult_all=body.consult_all,
            execution=decision.execution,
            delivery_contract=decision.delivery_contract,
        ),
    )
    if decision.recall is not None:
        dispatch.routing["recall"] = decision.recall
    db.add(dispatch)
    await initialize_workspace_budget(db, thread.id, dispatch.turn, settings=settings)
    if not decision.assignments:
        run = await create_fallback_run(db, thread, body, defaults=defaults, settings=settings)
        run.workspace_source_ids = source_ids or None
        dispatch.fallback_run_id = run.id
    agents = {}
    for assignment in sorted(decision.assignments, key=lambda item: item.agent_id):
        agent = await db.get(AgentConfig, assignment.agent_id, with_for_update=True, populate_existing=True)
        if (
            agent is None
            or agent.is_deleted
            or not agent.enabled
            or agent.version != versions.get(assignment.agent_id)
            or not await can_use_agent(db, assignment.agent_id, actor.id)
        ):
            raise protocol_conflict("匹配的成员配置或共享权限已变化，请重新发送")
        agents[agent.id] = agent
    dispatch.routing = dict(
        dispatch.routing,
        assignments=[dict(item.model_dump(), workspace_ledger=agents[item.agent_id].workspace_ledger) for item in decision.assignments],
    )
    predecessor_id = None
    capability_selection = body.model_dump(include={"skill_ids", "mcp_connection_ids"}, exclude_none=True)
    for position, assignment in enumerate(decision.assignments, start=1):
        agent = agents[assignment.agent_id]
        run = await create_workspace_run(
            db,
            thread.id,
            body.expected_version,
            actor,
            agent,
            assignment.task,
            body.message,
            workspace_ledger=agent.workspace_ledger,
            source_ids=source_ids,
            artifact_ids=body.artifact_ids,
            context_artifact_ids=body.context_artifact_ids,
            capability_selection=capability_selection,
            bounded=coordinating,
            defaults=defaults,
        )
        if sequential:
            run.workspace_step = position
            run.workspace_predecessor_id = predecessor_id
            predecessor_id = run.id
    await db.commit()
    return dict(turn=body.expected_version), True


async def create_fallback_run(
    db: AsyncSession,
    thread: WorkspaceThread,
    body: DispatchIn,
    *,
    defaults: RunDefaults | None = None,
    settings: WorkspaceSettings | None = None,
) -> AgentRun:
    """创建普通模型 Run，沿用会话的附件校验和内置工具审批。"""
    if body.skill_ids or body.mcp_connection_ids:
        raise protocol_conflict("按轮选择 Skill 或 MCP 连接须指定可用的智能体")
    models = await workspace_text_models(db, thread.model_id, lock=True, settings=settings)
    if not models:
        detail = "所选模型暂不可用，请选择其他模型" if thread.model_id else "缺少可用的已验证文本模型，请检查模型目录"
        raise protocol_conflict(detail)
    model, _ = models[0]
    context_ids = set(body.context_artifact_ids)
    if len(context_ids) != len(body.context_artifact_ids) or not context_ids <= set(body.artifact_ids):
        raise CustomException(status_code=400, custom_code=10006, detail="模型上下文附件必须是未重复的消息附件")
    artifacts = await load_submission_artifacts(db, thread.owner_id, body.artifact_ids)
    if artifacts:
        preflight = defaults.preflight if defaults is not None else None
        await check_context_files(artifacts, context_ids, model, max_bytes=preflight.attachment_context_max_bytes if preflight else None)
    run = await create_run(
        db,
        thread.owner_id,
        model_id=model.id,
        input_text=body.message,
        enable_text_artifact_tool=ModelCapability.TOOLS in (model.verified_capabilities or []),
        defaults=defaults,
    )
    run.ag_ui_run_id = str(body.request_id)
    if artifacts:
        await save_run_attachments(db, run.id, artifacts, context_ids)
    return run
