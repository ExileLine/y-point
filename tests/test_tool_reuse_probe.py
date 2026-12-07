# -*- coding: utf-8 -*-
# @Time    : 2026-12-02 10:32:33
# @Author  : yangyuexiong
# @File    : test_tool_reuse_probe.py

"""验证历史脚本复用样本的统计口径。"""

from scripts.report_tool_reuse import Sample, read_samples, report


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
