# 知澜 · 检索失败诊断设计（M3-01 起步）

> 状态：M3-01（a/b/c）与 M3-02 均已实现：M3-01a/b 请求级检索证据；M3-01c 摄入溯源（文档版本/原文摘要/解析器/切片清单/来源位置/丢弃截断原因/向量映射）与 Agent `kb_search` 独立调用证据；M3-02 确定性首次缺失定位（证据不足返回 unknown，不引入额外大模型根因判断）；M3-03 只读诊断 HTTP 契约已实现，并按 2026-12-27 复核完成历史时点归因整改（见 §12.6：未来/未完成/无时间/身份不一致的版本不再作为历史确定性依据，显式跨版本返回 409 机器可读拒绝）。范围限定为只读诊断，不改变检索/排序/生成行为，不自动修改配置或索引。
> 依据：路线图 M3（`docs/design/local-project-assistant-roadmap.md`）、复核建议 `review-aa2f4e3.md`（“M3-01 的请求级检索证据采集可同步开始”）、既有脱敏样本 `backend/tests/fixtures/project_assistant/retrieval_samples_v1.json`。

## 1. 目标与边界

### 1.1 目标

一次问答结束后，能用**同一个 trace_id** 回看这条问题从解析到最终回答的每一级证据：解析/改写（query_parse）、切片身份（chunk_identity）、各路召回（dense/sparse，多查询按 q0/q1）、融合（RRF/表格折叠/子查询保底）、重排（窗口/分支/回退/阈值）、截断（top_k/通道上限/重排窗口）、上下文扩展（邻块/整节）、相关性门禁、进入上下文、最终回答。每级保留：

- 候选 ID（稳定 `document_id#chunk_index` + 可选向量 ID）；
- 排名与分数类型（dense / sparse / rrf / rerank / fallback）；
- 截断/跳过原因与耗时；
- 生效配置快照（从运行进程实际读取，不能按文档推断）。

默认**不保存整篇原文**：只保存候选标识、标量分数、长度与摘要哈希；不保存 page_content。出口同时受条数与字节上限约束，超限时标注截断原因而不是静默丢弃。

### 1.2 边界与禁止项

- 只做证据采集与展示；不写 Milvus、不改配置、不重启服务、不触发摄入/重排/模型调用。
- 同一请求只使用一个 `trace_id`；并发请求的证据通过请求级 ContextVar 隔离，不能串号。
- 缺失的中间记录只能标为“未观测”，**禁止推断未观测阶段的根因**（与 M3-02 口径一致）。
- 不保存凭据、文件绝对路径、整篇文档正文；文本字段长度受限。
- 采集失败 best-effort，不影响问答主流程；错误只记错误类型/阶段，不把异常原文直接写入诊断证据。

## 2. 现有追踪与检索能力盘点

### 2.1 已有能力

| 模块 | 现有能力 | 当前缺口 |
|---|---|---|
| `backend/src/services/trace_collector.py` | `TraceCollector`：按请求生成 `trace_id`，记录 question/resolved_question、stages（名称/状态/耗时/detail）、token_usage、intent_decision、tool_calls、search_results、kb_results、fallback、pollution、final_answer；`save_background()` 异步落库，落库前按 `RequestTrace` 列过滤未知键 | 没有检索逐级候选证据；`kb_results` 只是检索完成后的文档列表（正文截 500 字），无法回答“哪一路没召回、是否被窗口截断、是否被门禁清空” |
| `backend/src/models/request_trace.py` | `request_traces` 表：question/resolved_question、intent/primary_mode、tool_calls、search_results、kb_results、stages(JSONB)、token_usage、final_answer、total_latency_ms、created_at；按 user_id 隔离 | 无独立的 `retrieval_evidence` 列；`stages.detail` 只承载少量计时字段 |
| `backend/src/api/trace.py` | `GET /api/traces` 分页摘要；`GET /api/traces/{id}` 详情；跨用户返回 404，default 用户可见 NULL 归属历史记录 | 详情不返回逐级检索证据 |
| `backend/src/services/pipeline/orchestration.py` | 请求开始创建 `TraceCollector` 并 `set_basic`；各阶段用 `_StageTimer` 写 `stages`；阶段 8 `kb_retrieval` 把 `_request_retrieval_timings` 写入 stage detail；`finally` 兜底收尾 | 阶段只到 `kb_retrieval` 粒度，看不到阶段内部候选与截断 |
| `backend/src/services/pipeline/kb_stage.py` | 多查询改写（`KB_MULTI_QUERY_ENABLED`，失败回退单查询，记录 `rewritten_queries`/错误类型）；调用 `_retrieve_documents`；**在相关性门禁之前** `set_kb_results(state.docs)`；门禁清空时 `log_gate_suppression` 记日志；之后生成 source_texts/source_metadata | 没有记录门禁判定证据、进入/未进入上下文的块清单与原因；`rewritten_queries` 只存在管线状态里，trace 中没有 |
| `backend/src/services/milvus_search.py` | `search_hybrid`：dense/sparse 并行（各取 `max(k, KB_HYBRID_SEARCH_TOP_K)`）→ RRF → 可选表格折叠 → 重排窗口 `max(k, KB_HYBRID_RERANK_TOP_K)` → rerank → 返回 `k` 条；`search_hybrid_multi`：N 查询并行、跨查询 RRF、每查询保底配额、子查询 max 重排开关；写入 `_request_retrieval_timings`（embed/dense/sparse/rrf/rerank 耗时、branch、pairs） | dense/sparse/fused/rerank 的中间候选只在局部变量中，函数结束即丢；没有候选 ID/排名、截断原因、每查询通道明细、表格折叠/配额结果 |
| `backend/src/services/hybrid_search.py` | `reciprocal_rank_fusion` 合并通道分（dense_score/sparse_score/rrf_score）；`KBReranker.rerank` 打分前标注表格结构、失败/关闭时回退 RRF 并标 `rerank_fallback`/`score_source`、按 `KB_RERANK_MIN_SCORE` 过滤、top_k 截断、表格相邻分差 tie-break | 失败只打日志，无 trace 关联；被过滤/截断候选与原因不留痕 |
| `backend/src/services/vector_store.py` | 结果转 Document 时保留 metadata（document_id/chunk_index/heading_path/source_kind、dense/sparse/rrf/rerank 分、score_source、rerank_fallback、structure_kind/table_key）；`expand_neighbors`/`expand_sections` 回填块并打标 | 回填加了哪些块、因预算/阈值/分数跳过哪些、是否被截断只记计数与 debug 日志 |
| `backend/src/services/kb_retrieval_service.py` | 统一检索入口：构造过滤参数、hybrid 失败回退 dense 并上报错误、截断到 `TOP_K`、邻块/整节回填（记录耗时与新增数量到 ContextVar）；prometheus 指标 | 回退分支、过滤范围、截断前后数量、回填新增/跳过原因未结构化留痕 |
| `backend/src/services/pipeline/state.py` | 请求级 ContextVar：决策、检索分、检索计时、wiki 导航、A/B 覆盖；`_StageTimer` 写 trace | 没有请求级“检索证据收集器”上下文 |
| 离线工具 | `trace_recall.py`（直接调用 `search_hybrid(k=top)` 打印候选表，离线放大池子）；`probe_retrieval_stages.py`（仓库文档自建索引逐级探针）；`probe_prod_stages.py`（生产索引上离线重放 24 题）；`collect_section_scores.py`（覆盖率评测）；`retrieval_samples_v1.json`（T15–T18 合成样本） | 都是离线重跑/独立请求，无法对应到线上某次真实问答的同一个 `trace_id`；没有统一证据 schema |

### 2.2 结论与待补缺口

1. **G1 逐级候选缺失**：线上只有最终 top-k 与总计时，无法区分未召回、通道上限、重排窗口截断、低分过滤、门禁清空。
2. **G2 截断/回退原因缺失**：hybrid 回退 dense、rerank 关闭/失败回退、表格折叠、子查询配额、相关门禁等分支都没有和同一 trace 关联。
3. **G3 上下文成员缺失**：不知道哪些块最终进入上下文、哪些被门禁或预算挡掉。
4. **G4 解析/切片边界**：文档解析切片发生在摄入阶段，当前请求 trace 无法观测；请求侧能做的是记录查询解析/改写与命中切片的身份/摘要，不能把摄入阶段猜成已观测。
5. **G5 证据膨胀风险**：若直接把候选原文塞进 trace，会泄露正文并放大数据库写入；需要默认无原文、条数/字节上限与截断标注。

## 3. 请求级检索证据 v1

### 3.1 顶层结构（JSON，存 `request_traces.retrieval_evidence`，可空）

```json
{
  "schema_version": 1,
  "trace_id": "与 request_traces.id 相同",
  "config": {
    "TOP_K": 3,
    "KB_HYBRID_SEARCH_TOP_K": 20,
    "KB_HYBRID_RERANK_TOP_K": 3,
    "KB_RRF_K": 60,
    "KB_RERANK_ENABLED": true,
    "KB_RERANK_MODEL": "…",
    "KB_RERANK_MIN_SCORE": 0.0,
    "KB_TABLE_FOLD_ENABLED": false,
    "KB_MULTI_QUERY_ENABLED": false,
    "KB_MULTI_QUERY_CHANNEL_TOP_K": 20,
    "KB_MULTI_QUERY_PER_QUERY_QUOTA": 0,
    "KB_MULTI_QUERY_RERANK_MAX_SUBQUERY": false,
    "KB_NEIGHBOR_EXPAND_ENABLED": true,
    "KB_SECTION_EXPAND_ENABLED": true,
    "KB_RELEVANCE_SCORE_THRESHOLD": 0.3
  },
  "stages": [],
  "context": {
    "status": "included|gated_out|empty|not_attempted",
    "count": 3,
    "candidate_keys": ["doc#chunk", "…"],
    "reason": null
  },
  "answer_ref": {"field": "final_answer", "chars": 123, "sha256_prefix": "…"},
  "evidence_bytes": 1234,
  "trimmed": false
}
```

- `config` 在请求内从 `settings.processing` 实际生效值读取（含 A/B 覆盖后的有效值），解决“文档值 ≠ 运行值”的历史问题（见检索调优台账）。
- 顶层 `stages` 是按顺序排列的数组；不存在的阶段就是未观测，不伪造。

### 3.2 阶段记录契约

每个 stage：

```json
{
  "name": "dense_recall",
  "stage_key": "q0_dense",
  "order": 20,
  "status": "done|skipped|error|fallback|suppressed",
  "latency_ms": 12,
  "reason": "channel_limit|rerank_window_truncation|rerank_disabled|rerank_fallback|below_min_score|outside_top_k|top_k_truncation|relevance_gate_suppressed|…",
  "candidate_count": 20,
  "returned_count": 20,
  "omitted_count": 0,
  "truncated": false,
  "truncated_reason": null,
  "candidates": [],
  "detail": {"k": 20, "branch": "single", "…": "…"}
}
```

阶段名与顺序（固定）：

| order | name | 记录内容 | 截断/跳过原因示例 |
|---:|---|---|---|
| 10 | `query_parse` | 解析后问题长度/摘要、改写查询列表（截断）、是否多查询、改写错误类型 | `multi_query_disabled`、`rewrite_failed` |
| 15 | `retrieval_plan` | 检索范围计数（kb/文档/query/embedding）、过滤参数、hybrid/dense 分支与回退 | `hybrid_failed_dense_fallback`、`retrieval_failed` |
| 20 | `dense_recall` | 每查询 dense 候选（排名/距离分/切片身份/摘要） | `channel_limit` |
| 30 | `sparse_recall` | 每查询 sparse 候选（BM25 分；BM25 未启用为空并标 `sparse_disabled`） | `sparse_disabled`、`channel_limit` |
| 40 | `fusion` | RRF 融合后候选（rrf/dense/sparse 分、排名）；detail 记录折叠删掉数、子查询配额保留数 | `rrf_window` |
| 50 | `rerank` | 进入重排窗口的候选、重排分、是否选中、阈值过滤与窗口外原因；branch/fallback | `rerank_disabled`、`rerank_fallback`、`below_min_score`、`outside_top_k` |
| 60 | `top_k_truncation` | 最终块数截断前后数量与丢弃候选 | `top_k_truncation` |
| 70 | `neighbor_expand` | 邻块回填新增/跳过、耗时、预算 | `expand_disabled`、`no_neighbor_added` |
| 80 | `section_expand` | 整节回填新增/跳过、耗时、预算、节数 | `expand_disabled`、`high_score_skip`、`no_section_added` |
| 90 | `relevance_gate` | 阈值、分数统计、被清空块 ID 与原因 | `relevance_gate_suppressed`、`no_candidates`、`score_fallback_unavailable` |
| 100 | `context` | 最终进入上下文的块按顺序（含 expand 标记、分数来源） | `gated_out`、`empty` |
| 110 | `chunk_identity` | 本次所有出现过的切片身份索引（dedupe；仅元数据与摘要） | `index_metadata` |
| 120 | `answer` | 最终回答长度/摘要与字段引用（正文仍在 `final_answer`） | `generation_failed` |

说明：

- **解析/切片口径**：`query_parse` 是请求内可观测的解析/改写；`chunk_identity` 是请求命中的切片身份（来自索引 metadata），仅说明切片存在与身份，不声称观测到摄入时解析/切片过程。摄入解析/切片的观测作为后续阶段（M3-01c）独立设计，避免在请求 trace 里伪造阶段。
- **多查询**：同一阶段名可出现多次，用 `stage_key` 区分（`q0_dense`、`q1_sparse`）；`order` 相同按记录顺序稳定排序。
- **不推断**：没有被记录的阶段不出现在 `stages`；下游诊断只能基于已有阶段展示“已观测到/未观测到”。

### 3.3 候选字段契约

```json
{
  "candidate_id": "document_id#chunk_index",
  "vector_id": "可选",
  "document_id": "uuid",
  "chunk_index": 12,
  "rank": 1,
  "score_type": "dense|sparse|rrf|rerank",
  "score": 0.9123,
  "dense_score": 0.9123,
  "sparse_score": 0.0,
  "rrf_score": 0.0164,
  "rerank_score": null,
  "score_source": "rerank|rrf|dense",
  "structure_kind": "text|table_row|table_block",
  "heading_path": "部署 > 4. 恢复",
  "content_chars": 328,
  "content_sha256_prefix": "9f2c…",
  "disposition": "selected|dropped_rerank_window|below_min_score|outside_top_k|gated_out|in_context",
  "reason": null
}
```

