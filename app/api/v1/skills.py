# -*- coding: utf-8 -*-
# @Time    : 2026-11-02 10:33:31
# @Author  : yangyuexiong
# @File    : skills.py

"""Skill 目录、导出和访问控制接口。"""

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import Visibility
from app.core.custom_exception import CustomException
from app.core.response import api_response
from app.core.security import get_current_admin
from app.db.session import get_db_session
from app.models.identity.admin import Admin
from app.models.agents.agent_config import AgentConfig
from app.models.skills.skill import AgentSkill, Skill
from app.services.agents.agent_access import can_use_agent
from app.services.identity.identity import audit
from app.services.skills.skill_access import require_owned_skill, load_current_skill_version, skill_output
from app.services.skills.skill_packages import export_skill_version
from app.services.skills.skills import TEMPLATE, export_zip

router = APIRouter(prefix="/skills", tags=["skills"])


@router.get("", summary="列出可见 Skill")
async def list_skills(
    actor: Admin = Depends(get_current_admin),
    db: AsyncSession = Depends(get_db_session),
    q: str | None = Query(default=None, max_length=128, description="按名称或用途搜索"),
    limit: int | None = Query(default=None, ge=1, le=100, description="最多返回的 Skill 数量"),
    agent_id: int | None = Query(default=None, gt=0, description="本轮选择的智能体，使用共享智能体时仅搜索其绑定的 Skill"),
):
    """公开 Skill 与本人 Skill 对所有用户可见，正文不在列表中返回。"""
    statement = select(Skill).where(
        Skill.is_deleted == 0, or_(Skill.owner_id == actor.id, (Skill.visibility == Visibility.PUBLIC) & Skill.enabled.is_(True))
    )
    if agent_id is not None:
        agent = await db.get(AgentConfig, agent_id)
        if agent is None or not await can_use_agent(db, agent_id, actor.id):
            raise CustomException(status_code=404, custom_code=10002, detail="智能体不存在")
        statement = statement.where(Skill.enabled.is_(True), Skill.current_version > 0)
        if agent.owner_id != actor.id:
            statement = statement.where(Skill.id.in_(select(AgentSkill.skill_id).where(AgentSkill.agent_id == agent_id)))
    if q and (term := q.strip()):
        statement = statement.where(or_(Skill.name.icontains(term, autoescape=True), Skill.description.icontains(term, autoescape=True)))
    items = (await db.scalars(statement.order_by(Skill.id.desc()).limit(limit))).all()
    return api_response(data=[skill_output(item) for item in items], is_pop=False)


@router.get("/template", summary="下载标准 Skill 模板")
async def download_template(actor: Admin = Depends(get_current_admin)):
    """导出可自行编辑并再次导入的 ZIP 模板。"""
    return Response(
        export_zip(
            {
                "SKILL.md": TEMPLATE + "\n参考资料见 [设计说明](references/architecture.md)。产物与脚本执行约定见 README.md。\n",
                "references/architecture.md": "# 参考资料\n\n在此记录任务需要读取的规范、材料或接口说明。\n",
                "scripts/validate.py": 'import json, sys\nprint(json.dumps({"valid": bool(json.load(sys.stdin))}))\n',
                "assets/templates/README.md": "# 产物模板\n\n上传 DOCX 后，在 y-point.yaml 中关联此路径与 assets/schemas 中的字段契约。\n",
                "assets/schemas/report.schema.json": '{"type":"object","properties":{"title":{"type":"string"}},"required":["title"]}',
                "assets/examples/report.json": '{"title":"示例报告"}',
                "y-point.yaml": "templates: {}\nscripts: {}\nrequired_tools: []\n",
                "README.md": "# Skill 使用说明\n\n先编写 SKILL.md，再添加资料、模板和字段契约。脚本声明后必须试运行再发布。\n",
            },
        ),
        media_type="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="skill-template.zip"',
        },
    )


@router.get("/{skill_id}", summary="查询 Skill 详情")
async def get_skill(skill_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """所有者可编辑正文；其他用户仅可读取公开元数据。"""
    item = await db.get(Skill, skill_id)
    if item is None or item.is_deleted != 0 or (item.owner_id != actor.id and (item.visibility != Visibility.PUBLIC or not item.enabled)):
        raise CustomException(status_code=404, custom_code=10002, detail="Skill 不存在")
    return api_response(data=skill_output(item, await load_current_skill_version(db, item) if item.owner_id == actor.id else None), datetime_format=False)


@router.get("/{skill_id}/export", summary="导出 Skill ZIP")
async def download_skill(skill_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """所有者或公开 Skill 的使用者可下载当前版本。"""
    item = await db.get(Skill, skill_id)
    if item is None or item.is_deleted != 0 or (item.owner_id != actor.id and (item.visibility != Visibility.PUBLIC or not item.enabled)):
        raise CustomException(status_code=404, custom_code=10002, detail="Skill 不存在")
    content, filename = await export_skill_version(db, skill_id, actor.id)
    return Response(
        content,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@router.delete("/{skill_id}", summary="删除 Skill")
async def delete_skill(skill_id: int, actor: Admin = Depends(get_current_admin), db: AsyncSession = Depends(get_db_session)):
    """逻辑删除并立即禁止后续运行装载。"""
    item = await require_owned_skill(db, skill_id, actor.id, lock=True)
    item.is_deleted = 1
    item.enabled = False
    item.name = f"_deleted_{item.id}"
    audit(db, "skill.deleted", actor_id=actor.id, target_id=item.id)
    await db.commit()
    return api_response(message="Skill 已删除")
