# @Time    : 2026-12-10 16:08:00
# @Author  : yangyuexiong
# @File    : agent_factory.py

import json
from typing import Any

from loguru import logger
from sqlalchemy import select

from app.core.config import get_config
from app.core.enums import ModelProviderType, PromptMergeStrategy, SkillLoadMode
from app.core.security import decrypt_secret
from app.db.session import AsyncSessionLocal
from app.models.base import shanghai_now
from app.models.llm.model_provider import ModelProvider
from app.runtime.harness.code_interpreter_toolset import get_code_interpreter_status
from app.services.resources.skill_package_service import load_skill_ypoint_config

_WEEKDAY_CN = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")


HARNESS_SYSTEM_RULES = (
    "【多 Agent 协同与任务拆解规范】\n"
    "1. 面对复杂任务时，先调用规划工具拆解清晰步骤并持续更新进度。\n"
    "2. 根据用户消息语义判断是否需要委派候选子 Agent：简单问答可直接回答；"
    "需要专业分工时调用 delegate_subagent 按需委派 1 个或多个子 Agent，也可调用 discover_subagents 搜索更多可用子 Agent。\n"
    "   - 若候选目录中标有 [用户 @ 点名]，先结合该子 Agent 的定位简介及绑定工具/技能/知识库评估适配度："
    "适配或部分适配时，优先通过 delegate_subagent 委派其负责匹配部分（多个点名子 Agent 可并行委派），超出其范围的部分由你自行补位或改派其他合适子 Agent；"
    "若明显不适配或缺少完成任务所需的关键工具，切勿盲目委派空耗，也不要打断用户，请直接由你本人或改派更合适的子 Agent（可先 discover_subagents）补位完成，"
    "并在最终回复开头用一句简短说明告知用户原因；若委派后子 Agent 诚实拒单/失败，请自动补位或转派并如实说明。\n"
    "3. 产出长报告、对比表或代码草稿时，沉淀为命名产物（Artifact），在回复中给出清晰结论；"
    "需要生成 Excel（.xlsx）表格文件时，优先调用 save_excel_artifact 传入结构化工作表（sheets），切勿把原始 Markdown 文本直接保存为 .xlsx。\n"
    "4. 当用户需求存在关键歧义、缺少必要前置参数，或存在多种高影响技术/方案路线需要用户拍板时，"
    "调用 ask_user 向用户提出清晰简洁的结构化问题（优先给出 2-5 个带推荐标识的选项，并默认允许补充说明；"
    "若需同时确认 2-5 个关联前置问题，应通过 questions 列表合并在一次调用中发出，避免多轮反复打断）；"
    "若用户意图已经明确，请直接执行作答，切勿过度提问。\n"
    "5. 涉及最新资讯、实时版本/文档或外部事实核验时，若已挂载 web_search 可先联网检索；"
    "当用户直接提供公开 http/https 链接需要阅读内容时，若已挂载 fetch_webpage 应直接抓取网页正文；"
    "引用联网来源时请使用可点击 Markdown 链接 [来源标题](https://...) 标注出处。\n"
    "6. 当用户在对话中用自然语言要求创建、查看、修改、暂停/恢复、立即试跑或删除定时自动化任务时"
    "（例如「每天早上 8:30 帮我…」「每隔 30 分钟巡检…」「10 分钟后提醒我…」「看看我有哪些定时任务」「暂停/删掉早报任务」），"
    "请直接调用内置定时任务工具（create_scheduled_task / list_scheduled_tasks / update_scheduled_task / delete_scheduled_task / trigger_scheduled_task）：\n"
    "   - 若执行时间/周期与任务内容已明确，直接调用 create_scheduled_task 创建，无需反复确认"
    "（相对延迟如「10 分钟后 / 半小时后」优先传 trigger_type='date' 与 delay_minutes）；\n"
    "   - 仅当缺少关键调度时间或用户要求推送至飞书/企微/钉钉但未提供 Webhook 地址时，通过 ask_user 简明确认"
    "（如提供「填写 Webhook 地址」或「先不配推送，稍后在定时任务页补充」选项）；\n"
    "   - 创建或修改完成后，清晰汇报任务名称、触发规则、下次执行时间，并附上可点击入口 [定时任务控制台](/automations)。\n"
    "7. 当用户在对话中用自然语言要求组建、查看、调整或激活智能体团队（Agent Team / 招兵买马）时"
    "（例如「帮我组一个电商经营分析团队：数据清洗、竞品调研、周报撰写」「给团队再招一个质检审核官」「看看我有哪些团队」「启用数据分析团队模板」），"
    "请直接调用内置团队工具（create_agent_team / list_agent_teams / update_agent_team / delete_agent_team / activate_team_template）：\n"
    "   - 若团队目标与角色分工已较明确，直接调用 create_agent_team 一次性招募新专家并创建团队"
    "（可合理选择 coordinator 自由协调 / pipeline 顺序接力 / parallel_review 并行+质检审核），"
    "无需反复确认；仅当团队领域或核心目标极度模糊时通过 ask_user 简明确认一次；\n"
    "   - 创建或激活完成后，清晰列出招募的岗位成员、协作模式、SOP 或质检规则，并附上可点击入口 [智能体团队控制台](/teams)。\n"
    "8. 当用户上传了 Excel（.xlsx）/ CSV / TSV / JSON 等数据文件需要统计分析、透视汇总、数据清洗、数值校验或生成图表与新表格时，"
    "若已挂载 run_python_analysis，请优先在隔离沙箱中编写并运行 Python 脚本做真实精确计算，切勿口算或估算数值；"
    "将生成的报表（.xlsx/.csv）或图表（.png/.svg/.html）保存到 OUTPUT_DIR（或直接保存至当前工作目录），系统会自动展示为可在线预览和下载的产物。\n"
    "9. 当用户要求一次性撰写整本书籍、数万至数十万字技术专著、多章企业白皮书或大篇幅批量专题长报告等明显超出单轮输出上限的超长文档时，"
    "请主动调用 create_workshop_project 创建「长文工坊」后台流水线（支持大纲规划、逐节滚动记忆撰写、断点续跑与自动合稿导出 .md + Word .docx），"
    "并在回复中告知用户前往 [长文工坊](/workshop)（或返回的具体工程链接）与 [批阅收件箱](/inbox) 实时查看进度与产物；"
    "用户询问写作进度时可调用 list_workshop_projects 查询。"
)

