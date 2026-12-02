# -*- coding: utf-8 -*-
# @Time    : 2026-12-02 10:30:57
# @Author  : yangyuexiong
# @File    : report_tool_reuse.py

"""根据 Worker 日志估算固定有效期内的脚本结果复用率。"""

import argparse
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from math import ceil
from pathlib import Path


SAMPLE_PATTERN = re.compile(r"(?:^| - )tool_reuse_probe_v1 fingerprint=([a-f0-9]{64}) started_ns=([0-9]{1,20}) duration_ns=([0-9]{1,20})$")


@dataclass(frozen=True)
class Sample:
    """一次成功的沙箱执行，时间单位为纳秒。"""

    fingerprint: str
    started_ns: int
    duration_ns: int


def read_samples(lines: Iterable[str]) -> set[Sample]:
    """读取有效样本并按完整记录去重，便于合并轮转日志。"""
    samples = set()
    for line in lines:
        match = SAMPLE_PATTERN.search(line.rstrip())
        if match is not None:
            fingerprint, started, duration = match.groups()
            if int(duration) > 0:
                samples.add(Sample(fingerprint, int(started), int(duration)))
    return samples


def report(samples: set[Sample], ttl_seconds: int) -> dict:
    """按开始及完成事件模拟固定有效期，统计可省下的已观测脚本耗时。"""
    timeline = []
    for sample in samples:
        timeline.append((sample.started_ns, False, sample))
        timeline.append((sample.started_ns + sample.duration_ns, True, sample))
    expires_at: dict[str, int] = {}
    hits = set()
    ttl_ns = ttl_seconds * 10**9
    for timestamp, completed, sample in sorted(timeline, key=lambda event: event[:2]):
        expires = expires_at.get(sample.fingerprint, 0)
        if not completed and timestamp < expires:
            hits.add(sample)
        elif completed and sample not in hits and timestamp >= expires:
            expires_at[sample.fingerprint] = timestamp + ttl_ns

    durations = sorted(sample.duration_ns for sample in samples)
    return {
        "ttl_seconds": ttl_seconds,
        "successful_calls": len(samples),
        "potential_hits": len(hits),
        "estimated_hit_rate": round(len(hits) / len(samples), 4) if samples else None,
        "observed_script_p95_ms": round(durations[ceil(len(durations) * 0.95) - 1] / 10**6, 3) if durations else None,
        "potential_saved_script_ms": round(sum(sample.duration_ns for sample in hits) / 10**6, 3),
    }


def main() -> None:
    """从本地日志生成 JSON 汇总，未采到样本时退出并指出原因。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="+", type=Path, help="同一部署的 Worker 日志文件，可传入多个")
    parser.add_argument("--ttl-seconds", type=int, default=300, help="从成功执行完成起算的候选有效期，默认 300 秒")
    args = parser.parse_args()
    if args.ttl_seconds <= 0:
        parser.error("--ttl-seconds 必须为正整数")
    samples = set()
    for path in args.logs:
        try:
            with path.open(encoding="utf-8", errors="replace") as stream:
                samples.update(read_samples(stream))
        except OSError as exc:
            parser.error(str(exc))
    if not samples:
        parser.error("未找到成功执行的测量样本，请核对 Worker 配置、日志时间范围和 Tool 调用记录")
    print(json.dumps(report(samples, args.ttl_seconds), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
