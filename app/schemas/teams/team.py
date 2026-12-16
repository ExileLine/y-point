# @Time    : 2026-12-16 20:05:00
# @Author  : yangyuexiong
# @File    : team.py

from pydantic import BaseModel, Field, field_validator

from app.core.enums import AgentVisibility, TeamCollaborationMode, TeamMemberRoleKind


class TeamMemberSpecIn(BaseModel):
    """已有 Agent 加入团队的成员分工配置。"""

    agent_uid: str = Field(min_length=1, max_length=64, description="已有 Agent UID")
    role_title: str = Field(default="", max_length=128, description="团队内岗位称呼（留空取 Agent 名称）")
    role_kind: TeamMemberRoleKind = Field(default=TeamMemberRoleKind.SPECIALIST, description="岗位性质（specialist / reviewer）")
    responsibility: str = Field(default="", max_length=512, description="在该团队中承担的具体职责")
    sort_order: int = Field(default=0, ge=0, le=999, description="展示与默认排序权重")


class RecruitMemberSpecIn(BaseModel):
    """招兵买马：随团队创建或编辑时同步新建的专属子 Agent 定义。"""

    name: str = Field(min_length=1, max_length=128, description="新专家 Agent 显示名称")
    code: str | None = Field(default=None, max_length=64, description="可选唯一编码（留空自动生成）")
    role_title: str = Field(default="", max_length=128, description="团队内岗位名称（留空默认同 name）")
    role_kind: TeamMemberRoleKind = Field(default=TeamMemberRoleKind.SPECIALIST, description="岗位性质（specialist / reviewer）")
    description: str = Field(default="", max_length=512, description="Agent 能力定位简介")
    responsibility: str = Field(default="", max_length=512, description="团队内分工职责说明")
    system_prompt: str = Field(default="", max_length=16000, description="专家系统提示词（留空将根据职责自动生成）")
    tags: list[str] = Field(default_factory=list, description="能力标签列表")
    model_uid: str | None = Field(default=None, max_length=64, description="可选绑定模型 UID（留空跟随系统默认模型）")
    kb_uids: list[str] = Field(default_factory=list, description="可选绑定的知识库 UID 列表")
    skill_uids: list[str] = Field(default_factory=list, description="可选绑定的技能 UID 列表")
    tool_uids: list[str] = Field(default_factory=list, description="可选绑定的自定义工具 UID 列表")

    @field_validator("tags", "kb_uids", "skill_uids", "tool_uids")
    @classmethod
    def _clean_str_list(cls, value: list[str]) -> list[str]:
        return [str(v).strip() for v in (value or []) if str(v).strip()]


class TeamSopStepIn(BaseModel):
    """轻量声明式 SOP 顺序接力阶段定义（pipeline 模式使用）。"""

    step_id: str | None = Field(default=None, max_length=64, description="阶段 ID（留空自动生成）")
    title: str = Field(min_length=1, max_length=128, description="阶段名称（如「资料与指标调研」）")
    agent_uid: str | None = Field(default=None, max_length=64, description="执行该阶段的成员 Agent UID")
    member_ref: str | None = Field(
        default=None,
        max_length=128,
        description="可选：按成员名称/岗位名/编码引用（支持引用本次同步招募的新专家）",
    )
    instruction: str = Field(default="", max_length=2000, description="本阶段交付要求与上下游衔接说明")
    require_confirmation: bool = Field(default=False, description="本阶段完成后是否暂停并通过 ask_user 请人类确认再继续")


