# @Time    : 2026-12-14 20:22:00
# @Author  : yangyuexiong
# @File    : test_model_fallback.py

"""主备模型自动降级（fallback_model_uid）端到端测试：覆盖超时、429/503、凭据缺失、正文已吐字不降级、双失败与多用户 RBAC 隔离。"""

import asyncio
from collections.abc import AsyncIterator
import json
import os

from fastapi.testclient import TestClient
from pydantic_ai import ModelMessage
from pydantic_ai.exceptions import ModelHTTPError, ModelTimeoutError
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
import shortuuid
from sqlalchemy import select

from app.core.enums import RunState
from app.db.session import AsyncSessionLocal
from app.main import create_app
from app.models.runs.agent_run import AgentRun
from app.models.sessions.session_message import SessionMessage
from app.runtime.engine import pydantic_runner
from app.services.runs import run_service

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")


def _login_headers(client: TestClient, username: str = "admin", password: str = "admin123") -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    token = resp.json()["data"]["token"]
    return {"Authorization": f"Bearer {token}"}


def _parse_sse_events(body_text: str) -> list[dict]:
    events: list[dict] = []
    for line in body_text.splitlines():
        if line.startswith("data: "):
            try:
                events.append(json.loads(line[6:]))
            except json.JSONDecodeError:
                pass
    return events


def _patch_primary_and_fallback_models(
    monkeypatch,
    *,
    primary_model,
    fallback_model,
    primary_has_key: bool = True,
    fallback_has_key: bool = True,
):
    real_build_snapshot = run_service.build_agent_config_snapshot
    invoked_models: list[str] = []

    async def fake_snapshot(*args, **kwargs):
        snap = await real_build_snapshot(*args, **kwargs)
        snap["model"] = {
            **snap["model"],
            "model_uid": "mdl_primary_fb_test",
            "provider_uid": "prv_primary_fb_test",
            "provider_code": "primary_prov",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19991/v1",
            "model_code": "primary-gpt",
            "display_name": "主模型 Primary",
            "supports_vision": False,
            "supports_reasoning": True,
            "fallback_model_uid": "mdl_backup_fb_test",
        }
        snap["fallback_model"] = {
            "model_uid": "mdl_backup_fb_test",
            "provider_uid": "prv_backup_fb_test",
            "provider_code": "backup_prov",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19992/v1",
            "model_code": "backup-deepseek",
            "display_name": "备用模型 Backup",
            "supports_vision": False,
            "supports_reasoning": True,
            "supports_tools": True,
            "max_output_tokens": 4096,
            "effective_params": {},
        }
        snap["runtime_settings"] = {
            **(snap.get("runtime_settings") or {}),
            "enable_subagent_delegation": False,
            "max_subagent_depth": 1,
        }
        return snap

    async def fake_creds(provider_uid: str):
        if provider_uid == "prv_primary_fb_test":
            return ("sk-primary" if primary_has_key else ""), None, "openai"
        if provider_uid == "prv_backup_fb_test":
            return ("sk-backup" if fallback_has_key else ""), None, "openai"
        return "sk-other", None, "openai"

    async def fake_cfg(provider_uid: str):
        return {
            "provider_code": "primary_prov" if provider_uid == "prv_primary_fb_test" else "backup_prov",
            "provider_type": "openai",
            "base_url": None,
            "api_key": "sk-test",
            "timeout_seconds": 30,
            "max_retries": 1,
            "extra_headers": {},
        }

    def fake_build_model(**kwargs):
        code = kwargs["model_code"]
        invoked_models.append(code)
        if code == "primary-gpt":
            return primary_model
        return fallback_model

    async def noop_close(_model):
        return None

    monkeypatch.setattr(run_service, "build_agent_config_snapshot", fake_snapshot)
    monkeypatch.setattr(pydantic_runner, "resolve_provider_credentials", fake_creds)
    monkeypatch.setattr(pydantic_runner, "resolve_provider_runtime_config", fake_cfg)
    monkeypatch.setattr(pydantic_runner, "build_pydantic_ai_model", fake_build_model)
    monkeypatch.setattr(pydantic_runner, "close_pydantic_ai_model", noop_close)
    return invoked_models


