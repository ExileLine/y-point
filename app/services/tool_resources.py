# -*- coding: utf-8 -*-
# @Time    : 2026-11-03 09:17:15
# @Author  : yangyuexiong
# @File    : tool_resources.py

"""核对工具临时资源、应用容量预留及历史环境引用，避免强杀后残留。"""

import asyncio
import fcntl
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from contextlib import ExitStack, asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path

from loguru import logger
from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, AsyncSession

from app.core.config import BASE_DIR, BaseConfig, get_config
from app.core.enums import RunCallFailure, RunState, ToolInvocationState
from app.models.agent_config import AgentConfig
from app.models.agent_run import AgentRun
from app.models.base import shanghai_now
from app.models.tool import AgentTool, RunTool, ToolInvocation, UserTool, UserToolVersion

MAX_OUTPUT_BYTES = 64 * 1024

BUILD_RESERVATION_BYTES = 512 * 1024 * 1024
RESOURCE_MARKER = ".yp-resource.json"
ENDED_RUN_STATES = (RunState.COMPLETED, RunState.FAILED, RunState.CANCELLED, RunState.TIMED_OUT)


class ToolStorageCapacityError(ValueError):
    """存储预算或剩余磁盘不满足准备条件。"""


def dependency_root() -> Path:
    """返回所有 API、worker 必须共享的依赖缓存目录。"""
    return (BASE_DIR / Path(get_config().SCRIPT_DEPENDENCY_STORAGE_DIR).expanduser()).resolve()


@dataclass(frozen=True)
class ToolStorageSettings:
    """固定工具沙箱目录、依赖缓存目录和容量预算。"""

    sandbox_root: Path
    dependency_dir: Path
    dependency_root: Path
    max_bytes: int
    min_free_bytes: int

    @classmethod
    def capture(cls, config: BaseConfig | None = None) -> "ToolStorageSettings":
        """在业务入口选择存储位置和容量配置。"""
        source = config if config is not None else get_config()
        sandbox = Path(source.SCRIPT_SANDBOX_STORAGE_DIR).expanduser()
        dependency = BASE_DIR / Path(source.SCRIPT_DEPENDENCY_STORAGE_DIR).expanduser()
        return cls(BASE_DIR / sandbox, dependency, dependency.resolve(), source.TOOL_STORAGE_MAX_BYTES, source.TOOL_STORAGE_MIN_FREE_BYTES)


def resource_scope(storage: ToolStorageSettings | None = None) -> str:
    """同一共享目录使用相同资源标签，隔离测试与其他部署。"""
    root = storage.dependency_root if storage is not None else dependency_root()
    return hashlib.sha256(str(root).encode()).hexdigest()[:24]


def resource_labels(timeout_seconds: int, *, mcp_run_id: str | None = None, storage: ToolStorageSettings | None = None) -> list[str]:
    """容器和网络保存可核对的作用域及最晚清理时间。"""
    return [
        "--label",
        "y-point.managed=tool",
        "--label",
        f"y-point.scope={resource_scope(storage)}",
        "--label",
        f"y-point.deadline={int(time.time()) + timeout_seconds + 30}",
        *(["--label", f"y-point.mcp-run-id={mcp_run_id}"] if mcp_run_id is not None else []),
    ]


def _directory_bytes(path: Path) -> int:
    """计算实际文件字节，不追随链接进入共享目录外部。"""
    total = 0
    for directory, _, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                total += (Path(directory) / name).lstat().st_size
            except FileNotFoundError:
                pass
    return total


