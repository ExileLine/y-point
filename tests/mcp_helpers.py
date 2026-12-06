# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 16:26:35
# @Author  : yangyuexiong
# @File    : mcp_helpers.py

"""通过正式接口创建测试所需的 MCP 连接。"""

from app.core.enums import McpTransport


def http_snapshot(url: str) -> dict:
    """为传输测试构造保存后使用的 HTTP 连接快照。"""
    return {
        "transport": McpTransport.STREAMABLE_HTTP,
        "url": url,
    }


async def save_http_connection(client, url, *, name="测试连接", headers=None, **settings):
    """保存 HTTP 连接并返回连接详情，调用方负责提供可用测试端点。"""
    response = await client.post(
        "/api/v1/mcp-connections",
        headers=headers,
        json={
            "name": name,
            **http_snapshot(url),
            **settings,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]
