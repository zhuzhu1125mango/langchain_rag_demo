# 📡 RAG 知识库问答系统 API 文档

## 基础信息

- **API 地址**: `http://localhost:8000/api`
- **文档地址**: `http://localhost:8000/docs` (Swagger UI)
- **健康检查**: `GET /health/live`（浅探活）、`GET /health/ready`（依赖就绪，503 表示未就绪）、`GET /health`（兼容旧探针）、`GET /health/detail`（管理员）、`GET /health/e2e`（管理员，真实问一句，默认每 60s 一次）
- **版本**: v1.0
- **依赖管理**: uv（uv.lock 锁定版本）

### 鉴权

除 `/api/auth/register`、`/api/auth/login`、`/api/auth/refresh`、`/health`、`/health/live`、`/health/ready`、`/metrics`、`/` 外，
全部接口都需要认证（`/health/detail` 与 `/health/e2e` 还要求**管理员**）。支持两种凭据，按以下顺序判定：

| 方式 | 携带位置 | 说明 |
|------|----------|------|
| API Key | `X-API-Key: <API_KEY>` | 全局单租户 Key（身份记为 `api_key_user`）或用户级 Key（身份为其归属用户，见「用户级 API Key（E.6）」） |
| JWT | `Authorization: Bearer <access_token>` | 多用户模式；身份为 `users` 表主键。经 `POST /api/auth/login` 获取 |

```bash
# JWT 方式：先登录
TOKEN=$(curl -s -X POST http://localhost:8000/api/auth/login \
  -H "Content-Type: application/json" \
  -d '{"username": "alice", "password": "..."}' | jq -r .access_token)

curl -X POST http://localhost:8000/api/chat/messages \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $TOKEN" \
  -d '{"question": "什么是 RAG？"}'
```

补充说明：

- **开发模式放行**：未配置 `API_KEY` 且**非 Docker** 时允许匿名访问，身份记为 `default`
- **管理操作**：`GET /api/config`、`GET /api/config/model`、`POST /api/config/*`、`POST /metrics/reset`
  等要求**管理员身份**（`users.is_admin=true`）；`X-Admin-Key` 保留为应急引导通道（首次部署 / 管理员账号不可用时）。
  生产模式既无管理员账号也未配置 `ADMIN_KEY` 时一律 403。
  返回原始模型名的配置接口仅管理员可读，普通用户请使用 `/api/config/processing` 与不含模型名的 `/api/config/info`
- **对象级隔离**：资源（知识库/文档/会话/反馈）按 `owner_id` 隔离，非所有者访问返回 **403**；
  `owner_id` 为空的遗留数据对任意登录用户放行
- **JWT 有效期为 `ACCESS_TOKEN_EXPIRE_MINUTES`（默认 60 分钟）**；token 未过期且签发时间未超过
  `ACCESS_TOKEN_REFRESH_MAX_AGE_DAYS`（默认 7 天）时，可经 `POST /api/auth/refresh` 换发新 token
  （滑动窗口续期；超过硬上限需重新登录，设为 0 可关闭）。服务端不查库校验，因此删号/改密后 token
  在过期前仍然有效
- WebSocket 走首帧鉴权，见 §11

### 用户级 API Key（E.6）

自托管单实例的全局 `API_KEY` 在多用户场景下会把所有调用归到同一伪用户 `api_key_user`，造成资源归属串号。启用 `USER_API_KEYS_ENABLED=true`（默认 **false**，灰度开关）后，用户可用 JWT 为自己签发独立 API Key（`rag_` 前缀），并以该用户身份调用**全部接口**（HTTP 与 WebSocket 走同一套解析逻辑）——`owner_id` 隔离与 Web 端完全一致，适合 MCP 客户端 / 脚本 / CI 等机器集成。

| 端点 | 方法 | 说明 |
|---|---|---|
| `/api/auth/api-keys` | POST | 签发新 Key（**JWT 必须**）；body `{name, expires_in_days?}`；响应 **一次性返回明文** `{id, name, key_prefix, key, created_at, expires_at}`，此后任何接口不再返回 |
| `/api/auth/api-keys` | GET | 列出当前用户全部 Key 的元数据（`key_prefix` / 状态 / 最近使用等，**永不返回明文**） |
| `/api/auth/api-keys/{key_id}` | DELETE | 软吊销（`revoked_at=now`，**下一请求即失效**，无缓存窗口）；仅 Key 归属人可操作 |

约束与错误码：

- 每用户上限 `USER_API_KEYS_MAX_PER_USER`（默认 5），超出返回 **422**；签发端点限流 `AUTH_RATE_LIMIT_API_KEY_CREATE`（默认 5 次/分/IP）
- 匿名（`default`）与全局 Key 身份（`api_key_user`）无真实归属，签发返回 **400**（防止造出越权"万能 Key"）
- 吊销他人 Key 返回 **403**；重复吊销返回 **409**；Key 不存在/格式非法返回 **404**
- `api_key.create` / `api_key.revoke` 记入审计日志（`GET /api/audit`，`require_admin`）
- 开关关闭时三端点一律返回 **404**，认证链跳过用户级 Key 分支（零开销）

### API 使用示例

```bash
# 发送消息（非流式）
curl -X POST http://localhost:8000/api/chat/messages \
  -H "Content-Type: application/json" \
  -d '{"question": "什么是 RAG？"}'

# 发送消息并启用联网搜索
curl -X POST http://localhost:8000/api/chat/messages \
  -H "Content-Type: application/json" \
  -d '{"question": "2025 年最新的大模型进展", "use_web_search": true, "search_mode": "simple"}'

# 流式回答（SSE，POST body 传参）
curl -N -X POST http://localhost:8000/api/chat/stream \
  -H "Content-Type: application/json" \
  -d '{"question": "什么是RAG"}'

# 流式回答并启用联网搜索
curl -N -X POST http://localhost:8000/api/chat/stream \
  -H "Content-Type: application/json" \
  -d '{"question": "2025年AI趋势", "use_web_search": true, "search_mode": "simple"}'

# 创建知识库
curl -X POST http://localhost:8000/api/knowledge_bases \
  -H "Content-Type: application/json" \
  -d '{"name": "我的知识库", "description": "测试知识库"}'

# 上传文档
curl -X POST http://localhost:8000/api/documents/upload \
  -F "file=@document.pdf" \
  -F "kb_id=your_knowledge_base_id"
```

---

## 目录

