# @Time    : 2026-12-16 20:15:00
# @Author  : yangyuexiong
# @File    : team_toolset.py

"""对话内语义「招兵买马」创建与管理智能体团队的内置工具集（仅挂载于根交互对话，严禁在无人值守定时或子 Agent 中递归挂载）。"""

from typing import Any

from pydantic import ValidationError
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.enums import AgentVisibility, TeamCollaborationMode, TeamMemberRoleKind
from app.core.permissions import is_admin_disabled, is_platform_admin
from app.db.session import AsyncSessionLocal
from app.models.admin import Admin
from app.models.agents.agent_profile import AgentProfile
from app.models.knowledge.knowledge_base import KnowledgeBase
from app.models.sessions.agent_session import AgentSession
from app.models.skills.skill_definition import SkillDefinition
from app.models.teams.agent_team import AgentTeam
from app.models.tools.tool_definition import ToolDefinition
from app.schemas.teams.team import (
    AgentTeamCreateIn,
    AgentTeamUpdateIn,
    RecruitMemberSpecIn,
    TeamMemberSpecIn,
    TeamSopStepIn,
)
from app.services.agents.agent_service import assert_can_use_agent

TEAM_TOOL_NAMES = frozenset(
    {
        "create_agent_team",
        "list_agent_teams",
        "update_agent_team",
        "delete_agent_team",
        "activate_team_template",
    }
)


def _get_team_service():
    from app.services.teams import team_service

    return team_service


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


def _compact_team_card(team: dict[str, Any]) -> dict[str, Any]:
    """生成适合聊天内联 TeamActionCards 与 500 字符 result_preview 落盘的紧凑团队摘要。"""
    members = [
        {
            "role_title": m.get("role_title") or m.get("name"),
            "role_kind": m.get("role_kind") or "specialist",
        }
        for m in (team.get("members") or [])[:6]
    ]
    return {
        "team_uid": team.get("team_uid"),
        "name": team.get("name"),
        "collaboration_mode": team.get("collaboration_mode") or "coordinator",
        "member_count": int(team.get("member_count") or len(members)),
        "members": members,
    }


async def _load_actor_or_error(db: AsyncSession, owner_id: int | None) -> Admin:
    if owner_id is None:
        raise CustomException(status_code=403, detail="当前上下文缺少登录用户身份，无法操作智能体团队", custom_code=403)
    actor = (await db.execute(select(Admin).where(Admin.id == int(owner_id), Admin.is_deleted == 0))).scalars().first()
    if not actor or is_admin_disabled(actor):
        raise CustomException(status_code=403, detail="当前用户不存在或已被禁用", custom_code=403)
    return actor


async def _resolve_existing_agent(db: AsyncSession, actor: Admin, ref: str) -> AgentProfile | None:
    clean = (ref or "").strip().lstrip("@")
    if not clean:
        return None
    row = (
        await db.execute(
            select(AgentProfile).where(
                AgentProfile.is_deleted == 0,
                AgentProfile.is_enabled.is_(True),
                or_(
                    AgentProfile.agent_uid == clean,
                    AgentProfile.code == clean,
                    AgentProfile.name == clean,
                ),
            )
        )
    ).scalars().first()
    if not row:
        return None
    assert_can_use_agent(row, actor)
    return row


async def _resolve_kb_uids_by_refs(db: AsyncSession, refs: list[str] | None) -> list[str]:
    clean = [str(r).strip() for r in (refs or []) if str(r).strip()]
    if not clean:
        return []
    rows = (
        await db.execute(
            select(KnowledgeBase).where(
                KnowledgeBase.is_deleted == 0,
                KnowledgeBase.is_enabled.is_(True),
                or_(
                    KnowledgeBase.kb_uid.in_(clean),
                    KnowledgeBase.code.in_(clean),
                    KnowledgeBase.name.in_(clean),
                ),
            )
        )
    ).scalars().all()
    return list(dict.fromkeys(r.kb_uid for r in rows))


