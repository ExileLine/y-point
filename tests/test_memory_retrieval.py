# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 13:45:43
# @Author  : yangyuexiong
# @File    : test_memory_retrieval.py

"""通过真实会话、检查点和模型接口验证个人记忆。"""

import asyncio
import json

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool

from app.services.runs.run_executor import execute_text_run
from app.services.tools.worker_tools import make_worker_tool_resolver
from tests.ag_ui_helpers import submit_agent_run
from tests.test_ag_ui import environment
from tests.test_knowledge import KnowledgeModel

NO_MATCH_RESULT = dict(status="no_match", hits=[], message="本次查询未找到相关的个人记忆。")


def memory_result(message: ToolMessage) -> dict:
    """检查模型收到记忆来源，旧检查点空结果允许通用工具来源。"""
    if message.content.startswith("<yp-data:"):
        envelope = json.loads(message.content.splitlines()[1])
        if envelope["source"] == "memory":
            assert envelope["owned_by_current_user"] is True
        else:
            assert envelope["source"] == "tool_result" and not envelope["content"]["hits"]
        return envelope["content"]
    result = json.loads(message.content)
    assert not result["hits"]
    return result


async def _query(client, headers, sessions, checkpoint, path, query, *, tool_query=None, use_tool=True):
    """提交一轮会话并捕获真实模型输入边界处的检索结果。"""
    response = await submit_agent_run(
        client,
        path,
        headers=headers,
        json={
            "input_text": query,
        },
    )
    assert response.status_code == 201, response.text
    run_id = response.json()["data"]["id"]
    observed = []

    class ProbeModel(KnowledgeModel):
        """用受控回复核对工具启用和实际收到的结果。"""

        def bind_tools(self, tools, **kwargs):
            """关闭开关时不展示检索工具。"""
            assert ("search_personal_memory" in {tool.name for tool in tools}) == use_tool
            return self

        async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
            """检查旧工具正文未复用，捕获本次工具响应。"""
            historical = [message for message in messages[:-1] if isinstance(message, ToolMessage) and message.name == "search_personal_memory"]
            assert all("memory_text" not in message.content for message in historical)
            last = messages[-1]
            answer = AIMessage(content="受控完成")
            if isinstance(last, ToolMessage):
                result = memory_result(last)
                if result["status"] == "no_match":
                    system_text = " ".join(str(message.content) for message in messages if isinstance(message, SystemMessage))
                    assert "不能据此断言用户从未保存过相关记忆或推翻历史命中" in system_text
                observed.append(result)
            elif isinstance(last, HumanMessage) and last.content == query and use_tool:
                answer = AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": f"memory-{run_id}",
                            "name": "search_personal_memory",
                            "args": {
                                "query": tool_query if tool_query is not None else query,
                            },
                        },
                    ],
                )
            return ChatResult(generations=[ChatGeneration(message=answer)])

    model = ProbeModel(responses=[])
    async with asyncio.timeout(10):
        result = await execute_text_run(sessions, run_id, model, checkpoint, resolve_tools=make_worker_tool_resolver(sessions))
    assert result.state == "completed", result.failure_code
    return f"/api/v1/runs/{run_id}/memory-retrievals", observed


