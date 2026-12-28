/**
 * VIS-7D 可读产品交互演示（确定性 route mock，不连接真实后端/模型/生产库）。
 *
 * 正常 E2E 仅校验交互步骤；设置 VIS7D_RECORD=1 时以 1440×900 录制 webm，
 * 归档前用 ffmpeg 检查空白/加载等待/步骤完整性与内容可见性。
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { expect, test, type Page, type Route } from '@playwright/test'
import {
  T16_DOC_UUID,
  VISUAL_TRACES,
  installTraceRoutes,
  installVisualMocks
} from './visual-fixtures'

const RECORD = process.env.VIS7D_RECORD === '1'
const T16_TARGET = `${T16_DOC_UUID}#3`

test.use({
  viewport: { width: 1440, height: 900 },
  video: RECORD ? { mode: 'on', size: { width: 1440, height: 900 } } : 'off'
})
test.describe.configure({ mode: 'serial' })
test.setTimeout(90_000)

async function pause(page: Page, ms: number): Promise<void> {
  // 仅录屏模式保留可读停顿，正常 E2E 不等待
  // eslint-disable-next-line playwright/no-wait-for-timeout
  if (RECORD) await page.waitForTimeout(ms)
}

function t16Response() {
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

async function installDiagnosisRoute(page: Page): Promise<void> {
  await page.route(/\/api\/traces\/[^/]+\/diagnosis$/, (route: Route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(t16Response())
    })
  )
}

const T19_LEGACY_REPORT = {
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

const STRUCTURED_SINGLE_VARIABLE = {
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

async function importReport(page: Page, name: string, data: unknown): Promise<void> {
  await page.getByTestId('comparison-file-input').setInputFiles({
    name,
    mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify(data))
  })
}

test('VIS-7D 演示：VIS-7B 失败定位、技术字段展开与窗口假设模拟', async ({ page }) => {
  await installVisualMocks(page, 'light')
  await installDiagnosisRoute(page)
  await installTraceRoutes(page, { list: VISUAL_TRACES })
  await page.goto('/traces?trace_id=trace-t16')

  const panel = page.getByTestId('diagnosis-panel')
  await expect(panel).toBeVisible()
  await expect(panel.getByTestId('diagnosis-call-select')).toBeVisible()
  await pause(page, 1200)

  await panel.getByTestId('diagnosis-call-select').selectOption('call:r1')
  await pause(page, 500)
  await panel.getByTestId('diagnosis-target-select').selectOption(T16_TARGET)
  await pause(page, 500)
  await panel.getByTestId('diagnosis-run').click()

  const focus = panel.getByTestId('diagnosis-focus-summary')
  await expect(focus).toBeVisible()
  await expect(panel.getByTestId('diagnosis-focus-reason')).toContainText('重排窗口截断')
  await expect(panel.getByTestId('diagnosis-focus-fusion-rank')).toContainText('第 4 名')
  await expect(panel.getByTestId('diagnosis-focus-window')).toContainText('3')
  await pause(page, 2400)

  await panel.getByTestId('diagnosis-target-details').locator('summary').click()
  await expect(
    panel.getByTestId('diagnosis-target-details').locator('p', { hasText: T16_TARGET })
  ).toBeVisible()
  await pause(page, 1600)

  await panel.getByTestId('diagnosis-stage-q0_fusion').click()
  await expect(page.getByTestId('evidence-stage-panel')).toContainText('融合')
  await pause(page, 1600)

  await panel.getByTestId('diagnosis-simulation-input').fill('5')
  await expect(panel.getByTestId('diagnosis-simulation-result')).toHaveAttribute('data-eligible', 'true')
  await pause(page, 1800)

  await panel.scrollIntoViewIfNeeded()
  await pause(page, 1200)
})

test('VIS-7D 演示：VIS-7C 真实转换报告、单变量对照与旧报告拒绝归因', async ({ page }) => {
  await installVisualMocks(page, 'light')
  await page.goto('/comparison')
  await expect(page.getByTestId('comparison-empty')).toBeVisible()
  await pause(page, 1000)

  const converted = readFileSync(
    resolve(process.cwd(), 'src/utils/__tests__/fixtures/section-scores-converted.json'),
    'utf8'
  )
  await page.getByTestId('comparison-file-input').setInputFiles({
    name: 'section-scores-converted.json',
    mimeType: 'application/json',
    buffer: Buffer.from(converted)
  })
  await expect(page.getByTestId('comparison-source-meta')).toBeVisible()
  // 真实脚本结构含未记录有效值的开关（null）：保留未知，配置不可比但结果可比，拒绝因果归因
  await expect(page.getByTestId('comparison-status')).toHaveAttribute('data-comparable', 'false')
  await expect(page.getByTestId('comparison-config-level')).toContainText('配置可比：否')
  await expect(page.getByTestId('comparison-results-level')).toContainText('结果可比：是')
  await expect(page.getByTestId('comparison-attribution-level')).toContainText('支持归因：否')
  await expect(page.getByTestId('comparison-reasons')).toContainText('有效值不完整')
  await expect(page.getByTestId('comparison-actual-denominator')).toContainText('8')
  await pause(page, 2400)

  await page.getByTestId('comparison-unit-Q2-r1').scrollIntoViewIfNeeded()
  await pause(page, 1600)
  await page.evaluate(() => window.scrollTo(0, 0))
  await pause(page, 800)

  await importReport(page, 't20-structured.json', STRUCTURED_SINGLE_VARIABLE)
  await expect(page.getByTestId('comparison-causal-status')).toContainText('仅合成样本内演示')
  await expect(page.getByTestId('comparison-causal-status')).toContainText('不得作为真实实验结论')
  await expect(page.getByTestId('comparison-improved')).toHaveAttribute('data-count', '1')
  await pause(page, 2200)

  await importReport(page, 'legacy_reports_v1.json', T19_LEGACY_REPORT)
  await expect(page.getByTestId('comparison-causal-status')).toContainText('拒绝因果归因')
  await expect(page.getByTestId('comparison-legacy-summary')).toContainText('分母问题：存在')
  await pause(page, 2400)
})
