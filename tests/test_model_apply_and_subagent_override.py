# @Time    : 2026-12-22 00:35:00
# @Author  : yangyuexiong
# @File    : test_model_apply_and_subagent_override.py

"""模型批量应用到 Agent（Solution A）与对话本轮模型覆盖协同子 Agent 透传（Solution B）端到端测试。"""

import asyncio
from collections.abc import AsyncIterator
import json
import os

from fastapi.testclient import TestClient
from pydantic_ai import ModelMessage
from pydantic_ai.messages import ModelRequest, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
import shortuuid
from sqlalchemy import delete, select

from app.db.session import AsyncSessionLocal
from app.main import create_app
from app.models.admin import Admin
from app.models.runs.agent_run import AgentRun
from app.runtime.engine import pydantic_runner
from app.runtime.engine.agent_factory import resolve_provider_credentials

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")


def _login(client: TestClient, username: str = "admin", password: str = "admin123") -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['data']['token']}"}


def _create_provider_and_model(
    client: TestClient,
    headers: dict[str, str],
    *,
    code_suffix: str,
    model_code: str,
    display_name: str,
    capabilities: list[str] | None = None,
    is_shared: bool = False,
    provider_uid: str | None = None,
) -> tuple[str, str]:
    if not provider_uid:
        p_resp = client.post(
            "/api/v1/llm/providers",
            headers=headers,
            json={
                "code": f"prov_{code_suffix}",
                "name": f"测试供应商 {code_suffix}",
                "provider_type": "openai_compatible",
                "base_url": "http://127.0.0.1:19999/v1",
                "api_key": "sk-test-batch-apply",
                "is_enabled": True,
                "is_shared": is_shared,
            },
        )
        assert p_resp.status_code in (200, 201), p_resp.text
        provider_uid = p_resp.json()["data"]["provider_uid"]

    m_resp = client.post(
        "/api/v1/llm/models",
        headers=headers,
        json={
            "provider_uid": provider_uid,
            "model_code": model_code,
            "display_name": display_name,
            "capabilities_json": capabilities or ["chat", "tool_calling"],
            "supports_tools": True,
            "is_enabled": True,
        },
    )
    assert m_resp.status_code in (200, 201), m_resp.text
    return provider_uid, m_resp.json()["data"]["model_uid"]


def _create_agent(
    client: TestClient,
    headers: dict[str, str],
    *,
    code: str,
    name: str,
    model_uid: str,
    visibility: str = "private",
    enable_subagent_delegation: bool = False,
) -> dict:
    resp = client.post(
        "/api/v1/agents",
        headers=headers,
        json={
            "code": code,
            "name": name,
            "visibility": visibility,
            "model_uid": model_uid,
            "runtime_settings_json": {
                "enable_subagent_delegation": enable_subagent_delegation,
                "max_subagent_depth": 3,
                "enable_planning": False,
                "enable_web_search": False,
            },
        },
    )
    assert resp.status_code in (200, 201), resp.text
    return resp.json()["data"]