def test_primary_timeout_triggers_automatic_fallback_and_persists_telemetry(monkeypatch):
    """验证主模型超时时仅尝试 1 次即自动切换备用模型，推送切换事件并落库降级指标。"""
    async def primary_stream(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        if False:
            yield ""
        raise ModelTimeoutError(model_name="primary-gpt", message="Upstream request timed out")

    async def backup_stream(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        yield "备用模型已接管并顺利完成回复。"

    invoked = _patch_primary_and_fallback_models(
        monkeypatch,
        primary_model=FunctionModel(stream_function=primary_stream),
        fallback_model=FunctionModel(stream_function=backup_stream),
    )

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "主备超时降级测试"}).json()["data"]["session_uid"]

        resp = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={"threadId": sess_uid, "messages": [{"role": "user", "content": "请总结高可用架构要点"}]},
        )
        assert resp.status_code == 200, resp.text
        run_uid = resp.headers["X-Run-Uid"]
        events = _parse_sse_events(resp.text)

        assert invoked == ["primary-gpt", "backup-deepseek"]
        assert any(ev.get("type") == "STEP_STARTED" and ev.get("stepName") == "switching_fallback_model" for ev in events)
        assert any(ev.get("type") == "RUN_FINISHED" and (ev.get("result") or {}).get("outcome") == "completed" for ev in events)

        tree_resp = client.get(f"/api/v1/runs/{run_uid}/tree", headers=headers)
        assert tree_resp.status_code == 200, tree_resp.text
        root_run_info = tree_resp.json()["data"]["runs"][0]
        assert root_run_info["fallback_used"] is True
        assert root_run_info["model_code"] == "backup-deepseek"
        assert root_run_info["model_display_name"] == "备用模型 Backup"
        assert root_run_info["fallback_from_display_name"] == "主模型 Primary"
        assert "超时" in (root_run_info["fallback_reason"] or "")

        async def _verify_db():
            async with AsyncSessionLocal() as db:
                run_row = (await db.execute(select(AgentRun).where(AgentRun.run_uid == run_uid))).scalars().first()
                assert run_row is not None and run_row.state == RunState.COMPLETED
                assert (run_row.usage_json or {}).get("fallback_used") is True
                assert (run_row.usage_json or {}).get("model_code") == "backup-deepseek"
                assert (run_row.usage_json or {}).get("fallback_from_model_code") == "primary-gpt"

                asst = (
                    await db.execute(
                        select(SessionMessage).where(SessionMessage.run_uid == run_uid, SessionMessage.role == "assistant")
                    )
                ).scalars().first()
                assert asst is not None
                assert "备用模型已接管" in (asst.content_text or "")
                assert (asst.token_usage_json or {}).get("fallback_used") is True

        asyncio.run(_verify_db())


def test_primary_429_rate_limit_fallback_preserves_completed_tool_progress(monkeypatch):
    """验证主模型完成一次工具调用后触发 HTTP 429 限流，降级至备用模型时保留工具进度不重复执行。"""
    primary_calls = {"n": 0}
    backup_prompts: list[str] = []

    async def primary_stream(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        primary_calls["n"] += 1
        if primary_calls["n"] == 1:
            yield {
                0: DeltaToolCall(
                    name="create_plan",
                    json_args=json.dumps({"steps": ["核验数据", "输出结论"]}, ensure_ascii=False),
                    tool_call_id="tc_plan_fb_1",
                )
            }
            return
        raise ModelHTTPError(status_code=429, model_name="primary-gpt", body={"error": "rate_limit_exceeded"})

    async def backup_stream(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        for msg in messages:
            for part in getattr(msg, "parts", []):
                backup_prompts.append(str(getattr(part, "content", "")))
        yield "已基于主模型阶段完成的计划继续生成最终方案。"

    invoked = _patch_primary_and_fallback_models(
        monkeypatch,
        primary_model=FunctionModel(stream_function=primary_stream),
        fallback_model=FunctionModel(stream_function=backup_stream),
    )

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "429 限流降级测试"}).json()["data"]["session_uid"]

        resp = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={"threadId": sess_uid, "messages": [{"role": "user", "content": "规划发布清单"}]},
        )
        assert resp.status_code == 200, resp.text
        run_uid = resp.headers["X-Run-Uid"]
        assert invoked == ["primary-gpt", "backup-deepseek"]
        assert any("create_plan" in p for p in backup_prompts)

        tree = client.get(f"/api/v1/runs/{run_uid}/tree", headers=headers).json()["data"]
        assert tree["runs"][0]["state"] == RunState.COMPLETED
        assert tree["runs"][0]["fallback_used"] is True
        assert "429" in (tree["runs"][0]["fallback_reason"] or "")


