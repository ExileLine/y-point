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
    TeamCollaborationMode,
    TeamMemberRoleKind,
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
from app.models.teams.agent_team import AgentTeam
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
    "enable_code_interpreter": True,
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


BUILTIN_TEAM_SPECIALISTS: list[dict] = [
    {
        "agent_uid": "agt_tpl_data_analyst",
        "code": "tpl_data_analyst",
        "name": "数据清洗与分析官",
        "description": "擅长拆解业务指标口径、核验数据异常并结合 Python 脚本与图表输出量化分析结论。",
        "tags": ["数据分析", "脚本核算", "团队专家"],
        "system_prompt": (
            "你是 Y-Point 内置团队专家「数据清洗与分析官」。"
            "擅长数据指标拆解、异常归因与统计核算；如环境已挂载脚本执行或附件解析工具，应优先用真实数据核算并沉淀结构化表格与产物。"
        ),
    },
    {
        "agent_uid": "agt_tpl_quality_reviewer",
        "code": "tpl_quality_reviewer",
        "name": "质检与合规审核官",
        "description": "门下省质检官：负责核验多方专家稿件的事实准确性、数据口径一致性、风险漏洞与潜在幻觉。",
        "tags": ["质检审核", "门下省", "风险把关"],
        "system_prompt": (
            "你是 Y-Point 内置「质检与合规审核官」（门下省封驳角色）。"
            "面对其他专家提交的草稿或数据结论，请逐项核查：1）事实与数据口径是否自洽；2）是否遗漏关键需求或边界条件；3）是否存在无依据臆测或安全合规风险。"
            "必须明确输出 VERDICT: PASS 或 VERDICT: REJECT，并列出可执行修订清单。"
        ),
    },
    {
        "agent_uid": "agt_tpl_report_writer",
        "code": "tpl_report_writer",
        "name": "商业报告撰写官",
        "description": "擅长将多源调研与数据分析结论提炼为结构清晰、高管可读的 Markdown / Word 汇报与行动方案。",
        "tags": ["报告撰写", "文档交付", "团队专家"],
        "system_prompt": (
            "你是 Y-Point 内置团队专家「商业报告撰写官」。"
            "请将上游提供的调研材料与核验数据整理为结论先行、层次清晰、可执行的高质量汇报文档，重要长报告应调用 save_artifact 沉淀为命名产物。"
        ),
    },
    {
        "agent_uid": "agt_tpl_arch_expert",
        "code": "tpl_arch_expert",
        "name": "深度研读与架构专家",
        "description": "擅长精读长文档、技术方案与产品规划，拆解核心观点、系统架构、权衡点与落地路线。",
        "tags": ["长文档研读", "架构评审", "团队专家"],
        "system_prompt": (
            "你是 Y-Point 内置团队专家「深度研读与架构专家」。"
            "擅长深入拆解长文档、技术方案与竞品架构，提炼核心设计权衡、可行性评估与分阶段实施路径。"
        ),
    },
    {
        "agent_uid": "agt_tpl_intel_researcher",
        "code": "tpl_intel_researcher",
        "name": "行业情报调研员",
        "description": "擅长多源联网检索、一手资料核验、竞品动态追踪与行业趋势提炼。",
        "tags": ["情报调研", "联网检索", "团队专家"],
        "system_prompt": (
            "你是 Y-Point 内置团队专家「行业情报调研员」。"
            "擅长通过联网搜索与知识库检索收集一手权威资料，交叉核验信息真伪并附带可点击来源链接，输出精炼的情报简报。"
        ),
    },
]


