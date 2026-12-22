# @Time    : 2026-12-22 16:30:00
# @Author  : yangyuexiong
# @File    : test_phase1_hardening_and_fixes.py

"""Phase 1 止血加固回归测试：覆盖 Pytest 库隔离、孤儿 Run 自愈、团队标签、非交互技能脚本、子 Agent 用量汇总、草稿附件隔离与多节点撤回。"""

import asyncio
import io
import json
import os
from pathlib import Path
import zipfile

from fastapi.testclient import TestClient
import shortuuid
from sqlalchemy import select

from app.core.config import get_config
from app.core.enums import (
    ApprovalPolicy,
    MessageRole,
    MessageState,
    MessageVisibility,
    RunKind,
    RunState,
    TeamCollaborationMode,
    TeamMemberRoleKind,
)
from app.db import redis_client
from app.db.session import AsyncSessionLocal
from app.main import create_app
from app.models.automations.scheduled_task import ScheduledTask
from app.models.runs.agent_run import AgentRun
from app.models.runs.run_event import RunEvent
from app.models.sessions.agent_session import AgentSession
from app.models.sessions.attachment import Attachment
from app.models.sessions.session_message import SessionMessage
from app.runtime.engine import pydantic_runner
from app.runtime.engine.agent_factory import compose_system_instructions
from app.runtime.events.event_bus import RunEventBus
from app.runtime.executor.run_executor import (
    ContextSupplementItem,
    REDIS_STEER_CANCEL_ACK_PREFIX,
    REDIS_STEER_CANCEL_TOMBSTONE_PREFIX,
    RunExecutor,
)
from app.runtime.harness.external_toolsets import assemble_runtime_external_toolsets
from app.services.agents.agent_service import build_agent_config_snapshot
from app.services.attachments.attachment_service import load_session_file_attachments
from app.services.automations import automation_service
from app.services.runs.run_service import recover_orphaned_runs

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")


def _login_headers(client: TestClient, username: str = "admin", password: str = "admin123") -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    token = resp.json()["data"]["token"]
    return {"Authorization": f"Bearer {token}"}


def _build_skill_zip_bytes(skill_name: str, script_code: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            f"{skill_name}/SKILL.md",
            f"---\nname: {skill_name}\ndescription: 测试技能包脚本\n---\n# {skill_name}\n执行 scripts/echo_ok.py\n",
        )
        zf.writestr(f"{skill_name}/scripts/echo_ok.py", script_code)
    return buf.getvalue()


def test_pytest_database_is_isolated_from_workspace_main_db():
    """验证 pytest 运行期使用的数据库已隔离至临时路径，不会写入工作区主库 y_point.db。"""
    conf = get_config()
    main_db = (Path(__file__).resolve().parents[1] / "y_point.db").resolve()
    assert conf.DB_BACKEND.lower() == "sqlite"
    assert Path(conf.SQLITE_DATABASE).resolve() != main_db
    assert "yp_pytest_" in conf.database_url or Path(conf.SQLITE_DATABASE).name != "y_point.db"


