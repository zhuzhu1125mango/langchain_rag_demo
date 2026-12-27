/**
 * VIS-4A 视觉与交互基线共享夹具（route mock，不依赖真实后端/模型/生产数据）。
 *
 * - 追踪列表：旧版无检索证据记录 + 带 M3-01 v2 证据的 T16 窗口截断记录；
 * - 知识库文档：三种状态（已处理、处理中、失败）的脱敏合成文档；
 * - 交接页报告：复用 `project-reports.ts` 的完整报告与缺快照报告。
 *
 * 所有时间、ID、分数均为固定合成值，保证截图与基线指标可重复。
 */
import type { Page } from '@playwright/test'
import { createMockState, installMocks } from './fixtures'
import { FULL_REPORT, MISSING_REPORT } from './project-reports'

export { FULL_REPORT, MISSING_REPORT }

/** 追踪列表固定响应（与 `TraceSummary`/后端列表接口字段对齐）。 */
export const VISUAL_TRACES = {
  total: 2,
  items: [
    {
      id: 'trace-old-01',
      session_id: 's-1',
      question: 'RAG 原理讨论中知识库命中了哪些内容？',
      primary_mode: 'kb',
      fallback_triggered: false,
      total_latency_ms: 1420,
      stage_count: 3,
      has_retrieval_evidence: false,
      token_usage: { prompt_tokens: 312, completion_tokens: 86, estimated: false },
      created_at: '2026-12-20T00:15:00+00:00',
    },
    {
      id: 'trace-t16',
      session_id: 's-2',
      question: '重排窗口为什么没有包含目标片段？',
      primary_mode: 'kb',
      fallback_triggered: false,
      total_latency_ms: 2380,
      stage_count: 3,
      has_retrieval_evidence: true,
      token_usage: { prompt_tokens: 640, completion_tokens: 128, estimated: false },
      created_at: '2026-12-26T01:30:00+00:00',
    },
  ],
}

/** T16 目标文档 UUID：与 `backend/tests/fixtures/t16_evidence_v2.json` 完全一致。 */
export const T16_DOC_UUID = '11111111-2222-4333-8444-555555555555'

