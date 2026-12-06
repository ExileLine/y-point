# -*- coding: utf-8 -*-
# @Time    : 2026-10-26 22:23:43
# @Author  : yangyuexiong
# @File    : agent_session.py

"""私有 Agent 的对话会话、当前模型及执行线程。"""

from sqlalchemy import Boolean, Index, Integer, JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import CustomBaseModel


class AgentSession(CustomBaseModel):
    __table_name__ = "agent_session"
    __table_args__ = (
        UniqueConstraint("thread_id", name="uq_yp_agent_session_thread_id"),
        Index("ix_yp_agent_session_workspace_turn", "workspace_thread_id", "workspace_turn"),
        {
            "comment": "智能体私有对话会话表",
        },
    )

    __enable_auto_id__ = False

    id: Mapped[str] = mapped_column(String(36), primary_key=True, comment="会话 ID")
    owner_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True, comment="会话所属用户 ID")
    agent_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True, comment="会话所属智能体 ID")
    workspace_thread_id: Mapped[str | None] = mapped_column(String(36), index=True, comment="所属工作区主对话 ID")
    workspace_turn: Mapped[int | None] = mapped_column(Integer, comment="所属主对话中的轮次序号")
    model_id: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="会话当前模型 ID；旧记录为空时从历史回填")
    thread_id: Mapped[str] = mapped_column(String(36), nullable=False, comment="专属检查点线程 ID")
    title: Mapped[str] = mapped_column(String(128), nullable=False, comment="会话标题")
    source_session_id: Mapped[str | None] = mapped_column(String(36), index=True, comment="分支来源会话 ID")
    source_run_id: Mapped[str | None] = mapped_column(String(36), comment="分支来源运行 ID")
    source_checkpoint_id: Mapped[str | None] = mapped_column(String(128), comment="分支来源终态检查点 ID")
    replayed_attachment: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), comment="分支已重读附件的版本与覆盖范围")
    branch_messages: Mapped[list | None] = mapped_column(JSON(none_as_null=True), deferred=True, comment="分支继承的公开纯文本轮次")
    archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, comment="是否已归档")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, comment="会话并发更新版本号")
    approval_policy: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="会话批准的 MCP 工具身份与版本集合；空值表示逐次询问")
    approval_policy_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1", comment="会话审批放行策略并发版本")
