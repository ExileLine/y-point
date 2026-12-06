# -*- coding: utf-8 -*-
# @Time    : 2026-12-02 10:30:57
# @Author  : yangyuexiong
# @File    : tool_reuse_probe.py

"""采集已授权私有只读脚本的实际执行样本，用于估算结果复用收益。"""

import hmac
import json
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from time import perf_counter_ns, time_ns

from loguru import logger

from app.core.config import get_config
from app.core.enums import ToolEffect, ToolKind, Visibility
from app.models.agent_run import AgentRun
from app.models.tool import UserTool, UserToolVersion


def _fingerprint(run: AgentRun, version: UserToolVersion, arguments: dict, key: str) -> str | None:
    """以执行者、Agent、固定执行版本及 JSON 参数生成带密钥的指纹。"""
    values = [
        "tool-reuse-probe-v1",
        run.owner_id,
        run.agent_id,
        version.tool_id,
        version.version,
        version.content_hash,
        version.environment_image,
        version.environment_key,
        arguments,
    ]
    try:
        payload = json.dumps(values, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
        return hmac.digest(key.encode(), payload, "sha256").hex()
    except (ValueError, TypeError, RecursionError):
        return None


@contextmanager
def measure_script_reuse(run: AgentRun, tool: UserTool, version: UserToolVersion, arguments: dict) -> Iterator[None]:
    """在私有只读脚本实际成功执行后写入指纹、开始时间和执行耗时。"""
    config = get_config()
    if (
        tool.kind != ToolKind.SCRIPT
        or tool.skill_id is not None
        or tool.visibility != Visibility.PRIVATE
        or tool.owner_id != run.owner_id
        or version.effect != ToolEffect.READ
    ):
        yield
        return
    key = config.TOOL_REUSE_PROBE_HMAC_KEY.get_secret_value()
    fingerprint = _fingerprint(run, version, arguments, key) if len(key) >= 32 else None
    if fingerprint is None:
        yield
        return

    started_ns = time_ns()
    timer = perf_counter_ns()
    yield
    duration_ns = perf_counter_ns() - timer
    with suppress(Exception):
        logger.info("tool_reuse_probe_v1 fingerprint={} started_ns={} duration_ns={}", fingerprint, started_ns, duration_ns)


@contextmanager
def measure_tool_execution(kind: str, call_kind: str) -> Iterator[None]:
    """记录各类工具执行的耗时与异常，参数和结果留在原执行链路。"""
    started_ns = perf_counter_ns()
    outcome = "returned"
    try:
        yield
    except BaseException as exc:
        outcome = type(exc).__name__
        raise
    finally:
        with suppress(Exception):
            logger.debug("tool_execution kind={} call_kind={} outcome={} duration_ns={}", kind, call_kind, outcome, perf_counter_ns() - started_ns)