def test_orphan_running_run_auto_recovery_and_waiting_resume_preserved():
    """验证失联的 RUNNING 根/子 Run 在启动恢复与新请求提交时自动收敛并解锁 409，同时不误杀 WAITING_RESUME。"""
    with TestClient(create_app()) as client:
        headers = _login_headers(client)

        # 会话 A：模拟上次进程崩溃遗留的 RUNNING 根 Run + 子 Run
        sess_a = client.post("/api/v1/sessions", headers=headers, json={"title": "孤儿自愈测试A"}).json()["data"]["session_uid"]
        # 会话 B：模拟正常等待人工审批的 WAITING_RESUME
        sess_b = client.post("/api/v1/sessions", headers=headers, json={"title": "审批保留测试B"}).json()["data"]["session_uid"]
        # 会话 C：测试 submit_or_resume_run 请求级自愈解锁
        sess_c = client.post("/api/v1/sessions", headers=headers, json={"title": "请求自愈解锁C"}).json()["data"]["session_uid"]

        orphan_root = f"run_orphan_{shortuuid.uuid()[:10]}"
        orphan_child = f"run_sub_orp_{shortuuid.uuid()[:10]}"
        wait_root = f"run_wait_{shortuuid.uuid()[:10]}"
        req_orphan_root = f"run_req_orp_{shortuuid.uuid()[:10]}"

        async def _seed_runs() -> None:
            async with AsyncSessionLocal() as db:
                db.add_all(
                    [
                        AgentRun(
                            run_uid=orphan_root,
                            session_uid=sess_a,
                            root_run_uid=orphan_root,
                            agent_uid="agt_default_coordinator",
                            agent_name="Y-Point 协调助手",
                            run_kind=RunKind.ROOT,
                            depth=0,
                            state=RunState.RUNNING,
                        ),
                        AgentRun(
                            run_uid=orphan_child,
                            session_uid=sess_a,
                            root_run_uid=orphan_root,
                            parent_run_uid=orphan_root,
                            agent_uid="agt_research_specialist",
                            agent_name="调研专家",
                            run_kind=RunKind.SUBAGENT,
                            depth=1,
                            state=RunState.RUNNING,
                        ),
                        AgentRun(
                            run_uid=wait_root,
                            session_uid=sess_b,
                            root_run_uid=wait_root,
                            agent_uid="agt_default_coordinator",
                            agent_name="Y-Point 协调助手",
                            run_kind=RunKind.ROOT,
                            depth=0,
                            state=RunState.WAITING_RESUME,
                        ),
                    ]
                )
                sa = (await db.execute(select(AgentSession).where(AgentSession.session_uid == sess_a))).scalars().first()
                sb = (await db.execute(select(AgentSession).where(AgentSession.session_uid == sess_b))).scalars().first()
                assert sa is not None and sb is not None
                sa.active_run_uid = orphan_root
                sb.active_run_uid = wait_root
                await db.commit()

        asyncio.run(_seed_runs())

        recovered = asyncio.run(recover_orphaned_runs(grace_seconds=0))
        assert recovered >= 2

        async def _verify_startup_recovery() -> None:
            async with AsyncSessionLocal() as db:
                r_root = (await db.execute(select(AgentRun).where(AgentRun.run_uid == orphan_root))).scalars().first()
                r_child = (await db.execute(select(AgentRun).where(AgentRun.run_uid == orphan_child))).scalars().first()
                r_wait = (await db.execute(select(AgentRun).where(AgentRun.run_uid == wait_root))).scalars().first()
                sa = (await db.execute(select(AgentSession).where(AgentSession.session_uid == sess_a))).scalars().first()
                sb = (await db.execute(select(AgentSession).where(AgentSession.session_uid == sess_b))).scalars().first()
                assert r_root is not None and r_root.state == RunState.FAILED
                assert r_child is not None and r_child.state == RunState.FAILED
                assert sa is not None and sa.active_run_uid is None
                # WAITING_RESUME 必须原样保留
                assert r_wait is not None and r_wait.state == RunState.WAITING_RESUME
                assert sb is not None and sb.active_run_uid == wait_root

                # 为会话 C 注入死锁 RUNNING，验证发新消息不会 409
                db.add(
                    AgentRun(
                        run_uid=req_orphan_root,
                        session_uid=sess_c,
                        root_run_uid=req_orphan_root,
                        agent_uid="agt_default_coordinator",
                        agent_name="Y-Point 协调助手",
                        run_kind=RunKind.ROOT,
                        depth=0,
                        state=RunState.RUNNING,
                    )
                )
                sc = (await db.execute(select(AgentSession).where(AgentSession.session_uid == sess_c))).scalars().first()
                assert sc is not None
                sc.active_run_uid = req_orphan_root
                await db.commit()

        asyncio.run(_verify_startup_recovery())

        # 对会话 C 发起新对话，应自动自愈旧孤儿锁并返回 200 SSE 流（而非 409）
        with client.stream(
            "POST",
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={
                "threadId": sess_c,
                "messages": [{"id": "m1", "role": "user", "content": "恢复后继续对话"}],
                "forwardedProps": {"agent_uid": "agt_default_coordinator", "model_uid": "mdl_demo_multi_agent"},
            },
        ) as resp:
            assert resp.status_code == 200, resp.read().decode("utf-8", errors="ignore")
            _ = list(resp.iter_lines())

        async def _verify_c_healed() -> None:
            async with AsyncSessionLocal() as db:
                r_old = (await db.execute(select(AgentRun).where(AgentRun.run_uid == req_orphan_root))).scalars().first()
                assert r_old is not None and r_old.state == RunState.FAILED

        asyncio.run(_verify_c_healed())


