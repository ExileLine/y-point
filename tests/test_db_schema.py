# -*- coding: utf-8 -*-
# @Time    : 2026-10-25 13:36:58
# @Author  : yangyuexiong
# @File    : test_db_schema.py

"""验证数据库迁移结构与启动时的缺失迁移检查。"""

from tests.ag_ui_helpers import submit_agent_run

import asyncio
import os
import subprocess
import sqlite3
import sys
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from alembic.config import Config
from alembic.script import ScriptDirectory

import httpx
import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from sqlalchemy import inspect, select, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.v1 import artifacts as artifact_api
from app.core.config import get_config
from app.core.enums import RunEventType
from app.core.password import hash_password
from app.db.session import check_mapped_schema
from app.db.session import get_db_session
from app.main import app
from app.models.identity.admin import Admin
from app.models.runs.agent_run import AgentRun
from app.models.artifacts.artifact import Artifact
from app.models.base import Base, shanghai_now
from app.models.models.model_catalog import ModelCatalog
from app.models.models.provider_connection import ProviderConnection
from app.services.runs.run_dispatcher import dispatch_next_run
from app.services.runs.runtime_checkpoint import CheckpointSettings, open_async_checkpointer
from app.services.runs.run_manager import (
    RunConflictError,
    acknowledge_cancel,
    claim_run,
    complete_run,
    create_run,
    get_owned_messages,
    heartbeat_run,
    replay_events,
    request_cancel,
)


def test_startup_rejects_missing_artifact_column(tmp_path) -> None:
    """验证启动结构检查拒绝缺少产物字段的旧数据库。"""

    async def exercise() -> None:
        """在隔离环境执行异步场景：验证启动结构检查拒绝缺少产物字段的旧数据库。"""
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'old-schema.db'}")
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
                await connection.execute(text("ALTER TABLE yp_artifact DROP COLUMN source_artifact_id"))
                with pytest.raises(RuntimeError, match="yp_artifact.source_artifact_id"):
                    await connection.run_sync(check_mapped_schema)
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_active_thread_migration_backfills_only_unfinished_runs(tmp_path: Path) -> None:
    """旧数据升级后只占用未终态线程，降级重升也保留这一规则。"""
    database = tmp_path / "active-thread-migration.db"
    env = os.environ.copy()
    env.update(
        {
            "DB_BACKEND": "sqlite",
            "SQLITE_DATABASE": str(database),
        },
    )
    root = Path(__file__).resolve().parents[1]

    def migrate(*args: str) -> None:
        """在隔离测试环境执行指定 Alembic 迁移命令。"""
        subprocess.run([sys.executable, "-m", "alembic", *args], cwd=root, env=env, check=True, capture_output=True, text=True)

    async def inspect_rows() -> None:
        """检查迁移后的活动线程占用记录与模型结构。"""
        engine = create_async_engine(f"sqlite+aiosqlite:///{database}")
        try:
            async with engine.connect() as connection:
                rows = (await connection.execute(text("SELECT state, active_thread_id FROM yp_agent_run ORDER BY id"))).all()
                assert rows == [("queued", "shared-thread"), ("completed", None)]
                await connection.run_sync(check_mapped_schema)
        finally:
            await engine.dispose()

    migrate("upgrade", "027")

    async def seed() -> None:
        """准备隔离测试数据：旧数据升级后只占用未终态线程，降级重升也保留这一规则。"""
        engine = create_async_engine(f"sqlite+aiosqlite:///{database}")
        try:
            async with engine.begin() as connection:
                for run_id, state in (("a", "queued"), ("b", "completed")):
                    await connection.execute(
                        text(
                            "INSERT INTO yp_agent_run "
                            "(id, owner_id, thread_id, state, version, event_seq, "
                            "create_time, update_time, create_timestamp, update_timestamp) "
                            "VALUES (:id, 1, 'shared-thread', :state, 0, 1, "
                            "'2026-01-01 00:00:00', '2026-01-01 00:00:00', 1, 1)",
                        ),
                        {
                            "id": run_id,
                            "state": state,
                        },
                    )
        finally:
            await engine.dispose()

    asyncio.run(seed())
    migrate("upgrade", "head")
    asyncio.run(inspect_rows())
    migrate("downgrade", "-1")
    migrate("upgrade", "head")
    migrate("check")
    asyncio.run(inspect_rows())


