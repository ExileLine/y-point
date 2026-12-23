# @Time    : 2026-12-23 10:35:00
# @Author  : yangyuexiong
# @File    : test_phase5_3_workshop.py

"""阶段 5.3（长程作业与超长文档工坊 Book / Batch Pipeline）全量端到端测试。

覆盖范围：
1. AI 大纲与全局术语表规划 -> O(1) 滚动记忆逐节撰写（验证后续小节 Prompt 自动携带术语表与上节 rolling_summary）->
   自动合稿导出 Markdown 与真实 Word (.docx) 产物并解析核验 -> 自动推送至 5.1 批阅收件箱交付流。
2. 故障断点持久化与精准续跑：模拟第 2 节异常停在断点并推送收件箱告警，修复后点击续跑绝不重跑已完成第 1 节并最终合稿成功。
3. 多用户 RBAC 隔离、对话内置工具（create_workshop_project / list_workshop_projects）与启动中断恢复（recover_interrupted_workshop_projects）。
"""

import asyncio
from io import BytesIO
import json
import os
import time

from docx import Document
from fastapi.testclient import TestClient
import shortuuid
from sqlalchemy import select

from app.db.session import AsyncSessionLocal
from app.main import create_app
from app.models.workshop.workshop_project import WorkshopProject
from app.models.workshop.workshop_section import WorkshopSection
from app.runtime.harness.artifact_toolset import resolve_artifact_file_path
from app.runtime.harness.workshop_toolset import (
    execute_create_workshop_project_tool,
    execute_list_workshop_projects_tool,
)
from app.services.workshop import workshop_service

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")


def _login(client: TestClient, username: str = "admin", password: str = "admin123") -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['data']['token']}"}


def _create_dummy_model(client: TestClient, headers: dict[str, str], suffix: str) -> tuple[str, str]:
    p_resp = client.post(
        "/api/v1/llm/providers",
        headers=headers,
        json={
            "code": f"wkp_prov_{suffix}",
            "name": f"工坊测试供应商 {suffix}",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19998/v1",
            "api_key": "sk-test-wkp",
            "is_enabled": True,
        },
    )
    assert p_resp.status_code in (200, 201), p_resp.text
    prov_uid = p_resp.json()["data"]["provider_uid"]

    m_resp = client.post(
        "/api/v1/llm/models",
        headers=headers,
        json={
            "provider_uid": prov_uid,
            "model_code": f"wkp-gpt-{suffix}",
            "display_name": f"Workshop Test {suffix}",
            "capabilities_json": ["chat", "tool_calling"],
            "supports_tools": True,
            "is_enabled": True,
        },
    )
    assert m_resp.status_code in (200, 201), m_resp.text
    return prov_uid, m_resp.json()["data"]["model_uid"]


def _wait_project_terminal(
    client: TestClient,
    headers: dict[str, str],
    project_uid: str,
    *,
    target_states: set[str],
    timeout_sec: float = 8.0,
) -> dict:
    deadline = time.monotonic() + timeout_sec
    last_data: dict = {}
    while time.monotonic() < deadline:
        resp = client.get(f"/api/v1/workshop/projects/{project_uid}", headers=headers)
        assert resp.status_code == 200, resp.text
        last_data = resp.json()["data"]
        if last_data["state"] in target_states:
            return last_data
        time.sleep(0.08)
    raise AssertionError(f"project {project_uid} did not reach {target_states} in {timeout_sec}s; last={last_data}")


def _cleanup_project_artifacts(detail: dict) -> None:
    docx_uid = detail.get("docx_artifact_uid")
    if docx_uid:
        fp = resolve_artifact_file_path(f"{docx_uid}.docx")
        if fp is not None and fp.exists():
            fp.unlink(missing_ok=True)