def test_batch_apply_model_scopes_and_validation():
    """验证批量应用模型接口对 all / demo_only / selected 三种模式及 Embedding 拦截、config_version 递增行为。"""
    suffix = shortuuid.uuid()[:6].lower()
    created_agents: list[str] = []
    created_models: list[str] = []
    created_providers: list[str] = []

    with TestClient(create_app()) as client:
        headers = _login(client)
        try:
            prov_uid, target_chat_uid = _create_provider_and_model(
                client,
                headers,
                code_suffix=f"batch_{suffix}",
                model_code=f"target-chat-{suffix}",
                display_name=f"Target Chat {suffix}",
            )
            created_providers.append(prov_uid)
            created_models.append(target_chat_uid)

            _, other_chat_uid = _create_provider_and_model(
                client,
                headers,
                code_suffix=f"batch_o_{suffix}",
                model_code=f"other-chat-{suffix}",
                display_name=f"Other Chat {suffix}",
                provider_uid=prov_uid,
            )
            created_models.append(other_chat_uid)

            _, emb_uid = _create_provider_and_model(
                client,
                headers,
                code_suffix=f"batch_e_{suffix}",
                model_code=f"emb-{suffix}",
                display_name=f"Emb {suffix}",
                capabilities=["embedding"],
                provider_uid=prov_uid,
            )
            created_models.append(emb_uid)

            ag_demo = _create_agent(
                client,
                headers,
                code=f"ag_demo_{suffix}",
                name="演示绑定测试子 Agent",
                model_uid="mdl_demo_multi_agent",
            )
            created_agents.append(ag_demo["agent_uid"])

            ag_custom = _create_agent(
                client,
                headers,
                code=f"ag_custom_{suffix}",
                name="自定义模型子 Agent",
                model_uid=other_chat_uid,
            )
            created_agents.append(ag_custom["agent_uid"])

            # 1. Embedding 模型不可作为对话 Agent 主模型
            emb_res = client.post(
                f"/api/v1/llm/models/{emb_uid}/apply-to-agents",
                headers=headers,
                json={"scope": "all"},
            )
            assert emb_res.status_code == 400

            # 2. demo_only 仅替换演示模型，不覆盖 ag_custom
            demo_res = client.post(
                f"/api/v1/llm/models/{target_chat_uid}/apply-to-agents",
                headers=headers,
                json={"scope": "demo_only"},
            )
            assert demo_res.status_code == 200, demo_res.text
            demo_data = demo_res.json()["data"]
            updated_uids = {item["agent_uid"] for item in demo_data["updated_agents"]}
            assert ag_demo["agent_uid"] in updated_uids
            assert ag_custom["agent_uid"] not in updated_uids

            ag_demo_after = client.get(f"/api/v1/agents/{ag_demo['agent_uid']}", headers=headers).json()["data"]
            assert ag_demo_after["model_uid"] == target_chat_uid
            assert ag_demo_after["config_version"] == ag_demo["config_version"] + 1

            ag_custom_mid = client.get(f"/api/v1/agents/{ag_custom['agent_uid']}", headers=headers).json()["data"]
            assert ag_custom_mid["model_uid"] == other_chat_uid

            # 3. selected 指定更新 ag_custom
            sel_res = client.post(
                f"/api/v1/llm/models/{target_chat_uid}/apply-to-agents",
                headers=headers,
                json={"scope": "selected", "agent_uids": [ag_custom["agent_uid"]]},
            )
            assert sel_res.status_code == 200, sel_res.text
            sel_data = sel_res.json()["data"]
            assert sel_data["updated_count"] == 1
            assert sel_data["updated_agents"][0]["agent_uid"] == ag_custom["agent_uid"]

            # 4. 重复对已应用的范围调用应计入 skipped_count，updated_count=0
            skip_res = client.post(
                f"/api/v1/llm/models/{target_chat_uid}/apply-to-agents",
                headers=headers,
                json={"scope": "selected", "agent_uids": [ag_demo["agent_uid"], ag_custom["agent_uid"]]},
            )
            assert skip_res.status_code == 200, skip_res.text
            assert skip_res.json()["data"]["updated_count"] == 0
            assert skip_res.json()["data"]["skipped_count"] == 2
        finally:
            for uid in created_agents:
                client.delete(f"/api/v1/agents/{uid}", headers=headers)
            for uid in created_models:
                client.delete(f"/api/v1/llm/models/{uid}", headers=headers)
            for uid in created_providers:
                client.delete(f"/api/v1/llm/providers/{uid}", headers=headers)


