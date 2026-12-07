# -*- coding: utf-8 -*-
# @Time    : 2026-11-30 10:39:53
# @Author  : yangyuexiong
# @File    : test_sandbox_safety.py

"""验证沙箱镜像引用保护、运行环境固定和实际容器资源边界。"""

import asyncio
import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock
from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.cli.sandbox_images import image_references
from app.core.config import get_config
from app.core.enums import RunCallFailure, ScriptLanguage, ToolEffect, ToolEnvironmentState, ToolKind, ToolLeaseKind, Visibility
from app.models.base import Base, shanghai_now
from app.models.tools.tool import RunTool, UserTool, UserToolVersion
from app.models.tools.tool_execution import ToolExecutionLease
from app.services.tools import script_sandbox, tool_environments
from app.services.tools.tool_resources import ToolStorageSettings, lock_resource_directory
from app.services.runs.run_call_failures import tool_exception_failure
from app.services.tools.script_sandbox import SandboxConfigurationError, SandboxExecutionError, ScriptEnvironment, ScriptSandboxLimits, run_script
from ypoint_cli import deploy

CURRENT = "sha256:" + "a" * 64
OLD = "sha256:" + "b" * 64
UNUSED = "sha256:" + "c" * 64


def test_script_packages_reuse_locked_content_directory(tmp_path: Path) -> None:
    """同内容并发调用共用目录，修改资源后使用新挂载，使用期间不能回收。"""
    storage = ToolStorageSettings.capture(get_config().model_copy(update={"SCRIPT_DEPENDENCY_STORAGE_DIR": str(tmp_path)}))
    source = "print(42)"
    files = {
        "scripts/demo.py": source.encode(),
        "references/input.txt": b"before",
    }

    async def exercise():
        """同时打开两个执行挂载并核对内容版本和使用锁。"""
        async with script_sandbox._script_mount("main.py", source, files, "scripts/demo.py", 30, storage) as (_, first):
            async with script_sandbox._script_mount("main.py", source, files, "scripts/demo.py", 30, storage) as (_, second):
                assert first == second and first.endswith(",dst=/app,readonly")
                parents = list(tmp_path.glob("package-*"))
                assert len(parents) == 1 and (parents[0] / "files/references/input.txt").read_bytes() == b"before"
                with pytest.raises(BlockingIOError), lock_resource_directory(parents[0]):
                    pytest.fail("正在使用的包目录不应获得回收锁")
        versions = {
            **files,
            "references/input.txt": b"after",
        }
        async with script_sandbox._script_mount("main.py", source, versions, "scripts/demo.py", 30, storage) as (_, third):
            assert third != first
            assert len(list(tmp_path.glob("package-*"))) == 2

    asyncio.run(exercise())


def reference_snapshot(**changes) -> str:
    """生成具备部署当前镜像引用的受控快照。"""
    values = {
        "version": 2,
        "unbound_details": [],
        "images": {
            CURRENT: ["deployment-config"],
            OLD: ["tool:1:v1"],
        },
        "unresolved": 0,
        "busy": False,
    }
    values.update(changes)
    return json.dumps(values)


@pytest.mark.parametrize("dry_run", [False, True])
def test_cleanup_preserves_referenced_versions_and_previews_without_mutation(monkeypatch: pytest.MonkeyPatch, dry_run: bool) -> None:
    """历史版本和当前镜像始终保留，只有显式执行才移除无引用标签。"""
    calls = []
    identities = {
        "sandbox:1": CURRENT,
        **{f"y-point-script-sandbox-pinned:{identifier[7:]}": identifier for identifier in (CURRENT, OLD, UNUSED)},
    }

    def execute(command, *, capture=False, root=None):
        """在真实预检逻辑外模拟 Docker 命令，不访问现有镜像。"""
        calls.append(command)
        if command[:3] == ["docker", "image", "inspect"]:
            return identities[command[3]]
        if command[:3] == ["docker", "image", "ls"]:
            return "\n".join(tag for tag in identities if tag != "sandbox:1")
        if command[-1] == "app.cli.sandbox_images":
            return reference_snapshot()
        return ""

    monkeypatch.setattr(deploy, "run", execute)
    deploy.prune_sandbox_images("sandbox:1", compose=["docker", "compose"], dry_run=dry_run)
    removals = [command for command in calls if command[:3] == ["docker", "image", "rm"]]
    assert removals == ([] if dry_run else [["docker", "image", "rm", f"y-point-script-sandbox-pinned:{UNUSED[7:]}"]])