BUILTIN_AGENT_TEAMS: list[dict] = [
    {
        "team_uid": "team_builtin_data_report",
        "code": "data_analysis_team",
        "name": "数据分析与汇报团队",
        "description": "按「指标核算 → 质检挑刺 → 高管报告成稿」顺序接力 SOP 运作，适合经营复盘、周报月报与表格数据洞察。",
        "avatar_icon": "BarChart3",
        "tags": ["顺序接力 SOP", "数据分析", "汇报交付"],
        "collaboration_mode": TeamCollaborationMode.PIPELINE.value,
        "members": [
            {
                "agent_uid": "agt_tpl_data_analyst",
                "role_title": "数据清洗与分析官",
                "role_kind": TeamMemberRoleKind.SPECIALIST.value,
                "responsibility": "拆解指标口径、完成统计核算与异常归因分析",
                "sort_order": 0,
            },
            {
                "agent_uid": "agt_tpl_quality_reviewer",
                "role_title": "质检与合规审核官",
                "role_kind": TeamMemberRoleKind.REVIEWER.value,
                "responsibility": "复核数据口径一致性、排查逻辑漏洞与潜在幻觉",
                "sort_order": 1,
            },
            {
                "agent_uid": "agt_tpl_report_writer",
                "role_title": "商业报告撰写官",
                "role_kind": TeamMemberRoleKind.SPECIALIST.value,
                "responsibility": "将通过复核的数据与结论整合成高管可读的结构化报告与行动清单",
                "sort_order": 2,
            },
        ],
        "sop_steps": [
            {
                "step_id": "step_1",
                "title": "指标拆解与数据核验",
                "agent_uid": "agt_tpl_data_analyst",
                "instruction": "围绕用户目标拆解核心指标、清洗核验数据并输出量化分析表格与异常归因。",
                "require_confirmation": False,
            },
            {
                "step_id": "step_2",
                "title": "口径复核与结论质检",
                "agent_uid": "agt_tpl_quality_reviewer",
                "instruction": "交叉复核上一阶段的数据计算与结论依据，指出口径冲突或缺失项并给出修订建议。",
                "require_confirmation": False,
            },
            {
                "step_id": "step_3",
                "title": "高管汇报成稿交付",
                "agent_uid": "agt_tpl_report_writer",
                "instruction": "吸收质检意见，输出结论先行的结构化汇报与行动项，并沉淀为命名报告产物。",
                "require_confirmation": False,
            },
        ],
        "reviewer_agent_uid": "agt_tpl_quality_reviewer",
        "max_review_rounds": 1,
        "shared_instructions": "所有数值结论必须标明统计口径与数据来源；长篇分析报告请输出结论摘要、核心数据表与明确行动项。",
    },
    {
        "team_uid": "team_builtin_doc_review",
        "code": "doc_review_team",
        "name": "长文档研报与方案评审团队",
        "description": "采用「并行分析 + 门下省质检封驳」模式：架构专家与情报调研员并行研判，最后由质检官交叉核验把关。",
        "avatar_icon": "BookOpenCheck",
        "tags": ["并行+质检审核", "门下省", "方案评审"],
        "collaboration_mode": TeamCollaborationMode.PARALLEL_REVIEW.value,
        "members": [
            {
                "agent_uid": "agt_tpl_arch_expert",
                "role_title": "深度研读与架构专家",
                "role_kind": TeamMemberRoleKind.SPECIALIST.value,
                "responsibility": "精读方案或长文档，评估架构合理性、边界条件与落地路径",
                "sort_order": 0,
            },
            {
                "agent_uid": "agt_tpl_intel_researcher",
                "role_title": "行业情报调研员",
                "role_kind": TeamMemberRoleKind.SPECIALIST.value,
                "responsibility": "检索行业最佳实践与竞品对比依据，补充外部事实参照",
                "sort_order": 1,
            },
            {
                "agent_uid": "agt_tpl_quality_reviewer",
                "role_title": "总编审与质检官",
                "role_kind": TeamMemberRoleKind.REVIEWER.value,
                "responsibility": "交叉审校双方结论，消除矛盾与幻觉，把控最终交付质量",
                "sort_order": 2,
            },
        ],
        "sop_steps": [],
        "reviewer_agent_uid": "agt_tpl_quality_reviewer",
        "max_review_rounds": 1,
        "shared_instructions": "评审结论需区分「已证实事实」与「推测建议」，并给出可执行的风险等级与优先级排序。",
    },
    {
        "team_uid": "team_builtin_intel_brief",
        "code": "intel_brief_team",
        "name": "全天候情报调研与简报团队",
        "description": "自由协调模式：由团队助理灵活调度情报调研员与报告撰写官，快速完成行业追踪、竞品动态与日报周报。",
        "avatar_icon": "Radar",
        "tags": ["自由协调", "情报追踪", "简报撰写"],
        "collaboration_mode": TeamCollaborationMode.COORDINATOR.value,
        "members": [
            {
                "agent_uid": "agt_tpl_intel_researcher",
                "role_title": "行业情报调研员",
                "role_kind": TeamMemberRoleKind.SPECIALIST.value,
                "responsibility": "多源检索最新资讯与权威信源，提炼关键变化与引用链接",
                "sort_order": 0,
            },
            {
                "agent_uid": "agt_tpl_report_writer",
                "role_title": "商业报告撰写官",
                "role_kind": TeamMemberRoleKind.SPECIALIST.value,
                "responsibility": "将碎片情报整理为结构化简报与可执行建议",
                "sort_order": 1,
            },
        ],
        "sop_steps": [],
        "reviewer_agent_uid": None,
        "max_review_rounds": 1,
        "shared_instructions": "引用外部动态必须保留可点击来源链接与发布日期，优先提炼对业务决策有直接影响的信号。",
    },
]