/** T16：融合第 4 名、重排窗口 3 → 目标片段未进入重排；其余候选进入上下文。 */
export const T16_RETRIEVAL_EVIDENCE = {
  schema_version: 2,
  trace_id: 'trace-t16',
  config: {
    TOP_K: 3,
    KB_HYBRID_SEARCH_TOP_K: 20,
    KB_HYBRID_RERANK_TOP_K: 3,
    KB_RRF_K: 60,
    KB_RERANK_ENABLED: true,
    KB_RERANK_MODEL: 'bge-reranker-v2-m3',
    KB_RERANK_MIN_SCORE: 0.0,
    KB_TABLE_FOLD_ENABLED: false,
    KB_MULTI_QUERY_ENABLED: false,
    KB_MULTI_QUERY_CHANNEL_TOP_K: 20,
    KB_MULTI_QUERY_PER_QUERY_QUOTA: 0,
    KB_MULTI_QUERY_RERANK_MAX_SUBQUERY: false,
    KB_NEIGHBOR_EXPAND_ENABLED: true,
    KB_SECTION_EXPAND_ENABLED: true,
    KB_RELEVANCE_SCORE_THRESHOLD: 0.3,
  },
  retrievals: [
    {
      retrieval_id: 'r1',
      path: 'pipeline_kb',
      call_id: null,
      round: null,
      tool_name: null,
      query_preview: '重排窗口为什么没有包含目标片段？',
      kb_scope: { kb_ids: ['kb-1'], kb_count: 1, owner_scoped: true },
      permission_check: 'pipeline_preauthorized',
      status: 'done',
      reason: null,
      error_type: null,
      latency_ms: 1410,
      stage_count: 8,
      context: {
        status: 'included',
        count: 3,
        candidate_keys: ['doc-a#0', 'doc-b#4', 'doc-c#1'],
        reason: null,
      },
    },
  ],
  stages: [
    {
      retrieval_id: 'r1',
      name: 'query_parse',
      stage_key: 'q0',
      order: 10,
      status: 'done',
      latency_ms: 4,
      reason: null,
      candidate_count: 0,
      returned_count: 0,
      omitted_count: 0,
      truncated: false,
      truncated_reason: null,
      candidates: [],
      detail: {
        query_chars: 16,
        queries: ['重排窗口为什么没有包含目标片段？'],
        multi_query: false,
      },
    },
    {
      retrieval_id: 'r1',
      name: 'retrieval_plan',
      stage_key: 'q0',
      order: 15,
      status: 'done',
      latency_ms: 2,
      reason: null,
      candidate_count: 0,
      returned_count: 0,
      omitted_count: 0,
      truncated: false,
      truncated_reason: null,
      candidates: [],
      detail: { branch: 'hybrid', kb_count: 1, document_count: 0, query_count: 1 },
    },
    {
      retrieval_id: 'r1',
      name: 'dense_recall',
      stage_key: 'q0_dense',
      order: 20,
      status: 'done',
      latency_ms: 34,
      reason: null,
      candidate_count: 5,
      returned_count: 5,
      omitted_count: 0,
      truncated: false,
      truncated_reason: null,
      candidates: [
        candidate('doc-a', 0, 1, 'dense', 0.8241, { dense_score: 0.8241 }),
        candidate('doc-b', 4, 2, 'dense', 0.7932, { dense_score: 0.7932 }),
        candidate('doc-c', 1, 3, 'dense', 0.7514, { dense_score: 0.7514 }),
        candidate(T16_DOC_UUID, 3, 4, 'dense', 0.6205, { dense_score: 0.6205 }),
        candidate('doc-d', 0, 5, 'dense', 0.5802, { dense_score: 0.5802 }),
      ],
      detail: { k: 20, branch: 'hybrid' },
    },
    {
      retrieval_id: 'r1',
      name: 'sparse_recall',
      stage_key: 'q0_sparse',
      order: 30,
      status: 'done',
      latency_ms: 27,
      reason: null,
      candidate_count: 5,
      returned_count: 5,
      omitted_count: 0,
      truncated: false,
      truncated_reason: null,
      candidates: [
        candidate('doc-a', 0, 1, 'sparse', 3.812, { sparse_score: 3.812 }),
        candidate('doc-c', 1, 2, 'sparse', 2.74, { sparse_score: 2.74 }),
        candidate('doc-b', 4, 3, 'sparse', 2.315, { sparse_score: 2.315 }),
        candidate(T16_DOC_UUID, 3, 4, 'sparse', 1.902, { sparse_score: 1.902 }),
        candidate('doc-d', 0, 5, 'sparse', 1.204, { sparse_score: 1.204 }),
      ],
      detail: { k: 20, channel: 'bm25' },
    },
    {
      retrieval_id: 'r1',
      name: 'fusion',
      stage_key: 'q0_fusion',
      order: 40,
      status: 'done',
      latency_ms: 6,
      reason: null,
      candidate_count: 5,
      returned_count: 5,
      omitted_count: 0,
      truncated: false,
      truncated_reason: null,
      candidates: [
        candidate('doc-a', 0, 1, 'rrf', 0.032786, { rrf_score: 0.032786, dense_score: 0.8241 }),
        candidate('doc-b', 4, 2, 'rrf', 0.03125, { rrf_score: 0.03125, dense_score: 0.7932 }),
        candidate('doc-c', 1, 3, 'rrf', 0.029412, { rrf_score: 0.029412, dense_score: 0.7514 }),
        candidate(T16_DOC_UUID, 3, 4, 'rrf', 0.028169, { rrf_score: 0.028169, dense_score: 0.6205 }),
        candidate('doc-d', 0, 5, 'rrf', 0.02439, { rrf_score: 0.02439, dense_score: 0.5802 }),
      ],
      detail: { rrf_k: 60, rerank_window: 3, folded_count: 0, quota_kept: 0 },
    },
    {
      retrieval_id: 'r1',
      name: 'rerank',
      stage_key: 'q0_rerank',
      order: 50,
      status: 'done',
      latency_ms: 198,
      reason: null,
      candidate_count: 3,
      returned_count: 3,
      omitted_count: 0,
      truncated: false,
      truncated_reason: null,
      candidates: [
        candidate('doc-a', 0, 1, 'rerank', 0.9165, {
          rerank_score: 0.9165,
          rrf_score: 0.032786,
          score_source: 'rerank',
          disposition: 'in_context',
        }),
        candidate('doc-b', 4, 2, 'rerank', 0.7412, {
          rerank_score: 0.7412,
          rrf_score: 0.03125,
          score_source: 'rerank',
          disposition: 'in_context',
        }),
        candidate('doc-c', 1, 3, 'rerank', 0.5128, {
          rerank_score: 0.5128,
          rrf_score: 0.029412,
          score_source: 'rerank',
          disposition: 'in_context',
        }),
      ],
      detail: { rerank_pairs: 3, branch: 'single', min_score: 0.0, window: 3 },
    },
    {
      retrieval_id: 'r1',
      name: 'top_k_truncation',
      stage_key: 'q0',
      order: 60,
      status: 'done',
      latency_ms: 0,
      reason: null,
      candidate_count: 3,
      returned_count: 3,
      omitted_count: 0,
      truncated: false,
      truncated_reason: null,
      candidates: [],
      detail: { top_k: 3, before: 3, after: 3 },
    },
    {
      retrieval_id: 'r1',
      name: 'context',
      stage_key: 'q0',
      order: 100,
      status: 'done',
      latency_ms: 2,
      reason: null,
      candidate_count: 3,
      returned_count: 3,
      omitted_count: 0,
      truncated: false,
      truncated_reason: null,
      candidates: [
        candidate('doc-a', 0, 1, 'rerank', 0.9165, {
          rerank_score: 0.9165,
          disposition: 'in_context',
        }),
        candidate('doc-b', 4, 2, 'rerank', 0.7412, {
          rerank_score: 0.7412,
          disposition: 'in_context',
        }),
        candidate('doc-c', 1, 3, 'rerank', 0.5128, {
          rerank_score: 0.5128,
          disposition: 'in_context',
        }),
      ],
      detail: { expand_mode: 'neighbor_section' },
    },
  ],
  context: {
    status: 'included',
    count: 3,
    candidate_keys: ['doc-a#0', 'doc-b#4', 'doc-c#1'],
    reason: null,
  },
  answer_ref: { field: 'final_answer', chars: 186, sha256_prefix: '4f2a9c1b7d0e8a63', completed: true },
  evidence_bytes: 5120,
  trimmed: false,
}

