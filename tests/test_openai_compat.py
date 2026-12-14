# @Time    : 2026-12-14 21:00:00
# @Author  : yangyuexiong
# @File    : test_openai_compat.py

"""OpenAI 兼容网关端到端测试：覆盖 API Key 鉴权、RBAC 隔离、流式/非流式、官方 OpenAI SDK、有状态续聊与 Ask User 优雅降级。"""

from collections.abc import AsyncIterator
import json
import os

from fastapi.testclient import TestClient
from openai import OpenAI
from pydantic_ai import ModelMessage
from pydantic_ai.messages import ModelRequest
from pydantic_ai.models.function import AgentInfo, DeltaThinkingPart, DeltaToolCall, FunctionModel
import shortuuid

from app.main import create_app
from app.runtime.engine import pydantic_runner
from app.services.runs import run_service

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")


def _login_headers(client: TestClient, username: str = "admin", password: str = "admin123") -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    token = resp.json()["data"]["token"]
    return {"Authorization": f"Bearer {token}"}


def _create_api_key(client: TestClient, headers: dict[str, str], name: str = "openai-compat-test") -> str:
    resp = client.post(
        "/api/v1/auth/api-keys",
        headers=headers,
        json={"name": name, "scopes": ["*"], "expires_in_days": 30},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["data"]["api_key"]


def _patch_function_model(monkeypatch, model_obj):
    real_build_snapshot = run_service.build_agent_config_snapshot

    async def fake_snapshot(*args, **kwargs):
        snap = await real_build_snapshot(*args, **kwargs)
        snap["model"] = {
            **snap["model"],
            "provider_uid": "prv_fake_oai_gw",
            "provider_code": "openai_gw",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19995/v1",
            "model_code": "fake-oai-gw-model",
            "display_name": "Fake OAI GW",
            "supports_vision": False,
            "supports_reasoning": True,
        }
        snap["runtime_settings"] = {
            **(snap.get("runtime_settings") or {}),
            "enable_subagent_delegation": False,
            "max_subagent_depth": 1,
        }
        return snap

    async def fake_creds(_provider_uid: str):
        return "sk-test-oai-gw", "http://127.0.0.1:19995/v1", "openai_compatible"

    async def fake_cfg(_provider_uid: str):
        return {
            "provider_code": "openai_gw",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19995/v1",
            "api_key": "sk-test-oai-gw",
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


def test_openai_models_list_retrieve_and_rbac_isolation():
    """验证 /v1/models、/api/v1/models、单模型查询、yp_sk_ 鉴权及私有 Agent 多用户隔离。"""
    suffix = shortuuid.uuid()[:6].lower()
    other_username = f"oai_u_{suffix}"

    with TestClient(create_app()) as client:
        admin_headers = _login_headers(client)
        admin_key = _create_api_key(client, admin_headers, name=f"admin-oai-{suffix}")
        admin_key_headers = {"Authorization": f"Bearer {admin_key}"}

        # 创建管理员私有 Agent
        models_list = client.get("/api/v1/llm/models?page=1&page_size=50", headers=admin_headers).json()["data"]["items"]
        primary_model_uid = models_list[0]["model_uid"]
        priv_code = f"priv_oai_{suffix}"
        create_ag = client.post(
            "/api/v1/agents",
            headers=admin_headers,
            json={
                "code": priv_code,
                "name": "私有架构师",
                "visibility": "private",
                "model_uid": primary_model_uid,
            },
        )
        assert create_ag.status_code == 201, create_ag.text

        # 创建普通用户及其 API Key
        create_u = client.post(
            "/api/v1/users",
            headers=admin_headers,
            json={"username": other_username, "password": "UserPass123!", "nickname": "OAI隔离用户"},
        )
        assert create_u.status_code == 201, create_u.text
        other_headers = _login_headers(client, other_username, "UserPass123!")
        other_key = _create_api_key(client, other_headers, name=f"other-oai-{suffix}")
        other_key_headers = {"Authorization": f"Bearer {other_key}"}

        # 1. 无效 Key 返回 401
        bad = client.get("/v1/models", headers={"Authorization": "Bearer yp_sk_invalid_token_123"})
        assert bad.status_code == 401

        # 2. 管理员通过 /v1/models 与 /api/v1/models 均可看到默认 Agent 与私有 Agent
        r_admin = client.get("/v1/models", headers=admin_key_headers)
        assert r_admin.status_code == 200, r_admin.text
        body_admin = r_admin.json()
        assert body_admin["object"] == "list"
        admin_ids = {m["id"] for m in body_admin["data"]}
        assert f"yp-agent/{priv_code}" in admin_ids
        default_item = next(m for m in body_admin["data"] if m["y_point"]["is_default"])
        assert default_item["owned_by"] == "y-point"

        r_alias = client.get("/api/v1/models", headers=admin_key_headers)
        assert r_alias.status_code == 200
        assert r_alias.json()["object"] == "list"

        # 3. 检索含斜杠的模型 ID
        r_one = client.get(f"/v1/models/yp-agent/{priv_code}", headers=admin_key_headers)
        assert r_one.status_code == 200, r_one.text
        assert r_one.json()["id"] == f"yp-agent/{priv_code}"

        # 4. 普通用户看不到管理员私有 Agent，查询返回 404 标准 OpenAI 错误
        r_other = client.get("/v1/models", headers=other_key_headers)
        assert r_other.status_code == 200
        other_ids = {m["id"] for m in r_other.json()["data"]}
        assert default_item["id"] in other_ids
        assert f"yp-agent/{priv_code}" not in other_ids

        r_forbidden = client.get(f"/v1/models/yp-agent/{priv_code}", headers=other_key_headers)
        assert r_forbidden.status_code == 404
        assert r_forbidden.json()["error"]["code"] == "model_not_found"


def test_openai_chat_completions_non_streaming_with_history_and_system(monkeypatch):
    """验证非流式 /v1/chat/completions 保留多轮历史与 system 指令，返回标准结构、reasoning_content 与 usage。"""
    captured = {"instructions": "", "history_texts": []}

    async def stream_fn(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaThinkingPart]]:
        captured["instructions"] = str(getattr(info, "instructions", "") or "")
        for msg in messages:
            for part in getattr(msg, "parts", []):
                captured["history_texts"].append(str(getattr(part, "content", "")))
        yield {0: DeltaThinkingPart(content="先回顾前序 Redis 讨论，再给出精简结论。")}
        yield "基于你上一轮提到的 Redis 方案，建议开启 AOF everysec 持久化。"

    _patch_function_model(monkeypatch, FunctionModel(stream_function=stream_fn))

    with TestClient(create_app()) as client:
        admin_headers = _login_headers(client)
        api_key = _create_api_key(client, admin_headers, name="oai-nonstream")
        key_headers = {"Authorization": f"Bearer {api_key}"}

        resp = client.post(
            "/v1/chat/completions",
            headers=key_headers,
            json={
                "model": "yp-agent/default",
                "stream": False,
                "thinking_mode": "enabled",
                "messages": [
                    {"role": "system", "content": "请务必使用中文并在回答中突出运维建议。"},
                    {"role": "user", "content": "我们缓存层准备选 Redis"},
                    {"role": "assistant", "content": "好的，Redis 适合高频低延迟缓存场景。"},
                    {"role": "user", "content": [{"type": "text", "text": "那持久化怎么配？"}]},
                ],
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.headers.get("X-Session-Uid")
        assert resp.headers.get("X-Run-Uid")
        data = resp.json()

        assert data["object"] == "chat.completion"
        assert data["id"].startswith("chatcmpl-")
        assert data["model"].startswith("yp-agent/")
        choice = data["choices"][0]
        assert choice["finish_reason"] == "stop"
        assert choice["message"]["role"] == "assistant"
        assert "AOF everysec" in choice["message"]["content"]
        assert "Redis 讨论" in (choice["message"].get("reasoning_content") or "")
        assert data["usage"]["total_tokens"] > 0

        joined_hist = "\n".join(captured["history_texts"])
        assert "缓存层准备选 Redis" in joined_hist
        assert "持久化怎么配" in joined_hist
        assert "突出运维建议" in captured["instructions"]

        # 确认运行记录可被 Run Inspector 完整回溯
        tree = client.get(f"/api/v1/runs/{resp.headers['X-Run-Uid']}/tree", headers=key_headers)
        assert tree.status_code == 200
        assert tree.json()["data"]["runs"][0]["state"] == "completed"


def test_openai_sdk_streaming_and_non_streaming_compatibility(monkeypatch):
    """使用官方 openai.OpenAI Python SDK 直接对接 Y-Point /v1，验证 models.list()、流式与非流式原生兼容。"""
    async def stream_fn(
        _messages: list[ModelMessage], _info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaThinkingPart]]:
        yield {0: DeltaThinkingPart(content="SDK 推理思考片段。")}
        yield "你好，"
        yield "欢迎通过 OpenAI SDK 直连 Y-Point！"

    _patch_function_model(monkeypatch, FunctionModel(stream_function=stream_fn))

    with TestClient(create_app()) as test_client:
        admin_headers = _login_headers(test_client)
        api_key = _create_api_key(test_client, admin_headers, name="oai-official-sdk")

        # 将官方 OpenAI SDK 指向内存中的 FastAPI TestClient
        sdk_client = OpenAI(
            api_key=api_key,
            base_url="http://testserver/v1",
            http_client=test_client,
        )

        # 1. 官方 SDK models.list()
        model_page = sdk_client.models.list()
        model_ids = [m.id for m in model_page.data]
        assert len(model_ids) >= 1
        target_model = model_ids[0]
        assert target_model.startswith("yp-agent/")

        # 2. 官方 SDK 非流式调用
        comp = sdk_client.chat.completions.create(
            model=target_model,
            messages=[{"role": "user", "content": "测试非流式 SDK"}],
            stream=False,
        )
        assert comp.object == "chat.completion"
        assert "直连 Y-Point" in (comp.choices[0].message.content or "")
        assert comp.usage is not None and comp.usage.total_tokens > 0

        # 3. 官方 SDK 流式调用（含 include_usage）
        stream = sdk_client.chat.completions.create(
            model=target_model,
            messages=[{"role": "user", "content": "测试流式 SDK"}],
            stream=True,
            stream_options={"include_usage": True},
        )
        text_chunks: list[str] = []
        reasoning_chunks: list[str] = []
        final_usage = None
        for chunk in stream:
            if chunk.usage is not None:
                final_usage = chunk.usage
            if chunk.choices:
                delta = chunk.choices[0].delta
                if delta.content:
                    text_chunks.append(delta.content)
                rc = getattr(delta, "reasoning_content", None)
                if rc:
                    reasoning_chunks.append(rc)

        assert "".join(text_chunks) == "你好，欢迎通过 OpenAI SDK 直连 Y-Point！"
        assert "SDK 推理思考片段" in "".join(reasoning_chunks)
        assert final_usage is not None and final_usage.total_tokens > 0


def test_openai_stateful_session_and_ask_user_waiting_resume_graceful_response(monkeypatch):
    """验证 X-Session-Uid 有状态复用会话，以及 Agent 调用 ask_user 暂停时返回可读确认提示而不挂起。"""
    call_idx = {"n": 0}
    seen_turn2_history: list[str] = []

    async def stream_fn(
        messages: list[ModelMessage], _info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            yield "记住啦，你的项目代号是 Apollo-9。"
            return
        if call_idx["n"] == 2:
            for msg in messages:
                if isinstance(msg, ModelRequest):
                    for part in msg.parts:
                        seen_turn2_history.append(str(getattr(part, "content", "")))
            yield "你刚才说的项目代号是 Apollo-9。"
            return
        yield {
            0: DeltaToolCall(
                name="ask_user",
                json_args=json.dumps(
                    {
                        "title": "确认部署区域",
                        "question": "请选择目标上线区域？",
                        "options": ["华东一区", "华北二区"],
                    },
                    ensure_ascii=False,
                ),
                tool_call_id="tc_oai_ask_1",
            )
        }

    _patch_function_model(monkeypatch, FunctionModel(stream_function=stream_fn))

    with TestClient(create_app()) as client:
        admin_headers = _login_headers(client)
        api_key = _create_api_key(client, admin_headers, name="oai-stateful")
        key_headers = {"Authorization": f"Bearer {api_key}"}

        # 第 1 轮：自动创建会话
        r1 = client.post(
            "/v1/chat/completions",
            headers=key_headers,
            json={"model": "yp-agent/default", "messages": [{"role": "user", "content": "记住我的项目代号是 Apollo-9"}]},
        )
        assert r1.status_code == 200, r1.text
        sess_uid = r1.headers["X-Session-Uid"]
        assert "Apollo-9" in r1.json()["choices"][0]["message"]["content"]

        # 第 2 轮：带 X-Session-Uid 复用同一服务端会话
        r2 = client.post(
            "/v1/chat/completions",
            headers={**key_headers, "X-Session-Uid": sess_uid},
            json={"model": "yp-agent/default", "messages": [{"role": "user", "content": "我刚才说项目代号是什么？"}]},
        )
        assert r2.status_code == 200, r2.text
        assert r2.headers["X-Session-Uid"] == sess_uid
        assert any("Apollo-9" in txt for txt in seen_turn2_history)

        # 第 3 轮：触发 ask_user 暂停时，非流式接口优雅返回问题与选项提示（不挂起）
        r3 = client.post(
            "/v1/chat/completions",
            headers=key_headers,
            json={"model": "yp-agent/default", "messages": [{"role": "user", "content": "帮我直接发布上线"}]},
        )
        assert r3.status_code == 200, r3.text
        assert r3.headers.get("X-Run-Outcome") == "waiting_resume"
        content3 = r3.json()["choices"][0]["message"]["content"]
        assert "确认部署区域" in content3
        assert "华东一区" in content3
        assert "华北二区" in content3
