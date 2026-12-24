# 🚀 RAG 知识库问答系统 - 部署指南

## 目录

1. [环境要求](#1-环境要求)
2. [开发/生产环境分离](#2-开发生产环境分离)
3. [开发环境部署](#3-开发环境部署)
4. [生产环境部署](#4-生产环境部署)
5. [Docker 部署](#5-docker-部署)
6. [配置说明](#6-配置说明)
7. [监控告警](#7-监控告警)
8. [常见问题](#8-常见问题)
9. [故障排查](#9-故障排查)

---

## 1. 环境要求

### 1.1 基础依赖

| 依赖 | 版本 | 说明 | 必须 |
|------|------|------|------|
| Python | >= 3.10 | 后端语言 | ✅ |
| Node.js | >= 24 | 前端构建 | ✅ |
| pnpm | >= 8 | 前端包管理 | ✅ |
| Ollama | >= 0.1 | 本地 LLM 运行 | ✅ |
| Docker | >= 24 | 容器化部署 | ✅ |
| Docker Compose | >= 2.20 | 容器编排 | ✅ |

### 1.2 数据库依赖

| 服务 | 版本 | 宿主机端口（dev / prod） | 说明 |
|------|------|----------|------|
| PostgreSQL | >= 15 | 5433 / 5434 | 业务数据库 |
| MinIO | >= RELEASE.2025-09-07 | 9000 / 9002 | 对象存储 |
| Milvus | >= 2.6 | 19530 / 19531 | 向量数据库 |
| Redis | >= 7.0 | 6379 / 6380 | 缓存服务 |

> 均为 compose 托管，通常无需本机另行安装；上表用于排查端口冲突。
> 完整对照见文末「附录：端口汇总」。

### 1.3 资源要求

| 资源 | 最低配置 | 推荐配置 |
|------|----------|----------|
| CPU | 4核 | 8核 |
| 内存 | 8GB | 16GB |
| 磁盘 | 50GB | 100GB+ |

> 上表为最小可用口径；按文档规模估算 Milvus/PG/备份盘容量与扩容阈值见 [backup-restore.md](backup-restore.md) §6。

---

## 2. 开发/生产环境分离

### 2.1 环境分离策略

项目采用**开发/生产环境完全分离**策略：

| 特性 | 开发环境 | 生产环境 |
|------|---------|---------|
| **Docker 配置** | `docker-compose.dev.yml` | `docker-compose.yml` |
| **数据卷** | `*_dev`（如 `postgres_data_dev`） | `*_prod`（如 `postgres_data_prod`） |
| **容器名称** | `*-dev`（如 `postgres-dev`） | `*-prod`（如 `postgres-prod`） |
| **数据库** | `app_dev` | `app_prod` |
| **重启策略** | `no` | `no`（2026-12-13 起按需启停，原 `unless-stopped`） |
| **服务完整性** | 核心基础设施 | 完整服务（含前端后端） |
| **启动脚本** | `scripts/start-dev.bat` | `scripts/start-prod.bat` |

### 2.2 核心优势

- ✅ **数据隔离**: 开发测试数据不会影响生产数据（`name: rag-dev` / `rag-prod` 隔离容器与卷）
- ✅ **安全可控**: 生产环境必须手动配置强密码
- ✅ **灵活切换**: 一键启动脚本自动切换环境
- ✅ **端口全错开**: 生产栈所有宿主机端口与开发栈逐一错开（详见 §2.2.1），**两个环境可同时运行**
- ✅ **生产仅回环暴露**: 生产栈除前端 `8080`（容器内非 root 监听 8080；因宿主 80 被外部服务占用而改绑）外全部绑定 `127.0.0.1`，基础设施端口不对外网开放

#### 2.2.1 端口对照

| 服务 | 开发栈（`docker-compose.dev.yml`） | 生产栈（`docker-compose.yml`） |
|---|---|---|
| 前端 | 5173（Vite dev server） | **8080**（nginx，容器内监听 8080；因宿主 80 被外部服务占用而改绑） |
| 后端 API | 8000 | 127.0.0.1:8001 |
| PostgreSQL | 5433 | 127.0.0.1:5434 |
| Redis | 6379 | 127.0.0.1:6380 |
| MinIO S3 API | 9000 | 127.0.0.1:9002 |
| MinIO 控制台 | 9001 | 127.0.0.1:9003 |
| Milvus gRPC | 19530 | 127.0.0.1:19531 |
| Milvus 指标 | 9091 | 127.0.0.1:9092 |
| Prometheus | 9090 | 127.0.0.1:9094 |
| Alertmanager | —（dev 栈未部署） | 127.0.0.1:9095 |
| Grafana | 3000 | 127.0.0.1:3001 |

> 容器**内部**端口两栈一致（后端 8000、Milvus 19530 等），差异仅在宿主机映射。
> 生产栈绑定回环地址意味着远程运维需走 SSH 隧道或反向代理。

### 2.2.1 精简模式与服务 Profile（P0-3）

监控栈（Prometheus / Alertmanager / Grafana / postgres-exporter）挂在 `monitoring` profile 下，**默认不启动**：`docker compose up -d` 只起 7 个核心服务（backend / frontend / postgres / redis / milvus / etcd / minio），镜像合计从 ~6.7 GB 降到 ~5.2 GB（P0-1 修掉 chown 复制后，backend 单镜像 5.42→2.84 GB）。

| 场景 | 命令 | 容器数 |
|---|---|---|
| 个人使用 / demo / POC | `./scripts/start-dev.sh`（或 `docker compose -f docker-compose.dev.yml --env-file .env.dev up -d`） | **7** |
| 本地开发 + 看监控 | `INCLUDE_MONITORING=1 ./scripts/start-dev.sh` | 10 |
| 生产（默认带监控） | `./scripts/start-prod.sh`（脚本内已带 `--profile monitoring`） | 11 |

> 生产脚本**始终**带监控：告警链路是值班依赖，不能因为「默认精简」而静默消失。
> 手工在生产执行 `docker compose up -d` 会得到 7 个服务 —— 已在运行中的监控容器不会被动停止，> 但重建栈时（如换机器）需显式加 `--profile monitoring`。

### 2.2.1a 只换一个服务时的坑：前端可能停在 `Created`

`docker compose up -d backend frontend` 会在重建后**按 `depends_on` 顺序**启动：
frontend 依赖 `backend: condition: service_healthy`。后端冷启动要加载 embedding 模型
（27~48s），一旦超出 compose 的等待窗口，命令会以
`dependency failed to start: container backend-prod is unhealthy` 退出，
**frontend 此时状态是 `Created`（等于没起来）**——站点直接 404，但后端是好的，
`/health/ready` 也正常，很容易被误判成「部署成功」。

2026-11-07 部署 UX-5 时就这样踩了一次：后端 healthy、站点空了一分钟。

所以换前端/后端后，**必须显式确认两个容器都是 Up**，别只看 compose 的退出信息：

```bash
docker ps --format '{{.Names}}\t{{.Status}}' | grep -E 'backend-prod|frontend-prod'
# frontend 若显示 Created，补一条（后端此时已 healthy，不会再等）：
docker compose -f docker-compose.yml --env-file .env.prod up -d frontend
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/
```

只改后端时可以只重建 backend；**前端也必须验一次** `GET /` 200 + 静态资源 200，
因为「后端健康」不等于「用户能打开页面」。

### 2.2.2 关机与升级语义（P0-4）

`docker stop` / `compose up -d`（换镜像）/ 重启主机都会给后端发 SIGTERM。此前的行为是
**10 秒后被 SIGKILL**：uvicorn 会无限期等待已建立的 SSE 连接，docker 等不及就强杀，
`lifespan.shutdown` 根本不执行——在途回答不做落库，日志里连一句「被中断」都没有。

现在的时间预算：

| 阶段 | 上限 | 由谁控制 |
|---|---|---|
| 停止接新连接、等在途连接结束 | 20s | `uvicorn --timeout-graceful-shutdown 20` |
| 在途回答**自然写完**（不打断） | 15s | `chat_run.drain(grace=15)` |
| 仍未完成的取消并等部分答案落库 | 10s | `chat_run.drain(timeout=10)` |
| 语义缓存失效排空 | 10s | `drain_invalidations` |
| Wiki 编译排空 | 30s | `wiki_compile_scheduler.drain` |
| **合计（最坏）** | **约 85s** | `docker-compose.yml` 的 `stop_grace_period: 100s` |

行为约定：

- **关机期间的提问返回 503 + `Retry-After: 5`**，而不是受理一条注定被截断的生成（否则历史里会留下「有问无答」）；
- 在途回答优先**写完**，写不完才取消；取消也会保存已生成部分（`stopped` 标记）；
- 日志会打印 `关机前流式问答收尾: 在途 N 个（自然完成 a / 取消后落定 b / 强制终止 c）`。

> ⚠️ **已知边界**：若 `/app/data/model_cache` 缺失（换机器、清空 data 卷），启动时会去 HuggingFace
> 下载重排模型，其重试线程不是守护线程，**关机阶段进程可能拖到 `stop_grace_period` 后被 SIGKILL**。
> 实测：无缓存容器 100s 被杀（exit 137），带缓存容器 **1s 退出（exit 0）**。生产环境 `/app/data`
> 是持久卷（当前 6.1G 缓存）不受影响；换机器部署前先让首启完成预热。

### 2.2.3 离线语料放在镜像里，不放挂载卷（2026-11-02）

中文 BM25 分词依赖 NLTK 的 `stopwords`（以及 `punkt_tab`），语料目录由 `NLTK_DATA` 指定。
此前它指向挂载卷 `/app/data/nltk_data`，在 Windows Docker Desktop 下该目录一律呈现为
`root:root 0777`，而 NLTK 的 `pathsec` 会**拒绝从「他人可写」的目录读语料**（视为投毒风险）。

后果是**降级而不是报错**，这正是难发现的原因：

1. `stopwords` 加载失败 → `LookupError`；
2. BM25 持久化词表 `bm25_documents.json` 加载失败（分析器构造时就抛）→ `bm25_ef = None`；
3. 首次插入语料时**重新 fit** → idf 词到维度的映射变了，与历史 sparse 向量编码空间不一致。

现在语料随镜像发布到 `/app/nltk_data`（`backend/vendor/nltk_data`，4.2 MB，归属 `appuser`、
权限 0755），由 `Dockerfile.prod` 设置 `ENV NLTK_DATA=/app/nltk_data`。验证：

```bash
docker exec backend-prod sh -c 'ls -ld $NLTK_DATA'
# drwxr-xr-x 4 appuser appuser ... /app/nltk_data
docker logs backend-prod 2>&1 | grep -E "BM25 词表已从磁盘加载|nltk_data"
# 应看到「BM25 词表已从磁盘加载: /app/src/data/bm25/bm25_documents.json」，
# 且**没有** "NLTK will not read data from" 的 RuntimeWarning
```

更新语料：替换 `backend/vendor/nltk_data/` 下的 zip 后重建镜像（`COPY` 会刷新该层）。

> ⚠️ **已知边界**：`docker-compose.dev.yml` 仍指向挂载卷的 `/app/data/nltk_data`，
> 开发栈会有同样的降级（日志出现 `nltk_data` 拒绝警告、BM25 词表重 fit）。
> 修法同生产：`Dockerfile.dev` 复制 `vendor/nltk_data` 到镜像内路径（如 `/opt/nltk_data`，
> 该路径不会被 `./backend:/app` 挂载覆盖），再把 dev compose 的 `NLTK_DATA` 指过去。
> 未在本次执行（需重建 3.4 GB 的 dev 镜像）。

### 2.3 环境切换流程

```bash
# 停止当前环境
# 如果是开发环境：
docker-compose -f docker-compose.dev.yml down

# 如果是生产环境：
docker-compose down

# 切换到目标环境
# 启动开发环境：
.\scripts\start-dev.bat

# 启动生产环境：
.\scripts\start-prod.bat
```

---

## 3. 开发环境部署

### 3.1 快速启动（推荐）

使用一键启动脚本：

```bash
# 进入项目目录
cd langchain_rag_demo

# 一键启动开发环境
.\scripts\start-dev.bat

# 或手动执行（无需复制 .env：compose 直接引用 .env.dev）
docker-compose -f docker-compose.dev.yml up -d
```

> ⚠️ **本仓库没有 `.env` 文件，也不需要创建。** 配置分两层：
> - **容器内**：compose 通过 `env_file: .env.dev` / `.env.prod` 注入（见 `docker-compose*.yml`）
> - **本地裸跑**：`backend/src/config.py` 按 `APP_ENV` 选择 `.env.{APP_ENV}`（默认 `dev` 读 `.env.dev`）
>
> 旧版文档中的 `copy .env.dev .env` 步骤已废弃。

### 3.2 启动依赖服务

```bash
# 进入项目目录
cd langchain_rag_demo

# 启动所有开发服务（含后端、前端、数据库、监控等）
docker-compose -f docker-compose.dev.yml up -d

# 检查服务状态
docker-compose -f docker-compose.dev.yml ps

# 等待服务就绪（Milvus 首次启动需要 1-2 分钟）
docker-compose -f docker-compose.dev.yml logs milvus-standalone | findstr "Proxy is ready"
```

### 3.3 后端本地开发

```bash
cd backend

# 使用 uv 同步依赖（按 uv.lock 精确安装；uv.lock 为后端唯一依赖描述）
uv sync --frozen

# 安装 Ollama（必须）
# 下载地址: https://ollama.com/download

# 拉取模型（首次运行需要下载，耗时较长）
ollama pull qwen3:4b
ollama pull qwen2.5:3b-instruct
ollama pull bge-m3:latest
# 注：重排序模型 BAAI/bge-reranker-base 不走 Ollama——由 sentence_transformers
# 从 HF_HOME 指向的离线缓存加载（离线部署请先用可联网环境预热该缓存）
# 注：以上为 legacy Ollama 默认分工；如需多 Provider/按任务切换，见 §6.3.2。

# 启动服务（推荐方式）
uv run python start.py
```

### 3.4 前端本地开发

```bash
cd frontend

# 安装依赖
pnpm install

# 开发模式启动（热更新）
pnpm dev
```

### 3.5 访问地址

| 服务 | 地址 | 说明 |
|------|------|------|
| 前端（本地开发） | http://localhost:5173 | Vue3 开发服务器 |
| 后端 API | http://localhost:8000 | REST API |
| API 文档 | http://localhost:8000/docs | Swagger UI |
| PostgreSQL | localhost:5433 | 数据库 |
| MinIO 控制台 | http://localhost:9001 | 对象存储管理 |
| Milvus | localhost:19530 | 向量数据库 |
| Redis | localhost:6379 | 缓存服务 |
| Prometheus | http://localhost:9090 | 监控指标 |
| Grafana | http://localhost:3000 | 监控面板 |

### 3.6 停止开发环境

```bash
# 停止服务（保留数据）
docker-compose -f docker-compose.dev.yml down

# 停止服务并删除数据卷（谨慎！数据将丢失）
docker-compose -f docker-compose.dev.yml down -v
```

---

## 4. 生产环境部署

### 4.1 快速启动（推荐）

```bash
# 进入项目目录
cd langchain_rag_demo

# 一键启动生产环境（会提示确认）
.\scripts\start-prod.bat

# 或手动执行（无需复制 .env：compose 直接引用 .env.prod）
docker compose -f docker-compose.yml up -d
```

### 4.2 首次部署准备

#### 4.2.1 配置强密码

生产环境部署前**必须**配置强密码：

编辑 `.env.prod` 文件：

```env
# 必须修改以下密码！
POSTGRES_PASSWORD=your_secure_postgres_password_here
MINIO_ROOT_USER=prod_minio
MINIO_ROOT_PASSWORD=your_secure_minio_password_here
MINIO_ACCESS_KEY=your_secure_access_key_here
MINIO_SECRET_KEY=your_secure_secret_key_here
MINIO_BUCKET_NAME=documents
REDIS_PASSWORD=your_secure_redis_password_here
GF_SECURITY_ADMIN_PASSWORD=your_secure_grafana_password_here

# 安全密钥（必须设置为强密钥，否则后端启动失败）
SECRET_KEY=your_very_long_random_secret_key_here_min_32_chars
# 管理密钥（学习写入 / 系统配置 / 指标重置；必须是强随机值）
ADMIN_KEY=your_secure_admin_key_here

# SEC-2：生产默认关闭开放注册（若确需开放，设 true 并显式 ALLOW_OPEN_REGISTRATION_IN_PROD=true）
AUTH_ALLOW_REGISTRATION=false
ALLOW_OPEN_REGISTRATION_IN_PROD=false

# 联网搜索配置（默认走 Tavily 在线 API）
SEARCH_PROVIDER=tavily
SEARCH_API_KEY=your_tavily_api_key
```

> SEC-3/5：`TRUSTED_PROXY_CIDRS` 由 compose 注入 Docker 内网网段；`AGENT_WEB_FETCH_ENABLED=false`
> 默认关闭网页深度抓取；聊天/上传配额默认开启（见 §6.3.1）。

#### 4.2.2 验证配置

```bash
# 确保 .env.prod 已正确配置
cat .env.prod | findstr PASSWORD
```

### 4.3 完整服务启动

```bash
# 启动所有服务（后端、前端、数据库等）
docker-compose up -d

# 检查服务状态
docker-compose ps

# 查看所有服务日志
docker-compose logs -f
```

### 4.4 访问地址

| 服务 | 宿主机地址 | 用户名/密码 |
|------|------|-------------|
| 前端界面 | http://localhost:**8080**（容器内 8080；宿主 80 被外部服务占用而改绑） | - |
| 后端 API | http://localhost:**8001** | - |
| API 文档 | http://localhost:**8001**/docs | - |
| PostgreSQL | localhost:**5434** | 见 .env.prod |
| MinIO 控制台 | http://localhost:**9003** | 见 .env.prod |
| Milvus | localhost:**19531** | - |
| Redis | localhost:**6380** | 见 .env.prod |
| Prometheus | http://localhost:**9094** | - |
| Alertmanager | http://localhost:**9095** | - |
| Grafana | http://localhost:**3001** | admin / 见 .env.prod |
| PostgreSQL Exporter | localhost:9187（容器内） | 仅 Prometheus 通过 Docker 网络访问 |

> ⚠️ 除前端 `80` 外，上述端口全部绑定 `127.0.0.1`，**只能从宿主机本机访问**；
> 远程运维需走 SSH 隧道或反向代理。

### 4.5 停止生产环境

```bash
# 停止服务（保留数据）
docker-compose down

# 停止服务并删除数据卷（谨慎！数据将丢失）
docker-compose down -v
```

---

## 5. Docker 部署

### 5.1 开发环境 Docker Compose 服务说明

`docker-compose.dev.yml` 包含以下服务：

> 下表「服务」列为 **Compose 服务名**（用于 `docker compose` 命令），
> 「容器名」为 `container_name`（用于 `docker exec` 等）。两者不同，勿混用。

| 服务（Compose 服务名） | 容器名 | 镜像 | 宿主机端口 | 数据卷 | 说明 |
|------|------|------|--------|--------|------|
| postgres | postgres-dev | postgres:16.14 | 127.0.0.1:5433:5432 | postgres_data_dev | 开发数据库 |
| minio | minio-dev | pgsty/minio:RELEASE.2026-06-18T00-00-00Z | 127.0.0.1:9000:9000（S3）/ 127.0.0.1:9001:9001（控制台） | minio_data_dev | 开发对象存储 |
| milvus-standalone | milvus-standalone-dev | milvusdb/milvus:v2.6.17 | 127.0.0.1:19530:19530 / 127.0.0.1:9091:9091 | milvus_data_dev | 开发向量数据库 |
| etcd | etcd-dev | quay.io/coreos/etcd:v3.5.30 | - | etcd_data_dev | Milvus 元数据 |
| redis | redis-dev | redis:7.2-alpine | 127.0.0.1:6379:6379 | redis_data_dev | 开发缓存服务 |
| prometheus | prometheus-dev | prom/prometheus:v3.5.0 | 127.0.0.1:9090:9090 | prometheus_data_dev | 监控指标采集 |
| grafana | grafana-dev | grafana/grafana:12.0.2 | 127.0.0.1:3000:3000 | grafana_data_dev | 监控面板 |
| backend | backend-dev | - | 127.0.0.1:8000:8000 | - | 后端 API 服务 |
| frontend | frontend-dev | - | 5173:5173 | - | 前端界面（Vite dev server） |
| postgres-exporter | postgres-exporter-dev | prometheuscommunity/postgres-exporter:v0.20.1 | - | - | PostgreSQL 指标导出（仅容器网络内供 Prometheus 抓取） |

> dev 栈**未部署** Alertmanager。
> dev 栈基础设施端口同样仅绑定 `127.0.0.1`（对外只暴露 frontend 5173）。

### 5.2 生产环境 Docker Compose 服务说明

`docker-compose.yml` 包含以下服务（服务名与 dev 栈**相同**，仅容器名与卷不同）：

| 服务（Compose 服务名） | 容器名 | 镜像 | 宿主机端口 | 数据卷 | 说明 |
|------|------|------|--------|--------|------|
| backend | backend-prod | - | 127.0.0.1:8001:8000 | - | 后端 API 服务 |
| frontend | frontend-prod | - | **8080:8080** | - | 前端界面（nginx 非 root，容器内监听 8080） |
| postgres | postgres-prod | postgres:16.14 | 127.0.0.1:5434:5432 | postgres_data_prod | 生产数据库 |
| minio | minio-prod | pgsty/minio:RELEASE.2026-06-18T00-00-00Z | 127.0.0.1:9002:9000 / 9003:9001 | minio_data_prod | 生产对象存储 |
| milvus-standalone | milvus-standalone-prod | milvusdb/milvus:v2.6.17 | 127.0.0.1:19531:19530 / 9092:9091 | milvus_data_prod | 生产向量数据库 |
| etcd | etcd-prod | quay.io/coreos/etcd:v3.5.30 | - | etcd_data_prod | Milvus 元数据 |
| redis | redis-prod | redis:7.2-alpine | 127.0.0.1:6380:6379 | redis_data_prod | 生产缓存服务 |
| prometheus | prometheus-prod | prom/prometheus:v3.5.0 | 127.0.0.1:9094:9090 | prometheus_data_prod | 监控指标采集 |
| grafana | grafana-prod | grafana/grafana:12.0.2 | 127.0.0.1:3001:3000 | grafana_data_prod | 监控面板 |
| alertmanager | alertmanager-prod | prom/alertmanager:v0.29.0 | 127.0.0.1:9095:9093 | alertmanager_data_prod | 告警管理 |
| postgres-exporter | postgres-exporter-prod | prometheuscommunity/postgres-exporter:v0.20.1 | - | - | PostgreSQL 指标导出（仅容器网络内供 Prometheus 抓取） |

### 5.3 常用命令

```bash
# ===========================================
# 开发环境命令
# ===========================================

# 启动开发环境
docker-compose -f docker-compose.dev.yml up -d

# 查看开发环境状态
docker-compose -f docker-compose.dev.yml ps

# 查看开发环境日志
docker-compose -f docker-compose.dev.yml logs -f

# 查看特定服务日志
docker-compose -f docker-compose.dev.yml logs -f postgres

# 停止开发环境（保留数据）
docker-compose -f docker-compose.dev.yml down

# 停止开发环境（删除数据）
docker-compose -f docker-compose.dev.yml down -v

# 重启特定服务（使用 Compose 服务名，非容器名）
docker-compose -f docker-compose.dev.yml restart postgres

# 进入容器（使用容器名）
docker exec -it postgres-dev bash

# ===========================================
# 生产环境命令
# ===========================================

# 启动生产环境
docker-compose up -d

# 查看生产环境状态
docker-compose ps

# 查看生产环境日志
docker-compose logs -f

# 查看特定服务日志
docker-compose logs -f backend

# 停止生产环境（保留数据）
docker-compose down

# 停止生产环境（删除数据）
docker-compose down -v

# 重启特定服务（使用 Compose 服务名，非容器名）
docker-compose restart backend

# 进入容器（使用容器名）
docker exec -it postgres-prod bash
```

### 5.4 内存限制配置

在 `docker-compose.yml` 中可以添加资源限制：

```yaml
services:
  milvus-standalone-prod:
    deploy:
      resources:
        limits:
          memory: 8G
          cpus: "4.0"
        reservations:
          memory: 4G
          cpus: "2.0"
```

---

## 6. 配置说明

### 6.1 配置文件层次

项目使用「按环境分文件」的配置管理（不再使用单一 `.env` 复制流程）：

| 文件 | 用途 | 优先级 | 使用场景 |
|------|------|--------|---------|
| **系统环境变量**（Compose `environment` 显式注入） | 容器运行时配置 | 最高 | `APP_ENV`、服务地址、部分凭据由 compose 显式注入 |
| **`.env.dev` / `.env.prod`** | 项目级环境配置 | 中 | 后端按 `APP_ENV` 选择读取（dev→`.env.dev`，prod→`.env.prod`）；被 gitignore，不入库 |
| **`.env.example`** | 配置模板 | - | 键集合参考；团队配置一致性靠该模板传播，CI 用它生成占位 env 校验 |

### 6.2 后端配置加载机制

后端配置加载逻辑（`backend/src/config.py`）：

- `APP_ENV`（`dev` | `prod`，默认 `dev`）决定读取项目根目录的 `.env.{APP_ENV}` 文件；
- 所有子配置模型 `env_file` 统一指向该文件，真实系统环境变量（如 Docker Compose
  `environment` 注入）优先于文件值；
- **Docker 部署**：compose 通过 `env_file`（`.env.prod`/`.env.dev`）+ `environment`
  注入配置，容器内无需 `.env` 兜底文件；
- **本地裸跑**：默认读 `.env.dev`；非 Docker 生产部署设 `APP_ENV=prod` 读 `.env.prod`。

### 6.3 环境变量配置文件说明

| 文件 | 用途 | 使用场景 |
|------|------|---------|
| `.env.dev` | 项目级开发环境配置 | 本地开发/开发栈默认读取（`APP_ENV=dev`） |
| `.env.prod` | 项目级生产环境配置 | 生产栈启动前必须配置；compose `env_file` 注入 |
| `.env.example` | 配置模板（入库） | 键集合参考与传播；CI 生成占位 env 做一致性校验 |

> `.env.dev` / `.env.prod` 均被 gitignore 不入库（含凭据）；新增配置键时必须同步更新
> `.env.example`，CI 的 env-consistency 步骤会校验键集合一致。

### 6.3.1 安全与多租户加固配置（SEC）

> 方案与验收见 [security-multitenancy-hardening-2026-10.md](../design/security-multitenancy-hardening-2026-10.md)。

| 配置 | 生产建议 | 说明 |
|---|---|---|
| `AUTH_ALLOW_REGISTRATION` | **false** | 生产开启且未显式确认时启动会拒绝 |
| `ALLOW_OPEN_REGISTRATION_IN_PROD` | false | 确需开放注册时显式设 true |
| `QUOTA_ENFORCEMENT_ENABLED` | true | 聊天/上传配额总开关 |
| `CHAT_RATE_LIMIT_PER_MINUTE` / `CHAT_MAX_CONCURRENT_STREAMS_PER_USER` / `CHAT_DAILY_MESSAGE_QUOTA` | 按容量校准 | 聊天 RPM / 并发流 / 日消息数 |
| `UPLOAD_MAX_FILES_PER_BATCH` / `UPLOAD_MAX_BATCH_MB` / `UPLOAD_DAILY_MB_PER_USER` | 按磁盘校准 | 上传文件数 / 单批总量 / 日字节 |
| `TRUSTED_PROXY_CIDRS` | Docker 内网网段 | 仅受信代理的 XFF/X-Real-IP 生效；compose 已注入 |
| `AGENT_WEB_FETCH_ENABLED` | **false** | 网页深度抓取默认关闭，避免注入后外泄 |
| `GUARDRAIL_TOOL_DOMAIN_ALLOWLIST` / `DENYLIST` | 按需 | 工具出站域名策略 |
| `GUARDRAIL_TOOL_DNS_CHECK_ENABLED` | true | SEC-19：URL 参数 DNS 解析 fail-closed 校验（关闭后退化为静态规则） |
| `EVAL_RATE_LIMIT_PER_MINUTE` / `EVAL_DAILY_QUOTA` / `EVAL_BATCH_MAX_SAMPLES` | 按容量校准 | SEC-17：评估 API 用户级 RPM / 日样本单元 / 单批样本上限 |
| `BATCH_DELETE_MAX_IDS` | 200 | SEC-18：会话/文档批量删除单次 ID 上限 |
| `LOG_RETENTION_DAYS` / `TRACE_RETENTION_DAYS` / `AUDIT_RETENTION_DAYS` | 30 / 30 / 365 | SEC-14：应用日志文件、trace、审计日志保留期 |
| `LOG_LEVEL` / `LOG_FORMAT` | INFO / text（容器建议 json） | OPS-3：日志级别；`json` 输出单行结构化日志，便于采集端按 `request_id`/`user_id`/`stage` 检索 |
| `ADMIN_KEY` | 强随机值 | 学习写入/系统配置/指标重置等管理接口必需 |

### 6.3.2 模型 Provider 注册与切换（P1/P2）

模型选择统一由 Provider / Model / Route registry 决定，**配置优先级**：

| 优先级 | 来源 | 生效方式 |
|---|---|---|
| 1（最高） | PostgreSQL（`model_providers` / `model_deployments` / `model_routes`） | 设置 → 模型服务（管理员）保存后点击「校验并应用」；启动时自动加载 |
| 2 | `MODEL_REGISTRY_FILE` 或默认 `backend/data/model_registry.json` | 文件存在时加载；修改后按 mtime 自动热加载，坏文件保留上一版快照 |
| 3（兜底） | `.env` 的 `OLLAMA_*` | 自动生成 legacy registry，现有部署行为不变；启动时仍校验 Ollama 模型存在性 |

相关配置：

| 配置 | 必填 | 说明 |
|---|---|---|
| `MODEL_REGISTRY_FILE` | 否 | JSON registry 路径；相对路径以 `backend/` 为根。示例见 `backend/configs/model_registry.example.json` |
| `MODEL_SECRET_ENC_KEY` | 生产建议 | Provider API Key 的 Fernet 加密密钥；未配置时从 `SECRET_KEY` 派生并告警。**更换后已存 Key 无法解密，需重新录入**，请单独备份 |
| `MODEL_USAGE_FLUSH_INTERVAL_S` | 否 | 模型用量增量落库间隔（秒，默认 60；0 关闭周期落库，查询仍叠加进程内增量） |
| `OPENAI_API_KEY` 等 | 按 Provider | 外部 Provider 推荐用 `api_key_env` 引用环境变量；不要把明文 Key 写进 JSON 或提交到仓库 |

操作与边界：

- **管理员入口**：设置 → 模型服务（`/settings/models`），维护 Provider（Ollama / OpenAI-Compatible）、模型能力、上下文/输出/Embedding 维度、任务路由（primary + fallbacks + 外部降级开关）。生产环境页面需输入 `ADMIN_KEY`（`X-Admin-Key`，仅存 sessionStorage）。
- **生效语义**：Provider/模型/路由保存只写 DB，点击「校验并应用」才替换在线 registry；新请求立即使用新配置，在途请求继续使用旧实例。
- **能力校验**：`answer` / `fast` / `embedding` 为必需路由；`agent_decision` 主模型必须声明 `tools`（否则 apply 400）；`route.reasoning=native` 而主模型未声明 `reasoning` 仅告警。
- **数据出域**：外部 Provider 标记 `external`；本地主模型失败降级到外部需显式勾选 `allow_external_fallback`（默认关闭）。
- **Embedding 不可随聊（P3）**：Embedding 模型/维度以 registry 为权威，`EMBEDDING_DIMENSION` 仅作 legacy 兜底。保存新的 Embedding 路由后直接 apply 会返回 409；必须在设置页「向量索引 / Embedding」点击「重建索引」，完成后自动应用。重建会重新向量化全部切片并原子切换，旧索引保留为备份；可点击「回滚」恢复。Reranker 可热换（可选 `rerank` 路由，Ollama），但需重新跑离线检索评估。
- **API Key 安全**：DB 中 Fernet 加密，GET 仅返回 `has_api_key` / `api_key_hint`（末四位）；写操作写审计日志 `model.*`。
- **迁移**：`model_providers/model_deployments/model_routes` 由 `f2b3c4d5e6f7` 创建；模型价格字段与 `model_usage_daily` 由 `b3c4d5e6f7a8` 创建；`model_index_profile` 由 `c4d5e6f7a8b9` 创建。生产发布前执行 `alembic upgrade head`（启动脚本已包含）。
- **回滚**：删除 DB 中 Provider/模型/路由（或清空三张表）后重启/回退到文件或 legacy；也可用 `MODEL_REGISTRY_FILE` 固定已知可用配置。
- **故障隔离（P2.1）**：同一 Provider 连续失败 3 次后打开 60s 熔断，期间该 Provider 的任务直接跳到 fallback；冷却后半开只放行一次探测。应用新 registry 会重置熔断状态。
- **用量观测（P2.1）**：`GET /api/admin/models/usage?days=7` 返回按 `Provider/模型/任务` 的调用数、失败数、Token、平均延迟、估算成本与熔断状态；Prometheus 暴露 `rag_model_provider_calls_total`、`rag_model_tokens_total`、`rag_model_circuit_state`。增量每 `MODEL_USAGE_FLUSH_INTERVAL_S` 落库到 `model_usage_daily`，重启不丢已落库数据；流式 Token 依赖 Provider 在末尾分片返回用量，缺失时记为 0。模型未配置价格时成本记 0 并计入 `unpriced_calls`。
- **索引迁移（P3）**：`GET /api/admin/models/index/status` 查看当前索引画像/目标配置/是否需要重建；`POST /api/admin/models/index/rebuild?force=false` 后台重建，`POST /api/admin/models/index/rollback` 回滚到上一次重建前。重建读取现有切片文本重新向量化（不依赖原始文件），失败保留线上索引；备份集合 `{collection}__backup_*` 需在确认稳定后人工清理。
- **健康检查（SEC-12）**：容器 healthcheck 使用 `/health/ready`（DB/Redis/Milvus/MinIO 任一不可用返回 503）；`/health/live` 仅进程探活；`/health/detail`（管理员）返回详细错误。
- **登出与账号（SEC-10/14）**：`POST /auth/logout` 将 token jti 写入 Redis 吊销名单；`GET /auth/account/export` 导出用户数据，`DELETE /auth/account` 校验密码后注销并级联清理。密码要求 ≥10 位且禁用常见弱口令。
- **备份与供应链（SEC-13 / OPS-1）**：备份、恢复、回滚与容量规划统一见 [backup-restore.md](backup-restore.md)（RPO/RTO、恢复顺序、回滚矩阵、容量模型与演练）；CI 已含 Trivy HIGH/CRITICAL 与 SPDX SBOM，Dependabot 每周更新；基础镜像 digest 在发布窗口由运维 pin。
- **诊断**：`GET /api/config` 与 `/api/config/model`（管理员）返回 `registry_source` 与实际 `route_models`。

### 6.4 核心配置参数对比

| 参数 | 开发环境 (.env.dev) | 生产环境 (.env.prod) | 敏感 |
|------|---------------------|----------------------|------|
| `POSTGRES_DB` | `app_dev` | `app_prod` | 否 |
| `POSTGRES_USER` | `dev_user` | `prod_user` | 否 |
| `POSTGRES_PASSWORD` | `dev_password` | **必须手动设置** | ✅ |
| `MINIO_ROOT_USER` | `dev_minio` | `prod_minio` | 否 |
| `MINIO_ROOT_PASSWORD` | `dev_minio_password` | **必须手动设置** | ✅ |
| `MINIO_ACCESS_KEY` | `dev_access_key` | **必须手动设置** | ✅ |
| `MINIO_SECRET_KEY` | `dev_secret_key` | **必须手动设置** | ✅ |
| `MINIO_BUCKET_NAME` | `documents` | `documents` | 否 |
| `MINIO_SECURE` | `false` | `true` | 否 |
| `REDIS_DB` | `0` | `0` | 否 |
| `REDIS_PASSWORD` | `dev_redis_password` | **必须手动设置** | ✅ |
| `SECRET_KEY` | 不设置（启动自动生成临时密钥） | **必须手动设置强密钥** | ✅ |
| `APP_ENV` | 不设置（默认 `dev`） | Docker 部署由 compose 注入 `prod`；非 Docker 生产部署必设 `prod`（兼容旧值 `production`） | 否 |
| `MILVUS_REBUILD_ON_MISMATCH` | `false` | `false`（除非已确认可丢弃向量数据） | 否 |
| `ADMIN_KEY` | 不设置（管理接口仅限开发模式） | 建议设置；未设置时管理接口一律 403 | ✅ |
| `USER_API_KEYS_ENABLED` | `false` | `false`（灰度开关；启用后用户可在设置页自助签发用户级 API Key，供 MCP 客户端/脚本/CI 以其本人身份调用） | 否 |
| `USER_API_KEYS_MAX_PER_USER` | `5` | `5` | 否 |
| `AUTH_RATE_LIMIT_API_KEY_CREATE` | `5` | `5` | 否 |
| `SEARCH_PROVIDER` | `tavily` | `tavily` | 否 |
| `GF_SECURITY_ADMIN_PASSWORD` | `admin` | **必须手动设置** | ✅ |
| `TITLE_GENERATION_ENABLED` | `true` | `true` | 否 |
| `TITLE_MAX_LENGTH` | `30` | `30` | 否 |
| `TITLE_FALLBACK_LENGTH` | `30` | `30` | 否 |
| `TITLE_GENERATION_MODEL` | 空 | 空 | 否 |
| `MODEL_REGISTRY_FILE` | 空（legacy `OLLAMA_*`） | 空或指向固定 JSON | 否 |
| `MODEL_SECRET_ENC_KEY` | 不设置（从 `SECRET_KEY` 派生） | 建议单独设置并备份 | ✅ |
| `MODEL_USAGE_FLUSH_INTERVAL_S` | `60` | `60`（0 关闭周期落库） | 否 |

> **说明**：
> - `SEARCH_PROVIDER` 默认 `tavily`，需在 `.env` 中配置有效的 `SEARCH_API_KEY`；若切换为 `searxng` / `duckduckgo` 则无需 Key。
> - `SEARCH_API_KEY`：Tavily 在线 API Key（`SEARCH_PROVIDER=tavily` 时必填），请通过 `tavily.com` 获取。
> - 用户级 API Key（E.6，`USER_API_KEYS_ENABLED`）：开启后用户在「设置 → API 密钥」页自助签发/吊销
>   （明文仅签发响应返回一次），以其本人 `user_id` 调用全部接口（HTTP/WS 同一套解析，owner 隔离与
>   JWT 一致），适合 MCP 客户端 / 脚本 / CI。关闭时三端点返回 404。端点契约见 [api.md](../api.md) §用户级 API Key（E.6）。

### 6.4.1 存量库升级：sessions.messages 列迁移 JSONB

消息保存已改为 `jsonb ||` 原子追加（并发安全），要求 `sessions.messages` 列为
JSONB 类型。**新建库无需处理**（建表即为 JSONB）；从旧版本升级的存量库必须在
启动新版后端前执行一次迁移脚本（幂等，可重复运行）：

```bash
cd backend
python scripts/migrate_session_messages_jsonb.py
```

未迁移直接启动新版时，消息写入会报 `operator does not exist: json || jsonb`。

### 6.4.2 启动强校验（生产模式）

满足以下任一条件即按生产标准执行启动校验，校验失败将拒绝启动：

- Docker 部署（`IN_DOCKER=true`）；
- 显式设置 `APP_ENV=prod`（兼容旧值 `production`；用于非 Docker 的生产部署，如直接 uvicorn/systemd 运行）。

校验项：`SECRET_KEY` 强度（≥32 字符、≥3 种字符类型、不在弱密钥黑名单），
`POSTGRES_PASSWORD` / `MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY` 非空。
开发模式（非生产）下 `SECRET_KEY` 缺失时会自动生成临时随机密钥并告警
（重启后旧签名失效）。

**管理操作鉴权**：`PUT /config/processing`、`POST /config/reset`、
`POST /metrics/reset` 为管理操作。配置了 `ADMIN_KEY` 时请求须携带匹配的
`X-Admin-Key` 头（常量时间比较）；生产模式未配置时一律 403；开发模式放行。

**基础设施端口**：生产编排（`docker-compose.yml`）中 Redis/PostgreSQL/MinIO/
Milvus/Prometheus/Alertmanager/Grafana **以及 backend** 的宿主机端口
均仅绑定 `127.0.0.1`，**对外只暴露 frontend(80)**；远程运维走 SSH
隧道或反向代理。后端在生产映射为 **8001**（容器内仍为 8000），
经 nginx 的 `/api/` 反代访问。

### 6.5 配置检查清单

启动前建议执行以下检查：

```bash
# ===========================================
# 开发环境检查
# ===========================================

# 1. 检查环境变量文件
ls -la .env.dev

# 2. 启动开发环境
.\scripts\start-dev.bat

# 3. 检查开发服务状态
docker-compose -f docker-compose.dev.yml ps

# 4. 检查 Ollama 模型
ollama list

# ===========================================
# 生产环境检查
# ===========================================

# 1. 检查生产环境配置
cat .env.prod | findstr PASSWORD

# 2. 确保密码已配置（不能为空）
# 如果密码为空，请编辑 .env.prod 文件

# 3. 启动生产环境
.\scripts\start-prod.bat

# 4. 检查生产服务状态
docker-compose ps

# 5. 检查所有密码是否已设置
docker-compose exec postgres psql -U prod_user -d app_prod -c "SELECT 1"
```

### 6.6 搜索服务配置

联网搜索相关配置位于 `.env.dev` / `.env.prod`：

```env
# 搜索引擎：duckduckgo / tavily（默认 tavily；searxng 已弃用，仅为遗留兼容保留）
SEARCH_PROVIDER=tavily

# Tavily 在线 API Key（SEARCH_PROVIDER=tavily 时必填）
SEARCH_API_KEY=your_tavily_api_key

# 搜索结果数量与抓取
SEARCH_MAX_RESULTS=10
SEARCH_MAX_FETCH=5
SEARCH_FETCH_TIMEOUT=10
SEARCH_MIN_CONTENT_LENGTH=100

# LLM Query 改写与重排
SEARCH_ENABLE_MULTI_QUERY=true
SEARCH_NUM_QUERIES=3
SEARCH_ENABLE_RERANK=true
SEARCH_RERANK_MODEL=BAAI/bge-reranker-base
SEARCH_RERANK_PROVIDER=sentence_transformers
SEARCH_RERANK_TOP_K=5

# Redis 缓存
SEARCH_CACHE_TTL=3600
SEARCH_CONTENT_CACHE_TTL=86400

# Function Calling / ReAct Agent（默认关闭）
SEARCH_ENABLE_FUNCTION_CALLING=false
SEARCH_ENABLE_REACT=false
SEARCH_REACT_MAX_STEPS=3
SEARCH_AGENT_FALLBACK_TO_PHASE2=true
```

**说明**：
- 启用 `SEARCH_ENABLE_RERANK=true` 后，默认经 `sentence_transformers` 加载本地
  HuggingFace 缓存中的 `BAAI/bge-reranker-base`（需已在 `HF_HOME` 指向的离线缓存中，
  离线环境勿换未缓存模型）；如改用 `SEARCH_RERANK_PROVIDER=ollama`，模型名需改为
  Ollama 已拉取的对应 tag
- 联网搜索默认走 Tavily 在线 API，需确保 `SEARCH_API_KEY` 有效；如网络或配额受限可切换其它 provider
- Function Calling / ReAct 对本地模型的指令遵循能力要求较高，建议充分测试后再开启

### 6.7 会话标题生成配置

会话标题生成相关配置位于 `.env.dev` / `.env.prod`：

```env
# 会话标题自动生成（基于 LLM）
TITLE_GENERATION_ENABLED=true
TITLE_MAX_LENGTH=30
TITLE_FALLBACK_LENGTH=30
# 留空则默认使用 FAST_LLM_MODEL_NAME
TITLE_GENERATION_MODEL=
```

**说明**：
- 启用后，新建会话发送第一条消息时，后端会自动调用本地 LLM 生成会话标题
- 生成失败时会降级为截取用户问题前 `TITLE_FALLBACK_LENGTH` 个字作为标题
- 如需使用更轻量的模型专门生成标题，可设置 `TITLE_GENERATION_MODEL`（如 `qwen2.5:3b-instruct`）

### 6.8 安全配置建议

**生产环境安全建议**:

1. **修改默认密码**: 不要使用默认密码，密码经 Docker Secrets 注入（见 §6.9），轮换时重新生成 secrets 文件即可
2. **设置强 SECRET_KEY**: `SECRET_KEY` 必须设置为长随机字符串，否则后端容器会拒绝启动
3. **限制网络访问**: 仅允许必要的端口对外访问
4. **启用 HTTPS**: 使用 HTTPS 加密传输（见下方 §6.8.1 TLS 终结建议）
5. **配置防火墙**: 使用 ufw 或 iptables 限制访问
6. **定期备份**: 定期备份数据库和 MinIO 数据
7. **最小权限原则**: 为数据库用户分配最小必要权限

#### 6.8.1 TLS 终结建议（W6 #72 / SEC-16）

生产前端 nginx（容器内监听 8080，非 root；宿主映射见 compose）为纯 HTTP，且未启用 HTTP/2 与证书管理。
推荐不在应用容器内配置 TLS，而是由**前置反向代理或 CDN 承担 TLS 终结**：
前置层（Nginx/Caddy/Traefik/云 LB）负责 443 证书与 HTTP→HTTPS 跳转，
经内网 HTTP 转发到 frontend 容器的 8080 端口（宿主映射见 compose，本机因宿主
80 被外部 nginx 服务占用改绑 8080）。应用侧安全头
（X-Frame-Options/X-Content-Type-Options/Referrer-Policy/CSP，W6 #59）
已由 nginx.conf 下发，前置层无需重复添加。

SEC-16 起：CSP 的 `connect-src` 已收敛为 `'self'`（CSP3 已覆盖同源 ws/wss，
同源 SSE/WebSocket 不受影响）；HSTS 由前端 nginx 按请求头
`X-Forwarded-Proto` 条件下发——仅当请求经 HTTPS 抵达时返回
`Strict-Transport-Security: max-age=31536000; includeSubDomains`，明文直连不下发。
因此前置反代**必须**设置转发头，否则 HSTS 不会生效：

```nginx
# 前置反向代理（TLS 终结）关键片段
server {
    listen 443 ssl;
    server_name rag.example.com;
    ssl_certificate     /etc/nginx/certs/fullchain.pem;
    ssl_certificate_key /etc/nginx/certs/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:8080;   # 前端容器宿主映射端口
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;   # ← HSTS 生效前提
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_read_timeout 300s;            # SSE 长连接
    }
}

server {
    listen 80;
    server_name rag.example.com;
    return 301 https://$host$request_uri;   # HTTP→HTTPS 跳转
}
```

若前置层自身也注入 HSTS，需与上述策略保持一致（重复头不会造成危害，
但应避免内网明文场景误下发）；内网/本地调试可继续使用明文 HTTP，
前端 nginx 不会下发 HSTS。

**MinIO 镜像来源说明（W6 #70）**：compose 全栈使用社区 fork
`pgsty/minio:RELEASE.2026-06-18T00-00-00Z`（固定 tag）——MinIO 官方自
2025-10 停发 Docker 镜像并归档仓库，原 `minio/minio` tag 已从 Docker Hub
下架无法拉取。pgsty 为 Pigsty 项目维护的 MinIO 再打包（源码同上游
minio/minio RELEASE.2026-06-18T00-00-00Z，仅重打发行渠道），部署前应按
自身供应链策略审计；切回官方渠道需等待上游恢复发版或改用
`quay.io/minio/minio` 镜像源（若恢复）。

### 6.9 Docker Secrets（凭据文件化）

生产凭据不以明文存放于 `.env.prod`，改由宿主机 `./secrets/` 目录下的文件
经 compose `secrets:` 挂载到容器 `/run/secrets/<名称>`（W2-11）。`./secrets/`
已被 `.gitignore` 忽略，严禁入库。

**生成**：

```bash
# 方式一：从现有 .env.prod 导出存量值（不轮换，用于先行切换部署形态）
pwsh ./scripts/gen_secrets.ps1 -FromEnv .env.prod     # Windows
bash ./scripts/gen_secrets.sh --from-env .env.prod    # Linux

# 方式二：随机生成全部凭据（即完成 W0-2 凭据轮换；已存在的文件跳过）
pwsh ./scripts/gen_secrets.ps1
```

**凭据 → 消费方映射**：

| secrets 文件 | 值的消费方 | 机制 |
|---|---|---|
| postgres_password | postgres 容器（`POSTGRES_PASSWORD_FILE`）、backend、postgres-exporter | 原生 `_FILE` / pydantic secrets_dir / entrypoint 拼接 |
| minio_root_user / minio_root_password | minio 容器（`*_FILE`）、milvus（shell wrapper export）、backend（对应字段 `MINIO_ACCESS_KEY` / `MINIO_SECRET_KEY`） | 原生 / wrapper / secrets_dir |
| redis_password | redis 容器（`command` 内 `cat` 读取）、backend | wrapper / secrets_dir |
| secret_key | backend JWT 签名密钥 | secrets_dir |
| admin_key | backend 管理接口（可为空文件 = 未配置） | secrets_dir |
| search_api_key | backend Tavily 联网搜索（可为空） | secrets_dir |
| metrics_token | backend `/metrics` 鉴权 + Prometheus `authorization.credentials_file` | secrets_dir + 原生 |
| grafana_admin_password | grafana（`GF_SECURITY_ADMIN_PASSWORD__FILE`） | 原生 `__FILE` |

**后端侧机制**：`config.py` 所有配置类启用 `secrets_dir=/run/secrets`（目录
不存在时自动关闭），并通过 `SecretsFirstMixin` 将 secrets source 提到最高
优先级——`/run/secrets/<字段名>` 存在即胜出，`.env.prod` 中的同名键仅作回退
（迁移完成后应从 `.env.prod` 删除凭据键）。本地裸跑/CI/开发容器无该目录，
行为与旧版完全一致。

**切换步骤**：

1. `pwsh ./scripts/gen_secrets.ps1 -FromEnv .env.prod`（导出存量值）
2. 从 `.env.prod` 删除已 secrets 化的凭据键（POSTGRES_PASSWORD /
   MINIO_ROOT_USER / MINIO_ROOT_PASSWORD / MINIO_ACCESS_KEY /
   MINIO_SECRET_KEY / REDIS_PASSWORD / SECRET_KEY /
   ADMIN_KEY / SEARCH_API_KEY / GF_SECURITY_ADMIN_PASSWORD）
3. `./scripts/start-prod.sh`（内置预检：9 个 secrets 文件缺失或为空时拒绝启动；
   注意 backend 镜像需 `--build` 重建才能带上 secrets_dir 逻辑）
4. 轮换凭据 = 更新对应 secrets 文件 + 重启对应服务（Prometheus 的
   metrics_token 每次抓取重读，无需重启）

> 实施注记（2026-09-27 已切换验证）：若 minio 数据卷先于凭据修复创建，root
> 凭据轮换后 milvus/backend 以新凭据连接同一数据卷无数据影响（root 全权限）；
> Grafana 的 `__FILE` 仅在首次初始化 admin 用户时生效，已初始化实例改密码需走 UI。

**/metrics 鉴权（W2-12）**：`metrics_token` 非空时后端 `/metrics` 要求
`Authorization: Bearer <token>`（hmac 常量时间比较），Prometheus 抓取配置
自带同一令牌；令牌为空（本地/开发）时不鉴权。

---

## 7. 监控告警

### 7.1 Prometheus 配置

Prometheus 配置文件位于 `configs/prometheus/prometheus.yml`（开发环境使用 `configs/prometheus/prometheus.dev.yml`），包含：

- **scrape_configs**: 配置监控目标
- **alerting**: 配置告警规则
- **rule_files**: 告警规则文件

**配置示例**:

```yaml
global:
  scrape_interval: 15s
  evaluation_interval: 15s

rule_files:
  - "alerts.yml"

scrape_configs:
  - job_name: 'prometheus'
    static_configs:
      - targets: ['localhost:9090']

  - job_name: 'fastapi-app'
    static_configs:
      - targets: ['backend:8000']

  - job_name: 'postgresql'
    static_configs:
      - targets: ['postgres-exporter:9187']
```

### 7.2 Grafana 配置

Grafana 数据源已自动配置，访问地址：http://localhost:3000

**登录凭证**:
- 用户名: `admin`
- 密码: 见 `.env.dev` (开发) 或 `.env.prod` (生产)

**仪表盘**:
- 当前未预配置仪表盘（`configs/grafana/` 仅包含数据源 provisioning）
- 如需可视化监控指标，请在 Grafana 中手动导入或创建仪表盘（可参考 7.3 节的指标列表）

### 7.3 监控指标

| 指标名称 | 类型 | 说明 |
|----------|------|------|
| `rag_request_total` | Counter | 请求总数 |
| `rag_request_errors_total` | Counter | 请求错误总数 |
| `rag_request_duration_seconds` | Histogram | 请求耗时分布 |
| `rag_active_requests` | Gauge | 当前活跃请求数 |
| `rag_llm_calls_total` | Counter | LLM 调用次数 |
| `rag_llm_call_duration_seconds` | Histogram | LLM 调用耗时分布 |
| `rag_vector_search_total` | Counter | 向量检索次数 |
| `rag_vector_search_duration_seconds` | Histogram | 向量检索耗时分布 |
| `rag_documents_processed_total` | Counter | 文档处理次数 |
| `rag_document_process_duration_seconds` | Histogram | 文档处理耗时分布 |
| `rag_kb_queries_total` | Counter | 知识库查询次数 |
| `rag_strategy_decisions_total` | Counter | 策略决策次数 |

### 7.4 告警规则

告警规则定义在 `configs/prometheus/alerts.yml`：

```yaml
groups:
  - name: fastapi_alerts
    rules:
      - alert: FastAPIHighErrorRate
        expr: rate(rag_request_errors_total[1m]) > 0.05
        for: 1m
        labels:
          severity: warning
        annotations:
          summary: "FastAPI 错误率过高"
          description: "错误率超过 5%，当前值 {{ $value }}"

      - alert: FastAPILatencyHigh
        expr: histogram_quantile(0.95, sum(rate(rag_request_duration_seconds_bucket[5m])) by (le)) > 5
        for: 1m
        labels:
          severity: critical
        annotations:
          summary: "FastAPI 响应延迟过高"
          description: "P95 延迟超过 5 秒，当前值 {{ $value }}s"

      - alert: FastAPIDown
        expr: up{job="fastapi-app"} == 0
        for: 30s
        labels:
          severity: critical
        annotations:
          summary: "FastAPI 服务不可用"
          description: "FastAPI 服务已停止响应"
```

### 7.5 Alertmanager 配置

Alertmanager 配置文件位于 `configs/alertmanager/alertmanager.yml`：

```yaml
global:
  resolve_timeout: 5m

route:
  group_by: ['alertname']
  group_wait: 10s
  group_interval: 10s
  repeat_interval: 1h
  receiver: 'webhook'

receivers:
  - name: 'webhook'
    # 默认未配置真实 webhook 接收端，告警仅在 Alertmanager UI 中展示。
    # 如需启用 webhook 通知，取消下方注释并填写真实 URL，建议设置 send_resolved: true
    # webhook_configs:
    #   - url: 'http://your-webhook-endpoint/alert'
    #     send_resolved: true

inhibit_rules:
  - source_match:
      severity: 'critical'
    target_match:
      severity: 'warning'
    equal: ['alertname', 'dev', 'instance']
```

> **说明**：
> - receiver 名称与 `configs/alertmanager/alertmanager.yml` 保持一致（`webhook`）。
> - `inhibit_rules.equal` 包含 `dev` 标签，用于按环境隔离抑制告警。
> - 启用 webhook 时建议设置 `send_resolved: true`，以便告警恢复时通知接收端。

### 7.6 夜间端到端探针（不在 CI 里，必须自己挂定时任务）

`/health/ready` 只能证明「依赖连得上」。**容器全绿、但模型加载不出来或检索链路坏了**这种情况，
只有真的问一句才能发现，这就是 `/health/e2e` + `scripts/nightly_e2e.sh` 的用途。

它**刻意不接 GitHub Actions**：托管 runner 起不了 11 个容器 + 5.6GB 模型，硬塞进去只会得到
一个永远 skip 的绿灯。`nightly.yml` 里那一步只写一句「本次未执行」，不假装跑过。

前置：生产栈在跑，且有一个管理员身份的 JWT（或 `X-Admin-Key`）。探针每分钟最多 1 次，
默认只问一句，约 3~10s。

> **凭据在哪**：本项目生产凭据走 Docker secrets 文件（`/run/secrets/ADMIN_KEY`），
> **不在环境变量里**。所以 `docker exec backend-prod printenv ADMIN_KEY` 是空的，
> 这不代表没配——先 `ls /run/secrets`。直接用 secrets 里的值跑一次：
>
> ```bash
> docker exec backend-prod sh -c \
>   'curl -s -H "X-Admin-Key: $(cat /run/secrets/ADMIN_KEY)" http://127.0.0.1:8000/health/e2e'
> ```
>
> 返回 200 且 `{"ok":true,...}`；无凭据时应为 403（鉴权生效）。

```bash
# 直连后端端口（8001），不要经 nginx：nginx 只代理 /api/，/health/* 会落到 SPA 的
# try_files 返回 index.html —— HTTP 200 + text/html，看起来成功，其实什么都没测。
E2E_TOKEN=<管理员 JWT> ./scripts/nightly_e2e.sh
# 应急通道（require_admin 的第二条路，不需要登录）：
E2E_ADMIN_KEY=<X-Admin-Key> ./scripts/nightly_e2e.sh
```

退出码：`0` 通过 · `1` 探针失败（503 / 业务不通）· `2` 缺凭据或被限流（没跑）· `3` 服务不可达或
请求被 SPA 接走。`2` 和 `3` 都不是通过——把跳过当绿灯，比没有这条检查更糟。

挂定时任务：用 `scripts/nightly_e2e_prod.sh`，**不要**把密钥写进 crontab。

```bash
# Linux / macOS
crontab -e
30 2 * * * /path/to/repo/scripts/nightly_e2e_prod.sh >> /path/to/repo/logs/cron.log 2>&1
```

```powershell
# Windows：每天 02:30（普通用户 PowerShell 即可）
$action  = New-ScheduledTaskAction -Execute "C:\Program Files\Git\bin\bash.exe" `
           -Argument '-lc "/c/path/to/repo/scripts/nightly_e2e_prod.sh"' `
           -WorkingDirectory "C:\path\to\repo"
$trigger = New-ScheduledTaskTrigger -Daily -At 2:30am
$set     = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries
Register-ScheduledTask -TaskName "RAG-Nightly-E2E" -Action $action -Trigger $trigger -Settings $set
```

包装脚本做三件事，都是踩过才写的：

| 行为 | 为什么 |
|---|---|
| 每次运行从 backend 容器现取 `ADMIN_KEY`，只在内存/环境变量里存在 | 把 Key 复制进 crontab 或第二份 `.env`，就是「旧 Key 躺在备份里」那类问题的来源 |
| 容器不健康直接 `exit 3` | 否则「Docker 没开」会被记成「业务不通」，几天后没人再信这个告警 |
| 容器内没配 `ADMIN_KEY` → `exit 2` | 配置问题不该伪装成探针失败 |

**429 不是故障。** `/health/e2e` 每 60s 只允许一次；撞上时脚本等 65s 重试一次，仍被限流则记
`THROTTLED_SKIP` 并 `exit 2`。2026-11-12 实测：手动跑一次后立刻再跑，走的正是这条路径
（`THROTTLED 429` → 65s → `OK latency_ms=859`）。

> **2026-11-12 首次挂上并实测**：计划任务 `RAG-Nightly-E2E`，手动触发 `LastTaskResult=0`，
> 日志 `OK {"ok":true,"latency_ms":859,...}`。此前 `logs/nightly-e2e.log` 不存在——
> 脚本写了半个月，一次都没跑过。
>
> 注意 latency 差异：**冷启动 8.2s，热态 0.86~0.91s**。第一次 8.1s 是模型首次加载，
> 不是故障；判断探针是否变慢要用热态基线。

日志写在 `logs/nightly-e2e.log`，自动保留最近 500 行。失败时先看这一行：
`FAIL 503 {"stage":"model_unreachable"}` 表示当前路由指向的模型服务没起（`error` 里带 `type@base_url`，能看出该去看 Ollama 还是 LM Studio），不是代码问题。

---

### 7.7 账号与密钥轮换（结项遗留三项的做法）

这一节存在的原因很具体：结项报告里挂了三条 owner 项（管理员密码、两个测试账号、Tavily Key），
挂了很久没做。复查发现**不是没人想做，是做不到**——全仓没有 `/change-password` 接口，
`create_admin.py` 也只能建号/提权，改密码得手写 SQL 并自己算 bcrypt。
2026-11-09 补了 `--set-password`，这三件事才变成可执行动作。

#### 1. 轮换管理员密码

```bash
# 容器内执行；密码用环境变量传，不进 shell 历史、不回显
docker exec -e CREATE_ADMIN_PASSWORD='<新密码>' backend-prod \
  python scripts/create_admin.py --username ops-admin --set-password
```

三重防呆：账号不存在报错、**新密码与当前相同则拒绝**（防止「以为轮换了其实没变」）、
强度不足拒绝。输出里永远不含密码。

**已知边界**：已签发的 JWT 不会被吊销，最迟 `ACCESS_TOKEN_EXPIRE_MINUTES`（默认 60）后自然失效。
要立刻踢掉在线会话只能重启后端——单管理员场景下可以接受，但不是零窗口。

#### 2. 停用验证账号

本项目**没有 `is_active` 列**，所以「停用」= 把 `password_hash` 换成一个随机值并丢弃它：
账号还在（审计、历史数据不受影响），但任何人都无法再登录。恢复用第 1 步的 `--set-password`。

```bash
docker exec -i backend-prod python -W ignore - <<'PY'
import asyncio, secrets
from sqlalchemy import select
from src.database import async_session_maker
from src.models import User
from src.auth import hash_password

TARGETS = ["test2", "smoke_deploy"]   # 按需改

async def main():
    async with async_session_maker() as db:
        rows = (await db.execute(select(User).where(User.username.in_(TARGETS)))).scalars().all()
        for u in rows:
            u.password_hash = hash_password(secrets.token_urlsafe(48))  # 口令未存，即不可恢复
            print(f"{u.username}: 已锁定")
        await db.commit()

asyncio.run(main())
PY
```

验证（必须两个都是 401）：

```bash
docker exec backend-prod sh -c 'curl -s -o /dev/null -w "%{http_code}\n" -X POST \
  http://127.0.0.1:8000/api/auth/login -H "Content-Type: application/json" \
  -d "{\"username\":\"test2\",\"password\":\"随便填\"}"'
```

#### 3. 轮换 Tavily Key

密钥在 `secrets/search_api_key`（Docker secrets 注入，不是环境变量；`printenv` 查不到，
别据此判断「没配」——见 §6.9）。

1. 在 Tavily 控制台吊销旧 Key、建新 Key；
2. 覆盖 `secrets/search_api_key`（只写新值，无引号无换行）；
3. `docker compose -f docker-compose.yml --env-file .env.prod up -d backend`（secrets 在启动时读取，改文件不生效）。

**轮换后必须清理旧副本**，否则等于没轮换。已知的旧副本位置：

| 位置 | 说明 |
|---|---|
| `backups/.env.prod-*` | 早期整份环境变量备份（已被 `.gitignore` 忽略，未进仓库） |
| 知识库文档 | `backups/minio_*/documents/*/source.md` 里出现过 `SEARCH_API_KEY` 字样，**是否含真实值未确认** |

自查（只输出文件名，不打印密钥）：

```bash
grep -rlF "$(cat secrets/search_api_key)" backups/ docs/ 2>/dev/null
```

有输出就说明旧 Key 还躺在文件里：删掉对应备份，或把备份移出这台机器（密码管理器 / 加密卷）。

### 7.8 BM25 词表与稀疏索引（重建、迁移与回滚）

#### 为什么单独成节

2026-11-09 发现生产稀疏通道**长期空转**：`documents` 集合 532 条切片，词表却是在
5 条删除演练文本上拟合的（59 个词）。查询「混合检索」「重排序」时查询向量全零，
`search_sparse` 直接跳过 → 混合检索退化 dense 单通道，**整个过程没有任何报错**。

根因是两条，缺一不可：

1. 词表落在 `/app/src/data/bm25`，属于**镜像层**：构建机上的小语料词表被一起打进镜像，
   每次重建容器都会把线上词表覆盖回去；
2. 服务把「词表文件存在」当成「词表可用」，从不校验它和语料规模是否匹配。

#### 现状（已修）

- 词表目录：`MILVUS_BM25_VOCAB_DIR=/app/data/bm25/prod`（dev 为 `/app/data/bm25/dev`），
  落挂载卷，重建镜像不再带走；`backend/.dockerignore` 同时排除 `src/data/bm25/`。
  分 prod/dev 子目录是因为两套 compose 共用 `./backend/data` 这一个 bind mount。
- 启动告警：`corpus_size * 10 < 集合行数` 时记一条 `milvus.bm25_vocab.underfitted`
  （reportable），日志里带 `corpus_size` 与 `collection_rows`，并直接给出重建命令。
- 重建工具：`backend/scripts/rebuild_sparse_index.py`（默认预演，`--commit` 才写）。

#### 重建流程

```bash
# 1. 预演：只读，报告新旧词表的存量覆盖率与查询词覆盖率
docker exec backend-prod python scripts/rebuild_sparse_index.py \
  --probe "混合检索" --probe "备份恢复"

# 2. 执行：备份旧词表 → 落盘新词表 → 全部切片按原 id upsert（携带原 dense 向量）
docker exec backend-prod python scripts/rebuild_sparse_index.py --commit \
  --probe "混合检索" --probe "备份恢复"

# 3. 重启：运行中的进程仍持有旧词表，不重启不会生效
docker restart backend-prod
```

脚本的自保护（任一不满足即 exit 2，拒绝写入）：集合为空或少于 20 行、没有
`sparse_embedding` 字段、主键重复、dense 维度不一致、重拟合词表少于 50 词、
新词表算出的非空向量反而更少。写入后校验行数不变（upsert 不能变成 insert），
并用切片自身内容做稀疏自检索，3 条里至少 2 条要命中自己。

**为什么必须重算 sparse**：词表换了，词到维度的映射全变，只改词表文件会让存量向量
落在错误维度上——比不修更糟。**为什么必须带原 dense 向量**：Milvus 没有局部更新，
upsert 要提供全部字段；重算 dense 既慢，又会把「向量漂移」混进这次只该改稀疏通道的变更里。

#### 回滚

旧词表在同一目录留了备份（`bm25_documents.json.bak.<时间戳>`）：

```bash
docker exec backend-prod sh -c 'ls -l /app/data/bm25/prod/'
```

回滚必须**同时**恢复词表与重算向量：把备份词表当作当前词表、再跑一次 `--commit`
（脚本会以它为「旧词表」并重算出配套向量）。只换文件不重算，等于把维度映射错位。

#### 实测（2026-11-09）

| 指标 | 修复前 | 修复后 |
|---|---|---|
| 词表 `corpus_size` / 词数 | 5 / 59 | 532 / 3106 |
| `avgdl` | 138.8 | 49.64 |
| 存量向量平均非零维 | 3.9 | 38.1 |
| 「混合检索」查询向量非零维 | **0** | 2 |
| 「重排序」 | **0** | 2 |
| 「备份恢复」 | **0** | 2 |
| 稀疏检索 top1 分（混合检索） | 无结果 | 8.53 |

532 条 upsert 后行数 532→532，自检索 3/3 首位命中。

**「非空率」是骗人的**：旧词表下 532 条存量向量也是 100% 非空——它们命中的是
「文档/内容」这类高频词，没有区分度。判断稀疏通道是否工作要看**查询向量的非零维**，
不要看存量向量的非空比例。

#### 文档更新后重灌（2026-11-10）

知识库不会自己跟着仓库文档走。2026-11-10 盘点发现生产仍是 **11-04 入库的 532 块**，
而同样 4 篇文档在仓库里已经切出 **606 块**：

| 文档 | 生产(11-04) | 仓库现在 | 块数 |
|---|---|---|---|
| architecture.md | 19903 B | 19903 B | 71 → 71（未变） |
| monitoring.md | 18036 B | 18036 B | 67 → 67（未变） |
| deployment.md | 57681 B | 70654 B | 296 → 332 |
| backup-restore.md | 28275 B | 44635 B | 98 → 136 |

两篇未变文档在**同一镜像、同一参数**下块数逐一对上，说明切分器没漂移，
差异全部来自内容更新。回答基于旧版文档是**正确性**问题，必须重灌。

```bash
# 1. 预演：解析新源文件、报块数对比，不写任何数据
docker cp docs/guide/deployment.md backend-prod:/tmp/deployment.md
docker exec backend-prod python scripts/reingest_documents.py \
  --doc deployment.md=/tmp/deployment.md

# 2. 执行：备份旧正文 → 覆写对象存储 → 删旧向量并校验归零 → 重新解析写入
docker exec backend-prod python scripts/reingest_documents.py \
  --doc deployment.md=/tmp/deployment.md --commit

# 3. 词表重拟合 + 重启（新块里的新词不在旧词表内）
docker exec backend-prod python scripts/rebuild_sparse_index.py --commit
docker restart backend-prod
```

**两个必须知道的实现事实**（脚本已按此实现，手工作业时同样成立）：

1. 切片 id 是 `uuid.uuid4()`，不是内容哈希，`add_documents` 只追加不覆盖 ——
   **不先删旧向量就会叠加一整份重复块**，检索命中后再去重也补不回来。
2. `process_document` 读的是 `doc.file_path`（`minio://...`），**不是仓库磁盘**。
   只改仓库文件再触发索引，读到的还是旧正文；必须先覆写同一个对象键。

脚本的自保护（任一不满足即 exit 2）：文档不存在或同名多篇、新块数为 0、
新块数不到现状一半（疑似拿错文件，确属删减用 `--allow-shrink`）、备份失败、
删除后仍有残留向量。写入后校验「集合内该文档行数 == 新块数 == `documents.chunks_count`」。

**实测（2026-11-10）**：332 / 136 块，总行数 532 → 606，逐篇行数与记录一致；
词表 `corpus_size` 532 → 606、词数 3106 → 3633（+531 个新词，多为新章节里的
数字与命令片段），606 条 upsert 后行数不变、自检索 3/3 首位命中。
`heading_path` 里出现 `7.8 BM25 词表与稀疏索引`——这一节在旧索引里根本不存在，
是「重灌真的生效」最直接的证据。

**注意**：重灌的收益是**正文正确**，不是检索指标变好。选三个只存在于 §7.8 的事实去问，
答案都在新块里；但真正的泛问失败（术语缺口、表格挤占）与本次无关，别把两笔账混起来。

#### backup-restore.md 第二次重灌（2026-11-24）：清掉空壳 + 一次真实事故

改了两处正文：§7.3 演练记录里「问题固定为『备份怎么恢复？恢复后要确认什么？』」的复述句
（它字面重合、没有答案，曾以 0.746 排第一），以及 §7.3 标题与表头挤在同一行
（`### 7.3 演练记录| 日期 | ...`，导致 `heading_path` 被表格污染、表格丢表头）。
136 → 140 块，总行数 606 → 610。

**事故**：第一次 `--commit` 删完旧向量后**写入 0 块**，文档被置 `failed`、切片清零。
根因是脚本进程不复用 Web 进程的在线 registry，`get_embeddings()` 退回 legacy env（Ollama，
本机已卸载）——预演阶段只解析文本不嵌入，所以预演完全看不出这个问题。
第二次换对 provider 后又被 LM Studio 的瞬时 500 打断（同批 embedding 并发，bge-m3 冷启动）。
第三次成功。

已修：`reingest_documents.py` 在**任何写操作之前**先 `model_manager.load_from_db()`，
失败直接 exit 2；执行时打印 `模型 : source=database`，看到这行才说明走的是在线配置。

这次没丢数据靠的是脚本自带的 ① 旧正文备份 + 对象存储原文仍在；但**「预演通过」不代表
「执行能成」**——预演不嵌入，这是它覆盖不到的那一段。

#### 仍未做

迁到 Milvus **原生 BM25**（服务端 `Function`，2.6.17 已支持）：没有客户端词表，
IDF 由服务端按全量语料计算，天然不会出现「词表冻结」。代价是 schema 变更 + 全量重建，
属于一次独立迁移，不是本次的补救措施。

### 8.1 Ollama 服务未启动

**问题**: `ollama list` 命令失败

**解决方案**:

```bash
# 启动 Ollama 服务
ollama serve

# 后台启动（Linux）
nohup ollama serve > /var/log/ollama.log 2>&1 &

# 设置自启（Linux）
systemctl enable ollama
systemctl start ollama

# 检查服务状态
ollama list
```

### 8.2 PostgreSQL 连接失败

**问题**: 后端无法连接到数据库

**检查事项**:

| 检查项 | 开发环境命令 | 生产环境命令 |
|--------|-------------|-------------|
| 服务状态 | `docker-compose -f docker-compose.dev.yml ps postgres` | `docker-compose ps postgres` |
| 连接参数 | 检查 `.env.dev` | 检查 `.env.prod` |
| 端口占用 | `netstat -tlnp` 过滤 5433 | `netstat -tlnp` 过滤 5434 |
| 密码验证 | `docker exec -it postgres-dev psql -U dev_user -d app_dev` | `docker exec -it postgres-prod psql -U prod_user -d app_prod` |

**解决方案**:

```bash
# 开发环境修改数据库密码
docker exec -it postgres-dev bash
psql -U dev_user -d app_dev
ALTER USER dev_user WITH PASSWORD 'new_password';

# 生产环境修改数据库密码
docker exec -it postgres-prod bash
psql -U prod_user -d app_prod
ALTER USER prod_user WITH PASSWORD 'new_password';
```

### 8.3 前端无法连接后端

**问题**: 前端页面无法访问 API

**检查事项**:

| 检查项 | 说明 |
|--------|------|
| 后端服务状态 | 检查 `start.py` 是否运行 |
| 代理配置 | `vite.config.js` 中的 proxy 配置 |
| CORS 配置 | 后端是否允许前端域名 |
| 端口访问 | 8000 端口是否可访问 |

**解决方案**:

```bash
# 检查后端服务
curl http://localhost:8000/health

# 检查前端代理配置
cat frontend/vite.config.js
```

### 8.4 模型拉取失败

**问题**: `ollama pull` 失败

**解决方案**:

```bash
# 手动拉取模型
ollama pull qwen3:4b
ollama pull qwen2.5:3b-instruct
ollama pull bge-m3:latest

# 查看已安装模型
ollama list
```

### 8.5 Milvus 连接失败

**错误信息**: `"service unavailable: internal: Milvus Proxy is not ready yet"`

**解决方案**:

```bash
# 等待 Milvus 服务完全启动
sleep 60

# 开发环境检查 Milvus 状态
docker-compose -f docker-compose.dev.yml logs milvus-standalone | findstr "Proxy is ready"

# 生产环境检查 Milvus 状态
docker-compose logs milvus-standalone | findstr "Proxy is ready"

# 重启 Milvus 服务（使用 Compose 服务名）
docker-compose -f docker-compose.dev.yml restart milvus-standalone

# 检查 MinIO 日志（使用 Compose 服务名）
docker-compose -f docker-compose.dev.yml logs minio
```

### 8.6 Redis 连接失败

**问题**: 后端日志显示无法连接 Redis，联网搜索缓存失效

**解决方案**:

```bash
# 检查 Redis 容器状态
docker-compose -f docker-compose.dev.yml ps redis
docker-compose ps redis

# 查看 Redis 日志（使用 Compose 服务名）
docker-compose -f docker-compose.dev.yml logs redis

# 测试 Redis 连接
docker-compose -f docker-compose.dev.yml exec redis redis-cli ping
```

**注意**：Redis 连接失败不会阻塞主流程，系统会回退到无缓存模式运行。

### 8.7 配置不一致

**问题**: 环境变量配置为空或不一致

**解决方案**:

```bash
# 检查开发环境配置
cat .env.dev

# 检查生产环境配置
cat .env.prod

# 确认没有多余的 .env（本仓库不使用该文件，其存在会被部分工具误读）
ls -la .env 2>/dev/null || echo "无 .env，符合预期"
```

### 8.8 环境切换失败

**问题**: 切换环境后服务无法启动

**解决方案**:

```bash
# 1. 确保当前环境已完全停止
# 开发环境：
docker-compose -f docker-compose.dev.yml down

# 生产环境：
docker-compose down

# 2. 检查端口占用
netstat -tlnp | findstr "5433 6379 8000 9000 9001 19530"

# 3. 重新启动目标环境
.\scripts\start-dev.bat
# 或
.\scripts\start-prod.bat

# 4. 检查服务状态
docker-compose ps
# 或
docker-compose -f docker-compose.dev.yml ps
```

### 8.9 内存不足

**问题**: 模型运行时内存不足

**建议配置**:

| 模型 | 建议内存 |
|------|----------|
| 7B 模型 | 8GB+ |
| 13B 模型 | 16GB+ |
| 33B 模型 | 32GB+ |

**优化方案**:
- 使用量化模型（如 `q4_K_M`）
- 调整 uvicorn `--workers` 数量
- 增加交换空间

```bash
# 创建交换空间
fallocate -l 4G /swapfile
chmod 600 /swapfile
mkswap /swapfile
swapon /swapfile
```

### 8.10 文档上传失败

**问题**: 上传文档时返回 500 错误

**检查事项**:
- MinIO 服务状态
- 文件大小限制
- 文档格式支持

**解决方案**:

```bash
# 开发环境检查 MinIO 状态
docker-compose -f docker-compose.dev.yml logs minio

# 生产环境检查 MinIO 状态
docker-compose logs minio

# 检查后端日志
docker-compose logs backend

# 检查文件大小限制
cat backend/src/config.py | findstr MAX_FILE_SIZE
```

---

### 7.9 检索增强开关（折叠 / 邻块回填 / 答案采样温度）

三个开关都**默认关闭**，验证数据见 `docs/benchmarks/neighbor-expand-2026-11-12.md`。

| 配置 | 默认 | 作用 | 实测 |
|---|---|---|---|
| `KB_TABLE_FOLD_ENABLED` | false | RRF 之后把同表行级块折叠成 1 席（重排只能排序不能换人，必须在这里换人） | 离线 24 题概览 0.556→0.597 |
| `KB_NEIGHBOR_EXPAND_ENABLED` | false | 给入选块补同文档 `chunk_index ± 1`（**只补同章节**） | 线上上下文 0.500→0.604 |
| `KB_NEIGHBOR_EXPAND_BUDGET_CHARS` | 2000 | 回填总字符预算（含原地块）；1200 性价比拐点 / 2000 收益拐点 | 见上 |
| `KB_ANSWER_TEMPERATURE` | **0.1**（设 `None`/留空 = 跟随模型 0.8） | 知识库答案采样温度 | 0.1 四轮概览 9~11 点；0.8 四轮 8~13 点 |

**为什么默认关闭**：折叠+回填把上下文覆盖率抬了 10.4pp，但答案侧「概览 +2 点 / 细节 −2 点、
总量持平」。多塞 3~5 块要付噪声与 prefill，换 0 个事实点不划算。要打开，先解决
「上下文进得去、答案写不出」的转化率问题。

**为什么温度默认 0.1**：0.8 的问题在方差不在均值。生产设置下（折叠/回填均关）同口径对照：
默认温度 8.33/30、9.67/18、答案均值 364 字符；T=0.1 是 9/30、11/18、答案均值 308 字符——
低温答案更短、覆盖率反而更高。而 0.8 连跑四轮，概览在 8~13 点之间跳（1 点 = 3.3pp），
用户侧表现就是「同一个问题问两次，条目数不一样」。

**0.1 不是完全可复现**：四轮 T=0.1 的概览落在 9~11 点，同配置两轮仍可能差 1 点（3.3pp）。
要逐位复现还得同时固定 seed（`ChatOllama` 支持，本项目未做）。所以**判定生成侧改动时，
差异小于 2 点（约 7pp）不能当结论**——这条是从「以为 0.1 就一劳永逸」的误判里纠正来的。

**评测时的温度**：新部署已默认 0.1，无需再显式传参；要复现历史报告（那些是 0.8 跑的）
才需要 `-e KB_ANSWER_TEMPERATURE=` 留空。

```bash
docker exec backend-prod \
  python scripts/probe_answer_quality.py --kb <kb_id> --flush-cache --save-answers \
  --report /app/data/answer-quality.json
```

不固定温度的话，同一配置重跑的答案覆盖率会差 15pp —— 任何生成侧的 A/B 都会被噪声淹没。
两份报告对比用 `scripts/analyze_answer_gap.py --arms 名=路径 ...`（池化 + 宽松口径，
能把「措辞不同」和「真没写」分开）。

### 7.10 切换模型 provider（Ollama → LM Studio / 任意 OpenAI 兼容）

**先说结论：不需要改代码，也不需要改 env。** Provider 抽象支持
`ollama` 与 `openai_compatible`（LM Studio、vLLM、DeepSeek、OpenAI 都属后者），
配置优先级是 **DB（管理页/管理 API）> `MODEL_REGISTRY_FILE` JSON > `OLLAMA_*` legacy**。
详见 [model-provider-registry-2026-10.md](../design/model-provider-registry-2026-10.md)。

**为什么“改不了模型”这个印象会存在**：一旦 DB 里没有 provider、也没配 registry 文件，
运行时就走 legacy 路径——模型名写死在 `OLLAMA_MODEL_NAME` / `FAST_LLM_MODEL_NAME` /
`EMBEDDING_MODEL_NAME` 三个 env 里，那时确实只能改 env。查当前走哪条路：

```bash
docker logs backend-prod 2>&1 | grep "模型注册表已加载"
# source=legacy-env  → 走 env（下面第 3 步就是把它换成 DB）
# source=database    → 已在用 DB 配置
```

**切换步骤**

1. **LM Studio 侧**：加载一个 chat 模型 + 一个 embedding 模型；打开
   Developer → Local Server（默认 `1234`）；**必须允许局域网访问**——
   容器是经 `host.docker.internal` 连的，只绑 `127.0.0.1` 时容器连不上。

2. **四项检查**（在容器里跑，才等价于后端看到的网络）：

   ```bash
   docker exec backend-prod python scripts/check_model_endpoint.py \
     --base-url http://host.docker.internal:1234/v1 \
     --chat-model <chat 模型 id> --embedding-model <embedding 模型 id>
   ```

   它把“能用”拆成连通性 / 模型列表 / 生成 / 向量维度四项，各自可单独失败。
   **第 4 项是本项目特有的坑**：现有语料是 `bge-m3` 的 **1024 维**，换成 768 维的
   embedding 不会报错，只会让检索静默返回空。

3. **写入配置**：设置页「模型服务」，或管理 API
   `POST /api/admin/models/providers` → `POST .../deployments` →
   `PUT .../routes` → `POST .../apply`。`apply` 是**热更新**
   （`model_manager.apply_registry_config`），不写文件、不重启。

4. **验收**：`GET /health/detail` 的 `model` 项应为 `healthy`；
   `GET /health/e2e` 应返回 200。若返回 503 且 `stage=model_unreachable`，
   `error` 里带 `type@base_url`，能直接看出该去看哪个服务。

**向量维度变了怎么办**：必须重灌语料（`scripts/reingest_documents.py`），
并用 `POST /api/admin/models/index/rebuild` 重建索引；`apply` 前会先过
`embedding_migration` 的一致性检查，不一致直接 409，不会让你半途切换。

**回滚**：DB 配置是覆盖式的，`PUT /routes` 换回原路由再 `apply` 即可回到旧 provider；
legacy 路径始终保留，删掉 registry 文件与 DB 配置就退回 env。

#### 7.10.1 要不要让终端用户自己选模型

路由配好之后，所有用户看到的是同一条 `answer` 路由。想让用户能选，逐模型打开：
模型服务页的模型表单勾「允许用户选择」，或
`PATCH /api/admin/models/deployments/{id}` 带 `{"user_selectable": true}` → `apply`。

- **默认关闭**（迁移 `a7b8c9d0e1f2`，`server_default=false`）：升级不会改变任何现有行为，
  开放哪些由管理员决定。云端按量计费的模型尤其不要随手开。
- 只有同时具备 `chat` 能力的模型会出现在选择器里；embedding / rerank 即便勾了也不出现。
- 用户端看到的是 `GET /api/models/available`（只需登录，不含 provider / 单价），
  对话页输入框工具条最左侧就是选择器；只有一个可选项且它就是默认模型时不显示。
- 用户的选择存在浏览器本地（按用户隔离），**没有**写入用户表：这是前端偏好，
  不跨设备同步。要跨设备统一再加用户级字段。
- **深度思考开关按「思考可控性」启用**，判定字段是 `thinking_control`：

  | 取值 | 含义 | 界面 |
  |---|---|---|
  | `off` | 模型不会思考 | 置灰「深度思考·不支持」 |
  | `switchable` | 能开能关 | 可点，默认关 |
  | `always_on` | 会思考但关不掉 | 置灰「深度思考·始终开」 |

  判断依据是**逐模型的事实**，不是全局 `OLLAMA_SUPPORTS_THINKING`——后者只说明这个部署
  接受思考参数。同 provider 下 qwen3 会思考、qwen2.5 不会，而 qwen3 在 LM Studio 上
  又关不掉：三种情况在界面上必须是三种表现，不能被一个布尔压平。切到不可控的模型时
  开关自动复位为关；服务端 `should_think` 同样兜底（`off` 强制关、`always_on` 不发参数），
  所以绕过 UI 直接调接口也不会造成「以为关掉了」。

  **可控性怎么声明**：`model_deployments.reasoning_control`（默认 `auto`）。
  `auto` 只在协议明确时判为可关（Ollama 的 `think`）；`openai_compatible` 默认判为
  `always_on`，因为兼容端点五花八门且普遍静默丢弃不认识的字段。确认端点真的照做之后，
  把它改成 `switchable`（管理面 `PATCH /api/admin/models/deployments/{id}` 带
  `{"reasoning_control": "switchable"}` + `apply`），届时平台会对 `think=False`
  **同时**发送 `chat_template_kwargs.enable_thinking=false` 与 `reasoning_effort="none"`：
  前者给 vLLM/SGLang 的 Qwen3，后者给 LM Studio 的 Qwen3.5（2026-12-24 实测
  qwen3.5-4b 发 `reasoning_effort="none"` → reasoning_tokens=0，而 `enable_thinking`
  仍被忽略；同一端点上的 qwen3-4b 两者都不认）。因为认不认逐模型、逐运行时而变，
  所以必须按模型确认后显式声明，不能把 `openai_compatible` 整体判成可关。
  o1/o3/o4 走 `reasoning_effort`。

  **当所选模型都不可控时（LM Studio 上的 qwen3-4b 就是这样）**：开关恒为灰，此时产品上
  退化成「用模型当档位」——选择器选项直接标出 `· 会思考` / `· 直答`，
  「选模型」即「选要不要思考」。这不是妥协的文案，而是事实：思考能否关闭
  由推理服务决定，模型选择是这个部署里唯一可用的开关。可选模型恰好两个且档位不同时，
  控件从下拉换成「点击即切」的档位按钮（一次点击换档，不用打开-选择-收起）；
  多于两个、或两个都是同一档位，仍用下拉。

  实测记录（LM Studio，qwen3-4b，`temperature=0`、每个用例换问句以排除缓存）：

  | 请求体 | reasoning_tokens |
  |---|---|
  | 不发 | 188 |
  | `chat_template_kwargs: {enable_thinking: false}`（`/v1` 与 `/api/v0` 都试过） | 130 |
  | `reasoning_effort: "none"` | 283 |
  | 提示词追加 `/no_think` | 314 |

  全部照样思考 → qwen3-4b 只能判 `always_on`（模型换一个、运行时换一版，结论就可能变：
  见下方 qwen3.5）。要让开关真正可用，需要端点认参数：LM Studio 的 qwen3.5 认
  `reasoning_effort="none"`、`llama-server`（`--jinja`）与 vLLM/SGLang 认
  `chat_template_kwargs`、Ollama 认 `think`；确认后把该模型的 `reasoning_control`
  改成 `switchable`，界面立刻变可点，适配器对 `think=False` 两个字段都发。

  2026-12-24 复测（同一台 LM Studio，模型换成 `qwen3.5-4b`，`temperature=0`）：

  | 请求体 | reasoning_tokens |
  |---|---|
  | 不发 | 191（默认思考） |
  | `chat_template_kwargs: {enable_thinking: false}` | 169（仍被忽略） |
  | `reasoning_effort: "none"` | **0（生效）** |
  | `reasoning_effort: "low"` | 191（仍思考） |

  → qwen3.5-4b / qwen3.5-9b 因此可以声明为 `switchable`；`low` 不等于关闭。

**两个失败语义要分清**：

| 时机 | 行为 |
|---|---|
| 选的时候不可用（不存在/未开放/非 chat） | 请求返回 **400**，让用户改 |
| 选的时候可用、生成时该模型失败 | 由默认路由模型接手，`end.model_fallback=true`，答案下方提示「所选模型暂时不可用」 |

后者由 `ChatModelGroup` 的逐 target 尝试实现（用量与熔断也按 target 记，成本不会串到默认模型）；
`last_served_index` 记录实际服务的模型，`end.model_id` 回传。不做这件事的话，
「用户以为在用 A、实际是 B 答的」将无从发现。

**归因怎么存**：按消息写进 `sessions.messages[].generation`（版本化块，见
`src/services/message_payload.py`），存的是**快照**（上游模型名 + 展示名 + 协议族），
不是只存 id——否则管理员改了 deployment，历史回看会「说现在的话」。
历史消息没有这个块表示「未记录」，不要当成「用了默认模型」。
**统计不要查这张表**：`model_usage_daily` 才有按天的 provider × model × task 聚合（含 tokens 与成本）。
两条管道 id 同源（都是部署 id），能按 `(date, model_id, task)` 对账；但用量按天聚合、没有
message_id，**单条消息的成本无法回答**——这是 2026-11-17 的明确取舍，不是待修复的缺陷
（决策与重评条件见 `docs/design/model-provider-registry-2026-10.md` §13）。

### 7.11 本地推理服务的冷启动与并发加载（LM Studio 实测，2026-11-23）

本机 LM Studio 上量到的三个事实，决定了本地模型该怎么放：

| 场景 | 结果 | 说明 |
|---|---|---|
| 单个模型连打 5 次（3B） | **5/5 成功**，首次 3.9~6.4s，之后 0.08s | 首次是加载，不是推理 |
| 清空驻留后，7B / Qwen3 / 3B / bge-m3 **同时**请求 | **3/4 失败**：`InternalServerError` 500 + `Failed to load model` 400 | 只有抢到加载权的那个成功 |
| 三个 chat 模型都 `lms load` 常驻后，重跑同一并发探针 | **4/4 成功** | 无加载窗口，就不再 500 |

根因不是模型本身：**LM Studio 不能并发加载模型**——落在加载窗口里的请求直接 500
（不是排队等一等）。串行加载是可以的（实测 7B 驻留时再加载 3B 能成），但两个模型会
互相挤占内存，加载时间从 3.9s 涨到 5.9~6.4s。而一次真实问答恰好要三个模型接力——
embedding（意图分类）→ 3B（意图路由）→ 7B（生成）——所以**冷启动后的第一个问题最容易踩到**，
而且它不报错，只是静默降级成 `direct_llm`：

```
意图路由 LLM 调用超时 timeout=15.0
意图路由: mode=direct_llm, reason=LLM 路由失败，降级为直接回答
```

「降级成直接回答」意味着**这一轮绕过了知识库检索**，用户只看到「回答没有引用来源」。

实测（2026-11-23，冷启动 + 显式选知识库）确认这条链路是通的：`意图路由: mode=hybrid`、
`answer_type=knowledge_base`、`sources=3`——即冷启动不再吃掉检索。代价是首字延迟，
冷启动那一轮检索 7.7s、生成 17.7s。

#### 7.11.1 超时值必须大于冷加载时间

`INTENT_ROUTER_LLM_TIMEOUT` 默认已由 5.0 提到 **15.0**（`backend/src/config.py`）。
因为 3B 冷加载实测 **3.9~6.4s**（空闲 3.9s；7B 同时驻留、内存吃紧时 5.9~6.4s）：
5 秒这条线正好跨在冷加载时间上，于是「有时降级、有时不降级」——间歇性故障最难查，
用户只看到「这次回答怎么没引用来源」。也不要盲目调大——2026-10 曾有 60s 版本，
首字延迟被拖到 105s。15s 覆盖冷加载上限（~6.4s）+ 一次慢推理（~4s）。

#### 7.11.2 要不要常驻：先算显存账

| 模型 | 占用 |
|---|---|
| `qwen2.5-3b-instruct` | 1.93 GB |
| `qwen2.5-7b-instruct` | 4.68 GB |
| `qwen3-4b` | 2.50 GB |
| `text-embedding-bge-m3` | 1.16 GB |
| **合计** | **约 10.3 GB** |

**判据：可用显存（或统一内存）≥ 11 GB 才考虑全常驻。** 本机是 RTX 3050 Laptop
**4 GB 显存 / 15.7 GB 内存**，三个模型加起来放不下——强行 `lms load` 全部只能靠
内存/CPU 兜着跑，实测 Qwen3 单次从 1.5s 涨到 11.5s，且内存只剩 1.6 GB 余量。
这种机器上正确的取向是**减少同时驻留的模型数量**（例如把 `intent_router` /
`query_rewrite` / `title_generation` 全指到主回答模型，让一轮请求只涉及
「一个 chat + 一个 embedding」），而不是硬常驻。

显存够的机器这样做（`ttl` 单位秒，设大以避免闲置后回到冷态）：

```bash
lms load qwen2.5-7b-instruct --ttl 86400
lms load qwen2.5-3b-instruct --ttl 86400
lms load qwen3-4b          --ttl 86400
lms ps                     # 确认 TTL 与驻留列表
```

LM Studio 界面里对应的是 Developer → Server Settings 的 JIT / TTL 选项；关掉自动卸载
等价于「常驻」。**改完要复验**：`docker exec backend-prod python scripts/check_model_endpoint.py ...`
四项全绿，再发一条消息看 `end.model_fallback` 是否为 false、`answer_type` 是否仍走检索。

#### 7.11.3 意图路由用哪个模型（2026-11-23 定为 7B）

`intent_router` 原来挂 3B（快、省），但实测它在**闲聊判定**上不可靠。4 个问题 × 3 轮
（默认温度、同一批 prompt、模型组在进程内注入，不改配置）：

| 问题 | 3B（平均 2.15s） | 7B（平均 8.75s） |
|---|---|---|
| 生产环境怎么部署？ | `agent_research` ×3 | `kb_only` ×3 |
| 你好，今天心情不错 | `hybrid` / `direct_llm` / `hybrid` | `direct_llm` ×3 |
| 帮我查一下今天的天气怎么样 | `web_search` ×3 | `web_search` ×3 |
| 这套系统里最容易被忽略的坑是什么？ | `agent_research` / `hybrid` / `hybrid` | `agent_research` / `kb_only` / `kb_only` |

- **慢 4 倍**（8.75s vs 2.15s），代价明确。
- **3B 把闲聊判成 `hybrid`**（2/3 轮）→ 触发一次无意义的检索；7B 三轮全判 `direct_llm`。
- 「怎么部署」3B 判 `agent_research`、7B 判 `kb_only`：后者更贴题也更省。
- 这笔开销不是每条消息都付：embedding 分类器先跑，命中就不进 LLM 路由。

因此只把 `intent_router` 的主模型换成 `qwen2.5-7b-instruct`（`answer_direct` / `answer` /
`fast` / `title_generation` 不动，3B 仍服务内部短任务）。回滚：

```bash
# 取回全部路由，改 intent_router 的 primary 为 3B 的 deployment id，再整体 PUT
curl -s -H "Authorization: Bearer <JWT>" http://127.0.0.1:8001/api/admin/models/routes
curl -s -X PUT -H "Authorization: Bearer <JWT>" -H "Content-Type: application/json" \
     -d @routes.json http://127.0.0.1:8001/api/admin/models/routes
curl -s -X POST -H "Authorization: Bearer <JWT>" http://127.0.0.1:8001/api/admin/models/apply
```

`PUT /routes` 是**覆盖式**（不在列表里的 task 会被删掉），所以必须整表提交，别只发一条。

**已知遗留**：`title_generation` / `query_rewrite` 仍在 3B 上，标题生成虽是后台任务，
但会把 3B 拉起来与 7B 争内存。若继续遇到加载抖动，下一步就是把这两个也并到 7B。

### 7.12 检索：邻块回填（`KB_NEIGHBOR_EXPAND_ENABLED`）

切分是「标题路径 + 表头 + 一行」的行级块，多步骤小节（如 `4.1 恢复顺序` 的 8 步）
会被切成相邻两块。只召回后一块时，答案就只有「启动、验收」两步，模型会去别处找
「真正的步骤」，从而答偏。**邻块回填**（`src/services/chunk_expand.py`）就是给入选块
补上 `chunk_index ± 1`，并对跨章节的邻块设闸门、对总字符设预算。

**默认关闭**（`KB_NEIGHBOR_EXPAND_ENABLED=false`）：它会明显拉长上下文（3 块 → 8 块、
732 → 2028 字符），噪声收益要按语料调。离线 24 题实测（606 块、窗口 3）：

| 配置 | 概览 | 细节 |
|---|---|---|
| 不折叠 / 不回填 | 0.556 | 0.792 |
| 折叠 / 回填 | **0.681** | 0.833 |

**本次开启的依据（2026-11-23，线上语料）**：同一问题「数据库备份怎么恢复？恢复后要确认什么？」

| | 召回 | 答案 |
|---|---|---|
| 关闭 | 3 块（113 / 39 / **25**），`25` 只有 4.1 的第 7、8 步 | 把「5.3 数据库迁移回滚」当成恢复步骤：讲成 `alembic history` → `downgrade` → `upgrade head`，**与文档相反** |
| 开启 | 6 块（113 / 112 / **25 / 24** / 39 / 114） | 按 4.1 原顺序答出：停写 → PG 清空 + `restore.sh` 导 dump → schema 对齐 → MinIO → Milvus → Redis → 启动，并带验收 |

配置（`.env.prod`，改完必须重建后端——`restart` 不会重读 `env_file`）：

```ini
KB_NEIGHBOR_EXPAND_ENABLED=true
KB_NEIGHBOR_EXPAND_BUDGET_CHARS=2000
```

> ⚠️ **改完检索配置必须清语义缓存**：
> `redis-cli --scan --pattern 'rag:semcache:*'` 后 `del`（或用应用内的 redis 配置连）。
> 不清的话同样的问句会命中 `cache_hit(exact)`，你看到的是**上一次（改前）的答案和来源**，
> 会误判成「改了没用」——本次就是这么被骗了一轮。缓存命中会在 `reasoning` 里留
> `step=cache_hit`，判断改没改对之前先看这一条。

**预算边界**：2000 字符下，4.1 的八步能补齐，但 `4.2 恢复后必做`（清 `rag:semcache:*`、
核 `EMBEDDING_DIMENSION`、核 `index/status`、观察 10 分钟 P95）仍未进上下文——它压根
不在入选块里。~~要覆盖这类「同一问题跨两个小节」的场景，得动 `TOP_K`（当前 3）而不是
继续加预算。~~ **2026-11-24 复核：这条判断是错的**，`TOP_K` 提到 5 也进不来，见 §7.13。

**别在语料里逐字复述问句**：`backup-restore.md` 的演练记录曾写「问题固定为
『备份怎么恢复？恢复后要确认什么？』」，于是该行成为与用户问句字面重合、**却没有任何
答案的片段**，以 0.746 分排在第一位。已在 2026-11-23 改成「探针用固定的恢复类问句，
此处不复述原句」——改后需重新入库才生效。

### 7.13 检索：整节回填（`KB_SECTION_EXPAND_ENABLED`）

邻块回填补的是「物理相邻的一块」，它解决不了另一种失效：**最相关的那一块根本没排进
top_k**。典型是「问题要跨两个子小节」——问「数据库备份怎么恢复？恢复后要确认什么？」，
要的是 4.1（步骤）+ 4.2（恢复后必做），但重排只把 4.1 的尾巴送进来。

**为什么调 TOP_K 救不了**（2026-11-24 实测，候选池 `KB_HYBRID_SEARCH_TOP_K=20`）：

| 排名 | chunk | 重排分 | 小节 |
|---|---|---|---|
| 1 | 113 | 0.746 | 7.3 演练记录（表头碎片，**不含答案**） |
| 2 | 25 | 0.500 | 4.1 恢复顺序 第 7~8 步 |
| 3 | 40 | 0.440 | 5.4 索引与缓存回滚 |
| 4 | 134 | 0.361 | 8. 应急处置速查 |
| 5 | 39 | 0.338 | 5.3 数据库迁移回滚 |
| **12** | **28** | **0.064** | **4.2 恢复后必做 ← 唯一答案** |

`4.2` 就在候选池里，是重排把它压到第 12：`bge-reranker-base` 偏字面重叠，chunk 28 是
四条命令清单（`rag:semcache` / `EMBEDDING_DIMENSION` / `index/status` / P95），不含
「数据库/备份/恢复」这些字面词；而 chunk 113 那张表头写着「PG 恢复 | MinIO 恢复」。
把 `TOP_K` 从 3 提到 5，进来的第 4、5 名是 134 和 39，`4.2` 仍不见。

**做法**：按**文档结构**取数（`heading_path like "<二级小节前缀> > %"`），绕开重排判断，
把入选块所属小节的其余块补齐（`chunk_expand.section_prefix*` +
`vector_store.expand_sections` + `milvus_search.fetch_chunks_by_heading_prefix`）。

**同一题 A/B（TOP_K=3、邻块回填保持开启）**：

| | 召回 | 「恢复后要确认什么」的回答 |
|---|---|---|
| 关闭 | 6 块 / 1780 字符 | 「抽查 3 个问答 + 1 个工具调用」——两句泛泛之谈 |
| 开启 | 14 块 / 5000 字符（含 chunk 28） | 抽查问答与工具调用 + 核 `EMBEDDING_DIMENSION` + 核 `index/status` + 观察 10 分钟错误率与 P95（异常转 §5 回滚） |

**代价（必须知道）**：一个本来答得很好的问题（「生产环境前后端监听哪个端口」）在不设跳过
阈值时从 5 块涨到 **24 块 / 4817 字符**，答案仍正确（8080 / 8001）。也就是说它的收益只在
「跨小节」的问题上兑现，其余问题付出的是上下文与 prefill 成本。**这条代价正是下面
「高分跳过」存在的理由**，开启后同一问题回到 6 块 / 1936 字符。

**高分跳过（`KB_SECTION_EXPAND_SKIP_SCORE=0.9`）**：原始入选块（不含邻块、整节块）的
最高重排分达到阈值时，整节回填直接不执行、连补查都不发。依据是上面两条实测对比：

| 问题 | 首块重排分 | 回填后 | 结论 |
|---|---|---|---|
| 前后端监听哪个端口 | 0.972 | 24 块 / 4817 字符，答案未变好 | 该跳过 |
| 备份怎么恢复 | 0.746（且那是演练记录空壳） | 14 块 / 5000 字符，补出 §4.2 | 该回填 |

取 0.9 而不是 0.8：`bge-reranker-base` 在 0.7~0.9 这一段的样本里既有真答案也有字面
重叠的空壳（0.746 那张表头就是），只有 ≥0.9 才能当「重排已找准」的证据。判据只看分数，
不依赖意图路由——路由判错也不会误伤。设 `null` 可关掉这条跳过、恢复「总是回填」。

**小节分数下限（`KB_SECTION_EXPAND_MIN_SECTION_SCORE=0.4`）**：只补父块分数够的小节。

2026-11-24 重灌这篇文档后，空壳片段消失，同一题的重排前 3 名变成「§4 正文 0.5 /
§5 回滚 0.338 / §4 正文 0.248」。两个小节都铺开的结果是 **16 块里 9 块来自 §5**
（5.1 决策矩阵那种一行一块的表格），答案从 7 步缩成 3 行。加上下限后只铺 §4：

| | 召回 | 回答 |
|---|---|---|
| 不筛（两个小节都铺） | 16 块 / 4921 字符 | 3 行：设置环境变量 → `restore.sh` → 启动 |
| 只铺 ≥0.4 的小节 | **7 块 / 2588 字符** | 7 步完整 + 恢复后 4 项确认（含 `rag:semcache` 清理命令） |

它与 `SKIP_SCORE` 是两条独立判据：那个管「整体重排分够不够高」，这个管「这一节值不值得铺」。

#### 7.13.1 五题复验（2026-11-25，`collect_section_scores.py`）

此前 0.4 只有一道题的分数分布支撑。用离线脚本跑 5 题（每题都有 `facts`，按覆盖率判定），
同批题同时测「不回填」基准，**每格 3 轮取平均**（`--rounds 3`，共 60 次生成）：

| 问题 | 首块分 | 不回填 | t=0.3 | t=0.4 / 0.5（同上下文） |
|---|---|---|---|---|
| 数据库备份怎么恢复 | 0.500 | 0.25 | 0.25 | **0.96**（7 块/2588） |
| 备份保留策略 | 0.799 | 1.00 | 1.00 | 1.00（4/660） |
| 关机时在途回答 | 0.842 | **0.00** | 0.33 | 0.33（21/4980） |
| 定时备份 cron | 0.734 | **1.00** | 0.67 | **0.78**（12/2902） |
| 恢复第一步 | 0.891 | **1.00** | 0.67 | **0.67**（7/2769） |
| **平均** | — | **0.650** | **0.583**（3246 字符） | **0.747（2780）** |

0.4 与 0.5 在所有题上块数、字符、新增小节逐一相同，即**同一份上下文**，因此合并 30 次
运行计算（单看某一档会被抽样噪声带偏：单跑时两档分别是 0.717 / 0.778）。

结论：

1. **0.4 保留**。0.3 的平均覆盖（0.583）**低于不回填**（0.650）——白付 2064 字符还更差；
   0.4/0.5 合并后 0.747，比基准高 0.10，且上下文只多 1598 字符。等价时取较小阈值。
2. **回填是交换，不是净赚**：2 题提升（备份恢复 0.25→0.96、关机 0.00→0.33）、
   2 题回退（cron 1.00→0.78、恢复第一步 1.00→0.67）、1 题中性。回退的两题首块分
   （0.734 / 0.891）比需要回填的那两题（0.500 / 0.842）还高——**没有一条只靠分数的
   规则能同时保住这两类**。用检索结构做的判据见 §7.13.2。
3. **预算才是关机题（§2.2.2）的瓶颈**：所在小节 43 块 8524 字符，5000 预算下铺进 21 块
   仍只有 0.33。这类「巨节」调阈值无用，要动预算或加「单节块数上限」。
4. **单次覆盖率噪声约 ±0.33**：同一份上下文（7 块/2769 字符）三轮里出现 0.67/0.67/1.00。
   比较相差 0.33 以内的方案必须 `--rounds 3`；脚本会合并同上下文阈值、按合并后的
   覆盖率推荐，并单列「不稳定 fact」（如 `rag:semcache` 三次中两次命中）。


三条边界（单测钉住，改之前先看）：

1. **要求三级标题**：`heading_path` 只有两级时，去掉最后一段会退化成整篇文档 → 直接拒绝；
2. **小节轮转 + 距离上限**：高分小节常常是占满名额的表格行（7.3 演练记录 5 块），让它
   按出现顺序先吃预算，正文小节会被挤出去（实测 2171 字符全给了表格，4.2 照旧进不来）。
   现在的追加顺序是「小节之间按父块分数降序轮转、小节内部按结构距离升序」，并且只补
   `|Δchunk_index| ≤ 12` 的块；
3. **不进相关性门禁**：补进来的块沿用父块分数，参与平均分等于用复制过的分数投票。

配置（默认关闭；改完**重建后端**并清语义缓存，见 §7.12 的告警）：

```ini
KB_SECTION_EXPAND_ENABLED=true
KB_SECTION_EXPAND_BUDGET_CHARS=5000
KB_SECTION_EXPAND_MAX_SECTIONS=5
KB_SECTION_EXPAND_MAX_DISTANCE=12
KB_SECTION_EXPAND_SKIP_SCORE=0.9
KB_SECTION_EXPAND_MIN_SECTION_SCORE=0.4
KB_SECTION_EXPAND_TITLE_GAP=0.15   # 可选，见 §7.13.2
```

> 预算取值：4000 时 §4.2 仍被 §7.3 的表格行挤掉（实测），5000 才能容下完整的 §4。

**这两个阈值怎么复验**：`0.4` 目前只有一道题的分数分布支撑（0.5 该铺、0.338 不该铺），
换个问题就可能反过来。要判定它是否成立，用离线采集脚本拿同一批题的三个数
（小节父块分、铺开后的上下文规模、答案覆盖率）：

```bash
docker cp backend/scripts/collect_section_scores.py backend-prod:/tmp/
docker exec backend-prod python scripts/collect_section_scores.py \
    --questions /tmp/q.json --answer --out /tmp/section.json
```

题目文件里每题给一句 `question` 和一组 `facts`（答对就必须出现的短字符串，如
`restore.sh`、`rag:semcache`）——没有 `facts` 就不做答案评判，脚本只输出分数分布，
**不会**拿「答案变长」冒充「答案变好」。样本少于 5 题时脚本明确不给推荐阈值。

#### 7.13.2 子节标题闸门（`KB_SECTION_EXPAND_TITLE_GAP`，默认关闭）

§7.13.1 的第 2 条留下一个死结：**回退的两题首块分比需要回填的还高**，所以没有一条只靠
分数的规则能分开「该铺」和「不该铺」。但把两题的检索结构摊开，差别其实只有一个：

| 题 | 命中块 | 该节总块 | 未命中的子节 | 结果 |
|---|---|---|---|---|
| 备份怎么恢复？恢复后要确认什么？ | 24,25,26（全在 4.1） | 6 | **4.2 恢复后必做** | 该铺（0.25→0.92） |
| 恢复第一步做什么？备份文件怎么导入？ | 24,25,27（全在 4.1） | 6 | 4.2 恢复后必做 | 不该铺（1.00→0.67） |

几何完全一致，区别在**问题子句指向了哪个子节**。于是判据取「未命中的子节标题」与
「已命中的子节标题」谁更贴问题：

```
gap(节) = max_cos(问题子句, 未命中子节标题) − max_cos(问题子句, 已命中子节标题)
gap < 阈值 → 该节不铺
```

实测差值（5 题，bge-m3，标题去编号后比较）：

| 题 | 未命中最高 | 已命中最高 | 差值 | 应铺 |
|---|---|---|---|---|
| 备份恢复 §4 | 0.868（恢复后要确认什么 × 恢复后必做） | 0.621 | **+0.247** | 是 |
| 备份恢复 §5 | 0.668 | 0.696 | −0.028 | 否 |
| 关机在途 §2 | 0.526 | 0.583 | −0.057 | 是（**漏**） |
| cron §3 | 0.661 | 0.615 | +0.046 | 否 |
| 恢复第一步 §4 | 0.678 | 0.626 | +0.053 | 否 |

`0.15` 落在不该铺的最大值 0.053 与该铺的最小值 0.247 之间。

**A/B（同为 5 题 × 3 轮，只改这一个开关）**：

| 问题 | 关闸门 | 开闸门 |
|---|---|---|
| 数据库备份怎么恢复 | 0.833 / 7 块 2588 字 | 1.000 / 7 块 2588 字（同上下文，差异属噪声） |
| 备份保留策略 | 1.000 / 4 块 660 字 | 1.000 / 4 块 660 字 |
| 关机时在途回答 | 0.333 / 19 块 4714 字 | **0.000** / 6 块 1302 字 |
| 定时备份 cron | 0.667 / 12 块 2902 字 | **0.778** / 3 块 721 字 |
| 恢复第一步 | 0.667 / 7 块 2769 字 | **0.778** / 4 块 1675 字 |
| **平均** | **0.700 / 2727 字符** | **0.711 / 1389 字符** |

读法与边界：

1. **它换到的是成本，不是覆盖率**。平均 +0.011 在 ±0.33 的噪声里，不能说「答案变好」；
   真正的变化是**上下文减半**（2727 → 1389 字符），并且挡掉了 cron / 恢复第一步两个
   确定回退（各 +0.111，同时 12→3 块、7→4 块）。
2. **它只会「挡」，不会「选」**。关机题（检索整体失败那类）的未命中子节与问题都不贴
   （差值 −0.057），于是被挡住，从 0.333 掉到 0。这是**已知损失**：那题本来就只有
   1/3 要点答对，为它保留 4714 字符上下文不划算，但确实有损失。
3. **样本与过拟合风险要说清**：`0.15` 是从这 5 题的差值切出来的，再在同一批题上验证
   属于循环论证。它默认关闭，要开启请先拿**没参与调参**的题扩到 ≥10 题复验。
4. 开销：每个待铺小节一次批量 embedding（~50ms）；`skip_score` 已触发的题不会算。
   embedding 失败时**降级为照常铺**（不是「都不铺」）——后者会让一次抖动把回填静默关掉。

**holdout 复验（2026-11-26，10 道没参与调参的题）**

题目集：`backend/scripts/eval_questions/title_gap_holdout.json`，取自 `deployment.md` §1/§3/§4/§9、
`architecture.md` §3、`backup-restore.md` §6（这 10 题与切 `0.15` 用的 5 题无重叠）：

```bash
# A：现状（关闸门）
python scripts/collect_section_scores.py --questions .../title_gap_holdout.json \
    --kb <kb_id> --answer --rounds 3 --out /tmp/a.json
# B：开闸门
python scripts/collect_section_scores.py --questions .../title_gap_holdout.json \
    --kb <kb_id> --answer --rounds 3 --title-gap 0.15 --out /tmp/b.json
```

结果（只列有变化的题，其余 8 题两组完全相同）：

| 问题 | 不回填 | A 关闸门 | B 开闸门 |
|---|---|---|---|
| 前端本地开发怎么启动？开发服务器监听哪个端口？ | 1.00 / 5 块 578 字 | 1.00 / **19 块 2940 字** | 1.00 / 5 块 578 字 |
| 服务起来后怎么逐个确认 DB/Milvus/MinIO/Redis 连得上？ | 1.00 / 5 块 1988 字 | 1.00 / **9 块 3785 字** | 1.00 / 5 块 1988 字 |

- 平均覆盖：A 0.817 / B 0.800（评估 5 题）——差 0.017 全部来自一题的噪声：该题两组上下文
  完全相同（6 块 576 字、都无新增块），三轮分布 `[0.25/0.50/0.50]` 与 `[0.50/0.25/0.25]`。
- 平均上下文：**2115 → 1283 字符（−39%）**。
- 10 题里只有 2 题真正触发回填，其余 5 题被 `skip_score` 挡住、3 题无可铺子节——**这说明
  「整节回填」在自然提问上本来就很少触发**，闸门的作用面比预期窄。

**为什么还是建议开启**：这批题上闸门挡掉的 2 处回填是**纯成本**（覆盖率 1.00 → 1.00，上下文
却翻了 3~5 倍）；加上调参集那 5 题（挡掉 2 处有害回填、各 +0.111，代价是关机题 −0.333），
15 题里没有任何一题因闸门而真正变差。真正需要接受的风险只有「检索整体失败」那类（§7.13.2 第 2 条）。
每条 fact 的命中按「NFKC + 小写 + 去标点空白 + 中文数字归一」比对（`三种` → `3种`、`十三` → `13`），
`rag:semcache` 与 `rag:semcache:*` 视为同一条。**但字面匹配救不了改写**：`max_steps=3` 遇到
「最多走 3 步」照样判错，所以 facts 要写成短键（`3 步`、`32`、`DECIDE`），不要整句或整串标识符。

**第二批 holdout（2026-11-26，另 10 道全新题）**

上面那 10 题的结果已看过，按「改完逻辑别回放旧题」的规矩另出一批：题目集
`backend/scripts/eval_questions/title_gap_holdout_v2.json`，取自 `architecture.md` §1/§2/§4/§5 与
「健康探针分工」、`deployment.md` §6.1/§6.2/§6.4.2、`backup-restore.md` §1/§3.2/§5.3——与调参
5 题、第一批 10 题都不重叠，`facts` 已逐字核对原文。跑法同上（A 不带 `--title-gap`，B 带 `0.15`）。

结果：**10 题里闸门一次都没改变上下文**，A/B 两组 10/10 完全相同。

| 挡在回填之前的原因 | 题数 | 典型值 |
|---|---|---|
| `SKIP_SCORE=0.9` 触发 | 8 | 首块分 0.957 / 0.983 / 0.994 / 0.995 / 0.996 / 0.997 / 0.99 / 0.959 |
| 进了回填但无小节过 `MIN_SECTION_SCORE=0.4` | 2 | 健康检查题最高节分 0.382；Agent 题 0.002 |

- 唯一数值差异是噪声：Agent 编排题两组上下文完全相同（6 块 1919 字、都无新增块），三轮覆盖率
  A `[0.333/0.333/0.333]`、B `[0.333/0.667/0.333]`——0.333 → 0.444 的「提升」纯粹来自抽样。
- 平均上下文 A/B 都是 5.9 块 1488 字符，覆盖率基准 0.628（10 题）——这批题比第一批难（多事实、
  跨节），其中「会话消息怎么存 / BM25 词表目录」只 0.111，检索命中到了 `deployment.md` §7.8，
  属**检索错配**，与回填无关。

**累计结论（5 调参 + 20 holdout）**：闸门真正改变行为的只有第一批那 2 题（10%），三批里没有
一题因闸门变差——**但瓶颈不是闸门，是 `SKIP_SCORE=0.9`**：它先把 v1 的 5/10、v2 的 8/10 挡在
回填之前，闸门只在「skip 没触发且小节分够」的窄缝里起作用。要提答案质量，动闸门收益接近 0，
该动的是 0.9 这条线（或检索命中本身）。

#### 7.13.3 `SKIP_SCORE` 三档复验（0.9 / 0.8 / 0.7，2026-11-26）

上一节把矛头指向 `SKIP_SCORE=0.9`，那就直接测它。脚本新增 `--skip-score`（覆盖
`KB_SECTION_EXPAND_SKIP_SCORE`，不写 `.env`），同一批 20 题（v1 + v2）跑三档，`--title-gap 0.15`
固定：

```bash
python scripts/collect_section_scores.py --questions .../title_gap_holdout_v2.json \
    --kb <kb_id> --title-gap 0.15 --skip-score 0.7 --out /tmp/s07.json

# 反方向：1.01 高于任何分数 = 永不跳过（等价于关掉这条判据）
python scripts/collect_section_scores.py --questions .../title_gap_holdout_v2.json \
    --kb <kb_id> --answer --rounds 3 --skip-score 1.01 --out /tmp/noskip.json
```

**结论一：0.9 / 0.8 / 0.7 在 20 题上的上下文逐题相同**（闸门开着时 20/20 完全相同；把闸门关掉，
三档也只差那 2 题，且那 2 题两个分支的覆盖率都是 1.00）。原因是 rerank 分数双峰分布——20 题里
13 题首块分 ≥0.90，5 题 ≤0.62，落在 0.7~0.9 区间的只有 2 题（0.855 / 0.790），而这两题的展开
本来就没什么可铺：0.790 那题铺开后一个块都没新增（6 块 1895 字不变）、0.855 那题被标题闸门挡住。**这条线上没有可调空间。**

**结论二：真正的反转在反方向。** 把线抬到 1.01（等于不跳过）才有变化，5 道高分题真的铺开了：

| 题 | 首块分 | 基线覆盖 | 不跳过覆盖 | 上下文 |
|---|---|---|---|---|
| Milvus 容量怎么估算？10GB 占多少？ | 0.974 | 0.50 | **0.00** | 1094 → 4910 字（+2 节） |
| 模型调用失败怎么降级？熔断条件？ | 0.946 | 1.00 | **0.67** | 1763 → 4985 字（+3 节） |
| 生产模式启动会校验什么？ | 0.994 | 0.33 | **0.22** | 1883 → 4938 字（+1 节） |
| 宿主机磁盘/内存/延迟到多少该处理？ | 0.988 | 0.56 | **0.78** | 1312 → 4859 字（+1 节） |
| 会话消息怎么存？BM25 词表在哪？ | 0.957 | 0.11 | **0.22** | 1993 → 4996 字（+2 节） |

- 平均覆盖：v1 0.781 → **0.728**，v2 0.628 → **0.617**（合计 −0.032）；平均上下文 1406 → 2964
  字符（**+111%**）。5 处真展开里 2 赢 3 输。
- 两类明显变差：`Milvus 容量`（0.5 → 0，8 块变 4910 字，巨节 + 无关小节）、`模型降级`
  （1.00 → 0.67，+3 节）。两类变好：`扩容阈值`（+0.222）、`会话消息/BM25 词表`（+0.111，但绝对值仍 0.22）。
- 逐题 Δ 里有 2 处是纯噪声：版本要求题与 Agent 题上下文一字不差（576 / 1919 字、0 新增块），
  三轮覆盖率只是同一组数的不同排列（`[.5/.25/.25]` vs `[.25/.5/.5]`）。

**所以 `SKIP_SCORE=0.9` 保留，不要往「多铺」方向调。** 0.9、0.8、0.7 三档等价，说明这条线再怎么
挪都不会改变行为；抬到不跳过则是净亏（−0.032 覆盖、上下文翻倍）。与 §7.13.2 合起来看：**闸门开着
时 0.9 已经等于「完全不回填」**（20/20 相同），换言之在这批自然提问上，整节回填既没帮上忙，也没
帮倒忙——它现在的价值就是把「高分题的多铺」挡掉，这部分由 `SKIP_SCORE` 和标题闸门任一条都能做到。

#### 7.14 召回路径诊断（`trace_recall.py`，2026-11-26）

覆盖率只告诉你「少了几个事实」，不告诉你**事实是在哪一步丢的**。`backend/scripts/trace_recall.py`
把一道题从 query 到 top-k 摊开：候选池 20 条（RRF 截断后的真实池子）逐条给重排/dense/sparse/RRF
分数与所属小节，再对每个 fact 反查它在全库的落点，判定为「召回缺失 / 重排压低 / 正常 / 全库无此事实」。

v2 十题的结论（TOP_K=3，闸门关）：

| 题 | 覆盖 | 判定 | 证据 |
|---|---|---|---|
| RPO 分别多少、哪些不能重放重建 | 0.25 | **重排压低** | §1 表格三行在池内 15/16 名，`dense_score=0`（只靠 sparse 进池），重排 0.14~0.24；top-3 被 §7.3 演练记录占两席 |
| 会话消息怎么存 / BM25 词表目录 | 0.11 | **TOP_K 截断 + 文档旧版** | `JSONB` 在池内第 4，被 3 截掉；`backend/src/data/bm25` 全库 0 块——KB 里的 architecture §4 是旧版（只写「含词表持久化」） |
| 前端/后端框架、向量库依赖 | 0.83 | **召回缺失** | `Vue 3`（全库 3 块）、`Pinia`（1 块）都不在池内；池里 7 条是 §5 代码地图，dense 全挤在 0.61~0.66 |
| 生产模式启动校验 / SECRET_KEY | 0.33 | **评分口径** | 三个 fact 全在池内第 1；答案写「至少 32 字符、至少三种类型」，`3 种字符类型` 中文数字对不上，真漏的只有 `IN_DOCKER=true` |
| Agent 最多几步 / 循环范式 | 0.44 | **评分口径** | 答案写「最多走 3 步」「DECIDE（决策）、ACT（执行）、OBSERVE（观察）」，`max_steps=3`、`DECIDE-ACT-OBSERVE` 都被括号与改写打断 |
| 健康检查端点 / 备份校验 | 0.75 / 0.67 | 生成 | 四个 fact 全在池内 1~3 名，检索没问题 |
| 代码地图 / 配置优先级 / 迁移回滚 | 1.00 / 0.89 / 1.00 | 正常 | 全部第 1~2 |

四条根因，按「影响面 × 修起来是否便宜」排：

1. **评分口径不可信（最优先）——已修，见下**：`facts` 是字符串匹配，语义正确但换了说法就判错
   （中/阿拉伯数字、括号、`≥` 与「至少」）。上文所有覆盖率结论都被这条系统性低估，
   **先修尺子再量**。
2. **表格行切片**：表头与行分开切，行块 `dense_score` 直接为 0、只能靠 sparse 进池，重排又给
   0.14~0.24——「RPO 表」「保留策略表」这类答案整段丢失。修法是行块带上表头（表头覆盖率判据）
   或让重排保留 sparse-only 命中。
3. **`TOP_K=3` 对复合问题太窄**：一个问题问两件事（存哪 + 词表在哪），第二名以后就被截掉。
   `KB_MULTI_QUERY_ENABLED` 拆子查询是现成开关。
4. **dense 分数无区分度**：20 条候选 dense 全在 0.54~0.67，排序实际由 sparse 与 RRF 决定；
   没有 sparse 命中的正确块（如 `Vue 3` 那行）挤不进前 20。这条要动 embedding 或加结构信号，
   成本最高，放最后。

> 另记一条数据问题：KB 里的 `architecture.md` §4 是旧版（缺 `MILVUS_BM25_VOCAB_DIR` 与路径变更），
> 与仓库里的文档不一致，需要重灌才能按文档口径答题。

**修正匹配器后重跑（2026-11-26 下午）**

改了两处：`normalize()` 加 NFKC + 中文数字归一（`三种` → `3种`、`十三` → `13`，单字与带单位的
写法都转，「三四种」这种模糊串不转）；两题的 facts 换成抗改写的短键（`max_steps=3` →
`3 步`、`DECIDE-ACT-OBSERVE` → `DECIDE`、`≥32 字符`/`3 种字符类型` → `32`/`SECRET_KEY`/`IN_DOCKER`）。
同一批 20 题重跑（`--answer --rounds 3 --title-gap 0.15`）：

| 题 | 修前 | 修后 | 逐 fact 命中率 |
|---|---|---|---|
| Agent 最多几步 / 循环范式 | 0.444 | **1.00** | 三个 fact 三轮全中——原来那句「没答对」是假的 |
| 生产模式启动校验 / SECRET_KEY | 0.333 | **0.667** | `SECRET_KEY` 1.0、`32` 1.0、`IN_DOCKER` 0——真漏的是触发条件 |

- v2 基线均值 0.650 → **0.739**；v1 0.758 → 0.781（在噪声范围内，两题一升一降）。
- **`§7.13.1~7.13.3` 里的覆盖率都是旧匹配器量的，应视为下界**；那几轮 A/B 两边用同一把尺子，
  相对结论（闸门无变化、skip 三档等价、不跳过净亏）不受影响，但「这题只答对 0.33」这类
  绝对判断不可信。
- 修正后仍最差的是「会话消息怎么存 / BM25 词表」：三轮 **0.00**，三个 fact 全不中——`JSONB`
  排池内第 4 被 `TOP_K=3` 截掉、`MILVUS_BM25_VOCAB_DIR` 在上下文里但答案没引用、
  `backend/src/data/bm25` 全库无此串（KB 旧版）。三种成因叠在一题上。

**重灌 architecture.md（2026-11-26 17:55）**

用 `reingest_documents.py --doc architecture.md=... --commit`：正文 19903 → 21315 B、
切片 71 → 75 块、集合 610 → 614，旧正文备份在 `/app/data/reingest-backup/`，删除后残留 0、
写完校验行数一致。`backend/src/data/bm25` 现在全库 1 块（`架构总览 > 4. 数据与存储要点` chunk 32），
**「事实根本不存在」这条假失败消掉了**。

但该题覆盖率只从 0.00 抬到 0.11，说明还剩两道坎，而且第一道是本轮新发现：

1. **`rerank_n` 在重排前就把金标块截掉了**。线上 `rerank_n = max(TOP_K, KB_HYBRID_RERANK_TOP_K)`
   = `max(3, 5)` = 5：先按 RRF 取前 5 名送重排，之后重排只能排序、不能换人。这题的 `§4` 金标块
   在 RRF 里排**第 6**（0.0292，第 5 是 0.0299）——差一名就被丢掉，重排连看都没看到它。
   把 `KB_HYBRID_RERANK_TOP_K` 提到 20 后，首块分 0.957 → **0.995**、覆盖率 0.00 → 0.11，
   直接证明卡点在这条线。
2. **facts 仍然字面**：答案写「BM25 词表默认落在 `/app/src/data/bm25`」（容器内路径），
   与文档的 `backend/src/data/bm25` 只差前缀；`JSONB` 则压根没提（`session_messages` 表）。

> **遗留运维步**：重灌后新块里的词不在旧 BM25 词表内，脚本要求再跑
> `rebuild_sparse_index.py --commit` 并重启 backend。本轮没做（词表本来就 underfitted，
> 且会整体改变检索行为），要做的时候必须单独验证。

#### 7.15 重排候选数三档复验（`KB_HYBRID_RERANK_TOP_K` 5 / 10 / 20，2026-11-26）

§7.14 的结论指向「`rerank_n=5` 在重排前就把金标块截掉了」，那就直接测这一条：同一批 20 题
（v1 + v2），`--answer --rounds 3 --title-gap 0.15` 固定，只换进程级
`KB_HYBRID_RERANK_TOP_K`（`settings` 在进程启动时读环境变量，不用改 `.env`）：

```bash
KB_HYBRID_RERANK_TOP_K=10 python scripts/collect_section_scores.py --questions ... --answer --rounds 3
```

| | N=5（现状） | N=10 | N=20 |
|---|---|---|---|
| v1 十题均值 | **0.725** | 0.592 | 0.559 |
| v2 十题均值 | 0.670 | 0.728 | **0.733** |
| 20 题合计 | **0.697** | 0.660 | 0.646 |
| 检索耗时（20 次中位） | **4.9s** | 15.3s | 11.3s |

- **合计是往下走的**（−0.037 / −0.051），且代价明显：重排候选翻 2~4 倍，检索中位耗时跳到
  15s 上下（N=10 与 N=20 的相对大小不稳定，LM Studio 侧排队噪声大，但 5 → 10+ 这一跳是确定的）。
- **分裂得很干净**：v1 全是单点查找题，放大池子后「高分窄块」（单行表格、单个概念块）顶掉了
  更完整的正文块，5 题变差（端口题 0.5 → 0.0、熔断题 1.0 → 0.5/0.67、密钥题 1.0 → 0.67）；
  v2 多复合问题，宽池反而有用（框架题 0.83 → 1.00、健康检查 0.75 → 1.00、Agent 0.67 → 1.00）。
- **当初促成这次实验的那道题没有改善**：「会话消息怎么存 / BM25 词表」在三档下都是 **0.00**。
  也就是说，金标块进没进 top-3 不是它的瓶颈——瓶颈在答案写 `session_messages` 而不是 `JSONB`、
  写 `/app/src/data/bm25` 而不是文档里的 `backend/src/data/bm25`。
- 几处「上下文一字未变却覆盖率变了」的行（容量题 1094 字、流式 1308 字、磁盘 1797 字、
  RPO 1909 字）是纯生成噪声，不作为证据。

**结论：`KB_HYBRID_RERANK_TOP_K` 保持 5。** 它现在同时是延迟主项（每次提问 4.9s）和多数单点题
的精度来源；「放大候选池换召回」这条路在这批题上净亏，v2 那点收益（+0.063）不足以抵消 v1 的
退步（−0.166）。真要救复合问题，方向是多查询拆分（`KB_MULTI_QUERY_ENABLED`）而不是放宽重排池。

#### 7.16 多查询复测（`KB_MULTI_QUERY_ENABLED`，2026-11-27）

这个开关当初是被 `mq_eval_dataset` 判「无 hit/recall 增益、mrr 反降」关掉的，备注写着「复开前需
在真实 QueryRewriter 改写下复测」。本轮就是那次复测。

**第一层：先看改写器在改什么。** 直接调 `QueryRewriter.rewrite()`，8 道复合题产出的是
`开发环境 评测`、`开发环境 vs 生产环境…`、`… 教程`、`… 维基百科`。追下去发现根因不在模型：
`_rule_based_rewrite` 的**对比模板**写的就是 `{a} 评测` / `{b} 评测` / `{a} vs {b}`，教程模板同理——
这套规则是给**联网搜索**写的，被 KB 检索直接复用了。更麻烦的是「规则命中后 LLM 改写不执行」
（`if not rule_queries`），所以换提示词一点用都没有。

**第二层：概念本身成不成立（绕过改写器）。** 手写子查询，只比检索（top-3 里的事实命中）：

| | 单查询 | 多查询 |
|---|---|---|
| 8 题 30 个 fact | 20/30 = 0.667 | **23/30 = 0.767** |

三升一降：RPO 题 1/4 → 3/4、会话/BM25 1/3 → 2/3、版本题 2/4 → 3/4，端口题 3/4 → 2/4。
**概念成立，卡的是改写器。**

**第三层：改完改写器后的端到端。** 新增 `QueryRewriter.rewrite_for_kb()`：只走 LLM 拆子问题，
不套联网规则，独立模板 `query_rewriter_kb.txt`（原 `query_rewriter.txt` 一字未动，联网搜索不受影响）。
8 道复合题、`--answer --rounds 3 --title-gap 0.15`：

| 题 | 关 | 开 | Δ |
|---|---|---|---|
| 会话消息怎么存 / BM25 词表目录 | 0.00 | **0.78** | +0.78 |
| 配置文件的优先级 / 读取机制 | 0.89 | 1.00 | +0.11 |
| RPO 分别多少 / 哪些不能重放 | 0.25 | 0.33 | +0.08 |
| 前端后端框架 / 依赖管理 | 0.83 | 0.83 | 0 |
| 生产环境密钥 / 开放注册 | 1.00 | 0.89 | −0.11 |
| 连接检查四件套 | 1.00 | 0.89 | −0.11 |
| 版本要求 / 内存磁盘 | 0.42 | 0.25 | −0.17 |
| 开发 vs 生产端口 | 0.75 | 0.58 | −0.17 |
| **均值** | **0.642** | **0.694** | **+0.052** |

- 净收益 +0.052，落在噪声边缘（8 题、每题 ±0.33）；但**那道路径题从 0 到 0.78 是机制成立的硬证据**。
- 代价集中在「一张表答完」的题：多查询把 top-3 摊给各子查询，端口表、版本表这种「一个块答完」
  的反而被拆散。这与 §7.15 的结论同源——`TOP_K=3` 太小，容不下多查询的多样性。
- 3B 改写仍有噪声：即便模板明令禁止，输出里照样出现「教程 / 常见问题 / 官方文档」，还出现过
  「如何在 Node.js 中使用 .env」这类跑偏。

##### 7.16.1 `query_rewrite` 换 7B 复测（同日，结论：不换）

假设是「3B 改写脏 → 换 7B 就干净 → 复合题拿回来」。分两步验，第二步把假设否掉了。

**一、改写文本确实变干净了，但幅度有限。** 同一批 8 题、`rewrite_for_kb`，只换路由：

| | 子查询总数 | 带「教程/常见问题/官方文档/评测/百科」后缀 |
|---|---|---|
| 3B | 24 | 8 |
| 7B | 24 | 5 |

7B 在版本、密钥、连接校验、RPO 四题上明显更贴题（例：3B 给 `生产环境首次部署密钥配置 术语表`，
7B 给 `生产环境首次部署 必须配置哪些密钥`）；但在框架题上反而更差（`前端框架介绍 教程` /
`后端框架实例 分析` / `Python 依赖管理 工具 常见问题`，三条两条带后缀）。所以「7B 更干净」
只在部分题上成立，不是档位带来的整体改善。

**二、端到端没有任何收益——8 题上下文一模一样。** 8 题 × `--answer --rounds 3 --title-gap 0.15`、
两组都开 `KB_MULTI_QUERY_ENABLED`：

| | 3B | 7B |
|---|---|---|
| 平均覆盖 | 0.611 | 0.580 |
| 上下文（块数/字符） | — | **8/8 题与 3B 完全相同** |
| 单次改写耗时（中位/p90） | 1013ms / 1151ms | 3564ms / 3994ms |

上下文完全相同意味着：改写措辞的差别**没有传导到检索结果**。多查询走 RRF 融合，三条子查询
即便换了说法，融合后的 top-3 仍是同一批块（块数与字符逐一相等）。于是 0.611 → 0.580 那 −0.031
只能是同上下文下的生成噪声，不是「7B 更差」。

**结论：`query_rewrite` 保持 3B。** 换 7B 的唯一效果是把首字延迟 +2.5s（改写位于检索之前，
直接压在用户等待上），并把 7B 拉进显存与问答模型争资源，换来的检索差异是 0。

**顺带一个更重要的推论**：既然换改写器都改不动 top-3，说明「改写质量」在当前结构里被 RRF 融合
抹平了——这也解释了 §7.16 里端口/版本题为什么退步：三条子查询各带来一批块，融合后统一取
`TOP_K=3`，它们互相挤。真要吃到多查询的收益，得给每个子查询留**保底配额**（各取 top-1/2 再合并），
而不是继续在改写器上打磨。

**结论：开关保持默认关闭。** 代码路径已就绪（`rewrite_for_kb` + 独立模板 + 3 条单测），但样本只有
8 题、净增益在噪声内，按「改数据集/复测再动阈值」的规矩，要开到生产还需要：① 20 题全量复测；
② 子查询保底配额（替代「RRF 后统一取 top-3」，见 7.16.1 推论）；③ 多查询时把 `TOP_K` 抬到 5。

##### 7.16.2 子查询保底配额 A/B（同日，结论：默认保持关闭）

上一节推论的落地验证：多查询融合后统一截断到 `rerank_n`，原问题的高分块把子查询召回的块整体
挤掉。既然换改写器（§7.16.1）改不动结果，那就改**候选集构成**——给每条子查询留保底名额。
新增 `KB_MULTI_QUERY_PER_QUERY_QUOTA`（0=关闭）。挑块规则：取该子查询 dense（sparse 兜底）
名次最前、且**q0 没召回**的块；与 q0 重合的块不占名额（它本来就在前部竞争）。

**第一版：保底抢占原窗口 → 明确有害，可复现。**

`rerank_n = max(TOP_K, 5) = 5`，3 条子查询各保 1 个，等于窗口 3/5 被低 RRF 块占住：

| | 关闭配额 | 抢占版（第 1 次） | 抢占版（第 2 次） |
|---|---|---|---|
| 8 题均值覆盖 | 0.670 | **0.156** | **0.174** |
| 门禁清空次数（24 次生成） | 6 | 19 | 18 |

原因是绝对打分：这些保底块的重排分本身在 0.001~0.05 量级，把窗口内最高分压到门禁线
`KB_RELEVANCE_SCORE_THRESHOLD=0.3` 以下，pipeline 判定「无相关内容」并清空上下文，答案变成
「未找到」。8 题里 6 题归零。单题诊断（复用同一次改写、只换配额）显示只有 1/8 题从「过门」
变「不过门」——**端到端的破坏远大于诊断，因为端到端每次提问都重新改写，配额把改写的随机性
直接放大成了窗口内容**。

**第二版：保底改占额外名额 → 与基线等价。**

既然抢占是病根，就让保底扩窗口（`rerank_n += 实际保底数`，原候选一个不少）：

| | 关闭配额 | 扩窗版（第 1 次） | 扩窗版（第 2 次） |
|---|---|---|---|
| 8 题均值覆盖 | 0.670 | 0.708 | 0.656 |
| 门禁清空次数 | 6 | 6 | 8 |

两次自身差 0.052（同一个配置跑两遍的正常波动），均值 0.682 ≈ 基线 0.670。逐题看：

- **会话消息 / BM25 词表**：0.56 → 0.78 → 0.78，两次都稳定为正，正是「两问跨文档」最该受益的题；
- 端口表题：0.50 / 0.17（改写每次不同，保底块好坏跟着晃）；
- RPO 表题：0.42 / 0.25；
- 其余四题三次运行完全一致。

**结论：`KB_MULTI_QUERY_PER_QUERY_QUOTA` 默认保持 0。** 机制是对的（会话题稳定 +0.22、抢占版
两次一致崩塌都证明配额确实作用于检索），但收益被改写随机性吃掉。要让它变成可用的能力，得先
把改写固定下来（`query_rewrite` temperature=0 或缓存改写结果），否则每次提问都在放大一组新的
猜测。这比继续调配额本身更值得做。

##### 7.16.3 固定改写 A/B（同日，结论：作为可复现性开关保留，但不是质量开关）

上一节的下一步：把改写固定住，再让配额发挥作用。两处改动：

- `QUERY_REWRITE_TEMPERATURE=0.0`：KB 路径用**独立实例**（`_kb_llm`）低温构造。联网搜索的
  `rewrite()` 仍走原实例、不传温度——它要的是多角度多样性，共用一个模型会把两侧互相带偏。
- `QUERY_REWRITE_CACHE_ENABLED=true`：进程内 LRU（512 条），键含「原问题 + 补全后问题 + 条数」。
  只缓存**确实拆出了子查询**的结果——拆空的可能是临时失败，缓存下来会让该问题在这条进程的
  余生里永久退化成单查询。

8 题、`--answer --rounds 3 --title-gap 0.15`：

| | 基线（改写抖动） | 固定 · 配额关 | 固定 · 配额开 |
|---|---|---|---|
| 8 题均值覆盖 | 0.670 | 0.635 | 0.667 |
| 三轮完全一致的题 | 少数 | 7/8 | **8/8** |
| 门禁清空（24 次生成） | 6 | 9 | 9 |

**方差确实归零了**：固定后每题三轮覆盖几乎逐位相同（`[1.0,1.0,1.0]`、`[0.833,0.833,0.833]`），
而此前同一配置跑两遍单题能差 0.33。这是这轮唯一确定拿到的东西。

**但均值没变，单题被固化。** 相对基线的进出：

| 题 | 基线 | 固定后 | 说明 |
|---|---|---|---|
| 会话消息 / BM25 词表 | 0.56 | **1.00** | 稳定收益 |
| 生产密钥 / 开放注册 | 0.89 | **1.00** | 稳定收益 |
| 开发 vs 生产端口 | 0.58 | **0.00** | 稳定损失 |
| 其余五题 | — | 持平 | — |

端口题掉到 0 的根因不在改写抖动：固定后它的三条子查询（`PostgreSQL 端口` / `Milvus 端口` /
`Redis 端口`）都正确命中「附录：端口汇总」，但**重排把 `6.4.2 启动强校验` 打到 0.917 排第一**，
端口汇总被压到第三，模型主要照着启动校验那段答。基线那 0.58 是「有时候重排顺序不同」的运气，
固定之后这个坏排序变成了每次都是。

**结论：`QUERY_REWRITE_TEMPERATURE=0` 与缓存都保留（默认开）。** 它们是**可复现性工具**——
同一问题永远得到同一组子查询，多轮与重复提问一致，还省一次推理；线上用户问题基本不重复，
所以对质量的期望收益接近 0。要提质量得动**重排排序**（端口题那种「高分窄块顶掉完整表格」）
和切片，不是改写温度。`KB_MULTI_QUERY_ENABLED` 仍关闭，因此线上行为未变。

> 2026-11-30 复测补记：该题的分差已量化——端口表行 **0.031**、启动强校验段落 **0.9165**，
> gap 0.84，属重排对表格行的分数塌陷，不是「分数接近」的排序边界问题；
> 「ε 内表格优先」在 24 题上覆盖率零变化，也救不了这题。打分层已加子查询感知重排
> （`KB_MULTI_QUERY_RERANK_MAX_SUBQUERY`，默认关）：子查询取 max 后该题 top3 变为
> 3 张端口表行，但开启前仍需 20 题全量复测与答级评测。数据、代价与边界见
> [rerank-table-bias-2026-11-30.md](../benchmarks/rerank-table-bias-2026-11-30.md)。

> **接续入口**：本系列（§7.13~7.16）的开关现状、已钉死结论、未完成项与前置条件、
> 复现命令与踩坑，统一收在 [retrieval-tuning-status.md](../design/retrieval-tuning-status.md)。
> 下一次接手先读那一份，再回来看本文的逐次实验记录。

## 9. 故障排查
### 9.1 日志排查

```bash
# ===========================================
# 开发环境日志
# ===========================================

# 查看所有服务日志
docker-compose -f docker-compose.dev.yml logs -f

# 查看特定服务日志（使用 Compose 服务名）
docker-compose -f docker-compose.dev.yml logs -f postgres
docker-compose -f docker-compose.dev.yml logs -f minio
docker-compose -f docker-compose.dev.yml logs -f milvus-standalone
docker-compose -f docker-compose.dev.yml logs -f redis

# 查看最近日志
docker-compose -f docker-compose.dev.yml logs --tail=100 postgres

# 搜索错误日志
docker-compose -f docker-compose.dev.yml logs postgres | findstr -i error
docker-compose -f docker-compose.dev.yml logs redis | findstr -i error

# ===========================================
# 生产环境日志
# ===========================================

# 查看所有服务日志
docker-compose logs -f

# 查看特定服务日志（使用 Compose 服务名）
docker-compose logs -f backend
docker-compose logs -f postgres

# 查看最近日志
docker-compose logs --tail=100 backend

# 搜索错误日志
docker-compose logs backend | findstr -i error
```

### 9.2 健康检查

```bash
# 检查后端服务
curl http://localhost:8000/health

# 检查数据库连接（开发环境）
docker exec -it postgres-dev psql -U dev_user -d app_dev -c "SELECT 1"

# 检查数据库连接（生产环境）
docker exec -it postgres-prod psql -U prod_user -d app_prod -c "SELECT 1"

# 检查 Milvus 连接
python -c "from pymilvus import connections; connections.connect('default', 'localhost', 19530); print('Connected')"

# 检查 MinIO 连接
python -c "from minio import Minio; c = Minio('localhost:9000', access_key='dev_minio', secret_key='dev_minio_password'); print('Connected')"

# 测试 Redis 连接
docker-compose -f docker-compose.dev.yml exec redis redis-cli ping
```

### 9.3 性能排查

```bash
# 查看 CPU 使用率
top
htop

# 查看内存使用
free -h

# 查看磁盘使用
df -h

# 查看网络连接
netstat -tlnp
ss -tlnp

# 查看 Docker 资源使用
docker stats

# 开发环境查看特定容器资源
docker stats postgres-dev minio-dev

# 生产环境查看特定容器资源
docker stats backend-prod postgres-prod
```

### 9.4 端口测试

```bash
# 测试端口是否可访问（开发栈）
nc -zv localhost 5433
nc -zv localhost 8000
nc -zv localhost 9000
nc -zv localhost 19530

# 使用 curl 测试（开发栈）
curl -I http://localhost:8000/health
curl -I http://localhost:9090

# 生产栈（注意端口不同，且除 80 外均绑回环）
nc -zv localhost 5434
nc -zv localhost 8001
nc -zv localhost 9002
nc -zv localhost 19531
curl -I http://localhost:8001/health
curl -I http://localhost:9094
```

### 9.5 Docker 镜像层报错：先看存储后端，别急着删镜像

**症状**（2026-11-25 实测，Windows + Docker Desktop 29.9.3）：

- 所有容器同时 `Exited (255)`，`docker compose up -d` 起不来；
- 报 `apply layer error ... missing parent "moby/5571/sha256:..." bucket: not found`；
- 删掉镜像重新拉取后，改报 `unable to prepare extraction snapshot: AlreadyExists:
  target snapshot "sha256:..." already exists`。

**第一步永远是看存储后端**：

```bash
docker info --format "{{.Driver}} | {{.DriverStatus}}"
# overlayfs | [[driver-type io.containerd.snapshotter.v1]]   ← containerd 镜像存储
```

只有 `io.containerd.snapshotter.v1` 才适用下面的结论。如果显示的是经典 graph driver
（`overlay2` 且没有 `driver-type`），同样的报错另有原因（磁盘满、graph driver 元数据损坏），
不要套这个配方。

**实测无效的四条**（都试过，别重复）：

| 动作 | 结果 |
|---|---|
| `docker rmi` + 重新 `pull` | 只救回**没被 buildkit 引用**的镜像（本例 postgres / redis），其余撞号 |
| `docker save` → `rmi` → `docker load` | 无效：坏的是快照的父链记录，内容本身没丢 |
| `docker builder prune -af`（清 38GB 构建缓存） | 无效 |
| `docker system prune -a -f`（清空全部镜像） | 无效，且把可用镜像也删了 |
| 重启 Docker Desktop | 无效：快照库在磁盘上，重启不回收孤立记录 |

**有效的一条**：Settings → General → 取消勾选 **Use containerd for pulling and storing
images** → Apply & restart。切换后走经典 overlay2，是另一套独立的库，坏索引被绕开。

**代价与边界**：镜像要全部重拉，本地构建的 backend/frontend 要重建；**命名卷不受影响**
（卷不归镜像存储管）。反过来，Clean / Purge data、`docker system prune --volumes` 会连卷一起删——
生产库在里面，**没有备份不要点**。备份可以用还能跑的镜像做，例如
`docker run --rm -v rag-prod_postgres_data_prod:/data -v /c/temp:/bk redis:7.2-alpine tar czf /bk/pg.tgz -C /data .`。

**教训**：看到 `missing parent` / `AlreadyExists` 这类**快照层**报错，先 `docker info` 判断后端，
再决定动不动镜像。这次先删镜像，结果把「一次开关」变成了「重拉 + 重建 + 两轮排查」。

---

## 附录：端口汇总

| 服务 | 开发栈端口 | 生产栈端口 | 说明 |
|------|------|------|------|
| 前端 | 5173 | **8080** | Vue3 开发服务器 / nginx（容器内 8080；宿主 80 被外部服务占用而改绑） |
| 后端 API | 8000 | **8001** | FastAPI 服务（生产绑 `127.0.0.1`） |
| PostgreSQL | 5433 | **5434** | 业务数据库（生产绑 `127.0.0.1`） |
| MinIO | 9000 | **9002** | 对象存储 S3 API |
| MinIO 控制台 | 9001 | **9003** | 管理界面 |
| Milvus | 19530 | **19531** | 向量数据库 gRPC |
| Milvus 指标 | 9091 | **9092** | 健康检查/指标 |
| Redis | 6379 | **6380** | 缓存与语义缓存 |
| Prometheus | 9090 | **9094** | 监控指标 |
| Alertmanager | —（dev 未部署） | **9095** | 告警管理 |
| Grafana | 3000 | **3001** | 监控面板 |
| PostgreSQL Exporter | 9187（容器内） | 9187（容器内） | 指标导出 |

**注意**: 两栈**端口全部错开**，可同时运行；数据通过 `name: rag-dev` / `rag-prod`
与独立数据卷完全隔离。生产栈除前端 `80` 外均绑定 `127.0.0.1`，不对公网开放。

---

## 附录：命令速查

```bash
# ===========================================
# 快速启动
# ===========================================

# 开发环境
.\scripts\start-dev.bat

# 生产环境
.\scripts\start-prod.bat

# ===========================================
# 开发环境命令
# ===========================================

docker-compose -f docker-compose.dev.yml up -d
docker-compose -f docker-compose.dev.yml ps
docker-compose -f docker-compose.dev.yml logs -f
docker-compose -f docker-compose.dev.yml down
docker-compose -f docker-compose.dev.yml down -v
docker-compose -f docker-compose.dev.yml restart postgres
docker-compose -f docker-compose.dev.yml restart redis

# ===========================================
# 生产环境命令
# ===========================================

docker-compose up -d
docker-compose ps
docker-compose logs -f
docker-compose down
docker-compose down -v
docker-compose restart backend

# ===========================================
# 环境切换
# ===========================================

# 停止当前环境
docker-compose down
# 或
docker-compose -f docker-compose.dev.yml down

# 切换到新环境
.\scripts\start-dev.bat
# 或
.\scripts\start-prod.bat
```
