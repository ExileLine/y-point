# @Time    : 2026-12-22 16:50:00
# @Author  : yangyuexiong
# @File    : test_phase2_ux_and_permissions.py

"""Phase 2 UX 与权限交互增强回归测试：Agent can_manage/一键克隆、会话实时角标、产物批量 ZIP 打包与供应商删除护栏。"""

import asyncio
from io import BytesIO
import os
import zipfile

from fastapi.testclient import TestClient
import shortuuid
from sqlalchemy import delete, select

from app.core.enums import ArtifactKind, InterruptKind, InterruptState, RunState
from app.db.session import AsyncSessionLocal
from app.main import create_app
from app.models.admin import Admin
from app.models.runs.agent_run import AgentRun
from app.models.runs.run_interrupt import RunInterrupt
from app.models.sessions.agent_session import AgentSession
from app.runtime.harness.artifact_toolset import (
    XLSX_MIME_TYPE,
    create_binary_run_artifact,
    create_run_artifact,
    resolve_artifact_file_path,
)


def _login(client: TestClient, username: str, password: str) -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['data']['token']}"}


def _create_member(username: str, password: str) -> int:
    async def _run() -> int:
        async with AsyncSessionLocal() as db:
            user = Admin(username=username, password="", nickname=username)
            await user.set_password(password)
            db.add(user)
            await db.commit()
            await db.refresh(user)
            return int(user.id)

    return asyncio.run(_run())


