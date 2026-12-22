# @Time    : 2026-12-22 18:00:00
# @Author  : yangyuexiong
# @File    : test_phase3_business_and_synergy.py

"""阶段三（三、业务逻辑与跨模块协同闭环）全量端到端与回归测试。

覆盖范围：
1. 3.1 Agent Team 跨用户共享资产一致性（workspace 团队 shared_kb_uids / shared_skill_uids 授权且不破坏非团队 RBAC）
2. 3.1 pipeline 顺序接力 SOP 确定性守卫（跳步拦截、前序交接注入、require_confirmation 挂起与 resume 推进）
3. 3.1 parallel_review 门下省质检确定性守卫（无初稿禁审、强制送审、REJECT 打回重审、max_review_rounds 上限防死循环）
4. 3.2 公开只读分享 /s/{token}（内嵌产物 URL 重写、预览 download_url 重写、子 Agent 工具与产物聚合、可选附件开关与快照边界、view_count 节流）
5. 3.2 定时自动化与群推送闭环（团队 coordinator 优先、apply_model_to_subagents、auto_share_on_notify 群链接、>310 条历史记录 SQL 过滤不截断）
6. 3.3 Skills 依赖健康检查、编辑同步落盘 SKILL.md、在线编辑文件与语法校验、沙箱试运行脚本、自动匹配诊断与 6 项中文/混合词元路由增强
"""

import asyncio
from io import BytesIO
import json
import os
import zipfile

from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
import shortuuid
from sqlalchemy import select

from app.core.config import get_config
from app.core.enums import (
    ArtifactKind,
    ArtifactState,
    ArtifactStorageType,
    InterruptKind,
    InterruptState,
    MessageRole,
    MessageState,
    MessageVisibility,
    RunKind,
    RunState,
    RunTriggerType,
    ThinkingMode,
    ToolInvocationState,
    ToolSourceType,
)
from app.db.session import AsyncSessionLocal
from app.main import create_app
from app.models.admin import Admin
from app.models.knowledge.knowledge_base import KnowledgeBase
from app.models.runs.agent_run import AgentRun
from app.models.runs.run_artifact import RunArtifact
from app.models.runs.run_interrupt import RunInterrupt
from app.models.runs.run_tool_invocation import RunToolInvocation
from app.models.sessions.attachment import Attachment
from app.models.sessions.session_message import SessionMessage
from app.models.skills.skill_definition import SkillDefinition
from app.runtime.engine import pydantic_runner
from app.runtime.engine.kb_matcher import resolve_kb_candidates_for_turn
from app.runtime.engine.mcp_matcher import _expand_bilingual_tokens, _extract_tokens, _overlap_terms
from app.runtime.engine.skill_matcher import resolve_skill_candidates_for_turn
from app.runtime.engine.subagent_matcher import match_subagents_for_message
from app.services.agents.agent_service import build_agent_config_snapshot
from app.services.attachments import attachment_service, document_indexer
from app.services.automations import automation_service, webhook_notifier
from app.services.resources import skill_package_service
from app.services.teams.team_service import resolve_team_runtime_context

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")


def _login_headers(client: TestClient, username: str = "admin", password: str = "admin123") -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    token = resp.json()["data"]["token"]
    return {"Authorization": f"Bearer {token}"}


def _create_user(client: TestClient, admin_headers: dict[str, str], prefix: str) -> tuple[str, str]:
    uname = f"{prefix}_{shortuuid.uuid()[:6].lower()}"
    pwd = "UserPass123!"
    resp = client.post(
        "/api/v1/users",
        headers=admin_headers,
        json={"username": uname, "password": pwd, "nickname": f"测试用户-{prefix}", "is_admin": False},
    )
    assert resp.status_code in (200, 201), resp.text
    return uname, pwd


def _build_zip_bytes(files: dict[str, str | bytes]) -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path, content in files.items():
            raw = content.encode("utf-8") if isinstance(content, str) else content
            zf.writestr(path, raw)
    return buf.getvalue()


def _make_streaming_function_model(resp_fn):
    async def _stream_fn(messages: list[ModelMessage], info: AgentInfo):
        resp = resp_fn(messages, info)
        for idx, part in enumerate(resp.parts):
            if isinstance(part, TextPart):
                yield part.content
            elif isinstance(part, ToolCallPart):
                args_str = part.args if isinstance(part.args, str) else json.dumps(part.args, ensure_ascii=False)
                yield {idx: DeltaToolCall(name=part.tool_name, json_args=args_str, tool_call_id=part.tool_call_id)}

    return FunctionModel(stream_function=_stream_fn)


