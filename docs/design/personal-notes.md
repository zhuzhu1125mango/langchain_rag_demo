# P1-00 个人随笔契约与交互设计

> 状态：待确认（P1-00 设计、接口契约、交互原型与合成夹具；不建生产表、不迁移数据库、不引入真实私人日记）
>
> 对应路线图：[personal-agent-roadmap.md](personal-agent-roadmap.md) P1-00（第一张任务单）· [验收场景](personal-agent-roadmap.md#acceptance)
>
> 交互原型：[personal-notes-prototypes.html](personal-notes-prototypes.html)（单文件离线可打开，数据全部为合成样本）
>
> 合成夹具：[backend/tests/fixtures/personal_assistant/](../../backend/tests/fixtures/personal_assistant/)（两个虚构用户、PA01–PA06 正反例）

## 1. 目标与边界

P1-00 只冻结最小工作流：**记下来 → 找得回 → 手选素材**。本批交付设计、契约、原型与脱敏合成夹具，供维护者复核后再进入 P1-01 数据与 API 实施。

**本批做**：

- 盘点现有账号、权限、记忆、存储、删除、模型管理与追踪能力，明确可复用点与缺口；
- 定义个人随笔、不可变修订、标签、发生时间与时区、时间线、素材选择的数据契约与 API 契约；
- 明确个人空间与工程项目空间的数据隔离、清理与不进入通用检索/日志的边界；
- 定义随笔到文章的段落来源与版本关系（为 P2a/P3a 预留稳定引用）；
- 提供手机速记、桌面时间线、文章素材选择三种可交互原型；
- 建立 PA01–PA06 的正例与反例合成样本，固定期望的来源 ID 与版本。

**本批不做**：

- 不创建生产数据库表、不写 Alembic 迁移、不修改现有接口行为；
- 不引入任何真实私人日记、声音、照片或人脸；
- 不提前进入语音、通话、数字人或模型生成链路；
- 不把个人随笔加入公共知识库、普通聊天上下文、共享语义缓存或通用 Trace；
- 不启动 M4/M5，不扩大现有盲测集，不操作生产数据。

## 2. 现有能力盘点

| 能力 | 现状与代码依据 | P1-00 结论 |
|---|---|---|
| 账号与身份 | JWT / API Key 双通道，`get_current_user` 解析当前用户；开发环境未配置凭据时默认匿名身份 `default` 仍可能得到 `is_authenticated=True`，全局共享 API Key 会映射为 `api_key_user`。[backend/src/auth.py](../../backend/src/auth.py) | 个人随笔必须绑定**独立、有效的个人账号身份**（真实用户记录 `users.id`）。开发匿名默认身份 `default`、全局共享 API Key 的 `api_key_user` 首版一律不得访问个人随笔（返回 401/403，不进入业务查询）；用户独立 API Key 首版也不开放个人随笔访问。个人接口只从服务端认证上下文取 `user_id`，不接受请求体/查询参数自报用户。 |
| 权限与多租户 | `require_owner(owner_id, current_user)` 校验资源归属；生产环境空 `owner_id` 的遗留数据拒绝访问；管理员通过 `users.is_admin` 判定。[backend/src/auth.py](../../backend/src/auth.py) | 个人笔记以 `user_id` 为唯一所有者，跨用户访问统一 404，不泄露记录是否存在；**管理员不默认拥有读取其他用户私人笔记的权限**，管理接口/导出/审计也不返回私人正文。 |
| 客户端身份隔离 | `authScope` 保存当前账号，`authGeneration` 在登录/退出/换号时递增；迟到响应通过 `isAuthScopeCurrent` 丢弃。[frontend/src/utils/authScope.ts](../../frontend/src/utils/authScope.ts) | 个人随笔页面/草稿缓存键必须包含 `authScope`，在途请求返回前核对 `authGeneration`；切换账号清空内存草稿。 |
| 记忆 | 现有 Agent 记忆按会话写入 Milvus（`kb_id="memory"`，`document_id=uuid5("agent-memory:{session_id}")`），会话/账号删除时按文档 ID 清理。[backend/src/services/agent_memory.py](../../backend/src/services/agent_memory.py) | 个人随笔不是会话记忆：独立表、独立归属与清理；不沿用共享 `memory` 命名空间，也不默认写入向量库。 |
| 对象存储 | `MinioService` 提供上传/下载/删除/预签名与文本读写；账号注销时尽力删除原文件。[backend/src/services/minio_service.py](../../backend/src/services/minio_service.py) | P1-00 不设计附件；P1-04 扩展图片时再定义独立桶前缀、授权预览与删除清理，不能复用文档原文件键。 |
| 导出与注销 | `export_user_data` 导出用户数据；`delete_user_account` 按 owner 级联删除数据库行，并清理向量、MinIO、语义缓存与 KB 列表缓存；记忆/向量清理失败记录 `REPORTABLE`。[backend/src/services/account_service.py](../../backend/src/services/account_service.py) | P1-01 必须把个人笔记、修订、标签与清理任务纳入导出与注销；清理失败可见、可重试，不能只删主记录。 |
| 模型管理 | `ModelRegistry` 支持 `ollama` / `openai_compatible` Provider、Model、Route 三层注册；`ProviderConfig.is_external()` 区分外部模型，路由支持 fallback。[backend/src/services/model_registry.py](../../backend/src/services/model_registry.py) | P1-01 的增删改查与导出不依赖模型和向量服务；P3 生成前再校验本地模型与外部降级边界。 |
| 追踪 | `RequestTrace` 含 `user_id`、`primary_mode`、`retrieval_evidence` 等字段；TraceCollector 记录请求级观测。[backend/src/models/request_trace.py](../../backend/src/models/request_trace.py) | 个人随笔正文、草稿、标签与素材片段不进入通用 Trace、通知、异常日志或共享缓存；如记录操作审计，只保存不透明 ID、版本号与耗时。 |
| 前端框架 | Vue 3 + Pinia + Vue Query + Element Plus；路由与导航在 `frontend/src/router`、`frontend/src/components/AppSidebar.vue`；项目交接页使用本地导入只读报告。[frontend/src/views/ProjectReviewView.vue](../../frontend/src/views/ProjectReviewView.vue) | P1-02 只在侧栏增加一个「随笔」入口；手机优先，沿用现有主题、焦点与减少动效约定；不复制工程页面状态。 |

**尚未具备**：个人空间实体、个人笔记/修订/标签表、个人 API、个人前端路由、个人数据导出/注销覆盖、素材快照与文章段落来源表。以上由 P1-01 起按依赖实现，P1-00 只冻结契约。

## 3. 空间隔离模型

```text
用户（users.id）
├─ 个人空间 personal（space_key = "personal"）
│   ├─ personal_notes / personal_note_revisions / personal_tags
│   ├─ 仅本人可见；默认不进入公共 KB、聊天上下文、Wiki、共享语义缓存、通用 Trace
│   └─ 独立导出与清理；授权只对指定范围与期限生效
└─ 工程空间 project（既有 owner_id + project_id / kb_id）
    ├─ 知识库、文档、项目交接、项目问答、检索 Trace
    └─ 默认不可被个人空间读取；P7 跨空间使用必须显式授权指定项目/版本/期限
```

约束：

1. 个人接口固定操作 `space_key="personal"`，请求体不接受 `project_id`、`kb_id`、`owner_id` 或任意空间覆盖字段；传入即 400。
2. 工程接口不读取个人表；个人检索/素材选择不查共享 Milvus、Wiki 或普通聊天会话。
3. 个人记录包含 `space_key` 与 `user_id` 双列；任何查询同时带这两个条件，跨用户或跨空间统一 404。
4. 仅项目可见的记录（夹具 `project-only-001`）只存在工程空间，不出现在个人列表、个人搜索、个人导出与素材选择中。
5. 授权模型（PA06）：未来的跨空间授权绑定 `grantee_user_id`、`space_key`、`resource_id`、`purpose`、`expires_at`、`revoked_at`；过期或撤回后不可复用，默认查询不自动扩大范围。
6. 身份门槛：个人接口在进入任何业务逻辑前完成认证与身份类型校验；`default` 匿名身份、共享 `api_key_user`、用户独立 API Key（首版）与管理员越权读取均在入口拒绝。**未经授权/认证失败的请求不得进入模型调用、向量检索、共享语义缓存或通用 Trace**；拒绝日志只记录结果码与请求元数据，不记录正文/标签。

## 4. 数据契约

### 4.1 实体与关系

| 实体 | 关键字段 | 不变式 |
|---|---|---|
| `personal_notes` | `id UUID`、`user_id`、`space_key='personal'`、`current_revision INT`、`created_at`、`updated_at`、`deleted_at NULL`、`delete_state`（`active` / `pending_cleanup` / `deleted`）、`client_request_id`（创建去重键） | 所有查询带 `user_id + space_key`；`current_revision` 只指向已存在的不可变修订。 |
| `personal_note_revisions` | `id UUID`、`note_id`、`user_id`、`version INT`、`title`、`body`、`event_time TIMESTAMPTZ`、`timezone IANA`、`tags JSONB`（规范化标签名数组）、`source`（`create`/`edit`/`import`）、`client_request_id`、`created_at` | **不可变**：只插入，不 UPDATE/DELETE（账号注销级联除外）；`(note_id, version)` 唯一；`(user_id, client_request_id)` 唯一防重复写入。 |
| `personal_tags`（查询索引，可由修订重建） | `user_id`、`tag_normalized`、`note_id`、`revision_version` | 仅索引当前有效修订的标签；不是内容事实来源；删除/恢复时按修订重建。 |

**为何修订不可变**：文章段落来源必须指向确切的 `note_id@version`；若修订可原地覆盖，旧文章引用会悄悄指向被改写的文字。编辑、改标签、改发生时间都生成新修订，旧修订保留可追溯。

**不可变与彻底删除的边界**：日常编辑/删除入口不原地覆盖或改写修订；但用户主动要求彻底删除自己的私人内容时，允许清除该笔记的全部敏感字段（标题、正文、标签、全部修订内容），只保留不可逆删除墓碑（`id`、`user_id`、`delete_state='deleted'`、删除时间、清理审计结果）。彻底删除不可恢复，旧文章段落引用解析为 `source_available=false`，不得继续返回已清除正文。

### 4.2 时间与时区

- 每条修订保存两个时间：`event_time`（事情发生/记录所指时刻，带时区偏移的瞬时）与 `created_at`（写入系统的时刻，服务端生成）。
- `timezone` 保存记录时客户端/用户选择的 IANA 时区（如 `Asia/Shanghai`、`America/Los_Angeles`），用于展示原始时区与解释日期。
- 时间线/周记分组按查询参数 `tz` 把 `event_time` 转换到目标时区后切日/切周；`created_at` 只用于审计与补记判断，不决定素材归属周期。
- 周期边界使用半开区间 `[start, end)`，周起始默认周一 00:00（目标时区），由请求显式传入 `from/to` 或 `week_start` 计算，服务端不依赖服务器本地时区。
- 补记允许 `event_time` 早于 `created_at`；相同 `client_request_id` 重复提交返回同一记录，不生成重复条目。

### 4.3 修订链与段落来源（为 P2a/P3a 预留）

```text
personal_note (id)
  └─ revision v1 ──► revision v2 ──► revision v3   （parent_version 指向前一修订；不可变）
article (id)
  └─ article_version v1 ──► article_version v2      （parent_version_id；不可变）
        └─ paragraph[0..n]
              └─ paragraph_source: (article_version_id, paragraph_index, paragraph_hash)
                    ├─ source_note_id
                    ├─ source_note_version
                    ├─ source_range: char_start..char_end
                    ├─ source_quote_hash
                    ├─ usage: quote | paraphrase | suggestion
                    └─ generated_batch_id（手动编辑时为空，origin=user_edit）
```

规则：

1. 段落来源只指向已存在的 `(note_id, version)`；引用范围与引用文本哈希同时保存，读取时校验哈希，不一致显示「来源版本异常」而不是静默替换。
2. 文章每次修改生成新 `article_version`，保留 `parent_version_id`；手改段落记录 `origin=user_edit` 与原始来源关系，不覆盖旧版本。
3. 素材选择生成不可变 `material_snapshot`（来源 `note_id@version` 列表 + 过滤条件 + 生成时间）；生成前来源被撤回/删除、或生成中来源改变时，批次标记 `invalidated`，不落为有效稿（PA04）。
4. 来源笔记被删除后：旧文章版本保留历史引用但解析为 `source_available=false`，展示删除提示；新素材选择与生成不再使用已删除修订；删除前需列出受影响文章段落供用户选择处理（P2a-03）。

### 4.4 合成夹具约定

夹具位于 `backend/tests/fixtures/personal_assistant/`，顶层标记 `"synthetic": true`、`"fixture_version": "personal-notes-v1"`，只含虚构用户与虚构文本。文件：

- `users.json`：两个虚构用户 `user-a`（Asia/Shanghai）、`user-b`（America/Los_Angeles）。
- `notes.json`：跨周记录、不同时区、重复请求、补记、反悔（意向变化）、待清理删除记录、仅项目可见记录。
- `pa01.json`–`pa06.json`：每个 PA 场景一个正例与一个反例，固定 `source_ids`、`source_versions`、期望可见/排除结果与禁止项。

## 5. API 契约（拟新增，P1-01 实施）

统一前缀 `/api/personal/notes`；认证只取服务端当前用户，且必须是**独立、有效的个人账号身份**（`default` 匿名身份、全局共享 API Key 的 `api_key_user`、用户独立 API Key 首版均拒绝）；**静态路由 `GET /export` 必须先于动态 `GET /{note_id}` 注册**；响应不返回密码、密钥或其他用户信息；错误体统一 `{ "detail": { "code": "...", "message": "..." } }`，不泄露记录存在性。

| 方法与路径 | 请求 | 成功响应 | 失败与边界 |
|---|---|---|---|
| `POST /api/personal/notes` | `{ client_request_id, title?, body, event_time, timezone, tags?, source? }` | `201 { note, revision }`；同一幂等键重放返回 `200` 同一 `note/revision`，响应头 `Idempotent-Replay: true` | 401/403 身份不合规；400 校验失败/缺少 `client_request_id`；409 `idempotency_conflict`（同 `client_request_id` 但操作/目标/请求摘要不同）；413 超过正文上限（建议 100,000 字符，未测）。 |
| `GET /api/personal/notes` | 查询 `cursor?`、`limit`（默认 50，最大 100）、`from?`、`to?`、`tz`（默认用户时区）、`tag?`、`q?`、`include_deleted?` | `200 { items: NoteSummary[], next_cursor, tz, range }`；按 `(event_time DESC, id DESC)` 游标分页 | 401/403；400 非法游标/时区；默认只返回 `active`；`include_deleted=true` 仅额外返回 `pending_cleanup` 的无正文摘要（`id`、`delete_state`、`deleted_at`、`version`，无标题/正文/标签）；永久删除（`deleted`）永不返回；`q` 只搜索本人 `active` 当前修订，不触碰项目空间。 |
| `GET /api/personal/notes/{note_id}` | — | `active`：`200 { note, current_revision, revisions: RevisionSummary[] }`；`pending_cleanup`：`200 { note_id, delete_state: "pending_cleanup", deleted_at, version }`（无正文/标题/标签/修订内容） | 401/403；404（不存在、他人、已彻底删除）；清理期间只允许查看无正文状态，不返回修订正文。 |
| `GET /api/personal/notes/{note_id}/revisions/{version}` | — | `active`：`200 Revision`（完整正文、标签、时间、时区） | 401/403；404（含版本不存在/不属于该笔记/`pending_cleanup` 期间不可读正文/已彻底删除）。 |
| `PATCH /api/personal/notes/{note_id}` | `{ expected_version, title?, body?, event_time?, timezone?, tags?, client_request_id }` | `200 { note, revision }`；生成新 `version = expected_version + 1` | 401/403；400 无任何变更/缺少 `client_request_id`；404；409 `version_conflict`（返回当前 `version` 与 `updated_at`，不返回正文/他人内容）；409 `idempotency_conflict`；同幂等键重放返回同一结果。 |
| `DELETE /api/personal/notes/{note_id}` | `{ client_request_id, expected_version?, permanent?: false }`（`client_request_id` 必填） | 默认软删除：`202 { note_id, delete_state: "pending_cleanup", deleted_at }`；`permanent=true`：`200 { note_id, delete_state: "deleted", purged: true, deleted_at }`（立即清除标题/正文/标签/全部修订）；同幂等键重放返回同一结果 | 401/403；400 缺少 `client_request_id`；404；409 `version_conflict`/`idempotency_conflict`；后台清理失败保持 `pending_cleanup` 并允许重试，不伪装 `deleted`。 |
| `GET /api/personal/notes/export` | `format=json\|markdown` | `200` 仅当前用户个人空间 `active` 笔记、修订、标签；不含项目记录、其他用户、`pending_cleanup` 正文与已彻底删除内容；**无数据时返回 200 + 空导出结构** | 401/403；**不返回 404**（不通过 404 隐藏/泄露信息）。 |

**请求校验与一致性要点**：

- `title` ≤ 200 字符；`body` ≤ 100,000 字符；`tags` 最多 32 个、单个 ≤ 32 字符、NFKC + 去空白 + 小写归一，重复标签去重；`timezone` 必须是 IANA 名称；`event_time` 必须带时区偏移或由 `timezone` 明确解释；不接受 `user_id`、`space_key`、`project_id`、`kb_id`。
- **所有写请求（POST / PATCH / DELETE）都必须带 `client_request_id`**（UUID/ULID）；缺失返回 400。
- **幂等键覆盖操作、目标与完整请求摘要**：`(user_id, client_request_id)` 唯一约束之外，记录 `operation`（create/update/delete）、`target_id`（create 为 `new`）与规范化请求摘要；同 `client_request_id` 同操作/目标/摘要重放返回首次结果（含状态码与响应头 `Idempotent-Replay: true`），不重复执行；同 `client_request_id` 但操作/目标/摘要不同返回 `409 idempotency_conflict`；并发重复提交只有一个写入成功。
- **版本冲突规则**：PATCH/DELETE 带 `expected_version` 时原子比对当前版本；不匹配返回 `409 version_conflict`，只返回当前 `version` 与 `updated_at`（不返回正文）；该次请求的幂等记录固定为这个冲突结果，重试必须使用新的 `client_request_id` 与最新 `expected_version`；不得静默覆盖或另存他处。
- **删除/清理规则**：状态机 `active → pending_cleanup → deleted`（或用户主动 `active → deleted` 彻底删除）。`pending_cleanup` 期间只允许无正文状态（不展示/不返回标题、正文、标签、修订内容；搜索与导出不返回；素材选择不可选）；后台清理成功清除敏感字段并置 `deleted`，失败保持 `pending_cleanup` 可重试；`deleted` 后详情/修订/搜索/导出统一 404 或排除，`include_deleted` 只覆盖 `pending_cleanup`。
- **导出规则**：静态 `/export` 路由优先于动态 `{note_id}`；空导出返回 200；Markdown/JSON 内容只来自本人 `active` 数据，不包含已删除/待清理正文、项目空间或他人数据；导出不触发模型/向量/通用 Trace。
- 读取他人记录、不存在记录与已彻底删除记录返回完全相同的 404 体；不做「是否属于你」提示；管理员默认不因 `is_admin` 获得私人正文读取入口。
- **未授权隔离**：认证/身份校验失败在任何业务查询、模型调用、Embedding/Milvus 检索、共享语义缓存与通用 `RequestTrace` 之前返回；个人笔记正文、标签、素材片段不写入通用 Trace、通知、异常日志或共享语义缓存；审计只记录 `note_id` 哈希/不透明 ID、版本、动作、耗时、结果码。
- **错误语义区分**：`model_unavailable`（本地模型服务未启动/未配置，基础随笔功能不受影响，仅模型生成类功能不可用并提示）与 `network_offline`（客户端无法连接服务端，保存/读取失败保留输入、不得标记已保存）是不同错误；P1-01 不依赖模型或向量服务：模型、Milvus、Redis 不可用时增删改查、列表、版本读取、导出、软删除仍可用。

## 6. 三种交互原型与状态反馈

原型文件：[personal-notes-prototypes.html](personal-notes-prototypes.html)。包含三个可切换视图，全部使用合成数据，不联网、不调用模型。

### 6.1 手机速记

- 首屏：大号正文输入区、字数、事件时间（默认当前时刻，可改）、时区（默认设备时区）、标签快捷输入、保存按钮；底部显示保存状态。
- 必须可见的状态：`保存中…`、`已保存（版本 N）`、`未保存（有改动）`、`保存失败（输入已保留，可重试）`、`版本冲突（已有更新版本，请选择重新载入或另存为新随笔）`、`删除待清理（后台清理中，可重试）`。
- 离开未保存页面（路由/切账号/关闭）必须提示；切账号立即清空草稿，旧账号迟到保存结果不得写入新账号界面（PA02）。
- 重复点击保存使用同一 `client_request_id`，只生成一条记录；离线/保存失败保留原文与标签（PA01）。
- **保存期间继续输入**：提交时冻结标题/正文/标签/事件时间/时区/基础版本与身份快照；保存进行中的新编辑保持「未保存（有改动）」并生成新的 `client_request_id`；旧请求返回时只把冻结快照记为已保存，不得把当前最新内容误标为已保存，也不得把再次点击当作旧请求重放（PA01 验收反例 `save-race-during-request`）。
- **错误区分**：`network_offline`（网络断开/保存请求失败）保留本地输入并允许重试；`model_unavailable`（本地模型服务未启动）不影响速记保存/读回，只在模型辅助功能处单独提示，不能混为「已保存」或「网络断开」。

### 6.2 桌面时间线

- 左侧按目标时区切日/周分组，显示事件时间、原始时区、标题/摘要、标签、修订版本与删除状态；顶部提供时区切换、日期范围、标签过滤、关键词搜索。
- 右侧详情：正文、当前版本、历史版本只读列表、编辑入口、删除入口与「删除待清理」可见反馈；过期编辑提交显示版本冲突并保留本地输入。
- **待清理只展示无正文状态**：`pending_cleanup` 条目的列表/详情不展示标题、标签、正文、摘要与历史修订内容，只显示删除状态、版本与可重试提示；彻底删除后从正常视图消失。
- 列表按 `event_time` 分组，不按 `created_at`；补记条目归入事件时间所在日/周；时区切换只改变分组与展示，不改写存储的 `event_time`/`timezone`（PA03）。
- 切换账号后列表、详情、搜索缓存、草稿、素材勾选、预览与快照全部替换/清空为该账号数据，不残留上一账号内容（PA02）。

### 6.3 文章素材选择

- 左侧按当前登录账号的日期/标签筛选并勾选素材，**默认不勾选任何素材**；支持「排除」指定条目；排除与未勾选条目不进入素材快照。
- 右侧预览：入选条目清单、每条来源 `note_id@version`、字数/字符统计、生成按钮、过期/已删除来源警告；生成前撤回、生成中删除会使批次 `invalidated`，不显示为有效稿（PA04）。
- **待清理/已删除素材不展示私人正文**：`pending_cleanup` 条目不可勾选、不可排除、不进入快照，只展示无正文状态；彻底删除后不出现。
- **账号切换**：素材页与手机/时间线共享当前账号状态；切换账号立即作废旧操作，清空手机草稿、素材勾选、排除集合、预览、段落来源与快照，并按新账号重新加载个人素材（PA02 验收反例 `account-switch-material-mobile`）。
- 生成结果按段落展示来源 chip（可展开定位到原文修订范围）；`model_unavailable` 时仍保留提纲与人工编辑、不自动发布；`network_offline` 时明确提示连接失败并保留本地状态，两者不混用。
- 仅展示个人空间素材；工程空间同关键词记录不出现，除非有未过期且范围明确的显式授权（PA06）。

## 7. PA01–PA06 合成样本与正反例

夹具文件 `backend/tests/fixtures/personal_assistant/pa01.json`–`pa06.json`，每个文件含 `positive` 与 `negative` 两例，固定 `source_ids`、`source_versions` 与期望结果；PA01/PA02 另含 `acceptance_counterexamples` 正式验收反例（保存期间继续输入、切账号后素材/手机/待清理状态）。

| 编号 | 场景 | 正例期望 | 反例（必须拒绝/不通过） |
|---|---|---|---|
| PA01 | 模型离线、重复点保存、刷新 | 模型/向量服务关闭仍保存；相同 `client_request_id` 重放只生成一条；刷新后原文可读可改；失败时输入保留 | 重复点击生成两条；离线丢输入；刷新后丢失或覆盖原文；**保存期间继续输入时旧请求返回把最新内容标为已保存、重复点击被当作重放、旧请求覆盖新草稿**（`save-race-during-request`） |
| PA02 | A 保存后慢退出，B 同标签登录并后退 | 只显示 B 的数据；A 的在途响应按 `authGeneration` 丢弃；无 A 的草稿/缓存；素材默认不勾选 | 出现 A 的随笔、草稿、迟到结果；B 页面残留 A 缓存；**切到 B 后素材页仍固定显示/预选 A 的记录、手机保留旧输入、待清理素材展示私人正文**（`account-switch-material-mobile`） |
| PA03 | 周日深夜记录、周一补记、跨时区查看 | `event_time` 决定日/周归属；补记不按 `created_at` 漂移；切换时区可解释且不重复 | 按 `created_at` 分组导致漏记/错周；跨时区重复或消失 |
| PA04 | 生成前撤回一条，生成中再删除一条 | 撤回条目不进入发送内容；生成中删除使批次失效，不落有效稿；保留快照版本 | 撤回/删除内容仍送出；失效批次保存为有效稿；来源版本被改写 |
| PA05 | 先有离职想法，后决定继续工作 | 能区分历史意向与当前决定；来源定位到具体修订 ID/版本 | 把意向写成「已辞职」；当前决定仍写「想辞职」；来源不可定位 |
| PA06 | 私人和工程记录含同一关键词 | 默认隔离；个人只返回个人记录；授权仅对指定范围与期限生效，过期不可复用 | 个人搜索返回工程记录；过期/撤回授权仍可读取；跨用户可见 |

## 8. 复核检查单

复核 P1-00 时逐项确认：

1. 文档是否清楚区分个人空间与工程空间，以及未授权/过期授权的行为；未授权请求是否明确禁止进入模型、向量检索与通用 Trace；
2. API 契约是否覆盖创建、游标列表、详情、版本更新、软删除/彻底删除、导出，且错误码不泄露记录存在性；静态 `/export` 是否优先于动态 ID、空导出是否 200、所有写操作（含 DELETE）是否都要求 `client_request_id`、幂等键是否覆盖操作/目标/请求摘要、版本冲突与待清理无正文状态是否一致；
3. 手机速记/桌面时间线/文章素材选择三种原型是否覆盖保存中、已保存、未保存、版本冲突、删除待清理反馈，并修复保存期间继续输入、切账号清理素材/手机/快照、待清理隐藏正文；
4. 个人身份是否要求独立有效个人账号，开发匿名默认身份、共享 API Key、用户独立 API Key 首版与管理员越权是否明确禁止；
5. PA01–PA06 是否各有正例与反例/正式验收反例、固定来源 ID 与版本、全部为合成数据；
6. 是否明确不建生产表、不迁移数据库、不引入真实私人日记、不进入语音与数字人；
7. 是否与 [personal-agent-roadmap.md](personal-agent-roadmap.md) 的 P1-01 依赖一致，复核通过后再进入 P1-01 数据与 API 实现。


## 9. 隐私整改补充（2026-12-28，PR #105）

`review-7461925` 指出 B2 个人随笔隐私暂不通过，以下为已完成整改与约束：

- **幂等记录去敏感**：`personal_note_idempotency` 只保存 `operation / target_id / request_digest / status_code / note_id / revision_version / error_code`，不再持久化 `response_body`。运行时不读取正文缓存：活动状态按当前归属与记录修订号从主表重建响应；软删除、待清理、彻底删除后旧创建/修改请求返回 404，既不返回正文也不重建记录；删除请求重放只返回最小删除状态；版本冲突重放只恢复版本号（不含敏感内容）；并发重复创建由唯一约束回滚后走同一重建逻辑。
- **整账号导出身份统一**：`GET /api/auth/account/export` 与个人随笔接口共用 `src/services/personal_identity.require_personal_account`（仅有效个人账号 JWT）。开发匿名、全局共享 API Key、用户个人 API Key、管理员应急 Key 均拒绝；管理员 JWT 只能导出本人数据；跨账号仅返回本人随笔。
- **待清理闭环**：`personal_notes` 新增 `cleanup_last_attempt_at / cleanup_last_error`（只记异常类别，不记异常消息/正文）。`run_pending_cleanup_once` 按 `delete_state='pending_cleanup'` 扫描，逐条独立事务清理，失败记录次数并按指数退避（上限 300s）重试；数据库状态即持久化队列，进程重启后自动恢复；与用户手动彻底删除并发时以行锁/最终状态为准；`periodic_personal_notes_cleanup` 已接入 FastAPI lifespan，应用关闭时取消。
- **历史数据迁移**：迁移 `b1c2d3e4f5a6` 新增加字段，从历史 `response_body` 提取 `note_id / revision_version / error_code` 后删除该列（PostgreSQL 与 SQLite 演练分支），历史标题/标签/正文不再残留。降级只恢复空列，不回填敏感内容。
- **验证范围**：新增 `backend/tests/test_p1_privacy_remediation.py` 覆盖幂等最小化、活动重放重建修订、软删/彻底删/失败重试/重启恢复/与彻底删除竞态、真实 API 轮询、账号注销清理、导出权限矩阵与并发重复提交；`test_p1_01_personal_notes.py` 既有回归与迁移静态校验全部通过。
- **复核整改（PR #109，`review-89030a4`）**：幂等重放目标版本落后当前版本时返回 409 `version_conflict` + 最新 `current_version`，冲突重放回传主表最新版本；清理队列 SQL 侧按退避到期筛选，避免队首大量退避任务饿死新到期记录；浏览器同时存在 JWT 与 localStorage API Key 时个人接口/整账号导出只发 JWT（`isJwtOnlyRequest`）。
- **复核整改（PR #110，`review-89030a4`）**：迁移 `b1c2d3e4f5a6` 降级仅恢复空 `response_body` 并移除清理状态列，保留不含正文的最小索引列与索引；升级按 schema 状态幂等执行并仅对含 `response_body` 的行回填；隔离 PostgreSQL 16.14 真实往返（升级→降级→升级→活动/删除/冲突重放语义）通过，证据 `.local/project-assistant/p1-01a/postgres-roundtrip-evidence.log`。
- **复核整改（P0，`review-835f4dd`，迁移测试保护）**：`test_p1_01a_privacy_migration_postgres.py` 不再清空传入数据库的 `public` schema，改由 `backend/tests/pg_isolation.py` 夹具用 `P1_TEST_PG_ADMIN_URL` 创建随机命名独占空库（回环地址、`p1_isolated_` 前缀 + 随机注释标记）并在结束时只销毁该库；任何 DDL 前校验同步/异步驱动同库、注释标记、初始为空，否则拒绝。新增非空库哨兵保留、双连接不一致（URL 与运行时）、非隔离名/远端/非 PostgreSQL、非夹具库不删除、无 CREATEDB 权限跳过等拒绝测试；隔离 PostgreSQL 16.14 5 passed，未设置环境变量时 5 skipped，运行后无残留隔离库，证据 `.local/project-assistant/p0-migration/pg-isolation-evidence.log`。
- **隔离真实联调（2026-12-28）**：合成账号 + 隔离 dev 栈跑通创建/修改/刷新/响应丢失重试（同请求 ID 只落一条）/草稿保护/冲突与历史/软删待清理→后台彻底清理→旧请求 404/彻底删 404/JSON·MD·整账号导出/双凭据/双账号隔离/模型与向量不可用/390 视口，证据 `.local/project-assistant/p1-02/integration/`。真实 PostgreSQL 迁移回退已在隔离 16.14 验证；真实私人数据仍待复核放行。
- **复核整改（P0，`review-835f4dd`）**：保存成功与离开动作分离：`handleSave` 返回 `{ok, clean}`，在完成列表/详情异步刷新后重新核对账号、目标与最新草稿；`confirmSaveThenSwitch` 等待在途保存结束后只有 `clean && !needsDraftGuard()` 才执行切换，否则保留当前草稿并重新弹出确认。`resetDraftToBlank` 使在途保存失效时同时结束 `saving`，修复等待保存后新建页面残留「保存中」；失败/冲突留在草稿不自动切换；离页、账号切换、新建、编辑另一条、历史版本共用同一确认流程。新增 Vitest 6 项与 Chromium 复核反例重放（保存期间编辑为 B 不再被清空、无新增编辑时 C 可直接保存）。

### P1-03 B 线后端：素材筛选、排除、预览与选集导出（2026-12-29，`review-bcb6e37` 授权）

- **授权边界**：正式授权启动 P1-03。后端先交付选集 API（独立 PR），前端工作台、隔离试用环境、七天模板与合成验收随后单独 PR 交付；真实 7 天本人记录由本人自愿填写，不代填、不把正文/导出文件/私人截图提交仓库。
- **API**：`POST /api/personal/notes/material-preview` 与 `POST /api/personal/notes/material-export` 共用 `_build_material_selection`（`date` 单日 + `timezone` 或 `from/to` 半开区间、`tags` + `tag_mode(any/all)`、`q`、`include_note_ids`、`exclude_note_ids` 排除优先、`order`）；选集仅导出当前修订正文（区别于整库全部历史修订），JSON 带 `export_scope="selection"` 与 `selection_sha256`，Markdown 标注选集范围与指纹，文件名为 `personal-notes-selection-*`；原 `GET /export` 明确 `export_scope="library"`、`personal-notes-library-*` 并拒绝 `scope=selection`。
- **隐私与一致性**：排除项正文绝不出现在预览或导出；越权/不存在 ID 在包含或排除参数中一律 404；软删/待清理/彻底清理不进入选集；预览、JSON 导出共享同一 `items` 与 `selection_sha256`（`backend/tests/test_p1_03_material_selection.py` 覆盖跨时区、标签、排除、软删/彻底清理、双账号、当前修订与整库区分、字数口径）。

### P1-03 B2 前端、隔离试用环境与合成验收（2026-12-29，`review-bcb6e37` 授权）

- **前端选集工具（`PersonalNoteMaterialPanel.vue`）**：挂载于个人随笔工作区上方独立 `shrink-0` 流式区域（展开区 `max-h-[58vh]` 内部滚动，不覆盖时间线），以 `:key="material-panel-<authScope>"` 随切号重建。支持筛选时区（`@input` 防抖即时刷新预览，避免未 blur 不更新）、单日/起止区间（界面结束日含当天，前端转次日上界）、标签 `any/all`、关键词、预览内排除/恢复条目与字数统计展示。预览或筛选变化后 `previewDirty=true` 立即禁用导出，导出固定使用上一次成功预览的冻结请求体 `lastPreviewBodyRaw`。
- **整库与选集导出明确区分**：原「导出整库 JSON / Markdown」按钮显式传 `scope=library`、下载文件名 `zhilan-personal-notes-library-*`；选集导出按钮走 `POST /api/personal/notes/material-export`、文件名 `zhilan-personal-selection-*`。七天自记保存在本机 `localStorage`（只存次数/毫秒数/放弃原因代码/1–5 意愿/布尔明日意愿/≤100 字备注，不存笔记 ID、标题、正文或标签），按账号 ID 分键隔离，可导出带 BOM 的脱敏 CSV。
- **七天记录模板**：见 [../guide/personal-notes-trial-7d.md](../guide/personal-notes-trial-7d.md)（空白 7 天表格与隐私规则，助手不代填任何本人真实记录）。
- **隔离试用栈**：`docker-compose.trial.yml`（project 固定 `rag-trial`，独立 PG `5436`、Redis `6381`、MinIO `9004/9005`、Milvus `19532` 与 `rag-trial-*` 卷，全部只绑回环），配合 `scripts/start-trial.sh` / `scripts/stop-trial.sh`（后端独立进程 `8012`，`SEMANTIC_CACHE_ENABLED=false`、专属 `APP_INSTANCE_ID` 经 `/health` 核验；前端 `5210` 代理 `8012`；端口黑名单硬校验拒绝 dev/prod 端口；`.env.trial` 随机密钥不入库）。默认停止保留卷，`--reset-volumes` 仅用于合成验收后销毁测试数据。
- **合成数据真实前后端验收（非 route mock）**：`frontend/e2e/personal-notes-b2-live.spec.ts` + `playwright.trial.config.ts`（默认 `PN_TRIAL_LIVE!=1` 时跳过，不影响 CI mock E2E；关闭 screenshot/video/trace 自动归档）。在 `rag-trial` 上 5 个用例通过（16.5s，随后原样不清理限流键复跑 5/5 通过 19.3s，证据 `.local/project-assistant/p1-03-b2/live-e2e-5of5-pass.log`）：
  1. `Asia/Shanghai` 与 `UTC` 对同一 UTC 瞬间跨零点归属差异、标签筛选、字数统计；
  2. 真实 UI 时间线软删除后预览与导出均不含；排除/恢复条目；条件刚改时导出立即禁用；选集 JSON 逐项顺序、`selection_sha256`、条数与预览 DOM 完全一致，Markdown 同指纹且不含排除/软删正文；整库 JSON `export_scope=library` 且包含曾被排除的选集外条目；
  3. 同标签页 A 真实退出→B 表单登录，B 预览/选集导出不含 A 正文，B 指定 A `note_id` 预览/详情返回 404；
  4. 手机 390×844 + touch 模拟下开关/导出按钮 ≥44px、打开后焦点入面板、模拟 `visualViewport` resize 保持焦点、无横向溢出、Esc 关闭归还焦点（**非物理手机原生软键盘实测**，真机 IME 留作本人试用观察项）；
  5. 真实保存随笔（201）自动累计本机保存耗时，七天页签填写放弃原因/意愿并保存、导出 CSV 不含标题或正文。
- **验收中抓到并已修复的真实缺陷**：① `material-tz` 原只绑 `@change` 导致改时区未 blur 不刷新预览（已补 `@input`）；② 面板初版放在 `overflow-hidden` 根列的 `flex-1` 工作区之后，展开后覆盖并拦截时间线点击（已移入上方 `shrink-0` 流式区并限制内部滚动高度）；③ 长开面板在 403 时保持 `previewDirty=true` 并禁用导出（fail-safe 保留）。合成验收后已执行卷销毁（`rag-trial` 容器与 `rag-trial-*` 卷全部移除，`rag-dev`/`rag-prod` 未动），本人后续真实试用将从全新空库开始。

### P1-03 B0 选集隐私与一致性整改（`review-40f2312` P0×2 + P1，2026-12-29）

- **B0-1 导出账号/卸载隔离**：选集导出（JSON 与 Markdown）与整库导出在发起时捕获 `captureAuthScope()` 与本地导出序号 `exportSeq`，响应返回后必须先通过 `!unmounted && token===exportSeq && isAuthScopeCurrent(authSnap)` 才允许执行 `URL.createObjectURL`、anchor 点击、成功状态文案、`exported` 事件与焦点移动；组件卸载或关闭面板会中止所有在途导出 `AbortController`。退出、A→B、A→退出→A（`authGeneration` 递增）与直接卸载四类场景均零下载、零成功事件。
- **B0-2 后端强制预览指纹绑定**：选集导出（JSON 与 Markdown 同一守卫）必须携带 `expected_selection_sha256`。后端先跑权限/归属校验，再按当前修订重建选集并与指纹比对：缺失或格式非法 400 `expected_selection_sha256_required`；不一致返回 409 `selection_changed` 且不输出任何条目正文。前端 `downloadMaterialSelectionExport` 自动解析 `responseType=blob` 下的 JSON 错误 Blob；遇 409 不自动重提导出，只刷新只读预览供用户确认后手动再次导出。非法日历日期 `date=2026-02-30` 与 `from` 统一返回 400。
- **B0-3 防抖与预览竞态**：条件变化当下立即 `previewSeq += 1`、中止在途预览、置 `previewDirty=true`、`previewConfirmed=false`（不再等 200ms 防抖到点才递增序号）；预览响应提交必须同时满足序号未变、筛选请求体签名未变、`open===true` 与身份代次未变。预览在途、失败（含 503）、过期或未确认状态一律 `previewConfirmed=false` / `previewDirty=true` 禁用导出，旧成功响应绝不覆盖新失败状态。

### P1-03 B1 七天自记与试用启停可靠性（`review-40f2312` B1，2026-12-29）

- **跨午夜与迟到保存归属**：`todayKey` 改为响应式 ref，在窗口 focus、`visibilitychange`（恢复可见）、30s 定时器、面板打开、`TRIAL_JOURNAL_EVENT` 与手动保存/导出时刷新 `localDateKey()`；日期变化（非保存瞬间）重置表单为新的一天已存值，手动保存本身只刷新日期归属不清空正在输入的备注。`performSave` 在发起时捕获 `authSnap.scope`、`localDateKey()` 与 `openToSaveMs`，`finally` 中记录到**发起账号的 key 与发起日期**，不再使用响应结束时的 `authScope.value`。
- **存储持久化诚实反馈**：`trialJournal.ts` 的 `persistJournal` 返回布尔值（`setItem` 后读回校验一致才算成功），`saveManualTrialDay` / `recordSaveTiming` 返回 `{ journal, persisted }` 且不抛异常。写入被拒时维护按 storage 实例隔离的内存镜像（`loadTrialJournalMerged`），面板显示「本机存储写入失败…未持久化」而不报成功，保留输入，导出读取内存镜像备份；`recordSaveTimingSafe` 无论成功失败都派发带 `{scope, persisted}` 的事件供面板刷新且绝不抛入随笔保存流程。
- **两类耗时与默认去备注导出**：区分「保存请求耗时」（`durationsMs` / CSV `avg_save_request_ms,max_save_request_ms`）与「打开至保存耗时」（`openToSaveDurationsMs` / `avg_open_to_save_ms,max_open_to_save_ms`，从新建草稿重置或载入编辑会话到点击保存计时）。手动备注无自动脱敏能力，CSV 与 JSON 默认导出均剔除 `note`，只有勾选 `trial-include-note`（`includeNote: true`）才包含并明确提示需本人核对。
- **启停脚本安全**：`start-trial.sh` 用 Python 解析 `/health` JSON，强制 `status=="healthy"`、`app_instance_id` 精确等于 `.env.trial` 值、`semantic_cache_enabled is False` 三者同时满足。`stop-trial.sh` 在命令行读不到、`.env.trial` 归属标识缺失或证据不符时跳过终止（B2c：命令行须同时含对应角色标识与试用端口 `--port 8012/5210`、本项目路径，后端另须含启动标识 `x-trial-instance-id: <实例号>`，前端须含 `--strictPort`；归属不清一律不停止），支持被 `source` 以便单元测试单独验证。文档统一推荐 `bash scripts/start-trial.sh` / `bash scripts/stop-trial.sh`（不依赖可执行位）。

