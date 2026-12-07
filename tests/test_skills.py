# -*- coding: utf-8 -*-
# @Time    : 2026-11-02 10:33:31
# @Author  : yangyuexiong
# @File    : test_skills.py

"""验证 Skill ZIP 边界、跨用户授权和运行版本固定。"""

import asyncio
import io
import stat
import zipfile
from pathlib import Path

import httpx
import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.password import hash_password
from app.db.session import get_db_session
from app.main import app
from app.models.identity.admin import Admin
from app.models.base import Base
from app.models.skills.skill import AgentSkill, RunSkill
from app.models.models.model_catalog import ModelCatalog
from app.models.models.provider_connection import ProviderConnection
from app.services.skills import skill_packages
from app.services.skills.skill_packages import MAX_RESOURCE_BYTES, unpack_package
from app.services.skills.skills import export_zip, load_run_skill_files, snapshot_run_skills
from app.services.runs.runtime_adapter import DeepAgentsRuntimeAdapter, RuntimeRunConfig
from deepagents.backends.utils import create_file_data


def skill_text(name: str, body: str = "步骤") -> str:
    """构造标准 Skill 说明文件。"""
    return f"---\nname: {name}\ndescription: 测试说明\n---\n\n# {body}\n"


async def create_skill_draft(client: httpx.AsyncClient, name: str, headers: dict | None = None) -> int:
    """通过文件包入口创建待发布的 Skill。"""
    response = await client.post(
        "/api/v1/skills/packages",
        headers=headers,
        json={"name": name, "description": "测试说明"},
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]["id"]


async def save_and_publish_skill(client: httpx.AsyncClient, skill_id: int, changes: dict, headers: dict | None = None) -> dict:
    """取得草稿修订号，保存修改后发布不可变版本。"""
    prefix = f"/api/v1/skills/{skill_id}/draft"
    draft = await client.post(prefix, headers=headers, json={})
    assert draft.status_code == 200, draft.text
    update = await client.put(
        prefix,
        headers=headers,
        json={"expected_revision": draft.json()["data"]["revision"], **changes},
    )
    assert update.status_code == 200, update.text
    result = await client.post(
        prefix + "/publish",
        headers=headers,
        json={"expected_revision": update.json()["data"]["revision"]},
    )
    assert result.status_code == 201, result.text
    detail = await client.get(f"/api/v1/skills/{skill_id}", headers=headers)
    assert detail.status_code == 200, detail.text
    return detail.json()["data"]


class SkillModel(FakeMessagesListChatModel):
    """允许 DeepAgents 绑定文件读取工具的假模型。"""

    def bind_tools(self, tools, *, tool_choice=None, **kwargs):
        """让测试直接返回预先设置的工具调用。"""
        return self


def test_runtime_adapter_loads_skill_on_demand() -> None:
    """正式适配器注册元数据并允许模型按需读取关联文件。"""

    async def exercise() -> None:
        """执行一轮模型读取 Skill 文件的真实图。"""
        path = "/skills/sample/SKILL.md"
        model = SkillModel(
            responses=[
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "read_file",
                            "args": {
                                "file_path": path,
                            },
                            "id": "skill-read",
                        },
                    ],
                ),
                AIMessage(content="done"),
            ],
        )
        config = RuntimeRunConfig("run", 1, "skill-runtime", None, (), recursion_limit=512, attachment_context_max_bytes=20 * 1024 * 1024)
        runtime = DeepAgentsRuntimeAdapter(
            config,
            model=model,
            tools=[],
            interrupt_on={},
            checkpointer=InMemorySaver(),
            middleware=[],
            skill_files={
                path: skill_text("sample"),
            },
        )
        async for _ in runtime.events(
            {
                "messages": [
                    {
                        "role": "user",
                        "content": "use sample",
                    },
                ],
                "files": {
                    path: create_file_data(skill_text("sample")),
                },
                "skills_metadata": None,
            },
        ):
            pass
        state = await runtime.state()
        assert [item["name"] for item in state.values["skills_metadata"]] == ["sample"]
        assert any(isinstance(item, ToolMessage) and "测试说明" in str(item.content) for item in state.values["messages"])

    asyncio.run(exercise())


def test_zip_rejects_unsafe_entries() -> None:
    """拒绝路径穿越、软链接、重复名称和超限解压量。"""
    for entry in ("../outside", "/outside", "folder/../outside", "folder\\outside"):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("SKILL.md", skill_text("safe"))
            archive.writestr(entry, "secret")
        with pytest.raises(ValueError):
            unpack_package(output.getvalue())
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("SKILL.md", skill_text("safe"))
        archive.writestr("../outside/", "")
    with pytest.raises(ValueError):
        unpack_package(output.getvalue())
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("SKILL.md", skill_text("safe"))
        linked = zipfile.ZipInfo("linked")
        linked.create_system = 3
        linked.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(linked, "../outside")
    with pytest.raises(ValueError):
        unpack_package(output.getvalue())
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("SKILL.md", skill_text("safe"))
        archive.writestr("huge.txt", "x" * (MAX_RESOURCE_BYTES + 1))
    with pytest.raises(ValueError):
        unpack_package(output.getvalue())