def test_agent_can_manage_and_clone_rbac_and_bindings():
    """验证 AgentOut.can_manage 权限字段，以及一键克隆可拷贝有权限绑定、剥离他人私有绑定并拦截越权克隆私有 Agent。"""
    suffix = shortuuid.uuid()[:6].lower()
    member_name = f"member_p2_{suffix}"
    member_pass = "MemberPass123!"
    member_id: int | None = None

    with TestClient(create_app()) as client:
        admin_headers = _login(client, "admin", "admin123")
        member_id = _create_member(member_name, member_pass)
        member_headers = _login(client, member_name, member_pass)

        shared_tool_uid = None
        private_tool_uid = None
        shared_skill_uid = None
        private_kb_uid = None
        shared_agent_uid = None
        private_agent_uid = None
        cloned_uid = None

        try:
            # 1. 默认主 Agent：管理员可管，普通成员只读（can_manage=False）
            admin_agents = client.get("/api/v1/agents?page=1&page_size=100", headers=admin_headers).json()["data"]["items"]
            member_agents = client.get("/api/v1/agents?page=1&page_size=100", headers=member_headers).json()["data"]["items"]
            admin_default = next(a for a in admin_agents if a["is_default"])
            member_default = next(a for a in member_agents if a["is_default"])
            assert admin_default["can_manage"] is True
            assert member_default["can_manage"] is False

            # 2. 准备 1 个团队共享工具、1 个管理员私有工具、1 个共享技能、1 个管理员私有知识库
            t_shared = client.post(
                "/api/v1/tools",
                headers=admin_headers,
                json={
                    "code": f"p2_shared_tol_{suffix}",
                    "name": "共享工具",
                    "execution_type": "http_webhook",
                    "execution_config_json": {"url": "https://example.invalid/shared", "method": "GET"},
                    "is_shared": True,
                },
            )
            assert t_shared.status_code == 201, t_shared.text
            shared_tool_uid = t_shared.json()["data"]["tool_uid"]

            t_priv = client.post(
                "/api/v1/tools",
                headers=admin_headers,
                json={
                    "code": f"p2_priv_tol_{suffix}",
                    "name": "管理员私有工具",
                    "execution_type": "http_webhook",
                    "execution_config_json": {"url": "https://example.invalid/priv", "method": "GET"},
                    "is_shared": False,
                },
            )
            assert t_priv.status_code == 201, t_priv.text
            private_tool_uid = t_priv.json()["data"]["tool_uid"]

            sk_shared = client.post(
                "/api/v1/skills",
                headers=admin_headers,
                json={
                    "code": f"p2_shared_sk_{suffix}",
                    "name": "共享技能",
                    "instructions_markdown": "# 技能说明",
                    "is_shared": True,
                },
            )
            assert sk_shared.status_code == 201, sk_shared.text
            shared_skill_uid = sk_shared.json()["data"]["skill_uid"]

            kb_priv = client.post(
                "/api/v1/knowledge-bases",
                headers=admin_headers,
                json={
                    "code": f"p2_priv_kb_{suffix}",
                    "name": "管理员私有知识库",
                    "is_shared": False,
                },
            )
            assert kb_priv.status_code == 201, kb_priv.text
            private_kb_uid = kb_priv.json()["data"]["kb_uid"]

            # 3. 管理员创建 workspace 共享 Agent 并绑定上述资源
            ag_ws = client.post(
                "/api/v1/agents",
                headers=admin_headers,
                json={
                    "code": f"p2_ws_ag_{suffix}",
                    "name": "共享架构专家",
                    "visibility": "workspace",
                    "model_uid": "mdl_demo_multi_agent",
                    "model_params_override_json": {"temperature": 0.3},
                    "prompt_merge_strategy": "prepend_harness",
                    "system_prompt": "你是资深架构专家。",
                },
            )
            assert ag_ws.status_code == 201, ag_ws.text
            shared_agent_uid = ag_ws.json()["data"]["agent_uid"]

            assert (
                client.put(
                    f"/api/v1/agents/{shared_agent_uid}/tools",
                    headers=admin_headers,
                    json=[
                        {"tool_uid": shared_tool_uid, "is_enabled": True, "sort_order": 0},
                        {"tool_uid": private_tool_uid, "is_enabled": True, "sort_order": 1},
                    ],
                ).status_code
                == 200
            )
            assert (
                client.put(
                    f"/api/v1/agents/{shared_agent_uid}/skills",
                    headers=admin_headers,
                    json=[{"skill_uid": shared_skill_uid, "load_mode": "always_inject", "is_enabled": True, "sort_order": 0}],
                ).status_code
                == 200
            )
            assert (
                client.put(
                    f"/api/v1/agents/{shared_agent_uid}/knowledge-bases",
                    headers=admin_headers,
                    json=[{"kb_uid": private_kb_uid, "top_k": 5, "score_threshold": 0, "is_enabled": True, "sort_order": 0}],
                ).status_code
                == 200
            )

            # 普通成员查看共享 Agent：可读但 can_manage=False
            detail_as_member = client.get(f"/api/v1/agents/{shared_agent_uid}", headers=member_headers)
            assert detail_as_member.status_code == 200
            assert detail_as_member.json()["data"]["can_manage"] is False

            # 普通成员一键克隆共享 Agent：获得私有、可编辑副本，且只保留有权限绑定的资源
            clone_resp = client.post(f"/api/v1/agents/{shared_agent_uid}/clone", headers=member_headers)
            assert clone_resp.status_code == 201, clone_resp.text
            cloned = clone_resp.json()["data"]
            cloned_uid = cloned["agent_uid"]
            assert cloned["visibility"] == "private"
            assert cloned["is_default"] is False
            assert cloned["can_manage"] is True
            assert cloned["owner_id"] == member_id
            assert cloned["prompt_merge_strategy"] == "prepend_harness"
            assert cloned["model_params_override_json"].get("temperature") == 0.3
            assert cloned["system_prompt"] == "你是资深架构专家。"

            cloned_tool_uids = {b["tool_uid"] for b in cloned["bindings"]["tools"]}
            assert shared_tool_uid in cloned_tool_uids
            assert private_tool_uid not in cloned_tool_uids
            cloned_skills = cloned["bindings"]["skills"]
            assert len(cloned_skills) == 1
            assert cloned_skills[0]["skill_uid"] == shared_skill_uid
            assert cloned_skills[0]["load_mode"] == "always_inject"
            assert cloned["bindings"]["knowledge_bases"] == []

            # 4. 管理员创建私有 Agent：普通成员克隆必须被 403 拒绝
            ag_priv = client.post(
                "/api/v1/agents",
                headers=admin_headers,
                json={
                    "code": f"p2_priv_ag_{suffix}",
                    "name": "管理员私有 Agent",
                    "visibility": "private",
                    "model_uid": "mdl_demo_multi_agent",
                },
            )
            assert ag_priv.status_code == 201, ag_priv.text
            private_agent_uid = ag_priv.json()["data"]["agent_uid"]
            assert client.post(f"/api/v1/agents/{private_agent_uid}/clone", headers=member_headers).status_code == 403
        finally:
            if cloned_uid:
                client.delete(f"/api/v1/agents/{cloned_uid}", headers=member_headers)
            if shared_agent_uid:
                client.delete(f"/api/v1/agents/{shared_agent_uid}", headers=admin_headers)
            if private_agent_uid:
                client.delete(f"/api/v1/agents/{private_agent_uid}", headers=admin_headers)
            if shared_tool_uid:
                client.delete(f"/api/v1/tools/{shared_tool_uid}", headers=admin_headers)
            if private_tool_uid:
                client.delete(f"/api/v1/tools/{private_tool_uid}", headers=admin_headers)
            if shared_skill_uid:
                client.delete(f"/api/v1/skills/{shared_skill_uid}", headers=admin_headers)
            if private_kb_uid:
                client.delete(f"/api/v1/knowledge-bases/{private_kb_uid}", headers=admin_headers)
            if member_id is not None:
                async def _drop_user():
                    async with AsyncSessionLocal() as db:
                        await db.execute(delete(Admin).where(Admin.id == member_id))
                        await db.commit()

                asyncio.run(_drop_user())


