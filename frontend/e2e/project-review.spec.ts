/**
 * VIS-6 项目交接页端到端验收（route mock，不依赖真实后端/模型）。
 *
 * 覆盖：
 * 1. 完整报告：首屏核心结论、中文状态与原因、配置声明/观察对照、检查项↔证据联动；
 * 2. 换缺快照报告：不沿用旧状态、旧证据与旧问答；
 * 3. 模型切换新建会话与请求字段完整性；
 * 4. 201 条记录：首屏定位决定性失败、证据裁剪说明与分页；
 * 5. 结论/引用定位证据与返回（恢复筛选、选中项与焦点）；
 * 6. 窄屏 390×844：列表进入详情并返回恢复筛选、滚动位置与焦点；
 * 7. 报告切换中迟到响应隔离与非法报告清理；
 * 8. 窄屏布局无水平溢出。
 */
import { expect, test } from '@playwright/test'
import { installMocks } from './fixtures'
import { FULL_REPORT, MISSING_REPORT } from './project-reports'

const HEAD = 'b593c41d4dfc107427ee674a312c3723b90b24b5'

function reportFile(name: string, payload: object) {
  return {
    name,
    mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify(payload)),
  }
}

const MODELS_AVAILABLE = {
  available: true,
  reason: null,
  default_model_id: 'model-a',
  models: [
    { id: 'model-a', display_name: '本地模型 A', local: true, is_default: true },
    { id: 'model-b', display_name: '本地模型 B', local: true },
  ],
  policy: { local_only: true, external_fallback_allowed: false },
}

function conversationResponse(payload: Record<string, unknown>, conversationId: string) {
  return {
    conversation_id: conversationId,
    project_id: payload.project_id,
    snapshot_id: payload.snapshot_id,
    report_id: payload.report_id ?? null,
    evidence: payload.evidence ?? [],
    model: {
      id: payload.model_id ?? 'model-a',
      display_name: payload.model_id === 'model-b' ? '本地模型 B' : '本地模型 A',
      local: true,
    },
    policy: { local_only: true, external_fallback_allowed: false },
    created_at: '2026-12-26T10:00:00+08:00',
  }
}

function answerResponse(overrides: Record<string, unknown> = {}) {
  return {
    conversation_id: 'conv-1',
    turn_id: 'turn-1',
    sequence: 1,
    status: 'ok',
    answer: '源码与镜像提交一致 [E-RUNTIME-VERSION-1]。',
    accepted: true,
    action: 'answer_with_citations',
    accept_unsupported_claims: false,
    preserve_verifiable_evidence: true,
    missing_evidence_hint: false,
    cited_ids: ['E-RUNTIME-VERSION-1'],
    rejected_ids: [],
    citations: [
      {
        id: 'E-RUNTIME-VERSION-1',
        kind: 'git_version',
        locator: 'runtime_snapshot#/git',
      },
    ],
    evidence: [],
    reason: null,
    model: null,
    trace_id: 'trace-e2e',
    created_at: '2026-12-26T10:00:01+08:00',
    ...overrides,
  }
}

