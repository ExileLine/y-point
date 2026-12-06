# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 17:28:06
# @Author  : yangyuexiong
# @File    : backup.py

"""为托管 Compose 部署创建同一停写窗口的备份，并恢复到独立项目。"""

import argparse
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from hashlib import file_digest
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
from uuid import uuid4

from ypoint_cli.deployment import compose_command, configured_https, read_private_values, update_private_values

ENV_FILES = ("compose.env", "application.env", "database.env", "redis.env")
PAYLOADS = ("database.dump", "redis.tar", "files.tar.gz")
COUNTS = r"""
SELECT format('SELECT %L, count(*) FROM %I.%I', schemaname || '.' || tablename, schemaname, tablename)
FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename
\gexec
"""


def docker(args: list[str], root: Path, **kwargs) -> subprocess.CompletedProcess:
    """运行本地 Docker，保留原退出状态。"""
    return subprocess.run(args, cwd=root, check=True, timeout=1800, **kwargs)


def container_sql(container: str, root: Path, sql: str) -> str:
    """通过容器环境中的账户执行 SQL，无需在宿主参数中传递凭据。"""
    command = 'exec psql -X -qAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
    result = docker(["docker", "exec", "-i", container, "sh", "-c", command], root, input=sql.encode(), stdout=subprocess.PIPE)
    return result.stdout.decode().strip()


def database_point(container: str, root: Path) -> dict:
    """记录业务表和检查点表行数及数据库迁移号，用于恢复核对。"""
    return dict(
        migration=container_sql(container, root, "SELECT version_num FROM alembic_version ORDER BY version_num;"),
        rows=dict(line.split("|", 1) for line in container_sql(container, root, COUNTS).splitlines()),
    )


def digest(path: Path) -> str:
    """读取备份文件的 SHA-256。"""
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def compose_ids(command: list[str], root: Path, *services: str, running: bool = False) -> list[str]:
    """返回指定服务容器 ID，必要时包含已停止实例。"""
    flags = ["--status", "running"] if running else ["--all"]
    result = docker([*command, "ps", *flags, "-q", *services], root, stdout=subprocess.PIPE)
    return result.stdout.decode().split()


def managed_paths(config: dict[str, str], directory: Path) -> dict[str, Path]:
    """读取 Compose 实际挂载位置，兼容历史目录和 TLS 配置。"""
    return {
        "compose.env": directory / "compose.env",
        "application.env": Path(config["YPOINT_APP_ENV"]),
        "database.env": Path(config["YPOINT_DB_ENV"]),
        "redis.env": Path(config["YPOINT_REDIS_ENV"]),
        "data": Path(config["YPOINT_DATA_DIR"]),
        "tls": Path(config["YPOINT_TLS_DIR"]),
    }


@contextmanager
def backup_lock(directory: Path):
    """同一部署的备份必须串行，避免较早完成的进程恢复写入。"""
    with (directory / ".backup.lock").open("a") as lock_file:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("该部署正在执行备份") from None
        yield