- 不包含 `content`/`page_content`；正文只保留长度与 SHA-256 前 16 位，供核对是否同一块/是否变更。
- `heading_path` 截断到 160 字符；ID 截断到 160 字符；字符串去控制字符。
- 数值分数保留 4–6 位小数；非数值字段只保留白名单键。
- 每阶段候选上限默认 50 条；超过记 `omitted_count` 与 `truncated_reason="evidence_candidate_cap"`。

### 3.4 资源与隐私上限

- 每请求证据总字节上限默认 64 KB（序列化后 UTF-8）；超限时按“最大候选列表逐次减半”裁剪并标记 `truncated_reason="evidence_size_cap"`、顶层 `trimmed=true`，禁止静默丢阶段。
- 不写入问题/回答正文副本（问题与回答仍在既有 `request_traces.question/resolved_question/final_answer` 列）；`query_parse` 中的改写查询列表只保留截断后的短文本（≤200 字/条，≤8 条）。
- 采集器纯内存，落库仍走 `TraceCollector.save_background()` 的 best-effort 路径；继承 `_to_record_payload` 列过滤，避免未知列拖垮整条 trace。

## 4. 采集点与生命周期

1. **请求级绑定**：`KbStageMixin._stage_kb_retrieval` 进入实际检索前创建 `RetrievalEvidenceCollector(trace_id, config=snapshot_retrieval_config())`，通过 `retrieval_evidence.bind_collector()` 写入 ContextVar；`finally` 中 `finalize()` 后 `state.trace.set_retrieval_evidence(...)` 并 reset。无 trace/非管线调用时所有埋点为 no-op。
2. **并发隔离**：`asyncio.gather` 派生的 dense/sparse 子任务共享同一个 collector 对象（与 `_request_wiki_nav` 同一约定：只向对象追加，不在子任务内重绑 ContextVar），不同请求的 Task 各自持有独立对象。
3. **阶段埋点**：
   - `KbStageMixin._stage_kb_retrieval`：`query_parse`、`relevance_gate`、`context`、`chunk_identity`、`answer`（收尾由 `finalize_stages` 或 kb_stage 记录最终回答摘要；若未生成则 `generation_failed`）。
   - `MilvusService.search_hybrid` / `search_hybrid_multi`：`dense_recall`、`sparse_recall`、`fusion`、`rerank`、`top_k_truncation`（通道上限/重排窗口/最终截断）。
   - `KBRetrievalService.retrieve`：`retrieval_plan`（过滤范围/分支/回退）、`top_k_truncation`（截断前后）、`neighbor_expand`、`section_expand`；异常时记 `error` 状态与错误类型。
4. **持久化**：`TraceCollector.data["retrieval_evidence"]` → `RequestTrace.retrieval_evidence`（JSON/JSONB，可空，迁移新增）；`GET /api/traces/{trace_id}` 返回该字段（仍按 user_id 隔离）。
5. **前端**：M3-01 只保证 API 可取；M3-03 在现有追踪页做逐级对比展示。

## 5. 分阶段实施

| 阶段 | 内容 | 验证 |
|---|---|---|
| M3-01a | 纯模块 `project_assistant/retrieval_evidence.py`：schema/白名单候选归一、Collector、排序、字节上限裁剪、配置快照、ContextVar 绑定；单元测试覆盖无原文、截断、并发隔离 | 合成候选/超限/并发单测 |
| M3-01b | 接入 `MilvusService.search_hybrid/search_hybrid_multi`、`KBRetrievalService.retrieve`、`KbStageMixin._stage_kb_retrieval`、`TraceCollector`、`RequestTrace` + Alembic 迁移、`api/trace.py` 详情；测试覆盖单查询/多查询/回退/门禁/回填/尺寸上限/用户隔离/无原文 | 单测 + 现有 trace/多查询/检索回归；合成轨迹对应 T15–T18 的字段可表达 |
| M3-01c（已完成） | 摄入阶段解析/切片溯源：`document_ingestion_runs` / `document_chunk_provenance`（迁移 `f3a4b5c6d7e8`）、切片位置/丢弃统计、向量 ID 回写、溯源 API；Agent `kb_search` 每次调用独立 span（path/call_id/round/kb_scope/permission_check）；离线回归覆盖版本、历史 unknown、多轮/并行/并发/权限/关闭采集 | 离线确定性测试；未重建既有知识库/未操作生产数据 |
| M3-02（已完成） | `project_assistant/diagnostics.py` 确定性首次缺失定位：读取 v1/v2 检索证据 + 人工标注 + 可选摄入溯源/阶段文本，区分解析、切片、索引、未召回、重排窗口截断、低分过滤、top_k 截断、门禁拒绝、上下文遗漏与回答遗漏；证据不足返回 unknown | 纯函数回归覆盖 T15–T18 等价场景、历史/缺字段 unknown、多 Agent 调用身份选择 |

M3-01 全部阶段均不改变任何检索排序、阈值或生成行为；新增字段可为空，历史 trace 继续可读。M3-02 为纯只读诊断，不调用额外模型。

## 6. M3-02 起的消费接口（预留）

- `project_assistant/diagnostics.py` 读取 `request_traces.retrieval_evidence` 与人工标注（目标 document_id / chunk_key / fact），按阶段顺序找“首次缺失”：
  - 目标块未出现在 dense/sparse 池 → 记“未召回”（并标通道）；
  - 出现在融合但 rank > 重排窗口 → `rerank_window_truncation`；
  - 进入重排但 below_min_score/outside_top_k → 重排低分或窗口截断分开；
  - 被门禁清空 → `relevance_gate_suppressed`；
  - 进入 `context` 但答案未体现 → 生成遗漏。
- 缺少目标块或中间阶段记录时只输出可观察现象与“未观测”清单，禁止推断未观测根因（与 `retrieval_samples_v1.json` 的 T15–T18 口径一致）。


## 7. M3-01c 摄入阶段溯源（已实现）

### 7.1 数据模型与迁移

新增迁移 `f3a4b5c6d7e8_add_document_ingestion_provenance.py`（down `e2f3a4b5c6d7`）：

- `document_ingestion_runs`：一次处理/重处理的不可变元数据快照（随处理完成更新状态）。
  - 身份：`id(run_id)`、`document_id`、`document_version`（同文档从 1 递增，`(document_id, document_version)` 唯一）。
  - 原始文件：`source_sha256`、`source_size`、`source_file_type`（仅摘要/大小，不保存原文）。
  - 解析阶段：`parser_type`、`parser_version`、`parse_status`（`parsed/empty/failed`）、`parsed_chars`、`parsed_sha256`、`parsed_document_count`。
  - 切片阶段：`chunk_strategy`、`chunk_size`、`chunk_overlap`、`chunk_count`、`chunk_status`（`complete/partial/empty`）、`dropped_count`、`drop_reasons`、`truncated`、`truncation_reasons`。
  - 向量阶段：`vector_write_status`（`pending/written/skipped_empty/failed/rolled_back/rollback_failed`）、`vector_count`。
  - 结果：`status`（`processing/completed/empty/failed`）、`outcome`、`failure_stage/failure_reason/error_type`、`details`（解析器细节与切片统计）、`created_at/completed_at`。
- `document_chunk_provenance`：每切片一行，只存 hash/长度/位置/元数据与向量映射，不存正文。
  - `run_id`（FK → runs.id CASCADE）、`document_id`、`document_version`、`chunk_index`、`chunk_key`（`document_id#chunk_index`）、`vector_id`、`content_sha256`、`content_chars`、`heading_path`、`structure_kind`。
  - `source_location`（已知字段：`page_start/page_end`、`line_start/line_end`、`section`、`table_index/table_row_index`、`element_start/element_end`、`row`）、`location_status`（`known/partial/unknown`）、`location_missing_fields`（未提供的标准位置字段）。

**历史兼容**：不新增 `documents` 列、不修改 Milvus schema、不强制重灌历史文档。历史文档无溯源记录时，`GET /api/documents/{doc_id}/provenance` 返回 `provenance_status=unknown`、`reason=no_ingestion_provenance_record`、`unknown_fields=["document_version","source","parser","chunking","vector","chunks"]`，不编造版本/解析器/切片；历史切片在诊断中仅能按检索证据观测，不能推断摄入阶段。

**存储与清理**：原文仍只在既有 MinIO/文件存储保存；溯源表仅存摘要与位置，默认不复制原文或解析文本。文档删除与账号注销显式清理 `document_chunk_provenance` / `document_ingestion_runs`，清除后不再保留可读正文。

### 7.2 采集点与位置保留

- `document_loader.load_document(..., provenance=...)`：解析前记录原文件 `source_sha256/source_size/source_file_type` 与 `parser_type`（`text_utf8`、`markdown_text`、`pypdf`、`unstructured_*`、OCR 为 `ocr:<backend>`）。
- `document_processor.process_document(..., provenance=...)`：记录解析结果摘要/字符数/文档数与 `parse_status`，实际切片策略与参数、丢弃/截断统计。
- 位置保留（仅解析器/切片器已知时）：
  - PDF：保留 `page`；经 Recursive 切分后沿用到子块。
  - Markdown：正文块记录 `source_line_start/end`（行范围）、章节 `heading_path`；表格行记录 `table_index/table_row_index` 与行号；代码块记录整块行范围。
  - HTML：表格行记录 `table_index/table_row_index` 与标题路径。
  - Word：正文/表格记录 `source_element_start/end` 与标题路径。
  - CSV：行号 `row`。
  - TXT/其他无位置解析器：`location_status=unknown`、`source_location=null`、`location_missing_fields` 明确列出缺失字段，不估算、不伪造。
- 丢弃/截断记录：HTML 纯标题片段（`title_only`）、Word 空元素（`empty_element`）与页眉页脚（`header_footer`）记入 `drop_reasons`；超限错误（如 `max_document_chars_exceeded`）记入 `failure_reason`/截断原因。未发生丢弃/截断时记 `dropped_count=0, truncated=false`，不制造原因。
- 向量映射：`MilvusWriter.insert_embeddings` 在生成向量 ID 后回写 `doc.metadata["milvus_vector_id"]`（不改变 Milvus schema/排序）；`document_tasks.process_document_async` 在向量写入后把 ID 落库到 `document_chunk_provenance.vector_id`，失败/回滚写 `vector_write_status`。

### 7.3 处理状态与版本语义

- 同一 `document_id` 每次 `/reprocess` 或重新处理生成新版本（版本号递增），旧版本保留独立 `run_id` 与切片清单；新版本向量写入产生新 `vector_id`，旧版本记录不覆盖。
- 上传新文档是新 `document_id`（版本 1）；系统不把新文档冒充旧文档的新版本。
- 处理失败：解析异常 → `status=failed, failure_stage=parse, error_type/ reason`，无切片；写入后失败/取消 → 记录 `vector_write_status` 为 `failed/rolled_back/rollback_failed`，避免把残留向量当作有效索引。
- 空内容：`parse_status=empty`/`status=empty`/`outcome=empty_content`/`vector_write_status=skipped_empty`，仍沿用既有“文档处理完成但 0 块”的外在行为（本次不改变上传成功/失败语义）。

### 7.4 API

- `GET /api/documents/{doc_id}/provenance?version=N`（归属校验与既有文档接口一致，跨用户不可见）：返回该文档最新版本或指定版本溯源、`versions` 摘要列表与 `chunks` 清单；无记录/版本不存在返回显式 `unknown`。不返回原文正文路径、不返回正文内容。

## 8. M3-01c Agent 检索路径证据（已实现）

- 请求开始由管线创建**唯一** `RetrievalEvidenceCollector`，Agent 工具调用与管线知识库检索共用该收集器但拥有独立检索调用身份：
  - `retrievals[]`：`retrieval_id`（`r1/r2…`）、`path`（`pipeline_kb` / `agent_kb_search`）、`call_id`（`agent_step{N}_call{M}`，同一步并行调用按 actions 位置区分）、`round`（Agent 步号）、`tool_name`、`query_preview`（≤200 字）、`kb_scope`（kb_ids/kb_count/owner_scoped）、`permission_check`（`pipeline_preauthorized/pending/passed/failed/not_enforced_no_owner`）、`status`（`done/empty/denied/skipped/error/incomplete`）、`reason/error_type/latency_ms`、该次 `context` 与 `stage_count`。
  - 顶层 `stages` 保持扁平兼容旧消费方，每个阶段带 `retrieval_id`；`schema_version=2`。旧 v1 证据（仅顶层 stages/context）仍可读。
- Agent 单次 `KBSearchTool.execute`：
  - 权限校验失败记录 `status=denied, permission_check=failed, reason=kb_access_denied`，不产生上下文/不泄露候选；
  - 成功记录 `retrieval_plan`、`dense_recall/sparse_recall`（如经 Milvus）、`fusion/rerank/top_k_truncation`、`context`、`chunk_identity`；空结果记 `status=empty, reason=no_retrieval_results`；异常记 `status=error, reason=retrieval_failed, error_type`；
  - 工具返回文本、来源顺序、检索参数与开关关闭时一致；内部 `_evidence_context` 在返回前剔除，不进入模型观察或 `ToolResult.input_arguments`。
- 并发隔离：并行工具调用由 `asyncio.gather` 派生子任务，各子任务在自身上下文设置 `RetrievalSpan`；不同请求使用各自 collector（ContextVar 绑定），多用户同时检索证据不串用；KB 归属校验继续 fail-closed，`kb_scope` 仅记录本次授权范围用于审计。
- 关闭采集：未绑定 collector 时所有 span/阶段记录 no-op（`get_collector()` 为空），不改变 Agent 决策、工具调用参数校验、检索/排序/返回行为。

## 9. M3-02 确定性首次缺失定位（已实现）

`backend/src/project_assistant/diagnostics.py` 纯函数 `diagnose_retrieval_failure(evidence, annotation)`：