async def _assert_tool_slot_processes(url: URL) -> None:
    """在同一隔离库让独立进程竞争名额，验证数据库方言下不会超卖。"""
    script = """
import asyncio, os
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from app.core.enums import ToolLeaseKind
from app.services.tools.tool_execution import acquire_tool_slot, ToolCapacityError
async def exercise():
    '''在独立进程中争抢数据库工具名额并报告结果。'''
    engine = create_async_engine(os.environ["YPOINT_SLOT_TEST_URL"])
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with sessions.begin() as db:
            await acquire_tool_slot(db, 1, "same-run", ToolLeaseKind.CALL, 10)
        print("CLAIMED", flush=True)
    except ToolCapacityError:
        print("REJECTED", flush=True)
    finally:
        await engine.dispose()
asyncio.run(exercise())
"""
    env = {
        **os.environ,
        "YPOINT_SLOT_TEST_URL": url.render_as_string(hide_password=False),
        "TOOL_CALL_GLOBAL_LIMIT": "1",
        "TOOL_CALL_USER_LIMIT": "1",
        "TOOL_CALL_RUN_LIMIT": "1",
    }
    processes = [subprocess.Popen([sys.executable, "-c", script], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
    results = [await asyncio.to_thread(process.communicate, timeout=30) for process in processes]
    assert all(process.returncode == 0 for process in processes), "独立进程并发验收失败"
    assert sorted(output.strip().splitlines()[-1] for output, _ in results) == ["CLAIMED", "REJECTED"]


async def _exercise_isolated_migrations(
    backend: str,
    base_url: URL,
    admin_database: str | None,
    database_env_key: str,
    private_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """在隔离数据库验证迁移往返、运行争抢及 HTTP 与 worker 基础流程。"""
    name = f"yp_m3_schema_{uuid4().hex[:12]}"
    quote = "`" if backend == "mysql" else '"'
    identifier = f"{quote}{name}{quote}"
    create_sql = f"CREATE DATABASE {identifier}"
    if backend == "mysql":
        create_sql += " CHARACTER SET utf8mb4"
    admin_engine = create_async_engine(base_url.set(database=admin_database), isolation_level="AUTOCOMMIT")
    created = False
    try:
        async with admin_engine.connect() as connection:
            await connection.execute(text(create_sql))
        created = True
        env = os.environ.copy()
        env.update(
            {
                "DB_BACKEND": backend,
                database_env_key: name,
            },
        )
        root = Path(__file__).resolve().parents[1]
        for args in (("upgrade", "head"), ("downgrade", "-1"), ("upgrade", "head"), ("check",)):
            result = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=root, env=env, capture_output=True, text=True)
            assert result.returncode == 0, result.stderr
        engine = create_async_engine(base_url.set(database=name))
        try:
            async with engine.connect() as connection:

                def verify(sync_connection) -> None:
                    """核对持久化结果：在隔离数据库验证迁移往返、运行争抢及 HTTP 与 worker 基础流程。"""
                    schema = inspect(sync_connection)
                    assert {"alembic_version", *Base.metadata.tables} <= set(schema.get_table_names())
                    for table in Base.metadata.sorted_tables:
                        columns = {column["name"]: column for column in schema.get_columns(table.name)}
                        assert {column.name for column in table.columns} == set(columns)
                        for column in table.columns:
                            if column.comment == "主键 ID":
                                assert columns[column.name]["comment"] == "主键 ID"
                                if backend == "mysql":
                                    assert columns[column.name]["autoincrement"] is True
                        assert not schema.get_foreign_keys(table.name)

                await connection.run_sync(verify)
                head = ScriptDirectory.from_config(Config(str(root / "alembic.ini"))).get_current_head()
                assert await connection.scalar(text("SELECT version_num FROM alembic_version")) == head
                await connection.run_sync(check_mapped_schema)
            await _assert_tool_slot_processes(engine.url)
            sessions = async_sessionmaker(engine, expire_on_commit=False)
            artifact_id = str(uuid4())
            async with sessions.begin() as db:
                owner = Admin(username=f"m3-{uuid4().hex}", password=hash_password("StrongPassword123"), role="user")
                other = Admin(username=f"m3-{uuid4().hex}", password=hash_password("StrongPassword123"), role="user")
                db.add_all([owner, other])
                await db.flush()
                provider = ProviderConnection(
                    name="m3-test",
                    name_key="m3-test",
                    kind="ollama",
                    base_url="http://localhost:11434/v1",
                    timeout_seconds=15,
                    creator_id=owner.id,
                    status=1,
                    is_deleted=0,
                )
                db.add(provider)
                await db.flush()
                model = ModelCatalog(
                    provider_id=provider.id,
                    external_id="m3-test",
                    display_name="M3 test",
                    capabilities=["text"],
                    verified_capabilities=["text"],
                    capabilities_verified=True,
                    is_default=False,
                    creator_id=owner.id,
                    status=1,
                    is_deleted=0,
                )
                db.add(model)
                await db.flush()
                db.add(
                    Artifact(
                        id=artifact_id,
                        owner_id=owner.id,
                        filename="sample.txt",
                        media_type="text/plain",
                        byte_size=3,
                        sha256="0" * 64,
                        storage_key=uuid4().hex,
                        source="upload",
                        state="ready",
                        status=1,
                        is_deleted=0,
                    ),
                )
            async with sessions() as db:
                artifact = await db.scalar(select(Artifact).where(Artifact.id == artifact_id))
                assert artifact is not None and artifact.owner_id == owner.id
                assert artifact.filename == "sample.txt" and artifact.byte_size == 3
            async with sessions.begin() as db:
                run = await create_run(db, owner.id, request_key="m3-db-claim", input_text="test")

            async def try_claim() -> str:
                """在独立数据库事务中尝试领取同一运行。"""
                async with sessions.begin() as db:
                    try:
                        await claim_run(db, run.id)
                        return "claimed"
                    except RunConflictError:
                        return "conflict"

            assert sorted(await asyncio.gather(try_claim(), try_claim())) == ["claimed", "conflict"]
            async with sessions.begin() as db:
                claimed = await db.get(AgentRun, run.id)
                assert claimed is not None and claimed.state == "running" and claimed.lease_token
                assert claimed.lease_expires_at is not None and claimed.lease_expires_at.tzinfo is None
                remaining = claimed.lease_expires_at - shanghai_now(naive=True)
                assert timedelta(seconds=0) < remaining <= timedelta(seconds=32)
                lease_token = claimed.lease_token
            async with sessions.begin() as db:
                renewed = await heartbeat_run(db, run.id, lease_token)
                assert renewed.state == "running" and renewed.lease_expires_at > shanghai_now(naive=True)
            async with sessions.begin() as db:
                completed = await complete_run(db, run.id, lease_token, final_text="done")
                assert completed.state == "completed"
            async with sessions() as db:
                events = await replay_events(db, run.id, owner.id)
                assert [event.sequence for event in events] == [1, 2, 3, 4]
                assert events[-1].event_type == RunEventType.DELIVERY_COMPLETED
                assert [message.content for message in await get_owned_messages(db, run.id, owner.id)] == ["test", "done"]
            async with sessions.begin() as db:
                queued_cancel = await create_run(db, owner.id, request_key="m3-db-queued-cancel", input_text="cancel queued")
            async with sessions.begin() as db:
                assert (await request_cancel(db, queued_cancel.id, owner.id)).state == "cancelled"
            async with sessions.begin() as db:
                running_cancel = await create_run(db, owner.id, request_key="m3-db-running-cancel", input_text="cancel running")
            async with sessions.begin() as db:
                active = await claim_run(db, running_cancel.id)
                cancel_lease = active.lease_token
            async with sessions.begin() as db:
                assert (await request_cancel(db, running_cancel.id, owner.id)).state == "cancel_requested"
            async with sessions.begin() as db:
                assert (await acknowledge_cancel(db, running_cancel.id, cancel_lease)).state == "cancelled"

            async def test_session():
                """为 HTTP 测试注入隔离数据库会话。"""
                async with sessions() as db:
                    yield db

            class StaticModel(FakeMessagesListChatModel):
                def bind_tools(self, tools, *, tool_choice=None, **kwargs):
                    """兼容运行时工具绑定接口，并返回当前假模型。"""
                    return self

            async def resolve_model(db, run):
                """返回隔离测试使用的假模型，避免调用真实供应商。"""
                return StaticModel(responses=[AIMessage(content="database reply")])

            artifact_root = private_root / "artifacts"
            artifact_root.mkdir(mode=0o700)
            with monkeypatch.context() as patcher:
                patcher.setattr(artifact_api, "artifact_root", lambda _directory=None: artifact_root)
                app.dependency_overrides[get_db_session] = test_session
                try:
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:

                        async def login(username: str) -> dict[str, str]:
                            """通过正式登录接口获取测试用户的访问令牌。"""
                            response = await client.post(
                                "/api/v1/auth/login",
                                json={
                                    "identifier": username,
                                    "password": "StrongPassword123",
                                },
                            )
                            assert response.status_code == 200, response.text
                            return {
                                "Authorization": f"Bearer {response.json()['data']['access_token']}",
                            }

                        owned = await login(owner.username)
                        outsider = await login(other.username)
                        uploaded = await client.post(
                            "/api/v1/artifacts/uploads",
                            headers=owned,
                            files={
                                "files": ("sample.txt", b"isolated database", "text/plain"),
                            },
                        )
                        assert uploaded.status_code == 201, uploaded.text
                        file_id = uploaded.json()["data"][0]["id"]
                        assert (await client.get(f"/api/v1/artifacts/{file_id}", headers=outsider)).status_code == 404
                        downloaded = await client.get(f"/api/v1/artifacts/{file_id}/download", headers=owned)
                        assert downloaded.status_code == 200 and downloaded.content == b"isolated database"
                        agent_response = await client.post(
                            "/api/v1/agents",
                            headers=owned,
                            json={"name": "数据库协议验证", "default_model_id": model.id, "system_prompt": ""},
                        )
                        assert agent_response.status_code == 201, agent_response.text
                        agent_id = agent_response.json()["data"]["id"]
                        session_response = await client.post(f"/api/v1/agents/{agent_id}/sessions", headers=owned, json={"title": "数据库协议验证"})
                        session_id = session_response.json()["data"]["id"]
                        submit_path = f"/api/v1/agents/{agent_id}/sessions/{session_id}/runs"
                        created = await submit_agent_run(client,
                            submit_path,
                            headers=owned,
                            json={
                                "model_id": model.id,
                                "input_text": "database question",
                                "request_key": "http-run",
                            },
                        )
                        assert created.status_code == 201, created.text
                        run_id = created.json()["data"]["id"]
                        duplicate = await submit_agent_run(client,
                            submit_path,
                            headers=owned,
                            json={
                                "model_id": model.id,
                                "input_text": "database question",
                                "request_key": "http-run",
                            },
                        )
                        assert duplicate.status_code == 201 and duplicate.json()["data"]["id"] == run_id
                        assert (await client.get(f"/api/v1/runs/{run_id}", headers=outsider)).status_code == 404
                        checkpoint_path = private_root / "checkpoints.sqlite"
                        async with open_async_checkpointer(checkpoint_path, CheckpointSettings()) as checkpointer:
                            await checkpointer.setup()
                        result = await dispatch_next_run(sessions, checkpoint_path, resolve_model=resolve_model, lease_seconds=2, poll_seconds=0.1)
                        assert result is not None and result.id == run_id and result.state == "completed"
                        messages = await client.get(f"/api/v1/runs/{run_id}/messages", headers=owned)
                        assert messages.status_code == 200, messages.text
                        assert [item["content"] for item in messages.json()["data"]] == ["database question", "database reply"]
                        events = await client.get(f"/api/v1/runs/{run_id}/ag-ui/snapshot", headers=owned)
                        assert events.status_code == 200, events.text
                        protocol = [frame["event"] for frame in events.json()["data"]["events"]]
                        assert protocol[0]["type"] == "RUN_STARTED"
                        assert protocol[-1]["type"] == "RUN_FINISHED"
                        assert (await client.get(f"/api/v1/runs/{run_id}/ag-ui/snapshot", headers=outsider)).status_code == 404
                        from tests.test_knowledge_integration import exercise_native_knowledge

                        await exercise_native_knowledge(client, sessions, owned, outsider)
                        removed = await client.delete(f"/api/v1/artifacts/{file_id}", headers=owned)
                        assert removed.status_code == 200, removed.text
                        assert (await client.get(f"/api/v1/artifacts/{file_id}/download", headers=owned)).status_code == 404
                finally:
                    app.dependency_overrides.pop(get_db_session, None)
        finally:
            await engine.dispose()
    finally:
        if created:
            async with admin_engine.connect() as connection:
                await connection.execute(text(f"DROP DATABASE {identifier}"))
        await admin_engine.dispose()


@pytest.mark.skipif(os.environ.get("YPOINT_TEST_MYSQL_M3") != "1", reason="需显式启用隔离 MySQL 迁移验收")
def test_mysql_m3_migrations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """在独立 MySQL 库验证迁移、并发领取及基础 HTTP/worker 链路。"""
    asyncio.run(_exercise_isolated_migrations("mysql", make_url(get_config().mysql_async_url), None, "MYSQL_DATABASE", tmp_path, monkeypatch))


@pytest.mark.skipif(os.environ.get("YPOINT_TEST_POSTGRES_M3") != "1", reason="需显式启用隔离 PostgreSQL 迁移验收")
def test_postgres_m3_migrations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """在独立 PostgreSQL 库验证迁移、并发领取及基础 HTTP/worker 链路。"""
    asyncio.run(_exercise_isolated_migrations("postgres", make_url(get_config().pg_async_url), "postgres", "POSTGRESQL_DATABASE", tmp_path, monkeypatch))


def test_multi_template_migration_preserves_legacy_and_guards_downgrade(tmp_path: Path) -> None:
    """历史文件名回填不改资源引用，多模板降级必须拒绝静默丢数据。"""
    database = tmp_path / "multi-template-migration.db"
    env = os.environ.copy()
    env.update(
        {
            "DB_BACKEND": "sqlite",
            "SQLITE_DATABASE": str(database),
        },
    )
    root = Path(__file__).resolve().parents[1]

    def migrate(*args: str, check: bool = True):
        """在临时数据库执行迁移，并捕获可预期的降级拒绝。"""
        return subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            cwd=root,
            env=env,
            check=check,
            capture_output=True,
            text=True,
        )

    migrate("upgrade", "044")
    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO yp_artifact "
            "(id, owner_id, filename, media_type, byte_size, sha256, storage_key, source, state, "
            "create_time, update_time, create_timestamp, update_timestamp) "
            "VALUES ('legacy', 1, '报告模板.DOCX', 'application/octet-stream', 1, 'hash', 'legacy', 'skill_resource', 'ready', "
            "'2026-11-05', '2026-11-05', 1, 1)",
        )
        connection.execute(
            "INSERT INTO yp_skill_template "
            "(skill_id, skill_version, artifact_id, fields_schema, create_time, update_time, create_timestamp, update_timestamp) "
            "VALUES (1, 2, 'legacy', '{}', '2026-11-05', '2026-11-05', 1, 1)",
        )
    migrate("upgrade", "head")
    migrate("check")
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT template_key, artifact_id FROM yp_skill_template").fetchall() == [("报告模板.docx", "legacy")]
        connection.execute(
            "INSERT INTO yp_skill_template "
            "(skill_id, skill_version, template_key, artifact_id, fields_schema, "
            "create_time, update_time, create_timestamp, update_timestamp) "
            "VALUES (1, 2, 'other.docx', 'other', '{}', '2026-11-05', '2026-11-05', 1, 1)",
        )
    rejected = migrate("downgrade", "044", check=False)
    assert rejected.returncode != 0 and "不能无损降级" in rejected.stderr
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT count(*) FROM yp_skill_template").fetchone()[0] == 2
        assert connection.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "045"
        connection.execute("DELETE FROM yp_skill_template WHERE template_key = 'other.docx'")
    migrate("downgrade", "044")
    migrate("upgrade", "head")
    migrate("check")
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT template_key, artifact_id FROM yp_skill_template").fetchall() == [("报告模板.docx", "legacy")]


