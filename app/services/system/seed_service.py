# @Time    : 2026-12-10 15:58:00
# @Author  : yangyuexiong
# @File    : seed_service.py

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import (
    AgentVisibility,
    ApprovalPolicy,
    KnowledgeBaseState,
    KnowledgeRetrievalMode,
    LoginType,
    ModelCapability,
    ModelConfigState,
    ModelProviderType,
    PromptMergeStrategy,
    SkillLoadMode,
    SkillState,
    ThinkingMode,
    ToolCallability,
    ToolExecutionType,
    ToolRiskLevel,
    ToolSourceType,
)
from app.models.admin import Admin
from app.models.agents.agent_profile import AgentProfile
from app.models.knowledge.agent_kb_binding import AgentKbBinding
from app.models.knowledge.knowledge_base import KnowledgeBase
from app.models.llm.model_config import ModelConfig
from app.models.llm.model_provider import ModelProvider
from app.models.prompts.prompt_template import PromptTemplate
from app.models.skills.agent_skill_binding import AgentSkillBinding
from app.models.skills.skill_definition import SkillDefinition
from app.models.tools.agent_tool_binding import AgentToolBinding
from app.models.tools.tool_definition import ToolDefinition


DEFAULT_COORDINATOR_UID = "agt_default_coordinator"
DEFAULT_COORDINATOR_CODE = "default_coordinator"

DEFAULT_RUNTIME_SETTINGS = {
    "thinking_mode": ThinkingMode.ENABLED,
    "reasoning_effort": "medium",
    "max_steps": 30,
    "max_subagent_depth": 3,
    "max_concurrent_subagents": 5,
    "run_timeout_seconds": 600,
    "tool_timeout_seconds": 30,
    "approval_policy": ApprovalPolicy.ON_RISKY_TOOLS,
    "artifact_offload_threshold_bytes": 8192,
    "context_compaction_trigger_ratio": 0.75,
    "keep_recent_turns": 6,
    "enable_planning": True,
    "enable_subagent_delegation": True,
    "enable_web_search": True,
}


async def ensure_default_coordinator_agent(db: AsyncSession) -> AgentProfile:
    """在任何环境启动初始化时幂等保证全局唯一的默认主 Agent 存在，且不覆盖用户已有自定义配置。"""
    coordinator = (
        await db.execute(select(AgentProfile).where(AgentProfile.agent_uid == DEFAULT_COORDINATOR_UID, AgentProfile.is_deleted == 0))
    ).scalars().first()
    if not coordinator:
        coordinator = (
            await db.execute(select(AgentProfile).where(AgentProfile.is_default.is_(True), AgentProfile.is_deleted == 0).order_by(AgentProfile.id.asc()))
        ).scalars().first()

    if not coordinator:
        default_model = (
            await db.execute(
                select(ModelConfig)
                .where(ModelConfig.is_deleted == 0, ModelConfig.is_enabled.is_(True))
                .order_by(ModelConfig.is_default.desc(), ModelConfig.id.asc())
            )
        ).scalars().first()
        model_uid = default_model.model_uid if default_model else "mdl_demo_multi_agent"
        coordinator = AgentProfile(
            agent_uid=DEFAULT_COORDINATOR_UID,
            code=DEFAULT_COORDINATOR_CODE,
            name="Y-Point 协调助手",
            description="全局唯一默认主 Agent，擅长拆解复杂任务并在对话中按用户消息动态匹配调用最合适的子 Agent 协同完成。",
            tags_json=["默认主 Agent", "多 Agent 协同"],
            is_default=True,
            visibility=AgentVisibility.PUBLIC,
            is_enabled=True,
            config_version=1,
            model_uid=model_uid,
            system_prompt=(
                "你是 Y-Point 全局默认主 Agent。面对任务时，先拆解清晰步骤并持续更新进度，"
                "根据用户消息语义从动态匹配的候选子 Agent 中按需委派专业分工，最后汇总结构化结论。"
            ),
            prompt_merge_strategy=PromptMergeStrategy.APPEND_HARNESS,
            runtime_settings_json=DEFAULT_RUNTIME_SETTINGS,
        )
        db.add(coordinator)
        await db.flush()
        logger.info("已自动初始化全局唯一默认主 Agent: agt_default_coordinator")
    else:
        coordinator.is_default = True
        coordinator.is_enabled = True

    other_defaults = (
        await db.execute(
            select(AgentProfile).where(
                AgentProfile.is_default.is_(True),
                AgentProfile.agent_uid != coordinator.agent_uid,
            )
        )
    ).scalars().all()
    for other in other_defaults:
        other.is_default = False

    await db.commit()
    await db.refresh(coordinator)
    return coordinator


