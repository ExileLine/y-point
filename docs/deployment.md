# Y-Point 部署与运维指南（Deployment Guide）

本文档说明 Y-Point 多 Agent 协同平台的**本地开发运行**与**Docker Compose 生产部署**步骤，涵盖 PostgreSQL、Redis、Nginx SSE 零缓冲代理、安全密钥生成及宿主机 Ollama 互通配置。

---

## 1. 本地开发模式（SQLite + 可选 Redis）

### 1.1 后端启动
```bash
# 1. 创建虚拟环境并安装依赖
uv sync

# 2. 准备本地开发环境配置（默认 SQLite）
cp .env.example .env.development

# 3. 执行数据库迁移
.venv/bin/alembic upgrade head

# 4. 启动 FastAPI（默认监听 127.0.0.1:8000）
.venv/bin/python local_run.py
```

### 1.2 前端启动
```bash
cd web
npm install
npm run dev
# 访问 http://localhost:5173（Vite 自动将 /api 代理到 http://127.0.0.1:8000）
```

> 默认开发种子账号（当 `DEV_SEED_ENABLED=True` 时自动幂等创建）：`admin` / `admin123`。

---

## 2. Docker Compose 生产部署（PostgreSQL + Redis + Nginx）

项目根目录已提供完整的生产容器编排文件：
- 后端镜像：[Dockerfile](../Dockerfile) + [scripts/docker_entrypoint.sh](../scripts/docker_entrypoint.sh)（启动时自动执行 `alembic upgrade head`）
- 前端镜像：[web/Dockerfile](../web/Dockerfile) + [web/nginx.conf](../web/nginx.conf)（多阶段构建 + AG-UI SSE 零缓冲反代）
- 编排文件：[docker-compose.yml](../docker-compose.yml) + [.env.docker.example](../.env.docker.example)

### 2.1 生成安全密钥并准备环境变量
```bash
cp .env.docker.example .env.docker

# 生成 SECRET_KEY（会话签名与通用密钥）
python3 -c 'import secrets; print(secrets.token_urlsafe(48))'

# 生成 CREDENTIAL_ENCRYPTION_KEY（Fernet 加密密钥，用于加密模型供应商与 MCP 凭据）
python3 -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
```

编辑 `.env.docker`，将上述两个密钥与强密码 `POSTGRESQL_PASSWORD` 填入对应字段。

### 2.2 一键构建与启动
```bash
docker compose --env-file .env.docker up -d --build
```

检查服务健康状态：
```bash
docker compose --env-file .env.docker ps
curl -fsS http://localhost:8080/api/v1/health
```

启动完成后访问：`http://localhost:8080`（默认端口可通过 `.env.docker` 中 `FRONTEND_PORT` 修改）。

### 2.3 首次登录后的安全加固建议
1. 登录默认管理员账号后，立即修改密码并将 `.env.docker` 中的 `DEV_SEED_ENABLED` 改为 `False`。
2. 生产环境保持 `DEBUG=False`、`DOCS_ENABLE=False`（关闭公网 Swagger 文档）。
3. 若前端挂载在 HTTPS 反向代理（如 Nginx / Caddy / Cloudflare）之后：
   - 设置 `AUTH_COOKIE_SECURE=True`；
   - 将 `ALLOW_ORIGINS` 配置为实际域名列表（例如 `["https://ypoint.example.com"]`）。
4. 程序化调用请前往平台左侧「**API Keys**」页面创建独立的 `yp_sk_` 密钥，避免在脚本或 CI 中硬编码管理员密码。

---

## 3. 容器内连接宿主机 Ollama（本地模型 / Embedding）

`docker-compose.yml` 已为 `backend` 服务注入 `extra_hosts: ["host.docker.internal:host-gateway"]`。

若宿主机运行了 Ollama（如 `embeddinggemma:latest` 或本地 LLM）：
1. 确保宿主机 Ollama 监听对外地址（默认仅监听 `127.0.0.1`）：
   ```bash
   OLLAMA_HOST=0.0.0.0:11434 ollama serve
   ```
2. 在 Y-Point「模型管理 → 模型供应商」中，将 `Base URL` 填写为：
   ```text
   http://host.docker.internal:11434/v1
   ```

---

## 4. 反向代理与 AG-UI SSE 零缓冲注意事项

Y-Point 的对话流式输出与断线重连依赖 `/api/v1/ag-ui/runs` 与 `/api/v1/runs/{run_uid}/events` 的 Server-Sent Events（SSE）。`web/nginx.conf` 已内置以下关键配置；若您在最外层还部署了额外的 Nginx / Ingress，请确保同步开启：

```nginx
location /api/ {
    proxy_http_version 1.1;
    proxy_set_header Connection "";
    proxy_buffering off;
    proxy_cache off;
    chunked_transfer_encoding on;
    proxy_read_timeout 600s;
    client_max_body_size 25m;
}
```

