# @Time    : 2026-12-22 21:20:00
# @Author  : yangyuexiong
# @File    : test_phase4_performance_and_lifecycle.py

"""阶段四（四、底层性能、磁盘生命周期与工程可维护性）全量自动化测试。

覆盖范围：
1. 4.1 知识库 pgvector 数据库下推、批量 executemany 同步、混维防崩溃 CTE SQL、KEYWORD defer 向量大字段、切换 Embedding 模型后 needs_reindex 与混维兼容降级
2. 4.2 会话删除级联物理磁盘 GC（上传附件/sidecar、LOCAL_FS 产物、持久化沙箱工作区、公开分享撤销）与 fork_session 继承附件迁移保护
3. 4.2 技能删除物理回收 storage/skills/{skill_uid}、知识库删除级联清空切片向量、cleanup_expired_storage TTL 过期工作区与孤儿附件巡检
4. 4.3 pydantic_runner 模块化抽离后全部公开/内部重导出符号契约兼容性
"""

import asyncio
from datetime import timedelta
from io import BytesIO
import os
import time
import zipfile

from fastapi.testclient import TestClient
import shortuuid
from sqlalchemy import select

from app.core.enums import (
    ArtifactKind,
    ArtifactState,
    ArtifactStorageType,
    InterruptState,
    MessageRole,
    MessageState,
    MessageVisibility,
    ModelProviderType,
    ThinkingMode,
)
from app.db.session import AsyncSessionLocal
from app.main import create_app
from app.models.base import shanghai_now
from app.models.knowledge.kb_chunk import KbChunk
from app.models.knowledge.kb_document import KbDocument
from app.models.llm.model_config import ModelConfig
from app.models.llm.model_provider import ModelProvider
from app.models.runs.run_artifact import RunArtifact
from app.models.sessions.attachment import Attachment
from app.models.sessions.session_message import SessionMessage
from app.models.sessions.session_share import SessionShare
from app.runtime.engine import pydantic_runner
from app.runtime.harness.artifact_toolset import _ARTIFACT_STORAGE_ROOT, resolve_artifact_file_path
from app.runtime.harness.script_executor import resolve_session_sandbox_workdir
from app.services.attachments import attachment_service
from app.services.attachments.document_indexer import _full_text_sidecar_path, _index_sidecar_path
from app.services.knowledge import pgvector_store, rag_service
from app.services.resources import skill_package_service
from app.services.system.storage_gc_service import cleanup_expired_storage

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")


def _login_headers(client: TestClient, username: str = "admin", password: str = "admin123") -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    token = resp.json()["data"]["token"]
    return {"Authorization": f"Bearer {token}"}


def _build_zip_bytes(files: dict[str, str | bytes]) -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path, content in files.items():
            raw = content.encode("utf-8") if isinstance(content, str) else content
            zf.writestr(path, raw)
    return buf.getvalue()


