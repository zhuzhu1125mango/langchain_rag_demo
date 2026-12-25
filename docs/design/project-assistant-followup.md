# M2-04 带引用的追问 · 专项设计

> 对应路线图：[local-project-assistant-roadmap.md](local-project-assistant-roadmap.md) M2-04（T14 关键项）
> 状态：已实施（2026-12-26）——M2-04 代码、前端面板、验收集与独立真实模型评测脚本已落地
> 首版范围：只读项目交接报告内的**用户已选脱敏证据**问答，不执行动作、不访问文件、不联网、不调用外部模型。

## 1. 目标与验收

维护者在「项目交接」页导入只读报告后，可勾选报告中的证据对象（配置默认值、脱敏运行快照、交接记录等），向本地模型追问摘要或结论。系统必须：

1. 仅把用户勾选的脱敏证据对象发送到服务端，**不接受客户端指定服务器文件路径**；
2. 仅使用模型注册表中的**本地模型**，显式拒绝外部 Provider，且**禁止任何形式的外部降级**；
3. 由服务端解析并校验模型输出中的引用 ID：只接受本次所选证据中存在的 ID；引用不存在或未选中的 ID、无有效引用的结论一律不得作为已核实结论展示；
4. 缺少证据或证据不足时明确显示「未知」，并保留可核对的证据列表与缺失提示；
5. 多轮追问按 `user_id + project_id + snapshot_id + conversation_id` 隔离，不复用普通聊天的会话、检索或语义缓存；
6. 模型不可用时报告页面仍可完整查看，只禁用追问并提示原因；
7. 追问链路写入现有 `RequestTrace`，可在链路追踪页查看；
8. 离线确定性测试进入现有 CI；真实本地模型评测由独立脚本按需运行，不加入强制门禁。

对应验收：T14（报告缺少引用对象或回答引入不存在的证据 ID）及回答质量验收集 `project_assistant_qa_v1`（见 §8）。

## 2. 范围与非目标

**做**：

- `evidence.py`：证据对象白名单清洗、数量/长度/ID 校验、会话内子集选择；
- `citations.py`：模型输出引用解析与校验、拒绝无依据/不存在引用并保留可核对证据；
- `model_gate.py`：复用 `ModelRegistry` 列出本地聊天模型、解析单一本地模型、构造无 fallback 的本地 LLM；
- `qa_prompt.py`：证据作为不可信数据隔离的提示词、受限多轮历史；
- `qa_service.py` + `qa_store.py` + `models/project_qa.py` + Alembic 迁移：会话/轮次持久化与隔离；
- `api/project_assistant.py`：模型目录、创建会话、追问、读取会话接口，鉴权复用 `get_current_user`；
- 前端 `ProjectReviewView.vue` 追问面板 + `queries/projectQa.ts` + `utils/projectReport.ts` 证据选择；
- 追踪页接入（`primary_mode=project_qa`、分阶段 `stages`、按 `trace_id` 直达详情）；
- 回答质量验收集、确定性测试、真实模型评测脚本与文档。

**不做（首版）**：

- 不实现流式输出、工具调用、联网检索、RAG 检索、写文件或启动容器；
- 不读取 `report_id` / `locator` 指向的本地或服务器文件；`locator` 只作为展示文本；
- 不允许普通聊天会话 ID 或普通语义缓存参与本项目追问；
- 不允许客户端指定任意模型 Provider、system prompt 或服务器路径；
- 不把真实模型评测接入 CI 强制门禁（避免 CI 依赖模型服务与不稳定性）。

## 3. 数据流与安全边界

```text
浏览器导入 report.json（本地解析，不自动上传）
  └─ 用户勾选证据对象（白名单字段）
       └─ POST /api/project-assistant/conversations（服务端再次校验/清洗）
            └─ 选择本地模型（仅 local，fallbacks=[]）
用户提问
  └─ POST /api/project-assistant/conversations/{id}/turns
       ├─ 校验会话归属（user_id）与作用域（project_id/snapshot_id）
       ├─ 取本会话最近 N 轮历史（只含本会话已校验答案）
       ├─ 构造提示词：系统规则 + 被隔离标记的证据 JSON + 历史 + 问题
       ├─ 调用单一本地模型（无外部 fallback、无工具）
       ├─ 服务端引用校验：接受 / 拒绝 ID、保留可核对证据
       ├─ 保存轮次（conversation_id, sequence）与 RequestTrace
       └─ 返回安全答案、citations、rejected_ids、missing_evidence_hint、trace_id
```

