# @Time    : 2026-12-14 12:15:00
# @Author  : yangyuexiong
# @File    : test_multiuser_and_users_api.py

"""方案 A 回归测试：运行时/会话/绑定多用户隔离、用户管理 API、禁用与重置密码即时吊销、自助修改密码。"""

import asyncio
from io import BytesIO
import zipfile

from fastapi.testclient import TestClient
import shortuuid
from sqlalchemy import delete, select

from app.core.config import get_config
from app.db.session import AsyncSessionLocal
from app.main import create_app
from app.models.admin import Admin
from app.models.auth.api_key import ApiKey
from app.services.agents.agent_service import build_agent_config_snapshot
from app.services.auth.auth_service import reset_login_rate_limit_for_tests


def _login_full(client: TestClient, username: str, password: str) -> tuple[dict[str, str], dict]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    body = resp.json()["data"]
    return {"Authorization": f"Bearer {body['token']}"}, body


def _cleanup_users(user_ids: list[int]) -> None:
    if not user_ids:
        return

    async def _run() -> None:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(ApiKey).where(ApiKey.owner_id.in_(user_ids)))
            await db.execute(delete(Admin).where(Admin.id.in_(user_ids)))
            await db.commit()

    asyncio.run(_run())


def test_runtime_session_and_binding_isolation_for_non_admin():
    """验证普通成员在会话创建、运行态快照、自动匹配与 Agent 绑定中均无法越权访问他人私有资源。"""
    reset_login_rate_limit_for_tests()
    suffix = shortuuid.uuid()[:6].lower()
    keyword = f"quantumalpha{suffix}"
    member_username = f"member_{suffix}"
    member_password = "MemberPass123!"
    created_user_ids: list[int] = []

    with TestClient(create_app()) as client:
        admin_headers, _ = _login_full(client, "admin", "admin123")
        u_resp = client.post(
            "/api/v1/users",
            headers=admin_headers,
            json={"username": member_username, "password": member_password, "nickname": "Member"},
        )
        assert u_resp.status_code == 201, u_resp.text
        member_id = u_resp.json()["data"]["id"]
        created_user_ids.append(member_id)

        member_headers, member_login = _login_full(client, member_username, member_password)
        assert member_login["user"]["is_admin"] is False

        created_agent_uid = None
        created_provider_uid = None
        created_model_uid = None
        created_tool_uid = None
        created_mcp_uid = None
        created_skill_uid = None
        created_kb_uid = None
        member_agent_uid = None
        member_session_uid = None

        try:
            # 普通成员仍可看见预置的 local_demo 供应商与模型
            prv_list = client.get("/api/v1/llm/providers", headers=member_headers)
            assert prv_list.status_code == 200
            assert any(p["code"] == "local_demo" for p in prv_list.json()["data"]["items"])
            mdl_list = client.get("/api/v1/llm/models", headers=member_headers)
            assert mdl_list.status_code == 200
            assert any(m["model_uid"] == "mdl_demo_multi_agent" for m in mdl_list.json()["data"]["items"])

            # 管理员创建 6 类私有资源（均带有专属关键词用于触发自动匹配）
            ag_resp = client.post(
                "/api/v1/agents",
                headers=admin_headers,
                json={
                    "code": f"priv_ag_{suffix}",
                    "name": f"机密私有助手 {keyword}",
                    "description": f"处理 {keyword} 机密事务",
                    "tags_json": [keyword],
                    "visibility": "private",
                    "model_uid": "mdl_demo_multi_agent",
                    "system_prompt": "secret",
                },
            )
            assert ag_resp.status_code == 201, ag_resp.text
            created_agent_uid = ag_resp.json()["data"]["agent_uid"]

            prv_resp = client.post(
                "/api/v1/llm/providers",
                headers=admin_headers,
                json={
                    "code": f"priv_prv_{suffix}",
                    "name": "管理员私有供应商",
                    "provider_type": "openai_compatible",
                    "base_url": "https://api.example.com/v1",
                    "api_key": "sk-admin-secret-key",
                },
            )
            assert prv_resp.status_code == 201, prv_resp.text
            created_provider_uid = prv_resp.json()["data"]["provider_uid"]

            mdl_resp = client.post(
                "/api/v1/llm/models",
                headers=admin_headers,
                json={
                    "provider_uid": created_provider_uid,
                    "model_code": f"priv-model-{suffix}",
                    "display_name": "管理员私有模型",
                },
            )
            assert mdl_resp.status_code == 201, mdl_resp.text
            created_model_uid = mdl_resp.json()["data"]["model_uid"]

            tool_resp = client.post(
                "/api/v1/tools",
                headers=admin_headers,
                json={
                    "code": f"priv_tool_{suffix}",
                    "name": f"私有工具 {keyword}",
                    "description": f"执行 {keyword} 机密查询",
                    "tags_json": [keyword],
                    "allow_auto_match": True,
                    "execution_type": "http_webhook",
                    "execution_config_json": {"url": "https://example.com/hook", "method": "POST"},
                },
            )
            assert tool_resp.status_code == 201, tool_resp.text
            created_tool_uid = tool_resp.json()["data"]["tool_uid"]

            mcp_resp = client.post(
                "/api/v1/mcp-servers",
                headers=admin_headers,
                json={
                    "code": f"priv_mcp_{suffix}",
                    "name": f"私有 MCP {keyword}",
                    "description": f"连接 {keyword} 内部服务",
                    "transport_type": "streamable_http",
                    "endpoint_url": "https://example.com/mcp",
                    "allow_auto_match": True,
                },
            )
            assert mcp_resp.status_code == 201, mcp_resp.text
            created_mcp_uid = mcp_resp.json()["data"]["mcp_uid"]

            skill_resp = client.post(
                "/api/v1/skills",
                headers=admin_headers,
                json={
                    "code": f"priv_skill_{suffix}",
                    "name": f"私有技能 {keyword}",
                    "description": f"处理 {keyword} 机密流程",
                    "tags_json": [keyword],
                    "instructions_markdown": "secret instructions",
                    "allow_auto_match": True,
                },
            )
            assert skill_resp.status_code == 201, skill_resp.text
            created_skill_uid = skill_resp.json()["data"]["skill_uid"]

            kb_resp = client.post(
                "/api/v1/knowledge-bases",
                headers=admin_headers,
                json={
                    "code": f"priv_kb_{suffix}",
                    "name": f"私有知识库 {keyword}",
                    "description": f"存放 {keyword} 机密档案",
                    "allow_auto_match": True,
                },
            )
            assert kb_resp.status_code == 201, kb_resp.text
            created_kb_uid = kb_resp.json()["data"]["kb_uid"]

            # 1) 普通成员创建会话绑定管理员私有 Agent → 403
            bad_sess = client.post(
                "/api/v1/sessions",
                headers=member_headers,
                json={"default_agent_uid": created_agent_uid, "title": "越权会话"},
            )
            assert bad_sess.status_code == 403, bad_sess.text

            # 2) 普通成员创建正常会话后，尝试更新 default_agent_uid 指向管理员私有 Agent → 403
            ok_sess = client.post(
                "/api/v1/sessions",
                headers=member_headers,
                json={"title": "正常成员会话"},
            )
            assert ok_sess.status_code == 201, ok_sess.text
            member_session_uid = ok_sess.json()["data"]["session_uid"]

            upd_sess = client.put(
                f"/api/v1/sessions/{member_session_uid}",
                headers=member_headers,
                json={"default_agent_uid": created_agent_uid},
            )
            assert upd_sess.status_code == 403, upd_sess.text

            # 3) 普通成员通过 /api/v1/ag-ui/runs 越权调用管理员私有 Agent 或私有模型覆写 → 403
            agui_priv_agent = client.post(
                "/api/v1/ag-ui/runs",
                headers=member_headers,
                json={
                    "threadId": member_session_uid,
                    "messages": [{"role": "user", "content": "hello"}],
                    "forwardedProps": {"agent_uid": created_agent_uid},
                },
            )
            assert agui_priv_agent.status_code == 403, agui_priv_agent.text

            agui_priv_model = client.post(
                "/api/v1/ag-ui/runs",
                headers=member_headers,
                json={
                    "threadId": member_session_uid,
                    "messages": [{"role": "user", "content": "hello"}],
                    "forwardedProps": {"model_uid": created_model_uid},
                },
            )
            assert agui_priv_model.status_code == 403, agui_priv_model.text

            # 4) 运行时快照：自动匹配与显式 extra_*_uids 均不能泄漏管理员私有资源
            async def _build_member_snapshot() -> dict:
                async with AsyncSessionLocal() as db:
                    actor = (await db.execute(select(Admin).where(Admin.id == member_id))).scalars().first()
                    assert actor is not None
                    return await build_agent_config_snapshot(
                        db,
                        "agt_default_coordinator",
                        user_message=f"请用 {keyword} 帮我调研分析",
                        extra_tool_uids=[created_tool_uid],
                        extra_mcp_uids=[created_mcp_uid],
                        extra_skill_uids=[created_skill_uid],
                        extra_kb_uids=[created_kb_uid],
                        actor=actor,
                    )

            snap = asyncio.run(_build_member_snapshot())
            assert created_agent_uid not in {s["agent_uid"] for s in snap["subagents"]}
            assert created_tool_uid not in {t["tool_uid"] for t in snap["tools"]}
            assert created_mcp_uid not in {m["mcp_uid"] for m in snap["mcp_servers"]}
            assert created_skill_uid not in {s["skill_uid"] for s in snap["skills"]}
            assert created_kb_uid not in {k["kb_uid"] for k in snap["knowledge_bases"]}

            # 5) 普通成员在创建/编辑自己的 Agent 时，不能绑定管理员的私有模型或私有工具/MCP/Skill/KB
            bad_member_ag = client.post(
                "/api/v1/agents",
                headers=member_headers,
                json={
                    "code": f"mem_bad_ag_{suffix}",
                    "name": "越权模型 Agent",
                    "model_uid": created_model_uid,
                    "system_prompt": "hi",
                },
            )
            assert bad_member_ag.status_code == 403, bad_member_ag.text

            ok_member_ag = client.post(
                "/api/v1/agents",
                headers=member_headers,
                json={
                    "code": f"mem_ok_ag_{suffix}",
                    "name": "成员自有 Agent",
                    "model_uid": "mdl_demo_multi_agent",
                    "system_prompt": "hi",
                },
            )
            assert ok_member_ag.status_code == 201, ok_member_ag.text
            member_agent_uid = ok_member_ag.json()["data"]["agent_uid"]

            assert (
                client.put(
                    f"/api/v1/agents/{member_agent_uid}/tools",
                    headers=member_headers,
                    json=[{"tool_uid": created_tool_uid, "is_enabled": True}],
                ).status_code
                == 403
            )
            assert (
                client.put(
                    f"/api/v1/agents/{member_agent_uid}/mcp-servers",
                    headers=member_headers,
                    json=[{"mcp_uid": created_mcp_uid, "is_enabled": True}],
                ).status_code
                == 403
            )
            assert (
                client.put(
                    f"/api/v1/agents/{member_agent_uid}/skills",
                    headers=member_headers,
                    json=[{"skill_uid": created_skill_uid, "load_mode": "on_demand", "is_enabled": True}],
                ).status_code
                == 403
            )
            assert (
                client.put(
                    f"/api/v1/agents/{member_agent_uid}/knowledge-bases",
                    headers=member_headers,
                    json=[{"kb_uid": created_kb_uid, "is_enabled": True}],
                ).status_code
                == 403
            )
        finally:
            if member_session_uid:
                client.delete(f"/api/v1/sessions/{member_session_uid}", headers=member_headers)
            if member_agent_uid:
                client.delete(f"/api/v1/agents/{member_agent_uid}", headers=member_headers)
            if created_agent_uid:
                client.delete(f"/api/v1/agents/{created_agent_uid}", headers=admin_headers)
            if created_model_uid:
                client.delete(f"/api/v1/llm/models/{created_model_uid}", headers=admin_headers)
            if created_provider_uid:
                client.delete(f"/api/v1/llm/providers/{created_provider_uid}", headers=admin_headers)
            if created_tool_uid:
                client.delete(f"/api/v1/tools/{created_tool_uid}", headers=admin_headers)
            if created_mcp_uid:
                client.delete(f"/api/v1/mcp-servers/{created_mcp_uid}", headers=admin_headers)
            if created_skill_uid:
                client.delete(f"/api/v1/skills/{created_skill_uid}", headers=admin_headers)
            if created_kb_uid:
                client.delete(f"/api/v1/knowledge-bases/{created_kb_uid}", headers=admin_headers)
            _cleanup_users(created_user_ids)


