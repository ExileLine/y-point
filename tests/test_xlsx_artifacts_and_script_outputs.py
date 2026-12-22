# @Time    : 2026-12-22 11:35:00
# @Author  : yangyuexiong
# @File    : test_xlsx_artifacts_and_script_outputs.py

"""对话生成 .xlsx 产物（save_excel_artifact / save_artifact / 沙箱脚本自动采集）与表格预览端到端测试。"""

import asyncio
from collections.abc import AsyncIterator
from io import BytesIO
import json
import os
from types import SimpleNamespace

from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from pydantic_ai import ModelMessage
from pydantic_ai.messages import ModelRequest, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
import shortuuid

from app.core.enums import ToolExecutionType
from app.main import create_app
from app.runtime.engine import pydantic_runner
from app.runtime.harness.artifact_toolset import (
    XLSX_MIME_TYPE,
    build_xlsx_bytes,
    build_xlsx_bytes_from_text,
    resolve_artifact_file_path,
)
from app.runtime.harness.script_executor import execute_script_tool
from app.services.runs.artifact_preview_service import build_artifact_preview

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
            "code": f"xlsx_prov_{suffix}",
            "name": f"Excel测试供应商 {suffix}",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19999/v1",
            "api_key": "sk-test-xlsx",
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
            "model_code": f"xlsx-gpt-{suffix}",
            "display_name": f"XLSX Test {suffix}",
            "capabilities_json": ["chat", "tool_calling"],
            "supports_tools": True,
            "is_enabled": True,
        },
    )
    assert m_resp.status_code in (200, 201), m_resp.text
    return prov_uid, m_resp.json()["data"]["model_uid"]


def test_build_xlsx_bytes_and_preview_with_formulas():
    """验证 build_xlsx_bytes / build_xlsx_bytes_from_text 产出合法工作簿及公式单元格预览回退。"""
    raw_bytes, sheet_count, total_rows = build_xlsx_bytes(
        [
            {
                "name": "销售/汇总:Q1?*[]超长工作表名称超出三十一字符截断测试",
                "headers": ["区域", "营收（万元）"],
                "rows": [["华东", 1200], ["华南", 850]],
            },
            {
                "name": "销售/汇总:Q1?*[]超长工作表名称超出三十一字符截断测试",
                "rows": [{"产品": "湖仓引擎", "状态": "上线"}, {"产品": "实时管道", "状态": "灰度"}],
            },
        ]
    )
    assert sheet_count == 2
    assert total_rows == 4

    wb = load_workbook(BytesIO(raw_bytes))
    assert len(wb.sheetnames) == 2
    assert all(len(s) <= 31 for s in wb.sheetnames)
    assert wb[wb.sheetnames[0]]["A1"].value == "区域"
    assert wb[wb.sheetnames[0]]["B2"].value == 1200
    assert wb[wb.sheetnames[1]]["A1"].value == "产品"
    assert wb[wb.sheetnames[1]]["B3"].value == "灰度"

    # Markdown 表格与 JSON 自动转 .xlsx
    md_bytes, md_sheets, md_rows = build_xlsx_bytes_from_text(
        "## 成本清单\n| 模块 | 月成本 |\n| --- | --- |\n| 计算节点 | 3200 |\n| 对象存储 | 900 |"
    )
    assert md_sheets == 1
    assert md_rows == 2
    md_wb = load_workbook(BytesIO(md_bytes))
    assert md_wb.active.title == "成本清单"
    assert md_wb.active["A2"].value == "计算节点"

    # 带公式的工作簿在没有计算缓存 <v> 时可回退预览 =SUM(...)
    wb_formula = Workbook()
    ws = wb_formula.active
    ws.title = "预算"
    ws.append(["项", "金额"])
    ws.append(["研发", 100])
    ws.append(["运维", 50])
    ws.append(["合计", "=SUM(B2:B3)"])
    f_buf = BytesIO()
    wb_formula.save(f_buf)

    fake_art = SimpleNamespace(
        artifact_uid="art_formula_test",
        name="budget.xlsx",
        kind="file",
        mime_type=XLSX_MIME_TYPE,
        storage_type="inline_db",
        content_text=None,
        storage_uri=None,
        size_bytes=len(f_buf.getvalue()),
        _raw_bytes=f_buf.getvalue(),
    )
    # _read_artifact_bytes 对 inline_db 读取 content_text，这里测试写入临时文件或直接 patch 预览对象
    from app.runtime.harness import artifact_toolset
    from app.services.runs import artifact_preview_service

    disk_name = f"art_formula_{shortuuid.uuid()[:8]}.xlsx"
    artifact_toolset._ARTIFACT_STORAGE_ROOT.mkdir(parents=True, exist_ok=True)
    disk_file = artifact_toolset._ARTIFACT_STORAGE_ROOT / disk_name
    try:
        disk_file.write_bytes(f_buf.getvalue())
        fake_art.storage_type = "local_fs"
        fake_art.storage_uri = disk_name
        preview = artifact_preview_service.build_artifact_preview(fake_art)
        assert preview["preview_type"] == "table"
        assert preview["sheets"][0]["rows"][-1][1] == "=SUM(B2:B3)"
    finally:
        if disk_file.exists():
            disk_file.unlink()
    _ = build_artifact_preview


