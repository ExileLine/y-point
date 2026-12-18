# @Time    : 2026-12-18 16:15:00
# @Author  : yangyuexiong
# @File    : test_shares_and_inbound_webhooks.py

"""P4 端到端测试：会话只读分享链接（快照锁定/脱敏/产物安全代理/撤销过期/RBAC）与 Inbound Webhook 外部事件触发（团队绑定/HMAC/限流/体量/重置令牌）。"""

import asyncio
from datetime import timedelta
import hashlib
import hmac
import json
import os

from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo, FunctionModel
import shortuuid
from sqlalchemy import select

from app.core.enums import (
    ArtifactKind,
    ArtifactState,
    ArtifactStorageType,
    MessageRole,
    MessageState,
    MessageVisibility,
    RunKind,
    RunState,
    RunTriggerType,
    ThinkingMode,
    ToolInvocationState,
    ToolSourceType,
)
from app.db.session import AsyncSessionLocal
from app.main import create_app
from app.models.base import shanghai_now
from app.models.runs.agent_run import AgentRun
from app.models.runs.run_artifact import RunArtifact
from app.models.runs.run_tool_invocation import RunToolInvocation
from app.models.sessions.session_message import SessionMessage
from app.models.sessions.session_share import SessionShare
from app.runtime.engine import pydantic_runner
from app.services.automations import automation_service
from app.services.runs import run_service
from app.tasks import scheduler as scheduler_module

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")


def _login_headers(client: TestClient, username: str = "admin", password: str = "admin123") -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    token = resp.json()["data"]["token"]
    return {"Authorization": f"Bearer {token}"}


def _seed_turn_with_artifact(
    *,
    session_uid: str,
    agent_uid: str,
    seq_start: int,
    user_text: str,
    assistant_text: str,
    reasoning_text: str,
    artifact_name: str,
    artifact_content: str,
    secret_arg_value: str,
) -> tuple[str, str]:
    """向指定会话直接写入一轮带思考、工具调用与产物的测试数据，返回 (run_uid, artifact_uid)。"""
    run_uid = f"run_share_{shortuuid.uuid()[:10]}"
    art_uid = f"art_share_{shortuuid.uuid()[:10]}"

    async def _insert():
        async with AsyncSessionLocal() as db:
            db.add(
                AgentRun(
                    run_uid=run_uid,
                    session_uid=session_uid,
                    root_run_uid=run_uid,
                    agent_uid=agent_uid,
                    agent_name="Y-Point 协调助手",
                    run_kind=RunKind.ROOT,
                    depth=0,
                    trigger_type=RunTriggerType.USER_MESSAGE,
                    state=RunState.COMPLETED,
                    thinking_mode=ThinkingMode.ENABLED,
                    step_count=2,
                )
            )
            db.add(
                RunToolInvocation(
                    invocation_uid=f"inv_share_{shortuuid.uuid()[:10]}",
                    tool_call_id=f"tc_{shortuuid.uuid()[:8]}",
                    session_uid=session_uid,
                    root_run_uid=run_uid,
                    run_uid=run_uid,
                    tool_name="custom_query_tool",
                    tool_source=ToolSourceType.CUSTOM_TOOL,
                    state=ToolInvocationState.COMPLETED,
                    arguments_json={"api_key": secret_arg_value, "sql": "SELECT 1"},
                    result_preview="查询完成，返回 12 条指标记录",
                    duration_ms=185,
                )
            )
            db.add(
                RunArtifact(
                    artifact_uid=art_uid,
                    session_uid=session_uid,
                    root_run_uid=run_uid,
                    run_uid=run_uid,
                    name=artifact_name,
                    kind=ArtifactKind.MARKDOWN,
                    mime_type="text/markdown; charset=utf-8",
                    storage_type=ArtifactStorageType.INLINE_DB,
                    content_text=artifact_content,
                    size_bytes=len(artifact_content.encode("utf-8")),
                    state=ArtifactState.READY,
                )
            )
            db.add_all(
                [
                    SessionMessage(
                        message_uid=f"msg_share_{shortuuid.uuid()[:10]}",
                        session_uid=session_uid,
                        root_run_uid=run_uid,
                        run_uid=run_uid,
                        seq=seq_start,
                        role=MessageRole.USER,
                        state=MessageState.COMPLETED,
                        visibility=MessageVisibility.PUBLIC,
                        content_text=user_text,
                    ),
                    SessionMessage(
                        message_uid=f"msg_share_{shortuuid.uuid()[:10]}",
                        session_uid=session_uid,
                        root_run_uid=run_uid,
                        run_uid=run_uid,
                        seq=seq_start + 1,
                        role=MessageRole.ASSISTANT,
                        state=MessageState.COMPLETED,
                        visibility=MessageVisibility.PUBLIC,
                        content_text=assistant_text,
                        reasoning_text=reasoning_text,
                    ),
                ]
            )
            await db.commit()

    asyncio.run(_insert())
    return run_uid, art_uid