test.beforeEach(async ({ page }) => {
  await installMocks(page)
  await page.route(/\/api\/project-assistant\/models$/, (route) =>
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
})

test('导入完整报告：首屏结论、中文状态/原因、配置对照与检查项证据联动，换缺快照报告不沿用旧状态', async ({
  page,
}) => {
  await page.goto('/project-review')
  await expect(page.getByTestId('empty-state')).toBeVisible()
  await expect(page.locator('main h1').first()).toHaveText('项目交接')

  // 完整报告
  await page
    .getByTestId('report-file-input')
    .setInputFiles(reportFile('full-report.json', FULL_REPORT))
  await expect(page.getByTestId('report-meta')).toContainText('退出码 1 · issues')
  await expect(page.getByTestId('report-meta')).toContainText('m2-05-full-e2e')
  await expect(page.getByTestId('report-meta')).toContainText('合成快照')
  await expect(page.getByTestId('synthetic-warning')).toBeVisible()
  await expect(page.getByTestId('scope-card')).toContainText(HEAD)

  // 首屏核心结论 + 首个待处理事项 + 中文异常原因
  await expect(page.getByTestId('core-conclusion-headline')).toHaveText(
    '证据缺口 2 项，1 项检查未通过，2 项证据不足'
  )
  await expect(page.getByTestId('first-pending')).toContainText('RUNTIME-CONFIG')
  await expect(page.getByTestId('first-pending')).toContainText('存在分歧')
  await expect(page.getByTestId('first-pending-reason')).toContainText(
    '部署声明值与运行观察值不一致'
  )

  // 检查项列表：中文状态标签 + 原始检查标识
  const runtime = page.getByTestId('group-runtime')
  await expect(runtime).toContainText('RUNTIME-CONFIG')
  await expect(runtime).toContainText('KB_HYBRID_RERANK_TOP_K 冲突')
  await expect(runtime).toContainText('部署声明 5')
  await expect(runtime).toContainText('运行快照 3')
  await expect(runtime).toContainText('RUNTIME-CONTAINERS')
  await expect(runtime).toContainText('容器未运行')
  await expect(runtime).toContainText('不自动启动')
  await expect(runtime).toContainText('端到端可用性未知')
  await expect(runtime).toContainText('不能声称本次集成检查通过')
  await expect(page.getByTestId('check-item-runtime-RUNTIME-CONFIG')).toContainText('存在分歧')
  await expect(page.getByTestId('check-item-runtime-RUNTIME-PROBES')).toContainText('未知')
  await expect(page.getByTestId('check-item-runtime-RUNTIME-CONTAINERS')).toContainText('已跳过')
  await expect(page.getByTestId('check-item-runtime-RUNTIME-VERSION')).toContainText('已核实')

  // 默认选中 RUNTIME-CONFIG：两列对照 + 中文原因 + 两个证据来源
  const detail = page.getByTestId('check-detail')
  await expect(detail).toContainText('RUNTIME-CONFIG')
  const comparison = page.getByTestId('comparison')
  await expect(comparison).toContainText('配置声明与观察值对照')
  await expect(comparison.getByTestId('comparison-declared')).toHaveText('5')
  await expect(comparison.getByTestId('comparison-observed')).toHaveText('3')
  await expect(comparison.getByTestId('comparison-result')).toContainText(
    '两值不一致，实际生效值待核实'
  )
  await expect(page.getByTestId('check-reason')).toContainText('部署声明值与运行观察值不一致')
  const evidence = page.getByTestId('evidence-list')
  await expect(evidence).toContainText('runtime_snapshot#/deployment_declaration')
  await expect(evidence).toContainText('runtime_snapshot#/runtime_observation')
  await expect(evidence).toContainText('E-RUNTIME-CONFIG-1')
  await expect(evidence).toContainText('E-RUNTIME-CONFIG-2')

  // 旧文档失效：切换检查项后详情与证据联动
  const handoff = page.getByTestId('group-handoff')
  await expect(handoff).toContainText('HANDOFF-1')
  await expect(handoff).toContainText('H-OLD')
  await expect(handoff).toContainText('H-NEW')
  await expect(handoff).toContainText('无需重建')
  await expect(handoff).toContainText('撤销')
  await page.getByTestId('check-item-handoff-HANDOFF-1').click()
  await expect(page.getByTestId('check-item-handoff-HANDOFF-1')).toHaveAttribute(
    'data-selected',
    'true'
  )
  await expect(detail).toContainText('当前记录 H-NEW')
  await expect(detail).toContainText('历史记录 H-OLD')
  await expect(detail).toContainText('无需重建')
  await expect(evidence).toContainText('docs/handoff-old.md#L3')
  await expect(evidence).toContainText('docs/handoff-new.md#L3-L4')
  await expect(evidence).toContainText('E-HO-1')
  await expect(evidence).toContainText('E-HO-2')

  // 测试记录：切换到 RUNTIME-TESTS 后证据联动到 test_summary
  await page.getByTestId('check-item-runtime-RUNTIME-TESTS').click()
  await expect(detail).toContainText('测试记录 #1')
  await expect(detail).toContainText('m2-05-local')
  await expect(evidence).toContainText('test_summary#/records/1')
  await expect(evidence).toContainText('E-RUNTIME-TESTS-1')

  // 全部证据列表保留完整条目
  await expect(page.getByTestId('all-evidence')).toContainText('E-RUNTIME-VERSION-1')
  await expect(page.getByTestId('all-evidence')).toContainText('E-HO-2')

  // 模型不可用仍可看完整报告
  await page.getByTestId('open-qa-panel').click()
  await expect(page.getByTestId('qa-model-status')).toContainText('本地模型当前不可用')
  await expect(page.getByTestId('report-meta')).toBeVisible()
  await expect(page.getByTestId('group-runtime')).toBeVisible()

  // 换成缺少快照的报告：不沿用旧状态
  await page
    .getByTestId('report-file-input')
    .setInputFiles(reportFile('missing-report.json', MISSING_REPORT))
  await expect(page.getByTestId('report-meta')).toContainText('退出码 0 · ok')
  await expect(page.getByTestId('report-meta')).toContainText('m2-05-missing-e2e')
  await expect(page.getByTestId('synthetic-warning')).toHaveCount(0)
  await expect(page.getByTestId('core-conclusion-headline')).toContainText('报告未提供检查项')
  await expect(page.getByTestId('group-runtime')).toContainText('（未提供）')
  await expect(page.getByTestId('group-runtime')).not.toContainText('RUNTIME-CONFIG')
  await expect(page.getByTestId('group-runtime')).not.toContainText('容器未运行')
  await expect(page.getByTestId('group-handoff')).toContainText('（未提供）')
  await expect(page.getByTestId('group-handoff')).not.toContainText('HANDOFF-1')
  await expect(page.getByTestId('evidence-list')).toContainText('报告未包含检查证据条目')
  const bodyText = await page.locator('body').innerText()
  expect(bodyText).not.toContain('KB_HYBRID_RERANK_TOP_K 冲突')
  expect(bodyText).not.toContain('H-OLD')
  expect(bodyText).not.toContain('HANDOFF-1')
  expect(bodyText).not.toContain('容器未运行')
  expect(bodyText).not.toContain('m2-05-full-e2e')

  // 追问面板随报告重置（先收起，重新打开无上一份证据）
  await expect(page.getByTestId('qa-panel')).toHaveCount(0)
  await page.getByTestId('open-qa-panel').click()
  await expect(page.getByTestId('qa-no-evidence')).toContainText('报告未包含可引用证据对象')
  await expect(page.getByTestId('qa-answers')).toHaveCount(0)
})

test('切换本地模型后新建会话，且创建会话请求保留版本/容器/测试关键字段', async ({
  page,
}) => {
  const created: Array<Record<string, unknown>> = []
  const asked: string[] = []
  await page.route(/\/api\/project-assistant\/models$/, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(MODELS_AVAILABLE),
    })
  )
  await page.route(/\/api\/project-assistant\/conversations$/, async (route) => {
    const payload = route.request().postDataJSON() as Record<string, unknown>
    created.push(payload)
    const conversationId = `conv-${created.length}`
    await route.fulfill({
      status: 201,
      contentType: 'application/json',
      body: JSON.stringify(conversationResponse(payload, conversationId)),
    })
  })
  await page.route(/\/api\/project-assistant\/conversations\/[^/]+\/turns$/, async (route) => {
    asked.push(route.request().url())
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(answerResponse({ turn_id: `turn-${asked.length}` })),
    })
  })

  await page.goto('/project-review')
  await page
    .getByTestId('report-file-input')
    .setInputFiles(reportFile('full-report.json', FULL_REPORT))
  await page.getByTestId('open-qa-panel').click()
  await expect(page.getByTestId('qa-model-select')).toHaveValue('model-a')

  await page.getByTestId('qa-question').fill('当前容器运行了吗？')
  await page.getByTestId('qa-ask').click()
  await expect(page.getByTestId('qa-answer')).toHaveCount(1)
  expect(created).toHaveLength(1)
  expect(created[0].model_id).toBe('model-a')
  const evidenceById = new Map(
    (created[0].evidence as Array<Record<string, unknown>>).map((item) => [item.id, item])
  )
  expect(evidenceById.get('E-RUNTIME-VERSION-1')).toMatchObject({
    source_head: HEAD,
    image_commit: HEAD,
  })
  expect(evidenceById.get('E-RUNTIME-CONTAINERS-1')).toMatchObject({
    mode: 'on_demand',
    running: 0,
    services: '无',
    synthetic: true,
  })
  expect(evidenceById.get('E-RUNTIME-TESTS-1')).toMatchObject({
    unit: 'passed',
    integration: 'skipped',
  })

  await page.getByTestId('qa-model-select').selectOption('model-b')
  await expect(page.getByTestId('qa-answer')).toHaveCount(0)
  await page.getByTestId('qa-question').fill('源码和镜像一致吗？')
  await page.getByTestId('qa-ask').click()
  await expect(page.getByTestId('qa-answer')).toHaveCount(1)
  expect(created).toHaveLength(2)
  expect(created[1].model_id).toBe('model-b')
  expect(asked).toHaveLength(2)
  expect(asked[0]).toContain('/conversations/conv-1/turns')
  expect(asked[1]).toContain('/conversations/conv-2/turns')
})