def test_current_memory_is_delivered_only_after_explicit_search(tmp_path):
    """新会话只在调用工具后收到记忆，并可核对本轮引用。"""

    async def exercise():
        """通过正式 API 写入记忆并从模型输入验证检索。"""
        async with environment(tmp_path) as (sessions, client, headers):
            created = await client.post(
                "/api/v1/memories",
                headers=headers,
                json={
                    "title": "周报签名",
                    "memory_text": "海盐河狸-4827",
                },
            )
            memory = created.json()["data"]
            flags = await client.put(
                "/api/v1/memories/settings",
                headers=headers,
                json={
                    "allow_extraction": False,
                    "allow_use": True,
                    "expected_revision": 1,
                },
            )
            assert flags.status_code == 200, flags.text
            run = await submit_agent_run(
                client,
                "/api/v1/agents/1/sessions/session/runs",
                headers=headers,
                json={
                    "input_text": "请查一下我的周报签名",
                },
            )
            assert run.status_code == 201, run.text
            run_id = run.json()["data"]["id"]

            class MemoryModel(KnowledgeModel):
                """仅在平台实际发送检索结果后生成测试回答。"""

                def bind_tools(self, tools, **kwargs):
                    """核对标准工具名可用于模型选择。"""
                    assert "search_personal_memory" in [tool.name for tool in tools]
                    return self

                async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
                    """第一包无记忆，第二包只含当前调用的授权命中。"""
                    if isinstance(messages[-1], ToolMessage):
                        hits = memory_result(messages[-1])["hits"]
                        assert [hit["memory_text"] for hit in hits] == ["海盐河狸-4827"]
                    else:
                        assert "海盐河狸-4827" not in str(messages)
                    return await super()._agenerate(messages, stop=stop, run_manager=run_manager, **kwargs)

            model = MemoryModel(
                responses=[
                    AIMessage(
                        content="",
                        tool_calls=[
                            {
                                "id": "memory-search",
                                "name": "search_personal_memory",
                                "args": {
                                    "query": "周报签名",
                                },
                            },
                        ],
                    ),
                    AIMessage(content="测试检索完成"),
                ],
            )
            result = await execute_text_run(sessions, run_id, model, tmp_path / "checkpoint.db", resolve_tools=make_worker_tool_resolver(sessions))
            assert result.state == "completed", result.failure_code
            route = f"/api/v1/runs/{run_id}/memory-retrievals"
            audit = await client.get(route, headers=headers)
            assert audit.status_code == 200, audit.text
            assert audit.headers["cache-control"] == "private, no-store"
            rows = audit.json()["data"]
            assert len(rows) == 1 and rows[0]["status"] == "hit"
            assert rows[0]["references"] == [
                {
                    "id": memory["id"],
                    "version": 1,
                    "title": "周报签名",
                    "source": "manual",
                    "scope": "account",
                },
            ]
            assert "海盐河狸-4827" not in audit.text
            assert b"\xe6\xb5\xb7\xe7\x9b\x90\xe6\xb2\xb3\xe7\x8b\xb8-4827" not in (tmp_path / "checkpoint.db").read_bytes()

    asyncio.run(exercise())


def test_owner_configured_aliases_match_without_global_synonyms(tmp_path):
    """重放实际对话中的同义词查询，核对模型收到的正文及空结果。"""
    from app.models.models.model_catalog import ModelCatalog

    async def exercise():
        """用公开记忆接口保存记录并走完整的会话工具链。"""
        async with environment(tmp_path) as (sessions, client, headers):
            async with sessions.begin() as db:
                (await db.get(ModelCatalog, 1)).context_window = 16_384
            base = "/api/v1/memories"
            path = "/api/v1/agents/1/sessions/session/runs"
            checkpoint = tmp_path / "checkpoint.db"
            drafts = [
                dict(title="周报签名", memory_text="雪松-7314", aliases=["周报落款", "每周汇报用什么落款"]),
                dict(title="周报模板", memory_text="测试模板"),
                dict(title="合同签名", memory_text="测试合同签名"),
            ]
            for draft in drafts:
                assert (await client.post(base, headers=headers, json=draft)).status_code == 201
            assert (
                await client.put(f"{base}/settings", headers=headers, json=dict(allow_use=True, allow_extraction=False, expected_revision=3))
            ).status_code == 200

            question = "请查个人记忆里每周汇报用什么落款"
            for query in ["周报落款", "每周汇报用什么落款"]:
                route, observed = await _query(client, headers, sessions, checkpoint, path, question, tool_query=query)
                assert observed[0]["status"] == "hit"
                assert [(item["title"], item["memory_text"]) for item in observed[0]["hits"]] == [("周报签名", "雪松-7314")]
                assert (await client.get(route, headers=headers)).json()["data"][0]["status"] == "hit"

            _, observed = await _query(client, headers, sessions, checkpoint, path, "合同落款")
            assert observed == [NO_MATCH_RESULT]

            assert (await client.post(base, headers=headers, json=dict(title="周报落款", memory_text="本期落款-9521"))).status_code == 201
            _, observed = await _query(client, headers, sessions, checkpoint, path, question, tool_query="周报落款")
            assert [item["title"] for item in observed[0]["hits"]] == ["周报落款", "周报签名"]

    asyncio.run(exercise())


