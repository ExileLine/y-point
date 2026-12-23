# @Time    : 2026-12-10 16:18:00
# @Author  : yangyuexiong
# @File    : __init__.py

from fastapi import APIRouter

from app.api.v1.ag_ui import router as ag_ui_router
from app.api.v1.agents import router as agents_router
from app.api.v1.apps import router as apps_router
from app.api.v1.attachments import router as attachments_router
from app.api.v1.auth import router as auth_router
from app.api.v1.automations import router as automations_router
from app.api.v1.health import router as health_router
from app.api.v1.hooks import router as hooks_router
from app.api.v1.inbox import router as inbox_router
from app.api.v1.llm import router as llm_router
from app.api.v1.openai_compat import router as openai_compat_router
from app.api.v1.prompt_templates import router as prompt_templates_router
from app.api.v1.public_shares import router as public_shares_router
from app.api.v1.resources import router as resources_router
from app.api.v1.runs import router as runs_router
from app.api.v1.sessions import router as sessions_router
from app.api.v1.teams import router as teams_router
from app.api.v1.tools import router as tools_router
from app.api.v1.users import router as users_router
from app.api.v1.workshop import router as workshop_router

api_router = APIRouter(prefix="/v1")
api_router.include_router(health_router)
api_router.include_router(auth_router)
api_router.include_router(users_router)
api_router.include_router(llm_router)
api_router.include_router(agents_router)
api_router.include_router(apps_router)
api_router.include_router(teams_router)
api_router.include_router(tools_router)
api_router.include_router(resources_router)
api_router.include_router(prompt_templates_router)
api_router.include_router(automations_router)
api_router.include_router(workshop_router)
api_router.include_router(inbox_router)
api_router.include_router(hooks_router)
api_router.include_router(sessions_router)
api_router.include_router(public_shares_router)
api_router.include_router(attachments_router)
api_router.include_router(runs_router)
api_router.include_router(ag_ui_router)
api_router.include_router(openai_compat_router, include_in_schema=False)