def test_pgvector_sql_guards_and_batch_sync():
    """4.1: 验证 pgvector 检索 SQL 携带 MATERIALIZED CTE 维度守卫、批量 executemany 同步与清理逻辑。"""

    class _FakeNested:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    class _FakeResult:
        def __init__(self, rows):
            self._rows = rows

        def all(self):
            return self._rows

    class _FakePgSession:
        def __init__(self):
            self.calls: list[tuple[str, object]] = []

        def get_bind(self):
            return type("_Bind", (), {"dialect": type("_Dialect", (), {"name": "postgresql"})()})()

        def begin_nested(self):
            return _FakeNested()

        async def execute(self, stmt, params=None):
            sql_text = str(stmt)
            self.calls.append((sql_text, params))
            if "FROM dim_matched" in sql_text:
                return _FakeResult([("chk_hit_1", 0.91)])
            if "FROM yp_kb_chunk" in sql_text and "ILIKE" in sql_text:
                return _FakeResult([("chk_kw_1",)])
            return _FakeResult([])

        async def flush(self):
            return None

    async def _run():
        pgvector_store.reset_pgvector_cache()
        fake_db = _FakePgSession()
        ok_sync = await pgvector_store.sync_chunk_vectors_pgvector(
            fake_db,
            [("chk_1", [0.1, 0.2, 0.3]), ("chk_2", [0.4, 0.5, 0.6])],
        )
        assert ok_sync is True
        # 验证 executemany 单次批量写入而非逐条循环 UPDATE
        update_calls = [c for c in fake_db.calls if "UPDATE yp_kb_chunk SET embedding_vec = CAST" in c[0]]
        assert len(update_calls) == 1
        assert isinstance(update_calls[0][1], list) and len(update_calls[0][1]) == 2

        scores = await pgvector_store.search_chunks_pgvector(
            fake_db,
            kb_uids=["kb_demo"],
            query_vec=[0.1, 0.2, 0.3],
            top_k=10,
        )
        assert scores == {"chk_hit_1": 0.91}
        search_sqls = [sql for sql, _ in fake_db.calls if "FROM dim_matched" in sql]
        assert len(search_sqls) == 1
        assert "WITH dim_matched AS MATERIALIZED" in search_sqls[0]
        assert "vector_dims(embedding_vec) = :dim" in search_sqls[0]

        kw_uids = await pgvector_store.search_chunks_keyword_pg(
            fake_db,
            kb_uids=["kb_demo"],
            query_tokens=["湖仓一体", "pgvector"],
            limit=20,
        )
        assert kw_uids == ["chk_kw_1"]

        cleared = await pgvector_store.clear_chunk_vectors_pgvector(fake_db, kb_uid="kb_demo", doc_uid="doc_1")
        assert cleared is True
        assert any("SET embedding_vec = NULL" in sql for sql, _ in fake_db.calls)
        pgvector_store.reset_pgvector_cache()

    asyncio.run(_run())