test('201 条记录：首屏定位决定性失败，证据裁剪说明与分页', async ({ page }) => {
  const records = Array.from({ length: 201 }, (_, index) => ({
    index,
    run_id: `run-${index}`,
    observed_at: `2026-12-26T01:${String(index % 60).padStart(2, '0')}:00+08:00`,
    commit: HEAD,
    environment: index === 200 ? 'ci' : 'local',
    status: index === 200 ? 'failed' : 'passed',
    unit: index === 200 ? 'failed' : 'passed',
    integration: index === 200 ? 'failed' : 'passed',
  }))
  const evidence = records.map((record) => ({
    id: `E-RT-${record.index + 1}`,
    kind: 'test_record',
    locator: `test_summary#/records/${record.index}`,
    run_id: record.run_id,
    observed_at: record.observed_at,
    commit: record.commit,
    environment: record.environment,
    status: record.status,
    unit: record.unit,
    integration: record.integration,
  }))
  const bigReport = {
    ...FULL_REPORT,
    report_id: 'm2-05-e2e-201',
    run_id: 'm2-05-201-e2e',
    runtime_checks: {
      runtime_snapshot: { snapshot_id: 'm2-05-demo-runtime', synthetic: true },
      test_summary: { synthetic: true, record_count: 201 },
      summary: { ok: 0, issue: 1, unknown: 0, skipped: 0 },
      checks: [
        {
          id: 'RUNTIME-TESTS',
          status: 'issue',
          summary: '最新集成检查失败：第 200 条记录 integration=failed',
          reason: 'integration_failed',
          next: '修复失败测试后重跑',
          records,
          evidence_ids: evidence.map((item) => item.id),
        },
      ],
      evidence,
    },
    issues: [
      {
        id: 'RUNTIME-TESTS',
        source: 'runtime_check',
        summary: '最新集成检查失败',
        reason: 'integration_failed',
      },
    ],
  }

  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/project-review')
  await page
    .getByTestId('report-file-input')
    .setInputFiles(reportFile('big-report.json', bigReport))

  // 首屏即可定位关键失败
  await expect(page.getByTestId('core-conclusion-headline')).toContainText('1 项检查未通过')
  await expect(page.getByTestId('first-pending')).toContainText('RUNTIME-TESTS')
  await expect(page.getByTestId('first-pending')).toContainText('第 200 条记录 integration=failed')
  await expect(page.getByTestId('check-item-runtime-RUNTIME-TESTS')).toHaveAttribute(
    'data-selected',
    'true'
  )
  await expect(page.getByTestId('extra-pager')).toContainText('共 201 条')
  const firstPage = page.getByTestId('check-extra-lines')
  await expect(firstPage).toContainText('测试记录 #200')
  await expect(firstPage).toContainText('run-200')
  await expect(firstPage).not.toContainText('测试记录 #0：')
  // 证据详情展示前 20 条并明确标注裁剪，不把缺省条目当作不存在
  await expect(page.getByTestId('evidence-list')).toContainText(
    '本项证据（第 1 / 11 页，共 201 条）'
  )
  await expect(page.getByTestId('evidence-pager')).toBeVisible()
  await expect(page.getByTestId('evidence-item-E-RT-201')).toContainText(
    'test_summary#/records/200'
  )
  await expect(page.getByTestId('evidence-item-E-RT-1')).toHaveCount(0)
  await expect(page.getByTestId('all-evidence')).toContainText('test_summary#/records/200')
  await page.getByTestId('extra-next').click()
  await expect(page.getByTestId('extra-pager')).toContainText('第 2 / 21 页')
  await expect(firstPage).toContainText('测试记录 #')
  await expect(firstPage).not.toContainText('测试记录 #200')
})

