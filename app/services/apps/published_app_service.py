# @Time    : 2026-12-23 14:42:00
# @Author  : yangyuexiong
# @File    : published_app_service.py

"""业务轻应用发布门户服务：应用发布管理、Skill 表单推导、参数校验渲染、多租户隔离执行与个人历史记录。"""

from pathlib import Path
import re
from typing import Any

import shortuuid
from sqlalchemy import desc, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.core.enums import RunKind, RunTriggerType, ThinkingMode
from app.core.permissions import is_platform_admin
from app.db.pagination import build_page_result
from app.models.admin import Admin
from app.models.agents.agent_profile import AgentProfile
from app.models.apps.published_app import PublishedApp
from app.models.base import build_deleted_code
from app.models.knowledge.knowledge_base import KnowledgeBase
from app.models.llm.model_config import ModelConfig
from app.models.runs.agent_run import AgentRun
from app.models.runs.run_artifact import RunArtifact
from app.models.sessions.agent_session import AgentSession
from app.models.sessions.attachment import Attachment
from app.models.skills.skill_definition import SkillDefinition
from app.models.teams.agent_team import AgentTeam
from app.runtime.engine.text_sanitizer import sanitize_llm_output_text
from app.schemas.apps.published_app import PublishedAppCreateIn, PublishedAppRunIn, PublishedAppUpdateIn
from app.schemas.sessions.session import SessionCreateIn
from app.services.agents.agent_service import assert_can_use_agent, assert_can_use_model
from app.services.attachments.attachment_service import load_attachments_for_user
from app.services.resources.skill_package_service import load_skill_ypoint_config
from app.services.runs import run_service
from app.services.sessions import session_service
from app.services.teams.team_service import assert_can_use_team

_PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-zA-Z][a-zA-Z0-9_]*)\s*\}\}")
_VALID_KEY_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]{0,47}$")


def can_manage_published_app(app: PublishedApp, actor: Admin | None) -> bool:
    """判断当前用户是否有权编辑、启停或删除目标轻应用。"""
    if actor is None:
        return False
    return is_platform_admin(actor) or int(app.owner_id) == int(actor.id)


def assert_can_use_published_app(app: PublishedApp, actor: Admin) -> None:
    """校验当前用户是否有权查看并运行目标轻应用。"""
    if can_manage_published_app(app, actor):
        return
    if not app.is_enabled:
        raise CustomException(status_code=403, detail="该业务轻应用已停用", custom_code=403)
    if app.visibility not in {"workspace", "public"}:
        raise CustomException(status_code=403, detail="无权访问该私有业务轻应用", custom_code=403)


def _fmt_dt(dt) -> str | None:
    return dt.strftime("%Y-%m-%d %H:%M:%S") if dt else None


async def _find_app_by_ref(db: AsyncSession, app_ref: str) -> PublishedApp:
    clean_ref = (app_ref or "").strip()
    if not clean_ref:
        raise CustomException(status_code=404, detail="轻应用不存在", custom_code=404)
    row = (
        await db.execute(
            select(PublishedApp).where(
                or_(PublishedApp.app_uid == clean_ref, PublishedApp.code == clean_ref.lower()),
                PublishedApp.is_deleted == 0,
            )
        )
    ).scalars().first()
    if not row:
        raise CustomException(status_code=404, detail=f"未找到轻应用 {clean_ref}", custom_code=404)
    return row