def storage_status(storage: ToolStorageSettings | None = None) -> dict:
    """返回应用预算、预留和文件系统余量，避免误称为操作系统硬配额。"""
    storage = storage if storage is not None else ToolStorageSettings.capture()
    root = storage.dependency_root
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    occupied = 0
    for child in root.iterdir():
        try:
            size = _directory_bytes(child) if child.is_dir() and not child.is_symlink() else child.lstat().st_size
        except FileNotFoundError:
            continue
        reserved = 0
        marker = child / RESOURCE_MARKER
        if child.is_dir() and not child.is_symlink() and marker.is_file():
            try:
                reserved = int(json.loads(marker.read_text())["reserved_bytes"])
            except (OSError, ValueError, KeyError, TypeError):
                reserved = BUILD_RESERVATION_BYTES
        occupied += max(size, reserved)
    free = shutil.disk_usage(root).free
    return {
        "accounted_bytes": occupied,
        "budget_bytes": storage.max_bytes,
        "free_bytes": free,
        "min_free_bytes": storage.min_free_bytes,
        "warning": occupied >= storage.max_bytes * 0.8 or free < storage.min_free_bytes,
    }


def mark_resource_directory(
    directory: Path, timeout_seconds: int, *, reserve_bytes: int = 0, mcp_run_id: str | None = None, storage: ToolStorageSettings | None = None,
) -> None:
    """为临时目录和待发布缓存记录清理边界，覆盖重命名后尚未提交数据库时的强杀窗口。"""
    (directory / RESOURCE_MARKER).write_text(
        json.dumps(
            {
                "deadline": int(time.time()) + timeout_seconds + 30,
                "reserved_bytes": reserve_bytes,
                "scope": resource_scope(storage),
                "mcp_run_id": mcp_run_id,
            },
        ),
    )


@contextmanager
def lock_resource_directory(directory: Path, *, shared: bool = False):
    """锁住单个目录，回收任务遇到正在使用的目录时立即跳过。"""
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


