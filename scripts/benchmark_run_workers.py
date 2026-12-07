# -*- coding: utf-8 -*-
# @Time    : 2026-12-06 17:30:15
# @Author  : yangyuexiong
# @File    : benchmark_run_workers.py

"""在本机隔离 PostgreSQL 上压测多 API、Worker 和 SSE 观察者。"""

import asyncio
from contextlib import ExitStack
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
from statistics import quantiles
import subprocess
import sys
from threading import Barrier, Lock, Thread
from time import monotonic, sleep
from uuid import uuid4

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.enums import ModelCapability, ProviderKind, RunEventType, RunState
from app.core.password import hash_password
from app.models.identity.admin import Admin
from app.models.runs.agent_run_event import AgentRunEvent
from app.models.models.model_catalog import ModelCatalog
from app.models.models.provider_connection import ProviderConnection

ROOT = Path(__file__).resolve().parents[1]
RUN_COUNT = 16
OBSERVER_COUNT = 32
APIS = 2
WORKERS = 2
PASSWORD = "Local-Benchmark-Only-42"


class ModelServer(ThreadingHTTPServer):
    """模拟固定长度的流式输出，并确认有两台 Worker 的槽位同时工作。"""

    request_queue_size = 64

    def __init__(self):
        """批量调用全部进入上游后，再释放第一份数据。"""
        super().__init__(("127.0.0.1", 0), ModelHandler)
        self.barrier = Barrier(RUN_COUNT, timeout=20)
        self.lock = Lock()
        self.requests = 0
        self.active = 0
        self.peak = 0


class ModelHandler(BaseHTTPRequestHandler):
    """为每个聊天请求返回同样的流式响应。"""

    def log_message(self, *_):
        """压测只输出汇总信息。"""

    def do_POST(self):
        """等齐并发调用后分批写入正文和结束事件。"""
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        model = body["model"]
        completion_id = f"bench-{uuid4()}"
        with self.server.lock:
            self.server.requests += 1
            self.server.active += 1
            self.server.peak = max(self.server.peak, self.server.active)
        try:
            self.server.barrier.wait()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for index in range(12):
                delta = dict(role="assistant", content="基准 ") if index == 0 else dict(content="数据 ")
                chunk = dict(id=completion_id, object="chat.completion.chunk", created=1, model=model,
                             choices=[dict(index=0, delta=delta, finish_reason=None)])
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                self.wfile.flush()
                sleep(0.02)
            stop = dict(id=completion_id, object="chat.completion.chunk", created=1, model=model,
                        choices=[dict(index=0, delta={}, finish_reason="stop")])
            self.wfile.write(f"data: {json.dumps(stop)}\n\ndata: [DONE]\n\n".encode())
        finally:
            with self.server.lock:
                self.server.active -= 1


def start(command: list[str], env: dict, logs: Path, stack: ExitStack):
    """启动正式入口，异常时保留日志路径并停止子进程。"""
    with logs.open("wb") as stream:
        process = subprocess.Popen(command, env=env, cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT)
    stack.callback(stop, process)
    return process


