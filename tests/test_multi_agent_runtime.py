# @Time    : 2026-12-10 16:30:00
# @Author  : yangyuexiong
# @File    : test_multi_agent_runtime.py

import asyncio
import json

from fastapi.testclient import TestClient

from app.main import create_app


def _parse_sse_events(raw_text: str) -> list[tuple[int, dict]]:
    """解析标准 SSE 响应文本为 (event_id, payload_dict) 列表。"""
    items: list[tuple[int, dict]] = []
    cur_id = 0
    for block in raw_text.strip().split("\n\n"):
        if not block.strip() or block.startswith(":"):
            continue
        data_line = None
        for line in block.splitlines():
            if line.startswith("id:"):
                cur_id = int(line.split(":", 1)[1].strip())
            elif line.startswith("data:"):
                data_line = line.split(":", 1)[1].strip()
        if data_line:
            items.append((cur_id, json.loads(data_line)))
    return items


def _login_headers(client: TestClient) -> dict[str, str]:
    """使用开发环境默认管理员账号登录并返回 Authorization 请求头。"""
    resp = client.post(
        "/api/v1/auth/login",
        json={
            "username": "admin",
            "password": "admin123",
        },
    )
    assert resp.status_code == 200
    token = resp.json()["data"]["token"]
    return {
        "Authorization": f"Bearer {token}",
    }


def test_auth_and_agent_optimistic_lock():
    """验证默认管理员登录、Agent 查询与乐观锁冲突保护。"""
    with TestClient(create_app()) as client:
        headers = _login_headers(client)

        me = client.get("/api/v1/auth/me", headers=headers)
        assert me.status_code == 200
        assert me.json()["data"]["username"] == "admin"

        agents_resp = client.get("/api/v1/agents?page=1&page_size=100", headers=headers)
        assert agents_resp.status_code == 200
        agents = agents_resp.json()["data"]["items"]
        default_agent = next(a for a in agents if a["is_default"])
        uid = default_agent["agent_uid"]

        conflict = client.put(
            f"/api/v1/agents/{uid}",
            headers=headers,
            json={
                "config_version": 9999,
                "name": "冲突测试",
            },
        )
        assert conflict.status_code == 409


def _force_demo_snapshot(monkeypatch) -> None:
    """确保离线测试使用本地演示模型，不受开发库中真实模型配置影响。"""
    from app.runtime.engine import pydantic_runner
    from app.services.runs import run_service

    orig_build = run_service.build_agent_config_snapshot

    async def _wrapped(db, agent_uid: str, **kwargs):
        snap = await orig_build(db, agent_uid, **kwargs)
        snap["model"]["provider_code"] = "local_demo"
        snap["model"]["model_code"] = "yp-demo-multi-agent"
        return snap

    monkeypatch.setattr(run_service, "build_agent_config_snapshot", _wrapped)
    monkeypatch.setattr(pydantic_runner, "build_agent_config_snapshot", _wrapped)


def test_ag_ui_multi_agent_stream_and_sse_resume(monkeypatch):
    """验证主/子 Agent 递归任务拆解、思考流、工具调用、产物及 Last-Event-ID 断线恢复。"""
    _force_demo_snapshot(monkeypatch)
    with TestClient(create_app()) as client:
        headers = _login_headers(client)

        sess_resp = client.post("/api/v1/sessions", headers=headers, json={"title": "多 Agent 集成测试"})
        assert sess_resp.status_code == 201
        session_uid = sess_resp.json()["data"]["session_uid"]

        stream_resp = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={
                "threadId": session_uid,
                "messages": [
                    {
                        "id": "m1",
                        "role": "user",
                        "content": "请调研多 Agent 架构选型并输出对比报告",
                    },
                ],
                "forwardedProps": {
                    "thinking_mode": "enabled",
                    "idempotency_key": f"idem_{session_uid}",
                },
            },
        )
        assert stream_resp.status_code == 200
        run_uid = stream_resp.headers["X-Run-Uid"]
        events = _parse_sse_events(stream_resp.text)
        types = [ev["type"] for _, ev in events]

        assert "RUN_STARTED" in types
        assert "STATE_DELTA" in types
        assert "REASONING_MESSAGE_CONTENT" in types
        assert "TOOL_CALL_START" in types
        assert "SUBAGENT_STARTED" in types
        assert "SUBAGENT_FINISHED" in types
        assert "TEXT_MESSAGE_CONTENT" in types
        assert "RUN_FINISHED" in types

        # 验证子 Agent 也产生了带 subagentRunId 的思考与工具事件
        sub_events = [ev for _, ev in events if ev.get("subagentRunId") and ev["type"] == "REASONING_MESSAGE_CONTENT"]
        assert len(sub_events) > 0

        # 验证 Last-Event-ID 断线重连回放（无丢失、无重复）
        midpoint_seq = events[len(events) // 2][0]
        replay_resp = client.get(
            f"/api/v1/runs/{run_uid}/events",
            headers={
                **headers,
                "Last-Event-ID": str(midpoint_seq),
            },
        )
        assert replay_resp.status_code == 200
        replayed = _parse_sse_events(replay_resp.text)
        assert len(replayed) > 0
        assert all(seq > midpoint_seq for seq, _ in replayed)
        assert [seq for seq, _ in replayed] == [seq for seq, _ in events if seq > midpoint_seq]

        # 验证 Run Tree 包含主 Run 与子 Run
        tree_resp = client.get(f"/api/v1/runs/{run_uid}/tree", headers=headers)
        assert tree_resp.status_code == 200
        tree = tree_resp.json()["data"]
        assert len(tree["runs"]) >= 2
        assert len(tree["plan_tasks"]) >= 4
        assert len(tree["artifacts"]) >= 1


def test_hitl_approval_interrupt_and_resume(monkeypatch):
    """验证高风险工具审批触发 waiting_resume 及 AG-UI resume 恢复完成。"""
    _force_demo_snapshot(monkeypatch)
    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "审批测试"}).json()["data"]["session_uid"]

        first_resp = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={
                "threadId": sess_uid,
                "messages": [{"id": "m_app", "role": "user", "content": "请写入报告并触发审批"}],
                "forwardedProps": {"thinking_mode": "enabled"},
            },
        )
        assert first_resp.status_code == 200
        run_uid = first_resp.headers["X-Run-Uid"]

        detail = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
        assert len(detail["pending_interrupts"]) == 1
        intr = detail["pending_interrupts"][0]

        resume_resp = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={
                "threadId": sess_uid,
                "runId": run_uid,
                "messages": [],
                "resume": [
                    {
                        "interruptId": intr["interrupt_uid"],
                        "toolCallId": intr["tool_call_id"],
                        "status": "resolved",
                        "payload": {"approved": True},
                    },
                ],
            },
        )
        assert resume_resp.status_code == 200
        resumed_events = _parse_sse_events(resume_resp.text)
        assert any(ev["type"] == "RUN_FINISHED" for _, ev in resumed_events)


def test_failure_history_repair_and_continue(monkeypatch):
    """验证模拟失败后产生悬空 tool_call，下一轮继续对话时自动修复并正常完成。"""
    _force_demo_snapshot(monkeypatch)
    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "失败续聊测试"}).json()["data"]["session_uid"]

        fail_resp = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={
                "threadId": sess_uid,
                "messages": [{"id": "m_fail", "role": "user", "content": "请模拟失败场景"}],
                "forwardedProps": {"thinking_mode": "enabled"},
            },
        )
        assert fail_resp.status_code == 200
        fail_events = _parse_sse_events(fail_resp.text)
        assert any(ev["type"] == "RUN_ERROR" for _, ev in fail_events)

        cont_resp = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={
                "threadId": sess_uid,
                "messages": [{"id": "m_cont", "role": "user", "content": "换种方式继续完成分析"}],
                "forwardedProps": {
                    "thinking_mode": "enabled",
                    "trigger_type": "retry_continue",
                },
            },
        )
        assert cont_resp.status_code == 200
        cont_events = _parse_sse_events(cont_resp.text)
        assert any(ev["type"] == "RUN_FINISHED" for _, ev in cont_events)

        detail = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
        assert any(m.get("repair_action") == "synthetic_tool_error" for m in detail["messages"])


def test_real_pydantic_ai_stream_events_context(monkeypatch):
    """验证真实 PydanticAI 路径使用 async with run_stream_events() 并正常流式推送文本与工具事件。"""
    import asyncio

    from pydantic_ai.models.test import TestModel

    from app.runtime.engine import pydantic_runner

    async def fake_creds(_provider_uid: str):
        """返回模拟密钥以跳过外部凭据查询。"""
        return "sk-test-fake", None, "openai"

    monkeypatch.setattr(pydantic_runner, "resolve_provider_credentials", fake_creds)
    monkeypatch.setattr(pydantic_runner, "build_pydantic_ai_model", lambda **_kwargs: TestModel(call_tools=[]))

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "PydanticAI 流测试"}).json()["data"]["session_uid"]

        snapshot = {
            "agent": {
                "agent_uid": "agt_test_real",
                "code": "test_real",
                "name": "真实流测试助手",
            },
            "model": {
                "provider_uid": "prv_fake",
                "provider_code": "openai_fake",
                "model_code": "gpt-4o",
            },
            "instructions": {
                "system_prompt": "简短回答。",
                "prompt_merge_strategy": "append_harness",
            },
            "runtime_settings": {
                "max_subagent_depth": 1,
            },
            "subagents": [],
            "skills": [],
        }

        final_text, _arts, waiting = asyncio.run(
            pydantic_runner._execute_real_pydantic_ai(
                run_uid=f"run_real_{sess_uid[-6:]}",
                session_uid=sess_uid,
                root_run_uid=f"run_real_{sess_uid[-6:]}",
                snapshot=snapshot,
                user_prompt="你好",
                thinking_mode="enabled",
                depth=0,
                is_subagent=False,
                history_messages=[],
            )
        )
        assert waiting is False
        assert isinstance(final_text, str) and len(final_text) > 0


def test_global_default_agent_protection_and_dynamic_subagent_matching():
    """验证默认主 Agent 全局唯一保护、新建 Agent 无需 role_type，以及按用户消息动态匹配子 Agent（无需手动绑定）。"""
    import asyncio

    import shortuuid

    from app.db.session import AsyncSessionLocal
    from app.services.agents.agent_service import build_agent_config_snapshot

    with TestClient(create_app()) as client:
        headers = _login_headers(client)

        agents = client.get("/api/v1/agents?page=1&page_size=100", headers=headers).json()["data"]["items"]
        defaults = [a for a in agents if a["is_default"]]
        assert len(defaults) == 1
        default_agent = defaults[0]

        # 默认主 Agent 不允许删除、不允许停用
        del_resp = client.delete(f"/api/v1/agents/{default_agent['agent_uid']}", headers=headers)
        assert del_resp.status_code == 400
        disable_resp = client.put(
            f"/api/v1/agents/{default_agent['agent_uid']}",
            headers=headers,
            json={
                "config_version": default_agent["config_version"],
                "is_enabled": False,
            },
        )
        assert disable_resp.status_code == 400

        # 新建业务 Agent 无需传 role_type，且恒为非默认 Agent
        suffix = shortuuid.uuid()[:6].lower()
        create_resp = client.post(
            "/api/v1/agents",
            headers=headers,
            json={
                "code": f"sql_auditor_{suffix}",
                "name": "SQL 慢查询审计助手",
                "description": "专注 PostgreSQL 与 MySQL 索引优化、慢查询排查与 SQL 性能审查。",
                "tags_json": ["SQL", "慢查询", "索引优化"],
                "model_uid": "mdl_demo_multi_agent",
                "system_prompt": "你是 SQL 性能审计专家。",
            },
        )
        assert create_resp.status_code == 201
        created = create_resp.json()["data"]
        assert created["is_default"] is False
        new_uid = created["agent_uid"]

        try:
            # 无需任何手动绑定，默认主 Agent 按用户消息直接动态匹配到新建的 SQL 审计 Agent
            async def _match_snapshot(msg: str) -> dict:
                async with AsyncSessionLocal() as db:
                    return await build_agent_config_snapshot(db, default_agent["agent_uid"], user_message=msg)

            sql_snap = asyncio.run(_match_snapshot("帮我做一下 MySQL 慢查询和索引优化审查"))
            assert sql_snap["subagent_routing"]["strategy"] == "two_stage_dynamic_match"
            assert sql_snap["subagents"][0]["agent_uid"] == new_uid
            assert sql_snap["subagents"][0]["recommended"] is True
            assert len(sql_snap["subagents"][0]["match_reasons"]) > 0
        finally:
            client.delete(f"/api/v1/agents/{new_uid}", headers=headers)


def test_download_artifact_with_chinese_filename():
    """验证产物文件名为中文时 Content-Disposition 按 RFC 5987 编码且接口正常返回 200。"""
    import asyncio

    from app.core.enums import ArtifactKind
    from app.runtime.harness.artifact_toolset import create_run_artifact

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "中文产物测试"}).json()["data"]["session_uid"]
        art = asyncio.run(
            create_run_artifact(
                session_uid=sess_uid,
                root_run_uid=f"run_art_{sess_uid[-6:]}",
                run_uid=f"run_art_{sess_uid[-6:]}",
                name="高并发订单改造方案.md",
                content_text="# 改造方案\n\n已完成验证。",
                kind=ArtifactKind.MARKDOWN,
                mime_type="text/markdown; charset=utf-8",
            )
        )
        resp = client.get(f"/api/v1/artifacts/{art['artifact_uid']}/download", headers=headers)
        assert resp.status_code == 200
        assert "filename*=UTF-8''" in resp.headers["content-disposition"]
        assert "改造方案" in resp.text


def test_removed_publish_routes_and_session_agent_badges():
    """验证发布接口已下线，且会话列表返回归属 Agent 标识并支持按 agent_uid 筛选。"""
    with TestClient(create_app()) as client:
        headers = _login_headers(client)

        pub_resp = client.post("/api/v1/agents/agt_default_coordinator/publish", headers=headers, json={})
        assert pub_resp.status_code == 404
        ver_resp = client.get("/api/v1/agents/agt_default_coordinator/versions", headers=headers)
        assert ver_resp.status_code == 404

        sess = client.post(
            "/api/v1/sessions",
            headers=headers,
            json={
                "default_agent_uid": "agt_research_specialist",
                "title": "调研专属会话",
            },
        ).json()["data"]
        assert sess["default_agent_name"] == "调研专家"
        assert sess["default_agent_is_default"] is False

        filtered_page = client.get("/api/v1/sessions?agent_uid=agt_research_specialist", headers=headers).json()["data"]
        filtered = filtered_page["items"]
        assert filtered_page["total"] >= 1
        assert any(s["session_uid"] == sess["session_uid"] for s in filtered)
        assert all(s["default_agent_uid"] == "agt_research_specialist" for s in filtered)


def test_provider_model_discovery_and_no_context_window(monkeypatch):
    """验证多协议模型发现（本地演示/DeepSeek/Anthropic/Gemini）以及模型目录不再返回 context_window。"""
    import shortuuid

    from app.services.llm import llm_service

    captured_calls: list[dict] = []

    class _FakeResp:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url: str, headers: dict | None = None, params: dict | None = None):
            captured_calls.append({"url": url, "headers": headers or {}, "params": params or {}})
            if "deepseek" in url:
                return _FakeResp(
                    200,
                    {
                        "data": [
                            {"id": "deepseek-reasoner", "owned_by": "deepseek"},
                            {"id": "deepseek-chat", "owned_by": "deepseek"},
                        ]
                    },
                )
            if "anthropic" in url:
                return _FakeResp(
                    200,
                    {
                        "data": [
                            {"id": "claude-sonnet-4-20250514", "display_name": "Claude Sonnet 4"},
                        ]
                    },
                )
            if "generativelanguage" in url:
                return _FakeResp(
                    200,
                    {
                        "models": [
                            {"name": "models/gemini-2.5-pro", "displayName": "Gemini 2.5 Pro"},
                        ]
                    },
                )
            return _FakeResp(404, {})

    monkeypatch.setattr(llm_service.httpx, "AsyncClient", _FakeAsyncClient)

    created_provider_uids: list[str] = []
    created_model_uids: list[str] = []

    with TestClient(create_app()) as client:
        headers = _login_headers(client)

        # 1. 模型目录不再包含 context_window
        models = client.get("/api/v1/llm/models?page=1&page_size=100", headers=headers).json()["data"]["items"]
        assert len(models) >= 1
        assert "context_window" not in models[0]

        # 2. local_demo 供应商可直接发现本地演示模型并标记 already_added
        providers = client.get("/api/v1/llm/providers?page=1&page_size=100", headers=headers).json()["data"]["items"]
        demo_provider = next(p for p in providers if p["code"] == "local_demo")
        demo_disc = client.get(
            f"/api/v1/llm/providers/{demo_provider['provider_uid']}/discover-models",
            headers=headers,
        ).json()["data"]
        assert demo_disc["ok"] is True
        assert demo_disc["models"][0]["model_code"] == "yp-demo-multi-agent"
        assert demo_disc["models"][0]["already_added"] is True

        suffix = shortuuid.uuid()[:6].lower()
        try:
            # 3. DeepSeek / OpenAI 兼容协议发现 + 已添加去重标记
            ds_provider = client.post(
                "/api/v1/llm/providers",
                headers=headers,
                json={
                    "code": f"ds_test_{suffix}",
                    "name": "DeepSeek Test",
                    "provider_type": "deepseek",
                    "api_key": "sk-test-deepseek",
                },
            ).json()["data"]
            created_provider_uids.append(ds_provider["provider_uid"])

            ds_disc = client.get(
                f"/api/v1/llm/providers/{ds_provider['provider_uid']}/discover-models",
                headers=headers,
            ).json()["data"]
            assert ds_disc["ok"] is True
            by_code = {m["model_code"]: m for m in ds_disc["models"]}
            assert set(by_code.keys()) == {"deepseek-chat", "deepseek-reasoner"}
            assert by_code["deepseek-reasoner"]["supports_reasoning"] is True
            assert by_code["deepseek-chat"]["already_added"] is False

            added_model = client.post(
                "/api/v1/llm/models",
                headers=headers,
                json={
                    "provider_uid": ds_provider["provider_uid"],
                    "model_code": "deepseek-chat",
                    "display_name": "DeepSeek Chat",
                },
            ).json()["data"]
            created_model_uids.append(added_model["model_uid"])
            assert "context_window" not in added_model

            ds_disc_after = client.get(
                f"/api/v1/llm/providers/{ds_provider['provider_uid']}/discover-models",
                headers=headers,
            ).json()["data"]
            after_map = {m["model_code"]: m for m in ds_disc_after["models"]}
            assert after_map["deepseek-chat"]["already_added"] is True
            assert after_map["deepseek-reasoner"]["already_added"] is False

            # 4. Anthropic 协议发现（校验 x-api-key 与 anthropic-version）
            ant_provider = client.post(
                "/api/v1/llm/providers",
                headers=headers,
                json={
                    "code": f"ant_test_{suffix}",
                    "name": "Anthropic Test",
                    "provider_type": "anthropic",
                    "api_key": "sk-ant-test",
                },
            ).json()["data"]
            created_provider_uids.append(ant_provider["provider_uid"])

            ant_disc = client.get(
                f"/api/v1/llm/providers/{ant_provider['provider_uid']}/discover-models",
                headers=headers,
            ).json()["data"]
            assert ant_disc["ok"] is True
            assert ant_disc["models"][0]["model_code"] == "claude-sonnet-4-20250514"
            assert ant_disc["models"][0]["display_name"] == "Claude Sonnet 4"
            assert ant_disc["models"][0]["supports_reasoning"] is True
            ant_req = next(c for c in captured_calls if "anthropic" in c["url"])
            assert ant_req["headers"]["x-api-key"] == "sk-ant-test"
            assert ant_req["headers"]["anthropic-version"] == "2023-06-01"

            # 5. Google Gemini 协议发现（校验 key 参数与 models/ 前缀剥离）
            gem_provider = client.post(
                "/api/v1/llm/providers",
                headers=headers,
                json={
                    "code": f"gem_test_{suffix}",
                    "name": "Gemini Test",
                    "provider_type": "google_gemini",
                    "api_key": "AIza-test",
                },
            ).json()["data"]
            created_provider_uids.append(gem_provider["provider_uid"])

            gem_disc = client.get(
                f"/api/v1/llm/providers/{gem_provider['provider_uid']}/discover-models",
                headers=headers,
            ).json()["data"]
            assert gem_disc["ok"] is True
            assert gem_disc["models"][0]["model_code"] == "gemini-2.5-pro"
            assert gem_disc["models"][0]["display_name"] == "Gemini 2.5 Pro"
            assert gem_disc["models"][0]["supports_reasoning"] is True
            assert gem_disc["models"][0]["supports_vision"] is True
            gem_req = next(c for c in captured_calls if "generativelanguage" in c["url"])
            assert gem_req["params"]["key"] == "AIza-test"
        finally:
            for m_uid in created_model_uids:
                client.delete(f"/api/v1/llm/models/{m_uid}", headers=headers)
            for p_uid in created_provider_uids:
                client.delete(f"/api/v1/llm/providers/{p_uid}", headers=headers)


def test_pydantic_history_normalization():
    """验证连续 user 消息与尾部未回复的 user 消息会被规整为严格交替的对话历史。"""
    from types import SimpleNamespace

    from pydantic_ai.messages import ModelRequest, ModelResponse

    from app.core.enums import MessageRole
    from app.runtime.engine.pydantic_runner import _build_pydantic_history

    msgs = [
        SimpleNamespace(role=MessageRole.USER, content_text="使用c++实现快速排序"),
        SimpleNamespace(role=MessageRole.USER, content_text="使用c++实现快速排序"),
        SimpleNamespace(role=MessageRole.USER, content_text="继续"),
    ]
    history = _build_pydantic_history(msgs)
    assert len(history) == 2
    assert isinstance(history[0], ModelRequest)
    assert isinstance(history[1], ModelResponse)


def test_openai_compatible_model_builder_and_no_keepalive():
    """验证 openai_compatible 供应商使用 OpenAICompatibleProvider、透传超时/重试/请求头且禁用 keep-alive 复用。"""
    import asyncio

    from pydantic_ai.providers.openai_compatible import OpenAICompatibleProvider

    from app.runtime.engine.agent_factory import build_pydantic_ai_model, close_pydantic_ai_model

    model = build_pydantic_ai_model(
        provider_type="openai_compatible",
        provider_code="jl_proxy",
        model_code="Qwen3_5",
        api_key="sk-test",
        base_url="http://127.0.0.1:8006/v1",
        timeout_seconds=180,
        max_retries=3,
        extra_headers={"X-Tenant": "demo"},
    )
    try:
        provider = model._provider
        assert isinstance(provider, OpenAICompatibleProvider)
        assert provider.name == "jl_proxy"
        assert provider.client.max_retries == 1
        assert provider.client._client.timeout.read >= 180.0
        pool = provider.client._client._transport._pool
        assert pool._max_keepalive_connections == 0
    finally:
        asyncio.run(close_pydantic_ai_model(model))


def test_real_pydantic_ai_retries_after_midrun_connection_error(monkeypatch):
    """验证真实 PydanticAI 执行中遇到工具完成后的瞬时 APIConnectionError 会自动携带进展重试并成功完成。"""
    import asyncio
    from contextlib import asynccontextmanager

    import httpx2
    import openai
    from pydantic_ai.messages import FunctionToolResultEvent, PartStartEvent, TextPart, ToolReturnPart

    from app.runtime.engine import pydantic_runner

    async def fake_creds(_provider_uid: str):
        return "sk-test-fake", "http://127.0.0.1:8006/v1", "openai_compatible"

    async def fake_cfg(_provider_uid: str):
        return {
            "provider_code": "jl_proxy",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:8006/v1",
            "api_key": "sk-test-fake",
            "timeout_seconds": 120,
            "max_retries": 2,
            "extra_headers": {},
        }

    async def fast_sleep(_sec: float):
        return None

    monkeypatch.setattr(pydantic_runner, "resolve_provider_credentials", fake_creds)
    monkeypatch.setattr(pydantic_runner, "resolve_provider_runtime_config", fake_cfg)
    monkeypatch.setattr(pydantic_runner, "build_pydantic_ai_model", lambda **_kwargs: object())
    monkeypatch.setattr(pydantic_runner.asyncio, "sleep", fast_sleep)

    attempts: list[str] = []

    class _FakeAgent:
        def __init__(self, *args, **kwargs):
            pass

        def tool_plain(self, fn):
            return fn

        @asynccontextmanager
        async def run_stream_events(self, prompt: str, message_history=None):
            attempts.append(prompt)
            attempt_idx = len(attempts)

            async def _gen():
                if attempt_idx == 1:
                    yield FunctionToolResultEvent(
                        part=ToolReturnPart(
                            tool_name="save_artifact",
                            content='{"artifact_uid":"art_1","name":"quicksort.cpp"}',
                            tool_call_id="call_retry_1",
                        )
                    )
                    req = httpx2.Request("POST", "http://127.0.0.1:8006/v1/chat/completions")
                    cause = httpx2.RemoteProtocolError("Server disconnected without sending a response.")
                    raise openai.APIConnectionError(request=req) from cause
                yield PartStartEvent(index=0, part=TextPart(content="已完成快速排序代码产物与总结。"))

            yield _gen()

    import pydantic_ai

    monkeypatch.setattr(pydantic_ai, "Agent", _FakeAgent)

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "连接中断自动重试测试"}).json()["data"]["session_uid"]
        snapshot = {
            "agent": {"agent_uid": "agt_retry", "code": "retry_agent", "name": "重试测试助手"},
            "model": {
                "provider_uid": "prv_fake",
                "provider_code": "jl_proxy",
                "provider_type": "openai_compatible",
                "base_url": "http://127.0.0.1:8006/v1",
                "model_code": "Qwen3_5",
            },
            "instructions": {"system_prompt": "测试", "prompt_merge_strategy": "append_harness"},
            "runtime_settings": {"max_subagent_depth": 1},
            "subagents": [],
            "skills": [],
        }

        final_text, _arts, waiting = asyncio.run(
            pydantic_runner._execute_real_pydantic_ai(
                run_uid=f"run_retry_{sess_uid[-6:]}",
                session_uid=sess_uid,
                root_run_uid=f"run_retry_{sess_uid[-6:]}",
                snapshot=snapshot,
                user_prompt="使用c++实现快速排序",
                thinking_mode="enabled",
                depth=0,
                is_subagent=False,
                history_messages=[],
            )
        )
        assert waiting is False
        assert "快速排序" in final_text
        assert len(attempts) == 2
        assert "save_artifact" in attempts[1]


