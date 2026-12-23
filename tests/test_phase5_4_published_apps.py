# @Time    : 2026-12-23 14:55:00
# @Author  : yangyuexiong
# @File    : test_phase5_4_published_apps.py

"""阶段 5.4（业务轻应用发布门户 Published App Mode）全量端到端测试。

覆盖范围：
1. 从含 y-point.yaml 的技能包自动推导表单 Schema（skill-schema-hint）-> 发布封装私有 Agent+Skill 的工作区轻应用 ->
   普通用户 B 运行时触发必填项/后缀白名单校验拦截 -> 上传合法 CSV 正常流式执行产出 .xlsx 产物 ->
   验证 {{key}} 与未引用字段完整渲染、run_count 递增及跨用户运行记录完全隔离（A 不可见 B 的执行历史）。
2. 轻应用内人机确认闭环：触发 ask_user 暂停（waiting_resume）后通过 /api/v1/apps/{code}/runs 的 resume 恢复完成。
3. 严密 RBAC 安全隔离与短码释放：普通用户不可越权封装他人私有 Agent/Model，不可访问私有或停用应用，
   不可编辑/删除他人工作区应用，删除应用后原 code 可重新复用。
"""

from collections.abc import AsyncIterator
from io import BytesIO
import json
import os
import zipfile

from fastapi.testclient import TestClient
from pydantic_ai import ModelMessage
from pydantic_ai.messages import ModelRequest, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
import shortuuid

from app.main import create_app
from app.runtime.engine import pydantic_runner
from app.runtime.harness.artifact_toolset import resolve_artifact_file_path

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")


def _login(client: TestClient, username: str = "admin", password: str = "admin123") -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['data']['token']}"}


def _create_user(client: TestClient, admin_headers: dict[str, str], prefix: str) -> tuple[str, str]:
    uname = f"{prefix}_{shortuuid.uuid()[:6].lower()}"
    pwd = "UserPass123!"
    resp = client.post(
        "/api/v1/users",
        headers=admin_headers,
        json={"username": uname, "password": pwd, "nickname": f"业务用户-{prefix}", "is_admin": False},
    )
    assert resp.status_code in (200, 201), resp.text
    return uname, pwd


def _create_dummy_model(client: TestClient, headers: dict[str, str], suffix: str) -> tuple[str, str]:
    p_resp = client.post(
        "/api/v1/llm/providers",
        headers=headers,
        json={
            "code": f"app_prov_{suffix}",
            "name": f"轻应用测试供应商 {suffix}",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19997/v1",
            "api_key": "sk-test-app",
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
            "model_code": f"app-gpt-{suffix}",
            "display_name": f"App Test {suffix}",
            "capabilities_json": ["chat", "tool_calling"],
            "supports_tools": True,
            "is_enabled": True,
        },
    )
    assert m_resp.status_code in (200, 201), m_resp.text
    return prov_uid, m_resp.json()["data"]["model_uid"]


def _build_skill_zip_with_schema(skill_code: str) -> bytes:
    yp_yaml = (
        "scripts:\n"
        "  scripts/check.py:\n"
        "    description: 线路台账核查脚本\n"
        "    input_schema:\n"
        "      type: object\n"
        "      required:\n"
        "        - region\n"
        "      properties:\n"
        "        region:\n"
        "          type: string\n"
        "          title: 巡检区域\n"
        "          enum:\n"
        "            - 华东\n"
        "            - 华南\n"
        "        threshold:\n"
        "          type: number\n"
        "          title: 风险阈值\n"
        "          minimum: 1\n"
        "          maximum: 100\n"
        "        strict_mode:\n"
        "          type: boolean\n"
        "          title: 严格核查\n"
    )
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            f"{skill_code}/SKILL.md",
            f"---\nname: 隐患排查测试技能\ncode: {skill_code}\ndescription: 分析上传的 .csv 台账并导出结果表\nversion: 1.0.0\n---\n\n# 隐患排查\n",
        )
        zf.writestr(f"{skill_code}/y-point.yaml", yp_yaml)
        zf.writestr(f"{skill_code}/scripts/check.py", "print('ok')\n")
    return buf.getvalue()


