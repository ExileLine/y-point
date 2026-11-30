# -*- coding: utf-8 -*-
# @Time    : 2026-11-14 17:44:24
# @Author  : yangyuexiong
# @File    : deploy.py

"""一键完成 Docker 部署检查、初始化、构建和健康等待，复用统一配置模块的私有配置与环境选择。"""

import argparse
import json
import re
import shlex
import shutil
import subprocess
import sys
from ipaddress import IPv4Address
from pathlib import Path

from ypoint_cli import deployment

ROOT = Path(__file__).resolve().parents[1]


def run(command: list[str], *, capture: bool = False, root: Path = ROOT) -> str:
    """打印可复现命令并执行；配置 JSON 仅在内存读取，不把私有值输出到终端。"""
    print(f"$ {shlex.join(command)}", flush=True)
    completed = subprocess.run(command, cwd=root, check=True, text=True, capture_output=capture)
    return completed.stdout if capture else ""


def retain_sandbox_image(image: str, *, allow_missing: bool = False, root: Path = ROOT) -> None:
    """为沙箱镜像保存按内容 ID 命名的标签，避免更新可变标签后成为悬空镜像。"""
    try:
        identifier = run(["docker", "image", "inspect", image, "--format", "{{.Id}}"], capture=True, root=root).strip()
    except subprocess.CalledProcessError as error:
        if allow_missing and error.returncode == 1 and "No such image" in (error.stderr or ""):
            return
        raise
    if re.fullmatch(r"sha256:[a-f0-9]{64}", identifier) is None:
        raise SystemExit("Docker 未返回有效的沙箱镜像 ID，停止部署以免丢失历史镜像引用")
    run(["docker", "image", "tag", identifier, f"y-point-script-sandbox-pinned:{identifier.removeprefix('sha256:')}"], root=root)


def sandbox_image_references(compose: list[str], *, root: Path = ROOT, blockers: list[str] | None = None, report: bool = True) -> dict[str, list[str]]:
    """收集同 Docker 内部署引用；预览可收集阻止原因，实际清理必须完整通过核对。"""
    commands = [[*compose, "exec", "-T", "api", "python", "-m", "app.cli.sandbox_images"]]
    containers = set()
    for service in ("api", "worker"):
        listed = run(
            ["docker", "ps", "-a", "--filter", f"label=com.docker.compose.service={service}", "--format", "{{.ID}}"],
            capture=True,
            root=root,
        ).split()
        if any(re.fullmatch(r"[a-f0-9]{12,64}", identifier) is None for identifier in listed):
            raise ValueError("Docker 返回无效的部署容器 ID，停止清理")
        containers.update(listed)
    commands.extend(["docker", "exec", identifier, "python", "-m", "app.cli.sandbox_images"] for identifier in sorted(containers))
    protected = {}
    unbound = set()
    for command in commands:
        snapshot = json.loads(run(command, capture=True, root=root))
        if (
            not isinstance(snapshot, dict)
            or type(snapshot.get("version")) is not int
            or snapshot["version"] != 2
            or type(snapshot.get("busy")) is not bool
            or type(snapshot.get("unresolved")) is not int
            or snapshot["unresolved"] < 0
            or not isinstance(snapshot.get("images"), dict)
            or not snapshot["images"]
        ):
            raise ValueError("沙箱镜像引用快照无效或版本不兼容，请更新所有相关 API/worker 后重试，停止清理")
        legacy = snapshot.get("unbound_details")
        if not isinstance(legacy, list) or any(not isinstance(item, str) or not re.fullmatch(r"tool:[0-9]+:v[0-9]+", item) for item in legacy):
            raise ValueError("未绑定旧版本说明无效，停止清理")
        unbound.update(legacy)
        problems = []
        if snapshot["busy"]:
            problems.append("部署存在未结束任务或工具环境准备，请在空闲维护窗口重试")
        if snapshot["unresolved"]:
            details = snapshot.get("unresolved_details", [])
            if not isinstance(details, list) or any(not isinstance(item, str) or not re.fullmatch(r"run-tool:[0-9]+", item) for item in details):
                raise ValueError("历史镜像引用说明无效，停止清理")
            summary = "、".join(details[:20]) or "未提供版本明细"
            problems.append(f"存在缺失的 Run 版本引用（{summary}），无法确认镜像，停止清理")
        if problems:
            if blockers is None:
                raise ValueError("；".join(problems))
            blockers.extend(problems)
        for identifier, reasons in snapshot["images"].items():
            if re.fullmatch(r"sha256:[a-f0-9]{64}", identifier) is None or not isinstance(reasons, list) or not reasons:
                raise ValueError("沙箱镜像引用记录无效，停止清理")
            if any(not isinstance(reason, str) or not re.fullmatch(r"deployment-config|mcp-profile|tool:[0-9]+:v[0-9]+", reason) for reason in reasons):
                raise ValueError("沙箱镜像引用原因无效，停止清理")
            protected.setdefault(identifier, []).extend(reasons)
    if report and unbound:
        print(f"未绑定旧版本（已禁止执行）：{'、'.join(sorted(unbound))}。不阻止无引用镜像清理；需创建并试运行新版本后才能继续使用。", flush=True)
    return protected