- `proxy_buffering off`：禁止代理缓冲响应块，保证思维链与正文逐 Token 实时抵达浏览器。
- `proxy_read_timeout 600s`：防止长推理、多 Agent 协同或等待人工审批期间连接被网关提前断开。
- `client_max_body_size 25m`：支持多模态附件与知识库文档上传。

---

## 5. 常用运维命令

### 5.1 手动执行或检查数据库迁移
```bash
# 查看当前迁移版本
docker compose --env-file .env.docker exec backend alembic current

# 手动升级到最新版本（容器启动默认 AUTO_MIGRATE=true 已自动执行）
docker compose --env-file .env.docker exec backend alembic upgrade head
```

### 5.2 PostgreSQL 数据备份与恢复
```bash
# 备份数据库
docker compose --env-file .env.docker exec -T postgres \
  pg_dump -U "${POSTGRESQL_USERNAME:-ypoint}" "${POSTGRESQL_DATABASE:-y_point}" \
  > "backup_$(date +%Y%m%d_%H%M%S).sql"

# 恢复数据库
cat backup_20261211_120000.sql | docker compose --env-file .env.docker exec -T postgres \
  psql -U "${POSTGRESQL_USERNAME:-ypoint}" -d "${POSTGRESQL_DATABASE:-y_point}"
```

### 5.3 查看实时日志与更新部署
```bash
# 查看后端实时日志
docker compose --env-file .env.docker logs -f backend

# 拉取代码后平滑重建发布
docker compose --env-file .env.docker up -d --build backend frontend
```

---

## 6. 生产进阶能力：pgvector 向量加速与 OpenSandbox 脚本沙箱

### 6.1 PostgreSQL `pgvector` 原生向量检索
- `docker-compose.yml` 已默认使用 `pgvector/pgvector:pg16` 镜像，无需手工编译插件。
- 当后端检测到数据库方言为 PostgreSQL 时，首次写入或检索知识库分块会自动幂等执行 `CREATE EXTENSION IF NOT EXISTS vector` 并为 `yp_kb_chunk` 补齐 `embedding_vec vector` 列，后续混合检索自动启用原生 `<=>` 余弦距离算子（检索结果中 `vector_engine="pgvector"`）。
- 本地开发使用 SQLite 时会自动透明降级为应用内余弦相似度计算（`vector_engine="python_cosine"`），无需额外配置。

### 6.2 OpenSandbox 生产级脚本沙箱（`.py` / `.sh` 自定义工具）
- 默认模式 `SCRIPT_SANDBOX_MODE=subprocess`：使用 6 层本地进程隔离（`-I` / `--noprofile --norc`、环境变量白名单剥离、临时目录、进程组超时强杀、POSIX `setrlimit` 内存与 CPU 限制、64 KB 输出截断），普通 `docker compose --env-file .env.docker up -d` 开箱即用，无需挂载 `docker.sock`。
- 生产强隔离模式 `SCRIPT_SANDBOX_MODE=opensandbox`：将用户自定义 `.py` / `.sh` 工具托管至独立的 [OpenSandbox](https://github.com/opensandbox-group/OpenSandbox) 容器/微虚机池中执行（`opensandbox` Python SDK 已内置于后端镜像）。
  - **方式 A：单机 Docker Compose 一键随编排启动（推荐单机生产）**
    1. 在 `.env.docker` 中配置强密钥并开启代理模式：
       ```env
       SCRIPT_SANDBOX_MODE=opensandbox
       OPENSANDBOX_DOMAIN=opensandbox:8080
       OPENSANDBOX_API_KEY=replace-with-strong-opensandbox-key
       OPENSANDBOX_USE_SERVER_PROXY=True
       OPENSANDBOX_DEFAULT_IMAGE=python:3.12-slim
       ```
    2. 预拉取默认运行镜像（同时包含 `python3` 与 `bash`）：
       ```bash
       docker pull python:3.12-slim
       ```
    3. 使用 `--profile opensandbox` 启动全套服务（自动随 `postgres` / `redis` / `backend` / `frontend` 一并拉起 `opensandbox` 控制面）：
       ```bash
       docker compose --profile opensandbox --env-file .env.docker up -d --build
       ```
  - **方式 B：独立沙箱宿主机 / Kubernetes 集群（推荐高安全多租户生产）**
    - 不加 `--profile opensandbox`，在独立节点或 K8s 集群（配合 gVisor / Kata Runtime）部署 `opensandbox-server`，然后在 `.env.docker` 中将 `OPENSANDBOX_DOMAIN` 与 `OPENSANDBOX_API_KEY` 指向外部控制面即可。
  - 无论全局模式如何，均可在平台「工具与 MCP」中为单个脚本工具覆盖指定 `sandbox_mode`（`subprocess` 或 `opensandbox`）与容器镜像。
