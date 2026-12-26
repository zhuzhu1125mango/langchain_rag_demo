# 知澜 · 检索失败诊断设计（M3-01 起步）

> 状态：M3-01 专项设计与追踪能力盘点完成；M3-01a 纯模块与 M3-01b 请求级检索证据采集（管线/Milvus/KB 检索/回填/门禁/上下文、trace 落库、API、迁移与测试）已实现；M3-01c（摄入解析/切片溯源与 Agent 路径）留待后续。范围限定为只读诊断，不改变检索/排序/生成行为，不自动修改配置或索引。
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
| M3-01c（后续） | 摄入阶段解析/切片溯源（文档处理 trace 或文档处理记录快照）与 Agent `kb_search` 路径绑定；补真实模型/生产索引一次只读演示 | 需要摄入链路改动与真实索引；单独评审 |

本阶段（M3-01a + b）不改变任何检索排序、阈值或生成行为；新增字段可为空，历史 trace 继续可读。

## 6. M3-02 起的消费接口（预留）

- `project_assistant/diagnostics.py` 读取 `request_traces.retrieval_evidence` 与人工标注（目标 document_id / chunk_key / fact），按阶段顺序找“首次缺失”：
  - 目标块未出现在 dense/sparse 池 → 记“未召回”（并标通道）；
  - 出现在融合但 rank > 重排窗口 → `rerank_window_truncation`；
  - 进入重排但 below_min_score/outside_top_k → 重排低分或窗口截断分开；
  - 被门禁清空 → `relevance_gate_suppressed`；
  - 进入 `context` 但答案未体现 → 生成遗漏。
- 缺少目标块或中间阶段记录时只输出可观察现象与“未观测”清单，禁止推断未观测根因（与 `retrieval_samples_v1.json` 的 T15–T18 口径一致）。
