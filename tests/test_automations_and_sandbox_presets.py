# @Time    : 2026-12-15 11:00:00
# @Author  : yangyuexiong
# @File    : test_automations_and_sandbox_presets.py

"""定时自动化 Agent 任务、群机器人 Webhook 推送与预制 Python 沙箱镜像模板（方案 1）离线自动化测试。"""

import asyncio
from collections.abc import AsyncIterator
import json
import os
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelMessage, ModelRequest, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
import shortuuid
from sqlalchemy import select

from app.core.config import get_config
from app.db.session import AsyncSessionLocal
from app.main import create_app
from app.models.runs.run_tool_invocation import RunToolInvocation
from app.runtime.engine import pydantic_runner
from app.runtime.harness import automation_toolset
from app.services.automations import webhook_notifier
from app.services.runs import run_service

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
            "provider_uid": "prv_fake_auto",
            "provider_code": "openai_auto",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19995/v1",
            "model_code": "fake-auto-model",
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
        return "sk-test-auto", "http://127.0.0.1:19995/v1", "openai_compatible"

    async def fake_cfg(_provider_uid: str):
        return {
            "provider_code": "openai_auto",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19995/v1",
            "api_key": "sk-test-auto",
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


def test_sandbox_image_presets_and_whitelist():
    """验证方案 1 预制业务 Python 镜像模板文件、默认白名单配置及 /api/v1/tools/sandbox/status 暴露字段。"""
    repo_root = Path(__file__).resolve().parents[1]
    dockerfile = repo_root / "docker" / "sandbox-python" / "Dockerfile"
    build_script = repo_root / "scripts" / "build_sandbox_image.sh"

    assert dockerfile.is_file(), "缺少 docker/sandbox-python/Dockerfile"
    assert build_script.is_file(), "缺少 scripts/build_sandbox_image.sh"
    assert os.access(build_script, os.X_OK), "scripts/build_sandbox_image.sh 应具备可执行权限"

    df_text = dockerfile.read_text(encoding="utf-8")
    for pkg in ("pandas", "openpyxl", "python-docx", "pypdf", "httpx", "matplotlib"):
        assert pkg in df_text, f"Dockerfile 缺少常用库 {pkg}"

    conf = get_config()
    assert "yp-sandbox-py:3.12" in conf.SANDBOX_ALLOWED_IMAGES

    app = create_app()
    with TestClient(app) as client:
        headers = _login_headers(client)
        resp = client.get("/api/v1/tools/sandbox/status", headers=headers)
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert "yp-sandbox-py:3.12" in data["allowed_images"]
        presets = data.get("image_presets") or []
        preset_map = {item["image"]: item for item in presets}
        assert "yp-sandbox-py:3.12" in preset_map
        yp_preset = preset_map["yp-sandbox-py:3.12"]
        assert yp_preset["recommended"] is True
        assert yp_preset["dockerfile_path"] == "docker/sandbox-python/Dockerfile"
        assert "build_sandbox_image.sh" in (yp_preset["build_command"] or "")
        assert "pandas" in yp_preset["packages"]


def test_webhook_payload_signing_and_ssrf_guard():
    """验证 5 大群机器人通道报文、HMAC 签名、推送策略过滤及私网 SSRF 拦截。"""
    masked = webhook_notifier.mask_webhook_url("https://open.feishu.cn/open-apis/bot/v2/hook/abcdef1234567890")
    assert "open.feishu.cn" in masked
    assert "abcdef1234567890" not in masked

    assert webhook_notifier.should_send_notification("always", run_state="completed", summary="ok")[0] is True
    assert webhook_notifier.should_send_notification("on_error", run_state="completed", summary="ok")[0] is False
    assert webhook_notifier.should_send_notification("on_error", run_state="failed", summary="boom")[0] is True
    assert webhook_notifier.should_send_notification("on_keyword", run_state="completed", summary="今日无异常", keywords=["告警", "故障"])[0] is False
    assert webhook_notifier.should_send_notification("on_keyword", run_state="completed", summary="监控发现CPU告警", keywords=["告警", "故障"])[0] is True
    assert webhook_notifier.should_send_notification("on_keyword", run_state="completed", summary="Alert: latency high", keywords=["alert"])[0] is True

    common_kwargs: dict[str, Any] = {
        "task_uid": "auto_test123",
        "task_name": "每日巡检",
        "agent_name": "运维助手",
        "run_uid": "run_abc",
        "session_uid": "sess_abc",
        "run_state": "completed",
        "summary": "所有服务健康，CPU 均值 18%。",
        "duration_ms": 850,
        "artifacts": [{"name": "daily_report.md"}],
        "triggered_at": "2026-12-15 08:30:00",
        "secret": "my-signing-secret",
    }

    # 1. Feishu
    url, headers, body = webhook_notifier.build_webhook_request(
        webhook_type="feishu",
        webhook_url="https://93.184.216.34/open-apis/bot/v2/hook/token",
        **common_kwargs,
    )
    assert url.startswith("https://93.184.216.34")
    assert body["msg_type"] == "interactive"
    assert body.get("timestamp") and body.get("sign")
    assert headers["Content-Type"].startswith("application/json")

    # 2. WeCom
    _, _, body_wecom = webhook_notifier.build_webhook_request(
        webhook_type="wecom",
        webhook_url="https://93.184.216.34/cgi-bin/webhook/send?key=xxx",
        **common_kwargs,
    )
    assert body_wecom["msgtype"] == "markdown"
    assert "每日巡检" in body_wecom["markdown"]["content"]

    # 3. DingTalk
    dt_url, _, body_dt = webhook_notifier.build_webhook_request(
        webhook_type="dingtalk",
        webhook_url="https://93.184.216.34/robot/send?access_token=abc",
        **common_kwargs,
    )
    assert "timestamp=" in dt_url and "sign=" in dt_url
    assert body_dt["msgtype"] == "markdown"

    # 4. Slack
    _, _, body_slack = webhook_notifier.build_webhook_request(
        webhook_type="slack",
        webhook_url="https://93.184.216.34/services/T00/B00/XXX",
        **common_kwargs,
    )
    assert isinstance(body_slack.get("blocks"), list) and len(body_slack["blocks"]) >= 1
    slack_section_text = body_slack["blocks"][0]["text"]["text"]
    assert "每日巡检" in slack_section_text
    assert "daily_report.md" in slack_section_text

    # 5. Custom
    _, headers_custom, body_custom = webhook_notifier.build_webhook_request(
        webhook_type="custom",
        webhook_url="https://93.184.216.34/hooks/ypoint",
        **common_kwargs,
    )
    assert body_custom["event"] == "scheduled_task.finished"
    assert headers_custom.get("X-YPoint-Signature", "").startswith("sha256=")

    # SSRF 拦截测试（内网与本机地址必须拦截且不发网络请求）
    async def _check_ssrf():
        for bad_url in ("http://127.0.0.1:9000/hook", "http://192.168.1.10/hook", "http://169.254.169.254/latest/meta-data/"):
            res = await webhook_notifier.send_webhook_notification(
                webhook_type="custom",
                webhook_url=bad_url,
                task_uid="auto_ssrf",
                task_name="SSRF 拦截测试",
                agent_name="Agent",
                run_uid=None,
                session_uid=None,
                run_state="completed",
                summary="test",
            )
            assert res["ok"] is False
            assert "校验未通过" in (res["error"] or "")

    asyncio.run(_check_ssrf())


def test_scheduled_task_crud_rbac_trigger_unattended_guard_and_webhook(monkeypatch):
    """端到端验证定时任务 CRUD、多租户 RBAC 隔离、无人值守禁 ask_user 护栏、fixed_session 复用与模拟飞书推送。"""
    captured_tool_names: list[list[str]] = []
    sent_webhooks: list[dict[str, Any]] = []

    async def fake_stream(_messages: list[ModelMessage], agent_info: AgentInfo) -> AsyncIterator[str]:
        captured_tool_names.append([t.name for t in agent_info.function_tools])
        yield "【自动早报】今日系统指标全部正常，未发现异常告警。"

    fake_model = FunctionModel(stream_function=fake_stream)
    _patch_real_function_model(monkeypatch, fake_model)

    class _FakeResp:
        status_code = 200
        text = '{"code": 0, "msg": "ok"}'

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url: str, *, content: bytes, headers: dict[str, str]):
            sent_webhooks.append(
                {
                    "url": url,
                    "headers": dict(headers),
                    "body": json.loads(content.decode("utf-8")),
                }
            )
            return _FakeResp()

    monkeypatch.setattr(webhook_notifier.httpx, "AsyncClient", _FakeAsyncClient)

    app = create_app()
    with TestClient(app) as client:
        admin_headers = _login_headers(client)

        # 1. 查询调度器状态
        st_resp = client.get("/api/v1/automations/status", headers=admin_headers)
        assert st_resp.status_code == 200, st_resp.text
        st_data = st_resp.json()["data"]
        assert "scheduler_enabled" in st_data and "active_jobs_count" in st_data

        # 获取默认 Agent
        ag_resp = client.get("/api/v1/agents?page=1&page_size=20", headers=admin_headers)
        assert ag_resp.status_code == 200, ag_resp.text
        agents = ag_resp.json()["data"]["items"]
        assert len(agents) > 0
        agent_uid = agents[0]["agent_uid"]

        # 2. 非法 Cron 与内网 Webhook URL 应被拒绝
        bad_cron = client.post(
            "/api/v1/automations",
            headers=admin_headers,
            json={
                "name": "非法 Cron 测试",
                "agent_uid": agent_uid,
                "prompt": "ping",
                "trigger_type": "cron",
                "cron_expression": "not-a-cron",
            },
        )
        assert bad_cron.status_code == 400

        bad_hook = client.post(
            "/api/v1/automations",
            headers=admin_headers,
            json={
                "name": "非法内网 Webhook 测试",
                "agent_uid": agent_uid,
                "prompt": "ping",
                "trigger_type": "cron",
                "cron_expression": "30 8 * * *",
                "webhook_type": "feishu",
                "webhook_url": "http://127.0.0.1:9999/hook",
            },
        )
        assert bad_hook.status_code == 400

        # 3. 正常创建定时任务（fixed_session + 飞书群机器人 + HMAC 密钥）
        create_resp = client.post(
            "/api/v1/automations",
            headers=admin_headers,
            json={
                "name": f"早报巡检_{shortuuid.uuid()[:6]}",
                "description": "自动化端到端测试任务",
                "agent_uid": agent_uid,
                "prompt": "请输出今日系统巡检摘要。",
                "thinking_mode": "disabled",
                "enable_web_search": False,
                "trigger_type": "cron",
                "cron_expression": "30 8 * * *",
                "timezone": "Asia/Shanghai",
                "session_mode": "fixed_session",
                "webhook_type": "feishu",
                "webhook_url": "https://93.184.216.34/open-apis/bot/v2/hook/secret_token_987654",
                "webhook_secret": "feishu-hmac-secret",
                "notify_policy": "always",
                "is_enabled": True,
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        task = create_resp.json()["data"]
        task_uid = task["task_uid"]
        assert task["has_webhook_url"] is True
        assert task["has_webhook_secret"] is True
        assert "secret_token_987654" not in (task["webhook_url_masked"] or "")
        assert task["next_run_at"] is not None

        # 4. 创建普通用户并校验多租户 RBAC 隔离
        member_username = f"auto_member_{shortuuid.uuid()[:6]}"
        u_resp = client.post(
            "/api/v1/users",
            headers=admin_headers,
            json={"username": member_username, "password": "MemberPass123!", "nickname": "成员测试"},
        )
        assert u_resp.status_code in (200, 201), u_resp.text
        member_headers = _login_headers(client, username=member_username, password="MemberPass123!")

        m_list = client.get("/api/v1/automations", headers=member_headers)
        assert m_list.status_code == 200
        assert all(item["task_uid"] != task_uid for item in m_list.json()["data"]["items"])
        assert client.put(f"/api/v1/automations/{task_uid}", headers=member_headers, json={"name": "越权修改"}).status_code == 403
        assert client.post(f"/api/v1/automations/{task_uid}/trigger?wait=true", headers=member_headers).status_code == 403
        assert client.post(f"/api/v1/automations/{task_uid}/test-webhook", headers=member_headers).status_code == 403
        assert client.get(f"/api/v1/automations/{task_uid}/runs", headers=member_headers).status_code == 403
        assert client.delete(f"/api/v1/automations/{task_uid}", headers=member_headers).status_code == 403

        # 5. 测试群机器人连通性推送
        test_wh = client.post(f"/api/v1/automations/{task_uid}/test-webhook", headers=admin_headers)
        assert test_wh.status_code == 200, test_wh.text
        assert test_wh.json()["data"]["ok"] is True
        assert test_wh.json()["data"]["channel"] == "feishu"
        assert len(sent_webhooks) == 1
        assert sent_webhooks[0]["body"]["msg_type"] == "interactive"
        assert sent_webhooks[0]["body"].get("sign")

        # 6. 第 1 次立即试跑（wait=true），校验无人值守护栏 + 结果摘要 + 飞书推送
        trig1 = client.post(f"/api/v1/automations/{task_uid}/trigger?wait=true", headers=admin_headers)
        assert trig1.status_code == 200, trig1.text
        res1 = trig1.json()["data"]
        assert res1["state"] == "completed"
        assert res1["notify_status"] == "sent"
        assert "自动早报" in (res1["summary"] or "")
        assert len(captured_tool_names) == 1
        assert "ask_user" not in captured_tool_names[0], "无人值守定时任务绝不能挂载 ask_user 工具"
        for auto_tool in automation_toolset.AUTOMATION_TOOL_NAMES:
            assert auto_tool not in captured_tool_names[0], f"无人值守定时任务绝不能递归挂载 {auto_tool}"
        assert len(sent_webhooks) == 2

        # 7. 第 2 次立即试跑，校验 fixed_session 复用同一个 session_uid
        trig2 = client.post(f"/api/v1/automations/{task_uid}/trigger?wait=true", headers=admin_headers)
        assert trig2.status_code == 200, trig2.text
        res2 = trig2.json()["data"]
        assert res2["state"] == "completed"
        assert res2["session_uid"] == res1["session_uid"]
        assert res2["run_uid"] != res1["run_uid"]
        assert len(sent_webhooks) == 3

        # 8. 校验任务详情计数与执行历史列表
        list_resp = client.get("/api/v1/automations", headers=admin_headers)
        assert list_resp.status_code == 200
        matched_tasks = [t for t in list_resp.json()["data"]["items"] if t["task_uid"] == task_uid]
        assert len(matched_tasks) == 1
        assert matched_tasks[0]["run_count"] == 2
        assert matched_tasks[0]["last_run_uid"] == res2["run_uid"]
        assert matched_tasks[0]["last_notify_status"] == "sent"

        runs_resp = client.get(f"/api/v1/automations/{task_uid}/runs?limit=10", headers=admin_headers)
        assert runs_resp.status_code == 200, runs_resp.text
        runs = runs_resp.json()["data"]["items"]
        assert len(runs) == 2
        assert all(r["trigger_type"] == "scheduled" for r in runs)

        # 9. 更新任务（切换 interval、清空签名密钥、暂停调度）
        upd_resp = client.put(
            f"/api/v1/automations/{task_uid}",
            headers=admin_headers,
            json={
                "trigger_type": "interval",
                "interval_minutes": 30,
                "clear_webhook_secret": True,
                "is_enabled": False,
            },
        )
        assert upd_resp.status_code == 200, upd_resp.text
        upd_data = upd_resp.json()["data"]
        assert upd_data["trigger_type"] == "interval"
        assert upd_data["interval_minutes"] == 30
        assert upd_data["has_webhook_secret"] is False
        assert upd_data["is_enabled"] is False
        assert upd_data["next_run_at"] is None

        # 10. 删除任务
        del_resp = client.delete(f"/api/v1/automations/{task_uid}", headers=admin_headers)
        assert del_resp.status_code == 200
        after_del = client.get("/api/v1/automations", headers=admin_headers).json()["data"]["items"]
        assert all(t["task_uid"] != task_uid for t in after_del)


def test_conversational_automation_toolset_unit_and_rbac():
    """验证对话内置定时任务工具集：相对延迟 delay_minutes、@子Agent 继承、参数脱敏、错误处理与跨用户 RBAC 隔离。"""
    sanitized = automation_toolset.sanitize_automation_tool_args(
        "create_scheduled_task",
        {
            "name": "测试脱敏",
            "webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/secret_token_xyz123",
            "webhook_secret": "super-secret-value",
        },
    )
    assert sanitized["webhook_secret"] == "***"
    assert "secret_token_xyz123" not in sanitized["webhook_url"]

    app = create_app()
    with TestClient(app) as client:
        admin_headers = _login_headers(client)
        agents = client.get("/api/v1/agents?page=1&page_size=20", headers=admin_headers).json()["data"]["items"]
        assert len(agents) >= 1
        default_agent_uid = agents[0]["agent_uid"]
        sub_uid = agents[1]["agent_uid"] if len(agents) > 1 else None

        member_username = f"conv_auto_m_{shortuuid.uuid()[:6]}"
        u_resp = client.post(
            "/api/v1/users",
            headers=admin_headers,
            json={"username": member_username, "password": "MemberPass123!", "nickname": "对话定时成员"},
        )
        assert u_resp.status_code in (200, 201), u_resp.text
        member_id = int(u_resp.json()["data"]["id"])
        admin_id = int(client.get("/api/v1/auth/me", headers=admin_headers).json()["data"]["id"])

        async def _run_checks():
            # 1. 缺少 webhook_url 时给出友好提示而非抛异常
            miss_wh = await automation_toolset.execute_create_scheduled_task_tool(
                owner_id=admin_id,
                default_agent_uid=default_agent_uid,
                default_enable_web_search=True,
                default_thinking_mode="auto",
                pinned_subagent_uids=[],
                name="缺地址测试",
                prompt="总结动态",
                trigger_type="cron",
                cron_expression="30 8 * * *",
                webhook_type="feishu",
            )
            assert miss_wh["ok"] is False
            assert "webhook_url" in miss_wh["error"]

            # 2. 内网 SSRF 地址被拒绝
            ssrf_res = await automation_toolset.execute_create_scheduled_task_tool(
                owner_id=admin_id,
                default_agent_uid=default_agent_uid,
                default_enable_web_search=True,
                default_thinking_mode="auto",
                pinned_subagent_uids=[],
                name="内网拦截测试",
                prompt="总结动态",
                trigger_type="cron",
                cron_expression="30 8 * * *",
                webhook_type="custom",
                webhook_url="http://127.0.0.1:9000/hook",
            )
            assert ssrf_res["ok"] is False

            # 3. 相对延迟 delay_minutes=15 自动转为 date + run_at，并继承 pinned_subagent_uids
            task_name = f"十分钟提醒_{shortuuid.uuid()[:6]}"
            created = await automation_toolset.execute_create_scheduled_task_tool(
                owner_id=admin_id,
                default_agent_uid=default_agent_uid,
                default_enable_web_search=True,
                default_thinking_mode="auto",
                pinned_subagent_uids=[sub_uid] if sub_uid else [],
                name=task_name,
                prompt="检查发布状态并汇报结果",
                trigger_type="date",
                delay_minutes=15,
            )
            assert created["ok"] is True, created
            assert created["action"] == "created"
            assert created["manage_url"] == "/automations"
            t_card = created["task"]
            assert t_card["trigger_type"] == "date"
            assert t_card["run_at"] is not None
            assert t_card["next_run_at"] is not None

            # 4. 普通成员无法查看、修改或删除管理员的定时任务
            m_list = await automation_toolset.execute_list_scheduled_tasks_tool(owner_id=member_id, query=task_name)
            assert m_list["ok"] is True
            assert all(item["task_uid"] != t_card["task_uid"] for item in m_list["tasks"])

            m_upd = await automation_toolset.execute_update_scheduled_task_tool(
                owner_id=member_id,
                task_uid=t_card["task_uid"],
                is_enabled=False,
            )
            assert m_upd["ok"] is False

            # 5. 本人按任务名称暂停再删除
            upd = await automation_toolset.execute_update_scheduled_task_tool(
                owner_id=admin_id,
                task_uid=task_name,
                is_enabled=False,
            )
            assert upd["ok"] is True, upd
            assert upd["task"]["is_enabled"] is False
            assert upd["task"]["next_run_at"] is None

            deleted = await automation_toolset.execute_delete_scheduled_task_tool(
                owner_id=admin_id,
                task_uid=task_name,
            )
            assert deleted["ok"] is True, deleted
            assert deleted["action"] == "deleted"

        asyncio.run(_run_checks())


def test_chat_semantic_create_manage_scheduled_task_e2e(monkeypatch):
    """端到端验证在 /chat 对话中通过语义调用 create/list/update/delete 定时任务工具，并校验审计入参脱敏与卡片 JSON 持久化。"""
    mounted_tools_per_turn: list[list[str]] = []
    task_name = f"语义早报_{shortuuid.uuid()[:6]}"
    turn_phase = {"mode": "create"}

    def _has_tool_return(messages: list[ModelMessage], tool_name: str) -> bool:
        for msg in messages:
            if isinstance(msg, ModelRequest):
                for part in msg.parts:
                    if isinstance(part, ToolReturnPart) and part.tool_name == tool_name:
                        return True
        return False

    async def fake_stream(messages: list[ModelMessage], agent_info: AgentInfo) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        mounted_tools_per_turn.append([t.name for t in agent_info.function_tools])
        if turn_phase["mode"] == "create":
            if not _has_tool_return(messages, "create_scheduled_task"):
                yield {
                    0: DeltaToolCall(
                        name="create_scheduled_task",
                        json_args=json.dumps(
                            {
                                "name": task_name,
                                "prompt": "每天早 8:30 联网汇总 AI 开源社区 3 条重要进展",
                                "trigger_type": "cron",
                                "cron_expression": "30 8 * * *",
                                "webhook_type": "feishu",
                                "webhook_url": "https://93.184.216.34/open-apis/bot/v2/hook/chat_secret_token_777",
                                "webhook_secret": "chat-feishu-secret",
                            },
                            ensure_ascii=False,
                        ),
                        tool_call_id="call_create_auto_1",
                    )
                }
                return
            yield f"已为你创建定时任务「{task_name}」，每天 08:30 自动执行，可前往 [定时任务控制台](/automations) 查看。"
            return

        # 第二轮：先查询 -> 再按名称暂停 -> 再按名称删除
        if not _has_tool_return(messages, "list_scheduled_tasks"):
            yield {
                0: DeltaToolCall(
                    name="list_scheduled_tasks",
                    json_args=json.dumps({"query": task_name}, ensure_ascii=False),
                    tool_call_id="call_list_auto_2",
                )
            }
            return
        if not _has_tool_return(messages, "update_scheduled_task"):
            yield {
                0: DeltaToolCall(
                    name="update_scheduled_task",
                    json_args=json.dumps({"task_uid": task_name, "is_enabled": False}, ensure_ascii=False),
                    tool_call_id="call_update_auto_2",
                )
            }
            return
        if not _has_tool_return(messages, "delete_scheduled_task"):
            yield {
                0: DeltaToolCall(
                    name="delete_scheduled_task",
                    json_args=json.dumps({"task_uid": task_name}, ensure_ascii=False),
                    tool_call_id="call_delete_auto_2",
                )
            }
            return
        yield f"已查询、暂停并清理测试定时任务「{task_name}」。"

    fake_model = FunctionModel(stream_function=fake_stream)
    _patch_real_function_model(monkeypatch, fake_model)

    app = create_app()
    with TestClient(app) as client:
        headers = _login_headers(client)
        ag_items = client.get("/api/v1/agents?page=1&page_size=10", headers=headers).json()["data"]["items"]
        agent_uid = ag_items[0]["agent_uid"]

        sess_resp = client.post(
            "/api/v1/sessions",
            headers=headers,
            json={"default_agent_uid": agent_uid, "title": "语义定时任务对话测试"},
        )
        assert sess_resp.status_code in (200, 201), sess_resp.text
        session_uid = sess_resp.json()["data"]["session_uid"]

        # Turn 1：在对话中直接创建定时任务
        r1 = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={
                "threadId": session_uid,
                "messages": [{"role": "user", "content": "帮我每天早上 8:30 联网整理 AI 开源动态并推送到飞书群"}],
                "forwardedProps": {"thinking_mode": "disabled"},
            },
        )
        assert r1.status_code == 200, r1.text
        assert task_name in r1.text
        for tool_name in automation_toolset.AUTOMATION_TOOL_NAMES:
            assert tool_name in mounted_tools_per_turn[0], f"根对话应挂载内置定时任务工具 {tool_name}"

        # 校验任务已真实写入数据库且可通过 REST 查到
        tasks_after_t1 = client.get("/api/v1/automations", headers=headers).json()["data"]["items"]
        created_matches = [t for t in tasks_after_t1 if t["name"] == task_name]
        assert len(created_matches) == 1
        assert created_matches[0]["cron_expression"] == "30 8 * * *"
        assert created_matches[0]["is_enabled"] is True

        # 校验 RunToolInvocation 审计入参已脱敏且 result_preview 为完整卡片 JSON
        async def _verify_invocation():
            async with AsyncSessionLocal() as db:
                inv = (
                    await db.execute(
                        select(RunToolInvocation).where(
                            RunToolInvocation.session_uid == session_uid,
                            RunToolInvocation.tool_name == "create_scheduled_task",
                            RunToolInvocation.is_deleted == 0,
                        )
                    )
                ).scalars().first()
                assert inv is not None
                assert inv.arguments_json.get("webhook_secret") == "***"
                assert "chat_secret_token_777" not in str(inv.arguments_json.get("webhook_url") or "")
                parsed_preview = json.loads(inv.result_preview or "{}")
                assert parsed_preview.get("ok") is True
                assert parsed_preview.get("action") == "created"
                assert parsed_preview.get("manage_url") == "/automations"
                assert parsed_preview.get("task", {}).get("name") == task_name

        asyncio.run(_verify_invocation())

        # Turn 2：在对话中查询、暂停并删除该定时任务
        turn_phase["mode"] = "manage"
        r2 = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={
                "threadId": session_uid,
                "messages": [{"role": "user", "content": f"查一下刚才创建的{task_name}，然后暂停并删掉它"}],
                "forwardedProps": {"thinking_mode": "disabled"},
            },
        )
        assert r2.status_code == 200, r2.text
        tasks_after_t2 = client.get("/api/v1/automations", headers=headers).json()["data"]["items"]
        assert all(t["name"] != task_name for t in tasks_after_t2)