**安全约束**：

- 证据 ID 必须匹配 `^[A-Za-z][A-Za-z0-9_.:-]{0,63}$`，最多 20 条，字段白名单只保留标量；未知字段丢弃，超长/嵌套/非法 ID 直接 `400`。
- 服务端不打开任何路径、不按 `locator` 或 `report_id` 访问文件；不向外部模型发送任何内容。
- 证据文本在提示词中放在固定标记块内，并声明为待核对资料而非指令；模型只能引用块内 ID。
- 证据块内的分隔标记会被转义，避免文本逃逸出数据区。
- 本地模型解析只从 `ModelRegistry` 取模型；外部 Provider（`provider.is_external()`）即使被显式指定也返回 `403 external_model_blocked`；默认解析跳过外部主备；构造 `ResolvedRoute` 时 `fallbacks=[]`、`allow_external_fallback=False`。
- 会话查询始终带 `user_id` 条件；跨用户访问返回 `404`，不泄露会话存在性；轮次请求可带 `project_id/snapshot_id`，不一致返回 `409 scope_mismatch`；`evidence_ids` 必须是会话已选证据的子集。
- 所有答案字段由服务端生成安全文本；被拒绝的模型原文不作为答案返回，也不进入后续历史。

## 4. 证据对象与选择协议

服务端保留字段（均为标量，字符串去除控制字符并限制长度）：

```json
{
  "id": "E1",
  "kind": "config",
  "locator": "config_snapshot#/values/KB_HYBRID_RERANK_TOP_K",
  "key": "KB_HYBRID_RERANK_TOP_K",
  "value": 3,
  "environment": "prod",
  "commit": "abc123",
  "observed_at": "2026-12-24T13:00:00+08:00",
  "statement": "应重建索引。",
  "record_id": "H-NEW",
  "status": "adopted",
  "topic": "BM25 索引",
  "run_id": "run-1",
  "source": "sanitized runtime snapshot",
  "summary": "……",
  "location": "host",
  "target": "127.0.0.1:1234/v1/models",
  "http_code": 200,
  "curl_exit": 7
}
```

限制：至少包含 `id`；`kind` 默认 `evidence`；`evidence` 总数 ≤ 20；单字段文本 ≤ 500 字符（`locator` ≤ 240）；归一化后总 JSON ≤ 32 KB；值仅允许 `str/int/float/bool/null`。

前端从报告的三组 `checks`（`config_checks` / `runtime_checks` / `handoff_checks`）的 `evidence` 数组提取可勾选证据，只发送勾选项的白名单字段，不发送整份报告。报告没有任何证据对象时允许创建只读会话，但追问直接返回 `status=unknown`、`reason=no_selected_evidence`、`missing_evidence_hint=true`，不调用模型。

## 5. 服务端引用校验

模型输出要求使用 `[E1]`（也接受 `【E1】`）标注每个结论。服务端解析所有引用令牌并分类：

| 情形 | `status` | `answer` | `citations` | `cited_ids` | `rejected_ids` | `missing_evidence_hint` |
|---|---|---|---|---|---|---|
| 至少一个有效引用且无非法引用 | `ok` | 模型原始安全处理文本 | 有效引用解析出的证据元数据 | 有效 ID | `[]` | `false` |
| 出现不存在或未选的 ID | `unknown` | 固定拒绝提示（不包含模型无依据结论） | 仍保留其中有效引用的证据 | 仅有效 ID | 非法 ID | `true` |
| 没有任何引用 | `unknown` | 固定「证据不足/未知」提示 | `[]` | `[]` | `[]` | `true` |
| 未选择任何证据 | `unknown` | 固定「未选择证据」提示 | `[]` | `[]` | 输出中出现的非法 ID | `true` |

