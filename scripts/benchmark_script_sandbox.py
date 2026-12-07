# -*- coding: utf-8 -*-
# @Time    : 2026-12-02 09:25:05
# @Author  : yangyuexiong
# @File    : benchmark_script_sandbox.py

"""使用临时 SQLite 和真实 Docker 生成脚本沙箱容量基线。"""

import argparse
import asyncio
import json
import subprocess
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter, time

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import get_config
from app.core.enums import ScriptLanguage, ToolLeaseKind
from app.models.base import Base
from app.models.tools.tool_execution import ToolExecutionGate, ToolExecutionLease
from app.services.tools import script_sandbox
from app.services.tools.script_sandbox import ScriptEnvironment, run_script
from app.services.tools.tool_execution import ToolCapacityError, tool_execution_slot
from app.services.tools.tool_resources import resource_scope

SOURCE = """import json, resource, sys, time
arguments = json.load(sys.stdin)
checksum = sum(i * i for i in range(100000))
time.sleep(arguments["hold_ms"] / 1000)
usage = resource.getrusage(resource.RUSAGE_SELF)
print(json.dumps({"checksum": checksum, "cpu_ms": (usage.ru_utime + usage.ru_stime) * 1000, "peak_rss_kib": usage.ru_maxrss}))
"""
EXPECTED_CHECKSUM = 333328333350000
TIMEOUT_SECONDS = 30


def docker(*arguments: str) -> str:
    """读取限定时间内的 Docker 信息，把错误交给维护者处理。"""
    return subprocess.run(["docker", *arguments], check=True, capture_output=True, text=True, timeout=15).stdout.strip()


def container_phases(since: int, scope: str) -> tuple[list[float], list[float]]:
    """用同一 Docker 引擎时钟计算容器建成到启动、启动到退出的毫秒数。"""
    lines = docker(
        "events",
        "--since",
        str(since),
        "--until",
        datetime.fromtimestamp(time() + 1, timezone.utc).isoformat(),
        "--filter",
        "type=container",
        "--filter",
        "event=create",
        "--filter",
        "event=start",
        "--filter",
        "event=die",
        "--filter",
        "label=y-point.operation=script",
        "--filter",
        f"label=y-point.scope={scope}",
        "--format",
        "{{.Actor.ID}} {{.Action}} {{.TimeNano}}",
    )
    phases = defaultdict(dict)
    for line in lines.splitlines():
        identifier, event, timestamp = line.split()
        phases[identifier][event] = int(timestamp)
    startup_ms = []
    runtime_ms = []
    for times in phases.values():
        created, started, finished = (times.get(event) for event in ("create", "start", "die"))
        if created is not None and started is not None and created <= started:
            startup_ms.append((started - created) / 1_000_000)
        if started is not None and finished is not None and started <= finished:
            runtime_ms.append((finished - started) / 1_000_000)
    return startup_ms, runtime_ms


async def sample(sessions: async_sessionmaker, owner: int, image: str, hold_ms: int) -> tuple[str, dict]:
    """走产品的准入与脚本执行路径，记录本次请求耗时和脚本进程资源使用。"""
    began = perf_counter()
    admitted = None
    try:
        async with tool_execution_slot(sessions, owner, None, ToolLeaseKind.CALL, TIMEOUT_SECONDS):
            admitted = perf_counter()
            payload = {
                "hold_ms": hold_ms,
            }
            output = json.loads(await run_script(ScriptLanguage.PYTHON, SOURCE, payload, TIMEOUT_SECONDS, environment=ScriptEnvironment(image)))
            if output["checksum"] != EXPECTED_CHECKSUM:
                raise ValueError("脚本校验值错误")
    except ToolCapacityError:
        return "capacity_rejected", {
            "rejection_ms": (perf_counter() - began) * 1000,
        }
    except (ValueError, OSError, TimeoutError) as exc:
        return "failed", {
            "error_type": type(exc).__name__,
            "admission_ms": (admitted - began) * 1000 if admitted is not None else None,
        }
    return "completed", {
        "admission_ms": (admitted - began) * 1000,
        "request_ms": (perf_counter() - began) * 1000,
        "script_cpu_ms": output["cpu_ms"],
        "script_peak_rss_kib": output["peak_rss_kib"],
    }


def distribution(samples: list[float]) -> dict:
    """报告样本数、中位数和最大值，空样本使用 null。"""
    return {
        "samples": len(samples),
        "median": round(median(samples), 2) if samples else None,
        "max": round(max(samples), 2) if samples else None,
    }


