# @Time    : 2026-12-15 09:30:00
# @Author  : yangyuexiong
# @File    : test_web_tools.py

"""内置联网搜索（web_search）与网页正文抓取（fetch_webpage）离线单元测试与真实 PydanticAI 端到端测试。"""

import asyncio
from collections.abc import AsyncIterator
import json
import os
import socket

from fastapi.testclient import TestClient
import httpx
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from app.core.config import get_config
from app.main import create_app
from app.runtime.engine import pydantic_runner
from app.runtime.harness import web_toolset
from app.services.runs import run_service

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")


def _login_headers(client: TestClient, username: str = "admin", password: str = "admin123") -> dict[str, str]:
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    token = resp.json()["data"]["token"]
    return {"Authorization": f"Bearer {token}"}


def _parse_sse_events(body: str) -> list[dict]:
    events: list[dict] = []
    for line in body.splitlines():
        if line.startswith("data: "):
            raw = line[6:].strip()
            if raw:
                try:
                    events.append(json.loads(raw))
                except json.JSONDecodeError:
                    pass
    return events


def _patch_real_function_model(monkeypatch, model_obj):
    real_build_snapshot = run_service.build_agent_config_snapshot

    async def fake_snapshot(*args, **kwargs):
        snap = await real_build_snapshot(*args, **kwargs)
        snap["model"] = {
            **snap["model"],
            "provider_code": "openai_web",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19996/v1",
            "model_code": "fake-web-model",
            "supports_vision": False,
            "supports_reasoning": False,
        }
        snap["runtime_settings"] = {
            **(snap.get("runtime_settings") or {}),
            "enable_subagent_delegation": False,
            "max_subagent_depth": 1,
        }
        return snap

    async def fake_creds(_provider_uid: str):
        return "sk-test-web", "http://127.0.0.1:19996/v1", "openai_compatible"

    async def fake_cfg(_provider_uid: str):
        return {
            "provider_code": "openai_web",
            "provider_type": "openai_compatible",
            "base_url": "http://127.0.0.1:19996/v1",
            "api_key": "sk-test-web",
            "timeout_seconds": 30,
            "max_retries": 1,
            "extra_headers": {},
        }

    async def noop_close(_model):
        return None

    monkeypatch.setattr(run_service, "build_agent_config_snapshot", fake_snapshot)
    monkeypatch.setattr(pydantic_runner, "resolve_provider_credentials", fake_creds)
    monkeypatch.setattr(pydantic_runner, "resolve_provider_runtime_config", fake_cfg)
    monkeypatch.setattr(pydantic_runner, "build_pydantic_ai_model", lambda **_kwargs: model_obj)
    monkeypatch.setattr(pydantic_runner, "close_pydantic_ai_model", noop_close)


def test_ssrf_url_validation_blocks_private_loopback_and_bad_schemes(monkeypatch):
    """验证 SSRF 校验严格拦截非法协议、本机/私网/云元数据 IP、IPv6 映射地址及凭据注入，并放行公网地址。"""

    async def _run():
        blocked_urls = [
            "",
            "file:///etc/passwd",
            "ftp://example.com/a.txt",
            "http://user:pass@93.184.216.34/secret",
            "http://localhost:8000/api",
            "http://foo.localhost/test",
            "http://service.internal/admin",
            "http://127.0.0.1:8080/health",
            "http://10.0.0.5/db",
            "http://172.16.0.1/",
            "http://192.168.1.1/",
            "http://169.254.169.254/latest/meta-data/",
            "http://[::1]:8000/",
            "http://[::ffff:127.0.0.1]/",
        ]
        for bad in blocked_urls:
            ok, err = await web_toolset.validate_public_http_url(bad, allow_private_networks=False)
            assert ok is False, f"应拦截非法/内网地址: {bad}"
            assert err

        # 公网字面量 IP 应放行
        ok_pub, err_pub = await web_toolset.validate_public_http_url("https://93.184.216.34/docs", allow_private_networks=False)
        assert ok_pub is True and err_pub is None

        # 域名解析到内网 IP 时应拦截，解析到公网 IP 时放行
        loop = asyncio.get_running_loop()

        async def fake_getaddrinfo(host, port, **_kwargs):
            if host == "rebind.example.com":
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.20.30.40", port))]
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

        monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)
        ok_rebind, err_rebind = await web_toolset.validate_public_http_url("https://rebind.example.com/", allow_private_networks=False)
        assert ok_rebind is False and "受限内网" in (err_rebind or "")

        ok_dom, err_dom = await web_toolset.validate_public_http_url("https://docs.example.com/guide", allow_private_networks=False)
        assert ok_dom is True and err_dom is None

        # 显式开启 allow_private_networks=True 时允许企业内网抓取
        ok_intranet, _ = await web_toolset.validate_public_http_url("http://10.0.0.5/wiki", allow_private_networks=True)
        assert ok_intranet is True

    asyncio.run(_run())