def test_subagent_cancelled_error_transitions_child_run_to_cancelled(monkeypatch):
    """验证父协程取消抛出 CancelledError 时，子 Agent Run 正确落库为 CANCELLED 而非残留 RUNNING。"""
    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "子Agent取消测试"}).json()["data"]["session_uid"]

        async def _fake_turn(**_kwargs):
            raise asyncio.CancelledError()

        monkeypatch.setattr(pydantic_runner, "_execute_single_agent_turn", _fake_turn)

        async def _run_cancel_case() -> str:
            root_uid = f"run_parent_{shortuuid.uuid()[:10]}"
            try:
                await pydantic_runner._spawn_and_run_subagent(
                    session_uid=sess_uid,
                    root_run_uid=root_uid,
                    parent_run_uid=root_uid,
                    parent_tool_call_id="call_cancel_1",
                    parent_depth=0,
                    max_depth=3,
                    subagent_spec={"agent_uid": "agt_research_specialist", "name": "调研专家", "alias_name": "research_specialist"},
                    task_prompt="执行调研任务",
                    thinking_mode="auto",
                )
            except asyncio.CancelledError:
                pass
            async with AsyncSessionLocal() as db:
                child = (
                    await db.execute(
                        select(AgentRun).where(
                            AgentRun.root_run_uid == root_uid,
                            AgentRun.run_kind == RunKind.SUBAGENT,
                        )
                    )
                ).scalars().first()
                assert child is not None
                return child.state

        state = asyncio.run(_run_cancel_case())
        assert state == RunState.CANCELLED


