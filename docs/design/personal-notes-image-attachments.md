# P1-04 图片附件技术方案与隐私边界设计

> 状态：技术方案与隐私边界设计稿（随 V2.0 第一批计划提交，待实现）。目标是为个人随笔增加图片上传、说明、排序、授权预览与彻底删除，**默认绝不把图片发送给模型**。
>
> 依赖：[P1-00 个人随笔契约](personal-notes.md) · [V2.0 执行计划](v2.0-personal-writing-execution-plan.md) · [路线图](personal-agent-roadmap.md)

## 1. 范围

### 1.1 首版支持

- 随笔内上传图片附件（每条随笔最多 20 张，单张 ≤ 10 MiB，解压后像素总量上限 4,000 万像素，防解压炸弹）；
- 图片说明（caption，≤ 200 字符）、手动排序（上移/下移或拖动）、删除；
- 仅本人登录后授权预览原图/缩略图；
- 上传时去除 EXIF/GPS/设备信息等敏感元数据，生成缩略图；
- 删除后旧内容地址立即不可访问，对象存储与缩略图异步彻底清理，失败可见可重试；
- 账号注销/整账号导出纳入附件元数据与清理流程；
- 上传失败不影响正文保存。

### 1.2 明确不支持/不做

- 不把图片、图片说明、缩略图发送给任何模型/外部 Provider，不做自动 OCR、视觉理解、嵌入/向量化、自动打标签或图像搜索；未来若开放必须另立授权、逐次明确确认并展示发送范围；
- 不接收 SVG、HTML、可执行文件、PDF、动图（首版仅 JPEG/PNG/WebP）；不保留原始 EXIF/ICC 之外的隐藏元数据；
- 不做公开分享链接、不生成公共桶 URL、不把附件放入知识库/文档导入/Wiki/语义缓存/通用 Trace；
- 不承诺删除已经由用户手动下载/导出的外部副本；只保证服务端与对象存储内的彻底清理；
- 不做图片编辑（裁剪/滤镜/压缩质量选择）、视频、音频附件；不改变 P1 随笔正文保存与导出主链路。

## 2. 隐私与权限边界

1. **身份**：所有附件接口复用 `require_personal_account`，只接受有效个人账号 JWT；拒绝匿名默认身份、全局共享 API Key、用户独立 API Key、管理员越权访问；越权/不存在/已删除统一 404，不泄露附件是否存在。
2. **存储隔离**：使用独立私有桶或既有 MinIO 的专用前缀 `personal/{user_id}/{note_id}/{attachment_id}/`，桶不公开、不配置匿名读；对象键随机生成，不使用用户原文件名；原图与缩略图分开键（`original` / `thumb`）。
3. **读取授权**：只通过后端鉴权流式接口返回（`GET /api/personal/attachments/{id}/content`），校验 `user_id + space_key + status=active`；响应头 `Cache-Control: private, no-store`、`X-Content-Type-Options: nosniff`；不使用公开静态路径或长期预签名 URL。前端用带 Authorization 的 fetch 转 Blob URL，切号/离页时 `revokeObjectURL` 释放。
4. **元数据脱敏**：上传时用 Pillow 解码并重新编码（JPEG/PNG/WebP），丢弃 EXIF/GPS/设备序列号/评论/PNG 文本块等；只保留像素方向校正后的图像内容、合理 sRGB/ICC（如无风险则统一转换）；记录 `sha256`、宽高、MIME、字节数用于审计。原始上传临时文件在请求结束/失败时删除，不落长期对象。
5. **日志与观测**：不记录图片字节、原文件名、caption 或 Blob URL；审计只记 `attachment_id`、`note_id`、动作、大小、错误类别、耗时。通用 `RequestTrace`、异常日志、通知、缓存不出现附件内容或 caption。
6. **模型红线**：附件模块不调用模型/Embedding/Milvus，也不向任何生成/记忆链路提供图片或 caption 字段；P3a 生成请求的组装层显式白名单只取已选文字段落和提纲，不接受附件字段；测试用 spy 断言模型请求中无图片二进制、无 caption、无附件路径。
7. **删除与清理**：删除即先置 `pending_cleanup`，内容接口立刻 404；后台清理对象存储 original/thumb 与 DB 元数据（caption/文件名等）；失败保持 `pending_cleanup` 并记录错误类别，可重试；清理成功后 `deleted`，不残留正文/说明。账号注销清理该用户整个 `personal/{user_id}/` 前缀；清理失败记录 `REPORTABLE`。
8. **备份/外部副本边界**：对象存储清理成功即服务端不可读；备份中的历史副本遵循既有备份保留期，不向用户承诺远程擦除已导出文件。此边界需在设置页/删除确认中直白说明。