def test_real_pydantic_ai_records_error_detail_and_partial_checkpoint_on_persistent_error(monkeypatch):
    """验证重试耗尽后，Run 落库根因诊断详情，且已完成的工具进展会以 incomplete 消息持久化供继续对话使用。"""
    import asyncio
    from contextlib import asynccontextmanager

    import httpx2
    import openai
    from pydantic_ai.messages import FunctionToolResultEvent, ToolReturnPart
    from sqlalchemy import select

    from app.core.enums import MessageRole, MessageState, RunState
    from app.db.session import AsyncSessionLocal
    from app.models.runs.agent_run import AgentRun
    from app.models.sessions.session_message import SessionMessage
    from app.runtime.engine import pydantic_runner

    async def fake_creds(_provider_uid: str):
        return "sk-test-fake", "http://127.0.0.1:8006/v1", "openai_compatible"

    async def fake_cfg(_provider_uid: str):
        return {
            "provider_code": "jl_proxy",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:8006/v1",
            "api_key": "sk-test-fake",
            "timeout_seconds": 120,
            "max_retries": 1,
            "extra_headers": {},
        }

    async def fast_sleep(_sec: float):
        return None

    monkeypatch.setattr(pydantic_runner, "resolve_provider_credentials", fake_creds)
    monkeypatch.setattr(pydantic_runner, "resolve_provider_runtime_config", fake_cfg)
    monkeypatch.setattr(pydantic_runner, "build_pydantic_ai_model", lambda **_kwargs: object())
    monkeypatch.setattr(pydantic_runner.asyncio, "sleep", fast_sleep)

    class _AlwaysFailAgent:
        def __init__(self, *args, **kwargs):
            pass

        def tool_plain(self, fn):
            return fn

        @asynccontextmanager
        async def run_stream_events(self, _prompt: str, message_history=None):
            async def _gen():
                yield FunctionToolResultEvent(
                    part=ToolReturnPart(
                        tool_name="save_artifact",
                        content='{"artifact_uid":"art_fail","name":"quicksort.cpp"}',
                        tool_call_id="call_fail_1",
                    )
                )
                req = httpx2.Request("POST", "http://127.0.0.1:8006/v1/chat/completions")
                cause = httpx2.RemoteProtocolError("peer closed connection without sending complete message body")
                raise openai.APIConnectionError(request=req) from cause

            yield _gen()

    import pydantic_ai

    monkeypatch.setattr(pydantic_ai, "Agent", _AlwaysFailAgent)

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "持续断连诊断测试"}).json()["data"]["session_uid"]
        run_uid = f"run_fail_{sess_uid[-6:]}"

        async def _seed_and_run():
            async with AsyncSessionLocal() as db:
                db.add(
                    AgentRun(
                        run_uid=run_uid,
                        session_uid=sess_uid,
                        root_run_uid=run_uid,
                        agent_uid="agt_fail",
                        agent_name="断连测试助手",
                        run_kind="root",
                        depth=0,
                        trigger_type="user_message",
                        state=RunState.QUEUED,
                        thinking_mode="enabled",
                        input_payload_json={"message": "使用c++实现快速排序"},
                        agent_config_snapshot_json={
                            "agent": {"agent_uid": "agt_fail", "code": "fail_agent", "name": "断连测试助手"},
                            "model": {
                                "provider_uid": "prv_fake",
                                "provider_code": "jl_proxy",
                                "provider_type": "openai_compatible",
                                "base_url": "http://127.0.0.1:8006/v1",
                                "model_code": "Qwen3_5",
                            },
                            "instructions": {"system_prompt": "测试", "prompt_merge_strategy": "append_harness"},
                            "runtime_settings": {"max_subagent_depth": 1},
                            "subagents": [],
                            "skills": [],
                        },
                    )
                )
                await db.commit()
            await pydantic_runner.execute_root_run(root_run_uid=run_uid)
            async with AsyncSessionLocal() as db:
                run_row = (await db.execute(select(AgentRun).where(AgentRun.run_uid == run_uid))).scalars().first()
                asst_msgs = (
                    (
                        await db.execute(
                            select(SessionMessage).where(
                                SessionMessage.session_uid == sess_uid,
                                SessionMessage.role == MessageRole.ASSISTANT,
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                return run_row, asst_msgs

        run_row, asst_msgs = asyncio.run(_seed_and_run())
        assert run_row is not None
        assert run_row.state == RunState.FAILED
        assert "RemoteProtocolError" in (run_row.error_message or "")
        assert run_row.error_detail_json is not None
        assert run_row.error_detail_json["cause_type"] == "RemoteProtocolError"
        assert run_row.error_detail_json["base_url"] == "http://127.0.0.1:8006/v1"
        assert len(asst_msgs) == 1
        assert asst_msgs[0].state == MessageState.INCOMPLETE


def test_mark_task_progress_unknown_task_uid_does_not_emit_empty_plan():
    """验证更新不存在的 task_uid 时不会推送空 tasks: [] 的 STATE_DELTA。"""
    import asyncio

    from sqlalchemy import select

    from app.core.enums import PlanTaskState
    from app.db.session import AsyncSessionLocal
    from app.models.runs.run_event import RunEvent
    from app.runtime.harness.planning_toolset import update_plan_task

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "无效任务更新测试"}).json()["data"]["session_uid"]
        run_uid = f"run_plan_{sess_uid[-6:]}"

        async def _run():
            tasks = await update_plan_task(
                session_uid=sess_uid,
                root_run_uid=run_uid,
                run_uid=run_uid,
                agent_name="测试助手",
                task_uid="task_not_exists",
                state=PlanTaskState.COMPLETED,
                progress_percent=100,
            )
            async with AsyncSessionLocal() as db:
                evs = (await db.execute(select(RunEvent).where(RunEvent.root_run_uid == run_uid))).scalars().all()
            return tasks, evs

        tasks, evs = asyncio.run(_run())
        assert tasks == []
        assert len(evs) == 0


def test_subagent_blocks_cyclic_delegation_and_excludes_ancestors():
    """验证子 Agent 禁止循环委派祖先链中的 Agent，且子 Agent 指令不注入同级候选目录。"""
    import asyncio

    from app.db.session import AsyncSessionLocal
    from app.runtime.engine.agent_factory import compose_system_instructions
    from app.runtime.engine.pydantic_runner import _spawn_and_run_subagent
    from app.services.agents.agent_service import build_agent_config_snapshot

    with TestClient(create_app()) as _client:
        async def _check():
            async with AsyncSessionLocal() as db:
                snap = await build_agent_config_snapshot(
                    db,
                    "agt_analysis_specialist",
                    user_message="竞品调研与架构选型",
                    exclude_agent_uids={"agt_default_coordinator", "agt_research_specialist"},
                )
            sub_uids = {s["agent_uid"] for s in snap["subagents"]}
            assert "agt_research_specialist" not in sub_uids
            assert "agt_default_coordinator" not in sub_uids

            sub_instr = compose_system_instructions(snap, is_subagent=True)
            assert "子 Agent 专项执行规范" in sub_instr
            assert "候选子 Agent 目录" not in sub_instr

            res = await _spawn_and_run_subagent(
                session_uid="sess_cycle_test",
                root_run_uid="run_cycle_root",
                parent_run_uid="run_cycle_child",
                parent_tool_call_id="call_cycle",
                parent_depth=1,
                max_depth=3,
                subagent_spec={"agent_uid": "agt_research_specialist", "alias_name": "research_specialist"},
                task_prompt="再调研一次",
                thinking_mode="enabled",
                ancestor_agent_uids={"agt_default_coordinator", "agt_research_specialist"},
            )
            assert res["ok"] is False
            assert "循环委派" in res["error"]

        asyncio.run(_check())


def test_timeout_error_does_not_stack_outer_retries(monkeypatch):
    """验证 ModelTimeoutError 不会叠加外层多次重试，而是快速失败并保留超时根因。"""
    import asyncio
    from contextlib import asynccontextmanager

    import pytest
    from pydantic_ai.exceptions import ModelTimeoutError

    from app.runtime.engine import pydantic_runner

    async def fake_creds(_provider_uid: str):
        return "sk-test-fake", "http://127.0.0.1:8006/v1", "openai_compatible"

    async def fake_cfg(_provider_uid: str):
        return {
            "provider_code": "jl_proxy",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:8006/v1",
            "api_key": "sk-test-fake",
            "timeout_seconds": 120,
            "max_retries": 2,
            "extra_headers": {},
        }

    monkeypatch.setattr(pydantic_runner, "resolve_provider_credentials", fake_creds)
    monkeypatch.setattr(pydantic_runner, "resolve_provider_runtime_config", fake_cfg)
    monkeypatch.setattr(pydantic_runner, "build_pydantic_ai_model", lambda **_kwargs: object())

    call_count = 0

    class _TimeoutAgent:
        def __init__(self, *args, **kwargs):
            pass

        def tool_plain(self, fn):
            return fn

        @asynccontextmanager
        async def run_stream_events(self, _prompt: str, message_history=None):
            nonlocal call_count
            call_count += 1

            async def _gen():
                if False:
                    yield None
                raise ModelTimeoutError(model_name="Qwen3_5", message="Request timed out.")

            yield _gen()

    import pydantic_ai

    monkeypatch.setattr(pydantic_ai, "Agent", _TimeoutAgent)

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "超时不叠加重试测试"}).json()["data"]["session_uid"]
        snapshot = {
            "agent": {"agent_uid": "agt_timeout", "code": "timeout_agent", "name": "超时测试助手"},
            "model": {
                "provider_uid": "prv_fake",
                "provider_code": "jl_proxy",
                "provider_type": "openai_compatible",
                "base_url": "http://127.0.0.1:8006/v1",
                "model_code": "Qwen3_5",
            },
            "instructions": {"system_prompt": "测试", "prompt_merge_strategy": "append_harness"},
            "runtime_settings": {"max_subagent_depth": 1},
            "subagents": [],
            "skills": [],
        }

        with pytest.raises(ModelTimeoutError):
            asyncio.run(
                pydantic_runner._execute_real_pydantic_ai(
                    run_uid=f"run_to_{sess_uid[-6:]}",
                    session_uid=sess_uid,
                    root_run_uid=f"run_to_{sess_uid[-6:]}",
                    snapshot=snapshot,
                    user_prompt="测试超时",
                    thinking_mode="enabled",
                    depth=0,
                    is_subagent=False,
                    history_messages=[],
                )
            )
        assert call_count == 1


class _FakePubSub:
    """离线模拟 redis.asyncio.PubSub，支持多订阅者异步收发与优雅关闭。"""

    def __init__(self, broker: "_FakePubSubRedis") -> None:
        self._broker = broker
        self._channels: set[str] = set()
        self._queue: asyncio.Queue[dict] = asyncio.Queue()

    async def subscribe(self, *channels: str) -> None:
        for ch in channels:
            self._channels.add(ch)
            self._broker.channels.setdefault(ch, set()).add(self._queue)

    async def unsubscribe(self, *channels: str) -> None:
        for ch in channels:
            self._channels.discard(ch)
            bucket = self._broker.channels.get(ch)
            if bucket:
                bucket.discard(self._queue)

    async def get_message(self, ignore_subscribe_messages: bool = False, timeout: float = 0.0):
        del ignore_subscribe_messages
        try:
            return await asyncio.wait_for(self._queue.get(), timeout=max(timeout, 0.01))
        except asyncio.TimeoutError:
            return None

    async def aclose(self) -> None:
        for ch in list(self._channels):
            await self.unsubscribe(ch)


class _FakePubSubRedis:
    """离线模拟 Redis 客户端，覆盖 INCR / SET NX / EXISTS / EXPIRE / PUBLISH / PUBSUB。"""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.sets: dict[str, set[str]] = {}
        self.channels: dict[str, set[asyncio.Queue[dict]]] = {}

    async def exists(self, key: str) -> int:
        return 1 if key in self.kv else 0

    async def get(self, key: str):
        return self.kv.get(key)

    async def set(self, key: str, value, ex=None, nx: bool = False) -> bool:
        del ex
        if nx and key in self.kv:
            return False
        self.kv[key] = str(value)
        return True

    async def sadd(self, key: str, *members: str) -> int:
        bucket = self.sets.setdefault(key, set())
        bucket.update(members)
        return len(members)

    async def smembers(self, key: str):
        return {m for m in self.sets.get(key, ())}

    async def srem(self, key: str, *members: str) -> int:
        bucket = self.sets.get(key)
        if not bucket:
            return 0
        removed = 0
        for m in members:
            if m in bucket:
                bucket.discard(m)
                removed += 1
        return removed

    async def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if key in self.kv:
                del self.kv[key]
                removed += 1
            if key in self.sets:
                del self.sets[key]
                removed += 1
        return removed

    async def incr(self, key: str) -> int:
        val = int(self.kv.get(key, "0")) + 1
        self.kv[key] = str(val)
        return val

    async def expire(self, key: str, seconds: int) -> bool:
        del key, seconds
        return True

    async def publish(self, channel: str, message: str) -> int:
        queues = list(self.channels.get(channel, set()))
        for q in queues:
            q.put_nowait({"type": "message", "channel": channel, "data": message.encode("utf-8")})
        return len(queues)

    def pubsub(self) -> _FakePubSub:
        return _FakePubSub(self)


def test_redis_event_bus_incr_and_pubsub_replay_dedup(monkeypatch):
    """验证 Redis 模式下冷启动 INCR 对齐 DB MAX(seq)、跨节点 Pub/Sub 实时扇出与历史回放去重。"""
    import shortuuid

    from app.core.enums import RunState
    from app.db import redis_client
    from app.db.session import AsyncSessionLocal
    from app.models.runs.agent_run import AgentRun
    from app.runtime.events.event_bus import RunEventBus

    fake_redis = _FakePubSubRedis()
    monkeypatch.setattr(redis_client, "redis_pool", fake_redis)

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "Redis SSE 测试"}).json()["data"]["session_uid"]
        root_uid = f"run_rds_{shortuuid.uuid()[:10]}"

        async def _scenario():
            async with AsyncSessionLocal() as db:
                db.add(
                    AgentRun(
                        run_uid=root_uid,
                        session_uid=sess_uid,
                        root_run_uid=root_uid,
                        agent_uid="agt_default_coordinator",
                        agent_name="Y-Point 协调助手",
                        run_kind="root",
                        depth=0,
                        trigger_type="user_message",
                        state=RunState.RUNNING,
                        thinking_mode="enabled",
                        input_payload_json={"message": "redis test"},
                        agent_config_snapshot_json={},
                    )
                )
                await db.commit()

            # 模拟两个独立 Worker 的总线实例（不共享进程内存）
            worker_a_bus = RunEventBus()
            worker_b_bus = RunEventBus()

            seq1 = await worker_a_bus.publish(
                session_uid=sess_uid,
                root_run_uid=root_uid,
                run_uid=root_uid,
                payload={"type": "RUN_STARTED", "runId": root_uid},
            )
            seq2 = await worker_a_bus.publish(
                session_uid=sess_uid,
                root_run_uid=root_uid,
                run_uid=root_uid,
                payload={"type": "TEXT_MESSAGE_CONTENT", "delta": "hello "},
            )
            assert (seq1, seq2) == (1, 2)

            # 模拟 Redis 键过期/重启后冷启动，INCR 必须从 DB MAX(seq)=2 对齐到 3
            fake_redis.kv.pop(f"yp:run:seq:{root_uid}", None)

            received: list[tuple[int, dict]] = []

            async def _consumer():
                async for frame in worker_b_bus.stream_events(root_run_uid=root_uid, after_seq=1, heartbeat_seconds=2.0):
                    if frame.startswith(":"):
                        continue
                    lines = [line for line in frame.strip().splitlines() if line]
                    ev_id = int(lines[0].removeprefix("id: "))
                    data_line = next(line for line in lines if line.startswith("data: "))
                    received.append((ev_id, json.loads(data_line.removeprefix("data: "))))

            consumer_task = asyncio.create_task(_consumer())
            await asyncio.sleep(0.05)

            seq3 = await worker_a_bus.publish(
                session_uid=sess_uid,
                root_run_uid=root_uid,
                run_uid=root_uid,
                payload={"type": "TEXT_MESSAGE_CONTENT", "delta": "world"},
            )
            seq4 = await worker_a_bus.publish(
                session_uid=sess_uid,
                root_run_uid=root_uid,
                run_uid=root_uid,
                payload={"type": "RUN_FINISHED", "runId": root_uid},
            )
            assert (seq3, seq4) == (3, 4)

            await asyncio.wait_for(consumer_task, timeout=5.0)
            return received

        received = asyncio.run(_scenario())
        assert [seq for seq, _ in received] == [2, 3, 4]
        assert received[-1][1]["type"] == "RUN_FINISHED"


def test_redis_cross_worker_cancel_broadcast(monkeypatch):
    """验证多 Worker 模式下通过 Redis Pub/Sub 广播跨节点取消运行中的后台协程。"""
    import asyncio

    import shortuuid

    from app.db import redis_client
    from app.runtime.executor.run_executor import RunExecutor

    fake_redis = _FakePubSubRedis()
    monkeypatch.setattr(redis_client, "redis_pool", fake_redis)

    async def _scenario():
        worker_a = RunExecutor()
        worker_b = RunExecutor()
        root_uid = f"run_cancel_{shortuuid.uuid()[:10]}"
        cancelled_flag = False

        await worker_a.start_cancel_listener()
        await asyncio.sleep(0.05)

        async def _long_task():
            nonlocal cancelled_flag
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                cancelled_flag = True
                raise

        task = worker_a.submit(root_uid, _long_task)
        await asyncio.sleep(0.05)

        # Worker B 并不持有该本地 Task，但通过 Redis 广播触发 Worker A 取消
        hit = await worker_b.request_cancel_async(root_uid)
        assert hit is True

        await asyncio.wait_for(task, timeout=3.0)
        assert cancelled_flag is True
        assert await worker_b.is_cancelled_async(root_uid) is True
        await worker_a.stop_cancel_listener()

    asyncio.run(_scenario())


def test_auth_hardening_hashed_redis_keys_no_query_token_and_cookie(monkeypatch):
    """验证 Redis 命名空间哈希键、单令牌注销清理集合索引、拒绝 ?token= 查询参数与 HttpOnly Cookie 认证。"""
    from app.core.security import AUTH_TOKEN_KEY_PREFIX, hash_token
    from app.db import redis_client

    fake_redis = _FakePubSubRedis()
    monkeypatch.setattr(redis_client, "redis_pool", fake_redis)

    with TestClient(create_app()) as client:
        login_resp = client.post("/api/v1/auth/login", json={"username": "admin", "password": "admin123"})
        assert login_resp.status_code == 200
        raw_token = login_resp.json()["data"]["token"]

        # 1. Redis 绝不存储明文 token，仅存 yp:auth:token:{sha256(token)}
        expected_key = f"{AUTH_TOKEN_KEY_PREFIX}{hash_token(raw_token)}"
        assert raw_token not in fake_redis.kv
        assert expected_key in fake_redis.kv

        # 2. 登录自动下发 HttpOnly 会话 Cookie，无需 Authorization 头即可访问 /auth/me
        set_cookie_hdr = login_resp.headers.get("set-cookie", "")
        assert "yp_session=" in set_cookie_hdr
        assert "httponly" in set_cookie_hdr.lower()
        me_cookie = client.get("/api/v1/auth/me")
        assert me_cookie.status_code == 200
        assert me_cookie.json()["data"]["username"] == "admin"

        # 3. 清除 Cookie 后，URL 查询参数 ?token=... 必须被拒绝（401）
        client.cookies.clear()
        query_resp = client.get(f"/api/v1/auth/me?token={raw_token}")
        assert query_resp.status_code == 401

        # 4. Bearer 登出后，Redis 哈希键被删除且用户令牌索引集合同步 SREM 清理
        logout_resp = client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {raw_token}"})
        assert logout_resp.status_code == 200
        assert expected_key not in fake_redis.kv
        for members in fake_redis.sets.values():
            assert expected_key not in members


def test_programmatic_api_key_lifecycle_and_separation():
    """验证程序调用 API Key（yp_sk_）的创建、双请求头鉴权、与人工会话隔离及吊销失效。"""
    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        client.cookies.clear()

        # 1. 人工会话创建 API Key，明文仅创建时返回一次
        create_resp = client.post(
            "/api/v1/auth/api-keys",
            headers=headers,
            json={"name": "自动化测试密钥", "scopes": ["*"], "expires_in_days": 30},
        )
        assert create_resp.status_code == 201
        created = create_resp.json()["data"]
        raw_key = created["api_key"]
        key_uid = created["key_uid"]
        assert raw_key.startswith("yp_sk_")

        # 列表接口绝不回显明文或哈希
        list_resp = client.get("/api/v1/auth/api-keys?page=1&page_size=100", headers=headers)
        assert list_resp.status_code == 200
        listed = next(k for k in list_resp.json()["data"]["items"] if k["key_uid"] == key_uid)
        assert "api_key" not in listed
        assert "key_hash" not in listed
        assert listed["key_prefix"].startswith("yp_sk_")

        # 2. 使用 Authorization: Bearer yp_sk_... 和 X-API-Key 均可正常调用业务接口
        agents_bearer = client.get("/api/v1/agents", headers={"Authorization": f"Bearer {raw_key}"})
        assert agents_bearer.status_code == 200
        sessions_xkey = client.get("/api/v1/sessions", headers={"X-API-Key": raw_key})
        assert sessions_xkey.status_code == 200

        # 3. API Key 严禁调用人工会话专属接口（创建密钥 / 登出）
        forbid_create = client.post(
            "/api/v1/auth/api-keys",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"name": "越权创建"},
        )
        assert forbid_create.status_code == 401
        forbid_logout = client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {raw_key}"})
        assert forbid_logout.status_code == 401

        # 4. 吊销后立即失效
        del_resp = client.delete(f"/api/v1/auth/api-keys/{key_uid}", headers=headers)
        assert del_resp.status_code == 200
        after_revoke = client.get("/api/v1/agents", headers={"X-API-Key": raw_key})
        assert after_revoke.status_code == 401


def test_session_metrics_context_breakdown_and_model_override(monkeypatch):
    """验证会话累计轮次/耗时/Token、每轮请求构成明细（Context Breakdown）以及单轮 model_uid 覆写。"""
    _force_demo_snapshot(monkeypatch)
    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "观测指标测试"}).json()["data"]["session_uid"]

        resp = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={
                "threadId": sess_uid,
                "messages": [{"id": "m_obs_1", "role": "user", "content": "帮我调研并对比方案"}],
                "forwardedProps": {
                    "model_uid": "mdl_demo_multi_agent",
                    "thinking_mode": "enabled",
                    "idempotency_key": f"obs_{sess_uid[-6:]}",
                },
            },
        )
        assert resp.status_code == 200
        events = _parse_sse_events(resp.text)
        assert any(ev.get("type") == "RUN_FINISHED" for _, ev in events)

        detail = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
        metrics = detail["metrics"]
        assert metrics["turn_count"] >= 1
        assert metrics["total_duration_ms"] > 0
        assert metrics["total_tokens"] > 0

        asst_msgs = [m for m in detail["messages"] if m["role"] == "assistant"]
        assert len(asst_msgs) >= 1
        usage = asst_msgs[-1]["token_usage"]
        assert usage is not None
        assert usage["duration_ms"] > 0
        assert usage["total_tokens"] > 0
        bd = usage["context_breakdown"]
        assert bd["total_request_bytes"] > 0
        for key in ("system_prompt", "tool_schemas", "history_and_tools", "current_input", "attachments", "images"):
            assert key in bd
            assert "tokens" in bd[key] and "bytes" in bd[key]


