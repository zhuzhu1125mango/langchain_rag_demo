# P3a 智能创作专项设计：素材到双版本文章

> 状态：设计稿（随 V2.0 第一批计划提交，待实现验收）。本设计覆盖素材选择、事实提纲、用户确认、文章生成、双版本对照、来源定位、编辑、版本保存与导出完整流程。
>
> 依赖：[P2a 执行计划与来源账本](v2.0-personal-writing-execution-plan.md) · [视觉设计方案](personal-creation-visual-design.md) · [高保真原型](personal-creation-prototypes.html) · [路线图](personal-agent-roadmap.md)
>
> 所有示例、人物、事件、日期均为合成数据；不引入全量向量化、复杂知识图谱、外部模型默认调用或新评测平台。

## 1. 目标与非目标

### 1.1 目标

让用户用自己选定的随笔，得到一篇**事实可核对、来源可回到原文、可以自己改、可以保留不同版本**的文章草稿：

1. 从 P1 随笔中按日期、标签、关键词或手动勾选选择素材，并明确排除不想使用的条目；
2. 将素材整理为事实提纲：每条提纲点标明来源、区分明确事实与待确认推断；
3. 用户编辑并明确确认提纲后，才允许生成；
4. 基于同一份冻结素材与同一份确认提纲，生成“保留原声”和“文学散文”两版草稿；
5. 并排对照两版，点击段落/引用 chip 可回到原文修订和字符范围；
6. 用户可逐段编辑、另存新版本，AI 草稿与用户定稿永远分开保存；
7. 导出 Markdown / JSON，保留来源附录和版本信息，不依赖模型在线。

### 1.2 非目标（首版不做）

- 不做自动发布、分享链接、外发、多人协作；
- 不做全量向量检索、复杂知识图谱、自动人格画像；
- 不把图片、图片说明、评测报告或工程数据带入文章生成；
- 不自动把模型建议变成用户事实或记忆；
- 不默认调用外部模型/Provider；不静默降级到外部模型；
- 不实现 P3b 作家风格卡、P4 调度周期任务、语音/数字人。

## 2. 用户流程与状态

```text
[随笔时间线] ──选素材/排除──► [素材快照 snapshot]
                                      │
                                      ▼
                          [事实提纲 outline v1] ──用户编辑──► [outline v2]
                                      │                              │
                                      └────── 用户点击确认 ──────────┘
                                                     │ confirmation (绑定 snapshot_sha256 + outline_sha256)
                                                     ▼
                                     [生成批次 batch] ──本地模型/受控路由──►
                                      ├─ 保留原声 draft (original_voice)
                                      └─ 文学散文 draft (literary_prose)
                                                     │
                           ┌─────────────────────────┴──────────────────────┐
                           ▼                                                ▼
                  [双版本并排对照]                                  [来源定位面板]
                           │                                                │
                           └────────────── 编辑/另存新版本 ◄────────────────┘
                                                     │
                                                     ▼
                                         [用户定稿 final vN] ──► [导出 Markdown / JSON]
```

### 2.1 写作对象状态

| 对象 | 状态 | 说明 |
|---|---|---|
| `personal_writings` | `draft` / `ready` / `archived` / `pending_cleanup` / `deleted` | `draft` 可编辑；`ready` 表示已有用户保存的 final 版本；软删除进入 `pending_cleanup`，清理成功为 `deleted`，旧接口返回统一 404 |
| `personal_writing_versions` | 不可变版本（`kind=outline` / `draft` / `final`；`variant=none` / `original_voice` / `literary_prose` / `manual`） | 每次保存/生成都插入新版本；`parent_version_id` 只指向旧版本，不原地覆盖 |
| `personal_outline_confirmations` | `confirmed`（只追加） | 绑定 `outline_version_id + outline_sha256 + snapshot_id + snapshot_sha256 + confirmed_by`；任何一项变更都需要重新确认 |
| `personal_writing_generation_batches` | `pending` / `running` / `succeeded` / `failed` / `invalidated` | 记录使用快照、提纲版本、变体、模型路由标识、错误码；不保存完整提示词/原始响应正文到日志 |
| 段落来源 | `available` / `source_deleted` / `source_withdrawn` / `source_version_mismatch` / `unlinked` | 由读取时解析计算，不把不可用来源伪装成正常引用 |

