# @Time    : 2026-12-14 11:20:00
# @Author  : yangyuexiong
# @File    : test_runtime_stability.py

"""Batch 2 运行时稳定性、并发、流式取消、沙箱治理、pgvector 与 Vision OCR 回归测试。"""

import asyncio
import os
from pathlib import Path
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest
import shortuuid
from sqlalchemy import select

from app.core.enums import (
    ApprovalPolicy,
    InterruptKind,
    InterruptState,
    MessageRole,
    MessageState,
    MessageVisibility,
    RepairAction,
    RunFailureCode,
    RunKind,
    RunState,
    RunTriggerType,
    ThinkingMode,
    ToolExecutionType,
)
from app.db.session import AsyncSessionLocal
from app.main import create_app
from app.models.admin import Admin
from app.models.runs.agent_run import AgentRun
from app.models.runs.run_event import RunEvent
from app.models.runs.run_interrupt import RunInterrupt
from app.models.sessions.agent_session import AgentSession
from app.models.sessions.attachment import Attachment
from app.models.sessions.session_message import SessionMessage
from app.models.tools.sandbox_audit import SandboxAudit
from app.runtime.engine import pydantic_runner
from app.runtime.harness.external_toolsets import assemble_runtime_external_toolsets, build_custom_http_toolset
from app.runtime.harness.sandbox_governance import reset_governance_state_for_tests
from app.runtime.harness.script_executor import SubprocessScriptExecutor
from app.services.attachments import document_indexer
from app.services.knowledge import pgvector_store
from app.services.runs import run_service


def _login_headers(client: TestClient) -> dict[str, str]:
    """登录默认演示账号并返回 Bearer 鉴权请求头。"""
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "admin123"},
    )
    assert resp.status_code == 200, resp.text
    token = resp.json()["data"]["token"]
    return {"Authorization": f"Bearer {token}"}


def test_recursive_subagent_depth2_no_semaphore_deadlock(monkeypatch):
    """验证 max_concurrent_subagents=1 时 depth-1 -> depth-2 递归委派不会因复用父信号量而死锁。"""
    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "递归信号量测试"}).json()["data"]["session_uid"]

        async def _fake_snapshot(_db, agent_uid: str, **_kwargs):
            return {
                "agent": {"agent_uid": agent_uid, "code": agent_uid, "name": f"Agent-{agent_uid}"},
                "model": {"provider_uid": "prv_fake", "provider_code": "openai", "model_code": "gpt-4o-mini"},
                "runtime_settings": {
                    "max_subagent_depth": 3,
                    "max_concurrent_subagents": 1,
                    "enable_subagent_delegation": True,
                },
                "subagents": [],
                "skills": [],
                "tools": [],
                "mcp_servers": [],
                "knowledge_bases": [],
            }

        visited_depths: list[int] = []

        async def _fake_real_ai(**kwargs):
            depth = kwargs["depth"]
            visited_depths.append(depth)
            if depth == 1:
                sem = kwargs.get("subagent_semaphore") or asyncio.Semaphore(1)
                child_res = await pydantic_runner._spawn_and_run_subagent(
                    session_uid=kwargs["session_uid"],
                    root_run_uid=kwargs["root_run_uid"],
                    parent_run_uid=kwargs["run_uid"],
                    parent_tool_call_id="call_depth2",
                    parent_depth=depth,
                    max_depth=kwargs.get("effective_max_depth") or 3,
                    subagent_spec={"agent_uid": "agt_depth_2", "alias_name": "depth2"},
                    task_prompt="depth 2 task",
                    thinking_mode=ThinkingMode.DISABLED.value,
                    ancestor_agent_uids=kwargs.get("ancestor_agent_uids"),
                    subagent_semaphore=sem,
                    owner_id=kwargs.get("owner_id"),
                )
                assert child_res["ok"] is True
                return "depth1_done", [], False
            return "depth2_done", [], False

        monkeypatch.setattr(pydantic_runner, "build_agent_config_snapshot", _fake_snapshot)
        monkeypatch.setattr(pydantic_runner, "_execute_real_pydantic_ai", _fake_real_ai)

        async def _run():
            root_sem = asyncio.Semaphore(1)
            return await asyncio.wait_for(
                pydantic_runner._spawn_and_run_subagent(
                    session_uid=sess_uid,
                    root_run_uid=f"run_root_{shortuuid.uuid()[:8]}",
                    parent_run_uid=f"run_root_{shortuuid.uuid()[:8]}",
                    parent_tool_call_id="call_depth1",
                    parent_depth=0,
                    max_depth=2,
                    subagent_spec={"agent_uid": "agt_depth_1", "alias_name": "depth1"},
                    task_prompt="depth 1 task",
                    thinking_mode=ThinkingMode.DISABLED.value,
                    ancestor_agent_uids={"agt_root"},
                    subagent_semaphore=root_sem,
                    owner_id=1,
                ),
                timeout=5.0,
            )

        res = asyncio.run(_run())
        assert res["ok"] is True
        assert visited_depths == [1, 2]