test('从结论查看证据与从追问引用定位证据，返回后恢复筛选、选中项与焦点', async ({ page }) => {
  await page.route(/\/api\/project-assistant\/models$/, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(MODELS_AVAILABLE),
    })
  )
  await page.route(/\/api\/project-assistant\/conversations$/, async (route) => {
    const payload = route.request().postDataJSON() as Record<string, unknown>
    await route.fulfill({
      status: 201,
      contentType: 'application/json',
      body: JSON.stringify(conversationResponse(payload, 'conv-locate')),
    })
  })
  await page.route(/\/api\/project-assistant\/conversations\/[^/]+\/turns$/, async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(
        answerResponse({
          conversation_id: 'conv-locate',
          answer: '旧记录已被新记录撤销 [E-HO-1]，版本一致 [E-RUNTIME-VERSION-1]。',
          cited_ids: ['E-HO-1', 'E-RUNTIME-VERSION-1'],
          citations: [
            { id: 'E-HO-1', kind: 'handoff_record', locator: 'docs/handoff-old.md#L3' },
            { id: 'E-RUNTIME-VERSION-1', kind: 'git_version', locator: 'runtime_snapshot#/git' },
          ],
        })
      ),
    })
  })

  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/project-review')
  await page
    .getByTestId('report-file-input')
    .setInputFiles(reportFile('full-report.json', FULL_REPORT))

  // 1) 结论「查看证据」：高亮首个待处理项的第一条证据，返回后焦点回到触发按钮
  await page.getByTestId('view-first-evidence').click()
  await expect(page.getByTestId('evidence-item-E-RUNTIME-CONFIG-1')).toHaveAttribute(
    'data-located',
    'true'
  )
  await expect(page.getByTestId('return-from-evidence')).toBeVisible()
  await page.getByTestId('return-from-evidence').click()
  await expect(page.getByTestId('evidence-item-E-RUNTIME-CONFIG-1')).not.toHaveAttribute(
    'data-located',
    'true'
  )
  await expect(page.getByTestId('view-first-evidence')).toBeFocused()
  await expect(page.getByTestId('return-from-evidence')).toHaveCount(0)

  // 2) 待核实范围下，从追问引用定位到被筛选隐藏的 ok 检查项
  await page.getByTestId('filter-pending').click()
  await expect(page.getByTestId('filter-pending')).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByTestId('check-item-handoff-HANDOFF-1')).toHaveCount(0)
  await page.getByTestId('open-qa-panel').click()
  await page.getByTestId('qa-question').fill('旧记录还有效吗？')
  await page.getByTestId('qa-ask').click()
  await expect(page.getByTestId('qa-answer')).toHaveCount(1)
  await expect(page.getByTestId('qa-answer')).toContainText('已核实')

  await page.getByTestId('qa-citation-locate-E-HO-1').click()
  // 定位时自动切回全部，选中 HANDOFF-1 并高亮 E-HO-1
  await expect(page.getByTestId('filter-all')).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByTestId('check-item-handoff-HANDOFF-1')).toHaveAttribute(
    'data-selected',
    'true'
  )
  await expect(page.getByTestId('evidence-item-E-HO-1')).toHaveAttribute('data-located', 'true')
  await expect(page.getByTestId('check-detail')).toContainText('E-HO-1')

  // 返回恢复原筛选、原选中项与焦点，回答仍保留
  await page.getByTestId('return-from-evidence').click()
  await expect(page.getByTestId('filter-pending')).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByTestId('check-item-runtime-RUNTIME-CONFIG')).toHaveAttribute(
    'data-selected',
    'true'
  )
  await expect(page.getByTestId('evidence-item-E-HO-1')).toHaveCount(0)
  await expect(page.getByTestId('return-from-evidence')).toHaveCount(0)
  await expect(page.getByTestId('qa-citation-locate-E-HO-1')).toBeFocused()
  await expect(page.getByTestId('qa-answer')).toHaveCount(1)
})