async def _resolve_skill_uids_by_refs(db: AsyncSession, refs: list[str] | None) -> list[str]:
    clean = [str(r).strip() for r in (refs or []) if str(r).strip()]
    if not clean:
        return []
    rows = (
        await db.execute(
            select(SkillDefinition).where(
                SkillDefinition.is_deleted == 0,
                SkillDefinition.is_enabled.is_(True),
                or_(
                    SkillDefinition.skill_uid.in_(clean),
                    SkillDefinition.code.in_(clean),
                    SkillDefinition.name.in_(clean),
                ),
            )
        )
    ).scalars().all()
    return list(dict.fromkeys(r.skill_uid for r in rows))


async def _resolve_tool_uids_by_refs(db: AsyncSession, refs: list[str] | None) -> list[str]:
    clean = [str(r).strip() for r in (refs or []) if str(r).strip()]
    if not clean:
        return []
    rows = (
        await db.execute(
            select(ToolDefinition).where(
                ToolDefinition.is_deleted == 0,
                ToolDefinition.is_enabled.is_(True),
                or_(
                    ToolDefinition.tool_uid.in_(clean),
                    ToolDefinition.code.in_(clean),
                    ToolDefinition.name.in_(clean),
                ),
            )
        )
    ).scalars().all()
    return list(dict.fromkeys(r.tool_uid for r in rows))


async def _resolve_team_for_actor(db: AsyncSession, actor: Admin, team_ref: str) -> AgentTeam:
    clean_ref = (team_ref or "").strip()
    if not clean_ref:
        raise CustomException(status_code=400, detail="请提供智能体团队 UID、编码或名称", custom_code=10001)
    stmt = select(AgentTeam).where(AgentTeam.is_deleted == 0)
    if not is_platform_admin(actor):
        stmt = stmt.where(
            or_(
                AgentTeam.owner_id == actor.id,
                AgentTeam.is_builtin.is_(True),
                AgentTeam.visibility.in_([AgentVisibility.WORKSPACE, AgentVisibility.PUBLIC]),
            )
        )
    rows = (await db.execute(stmt.order_by(AgentTeam.is_builtin.desc(), AgentTeam.id.desc()))).scalars().all()
    for r in rows:
        if r.team_uid == clean_ref or r.code == clean_ref:
            return r
    lowered = clean_ref.lower()
    exact = [r for r in rows if (r.name or "").strip().lower() == lowered]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        hints = "、".join(f"{r.name}({r.team_uid})" for r in exact[:5])
        raise CustomException(status_code=400, detail=f"存在多个同名团队（{hints}），请传入精确 team_uid", custom_code=10001)
    fuzzy = [r for r in rows if lowered in (r.name or "").lower() or lowered in (r.code or "").lower()]
    if len(fuzzy) == 1:
        return fuzzy[0]
    if len(fuzzy) > 1:
        hints = "、".join(f"{r.name}({r.team_uid})" for r in fuzzy[:5])
        raise CustomException(status_code=400, detail=f"匹配到多个智能体团队（{hints}），请传入精确 team_uid", custom_code=10001)
    raise CustomException(status_code=404, detail=f"未找到智能体团队「{clean_ref}」，可先调用 list_agent_teams 查看已有列表", custom_code=10002)


async def _bind_session_to_team(
    db: AsyncSession,
    *,
    session_uid: str | None,
    owner_id: int,
    team_uid: str,
    coordinator_agent_uid: str,
) -> bool:
    if not session_uid:
        return False
    sess = (
        await db.execute(
            select(AgentSession).where(
                AgentSession.session_uid == session_uid,
                AgentSession.user_id == owner_id,
                AgentSession.is_deleted == 0,
            )
        )
    ).scalars().first()
    if not sess:
        return False
    sess.team_uid = team_uid
    sess.default_agent_uid = coordinator_agent_uid
    await db.commit()
    return True