def test_parallel_append_message_no_seq_collision():
    """验证并发向同一会话写入 10 条消息时不会触发唯一键冲突，且 seq 严格连续递增。"""
    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "并发消息序号测试"}).json()["data"]["session_uid"]
        root_run_uid = f"run_seq_{shortuuid.uuid()[:8]}"

        async def _run():
            tasks = [
                pydantic_runner._append_message(
                    session_uid=sess_uid,
                    root_run_uid=root_run_uid,
                    run_uid=f"{root_run_uid}_{i}",
                    role=MessageRole.ASSISTANT,
                    visibility=MessageVisibility.INTERNAL,
                    content_text=f"subagent message {i}",
                )
                for i in range(10)
            ]
            uids = await asyncio.gather(*tasks)
            assert len(set(uids)) == 10

            async with AsyncSessionLocal() as db:
                msgs = (
                    await db.execute(
                        select(SessionMessage)
                        .where(SessionMessage.session_uid == sess_uid)
                        .order_by(SessionMessage.seq.asc())
                    )
                ).scalars().all()
                sess = (await db.execute(select(AgentSession).where(AgentSession.session_uid == sess_uid))).scalars().first()
                return [m.seq for m in msgs], (sess.last_message_seq if sess else 0)

        seqs, last_seq = asyncio.run(_run())
        assert seqs == list(range(1, 11))
        assert last_seq == 10


def test_execute_root_run_pre_stream_failure_cleans_up(monkeypatch):
    """验证 execute_root_run 在预流阶段（如历史修复）抛异常时，正确落库 FAILED、清空 active_run_uid 并发布 RUN_ERROR。"""
    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "预流异常清理测试"}).json()["data"]["session_uid"]
        run_uid = f"run_prefail_{shortuuid.uuid()[:8]}"

        async def _boom(_db, _session_uid: str):
            raise RuntimeError("boom pre-stream setup failure")

        monkeypatch.setattr(pydantic_runner, "repair_session_history", _boom)

        async def _run():
            async with AsyncSessionLocal() as db:
                sess = (await db.execute(select(AgentSession).where(AgentSession.session_uid == sess_uid))).scalars().first()
                assert sess is not None
                sess.active_run_uid = run_uid
                db.add(
                    AgentRun(
                        run_uid=run_uid,
                        session_uid=sess_uid,
                        root_run_uid=run_uid,
                        agent_uid="agt_test",
                        agent_name="测试助手",
                        run_kind=RunKind.ROOT,
                        depth=0,
                        trigger_type=RunTriggerType.USER_MESSAGE,
                        state=RunState.QUEUED,
                        thinking_mode=ThinkingMode.DISABLED.value,
                        input_payload_json={"message": "hello"},
                        agent_config_snapshot_json={"agent": {"agent_uid": "agt_test", "code": "test", "name": "测试助手"}, "model": {}},
                    )
                )
                await db.commit()

            await pydantic_runner.execute_root_run(root_run_uid=run_uid)

            async with AsyncSessionLocal() as db:
                row = (await db.execute(select(AgentRun).where(AgentRun.run_uid == run_uid))).scalars().first()
                sess = (await db.execute(select(AgentSession).where(AgentSession.session_uid == sess_uid))).scalars().first()
                events = (
                    await db.execute(select(RunEvent).where(RunEvent.root_run_uid == run_uid).order_by(RunEvent.seq.asc()))
                ).scalars().all()
                return row, sess, events

        row, sess, events = asyncio.run(_run())
        assert row is not None and row.state == RunState.FAILED
        assert "boom pre-stream" in (row.error_message or "")
        assert sess is not None and sess.active_run_uid is None
        assert any(ev.event_type == "RUN_ERROR" for ev in events)