def test_fetch_webpage_html_to_markdown_pagination_and_redirect_ssrf(monkeypatch):
    """验证网页抓取 HTML->Markdown 清洗（去导航/脚本、留表格/链接）、分页读取、二进制拒绝与重定向 SSRF 拦截。"""
    sample_html = """<!doctype html>
<html>
<head>
  <title>FastAPI 异步最佳实践</title>
  <meta property="og:title" content="FastAPI 异步最佳实践指南" />
  <style>.nav { color: red; }</style>
  <script>console.log("should_not_appear")</script>
</head>
<body>
  <nav><a href="/home">顶部导航菜单不应出现在正文</a></nav>
  <main>
    <h1>核心要点</h1>
    <p>参考官方文档 <a href="/async-guide">异步章节</a> 获取更多细节。这里补充足够长的正文说明，
    确保 main 区域超过两百字符阈值从而自动优先提取主体内容并过滤周边干扰栏目与广告噪声信息，
    方便大模型聚焦核心技术细节完成高质量问答与摘要归纳任务。</p>
    <p>第二段内容包含 <code>asyncio.gather</code> 与性能对比：</p>
    <table>
      <tr><th>方案</th><th>QPS</th></tr>
      <tr><td>同步</td><td>1200</td></tr>
      <tr><td>异步</td><td>8500</td></tr>
    </table>
    <pre>async def fetch(): return "ok"</pre>
  </main>
  <footer>Copyright 2026 页脚版权</footer>
</body>
</html>"""

    def handler(request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        if url_str == "https://docs.example.com/article":
            return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, content=sample_html.encode("utf-8"))
        if url_str == "https://docs.example.com/to-metadata":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"})
        if url_str == "https://docs.example.com/report.pdf":
            return httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF-1.4 fake")
        if url_str == "https://docs.example.com/data.json":
            return httpx.Response(200, headers={"content-type": "application/json"}, json={"version": "2.0", "ok": True})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)

    async def _run():
        loop = asyncio.get_running_loop()

        async def fake_getaddrinfo(_host, port, **_kwargs):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

        monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)

        # 1. HTML 转干净 Markdown 并验证分页
        res1 = await web_toolset.execute_fetch_webpage(
            "https://docs.example.com/article",
            max_chars=500,
            start_char=0,
            http_transport=transport,
        )
        assert res1["ok"] is True, res1
        assert res1["title"] == "FastAPI 异步最佳实践指南"
        md = res1["content_markdown"]
        assert "should_not_appear" not in md
        assert "顶部导航菜单" not in md
        assert "页脚版权" not in md
        assert "# 核心要点" in md
        assert "[异步章节](https://docs.example.com/async-guide)" in md

        full_res = await web_toolset.execute_fetch_webpage(
            "https://docs.example.com/article",
            max_chars=8000,
            start_char=0,
            http_transport=transport,
        )
        assert "| 方案 | QPS |" in full_res["content_markdown"]
        assert 'async def fetch(): return "ok"' in full_res["content_markdown"]
        assert full_res["has_more"] is False

        # 2. 重定向指向云元数据内网 IP 必须被逐跳 SSRF 校验拦截
        redir = await web_toolset.execute_fetch_webpage(
            "https://docs.example.com/to-metadata",
            http_transport=transport,
        )
        assert redir["ok"] is False
        assert "安全策略" in redir["error"]

        # 3. 二进制 PDF 返回明确提示而非乱码
        pdf_res = await web_toolset.execute_fetch_webpage(
            "https://docs.example.com/report.pdf",
            http_transport=transport,
        )
        assert pdf_res["ok"] is False
        assert "二进制" in pdf_res["error"]

        # 4. JSON 接口美观格式化
        json_res = await web_toolset.execute_fetch_webpage(
            "https://docs.example.com/data.json",
            http_transport=transport,
        )
        assert json_res["ok"] is True
        assert '"version": "2.0"' in json_res["content_markdown"]

    asyncio.run(_run())


