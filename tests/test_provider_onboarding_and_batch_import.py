# -*- coding: utf-8 -*-
# @Time    : 2026-12-27 00:25:00
# @Author  : yangyuexiong
# @File    : test_provider_onboarding_and_batch_import.py

"""模型供应商免填唯一编码自动生成与一站式多选批量导入模型（含设默认、替换演示 Agent 与多租户隔离）端到端测试。"""

import os

from fastapi.testclient import TestClient
import shortuuid

from app.main import create_app

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")


def _login(client: TestClient, username: str = "admin", password: str = "admin123") -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['data']['token']}"}


def test_auto_generated_provider_code_and_explicit_duplicate_guard():
    """验证新增模型供应商省略 code 时自动生成不冲突编码，显式传重复 code 仍返回 400(10003)。"""
    suffix = shortuuid.uuid()[:6].lower()
    created_providers: list[str] = []

    with TestClient(create_app()) as client:
        headers = _login(client)
        try:
            # 1) 英文名称省略 code -> 自动生成可读 slug
            p1 = client.post(
                "/api/v1/llm/providers",
                headers=headers,
                json={
                    "name": f"GPUStack {suffix}",
                    "provider_type": "openai_compatible",
                    "base_url": "http://192.168.7.153/v1",
                    "api_key": "Authorization: Bearer gpustack_auto_code_token",
                },
            )
            assert p1.status_code == 201, p1.text
            d1 = p1.json()["data"]
            created_providers.append(d1["provider_uid"])
            assert d1["code"] == f"gpustack_{suffix}"
            assert d1["has_api_key"] is True

            # 2) 同名再次省略 code -> 自动递增后缀 _2 不冲突
            p2 = client.post(
                "/api/v1/llm/providers",
                headers=headers,
                json={
                    "name": f"GPUStack {suffix}",
                    "provider_type": "openai_compatible",
                    "base_url": "http://192.168.7.154/v1",
                },
            )
            assert p2.status_code == 201, p2.text
            d2 = p2.json()["data"]
            created_providers.append(d2["provider_uid"])
            assert d2["code"] == f"gpustack_{suffix}_2"

            # 3) 纯中文名称省略 code -> 自动基于 Base URL 主机名生成唯一编码
            p3 = client.post(
                "/api/v1/llm/providers",
                headers=headers,
                json={
                    "name": "公司内网推理网关",
                    "provider_type": "openai_compatible",
                    "base_url": "http://10.20.30.40/v1",
                },
            )
            assert p3.status_code == 201, p3.text
            d3 = p3.json()["data"]
            created_providers.append(d3["provider_uid"])
            assert "10_20_30_40" in d3["code"]

            # 4) 显式传入已存在 code 仍保持 400 / 10003 契约
            dup = client.post(
                "/api/v1/llm/providers",
                headers=headers,
                json={
                    "code": d1["code"],
                    "name": "重复编码测试",
                    "provider_type": "openai_compatible",
                },
            )
            assert dup.status_code == 400
            assert dup.json()["code"] == 10003
        finally:
            for uid in created_providers:
                client.delete(f"/api/v1/llm/providers/{uid}", headers=headers)