test('窄屏 390×844：列表进入详情并返回恢复筛选、滚动位置与焦点，无水平溢出', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/project-review')
  await page
    .getByTestId('report-file-input')
    .setInputFiles(reportFile('full-report.json', FULL_REPORT))

  const workspace = page.locator('[data-layout]')
  await expect(workspace).toHaveAttribute('data-layout', 'narrow')
  await expect(page.getByTestId('check-list-pane')).toBeVisible()
  await expect(page.getByTestId('check-detail-pane')).toBeHidden()

  // 切到待核实范围，验证返回后筛选保持
  await page.getByTestId('filter-pending').click()
  await expect(page.getByTestId('check-item-handoff-HANDOFF-1')).toHaveCount(0)

  const target = page.getByTestId('check-item-runtime-RUNTIME-TESTS')
  await target.scrollIntoViewIfNeeded()
  const beforeScroll = await page
    .getByTestId('review-scroll')
    .evaluate((el) => (el as HTMLElement).scrollTop)
  expect(beforeScroll).toBeGreaterThan(0)
  await target.click()

  await expect(workspace).toHaveAttribute('data-mobile-detail', 'true')
  await expect(page.getByTestId('check-list-pane')).toBeHidden()
  await expect(page.getByTestId('check-detail-pane')).toBeVisible()
  await expect(page.getByTestId('detail-heading')).toContainText('RUNTIME-TESTS')
  await expect(page.getByTestId('detail-heading')).toBeFocused()

  // 返回列表：恢复筛选、选中项、滚动位置与焦点
  await page.getByTestId('back-to-list').click()
  await expect(workspace).toHaveAttribute('data-mobile-detail', 'false')
  await expect(page.getByTestId('check-list-pane')).toBeVisible()
  await expect(page.getByTestId('check-detail-pane')).toBeHidden()
  await expect(page.getByTestId('filter-pending')).toHaveAttribute('aria-pressed', 'true')
  await expect(target).toHaveAttribute('data-selected', 'true')
  await expect(target).toBeFocused()
  const afterScroll = await page
    .getByTestId('review-scroll')
    .evaluate((el) => (el as HTMLElement).scrollTop)
  expect(Math.abs(afterScroll - beforeScroll)).toBeLessThanOrEqual(2)

  const overflow = await page.evaluate(
    () => Math.max(0, document.documentElement.scrollWidth - window.innerWidth)
  )
  expect(overflow).toBe(0)
})