def test_cancel_waiting_resume_run_cancels_interrupts_and_publishes_error():
    """验证取消 WAITING_RESUME 运行时同步取消待审批 RunInterrupt 并发布终端 RUN_ERROR 事件。"""
    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "取消审批暂停测试"}).json()["data"]["session_uid"]
        run_uid = f"run_wait_{shortuuid.uuid()[:8]}"
        intr_uid = f"int_wait_{shortuuid.uuid()[:8]}"

        async def _run():
            async with AsyncSessionLocal() as db:
                admin = (await db.execute(select(Admin).where(Admin.username == "admin"))).scalars().first()
                assert admin is not None
                sess = (await db.execute(select(AgentSession).where(AgentSession.session_uid == sess_uid))).scalars().first()
                assert sess is not None
                sess.active_run_uid = run_uid
                db.add(
                    AgentRun(
                        run_uid=run_uid,
                        session_uid=sess_uid,
                        root_run_uid=run_uid,
                        agent_uid="agt_test",
                        agent_name="测试助手",
                        run_kind=RunKind.ROOT,
                        depth=0,
                        trigger_type=RunTriggerType.USER_MESSAGE,
                        state=RunState.WAITING_RESUME,
                        thinking_mode=ThinkingMode.DISABLED.value,
                        input_payload_json={"message": "run risky tool"},
                        agent_config_snapshot_json={},
                    )
                )
                db.add(
                    RunInterrupt(
                        interrupt_uid=intr_uid,
                        session_uid=sess_uid,
                        root_run_uid=run_uid,
                        run_uid=run_uid,
                        tool_call_id="tc_wait_1",
                        kind=InterruptKind.TOOL_APPROVAL,
                        state=InterruptState.PENDING,
                        title="高风险审批",
                        prompt_text="请确认",
                        request_payload_json={"tool_name": "danger_tool"},
                    )
                )
                await db.commit()

                res = await run_service.cancel_run(db, admin.id, run_uid)
                assert res["state"] == RunState.CANCELLED

            async with AsyncSessionLocal() as db:
                row = (await db.execute(select(AgentRun).where(AgentRun.run_uid == run_uid))).scalars().first()
                intr = (await db.execute(select(RunInterrupt).where(RunInterrupt.interrupt_uid == intr_uid))).scalars().first()
                sess = (await db.execute(select(AgentSession).where(AgentSession.session_uid == sess_uid))).scalars().first()
                events = (
                    await db.execute(select(RunEvent).where(RunEvent.root_run_uid == run_uid).order_by(RunEvent.seq.asc()))
                ).scalars().all()
                return row, intr, sess, events

        row, intr, sess, events = asyncio.run(_run())
        assert row is not None and row.state == RunState.CANCELLED
        assert row.failure_code == RunFailureCode.CANCELLED_BY_USER
        assert intr is not None and intr.state == InterruptState.CANCELLED
        assert intr.resolved_at is not None
        assert sess is not None and sess.active_run_uid is None
        event_types = [ev.event_type for ev in events]
        assert "STATE_DELTA" in event_types
        assert "RUN_ERROR" in event_types


def test_subagent_omits_approval_required_tools(tmp_path: Path):
    """验证子 Agent 装配外部工具时自动剔除需人工审批的工具，保留安全工具且不附加审批包装。"""
    pkg_dir = tmp_path / "skill_pkg"
    scripts_dir = pkg_dir / "scripts"
    scripts_dir.mkdir(parents=True)
    (scripts_dir / "run.py").write_text("print('ok')\n", encoding="utf-8")

    snapshot = {
        "runtime_settings": {"approval_policy": ApprovalPolicy.ON_RISKY_TOOLS.value},
        "mcp_servers": [],
        "tools": [
            {
                "code": "safe_lookup",
                "name": "安全查询",
                "execution_type": ToolExecutionType.HTTP_WEBHOOK.value,
                "execution_config_json": {"url": "https://example.com/safe", "method": "GET"},
                "default_requires_approval": False,
                "risk_level": "read_only",
            },
            {
                "code": "risky_delete",
                "name": "高危删除",
                "execution_type": ToolExecutionType.HTTP_WEBHOOK.value,
                "execution_config_json": {"url": "https://example.com/delete", "method": "DELETE"},
                "default_requires_approval": True,
                "risk_level": "write_destructive",
            },
        ],
        "skills": [
            {
                "skill_uid": "sk_risky",
                "code": "risky-skill",
                "name": "高危技能",
                "package_uri": str(pkg_dir),
                "scripts_require_approval": True,
                "package_manifest": [{"path": "scripts/run.py", "category": "script"}],
            }
        ],
    }

    entries, source_map, _warnings = asyncio.run(
        assemble_runtime_external_toolsets(snapshot, is_subagent=True, owner_id=99)
    )
    assert "safe_lookup" in source_map
    assert "risky_delete" not in source_map
    # 受控沙箱技能脚本在非交互模式（on_risky_tools）下保留执行能力，但不附加会触发 CallDeferred 的审批包装
    assert "run_skill_script" in source_map
    assert len(entries) == 2
    for entry in entries:
        assert entry["has_approval_tools"] is False
        assert type(entry["toolset"]).__name__ == "FunctionToolset"

    # 显式配置 ApprovalPolicy.ALWAYS 时，非交互模式仍应全量剔除（含技能脚本）
    strict_snapshot = {**snapshot, "runtime_settings": {"approval_policy": ApprovalPolicy.ALWAYS.value}}
    strict_entries, strict_source_map, _ = asyncio.run(
        assemble_runtime_external_toolsets(strict_snapshot, is_subagent=True, owner_id=99)
    )
    assert strict_entries == []
    assert "run_skill_script" not in strict_source_map


