# @Time    : 2026-12-16 20:05:00
# @Author  : yangyuexiong
# @File    : team_service.py

import re
from typing import Any

import shortuuid
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.enums import (
    AgentVisibility,
    PromptMergeStrategy,
    TeamCollaborationMode,
    TeamMemberRoleKind,
)
from app.core.permissions import is_platform_admin
from app.db.pagination import DEFAULT_PAGE, DEFAULT_PAGE_SIZE, build_page_result, paginate_scalars
from app.models.admin import Admin
from app.models.agents.agent_profile import AgentProfile
from app.models.base import build_deleted_code
from app.models.knowledge.agent_kb_binding import AgentKbBinding
from app.models.knowledge.knowledge_base import KnowledgeBase
from app.models.llm.model_config import ModelConfig
from app.models.skills.agent_skill_binding import AgentSkillBinding
from app.models.skills.skill_definition import SkillDefinition
from app.models.teams.agent_team import AgentTeam
from app.models.tools.agent_tool_binding import AgentToolBinding
from app.models.tools.tool_definition import ToolDefinition
from app.schemas.teams.team import (
    AgentTeamCreateIn,
    AgentTeamUpdateIn,
    RecruitMemberSpecIn,
    TeamMemberSpecIn,
    TeamSopStepIn,
)
from app.services.agents.agent_service import assert_can_use_agent, assert_can_use_model
from app.services.system.seed_service import DEFAULT_COORDINATOR_UID, DEFAULT_RUNTIME_SETTINGS

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9_]+")


def assert_can_use_team(team: AgentTeam, actor: Admin | None) -> None:
    """校验当前用户是否有权查看或在会话中使用指定智能体团队。"""
    if actor is None or is_platform_admin(actor):
        return
    if team.is_builtin or team.visibility in {AgentVisibility.WORKSPACE, AgentVisibility.PUBLIC, "workspace", "public"}:
        return
    if team.owner_id is not None and int(team.owner_id) == int(actor.id):
        return
    raise CustomException(status_code=403, detail="无权使用该私有智能体团队", custom_code=403)


def can_manage_team(team: AgentTeam, actor: Admin | None) -> bool:
    """判断当前用户是否拥有编辑或删除该团队的权限（内置模板仅管理员可编辑/删除，普通用户可克隆）。"""
    if actor is None or is_platform_admin(actor):
        return True
    if team.is_builtin:
        return False
    return team.owner_id is not None and int(team.owner_id) == int(actor.id)


def assert_can_manage_team(team: AgentTeam, actor: Admin | None) -> None:
    """断言当前用户有权修改或删除目标团队。"""
    if not can_manage_team(team, actor):
        detail = "内置团队模板仅管理员可修改或删除，请先克隆为个人团队后再编辑" if team.is_builtin else "无权修改或删除他人的智能体团队"
        raise CustomException(status_code=403, detail=detail, custom_code=403)


def _slugify_code(raw: str | None, *, prefix: str = "team") -> str:
    """将任意中英文名称转为合法小写下划线编码。"""
    cleaned = _SLUG_CLEAN_RE.sub("_", (raw or "").strip().lower()).strip("_")
    if not cleaned:
        cleaned = f"{prefix}_{shortuuid.uuid()[:8].lower()}"
    return cleaned[:48]


async def _ensure_unique_team_code(db: AsyncSession, raw_code: str | None, fallback_name: str) -> str:
    base = _slugify_code(raw_code or fallback_name, prefix="team")
    candidate = base
    for _ in range(8):
        exists = (await db.execute(select(AgentTeam.id).where(AgentTeam.code == candidate))).scalars().first()
        if not exists:
            return candidate
        candidate = f"{base[:48]}_{shortuuid.uuid()[:6].lower()}"
    return f"team_{shortuuid.uuid()[:12].lower()}"


async def _ensure_unique_agent_code(db: AsyncSession, raw_code: str | None, fallback_name: str) -> str:
    base = _slugify_code(raw_code or fallback_name, prefix="expert")
    candidate = base
    for _ in range(8):
        exists = (await db.execute(select(AgentProfile.id).where(AgentProfile.code == candidate))).scalars().first()
        if not exists:
            return candidate
        candidate = f"{base[:48]}_{shortuuid.uuid()[:6].lower()}"
    return f"expert_{shortuuid.uuid()[:12].lower()}"


async def _resolve_default_model_uid(db: AsyncSession) -> str:
    model = (
        await db.execute(
            select(ModelConfig)
            .where(ModelConfig.is_deleted == 0, ModelConfig.is_enabled.is_(True))
            .order_by(ModelConfig.is_default.desc(), ModelConfig.id.asc())
        )
    ).scalars().first()
    return model.model_uid if model else "mdl_demo_multi_agent"


async def _resolve_coordinator_uid(db: AsyncSession, explicit_uid: str | None, actor: Admin | None) -> str:
    if explicit_uid and explicit_uid.strip():
        row = (
            await db.execute(
                select(AgentProfile).where(
                    AgentProfile.agent_uid == explicit_uid.strip(),
                    AgentProfile.is_deleted == 0,
                    AgentProfile.is_enabled.is_(True),
                )
            )
        ).scalars().first()
        if not row:
            raise CustomException(status_code=404, detail="指定的团队协调者 Agent 不存在或未启用", custom_code=10002)
        assert_can_use_agent(row, actor)
        return row.agent_uid

    default_row = (
        await db.execute(
            select(AgentProfile)
            .where(AgentProfile.is_deleted == 0, AgentProfile.is_enabled.is_(True))
            .order_by(AgentProfile.is_default.desc(), AgentProfile.id.asc())
        )
    ).scalars().first()
    return default_row.agent_uid if default_row else DEFAULT_COORDINATOR_UID


