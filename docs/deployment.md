# Y-Point Docker 部署架构与配置参考

首次部署和一键脚本操作见 **[部署手册](deployment-guide.md)**；本文说明文件职责、配置和设计边界。逐步学习提要见 [Docker 部署逐步讲解](deployment-walkthrough.md#部署文件与执行过程)。

本方案把前端 Nginx、API、worker、PostgreSQL、Redis 拆成独立服务，用同一套 Compose 在单机交付。前后端独立构建与升级，首次部署可以放在同一台机器；不把 Vite、API、worker 塞进一个容器。默认 PostgreSQL 16 同时保存业务表和独立的 LangGraph 检查点表，原始文件及工具目录单独持久化。当前向量后端为 exact，不要求安装 pgvector。默认部署启用 Redis 连接池并提供独立 Redis 服务；Run 队列、租约和 worker 心跳仍使用业务数据库，未改用 Redis/Celery，也不引入 supervisor。

本文说明 Docker 部署拓扑、配置、升级与运维边界。使用入口见[部署手册](deployment-guide.md)，设计资料见 [Docker 部署调研](deployment-research.md)。

## 数据库支持范围

| 后端 | 使用范围 | 调度和实时观察 |
| --- | --- | --- |
| PostgreSQL | 生产支持，Compose 默认使用 PostgreSQL 16 | Worker 对候选 Run 用 `FOR UPDATE SKIP LOCKED` 跳过其他事务已锁定的记录。事务提交后通过数据库通知唤醒 SSE 观察端，监听中断时定期补查。 |
| SQLite | 本地开发和单机回归 | 运行领取用条件更新处理竞争，同轮并行槽位为尽力限制。事件流从库中定期补查，跨进程写入受 SQLite 写锁串行化。 |
| MySQL | 兼容入口 | 事件流定期检查业务库。生产部署与多 Worker 容量验收以 PostgreSQL 为准。 |

例如，生产中一个 Worker 锁定队列首条 Run 时，第二个 Worker 可跳过该行并领取其他任务。SQLite 开发环境适合验证派发、取消和回放的功能链路。生产并发和唤醒延迟需要在 PostgreSQL 上测量。

## 命令入口

本文的部署、升级、日志和备份示例使用 `python3 -m ypoint_cli`，该入口只需 Python 标准库。使用 uv 的开发环境可将此前缀替换为 `uv run yp`；已执行 `uv sync --locked` 安装项目并激活虚拟环境时，可替换为 `yp`。`uv run` 可能先同步应用依赖。三种入口调用同一实现，操作时保留原有环境、目录、沙箱参数、`compose` 的 `--` 分隔符，以及备份命令末尾的重定向路径。

例如，以下命令等价，只选择一条查看 worker 日志；其他环境继续在 `compose` 后传入 `--environment production` 或 `--environment staging`：

```bash
python3 -m ypoint_cli compose --sandbox -- logs --follow --tail 100 worker
uv run yp compose --sandbox -- logs --follow --tail 100 worker
yp compose --sandbox -- logs --follow --tail 100 worker
```

首次部署、开发启动、初始化与部署检查的入口对照见 [统一命令行与项目配置](cli.md#安装与入口)。

## 文件与进程

| 文件 / 服务 | 职责 |
| --- | --- |
| 根 `Dockerfile` | Python 3.12，uv 锁定依赖，多阶段构建；带 Alembic、Docker CLI、PDFium 所需库、Tesseract 中英文语言包和中文字体。API 与 worker 共用该镜像。 |
| `web/Dockerfile` | Node 构建静态资源，再交给无 root 权限的 Nginx；运行时不包含 Node/npm/Vite。 |
| `docker-compose.yml` | db → migrate；Redis 独立通过认证健康检查，两者就绪后启动 API/worker，再启动 web。web 发布页面/API 网关端口；PostgreSQL 额外绑定宿主回环 `127.0.0.1:15432` → `5432`，API 和 Redis 不发布宿主端口。 |
| `docker-compose.sandbox.yml` | 显式启用本机 Docker socket，赋予 API 试运行和 worker 正式运行所需的管理权限。 |
| `docker-compose.https.yml` | 可选 HTTPS 监听、证书挂载及 HTTP 跳转；由持久化协议开关自动选择。 |
| `docker-compose.production.yml` | 正式环境资源起点，与同一拓扑和独立 production 私有配置组合。资源值必须按目标机器实测调整。 |
| `ypoint_cli/deploy.py` | 一键检查、初始化、构建、启动并等待健康；可交互创建首位管理员，内部复用 `ypoint_cli/deployment.py` 的配置与 Compose 解析。 |
| `ypoint_cli/deployment.py` | 生成私有配置、证书、独立密钥；选择环境并透传 Compose 命令，避免漏传配置文件。 |
| `deploy/entrypoint.sh` / `preflight.py` | 密钥、目录权限和启用时的沙箱前置检查，然后 `exec` 主进程。迁移不藏在每个 API 启动流程里。 |
| `deploy/redis-entrypoint.sh` | 使用 Redis 普通用户，把认证和 AOF 配置写入 tmpfs，再执行 Redis；口令不放入命令参数。 |
| `deploy/healthcheck.py` | API 检查业务健康协议；worker 核对本容器 UUID 对应的数据库心跳，不能由其他 worker 的心跳冒充健康。 |

每个常驻服务使用 Docker `init: true` 回收子进程，`restart: unless-stopped` 管理退出重启；API 直接运行一个 Uvicorn 进程，worker 使用原生 CLI。默认一个 API、一个 worker，不引入 supervisor/Gunicorn。将来按并发压测增加 API 容器，比再增加一层进程管理器更清楚。正常关闭提供 90 秒窗口；故障后仍沿用租约、检查点和副作用不自动重放的业务规则，不能承诺所有在途 Run 无损继续。

## 本机启动

完整功能的推荐命令见[项目快速开始](../README.md#快速开始)：首次使用 `python3 -m ypoint_cli deploy --sandbox --create-admin admin`，后续更新使用 `python3 -m ypoint_cli deploy --sandbox`。本节以下手动示例仅启动基础服务，不包含 Python/Bash Tool 与 Skill 受管脚本执行；需要脚本功能时，按[启用本机真实脚本沙箱](#启用本机真实脚本沙箱)构建镜像，并在后续 Compose 命令中始终携带 `--sandbox`。

需要 Docker Engine/Desktop、Compose v2.24+、Python 3.12；仅 local 自动生成 HTTPS 自签证书时需要 OpenSSL。镜像内 Docker CLI 使用 29 系列，其他引擎版本的 API 协商须单独核对。请给 Docker Desktop 预留构建磁盘及运行内存；默认上限约为 API 2 GiB、worker 2 GiB、PostgreSQL 1 GiB、Redis 512 MiB、Nginx 256 MiB，各容器按需使用而非预占全部内存。OCR/模型请求/依赖构建并发仍受应用层限制。

在项目根目录：

```bash
# 创建 .deployment/local，默认 HTTP；配置和数据均被 Git 与镜像构建排除。
python3 -m ypoint_cli init

# 基础 Web / API / worker / PostgreSQL / Redis 部署，不授予宿主 Docker 管理权限。
python3 -m ypoint_cli compose -- config --quiet
python3 -m ypoint_cli compose -- build
python3 -m ypoint_cli compose -- up -d --wait --wait-timeout 180
python3 -m ypoint_cli compose -- ps
```

新部署默认访问 `http://localhost:18080`，直接提供页面、API 和 SSE，不生成证书、不要求 OpenSSL，也不挂载证书目录。应用环境仍为 production。HTTP 部署显式配置 `STREAM_COOKIE_SECURE=False`，SSE 仍使用短期 HttpOnly、SameSite=Strict、Run 路径 Cookie。

可选 HTTPS：

```bash
python3 -m ypoint_cli init --https
python3 -m ypoint_cli compose -- up -d --wait
```

local 的 HTTPS 使用 30 天自签证书，访问 `https://localhost:18443`，HTTP 自动跳转；浏览器需要确认例外或在本机信任证书。HTTP 与 HTTPS 共用 `deploy/nginx/locations.conf`，页面路由、缓存、上传限制、SSE 无缓冲、请求 ID 和日志规则保持一致。镜像启动脚本按 `YPOINT_HTTPS_ENABLED` 选择 HTTP/HTTPS 模板。

Web 镜像为页面、静态资源和 API 统一发送 `nosniff`、`same-origin` Referrer-Policy 和仅报告模式的内容安全策略（CSP）。可在浏览器开发者工具中检查 CSP 提示。Nginx 自身提供 HTTPS 时同时发送有效期为一年的 HSTS。由外层网关终止 HTTPS 的部署在网关上配置 HSTS。

应用默认关闭调试模式、接口文档和跨域来源。生产环境启动时校验 `DEBUG=False` 和 `DOCS_ENABLE=False`。生产和预发布应通过私有配置显式提供独立的 JWT 签名密钥和数据库凭据。使用过旧仓库开发密钥的环境需要轮换密钥，用户随后重新登录。

首次创建管理员使用交互式密码，不将密码写入命令行或 Git：

```bash
python3 -m ypoint_cli compose -- exec api python -m app.cli.create_admin admin
```

本套部署默认全新数据库，不导入开发机的 `y_point.db`、现有用户、Agent、文件或供应商凭据。宿主模型服务地址也要改为容器能访问的地址；Docker Desktop 可使用 `host.docker.internal`，容器中的 `127.0.0.1` 指向容器自身。正式模型连接请登录后配置并重新验证。

停止并保留数据：

```bash
python3 -m ypoint_cli compose -- down
```

普通 `down` 保留 PostgreSQL、Redis 命名卷及 bind 数据。`down -v` 会删除命名卷中的数据库、检查点和 Redis 数据；删除 `.deployment/local` 会丢失文件和加密密钥，都不能当成普通停止操作。

## 启用本机真实脚本沙箱

`docker-compose.sandbox.yml` 将 Docker socket 单独挂载到 Worker。API 将脚本试运行排入数据库，Worker 完成固定版本验证。沙箱模式下受管 MCP stdio 的工具发现也由 Worker 执行，管理 API 等待其结果。部署预检在 Worker 内核对 Docker 与沙箱镜像。启用方式：

```bash
docker build -f Dockerfile.sandbox -t y-point-script-sandbox:1 .
python3 -m ypoint_cli compose --sandbox -- config --quiet
python3 -m ypoint_cli compose --sandbox -- up -d --wait --wait-timeout 180
```

一键部署默认在重建沙箱镜像前，会将现存镜像保留为 `y-point-script-sandbox-pinned:<镜像ID的64位摘要>`，构建完成后同样保留新镜像；`--skip-build` 也会保留当前镜像。依赖准备任务会为所用镜像添加相同的内容标签。历史 Tool 版本固定实际镜像 ID，不能仅备份可变的 `y-point-script-sandbox:1` 标签，也不要删除仍被版本引用的内容标签。标签不能防止强制删除或清理所有未使用镜像；完整备份仍需交付所需镜像。固定镜像已缺失时的恢复与新版本重建步骤见[Tool 管理与沙箱](tools.md#tool-管理与沙箱)。

`deploy --sandbox` 默认在服务健康后回收无引用的受管历史标签；当前镜像、MCP stdio profile 镜像和所有明确的历史版本引用继续保留。引用查询失败、存在未结束任务或无法确认其他 Compose 部署时停止删除，自动清理失败只提示，部署仍成功。`--prune-sandbox-images` 显式要求清理，清理失败返回非零退出码；`--no-prune-sandbox-images` 关闭自动清理。也可用 `python3 -m ypoint_cli sandbox-images` 单独预览，确认后追加 `--apply`；`uv run yp` / `yp` 支持相同参数。未绑定镜像且已禁止执行的旧版本仅提示，不阻止回收。参数与发现范围见 [沙箱镜像清理](cli.md#沙箱镜像引用预览与清理)。

启用后持续使用同一个 `--sandbox` 参数，包括查看、更新、停止部署。沙箱源文件、依赖环境和受信任下载代理脚本使用 `.deployment/local/data` 下的绝对路径，API、worker 和宿主 Docker 以同一路径访问；初始化脚本将代理源码原子复制到 `data/runtime/package_proxy.py`。不要随意把 bind 目录改成容器内不同路径，也不要把这一方案直接用于远程 daemon。移动部署数据目录或更换主机需要停机迁移，并核对数据库中持久化的依赖路径。

Linux socket 的 GID 与运行用户不同时，初始化可传 `--docker-gid <gid>`；Docker Desktop 通常使用容器内 GID 0。若权限失败，检查 socket 在容器中的实际 GID，再修改私有 `compose.env` 的 `YPOINT_DOCKER_GID` 并重建 worker。应用无需改成 root。

**权限边界：**socket 访问能管理整个宿主 Docker，挂成只读、降低容器用户权限或限制自身 Linux capabilities 都不能把 Docker API 变成只读接口。该覆盖文件适用于用户控制的本机模拟环境；正式多租户/公网执行应先采用专用执行主机或专用 Docker 引擎及相应鉴权隔离。当前项目没有独立的远程沙箱管理服务，不能用增加一个普通 socket proxy 就宣称完成了强隔离。

用户脚本容器沿用禁网、只读根、无 capabilities、非 root、资源上限与超时，不挂载 socket。脚本、依赖准备及受信任下载代理容器显式使用 `--log-driver=none`；有界输出仍通过 attach 管道交给既有业务审计，避免临时容器另写无界 daemon 日志。没有启用覆盖配置时，聊天、知识库等不依赖 Docker 的能力仍可使用；脚本试运行/依赖准备/正式执行不可用，资源核对可能报告 Docker 不可达。

## 环境与配置

以下环境、协议和 Redis 专题示例沿用基础配置，命令本身不启用脚本沙箱。已使用脚本功能的部署应在每条 Compose 命令的 `--` 分隔符前继续带 `--sandbox`；首次启用还需先构建沙箱镜像，完整操作见[部署手册](deployment-guide.md)。

每个环境独立生成 `.deployment/<environment>/compose.env`、`application.env`、`database.env`、`redis.env` 和 `data/`，仅 HTTPS 创建 `tls/`，Compose 项目名、PostgreSQL 卷和 Redis 卷也随之隔离。每份环境使用独立的 JWT、供应商 Fernet 加密密钥、数据库密码和 Redis 密码。所有私有文件默认 0600、目录 0700，并通过运行 UID/GID 访问。

local 的应用配置仍为 `production`，关闭 DEBUG、SQL echo 和接口文档；staging 使用 `staging`。协议与环境独立，新部署都默认 HTTP。内网生产首次部署不需要域名或证书：

```bash
python3 -m ypoint_cli init --environment production --http --bind-ip 0.0.0.0 --http-port 80
# 也可将 --bind-ip 换成服务器实际内网 IP。
python3 -m ypoint_cli compose --environment production -- config --quiet
python3 -m ypoint_cli compose --environment production -- build
python3 -m ypoint_cli compose --environment production -- up -d --wait
```

生产 HTTPS 显式开启，并提供证书和私钥；兼容旧命令，成对提供证书也会启用 HTTPS：

```bash
python3 -m ypoint_cli init --environment production --https --bind-ip 0.0.0.0 \
  --tls-cert /absolute/path/fullchain.pem --tls-key /absolute/path/privkey.pem \
  --http-port 80 --https-port 443
python3 -m ypoint_cli compose --environment production -- config --quiet
python3 -m ypoint_cli compose --environment production -- build
python3 -m ypoint_cli compose --environment production -- up -d --wait
```

默认监听为 `127.0.0.1`。需要其他内网机器或公网访问时，在该环境的 `compose.env` 设置 `YPOINT_BIND_IP` 为服务器网卡 IP 或 `0.0.0.0`，并按实际访问范围放行 HTTP/HTTPS 端口。HTTPS 证书更新后重建 web；重新传证书执行 init 可以复制新证书。当前 Nginx 覆盖来路的 X-Forwarded-For 与请求 ID，API 不发布宿主端口；外层 HTTPS 网关需要另行统一真实客户端 IP 和协议的可信代理链，不能直接透传任意外来代理头。

`compose.env` 供 Compose 插值；`application.env`、`database.env`、`redis.env` 分别用于应用、PostgreSQL 和 Redis 运行配置。Redis 容器只接收自己的凭据，不接收 JWT、数据库或供应商密钥。容器只读挂载应用 env；镜像不包含 `.env.production`、本机密钥或数据。`docker compose config` 的完整输出会展开秘密，日常使用 `config --quiet`。协议写入 `YPOINT_HTTPS_ENABLED='true'/'false'`，compose 命令自动选择 HTTPS 覆盖文件，无需每次重复传协议参数。建议通过 init 切换，使 Nginx 和 SSE Cookie 同步；HTTPS 终止在外部网关时，可按浏览器实际使用协议单独设置 `application.env` 的 `STREAM_COOKIE_SECURE`，重复无协议参数的 init 保留该显式值。

已有部署切换协议（以下示例为 local，生产环境在每条命令加 `--environment production`）：

```bash
# 更新代码后先构建镜像；启用脚本沙箱的部署在所有 compose 命令继续带 --sandbox。
python3 -m ypoint_cli compose -- build
python3 -m ypoint_cli init --http
python3 -m ypoint_cli compose -- up -d --wait
```

切回 HTTPS 使用 `init --https`；local 可生成自签证书，其他环境复用已有证书或提供新证书。切换保留数据库密码、JWT/供应商加密密钥、数据路径、镜像名及已有证书，HTTP 即使证书缺失也可初始化。切换后浏览器如仍保留旧 Secure 票据，可清理该站点 Cookie 后重新登录。未记录协议开关的旧版部署默认继续 HTTPS，重复 init 不会静默切换协议；缺损配置必须恢复完整原配置，不自动生成新密钥。

前端在普通内网 HTTP 来源使用 `crypto.getRandomValues()` 兼容 UUID，并对不可用的异步剪贴板提供用户点击复制回退。`STREAM_COOKIE_SECURE` 未配置时，原生应用继续按 development/test 为 False、production/staging 为 True 的默认策略运行。

init 可通过 `--bind-ip` / `--http-port` / `--https-port` 设置或更新监听参数，省略时保留已有值；仅支持 IPv4 监听参数。

CPU/内存、监听端口、镜像名、日志阈值通过 `compose.env` 的 `YPOINT_*` 参数配置；业务预算与模型限额在 `application.env` 配置。正式发布可通过 Dockerfile 的镜像构建参数与 Compose 镜像变量固定 digest/发布标签；仓库当前固定主要版本起点，尚未建立发布制品签名或镜像漏洞扫描流水线，不将 tag 视为不可变制品。

## Redis 连接、持久化与容量

默认镜像为 `redis:7.4-alpine`，可用 `YPOINT_REDIS_IMAGE` 指定标签或 digest。服务仅在 Compose 网络监听 6379，不映射宿主端口。应用使用 `REDIS_ENABLED=True`、`REDIS_HOST=redis`、`REDIS_PORT=6379`、`REDIS_DB=0`，密码由初始化随机生成，与 PostgreSQL 密码独立。

Redis 为显式声明 `cache_ttl_seconds` 的私有脚本、Skill 脚本和 MCP 只读工具提供可选的结果缓存。同轮缓存仍可复用，跨轮缓存不可用时按正常规则执行工具。Run 领取、租约、心跳和工作区预算使用业务数据库，生产环境的事件流由 PostgreSQL 提交通知唤醒。

应用密码保存在 `application.env` 的 `REDIS_PWD`，Redis 使用独立 `redis.env` 中的 `REDISCLI_AUTH`；两者必须一致。文件权限为 0600，不提交到 Git。启动脚本以普通 `redis` 用户生成 `/tmp/y-point-redis.conf`，配置位于 tmpfs，不把密码拼到进程参数。Redis 使用 `redis-cli` 自动读取认证环境变量，健康检查只有返回 `PONG` 才算通过。API/worker 同时等待数据库迁移成功和 Redis 健康；Redis 不是 Run 队列或检查点的存储后端。

| 参数 | local / staging 默认 | production 默认 | 用途 |
| --- | --- | --- | --- |
| `YPOINT_REDIS_IMAGE` | `redis:7.4-alpine` | 同左 | Redis 镜像。 |
| `YPOINT_REDIS_MEMORY` | `512m` | `1g` | 容器内存上限。 |
| `YPOINT_REDIS_MAXMEMORY` | `256mb` | `512mb` | Redis 数据内存阈值，需为客户端缓冲、AOF 及重写留空间。 |
| `YPOINT_REDIS_CPUS` | `1.0` | `1.0` | 容器 CPU 时间上限。 |

这些 `YPOINT_*` 参数在本环境 `compose.env` 中修改，重建容器后生效。`maxmemory-policy=noeviction` 避免自动逐出业务键，超过内存阈值时可能拒绝写入；应监控容量，而非把容器硬上限直接作为数据内存阈值。

`redis-data` 命名卷保存 `/data` 下的 AOF，`appendfsync everysec` 按秒同步，异常断电仍可能丢失最近约一秒的数据，不等于强同步或备份。AOF 重写和数据增长仍需要额外磁盘，内存上限与日志轮转都不限制整个卷的磁盘占用。停止 Redis 后备份该卷，或采用经过恢复验证的在线备份方案；不要直接复制正在改写的 AOF 作为一致性备份。

旧部署升级时先备份并重新执行 `init`，或运行一键脚本。旧版没有 Redis 参数且显式关闭 Redis 的三文件部署会补齐 `redis.env`、连接参数和 Compose 路径，保留原数据库、JWT、供应商密钥及协议；已有外部 `REDIS_HOST` 配置保持原样，内置 Redis 容器仍会启动。已托管的 `redis.env` 丢失、密码为空或内置连接密码不匹配时，初始化会报错，必须恢复同一套凭据，不会自动轮换。初始化本身不重启当前服务。

```bash
# 示例为 production；本机省略 --environment production。
python3 -m ypoint_cli init --environment production
python3 -m ypoint_cli compose --environment production -- config --quiet
python3 -m ypoint_cli compose --environment production -- up -d --wait --wait-timeout 180
python3 -m ypoint_cli compose --environment production -- exec -T redis redis-cli ping
```

最后一条应返回 `PONG`，无需手动输入密码。已有脚本沙箱部署继续给每条 Compose 命令加 `--sandbox`。原生开发仍可通过 `REDIS_ENABLED=False` 关闭 Redis；这不改变默认 Docker 拓扑。

## 前后端一起与分开部署

首次建议同机独立容器：Nginx 托管静态资源并把 `/api/` 代理到 API，浏览器同源，避免额外 CORS 和跨站 Cookie 配置。Nginx 提供 SPA 回退、静态资源缓存、110 MiB 请求体上限和可选 HTTPS；单文件大小和附件数量仍由服务端强制检查。

代理不缓冲 SSE，读取超时为 3600 秒，并逐跳保留请求 ID。容器 IP 改变时通过 Docker DNS 重新解析 API。快照、事件去重、最终消息与票据恢复仍由应用处理，代理超时不是业务 Run 的总超时。

前后端镜像可独立构建：

```bash
python3 -m ypoint_cli compose -- build api
python3 -m ypoint_cli compose -- build web
# 只启动后端及其必要依赖；不启动 Web。
python3 -m ypoint_cli compose -- up -d api worker
```

跨主机部署需额外提供 API 的受限网络入口、前端网关 upstream 配置和可信代理策略；当前仓库默认内部 upstream 为 `api:8000`，不把同一主机的 Compose 网络当成跨主机服务发现。文件/依赖目录和 Docker 引擎的同路径要求也需重新设计。可在明确目标部署形态后增加该覆盖配置，首次不引入 Kubernetes、跨主机共享盘或分布式调度。

## 日志、追踪与磁盘

| 数据 | 保存与查询 | 容量与保留 |
| --- | --- | --- |
| Nginx 访问日志 | JSON stdout，包含时间、请求 ID、路径、状态、耗时；不记录 query、Cookie、Authorization 或请求体。 | Docker `local` 驱动轮转。 |
| API 日志 | 既有脱敏请求日志，包含同一 `rid`；关闭 Uvicorn 重复访问日志。Nginx 在 API 响应返回 `X-Request-ID`。 | Docker `local` 驱动轮转，不另写应用日志副本。 |
| worker 日志与子进程标准流 | `WORKER_LOG_STDOUT=True`，含现有 Run ID/故障码；本地 `uv run yp dev`（或激活环境后的 `yp dev`、`make dev`）默认仍写原容量受控日志文件。 | Docker `local` 驱动轮转；不产生容器内 `.logs/worker.log`。 |
| PostgreSQL 日志 | stderr，不启用数据库内部 logging collector，不开启 SQL 全语句日志。 | Docker `local` 驱动轮转。 |
| Redis 日志 | stdout，仅服务启动、持久化与故障等运行信息；不启用 MONITOR 或命令明细日志。 | Docker `local` 驱动轮转。 |
| 业务审计 | 认证/资源操作、Run 事件、模型调用、ToolInvocation 与知识检索记录保存在 PostgreSQL；请求 ID用于 HTTP 排查，Run ID用于执行链追踪。 | 随数据库备份和业务保留策略管理；不能用容器日志代替业务审计，也未宣称实现统一 request_id 到每张审计表的关联。 |

在私有应用配置设置 `LOG_FORMAT=json` 并重启 API 和 Worker，即可按行采集应用 JSON 日志。API 请求完成日志的 `record.extra` 含 `service`、`request_id`、`http_method`、`http_path`、`http_status` 和 `duration_ms`。Worker 的执行日志含 `run_id` 和首次提交的 `request_id`，执行结束时另记 `run_state`。默认 `LOG_FORMAT=text`，可按 `rid=` 查找关联日志。Uvicorn 启动、SQLAlchemy 和子进程的独立日志沿用各自格式。

客户端可传 1～64 个 ASCII 字符的 `X-Request-ID`。首字符为字母或数字，其余字符可使用字母、数字以及 `.`、`_`、`:`、`-`。API 优先采用有效的 `X-Request-ID`，其次采用有效的 `X-Log-UUID`，最后生成新值，并在响应头回传。幂等重试的 HTTP 日志使用该次请求的 ID，原 Run 继续关联首次提交。Run 保存首次提交时的请求 ID，较早的历史 Run 可能为空。

每容器默认 `max-size=20m`、`max-file=5`、压缩开启，按日志量约保留 100 MiB 的消息，而非保证保留固定天数或提供整个磁盘硬配额。修改阈值需重建容器；应用自行写其他文件不受该驱动约束。删除或重建容器后，旧容器日志不保证保留；正式跨发布追踪需先接入日志采集/远端聚合，临时诊断可在维护前导出所需范围日志到受限备份位置。Nginx 错误日志保留代理诊断，可能包含请求行；不要把凭据放进 URL。

```bash
python3 -m ypoint_cli compose -- logs --since 15m --timestamps api worker web
python3 -m ypoint_cli compose -- logs --follow --tail 100 worker
python3 -m ypoint_cli compose -- ps
python3 -m ypoint_cli compose -- stats --no-stream
# 主机和 Docker 数据空间需同时检查；Desktop 的数据盘是 VM 内磁盘。
df -h .deployment/local/data
du -sh .deployment/local/data
docker system df
```

排查顺序：从浏览器响应 `X-Request-ID` 找 Nginx/API 同一次请求，再由响应里的 `run_id` 查 worker、Run 详情/调用记录和业务审计。不要为了排查直接打印模型提示词、工具参数、原文件、Bearer 或供应商 Key。Docker 日志归 Docker 管理，不手工截断其内部文件。

文件、数据库、检查点、Redis AOF、工具依赖缓存、镜像与构建缓存仍会增长。项目已有文件配额及工具存储预算/最小剩余空间检查，但没有整个宿主磁盘的硬配额或自动扩容。本机使用 `df`、`du`、`docker system df` 检查；目标环境需接入磁盘 80%/90%、最小剩余空间、服务 unhealthy、worker 失联和失败率告警，并明确数据库/事件保留周期。Compose 的 unhealthy 不会自动触发退出重启策略；不要用无差别自动重启掩盖数据库、磁盘或工具副作用问题。不执行全局 `docker system prune`，也不删除仍被业务版本引用的依赖目录。

## 迁移、升级、备份与恢复

业务结构由 Alembic 管理，四张 LangGraph 检查点自管表不参与业务自动迁移差异。使用 `alembic heads` 查询当前代码的迁移目标，使用 `alembic current` 查询目标库版本；不要将历史文档中的版本号当作当前 head。Alembic 已列入运行依赖；镜像按锁文件安装 `--no-dev`，不依赖容器启动时下载软件。首次启动等待数据库健康后，单独执行一次 migrate；迁移失败会阻止 API/worker 启动。

每次升级先备份，并在维护窗口停止写入，再执行：

```bash
python3 -m ypoint_cli init
python3 -m ypoint_cli compose -- build
python3 -m ypoint_cli compose -- stop api worker
python3 -m ypoint_cli compose -- run --rm migrate
python3 -m ypoint_cli compose -- up -d --force-recreate --wait api worker web
python3 -m ypoint_cli compose -- exec api alembic check
```

使用脚本沙箱的部署在上述每次 Compose 调用都带 `--sandbox`。数据库迁移与检查点库不是一个跨库事务；这里放在同一 PostgreSQL 实例只简化备份，不改变业务补偿规则。

将备份命令安排在维护窗口。它暂停这个 Compose 项目中的 API、Worker 和 Redis，导出托管 PostgreSQL 的业务与同库 LangGraph 检查点，采集 Redis 卷、私有配置、`data/` 文件和已启用的 TLS 证书，然后恢复原来运行的服务。执行期间暂停来源相同的其他写入方。备份包含数据库密码、供应商 Fernet 密钥和用户文件，应加密后保存到本机以外的受限位置。

```bash
uv run yp backup /path/to/private-backups/point-20261206
uv run yp restore /path/to/private-backups/point-20261206 \
  --directory /path/to/restore-drill \
  --project-name y-point-restore-drill --verify
```

源环境可通过 `--environment` 和 `--directory` 选定，启用脚本沙箱时追加 `--sandbox`。此流程适用于 Compose 托管 PostgreSQL 与 Redis，以及位于同一 PostgreSQL 数据库的检查点。外部存储和镜像仓库需要按部署方案同步保留相同恢复时点。

恢复使用新的 Compose 项目名、私有目录和数据卷。它校验归档 SHA-256、还原 PostgreSQL 与 Redis，`--verify` 还会比对迁移版本及业务与检查点表行数，并检查 Redis 能否从恢复卷启动。验证容器退出后可用同一套配置启动隔离部署，应预先处理宿主端口冲突，使用原环境对应的 Compose 覆盖、镜像和沙箱镜像。恢复会重定位托管数据目录，业务中保存的外部绝对路径应在切流前验证。更换 `DB_BACKEND` 需要独立的数据迁移计划。

恢复验收使用同一次停写时点的数据库及检查点、密钥、私有文件或对象桶版本和脚本镜像。记录备份时间、恢复完成时间及可接受的数据丢失窗口。用新恢复环境核对历史文件下载、待审批 Run 的审批与续跑、撤权资源拒绝访问，以及拟使用的模型能完成业务需要的文本、结构化输出或工具调用。将验证结果与恢复用的镜像和迁移版本一起保存。

### 凭据主密钥轮换

使用与目标数据库迁移版本一致的源码。先备份数据库和私有配置，在轮换窗口停止所有写入该库的 API 和 Worker。为目标应用配置新的 Fernet 主密钥 `CREDENTIAL_ENCRYPTION_KEY`，并把原主密钥及仍在使用的更早密钥填入 `CREDENTIAL_ENCRYPTION_PREVIOUS_KEYS` 的 JSON 数组。`SECRET_KEY` 继续用于登录及 MCP 回收凭单的外层加密，两者拥有独立的轮换周期。

在宿主机源码根目录运行。以下示例适用于 Compose 管理的本地 PostgreSQL，宿主机端口为 15432。使用对应部署的私有配置文件，外部数据库则使用其可达地址。

```bash
rotation_env=.deployment/local/application.env
export FAST_API_ENV=production POSTGRESQL_HOSTNAME=127.0.0.1 POSTGRESQL_PORT=15432
uv run --env-file "$rotation_env" yp rotate-credentials
uv run --env-file "$rotation_env" yp rotate-credentials --apply
CREDENTIAL_ENCRYPTION_PREVIOUS_KEYS='[]' uv run --env-file "$rotation_env" yp rotate-credentials
```

第一条命令核对凭据并统计各表待轮换的字段数。第二条在一个事务内重加密 Provider、MCP 连接、Tool 历史版本、OAuth 授权及 MCP 回收凭单的内层凭据。遇到无法验证的密文时整批回滚。最后一条仅使用新主密钥复验，所有表均应报告 0 个待轮换字段。

复验通过后，将应用配置中的旧密钥列表设置为 `[]`，重新创建 API 和 Worker 以加载配置，并实测使用已保存凭据的模型和 MCP 连接。保存历史备份对应的密钥，恢复历史库后按其密钥配置执行同一轮换流程。

<a id="验证范围与剩余门槛"></a>

## 验证入口与部署边界

自动化验证入口：`uv run pytest -q tests/test_cli.py tests/test_deploy_all.py tests/test_deployment.py tests/test_worker_logging.py tests/test_tool_environments.py tests/test_user_tools.py tests/test_m51_governance.py tests/test_runtime_checkpoint.py tests/test_runtime_limits.py tests/test_worker_monitor.py tests/test_db_schema.py`。已启动部署可运行 `python3 -m ypoint_cli verify-deployment --sandbox`；无活跃任务的隔离环境可加 `--restart` 验证重建。独立真实 HTTP/HTTPS 代理验证：`YPOINT_TEST_DEPLOYMENT_PROXY=1 uv run pytest -q tests/test_deployment_proxy.py`。

部署检查按 localhost 和部署目录中的证书访问服务；`--sandbox` 会执行测试脚本并创建、清理临时容器与网络，`--restart` 会重建 API。它不替代目标域名和外部网关验证，也不覆盖所有业务效果。目标环境仍需分别验证 TLS/DNS、防火墙、CPU 架构、镜像来源、实际 OCR/模型/外部写服务、备份恢复、容量及监控告警；通用环境与结果记录约定见[测试指南](testing.md)。

参考资料：uv 的 Docker 集成、Uvicorn 的部署、Nginx 代理及 Docker 官方文档；原始地址在 `deployment-research.md` 的来源与下方列出，仓库配置值属于本项目选择。

- https://docs.astral.sh/uv/guides/integration/docker/
- https://www.uvicorn.org/deployment/
- https://nginx.org/en/docs/http/ngx_http_proxy_module.html