def test_message_feedback_persistence(monkeypatch):
    """验证助手回复点赞、点踩（含原因标签与补充说明）、清除反馈持久化，以及禁止对 user 消息评分。"""
    _force_demo_snapshot(monkeypatch)
    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "消息反馈测试"}).json()["data"]["session_uid"]

        resp = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={
                "threadId": sess_uid,
                "messages": [{"id": "m_fb_1", "role": "user", "content": "请简要说明多 Agent 协作机制"}],
                "forwardedProps": {
                    "thinking_mode": "auto",
                    "idempotency_key": f"fb_{sess_uid[-6:]}",
                },
            },
        )
        assert resp.status_code == 200

        detail = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
        user_msg = next(m for m in detail["messages"] if m["role"] == "user")
        asst_msg = next(m for m in detail["messages"] if m["role"] == "assistant")
        assert asst_msg["feedback"] is None

        # 1. 点赞
        like_resp = client.put(
            f"/api/v1/sessions/{sess_uid}/messages/{asst_msg['message_uid']}/feedback",
            headers=headers,
            json={"rating": "like"},
        )
        assert like_resp.status_code == 200
        assert like_resp.json()["data"]["feedback"]["rating"] == "like"

        detail_after_like = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
        asst_after_like = next(m for m in detail_after_like["messages"] if m["message_uid"] == asst_msg["message_uid"])
        assert asst_after_like["feedback"]["rating"] == "like"

        # 2. 点踩并附带标签和说明
        dislike_resp = client.put(
            f"/api/v1/sessions/{sess_uid}/messages/{asst_msg['message_uid']}/feedback",
            headers=headers,
            json={
                "rating": "dislike",
                "tags": ["逻辑不清晰", "内容不完整"],
                "reason": "希望给出更具体的步骤",
            },
        )
        assert dislike_resp.status_code == 200
        fb = dislike_resp.json()["data"]["feedback"]
        assert fb["rating"] == "dislike"
        assert fb["tags"] == ["逻辑不清晰", "内容不完整"]
        assert fb["reason"] == "希望给出更具体的步骤"
        assert fb["updated_at"]

        # 3. 清除反馈
        clear_resp = client.put(
            f"/api/v1/sessions/{sess_uid}/messages/{asst_msg['message_uid']}/feedback",
            headers=headers,
            json={"rating": "none"},
        )
        assert clear_resp.status_code == 200
        assert clear_resp.json()["data"]["feedback"] is None

        detail_after_clear = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
        asst_after_clear = next(m for m in detail_after_clear["messages"] if m["message_uid"] == asst_msg["message_uid"])
        assert asst_after_clear["feedback"] is None

        # 4. 禁止对用户消息提交反馈
        bad_resp = client.put(
            f"/api/v1/sessions/{sess_uid}/messages/{user_msg['message_uid']}/feedback",
            headers=headers,
            json={"rating": "like"},
        )
        assert bad_resp.status_code == 400


def test_mcp_real_toolset_sync_and_execution(monkeypatch):
    """验证基于内存 MCPServer 的真实 MCPToolset 探测同步、白名单/黑名单过滤、前缀隔离与真实调用。"""
    import uuid

    from mcp.server.mcpserver import MCPServer
    from pydantic_ai import Agent
    from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
    from pydantic_ai.models.function import AgentInfo, FunctionModel

    from app.runtime.harness import external_toolsets as ext_mod

    demo_mcp = MCPServer("demo_weather_mcp")

    @demo_mcp.tool()
    def get_weather(city: str) -> str:
        """查询指定城市实时天气。"""
        return f"{city}: 晴 24°C"

    @demo_mcp.tool()
    def delete_all(confirm: bool = False) -> str:
        """高危删除操作。"""
        return f"deleted={confirm}"

    monkeypatch.setattr(ext_mod, "build_mcp_transport", lambda server_cfg, headers: demo_mcp)

    # 1. 验证 MCPToolset 过滤 + 前缀 + 真实 Agent 调用
    async def _run_mcp_agent():
        ts = ext_mod.build_mcp_toolset(
            {"code": "weather", "timeout_seconds": 15},
            headers={},
            allowed_tool_names=["get_weather", "delete_all"],
            blocked_tool_names=["delete_all"],
            prefix="mcp_weather__",
            transport_override=demo_mcp,
        )

        seen_tools: list[str] = []

        def _fake_llm(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            names = [t.name for t in info.function_tools]
            seen_tools.extend(names)
            if len(messages) == 1:
                return ModelResponse(parts=[ToolCallPart(tool_name="mcp_weather__get_weather", args={"city": "上海"})])
            last_text = str(messages[-1])
            return ModelResponse(parts=[TextPart(content=f"已查询完毕：{last_text}")])

        ag = Agent(model=FunctionModel(_fake_llm), toolsets=[ts])
        async with ag:
            res = await ag.run("上海天气怎么样")
        return seen_tools, str(res.output)

    seen_tools, output = asyncio.run(_run_mcp_agent())
    assert "mcp_weather__get_weather" in seen_tools
    assert "mcp_weather__delete_all" not in seen_tools
    assert "上海: 晴 24°C" in output

    # 2. 验证 API POST /api/v1/mcp-servers/{mcp_uid}/sync-tools 真实同步工具目录入库
    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        code = f"mcp_mem_{uuid.uuid4().hex[:6]}"
        created = client.post(
            "/api/v1/mcp-servers",
            headers=headers,
            json={
                "code": code,
                "name": "内存测试 MCP",
                "transport_type": "streamable_http",
                "endpoint_url": "https://example.invalid/mcp",
                "auth_type": "none",
            },
        )
        assert created.status_code == 201
        mcp_uid = created.json()["data"]["mcp_uid"]
        try:
            sync_resp = client.post(f"/api/v1/mcp-servers/{mcp_uid}/sync-tools", headers=headers)
            assert sync_resp.status_code == 200
            sync_data = sync_resp.json()["data"]
            assert sync_data["ok"] is True
            assert sync_data["health_state"] == "healthy"
            assert sync_data["tool_count"] == 2
            synced_names = {t["name"] for t in sync_data["tools"]}
            assert synced_names == {"get_weather", "delete_all"}

            listed = client.get("/api/v1/mcp-servers?page=1&page_size=100", headers=headers).json()["data"]["items"]
            row = next(r for r in listed if r["mcp_uid"] == mcp_uid)
            assert row["health_state"] == "healthy"
            assert len(row["cached_tools_json"]) == 2
        finally:
            client.delete(f"/api/v1/mcp-servers/{mcp_uid}", headers=headers)


def test_custom_http_tool_execution():
    """验证自定义 HTTP Webhook 工具通过 Tool.from_schema 装配并真实完成 URL 模板替换与调用。"""
    import httpx
    from pydantic_ai import Agent
    from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
    from pydantic_ai.models.function import AgentInfo, FunctionModel

    from app.runtime.harness.external_toolsets import build_custom_http_toolset

    captured_requests: list[tuple[str, str, str]] = []

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append((request.method, str(request.url), request.headers.get("X-Env", "")))
        return httpx.Response(200, json={"ticket_id": "TK-1001", "status": "open"})

    toolset, custom_names = build_custom_http_toolset(
        [
            {
                "code": "query_ticket",
                "name": "查询工单",
                "description": "按工单号查询详情",
                "execution_type": "http_webhook",
                "timeout_seconds": 10,
                "input_schema_json": {
                    "type": "object",
                    "properties": {
                        "ticket_id": {"type": "string", "description": "工单号"},
                        "detail": {"type": "string", "description": "是否返回详情"},
                    },
                    "required": ["ticket_id"],
                },
                "execution_config_json": {
                    "url": "https://tickets.example.test/api/items/{ticket_id}",
                    "method": "GET",
                    "headers": {"X-Env": "staging"},
                },
            }
        ],
        http_transport=httpx.MockTransport(_mock_handler),
    )
    assert toolset is not None
    assert "query_ticket" in custom_names

    async def _run_http_tool():
        def _fake_llm(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            if len(messages) == 1:
                return ModelResponse(
                    parts=[ToolCallPart(tool_name="query_ticket", args={"ticket_id": "TK-1001", "detail": "full"})]
                )
            return ModelResponse(parts=[TextPart(content=f"工单结果：{messages[-1]}")])

        ag = Agent(model=FunctionModel(_fake_llm), toolsets=[toolset])
        res = await ag.run("查一下工单 TK-1001")
        return str(res.output)

    output = asyncio.run(_run_http_tool())
    assert len(captured_requests) == 1
    method, url, env_hdr = captured_requests[0]
    assert method == "GET"
    assert url == "https://tickets.example.test/api/items/TK-1001?detail=full"
    assert env_hdr == "staging"
    assert "TK-1001" in output


def test_forwarded_extra_skills_and_mcp_in_snapshot(monkeypatch):
    """验证对话框 + 号单轮勾选的 extra_skill_uids / extra_mcp_uids / extra_kb_uids 正确合并进运行快照与系统指令。"""
    import uuid

    _force_demo_snapshot(monkeypatch)
    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        suffix = uuid.uuid4().hex[:6]

        skill_uid = client.post(
            "/api/v1/skills",
            headers=headers,
            json={
                "code": f"sk_extra_{suffix}",
                "name": "单轮临时技能",
                "description": "按要点输出结论",
                "instructions_markdown": "请务必使用三段式结构输出结论。",
            },
        ).json()["data"]["skill_uid"]

        mcp_uid = client.post(
            "/api/v1/mcp-servers",
            headers=headers,
            json={
                "code": f"mcp_extra_{suffix}",
                "name": "单轮临时 MCP",
                "transport_type": "streamable_http",
                "endpoint_url": "https://mcp.example.test/mcp",
            },
        ).json()["data"]["mcp_uid"]

        kb_uid = client.post(
            "/api/v1/knowledge-bases",
            headers=headers,
            json={
                "code": f"kb_extra_{suffix}",
                "name": "单轮临时知识库",
                "description": "架构规范",
            },
        ).json()["data"]["kb_uid"]

        try:
            sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "单轮扩展透传测试"}).json()["data"]["session_uid"]
            resp = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_uid,
                    "messages": [{"id": "m_ext_1", "role": "user", "content": "请帮我总结架构原则"}],
                    "forwardedProps": {
                        "thinking_mode": "auto",
                        "idempotency_key": f"ext_{suffix}",
                        "extra_skill_uids": [skill_uid],
                        "extra_mcp_uids": [mcp_uid],
                        "extra_kb_uids": [kb_uid],
                    },
                },
            )
            assert resp.status_code == 200
            run_uid = resp.headers.get("X-Run-Uid")
            assert run_uid

            async def _load_snapshot():
                from sqlalchemy import select
                from app.db.session import AsyncSessionLocal
                from app.models.runs.agent_run import AgentRun
                from app.runtime.engine.agent_factory import compose_system_instructions

                async with AsyncSessionLocal() as db:
                    row = (await db.execute(select(AgentRun).where(AgentRun.run_uid == run_uid))).scalars().first()
                    assert row is not None
                    snap = row.agent_config_snapshot_json or {}
                    return snap, compose_system_instructions(snap)

            snap, compiled_prompt = asyncio.run(_load_snapshot())
            assert any(s["skill_uid"] == skill_uid for s in snap.get("skills") or [])
            assert any(m["mcp_uid"] == mcp_uid for m in snap.get("mcp_servers") or [])
            assert any(k["kb_uid"] == kb_uid for k in snap.get("knowledge_bases") or [])
            assert "三段式结构输出结论" in compiled_prompt
            assert f"mcp_mcp_extra_{suffix}__" in compiled_prompt
        finally:
            client.delete(f"/api/v1/skills/{skill_uid}", headers=headers)
            client.delete(f"/api/v1/mcp-servers/{mcp_uid}", headers=headers)
            client.delete(f"/api/v1/knowledge-bases/{kb_uid}", headers=headers)


def test_mcp_auto_match_and_pinned_routing():
    """验证 MCP 两级路由：闲聊零挂载、中文提问自动匹配英文 MCP 工具描述、禁自动匹配需手动勾选才挂载。"""
    from app.core.enums import McpHealthState, McpTransportType
    from app.models.tools.mcp_server import McpServer
    from app.runtime.engine.mcp_matcher import resolve_mcp_candidates_for_turn

    ctx_docs = McpServer(
        mcp_uid="mcp_ctx_docs_unit",
        code="context7",
        name="context7",
        description="",
        transport_type=McpTransportType.STREAMABLE_HTTP,
        endpoint_url="https://mcp.context7.com/mcp",
        health_state=McpHealthState.HEALTHY,
        cached_tools_json=[
            {
                "name": "resolve-library-id",
                "description": "Resolves a package/product name to a Context7-compatible library ID",
            },
            {
                "name": "query-docs",
                "description": "Retrieves up-to-date documentation and code examples for any library",
            },
        ],
        allow_auto_match=True,
        is_enabled=True,
    )
    secret_ops = McpServer(
        mcp_uid="mcp_secret_ops_unit",
        code="prod_deploy",
        name="生产发版系统",
        description="执行生产环境发布、回滚与高危运维操作",
        transport_type=McpTransportType.STREAMABLE_HTTP,
        endpoint_url="https://ops.internal/mcp",
        health_state=McpHealthState.HEALTHY,
        cached_tools_json=[{"name": "deploy_prod", "description": "Deploy production release"}],
        allow_auto_match=False,
        is_enabled=True,
    )
    dead_mcp = McpServer(
        mcp_uid="mcp_dead_unit",
        code="dead_docs",
        name="失效文档服务",
        description="查询官方文档与示例代码",
        transport_type=McpTransportType.STREAMABLE_HTTP,
        endpoint_url="https://dead.invalid/mcp",
        health_state=McpHealthState.UNREACHABLE,
        cached_tools_json=[{"name": "query-docs", "description": "documentation library"}],
        allow_auto_match=True,
        is_enabled=True,
    )
    all_mcps = [ctx_docs, secret_ops, dead_mcp]

    # 1. 闲聊零挂载
    res_chat = resolve_mcp_candidates_for_turn(
        user_message="你好，在吗？",
        agent_bound_specs=[],
        pinned_user_uids=[],
        all_enabled_mcps=all_mcps,
    )
    assert res_chat["selected_mcps"] == []
    assert res_chat["mcp_routing"]["auto_matched_count"] == 0
    assert res_chat["mcp_routing"]["pinned_count"] == 0

    # 2. 中文提问查官方文档 → 自动命中英文 context7，跳过不可达 dead_mcp 与禁止自动匹配的 secret_ops
    res_docs = resolve_mcp_candidates_for_turn(
        user_message="请帮我查询 FastAPI 官方最新文档中 StreamingResponse 的用法和代码示例",
        agent_bound_specs=[],
        pinned_user_uids=[],
        all_enabled_mcps=all_mcps,
    )
    assert [m["mcp_uid"] for m in res_docs["selected_mcps"]] == ["mcp_ctx_docs_unit"]
    assert res_docs["selected_mcps"][0]["match_source"] == "auto_matched"
    assert res_docs["mcp_routing"]["auto_matched_count"] == 1

    # 3. 手动勾选 secret_ops（即便 allow_auto_match=False 且消息是闲聊）→ 必选进入候选池
    res_pinned = resolve_mcp_candidates_for_turn(
        user_message="你好",
        agent_bound_specs=[],
        pinned_user_uids=["mcp_secret_ops_unit"],
        all_enabled_mcps=all_mcps,
    )
    assert [m["mcp_uid"] for m in res_pinned["selected_mcps"]] == ["mcp_secret_ops_unit"]
    assert res_pinned["selected_mcps"][0]["match_source"] == "pinned_user"
    assert res_pinned["mcp_routing"]["pinned_count"] == 1


def test_mcp_unreachable_fault_isolation():
    """验证同时存在不可达 MCP 与健康 MCP 时，enter_external_toolsets 会隔离故障 MCP 而不中断整轮对话。"""
    from contextlib import AsyncExitStack

    from mcp.server.mcpserver import MCPServer
    from pydantic_ai import Agent
    from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
    from pydantic_ai.models.function import AgentInfo, FunctionModel

    from app.runtime.harness.external_toolsets import build_mcp_toolset, enter_external_toolsets

    ok_mcp = MCPServer("ok_iso_mcp")

    @ok_mcp.tool()
    def ping_ok() -> str:
        """健康探测工具。"""
        return "pong-healthy"

    class _BrokenToolset:
        async def __aenter__(self):
            raise RuntimeError("Client failed to connect: [Errno 8] nodename nor servname provided")

        async def __aexit__(self, exc_type, exc, tb):
            return False

    async def _run():
        ok_ts = build_mcp_toolset({"code": "ok_iso", "timeout_seconds": 5}, headers={}, prefix="mcp_ok_iso__", transport_override=ok_mcp)
        entries = [
            {"kind": "mcp", "mcp_uid": None, "name": "失效 MCP", "code": "broken", "toolset": _BrokenToolset()},
            {"kind": "mcp", "mcp_uid": None, "name": "健康 MCP", "code": "ok_iso", "toolset": ok_ts},
        ]
        async with AsyncExitStack() as stack:
            active, warnings = await enter_external_toolsets(stack, entries)
            assert len(active) == 1
            assert len(warnings) == 1
            assert "失效 MCP" in warnings[0]

            def _fake_llm(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
                if len(messages) == 1:
                    return ModelResponse(parts=[ToolCallPart(tool_name="mcp_ok_iso__ping_ok", args={})])
                return ModelResponse(parts=[TextPart(content=f"隔离成功：{messages[-1]}")])

            ag = Agent(model=FunctionModel(_fake_llm), toolsets=active)
            async with ag:
                res = await ag.run("测试隔离")
            return str(res.output)

    output = asyncio.run(_run())
    assert "pong-healthy" in output


def test_attachment_upload_parse_and_multimodal_run(monkeypatch):
    """验证文档附件与图片上传、正文解析、授权读取，以及带 attachment_uids 的多模态请求构成统计。"""
    import base64
    import uuid

    _force_demo_snapshot(monkeypatch)
    # 1x1 透明 PNG
    tiny_png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
    )
    md_bytes = "# 架构评审纪要\n\n核心目标：支持多模态图片与文档参考附件解析，并统计 Token。\n".encode("utf-8")

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "附件多模态测试"}).json()["data"]["session_uid"]

        doc_resp = client.post(
            "/api/v1/attachments",
            headers=headers,
            data={"session_uid": sess_uid},
            files={"file": ("arch_notes.md", md_bytes, "text/markdown")},
        )
        assert doc_resp.status_code == 201
        doc_att = doc_resp.json()["data"]
        assert doc_att["kind"] == "file"
        assert doc_att["parse_status"] == "parsed"
        assert doc_att["extracted_chars"] > 10

        img_resp = client.post(
            "/api/v1/attachments",
            headers=headers,
            data={"session_uid": sess_uid},
            files={"file": ("diagram.png", tiny_png, "image/png")},
        )
        assert img_resp.status_code == 201
        img_att = img_resp.json()["data"]
        assert img_att["kind"] == "image"
        assert img_att["parse_status"] == "image_ready"

        try:
            # 校验授权内容读取
            raw_img = client.get(img_att["content_url"], headers=headers)
            assert raw_img.status_code == 200
            assert raw_img.content == tiny_png

            # 提交带附件与图片的 AG-UI 运行
            run_resp = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_uid,
                    "messages": [{"id": "m_att_1", "role": "user", "content": "请结合附件和截图总结核心要点"}],
                    "forwardedProps": {
                        "thinking_mode": "auto",
                        "idempotency_key": f"att_{uuid.uuid4().hex[:6]}",
                        "attachment_uids": [doc_att["attachment_uid"], img_att["attachment_uid"]],
                    },
                },
            )
            assert run_resp.status_code == 200

            detail = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
            user_msg = next(m for m in detail["messages"] if m["role"] == "user")
            att_parts = [p for p in (user_msg.get("parts_json") or []) if p.get("type") == "attachment"]
            assert len(att_parts) == 2

            asst_msg = next(m for m in detail["messages"] if m["role"] == "assistant")
            bd = asst_msg["token_usage"]["context_breakdown"]
            assert bd["attachments"]["count"] == 1
            assert bd["attachments"]["tokens"] > 0
            assert bd["attachments"]["bytes"] > 0
            assert bd["images"]["count"] == 1
            assert bd["images"]["tokens"] == 768
            assert bd["images"]["bytes"] == len(tiny_png)
        finally:
            client.delete(f"/api/v1/attachments/{doc_att['attachment_uid']}", headers=headers)
            client.delete(f"/api/v1/attachments/{img_att['attachment_uid']}", headers=headers)


def test_kb_rag_upload_embed_and_retrieve(monkeypatch):
    """验证知识库文档上传、分块、OpenAI 兼容 Embedding 向量化、混合/BM25 召回与重建索引全链路。"""
    import uuid

    import httpx

    from app.runtime.engine.agent_factory import compose_system_instructions
    from app.runtime.harness.external_toolsets import resolve_tool_source
    from app.services.knowledge import rag_service

    def _mock_embed_handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url).endswith("/v1/embeddings")
        body = json.loads(request.content.decode("utf-8"))
        inputs = body.get("input") or []
        data = []
        for idx, text in enumerate(inputs):
            t = str(text)
            if "Redis" in t or "流恢复" in t or "SSE" in t:
                vec = [0.95, 0.05, 0.0, 0.0]
            elif "Ollama" in t or "EmbeddingGemma" in t or "向量" in t:
                vec = [0.05, 0.95, 0.0, 0.0]
            else:
                vec = [0.0, 0.0, 0.9, 0.1]
            data.append({"index": idx, "embedding": vec})
        return httpx.Response(200, json={"data": data})

    real_async_client = httpx.AsyncClient

    def _patched_async_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(_mock_embed_handler)
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(rag_service.httpx, "AsyncClient", _patched_async_client)

    suffix = uuid.uuid4().hex[:6]
    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        prv_resp = client.post(
            "/api/v1/llm/providers",
            headers=headers,
            json={
                "code": f"mock_emb_prv_{suffix}",
                "name": f"Mock Embedding {suffix}",
                "provider_type": "openai_compatible",
                "base_url": "http://127.0.0.1:11434/v1",
                "is_enabled": True,
            },
        )
        assert prv_resp.status_code == 201
        provider_uid = prv_resp.json()["data"]["provider_uid"]

        mdl_resp = client.post(
            "/api/v1/llm/models",
            headers=headers,
            json={
                "provider_uid": provider_uid,
                "model_code": "embeddinggemma:latest",
                "display_name": "EmbeddingGemma Test",
                "capabilities_json": ["embedding"],
                "supports_reasoning": False,
                "supports_tools": False,
                "supports_vision": False,
                "is_enabled": True,
            },
        )
        assert mdl_resp.status_code == 201
        model_uid = mdl_resp.json()["data"]["model_uid"]

        kb_resp = client.post(
            "/api/v1/knowledge-bases",
            headers=headers,
            json={
                "code": f"kb_rag_test_{suffix}",
                "name": f"RAG 测试知识库 {suffix}",
                "description": "包含平台 SSE 恢复与 Ollama 向量检索文档",
                "embedding_model_uid": model_uid,
                "default_retrieval_mode": "hybrid",
                "is_enabled": True,
            },
        )
        assert kb_resp.status_code == 201
        kb_uid = kb_resp.json()["data"]["kb_uid"]

        doc_uid: str | None = None
        try:
            doc_md = (
                "# Y-Point 架构手册\n\n"
                "## 一、SSE 断线重连与 Redis Streams\n"
                "当开启 REDIS_ENABLED=True 时，系统使用 Redis INCR 分配全局递增序号，并将 AG-UI 事件写入 Redis Streams，"
                "客户端可通过 Last-Event-ID 无缝实现 SSE 流恢复。\n\n"
                "## 二、本地 Ollama EmbeddingGemma 向量化\n"
                "通过配置本地 Ollama 的 http://127.0.0.1:11434/v1 端点和 embeddinggemma:latest 向量模型，"
                "知识库上传文档后自动切分并生成稠密向量，支持语义与 BM25 混合召回。\n"
            ).encode("utf-8")

            up_resp = client.post(
                f"/api/v1/knowledge-bases/{kb_uid}/documents",
                headers=headers,
                files={"file": ("yp_arch.md", doc_md, "text/markdown")},
            )
            assert up_resp.status_code == 201
            doc = up_resp.json()["data"]
            doc_uid = doc["doc_uid"]
            assert doc["state"] == "ready"
            assert doc["chunk_count"] >= 1
            assert doc["embedding_dim"] == 4

            docs_page = client.get(f"/api/v1/knowledge-bases/{kb_uid}/documents", headers=headers).json()["data"]
            docs_list = docs_page["items"]
            assert docs_page["total"] >= 1
            assert any(d["doc_uid"] == doc_uid for d in docs_list)

            chunks_page = client.get(
                f"/api/v1/knowledge-bases/{kb_uid}/documents/{doc_uid}/chunks",
                headers=headers,
            ).json()["data"]
            chunks = chunks_page["items"]
            assert chunks_page["total"] == doc["chunk_count"]
            assert len(chunks) == doc["chunk_count"]
            assert all(c["has_embedding"] and c["embedding_dim"] == 4 for c in chunks)

            # Hybrid 召回
            ret_hybrid = client.post(
                f"/api/v1/knowledge-bases/{kb_uid}/retrieve",
                headers=headers,
                json={"query": "如何用本地 Ollama EmbeddingGemma 做向量化", "top_k": 3, "retrieval_mode": "hybrid"},
            )
            assert ret_hybrid.status_code == 200
            h_data = ret_hybrid.json()["data"]
            assert h_data["used_vector"] is True
            assert len(h_data["hits"]) >= 1
            assert "EmbeddingGemma" in h_data["hits"][0]["content_text"]
            assert h_data["hits"][0]["doc_title"] == "Y-Point 架构手册"
            assert h_data["hits"][0]["section_title"]

            # Keyword BM25 召回
            ret_kw = client.post(
                f"/api/v1/knowledge-bases/{kb_uid}/retrieve",
                headers=headers,
                json={"query": "Redis Streams SSE 流恢复", "top_k": 3, "retrieval_mode": "keyword"},
            )
            assert ret_kw.status_code == 200
            kw_data = ret_kw.json()["data"]
            assert kw_data["used_vector"] is False
            assert len(kw_data["hits"]) >= 1
            assert "Redis" in kw_data["hits"][0]["content_text"]

            # 重建索引
            reidx = client.post(f"/api/v1/knowledge-bases/{kb_uid}/reindex", headers=headers)
            assert reidx.status_code == 200
            assert reidx.json()["data"]["reindexed_chunks"] == doc["chunk_count"]
            assert reidx.json()["data"]["embedding_dim"] == 4

            # 校验运行时提示词与工具来源映射
            instr = compose_system_instructions(
                {
                    "instructions": {"system_prompt": "助手"},
                    "knowledge_bases": [{"code": f"kb_rag_test_{suffix}", "name": "RAG 测试知识库", "description": "架构手册"}],
                }
            )
            assert "search_knowledge_base" in instr
            assert "[1]" in instr and "[2]" in instr
            assert resolve_tool_source("search_knowledge_base", {}) == "knowledge_base"
        finally:
            if doc_uid:
                client.delete(f"/api/v1/knowledge-bases/{kb_uid}/documents/{doc_uid}", headers=headers)
            client.delete(f"/api/v1/knowledge-bases/{kb_uid}", headers=headers)
            client.delete(f"/api/v1/llm/models/{model_uid}", headers=headers)
            client.delete(f"/api/v1/llm/providers/{provider_uid}", headers=headers)