async def _filter_accessible_kb_uids(db: AsyncSession, kb_uids: list[str], actor: Admin | None) -> list[str]:
    clean = list(dict.fromkeys(str(u).strip() for u in (kb_uids or []) if str(u).strip()))
    if not clean:
        return []
    rows = (
        await db.execute(
            select(KnowledgeBase).where(
                KnowledgeBase.kb_uid.in_(clean),
                KnowledgeBase.is_deleted == 0,
                KnowledgeBase.is_enabled.is_(True),
            )
        )
    ).scalars().all()
    allowed: set[str] = set()
    for row in rows:
        if actor is None or is_platform_admin(actor):
            allowed.add(row.kb_uid)
        elif row.owner_id is None or int(row.owner_id) == int(actor.id) or getattr(row, "visibility", "private") in {"workspace", "public"}:
            allowed.add(row.kb_uid)
    return [u for u in clean if u in allowed]


async def _filter_accessible_skill_uids(db: AsyncSession, skill_uids: list[str], actor: Admin | None) -> list[str]:
    clean = list(dict.fromkeys(str(u).strip() for u in (skill_uids or []) if str(u).strip()))
    if not clean:
        return []
    rows = (
        await db.execute(
            select(SkillDefinition).where(
                SkillDefinition.skill_uid.in_(clean),
                SkillDefinition.is_deleted == 0,
                SkillDefinition.is_enabled.is_(True),
            )
        )
    ).scalars().all()
    allowed: set[str] = set()
    for row in rows:
        if actor is None or is_platform_admin(actor):
            allowed.add(row.skill_uid)
        elif row.owner_id is None or int(row.owner_id) == int(actor.id) or getattr(row, "visibility", "private") in {"workspace", "public"}:
            allowed.add(row.skill_uid)
    return [u for u in clean if u in allowed]


async def _filter_accessible_tool_uids(db: AsyncSession, tool_uids: list[str], actor: Admin | None) -> list[str]:
    clean = list(dict.fromkeys(str(u).strip() for u in (tool_uids or []) if str(u).strip()))
    if not clean:
        return []
    rows = (
        await db.execute(
            select(ToolDefinition).where(
                ToolDefinition.tool_uid.in_(clean),
                ToolDefinition.is_deleted == 0,
                ToolDefinition.is_enabled.is_(True),
            )
        )
    ).scalars().all()
    allowed: set[str] = set()
    for row in rows:
        if actor is None or is_platform_admin(actor):
            allowed.add(row.tool_uid)
        elif row.owner_id is None or int(row.owner_id) == int(actor.id):
            allowed.add(row.tool_uid)
    return [u for u in clean if u in allowed]


async def _recruit_specialist_agent(
    db: AsyncSession,
    spec: RecruitMemberSpecIn,
    *,
    actor: Admin | None,
    visibility: str,
    fallback_model_uid: str,
) -> AgentProfile:
    """招兵买马：创建新的专属子 Agent 并绑定指定的能力资产。"""
    model_uid = fallback_model_uid
    if spec.model_uid and spec.model_uid.strip():
        await assert_can_use_model(db, spec.model_uid.strip(), actor)
        m_row = (
            await db.execute(
                select(ModelConfig).where(
                    ModelConfig.model_uid == spec.model_uid.strip(),
                    ModelConfig.is_deleted == 0,
                    ModelConfig.is_enabled.is_(True),
                )
            )
        ).scalars().first()
        if m_row:
            model_uid = m_row.model_uid

    role_title = (spec.role_title or spec.name).strip()
    description = (spec.description or spec.responsibility or f"专职负责「{role_title}」的专业子 Agent").strip()[:512]
    is_reviewer = spec.role_kind == TeamMemberRoleKind.REVIEWER
    default_prompt = (
        f"你是团队中的「{role_title}」（质检审核官）。"
        f"职责：{spec.responsibility or description}。"
        "请严格核对事实依据、数据口径一致性、逻辑完整性与潜在幻觉，明确给出 PASS 或 REJECT 审核结论及具体修订清单。"
        if is_reviewer
        else f"你是团队中的「{role_title}」专家。职责：{spec.responsibility or description}。"
        "请聚焦自身专业职责，交付结构化、可落地的高质量结论或命名产物。"
    )
    system_prompt = (spec.system_prompt or "").strip() or default_prompt
    code = await _ensure_unique_agent_code(db, spec.code, spec.name)
    agent_uid = f"agt_{shortuuid.uuid()[:16]}"

    tags = list(dict.fromkeys([t for t in (spec.tags or []) if t] + (["质检审核", "团队专家"] if is_reviewer else ["团队专家"])))
    agent = AgentProfile(
        agent_uid=agent_uid,
        code=code,
        name=spec.name.strip(),
        description=description,
        tags_json=tags,
        is_default=False,
        visibility=visibility,
        is_enabled=True,
        config_version=1,
        model_uid=model_uid,
        system_prompt=system_prompt,
        prompt_merge_strategy=PromptMergeStrategy.APPEND_HARNESS,
        runtime_settings_json=dict(DEFAULT_RUNTIME_SETTINGS),
        owner_id=actor.id if actor else None,
    )
    db.add(agent)
    await db.flush()

    kb_uids = await _filter_accessible_kb_uids(db, spec.kb_uids, actor)
    for idx, kb_uid in enumerate(kb_uids):
        db.add(AgentKbBinding(agent_uid=agent.agent_uid, kb_uid=kb_uid, priority=idx, is_enabled=True))

    skill_uids = await _filter_accessible_skill_uids(db, spec.skill_uids, actor)
    for idx, sk_uid in enumerate(skill_uids):
        db.add(AgentSkillBinding(agent_uid=agent.agent_uid, skill_uid=sk_uid, sort_order=idx, is_enabled=True))

    tool_uids = await _filter_accessible_tool_uids(db, spec.tool_uids, actor)
    for idx, t_uid in enumerate(tool_uids):
        db.add(AgentToolBinding(agent_uid=agent.agent_uid, tool_uid=t_uid, sort_order=idx, is_enabled=True))

    await db.flush()
    return agent