- 输入：
  - `evidence`：`request_traces.retrieval_evidence`（v2 优先；兼容 v1 顶层 `stages/context`）。
  - `annotation`：`retrieval_id` / `path` / `call_id` 选择检索调用（多次调用且未指定 → `unknown` + `ambiguous_retrieval_call`）；目标 `document_id/chunk_index/chunk_key` 或 `fact`；`ingestion`（溯源响应）；可选对照文本 `source_text` / `parsed_text` / `chunk_texts` / `context_text` / `answer_text`。
- 确定性阶段顺序（只依据已观测记录，不调用模型、不猜未观测阶段）：
  1. 摄入溯源：解析失败/空内容 → `parse`；切片未产出/丢弃/截断/不在清单 → `chunking`；向量写入失败或回滚 → `indexing`；无溯源/缺向量 ID → `unknown`。
  2. 召回：目标出现在任一已观测 dense/sparse 通道 → 继续；所有通道均观测且缺失 → `not_recalled`（通道达到上限时 reason=`recall_channel_limit`）；任一通道缺失/报错/候选被证据上限截断 → `unknown`；无溯源且未召回 → `unknown`，不把未索引误判为未召回。
  3. 融合：窗口外 → `rerank_window_truncation`；融合阶段缺失或目标异常缺失 → `unknown`。
  4. 重排：`below_min_score` → `rerank_below_min_score`；`outside_top_k` → `rerank_outside_top_k`；缺阶段/缺候选/截断 → `unknown`（如 dense 降级没有真实重排分，不得解释成低分）。
  5. `top_k_truncation`：`dropped_top_k` → `top_k_truncation`。
  6. 相关性门禁：`gated_out`/suppressed → `relevance_gate_suppressed`。
  7. 上下文：目标不在上下文成员 → `context_omission`（成员列表被证据上限截断时 unknown）；缺失上下文阶段 → `unknown`。
  8. 回答：目标进入上下文后，若提供 `context_text`/`answer_text`，事实不在回答 → `answer_generation`；未提供对照文本 → `conclusion=reached_context, evidence_status=partial`；事实在回答 → `fact_present`。
- 事实级对照（解析/切片）：若给出 `source_text/parsed_text/chunk_texts`，按归一化空白后的确定性包含判断输出 `fact_missing_after_parse` / `fact_missing_after_chunking`；缺少阶段文本时返回 `unknown`（`parsed_text_not_available` / `chunk_text_not_available` / `evidence_insufficient_for_fact`），不假装已比对。
- 输出：`conclusion`（`first_missing/reached_context/fact_present/unknown`）、`first_missing`、`reason`、`evidence_status`（`sufficient/partial/insufficient`）、`detail`、`retrieval`（调用身份）、`target`、`stage_observations`（逐阶段观测/目标存在/rank/disposition）、`observed`、`unobserved`、`available_retrievals`、`ingestion` 摘要、`schema_version=1`。

## 10. M3-02 可直接消费的证据字段

- 请求级（`request_traces.retrieval_evidence`）：
  - 调用选择：`schema_version`、`trace_id`、`retrievals[].{retrieval_id,path,call_id,round,tool_name,query_preview,kb_scope,permission_check,status,reason,error_type,stage_count,context}`。
  - 逐级：`stages[].{retrieval_id,name,stage_key,order,status,reason,candidates[{candidate_id,document_id,chunk_index,vector_id,rank,score_type,score,score_source,disposition,reason,content_chars,content_sha256_prefix,heading_path,structure_kind}],detail,truncated,omitted_count}`；`context.{status,count,candidate_keys,reason}`；`answer_ref.{chars,sha256_prefix,completed,reason}`。
- 摄入级（`document_ingestion_runs` / `document_chunk_provenance` / 溯源 API）：
  - `document_version`、`run_id`、`status/outcome`、`failure.{stage,reason,error_type}`、`source.{sha256,size,file_type}`、`parser.{type,version,parse_status,parsed_chars,parsed_sha256,parsed_document_count}`、`chunking.{strategy,chunk_size,chunk_overlap,chunk_count,status,dropped_count,drop_reasons,truncated,truncation_reasons}`、`vector.{write_status,vector_count,vector_id_coverage}`、`chunks[].{chunk_index,chunk_key,vector_id,content_sha256,content_chars,heading_path,structure_kind,source_location,location_status,location_missing_fields}`、`unknown_fields`。
  - 通过 `candidate.vector_id` / `candidate_id(document_id#chunk_index)` 可连接请求证据与摄入溯源，区分同名切片在不同文档版本中的向量记录。

## 11. 剩余限制与未做事项

- 未重建既有知识库/索引、未操作生产数据；真实 Milvus/真实本地模型的新增路径仅在离线确定性测试验证，生产索引仍沿用 M3-01b 之前的向量（缺 `vector_id` 溯源字段，诊断会标 `vector_id_not_observed`/`ingestion_provenance_unavailable`，不误判）。
- 默认不保存原文/解析文本（控制存储），因此**事实级**原文→解析对照需要调用方提供 `source_text/parsed_text`（离线重读或测试对照）；系统不会默认保留整篇解析正文。
- 历史文档没有摄入记录时明确返回 `unknown`，不强行补写旧版本；旧 trace 没有 `retrievals` 时可退回 v1 顶层 stages，但无法区分 Agent/管线多调用身份。
- Agent 证据只覆盖 `KBSearchTool` 路径；其他工具（wiki/联网）不在 M3-01c 范围；M3-03 追踪页展示与 M3-04 真实模型演示待后续。

## 12. M3-03 只读诊断 HTTP 契约（接口已实现，前端随 VIS-7 接入）

接口：`POST /api/traces/{trace_id}/diagnosis`（路由前缀 `/api`，需登录；代码位于 `backend/src/api/trace.py` 的 `create_trace_diagnosis`，Schema 位于 `backend/src/schemas/diagnosis.py`）。用 `POST` 仅因为目标/fact 参数放请求体更合适；服务端语义**完全只读**（只执行 `SELECT`），不修改数据库、配置或索引，不调用模型。

### 12.1 请求 Schema（`TraceDiagnosisRequest`，`extra='forbid'`）

| 字段 | 类型 | 必填 | 约束与含义 |
|---|---|---|---|
| `retrieval_id` | string | 否 | 检索调用身份（如 `r1`）；同一请求多次检索时优先用它精确指定 |
| `call_id` | string | 否 | Agent 工具调用 ID（`agent_stepN_callM`），未给 `retrieval_id` 时参与选择 |
| `path` | string | 否 | `^[a-z0-9_]+$`，如 `pipeline_kb` / `agent_kb_search`；匹配多条时返回歧义 `unknown` |
| `document_id` | string(UUID) | 否 | 目标文档 UUID（规范化小写）；与 `documents.id` 对应 |
| `document_version` | int ≥1 | 否 | 显式指定摄入溯源版本；仅当该版本在 Trace 发生时已成立且与 Trace 中目标切片身份一致时允许（`version_basis=explicit`），否则返回 409（见 §12.4）；省略时服务端按 `trace.created_at` 选取当时已成立的最新版本 |
| `chunk_index` | int ≥0 | 否 | 目标切片序号；需有 `document_id`（或可从 `chunk_key` 推导） |
| `chunk_key` | string | 否 | 形式 `<uuid>#<int>`；若与 `document_id`/`chunk_index` 同时给出必须一致，否则 422 |
| `fact` | string(1..200) | 否 | 人工标注事实短语（去除首尾空白）；不提供时不判断回答是否采用事实 |

**明确拒绝（422）**：客户端提交 `retrieval_evidence`、`evidence`、`stages`、`ingestion`、`provenance`、`source_text`、`parsed_text`、`chunk_texts`、`context_text`、`answer_text`、`file_path`、`source_path` 等任何额外字段；非法 UUID、跨文档 `chunk_key`、负版本号、`chunk_index` 缺少 `document_id`。运行证据只能取自服务端 Trace，溯源只能取自服务端 DB。

### 12.2 响应 Schema（`TraceDiagnosisResponse`）

- 顶层：`api_version=1`、`mode="recorded_trace"`、`is_simulation=false`（显式区分真实运行 Trace 与模拟）、`trace_id`、`trace_created_at`（ISO）、`provenance`（目标摘要，可空）、`diagnosis`（`diagnose_retrieval_failure` 原样结果）。
- `provenance`（指定 `document_id` 时返回）：`document_id`、`document_version`（本次实际绑定并使用的摄入版本，无法绑定为 `null`）、`version_basis`（`explicit` / `at_trace_time` / `trace_time_missing` / `no_version_at_trace_time` / `identity_mismatch` / `retrieval_call_unresolved` / `none`）、`provenance_status`（`known`/`partial`/`unknown`）、`latest_version`、`available_versions`、`reason`（无法绑定时的机器可读原因：`no_ingestion_provenance_record` / `trace_created_at_missing` / `no_ingestion_run_established_at_trace_time` / `no_established_version_matches_trace_identity` / `ambiguous_retrieval_call` / `retrieval_not_found` / `retrieval_path_not_found` / `retrieval_call_not_found`；绑定成功为 `null`）。只有 `explicit` / `at_trace_time` 会把该版本摄入结果传入诊断；其余口径 `document_version=null`、`provenance_status=unknown`，诊断只依据请求自身检索证据（如 T16 的融合窗口截断仍可独立报告；缺依据则 `unknown`）。**不回传**溯源 `details`、内部 `run_id` 之外的内部部署字段（顶层摘要仅含上述 7 个键）、文件路径或正文。
- `diagnosis`：原样透传 `diagnose_retrieval_failure`（`conclusion / first_missing / reason / evidence_status / detail / retrieval / target / stage_observations / observed / unobserved / available_retrievals / ingestion / schema_version`）。当目标进入上下文且指定了 `fact` 时，后端仅用服务端 `trace.final_answer` 做包含性布尔判断（不接收客户端伪造 `answer_text`，也不回传整篇回答）。

### 12.3 错误与证据不足状态码约定

| 状态码 | 场景 | 说明 |
|---|---|---|
| 200 | 已执行诊断（含证据不足） | 历史 Trace 无 `retrieval_evidence`、无目标标注、只给 `document_id` 未给切片/事实、事实级缺阶段文本、同路径/多调用歧义（`reason=ambiguous_retrieval_call` 并附 `available_retrievals`）、历史文档无任何溯源记录（`provenance_status=unknown`）、Trace 时无已成立版本/缺少时间/身份不一致（`provenance_status=unknown` 且 `reason` 机器可读，请求自身证据仍独立报告）→ 返回 `conclusion=unknown` 或基于观测的确定结论，绝不 5xx 或伪造 |
| 401 | 未认证 | `current_user.is_authenticated=false` |
| 403 | 越权访问文档或知识库 | 目标文档非本人（`require_owner`）或文档所属 `kb_id` 不归属当前用户（`validate_kb_ownership`） |
| 404 | 资源/版本不存在 | Trace 不存在或非本人（统一 404 隐藏存在性，规则与 `GET /traces/{id}` 完全一致）；目标 `document_id` 不存在；**显式指定的 `document_version` 不存在**（区别于「文档无溯源」的 200） |
| 409 | 显式版本不能作为历史依据 | `detail` 为机器可读对象（`TraceDiagnosisConflictDetail`）：`code=document_version_not_established_at_trace_time`（`reason`：`trace_time_missing` / `run_created_at_missing` / `started_after_trace` / `run_completion_time_missing` / `completed_after_trace` / `run_not_terminal_at_trace`）或 `code=document_version_identity_mismatch`（`reason`：`vector_id_mismatch` / `content_sha256_prefix_mismatch` / `target_chunk_not_in_version_manifest` / `ambiguous_trace_identity` 等）；附 `requested_version`、`trace_created_at` 与可用 run 时间/状态。跨版本对照不属于本接口语义，不返回 `diagnosis` 结论 |
| 422 | Schema/目标绑定非法 | 见 12.1 拒绝清单 |

### 12.4 文档版本选择规则（历史时点绑定，不用未来证据反向解释）

**成立判定**（`_run_establishment`）：一个摄入 run 只有在 Trace 发生时已经成立，才可能作为历史确定性依据——Trace 有可靠 `created_at`；`run.created_at <= trace.created_at`；`run.completed_at` 存在且 `<= trace.created_at`；`run.status ∈ {completed, failed, empty}`。启动早于 Trace 但完成/失败晚于 Trace、仍为 `processing`、缺完成时刻或启动晚于 Trace 的版本均**不成立**。

**调用选择与身份核对**（`resolve_retrieval_call` / `_resolve_trace_retrieval_call` / `_trace_target_identity` / `_run_identity_matches`）：诊断与历史版本绑定共用同一套调用选择规则（`retrieval_id` → `path` → `call_id` → 唯一一条自动选中；多调用未指定或指定不匹配保留歧义，不默认首条）。先唯一解析目标调用，再**只在该调用自身阶段候选**内提取目标切片可用身份（`vector_id` 与非合成占位的 16 位十六进制 `content_sha256_prefix`）；其他调用的候选身份不参与提取，修改其他调用不得改变选定调用的版本绑定或 HTTP 状态。有可比身份时，所选版本的切片清单必须包含目标切片且 `vector_id` / 内容摘要前缀一致；缺失、冲突或同一调用内身份自相矛盾均不能绑定。Trace 未提供可比身份时仅按时间与完成时刻判定。调用无法唯一解析时（`ambiguous_retrieval_call` / `retrieval_not_found` / `retrieval_path_not_found` / `retrieval_call_not_found`）不绑定任何版本：`version_basis=retrieval_call_unresolved`、`reason` 为对应调用选择原因，诊断仍保留歧义原因；显式未来/未成立版本仍先按成立规则 409 拒绝。

