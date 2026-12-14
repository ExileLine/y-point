# @Time    : 2026-12-14 11:40:00
# @Author  : yangyuexiong
# @File    : test_rbac_and_hardening.py

"""Batch 4 多租户 RBAC/IDOR 隔离、URL 切换防凭据窃取、软删编码复用、bcrypt >72B、登录限流与日志脱敏回归测试。"""

import asyncio
from io import BytesIO
import zipfile

from fastapi.testclient import TestClient
import shortuuid
from sqlalchemy import delete, select

from app.core.config import get_config
from app.core.middleware import _mask_fields
from app.core.password import hash_password, verify_password
from app.db.session import AsyncSessionLocal
from app.main import create_app
from app.models.admin import Admin
from app.models.tools.sandbox_audit import SandboxAudit
from app.services.auth.auth_service import reset_login_rate_limit_for_tests


def _login(client: TestClient, username: str, password: str) -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['data']['token']}"}


def _make_skill_zip(code: str, name: str) -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            f"{code}/SKILL.md",
            f"---\nname: {name}\ncode: {code}\ndescription: test skill\nversion: 1.0.0\n---\n\n# Body\n",
        )
    return buf.getvalue()


def test_multitenant_rbac_isolation_across_six_domains():
    """验证非管理员用户（alice）无法越权篡改/删除管理员创建的 6 类资源，且沙箱审计按归属隔离。"""
    suffix = shortuuid.uuid()[:6].lower()
    alice_username = f"alice_{suffix}"
    alice_password = "AlicePass123!"
    alice_id: int | None = None

    with TestClient(create_app()) as client:
        admin_headers = _login(client, "admin", "admin123")

        async def _create_alice() -> int:
            async with AsyncSessionLocal() as db:
                user = Admin(username=alice_username, password="", nickname="Alice")
                await user.set_password(alice_password)
                db.add(user)
                await db.commit()
                await db.refresh(user)
                return user.id

        alice_id = asyncio.run(_create_alice())
        alice_headers = _login(client, alice_username, alice_password)

        created_agent_uid = None
        created_provider_uid = None
        created_model_uid = None
        created_tool_uid = None
        created_mcp_uid = None
        created_skill_uid = None
        created_kb_uid = None
        admin_audit_uid = f"aud_rbac_{suffix}"

        try:
            # 1. Agent
            ag_resp = client.post(
                "/api/v1/agents",
                headers=admin_headers,
                json={
                    "code": f"rbac_ag_{suffix}",
                    "name": "管理员私有 Agent",
                    "visibility": "private",
                    "model_uid": "mdl_demo_multi_agent",
                    "system_prompt": "secret prompt",
                },
            )
            assert ag_resp.status_code == 201, ag_resp.text
            created_agent_uid = ag_resp.json()["data"]["agent_uid"]

            assert client.get(f"/api/v1/agents/{created_agent_uid}", headers=alice_headers).status_code == 403
            assert (
                client.put(
                    f"/api/v1/agents/{created_agent_uid}",
                    headers=alice_headers,
                    json={"config_version": 1, "name": "劫持名称"},
                ).status_code
                == 403
            )
            assert client.put(f"/api/v1/agents/{created_agent_uid}/tools", headers=alice_headers, json=[]).status_code == 403
            assert client.delete(f"/api/v1/agents/{created_agent_uid}", headers=alice_headers).status_code == 403

            # 2. Provider & Model
            prv_resp = client.post(
                "/api/v1/llm/providers",
                headers=admin_headers,
                json={
                    "code": f"rbac_prv_{suffix}",
                    "name": "管理员供应商",
                    "provider_type": "openai_compatible",
                    "base_url": "https://api.example.invalid/v1",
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
                    "model_code": f"gpt-rbac-{suffix}",
                    "display_name": "RBAC Model",
                },
            )
            assert mdl_resp.status_code == 201, mdl_resp.text
            created_model_uid = mdl_resp.json()["data"]["model_uid"]

            assert (
                client.put(
                    f"/api/v1/llm/providers/{created_provider_uid}",
                    headers=alice_headers,
                    json={"name": "篡改供应商"},
                ).status_code
                == 403
            )
            assert client.post(f"/api/v1/llm/providers/{created_provider_uid}/test", headers=alice_headers).status_code == 403
            assert client.get(f"/api/v1/llm/providers/{created_provider_uid}/discover-models", headers=alice_headers).status_code == 403
            assert client.delete(f"/api/v1/llm/providers/{created_provider_uid}", headers=alice_headers).status_code == 403
            assert (
                client.post(
                    "/api/v1/llm/models",
                    headers=alice_headers,
                    json={"provider_uid": created_provider_uid, "model_code": "evil-model", "display_name": "Evil"},
                ).status_code
                == 403
            )
            assert client.delete(f"/api/v1/llm/models/{created_model_uid}", headers=alice_headers).status_code == 403

            # 3. Custom Tool & MCP Server
            tol_resp = client.post(
                "/api/v1/tools",
                headers=admin_headers,
                json={
                    "code": f"rbac_tol_{suffix}",
                    "name": "管理员工具",
                    "description": "admin tool",
                    "execution_type": "http_webhook",
                    "execution_config_json": {"url": "https://api.example.invalid/hook", "method": "POST"},
                },
            )
            assert tol_resp.status_code == 201, tol_resp.text
            created_tool_uid = tol_resp.json()["data"]["tool_uid"]

            mcp_resp = client.post(
                "/api/v1/mcp-servers",
                headers=admin_headers,
                json={
                    "code": f"rbac_mcp_{suffix}",
                    "name": "管理员 MCP",
                    "transport_type": "streamable_http",
                    "endpoint_url": "https://mcp.example.invalid/mcp",
                    "auth_type": "bearer_token",
                    "auth_config_raw": "secret-mcp-token",
                },
            )
            assert mcp_resp.status_code == 201, mcp_resp.text
            created_mcp_uid = mcp_resp.json()["data"]["mcp_uid"]

            assert client.put(f"/api/v1/tools/{created_tool_uid}", headers=alice_headers, json={"name": "hack"}).status_code == 403
            assert client.delete(f"/api/v1/tools/{created_tool_uid}", headers=alice_headers).status_code == 403
            assert client.put(f"/api/v1/mcp-servers/{created_mcp_uid}", headers=alice_headers, json={"name": "hack"}).status_code == 403
            assert client.delete(f"/api/v1/mcp-servers/{created_mcp_uid}", headers=alice_headers).status_code == 403

            # 4. Skill & zip overwrite protection
            sk_code = f"rbac-skill-{suffix}"
            sk_resp = client.post(
                "/api/v1/skills",
                headers=admin_headers,
                json={"code": sk_code, "name": "管理员技能", "description": "desc", "instructions_markdown": "# admin"},
            )
            assert sk_resp.status_code == 201, sk_resp.text
            created_skill_uid = sk_resp.json()["data"]["skill_uid"]

            assert client.put(f"/api/v1/skills/{created_skill_uid}", headers=alice_headers, json={"name": "hack"}).status_code == 403
            assert client.delete(f"/api/v1/skills/{created_skill_uid}", headers=alice_headers).status_code == 403
            zip_bytes = _make_skill_zip(sk_code, "覆盖劫持技能")
            overwrite_resp = client.post(
                "/api/v1/skills/import",
                headers=alice_headers,
                files={"file": (f"{sk_code}.zip", zip_bytes, "application/zip")},
                data={"on_conflict": "overwrite"},
            )
            assert overwrite_resp.status_code == 403

            # 5. Knowledge Base
            kb_resp = client.post(
                "/api/v1/knowledge-bases",
                headers=admin_headers,
                json={"code": f"rbac_kb_{suffix}", "name": "管理员知识库", "description": "private kb"},
            )
            assert kb_resp.status_code == 201, kb_resp.text
            created_kb_uid = kb_resp.json()["data"]["kb_uid"]

            assert client.put(f"/api/v1/knowledge-bases/{created_kb_uid}", headers=alice_headers, json={"name": "hack"}).status_code == 403
            assert client.delete(f"/api/v1/knowledge-bases/{created_kb_uid}", headers=alice_headers).status_code == 403
            assert (
                client.post(
                    f"/api/v1/knowledge-bases/{created_kb_uid}/documents",
                    headers=alice_headers,
                    files={"file": ("doc.txt", b"hello world", "text/plain")},
                ).status_code
                == 403
            )
            assert client.post(f"/api/v1/knowledge-bases/{created_kb_uid}/reindex", headers=alice_headers).status_code == 403

            # 6. Sandbox warmup & audit scoping
            assert client.post("/api/v1/tools/sandbox/warmup", headers=alice_headers, json={"image": "python:3.12-slim"}).status_code == 403

            async def _seed_admin_audit():
                async with AsyncSessionLocal() as db:
                    admin_row = (await db.execute(select(Admin).where(Admin.username == "admin"))).scalars().first()
                    assert admin_row is not None
                    db.add(
                        SandboxAudit(
                            audit_uid=admin_audit_uid,
                            owner_id=admin_row.id,
                            source_type="custom_tool",
                            target_name=f"admin_secret_tool_{suffix}",
                            sandbox_mode="subprocess",
                            state="ok",
                            duration_ms=12,
                        )
                    )
                    await db.commit()

            asyncio.run(_seed_admin_audit())
            alice_audits = client.get(f"/api/v1/tools/sandbox/audits?q={suffix}", headers=alice_headers).json()["data"]["items"]
            assert all(a["audit_uid"] != admin_audit_uid for a in alice_audits)
            admin_audits = client.get(f"/api/v1/tools/sandbox/audits?q={suffix}", headers=admin_headers).json()["data"]["items"]
            assert any(a["audit_uid"] == admin_audit_uid for a in admin_audits)
        finally:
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

            async def _cleanup():
                async with AsyncSessionLocal() as db:
                    await db.execute(delete(SandboxAudit).where(SandboxAudit.audit_uid == admin_audit_uid))
                    if alice_id is not None:
                        await db.execute(delete(Admin).where(Admin.id == alice_id))
                    await db.commit()

            asyncio.run(_cleanup())