### 2.2 关键交互规则

- **素材默认不勾选**；用户明确选择或通过筛选范围生成快照；排除优先于包含；空快照允许查看但不能生成。
- **提纲未确认 → 生成按钮禁用**，快捷键/API 同样拒绝（`outline_not_confirmed`）。
- **提纲确认后修改** → 新提纲版本产生，旧确认失效；UI 明确显示“需重新确认”，不静默使用旧确认。
- **生成前/生成中来源失效** → 批次 `invalidated` 或返回 `source_invalidated`，不产生有效草稿；保留已生成片段仅作不可用诊断？首版不落成有效版本，保留错误反馈与提纲。
- **两版必须同一提纲**：同一 `outline_version_id`、同一 `snapshot_id`、同一模型路由与参数快照，分别使用 `original_voice` 与 `literary_prose` 变体；不并行改变事实。
- **编辑另存**：任何用户编辑都保存为新 `final` 版本（`parent_version_id` 指向当前版本），不覆盖 AI `draft`；保存冲突返回 409 并保留本地编辑草稿。
- **来源定位**：点击段落来源 chip，打开右侧/底部来源面板，展示 `note_id@note_version`、段落/字符范围、原文引文和事件时间；来源被删除/撤回/版本哈希不一致时显示明确提示与处理入口。

## 3. 数据模型

> P2a-01 的 `personal_material_snapshots`、`personal_material_snapshot_items` 与 `personal_source_links` 为共享基础；下面只列 P3a 新增实体。

### 3.1 `personal_writings`

| 字段 | 类型 | 约束 |
|---|---|---|
| `id` | UUID | 主键 |
| `user_id` | String(36) | 非空，索引；所有查询带 `user_id + space_key='personal'` |
| `space_key` | String(16) | 固定 `personal`，CheckConstraint |
| `title` | String(200) | 可空；默认取首篇素材标题或“未命名文章” |
| `status` | String(20) | `draft` / `ready` / `archived` / `pending_cleanup` / `deleted` |
| `current_version` | Integer | 默认 0，指向最新 `personal_writing_versions.version` |
| `source_snapshot_id` | UUID | 可空（手动新建无快照）；生成前必须非空且有效 |
| `created_at` / `updated_at` | TIMESTAMPTZ | 服务端生成 |
| `deleted_at` / `purged_at` | TIMESTAMPTZ | 删除生命周期 |
| `cleanup_attempts` / `cleanup_last_error` | Integer / String(120) | 复用 P1 清理队列风格，不存正文 |

### 3.2 `personal_writing_versions`

| 字段 | 类型 | 约束 |
|---|---|---|
| `id` | UUID | 主键 |
| `writing_id` | UUID | FK `personal_writings.id` ON DELETE CASCADE |
| `user_id` | String(36) | 非空 |
| `version` | Integer | `(writing_id, version)` 唯一，单调递增 |
| `parent_version_id` | UUID NULL | 指向前一版本 |
| `kind` | String(16) | `outline` / `draft` / `final` |
| `variant` | String(24) | `none` / `original_voice` / `literary_prose` / `manual`；`outline` 用 `none` |
| `content_json` | JSONB | 规范化结构：`{ "title": "...", "paragraphs": [{ "paragraph_id": "uuid", "role": "heading|paragraph|quote", "text": "..." }] }` |
| `content_sha256` | String(64) | 规范化内容摘要，生成/编辑/确认/导出均校验 |
| `source_snapshot_id` | UUID NULL | 关联素材快照 |
| `generation_batch_id` | UUID NULL | 模型生成版本指向批次；手工版本为空 |
| `created_at` | TIMESTAMPTZ | 不可变版本只插入，不 UPDATE 正文（清理任务清除敏感字段除外） |

