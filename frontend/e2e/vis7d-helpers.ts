/** VIS-7D 演示与视觉断言共享的确定性 route mock 夹具（不连接真实后端/模型）。 */
import type { Page, Route } from '@playwright/test'
import { T16_DOC_UUID } from './visual-fixtures'

export const T16_TARGET = `${T16_DOC_UUID}#3`

export const T19_LEGACY_REPORT = {
  schema_version: 1,
  fixture: 'fixture-v1',
  synthetic: true,
  reports: [
    {
      report_id: 'old-v1',
      script: 'collect_section_scores.py (旧版)',
      recorded_effective_switches: false,
      total_questions: 20,
      answered: 4,
      skipped: 6,
      coverage_note: 'avg_coverage 分母只覆盖未跳过题'
    },
    {
      report_id: 'old-v2',
      script: 'collect_section_scores.py (旧版)',
      recorded_effective_switches: false,
      total_questions: 20,
      answered: 1,
      skipped: 9,
      coverage_note: 'avg_coverage 分母只覆盖未跳过题'
    }
  ],
  observed_difference_pp: 2.64,
  causal_attribution_supported: false,
  required_next_step: '用修复后的脚本重新采集（--answer --rounds 3）并记录实际生效开关'
}

export const STRUCTURED_SINGLE_VARIABLE = {
  schema_version: 1,
  report_id: 't20-structured-single',
  title: 'T20 单变量结构化对照',
  synthetic: true,
  fixed: {
    dataset: { id: 'project-assistant-v1', version: 'v1' },
    model: 'qwen-local',
    index: { version: 'idx-3', embedding_model: 'bge-m3', rerank_model: 'bge-reranker-v2-m3' }
  },
  baseline: {
    label: 'baseline',
    effective_switches: { KB_RERANK_ENABLED: false, TOP_K: 3 }
  },
  variant: {
    label: 'variant',
    effective_switches: { KB_RERANK_ENABLED: true, TOP_K: 3 }
  },
  questions: ['Q-a', 'Q-b', 'Q-c', 'Q-d', 'Q-e', 'Q-f', 'Q-g', 'Q-h', 'Q-i', 'Q-k'],
  rounds: 1,
  results: [
    { question_id: 'Q-a', round: 1, baseline: 'miss', variant: 'hit', evidence: 'trace:Q-a' },
    { question_id: 'Q-b', round: 1, baseline: 'hit', variant: 'miss', evidence: 'trace:Q-b' },
    { question_id: 'Q-c', round: 1, baseline: 'hit', variant: 'hit' },
    { question_id: 'Q-d', round: 1, baseline: 'miss', variant: 'miss' },
    { question_id: 'Q-e', round: 1, baseline: 'hit', variant: 'hit', reused: true },
    { question_id: 'Q-f', round: 1, baseline: 'hit', variant: 'miss', skipped: true },
    { question_id: 'Q-g', round: 1, baseline: 'hit', variant: 'miss', failed: true },
    { question_id: 'Q-h', round: 1, baseline: 'hit', variant: 'miss', incomparable_reason: 'tokenizer mismatch' },
    { question_id: 'Q-i', round: 1, baseline: 'hit', variant_status: 'not_run' }
  ]
}

export function t16Response() {
  return {
    api_version: 1,
    mode: 'recorded_trace',
    is_simulation: false,
    trace_id: 'trace-t16',
    trace_created_at: '2026-12-26T01:30:00+00:00',
    provenance: {
      document_id: T16_DOC_UUID,
      document_version: 1,
      version_basis: 'at_trace_time',
      provenance_status: 'known',
      latest_version: 1,
      available_versions: [1],
      reason: null
    },
    diagnosis: {
      schema_version: 1,
      conclusion: 'first_missing',
      first_missing: 'rerank_window_truncation',
      reason: 'rerank_window_truncation',
      evidence_status: 'sufficient',
      detail: { target_rank: 4, rerank_window: 3, dropped_by_rerank_window: null },
      retrieval: {
        retrieval_id: 'r1',
        path: 'pipeline_kb',
        call_id: null,
        round: null,
        tool_name: null,
        query_preview: '重排窗口为什么没有包含目标片段？',
        status: 'done',
        reason: null
      },
      target: { chunk_key: T16_TARGET, document_id: T16_DOC_UUID, chunk_index: 3 },
      stage_observations: [
        { stage: 'dense_recall', stage_key: 'q0_dense', observed: true, target_present: true, status: 'done', reason: null, candidate_count: 5, truncated: false, rank: 4, score_type: 'dense' },
        { stage: 'sparse_recall', stage_key: 'q0_sparse', observed: true, target_present: true, status: 'done', reason: null, candidate_count: 5, truncated: false, rank: 4, score_type: 'sparse' },
        { stage: 'fusion', stage_key: 'q0_fusion', observed: true, target_present: true, status: 'done', reason: null, candidate_count: 5, truncated: false, rank: 4, score_type: 'rrf' }
      ],
      observed: ['q0_dense', 'q0_sparse', 'q0_fusion'],
      unobserved: [],
      available_retrievals: [],
      ingestion: {
        provenance_status: 'known',
        document_version: 1,
        status: 'completed',
        parse_status: 'parsed',
        chunk_status: 'completed',
        vector_write_status: 'written',
        truncated: false
      }
    }
  }
}

export async function installT16DiagnosisRoute(page: Page): Promise<void> {
  await page.route(/\/api\/traces\/[^/]+\/diagnosis$/, (route: Route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(t16Response())
    })
  )
}

export async function importComparisonReport(
  page: Page,
  name: string,
  data: unknown
): Promise<void> {
  await page.getByTestId('comparison-file-input').setInputFiles({
    name,
    mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify(data))
  })
}