def test_memory_correction_deletion_and_switch_in_existing_conversation(tmp_path):
    """旧来源随更正、关闭和删除失效，并可在同一会话检索当前版本。"""

    async def exercise():
        """用公开的记忆 API 变更数据，读取本轮与历史的结果。"""
        async with environment(tmp_path) as (sessions, client, headers):
            base = "/api/v1/memories"
            path = "/api/v1/agents/1/sessions/session/runs"
            checkpoint = tmp_path / "checkpoint.db"
            created = await client.post(
                base,
                headers=headers,
                json={
                    "title": "周报签名",
                    "memory_text": "旧签名-4827",
                },
            )
            entry = f"{base}/{created.json()['data']['id']}"

            async def switch(value):
                """保存调用时看到的集合版本。"""
                flags = (await client.get(f"{base}/settings", headers=headers)).json()["data"]
                assert (
                    await client.put(
                        f"{base}/settings",
                        headers=headers,
                        json={
                            "allow_use": value,
                            "allow_extraction": False,
                            "expected_revision": flags["revision"],
                        },
                    )
                ).status_code == 200

            await switch(True)
            original, observed = await _query(client, headers, sessions, checkpoint, path, "周报签名")
            assert observed[0]["hits"][0]["memory_text"] == "旧签名-4827"
            correction = await client.put(
                entry,
                headers=headers,
                json={
                    "title": "周报签名",
                    "memory_text": "新签名-7314",
                    "expected_version": 1,
                },
            )
            assert correction.status_code == 200
            old_rows = (await client.get(original, headers=headers)).json()["data"]
            assert old_rows[0]["status"] == "unavailable" and old_rows[0]["references"] == []
            current, observed = await _query(client, headers, sessions, checkpoint, path, "周报签名")
            assert [(hit["version"], hit["memory_text"]) for hit in observed[0]["hits"]] == [(2, "新签名-7314")]
            _, irrelevant = await _query(client, headers, sessions, checkpoint, path, "天气预报")
            assert irrelevant == [NO_MATCH_RESULT]
            await switch(False)
            rows = (await client.get(current, headers=headers)).json()["data"]
            assert rows[0]["status"] == "unavailable" and rows[0]["references"] == []
            empty, observed = await _query(client, headers, sessions, checkpoint, path, "周报签名", use_tool=False)
            assert observed == [] and (await client.get(empty, headers=headers)).json()["data"] == []
            await switch(True)
            assert (await client.delete(f"{entry}?expected_version=2", headers=headers)).status_code == 200
            empty, observed = await _query(client, headers, sessions, checkpoint, path, "周报签名")
            assert observed == [NO_MATCH_RESULT]
            assert (await client.get(empty, headers=headers)).json()["data"][0]["status"] == "no_match"
            assert (await client.get(current, headers=headers)).json()["data"][0]["references"] == []

    asyncio.run(exercise())


def test_memory_scope_and_account_are_checked_in_shared_agent(tmp_path):
    """共享 Agent 只搜运行者的来源，撤权后禁止读取旧运行记录。"""

    async def exercise():
        """通过共享、发布和撤权接口验证双方的会话记录。"""
        async with environment(tmp_path) as (sessions, client, owner):
            login = await client.post(
                "/api/v1/auth/login",
                json={
                    "identifier": "ag-ui-other",
                    "password": "StrongPassword123",
                },
            )
            guest = dict(Authorization=f"Bearer {login.json()['data']['access_token']}")
            share = "/api/v1/agents/1/shares"
            assert (await client.post(share, headers=owner, json=dict(user_id=2))).status_code == 200
            base = "/api/v1/memories"
            for headers, content in [(owner, "所有者私有签名"), (guest, "访客私有签名")]:
                response = await client.post(
                    base,
                    headers=headers,
                    json={
                        "title": "周报签名",
                        "memory_text": content,
                        "scope": "agent",
                        "agent_id": 1,
                    },
                )
                assert response.status_code == 201, response.text
                flags = await client.put(
                    f"{base}/settings",
                    headers=headers,
                    json={
                        "allow_use": True,
                        "allow_extraction": False,
                        "expected_revision": 1,
                    },
                )
                assert flags.status_code == 200, flags.text
            guest_session = await client.post("/api/v1/agents/1/sessions", headers=guest, json=dict(title="共享记忆检索"))
            assert guest_session.status_code == 201, guest_session.text
            session_id = guest_session.json()["data"]["id"]
            checkpoint = tmp_path / "checkpoint.db"
            guest_path = f"/api/v1/agents/1/sessions/{session_id}/runs"
            route, observed = await _query(client, guest, sessions, checkpoint, guest_path, "周报签名")
            assert [item["memory_text"] for item in observed[0]["hits"]] == ["访客私有签名"]
            assert (await client.get(route, headers=owner)).status_code == 404
            second_agent = await client.post("/api/v1/agents", headers=guest, json=dict(name="另一助手", default_model_id=1))
            assert second_agent.status_code == 201, second_agent.text
            second_id = second_agent.json()["data"]["id"]
            second_session = await client.post(f"/api/v1/agents/{second_id}/sessions", headers=guest, json=dict(title="另一会话"))
            assert second_session.status_code == 201, second_session.text
            second_path = f"/api/v1/agents/{second_id}/sessions/{second_session.json()['data']['id']}/runs"
            _, observed = await _query(client, guest, sessions, checkpoint, second_path, "周报签名")
            assert observed == [NO_MATCH_RESULT]
            assert (await client.delete(f"{share}/2", headers=owner)).status_code == 200
            assert (await client.get(route, headers=guest)).status_code == 404

    asyncio.run(exercise())