def test_workshop_outline_rolling_pipeline_docx_export_and_inbox_delivery(monkeypatch):
    """5.3: 验证 AI 大纲规划、滚动记忆逐节撰写、.md/.docx 合稿预览下载及收件箱自动交付闭环。"""
    suffix = shortuuid.uuid()[:6].lower()
    captured_prompts: list[tuple[str, str]] = []
    created_providers: list[str] = []
    created_models: list[str] = []
    project_uid: str | None = None
    final_detail: dict = {}

    async def fake_run_prompt(
        *,
        provider_cfg: dict,
        model_code: str,
        system_prompt: str,
        user_prompt: str,
        timeout_seconds: int = 240,
    ) -> str:
        _ = (provider_cfg, model_code, timeout_seconds)
        captured_prompts.append((system_prompt, user_prompt))
        if "完整章节目录与核心术语表" in user_prompt:
            return json.dumps(
                {
                    "glossary": {
                        "湖仓一体": "统一对象存储与开放表格式（Iceberg/Paimon）的批流统一数据底座",
                        "CDC 管道": "基于数据库变更日志的低延迟实时数据捕获与同步链路",
                    },
                    "chapters": [
                        {
                            "chapter_title": "第1章 数据战略与总体架构",
                            "sections": [
                                {
                                    "title": "1.1 平台定位与架构边界",
                                    "target_words": 2000,
                                    "outline_points": ["明确平台核心职责", "划分业务域与数据域边界"],
                                },
                                {
                                    "title": "1.2 湖仓一体存储分层设计",
                                    "target_words": 2000,
                                    "outline_points": ["ODS/DWD/DWS 分层模型", "表格式治理策略"],
                                },
                            ],
                        },
                        {
                            "chapter_title": "第2章 实时计算与质量观测",
                            "sections": [
                                {
                                    "title": "2.1 CDC 实时同步与质量校验",
                                    "target_words": 2000,
                                    "outline_points": ["端到端 Exactly-Once 保障", "数据质量门禁清单"],
                                }
                            ],
                        },
                    ],
                },
                ensure_ascii=False,
            )

        if "本节标题：1.1 平台定位与架构边界" in user_prompt:
            return (
                "### 平台核心职责与边界划分\n\n"
                "现代企业数据平台必须以**湖仓一体**为基础，建立清晰的业务域与数据域边界（锚点标记：BOUNDARY_ANCHOR_101）。\n\n"
                "| 维度 | 平台侧职责 | 业务侧职责 |\n"
                "| --- | --- | --- |\n"
                "| 存储引擎 | 统一表格式与冷热分层 | 数据生命周期声明 |\n\n"
                "```yaml\nstorage:\n  format: iceberg\n```\n"
            )
        if "本节标题：1.2 湖仓一体存储分层设计" in user_prompt:
            return (
                "### 分层建模与表格式实践\n\n"
                "承接上一节界定的平台职责边界，存储层通过 **ODS/DWD/DWS** 分层消除数据孤岛（锚点标记：LAKEHOUSE_ANCHOR_202）。\n\n"
                "- 统一采用开放表格式支持 ACID 事务与时间旅行回溯。\n"
                "- 通过小文件自动合并控制查询尾延迟。\n"
            )
        return (
            "### CDC 实时链路与质量门禁\n\n"
            "在分层湖仓之上，通过 **CDC 管道** 将核心交易变更秒级同步至分析引擎，并配置自动化数据质量巡检规则。\n\n"
            "1. 检查主键唯一性与空值率阈值。\n"
            "2. 对 Schema 变更执行向前兼容审核。\n"
        )

    monkeypatch.setattr(workshop_service, "_run_pydantic_prompt", fake_run_prompt)

    with TestClient(create_app()) as client:
        headers = _login(client)
        try:
            prov_uid, model_uid = _create_dummy_model(client, headers, suffix)
            created_providers.append(prov_uid)
            created_models.append(model_uid)

            # 1) 创建工程
            create_resp = client.post(
                "/api/v1/workshop/projects",
                headers=headers,
                json={
                    "title": f"云原生数据平台工程实践_{suffix}",
                    "doc_type": "book",
                    "target_total_words": 6000,
                    "topic_prompt": "系统讲解现代企业数据平台从湖仓一体到实时智能的工程化落地。",
                    "style_guide": "中文正式出版风格，术语统一，不写空话。",
                    "model_uid": model_uid,
                },
            )
            assert create_resp.status_code == 200, create_resp.text
            project_uid = create_resp.json()["data"]["project_uid"]

            # 2) 同步触发 AI 规划大纲与术语表
            out_resp = client.post(
                f"/api/v1/workshop/projects/{project_uid}/generate-outline",
                headers=headers,
                json={"auto_start": False, "run_in_background": False},
            )
            assert out_resp.status_code == 200, out_resp.text
            out_data = out_resp.json()["data"]
            assert out_data["state"] == "outline_ready"
            assert out_data["total_sections"] == 3
            assert "湖仓一体" in out_data["glossary"]

            # 3) 启动后台逐节撰写流水线并等待完结
            start_resp = client.post(f"/api/v1/workshop/projects/{project_uid}/start", headers=headers)
            assert start_resp.status_code == 200, start_resp.text

            final_detail = _wait_project_terminal(
                client,
                headers,
                project_uid,
                target_states={"completed", "failed"},
            )
            assert final_detail["state"] == "completed", final_detail
            assert final_detail["completed_sections"] == 3
            assert final_detail["actual_word_count"] > 50
            assert final_detail["markdown_artifact_uid"]
            assert final_detail["docx_artifact_uid"]

            # 4) 验证滚动记忆上下文注入：第 2、3 节 Prompt 必须携带全局术语表与前序滚动摘要/衔接锚点
            assert len(captured_prompts) == 4  # 1 outline + 3 sections
            sec2_prompt = captured_prompts[2][1]
            assert "湖仓一体" in sec2_prompt
            assert "BOUNDARY_ANCHOR_101" in sec2_prompt
            sec3_prompt = captured_prompts[3][1]
            assert "LAKEHOUSE_ANCHOR_202" in sec3_prompt
            assert "1.1 平台定位与架构边界" in sec3_prompt

            # 5) 验证 .md 与 .docx 下载及真实 Word 结构解析、在线预览
            md_uid = final_detail["markdown_artifact_uid"]
            docx_uid = final_detail["docx_artifact_uid"]
            dl_md = client.get(f"/api/v1/artifacts/{md_uid}/download", headers=headers)
            assert dl_md.status_code == 200, dl_md.text
            md_text = dl_md.content.decode("utf-8")
            assert f"# 云原生数据平台工程实践_{suffix}" in md_text
            assert "## 核心术语与规范对照表" in md_text
            assert "BOUNDARY_ANCHOR_101" in md_text

            dl_docx = client.get(f"/api/v1/artifacts/{docx_uid}/download", headers=headers)
            assert dl_docx.status_code == 200, dl_docx.text
            word_doc = Document(BytesIO(dl_docx.content))
            all_para_text = "\n".join(p.text for p in word_doc.paragraphs)
            assert f"云原生数据平台工程实践_{suffix}" in all_para_text
            assert "BOUNDARY_ANCHOR_101" in all_para_text
            assert len(word_doc.tables) >= 2  # 目录总览表 + 术语表 + 正文表格

            prev_docx = client.get(f"/api/v1/artifacts/{docx_uid}/preview", headers=headers)
            assert prev_docx.status_code == 200, prev_docx.text

            # 6) 验证 5.1 批阅收件箱自动收到该长文工坊交付卡片（含双产物与跳转 UID）
            inbox_resp = client.get("/api/v1/inbox/items?tab=automation_delivery", headers=headers)
            assert inbox_resp.status_code == 200, inbox_resp.text
            delivery_items = inbox_resp.json()["data"]["items"]
            matched = next((it for it in delivery_items if it.get("workshop_project_uid") == project_uid), None)
            assert matched is not None, delivery_items
            assert matched["trigger_type"] == "workshop"
            assert len(matched["artifacts"]) == 2
        finally:
            if final_detail:
                _cleanup_project_artifacts(final_detail)
            if project_uid:
                client.delete(f"/api/v1/workshop/projects/{project_uid}", headers=headers)
                if final_detail.get("session_uid"):
                    client.delete(f"/api/v1/sessions/{final_detail['session_uid']}", headers=headers)
            for uid in created_models:
                client.delete(f"/api/v1/llm/models/{uid}", headers=headers)
            for uid in created_providers:
                client.delete(f"/api/v1/llm/providers/{uid}", headers=headers)


