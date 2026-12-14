# @Time    : 2026-12-14 22:55:00
# @Author  : yangyuexiong
# @File    : test_mentions_and_prompt_templates.py

"""输入框 @Agent 显式点名（策略 B + 子 Agent 诚实拒单）与 / 快捷 Prompt 模板全链路测试。"""

import json
import os

from fastapi.testclient import TestClient
import shortuuid

from app.main import create_app
from app.runtime.engine.agent_factory import SUBAGENT_HARNESS_SYSTEM_RULES, compose_system_instructions
from app.runtime.engine.subagent_matcher import match_subagents_for_message

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")


def _login_headers(client: TestClient, username: str = "admin", password: str = "admin123") -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    token = resp.json()["data"]["token"]
    return {"Authorization": f"Bearer {token}"}


def _parse_sse_events(body: str) -> list[dict]:
    events: list[dict] = []
    for line in body.splitlines():
        if line.startswith("data: "):
            raw = line[6:].strip()
            if raw:
                try:
                    events.append(json.loads(raw))
                except json.JSONDecodeError:
                    pass
    return events


def test_subagent_matcher_pinning_and_strategy_b_prompt():
    """验证 @ 点名子 Agent 永不被 Top-K 截断、保留策略 B 备选，以及系统提示词包含策略 B 与诚实拒单规则。"""
    candidates = [
        {
            "agent_uid": f"agt_cand_{i}",
            "alias_name": f"specialist_{i}",
            "code": f"specialist_{i}",
            "name": f"专家 {i}",
            "delegation_description": "数据库 SQL 性能调优专家" if i == 2 else f"普通助手 {i}",
            "tags": ["SQL", "数据库"] if i == 2 else ["通用"],
            "capabilities_summary": {
                "tools": ["sql_explain(sql_explain)"] if i == 2 else [],
                "skills": [],
                "knowledge_bases": [],
            },
            "system_prompt_excerpt": "",
        }
        for i in range(12)
    ]

    routing = match_subagents_for_message(
        "帮我分析这条慢查询 SQL 的执行计划",
        candidates,
        pinned_agent_uids=["agt_cand_11", "agt_cand_9", "agt_cand_11"],
        max_candidates=4,
    )
    assert routing["strategy"] == "pinned_plus_dynamic_match"
    assert routing["pinned_count"] == 2
    assert routing["pinned_uids"] == ["agt_cand_11", "agt_cand_9"]

    selected = routing["matched_candidates"]
    assert [c["agent_uid"] for c in selected[:2]] == ["agt_cand_11", "agt_cand_9"]
    assert selected[0]["pinned"] is True
    assert selected[0]["match_source"] == "pinned_user"
    assert "用户 @ 点名" in selected[0]["match_reasons"]
    # 即使 max_candidates=4 且有 2 个点名，也至少保留 3 个非点名备选（含高分 SQL 专家）用于策略 B 自动补位
    assert len(selected) == 5
    assert any(c["agent_uid"] == "agt_cand_2" and not c["pinned"] for c in selected)

    root_prompt = compose_system_instructions(
        {
            "instructions": {"system_prompt": "你是主协调者。", "prompt_merge_strategy": "append_harness"},
            "subagents": selected,
        },
        is_subagent=False,
    )
    assert "[用户 @ 点名]" in root_prompt
    assert "策略 B" in root_prompt or "不打断流程" in root_prompt
    assert "无外部工具/知识库（纯语言分析）" in root_prompt
    assert "工具: sql_explain(sql_explain)" in root_prompt

    sub_prompt = compose_system_instructions(
        {"instructions": {"system_prompt": "你是前端专家。"}},
        is_subagent=True,
    )
    assert "诚实边界与拒单规范" in SUBAGENT_HARNESS_SYSTEM_RULES
    assert "严禁编造结果" in sub_prompt