def stop(process: subprocess.Popen) -> None:
    """等待正式子进程优雅关闭。"""
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def free_port() -> int:
    """找一个本地 API 监听端口。"""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def database_runtime(directory: Path, stack: ExitStack) -> tuple[str, dict]:
    """启动全新 PostgreSQL 16，应用迁移并生成隔离子进程配置。"""
    docker = partial(subprocess.run, cwd=ROOT, check=True, timeout=45)
    name = f"yp-benchmark-{uuid4().hex[:12]}"
    docker(["docker", "run", "--rm", "-d", "--name", name, "-p", "127.0.0.1::5432",
            "-e", f"POSTGRES_PASSWORD={PASSWORD}", "-e", "POSTGRES_DB=y_point", "postgres:16"], stdout=subprocess.DEVNULL)
    stack.callback(docker, ["docker", "rm", "-f", name], stdout=subprocess.DEVNULL)
    port = docker(["docker", "port", name, "5432/tcp"], capture_output=True, text=True).stdout.strip().rsplit(":", 1)[-1]
    for _ in range(60):
        ready = subprocess.run(["docker", "exec", name, "pg_isready", "-h", "127.0.0.1", "-U", "postgres", "-d", "y_point"],
                               capture_output=True, timeout=5)
        if ready.returncode == 0:
            break
        sleep(0.5)
    else:
        raise RuntimeError("隔离 PostgreSQL 启动超时")
    url = f"postgresql://postgres:{PASSWORD}@127.0.0.1:{port}/y_point"
    config_file = directory / "benchmark.env"
    config_file.write_text(f"SECRET_KEY={uuid4().hex}{uuid4().hex}\n")
    env = {
        **os.environ,
        "ENV_FILE": str(config_file),
        "FAST_API_ENV": "test",
        "ENV": "test",
        "DB_BACKEND": "postgresql",
        "POSTGRESQL_HOSTNAME": "127.0.0.1",
        "POSTGRESQL_PORT": port,
        "POSTGRESQL_USERNAME": "postgres",
        "POSTGRESQL_PASSWORD": PASSWORD,
        "POSTGRESQL_DATABASE": "y_point",
        "CHECKPOINT_BACKEND": "postgres",
        "CHECKPOINT_POSTGRES_DSN": url,
        "REDIS_ENABLED": "false",
        "ARTIFACT_STORAGE_DIR": str(directory / "files"),
        "WORKER_LOG_STDOUT": "true",
        "WORKER_HEALTH_FILE": "",
        "WORKER_RUN_CONCURRENCY": str(RUN_COUNT // WORKERS),
        "DEBUG": "false",
    }
    for command in (["upgrade", "head"], ["check"]):
        subprocess.run([sys.executable, "-m", "alembic", *command], env=env, cwd=ROOT, check=True, timeout=90)
    return url.replace("postgresql://", "postgresql+asyncpg://", 1), env


async def api_ready(client: httpx.AsyncClient, bases: list[str], processes: list, directory: Path) -> None:
    """等待所有 API 可访问，并在启动错误时给出诊断入口。"""
    async with asyncio.timeout(20):
        for base in bases:
            while True:
                if any(process.poll() is not None for process in processes):
                    raise RuntimeError(f"API 启动失败，见 {directory}")
                try:
                    if (await client.get(base + "/")).is_success:
                        break
                except httpx.ConnectError:
                    pass
                await asyncio.sleep(0.1)


async def seed(sessions, upstream: ModelServer) -> None:
    """建立单个本地模型、独立的压测用户及空业务库。"""
    async with sessions.begin() as db:
        db.add(Admin(id=1, username="benchmark", password=hash_password(PASSWORD), role="user"))
        db.add(ProviderConnection(id=1, name="benchmark", name_key="benchmark", kind=ProviderKind.OPENAI_COMPATIBLE,
                                  base_url=f"http://127.0.0.1:{upstream.server_port}/v1", creator_id=1))
        db.add(ModelCatalog(id=1, provider_id=1, external_id="benchmark-model", display_name="基准模型", creator_id=1,
                            capabilities=[ModelCapability.TEXT], verified_capabilities=[ModelCapability.TEXT], context_window=8192))


async def submit(client: httpx.AsyncClient, base: str, agent: str, headers: dict, number: int) -> str:
    """为独立会话入队，并从标准流响应头取得持久 Run ID。"""
    response = await client.post(base + agent + "/sessions", headers=headers, json=dict(title=f"压测 {number}"))
    response.raise_for_status()
    thread = response.json()["data"]["id"]
    body = dict(threadId=thread, runId=str(uuid4()), protocolVersion="1.0", messages=[dict(id=str(uuid4()), role="user", content="输出基准数据")])
    async with client.stream("POST", base + agent + "/ag-ui", json=body, headers=headers) as response:
        response.raise_for_status()
        return response.headers["X-Y-Point-Run-ID"]


async def observe(client: httpx.AsyncClient, base: str, run: str, headers: dict, ready: asyncio.Queue, start_time: list[float]) -> tuple:
    """采集观察流，核对每条连接结束事件、正文和有序游标。"""
    events, ids = [], []
    async with client.stream("GET", f"{base}/api/v1/runs/{run}/stream", headers=headers) as response:
        response.raise_for_status()
        await ready.put(run)
        async for line in response.aiter_lines():
            if line.startswith("id: "):
                ids.append(int(line.rsplit(":", 1)[-1]))
            elif line.startswith("data: "):
                event = json.loads(line[6:])
                if "type" in event:
                    events.append(event)
                if event.get("type") in ("RUN_FINISHED", "RUN_ERROR"):
                    break
    assert ids and ids == sorted(set(ids)), (run, ids)
    assert events[-1]["type"] == "RUN_FINISHED", (run, events[-1])
    assert any(event.get("type") == "TEXT_MESSAGE_CONTENT" for event in events), (run, events)
    return ids, [event["type"] for event in events], monotonic() - start_time[0]


async def benchmark(url: str, env: dict, directory: Path, stack: ExitStack, upstream: ModelServer) -> dict:
    """同时建立两副本的观察连接，并统计从放行 Worker 到 SSE 完成的耗时。"""
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine)
    try:
        await seed(sessions, upstream)
        ports = [free_port() for _ in range(APIS)]
        bases = [f"http://127.0.0.1:{port}" for port in ports]
        apis = [
            start([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
                  env, directory / f"api-{index}.log", stack)
            for index, port in enumerate(ports)
        ]
        async with httpx.AsyncClient(timeout=40, limits=httpx.Limits(max_connections=64), trust_env=False) as client:
            await api_ready(client, bases, apis, directory)
            login = await client.post(bases[0] + "/api/v1/auth/login", json=dict(identifier="benchmark", password=PASSWORD))
            login.raise_for_status()
            headers = dict(Authorization="Bearer " + login.json()["data"]["access_token"])
            created = await client.post(bases[0] + "/api/v1/agents", headers=headers, json=dict(name="并发基准", default_model_id=1))
            created.raise_for_status()
            agent = f"/api/v1/agents/{created.json()['data']['id']}"
            runs = [await submit(client, bases[index % APIS], agent, headers, index) for index in range(RUN_COUNT)]
            ready, start_time = asyncio.Queue(), [0.0]
            async with asyncio.timeout(45), asyncio.TaskGroup() as tasks:
                observers = [tasks.create_task(observe(client, base, run, headers, ready, start_time)) for run in runs for base in bases]
                for _ in range(OBSERVER_COUNT):
                    await ready.get()
                start_time[0] = monotonic()
                for index in range(WORKERS):
                    start([sys.executable, "-m", "app.cli.run_worker"], env, directory / f"worker-{index}.log", stack)
            latencies = []
            for index in range(0, OBSERVER_COUNT, APIS):
                first, second = (observer.result() for observer in observers[index:index + APIS])
                assert first[:2] == second[:2], (first, second)
                latencies.extend((first[2], second[2]))
        async with sessions() as db:
            claims = dict(
                (await db.execute(
                    select(AgentRunEvent.run_id, func.count())
                    .where(AgentRunEvent.event_type == RunEventType.STATE, AgentRunEvent.state == RunState.RUNNING)
                    .group_by(AgentRunEvent.run_id),
                )).all()
            )
        assert claims == dict.fromkeys(runs, 1), claims
        assert upstream.requests == RUN_COUNT and upstream.peak == RUN_COUNT, (upstream.requests, upstream.peak)
        p95 = round(quantiles(latencies, n=100, method="inclusive")[94], 3)
        assert p95 <= 15, p95
        return dict(postgresql=16, apis=APIS, workers=WORKERS, runs=RUN_COUNT, observers=OBSERVER_COUNT,
                    duplicate_claims=0, errors=0, peak_model_requests=upstream.peak, observer_p95_seconds=p95,
                    observer_max_seconds=round(max(latencies), 3))
    finally:
        await engine.dispose()


def main() -> None:
    """用指定日志目录保存压测证据并清理临时容器和进程。"""
    if len(sys.argv) != 2:
        raise SystemExit("用法：uv run python -m scripts.benchmark_run_workers /path/to/new-log-directory")
    directory = Path(sys.argv[1]).resolve()
    directory.mkdir(mode=0o700)
    with ExitStack() as stack:
        upstream = stack.enter_context(ModelServer())
        Thread(target=upstream.serve_forever, daemon=True).start()
        stack.callback(upstream.shutdown)
        url, env = database_runtime(directory, stack)
        result = asyncio.run(benchmark(url, env, directory, stack, upstream))
        output = json.dumps(result, ensure_ascii=False)
        (directory / "result.json").write_text(output + "\n")
        print(output)


if __name__ == "__main__":
    main()