def test_workspace_team_shared_kb_and_skill_cross_user_consistency():
    """3.1: workspace 团队绑定的创建者私有 KB/Skill 在跨用户运行时可见，且非团队下不可越权绕过。"""
    app = create_app()
    with TestClient(app) as client:
        admin_headers = _login_headers(client)
        u_a, p_a = _create_user(client, admin_headers, "teama")
        u_b, p_b = _create_user(client, admin_headers, "teamb")

        with TestClient(app) as client_a, TestClient(app) as client_b:
            headers_a = _login_headers(client_a, u_a, p_a)
            _login_headers(client_b, u_b, p_b)

            suffix = shortuuid.uuid()[:6].lower()
            kb_resp = client_a.post(
                "/api/v1/knowledge-bases",
                headers=headers_a,
                json={
                    "code": f"kb_team_{suffix}",
                    "name": f"团队专有制度库_{suffix}",
                    "description": "团队共享测试知识库",
                    "allow_auto_match": True,
                },
            )
            assert kb_resp.status_code == 201, kb_resp.text
            kb_uid = kb_resp.json()["data"]["kb_uid"]

            sk_resp = client_a.post(
                "/api/v1/skills",
                headers=headers_a,
                json={
                    "code": f"sk_team_{suffix}",
                    "name": f"团队专有规范技能_{suffix}",
                    "description": "团队共享测试技能",
                    "instructions_markdown": "严格按照团队规范执行。",
                    "allow_auto_match": True,
                },
            )
            assert sk_resp.status_code == 201, sk_resp.text
            skill_uid = sk_resp.json()["data"]["skill_uid"]

            # 获取默认主 Agent 作为协调者
            agents_resp = client_a.get("/api/v1/agents?page=1&page_size=20", headers=headers_a)
            assert agents_resp.status_code == 200
            default_ag = next(a for a in agents_resp.json()["data"]["items"] if a.get("is_default"))

            # User A 创建 workspace 团队并绑定自己的私有 KB 与 Skill
            team_resp = client_a.post(
                "/api/v1/teams",
                headers=headers_a,
                json={
                    "name": f"跨成员协作团队_{suffix}",
                    "code": f"team_ws_{suffix}",
                    "visibility": "workspace",
                    "collaboration_mode": "coordinator",
                    "coordinator_agent_uid": default_ag["agent_uid"],
                    "shared_kb_uids": [kb_uid],
                    "shared_skill_uids": [skill_uid],
                },
            )
            assert team_resp.status_code == 201, team_resp.text
            team_uid = team_resp.json()["data"]["team_uid"]

            async def _verify():
                async with AsyncSessionLocal() as db:
                    user_b = (await db.execute(select(Admin).where(Admin.username == u_b))).scalars().first()
                    assert user_b is not None

                    # 1. User B 在该 workspace 团队下解析运行时快照 -> 必须能看到团队共享的 KB 与 Skill
                    t_ctx = await resolve_team_runtime_context(db, team_uid, actor=user_b)
                    assert t_ctx is not None
                    assert kb_uid in t_ctx["shared_kb_uids"]
                    assert skill_uid in t_ctx["shared_skill_uids"]

                    snap_with_team = await build_agent_config_snapshot(
                        db,
                        default_ag["agent_uid"],
                        user_message="请参考团队资料处理任务",
                        team_context=t_ctx,
                        actor=user_b,
                    )
                    assert any(k["kb_uid"] == kb_uid for k in snap_with_team["knowledge_bases"])
                    assert any(s["skill_uid"] == skill_uid for s in snap_with_team["skills"])

                    # 2. User B 不经过该团队，直接把 User A 私有 KB/Skill UID 传给 extra_* -> 必须被 RBAC 拦截！
                    snap_no_team = await build_agent_config_snapshot(
                        db,
                        default_ag["agent_uid"],
                        user_message="试图越权访问私有库",
                        extra_kb_uids=[kb_uid],
                        extra_skill_uids=[skill_uid],
                        actor=user_b,
                    )
                    assert not any(k["kb_uid"] == kb_uid for k in snap_no_team["knowledge_bases"])
                    assert not any(s["skill_uid"] == skill_uid for s in snap_no_team["skills"])

            asyncio.run(_verify())


