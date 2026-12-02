# -*- coding: utf-8 -*-
# @Time    : 2026-11-02 14:52:58
# @Author  : yangyuexiong
# @File    : script_sandbox.py

"""通过 Docker 运行仅接收 JSON 输入的用户脚本。"""

import asyncio
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from app.core.enums import RunCallFailure, ScriptLanguage
from app.services.tool_resources import managed_workspace, resource_labels
from app.core.config import get_config

MAX_OUTPUT_BYTES = 64 * 1024
SANDBOX_ROOT = Path(get_config().SCRIPT_SANDBOX_STORAGE_DIR).expanduser()
if not SANDBOX_ROOT.is_absolute():
    SANDBOX_ROOT = Path(__file__).resolve().parents[2] / SANDBOX_ROOT


@dataclass(frozen=True)
class ScriptEnvironment:
    """指定已校验的固定镜像和只读依赖目录。"""

    image: str
    site: Path | None = None


class SandboxExecutionError(ValueError):
    """提供固定公开原因码与安全文案，不携带脚本日志。"""

    def __init__(self, failure_code: RunCallFailure, message: str) -> None:
        """保存可进入调用审计的原因码。"""
        super().__init__(message)
        self.failure_code = failure_code


class ScriptInputRejected(ValueError):
    """脚本以空标准输出、单行短提示及退出码 1 主动拒绝本次输入。"""


class SandboxConfigurationError(ValueError):
    """表示可向 Tool 所有者公开的依赖或镜像配置问题。"""


async def _read_bounded(stream: asyncio.StreamReader) -> bytes:
    """读取受限输出，超过上限立即中止调用。"""
    result = bytearray()
    while chunk := await stream.read(4096):
        result.extend(chunk)
        if len(result) > MAX_OUTPUT_BYTES:
            raise SandboxExecutionError(RunCallFailure.RESPONSE_LIMIT, "脚本输出超过 64 KiB")
    return bytes(result)


async def _remove_container(name: str) -> None:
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


async def run_script(
    language: str,
    source: str,
    arguments: dict,
    timeout_seconds: int,
    *,
    environment: ScriptEnvironment | None = None,
    package_files: dict[str, bytes] | None = None,
    entrypoint: str | None = None,
) -> str:
    """在无网络、只读、非特权容器中执行脚本并返回有界 JSON 结果。"""
    if language not in ScriptLanguage or timeout_seconds <= 0:
        raise ValueError("脚本运行配置无效")
    config = get_config()
    input_bytes = json.dumps(arguments, ensure_ascii=False).encode()
    if len(input_bytes) > 64 * 1024:
        raise ValueError("脚本输入超过 64 KiB")
    SANDBOX_ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
    filename = "main.py" if language == ScriptLanguage.PYTHON else "main.sh"
    container_name = f"yp-tool-{uuid4().hex}"
    with managed_workspace(SANDBOX_ROOT, "run-", timeout_seconds) as directory:
        mount = f"type=bind,src={Path(directory) / filename},dst=/app/{filename},readonly"
        if package_files is not None:
            from app.services.skill_packages import MAX_PACKAGE_BYTES, MAX_PACKAGE_FILES, package_path

            filename = package_path(entrypoint)
            if not filename.startswith("scripts/") or package_files.get(filename) != source.encode("utf-8"):
                raise ValueError("包内脚本入口与固定版本不一致")
            if len(package_files) > MAX_PACKAGE_FILES or sum(map(len, package_files.values())) > MAX_PACKAGE_BYTES:
                raise ValueError("脚本资源包超过限制")
            os.chmod(directory, 0o755)
            for path, raw in package_files.items():
                target = Path(directory) / package_path(path)
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
                target.write_bytes(raw)
                os.chmod(target, 0o644)
            mount = f"type=bind,src={directory},dst=/app,readonly"
        else:
            script = Path(directory) / filename
            script.write_text(source, encoding="utf-8")
            os.chmod(script, 0o644)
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
        command = ["timeout", "-s", "KILL", str(timeout_seconds + 2), *interpreter]
        process = await asyncio.create_subprocess_exec(
            "docker",
            "run",
            "--pull=never",
            "--log-driver=none",
            "--name",
            container_name,
            *resource_labels(timeout_seconds),
            "--label",
            "y-point.operation=script",
            "--interactive",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            f"--pids-limit={config.SCRIPT_SANDBOX_PIDS_LIMIT}",
            f"--memory={config.SCRIPT_SANDBOX_MEMORY_MIB}m",
            f"--memory-swap={config.SCRIPT_SANDBOX_MEMORY_MIB}m",
            f"--cpus={config.SCRIPT_SANDBOX_CPUS}",
            "--user=65534:65534",
            f"--tmpfs=/tmp:rw,nosuid,nodev,size={config.SCRIPT_SANDBOX_TMPFS_MIB}m",
            "--ulimit",
            f"nofile={config.SCRIPT_SANDBOX_NOFILE_LIMIT}:{config.SCRIPT_SANDBOX_NOFILE_LIMIT}",
            "--mount",
            mount,
            "--workdir=/app",
            *dependency_mounts,
            environment.image if environment is not None else get_config().SCRIPT_SANDBOX_IMAGE,
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        readers = []
        try:
            assert process.stdin is not None and process.stdout is not None and process.stderr is not None
            process.stdin.write(input_bytes)
            await asyncio.wait_for(process.stdin.drain(), timeout=timeout_seconds)
            process.stdin.close()
            readers = [
                asyncio.create_task(_read_bounded(process.stdout)),
                asyncio.create_task(_read_bounded(process.stderr)),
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
            try:
                result = json.loads(output)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise SandboxExecutionError(RunCallFailure.INVALID_OUTPUT, "脚本必须输出一个 JSON 值") from exc
            return json.dumps(result, ensure_ascii=False)
        finally:
            await _remove_container(container_name)
            if process.returncode is None:
                process.kill()
                await process.wait()
            for reader in readers:
                if not reader.done():
                    reader.cancel()
            await asyncio.gather(*readers, return_exceptions=True)