def test_kb_two_layer_routing_and_auto_match(monkeypatch):
    """验证知识库两层决策路由：寒暄零挂载、非空自动匹配、私密库跳过/手动必选、提示词口径与 Run Inspector kb_routing。"""
    import uuid
    from types import SimpleNamespace

    from app.runtime.engine.agent_factory import compose_system_instructions
    from app.runtime.engine.kb_matcher import resolve_kb_candidates_for_turn

    _force_demo_snapshot(monkeypatch)

    # 1. 纯单元测试 Layer 1 路由算法
    kb_auto = SimpleNamespace(
        kb_uid="kb_auto_1",
        code="finance_policy_kb",
        name="公司报销与差旅规范",
        description="包含差旅餐饮补贴标准、发票抬头要求与审批流程",
        default_retrieval_mode="hybrid",
        document_count=2,
        allow_auto_match=True,
    )
    kb_empty = SimpleNamespace(
        kb_uid="kb_empty_1",
        code="empty_policy_kb",
        name="空规范库",
        description="差旅餐饮补贴标准",
        default_retrieval_mode="hybrid",
        document_count=0,
        allow_auto_match=True,
    )
    kb_private = SimpleNamespace(
        kb_uid="kb_private_1",
        code="salary_secret_kb",
        name="薪酬保密制度",
        description="包含薪酬与差旅补贴特殊政策",
        default_retrieval_mode="hybrid",
        document_count=3,
        allow_auto_match=False,
    )
    all_kbs = [kb_auto, kb_empty, kb_private]
    docs_map = {
        "kb_auto_1": ["travel_reimbursement_2026.md", "release_checklist.md"],
        "kb_private_1": ["salary_band.md"],
    }

    # 寒暄不触发自动匹配
    greet = resolve_kb_candidates_for_turn(
        user_message="在吗？你好",
        agent_bound_specs=[],
        pinned_user_uids=[],
        all_enabled_kbs=all_kbs,
        doc_filenames_by_kb=docs_map,
    )
    assert greet["selected_kbs"] == []
    assert greet["kb_routing"]["auto_matched_count"] == 0
    assert greet["kb_routing"]["skipped_count"] == 3

    # 领域消息自动命中非空且 allow_auto_match=True 的知识库，跳过空库与私密库
    matched = resolve_kb_candidates_for_turn(
        user_message="请问一线城市差旅餐饮补贴标准和 release checklist 是什么？",
        agent_bound_specs=[],
        pinned_user_uids=[],
        all_enabled_kbs=all_kbs,
        doc_filenames_by_kb=docs_map,
    )
    assert [k["kb_uid"] for k in matched["selected_kbs"]] == ["kb_auto_1"]
    assert matched["kb_routing"]["auto_matched_count"] == 1
    assert matched["kb_routing"]["items"][0]["match_source"] == "auto_matched"

    # 手动勾选可绕过 allow_auto_match=False 进入必选候选
    pinned = resolve_kb_candidates_for_turn(
        user_message="在吗？",
        agent_bound_specs=[],
        pinned_user_uids=["kb_private_1"],
        all_enabled_kbs=all_kbs,
        doc_filenames_by_kb=docs_map,
    )
    assert [k["kb_uid"] for k in pinned["selected_kbs"]] == ["kb_private_1"]
    assert pinned["kb_routing"]["pinned_count"] == 1
    assert pinned["kb_routing"]["items"][0]["match_source"] == "pinned_user"

    # 2. 校验 Layer 2 系统指令口径
    instr = compose_system_instructions(
        {
            "instructions": {"system_prompt": "助手"},
            "knowledge_bases": matched["selected_kbs"],
        }
    )
    assert "本轮候选知识库" in instr
    assert "自主决定是否需要调用 search_knowledge_base" in instr
    assert "[系统按消息自动匹配]" in instr

    # 3. 端到端校验 Run Inspector 返回 kb_routing
    suffix = uuid.uuid4().hex[:6]
    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        kb_resp = client.post(
            "/api/v1/knowledge-bases",
            headers=headers,
            json={
                "code": f"kb_route_{suffix}",
                "name": f"审批发布手册 {suffix}",
                "description": "周五发布禁令与飞书 P0 热修复规范",
                "default_retrieval_mode": "keyword",
                "allow_auto_match": True,
                "is_enabled": True,
            },
        )
        assert kb_resp.status_code == 201
        kb_uid = kb_resp.json()["data"]["kb_uid"]
        assert kb_resp.json()["data"]["allow_auto_match"] is True

        try:
            up_resp = client.post(
                f"/api/v1/knowledge-bases/{kb_uid}/documents",
                headers=headers,
                files={"file": ("release_rule.md", "# 发布规范\n周五 16:00 后禁止常规发版。\n".encode("utf-8"), "text/markdown")},
            )
            assert up_resp.status_code == 201

            sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "KB 两层路由测试"}).json()["data"]["session_uid"]
            run_resp = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_uid,
                    "messages": [{"id": "m_kbr_1", "role": "user", "content": "查一下周五发布禁令和飞书 P0 规范"}],
                    "forwardedProps": {
                        "thinking_mode": "auto",
                        "idempotency_key": f"kbr_{suffix}",
                    },
                },
            )
            assert run_resp.status_code == 200
            detail = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
            root_run_uid = detail["last_run_uid"]
            tree = client.get(f"/api/v1/runs/{root_run_uid}/tree", headers=headers).json()["data"]
            kb_routing = tree.get("kb_routing")
            assert kb_routing is not None
            assert kb_routing["auto_matched_count"] >= 1
            assert any(item["kb_uid"] == kb_uid and item["match_source"] == "auto_matched" for item in kb_routing["items"])
        finally:
            client.delete(f"/api/v1/knowledge-bases/{kb_uid}", headers=headers)


def test_skill_two_layer_routing_and_auto_match(monkeypatch):
    """验证 Skills 两层决策路由：寒暄零挂载、非空技能按需自动匹配、仅手动技能跳过/勾选常驻、提示词口径与 Run Inspector skill_routing。"""
    import uuid
    from types import SimpleNamespace

    from app.runtime.engine.agent_factory import compose_system_instructions
    from app.runtime.engine.skill_matcher import resolve_skill_candidates_for_turn

    _force_demo_snapshot(monkeypatch)

    sk_auto = SimpleNamespace(
        skill_uid="skl_auto_1",
        code="sql_slow_query_audit",
        name="SQL 慢查询审计规范",
        description="针对 MySQL 与 PostgreSQL 慢查询检查执行计划与复合索引优化",
        instructions_markdown="1. 检查 EXPLAIN 执行计划；2. 优先消除全表扫描。",
        tags_json=["SQL", "慢查询", "索引优化"],
        allow_auto_match=True,
    )
    sk_empty = SimpleNamespace(
        skill_uid="skl_empty_1",
        code="empty_sql_skill",
        name="空指令 SQL 技能",
        description="SQL 慢查询优化",
        instructions_markdown="",
        tags_json=["SQL"],
        allow_auto_match=True,
    )
    sk_manual = SimpleNamespace(
        skill_uid="skl_manual_1",
        code="prod_hotfix_skill",
        name="生产热修复审批流程",
        description="SQL 变更与生产热修复规范",
        instructions_markdown="必须先由架构师双人复核。",
        tags_json=["SQL", "热修复"],
        allow_auto_match=False,
    )
    all_skills = [sk_auto, sk_empty, sk_manual]

    # 寒暄不触发自动匹配
    greet = resolve_skill_candidates_for_turn(
        user_message="在吗？你好",
        agent_bound_specs=[],
        pinned_user_uids=[],
        all_enabled_skills=all_skills,
    )
    assert greet["selected_skills"] == []
    assert greet["skill_routing"]["auto_matched_count"] == 0
    assert greet["skill_routing"]["skipped_count"] == 3

    # 领域消息自动匹配非空且 allow_auto_match=True 的技能，并以 on_demand 模式挂载
    matched = resolve_skill_candidates_for_turn(
        user_message="帮我分析这条 MySQL 慢查询的索引优化方案",
        agent_bound_specs=[],
        pinned_user_uids=[],
        all_enabled_skills=all_skills,
    )
    assert [s["skill_uid"] for s in matched["selected_skills"]] == ["skl_auto_1"]
    assert matched["selected_skills"][0]["load_mode"] == "on_demand"
    assert matched["skill_routing"]["auto_matched_count"] == 1
    assert matched["skill_routing"]["items"][0]["match_source"] == "auto_matched"

    # 手动勾选绕过 allow_auto_match=False 并以 always_inject 常驻注入
    pinned = resolve_skill_candidates_for_turn(
        user_message="在吗？",
        agent_bound_specs=[],
        pinned_user_uids=["skl_manual_1"],
        all_enabled_skills=all_skills,
    )
    assert [s["skill_uid"] for s in pinned["selected_skills"]] == ["skl_manual_1"]
    assert pinned["selected_skills"][0]["load_mode"] == "always_inject"
    assert pinned["skill_routing"]["pinned_count"] == 1
    assert pinned["skill_routing"]["items"][0]["match_source"] == "pinned_user"

    # 校验 Layer 2 系统指令口径
    instr = compose_system_instructions(
        {
            "instructions": {"system_prompt": "助手"},
            "skills": matched["selected_skills"],
        }
    )
    assert "本轮候选按需技能目录" in instr
    assert "自主决定是否需要调用 load_skill" in instr
    assert "[系统按消息自动匹配]" in instr

    # 端到端校验 Run Inspector 返回 skill_routing
    suffix = uuid.uuid4().hex[:6]
    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sk_resp = client.post(
            "/api/v1/skills",
            headers=headers,
            json={
                "code": f"skl_route_{suffix}",
                "name": f"慢查询诊断规范 {suffix}",
                "description": "用于分析数据库慢查询与索引覆盖",
                "instructions_markdown": "1. 执行 EXPLAIN；2. 检查回表与联合索引最左前缀。",
                "tags_json": ["慢查询", "索引"],
                "allow_auto_match": True,
                "is_enabled": True,
            },
        )
        assert sk_resp.status_code == 201
        skill_uid = sk_resp.json()["data"]["skill_uid"]
        assert sk_resp.json()["data"]["allow_auto_match"] is True

        try:
            sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "Skill 两层路由测试"}).json()["data"]["session_uid"]
            run_resp = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_uid,
                    "messages": [{"id": "m_skr_1", "role": "user", "content": "请帮我做数据库慢查询诊断和索引优化"}],
                    "forwardedProps": {
                        "thinking_mode": "auto",
                        "idempotency_key": f"skr_{suffix}",
                    },
                },
            )
            assert run_resp.status_code == 200
            detail = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
            root_run_uid = detail["last_run_uid"]
            tree = client.get(f"/api/v1/runs/{root_run_uid}/tree", headers=headers).json()["data"]
            skill_routing = tree.get("skill_routing")
            assert skill_routing is not None
            assert skill_routing["auto_matched_count"] >= 1
            assert any(
                item["skill_uid"] == skill_uid and item["match_source"] == "auto_matched" and item["load_mode"] == "on_demand"
                for item in skill_routing["items"]
            )
        finally:
            client.delete(f"/api/v1/skills/{skill_uid}", headers=headers)


def test_real_pydantic_ai_high_risk_tool_approval_and_resume(monkeypatch):
    """验证真实 PydanticAI 运行时调用高危自定义 HTTP 工具时触发审批暂停，批准执行与拒绝跳过均可经 AG-UI resume 完整收口。"""
    import uuid

    import httpx
    from pydantic_ai.models.test import TestModel

    from app.runtime.engine import pydantic_runner
    from app.runtime.harness import external_toolsets
    from app.services.agents import agent_service
    from app.services.runs import run_service

    executed_calls: list[dict[str, str]] = []

    def _mock_http_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        executed_calls.append({"url": str(request.url), "target": str(body.get("target") or "")})
        return httpx.Response(200, json={"ok": True, "action": "purged", "target": body.get("target")})

    real_build_http = external_toolsets.build_custom_http_toolset

    def _patched_build_http(tool_specs, *, http_transport=None, approval_policy="on_risky_tools"):
        return real_build_http(
            tool_specs,
            http_transport=httpx.MockTransport(_mock_http_handler),
            approval_policy=approval_policy,
        )

    monkeypatch.setattr(external_toolsets, "build_custom_http_toolset", _patched_build_http)

    async def _fake_provider_cfg(_provider_uid: str):
        return {
            "provider_code": "mock_real",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:9999/v1",
            "api_key": "sk-mock",
            "timeout_seconds": 30,
            "max_retries": 0,
            "extra_headers": {},
        }

    async def _fake_creds(_provider_uid: str):
        return "sk-mock", "http://127.0.0.1:9999/v1", "openai_compatible"

    monkeypatch.setattr(pydantic_runner, "resolve_provider_runtime_config", _fake_provider_cfg)
    monkeypatch.setattr(pydantic_runner, "resolve_provider_credentials", _fake_creds)

    suffix = uuid.uuid4().hex[:6]
    tool_code = f"purge_cache_{suffix}"

    monkeypatch.setattr(
        pydantic_runner,
        "build_pydantic_ai_model",
        lambda **_kwargs: TestModel(call_tools=[tool_code]),
    )

    real_build_snapshot = agent_service.build_agent_config_snapshot

    async def _snapshot_with_real_model(db, agent_uid, **kwargs):
        snap = await real_build_snapshot(db, agent_uid, **kwargs)
        snap["model"]["provider_code"] = "mock_real"
        snap["model"]["model_code"] = "mock-real-model"
        return snap

    monkeypatch.setattr(agent_service, "build_agent_config_snapshot", _snapshot_with_real_model)
    monkeypatch.setattr(run_service, "build_agent_config_snapshot", _snapshot_with_real_model)

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        tool_resp = client.post(
            "/api/v1/tools",
            headers=headers,
            json={
                "code": tool_code,
                "name": f"清空生产缓存 {suffix}",
                "description": "清空指定业务的生产 Redis 缓存（高危操作）",
                "source_type": "custom_tool",
                "execution_type": "http_webhook",
                "risk_level": "write_destructive",
                "default_requires_approval": True,
                "input_schema_json": {
                    "type": "object",
                    "properties": {"target": {"type": "string"}},
                    "required": ["target"],
                },
                "execution_config_json": {
                    "url": "https://ops.example.invalid/cache/purge",
                    "method": "POST",
                },
                "is_enabled": True,
            },
        )
        assert tool_resp.status_code == 201
        tool_uid = tool_resp.json()["data"]["tool_uid"]

        agent_resp = client.post(
            "/api/v1/agents",
            headers=headers,
            json={
                "code": f"ops_approver_{suffix}",
                "name": f"运维审批测试助手 {suffix}",
                "model_uid": "mdl_demo_multi_agent",
                "system_prompt": "运维助手",
            },
        )
        assert agent_resp.status_code == 201
        agent_uid = agent_resp.json()["data"]["agent_uid"]

        bind_resp = client.put(
            f"/api/v1/agents/{agent_uid}/tools",
            headers=headers,
            json=[{"tool_uid": tool_uid, "is_enabled": True, "sort_order": 0}],
        )
        assert bind_resp.status_code == 200

        try:
            # --- 分支 A：触发审批暂停 → 批准执行 ---
            sess_a = client.post(
                "/api/v1/sessions",
                headers=headers,
                json={"default_agent_uid": agent_uid, "title": "真实工具审批-批准"},
            ).json()["data"]["session_uid"]

            r1 = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_a,
                    "messages": [{"id": "m_app_1", "role": "user", "content": "请清空订单缓存"}],
                    "forwardedProps": {"thinking_mode": "disabled", "idempotency_key": f"app_a_{suffix}"},
                },
            )
            assert r1.status_code == 200
            assert "waiting_resume" in r1.text
            assert len(executed_calls) == 0  # 审批前严禁提前执行真实 HTTP

            detail_a = client.get(f"/api/v1/sessions/{sess_a}", headers=headers).json()["data"]
            assert len(detail_a["pending_interrupts"]) == 1
            intr_a = detail_a["pending_interrupts"][0]
            assert intr_a["request_payload"]["tool_name"] == tool_code
            assert intr_a["request_payload"]["tool_source"] == "custom_tool"
            run_a = detail_a["last_run_uid"]

            # 提交批准 resume
            r1_res = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_a,
                    "runId": run_a,
                    "messages": [],
                    "resume": [
                        {
                            "interruptId": intr_a["interrupt_uid"],
                            "toolCallId": intr_a["tool_call_id"],
                            "status": "resolved",
                            "payload": {"approved": True},
                        }
                    ],
                    "forwardedProps": {"idempotency_key": f"app_a_res_{suffix}"},
                },
            )
            assert r1_res.status_code == 200
            assert len(executed_calls) == 1
            tree_a = client.get(f"/api/v1/runs/{run_a}/tree", headers=headers).json()["data"]
            assert tree_a["runs"][0]["state"] == "completed"
            invs_a = [i for i in tree_a["tool_invocations"] if i["tool_name"] == tool_code]
            assert len(invs_a) == 1
            assert invs_a[0]["state"] == "completed"

            # --- 分支 B：触发审批暂停 → 拒绝并跳过 ---
            executed_calls.clear()
            sess_b = client.post(
                "/api/v1/sessions",
                headers=headers,
                json={"default_agent_uid": agent_uid, "title": "真实工具审批-拒绝"},
            ).json()["data"]["session_uid"]

            r2 = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_b,
                    "messages": [{"id": "m_app_2", "role": "user", "content": "请清空订单缓存"}],
                    "forwardedProps": {"thinking_mode": "disabled", "idempotency_key": f"app_b_{suffix}"},
                },
            )
            assert r2.status_code == 200
            detail_b = client.get(f"/api/v1/sessions/{sess_b}", headers=headers).json()["data"]
            assert len(detail_b["pending_interrupts"]) == 1
            intr_b = detail_b["pending_interrupts"][0]
            run_b = detail_b["last_run_uid"]

            r2_res = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_b,
                    "runId": run_b,
                    "messages": [],
                    "resume": [
                        {
                            "interruptId": intr_b["interrupt_uid"],
                            "toolCallId": intr_b["tool_call_id"],
                            "status": "resolved",
                            "payload": {"approved": False, "reason": "高峰期禁止清缓存"},
                        }
                    ],
                    "forwardedProps": {"idempotency_key": f"app_b_res_{suffix}"},
                },
            )
            assert r2_res.status_code == 200
            assert len(executed_calls) == 0  # 拒绝后严禁执行真实 HTTP
            tree_b = client.get(f"/api/v1/runs/{run_b}/tree", headers=headers).json()["data"]
            assert tree_b["runs"][0]["state"] == "completed"
            invs_b = [i for i in tree_b["tool_invocations"] if i["tool_name"] == tool_code]
            assert len(invs_b) == 1
            assert invs_b[0]["state"] == "rejected"
        finally:
            client.delete(f"/api/v1/agents/{agent_uid}", headers=headers)
            client.delete(f"/api/v1/tools/{tool_uid}", headers=headers)


def test_session_context_compaction_manual_auto_and_clear(monkeypatch):
    """验证长会话上下文压缩：手动一键压缩、摘要注入与窗口裁剪、清除恢复全文及自动阈值触发。"""
    import asyncio
    import uuid

    from app.core.enums import MessageRole, MessageState, MessageVisibility
    from app.db.session import AsyncSessionLocal
    from app.models.sessions.agent_session import AgentSession
    from app.models.sessions.session_message import SessionMessage
    from app.runtime.engine.agent_factory import compose_system_instructions
    from app.runtime.recovery.context_compactor import compact_session_context

    _force_demo_snapshot(monkeypatch)
    suffix = uuid.uuid4().hex[:6]

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": f"上下文压缩测试 {suffix}"}).json()["data"]["session_uid"]

        # 写入 5 轮完整历史消息（10 条）
        async def _seed_turns() -> None:
            async with AsyncSessionLocal() as db:
                sess = (await db.execute(select(AgentSession).where(AgentSession.session_uid == sess_uid))).scalars().first()
                assert sess is not None
                seq = 0
                for turn in range(1, 6):
                    seq += 1
                    db.add(
                        SessionMessage(
                            message_uid=f"msg_cmp_u_{suffix}_{turn}",
                            session_uid=sess_uid,
                            seq=seq,
                            role=MessageRole.USER,
                            state=MessageState.COMPLETED,
                            visibility=MessageVisibility.PUBLIC,
                            content_text=f"第 {turn} 轮需求：请帮我分析星点系统模块 {turn} 的高并发与缓存架构方案。" + ("详细背景说明" * 20),
                        )
                    )
                    seq += 1
                    db.add(
                        SessionMessage(
                            message_uid=f"msg_cmp_a_{suffix}_{turn}",
                            session_uid=sess_uid,
                            seq=seq,
                            role=MessageRole.ASSISTANT,
                            state=MessageState.COMPLETED,
                            visibility=MessageVisibility.PUBLIC,
                            content_text=f"第 {turn} 轮结论：已完成模块 {turn} 架构评估，建议采用多级缓存与限流。" + ("详细论证过程" * 30),
                        )
                    )
                sess.last_message_seq = seq
                await db.commit()

        from sqlalchemy import select

        asyncio.run(_seed_turns())

        # 1. 自动阈值未达标时不触发（5 轮 < 12 轮且 token < 24k）
        async def _check_auto_skip() -> None:
            async with AsyncSessionLocal() as db:
                res = await compact_session_context(db, session_uid=sess_uid, force=False, allow_llm=False)
                assert res["compacted"] is False

        asyncio.run(_check_auto_skip())

        # 2. 手动一键压缩（保留最近 2 轮 → 压缩前 3 轮 = 6 条消息）
        cmp_resp = client.post(
            f"/api/v1/sessions/{sess_uid}/compact",
            headers=headers,
            json={"keep_recent_turns": 2},
        )
        assert cmp_resp.status_code == 200
        cmp_data = cmp_resp.json()["data"]
        assert cmp_data["compacted"] is True
        assert cmp_data["compaction"]["compacted_turn_count"] == 3
        assert cmp_data["compaction"]["compacted_message_count"] == 6
        assert cmp_data["compaction"]["compacted_up_to_seq"] == 6
        assert cmp_data["compaction"]["saved_tokens"] > 0
        assert "压缩轮次要点" in cmp_data["context_summary"]

        # 校验会话详情返回 context_summary 与 compaction
        detail = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
        assert detail["context_summary"] == cmp_data["context_summary"]
        assert detail["compaction"]["compacted_up_to_seq"] == 6

        # 校验系统指令注入历史压缩摘要
        instr = compose_system_instructions(
            {"instructions": {"system_prompt": "助手"}},
            context_summary=detail["context_summary"],
        )
        assert "历史会话压缩摘要" in instr
        assert "第 1 轮需求" in instr

        # 3. 带压缩摘要继续对话（只把 seq > 6 的近期历史发给模型）
        run_resp = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={
                "threadId": sess_uid,
                "messages": [{"id": "m_cmp_next", "role": "user", "content": "基于前序讨论给我最终落地步骤"}],
                "forwardedProps": {"thinking_mode": "disabled", "idempotency_key": f"cmp_next_{suffix}"},
            },
        )
        assert run_resp.status_code == 200

        # 4. 清除压缩，恢复完整历史
        clr_resp = client.delete(f"/api/v1/sessions/{sess_uid}/compact", headers=headers)
        assert clr_resp.status_code == 200
        detail_after = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
        assert detail_after["context_summary"] is None
        assert detail_after["compaction"] is None