def test_batch_import_models_default_and_demo_agent_replacement():
    """验证批量导入一次创建对话+向量模型、指定主力默认、仅替换演示 Agent 且重复导入幂等跳过。"""
    suffix = shortuuid.uuid()[:6].lower()
    created_agents: list[str] = []
    created_models: list[str] = []
    created_providers: list[str] = []

    with TestClient(create_app()) as client:
        headers = _login(client)
        # 记录当前默认模型及默认主 Agent 模型，测试结束后还原
        all_agents_before = client.get("/api/v1/agents?page=1&page_size=100", headers=headers).json()["data"]["items"]
        orig_agent_models = {a["agent_uid"]: a["model_uid"] for a in all_agents_before}
        all_models_before = client.get("/api/v1/llm/models?page=1&page_size=100", headers=headers).json()["data"]["items"]
        orig_default_model_uid = next((m["model_uid"] for m in all_models_before if m["is_default"]), None)

        try:
            # 准备一个已有自定义非演示模型的 Agent（demo_only 模式下应保持不变）
            custom_prv = client.post(
                "/api/v1/llm/providers",
                headers=headers,
                json={
                    "name": f"Keep Custom {suffix}",
                    "provider_type": "openai_compatible",
                    "base_url": "http://127.0.0.1:19801/v1",
                    "api_key": "sk-keep",
                },
            ).json()["data"]
            created_providers.append(custom_prv["provider_uid"])
            custom_mdl = client.post(
                "/api/v1/llm/models",
                headers=headers,
                json={
                    "provider_uid": custom_prv["provider_uid"],
                    "model_code": f"custom-keep-{suffix}",
                    "display_name": "保留自定义模型",
                    "capabilities_json": ["chat", "tool_calling"],
                },
            ).json()["data"]
            created_models.append(custom_mdl["model_uid"])

            demo_agent = client.post(
                "/api/v1/agents",
                headers=headers,
                json={
                    "code": f"ag_demo_{suffix}",
                    "name": f"演示模型助手_{suffix}",
                    "model_uid": "mdl_demo_multi_agent",
                },
            ).json()["data"]
            created_agents.append(demo_agent["agent_uid"])

            custom_agent = client.post(
                "/api/v1/agents",
                headers=headers,
                json={
                    "code": f"ag_custom_{suffix}",
                    "name": f"自定义模型助手_{suffix}",
                    "model_uid": custom_mdl["model_uid"],
                },
            ).json()["data"]
            created_agents.append(custom_agent["agent_uid"])

            # 创建目标供应商并一次性批量导入 3 个模型（2 对话 + 1 Embedding）
            target_prv = client.post(
                "/api/v1/llm/providers",
                headers=headers,
                json={
                    "name": f"GPUStack Batch {suffix}",
                    "provider_type": "openai_compatible",
                    "base_url": "http://127.0.0.1:19802/v1",
                    "api_key": "gpustack_batch_secret",
                },
            ).json()["data"]
            created_providers.append(target_prv["provider_uid"])

            imp = client.post(
                f"/api/v1/llm/providers/{target_prv['provider_uid']}/batch-import-models",
                headers=headers,
                json={
                    "models": [
                        {"model_code": f"bge-m3-{suffix}", "display_name": "BGE M3 向量"},
                        {
                            "model_code": f"qwen3-32b-{suffix}",
                            "display_name": "Qwen3 32B",
                            "supports_reasoning": True,
                            "supports_tools": True,
                            "supports_vision": False,
                        },
                        {
                            "model_code": f"deepseek-r1-{suffix}",
                            "display_name": "DeepSeek R1",
                            "supports_reasoning": True,
                            "supports_tools": True,
                            "supports_vision": True,
                        },
                    ],
                    "set_default_chat_model": True,
                    "default_model_code": f"deepseek-r1-{suffix}",
                    "apply_to_agents_scope": "demo_only",
                },
            )
            assert imp.status_code == 201, imp.text
            data = imp.json()["data"]
            assert data["created_count"] == 3
            assert data["skipped_count"] == 0
            created_by_code = {m["model_code"]: m for m in data["created_models"]}
            for m in data["created_models"]:
                created_models.append(m["model_uid"])

            # 校验能力与默认模型
            emb_row = created_by_code[f"bge-m3-{suffix}"]
            assert emb_row["capabilities_json"] == ["embedding"]
            assert emb_row["is_default"] is False
            r1_row = created_by_code[f"deepseek-r1-{suffix}"]
            assert r1_row["is_default"] is True
            assert r1_row["supports_vision"] is True
            assert data["default_model_uid"] == r1_row["model_uid"]
            assert data["applied_agents_count"] >= 1

            # 演示 Agent 已被替换为 DeepSeek R1，自定义模型 Agent 保持原样
            demo_after = client.get(f"/api/v1/agents/{demo_agent['agent_uid']}", headers=headers).json()["data"]
            custom_after = client.get(f"/api/v1/agents/{custom_agent['agent_uid']}", headers=headers).json()["data"]
            assert demo_after["model_uid"] == r1_row["model_uid"]
            assert custom_after["model_uid"] == custom_mdl["model_uid"]

            # 重复批量导入同批模型 + 1 个新模型：已存在幂等跳过，不报错
            imp2 = client.post(
                f"/api/v1/llm/providers/{target_prv['provider_uid']}/batch-import-models",
                headers=headers,
                json={
                    "models": [
                        {"model_code": f"deepseek-r1-{suffix}"},
                        {"model_code": f"qwen2.5-vl-72b-{suffix}"},
                    ],
                    "set_default_chat_model": False,
                    "apply_to_agents_scope": "none",
                },
            )
            assert imp2.status_code == 201, imp2.text
            data2 = imp2.json()["data"]
            assert data2["created_count"] == 1
            assert data2["skipped_count"] == 1
            assert data2["skipped_codes"] == [f"deepseek-r1-{suffix}"]
            vl_row = data2["created_models"][0]
            created_models.append(vl_row["model_uid"])
            assert vl_row["supports_vision"] is True
        finally:
            for a_uid, orig_m_uid in orig_agent_models.items():
                client.put(f"/api/v1/agents/{a_uid}", headers=headers, json={"model_uid": orig_m_uid})
            if orig_default_model_uid:
                client.put(f"/api/v1/llm/models/{orig_default_model_uid}", headers=headers, json={"is_default": True})
            for a_uid in created_agents:
                client.delete(f"/api/v1/agents/{a_uid}", headers=headers)
            for m_uid in created_models:
                client.delete(f"/api/v1/llm/models/{m_uid}", headers=headers)
            for p_uid in created_providers:
                client.delete(f"/api/v1/llm/providers/{p_uid}", headers=headers)