def test_skill_api_and_run_authorization(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """私有 Skill 不可跨用户关联；公开版本固定并在撤权后拒绝运行加载。"""

    async def exercise() -> None:
        """使用隔离业务库与真实 HTTP 接口完成授权链。"""
        monkeypatch.setattr(skill_packages, "artifact_root", lambda: tmp_path / "resources")
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'skills.db'}")
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            async with sessions.begin() as db:
                db.add_all(
                    [
                        Admin(id=101, username="skill-a", password=hash_password("StrongPassword123"), role="user", status=1, is_deleted=0),
                        Admin(id=102, username="skill-b", password=hash_password("StrongPassword123"), role="user", status=1, is_deleted=0),
                        ProviderConnection(
                            id=201,
                            name="skill-provider",
                            name_key="skill-provider",
                            kind="ollama",
                            base_url="http://localhost:11434/v1",
                            creator_id=101,
                            status=1,
                            is_deleted=0,
                        ),
                        ModelCatalog(
                            id=202,
                            provider_id=201,
                            external_id="verified",
                            display_name="Verified",
                            capabilities=["text"],
                            verified_capabilities=["text"],
                            capabilities_verified=True,
                            context_window=8192,
                            creator_id=101,
                            status=1,
                            is_deleted=0,
                        ),
                    ],
                )

            async def session_override():
                """将请求数据库切换到测试库。"""
                async with sessions() as db:
                    yield db

            app.dependency_overrides[get_db_session] = session_override
            try:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:

                    async def auth(name: str) -> dict[str, str]:
                        """登录测试用户并返回授权头。"""
                        result = await client.post(
                            "/api/v1/auth/login",
                            json={
                                "identifier": name,
                                "password": "StrongPassword123",
                            },
                        )
                        assert result.status_code == 200
                        return {
                            "Authorization": f"Bearer {result.json()['data']['access_token']}",
                        }

                    alice, bob = await auth("skill-a"), await auth("skill-b")
                    skill_id = await create_skill_draft(client, "shared", alice)
                    await save_and_publish_skill(client, skill_id, {"files": {"SKILL.md": skill_text("shared")}}, alice)
                    assert (await client.get("/api/v1/skills", headers=bob)).json()["data"] == []
                    assert (await client.get(f"/api/v1/skills/{skill_id}", headers=bob)).status_code == 404
                    async with sessions.begin() as db:
                        db.add(AgentSkill(agent_id=300, skill_id=skill_id, skill_version=1))
                        with pytest.raises(Exception):
                            await snapshot_run_skills(db, "run-private", 300, 102)
                    updated = await save_and_publish_skill(
                        client,
                        skill_id,
                        {"visibility": "public", "files": {"SKILL.md": skill_text("shared", "新版")}},
                        alice,
                    )
                    assert updated["current_version"] == 2
                    assert (await client.get("/api/v1/skills", headers=bob)).json()["data"][0]["name"] == "shared"
                    prefix = f"/api/v1/skills/{skill_id}/draft"
                    draft = (await client.post(prefix, headers=alice, json={})).json()["data"]
                    imported = await client.post(
                        prefix + "/import",
                        headers=alice,
                        data={"expected_revision": draft["revision"]},
                        files={"file": ("shared.zip", export_zip({"SKILL.md": skill_text("shared", "导入版")}), "application/zip")},
                    )
                    assert imported.status_code == 200, imported.text
                    published = await client.post(
                        prefix + "/publish", headers=alice, json={"expected_revision": imported.json()["data"]["revision"]},
                    )
                    assert published.status_code == 201, published.text
                    assert published.json()["data"]["current_version"] == 3
                    assert published.json()["data"]["visibility"] == "public"
                    created_agent = await client.post(
                        "/api/v1/agents",
                        headers=bob,
                        json={
                            "name": "Skill Agent",
                            "default_model_id": 202,
                            "skill_ids": [skill_id],
                        },
                    )
                    assert created_agent.status_code == 201, created_agent.text
                    agent = created_agent.json()["data"]
                    assert agent["skill_ids"] == [skill_id]
                    async with sessions.begin() as db:
                        await snapshot_run_skills(db, "run-agent", agent["id"], 102)
                    async with sessions() as db:
                        assert "# 导入版" in (await load_run_skill_files(db, "run-agent", 102))["/skills/shared/SKILL.md"]
                    repinned = await client.put(
                        f"/api/v1/agents/{agent['id']}",
                        headers=bob,
                        json={
                            "expected_version": agent["version"],
                            "skill_ids": [],
                        },
                    )
                    assert repinned.status_code == 200, repinned.text
                    assert repinned.json()["data"]["skill_ids"] == []
                    second_id = await create_skill_draft(client, "second", alice)
                    await save_and_publish_skill(client, second_id, {"visibility": "public", "files": {"SKILL.md": skill_text("second")}}, alice)
                    async with sessions.begin() as db:
                        db.add(RunSkill(run_id="run-public", skill_id=skill_id, skill_version=1))
                        db.add(RunSkill(run_id="run-public", skill_id=second_id, skill_version=1))
                    version_queries = []

                    def count_versions(_conn, _cursor, statement, _params, _context, _executemany):
                        """记录路径表装载时查询固定 Skill 版本的次数。"""
                        if "FROM yp_skill_version " in statement:
                            version_queries.append(statement)

                    event.listen(engine.sync_engine, "before_cursor_execute", count_versions)
                    try:
                        async with sessions() as db:
                            files = await load_run_skill_files(db, "run-public", 102)
                    finally:
                        event.remove(engine.sync_engine, "before_cursor_execute", count_versions)
                    assert "# 步骤" in files["/skills/shared/SKILL.md"] and "/skills/second/SKILL.md" in files
                    assert len(version_queries) == 1
                    await save_and_publish_skill(client, skill_id, {"enabled": False}, alice)
                    async with sessions() as db:
                        with pytest.raises(Exception):
                            await load_run_skill_files(db, "run-public", 102)
            finally:
                app.dependency_overrides.pop(get_db_session, None)
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_skill_metadata_budget_keeps_names_without_body():
    """目录预算耗尽后仍能按名称找到固定正文路径。"""
    import json

    from deepagents.backends import StateBackend

    from app.services.runs.runtime_adapter import RunSkillsMiddleware

    skills = [dict(name=f"skill-{index}", description="完整描述" * 180) for index in range(24)]
    middleware = RunSkillsMiddleware(backend=StateBackend(), sources=["/skills/"])
    entries = json.loads(middleware._format_skills_list(skills).splitlines()[1])["content"]
    assert isinstance(entries[0], dict)
    assert entries[-1] == "skill-23"
    assert [entry if isinstance(entry, str) else entry["name"] for entry in entries] == [skill["name"] for skill in skills]