BUILTIN_PROMPT_TEMPLATES: list[dict] = [
    {
        "template_uid": "tpl_builtin_review",
        "command": "review",
        "name": "代码质量与安全审查",
        "description": "从 Bug、边界条件、安全隐患、性能瓶颈与可维护性维度审查代码并给出修复示例",
        "category": "研发",
        "content": (
            "请对以下代码进行全面审查，重点关注：\n"
            "1) 潜在 Bug 与边界条件；\n"
            "2) 安全隐患与权限/注入风险；\n"
            "3) 性能瓶颈与并发问题；\n"
            "4) 可维护性与改进建议（请给出修复代码示例）。\n\n"
            "{{粘贴代码或 Git Diff}}"
        ),
        "default_thinking_mode": "enabled",
    },
    {
        "template_uid": "tpl_builtin_prd",
        "command": "prd",
        "name": "需求拆解与技术方案评审",
        "description": "将业务需求拆解为架构、数据模型、关键接口、异常边界与分阶段落地计划",
        "category": "产品与架构",
        "content": (
            "请帮我将以下业务需求拆解为可落地的技术方案，按以下结构输出：\n"
            "1) 核心目标与范围边界；\n"
            "2) 推荐架构与数据模型；\n"
            "3) 关键接口与异常边界；\n"
            "4) 分阶段实施计划与主要风险点。\n\n"
            "{{描述业务需求或粘贴文档}}"
        ),
        "default_thinking_mode": "enabled",
    },
    {
        "template_uid": "tpl_builtin_summary",
        "command": "summary",
        "name": "会议纪要与行动项提炼",
        "description": "将原始记录整理为结论摘要、讨论分歧、责任人行动项表格与待确认问题",
        "category": "协作效率",
        "content": (
            "请将以下记录整理为结构化会议纪要，包含：\n"
            "1) 核心结论摘要；\n"
            "2) 关键讨论与分歧点；\n"
            "3) 行动项清单（Markdown 表格：事项 / 负责人 / 截止时间 / 依赖）；\n"
            "4) 待确认遗留问题。\n\n"
            "{{粘贴会议记录或聊天文本}}"
        ),
        "default_thinking_mode": "auto",
    },
    {
        "template_uid": "tpl_builtin_sql",
        "command": "sql",
        "name": "SQL 性能诊断与索引优化",
        "description": "诊断慢查询执行计划，给出联合索引字段顺序、SQL 改写及大表治理建议",
        "category": "数据与存储",
        "content": (
            "请分析以下 SQL 查询与表结构，给出：\n"
            "1) 执行计划瓶颈诊断；\n"
            "2) 推荐联合索引设计与字段顺序理由；\n"
            "3) SQL 改写优化版本；\n"
            "4) 大表数据量下的分批或归档建议。\n\n"
            "{{粘贴 SQL、表结构或 EXPLAIN 结果}}"
        ),
        "default_thinking_mode": "enabled",
    },
    {
        "template_uid": "tpl_builtin_translate",
        "command": "translate",
        "name": "技术文档中英专业互译",
        "description": "中英自动互译，保持技术术语准确并完整保留 Markdown 格式与代码块",
        "category": "文档写作",
        "content": (
            "请将以下技术内容进行中英专业互译（中文译英文、英文译中文），要求：\n"
            "术语准确、符合技术文档表达习惯，完整保留 Markdown 格式与代码块不翻译：\n\n"
            "{{粘贴待翻译文本}}"
        ),
        "default_thinking_mode": "disabled",
    },
]


async def ensure_default_prompt_templates(db: AsyncSession) -> None:
    """幂等初始化内置团队共享快捷 Prompt 模板（若管理员已删除则不重新复活）。"""
    created = 0
    for spec in BUILTIN_PROMPT_TEMPLATES:
        exists = (
            await db.execute(select(PromptTemplate).where(PromptTemplate.template_uid == spec["template_uid"]))
        ).scalars().first()
        if exists:
            continue
        db.add(
            PromptTemplate(
                template_uid=spec["template_uid"],
                command=spec["command"],
                name=spec["name"],
                description=spec["description"],
                category=spec["category"],
                content=spec["content"],
                default_subagent_uids_json=[],
                default_thinking_mode=spec.get("default_thinking_mode"),
                usage_count=0,
                is_enabled=True,
                owner_id=None,
            )
        )
        created += 1
    if created:
        await db.commit()
        logger.info(f"已自动初始化 {created} 条内置快捷 Prompt 模板")