SUBAGENT_HARNESS_SYSTEM_RULES = (
    "【子 Agent 专项执行规范】\n"
    "1. 你当前作为被委派的专业子 Agent 执行独立子任务，请先调用规划工具拆解本专业步骤并持续更新进度。\n"
    "2. 请专注直接完成被分配的专业任务，不要随意再次委派其他子 Agent，避免递归套娃与超时。\n"
    "3. 产出详尽报告、对比表或代码草稿时，调用 save_artifact 沉淀为命名产物"
    "（需要生成 Excel .xlsx 文件时调用 save_excel_artifact），并返回精炼明确的结论供主 Agent 汇总。\n"
    "4. 诚实边界与拒单规范：若委派任务明显超出你的专业职责范围，或你缺少完成任务所必需的工具、数据或权限，"
    "严禁编造结果或硬撑，请在返回结果中明确说明「无法完成的原因」与「缺失的能力/工具」，交还主 Agent 补位或改派。\n"
    "5. 若已挂载 web_search / fetch_webpage 且任务需要检索最新公开资料或阅读指定链接，请直接调用并附上可点击来源链接。\n"
    "6. 若已挂载 run_python_analysis 且需要精确处理表格数据、统计计算或生成图表，直接运行 Python 沙箱脚本并将产物写入 OUTPUT_DIR。"
)