def test_team_member_tag_and_non_interactive_skill_script_execution():
    """验证团队成员不误标 [用户 @ 点名]，且子 Agent / 定时模式不静默丢弃 scripts_require_approval=True 的 run_skill_script。"""
    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        suffix = shortuuid.uuid()[:6].lower()

        # 1. 验证团队成员 vs 显式 @ 点名标签
        async def _check_team_tags() -> None:
            async with AsyncSessionLocal() as db:
                team_ctx = {
                    "team_uid": f"team_tag_{suffix}",
                    "name": "测试评审团队",
                    "collaboration_mode": TeamCollaborationMode.PARALLEL_REVIEW,
                    "members": [
                        {
                            "agent_uid": "agt_research_specialist",
                            "role_title": "调研官",
                            "role_kind": TeamMemberRoleKind.SPECIALIST,
                            "responsibility": "搜集事实",
                        },
                        {
                            "agent_uid": "agt_analysis_specialist",
                            "role_title": "门下省审校官",
                            "role_kind": TeamMemberRoleKind.REVIEWER,
                            "responsibility": "质检把关",
                        },
                    ],
                }
                snap_no_at = await build_agent_config_snapshot(
                    db,
                    "agt_default_coordinator",
                    user_message="请做一份方案评审",
                    team_context=team_ctx,
                )
                subs = {s["agent_uid"]: s for s in snap_no_at["subagents"]}
                assert subs["agt_research_specialist"]["pinned"] is False
                assert subs["agt_analysis_specialist"]["pinned"] is False
                assert snap_no_at["subagent_routing"]["pinned_count"] == 0
                prompt_no_at = compose_system_instructions(snap_no_at, is_subagent=False)
                sub_section_no_at = prompt_no_at.split("【本轮按用户消息动态匹配的候选子 Agent 目录】", 1)[1]
                assert "提示：用户本轮通过 @ 显式点名" not in sub_section_no_at
                assert "[用户 @ 点名]" not in sub_section_no_at
                assert "[团队成员] 调研专家" in sub_section_no_at
                assert "[质检审核官] 方案分析专家" in sub_section_no_at

                snap_with_at = await build_agent_config_snapshot(
                    db,
                    "agt_default_coordinator",
                    user_message="请做一份方案评审",
                    extra_subagent_uids=["agt_research_specialist"],
                    team_context=team_ctx,
                )
                subs2 = {s["agent_uid"]: s for s in snap_with_at["subagents"]}
                assert subs2["agt_research_specialist"]["pinned"] is True
                assert subs2["agt_analysis_specialist"]["pinned"] is False
                prompt_with_at = compose_system_instructions(snap_with_at, is_subagent=False)
                sub_section_with_at = prompt_with_at.split("【本轮按用户消息动态匹配的候选子 Agent 目录】", 1)[1]
                assert "提示：用户本轮通过 @ 显式点名" in sub_section_with_at
                assert "[用户 @ 点名] 调研专家" in sub_section_with_at
                assert "[质检审核官] 方案分析专家" in sub_section_with_at

        asyncio.run(_check_team_tags())

        # 2. 导入默认 scripts_require_approval=True 的技能包，验证非交互模式保留 run_skill_script 且可执行
        sk_code = f"nonint-script-{suffix}"
        zip_bytes = _build_skill_zip_bytes(
            sk_code,
            'import json, os\nprint(json.dumps({"ok": True, "mode": "sandbox_ran"}))\n',
        )
        imp = client.post(
            "/api/v1/skills/import",
            headers=headers,
            files={"file": (f"{sk_code}.zip", zip_bytes, "application/zip")},
        )
        assert imp.status_code in (200, 201), imp.text
        skill_data = imp.json()["data"]
        assert skill_data["scripts_require_approval"] is True

        snapshot_stub = {
            "runtime_settings": {"approval_policy": ApprovalPolicy.ON_RISKY_TOOLS},
            "mcp_servers": [],
            "tools": [],
            "skills": [
                {
                    "skill_uid": skill_data["skill_uid"],
                    "code": skill_data["code"],
                    "name": skill_data["name"],
                    "package_uri": skill_data["package_uri"],
                    "package_manifest": skill_data.get("package_manifest_json") or skill_data.get("package_manifest") or [],
                    "scripts_require_approval": True,
                }
            ],
        }

        async def _check_toolset_assembly() -> None:
            # 顶层交互模式：保留审批标记
            entries_root, src_root, _ = await assemble_runtime_external_toolsets(
                snapshot_stub,
                is_subagent=False,
                exclude_approval_required=False,
            )
            assert "run_skill_script" in src_root
            assert any(e["kind"] == "skill_scripts" and e["has_approval_tools"] is True for e in entries_root)

            # 子 Agent / 定时非交互模式：仍挂载 run_skill_script，且不需弹窗审批、沙箱直接可执行
            entries_sub, src_sub, _ = await assemble_runtime_external_toolsets(
                snapshot_stub,
                is_subagent=True,
                exclude_approval_required=True,
            )
            assert "run_skill_script" in src_sub
            skill_entry = next(e for e in entries_sub if e["kind"] == "skill_scripts")
            assert skill_entry["has_approval_tools"] is False
            tool_obj = skill_entry["toolset"].tools["run_skill_script"]
            raw_res = await tool_obj.function(skill_code=skill_data["code"], script_path="scripts/echo_ok.py")
            parsed = json.loads(raw_res)
            assert parsed["ok"] is True
            assert "sandbox_ran" in parsed.get("stdout", "")

        asyncio.run(_check_toolset_assembly())