@contextmanager
def managed_workspace(
    root: Path, prefix: str, timeout_seconds: int, *, reserve_bytes: int = 0, mcp_run_id: str | None = None, storage: ToolStorageSettings | None = None,
):
    """在共享文件锁下预留最坏构建空间，所有退出路径清除本轮目录。"""
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    storage = storage if storage is not None else ToolStorageSettings.capture()
    lock_path = storage.dependency_root / ".capacity.lock"
    lock_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with ExitStack() as resources:
        with lock_path.open("a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if reserve_bytes:
                status = storage_status(storage)
                if status["accounted_bytes"] + reserve_bytes > status["budget_bytes"] or (
                    status["free_bytes"] - reserve_bytes < status["min_free_bytes"]
                ):
                    logger.warning("工具依赖存储预算或剩余容量不足，拒绝新的准备任务")
                    raise ToolStorageCapacityError("依赖存储容量不足，请联系维护者清理未引用资源或扩容")
            directory = Path(tempfile.mkdtemp(prefix=prefix, dir=root))
            resources.enter_context(lock_resource_directory(directory))
            resources.callback(shutil.rmtree, directory)
            mark_resource_directory(directory, timeout_seconds, reserve_bytes=reserve_bytes, mcp_run_id=mcp_run_id, storage=storage)
        yield str(directory)


async def resource_io(action, *args):
    """在线程执行资源操作，取消后等操作结束再让调用方释放目录和文件锁。"""
    task = asyncio.create_task(asyncio.to_thread(action, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not task.cancelled():
            task.exception()
        raise


@asynccontextmanager
async def async_managed_workspace(
    root: Path, prefix: str, timeout_seconds: int, *, reserve_bytes: int = 0, mcp_run_id: str | None = None, storage: ToolStorageSettings | None = None,
):
    """在线程中分配、锁定和删除临时目录，脚本期间保留原有容量预留。"""
    workspace = managed_workspace(root, prefix, timeout_seconds, reserve_bytes=reserve_bytes, mcp_run_id=mcp_run_id, storage=storage)
    try:
        directory = await resource_io(workspace.__enter__)
        yield directory
    finally:
        await resource_io(workspace.__exit__, None, None, None)


class SandboxExecutionError(ValueError):
    """提供固定公开原因码与安全文案，不携带脚本日志。"""

    def __init__(self, failure_code: RunCallFailure, message: str) -> None:
        """保存可进入调用审计的原因码。"""
        super().__init__(message)
        self.failure_code = failure_code


async def read_bounded_output(stream: asyncio.StreamReader) -> bytes:
    """读取受限输出，超过上限立即中止调用。"""
    result = bytearray()
    while chunk := await stream.read(4096):
        result.extend(chunk)
        if len(result) > MAX_OUTPUT_BYTES:
            raise SandboxExecutionError(RunCallFailure.RESPONSE_LIMIT, "脚本输出超过 64 KiB")
    return bytes(result)


async def remove_container(name: str) -> None:
    """在超时或取消后强制移除本次容器。"""
    try:
        cleanup = await asyncio.create_subprocess_exec("docker", "rm", "-f", name, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    except OSError:
        return
    try:
        await asyncio.wait_for(cleanup.wait(), timeout=3)
    except TimeoutError:
        cleanup.kill()
        await cleanup.wait()


async def _docker_metadata(*arguments: str, missing_ok: bool = False) -> bytes:
    """读取有界 Docker 元数据，故障向调用者报告并留待下轮重试。"""
    process = await asyncio.create_subprocess_exec("docker", *arguments, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        readers = asyncio.gather(read_bounded_output(process.stdout), read_bounded_output(process.stderr), process.wait())
        output, errors, _ = await asyncio.wait_for(readers, timeout=10)
        if process.returncode:
            if missing_ok and any(marker in errors.lower() for marker in (b"no such", b"not found")):
                return b""
            raise OSError("工具 Docker 资源核对失败")
        return output
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


def _prune_directories(referenced: set[str], historical: dict[str, int], scope: str, cutoff: float, active_mcp_runs: set[str]) -> int:
    """在线程中持共享文件锁删除过期目录，避免磁盘扫描和锁等待阻塞 worker 心跳。"""
    removed = 0
    storage = ToolStorageSettings.capture()
    root = storage.dependency_root
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    candidates = []
    config = get_config()
    with (root / ".capacity.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for parent in dict.fromkeys((root, storage.sandbox_root)):
            if not parent.is_dir():
                continue
            for path in parent.iterdir():
                if path.is_symlink() or not path.is_dir() or path.name in referenced:
                    continue
                marker = path / RESOURCE_MARKER
                if marker.is_symlink() or not marker.is_file():
                    continue
                try:
                    with lock_resource_directory(path):
                        metadata = json.loads(marker.read_text())
                        if metadata["scope"] != scope or metadata["deadline"] >= cutoff or metadata.get("mcp_run_id") in active_mcp_runs:
                            continue
                        if path.name in historical or re.fullmatch(r"package-[0-9a-f]{64}", path.name):
                            candidates.append((max(marker.stat().st_mtime, historical.get(path.name, 0)), path))
                        else:
                            shutil.rmtree(path)
                            removed += 1
                except (ValueError, KeyError, OSError, TypeError):
                    continue
        status = None
        for last_used, path in sorted(candidates):
            try:
                with lock_resource_directory(path):
                    marker = path / RESOURCE_MARKER
                    if marker.stat().st_mtime > last_used or last_used >= cutoff:
                        continue
                    expired = last_used < time.time() - config.TOOL_ENVIRONMENT_RETENTION_SECONDS
                    if status is None:
                        status = storage_status()
                    under_pressure = (
                        status["accounted_bytes"] >= 0.8 * status["budget_bytes"]
                        or shutil.disk_usage(root).free < status["min_free_bytes"]
                    )
                    if expired or under_pressure:
                        size = _directory_bytes(path)
                        shutil.rmtree(path)
                        removed += 1
                        status["accounted_bytes"] -= size
            except OSError:
                continue
    return removed


async def prune_tool_resources(sessions: async_sessionmaker[AsyncSession]) -> dict:
    """回收本部署过期资源，保留当前版本和 Agent 或在途 Run 固定的环境。"""
    config = get_config()
    cutoff = time.time() - config.TOOL_RESOURCE_GRACE_SECONDS
    scope = resource_scope()
    removed = {
        "containers": 0,
        "networks": 0,
        "directories": 0,
        "unknown_invocations": 0,
    }
    async with sessions.begin() as db:
        agent_version = (
            select(AgentTool.id)
            .join(AgentConfig, AgentConfig.id == AgentTool.agent_id)
            .where(
                AgentTool.tool_id == UserToolVersion.tool_id,
                AgentTool.tool_version == UserToolVersion.version,
                AgentTool.is_deleted == 0,
                AgentConfig.is_deleted == 0,
            )
            .exists()
        )
        run_version = (
            select(RunTool.id)
            .join(AgentRun, AgentRun.id == RunTool.run_id)
            .where(
                RunTool.tool_id == UserToolVersion.tool_id,
                RunTool.tool_version == UserToolVersion.version,
                AgentRun.state.not_in(ENDED_RUN_STATES),
            )
            .exists()
        )
        preserved = or_(
            and_(UserTool.is_deleted == 0, or_(UserTool.current_version == UserToolVersion.version, agent_version)),
            run_version,
        )
        referenced, historical = set(), {}
        environments = await db.stream(
            select(UserToolVersion.environment_key, UserToolVersion.update_timestamp, UserTool.update_timestamp, preserved)
            .outerjoin(UserTool, UserTool.id == UserToolVersion.tool_id)
            .where(UserToolVersion.environment_key.is_not(None)),
        )
        async for key, version_updated, tool_updated, keep in environments:
            if keep:
                referenced.add(key)
            else:
                historical[key] = max(historical.get(key, 0), version_updated or 0, tool_updated or 0)
        ended_runs = select(AgentRun.id).where(AgentRun.state.in_(ENDED_RUN_STATES))
        result = await db.execute(
            update(ToolInvocation)
            .where(ToolInvocation.state == ToolInvocationState.RUNNING, ToolInvocation.run_id.in_(ended_runs))
            .values(state=ToolInvocationState.UNKNOWN, failure_code="worker_interrupted"),
        )
        removed["unknown_invocations"] = result.rowcount
        active_mcp_runs = set(
            (
                await db.scalars(
                    select(AgentRun.id).where(
                        AgentRun.state.in_((RunState.RUNNING, RunState.WAITING_FOR_APPROVAL)),
                        AgentRun.mcp_worker_id.is_not(None),
                        AgentRun.mcp_owner_expires_at > shanghai_now(naive=True),
                    ),
                )
            ).all(),
        )
    removed["directories"] = await asyncio.to_thread(_prune_directories, referenced, historical, scope, cutoff, active_mcp_runs)
    filters = ["--filter", "label=y-point.managed=tool", "--filter", f"label=y-point.scope={scope}"]
    for category, listing in (("containers", ("ps", "-aq")), ("networks", ("network", "ls", "-q"))):
        identifiers = (await _docker_metadata(*listing, *filters)).decode().split()
        for identifier in identifiers:
            if re.fullmatch(r"[a-f0-9]{12,64}", identifier) is None:
                continue
            inspect_args = ("inspect", identifier) if category == "containers" else ("network", "inspect", identifier)
            metadata = await _docker_metadata(*inspect_args, missing_ok=True)
            if not metadata:
                continue
            item = json.loads(metadata)[0]
            labels = item.get("Config", {}).get("Labels", {}) if category == "containers" else item.get("Labels", {})
            if labels.get("y-point.scope") != scope or labels.get("y-point.managed") != "tool":
                continue
            try:
                deadline = int(labels["y-point.deadline"])
            except (KeyError, ValueError):
                continue
            if deadline >= cutoff or labels.get("y-point.mcp-run-id") in active_mcp_runs:
                continue
            command = ("rm", "-f", identifier) if category == "containers" else ("network", "rm", identifier)
            if await _docker_metadata(*command, missing_ok=True):
                removed[category] += 1
    status = await asyncio.to_thread(storage_status)
    if status["warning"]:
        logger.warning(
            "工具依赖存储告警：预留及占用 {} 字节，预算 {} 字节，可用 {} 字节",
            status["accounted_bytes"],
            status["budget_bytes"],
            status["free_bytes"],
        )
    return {
        **removed,
        "storage": status,
    }
