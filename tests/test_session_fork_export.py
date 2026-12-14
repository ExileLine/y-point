# @Time    : 2026-12-14 21:25:00
# @Author  : yangyuexiong
# @File    : test_session_fork_export.py

"""对话编辑重发 / Fork 分叉与整段对话导出 Markdown 端到端测试：覆盖节点分叉、编辑重发截断、附件继承、压缩锚点、导出开关与 RBAC 隔离。"""

import asyncio
import os

from fastapi.testclient import TestClient
import shortuuid
from sqlalchemy import select

from app.core.enums import ArtifactKind, MessageRole, MessageState, MessageVisibility, ToolInvocationState, ToolSourceType
from app.db.session import AsyncSessionLocal
from app.main import create_app
from app.models.runs.run_artifact import RunArtifact
from app.models.runs.run_tool_invocation import RunToolInvocation
from app.models.sessions.agent_session import AgentSession
from app.models.sessions.attachment import Attachment
from app.models.sessions.session_message import SessionMessage
from app.services.attachments.attachment_service import load_session_file_attachments

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")


def _login_headers(client: TestClient, username: str = "admin", password: str = "admin123") -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    token = resp.json()["data"]["token"]
    return {"Authorization": f"Bearer {token}"}


def test_session_fork_include_and_exclude_target_with_attachments_and_compaction():
    """验证节点分叉、编辑重发截断、已撤回补充消息过滤、文档附件跨分支继承以及上下文压缩锚点边界。"""
    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        me = client.get("/api/v1/auth/me", headers=headers).json()["data"]
        admin_id = int(me["id"])

        sess_uid = client.post(
            "/api/v1/sessions",
            headers=headers,
            json={"title": "多轮方案讨论"},
        ).json()["data"]["session_uid"]

        doc_att_uid = f"att_fork_{shortuuid.uuid()[:10]}"
        msg2_att_uid = f"att_edit_{shortuuid.uuid()[:10]}"
        m1_uid = f"msg_{shortuuid.uuid()[:14]}"
        m2_uid = f"msg_{shortuuid.uuid()[:14]}"
        m3_cancelled_uid = f"msg_{shortuuid.uuid()[:14]}"
        m4_uid = f"msg_{shortuuid.uuid()[:14]}"
        m5_uid = f"msg_{shortuuid.uuid()[:14]}"

        async def _seed_history():
            async with AsyncSessionLocal() as db:
                db.add(
                    Attachment(
                        attachment_uid=doc_att_uid,
                        owner_id=admin_id,
                        session_uid=sess_uid,
                        message_uid=m1_uid,
                        kind="file",
                        filename="arch_spec.md",
                        mime_type="text/markdown",
                        size_bytes=512,
                        sha256="abc123",
                        storage_rel_path="uploads/fake_arch_spec.md",
                        extracted_text="# Arch Spec\nFastAPI + PostgreSQL",
                        extracted_chars=32,
                        parse_status="parsed",
                    )
                )
                db.add(
                    Attachment(
                        attachment_uid=msg2_att_uid,
                        owner_id=admin_id,
                        session_uid=sess_uid,
                        message_uid=m4_uid,
                        kind="image",
                        filename="diagram.png",
                        mime_type="image/png",
                        size_bytes=2048,
                        sha256="def456",
                        storage_rel_path="uploads/fake_diagram.png",
                        extracted_text=None,
                        extracted_chars=0,
                        parse_status="image_ready",
                    )
                )
                db.add_all(
                    [
                        SessionMessage(
                            message_uid=m1_uid,
                            session_uid=sess_uid,
                            seq=1,
                            role=MessageRole.USER,
                            state=MessageState.COMPLETED,
                            visibility=MessageVisibility.PUBLIC,
                            content_text="第 1 轮：请分析附件架构文档",
                            parts_json=[
                                {"type": "text", "content": "第 1 轮：请分析附件架构文档"},
                                {
                                    "type": "attachment",
                                    "attachment_uid": doc_att_uid,
                                    "kind": "file",
                                    "filename": "arch_spec.md",
                                    "content_url": f"/api/v1/attachments/{doc_att_uid}/content",
                                },
                            ],
                        ),
                        SessionMessage(
                            message_uid=m2_uid,
                            session_uid=sess_uid,
                            seq=2,
                            role=MessageRole.ASSISTANT,
                            state=MessageState.COMPLETED,
                            visibility=MessageVisibility.PUBLIC,
                            content_text="第 1 轮回复：整体架构清晰，建议补强缓存层。",
                            reasoning_text="先通读附件章节再提炼核心瓶颈。",
                        ),
                        SessionMessage(
                            message_uid=m3_cancelled_uid,
                            session_uid=sess_uid,
                            seq=3,
                            role=MessageRole.USER,
                            state=MessageState.COMPLETED,
                            visibility=MessageVisibility.PUBLIC,
                            content_text="已撤回的误补充",
                            parts_json=[{"type": "context_supplement", "mode": "steer", "status": "cancelled"}],
                        ),
                        SessionMessage(
                            message_uid=m4_uid,
                            session_uid=sess_uid,
                            seq=4,
                            role=MessageRole.USER,
                            state=MessageState.COMPLETED,
                            visibility=MessageVisibility.PUBLIC,
                            content_text="第 2 轮：结合架构图优化部署",
                            parts_json=[
                                {"type": "text", "content": "第 2 轮：结合架构图优化部署"},
                                {
                                    "type": "attachment",
                                    "attachment_uid": msg2_att_uid,
                                    "kind": "image",
                                    "filename": "diagram.png",
                                    "content_url": f"/api/v1/attachments/{msg2_att_uid}/content",
                                },
                            ],
                        ),
                        SessionMessage(
                            message_uid=m5_uid,
                            session_uid=sess_uid,
                            seq=5,
                            role=MessageRole.ASSISTANT,
                            state=MessageState.COMPLETED,
                            visibility=MessageVisibility.PUBLIC,
                            content_text="第 2 轮回复：推荐 Docker Compose 双节点部署。",
                        ),
                    ]
                )
                sess_row = (await db.execute(select(AgentSession).where(AgentSession.session_uid == sess_uid))).scalars().first()
                assert sess_row is not None
                sess_row.last_message_seq = 5
                sess_row.context_summary = "前序压缩摘要：已确认采用 FastAPI + PostgreSQL 路线。"
                sess_row.metadata_json = {
                    "compaction": {
                        "compacted_up_to_seq": 2,
                        "compacted_message_count": 2,
                        "compacted_turn_count": 1,
                        "summary_tokens": 20,
                        "original_tokens": 120,
                        "saved_tokens": 100,
                        "mode": "extractive",
                        "compacted_at": "2026-12-14 21:00:00",
                    }
                }
                await db.commit()

        asyncio.run(_seed_history())

        # 1. 在第 2 轮用户消息（m4）处以 include_target=False 分叉（模拟编辑重发）
        fork_edit = client.post(
            f"/api/v1/sessions/{sess_uid}/fork",
            headers=headers,
            json={"up_to_message_uid": m4_uid, "include_target": False},
        )
        assert fork_edit.status_code == 201, fork_edit.text
        edit_data = fork_edit.json()["data"]
        assert edit_data["title"] == "多轮方案讨论 · 分支"
        assert edit_data["copied_message_count"] == 2  # m1 + m2，跳过了 cancelled 的 m3 且截断了 m4/m5
        assert edit_data["target_attachment_uids"] == [msg2_att_uid]
        assert edit_data["metadata_json"]["forked_from"]["session_uid"] == sess_uid
        assert edit_data["metadata_json"]["forked_from"]["include_target"] is False

        edit_detail = client.get(f"/api/v1/sessions/{edit_data['session_uid']}", headers=headers).json()["data"]
        assert len(edit_detail["messages"]) == 2
        assert [m["seq"] for m in edit_detail["messages"]] == [1, 2]
        assert edit_detail["context_summary"] is not None
        assert edit_detail["compaction"]["compacted_up_to_seq"] == 2

        # 验证跨分支文档附件继承（不复制磁盘文件即可继续被 load_session_file_attachments 读取）
        async def _check_inherited_file():
            async with AsyncSessionLocal() as db:
                atts = await load_session_file_attachments(db, edit_data["session_uid"])
                assert [a.attachment_uid for a in atts] == [doc_att_uid]

        asyncio.run(_check_inherited_file())

        # 2. 在第 1 轮用户消息（m1，早于压缩锚点 seq=2）处分叉（include_target=True）：不携带超前压缩摘要
        fork_early = client.post(
            f"/api/v1/sessions/{sess_uid}/fork",
            headers=headers,
            json={"up_to_message_uid": m1_uid, "include_target": True},
        )
        assert fork_early.status_code == 201, fork_early.text
        early_data = fork_early.json()["data"]
        assert early_data["copied_message_count"] == 1
        early_detail = client.get(f"/api/v1/sessions/{early_data['session_uid']}", headers=headers).json()["data"]
        assert early_detail["context_summary"] is None
        assert early_detail["compaction"] is None

        # 3. 源会话保持 100% 完整未受损
        orig_detail = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
        assert len(orig_detail["messages"]) == 5


