# @Time    : 2026-12-11 21:26:00
# @Author  : yangyuexiong
# @File    : script_executor.py

import asyncio
from dataclasses import asdict, dataclass
from datetime import timedelta
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import signal
import sys
import tempfile
import time
from typing import Any, Callable

from loguru import logger

from app.core.config import get_config
from app.core.enums import ToolExecutionType
from app.runtime.harness.sandbox_governance import (
    SandboxConcurrencyError,
    check_and_consume_quota,
    is_sandbox_image_allowed,
    record_sandbox_audit,
    sandbox_slot_manager,
    validate_script_payload,
)

_MAX_OUTPUT_BYTES = 64 * 1024  # 64 KB stdout/stderr cap
_MAX_PIPE_CAPTURE_BYTES = _MAX_OUTPUT_BYTES + 4096
_MAX_FSIZE_BYTES = 10 * 1024 * 1024  # 10 MB max single file write
_SAFE_ENV_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_BLOCKED_ENV_KEYS = frozenset(
    {
        "SECRET_KEY",
        "CREDENTIAL_ENCRYPTION_KEY",
        "POSTGRESQL_PASSWORD",
        "MYSQL_PASSWORD",
        "REDIS_PWD",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "OPENSANDBOX_API_KEY",
        "AWS_SECRET_ACCESS_KEY",
        "PATH",
        "PYTHONPATH",
        "PYTHONSTARTUP",
        "PYTHONHOME",
        "PYTHONOPTIMIZE",
        "PYTHONINSPECT",
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "DYLD_INSERT_LIBRARIES",
        "DYLD_LIBRARY_PATH",
        "BASH_ENV",
        "ENV",
        "IFS",
        "CDPATH",
        "HOME",
        "TMPDIR",
        "YP_TOOL_ARGS_JSON",
        "YP_ARGS_FILE",
        "YP_SKILL_DIR",
    }
)


def _validate_sandbox_rel_script_path(script_rel_path: str | None) -> str:
    """校验技能脚本相对路径，阻断绝对路径、路径穿越、空字节与反斜杠。"""
    raw = (script_rel_path or "").strip()
    if not raw or "\x00" in raw or "\\" in raw:
        raise ValueError("非法的技能脚本路径")
    stripped = raw.lstrip("/")
    if not stripped:
        raise ValueError("非法的技能脚本路径")
    rel = PurePosixPath(stripped)
    if rel.is_absolute() or any(part in {"", ".", ".."} for part in rel.parts):
        raise ValueError(f"非法的技能脚本相对路径: {raw}")
    return rel.as_posix()


@dataclass(slots=True)
class ScriptExecResult:
    """统一脚本执行结果结构（兼容 subprocess 与 OpenSandbox 双引擎）。"""

    ok: bool
    exit_code: int | None
    stdout: str
    stderr: str
    duration_ms: int
    timed_out: bool = False
    sandbox_mode: str = "subprocess"
    error_message: str | None = None
    truncated: bool = False
    rejected: bool = False
    reject_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _truncate_text(raw: bytes | str, limit: int = _MAX_OUTPUT_BYTES) -> tuple[str, bool]:
    """将输出安全解码并按字节上限截断，防止超大输出撑爆内存。"""
    if isinstance(raw, bytes):
        if len(raw) > limit:
            return raw[:limit].decode("utf-8", errors="replace") + "\n...[输出已截断]", True
        return raw.decode("utf-8", errors="replace"), False
    encoded = raw.encode("utf-8", errors="replace")
    if len(encoded) > limit:
        return encoded[:limit].decode("utf-8", errors="replace") + "\n...[输出已截断]", True
    return raw, False


def _build_arg_env_vars(arguments: dict[str, Any]) -> dict[str, str]:
    """将简单标量入参安全映射为 YP_ARG_<KEY> 环境变量，同时提供完整的 YP_TOOL_ARGS_JSON。"""
    env_vars: dict[str, str] = {
        "YP_TOOL_ARGS_JSON": json.dumps(arguments or {}, ensure_ascii=False),
    }
    for raw_k, raw_v in (arguments or {}).items():
        norm_k = re.sub(r"[^A-Za-z0-9_]", "_", str(raw_k)).upper().strip("_")
        if not norm_k or not _SAFE_ENV_KEY_RE.match(norm_k):
            continue
        if isinstance(raw_v, (str, int, float, bool)):
            val_str = str(raw_v)
            if len(val_str) <= 4096:
                env_vars[f"YP_ARG_{norm_k}"] = val_str
    return env_vars