def test_chat_save_excel_artifact_and_save_artifact_xlsx_e2e(monkeypatch):
    """验证对话调用 save_excel_artifact 与 save_artifact('*.xlsx') 均生成可预览/可下载的真实 .xlsx 产物。"""
    suffix = shortuuid.uuid()[:6].lower()
    created_agents: list[str] = []
    created_models: list[str] = []
    created_providers: list[str] = []
    created_artifact_files: list[str] = []
    sess_uid: str | None = None

    def fake_build_model(**kwargs):
        async def _stream_fn(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
            returned_ids = {
                p.tool_call_id
                for m in messages
                if isinstance(m, ModelRequest)
                for p in m.parts
                if isinstance(p, ToolReturnPart)
            }
            if "tc_xlsx_1" not in returned_ids:
                yield {
                    0: DeltaToolCall(
                        name="save_excel_artifact",
                        json_args=json.dumps(
                            {
                                "name": "平台资源台账.xlsx",
                                "sheets": [
                                    {
                                        "name": "集群配置",
                                        "headers": ["集群", "节点数", "状态"],
                                        "rows": [["prod-sh-1", 16, "健康"], ["prod-bj-1", 8, "健康"]],
                                    }
                                ],
                            },
                            ensure_ascii=False,
                        ),
                        tool_call_id="tc_xlsx_1",
                    )
                }
                return
            if "tc_xlsx_2" not in returned_ids:
                yield {
                    0: DeltaToolCall(
                        name="save_artifact",
                        json_args=json.dumps(
                            {
                                "name": "费用对比.xlsx",
                                "content": "| 环境 | 月费用 |\n|---|---|\n| 生产 | 18000 |\n| 测试 | 4200 |",
                                "kind": "file",
                            },
                            ensure_ascii=False,
                        ),
                        tool_call_id="tc_xlsx_2",
                    )
                }
                return
            yield "已为你生成两份 Excel 表格产物。"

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

            ag_resp = client.post(
                "/api/v1/agents",
                headers=headers,
                json={
                    "code": f"xlsx_ag_{suffix}",
                    "name": "Excel 导出测试助手",
                    "visibility": "private",
                    "model_uid": model_uid,
                    "runtime_settings_json": {
                        "enable_planning": False,
                        "enable_subagent_delegation": False,
                        "enable_web_search": False,
                    },
                },
            )
            assert ag_resp.status_code in (200, 201), ag_resp.text
            ag_uid = ag_resp.json()["data"]["agent_uid"]
            created_agents.append(ag_uid)

            sess_uid = client.post(
                "/api/v1/sessions",
                headers=headers,
                json={"default_agent_uid": ag_uid, "title": "Excel 产物测试"},
            ).json()["data"]["session_uid"]

            run_resp = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_uid,
                    "messages": [{"role": "user", "content": "请导出两份 Excel 表格"}],
                    "forwardedProps": {"agent_uid": ag_uid, "model_uid": model_uid},
                },
            )
            assert run_resp.status_code == 200, run_resp.text
            run_uid = run_resp.headers["X-Run-Uid"]

            tree_data = client.get(f"/api/v1/runs/{run_uid}/tree", headers=headers).json()["data"]
            artifacts = tree_data.get("artifacts") or []
            assert len(artifacts) == 2, artifacts
            names = {a["name"]: a for a in artifacts}
            assert "平台资源台账.xlsx" in names
            assert "费用对比.xlsx" in names

            for fname, art_meta in names.items():
                art_uid = art_meta["artifact_uid"]
                dl_resp = client.get(f"/api/v1/artifacts/{art_uid}/download", headers=headers)
                assert dl_resp.status_code == 200, dl_resp.text
                wb = load_workbook(BytesIO(dl_resp.content))
                assert len(wb.worksheets) >= 1
                if fname == "平台资源台账.xlsx":
                    assert wb["集群配置"]["A2"].value == "prod-sh-1"
                else:
                    assert wb.active["B2"].value == "18000"

                prev_resp = client.get(f"/api/v1/artifacts/{art_uid}/preview", headers=headers)
                assert prev_resp.status_code == 200, prev_resp.text
                prev_data = prev_resp.json()["data"]
                assert prev_data["preview_type"] == "table"
                assert len(prev_data["sheets"]) >= 1

                fp = resolve_artifact_file_path(f"{art_uid}.xlsx")
                if fp is not None:
                    created_artifact_files.append(str(fp))
        finally:
            if sess_uid:
                client.delete(f"/api/v1/sessions/{sess_uid}", headers=headers)
            for uid in created_agents:
                client.delete(f"/api/v1/agents/{uid}", headers=headers)
            for uid in created_models:
                client.delete(f"/api/v1/llm/models/{uid}", headers=headers)
            for uid in created_providers:
                client.delete(f"/api/v1/llm/providers/{uid}", headers=headers)
            for fp_str in created_artifact_files:
                if os.path.exists(fp_str):
                    os.remove(fp_str)