function candidate(
  documentId: string,
  chunkIndex: number,
  rank: number,
  scoreType: string,
  score: number,
  extra: Record<string, unknown> = {}
) {
  return {
    candidate_id: `${documentId}#${chunkIndex}`,
    document_id: documentId,
    chunk_index: chunkIndex,
    rank,
    score_type: scoreType,
    score,
    heading_path: `${documentId} > 章节 ${chunkIndex + 1}`,
    structure_kind: 'text',
    content_chars: 240 + chunkIndex * 17,
    content_sha256_prefix: `sha-${documentId}-${chunkIndex}`,
    ...extra,
  }
}

const OLD_TRACE_DETAIL = {
  id: 'trace-old-01',
  session_id: 's-1',
  user_id: 'user-1',
  question: 'RAG 原理讨论中知识库命中了哪些内容？',
  resolved_question: null,
  intent_decision: { primary_mode: 'kb', should_use_kb: true, rule_hit: true, reasoning: '知识库问题' },
  primary_mode: 'kb',
  tool_calls: [],
  search_results: [],
  kb_results: [
    {
      content: 'RAG 先检索相关片段，再交由模型生成带引用的回答。',
      document_id: 'doc-old',
      chunk_index: 2,
      heading_path: '原理 > 检索增强',
      score: 0.72,
      dense_score: 0.68,
      sparse_score: 0.45,
      rrf_score: 0.0164,
      rerank_score: 0.72,
    },
  ],
  stages: [
    { name: 'intent_route', status: 'done', latency_ms: 12, detail: { mode: 'kb', rule_hit: true } },
    {
      name: 'kb_retrieval',
      status: 'done',
      latency_ms: 780,
      detail: { embed_ms: 18, dense_ms: 42, sparse_ms: 31, rrf_ms: 1, rerank_ms: 180, rerank_pairs: 20 },
    },
    { name: 'generate', status: 'done', latency_ms: 628, detail: { model: 'qwen3.5-4b' } },
  ],
  token_usage: { prompt_tokens: 312, completion_tokens: 86, estimated: false },
  retrieval_evidence: null,
  fallback_triggered: false,
  fallback_reason: null,
  output_pollution_detected: false,
  final_answer: 'RAG 会先检索知识库片段，再基于命中的内容生成回答。',
  total_latency_ms: 1420,
  created_at: '2026-12-20T00:15:00+00:00',
}

const T16_TRACE_DETAIL = {
  id: 'trace-t16',
  session_id: 's-2',
  user_id: 'user-1',
  question: '重排窗口为什么没有包含目标片段？',
  resolved_question: null,
  intent_decision: { primary_mode: 'kb', should_use_kb: true, rule_hit: true, reasoning: '知识库问题' },
  primary_mode: 'kb',
  tool_calls: [],
  search_results: [],
  kb_results: [
    { content: '部署与恢复说明（片段 0）', document_id: 'doc-a', chunk_index: 0, score: 0.9165, rerank_score: 0.9165 },
    { content: '部署与恢复说明（片段 4）', document_id: 'doc-b', chunk_index: 4, score: 0.7412, rerank_score: 0.7412 },
    { content: '部署与恢复说明（片段 1）', document_id: 'doc-c', chunk_index: 1, score: 0.5128, rerank_score: 0.5128 },
  ],
  stages: [
    { name: 'intent_route', status: 'done', latency_ms: 11, detail: { mode: 'kb', rule_hit: true } },
    {
      name: 'kb_retrieval',
      status: 'done',
      latency_ms: 1410,
      detail: { embed_ms: 18, dense_ms: 42, sparse_ms: 31, rrf_ms: 1, rerank_ms: 198, rerank_pairs: 3 },
    },
    { name: 'generate', status: 'done', latency_ms: 959, detail: { model: 'qwen3.5-4b' } },
  ],
  token_usage: { prompt_tokens: 640, completion_tokens: 128, estimated: false },
  retrieval_evidence: T16_RETRIEVAL_EVIDENCE,
  fallback_triggered: false,
  fallback_reason: null,
  output_pollution_detected: false,
  final_answer: '当前上下文只包含融合排名前 3 的片段，目标片段未进入重排窗口。',
  total_latency_ms: 2380,
  created_at: '2026-12-26T01:30:00+00:00',
}