def test_batch_apply_model_rbac_non_admin():
    """验证非管理员仅能将可用/共享模型应用到自己的私有 Agent，不可越权改动默认主 Agent 或他人 Agent。"""
    suffix = shortuuid.uuid()[:6].lower()
    bob_username = f"bob_{suffix}"
    bob_password = "BobPass123!"
    bob_id: int | None = None
    admin_agents: list[str] = []
    bob_agents: list[str] = []
    created_models: list[str] = []
    created_providers: list[str] = []

    with TestClient(create_app()) as client:
        admin_headers = _login(client)

        async def _create_bob() -> int:
            async with AsyncSessionLocal() as db:
                user = Admin(username=bob_username, password="", nickname="Bob")
                await user.set_password(bob_password)
                db.add(user)
                await db.commit()
                await db.refresh(user)
                return user.id

        bob_id = asyncio.run(_create_bob())
        bob_headers = _login(client, bob_username, bob_password)

        try:
            shared_prov_uid, shared_model_uid = _create_provider_and_model(
                client,
                admin_headers,
                code_suffix=f"sh_{suffix}",
                model_code=f"shared-{suffix}",
                display_name=f"Shared {suffix}",
                is_shared=True,
            )
            created_providers.append(shared_prov_uid)
            created_models.append(shared_model_uid)

            priv_prov_uid, priv_model_uid = _create_provider_and_model(
                client,
                admin_headers,
                code_suffix=f"pv_{suffix}",
                model_code=f"priv-{suffix}",
                display_name=f"Priv {suffix}",
                is_shared=False,
            )
            created_providers.append(priv_prov_uid)
            created_models.append(priv_model_uid)

            admin_ag = _create_agent(
                client,
                admin_headers,
                code=f"adm_ag_{suffix}",
                name="管理员私有 Agent",
                model_uid="mdl_demo_multi_agent",
                visibility="private",
            )
            admin_agents.append(admin_ag["agent_uid"])

            bob_ag = _create_agent(
                client,
                bob_headers,
                code=f"bob_ag_{suffix}",
                name="Bob 私有 Agent",
                model_uid="mdl_demo_multi_agent",
                visibility="private",
            )
            bob_agents.append(bob_ag["agent_uid"])

            # 1. 非管理员使用未共享给他的管理员模型 -> 403
            forb_res = client.post(
                f"/api/v1/llm/models/{priv_model_uid}/apply-to-agents",
                headers=bob_headers,
                json={"scope": "all"},
            )
            assert forb_res.status_code == 403

            # 2. 非管理员将共享模型应用到 scope="all"，仅影响自己的私有 Agent
            ok_res = client.post(
                f"/api/v1/llm/models/{shared_model_uid}/apply-to-agents",
                headers=bob_headers,
                json={"scope": "all"},
            )
            assert ok_res.status_code == 200, ok_res.text
            data = ok_res.json()["data"]
            assert [item["agent_uid"] for item in data["updated_agents"]] == [bob_ag["agent_uid"]]

            # 确认默认主 Agent 与管理员 Agent 均未被修改
            admin_ag_after = client.get(f"/api/v1/agents/{admin_ag['agent_uid']}", headers=admin_headers).json()["data"]
            assert admin_ag_after["model_uid"] == "mdl_demo_multi_agent"

            default_ag = client.get("/api/v1/agents/agt_default_coordinator", headers=admin_headers).json()["data"]
            assert default_ag["model_uid"] != shared_model_uid
        finally:
            for uid in bob_agents:
                client.delete(f"/api/v1/agents/{uid}", headers=bob_headers)
            for uid in admin_agents:
                client.delete(f"/api/v1/agents/{uid}", headers=admin_headers)
            for uid in created_models:
                client.delete(f"/api/v1/llm/models/{uid}", headers=admin_headers)
            for uid in created_providers:
                client.delete(f"/api/v1/llm/providers/{uid}", headers=admin_headers)
            if bob_id is not None:

                async def _cleanup_bob() -> None:
                    async with AsyncSessionLocal() as db:
                        await db.execute(delete(Admin).where(Admin.id == bob_id))
                        await db.commit()

                asyncio.run(_cleanup_bob())