def test_workshop_failure_checkpoint_resume_and_inbox_alert(monkeypatch):
    """5.3: 验证单节失败停在断点并推送收件箱告警，修复后断点续跑绝不重跑已完成小节。"""
    suffix = shortuuid.uuid()[:6].lower()
    created_providers: list[str] = []
    created_models: list[str] = []
    project_uid: str | None = None
    final_detail: dict = {}
    call_counts = {"sec1": 0, "sec2": 0, "sec3": 0}
    should_fail = {"sec2": True}

    async def fast_sleep(_sec: float) -> None:
        return None

    async def fake_run_prompt(
        *,
        provider_cfg: dict,
        model_code: str,
        system_prompt: str,
        user_prompt: str,
        timeout_seconds: int = 240,
    ) -> str:
        _ = (provider_cfg, model_code, system_prompt, timeout_seconds)
        if "本节标题：1.1 第一节基石" in user_prompt:
            call_counts["sec1"] += 1
            return "第一节已完成落盘内容：CHECKPOINT_ONE_OK。"
        if "本节标题：1.2 第二节攻坚" in user_prompt:
            call_counts["sec2"] += 1
            if should_fail["sec2"]:
                raise RuntimeError("upstream 503 temporary outage")
            return "第二节在断点续跑后成功生成：CHECKPOINT_TWO_RECOVERED。"
        call_counts["sec3"] += 1
        return "第三节最终收官总结：CHECKPOINT_THREE_DONE。"

    monkeypatch.setattr(workshop_service.asyncio, "sleep", fast_sleep)
    monkeypatch.setattr(workshop_service, "_run_pydantic_prompt", fake_run_prompt)

    with TestClient(create_app()) as client:
        headers = _login(client)
        try:
            prov_uid, model_uid = _create_dummy_model(client, headers, suffix)
            created_providers.append(prov_uid)
            created_models.append(model_uid)

            # 创建带 3 节大纲的工程
            c_resp = client.post(
                "/api/v1/workshop/projects",
                headers=headers,
                json={
                    "title": f"断点续跑专项验证_{suffix}",
                    "doc_type": "handbook",
                    "target_total_words": 9000,
                    "topic_prompt": "验证长程多节流水线在单节故障后的断点保存与无重复续跑能力。",
                    "model_uid": model_uid,
                    "sections": [
                        {"chapter_index": 1, "chapter_title": "第1章 核心流程", "title": "1.1 第一节基石", "target_words": 3000, "outline_points": ["要点A"]},
                        {"chapter_index": 1, "chapter_title": "第1章 核心流程", "title": "1.2 第二节攻坚", "target_words": 3000, "outline_points": ["要点B"]},
                        {"chapter_index": 1, "chapter_title": "第1章 核心流程", "title": "1.3 第三节收官", "target_words": 3000, "outline_points": ["要点C"]},
                    ],
                },
            )
            assert c_resp.status_code == 200, c_resp.text
            project_uid = c_resp.json()["data"]["project_uid"]

            # 首次启动：第 1 节成功，第 2 节重试耗尽停在 failed 断点
            client.post(f"/api/v1/workshop/projects/{project_uid}/start", headers=headers)
            failed_detail = _wait_project_terminal(client, headers, project_uid, target_states={"failed", "completed"})
            assert failed_detail["state"] == "failed", failed_detail
            assert failed_detail["completed_sections"] == 1
            assert failed_detail["failed_sections"] == 1
            assert failed_detail["sections"][0]["state"] == "completed"
            assert failed_detail["sections"][1]["state"] == "failed"
            assert "503" in (failed_detail["sections"][1]["error_message"] or "")
            assert call_counts["sec1"] == 1

            # 验证收件箱 run_alert 收到异常告警
            alert_resp = client.get("/api/v1/inbox/items?tab=run_alert", headers=headers)
            assert alert_resp.status_code == 200, alert_resp.text
            alert_items = alert_resp.json()["data"]["items"]
            assert any(it.get("workshop_project_uid") == project_uid for it in alert_items), alert_items

            # 恢复上游故障并触发断点续跑
            should_fail["sec2"] = False
            resume_resp = client.post(f"/api/v1/workshop/projects/{project_uid}/start", headers=headers)
            assert resume_resp.status_code == 200, resume_resp.text

            final_detail = _wait_project_terminal(client, headers, project_uid, target_states={"completed", "failed"})
            assert final_detail["state"] == "completed", final_detail
            assert final_detail["completed_sections"] == 3
            # 关键断言：第 1 节绝不重复调用 LLM！
            assert call_counts["sec1"] == 1
            assert call_counts["sec3"] == 1
            assert final_detail["markdown_artifact_uid"]
            assert final_detail["docx_artifact_uid"]
        finally:
            if final_detail:
                _cleanup_project_artifacts(final_detail)
            if project_uid:
                client.delete(f"/api/v1/workshop/projects/{project_uid}", headers=headers)
                if final_detail.get("session_uid"):
                    client.delete(f"/api/v1/sessions/{final_detail['session_uid']}", headers=headers)
            for uid in created_models:
                client.delete(f"/api/v1/llm/models/{uid}", headers=headers)
            for uid in created_providers:
                client.delete(f"/api/v1/llm/providers/{uid}", headers=headers)