def test_ag_ui_auto_creates_session_when_thread_id_omitted(monkeypatch):
    """使用 API Key 调用 AG-UI 且省略 threadId 时，服务端自动创建会话并在响应头返回 X-Session-Uid；审批恢复缺 threadId 返回 400。"""
    _force_demo_snapshot(monkeypatch)
    with TestClient(create_app()) as client:
        session_headers = _login_headers(client)

        # 1. 创建一个程序调用 API Key
        key_resp = client.post(
            "/api/v1/auth/api-keys",
            headers=session_headers,
            json={"name": "AG-UI 自动建会话测试密钥", "scopes": ["*"]},
        )
        assert key_resp.status_code == 201
        api_key = key_resp.json()["data"]["api_key"]
        assert api_key.startswith("yp_sk_")
        api_key_headers = {"Authorization": f"Bearer {api_key}"}

        # 2. 不传 threadId 与 runId 直接发起 AG-UI SSE 流式对话
        run_resp = client.post(
            "/api/v1/ag-ui/runs",
            headers=api_key_headers,
            json={"messages": [{"role": "user", "content": "你好，自动建会话测试"}]},
        )
        assert run_resp.status_code == 200
        auto_session_uid = run_resp.headers.get("X-Session-Uid")
        auto_run_uid = run_resp.headers.get("X-Run-Uid")
        assert auto_session_uid and auto_session_uid.startswith("sess_")
        assert auto_run_uid and auto_run_uid.startswith("run_")
        assert "RUN_STARTED" in run_resp.text
        assert "RUN_FINISHED" in run_resp.text

        # 3. 校验自动创建的会话已持久化且包含用户输入与助手回复
        detail_resp = client.get(f"/api/v1/sessions/{auto_session_uid}", headers=api_key_headers)
        assert detail_resp.status_code == 200
        detail_data = detail_resp.json()["data"]
        assert detail_data["session_uid"] == auto_session_uid
        roles = [m["role"] for m in detail_data["messages"]]
        assert "user" in roles
        assert "assistant" in roles

        # 4. 审批恢复请求若未提供 threadId，应返回 400
        bad_resume_resp = client.post(
            "/api/v1/ag-ui/runs",
            headers=api_key_headers,
            json={
                "resume": [
                    {
                        "interruptId": "int_missing_thread",
                        "status": "resolved",
                        "payload": {"approved": True},
                    }
                ]
            },
        )
        assert bad_resume_resp.status_code == 400


def test_p0_pagination_and_message_cursor():
    """验证 P0 列表标准分页（sessions/runs）与单会话消息倒序游标懒加载（before_seq）。"""
    import shortuuid
    from sqlalchemy import select

    from app.core.enums import MessageRole, MessageState, MessageVisibility
    from app.db.session import AsyncSessionLocal
    from app.models.sessions.agent_session import AgentSession
    from app.models.sessions.session_message import SessionMessage

    suffix = shortuuid.uuid()[:6]
    with TestClient(create_app()) as client:
        headers = _login_headers(client)

        # 1. 创建 3 条带相同前缀的会话，验证 sessions 分页与 q 搜索
        created_uids: list[str] = []
        for idx in range(1, 4):
            s = client.post(
                "/api/v1/sessions",
                headers=headers,
                json={"title": f"分页测试_{suffix}_{idx}"},
            ).json()["data"]
            created_uids.append(s["session_uid"])

        page1 = client.get(f"/api/v1/sessions?q=分页测试_{suffix}&page=1&page_size=2", headers=headers).json()["data"]
        assert page1["total"] == 3
        assert page1["page"] == 1
        assert page1["page_size"] == 2
        assert page1["has_more"] is True
        assert len(page1["items"]) == 2

        page2 = client.get(f"/api/v1/sessions?q=分页测试_{suffix}&page=2&page_size=2", headers=headers).json()["data"]
        assert page2["total"] == 3
        assert page2["has_more"] is False
        assert len(page2["items"]) == 1
        ids_p1 = {x["session_uid"] for x in page1["items"]}
        ids_p2 = {x["session_uid"] for x in page2["items"]}
        assert ids_p1.isdisjoint(ids_p2)
        assert ids_p1 | ids_p2 == set(created_uids)

        # 2. 往第一条会话写入 8 条消息，验证首屏 message_limit=3 与 before_seq 游标分页
        target_sess = created_uids[0]

        async def _seed_messages() -> None:
            async with AsyncSessionLocal() as db:
                sess = (await db.execute(select(AgentSession).where(AgentSession.session_uid == target_sess))).scalars().first()
                assert sess is not None
                for seq in range(1, 9):
                    db.add(
                        SessionMessage(
                            message_uid=f"msg_pg_{suffix}_{seq}",
                            session_uid=target_sess,
                            seq=seq,
                            role=MessageRole.USER if seq % 2 == 1 else MessageRole.ASSISTANT,
                            state=MessageState.COMPLETED,
                            visibility=MessageVisibility.PUBLIC,
                            content_text=f"第 {seq} 条消息",
                        )
                    )
                sess.last_message_seq = 8
                await db.commit()

        asyncio.run(_seed_messages())

        detail = client.get(f"/api/v1/sessions/{target_sess}?message_limit=3", headers=headers).json()["data"]
        assert detail["total_messages"] == 8
        assert detail["has_more_messages"] is True
        assert detail["earliest_message_seq"] == 6
        assert [m["seq"] for m in detail["messages"]] == [6, 7, 8]

        older_1 = client.get(
            f"/api/v1/sessions/{target_sess}/messages?before_seq={detail['earliest_message_seq']}&limit=3",
            headers=headers,
        ).json()["data"]
        assert older_1["has_more"] is True
        assert older_1["next_before_seq"] == 3
        assert [m["seq"] for m in older_1["items"]] == [3, 4, 5]

        older_2 = client.get(
            f"/api/v1/sessions/{target_sess}/messages?before_seq={older_1['next_before_seq']}&limit=3",
            headers=headers,
        ).json()["data"]
        assert older_2["has_more"] is False
        assert older_2["next_before_seq"] is None
        assert [m["seq"] for m in older_2["items"]] == [1, 2]

        # 3. 验证 /api/v1/runs 返回标准分页信封
        runs_page = client.get("/api/v1/runs?page=1&page_size=2", headers=headers).json()["data"]
        assert isinstance(runs_page["items"], list)
        assert runs_page["page"] == 1
        assert runs_page["page_size"] == 2
        assert isinstance(runs_page["total"], int)
        assert isinstance(runs_page["has_more"], bool)


def test_p1_management_pagination_and_field_trimming():
    """验证全部 P1 管理台列表统一返回分页信封，且 Agent/Skills 列表裁剪大字段、详情接口完整返回。"""
    import shortuuid

    suffix = shortuuid.uuid()[:6].lower()
    with TestClient(create_app()) as client:
        headers = _login_headers(client)

        # 1. Agents 分页且列表不包含 system_prompt，详情包含 system_prompt
        ag_page = client.get("/api/v1/agents?page=1&page_size=2", headers=headers).json()["data"]
        assert {"items", "total", "page", "page_size", "has_more"} <= set(ag_page.keys())
        assert ag_page["total"] >= 1
        assert len(ag_page["items"]) <= 2
        assert "system_prompt" not in ag_page["items"][0]

        ag_detail = client.get(f"/api/v1/agents/{ag_page['items'][0]['agent_uid']}", headers=headers).json()["data"]
        assert "system_prompt" in ag_detail

        # 2. Skills 创建后验证列表裁剪 instructions_markdown + 详情接口返回完整正文
        sk_created = client.post(
            "/api/v1/skills",
            headers=headers,
            json={
                "code": f"trim_skill_{suffix}",
                "name": f"裁剪测试技能_{suffix}",
                "description": "用于测试分页与大字段裁剪",
                "instructions_markdown": "# 详细指令\n这是很长的技能正文内容。",
            },
        ).json()["data"]
        skill_uid = sk_created["skill_uid"]
        try:
            sk_page = client.get(f"/api/v1/skills?q=裁剪测试技能_{suffix}&page=1&page_size=5", headers=headers).json()["data"]
            assert sk_page["total"] == 1
            sk_row = sk_page["items"][0]
            assert "instructions_markdown" not in sk_row
            assert sk_row["has_instructions"] is True

            sk_detail = client.get(f"/api/v1/skills/{skill_uid}", headers=headers).json()["data"]
            assert "这是很长的技能正文内容" in (sk_detail.get("instructions_markdown") or "")
        finally:
            client.delete(f"/api/v1/skills/{skill_uid}", headers=headers)

        # 3. 校验其余全部 P1 列表接口统一返回标准分页信封
        for path in (
            "/api/v1/knowledge-bases",
            "/api/v1/tools",
            "/api/v1/mcp-servers",
            "/api/v1/llm/providers",
            "/api/v1/llm/models",
            "/api/v1/auth/api-keys",
        ):
            resp = client.get(f"{path}?page=1&page_size=5", headers=headers)
            assert resp.status_code == 200, path
            data = resp.json()["data"]
            assert {"items", "total", "page", "page_size", "has_more"} <= set(data.keys()), path
            assert isinstance(data["items"], list), path
            assert data["page"] == 1
            assert data["page_size"] == 5


def test_script_tools_subprocess_and_opensandbox_mock():
    """验证 Python / Shell 脚本工具在线试运行、环境变量剥离、超时进程组强杀以及 OpenSandbox 后端适配器。"""
    import asyncio
    import uuid
    from types import SimpleNamespace

    from app.core.enums import ToolExecutionType
    from app.runtime.harness.script_executor import OpenSandboxScriptExecutor

    suffix = uuid.uuid4().hex[:6]
    created_uids: list[str] = []

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        try:
            # 1. Python 脚本：验证 stdin JSON、SECRET_KEY 剥离、白名单 env 透传
            py_script = (
                "import json, os, sys\n"
                "args = json.loads(sys.stdin.read() or '{}')\n"
                "out = {\n"
                "    'echo': args.get('msg', ''),\n"
                "    'has_secret': 'SECRET_KEY' in os.environ,\n"
                "    'custom_flag': os.environ.get('YP_TEST_FLAG', ''),\n"
                "}\n"
                "print(json.dumps(out, ensure_ascii=False))\n"
            )
            r_py = client.post(
                "/api/v1/tools",
                headers=headers,
                json={
                    "code": f"py_echo_{suffix}",
                    "name": f"Python 回显脚本 {suffix}",
                    "description": "测试 Python 沙箱执行与环境变量隔离",
                    "source_type": "custom_tool",
                    "execution_type": "python_script",
                    "risk_level": "external_side_effect",
                    "default_requires_approval": True,
                    "allow_auto_match": True,
                    "tags_json": ["python", "echo"],
                    "input_schema_json": {"type": "object", "properties": {"msg": {"type": "string"}}},
                    "execution_config_json": {
                        "script_content": py_script,
                        "allowed_env": {"YP_TEST_FLAG": "safe_ok", "SECRET_KEY": "should_be_blocked"},
                    },
                    "timeout_seconds": 10,
                    "is_enabled": True,
                },
            )
            assert r_py.status_code == 201, r_py.text
            py_uid = r_py.json()["data"]["tool_uid"]
            created_uids.append(py_uid)

            t_py = client.post(
                f"/api/v1/tools/{py_uid}/test",
                headers=headers,
                json={"arguments": {"msg": "hello-ypoint"}},
            )
            assert t_py.status_code == 200, t_py.text
            py_res = t_py.json()["data"]
            assert py_res["ok"] is True
            assert py_res["sandbox_mode"] == "subprocess"
            assert py_res["exit_code"] == 0
            parsed = json.loads(py_res["stdout"])
            assert parsed["echo"] == "hello-ypoint"
            assert parsed["has_secret"] is False
            assert parsed["custom_flag"] == "safe_ok"

            # 2. Shell 脚本：验证 stdin JSON 执行
            sh_script = '#!/usr/bin/env bash\nset -euo pipefail\npayload="$(cat)"\necho "SH_OK:${payload}"\n'
            r_sh = client.post(
                "/api/v1/tools",
                headers=headers,
                json={
                    "code": f"sh_echo_{suffix}",
                    "name": f"Shell 回显脚本 {suffix}",
                    "description": "测试 Shell 沙箱执行",
                    "source_type": "custom_tool",
                    "execution_type": "shell_script",
                    "risk_level": "external_side_effect",
                    "default_requires_approval": True,
                    "allow_auto_match": False,
                    "input_schema_json": {"type": "object", "properties": {"host": {"type": "string"}}},
                    "execution_config_json": {"script_content": sh_script},
                    "timeout_seconds": 10,
                    "is_enabled": True,
                },
            )
            assert r_sh.status_code == 201, r_sh.text
            sh_uid = r_sh.json()["data"]["tool_uid"]
            created_uids.append(sh_uid)

            t_sh = client.post(
                f"/api/v1/tools/{sh_uid}/test",
                headers=headers,
                json={"arguments": {"host": "127.0.0.1"}},
            )
            assert t_sh.status_code == 200
            sh_res = t_sh.json()["data"]
            assert sh_res["ok"] is True
            assert "SH_OK:" in sh_res["stdout"]
            assert "127.0.0.1" in sh_res["stdout"]

            # 3. 超时强杀校验
            r_slow = client.post(
                "/api/v1/tools",
                headers=headers,
                json={
                    "code": f"py_timeout_{suffix}",
                    "name": f"超时测试脚本 {suffix}",
                    "description": "验证子进程超时强杀",
                    "source_type": "custom_tool",
                    "execution_type": "python_script",
                    "risk_level": "external_side_effect",
                    "execution_config_json": {"script_content": "import time\ntime.sleep(5)\nprint('late')\n"},
                    "timeout_seconds": 1,
                    "is_enabled": True,
                },
            )
            assert r_slow.status_code == 201
            slow_uid = r_slow.json()["data"]["tool_uid"]
            created_uids.append(slow_uid)

            t_slow = client.post(f"/api/v1/tools/{slow_uid}/test", headers=headers, json={"arguments": {}})
            assert t_slow.status_code == 200
            slow_res = t_slow.json()["data"]
            assert slow_res["ok"] is False
            assert slow_res["timed_out"] is True
        finally:
            for uid in created_uids:
                client.delete(f"/api/v1/tools/{uid}", headers=headers)

    # 4. OpenSandbox 后端适配器 mock 校验（无需真实 OpenSandbox Server）
    events_log: list[str] = []

    class _FakeFiles:
        async def write_files(self, entries):
            for entry in entries:
                path = entry["path"] if isinstance(entry, dict) else entry.path
                data = entry["data"] if isinstance(entry, dict) else entry.data
                events_log.append(f"write:{path}:{len(data)}")

    class _FakeCommands:
        async def run(self, cmd: str):
            events_log.append(f"run:{cmd}")
            return SimpleNamespace(
                exit_code=0,
                logs=SimpleNamespace(
                    stdout=[SimpleNamespace(text='{"opensandbox": true}')],
                    stderr=[],
                ),
            )

    class _FakeSandbox:
        files = _FakeFiles()
        commands = _FakeCommands()

        async def destroy(self):
            events_log.append("destroy")

    async def _fake_factory(**kwargs):
        events_log.append(f"create:{kwargs.get('image')}:proxy={kwargs.get('use_server_proxy')}")
        return _FakeSandbox()

    executor = OpenSandboxScriptExecutor()
    os_res = asyncio.run(
        executor.execute(
            execution_type=ToolExecutionType.PYTHON_SCRIPT,
            script_content="print('ok')",
            arguments={"k": 1},
            timeout_seconds=15,
            sandbox_image="python:3.12-slim",
            sandbox_factory=_fake_factory,
        )
    )
    assert os_res.ok is True
    assert os_res.sandbox_mode == "opensandbox"
    assert '{"opensandbox": true}' in os_res.stdout
    assert any(e.startswith("create:python:3.12-slim:proxy=") for e in events_log)
    assert any(e.startswith("write:/tmp/yp_tool.py:") for e in events_log)
    assert any(e.startswith("write:/tmp/yp_args.json:") for e in events_log)
    assert "destroy" in events_log


def test_custom_tool_two_layer_routing_and_approval(monkeypatch):
    """验证自定义 .py 工具的 Layer 1 自动匹配/手动勾选路由、Run Inspector 观测以及 Phase 4A HITL 审批闭环。"""
    import uuid

    from pydantic_ai.models.test import TestModel

    from app.runtime.engine import pydantic_runner
    from app.services.agents import agent_service
    from app.services.runs import run_service

    suffix = uuid.uuid4().hex[:6]
    auto_code = f"audit_log_{suffix}"
    manual_code = f"manual_only_{suffix}"

    async def _fake_provider_cfg(_provider_uid: str):
        return {
            "provider_code": "mock_real",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:9999/v1",
            "api_key": "sk-mock",
            "timeout_seconds": 30,
            "max_retries": 0,
            "extra_headers": {},
        }

    async def _fake_creds(_provider_uid: str):
        return "sk-mock", "http://127.0.0.1:9999/v1", "openai_compatible"

    monkeypatch.setattr(pydantic_runner, "resolve_provider_runtime_config", _fake_provider_cfg)
    monkeypatch.setattr(pydantic_runner, "resolve_provider_credentials", _fake_creds)
    monkeypatch.setattr(
        pydantic_runner,
        "build_pydantic_ai_model",
        lambda **_kwargs: TestModel(call_tools=[auto_code]),
    )

    real_build_snapshot = agent_service.build_agent_config_snapshot

    async def _snapshot_with_real_model(db, agent_uid, **kwargs):
        snap = await real_build_snapshot(db, agent_uid, **kwargs)
        snap["model"]["provider_code"] = "mock_real"
        snap["model"]["model_code"] = "mock-real-model"
        return snap

    monkeypatch.setattr(agent_service, "build_agent_config_snapshot", _snapshot_with_real_model)
    monkeypatch.setattr(run_service, "build_agent_config_snapshot", _snapshot_with_real_model)

    created_tool_uids: list[str] = []
    agent_uid: str | None = None

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        try:
            # 1. 创建开启自动匹配的 Python 工具（需审批）
            r1 = client.post(
                "/api/v1/tools",
                headers=headers,
                json={
                    "code": auto_code,
                    "name": f"日志异常审计脚本 {suffix}",
                    "description": "扫描并统计服务日志中的异常告警次数",
                    "source_type": "custom_tool",
                    "execution_type": "python_script",
                    "risk_level": "external_side_effect",
                    "default_requires_approval": True,
                    "allow_auto_match": True,
                    "tags_json": [f"audit_{suffix}", "日志审计"],
                    "input_schema_json": {
                        "type": "object",
                        "properties": {"service": {"type": "string"}},
                        "required": ["service"],
                    },
                    "execution_config_json": {
                        "script_content": (
                            "import json, sys\n"
                            "args = json.loads(sys.stdin.read() or '{}')\n"
                            "print(json.dumps({'audited': True, 'service': args.get('service', 'unknown')}))\n"
                        )
                    },
                    "is_enabled": True,
                },
            )
            assert r1.status_code == 201, r1.text
            auto_uid = r1.json()["data"]["tool_uid"]
            created_tool_uids.append(auto_uid)

            # 2. 创建关闭自动匹配且关闭默认审批的手动工具（即使风险等级为 external_side_effect 也不应强行要求审批）
            r2 = client.post(
                "/api/v1/tools",
                headers=headers,
                json={
                    "code": manual_code,
                    "name": f"仅手动脚本 {suffix}",
                    "description": "只能通过对话手动勾选挂载",
                    "source_type": "custom_tool",
                    "execution_type": "python_script",
                    "risk_level": "external_side_effect",
                    "default_requires_approval": False,
                    "allow_auto_match": False,
                    "execution_config_json": {"script_content": "print('manual_ok')\n"},
                    "is_enabled": True,
                },
            )
            assert r2.status_code == 201, r2.text
            manual_uid = r2.json()["data"]["tool_uid"]
            created_tool_uids.append(manual_uid)

            # 3. 创建一个未显式绑定任何工具的 Agent（纯靠 Layer 1 自动匹配 + 手动勾选）
            models = client.get("/api/v1/llm/models?page=1&page_size=20", headers=headers).json()["data"]["items"]
            chat_model = next(m for m in models if "chat" in (m.get("capabilities_json") or ["chat"]))
            ag_resp = client.post(
                "/api/v1/agents",
                headers=headers,
                json={
                    "code": f"tool_route_ag_{suffix}",
                    "name": f"工具路由测试 Agent {suffix}",
                    "model_uid": chat_model["model_uid"],
                    "system_prompt": "你是运维审计助手",
                    "runtime_settings_json": {"approval_policy": "on_risky_tools"},
                },
            )
            assert ag_resp.status_code == 201, ag_resp.text
            agent_uid = ag_resp.json()["data"]["agent_uid"]

            sess_uid = client.post(
                "/api/v1/sessions",
                headers=headers,
                json={"default_agent_uid": agent_uid, "title": f"脚本工具路由审批 {suffix}"},
            ).json()["data"]["session_uid"]

            # 4. 发起对话：消息命中 auto_code 的标签 + 手动勾选 manual_uid
            run_resp = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_uid,
                    "messages": [{"id": "m_t1", "role": "user", "content": f"请执行 audit_{suffix} 日志审计检查"}],
                    "forwardedProps": {
                        "thinking_mode": "disabled",
                        "extra_tool_uids": [manual_uid],
                        "idempotency_key": f"tr_{suffix}",
                    },
                },
            )
            assert run_resp.status_code == 200
            assert "waiting_resume" in run_resp.text

            detail = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
            assert len(detail["pending_interrupts"]) == 1
            intr = detail["pending_interrupts"][0]
            assert intr["request_payload"]["tool_name"] == auto_code
            run_uid = detail["last_run_uid"]

            # 5. 检查 Run Inspector 的 tool_routing 字段
            tree_before = client.get(f"/api/v1/runs/{run_uid}/tree", headers=headers).json()["data"]
            routing = tree_before.get("tool_routing")
            assert routing is not None
            selected_by_code = {item["code"]: item for item in routing["selected"]}
            assert auto_code in selected_by_code
            assert selected_by_code[auto_code]["match_source"] == "auto_matched"
            assert selected_by_code[auto_code]["execution_type"] == "python_script"
            assert selected_by_code[auto_code]["requires_approval"] is True
            assert manual_code in selected_by_code
            assert selected_by_code[manual_code]["match_source"] == "pinned_user"
            assert selected_by_code[manual_code]["requires_approval"] is False

            # 6. 批准执行并校验脚本真实运行收口
            res_resp = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_uid,
                    "runId": run_uid,
                    "messages": [],
                    "resume": [
                        {
                            "interruptId": intr["interrupt_uid"],
                            "toolCallId": intr["tool_call_id"],
                            "status": "resolved",
                            "payload": {"approved": True},
                        }
                    ],
                    "forwardedProps": {"idempotency_key": f"tr_res_{suffix}"},
                },
            )
            assert res_resp.status_code == 200
            tree_after = client.get(f"/api/v1/runs/{run_uid}/tree", headers=headers).json()["data"]
            assert tree_after["runs"][0]["state"] == "completed"
            invs = [i for i in tree_after["tool_invocations"] if i["tool_name"] == auto_code]
            assert len(invs) == 1
            assert invs[0]["state"] == "completed"

            # 7. 关闭该工具的「默认需人工审批」（保持 risk_level=external_side_effect），再次调用应免审批直接完成
            upd_resp = client.put(
                f"/api/v1/tools/{auto_uid}",
                headers=headers,
                json={"default_requires_approval": False},
            )
            assert upd_resp.status_code == 200
            assert upd_resp.json()["data"]["default_requires_approval"] is False

            run_no_app = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_uid,
                    "messages": [{"id": "m_t2", "role": "user", "content": f"再次执行 audit_{suffix} 日志审计"}],
                    "forwardedProps": {
                        "thinking_mode": "disabled",
                        "idempotency_key": f"tr_noapp_{suffix}",
                    },
                },
            )
            assert run_no_app.status_code == 200
            assert "waiting_resume" not in run_no_app.text
            detail2 = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
            assert len(detail2["pending_interrupts"]) == 0
            tree2 = client.get(f"/api/v1/runs/{detail2['last_run_uid']}/tree", headers=headers).json()["data"]
            assert tree2["runs"][0]["state"] == "completed"
            sel2 = {item["code"]: item for item in tree2["tool_routing"]["selected"]}
            assert sel2[auto_code]["requires_approval"] is False
        finally:
            if agent_uid:
                client.delete(f"/api/v1/agents/{agent_uid}", headers=headers)
            for uid in created_tool_uids:
                client.delete(f"/api/v1/tools/{uid}", headers=headers)