def test_sandbox_script_collects_xlsx_output_files_and_persists_artifact(monkeypatch):
    """验证沙箱 Python 脚本用 openpyxl 写入 .xlsx 文件时自动采集并落盘为对话 Run 产物。"""
    suffix = shortuuid.uuid()[:6].lower()
    script_body = (
        "import os\n"
        "from pathlib import Path\n"
        "from openpyxl import Workbook\n"
        "wb = Workbook()\n"
        "ws = wb.active\n"
        "ws.title = '沙箱导出'\n"
        "ws.append(['科目', '数量'])\n"
        "ws.append(['服务器', 42])\n"
        "out_dir = Path(os.environ['YP_OUTPUT_DIR'])\n"
        "wb.save(out_dir / 'sandbox_export.xlsx')\n"
        "print('generated ok')\n"
    )

    # 1. 直接验证 execute_script_tool 输出文件采集与 to_dict 可 JSON 序列化
    res = asyncio.run(
        execute_script_tool(
            execution_type=ToolExecutionType.PYTHON_SCRIPT,
            script_content=script_body,
            arguments={},
            timeout_seconds=15,
            sandbox_mode="subprocess",
            bypass_quota=True,
            record_audit=False,
        )
    )
    assert res.ok is True, res.error_message
    assert len(res.output_files) == 1
    assert res.output_files[0]["name"] == "sandbox_export.xlsx"
    assert res.output_files[0]["mime_type"] == XLSX_MIME_TYPE
    serialized = json.dumps(res.to_dict(), ensure_ascii=False)
    assert "sandbox_export.xlsx" in serialized

    # 2. 通过对话挂载该自定义 Python 工具并端到端自动落盘为可下载 .xlsx Artifact
    tool_code = f"py_xlsx_gen_{suffix}"
    created_tools: list[str] = []
    created_agents: list[str] = []
    created_models: list[str] = []
    created_providers: list[str] = []
    created_artifact_files: list[str] = []
    sess_uid: str | None = None

    def fake_build_model(**kwargs):
        async def _stream_fn(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
            has_return = any(
                isinstance(m, ModelRequest) and any(isinstance(p, ToolReturnPart) for p in m.parts)
                for m in messages
            )
            if not has_return:
                yield {
                    0: DeltaToolCall(
                        name=tool_code,
                        json_args="{}",
                        tool_call_id="tc_py_xlsx_1",
                    )
                }
                return
            yield "脚本已生成并自动挂载 Excel 产物。"

        return FunctionModel(stream_function=_stream_fn)

    async def noop_close(_model):
        return None

    monkeypatch.setattr(pydantic_runner, "build_pydantic_ai_model", fake_build_model)
    monkeypatch.setattr(pydantic_runner, "close_pydantic_ai_model", noop_close)

    with TestClient(create_app()) as client:
        headers = _login(client)
        try:
            prov_uid, model_uid = _create_dummy_model(client, headers, f"s_{suffix}")
            created_providers.append(prov_uid)
            created_models.append(model_uid)

            t_resp = client.post(
                "/api/v1/tools",
                headers=headers,
                json={
                    "code": tool_code,
                    "name": "沙箱 Excel 生成器",
                    "description": "在沙箱里用 openpyxl 生成 Excel 文件",
                    "execution_type": "python_script",
                    "requires_approval": False,
                    "is_enabled": True,
                    "execution_config_json": {
                        "script_content": script_body,
                        "sandbox_mode": "subprocess",
                        "timeout_seconds": 20,
                    },
                    "input_schema_json": {"type": "object", "properties": {}, "required": []},
                },
            )
            assert t_resp.status_code in (200, 201), t_resp.text
            tool_uid = t_resp.json()["data"]["tool_uid"]
            created_tools.append(tool_uid)

            ag_resp = client.post(
                "/api/v1/agents",
                headers=headers,
                json={
                    "code": f"xlsx_script_ag_{suffix}",
                    "name": "沙箱 Excel 测试 Agent",
                    "visibility": "private",
                    "model_uid": model_uid,
                    "runtime_settings_json": {
                        "approval_policy": "never",
                        "enable_planning": False,
                        "enable_subagent_delegation": False,
                        "enable_web_search": False,
                    },
                },
            )
            assert ag_resp.status_code in (200, 201), ag_resp.text
            ag_uid = ag_resp.json()["data"]["agent_uid"]
            created_agents.append(ag_uid)

            sess_uid = client.post(
                "/api/v1/sessions",
                headers=headers,
                json={"default_agent_uid": ag_uid, "title": "沙箱脚本 Excel 自动产物测试"},
            ).json()["data"]["session_uid"]

            run_resp = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_uid,
                    "messages": [{"role": "user", "content": "请执行沙箱 Excel 生成器"}],
                    "forwardedProps": {
                        "agent_uid": ag_uid,
                        "model_uid": model_uid,
                        "extra_tool_uids": [tool_uid],
                    },
                },
            )
            assert run_resp.status_code == 200, run_resp.text
            run_uid = run_resp.headers["X-Run-Uid"]

            tree_data = client.get(f"/api/v1/runs/{run_uid}/tree", headers=headers).json()["data"]
            artifacts = tree_data.get("artifacts") or []
            assert any(a["name"] == "sandbox_export.xlsx" for a in artifacts), artifacts
            xlsx_art = next(a for a in artifacts if a["name"] == "sandbox_export.xlsx")

            dl_resp = client.get(f"/api/v1/artifacts/{xlsx_art['artifact_uid']}/download", headers=headers)
            assert dl_resp.status_code == 200
            wb = load_workbook(BytesIO(dl_resp.content))
            assert wb["沙箱导出"]["A2"].value == "服务器"
            assert wb["沙箱导出"]["B2"].value == 42

            fp = resolve_artifact_file_path(f"{xlsx_art['artifact_uid']}.xlsx")
            if fp is not None:
                created_artifact_files.append(str(fp))
        finally:
            if sess_uid:
                client.delete(f"/api/v1/sessions/{sess_uid}", headers=headers)
            for uid in created_tools:
                client.delete(f"/api/v1/tools/{uid}", headers=headers)
            for uid in created_agents:
                client.delete(f"/api/v1/agents/{uid}", headers=headers)
            for uid in created_models:
                client.delete(f"/api/v1/llm/models/{uid}", headers=headers)
            for uid in created_providers:
                client.delete(f"/api/v1/llm/providers/{uid}", headers=headers)
            for fp_str in created_artifact_files:
                if os.path.exists(fp_str):
                    os.remove(fp_str)
