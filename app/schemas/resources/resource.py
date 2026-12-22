# @Time    : 2026-12-10 16:00:00
# @Author  : yangyuexiong
# @File    : resource.py

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.core.enums import KnowledgeBaseState, KnowledgeRetrievalMode, SkillState


class SkillCreateIn(BaseModel):
    """注册技能最小请求契约。"""

    code: str = Field(min_length=1, max_length=128, description="技能唯一编码", examples=["sql_audit"])
    name: str = Field(min_length=1, max_length=128, description="技能名称", examples=["SQL 审查规范"])
    description: str = Field(default="", max_length=512, description="触发说明", examples=["用于审查慢查询与索引"])
    version: str = Field(default="1.0.0", max_length=32, description="版本号", examples=["1.0.0"])
    state: SkillState = Field(default=SkillState.ACTIVE, description="技能状态", examples=[SkillState.ACTIVE])
    allow_auto_match: bool = Field(default=True, description="是否允许对话自动匹配", examples=[True])
    is_enabled: bool = Field(default=True, description="是否启用", examples=[True])
    instructions_markdown: str | None = Field(default=None, description="技能指令正文", examples=["优先检查全表扫描。"])
    scripts_require_approval: bool = Field(default=True, description="技能包脚本是否默认需人工审批", examples=[True])
    tags_json: list[str] = Field(default_factory=list, description="标签", examples=[["数据库"]])
    is_shared: bool = Field(default=False, description="是否设为团队共享（仅平台管理员可开启）", examples=[False])


class SkillUpdateIn(BaseModel):
    """更新技能请求契约。"""

    name: str | None = Field(default=None, min_length=1, max_length=128, description="技能名称", examples=["SQL 审查规范"])
    description: str | None = Field(default=None, max_length=512, description="触发说明", examples=["用于审查慢查询"])
    version: str | None = Field(default=None, max_length=32, description="版本号", examples=["1.0.1"])
    state: SkillState | None = Field(default=None, description="技能状态", examples=[SkillState.ACTIVE])
    allow_auto_match: bool | None = Field(default=None, description="是否允许对话自动匹配", examples=[True])
    is_enabled: bool | None = Field(default=None, description="是否启用", examples=[True])
    instructions_markdown: str | None = Field(default=None, description="技能指令正文", examples=[None])
    scripts_require_approval: bool | None = Field(default=None, description="技能包脚本是否默认需人工审批", examples=[True])
    tags_json: list[str] | None = Field(default=None, description="标签", examples=[["数据库"]])
    is_shared: bool | None = Field(default=None, description="是否设为团队共享（仅平台管理员可切换）", examples=[False])


class SkillOut(BaseModel):
    """技能响应契约。"""

    model_config = ConfigDict(from_attributes=True)

    skill_uid: str = Field(description="技能 UID", examples=["skl_xxx"])
    code: str = Field(description="技能编码", examples=["sql_audit"])
    name: str = Field(description="技能名称", examples=["SQL 审查规范"])
    description: str = Field(description="触发说明", examples=[""])
    version: str = Field(description="版本号", examples=["1.0.0"])
    state: str = Field(description="状态", examples=["active"])
    allow_auto_match: bool = Field(default=True, description="是否允许对话自动匹配", examples=[True])
    is_enabled: bool = Field(description="是否启用", examples=[True])
    instructions_markdown: str | None = Field(default=None, description="指令正文", examples=[None])
    package_uri: str | None = Field(default=None, description="技能包存储路径", examples=[None])
    package_manifest_json: list[dict[str, Any]] = Field(default_factory=list, description="技能包文件清单", examples=[[]])
    scripts_require_approval: bool = Field(default=True, description="技能包脚本是否默认需人工审批", examples=[True])
    tags_json: list[str] = Field(default_factory=list, description="标签", examples=[[]])
    is_shared: bool = Field(default=False, description="是否为团队共享技能", examples=[False])
    can_manage: bool = Field(default=True, description="当前用户是否可编辑/删除该技能", examples=[True])


class KnowledgeBaseCreateIn(BaseModel):
    """注册知识库最小请求契约。"""

    code: str = Field(min_length=1, max_length=64, description="知识库唯一编码", examples=["arch_docs"])
    name: str = Field(min_length=1, max_length=128, description="知识库名称", examples=["架构文档库"])
    description: str = Field(default="", max_length=512, description="内容领域描述", examples=["系统设计文档"])
    state: KnowledgeBaseState = Field(default=KnowledgeBaseState.READY, description="就绪状态", examples=[KnowledgeBaseState.READY])
    allow_auto_match: bool = Field(default=True, description="是否允许对话自动匹配", examples=[True])
    is_enabled: bool = Field(default=True, description="是否启用", examples=[True])
    embedding_model_uid: str | None = Field(default=None, max_length=64, description="Embedding 模型 UID", examples=[None])
    default_retrieval_mode: KnowledgeRetrievalMode = Field(
        default=KnowledgeRetrievalMode.HYBRID,
        description="默认检索模式",
        examples=[KnowledgeRetrievalMode.HYBRID],
    )
    is_shared: bool = Field(default=False, description="是否设为团队共享（仅平台管理员可开启）", examples=[False])


