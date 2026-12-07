# -*- coding: utf-8 -*-
# @Time    : 2026-12-02 13:28:56
# @Author  : yangyuexiong
# @File    : test_workspace_chat.py

"""主对话的授权、提交一致性及公开历史回归。"""

import asyncio
import hashlib
from importlib import import_module
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.core.enums import RunState
from app.models.agents.agent_config import AgentConfig
from app.models.runs.agent_run import AgentRun
from app.models.sessions.agent_session import AgentSession
from app.models.agents.agent_share import AgentShare
from app.models.identity.audit_event import AuditEvent
from app.models.workspace.workspace_thread import WorkspaceDispatchProjection, WorkspaceMemberProjection, WorkspaceSnapshotRevision
from app.services.runs.run_manager import append_text_delta, claim_run, complete_run
from app.services.workspace.workspace_threads import (
    WORKSPACE_CATALOG_REVISION_SCOPE,
    WORKSPACE_DISPATCH_PROJECTION_SCOPE,
    WORKSPACE_MEMBER_PROJECTION_SCOPE,
    WORKSPACE_TURN_PROJECTION_SCOPE,
    load_workspace_page,
)
from tests.test_ag_ui import environment
from tests.test_ag_ui_version_history import request_body


async def enable_workspace_snapshot_revisions(sessions):
    """为 ORM 创建的测试库安装与正式迁移相同的 SQLite 触发器。"""
    migration = import_module("migrations.versions.102_workspace_snapshot_revision")
    alias_migration = import_module("migrations.versions.104_workspace_alias_revision")
    projection_migration = import_module("migrations.versions.106_workspace_turn_projection")
    dispatch_migration = import_module("migrations.versions.112_workspace_dispatch_projection")
    member_migration = import_module("migrations.versions.113_workspace_member_projection")

    def install(conn):
        """将触发器命令绑定到隔离库的连接。"""
        with Operations.context(MigrationContext.configure(conn)):
            migration._install_sqlite()
            alias_migration.upgrade()
            projection_migration._create_triggers("sqlite")
            dispatch_migration._install_triggers("sqlite")
            member_migration._install_triggers("sqlite")

    async with sessions.kw["bind"].begin() as connection:
        await connection.run_sync(install)
    async with sessions.begin() as db:
        db.add(WorkspaceSnapshotRevision(scope=WORKSPACE_CATALOG_REVISION_SCOPE, revision=1))
        db.add(WorkspaceSnapshotRevision(scope=WORKSPACE_TURN_PROJECTION_SCOPE, revision=1))
        db.add(WorkspaceSnapshotRevision(scope=WORKSPACE_DISPATCH_PROJECTION_SCOPE, revision=1))
        db.add(WorkspaceSnapshotRevision(scope=WORKSPACE_MEMBER_PROJECTION_SCOPE, revision=1))


def test_workspace_history_page_batches_shared_members(tmp_path):
    """20 轮各有 3 个共享成员时，分页和成员授权查询次数保持固定。"""
    from app.models.workspace.workspace_thread import WorkspaceThread

    async def exercise():
        """直接写入历史记录，再通过 HTTP 分页和比较 SQL 查询次数。"""
        async with environment(tmp_path) as (sessions, client, headers):
            await enable_workspace_snapshot_revisions(sessions)
            url, identity = await create(client, headers)
            async with sessions.begin() as db:
                (await db.get(WorkspaceThread, identity)).version = 24
                for agent_id in range(2, 5):
                    db.add(AgentConfig(id=agent_id, owner_id=2, name=f"共享成员 {agent_id}", default_model_id=1))
                    db.add(AgentShare(agent_id=agent_id, user_id=1))
                for turn in range(1, 24):
                    run_ids = [str(uuid4()) for _ in range(3)]
                    for index, run_id in enumerate(run_ids):
                        agent_id = index + 2
                        session_id = str(uuid4())
                        checkpoint_id = str(uuid4())
                        db.add(AgentSession(
                            id=session_id, owner_id=1, agent_id=agent_id, thread_id=checkpoint_id,
                            title=f"第 {turn} 轮", workspace_thread_id=identity, workspace_turn=turn,
                        ))
                        db.add(AgentRun(
                            id=run_id, session_id=session_id, agent_id=agent_id, owner_id=1, thread_id=checkpoint_id,
                            request_key=run_id, state=RunState.CANCELLED if turn in (1, 2) and index == 2 else RunState.COMPLETED,
                            model_id=1,
                            workspace_source_ids=run_ids[:index] or None,
                        ))
            queries = []

            def count_queries(_conn, _cursor, statement, _parameters, _context, _executemany):
                """记录读取路径执行的 SQL。"""
                queries.append(statement)

            engine = sessions.kw["bind"].sync_engine
            event.listen(engine, "before_cursor_execute", count_queries)
            try:
                single = (await client.get(url, headers=headers, params={"limit": 1})).json()["data"]
                single_count = len(queries)
                cold_acl_queries = sum("yp_agent_share" in statement.lower() for statement in queries)
                queries.clear()
                page = (await client.get(url, headers=headers)).json()["data"]
                page_count = len(queries)
                assert sum("yp_workspace_turn_projection" in statement.lower() for statement in queries) == 2
                assert sum("yp_workspace_member_projection" in statement.lower() for statement in queries) == 1
                warm_acl_queries = sum("yp_agent_share" in statement.lower() for statement in queries)
                queries.clear()
                same = (await client.get(url, headers=headers, params=dict(cursor=page["cursor"]))).json()["data"]
                unchanged_count = len(queries)
                queries.clear()
                repeated_page = (await client.get(url, headers=headers)).json()["data"]
                cached_count = len(queries)
                print(f"workspace history SQL: single={single_count}, default={page_count}, unchanged={unchanged_count}, repeated={cached_count}")
            finally:
                event.remove(engine, "before_cursor_execute", count_queries)
            assert len(single["turns"]) == 3
            assert len(page["turns"]) == 60
            assert same == dict(cursor=page["cursor"], unchanged=True)
            assert page["page_turns"] == list(range(23, 3, -1))
            assert page_count <= min(single_count + 2, 13)
            assert cold_acl_queries == 1 and warm_acl_queries == 0
            assert unchanged_count <= 4
            assert repeated_page == page and cached_count <= 4
            run_id = page["turns"][0]["run_id"]
            async with sessions() as db:
                (await db.get(AgentRun, run_id)).state = RunState.FAILED
                await db.flush()
                assert (await db.get(WorkspaceMemberProjection, run_id)).state == RunState.FAILED
                await db.rollback()
            async with sessions() as db:
                assert (await db.get(WorkspaceMemberProjection, run_id)).state == RunState.COMPLETED
            async with sessions.begin() as db:
                (await db.get(AgentRun, run_id)).state = RunState.FAILED
            updated = (await client.get(url, headers=headers, params={"cursor": page["cursor"]})).json()["data"]
            assert updated["cursor"] != page["cursor"]
            assert next(item["state"] for item in updated["turns"] if item["run_id"] == run_id) == RunState.FAILED
            async with sessions.begin() as db:
                (await db.get(AgentRun, run_id)).state = RunState.COMPLETED
            page = (await client.get(url, headers=headers)).json()["data"]
            reader = create_async_engine(engine.url)
            durable_queries = []

            def count_durable_queries(_conn, _cursor, statement, _parameters, _context, _executemany):
                """独立连接池没有进程缓存，记录它从持久化投影读取的查询。"""
                durable_queries.append(statement.lower())

            event.listen(reader.sync_engine, "before_cursor_execute", count_durable_queries)
            try:
                async with AsyncSession(reader) as db:
                    durable_page = await load_workspace_page(db, identity, 1, 20, None, None)
                assert len(durable_queries) == 4
                assert any("yp_workspace_page_projection" in query for query in durable_queries)
                assert durable_page["turns"] == page["turns"] and durable_page["cursor"] == page["cursor"]
                assert durable_page["round_numbers"][23] == 23
                before_turn = page["next_before"]
                async with sessions() as db:
                    older_page = await load_workspace_page(db, identity, 1, 20, before_turn, None)
                durable_queries.clear()
                async with AsyncSession(reader) as db:
                    durable_older_page = await load_workspace_page(db, identity, 1, 20, before_turn, None)
                assert durable_older_page == older_page
                assert durable_older_page["page_turns"] == [3, 2, 1] and len(durable_older_page["turns"]) == 9
                assert len(durable_queries) == 4
                assert any("yp_workspace_page_projection" in query for query in durable_queries)
                async with sessions.begin() as db:
                    share = await db.scalar(select(AgentShare).where(AgentShare.agent_id == 4, AgentShare.user_id == 1))
                    await db.delete(share)
                async with AsyncSession(reader) as db:
                    revoked_page = await load_workspace_page(db, identity, 1, 20, None, durable_page["cursor"])
                assert revoked_page["cursor"] != durable_page["cursor"]
                assert len(revoked_page["turns"]) == 40 and all(item["agent_id"] != 4 for item in revoked_page["turns"])
                async with AsyncSession(reader) as db:
                    revoked_older_page = await load_workspace_page(db, identity, 1, 20, before_turn, durable_older_page["cursor"])
                assert revoked_older_page["cursor"] != durable_older_page["cursor"]
                assert len(revoked_older_page["turns"]) == 6 and all(item["agent_id"] != 4 for item in revoked_older_page["turns"])
                async with sessions.begin() as db:
                    db.add(AgentShare(agent_id=4, user_id=1))
            finally:
                await reader.dispose()
            page = (await client.get(url, headers=headers)).json()["data"]
            same = dict(cursor=page["cursor"], unchanged=True)
            async with sessions.begin() as db:
                db.add(AgentShare(agent_id=2, user_id=3))
            unrelated_share = (await client.get(url, headers=headers, params=dict(cursor=page["cursor"]))).json()["data"]
            assert unrelated_share == same
            async with sessions.begin() as db:
                (await db.get(AgentConfig, 2)).name = "共享成员已改名"
            renamed = (await client.get(url, headers=headers, params=dict(cursor=page["cursor"]))).json()["data"]
            assert renamed["cursor"] != page["cursor"]
            assert {item["name"] for item in renamed["turns"] if item["agent_id"] == 2} == {"共享成员已改名"}
            history = (await client.get(url, headers=headers, params={"before_turn": page["next_before"]})).json()["data"]
            assert history["page_turns"] == [3, 2, 1] and len(history["turns"]) == 9
            assert history["next_before"] is None
            continued = await client.post(url + "/dispatch", headers=headers, json={
                "mode": "auto", "message": "继续", "request_id": str(uuid4()), "expected_version": 24,
            })
            assert continued.status_code == 200
            assert continued.json()["data"]["continuation_options"] == [2, 1]

    asyncio.run(exercise())


def test_workspace_stream_reconnects_and_rechecks_login(tmp_path):
    """轮次流使用快照游标恢复，提交后唤醒，登录撤销后停止发送。"""
    from types import SimpleNamespace

    import jwt

    from app.api.v1.workspace_chat import stream_workspace
    from app.core.security import utc_now
    from app.db.run_event_notifications import RunEventNotifications
    from app.models.identity.auth_session import AuthSession
    from tests.test_ag_ui import sse_events

    async def exercise():
        """使用真实会话和提交事务验证两个流的快照边界。"""
        async with environment(tmp_path) as (sessions, client, headers):
            url, identity = await create(client, headers)
            assert (await client.get(url + "/stream")).status_code == 401
            assert (await client.get(url + "/stream", headers={**headers, "Last-Event-ID": "invalid"})).status_code == 400
            assert (await client.get("/api/v1/workspace/threads/missing/stream", headers=headers)).status_code == 404
            claims = jwt.decode(headers["Authorization"].split()[1], options={"verify_signature": False})
            notifications = RunEventNotifications()
            notifications.ready = True
            request = SimpleNamespace(
                app=SimpleNamespace(state=SimpleNamespace(run_event_notifications=notifications)),
                state=SimpleNamespace(auth_session_id=claims["sid"], auth_token_version=claims["ver"], auth_token_expires_at=claims["exp"]),
                is_disconnected=_connected,
            )
            actor = SimpleNamespace(id=1)
            async with sessions() as db:
                initial_stream = await stream_workspace(identity, request, 20, None, None, actor, db)
                first = await anext(initial_stream.body_iterator)
                snapshot, = sse_events(first)
                assert first.startswith(f"id: {snapshot['cursor']}\nevent: workspace.snapshot\n")
                assert snapshot["turns"] == []
                await initial_stream.body_iterator.aclose()
                assert not notifications._subscribers

                stream = await stream_workspace(identity, request, 20, None, snapshot["cursor"], actor, db)
                next_frame = asyncio.create_task(anext(stream.body_iterator))
                try:
                    await asyncio.sleep(0)
                    assert not next_frame.done()
                    renamed = await client.put(url, headers=headers, json={"expected_version": snapshot["version"], "title": "新标题"})
                    assert renamed.status_code == 200
                    notifications._notify(None, 0, "yp_run_event", f"workspace:{identity}")
                    fresh, = sse_events(await asyncio.wait_for(next_frame, timeout=2))
                    assert fresh["title"] == "新标题" and fresh["cursor"] != snapshot["cursor"]
                    async with sessions.begin() as changed:
                        (await changed.get(AuthSession, claims["sid"])).revoked_at = utc_now()
                    closed = asyncio.create_task(anext(stream.body_iterator))
                    await asyncio.sleep(0)
                    notifications._notify(None, 0, "yp_run_event", f"workspace:{identity}")
                    assert await asyncio.wait_for(closed, timeout=2) == "event: workspace.closed\ndata: 401\n\n"
                    with pytest.raises(StopAsyncIteration):
                        await anext(stream.body_iterator)
                finally:
                    await stream.body_iterator.aclose()
                assert not notifications._subscribers

    async def _connected():
        """保持测试观察连接，直到验证结束。"""
        return False

    asyncio.run(exercise())


def test_workspace_process_stream_replays_and_revokes_visible_member(tmp_path):
    """工作区复用标准线序号，撤权后同一连接不再发送该成员的过程。"""
    from types import SimpleNamespace

    import jwt
    from sqlalchemy import delete

    from app.api.v1.workspace_chat import stream_workspace
    from app.db.run_event_notifications import RunEventNotifications
    from app.services.runs.run_manager import append_text_delta, claim_run, complete_run, create_approval_request, resume_approved_run
    from tests.test_ag_ui import sse_events

    async def connected():
        """保持连接直到测试主动关闭。"""
        return False

    async def exercise():
        """提交指定成员、提交真实领域事件并在同一连接验证撤权。"""
        async with environment(tmp_path) as (sessions, client, headers):
            await enable_workspace_snapshot_revisions(sessions)
            async with sessions.begin() as db:
                (await db.get(AgentConfig, 1)).owner_id = 2
                db.add(AgentShare(agent_id=1, user_id=1))
            url, identity = await create(client, headers)
            response = await client.post(url + "/dispatch", headers=headers, json={
                "mode": "manual",
                "agent_id": 1,
                "message": "同一事件流的测试",
                "request_id": str(uuid4()),
                "expected_version": 1,
            })
            assert response.status_code == 201, response.text
            latest = (await client.get(url, headers=headers)).json()["data"]
            run_id = latest["turns"][0]["run_id"]
            claims = jwt.decode(headers["Authorization"].split()[1], options={"verify_signature": False})
            notifications = RunEventNotifications()
            notifications.ready = True
            request = SimpleNamespace(
                app=SimpleNamespace(state=SimpleNamespace(run_event_notifications=notifications)),
                state=SimpleNamespace(auth_session_id=claims["sid"], auth_token_version=claims["ver"], auth_token_expires_at=claims["exp"]),
                is_disconnected=connected,
            )
            async with sessions() as db:
                actor = SimpleNamespace(id=1)
                stream = await stream_workspace(identity, request, 20, None, latest["cursor"], actor, db, include_process=True)
                iterator = stream.body_iterator
                try:
                    first = await anext(iterator)
                    assert first.startswith(f"id: {latest['cursor']}\nevent: workspace.snapshot\n")
                    data, = sse_events(await anext(iterator))
                    assert data["run_id"] == run_id and data["run"]["state"] == RunState.QUEUED
                    assert data["run"]["diagnostics"]["phase"] == "queued"
                    frames = data["frames"]
                    async with sessions.begin() as worker:
                        claimed = await claim_run(worker, run_id)
                        approval = await create_approval_request(
                            worker,
                            run_id,
                            claimed.lease_token,
                            str(uuid4()),
                            [{"name": "read_text_artifact", "arguments_hash": "0" * 64}],
                        )
                        approval_id = approval.id
                    waiting, = sse_events(await anext(iterator))
                    assert waiting["turns"][0]["state"] == RunState.WAITING_FOR_APPROVAL
                    pause, = sse_events(await anext(iterator))
                    frames.extend(pause["frames"])
                    assert pause["approval_revision"] == f"{approval_id}:pending"
                    suffix = f"/runs/{run_id}/approval"
                    payload = dict(approval_id=approval_id, decision="approve")
                    other_url, _ = await create(client, headers)
                    assert (await client.post(other_url + suffix, headers=headers, json=payload)).status_code == 404
                    assert (await client.post(url + suffix, headers=headers, json=payload)).status_code == 200
                    assert (await client.post(url + suffix, headers=headers, json=payload)).status_code == 200
                    async with sessions.begin() as worker:
                        claimed = await resume_approved_run(worker, run_id)
                        await append_text_delta(worker, run_id, claimed.lease_token, "共享成员回复")
                        await complete_run(worker, run_id, claimed.lease_token, final_text="共享成员回复")
                    # 只有 Run 级通知也能唤醒工作区连接。
                    following = asyncio.create_task(anext(iterator))
                    await asyncio.sleep(0)
                    notifications._notify(None, 0, "yp_run_event", run_id)
                    completed, = sse_events(await asyncio.wait_for(following, timeout=2))
                    assert completed["turns"][0]["state"] == RunState.COMPLETED
                    data, = sse_events(await anext(iterator))
                    canonical = (await client.get(f"/api/v1/runs/{run_id}/ag-ui/snapshot", headers=headers)).json()["data"]["events"]
                    assert frames + data["frames"] == canonical
                    async with sessions.begin() as db2:
                        await db2.execute(delete(AgentShare).where(AgentShare.agent_id == 1, AgentShare.user_id == 1))
                    following = asyncio.create_task(anext(iterator))
                    await asyncio.sleep(0)
                    notifications._notify(None, 0, "yp_run_event", run_id)
                    hidden, = sse_events(await asyncio.wait_for(following, timeout=2))
                    assert hidden["turns"] == [] and run_id not in notifications._subscribers
                finally:
                    await iterator.aclose()
            assert not notifications._subscribers

    asyncio.run(exercise())


