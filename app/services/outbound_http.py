# -*- coding: utf-8 -*-
# @Time    : 2026-12-05 17:25:30
# @Author  : yangyuexiong
# @File    : outbound_http.py

"""校验 HTTP 出站端点并返回经过检查的固定连接地址。"""

import asyncio
from collections.abc import Mapping
from ipaddress import IPv4Address, IPv6Address, ip_address
import socket
from urllib.parse import urlsplit


class OutboundEndpointDenied(ValueError):
    """部署出站策略拒绝网络目标。"""


async def resolve_http_addresses(url: str, *, label: str) -> tuple[IPv4Address | IPv6Address, ...]:
    """校验端点格式、解析实际端口并排除禁止访问的网络目标。"""
    try:
        parts = urlsplit(url)
        port = parts.port
        valid = (
            parts.scheme in ("http", "https")
            and parts.hostname
            and parts.username is None
            and parts.password is None
            and not parts.fragment
            and (port is None or 1 <= port <= 65535)
            and not any(char.isspace() or ord(char) < 32 for char in url)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(f"{label} 地址必须是无内嵌凭据的 HTTP 或 HTTPS 地址，端口范围为 1–65535")
    try:
        addresses = await asyncio.to_thread(
            socket.getaddrinfo,
            parts.hostname,
            port or (80 if parts.scheme == "http" else 443),
            type=socket.SOCK_STREAM,
        )
    except OSError as exc:
        raise ValueError(f"{label} 域名无法解析") from exc
    if not addresses:
        raise ValueError(f"{label} 域名无法解析")
    resolved = [ip_address(entry[4][0].split("%", 1)[0]) for entry in addresses]
    resolved = tuple(dict.fromkeys(getattr(address, "ipv4_mapped", None) or address for address in resolved))
    for address in resolved:
        if address.is_link_local or address.is_unspecified or address.is_multicast or (address.is_reserved and not address.is_loopback):
            raise OutboundEndpointDenied(f"{label} 地址解析到禁止访问的网络目标")
    return resolved


async def resolve_http_endpoint(url: str, private_endpoints: Mapping[str, list[str]], *, label: str) -> str:
    """固定到合法地址，内网端点须匹配管理员登记的 URL 和 IP。"""
    resolved = await resolve_http_addresses(url, label=label)
    approved = {ip_address(value) for value in private_endpoints.get(url, [])}
    for address in resolved:
        if approved and address not in approved:
            raise OutboundEndpointDenied(f"{label} 端点解析地址与管理员登记不一致")
        if not address.is_global and address not in approved:
            raise OutboundEndpointDenied(f"{label} 内网端点须由管理员批准")
    return str(resolved[0])