async def _validate_publisher_bindings(
    db: AsyncSession,
    *,
    target_type: str,
    agent_uid: str | None,
    team_uid: str | None,
    skill_uids: list[str],
    kb_uids: list[str],
    model_uid: str | None,
    actor: Admin,
) -> tuple[str | None, str | None, list[str], list[str], str | None]:
    """严格校验发布者本人对所封装的 Agent / Team / Skill / KB / Model 均具备合法使用权限。"""
    resolved_agent_uid: str | None = None
    resolved_team_uid: str | None = None

    if target_type == "team":
        if not team_uid or not team_uid.strip():
            raise CustomException(status_code=400, detail="封装类型为智能体团队时必须选择一个团队", custom_code=400)
        tm = (
            await db.execute(
                select(AgentTeam).where(AgentTeam.team_uid == team_uid.strip(), AgentTeam.is_deleted == 0)
            )
        ).scalars().first()
        if not tm:
            raise CustomException(status_code=404, detail=f"未找到智能体团队 {team_uid}", custom_code=404)
        assert_can_use_team(tm, actor)
        resolved_team_uid = tm.team_uid
        resolved_agent_uid = tm.coordinator_agent_uid
    elif agent_uid and agent_uid.strip():
        ag = (
            await db.execute(
                select(AgentProfile).where(AgentProfile.agent_uid == agent_uid.strip(), AgentProfile.is_deleted == 0)
            )
        ).scalars().first()
        if not ag:
            raise CustomException(status_code=404, detail=f"未找到绑定 Agent {agent_uid}", custom_code=404)
        assert_can_use_agent(ag, actor)
        resolved_agent_uid = ag.agent_uid

    resolved_model_uid: str | None = None
    if model_uid and model_uid.strip():
        mdl = (
            await db.execute(
                select(ModelConfig).where(ModelConfig.model_uid == model_uid.strip(), ModelConfig.is_deleted == 0)
            )
        ).scalars().first()
        if not mdl:
            raise CustomException(status_code=404, detail=f"未找到指定模型 {model_uid}", custom_code=404)
        await assert_can_use_model(db, mdl.model_uid, actor)
        resolved_model_uid = mdl.model_uid

    clean_skills: list[str] = []
    dedup_skills = list(dict.fromkeys([str(s).strip() for s in (skill_uids or []) if str(s).strip()]))
    if dedup_skills:
        sk_rows = (
            await db.execute(
                select(SkillDefinition).where(
                    SkillDefinition.skill_uid.in_(dedup_skills),
                    SkillDefinition.is_deleted == 0,
                )
            )
        ).scalars().all()
        sk_map = {s.skill_uid: s for s in sk_rows}
        for su in dedup_skills:
            sk = sk_map.get(su)
            if not sk:
                raise CustomException(status_code=404, detail=f"未找到技能 {su}", custom_code=404)
            if not is_platform_admin(actor) and sk.owner_id is not None and int(sk.owner_id) != int(actor.id):
                raise CustomException(status_code=403, detail=f"无权封装他人私有技能：{sk.name}", custom_code=403)
            clean_skills.append(sk.skill_uid)

    if target_type == "skill" and not clean_skills:
        raise CustomException(status_code=400, detail="封装类型为专项技能时必须至少选择一个技能", custom_code=400)

    clean_kbs: list[str] = []
    dedup_kbs = list(dict.fromkeys([str(k).strip() for k in (kb_uids or []) if str(k).strip()]))
    if dedup_kbs:
        kb_rows = (
            await db.execute(
                select(KnowledgeBase).where(
                    KnowledgeBase.kb_uid.in_(dedup_kbs),
                    KnowledgeBase.is_deleted == 0,
                )
            )
        ).scalars().all()
        kb_map = {k.kb_uid: k for k in kb_rows}
        for ku in dedup_kbs:
            kb = kb_map.get(ku)
            if not kb:
                raise CustomException(status_code=404, detail=f"未找到知识库 {ku}", custom_code=404)
            if (
                not is_platform_admin(actor)
                and kb.visibility == "private"
                and kb.owner_id is not None
                and int(kb.owner_id) != int(actor.id)
            ):
                raise CustomException(status_code=403, detail=f"无权封装他人私有知识库：{kb.name}", custom_code=403)
            clean_kbs.append(kb.kb_uid)

    return resolved_agent_uid, resolved_team_uid, clean_skills, clean_kbs, resolved_model_uid


