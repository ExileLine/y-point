# @Time    : 2026-12-10 16:00:00
# @Author  : yangyuexiong
# @File    : session.py

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.enums import RunTriggerType, SessionState, ThinkingMode


class SessionCreateIn(BaseModel):
    """创建会话请求契约。"""

    default_agent_uid: str | None = Field(default=None, max_length=64, description="默认主 Agent UID（留空取系统默认）", examples=["agt_default_coordinator"])
    team_uid: str | None = Field(default=None, max_length=64, description="可选：会话绑定的智能体团队 UID", examples=["team_builtin_data_report"])
    title: str | None = Field(default=None, max_length=255, description="会话标题", examples=["新对话"])


class SessionUpdateIn(BaseModel):
    """更新会话请求契约。"""

    title: str | None = Field(default=None, max_length=255, description="会话标题", examples=["多 Agent 方案调研"])
    state: SessionState | None = Field(default=None, description="会话状态", examples=[SessionState.ACTIVE])
    default_agent_uid: str | None = Field(default=None, max_length=64, description="切换默认主 Agent UID", examples=["agt_default_coordinator"])
    team_uid: str | None = Field(default=None, max_length=64, description="切换或清空（传 null）绑定的智能体团队 UID", examples=[None])


class SessionRunCreateIn(BaseModel):
    """解耦方式在指定会话创建运行的请求契约。"""

    message: str = Field(min_length=1, description="用户输入内容", examples=["请调研竞品定价策略"])
    agent_uid: str | None = Field(default=None, max_length=64, description="本次运行指定 Agent UID", examples=["agt_default_coordinator"])
    team_uid: str | None = Field(default=None, max_length=64, description="可选：本次运行指定智能体团队 UID", examples=[None])
    thinking_mode: ThinkingMode = Field(default=ThinkingMode.AUTO, description="思考模式", examples=[ThinkingMode.AUTO])
    idempotency_key: str | None = Field(default=None, max_length=128, description="提交幂等键", examples=["req_001"])
    trigger_type: RunTriggerType = Field(default=RunTriggerType.USER_MESSAGE, description="触发来源", examples=[RunTriggerType.USER_MESSAGE])
    resumed_from_run_uid: str | None = Field(default=None, max_length=64, description="失败续聊来源 Run UID", examples=[None])


class SessionOut(BaseModel):
    """会话摘要响应契约。"""

    model_config = ConfigDict(from_attributes=True)

    session_uid: str = Field(description="会话 UID", examples=["sess_xxx"])
    default_agent_uid: str = Field(description="默认主 Agent UID", examples=["agt_default_coordinator"])
    team_uid: str | None = Field(default=None, description="绑定的智能体团队 UID", examples=[None])
    title: str | None = Field(default=None, description="会话标题", examples=["新对话"])
    state: str = Field(description="会话状态", examples=["active"])
    active_run_uid: str | None = Field(default=None, description="当前活跃 Run UID", examples=[None])
    last_run_uid: str | None = Field(default=None, description="最近一次 Run UID", examples=[None])
    last_message_seq: int = Field(description="最大消息序号", examples=[0])
    context_summary: str | None = Field(default=None, description="压缩摘要", examples=[None])
    metadata_json: dict[str, Any] = Field(default_factory=dict, description="元数据", examples=[{}])


class MessageFeedbackIn(BaseModel):
    """消息点赞/点踩反馈入参。"""

    rating: Literal["like", "dislike", "none"] = Field(..., description="反馈类型：like/dislike/none（清除）", examples=["like"])
    tags: list[str] = Field(default_factory=list, description="点踩快捷原因标签", examples=[["逻辑不清晰"]])
    reason: str | None = Field(default=None, max_length=500, description="补充说明文本", examples=["希望给出更具体的步骤"])


class SessionCompactIn(BaseModel):
    """手动触发会话上下文压缩入参。"""

    keep_recent_turns: int = Field(default=2, ge=0, le=20, description="保留最近完整轮次数", examples=[2])


class SessionForkIn(BaseModel):
    """分叉或编辑重发会话请求入参。"""

    up_to_message_uid: str | None = Field(
        default=None,
        max_length=64,
        description="分叉锚点消息 UID（留空则克隆整段会话）",
        examples=["msg_xxx"],
    )
    include_target: bool = Field(
        default=True,
        description="是否包含锚点消息本身；节点分叉传 True，编辑重发传 False",
        examples=[True],
    )
    title: str | None = Field(default=None, max_length=255, description="自定义新分支会话标题", examples=[None])


class RunContextSupplementIn(BaseModel):
    """运行中动态补充上下文入参。"""

    message: str = Field(
        default="",
        max_length=16000,
        description="运行中动态补充的上下文或追加要求",
        examples=["补充：仅聚焦华东二号仓，并对比 97.5% SLA 红线"],
    )
    attachment_uids: list[str] = Field(default_factory=list, description="本次补充附带的附件 UID 列表", examples=[[]])
    mode: Literal["steer", "when_idle"] = Field(
        default="steer",
        description="注入时机：steer 立即在下一步模型请求前注入；when_idle 在当前输出收尾后注入",
        examples=["steer"],
    )