@pytest.mark.parametrize(
    "snapshot",
    [
        "not-json",
        "[]",
        reference_snapshot(busy=True),
        reference_snapshot(unresolved=1),
        reference_snapshot(images={}),
        reference_snapshot(
            images={
                "invalid": ["deployment-config"],
            }
        ),
        reference_snapshot(
            images={
                CURRENT: ["injected\nreason"],
            }
        ),
        reference_snapshot(version=True),
        reference_snapshot(version=1),
        reference_snapshot(unbound_details=None),
        reference_snapshot(unbound_details=["invalid"]),
    ],
)
def test_cleanup_refuses_unknown_or_busy_references(monkeypatch: pytest.MonkeyPatch, snapshot: str) -> None:
    """快照缺失、损坏或仍有任务时，在枚举和删除镜像前停止。"""
    calls = []

    def execute(command, **kwargs):
        """模拟无法安全建立引用清单的部署。"""
        calls.append(command)
        return snapshot if command[-1] == "app.cli.sandbox_images" else ""

    monkeypatch.setattr(deploy, "run", execute)
    with pytest.raises(ValueError):
        deploy.prune_sandbox_images("sandbox:1", compose=["docker", "compose"])
    assert not any(command[:2] == ["docker", "image"] for command in calls)


def test_cleanup_stops_for_unreadable_other_deployment(monkeypatch: pytest.MonkeyPatch) -> None:
    """同 Docker 下停止或旧版部署不能读取引用时，禁止跨部署误删。"""
    calls = []

    def execute(command, **kwargs):
        """列出另一部署容器并模拟 exec 失败。"""
        calls.append(command)
        if command[:2] == ["docker", "ps"]:
            return "d" * 12
        if command[:2] == ["docker", "exec"]:
            raise subprocess.CalledProcessError(1, command)
        return reference_snapshot()

    monkeypatch.setattr(deploy, "run", execute)
    with pytest.raises(subprocess.CalledProcessError):
        deploy.prune_sandbox_images("sandbox:1", compose=["docker", "compose"])
    assert not any(command[:2] == ["docker", "image"] for command in calls)


def test_cleanup_rechecks_new_references_before_deletion(monkeypatch: pytest.MonkeyPatch) -> None:
    """预检后新增版本引用时，删除前再次核对并停止。"""
    calls = []
    snapshots = iter(
        [
            {},
            {
                UNUSED: ["tool:2:v1"],
            },
        ]
    )
    monkeypatch.setattr(deploy, "sandbox_image_references", lambda *args, **kwargs: next(snapshots))

    def execute(command, **kwargs):
        """提供一个原本未引用的历史镜像。"""
        calls.append(command)
        if command[:3] == ["docker", "image", "ls"]:
            return f"y-point-script-sandbox-pinned:{UNUSED[7:]}"
        return CURRENT if command[3] == "sandbox:1" else UNUSED

    monkeypatch.setattr(deploy, "run", execute)
    with pytest.raises(ValueError, match="新的镜像引用"):
        deploy.prune_sandbox_images("sandbox:1", compose=["docker", "compose"])
    assert not any(command[:3] == ["docker", "image", "rm"] for command in calls)