**段落规范化**：段落 `text` 以连续非空文本为一段，首尾空白去除；`paragraph_id` 在版本内稳定，编辑时复制并保留 `derived_from_paragraph_id`（仅内部/API 可使用，不强制持久化字段）。`content_sha256` 按 `title + 段落 role/text 顺序` 的 JSON 规范化后计算。

### 3.3 `personal_outline_confirmations`

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | UUID | 主键 |
| `user_id` | String(36) | 非空 |
| `writing_id` | UUID | 非空 |
| `outline_version_id` | UUID | 不可变提纲版本 |
| `outline_version` | Integer | 版本号 |
| `outline_sha256` | String(64) | 确认时摘要 |
| `snapshot_id` | UUID | 素材快照 |
| `snapshot_sha256` | String(64) | 确认时快照摘要 |
| `confirmed_at` | TIMESTAMPTZ | 服务端时间 |

同一写作对象允许多次确认记录，但生成只读取“最新且仍与当前提纲版本、当前快照摘要匹配”的确认记录；不删除旧确认审计。

### 3.4 `personal_writing_generation_batches`

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | UUID | 主键 |
| `user_id` / `writing_id` | String/UUID | 归属 |
| `client_request_id` | String(64) | `(user_id, client_request_id)` 唯一幂等 |
| `snapshot_id` / `snapshot_sha256` | UUID / String(64) | 入参绑定 |
| `outline_version_id` / `outline_sha256` | UUID / String(64) | 入参绑定 |
| `variants` | JSONB | 如 `["original_voice","literary_prose"]` |
| `model_route_id` | String(64) NULL | 记录路由标识；不记录 API Key/提示词正文 |
| `status` | String(20) | `pending` / `running` / `succeeded` / `failed` / `invalidated` |
| `error_code` | String(64) NULL | `model_unavailable` / `model_timeout` / `invalid_model_output` / `source_invalidated` / `generation_failed` |
| `started_at` / `completed_at` | TIMESTAMPTZ | 用于耗时展示，不入通用 Trace |
| `created_at` | TIMESTAMPTZ | 服务端生成 |

### 3.5 段落来源

生成版本或用户编辑版本的段落来源写入 `personal_source_links`：

- `target_type='writing_version'`、`target_id=version_id`、`target_version=version`、`target_ordinal=paragraph_index`；
- `source_note_id/source_note_version/source_char_start/source_char_end/quote_hash` 指向快照内的来源修订范围；
- `relation='quote' | 'paraphrase' | 'evidence' | 'suggestion'`；`origin='model'` 或 `'user_edit'`；
- `suggestion` 只表示待核实的创作建议，不携带可用原文引用，不得作为事实证据展示；无来源建议必须显式标“无来源/待确认”。用户手改改变事实后保留来源线索但标记“待核实”，不能仅凭 `note_id` 存在就显示原文支持。
- 用户编辑段落：新版本继承父版本的来源链接并标 `origin='user_edit'`；新增段落无来源链接，若引用快照外内容只能在 UI 中作为“创作建议”展示，不能冒充事实；用户不能通过请求体伪造来源链接。

## 4. API 契约

统一前缀 `/api/personal`；认证必须使用有效个人账号 JWT（复用 `require_personal_account`），跨账号/不存在统一 404，不返回他人内容。所有写操作带 `client_request_id` 幂等键；错误体统一 `{ "detail": { "code": "...", "message": "..." } }`。

### 4.1 素材快照与提纲