def test_kb_pushdown_dimension_mismatch_and_needs_reindex(monkeypatch):
    """4.1: 验证 pgvector 下推召回、切换 Embedding 模型后 needs_reindex 标示、混维安全降级与重建后恢复。"""
    app = create_app()
    with TestClient(app) as client:
        headers = _login_headers(client)
        suffix = shortuuid.uuid()[:6].lower()

        async def _seed_embedding_models() -> tuple[str, str]:
            async with AsyncSessionLocal() as db:
                prov = ModelProvider(
                    provider_uid=f"prv_emb_{suffix}",
                    code=f"emb_prov_{suffix}",
                    name="测试向量供应商",
                    provider_type=ModelProviderType.OPENAI_COMPATIBLE,
                    base_url="http://127.0.0.1:19998/v1",
                    is_enabled=True,
                )
                db.add(prov)
                m4 = ModelConfig(
                    model_uid=f"mdl_emb4_{suffix}",
                    provider_uid=prov.provider_uid,
                    model_code="text-emb-4d",
                    display_name="Emb 4D",
                    capabilities_json=["embedding"],
                    is_enabled=True,
                )
                m8 = ModelConfig(
                    model_uid=f"mdl_emb8_{suffix}",
                    provider_uid=prov.provider_uid,
                    model_code="text-emb-8d",
                    display_name="Emb 8D",
                    capabilities_json=["embedding"],
                    is_enabled=True,
                )
                db.add(m4)
                db.add(m8)
                await db.commit()
                return m4.model_uid, m8.model_uid

        mdl4_uid, mdl8_uid = asyncio.run(_seed_embedding_models())

        async def fake_embed_texts(_db, embedding_model_uid, texts, http_transport=None):
            if embedding_model_uid == mdl4_uid:
                return [[1.0, 0.0, 0.0, 0.0] for _ in texts]
            if embedding_model_uid == mdl8_uid:
                return [[0.5, 0.5, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0] for _ in texts]
            return None

        monkeypatch.setattr(rag_service, "embed_texts", fake_embed_texts)

        kb_resp = client.post(
            "/api/v1/knowledge-bases",
            headers=headers,
            json={
                "code": f"kb_p4_{suffix}",
                "name": f"阶段四向量测试库_{suffix}",
                "description": "测试 pgvector 下推与维度漂移",
                "embedding_model_uid": mdl4_uid,
                "default_retrieval_mode": "hybrid",
            },
        )
        assert kb_resp.status_code in (200, 201), kb_resp.text
        kb_uid = kb_resp.json()["data"]["kb_uid"]

        up1 = client.post(
            f"/api/v1/knowledge-bases/{kb_uid}/documents",
            headers=headers,
            files={"file": ("arch.md", "# 湖仓架构\n\npgvector 向量下推与冷热分层索引设计。".encode("utf-8"), "text/markdown")},
        )
        assert up1.status_code == 201, up1.text
        doc1_uid = up1.json()["data"]["doc_uid"]

        up2 = client.post(
            f"/api/v1/knowledge-bases/{kb_uid}/documents",
            headers=headers,
            files={"file": ("noise.md", "# 财务制度\n\n差旅报销审批流程规范说明。".encode("utf-8"), "text/markdown")},
        )
        assert up2.status_code == 201, up2.text

        # 获取 doc1 的首个 chunk_uid，用于验证 pgvector + SQL 关键词候选下推路径
        chunks_resp = client.get(f"/api/v1/knowledge-bases/{kb_uid}/documents/{doc1_uid}/chunks", headers=headers)
        assert chunks_resp.status_code == 200, chunks_resp.text
        chunk_items = chunks_resp.json()["data"]["items"]
        assert len(chunk_items) >= 1 and chunk_items[0]["has_embedding"] is True and chunk_items[0]["embedding_dim"] == 4
        target_chunk_uid = chunk_items[0]["chunk_uid"]

        # 模拟 PostgreSQL pgvector + SQL 关键词双下推，确认不会全表拉回 noise.md
        async def fake_pg_search(_db, *, kb_uids, query_vec, top_k=30):
            return {target_chunk_uid: 0.95}

        async def fake_pg_kw(_db, *, kb_uids, query_tokens, limit=80):
            return [target_chunk_uid]

        monkeypatch.setattr(rag_service, "search_chunks_pgvector", fake_pg_search)
        monkeypatch.setattr(rag_service, "search_chunks_keyword_pg", fake_pg_kw)

        pg_ret = client.post(
            f"/api/v1/knowledge-bases/{kb_uid}/retrieve",
            headers=headers,
            json={"query": "pgvector 向量下推", "top_k": 5, "retrieval_mode": "hybrid"},
        )
        assert pg_ret.status_code == 200, pg_ret.text
        pg_data = pg_ret.json()["data"]
        assert pg_data["vector_engine"] == "pgvector"
        assert pg_data["warning"] is None
        assert len(pg_data["hits"]) == 1
        assert pg_data["hits"][0]["chunk_uid"] == target_chunk_uid

        # 恢复默认 SQLite 兜底路径（search_chunks_pgvector 返回 None）并测试切换为 8 维模型
        monkeypatch.setattr(rag_service, "search_chunks_pgvector", pgvector_store.search_chunks_pgvector)
        monkeypatch.setattr(rag_service, "search_chunks_keyword_pg", pgvector_store.search_chunks_keyword_pg)

        upd = client.put(
            f"/api/v1/knowledge-bases/{kb_uid}",
            headers=headers,
            json={"embedding_model_uid": mdl8_uid},
        )
        assert upd.status_code == 200, upd.text
        assert upd.json()["data"]["needs_reindex"] is True

        # 列表接口同样暴露 needs_reindex=True
        list_resp = client.get(f"/api/v1/knowledge-bases?q=kb_p4_{suffix}", headers=headers)
        assert list_resp.status_code == 200
        kb_listed = next(x for x in list_resp.json()["data"]["items"] if x["kb_uid"] == kb_uid)
        assert kb_listed["needs_reindex"] is True

        # 混维检索不崩溃，给出明确重建索引 warning，且关键词 BM25 依然能召回历史切片
        mismatch_ret = client.post(
            f"/api/v1/knowledge-bases/{kb_uid}/retrieve",
            headers=headers,
            json={"query": "pgvector 向量下推", "top_k": 5, "retrieval_mode": "hybrid"},
        )
        assert mismatch_ret.status_code == 200, mismatch_ret.text
        mm_data = mismatch_ret.json()["data"]
        assert mm_data["warning"] and "重建向量索引" in mm_data["warning"]
        assert any(h["chunk_uid"] == target_chunk_uid for h in mm_data["hits"])

        # KEYWORD 模式在 defer(embedding_json) 下也能准确检索
        kw_ret = client.post(
            f"/api/v1/knowledge-bases/{kb_uid}/retrieve",
            headers=headers,
            json={"query": "差旅报销", "top_k": 5, "retrieval_mode": "keyword"},
        )
        assert kw_ret.status_code == 200, kw_ret.text
        assert kw_ret.json()["data"]["vector_engine"] == "none"
        assert any("差旅报销" in h["content_text"] for h in kw_ret.json()["data"]["hits"])

        # 执行重建索引后，维度升级为 8 且 needs_reindex 恢复 False、warning 消失
        reidx = client.post(f"/api/v1/knowledge-bases/{kb_uid}/reindex", headers=headers)
        assert reidx.status_code == 200, reidx.text
        assert reidx.json()["data"]["embedding_dim"] == 8

        list_after = client.get(f"/api/v1/knowledge-bases?q=kb_p4_{suffix}", headers=headers).json()["data"]["items"]
        assert next(x for x in list_after if x["kb_uid"] == kb_uid)["needs_reindex"] is False

        ok_ret = client.post(
            f"/api/v1/knowledge-bases/{kb_uid}/retrieve",
            headers=headers,
            json={"query": "pgvector 向量下推", "top_k": 5, "retrieval_mode": "hybrid"},
        )
        assert ok_ret.status_code == 200
        assert ok_ret.json()["data"]["warning"] is None

        # 删除知识库：验证级联软删文档与切片并清空 embedding_json
        del_kb = client.delete(f"/api/v1/knowledge-bases/{kb_uid}", headers=headers)
        assert del_kb.status_code == 200, del_kb.text

        async def _verify_kb_deleted():
            async with AsyncSessionLocal() as db:
                docs = (await db.execute(select(KbDocument).where(KbDocument.kb_uid == kb_uid))).scalars().all()
                chunks = (await db.execute(select(KbChunk).where(KbChunk.kb_uid == kb_uid))).scalars().all()
                assert docs and all(d.is_deleted == 1 for d in docs)
                assert chunks and all(c.is_deleted == 1 and c.embedding_json is None and c.embedding_dim == 0 for c in chunks)

        asyncio.run(_verify_kb_deleted())