def test_dependency_free_versions_pin_once_and_never_follow_mutable_tag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """无依赖 Python/Bash 在显式试运行时固定镜像，换标签后继续使用原 ID。"""
    configured = [CURRENT]
    inspected = []

    async def docker_output(*args):
        """模拟可变镜像标签从当前镜像切换到下一镜像。"""
        inspected.append(args)
        return json.dumps(
            [
                {
                    "Id": configured[0],
                }
            ]
        ).encode()

    monkeypatch.setattr(tool_environments, "docker_output", docker_output)

    async def exercise() -> None:
        """用持久化版本验证固定、继承和历史未绑定版本的阻断。"""
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'pin.db'}")
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with sessions() as db:
                for index, language in enumerate((ScriptLanguage.PYTHON, ScriptLanguage.BASH), start=1):
                    version = UserToolVersion(
                        tool_id=index,
                        version=1,
                        content_hash="a" * 64,
                        input_schema={},
                        effect=ToolEffect.READ,
                        requires_approval=False,
                        requirements=[],
                        environment_state=ToolEnvironmentState.NOT_REQUIRED,
                        script_language=language,
                        source_code="",
                        verified=False,
                        status=1,
                        is_deleted=0,
                    )
                    db.add(version)
                    await db.commit()
                    with pytest.raises(SandboxConfigurationError, match="尚未固定"):
                        await tool_environments.require_script_environment(version)
                    configured[0] = CURRENT
                    await tool_environments.pin_script_image(db, version)
                    configured[0] = OLD
                    await tool_environments.pin_script_image(db, version)
                    environment = await tool_environments.require_script_environment(version)
                    assert environment.image == CURRENT and environment.site is None
                    assert inspected[-1] == ("image", "inspect", CURRENT)
                    assert version.verified is False
                    assert tool_environments.initial_environment_fields([], version)["environment_image"] == CURRENT
                    assert sum(args[:2] == ("image", "tag") for args in inspected) == index
                    stored = await db.scalar(select(UserToolVersion).where(UserToolVersion.id == version.id))
                    assert stored.environment_image == CURRENT
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_reference_inventory_keeps_deleted_historical_versions_and_detects_legacy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """保留有明确绑定的历史镜像，已被执行层阻断的无镜像旧版本仅展示提示。"""

    async def docker_output(*args):
        """返回部署当前配置的实际镜像 ID。"""
        return json.dumps(
            [
                {
                    "Id": UNUSED if "test-mcp@" in args[-1] else CURRENT,
                }
            ]
        ).encode()

    monkeypatch.setattr("app.cli.sandbox_images.docker_output", docker_output)
    monkeypatch.setattr(
        get_config(),
        "MCP_STDIO_PROFILES",
        {
            "audit": {
                "image": "test-mcp@sha256:" + "c" * 64,
            },
        },
    )

    async def exercise() -> None:
        """在独立数据库中核对历史引用，不接触业务数据库。"""
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'references.db'}")
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with sessions.begin() as db:
                db.add(
                    UserTool(id=1, owner_id=1, name="history", description="test", kind=ToolKind.SCRIPT, visibility=Visibility.PRIVATE, is_deleted=1, status=1)
                )
                for index, image in enumerate((OLD, None), start=1):
                    db.add(
                        UserToolVersion(
                            tool_id=1,
                            version=index,
                            content_hash="a" * 64,
                            input_schema={},
                            effect=ToolEffect.READ,
                            requires_approval=False,
                            verified=True,
                            requirements=[],
                            environment_image=image,
                            script_language=ScriptLanguage.PYTHON,
                            status=1,
                            is_deleted=0,
                        ),
                    )
            snapshot = await image_references(sessions)
            assert snapshot["images"][OLD] == ["tool:1:v1"]
            assert snapshot["unresolved"] == 0
            assert snapshot["unbound_details"] == ["tool:1:v2"]
            assert snapshot["busy"] is False
            assert snapshot["images"][UNUSED] == ["mcp-profile"]
            async with sessions.begin() as db:
                db.add(RunTool(run_id="archived-run", tool_id=999, tool_version=1, content_hash="a" * 64))
                db.add(
                    ToolExecutionLease(
                        token="active-test-lease",
                        kind=ToolLeaseKind.CALL,
                        owner_id=1,
                        expires_at=shanghai_now(naive=True) + timedelta(seconds=60),
                    ),
                )
            snapshot = await image_references(sessions)
            assert snapshot["unresolved"] == 1
            assert snapshot["unresolved_details"] == ["run-tool:1"]
            assert snapshot["busy"] is True
        finally:
            await engine.dispose()

    asyncio.run(exercise())