def test_mentionable_agents_and_ag_ui_extra_subagent_uids():
    """验证可点名子 Agent 列表、RBAC 隔离、@ 点名通过 AG-UI 透传并在 local_demo 与 Run Tree 中生效。"""
    with TestClient(create_app()) as client:
        admin_headers = _login_headers(client)

        # 创建一个启用状态的共享专家子 Agent（绑定 local_demo 模型）
        suffix = shortuuid.uuid()[:6].lower()
        created_pub = client.post(
            "/api/v1/agents",
            headers=admin_headers,
            json={
                "code": f"sec_auditor_{suffix}",
                "name": f"安全审计专家_{suffix}",
                "description": "负责代码与配置安全审计",
                "tags_json": ["安全", "审计"],
                "visibility": "public",
                "is_enabled": True,
                "model_uid": "mdl_demo_multi_agent",
                "system_prompt": "你是安全审计专家。",
            },
        )
        assert created_pub.status_code == 201, created_pub.text
        pub_uid = created_pub.json()["data"]["agent_uid"]

        # 创建一个管理员私有 Agent，验证普通用户既看不到也无法通过 extra_subagent_uids 强行点名
        created_priv = client.post(
            "/api/v1/agents",
            headers=admin_headers,
            json={
                "code": f"admin_secret_{suffix}",
                "name": f"管理员私有专家_{suffix}",
                "description": "仅管理员可见",
                "visibility": "private",
                "is_enabled": True,
                "model_uid": "mdl_demo_multi_agent",
                "system_prompt": "私有专家。",
            },
        )
        assert created_priv.status_code == 201, created_priv.text
        priv_uid = created_priv.json()["data"]["agent_uid"]

        # 管理员调用 /mentionable 并排除 pub_uid
        m_res = client.get(
            f"/api/v1/agents/mentionable?exclude_agent_uid={pub_uid}",
            headers=admin_headers,
        )
        assert m_res.status_code == 200, m_res.text
        m_uids = [it["agent_uid"] for it in m_res.json()["data"]["items"]]
        assert pub_uid not in m_uids
        assert priv_uid in m_uids

        # 按关键词搜索 /mentionable
        q_res = client.get(f"/api/v1/agents/mentionable?q={suffix}", headers=admin_headers)
        assert q_res.status_code == 200
        q_uids = [it["agent_uid"] for it in q_res.json()["data"]["items"]]
        assert pub_uid in q_uids and priv_uid in q_uids

        # 创建普通用户验证 RBAC 隔离
        uname = f"mention_u_{suffix}"
        u_create = client.post(
            "/api/v1/users",
            headers=admin_headers,
            json={"username": uname, "password": "UserPass123!", "nickname": "测试成员"},
        )
        assert u_create.status_code in (200, 201), u_create.text
        user_headers = _login_headers(client, uname, "UserPass123!")

        user_m = client.get("/api/v1/agents/mentionable", headers=user_headers)
        assert user_m.status_code == 200
        user_m_uids = [it["agent_uid"] for it in user_m.json()["data"]["items"]]
        assert pub_uid in user_m_uids
        assert priv_uid not in user_m_uids

        # 普通用户通过 AG-UI 提交，同时传入公开 pub_uid 和无权的 priv_uid
        sess_uid = client.post("/api/v1/sessions", headers=user_headers, json={"title": "@点名测试"}).json()["data"][
            "session_uid"
        ]
        run_resp = client.post(
            "/api/v1/ag-ui/runs",
            headers=user_headers,
            json={
                "threadId": sess_uid,
                "messages": [{"id": "m1", "role": "user", "content": "请做一次综合评审"}],
                "forwardedProps": {
                    "agent_uid": "agt_default_coordinator",
                    "model_uid": "mdl_demo_multi_agent",
                    "thinking_mode": "enabled",
                    "extra_subagent_uids": [pub_uid, priv_uid],
                },
            },
        )
        assert run_resp.status_code == 200, run_resp.text
        run_uid = run_resp.headers["X-Run-Uid"]
        events = _parse_sse_events(run_resp.text)
        assert any(ev.get("type") == "RUN_FINISHED" for ev in events)

        tree_resp = client.get(f"/api/v1/runs/{run_uid}/tree", headers=user_headers)
        assert tree_resp.status_code == 200, tree_resp.text
        tree = tree_resp.json()["data"]
        sub_routing = tree["subagent_routing"]
        assert sub_routing is not None
        assert sub_routing["pinned_uids"] == [pub_uid]
        assert priv_uid not in sub_routing["pinned_uids"]
        assert sub_routing["pinned_count"] == 1
        assert any(r["agent_uid"] == pub_uid and r["run_kind"] == "subagent" for r in tree["runs"])
        assert not any(r["agent_uid"] == priv_uid for r in tree["runs"])


