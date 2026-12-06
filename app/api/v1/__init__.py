# -*- coding: utf-8 -*-
# @Time    : 2026-10-20 16:53:12
# @Author  : yangyuexiong
# @File    : __init__.py

from fastapi import APIRouter

from app.api.v1.workspace_chat import router as workspace_chat_router
from app.api.v1.health import router as health_router
from app.api.v1.auth import router as auth_router
from app.api.v1.personal_api_keys import router as personal_api_keys_router
from app.api.v1.users import router as users_router
from app.api.v1.providers import router as providers_router
from app.api.v1.models import router as models_router
from app.api.v1.runs import router as runs_router
from app.api.v1.ag_ui import router as ag_ui_router
from app.api.v1.artifacts import router as artifacts_router
from app.api.v1.agents import router as agents_router
from app.api.v1.prompt_history import router as prompt_history_router
from app.api.v1.agent_sessions import router as agent_sessions_router
from app.api.v1.skills import router as skills_router
from app.api.v1.skill_packages import router as skill_packages_router
from app.api.v1.tools import router as tools_router
from app.api.v1.mcp_connections import router as mcp_connections_router
from app.api.v1.memories import router as memories_router
from app.api.v1.knowledge import router as knowledge_router, embedding_router, retrieval_router
from app.api.v1.workflows import router as workflows_router

api_router = APIRouter(prefix="/v1")
api_router.include_router(workspace_chat_router)
api_router.include_router(workflows_router)
api_router.include_router(health_router)
api_router.include_router(auth_router)
api_router.include_router(personal_api_keys_router)
api_router.include_router(users_router)
api_router.include_router(providers_router)
api_router.include_router(models_router)
api_router.include_router(runs_router)
api_router.include_router(ag_ui_router)
api_router.include_router(artifacts_router)
api_router.include_router(agents_router)
api_router.include_router(prompt_history_router)
api_router.include_router(agent_sessions_router)
api_router.include_router(skill_packages_router)
api_router.include_router(skills_router)
api_router.include_router(tools_router)
api_router.include_router(mcp_connections_router)
api_router.include_router(memories_router)

api_router.include_router(knowledge_router)
api_router.include_router(embedding_router)

api_router.include_router(retrieval_router)