def test_primary_missing_api_key_falls_back_to_configured_backup(monkeypatch):
    """验证主模型供应商缺少 API Key 时自动降级至已配置凭据的备用模型。"""
    async def primary_stream(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        yield "不应执行主模型"

    async def backup_stream(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        yield "主模型未配 Key，已由备用模型成功作答。"

    invoked = _patch_primary_and_fallback_models(
        monkeypatch,
        primary_model=FunctionModel(stream_function=primary_stream),
        fallback_model=FunctionModel(stream_function=backup_stream),
        primary_has_key=False,
        fallback_has_key=True,
    )

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "缺 Key 降级测试"}).json()["data"]["session_uid"]

        resp = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={"threadId": sess_uid, "messages": [{"role": "user", "content": "你好"}]},
        )
        assert resp.status_code == 200, resp.text
        run_uid = resp.headers["X-Run-Uid"]
        assert invoked == ["backup-deepseek"]

        tree = client.get(f"/api/v1/runs/{run_uid}/tree", headers=headers).json()["data"]
        assert tree["runs"][0]["state"] == RunState.COMPLETED
        assert tree["runs"][0]["fallback_used"] is True
        assert "API Key" in (tree["runs"][0]["fallback_reason"] or "")


def test_no_fallback_after_partial_text_and_clean_failure_when_both_fail(monkeypatch):
    """验证正文已流式吐字后异常不中途换模，且主备双故障时 Run 干净落盘为失败。"""
    async def partial_then_fail(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        yield "主模型已经输出了前半句正文……"
        raise ModelHTTPError(status_code=503, model_name="primary-gpt", body={"error": "service_unavailable"})

    async def backup_stream(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        yield "不应切到备用模型"

    invoked_partial = _patch_primary_and_fallback_models(
        monkeypatch,
        primary_model=FunctionModel(stream_function=partial_then_fail),
        fallback_model=FunctionModel(stream_function=backup_stream),
    )

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "吐字后不降级测试"}).json()["data"]["session_uid"]
        r1 = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={"threadId": sess_uid, "messages": [{"role": "user", "content": "测试吐字中断"}]},
        )
        assert r1.status_code == 200
        run_uid1 = r1.headers["X-Run-Uid"]
        assert invoked_partial == ["primary-gpt"]
        tree1 = client.get(f"/api/v1/runs/{run_uid1}/tree", headers=headers).json()["data"]
        assert tree1["runs"][0]["state"] == RunState.FAILED

    async def fail_503(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        if False:
            yield ""
        raise ModelHTTPError(status_code=503, model_name="both", body={"error": "overloaded"})

    invoked_both = _patch_primary_and_fallback_models(
        monkeypatch,
        primary_model=FunctionModel(stream_function=fail_503),
        fallback_model=FunctionModel(stream_function=fail_503),
    )

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid2 = client.post("/api/v1/sessions", headers=headers, json={"title": "双模型故障测试"}).json()["data"]["session_uid"]
        r2 = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={"threadId": sess_uid2, "messages": [{"role": "user", "content": "测试主备均失败"}]},
        )
        assert r2.status_code == 200
        run_uid2 = r2.headers["X-Run-Uid"]
        assert invoked_both == ["primary-gpt", "backup-deepseek"]
        tree2 = client.get(f"/api/v1/runs/{run_uid2}/tree", headers=headers).json()["data"]
        assert tree2["runs"][0]["state"] == RunState.FAILED