def test_pipeline_sop_deterministic_guardrails_and_confirmation_resume(monkeypatch):
    """3.1: pipeline SOP 跳步拦截、前序交接自动注入、require_confirmation 挂起与 resume 推进。"""
    app = create_app()
    with TestClient(app) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "SOP 守卫测试"}).json()["data"]["session_uid"]

        run_uid = f"run_pipe_{shortuuid.uuid()[:10]}"
        stage1_uid = "agt_stage1"
        stage2_uid = "agt_stage2"
        spawn_calls: list[dict] = []

        async def fake_spawn(**kwargs):
            spec = kwargs["subagent_spec"]
            spawn_calls.append({"agent_uid": spec["agent_uid"], "task_prompt": kwargs["task_prompt"]})
            if spec["agent_uid"] == stage1_uid:
                return {
                    "ok": True,
                    "subagent_run_uid": "run_sub_s1",
                    "agent_name": "调研专家",
                    "summary": "阶段1调研结论：已完成市场容量测算。",
                    "artifact_uids": ["art_s1_001"],
                }
            return {
                "ok": True,
                "subagent_run_uid": "run_sub_s2",
                "agent_name": "方案撰写专家",
                "summary": "阶段2方案结论：已基于调研结论完成实施蓝图。",
                "artifact_uids": ["art_s2_002"],
            }

        async def fake_resolve_cfg(_p_uid):
            return {"code": "openai_fake", "provider_type": "openai_compatible"}

        async def fake_resolve_creds(_p_uid):
            return ("fake-key", "http://127.0.0.1:19999/v1", "openai_compatible")

        async def fake_close(_m):
            return None

        # Phase 1 模型：先跳步调用 stage2（预期被拦截），再调用 stage1（触发 require_confirmation CallDeferred）
        phase1_step = {"n": 0}
        tool_returns_seen: list[str] = []

        def phase1_model_fn(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
            for msg in messages:
                for p in getattr(msg, "parts", []):
                    if isinstance(p, ToolReturnPart):
                        tool_returns_seen.append(str(p.content))
            phase1_step["n"] += 1
            if phase1_step["n"] == 1:
                return ModelResponse(
                    parts=[ToolCallPart(tool_name="delegate_subagent", args={"agent_code": "stage2_writer", "task": "直接跳到写方案"}, tool_call_id="tc_jump")]
                )
            return ModelResponse(
                parts=[ToolCallPart(tool_name="delegate_subagent", args={"agent_code": "stage1_researcher", "task": "执行第一阶段调研"}, tool_call_id="tc_s1")]
            )

        # Phase 2（resume 后）：先企图直接输出文本（预期被 output_validator ModelRetry 拦回），再调用 stage2，最后汇总
        phase2_step = {"n": 0}
        resume_tool_returns: list[str] = []

        def phase2_model_fn(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
            for msg in messages:
                for p in getattr(msg, "parts", []):
                    if isinstance(p, ToolReturnPart):
                        resume_tool_returns.append(str(p.content))
            phase2_step["n"] += 1
            if phase2_step["n"] == 1:
                return ModelResponse(parts=[TextPart("跳过阶段2直接结束")])
            if phase2_step["n"] == 2:
                return ModelResponse(
                    parts=[ToolCallPart(tool_name="delegate_subagent", args={"agent_code": "stage2_writer", "task": "撰写最终方案"}, tool_call_id="tc_s2")]
                )
            return ModelResponse(parts=[TextPart("全部 SOP 阶段已按序确认并交付完毕。")])

        active_fn = {"fn": phase1_model_fn}

        monkeypatch.setattr(pydantic_runner, "_spawn_and_run_subagent", fake_spawn)
        monkeypatch.setattr(pydantic_runner, "resolve_provider_runtime_config", fake_resolve_cfg)
        monkeypatch.setattr(pydantic_runner, "resolve_provider_credentials", fake_resolve_creds)
        monkeypatch.setattr(pydantic_runner, "build_pydantic_ai_model", lambda **_kw: _make_streaming_function_model(lambda m, i: active_fn["fn"](m, i)))
        monkeypatch.setattr(pydantic_runner, "close_pydantic_ai_model", fake_close)

        snapshot = {
            "agent": {"agent_uid": "agt_coord", "code": "coord", "name": "总控协调者"},
            "model": {
                "model_uid": "mdl_fake",
                "provider_uid": "prv_fake",
                "provider_code": "openai_fake",
                "provider_type": "openai_compatible",
                "model_code": "fake-m",
            },
            "instructions": {"system_prompt": "你是协调者。", "prompt_merge_strategy": "append_harness"},
            "runtime_settings": {"enable_subagent_delegation": True, "enable_web_search": False, "max_subagent_depth": 3},
            "tools": [],
            "mcp_servers": [],
            "skills": [],
            "knowledge_bases": [],
            "subagents": [
                {"agent_uid": stage1_uid, "alias_name": "stage1_researcher", "code": "stage1_researcher", "name": "调研专家"},
                {"agent_uid": stage2_uid, "alias_name": "stage2_writer", "code": "stage2_writer", "name": "方案撰写专家"},
            ],
            "team": {
                "team_uid": "tm_pipe_1",
                "name": "两阶段 SOP 团队",
                "collaboration_mode": "pipeline",
                "members": [
                    {"agent_uid": stage1_uid, "code": "stage1_researcher", "name": "调研专家"},
                    {"agent_uid": stage2_uid, "code": "stage2_writer", "name": "方案撰写专家"},
                ],
                "sop_steps": [
                    {
                        "step_id": "step_1",
                        "title": "市场调研",
                        "agent_uid": stage1_uid,
                        "agent_code": "stage1_researcher",
                        "agent_name": "调研专家",
                        "instruction": "输出量化市场结论",
                        "require_confirmation": True,
                    },
                    {
                        "step_id": "step_2",
                        "title": "方案编写",
                        "agent_uid": stage2_uid,
                        "agent_code": "stage2_writer",
                        "agent_name": "方案撰写专家",
                        "instruction": "基于调研结果产出落地蓝图",
                        "require_confirmation": False,
                    },
                ],
            },
        }

        async def _run_pipeline():
            async with AsyncSessionLocal() as db:
                db.add(
                    AgentRun(
                        run_uid=run_uid,
                        session_uid=sess_uid,
                        root_run_uid=run_uid,
                        agent_uid="agt_coord",
                        agent_name="总控协调者",
                        run_kind=RunKind.ROOT,
                        depth=0,
                        trigger_type=RunTriggerType.USER_MESSAGE,
                        state=RunState.RUNNING,
                        thinking_mode=ThinkingMode.AUTO,
                        input_payload_json={"message": "按 SOP 完成调研和方案"},
                        agent_config_snapshot_json=snapshot,
                    )
                )
                await db.commit()

            # 1) 第一轮：跳步拦截 + 阶段1完成并因 require_confirmation 挂起
            _summary1, _arts1, paused1 = await pydantic_runner._execute_real_pydantic_ai(
                run_uid=run_uid,
                session_uid=sess_uid,
                root_run_uid=run_uid,
                snapshot=snapshot,
                user_prompt="按 SOP 完成调研和方案",
                thinking_mode="auto",
                depth=0,
                is_subagent=False,
                history_messages=[],
            )
            assert paused1 is True
            assert any("pipeline_order_violation" in tr for tr in tool_returns_seen)
            assert len(spawn_calls) == 1 and spawn_calls[0]["agent_uid"] == stage1_uid

            # 验证挂起中断落盘，且 team_workflow_state 已保存
            async with AsyncSessionLocal() as db:
                intr = (
                    await db.execute(select(RunInterrupt).where(RunInterrupt.root_run_uid == run_uid, RunInterrupt.state == InterruptState.PENDING))
                ).scalars().first()
                assert intr is not None
                assert intr.kind == InterruptKind.USER_INPUT
                assert "SOP 阶段确认" in intr.title
                intr.state = InterruptState.RESOLVED
                intr.resolution_payload_json = {"selected_options": ["确认继续下一阶段"], "custom_text": "请重点强调成本控制"}
                await db.commit()
                intr_uid = intr.interrupt_uid
                intr_tc_id = intr.tool_call_id

            # 2) 第二轮 resume：验证提前结束被 ModelRetry 拦回，随后阶段2收到阶段1交接摘要并顺利完成
            active_fn["fn"] = phase2_model_fn
            summary2, _arts2, paused2 = await pydantic_runner._execute_real_pydantic_ai(
                run_uid=run_uid,
                session_uid=sess_uid,
                root_run_uid=run_uid,
                snapshot=snapshot,
                user_prompt="按 SOP 完成调研和方案",
                thinking_mode="auto",
                depth=0,
                is_subagent=False,
                history_messages=[],
                resume_entries=[
                    {
                        "interruptId": intr_uid,
                        "toolCallId": intr_tc_id,
                        "status": "resolved",
                        "payload": {"selected_options": ["确认继续下一阶段"], "custom_text": "请重点强调成本控制"},
                    }
                ],
            )
            assert paused2 is False
            assert "交付完毕" in summary2
            assert any("human_stage_confirmation" in tr and "阶段1调研结论" in tr for tr in resume_tool_returns)
            assert len(spawn_calls) == 2 and spawn_calls[1]["agent_uid"] == stage2_uid
            assert "前序已完成 SOP 阶段交接摘要" in spawn_calls[1]["task_prompt"]
            assert "art_s1_001" in spawn_calls[1]["task_prompt"]

        asyncio.run(_run_pipeline())


def test_parallel_review_guardrails_reject_rework_and_max_rounds(monkeypatch):
    """3.1: parallel_review 门下省质检守卫（先专家后质检、禁跳过质检、REJECT 强制复审、达最大轮次硬封顶）。"""
    app = create_app()
    with TestClient(app) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "门下省质检守卫测试"}).json()["data"]["session_uid"]

        run_uid = f"run_rev_{shortuuid.uuid()[:10]}"
        spec_uid = "agt_spec_1"
        rev_uid = "agt_rev_1"
        review_round_counter = {"n": 0}

        async def fake_spawn(**kwargs):
            spec = kwargs["subagent_spec"]
            if spec["agent_uid"] == spec_uid:
                return {
                    "ok": True,
                    "subagent_run_uid": f"run_sub_sp_{shortuuid.uuid()[:6]}",
                    "agent_name": "架构专家",
                    "summary": "已输出系统架构初稿方案。",
                    "artifact_uids": [],
                }
            review_round_counter["n"] += 1
            if review_round_counter["n"] == 1:
                return {
                    "ok": True,
                    "subagent_run_uid": "run_sub_rev_1",
                    "agent_name": "门下省审核官",
                    "summary": "缺少容灾演练指标，请补充后再审。[VERDICT: REJECT]",
                    "artifact_uids": [],
                }
            return {
                "ok": True,
                "subagent_run_uid": "run_sub_rev_2",
                "agent_name": "门下省审核官",
                "summary": "容灾指标已补齐，审查通过。[VERDICT: PASS]",
                "artifact_uids": [],
            }

        async def fake_resolve_cfg(_p_uid):
            return {"code": "openai_fake", "provider_type": "openai_compatible"}

        async def fake_resolve_creds(_p_uid):
            return ("fake-key", "http://127.0.0.1:19999/v1", "openai_compatible")

        async def fake_close(_m):
            return None

        step = {"n": 0}
        seen_tool_returns: list[str] = []

        def model_fn(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
            for msg in messages:
                for p in getattr(msg, "parts", []):
                    if isinstance(p, ToolReturnPart):
                        seen_tool_returns.append(str(p.content))
            step["n"] += 1
            if step["n"] == 1:
                # 尝试在无专家初稿时直接找审核官 -> 预期被 reviewer_before_specialist 拦回
                return ModelResponse(
                    parts=[ToolCallPart(tool_name="delegate_subagent", args={"agent_code": "reviewer", "task": "直接审"}, tool_call_id="tc_r0")]
                )
            if step["n"] == 2:
                # 委派执行专家产出初稿
                return ModelResponse(
                    parts=[ToolCallPart(tool_name="delegate_subagent", args={"agent_code": "architect", "task": "出架构初稿"}, tool_call_id="tc_sp1")]
                )
            if step["n"] == 3:
                # 企图跳过审核直接结束 -> 预期被 output_validator 拦回
                return ModelResponse(parts=[TextPart("不审核直接发终稿")])
            if step["n"] == 4:
                # 第 1 轮送审 -> 返回 [VERDICT: REJECT]
                return ModelResponse(
                    parts=[ToolCallPart(tool_name="delegate_subagent", args={"agent_code": "reviewer", "task": "第1轮审核"}, tool_call_id="tc_r1")]
                )
            if step["n"] == 5:
                # REJECT 后企图直接结束 -> 预期被 output_validator 拦回要求第 2 轮复审
                return ModelResponse(parts=[TextPart("忽略打回直接结束")])
            if step["n"] == 6:
                # 第 2 轮复审 -> 返回 [VERDICT: PASS]
                return ModelResponse(
                    parts=[ToolCallPart(tool_name="delegate_subagent", args={"agent_code": "reviewer", "task": "第2轮复审"}, tool_call_id="tc_r2")]
                )
            if step["n"] == 7:
                # 尝试第 3 轮送审 -> 预期触发 max_review_rounds_reached（上限 2 轮）
                return ModelResponse(
                    parts=[ToolCallPart(tool_name="delegate_subagent", args={"agent_code": "reviewer", "task": "第3轮送审"}, tool_call_id="tc_r3")]
                )
            return ModelResponse(parts=[TextPart("门下省质检已通过，输出最终方案。")])

        monkeypatch.setattr(pydantic_runner, "_spawn_and_run_subagent", fake_spawn)
        monkeypatch.setattr(pydantic_runner, "resolve_provider_runtime_config", fake_resolve_cfg)
        monkeypatch.setattr(pydantic_runner, "resolve_provider_credentials", fake_resolve_creds)
        monkeypatch.setattr(pydantic_runner, "build_pydantic_ai_model", lambda **_kw: _make_streaming_function_model(model_fn))
        monkeypatch.setattr(pydantic_runner, "close_pydantic_ai_model", fake_close)

        snapshot = {
            "agent": {"agent_uid": "agt_coord2", "code": "coord2", "name": "门下省协调者"},
            "model": {
                "model_uid": "mdl_fake",
                "provider_uid": "prv_fake",
                "provider_code": "openai_fake",
                "provider_type": "openai_compatible",
                "model_code": "fake-m",
            },
            "instructions": {"system_prompt": "你是协调者。", "prompt_merge_strategy": "append_harness"},
            "runtime_settings": {"enable_subagent_delegation": True, "enable_web_search": False, "max_subagent_depth": 3},
            "tools": [],
            "mcp_servers": [],
            "skills": [],
            "knowledge_bases": [],
            "subagents": [
                {"agent_uid": spec_uid, "alias_name": "architect", "code": "architect", "name": "架构专家"},
                {"agent_uid": rev_uid, "alias_name": "reviewer", "code": "reviewer", "name": "门下省审核官"},
            ],
            "team": {
                "team_uid": "tm_rev_1",
                "name": "三省六部质检团队",
                "collaboration_mode": "parallel_review",
                "reviewer_agent_uid": rev_uid,
                "reviewer_agent_code": "reviewer",
                "reviewer_agent_name": "门下省审核官",
                "max_review_rounds": 2,
                "members": [
                    {"agent_uid": spec_uid, "code": "architect", "name": "架构专家", "role_kind": "specialist"},
                    {"agent_uid": rev_uid, "code": "reviewer", "name": "门下省审核官", "role_kind": "reviewer"},
                ],
            },
        }

        async def _run_review():
            async with AsyncSessionLocal() as db:
                db.add(
                    AgentRun(
                        run_uid=run_uid,
                        session_uid=sess_uid,
                        root_run_uid=run_uid,
                        agent_uid="agt_coord2",
                        agent_name="门下省协调者",
                        run_kind=RunKind.ROOT,
                        depth=0,
                        trigger_type=RunTriggerType.USER_MESSAGE,
                        state=RunState.RUNNING,
                        thinking_mode=ThinkingMode.AUTO,
                        input_payload_json={"message": "输出架构方案并过门下省质检"},
                        agent_config_snapshot_json=snapshot,
                    )
                )
                await db.commit()

            final_text, _arts, paused = await pydantic_runner._execute_real_pydantic_ai(
                run_uid=run_uid,
                session_uid=sess_uid,
                root_run_uid=run_uid,
                snapshot=snapshot,
                user_prompt="输出架构方案并过门下省质检",
                thinking_mode="auto",
                depth=0,
                is_subagent=False,
                history_messages=[],
            )
            assert paused is False
            assert "门下省质检已通过" in final_text
            assert review_round_counter["n"] == 2
            assert any("reviewer_before_specialist" in tr for tr in seen_tool_returns)
            assert any('"review_verdict": "REJECT"' in tr for tr in seen_tool_returns)
            assert any('"review_verdict": "PASS"' in tr for tr in seen_tool_returns)
            assert any("max_review_rounds_reached" in tr for tr in seen_tool_returns)

        asyncio.run(_run_review())


def test_public_share_url_rewrite_subagent_aggregation_attachments_and_throttle():
    """3.2: 公开只读分享 URL 重写、子 Agent 工具与产物聚合、可选附件权限/快照边界与访问计数节流。"""
    app = create_app()
    with TestClient(app) as client, TestClient(app) as anon:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "公开分享增强测试"}).json()["data"]["session_uid"]
        agents = client.get("/api/v1/agents?page=1&page_size=20", headers=headers).json()["data"]["items"]
        default_ag_uid = next(a["agent_uid"] for a in agents if a.get("is_default"))

        # 上传两个附件：att1 属于第 1 轮，att2 属于第 2 轮（锁定快照后）
        up1 = client.post(
            "/api/v1/attachments",
            headers=headers,
            files={"file": ("public_note.txt", b"hello shared attachment", "text/plain")},
            data={"session_uid": sess_uid},
        )
        assert up1.status_code == 201, up1.text
        att1_uid = up1.json()["data"]["attachment_uid"]

        up2 = client.post(
            "/api/v1/attachments",
            headers=headers,
            files={"file": ("secret_after_lock.txt", b"post lock secret", "text/plain")},
            data={"session_uid": sess_uid},
        )
        assert up2.status_code == 201, up2.text
        att2_uid = up2.json()["data"]["attachment_uid"]

        root_run_uid = f"run_root_{shortuuid.uuid()[:8]}"
        sub_run_uid = f"run_sub_{shortuuid.uuid()[:8]}"
        sub_art_uid = f"art_sub_{shortuuid.uuid()[:8]}"

        async def _seed_turn1():
            async with AsyncSessionLocal() as db:
                att1 = (await db.execute(select(Attachment).where(Attachment.attachment_uid == att1_uid))).scalars().first()
                assert att1 is not None
                db.add(
                    AgentRun(
                        run_uid=root_run_uid,
                        session_uid=sess_uid,
                        root_run_uid=root_run_uid,
                        agent_uid=default_ag_uid,
                        agent_name="主协调者",
                        run_kind=RunKind.ROOT,
                        depth=0,
                        trigger_type=RunTriggerType.USER_MESSAGE,
                        state=RunState.COMPLETED,
                        thinking_mode=ThinkingMode.AUTO,
                    )
                )
                db.add(
                    AgentRun(
                        run_uid=sub_run_uid,
                        session_uid=sess_uid,
                        root_run_uid=root_run_uid,
                        parent_run_uid=root_run_uid,
                        agent_uid=default_ag_uid,
                        agent_name="表格分析专家",
                        run_kind=RunKind.SUBAGENT,
                        depth=1,
                        trigger_type=RunTriggerType.SUBAGENT_DELEGATION,
                        state=RunState.COMPLETED,
                        thinking_mode=ThinkingMode.AUTO,
                    )
                )
                db.add(
                    SessionMessage(
                        message_uid=f"msg_u1_{shortuuid.uuid()[:6]}",
                        session_uid=sess_uid,
                        root_run_uid=root_run_uid,
                        run_uid=root_run_uid,
                        seq=1,
                        role=MessageRole.USER,
                        state=MessageState.COMPLETED,
                        visibility=MessageVisibility.PUBLIC,
                        content_text="请分析附件并出报表",
                        parts_json=[
                            {"type": "text", "content": "请分析附件并出报表"},
                            {"type": "attachment", **attachment_service.serialize_attachment(att1)},
                        ],
                    )
                )
                db.add(
                    SessionMessage(
                        message_uid=f"msg_a1_{shortuuid.uuid()[:6]}",
                        session_uid=sess_uid,
                        root_run_uid=root_run_uid,
                        run_uid=root_run_uid,
                        seq=2,
                        role=MessageRole.ASSISTANT,
                        state=MessageState.COMPLETED,
                        visibility=MessageVisibility.PUBLIC,
                        content_text=f"报表已生成：[点击下载](/api/v1/artifacts/{sub_art_uid}/download)",
                    )
                )
                db.add(
                    RunToolInvocation(
                        invocation_uid=f"inv_sub_{shortuuid.uuid()[:6]}",
                        tool_call_id=f"tc_sub_{shortuuid.uuid()[:6]}",
                        session_uid=sess_uid,
                        root_run_uid=root_run_uid,
                        run_uid=sub_run_uid,
                        tool_name="run_skill_script",
                        tool_source=ToolSourceType.BUILTIN_HARNESS,
                        state=ToolInvocationState.COMPLETED,
                        duration_ms=210,
                        result_preview="子 Agent 脚本执行成功",
                    )
                )
                db.add(
                    RunArtifact(
                        artifact_uid=sub_art_uid,
                        session_uid=sess_uid,
                        root_run_uid=root_run_uid,
                        run_uid=sub_run_uid,
                        name="subagent_report.md",
                        kind=ArtifactKind.MARKDOWN,
                        mime_type="text/markdown",
                        storage_type=ArtifactStorageType.INLINE_DB,
                        content_text="# 子 Agent 生成报告",
                        size_bytes=24,
                        state=ArtifactState.READY,
                    )
                )
                await db.commit()

        asyncio.run(_seed_turn1())

        # 创建关闭附件的分享 -> 附件代理必须 404
        s_no_att = client.post(
            f"/api/v1/sessions/{sess_uid}/shares",
            headers=headers,
            json={"lock_to_current_messages": True, "include_tools": True, "include_attachments": False},
        ).json()["data"]
        tok_no_att = s_no_att["share_token"]
        assert anon.get(f"/api/v1/public/shares/{tok_no_att}/attachments/{att1_uid}/content").status_code == 404

        # 创建开启附件的锁定快照分享
        s_att = client.post(
            f"/api/v1/sessions/{sess_uid}/shares",
            headers=headers,
            json={"lock_to_current_messages": True, "include_tools": True, "include_attachments": True},
        ).json()["data"]
        tok = s_att["share_token"]

        # 锁定之后追加第 2 轮消息（带 att2）
        async def _seed_turn2():
            async with AsyncSessionLocal() as db:
                att2 = (await db.execute(select(Attachment).where(Attachment.attachment_uid == att2_uid))).scalars().first()
                assert att2 is not None
                db.add(
                    SessionMessage(
                        message_uid=f"msg_u2_{shortuuid.uuid()[:6]}",
                        session_uid=sess_uid,
                        root_run_uid=f"run_r2_{shortuuid.uuid()[:6]}",
                        run_uid=f"run_r2_{shortuuid.uuid()[:6]}",
                        seq=3,
                        role=MessageRole.USER,
                        state=MessageState.COMPLETED,
                        visibility=MessageVisibility.PUBLIC,
                        content_text="后续私密附件",
                        parts_json=[{"type": "attachment", **attachment_service.serialize_attachment(att2)}],
                    )
                )
                await db.commit()

        asyncio.run(_seed_turn2())

        # 1) 首次访问：view_count=1；正文内联链接已重写；子 Agent 工具与产物均可见
        r1 = anon.get(f"/api/v1/public/shares/{tok}")
        assert r1.status_code == 200, r1.text
        d1 = r1.json()["data"]
        assert d1["view_count"] == 1
        assert d1["include_attachments"] is True
        asst = next(m for m in d1["messages"] if m["role"] == "assistant")
        assert f"/api/v1/public/shares/{tok}/artifacts/{sub_art_uid}/download" in asst["content_text"]
        assert "/api/v1/artifacts/" not in asst["content_text"]
        assert any(t["tool_name"] == "run_skill_script" and t.get("is_subagent") is True for t in asst["tool_invocations"])
        assert any(a["artifact_uid"] == sub_art_uid and a.get("root_run_uid") == root_run_uid for a in d1["artifacts"])

        # 2) 产物预览返回的 download_url 必须指向免登录 public 代理，而非 401 鉴权接口
        prev = anon.get(f"/api/v1/public/shares/{tok}/artifacts/{sub_art_uid}/preview")
        assert prev.status_code == 200, prev.text
        assert prev.json()["data"]["download_url"] == f"/api/v1/public/shares/{tok}/artifacts/{sub_art_uid}/download"

        # 3) 2 秒内突发二次访问被节流（view_count 仍为 1）
        r2 = anon.get(f"/api/v1/public/shares/{tok}")
        assert r2.status_code == 200
        assert r2.json()["data"]["view_count"] == 1

        # 4) 快照内附件 att1 可正常免登录读取，快照外附件 att2 必须 404
        user_msg = next(m for m in d1["messages"] if m["role"] == "user")
        assert len(user_msg["attachments"]) == 1
        att1_resp = anon.get(user_msg["attachments"][0]["content_url"])
        assert att1_resp.status_code == 200
        assert att1_resp.text == "hello shared attachment"
        assert anon.get(f"/api/v1/public/shares/{tok}/attachments/{att2_uid}/content").status_code == 404


