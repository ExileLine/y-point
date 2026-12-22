# @Time    : 2026-12-22 12:15:00
# @Author  : yangyuexiong
# @File    : test_skill_cli_workspace_and_subagent_attachments.py

"""CLI 型多步骤技能沙箱（cli_args / 附件挂载 / 持久化工作区 / 路径重写）与子 Agent 会话附件继承端到端测试。"""

import asyncio
from collections.abc import AsyncIterator
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import tempfile
import zipfile

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from pydantic_ai import ModelMessage
from pydantic_ai.messages import ModelRequest, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
import shortuuid

from app.core.enums import ToolExecutionType
from app.main import create_app
from app.runtime.engine import pydantic_runner
from app.runtime.harness.artifact_toolset import resolve_artifact_file_path
from app.runtime.harness.script_executor import execute_script_tool, resolve_session_sandbox_workdir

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
            "code": f"cli_prov_{suffix}",
            "name": f"CLI测试供应商 {suffix}",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19999/v1",
            "api_key": "sk-test-cli",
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
            "model_code": f"cli-gpt-{suffix}",
            "display_name": f"CLI Test {suffix}",
            "capabilities_json": ["chat", "tool_calling"],
            "supports_tools": True,
            "is_enabled": True,
        },
    )
    assert m_resp.status_code in (200, 201), m_resp.text
    return prov_uid, m_resp.json()["data"]["model_uid"]


def _build_cli_skill_zip(skill_code: str) -> bytes:
    script_py = (
        "import argparse, json, pathlib\n"
        "from openpyxl import Workbook\n"
        "parser = argparse.ArgumentParser()\n"
        "sub = parser.add_subparsers(dest='cmd', required=True)\n"
        "p_ana = sub.add_parser('analyze')\n"
        "p_ana.add_argument('--input-dir', required=True)\n"
        "p_ana.add_argument('--task-dir', required=True)\n"
        "p_fin = sub.add_parser('finalize')\n"
        "p_fin.add_argument('--task-dir', required=True)\n"
        "p_fin.add_argument('--decisions', required=True)\n"
        "p_fin.add_argument('--output-dir', required=True)\n"
        "args = parser.parse_args()\n"
        "task_dir = pathlib.Path(args.task_dir)\n"
        "task_dir.mkdir(parents=True, exist_ok=True)\n"
        "if args.cmd == 'analyze':\n"
        "    files = sorted(p.name for p in pathlib.Path(args.input_dir).iterdir() if p.is_file())\n"
        "    raw_txt = (pathlib.Path(args.input_dir) / files[0]).read_text(encoding='utf-8').strip()\n"
        "    state = {'files': files, 'line_count': len(raw_txt.splitlines()), 'raw': raw_txt}\n"
        "    (task_dir / 'state.json').write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')\n"
        "    print(json.dumps({'status': 'NEED_REVIEW', 'files': files}))\n"
        "elif args.cmd == 'finalize':\n"
        "    state = json.loads((task_dir / 'state.json').read_text(encoding='utf-8'))\n"
        "    decisions = json.loads(pathlib.Path(args.decisions).read_text(encoding='utf-8'))\n"
        "    out_dir = pathlib.Path(args.output_dir)\n"
        "    out_dir.mkdir(parents=True, exist_ok=True)\n"
        "    wb = Workbook()\n"
        "    ws = wb.active\n"
        "    ws.title = '复核结果'\n"
        "    ws.append(['输入文件', '裁决数', '首条结论'])\n"
        "    ws.append([','.join(state['files']), len(decisions), decisions[0]['verdict']])\n"
        "    out_file = out_dir / 'cli_final_result.xlsx'\n"
        "    wb.save(out_file)\n"
        "    print(json.dumps({'published': True, 'output': str(out_file)}))\n"
    )
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            f"{skill_code}/SKILL.md",
            f"---\nname: {skill_code}\ncode: {skill_code}\ndescription: multi-step cli test skill\nversion: 1.0.0\n---\n\n# CLI Skill\n",
        )
        zf.writestr(f"{skill_code}/scripts/run.py", script_py)
    return buf.getvalue()