async def measure(sessions: async_sessionmaker, directory: Path, image: str, options: argparse.Namespace, concurrency: int) -> dict:
    """运行多批同一固定负载，每批独立取样并检查容器与名额是否已释放。"""
    counts = Counter()
    errors = Counter()
    metrics = defaultdict(list)
    elapsed = 0.0
    for wave in range(options.waves):
        get_config().SCRIPT_DEPENDENCY_STORAGE_DIR = str(directory / f"scope-{concurrency}-{wave}")
        scope = resource_scope()
        since = int(time()) - 2
        began = perf_counter()
        rows = await asyncio.gather(*(sample(sessions, slot % options.users + 1, image, options.hold_ms) for slot in range(concurrency)))
        elapsed += perf_counter() - began
        for outcome, values in rows:
            counts[outcome] += 1
            if error_type := values.pop("error_type", None):
                errors[error_type] += 1
            for key, value in values.items():
                if value is not None:
                    metrics[key].append(value)
        leftover = docker("ps", "-aq", "--filter", f"label=y-point.scope={scope}")
        if leftover:
            docker("rm", "-f", *leftover.split())
            raise RuntimeError("检测到脚本容器残留，已回收本批容器")
        async with sessions() as db:
            if await db.scalar(select(func.count()).select_from(ToolExecutionLease)):
                raise RuntimeError("检测到本批工具租约残留")
        startup, runtime = container_phases(since, scope)
        metrics["container_startup_ms"].extend(startup)
        metrics["container_runtime_ms"].extend(runtime)
    requested = concurrency * options.waves
    completed = counts["completed"]
    return {
        "concurrency": concurrency,
        "requested": requested,
        "completed": completed,
        "capacity_rejected": counts["capacity_rejected"],
        "capacity_rejection_rate": round(counts["capacity_rejected"] / requested, 4),
        "failed": counts["failed"],
        "failure_types": dict(errors),
        "completed_per_second": round(completed / elapsed, 2),
        "container_phase_coverage_complete": len(metrics["container_startup_ms"]) == len(metrics["container_runtime_ms"]) == completed,
        "metrics": {
            key: distribution(metrics[key])
            for key in (
                "admission_ms",
                "rejection_ms",
                "request_ms",
                "container_startup_ms",
                "container_runtime_ms",
                "script_cpu_ms",
                "script_peak_rss_kib",
            )
        },
    }


async def benchmark(root: Path, image: str, options: argparse.Namespace) -> list[dict]:
    """建立本次唯一的临时数据库和工作目录，测试结束恢复模块配置。"""
    config = get_config()
    original_dependency_root = config.SCRIPT_DEPENDENCY_STORAGE_DIR
    original_sandbox_root = script_sandbox.SANDBOX_ROOT
    script_sandbox.SANDBOX_ROOT = root / "sandboxes"
    script_sandbox.SANDBOX_ROOT.mkdir(mode=0o700)
    engine = create_async_engine(f"sqlite+aiosqlite:///{root / 'capacity.db'}")
    try:
        async with engine.begin() as connection:
            tables = [ToolExecutionGate.__table__, ToolExecutionLease.__table__]
            await connection.run_sync(Base.metadata.create_all, tables=tables)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        results = [await measure(sessions, root, image, options, concurrency) for concurrency in dict.fromkeys((1, options.concurrency))]
        if any(script_sandbox.SANDBOX_ROOT.iterdir()):
            raise RuntimeError("检测到本次脚本工作目录残留")
        return results
    finally:
        script_sandbox.SANDBOX_ROOT = original_sandbox_root
        config.SCRIPT_DEPENDENCY_STORAGE_DIR = original_dependency_root
        await engine.dispose()


def main() -> int:
    """输出可比较的 JSON 基线，脚本失败或 Docker 阶段证据不齐时退出非零。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--concurrency", type=int, default=12, help="每批同时提交量，范围 1～32")
    parser.add_argument("--waves", type=int, default=3, help="每组批次数，范围 1～20")
    parser.add_argument("--users", type=int, default=4, help="每批轮流分配的模拟用户数，范围 1～32")
    parser.add_argument("--hold-ms", type=int, default=1000, help="脚本占用名额的固定等待时间，范围 0～5000")
    options = parser.parse_args()
    if not (1 <= options.concurrency <= 32 and 1 <= options.waves <= 20 and 1 <= options.users <= 32 and 0 <= options.hold_ms <= 5000):
        parser.error("参数超出支持范围，请查看 --help")
    config = get_config()
    image = docker("image", "inspect", config.SCRIPT_SANDBOX_IMAGE, "--format", "{{.Id}}")
    engine_info = json.loads(docker("info", "--format", "{{json .}}"))
    started_at = datetime.now(timezone.utc).isoformat()
    with TemporaryDirectory(prefix="yp-sandbox-benchmark-", dir=Path.cwd()) as directory:
        results = asyncio.run(benchmark(Path(directory), image, options))
    report = {
        "started_at": started_at,
        "docker": {key: engine_info[key] for key in ("ServerVersion", "OSType", "Architecture", "NCPU", "MemTotal")},
        "image_id": image,
        "users": options.users,
        "waves": options.waves,
        "hold_ms": options.hold_ms,
        "global_call_limit": config.TOOL_CALL_GLOBAL_LIMIT,
        "user_call_limit": config.TOOL_CALL_USER_LIMIT,
        "sandbox_cpus": config.SCRIPT_SANDBOX_CPUS,
        "sandbox_memory_mib": config.SCRIPT_SANDBOX_MEMORY_MIB,
        "results": results,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(any(result["failed"] or not result["container_phase_coverage_complete"] for result in results))


if __name__ == "__main__":
    raise SystemExit(main())
