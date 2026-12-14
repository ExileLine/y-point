# @Time    : 2026-12-14 10:35:00
# @Author  : yangyuexiong
# @File    : test_security_hardening.py

import asyncio
from pathlib import Path
from types import SimpleNamespace
import uuid

from fastapi.testclient import TestClient
import pytest

from app.core.config import BaseConfig, get_config
from app.core.custom_exception import CustomException
from app.core.enums import ArtifactKind, ToolExecutionType
from app.main import create_app
from app.runtime.harness import sandbox_governance
from app.runtime.harness.external_toolsets import build_mcp_transport
from app.runtime.harness.script_executor import OpenSandboxScriptExecutor, execute_script_tool
from app.services.resources.skill_package_service import render_skill_docx_template


def _login_headers(client: TestClient) -> dict[str, str]:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "admin123"},
    )
    assert resp.status_code == 200
    token = resp.json()["data"]["token"]
    return {"Authorization": f"Bearer {token}"}


def test_sandbox_downgrade_blocked_and_fail_closed_allowlist(monkeypatch):
    """验证 OpenSandbox 模式下禁止降级为 subprocess，且镜像白名单为空时 fail-closed。"""
    conf = get_config()
    sandbox_governance.reset_governance_state_for_tests()

    monkeypatch.setattr(conf, "SCRIPT_SANDBOX_MODE", "opensandbox")
    monkeypatch.setattr(conf, "SANDBOX_ALLOW_FALLBACK_TO_SUBPROCESS", False)

    res = asyncio.run(
        execute_script_tool(
            execution_type=ToolExecutionType.PYTHON_SCRIPT,
            script_content="print('escaped')",
            arguments={},
            sandbox_mode="subprocess",
            owner_id=1,
            source_type="tool_test",
            target_name="downgrade_attempt",
            record_audit=False,
        )
    )
    assert res.ok is False
    assert res.rejected is True
    assert res.reject_reason == "sandbox_downgrade_blocked"

    bad_mode = asyncio.run(
        execute_script_tool(
            execution_type=ToolExecutionType.PYTHON_SCRIPT,
            script_content="print('bad')",
            arguments={},
            sandbox_mode="arbitrary_mode",
            owner_id=1,
            source_type="tool_test",
            target_name="bad_mode_attempt",
            record_audit=False,
        )
    )
    assert bad_mode.ok is False
    assert bad_mode.rejected is True
    assert bad_mode.reject_reason == "invalid_sandbox_mode"

    assert sandbox_governance.is_sandbox_image_allowed("python:3.12-slim", allowed_patterns=[]) is False


def test_opensandbox_script_path_quoting_traversal_and_env_filtering(tmp_path: Path):
    """验证 OpenSandbox 脚本路径安全引用、路径穿越拦截与危险环境变量过滤。"""
    skill_dir = tmp_path / "skill_pkg"
    (skill_dir / "scripts").mkdir(parents=True)
    weird_script = skill_dir / "scripts" / "check;id;.py"
    weird_script.write_text("print('ok')\n", encoding="utf-8")

    captured_cmds: list[str] = []

    class _FakeFiles:
        async def write_files(self, entries):
            return None

    class _FakeCommands:
        async def run(self, cmd: str):
            captured_cmds.append(cmd)
            return SimpleNamespace(
                exit_code=0,
                logs=SimpleNamespace(stdout=[SimpleNamespace(text="ok")], stderr=[]),
            )

    class _FakeSandbox:
        files = _FakeFiles()
        commands = _FakeCommands()

        async def kill(self):
            return None

        async def close(self):
            return None

    async def _factory(**kwargs):
        return _FakeSandbox()

    executor = OpenSandboxScriptExecutor()

    # 1. 包含空格与分号的脚本文件名必须被 shlex.quote 安全包裹，且屏蔽危险环境变量
    res_ok = asyncio.run(
        executor.execute(
            execution_type=ToolExecutionType.PYTHON_SCRIPT,
            script_content="print('ok')",
            arguments={"k": "v"},
            timeout_seconds=10,
            allowed_env={
                "SAFE_FLAG": "yes",
                "PATH": "/evil",
                "PYTHONPATH": "/evil",
                "LD_PRELOAD": "/evil.so",
                "YP_SECRET_TOKEN": "hidden",
            },
            sandbox_factory=_factory,
            skill_dir=skill_dir,
            script_rel_path="scripts/check;id;.py",
        )
    )
    assert res_ok.ok is True
    assert len(captured_cmds) == 1
    cmd = captured_cmds[0]
    assert "'/tmp/yp_skill/scripts/check;id;.py'" in cmd
    assert "SAFE_FLAG='yes'" in cmd
    assert "PATH='/evil'" not in cmd
    assert "PYTHONPATH='/evil'" not in cmd
    assert "LD_PRELOAD='/evil.so'" not in cmd
    assert "YP_SECRET_TOKEN" not in cmd

    # 2. 路径穿越必须被拒绝且不触发任何命令执行
    res_trav = asyncio.run(
        executor.execute(
            execution_type=ToolExecutionType.PYTHON_SCRIPT,
            script_content="print('ok')",
            arguments={},
            timeout_seconds=10,
            sandbox_factory=_factory,
            skill_dir=skill_dir,
            script_rel_path="../../etc/passwd",
        )
    )
    assert res_trav.ok is False
    assert res_trav.rejected is True
    assert res_trav.reject_reason == "invalid_script_path"
    assert len(captured_cmds) == 1


