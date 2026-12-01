# -*- coding: utf-8 -*-
# @Time    : 2026-12-01 17:59:42
# @Author  : yangyuexiong
# @File    : test_prompt_history.py

"""从私有 Agent、Run 与真实模型客户端验证版本及评测边界。"""

import asyncio
import os
from hashlib import sha256
from urllib.parse import urlsplit

import pytest
from langchain_core.messages import AIMessage

from app.api.v1 import prompt_history
from app.models.provider_connection import ProviderConnection
from tests.ag_ui_helpers import submit_agent_run
from tests.test_ag_ui import environment


@pytest.mark.parametrize("use_http", [False, True])
def test_saved_versions_and_private_comparison(tmp_path, monkeypatch, use_http):
    """验证版本递增、在途快照、按样本报告和人工复核。"""
    endpoint = os.getenv("IT09_MODEL_SIMULATION_URL")
    if use_http and not endpoint:
        pytest.skip("未启动本地评测模拟")
    if use_http:
        assert urlsplit(endpoint).hostname == "127.0.0.1"

    class Model:
        """使用可控错误覆盖逐项失败。"""

        async def ainvoke(self, messages):
            """空匹配时让旧版本超时，其他项继续。"""
            if "no_match" in messages[-1].content and messages[0].content == "测试指令一":
                raise TimeoutError
            return AIMessage(content="雪松-7314" if "雪松" in messages[-1].content else "本次没有查到。")

    async def exercise():
        """走正式接口并验证两个账号访问同一份评测的界限。"""
        async with environment(tmp_path) as (sessions, client, headers):
            if use_http:
                async with sessions.begin() as db:
                    provider = await db.get(ProviderConnection, 1)
                    provider.base_url = endpoint
                    provider.kind = "openai_compatible"
            else:
                monkeypatch.setattr(prompt_history, "build_chat_model", lambda *args, **kwargs: Model())
            created = await client.post("/api/v1/agents", headers=headers, json=dict(name="指令测试", system_prompt="测试指令一", default_model_id=1))
            assert created.status_code == 201, created.text
            agent = created.json()["data"]
            root = f"/api/v1/agents/{agent['id']}"
            private = root + "/prompts"
            assert agent["prompt_version"] == 1
            session = (await client.post(root + "/sessions", headers=headers, json=dict(title="指令快照"))).json()["data"]["id"]
            run = (await submit_agent_run(client, f"{root}/sessions/{session}/runs", headers=headers, json=dict(input_text="测试"))).json()["data"]
            assert run["prompt_version"] == 1
            for config_version, fields, expected in [
                (1, dict(name="改名"), 1),
                (2, dict(system_prompt="测试指令二"), 2),
                (3, dict(system_prompt="测试指令二"), 2),
            ]:
                response = await client.put(root, headers=headers, json=dict(expected_version=config_version, **fields))
                assert response.status_code == 200 and response.json()["data"]["prompt_version"] == expected
            assert (await client.put(root, headers=headers, json=dict(expected_version=1, system_prompt="过期"))).status_code == 409
            snapshot = (await client.get(f"{private}/runs/{run['id']}", headers=headers)).json()["data"]
            assert snapshot == dict(version=1, content="测试指令一")
            version = (await client.get(private + "/versions/2?base=1", headers=headers)).json()["data"]
            assert version["digest"] == sha256("测试指令二".encode()).hexdigest() and "-测试指令一\n+测试指令二" in version["diff"]
            post = private + "/evaluations"
            question = "我的周报签名是什么？\n本轮 search_personal_memory 的固定测试结果："
            samples = [
                dict(question=question + '{"status":"no_match","hits":[]}'),
                dict(question=question + '{"status":"hit","hits":[{"memory_text":"雪松-7314"}]}', expected_contains="雪松-7314"),
            ]
            comparison = dict(base=1, candidate=2, samples=samples)
            assert (await client.post(post, headers=headers, json=dict(base=1, candidate=2))).status_code == 400
            for invalid in ([], [dict(question=" ")], samples * 2):
                assert (await client.post(post, headers=headers, json={**comparison, "samples": invalid})).status_code == 400
            assert (await client.post(post, headers=headers, json={**comparison, "base": 2})).status_code == 422
            response = await client.post(post, headers=headers, json=comparison)
            assert response.status_code == 201, response.text
            report = response.json()["data"]
            empty, hit = report["samples"]
            assert [item["question"] for item in report["samples"]] == [sample["question"] for sample in samples]
            assert all(item["automatic_pass"] for item in hit["answers"])
            assert empty["answers"][1]["automatic_pass"] is None
            assert empty["answers"][1]["answer"] == "本次没有查到。"
            if use_http:
                assert empty["answers"][0]["answer"] == "测试错误签名"
                assert all(item["total_tokens"] == 20 for sample in report["samples"] for item in sample["answers"])
            else:
                assert empty["answers"][0]["error"] and hit["answers"][0]["total_tokens"] is None
            review = f"{post}/{report['id']}/review"
            payload = dict(sample=0, version=2, expected_revision=1, passed=True)
            assert (await client.put(review, headers=headers, json=payload)).status_code == 200
            assert (await client.put(review, headers=headers, json=payload)).status_code == 409
            saved = (await client.get(post, headers=headers)).json()["data"]["items"][0]
            assert saved["samples"][0]["answers"][1]["manual_pass"] and saved["revision"] == 2
            assert (await client.post(root + "/shares", headers=headers, json=dict(user_id=2))).status_code == 200
            login = await client.post("/api/v1/auth/login", json=dict(identifier="ag-ui-other", password="StrongPassword123"))
            shared = dict(Authorization="Bearer " + login.json()["data"]["access_token"])
            for route in [post, private + "/versions/1", f"{private}/runs/{run['id']}"]:
                assert (await client.get(route, headers=shared)).status_code == 404
            assert (await client.post(post, headers=shared, json=comparison)).status_code == 404
            assert (await client.put(review, headers=shared, json=payload)).status_code == 404

    asyncio.run(exercise())