def prune_sandbox_images(image: str, *, compose: list[str], dry_run: bool = False, root: Path = ROOT) -> None:
    """先预览并核对历史引用，仅移除未引用的受管标签；缺少数据库证据时拒绝删除。"""
    blockers = [] if dry_run else None
    protected = sandbox_image_references(compose, root=root, blockers=blockers)
    identifier = run(["docker", "image", "inspect", image, "--format", "{{.Id}}"], capture=True, root=root).strip()
    if re.fullmatch(r"sha256:[a-f0-9]{64}", identifier) is None:
        raise ValueError("Docker 未返回有效的当前沙箱镜像 ID，停止清理")
    references = run(
        ["docker", "image", "ls", "--filter", "reference=y-point-script-sandbox-pinned:*", "--format", "{{.Repository}}:{{.Tag}}"],
        capture=True,
        root=root,
    )
    obsolete = []
    for reference in sorted(set(references.splitlines())):
        if re.fullmatch(r"y-point-script-sandbox-pinned:[a-f0-9]{64}", reference) is None:
            continue
        actual = run(["docker", "image", "inspect", reference, "--format", "{{.Id}}"], capture=True, root=root).strip()
        if re.fullmatch(r"sha256:[a-f0-9]{64}", actual) is None:
            raise ValueError("Docker 未返回有效的历史沙箱镜像 ID，停止清理")
        if actual == identifier or actual in protected:
            reasons = sorted(set(protected.get(actual, ["deployment-config"])))
            print(f"保留 {reference}（{actual}）：{', '.join(reasons)}", flush=True)
        elif blockers:
            print(f"保留待核对 {reference}（{actual}）：引用核对未通过", flush=True)
        else:
            obsolete.append((reference, actual))
            print(f"候选 {reference}（{actual}）：未发现版本引用", flush=True)
    if blockers:
        print(f"预览：清理受阻，未删除镜像。原因：{'；'.join(sorted(set(blockers)))}", flush=True)
    else:
        print(f"{'预览' if dry_run else '清理'}：保留当前镜像及全部历史版本引用，可移除 {len(obsolete)} 个历史标签", flush=True)
    if dry_run:
        return
    for reference, expected in obsolete:
        # 每次删除前重新核对，避免长时间预检期间新增引用或标签移动。
        fresh = sandbox_image_references(compose, root=root, report=False)
        actual = run(["docker", "image", "inspect", reference, "--format", "{{.Id}}"], capture=True, root=root).strip()
        current = run(["docker", "image", "inspect", image, "--format", "{{.Id}}"], capture=True, root=root).strip()
        if actual != expected or current != identifier:
            raise ValueError("清理期间镜像标签发生变化，停止删除，请重新预览")
        if actual in fresh:
            raise ValueError("清理期间发现新的镜像引用，停止删除，请重新预览")
        run(["docker", "image", "rm", reference], root=root)


