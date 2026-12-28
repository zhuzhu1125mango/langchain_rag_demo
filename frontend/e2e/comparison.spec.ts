/**
 * VIS-7C 单变量对照 E2E（本地导入只读报告，不执行模型/不改配置/Trace）。
 *
 * 覆盖：T20 逐题一升一降、T19 旧报告拒绝因果归因、结构化单变量对照计数与分母、
 * 多变量变更拒绝、复用/跳过/失败/未运行/不可比原因、题目+轮次对齐、错误输入与移动端无溢出。
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { expect, test, type Page } from '@playwright/test'
import { installVisualMocks } from './visual-fixtures'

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

const T20_AB_SUMMARY = {
  schema_version: 1,
  fixture: 'fixture-v1',
  synthetic: true,
  adjustment: 'single switch adjustment',
  mean_before: 'unchanged',
  per_question: [
    { question_id: 'Q-a', delta: 'improved', before: 'miss', after: 'hit', evidence: 'trace:synthetic-a' },
    { question_id: 'Q-b', delta: 'regressed', before: 'hit', after: 'miss', evidence: 'trace:synthetic-b' }
  ],
  exportable_confirmed_regression_sample: true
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

const STRUCTURED_MULTI_VARIABLE = {
  ...STRUCTURED_SINGLE_VARIABLE,
  report_id: 't20-structured-multi',
  title: '同时改变两个变量的对照',
  variant: {
    label: 'variant',
    effective_switches: { KB_RERANK_ENABLED: true, TOP_K: 5 }
  }
}

async function setupPage(page: Page, width = 1440, height = 900): Promise<void> {
  await page.setViewportSize({ width, height })
  await installVisualMocks(page, 'light')
}

async function importReport(page: Page, name: string, data: unknown): Promise<void> {
  await page.getByTestId('comparison-file-input').setInputFiles({
    name,
    mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify(data))
  })
}

test('T20 配置调整摘要：均分不变仍展示逐题一升一降，并标明不可归因原因', async ({ page }) => {
  await setupPage(page)
  await page.goto('/comparison')
  await expect(page.getByTestId('app-page-header-title')).toHaveText('单变量对照')
  await expect(page.getByTestId('comparison-empty')).toBeVisible()
  await importReport(page, 'config_ab_v1.json', T20_AB_SUMMARY)

  await expect(page.getByTestId('comparison-status')).toHaveAttribute('data-comparable', 'false')
  await expect(page.getByTestId('comparison-causal-status')).toContainText('拒绝因果归因')
  await expect(page.getByTestId('comparison-improved')).toContainText('1')
  await expect(page.getByTestId('comparison-regressed')).toContainText('1')
  await expect(page.getByTestId('comparison-tied')).toContainText('0')
  await expect(page.getByTestId('comparison-not-run')).toContainText('0')
  await expect(page.getByTestId('comparison-actual-denominator')).toContainText('2')
  await expect(page.getByTestId('comparison-mean-note')).toContainText('均分不变')
  await expect(page.getByTestId('comparison-mean-note')).toContainText(
    '不得以均分不变宣称没有变化'
  )
  await expect(page.getByTestId('comparison-unit-Q-a-r1')).toHaveAttribute('data-delta', 'improved')
  await expect(page.getByTestId('comparison-unit-Q-b-r1')).toHaveAttribute('data-delta', 'regressed')
  await expect(page.getByTestId('comparison-reasons')).toContainText('未记录实际生效开关')
  await expect(page.getByTestId('comparison-reasons')).toContainText('固定题集')
  // 导出动作在 M3-04 接入前不显示
  await expect(page.getByTestId('comparison-export-note')).toContainText('不显示导出按钮')
  await expect(page.getByRole('button', { name: /导出/ })).toHaveCount(0)
})

test('T19 旧报告：拒绝因果归因，展示 v1/v2 已答分母与分母问题', async ({ page }) => {
  await setupPage(page)
  await page.goto('/comparison')
  await importReport(page, 'legacy_reports_v1.json', T19_LEGACY_REPORT)
  await expect(page.getByTestId('comparison-status')).toHaveAttribute('data-comparable', 'false')
  await expect(page.getByTestId('comparison-causal-status')).toContainText('拒绝因果归因')
  const legacy = page.getByTestId('comparison-legacy-summary')
  await expect(legacy.getByTestId('comparison-legacy-answered-v1')).toContainText('4/10')
  await expect(legacy.getByTestId('comparison-legacy-answered-v2')).toContainText('1/10')
  await expect(legacy.getByTestId('comparison-legacy-denominator-issue')).toContainText(
    '分母问题：存在'
  )
  await expect(legacy.getByTestId('comparison-legacy-difference')).toContainText('2.64')
  await expect(legacy.getByTestId('comparison-legacy-difference')).toContainText('因果归因：拒绝')
  await expect(page.getByTestId('comparison-counts-unavailable')).toContainText(
    '无法计算改善/退化/持平'
  )
  await expect(page.getByTestId('comparison-improved')).toContainText('—')
  await expect(page.getByTestId('comparison-units-empty')).toContainText('旧报告未提供逐题')
  const body = await page.locator('body').innerText()
  expect(body).not.toContain('2.64pp 差异由子查询感知重排导致')
  expect(body).not.toContain('可以确认子查询感知重排带来提升')
  expect(body).not.toContain('归因于子查询感知重排')
  await expect(page.getByRole('button', { name: /导出/ })).toHaveCount(0)
})

test('结构化单变量对照：固定配置一致且仅改变一个变量，展示全部计数与分母', async ({ page }) => {
  await setupPage(page)
  await page.goto('/comparison')
  await importReport(page, 't20-structured.json', STRUCTURED_SINGLE_VARIABLE)
  // 合成教学样例：配置与结果在样本内可比，但仅作样本内单变量算法演示，不支持真实实验归因
  await expect(page.getByTestId('comparison-status')).toHaveAttribute('data-comparable', 'false')
  await expect(page.getByTestId('comparison-attribution-scope')).toContainText('仅合成样本内演示')
  await expect(page.getByTestId('comparison-causal-status')).toContainText('仅合成样本内演示')
  await expect(page.getByTestId('comparison-causal-status')).toContainText('不得作为真实实验结论')
  await expect(page.getByTestId('comparison-causal-status')).toContainText('KB_RERANK_ENABLED')
  await expect(page.getByTestId('comparison-causal-status')).toContainText('false → true')
  await expect(page.getByTestId('comparison-fixed-dataset')).toContainText('project-assistant-v1@v1')
  await expect(page.getByTestId('comparison-fixed-model')).toContainText('qwen-local')
  await expect(page.getByTestId('comparison-fixed-index')).toContainText('idx-3')
  await expect(page.getByTestId('comparison-variable')).toContainText('KB_RERANK_ENABLED')
  await expect(page.getByTestId('comparison-improved')).toHaveAttribute('data-count', '1')
  await expect(page.getByTestId('comparison-regressed')).toHaveAttribute('data-count', '1')
  await expect(page.getByTestId('comparison-tied')).toHaveAttribute('data-count', '2')
  await expect(page.getByTestId('comparison-not-run')).toHaveAttribute('data-count', '2')
  await expect(page.getByTestId('comparison-reused')).toContainText('1')
  await expect(page.getByTestId('comparison-skipped')).toContainText('1')
  await expect(page.getByTestId('comparison-failed')).toContainText('1')
  await expect(page.getByTestId('comparison-incomparable')).toContainText('1')
  await expect(page.getByTestId('comparison-actual-denominator')).toContainText('4')
  await expect(page.getByTestId('comparison-planned')).toContainText('10')
  await expect(page.getByTestId('comparison-denominators')).toContainText(
    '计划 10 题·轮；实际有效分母 4；复用结果 1；跳过 1；失败 1；未运行 2；不可比 1'
  )
  await expect(page.getByTestId('comparison-unit-Q-a-r1')).toHaveAttribute('data-delta', 'improved')
  await expect(page.getByTestId('comparison-unit-Q-b-r1')).toHaveAttribute('data-delta', 'regressed')
  await expect(page.getByTestId('comparison-unit-Q-c-r1')).toHaveAttribute('data-delta', 'tied')
  await expect(page.getByTestId('comparison-unit-Q-d-r1')).toHaveAttribute('data-delta', 'tied')
  await expect(page.getByTestId('comparison-unit-Q-e-r1')).toHaveAttribute('data-delta', 'reused')
  await expect(page.getByTestId('comparison-unit-Q-e-r1')).toContainText('结果复用')
  await expect(page.getByTestId('comparison-unit-Q-f-r1')).toHaveAttribute('data-delta', 'skipped')
  await expect(page.getByTestId('comparison-unit-Q-g-r1')).toHaveAttribute('data-delta', 'failed')
  await expect(page.getByTestId('comparison-unit-Q-h-r1')).toHaveAttribute('data-delta', 'incomparable')
  await expect(page.getByTestId('comparison-unit-Q-h-r1')).toContainText('tokenizer mismatch')
  await expect(page.getByTestId('comparison-unit-Q-i-r1')).toHaveAttribute('data-delta', 'not_run')
  await expect(page.getByTestId('comparison-unit-Q-k-r1')).toHaveAttribute('data-delta', 'not_run')
  await expect(page.getByTestId('comparison-unit-Q-k-r1')).toContainText('计划内未运行')
})

test('多变量变更：拒绝单变量对照与因果归因，仍展示对齐结果', async ({ page }) => {
  await setupPage(page)
  await page.goto('/comparison')
  await importReport(page, 'multi.json', STRUCTURED_MULTI_VARIABLE)
  await expect(page.getByTestId('comparison-status')).toHaveAttribute('data-comparable', 'false')
  await expect(page.getByTestId('comparison-causal-status')).toContainText('拒绝因果归因')
  await expect(page.getByTestId('comparison-reasons')).toContainText('同时改变 2 个实际生效变量')
  await expect(page.getByTestId('comparison-config')).toContainText('未满足单变量对照')
  await expect(page.getByTestId('comparison-improved')).toHaveAttribute('data-count', '1')
  await expect(page.getByTestId('comparison-regressed')).toHaveAttribute('data-count', '1')
})

test('错误输入：非 JSON 与缺少 results 给出错误且不保留旧报告；移动端无横向溢出', async ({ page }) => {
  await setupPage(page, 390, 844)
  await page.goto('/comparison')
  await expect(page.getByTestId('app-page-header-title')).toBeVisible()
  await page.getByTestId('comparison-file-input').setInputFiles({
    name: 'bad.json',
    mimeType: 'application/json',
    buffer: Buffer.from('{not-json')
  })
  await expect(page.getByTestId('comparison-error')).toContainText('不是有效的 JSON')
  await expect(page.getByTestId('comparison-report')).toHaveCount(0)

  await importReport(page, 'missing-results.json', { report_id: 'x' })
  await expect(page.getByTestId('comparison-error')).toContainText('results')

  await importReport(page, 't20-structured.json', STRUCTURED_SINGLE_VARIABLE)
  await expect(page.getByTestId('comparison-error')).toHaveCount(0)
  await expect(page.getByTestId('comparison-status')).toHaveAttribute('data-comparable', 'false')
  await expect(page.getByTestId('comparison-attribution-scope')).toContainText('仅合成样本内演示')
  const overflow = await page.evaluate(() => ({
    doc: document.documentElement.scrollWidth - window.innerWidth,
    view: (document.querySelector('[data-testid="comparison-view"]') as HTMLElement | null)?.scrollWidth
      ? ((document.querySelector('[data-testid="comparison-view"]') as HTMLElement).scrollWidth -
          (document.querySelector('[data-testid="comparison-view"]') as HTMLElement).clientWidth)
      : 0
  }))
  expect(overflow.doc).toBeLessThanOrEqual(1)
  expect(overflow.view).toBeLessThanOrEqual(1)

  // 侧栏入口可导航到单变量对照
  await page.getByRole('button', { name: '打开导航菜单' }).click()
  await expect(page.getByTestId('nav-item-comparison')).toContainText('单变量对照')
})

test('VIS-7Cb：真实 collect_section_scores 转换报告可导入并展示源哈希、题集、模型/索引与执行状态', async ({
  page
}) => {
  await setupPage(page)
  await page.goto('/comparison')
  const convertedPath = resolve(
    process.cwd(),
    'src/utils/__tests__/fixtures/section-scores-converted.json'
  )
  await page.getByTestId('comparison-file-input').setInputFiles(convertedPath)
  await expect(page.getByTestId('comparison-file-name')).toContainText(
    'section-scores-converted.json'
  )
  await expect(page.getByTestId('comparison-source-meta')).toBeVisible()
  await expect(page.getByTestId('comparison-meta-model')).toHaveText('local-model-explicit')
  await expect(page.getByTestId('comparison-meta-index')).toHaveText('idx-desensitized')
  await expect(page.getByTestId('comparison-meta-dataset')).toContainText('desensitized-ds')
  await expect(page.getByTestId('comparison-meta-rounds')).toContainText('2 轮 · 5 题')
  await expect(page.getByTestId('comparison-source-baseline')).toContainText(
    'collect_section_scores.py'
  )
  await expect(page.getByTestId('comparison-source-baseline')).toHaveAttribute(
    'data-sha256',
    /^[0-9a-f]{64}$/
  )
  await expect(page.getByTestId('comparison-source-variant')).toContainText('partial')
  await expect(page.getByTestId('comparison-question-Q1')).toContainText('示例问题一')
  await expect(page.getByTestId('comparison-question-Q5')).toContainText('示例问题五')
  await expect(page.getByTestId('comparison-unit-Q2-r1')).toHaveAttribute('data-delta', 'regressed')
  await expect(page.getByTestId('comparison-unit-Q2-r2')).toHaveAttribute('data-delta', 'improved')
  await expect(page.getByTestId('comparison-unit-Q5-r1')).toHaveAttribute('data-delta', 'failed')
  await expect(page.getByTestId('comparison-actual-denominator')).toContainText('8')
  await expect(page.getByTestId('comparison-planned')).toContainText('10')

  // 缺失固定配置的转换报告：保留未知，不猜测模型/索引
  const unknownPath = resolve(
    process.cwd(),
    'src/utils/__tests__/fixtures/section-scores-converted-unknown.json'
  )
  await page.getByTestId('comparison-file-input').setInputFiles(unknownPath)
  await expect(page.getByTestId('comparison-file-name')).toContainText(
    'section-scores-converted-unknown.json'
  )
  await expect(page.getByTestId('comparison-meta-model')).toHaveText('未记录（未知）')
  await expect(page.getByTestId('comparison-meta-index')).toHaveText('未记录（未知）')
  await expect(page.getByTestId('comparison-meta-dataset')).toHaveText('未记录（未知）')
})

test('M3-03b 转换链：轮次错位拒绝归因、配置漂移阻断、合成来源提示', async ({ page }) => {
  await setupPage(page)
  await page.goto('/comparison')

  const roundPath = resolve(
    process.cwd(),
    'src/utils/__tests__/fixtures/section-scores-chain-round-misaligned.json'
  )
  await page.getByTestId('comparison-file-input').setInputFiles(roundPath)
  await expect(page.getByTestId('comparison-config-level')).toContainText('配置可比：是')
  await expect(page.getByTestId('comparison-results-level')).toContainText('结果可比：否')
  await expect(page.getByTestId('comparison-attribution-level')).toContainText('支持归因：否')
  await expect(page.getByTestId('comparison-actual-denominator')).toContainText('0')
  await expect(page.getByTestId('comparison-improved')).toHaveAttribute('data-count', '0')
  await expect(page.getByTestId('comparison-failed')).toContainText('2')
  await expect(page.getByTestId('comparison-unit-Q1-r1')).toHaveAttribute('data-delta', 'failed')
  await expect(page.getByTestId('comparison-unit-Q1-r2')).toHaveAttribute('data-delta', 'failed')

  const driftPath = resolve(
    process.cwd(),
    'src/utils/__tests__/fixtures/section-scores-chain-topk-drift.json'
  )
  await page.getByTestId('comparison-file-input').setInputFiles(driftPath)
  await expect(page.getByTestId('comparison-config-level')).toContainText('配置可比：否')
  await expect(page.getByTestId('comparison-attribution-level')).toContainText('支持归因：否')
  await expect(page.getByTestId('comparison-reasons')).toContainText('实际生效配置 top_k')
  await expect(page.getByTestId('comparison-meta-conflicts')).toContainText('top_k')

  const mixedPath = resolve(
    process.cwd(),
    'src/utils/__tests__/fixtures/section-scores-chain-source-mixed.json'
  )
  await page.getByTestId('comparison-file-input').setInputFiles(mixedPath)
  await expect(page.getByTestId('comparison-source-kind')).toHaveAttribute('data-source-kind', 'mixed')
  await expect(page.getByTestId('comparison-synthetic-badge')).toContainText('不代表真实效果')
  await expect(page.getByTestId('comparison-source-details')).toContainText('variant：合成数据')
  await expect(page.getByTestId('comparison-meta-conversion')).toContainText('转换器版本')
})