def test_session_export_markdown_options_and_rbac_isolation():
    """验证整段对话导出 Markdown 覆盖思考过程开关、工具调用摘要开关、产物表以及跨用户 RBAC 隔离。"""
    suffix = shortuuid.uuid()[:6].lower()
    other_username = f"exp_u_{suffix}"

    with TestClient(create_app()) as client:
        admin_headers = _login_headers(client)
        create_u = client.post(
            "/api/v1/users",
            headers=admin_headers,
            json={"username": other_username, "password": "UserPass123!", "nickname": "导出隔离用户"},
        )
        assert create_u.status_code == 201, create_u.text
        other_headers = _login_headers(client, other_username, "UserPass123!")

        sess_uid = client.post(
            "/api/v1/sessions",
            headers=admin_headers,
            json={"title": "季度架构评审报告"},
        ).json()["data"]["session_uid"]
        fake_run_uid = f"run_exp_{suffix}"

        async def _seed_export_data():
            async with AsyncSessionLocal() as db:
                db.add_all(
                    [
                        SessionMessage(
                            message_uid=f"msg_{shortuuid.uuid()[:14]}",
                            session_uid=sess_uid,
                            root_run_uid=fake_run_uid,
                            run_uid=fake_run_uid,
                            seq=1,
                            role=MessageRole.USER,
                            state=MessageState.COMPLETED,
                            visibility=MessageVisibility.PUBLIC,
                            content_text="请梳理本季度服务稳定性改进计划。",
                        ),
                        SessionMessage(
                            message_uid=f"msg_{shortuuid.uuid()[:14]}",
                            session_uid=sess_uid,
                            root_run_uid=fake_run_uid,
                            run_uid=fake_run_uid,
                            seq=2,
                            role=MessageRole.ASSISTANT,
                            state=MessageState.COMPLETED,
                            visibility=MessageVisibility.PUBLIC,
                            content_text="核心结论：优先落地主备模型降级与全链路压测 [1]。",
                            reasoning_text="内部推理步骤：按故障影响面排序 P0 与 P1 项。",
                            parts_json=[
                                {
                                    "type": "kb_citations",
                                    "items": [
                                        {
                                            "citation_index": 1,
                                            "doc_title": "稳定性治理规范",
                                            "section_title": "SLA 分级标准",
                                        }
                                    ],
                                }
                            ],
                            token_usage_json={
                                "model_display_name": "Qwen3.5",
                                "duration_ms": 1240,
                                "total_tokens": 860,
                            },
                        ),
                    ]
                )
                db.add(
                    RunToolInvocation(
                        invocation_uid=f"inv_{shortuuid.uuid()[:12]}",
                        tool_call_id=f"tc_{shortuuid.uuid()[:10]}",
                        session_uid=sess_uid,
                        root_run_uid=fake_run_uid,
                        run_uid=fake_run_uid,
                        tool_name="search_knowledge_base",
                        tool_source=ToolSourceType.KNOWLEDGE_BASE,
                        state=ToolInvocationState.COMPLETED,
                        result_preview="命中稳定性治理规范 2 段",
                        duration_ms=85,
                    )
                )
                db.add(
                    RunArtifact(
                        artifact_uid=f"art_{shortuuid.uuid()[:12]}",
                        session_uid=sess_uid,
                        root_run_uid=fake_run_uid,
                        run_uid=fake_run_uid,
                        name="stability_plan.md",
                        kind=ArtifactKind.MARKDOWN,
                        mime_type="text/markdown",
                        size_bytes=2048,
                        content_text="# Stability Plan",
                    )
                )
                await db.commit()

        asyncio.run(_seed_export_data())

        # 1. 包含思考 + 工具摘要
        r_full = client.get(
            f"/api/v1/sessions/{sess_uid}/export?include_reasoning=true&include_tools=true",
            headers=admin_headers,
        )
        assert r_full.status_code == 200, r_full.text
        assert "text/markdown" in r_full.headers["content-type"]
        assert "attachment; filename*=UTF-8''" in r_full.headers["content-disposition"]
        md_full = r_full.text
        assert "# 季度架构评审报告" in md_full
        assert "内部推理步骤" in md_full
        assert "search_knowledge_base" in md_full
        assert "《稳定性治理规范》 · SLA 分级标准" in md_full
        assert "`stability_plan.md`" in md_full

        # 2. 关闭思考与工具摘要
        r_clean = client.get(
            f"/api/v1/sessions/{sess_uid}/export?include_reasoning=false&include_tools=false",
            headers=admin_headers,
        )
        assert r_clean.status_code == 200
        md_clean = r_clean.text
        assert "核心结论：优先落地主备模型降级与全链路压测" in md_clean
        assert "内部推理步骤" not in md_clean
        assert "search_knowledge_base" not in md_clean

        # 3. 非会话所有者不可分叉或导出（404 隔离）
        assert client.post(f"/api/v1/sessions/{sess_uid}/fork", headers=other_headers, json={}).status_code == 404
        assert client.get(f"/api/v1/sessions/{sess_uid}/export", headers=other_headers).status_code == 404