export const VISUAL_TRACE_DETAILS: Record<string, unknown> = {
  'trace-old-01': OLD_TRACE_DETAIL,
  'trace-t16': T16_TRACE_DETAIL,
}

/** VIS-7A 降级/截断/零分/缺分/未知码夹具：证据裁剪与检索窗口淘汰同时存在。 */
export const VIS7A_DEGRADED_EVIDENCE = {
  schema_version: 2,
  trace_id: 'trace-7a-degraded',
  config: {
    TOP_K: 3,
    KB_HYBRID_RERANK_TOP_K: 3,
    KB_RERANK_ENABLED: true,
    KB_RERANK_MODEL: 'bge-reranker-v2-m3',
    KB_RELEVANCE_SCORE_THRESHOLD: 0.3,
  },
  retrievals: [
    {
      retrieval_id: 'r1',
      path: 'pipeline_kb',
      call_id: null,
      round: null,
      tool_name: null,
      query_preview: '重排回退时为什么候选分数缺失？',
      kb_scope: { kb_ids: ['kb-1'], kb_count: 1, owner_scoped: true },
      permission_check: 'pipeline_preauthorized',
      status: 'fallback',
      reason: 'rerank_fallback',
      error_type: 'RuntimeError',
      latency_ms: 980,
      stage_count: 2,
      context: { status: 'gated_out', count: 0, candidate_keys: [], reason: 'relevance_gate_suppressed' },
    },
  ],
  stages: [
    {
      retrieval_id: 'r1',
      name: 'dense_recall',
      stage_key: 'q0_dense',
      order: 20,
      status: 'done',
      latency_ms: 31,
      reason: null,
      candidate_count: 5,
      returned_count: 2,
      omitted_count: 3,
      truncated: true,
      truncated_reason: 'evidence_candidate_cap',
      candidates: [
        {
          candidate_id: 'doc-zero#0',
          document_id: 'doc-zero',
          chunk_index: 0,
          vector_id: 'vec-zero-0',
          rank: 1,
          score_type: 'sparse',
          score: 0,
          score_source: 'sparse',
          disposition: 'selected',
          reason: null,
          heading_path: '降级说明 > 零分候选',
          structure_kind: 'text',
          content_chars: 128,
          content_sha256_prefix: 'sha-zero-0',
        },
        {
          candidate_id: 'doc-null#9',
          document_id: 'doc-null',
          chunk_index: 9,
          vector_id: 'vec-null-9',
          rank: 2,
          score_type: 'sparse',
          score: null,
          score_source: 'sparse',
          disposition: 'dropped_rerank_window',
          reason: 'rerank_window_truncation',
          heading_path: '降级说明 > 窗口外候选',
          structure_kind: 'text',
          content_chars: 256,
          content_sha256_prefix: 'sha-null-9',
        },
      ],
      detail: { k: 20, branch: 'sparse_only' },
    },
    {
      retrieval_id: 'r1',
      name: 'fusion',
      stage_key: 'q0_fusion',
      order: 40,
      status: 'fallback',
      latency_ms: 12,
      reason: 'rerank_fallback',
      candidate_count: 1,
      returned_count: 1,
      omitted_count: 0,
      truncated: false,
      truncated_reason: null,
      candidates: [
        {
          candidate_id: 'doc-zero#0',
          document_id: 'doc-zero',
          chunk_index: 0,
          vector_id: 'vec-zero-0',
          rank: 1,
          score_type: 'custom_score',
          score: 0.000001,
          score_source: 'custom',
          disposition: 'mystery_disposition',
          reason: 'weird_reason',
          heading_path: '降级说明 > 零分候选',
          structure_kind: 'text',
          content_chars: 128,
          content_sha256_prefix: 'sha-zero-0',
        },
      ],
      detail: { mode: 'fallback' },
    },
  ],
  context: { status: 'gated_out', count: 0, candidate_keys: [], reason: 'relevance_gate_suppressed' },
  answer_ref: { field: 'final_answer', chars: 96, sha256_prefix: '9a8b7c6d5e4f3a2b', completed: true, reason: null },
  evidence_bytes: 65536,
  trimmed: true,
}