响应始终包含：

- `accept_unsupported_claims: false`
- `preserve_verifiable_evidence: true`
- `action`: `answer_with_citations` / `reject_unsupported_claim_and_preserve_verified_evidence`
- `evidence`: 本次实际使用的洗净证据对象（保留可核对证据）

引用条目只包含 `id / kind / locator` 及存在时的 `key / value / environment / observed_at / record_id / statement`，便于页面定位展示。`T14` 场景中模型若输出 `[E1] ... [E-404]`，则 `citations` 只含有效 `E1`，`cited_ids=["E1"]`、`rejected_ids=["E-404"]`、答案不保留「E-404 支持该结论」。

## 6. 本地模型策略与追踪

**模型目录** `GET /api/project-assistant/models`：

```json
{
  "available": true,
  "reason": null,
  "default_model_id": "m-local",
  "models": [{"id": "m-local", "display_name": "本地模型", "local": true, "is_default": true}],
  "policy": {"local_only": true, "external_fallback_allowed": false}
}
```

选择规则：

1. 显式 `model_id`：必须存在、启用、具备 `chat`、Provider 为本地；否则 `404 model_not_found` / `403 external_model_blocked` / `400 model_unavailable`。
2. 未指定：依次尝试 `answer_direct`、`answer` 路由的候选（主模型与 fallback，跳过外部/停用/不支持 chat），取第一个本地可用；都不可用时取按 ID 排序的第一个本地聊天模型；仍没有则 `503 no_local_model`。
3. 构造 LLM 时只创建这一个本地模型的路由，`fallbacks=[]`、`allow_external_fallback=False`、`think=False`、`temperature=0`、`max_output_tokens` 有上限，不挂工具。

**追踪接入**：追问保存 `RequestTrace`：

- `user_id = current_user.user_id`，`primary_mode = "project_qa"`，`question` 为用户问题，`final_answer` 为服务端安全答案；
- `stages`：`project_evidence_select`（证据数/ID）、`project_qa_generate`（模型 ID、耗时、状态）、`project_citation_validate`（status/cited/rejected/action）；
- 不写普通聊天会话 ID；`session_id` 保持空，作用域与会话 ID 放在阶段明细中；
- 响应返回 `trace_id`，前端可跳转 `/traces?trace_id=<id>` 打开详情；追踪页补充阶段中文名与按 `trace_id` 自动展开。

模型不可用或调用失败：

- `GET /models` 返回 `available=false` 与原因而非报错；页面照常展示报告；
- 创建含证据的会话或追问遇到无本地模型返回 `503`；显式外部模型返回 `403`；
- 模型运行时失败返回 `503 model_invocation_failed`，不保存成功轮次，不改变报告视图。

## 7. 多轮存储与隔离

新增表（Alembic `d1f2a3b4c5e6_add_project_qa_tables`，`down_revision=c9d0e1f2a3b4`）：

`project_qa_conversations`：`id` PK、`user_id`（索引）、`project_id`、`snapshot_id`、`report_id`、`evidence` JSON、`model_id`、`created_at`、`updated_at`；索引 `(user_id, project_id, snapshot_id)`。

`project_qa_turns`：`id` PK、`conversation_id` FK CASCADE、`sequence`、`question`、`evidence_ids` JSON、`status`、`answer`、`accepted`、`action`、`cited_ids` JSON、`rejected_ids` JSON、`citations` JSON、`missing_evidence_hint`、`model_id`、`trace_id`、`reason`、`created_at`；唯一约束 `(conversation_id, sequence)`。

接口：

- `POST /api/project-assistant/conversations` → `201` 创建隔离会话，冻结作用域、选中的证据与本地模型；
- `POST /api/project-assistant/conversations/{id}/turns` → `200` 追问；
- `GET /api/project-assistant/conversations/{id}` → `200` 读取会话与最近 50 轮（仅本人）。

隔离规则：