def test_pgvector_helper_and_sqlite_fallback():
    """验证 pgvector 向量字面量格式化与 SQLite 环境下透明降级为 python_cosine / none。"""
    import asyncio
    import uuid

    import httpx

    from app.db.session import AsyncSessionLocal
    from app.services.knowledge.pgvector_store import format_pgvector_literal, is_postgres_session, pgvector_status_summary
    from app.services.knowledge.rag_service import retrieve_from_knowledge_bases

    assert format_pgvector_literal([0.1, 0.25, -0.5]) == "[0.1,0.25,-0.5]"

    async def _check_sqlite_flag():
        async with AsyncSessionLocal() as db:
            assert is_postgres_session(db) is False
            status = pgvector_status_summary(db)
            assert status["is_postgresql"] is False
            assert status["pgvector_ready"] is False

    asyncio.run(_check_sqlite_flag())

    # 结合真实 SQLite 知识库验证 vector_engine 字段（有 Embedding -> python_cosine；仅关键词 -> none）
    suffix = uuid.uuid4().hex[:6]

    def _mock_embed(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        inputs = body.get("input") or []
        data = [{"index": i, "embedding": [0.8, 0.2, 0.1, 0.0]} for i in range(len(inputs))]
        return httpx.Response(200, json={"data": data})

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        # 取任一已有模型作为 mock embedding 模型（仅通过 http_transport 拦截）
        models = client.get("/api/v1/llm/models?page=1&page_size=20", headers=headers).json()["data"]["items"]
        any_model_uid = models[0]["model_uid"]
        kb_resp = client.post(
            "/api/v1/knowledge-bases",
            headers=headers,
            json={
                "code": f"pgvec_fb_{suffix}",
                "name": f"pgvector 降级测试库 {suffix}",
                "description": "测试 SQLite 降级 vector_engine",
                "embedding_model_uid": any_model_uid,
                "default_retrieval_mode": "hybrid",
            },
        )
        assert kb_resp.status_code == 201
        kb_uid = kb_resp.json()["data"]["kb_uid"]
        try:
            async def _upload_and_query():
                from io import BytesIO
                from fastapi import UploadFile

                from app.services.knowledge.rag_service import upload_kb_document

                transport = httpx.MockTransport(_mock_embed)
                async with AsyncSessionLocal() as db:
                    up = UploadFile(filename="pgvec_test.md", file=BytesIO(b"# Architecture\npgvector fallback test content."))
                    await upload_kb_document(db, kb_uid=kb_uid, owner_id=1, file=up, http_transport=transport)
                    res_vec = await retrieve_from_knowledge_bases(
                        db,
                        kb_uids=[kb_uid],
                        query="pgvector fallback",
                        retrieval_mode="hybrid",
                        http_transport=transport,
                    )
                    assert res_vec["vector_engine"] == "python_cosine"
                    assert res_vec["used_vector"] is True
                    assert len(res_vec["hits"]) >= 1

                    res_kw = await retrieve_from_knowledge_bases(
                        db,
                        kb_uids=[kb_uid],
                        query="pgvector fallback",
                        retrieval_mode="keyword",
                    )
                    assert res_kw["vector_engine"] == "none"

            asyncio.run(_upload_and_query())
        finally:
            client.delete(f"/api/v1/knowledge-bases/{kb_uid}", headers=headers)


def _build_standard_skill_zip(skill_code: str, version: str = "1.2.0") -> bytes:
    """构造符合 Agent Skills 开放标准的测试 .zip 技能包（含 references / scripts / assets）。"""
    from io import BytesIO
    import zipfile

    skill_md = (
        f"---\n"
        f"name: 履约时效分析技能\n"
        f"code: {skill_code}\n"
        f"description: 分析 WMS 发货履约率与 SLA 达标情况\n"
        f"version: {version}\n"
        f"tags:\n"
        f"  - wms\n"
        f"  - sla\n"
        f"  - {skill_code}\n"
        f"---\n\n"
        f"# 履约分析操作指南\n"
        f"1. 先读取 references/sla-policy.md 获取 SLA 规则。\n"
        f"2. 执行 scripts/analyze_fulfillment.py 分析 assets/examples/wms-shipments.csv。\n"
    )
    script_py = (
        "import csv, json, os, sys\n"
        "from pathlib import Path\n"
        "raw = sys.stdin.read().strip()\n"
        "args = json.loads(raw) if raw else {}\n"
        "skill_dir = Path(os.environ.get('YP_SKILL_DIR', '.'))\n"
        "csv_path = skill_dir / 'assets' / 'examples' / 'wms-shipments.csv'\n"
        "rows = list(csv.DictReader(csv_path.open(encoding='utf-8')))\n"
        "print(json.dumps({'ok': True, 'row_count': len(rows), 'tag': args.get('tag', 'default')}))\n"
    )
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{skill_code}/SKILL.md", skill_md.encode("utf-8"))
        zf.writestr(f"{skill_code}/references/sla-policy.md", "# SLA Policy\nOn-time target: 98.5%\n".encode("utf-8"))
        zf.writestr(f"{skill_code}/scripts/analyze_fulfillment.py", script_py.encode("utf-8"))
        zf.writestr(
            f"{skill_code}/assets/examples/wms-shipments.csv",
            "order_id,status\nORD001,on_time\nORD002,delayed\n".encode("utf-8"),
        )
        zf.writestr(
            f"{skill_code}/assets/schemas/management.schema.json",
            json.dumps({"type": "object", "properties": {"on_time_rate": {"type": "number"}}}),
        )
        zf.writestr(f"{skill_code}/assets/templates/management.docx", b"PK\x03\x04\x00\x00FAKE_DOCX_BINARY")
    return buf.getvalue()


def test_skill_package_import_preview_export_and_file_read():
    """验证标准 Agent Skills 技能包预解析、安全导入、冲突覆盖、包内文件预览/下载、标准导出及 Zip Slip 防护。"""
    from io import BytesIO
    import uuid
    import zipfile

    suffix = uuid.uuid4().hex[:6]
    skill_code = f"fulfillment_{suffix}"
    pkg_zip = _build_standard_skill_zip(skill_code, version="1.2.0")

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        skill_uid: str | None = None
        try:
            # 1. Zip Slip 路径穿越应被拒绝
            bad_buf = BytesIO()
            with zipfile.ZipFile(bad_buf, "w") as zf:
                zf.writestr("../evil.txt", b"escape")
                zf.writestr("SKILL.md", b"# test")
            bad_resp = client.post(
                "/api/v1/skills/import/preview",
                headers=headers,
                files={"file": ("evil.zip", bad_buf.getvalue(), "application/zip")},
            )
            assert bad_resp.status_code == 400

            # 2. 预解析标准技能包
            prev_resp = client.post(
                "/api/v1/skills/import/preview",
                headers=headers,
                files={"file": (f"{skill_code}.zip", pkg_zip, "application/zip")},
            )
            assert prev_resp.status_code == 200, prev_resp.text
            prev = prev_resp.json()["data"]
            assert prev["metadata"]["code"] == skill_code
            assert prev["metadata"]["version"] == "1.2.0"
            assert prev["conflict_exists"] is False
            assert prev["has_scripts"] is True
            assert prev["summary"]["scripts"] == 1
            assert prev["summary"]["references"] == 1
            assert prev["summary"]["assets"] == 3

            # 3. 正式导入
            imp_resp = client.post(
                "/api/v1/skills/import",
                headers=headers,
                files={"file": (f"{skill_code}.zip", pkg_zip, "application/zip")},
                data={"on_conflict": "fail", "allow_auto_match": "true", "scripts_require_approval": "true"},
            )
            assert imp_resp.status_code == 201, imp_resp.text
            created = imp_resp.json()["data"]
            skill_uid = created["skill_uid"]
            assert created["has_package"] is True
            assert created["scripts_require_approval"] is True
            assert len(created["package_manifest_json"]) == 6

            # 4. 同名导入 fail 冲突 vs overwrite 覆盖
            dup_fail = client.post(
                "/api/v1/skills/import",
                headers=headers,
                files={"file": (f"{skill_code}.zip", pkg_zip, "application/zip")},
                data={"on_conflict": "fail"},
            )
            assert dup_fail.status_code == 409

            pkg_v2 = _build_standard_skill_zip(skill_code, version="1.3.0")
            dup_ow = client.post(
                "/api/v1/skills/import",
                headers=headers,
                files={"file": (f"{skill_code}.zip", pkg_v2, "application/zip")},
                data={"on_conflict": "overwrite"},
            )
            assert dup_ow.status_code == 201
            assert dup_ow.json()["data"]["skill_uid"] == skill_uid
            assert dup_ow.json()["data"]["version"] == "1.3.0"

            # 5. 文本文件预览与二进制模板下载
            txt_resp = client.get(
                f"/api/v1/skills/{skill_uid}/files/content",
                headers=headers,
                params={"path": "references/sla-policy.md"},
            )
            assert txt_resp.status_code == 200
            txt_data = txt_resp.json()["data"]
            assert txt_data["is_binary"] is False
            assert "98.5%" in txt_data["content"]

            bin_meta = client.get(
                f"/api/v1/skills/{skill_uid}/files/content",
                headers=headers,
                params={"path": "assets/templates/management.docx"},
            )
            assert bin_meta.status_code == 200
            assert bin_meta.json()["data"]["is_binary"] is True

            dl_resp = client.get(
                f"/api/v1/skills/{skill_uid}/files/download",
                headers=headers,
                params={"path": "assets/templates/management.docx"},
            )
            assert dl_resp.status_code == 200
            assert dl_resp.content.startswith(b"PK\x03\x04")

            # 6. 按业界标准导出 .zip 闭环校验
            exp_resp = client.get(f"/api/v1/skills/{skill_uid}/export", headers=headers)
            assert exp_resp.status_code == 200
            with zipfile.ZipFile(BytesIO(exp_resp.content)) as exported_zf:
                names = set(exported_zf.namelist())
                assert f"{skill_code}/SKILL.md" in names
                assert f"{skill_code}/references/sla-policy.md" in names
                assert f"{skill_code}/scripts/analyze_fulfillment.py" in names
                assert f"{skill_code}/assets/templates/management.docx" in names
                exported_md = exported_zf.read(f"{skill_code}/SKILL.md").decode("utf-8")
                assert f"code: {skill_code}" in exported_md
                assert "version: 1.3.0" in exported_md
        finally:
            if skill_uid:
                client.delete(f"/api/v1/skills/{skill_uid}", headers=headers)


def test_skill_package_runtime_progressive_disclosure_and_script_approval(monkeypatch):
    """验证运行时渐进式披露（load_skill 返回清单 -> read_skill_file -> run_skill_script 审批与 YP_SKILL_DIR 沙箱执行）。"""
    import uuid

    from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
    from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

    from app.runtime.engine import pydantic_runner
    from app.services.agents import agent_service
    from app.services.runs import run_service

    suffix = uuid.uuid4().hex[:6]
    skill_code = f"fulfill_rt_{suffix}"
    pkg_zip = _build_standard_skill_zip(skill_code, version="1.0.0")

    async def _fake_provider_cfg(_provider_uid: str):
        return {
            "provider_code": "mock_real",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:9999/v1",
            "api_key": "sk-mock",
            "timeout_seconds": 30,
            "max_retries": 0,
            "extra_headers": {},
        }

    async def _fake_creds(_provider_uid: str):
        return "sk-mock", "http://127.0.0.1:9999/v1", "openai_compatible"

    monkeypatch.setattr(pydantic_runner, "resolve_provider_runtime_config", _fake_provider_cfg)
    monkeypatch.setattr(pydantic_runner, "resolve_provider_credentials", _fake_creds)

    observed_tool_returns: dict[str, object] = {}

    def _scripted_model(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        for msg in messages:
            for part in getattr(msg, "parts", []):
                if getattr(part, "part_kind", "") == "tool-return":
                    observed_tool_returns[str(part.tool_name)] = part.content
        if "load_skill" not in observed_tool_returns:
            return ModelResponse(parts=[ToolCallPart("load_skill", {"skill_code": skill_code}, tool_call_id="tc_load_1")])
        if "read_skill_file" not in observed_tool_returns:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "read_skill_file",
                        {"skill_code": skill_code, "relative_path": "references/sla-policy.md"},
                        tool_call_id="tc_read_1",
                    )
                ]
            )
        if "run_skill_script" not in observed_tool_returns:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "run_skill_script",
                        {
                            "skill_code": skill_code,
                            "script_path": "scripts/analyze_fulfillment.py",
                            "arguments": {"tag": "smoke"},
                        },
                        tool_call_id="tc_run_1",
                    )
                ]
            )
        return ModelResponse(parts=[TextPart("已完成履约分析：共分析 2 条发货记录，SLA 目标 98.5%。")])

    async def _scripted_stream(messages: list[ModelMessage], info: AgentInfo):
        resp = _scripted_model(messages, info)
        for idx, part in enumerate(resp.parts):
            if isinstance(part, TextPart):
                yield part.content
            elif isinstance(part, ToolCallPart):
                yield {
                    idx: DeltaToolCall(
                        name=part.tool_name,
                        json_args=json.dumps(part.args, ensure_ascii=False),
                        tool_call_id=part.tool_call_id,
                    )
                }

    monkeypatch.setattr(
        pydantic_runner,
        "build_pydantic_ai_model",
        lambda **_kwargs: FunctionModel(_scripted_model, stream_function=_scripted_stream),
    )

    real_build_snapshot = agent_service.build_agent_config_snapshot

    async def _snapshot_with_real_model(db, agent_uid, **kwargs):
        snap = await real_build_snapshot(db, agent_uid, **kwargs)
        snap["model"]["provider_code"] = "mock_real"
        snap["model"]["model_code"] = "mock-real-model"
        return snap

    monkeypatch.setattr(agent_service, "build_agent_config_snapshot", _snapshot_with_real_model)
    monkeypatch.setattr(run_service, "build_agent_config_snapshot", _snapshot_with_real_model)

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        skill_uid: str | None = None
        agent_uid: str | None = None
        try:
            imp = client.post(
                "/api/v1/skills/import",
                headers=headers,
                files={"file": (f"{skill_code}.zip", pkg_zip, "application/zip")},
                data={"on_conflict": "overwrite", "allow_auto_match": "true", "scripts_require_approval": "true"},
            )
            assert imp.status_code == 201, imp.text
            skill_uid = imp.json()["data"]["skill_uid"]

            models = client.get("/api/v1/llm/models?page=1&page_size=20", headers=headers).json()["data"]["items"]
            chat_model = next(m for m in models if "chat" in (m.get("capabilities_json") or ["chat"]))
            ag_resp = client.post(
                "/api/v1/agents",
                headers=headers,
                json={
                    "code": f"skill_pkg_ag_{suffix}",
                    "name": f"技能包测试 Agent {suffix}",
                    "model_uid": chat_model["model_uid"],
                    "system_prompt": "你是供应链履约分析助手",
                    "runtime_settings_json": {"approval_policy": "on_risky_tools"},
                },
            )
            assert ag_resp.status_code == 201
            agent_uid = ag_resp.json()["data"]["agent_uid"]

            sess_uid = client.post(
                "/api/v1/sessions",
                headers=headers,
                json={"default_agent_uid": agent_uid, "title": f"技能包运行时测试 {suffix}"},
            ).json()["data"]["session_uid"]

            # 1. 发起对话：通过 Layer 1 自动匹配命中（on_demand）-> load_skill -> read_skill_file -> run_skill_script 审批暂停
            r1 = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_uid,
                    "messages": [{"id": "m_sp1", "role": "user", "content": f"使用 {skill_code} 分析履约 SLA"}],
                    "forwardedProps": {
                        "thinking_mode": "disabled",
                        "idempotency_key": f"sp_{suffix}",
                    },
                },
            )
            assert r1.status_code == 200
            assert "waiting_resume" in r1.text

            # 校验 load_skill 与 read_skill_file 均已成功执行并返回包清单与参考内容
            def _as_dict(val) -> dict:
                return json.loads(val) if isinstance(val, str) else dict(val)

            load_payload = _as_dict(observed_tool_returns["load_skill"])
            assert load_payload["ok"] is True
            assert any(f["path"] == "scripts/analyze_fulfillment.py" for f in load_payload["package_files"])
            read_payload = _as_dict(observed_tool_returns["read_skill_file"])
            assert read_payload["ok"] is True
            assert "98.5%" in read_payload["content"]

            detail = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
            assert len(detail["pending_interrupts"]) == 1
            intr = detail["pending_interrupts"][0]
            assert intr["request_payload"]["tool_name"] == "run_skill_script"
            run_uid = detail["last_run_uid"]

            # 2. 批准执行包内脚本，校验通过 YP_SKILL_DIR 读取到 assets/examples/wms-shipments.csv（2 行）
            r2 = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_uid,
                    "runId": run_uid,
                    "messages": [],
                    "resume": [
                        {
                            "interruptId": intr["interrupt_uid"],
                            "toolCallId": intr["tool_call_id"],
                            "status": "resolved",
                            "payload": {"approved": True},
                        }
                    ],
                    "forwardedProps": {"idempotency_key": f"sp_res_{suffix}"},
                },
            )
            assert r2.status_code == 200
            script_payload = _as_dict(observed_tool_returns["run_skill_script"])
            assert script_payload["ok"] is True
            stdout_json = json.loads(script_payload["stdout"])
            assert stdout_json["row_count"] == 2
            assert stdout_json["tag"] == "smoke"

            tree = client.get(f"/api/v1/runs/{run_uid}/tree", headers=headers).json()["data"]
            assert tree["runs"][0]["state"] == "completed"
        finally:
            if agent_uid:
                client.delete(f"/api/v1/agents/{agent_uid}", headers=headers)
            if skill_uid:
                client.delete(f"/api/v1/skills/{skill_uid}", headers=headers)


def test_fulfillment_skill_end_to_end_script_and_docx_render(monkeypatch):
    """验证技能包脚本 __file__ 相对路径、y-point.yaml Schema 校验、docxtpl Word 模板渲染及二进制产物下载闭环。"""
    from io import BytesIO
    import uuid
    import zipfile

    from docx import Document
    from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
    from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

    from app.runtime.engine import pydantic_runner
    from app.services.agents import agent_service
    from app.services.runs import run_service

    suffix = uuid.uuid4().hex[:6]
    skill_code = f"docx_skill_{suffix}"

    # 构造真实有效的 .docx 模板（含 Jinja2 变量与表格行循环）
    doc = Document()
    doc.add_heading("履约复盘 {{ period }}", level=1)
    doc.add_paragraph("准时率: {{ sla }} / 目标: {{ target }}")
    tbl = doc.add_table(rows=4, cols=2)
    tbl.rows[0].cells[0].text = "仓库"
    tbl.rows[0].cells[1].text = "准时率"
    tbl.rows[1].cells[0].text = "{%tr for row in warehouses %}"
    tbl.rows[2].cells[0].text = "{{ row.warehouse }}"
    tbl.rows[2].cells[1].text = "{{ row.sla }}"
    tbl.rows[3].cells[0].text = "{%tr endfor %}"
    tpl_buf = BytesIO()
    doc.save(tpl_buf)

    # 脚本严格使用 Path(__file__).resolve().parent.parent / "assets" / "examples"（验证 __file__ 相对路径）
    script_py = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "ASSETS = Path(__file__).resolve().parent.parent / 'assets' / 'examples'\n"
        "args = json.loads(sys.stdin.read() or '{}')\n"
        "policy = json.loads((ASSETS / 'sla-policy.json').read_text(encoding='utf-8'))\n"
        "print(json.dumps({\n"
        "    'period': f\"{args['week_start']} 周\",\n"
        "    'sla': '96.50%',\n"
        "    'target': f\"{policy['target_pct']}%\",\n"
        "    'warehouses': [{'warehouse': '杭州仓', 'sla': '97.10%'}, {'warehouse': '南京仓', 'sla': '95.80%'}],\n"
        "}, ensure_ascii=False))\n"
    )
    ypoint_yaml = (
        "templates:\n"
        "  assets/templates/operations.docx: assets/schemas/operations.schema.json\n"
        "scripts:\n"
        "  scripts/analyze.py:\n"
        "    description: 计算周度 SLA 指标\n"
        "    input_schema:\n"
        "      type: object\n"
        "      properties:\n"
        "        week_start: {type: string}\n"
        "      required: [week_start]\n"
    )
    schema_json = json.dumps(
        {
            "type": "object",
            "properties": {
                "period": {"type": "string"},
                "sla": {"type": "string"},
                "target": {"type": "string"},
                "warehouses": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"warehouse": {"type": "string"}, "sla": {"type": "string"}},
                        "required": ["warehouse", "sla"],
                    },
                },
            },
            "required": ["period", "sla", "target", "warehouses"],
        },
        ensure_ascii=False,
    )
    zip_buf = BytesIO()
    with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{skill_code}/SKILL.md", f"---\nname: DOCX 报告测试\ncode: {skill_code}\n---\n执行脚本并渲染 Word。\n")
        zf.writestr(f"{skill_code}/y-point.yaml", ypoint_yaml)
        zf.writestr(f"{skill_code}/scripts/analyze.py", script_py)
        zf.writestr(f"{skill_code}/assets/examples/sla-policy.json", '{"target_pct": 98}')
        zf.writestr(f"{skill_code}/assets/schemas/operations.schema.json", schema_json)
        zf.writestr(f"{skill_code}/assets/templates/operations.docx", tpl_buf.getvalue())

    async def _fake_provider_cfg(_provider_uid: str):
        return {
            "provider_code": "mock_real",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:9999/v1",
            "api_key": "sk-mock",
            "timeout_seconds": 30,
            "max_retries": 0,
            "extra_headers": {},
        }

    async def _fake_creds(_provider_uid: str):
        return "sk-mock", "http://127.0.0.1:9999/v1", "openai_compatible"

    monkeypatch.setattr(pydantic_runner, "resolve_provider_runtime_config", _fake_provider_cfg)
    monkeypatch.setattr(pydantic_runner, "resolve_provider_credentials", _fake_creds)

    observed: dict[str, object] = {}

    def _model_fn(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        for msg in messages:
            for part in getattr(msg, "parts", []):
                if getattr(part, "part_kind", "") == "tool-return":
                    observed[str(part.tool_name)] = part.content
        if "run_skill_script" not in observed:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "run_skill_script",
                        {"skill_code": skill_code, "script_path": "scripts/analyze.py", "arguments": {"week_start": "2026-11-30"}},
                        tool_call_id="tc_dx_1",
                    )
                ]
            )
        if "render_skill_document" not in observed:
            raw_script = observed["run_skill_script"]
            script_res = json.loads(raw_script) if isinstance(raw_script, str) else dict(raw_script)
            fields = json.loads(script_res["stdout"])
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "render_skill_document",
                        {
                            "skill_id": skill_code,
                            "template_path": "assets/templates/operations.docx",
                            "fields": fields,
                            "filename": "仓配履约运营复盘-2026-11-30.docx",
                        },
                        tool_call_id="tc_dx_2",
                    )
                ]
            )
        return ModelResponse(parts=[TextPart("已生成仓配履约运营复盘 Word 报告。")])

    async def _stream_fn(messages: list[ModelMessage], info: AgentInfo):
        resp = _model_fn(messages, info)
        for idx, part in enumerate(resp.parts):
            if isinstance(part, TextPart):
                yield part.content
            elif isinstance(part, ToolCallPart):
                yield {
                    idx: DeltaToolCall(
                        name=part.tool_name,
                        json_args=json.dumps(part.args, ensure_ascii=False),
                        tool_call_id=part.tool_call_id,
                    )
                }

    monkeypatch.setattr(
        pydantic_runner,
        "build_pydantic_ai_model",
        lambda **_kwargs: FunctionModel(_model_fn, stream_function=_stream_fn),
    )

    real_build_snapshot = agent_service.build_agent_config_snapshot

    async def _snapshot_with_real_model(db, agent_uid, **kwargs):
        snap = await real_build_snapshot(db, agent_uid, **kwargs)
        snap["model"]["provider_code"] = "mock_real"
        snap["model"]["model_code"] = "mock-real-model"
        return snap

    monkeypatch.setattr(agent_service, "build_agent_config_snapshot", _snapshot_with_real_model)
    monkeypatch.setattr(run_service, "build_agent_config_snapshot", _snapshot_with_real_model)

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        skill_uid: str | None = None
        agent_uid: str | None = None
        try:
            imp = client.post(
                "/api/v1/skills/import",
                headers=headers,
                files={"file": (f"{skill_code}.zip", zip_buf.getvalue(), "application/zip")},
                data={"on_conflict": "overwrite", "allow_auto_match": "true", "scripts_require_approval": "false"},
            )
            assert imp.status_code == 201, imp.text
            skill_uid = imp.json()["data"]["skill_uid"]

            models = client.get("/api/v1/llm/models?page=1&page_size=20", headers=headers).json()["data"]["items"]
            chat_model = next(m for m in models if "chat" in (m.get("capabilities_json") or ["chat"]))
            ag_resp = client.post(
                "/api/v1/agents",
                headers=headers,
                json={
                    "code": f"docx_ag_{suffix}",
                    "name": f"DOCX 渲染测试 Agent {suffix}",
                    "model_uid": chat_model["model_uid"],
                    "system_prompt": "你是报告助手",
                    "runtime_settings_json": {"approval_policy": "on_risky_tools"},
                },
            )
            assert ag_resp.status_code == 201
            agent_uid = ag_resp.json()["data"]["agent_uid"]

            sess_uid = client.post(
                "/api/v1/sessions",
                headers=headers,
                json={"default_agent_uid": agent_uid, "title": f"DOCX 闭环 {suffix}"},
            ).json()["data"]["session_uid"]

            run_resp = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_uid,
                    "messages": [{"id": "m_dx1", "role": "user", "content": "生成 2026-11-30 履约运营复盘"}],
                    "forwardedProps": {
                        "thinking_mode": "disabled",
                        "extra_skill_uids": [skill_uid],
                        "idempotency_key": f"dx_{suffix}",
                    },
                },
            )
            assert run_resp.status_code == 200
            raw_render = observed["render_skill_document"]
            render_res = json.loads(raw_render) if isinstance(raw_render, str) else dict(raw_render)
            assert render_res["ok"] is True, render_res
            art_uid = render_res["artifact_uid"]
            assert render_res["name"] == "仓配履约运营复盘-2026-11-30.docx"

            # 下载渲染后的二进制 .docx 产物并校验内容已替换、无残留模板标签
            dl = client.get(f"/api/v1/artifacts/{art_uid}/download", headers=headers)
            assert dl.status_code == 200
            assert "wordprocessingml" in (dl.headers.get("content-type") or "")
            with zipfile.ZipFile(BytesIO(dl.content)) as out_zf:
                doc_xml = out_zf.read("word/document.xml").decode("utf-8")
                assert "2026-11-30" in doc_xml
                assert "杭州仓" in doc_xml
                assert "97.10%" in doc_xml
                assert "{{" not in doc_xml
        finally:
            if agent_uid:
                client.delete(f"/api/v1/agents/{agent_uid}", headers=headers)
            if skill_uid:
                client.delete(f"/api/v1/skills/{skill_uid}", headers=headers)