def test_workspace_directory_keyset_stays_stable_after_insert(tmp_path):
    """目录更新时间并列时以 ID 排序，首屏新增对话后第二页仍准确。"""
    from datetime import datetime, timedelta

    from app.models.workspace.workspace_thread import WorkspaceThread

    async def exercise():
        """经过鉴权 HTTP 接口翻页，并验证归档、逻辑删除和旧客户端。"""
        async with environment(tmp_path) as (sessions, client, headers):
            url = "/api/v1/workspace/threads"
            ids = sorted([str(uuid4()) for _ in range(32)], reverse=True)
            timestamp = datetime(2026, 12, 5, 10, 0, 0, 123456)
            async with sessions.begin() as db:
                db.add_all([WorkspaceThread(id=identity, owner_id=1, title="对话", updated_at=timestamp) for identity in ids])
                db.add_all([
                    WorkspaceThread(id=str(uuid4()), owner_id=2, title="其他账号", updated_at=timestamp),
                    WorkspaceThread(id=str(uuid4()), owner_id=1, title="已归档", updated_at=timestamp, archived=True),
                    WorkspaceThread(id=str(uuid4()), owner_id=1, title="已删除", updated_at=timestamp, is_deleted=1),
                ])
            first = (await client.get(url, headers=headers, params={"keyset": "true"})).json()["data"]
            assert [item["id"] for item in first["items"]] == ids[:30]
            cursor = first["next_before"]
            assert cursor == {"updated_at": timestamp.isoformat(), "id": ids[29]}
            async with sessions.begin() as db:
                db.add(WorkspaceThread(id=str(uuid4()), owner_id=1, title="新增在前", updated_at=timestamp + timedelta(seconds=1)))
            second = (await client.get(url, headers=headers, params={
                "keyset": "true", "before_updated_at": cursor["updated_at"], "before_id": cursor["id"],
            })).json()["data"]
            assert [item["id"] for item in second["items"]] == ids[30:]
            assert second["next_before"] is None
            archived = (await client.get(url, headers=headers, params={"keyset": "true", "archived": "true"})).json()["data"]
            assert [item["title"] for item in archived["items"]] == ["已归档"]
            assert archived["next_before"] is None
            assert (await client.get(url, headers=headers, params={"keyset": "true", "before_id": ids[-1]})).status_code == 422
            assert len((await client.get(url, headers=headers, params={"offset": 30})).json()["data"]) == 3

    asyncio.run(exercise())


def test_workspace_round_numbers_skip_management_versions(tmp_path):
    """对话管理会推进版本，分页展示的发言序号仍连续。"""

    async def exercise():
        """通过指定成员提交两条消息，并在中间重命名、归档和恢复。"""
        async with environment(tmp_path) as (sessions, client, headers):
            await enable_workspace_snapshot_revisions(sessions)
            url, _ = await create(client, headers)
            first = await client.post(url + "/dispatch", headers=headers, json=manual_task())
            assert first.status_code == 201
            run_id = (await client.get(url, headers=headers)).json()["data"]["turns"][0]["run_id"]
            await finish_workspace_run(sessions, run_id)
            for version, updates in [(2, {"title": "新标题"}), (3, {"archived": True}), (4, {"archived": False})]:
                assert (await client.put(url, headers=headers, json={"expected_version": version, **updates})).status_code == 200
            assert (await client.post(url + "/dispatch", headers=headers, json=manual_task(5))).status_code == 201
            latest = (await client.get(url, headers=headers, params={"limit": 1})).json()["data"]
            assert latest["page_turns"] == [5] and latest["round_numbers"] == {"5": 2}
            earlier = (await client.get(url, headers=headers, params={"limit": 1, "before_turn": latest["next_before"]})).json()["data"]
            assert earlier["page_turns"] == [1] and earlier["round_numbers"] == {"1": 1}

    asyncio.run(exercise())


@pytest.mark.parametrize(("mode", "prefix"), [("auto", "＠财务："), ("collaborate", "财务，")])
def test_workspace_leading_mention_keeps_email_in_body(tmp_path, monkeypatch, mode, prefix):
    """开头匹配授权别名，正文邮箱和其他提及保持原样。"""
    from app.models.workspace.workspace_thread import WorkspaceDispatch, WorkspaceTurnBudget
    from app.services.workspace.workspace_routing import exact_workspace_mention

    async def unexpected_model(*args, **kwargs):
        """命中明确指派时跳过语义路由。"""
        pytest.fail("明确指派不得调用路由模型")

    async def no_text_models(*args, **kwargs):
        """模拟没有可用的语义路由模型。"""
        return []

    monkeypatch.setattr("app.services.workspace.workspace_dispatch.plan_workspace_tasks", unexpected_model)
    monkeypatch.setattr("app.services.workspace.workspace_threads.workspace_text_models", no_text_models)
    monkeypatch.setattr("app.services.workspace.workspace_routing.workspace_text_models", no_text_models)

    async def exercise():
        """核对授权别名、歧义与派发记录中的服务端理由。"""
        async with environment(tmp_path) as (sessions, client, headers):
            url, identity = await create(client, headers)
            async with sessions.begin() as db:
                (await db.get(AgentConfig, 1)).workspace_aliases = ["财务"]
                db.add(AgentConfig(id=2, owner_id=2, name="财务", default_model_id=1))
                db.add(AgentConfig(id=3, owner_id=1, name="支持一组", workspace_aliases=["支持"], default_model_id=1))
                db.add(AgentConfig(id=4, owner_id=1, name="支持二组", workspace_aliases=["支持"], default_model_id=1))
            body = {"mode": "auto", "request_id": str(uuid4()), "expected_version": 1, "message": "@支持：核对台账"}
            ambiguous = await client.post(url + "/dispatch", headers=headers, json=body)
            assert ambiguous.status_code == 200 and "对应多位 Agent" in ambiguous.json()["data"]["question"]
            body.update(mode=mode, request_id=str(uuid4()), message=prefix + "把最新口径发给 ops@example.com，抄送 @值班同学")
            result = await client.post(url + "/dispatch", headers=headers, json=body)
            assert result.status_code == 201, result.text
            snapshot = (await client.get(url, headers=headers)).json()["data"]
            assert snapshot["routing"]["1"]["reason_type"] == "exact_mention"
            async with sessions() as db:
                dispatch = await db.get(WorkspaceDispatch, (identity, 1))
                assert dispatch.routing["reason_type"] == "exact_mention" and "名称或别名" in dispatch.routing["reason"]
                (assignment,) = dispatch.routing["assignments"]
                assert assignment["agent_id"] == 1 and assignment["task"] == body["message"]
                budget = await db.get(WorkspaceTurnBudget, (identity, 1))
                assert budget.calls == 0
            assert exact_workspace_mention("请发给 ops@example.com，另请 @财务：确认", []) is None
            assert exact_workspace_mention("请让财务，确认最新口径", [dict(id=1, name="财务")]) is None

    asyncio.run(exercise())


def test_workspace_turn_budget_is_shared_across_router_members_and_summary(tmp_path, monkeypatch):
    """路由和成员共用额度，两个独立 Worker 进程接手后仍能交付已完成部分。"""
    import os
    import subprocess
    import sys

    from langchain_core.messages import AIMessage

    from app.core.config import get_config
    from app.models.workspace.workspace_thread import WorkspaceDispatch, WorkspaceTurnBudget
    from app.services.workspace import workspace_routing
    from app.services.runs.run_executor import execute_text_run
    from tests.test_knowledge import KnowledgeModel

    class Router:
        """向正式路由返回两份分工。"""

        async def ainvoke(self, _messages):
            """消耗一个正式路由预算名额。"""
            return AIMessage(
                content='{"assignments":[{"agent_id":1,"task":"查账"},{"agent_id":2,"task":"复核"}],"question":""}',
                usage_metadata=dict(input_tokens=24, output_tokens=6, total_tokens=30),
            )

    monkeypatch.setattr(get_config(), "WORKSPACE_CHAT_MAX_MODEL_CALLS", 2)
    monkeypatch.setattr(workspace_routing, "build_chat_model", lambda *args, **kwargs: Router())

    async def exercise():
        """并发执行两个成员，再以新 Worker 会话尝试汇总。"""
        async with environment(tmp_path) as (sessions, client, headers):
            async with sessions.begin() as db:
                db.add(AgentConfig(id=2, owner_id=1, name="复核", default_model_id=1))
            url, identity = await create(client, headers)
            response = await client.post(
                url + "/dispatch",
                headers=headers,
                json=dict(mode="collaborate", request_id=str(uuid4()), expected_version=1, message="部门账务核对"),
            )
            assert response.status_code == 201, response.text
            async with sessions() as db:
                dispatch = await db.get(WorkspaceDispatch, (identity, 1))
                assert dispatch.routing["recall"] == {
                    "catalog_size": 2,
                    "shortlist_size": 2,
                    "shortlist_ids": [1, 2],
                    "model_calls": 1,
                }
            snapshot = (await client.get(url, headers=headers)).json()["data"]
            results = await asyncio.gather(*(
                execute_text_run(
                    sessions,
                    turn["run_id"],
                    KnowledgeModel(responses=[AIMessage(content="已交付。", usage_metadata=dict(input_tokens=40, output_tokens=10, total_tokens=50))]),
                    tmp_path / "checkpoint.db",
                )
                for turn in snapshot["turns"]
            ))
            assert {run.state for run in results} == {RunState.COMPLETED, RunState.FAILED}
            failed = next(run for run in results if run.state == RunState.FAILED)
            assert failed.failure_code == "model_call_budget_exceeded"
            async with sessions() as db:
                budget = await db.get(WorkspaceTurnBudget, (identity, 1))
                assert budget.calls == budget.max_calls == 2 and budget.reserved_tokens == 0
            worker_env = dict(
                os.environ,
                FAST_API_ENV="test",
                DB_BACKEND="sqlite",
                SQLITE_DATABASE=str(tmp_path / "ag-ui.db"),
                CHECKPOINT_BACKEND="sqlite",
                ARTIFACT_STORAGE_DIR=str(tmp_path / "artifacts"),
                WORKER_LOG_FILE=str(tmp_path / "worker.log"),
                REDIS_ENABLED="False",
            )
            command = [sys.executable, "-m", "app.cli.run_worker", "--once", "--checkpoint-db", str(tmp_path / "checkpoint.db")]
            delivered = None
            for _ in range(2):
                worker = await asyncio.to_thread(subprocess.run, command, env=worker_env, capture_output=True, text=True, timeout=45)
                assert worker.returncode == 0, worker.stderr
                snapshot = (await client.get(url, headers=headers)).json()["data"]
                summary = snapshot["coordination"]["1"]["summary"]
                assert len(summary["sources"]) == len(summary["missing"]) == 1
                assert "额度已用完" in summary["answer"]
                if delivered is None:
                    delivered = summary
                assert delivered == summary
                async with sessions() as db:
                    budget = await db.get(WorkspaceTurnBudget, (identity, 1))
                    assert budget.calls == budget.max_calls == 2

    asyncio.run(exercise())


def test_model_calls_without_token_limits_skip_reservation_sql(tmp_path):
    """核对默认调用的账本 SQL、实报用量及整轮调用次数。"""
    from app.models.models.model_catalog import ModelCatalog
    from app.services.runs.run_manager import claim_run, create_run, record_model_tokens, reserve_model_call
    from app.services.workspace.workspace_budget import call_with_workspace_budget, initialize_workspace_budget

    async def reply():
        return 30, 10, 20

    async def exercise():
        async with environment(tmp_path) as (sessions, client, headers):
            _, thread_id = await create(client, headers)
            async with sessions.begin() as db:
                await initialize_workspace_budget(db, thread_id, 1)
                run = await create_run(db, 1, model_id=1, input_text="预算探针")
                run = await claim_run(db, run.id)
                model = await db.get(ModelCatalog, 1)
            statements = []

            def observe(_conn, _cursor, statement, _params, _context, _many):
                statements.append(statement.lower())

            engine = sessions.kw["bind"].sync_engine
            event.listen(engine, "before_cursor_execute", observe)
            try:
                async with sessions.begin() as db:
                    assert await reserve_model_call(db, run.id, run.lease_token, estimated_input=100) == []
                    await record_model_tokens(db, run.id, run.lease_token, 30)
                assert not any("workspace_turn_budget" in sql for sql in statements)
                assert await call_with_workspace_budget(
                    sessions, (thread_id, 1), model, reply,
                    input_tokens=100, output_tokens=20, usage=lambda result: result, routing=True,
                ) == (30, 10, 20)
            finally:
                event.remove(engine, "before_cursor_execute", observe)
            assert not any("workspace_model_reservation" in sql for sql in statements)
            assert [sql.split()[0] for sql in statements if "workspace_turn_budget" in sql] == ["select", "update"]
            async with sessions() as db:
                stored = await db.get(AgentRun, run.id)
                assert stored.model_call_count == 1 and stored.reported_total_tokens == 30

    asyncio.run(exercise())


def test_workspace_routing_cap_limits_concurrent_reservations(tmp_path):
    """多个路由调用原子地竞争子额度，成员仍可使用剩余整轮额度。"""
    from dataclasses import replace

    from app.core.workspace_settings import WorkspaceSettings
    from app.models.workspace.workspace_thread import WorkspaceTurnBudget
    from app.services.workspace.workspace_budget import WorkspaceBudgetExceeded, initialize_workspace_budget, reserve_workspace_model

    settings = replace(WorkspaceSettings.capture(), max_calls=3, max_routing_calls=1)

    async def exercise():
        """使用独立事务模拟并发路由、重试和成员调用。"""
        async with environment(tmp_path) as (sessions, client, headers):
            _, thread_id = await create(client, headers)
            identity = (thread_id, 1)
            async with sessions.begin() as db:
                assert await initialize_workspace_budget(db, *identity, before_claim=True, settings=settings)

            async def reserve(*, routing):
                """提交一笔供应商请求预留。"""
                async with sessions.begin() as db:
                    return await reserve_workspace_model(db, identity, None, routing=routing, limits=settings.shared_limits)

            results = await asyncio.gather(reserve(routing=True), reserve(routing=True), return_exceptions=True)
            assert results.count(None) == 1
            failure = next(result for result in results if isinstance(result, BaseException))
            assert isinstance(failure, WorkspaceBudgetExceeded) and "路由" in str(failure)
            with pytest.raises(WorkspaceBudgetExceeded, match="路由"):
                await reserve(routing=True)
            assert await reserve(routing=False) is None
            assert await reserve(routing=False) is None
            with pytest.raises(WorkspaceBudgetExceeded, match="整轮"):
                await reserve(routing=False)
            async with sessions() as db:
                budget = await db.get(WorkspaceTurnBudget, identity)
                assert (budget.routing_calls, budget.max_routing_calls, budget.calls, budget.max_calls) == (1, 1, 3, 3)

    asyncio.run(exercise())


