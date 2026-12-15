# @Time    : 2026-12-15 09:20:00
# @Author  : yangyuexiong
# @File    : web_toolset.py

"""内置联网搜索（Tavily / Brave / Serper / SearXNG + DuckDuckGo / Bing 零密钥兜底）与带 SSRF 防护的网页正文抓取。"""

import asyncio
from html.parser import HTMLParser
import ipaddress
import json
import re
import socket
from typing import Any
from urllib.parse import parse_qs, unquote, urljoin, urlparse
import xml.etree.ElementTree as ET

import httpx
from loguru import logger

from app.core.config import get_config
from app.services.attachments.document_indexer import _table_to_markdown, decode_text_bytes

_USER_AGENT = (
    "Mozilla/5.0 (compatible; Y-PointBot/1.0; +https://github.com/yangyuexiong/y-point) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata.google.internal",
    "metadata.goog",
    "instance-data",
    "169.254.169.254",
}
_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")
_VALID_TIME_RANGES = {"day", "week", "month", "year"}
_ALL_PROVIDERS = ("tavily", "brave", "serper", "searxng", "duckduckgo", "bing")


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """判定 IP 是否属于私网、回环、链路本地、组播或保留地址（含 IPv4 映射的 IPv6 地址）。"""
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return _is_forbidden_ip(ip_obj.ipv4_mapped)
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


async def validate_public_http_url(
    raw_url: str,
    *,
    allow_private_networks: bool | None = None,
) -> tuple[bool, str | None]:
    """校验目标 URL 合法性并执行异步 DNS 解析级 SSRF 防护，阻止访问内网、回环与云元数据地址。"""
    url = (raw_url or "").strip()
    if not url:
        return False, "URL 不能为空"
    if len(url) > 2048:
        return False, "URL 长度超过限制（最多 2048 字符）"

    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        return False, f"仅支持 http/https 协议，已拦截非法协议：{scheme or 'unknown'}"
    if parsed.username or parsed.password:
        return False, "安全策略禁止 URL 中包含内嵌认证凭据"

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        return False, "URL 缺少有效主机名"

    conf = get_config()
    allow_private = conf.WEB_FETCH_ALLOW_PRIVATE_NETWORKS if allow_private_networks is None else allow_private_networks
    if allow_private:
        return True, None

    if hostname in _BLOCKED_HOSTNAMES or any(hostname.endswith(sfx) for sfx in _BLOCKED_HOST_SUFFIXES):
        return False, f"安全策略禁止访问本机或内网主机：{hostname}"

    # 1. 若主机本身为字面量 IP，直接判定
    try:
        literal_ip = ipaddress.ip_address(hostname)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if _is_forbidden_ip(literal_ip):
            return False, f"安全策略禁止访问内网/回环/保留 IP：{literal_ip}"
        return True, None

    # 2. 域名异步解析并逐一校验所有解析出的 A/AAAA 记录
    port = parsed.port or (443 if scheme == "https" else 80)
    try:
        loop = asyncio.get_running_loop()
        infos = await loop.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except Exception as exc:
        return False, f"域名解析失败（{hostname}）：{exc}"

    if not infos:
        return False, f"未能解析到有效 IP 地址：{hostname}"

    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        ip_str = str(sockaddr[0]).split("%", 1)[0]
        try:
            resolved_ip = ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        if _is_forbidden_ip(resolved_ip):
            return False, f"安全策略已拦截：域名 {hostname} 解析到受限内网地址 {resolved_ip}"

    return True, None