def _resolve_member_ref(ref: str | None, members: list[dict[str, Any]], agent_map: dict[str, AgentProfile]) -> str | None:
    """根据 agent_uid / code / name / role_title 解析成员 Agent UID。"""
    clean = (ref or "").strip().lstrip("@")
    if not clean:
        return None
    lowered = clean.lower()
    for m in members:
        uid = str(m.get("agent_uid") or "")
        ag = agent_map.get(uid)
        candidates = {
            uid.lower(),
            str(m.get("role_title") or "").strip().lower(),
            (ag.code or "").strip().lower() if ag else "",
            (ag.name or "").strip().lower() if ag else "",
        }
        if lowered in candidates:
            return uid
    for m in members:
        uid = str(m.get("agent_uid") or "")
        ag = agent_map.get(uid)
        haystack = " ".join(
            [
                str(m.get("role_title") or ""),
                ag.name if ag else "",
                ag.code if ag else "",
            ]
        ).lower()
        if lowered in haystack:
            return uid
    return None


async def _normalize_members_and_recruits(
    db: AsyncSession,
    *,
    existing_specs: list[TeamMemberSpecIn],
    recruit_specs: list[RecruitMemberSpecIn],
    coordinator_uid: str,
    visibility: str,
    actor: Admin | None,
) -> tuple[list[dict[str, Any]], dict[str, AgentProfile], list[dict[str, Any]]]:
    """校验已有成员并执行同步招新，返回 (normalized_members, agent_map, recruited_summary)。"""
    normalized: list[dict[str, Any]] = []
    agent_map: dict[str, AgentProfile] = {}
    recruited_summary: list[dict[str, Any]] = []
    seen_uids: set[str] = set()

    if existing_specs:
        req_uids = [s.agent_uid.strip() for s in existing_specs if s.agent_uid.strip()]
        rows = (
            await db.execute(
                select(AgentProfile).where(
                    AgentProfile.agent_uid.in_(req_uids),
                    AgentProfile.is_deleted == 0,
                    AgentProfile.is_enabled.is_(True),
                )
            )
        ).scalars().all()
        by_uid = {r.agent_uid: r for r in rows}
        for idx, spec in enumerate(existing_specs):
            uid = spec.agent_uid.strip()
            ag = by_uid.get(uid)
            if not ag:
                raise CustomException(status_code=404, detail=f"团队成员 Agent 不存在或未启用: {uid}", custom_code=10002)
            assert_can_use_agent(ag, actor)
            if uid == coordinator_uid or uid in seen_uids:
                continue
            seen_uids.add(uid)
            agent_map[uid] = ag
            normalized.append(
                {
                    "agent_uid": uid,
                    "role_title": (spec.role_title or ag.name).strip(),
                    "role_kind": spec.role_kind.value,
                    "responsibility": (spec.responsibility or ag.description or "").strip()[:512],
                    "sort_order": spec.sort_order if spec.sort_order else idx,
                }
            )

    if recruit_specs:
        fallback_model_uid = await _resolve_default_model_uid(db)
        base_order = len(normalized)
        for offset, rec in enumerate(recruit_specs):
            created = await _recruit_specialist_agent(
                db,
                rec,
                actor=actor,
                visibility=visibility,
                fallback_model_uid=fallback_model_uid,
            )
            seen_uids.add(created.agent_uid)
            agent_map[created.agent_uid] = created
            role_title = (rec.role_title or created.name).strip()
            normalized.append(
                {
                    "agent_uid": created.agent_uid,
                    "role_title": role_title,
                    "role_kind": rec.role_kind.value,
                    "responsibility": (rec.responsibility or created.description or "").strip()[:512],
                    "sort_order": base_order + offset,
                }
            )
            recruited_summary.append(
                {
                    "agent_uid": created.agent_uid,
                    "code": created.code,
                    "name": created.name,
                    "role_title": role_title,
                    "role_kind": rec.role_kind.value,
                }
            )

    normalized.sort(key=lambda item: int(item.get("sort_order") or 0))
    for i, item in enumerate(normalized):
        item["sort_order"] = i
    return normalized, agent_map, recruited_summary