def _parse_role_kind(raw: str | None) -> TeamMemberRoleKind:
    val = str(raw or "").strip().lower()
    if val in {"reviewer", "质检", "审核", "门下省"}:
        return TeamMemberRoleKind.REVIEWER
    return TeamMemberRoleKind.SPECIALIST


def _parse_collab_mode(raw: str | None) -> TeamCollaborationMode:
    val = str(raw or "").strip().lower()
    if val in {"pipeline", "sequential", "sop", "顺序接力"}:
        return TeamCollaborationMode.PIPELINE
    if val in {"parallel_review", "review", "parallel", "并行质检", "门下省"}:
        return TeamCollaborationMode.PARALLEL_REVIEW
    return TeamCollaborationMode.COORDINATOR


async def _split_member_specs(
    db: AsyncSession,
    actor: Admin,
    members: list[dict[str, Any]] | None,
) -> tuple[list[TeamMemberSpecIn], list[RecruitMemberSpecIn]]:
    """智能区分「引用已有 Agent」与「同步招募新专家」。"""
    existing_specs: list[TeamMemberSpecIn] = []
    recruit_specs: list[RecruitMemberSpecIn] = []
    for idx, raw in enumerate(members or []):
        if not isinstance(raw, dict):
            continue
        role_kind = _parse_role_kind(raw.get("role_kind"))
        role_title = str(raw.get("role_title") or raw.get("name") or "").strip()
        responsibility = str(raw.get("responsibility") or raw.get("description") or "").strip()

        existing_ref = str(raw.get("agent_code_or_uid") or raw.get("agent_uid") or "").strip()
        matched_agent = await _resolve_existing_agent(db, actor, existing_ref) if existing_ref else None
        if not matched_agent and not raw.get("system_prompt") and raw.get("reuse_existing", False) and role_title:
            matched_agent = await _resolve_existing_agent(db, actor, role_title)

        if matched_agent:
            existing_specs.append(
                TeamMemberSpecIn(
                    agent_uid=matched_agent.agent_uid,
                    role_title=role_title or matched_agent.name,
                    role_kind=role_kind,
                    responsibility=responsibility or (matched_agent.description or ""),
                    sort_order=idx,
                )
            )
            continue

        member_name = str(raw.get("name") or role_title or f"团队专家 {idx + 1}").strip()
        kb_uids = await _resolve_kb_uids_by_refs(db, raw.get("kb_codes"))
        skill_uids = await _resolve_skill_uids_by_refs(db, raw.get("skill_codes"))
        tool_uids = await _resolve_tool_uids_by_refs(db, raw.get("tool_codes"))
        recruit_specs.append(
            RecruitMemberSpecIn(
                name=member_name,
                code=str(raw.get("code") or "").strip() or None,
                role_title=role_title or member_name,
                role_kind=role_kind,
                description=str(raw.get("description") or responsibility or "").strip(),
                responsibility=responsibility,
                system_prompt=str(raw.get("system_prompt") or "").strip(),
                tags=[str(t).strip() for t in (raw.get("tags") or []) if str(t).strip()],
                model_uid=str(raw.get("model_uid") or "").strip() or None,
                kb_uids=kb_uids,
                skill_uids=skill_uids,
                tool_uids=tool_uids,
            )
        )
    return existing_specs, recruit_specs