class AgentTeamCreateIn(BaseModel):
    """创建智能体团队入参契约（支持挂载已有 Agent 与同步招新专家）。"""

    name: str = Field(min_length=1, max_length=128, description="团队名称", examples=["电商经营分析团队"])
    code: str | None = Field(default=None, max_length=64, description="可选团队唯一编码（留空自动生成）")
    description: str = Field(default="", max_length=512, description="团队职责与适用场景简介")
    avatar_icon: str | None = Field(default=None, max_length=64, description="团队图标标识")
    tags: list[str] = Field(default_factory=list, description="团队标签列表")
    visibility: AgentVisibility = Field(default=AgentVisibility.PRIVATE, description="可见范围（private / workspace / public）")
    is_enabled: bool = Field(default=True, description="是否启用该团队")
    coordinator_agent_uid: str | None = Field(default=None, max_length=64, description="团队助理/协调者 Agent UID（留空取全局默认协调助手）")
    collaboration_mode: TeamCollaborationMode = Field(
        default=TeamCollaborationMode.COORDINATOR,
        description="协作模式：coordinator / pipeline / parallel_review",
    )
    members: list[TeamMemberSpecIn] = Field(default_factory=list, description="已有 Agent 成员列表")
    recruit_members: list[RecruitMemberSpecIn] = Field(default_factory=list, description="同步新建并招募加入团队的新专家列表")
    sop_steps: list[TeamSopStepIn] = Field(default_factory=list, description="顺序接力 SOP 阶段列表（pipeline 模式）")
    reviewer_agent_uid: str | None = Field(default=None, max_length=64, description="门下省质检审核官 Agent UID（parallel_review 模式）")
    reviewer_member_ref: str | None = Field(
        default=None,
        max_length=128,
        description="可选：按成员名称/岗位名/编码指定质检审核官（支持引用本次同步招募的专家）",
    )
    max_review_rounds: int = Field(default=1, ge=0, le=3, description="质检不通过时最大打回重做轮数（0-3）")
    shared_kb_uids: list[str] = Field(default_factory=list, description="团队共享知识库 UID 列表")
    shared_skill_uids: list[str] = Field(default_factory=list, description="团队共享技能 UID 列表")
    shared_instructions: str = Field(default="", max_length=12000, description="团队章程、输出规范与共享约束")

    @field_validator("tags", "shared_kb_uids", "shared_skill_uids")
    @classmethod
    def _clean_list(cls, value: list[str]) -> list[str]:
        return [str(v).strip() for v in (value or []) if str(v).strip()]


class AgentTeamUpdateIn(BaseModel):
    """更新智能体团队入参契约（按传参字段局部更新）。"""

    name: str | None = Field(default=None, min_length=1, max_length=128, description="团队名称")
    description: str | None = Field(default=None, max_length=512, description="团队简介")
    avatar_icon: str | None = Field(default=None, max_length=64, description="团队图标标识")
    tags: list[str] | None = Field(default=None, description="团队标签列表")
    visibility: AgentVisibility | None = Field(default=None, description="可见范围")
    is_enabled: bool | None = Field(default=None, description="是否启用")
    coordinator_agent_uid: str | None = Field(default=None, max_length=64, description="团队助理/协调者 Agent UID")
    collaboration_mode: TeamCollaborationMode | None = Field(default=None, description="协作模式")
    members: list[TeamMemberSpecIn] | None = Field(default=None, description="全量替换团队成员列表（为空表示清空已有成员）")
    recruit_members: list[RecruitMemberSpecIn] | None = Field(default=None, description="追加招募并新建的专家列表")
    sop_steps: list[TeamSopStepIn] | None = Field(default=None, description="顺序接力 SOP 阶段列表")
    reviewer_agent_uid: str | None = Field(default=None, max_length=64, description="质检审核官 Agent UID")
    reviewer_member_ref: str | None = Field(default=None, max_length=128, description="按成员名称/编码指定质检审核官")
    max_review_rounds: int | None = Field(default=None, ge=0, le=3, description="最大质检打回重做轮数")
    shared_kb_uids: list[str] | None = Field(default=None, description="团队共享知识库 UID 列表")
    shared_skill_uids: list[str] | None = Field(default=None, description="团队共享技能 UID 列表")
    shared_instructions: str | None = Field(default=None, max_length=12000, description="团队章程与共享约束")


class AgentTeamCloneIn(BaseModel):
    """克隆内置模板或已有团队入参。"""

    name: str | None = Field(default=None, max_length=128, description="新团队名称（留空自动追加「（副本）」）")
    description: str | None = Field(default=None, max_length=512, description="可选覆盖简介")