def _build_clean_env(
    *,
    workdir: str,
    arguments: dict[str, Any],
    allowed_env: dict[str, Any] | None = None,
) -> dict[str, str]:
    """从零构造最小白名单环境变量，绝不继承父进程敏感环境变量。"""
    clean: dict[str, str] = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "HOME": workdir,
        "TMPDIR": workdir,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
    }
    clean.update(_build_arg_env_vars(arguments))
    if isinstance(allowed_env, dict):
        for k, v in allowed_env.items():
            key = str(k).strip()
            if not key or key.upper() in _BLOCKED_ENV_KEYS or key.upper().startswith("YP_SECRET"):
                continue
            if _SAFE_ENV_KEY_RE.match(key.upper()):
                clean[key] = str(v)
    return clean


def _make_posix_rlimit_preexec(timeout_seconds: int) -> Callable[[], None] | None:
    """构造 POSIX 子进程资源硬限额钩子（不兼容的操作系统限额自动降级忽略）。"""
    try:
        import resource
    except ImportError:
        return None

    cpu_limit = max(int(timeout_seconds) + 2, 5)

    def _apply_limits() -> None:
        for res_const, soft, hard in (
            (getattr(resource, "RLIMIT_CPU", None), cpu_limit, cpu_limit + 2),
            (getattr(resource, "RLIMIT_FSIZE", None), _MAX_FSIZE_BYTES, _MAX_FSIZE_BYTES),
        ):
            if res_const is None:
                continue
            try:
                cur_soft, cur_hard = resource.getrlimit(res_const)
                eff_hard = hard if cur_hard == resource.RLIM_INFINITY else min(hard, cur_hard)
                eff_soft = min(soft, eff_hard)
                resource.setrlimit(res_const, (eff_soft, eff_hard))
            except Exception:
                pass

    return _apply_limits


async def _kill_process_group(proc: asyncio.subprocess.Process) -> None:
    """强杀子进程所属整棵进程组，防止 Shell 派生的后台孙子进程残留。"""
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        return
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        await asyncio.wait_for(proc.wait(), timeout=2.0)
    except Exception:
        pass


async def _read_stream_capped(stream: asyncio.StreamReader | None, max_bytes: int) -> tuple[bytes, bool]:
    """以有界内存读取子进程输出流，超限时丢弃后续字节并持续排空防止子进程写阻塞。"""
    if stream is None:
        return b"", False
    chunks: list[bytes] = []
    captured = 0
    capped = False
    while True:
        chunk = await stream.read(8192)
        if not chunk:
            break
        if captured < max_bytes:
            remaining = max_bytes - captured
            if len(chunk) <= remaining:
                chunks.append(chunk)
                captured += len(chunk)
            else:
                chunks.append(chunk[:remaining])
                captured += remaining
                capped = True
        else:
            capped = True
    return b"".join(chunks), capped


async def _communicate_capped(
    proc: asyncio.subprocess.Process,
    stdin_bytes: bytes,
    max_bytes: int,
) -> tuple[bytes, bytes, bool, bool]:
    """向子进程写入 stdin 并在严格内存上限下并发排空 stdout/stderr。"""

    async def _write_stdin() -> None:
        if proc.stdin is None:
            return
        try:
            if stdin_bytes:
                proc.stdin.write(stdin_bytes)
                await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass

    _, (raw_out, out_capped), (raw_err, err_capped) = await asyncio.gather(
        _write_stdin(),
        _read_stream_capped(proc.stdout, max_bytes),
        _read_stream_capped(proc.stderr, max_bytes),
    )
    await proc.wait()
    return raw_out, raw_err, out_capped, err_capped