/** VIS-7A v1 证据：仅顶层 stages/context，无 retrievals。 */
export const VIS7A_V1_EVIDENCE = {
  schema_version: 1,
  trace_id: 'trace-7a-v1',
  config: { TOP_K: 3, KB_HYBRID_RERANK_TOP_K: 3 },
  stages: [
    {
      name: 'dense_recall',
      stage_key: 'q0_dense',
      order: 20,
      status: 'done',
      latency_ms: 22,
      reason: null,
      candidate_count: 2,
      returned_count: 2,
      omitted_count: 0,
      truncated: false,
      truncated_reason: null,
      candidates: [
        {
          candidate_id: 'doc-v1#0',
          document_id: 'doc-v1',
          chunk_index: 0,
          rank: 1,
          score_type: 'dense',
          score: 0.71,
          disposition: 'in_context',
          heading_path: '旧版证据 > 片段 0',
          content_chars: 180,
          content_sha256_prefix: 'v1-sha-0',
        },
        {
          candidate_id: 'doc-v1#1',
          document_id: 'doc-v1',
          chunk_index: 1,
          rank: 2,
          score_type: 'dense',
          score: 0.62,
          disposition: null,
          heading_path: '旧版证据 > 片段 1',
          content_chars: 190,
          content_sha256_prefix: 'v1-sha-1',
        },
      ],
      detail: { k: 10 },
    },
    {
      name: 'context',
      stage_key: 'q0',
      order: 100,
      status: 'done',
      latency_ms: 1,
      reason: null,
      candidate_count: 1,
      returned_count: 1,
      omitted_count: 0,
      truncated: false,
      truncated_reason: null,
      candidates: [
        {
          candidate_id: 'doc-v1#0',
          document_id: 'doc-v1',
          chunk_index: 0,
          rank: 1,
          score_type: 'dense',
          score: 0.71,
          disposition: 'in_context',
          heading_path: '旧版证据 > 片段 0',
          content_chars: 180,
          content_sha256_prefix: 'v1-sha-0',
        },
      ],
      detail: { expand_mode: 'none' },
    },
  ],
  context: { status: 'included', count: 1, candidate_keys: ['doc-v1#0'], reason: null },
  answer_ref: null,
  evidence_bytes: 2048,
  trimmed: false,
}