1. **显式 `document_version`**：版本不存在 → 404。存在但未在 Trace 时成立 → **409** `document_version_not_established_at_trace_time`；调用未唯一解析 → 200 但不绑定（`version_basis=retrieval_call_unresolved`，诊断保留歧义）；身份冲突/无法验证 → **409** `document_version_identity_mismatch`。仅在成立、调用唯一且身份一致时使用，`version_basis=explicit`。
2. **未给版本且 Trace 有 `created_at`**：调用未唯一解析 → 不绑定，`version_basis=retrieval_call_unresolved`；否则在已成立的 run 中按版本号从高到低选择第一个身份一致的版本，`version_basis=at_trace_time`；若没有任何 run 在 Trace 时成立 → 不绑定，`version_basis=no_version_at_trace_time`、`reason=no_ingestion_run_established_at_trace_time`；若已成立 run 均与 Trace 身份冲突 → `version_basis=identity_mismatch`、`reason=no_established_version_matches_trace_identity`。
3. **Trace 无 `created_at`**：无法判断当时版本 → 不绑定，`version_basis=trace_time_missing`、`reason=trace_created_at_missing`（显式版本同样 409 `reason=trace_time_missing`）。
4. **文档没有任何溯源 run**：使用 `serialize_unknown_provenance`，`version_basis=none`、`reason=no_ingestion_provenance_record`，诊断侧不伪造解析/切片根因。
5. 所有无法绑定的口径都不把任何版本的摄入结果传入诊断（`annotation.ingestion` 为 `provenance_status=unknown` 的显式 unknown 结构）；`diagnose_retrieval_failure` 仍按请求自身证据报告可独立证明的检索现象（例如 T16 的 `rerank_window_truncation`），缺依据时返回 `unknown`。

### 12.5 T16 前后端契约对照与前端消费边界

- 共享夹具 `backend/tests/fixtures/t16_evidence_v2.json` 与前端 `frontend/e2e/visual-fixtures.ts` 的 `T16_RETRIEVAL_EVIDENCE` 保持逐字段一致，目标候选统一使用合法文档 UUID `11111111-2222-4333-8444-555555555555`（`candidate_id=…#3`、`document_id`、`heading_path`、`content_sha256_prefix` 一致）；前端 `traceEvidence.spec.ts` 读取后端夹具做一致性校验，后端 `tests/test_vis7a_t16_trace_http_contract.py` 走真实 HTTP 断言 `GET /api/traces/trace-t16` 证据与夹具一致、诊断以 UUID 目标返回 `rerank_window_truncation`，`doc-t16`/非 UUID 目标返回 422。
- `backend/tests/test_m3_diagnosis_api.py` 断言 HTTP `POST` 返回的 `diagnosis` 与直接调用 `diagnose_retrieval_failure` 一致：`first_missing=rerank_window_truncation`、`target_rank=4`、`rerank_window=3`。
- 前端类型与调用封装位于 `frontend/src/queries/diagnosis.ts`（`TraceDiagnosisRequest` / `TraceDiagnosisResponse` / `requestTraceDiagnosis`，以及 `DiagnosisVersionBasis` / `DiagnosisConflictDetail` / `DiagnosisConflictCode`），**只含类型和 HTTP 调用，不含归因算法**；编译期测试用 `@ts-expect-error` 确保请求类型不接受 `retrieval_evidence`/`file_path`，并锁定版本口径与 409 冲突码类型。
- 前端消费要点（VIS-7B/M3-03 前端）：优先按 `retrieval_id` 选择调用；`reason=ambiguous_retrieval_call` 时展示 `available_retrievals` 让用户点选；`evidence_status != 'sufficient'` 或 `conclusion='unknown'` 必须展示「未知/证据不足」及 `unobserved`；`provenance.version_basis` 非 `explicit`/`at_trace_time` 时不得把任何版本展示为历史根因，需展示 `reason` 对应的未绑定说明；显式版本请求返回 409 时展示冲突 `detail.message/reason`，不补推因果。窗口模拟等客户端试算只能在展示层标注「模拟」，不得写回真实结论，也不得用模拟值调用本接口伪造运行证据。

### 12.6 M3-03 历史时点归因整改记录（2026-12-27，分支 `fix/m3-03-historical-provenance`）

依据 `.local/project-assistant/review-399603a.md` B 节：原 `_select_provenance_run` 在「所有摄入晚于 Trace」时退回最早记录版本、无 Trace 时间时取最新版本、显式版本不做时点/身份校验，导致未来或未完成版本的 `parse_failed` 被当作历史 Trace 的确定性根因（`first_missing=parse / evidence_status=sufficient`）。

| 项 | 整改与验收 |
|---|---|
| 历史时点绑定 | `backend/src/api/trace.py`：移除 `_select_provenance_run` 的 `earliest_recorded_after_trace` / `latest_no_trace_time` 回退；新增 `_run_establishment`（Trace 时间、启动/完成时刻、终态）、`_trace_target_identity`（从请求证据提取目标切片 `vector_id` 与 16 位十六进制 `content_sha256_prefix`，忽略合成占位值）、`_run_identity_matches`（目标切片清单存在性 + `vector_id`/摘要前缀一致性，冲突或无法验证均不绑定）。已成立版本按版本号降序优先选择身份一致者；均不一致返回 `identity_mismatch`。 |
| 显式跨版本 | `TraceDiagnosisConflictDetail`（`backend/src/schemas/diagnosis.py`）：显式版本不存在仍 404；未在 Trace 时成立或身份冲突返回 **409**，`detail.code` 为 `document_version_not_established_at_trace_time` 或 `document_version_identity_mismatch`，附 `reason` 与 run 时间/状态，不返回 `diagnosis` 结论。 |
| 未绑定时的诊断 | 无法绑定历史版本时 `provenance.document_version=null`、`provenance_status=unknown`、`version_basis` 为 `trace_time_missing` / `no_version_at_trace_time` / `identity_mismatch` / `none`，`reason` 机器可读；`annotation.ingestion` 使用 `serialize_unknown_provenance`（`provenance_status=unknown`，不传任何版本解析/切片结果）。`diagnose_retrieval_failure` 仍按请求自身证据独立报告（T16 四反例均返回 `rerank_window_truncation` 而非 `parse`），缺依据则 `unknown`。 |
| 文档与类型 | 本文件 §12.1–12.5、`docs/api.md` 诊断端点说明、`frontend/src/queries/diagnosis.ts`（`DiagnosisVersionBasis` / `DiagnosisConflictDetail` / `DiagnosisConflictCode`）与 `frontend/src/queries/__tests__/diagnosis.spec.ts` 同步更新。 |
| 测试 | `backend/tests/test_m3_diagnosis_api.py` 新增 6 项：仅未来版本、Trace 前启动但次日完成（并验证存在 v1 时仍选 v1）、显式未来/未完成版本 409（含 Trace 无时间）、Trace 缺时间不绑定最新版本、身份冲突不绑定且可回退到身份一致的历史版本、摘要前缀匹配与清单缺切片不绑定；原有权限/只读/脱敏/多调用/旧格式/纯函数测试全部保留。`IN_DOCKER=false pytest tests/test_m3_diagnosis_api.py tests/test_m3_diagnostics.py -q` → **33 passed**（API 19 + 纯函数 14）；前端 `diagnosis.spec.ts` 3 passed。 |
| 未做/边界 | 不新增「跨版本独立对照」接口（显式跨版本一律 409 拒绝）；VIS-7B 根因展示仍需后端整改合并通过后解除发布门禁；T16 联调夹具（UUID 一致）归 VIS-7A。 |

### 12.7 M3-03a 多调用身份隔离整改记录（2026-12-27，分支 `fix/m3-03a-call-identity`）

依据 `.local/project-assistant/review-da888ba.md`：原 `_trace_target_identity` 遍历 `retrieval_evidence.stages` 全部候选，修改其他调用（如 r2）的目标候选 `vector_id`/摘要会使选定调用 r1 的身份集合出现冲突——r1 自动版本绑定由 `known` 变为 `identity_mismatch`，显式版本 1 由 200 变为 409 `document_version_identity_mismatch`。

| 项 | 整改与验收 |
|---|---|
| 共享调用选择 | `diagnostics.py` 新增公开 `collect_retrievals` 与 `resolve_retrieval_call`：优先级 `retrieval_id` → `path` → `call_id` → 仅一条自动选中；多调用未指定、指定不匹配（`retrieval_not_found` / `retrieval_path_not_found` / `retrieval_call_not_found`）或重复身份均保留机器可读原因，不默认首条。诊断函数改为直接消费该选择结果，历史版本绑定复用同一规则。 |
| 调用内身份提取 | `trace.py` 新增 `_resolve_trace_retrieval_call`；`_trace_target_identity` 改为只遍历已唯一解析调用自身的 `stages` 候选，不再扫描其他调用。修改 r2 候选身份不再改变选定 r1 的版本绑定或 HTTP 状态；对称地选中 r2 时只取 r2 身份。 |
| 多调用歧义 | 无法唯一解析调用时不绑定任何版本：`provenance.version_basis=retrieval_call_unresolved`、`document_version=null`、`provenance_status=unknown`、`reason` 为调用选择原因；诊断返回 `unknown / ambiguous_retrieval_call`（或对应 not_found 原因）与 `available_retrievals`。显式未来/未成立版本仍先按成立规则 409 拒绝。 |
| 测试 | `backend/tests/test_m3_diagnosis_api.py` 新增：retrieval_id/path/call_id 三种选择下修改其他调用身份不影响 r1 自动绑定与显式 200；对称选中 r2；多调用未选择歧义及显式版本不绑定；调用顺序互换；同调用内部身份冲突（自动 `identity_mismatch`、显式 409 `ambiguous_trace_identity`）且修改其他调用不掩盖；多调用选定下的历史时间/未来版本 409/无时间；v1 旧格式兼容。`IN_DOCKER=false pytest tests/test_m3_diagnostics.py tests/test_m3_diagnosis_api.py tests/test_vis7a_t16_trace_http_contract.py -q` → 44 passed；前端 `diagnosis.spec.ts` 同步新增 `retrieval_call_unresolved` 类型覆盖。 |
| 文档与类型 | 本文件 §12.2/§12.4/§12.7、`docs/api.md` 诊断端点、`backend/src/schemas/diagnosis.py`（`VersionBasis` 新增 `retrieval_call_unresolved` 与原因列表）与 `frontend/src/queries/diagnosis.ts`（`DiagnosisVersionBasis`）同步。 |

## 13. M3-04a 纠偏：RRF Top-K 语义与回答有效性（2026-12-28，PR #106）

依据 `.local/project-assistant/review-7461925.md`（A3/A4/A5 待纠偏）：

| 项 | 实现与边界 |
|---|---|
| A3 采集语义 | `milvus_search` 单查询与多查询在 `KB_RERANK_ENABLED=false` 或未配置重排模型时，融合阶段改为 `detail.selection="rrf_top_k"`、`detail.rrf_top_k=k`、`detail.dropped_by_rrf_top_k`、`detail.rerank_applied=false`，候选处置 `in_rrf_top_k` / `dropped_rrf_top_k`（原因 `rrf_top_k_truncation`），不再写 `rerank_window`/`dropped_rerank_window`；`rerank` skipped 阶段只标记 `branch=rrf_no_rerank`、`selection=rrf_top_k`、`rerank_applied=false`。真实重排路径仍标记 `selection=rerank_window` 与 `in_rerank_window`/`dropped_rerank_window`。 |
| A3 诊断区分 | 关闭重排：`first_missing=top_k_truncation` / `reason=rrf_top_k_truncation`，`detail` 给 `target_rank`、`rrf_top_k`、`dropped_by_rrf_top_k`、`selection`、`rerank_applied=false`；**旧证据**（融合标记 `dropped_rerank_window` 但存在 `rerank skipped/rerank_disabled`）按实际路径重解释并标记 `legacy_evidence_reinterpreted=true`，不保留错误窗口归因。真实重排窗口：需观测到重排阶段记录，返回 `rerank_window_truncation` 与 `target_rank/rerank_window/dropped_by_rerank_window`；缺重排阶段记录返回 `unknown/rerank_window_evidence_missing`。重排低分过滤 `rerank_below_min_score`；重排后未进最终 Top-K `rerank_outside_top_k`；重排回退 `top_k_truncation/rerank_fallback_top_k`（`detail.rerank_fallback=true`）。 |
| A4 回答有效性 | 新增 `backend/src/project_assistant/answer_quality.py`：`assess_final_answer(answer, completed, finish_reason, reason)` 判定空回答、生成未完成、`finish_reason=length/max_tokens` 截断、未闭合代码块及过程/提示词泄露（`<tool_call>`、`<RichMediaReference>`、`Thinking Process:`、`**Prohibited:**`、`**Analyze the Request:**`、`**Retrieve Information:**`、`UNTRUSTED_CONTEXT`、`**Final Draft:**`），输出不含正文。流式生成捕获 `finish_reason`（`generation_truncated`）与 `reasoning_content` 分离标记；`retrieval_evidence.answer_ref` 写入 `finish_reason` 与 `validity`，无效时 Trace 追加 `answer_validity` 阶段。精确/语义缓存回放标记 `generation_completed=True`，不误判缓存答案为未完成。 |
| A4 证据分层 | 回答无效时返回 `unknown/answer_invalid`（`evidence_status=insufficient`，`detail.answer_validity`），不得判 `fact_present` 或 `fact_missing_in_answer` 为充分；缺最终上下文正文（`annotation.context_text`）时返回 `reached_context/partial final_context_evidence_missing`，不得输出确定性生成根因；复合/长事实（长度 >24 或含分句标点）逐字未命中时分别返回 `complex_fact_not_verbatim_in_target_chunk` / `complex_fact_missing_in_context_unverifiable` / `complex_fact_missing_in_answer_unverifiable`（`insufficient`），只有逐字命中才允许 `fact_present`；简单事实仍需有效回答 + 最终上下文逐字包含事实才允许 `fact_missing_in_answer` 充分归因。`api/trace.py` 从 Trace `final_answer` 与服务端证据的 `answer_ref` 传入 `answer_completed/answer_finish_reason`（不接收客户端伪造）。 |
| A4 模型配置/输出 | `backend/configs/model_registry.dev-lmstudio.json` 为 `qwen3.5-4b` 声明 `reasoning` 能力与 `reasoning_control="switchable"`，关闭深度思考时发送 `reasoning_effort="none"`（LM Studio 实测 `reasoning_tokens=0`，`finish_reason=stop`）；思考增量保持 `reasoning_content` → `thinking` 事件，不进入 `final_answer`。 |
| A5 前端联动 | `TraceDiagnosisPanel` 手动目标新增可选「目标事实」输入，随请求提交 `fact` 并纳入诊断身份；关闭重排时 `simulateRerankWindow` 不支持并说明原因，页面不展示错误的重排窗口模拟；新原因均有中文标签。 |
| 验证结果 | 单测：`test_m3_04a_remediation.py` + `test_m3_diagnostics.py` + `test_m3_retrieval_evidence.py` + `test_m3_diagnosis_api.py` 共 70 passed（M3 相关合计 101 passed）；前端诊断 24 passed 与既有 trace-diagnosis E2E 6 passed。脱敏离线反例（原五题）：原 2 个 `rerank_window_truncation` → `top_k_truncation/rrf_top_k_truncation`（Q2 rank 4、Q4 rank 6，Top-K=3）；原 Q1/Q5 `fact_missing_in_answer` 充分归因与 Q3 泄露文本误 `fact_present` 全部转为 `answer_invalid/insufficient`；报告 `.local/project-assistant/m3-04/remediation/offline-validity-replay-20261228.json`。真实重采（dev + LM Studio `qwen3.5-4b`，清缓存重启）：Q2 小样与五题复跑回答全部有效（`finish_reason=stop`、无过程泄露）；Q2/Q4 为 `rrf_top_k_truncation`，Q1/Q3/Q5 因诊断接口不持有最终上下文正文返回 `reached_context/partial final_context_evidence_missing`；Q2 前端固定 trace/文档/版本 1/切片 1/事实的请求-响应-截图对应记录在 `.local/project-assistant/m3-04/evidence-correction/ui/`。 |
| 未做/限制 | 真实重采五题只证明回答有效与诊断路径正确，不构成 M3-04b 正式实验结论；诊断接口仍不保存最终上下文正文，因此回答遗漏类归因需离线/受控标注提供 `context_text` 后才可判定；旧证据在缺少重排阶段记录时只能返回 unknown；未扩大盲测题集、未启动 M4/M5。 |

