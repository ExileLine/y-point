# @Time    : 2026-12-23 09:38:00
# @Author  : yangyuexiong
# @File    : workshop_project.py

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, Index, Integer, String, Text, false
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel, ShanghaiDateTime


class WorkshopProject(CustomBaseModel):
    """长程作业与超长文档工坊工程主表（支持专著书籍、白皮书、手册与批量专题报告）。"""

    __table_name__ = "workshop_project"
    __table_args__ = (
        Index("uq_yp_workshop_project_uid", "project_uid", unique=True),
        Index("idx_yp_workshop_proj_owner_state", "owner_id", "state"),
        {
            "comment": "长程作业与超长文档工坊工程主表",
        },
    )

    project_uid: Mapped[str] = mapped_column(String(64), nullable=False, comment="工程唯一标识")
    owner_id: Mapped[int] = mapped_column(BigInteger, nullable=False, comment="归属用户 ID")
    title: Mapped[str] = mapped_column(String(255), nullable=False, comment="书名或长文档标题")
    topic_prompt: Mapped[str] = mapped_column(Text, nullable=False, comment="创作主题与核心内容要求")
    doc_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="book",
        comment="文档类型（book / whitepaper / handbook / batch_report）",
    )
    style_guide: Mapped[str] = mapped_column(Text, nullable=False, default="", comment="统一文风、受众与写作约束")
    glossary_json: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
        comment="全局核心术语与约定映射",
    )
    target_total_words: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=30000,
        comment="目标总字数",
    )
    agent_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="绑定主笔 Agent UID")
    model_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="指定执行模型 UID")
    kb_uids_json: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        comment="关联参考知识库 UID 列表",
    )
    enable_web_search: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
        comment="是否开启每节撰写前联网补充检索",
    )
    state: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="draft",
        comment="工程生命周期状态（draft / generating_outline / outline_ready / running / paused / completed / failed）",
    )
    total_sections: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="总小节数")
    completed_sections: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="已完成小节数")
    failed_sections: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="失败小节数")
    actual_word_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="已产出累计字数")
    current_section_uid: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        comment="当前正在撰写的小节 UID",
    )
    session_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="归档交付会话 UID")
    last_run_uid: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="最新交付或告警关联 Run UID")
    markdown_artifact_uid: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        comment="最新合稿 Markdown 产物 UID",
    )
    docx_artifact_uid: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        comment="最新合稿 Word (.docx) 产物 UID",
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True, comment="最近错误摘要")
    started_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), nullable=True, comment="开始撰写时间")
    finished_at: Mapped[datetime | None] = mapped_column(ShanghaiDateTime(), nullable=True, comment="完成交付时间")