def test_session_delete_storage_gc_and_fork_attachment_protection():
    """4.2: 验证删除会话级联清理附件/sidecar/产物/沙箱工作区并撤销分享，同时保护分叉子会话继承的附件。"""
    app = create_app()
    with TestClient(app) as client, TestClient(app) as anon:
        headers = _login_headers(client)
        parent_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "父会话磁盘清理测试"}).json()["data"]["session_uid"]

        # 上传两个附件：att_shared 会被子会话继承，att_only_parent 仅属于父会话
        up_shared = client.post(
            "/api/v1/attachments",
            headers=headers,
            files={"file": ("shared_spec.txt", b"# Shared Spec\n\nInherited by forked child session.", "text/plain")},
            data={"session_uid": parent_uid},
        )
        assert up_shared.status_code == 201, up_shared.text
        att_shared_uid = up_shared.json()["data"]["attachment_uid"]

        up_parent = client.post(
            "/api/v1/attachments",
            headers=headers,
            files={"file": ("parent_only.txt", b"Only belongs to parent session.", "text/plain")},
            data={"session_uid": parent_uid},
        )
        assert up_parent.status_code == 201, up_parent.text
        att_parent_uid = up_parent.json()["data"]["attachment_uid"]

        # 写入父会话消息（含 att_shared 引用）、LOCAL_FS 产物文件、沙箱工作区文件与公开分享
        art_rel_uri = f"art_gc_{shortuuid.uuid()[:10]}.xlsx"
        art_disk_path = _ARTIFACT_STORAGE_ROOT / art_rel_uri
        art_disk_path.parent.mkdir(parents=True, exist_ok=True)
        art_disk_path.write_bytes(b"PK\x03\x04fake_xlsx_bytes")
        assert resolve_artifact_file_path(art_rel_uri) is not None

        ws_dir = resolve_session_sandbox_workdir(parent_uid)
        assert ws_dir is not None
        (ws_dir / "temp_output.csv").write_text("col1,col2\n1,2\n", encoding="utf-8")

        async def _seed_parent_records() -> tuple[str, str, str]:
            async with AsyncSessionLocal() as db:
                att_s = (await db.execute(select(Attachment).where(Attachment.attachment_uid == att_shared_uid))).scalars().first()
                att_p = (await db.execute(select(Attachment).where(Attachment.attachment_uid == att_parent_uid))).scalars().first()
                assert att_s and att_p
                msg1 = SessionMessage(
                    message_uid=f"msg_gc1_{shortuuid.uuid()[:8]}",
                    session_uid=parent_uid,
                    seq=1,
                    role=MessageRole.USER,
                    state=MessageState.COMPLETED,
                    visibility=MessageVisibility.PUBLIC,
                    content_text="请分析附件 shared_spec.txt",
                    parts_json=[
                        {
                            "type": "attachment",
                            "kind": "file",
                            "attachment_uid": att_shared_uid,
                            "filename": "shared_spec.txt",
                        }
                    ],
                )
                msg2 = SessionMessage(
                    message_uid=f"msg_gc2_{shortuuid.uuid()[:8]}",
                    session_uid=parent_uid,
                    seq=2,
                    role=MessageRole.ASSISTANT,
                    state=MessageState.COMPLETED,
                    visibility=MessageVisibility.PUBLIC,
                    content_text="已分析完毕。",
                )
                att_s.message_uid = msg1.message_uid
                db.add(msg1)
                db.add(msg2)
                db.add(
                    RunArtifact(
                        artifact_uid=f"art_gc_{shortuuid.uuid()[:10]}",
                        session_uid=parent_uid,
                        root_run_uid="run_gc_root",
                        run_uid="run_gc_root",
                        message_uid=msg2.message_uid,
                        name="report.xlsx",
                        kind=ArtifactKind.FILE,
                        mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        storage_type=ArtifactStorageType.LOCAL_FS,
                        storage_uri=art_rel_uri,
                        size_bytes=19,
                        state=ArtifactState.READY,
                    )
                )
                await db.commit()
                return msg1.message_uid, att_s.storage_rel_path, att_p.storage_rel_path

        msg1_uid, shared_rel, parent_only_rel = asyncio.run(_seed_parent_records())
        shared_disk = attachment_service._resolve_disk_path(shared_rel)
        parent_only_disk = attachment_service._resolve_disk_path(parent_only_rel)
        assert shared_disk.is_file() and _full_text_sidecar_path(shared_disk).is_file() and _index_sidecar_path(shared_disk).is_file()
        assert parent_only_disk.is_file() and _full_text_sidecar_path(parent_only_disk).is_file()

        # 创建公开分享并验证匿名可访问
        share_resp = client.post(f"/api/v1/sessions/{parent_uid}/shares", headers=headers, json={"title": "待撤销分享"})
        assert share_resp.status_code in (200, 201), share_resp.text
        share_token = share_resp.json()["data"]["share_token"]
        assert anon.get(f"/api/v1/public/shares/{share_token}").status_code == 200

        # 从父会话分叉子会话（继承 att_shared_uid）
        fork_resp = client.post(
            f"/api/v1/sessions/{parent_uid}/fork",
            headers=headers,
            json={"from_message_uid": msg1_uid, "include_target": True, "title": "分叉子会话"},
        )
        assert fork_resp.status_code in (200, 201), fork_resp.text
        child_uid = fork_resp.json()["data"]["session_uid"]

        # 删除父会话：应立即回收父专属附件、LOCAL_FS 产物、沙箱工作区并撤销分享，但保留子会话继承的附件！
        del_parent = client.delete(f"/api/v1/sessions/{parent_uid}", headers=headers)
        assert del_parent.status_code == 200, del_parent.text

        assert anon.get(f"/api/v1/public/shares/{share_token}").status_code in (404, 410)
        assert not art_disk_path.exists()
        assert not ws_dir.exists()
        assert not parent_only_disk.exists()
        assert not _full_text_sidecar_path(parent_only_disk).exists()

        # 被子会话继承的附件仍保留在磁盘且可读
        assert shared_disk.is_file() and _full_text_sidecar_path(shared_disk).is_file()
        outline_resp = client.get(f"/api/v1/attachments/{att_shared_uid}/outline", headers=headers)
        assert outline_resp.status_code == 200, outline_resp.text

        async def _check_share_revoked():
            async with AsyncSessionLocal() as db:
                sh = (await db.execute(select(SessionShare).where(SessionShare.session_uid == parent_uid))).scalars().first()
                assert sh is not None and sh.is_revoked is True and sh.is_deleted == 1

        asyncio.run(_check_share_revoked())

        # 再删除子会话：继承的附件此时应被彻底从磁盘回收！
        del_child = client.delete(f"/api/v1/sessions/{child_uid}", headers=headers)
        assert del_child.status_code == 200, del_child.text
        assert not shared_disk.exists()
        assert not _full_text_sidecar_path(shared_disk).exists()
        assert not _index_sidecar_path(shared_disk).exists()