| 方法与路径 | 请求 | 成功响应 | 失败/边界 |
|---|---|---|---|
| `POST /api/personal/materials/snapshots` | 见 P2a-01：`purpose='writing'`，筛选参数或显式 `include_note_ids`/`exclude_note_ids` | `201 { snapshot, items }`（幂等重放返回同一快照） | 空快照合法但不可生成；不存在/他人/已删 ID 404；排除优先 |
| `POST /api/personal/writings` | `{ client_request_id, title?, snapshot_id }` | `201 { writing, version: outline_v1 }`；v1 为由快照确定性整理的事实提纲 | `snapshot_id` 为空/失效 400/409；空快照 400 `empty_snapshot` |
| `GET /api/personal/writings` | `cursor? limit? status?` | `200 { items, next_cursor }` | 只返回本人；不含 `deleted`；`pending_cleanup` 仅无正文状态 |
| `GET /api/personal/writings/{writing_id}` | — | `200 { writing, current_version, versions_summary, confirmation, snapshot_validity }` | 404 隐藏他人/不存在/彻底删除 |
| `GET /api/personal/writings/{writing_id}/versions/{version}` | — | `200 { version, paragraphs, source_links, source_availability }` | 版本不存在 404；`pending_cleanup` 不返回正文 |
| `POST /api/personal/writings/{writing_id}/outline` | `{ client_request_id, parent_version_id?, title?, paragraphs: [{ role, text }] }` | `201 { version }`；生成新的 `kind=outline` 版本，旧确认自动失效 | 需 `writing.status=draft`；空提纲 400；最多 200 段；保存不清除旧版本 |
| `POST /api/personal/writings/{writing_id}/outline/suggest` | `{ client_request_id, snapshot_id }` | `201 { version, suggestions }`（本地模型可选；模型不可用 `503 model_unavailable`） | 仍只是草稿版本，未确认；不得写入确认记录；不静默外部模型 |
| `POST /api/personal/writings/{writing_id}/outline/{version}/confirm` | `{ client_request_id }` | `201 { confirmation }`；校验提纲版本属于该写作且为当前提纲、快照有效、来源全部有效 | 409 `outline_not_current` / `source_invalidated`；`client_request_id` 幂等重放返回原确认 |
| `GET /api/personal/materials/snapshots/{snapshot_id}` | — | 同 P2a-01，返回 `validity` | 失效来源原因码明确，不返回已删正文 |

### 4.2 生成、版本与导出

| 方法与路径 | 请求 | 成功响应 | 失败/边界 |
|---|---|---|---|
| `POST /api/personal/writings/{writing_id}/generate` | `{ client_request_id, snapshot_id, outline_version_id, outline_sha256, variants?: ["original_voice","literary_prose"], model_route?: "default" }` | `201 { batch, versions: [ { version_id, version, variant, paragraphs } ] }`；两版均成功才返回 `succeeded` 及两版；不同时部分失败时批次 `failed`，不落有效草稿 | 409 `outline_not_confirmed` / `outline_stale` / `source_invalidated` / `version_conflict`；503 `model_unavailable`；504 `model_timeout`；422 `invalid_model_output`；外部模型路由拒绝 `external_provider_not_allowed` |
| `GET /api/personal/writings/{writing_id}/generate/{batch_id}` | — | `200 { batch, versions_summary }`（若首版同步返回则用于耗时/重试查询） | 跨账号 404；`invalidated` 表明来源变化，不返回为有效稿 |
| `POST /api/personal/writings/{writing_id}/versions` | `{ client_request_id, expected_version, parent_version_id, title?, paragraphs: [{ paragraph_id?, role, text, derived_from_paragraph_id? }] }` | `201 { version }`；新 `kind=final`/`variant=manual` 不可变版本，继承父版本来源链接并标 `user_edit` | 409 `version_conflict` 返回当前版本号且不返回正文；请求体不允许自报来源；空正文 400；跨账号 404 |
| `GET /api/personal/writings/{writing_id}/source-map` | `version?` | `200 { version, items: [{ paragraph_index, source_links: [{ note_id, note_version, char_start, char_end, quote?, available, reason }] }] }` | 只返回本人；来源删除后 `available=false`、`quote=null` 且不返回已删内容 |
| `POST /api/personal/sources/resolve` | 见 P2a-01 | 逐条返回可用性/引文/版本 | 只返回请求范围，不返回整篇无关正文 |
| `GET /api/personal/writings/{writing_id}/export` | `format=markdown|json&version={n}` | `200` 文件流；文件名 `zhilan-writing-<title-slug>-v<N>.<ext>`；Markdown 为正文 + 来源附录；JSON 含结构化段落、版本、来源链接与摘要 | 未选版本默认当前 final；不存在 404；导出不调用模型；来源已删仍导出正文但附录标记不可用，不包含被删原文 |