def test_execute_script_tool_cli_args_path_rewrite_and_workspace_persistence():
    """验证 cli_args、argv 兼容、/mnt/user-data 路径重写、附件输入隔离与跨次持久化工作区。"""
    tmp_work = Path(tempfile.mkdtemp(prefix="yp_cli_wk_"))
    try:
        script_echo = (
            "import argparse, json, os, pathlib\n"
            "p = argparse.ArgumentParser()\n"
            "p.add_argument('cmd')\n"
            "p.add_argument('--input-dir', required=True)\n"
            "p.add_argument('--task-dir', required=True)\n"
            "p.add_argument('--output-dir', required=False, default='')\n"
            "a = p.parse_args()\n"
            "files = sorted(f.name for f in pathlib.Path(a.input_dir).iterdir() if f.is_file())\n"
            "td = pathlib.Path(a.task_dir)\n"
            "td.mkdir(parents=True, exist_ok=True)\n"
            "if a.cmd == 'step1':\n"
            "    (td / 'state.json').write_text(json.dumps({'files': files}), encoding='utf-8')\n"
            "    print(json.dumps({'ok': True, 'files': files, 'uploads_env': os.environ.get('YP_UPLOADS_DIR')}))\n"
            "elif a.cmd == 'step2':\n"
            "    st = json.loads((td / 'state.json').read_text(encoding='utf-8'))\n"
            "    dec = json.loads((td / 'decisions.json').read_text(encoding='utf-8'))\n"
            "    out_p = pathlib.Path(a.output_dir) / 'done.txt'\n"
            "    out_p.write_text(f\"{st['files'][0]}:{dec['v']}\", encoding='utf-8')\n"
            "    print(json.dumps({'ok': True, 'verdict': dec['v']}))\n"
        )

        # 1. 第 1 次执行：使用 /mnt/user-data 占位路径 + input_files；验证 uploads 不混入 output_files，且 state.json 持久化
        res1 = asyncio.run(
            execute_script_tool(
                execution_type=ToolExecutionType.PYTHON_SCRIPT,
                script_content=script_echo,
                arguments={},
                cli_args=[
                    "step1",
                    "--input-dir=/mnt/user-data/uploads",
                    "--task-dir",
                    "/mnt/user-data/workspace/_tmp/pole",
                ],
                input_files=[{"filename": "原始输入表.txt", "raw_bytes": b"row1\nrow2"}],
                work_dir=tmp_work,
                timeout_seconds=15,
                sandbox_mode="subprocess",
                bypass_quota=True,
                record_audit=False,
            )
        )
        assert res1.ok is True, res1.error_message
        parsed1 = json.loads(res1.stdout)
        assert parsed1["files"] == ["原始输入表.txt"]
        assert parsed1["uploads_env"]
        # input_files 和 _tmp 下的中间 state.json 都不得被误收集为交付产物
        assert res1.output_files == []
        assert (tmp_work / "_tmp" / "pole" / "state.json").is_file()

        # 2. 第 2 次执行：兼容 arguments.argv 传参 + workspace_files 写入 + $YP_OUTPUT_DIR 自动收集
        res2 = asyncio.run(
            execute_script_tool(
                execution_type=ToolExecutionType.PYTHON_SCRIPT,
                script_content=script_echo,
                arguments={
                    "argv": [
                        "step2",
                        "--input-dir",
                        "$YP_UPLOADS_DIR",
                        "--task-dir",
                        "$YP_WORK_DIR/_tmp/pole",
                        "--output-dir",
                        "/mnt/user-data/outputs",
                    ]
                },
                input_files=[{"filename": "原始输入表.txt", "raw_bytes": b"row1\nrow2"}],
                work_dir=tmp_work,
                workspace_files={"_tmp/pole/decisions.json": json.dumps({"v": "confirmed"})},
                timeout_seconds=15,
                sandbox_mode="subprocess",
                bypass_quota=True,
                record_audit=False,
            )
        )
        assert res2.ok is True, res2.error_message
        assert len(res2.output_files) == 1
        assert res2.output_files[0]["name"] == "done.txt"
        assert res2.output_files[0]["raw_bytes"] == "原始输入表.txt:confirmed".encode("utf-8")

        # 3. 路径穿越应被拒绝
        res_bad = asyncio.run(
            execute_script_tool(
                execution_type=ToolExecutionType.PYTHON_SCRIPT,
                script_content="print('x')",
                arguments={},
                work_dir=tmp_work,
                workspace_files={"../escape.json": "{}"},
                sandbox_mode="subprocess",
                bypass_quota=True,
                record_audit=False,
            )
        )
        assert res_bad.ok is False
        assert res_bad.rejected is True
    finally:
        shutil.rmtree(tmp_work, ignore_errors=True)