def test_discovered_skill_pins_only_body_and_rechecks_visibility(tmp_path):
    """加载含模板的公开包时只固定正文，并在发布新版或撤权后复核。"""
    import json

    from sqlalchemy import select

    from app.models.skills.skill import Skill, SkillVersion
    from app.models.skills.skill_template import SkillTemplate
    from app.services.runs.run_manager import claim_run, create_run
    from app.services.skills.skill_discovery import skill_discovery_specs
    from app.services.tools.tool_registry import ToolContext, ToolSourceContext
    from tests.test_ag_ui import environment

    async def exercise():
        """在独立数据库中执行实际工具并核对运行时可用的资源。"""
        async with environment(tmp_path) as (sessions, _, _):
            async with sessions.begin() as db:
                run = await create_run(db, 1, agent_id=1, model_id=1, input_text="请使用已发布规范")
                run = await claim_run(db, run.id)
                context = ToolContext(sessions, run.id, 1, run.lease_token)
                sources = ToolSourceContext(True, [], {})
                assert await skill_discovery_specs(db, run, sources) == []
                db.add(Skill(id=1, owner_id=2, name="guide", description="验收规范", visibility="public"))
                db.add(SkillVersion(
                    skill_id=1, version=1, content_hash="a" * 64, manifest=[],
                    files={"SKILL.md": skill_text("guide", "第一版"), "references/internal.md": "私有执行资料"},
                ))
                db.add(SkillTemplate(skill_id=1, skill_version=1, template_key="guide.docx", artifact_id="artifact", fields_schema={}))
                await db.flush()
                specs = await skill_discovery_specs(db, run, sources)
                assert [spec.name for spec in specs] == ["search_skills", "load_skill"]
            search, load = (spec.factory(context) for spec in specs)
            found = json.loads(await search.ainvoke(dict(query="验收")))
            assert found[0]["has_templates"] and "第一版" not in str(found)
            loaded = json.loads(await load.ainvoke(dict(skill_id=1)))
            assert "第一版" in loaded["body"] and "description:" not in loaded["body"]
            assert "固定模板" in loaded["notice"]
            with pytest.raises(Exception, match="仅支持"):
                await load.ainvoke(dict(skill_id=1, path="references/internal.md"))
            async with sessions.begin() as db:
                assert await load_run_skill_files(db, run.id, 1) == {}
                assert (await db.scalar(select(RunSkill).where(RunSkill.run_id == run.id))).body_only
                skill = await db.get(Skill, 1)
                skill.current_version = 2
                db.add(SkillVersion(skill_id=1, version=2, content_hash="b" * 64, manifest=[], files={"SKILL.md": skill_text("guide", "第二版")}))
            assert json.loads(await load.ainvoke(dict(skill_id=1)))["version"] == 1
            async with sessions.begin() as db:
                skill = await db.get(Skill, 1)
                skill.visibility = "private"
            assert json.loads(await search.ainvoke(dict(query="验收"))) == []
            with pytest.raises(Exception, match="不可用"):
                await load.ainvoke(dict(skill_id=1))

    asyncio.run(exercise())