def test_workshop_rbac_isolation_chat_tools_and_startup_recovery():
    """5.3: 验证多用户 RBAC 隔离、对话内置长文工坊工具（local_demo 离线闭环）及启动异常恢复。"""
    suffix = shortuuid.uuid()[:6].lower()
    created_projects: list[str] = []
    created_sessions: list[str] = []

    with TestClient(create_app()) as client:
        admin_headers = _login(client)
        # 创建普通用户 B
        uname_b = f"wkp_user_{suffix}"
        u_resp = client.post(
            "/api/v1/users",
            headers=admin_headers,
            json={"username": uname_b, "password": "UserPass123!", "nickname": "工坊隔离测试员", "is_admin": False},
        )
        assert u_resp.status_code in (200, 201), u_resp.text
        user_b_headers = _login(client, uname_b, "UserPass123!")

        try:
            # 1) 管理员创建一个基础工程，验证普通用户 B 越权访问被 403 拦截
            p_resp = client.post(
                "/api/v1/workshop/projects",
                headers=admin_headers,
                json={
                    "title": f"管理员私有书稿_{suffix}",
                    "doc_type": "whitepaper",
                    "target_total_words": 6000,
                    "topic_prompt": "企业架构治理内部白皮书",
                    "sections": [
                        {"chapter_index": 1, "chapter_title": "第1章", "title": "1.1 引言", "target_words": 2000, "outline_points": ["背景"]},
                        {"chapter_index": 1, "chapter_title": "第1章", "title": "1.2 架构", "target_words": 2000, "outline_points": ["分层"]},
                    ],
                },
            )
            assert p_resp.status_code == 200, p_resp.text
            p_uid = p_resp.json()["data"]["project_uid"]
            created_projects.append(p_uid)

            assert client.get(f"/api/v1/workshop/projects/{p_uid}", headers=user_b_headers).status_code == 403
            assert client.post(f"/api/v1/workshop/projects/{p_uid}/start", headers=user_b_headers).status_code == 403
            assert client.delete(f"/api/v1/workshop/projects/{p_uid}", headers=user_b_headers).status_code == 403
            list_b = client.get("/api/v1/workshop/projects", headers=user_b_headers).json()["data"]["items"]
            assert all(it["project_uid"] != p_uid for it in list_b)

            # 2) 验证启动恢复 recover_interrupted_workshop_projects()：保留已完成小节，安全回退 running -> paused/pending
            async def _simulate_crash_and_recover():
                async with AsyncSessionLocal() as db:
                    proj = (await db.execute(select(WorkshopProject).where(WorkshopProject.project_uid == p_uid))).scalars().first()
                    secs = (
                        await db.execute(
                            select(WorkshopSection)
                            .where(WorkshopSection.project_uid == p_uid)
                            .order_by(WorkshopSection.section_index.asc())
                        )
                    ).scalars().all()
                    assert proj is not None and len(secs) == 2
                    proj.state = "running"
                    proj.current_section_uid = secs[1].section_uid
                    secs[0].state = "completed"
                    secs[0].content_markdown = "已完成断点内容"
                    secs[0].word_count = 7
                    secs[1].state = "running"
                    await db.commit()

                recovered = await workshop_service.recover_interrupted_workshop_projects()
                assert recovered >= 1

            asyncio.run(_simulate_crash_and_recover())
            rec_detail = client.get(f"/api/v1/workshop/projects/{p_uid}", headers=admin_headers).json()["data"]
            assert rec_detail["state"] == "paused"
            assert rec_detail["current_section_uid"] is None
            assert rec_detail["sections"][0]["state"] == "completed"
            assert rec_detail["sections"][1]["state"] == "pending"

            # 3) 验证对话内置工具 create_workshop_project / list_workshop_projects（离线 local_demo 端到端闭环）
            me_id = client.get("/api/v1/auth/me", headers=admin_headers).json()["data"]["id"]

            async def _run_chat_tool_flow():
                c_res = await execute_create_workshop_project_tool(
                    owner_id=me_id,
                    title=f"对话发起长文_{suffix}",
                    topic_prompt="全面梳理分布式缓存与一致性设计模式",
                    doc_type="book",
                    target_total_words=4500,
                    auto_start=True,
                )
                assert c_res["ok"] is True, c_res
                t_uid = c_res["project_uid"]
                # 等待后台任务完成（在同一个事件循环中等待 active task）
                bg_task = workshop_service._active_tasks.get(t_uid)
                if bg_task is not None:
                    await asyncio.wait_for(bg_task, timeout=10.0)
                l_res = await execute_list_workshop_projects_tool(owner_id=me_id, keyword=suffix)
                return t_uid, l_res

            tool_proj_uid, list_tool_res = asyncio.run(_run_chat_tool_flow())
            created_projects.append(tool_proj_uid)
            assert list_tool_res["ok"] is True
            matched = next((p for p in list_tool_res["projects"] if p["project_uid"] == tool_proj_uid), None)
            assert matched is not None, list_tool_res
            assert matched["state"] == "completed"
            assert matched["completed_sections"] >= 3
            assert matched["docx_artifact_uid"]

            t_detail = client.get(f"/api/v1/workshop/projects/{tool_proj_uid}", headers=admin_headers).json()["data"]
            _cleanup_project_artifacts(t_detail)
            if t_detail.get("session_uid"):
                created_sessions.append(t_detail["session_uid"])
        finally:
            for uid in created_projects:
                client.delete(f"/api/v1/workshop/projects/{uid}", headers=admin_headers)
            for suid in created_sessions:
                client.delete(f"/api/v1/sessions/{suid}", headers=admin_headers)