@pytest.mark.parametrize("period", ["day", "month"])
def test_user_model_budget_is_shared_between_runs_and_workspace(tmp_path, monkeypatch, period):
    """普通 Run 和工作区竞争同一用户的额度，跨周期结算调整原预留日期。"""
    from datetime import datetime, timedelta

    from app.core.config import get_config
    from app.core.workspace_settings import WorkspaceSettings
    from app.models.workspace.workspace_thread import ModelUserDailyBudget, ModelUserMonthlyBudget, WorkspaceTurnBudget
    from app.services.workspace import workspace_budget
    from app.services.runs.run_manager import ModelCallBudgetExceeded, claim_run, create_run, reserve_model_call
    from app.services.runs.run_policies import configure_run_policies

    now = datetime(2026, 12, 31, 23, 59)
    if period == "month":
        config = get_config().model_copy(update={
            "MODEL_CALL_USER_MONTHLY_MAX_TOKENS": {
                1: 100,
                2: 150,
            },
        })
        ledger = ModelUserMonthlyBudget
        expected_error = "用户当月"
    else:
        config = get_config().model_copy(update={
            "MODEL_CALL_USER_DAILY_MAX_TOKENS": 100,
        })
        ledger = ModelUserDailyBudget
        expected_error = "用户当日"
    settings = WorkspaceSettings.capture(config)
    policies = configure_run_policies(config)

    def budget_date(instant):
        """返回日额度日期或月额度首日。"""
        return instant.date().replace(day=1) if period == "month" else instant.date()

    monkeypatch.setattr(workspace_budget, "shanghai_now", lambda **_: now)

    async def exercise():
        """分别提交普通运行、路由和汇总的预留与结算。"""
        async with environment(tmp_path) as (sessions, client, headers):
            _, thread_id = await create(client, headers)
            identity = (thread_id, 1)
            async with sessions.begin() as db:
                await workspace_budget.initialize_workspace_budget(db, *identity, before_claim=True, settings=settings)
                run = await create_run(db, 1, input_text="普通运行", agent_max_output_tokens=40)
                other = await create_run(db, 2, input_text="其他用户", agent_max_output_tokens=70)
                run = await claim_run(db, run.id)
                other = await claim_run(db, other.id)
            async with sessions.begin() as db:
                (settle_run,) = await reserve_model_call(db, run.id, run.lease_token, estimated_input=30, policies=policies)
                (settle_other,) = await reserve_model_call(db, other.id, other.lease_token, estimated_input=30, policies=policies)
                await settle_other(db, 100, 30, 70)
            with pytest.raises(ModelCallBudgetExceeded, match=expected_error):
                async with sessions.begin() as db:
                    await reserve_model_call(db, run.id, run.lease_token, estimated_input=0, policies=policies)

            async def reserve(routing):
                """以独立事务申请同一轮的路由或汇总名额。"""
                async with sessions.begin() as db:
                    return await workspace_budget.reserve_workspace_model(
                        db,
                        identity,
                        None,
                        routing=routing,
                        estimated_input=15,
                        max_output=10,
                        limits=settings.shared_limits,
                    )

            results = await asyncio.gather(reserve(True), reserve(False), return_exceptions=True)
            charges = [result for result in results if isinstance(result, str)]
            assert len(charges) == 1
            assert any(isinstance(result, workspace_budget.WorkspaceBudgetExceeded) and expected_error in str(result) for result in results)
            async with sessions() as db:
                assert (await db.get(WorkspaceTurnBudget, identity)).calls == 1
                assert (await db.get(AgentRun, run.id)).model_call_count == 1
                assert (await db.get(ledger, (1, budget_date(now)))).tokens == 95
                assert (await db.get(ledger, (2, budget_date(now)))).tokens == 100
            async with sessions.begin() as db:
                await settle_run(db, 30, 20, 10)
            pending_summary = await reserve(False)

            next_day = now + timedelta(days=1)
            monkeypatch.setattr(workspace_budget, "shanghai_now", lambda **_: next_day)
            async with sessions.begin() as db:
                await workspace_budget.settle_workspace_model(db, 20, 15, 5, reservation_id=pending_summary)
                assert await workspace_budget.close_unknown_workspace_model_calls(db) == 1
                await settle_run(db, 10, 5, 5)
                await workspace_budget.settle_workspace_model(db, 1, 1, 0, reservation_id=charges[0])
                await reserve_model_call(db, run.id, run.lease_token, estimated_input=30, policies=policies)
            async with sessions() as db:
                assert (await db.get(ledger, (1, budget_date(now)))).tokens == 75
                assert (await db.get(ledger, (1, budget_date(next_day)))).tokens == 70

    asyncio.run(exercise())


def test_organization_daily_model_budget_is_atomic_and_keeps_original_billing_scope(tmp_path, monkeypatch):
    """两个用户竞争组织余额，拒绝时回滚用户和整轮额度，跨日按原归属结算。"""
    from datetime import datetime, timedelta

    from app.core.config import ModelBillingOrganization, get_config
    from app.models.workspace.workspace_thread import (
        ModelOrganizationDailyBudget,
        ModelUserDailyBudget,
        WorkspaceModelReservation,
        WorkspaceThread,
        WorkspaceTurnBudget,
    )
    from app.services.workspace import workspace_budget
    from app.services.runs.run_manager import ModelCallBudgetExceeded, claim_run, create_run, reserve_model_call

    config = get_config()
    monkeypatch.setattr(config, "MODEL_CALL_USER_DAILY_MAX_TOKENS", 100)
    monkeypatch.setattr(config, "MODEL_CALL_BILLING_ORGANIZATIONS", dict(
        finance=ModelBillingOrganization(owner_ids=[1, 2], daily_max_tokens=100),
        operations=ModelBillingOrganization(owner_ids=[3], daily_max_tokens=100),
    ))
    first_day = datetime(2026, 12, 6, 23, 59)
    next_day = first_day + timedelta(days=1)
    monkeypatch.setattr(workspace_budget, "shanghai_now", lambda **_: first_day)

    async def exercise():
        """使用独立事务核对两个账户、不同组织、用量重放与未知请求。"""
        async with environment(tmp_path) as (sessions, client, headers):
            _, thread_id = await create(client, headers)
            identity = (thread_id, 1)
            async with sessions.begin() as db:
                assert await workspace_budget.initialize_workspace_budget(db, *identity, before_claim=True)
                (await db.get(WorkspaceThread, thread_id)).budget_from_turn = 2
                (await db.get(WorkspaceThread, thread_id)).version = 2
                run = await claim_run(db, (await create_run(db, 2, input_text="同组织运行", agent_max_output_tokens=40)).id)
                other = await claim_run(db, (await create_run(db, 3, input_text="不同组织运行", agent_max_output_tokens=40)).id)

            async def reserve_run(target):
                """提交普通 Run 的模型预留并返回结算函数。"""
                async with sessions.begin() as db:
                    (settle,) = await reserve_model_call(db, target.id, target.lease_token, estimated_input=30)
                    return settle

            async def reserve_workspace(input_tokens, *, turn=1, routing=False):
                """提交工作区独立模型请求的预算预留。"""
                async with sessions.begin() as db:
                    return await workspace_budget.reserve_workspace_model(
                        db, (thread_id, turn), None, routing=routing, estimated_input=input_tokens, max_output=20,
                    )

            results = await asyncio.gather(reserve_run(run), reserve_workspace(50), return_exceptions=True)
            assert sum(isinstance(result, (ModelCallBudgetExceeded, workspace_budget.WorkspaceBudgetExceeded)) for result in results) == 1
            run_won = callable(results[0])
            assert run_won or isinstance(results[1], str)
            with pytest.raises(workspace_budget.WorkspaceBudgetExceeded, match="组织当日"):
                await reserve_workspace(20)
            assert await reserve_run(other)
            async with sessions() as db:
                assert (await db.get(ModelOrganizationDailyBudget, ("finance", first_day.date()))).tokens == 70
                assert (await db.get(ModelOrganizationDailyBudget, ("operations", first_day.date()))).tokens == 70
                assert (await db.get(WorkspaceTurnBudget, identity)).calls == int(not run_won)
                assert (await db.get(AgentRun, run.id)).model_call_count == int(run_won)
                assert (await db.get(ModelUserDailyBudget, (1 if run_won else 2, first_day.date()))) is None

            # 历史轮次没有整轮预算时，汇总仍预留共享额度。
            async with sessions.begin() as db:
                thread = await db.get(WorkspaceThread, thread_id)
                thread.budget_from_turn = 3
                thread.version = 3
            pending = await reserve_workspace(5, turn=2)
            monkeypatch.setattr(config, "MODEL_CALL_BILLING_ORGANIZATIONS", dict(
                operations=ModelBillingOrganization(owner_ids=[1, 2, 3], daily_max_tokens=100),
            ))
            monkeypatch.setattr(workspace_budget, "shanghai_now", lambda **_: next_day)
            async with sessions.begin() as db:
                if run_won:
                    await results[0](db, 30, 20, 10)
                    await results[0](db, 10, 5, 5)
                else:
                    await workspace_budget.settle_workspace_model(db, 30, 20, 10, reservation_id=results[1])
                    await workspace_budget.settle_workspace_model(db, 10, 5, 5, reservation_id=results[1])
                assert await workspace_budget.initialize_workspace_budget(db, thread_id, 3, before_claim=True)

            await reserve_workspace(50, turn=3, routing=True)
            async with sessions.begin() as db:
                assert await workspace_budget.close_unknown_workspace_model_calls(db) >= 1
                await workspace_budget.settle_workspace_model(db, 1, 1, 0, reservation_id=pending)
                charge = await db.get(WorkspaceModelReservation, pending)
                assert (charge.billing_organization_id, charge.organization_budget_date, charge.tokens, charge.conservative) == (
                    "finance",
                    first_day.date(),
                    25,
                    True,
                )
                assert (await db.get(ModelOrganizationDailyBudget, ("finance", first_day.date()))).tokens == 55
                assert (await db.get(ModelOrganizationDailyBudget, ("operations", first_day.date()))).tokens == 70
                assert (await db.get(ModelOrganizationDailyBudget, ("operations", next_day.date()))).tokens == 70

    asyncio.run(exercise())


@pytest.mark.parametrize("catalog_model", [True, False])
def test_run_budget_reserves_before_concurrent_requests_and_reuses_settled_balance(tmp_path, catalog_model):
    """运行额度只允许一笔并发预留，实报后归还差额，未知结算仍保留占用。"""
    from app.models.models.model_catalog import ModelCatalog
    from app.models.workspace.workspace_thread import WorkspaceModelReservation
    from app.services.runs.run_manager import TokenBudgetExceeded, claim_run, create_run, record_model_tokens, reserve_model_call
    from app.services.workspace.workspace_budget import close_unknown_workspace_model_calls

    async def exercise():
        """用独立事务竞争同一 Run，并覆盖已有实报与供应商默认输出。"""
        async with environment(tmp_path) as (sessions, _, _):
            async with sessions.begin() as db:
                model = await db.get(ModelCatalog, 1)
                model.context_window = 4000
                run = await create_run(
                    db, 1, model_id=model.id if catalog_model else None, input_text="预算测试",
                    max_total_tokens=1600, agent_max_output_tokens=None if catalog_model else 1000,
                )
                run = await claim_run(db, run.id)
                await record_model_tokens(db, run.id, run.lease_token, 200)

            async def reserve():
                """预估输入 200，按显式上限或窗口四分之一预留输出 1000。"""
                async with sessions.begin() as db:
                    (settle,) = await reserve_model_call(db, run.id, run.lease_token, estimated_input=200)
                    return settle

            results = await asyncio.gather(reserve(), reserve(), return_exceptions=True)
            assert sum(isinstance(result, TokenBudgetExceeded) for result in results) == 1
            settle = next(result for result in results if not isinstance(result, BaseException))
            async with sessions.begin() as db:
                await settle(db, 200, 120, 80)
                await record_model_tokens(db, run.id, run.lease_token, 200)
            assert await reserve()
            with pytest.raises(TokenBudgetExceeded):
                await reserve()
            async with sessions.begin() as db:
                stored = await db.get(AgentRun, run.id)
                assert stored.model_call_count == 2
                stored.lease_expires_at = stored.create_time
            async with sessions.begin() as db:
                assert await close_unknown_workspace_model_calls(db) == 1
                charges = list(await db.scalars(select(WorkspaceModelReservation).where(WorkspaceModelReservation.run_id == run.id)))
                assert sorted((row.tokens, row.settled, row.conservative) for row in charges) == [(200, True, False), (1200, False, True)]

    asyncio.run(exercise())


def test_workspace_budget_allows_exact_sqlite_cost_boundary(tmp_path):
    """清除部署上限后，SQLite 旧轮次仍按其成本快照的精确边界预留。"""
    from dataclasses import replace
    from decimal import Decimal

    from app.core.workspace_settings import WorkspaceSettings
    from app.models.models.model_catalog import ModelCatalog
    from app.models.workspace.workspace_thread import WorkspaceTurnBudget
    from app.services.workspace.workspace_budget import WorkspaceBudgetExceeded, initialize_workspace_budget, reserve_workspace_model

    from scripts.audit_workspace_budget import inspect_budget_usage

    deployment = WorkspaceSettings.capture()
    capped = replace(deployment, max_cost=Decimal("0.0048"), currency="USD")
    uncapped = replace(deployment, max_cost=None)

    async def exercise():
        """预留三次 0.0016，第四次超过成本上限。"""
        async with environment(tmp_path) as (sessions, client, headers):
            _, thread_id = await create(client, headers)
            identity = (thread_id, 1)
            model = ModelCatalog(context_window=400, input_price=Decimal(1), output_price=Decimal(3), price_currency="USD")
            async with sessions.begin() as db:
                assert await initialize_workspace_budget(db, *identity, before_claim=True, settings=capped)
            async with sessions.begin() as db:
                assert await initialize_workspace_budget(db, *identity, before_claim=True, settings=uncapped)
            for _ in range(3):
                async with sessions.begin() as db:
                    await reserve_workspace_model(db, identity, model, max_output=400, limits=uncapped.shared_limits)
            with pytest.raises(WorkspaceBudgetExceeded):
                async with sessions.begin() as db:
                    await reserve_workspace_model(db, identity, model, max_output=400, limits=uncapped.shared_limits)
            async with sessions() as db:
                budget = await db.get(WorkspaceTurnBudget, identity)
                assert (budget.calls, budget.reserved_tokens, budget.reserved_cost) == (3, 2400, Decimal("0.0048"))
                assert await inspect_budget_usage(db) == {
                    "snapshots": 1,
                    "token_limited": 0,
                    "cost_limited": 1,
                    "limited": 1,
                    "active_limited_turns": 0,
                    "limited_turns_with_pending_reservations": 1,
                }

    asyncio.run(exercise())


