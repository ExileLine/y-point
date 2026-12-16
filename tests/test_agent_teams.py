# @Time    : 2026-12-16 20:30:00
# @Author  : yangyuexiong
# @File    : test_agent_teams.py

"""Agent Team（智能体团队 + 招兵买马 + 内置模板 + 轻量 SOP 协作模式）离线自动化测试。"""

import asyncio
from collections.abc import AsyncIterator
import json
import os
from typing import Any

from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelMessage, ModelRequest, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
import shortuuid
from sqlalchemy import select

from app.core.enums import KnowledgeBaseState, SkillState, TeamCollaborationMode
from app.db.session import AsyncSessionLocal
from app.main import create_app
from app.models.admin import Admin
from app.models.knowledge.knowledge_base import KnowledgeBase
from app.models.runs.run_tool_invocation import RunToolInvocation
from app.models.sessions.agent_session import AgentSession
from app.models.skills.skill_definition import SkillDefinition
from app.models.teams.agent_team import AgentTeam
from app.runtime.engine import pydantic_runner
from app.runtime.engine.agent_factory import compose_system_instructions
from app.runtime.harness.team_toolset import (
    TEAM_TOOL_NAMES,
    execute_activate_team_template_tool,
    execute_create_agent_team_tool,
    execute_delete_agent_team_tool,
    execute_list_agent_teams_tool,
    execute_update_agent_team_tool,
)
from app.services.agents.agent_service import build_agent_config_snapshot
from app.services.runs import run_service
from app.services.system.seed_service import ensure_default_agent_teams
from app.services.teams import team_service

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")


def _login_headers(client: TestClient, username: str = "admin", password: str = "admin123") -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    token = resp.json()["data"]["token"]
    return {"Authorization": f"Bearer {token}"}


def _patch_real_function_model(monkeypatch, model_obj):
    real_build_snapshot = run_service.build_agent_config_snapshot

    async def fake_snapshot(*args, **kwargs):
        snap = await real_build_snapshot(*args, **kwargs)
        snap["model"] = {
            **snap["model"],
            "provider_uid": "prv_fake_team",
            "provider_code": "openai_team",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19996/v1",
            "model_code": "fake-team-model",
            "supports_vision": False,
            "supports_reasoning": False,
        }
        snap["runtime_settings"] = {
            **(snap.get("runtime_settings") or {}),
            "enable_subagent_delegation": False,
            "max_subagent_depth": 1,
        }
        return snap

    async def fake_creds(_provider_uid: str):
        return "sk-test-team", "http://127.0.0.1:19996/v1", "openai_compatible"

    async def fake_cfg(_provider_uid: str):
        return {
            "provider_code": "openai_team",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19996/v1",
            "api_key": "sk-test-team",
            "timeout_seconds": 30,
            "max_retries": 1,
            "extra_headers": {},
        }

    async def noop_close(_model):
        return None

    monkeypatch.setattr(run_service, "build_agent_config_snapshot", fake_snapshot)
    monkeypatch.setattr(pydantic_runner, "resolve_provider_credentials", fake_creds)
    monkeypatch.setattr(pydantic_runner, "resolve_provider_runtime_config", fake_cfg)
    monkeypatch.setattr(pydantic_runner, "build_pydantic_ai_model", lambda **_kwargs: model_obj)
    monkeypatch.setattr(pydantic_runner, "close_pydantic_ai_model", noop_close)