async def execute_create_agent_team_tool(
    *,
    owner_id: int | None,
    session_uid: str | None = None,
    default_coordinator_uid: str | None = None,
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
) -> dict[str, Any]:
    """对话内一键招兵买马并创建智能体团队。"""
    try:
        async with AsyncSessionLocal() as db:
            actor = await _load_actor_or_error(db, owner_id)
            existing_specs, recruit_specs = await _split_member_specs(db, actor, members)
            parsed_steps = [
                TeamSopStepIn(
                    title=str(s.get("title") or f"阶段 {idx + 1}").strip(),
                    agent_uid=str(s.get("agent_uid") or "").strip() or None,
                    member_ref=str(s.get("member_name_or_code") or s.get("member_ref") or s.get("role_title") or "").strip() or None,
                    instruction=str(s.get("instruction") or "").strip(),
                    require_confirmation=bool(s.get("require_confirmation", False)),
                )
                for idx, s in enumerate(sop_steps or [])
                if isinstance(s, dict)
            ]
            kb_uids = await _resolve_kb_uids_by_refs(db, shared_kb_codes)
            skill_uids = await _resolve_skill_uids_by_refs(db, shared_skill_codes)
            vis_val = visibility if visibility in {"private", "workspace", "public"} else "private"
            payload = AgentTeamCreateIn(
                name=name,
                description=description,
                visibility=AgentVisibility(vis_val),
                coordinator_agent_uid=default_coordinator_uid,
                collaboration_mode=_parse_collab_mode(collaboration_mode),
                members=existing_specs,
                recruit_members=recruit_specs,
                sop_steps=parsed_steps,
                reviewer_member_ref=(reviewer_member_ref or "").strip() or None,
                max_review_rounds=max(0, min(3, int(max_review_rounds))),
                shared_kb_uids=kb_uids,
                shared_skill_uids=skill_uids,
                shared_instructions=shared_instructions,
            )
            team_service = _get_team_service()
            detail, recruited = await team_service.create_team(db, payload, actor=actor)
            bound = False
            if bind_current_session and session_uid:
                bound = await _bind_session_to_team(
                    db,
                    session_uid=session_uid,
                    owner_id=actor.id,
                    team_uid=detail["team_uid"],
                    coordinator_agent_uid=detail["coordinator_agent_uid"],
                )
            card = _compact_team_card(detail)
            return {
                "ok": True,
                "action": "created",
                "bound_to_current_session": bound,
                "recruited_count": len(recruited),
                "team": card,
                "manage_url": "/teams",
            }
    except Exception as exc:
        return {"ok": False, "error": _format_error(exc)}


async def execute_list_agent_teams_tool(
    *,
    owner_id: int | None,
    keyword: str | None = None,
    collaboration_mode: str | None = None,
) -> dict[str, Any]:
    """查询当前用户可见的所有智能体团队与内置开箱模板。"""
    try:
        async with AsyncSessionLocal() as db:
            actor = await _load_actor_or_error(db, owner_id)
            team_service = _get_team_service()
            res = await team_service.list_teams(
                db,
                actor=actor,
                q=keyword,
                collaboration_mode=collaboration_mode,
                page=1,
                page_size=50,
            )
            items = [_compact_team_card(item) for item in (res.get("items") or [])]
            return {"ok": True, "total": res.get("total", len(items)), "teams": items, "manage_url": "/teams"}
    except Exception as exc:
        return {"ok": False, "error": _format_error(exc)}