async def _serialize_apps_batch(
    db: AsyncSession,
    rows: list[PublishedApp],
    *,
    actor: Admin,
) -> list[dict[str, Any]]:
    """批量富化轻应用的发布者昵称与目标 Agent/Team/Skill 显示名称（零 N+1）。"""
    if not rows:
        return []
    owner_ids = {int(r.owner_id) for r in rows}
    agent_uids = {r.agent_uid for r in rows if r.agent_uid}
    team_uids = {r.team_uid for r in rows if r.team_uid}
    skill_uids = {su for r in rows for su in (r.skill_uids_json or []) if su}

    owner_map: dict[int, str] = {}
    if owner_ids:
        u_rows = (await db.execute(select(Admin).where(Admin.id.in_(list(owner_ids))))).scalars().all()
        owner_map = {int(u.id): (u.nickname or u.username) for u in u_rows}

    agent_map: dict[str, str] = {}
    if agent_uids:
        a_rows = (
            await db.execute(select(AgentProfile).where(AgentProfile.agent_uid.in_(list(agent_uids))))
        ).scalars().all()
        agent_map = {a.agent_uid: a.name for a in a_rows}

    team_map: dict[str, str] = {}
    if team_uids:
        t_rows = (await db.execute(select(AgentTeam).where(AgentTeam.team_uid.in_(list(team_uids))))).scalars().all()
        team_map = {t.team_uid: t.name for t in t_rows}

    skill_map: dict[str, str] = {}
    if skill_uids:
        s_rows = (
            await db.execute(select(SkillDefinition).where(SkillDefinition.skill_uid.in_(list(skill_uids))))
        ).scalars().all()
        skill_map = {s.skill_uid: s.name for s in s_rows}

    result: list[dict[str, Any]] = []
    for r in rows:
        sk_list = list(r.skill_uids_json or [])
        if r.target_type == "team" and r.team_uid:
            target_name = team_map.get(r.team_uid, r.team_uid)
        elif r.target_type == "skill" and sk_list:
            target_name = " / ".join(skill_map.get(su, su) for su in sk_list[:2])
            if len(sk_list) > 2:
                target_name += f" 等 {len(sk_list)} 项技能"
        elif r.agent_uid:
            target_name = agent_map.get(r.agent_uid, r.agent_uid)
        else:
            target_name = "默认协调助手"

        can_edit = can_manage_published_app(r, actor)
        result.append(
            {
                "app_uid": r.app_uid,
                "code": r.code,
                "owner_id": int(r.owner_id),
                "owner_name": owner_map.get(int(r.owner_id), f"用户#{r.owner_id}"),
                "can_manage": can_edit,
                "name": r.name,
                "description": r.description or "",
                "category": r.category or "general",
                "icon": r.icon or "Rocket",
                "visibility": r.visibility,
                "is_enabled": bool(r.is_enabled),
                "target_type": r.target_type,
                "target_name": target_name,
                "agent_uid": r.agent_uid,
                "team_uid": r.team_uid,
                "skill_uids": sk_list,
                "kb_uids": list(r.kb_uids_json or []),
                "model_uid": r.model_uid,
                "enable_web_search": bool(r.enable_web_search),
                "enable_code_interpreter": bool(r.enable_code_interpreter),
                "form_schema": list(r.form_schema_json or []),
                "allow_file_upload": bool(r.allow_file_upload),
                "require_file_upload": bool(r.require_file_upload),
                "upload_hint": r.upload_hint or "",
                "allowed_extensions": list(r.allowed_extensions_json or []),
                "prompt_template": r.prompt_template if can_edit else "",
                "submit_button_text": r.submit_button_text or "开始执行",
                "show_execution_steps": bool(r.show_execution_steps),
                "run_count": int(r.run_count or 0),
                "app_path": f"/apps/{r.code}",
                "create_time": _fmt_dt(r.create_time),
                "update_time": _fmt_dt(r.update_time),
            }
        )
    return result


async def list_published_apps(
    db: AsyncSession,
    *,
    actor: Admin,
    category: str | None = None,
    target_type: str | None = None,
    mine_only: bool = False,
    include_disabled: bool = False,
    q: str | None = None,
    page: int = 1,
    page_size: int = 24,
) -> dict[str, Any]:
    """分页查询当前用户可见或可管理的业务轻应用列表。"""
    stmt = select(PublishedApp).where(PublishedApp.is_deleted == 0)
    if mine_only:
        stmt = stmt.where(PublishedApp.owner_id == int(actor.id))
    elif not is_platform_admin(actor):
        stmt = stmt.where(
            or_(
                PublishedApp.owner_id == int(actor.id),
                (PublishedApp.visibility.in_(["workspace", "public"])) & (PublishedApp.is_enabled.is_(True)),
            )
        )
    if not include_disabled and not mine_only:
        if is_platform_admin(actor):
            stmt = stmt.where(PublishedApp.is_enabled.is_(True))
        else:
            stmt = stmt.where(
                or_(PublishedApp.is_enabled.is_(True), PublishedApp.owner_id == int(actor.id))
            )
    if category and category.strip():
        stmt = stmt.where(PublishedApp.category == category.strip())
    if target_type and target_type.strip():
        stmt = stmt.where(PublishedApp.target_type == target_type.strip())
    if q and q.strip():
        kw = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                PublishedApp.name.ilike(kw),
                PublishedApp.description.ilike(kw),
                PublishedApp.code.ilike(kw),
            )
        )

    rows = (
        await db.execute(
            stmt.order_by(desc(PublishedApp.run_count), desc(PublishedApp.update_time), desc(PublishedApp.id))
        )
    ).scalars().all()
    safe_page = max(1, int(page or 1))
    safe_size = max(1, min(int(page_size or 24), 100))
    total = len(rows)
    sliced = rows[(safe_page - 1) * safe_size : safe_page * safe_size]
    items = await _serialize_apps_batch(db, list(sliced), actor=actor)
    return build_page_result(items=items, total=total, page=safe_page, page_size=safe_size)


