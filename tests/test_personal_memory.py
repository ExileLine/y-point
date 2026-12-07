# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 13:05:10
# @Author  : yangyuexiong
# @File    : test_personal_memory.py

"""通过真实登录和隔离业务库验证个人记忆。"""

import asyncio

from sqlalchemy import delete, update

from app.models.identity.admin import Admin
from app.models.agents.agent_share import AgentShare
from tests.test_ag_ui import environment

BASE = "/api/v1/memories"


def test_manual_memory_is_visible_only_to_its_owner(tmp_path):
    """保存手工偏好后只能由本人从管理 API 读取。"""

    async def exercise():
        """登录两个真实账号并使用相同的 Agent 场景。"""
        async with environment(tmp_path) as (_, client, owner):
            response = await client.post(
                BASE,
                headers=owner,
                json={
                    "title": "周报格式",
                    "memory_text": "使用三段式。",
                    "scope": "account",
                },
            )
            assert response.status_code == 201
            assert response.headers["cache-control"] == "private, no-store"
            memory = response.json()["data"]
            assert memory["source"] == "manual" and memory["version"] == 1
            assert (await client.get(f"{BASE}/{memory['id']}", headers=owner)).json()["data"]["memory_text"] == "使用三段式。"
            login = await client.post(
                "/api/v1/auth/login",
                json={
                    "identifier": "ag-ui-other",
                    "password": "StrongPassword123",
                },
            )
            other = {
                "Authorization": f"Bearer {login.json()['data']['access_token']}",
            }
            assert (await client.get(BASE, headers=other)).json()["data"]["items"] == []
            assert (await client.get(f"{BASE}/{memory['id']}", headers=other)).status_code == 404
            assert (await client.get(f"{BASE}/export")).status_code == 401
            assert (await client.get(f"{BASE}/export", headers=other)).json() == {"schema_version": 1, "items": []}
            updated = await client.put(
                f"{BASE}/{memory['id']}", headers=owner,
                json=dict(title="新版周报格式", memory_text="使用更新后的三段式。", aliases=["每周汇报版式"], expected_version=1),
            )
            assert updated.status_code == 200
            export = await client.get(f"{BASE}/export", headers=owner)
            assert export.headers["cache-control"] == "private, no-store"
            assert export.headers["content-disposition"] == 'attachment; filename="personal-memories.json"'
            document = export.json()
            assert document["schema_version"] == 1 and len(document["items"]) == 1
            item = document["items"][0]
            assert item["id"] == memory["id"] and item["version"] == 2 and item["aliases"] == ["每周汇报版式"]
            assert set(item) == {"id", "title", "memory_text", "aliases", "scope", "agent_id", "version", "updated_at", "source", "expires_at"}
            assert (await client.delete(f"{BASE}/{memory['id']}?expected_version=2", headers=owner)).status_code == 200
            assert (await client.get(f"{BASE}/export", headers=owner)).json()["items"] == []

    asyncio.run(exercise())


def test_corrections_and_purge_require_current_versions(tmp_path):
    """旧编辑或旧清除确认无法覆盖新内容，清除会删除历史并推进边界。"""

    async def exercise():
        """核对开关独立持久化、更正历史和清除后的管理状态。"""
        async with environment(tmp_path) as (_, client, headers):
            settings_path = f"{BASE}/settings"
            defaults = (await client.get(settings_path, headers=headers)).json()["data"]
            assert defaults == dict(allow_extraction=False, extraction_agent_ids=None, allow_use=False, revision=0, generation=0, cleared_at=None)
            flags = dict(expected_revision=0, allow_extraction=False, allow_use=True)
            saved = await client.put(settings_path, headers=headers, json=flags)
            assert saved.status_code == 200
            assert (await client.put(settings_path, headers=headers, json=flags)).status_code == 409
            fields = dict(title="周报格式", memory_text="三段式", scope="account")
            created = (await client.post(BASE, headers=headers, json=fields)).json()["data"]
            url = f"{BASE}/{created['id']}"
            correction = dict(fields, memory_text="四段式", expected_version=1)
            corrected = await client.put(url, headers=headers, json=correction)
            assert corrected.json()["data"]["version"] == 2
            assert (await client.put(url, headers=headers, json=correction)).status_code == 409
            old = (await client.get(f"{url}/versions", headers=headers)).json()["data"]["items"]
            assert [(row["version"], row["memory_text"]) for row in old] == [(1, "三段式")]
            assert (await client.delete(f"{url}?expected_version=1", headers=headers)).status_code == 409
            assert (await client.delete(f"{BASE}?expected_revision=1", headers=headers)).status_code == 409
            current = (await client.get(settings_path, headers=headers)).json()["data"]
            purged = (await client.delete(f"{BASE}?expected_revision={current['revision']}", headers=headers)).json()["data"]
            assert purged["generation"] == current["generation"] + 1 and purged["cleared_at"]
            assert purged["allow_use"] is True and purged["allow_extraction"] is False
            assert (await client.get(f"{url}/versions", headers=headers)).status_code == 404
            assert (await client.get(BASE, headers=headers)).json()["data"]["total"] == 0

    asyncio.run(exercise())