def test_session_share_snapshot_sanitization_artifacts_revoke_and_rbac():
    """完整验证会话只读分享：快照锁定防后续泄密、脱敏隐藏入参、产物公开预览下载安全头、撤销与过期失效、跨账号 RBAC。"""
    app = create_app()
    with TestClient(app) as admin_client, TestClient(app) as anon_client:
        headers = _login_headers(admin_client)
        agents = admin_client.get("/api/v1/agents?page_size=20", headers=headers).json()["data"]["items"]
        default_agent_uid = next(a["agent_uid"] for a in agents if a["is_default"])

        # 创建会话并写入第 1 轮消息与产物
        sess_resp = admin_client.post(
            "/api/v1/sessions",
            headers=headers,
            json={"default_agent_uid": default_agent_uid, "title": "Q4 复盘只读分享测试"},
        )
        assert sess_resp.status_code == 201, sess_resp.text
        session_uid = sess_resp.json()["data"]["session_uid"]

        _r1, art1_uid = _seed_turn_with_artifact(
            session_uid=session_uid,
            agent_uid=default_agent_uid,
            seq_start=1,
            user_text="请整理 Q4 公开复盘摘要",
            assistant_text="这是第一轮公开复盘结论。",
            reasoning_text="内部第一轮思考过程（默认应隐藏）",
            artifact_name="q4_summary.md",
            artifact_content="# Q4 公开报告\n\n准时率 98.1%",
            secret_arg_value="TOP_SECRET_SQL_CRED_12345",
        )

        # 1. 创建默认锁定快照分享（不展示思考与工具）
        c1 = admin_client.post(
            f"/api/v1/sessions/{session_uid}/shares",
            headers=headers,
            json={
                "title": "Q4 对外复盘快照",
                "expires_in_days": 7,
                "lock_to_current_messages": True,
                "include_reasoning": False,
                "include_tools": False,
            },
        )
        assert c1.status_code == 201, c1.text
        share1 = c1.json()["data"]
        token1 = share1["share_token"]
        assert token1 and share1["share_path"] == f"/s/{token1}"
        assert share1["is_locked_snapshot"] is True
        assert share1["max_message_seq"] == 2

        # 2. 在同一会话继续追加第 2 轮敏感消息与产物
        _r2, art2_uid = _seed_turn_with_artifact(
            session_uid=session_uid,
            agent_uid=default_agent_uid,
            seq_start=3,
            user_text="后续私密讨论：内部裁员预算",
            assistant_text="绝密内容不应出现在旧锁定快照中。",
            reasoning_text="第二轮思考",
            artifact_name="private_budget.md",
            artifact_content="# 绝密预算",
            secret_arg_value="TOP_SECRET_BUDGET_999",
        )

        # 3. 匿名访问锁定快照：只能看到第 1 轮与 art1，绝不泄露 session_uid/owner_id/思考/工具/第 2 轮
        pub1 = anon_client.get(f"/api/v1/public/shares/{token1}")
        assert pub1.status_code == 200, pub1.text
        data1 = pub1.json()["data"]
        assert data1["title"] == "Q4 对外复盘快照"
        assert data1["view_count"] == 1
        assert "session_uid" not in data1 and "owner_id" not in data1
        assert len(data1["messages"]) == 2
        assert all("绝密" not in m["content_text"] for m in data1["messages"])
        assert all(m["reasoning_text"] is None for m in data1["messages"])
        assert all(m["tool_invocations"] == [] for m in data1["messages"])
        assert [a["artifact_uid"] for a in data1["artifacts"]] == [art1_uid]

        # 匿名预览与下载 art1 成功且带安全头
        prev1 = anon_client.get(f"/api/v1/public/shares/{token1}/artifacts/{art1_uid}/preview")
        assert prev1.status_code == 200, prev1.text
        assert prev1.json()["data"]["preview_type"] == "markdown"

        dl1 = anon_client.get(f"/api/v1/public/shares/{token1}/artifacts/{art1_uid}/download")
        assert dl1.status_code == 200
        assert dl1.headers.get("x-content-type-options") == "nosniff"
        assert "sandbox" in (dl1.headers.get("content-security-policy") or "")
        assert "准时率 98.1%" in dl1.text

        # 越权跨快照访问后续第 2 轮产物 art2 必须返回 404！
        prev2_blocked = anon_client.get(f"/api/v1/public/shares/{token1}/artifacts/{art2_uid}/preview")
        assert prev2_blocked.status_code == 404

        # 4. 创建实时可见 + 展示思考 + 展示脱敏工具摘要的分享
        c2 = admin_client.post(
            f"/api/v1/sessions/{session_uid}/shares",
            headers=headers,
            json={
                "expires_in_days": None,
                "lock_to_current_messages": False,
                "include_reasoning": True,
                "include_tools": True,
            },
        )
        assert c2.status_code == 201, c2.text
        share2 = c2.json()["data"]
        token2 = share2["share_token"]

        pub2 = anon_client.get(f"/api/v1/public/shares/{token2}")
        assert pub2.status_code == 200, pub2.text
        data2 = pub2.json()["data"]
        assert len(data2["messages"]) == 4
        asst_msgs = [m for m in data2["messages"] if m["role"] == "assistant"]
        assert asst_msgs[0]["reasoning_text"] == "内部第一轮思考过程（默认应隐藏）"
        assert len(asst_msgs[0]["tool_invocations"]) == 1
        # 严格验证敏感入参未暴露
        raw_pub2 = json.dumps(data2, ensure_ascii=False)
        assert "TOP_SECRET_SQL_CRED_12345" not in raw_pub2
        assert "arguments_json" not in raw_pub2

        # 5. 撤销 share1 -> 外部立即 404
        rev = admin_client.delete(f"/api/v1/sessions/{session_uid}/shares/{share1['share_uid']}", headers=headers)
        assert rev.status_code == 200, rev.text
        assert rev.json()["data"]["is_revoked"] is True
        assert anon_client.get(f"/api/v1/public/shares/{token1}").status_code == 404

        # 6. 模拟 share2 过期 -> 外部立即 404
        async def _expire_share2():
            async with AsyncSessionLocal() as db:
                row = (
                    await db.execute(select(SessionShare).where(SessionShare.share_uid == share2["share_uid"]))
                ).scalars().first()
                assert row is not None
                row.expires_at = shanghai_now(naive=True) - timedelta(minutes=5)
                await db.commit()

        asyncio.run(_expire_share2())
        assert anon_client.get(f"/api/v1/public/shares/{token2}").status_code == 404

        # 7. RBAC：新建普通成员无权查看/创建/撤销管理员的会话分享
        member_username = f"share_usr_{shortuuid.uuid()[:6].lower()}"
        create_u = admin_client.post(
            "/api/v1/users",
            headers=headers,
            json={"username": member_username, "password": "MemberPass123!", "nickname": "测试成员", "is_admin": False},
        )
        assert create_u.status_code in (200, 201), create_u.text
        with TestClient(app) as member_client:
            m_headers = _login_headers(member_client, member_username, "MemberPass123!")
            assert member_client.get(f"/api/v1/sessions/{session_uid}/shares", headers=m_headers).status_code == 403
            assert member_client.post(f"/api/v1/sessions/{session_uid}/shares", headers=m_headers, json={}).status_code == 403