## 3. 数据模型

### 3.1 `personal_note_attachments`

| 字段 | 类型 | 约束 |
|---|---|---|
| `id` | UUID | 主键 |
| `user_id` | String(36) | 非空，索引；所有查询带 `user_id + space_key='personal'` |
| `space_key` | String(16) | 固定 `personal`，CheckConstraint |
| `note_id` | String(36) | FK `personal_notes.id`（与现有主键完全同为 `String(36)`），非空；校验笔记属于同一用户且 active |
| `status` | String(20) | `uploading`（占位，激活前复核） / `active` / `pending_cleanup` / `deleted` |
| `storage_prefix` | String(255) | `personal/{user_id}/{note_id}/{attachment_id}/`，不含用户文件名 |
| `original_key` / `thumb_key` | String(255) | 对象存储键；清理后清空 |
| `mime_type` | String(40) | 仅 `image/jpeg` / `image/png` / `image/webp` |
| `byte_size` | Integer | 重新编码后的实际字节数，≤ 10 MiB |
| `width` / `height` | Integer | 解码后像素尺寸；总像素 ≤ 40,000,000 |
| `sha256` | String(64) | 脱敏后原图摘要，用于同笔记重复上传提示/审计 |
| `caption` | String(200) | 可空，去除首尾空白；不参与模型输入 |
| `sort_order` | Integer | 同笔记活跃附件内从 0 递增，排序接口原子重排 |
| `metadata_version` | Integer | 说明/排序更新乐观锁 |
| `client_request_id` | String(64) | `(user_id, client_request_id)` 唯一幂等 |
| `created_at` / `updated_at` | TIMESTAMPTZ | 服务端生成 |
| `deleted_at` / `purged_at` | TIMESTAMPTZ | 生命周期 |
| `cleanup_attempts` / `cleanup_last_error` / `cleanup_last_attempt_at` | Integer / String(120) / TIMESTAMPTZ | 复用 P1 清理重试风格，不存 caption/正文 |

**与不可变修订的关系**：附件元数据（caption/排序）是独立可变资源，不原地改写 `personal_note_revisions`；若未来文章引用图片，通过来源账本记录 `attachment_id + metadata_version`，当前 P3a 首版不引用图片。笔记编辑不删除附件；笔记彻底删除时级联进入附件清理任务。

### 3.2 处理流程

```text
客户端选择文件
  → POST /api/personal/notes/{note_id}/attachments (multipart, client_request_id)
  → 认证 + 归属校验，Magic Bytes/MIME/大小/像素预检（非法图片不创建占位）
  → 事务登记 uploading 占位与随机对象键（original / thumb.webp）
  → Pillow 解码（限制最大像素）→ 自动纠正方向 → 去除 EXIF/GPS/文本块 → 重新编码
  → 生成 320px 长边 WebP 缩略图（同样去元数据）
  → 写入私有对象存储 original/thumb
  → 激活前重新读取数据库复核笔记归属/active 且占位仍为 uploading（上传期间随笔被删除或账号注销则清理已写对象并拒绝）
  → 复核活跃+上传中数量 ≤20，事务写 attachments 元数据 active
  → 返回元数据（不含对象存储直链）
  → 写入失败或激活复核失败：进入 pending_cleanup 并清理对象前缀，绝不留 active 半条记录

GET content?variant=original|thumb
  → 认证 + 归属 + status=active 校验
  → 流式返回对象内容，Cache-Control: private, no-store
```

## 4. API 契约（拟新增）

统一前缀 `/api/personal`；认证与错误体同 P1-01/P1-03；所有写操作带 `client_request_id`，跨账号/不存在统一 404。