def _parse_sse_events(raw_text: str) -> list[dict]:
    events: list[dict] = []
    for line in raw_text.splitlines():
        if line.startswith("data: "):
            try:
                events.append(json.loads(line[6:]))
            except Exception:
                pass
    return events


def test_publish_skill_schema_hint_form_validation_and_isolated_execution(monkeypatch):
    """5.4: 验证技能自动推导表单、必填与后缀校验、私有资产安全封装供同事运行及个人历史隔离。"""
    suffix = shortuuid.uuid()[:6].lower()
    skill_code = f"app_skl_{suffix}"
    app_code = f"risk-tool-{suffix}"
    captured_user_prompts: list[str] = []
    created_agents: list[str] = []
    created_skills: list[str] = []
    created_models: list[str] = []
    created_providers: list[str] = []
    created_apps: list[str] = []
    created_artifact_files: list[str] = []
    created_sessions: list[tuple[dict[str, str], str]] = []

    def fake_build_model(**_kwargs):
        async def _stream_fn(
            messages: list[ModelMessage],
            _info: AgentInfo,
        ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
            for m in messages:
                if isinstance(m, ModelRequest):
                    for p in m.parts:
                        c = getattr(p, "content", None)
                        if isinstance(c, str) and c.strip():
                            captured_user_prompts.append(c)
            returned = {
                p.tool_call_id: p.content
                for m in messages
                if isinstance(m, ModelRequest)
                for p in m.parts
                if isinstance(p, ToolReturnPart)
            }
            if "tc_app_xlsx" not in returned:
                yield {
                    0: DeltaToolCall(
                        name="save_excel_artifact",
                        json_args=json.dumps(
                            {
                                "name": "轻应用核查结果.xlsx",
                                "sheets": [
                                    {
                                        "name": "排查清单",
                                        "headers": ["区域", "风险等级"],
                                        "rows": [["华东", "低风险"]],
                                    }
                                ],
                            },
                            ensure_ascii=False,
                        ),
                        tool_call_id="tc_app_xlsx",
                    )
                }
                return
            yield "已完成台账排查并导出《轻应用核查结果.xlsx》。"

        return FunctionModel(stream_function=_stream_fn)

    async def noop_close(_model):
        return None

    monkeypatch.setattr(pydantic_runner, "build_pydantic_ai_model", fake_build_model)
    monkeypatch.setattr(pydantic_runner, "close_pydantic_ai_model", noop_close)

    with TestClient(create_app()) as client:
        admin_headers = _login(client)
        u_b, p_b = _create_user(client, admin_headers, "app_biz")
        user_b_headers = _login(client, u_b, p_b)
        try:
            prov_uid, model_uid = _create_dummy_model(client, admin_headers, suffix)
            created_providers.append(prov_uid)
            created_models.append(model_uid)

            # 1) 管理员导入带 y-point.yaml 的技能包，验证自动推导表单字段接口
            sk_resp = client.post(
                "/api/v1/skills/import",
                headers=admin_headers,
                data={"scripts_require_approval": "false"},
                files={"file": (f"{skill_code}.zip", _build_skill_zip_with_schema(skill_code), "application/zip")},
            )
            assert sk_resp.status_code in (200, 201), sk_resp.text
            skill_uid = sk_resp.json()["data"]["skill_uid"]
            created_skills.append(skill_uid)

            hint_resp = client.get(f"/api/v1/apps/skill-schema-hint/{skill_uid}", headers=admin_headers)
            assert hint_resp.status_code == 200, hint_resp.text
            hint_data = hint_resp.json()["data"]
            hint_keys = {f["key"]: f for f in hint_data["suggested_form_schema"]}
            assert "region" in hint_keys and hint_keys["region"]["field_type"] == "select"
            assert hint_keys["region"]["required"] is True
            assert "threshold" in hint_keys and hint_keys["threshold"]["field_type"] == "number"
            assert "strict_mode" in hint_keys and hint_keys["strict_mode"]["field_type"] == "switch"

            # 2) 创建管理员私有 Agent，将其 + Skill 封装发布为 workspace 轻应用
            ag_resp = client.post(
                "/api/v1/agents",
                headers=admin_headers,
                json={
                    "code": f"app_priv_ag_{suffix}",
                    "name": "管理员私有核查专家",
                    "visibility": "private",
                    "model_uid": model_uid,
                    "runtime_settings": {
                        "approval_policy": "never",
                        "enable_planning": False,
                        "enable_subagent_delegation": False,
                        "enable_web_search": False,
                        "enable_code_interpreter": False,
                    },
                },
            )
            assert ag_resp.status_code in (200, 201), ag_resp.text
            priv_ag_uid = ag_resp.json()["data"]["agent_uid"]
            created_agents.append(priv_ag_uid)

            pub_resp = client.post(
                "/api/v1/apps",
                headers=admin_headers,
                json={
                    "code": app_code,
                    "name": "线路隐患台账一键排查",
                    "description": "上传 CSV 台账并选择区域即可产出排查结果 Excel",
                    "category": "doc_audit",
                    "visibility": "workspace",
                    "target_type": "skill",
                    "agent_uid": priv_ag_uid,
                    "skill_uids": [skill_uid],
                    "model_uid": model_uid,
                    "allow_file_upload": True,
                    "require_file_upload": True,
                    "allowed_extensions": [".csv"],
                    "upload_hint": "请上传 .csv 台账文件",
                    "form_schema": [
                        {
                            "key": "region",
                            "label": "巡检区域",
                            "field_type": "select",
                            "required": True,
                            "options": ["华东", "华南"],
                        },
                        {
                            "key": "threshold",
                            "label": "风险阈值",
                            "field_type": "number",
                            "required": False,
                            "min_value": 1,
                            "max_value": 100,
                        },
                    ],
                    "prompt_template": "请针对【{{region}}】区域开展隐患台账排查并导出结果表。",
                },
            )
            assert pub_resp.status_code == 200, pub_resp.text
            app_uid = pub_resp.json()["data"]["app_uid"]
            created_apps.append(app_uid)

            # 3) 普通用户 B 查看轻应用详情（不应泄露底层 prompt_template）
            detail_b = client.get(f"/api/v1/apps/{app_code}", headers=user_b_headers)
            assert detail_b.status_code == 200, detail_b.text
            assert detail_b.json()["data"]["can_manage"] is False
            assert detail_b.json()["data"]["prompt_template"] == ""

            # 4) 校验拦截：未上传必传文件 -> 400
            r_no_file = client.post(
                f"/api/v1/apps/{app_code}/runs",
                headers=user_b_headers,
                json={"inputs": {"region": "华东"}},
            )
            assert r_no_file.status_code == 400

            # 上传不允许的 .txt 文件 -> 400
            bad_att = client.post(
                "/api/v1/attachments",
                headers=user_b_headers,
                files={"file": ("bad.txt", b"hello", "text/plain")},
            ).json()["data"]["attachment_uid"]
            r_bad_ext = client.post(
                f"/api/v1/apps/{app_code}/runs",
                headers=user_b_headers,
                json={"inputs": {"region": "华东"}, "attachment_uids": [bad_att]},
            )
            assert r_bad_ext.status_code == 400

            # 上传合法 .csv 但缺必填项 region -> 400
            csv_att = client.post(
                "/api/v1/attachments",
                headers=user_b_headers,
                files={"file": ("pole_list.csv", "杆号,状态\n12号,正常\n".encode("utf-8"), "text/csv")},
            ).json()["data"]["attachment_uid"]
            r_missing_req = client.post(
                f"/api/v1/apps/{app_code}/runs",
                headers=user_b_headers,
                json={"inputs": {"threshold": 80}, "attachment_uids": [csv_att]},
            )
            assert r_missing_req.status_code == 400

            # 5) 正常提交：封装管理员私有 Agent + Skill 仍可被普通用户 B 安全运行，并产出归属 B 的产物
            r_ok = client.post(
                f"/api/v1/apps/{app_code}/runs",
                headers=user_b_headers,
                json={
                    "inputs": {"region": "华东", "threshold": 85},
                    "extra_note": "优先关注老旧线路",
                    "attachment_uids": [csv_att],
                },
            )
            assert r_ok.status_code == 200, r_ok.text
            sess_b = r_ok.headers["X-Session-Uid"]
            created_sessions.append((user_b_headers, sess_b))
            events = _parse_sse_events(r_ok.text)
            assert any(
                ev.get("type") == "RUN_FINISHED" and (ev.get("result") or {}).get("outcome") == "completed"
                for ev in events
            ), events

            # 验证模板变量 {{region}} 替换与未引用字段 threshold 自动补附
            joined_prompts = "\n".join(captured_user_prompts)
            assert "针对【华东】区域" in joined_prompts
            assert "风险阈值：85" in joined_prompts
            assert "优先关注老旧线路" in joined_prompts

            # 6) 验证 run_count 递增与个人执行记录严格隔离
            refreshed_app = client.get(f"/api/v1/apps/{app_code}", headers=admin_headers).json()["data"]
            assert refreshed_app["run_count"] == 1

            runs_b = client.get(f"/api/v1/apps/{app_code}/my-runs", headers=user_b_headers).json()["data"]
            assert len(runs_b) == 1
            assert runs_b[0]["inputs"]["region"] == "华东"
            assert len(runs_b[0]["artifacts"]) == 1
            art_uid = runs_b[0]["artifacts"][0]["artifact_uid"]
            assert client.get(f"/api/v1/artifacts/{art_uid}/download", headers=user_b_headers).status_code == 200

            fp = resolve_artifact_file_path(f"{art_uid}.xlsx")
            if fp is not None:
                created_artifact_files.append(str(fp))

            # 管理员自己的 my-runs 不应混入普通用户 B 的运行记录
            runs_admin = client.get(f"/api/v1/apps/{app_code}/my-runs", headers=admin_headers).json()["data"]
            assert len(runs_admin) == 0
        finally:
            for hdr, suid in created_sessions:
                client.delete(f"/api/v1/sessions/{suid}", headers=hdr)
            for uid in created_apps:
                client.delete(f"/api/v1/apps/{uid}", headers=admin_headers)
            for uid in created_agents:
                client.delete(f"/api/v1/agents/{uid}", headers=admin_headers)
            for uid in created_skills:
                client.delete(f"/api/v1/skills/{uid}", headers=admin_headers)
            for uid in created_models:
                client.delete(f"/api/v1/llm/models/{uid}", headers=admin_headers)
            for uid in created_providers:
                client.delete(f"/api/v1/llm/providers/{uid}", headers=admin_headers)
            for fp_str in created_artifact_files:
                if os.path.exists(fp_str):
                    os.remove(fp_str)


def test_published_app_ask_user_interrupt_and_resume_flow(monkeypatch):
    """5.4: 验证轻应用运行台触发 ask_user 确认中断后通过 /apps/{code}/runs 的 resume 完整恢复执行。"""
    suffix = shortuuid.uuid()[:6].lower()
    app_code = f"ask-app-{suffix}"
    created_agents: list[str] = []
    created_models: list[str] = []
    created_providers: list[str] = []
    created_apps: list[str] = []
    sess_uid: str | None = None

    def fake_build_model(**_kwargs):
        async def _stream_fn(
            messages: list[ModelMessage],
            _info: AgentInfo,
        ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
            returned = {
                p.tool_call_id: p.content
                for m in messages
                if isinstance(m, ModelRequest)
                for p in m.parts
                if isinstance(p, ToolReturnPart)
            }
            if "tc_app_ask_1" not in returned:
                yield {
                    0: DeltaToolCall(
                        name="ask_user",
                        json_args=json.dumps(
                            {
                                "title": "确认复核策略",
                                "question": "发现 2 条边界项，是否纳入最终报告？",
                                "options": ["全部纳入", "仅保留高危"],
                            },
                            ensure_ascii=False,
                        ),
                        tool_call_id="tc_app_ask_1",
                    )
                }
                return
            yield f"已按你的确认完成生成：{returned['tc_app_ask_1']}"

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

            ag_uid = client.post(
                "/api/v1/agents",
                headers=headers,
                json={
                    "code": f"ask_app_ag_{suffix}",
                    "name": "轻应用交互测试助手",
                    "visibility": "private",
                    "model_uid": model_uid,
                    "runtime_settings": {
                        "enable_planning": False,
                        "enable_subagent_delegation": False,
                        "enable_web_search": False,
                        "enable_code_interpreter": False,
                    },
                },
            ).json()["data"]["agent_uid"]
            created_agents.append(ag_uid)

            app_uid = client.post(
                "/api/v1/apps",
                headers=headers,
                json={
                    "code": app_code,
                    "name": "交互确认测试轻应用",
                    "target_type": "agent",
                    "agent_uid": ag_uid,
                    "model_uid": model_uid,
                    "allow_file_upload": False,
                    "form_schema": [{"key": "topic", "label": "主题", "field_type": "text", "required": True}],
                },
            ).json()["data"]["app_uid"]
            created_apps.append(app_uid)

            resp1 = client.post(
                f"/api/v1/apps/{app_code}/runs",
                headers=headers,
                json={"inputs": {"topic": "年度风险评估"}},
            )
            assert resp1.status_code == 200, resp1.text
            sess_uid = resp1.headers["X-Session-Uid"]
            run_uid = resp1.headers["X-Run-Uid"]
            ev1 = _parse_sse_events(resp1.text)
            assert any(
                ev.get("type") == "RUN_FINISHED" and (ev.get("result") or {}).get("outcome") == "waiting_resume"
                for ev in ev1
            ), ev1

            sess_detail = client.get(f"/api/v1/sessions/{sess_uid}", headers=headers).json()["data"]
            assert len(sess_detail["pending_interrupts"]) == 1
            intr = sess_detail["pending_interrupts"][0]

            resp2 = client.post(
                f"/api/v1/apps/{app_code}/runs",
                headers=headers,
                json={
                    "session_uid": sess_uid,
                    "run_id": run_uid,
                    "resume": [
                        {
                            "interruptId": intr["interrupt_uid"],
                            "toolCallId": intr["tool_call_id"],
                            "status": "resolved",
                            "payload": {"selected_options": ["全部纳入"], "answer_text": "已选择：全部纳入", "skipped": False},
                        }
                    ],
                },
            )
            assert resp2.status_code == 200, resp2.text
            ev2 = _parse_sse_events(resp2.text)
            assert any(
                ev.get("type") == "RUN_FINISHED" and (ev.get("result") or {}).get("outcome") == "completed"
                for ev in ev2
            ), ev2
        finally:
            if sess_uid:
                client.delete(f"/api/v1/sessions/{sess_uid}", headers=headers)
            for uid in created_apps:
                client.delete(f"/api/v1/apps/{uid}", headers=headers)
            for uid in created_agents:
                client.delete(f"/api/v1/agents/{uid}", headers=headers)
            for uid in created_models:
                client.delete(f"/api/v1/llm/models/{uid}", headers=headers)
            for uid in created_providers:
                client.delete(f"/api/v1/llm/providers/{uid}", headers=headers)


def test_published_app_rbac_security_and_code_reuse_after_delete():
    """5.4: 验证越权绑定他人私有资产拦截、私有/停用访问控制、管理权隔离及删除释放短码复用。"""
    suffix = shortuuid.uuid()[:6].lower()
    reusable_code = f"reusable-app-{suffix}"
    created_agents: list[str] = []
    created_apps: list[str] = []

    with TestClient(create_app()) as client:
        admin_headers = _login(client)
        u_b, p_b = _create_user(client, admin_headers, "app_rbac")
        user_b_headers = _login(client, u_b, p_b)
        try:
            # 1) 管理员创建一个私有 Agent；普通用户 B 试图绑定该私有 Agent 发布轻应用必须被 403 拒绝
            models = client.get("/api/v1/llm/models?page=1&page_size=20", headers=admin_headers).json()["data"]["items"]
            default_mdl_uid = models[0]["model_uid"]
            priv_ag_uid = client.post(
                "/api/v1/agents",
                headers=admin_headers,
                json={
                    "code": f"rbac_priv_ag_{suffix}",
                    "name": "管理员机密 Agent",
                    "visibility": "private",
                    "model_uid": default_mdl_uid,
                },
            ).json()["data"]["agent_uid"]
            created_agents.append(priv_ag_uid)

            steal_resp = client.post(
                "/api/v1/apps",
                headers=user_b_headers,
                json={
                    "name": "越权尝试应用",
                    "target_type": "agent",
                    "agent_uid": priv_ag_uid,
                },
            )
            assert steal_resp.status_code == 403

            # 2) 管理员创建 private 轻应用 -> 用户 B 不可访问不可运行（403）
            priv_app_uid = client.post(
                "/api/v1/apps",
                headers=admin_headers,
                json={
                    "code": reusable_code,
                    "name": "内部私有工具",
                    "visibility": "private",
                    "target_type": "agent",
                },
            ).json()["data"]["app_uid"]
            created_apps.append(priv_app_uid)

            assert client.get(f"/api/v1/apps/{reusable_code}", headers=user_b_headers).status_code == 403
            assert client.post(f"/api/v1/apps/{reusable_code}/runs", headers=user_b_headers, json={}).status_code == 403

            # 3) 改为 workspace 但停用 is_enabled=False -> 用户 B 仍被 403 拦截
            upd1 = client.put(
                f"/api/v1/apps/{priv_app_uid}",
                headers=admin_headers,
                json={"visibility": "workspace", "is_enabled": False},
            )
            assert upd1.status_code == 200
            assert client.get(f"/api/v1/apps/{reusable_code}", headers=user_b_headers).status_code == 403

            # 4) 启用后用户 B 可查看但无权编辑或删除（403）
            upd2 = client.put(
                f"/api/v1/apps/{priv_app_uid}",
                headers=admin_headers,
                json={"is_enabled": True},
            )
            assert upd2.status_code == 200
            assert client.get(f"/api/v1/apps/{reusable_code}", headers=user_b_headers).status_code == 200
            assert client.put(f"/api/v1/apps/{priv_app_uid}", headers=user_b_headers, json={"name": "篡改"}).status_code == 403
            assert client.delete(f"/api/v1/apps/{priv_app_uid}", headers=user_b_headers).status_code == 403

            # 5) 管理员删除后，原短码 reusable_code 释放并可重新创建
            del_resp = client.delete(f"/api/v1/apps/{priv_app_uid}", headers=admin_headers)
            assert del_resp.status_code == 200
            created_apps.remove(priv_app_uid)

            recreate_resp = client.post(
                "/api/v1/apps",
                headers=admin_headers,
                json={
                    "code": reusable_code,
                    "name": "重建同名短码轻应用",
                    "visibility": "workspace",
                    "target_type": "agent",
                },
            )
            assert recreate_resp.status_code == 200, recreate_resp.text
            created_apps.append(recreate_resp.json()["data"]["app_uid"])
        finally:
            for uid in created_apps:
                client.delete(f"/api/v1/apps/{uid}", headers=admin_headers)
            for uid in created_agents:
                client.delete(f"/api/v1/agents/{uid}", headers=admin_headers)