async def get_published_app_detail(
    db: AsyncSession,
    *,
    app_ref: str,
    actor: Admin,
) -> dict[str, Any]:
    """按 code 或 app_uid 获取轻应用详情（供运行台渲染表单与管理编辑使用）。"""
    row = await _find_app_by_ref(db, app_ref)
    assert_can_use_published_app(row, actor)
    items = await _serialize_apps_batch(db, [row], actor=actor)
    return items[0]


async def create_published_app(
    db: AsyncSession,
    *,
    payload: PublishedAppCreateIn,
    actor: Admin,
) -> dict[str, Any]:
    """创建并发布新的业务轻应用。"""
    agent_uid, team_uid, skill_uids, kb_uids, model_uid = await _validate_publisher_bindings(
        db,
        target_type=payload.target_type,
        agent_uid=payload.agent_uid,
        team_uid=payload.team_uid,
        skill_uids=payload.skill_uids,
        kb_uids=payload.kb_uids,
        model_uid=payload.model_uid,
        actor=actor,
    )

    code = payload.code or f"app-{shortuuid.uuid()[:8].lower()}"
    dup = (
        await db.execute(select(PublishedApp).where(PublishedApp.code == code, PublishedApp.is_deleted == 0))
    ).scalars().first()
    if dup:
        raise CustomException(status_code=409, detail=f"应用短码「{code}」已被占用，请更换其他短码", custom_code=409)

    row = PublishedApp(
        app_uid=f"app_{shortuuid.uuid()[:12]}",
        code=code,
        owner_id=int(actor.id),
        name=payload.name.strip(),
        description=(payload.description or "").strip(),
        category=payload.category,
        icon=(payload.icon or "Rocket").strip()[:64],
        visibility=payload.visibility,
        is_enabled=bool(payload.is_enabled),
        target_type=payload.target_type,
        agent_uid=agent_uid,
        team_uid=team_uid,
        skill_uids_json=skill_uids,
        kb_uids_json=kb_uids,
        model_uid=model_uid,
        enable_web_search=bool(payload.enable_web_search),
        enable_code_interpreter=bool(payload.enable_code_interpreter),
        form_schema_json=[f.model_dump() for f in payload.form_schema],
        allow_file_upload=bool(payload.allow_file_upload),
        require_file_upload=bool(payload.require_file_upload and payload.allow_file_upload),
        upload_hint=(payload.upload_hint or "").strip(),
        allowed_extensions_json=list(payload.allowed_extensions or []),
        prompt_template=(payload.prompt_template or "").strip(),
        submit_button_text=(payload.submit_button_text or "开始执行").strip()[:64],
        show_execution_steps=bool(payload.show_execution_steps),
        run_count=0,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return (await _serialize_apps_batch(db, [row], actor=actor))[0]


async def update_published_app(
    db: AsyncSession,
    *,
    app_ref: str,
    payload: PublishedAppUpdateIn,
    actor: Admin,
) -> dict[str, Any]:
    """更新业务轻应用配置（仅发布者本人或管理员可操作）。"""
    row = await _find_app_by_ref(db, app_ref)
    if not can_manage_published_app(row, actor):
        raise CustomException(status_code=403, detail="无权编辑他人的业务轻应用", custom_code=403)

    data = payload.model_dump(exclude_unset=True)
    if "code" in data and data["code"] and data["code"] != row.code:
        dup = (
            await db.execute(
                select(PublishedApp).where(
                    PublishedApp.code == data["code"],
                    PublishedApp.app_uid != row.app_uid,
                    PublishedApp.is_deleted == 0,
                )
            )
        ).scalars().first()
        if dup:
            raise CustomException(status_code=409, detail=f"应用短码「{data['code']}」已被占用", custom_code=409)
        row.code = data["code"]

    next_target = data.get("target_type", row.target_type)
    next_agent = data["agent_uid"] if "agent_uid" in data else row.agent_uid
    next_team = data["team_uid"] if "team_uid" in data else row.team_uid
    next_skills = data["skill_uids"] if "skill_uids" in data else list(row.skill_uids_json or [])
    next_kbs = data["kb_uids"] if "kb_uids" in data else list(row.kb_uids_json or [])
    next_model = data["model_uid"] if "model_uid" in data else row.model_uid

    agent_uid, team_uid, skill_uids, kb_uids, model_uid = await _validate_publisher_bindings(
        db,
        target_type=next_target,
        agent_uid=next_agent,
        team_uid=next_team,
        skill_uids=next_skills,
        kb_uids=next_kbs,
        model_uid=next_model,
        actor=actor,
    )
    row.target_type = next_target
    row.agent_uid = agent_uid
    row.team_uid = team_uid
    row.skill_uids_json = skill_uids
    row.kb_uids_json = kb_uids
    row.model_uid = model_uid

    for field_name in (
        "name",
        "description",
        "category",
        "icon",
        "visibility",
        "is_enabled",
        "enable_web_search",
        "enable_code_interpreter",
        "allow_file_upload",
        "require_file_upload",
        "upload_hint",
        "prompt_template",
        "submit_button_text",
        "show_execution_steps",
    ):
        if field_name in data and data[field_name] is not None:
            val = data[field_name]
            setattr(row, field_name, val.strip() if isinstance(val, str) else val)

    if "form_schema" in data and payload.form_schema is not None:
        row.form_schema_json = [f.model_dump() for f in payload.form_schema]
    if "allowed_extensions" in data and data["allowed_extensions"] is not None:
        row.allowed_extensions_json = list(data["allowed_extensions"])
    if not row.allow_file_upload:
        row.require_file_upload = False

    await db.commit()
    await db.refresh(row)
    return (await _serialize_apps_batch(db, [row], actor=actor))[0]


async def delete_published_app(
    db: AsyncSession,
    *,
    app_ref: str,
    actor: Admin,
) -> dict[str, Any]:
    """逻辑删除业务轻应用并释放原访问短码。"""
    row = await _find_app_by_ref(db, app_ref)
    if not can_manage_published_app(row, actor):
        raise CustomException(status_code=403, detail="无权删除他人的业务轻应用", custom_code=403)
    row.is_deleted = 1
    row.is_enabled = False
    row.code = build_deleted_code(row.code, row.id, max_len=64)
    await db.commit()
    return {"app_uid": row.app_uid, "deleted": True}


async def extract_skill_schema_hint(
    db: AsyncSession,
    *,
    skill_uid: str,
    actor: Admin,
) -> dict[str, Any]:
    """解析目标技能包的 y-point.yaml 脚本 input_schema，自动推导轻应用表单字段与模板草稿。"""
    skill = (
        await db.execute(
            select(SkillDefinition).where(SkillDefinition.skill_uid == skill_uid, SkillDefinition.is_deleted == 0)
        )
    ).scalars().first()
    if not skill:
        raise CustomException(status_code=404, detail=f"未找到技能 {skill_uid}", custom_code=404)
    if not is_platform_admin(actor) and skill.owner_id is not None and int(skill.owner_id) != int(actor.id):
        raise CustomException(status_code=403, detail="无权读取他人私有技能", custom_code=403)

    yp_cfg = load_skill_ypoint_config(skill.package_uri)
    scripts_cfg = yp_cfg.get("scripts") if isinstance(yp_cfg, dict) else {}
    fields: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    if isinstance(scripts_cfg, dict):
        for _script_path, s_meta in scripts_cfg.items():
            if not isinstance(s_meta, dict):
                continue
            schema = s_meta.get("input_schema")
            if not isinstance(schema, dict):
                continue
            props = schema.get("properties")
            req_set = set(schema.get("required") or []) if isinstance(schema.get("required"), list) else set()
            if not isinstance(props, dict):
                continue
            for prop_key, prop_def in props.items():
                key = str(prop_key).strip()
                if not _VALID_KEY_RE.match(key) or key in seen_keys or not isinstance(prop_def, dict):
                    continue
                seen_keys.add(key)
                p_type = str(prop_def.get("type") or "string").lower()
                enum_vals = prop_def.get("enum")
                items_obj = prop_def.get("items") if isinstance(prop_def.get("items"), dict) else {}
                title = str(prop_def.get("title") or key).strip()[:80]
                desc = str(prop_def.get("description") or "").strip()[:240]

                field_type = "text"
                options: list[str] = []
                if isinstance(enum_vals, list) and enum_vals:
                    field_type = "select"
                    options = [str(v).strip() for v in enum_vals if str(v).strip()]
                elif p_type == "boolean":
                    field_type = "switch"
                elif p_type in {"number", "integer"}:
                    field_type = "number"
                elif p_type == "array" and isinstance(items_obj.get("enum"), list) and items_obj.get("enum"):
                    field_type = "multi_select"
                    options = [str(v).strip() for v in items_obj["enum"] if str(v).strip()]
                elif any(kw in desc for kw in ("详细", "多行", "说明", "背景", "清单", "备注")):
                    field_type = "textarea"

                fields.append(
                    {
                        "key": key,
                        "label": title if title != key else (desc[:24] or key),
                        "field_type": field_type,
                        "required": key in req_set,
                        "placeholder": desc[:80] if desc else f"请输入 {title}",
                        "help_text": desc,
                        "default_value": prop_def.get("default"),
                        "options": options,
                        "min_value": prop_def.get("minimum"),
                        "max_value": prop_def.get("maximum"),
                    }
                )

    combined_text = f"{skill.name} {skill.description} {(skill.instructions_markdown or '')[:2000]}".lower()
    mentions_excel = any(ext in combined_text for ext in (".xlsx", ".csv", "excel", "表格"))
    mentions_doc = any(ext in combined_text for ext in (".docx", ".pdf", "word", "文档"))
    allowed_exts: list[str] = []
    if mentions_excel and not mentions_doc:
        allowed_exts = [".xlsx", ".csv"]
    elif mentions_doc and not mentions_excel:
        allowed_exts = [".docx", ".pdf", ".md"]

    template_lines = [f"请严格调用技能 `{skill.code}`（{skill.name}）完成以下业务任务，并输出清晰结论与可下载交付产物："]
    for f in fields:
        template_lines.append(f"- {f['label']}：{{{{{f['key']}}}}}")
    return {
        "skill_uid": skill.skill_uid,
        "skill_code": skill.code,
        "suggested_name": skill.name[:128],
        "suggested_code": re.sub(r"[^a-z0-9_-]+", "-", skill.code.lower()).strip("-_")[:48] or f"app-{skill.skill_uid[-6:].lower()}",
        "suggested_description": (skill.description or f"基于技能「{skill.name}」发布的一键业务分析工具")[:512],
        "suggested_form_schema": fields,
        "suggested_allow_file_upload": True,
        "suggested_require_file_upload": bool(mentions_excel or mentions_doc),
        "suggested_allowed_extensions": allowed_exts,
        "suggested_upload_hint": "请上传待处理的业务数据表或文档文件" if (mentions_excel or mentions_doc) else "可选上传相关参考文件",
        "suggested_prompt_template": "\n".join(template_lines),
    }


def validate_and_render_app_prompt(
    app: PublishedApp,
    *,
    raw_inputs: dict[str, Any],
    extra_note: str | None,
    attachments: list[Attachment],
) -> tuple[str, dict[str, Any]]:
    """按轻应用 form_schema 与文件白名单严格校验输入并渲染最终执行 Prompt。"""
    if not app.allow_file_upload and attachments:
        raise CustomException(status_code=400, detail="该轻应用未开启文件上传功能", custom_code=400)
    if app.require_file_upload and not attachments:
        hint = f"（{app.upload_hint}）" if app.upload_hint else ""
        raise CustomException(status_code=400, detail=f"请先上传业务文件后再执行{hint}", custom_code=400)

    allowed_exts = [str(x).lower() for x in (app.allowed_extensions_json or []) if str(x).strip()]
    if allowed_exts and attachments:
        ext_set = set(allowed_exts)
        for att in attachments:
            suffix = Path(att.filename or "").suffix.lower()
            if suffix not in ext_set:
                raise CustomException(
                    status_code=400,
                    detail=f"文件「{att.filename}」格式不符合要求，仅支持：{', '.join(allowed_exts)}",
                    custom_code=400,
                )

    schema_fields = list(app.form_schema_json or [])
    cleaned_inputs: dict[str, Any] = {}
    display_map: dict[str, tuple[str, str]] = {}

    for field in schema_fields:
        key = str(field.get("key") or "").strip()
        if not key:
            continue
        label = str(field.get("label") or key).strip()
        f_type = str(field.get("field_type") or "text")
        required = bool(field.get("required", False))
        options = [str(o) for o in (field.get("options") or [])]

        val = raw_inputs.get(key)
        if val is None or (isinstance(val, str) and not val.strip()) or (isinstance(val, list) and len(val) == 0):
            if field.get("default_value") is not None:
                val = field.get("default_value")

        if f_type == "switch":
            bool_val = bool(val) if val is not None else False
            cleaned_inputs[key] = bool_val
            display_map[key] = (label, "是" if bool_val else "否")
            continue

        is_missing = val is None or (isinstance(val, str) and not val.strip()) or (isinstance(val, list) and len(val) == 0)
        if is_missing:
            if required:
                raise CustomException(status_code=400, detail=f"请填写必填项：{label}", custom_code=400)
            cleaned_inputs[key] = ""
            display_map[key] = (label, "")
            continue

        if f_type == "number":
            try:
                num_val = float(val)
            except (TypeError, ValueError) as exc:
                raise CustomException(status_code=400, detail=f"「{label}」必须为有效数字", custom_code=400) from exc
            min_v = field.get("min_value")
            max_v = field.get("max_value")
            if min_v is not None and num_val < float(min_v):
                raise CustomException(status_code=400, detail=f"「{label}」不能小于 {min_v}", custom_code=400)
            if max_v is not None and num_val > float(max_v):
                raise CustomException(status_code=400, detail=f"「{label}」不能大于 {max_v}", custom_code=400)
            norm_num = int(num_val) if num_val.is_integer() else num_val
            cleaned_inputs[key] = norm_num
            display_map[key] = (label, str(norm_num))
        elif f_type == "select":
            str_val = str(val).strip()
            if options and str_val not in options:
                raise CustomException(status_code=400, detail=f"「{label}」选项无效：{str_val}", custom_code=400)
            cleaned_inputs[key] = str_val
            display_map[key] = (label, str_val)
        elif f_type == "multi_select":
            raw_list = val if isinstance(val, list) else [str(val)]
            str_list = [str(x).strip() for x in raw_list if str(x).strip()]
            if options:
                invalid = [x for x in str_list if x not in options]
                if invalid:
                    raise CustomException(status_code=400, detail=f"「{label}」包含无效选项：{', '.join(invalid)}", custom_code=400)
            cleaned_inputs[key] = str_list
            display_map[key] = (label, "、".join(str_list))
        else:
            str_val = str(val).strip()
            cleaned_inputs[key] = str_val
            display_map[key] = (label, str_val)

    # 渲染 Prompt 模板，并自动补附模板未显式引用的非空参数
    referenced_keys: set[str] = set()
    template = (app.prompt_template or "").strip()

    def _sub_placeholder(match: re.Match[str]) -> str:
        k = match.group(1)
        referenced_keys.add(k)
        if k in display_map:
            return display_map[k][1]
        raw_v = raw_inputs.get(k)
        return "" if raw_v is None else str(raw_v)

    rendered_body = _PLACEHOLDER_RE.sub(_sub_placeholder, template).strip() if template else ""
    parts: list[str] = []
    if rendered_body:
        parts.append(rendered_body)
    else:
        desc_part = f"（{app.description}）" if app.description else ""
        parts.append(f"请执行业务轻应用「{app.name}」{desc_part}，并输出结构化结论与可下载交付产物。")

    unreferenced_lines = [
        f"- {label}：{val_str}"
        for key, (label, val_str) in display_map.items()
        if key not in referenced_keys and val_str != ""
    ]
    if unreferenced_lines:
        parts.append("【业务表单参数】\n" + "\n".join(unreferenced_lines))

    if attachments:
        att_names = ", ".join(att.filename for att in attachments)
        parts.append(f"【本次上传业务文件】\n{att_names}")

    clean_extra = (extra_note or "").strip()
    if clean_extra:
        parts.append(f"【补充说明】\n{clean_extra}")

    return "\n\n".join(parts).strip(), cleaned_inputs


async def prepare_published_app_run(
    db: AsyncSession,
    *,
    app_ref: str,
    payload: PublishedAppRunIn,
    caller: Admin,
) -> tuple[AgentRun, int]:
    """在多租户隔离前提下提交或恢复业务轻应用的 AG-UI 运行实例。"""
    app = await _find_app_by_ref(db, app_ref)
    assert_can_use_published_app(app, caller)

    publisher = (
        await db.execute(select(Admin).where(Admin.id == app.owner_id, Admin.is_deleted == 0))
    ).scalars().first()
    effective_resource_actor = publisher or caller

    # 1. 中断恢复（ask_user / tool_approval）
    if payload.resume:
        session_uid = (payload.session_uid or "").strip()
        if not session_uid:
            raise CustomException(status_code=400, detail="恢复交互确认必须提供 session_uid", custom_code=400)
        return await run_service.submit_or_resume_run(
            db,
            user_id=int(caller.id),
            session_uid=session_uid,
            user_message=None,
            requested_run_uid=payload.run_id,
            resume_entries=payload.resume,
            actor=effective_resource_actor,
        )

    # 2. 新提交表单执行：先校验调用者本人上传的附件与表单入参
    bound_attachments = await load_attachments_for_user(db, int(caller.id), payload.attachment_uids or [])
    final_prompt, cleaned_inputs = validate_and_render_app_prompt(
        app,
        raw_inputs=payload.inputs or {},
        extra_note=payload.extra_note,
        attachments=bound_attachments,
    )

    session_uid = (payload.session_uid or "").strip()
    if session_uid:
        sess_row = (
            await db.execute(
                select(AgentSession).where(
                    AgentSession.session_uid == session_uid,
                    AgentSession.user_id == int(caller.id),
                    AgentSession.is_deleted == 0,
                )
            )
        ).scalars().first()
        if not sess_row:
            raise CustomException(status_code=404, detail="目标会话不存在或无权访问", custom_code=404)
    else:
        created_sess = await session_service.create_session(
            db,
            int(caller.id),
            SessionCreateIn(
                default_agent_uid=app.agent_uid,
                team_uid=app.team_uid,
                title=f"[轻应用] {app.name}"[:64],
            ),
            actor=effective_resource_actor,
        )
        session_uid = created_sess["session_uid"]
        sess_row = (
            await db.execute(select(AgentSession).where(AgentSession.session_uid == session_uid))
        ).scalars().first()

    if sess_row is not None:
        meta = dict(sess_row.metadata_json or {})
        meta.update(
            {
                "published_app_uid": app.app_uid,
                "published_app_code": app.code,
                "published_app_name": app.name,
                "last_form_inputs": cleaned_inputs,
            }
        )
        sess_row.metadata_json = meta

    run_row, start_after_seq = await run_service.submit_or_resume_run(
        db,
        user_id=int(caller.id),
        session_uid=session_uid,
        user_message=final_prompt,
        agent_uid=None if app.team_uid else app.agent_uid,
        team_uid=app.team_uid,
        model_uid=app.model_uid,
        thinking_mode=ThinkingMode.AUTO,
        idempotency_key=payload.idempotency_key,
        trigger_type=RunTriggerType.PUBLISHED_APP,
        extra_skill_uids=list(app.skill_uids_json or []),
        extra_kb_uids=list(app.kb_uids_json or []),
        attachment_uids=[a.attachment_uid for a in bound_attachments],
        enable_web_search=bool(app.enable_web_search),
        enable_code_interpreter=bool(app.enable_code_interpreter),
        actor=effective_resource_actor,
    )

    # 累加运行次数并补充轻应用上下文标记
    app.run_count = int(app.run_count or 0) + 1
    run_payload = dict(run_row.input_payload_json or {})
    run_payload["published_app_uid"] = app.app_uid
    run_payload["published_app_code"] = app.code
    run_payload["published_app_inputs"] = cleaned_inputs
    run_row.input_payload_json = run_payload
    await db.commit()
    return run_row, start_after_seq


async def list_my_app_runs(
    db: AsyncSession,
    *,
    app_ref: str,
    caller: Admin,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """查询当前调用者本人在此轻应用下的近期执行记录与产出文件（严格跨用户隔离）。"""
    app = await _find_app_by_ref(db, app_ref)
    assert_can_use_published_app(app, caller)

    safe_limit = max(1, min(int(limit or 20), 50))
    sess_rows = (
        await db.execute(
            select(AgentSession)
            .where(AgentSession.user_id == int(caller.id), AgentSession.is_deleted == 0)
            .order_by(desc(AgentSession.update_time), desc(AgentSession.id))
            .limit(200)
        )
    ).scalars().all()
    matching_sess_uids = [
        s.session_uid
        for s in sess_rows
        if isinstance(s.metadata_json, dict) and s.metadata_json.get("published_app_uid") == app.app_uid
    ]
    if not matching_sess_uids:
        return []

    run_rows = (
        await db.execute(
            select(AgentRun)
            .where(
                AgentRun.session_uid.in_(matching_sess_uids),
                AgentRun.run_kind == RunKind.ROOT,
                AgentRun.is_deleted == 0,
            )
            .order_by(desc(AgentRun.create_time), desc(AgentRun.id))
            .limit(safe_limit)
        )
    ).scalars().all()
    if not run_rows:
        return []

    run_uids = [r.run_uid for r in run_rows]
    art_rows = (
        await db.execute(
            select(RunArtifact)
            .where(RunArtifact.root_run_uid.in_(run_uids), RunArtifact.is_deleted == 0)
            .order_by(RunArtifact.id.asc())
        )
    ).scalars().all()
    arts_by_root: dict[str, list[dict[str, Any]]] = {}
    for a in art_rows:
        arts_by_root.setdefault(a.root_run_uid, []).append(
            {
                "artifact_uid": a.artifact_uid,
                "run_uid": a.run_uid,
                "root_run_uid": a.root_run_uid,
                "name": a.name,
                "kind": a.kind,
                "mime_type": a.mime_type,
                "size_bytes": a.size_bytes,
                "state": a.state,
            }
        )

    return [
        {
            "run_uid": r.run_uid,
            "session_uid": r.session_uid,
            "state": r.state,
            "inputs": (r.input_payload_json or {}).get("published_app_inputs") or {},
            "output_summary": sanitize_llm_output_text(r.output_summary or "")[:360],
            "error_message": r.error_message,
            "artifacts": arts_by_root.get(r.run_uid, []),
            "started_at": _fmt_dt(r.started_at),
            "finished_at": _fmt_dt(r.finished_at),
            "create_time": _fmt_dt(r.create_time),
        }
        for r in run_rows
    ]