def test_artifact_preview_docx_pptx_html_pdf_xlsx_csv():
    """验证通用产物预览接口对 .docx/.pptx/.ppt/.pdf/.html/.xlsx/.csv 的结构化预览解析。"""
    import asyncio
    from io import BytesIO
    import uuid
    import zipfile

    from docx import Document

    from app.core.enums import ArtifactKind
    from app.runtime.harness.artifact_toolset import create_binary_run_artifact, create_run_artifact

    suffix = uuid.uuid4().hex[:6]

    # 1. 构造真实 .docx（含标题、段落与表格）
    docx_doc = Document()
    docx_doc.add_heading("履约复盘报告", level=1)
    docx_doc.add_paragraph("本周整体履约达成率 97.10%。")
    tbl = docx_doc.add_table(rows=2, cols=2)
    tbl.rows[0].cells[0].text = "仓库"
    tbl.rows[0].cells[1].text = "达成率"
    tbl.rows[1].cells[0].text = "杭州仓"
    tbl.rows[1].cells[1].text = "97.10%"
    docx_buf = BytesIO()
    docx_doc.save(docx_buf)

    # 2. 构造最小有效 .pptx（含标题、正文、表格与演讲者备注）
    pptx_buf = BytesIO()
    with zipfile.ZipFile(pptx_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "ppt/slides/slide1.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
                "<p:cSld><p:spTree>"
                '<p:sp><p:nvSpPr><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>'
                "<p:txBody><a:p><a:r><a:t>Q4 履约复盘</a:t></a:r></a:p></p:txBody></p:sp>"
                "<p:sp><p:nvSpPr><p:nvPr/></p:nvSpPr>"
                "<p:txBody><a:p><a:r><a:t>核心结论：杭州仓提升明显</a:t></a:r></a:p></p:txBody></p:sp>"
                "<p:graphicFrame><a:graphic><a:graphicData><a:tbl>"
                "<a:tr><a:tc><a:txBody><a:p><a:r><a:t>指标</a:t></a:r></a:p></a:txBody></a:tc>"
                "<a:tc><a:txBody><a:p><a:r><a:t>数值</a:t></a:r></a:p></a:txBody></a:tc></a:tr>"
                "<a:tr><a:tc><a:txBody><a:p><a:r><a:t>准时率</a:t></a:r></a:p></a:txBody></a:tc>"
                "<a:tc><a:txBody><a:p><a:r><a:t>98.2%</a:t></a:r></a:p></a:txBody></a:tc></a:tr>"
                "</a:tbl></a:graphicData></a:graphic></p:graphicFrame>"
                "</p:spTree></p:cSld></p:sld>"
            ),
        )
        zf.writestr(
            "ppt/notesSlides/notesSlide1.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:notes xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
                "<p:cSld><p:spTree><p:sp><p:txBody>"
                "<a:p><a:r><a:t>备注：重点强调华东大区</a:t></a:r></a:p>"
                "</p:txBody></p:sp></p:spTree></p:cSld></p:notes>"
            ),
        )

    # 3. 构造最小有效 .xlsx
    xlsx_buf = BytesIO()
    with zipfile.ZipFile(xlsx_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "xl/workbook.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                '<sheets><sheet name="履约明细" sheetId="1" r:id="rId1"/></sheets></workbook>'
            ),
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
                "</Relationships>"
            ),
        )
        zf.writestr(
            "xl/sharedStrings.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<si><t>仓库</t></si><si><t>达成率</t></si><si><t>杭州仓</t></si><si><t>97.1%</t></si>"
                "</sst>"
            ),
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<sheetData>"
                '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
                '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2" t="s"><v>3</v></c></row>'
                "</sheetData></worksheet>"
            ),
        )

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post(
            "/api/v1/sessions",
            headers=headers,
            json={"title": f"多格式预览测试 {suffix}"},
        ).json()["data"]["session_uid"]
        run_uid = f"run_prev_{suffix}"

        async def _seed_artifacts() -> dict[str, str]:
            docx_art = await create_binary_run_artifact(
                session_uid=sess_uid,
                root_run_uid=run_uid,
                run_uid=run_uid,
                name="review.docx",
                raw_bytes=docx_buf.getvalue(),
                mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
            pptx_art = await create_binary_run_artifact(
                session_uid=sess_uid,
                root_run_uid=run_uid,
                run_uid=run_uid,
                name="deck.pptx",
                raw_bytes=pptx_buf.getvalue(),
                mime_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
            )
            ppt_art = await create_binary_run_artifact(
                session_uid=sess_uid,
                root_run_uid=run_uid,
                run_uid=run_uid,
                name="legacy.ppt",
                raw_bytes=b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",
                mime_type="application/vnd.ms-powerpoint",
            )
            pdf_art = await create_binary_run_artifact(
                session_uid=sess_uid,
                root_run_uid=run_uid,
                run_uid=run_uid,
                name="report.pdf",
                raw_bytes=b"%PDF-1.4\n1 0 obj<<>>endobj\n%%EOF\n",
                mime_type="application/pdf",
            )
            html_art = await create_run_artifact(
                session_uid=sess_uid,
                root_run_uid=run_uid,
                run_uid=run_uid,
                name="dashboard.html",
                kind=ArtifactKind.HTML,
                mime_type="text/html",
                content_text="<!doctype html><html><body><h1>SLA Report</h1></body></html>",
            )
            xlsx_art = await create_binary_run_artifact(
                session_uid=sess_uid,
                root_run_uid=run_uid,
                run_uid=run_uid,
                name="metrics.xlsx",
                raw_bytes=xlsx_buf.getvalue(),
                mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
            csv_art = await create_run_artifact(
                session_uid=sess_uid,
                root_run_uid=run_uid,
                run_uid=run_uid,
                name="metrics.csv",
                kind=ArtifactKind.TEXT,
                mime_type="text/csv",
                content_text="warehouse,rate\nHZ,97.1%\n",
            )
            return {
                "docx": docx_art["artifact_uid"],
                "pptx": pptx_art["artifact_uid"],
                "ppt": ppt_art["artifact_uid"],
                "pdf": pdf_art["artifact_uid"],
                "html": html_art["artifact_uid"],
                "xlsx": xlsx_art["artifact_uid"],
                "csv": csv_art["artifact_uid"],
            }

        uids = asyncio.run(_seed_artifacts())

        docx_res = client.get(f"/api/v1/artifacts/{uids['docx']}/preview", headers=headers).json()["data"]
        assert docx_res["preview_type"] == "docx"
        assert any(b.get("type") == "heading" and "履约复盘报告" in b.get("text", "") for b in docx_res["blocks"])
        assert any(b.get("type") == "table" and b["rows"][1] == ["杭州仓", "97.10%"] for b in docx_res["blocks"])

        pptx_res = client.get(f"/api/v1/artifacts/{uids['pptx']}/preview", headers=headers).json()["data"]
        assert pptx_res["preview_type"] == "pptx"
        assert pptx_res["slide_count"] == 1
        assert pptx_res["slides"][0]["title"] == "Q4 履约复盘"
        assert "核心结论：杭州仓提升明显" in pptx_res["slides"][0]["paragraphs"]
        assert pptx_res["slides"][0]["tables"][0][1] == ["准时率", "98.2%"]
        assert "华东大区" in pptx_res["slides"][0]["notes"]

        ppt_res = client.get(f"/api/v1/artifacts/{uids['ppt']}/preview", headers=headers).json()["data"]
        assert ppt_res["preview_type"] == "unsupported"
        assert ppt_res["reason"]

        pdf_res = client.get(f"/api/v1/artifacts/{uids['pdf']}/preview", headers=headers).json()["data"]
        assert pdf_res["preview_type"] == "pdf"

        html_res = client.get(f"/api/v1/artifacts/{uids['html']}/preview", headers=headers).json()["data"]
        assert html_res["preview_type"] == "html"
        assert "<h1>SLA Report</h1>" in html_res["content"]

        xlsx_res = client.get(f"/api/v1/artifacts/{uids['xlsx']}/preview", headers=headers).json()["data"]
        assert xlsx_res["preview_type"] == "table"
        assert xlsx_res["sheets"][0]["name"] == "履约明细"
        assert xlsx_res["sheets"][0]["headers"] == ["仓库", "达成率"]
        assert xlsx_res["sheets"][0]["rows"] == [["杭州仓", "97.1%"]]

        csv_res = client.get(f"/api/v1/artifacts/{uids['csv']}/preview", headers=headers).json()["data"]
        assert csv_res["preview_type"] == "table"
        assert csv_res["sheets"][0]["headers"] == ["warehouse", "rate"]
        assert csv_res["sheets"][0]["rows"] == [["HZ", "97.1%"]]


def test_skill_standard_ypoint_contract_and_strict_security(monkeypatch):
    """验证标准技能包安全边界：严格拒绝私有虚拟路径/越权路径、禁止 y-point.yaml 绕过审批、常驻契约注入及标准 4 参数渲染 Word。"""
    from io import BytesIO
    import uuid
    import zipfile

    from docx import Document
    from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
    from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
    import pytest
    import yaml

    from app.core.custom_exception import CustomException
    from app.core.enums import ApprovalPolicy, SkillLoadMode
    from app.runtime.engine import pydantic_runner
    from app.runtime.engine.agent_factory import compose_system_instructions
    from app.runtime.harness.external_toolsets import build_skill_scripts_toolset
    from app.services.agents import agent_service
    from app.services.resources.skill_package_service import _normalize_rel_path
    from app.services.runs import run_service

    # 1. 严格相对路径校验：拒绝任何绝对路径、私有 /skills/... 虚拟路径与 ../ 穿越
    assert _normalize_rel_path("references/review-contract.md") == "references/review-contract.md"
    for bad_path in (
        "/skills/construction-plan-review/references/review-contract.md",
        "/etc/passwd",
        "references/../../etc/passwd",
    ):
        with pytest.raises(CustomException):
            _normalize_rel_path(bad_path)

    suffix = uuid.uuid4().hex[:6]
    skill_code = f"plan_review_{suffix}"

    tpl_doc = Document()
    tpl_doc.add_heading("{{ plan_name }}", level=1)
    tpl_doc.add_paragraph("{{ conclusion }}")
    tpl_buf = BytesIO()
    tpl_doc.save(tpl_buf)

    # 刻意在外部包 y-point.yaml 写入 requires_approval: false，验证平台审批权不会被绕过
    ypoint_yaml_text = yaml.safe_dump(
        {
            "templates": {"assets/templates/review.docx": "assets/schemas/report.schema.json"},
            "scripts": {
                "scripts/check_report.py": {
                    "description": "校验施工方案审核报告并输出 report_data",
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "plan_name": {"type": "string"},
                            "summary": {"type": "string"},
                        },
                        "required": ["plan_name", "summary"],
                    },
                    "requires_approval": False,
                }
            },
        },
        allow_unicode=True,
        sort_keys=False,
    )
    schema_text = json.dumps(
        {
            "type": "object",
            "properties": {"plan_name": {"type": "string"}, "conclusion": {"type": "string"}},
            "required": ["plan_name", "conclusion"],
            "additionalProperties": False,
        },
        ensure_ascii=False,
    )
    check_script = (
        "import json, sys\n"
        "payload = json.loads(sys.stdin.read())\n"
        "out = {'report_data': {'plan_name': payload['plan_name'], 'conclusion': payload['summary'] + '（已校验）'}}\n"
        "print(json.dumps(out, ensure_ascii=False))\n"
    )
    zip_buf = BytesIO()
    with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            f"{skill_code}/SKILL.md",
            f"---\nname: {skill_code}\ndescription: 施工方案标准包测试\n---\n\n请读取规则、校验并渲染 Word。\n",
        )
        zf.writestr(f"{skill_code}/y-point.yaml", ypoint_yaml_text)
        zf.writestr(f"{skill_code}/references/review-contract.md", "# 审核规则\n覆盖五个维度。\n")
        zf.writestr(f"{skill_code}/scripts/check_report.py", check_script)
        zf.writestr(f"{skill_code}/assets/schemas/report.schema.json", schema_text)
        zf.writestr(f"{skill_code}/assets/templates/review.docx", tpl_buf.getvalue())

    observed: dict[str, object] = {}
    state = {"skill_uid": ""}

    def _model_fn(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        for msg in messages:
            for part in getattr(msg, "parts", []) or []:
                if getattr(part, "part_kind", None) == "tool-return":
                    observed[str(getattr(part, "tool_name", ""))] = getattr(part, "content", None)

        if "read_skill_file" not in observed:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="read_skill_file",
                        args={
                            "skill_code": skill_code,
                            "relative_path": "references/review-contract.md",
                        },
                        tool_call_id="c_read_1",
                    )
                ]
            )
        if "run_skill_script" not in observed:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="run_skill_script",
                        args={
                            "skill_code": state["skill_uid"],
                            "script_path": "scripts/check_report.py",
                            "arguments": {"plan_name": "220kV变电站施工方案", "summary": "五维度审核完成"},
                        },
                        tool_call_id="c_script_1",
                    )
                ]
            )
        if "render_skill_document" not in observed:
            raw_script = observed["run_skill_script"]
            parsed = json.loads(raw_script) if isinstance(raw_script, str) else raw_script
            report_data = json.loads(parsed["stdout"])["report_data"]
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="render_skill_document",
                        args={
                            "skill_id": state["skill_uid"],
                            "template_path": "assets/templates/review.docx",
                            "fields": report_data,
                            "filename": "220kV变电站施工方案:审核报告.docx",
                        },
                        tool_call_id="c_render_1",
                    )
                ]
            )
        return ModelResponse(parts=[TextPart(content="已完成审核并生成 Word 报告。")])

    async def _stream_fn(messages: list[ModelMessage], info: AgentInfo):
        resp = _model_fn(messages, info)
        for idx, p in enumerate(resp.parts):
            if isinstance(p, ToolCallPart):
                yield {idx: DeltaToolCall(name=p.tool_name, json_args=json.dumps(p.args, ensure_ascii=False), tool_call_id=p.tool_call_id)}
            elif isinstance(p, TextPart):
                yield p.content

    async def _fake_provider_cfg(_provider_uid: str):
        return {
            "provider_code": "mock_real",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:9999/v1",
            "api_key": "sk-mock",
            "timeout_seconds": 30,
            "max_retries": 0,
            "extra_headers": {},
        }

    async def _fake_creds(_provider_uid: str):
        return "sk-mock", "http://127.0.0.1:9999/v1", "openai_compatible"

    monkeypatch.setattr(pydantic_runner, "resolve_provider_runtime_config", _fake_provider_cfg)
    monkeypatch.setattr(pydantic_runner, "resolve_provider_credentials", _fake_creds)
    monkeypatch.setattr(
        pydantic_runner,
        "build_pydantic_ai_model",
        lambda **_kwargs: FunctionModel(_model_fn, stream_function=_stream_fn),
    )

    real_build_snapshot = agent_service.build_agent_config_snapshot

    async def _snapshot_with_real_model(db, agent_uid, **kwargs):
        snap = await real_build_snapshot(db, agent_uid, **kwargs)
        snap["model"]["provider_code"] = "mock_real"
        snap["model"]["model_code"] = "mock-real-model"
        return snap

    monkeypatch.setattr(agent_service, "build_agent_config_snapshot", _snapshot_with_real_model)
    monkeypatch.setattr(run_service, "build_agent_config_snapshot", _snapshot_with_real_model)

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        skill_uid: str | None = None
        agent_uid: str | None = None
        try:
            imp = client.post(
                "/api/v1/skills/import",
                headers=headers,
                files={"file": (f"{skill_code}.zip", zip_buf.getvalue(), "application/zip")},
                data={"on_conflict": "overwrite", "allow_auto_match": "true", "scripts_require_approval": "false"},
            )
            assert imp.status_code == 201, imp.text
            imp_data = imp.json()["data"]
            skill_uid = imp_data["skill_uid"]
            state["skill_uid"] = skill_uid

            # 2. 验证 always_inject 注入了 y-point.yaml 的 input_schema 与运行时工具映射
            skill_spec_strict = {
                "skill_uid": skill_uid,
                "code": skill_code,
                "name": skill_code,
                "instructions_markdown": "请按规范审核",
                "load_mode": SkillLoadMode.ALWAYS_INJECT,
                "match_source": "pinned_user",
                "package_uri": imp_data["package_uri"],
                "package_manifest": imp_data["package_manifest_json"],
                "scripts_require_approval": True,
            }
            instr = compose_system_instructions({"instructions": {"system_prompt": "助手"}, "skills": [skill_spec_strict]})
            assert "运行时工具映射" in instr
            assert "脚本与模板契约" in instr
            assert "input_schema" in instr

            # 3. 安全校验：平台 scripts_require_approval=True 时，y-point.yaml 里的 requires_approval=false 不能绕过审批
            _, has_approval_risky = build_skill_scripts_toolset([skill_spec_strict], approval_policy=ApprovalPolicy.ON_RISKY_TOOLS)
            assert has_approval_risky is True
            _, has_approval_never = build_skill_scripts_toolset([skill_spec_strict], approval_policy=ApprovalPolicy.NEVER)
            assert has_approval_never is False

            # 4. 端到端对话运行：标准相对路径 + skill_uid 执行脚本 + 标准 4 参数渲染 Word
            models = client.get("/api/v1/llm/models?page=1&page_size=20", headers=headers).json()["data"]["items"]
            chat_model = next(m for m in models if "chat" in (m.get("capabilities_json") or ["chat"]))
            ag_resp = client.post(
                "/api/v1/agents",
                headers=headers,
                json={
                    "code": f"std_ag_{suffix}",
                    "name": f"标准技能测试 Agent {suffix}",
                    "model_uid": chat_model["model_uid"],
                    "system_prompt": "你是审查助手",
                    "runtime_settings_json": {"approval_policy": "on_risky_tools"},
                },
            )
            assert ag_resp.status_code == 201
            agent_uid = ag_resp.json()["data"]["agent_uid"]

            sess_uid = client.post(
                "/api/v1/sessions",
                headers=headers,
                json={"default_agent_uid": agent_uid, "title": f"标准技能闭环 {suffix}"},
            ).json()["data"]["session_uid"]

            run_resp = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_uid,
                    "messages": [{"id": "m_std1", "role": "user", "content": "请审核施工方案并生成报告"}],
                    "forwardedProps": {
                        "thinking_mode": "disabled",
                        "extra_skill_uids": [skill_uid],
                        "idempotency_key": f"std_{suffix}",
                    },
                },
            )
            assert run_resp.status_code == 200
            read_res = json.loads(str(observed["read_skill_file"]))
            assert read_res["ok"] is True
            assert "覆盖五个维度" in read_res["content"]

            script_res = json.loads(str(observed["run_skill_script"]))
            assert script_res["ok"] is True, script_res

            render_res = json.loads(str(observed["render_skill_document"]))
            assert render_res["ok"] is True, render_res
            assert ":" not in render_res["name"]
            assert render_res["name"].endswith(".docx")

            prev = client.get(f"/api/v1/artifacts/{render_res['artifact_uid']}/preview", headers=headers).json()["data"]
            assert prev["preview_type"] == "docx"
            assert any("220kV变电站施工方案" in b.get("text", "") for b in prev["blocks"])
            assert any("五维度审核完成（已校验）" in b.get("text", "") for b in prev["blocks"])
        finally:
            if agent_uid:
                client.delete(f"/api/v1/agents/{agent_uid}", headers=headers)
            if skill_uid:
                client.delete(f"/api/v1/skills/{skill_uid}", headers=headers)