async def seed_dev_defaults(db: AsyncSession) -> None:
    """在本地开发环境下幂等初始化默认管理员、演示模型、默认协调 Agent 与专家子 Agent。"""
    admin = (await db.execute(select(Admin).where(Admin.username == "admin", Admin.is_deleted == 0))).scalars().first()
    if not admin:
        admin = Admin(
            username="admin",
            password="",
            nickname="系统管理员",
            mail="admin@y-point.local",
            login_type=LoginType.many,
            is_tourist=1,
            remark="开发环境默认初始化管理员",
        )
        await admin.set_password("admin123")
        db.add(admin)
        await db.flush()
        logger.info("已初始化默认管理员账号: admin / admin123")

    provider = (await db.execute(select(ModelProvider).where(ModelProvider.code == "local_demo", ModelProvider.is_deleted == 0))).scalars().first()
    if not provider:
        provider = ModelProvider(
            provider_uid="prv_local_demo",
            code="local_demo",
            name="本地多 Agent 演示引擎",
            provider_type=ModelProviderType.OPENAI_COMPATIBLE,
            base_url="http://127.0.0.1/demo",
            is_enabled=True,
            is_default=True,
            owner_id=None,
            remark="无需外部 API Key 即可完整体验任务拆解、思考流、子 Agent 协同与 SSE 恢复",
        )
        db.add(provider)
        await db.flush()
    elif provider.owner_id is not None:
        provider.owner_id = None

    model = (await db.execute(select(ModelConfig).where(ModelConfig.model_uid == "mdl_demo_multi_agent", ModelConfig.is_deleted == 0))).scalars().first()
    if not model:
        model = ModelConfig(
            model_uid="mdl_demo_multi_agent",
            provider_uid=provider.provider_uid,
            model_code="yp-demo-multi-agent",
            display_name="Y-Point Demo（多 Agent 本地演示模型）",
            state=ModelConfigState.ACTIVE,
            is_enabled=True,
            is_default=True,
            capabilities_json=[
                ModelCapability.CHAT,
                ModelCapability.REASONING,
                ModelCapability.TOOL_CALLING,
                ModelCapability.STRUCTURED_OUTPUT,
            ],
            supports_reasoning=True,
            supports_tools=True,
            supports_vision=False,
            max_output_tokens=8192,
            default_params_json={
                "temperature": 0.3,
            },
            sort_order=0,
        )
        db.add(model)
        await db.flush()

    default_tools = [
        {
            "tool_uid": "tol_web_search",
            "code": "web_search",
            "name": "联网检索",
            "description": "检索外部公开资料与竞品文档，返回结构化摘要。",
            "risk_level": ToolRiskLevel.READ_ONLY,
            "callability": ToolCallability.CALLABLE,
            "default_requires_approval": False,
        },
        {
            "tool_uid": "tol_data_query",
            "code": "data_query",
            "name": "指标查询",
            "description": "只读查询业务指标与统计摘要数据。",
            "risk_level": ToolRiskLevel.READ_ONLY,
            "callability": ToolCallability.CALLABLE,
            "default_requires_approval": False,
        },
        {
            "tool_uid": "tol_write_report",
            "code": "write_report_file",
            "name": "写入发布报告",
            "description": "将最终结论写入发布目录（高风险写操作，默认触发人工审批）。",
            "risk_level": ToolRiskLevel.WRITE_DESTRUCTIVE,
            "callability": ToolCallability.REQUIRES_APPROVAL,
            "default_requires_approval": True,
        },
    ]
    for item in default_tools:
        exists = (await db.execute(select(ToolDefinition).where(ToolDefinition.tool_uid == item["tool_uid"]))).scalars().first()
        if not exists:
            db.add(
                ToolDefinition(
                    tool_uid=item["tool_uid"],
                    code=item["code"],
                    name=item["name"],
                    description=item["description"],
                    source_type=ToolSourceType.BUILTIN_HARNESS,
                    execution_type=ToolExecutionType.PYTHON_BUILTIN,
                    risk_level=item["risk_level"],
                    callability=item["callability"],
                    input_schema_json={
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "查询或操作内容",
                            },
                        },
                        "required": ["query"],
                    },
                    execution_config_json={
                        "handler": f"builtin:{item['code']}",
                    },
                    default_requires_approval=item["default_requires_approval"],
                    timeout_seconds=30,
                    is_enabled=True,
                    is_builtin=True,
                    owner_id=None,
                )
            )
        elif exists.owner_id is not None:
            exists.owner_id = None
    await db.flush()

    await ensure_default_coordinator_agent(db)

    agents_seed = [
        {
            "agent_uid": "agt_research_specialist",
            "code": "research_specialist",
            "name": "调研专家",
            "description": "专注信息检索、竞品调研、市场价格对比与外部资料事实核验，擅长拆解调研维度并沉淀报告产物。",
            "system_prompt": "你是调研专家 Agent。接到任务后，先拆解调研维度并更新进度，再调用检索工具收集依据，最后沉淀结构化调研产物。",
            "tags": ["调研", "竞品", "检索", "市场分析", "对比报告"],
        },
        {
            "agent_uid": "agt_analysis_specialist",
            "code": "analysis_specialist",
            "name": "方案分析专家",
            "description": "专注系统架构选型、技术方案权衡、风险评估与研发落地路线拆解，擅长输出对比矩阵与工程建议。",
            "system_prompt": "你是方案分析专家 Agent。接到任务后先列分析框架与检查点，逐步推演风险与收益，输出可落地建议。",
            "tags": ["架构", "方案分析", "选型", "风险评估", "技术对比"],
        },
    ]

    for spec in agents_seed:
        exists = (await db.execute(select(AgentProfile).where(AgentProfile.agent_uid == spec["agent_uid"]))).scalars().first()
        if not exists:
            db.add(
                AgentProfile(
                    agent_uid=spec["agent_uid"],
                    code=spec["code"],
                    name=spec["name"],
                    description=spec["description"],
                    tags_json=spec["tags"],
                    is_default=False,
                    visibility=AgentVisibility.WORKSPACE,
                    is_enabled=True,
                    config_version=1,
                    model_uid=model.model_uid,
                    system_prompt=spec["system_prompt"],
                    prompt_merge_strategy=PromptMergeStrategy.APPEND_HARNESS,
                    runtime_settings_json=DEFAULT_RUNTIME_SETTINGS,
                    owner_id=None,
                )
            )
    await db.flush()

    tool_bindings = [
        ("agt_default_coordinator", "tol_web_search", 0),
        ("agt_default_coordinator", "tol_write_report", 1),
        ("agt_research_specialist", "tol_web_search", 0),
        ("agt_analysis_specialist", "tol_data_query", 0),
    ]
    for agt_uid, tol_uid, order in tool_bindings:
        exists = (
            await db.execute(
                select(AgentToolBinding).where(
                    AgentToolBinding.agent_uid == agt_uid,
                    AgentToolBinding.tool_uid == tol_uid,
                )
            )
        ).scalars().first()
        if not exists:
            db.add(
                AgentToolBinding(
                    agent_uid=agt_uid,
                    tool_uid=tol_uid,
                    is_enabled=True,
                    sort_order=order,
                )
            )

    skill = (await db.execute(select(SkillDefinition).where(SkillDefinition.skill_uid == "skl_structured_report"))).scalars().first()
    if not skill:
        db.add(
            SkillDefinition(
                skill_uid="skl_structured_report",
                code="structured_report",
                name="结构化结论输出规范",
                description="在输出复杂调研与决策报告时按背景、对比矩阵、推荐与风险组织内容。",
                version="1.0.0",
                state=SkillState.ACTIVE,
                is_enabled=True,
                instructions_markdown="输出最终报告时，优先给出核心结论，其次列出对比表与可执行下一步。",
                tags_json=["报告", "规范"],
                owner_id=None,
            )
        )
        db.add(
            AgentSkillBinding(
                agent_uid="agt_default_coordinator",
                skill_uid="skl_structured_report",
                load_mode=SkillLoadMode.ON_DEMAND,
                is_enabled=True,
                sort_order=0,
            )
        )
    elif skill.owner_id is not None:
        skill.owner_id = None

    kb = (await db.execute(select(KnowledgeBase).where(KnowledgeBase.kb_uid == "kb_platform_docs"))).scalars().first()
    if not kb:
        db.add(
            KnowledgeBase(
                kb_uid="kb_platform_docs",
                code="platform_docs",
                name="Y-Point 架构与产品文档库",
                description="沉淀系统架构、接口契约与研发规范文档（Phase 2B 最小注册示例）。",
                state=KnowledgeBaseState.READY,
                is_enabled=True,
                default_retrieval_mode=KnowledgeRetrievalMode.HYBRID,
                document_count=2,
                owner_id=None,
            )
        )
        db.add(
            AgentKbBinding(
                agent_uid="agt_default_coordinator",
                kb_uid="kb_platform_docs",
                top_k=5,
                score_threshold=50,
                is_enabled=True,
                sort_order=0,
            )
        )
    elif kb.owner_id is not None:
        kb.owner_id = None

    await db.commit()
