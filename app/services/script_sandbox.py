# -*- coding: utf-8 -*-
# @Time    : 2026-11-02 14:52:58
# @Author  : yangyuexiong
# @File    : script_sandbox.py

"""通过 Docker 执行固定的用户脚本或 Skill 包脚本。"""

import asyncio
import errno
import hashlib
import json
import os
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from app.core.enums import RunCallFailure, ScriptLanguage
from app.services.tool_resources import (
    RESOURCE_MARKER,
    SandboxExecutionError,
    ToolStorageCapacityError,
    async_managed_workspace,
    ToolStorageSettings,
    lock_resource_directory,
    mark_resource_directory,
    read_bounded_output,
    remove_container,
    resource_io,
    resource_labels,
)
from app.core.config import BaseConfig, get_config

@dataclass(frozen=True)
class ScriptEnvironment:
    """指定已校验的固定镜像和只读依赖目录。"""

    image: str
    site: Path | None = None


@dataclass(frozen=True)
class ScriptSandboxLimits:
    """固定一次运行使用的容器资源限制。"""

    pids: int
    memory_mib: int
    cpus: float
    tmpfs_mib: int
    nofile: int
    image: str | None = None
    storage: ToolStorageSettings | None = None

    @classmethod
    def capture(cls, config: BaseConfig | None = None) -> "ScriptSandboxLimits":
        """从执行准备配置读取容器资源限制。"""
        source = config if config is not None else get_config()
        return cls(
            pids=source.SCRIPT_SANDBOX_PIDS_LIMIT,
            memory_mib=source.SCRIPT_SANDBOX_MEMORY_MIB,
            cpus=source.SCRIPT_SANDBOX_CPUS,
            tmpfs_mib=source.SCRIPT_SANDBOX_TMPFS_MIB,
            nofile=source.SCRIPT_SANDBOX_NOFILE_LIMIT,
            image=source.SCRIPT_SANDBOX_IMAGE,
            storage=ToolStorageSettings.capture(source),
        )


class ScriptInputRejected(ValueError):
    """脚本以空标准输出、单行短提示及退出码 1 主动拒绝本次输入。"""


class SandboxConfigurationError(ValueError):
    """表示可向 Tool 所有者公开的依赖或镜像配置问题。"""


async def _was_oom_killed(name: str) -> bool:
    """只读取 Docker 的内存终止标记，未知状态不推断为内存不足。"""
    try:
        process = await asyncio.create_subprocess_exec(
            "docker",
            "inspect",
            "--format",
            "{{.State.OOMKilled}}",
            name,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return False
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout=3)
        return process.returncode == 0 and output.strip() == b"true"
    except TimeoutError:
        return False
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


def _stage_script(directory: str, filename: str, source: str) -> str:
    """写入普通脚本并返回只读文件挂载。"""
    script = Path(directory) / filename
    script.write_text(source, encoding="utf-8")
    script.chmod(0o644)
    return f"type=bind,src={script},dst=/app/{filename},readonly"


def _package_identity(source: str, package_files: dict[str, bytes], entrypoint: str | None) -> tuple[str, str, int]:
    """校验入口、路径及大小，并计算与 Skill 发布清单一致的内容指纹。"""
    # 延迟导入：包服务经报表和工具注册表依赖沙箱执行。
    from app.services.skill_packages import MAX_PACKAGE_BYTES, MAX_PACKAGE_FILES, check_entries, package_digest, package_path

    filename = package_path(entrypoint)
    if not filename.startswith("scripts/") or package_files.get(filename) != source.encode("utf-8"):
        raise ValueError("包内脚本入口与固定版本不一致")
    size = sum(map(len, package_files.values()))
    if len(package_files) > MAX_PACKAGE_FILES or size > MAX_PACKAGE_BYTES:
        raise ValueError("脚本资源包超过限制")
    entries = {}
    for path, raw in package_files.items():
        if package_path(path) != path:
            raise ValueError("脚本资源包路径未规范化")
        entries[path] = {
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }
    check_entries(entries)
    return filename, package_digest(entries), size


def _write_package(directory: Path, package_files: dict[str, bytes]) -> None:
    """一次写入完整包目录，容器仅挂载该目录。"""
    directory.mkdir(mode=0o755)
    for path, raw in package_files.items():
        target = directory / path
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
        target.write_bytes(raw)
        target.chmod(0o444)