def test_batch_import_multiuser_rbac_and_default_isolation():
    """验证普通成员禁止向管理员共享供应商批量导入，且自身设为默认不影响管理员全局默认模型。"""
    suffix = shortuuid.uuid()[:6].lower()
    member_username = f"batch_member_{suffix}"
    member_id: int | None = None
    admin_providers: list[str] = []
    admin_models: list[str] = []
    member_providers: list[str] = []
    member_models: list[str] = []
    member_agents: list[str] = []

    with TestClient(create_app()) as client:
        admin_headers = _login(client)
        all_models_before = client.get("/api/v1/llm/models?page=1&page_size=100", headers=admin_headers).json()["data"]["items"]
        orig_default_model_uid = next((m["model_uid"] for m in all_models_before if m["is_default"]), None)

        try:
            # 管理员建一个共享供应商 + 全局默认模型
            adm_prv = client.post(
                "/api/v1/llm/providers",
                headers=admin_headers,
                json={
                    "name": f"Admin Shared {suffix}",
                    "provider_type": "openai_compatible",
                    "base_url": "http://127.0.0.1:19803/v1",
                    "api_key": "sk-admin-shared",
                    "is_shared": True,
                },
            ).json()["data"]
            admin_providers.append(adm_prv["provider_uid"])
            adm_mdl = client.post(
                "/api/v1/llm/models",
                headers=admin_headers,
                json={
                    "provider_uid": adm_prv["provider_uid"],
                    "model_code": f"adm-default-{suffix}",
                    "display_name": "管理员默认模型",
                    "is_default": True,
                },
            ).json()["data"]
            admin_models.append(adm_mdl["model_uid"])

            # 创建普通成员并登录
            u_resp = client.post(
                "/api/v1/users",
                headers=admin_headers,
                json={
                    "username": member_username,
                    "password": "MemberPass123!",
                    "nickname": "普通成员",
                    "is_admin": False,
                },
            )
            assert u_resp.status_code in (200, 201), u_resp.text
            member_id = u_resp.json()["data"]["id"]
            member_headers = _login(client, member_username, "MemberPass123!")

            # 越权：普通成员不能往管理员共享供应商批量导入模型
            forbidden = client.post(
                f"/api/v1/llm/providers/{adm_prv['provider_uid']}/batch-import-models",
                headers=member_headers,
                json={"models": [{"model_code": "hack-model"}]},
            )
            assert forbidden.status_code == 403

            # 普通成员给自己的私有供应商批量导入模型，并设默认 + apply_to_agents_scope="all"
            mem_prv = client.post(
                "/api/v1/llm/providers",
                headers=member_headers,
                json={
                    "name": f"Member Own {suffix}",
                    "provider_type": "openai_compatible",
                    "base_url": "http://127.0.0.1:19804/v1",
                    "api_key": "sk-member-own",
                },
            ).json()["data"]
            member_providers.append(mem_prv["provider_uid"])

            mem_agent = client.post(
                "/api/v1/agents",
                headers=member_headers,
                json={
                    "code": f"mem_ag_{suffix}",
                    "name": f"成员私有助手_{suffix}",
                    "model_uid": "mdl_demo_multi_agent",
                },
            ).json()["data"]
            member_agents.append(mem_agent["agent_uid"])

            mem_imp = client.post(
                f"/api/v1/llm/providers/{mem_prv['provider_uid']}/batch-import-models",
                headers=member_headers,
                json={
                    "models": [{"model_code": f"mem-chat-{suffix}", "display_name": "成员私有模型"}],
                    "set_default_chat_model": True,
                    "apply_to_agents_scope": "all",
                },
            )
            assert mem_imp.status_code == 201, mem_imp.text
            mem_data = mem_imp.json()["data"]
            mem_mdl_uid = mem_data["created_models"][0]["model_uid"]
            member_models.append(mem_mdl_uid)
            assert mem_data["applied_agents_count"] == 1

            # 成员自己的 Agent 已更新，但管理员的全局默认模型仍保持 is_default=True
            mem_agent_after = client.get(f"/api/v1/agents/{mem_agent['agent_uid']}", headers=member_headers).json()["data"]
            assert mem_agent_after["model_uid"] == mem_mdl_uid
            adm_models_after = client.get("/api/v1/llm/models?page=1&page_size=100", headers=admin_headers).json()["data"]["items"]
            adm_mdl_after = next(m for m in adm_models_after if m["model_uid"] == adm_mdl["model_uid"])
            assert adm_mdl_after["is_default"] is True
        finally:
            if orig_default_model_uid:
                client.put(f"/api/v1/llm/models/{orig_default_model_uid}", headers=admin_headers, json={"is_default": True})
            for a_uid in member_agents:
                client.delete(f"/api/v1/agents/{a_uid}", headers=admin_headers)
            for m_uid in member_models + admin_models:
                client.delete(f"/api/v1/llm/models/{m_uid}", headers=admin_headers)
            for p_uid in member_providers + admin_providers:
                client.delete(f"/api/v1/llm/providers/{p_uid}", headers=admin_headers)
            if member_id is not None:
                client.delete(f"/api/v1/users/{member_id}", headers=admin_headers)