def test_users_api_lifecycle_and_rbac_boundaries():
    """验证 /api/v1/users 完整生命周期、权限边界、防自删/防删超管、密码不回显及软删后用户名复用。"""
    reset_login_rate_limit_for_tests()
    suffix = shortuuid.uuid()[:6].lower()
    uname = f"teammate_{suffix}"
    created_user_ids: list[int] = []
    created_api_key_uid: str | None = None

    with TestClient(create_app()) as client:
        admin_headers, admin_login = _login_full(client, "admin", "admin123")
        assert admin_login["user"]["is_admin"] is True
        admin_id = admin_login["user"]["id"]

        me_admin = client.get("/api/v1/auth/me", headers=admin_headers)
        assert me_admin.status_code == 200
        assert me_admin.json()["data"]["is_admin"] is True

        try:
            # 1. 创建成员
            create_resp = client.post(
                "/api/v1/users",
                headers=admin_headers,
                json={
                    "username": uname,
                    "password": "InitPassword123!",
                    "nickname": "团队成员甲",
                    "mail": f"{uname}@example.com",
                    "department": "研发部",
                    "position": "后端工程师",
                    "login_type": "many",
                },
            )
            assert create_resp.status_code == 201, create_resp.text
            created = create_resp.json()["data"]
            assert "password" not in created
            assert created["username"] == uname
            assert created["is_enabled"] is True
            assert created["is_admin"] is False
            uid1 = created["id"]
            created_user_ids.append(uid1)

            # 重复用户名被拒绝
            dup_resp = client.post(
                "/api/v1/users",
                headers=admin_headers,
                json={"username": uname.upper(), "password": "InitPassword123!"},
            )
            assert dup_resp.status_code == 400

            # 2. 分页与关键词搜索
            list_resp = client.get(f"/api/v1/users?q={uname}&is_enabled=true", headers=admin_headers)
            assert list_resp.status_code == 200
            items = list_resp.json()["data"]["items"]
            assert len(items) == 1
            assert items[0]["id"] == uid1
            assert "password" not in items[0]

            # 3. 编辑成员资料
            upd_resp = client.put(
                f"/api/v1/users/{uid1}",
                headers=admin_headers,
                json={"nickname": "团队成员甲-更新", "department": "平台组"},
            )
            assert upd_resp.status_code == 200
            assert upd_resp.json()["data"]["nickname"] == "团队成员甲-更新"
            assert upd_resp.json()["data"]["department"] == "平台组"

            # 4. 普通成员访问 /api/v1/users 全部被 403 拦截
            member_headers, member_login = _login_full(client, uname, "InitPassword123!")
            assert member_login["user"]["is_admin"] is False
            assert client.get("/api/v1/auth/me", headers=member_headers).json()["data"]["is_admin"] is False
            assert client.get("/api/v1/users", headers=member_headers).status_code == 403
            assert (
                client.post(
                    "/api/v1/users",
                    headers=member_headers,
                    json={"username": f"illegal_{suffix}", "password": "Password123!"},
                ).status_code
                == 403
            )
            assert client.put(f"/api/v1/users/{uid1}", headers=member_headers, json={"nickname": "x"}).status_code == 403
            assert (
                client.post(
                    f"/api/v1/users/{uid1}/reset-password",
                    headers=member_headers,
                    json={"new_password": "Password123!"},
                ).status_code
                == 403
            )
            assert client.delete(f"/api/v1/users/{uid1}", headers=member_headers).status_code == 403

            # 5. 平台管理员使用 API Key 访问 /api/v1/users 被 require_admin_session 拒绝 (401)
            ak_resp = client.post("/api/v1/auth/api-keys", headers=admin_headers, json={"name": f"admin_key_{suffix}"})
            assert ak_resp.status_code == 201
            created_api_key_uid = ak_resp.json()["data"]["key_uid"]
            raw_api_key = ak_resp.json()["data"]["api_key"]
            client.cookies.clear()
            assert client.get("/api/v1/users", headers={"X-API-Key": raw_api_key}).status_code == 401

            # 6. 禁止禁用或删除自己 / 平台超级管理员
            assert client.put(f"/api/v1/users/{admin_id}", headers=admin_headers, json={"is_enabled": False}).status_code == 400
            assert client.delete(f"/api/v1/users/{admin_id}", headers=admin_headers).status_code == 400

            # 7. 删除成员并验证原用户名可复用
            del_resp = client.delete(f"/api/v1/users/{uid1}", headers=admin_headers)
            assert del_resp.status_code == 200
            assert del_resp.json()["code"] == 204

            # 旧令牌立刻失效
            assert client.get("/api/v1/auth/me", headers=member_headers).status_code == 401

            # 重新以同一用户名创建成功
            recreate = client.post(
                "/api/v1/users",
                headers=admin_headers,
                json={"username": uname, "password": "NewPassword123!"},
            )
            assert recreate.status_code == 201, recreate.text
            created_user_ids.append(recreate.json()["data"]["id"])
        finally:
            if created_api_key_uid:
                client.delete(f"/api/v1/auth/api-keys/{created_api_key_uid}", headers=admin_headers)
            _cleanup_users(created_user_ids)