async def execute_update_agent_team_tool(
    *,
    owner_id: int | None,
    team_uid_or_name: str,
    name: str | None = None,
    description: str | None = None,
    collaboration_mode: str | None = None,
    add_members: list[dict[str, Any]] | None = None,
    sop_steps: list[dict[str, Any]] | None = None,
    reviewer_member_ref: str | None = None,
    max_review_rounds: int | None = None,
    shared_instructions: str | None = None,
) -> dict[str, Any]:
    """更新指定智能体团队的配置、协作模式或追加招新成员。"""
    try:
        async with AsyncSessionLocal() as db:
            actor = await _load_actor_or_error(db, owner_id)
            target = await _resolve_team_for_actor(db, actor, team_uid_or_name)
            update_kwargs: dict[str, Any] = {}
            if name is not None:
                update_kwargs["name"] = name
            if description is not None:
                update_kwargs["description"] = description
            if collaboration_mode is not None:
                update_kwargs["collaboration_mode"] = _parse_collab_mode(collaboration_mode)
            if max_review_rounds is not None:
                update_kwargs["max_review_rounds"] = max(0, min(3, int(max_review_rounds)))
            if shared_instructions is not None:
                update_kwargs["shared_instructions"] = shared_instructions
            if reviewer_member_ref is not None:
                update_kwargs["reviewer_member_ref"] = reviewer_member_ref

            if add_members:
                add_existing, add_recruits = await _split_member_specs(db, actor, add_members)
                if add_existing:
                    merged_existing = [
                        TeamMemberSpecIn(
                            agent_uid=str(m["agent_uid"]),
                            role_title=str(m.get("role_title") or ""),
                            role_kind=_parse_role_kind(m.get("role_kind")),
                            responsibility=str(m.get("responsibility") or ""),
                            sort_order=int(m.get("sort_order") or 0),
                        )
                        for m in (target.members_json or [])
                        if isinstance(m, dict) and m.get("agent_uid")
                    ] + add_existing
                    update_kwargs["members"] = merged_existing
                if add_recruits:
                    update_kwargs["recruit_members"] = add_recruits

            if sop_steps is not None:
                update_kwargs["sop_steps"] = [
                    TeamSopStepIn(
                        title=str(s.get("title") or f"阶段 {idx + 1}").strip(),
                        agent_uid=str(s.get("agent_uid") or "").strip() or None,
                        member_ref=str(s.get("member_name_or_code") or s.get("member_ref") or "").strip() or None,
                        instruction=str(s.get("instruction") or "").strip(),
                        require_confirmation=bool(s.get("require_confirmation", False)),
                    )
                    for idx, s in enumerate(sop_steps)
                    if isinstance(s, dict)
                ]

            team_service = _get_team_service()
            detail, recruited = await team_service.update_team(db, target.team_uid, AgentTeamUpdateIn(**update_kwargs), actor=actor)
            return {
                "ok": True,
                "action": "updated",
                "recruited_count": len(recruited),
                "team": _compact_team_card(detail),
                "manage_url": "/teams",
            }
    except Exception as exc:
        return {"ok": False, "error": _format_error(exc)}


async def execute_delete_agent_team_tool(
    *,
    owner_id: int | None,
    team_uid_or_name: str,
) -> dict[str, Any]:
    """删除指定智能体团队（保留底层专家 AgentProfile）。"""
    try:
        async with AsyncSessionLocal() as db:
            actor = await _load_actor_or_error(db, owner_id)
            target = await _resolve_team_for_actor(db, actor, team_uid_or_name)
            team_service = _get_team_service()
            summary = await team_service.delete_team(db, target.team_uid, actor=actor)
            return {"ok": True, "action": "deleted", "team": summary, "manage_url": "/teams"}
    except Exception as exc:
        return {"ok": False, "error": _format_error(exc)}


async def execute_activate_team_template_tool(
    *,
    owner_id: int | None,
    session_uid: str | None = None,
    template_ref: str,
    custom_name: str | None = None,
    clone_as_mine: bool = False,
    bind_current_session: bool = True,
) -> dict[str, Any]:
    """激活一个内置团队模板（可直接绑定当前会话，或克隆为个人可定制副本后激活）。"""
    try:
        async with AsyncSessionLocal() as db:
            actor = await _load_actor_or_error(db, owner_id)
            target = await _resolve_team_for_actor(db, actor, template_ref)
            team_service = _get_team_service()
            if clone_as_mine or custom_name:
                detail = await team_service.clone_team(db, target.team_uid, actor=actor, name=custom_name)
            else:
                detail = await team_service.get_team_detail(db, target.team_uid, actor=actor)
            bound = False
            if bind_current_session and session_uid:
                bound = await _bind_session_to_team(
                    db,
                    session_uid=session_uid,
                    owner_id=actor.id,
                    team_uid=detail["team_uid"],
                    coordinator_agent_uid=detail["coordinator_agent_uid"],
                )
            return {
                "ok": True,
                "action": "activated",
                "bound_to_current_session": bound,
                "team": _compact_team_card(detail),
                "manage_url": "/teams",
            }
    except Exception as exc:
        return {"ok": False, "error": _format_error(exc)}