def create_backup(root: Path, directory: Path, environment: str, output: Path, *, sandbox: bool) -> None:
    """停止托管写入方后打包数据库、缓存、配置、文件和证书，并恢复原服务状态。"""
    command = compose_command(environment, directory, sandbox=sandbox, root=root)
    config = read_private_values(directory / "compose.env")
    paths = managed_paths(config, directory)
    if output == directory or output.is_relative_to(paths["data"].resolve()) or output.exists():
        raise ValueError("备份目标必须不存在，且应位于数据挂载目录以外")
    application = read_private_values(paths["application.env"])
    if (
        application.get("DB_BACKEND") != "postgresql"
        or application.get("POSTGRESQL_HOSTNAME") != "db"
        or application.get("CHECKPOINT_BACKEND") != "postgres"
        or "@" not in application.get("CHECKPOINT_POSTGRES_DSN", "")
        or application["CHECKPOINT_POSTGRES_DSN"].rsplit("@", 1)[-1].split("?", 1)[0]
        not in (f"db:5432/{application.get('POSTGRESQL_DATABASE')}", f"db/{application.get('POSTGRESQL_DATABASE')}")
        or application.get("REDIS_HOST") != "redis"
    ):
        raise ValueError("此命令支持 Compose 托管 PostgreSQL、同库检查点和 Redis")
    if "CREDENTIAL_ENCRYPTION_KEY" not in application:
        raise ValueError("应用配置缺少供应商加密密钥")
    for name in ENV_FILES:
        if not paths[name].is_file():
            raise ValueError(f"缺少私有配置 {name}")
    if not paths["data"].is_dir() or configured_https(config) and not all((paths["tls"] / f"tls.{suffix}").is_file() for suffix in ("crt", "key")):
        raise ValueError("缺少数据挂载目录或启用 HTTPS 所需的证书")
    db_ids = compose_ids(command, root, "db", running=True)
    redis_ids = compose_ids(command, root, "redis")
    if compose_ids(command, root, "migrate", running=True):
        raise ValueError("迁移容器仍在运行，请等迁移结束后备份")
    if len(db_ids) != 1 or len(redis_ids) != 1:
        raise ValueError("需要一个已运行的数据库容器和一个已创建的 Redis 容器")
    db_id, redis_id = db_ids[0], redis_ids[0]
    images = docker(["docker", "inspect", "-f", "{{.Config.Image}}", db_id, redis_id], root, stdout=subprocess.PIPE).stdout.decode().split()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".yp-backup-", dir=output.parent) as work_dir:
        work = Path(work_dir)
        with ExitStack() as resume:
            for service in ("api", "worker", "redis"):
                if compose_ids(command, root, service, running=True):
                    resume.callback(docker, [*command, "start", service], root, stdout=subprocess.DEVNULL)
                    docker([*command, "stop", service], root, stdout=subprocess.DEVNULL)
            point = datetime.now(UTC).isoformat()
            database = database_point(db_id, root)
            with (work / "database.dump").open("wb") as stream:
                dump = 'exec pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
                docker(["docker", "exec", db_id, "sh", "-c", dump], root, stdout=stream)
            with (work / "redis.tar").open("wb") as stream:
                docker(["docker", "run", "--rm", "--network", "none", "--volumes-from", f"{redis_id}:ro", images[1], "tar", "-C", "/data", "-cf", "-", "."],
                       root, stdout=stream)
            with tarfile.open(work / "files.tar.gz", "w:gz") as archive:
                for name in (*ENV_FILES, "data"):
                    archive.add(paths[name].resolve(), arcname=name)
                if configured_https(config):
                    archive.add(paths["tls"].resolve(), arcname="tls")
        manifest = dict(format=1, point=point, environment=environment, postgres_image=images[0], redis_image=images[1], database=database)
        manifest["sha256"] = {name: digest(work / name) for name in PAYLOADS}
        (work / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        # 使用原子目录建立占位，避免覆盖另一进程已开始的备份。
        output.mkdir(mode=0o700)
        for name in (*PAYLOADS, "manifest.json"):
            (work / name).chmod(0o600)
            (work / name).replace(output / name)
    print(f"备份完成 {point} · PostgreSQL {database['migration']} · {len(database['rows'])} 张表 · {output}")


def wait_ready(container: str, command: list[str], root: Path) -> None:
    """等待隔离数据库完成启动，超时后由调用方清理。"""
    for _ in range(60):
        result = subprocess.run(["docker", "exec", container, *command], cwd=root, capture_output=True, timeout=5)
        if result.returncode == 0:
            return
        time.sleep(1)
    raise RuntimeError(f"恢复目标启动超时：{container}")


def file_filter(member: tarfile.TarInfo, destination: str) -> tarfile.TarInfo:
    """校验归档路径，保留私有目录的访问权限。"""
    filtered = tarfile.data_filter(member, destination)
    if filtered.isdir():
        filtered = filtered.replace(mode=member.mode & 0o777)
    return filtered


def rewrite_paths(target: Path, project: str, manifest: dict) -> None:
    """将恢复项目的 Compose 与应用目录重定位到独立路径。"""
    config = read_private_values(target / "compose.env")
    source_data = config["YPOINT_DATA_DIR"]
    update_private_values(
        target / "compose.env",
        {
            "COMPOSE_PROJECT_NAME": project,
            "YPOINT_POSTGRES_IMAGE": f"'{manifest['postgres_image']}'",
            "YPOINT_REDIS_IMAGE": f"'{manifest['redis_image']}'",
            "YPOINT_APP_ENV": f"'{target / 'application.env'}'",
            "YPOINT_DB_ENV": f"'{target / 'database.env'}'",
            "YPOINT_REDIS_ENV": f"'{target / 'redis.env'}'",
            "YPOINT_DATA_DIR": f"'{target / 'data'}'",
            "YPOINT_TLS_DIR": f"'{target / 'tls'}'",
        },
    )
    application = target / "application.env"
    original = application.read_text(encoding="utf-8")
    application.write_text(original.replace(source_data + "/", str(target / "data") + "/"), encoding="utf-8")
    if os.getuid() == 0:
        uid, gid = int(config["YPOINT_UID"]), int(config["YPOINT_GID"])
        os.chown(target, uid, gid)
        for path in target.rglob("*"):
            os.chown(path, uid, gid, follow_symlinks=False)


def restore_backup(root: Path, source: Path, target: Path, project: str, *, verify: bool) -> None:
    """校验备份并恢复到新目录和新卷，按需比对实际数据库及 Redis。"""
    if target.exists() or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,54}", project) or any(char in str(target) for char in "\r\n'\"$"):
        raise ValueError("需要不存在的目标目录和独立的 Compose 项目名")
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("format") != 1 or any(digest(source / name) != manifest.get("sha256", {}).get(name) for name in PAYLOADS):
        raise ValueError("备份格式或 SHA-256 校验失败")
    volumes = {name: f"{project}_{name}" for name in ("postgres-data", "redis-data")}
    guard = f"{project}-restore-lock"
    docker(["docker", "create", "--name", guard, "--network", "none", manifest["postgres_image"], "true"], root, stdout=subprocess.DEVNULL)
    extracted = False
    created = []
    token = uuid4().hex[:10]
    database, redis = f"{project}-{token}-db", f"{project}-{token}-redis"
    complete = False
    try:
        existing = set(docker(["docker", "volume", "ls", "-q"], root, stdout=subprocess.PIPE).stdout.decode().split())
        if existing.intersection(volumes.values()):
            raise ValueError("目标项目已有数据卷，请使用新的项目名")
        target.mkdir(mode=0o700)
        extracted = True
        try:
            with tarfile.open(source / "files.tar.gz") as archive:
                archive.extractall(target, filter=file_filter)
        except tarfile.TarError as exc:
            raise ValueError("无法安全解包私有文件") from exc
        for name in ENV_FILES:
            (target / name).chmod(0o600)
        rewrite_paths(target, project, manifest)
        for name, volume in volumes.items():
            docker(["docker", "volume", "create", "--label", f"com.docker.compose.project={project}", "--label", f"com.docker.compose.volume={name}", volume],
                   root, stdout=subprocess.DEVNULL)
            created.append(volume)
        docker(["docker", "run", "-d", "--network", "none", "--name", database, "--env-file", str(target / "database.env"),
                "-v", f"{volumes['postgres-data']}:/var/lib/postgresql/data", manifest["postgres_image"]], root, stdout=subprocess.DEVNULL)
        wait_ready(database, ["sh", "-c", 'pg_isready -h 127.0.0.1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'], root)
        with (source / "database.dump").open("rb") as stream:
            restore = 'exec pg_restore --exit-on-error --single-transaction -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
            docker(["docker", "exec", "-i", database, "sh", "-c", restore], root, stdin=stream)
        with (source / "redis.tar").open("rb") as stream:
            docker(["docker", "run", "--rm", "-i", "--network", "none", "-v", f"{volumes['redis-data']}:/data",
                    manifest["redis_image"], "sh", "-c", "tar -C /data -xf - && chown -R redis:redis /data"], root, stdin=stream)
        if verify:
            docker(["docker", "run", "-d", "--network", "none", "--name", redis, "--user", "redis", "--env-file", str(target / "redis.env"),
                    "-v", f"{volumes['redis-data']}:/data", "-v", f"{root / 'deploy/redis-entrypoint.sh'}:/entrypoint.sh:ro",
                    manifest["redis_image"], "sh", "/entrypoint.sh"], root, stdout=subprocess.DEVNULL)
            wait_ready(redis, ["sh", "-c", 'test "$(redis-cli --raw ping)" = PONG'], root)
            if database_point(database, root) != manifest["database"]:
                raise RuntimeError("恢复库的迁移或行数与备份时点不一致")
        complete = True
    finally:
        for container in (redis, database):
            subprocess.run(["docker", "stop", "-t", "10", container], cwd=root, capture_output=True, timeout=30)
            subprocess.run(["docker", "rm", "-f", container], cwd=root, capture_output=True, timeout=30)
        if not complete:
            for volume in created:
                subprocess.run(["docker", "volume", "rm", volume], cwd=root, capture_output=True, timeout=30)
            if extracted:
                shutil.rmtree(target)
        subprocess.run(["docker", "rm", "-v", guard], cwd=root, capture_output=True, timeout=30)
    print(f"恢复完成 · {manifest['point']} · {target} · {project}")
    if verify:
        print(f"校验通过 · PostgreSQL {manifest['database']['migration']} · {len(manifest['database']['rows'])} 张表 · Redis PONG · 文件 SHA-256")


