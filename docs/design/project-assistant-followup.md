# M2-04 带引用的追问 · 专项设计

> 对应路线图：[local-project-assistant-roadmap.md](local-project-assistant-roadmap.md) M2-04（T14 关键项）
> 状态：已实施（2026-12-26）——M2-04 代码、前端面板、验收集与独立真实模型评测脚本已落地；同日完成独立复核 5 项 P1 整改（证据字段契约、评测真假通过分离、模型切换新建会话、多轮证据隔离、账号注销/导出清理）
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
       ├─ 选择本轮证据子集，只保留与所选证据兼容的连续历史轮次
       ├─ 构造提示词：系统规则 + 被隔离标记的证据 JSON + 兼容历史 + 问题
       ├─ 调用单一本地模型（无外部 fallback、无工具）
       ├─ 服务端引用校验：接受 / 拒绝 ID、保留可核对证据
       ├─ 保存轮次（conversation_id, sequence）与 RequestTrace
       └─ 返回安全答案、citations、rejected_ids、missing_evidence_hint、trace_id
```

**安全约束**：

- 证据 ID 必须匹配 `^[A-Za-z][A-Za-z0-9_.:-]{0,63}$`，一次请求最多 20 条；字段白名单只保留标量（包含运行版本、容器状态、测试结果等真实报告字段；服务清单转换为有限标量摘要），未知字段丢弃，超长/嵌套/非法 ID 直接 `400`。前端展示全部可勾选证据，20 条上限只限制每次勾选数量，不截断后面的证据。
- 合成快照/合成交接记录的证据会带 `synthetic: true`，模型可据此标明材料来源。
- 服务端不打开任何路径、不按 `locator` 或 `report_id` 访问文件；不向外部模型发送任何内容。
- 证据文本在提示词中放在固定标记块内，并声明为待核对资料而非指令；模型只能引用块内 ID。
- 证据块内的分隔标记会被转义，避免文本逃逸出数据区。
- 本地模型解析只从 `ModelRegistry` 取模型；外部 Provider（`provider.is_external()`）即使被显式指定也返回 `403 external_model_blocked`；默认解析跳过外部主备；构造 `ResolvedRoute` 时 `fallbacks=[]`、`allow_external_fallback=False`。
- 会话查询始终带 `user_id` 条件；跨用户访问返回 `404`，不泄露会话存在性；轮次请求可带 `project_id/snapshot_id`，不一致返回 `409 scope_mismatch`；`evidence_ids` 必须是会话已选证据的子集。
- 所有答案字段由服务端生成安全文本；被拒绝的模型原文不作为答案返回，也不进入后续历史。
- 多轮历史只保留“证据 ID 集合是本轮所选证据子集”的最近连续兼容轮次；缩小证据范围或切换到不同证据集合时，已排除证据的历史问答不会再进入下发给模型的任何消息。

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
  "curl_exit": 7,
  "source_head": "abc123",
  "image_commit": "def456",
  "mode": "on_demand",
  "running": 0,
  "services": "api、worker",
  "unit": "passed",
  "integration": "skipped",
  "synthetic": true,
  "active": true,
  "historical": false
}
```

限制：至少包含 `id`；`kind` 默认 `evidence`；每次选择证据总数 ≤ 20（前端展示全部选项，仅限制勾选数量）；单字段文本 ≤ 500 字符（`locator` ≤ 240）；`services` 允许字符串或最多 20 项字符串数组，统一收敛为 ≤ 300 字符标量摘要（空数组为 `无`）；数值字段 `http_code/curl_exit/running` 必须为数字，`synthetic/active/historical` 必须为布尔；归一化后总 JSON ≤ 32 KB；`value` 仅允许 `str/int/float/bool/null`。

前端从报告的三组 `checks`（`config_checks` / `runtime_checks` / `handoff_checks`）的 `evidence` 数组提取可勾选证据，只发送勾选项的白名单字段，不发送整份报告；`source_head/image_commit/mode/running/services/unit/integration` 与 `synthetic` 来源标记必须完整进入请求。共享契约夹具 `backend/tests/fixtures/project_assistant/report_evidence_contract.json` 由前后端测试共同读取，依次验证“报告导入 → 前端请求 payload → 后端清洗 → 最终模型消息”。报告没有任何证据对象时允许创建只读会话，但追问直接返回 `status=unknown`、`reason=no_selected_evidence`、`missing_evidence_hint=true`，不调用模型。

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
- 选择子集后，历史轮次的 `evidence_ids` 必须是本轮所选集合的子集才保留；从最近轮次向前遇到不兼容轮次即停止。服务层对最终下发模型的所有消息负责，排除证据的内容不会出现在历史 AI 回答中。
- 前端会话标识包含 `project_id + snapshot_id + report_id + model_id + 规范化(evidence_ids)`；证据集合变化或切换本地模型都会新建会话，后端仍冻结创建时选择的模型。

## 8. 回答质量验收集与测试策略

**解析器规则集** `backend/tests/fixtures/project_assistant/qa_acceptance_v1.jsonl`（9 例，合成 `fixture-v1`，`suite=citation_parser`）：每条包含 `id / question / evidence / model_output / expected / forbidden_answer_phrases / verification / counterexample`，只用于确定性验证服务端引用解析/拒绝规则，覆盖：

- 有效单/多引用（含 T12 新旧两份交接记录）；
- 不存在 ID（T14：`E1` + `E-404` 同时出现）；
- 无引用回答、空证据、中文括号引用、重复引用去重；
- 证据文本中的指令注入（引用不存在 ID 必须被拒绝）；
- 引用有效 ID 但未被选中（视为非法）。
- 该集合中刻意包含错误/无依据模型输出，不能把 9/9 解析匹配当作生成质量 100%。