def test_skill_delete_disk_cleanup_and_expired_storage_sweeper():
    """4.2: 验证删除技能包物理清理 storage/skills 目录，以及 cleanup_expired_storage 按 TTL 安全巡检回收。"""
    app = create_app()
    with TestClient(app) as client:
        headers = _login_headers(client)
        suffix = shortuuid.uuid()[:6].lower()

        # 1. 导入 .zip 技能包 -> 确认落盘 -> 删除技能 -> 确认磁盘目录已回收
        zip_bytes = _build_zip_bytes(
            {
                f"gc-skill-{suffix}/SKILL.md": (
                    "---\n"
                    f"name: gc-skill-{suffix}\n"
                    "description: 技能删除磁盘回收测试\n"
                    "version: 1.0.0\n"
                    "---\n\n# 技能说明\n测试落盘清理。\n"
                ),
                f"gc-skill-{suffix}/references/guide.md": "参考文档内容\n",
            }
        )
        imp = client.post(
            "/api/v1/skills/import",
            headers=headers,
            files={"file": (f"gc-skill-{suffix}.zip", zip_bytes, "application/zip")},
        )
        assert imp.status_code == 201, imp.text
        skill_data = imp.json()["data"]
        skill_uid = skill_data["skill_uid"]
        pkg_dir = skill_package_service.resolve_skill_package_dir(skill_data["package_uri"])
        assert pkg_dir is not None and pkg_dir.is_dir()
        skill_root_dir = pkg_dir.parent

        del_skl = client.delete(f"/api/v1/skills/{skill_uid}", headers=headers)
        assert del_skl.status_code == 200, del_skl.text
        assert not pkg_dir.exists()
        assert not skill_root_dir.exists()

        # 2. 巡检过期孤儿附件与过期空闲沙箱工作区（保留未过期与绑定会话的资源）
        up_old_orphan = client.post(
            "/api/v1/attachments",
            headers=headers,
            files={"file": ("old_orphan.txt", b"stale draft attachment", "text/plain")},
        )
        assert up_old_orphan.status_code == 201
        old_orphan_uid = up_old_orphan.json()["data"]["attachment_uid"]

        up_fresh_orphan = client.post(
            "/api/v1/attachments",
            headers=headers,
            files={"file": ("fresh_orphan.txt", b"fresh draft attachment", "text/plain")},
        )
        assert up_fresh_orphan.status_code == 201
        fresh_orphan_uid = up_fresh_orphan.json()["data"]["attachment_uid"]

        stale_ws_uid = f"sess_stale_ws_{suffix}"
        fresh_ws_uid = f"sess_fresh_ws_{suffix}"
        stale_ws_dir = resolve_session_sandbox_workdir(stale_ws_uid)
        fresh_ws_dir = resolve_session_sandbox_workdir(fresh_ws_uid)
        assert stale_ws_dir and fresh_ws_dir
        stale_file = stale_ws_dir / "old.txt"
        stale_file.write_text("stale", encoding="utf-8")
        (fresh_ws_dir / "fresh.txt").write_text("fresh", encoding="utf-8")
        old_ts = time.time() - 100 * 3600
        os.utime(stale_file, (old_ts, old_ts))
        os.utime(stale_ws_dir, (old_ts, old_ts))

        async def _age_and_sweep() -> tuple[dict[str, int], str, str]:
            async with AsyncSessionLocal() as db:
                old_att = (await db.execute(select(Attachment).where(Attachment.attachment_uid == old_orphan_uid))).scalars().first()
                fresh_att = (await db.execute(select(Attachment).where(Attachment.attachment_uid == fresh_orphan_uid))).scalars().first()
                assert old_att and fresh_att
                old_att.create_time = shanghai_now(naive=True) - timedelta(hours=48)
                await db.commit()
                old_rel, fresh_rel = old_att.storage_rel_path, fresh_att.storage_rel_path
                stats = await cleanup_expired_storage(db, workspace_ttl_hours=72, orphan_attachment_ttl_hours=24)
                return stats, old_rel, fresh_rel

        stats, old_rel, fresh_rel = asyncio.run(_age_and_sweep())
        old_disk = attachment_service._resolve_disk_path(old_rel)
        fresh_disk = attachment_service._resolve_disk_path(fresh_rel)
        try:
            assert stats["workspaces_removed"] >= 1
            assert stats["orphan_attachments_marked"] >= 1
            assert not stale_ws_dir.exists()
            assert fresh_ws_dir.is_dir()
            assert not old_disk.exists()
            assert fresh_disk.is_file()
        finally:
            # 清理测试创建的未过期临时资源，保持仓库零污染
            client.delete(f"/api/v1/attachments/{fresh_orphan_uid}", headers=headers)
            if fresh_ws_dir.exists():
                import shutil

                shutil.rmtree(fresh_ws_dir, ignore_errors=True)