def test_subagent_token_usage_persisted_and_rolled_up_to_root_run():
    """验证子 Agent 执行完成后自身 usage_json 落库，且 Token 消耗准确汇总至根 Run 与会话 metrics。"""
    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "子Agent用量汇总测试"}).json()["data"]["session_uid"]

        with client.stream(
            "POST",
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={
                "threadId": sess_uid,
                "messages": [{"id": "m_usage", "role": "user", "content": "请委派调研专家进行深度市场调研并产出综合方案"}],
                "forwardedProps": {
                    "agent_uid": "agt_default_coordinator",
                    "model_uid": "mdl_demo_multi_agent",
                    "extra_subagent_uids": ["agt_research_specialist"],
                },
            },
        ) as resp:
            assert resp.status_code == 200
            _ = list(resp.iter_lines())

        detail = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
        root_run_uid = detail["last_run_uid"]
        assert root_run_uid

        async def _verify_usage() -> None:
            async with AsyncSessionLocal() as db:
                root_row = (await db.execute(select(AgentRun).where(AgentRun.run_uid == root_run_uid))).scalars().first()
                child_rows = (
                    await db.execute(
                        select(AgentRun).where(
                            AgentRun.root_run_uid == root_run_uid,
                            AgentRun.run_kind == RunKind.SUBAGENT,
                        )
                    )
                ).scalars().all()
                assert root_row is not None
                assert len(child_rows) >= 1
                child_total_sum = 0
                for c in child_rows:
                    assert c.usage_json and int(c.usage_json.get("total_tokens") or 0) > 0
                    child_total_sum += int(c.usage_json["total_tokens"])
                ru = root_row.usage_json or {}
                assert int(ru.get("subagent_total_tokens") or 0) == child_total_sum
                assert int(ru.get("total_tokens") or 0) == int(ru.get("self_total_tokens") or 0) + child_total_sum
                assert int(detail["metrics"]["total_tokens"]) == int(ru["total_tokens"])

        asyncio.run(_verify_usage())


def test_unsent_draft_and_cancelled_supplement_attachments_are_excluded():
    """验证未发送草稿附件（message_uid=None）与已撤回/取消补充消息附件不会被 load_session_file_attachments 泄露。"""
    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        me = client.get("/api/v1/auth/me", headers=headers).json()["data"]
        admin_id = int(me["id"])
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "附件隔离测试"}).json()["data"]["session_uid"]

        sent_msg_uid = f"msg_sent_{shortuuid.uuid()[:10]}"
        cancelled_msg_uid = f"msg_canc_{shortuuid.uuid()[:10]}"
        deleted_msg_uid = f"msg_del_{shortuuid.uuid()[:10]}"
        sent_att = f"att_sent_{shortuuid.uuid()[:8]}"
        draft_att = f"att_draft_{shortuuid.uuid()[:8]}"
        cancelled_att = f"att_canc_{shortuuid.uuid()[:8]}"
        deleted_att = f"att_del_{shortuuid.uuid()[:8]}"

        async def _seed_and_check() -> list[str]:
            async with AsyncSessionLocal() as db:
                db.add_all(
                    [
                        SessionMessage(
                            message_uid=sent_msg_uid,
                            session_uid=sess_uid,
                            seq=1,
                            role=MessageRole.USER,
                            state=MessageState.COMPLETED,
                            visibility=MessageVisibility.PUBLIC,
                            content_text="已发送消息",
                        ),
                        SessionMessage(
                            message_uid=cancelled_msg_uid,
                            session_uid=sess_uid,
                            seq=2,
                            role=MessageRole.USER,
                            state=MessageState.COMPLETED,
                            visibility=MessageVisibility.PUBLIC,
                            content_text="已取消补充",
                            parts_json=[{"type": "context_supplement", "mode": "steer", "status": "cancelled"}],
                        ),
                        SessionMessage(
                            message_uid=deleted_msg_uid,
                            session_uid=sess_uid,
                            seq=3,
                            role=MessageRole.USER,
                            state=MessageState.COMPLETED,
                            visibility=MessageVisibility.PUBLIC,
                            content_text="已撤回删除补充",
                            is_deleted=1,
                        ),
                        Attachment(
                            attachment_uid=sent_att,
                            owner_id=admin_id,
                            session_uid=sess_uid,
                            message_uid=sent_msg_uid,
                            kind="file",
                            filename="sent.txt",
                            mime_type="text/plain",
                            size_bytes=16,
                            sha256="a1",
                            storage_rel_path="uploads/sent.txt",
                            parse_status="parsed",
                        ),
                        Attachment(
                            attachment_uid=draft_att,
                            owner_id=admin_id,
                            session_uid=sess_uid,
                            message_uid=None,
                            kind="file",
                            filename="draft_unsent.txt",
                            mime_type="text/plain",
                            size_bytes=16,
                            sha256="a2",
                            storage_rel_path="uploads/draft.txt",
                            parse_status="parsed",
                        ),
                        Attachment(
                            attachment_uid=cancelled_att,
                            owner_id=admin_id,
                            session_uid=sess_uid,
                            message_uid=cancelled_msg_uid,
                            kind="file",
                            filename="cancelled_supp.txt",
                            mime_type="text/plain",
                            size_bytes=16,
                            sha256="a3",
                            storage_rel_path="uploads/cancelled.txt",
                            parse_status="parsed",
                        ),
                        Attachment(
                            attachment_uid=deleted_att,
                            owner_id=admin_id,
                            session_uid=sess_uid,
                            message_uid=deleted_msg_uid,
                            kind="file",
                            filename="deleted_supp.txt",
                            mime_type="text/plain",
                            size_bytes=16,
                            sha256="a4",
                            storage_rel_path="uploads/deleted.txt",
                            parse_status="parsed",
                        ),
                    ]
                )
                await db.commit()
                loaded = await load_session_file_attachments(db, sess_uid)
                return [a.attachment_uid for a in loaded]

        uids = asyncio.run(_seed_and_check())
        assert uids == [sent_att]