def test_web_search_multi_provider_and_auto_fallback(monkeypatch):
    """验证 Tavily / Brave / Serper / SearXNG / DuckDuckGo / Bing RSS 解析及 auto 模式失败自动降级。"""
    conf = get_config()
    ddg_html = """
    <div class="result">
      <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Ffastapi.tiangolo.com%2F">FastAPI Official Docs</a>
      <a class="result__snippet">High performance Python web framework.</a>
    </div>
    """
    bing_rss = """<?xml version="1.0" encoding="utf-8"?>
    <rss version="2.0"><channel>
      <item>
        <title>PydanticAI Release Notes</title>
        <link>https://ai.pydantic.dev/changelog/</link>
        <description>Latest PydanticAI v2 updates and streaming API.</description>
        <pubDate>Tue, 15 Dec 2026 00:00:00 GMT</pubDate>
      </item>
    </channel></rss>"""

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == "api.tavily.com":
            if "fail_tavily" in request.content.decode("utf-8", errors="ignore"):
                return httpx.Response(503, text="upstream down")
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "Tavily Hit",
                            "url": "https://example.org/tavily",
                            "content": "Structured snippet from Tavily",
                            "published_date": "2026-12-15",
                        }
                    ]
                },
            )
        if host == "html.duckduckgo.com":
            if "fail_ddg" in request.content.decode("utf-8", errors="ignore"):
                return httpx.Response(429, text="rate limited")
            return httpx.Response(200, text=ddg_html)
        if host == "cn.bing.com":
            return httpx.Response(200, headers={"content-type": "application/rss+xml"}, text=bing_rss)
        if host == "searx.local.test":
            return httpx.Response(
                200,
                json={"results": [{"title": "SearXNG Hit", "url": "https://example.org/searx", "content": "Self-hosted search"}]},
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)

    async def _run():
        # 1. 配置了 Tavily 时 auto 优先命中 Tavily
        monkeypatch.setattr(conf, "WEB_SEARCH_ENABLED", True)
        monkeypatch.setattr(conf, "WEB_SEARCH_PROVIDER", "auto")
        monkeypatch.setattr(conf, "WEB_SEARCH_TAVILY_API_KEY", "tvly-test-key")
        monkeypatch.setattr(conf, "WEB_SEARCH_BRAVE_API_KEY", None)
        monkeypatch.setattr(conf, "WEB_SEARCH_SERPER_API_KEY", None)
        monkeypatch.setattr(conf, "WEB_SEARCH_SEARXNG_URL", None)

        r_tavily = await web_toolset.execute_web_search("FastAPI latest", http_transport=transport)
        assert r_tavily["ok"] is True
        assert r_tavily["provider"] == "tavily"
        assert r_tavily["results"][0]["url"] == "https://example.org/tavily"

        # 2. Tavily 503 -> 自动降级到 DuckDuckGo 并解包 uddg 链接
        r_ddg = await web_toolset.execute_web_search("fail_tavily FastAPI", http_transport=transport)
        assert r_ddg["ok"] is True
        assert r_ddg["provider"] == "duckduckgo"
        assert r_ddg["results"][0]["url"] == "https://fastapi.tiangolo.com/"
        assert r_ddg.get("fallback_notes")

        # 3. Tavily 503 且 DuckDuckGo 429 -> 自动继续降级到 Bing RSS
        r_bing = await web_toolset.execute_web_search("fail_tavily fail_ddg PydanticAI", http_transport=transport)
        assert r_bing["ok"] is True
        assert r_bing["provider"] == "bing"
        assert r_bing["results"][0]["url"] == "https://ai.pydantic.dev/changelog/"

        # 4. 显式指定 SearXNG
        monkeypatch.setattr(conf, "WEB_SEARCH_PROVIDER", "searxng")
        monkeypatch.setattr(conf, "WEB_SEARCH_SEARXNG_URL", "https://searx.local.test")
        r_searx = await web_toolset.execute_web_search("self hosted", http_transport=transport)
        assert r_searx["ok"] is True
        assert r_searx["provider"] == "searxng"
        assert r_searx["results"][0]["title"] == "SearXNG Hit"

    asyncio.run(_run())