def test_workspace_budget_settlement_is_idempotent_and_retains_unknown_calls(tmp_path, monkeypatch):
    """小请求按实际用量退回额度，未知调用保留预留，并发重复结算只能生效一次。"""
    from datetime import timedelta
    from decimal import Decimal

    from app.core.config import get_config
    from app.models.base import shanghai_now
    from app.models.models.model_catalog import ModelCatalog
    from app.models.workspace.workspace_thread import WorkspaceModelReservation, WorkspaceThread, WorkspaceTurnBudget
    from app.services.workspace.workspace_budget import (
        WorkspaceBudgetExceeded,
        close_unknown_workspace_model_calls,
        initialize_workspace_budget,
        reserve_workspace_model,
        settle_workspace_model,
    )

    monkeypatch.setattr(get_config(), "WORKSPACE_CHAT_MAX_RESERVED_TOKENS", 650)
    monkeypatch.setattr(get_config(), "WORKSPACE_CHAT_BUDGET_CURRENCY", "USD")

    async def exercise():
        """以 200k 窗口模型模拟一笔成功响应和一笔无结果调用。"""
        async with environment(tmp_path) as (sessions, client, headers):
            _, thread_id = await create(client, headers)
            identity = (thread_id, 1)
            model = ModelCatalog(context_window=200000, input_price=Decimal(1), output_price=Decimal(3), price_currency="USD")
            async with sessions.begin() as db:
                assert await initialize_workspace_budget(db, *identity, before_claim=True)
                unknown = await reserve_workspace_model(db, identity, model, estimated_input=200, max_output=100)
                reported = await reserve_workspace_model(db, identity, model, estimated_input=200, max_output=100)

            async def settle():
                """使用独立事务重放同一供应商用量。"""
                async with sessions.begin() as db:
                    await settle_workspace_model(db, 200, 180, 20, reservation_id=reported)

            await asyncio.gather(settle(), settle())
            async with sessions.begin() as db:
                await settle_workspace_model(db, None, None, None, reservation_id=unknown)
                pending = await db.get(WorkspaceModelReservation, unknown)
                pending.expires_at = shanghai_now(naive=True) - timedelta(seconds=1)
            async with sessions.begin() as db:
                assert await close_unknown_workspace_model_calls(db) == 1
                await settle_workspace_model(db, 10, 5, 5, reservation_id=unknown)
            async with sessions() as db:
                budget = await db.get(WorkspaceTurnBudget, identity)
                pending = await db.get(WorkspaceModelReservation, unknown)
                assert (budget.calls, budget.reserved_tokens, budget.reserved_cost) == (2, 500, Decimal("0.00074"))
                assert pending.tokens == pending.estimated_tokens == 300 and pending.settled is False and pending.conservative is True
                charge = await db.get(WorkspaceModelReservation, reported)
                assert (charge.estimated_tokens, charge.estimated_cost) == (300, Decimal("0.0005"))
                assert (charge.tokens, charge.cost) == (200, Decimal("0.00024"))
            with pytest.raises(WorkspaceBudgetExceeded):
                async with sessions.begin() as db:
                    await reserve_workspace_model(db, identity, model, estimated_input=100, max_output=100)
            async with sessions.begin() as db:
                assert await reserve_workspace_model(db, identity, model, estimated_input=50, max_output=100)
                thread = await db.get(WorkspaceThread, thread_id)
                thread.budget_from_turn = 3
                assert await reserve_workspace_model(db, (thread_id, 2), model) is None
                with pytest.raises(WorkspaceBudgetExceeded, match="额度不可用"):
                    await reserve_workspace_model(db, (thread_id, 3), model)

    asyncio.run(exercise())


def test_workspace_summary_rejects_invented_amount_and_recalculates_matching_records():
    """来源编号无法为虚构金额背书，差额仅由匹配期间与口径的来源计算。"""
    from langchain_core.messages import AIMessage

    from app.core.enums import WorkspaceDeliveryContract
    from app.services.workspace.workspace_coordination import summarize_workspace

    class Summary:
        """模拟带真实来源编号的虚构摘录。"""

        async def ainvoke(self, _messages):
            """提供超出原文的金额。"""
            return AIMessage(content='[{"source":1,"quote":"合计 500 元。"}]')

    def legacy(period: str, value: str) -> list[dict]:
        """构造经迁移保存的历史六列记录。"""
        return [dict(metric="已收收入", period=period, unit="CNY", scope="已入账", value=value, line=1)]

    sources = [
        dict(name="验收｜销售台账", answer="对账项 | 已收收入 | 2026-11 | CNY | 已入账 | 12480", legacy_records=legacy("2026-11", "12480")),
        dict(answer="2026-11 已收收入（财务台账原值） | 已收收入 | 2026-11 | CNY | 已入账 | 12300", legacy_records=legacy("2026-11", "12300")),
        dict(answer="对账项 | 已收收入 | 2026-10 | CNY | 已入账 | 50", legacy_records=legacy("2026-10", "50")),
    ]
    contract = WorkspaceDeliveryContract.RECONCILIATION
    ordinary = asyncio.run(summarize_workspace(Summary(), "审核登录流程", sources, [])).answer
    assert "差额" not in ordinary
    answer = asyncio.run(summarize_workspace(Summary(), "核对账务", sources, [], delivery_contract=contract)).answer
    assert "差额 [1] − [2] 为 180" in answer and "待核实" in answer and "500" not in answer
    sources[1] = {
        "name": "新名字",
        "workspace_ledger": "财务台账",
        "answer": "\n".join([
            '{"metric":"已收收入","period":"2026-11","unit":"CNY","scope":"已入账","value":12480,"source":"销售台账"}',
            '{"metric":"已收收入","period":"2026-11","unit":"CNY","scope":"已入账","value":12300,"source":"财务台账"}',
        ]),
    }
    answer = asyncio.run(summarize_workspace(Summary(), "核对账务", sources, [], delivery_contract=contract)).answer
    assert "差额 [1] − [2] 为 180" in answer and "待核实" in answer
    sources[1]["name"] = "验收｜财务台账"
    sources[1]["workspace_ledger"] = None
    unassigned = asyncio.run(summarize_workspace(Summary(), "核对账务", sources, [], delivery_contract=contract))
    assert "差额" not in unassigned.answer and "待核实" in unassigned.answer
    assert any(item["reason"] == "原答提供多个台账且任务未绑定台账" for item in unassigned.reconciliation_missing)
    sources[1]["workspace_ledger"] = "财务台账"
    sources[2]["agent_id"] = 2
    sources.append(dict(agent_id=1, kind="evidence", answer="对账项 | 已收收入 | 2026-10 | CNY | 已入账 | 50", legacy_records=legacy("2026-10", "50")))
    answer = asyncio.run(summarize_workspace(Summary(), "核对账务", sources, [], delivery_contract=contract)).answer
    assert "差额 [1] − [2] 为 180" in answer and " 为 0" not in answer


def test_workspace_summary_preserves_valid_quotes_and_reports_provider_failure():
    """混合摘录保留可核实内容，供应商失败只返回公开分类及原答入口。"""
    from langchain_core.messages import AIMessage

    from app.services.workspace.workspace_coordination import summarize_workspace

    class Summary:
        """模拟供应商返回混合摘录或抛出异常。"""

        async def ainvoke(self, _messages):
            """先返回两种摘录，再由测试替换为超时。"""
            return AIMessage(content='[{"source_id":"other","start":0,"end":7},{"source_id":"ledger","quote":"台账净额 180 元"}]')

    class TimedOutSummary:
        """模拟汇总请求超时。"""

        async def ainvoke(self, _messages):
            """抛出包含内部信息的供应商异常。"""
            raise TimeoutError("internal provider details")

    answer = "截至本月，台账净额 180 元尚未确认。后续复核。"
    sources = [dict(run_id="ledger", answer=answer)]
    partial = asyncio.run(summarize_workspace(Summary(), "核对账务", sources, []))
    assert partial.status == "completed" and partial.rejected_excerpts == 1
    assert "截至本月，台账净额 180 元尚未确认。" in partial.answer and "后续复核" not in partial.answer
    assert len(partial.excerpt_refs) == 1
    reference = partial.excerpt_refs[0]
    assert reference["source_id"] == "ledger"
    assert answer[reference["start"]:reference["end"]] == "截至本月，台账净额 180 元尚未确认。"
    failed = asyncio.run(summarize_workspace(TimedOutSummary(), "核对账务", sources, []))
    assert failed.status == "failed" and failed.failure == "timeout"
    assert failed.answer == "摘录生成失败，可查看各成员原答。"


def test_workspace_reconciliation_normalizes_values_and_reports_missing():
    """三方金额保留差额方向，格式失败及超过上限的项目都保留原因。"""
    import json

    from app.core.enums import WorkspaceDeliveryContract
    from app.services.workspace.workspace_coordination import summarize_workspace

    def row(metric: str, value: str, *, period: str = "2026-11", unit: str = "CNY") -> str:
        """生成成员模型提交的结构化原值。"""
        return json.dumps(dict(metric=metric, period=period, unit=unit, scope="已入账", value=value), ensure_ascii=False)

    sources = [
        dict(run_id="a", answer="\n".join([row("收入", "1.2万"), row("退款率", "12%", unit="%"), row("支出", "未知")])),
        dict(run_id="b", answer="\n".join([row("收入", "12,480", period="2026年11月", unit="人民币"), row("退款率", "12", unit="百分比")])),
        dict(run_id="c", answer="\n".join([row("收入", "¥12480"), *(row(f"项目 {i}", "1") for i in range(20))])),
    ]
    summary = asyncio.run(summarize_workspace(None, "核对三方台账", sources, [], delivery_contract=WorkspaceDeliveryContract.RECONCILIATION))
    assert "[1] 12000，[2] 12480，[3] 12480" in summary.answer
    assert "[1] − [2] 为 -480，[1] − [3] 为 -480" in summary.answer
    assert any("退款率" in line and "[1] 12，[2] 12，一致" in line for line in summary.answer.splitlines())
    assert summary.reconciliation_missing[0] == dict(source=1, run_id="a", line=3, reason="原值无法解析")
    assert [item["metric"] for item in summary.reconciliation_missing[1:]] == ["项目 18", "项目 19"]


def manual_task(version: int = 1) -> dict:
    """构造可重放的指定成员发言。"""
    return {
        "mode": "manual",
        "agent_id": 1,
        "expected_version": version,
        "request_id": str(uuid4()),
        "message": "生成本月销售报表",
    }


async def finish_workspace_run(sessions, run_id: str):
    """用执行器的领域操作完成排队运行，供历史和后续轮次测试读取。"""
    async with sessions.begin() as db:
        run = await claim_run(db, run_id)
        await append_text_delta(db, run_id, run.lease_token, "服务器回答")
        await complete_run(db, run_id, run.lease_token, final_text="服务器回答")


async def create(client, headers):
    """幂等创建测试主对话并返回快照地址与 ID。"""
    identity = {
        "id": str(uuid4()),
    }
    base = "/api/v1/workspace/threads"
    assert (await client.post(base, headers=headers, json=identity)).status_code == 201
    assert (await client.post(base, headers=headers, json=identity)).status_code == 200
    return f"{base}/{identity['id']}", identity["id"]


def test_workspace_submit_and_recover(tmp_path):
    """覆盖旧入口退役、派发幂等、会话隔离、正文回读和多个轮次。"""

    async def exercise():
        """在隔离 HTTP 服务中验证已提交的任务可恢复。"""
        async with environment(tmp_path) as (sessions, client, headers):
            url, identity = await create(client, headers)
            body = manual_task()
            legacy_body = request_body(text=body["message"])
            legacy_body["threadId"] = identity
            legacy_body["forwardedProps"] = dict(agent_id=1, expected_thread_version=1)
            retired = await client.post(url + "/ag-ui", headers=headers, json=legacy_body)
            assert retired.status_code == 404 and "Deprecation" not in retired.headers and "Sunset" not in retired.headers
            response = await client.post(url + "/dispatch", headers=headers, json=body)
            assert response.status_code == 201, response.text
            replay = await client.post(url + "/dispatch", headers=headers, json=body)
            assert replay.status_code == 200 and replay.json()["data"] == response.json()["data"] == dict(turn=1)
            changed = dict(body, message=body["message"] + "2")
            assert (await client.post(url + "/dispatch", headers=headers, json=changed)).status_code == 409
            assert (await client.post(url + "/dispatch", headers=headers, json=manual_task())).status_code == 409
            snapshot = (await client.get(url, headers=headers)).json()["data"]
            assert snapshot["version"] == 2 and snapshot["title"] == body["message"]
            (turn,) = snapshot["turns"]
            assert turn["state"] == RunState.QUEUED
            await finish_workspace_run(sessions, turn["run_id"])
            agent_url = "/api/v1/agents/1"
            child = turn["session_id"]
            history = (await client.get(f"{agent_url}/ag-ui/threads/{child}", headers=headers)).json()["data"]
            assert history["messages"][-1]["content"] == "服务器回答"
            assert (await client.get(f"{agent_url}/sessions", headers=headers)).json()["data"]["total"] == 1
            direct = request_body(2)
            direct["threadId"] = child
            ordinary = await client.post(f"{agent_url}/ag-ui", headers=headers, json=direct)
            assert ordinary.status_code == 409 and "Deprecation" not in ordinary.headers
            assert (await client.post(url + "/dispatch", headers=headers, json=manual_task(2))).status_code == 201
            assert [t["turn"] for t in (await client.get(url, headers=headers)).json()["data"]["turns"]] == [1, 2]
            latest = (await client.get(url, headers=headers, params={"limit": 1})).json()["data"]
            assert [t["turn"] for t in latest["turns"]] == [2]
            assert latest["next_before"] == 2
            unchanged = (await client.get(url, headers=headers, params={"limit": 1, "cursor": latest["cursor"]})).json()["data"]
            assert unchanged == {"cursor": latest["cursor"], "unchanged": True}
            earlier = (await client.get(url, headers=headers, params={"limit": 1, "before_turn": 2})).json()["data"]
            assert [t["turn"] for t in earlier["turns"]] == [1] and earlier["next_before"] is None
            async with sessions() as db:
                assert await db.scalar(select(func.count()).select_from(AgentRun)) == 2

    asyncio.run(exercise())


def test_workspace_manual_dispatch_preserves_attachments_and_latest_agent_delivery(tmp_path, monkeypatch):
    """同一入口解释独立命令，也可提交带附件或包含新任务的指定成员请求。"""
    from langchain_core.messages import AIMessage

    from app.core.config import get_config
    from app.models.artifacts.agent_message_attachment import AgentMessageAttachment
    from app.models.workspace.workspace_thread import WorkspaceDispatch
    from app.services.runs.run_executor import execute_text_run
    from tests.test_knowledge import KnowledgeModel

    async def unexpected_plan(*args, **kwargs):
        """目录、继续与显式指定由服务端直接处理。"""
        raise AssertionError("请求不需要路由模型")

    monkeypatch.setattr("app.services.workspace.workspace_dispatch.plan_workspace_tasks", unexpected_plan)
    monkeypatch.setattr(get_config(), "ARTIFACT_STORAGE_DIR", str(tmp_path / "files"))

    async def exercise():
        """通过真实接口验证授权、事务、命令优先级和历史来源。"""
        async with environment(tmp_path) as (sessions, client, headers):
            url, _ = await create(client, headers)
            body = dict(mode="manual", expected_version=1)

            async def send(message, **props):
                """提交一个新请求，允许覆盖稳定请求 ID 或当前版本。"""
                payload = dict(body, message=message, request_id=str(uuid4())) | props
                return await client.post(url + "/dispatch", headers=headers, json=payload)

            for phrase in ("Continue", "Please go on!", "Go on, please."):
                empty = await send(phrase)
                assert empty.status_code == 200 and "没有可继续" in empty.json()["data"]["question"]
            assert "请选择" in (await send("新任务")).json()["data"]["question"]
            assert (await send("新任务", agent_id=999)).status_code == 404
            assert (await send("What agents are available?", agent_id=999)).status_code == 201
            body.update(expected_version=2, agent_id=1)
            upload = await client.post("/api/v1/artifacts/uploads", headers=headers, files=[("files", ("note.txt", b"note", "text/plain"))])
            assert upload.status_code == 201, upload.text
            artifact_id = upload.json()["data"][0]["id"]
            request_id = str(uuid4())
            first = dict(request_id=request_id, artifact_ids=[artifact_id], context_artifact_ids=[artifact_id])
            created = await send("Continue", **first)
            assert created.status_code == 201, created.text
            assert (await send("Continue", **first)).status_code == 200
            assert (await send("Changed", **first)).status_code == 409
            body["expected_version"] = 3
            assert (await send("go on")).json()["data"]["focus_turn"] == 2
            assert (await send("Continue drafting the report.")).status_code == 409
            (turn,) = (await client.get(url, headers=headers)).json()["data"]["turns"]
            assert turn["mode"] == "manual" and turn["message"] == "Continue"
            async with sessions() as db:
                attachment = await db.scalar(select(AgentMessageAttachment))
                assert attachment.artifact_id == artifact_id and attachment.included_in_context
            model = KnowledgeModel(responses=[AIMessage(content="原成员交付")])
            run = await execute_text_run(sessions, turn["run_id"], model, tmp_path / "checkpoint.db")
            assert run.state == RunState.COMPLETED
            created = await send("Continue drafting the report.")
            assert created.status_code == 201, created.text
            async with sessions() as db:
                dispatch = await db.get(WorkspaceDispatch, (url.rsplit("/", 1)[1], 3))
                assert dispatch.routing["reason_type"] == "manual_selection"
                assert dispatch.routing["source_run_ids"] == [run.id] and dispatch.coordination is None

    asyncio.run(exercise())