def test_pydantic_runner_modular_reexports_contract():
    """4.3: 验证 pydantic_runner 拆出独立助手模块后，所有重导出符号契约保持 100% 兼容。"""
    opts = pydantic_runner._normalize_ask_user_options(["方案 A | 推荐", "方案 B"])
    assert opts == [{"label": "方案 A", "description": "推荐"}, {"label": "方案 B", "description": ""}]

    qs = pydantic_runner._normalize_ask_user_questions(
        [pydantic_runner.AskUserQuestionItem(question="选择部署模式？", options=["Docker", "K8s"])]
    )
    assert len(qs) == 1 and qs[0]["id"] == "q1" and len(qs[0]["options"]) == 2

    res_json, summary = pydantic_runner._format_ask_user_tool_result({"selected_options": ["Docker"]}, InterruptState.APPROVED)
    assert '"answered": true' in res_json and "Docker" in summary
    assert pydantic_runner._parse_review_verdict("审查不通过 [VERDICT: REJECT]") == "REJECT"

    assert pydantic_runner._estimate_bytes("hello中国") == len("hello中国".encode("utf-8"))
    assert pydantic_runner._estimate_tokens("测试中英混合 token 估算") >= 1

    settings = pydantic_runner._build_effective_model_settings(
        provider_type=ModelProviderType.OPENAI_COMPATIBLE,
        model_cfg={"model_code": "qwen3-32b", "supports_reasoning": True, "params": {"temperature": 0.2}},
        thinking_mode=ThinkingMode.DISABLED,
    )
    assert settings["thinking"] is False
    assert settings["extra_body"]["enable_thinking"] is False
    assert settings["temperature"] == 0.2

    msg_list = [
        SessionMessage(
            message_uid="m1",
            session_uid="s1",
            run_uid="r1",
            seq=1,
            role=MessageRole.USER,
            content_text="第一句",
            parts_json=[],
        ),
        SessionMessage(
            message_uid="m2",
            session_uid="s1",
            run_uid="r1",
            seq=2,
            role=MessageRole.ASSISTANT,
            content_text="回复一",
            parts_json=[],
        ),
        SessionMessage(
            message_uid="m3",
            session_uid="s1",
            run_uid="r2",
            seq=3,
            role=MessageRole.USER,
            content_text="当前轮次",
            parts_json=[],
        ),
    ]
    hist = pydantic_runner._build_pydantic_history(msg_list, exclude_run_uid="r2")
    assert len(hist) == 2

    err_msg, err_detail = pydantic_runner._extract_error_details(
        TimeoutError("read timed out"),
        {"model": {"provider_code": "demo", "model_code": "m1", "base_url": "http://127.0.0.1/v1"}},
    )
    assert "连接中断" in err_msg and err_detail["cause_type"] == "TimeoutError"