def test_automation_team_coordinator_auto_share_webhook_and_history_sql_filter(monkeypatch):
    """3.2: 定时任务团队协调者优先、apply_model_to_subagents、auto_share_on_notify 群链接与 >310 条历史记录无截断。"""
    # 1) 验证 Webhook 协议构造：飞书 Interactive Action 按钮、企微/钉钉/Slack 链接与 Custom JSON 字段
    for ch in ("feishu", "wecom", "dingtalk", "slack", "custom"):
        _url, _hdrs, payload = webhook_notifier.build_webhook_request(
            webhook_type=ch,
            webhook_url="https://example.com/hook",
            task_uid="auto_demo",
            task_name="每日汇报",
            agent_name="协调者",
            run_uid="run_1",
            session_uid="sess_1",
            run_state="completed",
            summary="一切正常",
            share_url="https://yp.example.com/s/tok123",
            session_url="https://yp.example.com/chat?session=sess_1",
        )
        raw = json.dumps(payload, ensure_ascii=False)
        assert "https://yp.example.com/s/tok123" in raw
        assert "https://yp.example.com/chat?session=sess_1" in raw
        if ch == "feishu":
            assert any(el.get("tag") == "action" for el in payload["card"]["elements"])
        if ch == "custom":
            assert payload["share_url"] == "https://yp.example.com/s/tok123"
            assert payload["session_url"] == "https://yp.example.com/chat?session=sess_1"

    app = create_app()
    with TestClient(app) as client:
        headers = _login_headers(client)
        agents = client.get("/api/v1/agents?page=1&page_size=20", headers=headers).json()["data"]["items"]
        default_ag = next(a for a in agents if a.get("is_default"))

        # 创建一个专用协调者 Agent + 团队
        suffix = shortuuid.uuid()[:6].lower()
        coord_resp = client.post(
            "/api/v1/agents",
            headers=headers,
            json={
                "code": f"team_coord_{suffix}",
                "name": f"专属团队协调者_{suffix}",
                "model_uid": default_ag["model_uid"],
                "system_prompt": "你是团队协调者。",
                "visibility": "workspace",
            },
        )
        assert coord_resp.status_code == 201, coord_resp.text
        coord_uid = coord_resp.json()["data"]["agent_uid"]

        tm_resp = client.post(
            "/api/v1/teams",
            headers=headers,
            json={
                "name": f"自动化专班_{suffix}",
                "code": f"auto_tm_{suffix}",
                "coordinator_agent_uid": coord_uid,
                "collaboration_mode": "coordinator",
            },
        )
        assert tm_resp.status_code == 201, tm_resp.text
        team_uid = tm_resp.json()["data"]["team_uid"]

        # 创建定时任务：故意把 agent_uid 填为 default_ag，但绑定了 coordinator 为 coord_uid 的 team_uid
        async def _always_ok_url(_url: str):
            return True, ""

        monkeypatch.setattr(automation_service, "validate_public_http_url", _always_ok_url)

        t_resp = client.post(
            "/api/v1/automations",
            headers=headers,
            json={
                "name": f"团队早报_{suffix}",
                "agent_uid": default_ag["agent_uid"],
                "team_uid": team_uid,
                "model_uid": default_ag["model_uid"],
                "apply_model_to_subagents": True,
                "prompt": "汇总今日指标",
                "trigger_type": "interval",
                "interval_minutes": 60,
                "webhook_type": "custom",
                "webhook_url": "https://example.com/custom-hook",
                "auto_share_on_notify": True,
                "share_expires_in_days": 14,
                "is_enabled": False,
            },
        )
        assert t_resp.status_code == 201, t_resp.text
        task_data = t_resp.json()["data"]
        task_uid = task_data["task_uid"]
        assert task_data["apply_model_to_subagents"] is True
        assert task_data["auto_share_on_notify"] is True
        assert task_data["share_expires_in_days"] == 14

        captured_webhook_kwargs: dict = {}

        async def fake_execute_root_run(*, root_run_uid: str, **_kw):
            async with AsyncSessionLocal() as db:
                r = (await db.execute(select(AgentRun).where(AgentRun.run_uid == root_run_uid))).scalars().first()
                assert r is not None
                # 关键断言：绑定团队后必须由团队协调者 coord_uid 执行，且透传 subagent_model_uid_override！
                assert r.agent_uid == coord_uid
                assert (r.input_payload_json or {}).get("subagent_model_uid_override") == default_ag["model_uid"]
                r.state = RunState.COMPLETED
                r.output_summary = "自动化指标汇总完成"
                await db.commit()

        async def fake_send_webhook(**kwargs):
            captured_webhook_kwargs.update(kwargs)
            return {"ok": True, "status_code": 200, "error": None, "channel": kwargs.get("webhook_type")}

        monkeypatch.setattr(automation_service, "execute_root_run", fake_execute_root_run)
        monkeypatch.setattr(automation_service, "send_webhook_notification", fake_send_webhook)
        monkeypatch.setattr(get_config(), "PUBLIC_BASE_URL", "https://yp.example.com")

        trig = client.post(f"/api/v1/automations/{task_uid}/trigger?wait=true", headers=headers)
        assert trig.status_code == 200, trig.text
        assert trig.json()["data"]["notify_status"] == "sent"
        assert str(captured_webhook_kwargs.get("share_url") or "").startswith("https://yp.example.com/s/")
        assert str(captured_webhook_kwargs.get("session_url") or "").startswith("https://yp.example.com/chat?session=")

        # 2) 验证 list_scheduled_task_runs 在 >310 条其他任务运行记录写入后仍能精准召回旧任务历史
        old_run_uid = trig.json()["data"]["run_uid"]
        sess_for_noise = trig.json()["data"]["session_uid"]

        async def _seed_320_other_runs():
            async with AsyncSessionLocal() as db:
                for idx in range(320):
                    r_uid = f"run_noise_{idx}_{shortuuid.uuid()[:6]}"
                    db.add(
                        AgentRun(
                            run_uid=r_uid,
                            session_uid=sess_for_noise,
                            root_run_uid=r_uid,
                            agent_uid=default_ag["agent_uid"],
                            agent_name="高频噪音任务",
                            run_kind=RunKind.ROOT,
                            depth=0,
                            trigger_type=RunTriggerType.SCHEDULED,
                            state=RunState.COMPLETED,
                            thinking_mode=ThinkingMode.AUTO,
                            input_payload_json={"scheduled_task_uid": "auto_high_freq_other"},
                        )
                    )
                await db.commit()

        asyncio.run(_seed_320_other_runs())
        runs_resp = client.get(f"/api/v1/automations/{task_uid}/runs?limit=20", headers=headers)
        assert runs_resp.status_code == 200, runs_resp.text
        run_uids_returned = [item["run_uid"] for item in runs_resp.json()["data"]["items"]]
        assert old_run_uid in run_uids_returned