def test_real_pydantic_web_search_and_fetch_end_to_end_and_toggle(monkeypatch):
    """端到端验证 AG-UI 调用内置 web_search 与 fetch_webpage、本轮关闭联网开关隔离，以及 /tools/web-status 接口。"""
    seen_tool_names: list[list[str]] = []
    turn_state = {"calls": 0}

    async def fake_web_search(**kwargs):
        return {
            "ok": True,
            "provider": "bing",
            "query": kwargs.get("query", ""),
            "result_count": 1,
            "results": [
                {
                    "rank": 1,
                    "title": "Y-Point 官方文档",
                    "url": "https://docs.ypoint.dev/release",
                    "domain": "docs.ypoint.dev",
                    "snippet": "Y-Point 现已支持内置联网搜索与网页正文抓取。",
                    "published_date": "2026-12-15",
                }
            ],
        }

    async def fake_fetch_webpage(**kwargs):
        return {
            "ok": True,
            "url": kwargs.get("url", ""),
            "final_url": kwargs.get("url", ""),
            "status_code": 200,
            "content_type": "text/html",
            "title": "Y-Point 官方文档",
            "total_chars": 42,
            "start_char": 0,
            "end_char": 42,
            "has_more": False,
            "next_start_char": None,
            "truncated_download": False,
            "content_markdown": "# Y-Point\n支持 Tavily/Brave/Serper/SearXNG/Bing。",
        }

    monkeypatch.setattr(pydantic_runner, "execute_web_search", fake_web_search)
    monkeypatch.setattr(pydantic_runner, "execute_fetch_webpage", fake_fetch_webpage)

    async def stream_fn(
        _messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str | dict[int, DeltaToolCall]]:
        turn_state["calls"] += 1
        tool_names = sorted(t.name for t in (info.function_tools or []))
        seen_tool_names.append(tool_names)

        if "web_search" in tool_names and turn_state["calls"] == 1:
            yield {
                0: DeltaToolCall(
                    name="web_search",
                    json_args=json.dumps({"query": "Y-Point 联网搜索", "max_results": 3}, ensure_ascii=False),
                    tool_call_id="tc_ws_1",
                )
            }
            return
        if "fetch_webpage" in tool_names and turn_state["calls"] == 2:
            yield {
                0: DeltaToolCall(
                    name="fetch_webpage",
                    json_args=json.dumps({"url": "https://docs.ypoint.dev/release"}, ensure_ascii=False),
                    tool_call_id="tc_wf_1",
                )
            }
            return
        yield "已核验来源 [Y-Point 官方文档](https://docs.ypoint.dev/release)，支持多引擎搜索与网页抓取。"

    _patch_real_function_model(monkeypatch, FunctionModel(stream_function=stream_fn))

    with TestClient(create_app()) as client:
        headers = _login_headers(client)

        # 1. 验证 /api/v1/tools/web-status
        st_resp = client.get("/api/v1/tools/web-status", headers=headers)
        assert st_resp.status_code == 200, st_resp.text
        st_data = st_resp.json()["data"]
        assert st_data["search_enabled"] is True
        assert st_data["fetch_enabled"] is True
        assert isinstance(st_data["active_providers"], list) and len(st_data["active_providers"]) >= 1

        # 2. 开启联网开关：挂载并执行 web_search + fetch_webpage
        sess_uid = client.post("/api/v1/sessions", headers=headers, json={"title": "联网工具测试"}).json()["data"][
            "session_uid"
        ]
        r1 = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={
                "threadId": sess_uid,
                "messages": [{"role": "user", "content": "帮我查一下 Y-Point 联网功能"}],
                "forwardedProps": {"thinking_mode": "disabled", "enable_web_search": True},
            },
        )
        assert r1.status_code == 200, r1.text
        run1_uid = r1.headers["X-Run-Uid"]
        ev1 = _parse_sse_events(r1.text)
        assert any(ev.get("type") == "RUN_FINISHED" for ev in ev1)
        assert "web_search" in seen_tool_names[0] and "fetch_webpage" in seen_tool_names[0]

        tree1 = client.get(f"/api/v1/runs/{run1_uid}/tree", headers=headers).json()["data"]
        inv_names = [inv["tool_name"] for inv in tree1["tool_invocations"]]
        assert "web_search" in inv_names
        assert "fetch_webpage" in inv_names

        # 3. 本轮显式关闭 enable_web_search=False：模型侧不挂载 web_search / fetch_webpage
        seen_tool_names.clear()
        r2 = client.post(
            "/api/v1/ag-ui/runs",
            headers=headers,
            json={
                "threadId": sess_uid,
                "messages": [{"role": "user", "content": "离线纯推理回答"}],
                "forwardedProps": {"thinking_mode": "disabled", "enable_web_search": False},
            },
        )
        assert r2.status_code == 200, r2.text
        assert seen_tool_names and "web_search" not in seen_tool_names[0] and "fetch_webpage" not in seen_tool_names[0]