class SubprocessScriptExecutor:
    """Tier 1 进程级隔离执行器：无 shell 注入、环境变量清零、独立临时目录、进程组超时强杀与输出截断。"""

    async def execute(
        self,
        *,
        execution_type: str,
        script_content: str,
        arguments: dict[str, Any],
        timeout_seconds: int = 30,
        allowed_env: dict[str, Any] | None = None,
        skill_dir: Path | None = None,
        script_rel_path: str | None = None,
    ) -> ScriptExecResult:
        started = time.perf_counter()
        if not script_content or not script_content.strip():
            return ScriptExecResult(
                ok=False,
                exit_code=None,
                stdout="",
                stderr="",
                duration_ms=0,
                sandbox_mode="subprocess",
                error_message="脚本内容不能为空",
            )

        is_python = execution_type == ToolExecutionType.PYTHON_SCRIPT
        is_shell = execution_type == ToolExecutionType.SHELL_SCRIPT
        if not is_python and not is_shell:
            return ScriptExecResult(
                ok=False,
                exit_code=None,
                stdout="",
                stderr="",
                duration_ms=0,
                sandbox_mode="subprocess",
                error_message=f"不支持的脚本执行类型: {execution_type}",
            )

        timeout_sec = max(1, min(int(timeout_seconds or 30), 300))
        args_bytes = json.dumps(arguments or {}, ensure_ascii=False).encode("utf-8")

        with tempfile.TemporaryDirectory(prefix="yp_tool_") as tmpdir:
            ext = ".py" if is_python else ".sh"
            clean_env = _build_clean_env(workdir=tmpdir, arguments=arguments, allowed_env=allowed_env)
            exec_cwd = tmpdir
            script_path = Path(tmpdir) / f"tool_script{ext}"

            if skill_dir is not None and skill_dir.is_dir():
                skill_copy = (Path(tmpdir) / "skill").resolve()
                shutil.copytree(skill_dir, skill_copy)
                clean_env["YP_SKILL_DIR"] = str(skill_copy)
                clean_env["YP_WORK_DIR"] = tmpdir
                exec_cwd = str(skill_copy)
                if script_rel_path:
                    candidate = (skill_copy / script_rel_path.lstrip("/")).resolve()
                    try:
                        candidate.relative_to(skill_copy)
                    except ValueError:
                        candidate = script_path
                    if candidate.is_file():
                        script_path = candidate
                        os.chmod(script_path, 0o700)
                    else:
                        script_path.write_text(script_content, encoding="utf-8")
                        os.chmod(script_path, 0o700)
                else:
                    script_path.write_text(script_content, encoding="utf-8")
                    os.chmod(script_path, 0o700)
            else:
                script_path.write_text(script_content, encoding="utf-8")
                os.chmod(script_path, 0o700)

            cmd = [sys.executable, "-I", str(script_path)] if is_python else ["/bin/bash", "--noprofile", "--norc", str(script_path)]

            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=exec_cwd,
                    env=clean_env,
                    start_new_session=True,
                    preexec_fn=_make_posix_rlimit_preexec(timeout_sec),
                )
            except Exception as exc:
                return ScriptExecResult(
                    ok=False,
                    exit_code=None,
                    stdout="",
                    stderr="",
                    duration_ms=int((time.perf_counter() - started) * 1000),
                    sandbox_mode="subprocess",
                    error_message=f"启动脚本子进程失败（{type(exc).__name__}）：{str(exc)[:200]}",
                )

            try:
                raw_out, raw_err, out_capped, err_capped = await asyncio.wait_for(
                    _communicate_capped(proc, args_bytes, _MAX_PIPE_CAPTURE_BYTES),
                    timeout=float(timeout_sec),
                )
            except asyncio.TimeoutError:
                try:
                    await asyncio.shield(_kill_process_group(proc))
                except BaseException:
                    pass
                return ScriptExecResult(
                    ok=False,
                    exit_code=None,
                    stdout="",
                    stderr="",
                    duration_ms=int((time.perf_counter() - started) * 1000),
                    timed_out=True,
                    sandbox_mode="subprocess",
                    error_message=f"脚本执行超时（>{timeout_sec}s），已强制终止进程组",
                )
            except BaseException:
                try:
                    await asyncio.shield(_kill_process_group(proc))
                except BaseException:
                    pass
                raise

            stdout_text, out_trunc = _truncate_text(raw_out or b"")
            stderr_text, err_trunc = _truncate_text(raw_err or b"")
            exit_code = int(proc.returncode or 0)
            return ScriptExecResult(
                ok=(exit_code == 0),
                exit_code=exit_code,
                stdout=stdout_text.strip(),
                stderr=stderr_text.strip(),
                duration_ms=int((time.perf_counter() - started) * 1000),
                timed_out=False,
                sandbox_mode="subprocess",
                error_message=None if exit_code == 0 else (stderr_text.strip()[:260] or f"脚本返回非零退出码 {exit_code}"),
                truncated=(out_trunc or err_trunc or out_capped or err_capped),
            )