## 14. M3-04b 受控预实验与运行字段口径（2026-12-28）

> **更正（review-835f4dd，2026-12-28）**：下文保留原始记录；其中「Q2 TOP_K=6 引用错配」「Q4 TOP_K=3 目标切片未入围、TOP_K=6 才入围」的解释已撤回并更正，见 §14.1。原始 evidence、Trace 转储、汇总报告与人工确认文件只读保留，更正报告另行追加。

- **实验边界**：固定 `8d8bf73` 的 `docs/design/personal-agent-roadmap.md` 快照（sha256 `be01d96cc42d63cc761bad4b2b34f4ea9bf635ae6a5f16fb1b260d29f48d22e1`，重新上传为独立 65 片索引）、固定模型 `qwen3.5-4b` / 嵌入 `text-embedding-qwen3-embedding-0.6b`、关闭重排、开启混合检索、多查询/邻块/整节关闭；仅调整 `TOP_K`（3→6）。5 题 × 3 轮 × 2 臂共 30 次调用；仅作为小规模受控预实验，不构成正式效果结论，不扩大盲测集。
- **路径分类口径**：关闭重排时融合阶段 `selection=rrf_top_k`、重排阶段 `status=skipped/reason=rerank_disabled` 归为 `rrf_no_rerank_normal`；`rerank_model_failure_fallback` 只在重排阶段 `reason=rerank_fallback/rerank_fallback_top_k`、`detail.branch=rrf_fallback` 或 `status=failed` 时成立。**注意**：当前关闭重排分支仍会在 `kb_results.metadata` 写出真实的 `rerank_fallback=true`（代码路径实际输出，未手工修改），不能单独当作重排失败回退证据；Trace 顶层 `fallback_triggered/fallback_reason` 是 Agent 工具优先回退，也不属于重排路径。分类只依据 Trace 阶段字段。
- **结果摘要**：30/30 完成、归因有效 30/30、语义缓存命中 0；目标切片召回/上下文入围 9/15→15/15，答案正确 9/15→12/15（增量仅 Q2 0/3→3/3），平均耗时 9462.4→11537.5ms（+21.9%），无答案退化；Q3 数量矛盾两臂均 0/3 正确，Q4 目标切片 TOP_K=3 未入围（rank 6）但答案正确，TOP_K=6 入围后答案无变化（片段入围不等于答案改善）；Q2 TOP_K=6 回答正确但 2/3 轮引用错配（引用 [5] 指向阶段表 chunk 3，事实实际在 [4] chunk 1）。完整证据与剩余限制见 `.local/project-assistant/m3-04b/reports/m3-04b-full-report.{json,md}`、`.local/project-assistant/m3-04b/manual-review.json`、`.local/project-assistant/m3-04b/evidence/`、`.local/project-assistant/m3-04b/trace-dumps/` 与 `.local/project-assistant/m3-04b-controlled-pretest.md`。
- **UI 联动**：Q2/Q4 的 TOP_K=3 记录诊断 `top_k_truncation/rrf_top_k_truncation`；TOP_K=6 记录目标进入上下文后诊断为 `reached_context / partial final_context_evidence_missing`（诊断接口不持有最终上下文正文的既有边界，未放宽或伪造证据）；请求/响应 JSON 与截图在 `.local/project-assistant/m3-04b/ui-linkage/`。

### 14.1 评分口径更正（review-835f4dd，2026-12-28）

- **引用按最终编号来源解析**：`[n]` 必须先经该轮回答的 `end_event.sources` 中 `index=n` 映射到 `(document_id, chunk_index)`，再用同次 Trace 的 `kb_results`（或同版本重建切片）回连正文；不得按 `kb_results` 数组位置解释。30 轮检索顺序与最终编号顺序全部不同（`reordered_rounds=30/30`）。修正后 Q2 TOP_K=6 三轮主句引用的 `[5]` 均映射到切片 1，正文直接支持「一周真实随笔成文、最短路径、不依赖音视频」；原「2/3 引用错配」不成立。Q2 TOP_K=6 r3 另引 `[4]` 对应切片 5（V2.1 文风与定期草稿），不含首个里程碑短语，且回答把 V1/V2.1 能力混入首个里程碑描述，记为范围偏移（strict `partial`，不能给整段满分）。
- **Q4 目标切片按正文定位**：目标短语「个人记忆需独立归属、生命周期和清理索引」按重建切片正文只出现于切片 24；切片 22 是 P2a-01 至 P2a-03，不含目标短语。原因是长章节二次切分后，切片 22/23/24 共享 section 级来源行范围 `64–71`，旧采集器按行范围取首个匹配误选 22。Q4 目标切片在两臂六轮均为融合第 1 名、最终 `[1]`→切片 24；原「TOP_K=3 未入围、TOP_K=6 才入围」不成立，目标召回/上下文入围由 9/15 更正为 12/15（TOP_K=3）→ 15/15（TOP_K=6）。
- **更正后汇总（30 轮同一批原始证据）**：目标切片召回/上下文入围 12/15 → 15/15（+3，全部来自 Q4 目标更正）；至少一处引用支持目标短语 10/15 → 14/15（TOP_K=6 由 12 更正为 14，来自 Q2 两轮）；引用未知 0；原规则核心答案正确 9/15 → 12/15（保留可比性）；严格复核正确 9/15 → 11/15、部分 0 → 1（Q2 K=6 r3 范围偏移）、错误 6/15 → 3/15；平均耗时 9462.4 → 11537.5ms（+21.9%）不变。Q3 两臂六轮均错误（两臂 0/3 正确）：五次把八项写成「六项」，K=6 r3 仅编号六项并把用途/生成批次移到「此外」、混入 P2a-02 的「事件发生时间、有效期与确认时间」，属回答生成与字段归属问题。
- **Q4 UI 补充**：原 `ui-linkage/` 两条 Q4 记录（目标 22）只读保留；另以同一隔离 dev 库中原始两条 Q4 Trace 重新请求诊断接口（临时 dev 后端挂载当前源码，非原采集批次），目标改为切片 24，响应为 200、融合排名第 1、结论 `reached_context / partial final_context_evidence_missing`；记录与截图在 `.local/project-assistant/m3-04b/correction/ui-linkage-supplement/`，明确标注为重放而非原批次。
- **版本化工具与证据**：`backend/scripts/m3_04b_scoring.py`（评分 v2 纯函数：正文定位目标、最终编号来源解析、逐句引用支持）、`backend/scripts/reevaluate_m3_04b.py`（离线重评 30 轮）、`backend/scripts/run_m3_04b.py`（采集 v2，已接入同一口径）；更正报告 `.local/project-assistant/m3-04b/correction/reports/m3-04b-corrected-report.{json,md}`、逐轮人工严格复核 `.local/project-assistant/m3-04b/correction/manual-judgments-v2.json`；原始报告/人工确认/evidence/Trace 均未改写。

### 14.2 VIS-7C 对照导入契约（2026-12-29）

> 注：初版 `m3-04b-comparison-v1` 适配器存在六项证据/计划绑定缺陷（见 `review-bcb6e37`），已由 §14.5 的 `m3-04b-comparison-v2` 收紧；v1 转换的原归档文件只读保留，另存 `comparison-v2/` 下的 v2 重生成文件。

- **适配器**：`backend/scripts/convert_m3_04b_to_comparison.py`（`m3-04b-comparison-v1`，默认拒绝覆盖输出、输出不得指向输入）读取更正报告 + 两份原始 evidence + 30 份 Trace 转储，生成 `schema_version: 1` 结构化对照报告。
- **口径**：结果映射 `strict_label == correct => hit`，`partial/incorrect => miss`（partial 在 evidence 单列，不按 hit 计）；`effective_switches` 只取 Trace `retrieval_evidence.config` 中臂内一致且两侧键集相同的项（实际 24 项，唯一变化 `top_k` 3→6）；逐轮要求 `fusion.selection=rrf_top_k`、`rerank.status=skipped/reason=rerank_disabled`、存在 retrieval 证据（非缓存）、`kb_results` 属于固定文档；缺失/不一致写入 `config_conflicts/attribution_conflicts` 并由契约拒绝归因，不猜测、不手填。固定 `dataset`/`model`/`index`/`embedding_model` 取自原始运行环境并写入两侧 `actual_fixed_evidence`；`denominators` 与 `timings` 由逐轮记录计算。
- **验收结果**：`results` 15 个配对单元、两臂各 15 次、`denominators` 两侧均 15/15、`source_kind=real`、`fixedVerified=true`、`configComparable/resultsComparable/causalAttributionAllowed=true`；改善 2（Q2 r1/r2）、退化 0、持平 13；平均耗时 9462.4ms vs 11537.47ms（与更正报告一致）。前端回归 `comparisonReportM304b.spec.ts` 与适配器单元测试 3 项（脱敏合成夹具）通过。
- **限制**：5 题 × 3 轮是批次内配对描述，非 15 道独立题；VIS-7C 只读展示，不执行模型或修改配置。
### 14.3 生成质量整改（字段清单错计/遗漏/串项）与五题复跑（2026-12-29）

- **边界**：在评测口径更正（§14.1）与对照导入适配之后单独实施；不扩题集、不改默认 `TOP_K`（生产/代码默认仍为 3）、不改检索配置与参考答案宽严。版本化工具：`backend/src/services/field_list_verifier.py`（确定性五维核验）、`backend/scripts/run_field_list_regression.py`（冻结样本 LLM 回归运行器，运行前强制核对样本 SHA256）。
- **确定性五维核验**：分别核验①字段集合是否进入主清单（编号/项目符号/内联顿号列表，移入「此外」记 misplaced）、②主清单去重条目数、③声明总数（未要求总数时可不报，报则必须等于去重条数；支持中文数词）、④相邻条款污染（非否定出现，排除否定句）、⑤引用（`[n]` 经最终 `end_event.sources` 解析后须指向含目标清单句的来源，未知编号单列）。
- **冻结离线样本（改提示词之前冻结，SHA256 `b2867d041974337b8f1c68980dcbce3b7be00cba0f645106a4f6070a7548d855`，按 LF 规范化 UTF-8 字节计算，跨 Windows/Linux 一致）**：8 个跨领域样本（`backend/tests/fixtures/field_list_regression_samples.json`），清单长度取 3、4、5、7、9、11、12、15（刻意不含 6 与 8，逻辑不硬编码题号或八项）；每份上下文含目标段落与相邻字段段落交叉排列，来源 1 只含相邻字段、来源 2 含目标字段；共 80 个一次性物化的正反例（2 正 + 8 类反例 × 8），单元测试断言核验器 80/80 判定与冻结预期完全一致。
- **通用样本真实模型前后对照（LM Studio qwen3.5-4b，temperature=0.1、关思考、同一 KB_ANSWER_TEMPLATE、每样本 3 轮共 24 次）**：
  - 修正前（原模板）：通过 15/24（62.5%）；字段完整 22/24、声明总数一致 17/24、无相邻污染 24/24、引用有效 24/24；平均耗时 3949.7ms。
  - 修正后 v4（模板规则 10）：通过 **24/24（100%）**；四个分项均 **24/24**；平均耗时 3812.5ms。过程中 v2/v3 两版中间提示词的原始输出也全部保留在 `.local/project-assistant/field-list-gen/`（v2 24/24 但引入非清单题格式副作用，v3 21/24），未只挑最好一次隐藏迭代。