def test_skill_dependency_check_disk_sync_online_edit_test_run_and_diagnose():
    """3.3: Skills 依赖健康检查、编辑同步落盘 SKILL.md、在线编辑文件与语法校验、沙箱试运行脚本、自动匹配诊断。"""
    app = create_app()
    with TestClient(app) as client:
        headers = _login_headers(client)
        suffix = shortuuid.uuid()[:6].lower()
        skill_code = f"pole_diag_{suffix}"
        zip_bytes = _build_zip_bytes(
            {
                "SKILL.md": (
                    f"---\nname: 线路杆塔隐患分析_{suffix}\ncode: {skill_code}\n"
                    f"description: 专门处理10kV水泥杆F列登杆隐患统计\nversion: 1.0.0\ntags:\n  - 杆塔\n  - 隐患\n---\n\n初始技能正文。\n"
                ),
                "requirements.txt": "openpyxl>=3.1.0\nnonexistent-pkg-yp-xyz==9.9.9\n",
                "scripts/analyze.py": (
                    "import json, os\n"
                    "import openpyxl\n"
                    "args = json.loads(os.environ.get('YP_TOOL_ARGS_JSON', '{}'))\n"
                    "print('HELLO_SKILL_RUN:', args.get('pole', 'ok'))\n"
                ),
            }
        )

        # 1) 导入预解析 -> 必须返回依赖检查报告（含 openpyxl 与 nonexistent-pkg-yp-xyz）
        prev = client.post(
            "/api/v1/skills/import/preview",
            headers=headers,
            files={"file": (f"{skill_code}.zip", zip_bytes, "application/zip")},
        )
        assert prev.status_code == 200, prev.text
        deps = prev.json()["data"]["dependencies"]
        dep_map = {d["package"]: d for d in deps["items"]}
        assert "openpyxl" in dep_map
        assert dep_map["openpyxl"]["installed_in_sandbox_image"] is True
        assert "nonexistent-pkg-yp-xyz" in deps["missing_in_host"]
        assert "nonexistent-pkg-yp-xyz" in deps["missing_in_sandbox_image"]

        # 2) 导入技能包
        imp = client.post(
            "/api/v1/skills/import",
            headers=headers,
            files={"file": (f"{skill_code}.zip", zip_bytes, "application/zip")},
            data={"on_conflict": "overwrite", "allow_auto_match": "true"},
        )
        assert imp.status_code == 201, imp.text
        skill_uid = imp.json()["data"]["skill_uid"]
        pkg_uri = imp.json()["data"]["package_uri"]

        # 3) 通过 PUT /api/v1/skills/{uid} 更新正文 -> 落盘 SKILL.md 必须同步更新
        upd = client.put(
            f"/api/v1/skills/{skill_uid}",
            headers=headers,
            json={"instructions_markdown": "已通过 API 更新后的最新杆塔核查指令。"},
        )
        assert upd.status_code == 200, upd.text
        pkg_dir = skill_package_service.resolve_skill_package_dir(pkg_uri)
        assert pkg_dir is not None
        disk_md = (pkg_dir / "SKILL.md").read_text(encoding="utf-8")
        assert "已通过 API 更新后的最新杆塔核查指令" in disk_md

        # 4) 在线编辑 .py 文件：语法错误应 400 拦截，合法代码应保存成功
        bad_py = client.put(
            f"/api/v1/skills/{skill_uid}/files/content",
            headers=headers,
            json={"path": "scripts/analyze.py", "content": "def broken(:\n    pass\n"},
        )
        assert bad_py.status_code == 400

        good_py = client.put(
            f"/api/v1/skills/{skill_uid}/files/content",
            headers=headers,
            json={
                "path": "scripts/analyze.py",
                "content": (
                    "import json, os\n"
                    "args = json.loads(os.environ.get('YP_TOOL_ARGS_JSON', '{}'))\n"
                    "print('EDITED_OK:', args.get('pole', 'none'))\n"
                ),
            },
        )
        assert good_py.status_code == 200, good_py.text

        # 5) 沙箱试运行脚本
        run_res = client.post(
            f"/api/v1/skills/{skill_uid}/scripts/test-run",
            headers=headers,
            json={"script_path": "scripts/analyze.py", "arguments": {"pole": "10kV-F01"}},
        )
        assert run_res.status_code == 200, run_res.text
        run_data = run_res.json()["data"]
        assert run_data["ok"] is True
        assert "EDITED_OK: 10kV-F01" in run_data["stdout"]

        # 6) 技能自动匹配诊断接口
        diag = client.post(
            "/api/v1/skills/diagnose-match",
            headers=headers,
            json={"message": "请检查10kV水泥杆F列的登杆隐患"},
        )
        assert diag.status_code == 200, diag.text
        diag_data = diag.json()["data"]
        assert "f列" in diag_data["query_tokens"]
        assert any(s["skill_uid"] == skill_uid for s in diag_data["selected_skills"])