def test_runtime_custom_script_propagates_owner_id_to_quota_and_audit(monkeypatch):
    """验证运行期自定义脚本工具正确透传 owner_id，写入 SandboxAudit 并触发单用户限流配额。"""
    from app.core.config import get_config

    conf = get_config()
    monkeypatch.setattr(conf, "SCRIPT_SANDBOX_MODE", "subprocess")
    monkeypatch.setattr(conf, "SANDBOX_RATE_LIMIT_PER_MINUTE", 1)
    monkeypatch.setattr(conf, "SANDBOX_DAILY_QUOTA_PER_USER", 10)
    reset_governance_state_for_tests()

    test_owner_id = 424242
    spec = {
        "code": "owner_quota_probe",
        "name": "归属审计脚本",
        "execution_type": ToolExecutionType.PYTHON_SCRIPT.value,
        "execution_config_json": {
            "script_content": "print('hello_owner')",
            "timeout_seconds": 10,
            "sandbox_mode": "subprocess",
        },
        "requires_approval": False,
        "risk_level": "low",
    }

    try:
        with TestClient(create_app()):
            toolset, _ = build_custom_http_toolset(
                [spec],
                approval_policy=ApprovalPolicy.NEVER,
                owner_id=test_owner_id,
            )
            assert toolset is not None
            tool_fn = toolset.tools["owner_quota_probe"].function

            async def _run():
                first_out = await tool_fn()
                second_out = await tool_fn()
                async with AsyncSessionLocal() as db:
                    audits = (
                        await db.execute(
                            select(SandboxAudit)
                            .where(SandboxAudit.owner_id == test_owner_id, SandboxAudit.target_name == "owner_quota_probe")
                            .order_by(SandboxAudit.id.asc())
                        )
                    ).scalars().all()
                return first_out, second_out, audits

            out1, out2, audits = asyncio.run(_run())
            assert "hello_owner" in out1
            assert "ok" in out2 and '"ok": false' in out2.lower()
            assert len(audits) >= 2
            assert audits[0].owner_id == test_owner_id and audits[0].state == "ok"
            assert audits[-1].owner_id == test_owner_id and audits[-1].reject_reason == "rate_limited"
    finally:
        reset_governance_state_for_tests()


def test_subprocess_cancellation_kills_process_group_and_caps_huge_stdout(tmp_path: Path):
    """验证取消子进程执行时强杀整棵进程组避免孤儿残留，并验证超大 stdout 在内存中安全截断。"""
    executor = SubprocessScriptExecutor()
    pid_file = tmp_path / "child_pid.txt"

    script_with_grandchild = f"""
import subprocess, time
p = subprocess.Popen(["sleep", "30"])
with open({str(pid_file)!r}, "w", encoding="utf-8") as f:
    f.write(str(p.pid))
time.sleep(30)
"""

    async def _run_cancel_test():
        task = asyncio.create_task(
            executor.execute(
                execution_type=ToolExecutionType.PYTHON_SCRIPT.value,
                script_content=script_with_grandchild,
                arguments={},
                timeout_seconds=15,
            )
        )
        deadline = time.monotonic() + 5.0
        while not pid_file.exists() and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        assert pid_file.exists(), "子进程未能写出孙子进程 PID"
        child_pid = int(pid_file.read_text(encoding="utf-8").strip())

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        # 等待操作系统回收已杀死的进程组
        alive = True
        for _ in range(20):
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                alive = False
                break
            await asyncio.sleep(0.05)
        assert alive is False, f"取消后孙子进程 {child_pid} 仍存活"

    asyncio.run(_run_cancel_test())

    async def _run_cap_test():
        return await executor.execute(
            execution_type=ToolExecutionType.PYTHON_SCRIPT.value,
            script_content="import sys; sys.stdout.write('A' * (200 * 1024))",
            arguments={},
            timeout_seconds=10,
        )

    cap_res = asyncio.run(_run_cap_test())
    assert cap_res.ok is True
    assert cap_res.truncated is True
    assert len(cap_res.stdout.encode("utf-8")) <= 66 * 1024