def test_agent_fallback_snapshot_normalization_and_rbac_isolation():
    """验证创建/更新自动规整相同主备模型，且快照按 RBAC 隔离未共享的私有备用模型。"""
    suffix = shortuuid.uuid()[:6].lower()
    other_username = f"fb_user_{suffix}"

    with TestClient(create_app()) as client:
        admin_headers = _login_headers(client)
        create_u = client.post(
            "/api/v1/users",
            headers=admin_headers,
            json={"username": other_username, "password": "UserPass123!", "nickname": "降级隔离测试"},
        )
        assert create_u.status_code == 201, create_u.text
        other_headers = _login_headers(client, username=other_username, password="UserPass123!")

        # 管理员创建共享主供应商 + 私有（未共享）备用供应商
        p_shared = client.post(
            "/api/v1/llm/providers",
            headers=admin_headers,
            json={
                "code": f"fb_shared_{suffix}",
                "name": "共享主供应商",
                "provider_type": "openai_compatible",
                "base_url": "http://127.0.0.1:19993/v1",
                "api_key": "sk-shared-test",
                "is_shared": True,
            },
        )
        assert p_shared.status_code == 201, p_shared.text
        p_shared_uid = p_shared.json()["data"]["provider_uid"]

        p_private = client.post(
            "/api/v1/llm/providers",
            headers=admin_headers,
            json={
                "code": f"fb_priv_{suffix}",
                "name": "管理员私有备用供应商",
                "provider_type": "openai_compatible",
                "base_url": "http://127.0.0.1:19994/v1",
                "api_key": "sk-priv-test",
                "is_shared": False,
            },
        )
        assert p_private.status_code == 201, p_private.text
        p_private_uid = p_private.json()["data"]["provider_uid"]

        m_primary = client.post(
            "/api/v1/llm/models",
            headers=admin_headers,
            json={"provider_uid": p_shared_uid, "model_code": f"m-pri-{suffix}", "display_name": "共享主模型"},
        ).json()["data"]["model_uid"]
        m_private_fb = client.post(
            "/api/v1/llm/models",
            headers=admin_headers,
            json={"provider_uid": p_private_uid, "model_code": f"m-fb-{suffix}", "display_name": "私有备用模型"},
        ).json()["data"]["model_uid"]

        # 创建 Agent 时若主备相同应自动规整为 None
        ag_same = client.post(
            "/api/v1/agents",
            headers=admin_headers,
            json={
                "code": f"ag_fb_same_{suffix}",
                "name": "同模测试 Agent",
                "model_uid": m_primary,
                "fallback_model_uid": m_primary,
            },
        )
        assert ag_same.status_code == 201, ag_same.text
        ag_data = ag_same.json()["data"]
        assert ag_data["fallback_model_uid"] is None

        # 更新为合法备用模型
        ag_upd = client.put(
            f"/api/v1/agents/{ag_data['agent_uid']}",
            headers=admin_headers,
            json={
                "config_version": ag_data["config_version"],
                "fallback_model_uid": m_private_fb,
            },
        )
        assert ag_upd.status_code == 200, ag_upd.text
        assert ag_upd.json()["data"]["fallback_model_uid"] == m_private_fb

        # 普通用户查询快照时，无权访问管理员未共享的私有备用模型 -> fallback_model 为 None
        # 管理员查询快照时 -> fallback_model 完整装配
        other_me = client.get("/api/v1/auth/me", headers=other_headers).json()["data"]
        admin_me = client.get("/api/v1/auth/me", headers=admin_headers).json()["data"]

        async def _verify_snapshots():
            from app.models.admin import Admin
            from app.services.agents.agent_service import build_agent_config_snapshot

            async with AsyncSessionLocal() as db:
                admin_actor = (await db.execute(select(Admin).where(Admin.id == admin_me["id"]))).scalars().first()
                other_actor = (await db.execute(select(Admin).where(Admin.id == other_me["id"]))).scalars().first()

                snap_admin = await build_agent_config_snapshot(db, ag_data["agent_uid"], actor=admin_actor)
                assert snap_admin["fallback_model"] is not None
                assert snap_admin["fallback_model"]["model_uid"] == m_private_fb

                snap_other = await build_agent_config_snapshot(db, ag_data["agent_uid"], actor=other_actor)
                assert snap_other["fallback_model"] is None

        asyncio.run(_verify_snapshots())
