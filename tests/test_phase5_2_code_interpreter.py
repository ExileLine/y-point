# @Time    : 2026-12-22 22:30:00
# @Author  : yangyuexiong
# @File    : test_phase5_2_code_interpreter.py

"""阶段 5.2（内置通用 Python 代码解释器 / Data Analyst）端到端测试。

覆盖范围：
1. 环境能力探测接口（GET /api/v1/tools/code-interpreter-status）与真实对话挂载上传 CSV 附件 ->
   run_python_analysis 自动计算统计 -> 同时导出 output_path(.xlsx) 与 WORK_DIR(.svg) 自动镜像采集 ->
   落盘 RunArtifact（含 image/file 类型区分）、在线预览（table / image）与 SandboxAudit（code_interpreter）留痕。
2. 跨次会话 WORK_DIR 持久化状态共享，以及包装脚本保留原始 1-based 用户行号（File "<code_interpreter>", line N）。
3. 本轮开关禁用（enable_code_interpreter=False）彻底卸载工具，以及 approval_policy="always" 触发
   tool_approval 中断、进入收件箱待批队列、批准恢复后完整执行闭环。
"""

import asyncio
from collections.abc import AsyncIterator
from io import BytesIO
import json
import os
import shutil

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from pydantic_ai import ModelMessage
from pydantic_ai.messages import ModelRequest, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
import shortuuid

from app.core.enums import ArtifactKind, InterruptKind
from app.main import create_app
from app.runtime.engine import pydantic_runner
from app.runtime.harness.artifact_toolset import resolve_artifact_file_path
from app.runtime.harness.code_interpreter_toolset import execute_python_analysis
from app.runtime.harness.script_executor import resolve_session_sandbox_workdir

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
            "code": f"ci_prov_{suffix}",
            "name": f"代码解释器测试供应商 {suffix}",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19999/v1",
            "api_key": "sk-test-ci",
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
            "model_code": f"ci-gpt-{suffix}",
            "display_name": f"CI Test {suffix}",
            "capabilities_json": ["chat", "tool_calling"],
            "supports_tools": True,
            "is_enabled": True,
        },
    )
    assert m_resp.status_code in (200, 201), m_resp.text
    return prov_uid, m_resp.json()["data"]["model_uid"]


def _parse_sse_events(raw_text: str) -> list[dict]:
    events: list[dict] = []
    for line in raw_text.splitlines():
        if line.startswith("data: "):
            try:
                events.append(json.loads(line[6:]))
            except Exception:
                pass
    return events