def test_pgvector_store_uses_savepoint_and_caches_negative_probe():
    """验证 pgvector_store 使用 begin_nested SAVEPOINT 保护外层事务，并在探测失败后缓存负向结果避免重复执行 DDL。"""
    pgvector_store.reset_pgvector_cache()

    class _FakeSavepoint:
        def __init__(self, tracker: dict[str, int]):
            self._tracker = tracker

        async def __aenter__(self):
            self._tracker["savepoints"] += 1
            return self

        async def __aexit__(self, _exc_type, _exc, _tb):
            return False

    class _FakePgSession:
        def __init__(self):
            self.tracker = {"savepoints": 0, "executes": 0}

        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        def begin_nested(self):
            return _FakeSavepoint(self.tracker)

        async def execute(self, _stmt, _params=None):
            self.tracker["executes"] += 1
            raise RuntimeError("extension vector is not available")

        async def flush(self):
            return None

    fake_db = _FakePgSession()
    try:
        ok1 = asyncio.run(pgvector_store.ensure_pgvector_schema(fake_db))  # type: ignore[arg-type]
        assert ok1 is False
        assert fake_db.tracker["savepoints"] == 1
        assert fake_db.tracker["executes"] == 1

        # 第二次命中负向缓存，不应再次执行 DDL
        ok2 = asyncio.run(pgvector_store.ensure_pgvector_schema(fake_db))  # type: ignore[arg-type]
        assert ok2 is False
        assert fake_db.tracker["executes"] == 1
    finally:
        pgvector_store.reset_pgvector_cache()


def test_build_pydantic_history_no_duplicate_prompt_after_repair():
    """验证 repair_session_history 追加合成 TOOL 消息后，_build_pydantic_history 不会将当前轮 USER 输入重复塞入历史。"""
    msgs = [
        SessionMessage(
            message_uid="m1",
            session_uid="s1",
            root_run_uid="r1",
            run_uid="r1",
            seq=1,
            role=MessageRole.USER.value,
            state=MessageState.COMPLETED.value,
            visibility=MessageVisibility.PUBLIC.value,
            content_text="上一轮提问",
        ),
        SessionMessage(
            message_uid="m2",
            session_uid="s1",
            root_run_uid="r1",
            run_uid="r1",
            seq=2,
            role=MessageRole.ASSISTANT.value,
            state=MessageState.INCOMPLETE.value,
            visibility=MessageVisibility.PUBLIC.value,
            content_text="上一轮部分回复",
        ),
        SessionMessage(
            message_uid="m3",
            session_uid="s1",
            root_run_uid="r2",
            run_uid="r2",
            seq=3,
            role=MessageRole.USER.value,
            state=MessageState.COMPLETED.value,
            visibility=MessageVisibility.PUBLIC.value,
            content_text="当前轮次最新指令",
        ),
        SessionMessage(
            message_uid="m4",
            session_uid="s1",
            root_run_uid="r1",
            run_uid="r1",
            seq=4,
            role=MessageRole.TOOL.value,
            state=MessageState.REPAIRED.value,
            visibility=MessageVisibility.PUBLIC.value,
            content_text="已自动修复前次中断遗留的未闭合工具调用状态。",
            repair_action=RepairAction.SYNTHETIC_TOOL_ERROR.value,
        ),
    ]

    hist_explicit = pydantic_runner._build_pydantic_history(msgs, exclude_run_uid="r2")
    flat_explicit = " ".join(str(getattr(p, "content", "")) for m in hist_explicit for p in m.parts)
    assert "上一轮提问" in flat_explicit
    assert "上一轮部分回复" in flat_explicit
    assert "当前轮次最新指令" not in flat_explicit

    hist_fallback = pydantic_runner._build_pydantic_history(msgs)
    flat_fallback = " ".join(str(getattr(p, "content", "")) for m in hist_fallback for p in m.parts)
    assert "当前轮次最新指令" not in flat_fallback