def test_subagent_model_override_propagation(monkeypatch):
    """验证 apply_model_to_subagents=False 时子 Agent 沿用自身模型 M2，=True 时实时覆盖为 M3。"""
    suffix = shortuuid.uuid()[:6].lower()
    created_agents: list[str] = []
    created_models: list[str] = []
    created_providers: list[str] = []
    invoked_model_codes: list[str] = []
    child_code = f"child_sub_{suffix}"

    def fake_build_model(**kwargs):
        invoked_model_codes.append(kwargs["model_code"])

        async def _stream_fn(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
            tool_names = {t.name for t in (info.function_tools or [])}
            has_tool_return = any(isinstance(m, ModelRequest) and any(isinstance(p, ToolReturnPart) for p in m.parts) for m in messages)
            if "delegate_subagent" in tool_names and not has_tool_return:
                yield {
                    0: DeltaToolCall(
                        name="delegate_subagent",
                        json_args=json.dumps({"agent_code": child_code, "task": "请核对模型版本"}, ensure_ascii=False),
                        tool_call_id=f"tc_sub_{shortuuid.uuid()[:8]}",
                    )
                }
                return
            if "delegate_subagent" not in tool_names:
                yield "子 Agent 已完成任务。"
                return
            yield "主协调 Agent 已汇总子 Agent 结论。"

        return FunctionModel(stream_function=_stream_fn)

    async def noop_close(_model):
        return None

    monkeypatch.setattr(pydantic_runner, "build_pydantic_ai_model", fake_build_model)
    monkeypatch.setattr(pydantic_runner, "close_pydantic_ai_model", noop_close)

    with TestClient(create_app()) as client:
        headers = _login(client)
        try:
            m1_code = f"m1-root-{suffix}"
            m2_code = f"m2-child-{suffix}"
            m3_code = f"m3-override-{suffix}"

            prov_uid, m1_uid = _create_provider_and_model(
                client,
                headers,
                code_suffix=f"subprop_{suffix}",
                model_code=m1_code,
                display_name="M1 Root",
            )
            created_providers.append(prov_uid)
            created_models.append(m1_uid)

            _, m2_uid = _create_provider_and_model(
                client,
                headers,
                code_suffix=f"subprop2_{suffix}",
                model_code=m2_code,
                display_name="M2 Child",
                provider_uid=prov_uid,
            )
            created_models.append(m2_uid)

            _, m3_uid = _create_provider_and_model(
                client,
                headers,
                code_suffix=f"subprop3_{suffix}",
                model_code=m3_code,
                display_name="M3 Override",
                provider_uid=prov_uid,
            )
            created_models.append(m3_uid)

            child_agent = _create_agent(
                client,
                headers,
                code=child_code,
                name="专属子 Agent",
                model_uid=m2_uid,
                enable_subagent_delegation=False,
            )
            created_agents.append(child_agent["agent_uid"])

            parent_agent = _create_agent(
                client,
                headers,
                code=f"parent_coord_{suffix}",
                name="主协调测试 Agent",
                model_uid=m1_uid,
                enable_subagent_delegation=True,
            )
            created_agents.append(parent_agent["agent_uid"])

            sess_uid = client.post(
                "/api/v1/sessions",
                headers=headers,
                json={"default_agent_uid": parent_agent["agent_uid"], "title": "子Agent模型透传测试"},
            ).json()["data"]["session_uid"]

            # 1. 关闭同步：仅主 Agent 使用 M3，子 Agent 仍使用各自配置的 M2
            invoked_model_codes.clear()
            resp_off = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_uid,
                    "messages": [{"role": "user", "content": "第一轮不覆盖子 Agent"}],
                    "forwardedProps": {
                        "agent_uid": parent_agent["agent_uid"],
                        "model_uid": m3_uid,
                        "apply_model_to_subagents": False,
                        "extra_subagent_uids": [child_agent["agent_uid"]],
                    },
                },
            )
            assert resp_off.status_code == 200, resp_off.text
            run_off_uid = resp_off.headers["X-Run-Uid"]
            assert invoked_model_codes == [m3_code, m2_code]

            # 2. 开启同步：主 Agent 与协同子 Agent 均使用 M3
            invoked_model_codes.clear()
            resp_on = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_uid,
                    "messages": [{"role": "user", "content": "第二轮同步覆盖子 Agent"}],
                    "forwardedProps": {
                        "agent_uid": parent_agent["agent_uid"],
                        "model_uid": m3_uid,
                        "apply_model_to_subagents": True,
                        "extra_subagent_uids": [child_agent["agent_uid"]],
                    },
                },
            )
            assert resp_on.status_code == 200, resp_on.text
            run_on_uid = resp_on.headers["X-Run-Uid"]
            assert invoked_model_codes == [m3_code, m3_code]

            async def _verify_runs():
                async with AsyncSessionLocal() as db:
                    off_runs = (await db.execute(select(AgentRun).where(AgentRun.root_run_uid == run_off_uid))).scalars().all()
                    off_child = [r for r in off_runs if r.run_kind == "subagent"]
                    assert len(off_child) == 1
                    assert (off_child[0].agent_config_snapshot_json or {}).get("model", {}).get("model_uid") == m2_uid

                    on_runs = (await db.execute(select(AgentRun).where(AgentRun.root_run_uid == run_on_uid))).scalars().all()
                    on_root = next(r for r in on_runs if r.run_uid == run_on_uid)
                    assert (on_root.input_payload_json or {}).get("subagent_model_uid_override") == m3_uid
                    on_child = [r for r in on_runs if r.run_kind == "subagent"]
                    assert len(on_child) == 1
                    assert (on_child[0].agent_config_snapshot_json or {}).get("model", {}).get("model_uid") == m3_uid

            asyncio.run(_verify_runs())
        finally:
            for uid in created_agents:
                client.delete(f"/api/v1/agents/{uid}", headers=headers)
            for uid in created_models:
                client.delete(f"/api/v1/llm/models/{uid}", headers=headers)
            for uid in created_providers:
                client.delete(f"/api/v1/llm/providers/{uid}", headers=headers)