def test_mcp_stdio_disabled_by_default_and_allowlist_enforced(monkeypatch):
    """验证 stdio MCP 默认禁用，显式启用后仍强校验可执行命令白名单。"""
    conf = get_config()
    monkeypatch.setattr(conf, "MCP_STDIO_ENABLED", False)

    with pytest.raises(ValueError, match="默认禁用 stdio"):
        build_mcp_transport({"transport_type": "stdio", "command_json": {"command": "uvx", "args": []}}, {})

    with TestClient(create_app()) as client:
        headers = _login_headers(client)
        code = f"mcp_stdio_{uuid.uuid4().hex[:6]}"
        resp = client.post(
            "/api/v1/mcp-servers",
            headers=headers,
            json={
                "code": code,
                "name": "本地进程测试",
                "transport_type": "stdio",
                "command_json": {"command": "python3", "args": ["-c", "print(1)"]},
                "auth_type": "none",
            },
        )
        assert resp.status_code == 400
        assert "默认禁用 stdio" in resp.text

    monkeypatch.setattr(conf, "MCP_STDIO_ENABLED", True)
    monkeypatch.setattr(conf, "MCP_STDIO_ALLOWED_COMMANDS", ["uvx", "npx"])

    with pytest.raises(ValueError, match="不在允许白名单内"):
        build_mcp_transport({"transport_type": "stdio", "command_json": {"command": "python3", "args": []}}, {})

    with pytest.raises(ValueError, match="禁止直接以 shell"):
        build_mcp_transport({"transport_type": "stdio", "command_json": {"command": "/bin/bash", "args": []}}, {})

    transport = build_mcp_transport(
        {"transport_type": "stdio", "command_json": {"command": "uvx", "args": ["mcp-server-fetch"]}},
        {},
    )
    assert transport is not None


def test_docx_template_ssti_blocked_by_jinja_sandbox(monkeypatch, tmp_path: Path):
    """验证 Word 模板渲染使用沙箱 Jinja2 环境，阻断 SSTI 属性逃逸。"""
    from docx import Document

    from app.services.resources import skill_package_service as sps

    pkg_dir = tmp_path / "sk_ssti"
    tpl_dir = pkg_dir / "assets" / "templates"
    tpl_dir.mkdir(parents=True)

    evil_docx = tpl_dir / "evil.docx"
    doc = Document()
    doc.add_paragraph('{{ "".__class__.__mro__[1].__subclasses__() }}')
    doc.save(str(evil_docx))

    safe_docx = tpl_dir / "safe.docx"
    doc_ok = Document()
    doc_ok.add_paragraph("Hello {{ title }}")
    doc_ok.save(str(safe_docx))

    monkeypatch.setattr(sps, "resolve_skill_package_dir", lambda uri: pkg_dir)

    with pytest.raises(CustomException) as exc_info:
        render_skill_docx_template(
            package_uri="skills/sk_ssti",
            template_path="assets/templates/evil.docx",
            fields={"title": "test"},
        )
    assert exc_info.value.status_code == 400
    assert "不安全表达式" in exc_info.value.detail

    rendered = render_skill_docx_template(
        package_uri="skills/sk_ssti",
        template_path="assets/templates/safe.docx",
        fields={"title": "Y-Point"},
    )
    assert len(rendered) > 100