def test_vision_ocr_keyless_openai_compatible_and_per_page_isolation(monkeypatch, tmp_path: Path):
    """验证 Vision OCR 支持本地无密钥 OpenAI-Compatible 模型，且单页失败时仍保存成功页面并标记剩余扫描页。"""
    import pymupdf
    from pydantic_ai.models.test import TestModel

    from app.runtime.engine import agent_factory

    async def _fake_provider_cfg(_provider_uid: str):
        return {
            "provider_type": "openai_compatible",
            "api_key": "",
            "base_url": "http://127.0.0.1:11434/v1",
            "timeout_seconds": 30,
            "max_retries": 0,
            "extra_headers": {},
        }

    monkeypatch.setattr(agent_factory, "resolve_provider_runtime_config", _fake_provider_cfg)
    monkeypatch.setattr(agent_factory, "build_pydantic_ai_model", lambda **_kwargs: TestModel(custom_output_text="本地视觉模型识别结果"))

    ocr_text = asyncio.run(
        document_indexer._default_vision_ocr_page(
            {"provider_uid": "prv_ollama", "model_code": "qwen2.5vl:7b"},
            1,
            b"\x89PNG\r\n\x1a\n",
        )
    )
    assert "本地视觉模型识别结果" in ocr_text

    # 构造 2 页真实扫描件（每页嵌入图像且无可选中文本）PDF
    pix_src = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 32, 32), False)
    pix_src.clear_with(240)
    png_img = pix_src.tobytes("png")
    doc = pymupdf.open()
    for _ in range(2):
        page = doc.new_page(width=200, height=200)
        page.insert_image(pymupdf.Rect(10, 10, 190, 190), stream=png_img)
    pdf_bytes = doc.tobytes()
    doc.close()

    async def _partial_fail_ocr(page_no: int, _png: bytes) -> str:
        if page_no == 2:
            raise RuntimeError("upstream vlm 502")
        return "第一页成功识别文本"

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "OCR 单页容错测试"}).json()["data"]["session_uid"]

        async def _run_bytes_and_att():
            async with AsyncSessionLocal() as db:
                bytes_res = await document_indexer.ocr_pdf_bytes_pages(
                    db,
                    pdf_bytes,
                    page_numbers=[1, 2],
                    max_pages=5,
                    ocr_page_fn=_partial_fail_ocr,
                )
                assert bytes_res == {1: "第一页成功识别文本"}

                # 验证附件分页 OCR 单页容错与剩余扫描页保留
                rel_name = f"test_ocr_{shortuuid.uuid()[:8]}.pdf"
                disk_path = document_indexer._UPLOAD_ROOT / rel_name
                disk_path.parent.mkdir(parents=True, exist_ok=True)
                disk_path.write_bytes(pdf_bytes)
                parsed = document_indexer.parse_document_structured(pdf_bytes, rel_name, "application/pdf")
                document_indexer.write_attachment_sidecars(disk_path, parsed["full_text"], parsed["index"])

                att = Attachment(
                    attachment_uid=f"att_{shortuuid.uuid()[:12]}",
                    owner_id=1,
                    session_uid=sess_uid,
                    kind="file",
                    filename=rel_name,
                    mime_type="application/pdf",
                    size_bytes=len(pdf_bytes),
                    storage_rel_path=rel_name,
                    sha256="0" * 64,
                    parse_status="needs_ocr",
                    extracted_text="",
                    extracted_chars=0,
                )
                db.add(att)
                await db.commit()
                await db.refresh(att)

                try:
                    att_res = await document_indexer.ocr_pdf_attachment_pages(
                        db,
                        att,
                        start_page=1,
                        end_page=2,
                        max_pages=5,
                        ocr_page_fn=_partial_fail_ocr,
                    )
                    return att_res
                finally:
                    for p in [
                        disk_path,
                        disk_path.with_suffix(disk_path.suffix + ".extracted.txt"),
                        disk_path.with_suffix(disk_path.suffix + ".index.json"),
                    ]:
                        try:
                            if p.exists():
                                p.unlink()
                        except Exception:
                            pass

        att_res = asyncio.run(_run_bytes_and_att())
        assert att_res["processed_pages"] == [1]
        assert "2" in att_res["failed_pages"]
        assert 2 in att_res["remaining_scanned_pages"]
        assert att_res["parse_status"] == "partial_ocr"