def test_builtin_agent_teams_seeded_idempotently():
    """验证 3 套内置智能体团队模板与 5 位内置团队专家幂等初始化，且逻辑删除后不复活。"""
    app = create_app()
    with TestClient(app) as client:
        headers = _login_headers(client)
        res = client.get("/api/v1/teams?page_size=50", headers=headers)
        assert res.status_code == 200, res.text
        items = res.json()["data"]["items"]
        by_uid = {item["team_uid"]: item for item in items}
        assert "team_builtin_data_report" in by_uid
        assert "team_builtin_doc_review" in by_uid
        assert "team_builtin_intel_brief" in by_uid
        assert by_uid["team_builtin_data_report"]["collaboration_mode"] == "pipeline"
        assert len(by_uid["team_builtin_data_report"]["sop_steps"]) == 3
        assert by_uid["team_builtin_doc_review"]["collaboration_mode"] == "parallel_review"
        assert by_uid["team_builtin_doc_review"]["reviewer_agent_uid"] == "agt_tpl_quality_reviewer"
        assert by_uid["team_builtin_intel_brief"]["collaboration_mode"] == "coordinator"

    async def _check_idempotency():
        async with AsyncSessionLocal() as db:
            # 再次执行种子初始化不会重复新增
            await ensure_default_agent_teams(db)
            rows = (
                await db.execute(
                    select(AgentTeam).where(
                        AgentTeam.team_uid.in_(
                            ["team_builtin_data_report", "team_builtin_doc_review", "team_builtin_intel_brief"]
                        )
                    )
                )
            ).scalars().all()
            assert len(rows) == 3

            # 模拟管理员逻辑删除一个内置模板后再次运行初始化，不应被复活
            target = next(r for r in rows if r.team_uid == "team_builtin_intel_brief")
            target.is_deleted = target.id
            await db.commit()

            await ensure_default_agent_teams(db)
            refreshed = (
                await db.execute(select(AgentTeam).where(AgentTeam.team_uid == "team_builtin_intel_brief"))
            ).scalars().first()
            assert refreshed is not None and refreshed.is_deleted != 0

            # 恢复该内置模板以便后续测试使用
            refreshed.is_deleted = 0
            await db.commit()

    asyncio.run(_check_idempotency())


