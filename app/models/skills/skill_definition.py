# @Time    : 2026-12-10 15:56:00
# @Author  : yangyuexiong
# @File    : skill_definition.py

from typing import Any

from sqlalchemy import BigInteger, Boolean, Index, JSON, String, Text, text, true
from sqlalchemy.orm import Mapped, mapped_column

from app.core.enums import SkillState
from app.models.base import CustomBaseModel


class SkillDefinition(CustomBaseModel):
    """技能最小注册表模型（Phase 2B 扩展点）。"""

    __table_name__ = "skill_definition"
    __table_args__ = (
        Index("uq_yp_skill_def_uid", "skill_uid", unique=True),
        Index("uq_yp_skill_def_code", "code", unique=True),
        Index("idx_yp_skill_def_state", "state", "is_enabled"),
        {
            "comment": "技能最小注册表",
        },
    )

    skill_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="技能业务唯一标识")
    code: Mapped[str] = mapped_column(String(128), nullable=False, comment="技能唯一编码")
    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="技能名称")
    description: Mapped[str] = mapped_column(String(512), nullable=False, default="", comment="简短触发说明")
    version: Mapped[str] = mapped_column(String(32), nullable=False, default="1.0.0", comment="技能版本号")
    state: Mapped[str] = mapped_column(String(32), nullable=False, default=SkillState.ACTIVE, comment="生命周期状态")
    allow_auto_match: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("1"),
        comment="是否允许对话按用户消息自动匹配挂载",
    )
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, comment="是否启用")
    instructions_markdown: Mapped[str | None] = mapped_column(Text, nullable=True, comment="轻量级技能指令正文")
    package_uri: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="技能包存储 URI")
    package_manifest_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
        comment="技能包内文件清单元数据",
    )
    scripts_require_approval: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
        comment="执行技能包内脚本是否默认需要人工审批",
    )
    tags_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list, comment="技能标签")
    owner_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="创建者 ID")
