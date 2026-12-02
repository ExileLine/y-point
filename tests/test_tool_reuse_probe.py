# -*- coding: utf-8 -*-
# @Time    : 2026-12-02 10:32:33
# @Author  : yangyuexiong
# @File    : test_tool_reuse_probe.py

"""验证脚本复用测量的观察范围、指纹和统计口径。"""

import pytest
from loguru import logger
from pydantic import SecretStr

from app.core.config import get_config
from app.core.enums import ToolEffect, ToolKind, Visibility
from app.models.agent_run import AgentRun
from app.models.tool import UserTool, UserToolVersion
from app.services.tool_reuse_probe import measure_script_reuse
from scripts.report_tool_reuse import Sample, read_samples, report


def test_probe_partitions_samples_and_skips_ineligible_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """同一授权与规范化参数可比较，失败、共享和非目标版本不产生样本。"""
    config = get_config()
    monkeypatch.setattr(config, "TOOL_REUSE_PROBE_TARGET", "")
    monkeypatch.setattr(config, "TOOL_REUSE_PROBE_HMAC_KEY", SecretStr("sample-key-for-verification-only"))
    run = AgentRun(owner_id=1, agent_id=2)
    tool = UserTool(id=3, owner_id=1, kind=ToolKind.SCRIPT, visibility=Visibility.PRIVATE)
    version = UserToolVersion(tool_id=3, version=1, effect=ToolEffect.READ, content_hash="1" * 64)
    arguments = {
        "region": "PRIVATE-REGION",
        "snapshot": "PRIVATE-SNAPSHOT",
    }

    logs = []
    sink = logger.add(logs.append, filter=lambda record: record["name"] == "app.services.tool_reuse_probe")
    try:
        with measure_script_reuse(run, tool, version, arguments):
            pass
        monkeypatch.setattr(config, "TOOL_REUSE_PROBE_TARGET", "3:1")
        with measure_script_reuse(run, tool, version, arguments):
            pass
        with measure_script_reuse(run, tool, version, dict(reversed(list(arguments.items())))):
            pass
        run.agent_id = 4
        with measure_script_reuse(run, tool, version, arguments):
            pass
        run.agent_id = 2
        with measure_script_reuse(run, tool, version, dict(arguments, snapshot="NEW-SNAPSHOT")):
            pass
        with pytest.raises(RuntimeError, match="failed"):
            with measure_script_reuse(run, tool, version, arguments):
                raise RuntimeError("failed")
        for key, value, entity in (
            ("visibility", Visibility.PUBLIC, tool),
            ("skill_id", 9, tool),
            ("owner_id", 99, run),
            ("effect", ToolEffect.WRITE, version),
            ("version", 2, version),
            ("TOOL_REUSE_PROBE_HMAC_KEY", SecretStr(""), config),
        ):
            with monkeypatch.context() as overrides:
                overrides.setattr(entity, key, value)
                with measure_script_reuse(run, tool, version, arguments):
                    pass
    finally:
        logger.remove(sink)

    fingerprints = [next(iter(read_samples([line]))).fingerprint for line in logs]
    assert len(fingerprints) == 4
    assert fingerprints[0] == fingerprints[1]
    assert len(set(fingerprints)) == 3
    assert all("PRIVATE-" not in line and "NEW-SNAPSHOT" not in line and "sample-key" not in line for line in logs)


def test_report_uses_available_results_and_fixed_expiration() -> None:
    """并发首批与恰好到期的调用算未命中，命中后的完成事件不延长有效期。"""
    first = "a" * 64
    second = "b" * 64
    seconds = 10**9
    samples = {
        Sample(first, 1 * seconds, 2 * seconds),
        Sample(first, 2 * seconds, 2 * seconds),
        Sample(first, 4 * seconds, 1 * seconds),
        Sample(second, 4 * seconds, 1 * seconds),
        Sample(first, 8 * seconds, 1 * seconds),
        Sample(first, 8 * seconds + 1, 4 * seconds),
        Sample(first, 10 * seconds, 1 * seconds),
        Sample(first, 13 * seconds, 1 * seconds),
    }
    lines = [f"tool_reuse_probe_v1 fingerprint={item.fingerprint} started_ns={item.started_ns} duration_ns={item.duration_ns}" for item in samples]
    assert read_samples([*lines, *lines, "invalid line"]) == samples
    assert report(samples, ttl_seconds=5) == {
        "ttl_seconds": 5,
        "successful_calls": 8,
        "potential_hits": 3,
        "estimated_hit_rate": 0.375,
        "observed_script_p95_ms": 4000,
        "potential_saved_script_ms": 3000,
    }