def test_chinese_and_mixed_routing_accuracy_and_attachment_search():
    """3.3: 6 项中文与中英混合词元路由修复 + 附件非连续中文多词检索召回。"""
    # 1) 混合中英数字词元提取（F列 / 10kV杆 / 表1 / A股）
    toks = _extract_tokens("请核对A股表1与10kV杆F列异常数据")
    assert "f列" in toks
    assert "a股" in toks
    assert "表1" in toks
    assert "10kv杆" in toks

    # 2) 重叠 2-gram 被 3-gram 吸收去重：4 字泛词“数据分析”不会被重复算成 5 个命中淹没专有词“杆塔”
    overlap_generic = _overlap_terms(_extract_tokens("数据分析"), "通用数据分析模板")
    assert len(overlap_generic) == 2  # 仅保留 2 个 3-gram，不再把子 2-gram 重复算 5 次

    s_generic = SkillDefinition(
        skill_uid="sk_gen",
        code="generic_data",
        name="通用数据分析助手",
        description="提供通用数据分析与报表说明",
        instructions_markdown="通用步骤",
        allow_auto_match=True,
        is_enabled=True,
        tags_json=["数据分析"],
    )
    s_domain = SkillDefinition(
        skill_uid="sk_pole",
        code="pole_risk",
        name="杆塔登杆隐患排查",
        description="针对F列水泥杆隐患与登杆风险做统计",
        instructions_markdown="杆塔步骤",
        allow_auto_match=True,
        is_enabled=True,
        tags_json=["杆塔", "登杆", "F列"],
    )
    res_sk = resolve_skill_candidates_for_turn(
        user_message="请做杆塔登杆F列隐患的数据分析",
        agent_bound_specs=[],
        pinned_user_uids=[],
        all_enabled_skills=[s_generic, s_domain],
        max_auto_skills=2,
    )
    assert res_sk["selected_skills"][0]["skill_uid"] == "sk_pole"

    # 3) 双向中英扩展（英文查中文 / 中文查英文名称）
    en_to_zh = _expand_bilingual_tokens("please check weather forecast", _extract_tokens("please check weather forecast"))
    assert "天气" in en_to_zh
    zh_to_en_kb = KnowledgeBase(
        kb_uid="kb_en_doc",
        code="spreadsheet_guide",
        name="Architecture Policy Manual",
        description="Internal handbook",
        allow_auto_match=True,
        is_enabled=True,
        document_count=3,
    )
    kb_res = resolve_kb_candidates_for_turn(
        user_message="查一下内部架构规范制度",
        agent_bound_specs=[],
        pinned_user_uids=[],
        all_enabled_kbs=[zh_to_en_kb],
    )
    assert any(k["kb_uid"] == "kb_en_doc" for k in kb_res["selected_kbs"])

    # 4) subagent_matcher：2 字母英文词 "go" 不应误匹配 "good"，且双语可召回、无关零分不污染高分列表
    sub_cands = [
        {
            "agent_uid": "agt_good",
            "alias_name": "good_helper",
            "code": "good_helper",
            "name": "Good Helper",
            "delegation_description": "A good general assistant",
            "tags": ["general"],
            "capabilities_summary": {"tools": [], "skills": [], "knowledge_bases": []},
            "system_prompt_excerpt": "",
        },
        {
            "agent_uid": "agt_db",
            "alias_name": "sql_master",
            "code": "sql_master",
            "name": "SQL Database Expert",
            "delegation_description": "PostgreSQL slow query tuning",
            "tags": ["database", "sql"],
            "capabilities_summary": {"tools": [], "skills": [], "knowledge_bases": []},
            "system_prompt_excerpt": "",
        },
    ]
    sub_go = match_subagents_for_message("go language concurrency", sub_cands)
    good_item = next((c for c in sub_go["matched_candidates"] if c["agent_uid"] == "agt_good"), None)
    assert good_item is None or good_item["match_score"] == 0.0

    sub_zh_db = match_subagents_for_message("帮我查一下数据库慢查询", sub_cands)
    assert len(sub_zh_db["matched_candidates"]) == 1
    assert sub_zh_db["matched_candidates"][0]["agent_uid"] == "agt_db"

    # 5) 附件中文非连续多词检索（“水泥杆登杆高风险隐患”召回“水泥杆裂纹属于禁止登杆的高风险隐患”）
    app = create_app()
    with TestClient(app) as client:
        headers = _login_headers(client)
        doc_text = (
            "# 巡检总则\n\n普通日常巡视记录，无异常。\n\n"
            "# 第三章 缺陷评级\n\n现场发现10kV线路水泥杆存在横向裂纹，属于明确禁止登杆作业的高风险隐患，须立即停电整改。\n"
        )
        up = client.post(
            "/api/v1/attachments",
            headers=headers,
            files={"file": ("pole_spec.md", doc_text.encode("utf-8"), "text/markdown")},
        )
        assert up.status_code == 201, up.text
        att_uid = up.json()["data"]["attachment_uid"]

        async def _search_att():
            async with AsyncSessionLocal() as db:
                att = (await db.execute(select(Attachment).where(Attachment.attachment_uid == att_uid))).scalars().first()
                assert att is not None
                res = document_indexer.search_attachment_text(att, "水泥杆登杆高风险隐患")
                assert res["ok"] is True
                assert res["total_hits"] >= 1
                assert "水泥杆" in res["hits"][0]["snippet"]
                assert "登杆" in res["hits"][0]["snippet"]

        asyncio.run(_search_att())