class OpenSandboxScriptExecutor:
    """Tier 2 生产容器沙箱执行器：通过 opensandbox SDK 连接 OpenSandbox 控制面执行并自动销毁。"""

    async def execute(
        self,
        *,
        execution_type: str,
        script_content: str,
        arguments: dict[str, Any],
        timeout_seconds: int = 30,
        allowed_env: dict[str, Any] | None = None,
        sandbox_image: str | None = None,
        sandbox_factory: Callable[..., Any] | None = None,
        skill_dir: Path | None = None,
        script_rel_path: str | None = None,
    ) -> ScriptExecResult:
        started = time.perf_counter()
        if not script_content or not script_content.strip():
            return ScriptExecResult(
                ok=False,
                exit_code=None,
                stdout="",
                stderr="",
                duration_ms=0,
                sandbox_mode="opensandbox",
                error_message="脚本内容不能为空",
            )

        conf = get_config()
        image = (sandbox_image or conf.OPENSANDBOX_DEFAULT_IMAGE or "python:3.12-slim").strip()
        timeout_sec = max(1, min(int(timeout_seconds or 30), 300))
        use_server_proxy = bool(conf.OPENSANDBOX_USE_SERVER_PROXY)

        sandbox: Any = None
        try:
            if sandbox_factory is not None:
                sandbox = await sandbox_factory(
                    image=image,
                    domain=conf.OPENSANDBOX_DOMAIN,
                    api_key=conf.OPENSANDBOX_API_KEY,
                    use_server_proxy=use_server_proxy,
                    timeout_seconds=timeout_sec,
                )
                write_entry_cls = None
            else:
                try:
                    from opensandbox import Sandbox
                    from opensandbox.config import ConnectionConfig
                    from opensandbox.models import WriteEntry
                except ImportError:
                    return ScriptExecResult(
                        ok=False,
                        exit_code=None,
                        stdout="",
                        stderr="",
                        duration_ms=int((time.perf_counter() - started) * 1000),
                        sandbox_mode="opensandbox",
                        error_message="未安装 opensandbox Python SDK，请先执行 `uv add opensandbox` 并启动 opensandbox-server",
                    )

                conn_kwargs: dict[str, Any] = {
                    "domain": conf.OPENSANDBOX_DOMAIN,
                    "use_server_proxy": use_server_proxy,
                }
                if conf.OPENSANDBOX_API_KEY:
                    conn_kwargs["api_key"] = conf.OPENSANDBOX_API_KEY
                sandbox = await Sandbox.create(
                    image,
                    timeout=timedelta(seconds=max(timeout_sec + 30, int(conf.OPENSANDBOX_TIMEOUT_SECONDS or 120))),
                    connection_config=ConnectionConfig(**conn_kwargs),
                )
                write_entry_cls = WriteEntry

            is_python = execution_type == ToolExecutionType.PYTHON_SCRIPT
            raw_rel_script = (script_rel_path or "").strip()
            use_in_place_skill_script = bool(skill_dir is not None and skill_dir.is_dir() and raw_rel_script)
            if use_in_place_skill_script:
                try:
                    clean_rel_script = _validate_sandbox_rel_script_path(raw_rel_script)
                except ValueError as exc:
                    return ScriptExecResult(
                        ok=False,
                        exit_code=None,
                        stdout="",
                        stderr="",
                        duration_ms=int((time.perf_counter() - started) * 1000),
                        sandbox_mode="opensandbox",
                        error_message=str(exc),
                        rejected=True,
                        reject_reason="invalid_script_path",
                    )
                script_path = f"/tmp/yp_skill/{clean_rel_script}"
            else:
                script_path = "/tmp/yp_tool.py" if is_python else "/tmp/yp_tool.sh"
            args_path = "/tmp/yp_args.json"
            args_json = json.dumps(arguments or {}, ensure_ascii=False)

            entries: list[Any] = []
            if not use_in_place_skill_script:
                if write_entry_cls is not None:
                    entries.append(write_entry_cls(path=script_path, data=script_content, mode=700))
                else:
                    entries.append({"path": script_path, "data": script_content, "mode": 700})
            if write_entry_cls is not None:
                entries.append(write_entry_cls(path=args_path, data=args_json, mode=644))
            else:
                entries.append({"path": args_path, "data": args_json, "mode": 644})

            has_skill_dir = False
            if skill_dir is not None and skill_dir.is_dir():
                total_sync_bytes = 0
                synced_count = 0
                for fp in sorted(skill_dir.rglob("*")):
                    if not fp.is_file():
                        continue
                    if synced_count >= 100:
                        break
                    raw_file = fp.read_bytes()
                    if total_sync_bytes + len(raw_file) > 10 * 1024 * 1024:
                        continue
                    total_sync_bytes += len(raw_file)
                    synced_count += 1
                    remote_path = f"/tmp/yp_skill/{fp.relative_to(skill_dir).as_posix()}"
                    if write_entry_cls is not None:
                        entries.append(write_entry_cls(path=remote_path, data=raw_file, mode=644))
                    else:
                        entries.append({"path": remote_path, "data": raw_file, "mode": 644})
                has_skill_dir = synced_count > 0

            await sandbox.files.write_files(entries)

            env_prefix_parts: list[str] = []
            env_vars = _build_arg_env_vars(arguments)
            if has_skill_dir:
                env_vars["YP_SKILL_DIR"] = "/tmp/yp_skill"
            if isinstance(allowed_env, dict):
                for k, v in allowed_env.items():
                    key = str(k).strip()
                    if not key or key.upper() in _BLOCKED_ENV_KEYS or key.upper().startswith("YP_SECRET"):
                        continue
                    if _SAFE_ENV_KEY_RE.match(key.upper()):
                        env_vars[key] = str(v)
            for k, v in env_vars.items():
                safe_v = str(v).replace("'", "'\"'\"'")
                env_prefix_parts.append(f"{k}='{safe_v}'")
            env_prefix = " ".join(env_prefix_parts)
            q_script = shlex.quote(script_path)
            q_args = shlex.quote(args_path)
            base_cmd = f"python3 -I {q_script} < {q_args}" if is_python else f"bash --noprofile --norc {q_script} < {q_args}"
            run_cmd = f"{env_prefix} {base_cmd}" if env_prefix else base_cmd
            full_cmd = f"cd /tmp/yp_skill && {run_cmd}" if has_skill_dir else run_cmd

            execution = await asyncio.wait_for(sandbox.commands.run(full_cmd), timeout=float(timeout_sec))

            logs = getattr(execution, "logs", None)
            stdout_chunks = getattr(logs, "stdout", None) or []
            stderr_chunks = getattr(logs, "stderr", None) or []
            raw_stdout = "".join(getattr(c, "text", str(c)) for c in stdout_chunks)
            raw_stderr = "".join(getattr(c, "text", str(c)) for c in stderr_chunks)
            exit_code = getattr(execution, "exit_code", None)
            if exit_code is None:
                exit_code = 1 if (raw_stderr and not raw_stdout) else 0

            stdout_text, out_trunc = _truncate_text(raw_stdout)
            stderr_text, err_trunc = _truncate_text(raw_stderr)
            return ScriptExecResult(
                ok=(int(exit_code) == 0),
                exit_code=int(exit_code),
                stdout=stdout_text.strip(),
                stderr=stderr_text.strip(),
                duration_ms=int((time.perf_counter() - started) * 1000),
                timed_out=False,
                sandbox_mode="opensandbox",
                error_message=None if int(exit_code) == 0 else (stderr_text.strip()[:260] or f"OpenSandbox 退出码 {exit_code}"),
                truncated=(out_trunc or err_trunc),
            )
        except asyncio.TimeoutError:
            return ScriptExecResult(
                ok=False,
                exit_code=None,
                stdout="",
                stderr="",
                duration_ms=int((time.perf_counter() - started) * 1000),
                timed_out=True,
                sandbox_mode="opensandbox",
                error_message=f"OpenSandbox 脚本执行超时（>{timeout_sec}s）",
            )
        except Exception as exc:
            logger.warning(f"OpenSandbox 脚本执行失败: {type(exc).__name__}: {exc}")
            return ScriptExecResult(
                ok=False,
                exit_code=None,
                stdout="",
                stderr="",
                duration_ms=int((time.perf_counter() - started) * 1000),
                sandbox_mode="opensandbox",
                error_message=f"OpenSandbox 执行异常（{type(exc).__name__}）：{str(exc)[:220]}",
            )
        finally:
            if sandbox is not None:
                try:
                    await asyncio.shield(sandbox.destroy())
                except BaseException:
                    pass