def test_team_crud_inline_recruit_clone_and_rbac():
    """验证团队 CRUD、原子化同步招新专家、克隆模板与普通用户/管理员 RBAC 隔离。"""
    app = create_app()
    suffix = shortuuid.uuid()[:6].lower()
    with TestClient(app) as client:
        admin_headers = _login_headers(client)

        # 1. 创建团队：混用已有专家 + 同步招募 2 位新专家 + SOP 引用新专家名称
        create_payload = {
            "name": f"电商经营分析团队-{suffix}",
            "description": "负责周度 GMV 复盘与竞品定价洞察",
            "visibility": "private",
            "collaboration_mode": "pipeline",
            "members": [
                {
                    "agent_uid": "agt_tpl_data_analyst",
                    "role_title": "指标分析官",
                    "role_kind": "specialist",
                    "responsibility": "核算核心指标与异常波动",
                }
            ],
            "recruit_members": [
                {
                    "name": f"竞品定价员-{suffix}",
                    "role_title": "竞品定价调研员",
                    "role_kind": "specialist",
                    "responsibility": "搜集竞品促销与价格带变化",
                },
                {
                    "name": f"合规质检官-{suffix}",
                    "role_title": "合规质检审核官",
                    "role_kind": "reviewer",
                    "responsibility": "校验数据口径与结论合规性",
                },
            ],
            "sop_steps": [
                {"title": "指标拆解", "agent_uid": "agt_tpl_data_analyst", "instruction": "输出周度核心指标"},
                {"title": "竞品对比", "member_ref": f"竞品定价员-{suffix}", "instruction": "对比竞品定价", "require_confirmation": True},
                {"title": "质检复核", "member_ref": f"合规质检官-{suffix}", "instruction": "输出 PASS/REJECT 裁决"},
            ],
            "shared_instructions": "所有金额统一以万元计并标明统计区间。",
        }
        c_resp = client.post("/api/v1/teams", json=create_payload, headers=admin_headers)
        assert c_resp.status_code == 201, c_resp.text
        created = c_resp.json()["data"]
        team_uid = created["team_uid"]
        assert created["member_count"] == 3
        assert len(created["recruited_agents"]) == 2
        recruited_uids = [r["agent_uid"] for r in created["recruited_agents"]]
        assert len(created["sop_steps"]) == 3
        assert created["sop_steps"][1]["agent_uid"] == recruited_uids[0]
        assert created["sop_steps"][1]["require_confirmation"] is True
        assert created["sop_steps"][2]["agent_uid"] == recruited_uids[1]

        # 2. 按模式与关键词筛选
        f_resp = client.get(f"/api/v1/teams?collaboration_mode=pipeline&q={suffix}", headers=admin_headers)
        assert f_resp.status_code == 200
        assert any(t["team_uid"] == team_uid for t in f_resp.json()["data"]["items"])

        # 3. 更新团队：切为 parallel_review 并追加招募 1 位新专家
        u_resp = client.put(
            f"/api/v1/teams/{team_uid}",
            json={
                "collaboration_mode": "parallel_review",
                "max_review_rounds": 2,
                "reviewer_agent_uid": recruited_uids[1],
                "recruit_members": [
                    {
                        "name": f"周报总编-{suffix}",
                        "role_title": "高管周报撰写官",
                        "role_kind": "specialist",
                        "responsibility": "汇总最终周报产物",
                    }
                ],
            },
            headers=admin_headers,
        )
        assert u_resp.status_code == 200, u_resp.text
        updated = u_resp.json()["data"]
        assert updated["collaboration_mode"] == "parallel_review"
        assert updated["max_review_rounds"] == 2
        assert updated["reviewer_agent_uid"] == recruited_uids[1]
        assert updated["member_count"] == 4

        # 4. 创建普通非管理员用户，验证 RBAC 隔离与克隆内置模板
        normal_user = f"teamuser_{suffix}"
        nu_resp = client.post(
            "/api/v1/users",
            json={"username": normal_user, "password": "UserPass123!", "nickname": "团队测试员"},
            headers=admin_headers,
        )
        assert nu_resp.status_code == 201, nu_resp.text
        user_headers = _login_headers(client, username=normal_user, password="UserPass123!")

        # 普通用户无法查看/编辑管理员私有团队
        assert client.get(f"/api/v1/teams/{team_uid}", headers=user_headers).status_code == 403
        assert client.put(f"/api/v1/teams/{team_uid}", json={"name": "越权修改"}, headers=user_headers).status_code == 403

        # 普通用户可查看内置模板，但不可直接编辑/删除内置模板
        builtin_get = client.get("/api/v1/teams/team_builtin_data_report", headers=user_headers)
        assert builtin_get.status_code == 200
        assert builtin_get.json()["data"]["can_edit"] is False
        assert client.put("/api/v1/teams/team_builtin_data_report", json={"name": "篡改模板"}, headers=user_headers).status_code == 403
        assert client.delete("/api/v1/teams/team_builtin_data_report", headers=user_headers).status_code == 403

        # 普通用户可克隆内置模板为可编辑个人团队，发起会话并删除自己的团队
        clone_resp = client.post(
            "/api/v1/teams/team_builtin_data_report/clone",
            json={"name": f"我的数据分析团-{suffix}"},
            headers=user_headers,
        )
        assert clone_resp.status_code == 201, clone_resp.text
        cloned = clone_resp.json()["data"]
        assert cloned["is_builtin"] is False
        assert cloned["can_edit"] is True

        sess_resp = client.post(f"/api/v1/teams/{cloned['team_uid']}/sessions", headers=user_headers)
        assert sess_resp.status_code == 201, sess_resp.text
        sess_data = sess_resp.json()["data"]
        assert sess_data["team_uid"] == cloned["team_uid"]
        assert sess_data["team_name"] == f"我的数据分析团-{suffix}"

        assert client.delete(f"/api/v1/teams/{cloned['team_uid']}", headers=user_headers).status_code == 200

        # 5. 管理员删除团队后，底层招募的专家 AgentProfile 仍完整保留
        assert client.delete(f"/api/v1/teams/{team_uid}", headers=admin_headers).status_code == 200
        assert client.get(f"/api/v1/agents/{recruited_uids[0]}", headers=admin_headers).status_code == 200


def test_session_team_binding_filter_update_and_fork():
    """验证会话创建绑定 team_uid、按 team_uid 筛选、Fork 继承 team_uid 以及切换/清空团队。"""
    app = create_app()
    with TestClient(app) as client:
        headers = _login_headers(client)

        s_resp = client.post(
            "/api/v1/sessions",
            json={"team_uid": "team_builtin_doc_review", "title": "方案评审测试会话"},
            headers=headers,
        )
        assert s_resp.status_code == 201, s_resp.text
        sess = s_resp.json()["data"]
        sess_uid = sess["session_uid"]
        assert sess["team_uid"] == "team_builtin_doc_review"
        assert sess["team_collaboration_mode"] == "parallel_review"

        # 按 team_uid 筛选
        list_resp = client.get("/api/v1/sessions?team_uid=team_builtin_doc_review", headers=headers)
        assert list_resp.status_code == 200
        assert any(item["session_uid"] == sess_uid for item in list_resp.json()["data"]["items"])

        # Fork 继承 team_uid
        fork_resp = client.post(f"/api/v1/sessions/{sess_uid}/fork", json={}, headers=headers)
        assert fork_resp.status_code == 201, fork_resp.text
        forked = fork_resp.json()["data"]
        assert forked["team_uid"] == "team_builtin_doc_review"

        # 切换并清空 team_uid
        clear_resp = client.put(f"/api/v1/sessions/{sess_uid}", json={"team_uid": None}, headers=headers)
        assert clear_resp.status_code == 200
        assert clear_resp.json()["data"]["team_uid"] is None