def _normalize_sop_steps(
    sop_specs: list[TeamSopStepIn],
    members: list[dict[str, Any]],
    agent_map: dict[str, AgentProfile],
) -> list[dict[str, Any]]:
    """规范化并解析 SOP 阶段列表。"""
    steps: list[dict[str, Any]] = []
    for idx, step in enumerate(sop_specs or []):
        resolved_uid = None
        if step.agent_uid and step.agent_uid.strip() in agent_map:
            resolved_uid = step.agent_uid.strip()
        elif step.member_ref:
            resolved_uid = _resolve_member_ref(step.member_ref, members, agent_map)
        elif step.agent_uid:
            resolved_uid = _resolve_member_ref(step.agent_uid, members, agent_map)
        if not resolved_uid and members:
            resolved_uid = members[min(idx, len(members) - 1)]["agent_uid"]
        steps.append(
            {
                "step_id": (step.step_id or f"step_{idx + 1}").strip()[:64],
                "title": step.title.strip(),
                "agent_uid": resolved_uid or "",
                "instruction": (step.instruction or "").strip()[:2000],
                "require_confirmation": bool(step.require_confirmation),
            }
        )
    return steps


async def _load_enrichment_maps(
    db: AsyncSession,
    teams: list[AgentTeam],
) -> tuple[dict[str, AgentProfile], dict[str, KnowledgeBase], dict[str, SkillDefinition]]:
    agent_uids: set[str] = set()
    kb_uids: set[str] = set()
    skill_uids: set[str] = set()
    for t in teams:
        if t.coordinator_agent_uid:
            agent_uids.add(t.coordinator_agent_uid)
        if t.reviewer_agent_uid:
            agent_uids.add(t.reviewer_agent_uid)
        for m in t.members_json or []:
            if isinstance(m, dict) and m.get("agent_uid"):
                agent_uids.add(str(m["agent_uid"]))
        for s in t.sop_steps_json or []:
            if isinstance(s, dict) and s.get("agent_uid"):
                agent_uids.add(str(s["agent_uid"]))
        for ku in t.shared_kb_uids_json or []:
            if ku:
                kb_uids.add(str(ku))
        for su in t.shared_skill_uids_json or []:
            if su:
                skill_uids.add(str(su))

    agent_map: dict[str, AgentProfile] = {}
    if agent_uids:
        rows = (
            await db.execute(select(AgentProfile).where(AgentProfile.agent_uid.in_(agent_uids), AgentProfile.is_deleted == 0))
        ).scalars().all()
        agent_map = {r.agent_uid: r for r in rows}

    kb_map: dict[str, KnowledgeBase] = {}
    if kb_uids:
        rows = (
            await db.execute(select(KnowledgeBase).where(KnowledgeBase.kb_uid.in_(kb_uids), KnowledgeBase.is_deleted == 0))
        ).scalars().all()
        kb_map = {r.kb_uid: r for r in rows}

    skill_map: dict[str, SkillDefinition] = {}
    if skill_uids:
        rows = (
            await db.execute(select(SkillDefinition).where(SkillDefinition.skill_uid.in_(skill_uids), SkillDefinition.is_deleted == 0))
        ).scalars().all()
        skill_map = {r.skill_uid: r for r in rows}

    return agent_map, kb_map, skill_map


def _serialize_team(
    team: AgentTeam,
    *,
    agent_map: dict[str, AgentProfile],
    kb_map: dict[str, KnowledgeBase],
    skill_map: dict[str, SkillDefinition],
    actor: Admin | None,
) -> dict[str, Any]:
    coord = agent_map.get(team.coordinator_agent_uid)
    reviewer = agent_map.get(team.reviewer_agent_uid) if team.reviewer_agent_uid else None

    members_out: list[dict[str, Any]] = []
    for idx, m in enumerate(team.members_json or []):
        if not isinstance(m, dict):
            continue
        uid = str(m.get("agent_uid") or "")
        ag = agent_map.get(uid)
        members_out.append(
            {
                "agent_uid": uid,
                "code": ag.code if ag else uid,
                "name": ag.name if ag else uid,
                "is_available": bool(ag and ag.is_enabled),
                "tags": list(ag.tags_json or []) if ag else [],
                "role_title": str(m.get("role_title") or (ag.name if ag else uid)),
                "role_kind": str(m.get("role_kind") or TeamMemberRoleKind.SPECIALIST.value),
                "responsibility": str(m.get("responsibility") or (ag.description if ag else "") or ""),
                "sort_order": int(m.get("sort_order") if m.get("sort_order") is not None else idx),
            }
        )

    sop_steps_out: list[dict[str, Any]] = []
    for idx, s in enumerate(team.sop_steps_json or []):
        if not isinstance(s, dict):
            continue
        uid = str(s.get("agent_uid") or "")
        ag = agent_map.get(uid)
        sop_steps_out.append(
            {
                "step_id": str(s.get("step_id") or f"step_{idx + 1}"),
                "title": str(s.get("title") or f"阶段 {idx + 1}"),
                "agent_uid": uid,
                "agent_code": ag.code if ag else uid,
                "agent_name": ag.name if ag else uid,
                "instruction": str(s.get("instruction") or ""),
                "require_confirmation": bool(s.get("require_confirmation", False)),
            }
        )

    shared_kbs = [
        {"kb_uid": ku, "code": kb_map[ku].code, "name": kb_map[ku].name}
        for ku in (team.shared_kb_uids_json or [])
        if ku in kb_map
    ]
    shared_skills = [
        {"skill_uid": su, "code": skill_map[su].code, "name": skill_map[su].name}
        for su in (team.shared_skill_uids_json or [])
        if su in skill_map
    ]

    return {
        "team_uid": team.team_uid,
        "code": team.code,
        "name": team.name,
        "description": team.description or "",
        "avatar_icon": team.avatar_icon,
        "tags": list(team.tags_json or []),
        "visibility": team.visibility,
        "is_builtin": bool(team.is_builtin),
        "is_enabled": bool(team.is_enabled),
        "coordinator_agent_uid": team.coordinator_agent_uid,
        "coordinator_agent_name": coord.name if coord else team.coordinator_agent_uid,
        "coordinator_agent_code": coord.code if coord else team.coordinator_agent_uid,
        "collaboration_mode": team.collaboration_mode,
        "members": members_out,
        "member_count": len(members_out),
        "sop_steps": sop_steps_out,
        "reviewer_agent_uid": team.reviewer_agent_uid,
        "reviewer_agent_name": reviewer.name if reviewer else None,
        "reviewer_agent_code": reviewer.code if reviewer else None,
        "max_review_rounds": int(team.max_review_rounds if team.max_review_rounds is not None else 1),
        "shared_kb_uids": list(team.shared_kb_uids_json or []),
        "shared_kbs": shared_kbs,
        "shared_skill_uids": list(team.shared_skill_uids_json or []),
        "shared_skills": shared_skills,
        "shared_instructions": team.shared_instructions or "",
        "owner_id": team.owner_id,
        "can_edit": can_manage_team(team, actor),
        "create_time": team.create_time.strftime("%Y-%m-%d %H:%M:%S") if team.create_time else None,
        "update_time": team.update_time.strftime("%Y-%m-%d %H:%M:%S") if team.update_time else None,
    }