_SUBPROCESS_EXECUTOR = SubprocessScriptExecutor()
_OPENSANDBOX_EXECUTOR = OpenSandboxScriptExecutor()


async def execute_script_tool(
    *,
    execution_type: str,
    script_content: str,
    arguments: dict[str, Any],
    timeout_seconds: int = 30,
    allowed_env: dict[str, Any] | None = None,
    sandbox_mode: str | None = None,
    sandbox_image: str | None = None,
    sandbox_factory: Callable[..., Any] | None = None,
    skill_dir: Path | None = None,
    script_rel_path: str | None = None,
    owner_id: int | None = None,
    source_type: str = "custom_tool",
    target_name: str = "",
    bypass_quota: bool = False,
    record_audit: bool = True,
) -> ScriptExecResult:
    """按配置与治理策略分发脚本执行到 subprocess 进程隔离或 OpenSandbox 容器沙箱。"""
    conf = get_config()
    configured_mode = (conf.SCRIPT_SANDBOX_MODE or "subprocess").strip().lower()
    requested_mode = (sandbox_mode or "").strip().lower() or configured_mode
    effective_mode = requested_mode
    effective_image = (
        (sandbox_image or conf.OPENSANDBOX_DEFAULT_IMAGE or "python:3.12-slim").strip()
        if effective_mode == "opensandbox"
        else None
    )

    async def _reject(reason_code: str, msg: str) -> ScriptExecResult:
        res = ScriptExecResult(
            ok=False,
            exit_code=None,
            stdout="",
            stderr="",
            duration_ms=0,
            sandbox_mode=effective_mode,
            error_message=msg,
            rejected=True,
            reject_reason=reason_code,
        )
        if record_audit:
            await record_sandbox_audit(
                owner_id=owner_id,
                source_type=source_type,
                target_name=target_name,
                script_path=script_rel_path,
                sandbox_mode=effective_mode,
                sandbox_image=effective_image,
                state="rejected",
                exit_code=None,
                duration_ms=0,
                reject_reason=reason_code,
                error_message=msg,
            )
        return res

    # 0. 沙箱模式合法性与防降级硬校验
    if requested_mode not in {"subprocess", "opensandbox"}:
        return await _reject("invalid_sandbox_mode", f"不支持的脚本沙箱模式：{requested_mode}")
    if configured_mode == "opensandbox" and requested_mode != "opensandbox" and not conf.SANDBOX_ALLOW_FALLBACK_TO_SUBPROCESS:
        return await _reject(
            "sandbox_downgrade_blocked",
            "当前环境已强制要求 OpenSandbox 容器隔离，禁止降级为宿主机 subprocess 执行",
        )

    # 1. 脚本内容体积与超时硬上限校验
    valid_payload, payload_err, eff_timeout = validate_script_payload(script_content, timeout_seconds)
    if not valid_payload:
        return await _reject("invalid_script_payload", payload_err or "脚本载荷校验失败")

    # 2. OpenSandbox 镜像白名单校验
    if effective_mode == "opensandbox" and effective_image and not is_sandbox_image_allowed(effective_image):
        return await _reject("image_not_allowed", f"容器镜像「{effective_image}」不在沙箱白名单内，已拦截执行")

    # 3. 单用户时间窗配额限流
    if not bypass_quota:
        quota_ok, quota_err = await check_and_consume_quota(owner_id)
        if not quota_ok:
            return await _reject("rate_limited", quota_err or "脚本执行触发配额限流")

    # 4. 并发槽位获取与背压排队保护
    try:
        async with sandbox_slot_manager.acquire():
            if effective_mode == "opensandbox":
                res = await _OPENSANDBOX_EXECUTOR.execute(
                    execution_type=execution_type,
                    script_content=script_content,
                    arguments=arguments,
                    timeout_seconds=eff_timeout,
                    allowed_env=allowed_env,
                    sandbox_image=effective_image,
                    sandbox_factory=sandbox_factory,
                    skill_dir=skill_dir,
                    script_rel_path=script_rel_path,
                )
            else:
                res = await _SUBPROCESS_EXECUTOR.execute(
                    execution_type=execution_type,
                    script_content=script_content,
                    arguments=arguments,
                    timeout_seconds=eff_timeout,
                    allowed_env=allowed_env,
                    skill_dir=skill_dir,
                    script_rel_path=script_rel_path,
                )
    except SandboxConcurrencyError as exc:
        return await _reject("concurrency_limited", str(exc))

    if record_audit:
        audit_state = "ok" if res.ok else ("timed_out" if res.timed_out else "failed")
        await record_sandbox_audit(
            owner_id=owner_id,
            source_type=source_type,
            target_name=target_name,
            script_path=script_rel_path,
            sandbox_mode=res.sandbox_mode,
            sandbox_image=effective_image,
            state=audit_state,
            exit_code=res.exit_code,
            duration_ms=res.duration_ms,
            reject_reason=None,
            error_message=res.error_message,
        )
    return res