- **提示词修改（v4，`KB_ANSWER_TEMPLATE` 新增通用规则 10）**：仅字段/条目清单类问题按清单展开（非清单问题明确不改写成「最小字段」格式）；直接以第 1 条编号列表项开头、不写引导句也不在列表前报数；逐条列全该条款字段且不混入相邻条款/相邻阶段目标与下一阶段判据；仅在被问总数时于最后一行写「以上共 N 项」（数清后写）；每条字段与补充事实均标注来源编号。
- **真实五题双臂三轮复跑（同一固定 `8d8bf73` 快照 sha `be01d96c…`、同一 doc_id `27310f4e…` 与 65 片索引、同一合成实验账号；qwen3.5-4b + qwen3-embedding-0.6b；关重排开混合；每次调用前 FLUSHDB；除 `TOP_K` 外 Trace `retrieval_evidence.config` 与原批次逐项 0 差异；采集 commit `1cb9adc9…`）**：
  - **Q3 目标 6/6 达成**：`field_list_verifier` 五维全过（两臂各 3/3，原 0/3、0/3）；六次均为 8 条编号字段、每条 `[1]`、结尾「以上共 8 项 [1]」，声明 8 = 去重 8，零遗漏、零相邻污染，引用均指向切片 22（原 `declared_count_consistent` 0/3、1/3，`citation_valid` 1/3、2/3）。
  - **其他指标（更正后原批次 → 修正后 v4）**：目标召回/上下文两臂 12/15→15/15 不变（检索未变）；引用支持目标 K=3 12→12、K=6 14→15（全部 15/15 有引用且映射完整、未知引用 0）；原规则核心正确 K=3 9→12、K=6 12→15；平均耗时 K=3 9462.4→10247.07ms（+8.3%）、K=6 11537.47→10273.87ms（-10.9%）（样本仅 5 题×3 轮，耗时只作描述，不作结论）。
  - **严格人工复核（沿用 §14.1 同一 strict 标准，未放宽）**：K=3 正确 9→12、partial 0→0、incorrect 6→3（Q3 3 次错误消除，Q2 3 次因 TOP_K=3 未召回目标切片仍 incorrect）；K=6 正确 11→12、partial **1→3**、incorrect 3→0。**未达标项如实保留**：Q2 在 TOP_K=6 的 3 轮虽然主句与最短路径均由 `[5]`→切片 1 支持，但仍附加混入了切片 3/4/5 的相邻阶段目标与下一阶段判据（原 r3 已如此，v4 三轮均出现），严格标签由「2 正确 + 1 partial」变为「0 正确 + 3 partial」。因此「Q3 六次全过 + 严格满分口径下原正确题无新增退化」的联合验收**未完全通过**，失败记录保留、不调整判据。
- **产物路径**：原批次更正报告与原始证据不动；本次复跑原始 evidence 在 `.local/project-assistant/field-list-gen/evidence-v4/`、30 份 Trace 在 `trace-dumps-v4/`、严格判定 `manual-judgments-genfix-v4.json`、统一格式报告 `reports/genfix-v4-report.{json,md}`、五维核验 `automated-checks-v4.json` 与原批次 Q3 基线 `original-q3-field-verifier-baseline.json`、通用回归前后运行 JSON 均在 `.local/project-assistant/field-list-gen/`。

### 14.4 实验采集缓存隔离门禁（A0，review-bcb6e37，2026-12-29）

- **默认禁止清库**：`backend/scripts/run_m3_04b.py` 删除 `flush_dev_redis` 与 `_read_env_dev`，不再 `docker exec redis-dev redis-cli -a <密码> FLUSHDB`（不把密码放上命令行，不读取 `.env.dev` Redis 密码），也不再因缓存命中而反复清库重试。单元测试静态断言源码无 `FLUSHDB`/`redis-cli`。A0 合入前未运行任何真实模型采集。
- **缓存关闭由实验后端承担**：实验后端启动时设置 `SEMANTIC_CACHE_ENABLED=false`（代码中该开关同时使 `lookup_exact`、语义缓存 `lookup` 与写入全部跳过）并设置实验专属 `APP_INSTANCE_ID`；另建议将实验后端 `REDIS_HOST` 指向实验专用 Redis 实例（与个人试用/日常 dev 隔离）。采集器新增 `backend/scripts/experiment_cache_guard.py`：
  - 前置守卫 `assert_experiment_backend`：请求 `GET /health`（`/health` 新增非敏感字段 `semantic_cache_enabled` 与 `app_instance_id`），校验实例可达、`app_instance_id == --expected-instance-id` 且 `semantic_cache_enabled is False`，任一不满足在登录与提问前直接 `SystemExit`（0 次模型调用）。
  - 每次提问前再次实时调用前置守卫；提问后调用 `inspect_trace_cache_and_instance` 检查 Trace 中 `retrieval_evidence.config.SEMANTIC_CACHE_ENABLED is False`、新增 Trace 阶段 `runtime_observed`（记录后端运行时 `resolved_model_id`、`prompt_template_sha256`、`semantic_cache_enabled`、`app_instance_id`）与预期一致、`semantic_cache_hit` 不存在且正常执行了 `kb_retrieval` 与 `generate` 阶段。
  - 任一守卫失败：该 call 标记 `status=guard_rejected`、`calls_completed` 不计入并置 `aborted_by_guard=true` 终止本轮采集、返回退出码 2；普通网络/模型异常样本记 `failed` 且不计入 `calls_completed`。采集器支持 `--base-url` 与 `--expected-instance-id` 显式绑定实验后端。
- **验收**：`backend/tests/test_experiment_cache_guard.py` 覆盖静态无 FLUSHDB、前置健康检查拒绝（实例不符/缓存开启/HTTP 错误/超时/空实例号）、Trace 拒绝（缓存命中/配置未关/运行观测未关/实例不符/短路无检索生成）、缓存命中样本 `guard_rejected` 且 `calls_completed=0`、前置不符 0 次模型调用；另在 `A0_TEST_DISPOSABLE_REDIS=1` 下启动一次性 `redis:7.2-alpine`（tmpfs）写入无关哨兵键与模拟缓存键，跑守卫流程后 `DBSIZE` 与哨兵内容逐字不变、容器已销毁。证据 `.local/project-assistant/a0-cache-isolation/redis-sentinel-evidence.log`。

### 14.5 对照适配器严格证据绑定与切片歧义修复（A1，review-bcb6e37，2026-12-29）

- **适配器版本升级 `m3-04b-comparison-v2`**（`backend/scripts/convert_m3_04b_to_comparison.py`），修复 v1 六个反例全部得到真实归因允许的问题：
  - 计划分母只取两份原始 evidence 的 `rounds_planned` 与 `questions_spec`（校验两侧一致且 `planned_calls == 题目数 × rounds_planned`），绝不按剩余 `rows` 最大轮号推断；缺轮时保留原分母（如 `planned=15`），缺失单元以 `not_run` 呈现并写入 `round_conflicts/attribution_conflicts` 拒绝归因，`validate_comparison_report` 抛 `ConversionError`。
  - 逐计划单元三方绑定：`raw["calls"]` 中对应 `(question_id, round)` 的 `attempts[0].trace_id` 与 `ask.answer`、更正报告 `rows` 的 `trace_id`/`answer`/`answer_sha256`/`total_latency_ms`、Trace 的 `id`/`question`（须等于题目原文）/`final_answer`/`total_latency_ms` 全部逐一相符；全部行 `trace_id` 全局唯一，禁止复用。任一不符 `build` 抛 `ConversionError`。
  - 哈希绑定：CLI 先核对两份输入文件字节 SHA256 与 `corrected.inputs.raw_files[].sha256` 声明完全一致（不一致直接 `SystemExit` 且不写输出）；内存调用核对调用方传入 `raw_hashes` 等于传入字典 JSON 摘要或声明文件哈希；逐行核对 Trace 的 canonical JSON SHA256 等于 `corrected.inputs.trace_dumps_canonical_sha256[tid]`，防止跨批次混配。
  - 来源类型与模型注册表：原始 evidence 带 `synthetic=True` 或 `source_kind` 非 `real` 时，输出 `source_kind` 为 `mixed`/`synthetic`、`synthetic=true`、`source` 按侧如实填写，写入 `attribution_conflicts` 与 `fixed_conflicts`，前端 `sourceKind != real` 且 `fixedVerified=false`；`model_registry_sha256` 跨臂缺失或不一致直接拒绝。
  - 两侧 `actual_fixed_evidence` 与 `baseline/variant.fixed` 分别由各自原始环境构造，不再统一复制 `base_env`；固定环境（含 `embedding_dimension`、`kb_id`、`model_registry_sha256`）跨臂冲突写入 `fixed_conflicts`。
  - 运行时模型与模板：Trace 含 `runtime_observed`（A0 新增）时核验臂内与跨臂 `resolved_model_id`、`prompt_template_sha256` 唯一一致，不一致写入冲突并拒绝归因；旧批次 Trace 无 `runtime_observed` 时，`conversion_metadata.observed_runtime` 如实标 `status="unknown"`/`partial_observed` 及对应字段 `unknown`（正常归档保留展示与固定项核验，独立观测项不冒充已验证）。
  - 采集器环境声明与观测分离：`run_m3_04b.py` 保留 `environment` 声明字段并加 `environment_declaration_note`，新增 `observed_environment`（由已完成且通过守卫的 Trace `effective_config` 与 `runtime_observed` 聚合，不写死模型名/维度），适配器存在该字段时交叉核对观测 `TOP_K` 与缓存关闭标志。
- **切片正文/版本歧义**（`backend/scripts/m3_04b_scoring.py` `resolve_final_sources`）：同一 `(document_id, chunk_index)` 在 `kb_results` 中多条记录按正文去重计数；正文 >1 种返回 `status="ambiguous"`、`reason="conflicting_chunk_texts"`、`contains_target_phrase=None`，`document_version` >1 种返回 `conflicting_document_versions`，顶层映射 `status="ambiguous_sources"`，`resolve_citations` 判 unknown 且 `target_phrase_supported=None`（不按数组顺序取后者、不给出相反支持结论）。完全相同的重复正文去重后正常解析。
- **验收**：后端 `test_m3_04b_comparison_adapter.py` 重写为富自洽夹具（2 题 × 3 轮 × 2 臂），含干净通过（含三种哈希传法）、六个复核反例逐一回归（缺轮断言分母保留 6）、其他篡改（回答、问题文本、canonical 哈希、错误 raw_hash、跨臂观测模型不同）、CLI 文件字节哈希门禁与篡改不写输出，以及同键正文冲突顺序互换/同文去重/版本冲突测试；前端新增 `comparisonReportM304bV2.spec.ts` 与由 Python 适配器实际生成的夹具 `m3-04b-comparison-v2.json`（117KB，脱敏），验证干净 v2 导入归因 true、四种非干净适配器输出均拒绝归因（缺轮 `counts.planned=6`）及前端冲突字段纵深防御。原批与 v4 两份真实归档经 v2 重生成到各自 `comparison-v2/` 目录，前端导入结果分别为 `[true,true,15,2,0,13]` 与 `[true,true,15,0,0,15]`；v1 归档文件未改写。

### 14.6 字段与跨阶段核验器强化及原批/v4 离线双评（A2，review-bcb6e37，2026-12-29）

- **默认 profile 修正（review-bcb6e37-replay.py 兼容后续 PR）**：`verify_field_list_answer` 默认 `profile` 由 `"v1"` 切为 `"v2"`（`count_requested` 默认 `False` 即未要求总数时可不报；逐项引用与额外字段核验默认生效），保留 `profile="v1"` 显式旧行为供 v1 冻结测试调用。原回放脚本未传 `profile` 的 5 个字段反例现默认全部返回 `passed=False`。

- **先冻结后实现（历史可查证）**：独立首个提交 `99d4881` 只新增 v2 冻结集与完整性哈希测试，早于任何核验器代码改动。冻结文件 `backend/tests/fixtures/field_list_and_scope_regression_v2.json` + `.manifest.json` 记录 SHA256（按 LF 规范化 UTF-8 字节计算）。初始冻结哈希 `d038e167…`；首次实现测试发现生成脚本自身给 4 个 `pos-negated-adjacent` 正例标了 `count_requested=True` 但模板漏拼总数行，被核验器按「要求总数时漏报失败」正确拦截。仅给这 4 个正例补齐本应有的匹配总数行（`expected_pass`、全部期望问题码与判据一字未动，核验器未因此放宽），最终冻结哈希为 `7a882927e624ce6aacc45e69fe96b55a7c4ac535d4af3ea258ab451b760bda3d`（旧哈希记录在 manifest `authoring_fix_note` 中可审计）。v1 80 例冻结文件与测试完全未动。
- **字段核验 v2（`field_list_verifier.py` 新增 `profile="v2"`，默认 `profile="v1"` 保持旧行为）**：独立计算并核验①字段正名匹配与否定变形（`非丙`/`不是丙` 不计入该字段命中，单列 `field_negated_or_distorted` 与 `field_set_incomplete`）②额外字段（主清单中不含目标字段正名的条目或超目标集合条数 → `extra_fields_present`）③实际去重条数与目标集合条数 `expected_total` 相等（`actual_count_mismatch`）④声明一致性（补 `共计 N 项` 解析；`count_requested=True` 时漏报 → `declared_count_missing`，未要求时可不报）⑤引用拆分为逐项引用 `per_item_citation_ok`（每条引用来源正文必须包含该条目标字段；部分条目引到无关来源报 `per_item_citation_unsupported`、漏引报 `per_item_citation_missing`）与整段引用 `overall_citation_hit`（至少一次引用指向含目标条款的来源）——两者独立呈现，可同时出现「整段命中 True、逐项不通过 False」。`run_field_list_regression.py` 现在真正把样本的 `count_requested` 传入核验器（`--profile` 默认 `v2`）。
- **通用跨阶段与日期范围核验（`scope_boundary_verifier.py`）**：不读题号、不硬编码切片号或字段名；输入目标切片集合（按目标事实短语唯一定位）、该轮 `end_event.sources` 最终编号→切片映射与切片正文。三条规则：
  1. `cross_stage_source_contamination`：实质陈述句/列表项的引用全部指向非目标切片且非纯汇总行（记录所引切片携带的阶段/任务编号标签，排除问题与目标切片已有标签）；
  2. `uncited_foreign_stage_mention`：无引用陈述行出现提问未提及、非目标切片的版本/任务编号；
  3. `date_role_distortion`（日期出处 + 角色双重核对）：句子里的日期在所引来源正文中不存在支持该角色的表述——所引来源根本没有该日期，或来源是「d：…已提交」历史完成记录而句子写成「d 前提交/截止」计划窗口（或反向把「d 前提交」计划窗口写成「已提交」），分别记录来源原文短句。