### 4.3 生成请求的模型输入边界

- 发送给模型的只有：冻结快照中选中段落的文本、段落临时编号、已确认提纲文本、变体名与长度提示。
- 不发送：用户账号信息、其他笔记、图片/附件、记忆候选、内部来源哈希、API Key、Trace ID、系统提示之外的个人信息。
- 模型输出必须是结构化 JSON：`{ "paragraphs": [{ "text": "...", "source_refs": ["s1"] }] }`；服务端只接受快照内来源编号，遇到未知引用/空文本/超长文本判 `invalid_model_output`，不得把未校验引用写入 `personal_source_links`。
- 两版使用同一份提纲、同一快照、同一本地/受控模型路由；不允许模型调用工具、联网或访问个人空间。

## 5. 页面与交互说明（配合视觉原型）

### 5.1 桌面端

- 创作台沿用知澜侧栏和品牌，但以**纸感写作画布**为中心：顶部步骤条帮助定位当前阶段；左侧为素材与提纲导航；中间为纸感正文/提纲画布；右侧为来源与核对面板。
- 提纲阶段：每条提纲点有事实/待确认标签、来源 chip、可编辑文本、删除/添加操作；确认栏固定在画布底部，确认后步骤条前进并显示快照/提纲摘要。
- 对照阶段：双栏并排，左“保留原声”、右“文学散文”，相同段落行号对齐；点击段落显示来源并高亮；右侧来源面板显示原文引文、修订、时间与失效状态。
- 编辑/版本：默认进入新版本编辑，顶部显示“AI 草稿 v2”与“我的定稿 v3”；保存按钮写入新版本，不覆盖旧版本；历史版本抽屉可只读查看。
- 导出：右下或顶部导出按钮打开导出面板，选择当前版本、Markdown/JSON 与是否包含来源附录；明确提示来源失效项。

### 5.2 手机端

- 素材与提纲：顶部返回/标题/步骤进度；素材以可折叠小结显示；提纲卡片可勾选确认；底部固定主操作“确认提纲 · 生成两版”，触控目标 ≥44px。
- 双版本阅读：顶部 segmented control 切换“原声 / 散文 / 对照”；正文纸感衬线排版，行高 1.9–2.0；段落尾来源 chip 可点击唤起底部来源面板；对照模式使用上下两块带标签的版本卡，不强行挤成两栏。
- 编辑与导出：段落编辑保留来源 chip 提示；底部固定保存/导出；离开未保存页面提示；来源被删时面板明确显示“原文已删除，已解除引用”，不显示旧正文。

### 5.3 无障碍与状态

- 所有步骤、确认、保存状态有文字说明，不仅靠颜色；焦点可见，Esc 关闭弹层，焦点返回触发按钮；触控目标 ≥44px。
- 保存中、已确认、需重新确认、生成中（最长三周期涟漪后静态状态）、生成失败、来源过期、版本冲突、离线与模型不可用分别显示明确文案。
- 保留 `prefers-reduced-motion`；窄屏无横向溢出；浅色/深色主题沿用知澜 token。

## 6. 验收方案（PW01–PW12）