def test_code_interpreter_status_and_attachment_analysis_artifacts(monkeypatch):
    """5.2: 验证环境探测接口、会话附件挂载、.xlsx + WORK_DIR .svg 自动产物落盘预览与审计留痕。"""
    suffix = shortuuid.uuid()[:6].lower()
    created_agents: list[str] = []
    created_models: list[str] = []
    created_providers: list[str] = []
    created_artifact_files: list[str] = []
    sess_uid: str | None = None
    captured_tool_return: dict[str, object] = {}

    analysis_code = "\n".join(
        [
            "import csv",
            "from openpyxl import Workbook",
            "totals = {}",
            "with open(upload_path('sales_q4.csv'), encoding='utf-8') as f:",
            "    for row in csv.DictReader(f):",
            "        reg = row['region']",
            "        totals[reg] = totals.get(reg, 0) + float(row['amount'])",
            "wb = Workbook()",
            "ws = wb.active",
            "ws.title = '区域汇总'",
            "ws.append(['区域', '销售额'])",
            "for reg, val in sorted(totals.items()):",
            "    ws.append([reg, val])",
            "wb.save(output_path('summary.xlsx'))",
            "svg = (",
            "    '<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"320\" height=\"160\">'",
            "    '<rect width=\"320\" height=\"160\" fill=\"#ffffff\"/>'",
            "    '<rect x=\"40\" y=\"40\" width=\"80\" height=\"90\" fill=\"#2563eb\"/>'",
            "    '<rect x=\"180\" y=\"70\" width=\"80\" height=\"60\" fill=\"#10b981\"/>'",
            "    '</svg>'",
            ")",
            "(WORK_DIR / 'chart.svg').write_text(svg, encoding='utf-8')",
            "print(f'TOTAL_SUM={sum(totals.values()):.1f}')",
        ]
    )

    def fake_build_model(**_kwargs):
        async def _stream_fn(
            messages: list[ModelMessage],
            info: AgentInfo,
        ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
            tool_names = [t.name for t in info.function_tools]
            assert "run_python_analysis" in tool_names, f"run_python_analysis missing: {tool_names}"
            returned = {
                p.tool_call_id: p.content
                for m in messages
                if isinstance(m, ModelRequest)
                for p in m.parts
                if isinstance(p, ToolReturnPart)
            }
            if "tc_ci_1" not in returned:
                yield {
                    0: DeltaToolCall(
                        name="run_python_analysis",
                        json_args=json.dumps(
                            {
                                "code": analysis_code,
                                "description": "统计季度区域销售并导出汇总表与图表",
                                "timeout_seconds": 30,
                            },
                            ensure_ascii=False,
                        ),
                        tool_call_id="tc_ci_1",
                    )
                }
                return
            captured_tool_return["raw"] = returned["tc_ci_1"]
            yield "已完成季度销售数据分析，并导出 summary.xlsx 与 chart.svg。"

        return FunctionModel(stream_function=_stream_fn)

    async def noop_close(_model):
        return None

    monkeypatch.setattr(pydantic_runner, "build_pydantic_ai_model", fake_build_model)
    monkeypatch.setattr(pydantic_runner, "close_pydantic_ai_model", noop_close)

    with TestClient(create_app()) as client:
        headers = _login(client)
        try:
            # 1) 验证环境探测接口
            st_resp = client.get("/api/v1/tools/code-interpreter-status", headers=headers)
            assert st_resp.status_code == 200, st_resp.text
            st_data = st_resp.json()["data"]
            assert st_data["enabled"] is True
            assert st_data["sandbox_mode"] in {"subprocess", "opensandbox"}
            assert "openpyxl" in st_data["available_packages"]
            assert st_data["has_openpyxl"] is True

            prov_uid, model_uid = _create_dummy_model(client, headers, suffix)
            created_providers.append(prov_uid)
            created_models.append(model_uid)

            ag_resp = client.post(
                "/api/v1/agents",
                headers=headers,
                json={
                    "code": f"ci_ag_{suffix}",
                    "name": "数据分析代码解释器助手",
                    "visibility": "private",
                    "model_uid": model_uid,
                    "runtime_settings": {
                        "approval_policy": "never",
                        "enable_planning": False,
                        "enable_subagent_delegation": False,
                        "enable_web_search": False,
                        "enable_code_interpreter": True,
                    },
                },
            )
            assert ag_resp.status_code in (200, 201), ag_resp.text
            ag_uid = ag_resp.json()["data"]["agent_uid"]
            created_agents.append(ag_uid)

            sess_uid = client.post(
                "/api/v1/sessions",
                headers=headers,
                json={"default_agent_uid": ag_uid, "title": "代码解释器数据分析测试"},
            ).json()["data"]["session_uid"]

            csv_bytes = "region,amount\n华东,1200\n华南,850\n华东,300\n".encode("utf-8")
            att_resp = client.post(
                "/api/v1/attachments",
                headers=headers,
                data={"session_uid": sess_uid},
                files={"file": ("sales_q4.csv", csv_bytes, "text/csv")},
            )
            assert att_resp.status_code in (200, 201), att_resp.text
            att_uid = att_resp.json()["data"]["attachment_uid"]

            run_resp = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_uid,
                    "messages": [{"role": "user", "content": "请分析上传的销售 CSV 并导出表格与图表"}],
                    "forwardedProps": {
                        "agent_uid": ag_uid,
                        "model_uid": model_uid,
                        "attachment_uids": [att_uid],
                        "enable_code_interpreter": True,
                    },
                },
            )
            assert run_resp.status_code == 200, run_resp.text
            run_uid = run_resp.headers["X-Run-Uid"]

            # 2) 验证工具返回结构
            raw_ret = captured_tool_return.get("raw")
            assert raw_ret is not None, f"tool return missing, sse={run_resp.text[:1500]}"
            ret_obj = json.loads(raw_ret) if isinstance(raw_ret, str) else raw_ret
            assert ret_obj["ok"] is True, ret_obj
            assert "TOTAL_SUM=2350.0" in ret_obj["stdout"]
            assert "sales_q4.csv" in ret_obj["uploaded_files"]
            assert set(ret_obj["generated_files"]) >= {"summary.xlsx", "chart.svg"}

            # 3) 验证 RunArtifact 落盘、类型区分、下载内容及在线预览
            tree = client.get(f"/api/v1/runs/{run_uid}/tree", headers=headers).json()["data"]
            artifacts = tree.get("artifacts") or []
            by_name = {a["name"]: a for a in artifacts}
            assert "summary.xlsx" in by_name, artifacts
            assert "chart.svg" in by_name, artifacts
            assert by_name["summary.xlsx"]["kind"] == ArtifactKind.FILE
            assert by_name["chart.svg"]["kind"] == ArtifactKind.IMAGE

            xlsx_uid = by_name["summary.xlsx"]["artifact_uid"]
            svg_uid = by_name["chart.svg"]["artifact_uid"]

            dl_xlsx = client.get(f"/api/v1/artifacts/{xlsx_uid}/download", headers=headers)
            assert dl_xlsx.status_code == 200, dl_xlsx.text
            wb = load_workbook(BytesIO(dl_xlsx.content))
            ws = wb["区域汇总"]
            rows = list(ws.iter_rows(values_only=True))
            assert rows == [("区域", "销售额"), ("华东", 1500), ("华南", 850)]

            prev_xlsx = client.get(f"/api/v1/artifacts/{xlsx_uid}/preview", headers=headers)
            assert prev_xlsx.status_code == 200, prev_xlsx.text
            assert prev_xlsx.json()["data"]["preview_type"] == "table"

            prev_svg = client.get(f"/api/v1/artifacts/{svg_uid}/preview", headers=headers)
            assert prev_svg.status_code == 200, prev_svg.text
            assert prev_svg.json()["data"]["preview_type"] == "image"

            # 4) 验证 SandboxAudit 记录了 code_interpreter 审计日志
            audits_resp = client.get(
                "/api/v1/tools/sandbox/audits?source_type=code_interpreter&page=1&page_size=20",
                headers=headers,
            )
            assert audits_resp.status_code == 200, audits_resp.text
            audit_items = audits_resp.json()["data"]["items"]
            assert any(
                item["source_type"] == "code_interpreter"
                and item["state"] == "ok"
                and item.get("target_name") == "统计季度区域销售并导出汇总表与图表"
                for item in audit_items
            ), audit_items

            for art_uid, ext in [(xlsx_uid, ".xlsx"), (svg_uid, ".svg")]:
                fp = resolve_artifact_file_path(f"{art_uid}{ext}")
                if fp is not None:
                    created_artifact_files.append(str(fp))
        finally:
            if sess_uid:
                client.delete(f"/api/v1/sessions/{sess_uid}", headers=headers)
                wd = resolve_session_sandbox_workdir(sess_uid)
                shutil.rmtree(wd, ignore_errors=True)
            for uid in created_agents:
                client.delete(f"/api/v1/agents/{uid}", headers=headers)
            for uid in created_models:
                client.delete(f"/api/v1/llm/models/{uid}", headers=headers)
            for uid in created_providers:
                client.delete(f"/api/v1/llm/providers/{uid}", headers=headers)
            for fp_str in created_artifact_files:
                if os.path.exists(fp_str):
                    os.remove(fp_str)