def test_workspace_concurrent_claim_and_revocation(tmp_path):
    """同一版本竞争仅产生一个 Run，撤权后历史与候选同时过滤。"""

    async def exercise():
        """以两个用户验证共享、竞争、回滚和隔离。"""
        async with environment(tmp_path) as (sessions, client, headers):
            async with sessions.begin() as db:
                (await db.get(AgentConfig, 1)).owner_id = 2
                db.add(AgentShare(agent_id=1, user_id=1))
            url, identity = await create(client, headers)
            malformed = dict(manual_task(), context_artifact_ids=[str(uuid4())])
            assert (await client.post(url + "/dispatch", headers=headers, json=malformed)).status_code == 400
            assert [item["id"] for item in (await client.get("/api/v1/workspace/agents", headers=headers)).json()["data"]] == [1]
            races = await asyncio.gather(*(client.post(url + "/dispatch", headers=headers, json=manual_task()) for _ in range(2)))
            assert sorted(item.status_code for item in races) == [201, 409]
            run_id = (await client.get(url, headers=headers)).json()["data"]["turns"][0]["run_id"]
            await finish_workspace_run(sessions, run_id)
            other = await client.post(
                "/api/v1/auth/login",
                json={
                    "identifier": "ag-ui-other",
                    "password": "StrongPassword123",
                },
            )
            foreign = {
                "Authorization": f"Bearer {other.json()['data']['access_token']}",
            }
            assert (await client.get(url, headers=foreign)).status_code == 404
            async with sessions.begin() as db:
                assert await db.scalar(select(func.count()).select_from(AgentSession).where(AgentSession.workspace_thread_id == identity)) == 1
                await db.delete(await db.scalar(select(AgentShare).where(AgentShare.user_id == 1)))
            assert (await client.get(url, headers=headers)).json()["data"]["turns"] == []
            assert (await client.get("/api/v1/workspace/agents", headers=headers)).json()["data"] == []
            assert (await client.post(url + "/dispatch", headers=headers, json=manual_task(2))).status_code == 404

    asyncio.run(exercise())


def test_workspace_sales_spreadsheet_tool(tmp_path, monkeypatch):
    """通过真实执行图、Worker 工具和检查点生成可下载的销售月报。"""
    from io import BytesIO

    from langchain_core.messages import AIMessage
    from openpyxl import load_workbook

    from app.core.config import get_config
    from app.services.runs.run_executor import execute_text_run
    from app.services.tools.worker_tools import make_worker_tool_resolver
    from tests.test_knowledge import KnowledgeModel

    monkeypatch.setattr(get_config(), "ARTIFACT_STORAGE_DIR", str(tmp_path / "files"))

    async def exercise():
        """只替换供应商回复，其余走工作区正式 API 和文件存储。"""
        async with environment(tmp_path) as (sessions, client, headers):
            sheet = {
                "name": "本月",
                "rows": [["部门", "销售额"], ["A销售部门", 1200]],
            }
            call = {
                "name": "create_spreadsheet_artifact",
                "args": {
                    "filename": "销售月报.xlsx",
                    "sheets": [sheet],
                },
                "id": str(uuid4()),
            }
            model = KnowledgeModel(responses=[AIMessage(content="", tool_calls=[call]), AIMessage(content="月报已完成")])

            url, _ = await create(client, headers)
            response = await client.post(url + "/dispatch", headers=headers, json=manual_task())
            assert response.status_code == 201, response.text
            turn = (await client.get(url, headers=headers)).json()["data"]["turns"][0]
            run = await execute_text_run(sessions, turn["run_id"], model, tmp_path / "checkpoint.db", resolve_tools=make_worker_tool_resolver(sessions))
            assert run.state == RunState.COMPLETED, run.failure_code
            stream = await client.get(f"/api/v1/runs/{run.id}/stream", headers=headers)
            assert stream.status_code == 200 and "create_spreadsheet_artifact" in stream.text
            history = (await client.get(f"/api/v1/agents/1/ag-ui/threads/{turn['session_id']}", headers=headers)).json()["data"]
            files = [file for item in history["messageDetails"].values() for file in item["artifacts"]]
            assert [file["filename"] for file in files] == ["销售月报.xlsx"]
            artifact_id = files[0]["artifact_id"]
            download = await client.get(f"/api/v1/artifacts/{artifact_id}/download", headers=headers)
            assert download.status_code == 200
            assert list(load_workbook(BytesIO(download.content), read_only=True).active.values) == [("部门", "销售额"), ("A销售部门", 1200)]

    asyncio.run(exercise())


def test_workspace_busy_cancel_and_duplicate_submit(tmp_path):
    """并发重复提交复用同一在途任务，取消后可在原主对话继续。"""
    async def exercise():
        """验证断线不取消任务以及主对话的忙碌边界。"""
        async with environment(tmp_path) as (_, client, headers):
            url, _ = await create(client, headers)
            original = manual_task()
            first, second = await asyncio.gather(*(client.post(url + "/dispatch", headers=headers, json=original) for _ in range(2)))
            assert sorted([first.status_code, second.status_code]) == [200, 201], (first.text, second.text)
            assert first.json()["data"] == second.json()["data"] == dict(turn=1)
            snapshot = (await client.get(url, headers=headers)).json()["data"]
            assert len(snapshot["turns"]) == 1 and snapshot["turns"][0]["state"] == RunState.QUEUED
            run_id = snapshot["turns"][0]["run_id"]
            rejected = await client.post(url + "/dispatch", headers=headers, json=manual_task(2))
            assert rejected.status_code == 409
            assert (await client.post(f"/api/v1/runs/{run_id}/cancel", headers=headers)).status_code == 200
            assert (await client.post(url + "/dispatch", headers=headers, json=manual_task(2))).status_code == 201

    asyncio.run(exercise())


def test_semantic_dispatch_single_multiple_and_clarification(tmp_path, monkeypatch):
    """以受控路由模型验证无成员 ID 的发送、澄清、批量落库、撤权与重试。"""
    import json

    from langchain_core.messages import AIMessage

    from app.models.workspace.workspace_thread import WorkspaceThread
    from app.services.workspace import workspace_routing

    class Router:
        """采集模型实际收到的候选及模式，回复预定分工。"""

        async def ainvoke(self, messages):
            """只接受已授权成员资料，模拟语义模型返回。"""
            payload = json.loads(messages[-1].content)
            assert {item["id"] for item in payload["candidates"]} == {1, 2}
            assert all("system_prompt" not in item for item in payload["candidates"])
            if payload["request"] == "帮财务统计一下":
                return AIMessage(content='{"assignments":[],"question":"请说明你要统计的业务指标。","clarify_agent_id":1}')
            assigned = [dict(agent_id=1, task="计算分地区收入")]
            if payload["mode"] == "多方协作":
                assigned.append(dict(agent_id=2, task="计算退款后的净额"))
            return AIMessage(content=json.dumps(dict(assignments=assigned, question="")))

    monkeypatch.setattr(workspace_routing, "build_chat_model", lambda *args, **kwargs: Router())

    async def exercise():
        """通过 HTTP 入口验证一条消息可以按模式选择一位或多位成员。"""
        async with environment(tmp_path) as (sessions, client, headers):
            async with sessions.begin() as db:
                db.add(AgentConfig(id=2, owner_id=1, name="财务", default_model_id=1))
                db.add(AgentConfig(id=3, owner_id=2, name="其他用户私有成员", default_model_id=1))
            for mode, count in (("auto", 1), ("collaborate", 2)):
                url, identity = await create(client, headers)
                body = dict(mode=mode, expected_version=1, request_id=str(uuid4()), message="分地区统计收入并核算退款后的净额")
                clarification = await client.post(url + "/dispatch", headers=headers, json=dict(body, message="帮财务统计一下"))
                assert clarification.json()["data"]["question"]
                assert (await client.get(url, headers=headers)).json()["data"]["turns"] == []
                result = await client.post(url + "/dispatch", headers=headers, json=body)
                assert result.status_code == 201, result.text
                assert (await client.post(url + "/dispatch", headers=headers, json=body)).status_code == 200
                assert (await client.post(url + "/dispatch", headers=headers, json=dict(body, message="替换消息"))).status_code == 409
                turns = (await client.get(url, headers=headers)).json()["data"]["turns"]
                assert len(turns) == count and {t["turn"] for t in turns} == {1}
                assert {t["mode"] for t in turns} == {mode} and {t["message"] for t in turns} == {body["message"]}
                assert len({t["run_id"] for t in turns}) == count
                async with sessions() as db:
                    assert (await db.get(WorkspaceThread, identity)).version == 2

    asyncio.run(exercise())


def test_semantic_dispatch_rolls_back_partial_batch(tmp_path, monkeypatch):
    """第二个成员在派发前失去授权时，首个子任务也不可见或执行。"""
    from app.services.workspace import workspace_dispatch
    from app.services.workspace.workspace_routing import Assignment, Decision
    from app.models.workspace.workspace_thread import WorkspaceDispatch, WorkspaceThread

    async def exercise():
        """在独立事务撤销第二个成员，验证整轮回滚后可以重试。"""
        async with environment(tmp_path) as (sessions, client, headers):
            async with sessions.begin() as db:
                db.add(AgentConfig(id=2, owner_id=2, name="复核", default_model_id=1))
                db.add(AgentShare(agent_id=2, user_id=1))

            async def choose(db, mode, message, candidates, recent, **kwargs):
                """模拟路由推理期间发生共享撤销。"""
                assert {item["id"] for item in candidates} == {1, 2}
                async with sessions.begin() as other:
                    await other.delete(await other.scalar(select(AgentShare).where(AgentShare.agent_id == 2)))
                return Decision(assignments=[Assignment(agent_id=1, task="统计"), Assignment(agent_id=2, task="核对")], question="")

            monkeypatch.setattr(workspace_dispatch, "plan_workspace_tasks", choose)
            url, identity = await create(client, headers)
            body = dict(mode="collaborate", expected_version=1, request_id=str(uuid4()), message="分别统计和核对")
            result = await client.post(url + "/dispatch", headers=headers, json=body)
            assert result.status_code == 409
            async with sessions() as db:
                assert await db.scalar(select(func.count()).select_from(AgentRun)) == 0
                assert await db.scalar(select(func.count()).select_from(WorkspaceDispatch)) == 0
                assert (await db.get(WorkspaceThread, identity)).version == 1

    asyncio.run(exercise())


def test_workspace_keyword_routing_bounds_a_1200_member_catalog(tmp_path, monkeypatch):
    """目录末尾的职责可以直接入围，完全没有命中时拒绝无界分批。"""
    import json

    from langchain_core.messages import AIMessage

    from app.core.config import get_config
    from app.core.enums import WorkspaceMode
    from app.services.workspace import workspace_routing

    class Router:
        async def ainvoke(self, messages):
            candidates = json.loads(messages[-1].content)["candidates"]
            assert [member["id"] for member in candidates] == [1200]
            assert candidates[0]["capability_notes"] == ["退款金额复核"]
            return AIMessage(content='{"assignments":[{"agent_id":1200,"task":"核对退款"}],"question":""}')

    async def notes(_db, actor_id, agent_ids):
        assert actor_id == 1 and len(agent_ids) == 1200
        return {1200: ["退款金额复核"]}

    monkeypatch.setattr(get_config(), "WORKSPACE_CHAT_ROUTING_EMBEDDING_MODEL_ID", None)
    monkeypatch.setattr(workspace_routing, "workspace_capability_notes", notes)
    monkeypatch.setattr(workspace_routing, "build_chat_model", lambda *args, **kwargs: Router())

    async def exercise():
        async with environment(tmp_path) as (sessions, _, _), sessions() as db:
            members = [dict(id=index, name=f"成员{index}", description="处理业务") for index in range(1, 1201)]
            result = await workspace_routing.plan_workspace_tasks(db, WorkspaceMode.AUTO, "请复核退款金额", members, [], actor_id=1)
            assert [item.agent_id for item in result.assignments] == [1200]
            assert result.recall["strategy"] == "keyword" and result.recall["model_calls"] == 1
            missed = await workspace_routing.plan_workspace_tasks(db, WorkspaceMode.COLLABORATE, "查天气", members, [], actor_id=1)
            assert missed.question and not missed.assignments and missed.recall["model_calls"] == 0

    asyncio.run(exercise())


def test_router_large_catalog_and_unknown_candidates(tmp_path, monkeypatch):
    """验证远端页语义候选进入最终选择，伪造 ID 会阻止执行。"""
    import json
    from types import SimpleNamespace

    import pytest
    from langchain_core.messages import AIMessage

    from app.core.config import get_config
    from app.core.custom_exception import CustomException
    from app.core.enums import WorkspaceMode
    from app.models.models.model_catalog import ModelCatalog
    from app.models.models.provider_connection import ProviderConnection
    from app.services.workspace import workspace_routing

    class Router:
        """模拟从大目录末页命中抽象名称的角色。"""

        invalid = False

        async def ainvoke(self, messages):
            """记录每个批次，只保留职责合适的成员。"""
            candidates = json.loads(messages[1].content)["candidates"]
            assert len(candidates) <= workspace_routing.BATCH_SIZE
            selected = [item["id"] for item in candidates if item["description"] == "负责核账"]
            if self.invalid:
                selected = [999]
            assignments = [dict(agent_id=i, task="核对到账") for i in selected]
            return AIMessage(content=json.dumps(dict(assignments=assignments, question="")))

    async def exercise():
        """在隔离目录中检查逐批筛选以及模型越界返回。"""
        async with environment(tmp_path) as (sessions, _, _), sessions() as db:
            router = Router()
            monkeypatch.setattr(workspace_routing, "build_chat_model", lambda *args, **kwargs: router)
            members = [dict(id=i, name=f"角色{i}", description="编写文案" if i < 100 else "负责核账") for i in range(1, 101)]
            result = await workspace_routing.plan_workspace_tasks(db, WorkspaceMode.AUTO, "帮我看下实收款对不对", members, [])
            assert [item.agent_id for item in result.assignments] == [100]
            assert result.recall == {
                "catalog_size": 100,
                "shortlist_size": 1,
                "shortlist_ids": [100],
                "model_calls": 6,
                "strategy": "batched",
            }
            assert "recall" not in result.model_dump()
            router.invalid = True
            with pytest.raises(CustomException):
                await workspace_routing.plan_workspace_tasks(db, WorkspaceMode.AUTO, "核对到账", members[:1], [])
            router.invalid = False

            monkeypatch.setattr(get_config(), "WORKSPACE_CHAT_ROUTING_EMBEDDING_MODEL_ID", 1)
            embedding_calls = []

            async def embedding_model(db, _id):
                """返回确定的向量空间配置供正式召回入口使用。"""
                return await db.get(ModelCatalog, 1), await db.get(ProviderConnection, 1)

            async def embed(_model, _provider, texts, *, dimensions, timeout_limit=None):
                """让语义索引命中末尾成员并记录哪些资料重新生成。"""
                embedding_calls.append(tuple(texts))
                return SimpleNamespace(tokens=1, vectors=[[1, 0] if "核" in text else [0, 1] for text in texts])

            monkeypatch.setattr(workspace_routing, "load_embedding_model", embedding_model)
            monkeypatch.setattr(workspace_routing, "embed_texts", embed)
            await db.commit()
            result = await workspace_routing.plan_workspace_tasks(db, WorkspaceMode.AUTO, "核对到账", members, [], actor_id=1)
            assert [item.agent_id for item in result.assignments] == [100]
            assert result.recall["hybrid"] and result.recall["model_calls"] == 1
            assert result.recall["shortlist_size"] == 8 and result.recall["shortlist_ids"][0] == 100
            assert result.recall["embedding_calls"] == 8
            monkeypatch.setattr(get_config(), "WORKSPACE_CHAT_ROUTING_TOP_K", 4)
            embedding_calls.clear()
            members[0] = dict(members[0], description="负责核账")
            result = await workspace_routing.plan_workspace_tasks(db, WorkspaceMode.AUTO, "核对到账", members, [], actor_id=1)
            assert {item.agent_id for item in result.assignments} == {1, 100}
            assert result.recall["shortlist_size"] == 4 and result.recall["model_calls"] == 1
            assert embedding_calls == [("角色1 负责核账",), ("核对到账",)]

            # 1200 位冷候选不能回到 50 次文本初筛，词法命中应保留在向量候选中。
            embedding_calls.clear()
            large_directory = [
                dict(id=i, name=f"合同成员{i}", description="编写文案" if i < 1200 else "负责核账")
                for i in range(1, 1201)
            ]
            result = await workspace_routing.plan_workspace_tasks(db, WorkspaceMode.AUTO, "跨境结算核账", large_directory, [], actor_id=1)
            assert [item.agent_id for item in result.assignments] == [1200]
            assert result.recall["model_calls"] == 1 and result.recall["embedding_calls"] == 2
            assert embedding_calls == [("合同成员1200 负责核账",), ("跨境结算核账",)]
            reduced_catalog = large_directory[:-1]
            result = await workspace_routing.plan_workspace_tasks(db, WorkspaceMode.AUTO, "跨境结算核账", reduced_catalog, [], actor_id=1)
            assert result.assignments == [] and 1200 not in result.recall["shortlist_ids"]

            broad_directory = [
                dict(id=i, name=f"职责成员{i}", description="联系码头" if i <= 200 else "负责核账" if i == 1200 else "审阅书稿")
                for i in range(1, 1201)
            ]
            question = "码头的核账"
            cold = await workspace_routing.plan_workspace_tasks(db, WorkspaceMode.AUTO, question, broad_directory, [], actor_id=1)
            assert cold.recall["embedding_calls"] == 9 and 1200 in cold.recall["shortlist_ids"]
            embedding_calls.clear()
            repeated = await workspace_routing.plan_workspace_tasks(db, WorkspaceMode.AUTO, question, broad_directory, [], actor_id=1)
            assert repeated.recall["shortlist_ids"] == cold.recall["shortlist_ids"]
            assert embedding_calls == [(question,)]

            async def unavailable(*_args, **_kwargs):
                """模拟嵌入服务失败，确认回退仍覆盖原目录末批。"""
                raise TimeoutError("嵌入服务超时")

            monkeypatch.setattr(workspace_routing, "embed_texts", unavailable)
            result = await workspace_routing.plan_workspace_tasks(db, WorkspaceMode.AUTO, "核对到账", members, [], actor_id=1)
            assert {item.agent_id for item in result.assignments} == {1, 100}
            assert result.recall["hybrid"] is False and result.recall["embedding_calls"] == 1
            assert result.recall["model_calls"] == 6

    asyncio.run(exercise())