def test_session_live_badges_and_artifacts_zip_archive():
    """验证会话列表返回 active_run_state / has_pending_interrupt，且会话产物 ZIP 归档支持文本+二进制、同名去重与跨用户隔离。"""
    suffix = shortuuid.uuid()[:6].lower()
    other_name = f"other_zip_{suffix}"
    other_pass = "OtherPass123!"
    other_id: int | None = None

    with TestClient(create_app()) as client:
        admin_headers = _login(client, "admin", "admin123")
        other_id = _create_member(other_name, other_pass)
        other_headers = _login(client, other_name, other_pass)

        sess_resp = client.post(
            "/api/v1/sessions",
            headers=admin_headers,
            json={"title": f"产物打包与角标测试_{suffix}"},
        )
        assert sess_resp.status_code == 201, sess_resp.text
        session_uid = sess_resp.json()["data"]["session_uid"]
        run_uid = f"run_p2_{suffix}"
        intr_uid = f"intr_p2_{suffix}"
        created_binary_path = None

        try:
            # 空产物会话打包返回 400
            empty_zip = client.get(f"/api/v1/sessions/{session_uid}/artifacts/archive", headers=admin_headers)
            assert empty_zip.status_code == 400

            # 写入活跃 Run + PENDING Interrupt，验证 list_sessions 角标字段
            async def _seed_live_state():
                async with AsyncSessionLocal() as db:
                    sess = (await db.execute(select(AgentSession).where(AgentSession.session_uid == session_uid))).scalars().first()
                    assert sess is not None
                    sess.active_run_uid = run_uid
                    db.add(
                        AgentRun(
                            run_uid=run_uid,
                            root_run_uid=run_uid,
                            session_uid=session_uid,
                            agent_uid=sess.default_agent_uid,
                            agent_name="测试助手",
                            run_kind="root",
                            state=RunState.WAITING_RESUME,
                        )
                    )
                    db.add(
                        RunInterrupt(
                            interrupt_uid=intr_uid,
                            session_uid=session_uid,
                            root_run_uid=run_uid,
                            run_uid=run_uid,
                            kind=InterruptKind.TOOL_APPROVAL,
                            state=InterruptState.PENDING,
                            title="需要审批",
                            prompt_text="请确认执行",
                        )
                    )
                    await db.commit()

            asyncio.run(_seed_live_state())
            list_items = client.get(f"/api/v1/sessions?q={suffix}", headers=admin_headers).json()["data"]["items"]
            matched = next(s for s in list_items if s["session_uid"] == session_uid)
            assert matched["active_run_uid"] == run_uid
            assert matched["active_run_state"] == RunState.WAITING_RESUME
            assert matched["has_pending_interrupt"] is True

            # 写入同名 Markdown 产物（2 份）+ 二进制 xlsx 产物（1 份）
            async def _seed_artifacts() -> str | None:
                a1 = await create_run_artifact(
                    session_uid=session_uid,
                    root_run_uid=run_uid,
                    run_uid=run_uid,
                    name="report.md",
                    content_text="# 第一份报告\n",
                    kind=ArtifactKind.MARKDOWN,
                    mime_type="text/markdown",
                )
                assert a1["root_run_uid"] == run_uid
                await create_run_artifact(
                    session_uid=session_uid,
                    root_run_uid=run_uid,
                    run_uid=run_uid,
                    name="report.md",
                    content_text="# 第二份同名报告\n",
                    kind=ArtifactKind.MARKDOWN,
                    mime_type="text/markdown",
                )
                a3 = await create_binary_run_artifact(
                    session_uid=session_uid,
                    root_run_uid=run_uid,
                    run_uid=run_uid,
                    name="metrics.xlsx",
                    raw_bytes=b"PK\x03\x04fake-xlsx-payload",
                    kind=ArtifactKind.FILE,
                    mime_type=XLSX_MIME_TYPE,
                )
                assert a3["root_run_uid"] == run_uid
                from app.models.runs.run_artifact import RunArtifact

                async with AsyncSessionLocal() as db:
                    row = (
                        await db.execute(select(RunArtifact).where(RunArtifact.artifact_uid == a3["artifact_uid"]))
                    ).scalars().first()
                    if row and row.storage_uri:
                        fp = resolve_artifact_file_path(row.storage_uri)
                        return str(fp) if fp else None
                return None

            created_binary_path = asyncio.run(_seed_artifacts())

            # 会话详情中的产物列表携带 root_run_uid
            detail = client.get(f"/api/v1/sessions/{session_uid}", headers=admin_headers).json()["data"]
            assert len(detail["artifacts"]) == 3
            assert all(a["root_run_uid"] == run_uid for a in detail["artifacts"])

            # 其他用户无权打包下载该会话产物（返回 404）
            assert client.get(f"/api/v1/sessions/{session_uid}/artifacts/archive", headers=other_headers).status_code == 404

            # 本人打包下载 ZIP，校验文件名去重及内容完整
            zip_resp = client.get(f"/api/v1/sessions/{session_uid}/artifacts/archive", headers=admin_headers)
            assert zip_resp.status_code == 200, zip_resp.text
            assert "application/zip" in zip_resp.headers.get("content-type", "")
            with zipfile.ZipFile(BytesIO(zip_resp.content), "r") as zf:
                names = set(zf.namelist())
                assert names == {"report.md", "report (2).md", "metrics.xlsx"}
                assert zf.read("report.md").decode("utf-8") == "# 第一份报告\n"
                assert zf.read("report (2).md").decode("utf-8") == "# 第二份同名报告\n"
                assert zf.read("metrics.xlsx") == b"PK\x03\x04fake-xlsx-payload"
        finally:
            client.delete(f"/api/v1/sessions/{session_uid}", headers=admin_headers)
            if created_binary_path and os.path.exists(created_binary_path):
                os.remove(created_binary_path)
            async def _cleanup():
                async with AsyncSessionLocal() as db:
                    await db.execute(delete(RunInterrupt).where(RunInterrupt.interrupt_uid == intr_uid))
                    await db.execute(delete(AgentRun).where(AgentRun.run_uid == run_uid))
                    if other_id is not None:
                        await db.execute(delete(Admin).where(Admin.id == other_id))
                    await db.commit()

            asyncio.run(_cleanup())


