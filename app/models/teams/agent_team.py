# @Time    : 2026-12-16 20:00:00
# @Author  : yangyuexiong
# @File    : agent_team.py

from typing import Any

from sqlalchemy import BigInteger, Boolean, Index, Integer, JSON, String, Text, false, text, true
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import AgentVisibility, TeamCollaborationMode
from app.models.base import CustomBaseModel


class AgentTeam(CustomBaseModel):
    """智能体团队主模型，统一管理团队角色分工、轻量 SOP 协作模式、质检审核官与共享资产。"""

    __table_name__ = "agent_team"
    __table_args__ = (
        Index("uq_yp_agent_team_uid", "team_uid", unique=True),
        Index("uq_yp_agent_team_code", "code", unique=True),
        Index("idx_yp_agent_team_owner", "owner_id", "visibility", "is_deleted"),
        Index("idx_yp_agent_team_mode", "collaboration_mode", "is_enabled", "is_deleted"),
        {
            "comment": "智能体团队配置主表",
        },
    )

    team_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="智能体团队业务唯一标识")
    code: Mapped[str] = mapped_column(String(64), nullable=False, comment="智能体团队唯一编码")
    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="智能体团队显示名称")
    description: Mapped[str] = mapped_column(
        String(512),
        nullable=False,
        default="",
        server_default=text("''"),
        comment="团队职责与适用场景简介",
    )
    avatar_icon: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="团队图标标识")
    tags_json: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
        comment="团队标签列表",
    )
    visibility: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=AgentVisibility.PRIVATE,
        server_default=text("'private'"),
        comment="可见范围（private / workspace / public）",
    )
    is_builtin: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
        comment="是否为系统内置开箱团队模板",
    )
    is_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
        comment="是否启用该智能体团队",
    )
    coordinator_agent_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="团队助理/协调者主 Agent UID")
    collaboration_mode: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=TeamCollaborationMode.COORDINATOR,
        server_default=text("'coordinator'"),
        comment="协作模式（coordinator 自由协调 / pipeline 顺序接力 / parallel_review 并行+质检审核）",
    )
    members_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
        comment="团队成员角色分工列表 JSON",
    )
    sop_steps_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
        comment="轻量 SOP 顺序接力步骤列表 JSON",
    )
    reviewer_agent_uid: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        comment="可选：门下省质检审核官 Agent UID",
    )
    max_review_rounds: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default=text("1"),
        comment="质检打回最大重做轮次（0-3）",
    )
    shared_kb_uids_json: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
        comment="团队共享知识库 UID 列表",
    )
    shared_skill_uids_json: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
        comment="团队共享技能 UID 列表",
    )
    shared_instructions: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="",
        server_default=text("''"),
        comment="团队章程、输出规范与共享工作要求",
    )
    owner_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="归属创建用户 ID（内置模板可为空）")