def _publish_package(staging: Path, destination: Path, files: dict[str, bytes], timeout_seconds: int, storage: ToolStorageSettings) -> None:
    """原子发布已经完整落盘的包，允许另一进程先完成同一内容。"""
    staging.mkdir(mode=0o700)
    _write_package(staging / "files", files)
    mark_resource_directory(staging, timeout_seconds, storage=storage)
    try:
        staging.rename(destination)
    except OSError as exc:
        if exc.errno not in (errno.EEXIST, errno.ENOTEMPTY):
            raise


@asynccontextmanager
async def _script_mount(
    filename: str, source: str, package_files: dict[str, bytes] | None, entrypoint: str | None, timeout_seconds: int, storage: ToolStorageSettings,
):
    """复用按内容寻址的只读包，运行期间持有共享回收锁。"""
    if package_files is None:
        async with async_managed_workspace(storage.sandbox_root, "run-", timeout_seconds, storage=storage) as directory:
            yield filename, await resource_io(_stage_script, directory, filename, source)
        return

    filename, digest, size = await resource_io(_package_identity, source, package_files, entrypoint)
    root = storage.dependency_root
    cached = root / f"package-{digest}"
    for attempt in range(2):
        lease = lock_resource_directory(cached, shared=True)
        try:
            try:
                await resource_io(lease.__enter__)
            except (FileNotFoundError, BlockingIOError):
                pass
            else:
                await resource_io(os.utime, cached / RESOURCE_MARKER, None)
                yield filename, f"type=bind,src={cached / 'files'},dst=/app,readonly"
                return
        finally:
            await resource_io(lease.__exit__, None, None, None)
        if attempt:
            break
        try:
            async with async_managed_workspace(root, "package-stage-", timeout_seconds, reserve_bytes=size + 4096, storage=storage) as directory:
                await resource_io(_publish_package, Path(directory) / "cache", cached, package_files, timeout_seconds, storage)
        except ToolStorageCapacityError:
            break

    # 缓存容量受限或目录正在被回收时，用临时目录继续执行。
    async with async_managed_workspace(storage.sandbox_root, "run-", timeout_seconds, storage=storage) as directory:
        files = Path(directory) / "files"
        await resource_io(_write_package, files, package_files)
        yield filename, f"type=bind,src={files},dst=/app,readonly"