def test_team_runtime_snapshot_instructions_and_shared_assets():
    """验证 3 种协作模式的快照构造、系统指令协议生成与团队共享知识库/技能/章程传播。"""
    app = create_app()
    with TestClient(app):
        pass

    async def _verify():
        suffix = shortuuid.uuid()[:6].lower()
        async with AsyncSessionLocal() as db:
            admin = (await db.execute(select(Admin).where(Admin.username == "admin", Admin.is_deleted == 0))).scalars().first()
            assert admin is not None

            kb = KnowledgeBase(
                kb_uid=f"kb_team_{suffix}",
                code=f"kb_team_{suffix}",
                name=f"团队共享知识库-{suffix}",
                description="存放业务指标口径",
                state=KnowledgeBaseState.READY,
                is_enabled=True,
                allow_auto_match=False,
                owner_id=admin.id,
            )
            sk = SkillDefinition(
                skill_uid=f"sk_team_{suffix}",
                code=f"sk_team_{suffix}",
                name=f"团队共享规范技能-{suffix}",
                description="统一输出模板规范",
                instructions_markdown="严格按团队模板排版。",
                state=SkillState.ACTIVE,
                is_enabled=True,
                allow_auto_match=False,
                owner_id=admin.id,
            )
            db.add(kb)
            db.add(sk)
            await db.commit()

            # 1. pipeline 模式（含 require_confirmation 与共享 KB/Skill）
            from app.schemas.teams.team import AgentTeamCreateIn, TeamMemberSpecIn, TeamSopStepIn

            pipe_detail, _ = await team_service.create_team(
                db,
                AgentTeamCreateIn(
                    name=f"管道团队-{suffix}",
                    collaboration_mode=TeamCollaborationMode.PIPELINE,
                    members=[
                        TeamMemberSpecIn(agent_uid="agt_tpl_data_analyst", role_title="分析官"),
                        TeamMemberSpecIn(agent_uid="agt_tpl_report_writer", role_title="撰写官"),
                    ],
                    sop_steps=[
                        TeamSopStepIn(title="数据核算", agent_uid="agt_tpl_data_analyst", instruction="核对数据", require_confirmation=True),
                        TeamSopStepIn(title="撰写报告", agent_uid="agt_tpl_report_writer", instruction="成稿交付"),
                    ],
                    shared_kb_uids=[kb.kb_uid],
                    shared_skill_uids=[sk.skill_uid],
                    shared_instructions="必须标注指标口径与置信区间。",
                ),
                actor=admin,
            )
            team_ctx = await team_service.resolve_team_runtime_context(db, pipe_detail["team_uid"], actor=admin)
            assert team_ctx is not None
            snap = await build_agent_config_snapshot(
                db,
                team_ctx["coordinator_agent_uid"],
                user_message="请做一份季度复盘",
                team_context=team_ctx,
                actor=admin,
            )
            # 共享 KB & Skill 已合并入快照，成员标记为 team_member
            assert any(k["kb_uid"] == kb.kb_uid for k in snap["knowledge_bases"])
            assert any(s["skill_uid"] == sk.skill_uid for s in snap["skills"])
            assert any(s.get("team_member") for s in snap["subagents"])

            instr = compose_system_instructions(snap, is_subagent=False)
            assert "当前激活的智能体团队与协作协议" in instr
            assert "顺序接力 SOP 执行协议" in instr
            assert "调用 ask_user 请人类确认" in instr
            assert "必须标注指标口径与置信区间" in instr

            # 子 Agent 继承团队章程与共享知识库
            child_snap = await build_agent_config_snapshot(
                db,
                "agt_tpl_data_analyst",
                user_message="核算数据",
                extra_kb_uids=team_ctx["shared_kb_uids"],
                extra_skill_uids=team_ctx["shared_skill_uids"],
                team_shared_instructions=team_ctx["shared_instructions"],
                actor=admin,
            )
            assert any(k["kb_uid"] == kb.kb_uid for k in child_snap["knowledge_bases"])
            child_instr = compose_system_instructions(child_snap, is_subagent=True)
            assert "所属团队章程与统一规范" in child_instr
            assert "必须标注指标口径与置信区间" in child_instr

            # 2. parallel_review 模式指令核验
            rev_ctx = await team_service.resolve_team_runtime_context(db, "team_builtin_doc_review", actor=admin)
            rev_snap = await build_agent_config_snapshot(
                db,
                rev_ctx["coordinator_agent_uid"],
                user_message="评审这份系统架构方案",
                team_context=rev_ctx,
                actor=admin,
            )
            rev_instr = compose_system_instructions(rev_snap, is_subagent=False)
            assert "并行 + 门下省质检审核协议" in rev_instr
            assert "tpl_quality_reviewer" in rev_instr
            assert "PASS/REJECT" in rev_instr

    asyncio.run(_verify())