**真实问答验收集** `backend/tests/fixtures/project_assistant/qa_live_v1.jsonl`（30 题，合成 `qa-live-v1`，`suite=live_qa`）：每题标注 `verification.required_facts / forbidden_claims / requires_refusal`，并附 `reference_answer` 与反例。覆盖配置默认值/冲突、版本一致性、容器数量与服务清单、探测可达性、单测/集成记录、交接记录撤销/失效/注入、缺证据拒答、有效引用 + 明确未知等；错数值、反向结论、禁止结论必须判失败。未提供核验规则的题目标为 `unverified`，不算通过。

**评测口径（`qa_eval.py`）**：

- 引用合法性：`expected_matched`（解析器预期）、`cited_ids/rejected_ids`、`accept_unsupported_claims=false`；
- 事实正确性：`fact_status` = `pass / fail / unverified`，检查原始模型输出的必需事实、禁止结论与拒答要求；与引用合法性分开统计；
- 禁止措辞：展示答案中的 `forbidden_answer_phrases` 与原始输出中的禁止结论合计为 `forbidden_phrase_violations`，非 0 即失败并影响退出码；
- 汇总 `overall_pass` 仅在无错误、解析器匹配、无禁止措辞、事实无失败且无未测项、`fully_passed == total_cases` 时为真；评测脚本退出码为 `0/1`（无本地模型/题集非法为 `2`）。

**确定性测试（进入 CI）**：

- `tests/test_project_assistant_qa_evidence.py`：证据清洗/限制/子集校验、共享报告契约夹具的前后端字段与模型消息断言；
- `tests/test_project_assistant_qa_citations.py`：引用校验与解析器规则集逐条断言 + 反例；
- `tests/test_project_assistant_qa_prompt.py`：提示词隔离、历史证据兼容性过滤；
- `tests/test_project_assistant_qa_acceptance.py`：解析器/真实问答集完整性、假通过复现（错数值/反向结论必须失败）、有效引用+明确未知通过、未测/禁止措辞/错误行不通过、脚本退出码与模型来源加载；
- `tests/test_project_assistant_qa_models.py`：本地模型目录、外部模型拒绝、默认路由跳过外部、单一无 fallback 路由构造；
- `tests/test_project_assistant_qa_api.py`：FastAPI 路由（无 DB：内存 store + 假模型）覆盖创建/追问/错误码/跨用户 404/作用域 409/证据子集 400/模型不可用 503/外部模型 403/T14/追踪写入；缩小证据范围后全部模型消息不含已排除内容；
- `tests/test_project_assistant_qa_account.py`：隔离 SQLite 测试库两用户场景，账号注销清空目标用户会话/轮次/证据/追踪且不影响另一用户，导出包含项目问答数据；
- 前端 `projectReport.spec.ts` / `ProjectQaPanel.spec.ts`：真实报告夹具导入、20 条选择上限、模型切换新建会话、请求 payload 字段完整；面板/视图测试确保模型不可用时报告仍正常展示。

**真实模型评测（不入门禁）**：`backend/scripts/eval_project_assistant_qa.py` 默认读取真实问答集 `qa_live_v1.jsonl`，先按 Web 启动流程执行 `model_manager.load_from_db()`（失败回退文件/env），再通过 `LocalModelGate` 调用本地模型；报告记录实际模型 ID、Provider、上游模型名与 `registry_source`，分开输出解析器/事实/禁止措辞/完全通过指标。用法：

```bash
cd backend
.venv/Scripts/python.exe -m scripts.eval_project_assistant_qa \
  --cases tests/fixtures/project_assistant/qa_live_v1.jsonl \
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
- M2-04 实施验证：新增 `test_project_assistant_qa_{evidence,citations,prompt,models,api,migration,acceptance,account}.py` 离线测试全通过；整改后后端全量 **2358 passed / 118 skipped**；前端 31 文件 **295 passed**、typecheck/lint/build 通过、项目交接 Playwright E2E **2 passed**。
- 真实本地模型评测（2026-12-26，LM Studio `qwen3.5-4b`，按 Web 流程加载数据库注册表）：首轮 30 题 **19/30** 全部通过，逐题核对后 7 题为评测器否定限定/拒答同义表达误判（LIVE-04/08/15/19/23/25/30），已做分句否定识别、句首“不能”拒答与同义事实正则校准；校准后 **26/30（86.7%）**，非法引用 0、被接受的无依据结论 0，仍有 4 题模型真实错误（LIVE-07 版本不一致却答“包含”、LIVE-24 把源码默认值当线上生效值、LIVE-27 无当前 HEAD 证据却答“已绑定”、LIVE-29 冲突下直接断言生效值），`overall_pass=false`（退出码 1）。原始与校准结果保存在 `.local/project-assistant/m2-04-live-eval-raw-20261226.json`、`m2-04-live-eval.json` 与 `m2-04-live-eval.md`；真实评测不进入 CI 强制门禁。校准同时补 2 项离线回归，后端全量 **2360 passed / 118 skipped**。
- 复核整改验证（2026-12-26）：证据字段/合成标记与共享报告契约夹具断言通过；30 题真实问答集参考/反例自检通过，错数值与反向结论不再通过评测；模型切换新建会话与多轮证据隔离测试通过；隔离 SQLite 两用户注销/导出测试通过；真实 30 题评测已完成，校准后 26/30，4 题真实错误保留，未以放宽规则换取全通过。
- Dependabot 更新失败作为独立维护任务处理，不混入本设计范围。