def test_prompt_templates_builtin_seed_crud_usage_and_rbac():
    """验证内置 5 条共享模板、CRUD、命令规范化与作用域唯一性、选用计数以及多租户 RBAC 隔离。"""
    with TestClient(create_app()) as client:
        admin_headers = _login_headers(client)
        suffix = shortuuid.uuid()[:6].lower()

        # 1. 验证内置 5 条共享模板已幂等初始化
        list_resp = client.get("/api/v1/prompt-templates", headers=admin_headers)
        assert list_resp.status_code == 200, list_resp.text
        builtins = {it["command"]: it for it in list_resp.json()["data"]["items"]}
        for cmd in ("review", "prd", "summary", "sql", "translate"):
            assert cmd in builtins
            assert builtins[cmd]["is_shared"] is True
            assert "{{" in builtins[cmd]["content"]

        # 2. 管理员创建共享模板（测试前导斜杠与大写自动归一化）
        shared_cmd = f"Arch_{suffix}"
        create_shared = client.post(
            "/api/v1/prompt-templates",
            headers=admin_headers,
            json={
                "command": f"/{shared_cmd}",
                "name": "架构评审模板",
                "description": "团队统一架构评审清单",
                "category": "产品与架构",
                "content": "请评审架构：\n{{粘贴方案}}",
                "default_thinking_mode": "enabled",
                "is_shared": True,
            },
        )
        assert create_shared.status_code == 201, create_shared.text
        shared_tpl = create_shared.json()["data"]
        assert shared_tpl["command"] == shared_cmd.lower()
        assert shared_tpl["is_shared"] is True
        assert shared_tpl["can_manage"] is True

        # 共享作用域内重复 command 返回 409
        dup_shared = client.post(
            "/api/v1/prompt-templates",
            headers=admin_headers,
            json={
                "command": shared_cmd.lower(),
                "name": "重复共享模板",
                "content": "重复内容",
                "is_shared": True,
            },
        )
        assert dup_shared.status_code == 409

        # 3. 创建两个普通用户验证 RBAC
        u1 = f"tpl_u1_{suffix}"
        u2 = f"tpl_u2_{suffix}"
        for uname in (u1, u2):
            r = client.post(
                "/api/v1/users",
                headers=admin_headers,
                json={"username": uname, "password": "UserPass123!", "nickname": uname},
            )
            assert r.status_code in (200, 201), r.text
        u1_headers = _login_headers(client, u1, "UserPass123!")
        u2_headers = _login_headers(client, u2, "UserPass123!")

        # 普通用户尝试创建共享模板 -> 403
        forbid_shared = client.post(
            "/api/v1/prompt-templates",
            headers=u1_headers,
            json={
                "command": f"bad_{suffix}",
                "name": "越权共享",
                "content": "hello",
                "is_shared": True,
            },
        )
        assert forbid_shared.status_code == 403

        # 普通用户创建与共享模板同名的个人私有模板（不同作用域允许共存）
        u1_create = client.post(
            "/api/v1/prompt-templates",
            headers=u1_headers,
            json={
                "command": shared_cmd.lower(),
                "name": "我的专属架构模板",
                "description": "个人定制版本",
                "category": "研发",
                "content": "按我的风格评审：\n{{粘贴代码}}",
                "default_thinking_mode": "auto",
            },
        )
        assert u1_create.status_code == 201, u1_create.text
        u1_tpl = u1_create.json()["data"]
        assert u1_tpl["is_shared"] is False
        assert u1_tpl["can_manage"] is True

        # u1 对共享模板可见但不可编辑/删除，但可以调用 /use 递增计数
        u1_list = client.get("/api/v1/prompt-templates", headers=u1_headers).json()["data"]["items"]
        shared_view_for_u1 = next(x for x in u1_list if x["template_uid"] == shared_tpl["template_uid"])
        assert shared_view_for_u1["can_manage"] is False

        assert (
            client.put(
                f"/api/v1/prompt-templates/{shared_tpl['template_uid']}",
                headers=u1_headers,
                json={"name": "篡改共享"},
            ).status_code
            == 403
        )
        assert (
            client.delete(
                f"/api/v1/prompt-templates/{shared_tpl['template_uid']}",
                headers=u1_headers,
            ).status_code
            == 403
        )
        use_res = client.post(f"/api/v1/prompt-templates/{shared_tpl['template_uid']}/use", headers=u1_headers)
        assert use_res.status_code == 200
        assert use_res.json()["data"]["usage_count"] == 1

        # u2 看不到、不能改也不能删 u1 的私有模板
        u2_uids = [it["template_uid"] for it in client.get("/api/v1/prompt-templates", headers=u2_headers).json()["data"]["items"]]
        assert u1_tpl["template_uid"] not in u2_uids
        assert shared_tpl["template_uid"] in u2_uids
        assert (
            client.put(
                f"/api/v1/prompt-templates/{u1_tpl['template_uid']}",
                headers=u2_headers,
                json={"name": "越权修改"},
            ).status_code
            == 403
        )
        assert (
            client.post(f"/api/v1/prompt-templates/{u1_tpl['template_uid']}/use", headers=u2_headers).status_code
            == 403
        )

        # u1 更新并删除自己的私有模板
        upd = client.put(
            f"/api/v1/prompt-templates/{u1_tpl['template_uid']}",
            headers=u1_headers,
            json={"name": "已更新个人模板", "default_thinking_mode": None},
        )
        assert upd.status_code == 200, upd.text
        assert upd.json()["data"]["name"] == "已更新个人模板"
        assert upd.json()["data"]["default_thinking_mode"] is None

        del_res = client.delete(f"/api/v1/prompt-templates/{u1_tpl['template_uid']}", headers=u1_headers)
        assert del_res.status_code == 200

        # 清理管理员创建的测试共享模板
        assert (
            client.delete(
                f"/api/v1/prompt-templates/{shared_tpl['template_uid']}",
                headers=admin_headers,
            ).status_code
            == 200
        )
