# @Time    : 2026-12-10 16:15:00
# @Author  : yangyuexiong
# @File    : artifact_service.py

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.custom_exception import CustomException
from app.models.runs.run_artifact import RunArtifact
from app.models.sessions.agent_session import AgentSession


async def get_artifact_for_user(db: AsyncSession, user_id: int, artifact_uid: str) -> RunArtifact:
    """校验用户权限并返回产物记录。"""
    art = (await db.execute(select(RunArtifact).where(RunArtifact.artifact_uid == artifact_uid, RunArtifact.is_deleted == 0))).scalars().first()
    if not art:
        raise CustomException(status_code=404, detail="产物不存在", custom_code=10002)
    sess = (
        await db.execute(select(AgentSession).where(AgentSession.session_uid == art.session_uid, AgentSession.user_id == user_id))
    ).scalars().first()
    if not sess:
        raise CustomException(status_code=403, detail="无权访问该产物", custom_code=403)
    return art