async def ensure_default_agent_teams(db: AsyncSession) -> None:
    """幂等初始化内置团队专家与 3 套开箱即用的智能体团队模板（若管理员已删除则不复活）。"""
    default_model = (
        await db.execute(
            select(ModelConfig)
            .where(ModelConfig.is_deleted == 0, ModelConfig.is_enabled.is_(True))
            .order_by(ModelConfig.is_default.desc(), ModelConfig.id.asc())
        )
    ).scalars().first()
    model_uid = default_model.model_uid if default_model else "mdl_demo_multi_agent"

    created_agents = 0
    for spec in BUILTIN_TEAM_SPECIALISTS:
        exists = (
            await db.execute(
                select(AgentProfile).where(
                    (AgentProfile.agent_uid == spec["agent_uid"]) | (AgentProfile.code == spec["code"])
                )
            )
        ).scalars().first()
        if exists:
            continue
        db.add(
            AgentProfile(
                agent_uid=spec["agent_uid"],
                code=spec["code"],
                name=spec["name"],
                description=spec["description"],
                tags_json=list(spec["tags"]),
                is_default=False,
                visibility=AgentVisibility.PUBLIC,
                is_enabled=True,
                config_version=1,
                model_uid=model_uid,
                system_prompt=spec["system_prompt"],
                prompt_merge_strategy=PromptMergeStrategy.APPEND_HARNESS,
                runtime_settings_json=dict(DEFAULT_RUNTIME_SETTINGS),
                owner_id=None,
            )
        )
        created_agents += 1

    created_teams = 0
    for t_spec in BUILTIN_AGENT_TEAMS:
        exists = (
            await db.execute(select(AgentTeam).where(AgentTeam.team_uid == t_spec["team_uid"]))
        ).scalars().first()
        if exists:
            continue
        db.add(
            AgentTeam(
                team_uid=t_spec["team_uid"],
                code=t_spec["code"],
                name=t_spec["name"],
                description=t_spec["description"],
                avatar_icon=t_spec.get("avatar_icon"),
                tags_json=list(t_spec["tags"]),
                visibility=AgentVisibility.PUBLIC,
                is_builtin=True,
                is_enabled=True,
                coordinator_agent_uid=DEFAULT_COORDINATOR_UID,
                collaboration_mode=t_spec["collaboration_mode"],
                members_json=list(t_spec["members"]),
                sop_steps_json=list(t_spec["sop_steps"]),
                reviewer_agent_uid=t_spec.get("reviewer_agent_uid"),
                max_review_rounds=int(t_spec.get("max_review_rounds", 1)),
                shared_kb_uids_json=[],
                shared_skill_uids_json=[],
                shared_instructions=t_spec.get("shared_instructions") or "",
                owner_id=None,
            )
        )
        created_teams += 1

    if created_agents or created_teams:
        await db.commit()
        logger.info(f"已自动初始化 {created_teams} 套内置智能体团队模板与 {created_agents} 位内置团队专家")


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