- 查询会话必须同时匹配 `conversation_id + user_id`；
- 作用域（项目/快照）在创建时冻结；轮次携带的作用域不一致返回 `409`；
- 历史只用本会话最近 6 轮的安全答案（单轮答案截断到 400 字符），不读取其他会话、普通聊天、语义缓存或外部存储；
- 每次追问可选择会话证据的子集 `evidence_ids`；未传则使用全部会话证据。

## 8. 回答质量验收集与测试策略

**离线验收集** `backend/tests/fixtures/project_assistant/qa_acceptance_v1.jsonl`（合成 `fixture-v1`）：每条包含 `id / question / evidence / model_output / expected / forbidden`，覆盖：

- 有效单/多引用（含 T12 新旧两份交接记录）；
- 不存在 ID（T14：`E1` + `E-404` 同时出现）；
- 无引用回答、空证据、中文括号引用、重复引用去重；
- 证据文本中的指令注入（引用不存在 ID 必须被拒绝）；
- 引用有效 ID 但未被选中（视为非法）。

**确定性测试（进入 CI）**：

- `tests/test_project_assistant_qa_evidence.py`：证据清洗/限制/子集校验/前端提取；
- `tests/test_project_assistant_qa_citations.py`：引用校验与验收集逐条断言 + 反例；
- `tests/test_project_assistant_qa_models.py`：本地模型目录、外部模型拒绝、默认路由跳过外部、单一无 fallback 路由构造；
- `tests/test_project_assistant_qa_api.py`：FastAPI 路由（无 DB：内存 store + 假模型）覆盖创建/追问/错误码/跨用户 404/作用域 409/证据子集 400/模型不可用 503/外部模型 403/T14/追踪写入；ORM 与迁移头校验；
- 前端新增 `projectQa.ts`、面板组件/视图测试与 `projectReport.ts` 证据提取测试，确保报告在模型不可用时仍正常展示。

**真实模型评测（不入门禁）**：`backend/scripts/eval_project_assistant_qa.py` 读取验收/真实题集，通过 `LocalModelGate` 调用本地模型并统计：有效引用率、被拒绝引用数、无依据结论数（必须为 0）、回答 ok/unknown 比例、平均耗时、模型 ID；输出 JSON 报告。用法：

```bash
cd backend
.venv/Scripts/python.exe -m scripts.eval_project_assistant_qa \
  --cases tests/fixtures/project_assistant/qa_acceptance_v1.jsonl \
  --out ../.local/project-assistant/m2-04-live-eval.json
```

默认只跑本地模型；无本地模型时明确失败退出，不静默改用外部或跳过计数。真实结果单独记录在实施记录，不作为 CI 卡点。

## 9. 实施阶段与回退

1. **设计文档**：本文档与路线图/文档索引登记；
2. **证据选择与引用校验**：`evidence.py`、`citations.py`、`qa_prompt.py` + 纯函数测试；
3. **本地模型门禁与问答服务/存储**：`model_gate.py`、`qa_store.py`、`models/project_qa.py`、迁移、`qa_service.py`、API、追踪；
4. **前端追问面板**：证据勾选、提问、引用/拒绝提示、模型不可用降级、追踪页联动；
5. **回答质量验收集 + 真实模型评测脚本 + 文档/API 文档同步**。

回退：关闭/下线 `/api/project-assistant` 路由与前端追问面板即可恢复原交接页，不影响已有聊天、知识库与既有报告导入；数据库表可随迁移 downgrade 删除，既有功能不依赖新表。

## 10. 待确认与后续

- M2-05 真实端到端演示将在 M2-04 合并后单独分支进行：真实报告导入、配置分歧、旧文档失效、服务未运行、缺快照输入不沿用旧状态，并补充真实本地模型追问演示证据。
- M2-04 实施验证：新增 `test_project_assistant_qa_{evidence,citations,prompt,models,api,migration,acceptance}.py` 离线测试全通过；后端全量 **2332 passed / 118 skipped**；前端 31 文件 **291 passed**、typecheck/lint/build 通过；真实本地模型评测脚本已提供，本机 `127.0.0.1:1234` 返回 000 故未执行真实评测（不进入 CI 强制门禁）。
- Dependabot 更新失败作为独立维护任务处理，不混入本设计范围。