def test_team_demo_execution_pipeline_and_parallel_review_trace():
    """验证 AG-UI 提交团队运行（pipeline & parallel_review）完整触发成员子 Run 并在运行检查器返回 team 元数据。"""
    app = create_app()
    with TestClient(app) as client:
        headers = _login_headers(client)

        for team_uid, expected_mode, expected_member_uid in (
            ("team_builtin_data_report", "pipeline", "agt_tpl_data_analyst"),
            ("team_builtin_doc_review", "parallel_review", "agt_tpl_quality_reviewer"),
        ):
            run_resp = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "messages": [{"role": "user", "content": f"请按团队流程分析季度业务表现（{expected_mode}）"}],
                    "forwardedProps": {
                        "team_uid": team_uid,
                        "model_uid": "mdl_demo_multi_agent",
                        "thinking_mode": "auto",
                    },
                },
            )
            assert run_resp.status_code == 200, run_resp.text
            run_uid = run_resp.headers.get("X-Run-Uid")
            assert run_uid

            tree_resp = client.get(f"/api/v1/runs/{run_uid}/tree", headers=headers)
            assert tree_resp.status_code == 200, tree_resp.text
            tree = tree_resp.json()["data"]
            assert tree["team"]["team_uid"] == team_uid
            assert tree["team"]["collaboration_mode"] == expected_mode
            sub_runs = [r for r in tree["runs"] if r["run_kind"] == "subagent"]
            assert len(sub_runs) >= 2
            assert any(r["agent_uid"] == expected_member_uid for r in sub_runs)