| 方法与路径 | 请求 | 成功响应 | 失败与边界 |
|---|---|---|---|
| `POST /api/personal/notes/{note_id}/attachments` | `multipart/form-data`：`file`（单文件）+ `caption?` + `client_request_id` | `201 { attachment }`（`id, note_id, mime_type, width, height, byte_size, caption, sort_order, metadata_version, created_at`）；幂等重放返回同一附件（`Idempotent-Replay: true`） | 401/403；404 笔记不存在/他人/待清理/已删；400 缺文件/非法类型/空文件/非法 caption；413 超 10 MiB；415 不支持的格式（SVG/HTML/GIF/PDF 等）；422 像素超限/解码失败/图片损坏；409 `idempotency_conflict`；存储失败 503 `storage_unavailable` 且不写半条 active 记录 |
| `GET /api/personal/notes/{note_id}/attachments` | — | `200 { items: [AttachmentSummary] }` 按 `sort_order ASC`；只返回 `active` | 404 笔记不存在/他人/已删；`pending_cleanup` 不返回说明/尺寸等敏感元数据，仅最小状态（如列表必须显示）；不返回存储键 |
| `PATCH /api/personal/attachments/{attachment_id}` | `{ client_request_id, expected_metadata_version, caption?, sort_order? }` | `200 { attachment }`；`metadata_version+1` | 409 `version_conflict` 返回当前版本；400 caption 超长/无变更；404 他人/已删/待清理；不能修改文件本体/MIME/键 |
| `POST /api/personal/notes/{note_id}/attachments/reorder` | `{ client_request_id, attachment_ids: [...] }` | `200 { items }`；要求恰好覆盖该笔记全部 active 附件、无重复/缺失/他人 ID，原子重排 | 400 列表不完整/重复；404 任意 ID 不属于该笔记或跨账号；409 并发重排可重试 |
| `GET /api/personal/attachments/{attachment_id}/content?variant=original|thumb` | — | `200` 图片字节流；`Content-Type` 为校验后的 MIME；`Content-Disposition: inline`；`Cache-Control: private, no-store` | 401/403；404 他人/不存在/已删除/`pending_cleanup`（删除后立即不可读）；对象缺失返回 404/410 不返回占位正文 |
| `DELETE /api/personal/attachments/{attachment_id}` | `{ client_request_id }` | `202 { attachment_id, status: "pending_cleanup", deleted_at }`；同幂等键重放返回同结果 | 404 他人/不存在/已删除；清理任务后台删除对象与元数据，成功后 `deleted`；失败保持 `pending_cleanup` 可重试；附件删除不删除正文 |
| `POST /api/personal/attachments/{attachment_id}/cleanup/retry` | `{ client_request_id }` | `202 { status }` | 仅本人；非失败/非待清理状态 409；受退避限制 |

### 4.1 上传校验细节

- 先检查 `Content-Length`/流式字节上限；再通过魔数确认 JPEG/PNG/WebP，不能只信扩展名/Content-Type；
- 用 Pillow 解码并设置 `Image.MAX_IMAGE_PIXELS` 防护；拒绝多帧/异常格式（首版 WebP/JPEG/PNG 静帧）；
- 重新编码时根据原格式输出 JPEG（quality 90）/PNG/WebP；PNG 去除文本块，JPEG/WebP 不写 EXIF/XMP/GPS；
- 拒绝压缩后仍超限、空图、损坏图；错误响应不包含服务端路径、堆栈或原始文件名；
- 每笔记 20 张上限在数据库事务内校验，与排序更新使用行锁/唯一约束防并发超限；
- 存储写入采用“先登记占位、再写对象、激活前复核、最后提交 active；任一步失败清理对象前缀并进入待清理”的顺序，避免出现 active 记录指向不存在对象；过期未激活的 uploading 占位（默认 15 分钟）由回收任务标记待清理并删除对象；清理任务幂等删除不存在的键视为成功。

## 5. 前端交互与视觉要求