def main(command: str, argv: list[str], *, root: Path) -> None:
    """解析备份或恢复操作的私有路径与验证参数。"""
    parser = argparse.ArgumentParser(prog=f"yp {command}", description=__doc__)
    parser.add_argument("backup", type=Path, help="备份目录")
    if command == "backup":
        parser.add_argument("--directory", type=Path, help="源 Compose 私有目录，默认 .deployment/<environment>")
        parser.add_argument("--environment", default="local", choices=("local", "staging", "production"))
        parser.add_argument("--sandbox", action="store_true", help="源部署使用了沙箱 Compose 覆盖")
    else:
        parser.add_argument("--directory", type=Path, required=True, help="恢复到此前不存在的独立目录")
        parser.add_argument("--project-name", required=True, help="恢复用独立 Compose 项目名")
        parser.add_argument("--verify", action="store_true", help="启动隔离数据库与 Redis 并核对备份时点")
    args = parser.parse_args(argv)
    bundle = args.backup.expanduser().resolve()
    if command == "backup":
        source = (args.directory or root / ".deployment" / args.environment).expanduser().resolve()
        if not (source / "compose.env").is_file():
            raise ValueError("请先执行 yp init 生成本环境的私有部署配置")
        with backup_lock(source):
            create_backup(root, source, args.environment, bundle, sandbox=args.sandbox)
    else:
        restore_backup(root, bundle, args.directory.expanduser().resolve(), args.project_name, verify=args.verify)