def test_provider_api_key_strips_authorization_bearer_prefix():
    """验证新增与更新供应商时自动剥离误粘入的 Authorization / Bearer 前缀，仅加密保存纯 Token。"""
    suffix = shortuuid.uuid()[:6].lower()
    prov_uid: str | None = None
    raw_token_1 = f"gpustack_{suffix}_abc123xyz"
    raw_token_2 = f"sk-updated-{suffix}-9999"

    with TestClient(create_app()) as client:
        headers = _login(client)
        try:
            create_resp = client.post(
                "/api/v1/llm/providers",
                headers=headers,
                json={
                    "code": f"strip_bearer_{suffix}",
                    "name": f"Bearer 清洗测试 {suffix}",
                    "provider_type": "openai_compatible",
                    "base_url": "http://192.168.7.153/v1",
                    "api_key": f"Authorization: Bearer {raw_token_1}",
                    "is_enabled": True,
                },
            )
            assert create_resp.status_code in (200, 201), create_resp.text
            created = create_resp.json()["data"]
            prov_uid = created["provider_uid"]
            assert created["has_api_key"] is True
            assert "bearer" not in (created.get("api_key_masked") or "").lower()
            assert "authorization" not in (created.get("api_key_masked") or "").lower()

            key_after_create, base_url_1, _ = asyncio.run(resolve_provider_credentials(prov_uid))
            assert key_after_create == raw_token_1
            assert base_url_1 == "http://192.168.7.153/v1"

            upd_resp = client.put(
                f"/api/v1/llm/providers/{prov_uid}",
                headers=headers,
                json={
                    "api_key": f"  bearer   {raw_token_2}  ",
                },
            )
            assert upd_resp.status_code == 200, upd_resp.text
            updated = upd_resp.json()["data"]
            assert "bearer" not in (updated.get("api_key_masked") or "").lower()

            key_after_upd, _, _ = asyncio.run(resolve_provider_credentials(prov_uid))
            assert key_after_upd == raw_token_2
        finally:
            if prov_uid:
                client.delete(f"/api/v1/llm/providers/{prov_uid}", headers=headers)