def test_credential_swap_blocked_on_provider_and_mcp_url_change():
    """验证变更已有凭据的 ModelProvider.base_url 或 McpServer.endpoint_url 时，未重填凭据一律返回 400。"""
    suffix = shortuuid.uuid()[:6].lower()
    with TestClient(create_app()) as client:
        headers = _login(client, "admin", "admin123")

        prv_uid = None
        mcp_uid = None
        try:
            prv = client.post(
                "/api/v1/llm/providers",
                headers=headers,
                json={
                    "code": f"swap_prv_{suffix}",
                    "name": "防窃取供应商",
                    "provider_type": "openai_compatible",
                    "base_url": "https://legit.example.invalid/v1",
                    "api_key": "sk-original-secret-1234",
                },
            ).json()["data"]
            prv_uid = prv["provider_uid"]

            # 尝试仅改 base_url 窃取既有 api_key -> 400
            bad_prv = client.put(
                f"/api/v1/llm/providers/{prv_uid}",
                headers=headers,
                json={"base_url": "https://attacker.example.invalid/v1"},
            )
            assert bad_prv.status_code == 400

            # 同时提供新 api_key -> 200
            ok_prv = client.put(
                f"/api/v1/llm/providers/{prv_uid}",
                headers=headers,
                json={"base_url": "https://new-legit.example.invalid/v1", "api_key": "sk-new-secret-5678"},
            )
            assert ok_prv.status_code == 200

            mcp = client.post(
                "/api/v1/mcp-servers",
                headers=headers,
                json={
                    "code": f"swap_mcp_{suffix}",
                    "name": "防窃取 MCP",
                    "transport_type": "streamable_http",
                    "endpoint_url": "https://mcp-legit.example.invalid/mcp",
                    "auth_type": "bearer_token",
                    "auth_config_raw": "mcp-original-token",
                },
            ).json()["data"]
            mcp_uid = mcp["mcp_uid"]

            # 尝试仅改 endpoint_url 窃取既有 auth_config -> 400
            bad_mcp = client.put(
                f"/api/v1/mcp-servers/{mcp_uid}",
                headers=headers,
                json={"endpoint_url": "https://mcp-evil.example.invalid/mcp"},
            )
            assert bad_mcp.status_code == 400

            # 同时提供新 auth_config_raw -> 200
            ok_mcp = client.put(
                f"/api/v1/mcp-servers/{mcp_uid}",
                headers=headers,
                json={"endpoint_url": "https://mcp-new.example.invalid/mcp", "auth_config_raw": "mcp-new-token"},
            )
            assert ok_mcp.status_code == 200
        finally:
            if prv_uid:
                client.delete(f"/api/v1/llm/providers/{prv_uid}", headers=headers)
            if mcp_uid:
                client.delete(f"/api/v1/mcp-servers/{mcp_uid}", headers=headers)


