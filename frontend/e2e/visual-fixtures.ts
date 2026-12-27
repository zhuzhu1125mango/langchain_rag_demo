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

/** T16：融合第 4 名、重排窗口 3 → 目标片段未进入重排；其余候选进入上下文。 */
const T16_RETRIEVAL_EVIDENCE = {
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
        candidate('doc-t16', 3, 4, 'dense', 0.6205, { dense_score: 0.6205 }),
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
        candidate('doc-t16', 3, 4, 'sparse', 1.902, { sparse_score: 1.902 }),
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
        candidate('doc-t16', 3, 4, 'rrf', 0.028169, { rrf_score: 0.028169, dense_score: 0.6205 }),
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
