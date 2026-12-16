# @Time    : 2026-12-10 15:57:00
# @Author  : yangyuexiong
# @File    : agent_session.py

from typing import Any

from sqlalchemy import BigInteger, Index, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import SessionState
from app.models.base import CustomBaseModel


class AgentSession(CustomBaseModel):
    """多 Agent 会话模型。"""

    __table_name__ = "agent_session"
    __table_args__ = (
        Index("uq_yp_agent_session_uid", "session_uid", unique=True),
        Index("idx_yp_agent_session_user_state", "user_id", "state", "update_time"),
        Index("idx_yp_agent_session_user_updated", "user_id", "is_deleted", "update_time", "id"),
        Index("idx_yp_agent_session_team", "team_uid", "is_deleted"),
        {
            "comment": "多 Agent 会话表",
        },
    )

    session_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="会话业务唯一标识")
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="归属用户 ID")
    default_agent_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="会话绑定的默认主 Agent UID")
    team_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="可选：会话绑定的智能体团队 UID")
    title: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="会话标题")
    state: Mapped[str] = mapped_column(String(32), nullable=False, default=SessionState.ACTIVE, comment="会话状态")
    active_run_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="当前活跃根 Run UID")
    last_run_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="最近一次根 Run UID")
    last_message_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="当前会话最大消息序号")
    context_summary: Mapped[str | None] = mapped_column(Text, nullable=True, comment="长对话上下文压缩摘要")
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict, comment="会话扩展元数据")