async def run_script(
    language: str,
    source: str,
    arguments: dict,
    timeout_seconds: int,
    *,
    environment: ScriptEnvironment | None = None,
    package_files: dict[str, bytes] | None = None,
    entrypoint: str | None = None,
    argv: list[str] | None = None,
    limits: ScriptSandboxLimits | None = None,
) -> str:
    """在无网络、只读、非特权容器中执行脚本并返回有界 JSON 结果。"""
    if language not in ScriptLanguage or timeout_seconds <= 0:
        raise ValueError("脚本运行配置无效")
    limits = limits if limits is not None else ScriptSandboxLimits.capture()
    storage = limits.storage if limits.storage is not None else ToolStorageSettings.capture()
    input_bytes = json.dumps(arguments, ensure_ascii=False).encode()
    if len(input_bytes) > 64 * 1024:
        raise ValueError("脚本输入超过 64 KiB")
    if argv is not None and (package_files is None or entrypoint is None or any("\x00" in arg for arg in argv)):
        raise ValueError("命令行参数只能传给固定包脚本，且不能含空字符")
    filename = "main.py" if language == ScriptLanguage.PYTHON else "main.sh"
    container_name = f"yp-tool-{uuid4().hex}"
    async with _script_mount(filename, source, package_files, entrypoint, timeout_seconds, storage) as (filename, mount):
        interpreter = [ScriptLanguage.PYTHON, "-B", f"/app/{filename}"] if language == ScriptLanguage.PYTHON else [ScriptLanguage.BASH, f"/app/{filename}"]
        dependency_mounts = []
        if environment is not None and environment.site is not None:
            if language != ScriptLanguage.PYTHON:
                raise ValueError("依赖环境仅支持 Python 脚本")
            dependency_mounts = [
                "--mount",
                f"type=bind,src={environment.site},dst=/opt/tool-deps,readonly",
                "--env",
                "PYTHONPATH=/opt/tool-deps",
            ]
            interpreter = [
                "python",
                "-B",
                "-c",
                "import site, runpy, sys; site.addsitedir('/opt/tool-deps'); "
                f"sys.path.insert(0, {str(Path('/app') / filename).rsplit('/', 1)[0]!r}); "
                f"runpy.run_path({str(Path('/app') / filename)!r}, run_name='__main__')",
            ]
        command = ["timeout", "-s", "KILL", str(timeout_seconds + 2), *interpreter, *(argv or [])]
        process = await asyncio.create_subprocess_exec(
            "docker",
            "run",
            "--pull=never",
            "--log-driver=none",
            "--name",
            container_name,
            *resource_labels(timeout_seconds, storage=storage),
            "--label",
            "y-point.operation=script",
            "--interactive",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            f"--pids-limit={limits.pids}",
            f"--memory={limits.memory_mib}m",
            f"--memory-swap={limits.memory_mib}m",
            f"--cpus={limits.cpus}",
            "--user=65534:65534",
            f"--tmpfs=/tmp:rw,nosuid,nodev,size={limits.tmpfs_mib}m",
            "--ulimit",
            f"nofile={limits.nofile}:{limits.nofile}",
            "--mount",
            mount,
            "--workdir=/app",
            *dependency_mounts,
            environment.image if environment is not None else limits.image or get_config().SCRIPT_SANDBOX_IMAGE,
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        readers = []
        try:
            assert process.stdin is not None and process.stdout is not None and process.stderr is not None
            process.stdin.write(input_bytes if argv is None else b"")
            await asyncio.wait_for(process.stdin.drain(), timeout=timeout_seconds)
            process.stdin.close()
            readers = [
                asyncio.create_task(read_bounded_output(process.stdout)),
                asyncio.create_task(read_bounded_output(process.stderr)),
                asyncio.create_task(process.wait()),
            ]
            output, errors, _ = await asyncio.wait_for(asyncio.gather(*readers), timeout=timeout_seconds)
            if process.returncode != 0:
                if process.returncode == 137 and await _was_oom_killed(container_name):
                    raise SandboxExecutionError(RunCallFailure.MEMORY_LIMIT, "脚本执行失败：超过沙箱内存上限，请减少数据量或联系管理员调整额度")
                missing = re.search(rb"ModuleNotFoundError: No module named '([a-zA-Z0-9_.]+)'", errors)
                if missing:
                    module = missing.group(1).decode("ascii")
                    raise SandboxConfigurationError(f"沙箱镜像缺少依赖 {module}，请在 Tool 中声明对应安装包并保存、准备环境后重新试运行")
                if b"No such image" in errors or b"pull access denied" in errors:
                    raise SandboxConfigurationError("沙箱镜像不可用，请先构建镜像或在离线环境导入镜像")
                if process.returncode in (125, 126, 127):
                    raise SandboxConfigurationError("沙箱启动失败，请联系管理员检查 Docker、镜像及挂载配置")
                # Docker 自身失败使用 125/126/127；仅接收脚本主动交付的短提示，拒绝堆栈与日志。
                if process.returncode == 1 and not output:
                    try:
                        feedback = errors.decode("utf-8").removesuffix("\n")
                    except UnicodeDecodeError:
                        feedback = ""
                    if feedback and len(feedback) <= 512 and feedback.isprintable():
                        raise ScriptInputRejected(feedback)
                raise SandboxExecutionError(RunCallFailure.SCRIPT_FAILED, "脚本执行失败")
            if argv is not None:
                return json.dumps(dict(stdout=output.decode("utf-8", errors="replace")), ensure_ascii=False)
            try:
                result = json.loads(output)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise SandboxExecutionError(RunCallFailure.INVALID_OUTPUT, "脚本必须输出一个 JSON 值") from exc
            return json.dumps(result, ensure_ascii=False)
        finally:
            await remove_container(container_name)
            if process.returncode is None:
                process.kill()
                await process.wait()
            for reader in readers:
                if not reader.done():
                    reader.cancel()
            await asyncio.gather(*readers, return_exceptions=True)
