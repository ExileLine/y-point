# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 20:21:00
# @Author  : yangyuexiong
# @File    : test_workspace_retention.py

"""工作区派发回收与导出授权的回归。"""

import asyncio
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select

from app.core.config import get_config
from app.core.enums import ArtifactOrigin, ArtifactState, RunState, WorkspaceMode
from app.models.agent_run import AgentRun
from app.models.agent_session import AgentSession
from app.models.artifact import Artifact
from app.models.base import shanghai_now
from app.models.workspace_thread import WorkspaceDispatch, WorkspaceModelReservation, WorkspaceSnapshotRevision, WorkspaceThread, WorkspaceTurnBudget
from app.services import workspace_retention
from tests.test_ag_ui import environment
from tests.test_workspace_chat import enable_workspace_snapshot_revisions


def test_prune_workspace_metadata_preserves_export_authorization(tmp_path, monkeypatch):
    """跨过保留期只清理删除记录，并保留派发前后的文件授权结果。"""
    monkeypatch.setattr(get_config(), "WORKSPACE_DELETED_THREAD_RETENTION_DAYS", 30)
    monkeypatch.setattr(workspace_retention, "WORKSPACE_RETENTION_BATCH_SIZE", 1)
    now = shanghai_now()
    monkeypatch.setattr(workspace_retention, "shanghai_now", lambda: now)

    async def exercise():
        """验证删除接口、保留期边界、分批重试与产物实际授权入口。"""
        async with environment(tmp_path) as (sessions, client, headers):
            await enable_workspace_snapshot_revisions(sessions)
            thread_id = str(uuid4())
            session_id = str(uuid4())
            source_id = str(uuid4())
            orphan_id = str(uuid4())
            revision_only_id = str(uuid4())
            archived_id = str(uuid4())
            recent_id = str(uuid4())
            artifact_ids = []
            run_ids = []
            async with sessions.begin() as db:
                db.add_all([
                    WorkspaceThread(id=thread_id, owner_id=1, title="已完成对话", version=4),
                    WorkspaceThread(id=orphan_id, owner_id=1, title="只有预算", is_deleted=1, updated_at=now - timedelta(days=32)),
                    WorkspaceThread(id=revision_only_id, owner_id=1, title="只有修订号", is_deleted=1, updated_at=now - timedelta(days=33)),
                    WorkspaceSnapshotRevision(scope=revision_only_id, revision=1),
                    WorkspaceSnapshotRevision(scope=recent_id, revision=1),
                    WorkspaceThread(id=archived_id, owner_id=1, title="归档对话", archived=True, updated_at=now - timedelta(days=90)),
                    WorkspaceThread(id=recent_id, owner_id=1, title="保留期内", is_deleted=1, updated_at=now - timedelta(days=30)),
                    AgentSession(id=session_id, owner_id=1, agent_id=1, title="来源", workspace_thread_id=thread_id, workspace_turn=1, thread_id=str(uuid4())),
                    AgentRun(id=source_id, owner_id=1, agent_id=1, session_id=session_id, thread_id=str(uuid4()), state=RunState.COMPLETED),
                ])
                for turn, sources in ((2, None), (3, [source_id])):
                    run_id, artifact_id = str(uuid4()), str(uuid4())
                    run_ids.append(run_id)
                    artifact_ids.append(artifact_id)
                    db.add_all([
                        AgentRun(id=run_id, owner_id=1, thread_id=str(uuid4()), state=RunState.COMPLETED, workspace_source_ids=sources),
                        Artifact(
                            id=artifact_id,
                            owner_id=1,
                            run_id=run_id,
                            filename="交付.txt",
                            media_type="text/plain",
                            state=ArtifactState.READY,
                            source=ArtifactOrigin.GENERATED,
                            sha256="0" * 64,
                            byte_size=1,
                            storage_key=str(uuid4()),
                        ),
                        WorkspaceDispatch(
                            thread_id=thread_id,
                            turn=turn,
                            request_id=str(uuid4()),
                            fingerprint="0" * 64,
                            mode=WorkspaceMode.AUTO,
                            message="普通模型答复",
                            fallback_run_id=run_id,
                        ),
                        WorkspaceModelReservation(id=str(uuid4()), thread_id=thread_id, turn=turn, tokens=100, cost=0, run_id=run_id),
                    ])
                for identity in (thread_id, orphan_id, archived_id, recent_id):
                    db.add(WorkspaceTurnBudget(thread_id=identity, turn=1, max_calls=10, currency="USD"))
            url = f"/api/v1/workspace/threads/{thread_id}"
            assert (await client.delete(url, headers=headers, params=dict(expected_version=4))).status_code == 200
            assert (await client.get(url, headers=headers)).status_code == 404

            async def artifact_statuses():
                """向文件接口请求各产物的现时授权。"""
                return [(await client.get(f"/api/v1/artifacts/{identity}", headers=headers)).status_code for identity in artifact_ids]

            assert await artifact_statuses() == [200, 404]
            assert await workspace_retention.prune_deleted_workspace_threads(sessions) == 1
            assert await workspace_retention.prune_deleted_workspace_threads(sessions) == 1
            async with sessions.begin() as db:
                assert await db.get(WorkspaceTurnBudget, (orphan_id, 1)) is None
                assert await db.get(WorkspaceDispatch, (thread_id, 2)) is not None
                (await db.get(WorkspaceThread, thread_id)).updated_at = now - timedelta(days=31)
            assert await workspace_retention.prune_deleted_workspace_threads(sessions) == 1
            assert await workspace_retention.prune_deleted_workspace_threads(sessions) == 0
            assert await artifact_statuses() == [200, 404]
            async with sessions() as db:
                assert (await db.get(WorkspaceThread, thread_id)).is_deleted == 1
                assert await db.get(WorkspaceTurnBudget, (thread_id, 1)) is None
                assert await db.get(WorkspaceTurnBudget, (archived_id, 1)) is not None
                assert await db.get(WorkspaceTurnBudget, (recent_id, 1)) is not None
                assert await db.get(WorkspaceSnapshotRevision, revision_only_id) is None
                assert await db.get(WorkspaceSnapshotRevision, thread_id) is None
                assert await db.get(WorkspaceSnapshotRevision, recent_id) is not None
                assert await db.scalar(select(WorkspaceDispatch).where(WorkspaceDispatch.thread_id == thread_id)) is None
                assert await db.scalar(select(WorkspaceModelReservation).where(WorkspaceModelReservation.thread_id == thread_id)) is None
                for turn, run_id in enumerate(run_ids, start=2):
                    run = await db.get(AgentRun, run_id)
                    assert (run.workspace_fallback_thread_id, run.workspace_fallback_turn) == (thread_id, turn)

    asyncio.run(exercise())
