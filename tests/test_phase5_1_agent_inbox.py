# @Time    : 2026-12-22 21:55:00
# @Author  : yangyuexiong
# @File    : test_phase5_1_agent_inbox.py

"""阶段 5.1（「奏折 / 批阅收件箱」+ 无人值守异步待办中心）全量自动化测试。

覆盖范围：
1. 待批拍板闭环：聚合高危工具审批与 SOP 阶段确认，验证置顶排序、原地批复唤醒后台运行与已处理历史留痕
2. 自动化交付早报与运行异常告警：关联 ScheduledTask、RunArtifact、SessionShare 公开链接，验证单条已读/未读、归档/恢复、一键全部已读及搜索筛选
3. 多用户 RBAC 隔离：普通用户 B 无法查看、修改状态或批复用户 A 的收件箱事项
"""

import asyncio
import os

from fastapi.testclient import TestClient
import shortuuid
from sqlalchemy import select

from app.core.enums import (
    ArtifactKind,
    ArtifactState,
    ArtifactStorageType,
    InterruptKind,
    InterruptState,
    MessageRole,
    MessageState,
    MessageVisibility,
    RunFailureCode,
    RunKind,
    RunState,
    RunTriggerType,
)
from app.db.session import AsyncSessionLocal
from app.main import create_app
from app.models.base import shanghai_now
from app.models.runs.agent_run import AgentRun
from app.models.runs.run_artifact import RunArtifact
from app.models.runs.run_interrupt import RunInterrupt
from app.models.sessions.session_message import SessionMessage
from app.services.runs import run_service

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")


def _login_headers(client: TestClient, username: str = "admin", password: str = "admin123") -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    token = resp.json()["data"]["token"]
    return {"Authorization": f"Bearer {token}"}


def _create_user(client: TestClient, admin_headers: dict[str, str], prefix: str) -> tuple[str, str]:
    uname = f"{prefix}_{shortuuid.uuid()[:6].lower()}"
    pwd = "UserPass123!"
    resp = client.post(
        "/api/v1/users",
        headers=admin_headers,
        json={"username": uname, "password": pwd, "nickname": f"测试用户-{prefix}", "is_admin": False},
    )
    assert resp.status_code in (200, 201), resp.text
    return uname, pwd