以下使用合成夹具与确定性时钟；不接触真实私人数据。测试层级分为后端 pytest、前端 Vitest、mock E2E；涉及真实模型仅用隔离合成素材手工/联调验收，不进入 CI 真实外呼。

| 编号 | 场景 | 通过条件 |
|---|---|---|
| PW01 | 选择三条素材、排除一条敏感合成条目 | 快照只含选中三条；排除项不进入提纲、生成、导出；空快照不可生成 |
| PW02 | 编辑提纲后确认，再编辑提纲不重新确认直接点生成 | 未确认返回 `outline_not_confirmed`；修改后旧确认失效返回 `outline_not_confirmed`/`outline_stale`；重新确认后生成成功 |
| PW03 | 本地模型不可用/超时 | 返回 `model_unavailable`/`model_timeout`；提纲与手工编辑仍可保存、导出；不产生空草稿或假成功 |
| PW04 | 生成前删除/撤回一条素材 | 生成被拒 `source_invalidated`；不落有效稿；快照 `validity` 明确显示失效项 |
| PW05 | 生成中删除一条来源 | 批次最终 `invalidated`；不把半成品返回为有效草稿；提示用户重新选择素材/确认提纲 |
| PW06 | 同一确认提纲生成两版 | 两版时间、人物、数字、决定与不确定性一致；“保留原声”不虚构天气/对话；新增场景只作明确标注的创作建议 |
| PW07 | 点击段落来源 chip | 定位到来源 `note_id@version` 与字符范围，显示原文引文；源修订被删除显示来源不可用且不泄露旧正文 |
| PW08 | 编辑一段后保存，再编辑另一段保存 | 每次产生新不可变版本，父版本保留；AI 草稿未被覆盖；旧版本可查看/导出；并发冲突 409 保留本地输入 |
| PW09 | A 发起生成/保存，退出，B 同标签登录或切换账号后迟到响应返回 | B 界面无 A 的素材、提纲、草稿、来源或导出；迟到响应按 `authGeneration` 丢弃；后端跨账号 404 |
| PW10 | 导出当前定稿 Markdown 与 JSON | 文件内容与指定版本逐段一致；来源附录与 source-map 一致；失效来源标注可用性；不调用模型 |
| PW11 | 未配置/未允许外部模型，尝试生成 | 只允许本地/受控路由；外部路由返回 `external_provider_not_allowed`，无静默外部降级；请求中无账号/API Key/其他笔记 |
| PW12 | 文章含来源删除/撤回、版本冲突、未保存离开 | 返回明确状态码与提示；本地草稿不被覆盖；离开前提示；不把错误状态显示为已保存 |

### 6.1 测试实现要求

- 后端：`backend/tests/test_p2a_source_ledger.py`、`test_p2a_memory_confirmation.py`、`test_p2a_forgetting.py`、`test_p3a_writing.py`；使用两个虚构用户、跨时区/跨日记录、软删/彻删、重复请求；迁移在隔离 PostgreSQL 往返验证。
- 前端：`frontend/src/components/personal-creation/__tests__/` 组件测试，覆盖步骤状态、提纲确认、双版本、来源 chip、编辑版本、账号切换、导出；Playwright mock E2E 覆盖桌面 + 390px。
- 不新增独立评测口径；本组 PW 编号只作为产品验收，不并入既有模型问答/盲测分母。

## 7. 隐私与回退

- 个人空间 JWT 专用；管理员、匿名、共享 API Key、用户独立 API Key 不获得个人创作接口（与 P1-00/P1-01 一致）。
- 私人提纲、草稿、来源引文、导出文件不写入通用 `RequestTrace`、共享语义缓存、通知、异常日志或调试日志；审计只记录不透明 ID、版本、动作、错误码、耗时。
- 关闭生成能力/模型不可用时，提纲、人工编辑、版本读取与导出保持可用；回退不删除用户已保存版本。
- 所有新增表/接口在独立分支 PR 中实现，开关关闭时不影响 P1-03 稳定试用基线。