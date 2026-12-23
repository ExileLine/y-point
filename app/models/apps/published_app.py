# @Time    : 2026-12-23 14:35:00
# @Author  : yangyuexiong
# @File    : published_app.py

from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, Index, Integer, String, Text, false, true
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel


class PublishedApp(CustomBaseModel):
    """业务轻应用发布配置模型（将 Agent / Skill / Agent Team 封装为零门槛表单运行门户）。"""

    __table_name__ = "published_app"
    __table_args__ = (
        Index("uq_yp_published_app_uid", "app_uid", unique=True),
        Index("uq_yp_published_app_code", "code", unique=True),
        Index("idx_yp_published_app_vis", "owner_id", "visibility", "is_enabled"),
        {
            "comment": "业务轻应用发布门户配置表",
        },
    )

    app_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="轻应用唯一业务标识")
    code: Mapped[str] = mapped_column(String(64), nullable=False, comment="轻应用访问短码（用于 /apps/{code}）")
    owner_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="发布者用户 ID")
    name: Mapped[str] = mapped_column(String(128), nullable=False, comment="轻应用显示名称")
    description: Mapped[str] = mapped_column(String(512), nullable=False, default="", comment="一句话业务说明")
    category: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="general",
        comment="业务分类（data_analysis / doc_audit / engineering / operations / general）",
    )
    icon: Mapped[str] = mapped_column(String(64), nullable=False, default="Rocket", comment="图标标识")
    visibility: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="workspace",
        comment="可见范围（private / workspace / public）",
    )
    is_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
        comment="是否启用上线",
    )
    target_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="agent",
        comment="封装底层目标类型（agent / team / skill）",
    )
    agent_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="绑定主 Agent UID")
    team_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="绑定智能体团队 UID")
    skill_uids_json: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        comment="固定挂载的技能 UID 列表",
    )
    kb_uids_json: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        comment="固定挂载的知识库 UID 列表",
    )
    model_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="可选覆盖执行模型 UID")
    enable_web_search: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
        comment="执行时是否允许联网搜索与网页抓取",
    )
    enable_code_interpreter: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
        comment="执行时是否允许内置 Python 代码解释器",
    )
    form_schema_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        comment="结构化输入表单字段 Schema 列表",
    )
    allow_file_upload: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
        comment="是否允许上传业务文件",
    )
    require_file_upload: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
        comment="是否强制要求上传至少一个文件",
    )
    upload_hint: Mapped[str] = mapped_column(String(255), nullable=False, default="", comment="文件上传区提示文案")
    allowed_extensions_json: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        comment="允许上传的文件后缀白名单（空数组表示不限）",
    )
    prompt_template: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="",
        comment="后台指令渲染模板（支持 {{field_key}} 占位符）",
    )
    submit_button_text: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        default="开始执行",
        comment="提交按钮文案",
    )
    show_execution_steps: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
        comment="是否在结果页展示执行步骤进度与工具动态",
    )
    run_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="累计运行次数")