def test_delete_provider_guardrails():
    """验证删除模型供应商护栏：禁止删除内置 local_demo，且下属仍有活跃模型时返回 400，移除模型后可正常删除。"""
    suffix = shortuuid.uuid()[:6].lower()
    with TestClient(create_app()) as client:
        headers = _login(client, "admin", "admin123")
        provider_uid = None
        model_uid = None
        try:
            # 1. 内置 local_demo 禁止删除
            demo_del = client.delete("/api/v1/llm/providers/prv_local_demo", headers=headers)
            assert demo_del.status_code == 400

            # 2. 新建供应商 + 模型 -> 存在活跃模型时禁止删除供应商
            p_resp = client.post(
                "/api/v1/llm/providers",
                headers=headers,
                json={"code": f"guard_prv_{suffix}", "name": "护栏测试供应商", "provider_type": "openai_compatible"},
            )
            assert p_resp.status_code == 201, p_resp.text
            provider_uid = p_resp.json()["data"]["provider_uid"]

            m_resp = client.post(
                "/api/v1/llm/models",
                headers=headers,
                json={"provider_uid": provider_uid, "model_code": f"guard-mdl-{suffix}", "display_name": "护栏测试模型"},
            )
            assert m_resp.status_code == 201, m_resp.text
            model_uid = m_resp.json()["data"]["model_uid"]

            blocked = client.delete(f"/api/v1/llm/providers/{provider_uid}", headers=headers)
            assert blocked.status_code == 400
            assert "模型配置" in blocked.json().get("message", "")

            # 3. 删除下属模型后，供应商可正常删除
            assert client.delete(f"/api/v1/llm/models/{model_uid}", headers=headers).status_code == 200
            model_uid = None
            ok_del = client.delete(f"/api/v1/llm/providers/{provider_uid}", headers=headers)
            assert ok_del.status_code == 200
            provider_uid = None
        finally:
            if model_uid:
                client.delete(f"/api/v1/llm/models/{model_uid}", headers=headers)
            if provider_uid:
                client.delete(f"/api/v1/llm/providers/{provider_uid}", headers=headers)