def _patch_offline_function_model(monkeypatch):
    """使用确定性离线 FunctionModel，确保单测不依赖本地数据库是否配置了真实外网模型。"""
    from collections.abc import AsyncIterator

    async def stream_fn(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        yield "已完成外部事件研判：检测到 order-api 发生 OOMKilled，建议检查内存上限与近期发布。"

    model_obj = FunctionModel(stream_function=stream_fn)
    real_build_snapshot = run_service.build_agent_config_snapshot

    async def fake_snapshot(*args, **kwargs):
        snap = await real_build_snapshot(*args, **kwargs)
        snap["model"] = {
            **snap["model"],
            "provider_uid": "prv_fake_hook",
            "provider_code": "openai_hook",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19996/v1",
            "model_code": "fake-hook-model",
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
        return "sk-test-hook", "http://127.0.0.1:19996/v1", "openai_compatible"

    async def fake_cfg(_provider_uid: str):
        return {
            "provider_code": "openai_hook",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19996/v1",
            "api_key": "sk-test-hook",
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


def test_inbound_webhook_trigger_team_binding_hmac_limits_and_rotation(monkeypatch):
    """完整验证 Inbound Webhook 外部事件触发：团队绑定、免登录触发、HMAC-SHA256 双头验签、64KB 限制、暂停 403、重置令牌与限流 429。"""
    _patch_offline_function_model(monkeypatch)
    app = create_app()
    automation_service._INBOUND_MEMORY_WINDOWS.clear()

    with TestClient(app) as admin_client, TestClient(app) as hook_client:
        headers = _login_headers(admin_client)
        agents = admin_client.get("/api/v1/agents?page_size=20", headers=headers).json()["data"]["items"]
        default_agent_uid = next(a["agent_uid"] for a in agents if a["is_default"])
        teams = admin_client.get("/api/v1/teams?page_size=20", headers=headers).json()["data"]["items"]
        assert len(teams) >= 1
        team_uid = teams[0]["team_uid"]

        # 1. 创建 webhook 事件任务（绑定 Agent Team + HMAC 密钥）
        secret_key = "whsec_ypoint_test_998877"
        create_resp = admin_client.post(
            "/api/v1/automations",
            headers=headers,
            json={
                "name": "监控告警自动研判事件流",
                "description": "接收外部告警 JSON 并唤醒团队分析",
                "agent_uid": default_agent_uid,
                "team_uid": team_uid,
                "prompt": "分析以下告警事件并输出排查建议。",
                "trigger_type": "webhook",
                "inbound_secret": secret_key,
                "enable_web_search": False,
                "is_enabled": True,
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        task = create_resp.json()["data"]
        task_uid = task["task_uid"]
        hook_path = task["inbound_webhook_path"]
        assert task["trigger_type"] == "webhook"
        assert task["team_uid"] == team_uid
        assert task["team_name"] == teams[0]["name"]
        assert task["has_inbound_secret"] is True
        assert hook_path and hook_path.startswith("/api/v1/hooks/tasks/yp_wh_")
        assert task["next_run_at"] is None
        # 确认 webhook 类型未注册 APScheduler 定时 Job
        assert scheduler_module.get_scheduled_job_next_run(task_uid) is None

        # 2. 无签名或错签名返回 401
        body_bytes = json.dumps({"service": "order-api", "error": "OOMKilled"}).encode("utf-8")
        no_sig = hook_client.post(f"{hook_path}?wait=true", content=body_bytes, headers={"Content-Type": "application/json"})
        assert no_sig.status_code == 401

        bad_sig = hook_client.post(
            f"{hook_path}?wait=true",
            content=body_bytes,
            headers={"Content-Type": "application/json", "X-YPoint-Signature": "sha256=deadbeef"},
        )
        assert bad_sig.status_code == 401

        # 3. 正确 X-YPoint-Signature 触发成功（同步等待完成）
        valid_sig = hmac.new(secret_key.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()
        ok1 = hook_client.post(
            f"{hook_path}?wait=true",
            content=body_bytes,
            headers={
                "Content-Type": "application/json",
                "X-Event-Type": "k8s_alert",
                "X-YPoint-Signature": f"sha256={valid_sig}",
            },
        )
        assert ok1.status_code == 200, ok1.text
        res1 = ok1.json()["data"]
        assert res1["task_uid"] == task_uid
        assert res1["state"] == "completed"
        run1_uid = res1["run_uid"]

        # 核验数据库 Run 记录：trigger_type == webhook，且事件体与团队快照写入成功
        async def _check_run():
            async with AsyncSessionLocal() as db:
                r = (await db.execute(select(AgentRun).where(AgentRun.run_uid == run1_uid))).scalars().first()
                assert r is not None
                assert r.trigger_type == RunTriggerType.WEBHOOK
                assert (r.agent_config_snapshot_json or {}).get("team", {}).get("team_uid") == team_uid
                msgs = (
                    await db.execute(
                        select(SessionMessage).where(SessionMessage.session_uid == res1["session_uid"]).order_by(SessionMessage.seq.asc())
                    )
                ).scalars().all()
                assert any("OOMKilled" in (m.content_text or "") and "k8s_alert" in (m.content_text or "") for m in msgs)

        asyncio.run(_check_run())

        # 4. 兼容 GitHub X-Hub-Signature-256 签名头
        ok2 = hook_client.post(
            f"{hook_path}?wait=true",
            content=body_bytes,
            headers={
                "Content-Type": "application/json",
                "X-GitHub-Event": "issues",
                "X-Hub-Signature-256": f"sha256={valid_sig}",
            },
        )
        assert ok2.status_code == 200, ok2.text

        # 执行记录接口可查到这两次 webhook 运行
        runs_resp = admin_client.get(f"/api/v1/automations/{task_uid}/runs", headers=headers)
        assert runs_resp.status_code == 200
        assert runs_resp.json()["data"]["total"] >= 2

        # 5. 超大请求体 (> 64 KB) 返回 413
        oversized = b"A" * (65 * 1024)
        big_resp = hook_client.post(f"{hook_path}?wait=true", content=oversized)
        assert big_resp.status_code == 413

        # 6. 暂停任务后外部触发返回 403
        pause_resp = admin_client.put(f"/api/v1/automations/{task_uid}", headers=headers, json={"is_enabled": False})
        assert pause_resp.status_code == 200
        paused_hit = hook_client.post(
            f"{hook_path}?wait=true",
            content=body_bytes,
            headers={"Content-Type": "application/json", "X-YPoint-Signature": f"sha256={valid_sig}"},
        )
        assert paused_hit.status_code == 403

        # 恢复启用并重置令牌：旧地址立即 404，新地址生效
        admin_client.put(f"/api/v1/automations/{task_uid}", headers=headers, json={"is_enabled": True})
        rot_resp = admin_client.post(f"/api/v1/automations/{task_uid}/rotate-inbound-token", headers=headers)
        assert rot_resp.status_code == 200, rot_resp.text
        new_hook_path = rot_resp.json()["data"]["inbound_webhook_path"]
        assert new_hook_path and new_hook_path != hook_path

        old_hit = hook_client.post(
            f"{hook_path}?wait=true",
            content=body_bytes,
            headers={"Content-Type": "application/json", "X-YPoint-Signature": f"sha256={valid_sig}"},
        )
        assert old_hit.status_code == 404

        new_hit = hook_client.post(
            f"{new_hook_path}?wait=true",
            content=body_bytes,
            headers={"Content-Type": "application/json", "X-YPoint-Signature": f"sha256={valid_sig}"},
        )
        assert new_hit.status_code == 200, new_hit.text

        # 7. 限流测试：填满每分钟 20 次滑动窗口后下一次触发返回 429
        bucket = automation_service._INBOUND_MEMORY_WINDOWS.setdefault(task_uid, automation_service.deque())
        now_m = automation_service.time.monotonic()
        bucket.clear()
        for _ in range(automation_service._INBOUND_RATE_LIMIT_MAX):
            bucket.append(now_m)
        rl_hit = hook_client.post(
            f"{new_hook_path}?wait=true",
            content=body_bytes,
            headers={"Content-Type": "application/json", "X-YPoint-Signature": f"sha256={valid_sig}"},
        )
        assert rl_hit.status_code == 429

        # 清理限流桶并删除测试任务
        automation_service._INBOUND_MEMORY_WINDOWS.clear()
        del_resp = admin_client.delete(f"/api/v1/automations/{task_uid}", headers=headers)
        assert del_resp.status_code == 200