def test_inbox_pending_interrupts_resolve_and_background_resume(monkeypatch):
    """5.1: 验证高危工具审批与 SOP 阶段确认在收件箱置顶展示，原地批复后立即唤醒后台运行并进入已处理记录。"""
    app = create_app()
    with TestClient(app) as client:
        headers = _login_headers(client)
        agents = client.get("/api/v1/agents?page=1&page_size=20", headers=headers).json()["data"]["items"]
        default_ag_uid = next(a["agent_uid"] for a in agents if a.get("is_default"))

        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "收件箱批复测试会话"}).json()["data"]["session_uid"]
        suffix = shortuuid.uuid()[:8]
        run_tool_uid = f"run_inb_t_{suffix}"
        run_sop_uid = f"run_inb_s_{suffix}"
        int_tool_uid = f"int_tool_{suffix}"
        int_sop_uid = f"int_sop_{suffix}"

        async def _seed_pending():
            now = shanghai_now(naive=True)
            async with AsyncSessionLocal() as db:
                db.add(
                    AgentRun(
                        run_uid=run_tool_uid,
                        session_uid=sess_uid,
                        root_run_uid=run_tool_uid,
                        agent_uid=default_ag_uid,
                        agent_name="默认总协调官",
                        run_kind=RunKind.ROOT,
                        depth=0,
                        trigger_type=RunTriggerType.USER_MESSAGE,
                        state=RunState.WAITING_RESUME,
                        started_at=now,
                    )
                )
                db.add(
                    RunInterrupt(
                        interrupt_uid=int_tool_uid,
                        session_uid=sess_uid,
                        root_run_uid=run_tool_uid,
                        run_uid=run_tool_uid,
                        tool_call_id="tc_script_1",
                        kind=InterruptKind.TOOL_APPROVAL,
                        state=InterruptState.PENDING,
                        title="高风险脚本执行审批",
                        prompt_text="即将执行数据导出脚本 export_report.py",
                        request_payload_json={
                            "tool_name": "run_skill_script",
                            "tool_source": "skill",
                            "arguments": {"script": "scripts/export_report.py"},
                        },
                    )
                )
                db.add(
                    AgentRun(
                        run_uid=run_sop_uid,
                        session_uid=sess_uid,
                        root_run_uid=run_sop_uid,
                        agent_uid=default_ag_uid,
                        agent_name="默认总协调官",
                        run_kind=RunKind.ROOT,
                        depth=0,
                        trigger_type=RunTriggerType.USER_MESSAGE,
                        state=RunState.WAITING_RESUME,
                        started_at=now,
                    )
                )
                db.add(
                    RunInterrupt(
                        interrupt_uid=int_sop_uid,
                        session_uid=sess_uid,
                        root_run_uid=run_sop_uid,
                        run_uid=run_sop_uid,
                        tool_call_id="tc_sop_1",
                        kind=InterruptKind.USER_INPUT,
                        state=InterruptState.PENDING,
                        title="SOP 阶段确认（1/2）：架构初稿",
                        prompt_text="请确认是否推进下一阶段？",
                        request_payload_json={
                            "title": "SOP 阶段确认（1/2）：架构初稿",
                            "question": "架构初稿已完成，是否继续推进？",
                            "options": ["确认继续下一阶段", "终止后续阶段直接汇总"],
                            "_sop_stage_result": {"secret_internal": "should_not_leak"},
                        },
                    )
                )
                await db.commit()

        asyncio.run(_seed_pending())

        # 验证 summary 与 items 聚合，且内部字段 _sop_stage_result 已脱敏过滤
        sum_before = client.get("/api/v1/inbox/summary", headers=headers)
        assert sum_before.status_code == 200, sum_before.text
        assert sum_before.json()["data"]["pending_actions"] >= 2
        assert sum_before.json()["data"]["has_urgent"] is True

        list_resp = client.get("/api/v1/inbox/items?tab=pending_action", headers=headers)
        assert list_resp.status_code == 200, list_resp.text
        pending_items = list_resp.json()["data"]["items"]
        by_key = {it["item_key"]: it for it in pending_items}
        assert f"interrupt:{int_tool_uid}" in by_key
        assert f"interrupt:{int_sop_uid}" in by_key
        assert by_key[f"interrupt:{int_tool_uid}"]["action_subtype"] == "tool_approval"
        assert by_key[f"interrupt:{int_sop_uid}"]["action_subtype"] == "sop_confirmation"
        assert "_sop_stage_result" not in by_key[f"interrupt:{int_sop_uid}"]["interrupt"]["request_payload"]

        # 拦截后台执行器验证原地批复确实触发了后台异步唤醒
        resumed_calls: list[tuple[str, list]] = []

        async def fake_execute_root_run(*, root_run_uid: str, resume_entries=None, **_kwargs):
            resumed_calls.append((root_run_uid, list(resume_entries or [])))
            async with AsyncSessionLocal() as db:
                r = (await db.execute(select(AgentRun).where(AgentRun.run_uid == root_run_uid))).scalars().first()
                if r:
                    r.state = RunState.COMPLETED
                    r.finished_at = shanghai_now(naive=True)
                    await db.commit()

        monkeypatch.setattr(run_service, "execute_root_run", fake_execute_root_run)

        # 1) 批准工具调用中断
        res1 = client.post(
            f"/api/v1/inbox/interrupts/{int_tool_uid}/resolve",
            headers=headers,
            json={"payload": {"approved": True}, "status": "resolved"},
        )
        assert res1.status_code == 200, res1.text
        d1 = res1.json()["data"]
        assert d1["resumed_in_background"] is True
        assert d1["root_run_uid"] == run_tool_uid

        # 2) 提交 SOP 阶段确认选项
        res2 = client.post(
            f"/api/v1/inbox/interrupts/{int_sop_uid}/resolve",
            headers=headers,
            json={
                "payload": {"selected_options": ["确认继续下一阶段"], "answer_text": "已选择：确认继续下一阶段"},
                "status": "resolved",
            },
        )
        assert res2.status_code == 200, res2.text
        assert res2.json()["data"]["resumed_in_background"] is True
        assert {c[0] for c in resumed_calls} >= {run_tool_uid, run_sop_uid}

        # 再次重复提交应返回 409 幂等保护
        dup_res = client.post(
            f"/api/v1/inbox/interrupts/{int_tool_uid}/resolve",
            headers=headers,
            json={"payload": {"approved": True}, "status": "resolved"},
        )
        assert dup_res.status_code == 409

        # 已处理记录应出现在 archived 标签页
        arch_items = client.get("/api/v1/inbox/items?tab=archived", headers=headers).json()["data"]["items"]
        arch_keys = {it["item_key"]: it for it in arch_items}
        assert f"interrupt:{int_tool_uid}" in arch_keys
        assert arch_keys[f"interrupt:{int_tool_uid}"]["interrupt_state"] == InterruptState.APPROVED
        assert f"interrupt:{int_sop_uid}" in arch_keys
        assert arch_keys[f"interrupt:{int_sop_uid}"]["interrupt_state"] == InterruptState.RESOLVED