/** VIS-7A 多调用：管线 r1 + Agent r2/r3（含 call_id/round/tool_name），同标题不同切片不合并。 */
export const VIS7A_MULTI_EVIDENCE = {
  schema_version: 2,
  trace_id: 'trace-7a-multi',
  config: { TOP_K: 3, KB_HYBRID_RERANK_TOP_K: 3, KB_MULTI_QUERY_ENABLED: false },
  retrievals: [
    {
      retrieval_id: 'r1',
      path: 'pipeline_kb',
      call_id: null,
      round: null,
      tool_name: null,
      query_preview: '管线检索：部署恢复步骤',
      kb_scope: { kb_ids: ['kb-1'], kb_count: 1, owner_scoped: true },
      permission_check: 'pipeline_preauthorized',
      status: 'done',
      reason: null,
      error_type: null,
      latency_ms: 420,
      stage_count: 2,
      context: { status: 'included', count: 1, candidate_keys: ['doc-pipeline#0'], reason: null },
    },
    {
      retrieval_id: 'r2',
      path: 'agent_kb_search',
      call_id: 'agent_step1_call1',
      round: 1,
      tool_name: 'kb_search',
      query_preview: 'Agent 第 1 轮：恢复步骤',
      kb_scope: { kb_ids: ['kb-1'], kb_count: 1, owner_scoped: true },
      permission_check: 'passed',
      status: 'done',
      reason: null,
      error_type: null,
      latency_ms: 380,
      stage_count: 2,
      context: { status: 'included', count: 2, candidate_keys: ['same-doc#0', 'same-doc#1'], reason: null },
    },
    {
      retrieval_id: 'r3',
      path: 'agent_kb_search',
      call_id: 'agent_step2_call1',
      round: 2,
      tool_name: 'kb_search',
      query_preview: 'Agent 第 2 轮：回滚步骤',
      kb_scope: { kb_ids: ['kb-1'], kb_count: 1, owner_scoped: true },
      permission_check: 'passed',
      status: 'empty',
      reason: 'no_retrieval_results',
      error_type: null,
      latency_ms: 360,
      stage_count: 1,
      context: { status: 'empty', count: 0, candidate_keys: [], reason: 'no_retrieval_results' },
    },
  ],
  stages: [
    {
      retrieval_id: 'r1',
      name: 'query_parse',
      stage_key: 'q0',
      order: 10,
      status: 'done',
      latency_ms: 3,
      reason: null,
      candidate_count: 0,
      returned_count: 0,
      omitted_count: 0,
      truncated: false,
      truncated_reason: null,
      candidates: [],
      detail: { multi_query: false },
    },
    {
      retrieval_id: 'r1',
      name: 'dense_recall',
      stage_key: 'q0_dense',
      order: 20,
      status: 'done',
      latency_ms: 25,
      reason: null,
      candidate_count: 1,
      returned_count: 1,
      omitted_count: 0,
      truncated: false,
      truncated_reason: null,
      candidates: [
        {
          candidate_id: 'doc-pipeline#0',
          document_id: 'doc-pipeline',
          chunk_index: 0,
          vector_id: 'vec-pipeline-0',
          rank: 1,
          score_type: 'dense',
          score: 0.81,
          disposition: 'selected',
          heading_path: '管线检索 > 片段 0',
          content_chars: 200,
          content_sha256_prefix: 'pipe-sha-0',
        },
      ],
      detail: { k: 10 },
    },
    {
      retrieval_id: 'r2',
      name: 'fusion',
      stage_key: 'q0_fusion',
      order: 40,
      status: 'done',
      latency_ms: 4,
      reason: null,
      candidate_count: 2,
      returned_count: 2,
      omitted_count: 0,
      truncated: false,
      truncated_reason: null,
      candidates: [
        {
          candidate_id: 'same-doc#0',
          document_id: 'same-doc',
          chunk_index: 0,
          vector_id: 'vec-same-v1',
          rank: 1,
          score_type: 'rrf',
          score: 0.03125,
          score_source: 'rrf',
          disposition: 'in_rerank_window',
          heading_path: '部署与恢复 > 恢复步骤',
          content_chars: 210,
          content_sha256_prefix: 'aaaa1111bbbb2222',
        },
        {
          candidate_id: 'same-doc#1',
          document_id: 'same-doc',
          chunk_index: 1,
          vector_id: 'vec-same-v2',
          rank: 2,
          score_type: 'rrf',
          score: 0.029412,
          score_source: 'rrf',
          disposition: 'in_rerank_window',
          heading_path: '部署与恢复 > 恢复步骤',
          content_chars: 214,
          content_sha256_prefix: 'cccc3333dddd4444',
        },
      ],
      detail: { rrf_k: 60 },
    },
    {
      retrieval_id: 'r2',
      name: 'dense_recall',
      stage_key: 'q0_dense',
      order: 20,
      status: 'done',
      latency_ms: 30,
      reason: null,
      candidate_count: 2,
      returned_count: 2,
      omitted_count: 0,
      truncated: false,
      truncated_reason: null,
      candidates: [
        {
          candidate_id: 'same-doc#0',
          document_id: 'same-doc',
          chunk_index: 0,
          vector_id: 'vec-same-v1',
          rank: 1,
          score_type: 'dense',
          score: 0.8123,
          score_source: 'dense',
          disposition: 'in_rerank_window',
          heading_path: '部署与恢复 > 恢复步骤',
          content_chars: 210,
          content_sha256_prefix: 'aaaa1111bbbb2222',
        },
        {
          candidate_id: 'same-doc#1',
          document_id: 'same-doc',
          chunk_index: 1,
          vector_id: 'vec-same-v2',
          rank: 2,
          score_type: 'dense',
          score: 0.7987,
          score_source: 'dense',
          disposition: 'in_rerank_window',
          heading_path: '部署与恢复 > 恢复步骤',
          content_chars: 214,
          content_sha256_prefix: 'cccc3333dddd4444',
        },
      ],
      detail: { k: 10 },
    },
    {
      retrieval_id: 'r3',
      name: 'dense_recall',
      stage_key: 'q0_dense',
      order: 20,
      status: 'empty',
      latency_ms: 18,
      reason: 'no_retrieval_results',
      candidate_count: 0,
      returned_count: 0,
      omitted_count: 0,
      truncated: false,
      truncated_reason: null,
      candidates: [],
      detail: { k: 10 },
    },
  ],
  context: { status: 'included', count: 1, candidate_keys: ['doc-pipeline#0'], reason: null },
  answer_ref: { field: 'final_answer', chars: 120, sha256_prefix: '0011223344556677', completed: true, reason: null },
  evidence_bytes: 4096,
  trimmed: false,
}

/** VIS-7A 不支持版本夹具（schema_version=99）：页面应保留基础追踪并给出明确提示。 */
export const VIS7A_UNSUPPORTED_EVIDENCE = {
  schema_version: 99,
  trace_id: 'trace-7a-invalid',
  stages: [],
}

function makeVis7aTraceDetail(
  id: string,
  question: string,
  retrievalEvidence: unknown,
  extra: Record<string, unknown> = {}
) {
  return {
    id,
    session_id: 's-2',
    user_id: 'user-1',
    question,
    resolved_question: null,
    intent_decision: { primary_mode: 'kb', should_use_kb: true, rule_hit: true, reasoning: '知识库问题' },
    primary_mode: 'kb',
    tool_calls: [],
    search_results: [],
    kb_results: [
      { content: '部署与恢复说明（片段 0）', document_id: 'doc-a', chunk_index: 0, score: 0.9165, rerank_score: 0.9165 },
    ],
    stages: [
      { name: 'intent_route', status: 'done', latency_ms: 11, detail: { mode: 'kb', rule_hit: true } },
      {
        name: 'kb_retrieval',
        status: 'done',
        latency_ms: 980,
        detail: { embed_ms: 18, dense_ms: 42, sparse_ms: 31, rrf_ms: 1, rerank_ms: 180, rerank_pairs: 5 },
      },
      { name: 'generate', status: 'done', latency_ms: 640, detail: { model: 'qwen3.5-4b' } },
    ],
    token_usage: { prompt_tokens: 512, completion_tokens: 96, estimated: true },
    retrieval_evidence: retrievalEvidence,
    fallback_triggered: false,
    fallback_reason: null,
    output_pollution_detected: false,
    final_answer: '仅依据已记录的检索证据展示候选去向。',
    total_latency_ms: 1800,
    created_at: '2026-12-26T03:00:00+00:00',
    ...extra,
  }
}