- **离线双评工具与结果**（`backend/scripts/dual_evaluate_m3_04b.py`；产物 `.local/project-assistant/a2-dual-eval/m3-04b-dual-eval.{json,md}`；历史原标签 `original_strict_label`、flags、rule 标签与原始文件全部只读未改，新增独立 `field_v2`、`scope_v3`、`rescore_v3_label` 列；字段核验只对文本为字段列举题的问题启用，范围核验对全部 60 行同一函数同一规则）：
  - **Q3 字段核验**：原批 0/6 通过（K3 0/3、K6 0/3），v4 6/6 通过——与人工复核结论一致。
  - **Q2 K6**：原批范围通过 2/3（r1/r2 仅引 `[5]`→切片 1，复标保持 2 正确；r3 混入相邻阶段 1 项 partial）；v4 范围通过 0/3（三轮均附相邻阶段陈述，复标 3 partial）。与历史人工严格标签在 Q2 上完全一致。
  - **Q5 K6（统一范围规则下两批均检出）**：原批与 v4 均为 3/3 跨阶段范围失败（额外项引 `[4]`→切片 62，外国阶段标签 `P1-00/P1-01`）；其中 **v4 三次另全部命中 `date_role_distortion`**（把切片 62 的 `2026-12-28：…已提交` 改写成 `2026-12-28 前提交` 的完成条件），原批因写「截至…已提交」与来源完成态角色一致，日期问题为 0 而仍因跨阶段引用失败。复标后原批 Q5 K6 0 正确、v4 Q5 K6 0 正确（原历史标签未动）。
  - **总表（原 strict 正确/部分/错误 → 复标 v3 正确/部分/错误）**：原批 K3 9/0/6 → 3/6/6，K6 11/1/3 → 6/6/3（范围规则对全部单元同样生效，也会标出原批 Q4/Q5 K3 历史上未被扣分的跨小节补充句，因此复标差异大于复核单列的 Q5 敏感性分析）；v4 K3 12/0/3 → 12/0/3，K6 12/3/0 → 9/6/0。复核单列的敏感性基准（仅剔除 Q5 K6 三次满分时 K6 原批 8/15、v4 9/15）与本报告全量通用范围规则是不同口径，二者并列说明、不混为一个正式分数。
- **测试**：`test_field_and_scope_v2.py`（45 个冻结字段案例、8 个冻结范围案例逐预期断言、复核 5 条原字符串回放全失败、日期双向反转补充单测、v1/v2 默认兼容、双评保留原列测试）+ 既有 `test_field_list_verifier.py`（v1 12 项）+ 冻结完整性测试，本地 20 项全部通过（退出码 0）；`run_field_list_regression.py` 语法与哈希校验通过。A2 本 PR 只做离线双评，未运行任何真实模型采集；A3 在 A0/A2 合并后再改分类提示并受控复跑。

## 15. P1-03 B2 隔离试用准备与合成验收（`review-bcb6e37` B 线，2026-12-29）

- **A0/A1/A2 合入后的官方回放复核**：在 `3aa2d37`（A0 #117、A1 #119、A2 #120 合入后）运行 `.local/project-assistant/review-bcb6e37-replay.py`，退出码 0：六个对照反例（清空 `calls`、合成对照臂、`model_registry_sha256` 不符、复用 Trace ID、删第 3 轮使计划变 10/10、原批 evidence 配 v4 更正报告）全部被 `build` 拒绝（`rejected`）；切片同键冲突正文两种顺序均返回 `ambiguous_sources` / `conflicting_chunk_texts`；干净原批与 v4 仍正常展示（`[true,true,15,2,0,13]`、`[true,true,15,0,0,15]`）。
- **回放脚本字段反例默认 profile 差异披露**：该脚本 5 个字段反例调用 `verify_field_list_answer` 时未传 `profile`，A2 合并初版默认 `profile="v1"` 导致其中 4 例打印 `True`（v2 显式调用 5/5 全 `False`）。已另立独立后续 PR 将默认 `profile` 切为 `"v2"`（保留 `profile="v1"` 显式兼容）并补「不传 profile/expected_total 的原样复核调用全部 False」回归测试。
- **B2 隔离环境**：`docker-compose.trial.yml`（`rag-trial`）+ `scripts/start-trial.sh`/`stop-trial.sh`。实测启动后 `/health` 返回 `{"status":"healthy","semantic_cache_enabled":false,"app_instance_id":"trial-notes-..."}`，独立 PG/Redis/Milvus 初始化与随笔建表成功（证据 `.local/project-assistant/p1-03-b2/trial-stack-start.log`、`trial-health.json`）。合成验收结束后 `rag-trial` 容器与数据卷已全部销毁，`rag-dev`/`rag-prod` 未受影响。
- **B2 真实前后端合成验收结果**：`PN_TRIAL_LIVE=1 pnpm exec playwright test --config=playwright.trial.config.ts` 连续两轮 5/5 通过（16.5s 与 19.3s），覆盖跨时区单日归属、标签筛选、真实 UI 软删除、排除/恢复、脏预览禁导出、预览与选集 JSON/Markdown 逐项及 `selection_sha256` 一致、整库 `library` 与选集区分、同 SPA 退出/登录切账号与越权 404、390 移动模拟焦点/Esc/≥44px 按钮/模拟 `visualViewport` resize、真实保存耗时自动统计与脱敏 CSV 导出。全程关闭截图/视频/trace 归档，无任何笔记截图、正文或导出文件提交 Git。
- **手机软键盘边界**：本轮为 Chromium 视口/触摸/视觉视口事件模拟验收，不等同于真机原生输入法软键盘实测；真机软键盘表现由本人 7 天试用期间自愿观察并以 `keyboard_focus` 原因代码或脱敏备注反馈。
- **状态声明**：P1-03 **试用准备已就绪可优先交付本人开始 7 天试用**；截至本提交**尚未发生本人 7 天真实试用数据**，仓库内七天表格为空白模板。

## 16. A3 按问题类型提示规则与五题双臂三轮复跑（`review-bcb6e37` A3，2026-12-29）

- **按问题类型通用规则画像**（`backend/src/services/pipeline/question_rule_policy.py`，纯文本特征分类、无题号/无固定字段名）：四类 `field_list` / `general` / `goal_single` / `entity_acceptance`。`field_list` 与 `general` 提示与 v4 **逐字节相同**（保护 Q1/Q3/Q4 不退化）；`goal_single`（问里程碑/目标是什么）与 `entity_acceptance`（问某编号对象验收要点）仅替换第 10 条规则子串。`KB_ANSWER_TEMPLATE` 常量不变，故 `prompt_template_sha256` 在 30 条 Trace 间全相同（已验证 distinct=1）；实际画像以 `question_rule_profile` 写入 `runtime_observed` detail（30 条分布 `field_list=6 / general=12 / goal_single=6 / entity_acceptance=6`）。
- **A0 隔离采集执行与试跑透明披露**（A0 #117、A1 #119、A2 #120、默认 v2 #122 均已合入后才跑真实采集）：
  - 环境：独立实验 Redis 容器 `redis-a3-exp`（`127.0.0.1:6390`，无密码、仅绑回环、无持久化，采集期间未执行任何 FLUSHDB，采集结束连同容器销毁）；实验后端 `127.0.0.1:8011` 设 `SEMANTIC_CACHE_ENABLED=false` 与专属 `APP_INSTANCE_ID`，数据读写复用已冻结快照所在的 dev PG/Milvus 数据卷（快照 SHA256 `be01d96c…`、doc_id `27310f4e…`、65 切片与历史完全一致）；`redis-dev` 与 `backend-dev` 全程未启动，个人试用环境早已销毁。模型为 LM Studio `qwen3.5-4b`、Embedding `text-embedding-qwen3-embedding-0.6b`，注册表哈希 `54fff238…` 与 v4 相同。
  - 试跑与失败保留：① `field-list-gen-v5`（30/30）Q2 K6 三次纯目标句达 3/3 正确、Q3 六次 field_v2 通过，但 Q5 三次末尾多了一段「注：P1-02…设计待复核…[4]」引自切片 62（P1-00 行）的跨对象状态归属内容，K3 r3 注里也提到 `P1-00`；据此收紧 `entity_acceptance` 输出边界（禁止附注段、禁止把其他行设计状态安在所问对象头上、只引用直接写验收条款的来源）。② `field-list-gen-v6` K6 首试因默认 `CHAT_RATE_LIMIT_PER_MINUTE=10` 触发 2 次 HTTP 429 及 1 次 SSE 结束即刻查 Trace 未落盘的 `no trace returned`，仅 `12/15` 完成、采集器返回退出码 2（A0 失败计数规则如实生效）。之后在**实验进程内**设 `QUOTA_ENFORCEMENT_ENABLED=false`（仅独立实验后端进程跳过 HTTP 配额，不改 dev/prod 配置）并给 `_latest_trace` 加纯 GET `/api/traces/` 最长 20s 落盘可见性轮询（绝不重发模型提问，有单测）。v5、v6 档案原样保留在 `.local` 未删改。
- **最终匹配批次 `field-list-gen-a3-final`**（后端提交 `a62fdf4de683fb60f786ebf46ac9058bb888630c`，`TOP_K` 臂间仅由实验后端环境变量 3→6 切换，实例号同为 `m3-a3-exp-final`）：K3 `15/15`、K6 `15/15` 完成，两次采集退出码均 0，30 条 Trace 全部通过 A0 `inspect_trace_cache_and_instance` 守卫（无缓存命中、缓存开关全 False、实例号一致）。
  - **原 rule 标签保留**：`original_rule` 逐行保存采集器 `answer_eval` 原标签（A3 原 rule correct：K3 12、K6 15）。`strict_eval` 另存按 v4 同一判据逐行人工复标（`manual-judgments.json` 含 criteria 与每条 rationale），并通过 `dual_evaluate_m3_04b.evaluate_archive` 并列输出 `rescore_v3`（`field_v2` + `scope_v3`）与 `scope_v3` 明细；历史原批与 v4 报告文件与原始标签未做任何改写。
  - **逐题结果（人工 strict 正确/部分/错误 → `rescore_v3` 正确/部分/错误）**：
    - Q1：K3 3/0/0 → 3/0/0（v4 3/0/0）；K6 3/0/0 → 3/0/0（v4 3/0/0）。
    - Q2：K3 0/0/3 → 0/0/3（与 v4 相同，目标切片 1 未进入 TOP_K=3，保留检索未命中失败）；**K6 3/0/0 → 3/0/0**（v4 0/3/0，原批 2/1/0）。
    - Q3：K3 3/0/0 → 3/0/0，`field_v2` 3/3；K6 3/0/0 → 3/0/0，`field_v2` 3/3（合计 **6/6 字段核验通过**）。
    - Q4：K3 3/0/0 → 3/0/0（v4 3/0/0）；K6 3/0/0 → 3/0/0（v4 3/0/0）。
    - Q5：K3 **3/0/0 → 3/0/0**（`scope_v3` 3/3、`foreign_stage_labels=[]`、`date_issues=0`）；K6 **3/0/0 → 3/0/0**（`scope_v3` 3/3、`foreign_stage_labels=[]`、`date_issues=0`）。对照 v4 K6 `rescore_v3` 0/3/0 且 3 次日期角色反转，原批 Q5 `rescore_v3` 也均含 P1-00/P1-01 外部标签。
    - 合计：K3 人工 strict **12/0/3**（原批 9/0/6，v4 12/0/3），`rescore_v3` **12/0/3**；K6 人工 strict **15/0/0**（原批 11/1/3，v4 12/3/0），`rescore_v3` **15/0/0**。
  - **A3 既定目标核对**：Q3 六次通过 **达标**；Q2 K6 恢复至少原批完整正确水平 **达标（3/3 > 原批 2/3）**；Q5 不再混用 P1-00 **达标（K3/K6 各 3 次零 P1-00、零外部标签、零日期问题）**；其余正确题无新增退化 **达标（Q1/Q4 两臂全 3/3，Q5 K3 亦干净通过）**。唯一保留失败为 **Q2 K3 0/3 incorrect**（TOP_K=3 检索未召回目标切片 1，与原批/v4 相同，未调宽判据）。
  - **A1 对照与前端核验**：用官方适配器 CLI 生成 `comparison-v2/m3-04b-comparison.json` 且 `validate_comparison_report` 通过（exit=0）：`source_kind="real"`、`changed_switches=["top_k"]`、分母 15/15、平均耗时 K3 `8204.67 ms` / K6 `7370.87 ms`、Trace `runtime_observed` 观测模型与模板跨臂一致；前端 `buildComparisonReport` 导入视图 **`[true,true,15,3,0,12]`**（允许真实归因、固定项核验通过、3 次改善均来自 Q2 K6 incorrect→correct、0 退化）。
- **A1/A2 官方回放脚本复核**：在 main `7493a6f`（#122 默认 v2 合入后）原样运行 `.local/project-assistant/review-bcb6e37-replay.py`（退出码 0）：6 个对照反例全部 `rejected`、5 个字段反例默认调用全部返回 `passed=False`、同键冲突正文两种顺序均 `ambiguous_sources`（证据 `.local/project-assistant/replay-after-122.log`）。
- **核验器观察局限披露（不回调已合并判据）**：A2 `scope_boundary_verifier` 在 v5 试跑中未把「注：P1-02 目前处于设计待复核…[4]」判为失败（该句含目标标签 `P1-02`，日期角色也与切片 62「已提交」一致，但其引用切片 62 实为 P1-00 状态行且误归属到 P1-02）。该跨对象状态误归属在最终批次已由提示约束消除（A3 批 `scope_v3` 亦 6/6 通过），但核验器对此类「含目标标签但内容来自异对象来源」句子的敏感性仍可作为后续复核观察项，A3 未修改 `scope_boundary_verifier.py` 判据。
- **产物位置与边界**：A3 全部原始 evidence、Trace 转储、更正报告、`manual-judgments.json`、comparison-v2、三批双评 JSON 与汇总 `A3-SUMMARY.md` 位于 `.local/project-assistant/field-list-gen-a3-final/`（未跟踪本地目录，未提交私人/无关导出到 Git）。默认 `TOP_K=3` 未改，未扩题；M3 扩题、正式归因结论、VIS-11A、P2+、M4/M5、语音与数字人仍保持冻结，待本轮独立复核决定是否放行。

## 17. A0a 写入前置实例与缓存守卫（review-40f2312 A0a，2026-12-29）