def test_shared_agent_does_not_share_memories(tmp_path):
    """撤销 Agent 授权后，本人仍可清理其手录记忆，其他账号不能访问。"""

    async def exercise():
        """使用真实账号验证共享可用性、撤权、删除和停用。"""
        async with environment(tmp_path) as (sessions, client, owner):
            login = await client.post("/api/v1/auth/login", json=dict(identifier="ag-ui-other", password="StrongPassword123"))
            guest = dict(Authorization=f"Bearer {login.json()['data']['access_token']}")
            draft = dict(title="共享 Agent 周报", memory_text="保留风险项", scope="agent", agent_id=1)
            assert (await client.post(BASE, headers=guest, json=draft)).status_code == 404
            async with sessions.begin() as db:
                db.add(AgentShare(agent_id=1, user_id=2))
            response = await client.post(BASE, headers=guest, json=draft)
            assert response.status_code == 201
            item = response.json()["data"]
            assert item["state"] == "active" and item["agent_name"] == "协议助手"
            detail = f"{BASE}/{item['id']}"
            assert (await client.get(detail, headers=owner)).status_code == 404
            assert (await client.get(f"{detail}/versions", headers=owner)).status_code == 404
            assert (await client.delete(f"{detail}?expected_version=1", headers=owner)).status_code == 404
            async with sessions.begin() as db:
                await db.execute(delete(AgentShare).where(AgentShare.agent_id == 1, AgentShare.user_id == 2))
            unavailable = (await client.get(detail, headers=guest)).json()["data"]
            assert unavailable["state"] == "scope_unavailable" and unavailable["agent_name"] is None
            corrected = await client.put(detail, headers=guest, json=dict(draft, memory_text="保留风险与依赖", expected_version=1))
            assert corrected.status_code == 200
            assert (await client.delete(f"{detail}?expected_version=2", headers=guest)).status_code == 200
            assert (await client.get(detail, headers=guest)).status_code == 404
            async with sessions.begin() as db:
                await db.execute(update(Admin).where(Admin.id == 2).values(status=0))
            assert (await client.get(BASE, headers=guest)).status_code == 401

    asyncio.run(exercise())


def test_concurrent_edit_and_clear_preserve_newer_data(tmp_path):
    """两个设备并发更正只能成功一次，旧清除确认不会删除获胜版本。"""

    async def exercise():
        """通过 API 并发提交同一基线并读取获胜内容。"""
        async with environment(tmp_path) as (_, client, headers):
            base = dict(title="周报格式", memory_text="初始格式")
            item = (await client.post(BASE, headers=headers, json=base)).json()["data"]
            settings = (await client.get(f"{BASE}/settings", headers=headers)).json()["data"]
            detail = f"{BASE}/{item['id']}"
            edits = await asyncio.gather(
                client.put(detail, headers=headers, json=dict(base, memory_text="格式 A", expected_version=1)),
                client.put(detail, headers=headers, json=dict(base, memory_text="格式 B", expected_version=1)),
            )
            assert sorted(response.status_code for response in edits) == [200, 409]
            assert (await client.delete(f"{BASE}?expected_revision={settings['revision']}", headers=headers)).status_code == 409
            current = (await client.get(detail, headers=headers)).json()["data"]
            winner = next(response.json()["data"] for response in edits if response.status_code == 200)
            assert current["memory_text"] == winner["memory_text"] and current["version"] == 2

    asyncio.run(exercise())