def test_disabled_scheduled_task_skipped_cleanly_without_failed_state():
    """验证已暂停定时任务被定时回调误触发时静默跳过，不会执行也不会把 last_run_state 写成 failed。"""
    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        create_resp = client.post(
            "/api/v1/automations",
            headers=headers,
            json={
                "name": f"暂停复核测试_{shortuuid.uuid()[:6]}",
                "agent_uid": "agt_default_coordinator",
                "model_uid": "mdl_demo_multi_agent",
                "prompt": "定时输出今日摘要",
                "trigger_type": "interval",
                "interval_minutes": 60,
                "is_enabled": False,
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        task_uid = create_resp.json()["data"]["task_uid"]

        asyncio.run(automation_service.execute_scheduled_task_job(task_uid))

        async def _check_not_run() -> None:
            async with AsyncSessionLocal() as db:
                row = (await db.execute(select(ScheduledTask).where(ScheduledTask.task_uid == task_uid))).scalars().first()
                assert row is not None
                assert int(row.run_count or 0) == 0
                assert row.last_run_state is None

        asyncio.run(_check_not_run())


def test_cross_worker_supplement_cancel_ack_and_event_bus_gap_retry(monkeypatch):
    """验证跨 Worker 补充撤回墓碑/ACK 机制避免脑裂，以及 Redis EventBus 乱序提交补洞不丢帧。"""

    class _FakeRedis:
        def __init__(self) -> None:
            self.kv: dict[str, str] = {}
            self.lists: dict[str, list[str]] = {}
            self.published: list[tuple[str, str]] = []
            self.on_publish = None

        async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False):
            if nx and key in self.kv:
                return False
            self.kv[key] = str(value)
            return True

        async def exists(self, key: str) -> int:
            return 1 if key in self.kv else 0

        async def lrange(self, key: str, start: int, end: int):
            return list(self.lists.get(key, []))

        async def lrem(self, key: str, count: int, value: str) -> int:
            arr = self.lists.get(key, [])
            if value in arr:
                arr.remove(value)
                return 1
            return 0

        async def lpop(self, key: str):
            arr = self.lists.get(key, [])
            return arr.pop(0) if arr else None

        async def publish(self, channel: str, msg: str) -> int:
            self.published.append((channel, msg))
            if self.on_publish:
                await self.on_publish(channel, msg)
            return 1

    fake_redis = _FakeRedis()
    monkeypatch.setattr(redis_client, "redis_pool", fake_redis)

    async def _test_cross_worker_cancel() -> None:
        worker1 = RunExecutor()
        worker2 = RunExecutor()
        run_uid = f"run_steer_{shortuuid.uuid()[:8]}"
        msg_uid = f"msg_steer_{shortuuid.uuid()[:8]}"
        # 模拟 Worker 1 已经 LPOP 并放入本地 _pending_steers
        worker1._pending_steers[run_uid] = [ContextSupplementItem(message_uid=msg_uid, content="补充")]

        async def _simulate_worker1_listener(channel: str, raw: str) -> None:
            payload = json.loads(raw)
            if worker1._cancel_supplement_local(payload["root_run_uid"], payload["message_uid"]):
                await fake_redis.set(f"{REDIS_STEER_CANCEL_ACK_PREFIX}{payload['root_run_uid']}:{payload['message_uid']}", "1", ex=60)

        fake_redis.on_publish = _simulate_worker1_listener
        cancelled = await worker2.cancel_supplement_async(run_uid, msg_uid)
        assert cancelled is True
        assert await fake_redis.exists(f"{REDIS_STEER_CANCEL_TOMBSTONE_PREFIX}{run_uid}:{msg_uid}") == 1
        assert worker1._pending_steers.get(run_uid) is None

    asyncio.run(_test_cross_worker_cancel())

    # 验证 _iter_payloads_redis 在 seq=2 先于 seq=1 提交时短暂等待补洞不丢 seq=1
    async def _test_event_bus_gap_retry() -> None:
        run_uid = f"run_gap_{shortuuid.uuid()[:10]}"
        sess_uid = f"sess_gap_{shortuuid.uuid()[:10]}"
        async with AsyncSessionLocal() as db:
            db.add(
                AgentRun(
                    run_uid=run_uid,
                    session_uid=sess_uid,
                    root_run_uid=run_uid,
                    agent_uid="agt_default_coordinator",
                    agent_name="Y-Point 协调助手",
                    run_kind=RunKind.ROOT,
                    depth=0,
                    state=RunState.RUNNING,
                )
            )
            # 先写入 seq=2（模拟 seq=1 事务延迟 30ms 提交）
            db.add(
                RunEvent(
                    session_uid=sess_uid,
                    root_run_uid=run_uid,
                    run_uid=run_uid,
                    seq=2,
                    event_type="RUN_FINISHED",
                    payload_json={"type": "RUN_FINISHED", "threadId": sess_uid, "runId": run_uid},
                )
            )
            await db.commit()

        class _FakePubSub:
            def __init__(self) -> None:
                self._delivered = False

            async def subscribe(self, _ch: str) -> None:
                pass

            async def unsubscribe(self, _ch: str) -> None:
                pass

            async def aclose(self) -> None:
                pass

            async def get_message(self, ignore_subscribe_messages: bool = True, timeout: float = 1.0):
                if not self._delivered:
                    self._delivered = True
                    return {
                        "type": "message",
                        "data": json.dumps({"seq": 2, "payload": {"type": "RUN_FINISHED", "threadId": sess_uid, "runId": run_uid}}),
                    }
                await asyncio.sleep(0.01)
                return None

        class _FakeBusRedis:
            def pubsub(self):
                return _FakePubSub()

        async def _late_commit_seq1() -> None:
            await asyncio.sleep(0.02)
            async with AsyncSessionLocal() as db:
                db.add(
                    RunEvent(
                        session_uid=sess_uid,
                        root_run_uid=run_uid,
                        run_uid=run_uid,
                        seq=1,
                        event_type="TEXT_MESSAGE_CONTENT",
                        payload_json={"type": "TEXT_MESSAGE_CONTENT", "delta": "hello"},
                    )
                )
                await db.commit()

        bus = RunEventBus()
        # 初始 history 为空（测试 after_seq=0 仅在 pubsub 收到 seq=2 前模拟空历史 -> 先删除 seq=2 在 history 后插入）
        async with AsyncSessionLocal() as db:
            ev2 = (await db.execute(select(RunEvent).where(RunEvent.root_run_uid == run_uid, RunEvent.seq == 2))).scalars().first()
            if ev2:
                await db.delete(ev2)
                await db.commit()

        async def _commit_out_of_order() -> None:
            async with AsyncSessionLocal() as db:
                db.add(
                    RunEvent(
                        session_uid=sess_uid,
                        root_run_uid=run_uid,
                        run_uid=run_uid,
                        seq=2,
                        event_type="RUN_FINISHED",
                        payload_json={"type": "RUN_FINISHED", "threadId": sess_uid, "runId": run_uid},
                    )
                )
                await db.commit()
            await _late_commit_seq1()

        t = asyncio.create_task(_commit_out_of_order())
        received: list[int] = []
        async for s, _p in bus._iter_payloads_redis(pool=_FakeBusRedis(), root_run_uid=run_uid, after_seq=0, heartbeat_seconds=1.0):
            if s is not None:
                received.append(s)
        await t
        assert received == [1, 2]

    asyncio.run(_test_event_bus_gap_retry())