def test_skill_package_migration_guards_downgrade(tmp_path: Path) -> None:
    """新增包关联可检查一致性，存在草稿时不能降级丢弃用户文件索引。"""
    database = tmp_path / "skill-package-migration.db"
    env = os.environ.copy()
    env.update(
        {
            "DB_BACKEND": "sqlite",
            "SQLITE_DATABASE": str(database),
        },
    )
    root = Path(__file__).resolve().parents[1]

    def migrate(*args: str, check: bool = True):
        """只在隔离数据库上运行迁移命令。"""
        return subprocess.run([sys.executable, "-m", "alembic", *args], cwd=root, env=env, check=check, capture_output=True, text=True)

    migrate("upgrade", "head")
    migrate("check")
    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO yp_skill_draft "
            "(skill_id,revision,base_version,files,settings,create_time,update_time,create_timestamp,update_timestamp) "
            "VALUES (1,1,0,'{}','{}','2026-11-06','2026-11-06',1,1)",
        )
    rejected = migrate("downgrade", "045", check=False)
    assert rejected.returncode != 0 and "不能无损降级" in rejected.stderr
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT count(*) FROM yp_skill_draft").fetchone()[0] == 1
        assert connection.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "046"
        connection.execute("DELETE FROM yp_skill_draft")
    migrate("downgrade", "045")
    migrate("upgrade", "head")
    migrate("check")