def test_disabled_user_and_password_reset_revoke_sessions_and_keys():
    """验证禁用账号会即时失效既有会话令牌与 API Key 并拦截登录；重置密码会即时踢出旧会话。"""
    reset_login_rate_limit_for_tests()
    suffix = shortuuid.uuid()[:6].lower()
    uname = f"revoke_{suffix}"
    pwd1 = "FirstPass123!"
    pwd2 = "ResetPass456!"
    created_user_ids: list[int] = []

    with TestClient(create_app()) as client:
        admin_headers, _ = _login_full(client, "admin", "admin123")
        try:
            u_resp = client.post(
                "/api/v1/users",
                headers=admin_headers,
                json={"username": uname, "password": pwd1},
            )
            assert u_resp.status_code == 201
            uid = u_resp.json()["data"]["id"]
            created_user_ids.append(uid)

            # 成员登录并创建 API Key
            m_headers, _ = _login_full(client, uname, pwd1)
            ak_resp = client.post("/api/v1/auth/api-keys", headers=m_headers, json={"name": f"mkey_{suffix}"})
            assert ak_resp.status_code == 201
            raw_m_key = ak_resp.json()["data"]["api_key"]
            assert client.get("/api/v1/auth/me", headers={"X-API-Key": raw_m_key}).status_code == 200

            # 禁用成员
            dis_resp = client.put(f"/api/v1/users/{uid}", headers=admin_headers, json={"is_enabled": False})
            assert dis_resp.status_code == 200
            assert dis_resp.json()["data"]["is_enabled"] is False

            # 旧会话令牌失效、API Key 失效、再次登录被 403 拒绝
            assert client.get("/api/v1/auth/me", headers=m_headers).status_code in {401, 403}
            assert client.get("/api/v1/auth/me", headers={"X-API-Key": raw_m_key}).status_code in {401, 403}
            relogin_disabled = client.post("/api/v1/auth/login", json={"username": uname, "password": pwd1})
            assert relogin_disabled.status_code == 403

            # 重新启用成员并登录
            en_resp = client.put(f"/api/v1/users/{uid}", headers=admin_headers, json={"is_enabled": True})
            assert en_resp.status_code == 200
            m_headers_2, _ = _login_full(client, uname, pwd1)
            assert client.get("/api/v1/auth/me", headers=m_headers_2).status_code == 200

            # 管理员重置成员密码 → 旧会话立刻失效、旧密码登录失败、新密码登录成功
            rst_resp = client.post(
                f"/api/v1/users/{uid}/reset-password",
                headers=admin_headers,
                json={"new_password": pwd2},
            )
            assert rst_resp.status_code == 200
            assert client.get("/api/v1/auth/me", headers=m_headers_2).status_code == 401
            assert client.post("/api/v1/auth/login", json={"username": uname, "password": pwd1}).status_code == 401
            m_headers_3, _ = _login_full(client, uname, pwd2)
            assert client.get("/api/v1/auth/me", headers=m_headers_3).status_code == 200
        finally:
            _cleanup_users(created_user_ids)