def test_code_interpreter_workspace_persistence_and_traceback_lines():
    """5.2: 验证同会话多次调用 WORK_DIR 持久化状态，以及报错 Traceback 保留原始用户代码行号。"""
    fake_sess = f"sess_ci_persist_{shortuuid.uuid()[:8]}"
    work_dir = resolve_session_sandbox_workdir(fake_sess)
    try:
        res1 = asyncio.run(
            execute_python_analysis(
                code=(
                    "import json\n"
                    "from pathlib import Path\n"
                    "Path('intermediate.json').write_text(json.dumps({'values': [10, 20, 30]}), encoding='utf-8')\n"
                    "print('STEP1_OK')\n"
                ),
                session_uid=fake_sess,
                description="步骤一写入中间态",
                timeout_seconds=15,
                bypass_quota=True,
                record_audit=False,
            )
        )
        assert res1["ok"] is True, res1
        assert "STEP1_OK" in res1["stdout"]

        res2 = asyncio.run(
            execute_python_analysis(
                code=(
                    "import json\n"
                    "from pathlib import Path\n"
                    "data = json.loads(Path('intermediate.json').read_text(encoding='utf-8'))\n"
                    "print(f\"SUM={sum(data['values'])}\")\n"
                ),
                session_uid=fake_sess,
                description="步骤二读取中间态",
                timeout_seconds=15,
                bypass_quota=True,
                record_audit=False,
            )
        )
        assert res2["ok"] is True, res2
        assert "SUM=60" in res2["stdout"]

        bad_script = "\n".join(
            [
                "a = 10",
                "b = 20",
                "c = 0",
                "result = (a + b) / c",
                "print(result)",
            ]
        )
        res_err = asyncio.run(
            execute_python_analysis(
                code=bad_script,
                session_uid=fake_sess,
                description="验证报错行号映射",
                timeout_seconds=15,
                bypass_quota=True,
                record_audit=False,
            )
        )
        assert res_err["ok"] is False
        assert 'File "<code_interpreter>", line 4' in res_err["stderr"], res_err["stderr"]
        assert "ZeroDivisionError" in res_err["stderr"]
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def test_code_interpreter_disable_toggle_and_approval_always_interrupt(monkeypatch):
    """5.2: 验证单轮禁用卸载工具，以及 approval_policy=always 时触发审批中断、进入收件箱并批准续跑。"""
    suffix = shortuuid.uuid()[:6].lower()
    created_agents: list[str] = []
    created_models: list[str] = []
    created_providers: list[str] = []
    sess_uid_off: str | None = None
    sess_uid_app: str | None = None
    seen_tools_when_disabled: list[str] = []
    approval_state: dict[str, object] = {"calls": 0, "tool_return": None}

    def fake_build_model(**_kwargs):
        async def _stream_fn(
            messages: list[ModelMessage],
            info: AgentInfo,
        ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
            tool_names = [t.name for t in info.function_tools]
            # 根据用户首条消息区分两个测试分支
            first_user_text = ""
            for m in messages:
                if isinstance(m, ModelRequest):
                    for p in m.parts:
                        c = getattr(p, "content", None)
                        if isinstance(c, str) and c.strip():
                            first_user_text = c
                            break
                if first_user_text:
                    break

            if "DISABLED_CHECK" in first_user_text:
                seen_tools_when_disabled.extend(tool_names)
                yield "已确认未挂载代码解释器工具。"
                return

            approval_state["calls"] = int(approval_state["calls"]) + 1
            returned = {
                p.tool_call_id: p.content
                for m in messages
                if isinstance(m, ModelRequest)
                for p in m.parts
                if isinstance(p, ToolReturnPart)
            }
            if "tc_ci_approve_1" not in returned:
                yield {
                    0: DeltaToolCall(
                        name="run_python_analysis",
                        json_args=json.dumps(
                            {"code": "print('APPROVED_RESULT=42')", "description": "审批后执行计算"},
                            ensure_ascii=False,
                        ),
                        tool_call_id="tc_ci_approve_1",
                    )
                }
                return
            approval_state["tool_return"] = returned["tc_ci_approve_1"]
            yield "审批通过并执行完成，结果 42。"

        return FunctionModel(stream_function=_stream_fn)

    async def noop_close(_model):
        return None

    monkeypatch.setattr(pydantic_runner, "build_pydantic_ai_model", fake_build_model)
    monkeypatch.setattr(pydantic_runner, "close_pydantic_ai_model", noop_close)

    with TestClient(create_app()) as client:
        headers = _login(client)
        try:
            prov_uid, model_uid = _create_dummy_model(client, headers, suffix)
            created_providers.append(prov_uid)
            created_models.append(model_uid)

            # A) 单轮关闭 enable_code_interpreter=False 时，不应注册 run_python_analysis
            ag_off_uid = client.post(
                "/api/v1/agents",
                headers=headers,
                json={
                    "code": f"ci_off_{suffix}",
                    "name": "代码解释器关闭测试",
                    "visibility": "private",
                    "model_uid": model_uid,
                    "runtime_settings": {
                        "approval_policy": "never",
                        "enable_planning": False,
                        "enable_subagent_delegation": False,
                        "enable_web_search": False,
                        "enable_code_interpreter": True,
                    },
                },
            ).json()["data"]["agent_uid"]
            created_agents.append(ag_off_uid)

            sess_uid_off = client.post(
                "/api/v1/sessions",
                headers=headers,
                json={"default_agent_uid": ag_off_uid, "title": "关闭代码解释器测试"},
            ).json()["data"]["session_uid"]

            resp_off = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_uid_off,
                    "messages": [{"role": "user", "content": "DISABLED_CHECK 请直接回答"}],
                    "forwardedProps": {
                        "agent_uid": ag_off_uid,
                        "model_uid": model_uid,
                        "enable_code_interpreter": False,
                    },
                },
            )
            assert resp_off.status_code == 200, resp_off.text
            assert "run_python_analysis" not in seen_tools_when_disabled

            # B) approval_policy="always" 时，run_python_analysis 必须暂停审批、进入收件箱，并在批准后完成执行
            ag_app_uid = client.post(
                "/api/v1/agents",
                headers=headers,
                json={
                    "code": f"ci_app_{suffix}",
                    "name": "代码解释器强审批测试",
                    "visibility": "private",
                    "model_uid": model_uid,
                    "runtime_settings": {
                        "approval_policy": "always",
                        "enable_planning": False,
                        "enable_subagent_delegation": False,
                        "enable_web_search": False,
                        "enable_code_interpreter": True,
                    },
                },
            ).json()["data"]["agent_uid"]
            created_agents.append(ag_app_uid)

            sess_uid_app = client.post(
                "/api/v1/sessions",
                headers=headers,
                json={"default_agent_uid": ag_app_uid, "title": "审批代码解释器测试"},
            ).json()["data"]["session_uid"]

            resp_wait = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_uid_app,
                    "messages": [{"role": "user", "content": "APPROVAL_CHECK 请用 Python 计算 6 * 7"}],
                    "forwardedProps": {
                        "agent_uid": ag_app_uid,
                        "model_uid": model_uid,
                        "enable_code_interpreter": True,
                    },
                },
            )
            assert resp_wait.status_code == 200, resp_wait.text
            run_uid = resp_wait.headers["X-Run-Uid"]
            ev1 = _parse_sse_events(resp_wait.text)
            assert any(
                ev.get("type") == "RUN_FINISHED" and (ev.get("result") or {}).get("outcome") == "waiting_resume"
                for ev in ev1
            ), ev1

            detail = client.get(f"/api/v1/sessions/{sess_uid_app}", headers=headers).json()["data"]
            pending = detail["pending_interrupts"]
            assert len(pending) == 1, pending
            intr = pending[0]
            assert intr["kind"] == InterruptKind.TOOL_APPROVAL
            assert intr["tool_call_id"] == "tc_ci_approve_1"

            # 同步验证该待批中断已聚合到 5.1 批阅收件箱的待批队列
            inbox_resp = client.get("/api/v1/inbox/items?tab=pending_action", headers=headers)
            assert inbox_resp.status_code == 200, inbox_resp.text
            inbox_keys = {it["item_key"] for it in inbox_resp.json()["data"]["items"]}
            assert f"interrupt:{intr['interrupt_uid']}" in inbox_keys

            # 批准并恢复运行
            resp_resume = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_uid_app,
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
                },
            )
            assert resp_resume.status_code == 200, resp_resume.text
            ev2 = _parse_sse_events(resp_resume.text)
            assert any(
                ev.get("type") == "RUN_FINISHED" and (ev.get("result") or {}).get("outcome") == "completed"
                for ev in ev2
            ), ev2

            raw_tool_ret = approval_state["tool_return"]
            assert raw_tool_ret is not None
            ret_obj = json.loads(raw_tool_ret) if isinstance(raw_tool_ret, str) else raw_tool_ret
            assert ret_obj["ok"] is True, ret_obj
            assert "APPROVED_RESULT=42" in ret_obj["stdout"]
        finally:
            for suid in (sess_uid_off, sess_uid_app):
                if suid:
                    client.delete(f"/api/v1/sessions/{suid}", headers=headers)
                    shutil.rmtree(resolve_session_sandbox_workdir(suid), ignore_errors=True)
            for uid in created_agents:
                client.delete(f"/api/v1/agents/{uid}", headers=headers)
            for uid in created_models:
                client.delete(f"/api/v1/llm/models/{uid}", headers=headers)
            for uid in created_providers:
                client.delete(f"/api/v1/llm/providers/{uid}", headers=headers)