def test_alembic_ignores_only_independently_managed_checkpoint_tables(tmp_path: Path) -> None:
    """同库检查点表不应生成删除迁移，意外业务表和正常结构漂移仍必须被发现。"""
    database = tmp_path / "migration-scope.sqlite"
    environment = os.environ.copy()
    environment.update(
        {
            "DB_BACKEND": "sqlite",
            "SQLITE_DATABASE": str(database),
        },
    )
    root = Path(__file__).resolve().parents[1]

    def migrate(*arguments: str) -> subprocess.CompletedProcess:
        """在全新临时业务库执行真实 Alembic 命令并保留检查退出码。"""
        return subprocess.run(
            [sys.executable, "-m", "alembic", *arguments],
            cwd=root,
            env=environment,
            capture_output=True,
            text=True,
            timeout=60,
        )

    upgraded = migrate("upgrade", "head")
    assert upgraded.returncode == 0, upgraded.stderr
    with sqlite3.connect(database) as connection:
        for table in ("checkpoint_migrations", "checkpoints", "checkpoint_blobs", "checkpoint_writes"):
            connection.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)")
    clean = migrate("check")
    assert clean.returncode == 0, clean.stderr
    assert migrate("downgrade", "054").returncode == 0
    assert migrate("upgrade", "head").returncode == 0
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE yp_deployment_unexpected (id INTEGER PRIMARY KEY)")
    drift = migrate("check")
    assert drift.returncode != 0
    assert "yp_deployment_unexpected" in drift.stdout + drift.stderr
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0] == 0