def resolve_web_search_provider_order(conf: Any | None = None) -> list[str]:
    """按服务端配置决定联网搜索引擎尝试顺序（auto 模式优先已配置密钥引擎并自动附加零密钥兜底）。"""
    cfg = conf or get_config()
    preferred = str(cfg.WEB_SEARCH_PROVIDER or "auto").strip().lower()
    if preferred and preferred != "auto":
        if preferred in _ALL_PROVIDERS:
            return [preferred]
        return ["duckduckgo", "bing"]

    order: list[str] = []
    if (cfg.WEB_SEARCH_TAVILY_API_KEY or "").strip():
        order.append("tavily")
    if (cfg.WEB_SEARCH_BRAVE_API_KEY or "").strip():
        order.append("brave")
    if (cfg.WEB_SEARCH_SERPER_API_KEY or "").strip():
        order.append("serper")
    if (cfg.WEB_SEARCH_SEARXNG_URL or "").strip():
        order.append("searxng")
    order.extend(["duckduckgo", "bing"])
    return order


def get_web_capabilities_status(conf: Any | None = None) -> dict[str, Any]:
    """返回不含明文密钥的联网搜索与网页抓取能力状态，供前端提示与配置检查使用。"""
    cfg = conf or get_config()
    order = resolve_web_search_provider_order(cfg)
    configured_api_providers = [
        name
        for name, present in (
            ("tavily", bool((cfg.WEB_SEARCH_TAVILY_API_KEY or "").strip())),
            ("brave", bool((cfg.WEB_SEARCH_BRAVE_API_KEY or "").strip())),
            ("serper", bool((cfg.WEB_SEARCH_SERPER_API_KEY or "").strip())),
            ("searxng", bool((cfg.WEB_SEARCH_SEARXNG_URL or "").strip())),
        )
        if present
    ]
    return {
        "search_enabled": bool(cfg.WEB_SEARCH_ENABLED),
        "fetch_enabled": bool(cfg.WEB_FETCH_ENABLED),
        "configured_provider": str(cfg.WEB_SEARCH_PROVIDER or "auto").strip().lower(),
        "active_providers": order if cfg.WEB_SEARCH_ENABLED else [],
        "configured_api_providers": configured_api_providers,
    }