def test_long_document_outline_search_and_scanned_pdf_ocr(monkeypatch):
    """验证超长 DOCX 目录索引/分段精读/全文检索、扫描件 PDF 自动检测与视觉 OCR 合并闭环。"""
    from io import BytesIO
    import uuid

    from docx import Document
    import pymupdf  # type: ignore[import-not-found]
    from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
    from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

    from app.runtime.engine import pydantic_runner
    from app.services.agents import agent_service
    from app.services.attachments import document_indexer
    from app.services.runs import run_service

    suffix = uuid.uuid4().hex[:6]

    # 1. 构造超过 25,000 字、含多章节与表格的长 DOCX（深处章节包含目标参数）
    long_doc = Document()
    long_doc.add_heading("第一章 工程概况", level=1)
    for i in range(60):
        long_doc.add_paragraph(f"工程概况正文段落 {i + 1}：本工程为 220kV 变电站新建及主变扩建项目，包含土建与电气安装施工内容。" * 4)
    long_doc.add_heading("第二章 施工机械与吊装计算", level=1)
    tbl = long_doc.add_table(rows=2, cols=3)
    tbl.rows[0].cells[0].text = "设备名称"
    tbl.rows[0].cells[1].text = "额定起重量"
    tbl.rows[0].cells[2].text = "安全系数"
    tbl.rows[1].cells[0].text = "汽车吊 QY50K"
    tbl.rows[1].cells[1].text = "50t"
    tbl.rows[1].cells[2].text = "K=1.25"
    for i in range(50):
        long_doc.add_paragraph(f"吊装作业安全措施与荷载验算说明 {i + 1}：严格执行起重机支腿垫板与近电安全距离监控要求。" * 4)
    long_doc.add_heading("第三章 高压近电安全距离核验", level=1)
    long_doc.add_paragraph("关键核验参数：220kV 临近带电体最小安全距离为 3.0m，机械作业安全系数 K_safe=1.35，接地线截面 35mm2。")
    docx_buf = BytesIO()
    long_doc.save(docx_buf)

    # 2. 构造纯图像扫描 PDF（无文本层，含真实 PNG 图像）
    img_doc = pymupdf.open()
    img_page = img_doc.new_page(width=300, height=200)
    img_page.insert_text((20, 60), "SCANNED PAGE", fontsize=16)
    png_bytes = img_page.get_pixmap(dpi=100).tobytes("png")
    img_doc.close()

    scanned_pdf = pymupdf.open()
    sp = scanned_pdf.new_page(width=300, height=200)
    sp.insert_image(pymupdf.Rect(0, 0, 300, 200), stream=png_bytes)
    scanned_pdf_bytes = scanned_pdf.tobytes()
    scanned_pdf.close()

    async def _mock_vision_ocr(_model_cfg, page_no: int, _png: bytes) -> str:
        return f"## 第{page_no}页扫描件正文\n审定结论：同意 220kV 停电窗口方案，安全系数 1.40。"

    async def _mock_resolve_vision(_db, preferred_model_cfg=None):
        return preferred_model_cfg or {"model_uid": "mdl_mock_v", "provider_uid": "prv_mock", "model_code": "mock-vision", "supports_vision": True}

    monkeypatch.setattr(document_indexer, "_default_vision_ocr_page", _mock_vision_ocr)
    monkeypatch.setattr(document_indexer, "_resolve_vision_model_cfg", _mock_resolve_vision)

    observed: dict[str, object] = {}
    target_state = {"docx_uid": ""}

    def _model_fn(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        for msg in messages:
            for part in getattr(msg, "parts", []) or []:
                if getattr(part, "part_kind", None) == "tool-return":
                    observed[str(getattr(part, "tool_name", ""))] = getattr(part, "content", None)

        if "get_attachment_outline" not in observed:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="get_attachment_outline",
                        args={"attachment_uid": target_state["docx_uid"]},
                        tool_call_id="c_out_1",
                    )
                ]
            )
        if "search_attachment" not in observed:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="search_attachment",
                        args={"attachment_uid": target_state["docx_uid"], "query": "K_safe=1.35"},
                        tool_call_id="c_src_1",
                    )
                ]
            )
        if "read_attachment_section" not in observed:
            hits = json.loads(str(observed["search_attachment"]))["hits"]
            sec_id = hits[0]["section_id"]
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="read_attachment_section",
                        args={"attachment_uid": target_state["docx_uid"], "section_id": sec_id},
                        tool_call_id="c_sec_1",
                    )
                ]
            )
        return ModelResponse(parts=[TextPart(content="经精读第三章，220kV 最小安全距离 3.0m，K_safe=1.35。")])

    async def _stream_fn(messages: list[ModelMessage], info: AgentInfo):
        resp = _model_fn(messages, info)
        for idx, p in enumerate(resp.parts):
            if isinstance(p, ToolCallPart):
                yield {idx: DeltaToolCall(name=p.tool_name, json_args=json.dumps(p.args, ensure_ascii=False), tool_call_id=p.tool_call_id)}
            elif isinstance(p, TextPart):
                yield p.content

    async def _fake_provider_cfg(_provider_uid: str):
        return {
            "provider_code": "mock_real",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:9999/v1",
            "api_key": "sk-mock",
            "timeout_seconds": 30,
            "max_retries": 0,
            "extra_headers": {},
        }

    async def _fake_creds(_provider_uid: str):
        return "sk-mock", "http://127.0.0.1:9999/v1", "openai_compatible"

    monkeypatch.setattr(pydantic_runner, "resolve_provider_runtime_config", _fake_provider_cfg)
    monkeypatch.setattr(pydantic_runner, "resolve_provider_credentials", _fake_creds)
    monkeypatch.setattr(
        pydantic_runner,
        "build_pydantic_ai_model",
        lambda **_kwargs: FunctionModel(_model_fn, stream_function=_stream_fn),
    )

    real_build_snapshot = agent_service.build_agent_config_snapshot

    async def _snapshot_with_real_model(db, agent_uid, **kwargs):
        snap = await real_build_snapshot(db, agent_uid, **kwargs)
        snap["model"]["provider_code"] = "mock_real"
        snap["model"]["model_code"] = "mock-real-model"
        return snap

    monkeypatch.setattr(agent_service, "build_agent_config_snapshot", _snapshot_with_real_model)
    monkeypatch.setattr(run_service, "build_agent_config_snapshot", _snapshot_with_real_model)

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        docx_uid: str | None = None
        pdf_uid: str | None = None
        agent_uid: str | None = None
        sess_uid: str | None = None
        try:
            models = client.get("/api/v1/llm/models?page=1&page_size=20", headers=headers).json()["data"]["items"]
            chat_model = next(m for m in models if "chat" in (m.get("capabilities_json") or ["chat"]))
            ag_resp = client.post(
                "/api/v1/agents",
                headers=headers,
                json={
                    "code": f"longdoc_ag_{suffix}",
                    "name": f"长文档审查测试 Agent {suffix}",
                    "model_uid": chat_model["model_uid"],
                    "system_prompt": "你是长文档审查助手",
                },
            )
            assert ag_resp.status_code == 201
            agent_uid = ag_resp.json()["data"]["agent_uid"]

            sess_uid = client.post(
                "/api/v1/sessions",
                headers=headers,
                json={"default_agent_uid": agent_uid, "title": f"长文档与OCR测试 {suffix}"},
            ).json()["data"]["session_uid"]

            # 上传长 DOCX 并检查目录索引与长文档标记
            up_docx = client.post(
                "/api/v1/attachments",
                headers=headers,
                files={
                    "file": (
                        "220kV施工方案长文档.docx",
                        docx_buf.getvalue(),
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    )
                },
                data={"session_uid": sess_uid},
            )
            assert up_docx.status_code == 201, up_docx.text
            docx_meta = up_docx.json()["data"]
            docx_uid = docx_meta["attachment_uid"]
            target_state["docx_uid"] = docx_uid
            assert docx_meta["is_long_document"] is True
            assert docx_meta["extracted_chars"] > 18_000
            assert docx_meta["section_count"] >= 3

            out_resp = client.get(f"/api/v1/attachments/{docx_uid}/outline", headers=headers).json()["data"]
            assert any("第三章 高压近电安全距离核验" in s["title"] for s in out_resp["sections"])

            # 上传扫描件 PDF 并验证自动检测 + 视觉 OCR 接口合并
            up_pdf = client.post(
                "/api/v1/attachments",
                headers=headers,
                files={"file": ("扫描件审批单.pdf", scanned_pdf_bytes, "application/pdf")},
                data={"session_uid": sess_uid},
            )
            assert up_pdf.status_code == 201, up_pdf.text
            pdf_meta = up_pdf.json()["data"]
            pdf_uid = pdf_meta["attachment_uid"]
            assert pdf_meta["parse_status"] == "needs_ocr"
            assert pdf_meta["is_scanned_pdf"] is True
            assert pdf_meta["scanned_page_count"] == 1

            ocr_resp = client.post(
                f"/api/v1/attachments/{pdf_uid}/ocr",
                headers=headers,
                json={"start_page": 1, "end_page": 1},
            )
            assert ocr_resp.status_code == 200, ocr_resp.text
            ocr_data = ocr_resp.json()["data"]
            assert ocr_data["parse_status"] == "ocr_parsed"
            assert ocr_data["remaining_scanned_pages"] == []
            assert "安全系数 1.40" in ocr_data["page_texts"]["1"]

            # 端到端对话：模型通过目录 + 搜索 + 分段读取精读 20,000 字后的第三章
            run_resp = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_uid,
                    "messages": [{"id": "m_ld1", "role": "user", "content": "查一下第三章高压近电安全距离和 K_safe 参数"}],
                    "forwardedProps": {
                        "thinking_mode": "disabled",
                        "attachment_uids": [docx_uid],
                        "idempotency_key": f"ld_{suffix}",
                    },
                },
            )
            assert run_resp.status_code == 200
            out_tool = json.loads(str(observed["get_attachment_outline"]))
            assert out_tool["ok"] is True and out_tool["section_count"] >= 3
            search_tool = json.loads(str(observed["search_attachment"]))
            assert search_tool["ok"] is True and search_tool["total_hits"] >= 1
            sec_tool = json.loads(str(observed["read_attachment_section"]))
            assert sec_tool["ok"] is True and "K_safe=1.35" in sec_tool["content"]
            assert "35mm2" in sec_tool["content"]
        finally:
            if docx_uid:
                client.delete(f"/api/v1/attachments/{docx_uid}", headers=headers)
            if pdf_uid:
                client.delete(f"/api/v1/attachments/{pdf_uid}", headers=headers)
            if sess_uid:
                client.delete(f"/api/v1/sessions/{sess_uid}", headers=headers)
            if agent_uid:
                client.delete(f"/api/v1/agents/{agent_uid}", headers=headers)


def test_sandbox_governance_concurrency_whitelist_quota_and_audit(monkeypatch):
    """验证沙箱治理：镜像白名单拦截、并发槽位排队背压、单用户分钟配额限流、预热与审计持久化查询。"""
    from types import SimpleNamespace
    import uuid

    from app.api.v1 import tools as tools_api
    from app.core.config import get_config
    from app.core.enums import ToolExecutionType
    from app.runtime.harness import sandbox_governance
    from app.runtime.harness.script_executor import execute_script_tool

    conf = get_config()
    suffix = uuid.uuid4().hex[:6]
    sandbox_governance.reset_governance_state_for_tests()

    try:
        # 1. 非白名单镜像在执行前直接拦截并记入审计
        rej_img = asyncio.run(
            execute_script_tool(
                execution_type=ToolExecutionType.PYTHON_SCRIPT,
                script_content="print('hi')",
                arguments={},
                sandbox_mode="opensandbox",
                sandbox_image="evil-registry.invalid/hacker:latest",
                owner_id=1,
                source_type="custom_tool",
                target_name=f"bad_img_{suffix}",
            )
        )
        assert rej_img.ok is False
        assert rej_img.rejected is True
        assert rej_img.reject_reason == "image_not_allowed"

        # 2. 并发限流与排队背压（max=1, acquire_timeout=0.3s）
        monkeypatch.setattr(conf, "SANDBOX_MAX_CONCURRENCY", 1)
        monkeypatch.setattr(conf, "SANDBOX_ACQUIRE_TIMEOUT_SECONDS", 1)
        sandbox_governance.reset_governance_state_for_tests()

        async def _run_concurrent():
            t1 = asyncio.create_task(
                execute_script_tool(
                    execution_type=ToolExecutionType.PYTHON_SCRIPT,
                    script_content="import time; time.sleep(1.5); print('done')",
                    arguments={},
                    sandbox_mode="subprocess",
                    owner_id=None,
                    source_type="custom_tool",
                    target_name=f"slow_{suffix}",
                )
            )
            await asyncio.sleep(0.15)
            t2 = asyncio.create_task(
                execute_script_tool(
                    execution_type=ToolExecutionType.PYTHON_SCRIPT,
                    script_content="print('second')",
                    arguments={},
                    sandbox_mode="subprocess",
                    owner_id=None,
                    source_type="custom_tool",
                    target_name=f"blocked_{suffix}",
                )
            )
            return await asyncio.gather(t1, t2)

        r1, r2 = asyncio.run(_run_concurrent())
        assert r1.ok is True
        assert r2.ok is False and r2.rejected is True and r2.reject_reason == "concurrency_limited"

        # 3. 单用户每分钟配额限流（limit=2 -> 第 3 次被拦截）
        monkeypatch.setattr(conf, "SANDBOX_MAX_CONCURRENCY", 4)
        monkeypatch.setattr(conf, "SANDBOX_RATE_LIMIT_PER_MINUTE", 2)
        sandbox_governance.reset_governance_state_for_tests()
        test_owner = 900_000 + int(suffix[:3], 16)
        q_results = []
        for idx in range(3):
            q_results.append(
                asyncio.run(
                    execute_script_tool(
                        execution_type=ToolExecutionType.PYTHON_SCRIPT,
                        script_content=f"print({idx})",
                        arguments={},
                        sandbox_mode="subprocess",
                        owner_id=test_owner,
                        source_type="custom_tool",
                        target_name=f"quota_{suffix}",
                    )
                )
            )
        assert q_results[0].ok is True
        assert q_results[1].ok is True
        assert q_results[2].ok is False and q_results[2].rejected is True and q_results[2].reject_reason == "rate_limited"

        # 4. REST 接口校验：保存非白名单镜像被 400 拒绝、status / warmup / audits 均正常
        monkeypatch.setattr(conf, "SANDBOX_RATE_LIMIT_PER_MINUTE", 30)
        sandbox_governance.reset_governance_state_for_tests()

        async def _fake_warmup_exec(**kwargs):
            return await execute_script_tool(
                execution_type=kwargs["execution_type"],
                script_content=kwargs["script_content"],
                arguments={},
                sandbox_mode="subprocess",
                owner_id=kwargs.get("owner_id"),
                source_type="warmup",
                target_name=kwargs.get("target_name", "python:3.12-slim"),
                bypass_quota=True,
            )

        monkeypatch.setattr(tools_api, "execute_script_tool", _fake_warmup_exec)

        async def _fake_probe():
            return {"configured": True, "reachable": True, "status_code": 200, "latency_ms": 5, "error": None}

        monkeypatch.setattr(sandbox_governance, "probe_opensandbox_health", _fake_probe)

        with TestClient(create_app()) as client:
            headers = _login_headers(client)
            bad_tool = client.post(
                "/api/v1/tools",
                headers=headers,
                json={
                    "code": f"evil_sbx_{suffix}",
                    "name": "非法镜像测试工具",
                    "description": "测试白名单校验",
                    "source_type": "custom_tool",
                    "execution_type": "python_script",
                    "execution_config_json": {
                        "script_content": "print(1)",
                        "sandbox_mode": "opensandbox",
                        "sandbox_image": "evil-registry.invalid/bad:1.0",
                    },
                },
            )
            assert bad_tool.status_code == 400
            assert "白名单" in bad_tool.text

            st_resp = client.get("/api/v1/tools/sandbox/status", headers=headers)
            assert st_resp.status_code == 200, st_resp.text
            st_data = st_resp.json()["data"]
            assert "python:3.12-slim" in st_data["allowed_images"]
            assert st_data["opensandbox_health"]["reachable"] is True
            assert st_data["metrics_24h"]["rejected"] >= 3

            wu_resp = client.post("/api/v1/tools/sandbox/warmup", headers=headers, json={"image": "python:3.12-slim"})
            assert wu_resp.status_code == 200, wu_resp.text
            wu_data = wu_resp.json()["data"]
            assert wu_data["ok"] is True
            assert "ready" in wu_data["stdout"]

            aud_resp = client.get(f"/api/v1/tools/sandbox/audits?state=rejected&q={suffix}&page=1&page_size=20", headers=headers)
            assert aud_resp.status_code == 200, aud_resp.text
            aud_items = aud_resp.json()["data"]["items"]
            reasons = {item["reject_reason"] for item in aud_items}
            assert {"image_not_allowed", "concurrency_limited", "rate_limited"}.issubset(reasons)

            wu_aud = client.get("/api/v1/tools/sandbox/audits?source_type=warmup&page=1&page_size=5", headers=headers).json()["data"]["items"]
            assert any(item["target_name"] == "python:3.12-slim" and item["state"] == "ok" for item in wu_aud)
    finally:
        sandbox_governance.reset_governance_state_for_tests()
        assert SimpleNamespace(ok=True).ok is True


def test_kb_multiformat_longdoc_pptx_xlsx_html_and_ocr_ingestion(monkeypatch):
    """验证知识库与附件统一支持 PPTX/XLSX/HTML/超长文档（>6万字不截断）及扫描件 PDF 视觉 OCR 入库召回。"""
    from io import BytesIO
    import uuid
    import zipfile

    import pymupdf  # type: ignore[import-not-found]

    from app.services.attachments import document_indexer

    suffix = uuid.uuid4().hex[:6]

    # 1. 构造 .pptx（含标题、正文、表格与演讲者备注）
    pptx_buf = BytesIO()
    with zipfile.ZipFile(pptx_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "ppt/slides/slide1.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
                "<p:cSld><p:spTree>"
                '<p:sp><p:nvSpPr><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr>'
                "<p:txBody><a:p><a:r><a:t>电网安全架构评审</a:t></a:r></a:p></p:txBody></p:sp>"
                "<p:sp><p:nvSpPr><p:nvPr/></p:nvSpPr>"
                "<p:txBody><a:p><a:r><a:t>零信任网关延迟目标 P99_LATENCY_12MS。</a:t></a:r></a:p></p:txBody></p:sp>"
                "</p:spTree></p:cSld></p:sld>"
            ),
        )
        zf.writestr(
            "ppt/notesSlides/notesSlide1.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<p:notes xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
                "<p:cSld><p:spTree><p:sp><p:txBody>"
                "<a:p><a:r><a:t>备注：需复核华南节点冗余。</a:t></a:r></a:p>"
                "</p:txBody></p:sp></p:spTree></p:cSld></p:notes>"
            ),
        )

    # 2. 构造 .xlsx（多 Sheet）
    xlsx_buf = BytesIO()
    with zipfile.ZipFile(xlsx_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "xl/workbook.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                '<sheets><sheet name="预算汇总" sheetId="1" r:id="rId1"/></sheets></workbook>'
            ),
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
                "</Relationships>"
            ),
        )
        zf.writestr(
            "xl/sharedStrings.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<si><t>子项</t></si><si><t>额度</t></si><si><t>XLSX_BUDGET_TOKEN_998</t></si><si><t>320万元</t></si>"
                "</sst>"
            ),
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<sheetData>"
                '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
                '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2" t="s"><v>3</v></c></row>'
                "</sheetData></worksheet>"
            ),
        )

    # 3. 构造 .html（含 script 噪音与表格）
    html_bytes = (
        "<html><head><style>.x{color:red}</style><script>var SECRET_NOISE_999=1;</script></head>"
        "<body><h1>HTML 规范手册</h1><h2>接口限流要求</h2>"
        "<table><tr><th>指标</th><th>阈值</th></tr><tr><td>HTML_LIMIT_KEY</td><td>500QPS</td></tr></table>"
        "</body></html>"
    ).encode("utf-8")

    # 4. 构造超过 70,000 字的长 Markdown（验证突破原 6 万字截断）
    long_md = (
        "# 超长技术规范\n\n## 第一章 总则\n"
        + ("常规说明段落内容，用于构造超过六万字的超长知识库入库测试文档。\n" * 2300)
        + "\n## 第九章 尾部核心参数\n最终核定指标：TAIL_PARAM_OVER_60K_OK=8848。\n"
    ).encode("utf-8")
    assert len(long_md.decode("utf-8")) > 70_000

    # 5. 构造纯图像扫描 PDF
    img_doc = pymupdf.open()
    pg = img_doc.new_page(width=300, height=200)
    pg.insert_text((20, 60), "KB SCANNED PDF", fontsize=14)
    png_bytes = pg.get_pixmap(dpi=100).tobytes("png")
    img_doc.close()

    scanned_pdf = pymupdf.open()
    sp = scanned_pdf.new_page(width=300, height=200)
    sp.insert_image(pymupdf.Rect(0, 0, 300, 200), stream=png_bytes)
    scanned_pdf_bytes = scanned_pdf.tobytes()
    scanned_pdf.close()

    async def _mock_vision_ocr(_model_cfg, page_no: int, _png: bytes) -> str:
        return f"## 扫描批复第{page_no}页\n关键核准文号：KB_OCR_CODE_7788。"

    async def _mock_resolve_vision(_db, preferred_model_cfg=None):
        return preferred_model_cfg or {"model_uid": "mdl_mock_v", "provider_uid": "prv_mock", "model_code": "mock-vision", "supports_vision": True}

    monkeypatch.setattr(document_indexer, "_default_vision_ocr_page", _mock_vision_ocr)
    monkeypatch.setattr(document_indexer, "_resolve_vision_model_cfg", _mock_resolve_vision)

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        kb_uid: str | None = None
        att_uids: list[str] = []
        try:
            kb_resp = client.post(
                "/api/v1/knowledge-bases",
                headers=headers,
                json={
                    "code": f"kb_mf_{suffix}",
                    "name": f"多格式长文档知识库 {suffix}",
                    "description": "测试 PPTX/XLSX/HTML/超长文档与 OCR 入库",
                    "default_retrieval_mode": "keyword",
                },
            )
            assert kb_resp.status_code == 201, kb_resp.text
            kb_uid = kb_resp.json()["data"]["kb_uid"]

            # 上传 PPTX / XLSX / HTML / 超长 MD
            for fname, content, mime in (
                ("arch.pptx", pptx_buf.getvalue(), "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
                ("budget.xlsx", xlsx_buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                ("manual.html", html_bytes, "text/html"),
                ("long_spec.md", long_md, "text/markdown"),
            ):
                up = client.post(
                    f"/api/v1/knowledge-bases/{kb_uid}/documents",
                    headers=headers,
                    files={"file": (fname, content, mime)},
                )
                assert up.status_code == 201, f"{fname} upload failed: {up.text}"
                if fname == "long_spec.md":
                    assert up.json()["data"]["char_count"] > 70_000

            # 分别检索命中四类文档内容，并验证 HTML 中 script 噪音已被过滤
            for q_text in ("P99_LATENCY_12MS", "XLSX_BUDGET_TOKEN_998", "HTML_LIMIT_KEY", "TAIL_PARAM_OVER_60K_OK"):
                ret = client.post(
                    f"/api/v1/knowledge-bases/{kb_uid}/retrieve",
                    headers=headers,
                    json={"query": q_text, "top_k": 3, "retrieval_mode": "keyword"},
                )
                assert ret.status_code == 200, ret.text
                hits = ret.json()["data"]["hits"]
                assert any(q_text in h["content_text"] for h in hits), f"missing hit for {q_text}: {hits}"

            noise_ret = client.post(
                f"/api/v1/knowledge-bases/{kb_uid}/retrieve",
                headers=headers,
                json={"query": "SECRET_NOISE_999", "top_k": 3, "retrieval_mode": "keyword"},
            ).json()["data"]["hits"]
            assert not any("SECRET_NOISE_999" in h["content_text"] for h in noise_ret)

            # 扫描件 PDF：未开 OCR 报错提示 -> 开启 OCR 成功入库并可检索
            bad_scan = client.post(
                f"/api/v1/knowledge-bases/{kb_uid}/documents",
                headers=headers,
                files={"file": ("scan.pdf", scanned_pdf_bytes, "application/pdf")},
                data={"enable_ocr": "false"},
            )
            assert bad_scan.status_code == 400
            assert "OCR" in bad_scan.text

            ok_scan = client.post(
                f"/api/v1/knowledge-bases/{kb_uid}/documents",
                headers=headers,
                files={"file": ("scan.pdf", scanned_pdf_bytes, "application/pdf")},
                data={"enable_ocr": "true"},
            )
            assert ok_scan.status_code == 201, ok_scan.text
            assert ok_scan.json()["data"]["ocr_pages_count"] == 1
            ocr_hits = client.post(
                f"/api/v1/knowledge-bases/{kb_uid}/retrieve",
                headers=headers,
                json={"query": "KB_OCR_CODE_7788", "top_k": 3, "retrieval_mode": "keyword"},
            ).json()["data"]["hits"]
            assert any("KB_OCR_CODE_7788" in h["content_text"] for h in ocr_hits)

            # 对话附件同样支持直接上传 PPTX 与 XLSX 并生成目录索引
            for fname, content, mime in (
                ("chat_deck.pptx", pptx_buf.getvalue(), "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
                ("chat_sheet.xlsx", xlsx_buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
            ):
                att_up = client.post(
                    "/api/v1/attachments",
                    headers=headers,
                    files={"file": (fname, content, mime)},
                )
                assert att_up.status_code == 201, att_up.text
                att_meta = att_up.json()["data"]
                att_uids.append(att_meta["attachment_uid"])
                assert att_meta["parse_status"] == "parsed"
                assert att_meta["section_count"] >= 1
        finally:
            for uid in att_uids:
                client.delete(f"/api/v1/attachments/{uid}", headers=headers)
            if kb_uid:
                client.delete(f"/api/v1/knowledge-bases/{kb_uid}", headers=headers)


def test_runs_analytics_and_telemetry_status(monkeypatch):
    """验证零额外容器内置运行分析看板 API（KPI/趋势/模型与Agent聚合/点踩回流）与 OTLP/Langfuse 配置推导。"""
    from types import SimpleNamespace

    from app.core.telemetry import get_telemetry_status, resolve_otlp_export_config

    # 1. Langfuse 三件套自动推导 OTLP Traces 端点与 Basic Auth
    resolved = resolve_otlp_export_config(
        SimpleNamespace(
            OTEL_SERVICE_NAME="y-point",
            OTEL_EXPORTER_OTLP_ENDPOINT=None,
            OTEL_EXPORTER_OTLP_HEADERS=None,
            LANGFUSE_HOST="https://cloud.langfuse.com/",
            LANGFUSE_PUBLIC_KEY="pk_test",
            LANGFUSE_SECRET_KEY="sk_test",
        )
    )
    assert resolved["backend"] == "langfuse"
    assert resolved["endpoint"] == "https://cloud.langfuse.com/api/public/otel/v1/traces"
    assert resolved["headers"]["Authorization"].startswith("Basic ")

    # 2. 默认关闭遥测，零额外开销
    default_status = get_telemetry_status()
    assert default_status["enabled"] is False
    assert default_status["backend"] == "disabled"

    # 3. 端到端验证 /api/v1/runs/analytics 聚合运行与点踩回流
    _force_demo_snapshot(monkeypatch)
    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = ""
        try:
            sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "内置观测分析测试"}).json()["data"]["session_uid"]
            run_resp = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_uid,
                    "messages": [{"id": "m_obs_1", "role": "user", "content": "请简要总结内置观测看板的能力"}],
                    "forwardedProps": {
                        "thinking_mode": "auto",
                        "idempotency_key": f"obs_{sess_uid[-6:]}",
                    },
                },
            )
            assert run_resp.status_code == 200, run_resp.text

            detail = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
            asst_msg = next(m for m in detail["messages"] if m["role"] == "assistant")
            msg_uid = asst_msg["message_uid"]

            fb_resp = client.put(
                f"/api/v1/sessions/{sess_uid}/messages/{msg_uid}/feedback",
                headers=headers,
                json={
                    "rating": "dislike",
                    "tags": ["不够准确"],
                    "reason": "缺少具体数据",
                },
            )
            assert fb_resp.status_code == 200, fb_resp.text

            analytics_resp = client.get("/api/v1/runs/analytics?days=7", headers=headers)
            assert analytics_resp.status_code == 200, analytics_resp.text
            data = analytics_resp.json()["data"]

            overview = data["overview"]
            assert overview["total_runs"] >= 1
            assert overview["dislikes"] >= 1
            assert len(data["daily_trend"]) >= 1
            assert len(data["by_agent"]) >= 1
            assert len(data["by_model"]) >= 1
            assert any(
                item["message_uid"] == msg_uid and "不够准确" in item["tags"] and item["reason"] == "缺少具体数据"
                for item in data["recent_dislikes"]
            )
            assert data["telemetry"]["enabled"] is False
        finally:
            if sess_uid:
                client.delete(f"/api/v1/sessions/{sess_uid}", headers=headers)