@pytest.fixture
def actual_sandbox_image() -> str:
    """只使用已有本机沙箱镜像，缺少 Docker 或镜像时跳过实际容器测试。"""
    if shutil.which("docker") is None:
        pytest.skip("需要本机 Docker")
    result = subprocess.run(
        ["docker", "image", "inspect", get_config().SCRIPT_SANDBOX_IMAGE, "--format", "{{.Id}}"],
        text=True,
        capture_output=True,
        timeout=10,
    )
    if result.returncode:
        pytest.skip("需要已构建的沙箱镜像")
    return result.stdout.strip()


def test_actual_container_permissions_resources_and_cleanup(actual_sandbox_image: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """真实检查非 root、只读、无 socket、文件描述符配额和执行后的容器回收。"""
    calls = []
    original = asyncio.create_subprocess_exec

    async def record(*args, **kwargs):
        """记录本次容器名称，仍运行真实 Docker 子进程。"""
        calls.append(args)
        return await original(*args, **kwargs)

    monkeypatch.setattr(script_sandbox.asyncio, "create_subprocess_exec", record)
    config = get_config().model_copy(
        update={
            "SCRIPT_SANDBOX_PIDS_LIMIT": 128,
            "SCRIPT_SANDBOX_MEMORY_MIB": 96,
            "SCRIPT_SANDBOX_CPUS": 0.5,
            "SCRIPT_SANDBOX_TMPFS_MIB": 32,
            "SCRIPT_SANDBOX_NOFILE_LIMIT": 128,
            "SCRIPT_SANDBOX_IMAGE": actual_sandbox_image,
            "SCRIPT_SANDBOX_STORAGE_DIR": str(tmp_path / "sandbox"),
            "SCRIPT_DEPENDENCY_STORAGE_DIR": str(tmp_path / "dependencies"),
        },
    )
    limits = ScriptSandboxLimits.capture(config)
    source = """import json, os, resource
try:
    open('/blocked-by-readonly', 'w').close()
    readonly = False
except OSError:
    readonly = True
print(json.dumps({'uid': os.getuid(), 'readonly': readonly,
                 'socket': os.path.exists('/var/run/docker.sock'),
                 'nofile': resource.getrlimit(resource.RLIMIT_NOFILE),
                 'privileges': 'NoNewPrivs:\\t1' in open('/proc/self/status').read()}))
"""
    result = json.loads(asyncio.run(run_script(ScriptLanguage.PYTHON, source, {}, 10, limits=limits)))
    assert result == {
        "uid": 65534,
        "readonly": True,
        "socket": False,
        "nofile": [128, 128],
        "privileges": True,
    }
    run = next(command for command in calls if command[:2] == ("docker", "run"))
    assert actual_sandbox_image in run
    assert "--memory=96m" in run and "--memory-swap=96m" in run
    assert "--pids-limit=128" in run and "--cpus=0.5" in run and "--tmpfs=/tmp:rw,nosuid,nodev,size=32m" in run
    assert run[run.index("--mount") + 1].startswith(f"type=bind,src={tmp_path / 'sandbox'}/run-")
    assert list((tmp_path / "sandbox").iterdir()) == []
    assert (tmp_path / "dependencies" / ".capacity.lock").is_file()
    name = run[run.index("--name") + 1]
    assert subprocess.run(["docker", "inspect", name], capture_output=True, timeout=10).returncode != 0


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("print('x' * 70000)", RunCallFailure.RESPONSE_LIMIT),
        ("print('not-json')", RunCallFailure.INVALID_OUTPUT),
        ("a = bytearray(512 * 1024 * 1024)", RunCallFailure.MEMORY_LIMIT),
    ],
)
def test_actual_output_and_memory_failures_have_safe_codes(actual_sandbox_image: str, source: str, expected: RunCallFailure) -> None:
    """实际触发输出超限、非法输出和 OOM，确认审计分类明确且不返回日志。"""
    with pytest.raises(SandboxExecutionError) as error:
        asyncio.run(run_script(ScriptLanguage.PYTHON, source, {}, 10, environment=ScriptEnvironment(actual_sandbox_image)))
    assert error.value.failure_code == expected
    assert tool_exception_failure(error.value) == expected