def test_matching_memories_fit_byte_and_item_limits(tmp_path):
    """多条长正文同时命中时，请求只带有界的有效 UTF-8 片段。"""

    async def exercise():
        """在正式模型请求上核对条数、正文截断及总字节。"""
        async with environment(tmp_path) as (sessions, client, headers):
            url = "/api/v1/memories"
            for index in range(4):
                response = await client.post(url, headers=headers, json=dict(title=f"周报签名{index}", memory_text="存档记录" * 350))
                assert response.status_code == 201, response.text
            flags = await client.put(f"{url}/settings", headers=headers, json=dict(allow_use=True, allow_extraction=False, expected_revision=4))
            assert flags.status_code == 200
            _, observed = await _query(
                client,
                headers,
                sessions,
                tmp_path / "checkpoint.db",
                "/api/v1/agents/1/sessions/session/runs",
                "周报签名",
            )
            assert len(observed) == 1 and len(observed[0]["hits"]) == 3
            for hit in observed[0]["hits"]:
                assert hit["truncated"] is True and len(hit["memory_text"].encode()) == 639
            assert len(json.dumps(observed[0], ensure_ascii=False, separators=(",", ":")).encode()) <= 3072

    asyncio.run(exercise())


def test_memory_changed_between_search_and_model_request_is_not_delivered(tmp_path):
    """在并行工具等待期间更正命中记录，模型不得收到旧版或未经检索的新版本。"""

    async def exercise():
        """通过公开记录观察搜索结束，再经本人 API 更正，跑完实际工具调用批次。"""
        async with environment(tmp_path) as (sessions, client, headers):
            url = "/api/v1/memories"
            draft = dict(title="周报签名", memory_text="禁止回放的签名")
            memory = (await client.post(url, headers=headers, json=draft)).json()["data"]
            assert (
                await client.put(
                    f"{url}/settings",
                    headers=headers,
                    json=dict(allow_use=True, allow_extraction=False, expected_revision=1),
                )
            ).status_code == 200
            response = await submit_agent_run(
                client,
                "/api/v1/agents/1/sessions/session/runs",
                headers=headers,
                json=dict(input_text="请查个人记忆里的周报签名"),
            )
            assert response.status_code == 201
            run_id = response.json()["data"]["id"]
            evidence = f"/api/v1/runs/{run_id}/memory-retrievals"
            seen = []

            @tool
            async def wait_for_user_edit() -> str:
                """模拟并行工具等待，由另一个设备更正已检索的记忆。"""
                async with asyncio.timeout(5):
                    while not (await client.get(evidence, headers=headers)).json()["data"]:
                        await asyncio.sleep(0.02)
                    corrected = await client.put(
                        f"{url}/{memory['id']}",
                        headers=headers,
                        json=dict(draft, memory_text="新的签名文本", expected_version=1),
                    )
                    assert corrected.status_code == 200, corrected.text
                return "更正已保存"

            resolver = make_worker_tool_resolver(sessions)

            async def resolve(db, run):
                """将等待另一设备更正的测试工具加入正式运行。"""
                tools, approvals = await resolver(db, run)
                return [*tools, wait_for_user_edit], approvals

            class ProbeModel(KnowledgeModel):
                """观测并行工具完成后模型真正收到的请求。"""

                async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
                    """收集模型正文字段中的授权结果。"""
                    seen.extend(memory_result(m) for m in messages if isinstance(m, ToolMessage) and m.name == "search_personal_memory")
                    return await super()._agenerate(messages, stop=stop, run_manager=run_manager, **kwargs)

            model = ProbeModel(
                responses=[
                    AIMessage(
                        content="",
                        tool_calls=[
                            {
                                "id": "shared-batch-search",
                                "name": "search_personal_memory",
                                "args": dict(query="周报签名"),
                            },
                            {
                                "id": "shared-batch-edit",
                                "name": "wait_for_user_edit",
                                "args": {},
                            },
                        ],
                    ),
                    AIMessage(content="已完成本轮检索"),
                ],
            )
            result = await execute_text_run(sessions, run_id, model, tmp_path / "checkpoint.db", resolve_tools=resolve)
            assert result.state == "completed", result.failure_code
            assert seen == [dict(status="unavailable", hits=[], message="本次查询未能读取个人记忆。")]
            rows = (await client.get(evidence, headers=headers)).json()["data"]
            assert rows[0]["status"] == "not_used" and rows[0]["references"] == []

    asyncio.run(exercise())