async def list_teams(
    db: AsyncSession,
    *,
    actor: Admin | None,
    q: str | None = None,
    collaboration_mode: str | None = None,
    page: int = DEFAULT_PAGE,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> dict[str, Any]:
    """分页查询当前用户可见的智能体团队列表。"""
    stmt = select(AgentTeam).where(AgentTeam.is_deleted == 0)
    if actor is not None and not is_platform_admin(actor):
        stmt = stmt.where(
            or_(
                AgentTeam.owner_id == actor.id,
                AgentTeam.is_builtin.is_(True),
                AgentTeam.visibility.in_([AgentVisibility.WORKSPACE, AgentVisibility.PUBLIC]),
            )
        )
    if collaboration_mode and collaboration_mode.strip():
        stmt = stmt.where(AgentTeam.collaboration_mode == collaboration_mode.strip())
    kw = (q or "").strip()
    if kw:
        pattern = f"%{kw}%"
        stmt = stmt.where(
            or_(
                AgentTeam.name.ilike(pattern),
                AgentTeam.description.ilike(pattern),
                AgentTeam.code.ilike(pattern),
            )
        )
    stmt = stmt.order_by(AgentTeam.is_builtin.desc(), AgentTeam.update_time.desc(), AgentTeam.id.desc())
    rows, total, safe_page, safe_size = await paginate_scalars(db, stmt, page=page, page_size=page_size)
    agent_map, kb_map, skill_map = await _load_enrichment_maps(db, rows)
    items = [_serialize_team(r, agent_map=agent_map, kb_map=kb_map, skill_map=skill_map, actor=actor) for r in rows]
    return build_page_result(items, total=total, page=safe_page, page_size=safe_size)


async def get_team_detail(db: AsyncSession, team_uid: str, *, actor: Admin | None) -> dict[str, Any]:
    """查询单个智能体团队详情。"""
    row = (await db.execute(select(AgentTeam).where(AgentTeam.team_uid == team_uid, AgentTeam.is_deleted == 0))).scalars().first()
    if not row:
        raise CustomException(status_code=404, detail="智能体团队不存在", custom_code=10002)
    assert_can_use_team(row, actor)
    agent_map, kb_map, skill_map = await _load_enrichment_maps(db, [row])
    return _serialize_team(row, agent_map=agent_map, kb_map=kb_map, skill_map=skill_map, actor=actor)


async def create_team(
    db: AsyncSession,
    payload: AgentTeamCreateIn,
    actor: Admin | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """创建智能体团队（支持同步招募新建专家），返回 (team_detail, recruited_agents)。"""
    coordinator_uid = await _resolve_coordinator_uid(db, payload.coordinator_agent_uid, actor)
    visibility = payload.visibility.value
    members, agent_map, recruited_summary = await _normalize_members_and_recruits(
        db,
        existing_specs=payload.members,
        recruit_specs=payload.recruit_members,
        coordinator_uid=coordinator_uid,
        visibility=visibility,
        actor=actor,
    )
    sop_steps = _normalize_sop_steps(payload.sop_steps, members, agent_map)

    reviewer_uid: str | None = None
    if payload.reviewer_agent_uid and payload.reviewer_agent_uid.strip():
        r_uid = payload.reviewer_agent_uid.strip()
        if r_uid in agent_map:
            reviewer_uid = r_uid
        else:
            r_row = (
                await db.execute(
                    select(AgentProfile).where(
                        AgentProfile.agent_uid == r_uid,
                        AgentProfile.is_deleted == 0,
                        AgentProfile.is_enabled.is_(True),
                    )
                )
            ).scalars().first()
            if not r_row:
                raise CustomException(status_code=404, detail="指定的质检审核官 Agent 不存在或未启用", custom_code=10002)
            assert_can_use_agent(r_row, actor)
            reviewer_uid = r_row.agent_uid
            agent_map[r_row.agent_uid] = r_row
    elif payload.reviewer_member_ref:
        reviewer_uid = _resolve_member_ref(payload.reviewer_member_ref, members, agent_map)

    if not reviewer_uid and payload.collaboration_mode == TeamCollaborationMode.PARALLEL_REVIEW:
        for m in members:
            if m.get("role_kind") == TeamMemberRoleKind.REVIEWER.value:
                reviewer_uid = m["agent_uid"]
                break

    if reviewer_uid and not any(m["agent_uid"] == reviewer_uid for m in members) and reviewer_uid != coordinator_uid:
        r_ag = agent_map.get(reviewer_uid)
        members.append(
            {
                "agent_uid": reviewer_uid,
                "role_title": r_ag.name if r_ag else "质检审核官",
                "role_kind": TeamMemberRoleKind.REVIEWER.value,
                "responsibility": (r_ag.description if r_ag else "") or "负责最终结果核验与质量把关",
                "sort_order": len(members),
            }
        )

    shared_kb_uids = await _filter_accessible_kb_uids(db, payload.shared_kb_uids, actor)
    shared_skill_uids = await _filter_accessible_skill_uids(db, payload.shared_skill_uids, actor)
    code = await _ensure_unique_team_code(db, payload.code, payload.name)

    team = AgentTeam(
        team_uid=f"team_{shortuuid.uuid()[:16]}",
        code=code,
        name=payload.name.strip(),
        description=(payload.description or "").strip()[:512],
        avatar_icon=(payload.avatar_icon or "").strip()[:64] or None,
        tags_json=list(dict.fromkeys(payload.tags or [])),
        visibility=visibility,
        is_builtin=False,
        is_enabled=bool(payload.is_enabled),
        coordinator_agent_uid=coordinator_uid,
        collaboration_mode=payload.collaboration_mode.value,
        members_json=members,
        sop_steps_json=sop_steps,
        reviewer_agent_uid=reviewer_uid,
        max_review_rounds=int(payload.max_review_rounds),
        shared_kb_uids_json=shared_kb_uids,
        shared_skill_uids_json=shared_skill_uids,
        shared_instructions=(payload.shared_instructions or "").strip(),
        owner_id=actor.id if actor else None,
    )
    db.add(team)
    await db.commit()
    await db.refresh(team)

    e_agents, e_kbs, e_skills = await _load_enrichment_maps(db, [team])
    detail = _serialize_team(team, agent_map=e_agents, kb_map=e_kbs, skill_map=e_skills, actor=actor)
    return detail, recruited_summary


async def update_team(
    db: AsyncSession,
    team_uid: str,
    payload: AgentTeamUpdateIn,
    actor: Admin | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """更新智能体团队配置（支持追加招新专家与切换协作模式）。"""
    row = (await db.execute(select(AgentTeam).where(AgentTeam.team_uid == team_uid, AgentTeam.is_deleted == 0))).scalars().first()
    if not row:
        raise CustomException(status_code=404, detail="智能体团队不存在", custom_code=10002)
    assert_can_manage_team(row, actor)

    fields = payload.model_fields_set
    if "name" in fields and payload.name is not None:
        row.name = payload.name.strip()
    if "description" in fields and payload.description is not None:
        row.description = payload.description.strip()[:512]
    if "avatar_icon" in fields:
        row.avatar_icon = (payload.avatar_icon or "").strip()[:64] or None
    if "tags" in fields and payload.tags is not None:
        row.tags_json = list(dict.fromkeys(str(t).strip() for t in payload.tags if str(t).strip()))
    if "visibility" in fields and payload.visibility is not None:
        row.visibility = payload.visibility.value
    if "is_enabled" in fields and payload.is_enabled is not None:
        row.is_enabled = bool(payload.is_enabled)
    if "coordinator_agent_uid" in fields and payload.coordinator_agent_uid:
        row.coordinator_agent_uid = await _resolve_coordinator_uid(db, payload.coordinator_agent_uid, actor)
    if "collaboration_mode" in fields and payload.collaboration_mode is not None:
        row.collaboration_mode = payload.collaboration_mode.value
    if "max_review_rounds" in fields and payload.max_review_rounds is not None:
        row.max_review_rounds = int(payload.max_review_rounds)
    if "shared_kb_uids" in fields and payload.shared_kb_uids is not None:
        row.shared_kb_uids_json = await _filter_accessible_kb_uids(db, payload.shared_kb_uids, actor)
    if "shared_skill_uids" in fields and payload.shared_skill_uids is not None:
        row.shared_skill_uids_json = await _filter_accessible_skill_uids(db, payload.shared_skill_uids, actor)
    if "shared_instructions" in fields and payload.shared_instructions is not None:
        row.shared_instructions = payload.shared_instructions.strip()

    recruited_summary: list[dict[str, Any]] = []
    existing_agent_map, _, _ = await _load_enrichment_maps(db, [row])
    current_members: list[dict[str, Any]] = list(row.members_json or [])

    if "members" in fields and payload.members is not None:
        members, agent_map, recruited_summary = await _normalize_members_and_recruits(
            db,
            existing_specs=payload.members,
            recruit_specs=payload.recruit_members or [],
            coordinator_uid=row.coordinator_agent_uid,
            visibility=row.visibility,
            actor=actor,
        )
        row.members_json = members
        current_members = members
        existing_agent_map.update(agent_map)
    elif payload.recruit_members:
        existing_specs = [
            TeamMemberSpecIn(
                agent_uid=str(m["agent_uid"]),
                role_title=str(m.get("role_title") or ""),
                role_kind=TeamMemberRoleKind(m.get("role_kind") or TeamMemberRoleKind.SPECIALIST.value),
                responsibility=str(m.get("responsibility") or ""),
                sort_order=int(m.get("sort_order") or 0),
            )
            for m in current_members
            if isinstance(m, dict) and m.get("agent_uid") and str(m["agent_uid"]) in existing_agent_map
        ]
        members, agent_map, recruited_summary = await _normalize_members_and_recruits(
            db,
            existing_specs=existing_specs,
            recruit_specs=payload.recruit_members,
            coordinator_uid=row.coordinator_agent_uid,
            visibility=row.visibility,
            actor=actor,
        )
        row.members_json = members
        current_members = members
        existing_agent_map.update(agent_map)

    if "sop_steps" in fields and payload.sop_steps is not None:
        row.sop_steps_json = _normalize_sop_steps(payload.sop_steps, current_members, existing_agent_map)

    if "reviewer_agent_uid" in fields:
        if payload.reviewer_agent_uid and payload.reviewer_agent_uid.strip():
            r_uid = payload.reviewer_agent_uid.strip()
            r_row = (
                await db.execute(
                    select(AgentProfile).where(
                        AgentProfile.agent_uid == r_uid,
                        AgentProfile.is_deleted == 0,
                        AgentProfile.is_enabled.is_(True),
                    )
                )
            ).scalars().first()
            if not r_row:
                raise CustomException(status_code=404, detail="指定的质检审核官 Agent 不存在或未启用", custom_code=10002)
            assert_can_use_agent(r_row, actor)
            row.reviewer_agent_uid = r_row.agent_uid
        else:
            row.reviewer_agent_uid = None
    elif payload.reviewer_member_ref:
        resolved_rev = _resolve_member_ref(payload.reviewer_member_ref, current_members, existing_agent_map)
        if resolved_rev:
            row.reviewer_agent_uid = resolved_rev

    if row.collaboration_mode == TeamCollaborationMode.PARALLEL_REVIEW.value and not row.reviewer_agent_uid:
        for m in current_members:
            if m.get("role_kind") == TeamMemberRoleKind.REVIEWER.value:
                row.reviewer_agent_uid = m["agent_uid"]
                break

    await db.commit()
    await db.refresh(row)
    e_agents, e_kbs, e_skills = await _load_enrichment_maps(db, [row])
    detail = _serialize_team(row, agent_map=e_agents, kb_map=e_kbs, skill_map=e_skills, actor=actor)
    return detail, recruited_summary


async def clone_team(
    db: AsyncSession,
    team_uid: str,
    actor: Admin | None,
    *,
    name: str | None = None,
    description: str | None = None,
) -> dict[str, Any]:
    """克隆内置模板或已有团队为当前用户的可编辑私有团队。"""
    source = (await db.execute(select(AgentTeam).where(AgentTeam.team_uid == team_uid, AgentTeam.is_deleted == 0))).scalars().first()
    if not source:
        raise CustomException(status_code=404, detail="源智能体团队不存在", custom_code=10002)
    assert_can_use_team(source, actor)

    new_name = (name or "").strip() or f"{source.name}（副本）"
    new_code = await _ensure_unique_team_code(db, f"{source.code}_copy", new_name)
    cloned = AgentTeam(
        team_uid=f"team_{shortuuid.uuid()[:16]}",
        code=new_code,
        name=new_name[:128],
        description=((description if description is not None else source.description) or "").strip()[:512],
        avatar_icon=source.avatar_icon,
        tags_json=list(source.tags_json or []),
        visibility=AgentVisibility.PRIVATE,
        is_builtin=False,
        is_enabled=True,
        coordinator_agent_uid=source.coordinator_agent_uid,
        collaboration_mode=source.collaboration_mode,
        members_json=[dict(m) for m in (source.members_json or []) if isinstance(m, dict)],
        sop_steps_json=[dict(s) for s in (source.sop_steps_json or []) if isinstance(s, dict)],
        reviewer_agent_uid=source.reviewer_agent_uid,
        max_review_rounds=int(source.max_review_rounds if source.max_review_rounds is not None else 1),
        shared_kb_uids_json=list(source.shared_kb_uids_json or []),
        shared_skill_uids_json=list(source.shared_skill_uids_json or []),
        shared_instructions=source.shared_instructions or "",
        owner_id=actor.id if actor else None,
    )
    db.add(cloned)
    await db.commit()
    await db.refresh(cloned)
    e_agents, e_kbs, e_skills = await _load_enrichment_maps(db, [cloned])
    return _serialize_team(cloned, agent_map=e_agents, kb_map=e_kbs, skill_map=e_skills, actor=actor)


async def delete_team(db: AsyncSession, team_uid: str, actor: Admin | None) -> dict[str, Any]:
    """逻辑删除智能体团队并释放唯一编码，保留底层专家 AgentProfile。"""
    row = (await db.execute(select(AgentTeam).where(AgentTeam.team_uid == team_uid, AgentTeam.is_deleted == 0))).scalars().first()
    if not row:
        raise CustomException(status_code=404, detail="智能体团队不存在", custom_code=10002)
    assert_can_manage_team(row, actor)
    summary = {"team_uid": row.team_uid, "name": row.name, "code": row.code}
    row.is_deleted = row.id
    row.is_enabled = False
    row.code = build_deleted_code(row.code, row.id)
    await db.commit()
    return summary


async def resolve_team_runtime_context(
    db: AsyncSession,
    team_uid: str | None,
    *,
    actor: Admin | None = None,
    tolerate_missing: bool = False,
) -> dict[str, Any] | None:
    """解析运行态所需的完整团队协作上下文（供 run_service 与 build_agent_config_snapshot 使用）。"""
    clean_uid = (team_uid or "").strip()
    if not clean_uid:
        return None
    team = (
        await db.execute(
            select(AgentTeam).where(
                AgentTeam.team_uid == clean_uid,
                AgentTeam.is_deleted == 0,
            )
        )
    ).scalars().first()
    if not team or not team.is_enabled:
        if tolerate_missing:
            return None
        raise CustomException(status_code=404, detail="指定的智能体团队不存在或已停用", custom_code=10002)
    assert_can_use_team(team, actor)

    agent_map, kb_map, skill_map = await _load_enrichment_maps(db, [team])
    coord = agent_map.get(team.coordinator_agent_uid)
    if coord and coord.is_enabled:
        effective_coord_uid = coord.agent_uid
    else:
        effective_coord_uid = await _resolve_coordinator_uid(db, None, actor)

    enriched_members: list[dict[str, Any]] = []
    member_agent_uids: list[str] = []
    for idx, m in enumerate(team.members_json or []):
        if not isinstance(m, dict):
            continue
        uid = str(m.get("agent_uid") or "")
        ag = agent_map.get(uid)
        if not ag or not ag.is_enabled or uid == effective_coord_uid:
            continue
        try:
            assert_can_use_agent(ag, actor)
        except CustomException:
            continue
        if uid not in member_agent_uids:
            member_agent_uids.append(uid)
        enriched_members.append(
            {
                "agent_uid": uid,
                "code": ag.code,
                "name": ag.name,
                "role_title": str(m.get("role_title") or ag.name),
                "role_kind": str(m.get("role_kind") or TeamMemberRoleKind.SPECIALIST.value),
                "responsibility": str(m.get("responsibility") or ag.description or ""),
                "sort_order": int(m.get("sort_order") if m.get("sort_order") is not None else idx),
            }
        )

    reviewer_uid: str | None = None
    reviewer_code: str | None = None
    reviewer_name: str | None = None
    if team.reviewer_agent_uid:
        rev_ag = agent_map.get(team.reviewer_agent_uid)
        if rev_ag and rev_ag.is_enabled and rev_ag.agent_uid != effective_coord_uid:
            try:
                assert_can_use_agent(rev_ag, actor)
                reviewer_uid = rev_ag.agent_uid
                reviewer_code = rev_ag.code
                reviewer_name = rev_ag.name
                if reviewer_uid not in member_agent_uids:
                    member_agent_uids.append(reviewer_uid)
            except CustomException:
                pass

    enriched_steps: list[dict[str, Any]] = []
    for idx, s in enumerate(team.sop_steps_json or []):
        if not isinstance(s, dict):
            continue
        uid = str(s.get("agent_uid") or "")
        ag = agent_map.get(uid)
        if not ag or not ag.is_enabled:
            continue
        enriched_steps.append(
            {
                "step_id": str(s.get("step_id") or f"step_{idx + 1}"),
                "title": str(s.get("title") or f"阶段 {idx + 1}"),
                "agent_uid": uid,
                "agent_code": ag.code,
                "agent_name": ag.name,
                "instruction": str(s.get("instruction") or ""),
                "require_confirmation": bool(s.get("require_confirmation", False)),
            }
        )

    shared_kb_uids = [
        ku
        for ku in (team.shared_kb_uids_json or [])
        if ku in kb_map
        and kb_map[ku].is_enabled
        and (
            kb_map[ku].owner_id is None
            or (team.owner_id is not None and int(kb_map[ku].owner_id) == int(team.owner_id))
        )
    ]
    shared_skill_uids = [
        su
        for su in (team.shared_skill_uids_json or [])
        if su in skill_map
        and skill_map[su].is_enabled
        and (
            skill_map[su].owner_id is None
            or (team.owner_id is not None and int(skill_map[su].owner_id) == int(team.owner_id))
        )
    ]

    return {
        "team_uid": team.team_uid,
        "code": team.code,
        "name": team.name,
        "description": team.description or "",
        "collaboration_mode": team.collaboration_mode,
        "coordinator_agent_uid": effective_coord_uid,
        "member_agent_uids": member_agent_uids,
        "members": enriched_members,
        "sop_steps": enriched_steps,
        "reviewer_agent_uid": reviewer_uid,
        "reviewer_agent_code": reviewer_code,
        "reviewer_agent_name": reviewer_name,
        "max_review_rounds": int(team.max_review_rounds if team.max_review_rounds is not None else 1),
        "shared_kb_uids": shared_kb_uids,
        "shared_skill_uids": shared_skill_uids,
        "shared_instructions": team.shared_instructions or "",
    }