def test_soft_delete_releases_unique_code_for_recreation():
    """验证逻辑删除后立即以相同 code 重新创建 Agent / Provider / Model / Tool / MCP / Skill / KB 均成功。"""
    suffix = shortuuid.uuid()[:6].lower()
    with TestClient(create_app()) as client:
        headers = _login(client, "admin", "admin123")

        # 1. Agent
        ag_code = f"reuse_ag_{suffix}"
        ag1 = client.post(
            "/api/v1/agents",
            headers=headers,
            json={"code": ag_code, "name": "Agent 1", "model_uid": "mdl_demo_multi_agent"},
        )
        assert ag1.status_code == 201
        assert client.delete(f"/api/v1/agents/{ag1.json()['data']['agent_uid']}", headers=headers).status_code == 200
        ag2 = client.post(
            "/api/v1/agents",
            headers=headers,
            json={"code": ag_code, "name": "Agent 2", "model_uid": "mdl_demo_multi_agent"},
        )
        assert ag2.status_code == 201, ag2.text
        client.delete(f"/api/v1/agents/{ag2.json()['data']['agent_uid']}", headers=headers)

        # 2. Provider + Model
        prv_code = f"reuse_prv_{suffix}"
        p1 = client.post(
            "/api/v1/llm/providers",
            headers=headers,
            json={"code": prv_code, "name": "Prv 1", "provider_type": "openai_compatible"},
        )
        assert p1.status_code == 201
        assert client.delete(f"/api/v1/llm/providers/{p1.json()['data']['provider_uid']}", headers=headers).status_code == 200
        p2 = client.post(
            "/api/v1/llm/providers",
            headers=headers,
            json={"code": prv_code, "name": "Prv 2", "provider_type": "openai_compatible"},
        )
        assert p2.status_code == 201, p2.text
        p2_uid = p2.json()["data"]["provider_uid"]

        mdl_code = f"reuse-mdl-{suffix}"
        m1 = client.post(
            "/api/v1/llm/models",
            headers=headers,
            json={"provider_uid": p2_uid, "model_code": mdl_code, "display_name": "M1"},
        )
        assert m1.status_code == 201
        assert client.delete(f"/api/v1/llm/models/{m1.json()['data']['model_uid']}", headers=headers).status_code == 200
        m2 = client.post(
            "/api/v1/llm/models",
            headers=headers,
            json={"provider_uid": p2_uid, "model_code": mdl_code, "display_name": "M2"},
        )
        assert m2.status_code == 201, m2.text
        client.delete(f"/api/v1/llm/models/{m2.json()['data']['model_uid']}", headers=headers)
        client.delete(f"/api/v1/llm/providers/{p2_uid}", headers=headers)

        # 3. Tool
        tol_code = f"reuse_tol_{suffix}"
        t1 = client.post(
            "/api/v1/tools",
            headers=headers,
            json={
                "code": tol_code,
                "name": "T1",
                "execution_type": "http_webhook",
                "execution_config_json": {"url": "https://example.invalid/a", "method": "GET"},
            },
        )
        assert t1.status_code == 201
        assert client.delete(f"/api/v1/tools/{t1.json()['data']['tool_uid']}", headers=headers).status_code == 200
        t2 = client.post(
            "/api/v1/tools",
            headers=headers,
            json={
                "code": tol_code,
                "name": "T2",
                "execution_type": "http_webhook",
                "execution_config_json": {"url": "https://example.invalid/b", "method": "GET"},
            },
        )
        assert t2.status_code == 201, t2.text
        client.delete(f"/api/v1/tools/{t2.json()['data']['tool_uid']}", headers=headers)

        # 4. MCP
        mcp_code = f"reuse_mcp_{suffix}"
        mc1 = client.post(
            "/api/v1/mcp-servers",
            headers=headers,
            json={"code": mcp_code, "name": "Mcp1", "transport_type": "streamable_http", "endpoint_url": "https://example.invalid/1"},
        )
        assert mc1.status_code == 201
        assert client.delete(f"/api/v1/mcp-servers/{mc1.json()['data']['mcp_uid']}", headers=headers).status_code == 200
        mc2 = client.post(
            "/api/v1/mcp-servers",
            headers=headers,
            json={"code": mcp_code, "name": "Mcp2", "transport_type": "streamable_http", "endpoint_url": "https://example.invalid/2"},
        )
        assert mc2.status_code == 201, mc2.text
        client.delete(f"/api/v1/mcp-servers/{mc2.json()['data']['mcp_uid']}", headers=headers)

        # 5. Skill
        sk_code = f"reuse_sk_{suffix}"
        s1 = client.post("/api/v1/skills", headers=headers, json={"code": sk_code, "name": "S1", "instructions_markdown": "a"})
        assert s1.status_code == 201
        assert client.delete(f"/api/v1/skills/{s1.json()['data']['skill_uid']}", headers=headers).status_code == 200
        s2 = client.post("/api/v1/skills", headers=headers, json={"code": sk_code, "name": "S2", "instructions_markdown": "b"})
        assert s2.status_code == 201, s2.text
        client.delete(f"/api/v1/skills/{s2.json()['data']['skill_uid']}", headers=headers)

        # 6. Knowledge Base
        kb_code = f"reuse_kb_{suffix}"
        k1 = client.post("/api/v1/knowledge-bases", headers=headers, json={"code": kb_code, "name": "K1"})
        assert k1.status_code == 201
        assert client.delete(f"/api/v1/knowledge-bases/{k1.json()['data']['kb_uid']}", headers=headers).status_code == 200
        k2 = client.post("/api/v1/knowledge-bases", headers=headers, json={"code": kb_code, "name": "K2"})
        assert k2.status_code == 201, k2.text
        client.delete(f"/api/v1/knowledge-bases/{k2.json()['data']['kb_uid']}", headers=headers)