def positive_integer(value: str) -> int:
    """拒绝非正数等待时限，避免在初始化后才发现部署参数错误。"""
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("必须为正整数")
    return number


def main(argv: list[str] | None = None, *, root: Path = ROOT) -> None:
    """串行部署选定环境，失败即停并保留现场；管理员密码只通过交互终端输入。"""
    parser = argparse.ArgumentParser(prog="yp deploy", description=__doc__)
    parser.add_argument(
        "--environment",
        choices=("local", "staging", "production"),
        default="local",
        help="部署环境：local 本机、staging 预发布、production 生产；默认 local，分别保存配置",
    )
    parser.add_argument("--directory", type=Path, help="私有部署目录，默认项目内 .deployment/<environment>")
    parser.add_argument("--bind-ip", type=IPv4Address, help="宿主 IPv4 地址；新配置默认 127.0.0.1，服务器可指定内网 IP")
    parser.add_argument("--http-port", type=int, help="新配置默认 18080；显式传入会更新已保存的端口")
    parser.add_argument("--https-port", type=int, help="新配置默认 18443；显式传入会更新已保存的端口")
    protocol = parser.add_mutually_exclusive_group()
    protocol.add_argument("--http", dest="https", action="store_false", help="显式使用 HTTP，无需证书")
    protocol.add_argument("--https", dest="https", action="store_true", help="显式启用 HTTPS，local 可生成自签证书")
    parser.set_defaults(https=None)
    parser.add_argument("--tls-cert", type=Path, help="HTTPS 证书文件路径，需与 --tls-key 同时提供")
    parser.add_argument("--tls-key", type=Path, help="HTTPS 私钥文件路径，需与 --tls-cert 同时提供")
    parser.add_argument("--sandbox", action="store_true", help="显式启用受信任本机 Docker 脚本沙箱，构建镜像并在部署健康后默认清理无引用的历史标签")
    cleanup = parser.add_mutually_exclusive_group()
    cleanup.add_argument(
        "--prune-sandbox-images",
        action="store_true",
        help="需配合 --sandbox；显式要求清理，服务健康后删除未引用的 pinned 标签，清理失败返回非零退出码",
    )
    cleanup.add_argument(
        "--no-prune-sandbox-images",
        dest="prune_sandbox_images",
        action="store_false",
        help="需配合 --sandbox；关闭默认的部署后镜像清理，保留所有历史标签",
    )
    parser.set_defaults(prune_sandbox_images=None)
    parser.add_argument("--skip-build", action="store_true", help="复用已有镜像；跳过应用和沙箱镜像构建")
    parser.add_argument("--wait-timeout", type=positive_integer, default=180, help="健康等待秒数，默认 180")
    parser.add_argument("--create-admin", metavar="USERNAME", help="服务就绪后交互创建首位管理员；仅首次部署需要")
    args = parser.parse_args(argv)
    if args.prune_sandbox_images is not None and not args.sandbox:
        parser.error("--prune-sandbox-images / --no-prune-sandbox-images 必须与 --sandbox 一起使用")
    if args.create_admin and not sys.stdin.isatty():
        parser.error("--create-admin 需要交互终端输入密码；自动化部署请省略，启动后单独创建首位管理员")
    if sys.version_info < (3, 12):
        parser.error("部署入口需要 Python 3.12 或以上版本")
    if shutil.which("docker") is None:
        parser.error("未找到 docker，请先安装 Docker Engine/Desktop 与 Compose 插件")

    directory = (args.directory or root / ".deployment" / args.environment).expanduser().resolve()
    common = ["--environment", args.environment, "--directory", str(directory)]
    initialize = ["init", *common]
    if args.https is not None:
        initialize.append("--https" if args.https else "--http")
    for flag, value in (
        ("--bind-ip", args.bind_ip),
        ("--http-port", args.http_port),
        ("--https-port", args.https_port),
        ("--tls-cert", args.tls_cert.expanduser().resolve() if args.tls_cert else None),
        ("--tls-key", args.tls_key.expanduser().resolve() if args.tls_key else None),
    ):
        if value is not None:
            initialize.extend([flag, str(value)])

    def execute(command: list[str], *, capture: bool = False) -> str:
        return run(command, capture=capture, root=root)

    compose: list[str] = []

    should_prune = args.sandbox and args.prune_sandbox_images is not False
    if should_prune:
        print("沙箱部署成功后默认清理无引用的历史标签，保留当前镜像及历史版本引用；未通过核对时不删除。", flush=True)

    try:
        print("[1/5] 检查 Docker 与 Compose", flush=True)
        execute(["docker", "compose", "version", "--short"], capture=True)
        execute(["docker", "info", "--format", "{{.ServerVersion}}"], capture=True)
        print("[2/5] 初始化或复用私有部署配置", flush=True)
        deployment.main(initialize, root=root)
        compose = deployment.compose_command(args.environment, directory, sandbox=args.sandbox, root=root)
        # 配置输出含密码，必须 capture，不能直接打印或写到日志文件。
        config = json.loads(execute([*compose, "config", "--format", "json"], capture=True))
        print("[3/5] 准备运行镜像", flush=True)
        if args.sandbox:
            image = config["services"]["api"]["environment"]["SCRIPT_SANDBOX_IMAGE"]
            if not args.skip_build:
                retain_sandbox_image(image, allow_missing=True, root=root)
                execute(["docker", "build", "-f", str(root / "Dockerfile.sandbox"), "-t", image, str(root)])
            retain_sandbox_image(image, root=root)
        if not args.skip_build:
            execute([*compose, "build"])
        print("[4/5] 启动数据库、Redis、迁移、API、worker 和 Web，等待健康检查", flush=True)
        execute([*compose, "up", "-d", "--no-build", "--wait", "--wait-timeout", str(args.wait_timeout)])
        print("[5/5] 查看服务状态", flush=True)
        execute([*compose, "ps"])
    except subprocess.CalledProcessError as error:
        print(f"部署中止：命令退出码 {error.returncode}；已保留配置、数据和容器，便于修复后重新执行。", file=sys.stderr)
        print(f"查看日志：{shlex.join([*compose, 'logs', '--tail', '100', 'api', 'worker', 'web', 'db', 'redis'])}", file=sys.stderr)
        raise SystemExit(error.returncode) from error

    if should_prune:
        try:
            prune_sandbox_images(image, compose=compose, root=root)
        except (subprocess.CalledProcessError, ValueError, OSError) as error:
            if args.prune_sandbox_images:
                print("服务已部署，但历史沙箱镜像核对或清理失败；可能已有部分标签移除，请检查引用和 Docker 状态后重试。", file=sys.stderr)
                if isinstance(error, subprocess.CalledProcessError):
                    raise SystemExit(error.returncode) from error
                raise RuntimeError(str(error)) from error
            print(f"服务已部署，沙箱镜像自动清理未完成：{error}。可能已有部分标签移除，可用 yp sandbox-images 核对后重试。", file=sys.stderr)

    web = config["services"]["web"]
    https = web["environment"].get("YPOINT_HTTPS_ENABLED") == "true"
    target = 8443 if https else 8080
    port = next(port for port in web["ports"] if port["target"] == target)
    host = port.get("host_ip", "0.0.0.0")
    if host in {"0.0.0.0", "::"}:
        host = "<服务器IP>"
    elif ":" in host:
        host = f"[{host}]"
    print(f"\n部署完成。访问：{'https' if https else 'http'}://{host}:{port['published']}")
    print(f"私有配置与数据目录：{directory}")
    print(f"查看日志：{shlex.join([*compose, 'logs', '--follow', '--tail', '100'])}")
    admin = [*compose, "exec", "api", "python", "-m", "app.cli.create_admin", args.create_admin or "admin"]
    if args.create_admin:
        try:
            execute(admin)
        except subprocess.CalledProcessError as error:
            print("服务已部署，首位管理员未创建成功；已有管理员时无需再次创建。", file=sys.stderr)
            raise SystemExit(error.returncode) from error
    else:
        print(f"首次使用请交互创建管理员：{shlex.join(admin)}")


if __name__ == "__main__":
    main()