test('报告切换中迟到响应隔离：旧问答不写回新报告，非法报告清空旧状态', async ({ page }) => {
  await page.route(/\/api\/project-assistant\/models$/, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(MODELS_AVAILABLE),
    })
  )
  await page.route(/\/api\/project-assistant\/conversations$/, async (route) => {
    const payload = route.request().postDataJSON() as Record<string, unknown>
    await route.fulfill({
      status: 201,
      contentType: 'application/json',
      body: JSON.stringify(conversationResponse(payload, 'conv-delayed')),
    })
  })
  let releaseTurn!: () => void
  const turnGate = new Promise<void>((resolve) => {
    releaseTurn = resolve
  })
  let markTurnArrived!: () => void
  const turnArrived = new Promise<void>((resolve) => {
    markTurnArrived = resolve
  })
  let markTurnDone!: () => void
  const turnDone = new Promise<void>((resolve) => {
    markTurnDone = resolve
  })
  await page.route(/\/api\/project-assistant\/conversations\/[^/]+\/turns$/, async (route) => {
    markTurnArrived()
    await turnGate
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(
        answerResponse({ answer: '旧报告的迟到回答 [E-RUNTIME-VERSION-1]。' })
      ),
    })
    markTurnDone()
  })

  await page.goto('/project-review')
  await page
    .getByTestId('report-file-input')
    .setInputFiles(reportFile('full-report.json', FULL_REPORT))
  await page.getByTestId('open-qa-panel').click()
  await expect(page.getByTestId('qa-model-select')).toHaveValue('model-a')
  await page.getByTestId('qa-question').fill('旧报告问题')
  await page.getByTestId('qa-ask').click()
  await turnArrived

  // 旧回答尚未返回时切换报告
  await page
    .getByTestId('report-file-input')
    .setInputFiles(reportFile('missing-report.json', MISSING_REPORT))
  await expect(page.getByTestId('report-meta')).toContainText('m2-05-missing-e2e')
  await expect(page.getByTestId('qa-panel')).toHaveCount(0)
  await expect(page.getByTestId('qa-answers')).toHaveCount(0)

  // 旧回答迟到返回：不得写入新报告
  releaseTurn()
  await turnDone
  await expect(page.getByTestId('qa-panel')).toHaveCount(0)
  const bodyAfterLate = await page.locator('body').innerText()
  expect(bodyAfterLate).not.toContain('旧报告的迟到回答')
  await expect(page.getByTestId('qa-answers')).toHaveCount(0)
  await page.getByTestId('open-qa-panel').click()
  await expect(page.getByTestId('qa-no-evidence')).toBeVisible()
  await expect(page.getByTestId('qa-answers')).toHaveCount(0)
  await expect(page.getByTestId('qa-question')).toHaveValue('')

  // 非法报告：清空旧报告并提示错误
  await page
    .getByTestId('report-file-input')
    .setInputFiles({
      name: 'bad.json',
      mimeType: 'application/json',
      buffer: Buffer.from('{not-json'),
    })
  await expect(page.getByTestId('import-error')).toContainText('不是有效的 JSON')
  await expect(page.getByTestId('empty-state')).toBeVisible()
  await expect(page.getByTestId('report-meta')).toHaveCount(0)
})