export const VIS7A_TRACE_DETAILS: Record<string, unknown> = {
  'trace-7a-degraded': makeVis7aTraceDetail(
    'trace-7a-degraded',
    '重排回退时为什么候选分数缺失？',
    VIS7A_DEGRADED_EVIDENCE,
    { fallback_triggered: true, fallback_reason: 'rerank_fallback' }
  ),
  'trace-7a-v1': makeVis7aTraceDetail('trace-7a-v1', '旧版 v1 证据如何展示？', VIS7A_V1_EVIDENCE),
  'trace-7a-invalid': makeVis7aTraceDetail('trace-7a-invalid', '不支持的证据版本如何降级？', VIS7A_UNSUPPORTED_EVIDENCE),
  'trace-7a-multi': makeVis7aTraceDetail(
    'trace-7a-multi',
    '管线和两次 Agent 调用分别检索了什么？',
    VIS7A_MULTI_EVIDENCE
  ),
}

/** VIS-7A 自定义列表：既有两条（旧记录 + T16）+ 4 条额外夹具，全部带合成固定值。 */
export const VIS7A_TRACE_LIST = {
  total: 6,
  items: [
    ...VISUAL_TRACES.items,
    {
      id: 'trace-7a-degraded',
      session_id: 's-3',
      question: '重排回退时为什么候选分数缺失？',
      primary_mode: 'kb',
      fallback_triggered: true,
      total_latency_ms: 1800,
      stage_count: 3,
      has_retrieval_evidence: true,
      token_usage: { prompt_tokens: 512, completion_tokens: 96, estimated: true },
      created_at: '2026-12-26T03:00:00+00:00',
    },
    {
      id: 'trace-7a-v1',
      session_id: 's-3',
      question: '旧版 v1 证据如何展示？',
      primary_mode: 'kb',
      fallback_triggered: false,
      total_latency_ms: 1320,
      stage_count: 3,
      has_retrieval_evidence: true,
      token_usage: { prompt_tokens: 256, completion_tokens: 64, estimated: false },
      created_at: '2026-12-25T03:00:00+00:00',
    },
    {
      id: 'trace-7a-invalid',
      session_id: 's-3',
      question: '不支持的证据版本如何降级？',
      primary_mode: 'kb',
      fallback_triggered: false,
      total_latency_ms: 1120,
      stage_count: 3,
      has_retrieval_evidence: true,
      token_usage: { prompt_tokens: 200, completion_tokens: 48, estimated: false },
      created_at: '2026-12-24T03:00:00+00:00',
    },
    {
      id: 'trace-7a-multi',
      session_id: 's-4',
      question: '管线和两次 Agent 调用分别检索了什么？',
      primary_mode: 'agent',
      fallback_triggered: false,
      total_latency_ms: 2640,
      stage_count: 3,
      has_retrieval_evidence: true,
      token_usage: { prompt_tokens: 720, completion_tokens: 150, estimated: false },
      created_at: '2026-12-23T03:00:00+00:00',
    },
  ],
}

/** 全部 VIS-7A 合成详情（既有 + 额外），供 trace route mock 使用。 */
export const VIS7A_ALL_TRACE_DETAILS: Record<string, unknown> = {
  ...VISUAL_TRACE_DETAILS,
  ...VIS7A_TRACE_DETAILS,
}

export interface TraceRouteMockOptions {
  list?: unknown
  details?: Record<string, unknown>
  /** 指定 id 返回非 200（如 403/404）。 */
  statusById?: Record<string, number>
  /** 指定 id 延迟返回（毫秒），用于加载态与迟到响应隔离验证。 */
  delayMsById?: Record<string, number>
}

/**
 * 安装 /api/traces 列表与详情 route mock（需在 installVisualMocks 之后调用以覆盖默认路由）。
 * 列表匹配 `/api/traces/` 与查询串；详情匹配 `/api/traces/{id}`；不依赖真实后端。
 */