class KnowledgeBaseUpdateIn(BaseModel):
    """更新知识库请求契约。"""

    name: str | None = Field(default=None, min_length=1, max_length=128, description="知识库名称", examples=["架构文档库"])
    description: str | None = Field(default=None, max_length=512, description="内容领域描述", examples=["系统设计文档"])
    state: KnowledgeBaseState | None = Field(default=None, description="就绪状态", examples=[KnowledgeBaseState.READY])
    allow_auto_match: bool | None = Field(default=None, description="是否允许对话自动匹配", examples=[True])
    is_enabled: bool | None = Field(default=None, description="是否启用", examples=[True])
    embedding_model_uid: str | None = Field(default=None, max_length=64, description="Embedding 模型 UID", examples=[None])
    default_retrieval_mode: KnowledgeRetrievalMode | None = Field(default=None, description="默认检索模式", examples=[KnowledgeRetrievalMode.HYBRID])
    is_shared: bool | None = Field(default=None, description="是否设为团队共享（仅平台管理员可切换）", examples=[False])


class KnowledgeBaseOut(BaseModel):
    """知识库响应契约。"""

    model_config = ConfigDict(from_attributes=True)

    kb_uid: str = Field(description="知识库 UID", examples=["kb_xxx"])
    code: str = Field(description="知识库编码", examples=["arch_docs"])
    name: str = Field(description="知识库名称", examples=["架构文档库"])
    description: str = Field(description="领域描述", examples=[""])
    state: str = Field(description="状态", examples=["ready"])
    allow_auto_match: bool = Field(default=True, description="是否允许对话自动匹配", examples=[True])
    is_enabled: bool = Field(description="是否启用", examples=[True])
    embedding_model_uid: str | None = Field(default=None, description="Embedding 模型 UID", examples=[None])
    default_retrieval_mode: str = Field(description="默认检索模式", examples=["hybrid"])
    document_count: int = Field(description="文档数", examples=[0])
    is_shared: bool = Field(default=False, description="是否为团队共享知识库", examples=[False])
    can_manage: bool = Field(default=True, description="当前用户是否可编辑/删除/维护该知识库", examples=[True])


class SkillFileUpdateIn(BaseModel):
    """在线编辑技能包内文本文件入参。"""

    path: str = Field(min_length=1, max_length=255, description="包内相对路径，例如 SKILL.md 或 scripts/analyze.py")
    content: str = Field(..., max_length=131072, description="完整 UTF-8 文本内容（上限 128 KB）")


class SkillScriptTestRunIn(BaseModel):
    """在线沙箱试运行技能包脚本入参。"""

    script_path: str = Field(min_length=1, max_length=255, description="scripts/ 下的脚本相对路径，例如 scripts/run.py")
    arguments: dict[str, Any] = Field(default_factory=dict, description="传给脚本的 JSON 参数对象（YP_TOOL_ARGS_JSON）")
    cli_args: list[str] | None = Field(default=None, description="可选命令行参数列表")
    timeout_seconds: int = Field(default=30, ge=1, le=120, description="执行超时秒数（1-120）")


class SkillMatchDiagnoseIn(BaseModel):
    """技能自动匹配诊断测试入参。"""

    message: str = Field(min_length=1, max_length=2000, description="模拟用户输入消息")
    max_auto_skills: int = Field(default=5, ge=1, le=10, description="最多返回自动匹配 Top-K 数量")


class KbRetrieveIn(BaseModel):
    """知识库在线召回测试入参。"""

    query: str = Field(min_length=1, max_length=1000, description="测试检索问题", examples=["如何配置 Redis 分布式事件总线？"])
    top_k: int = Field(default=5, ge=1, le=20, description="返回最大切片数", examples=[5])
    score_threshold: float = Field(default=0.0, ge=0.0, le=1.0, description="最低相关度阈值", examples=[0.0])
    retrieval_mode: KnowledgeRetrievalMode | None = Field(default=None, description="临时覆盖检索模式", examples=[KnowledgeRetrievalMode.HYBRID])