def test_bcrypt_over_72_bytes_and_login_rate_limit(monkeypatch):
    """验证超长 >72B 密码不会导致 bcrypt 500 崩溃，且连续失败登录触发 HTTP 429 限流。"""
    hashed = hash_password("normal_pass")
    assert verify_password("x" * 100, hashed) is False
    assert verify_password("中" * 30, hashed) is False  # 90 UTF-8 bytes

    conf = get_config()
    monkeypatch.setattr(conf, "LOGIN_RATE_LIMIT_MAX_ATTEMPTS", 3)
    monkeypatch.setattr(conf, "LOGIN_RATE_LIMIT_WINDOW_SECONDS", 60)
    reset_login_rate_limit_for_tests()

    with TestClient(create_app()) as client:
        # 100 字节密码返回 401（绝不 500）
        r1 = client.post("/api/v1/auth/login", json={"username": "admin", "password": "a" * 100})
        assert r1.status_code == 401
        r2 = client.post("/api/v1/auth/login", json={"username": "admin", "password": "wrong2"})
        assert r2.status_code == 401
        r3 = client.post("/api/v1/auth/login", json={"username": "admin", "password": "wrong3"})
        assert r3.status_code == 401
        # 第 4 次触发 429 限流
        r4 = client.post("/api/v1/auth/login", json={"username": "admin", "password": "admin123"})
        assert r4.status_code == 429

        # 清空限流后正确密码可登录且重置计数
        reset_login_rate_limit_for_tests()
        assert client.post("/api/v1/auth/login", json={"username": "admin", "password": "wrong_once"}).status_code == 401
        assert client.post("/api/v1/auth/login", json={"username": "admin", "password": "admin123"}).status_code == 200


def test_middleware_masks_auth_config_raw_and_preserves_token_counters():
    """验证请求日志脱敏屏蔽 auth_config_raw / api_key / extra_headers_json，同时保留 max_output_tokens 等计数指标。"""
    payload = {
        "auth_config_raw": "Bearer super-secret-mcp",
        "api_key": "sk-live-123456",
        "extra_headers_json": {"Authorization": "Bearer abc"},
        "max_output_tokens": 4096,
        "total_tokens": 1234,
        "name": "demo",
    }
    masked = _mask_fields(payload, set())
    assert masked["auth_config_raw"] == "***"
    assert masked["api_key"] == "***"
    assert masked["extra_headers_json"] == "***"
    assert masked["max_output_tokens"] == 4096
    assert masked["total_tokens"] == 1234
    assert masked["name"] == "demo"