def test_actual_cancellation_removes_container_and_reader_tasks(actual_sandbox_image: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """在真实容器启动后取消执行，确认容器与标准输出读取任务均被回收。"""
    created = []
    original = asyncio.create_subprocess_exec

    async def record(*args, **kwargs):
        """记录独立测试容器，仍使用正式执行流程。"""
        if args[:2] == ("docker", "run"):
            created.append(args[args.index("--name") + 1])
        return await original(*args, **kwargs)

    monkeypatch.setattr(script_sandbox.asyncio, "create_subprocess_exec", record)

    async def exercise() -> None:
        """等待 Docker 确认启动后再取消，避免只覆盖取消排队协程。"""
        baseline = asyncio.all_tasks()
        task = asyncio.create_task(
            run_script(ScriptLanguage.PYTHON, "import time; time.sleep(60)", {}, 30, environment=ScriptEnvironment(actual_sandbox_image))
        )
        try:
            async with asyncio.timeout(10):
                while True:
                    if task.done():
                        await task
                        pytest.fail("脚本提前退出")
                    if created:
                        probe = await original(
                            "docker",
                            "inspect",
                            "--format",
                            "{{.State.Running}}",
                            created[0],
                            stdout=asyncio.subprocess.PIPE,
                            stderr=asyncio.subprocess.DEVNULL,
                        )
                        output, _ = await probe.communicate()
                        if probe.returncode == 0 and output.strip() == b"true":
                            break
                    await asyncio.sleep(0.1)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert not (asyncio.all_tasks() - baseline)

    asyncio.run(exercise())
    assert created
    assert subprocess.run(["docker", "inspect", created[0]], capture_output=True, timeout=10).returncode != 0


def test_legacy_verified_version_requires_new_version_instead_of_rewriting_history(monkeypatch: pytest.MonkeyPatch) -> None:
    """已验证却未固定镜像的旧版不能补写当前镜像，必须显式创建并验证新版。"""
    db = AsyncMock(spec=AsyncSession)
    docker = AsyncMock()
    monkeypatch.setattr(tool_environments, "docker_output", docker)
    legacy = UserToolVersion(requirements=[], environment_image=None, verified=True)
    with pytest.raises(SandboxConfigurationError, match="创建新版本"):
        asyncio.run(tool_environments.pin_script_image(db, legacy))
    docker.assert_not_awaited()
    db.execute.assert_not_awaited()
    db.commit.assert_not_awaited()


@pytest.mark.parametrize("language", [ScriptLanguage.PYTHON, ScriptLanguage.BASH])
def test_legacy_tool_prepares_new_version_without_rewriting_old_image(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: ScriptLanguage) -> None:
    """旧版无镜像绑定时允许准备新版，旧版验证与镜像记录保持原样。"""
    from app.api.v1.tools import retry_tool_environment
    from app.models.identity.admin import Admin
    from app.schemas.tools.tool import ToolEnvironmentRetryIn

    docker = AsyncMock()
    monkeypatch.setattr(tool_environments, "docker_output", docker)

    async def exercise() -> None:
        """运行真实版本准备处理器并核对两个版本的持久化结果。"""
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'legacy-rebase.db'}")
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with sessions() as db:
                tool = UserTool(
                    owner_id=1,
                    name="legacy_tool",
                    description="历史脚本",
                    kind=ToolKind.SCRIPT,
                    visibility=Visibility.PRIVATE,
                    enabled=True,
                    current_version=1,
                )
                db.add(tool)
                await db.flush()
                version = UserToolVersion(
                    tool_id=tool.id,
                    version=1,
                    content_hash="a" * 64,
                    input_schema={
                        "type": "object",
                    },
                    effect=ToolEffect.READ,
                    requires_approval=False,
                    verified=True,
                    requirements=[],
                    environment_state=ToolEnvironmentState.NOT_REQUIRED,
                    script_language=language,
                    source_code="print('{}')" if language == ScriptLanguage.PYTHON else "echo '{}'",
                )
                db.add(version)
                await db.commit()
                await retry_tool_environment(tool.id, ToolEnvironmentRetryIn(expected_version=1), Admin(id=1), db)
                await db.refresh(tool)
                await db.refresh(version)
                current = await db.scalar(select(UserToolVersion).where(UserToolVersion.tool_id == tool.id, UserToolVersion.version == 2))
                assert tool.current_version == 2 and tool.enabled is False
                assert current.verified is False and current.environment_image is None
                assert version.verified is True and version.environment_image is None
                docker.assert_not_awaited()
        finally:
            await engine.dispose()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "changes",
    [
        {
            "busy": True,
        },
        {
            "unresolved": 1,
            "unresolved_details": ["run-tool:1"],
        },
    ],
)
def test_preview_lists_images_even_when_cleanup_is_blocked(monkeypatch: pytest.MonkeyPatch, capsys, changes: dict) -> None:
    """预览在任务繁忙或版本引用缺失时仍列出镜像，并明确禁止删除。"""
    calls = []

    def execute(command, **kwargs):
        """提供一个未知是否可删除的旧镜像和完整快照。"""
        calls.append(command)
        if command[-1] == "app.cli.sandbox_images":
            return reference_snapshot(**changes)
        if command[:2] == ["docker", "ps"]:
            return ""
        if command[:3] == ["docker", "image", "ls"]:
            return f"y-point-script-sandbox-pinned:{UNUSED[7:]}"
        return CURRENT if command[3] == "sandbox:1" else UNUSED

    monkeypatch.setattr(deploy, "run", execute)
    deploy.prune_sandbox_images("sandbox:1", compose=["docker", "compose"], dry_run=True)
    output = capsys.readouterr().out
    assert f"y-point-script-sandbox-pinned:{UNUSED[7:]}" in output
    assert "清理受阻" in output
    assert "候选" not in output
    assert not any(command[:3] == ["docker", "image", "rm"] for command in calls)


