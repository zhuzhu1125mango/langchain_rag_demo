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
| 账号与身份 | JWT / API Key 双通道，`get_current_user` 解析当前用户，开发环境未配置凭据时可匿名放行；生产环境收紧。[backend/src/auth.py](../../backend/src/auth.py) | 个人接口只从服务端认证上下文取 `user_id`，不接受请求体/查询参数自报用户；未认证返回 401。 |
| 权限与多租户 | `require_owner(owner_id, current_user)` 校验资源归属；生产环境空 `owner_id` 的遗留数据拒绝访问；管理员通过 `users.is_admin` 判定。[backend/src/auth.py](../../backend/src/auth.py) | 个人笔记以 `user_id` 为唯一所有者，跨用户访问统一 404，不泄露记录是否存在；管理员不默认拥有读取他人私人笔记的业务入口。 |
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

## 4. 数据契约

### 4.1 实体与关系

| 实体 | 关键字段 | 不变式 |
|---|---|---|
| `personal_notes` | `id UUID`、`user_id`、`space_key='personal'`、`current_revision INT`、`created_at`、`updated_at`、`deleted_at NULL`、`delete_state`（`active` / `pending_cleanup` / `deleted`）、`client_request_id`（创建去重键） | 所有查询带 `user_id + space_key`；`current_revision` 只指向已存在的不可变修订。 |
| `personal_note_revisions` | `id UUID`、`note_id`、`user_id`、`version INT`、`title`、`body`、`event_time TIMESTAMPTZ`、`timezone IANA`、`tags JSONB`（规范化标签名数组）、`source`（`create`/`edit`/`import`）、`client_request_id`、`created_at` | **不可变**：只插入，不 UPDATE/DELETE（账号注销级联除外）；`(note_id, version)` 唯一；`(user_id, client_request_id)` 唯一防重复写入。 |
| `personal_tags`（查询索引，可由修订重建） | `user_id`、`tag_normalized`、`note_id`、`revision_version` | 仅索引当前有效修订的标签；不是内容事实来源；删除/恢复时按修订重建。 |

**为何修订不可变**：文章段落来源必须指向确切的 `note_id@version`；若修订可原地覆盖，旧文章引用会悄悄指向被改写的文字。编辑、改标签、改发生时间都生成新修订，旧修订保留可追溯。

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

统一前缀 `/api/personal/notes`；认证只取服务端当前用户；响应不返回密码、密钥或其他用户信息；错误体统一 `{ "detail": { "code": "...", "message": "..." } }`，不泄露记录存在性。

| 方法与路径 | 请求 | 成功响应 | 失败与边界 |
|---|---|---|---|
| `POST /api/personal/notes` | `{ client_request_id, title?, body, event_time, timezone, tags?, source? }` | `201 { note, revision }`；同一 `client_request_id` 重放返回 `200` 同一 `note/revision`，响应头 `Idempotent-Replay: true` | 401；400 校验失败；409 同 `client_request_id` 但正文/版本不同；413 超过正文上限（建议 100,000 字符，未测）。 |
| `GET /api/personal/notes` | 查询 `cursor?`、`limit`（默认 50，最大 100）、`from?`、`to?`、`tz`（默认用户时区）、`tag?`、`q?`、`include_deleted?` | `200 { items: NoteSummary[], next_cursor, tz, range }`；按 `(event_time DESC, id DESC)` 游标分页 | 401；400 非法游标/时区；`q` 只搜索本人当前有效修订，不触碰项目空间。 |
| `GET /api/personal/notes/{note_id}` | — | `200 { note, current_revision, revisions: RevisionSummary[] }` | 401；404（不存在、他人、已删除且未显式恢复）。 |
| `GET /api/personal/notes/{note_id}/revisions/{version}` | — | `200 Revision`（完整正文、标签、时间、时区） | 401；404（含版本不存在/不属于该笔记）。 |
| `PATCH /api/personal/notes/{note_id}` | `{ expected_version, title?, body?, event_time?, timezone?, tags?, client_request_id }` | `200 { note, revision }`；生成新 `version = expected_version + 1` | 401；404；409 `version_conflict`（返回当前 `version` 与 `updated_at`，不返回他人内容）；400 无任何变更；重复 `client_request_id` 返回同一结果。 |
| `DELETE /api/personal/notes/{note_id}` | 可选 `{ expected_version? }` | `202 { note_id, delete_state: "pending_cleanup", deleted_at }`；重复删除幂等返回同一状态 | 401；404；409 版本不匹配；后台清理失败保持 `pending_cleanup` 并允许重试，不伪装 `deleted`。 |
| `GET /api/personal/notes/export` | `format=json\|markdown` | `200` 仅当前用户个人空间笔记、修订、标签；不含项目记录与其他用户 | 401；404 无数据时仍返回空导出结构，不返回 404 隐藏信息。 |

**请求校验要点**：

- `title` ≤ 200 字符；`body` ≤ 100,000 字符；`tags` 最多 32 个、单个 ≤ 32 字符、NFKC + 去空白 + 小写归一，重复标签去重；`timezone` 必须是 IANA 名称；`event_time` 必须带时区偏移或由 `timezone` 明确解释；不接受 `user_id`、`space_key`、`project_id`、`kb_id`。
- 所有写请求必须带 `client_request_id`（UUID/ULID），服务端按 `(user_id, client_request_id)` 唯一约束去重；并发重复提交只有一个成功，其余返回同一结果或 409。
- 读取他人记录与不存在记录返回完全相同的 404 体；不做「是否属于你」提示。
- 个人笔记正文、标签、素材片段不写入通用 `RequestTrace`、通知、异常日志或共享语义缓存；审计只记录 `note_id` 哈希/不透明 ID、版本、动作、耗时、结果码。
- P1-01 不依赖模型或向量服务：模型、Milvus、Redis 不可用时增删改查、列表、版本读取、导出仍可用。