def test_inbox_deliveries_alerts_read_archive_and_rbac_isolation():
    """5.1: 验证自动化早报交付（含产物与分享链接）、异常告警、单条/一键已读归档以及跨用户 RBAC 隔离。"""
    app = create_app()
    with TestClient(app) as client:
        admin_headers = _login_headers(client)
        u_b, p_b = _create_user(client, admin_headers, "inbox_u_b")
        user_b_headers = _login_headers(client, u_b, p_b)

        agents = client.get("/api/v1/agents?page=1&page_size=20", headers=admin_headers).json()["data"]["items"]
        default_ag_uid = next(a["agent_uid"] for a in agents if a.get("is_default"))

        suffix = shortuuid.uuid()[:6].lower()
        # 创建一个定时任务用于关联交付与告警
        task_resp = client.post(
            "/api/v1/automations",
            headers=admin_headers,
            json={
                "name": f"晨间巡检早报_{suffix}",
                "description": "每日定时巡检",
                "agent_uid": default_ag_uid,
                "prompt": "输出昨日巡检摘要",
                "trigger_type": "cron",
                "cron_expression": "0 8 * * *",
                "is_enabled": False,
            },
        )
        assert task_resp.status_code in (200, 201), task_resp.text
        task_uid = task_resp.json()["data"]["task_uid"]

        sess_uid = client.post("/api/v1/sessions", headers=admin_headers, json={"title": f"自动化交付会话_{suffix}"}).json()["data"][
            "session_uid"
        ]
        # 为该会话创建一个公开只读分享，验证收件箱早报能提取分享链接
        share_resp = client.post(f"/api/v1/sessions/{sess_uid}/shares", headers=admin_headers, json={"title": "早报公开版"})
        assert share_resp.status_code in (200, 201), share_resp.text

        deliv_run_uid = f"run_deliv_{suffix}"
        alert_run_uid = f"run_alert_{suffix}"
        art_uid = f"art_deliv_{suffix}"

        async def _seed_runs():
            now = shanghai_now(naive=True)
            async with AsyncSessionLocal() as db:
                db.add(
                    AgentRun(
                        run_uid=deliv_run_uid,
                        session_uid=sess_uid,
                        root_run_uid=deliv_run_uid,
                        agent_uid=default_ag_uid,
                        agent_name="巡检官",
                        run_kind=RunKind.ROOT,
                        depth=0,
                        trigger_type=RunTriggerType.SCHEDULED,
                        state=RunState.COMPLETED,
                        input_payload_json={"scheduled_task_uid": task_uid},
                        output_summary="昨日 12 条线路巡检全部正常，核心指标达标。",
                        usage_json={"model_display_name": "Demo Model", "duration_ms": 1420, "total_tokens": 520},
                        started_at=now,
                        finished_at=now,
                    )
                )
                db.add(
                    SessionMessage(
                        message_uid=f"msg_deliv_{suffix}",
                        session_uid=sess_uid,
                        root_run_uid=deliv_run_uid,
                        run_uid=deliv_run_uid,
                        seq=1,
                        role=MessageRole.ASSISTANT,
                        state=MessageState.COMPLETED,
                        visibility=MessageVisibility.PUBLIC,
                        content_text="# 晨间巡检早报\n\n昨日 12 条线路全部正常，详见附件报表。",
                    )
                )
                db.add(
                    RunArtifact(
                        artifact_uid=art_uid,
                        session_uid=sess_uid,
                        root_run_uid=deliv_run_uid,
                        run_uid=deliv_run_uid,
                        name="morning_report.md",
                        kind=ArtifactKind.MARKDOWN,
                        mime_type="text/markdown",
                        storage_type=ArtifactStorageType.INLINE_DB,
                        content_text="# 详细报表\nOK",
                        size_bytes=20,
                        state=ArtifactState.READY,
                    )
                )
                db.add(
                    AgentRun(
                        run_uid=alert_run_uid,
                        session_uid=sess_uid,
                        root_run_uid=alert_run_uid,
                        agent_uid=default_ag_uid,
                        agent_name="巡检官",
                        run_kind=RunKind.ROOT,
                        depth=0,
                        trigger_type=RunTriggerType.SCHEDULED,
                        state=RunState.FAILED,
                        input_payload_json={"scheduled_task_uid": task_uid},
                        failure_code=RunFailureCode.LLM_TIMEOUT,
                        error_message="上游模型接口请求超时（30s）",
                        started_at=now,
                        finished_at=now,
                    )
                )
                await db.commit()

        asyncio.run(_seed_runs())

        # 1. 验证早报与告警均已聚合且富化完整
        deliv_list = client.get(f"/api/v1/inbox/items?tab=automation_delivery&q={suffix}", headers=admin_headers)
        assert deliv_list.status_code == 200, deliv_list.text
        d_items = deliv_list.json()["data"]["items"]
        assert len(d_items) == 1
        d0 = d_items[0]
        assert d0["item_key"] == f"delivery:{deliv_run_uid}"
        assert d0["is_read"] is False
        assert d0["task_name"] == f"晨间巡检早报_{suffix}"
        assert len(d0["artifacts"]) == 1 and d0["artifacts"][0]["artifact_uid"] == art_uid
        assert d0["share"] and d0["share"]["share_path"].startswith("/s/")
        assert "详见附件报表" in d0["full_markdown"]

        alert_list = client.get(f"/api/v1/inbox/items?tab=run_alert&q={suffix}", headers=admin_headers)
        assert alert_list.status_code == 200, alert_list.text
        a_items = alert_list.json()["data"]["items"]
        assert len(a_items) == 1
        a0 = a_items[0]
        assert a0["item_key"] == f"alert:{alert_run_uid}"
        assert a0["failure_code"] == RunFailureCode.LLM_TIMEOUT
        assert a0["can_retry_task"] is True

        # 2. 多用户 RBAC 隔离：用户 B 看不到且无权操作 admin 的收件箱事项
        b_items = client.get(f"/api/v1/inbox/items?tab=all&q={suffix}", headers=user_b_headers).json()["data"]["items"]
        assert b_items == []
        b_state_resp = client.post(
            "/api/v1/inbox/items/state",
            headers=user_b_headers,
            json={"item_keys": [f"delivery:{deliv_run_uid}"], "is_read": True},
        )
        assert b_state_resp.status_code == 404

        # 3. admin 单条标记已读、归档、恢复与一键全部已读
        st_read = client.post(
            "/api/v1/inbox/items/state",
            headers=admin_headers,
            json={"item_keys": [f"delivery:{deliv_run_uid}"], "is_read": True},
        )
        assert st_read.status_code == 200, st_read.text
        assert st_read.json()["data"]["updated_count"] == 1

        # unread_only 过滤应排除已读早报
        unread_delivs = client.get(
            f"/api/v1/inbox/items?tab=automation_delivery&unread_only=true&q={suffix}",
            headers=admin_headers,
        ).json()["data"]["items"]
        assert unread_delivs == []

        # 归档告警项并验证移动到 archived 标签页
        st_arch = client.post(
            "/api/v1/inbox/items/state",
            headers=admin_headers,
            json={"item_keys": [f"alert:{alert_run_uid}"], "is_archived": True},
        )
        assert st_arch.status_code == 200
        active_alerts = client.get(f"/api/v1/inbox/items?tab=run_alert&q={suffix}", headers=admin_headers).json()["data"]["items"]
        assert active_alerts == []
        archived_alerts = client.get(f"/api/v1/inbox/items?tab=archived&q={suffix}", headers=admin_headers).json()["data"]["items"]
        assert any(it["item_key"] == f"alert:{alert_run_uid}" for it in archived_alerts)

        # 取消归档并标记未读后，执行一键全部已读 -> summary.unread_total 归零
        client.post(
            "/api/v1/inbox/items/state",
            headers=admin_headers,
            json={"item_keys": [f"alert:{alert_run_uid}"], "is_archived": False, "is_read": False},
        )
        read_all = client.post("/api/v1/inbox/read-all", headers=admin_headers, json={"category": "all", "archive": False})
        assert read_all.status_code == 200, read_all.text
        assert read_all.json()["data"]["summary"]["unread_total"] == 0
