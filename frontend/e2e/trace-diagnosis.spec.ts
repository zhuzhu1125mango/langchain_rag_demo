/**
 * VIS-7B 失败定位可视化 E2E（route mock，不连接真实后端/模型/生产库）。
 *
 * 覆盖：T16 首屏首次缺失结论、目标/调用/版本/证据完整性、阶段点击查看证据、
 * T16 重排窗口假设模拟（不写回）、unknown/partial/多调用歧义、HTTP 409、历史无证据记录、迟到响应。
 */
import { expect, test, type Page, type Route } from '@playwright/test'
import {
  T16_DOC_UUID,
  VISUAL_TRACE_DETAILS,
  VISUAL_TRACES,
  installTraceRoutes,
  installVisualMocks
} from './visual-fixtures'

const T16_TARGET = `${T16_DOC_UUID}#3`

interface DiagnosisCall {
  traceId: string
  body: Record<string, unknown>
}

interface MockOptions {
  delayT16Ms?: number
}

function t16Response(traceId = 'trace-t16') {
  return {
    api_version: 1,
    mode: 'recorded_trace',
    is_simulation: false,
    trace_id: traceId,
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

async function installDiagnosisRoute(
  page: Page,
  options: MockOptions = {}
): Promise<DiagnosisCall[]> {
  const calls: DiagnosisCall[] = []
  await page.route(/\/api\/traces\/[^/]+\/diagnosis$/, async (route: Route) => {
    const request = route.request()
    const traceId = new URL(request.url()).pathname.split('/').slice(-2)[0] || ''
    const body = (request.postDataJSON() as Record<string, unknown>) || {}
    calls.push({ traceId, body })
    const fulfill = (status: number, payload: unknown) =>
      route.fulfill({
        status,
        contentType: 'application/json',
        body: JSON.stringify(payload)
      })

    if (traceId === 'trace-t16') {
      if (options.delayT16Ms) {
        await new Promise<void>((resolve) => setTimeout(resolve, options.delayT16Ms))
      }
      if (body.document_version === 2) {
        return fulfill(409, {
          detail: {
            code: 'document_version_not_established_at_trace_time',
            reason: 'completed_after_trace',
            message: '显式指定的文档版本在 Trace 发生时尚未完成/成立',
            requested_version: 2,
            trace_created_at: '2026-12-26T01:30:00+00:00',
            run_created_at: '2026-12-26T01:25:00+00:00',
            run_completed_at: '2026-12-27T01:00:00+00:00',
            run_status: 'failed'
          }
        })
      }
      return fulfill(200, t16Response())
    }

    if (traceId === 'trace-old-01') {
      return fulfill(200, {
        api_version: 1,
        mode: 'recorded_trace',
        is_simulation: false,
        trace_id: 'trace-old-01',
        trace_created_at: '2026-12-20T00:15:00+00:00',
        provenance: null,
        diagnosis: {
          schema_version: 1,
          conclusion: 'unknown',
          first_missing: null,
          reason: 'no_retrieval_records',
          evidence_status: 'insufficient',
          detail: null,
          retrieval: null,
          target: { document_id: 'doc-old', chunk_key: 'doc-old#0' },
          stage_observations: [],
          observed: [],
          unobserved: ['retrieval_evidence'],
          available_retrievals: [],
          ingestion: null
        }
      })
    }

    if (traceId === 'trace-7a-multi') {
      const selected =
        typeof body.retrieval_id === 'string' ||
        typeof body.call_id === 'string' ||
        typeof body.path === 'string'
      if (!selected) {
        return fulfill(200, {
          api_version: 1,
          mode: 'recorded_trace',
          is_simulation: false,
          trace_id: 'trace-7a-multi',
          trace_created_at: '2026-12-26T02:00:00+00:00',
          provenance: {
            document_id: T16_DOC_UUID,
            document_version: null,
            version_basis: 'retrieval_call_unresolved',
            provenance_status: 'unknown',
            latest_version: 2,
            available_versions: [1, 2],
            reason: 'ambiguous_retrieval_call'
          },
          diagnosis: {
            schema_version: 1,
            conclusion: 'unknown',
            first_missing: null,
            reason: 'ambiguous_retrieval_call',
            evidence_status: 'insufficient',
            detail: { note: '请求包含多次检索调用，请指定 retrieval_id 或 path' },
            retrieval: null,
            target: { document_id: T16_DOC_UUID, chunk_index: 0 },
            stage_observations: [],
            observed: [],
            unobserved: ['retrieval_id'],
            available_retrievals: [
              { retrieval_id: 'r1', path: 'pipeline_kb', call_id: null, round: null },
              { retrieval_id: 'r2', path: 'agent_kb_search', call_id: 'agent_step1_call1', round: 1 },
              { retrieval_id: 'r3', path: 'agent_kb_search', call_id: 'agent_step2_call1', round: 2 }
            ],
            ingestion: null
          }
        })
      }
      return fulfill(200, {
        api_version: 1,
        mode: 'recorded_trace',
        is_simulation: false,
        trace_id: 'trace-7a-multi',
        trace_created_at: '2026-12-26T02:00:00+00:00',
        provenance: {
          document_id: 'same-doc',
          document_version: null,
          version_basis: 'identity_mismatch',
          provenance_status: 'unknown',
          latest_version: 2,
          available_versions: [1, 2],
          reason: 'no_established_version_matches_trace_identity'
        },
        diagnosis: {
          schema_version: 1,
          conclusion: 'first_missing',
          first_missing: 'rerank_window_truncation',
          reason: 'rerank_window_truncation',
          evidence_status: 'partial',
          detail: { target_rank: 2, rerank_window: 1 },
          retrieval: {
            retrieval_id: 'r2',
            path: 'agent_kb_search',
            call_id: 'agent_step1_call1',
            round: 1,
            tool_name: 'kb_search',
            query_preview: 'Agent 第 1 轮：恢复步骤',
            status: 'done',
            reason: null
          },
          target: { chunk_key: 'same-doc#1', document_id: 'same-doc', chunk_index: 1 },
          stage_observations: [
            { stage: 'dense_recall', stage_key: 'q1_dense', observed: true, target_present: true, status: 'done', reason: null, candidate_count: 2, truncated: false, rank: 2, score_type: 'dense' }
          ],
          observed: ['q1_dense'],
          unobserved: ['q1_rerank'],
          available_retrievals: [],
          ingestion: null
        }
      })
    }

    return fulfill(404, { detail: '链路记录不存在' })
  })
  return calls
}

async function setupPage(page: Page, width = 1440, height = 900): Promise<void> {
  await page.setViewportSize({ width, height })
  await installVisualMocks(page, 'light')
}

test('T16：后端首次缺失结论位于详情首屏，四类元信息与阶段点击联动证据', async ({ page }) => {
  await setupPage(page)
  const calls = await installDiagnosisRoute(page)
  await installTraceRoutes(page, { list: VISUAL_TRACES })
  await page.goto('/traces?trace_id=trace-t16')

  const panel = page.getByTestId('diagnosis-panel')
  const detail = page.getByTestId('trace-detail')
  await expect(panel).toBeVisible()
  // 面板在概览之前，结论位于首屏
  const panelBeforeOverview = await panel.evaluate((el) => {
    const overview = document.querySelector('[data-testid="trace-overview"]')
    return Boolean(overview && el.compareDocumentPosition(overview) & Node.DOCUMENT_POSITION_FOLLOWING)
  })
  expect(panelBeforeOverview).toBe(true)

  await panel.getByTestId('diagnosis-call-select').selectOption('call:r1')
  await panel.getByTestId('diagnosis-target-select').selectOption(T16_TARGET)
  await panel.getByTestId('diagnosis-run').click()
  await expect(panel.getByTestId('diagnosis-conclusion')).toBeVisible()
  await expect(panel.getByTestId('diagnosis-conclusion')).toBeInViewport()

  // VIS-7D：首屏直接展示失败原因、目标融合排名、目标排名与实际窗口；长 UUID 默认折叠可展开
  const focus = panel.getByTestId('diagnosis-focus-summary')
  await expect(focus).toBeVisible()
  await expect(focus).toBeInViewport()
  await expect(panel.getByTestId('diagnosis-focus-reason')).toContainText('重排窗口截断')
  await expect(panel.getByTestId('diagnosis-focus-fusion-rank')).toContainText('第 4 名')
  await expect(panel.getByTestId('diagnosis-focus-target-rank')).toContainText('第 4 名')
  await expect(panel.getByTestId('diagnosis-focus-window')).toContainText('3')
  await expect(panel.getByTestId('diagnosis-target-compact')).toHaveText('11111111…5555#3')
  const fullTarget = panel.getByTestId('diagnosis-target-details').locator('p', { hasText: T16_TARGET })
  await expect(fullTarget).toBeHidden()
  await panel.getByTestId('diagnosis-target-details').locator('summary').click()
  await expect(fullTarget).toBeVisible()
  await expect(panel.getByTestId('diagnosis-trace-details')).toContainText('trace-t16')

  expect(calls).toHaveLength(1)
  expect(calls[0].traceId).toBe('trace-t16')
  expect(calls[0].body).toMatchObject({
    retrieval_id: 'r1',
    document_id: T16_DOC_UUID,
    chunk_index: 3
  })
  const conclusion = panel.getByTestId('diagnosis-conclusion')
  await expect(conclusion).toHaveAttribute('data-conclusion', 'first_missing')
  await expect(conclusion).toHaveAttribute('data-evidence-status', 'sufficient')
  await expect(panel.getByTestId('diagnosis-conclusion-headline')).toHaveText(
    '首次缺失：重排窗口截断'
  )
  await expect(panel.getByTestId('diagnosis-mode')).toContainText('真实 Trace 记录')
  await expect(panel.getByTestId('diagnosis-target')).toContainText(T16_TARGET)
  await expect(panel.getByTestId('diagnosis-call-identity')).toContainText('r1')
  await expect(panel.getByTestId('diagnosis-call-identity')).toContainText('pipeline_kb')
  await expect(panel.getByTestId('diagnosis-provenance')).toContainText('v1')
  await expect(panel.getByTestId('diagnosis-provenance')).toContainText('Trace 时点已成立版本')
  await expect(panel.getByTestId('diagnosis-completeness')).toContainText('证据充分')
  await expect(panel.getByTestId('diagnosis-elimination')).toContainText('rerank_window_truncation')
  await expect(panel.locator('[data-testid^="diagnosis-stage-q0_"]')).toHaveCount(3)
  await expect(panel.getByTestId('diagnosis-stage-q0_fusion')).toContainText('持平（4）')

  // 点击阶段：联动检索证据的阶段选择与候选表
  await panel.getByTestId('diagnosis-stage-q0_fusion').click()
  const fusionStage = detail.locator(
    '[data-testid="evidence-stage-option"][data-stage-key="q0_fusion"]'
  )
  await expect(fusionStage).toHaveAttribute('aria-pressed', 'true')
  await expect(detail.getByTestId('evidence-stage-panel')).toContainText('融合')
  await expect(
    detail.locator(`[data-testid="evidence-candidate-row"][data-candidate-id="${T16_TARGET}"]`)
  ).toHaveCount(1)
})

test('T16 窗口模拟：3→5 只展示假设资格变化，不请求后端、不修改配置或 Trace', async ({ page }) => {
  await setupPage(page)
  const calls = await installDiagnosisRoute(page)
  await installTraceRoutes(page, { list: VISUAL_TRACES })
  const apiMethods: string[] = []
  page.on('request', (request) => {
    if (request.url().includes('/api/')) apiMethods.push(`${request.method()} ${new URL(request.url()).pathname}`)
  })
  await page.goto('/traces?trace_id=trace-t16')
  const panel = page.getByTestId('diagnosis-panel')
  await panel.getByTestId('diagnosis-call-select').selectOption('call:r1')
  await panel.getByTestId('diagnosis-target-select').selectOption(T16_TARGET)
  await panel.getByTestId('diagnosis-run').click()
  await expect(panel.getByTestId('diagnosis-conclusion')).toBeVisible()

  const simulation = panel.getByTestId('diagnosis-simulation')
  await expect(simulation).toBeVisible()
  await expect(simulation).toContainText('假设模拟 · 不写回配置或 Trace')
  const result = panel.getByTestId('diagnosis-simulation-result')
  await expect(result).toHaveAttribute('data-eligible', 'false')
  await expect(panel.getByTestId('diagnosis-simulation-input')).toHaveValue('3')
  await expect(result).toContainText('仍在窗口外')

  await panel.getByTestId('diagnosis-simulation-input').fill('5')
  await expect(result).toHaveAttribute('data-eligible', 'true')
  await expect(result).toContainText('进入重排资格范围')
  await expect(result).not.toContainText('答案改善')
  await expect(panel.getByTestId('diagnosis-simulation-caveat')).toContainText(
    '不修改实际配置或 Trace'
  )
  await expect(panel.getByTestId('diagnosis-simulation-caveat')).toContainText('不代表答案改善')

  // 模拟只发生在浏览器展示层：没有额外诊断请求，也没有任何配置/Trace 写请求
  expect(calls).toHaveLength(1)
  const writeRequests = apiMethods.filter(
    (entry) =>
      entry.startsWith('PUT ') ||
      entry.startsWith('PATCH ') ||
      entry.startsWith('DELETE ') ||
      (entry.startsWith('POST ') && !entry.includes('/diagnosis'))
  )
  expect(writeRequests).toEqual([])
})

test('多调用歧义与 partial：unknown 展示可用调用并可选择；选定调用后展示 partial 证据', async ({ page }) => {
  await setupPage(page)
  const calls = await installDiagnosisRoute(page)
  await installTraceRoutes(page)
  await page.goto('/traces?trace_id=trace-7a-multi')
  const panel = page.getByTestId('diagnosis-panel')
  await expect(panel).toBeVisible()
  await panel.getByTestId('diagnosis-run').click()
  await expect(panel.getByTestId('diagnosis-conclusion')).toHaveAttribute('data-conclusion', 'unknown')
  await expect(panel.getByTestId('diagnosis-conclusion-headline')).toHaveText(
    '无法确定根因（unknown）'
  )
  await expect(panel.getByTestId('diagnosis-conclusion-subline')).toContainText('多调用未指定')
  await expect(panel.getByTestId('diagnosis-provenance')).toContainText('未绑定历史版本')
  await expect(panel.getByTestId('diagnosis-provenance')).toContainText('检索调用未唯一解析')
  const available = panel.locator('[data-testid="diagnosis-available-retrieval"]')
  await expect(available).toHaveCount(3)
  expect(calls[0].body.retrieval_id).toBeUndefined()

  await available.nth(1).click()
  await expect(panel.getByTestId('diagnosis-call-select')).toHaveValue('call:r2')
  await panel.getByTestId('diagnosis-run').click()
  await expect(panel.getByTestId('diagnosis-conclusion')).toHaveAttribute('data-conclusion', 'first_missing')
  await expect(panel.getByTestId('diagnosis-conclusion')).toHaveAttribute('data-evidence-status', 'partial')
  await expect(panel.getByTestId('diagnosis-conclusion-subline')).toContainText('证据不完整（partial）')
  await expect(panel.getByTestId('diagnosis-completeness')).toContainText('q1_rerank')
  await expect(panel.getByTestId('diagnosis-completeness-status')).toContainText('证据不完整')
  expect(calls[1].body).toMatchObject({ retrieval_id: 'r2', document_id: 'same-doc', chunk_index: 0 })
})

test('HTTP 409：显式未来版本展示冲突详情，不展示历史归因；清空版本后可重试', async ({ page }) => {
  await setupPage(page)
  const calls = await installDiagnosisRoute(page)
  await installTraceRoutes(page, { list: VISUAL_TRACES })
  await page.goto('/traces?trace_id=trace-t16')
  const panel = page.getByTestId('diagnosis-panel')
  await panel.getByTestId('diagnosis-call-select').selectOption('call:r1')
  await panel.getByTestId('diagnosis-target-select').selectOption(T16_TARGET)
  await panel.getByTestId('diagnosis-version-input').fill('2')
  await panel.getByTestId('diagnosis-run').click()
  await expect(panel.getByTestId('diagnosis-conflict')).toBeVisible()
  await expect(panel.getByTestId('diagnosis-conflict')).toContainText('HTTP 409')
  await expect(panel.getByTestId('diagnosis-conflict')).toContainText(
    'document_version_not_established_at_trace_time'
  )
  await expect(panel.getByTestId('diagnosis-conflict')).toContainText('completed_after_trace')
  await expect(panel.getByTestId('diagnosis-conflict')).toContainText('v2')
  await expect(panel.getByTestId('diagnosis-conflict')).toContainText('未执行历史归因')
  await expect(panel.getByTestId('diagnosis-conclusion')).toHaveCount(0)
  expect(calls[0].body.document_version).toBe(2)

  await panel.getByTestId('diagnosis-version-input').fill('')
  await panel.getByTestId('diagnosis-run').click()
  await expect(panel.getByTestId('diagnosis-conflict')).toHaveCount(0)
  await expect(panel.getByTestId('diagnosis-conclusion')).toHaveAttribute('data-conclusion', 'first_missing')
  expect(calls[1].body.document_version).toBeUndefined()
})

test('历史无证据记录：手动目标请求返回 unknown，不伪造阶段或根因', async ({ page }) => {
  await setupPage(page)
  const calls = await installDiagnosisRoute(page)
  await installTraceRoutes(page, { list: VISUAL_TRACES, details: VISUAL_TRACE_DETAILS })
  await page.goto('/traces?trace_id=trace-old-01')
  const panel = page.getByTestId('diagnosis-panel')
  await expect(panel).toBeVisible()
  await expect(panel.getByTestId('diagnosis-manual-target')).toContainText('历史记录')
  await panel.getByTestId('diagnosis-document-id').fill('doc-old')
  await panel.getByTestId('diagnosis-chunk-key').fill('doc-old#0')
  await panel.getByTestId('diagnosis-run').click()
  await expect(panel.getByTestId('diagnosis-conclusion')).toHaveAttribute('data-conclusion', 'unknown')
  await expect(panel.getByTestId('diagnosis-conclusion-subline')).toContainText('证据未记录检索调用')
  await expect(panel.getByTestId('diagnosis-completeness')).toContainText('证据不足')
  await expect(panel.getByTestId('diagnosis-stage-flow')).toContainText('后端未返回阶段观测记录')
  await expect(panel.getByTestId('diagnosis-simulation')).toHaveCount(0)
  expect(calls[0].body).toMatchObject({ document_id: 'doc-old', chunk_key: 'doc-old#0' })
})

test('迟到响应：切换 Trace 后旧诊断结果不覆盖新记录', async ({ page }) => {
  await setupPage(page)
  const calls = await installDiagnosisRoute(page, { delayT16Ms: 900 })
  await installTraceRoutes(page, { list: VISUAL_TRACES, details: VISUAL_TRACE_DETAILS })
  await page.goto('/traces?trace_id=trace-t16')
  const panel = page.getByTestId('diagnosis-panel')
  await panel.getByTestId('diagnosis-call-select').selectOption('call:r1')
  await panel.getByTestId('diagnosis-target-select').selectOption(T16_TARGET)
  const lateResponse = page.waitForResponse((response) =>
    response.url().includes('/api/traces/trace-t16/diagnosis')
  )
  await panel.getByTestId('diagnosis-run').click()
  await expect(panel.getByTestId('diagnosis-loading')).toBeVisible()

  // 请求尚未返回时切换到旧记录
  await page.getByTestId('trace-open-trace-old-01').click()
  await expect(page).toHaveURL(/trace_id=trace-old-01/)
  await expect(page.getByTestId('trace-detail')).toContainText('RAG 原理讨论中知识库命中了哪些内容？')
  // 等迟到响应返回并确认新记录页面没有任何 T16 诊断结论
  await lateResponse
  expect(calls).toHaveLength(1)
  await expect(page.getByTestId('diagnosis-conclusion')).toHaveCount(0)
  await expect(page.getByTestId('diagnosis-conclusion-headline')).toHaveCount(0)
})