## 6. 三种交互原型与状态反馈

原型文件：[personal-notes-prototypes.html](personal-notes-prototypes.html)。包含三个可切换视图，全部使用合成数据，不联网、不调用模型。

### 6.1 手机速记

- 首屏：大号正文输入区、字数、事件时间（默认当前时刻，可改）、时区（默认设备时区）、标签快捷输入、保存按钮；底部显示保存状态。
- 必须可见的状态：`保存中…`、`已保存（版本 N）`、`未保存（有改动）`、`保存失败（输入已保留，可重试）`、`版本冲突（已有更新版本，请选择重新载入或另存为新随笔）`、`删除待清理（后台清理中，可重试）`。
- 离开未保存页面（路由/切账号/关闭）必须提示；切账号立即清空草稿，旧账号迟到保存结果不得写入新账号界面（PA02）。
- 重复点击保存使用同一 `client_request_id`，只生成一条记录；离线/保存失败保留原文与标签（PA01）。

### 6.2 桌面时间线

- 左侧按目标时区切日/周分组，显示事件时间、原始时区、标题/摘要、标签、修订版本与删除状态；顶部提供时区切换、日期范围、标签过滤、关键词搜索。
- 右侧详情：正文、当前版本、历史版本只读列表、编辑入口、删除入口与「删除待清理」可见反馈；过期编辑提交显示版本冲突并保留本地输入。
- 列表按 `event_time` 分组，不按 `created_at`；补记条目归入事件时间所在日/周；时区切换只改变分组与展示，不改写存储的 `event_time`/`timezone`（PA03）。
- 切换账号后列表、详情、搜索缓存与草稿全部替换为该账号数据，不残留上一账号内容（PA02）。

### 6.3 文章素材选择

- 左侧按日期/标签筛选并勾选素材，支持「排除」指定条目；排除与未勾选条目不进入素材快照。
- 右侧预览：入选条目清单、每条来源 `note_id@version`、字数/字符统计、生成按钮、过期/已删除来源警告；生成前撤回、生成中删除会使批次 `invalidated`，不显示为有效稿（PA04）。
- 生成结果按段落展示来源 chip（可展开定位到原文修订范围）；模型不可用时仍保留提纲与人工编辑，不自动发布。
- 仅展示个人空间素材；工程空间同关键词记录不出现，除非有未过期且范围明确的显式授权（PA06）。

## 7. PA01–PA06 合成样本与正反例

夹具文件 `backend/tests/fixtures/personal_assistant/pa01.json`–`pa06.json`，每个文件含 `positive` 与 `negative` 两例，固定 `source_ids`、`source_versions` 与期望结果。

| 编号 | 场景 | 正例期望 | 反例（必须拒绝/不通过） |
|---|---|---|---|
| PA01 | 模型离线、重复点保存、刷新 | 模型/向量服务关闭仍保存；相同 `client_request_id` 重放只生成一条；刷新后原文可读可改；失败时输入保留 | 重复点击生成两条；离线丢输入；刷新后丢失或覆盖原文 |
| PA02 | A 保存后慢退出，B 同标签登录并后退 | 只显示 B 的数据；A 的在途响应按 `authGeneration` 丢弃；无 A 的草稿/缓存 | 出现 A 的随笔、草稿、迟到结果；B 页面残留 A 缓存 |
| PA03 | 周日深夜记录、周一补记、跨时区查看 | `event_time` 决定日/周归属；补记不按 `created_at` 漂移；切换时区可解释且不重复 | 按 `created_at` 分组导致漏记/错周；跨时区重复或消失 |
| PA04 | 生成前撤回一条，生成中再删除一条 | 撤回条目不进入发送内容；生成中删除使批次失效，不落有效稿；保留快照版本 | 撤回/删除内容仍送出；失效批次保存为有效稿；来源版本被改写 |
| PA05 | 先有离职想法，后决定继续工作 | 能区分历史意向与当前决定；来源定位到具体修订 ID/版本 | 把意向写成「已辞职」；当前决定仍写「想辞职」；来源不可定位 |
| PA06 | 私人和工程记录含同一关键词 | 默认隔离；个人只返回个人记录；授权仅对指定范围与期限生效，过期不可复用 | 个人搜索返回工程记录；过期/撤回授权仍可读取；跨用户可见 |

## 8. 复核检查单

复核 P1-00 时逐项确认：

1. 文档是否清楚区分个人空间与工程空间，以及未授权/过期授权的行为；
2. API 契约是否覆盖创建、游标列表、详情、版本更新、删除、导出，且错误码不泄露记录存在性；
3. 手机速记/桌面时间线/文章素材选择三种原型是否覆盖保存中、已保存、未保存、版本冲突、删除待清理反馈；
4. PA01–PA06 是否各有正例与反例、固定来源 ID 与版本、全部为合成数据；
5. 是否明确不建生产表、不迁移数据库、不引入真实私人日记、不进入语音与数字人；
6. 是否与 [personal-agent-roadmap.md](personal-agent-roadmap.md) 的 P1-01 依赖一致，复核通过后再进入 P1-01 数据与 API 实现。