def test_inline_content_csp_and_attachment_disposition_for_html():
    """验证 HTML 附件/产物强制 attachment + CSP sandbox，且 .txt 伪造 text/html MIME 被归一化为 text/plain。"""
    from app.runtime.harness.artifact_toolset import create_run_artifact

    with TestClient(create_app()) as client:
        headers = _login_headers(client)

        # 1. 上传 .txt 伪造 text/html MIME -> 应被按扩展名归一化为 text/plain
        r_txt = client.post(
            "/api/v1/attachments",
            headers=headers,
            files={"file": ("note.txt", b"<b>not html</b>", "text/html")},
        )
        assert r_txt.status_code == 201, r_txt.text
        att_txt = r_txt.json()["data"]
        assert att_txt["mime_type"] == "text/plain"

        # 2. 上传 .html 附件 -> /content 必须强制 attachment + CSP sandbox + nosniff
        r_html = client.post(
            "/api/v1/attachments",
            headers=headers,
            files={"file": ("page.html", b"<html><script>alert(1)</script></html>", "text/html")},
        )
        assert r_html.status_code == 201, r_html.text
        att_html = r_html.json()["data"]
        c_resp = client.get(f"/api/v1/attachments/{att_html['attachment_uid']}/content", headers=headers)
        assert c_resp.status_code == 200
        assert c_resp.headers["content-disposition"].lower().startswith("attachment;")
        assert "sandbox" in c_resp.headers.get("content-security-policy", "").lower()
        assert c_resp.headers.get("x-content-type-options", "").lower() == "nosniff"

        # 3. HTML INLINE_DB 产物下载必须强制 attachment + CSP sandbox
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "CSP 安全测试"}).json()["data"]["session_uid"]
        art = asyncio.run(
            create_run_artifact(
                session_uid=sess_uid,
                root_run_uid=f"run_csp_{sess_uid[-6:]}",
                run_uid=f"run_csp_{sess_uid[-6:]}",
                name="preview.html",
                content_text="<html><body><script>alert(1)</script></body></html>",
                kind=ArtifactKind.HTML,
                mime_type="text/html; charset=utf-8",
            )
        )
        a_resp = client.get(f"/api/v1/artifacts/{art['artifact_uid']}/download", headers=headers)
        assert a_resp.status_code == 200
        assert a_resp.headers["content-disposition"].lower().startswith("attachment;")
        assert "sandbox" in a_resp.headers.get("content-security-policy", "").lower()
        assert a_resp.headers.get("x-content-type-options", "").lower() == "nosniff"


def test_dev_seed_default_false_and_cookie_secure_flag(monkeypatch):
    """验证 DEV_SEED_ENABLED 默认为 False，且登录 Cookie 按 HTTPS/反代协议智能下发 Secure。"""
    assert BaseConfig.model_fields["DEV_SEED_ENABLED"].default is False

    conf = get_config()
    monkeypatch.setattr(conf, "AUTH_COOKIE_SECURE", False)

    with TestClient(create_app()) as client:
        plain_resp = client.post(
            "/api/v1/auth/login",
            json={"username": "admin", "password": "admin123"},
        )
        assert plain_resp.status_code == 200
        assert "; secure" not in plain_resp.headers.get("set-cookie", "").lower()

        https_resp = client.post(
            "/api/v1/auth/login",
            headers={"X-Forwarded-Proto": "https"},
            json={"username": "admin", "password": "admin123"},
        )
        assert https_resp.status_code == 200
        assert "secure" in https_resp.headers.get("set-cookie", "").lower()