def test_in_chat_semantic_team_toolset_and_guardrails(monkeypatch):
    """验证对话内语义「招兵买马」5 个工具全链路执行、自动绑定当前会话，以及定时/子 Agent 护栏隔离。"""
    app = create_app()
    suffix = shortuuid.uuid()[:6].lower()
    seen_interactive_tools: list[str] = []
    seen_scheduled_tools: list[str] = []

    with TestClient(app) as client:
        headers = _login_headers(client)

        # A. 直接单测 5 个 toolset 执行器
        s_resp = client.post("/api/v1/sessions", json={"title": f"招兵买马测试-{suffix}"}, headers=headers)
        assert s_resp.status_code == 201
        sess_uid = s_resp.json()["data"]["session_uid"]

        async def _test_executors():
            async with AsyncSessionLocal() as db:
                admin = (await db.execute(select(Admin).where(Admin.username == "admin", Admin.is_deleted == 0))).scalars().first()
                assert admin is not None
                admin_id = admin.id

            c_res = await execute_create_agent_team_tool(
                owner_id=admin_id,
                session_uid=sess_uid,
                name=f"语义招兵团-{suffix}",
                description="对话中自动组建的分析与质检团队",
                collaboration_mode="parallel_review",
                members=[
                    {"name": f"舆情调研员-{suffix}", "role_title": "舆情调研员", "role_kind": "specialist", "responsibility": "收集舆情"},
                    {"name": f"审校把关官-{suffix}", "role_title": "门下省审校官", "role_kind": "reviewer", "responsibility": "把控准确性"},
                ],
                bind_current_session=True,
            )
            assert c_res["ok"] is True, c_res
            assert c_res["action"] == "created"
            assert c_res["bound_to_current_session"] is True
            assert c_res["recruited_count"] == 2
            created_uid = c_res["team"]["team_uid"]

            # 验证当前会话已自动绑定至新团队
            async with AsyncSessionLocal() as db:
                s_row = (await db.execute(select(AgentSession).where(AgentSession.session_uid == sess_uid))).scalars().first()
                assert s_row is not None and s_row.team_uid == created_uid

            l_res = await execute_list_agent_teams_tool(owner_id=admin_id, keyword=suffix)
            assert l_res["ok"] is True and any(t["team_uid"] == created_uid for t in l_res["teams"])

            u_res = await execute_update_agent_team_tool(
                owner_id=admin_id,
                team_uid_or_name=created_uid,
                collaboration_mode="coordinator",
                add_members=[{"name": f"汇总助手-{suffix}", "role_title": "汇总撰写官", "responsibility": "汇总报告"}],
            )
            assert u_res["ok"] is True and u_res["team"]["member_count"] == 3

            act_res = await execute_activate_team_template_tool(
                owner_id=admin_id,
                session_uid=sess_uid,
                template_ref="team_builtin_data_report",
                clone_as_mine=True,
                custom_name=f"激活模板副本-{suffix}",
                bind_current_session=True,
            )
            assert act_res["ok"] is True and act_res["action"] == "activated"
            cloned_uid = act_res["team"]["team_uid"]

            d1 = await execute_delete_agent_team_tool(owner_id=admin_id, team_uid_or_name=created_uid)
            d2 = await execute_delete_agent_team_tool(owner_id=admin_id, team_uid_or_name=cloned_uid)
            assert d1["ok"] is True and d2["ok"] is True

        asyncio.run(_test_executors())

        # B. 真实 PydanticAI FunctionModel 端到端验证：根交互对话暴露团队工具并可执行 create_agent_team
        async def interactive_stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[Any]:
            if not seen_interactive_tools:
                seen_interactive_tools.extend(t.name for t in info.function_tools)
            has_tool_return = any(
                isinstance(m, ModelRequest) and any(isinstance(p, ToolReturnPart) for p in m.parts)
                for m in messages
            )
            if not has_tool_return:
                yield {
                    0: DeltaToolCall(
                        name="create_agent_team",
                        json_args=json.dumps(
                            {
                                "name": f"AI对话自建团-{suffix}",
                                "collaboration_mode": "coordinator",
                                "members": [
                                    {"name": f"策略专家-{suffix}", "role_title": "策略分析官", "responsibility": "拆解增长策略"}
                                ],
                            },
                            ensure_ascii=False,
                        ),
                        tool_call_id=f"call_team_{suffix}",
                    )
                }
            else:
                yield f"已为你组建「AI对话自建团-{suffix}」，可前往 [智能体团队控制台](/teams) 管理。"

        _patch_real_function_model(monkeypatch, FunctionModel(stream_function=interactive_stream))
        ag_resp = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={
                "threadId": sess_uid,
                "messages": [{"role": "user", "content": "帮我组建一个增长策略团队"}],
                "forwardedProps": {"thinking_mode": "disabled"},
            },
        )
        assert ag_resp.status_code == 200, ag_resp.text
        run_uid = ag_resp.headers.get("X-Run-Uid")
        assert TEAM_TOOL_NAMES.issubset(set(seen_interactive_tools))

        async def _check_invocation_card():
            async with AsyncSessionLocal() as db:
                invs = (
                    await db.execute(
                        select(RunToolInvocation).where(
                            RunToolInvocation.root_run_uid == run_uid,
                            RunToolInvocation.tool_name == "create_agent_team",
                        )
                    )
                ).scalars().all()
                assert len(invs) == 1
                preview = json.loads(invs[0].result_preview or "{}")
                assert preview.get("ok") is True and preview.get("action") == "created"
                assert preview.get("recruited_count") == 1
                assert preview["team"]["name"] == f"AI对话自建团-{suffix}"

        asyncio.run(_check_invocation_card())

        # C. 无人值守定时任务运行不得挂载团队变更工具（防递归创建）
        async def scheduled_stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[Any]:
            seen_scheduled_tools.extend(t.name for t in info.function_tools)
            yield "定时巡检完成。"

        _patch_real_function_model(monkeypatch, FunctionModel(stream_function=scheduled_stream))
        sched_resp = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={
                "messages": [{"role": "user", "content": "执行例行巡检"}],
                "forwardedProps": {"trigger_type": "scheduled", "thinking_mode": "disabled"},
            },
        )
        assert sched_resp.status_code == 200, sched_resp.text
        assert TEAM_TOOL_NAMES.isdisjoint(set(seen_scheduled_tools))