def test_legacy_unbound_version_does_not_block_unreferenced_image_cleanup(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """不把已禁止执行的未绑定旧版本当作任意镜像引用，且不改写版本记录。"""
    calls = []

    def execute(command, **kwargs):
        """模拟用户报告的 tool:1:v1 与一枚真正无引用的旧标签。"""
        calls.append(command)
        if command[-1] == "app.cli.sandbox_images":
            return reference_snapshot(unbound_details=["tool:1:v1"])
        if command[:2] == ["docker", "ps"]:
            return ""
        if command[:3] == ["docker", "image", "ls"]:
            return f"y-point-script-sandbox-pinned:{UNUSED[7:]}"
        return CURRENT if command[3] == "sandbox:1" else UNUSED

    monkeypatch.setattr(deploy, "run", execute)
    deploy.prune_sandbox_images("sandbox:1", compose=["docker", "compose"])
    assert [command for command in calls if command[:3] == ["docker", "image", "rm"]] == [
        ["docker", "image", "rm", f"y-point-script-sandbox-pinned:{UNUSED[7:]}"],
    ]
    assert "tool:1:v1" in capsys.readouterr().out


def test_cleanup_rejects_older_execution_protocol_in_other_deployment(monkeypatch: pytest.MonkeyPatch) -> None:
    """当前部署升级后，另一旧执行器无法证明阻断旧版本时仍禁止清理。"""
    calls = []

    def execute(command, **kwargs):
        """当前部署返回新版快照，另一容器返回旧版快照。"""
        calls.append(command)
        if command[:2] == ["docker", "ps"]:
            return "d" * 12
        return reference_snapshot(version=1) if command[:2] == ["docker", "exec"] else reference_snapshot()

    monkeypatch.setattr(deploy, "run", execute)
    with pytest.raises(ValueError, match="版本不兼容"):
        deploy.prune_sandbox_images("sandbox:1", compose=["docker", "compose"])
    assert not any(command[:2] == ["docker", "image"] for command in calls)