def test_auto_chat_with_model_switch_history_and_file(tmp_path, monkeypatch):
    """未匹配和候选为空都能聊天，切换模型后保留上下文并生成真实文件。"""
    from io import BytesIO

    from langchain_core.messages import AIMessage
    from openpyxl import load_workbook

    from app.core.config import get_config
    from app.models.models.model_catalog import ModelCatalog
    from app.services.workspace import workspace_routing
    from app.services.runs.run_executor import execute_text_run
    from app.services.tools.worker_tools import make_worker_tool_resolver
    from tests.test_knowledge import KnowledgeModel

    class Router:
        """模拟之前将问候误判为业务澄清的模型返回。"""

        async def ainvoke(self, messages):
            """返回没有对应成员的通用澄清。"""
            assert "在吗？" in messages[-1].content
            return AIMessage(content='{"assignments":[],"question":"请说明需要办理的具体业务事项。"}')

    class FileModel(KnowledgeModel):
        """保留正常工具调用并核对实际模型收到的对话历史。"""

        def _generate(self, messages, *args, **kwargs):
            """核对切换模型后仍有首轮问题和回答。"""
            contents = [item.content for item in messages]
            assert "在吗？" in contents and "在的，随时可以聊天。" in contents
            return super()._generate(messages, *args, **kwargs)

    monkeypatch.setattr(workspace_routing, "build_chat_model", lambda *args, **kwargs: Router())
    monkeypatch.setattr(get_config(), "ARTIFACT_STORAGE_DIR", str(tmp_path / "files"))

    async def exercise():
        """通过工作区 HTTP 入口、执行图及下载接口验证两轮普通对话。"""
        async with environment(tmp_path) as (sessions, client, headers):
            url, _ = await create(client, headers)
            selected = (await client.get("/api/v1/workspace/models", headers=headers)).json()["data"]
            assert [item["id"] for item in selected] == [1]
            body = dict(mode="auto", expected_version=1, request_id=str(uuid4()), message="在吗？")
            response = await client.post(url + "/dispatch", headers=headers, json=body)
            assert response.status_code == 201, response.text
            assert (await client.post(url + "/dispatch", headers=headers, json=body)).status_code == 200
            chat = (await client.get(url, headers=headers)).json()["data"]
            (first,) = chat["turns"]
            assert first["agent_id"] is None and first["model_id"] == 1
            assert (await client.delete(url, headers=headers, params=dict(expected_version=2))).status_code == 409
            assert (await client.post(url + "/dispatch", headers=headers, json=manual_task(2))).status_code == 409
            tools = make_worker_tool_resolver(sessions)
            checkpoint = tmp_path / "checkpoint.db"
            model = KnowledgeModel(responses=[AIMessage(content="在的，随时可以聊天。")])
            run = await execute_text_run(sessions, first["run_id"], model, checkpoint, resolve_tools=tools)
            assert run.state == RunState.COMPLETED, run.failure_code
            async with sessions.begin() as db:
                (await db.get(AgentConfig, 1)).enabled = False
                db.add(
                    ModelCatalog(
                        id=2,
                        provider_id=1,
                        external_id="second",
                        display_name="第二个模型",
                        capabilities=["text", "tools"],
                        verified_capabilities=["text", "tools"],
                        context_window=8192,
                        creator_id=1,
                    ),
                )
            changed = await client.put(url, headers=headers, json=dict(expected_version=2, model_id=2))
            assert changed.status_code == 200, changed.text
            assert (await client.get(url, headers=headers)).json()["data"]["model_id"] == 2
            follow_up = dict(body, expected_version=3, request_id=str(uuid4()), message="把刚才的问答整理成可下载的 Excel 文件")
            submitted = await client.post(url + "/dispatch", headers=headers, json=follow_up)
            assert submitted.status_code == 201, submitted.text
            turns = (await client.get(url, headers=headers)).json()["data"]["turns"]
            assert [item["model_id"] for item in turns] == [1, 2]
            call = {
                "name": "create_spreadsheet_artifact",
                "id": str(uuid4()),
                "args": dict(filename="对话.xlsx", sheets=[dict(name="问答", rows=[["问题", "在吗？"], ["回答", "在的，随时可以聊天。"]])]),
            }
            file_model = FileModel(responses=[AIMessage(content="", tool_calls=[call]), AIMessage(content="已生成问答文件。")])
            run = await execute_text_run(sessions, turns[-1]["run_id"], file_model, checkpoint, resolve_tools=tools)
            assert run.state == RunState.COMPLETED, run.failure_code
            history = await client.get(f"/api/v1/runs/{run.id}/messages", headers=headers)
            files = history.json()["data"][-1]["artifacts"]
            assert [item["filename"] for item in files] == ["对话.xlsx"]
            download = await client.get(f"/api/v1/artifacts/{files[0]['artifact_id']}/download", headers=headers)
            assert download.status_code == 200
            assert list(load_workbook(BytesIO(download.content), read_only=True).active.values) == [
                ("问题", "在吗？"),
                ("回答", "在的，随时可以聊天。"),
            ]

    asyncio.run(exercise())


def test_workspace_conversation_lifecycle(tmp_path):
    """会话管理受所有权和版本约束，归档可恢复，删除保留运行记录。"""

    async def exercise():
        """验证归档列表、派发、恢复、删除及已命名首轮。"""
        async with environment(tmp_path) as (sessions, client, headers):
            url, identity = await create(client, headers)
            sign_in = await client.post("/api/v1/auth/login", json=dict(identifier="ag-ui-other", password="StrongPassword123"))
            foreign = {"Authorization": f"Bearer {sign_in.json()['data']['access_token']}"}
            assert (await client.put(url, headers=foreign, json=dict(expected_version=1, title="越权修改"))).status_code == 404
            assert (await client.delete(url, headers=foreign, params=dict(expected_version=1))).status_code == 404
            renamed = await client.put(url, headers=headers, json=dict(expected_version=1, title="  业务记录  "))
            assert renamed.status_code == 200 and renamed.json()["data"]["title"] == "业务记录"
            assert (await client.put(url, headers=headers, json=dict(expected_version=1, archived=True))).status_code == 409
            assert (await client.put(url, headers=headers, json=dict(expected_version=2, archived=True))).status_code == 200
            base = "/api/v1/workspace/threads"
            assert (await client.get(base, headers=headers)).json()["data"] == []
            assert (await client.get(base + "?archived=true", headers=headers)).json()["data"][0]["id"] == identity
            dispatch = dict(mode="auto", expected_version=3, request_id=str(uuid4()), message="在吗？")
            assert (await client.post(url + "/dispatch", headers=headers, json=dispatch)).status_code == 409
            assert (await client.post(url + "/dispatch", headers=headers, json=manual_task(3))).status_code == 409
            assert (await client.put(url, headers=headers, json=dict(expected_version=3, archived=False))).status_code == 200
            assert (await client.post(url + "/dispatch", headers=headers, json=manual_task(4))).status_code == 201
            snapshot = (await client.get(url, headers=headers)).json()["data"]
            assert snapshot["title"] == "业务记录"
            session_id = snapshot["turns"][0]["session_id"]
            run_id = snapshot["turns"][0]["run_id"]
            await finish_workspace_run(sessions, run_id)
            assert (await client.delete(url, headers=headers, params=dict(expected_version=4))).status_code == 409
            assert (await client.delete(url, headers=headers, params=dict(expected_version=5))).status_code == 200
            assert (await client.get(url, headers=headers)).status_code == 404
            assert (await client.get(base + "?archived=true", headers=headers)).json()["data"] == []
            assert (await client.get(f"/api/v1/agents/1/ag-ui/threads/{session_id}", headers=headers)).status_code == 404
            assert (await client.get(f"/api/v1/runs/{run_id}/messages", headers=headers)).status_code == 200

    asyncio.run(exercise())


def test_workspace_model_tool_read_requires_approval(tmp_path, monkeypatch):
    """普通对话默认启用的上传文件读取仍需单次审批，且审批必须属于当前主对话。"""
    from langchain_core.messages import AIMessage

    from app.core.config import get_config
    from app.services.runs.run_executor import execute_text_run
    from app.services.tools.worker_tools import make_worker_tool_resolver
    from tests.test_knowledge import KnowledgeModel

    monkeypatch.setattr(get_config(), "ARTIFACT_STORAGE_DIR", str(tmp_path / "files"))

    async def exercise():
        """上传文本、等待审批、拒绝错误会话提交并恢复运行。"""
        async with environment(tmp_path) as (sessions, client, headers):
            async with sessions.begin() as db:
                (await db.get(AgentConfig, 1)).enabled = False
            upload = await client.post("/api/v1/artifacts/uploads", headers=headers, files=[("files", ("note.txt", b"private note", "text/plain"))])
            assert upload.status_code == 201, upload.text
            artifact_id = upload.json()["data"][0]["id"]
            url, _ = await create(client, headers)
            other_url, _ = await create(client, headers)
            body = dict(mode="auto", expected_version=1, request_id=str(uuid4()), message="帮我读取 note.txt", artifact_ids=[artifact_id])
            assert (await client.post(url + "/dispatch", headers=headers, json=body)).status_code == 201
            (turn,) = (await client.get(url, headers=headers)).json()["data"]["turns"]
            run_id = turn["run_id"]
            call = {
                "name": "read_session_file",
                "args": dict(artifact_id=artifact_id),
                "id": str(uuid4()),
            }
            model = KnowledgeModel(responses=[AIMessage(content="", tool_calls=[call]), AIMessage(content="文件已读取")])
            checkpoint = tmp_path / "checkpoint.db"
            tools = make_worker_tool_resolver(sessions)
            run = await execute_text_run(sessions, run_id, model, checkpoint, resolve_tools=tools)
            assert run.state == RunState.WAITING_FOR_APPROVAL and run.tool_call_count == 0
            approval = (await client.get(f"/api/v1/runs/{run_id}/approval", headers=headers)).json()["data"]
            assert approval["actions"][0]["resource_id"] == artifact_id and "private note" not in str(approval)
            payload = dict(approval_id=approval["id"], decision="approve")
            suffix = f"/runs/{run_id}/approval"
            assert (await client.post(other_url + suffix, headers=headers, json=payload)).status_code == 404
            assert (await client.post(url + suffix, headers=headers, json=payload)).status_code == 200
            run = await execute_text_run(sessions, run_id, model, checkpoint, resolve_tools=tools, resume=True)
            assert run.state == RunState.COMPLETED and run.tool_call_count == 1

    asyncio.run(exercise())


def test_workspace_runs_dependent_roles_in_order(tmp_path, monkeypatch):
    """同一轮按需求、实现、测试依次运行，并把产出传给后续 Agent。"""
    import json

    import pytest
    from langchain_core.messages import AIMessage

    from app.services.workspace import workspace_routing
    from app.models.models.model_catalog import ModelCatalog
    from app.services.runs.run_dispatcher import dispatch_next_run
    from app.services.runs.run_manager import RunConflictError, claim_run
    from app.services.tools.tool_registry import ToolContext
    from app.services.workspace.workspace_handoff import MAX_HANDOFF_CHARACTERS, workspace_delivery_tool, workspace_handoff_text
    from tests.test_knowledge import KnowledgeModel

    implementation = "实现代码：def total(): return 42\n" + "\x01\\" * 4200 + "实现结尾"
    requirements = "验收要求：总额为 42\n" + "需求说明" * 500 + "需求结尾"

    class Router:
        """模拟路由模型按业务职责返回有依赖的成员。"""

        async def ainvoke(self, messages):
            """返回按任务顺序排列的分工，成员编号与顺序不同。"""
            data = json.loads(messages[-1].content)
            assert {agent["id"] for agent in data["candidates"]} == {1, 2, 3}
            return AIMessage(
                content=json.dumps(dict(
                    execution="sequential",
                    assignments=[dict(agent_id=3, task="整理需求"), dict(agent_id=1, task="实现代码"), dict(agent_id=2, task="测试代码")],
                    question="",
                )),
            )

    class StageModel(KnowledgeModel):
        """检查本阶段收到的上下文并返回固定结果。"""

        required_text: list[str]

        def _generate(self, messages, *args, **kwargs):
            """验证上游原文实际进入模型请求。"""
            content = str([item.content for item in messages])
            assert all(text in content for text in self.required_text)
            return super()._generate(messages, *args, **kwargs)

    monkeypatch.setattr(workspace_routing, "build_chat_model", lambda *args, **kwargs: Router())

    async def exercise():
        """两种模式均经 HTTP 提交，并由正式 Worker 调度逐个执行。"""
        async with environment(tmp_path) as (sessions, client, headers):
            async with sessions.begin() as db:
                (await db.get(AgentConfig, 1)).name = "开发工程师"
                (await db.get(ModelCatalog, 1)).context_window = 128_000
                db.add_all([
                    AgentConfig(id=2, owner_id=1, name="测试工程师", default_model_id=1),
                    AgentConfig(id=3, owner_id=1, name="产品经理", default_model_id=1),
                ])
            for mode in ("auto", "collaborate"):
                url, _ = await create(client, headers)
                body = dict(mode=mode, expected_version=1, request_id=str(uuid4()), message="现在收到一个需求，需要开发一个登录功能。")
                response = await client.post(url + "/dispatch", headers=headers, json=body)
                assert response.status_code == 201, response.text
                assert (await client.post(url + "/dispatch", headers=headers, json=body)).status_code == 200
                snapshot = (await client.get(url, headers=headers)).json()["data"]
                assert [item["name"] for item in snapshot["turns"]] == ["产品经理", "开发工程师", "测试工程师"]
                assert [item["step"] for item in snapshot["turns"]] == [1, 2, 3]
                assert [item["waiting_for_predecessor"] for item in snapshot["turns"]] == [False, True, True]
                async with sessions.begin() as db:
                    with pytest.raises(RunConflictError, match="前置任务尚未完成"):
                        await claim_run(db, snapshot["turns"][-1]["run_id"])

                async def resolve_model(db, run, **kwargs):
                    """用包含唯一标记的文本验证交接方向和顺序。"""
                    results = {
                        3: (requirements, []),
                        1: (implementation, ["验收要求：总额为 42"]),
                        2: ("测试完成", ["验收要求：总额为 42", "def total(): return 42"]),
                    }
                    answer, required = results[run.agent_id]
                    if run.agent_id == 2:
                        first_id, second_id, _ = [item["run_id"] for item in snapshot["turns"]]
                        handoff = await workspace_handoff_text(db, run)
                        assert len(handoff) <= MAX_HANDOFF_CHARACTERS
                        assert first_id in handoff and second_id in handoff
                        assert "需求结尾" not in handoff and "实现结尾" not in handoff
                        reader = workspace_delivery_tool(ToolContext(sessions, run.id, run.owner_id, run.lease_token))
                        first_page = await reader.ainvoke(dict(source_run_id=second_id))
                        page = json.loads(first_page.splitlines()[1])["content"]
                        assert page["next_offset"] == 8192
                        tail = await reader.ainvoke(dict(source_run_id=second_id, offset=page["next_offset"]))
                        last_page = json.loads(tail.splitlines()[1])["content"]
                        assert last_page["next_offset"] is None
                        assert last_page["excerpt"].endswith("实现结尾")
                        assert await reader.ainvoke(dict(source_run_id=run.id)) == "前序交付未授权或来源不存在"
                    return StageModel(responses=[AIMessage(content=answer)], required_text=required)

                for agent_id in (3, 1, 2):
                    run = await dispatch_next_run(sessions, tmp_path / "checkpoint.db", resolve_model=resolve_model)
                    assert run and (run.agent_id, run.state) == (agent_id, RunState.COMPLETED), run and run.failure_code
                assert await dispatch_next_run(sessions, tmp_path / "checkpoint.db", resolve_model=resolve_model) is None

            url, _ = await create(client, headers)
            cancelled = dict(body, request_id=str(uuid4()))
            assert (await client.post(url + "/dispatch", headers=headers, json=cancelled)).status_code == 201
            steps = (await client.get(url, headers=headers)).json()["data"]["turns"]
            assert (await client.post(f"/api/v1/runs/{steps[0]['run_id']}/cancel", headers=headers)).status_code == 200
            steps = (await client.get(url, headers=headers)).json()["data"]["turns"]
            assert all(step["state"] == RunState.CANCELLED for step in steps)
            assert all(step["failure_code"] == "workspace_dependency_failed" for step in steps[1:])
            assert await dispatch_next_run(sessions, tmp_path / "checkpoint.db", resolve_model=resolve_model) is None

    asyncio.run(exercise())