def test_multistep_cli_skill_e2e_via_ag_ui(monkeypatch):
    """验证多步骤 argparse CLI Skill（挂载上传附件 -> workspace_files -> 导出 .xlsx 产物）完整对话端到端闭环。"""
    suffix = shortuuid.uuid()[:6].lower()
    skill_code = f"cli_risk_{suffix}"
    created_agents: list[str] = []
    created_skills: list[str] = []
    created_models: list[str] = []
    created_providers: list[str] = []
    created_artifact_files: list[str] = []
    sess_uid: str | None = None

    def fake_build_model(**kwargs):
        async def _stream_fn(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
            returned = {
                p.tool_call_id: p.content
                for m in messages
                if isinstance(m, ModelRequest)
                for p in m.parts
                if isinstance(p, ToolReturnPart)
            }
            if "tc_load" not in returned:
                yield {
                    0: DeltaToolCall(
                        name="load_skill",
                        json_args=json.dumps({"skill_code": skill_code}),
                        tool_call_id="tc_load",
                    )
                }
                return
            if "tc_analyze" not in returned:
                yield {
                    0: DeltaToolCall(
                        name="run_skill_script",
                        json_args=json.dumps(
                            {
                                "skill_code": skill_code,
                                "script_path": "scripts/run.py",
                                "cli_args": [
                                    "analyze",
                                    "--input-dir",
                                    "/mnt/user-data/uploads",
                                    "--task-dir",
                                    "/mnt/user-data/workspace/_tmp/pole_risk",
                                ],
                            },
                            ensure_ascii=False,
                        ),
                        tool_call_id="tc_analyze",
                    )
                }
                return
            if "tc_finalize" not in returned:
                yield {
                    0: DeltaToolCall(
                        name="run_skill_script",
                        json_args=json.dumps(
                            {
                                "skill_code": skill_code,
                                "script_path": "scripts/run.py",
                                "cli_args": [
                                    "finalize",
                                    "--task-dir",
                                    "/mnt/user-data/workspace/_tmp/pole_risk",
                                    "--decisions",
                                    "/mnt/user-data/workspace/_tmp/pole_risk/decisions.json",
                                    "--output-dir",
                                    "/mnt/user-data/outputs",
                                ],
                                "workspace_files": {
                                    "_tmp/pole_risk/decisions.json": json.dumps(
                                        [{"id": "S001", "verdict": "suspect"}], ensure_ascii=False
                                    )
                                },
                            },
                            ensure_ascii=False,
                        ),
                        tool_call_id="tc_finalize",
                    )
                }
                return
            yield "多步 CLI 技能已完成分析与 Excel 交付。"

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

            sk_zip = _build_cli_skill_zip(skill_code)
            sk_resp = client.post(
                "/api/v1/skills/import",
                headers=headers,
                data={"scripts_require_approval": "false"},
                files={"file": (f"{skill_code}.zip", sk_zip, "application/zip")},
            )
            assert sk_resp.status_code in (200, 201), sk_resp.text
            skill_uid = sk_resp.json()["data"]["skill_uid"]
            created_skills.append(skill_uid)

            ag_resp = client.post(
                "/api/v1/agents",
                headers=headers,
                json={
                    "code": f"cli_ag_{suffix}",
                    "name": "CLI 技能测试助手",
                    "visibility": "private",
                    "model_uid": model_uid,
                    "runtime_settings": {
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
                json={"default_agent_uid": ag_uid, "title": "CLI多步技能测试会话"},
            ).json()["data"]["session_uid"]

            att_resp = client.post(
                "/api/v1/attachments",
                headers=headers,
                data={"session_uid": sess_uid},
                files={"file": ("计划明细_20261208.csv", "线路,杆号\n10kV甲线,12号杆\n".encode("utf-8"), "text/csv")},
            )
            assert att_resp.status_code in (200, 201), att_resp.text
            att_uid = att_resp.json()["data"]["attachment_uid"]

            run_resp = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_uid,
                    "messages": [{"role": "user", "content": "请按技能完成分析"}],
                    "forwardedProps": {
                        "agent_uid": ag_uid,
                        "model_uid": model_uid,
                        "extra_skill_uids": [skill_uid],
                        "attachment_uids": [att_uid],
                    },
                },
            )
            assert run_resp.status_code == 200, run_resp.text
            run_uid = run_resp.headers["X-Run-Uid"]

            tree = client.get(f"/api/v1/runs/{run_uid}/tree", headers=headers).json()["data"]
            artifacts = tree.get("artifacts") or []
            xlsx_art = next((a for a in artifacts if a["name"] == "cli_final_result.xlsx"), None)
            assert xlsx_art is not None, f"artifacts={artifacts} runs={tree.get('runs')} sse={run_resp.text[:1500]}"

            dl = client.get(f"/api/v1/artifacts/{xlsx_art['artifact_uid']}/download", headers=headers)
            assert dl.status_code == 200
            wb = load_workbook(BytesIO(dl.content))
            assert wb["复核结果"]["A2"].value == "计划明细_20261208.csv"
            assert wb["复核结果"]["B2"].value == 1
            assert wb["复核结果"]["C2"].value == "suspect"

            fp = resolve_artifact_file_path(f"{xlsx_art['artifact_uid']}.xlsx")
            if fp is not None:
                created_artifact_files.append(str(fp))
        finally:
            if sess_uid:
                wk = resolve_session_sandbox_workdir(sess_uid)
                if wk and wk.exists():
                    shutil.rmtree(wk, ignore_errors=True)
                client.delete(f"/api/v1/sessions/{sess_uid}", headers=headers)
            for uid in created_agents:
                client.delete(f"/api/v1/agents/{uid}", headers=headers)
            for uid in created_skills:
                client.delete(f"/api/v1/skills/{uid}", headers=headers)
            for uid in created_models:
                client.delete(f"/api/v1/llm/models/{uid}", headers=headers)
            for uid in created_providers:
                client.delete(f"/api/v1/llm/providers/{uid}", headers=headers)
            for fp_str in created_artifact_files:
                if os.path.exists(fp_str):
                    os.remove(fp_str)


def test_subagent_inherits_session_file_attachments(monkeypatch):
    """验证主 Agent 委派子 Agent 时，子 Agent 自动继承会话文件附件读取工具（read_attachment_section）。"""
    suffix = shortuuid.uuid()[:6].lower()
    child_code = f"sub_att_{suffix}"
    created_agents: list[str] = []
    created_models: list[str] = []
    created_providers: list[str] = []
    child_seen_tools: list[str] = []
    child_read_payloads: list[str] = []
    sess_uid: str | None = None
    att_uid_holder: list[str] = []

    def fake_build_model(**kwargs):
        async def _stream_fn(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
            tool_names = {t.name for t in (info.function_tools or [])}
            returned = {
                p.tool_call_id: p.content
                for m in messages
                if isinstance(m, ModelRequest)
                for p in m.parts
                if isinstance(p, ToolReturnPart)
            }
            if "delegate_subagent" in tool_names:
                if "tc_del" not in returned:
                    yield {
                        0: DeltaToolCall(
                            name="delegate_subagent",
                            json_args=json.dumps({"agent_code": child_code, "task": "请读取附件核心内容"}, ensure_ascii=False),
                            tool_call_id="tc_del",
                        )
                    }
                    return
                yield f"主 Agent 已收到子 Agent 回复：{returned['tc_del']}"
                return

            child_seen_tools[:] = sorted(tool_names)
            if "tc_read_att" not in returned:
                yield {
                    0: DeltaToolCall(
                        name="read_attachment_section",
                        json_args=json.dumps({"attachment_uid": att_uid_holder[0], "start_char": 0, "max_chars": 500}),
                        tool_call_id="tc_read_att",
                    )
                }
                return
            child_read_payloads.append(str(returned["tc_read_att"]))
            yield f"子 Agent 成功读取附件：{returned['tc_read_att']}"

        return FunctionModel(stream_function=_stream_fn)

    async def noop_close(_model):
        return None

    monkeypatch.setattr(pydantic_runner, "build_pydantic_ai_model", fake_build_model)
    monkeypatch.setattr(pydantic_runner, "close_pydantic_ai_model", noop_close)

    with TestClient(create_app()) as client:
        headers = _login(client)
        try:
            prov_uid, model_uid = _create_dummy_model(client, headers, f"sa_{suffix}")
            created_providers.append(prov_uid)
            created_models.append(model_uid)

            child_ag = client.post(
                "/api/v1/agents",
                headers=headers,
                json={
                    "code": child_code,
                    "name": "附件读取测试子 Agent",
                    "visibility": "private",
                    "model_uid": model_uid,
                    "runtime_settings": {
                        "enable_planning": False,
                        "enable_subagent_delegation": False,
                        "enable_web_search": False,
                    },
                },
            )
            assert child_ag.status_code in (200, 201), child_ag.text
            child_uid = child_ag.json()["data"]["agent_uid"]
            created_agents.append(child_uid)

            parent_ag = client.post(
                "/api/v1/agents",
                headers=headers,
                json={
                    "code": f"par_att_{suffix}",
                    "name": "附件读取测试主 Agent",
                    "visibility": "private",
                    "model_uid": model_uid,
                    "runtime_settings": {
                        "enable_planning": False,
                        "enable_subagent_delegation": True,
                        "enable_web_search": False,
                    },
                },
            )
            assert parent_ag.status_code in (200, 201), parent_ag.text
            parent_uid = parent_ag.json()["data"]["agent_uid"]
            created_agents.append(parent_uid)

            sess_uid = client.post(
                "/api/v1/sessions",
                headers=headers,
                json={"default_agent_uid": parent_uid, "title": "子Agent附件继承测试"},
            ).json()["data"]["session_uid"]

            att_resp = client.post(
                "/api/v1/attachments",
                headers=headers,
                data={"session_uid": sess_uid},
                files={"file": ("subagent_doc.txt", "SECRET_LINE_POLE_42: 云南临沧10kV线路登杆检修".encode("utf-8"), "text/plain")},
            )
            assert att_resp.status_code in (200, 201), att_resp.text
            att_uid = att_resp.json()["data"]["attachment_uid"]
            att_uid_holder.append(att_uid)

            run_resp = client.post(
                "/api/v1/ag-ui/runs",
                headers=headers,
                json={
                    "threadId": sess_uid,
                    "messages": [{"role": "user", "content": "请委派子 Agent 读取刚上传的附件"}],
                    "forwardedProps": {
                        "agent_uid": parent_uid,
                        "model_uid": model_uid,
                        "extra_subagent_uids": [child_uid],
                        "attachment_uids": [att_uid],
                    },
                },
            )
            assert run_resp.status_code == 200, run_resp.text
            assert "read_attachment_section" in child_seen_tools, f"seen={child_seen_tools} sse={run_resp.text[:1500]}"
            assert "get_attachment_outline" in child_seen_tools
            assert child_read_payloads and "SECRET_LINE_POLE_42" in child_read_payloads[0]
        finally:
            if sess_uid:
                client.delete(f"/api/v1/sessions/{sess_uid}", headers=headers)
            for uid in created_agents:
                client.delete(f"/api/v1/agents/{uid}", headers=headers)
            for uid in created_models:
                client.delete(f"/api/v1/llm/models/{uid}", headers=headers)
            for uid in created_providers:
                client.delete(f"/api/v1/llm/providers/{uid}", headers=headers)