export async function installTraceRoutes(
  page: Page,
  options: TraceRouteMockOptions = {}
): Promise<void> {
  const list = options.list ?? VIS7A_TRACE_LIST
  const details = options.details ?? VIS7A_ALL_TRACE_DETAILS
  await page.route(/\/api\/traces\/(\?.*)?$/, (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(list) })
  )
  await page.route(/\/api\/traces\/[^/?]+$/, async (route) => {
    const traceId = new URL(route.request().url()).pathname.split('/').pop() || ''
    const status = options.statusById?.[traceId]
    if (status && status !== 200) {
      const detail = status === 403 ? '无权限查看该链路' : status === 404 ? '链路记录不存在' : '请求失败'
      await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify({ detail }) })
      return
    }
    const delay = options.delayMsById?.[traceId]
    if (delay) await new Promise<void>((resolve) => setTimeout(resolve, delay))
    const detail = details[traceId]
    if (!detail) {
      await route.fulfill({
        status: 404,
        contentType: 'application/json',
        body: JSON.stringify({ detail: '链路记录不存在' }),
      })
      return
    }
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(detail) })
  })
}

/** 知识库文档列表演示数据：已处理 / 处理中 / 处理失败各一，字段与 DocumentTable 对齐。 */
export const VISUAL_DOCUMENTS = [
  {
    id: 'doc-rag-001',
    title: 'RAG 架构与部署说明',
    filename: 'rag-architecture.md',
    file_type: 'markdown',
    size: 48210,
    kb_id: 'kb-1',
    category_name: '工程文档',
    tags: ['检索', '部署'],
    status: 'active',
    processing_status: 'completed',
    processing_progress: 100,
    chunks_count: 42,
    document_type: 'design',
    document_type_label: '设计文档',
    domain_label: 'RAG',
    quality_score: 92,
    quality_grade: 'A',
    created_at: '2026-12-18T02:10:00Z',
    updated_at: '2026-12-18T02:12:00Z',
  },
  {
    id: 'doc-handoff-002',
    title: '项目交接报告（合成）',
    filename: 'handoff-report.json',
    file_type: 'json',
    size: 91320,
    kb_id: 'kb-1',
    category_name: '项目交接',
    tags: ['证据'],
    status: 'active',
    processing_status: 'processing',
    processing_progress: 70,
    processing_message: '正在向量化切片',
    chunks_count: 18,
    document_type: 'report',
    document_type_label: '报告',
    domain_label: '工程',
    quality_score: 76,
    quality_grade: 'B',
    created_at: '2026-12-26T08:00:00Z',
    updated_at: '2026-12-26T08:01:00Z',
  },
  {
    id: 'doc-api-003',
    title: '接口约定摘录',
    filename: 'api-notes.txt',
    file_type: 'txt',
    size: 1280,
    kb_id: 'kb-1',
    category_name: '未分类',
    tags: [],
    status: 'inactive',
    processing_status: 'failed',
    processing_progress: 30,
    processing_message: '解析失败：文件内容为空',
    chunks_count: 0,
    document_type: 'note',
    document_type_label: '笔记',
    domain_label: '未分类',
    quality_score: 0,
    quality_grade: '',
    created_at: '2026-12-27T00:20:00Z',
    updated_at: '2026-12-27T00:20:05Z',
  },
]

/** 为视觉基线安装确定性 route mock：登录态、浅/深主题、页面数据与空模型。 */
export async function installVisualMocks(page: Page, theme: 'light' | 'dark'): Promise<void> {
  await page.addInitScript((dark: boolean) => {
    localStorage.setItem('vueuse-dark', dark ? 'true' : 'false')
  }, theme === 'dark')
  const state = createMockState()
  state.kbs[0].document_count = VISUAL_DOCUMENTS.length
  await installMocks(page, state)

  // 本地模型不可用：报告/追踪仍可完整查看，追问面板保持只读提示
  await page.route(/\/api\/project-assistant\/models$/, route =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        available: false,
        reason: 'no_local_model',
        default_model_id: '',
        models: [],
        policy: { local_only: true, external_fallback_allowed: false },
      }),
    })
  )

  // 知识库文档列表
  await page.route(/\/api\/documents\/(\?.*)?$/, route =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ items: VISUAL_DOCUMENTS, total: VISUAL_DOCUMENTS.length }),
    })
  )

  // 追踪列表（精确匹配 /api/traces/ 及查询串）
  await page.route(/\/api\/traces\/(\?.*)?$/, route =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(VISUAL_TRACES),
    })
  )

  // 追踪详情
  await page.route(/\/api\/traces\/[^/?]+$/, route => {
    const traceId = new URL(route.request().url()).pathname.split('/').pop() || ''
    const detail = VISUAL_TRACE_DETAILS[traceId]
    if (!detail) {
      return route.fulfill({ status: 404, contentType: 'application/json', body: '{"detail":"链路记录不存在"}' })
    }
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(detail),
    })
  })

  // 避免视觉基线中任何意外外链/图片请求（页面不应发起）
  await page.route(/^https?:\/\/(?!localhost|127\.0\.0\.1)/, route => route.abort())
}