def test_worker_coordinates_independent_workspace_turns_concurrently(tmp_path, monkeypatch):
    """两轮汇总同时等待模型，第三轮在空出汇总槽位后继续。"""
    from app.cli import run_worker as worker_module
    from app.core.enums import WorkspaceCoordination
    from app.core.workspace_settings import WorkspaceSettings
    from app.models.workspace.workspace_thread import WorkspaceDispatch, WorkspaceThread
    from app.services.workspace import workspace_coordination
    from app.services.runs.run_manager import RunDefaults

    async def exercise():
        """用持久化轮次验证并发上限、补位及租约发布。"""
        async with environment(tmp_path) as (sessions, _client, _headers):
            turn_ids = ("summary-1", "summary-2", "summary-3")
            async with sessions.begin() as db:
                for turn_id in turn_ids:
                    db.add(WorkspaceThread(id=turn_id, owner_id=1, title=turn_id))
                    db.add(
                        WorkspaceDispatch(
                            thread_id=turn_id,
                            turn=1,
                            request_id=str(uuid4()),
                            fingerprint="0" * 64,
                            mode="collaborate",
                            message=turn_id,
                            coordination=WorkspaceCoordination.PENDING,
                        ),
                    )
            arrived = asyncio.Queue()
            release = {turn_id: asyncio.Event() for turn_id in turn_ids}

            async def summarize(_model, request, _sources, _missing, **_options):
                """在汇总调用边界暂停，并为每轮提供独立应答。"""
                arrived.put_nowait(request)
                await release[request].wait()
                return workspace_coordination.WorkspaceSummary(f"汇总 {request}", workspace_coordination.WorkspaceSummaryStatus.COMPLETED)

            monkeypatch.setattr(workspace_coordination, "summarize_workspace", summarize)
            monkeypatch.setattr(worker_module, "AsyncSessionLocal", sessions)
            config = worker_module.get_config().model_copy(
                update={
                    "WORKER_WORKSPACE_COORDINATION_CONCURRENCY": 2,
                    "AGENT_DEFAULT_MODEL_TIMEOUT_SECONDS": 83,
                },
            )
            coordinate = worker_module.coordinate_workspace_turn

            async def coordinate_with_defaults(sessions, *, defaults, settings):
                """核对 Worker 注入的运行默认值与工作区配置，再执行真实汇总。"""
                assert defaults == RunDefaults.capture(config)
                assert settings == WorkspaceSettings.capture(config)
                return await coordinate(sessions, defaults=defaults, settings=settings)

            monkeypatch.setattr(worker_module, "coordinate_workspace_turn", coordinate_with_defaults)
            async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
                worker = tasks.create_task(
                    worker_module.run_worker(tmp_path / "checkpoint.db", idle_seconds=0.05, artifact_path=tmp_path / "artifacts", config=config),
                )
                first, second, third = turn_ids
                assert {await arrived.get(), await arrived.get()} == {first, second}
                async with sessions() as db:
                    assert (await db.get(WorkspaceDispatch, (third, 1))).lease_token is None
                release[second].set()
                assert await arrived.get() == third
                async with sessions() as db:
                    assert (await db.get(WorkspaceDispatch, (first, 1))).lease_token is not None
                    assert (await db.get(WorkspaceDispatch, (second, 1))).coordination == WorkspaceCoordination.COMPLETED
                release[first].set()
                release[third].set()
                while True:
                    async with sessions() as db:
                        turns = (await db.scalars(select(WorkspaceDispatch).where(WorkspaceDispatch.thread_id.in_(turn_ids)))).all()
                        if all(turn.coordination == WorkspaceCoordination.COMPLETED for turn in turns):
                            for turn in turns:
                                assert turn.lease_token is None and turn.summary["answer"] == f"汇总 {turn.thread_id}"
                            break
                    await asyncio.sleep(0.05)
                assert arrived.empty()
                worker.cancel()

    asyncio.run(exercise())


def test_workspace_evidence_and_review_are_durable(tmp_path, monkeypatch):
    """用正式 Worker 工具验证补证、复核、租约竞争及结果汇总。"""
    from langchain_core.messages import AIMessage

    from app.core.enums import WorkspaceDeliveryContract
    from app.models.workspace.workspace_thread import WorkspaceDispatch
    from app.services.workspace import workspace_coordination, workspace_routing
    from app.services.runs.run_dispatcher import dispatch_next_run
    from app.services.tools.worker_tools import make_worker_tool_resolver
    from tests.test_knowledge import KnowledgeModel

    async def plan(*args, **kwargs):
        """安排销售与财务，两方先独立交付。"""
        return workspace_routing.Decision(
            assignments=[workspace_routing.Assignment(agent_id=1, task="查销售额"), workspace_routing.Assignment(agent_id=2, task="对账")],
            question="",
            allow_followup=True,
            delivery_contract=WorkspaceDeliveryContract.RECONCILIATION,
        )

    class Summary:
        """返回带来源的汇总结果。"""

        async def ainvoke(self, messages):
            """确认补证和复核的实际交付进入汇总。"""
            assert "凭据 R17" in messages[-1].text and "差额核实为 20" in messages[-1].text
            return AIMessage(content='[{"source":4,"quote":"差额核实为 20。"}]')

    monkeypatch.setattr("app.services.workspace.workspace_dispatch.plan_workspace_tasks", plan)
    monkeypatch.setattr(workspace_coordination, "build_chat_model", lambda *args, **kwargs: Summary())

    async def exercise():
        """验证重放只保留一对追加任务且整轮有序完成。"""
        async with environment(tmp_path) as (sessions, client, headers):
            async with sessions.begin() as db:
                (await db.get(AgentConfig, 1)).name = "销售"
                db.add(AgentConfig(id=2, owner_id=1, name="财务", default_model_id=1, workspace_ledger="财务台账"))
            agent_url = "/api/v1/agents/1"
            agent = (await client.get(agent_url, headers=headers)).json()["data"]
            update = await client.put(agent_url, headers=headers, json=dict(expected_version=agent["version"], workspace_ledger=" 销售台账 "))
            assert update.status_code == 200 and update.json()["data"]["workspace_ledger"] == "销售台账"
            url, thread_id = await create(client, headers)
            body = dict(mode="collaborate", expected_version=1, request_id=str(uuid4()), message="查明差额原因，需要时补证并复核")
            assert (await client.post(url + "/dispatch", headers=dict(headers, **{"X-Request-ID": "reconciliation-7"}), json=body)).status_code == 201
            replayed = await client.post(url + "/dispatch", headers=dict(headers, **{"X-Request-ID": "reconciliation-retry"}), json=body)
            assert replayed.status_code == 200 and replayed.headers["x-request-id"] == "reconciliation-retry"
            async with sessions.begin() as db:
                dispatch = await db.get(WorkspaceDispatch, (thread_id, 1))
                assert [item["workspace_ledger"] for item in dispatch.routing["assignments"]] == ["销售台账", "财务台账"]
            changed = await client.put(agent_url, headers=headers, json=dict(expected_version=agent["version"] + 1, workspace_ledger="新台账"))
            assert changed.status_code == 200
            tool_call = dict(
                name="request_workspace_evidence",
                args=dict(target_agent_id=1, metric="退款额", period="本月", scope="入账日期", missing_item="退款凭据"),
                id="refund-evidence",
            )
            async def resolve(db, run, **kwargs):
                """为每个正式运行提供受控的供应商应答。"""
                if run.workspace_predecessor_id:
                    return KnowledgeModel(responses=[AIMessage(content="差额核实为 20。")])
                if run.workspace_step:
                    return KnowledgeModel(responses=[AIMessage(content=(
                        '凭据 R17，退款于本月入账，退款额 20。\n'
                        '{"metric":"退款额","period":"本月","unit":"CNY","scope":"入账日期","value":20,"source":"销售台账"}\n'
                        '{"metric":"退款额","period":"本月","unit":"CNY","scope":"入账日期","value":88,"source":"新台账"}'
                    ))])
                if run.agent_id == 2:
                    return KnowledgeModel(responses=[AIMessage(content="", tool_calls=[tool_call]), AIMessage(content="初查差额为 20，等待退款凭证。")])
                return KnowledgeModel(responses=[AIMessage(content="初查销售额为 100。")])

            async def run_next():
                """由正常队列领取并执行一个工作区成员。"""
                run = await dispatch_next_run(sessions, tmp_path / "checkpoint.db", resolve_model=resolve, resolve_tools=make_worker_tool_resolver(sessions))
                assert run and run.state == RunState.COMPLETED, run and run.failure_code
                return run

            first, second = await run_next(), await run_next()
            pending = (await client.get(url, headers=headers)).json()["data"]["coordination"]["1"]
            requester = first if first.agent_id == 2 else second
            assert pending["followup"]["requester_run_id"] == requester.id
            assert pending["followup"]["state"] == "requested"
            assert pending["followup"]["question"] == "指标：退款额\n期间：本月\n口径：入账日期\n缺失项：退款凭据"
            assert (await client.post(url + "/dispatch", headers=headers, json=dict(body, expected_version=2, request_id=str(uuid4())))).status_code == 409
            results = await asyncio.gather(*(workspace_coordination.coordinate_workspace_turn(sessions) for _ in range(2)))
            assert results.count(True) == 1
            working = (await client.get(url, headers=headers)).json()["data"]
            assert len(working["turns"]) == 4
            assert working["turns"][-1]["waiting_for_predecessor"] is True
            evidence, review = await run_next(), await run_next()
            assert {run.request_id for run in (first, second, evidence, review)} == {"reconciliation-7"}
            assert set(evidence.workspace_source_ids) == {first.id, second.id}
            assert review.workspace_predecessor_id == evidence.id
            assert evidence.workspace_ledger == "销售台账" and review.workspace_ledger == "财务台账"
            results = await asyncio.gather(*(workspace_coordination.coordinate_workspace_turn(sessions) for _ in range(2)))
            assert results.count(True) == 1
            finished = (await client.get(url, headers=headers)).json()["data"]
            assert finished["coordination"]["1"]["state"] == "completed"
            assert "差额核实为 20" in finished["coordination"]["1"]["summary"]["answer"]
            summary = finished["coordination"]["1"]["summary"]
            assert {item["run_id"] for item in summary["sources"]} == {first.id, second.id, evidence.id, review.id}
            assert [(row["run_id"], row["source_label"], row["value"]) for row in summary["reconciliation"]] == [(evidence.id, "销售台账", "20")]
            assert summary["reconciliation_missing"] == [dict(source=3, run_id=evidence.id, line=3, reason="原值台账与派发绑定不符")]

    asyncio.run(exercise())


def test_workspace_history_sources_redact_after_revocation(tmp_path, monkeypatch):
    """后续轮次读取历史答复，撤权时同时隐藏汇总、衍生答复和公开流。"""
    from langchain_core.messages import AIMessage

    from app.services.workspace import workspace_coordination, workspace_routing, workspace_threads
    from app.services.runs.run_executor import execute_text_run
    from tests.test_knowledge import KnowledgeModel

    async def plan(db, mode, message, candidates, recent, **kwargs):
        """仅在比较任务中引用此前已完成的销售结果。"""
        if not recent:
            return workspace_routing.Decision(assignments=[workspace_routing.Assignment(agent_id=1, task="取销售额")], question="")
        assert recent[0]["answer"] == "销售额 STABLE-713"
        return workspace_routing.Decision(
            assignments=[workspace_routing.Assignment(agent_id=2, task="比较财务与销售口径")],
            source_run_ids=[recent[0]["run_id"]],
            question="",
        )

    class Derived(KnowledgeModel):
        """确认已授权的历史原答进入后续运行。"""

        def _generate(self, messages, *args, **kwargs):
            """检查真实模型请求前的交接文本。"""
            assert "STABLE-713" in str([message.content for message in messages])
            return super()._generate(messages, *args, **kwargs)

    monkeypatch.setattr("app.services.workspace.workspace_dispatch.plan_workspace_tasks", plan)
    excerpt_reply = KnowledgeModel(responses=[AIMessage(content='[{"source":1,"quote":"销售额 STABLE-713"}]')])
    monkeypatch.setattr(workspace_coordination, "build_chat_model", lambda *args, **kwargs: excerpt_reply)

    async def exercise():
        """执行两轮，验证当前和撤权后的主对话及直连运行接口。"""
        async with environment(tmp_path) as (sessions, client, headers):
            await enable_workspace_snapshot_revisions(sessions)
            async with sessions.begin() as db:
                (await db.get(AgentConfig, 1)).owner_id = 2
                db.add(AgentShare(agent_id=1, user_id=1))
                db.add(AgentConfig(id=2, owner_id=1, name="财务", default_model_id=1))
            url, identity = await create(client, headers)
            body = dict(mode="auto", expected_version=1, request_id=str(uuid4()), message="获取销售额")
            assert (await client.post(url + "/dispatch", headers=headers, json=body)).status_code == 201
            initial = (await client.get(url, headers=headers)).json()["data"]["turns"][0]
            checkpoint = tmp_path / "checkpoint.db"
            model = KnowledgeModel(responses=[AIMessage(content="销售额 STABLE-713")])
            assert (await execute_text_run(sessions, initial["run_id"], model, checkpoint)).state == RunState.COMPLETED
            compare = dict(body, expected_version=2, request_id=str(uuid4()), message="和上次的数比较")
            assert (await client.post(url + "/dispatch", headers=headers, json=compare)).status_code == 201
            current = (await client.get(url, headers=headers)).json()["data"]["turns"][-1]
            model = Derived(responses=[AIMessage(content="比较结果 STABLE-713")])
            assert (await execute_text_run(sessions, current["run_id"], model, checkpoint)).state == RunState.COMPLETED
            assert await workspace_coordination.coordinate_workspace_turn(sessions)
            async with sessions() as db:
                projected_summary = (await db.get(WorkspaceDispatchProjection, (identity, 2))).summary
                assert projected_summary["answer"]
            details = (await client.get(url, headers=headers)).json()["data"]["coordination"]["2"]["summary"]
            assert details["answer"] == projected_summary["answer"]
            assert {item["run_id"] for item in details["sources"]} == {initial["run_id"], current["run_id"]}
            assert details["excerpt_refs"] == [
                dict(source_id=initial["run_id"], start=0, end=len("销售额 STABLE-713")),
            ]
            page = (await client.get(url, headers=headers, params={"limit": 1})).json()["data"]
            assert page["coordination"]["2"]["summary"] == details
            params = dict(limit=1, cursor=page["cursor"])
            same = (await client.get(url, headers=headers, params=params)).json()["data"]
            assert same == dict(cursor=page["cursor"], unchanged=True)
            async with sessions.begin() as db:
                run = await db.get(AgentRun, initial["run_id"])
                run.is_deleted = 1
            hidden = (await client.get(url, headers=headers, params=params)).json()["data"]
            assert hidden["cursor"] != page["cursor"] and hidden["coordination"]["2"]["summary"]["sources"] == []
            async with sessions.begin() as db:
                (await db.get(AgentRun, initial["run_id"])).is_deleted = 0
            restored = (await client.get(url, headers=headers, params=params)).json()["data"]
            assert restored["coordination"]["2"]["summary"] == details
            page_data = workspace_threads._workspace_page_data
            checked = []

            async def revoke_during_projection(db, thread, limit, before_turn, allowed_agent_ids, **options):
                """在第一个投影读完后提交撤权，检查同一响应是否重新按授权查询。"""
                data = await page_data(db, thread, limit, before_turn, allowed_agent_ids, **options)
                checked.append(allowed_agent_ids)
                if len(checked) == 1:
                    async with sessions.begin() as revocation:
                        await revocation.delete(await revocation.scalar(select(AgentShare).where(AgentShare.agent_id == 1)))
                return data

            monkeypatch.setattr(workspace_threads, "_workspace_page_data", revoke_during_projection)
            updated = (await client.get(url, headers=headers)).json()["data"]
            assert checked[0] == frozenset({1, 2}) and checked[1:] == [None]
            assert updated["turns"] == []
            assert updated["coordination"]["2"]["summary"]["sources"] == []
            redacted = (await client.get(url, headers=headers, params=dict(limit=1, cursor=restored["cursor"]))).json()["data"]
            assert redacted["version"] == page["version"] and redacted["cursor"] != page["cursor"]
            assert redacted["coordination"]["2"]["summary"]["sources"] == []
            assert redacted["coordination"]["2"]["summary"]["excerpt_refs"] == []
            assert redacted["routing"] == {}
            assert (await client.get(f"/api/v1/runs/{current['run_id']}", headers=headers)).status_code == 404
            assert (await client.get(f"/api/v1/agents/2/ag-ui/threads/{current['session_id']}", headers=headers)).status_code == 404

    asyncio.run(exercise())