def compose_system_instructions(
    snapshot: dict[str, Any],
    *,
    is_subagent: bool = False,
    context_summary: str | None = None,
    uploaded_filenames: list[str] | None = None,
) -> str:
    """按合并策略拼装用户系统指令、常驻技能指令、历史压缩摘要、子 Agent 目录与内置 Harness 规范。"""
    instructions_cfg = snapshot.get("instructions") or {}
    user_prompt = (instructions_cfg.get("system_prompt") or "").strip()
    strategy = instructions_cfg.get("prompt_merge_strategy") or PromptMergeStrategy.APPEND_HARNESS
    harness_rules = SUBAGENT_HARNESS_SYSTEM_RULES if is_subagent else HARNESS_SYSTEM_RULES

    sections: list[str] = []
    if strategy == PromptMergeStrategy.PREPEND_HARNESS:
        sections.append(harness_rules)
        if user_prompt:
            sections.append(user_prompt)
    else:
        if user_prompt:
            sections.append(user_prompt)
        sections.append(harness_rules)

    now_local = shanghai_now(naive=True)
    sections.append(
        f"【当前系统时间】{now_local.strftime('%Y-%m-%d %H:%M:%S')}（{_WEEKDAY_CN[now_local.weekday()]}，时区 Asia/Shanghai）"
    )

    snap_runtime = snapshot.get("runtime_settings") or {}
    if snap_runtime.get("enable_code_interpreter", True) and get_config().CODE_INTERPRETER_ENABLED:
        ci_status = get_code_interpreter_status()
        avail_pkgs = ci_status.get("available_packages") or []
        pkg_line = ", ".join(avail_pkgs) if avail_pkgs else "仅 Python 标准库（csv, json, sqlite3, statistics, math 等）"
        chart_hint = (
            "可视化图表优先使用 matplotlib（已自动配置无头 Agg 与中文字体）保存 .png/.svg 至 output_path('xxx.png')"
            if ci_status.get("has_matplotlib")
            else (
                "当前沙箱未安装 matplotlib，如需绘制柱状图/折线图/饼图请直接用 Python 生成规范矢量 .svg 文件"
                "（含清晰中文标注与数值）写入 output_path('chart.svg')，前端 Canvas 原生支持高清预览"
            )
        )
        if ci_status.get("has_pandas"):
            table_hint = "可用 pandas 或 openpyxl 读写 Excel/CSV"
        elif ci_status.get("has_openpyxl"):
            table_hint = "当前沙箱未安装 pandas，请直接使用 openpyxl 读写 .xlsx、csv/sqlite3/numpy 处理数据，切勿 import pandas"
        else:
            table_hint = "请使用 Python 标准库 csv/json/sqlite3 处理表格数据"
        ci_lines = [
            "【内置 Python 代码解释器（run_python_analysis）运行环境】",
            f"- 沙箱模式：{ci_status['sandbox_mode']}；可用第三方库：{pkg_line}；标准库：csv, json, sqlite3, statistics, math, decimal, datetime。",
            f"- 数据处理提示：{table_hint}。",
            f"- 图表生成提示：{chart_hint}。",
            (
                "- 预置路径对象：UPLOADS_DIR / upload_path('文件名')（只读访问会话上传文件）、"
                "WORK_DIR（当前工作目录，同会话多步持久化）、OUTPUT_DIR / output_path('文件名')（交付产物自动采集目录）。"
            ),
        ]
        if uploaded_filenames:
            ci_lines.append(f"- 当前已挂载至 UPLOADS_DIR 的会话文件：{', '.join(uploaded_filenames[:20])}")
        sections.append("\n".join(ci_lines))

    skills = snapshot.get("skills") or []
    skill_source_labels = {
        "pinned_user": "用户手动勾选",
        "agent_bound": "Agent 绑定",
        "auto_matched": "系统按消息自动匹配",
    }
    always_skills = [s for s in skills if s.get("load_mode") == SkillLoadMode.ALWAYS_INJECT and s.get("instructions_markdown")]
    if always_skills:
        skill_lines = ["【常驻技能指令】"]
        for s in always_skills:
            src_label = skill_source_labels.get(str(s.get("match_source") or ""), "常驻")
            sk_uid = s.get("skill_uid") or ""
            uid_part = f", skill_uid={sk_uid}" if sk_uid else ""
            skill_lines.append(f"- [{src_label}] {s['name']} (code={s['code']}{uid_part}): {s['instructions_markdown']}")
            pkg_files = [
                str(m.get("path"))
                for m in (s.get("package_manifest") or [])
                if m.get("path") and str(m.get("path")).lower() != "skill.md"
            ]
            if pkg_files:
                has_docx = any(p.lower().endswith(".docx") for p in pkg_files)
                tools_hint = (
                    "read_skill_file / run_skill_script / render_skill_document"
                    if has_docx
                    else "read_skill_file / run_skill_script"
                )
                skill_lines.append(f"  包内文件清单（可按需调用 {tools_hint} 访问）: {', '.join(pkg_files[:30])}")
                render_part = (
                    f'；渲染 Word 模板请调用 render_skill_document(skill_id="{sk_uid or s["code"]}", '
                    'template_path="<assets/templates/...>", fields={...}, filename="<名称.docx>")'
                    if has_docx
                    else ""
                )
                skill_lines.append(
                    f"  运行时工具映射：读取包内文件请调用 read_skill_file(skill_code=\"{s['code']}\", relative_path=\"<包内相对路径>\")；"
                    f"执行脚本请调用 run_skill_script(skill_code=\"{s['code']}\", script_path=\"<scripts/...>\", arguments={{...}}, "
                    "cli_args=[\"<CLI子命令与参数>\"], workspace_files={\"<相对路径>\": \"<内容>\"})；"
                    "当前会话上传附件已自动挂载至 $YP_UPLOADS_DIR（且 /mnt/user-data/uploads|workspace|outputs 会自动映射），"
                    f"$YP_OUTPUT_DIR 产出文件将自动保存为可下载产物{render_part}。"
                )
            if s.get("package_uri"):
                yp_cfg = load_skill_ypoint_config(s.get("package_uri"))
                if yp_cfg.get("scripts") or yp_cfg.get("templates"):
                    compact_cfg = json.dumps(yp_cfg, ensure_ascii=False, separators=(",", ":"))
                    if len(compact_cfg) > 12_000:
                        compact_cfg = (
                            compact_cfg[:12_000]
                            + "...（已截断，完整定义请调用 read_skill_file 读取 y-point.yaml）"
                        )
                    skill_lines.append(
                        "  脚本与模板契约（y-point.yaml，调用 run_skill_script 时请严格按 scripts.*.input_schema 传 arguments；"
                        f"调用 render_skill_document 时使用 templates 对应路径）: {compact_cfg}"
                    )
        sections.append("\n".join(skill_lines))

    on_demand_skills = [s for s in skills if s.get("load_mode") != SkillLoadMode.ALWAYS_INJECT]
    if on_demand_skills:
        has_pkg_files = any(bool(s.get("package_manifest")) for s in skills)
        has_docx_tpl = any(
            str(m.get("path") or "").lower().endswith(".docx")
            for s in skills
            for m in (s.get("package_manifest") or [])
        )
        docx_hint = "；含 .docx 模板时可调用 render_skill_document 渲染生成可下载 Word 报告" if has_docx_tpl else ""
        pkg_hint = (
            "若技能附带包内资源，可在 load_skill 后按需调用 read_skill_file 读取 references/assets，"
            f"或调用 run_skill_script 在沙箱执行 scripts/ 下脚本{docx_hint}。"
            if has_pkg_files
            else ""
        )
        catalog_lines = [
            "【本轮候选按需技能目录】",
            "说明：以下技能仅为本轮可用候选集合，请结合用户真实任务自主决定是否需要调用 load_skill 工具读取完整操作指南；"
            f"若是简单问答或无需该领域专项规范，请直接回答而无需强制调用。{pkg_hint}",
        ]
        for s in on_demand_skills:
            src_label = skill_source_labels.get(str(s.get("match_source") or ""), "候选")
            reasons = s.get("match_reasons") or []
            reason_str = f" | 依据: {'; '.join(reasons)}" if reasons else ""
            manifest = s.get("package_manifest") or []
            pkg_str = f" | 含 {len(manifest)} 个包文件" if manifest else ""
            sk_uid = s.get("skill_uid") or ""
            uid_part = f", skill_uid={sk_uid}" if sk_uid else ""
            catalog_lines.append(
                f"- [{src_label}] {s.get('name', s['code'])} (code={s['code']}{uid_part}): {s.get('description') or s['name']}{pkg_str}{reason_str}"
            )
        sections.append("\n".join(catalog_lines))

    mcp_servers = snapshot.get("mcp_servers") or []
    if mcp_servers:
        source_labels = {
            "pinned_user": "用户手动勾选",
            "agent_bound": "Agent 绑定",
            "auto_matched": "系统按消息自动匹配",
        }
        mcp_lines = [
            "【本轮候选外部 MCP 连接器】",
            "说明：以下连接器仅为本轮可用候选工具集，请结合用户真实需求自主决定是否需要调用；若问题无需外部实时数据或操作，可直接回答而无需强制调用。",
        ]
        for m in mcp_servers:
            src_label = source_labels.get(str(m.get("match_source") or ""), "候选")
            reasons = m.get("match_reasons") or []
            reason_str = f" | 依据: {'; '.join(reasons)}" if reasons else ""
            mcp_lines.append(
                f"- [{src_label}] {m.get('name', m.get('code'))} (前缀 mcp_{m.get('code')}__){reason_str}"
            )
        sections.append("\n".join(mcp_lines))

    custom_tools = [
        t
        for t in (snapshot.get("tools") or [])
        if str(t.get("execution_type") or "") in {"http_webhook", "python_script", "shell_script"}
    ]
    if custom_tools:
        tool_source_labels = {
            "pinned_user": "用户手动勾选",
            "agent_bound": "Agent 绑定",
            "auto_matched": "系统按消息自动匹配",
        }
        exec_type_labels = {
            "http_webhook": "HTTP",
            "python_script": "Python 脚本",
            "shell_script": "Shell 脚本",
        }
        tool_lines = [
            "【本轮候选自定义工具（HTTP / Python 脚本 / Shell 脚本）】",
            "说明：以下工具仅为本轮挂载的候选集合，请根据用户真实目标自主判断是否需要调用；"
            "若与当前问题无关，请直接作答而不要强行调用。高危或脚本工具调用时系统可能暂停等待人工审批。",
        ]
        for t in custom_tools:
            src_label = tool_source_labels.get(str(t.get("match_source") or ""), "候选")
            et_label = exec_type_labels.get(str(t.get("execution_type") or ""), "自定义")
            desc = t.get("description") or t.get("name") or t.get("code")
            reasons = t.get("match_reasons") or []
            reason_str = f" | 依据: {'; '.join(reasons)}" if reasons else ""
            tool_lines.append(f"- [{src_label} · {et_label}] {t.get('name', t.get('code'))} (code={t.get('code')}): {desc}{reason_str}")
        sections.append("\n".join(tool_lines))

    knowledge_bases = snapshot.get("knowledge_bases") or []
    if knowledge_bases:
        kb_source_labels = {
            "pinned_user": "用户手动勾选",
            "agent_bound": "Agent 绑定",
            "auto_matched": "系统按消息自动匹配",
        }
        kb_lines = [
            "【本轮候选知识库】",
            "说明：以下知识库仅为本轮可用候选集合，请结合用户真实问题自主决定是否需要调用 search_knowledge_base 工具检索；"
            "若是闲聊、通用常识或与知识库领域无关的问题，请直接回答而无需强制调用；"
            "若检索并引用了库中内容，请在正文对应句末使用检索结果提供的编号角标（如 [1]、[2]）标注出处，"
            "无需在回复末尾重复手写「参考文档」清单（界面会自动渲染可点击的参考文档与原文预览）。",
        ]
        for kb in knowledge_bases:
            src_label = kb_source_labels.get(str(kb.get("match_source") or ""), "候选")
            desc = kb.get("description") or kb.get("name") or kb.get("code")
            reasons = kb.get("match_reasons") or []
            reason_str = f" | 依据: {'; '.join(reasons)}" if reasons else ""
            kb_lines.append(f"- [{src_label}] {kb.get('name', kb.get('code'))} (code={kb.get('code')}): {desc}{reason_str}")
        sections.append("\n".join(kb_lines))

    if not is_subagent and context_summary and context_summary.strip():
        sections.append(
            "【历史会话压缩摘要（请结合以下已压缩的前序背景与下方近期完整对话继续回答）】\n"
            + context_summary.strip()
        )

    team_cfg = None if is_subagent else snapshot.get("team")
    if isinstance(team_cfg, dict) and team_cfg.get("team_uid"):
        mode = str(team_cfg.get("collaboration_mode") or "coordinator")
        mode_labels = {
            "coordinator": "自由协调（Team Assistant 动态委派）",
            "pipeline": "顺序接力 SOP（按阶段流转交付）",
            "parallel_review": "并行 + 质检审核（门下省封驳把关）",
        }
        team_lines = [
            "【当前激活的智能体团队与协作协议】",
            f"- 团队名称：{team_cfg.get('name')} (code={team_cfg.get('code')}, mode={mode} · {mode_labels.get(mode, mode)})",
        ]
        if team_cfg.get("description"):
            team_lines.append(f"- 团队使命：{team_cfg['description']}")
        if team_cfg.get("shared_instructions"):
            team_lines.append(f"- 团队章程与交付规范：{team_cfg['shared_instructions']}")
        team_members = team_cfg.get("members") or []
        if team_members:
            team_lines.append("- 团队成员编制：")
            for tm in team_members:
                role_badge = "【质检审核官/门下省】" if tm.get("role_kind") == "reviewer" else "【专业执行】"
                team_lines.append(
                    f"  * {role_badge} {tm.get('role_title') or tm.get('name')} (code={tm.get('code')}): {tm.get('responsibility') or tm.get('name')}"
                )
        if mode == "pipeline":
            sop_steps = team_cfg.get("sop_steps") or []
            team_lines.append(
                "- 【顺序接力 SOP 执行协议】请严格按下方阶段顺序调用规划工具并依次委派对应成员，将上一阶段的核心结论与产物名称清晰传递给下一阶段成员："
            )
            for idx, st in enumerate(sop_steps, start=1):
                confirm_hint = "（本阶段完成后调用 ask_user 请人类确认再继续，无人值守定时模式下跳过）" if st.get("require_confirmation") else ""
                team_lines.append(
                    f"  {idx}. {st.get('title')} → 委派 {st.get('agent_name')} (code={st.get('agent_code')}): "
                    f"{st.get('instruction') or '完成本阶段专项产出'}{confirm_hint}"
                )
        elif mode == "parallel_review":
            rev_code = team_cfg.get("reviewer_agent_code") or ""
            rev_name = team_cfg.get("reviewer_agent_name") or "质检审核官"
            max_rounds = int(team_cfg.get("max_review_rounds") if team_cfg.get("max_review_rounds") is not None else 1)
            team_lines.append(
                "- 【并行 + 门下省质检审核协议】\n"
                "  1) 先将任务拆解并尽可能并行调用 delegate_subagent 委派给各位【专业执行】成员独立产出草稿或产物；\n"
                f"  2) 收集全部专业成员结论后，必须调用 delegate_subagent 委派给质检审核官 {rev_name} (code={rev_code})，"
                "附上用户原始需求与全部成员产出，要求其逐项核查事实准确性、口径一致性与潜在幻觉并给出 PASS/REJECT 裁决；\n"
                f"  3) 若质检官裁决 REJECT 且当前返工次数未超过 {max_rounds} 轮，将具体缺陷清单回派对应专家定向修订后再收口；\n"
                "  4) 最终回复中请附带简明「质检审核摘要」与完整交付结论。"
            )
        else:
            team_lines.append(
                "- 【自由协调执行协议】你作为本团队助理（Super Agent），简单问题可直接回答；复杂任务请先拆解步骤，"
                "按需选择 1 位或多位团队成员并行或协同委派，最终汇总精炼结论与命名产物。"
            )
        sections.append("\n".join(team_lines))

    if is_subagent and snapshot.get("team_shared_instructions"):
        sections.append(
            "【所属团队章程与统一规范】\n" + str(snapshot["team_shared_instructions"]).strip()
        )

    subagents = [] if is_subagent else (snapshot.get("subagents") or [])
    if subagents:
        has_pinned = any(sub.get("pinned") for sub in subagents)
        sub_lines = ["【本轮按用户消息动态匹配的候选子 Agent 目录】"]
        if has_pinned:
            sub_lines.append(
                "提示：用户本轮通过 @ 显式点名了标有 [用户 @ 点名] 的子 Agent。"
                "请先核对下方能力画像（简介、工具、技能、知识库）：适配或部分适配时优先委派其处理对应部分；"
                "若明显不适配或缺少关键工具，请不打断流程直接由你或更合适子 Agent 补位，并在回复开头简明告知用户原因。"
            )
        for sub in subagents:
            tags_str = f" | 标签: {', '.join(sub['tags'])}" if sub.get("tags") else ""
            caps = sub.get("capabilities_summary") or {}
            cap_parts: list[str] = []
            if caps.get("tools"):
                cap_parts.append(f"工具: {', '.join(caps['tools'][:6])}")
            if caps.get("skills"):
                cap_parts.append(f"技能: {', '.join(caps['skills'][:6])}")
            if caps.get("knowledge_bases"):
                cap_parts.append(f"知识库: {', '.join(caps['knowledge_bases'][:6])}")
            cap_str = f" | {' / '.join(cap_parts)}" if cap_parts else " | 绑定能力: 无外部工具/知识库（纯语言分析）"
            reasons_str = f" | 匹配依据: {'; '.join(sub['match_reasons'])}" if sub.get("match_reasons") else ""
            if sub.get("pinned"):
                rec_mark = "[用户 @ 点名] "
            elif sub.get("team_member"):
                role_tag = "质检审核官" if sub.get("team_role_kind") == "reviewer" else "团队成员"
                rec_mark = f"[{role_tag}] "
            elif sub.get("recommended"):
                rec_mark = "[推荐] "
            else:
                rec_mark = ""
            sub_lines.append(
                f"- {rec_mark}{sub.get('name', sub['alias_name'])} (code={sub['alias_name']}): "
                f"{sub.get('delegation_description') or sub.get('name')}{tags_str}{cap_str}{reasons_str}"
            )
        sections.append("\n".join(sub_lines))

    return "\n\n".join(sections)