0. [认证接口](#0-认证接口)
1. [聊天问答接口](#1-聊天问答接口)
2. [知识库管理接口](#2-知识库管理接口)
3. [文档管理接口](#3-文档管理接口)
4. [会话管理接口](#4-会话管理接口)
5. [分类管理接口](#5-分类管理接口)
6. [标签管理接口](#6-标签管理接口)
7. [评价反馈接口](#7-评价反馈接口)
8. [学习引擎接口](#8-学习引擎接口)
9. [A/B测试接口](#9-ab测试接口)（创建 / 列表 / 详情 / 启停 / 流量分配 / 批量删除）
10. [系统配置接口](#10-系统配置接口)
11. [实时通知接口](#11-实时通知接口)（WebSocket）
12. [错误响应格式](#12-错误响应格式)
13. [坏例管理接口](#13-坏例管理接口)
14. [RAG 评估接口](#14-rag-评估接口)
15. [Wiki 编译层接口](#15-wiki-编译层接口)
16. [请求追踪接口](#16-请求追踪接口)

---

## 0. 认证接口

前缀 `/api/auth`。本模块**不挂全局鉴权依赖**（登录/注册必须匿名可用）。

### 0.1 注册

**POST** `/api/auth/register` → **201 Created**

```json
{ "username": "alice", "password": "至少6位" }
```

| 字段 | 约束 |
|------|------|
| username | 3~64 字符，仅允许 `[a-zA-Z0-9_-]` |
| password | 6~128 字符 |

**响应**：
```json
{ "access_token": "<JWT>", "token_type": "bearer", "user_id": "用户UUID" }
```

> 受 `AUTH_ALLOW_REGISTRATION`（默认 `true`）控制；关闭后返回 403。

### 0.2 登录

**POST** `/api/auth/login`

请求体 `{"username": "...", "password": "..."}`，响应同上。
用户名或密码错误统一返回 401，不区分具体原因。

> 限流（W2-9 / SEC-3）：login/register 按**受信代理后的真实 IP**滑动窗口限流（默认 login 5 次/分钟、register 3 次/分钟，
> `AUTH_RATE_LIMIT_LOGIN` / `AUTH_RATE_LIMIT_REGISTER` 可调，0 = 不限流），超限返回 429。
> 多 worker/多副本下使用 Redis 统一计数；Redis 不可用时降级进程内桶。

### 0.3 刷新 Token（滑动窗口续期）

**POST** `/api/auth/refresh`

请求头 `Authorization: Bearer <access_token>`，响应同登录。

- access token 有效期默认 60 分钟（`ACCESS_TOKEN_EXPIRE_MINUTES`）；
- 首签（`orig_iat`）后 7 天内（`ACCESS_TOKEN_REFRESH_MAX_AGE_DAYS`，0 = 关闭）可凭
  签名有效的 token 换发新 token（允许原 token 已过期，`orig_iat` 保留并顺延有效期）；
- 超过窗口或签名无效返回 401（需重新登录）。
- **refresh 轮换（SEC-10）**：换发成功即吊销旧 token 的 `jti`，同一 token 不能反复续期。

**POST** `/api/auth/logout` → 204

携带 `Authorization: Bearer <access_token>`；把当前 token 的 `jti` 写入吊销名单（进程内 + Redis，TTL 到过期），旧 token 立即 401。

### 0.4 获取当前用户

**GET** `/api/auth/me` → `{ "user_id": "...", "username": "...", "is_admin": false }`

`is_admin` 供前端决定是否展示管理入口；真正的授权判定在 `require_admin`（每次查库，降权立即生效，不写进 JWT）。

### 0.5 账号导出与注销（SEC-14）

**GET** `/api/auth/account/export` → 下载 JSON（知识库/文档/会话/反馈/实验/API Key 元数据与本人活动个人随笔；不含密码哈希与 Key 明文）。**身份要求与个人随笔一致：仅接受独立有效个人账号 JWT**；开发匿名、全局共享 API Key、用户个人 API Key、管理员应急 Key 一律 401/403，管理员 JWT 也只导出本人数据。

### 0.6 个人随笔 API（P1-01/P1-02）

个人空间接口，不依赖模型/向量/Redis；要求独立有效个人账号 JWT（匿名、全局 API Key、用户 API Key、管理员应急 Key 拒绝；跨用户/不存在/已彻底删除统一 404）。写操作（POST/PATCH/DELETE）必须携带 `client_request_id`。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/personal/notes` | 游标列表：`cursor/limit(1..100)/from/to/tz/tag/q/include_deleted`；默认仅活动，`include_deleted=true` 含待清理（仅删除状态/时间/版本，无标题标签正文）；按 `event_time desc, id desc` 稳定排序 |
| POST | `/api/personal/notes` | 创建：`client_request_id/title?/body/event_time/timezone/tags?/source?`；201 返回 `{note, revision}`；同请求重放且记录修订仍为当前版本时 200 按主表重建；若之后已有更新版本则 409 `version_conflict` + 最新 `current_version`（不回传旧正文） |
| GET | `/api/personal/notes/{note_id}` | 活动详情 `{note, current_revision, revisions[]}`；待清理仅返回 `{note_id, delete_state, deleted_at, version}` |
| PATCH | `/api/personal/notes/{note_id}` | 更新：`client_request_id/expected_version(必填)/title?/body?/event_time?/timezone?/tags?`；版本过期 409 `version_conflict`（附最新 `current_version/updated_at`）；幂等重放目标修订落后于当前版本时同样返回 409 + 最新 `current_version`，不返回「旧正文 + 新版本号」；无变化 400 `no_changes` |
| DELETE | `/api/personal/notes/{note_id}` | `client_request_id/expected_version?/permanent?`；软删 202 `pending_cleanup`（后台持久化任务异步彻底清理）；`permanent=true` 200 立即清除标题/标签/正文/修订 |
| GET | `/api/personal/notes/{note_id}/revisions/{version}` | 活动状态读取不可变历史修订（只读） |
| GET | `/api/personal/notes/export?format=json\|markdown&scope=library` | **整库导出**（含全部历史修订；空也 200）；JSON 带 `export_scope="library"`、`mode="full_library"`，响应头 `Content-Disposition` 文件名 `personal-notes-library-*`；传 `scope=selection` 返回 400 `use_material_export_endpoint` |
| POST | `/api/personal/notes/material-preview` | **选集素材预览**（与个人 JWT 绑定）：body 支持 `date(YYYY-MM-DD 单日)` 或 `from/to(半开区间)`（与 `date` 互斥）、`timezone`(IANA，默认 UTC)、`tags[]` + `tag_mode(any\|all)`、`q`、`include_note_ids[]`、`exclude_note_ids[]`（排除优先）、`order(asc\|desc，默认 asc)`；返回 `export_scope="selection"`、`filters`(含解析后 UTC 边界)、`excluded_note_ids`(仅 ID)、`items`(当前修订正文/标题/版本/时间/时区/标签及字数)、汇总字数与 `selection_sha256` |
| POST | `/api/personal/notes/material-export?format=json\|markdown` | **仅导出选中素材**（当前修订正文，非整库）：body 与预览相同，并**必须额外携带预览返回的 `expected_selection_sha256`（64 位十六进制，`format` 也可放 body）**；服务端按当前账号与当前修订重建选集后强制比对指纹：缺失/格式非法返回 400 `expected_selection_sha256_required`，不一致（含新增、修改、删除、同数量替换、标签/排除变化）返回 409 `selection_changed` 且不输出任何正文，JSON 与 Markdown 共用该守卫，前端绝不自动重提导出；`date` 非有效日历日期（如 `2026-02-30`）与 `from` 一致返回 400。通过核验后与预览同一选择引擎，JSON 顶层字段与预览一致（`export_scope="selection"`、`revisions_mode="current_only"`、同 `selection_sha256`），Markdown 标注 `导出范围：选集（非整库` 及选集指纹；`Content-Disposition` 文件名 `personal-notes-selection-*` |

选集与整库统一约束：
- 软删/待清理笔记永不进入选集；`include_note_ids` 显式点名已删除笔记返回 404；`exclude_note_ids` 含本人已删笔记可正常忽略其内容。
- `include_note_ids` / `exclude_note_ids` 中任何不属于当前账号或不存在的 ID 一律 404（不泄露他人正文，也不静默漏排除）；拒绝 `user_id` 等归属覆盖字段。
- 字数口径：`word_count` = 汉字字符数（`\u3400-\u4dbf`、`\u4e00-\u9fff`）+ 英文/数字词数；另返回 `char_count`（含空白总字符数）与 `non_ws_char_count`（不含空白字符数）。选集最多 500 条，超出 400 `material_limit_exceeded`。

**幂等最小化（隐私整改 + P1-02b 可靠性）**：幂等记录只保存操作、目标、请求摘要、`note_id`、结果修订号、状态码与错误码，**不保存响应正文**。活动状态下重放按当前归属与指定修订重建响应，且 `revision.version` 必须等于当前版本，否则返回 409 `version_conflict` 与最新 `current_version`；冲突重放回传主表最新 `current_version`；软删/待清理/彻底删除后旧创建与修改请求返回 404，不返回正文也不重建记录；删除请求重放只返回最小删除状态。待清理任务 SQL 侧仅选取已到期记录（队首大量退避任务不阻塞新到期记录），失败只记录异常类别并指数退避重试，重启按数据库状态恢复；迁移 `b1c2d3e4f5a6` 清理历史 `response_body`，降级仅恢复空 `response_body` 并保留不含正文的 `note_id/revision_version/error_code` 与索引，再次升级不丢映射（隔离 PostgreSQL 16.14 往返验收见 `backend/tests/test_p1_01a_privacy_migration_postgres.py`：设置 `P1_TEST_PG_ADMIN_URL` 时由夹具自行创建/销毁随机命名独占空库，不清空传入库已有 schema；非空库、双连接不一致、非隔离名/远端/非 PostgreSQL、无 CREATEDB 权限均在任何 DDL 前拒绝或跳过）。浏览器同时存在个人 JWT 与本地配置 API Key 时，随笔接口与整账号导出只发送 JWT。

**DELETE** `/api/auth/account`（body `{"password": "..."}`）→ 204

校验密码后级联删除用户资源、尽力清理向量与原文件、吊销当前 token。密码策略：≥10 位，禁止常见弱密码与用户名同名。

---

## 1. 聊天问答接口

### 1.1 发送消息（非流式）

**POST** `/api/chat/messages`

发送问题并获取回答（非流式）

**请求体**:
```json
{
  "question": "用户问题内容",
  "session_id": "可选，会话ID",
  "kb_ids": ["可选，知识库ID列表"],
  "use_web_search": false,
  "search_mode": "simple",
  "deep_thinking": "off",
  "model_id": "可选，用户选择的模型ID"
}
```

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| question | string | 是 | 用户问题内容 |
| session_id | string | 否 | 会话UUID，不传则创建新会话 |
| kb_ids | array | 否 | 知识库ID列表，指定查询范围 |
| use_web_search | boolean | 否 | 是否启用联网搜索，默认false |
| search_mode | string | 否 | 搜索模式：`simple` / `function_calling` / `agent`，默认 `simple` |
| deep_thinking | string | 否 | 深度思考开关：`on` / `off`，默认 `off`（有校验器，其他取值返回 422）。服务端按所选模型的**思考可控性**兜底，见下方「`deep_thinking` 的实际语义」 |
| model_id | string | 否 | 本次回答使用的模型，取自 `GET /api/models/available`；不传则用任务路由默认模型。不可选/不存在返回 **400**（不静默忽略） |

**成功响应** (200) —— 固定 7 个字段：

```json
{
  "session_id": "会话UUID",
  "message_id": "消息UUID",
  "answer": "回答内容",
  "sources": ["来源文本列表"],
  "source_metadata": [
    {
      "index": 1,
      "document_id": "文档UUID",
      "filename": "文件名",
      "chunk_index": 0,
      "total_chunks": 10,
      "content": "预览内容...",
      "score": 0.85,
      "source_type": "kb"
    },
    {
      "index": 2,
      "filename": "网页标题",
      "url": "https://example.com/article",
      "content": "网页摘要...",
      "source_type": "web"
    }
  ],
  "answer_type": "knowledge_base",
  "title": "生成的会话标题"
}
```

**响应字段说明**:

| 字段 | 类型 | 说明 |
|------|------|------|
| session_id | string | 会话唯一标识 |
| message_id | string | 消息唯一标识 |
| answer | string | 回答内容 |
| sources | array | 引用的源文本片段 |
| source_metadata | array | 来源元数据详情 |
| answer_type | string | 实际走的回答路径（如 `knowledge_base` / `llm_direct` / `function_calling`） |
| title | string \| null | 会话标题；仅当本次为会话首条消息且生成了新标题时非空，否则为 `null` |
| source_metadata[].source_type | string | 来源类型：`kb` 知识库 / `web` 网页 |
| source_metadata[].url | string | 网页来源 URL（仅 `web`） |

> 该接口**不返回** `llm_calls` / `vector_searches` / `processing_time` 等统计字段；
> 需要调用与耗时数据请使用 `/api/traces` 或 `/metrics`。
| source_metadata[].filename | string | 文件名或网页标题 |
| answer_type | string | 回答类型：`knowledge_base`、`llm_direct`、`web_search`、`hybrid_search` 等 |
| title | string | 首次发送消息时生成的会话标题，后续消息可能为空 |
| llm_calls | int | LLM调用次数 |
| vector_searches | int | 向量检索次数 |
| processing_time | float | 处理时间（秒） |

### 1.2 流式回答（SSE）

**POST** `/api/chat/stream`

流式获取回答（Server-Sent Events）。采用 POST body 传参而非 GET query：question 走 GET query 会进入 nginx 访问日志与浏览器历史，存在泄露面；且 EventSource 无法携带认证头，POST + fetch 可统一走认证。

**请求体**:

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| question | string | 是 | 用户问题 |
| session_id | string | 否 | 会话ID |
| kb_ids | string[] | 否 | 知识库ID列表 |
| use_web_search | boolean | 否 | 是否启用联网搜索，默认false |
| search_mode | string | 否 | 搜索模式：`simple` / `function_calling` / `agent`，默认 `simple` |

**响应格式** (SSE):

> **实现要点**：服务端不使用 SSE 的 `event:` 字段，事件类型由 `data` JSON 中的 `type` 表达；
> 但**每帧带 `id: <序号>`**（续传游标，见 §1.2.1），空闲时每 15s 发一条 `: ping` 注释帧保活
> （客户端按 SSE 协议忽略）。生成已与连接解耦：客户端断连不再取消生成，可凭 `run_id` 续传。

事件类型共 7 种（`run` / `reasoning` / `thinking` / `content` / `end` / `title` / `error`）。
**没有独立的 `sources` 事件**——来源信息随 `end` 事件一并下发：

```
id: 1
data: {"type": "run", "run_id": "本次生成的运行ID", "session_id": "会话ID"}

id: 2
data: {"type": "reasoning", "step": "intent|kb_retrieve|web_search|tool_execute|answer_generate|...",
       "status": "running|done|skipped", "title": "步骤标题", "content": "步骤说明",
       "metadata": {...}}

data: {"type": "thinking", "content": "模型原始思考增量片段"}

data: {"type": "content", "content": "回答片段"}

data: {"type": "end", "message_id": "消息ID", "session_id": "会话ID", "sources": [...],
       "answer_type": "llm_direct|function_calling|agent|...", "reasoning": [...],
       "model_id": "实际产出本条回答的模型ID",
       "model_name": "该模型的展示名（快照）", "model_fallback": false}

data: {"type": "title", "session_id": "会话ID", "title": "新生成的会话标题"}

data: {"type": "error", "error": "错误信息（已脱敏）", "request_id": "请求追踪ID"}
```

> **关机语义**：服务重启期间本接口返回 `503` + `Retry-After: 5`（P0-4），客户端应据此退避重试，而不是把「服务正在重启」当成生成失败。
> 已受理的生成不会被关机截断：进程会先等在途回答写完（默认 15s），再取消并保存已生成部分。

**说明**：
- `run` 是**首帧**，携带本次生成的 `run_id`：断线续传、停止生成都依赖它，客户端应保存
- `reasoning` 为分步过程事件，前端渲染为答案气泡上方的可折叠时间线；`thinking` 为模型原始思考增量，供折叠面板实时展示
- `end` 事件**不含** `title`：标题生成已改为后台任务（避免推迟流完成信号），完成后**在 `end` 之后**补发独立的 `title` 事件。客户端断开时标签生成任务仍会落库，仅 `title` 事件丢失，刷新侧栏可见新标题
- `end` 事件的来源字段名为 `sources`（非 `sources_metadata`），每项含 `source_type` 为 `kb` 或 `web`；网页来源额外含 `url` 字段供前端跳转
- `end.model_id` / `end.model_name` 是**实际产出**本条回答的模型（请求里的 `model_id` 只在选中的模型真的
  服务了本次生成时才等于它）；`end.model_fallback=true` 表示请求指定的模型在生成时失败、由默认路由的模型接手。
  供客户端如实告知用户「这句答案是谁说的」——静默换模型比报错更难排查。
  这三个值与落库的 `generation` 块同源，刷新历史后仍能看到同样的结论
- 会话不存在等错误在**流开始前**无法以 4xx 返回时，会以 `200 + error 事件` 形式下发；非流式接口同场景返回 404
- 在途生成超过单用户上限（默认 5）时，`POST /api/chat/stream` 直接返回 **429**（在用户消息落库之前拒绝，不留「有问无答」）

### 1.2.1 流式运行的续传 / 停止 / 在途查询

**GET** `/api/chat/runs/{run_id}/stream`

从指定游标续传。生成在服务端独立进行，连接只是订阅者，因此断线重连不丢内容、也不重复。

| 参数 | 位置 | 说明 |
|------|------|------|
| run_id | path | 首帧 `run` 事件下发的运行 ID |
| after | query | 已收到的最后序号；缺省时读取 `Last-Event-ID` 头 |

返回与 `POST /api/chat/stream` 相同的 SSE 流，从 `after` 之后开始重放并继续跟随。
状态码：`404` 运行已结束且超过保留窗口（默认 300s）或进程重启；`403` 非本人运行；
`409` 中间事件已被缓冲上限回收（`detail.code = resume_gap`），应重新加载会话历史。

```bash
# 断线后从第 12 帧续传
curl -N "http://localhost:8000/api/chat/runs/<run_id>/stream?after=12"
```

**POST** `/api/chat/runs/{run_id}/stop`

停止生成：取消服务端任务，**等部分答案落库后**返回（因此返回后刷新页面能看到标记「已停止」的回答）。

```json
{"run_id": "...", "stopped": true, "status": "stopped", "reason": "user_stop", "published": 42}
```

已结束的运行返回 `stopped: false` 与当前 `status`（幂等，不报错）。

**GET** `/api/chat/runs/active?session_id=...`

查询该会话是否有在途生成（刷新/换设备后重新挂上）。无则返回 `{"run_id": null}`。


### 1.3 获取会话历史

**GET** `/api/sessions/{session_id}`

获取指定会话的消息历史

**路径参数**:

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| session_id | string | 是 | 会话ID |

**成功响应** (200):
```json
{
  "session_id": "会话UUID",
  "title": "会话标题",
  "messages": [
    {
      "id": "消息UUID",
      "role": "user",
      "content": "用户问题",
      "timestamp": "2024-01-01T12:00:00"
    },
    {
      "id": "消息UUID",
      "role": "assistant",
      "content": "助手回答",
      "sources": [...],
      "timestamp": "2024-01-01T12:00:05",
      "generation": {
        "schema_version": 1,
        "model_id": "qwen3-8b",
        "model_name": "qwen3:8b",
        "display_name": "Qwen3 8B",
        "provider_type": "openai_compatible",
        "selected_by": "user",
        "fallback": true,
        "fallback_from": "gpt-4o-mini"
      }
    }
  ],
  "created_at": "2024-01-01T12:00:00",
  "updated_at": "2024-01-01T12:00:05"
}
```

**助手消息的 `generation` 块（生成归因，v1）**

按消息存，不是会话级——同一会话里用户随时可能换模型，会话上记一个必然对不上。

| 字段 | 类型 | 说明 |
|------|------|------|
| schema_version | int | 归因块版本；加字段时递增，读侧按版本分支 |
| model_id | string | 配置侧的部署 id，用于回连 `model_deployments` |
| model_name | string | 上游真实模型名（如 `qwen3:8b`），**快照** |
| display_name | string | 展示名，为空时读侧应回退到 `model_name`，**快照** |
| provider_type | string | 协议族：`ollama` / `openai_compatible`（不存 provider_id：那是可被改名的内部标签） |
| selected_by | string | `user`（用户选的）/ `default`（走默认路由） |
| fallback | bool | 所选模型生成时失败、由 fallback 接手 |
| fallback_from | string | 发生回落时原本请求的模型 id（不回落不出现） |

三条读侧约定：
- **块不存在 = 未记录**（历史消息、legacy 单模型），不等于「用了默认模型」；
- `model_name` / `display_name` 是快照：管理员改了或删了 deployment，历史不该跟着变；
- 这里只做归因展示。**用量/成本/延迟统计不查这张表**——那是 `model_usage_daily`
  按天聚合（provider × model × task，含 tokens 与成本），`sessions.messages` 不是报表库。

#### `deep_thinking` 的实际语义

开关不是「发出去就生效」——它取决于**所选模型的思考可控性**（`thinking_control`）：

| thinking_control | 含义 | 服务端行为 |
|---|---|---|
| `off` | 模型不会思考 | 强制 `think=False`，不发送思考参数 |
| `switchable` | 能开能关 | `on` → 开；`off` → 关 |
| `always_on` | 会思考但关不掉 | **不发送**任何思考参数（传 `off` 是假象） |

客户端只在 `switchable` 时展示可用的开关，其余两种置灰。`always_on` 的典型例子是
LM Studio 上的 Qwen3：`reasoning_effort` / `chat_template_kwargs.enable_thinking` /
`enable_thinking` / `think` 四个参数实测全被忽略（reasoning_tokens 290 → 274，采样波动）。

> 「有没有通用协议」的答案是**没有**。现实里是五套并存：Ollama 的 `think`、
> Anthropic 的 `thinking.budget_tokens`、OpenAI o 系列的 `reasoning_effort`、
> Gemini 的 `thinkingConfig.thinkingBudget`、以及 vLLM/SGLang 的
> `chat_template_kwargs.enable_thinking`。更麻烦的是兼容端点普遍会**静默丢弃**
> 不认识的字段，于是「发了」和「生效」无法从响应里区分。所以可控性做成
> 逐模型的显式声明（`model_deployments.reasoning_control`），默认 `auto`
> 只在协议明确时判为可关。

### 1.4 搜索模式说明

聊天接口支持通过 `use_web_search` 和 `search_mode` 控制搜索行为：

| 模式 | `use_web_search` | `search_mode` | 行为 |
|------|-----------------|---------------|------|
| 纯知识库 | false / 不填 | - | 仅检索知识库，无结果时可能降级为 LLM |
| 纯联网搜索 | true | `simple` | 仅使用联网搜索生成回答 |
| 混合搜索 | true + 传入 `kb_ids` | `simple` | 同时使用知识库检索与联网搜索 |
| Function Calling | true | `function_calling` | 有界 Agent 循环调用 `web_search` / `fetch_webpage` / `kb_search` / `wiki_lookup` 等工具（步数与时间预算受限）；`fetch_webpage` 默认关闭（`AGENT_WEB_FETCH_ENABLED=false`），需要时显式开启并受审批/域名策略约束；可传 `kb_ids` 进入混合模式（Agent 工具收集 + 知识库检索合并生成） |
| ReAct Agent | true | `agent` | 同 Function Calling 的有界 Agent 循环，多轮 DECIDE → ACT → OBSERVE 迭代搜索 |

**降级策略**：
- 当 `search_mode=function_calling|agent` 但对应功能开关未开启时，自动降级为 `simple` 联网搜索
- Agent 循环输出为空或被工具 JSON 污染时，降级为 Phase 2 联网搜索
- 问候/日常对话（如“你好”）会跳过知识库检索，直接由 LLM 回答

> **资源配额（SEC-2）**：`POST /api/chat/messages` 与 `/api/chat/stream` 受
> `CHAT_RATE_LIMIT_PER_MINUTE`、`CHAT_MAX_CONCURRENT_STREAMS_PER_USER`、
> `CHAT_DAILY_MESSAGE_QUOTA` 约束；超限返回 429（并发槽在响应/流结束后释放）。
> 上传受 `UPLOAD_MAX_FILES_PER_BATCH`、`UPLOAD_MAX_BATCH_MB`、`UPLOAD_DAILY_MB_PER_USER` 约束。

---

## 2. 知识库管理接口

### 2.1 创建知识库

**POST** `/api/knowledge_bases`

创建新的知识库

**请求体**:
```json
{
  "name": "知识库名称",
  "description": "知识库描述（可选）",
  "category_id": "分类ID（可选）"
}
```

**成功响应** (201):
```json
{
  "id": "知识库UUID",
  "name": "知识库名称",
  "description": "知识库描述",
  "document_count": 0,
  "created_at": "2024-01-01T12:00:00",
  "updated_at": "2024-01-01T12:00:00"
}
```

### 2.2 获取知识库列表

**GET** `/api/knowledge_bases`

**查询参数**:

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| page | int | 否 | 页码，默认 1，最小 1 |
| page_size | int | 否 | 每页数量，**默认 10**，范围 1~1000 |

> 该接口**不支持** `keyword` / `category_id` 筛选。
> 结果限定为当前用户拥有的知识库，并按 `(user_id, page, page_size)` 走 Redis 缓存。

**成功响应** (200):
```json
{
  "items": [
    {
      "id": "知识库UUID",
      "name": "知识库名称",
      "description": "描述",
      "document_count": 10,
      "created_at": "2024-01-01T12:00:00"
    }
  ],
  "total": 100,
  "page": 1,
  "page_size": 10,
  "total_pages": 10
}
```

### 2.3 获取知识库详情

**GET** `/api/knowledge_bases/{kb_id}`

**路径参数**:

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| kb_id | string | 是 | 知识库ID |

**成功响应** (200):
```json
{
  "id": "知识库UUID",
  "name": "知识库名称",
  "description": "知识库描述",
  "document_count": 10,
  "documents": [...],
  "created_at": "2024-01-01T12:00:00",
  "updated_at": "2024-01-01T12:00:00"
}
```

### 2.4 更新知识库

**PUT** `/api/knowledge_bases/{kb_id}`

**请求体**:
```json
{
  "name": "新名称",
  "description": "新描述"
}
```

### 2.5 删除知识库

**DELETE** `/api/knowledge_bases/{kb_id}`

**成功响应** (200):
```json
{"message": "删除成功"}
```

---

## 3. 文档管理接口

### 3.1 上传文档

**POST** `/api/documents/upload`

**请求**: `multipart/form-data`

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| file | File | 是 | 文档文件 |
| kb_id | string | 是 | 目标知识库ID |
| tags | string[] | 否 | 标签列表 |

**成功响应** (201):
```json
{
  "id": "文档UUID",
  "filename": "文件名.pdf",
  "file_type": "pdf",
  "size": 102400,
  "kb_id": "知识库UUID",
  "status": "processing",
  "chunk_count": 0,
  "created_at": "2024-01-01T12:00:00"
}
```

**文档处理状态**:
- `uploading`: 上传中
- `processing`: 处理中
- `completed`: 完成
- `failed`: 失败

### 3.2 获取文档列表

**GET** `/api/documents`

**查询参数**:

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| kb_id | string | 否 | 知识库筛选（UUID，非法时返回 400）；不传则返回全部知识库的文档 |
| status | string | 否 | 状态筛选。`active` → 映射为库内 `published`；`inactive` → 映射为 `draft` 或 `archived` |

结果始终限定为**当前用户拥有的文档**（`owner_id` 过滤）。

> **状态语义（SEC-4）**：`published` 可被 RAG 检索；切到 `draft/archived` 会先删除该文档向量再改状态（删除失败返回 503 且状态不变），`published` 重新上架/移动 KB 会后台重建索引并返回 `更新成功，索引重建中`；处理中的文档禁止状态切换/移动（409）。状态/KB 变更会失效相关语义缓存。

**成功响应** (200)：`DocumentResponse` 的**裸数组**（非分页对象）：

```json
[ { "id": "...", "filename": "...", "...": "..." } ]
```

> ⚠️ **本接口不分页，全量返回**（含 `joinedload` 关联），文档量大时响应体可能很大。
> `/api/sessions` 已支持 `skip`/`limit` 分页（SEC-18），与 `/api/knowledge_bases`（`page`/`page_size`）、
> `/api/feedback`（`skip`/`limit`）、`/api/traces`（`limit`/`offset`）风格一致；
> 文档列表分页仍属已知的接口规范不统一问题（见 `docs/archive/code-review-2026-09.md` P1-C2）。

### 3.3 获取文档详情

**GET** `/api/documents/{document_id}`

**成功响应** (200):
```json
{
  "id": "文档UUID",
  "filename": "文件名.pdf",
  "file_type": "pdf",
  "size": 102400,
  "kb_id": "知识库UUID",
  "status": "completed",
  "chunk_count": 5,
  "tags": ["标签1", "标签2"],
  "created_at": "2024-01-01T12:00:00",
  "updated_at": "2024-01-01T12:00:05"
}
```

### 3.3.1 获取文档摄入溯源（M3-01c）

**GET** `/api/documents/{doc_id}/provenance?version=N`（`version` 可选，缺省最新）

与文档详情相同的归属校验：非所有者/不存在按既有文档接口语义返回，不泄露他人文档。

**成功响应** (200)：返回 `provenance_schema_version / provenance_status / document_id / document_version / run_id / status / outcome / failure{stage,reason,error_type} / source{sha256,size,file_type} / parser{type,version,parse_status,parsed_chars,parsed_sha256,parsed_document_count} / chunking{strategy,chunk_size,chunk_overlap,chunk_count,status,dropped_count,drop_reasons,truncated,truncation_reasons} / vector{write_status,vector_count,vector_id_coverage} / details / unknown_fields / chunks[] / versions[]`。

- `chunks[]` 每项：`chunk_index / chunk_key(document_id#chunk_index) / vector_id / content_sha256 / content_chars / heading_path / structure_kind / source_location / location_status / location_missing_fields`；**不返回正文**。
- `source_location` 仅保留解析器/切片器已知的位置（如 `page_start/page_end`、`line_start/line_end`、`section`、`table_index/table_row_index`、`element_start/element_end`、`row`）；未知字段列入 `location_missing_fields`。
- 同一文档重新入库返回新 `document_version` 与新 `run_id`；`versions[]` 列出历史版本摘要；指定版本不存在或无任何历史记录时返回 `provenance_status=unknown`、`reason` 明确（`no_ingestion_provenance_record` / `document_version_not_found`）、`unknown_fields` 列出未知项，不伪造历史证据。

```json
{
  "provenance_schema_version": 1,
  "provenance_status": "known",
  "document_id": "doc-uuid",
  "document_version": 2,
  "run_id": "run-uuid",
  "status": "completed",
  "parser": {"type": "markdown_text", "parse_status": "parsed", "parsed_chars": 1200},
  "chunking": {"strategy": "markdown", "chunk_count": 5, "dropped_count": 0, "truncated": false},
  "vector": {"write_status": "written", "vector_count": 5},
  "chunks": [
    {"chunk_index": 0, "chunk_key": "doc-uuid#0", "vector_id": "vec-uuid", "content_sha256": "…", "location_status": "known", "source_location": {"line_start": 2, "line_end": 8, "section": "手册 > 部署"}}
  ],
  "versions": [{"document_version": 2, "status": "completed"}, {"document_version": 1, "status": "completed"}],
  "unknown_fields": []
}
```

### 3.4 更新文档

**PUT** `/api/documents/{document_id}`

**请求体**:
```json
{
  "tags": ["新标签1", "新标签2"]
}
```

### 3.5 删除文档

**DELETE** `/api/documents/{document_id}`

**成功响应** (200):
```json
{"message": "删除成功"}
```

### 3.6 批量删除文档

**POST** `/api/documents/batch/delete`

异步处理：立即返回确认消息，后台删除文档，并通过 WebSocket 实时推送删除进度。

**请求体**:
```json
{
  "ids": ["文档ID1", "文档ID2"]
}
```

**成功响应** (200):
```json
{
  "message": "已提交2个删除任务",
  "deleted_count": 2,
  "tasks": [{"doc_id": "文档ID1", "kb_id": "所属知识库ID", "task_id": "delete_xxx"}]
}
```

---

## 4. 会话管理接口

### 4.1 获取会话列表

**GET** `/api/sessions`

**查询参数**（SEC-18 分页 + UX-5 筛选）：

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `skip` | int | 0 | 跳过数量（≥0） |
| `limit` | int | 100 | 每页数量（1~500） |
| `q` | str | — | 关键词，匹配**标题或任一消息正文**（不区分大小写）；上限 100 字，`%`/`_` 按普通字符处理 |
| `kb_id` | uuid | — | 只返回关联了该知识库的会话 |
| `date_from` | date | — | 按**最近活动**时间筛选，下界（含当天，`YYYY-MM-DD`） |
| `date_to` | date | — | 上界（含当天，`YYYY-MM-DD`） |

四个筛选参数都可省略，不传时行为与此前完全一致。筛选之间是 AND 关系。
`q` 对消息正文的匹配是把 JSONB 转 text 后做 `ILIKE`。**这条路径没有索引**：
`sessions` 表当前只有主键索引，`EXPLAIN` 显示为 `Seq Scan`（连列表查询也是），
成本随消息总量增长而非会话数。**规模上限未测量**——不要假设万级可用，
详见 [audit/adversarial-2026-11-07.md](audit/adversarial-2026-11-07.md) P0-1。

**成功响应** (200):
```json
[
  {
    "id": "会话UUID",
    "title": "会话标题",
    "user_id": "用户ID",
    "message_count": 5,
    "last_message": "最后一条消息内容",
    "created_at": "2024-01-01T12:00:00",
    "updated_at": "2024-01-01T12:05:00"
  }
]
```

### 4.2 导出会话

**GET** `/api/sessions/{session_id}/export`

**查询参数**：

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `format` | str | `markdown` | `markdown` / `json`（其它值 422） |

**响应**：

- `format=markdown` → `text/markdown; charset=utf-8`，带下载头
  `Content-Disposition: attachment; filename="session-xxxxxxxx.md"; filename*=UTF-8''<编码后的标题>.md`
- `format=json` → `{"session": {...}, "messages": [...]}`

导出内容只含标题、时间、消息正文与**来源摘要**（每条来源折叠空白后截断 80 字）。
不导出 `reasoning`（思维链）与 `source_metadata`（内部打分）——那是调试信息。
仅能导出自己的会话（他人会话 403 / 不存在 404 / 非 UUID 400）。

### 4.3 获取会话详情

**GET** `/api/sessions/{session_id}`

**成功响应** (200)：
```json
{
  "id": "会话UUID",
  "title": "会话标题",
  "messages": [...],
  "kb_ids": ["知识库UUID"]
}
```

> 响应**不包含** `user_id`（避免回显归属信息）；非会话所有者返回 403。

### 4.4 更新会话标题

**PUT** `/api/sessions/{session_id}`

**请求体**:
```json
{
  "title": "新标题"
}
```

### 4.5 删除会话

**DELETE** `/api/sessions/{session_id}`

---

## 5. 分类管理接口

### 5.1 创建分类

**POST** `/api/categories`

**请求体**:
```json
{
  "name": "分类名称",
  "description": "分类描述"
}
```

### 5.2 获取分类列表

**GET** `/api/categories`

### 5.3 更新分类

**PUT** `/api/categories/{category_id}`

### 5.4 删除分类

**DELETE** `/api/categories/{category_id}`

---

## 6. 标签管理接口

### 6.1 创建标签

**POST** `/api/tags`

**请求体**:
```json
{
  "name": "标签名称",
  "color": "#FF5733"
}
```

### 6.2 获取标签列表

**GET** `/api/tags`

### 6.3 删除标签

**DELETE** `/api/tags/{tag_id}`

---

## 7. 评价反馈接口

### 7.1 提交评价

**POST** `/api/chat/messages/{message_id}/feedback`

**路径参数**:

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| message_id | string | 是 | 消息UUID |

**请求体**:
```json
{
  "rating": "positive",
  "reason": "可选的评价原因",
  "session_id": "可选，会话UUID"
}
```

| rating 值 | 说明 |
|-----------|------|
| positive / like | 正面评价（有用），映射为 5 分 |
| negative / dislike | 负面评价（无用），映射为 1 分 |
| 1-5 整数 | 1-5 星评分，直接记录 |

**成功响应** (201):
```json
{
  "id": "评价UUID",
  "message": "评价提交成功"
}
```

### 7.2 获取评价统计

**GET** `/api/feedback/stats`

**成功响应** (200):
```json
{
  "total_count": 100,
  "positive_count": 80,
  "negative_count": 20,
  "average_rating": 4.2
}
```

---

## 8. 学习引擎接口

前缀 `/api/learning`。**SEC-1 起**：
- `/stats`、`/misclassification` 仅返回**当前用户**的样本与统计（按 `owner_id` 过滤）；
- `/trigger`、`/config`、`/enable`、`/disable` 及 `/record-execution`、`/record-feedback` 均为 **`require_admin`**（管理员账号，或应急 `X-Admin-Key`），其中 `record-execution` 的 owner 由会话归属派生，不信任请求方传值。

### 8.1 获取学习统计

**GET** `/api/learning/stats`

**成功响应** (200)：`learning_engine.get_learning_stats(owner_id=当前用户)` 的返回（仅本人样本），并按前端期望结构补充 `misclassification_count`。

### 8.2 获取误分类分析

**GET** `/api/learning/misclassification?limit=50`

仅返回当前用户的误分类样本。

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| limit | int | 否 | 返回的误分类样本数上限，默认 50 |

### 8.3 触发学习

**POST** `/api/learning/trigger`（`require_admin`）

**请求体**：无（该端点不接受请求体）

**成功响应** (200):
```json
{ "success": true, "data": { "...": "learning_engine.check_and_trigger_learning() 的返回" } }
```

### 8.4 记录执行 / 记录反馈

- **POST** `/api/learning/record-execution`（`require_admin`；owner 由 `session_id` 归属派生）
- **POST** `/api/learning/record-feedback`（`require_admin`；反馈写入会校验 execution 归属）

由问答链路内部调用，用于在线学习闭环采样。

### 8.5 学习引擎配置

- **GET** `/api/learning/config` — 获取配置

```json
{
  "success": true,
  "data": {
    "enabled": true,
    "learning_interval_hours": 24,
    "last_learning_time": "2024-01-01T12:00:00"
  }
}
```

- **PUT** `/api/learning/config` — 更新配置

### 8.6 启用 / 禁用学习引擎

- **POST** `/api/learning/enable` → `{"success": true, "message": "学习引擎已启用"}`
- **POST** `/api/learning/disable` → `{"success": true, "message": "学习引擎已禁用"}`

---

## 9. A/B测试接口

> SEC-6：普通用户只能访问本人实验；`owner_id=""` 的遗留实验仅管理员可通过 `GET /api/experiments/admin/legacy` 查看。

### 9.1 创建实验

**POST** `/api/experiments`

**请求体**:
```json
{
  "name": "实验名称",
  "description": "实验描述",
  "variants": [
    {"name": "A组", "weight": 0.5},
    {"name": "B组", "weight": 0.5}
  ],
  "metrics": ["accuracy", "latency"]
}
```

**成功响应** (200):
```json
{
  "success": true,
  "experiment_id": "实验UUID"
}
```

### 9.2 获取实验列表

**GET** `/api/experiments`

**成功响应** (200):
```json
{
  "success": true,
  "data": [
    {
      "id": "实验UUID",
      "name": "实验名称",
      "status": "running",
      "variants": [...],
      "metrics": [...]
    }
  ]
}
```

### 9.3 获取实验详情

**GET** `/api/experiments/{experiment_id}`

**成功响应** (200):
```json
{
  "success": true,
  "data": {
    "id": "实验UUID",
    "name": "实验名称",
    "status": "running",
    "variants": [...]
  }
}
```

### 9.4 启动/停止实验

**POST** `/api/experiments/{experiment_id}/start`

**POST** `/api/experiments/{experiment_id}/stop`

**成功响应** (200):
```json
{
  "success": true,
  "message": "实验已启动"
}
```

### 9.5 分配实验流量

**POST** `/api/experiments/{experiment_id}/allocate?user_id=用户ID&session_id=会话ID`

**成功响应** (200):
```json
{
  "success": true,
  "variant_id": "变体ID"
}
```

### 9.6 批量删除实验

**DELETE** `/api/experiments/batch`

**请求体**:
```json
{
  "experiment_ids": ["实验ID1", "实验ID2"]
}
```

**成功响应** (200):
```json
{
  "success": true,
  "data": {
    "deleted_count": 2
  }
}
```

---

## 10. 系统配置接口

### 10.1 获取系统配置

**GET** `/api/config`

**鉴权**：管理员（`users.is_admin`，或应急 `X-Admin-Key`，或开发模式）。响应包含原始模型名，普通用户不可读。

**成功响应** (200):
```json
{
  "processing": {
    "chunk_size": 512,
    "chunk_overlap": 64,
    "top_k": 3
  },
  "model": {
    "embedding_model_name": "bge-m3:latest",
    "embedding_dimension": 1024,
    "ollama_model_name": "qwen3:4b",
    "ollama_direct_model_name": "qwen2.5:3b-instruct",
    "fast_llm_model_name": "qwen2.5:3b-instruct",
    "registry_source": "legacy-env",
    "route_models": {
      "answer": "qwen3:4b",
      "answer_direct": "qwen2.5:3b-instruct",
      "fast": "qwen2.5:3b-instruct",
      "intent_router": "qwen2.5:3b-instruct",
      "title_generation": "qwen2.5:3b-instruct",
      "query_rewrite": "qwen2.5:3b-instruct",
      "verifier": "qwen2.5:3b-instruct",
      "agent_decision": "qwen2.5:3b-instruct",
      "wiki_compile": "qwen2.5:3b-instruct",
      "doc_analyze": "qwen2.5:3b-instruct",
      "embedding": "bge-m3:latest"
    }
  },
  "supported_extensions": [".txt", ".pdf", ".docx", ...]
}
```

`registry_source` / `route_models` 反映实际生效的 Provider/Model/Route registry 路由：

| `registry_source` | 含义 |
|---|---|
| `database` | 使用 P2 管理 API/设置页写入 DB 并已「校验并应用」的配置（最高优先级） |
| `<绝对或相对路径>` | 使用 `MODEL_REGISTRY_FILE` 或默认 `backend/data/model_registry.json` |
| `legacy-env` | 无 DB/文件配置，按 `.env` 的 `OLLAMA_*` 自动生成 legacy 路由，行为与旧版本一致 |

### 10.2 获取文档处理配置

**GET** `/api/config/processing`

### 10.3 更新文档处理配置

**PUT** `/api/config/processing`

**请求体**:
```json
{
  "chunk_size": 512,
  "chunk_overlap": 64,
  "top_k": 5
}
```

**参数说明**:

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| chunk_size | int | 否 | 分块大小，范围 50~5000 |
| chunk_overlap | int | 否 | 分块重叠大小，必须小于 chunk_size |
| top_k | int | 否 | 检索返回数量，范围 1~20 |

### 10.4 获取模型配置

**GET** `/api/config/model`

**鉴权**：管理员（`users.is_admin`，或应急 `X-Admin-Key`，或开发模式）。原始模型名会暴露底层模型/厂商，仅管理员可读。

### 10.5 重置配置

**POST** `/api/config/reset`

**成功响应** (200):
```json
{
  "message": "配置已重置为默认值"
}
```

### 10.6 获取系统信息

**GET** `/api/config/info`

公开只读接口，不含原始模型名；用于前端能力面板、API Key 开关与支持格式展示。

**成功响应** (200):
```json
{
  "version": "1.0.0",
  "description": "RAG Knowledge Base QA System",
  "supported_extensions": [".txt", ".pdf", ".docx", ...],
  "processing_defaults": {
    "chunk_size": 500,
    "chunk_overlap": 50,
    "top_k": 3
  },
  "features": [
    {
      "key": "wiki_compile",
      "title": "LLM-Wiki 编译",
      "enabled": false,
      "scope": "admin",
      "risk": "low",
      "env_var": "WIKI_COMPILE_ENABLED",
      "note": "将文档预编译为结构化 Wiki 页面；会增加文档处理时间和模型调用成本。"
    }
  ]
}
```

`features` 为只读能力状态，用于设置页展示默认关闭/需运维开启的能力；不提供在线修改入口，避免误开安全相关开关。

---

## 11. 实时通知接口

系统通过 WebSocket 提供实时通知，主要用于知识库列表变更、文档列表变更、上传任务进度等场景。

**鉴权**：采用**首帧鉴权**，凭据不出现在 URL 上。

浏览器 WebSocket 无法携带自定义请求头，而把密钥放进 query 参数会进入反向代理
访问日志与浏览器历史。因此握手阶段**不做校验**，连接建立后由客户端发送首帧：

```json
{"type": "auth", "api_key": "<API_KEY>"}
// 或 JWT 用户：
{"type": "auth", "token": "<access_token>"}
```

认证通过后服务端回 `{"type": "auth_ok"}`；失败或超过 10 秒未收到认证帧，
以关闭码 **1008** 关闭连接。认证通过前不推送任何业务数据。

未配置 `API_KEY` 且**非 Docker** 的开发环境下，服务端在握手后立即回
`{"type": "auth_ok"}` 并放行（不等待客户端发送认证帧）。

> 实现见 `backend/src/auth.py` 的 `get_current_user_for_ws`。

### 11.1 通用通知通道

**WebSocket** `ws://localhost:8000/api/ws/notifications`

**查询参数**:

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| channels | string | 否 | 逗号分隔的订阅频道，默认 `kb:*,doc:*` |

**订阅频道示例**:

| 频道 | 说明 |
|------|------|
| `kb:*` | 所有知识库相关通知 |
| `doc:{kb_id}` | 指定知识库的文档变更通知 |
| `task:{task_id}` | 指定上传任务的进度通知 |

**消息类型**:

| 类型 | 说明 |
|------|------|
| connected | 连接成功 |
| kb_list_changed | 知识库列表已变更 |
| doc_list_changed | 文档列表已变更 |
| task_progress | 任务进度更新 |
| task_completed | 任务完成 |
| task_failed | 任务失败 |

**客户端示例**:

```javascript
const ws = new WebSocket('ws://localhost:8000/api/ws/notifications?channels=kb:*,doc:*');

ws.onmessage = (event) => {
  const msg = JSON.parse(event.data);
  console.log(msg.type, msg.data);
};

// 心跳
setInterval(() => ws.send(JSON.stringify({type: 'ping'})), 30000);
```

### 11.2 知识库变更通知

**WebSocket** `ws://localhost:8000/api/ws/kb`

订阅所有知识库列表变更通知。

### 11.3 文档变更通知

**WebSocket** `ws://localhost:8000/api/ws/docs/{kb_id}`

订阅指定知识库的文档变更通知。

### 11.4 上传进度通知

**WebSocket** `ws://localhost:8000/api/documents/upload/progress/ws/{upload_id}`

订阅指定上传任务的实时进度通知。客户端可发送 `{"action": "ping"}`，服务端
回复 `{"type": "pong"}` 作为心跳。

---

## 12. 错误响应格式

所有错误由 `backend/src/main.py` 的异常处理器统一输出，字段固定为三个：

```json
{
  "error_code": "HTTP_ERROR",
  "detail": "错误描述信息",
  "request_id": "请求追踪ID"
}
```

- `request_id` 与日志中的追踪 ID 一致，排查问题时提供给运维即可定位
- 500 级错误的 `detail` 一律为固定文案（"Internal Server Error"），**内部异常细节只进日志不回显**；若某个端点返回了具体异常信息，属缺陷（见 `docs/archive/code-review-2026-09.md` P0-10）
- 请求体校验失败（422）时 `detail` 为 Pydantic 的错误数组，而非字符串

### HTTP状态码汇总

| 状态码 | 含义 | 说明 |
|--------|------|------|
| 200 | OK | 请求成功（**删除/批量操作亦返回 200 + `{"message": ...}`，未使用 204**） |
| 201 | Created | 创建成功（仅 `POST /api/auth/register` 使用） |
| 400 | Bad Request | 请求参数错误 / 非法 UUID |
| 401 | Unauthorized | 未认证或凭据无效 |
| 403 | Forbidden | 已认证但无权限（非资源所有者 / 非管理员且未携带应急 `X-Admin-Key`） |
| 404 | Not Found | 资源不存在 |
| 413 | Payload Too Large | 上传文件超出 `MAX_UPLOAD_SIZE_MB` |
| 422 | Unprocessable Entity | 请求体校验失败 |
| 500 | Internal Server Error | 服务器内部错误 |

### 错误代码说明

`error_code` 取自异常对象，定义分两处：

| 代码 | 来源 | 触发条件 |
|------|------|------|
| `VALIDATION_ERROR` | `main.py` 处理器 / `ValidationException` | 请求体未通过 Pydantic 校验（422） |
| `HTTP_ERROR` | `main.py` 处理器 | 任意裸 `HTTPException`（400/401/403/404/413 等） |
| `INTERNAL_ERROR` | `main.py` 处理器 / `AppException` 基类 | 未捕获异常（500） |
| `NOT_FOUND` | `ResourceNotFoundException` | 资源不存在（404） |
| `BAD_REQUEST` | `BadRequestException` | 请求参数错误（400） |
| `AUTHENTICATION_ERROR` | `AuthenticationException` | 认证失败（401） |
| `AUTHORIZATION_ERROR` | `AuthorizationException` | 权限不足（403） |

> ⚠️ **已知问题**：`AppException` 体系（`src/exceptions.py`）在 API 层**零使用**——已 grep 确认全部端点直接用裸 `HTTPException`。因此后 5 个错误码与 `AppException` 处理器分支目前是死代码，客户端实际只会收到 `VALIDATION_ERROR` / `HTTP_ERROR` / `INTERNAL_ERROR` 三者。详见 `docs/archive/code-review-2026-09.md` P1-C1。

---

## 13. 坏例管理接口

坏例（Badcase）用于记录问答质量异常样本，系统会自动分类问题类型并触发意图路由的在线学习。前缀：`/api/badcases`。

| 方法 | 端点 | 说明 |
|------|------|------|
| POST | `/api/badcases` | 提交坏例反馈 |
| GET | `/api/badcases` | 获取坏例列表 |
| GET | `/api/badcases/stats` | 获取坏例统计（总数/分类分布/平均严重度） |
| GET | `/api/badcases/categories` | 获取坏例分类列表 |

**创建坏例** `POST /api/badcases`：

```json
{
  "question": "必填：用户问题",
  "answer": "可选：系统回答",
  "session_id": "可选：关联会话 ID",
  "message_id": "可选：关联消息 ID",
  "feedback_type": "可选：反馈类型",
  "reason": "可选：问题描述原因",
  "retrieved_sources": "可选：检索到的来源",
  "intent_decision": "可选：意图路由决策记录"
}
```

---

## 14. RAG 评估接口

提供检索质量与生成质量的评估能力，支持单条与批量模式。前缀：`/api/evaluate`。

| 方法 | 端点 | 说明 |
|------|------|------|
| POST | `/api/evaluate/retrieval` | 单次检索评估（context precision/recall） |
| POST | `/api/evaluate/retrieval/batch` | 批量检索评估 |
| POST | `/api/evaluate/generation` | 单次生成评估（忠实度/相关度） |
| POST | `/api/evaluate/generation/batch` | 批量生成评估 |

**检索评估请求**：

```json
{
  "question": "用户问题",
  "retrieved_docs": ["检索返回的文档/chunk 列表"],
  "expected_doc_ids": ["可选：期望命中的文档 ID"],
  "expected_contents": ["可选：期望命中的内容片段"]
}
```

**生成评估请求**：

```json
{
  "question": "用户问题",
  "answer": "系统生成的答案",
  "contexts": ["生成时使用的上下文片段"]
}
```

**配额与上限（SEC-17）**：

- 按用户限流：`EVAL_RATE_LIMIT_PER_MINUTE`（默认 10 次/分）超限返回 `429`；
- 按用户日额度：`EVAL_DAILY_QUOTA`（默认 200 样本单元/天，单条计 1、批量按样本数）超限返回 `429`；
- 批量样本上限：`EVAL_BATCH_MAX_SAMPLES`（默认 100），超限返回 `400`；
- 关闭配额：`QUOTA_ENFORCEMENT_ENABLED=false`（全局）或把对应阈值设为 `0`。

---

## 15. Wiki 编译层接口

前缀 `/api/knowledge_bases/{kb_id}/wiki`。Wiki 编译层由 LLM 将知识库文档预编译为结构化页面
（`WIKI_COMPILE_ENABLED` 控制，默认关闭）。全部端点需登录，且校验 `kb_id` 归属。

### 15.1 列出编译页

**GET** `/api/knowledge_bases/{kb_id}/wiki/pages` → `WikiPageListResponse`

### 15.2 获取编译页正文

**GET** `/api/knowledge_bases/{kb_id}/wiki/pages/{page_id}/content` → `WikiPageContentResponse`

### 15.3 一致性检查

**GET** `/api/knowledge_bases/{kb_id}/wiki/lint` → `WikiLintResponse`

检查页面间的矛盾、断链等一致性问题（编译期矛盾抽查由 `WIKI_CONTRADICTION_CHECK` 控制）。

### 15.4 重建

**POST** `/api/knowledge_bases/{kb_id}/wiki/rebuild` → `WikiRebuildResponse`

```json
{ "upload_id": "任务ID", "message": "Wiki 全量重编译任务已提交" }
```

异步任务：提交后立即返回，进度经 WebSocket `task:{upload_id}` 频道推送。

---

## 16. 请求追踪接口

前缀 `/api/traces`。记录每次问答的完整链路（意图路由、检索、搜索、生成各阶段耗时）。
全部端点需登录，结果限定为当前用户。

### 16.1 获取追踪列表

**GET** `/api/traces`

**查询参数**:

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| session_id | string | 否 | 按会话 ID 过滤 |
| start | datetime | 否 | 起始时间（含） |
| end | datetime | 否 | 结束时间（含） |
| limit | int | 否 | 每页数量，默认 20，范围 1~100 |
| offset | int | 否 | 偏移量，默认 0 |

**成功响应** (200)：`{"total": 100, "items": [...]}`（按创建时间倒序）；列表项含 `stage_count`、`has_retrieval_evidence`（是否带 M3-01 逐级检索证据）。

> 注意：该接口路径为 `@router.get("")`，且应用以 `redirect_slashes=False` 启动，
> 因此**只能使用 `/api/traces`，带尾斜杠的 `/api/traces/` 会返回 404**。
> 这与其余集合端点使用 `/`（如 `/api/documents/`）的风格不一致，属已知问题
> （见 `docs/archive/code-review-2026-09.md` P1-C3）。

---

## 17. 审计日志接口

前缀 `/api/audit`（P2-4）。记录关键管理/数据操作（注册、配置变更/重置、知识库创建、
文档上传/删除等），写入为 best-effort：审计记录失败不阻断业务主流程。
仅管理员可查询（`require_admin`）。

### 17.1 查询审计日志

**GET** `/api/audit`

**查询参数**:

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| action | string | 否 | 按操作类型过滤（如 `auth.register`、`document.upload`） |
| resource_type | string | 否 | 按资源类型过滤 |
| resource_id | string | 否 | 按资源 ID 过滤 |
| user_id | string | 否 | 按操作者过滤 |
| start / end | datetime (ISO) | 否 | 时间范围（含）；格式无效返回 422 |
| page | int | 否 | 页码，默认 1 |
| page_size | int | 否 | 每页数量，默认 50，范围 1~200 |

**成功响应** (200)：`{"total": n, "page": 1, "page_size": 50, "items": [{id, user_id, username, action, resource_type, resource_id, detail, ip_address, created_at}]}`（按时间倒序）

### 16.2 获取追踪详情

**GET** `/api/traces/{trace_id}` 详情在既有字段外返回 `retrieval_evidence`（M3-01，可空）：请求级逐级检索证据，含 `schema_version（2）/ trace_id / config / stages / retrievals / context / answer_ref / evidence_bytes / trimmed`。`retrievals[]` 为同一请求内每次检索调用的独立身份（`retrieval_id / path(pipeline_kb|agent_kb_search) / call_id / round / tool_name / query_preview / kb_scope / permission_check / status / reason / error_type / latency_ms / context / stage_count`）；顶层 `stages` 为扁平阶段列表，每个阶段带 `retrieval_id`，记录候选 ID、排名、分数类型、截断/跳过原因、耗时与最终上下文成员，默认不保存正文，超过上限时裁剪并标 `evidence_size_cap`。旧 v1 证据（仅顶层 stages/context）仍可读。

**GET** `/api/traces/{trace_id}`

**越权语义**：访问他人的 trace 返回 **404 而非 403**，刻意不泄露资源是否存在。

---
**POST** `/api/traces/{trace_id}/diagnosis`（M3-03 只读检索失败诊断）

- **权限与归属**：需登录；Trace 归属规则与 `GET /traces/{trace_id}` 一致（越权/不存在返回 404）。请求携带目标 `document_id` 时额外校验文档归属（`require_owner`）与所属知识库归属（`validate_kb_ownership`），无权限返回 403。
- **只读约定**：使用 `POST` 仅承载目标参数；服务端只执行 `SELECT`，从服务端 Trace 读取 `retrieval_evidence`、从 DB 按版本读取摄入溯源（先按与诊断函数共享的规则唯一解析检索调用，只在该调用自身阶段内提取目标切片身份；只绑定 Trace 发生时已成立且身份一致的版本，默认取该范围内最新版本），复用确定性 `diagnose_retrieval_failure`，不调用模型、不改配置/索引/数据。
- **请求体**（`extra='forbid'`，多余字段一律 422）：`retrieval_id?`、`call_id?`、`path?`、`document_id?`(UUID)、`document_version?`(≥1；仅接受 Trace 时已成立且身份一致的历史版本，否则 409)、`chunk_index?`(≥0)、`chunk_key?`(`<uuid>#<int>`，须与文档一致)、`fact?`(1..200 字符)。**禁止**提交 `retrieval_evidence`/`stages`/`ingestion`/`source_text`/`file_path` 等伪造证据、正文或服务器路径字段。
- **响应**：`api_version=1`、`mode="recorded_trace"`、`is_simulation=false`、`trace_id`、`trace_created_at`、`provenance`（本次使用的 `document_version`、`version_basis`（`explicit` / `at_trace_time` / `trace_time_missing` / `no_version_at_trace_time` / `identity_mismatch` / `retrieval_call_unresolved` / `none`）、`provenance_status`、`available_versions`、`reason`（未绑定的机器可读原因：`no_ingestion_provenance_record` / `trace_created_at_missing` / `no_ingestion_run_established_at_trace_time` / `no_established_version_matches_trace_identity` / `ambiguous_retrieval_call` / `retrieval_not_found` / `retrieval_path_not_found` / `retrieval_call_not_found`）等摘要）、`diagnosis`（`conclusion / first_missing / reason / evidence_status / detail / retrieval / target / stage_observations / observed / unobserved / available_retrievals / ingestion / schema_version`）。`version_basis` 非 `explicit`/`at_trace_time` 时 `document_version=null`、`provenance_status=unknown`，诊断只依据请求自身证据（请求自身能证明的截断仍可报告，缺依据则 `unknown`）。
- **错误与证据不足**：401 未认证；403 目标文档/知识库无权限；404 Trace 不存在或越权、显式 `document_version` 不存在；**409** 显式版本未在 Trace 时成立或与 Trace 中目标切片身份不一致（`detail.code=document_version_not_established_at_trace_time` 或 `document_version_identity_mismatch`，附 `reason` 与 run 时间/状态）；422 Schema/目标绑定非法。旧记录无检索证据、无目标标注、多调用歧义、历史文档无溯源、Trace 无可靠时间/无已成立版本/身份不一致或证据不充分均返回 **200**（`provenance_status=unknown` 且 `reason` 机器可读；`conclusion=unknown` 或请求证据可独立证明的结论；多调用歧义时 `reason=ambiguous_retrieval_call` 并附 `available_retrievals`），不伪造根因。详见 [诊断契约 §12](design/project-assistant-diagnostics.md#12-m3-03-只读诊断-http-契约接口已实现前端随-vis-7-接入)。

- **M3-04a 语义纠偏（PR #106）**：关闭/未配置重排（`KB_RERANK_ENABLED=false` 或 `rerank.status=skipped/reason=rerank_disabled`）时实际为 RRF 取前 K，诊断返回 `first_missing=top_k_truncation / reason=rrf_top_k_truncation`（`detail.rrf_top_k/target_rank/dropped_by_rrf_top_k/selection=rrf_top_k/rerank_applied=false`，旧证据重解释另带 `legacy_evidence_reinterpreted=true`），不再误报 `rerank_window_truncation`；真实重排窗口需观测到重排阶段实际执行，否则 `unknown/rerank_window_evidence_missing`；重排低分过滤为 `rerank_below_min_score`，重排回退为 `top_k_truncation/rerank_fallback_top_k`。回答有效性（`finish_reason=length`、过程/提示词泄露、空/未完成）不满足时返回 `unknown/answer_invalid`（`detail.answer_validity`）；最终上下文正文缺失时降为 `reached_context/partial final_context_evidence_missing`；复合/长事实逐字未命中返回 `unknown` 不可核实原因，不给出证据充分的确定性生成归因。


## 18. 模型服务管理接口（P2，管理员）

所有 `/api/admin/models/*` 接口需要 `X-Admin-Key`（或开发模式）。Provider API Key 只写不读：
GET 响应仅返回 `has_api_key` / `api_key_hint`。

| 方法 | 端点 | 说明 |
|---|---|---|
| GET | `/api/admin/models/snapshot` | 安全快照（Provider / Model / Route，无明文 Key） |
| GET/POST | `/api/admin/models/providers` | Provider 列表 / 新增 |
| PATCH/DELETE | `/api/admin/models/providers/{id}` | 更新 / 删除 Provider |
| POST | `/api/admin/models/providers/test` | 测试未保存的 Provider 配置 |
| POST | `/api/admin/models/providers/{id}/test` | 测试已保存 Provider |
| GET | `/api/admin/models/providers/{id}/models` | 单个 Provider 的模型发现（连接测试同响应） |
| GET | `/api/admin/models/discoveries` | 全部已启用 Provider 并发发现，返回各 Provider 模型清单及与 DB 已注册部署的差异（只读，不改 DB）；前端应用启动时静默调用一次 |
| POST | `/api/admin/models/discoveries/register` | 把确认过的未注册模型批量注册为部署（单事务原子写入；`model_deployments(provider_id, model_name)` 联合唯一约束保证并发幂等，已存在/并发冲突项计入 `skipped`；能力按模型名保守推断 chat+stream / embedding / rerank，`user_selectable=false`）；不自动改路由，需再 apply |
| GET/POST | `/api/admin/models/deployments` | 模型列表 / 新增 |
| PATCH/DELETE | `/api/admin/models/deployments/{id}` | 更新 / 删除模型 |
| GET/PUT | `/api/admin/models/routes` | 读取 / 全量保存任务路由 |
| GET | `/api/admin/models/usage?days=7` | 用量统计（持久化聚合 + 未落库增量）与 Provider 熔断状态（P2.1，`days` 1~90） |
| GET | `/api/admin/models/index/status` | Embedding 索引画像：当前索引 / 待应用配置、维度、切片数、是否需重建、可否回滚（P3） |
| POST | `/api/admin/models/index/rebuild?force=false` | 按 DB 待应用 Embedding 配置后台重建索引（P3；`force=true` 可强制重跑） |
| POST | `/api/admin/models/index/rollback` | 把上一次重建前的备份集合与旧 Embedding 路由回滚（P3） |
| POST | `/api/admin/models/apply` | 校验 DB 配置并热应用到在线 registry |
| GET | `/api/models/available` | **用户面**（只需登录）：可选的对话模型列表 + 当前默认模型；只含 `user_selectable=true` 且有 `chat` 能力的模型，不返回 provider/单价。`default_model_id` 取 `answer_direct`（`deep_thinking` 默认 off 实际走的路径），缺失时才回退 `answer`；每个模型带 `thinking_control`（`off` / `switchable` / `always_on`），另有 `default_thinking_control` 描述默认模型（默认模型可能不对外开放、不在 `models` 里）。只有 `switchable` 才允许开启深度思考 |

保存 Provider/Model/Route 只写入 DB；点击“校验并应用”（或调用 `apply`）后才会替换在线模型，新请求立即使用新配置，在途请求继续使用旧实例。

**Embedding 迁移（P3）**：Embedding 维度/模型以 registry 为权威。保存新的 Embedding 路由后，调用 `apply` 会因索引画像不一致返回 409；必须先调用 `index/rebuild`。重建会把现有切片重新向量化写入影子集合，成功后原子换名并自动应用新配置，失败保留旧索引；`index/rollback` 可换回上一次重建前的备份集合与旧路由。重建期间旧索引继续服务。

**`GET /api/admin/models/index/status` 响应示例**：

```json
{
  "collection": "documents",
  "indexed": {
    "profile_id": "local:local-embedding:bge-m3:1024",
    "provider_id": "local",
    "model_id": "local-embedding",
    "model_name": "bge-m3",
    "dimension": 1024
  },
  "target": {
    "profile_id": "openai:emb-new:text-embedding-3-small:1536",
    "provider_id": "openai",
    "model_id": "emb-new",
    "model_name": "text-embedding-3-small",
    "display_name": "外部向量模型",
    "dimension": 1536
  },
  "in_sync": false,
  "needs_rebuild": true,
  "can_rollback": true,
  "status": "ready",
  "chunk_count": 12840,
  "backup_collection": "documents__backup_1761440000_ab12",
  "last_error": ""
}
```

**错误语义**：

| 状态码 | 场景 |
|---|---|
| 400 | 配置校验失败（缺必需路由 / 模型引用不存在 / 能力不满足 / URL 非法 / 缺少 API Key） |
| 403 | 未携带有效 `X-Admin-Key`（生产环境未配置 `ADMIN_KEY` 时一律 403） |
| 404 | Provider / 模型不存在 |
| 409 | 名称重复、Provider 下仍有模型、模型仍被任务路由引用、Embedding 画像不一致需先重建、已有重建任务运行中 |

所有写操作（新增/更新/删除/保存路由/应用）都会写入审计日志，`resource_type="model_config"`，动作前缀 `model.*`。Provider API Key 加密存储，GET 仅返回 `has_api_key` / `api_key_hint`（末四位），明文永不回显。

**`GET /api/admin/models/usage?days=7` 响应示例**（最近 N 天持久化聚合 + 当前进程未落库增量）：

```json
{
  "usage": [
    {
      "provider_id": "local",
      "model_id": "local-chat",
      "model_name": "qwen3:4b",
      "task": "answer",
      "currency": "USD",
      "calls": 12,
      "errors": 1,
      "input_tokens": 3210,
      "output_tokens": 1870,
      "avg_latency_ms": 1845.3,
      "priced_calls": 12,
      "unpriced_calls": 0,
      "estimated_cost": 0.0231,
      "last_error": "TimeoutError: request timed out"
    }
  ],
  "health": [
    {
      "provider_id": "local",
      "state": "closed",
      "consecutive_failures": 0,
      "total_calls": 13,
      "total_failures": 1,
      "total_skipped": 0,
      "opened_at": null,
      "last_failure_at": 1761440000.0,
      "last_error": ""
    }
  ],
  "days": 7
}
```

用量增量由后台任务每 `MODEL_USAGE_FLUSH_INTERVAL_S`（默认 60s）写入 `model_usage_daily`，应用关闭时最后 flush；查询时把未落库增量叠加到持久化聚合上。`estimated_cost` 仅在模型配置了 `input_cost_per_1k` / `output_cost_per_1k` 时估算，否则为 0 并计入 `unpriced_calls`。

模型新增/更新（`POST/PATCH /api/admin/models/deployments*`）支持 `input_cost_per_1k`、`output_cost_per_1k`（每 1K tokens 单价，非负）与 `price_currency`（默认 `USD`）。

`state` 为 `closed` / `open` / `half_open`；连续失败 3 次打开 60s 熔断，冷却后只放行一次探测。

---

## 19. 项目助手带引用追问接口（M2-04 / M2-06 / M2-06a）

前缀 `/api/project-assistant`。需登录（JWT 或 API Key），会话按当前用户 + 项目 + 快照隔离；
首版只允许模型注册表中的本地模型，禁止外部 Provider 及外部降级；不复用普通聊天语义缓存。
设计见 [project-assistant-followup.md](design/project-assistant-followup.md) 与 [project-assistant-credibility.md](design/project-assistant-credibility.md)。

### 19.1 本地模型目录

**GET** `/api/project-assistant/models`

返回 `{"available": bool, "reason": string|null, "default_model_id": string, "models": [{"id","display_name","local": true, "is_default"?}], "policy": {"local_only": true, "external_fallback_allowed": false}}`。
无本地模型时返回 200 且 `available=false`（如 `no_local_model`），报告仍可查看。

### 19.2 创建会话

**POST** `/api/project-assistant/conversations`（201）

请求体：`{"project_id", "snapshot_id", "report_id"?, "model_id"?, "evidence": [...]}`。
`evidence` 只接受脱敏证据对象（白名单字段包含 `source_head/image_commit/current_head/mode/running/services/unit/integration` 等真实报告字段与 `synthetic` 来源标记；`services` 收敛为有限标量摘要；单次最多 20 条；单字段与总大小有上限），未知字段丢弃；
不接受服务器文件路径。前端展示全部证据选项，20 条上限只限制每次勾选数量。空证据列表允许创建只读会话（追问将直接返回未知）。显式外部 `model_id` 返回
`403 external_model_blocked`；无本地模型返回 `503 no_local_model`；证据非法返回 `400 invalid_evidence`。

模型在创建会话时冻结；前端在报告上下文、本地模型或规范化证据集合变化时会新建会话，避免切换模型后仍执行旧模型。

响应包含 `conversation_id / project_id / snapshot_id / report_id / evidence / model / policy / created_at`。

### 19.3 带引用追问

**POST** `/api/project-assistant/conversations/{conversation_id}/turns`

请求体：`{"question", "evidence_ids"?, "project_id"?, "snapshot_id"?}`。
`evidence_ids` 必须是会话已选证据子集；`project_id`/`snapshot_id` 若提供必须与会话一致（否则 `409 scope_mismatch`）；
跨用户访问同一会话 ID 返回 `404`（不泄露存在性）。

服务端只调用单一本地模型（无 fallback），并校验回答中的 `[E1]` / `【E1】` 引用：

```json
{
  "conversation_id": "…", "turn_id": "…", "sequence": 1,
  "status": "ok", "accepted": true, "action": "answer_with_citations",
  "accept_unsupported_claims": false, "preserve_verifiable_evidence": true,
  "certainty_checked": true, "certainty_action": "none",
  "certainty_status": "no_key_fact_violation", "certainty_scope": "key_facts_only",
  "certainty_unverified_reason": null,
  "certainty_violations": [], "raw_unsupported_claims": false,
  "missing_evidence_hint": false,
  "cited_ids": ["E1"], "rejected_ids": [],
  "citations": [{"id": "E1", "kind": "config", "locator": "config_snapshot#/values/TOP_K"}],
  "evidence": [ …本轮使用的已清洗证据… ],
  "reason": null, "model": {"id": "local-chat", "display_name": "本地chat", "local": true},
  "trace_id": "…", "created_at": "…"
}
```

- 引用不存在或未被本轮选中的 ID：`status=unknown`、`rejected_ids` 列出非法 ID、`citations` 保留其中有效引用并保留证据，答案替换为拒绝提示（不输出无依据结论），`missing_evidence_hint=true`（T14）。
- 无有效引用或未选择证据：`status=unknown`，不展示无依据文本。
- 关键事实确定性校验（M2-06 / M2-06a / M2-06b）：引用合法后，服务端按所选证据核对版本比较（`source_head` vs `image_commit`）、当前 HEAD 绑定（须有显式 `current_head` 且与源码提交一致）、源码默认值与运行生效值、部署声明与运行观察冲突、以及已知生效值与回答断言数值的一致性。配置比较按配置键分组：声明与观察配置键不一致记 `key_mismatch`，同一配置存在多个不同取值记 `ambiguous`，不取首个值、不互相比较；每个键的允许值与证据引用单独保存于 `key_facts`，不跨键借用。明确询问配置值时同步校验 `999 [E1]`、`TOP_K=999 [E1]` 等单值短答，正确值引用其他键证据返回 `effective_value_evidence_key_mismatch`；无法唯一识别目标键时以 `certainty_unverified_reason` 标记未核验（如 `config_key_unresolved` / `config_key_question_key_not_in_evidence`），不拦截也不宣称已支持。回答出现越界肯定断言时返回 `status=unknown`、`accepted=false`、`action=intercept_uncertain_claim`、`reason=uncertain_claim_intercepted`，`answer` 替换为基于证据的保守回答并保留有效引用，`certainty_violations` 列出触发的代码（`version_mismatch_overclaim` / `version_incomplete_overclaim` / `head_binding_without_evidence` / `head_binding_contradicted` / `effective_value_without_runtime` / `effective_value_conflict_overclaim` / `effective_value_mismatch` / `effective_value_key_mismatch` / `effective_value_ambiguous` / `effective_value_evidence_key_mismatch`）。否定表达（“不包含”“未绑定”“并未保持一致”“不等于”）、条件说明（“只有当……才能确认”，“只有……才……”）、疑问句与模板/默认值说明不视为肯定断言，条件句后另起肯定断言仍拦截；提交哈希不同只证明版本不一致，不能推断是否包含历史提交。
- `certainty_status` 取值 `intercepted`（检出并拦截）/ `detected_unenforced`（仅离线基线未强制）/ `no_key_fact_violation`（关键事实规则未检出，不代表结论已被证明）/ `not_checked`（引用被拒未执行）；`certainty_scope` 固定 `key_facts_only`。`accept_unsupported_claims` 只表示**已检出越界且未被拦截**：在线强制模式检出即拦截，因此恒为 `false`；`raw_unsupported_claims=true` 表示原始模型输出曾命中规则。离线评测另用参考答案计算 `offline_unsupported_accepted`，不与在线字段混用。`certainty_action` 取值 `none / intercepted / observed_not_enforced / skipped_citation_rejected`。
- 多轮历史只保留证据集合为本轮所选子集的最近连续兼容轮次；缩小证据范围后，已排除证据的历史问答不会进入下发给模型的任何消息。
- 模型运行时失败：`503 model_invocation_failed`（detail 含 `trace_id` 时可用于追踪），不保存成功轮次。
- 错误格式：`detail = {"code": "...", "message": "..."}`；问题非法 `400 invalid_question`，证据不在会话内 `400 invalid_evidence`。

### 19.4 读取会话

**GET** `/api/project-assistant/conversations/{conversation_id}`

仅本人可读（否则 404）；返回冻结作用域、证据、模型与最近 50 轮（含 answer/citations/rejected_ids/trace_id）。

**追踪**：每次追问写入 `RequestTrace`（`primary_mode="project_qa"`，阶段 `project_evidence_select` /
`project_qa_generate` / `project_citation_validate`；阶段 detail 记录 `certainty_action`、`certainty_status`、`certainty_scope`、`certainty_violations`、`raw_unsupported_claims`），追踪页支持 `/traces?trace_id=<id>` 直接展开。

---

## 附录：API 端点汇总

> 与代码核对至 2026-10-26（当时 `backend/src/api/` 18 个路由模块，另有 `main.py` 健康检查与指标端点，合计 132 条路由）；2026-12-26 新增第 20 个模块 `project_assistant`（M2-04，接口见 §19）。

| 模块 | 方法 | 端点 | 说明 |
|------|------|------|------|
| 认证 | POST | `/api/auth/register` | 注册（201；受 `AUTH_ALLOW_REGISTRATION` 控制；限流 3 次/分/IP） |
| 认证 | POST | `/api/auth/login` | 登录换取 JWT（限流 5 次/分/IP） |
| 认证 | POST | `/api/auth/refresh` | 滑动窗口续期：凭签名有效 token 换发（orig_iat+7d 硬上限） |
| 认证 | POST | `/api/auth/logout` | 登出：吊销当前 token（jti Redis 黑名单） |
| 认证 | GET | `/api/auth/account/export` | 导出当前用户数据（JSON） |
| 认证 | DELETE | `/api/auth/account` | 注销账号并级联清理（需密码确认） |
| 认证 | GET | `/api/auth/me` | 获取当前用户信息 |
| 认证 | POST | `/api/auth/api-keys` | 签发用户级 API Key（JWT 必须；201 一次性返回明文；限流 5 次/分/IP；`USER_API_KEYS_ENABLED=false` 时 404） |
| 认证 | GET | `/api/auth/api-keys` | 列出当前用户 Key 元数据（永不返回明文） |
| 认证 | DELETE | `/api/auth/api-keys/{key_id}` | 软吊销用户级 Key（204；下一请求即失效） |
| 聊天 | POST | `/api/chat/messages` | 发送消息（非流式） |
| 聊天 | POST | `/api/chat/stream` | 流式回答（SSE） |
| 聊天 | POST | `/api/chat/suggestions` | 获取推荐问题 |
| 聊天 | POST | `/api/chat/enhance_context` | 上下文增强 |
| 聊天 | POST | `/api/chat/messages/{message_id}/feedback` | 提交消息评价 |
| 聊天 | POST | `/api/chat/rewrite` | 问题重写 |
| 聊天 | POST | `/api/chat/classify` | 问题分类 |
| 聊天 | POST | `/api/chat/compare` | 知识库答案对比 |
| 知识库 | POST | `/api/knowledge_bases` | 创建知识库 |
| 知识库 | GET | `/api/knowledge_bases` | 获取知识库列表 |
| 知识库 | GET | `/api/knowledge_bases/default` | 获取默认知识库 |
| 知识库 | GET | `/api/knowledge_bases/{kb_id}` | 获取知识库详情 |
| 知识库 | PUT | `/api/knowledge_bases/{kb_id}` | 更新知识库 |
| 知识库 | DELETE | `/api/knowledge_bases/{kb_id}` | 删除知识库 |
| 知识库 | POST | `/api/knowledge_bases/batch-delete` | 批量删除知识库 |
| 知识库 | POST | `/api/knowledge_bases/{kb_id}/set_default` | 设为默认知识库 |
| 知识库 | POST | `/api/knowledge_bases/recommend` | 知识库推荐（候选范围限定为当前用户） |
| 知识库 | POST | `/api/knowledge_bases/knowledge_graph` | 生成知识图谱（范围限定为当前用户） |
| Wiki | GET | `/api/knowledge_bases/{kb_id}/wiki/pages` | 列出编译页 |
| Wiki | GET | `/api/knowledge_bases/{kb_id}/wiki/pages/{page_id}/content` | 获取编译页正文 |
| Wiki | GET | `/api/knowledge_bases/{kb_id}/wiki/lint` | Wiki 一致性检查 |
| Wiki | POST | `/api/knowledge_bases/{kb_id}/wiki/rebuild` | 重建 Wiki |
| 文档 | POST | `/api/documents/upload` | 上传文档（后台异步处理） |
| 文档 | POST | `/api/documents/batch` | 批量上传 |
| 文档 | GET | `/api/documents/upload/progress/{upload_id}` | 轮询上传/解析进度 |
| 文档 | GET | `/api/documents/chunk-config` | 获取分块配置 |
| 文档 | GET | `/api/documents/search` | 文档内容搜索 |
| 文档 | GET | `/api/documents` | 获取文档列表 |
| 文档 | GET | `/api/documents/{doc_id}` | 获取文档详情 |
| 文档 | PUT | `/api/documents/{doc_id}` | 更新文档 |
| 文档 | DELETE | `/api/documents/{doc_id}` | 删除文档 |
| 文档 | PUT | `/api/documents/{doc_id}/status` | 更新文档状态（SEC-4：下架删向量 / 上架后台重建） |
| 文档 | GET | `/api/documents/{doc_id}/preview` | 文档预览 |
| 文档 | GET | `/api/documents/{doc_id}/file` | **下载原文**（P1-2，MinIO 流式、`Content-Disposition` 支持中文名；对象缺失 404 / 存储不可用 503） |
| 文档 | GET | `/api/documents/{doc_id}/chunks` | 获取分块列表 |
| 文档 | GET | `/api/documents/{doc_id}/provenance` | 获取摄入溯源（版本/解析器/切片位置/向量映射；历史无记录返回 unknown） |
| 文档 | GET | `/api/documents/{doc_id}/source/{chunk_index}` | 引用溯源到原文片段 |
| 文档 | POST | `/api/documents/{doc_id}/reprocess` | 重新解析 |
| 文档 | POST | `/api/documents/batch/delete` | 批量删除文档 |
| 文档 | POST | `/api/documents/duplicate-detect` | 重复文档检测 |
| 会话 | POST | `/api/sessions` | 创建会话 |
| 会话 | GET | `/api/sessions` | 获取会话列表 |
| 会话 | GET | `/api/sessions/quick_questions` | 获取快捷问题 |
| 会话 | GET | `/api/sessions/{session_id}` | 获取会话详情 |
| 会话 | GET | `/api/sessions/{session_id}/export` | 导出会话（markdown / json） |
| 会话 | PUT | `/api/sessions/{session_id}` | 更新会话 |
| 会话 | DELETE | `/api/sessions/{session_id}` | 删除会话 |
| 会话 | POST | `/api/sessions/batch-delete` | 批量删除会话 |
| 分类 | POST | `/api/categories` | 创建分类 |
| 分类 | GET | `/api/categories` | 获取分类列表 |
| 分类 | GET | `/api/categories/{category_id}` | 获取分类详情 |
| 分类 | PUT | `/api/categories/{category_id}` | 更新分类 |
| 分类 | DELETE | `/api/categories/{category_id}` | 删除分类 |
| 标签 | POST | `/api/tags` | 创建标签 |
| 标签 | GET | `/api/tags` | 获取标签列表 |
| 标签 | PUT | `/api/tags/{tag_id}` | 更新标签 |
| 标签 | DELETE | `/api/tags/{tag_id}` | 删除标签 |
| 反馈 | POST | `/api/feedback` | 提交反馈 |
| 反馈 | GET | `/api/feedback` | 获取反馈列表 |
| 反馈 | GET | `/api/feedback/stats` | 获取反馈统计 |
| 反馈 | GET | `/api/feedback/{feedback_id}` | 获取反馈详情 |
| 反馈 | DELETE | `/api/feedback/{feedback_id}` | 删除反馈 |
| 反馈 | POST | `/api/feedback/like` | 点赞 |
| 反馈 | POST | `/api/feedback/dislike` | 点踩 |
| 学习 | GET | `/api/learning/stats` | 获取学习统计信息 |
| 学习 | GET | `/api/learning/misclassification` | 获取误分类分析 |
| 学习 | POST | `/api/learning/trigger` | 触发学习 |
| 学习 | POST | `/api/learning/record-execution` | 记录执行 |
| 学习 | POST | `/api/learning/record-feedback` | 记录反馈 |
| 学习 | PUT | `/api/learning/config` | 更新学习引擎配置 |
| 学习 | GET | `/api/learning/config` | 获取学习引擎配置 |
| 学习 | POST | `/api/learning/enable` | 启用学习引擎 |
| 学习 | POST | `/api/learning/disable` | 禁用学习引擎 |
| 实验 | POST | `/api/experiments` | 创建实验 |
| 实验 | GET | `/api/experiments` | 获取实验列表 |
| 实验 | GET | `/api/experiments/admin/legacy` | 管理员查看遗留空 owner 实验 |
| 实验 | GET | `/api/experiments/{experiment_id}` | 获取实验详情 |
| 实验 | POST | `/api/experiments/{experiment_id}/start` | 启动实验 |
| 实验 | POST | `/api/experiments/{experiment_id}/stop` | 停止实验 |
| 实验 | POST | `/api/experiments/{experiment_id}/allocate` | 分配实验流量 |
| 实验 | POST | `/api/experiments/{experiment_id}/metrics` | 记录实验指标 |
| 实验 | GET | `/api/experiments/{experiment_id}/metrics` | 获取实验指标 |
| 实验 | POST | `/api/experiments/{experiment_id}/analyze` | 分析实验 |
| 实验 | GET | `/api/experiments/{experiment_id}/result` | 获取实验结果 |
| 实验 | DELETE | `/api/experiments/batch` | 批量删除实验 |
| 配置 | GET | `/api/config` | 获取系统配置 |
| 配置 | GET | `/api/config/processing` | 获取文档处理配置 |
| 配置 | PUT | `/api/config/processing` | 更新文档处理配置 |
| 配置 | GET | `/api/config/model` | 获取模型配置 |
| 配置 | POST | `/api/config/reset` | 重置配置为默认值 |
| 配置 | GET | `/api/config/info` | 获取系统信息 |
| 模型服务 | GET | `/api/admin/models/snapshot` | 当前生效 registry 快照（含来源，管理员） |
| 模型服务 | GET | `/api/admin/models/usage` | 用量/Token/延迟/成本与熔断状态（持久化 + 进程内增量，管理员） |
| 模型服务 | GET | `/api/admin/models/index/status` | Embedding 索引画像与重建/回滚状态（管理员） |
| 模型服务 | POST | `/api/admin/models/index/rebuild` | 后台重建向量索引并自动应用新 Embedding 配置（管理员） |
| 模型服务 | POST | `/api/admin/models/index/rollback` | 回滚索引与 Embedding 路由到重建前版本（管理员） |
| 模型服务 | GET/POST/PATCH/DELETE | `/api/admin/models/providers*` | Provider 管理（管理员） |
| 模型服务 | POST | `/api/admin/models/providers/test` | 未保存 Provider 的连接测试（管理员） |
| 模型服务 | POST/GET | `/api/admin/models/providers/{id}/test`、`.../models` | 已存 Provider 连接测试 / 远端模型发现（管理员） |
| 模型服务 | GET/POST/PATCH/DELETE | `/api/admin/models/deployments*` | 模型管理（管理员） |
| 模型服务 | GET/PUT | `/api/admin/models/routes` | 任务路由（管理员） |
| 模型服务 | POST | `/api/admin/models/apply` | 校验并应用模型配置（管理员） |
| 坏例 | POST | `/api/badcases` | 提交坏例反馈 |
| 坏例 | GET | `/api/badcases` | 获取坏例列表 |
| 坏例 | GET | `/api/badcases/stats` | 获取坏例统计 |
| 坏例 | GET | `/api/badcases/categories` | 获取坏例分类列表 |
| 评估 | POST | `/api/evaluate/retrieval` | 单次检索评估 |
| 评估 | POST | `/api/evaluate/retrieval/batch` | 批量检索评估 |
| 评估 | POST | `/api/evaluate/generation` | 单次生成评估 |
| 评估 | POST | `/api/evaluate/generation/batch` | 批量生成评估 |
| 审计 | GET | `/api/audit` | 审计日志分页查询（管理员，见 §17） |
| 通知 | WS | `/api/ws/notifications` | 通用实时通知通道 |
| 通知 | WS | `/api/ws/kb` | 知识库变更通知 |
| 通知 | WS | `/api/ws/docs/{kb_id}` | 文档变更通知 |
| 文档 | WS | `/api/documents/upload/progress/ws/{upload_id}` | 上传进度实时通知 |
| 健康检查 | GET | `/` | 根路径信息 |
| 健康检查 | GET | `/health/live` | 浅探活（进程可响应） |
| 健康检查 | GET | `/health/ready` | 就绪探针（DB/Redis/Milvus/MinIO，503 表示未就绪） |
| 健康检查 | GET | `/health` | 兼容旧探针（等同 live） |
| 健康检查 | GET | `/health/detail` | 详细健康检查（管理员，含 Ollama 与错误信息） |
| 健康检查 | GET | `/health/e2e` | 端到端探针（管理员）：真实提问一次，200 `{ok, latency_ms, answer_type, rid}`；503 `{ok:false, stage, latency_ms, rid}`，`stage` ∈ `model_unreachable` / `generation` / `timeout`；间隔内重复调用 429 + `Retry-After`；`HEALTH_E2E_ENABLED=false` 时 404 |
| 监控 | GET | `/metrics` | 获取 Prometheus 监控指标 |
| 监控 | POST | `/metrics/reset` | 重置监控指标（需 `X-Admin-Key`） |
| 追踪 | GET | `/api/traces` | 获取请求追踪列表 |
| 项目助手 | GET | `/api/project-assistant/models` | 本地模型目录（仅本地 chat 模型，无外部降级，见 §19.1） |
| 项目助手 | POST | `/api/project-assistant/conversations` | 创建隔离的带引用追问会话（见 §19.2） |
| 项目助手 | POST | `/api/project-assistant/conversations/{id}/turns` | 带引用追问，服务端校验引用 ID（见 §19.3） |
| 项目助手 | GET | `/api/project-assistant/conversations/{id}` | 读取本人会话与轮次（见 §19.4） |
| 追踪 | GET | `/api/traces/{trace_id}` | 获取单条追踪详情 |
| 追踪 | POST | `/api/traces/{trace_id}/diagnosis` | 只读确定性首次缺失定位（服务端加载证据与溯源、鉴权、禁伪造；M3-04a 区分 RRF Top-K/重排窗口/回退/低分与回答有效性） |
| 个人随笔 | GET/POST | `/api/personal/notes` | 个人空间随笔列表/创建（仅独立个人 JWT，写请求带 `client_request_id`，见 §0.6） |
| 个人随笔 | GET/PATCH/DELETE | `/api/personal/notes/{note_id}` | 详情/乐观版本更新/软删(202)或彻底删除(200)（待清理无正文，见 §0.6） |
| 个人随笔 | GET | `/api/personal/notes/{note_id}/revisions/{version}` | 读取不可变历史修订（见 §0.6） |
| 个人随笔 | GET | `/api/personal/notes/export` | 导出本人活动随笔 JSON/Markdown（见 §0.6） |

> **批量与分页上限（SEC-18）**：会话列表 `limit` 上限 500；会话/文档批量删除单次 ID 上限
> `BATCH_DELETE_MAX_IDS`（默认 200，超限 400）；知识库批量删除上限 1000；
> 反馈/坏例列表 `limit` 上限 200；评估批量样本上限见 §14（`EVAL_BATCH_MAX_SAMPLES`）。