- 随笔详情/编辑页增加“图片”区：空态有清晰上传按钮；上传中显示单张进度与取消；失败保留正文并给出具体原因（格式/大小/网络），不把整篇随笔标记为保存成功或失败。
- 每张图片显示授权加载的缩略图、caption 输入、上移/下移按钮（≥44px 触控）、预览、删除；桌面支持拖动排序，手机用上下移动按钮。
- 预览弹层展示原图（通过鉴权 fetch Blob URL），不显示公开 URL；关闭/切号/离页释放 Blob URL；加载失败提供重试/关闭，不展示浏览器默认坏图占位。
- 删除需二次确认，说明“删除后旧链接立即失效，服务端清理缩略图与元数据；外部导出副本无法远程擦除”；清理中显示“待清理”状态与重试入口，不显示成功假象。
- 与 P1-03 素材面板/正文保存不冲突：图片上传/排序/删除不改变正文保存状态；`authScope` 切换清空图片列表、Blob URL、在途上传结果（按 `authGeneration` 丢弃迟到响应）。
- 颜色/字体/间距沿用 `docs/design/zhilan-ui-ux.md` 与 `personal-notes-p1-02-ui.md`：纸感阅读区、主操作品牌蓝、来源/图像提示湖青、失败警示/错误色；浅深主题与减少动效覆盖。

## 6. 删除、导出与账号注销

- **笔记软删除**：笔记进入 `pending_cleanup` 后附件内容接口立即 404，附件进入同一清理流程；清理成功删除对象与 caption 元数据；
- **彻底删除附件**：`DELETE` 返回 `pending_cleanup` 后内容即刻不可读；后台清理 original/thumb/DB 字段；失败可见可重试；
- **笔记修订历史**：不因附件说明/排序更新而生成新修订；附件自身 `metadata_version` 记录变更；
- **账号导出**：`GET /api/auth/account/export` 返回附件元数据（`id/note_id/mime_type/width/height/caption/sort_order/created_at`），默认不内嵌二进制，避免导出文件意外扩散原图；如后续需要打包下载，另设显式“导出图片压缩包”并遵循相同鉴权；
- **账号注销**：清理 `personal/{user_id}/` 对象前缀、缩略图、数据库附件记录；失败写清理失败报告并重试，不静默忽略。

## 7. 验收方案（IMG01–IMG08）

| 编号 | 场景 | 通过条件 |
|---|---|---|
| IMG01 | 上传含 GPS/EXIF/设备信息的合成 JPEG | 返回元数据无 GPS/原文件名；落盘对象重新解码无 EXIF/GPS；鉴权可读原图/缩略图 |
| IMG02 | 上传 SVG/HTML/伪改后缀的文本/超 10MiB/超像素/损坏图片/GIF | 全部被拒绝且正确错误码；不写对象/不留 active 记录；正文随笔仍保存成功 |
| IMG03 | 上传 3 张后修改说明、上移/下移/拖动排序 | 顺序持久化，刷新后一致；`metadata_version` 冲突返回 409；不影响随笔正文修订 |
| IMG04 | 未登录/其他账号/匿名/共享 API Key 访问 content、缩略图、删除或修改 | 统一 401/403/404；无图片字节、caption 或存储键泄露；无公开 URL/桶匿名访问 |
| IMG05 | 删除附件 | 删除响应后 content 立即 404；后台清理删除 original/thumb/元数据；模拟存储失败保持 `pending_cleanup` 并重试成功；不删正文 |
| IMG06 | 账号 A 上传中切换到 B 或退出，迟到响应返回 | B 界面无 A 的缩略图/Blob URL/附件元数据；迟到结果按账号代次丢弃；切号释放 Blob URL |
| IMG07 | 调用 P3a/P2a 生成或提取，附带含附件/caption 的笔记 | 模型请求 payload spy 确认无图片字节、无 caption、无附件路径；附件默认不参与任何模型/向量流程 |
| IMG08 | 账号注销/整账号导出 | 注销清理该用户对象前缀、缩略图、DB 元数据并处理失败重试；导出只含附件元数据，不含未授权二进制 |

## 8. 实施切片

1. **C1 后端**：迁移与模型、存储服务封装（复用 `MinioService` 私有访问）、上传/校验/脱敏/缩略图、列表/说明/排序/鉴权读取/删除接口、清理任务与账号注销联动；pytest 覆盖 IMG01–IMG05、IMG07–IMG08。
2. **C2 前端**：图片区上传/进度/排序/说明/授权预览/彻底删除/清理重试；Vitest 覆盖状态与账号切换，Playwright 覆盖 390px 与删除后旧 Blob 失效；不接入模型/向量链路。
3. **合并门禁**：独立分支、工作树、PR、9 项 CI 全绿；迁移在隔离 PostgreSQL 升级/降级通过；不触碰 P1-03 私人数据与运行实例。