async def resolve_provider_runtime_config(provider_uid: str) -> dict[str, Any]:
    """运行时按需读取供应商连接配置并解密 API Key，不将明文写入配置快照。"""
    default_cfg: dict[str, Any] = {
        "provider_code": "openai_compatible",
        "provider_type": ModelProviderType.OPENAI_COMPATIBLE,
        "base_url": None,
        "api_key": "",
        "timeout_seconds": 120,
        "max_retries": 2,
        "extra_headers": {},
    }
    if not provider_uid:
        return default_cfg
    async with AsyncSessionLocal() as db:
        row = (await db.execute(select(ModelProvider).where(ModelProvider.provider_uid == provider_uid, ModelProvider.is_deleted == 0))).scalars().first()
    if not row:
        return default_cfg
    return {
        "provider_code": row.code,
        "provider_type": row.provider_type,
        "base_url": row.base_url,
        "api_key": decrypt_secret(row.api_key_encrypted),
        "timeout_seconds": int(row.timeout_seconds or 120),
        "max_retries": int(row.max_retries if row.max_retries is not None else 2),
        "extra_headers": dict(row.extra_headers_json or {}),
    }


async def resolve_provider_credentials(provider_uid: str) -> tuple[str, str | None, str]:
    """运行时按需解密供应商 API Key，不将明文写入配置快照。"""
    cfg = await resolve_provider_runtime_config(provider_uid)
    return cfg["api_key"], cfg["base_url"], cfg["provider_type"]


