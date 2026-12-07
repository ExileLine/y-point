# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 15:45:21
# @Author  : yangyuexiong
# @File    : workspace_chat.py

"""工作区主对话与轮次提交的输入约束。"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.core.enums import ApprovalDecision, SessionApprovalScope, WorkspaceMode
from app.schemas.sessions.agent_session import ArtifactId, CapabilitySelectionIn


class ThreadCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID = Field(description="客户端生成的主对话 ID，重试沿用", examples=["550e8400-e29b-41d4-a716-446655440000"])


class ThreadUpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    expected_version: int = Field(ge=1, strict=True, description="预期主对话版本", examples=[1])
    title: str | None = Field(default=None, min_length=1, max_length=128, description="主对话标题", examples=["十二月业务沟通"])
    archived: bool | None = Field(default=None, strict=True, description="归档或恢复主对话", examples=[True])
    model_id: int | None = Field(default=None, gt=0, strict=True, description="普通对话使用的模型 ID", examples=[1])


class WorkspaceApprovalAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_id: str = Field(min_length=1, max_length=128, description="待审批的动作标识", examples=["action-1"])
    decision: Literal[ApprovalDecision.APPROVE, ApprovalDecision.REJECT, ApprovalDecision.STOP] = Field(
        description="单项批准、拒绝或停止",
        examples=["approve"],
    )


class WorkspaceApprovalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approval_id: UUID = Field(description="本次待审批请求 ID", examples=["550e8400-e29b-41d4-a716-446655440000"])
    decision: ApprovalDecision = Field(description="本次审批决定", examples=["approve"])
    decisions: list[WorkspaceApprovalAction] | None = Field(default=None, description="按原顺序提交的逐项决定", examples=[[]])
    scope: SessionApprovalScope = Field(default=SessionApprovalScope.ONCE, description="批准动作的会话放行范围", examples=["once"])


class DispatchIn(CapabilitySelectionIn):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    mode: WorkspaceMode = Field(description="主对话协同模式", examples=["auto"])
    request_id: UUID = Field(description="本次请求的稳定 UUID", examples=["550e8400-e29b-41d4-a716-446655440000"])
    expected_version: int = Field(ge=1, strict=True, description="主对话版本", examples=[1])
    message: str = Field(min_length=1, max_length=32768, description="用户任务或问题", examples=["生成本月销售额明细"])
    artifact_ids: list[ArtifactId] = Field(default_factory=list, max_length=5, description="本轮用户上传的附件", examples=[[]])
    context_artifact_ids: list[ArtifactId] = Field(default_factory=list, max_length=5, description="允许读取正文的附件", examples=[[]])
    member_ids: list[int] = Field(default_factory=list, description="协作可使用的参与者范围", examples=[[1, 2]])
    consult_all: bool = Field(default=False, description="向所有指定成员发送同一问题", examples=[True])
    resume_turn: int | None = Field(default=None, ge=1, strict=True, description="显式继续的原轮次", examples=[1])
    agent_id: int | None = Field(default=None, gt=0, strict=True, description="指定模式中处理普通任务的成员 ID", examples=[1])