@pytest.mark.parametrize("parallel_limit", [1, 2])
def test_workspace_scoped_consultation_slots_and_round_cancel(tmp_path, monkeypatch, parallel_limit):
    """同题征询按配置限制执行槽，整轮停止后不处理后续成员。"""
    from app.core.config import get_config
    from app.services.runs.run_manager import acknowledge_cancel, claim_run
    from app.services.runs.run_dispatcher import dispatch_next_run
    from app.services.workspace.workspace_coordination import coordinate_workspace_turn

    async def invalid_router(*args, **kwargs):
        """同题征询直接使用参与者范围。"""
        raise AssertionError("同题征询不需要语义分流")

    monkeypatch.setattr("app.services.workspace.workspace_dispatch.plan_workspace_tasks", invalid_router)
    monkeypatch.setattr(get_config(), "WORKSPACE_CHAT_PARALLEL_LIMIT", parallel_limit)

    async def exercise():
        """通过 HTTP 提交并用独立事务填满当前轮次的运行名额。"""
        async with environment(tmp_path) as (sessions, client, headers):
            async with sessions.begin() as db:
                db.add_all([AgentConfig(id=i, owner_id=1, name=f"成员 {i}", default_model_id=1) for i in range(2, 5)])
            url, _ = await create(client, headers)
            body = dict(
                mode="collaborate",
                expected_version=1,
                request_id=str(uuid4()),
                message="评估同一个方案",
                member_ids=[1, 2, 3],
                consult_all=True,
            )
            assert (await client.post(url + "/dispatch", headers=headers, json=body)).status_code == 201
            tasks = (await client.get(url, headers=headers)).json()["data"]["turns"]
            assert {item["agent_id"] for item in tasks} == {1, 2, 3}

            async def claim_one(run_id):
                """模拟不同执行器同时领取本轮成员。"""
                async with sessions.begin() as db:
                    return await claim_run(db, run_id)

            active = await asyncio.gather(*(claim_one(item["run_id"]) for item in tasks[:parallel_limit]))
            assert await dispatch_next_run(sessions, tmp_path / "checkpoint.db") is None
            assert (await client.post(url + "/turns/1/cancel", headers=headers)).status_code == 200
            async with sessions.begin() as db:
                event = await db.scalar(select(AuditEvent).where(AuditEvent.action == "workspace.turn_cancelled"))
                assert event.actor_id == 1
                assert event.subject_hash == hashlib.sha256(f"{url.rsplit('/', 1)[1]}:1".encode()).hexdigest()
                for run in active:
                    await acknowledge_cancel(db, run.id, run.lease_token)
            assert not await coordinate_workspace_turn(sessions)
            snapshot = (await client.get(url, headers=headers)).json()["data"]
            assert snapshot["coordination"]["1"]["state"] == "cancelled"
            assert all(item["state"] == RunState.CANCELLED for item in snapshot["turns"])

    asyncio.run(exercise())


def test_workspace_continue_reuses_completed_steps(tmp_path, monkeypatch):
    """停止后输入继续，保留已交付的阶段并恢复剩余任务。"""
    from app.services.workspace.workspace_routing import Decision

    async def plan(db, mode, message, members, recent, **kwargs):
        """只接受原始需求，确保继续命令不进入语义路由。"""
        assert message == "现在收到一个需求，需要开发一个登录功能。"
        return Decision.model_validate(dict(
            execution="sequential",
            question="",
            assignments=[dict(agent_id=1, task="整理需求"), dict(agent_id=2, task="实现登录"), dict(agent_id=3, task="验证登录")],
        ))

    monkeypatch.setattr("app.services.workspace.workspace_dispatch.plan_workspace_tasks", plan)

    async def exercise():
        """模拟第一阶段完成后停止，验证续跑轮次与原始交付关系。"""
        from langchain_core.messages import AIMessage

        from app.services.runs.run_dispatcher import dispatch_next_run
        from app.services.workspace.workspace_coordination import coordinate_workspace_turn
        from tests.test_knowledge import KnowledgeModel

        class StepModel(KnowledgeModel):
            """检查续跑任务实际收到已完成阶段的交付。"""

            required_text: list[str]

            def _generate(self, messages, *args, **kwargs):
                """校验运行时模型正文中的交付内容。"""
                assert all(text in str([item.content for item in messages]) for text in self.required_text)
                return super()._generate(messages, *args, **kwargs)

        async def resolve_model(db, run, **kwargs):
            """根据运行角色交付需求、代码或测试结果。"""
            answer, required = {
                1: ("登录验收标准", []),
                2: ("登录实现代码", ["登录验收标准"]),
                3: ("登录验证结果", ["登录验收标准", "登录实现代码"]),
            }[run.agent_id]
            return StepModel(responses=[AIMessage(content=answer)], required_text=required)

        async with environment(tmp_path) as (sessions, client, headers):
            async with sessions.begin() as db:
                db.add_all([
                    AgentConfig(id=2, owner_id=1, name="开发工程师", default_model_id=1, workspace_ledger="原台账"),
                    AgentConfig(id=3, owner_id=1, name="测试工程师", default_model_id=1),
                ])
            url, _ = await create(client, headers)
            body = dict(mode="auto", expected_version=1, request_id=str(uuid4()), message="现在收到一个需求，需要开发一个登录功能。")
            assert (await client.post(url + "/dispatch", headers=headers, json=body)).status_code == 201
            snapshot = (await client.get(url, headers=headers)).json()["data"]
            first, second, _ = snapshot["turns"]
            product = await dispatch_next_run(sessions, tmp_path / "checkpoint.db", resolve_model=resolve_model)
            assert product.id == first["run_id"] and product.state == RunState.COMPLETED
            ongoing = await client.post(url + "/dispatch", headers=headers, json=dict(body, expected_version=2, request_id=str(uuid4()), message="go on"))
            assert ongoing.status_code == 200 and ongoing.json()["data"]["focus_turn"] == 1
            assert (await client.post(url + "/turns/1/cancel", headers=headers)).status_code == 200
            async with sessions.begin() as db:
                (await db.get(AgentConfig, 2)).workspace_ledger = "新台账"
            repeat = dict(body, expected_version=2, request_id=str(uuid4()), message="Please continue.")
            resumed = await client.post(url + "/dispatch", headers=headers, json=repeat)
            assert resumed.status_code == 201, resumed.text
            assert (await client.post(url + "/dispatch", headers=headers, json=repeat)).json()["data"]["turn"] == 2
            latest = (await client.get(url, headers=headers)).json()["data"]
            assert latest["resumed_from"] == {"2": 1}
            assert latest["continuable_turns"] == []
            development, verification = [item for item in latest["turns"] if item["turn"] == 2]
            assert (development["agent_id"], verification["agent_id"]) == (2, 3)
            assert development["run_id"] != second["run_id"] and verification["waiting_for_predecessor"]
            for step in (development, verification):
                run = await dispatch_next_run(sessions, tmp_path / "checkpoint.db", resolve_model=resolve_model)
                assert run.id == step["run_id"] and run.state == RunState.COMPLETED
                if run.agent_id == 2:
                    assert run.workspace_ledger == "原台账"
            monkeypatch.setattr("app.services.workspace.workspace_coordination.build_chat_model", lambda *args, **kwargs: None)
            assert await coordinate_workspace_turn(sessions)
            completed = (await client.get(url, headers=headers)).json()["data"]
            summary = completed["coordination"]["2"]["summary"]
            assert [source["run_id"] for source in summary["sources"]] == [first["run_id"], development["run_id"], verification["run_id"]]

    asyncio.run(exercise())


def test_workspace_continue_asks_for_target_and_checks_unknown_writes(tmp_path, monkeypatch):
    """多轮未完成时待用户指定，外部结果未知时禁止重放。"""
    from app.core.enums import RunCallFailure, RunEventType
    from app.models.runs.agent_run_event import AgentRunEvent
    from app.services.workspace.workspace_routing import Assignment, Decision

    async def plan(db, mode, message, members, recent, **kwargs):
        """每条原始任务派给同一个可用成员。"""
        return Decision(assignments=[Assignment(agent_id=1, task=message)], question="")

    monkeypatch.setattr("app.services.workspace.workspace_dispatch.plan_workspace_tasks", plan)

    async def exercise():
        """通过真实接口覆盖无上下文、多个候选和外部操作结果未知。"""
        async with environment(tmp_path) as (sessions, client, headers):
            url, _ = await create(client, headers)
            body = dict(mode="auto", message="继续", expected_version=1, request_id=str(uuid4()))
            empty = await client.post(url + "/dispatch", headers=headers, json=body)
            assert "没有可继续" in empty.json()["data"]["question"]
            for version, task in enumerate(("核算收入", "核算退款"), start=1):
                original = dict(body, expected_version=version, message=task, request_id=str(uuid4()))
                assert (await client.post(url + "/dispatch", headers=headers, json=original)).status_code == 201
                assert (await client.post(f"{url}/turns/{version}/cancel", headers=headers)).status_code == 200
            prompt = dict(body, expected_version=3, request_id=str(uuid4()))
            ambiguous = await client.post(url + "/dispatch", headers=headers, json=prompt)
            assert ambiguous.json()["data"]["continuation_options"] == [2, 1]
            snapshot = (await client.get(url, headers=headers)).json()["data"]
            async with sessions.begin() as db:
                run = await db.get(AgentRun, snapshot["turns"][0]["run_id"])
                db.add(AgentRunEvent(
                    run_id=run.id,
                    sequence=run.event_seq + 1,
                    event_type=RunEventType.TOOL_FAILED,
                    state=RunState.CANCELLED,
                    failure_code=RunCallFailure.RESULT_UNKNOWN,
                ))
            blocked = await client.post(url + "/dispatch", headers=headers, json=dict(prompt, resume_turn=1))
            assert blocked.status_code == 409 and "核对实际结果" in blocked.text
            selected = await client.post(url + "/dispatch", headers=headers, json=dict(prompt, resume_turn=2))
            assert selected.status_code == 201
            snapshot = (await client.get(url, headers=headers)).json()["data"]
            assert snapshot["resumed_from"] == {"3": 2} and snapshot["continuable_turns"] == [1]

    asyncio.run(exercise())


def test_workspace_agent_catalog_is_authorized_and_needs_no_run(tmp_path, monkeypatch):
    """主对话直接查询本人及获共享的 Agent，并随权限变化刷新历史目录。"""

    async def unexpected_plan(*args, **kwargs):
        """目录查询直接使用业务数据。"""
        raise AssertionError("目录查询依赖了路由模型")

    monkeypatch.setattr("app.services.workspace.workspace_dispatch.plan_workspace_tasks", unexpected_plan)

    async def exercise():
        """目录包含停用成员，过滤未共享和已删除成员。"""
        async with environment(tmp_path) as (sessions, client, headers):
            await enable_workspace_snapshot_revisions(sessions)
            async with sessions.begin() as db:
                db.add_all([
                    AgentConfig(id=2, owner_id=1, name="已停用", enabled=False, default_model_id=1),
                    AgentConfig(id=3, owner_id=2, name="其他人私有", default_model_id=1),
                    AgentConfig(id=4, owner_id=2, name="获共享", default_model_id=1),
                    AgentConfig(id=5, owner_id=1, name="已删除", is_deleted=1, default_model_id=1),
                    AgentShare(agent_id=4, user_id=1),
                ])
            url, _ = await create(client, headers)
            body = dict(mode="auto", message="有什么Agent", expected_version=1, request_id=str(uuid4()))
            result = await client.post(url + "/dispatch", headers=headers, json=body)
            assert result.status_code == 201, result.text
            assert (await client.post(url + "/dispatch", headers=headers, json=body)).json()["data"]["turn"] == 1
            snapshot = (await client.get(url, headers=headers)).json()["data"]
            assert snapshot["turns"] == []
            agents = {agent["id"]: agent for agent in snapshot["coordination"]["1"]["catalog"]}
            assert set(agents) == {1, 2, 4} and not agents[2]["enabled"]
            async with sessions.begin() as db:
                (await db.get(AgentConfig, 4)).workspace_aliases = ["共享助手"]
            renamed = (await client.get(url, headers=headers, params=dict(cursor=snapshot["cursor"]))).json()["data"]
            assert renamed["cursor"] != snapshot["cursor"]
            agents = {agent["id"]: agent for agent in renamed["coordination"]["1"]["catalog"]}
            assert agents[4]["workspace_aliases"] == ["共享助手"]
            async with sessions.begin() as db:
                share = await db.scalar(select(AgentShare).where(AgentShare.agent_id == 4))
                await db.delete(share)
            snapshot = (await client.get(url, headers=headers)).json()["data"]
            assert {agent["id"] for agent in snapshot["coordination"]["1"]["catalog"]} == {1, 2}

    asyncio.run(exercise())


def test_workspace_semantic_dispatch_accepts_more_than_three_assignments(tmp_path, monkeypatch):
    """语义路由可为同一轮派发超过三个授权成员。"""
    import json

    from langchain_core.messages import AIMessage
    from app.services.workspace import workspace_routing

    class Router:
        """为四个独立业务职责选择不同成员。"""

        async def ainvoke(self, messages):
            """附上各成员的任务分工。"""
            content = messages[-1].content
            if not content.startswith("{"):
                return AIMessage(content=json.dumps(dict(
                    execution="parallel",
                    phases=[dict(task="分别核对各自分管业务", multiple=True)],
                )))
            request = json.loads(content)
            assert len(request["candidates"]) <= workspace_routing.BATCH_SIZE
            return AIMessage(content=json.dumps(dict(
                assignments=[dict(agent_id=item["id"], task=item["name"], phase=1) for item in request["candidates"]],
                question="",
            )))

    monkeypatch.setattr(workspace_routing, "build_chat_model", lambda *args, **kwargs: Router())

    async def exercise():
        """通过工作区接口检查单批和跨批分工全部提交。"""
        async with environment(tmp_path) as (sessions, client, headers):
            previous = 1
            for count in (4, workspace_routing.BATCH_SIZE + 3):
                async with sessions.begin() as db:
                    db.add_all([AgentConfig(id=i, owner_id=1, name=f"业务{i}", default_model_id=1) for i in range(previous + 1, count + 1)])
                url, _ = await create(client, headers)
                body = dict(mode="auto", message=f"让 {count} 位业务成员分别核对各自分管业务", expected_version=1, request_id=str(uuid4()))
                result = await client.post(url + "/dispatch", headers=headers, json=body)
                assert result.status_code == 201, result.text
                snapshot = (await client.get(url, headers=headers)).json()["data"]
                assert {run["agent_id"] for run in snapshot["turns"]} == set(range(1, count + 1))
                previous = count

    asyncio.run(exercise())