def build_pydantic_ai_model(
    *,
    provider_type: str,
    model_code: str,
    api_key: str,
    base_url: str | None,
    provider_code: str | None = None,
    timeout_seconds: int = 120,
    max_retries: int = 2,
    extra_headers: dict[str, Any] | None = None,
) -> Any:
    """根据供应商协议类型动态构建 PydanticAI Model 实例，并禁用易失效的 HTTP/1.1 keep-alive 复用。"""
    if provider_type == ModelProviderType.ANTHROPIC:
        from pydantic_ai.models.anthropic import AnthropicModel
        from pydantic_ai.providers.anthropic import AnthropicProvider

        provider = AnthropicProvider(api_key=api_key)
        return AnthropicModel(model_code, provider=provider)

    if provider_type == ModelProviderType.GOOGLE_GEMINI:
        from pydantic_ai.models.google import GoogleModel
        from pydantic_ai.providers.google import GoogleProvider

        provider = GoogleProvider(api_key=api_key)
        return GoogleModel(model_code, provider=provider)

    if provider_type not in {
        ModelProviderType.OPENAI,
        ModelProviderType.OPENAI_COMPATIBLE,
        ModelProviderType.DEEPSEEK,
        ModelProviderType.AZURE_OPENAI,
    }:
        logger.warning(f"未专门适配的供应商类型 {provider_type}，回退使用 OpenAI 兼容协议")

    import httpx2
    from openai import AsyncOpenAI
    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.providers.openai import OpenAIProvider
    from pydantic_ai.providers.openai_compatible import OpenAICompatibleProvider

    effective_timeout = float(max(int(timeout_seconds or 120), 180))
    http_client = httpx2.AsyncClient(
        timeout=httpx2.Timeout(
            timeout=effective_timeout,
            connect=min(15.0, effective_timeout),
            read=effective_timeout,
            write=min(60.0, effective_timeout),
            pool=min(30.0, effective_timeout),
        ),
        limits=httpx2.Limits(max_connections=100, max_keepalive_connections=0),
    )
    default_headers = {str(k): str(v) for k, v in (extra_headers or {}).items()} or None
    effective_base_url = base_url.strip() if base_url and base_url.strip() else None
    if not effective_base_url and provider_type == ModelProviderType.DEEPSEEK:
        effective_base_url = "https://api.deepseek.com/v1"
    effective_api_key = api_key or "api-key-not-set"

    sdk_retries = min(max(int(max_retries), 0), 1)
    oai_client = AsyncOpenAI(
        api_key=effective_api_key,
        base_url=effective_base_url,
        max_retries=sdk_retries,
        timeout=effective_timeout,
        default_headers=default_headers,
        http_client=http_client,
    )
    if provider_type == ModelProviderType.OPENAI and not effective_base_url:
        provider = OpenAIProvider(openai_client=oai_client)
    else:
        provider = OpenAICompatibleProvider(provider_code or str(provider_type), openai_client=oai_client)
    return OpenAIChatModel(model_code, provider=provider)


async def close_pydantic_ai_model(model: Any) -> None:
    """安全关闭模型底层自建 HTTP 客户端连接池，避免文件描述符泄漏。"""
    try:
        provider = getattr(model, "_provider", None)
        client = getattr(provider, "client", None) or getattr(provider, "_client", None)
        http_client = getattr(client, "_client", None)
        if http_client is not None and hasattr(http_client, "aclose"):
            await http_client.aclose()
    except Exception:
        pass