- **问题**：\`run_m3_04b.py\` 的 \`--bootstrap\` 在 \`_collect\` 守卫之外执行，可先于实例/缓存核验创建账号、登录、建 KB、删除失败文档与上传文档；\`_collect\` 的前置核验文案与 \`_bootstrap\` 各自为政。
- **整改**：新增统一入口守卫 \`_preflight_guard(expected_instance_id, action_label)\`（纯 GET \`/health\`，复用 \`assert_experiment_backend\`，校验非空实例号、实例精确相等、\`semantic_cache_enabled is False\`，不连接也不清空 Redis）。\`_bootstrap(expected_instance_id)\` 第一行、\`_collect(args)\` 在登录与创建 \`out_dir\` 之前均调用该守卫；任一失败（空实例号、实例不符、缺实例字段、缓存未证明关闭、health 非 200/不可达）直接 \`SystemExit\`，保证**零业务写入、零 \`state.json\` 写入、零输出目录创建**。守卫通过后 \`_bootstrap\` 把 \`experiment_preflight\` 与 \`expected_instance_id\` 写入 \`state.json\` 供审计。
- **测试**：新增 \`backend/tests/test_pre_write_instance_guard.py\` 覆盖四类坏 health 响应下 bootstrap 零业务写入、空实例号零写入、CLI \`--bootstrap\` 与 \`_collect\` 未传实例号/缓存未关零写入、守卫通过后正常写入并记录 \`experiment_preflight\`。本 PR 未运行任何真实模型采集。

## 18. A1a 有效提示模板哈希与逐轮运行观测绑定（review-40f2312 A1a，2026-12-29）

- **实际生效模板哈希与 profile 同源记录**：\`question_rule_policy.build_kb_answer_template(question)\` 在 \`.format\` 填入 \`history/context/question\` **之前**完成第 10 条规则替换并返回 \`(effective_template, profile)\`；\`generation_stages\` 单次调用 \`build_kb_answer_prompt_with_meta\` 渲染 prompt 后，直接把该次返回的 \`question_rule_profile\` 与生效模板原文 SHA-256 传给 \`_record_runtime_observation\`（不再调用 \`classify_question_rule_profile\` 二次分类）。\`runtime_observed\` detail 字段：
  - \`prompt_template_sha256\`：基础 \`KB_ANSWER_TEMPLATE\` 常量 SHA-256（保留以兼容采集器外层常量一致性聚合）；
  - \`effective_prompt_template_sha256\`：替换规则后、填入占位符前模板的 SHA-256（同题应一致，不同题可不同）；
  - \`question_rule_profile\`：本次生成实际使用的画像；\`resolved_model_id\`、\`semantic_cache_enabled\`、\`app_instance_id\` 同前。
- **对照适配器逐轮绑定与观测分级**（\`convert_m3_04b_to_comparison.py\`）：
  - 按计划网格逐轮取原始 \`calls[].attempts[]\` 中与 \`trace_id\` 对应的 \`attempt.runtime_observed\` 与 Trace 的 \`runtime_observed\` detail，核对核心五元组（\`resolved_model_id\`、\`prompt_template_sha256\`、\`question_rule_profile\`、\`semantic_cache_enabled\`、\`app_instance_id\`）与 \`effective_prompt_template_sha256\`（任一侧出现该字段即要求两侧齐全）。任一字段两侧值不等 → 记入 \`attribution_conflicts\`（\`validate_comparison_report\` 抛错拒绝，前端亦拒绝归因）。
  - 跨批次/同题一致性：模型与基础模板仍全局唯一；\`app_instance_id\` 全局唯一；\`semantic_cache_enabled\` 观测必须全为 \`False\`；**同一 \`question_id\` 跨两臂跨轮的 \`question_rule_profile\` 与 \`effective_prompt_template_sha256\` 必须各自唯一**（即使同时篡改 Trace 与原始 attempt 也拦截），**不同题目允许不同画像与不同生效模板哈希**。
  - **缺观测分级**：某单元 Trace 缺 \`runtime_observed\` 或核心观测字段缺失（如历史原批/v4 无该阶段）时不计入硬冲突（\`attribution_conflicts\` 不追加，\`validate_comparison_report\` 不抛错），报告写入 \`incomparable_reason\` 非空列表 → 前端 \`buildComparisonReport\` 正常返回历史视图（可看结果），但因 \`reportBlocked\` 使 \`realExperimentAttributionAllowed=false\`（不允许真实归因）。已生成的旧对照报告原样保留（历史报告直导不代替重新生成核验）。
- **复核脚本 \`review-40f2312/a3.py\` 在 A1a 代码上的原样运行结果**：\`clean [true,true,15,3,0,12]\`（A3 归档本身观测完整且逐轮匹配，仍通过）、\`rule_changed rejected ...\`、\`instance_changed rejected ...\`、\`runtime_missing [false,true,15,3,0,12]\`（允许历史查看，真实归因 false）。三个新反例均被关闭。
- 本 PR 未运行任何真实模型采集，未改默认 TOP_K=3 与提示规则内容本身。

## 19. P1-03 B1 七天自记与试用启停可靠性整改（review-40f2312 B1，2026-12-29）

- **自记四项修复**（\`trialJournal.ts\` + \`PersonalNoteMaterialPanel.vue\` + \`PersonalNotesView.vue\`）：
  - 跨午夜：\`todayKey\` 改为 ref 并在窗口 focus/恢复可见/30s 定时/打开面板/保存/导出时刷新本地日；非保存触发的跨日刷新重置当日输入避免覆盖昨日，保存时更新归属日但保留当前输入。复核 \`journal.ps1\` 原样重跑：\`day0 ... 2026-12-28\` → \`day1 ... 已保存在本机浏览器 localStorage（2026-12-29）...\`，日期归属修复。
  - 存储失败不谎报：\`persistJournal\` 以写后读回校验返回布尔值，调用返回 \`{ journal, persisted }\`；\`setItem\` 抛错时面板 \`trial-status\` 显示「本机存储写入失败…未持久化」且不显示成功文案，输入保留，内存镜像可导出（刷新可能丢失内存未落盘自记），随笔正文保存不阻断。同一 \`journal.ps1\` 的 storage fault 步骤输出：\`本机存储写入失败（2026-12-29）：记录暂未持久化...\`（修复前显示已保存成功）。
  - 迟到保存归属：\`performSave\` 在发起时固定 \`authSnap.scope\`、发起 \`localDateKey()\` 与 \`openToSaveMs\`，\`finally\` 写入发起账号 key 与发起日期（不再用响应结束的 \`authScope.value\`）。单测覆盖「A 发起→切 B 且跨午夜→A 的迟到响应只记入 A 的 12-28，不进 B 也不进 12-29」。
  - 两类耗时与默认去备注：分开统计保存请求耗时（\`durationsMs\` / \`avg_save_request_ms\`）与打开至保存耗时（\`openToSaveDurationsMs\` / \`avg_open_to_save_ms\`，从新建草稿或载入编辑会话到点击保存计时）；CSV/JSON 默认导出均不含 \`note\`（手动备注未经自动脱敏），仅勾选 \`trial-include-note\` 才纳入。
- **启停脚本与真实保留卷演练**：
  - \`start-trial.sh\` 改为 \`$PY_BIN\` 解析 \`/health\` JSON，同时核验 \`status=healthy\`、\`app_instance_id\` 精确匹配与 \`semantic_cache_enabled is False\`。\`stop-trial.sh\` 在命令行为空或不含 \`uvicorn\`/\`vite.js\` 时跳过终止（修掉旧版空 cmdline 落入 kill 分支的问题），支持 source 做单元测试（\`backend/tests/test_trial_scripts_safety.py\` 3 项通过）。
  - **演练中抓到并已修复的真实 Windows 进程停止缺陷**：首版 \`start-trial.sh\` 把 MSYS 伪 PID（如 5164）写入 pidfile，而 Windows 原生 uvicorn/vite 监听进程 PID 不同（25004/12844），\`stop-trial.sh\` 虽打印已停止但 \`taskkill\` 对伪 PID 无效（且被 \`|| true\` 吞掉返回码），导致停止后 8012/5210 仍在监听（演练第一轮按预设端口释放断言直接失败拦截）。修复为：\`start-trial.sh\` 在 MINGW/MSYS/CYGWIN 下从 \`/proc/<pid>/winpid\` 读取并写入真实 Windows PID；\`stop-trial.sh\` 在 Windows 下用 \`tasklist\` 判存活、Win32_Process 读命令行、检查 \`taskkill\` 返回码并在非零时打 WARN。
  - 修复后完整保留卷演练（脚本退出码 0，证据 \`.local/project-assistant/p1-03-b1/stop-restart-readback-drill.log\`）：启动 \`rag-trial\`（实例 \`trial-notes-c1143a16\`）→ 注册合成账号并写入标记笔记 → 普通 \`stop-trial.sh\`（不加 \`--reset-volumes\`）→ 8012 与 5210 端口均释放、5 个 \`rag-trial-*\` 卷全部保留 → 再次 \`start-trial.sh\` → 实例号完全一致且 \`semantic_cache_enabled=false\` → 原笔记正文 \`body_match: true\` 读回 → 在重启后的同一环境跑真实 Playwright E2E **6/6 通过（20.0s）**。演练结束后合成数据卷与 \`.env.trial\` 已全部销毁，本人真实试用仍从全新空库开始，无私人数据参与演练。

## 20. A1b 版本化严格观测契约与四类反例（review-ea42911 A1b，2026-12-29）

- **契约版本化**：`backend/scripts/convert_m3_04b_to_comparison.py` 升级为 `m3-04b-comparison-v3`；新批次默认使用 `contract_mode="strict"`、契约标识 `m3-04b-strict-observation-contract-v3`（输出 `contract_version`、`view_mode="strict"`、`conversion_metadata/conversion_contract` 同步记录）。旧 A3 证据仅通过显式 `contract_mode="history_view"`（CLI `--contract-mode history_view`）查看：`view_mode="historical_view"`、`is_clean_real` 恒为 `false`、`incomparable_reason` 写明仅允许历史查看、禁止真实归因；`validate_comparison_report` 对严格契约的干净声明与历史模式的非干净声明做双向防御校验。
- **逐单元完整生效模板摘要**：strict 模式下每个计划单元要求 raw attempt 与 Trace `runtime_observed` 两侧 `effective_prompt_template_sha256` 均为完整 64 位小写十六进制（`^[0-9a-f]{64}$`）；空串/缺字段/短哈希/大写等格式非法一律记入 `incomparable_reason`（严格契约证据不足，报告可看、`validate` 通过、`is_clean_real=false`、前端 `realExperimentAttributionAllowed=false`）；两侧不一致计入 `attribution_conflicts`（`validate` 拒绝落盘/拒绝）。不再以整批是否出现该字段推断是否必填。
- **登记实例、预检结果与运行实例一致**：strict 模式核验 `environment.expected_instance_id`、`cache_policy.expected_instance_id`、`cache_policy.preflight_health.app_instance_id`/`semantic_cache_enabled`、每轮 `attempts[].guard_preflight.app_instance_id`/`semantic_cache_enabled` 与 Trace/raw 实际观测 `app_instance_id`、`semantic_cache_enabled=false` 一致；字段缺失（证据缺口）→ 可看不可归因，实例不一致/缓存未证明关闭/两侧登记不一致 → `attribution_conflicts` 拒绝。
- **冻结注册表实际路由与模型身份映射**：按 `environment.model_registry_sha256` 校验冻结注册表字节（默认读取 `environment.model_registry_file` 指向文件或仓库 `backend/configs/model_registry.dev-lmstudio.json`，可用 `--model-registry` / `model_registry=` 显式传入）；把 Trace 实际观测的应用内 ID `resolved_model_id`（如 `qwen35-4b`）经 `models[].model` 解析为上游模型名（如 `qwen3.5-4b`）再与 `environment.model` 比较，并解析 `routes.answer` / `routes.answer_direct` 主路由核对运行 ID 就是冻结的回答路由主模型；注册表不可读/缺路由 → 证据缺口（可看不可归因）；注册表哈希不符、运行 ID 不在注册表、只能字面相等（运行 ID 直接写成上游名或登记 model 写成应用内 ID）、映射模型或路由不符 → 冲突拒绝（`validate` 失败，CLI 先核验后落盘不写输出）。
- **测试**：新增 `backend/tests/test_a1b_strict_observation_contract.py`（覆盖四类反例、短哈希、uppercase、raw/Trace 生效哈希冲突、预检缺失/不一致、guard_preflight 缺失/不一致、登记字段缺失、注册表哈希冲突/不可读、历史查看模式、validate 被篡改报告防御、CLI `--contract-mode`/`--model-registry` 先核验不落盘）；`test_m3_04b_comparison_adapter.py` 夹具升级为冻结注册表真实哈希 + `expected_instance_id` + `cache_policy.preflight_health` + `guard_preflight`，原六个反例与 `test_a1a_observation_binding.py` 回归全部通过。用真实前端 `buildComparisonReport` 逐项复核：干净 strict 报告 `[true,true]`；整批缺失/空哈希/预检缺失/guard 缺失 `[false,true]`（可看但禁止归因）；登记实例不一致、运行 ID 无映射/字面比较、映射模型或路由不符均被 `validate` 拒绝（前端亦 `[false,true]`）。
- **旧 A3 归档只读重放**（不修改 `.local/project-assistant/field-list-gen-a3-final/` 原文件，仅输出到临时目录）：strict 模式 `validate` 通过、分母 15/15、`is_clean_real=false`、`incomparable_reason` 列出 30 个单元缺生效模板哈希、注册表映射 `qwen35-4b → qwen3.5-4b`（`mapped`）；`history_view` 模式 `validate` 通过、`view_mode=historical_view`、`is_clean_real=false`；两种模式经真实前端均为 `realExperimentAttributionAllowed=false`。旧 v2 归档 JSON 未改写。
- **边界**：本 PR 未运行任何真实模型采集，未修改默认 `TOP_K=3`、未改 #128 冻结预登记原件与评分依据、未发布正式因果结论，未启动 VIS-11A、P2+、M4/M5、语音与数字人。