def test_self_service_change_password():
    """验证自助修改密码校验原密码、拒绝 API Key 调用、吊销旧令牌并刷新当前会话 Cookie。"""
    reset_login_rate_limit_for_tests()
    suffix = shortuuid.uuid()[:6].lower()
    uname = f"selfpwd_{suffix}"
    pwd1 = "OldSecret123!"
    pwd2 = "NewSecret456!"
    created_user_ids: list[int] = []
    cookie_name = get_config().AUTH_COOKIE_NAME

    with TestClient(create_app()) as client:
        admin_headers, _ = _login_full(client, "admin", "admin123")
        try:
            u_resp = client.post(
                "/api/v1/users",
                headers=admin_headers,
                json={"username": uname, "password": pwd1},
            )
            assert u_resp.status_code == 201
            created_user_ids.append(u_resp.json()["data"]["id"])

            # 成员在两个会话登录（session A & session B）
            headers_a, _ = _login_full(client, uname, pwd1)
            headers_b, _ = _login_full(client, uname, pwd1)

            # 创建 API Key 验证不能用 API Key 改密（清理 Cookie 模拟纯 API Key 调用方）
            ak_resp = client.post("/api/v1/auth/api-keys", headers=headers_a, json={"name": f"pwdkey_{suffix}"})
            assert ak_resp.status_code == 201
            raw_key = ak_resp.json()["data"]["api_key"]
            client.cookies.clear()
            assert (
                client.post(
                    "/api/v1/auth/change-password",
                    headers={"X-API-Key": raw_key},
                    json={"current_password": pwd1, "new_password": pwd2},
                ).status_code
                == 401
            )

            # 当前密码错误 → 400
            assert (
                client.post(
                    "/api/v1/auth/change-password",
                    headers=headers_a,
                    json={"current_password": "WrongPassword!", "new_password": pwd2},
                ).status_code
                == 400
            )

            # 新密码与当前密码相同 → 400
            assert (
                client.post(
                    "/api/v1/auth/change-password",
                    headers=headers_a,
                    json={"current_password": pwd1, "new_password": pwd1},
                ).status_code
                == 400
            )

            # 正常修改密码
            chg_resp = client.post(
                "/api/v1/auth/change-password",
                headers=headers_a,
                json={"current_password": pwd1, "new_password": pwd2},
            )
            assert chg_resp.status_code == 200, chg_resp.text
            new_token = chg_resp.json()["data"]["token"]
            assert new_token
            assert chg_resp.cookies.get(cookie_name) == new_token

            # 旧会话 A 与 B 全部失效，新令牌有效
            assert client.get("/api/v1/auth/me", headers=headers_a).status_code == 401
            assert client.get("/api/v1/auth/me", headers=headers_b).status_code == 401
            assert (
                client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {new_token}"}).status_code
                == 200
            )

            # 旧密码登录失败，新密码登录成功
            assert client.post("/api/v1/auth/login", json={"username": uname, "password": pwd1}).status_code == 401
            headers_new, _ = _login_full(client, uname, pwd2)
            assert client.get("/api/v1/auth/me", headers=headers_new).status_code == 200
        finally:
            _cleanup_users(created_user_ids)


