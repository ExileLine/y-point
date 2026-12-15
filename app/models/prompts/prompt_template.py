# @Time    : 2026-12-14 22:45:00
# @Author  : yangyuexiong
# @File    : prompt_template.py

from sqlalchemy import BigInteger, Boolean, Index, Integer, JSON, String, Text, text, true
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel


class PromptTemplate(CustomBaseModel):
    """输入框快捷斜杠（/）Prompt 模板持久化模型。"""

    __table_name__ = "prompt_template"
    __table_args__ = (
        Index("uq_yp_prompt_template_uid", "template_uid", unique=True),
        Index("idx_yp_prompt_template_owner_cmd", "owner_id", "command"),
        Index("idx_yp_prompt_template_usage", "is_enabled", "usage_count"),
        {
            "comment": "快捷斜杠 Prompt 模板表",
        },
    )

    template_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="提示词模板业务唯一标识")
    command: Mapped[str] = mapped_column(String(64), nullable=False, comment="斜杠触发命令词（不含前导斜杠）")
    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="模板标题")
    description: Mapped[str] = mapped_column(String(512), nullable=False, default="", comment="模板简短用途说明")
    category: Mapped[str] = mapped_column(String(64), nullable=False, default="通用", comment="模板分类标签")
    content: Mapped[str] = mapped_column(Text, nullable=False, comment="模板正文内容（支持占位符）")
    default_subagent_uids_json: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
        comment="选用模板时默认附带的协同子 Agent UID 列表",
    )
    default_thinking_mode: Mapped[str | None] = mapped_column(
        String(16),
        nullable=True,
        comment="选用模板时默认思考模式（enabled / auto / disabled）",
    )
    usage_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
        comment="累计使用次数",
    )
    is_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
        comment="是否启用",
    )
    owner_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="归属用户 ID（NULL 表示团队共享）")