def _extract_domain(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except Exception:
        return ""


def _normalize_search_item(
    *,
    rank: int,
    title: str,
    url: str,
    snippet: str,
    published_date: str | None = None,
) -> dict[str, Any]:
    clean_url = (url or "").strip()
    return {
        "rank": rank,
        "title": re.sub(r"\s+", " ", (title or "")).strip()[:240] or clean_url,
        "url": clean_url,
        "domain": _extract_domain(clean_url),
        "snippet": re.sub(r"\s+", " ", (snippet or "")).strip()[:500],
        "published_date": (published_date or "").strip() or None,
    }


def _apply_domain_query(query: str, include_domains: list[str] | None) -> str:
    domains = [str(d).strip().lower().removeprefix("https://").removeprefix("http://").strip("/") for d in (include_domains or []) if str(d).strip()]
    if not domains:
        return query
    site_clause = " OR ".join(f"site:{d}" for d in domains[:5])
    return f"({site_clause}) {query}" if len(domains) > 1 else f"{site_clause} {query}"


class _DuckDuckGoHtmlParser(HTMLParser):
    """解析 DuckDuckGo HTML 精简搜索结果页（零第三方依赖）。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.results: list[dict[str, str]] = []
        self._in_title_a = False
        self._in_snippet = False
        self._cur_title: list[str] = []
        self._cur_url: str = ""
        self._cur_snippet: list[str] = []

    @staticmethod
    def _unwrap_ddg_href(href: str) -> str:
        raw = (href or "").strip()
        if not raw:
            return ""
        if raw.startswith("//"):
            raw = "https:" + raw
        parsed = urlparse(raw)
        if "duckduckgo.com" in (parsed.hostname or "") and parsed.path.startswith("/l/"):
            qs = parse_qs(parsed.query)
            if qs.get("uddg"):
                return unquote(qs["uddg"][0])
        return raw

    def _flush_current(self) -> None:
        if self._cur_url and (self._cur_title or self._cur_snippet):
            self.results.append(
                {
                    "title": "".join(self._cur_title).strip(),
                    "url": self._cur_url,
                    "snippet": "".join(self._cur_snippet).strip(),
                }
            )
        self._cur_title = []
        self._cur_url = ""
        self._cur_snippet = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        cls = attr_map.get("class", "")
        classes = set(cls.split())
        if tag.lower() == "a" and "result__a" in classes:
            self._flush_current()
            self._in_title_a = True
            self._cur_url = self._unwrap_ddg_href(attr_map.get("href", ""))
        elif "result__snippet" in classes:
            self._in_snippet = True

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "a" and self._in_title_a:
            self._in_title_a = False
        elif t in {"a", "div", "span"} and self._in_snippet:
            self._in_snippet = False

    def handle_data(self, data: str) -> None:
        if self._in_title_a:
            self._cur_title.append(data)
        elif self._in_snippet:
            self._cur_snippet.append(data)

    def finalize(self) -> list[dict[str, str]]:
        self._flush_current()
        return self.results


async def _search_tavily(
    client: httpx.AsyncClient,
    *,
    api_key: str,
    query: str,
    max_results: int,
    topic: str,
    time_range: str | None,
    include_domains: list[str] | None,
) -> list[dict[str, Any]]:
    body: dict[str, Any] = {
        "api_key": api_key,
        "query": query,
        "max_results": max_results,
        "search_depth": "basic",
        "topic": "news" if topic == "news" else "general",
    }
    if time_range in _VALID_TIME_RANGES:
        body["time_range"] = time_range
    if include_domains:
        body["include_domains"] = include_domains[:10]
    resp = await client.post("https://api.tavily.com/search", json=body)
    resp.raise_for_status()
    data = resp.json()
    items = []
    for idx, row in enumerate((data.get("results") or [])[:max_results], start=1):
        if not isinstance(row, dict) or not row.get("url"):
            continue
        items.append(
            _normalize_search_item(
                rank=idx,
                title=str(row.get("title") or ""),
                url=str(row.get("url") or ""),
                snippet=str(row.get("content") or row.get("snippet") or ""),
                published_date=row.get("published_date"),
            )
        )
    return items


async def _search_brave(
    client: httpx.AsyncClient,
    *,
    api_key: str,
    query: str,
    max_results: int,
    time_range: str | None,
    include_domains: list[str] | None,
) -> list[dict[str, Any]]:
    freshness_map = {"day": "pd", "week": "pw", "month": "pm", "year": "py"}
    params: dict[str, Any] = {
        "q": _apply_domain_query(query, include_domains),
        "count": max_results,
    }
    if time_range in freshness_map:
        params["freshness"] = freshness_map[time_range]
    resp = await client.get(
        "https://api.search.brave.com/res/v1/web/search",
        params=params,
        headers={"Accept": "application/json", "X-Subscription-Token": api_key},
    )
    resp.raise_for_status()
    data = resp.json()
    web_rows = ((data.get("web") or {}).get("results") or [])[:max_results]
    items = []
    for idx, row in enumerate(web_rows, start=1):
        if not isinstance(row, dict) or not row.get("url"):
            continue
        items.append(
            _normalize_search_item(
                rank=idx,
                title=str(row.get("title") or ""),
                url=str(row.get("url") or ""),
                snippet=str(row.get("description") or ""),
                published_date=row.get("age") or row.get("page_age"),
            )
        )
    return items


async def _search_serper(
    client: httpx.AsyncClient,
    *,
    api_key: str,
    query: str,
    max_results: int,
    time_range: str | None,
    include_domains: list[str] | None,
) -> list[dict[str, Any]]:
    tbs_map = {"day": "qdr:d", "week": "qdr:w", "month": "qdr:m", "year": "qdr:y"}
    body: dict[str, Any] = {
        "q": _apply_domain_query(query, include_domains),
        "num": max_results,
    }
    if time_range in tbs_map:
        body["tbs"] = tbs_map[time_range]
    resp = await client.post(
        "https://google.serper.dev/search",
        json=body,
        headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
    )
    resp.raise_for_status()
    data = resp.json()
    organic = (data.get("organic") or [])[:max_results]
    items = []
    for idx, row in enumerate(organic, start=1):
        if not isinstance(row, dict) or not row.get("link"):
            continue
        items.append(
            _normalize_search_item(
                rank=idx,
                title=str(row.get("title") or ""),
                url=str(row.get("link") or ""),
                snippet=str(row.get("snippet") or ""),
                published_date=row.get("date"),
            )
        )
    return items


async def _search_searxng(
    client: httpx.AsyncClient,
    *,
    base_url: str,
    query: str,
    max_results: int,
    time_range: str | None,
    include_domains: list[str] | None,
) -> list[dict[str, Any]]:
    endpoint = f"{base_url.rstrip('/')}/search"
    params: dict[str, Any] = {
        "q": _apply_domain_query(query, include_domains),
        "format": "json",
    }
    if time_range in _VALID_TIME_RANGES:
        params["time_range"] = time_range
    resp = await client.get(endpoint, params=params, headers={"Accept": "application/json"})
    resp.raise_for_status()
    data = resp.json()
    rows = (data.get("results") or [])[:max_results]
    items = []
    for idx, row in enumerate(rows, start=1):
        if not isinstance(row, dict) or not row.get("url"):
            continue
        items.append(
            _normalize_search_item(
                rank=idx,
                title=str(row.get("title") or ""),
                url=str(row.get("url") or ""),
                snippet=str(row.get("content") or ""),
                published_date=row.get("publishedDate"),
            )
        )
    return items


async def _search_duckduckgo(
    client: httpx.AsyncClient,
    *,
    query: str,
    max_results: int,
    time_range: str | None,
    include_domains: list[str] | None,
) -> list[dict[str, Any]]:
    df_map = {"day": "d", "week": "w", "month": "m", "year": "y"}
    form: dict[str, str] = {"q": _apply_domain_query(query, include_domains)}
    if time_range in df_map:
        form["df"] = df_map[time_range]
    resp = await client.post(
        "https://html.duckduckgo.com/html/",
        data=form,
        headers={"User-Agent": _USER_AGENT, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
    )
    resp.raise_for_status()
    parser = _DuckDuckGoHtmlParser()
    parser.feed(resp.text or "")
    parser.close()
    raw_items = parser.finalize()[:max_results]
    return [
        _normalize_search_item(
            rank=idx,
            title=r["title"],
            url=r["url"],
            snippet=r["snippet"],
        )
        for idx, r in enumerate(raw_items, start=1)
        if r.get("url", "").startswith(("http://", "https://"))
    ]


async def _search_bing_rss(
    client: httpx.AsyncClient,
    *,
    query: str,
    max_results: int,
    include_domains: list[str] | None,
) -> list[dict[str, Any]]:
    params = {"q": _apply_domain_query(query, include_domains), "format": "rss"}
    resp = await client.get(
        "https://cn.bing.com/search",
        params=params,
        headers={"User-Agent": _USER_AGENT, "Accept": "application/rss+xml,application/xml,text/xml"},
    )
    resp.raise_for_status()
    root = ET.fromstring(resp.text or "")
    items: list[dict[str, Any]] = []
    for idx, node in enumerate(root.findall(".//item")[:max_results], start=1):
        title = (node.findtext("title") or "").strip()
        link = (node.findtext("link") or "").strip()
        desc = (node.findtext("description") or "").strip()
        pub_date = (node.findtext("pubDate") or "").strip() or None
        if not link.startswith(("http://", "https://")):
            continue
        items.append(
            _normalize_search_item(
                rank=idx,
                title=title,
                url=link,
                snippet=desc,
                published_date=pub_date,
            )
        )
    return items


async def execute_web_search(
    query: str,
    *,
    max_results: int = 5,
    topic: str = "general",
    time_range: str | None = None,
    include_domains: list[str] | None = None,
    http_transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """执行内置多引擎联网搜索并支持失败自动降级兜底。"""
    conf = get_config()
    if not conf.WEB_SEARCH_ENABLED:
        return {"ok": False, "error": "服务端已禁用内置联网搜索（WEB_SEARCH_ENABLED=False）"}

    clean_query = (query or "").strip()
    if not clean_query:
        return {"ok": False, "error": "搜索关键词 query 不能为空"}

    limit = max(1, min(int(max_results or 5), int(conf.WEB_SEARCH_MAX_RESULTS or 8), 15))
    norm_time = (time_range or "").strip().lower() or None
    if norm_time and norm_time not in _VALID_TIME_RANGES:
        norm_time = None
    norm_domains = [str(d).strip() for d in (include_domains or []) if str(d).strip()] or None
    order = resolve_web_search_provider_order(conf)

    timeout = float(max(int(conf.WEB_SEARCH_TIMEOUT_SECONDS or 15), 3))
    client_kwargs: dict[str, Any] = {"timeout": timeout, "follow_redirects": True}
    if http_transport is not None:
        client_kwargs["transport"] = http_transport

    errors: list[str] = []
    tried: list[str] = []
    async with httpx.AsyncClient(**client_kwargs) as client:
        for provider in order:
            tried.append(provider)
            try:
                results: list[dict[str, Any]] = []
                if provider == "tavily":
                    key = (conf.WEB_SEARCH_TAVILY_API_KEY or "").strip()
                    if not key:
                        errors.append("tavily: 未配置 WEB_SEARCH_TAVILY_API_KEY")
                        continue
                    results = await _search_tavily(
                        client,
                        api_key=key,
                        query=clean_query,
                        max_results=limit,
                        topic=topic,
                        time_range=norm_time,
                        include_domains=norm_domains,
                    )
                elif provider == "brave":
                    key = (conf.WEB_SEARCH_BRAVE_API_KEY or "").strip()
                    if not key:
                        errors.append("brave: 未配置 WEB_SEARCH_BRAVE_API_KEY")
                        continue
                    results = await _search_brave(
                        client,
                        api_key=key,
                        query=clean_query,
                        max_results=limit,
                        time_range=norm_time,
                        include_domains=norm_domains,
                    )
                elif provider == "serper":
                    key = (conf.WEB_SEARCH_SERPER_API_KEY or "").strip()
                    if not key:
                        errors.append("serper: 未配置 WEB_SEARCH_SERPER_API_KEY")
                        continue
                    results = await _search_serper(
                        client,
                        api_key=key,
                        query=clean_query,
                        max_results=limit,
                        time_range=norm_time,
                        include_domains=norm_domains,
                    )
                elif provider == "searxng":
                    base = (conf.WEB_SEARCH_SEARXNG_URL or "").strip()
                    if not base:
                        errors.append("searxng: 未配置 WEB_SEARCH_SEARXNG_URL")
                        continue
                    results = await _search_searxng(
                        client,
                        base_url=base,
                        query=clean_query,
                        max_results=limit,
                        time_range=norm_time,
                        include_domains=norm_domains,
                    )
                elif provider == "duckduckgo":
                    results = await _search_duckduckgo(
                        client,
                        query=clean_query,
                        max_results=limit,
                        time_range=norm_time,
                        include_domains=norm_domains,
                    )
                elif provider == "bing":
                    results = await _search_bing_rss(
                        client,
                        query=clean_query,
                        max_results=limit,
                        include_domains=norm_domains,
                    )

                if results:
                    payload: dict[str, Any] = {
                        "ok": True,
                        "provider": provider,
                        "query": clean_query,
                        "result_count": len(results),
                        "results": results,
                    }
                    if errors:
                        payload["fallback_notes"] = errors
                    return payload
                errors.append(f"{provider}: 未返回匹配结果")
            except Exception as exc:
                logger.warning(f"内置联网搜索失败并尝试降级: provider={provider}, err={type(exc).__name__}: {exc}")
                errors.append(f"{provider}: {type(exc).__name__}: {str(exc)[:140]}")

    return {
        "ok": False,
        "query": clean_query,
        "tried_providers": tried,
        "error": "所有联网搜索引擎均未能返回有效结果：" + "；".join(errors[:4]),
    }


class _WebpageHtmlToMarkdownParser(HTMLParser):
    """网页正文清洗与 Markdown 提取器：剥离导航/页脚/脚本，优先提取 <main>/<article>，保留标题、链接、代码块与表格。"""

    _SKIP_TAGS = {"script", "style", "noscript", "svg", "nav", "footer", "aside", "iframe", "form", "button", "template"}

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self._base_url = base_url
        self._skip_depth = 0
        self._in_title = False
        self._title_buf: list[str] = []
        self.og_title: str = ""
        self.meta_description: str = ""

        self._main_depth = 0
        self._all_blocks: list[str] = []
        self._main_blocks: list[str] = []

        self._buf: list[str] = []
        self._heading_level = 0
        self._in_li = False
        self._in_blockquote = False
        self._in_pre = False
        self._pre_buf: list[str] = []
        self._in_code = False
        self._link_href: str | None = None
        self._link_buf: list[str] = []

        self._in_table = False
        self._table_rows: list[list[str]] = []
        self._cur_row: list[str] = []
        self._in_cell = False
        self._cell_buf: list[str] = []

    def _append_block(self, block: str) -> None:
        if not block:
            return
        self._all_blocks.append(block)
        if self._main_depth > 0:
            self._main_blocks.append(block)

    def _flush_buf(self) -> None:
        raw = "".join(self._buf)
        self._buf.clear()
        text = re.sub(r"[ \t\r\f\v]+", " ", raw)
        text = re.sub(r" *\n *", "\n", text).strip()
        if not text:
            return
        if self._heading_level > 0:
            self._append_block(f"{'#' * self._heading_level} {text}")
        elif self._in_li:
            self._append_block(f"- {text}")
        elif self._in_blockquote:
            quoted = "\n".join(f"> {line}" for line in text.splitlines() if line.strip())
            self._append_block(quoted)
        else:
            self._append_block(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if t == "meta":
            name = attr_map.get("name", "").lower()
            prop = attr_map.get("property", "").lower()
            content = attr_map.get("content", "").strip()
            if prop == "og:title" and content and not self.og_title:
                self.og_title = content
            elif name == "description" and content and not self.meta_description:
                self.meta_description = content
            return

        if t == "title":
            self._in_title = True
            return

        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return

        if t in {"main", "article"}:
            self._flush_buf()
            self._main_depth += 1
            return

        if t in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self._flush_buf()
            self._heading_level = int(t[1])
        elif t in {"p", "div", "section", "header"}:
            self._flush_buf()
        elif t == "blockquote":
            self._flush_buf()
            self._in_blockquote = True
        elif t == "li":
            self._flush_buf()
            self._in_li = True
        elif t == "pre":
            self._flush_buf()
            self._in_pre = True
            self._pre_buf = []
        elif t == "code" and not self._in_pre:
            self._in_code = True
            self._buf.append("`")
        elif t == "a" and not self._in_pre:
            href = attr_map.get("href", "").strip()
            if href and not href.lower().startswith(("javascript:", "mailto:", "data:", "#")):
                self._link_href = urljoin(self._base_url, href)
                self._link_buf = []
        elif t == "br":
            if self._in_cell:
                self._cell_buf.append(" ")
            elif self._in_pre:
                self._pre_buf.append("\n")
            else:
                self._buf.append("\n")
        elif t == "table":
            self._flush_buf()
            self._in_table = True
            self._table_rows = []
        elif t == "tr" and self._in_table:
            self._cur_row = []
        elif t in {"td", "th"} and self._in_table:
            self._in_cell = True
            self._cell_buf = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self._in_title = False
            return
        if t in self._SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return

        if t in {"main", "article"}:
            self._flush_buf()
            self._main_depth = max(0, self._main_depth - 1)
            return

        if t in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            self._flush_buf()
            self._heading_level = 0
        elif t in {"p", "div", "section", "header"}:
            self._flush_buf()
        elif t == "blockquote":
            self._flush_buf()
            self._in_blockquote = False
        elif t == "li":
            self._flush_buf()
            self._in_li = False
        elif t == "pre" and self._in_pre:
            code_body = "".join(self._pre_buf).strip("\r\n")
            self._pre_buf = []
            self._in_pre = False
            if code_body:
                self._append_block(f"```\n{code_body}\n```")
        elif t == "code" and self._in_code and not self._in_pre:
            self._buf.append("`")
            self._in_code = False
        elif t == "a" and self._link_href is not None:
            label = re.sub(r"\s+", " ", "".join(self._link_buf)).strip()
            href = self._link_href
            self._link_href = None
            self._link_buf = []
            if label:
                rendered = f"[{label}]({href})"
                if self._in_cell:
                    self._cell_buf.append(rendered)
                else:
                    self._buf.append(rendered)
        elif t in {"td", "th"} and self._in_cell:
            self._cur_row.append(re.sub(r"\s+", " ", "".join(self._cell_buf)).strip())
            self._cell_buf.clear()
            self._in_cell = False
        elif t == "tr" and self._in_table:
            if any(self._cur_row):
                self._table_rows.append(self._cur_row)
            self._cur_row = []
        elif t == "table" and self._in_table:
            md_tbl = _table_to_markdown(self._table_rows)
            if md_tbl:
                self._append_block(md_tbl)
            self._table_rows = []
            self._in_table = False

    def handle_data(self, data: str) -> None:
        if not data:
            return
        if self._in_title:
            self._title_buf.append(data)
            return
        if self._skip_depth > 0:
            return
        if self._in_pre:
            self._pre_buf.append(data)
            return
        if self._link_href is not None:
            self._link_buf.append(data)
            return
        if self._in_cell:
            self._cell_buf.append(data)
            return
        self._buf.append(data)

    def extract(self) -> tuple[str, str]:
        self._flush_buf()
        raw_title = re.sub(r"\s+", " ", "".join(self._title_buf)).strip()
        title = self.og_title or raw_title
        main_md = "\n\n".join(self._main_blocks).strip()
        full_md = "\n\n".join(self._all_blocks).strip()
        body = main_md if len(main_md) >= 200 else full_md
        if not body and self.meta_description:
            body = self.meta_description
        return title, body


async def execute_fetch_webpage(
    url: str,
    *,
    max_chars: int = 12_000,
    start_char: int = 0,
    http_transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """安全抓取公开网页并提取干净 Markdown 正文（支持逐跳重定向 SSRF 防护与分页阅读）。"""
    conf = get_config()
    if not conf.WEB_FETCH_ENABLED:
        return {"ok": False, "error": "服务端已禁用网页抓取工具（WEB_FETCH_ENABLED=False）"}

    target_url = (url or "").strip()
    ok, err = await validate_public_http_url(target_url)
    if not ok:
        return {"ok": False, "url": target_url, "error": err or "目标 URL 校验未通过"}

    timeout = float(max(int(conf.WEB_FETCH_TIMEOUT_SECONDS or 15), 3))
    max_bytes = max(int(conf.WEB_FETCH_MAX_BYTES or 2_000_000), 65_536)
    hard_max_chars = max(int(conf.WEB_FETCH_MAX_CHARS or 16_000), 2000)
    req_max_chars = max(500, min(int(max_chars or 12_000), hard_max_chars))
    req_start = max(0, int(start_char or 0))

    client_kwargs: dict[str, Any] = {"timeout": timeout, "follow_redirects": False}
    if http_transport is not None:
        client_kwargs["transport"] = http_transport

    current_url = target_url
    max_redirects = 5
    headers = {
        "User-Agent": _USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,text/markdown,text/plain,application/json;q=0.9,*/*;q=0.5",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }

    try:
        async with httpx.AsyncClient(**client_kwargs) as client:
            for _hop in range(max_redirects + 1):
                async with client.stream("GET", current_url, headers=headers) as resp:
                    if resp.status_code in {301, 302, 303, 307, 308}:
                        location = (resp.headers.get("location") or "").strip()
                        if not location:
                            return {"ok": False, "url": target_url, "error": f"重定向响应缺少 Location（HTTP {resp.status_code}）"}
                        next_url = urljoin(current_url, location)
                        hop_ok, hop_err = await validate_public_http_url(next_url)
                        if not hop_ok:
                            return {
                                "ok": False,
                                "url": target_url,
                                "blocked_redirect_url": next_url,
                                "error": f"重定向目标被安全策略拦截：{hop_err}",
                            }
                        current_url = next_url
                        continue

                    if resp.status_code >= 400:
                        return {
                            "ok": False,
                            "url": target_url,
                            "final_url": current_url,
                            "status_code": resp.status_code,
                            "error": f"抓取网页失败（HTTP {resp.status_code}）",
                        }

                    content_type = (resp.headers.get("content-type") or "text/html").split(";", 1)[0].strip().lower()
                    is_binary = (
                        content_type.startswith(("image/", "audio/", "video/", "font/"))
                        or content_type in {"application/pdf", "application/octet-stream", "application/zip", "application/gzip"}
                    )
                    if is_binary:
                        return {
                            "ok": False,
                            "url": target_url,
                            "final_url": current_url,
                            "content_type": content_type,
                            "error": f"目标链接为二进制资源（{content_type}），不支持网页正文抓取；如需解析 PDF/文档请下载后通过对话附件上传。",
                        }

                    chunks: list[bytes] = []
                    total_bytes = 0
                    truncated_download = False
                    async for chunk in resp.aiter_bytes():
                        if total_bytes + len(chunk) > max_bytes:
                            remain = max_bytes - total_bytes
                            if remain > 0:
                                chunks.append(chunk[:remain])
                            truncated_download = True
                            break
                        chunks.append(chunk)
                        total_bytes += len(chunk)

                    raw_bytes = b"".join(chunks)
                    status_code = resp.status_code
                    break
            else:
                return {"ok": False, "url": target_url, "error": f"重定向次数超过上限（>{max_redirects} 次）"}
    except Exception as exc:
        return {
            "ok": False,
            "url": target_url,
            "final_url": current_url,
            "error": f"网页请求失败（{type(exc).__name__}）：{str(exc)[:200]}",
        }

    title = ""
    if content_type in {"text/html", "application/xhtml+xml"} or (not content_type and b"<html" in raw_bytes[:512].lower()):
        html_text = decode_text_bytes(raw_bytes)
        parser = _WebpageHtmlToMarkdownParser(current_url)
        try:
            parser.feed(html_text)
            parser.close()
            title, full_md = parser.extract()
        except Exception:
            full_md = re.sub(r"<[^>]+>", " ", html_text).strip()
    elif content_type == "application/json":
        decoded = decode_text_bytes(raw_bytes)
        try:
            pretty = json.dumps(json.loads(decoded), ensure_ascii=False, indent=2)
            full_md = f"```json\n{pretty}\n```"
        except Exception:
            full_md = decoded
    else:
        full_md = decode_text_bytes(raw_bytes).strip()

    total_chars = len(full_md)
    if req_start >= total_chars:
        sliced = ""
        end_char = total_chars
    else:
        end_char = min(total_chars, req_start + req_max_chars)
        sliced = full_md[req_start:end_char]
    has_more = end_char < total_chars

    return {
        "ok": True,
        "url": target_url,
        "final_url": current_url,
        "status_code": status_code,
        "content_type": content_type,
        "title": title or current_url,
        "total_chars": total_chars,
        "start_char": req_start,
        "end_char": end_char,
        "has_more": has_more,
        "next_start_char": end_char if has_more else None,
        "truncated_download": truncated_download,
        "content_markdown": sliced,
    }