def _make_shared_skill_zip(code: str, name: str) -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            f"{code}/SKILL.md",
            f"---\nname: {name}\ncode: {code}\ndescription: shared pkg skill\nversion: 1.0.0\n---\n\n# Shared Body\n",
        )
    return buf.getvalue()


def test_shared_resources_across_five_domains_and_secret_masking():
    """验证 5 类资产团队共享开关、敏感凭据对非管理员屏蔽、只读可用/写保护及管理员切回私有。"""
    reset_login_rate_limit_for_tests()
    suffix = shortuuid.uuid()[:6].lower()
    kw = f"sharedkw{suffix}"
    uname = f"sharemember_{suffix}"
    pwd = "SharePass123!"
    created_user_ids: list[int] = []

    with TestClient(create_app()) as client:
        admin_headers, _ = _login_full(client, "admin", "admin123")
        u_resp = client.post("/api/v1/users", headers=admin_headers, json={"username": uname, "password": pwd})
        assert u_resp.status_code == 201, u_resp.text
        member_id = u_resp.json()["data"]["id"]
        created_user_ids.append(member_id)
        member_headers, _ = _login_full(client, uname, pwd)

        shared_provider_uid = None
        shared_chat_model_uid = None
        shared_emb_model_uid = None
        shared_tool_uid = None
        shared_mcp_uid = None
        shared_skill_uid = None
        imported_skill_uid = None
        shared_kb_uid = None
        member_agent_uid = None
        member_kb_uid = None

        try:
            # 1) 普通成员不能创建 is_shared=True 的 5 类资产 → 全部 403
            assert (
                client.post(
                    "/api/v1/llm/providers",
                    headers=member_headers,
                    json={
                        "code": f"bad_sp_{suffix}",
                        "name": "越权共享供应商",
                        "provider_type": "openai_compatible",
                        "is_shared": True,
                    },
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/v1/tools",
                    headers=member_headers,
                    json={"code": f"bad_st_{suffix}", "name": "越权共享工具", "is_shared": True},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/v1/mcp-servers",
                    headers=member_headers,
                    json={"code": f"bad_sm_{suffix}", "name": "越权共享MCP", "is_shared": True},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/v1/skills",
                    headers=member_headers,
                    json={"code": f"bad_ss_{suffix}", "name": "越权共享技能", "is_shared": True},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/api/v1/knowledge-bases",
                    headers=member_headers,
                    json={"code": f"bad_sk_{suffix}", "name": "越权共享KB", "is_shared": True},
                ).status_code
                == 403
            )

            # 2) 平台管理员创建 5 类团队共享资源（含敏感密钥/Header）
            prv_resp = client.post(
                "/api/v1/llm/providers",
                headers=admin_headers,
                json={
                    "code": f"shared_prv_{suffix}",
                    "name": "团队共享供应商",
                    "provider_type": "openai_compatible",
                    "base_url": "https://api.shared.example.com/v1",
                    "api_key": "sk-team-shared-secret-9999",
                    "extra_headers_json": {"X-Internal-Secret": "top-secret"},
                    "is_shared": True,
                },
            )
            assert prv_resp.status_code == 201, prv_resp.text
            shared_provider_uid = prv_resp.json()["data"]["provider_uid"]
            assert prv_resp.json()["data"]["is_shared"] is True
            assert prv_resp.json()["data"]["can_manage"] is True
            assert prv_resp.json()["data"]["api_key_masked"] is not None

            chat_mdl_resp = client.post(
                "/api/v1/llm/models",
                headers=admin_headers,
                json={
                    "provider_uid": shared_provider_uid,
                    "model_code": f"shared-chat-{suffix}",
                    "display_name": "团队共享对话模型",
                },
            )
            assert chat_mdl_resp.status_code == 201, chat_mdl_resp.text
            shared_chat_model_uid = chat_mdl_resp.json()["data"]["model_uid"]

            emb_mdl_resp = client.post(
                "/api/v1/llm/models",
                headers=admin_headers,
                json={
                    "provider_uid": shared_provider_uid,
                    "model_code": f"shared-emb-{suffix}",
                    "display_name": "团队共享向量模型",
                    "capabilities_json": ["embedding"],
                    "supports_tools": False,
                    "supports_reasoning": False,
                },
            )
            assert emb_mdl_resp.status_code == 201, emb_mdl_resp.text
            shared_emb_model_uid = emb_mdl_resp.json()["data"]["model_uid"]

            tool_resp = client.post(
                "/api/v1/tools",
                headers=admin_headers,
                json={
                    "code": f"shared_tool_{suffix}",
                    "name": f"团队共享工具 {kw}",
                    "description": f"执行 {kw} 公共查询",
                    "tags_json": [kw],
                    "allow_auto_match": True,
                    "execution_type": "http_webhook",
                    "execution_config_json": {
                        "url": "https://api.example.com/public",
                        "method": "POST",
                        "headers": {"Authorization": "Bearer secret-webhook-token"},
                    },
                    "is_shared": True,
                },
            )
            assert tool_resp.status_code == 201, tool_resp.text
            shared_tool_uid = tool_resp.json()["data"]["tool_uid"]

            mcp_resp = client.post(
                "/api/v1/mcp-servers",
                headers=admin_headers,
                json={
                    "code": f"shared_mcp_{suffix}",
                    "name": f"团队共享MCP {kw}",
                    "description": f"公共 {kw} 连接器",
                    "transport_type": "streamable_http",
                    "endpoint_url": "https://mcp.example.com/shared",
                    "auth_type": "bearer_token",
                    "auth_config_raw": "mcp-secret-bearer-token-1234",
                    "allow_auto_match": True,
                    "is_shared": True,
                },
            )
            assert mcp_resp.status_code == 201, mcp_resp.text
            shared_mcp_uid = mcp_resp.json()["data"]["mcp_uid"]

            skill_resp = client.post(
                "/api/v1/skills",
                headers=admin_headers,
                json={
                    "code": f"shared_skill_{suffix}",
                    "name": f"团队共享技能 {kw}",
                    "description": f"处理 {kw} 标准流程",
                    "tags_json": [kw],
                    "instructions_markdown": "# 团队共享规范",
                    "allow_auto_match": True,
                    "is_shared": True,
                },
            )
            assert skill_resp.status_code == 201, skill_resp.text
            shared_skill_uid = skill_resp.json()["data"]["skill_uid"]

            imp_code = f"shared_pkg_{suffix}"
            imp_resp = client.post(
                "/api/v1/skills/import",
                headers=admin_headers,
                files={"file": (f"{imp_code}.zip", _make_shared_skill_zip(imp_code, "导入共享技能"), "application/zip")},
                data={"on_conflict": "overwrite", "is_shared": "true"},
            )
            assert imp_resp.status_code == 201, imp_resp.text
            imported_skill_uid = imp_resp.json()["data"]["skill_uid"]
            assert imp_resp.json()["data"]["is_shared"] is True

            kb_resp = client.post(
                "/api/v1/knowledge-bases",
                headers=admin_headers,
                json={
                    "code": f"shared_kb_{suffix}",
                    "name": f"团队共享知识库 {kw}",
                    "description": f"存放 {kw} 公共规范",
                    "allow_auto_match": True,
                    "is_shared": True,
                },
            )
            assert kb_resp.status_code == 201, kb_resp.text
            shared_kb_uid = kb_resp.json()["data"]["kb_uid"]

            # 管理员为共享知识库上传一篇文档（使知识库非空以参与自动匹配，并用于验证只读查看/禁止删除）
            doc_resp = client.post(
                f"/api/v1/knowledge-bases/{shared_kb_uid}/documents",
                headers=admin_headers,
                files={"file": (f"{kw}_guide.txt", f"这是关于 {kw} 的团队共享规范文档内容。".encode("utf-8"), "text/plain")},
            )
            assert doc_resp.status_code == 201, doc_resp.text
            shared_doc_uid = doc_resp.json()["data"]["doc_uid"]

            # 3) 普通成员列表可见 + is_shared=True + can_manage=False + 敏感凭据彻底屏蔽
            m_prvs = client.get("/api/v1/llm/providers?page_size=100", headers=member_headers).json()["data"]["items"]
            m_prv = next((p for p in m_prvs if p["provider_uid"] == shared_provider_uid), None)
            assert m_prv is not None
            assert m_prv["is_shared"] is True
            assert m_prv["can_manage"] is False
            assert m_prv["has_api_key"] is True
            assert m_prv["api_key_masked"] is None
            assert m_prv["extra_headers_json"] == {}

            m_mdls = client.get("/api/v1/llm/models?page_size=100", headers=member_headers).json()["data"]["items"]
            m_chat_mdl = next((m for m in m_mdls if m["model_uid"] == shared_chat_model_uid), None)
            assert m_chat_mdl is not None
            assert m_chat_mdl["is_shared"] is True
            assert m_chat_mdl["can_manage"] is False

            m_tools = client.get("/api/v1/tools?page_size=100", headers=member_headers).json()["data"]["items"]
            m_tool = next((t for t in m_tools if t["tool_uid"] == shared_tool_uid), None)
            assert m_tool is not None
            assert m_tool["is_shared"] is True
            assert m_tool["can_manage"] is False
            assert m_tool["execution_config_json"].get("headers") == {}

            m_mcps = client.get("/api/v1/mcp-servers?page_size=100", headers=member_headers).json()["data"]["items"]
            m_mcp = next((m for m in m_mcps if m["mcp_uid"] == shared_mcp_uid), None)
            assert m_mcp is not None
            assert m_mcp["is_shared"] is True
            assert m_mcp["can_manage"] is False
            assert m_mcp["has_auth_config"] is True
            assert m_mcp["auth_config_masked"] is None

            m_skills = client.get("/api/v1/skills?page_size=100", headers=member_headers).json()["data"]["items"]
            m_skill = next((s for s in m_skills if s["skill_uid"] == shared_skill_uid), None)
            assert m_skill is not None and m_skill["is_shared"] is True and m_skill["can_manage"] is False
            assert any(s["skill_uid"] == imported_skill_uid and s["is_shared"] is True for s in m_skills)

            m_kbs = client.get("/api/v1/knowledge-bases?page_size=100", headers=member_headers).json()["data"]["items"]
            m_kb = next((k for k in m_kbs if k["kb_uid"] == shared_kb_uid), None)
            assert m_kb is not None and m_kb["is_shared"] is True and m_kb["can_manage"] is False

            # 4) 普通成员可只读使用共享资源：建 Agent、绑能力、建 KB 用共享 Embedding、查技能详情/导出、KB 召回、运行态自动匹配
            ag_resp = client.post(
                "/api/v1/agents",
                headers=member_headers,
                json={
                    "code": f"mem_use_shared_{suffix}",
                    "name": "使用共享资源的成员 Agent",
                    "model_uid": shared_chat_model_uid,
                    "system_prompt": "hi",
                },
            )
            assert ag_resp.status_code == 201, ag_resp.text
            member_agent_uid = ag_resp.json()["data"]["agent_uid"]

            assert (
                client.put(
                    f"/api/v1/agents/{member_agent_uid}/tools",
                    headers=member_headers,
                    json=[{"tool_uid": shared_tool_uid, "is_enabled": True}],
                ).status_code
                == 200
            )
            assert (
                client.put(
                    f"/api/v1/agents/{member_agent_uid}/mcp-servers",
                    headers=member_headers,
                    json=[{"mcp_uid": shared_mcp_uid, "is_enabled": True}],
                ).status_code
                == 200
            )
            assert (
                client.put(
                    f"/api/v1/agents/{member_agent_uid}/skills",
                    headers=member_headers,
                    json=[{"skill_uid": shared_skill_uid, "load_mode": "on_demand", "is_enabled": True}],
                ).status_code
                == 200
            )
            assert (
                client.put(
                    f"/api/v1/agents/{member_agent_uid}/knowledge-bases",
                    headers=member_headers,
                    json=[{"kb_uid": shared_kb_uid, "is_enabled": True}],
                ).status_code
                == 200
            )

            mem_kb_resp = client.post(
                "/api/v1/knowledge-bases",
                headers=member_headers,
                json={
                    "code": f"mem_kb_emb_{suffix}",
                    "name": "使用共享向量模型的个人知识库",
                    "embedding_model_uid": shared_emb_model_uid,
                },
            )
            assert mem_kb_resp.status_code == 201, mem_kb_resp.text
            member_kb_uid = mem_kb_resp.json()["data"]["kb_uid"]

            assert client.get(f"/api/v1/skills/{shared_skill_uid}", headers=member_headers).status_code == 200
            assert client.get(f"/api/v1/skills/{shared_skill_uid}/export", headers=member_headers).status_code == 200
            assert client.get(f"/api/v1/knowledge-bases/{shared_kb_uid}/documents", headers=member_headers).status_code == 200
            assert (
                client.get(
                    f"/api/v1/knowledge-bases/{shared_kb_uid}/documents/{shared_doc_uid}/chunks",
                    headers=member_headers,
                ).status_code
                == 200
            )
            assert (
                client.delete(
                    f"/api/v1/knowledge-bases/{shared_kb_uid}/documents/{shared_doc_uid}",
                    headers=member_headers,
                ).status_code
                == 403
            )
            assert (
                client.post(
                    f"/api/v1/knowledge-bases/{shared_kb_uid}/retrieve",
                    headers=member_headers,
                    json={"query": kw},
                ).status_code
                == 200
            )

            async def _build_member_shared_snap() -> dict:
                async with AsyncSessionLocal() as db:
                    actor = (await db.execute(select(Admin).where(Admin.id == member_id))).scalars().first()
                    return await build_agent_config_snapshot(
                        db,
                        "agt_default_coordinator",
                        user_message=f"帮我使用 {kw} 查询",
                        model_uid_override=shared_chat_model_uid,
                        actor=actor,
                    )

            snap = asyncio.run(_build_member_shared_snap())
            assert snap["model"]["model_uid"] == shared_chat_model_uid
            assert shared_tool_uid in {t["tool_uid"] for t in snap["tools"]}
            assert shared_mcp_uid in {m["mcp_uid"] for m in snap["mcp_servers"]}
            assert shared_skill_uid in {s["skill_uid"] for s in snap["skills"]}
            assert shared_kb_uid in {k["kb_uid"] for k in snap["knowledge_bases"]}

            # 5) 写保护：普通成员禁止编辑/删除/测连通性/上传删文档/重建索引 → 全部 403
            assert client.put(f"/api/v1/llm/providers/{shared_provider_uid}", headers=member_headers, json={"name": "hack"}).status_code == 403
            assert client.delete(f"/api/v1/llm/providers/{shared_provider_uid}", headers=member_headers).status_code == 403
            assert client.post(f"/api/v1/llm/providers/{shared_provider_uid}/test", headers=member_headers).status_code == 403
            assert client.put(f"/api/v1/llm/models/{shared_chat_model_uid}", headers=member_headers, json={"display_name": "hack"}).status_code == 403
            assert client.put(f"/api/v1/tools/{shared_tool_uid}", headers=member_headers, json={"name": "hack"}).status_code == 403
            assert client.delete(f"/api/v1/tools/{shared_tool_uid}", headers=member_headers).status_code == 403
            assert client.put(f"/api/v1/mcp-servers/{shared_mcp_uid}", headers=member_headers, json={"name": "hack"}).status_code == 403
            assert client.post(f"/api/v1/mcp-servers/{shared_mcp_uid}/test", headers=member_headers).status_code == 403
            assert client.put(f"/api/v1/skills/{shared_skill_uid}", headers=member_headers, json={"name": "hack"}).status_code == 403
            assert client.delete(f"/api/v1/skills/{shared_skill_uid}", headers=member_headers).status_code == 403
            assert client.put(f"/api/v1/knowledge-bases/{shared_kb_uid}", headers=member_headers, json={"name": "hack"}).status_code == 403
            assert client.delete(f"/api/v1/knowledge-bases/{shared_kb_uid}", headers=member_headers).status_code == 403
            assert client.post(f"/api/v1/knowledge-bases/{shared_kb_uid}/reindex", headers=member_headers).status_code == 403
            assert (
                client.post(
                    f"/api/v1/knowledge-bases/{shared_kb_uid}/documents",
                    headers=member_headers,
                    files={"file": ("hack.txt", b"hello", "text/plain")},
                ).status_code
                == 403
            )

            # 6) 管理员切回私有后普通成员不再可见；系统预置 local_demo 与内置工具禁止取消共享 (400)
            assert client.put(f"/api/v1/llm/providers/{shared_provider_uid}", headers=admin_headers, json={"is_shared": False}).status_code == 200
            m_prvs_after = client.get("/api/v1/llm/providers?page_size=100", headers=member_headers).json()["data"]["items"]
            assert not any(p["provider_uid"] == shared_provider_uid for p in m_prvs_after)

            assert client.put("/api/v1/llm/providers/prv_local_demo", headers=admin_headers, json={"is_shared": False}).status_code == 400
            assert client.put("/api/v1/tools/tol_web_search", headers=admin_headers, json={"is_shared": False}).status_code == 400
        finally:
            if member_kb_uid:
                client.delete(f"/api/v1/knowledge-bases/{member_kb_uid}", headers=member_headers)
            if member_agent_uid:
                client.delete(f"/api/v1/agents/{member_agent_uid}", headers=member_headers)
            if shared_chat_model_uid:
                client.delete(f"/api/v1/llm/models/{shared_chat_model_uid}", headers=admin_headers)
            if shared_emb_model_uid:
                client.delete(f"/api/v1/llm/models/{shared_emb_model_uid}", headers=admin_headers)
            if shared_provider_uid:
                client.delete(f"/api/v1/llm/providers/{shared_provider_uid}", headers=admin_headers)
            if shared_tool_uid:
                client.delete(f"/api/v1/tools/{shared_tool_uid}", headers=admin_headers)
            if shared_mcp_uid:
                client.delete(f"/api/v1/mcp-servers/{shared_mcp_uid}", headers=admin_headers)
            if shared_skill_uid:
                client.delete(f"/api/v1/skills/{shared_skill_uid}", headers=admin_headers)
            if imported_skill_uid:
                client.delete(f"/api/v1/skills/{imported_skill_uid}", headers=admin_headers)
            if shared_kb_uid:
                client.delete(f"/api/v1/knowledge-bases/{shared_kb_uid}", headers=admin_headers)
            _cleanup_users(created_user_ids)
