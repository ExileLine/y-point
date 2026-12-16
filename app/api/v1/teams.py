# @Time    : 2026-12-16 20:10:00
# @Author  : yangyuexiong
# @File    : teams.py

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.response import api_response
from app.core.security import check_admin_existence
from app.db.session import get_db_session
from app.models.admin import Admin
from app.schemas.sessions.session import SessionCreateIn
from app.schemas.teams.team import AgentTeamCloneIn, AgentTeamCreateIn, AgentTeamUpdateIn
from app.services.sessions import session_service
from app.services.teams import team_service

router = APIRouter(prefix="/teams", tags=["智能体团队"])


@router.get("", summary="分页查询智能体团队列表")
async def list_teams(
    q: str | None = Query(default=None, description="按团队名称、编码或简介模糊搜索"),
    collaboration_mode: str | None = Query(default=None, description="按协作模式筛选（coordinator / pipeline / parallel_review）"),
    page: int = Query(default=1, ge=1, description="页码（从 1 开始）"),
    page_size: int = Query(default=20, ge=1, le=100, description="每页条数"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """分页返回当前用户可见的智能体团队与开箱内置模板。"""
    return api_response(
        data=await team_service.list_teams(
            db,
            actor=admin,
            q=q,
            collaboration_mode=collaboration_mode,
            page=page,
            page_size=page_size,
        )
    )


@router.post("", summary="创建智能体团队（支持同步招新专家）")
async def create_team(
    payload: AgentTeamCreateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """创建新的智能体团队，可在同一次请求中同时关联已有 Agent 与新建专属专家子 Agent。"""
    detail, recruited = await team_service.create_team(db, payload, actor=admin)
    return api_response(http_code=201, code=201, data={**detail, "recruited_agents": recruited})


@router.get("/{team_uid}", summary="查询智能体团队详情")
async def get_team(
    team_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """返回指定智能体团队的成员分工、轻量 SOP 阶段、质检审核官与共享资产配置。"""
    return api_response(data=await team_service.get_team_detail(db, team_uid, actor=admin))


@router.put("/{team_uid}", summary="更新智能体团队配置")
async def update_team(
    team_uid: str,
    payload: AgentTeamUpdateIn,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """更新智能体团队协作模式、成员分工、SOP 阶段或追加招新专家。"""
    detail, recruited = await team_service.update_team(db, team_uid, payload, actor=admin)
    return api_response(data={**detail, "recruited_agents": recruited})


@router.post("/{team_uid}/clone", summary="克隆团队或内置模板为个人可编辑团队")
async def clone_team(
    team_uid: str,
    payload: AgentTeamCloneIn | None = None,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """将内置团队模板或团队副本克隆为当前用户的可编辑私有团队。"""
    body = payload or AgentTeamCloneIn()
    data = await team_service.clone_team(db, team_uid, actor=admin, name=body.name, description=body.description)
    return api_response(http_code=201, code=201, data=data)


@router.delete("/{team_uid}", summary="删除智能体团队")
async def delete_team(
    team_uid: str,
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """逻辑删除智能体团队（保留底层专家 AgentProfile 不受影响）。"""
    await team_service.delete_team(db, team_uid, actor=admin)
    return api_response(code=204)


@router.post("/{team_uid}/sessions", summary="以该智能体团队发起新对话会话")
async def create_team_session(
    team_uid: str,
    title: str | None = Query(default=None, max_length=255, description="可选会话标题"),
    admin: Admin = Depends(check_admin_existence),
    db: AsyncSession = Depends(get_db_session),
):
    """快速创建一个绑定该智能体团队与团队助理的新对话会话。"""
    detail = await team_service.get_team_detail(db, team_uid, actor=admin)
    session_data = await session_service.create_session(
        db,
        admin.id,
        SessionCreateIn(
            default_agent_uid=detail["coordinator_agent_uid"],
            team_uid=detail["team_uid"],
            title=(title or "").strip() or f"{detail['name']} · 新对话",
        ),
        actor=admin,
    )
    return api_response(http_code=201, code=201, data=session_data)
