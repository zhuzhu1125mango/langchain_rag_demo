/**
 * VIS-7A 请求级检索证据与阶段导航 E2E（route mock，不依赖真实后端/模型/生产数据）。
 *
 * 覆盖：
 * 1. T16 v2：列表证据标识、点击/深链打开、调用选择、阶段流程、候选表联动、上下文/配置/回答引用、基础时间线；
 * 2. 截断/降级/零分缺分/未知码：证据裁剪与检索窗口淘汰分开、0 保留、缺分显示未记录；
 * 3. v1 请求级、非法/不支持版本降级提示、历史无证据记录不残留上一请求证据；
 * 4. 多调用（管线 r1 + Agent r2/r3）按 retrieval_id 分开，同标题不同版本/切片不合并；
 * 5. 窄屏 390×844 与平板 768×1024：列表 → 详情 → 返回恢复筛选/滚动/焦点，整页无横向溢出，键盘可操作；
 * 6. 404/403/身份不一致/慢响应：加载中与失败时清空上一请求数据，迟到响应不覆盖新请求。
 */
import { expect, test, type Page } from '@playwright/test'
import {
  T16_DOC_UUID,
  VIS7A_ALL_TRACE_DETAILS,
  VIS7A_TRACE_LIST,
  VISUAL_TRACES,
  VISUAL_TRACE_DETAILS,
  installTraceRoutes,
  installVisualMocks
} from './visual-fixtures'

const T16_TARGET = `${T16_DOC_UUID}#3`

async function setupPage(page: Page, width: number, height: number): Promise<void> {
  await page.setViewportSize({ width, height })
  await installVisualMocks(page, 'light')
}

/** 14 条合成记录（把 trace-t16 放在最后一条，用于验证窄屏列表滚动位置恢复）。 */
function buildLongTraceList(t16Index: number) {
  const oldItem = VISUAL_TRACES.items[0]
  const t16Item = VISUAL_TRACES.items[1]
  const items = []
  for (let index = 0; index < 14; index += 1) {
    if (index === t16Index) {
      items.push(t16Item)
      continue
    }
    items.push({
      ...oldItem,
      id: `trace-extra-${index}`,
      question: `补充记录 ${index}：用于验证列表滚动位置恢复`,
      created_at: `2026-12-${String(10 + (index % 9)).padStart(2, '0')}T00:00:00+00:00`
    })
  }
  return { total: items.length, items }
}

test('T16 v2：列表证据标识、调用选择、阶段流程、候选表联动与上下文档', async ({ page }) => {
  await setupPage(page, 1440, 900)
  await installTraceRoutes(page, { list: VISUAL_TRACES })
  await page.goto('/traces')
  await expect(page.locator('.el-table__row')).toHaveCount(2)
  const t16Row = page.locator('.el-table__row', { hasText: '重排窗口为什么没有包含目标片段？' })
  await expect(t16Row).toContainText('含请求证据')
  const oldRow = page.locator('.el-table__row', { hasText: 'RAG 原理讨论中知识库命中了哪些内容？' })
  await expect(oldRow).not.toContainText('含请求证据')
  await expect(oldRow).toContainText('无证据')

  // 点击列表行进入详情（宽容器分栏：列表仍在左侧）
  await page.getByTestId('trace-open-trace-t16').click()
  await expect(page).toHaveURL(/trace_id=trace-t16/)
  const detail = page.getByTestId('trace-detail')
  await expect(detail).toBeVisible()
  await expect(page.getByTestId('trace-list-panel')).toBeVisible()

  // 调用选择：管线知识库检索（r1）默认选中
  const callSelector = detail.getByTestId('evidence-call-selector')
  await expect(callSelector).toContainText('管线知识库检索')
  const callOption = callSelector.locator('[data-testid="evidence-call-option"][data-retrieval-id="r1"]')
  await expect(callOption).toHaveAttribute('aria-pressed', 'true')
  await expect(callOption).toContainText('r1')
  await expect(callOption).toContainText('8 个阶段')

  // 阶段流程
  const stageFlow = detail.getByTestId('evidence-stage-flow')
  for (const label of ['查询解析', '向量召回', '融合', '重排', '上下文组装']) {
    await expect(stageFlow).toContainText(label)
  }
  const fusionButton = stageFlow.locator('[data-testid="evidence-stage-option"][data-stage-name="fusion"]')
  await expect(fusionButton).toContainText('q0_fusion')
  await fusionButton.click()
  await expect(fusionButton).toHaveAttribute('aria-pressed', 'true')

  // fusion 阶段候选表：目标 UUID 候选第 4 名、RRF 融合分、去向/原因列
  const table = detail.getByTestId('evidence-candidate-table')
  await expect(table).toHaveAttribute('data-stage-name', 'fusion')
  const targetRow = table.locator(`[data-testid="evidence-candidate-row"][data-candidate-id="${T16_TARGET}"]`)
  await expect(targetRow.getByTestId('candidate-rank')).toHaveText('4')
  await expect(targetRow.getByTestId('candidate-short-identity')).toHaveText('…55555555#3')
  await expect(targetRow.getByTestId('candidate-score-type')).toContainText('RRF 融合分')
  await expect(targetRow.getByTestId('candidate-score')).toHaveText('0.028169')
  await expect(targetRow.getByTestId('candidate-disposition')).toContainText('未记录')
  // 完整技术字段默认收起，展开后可见完整 UUID、摘要与原因
  await expect(table.getByTestId('candidate-details')).toHaveCount(0)
  await targetRow.getByTestId('candidate-toggle').click()
  const targetDetails = table.getByTestId('candidate-details')
  await expect(targetDetails.getByTestId('candidate-full-id')).toHaveText(T16_TARGET)
  await expect(targetDetails.getByTestId('candidate-content-sha')).toContainText(
    `sha-${T16_DOC_UUID}-3`
  )
  await expect(targetDetails.getByTestId('candidate-reason')).toContainText('未记录')
  await targetRow.getByTestId('candidate-toggle').click()
  await expect(table.getByTestId('candidate-details')).toHaveCount(0)

  // 切到向量召回：候选表联动
  await stageFlow.locator('[data-testid="evidence-stage-option"][data-stage-name="dense_recall"]').click()
  await expect(table).toHaveAttribute('data-stage-name', 'dense_recall')
  await expect(table).toContainText('向量分')
  await expect(table).not.toContainText('RRF 融合分')
  await expect(table.locator('[data-testid="evidence-candidate-row"]')).toHaveCount(5)
  await expect(
    table
      .locator(`[data-testid="evidence-candidate-row"][data-candidate-id="${T16_TARGET}"]`)
      .getByTestId('candidate-score')
  ).toHaveText('0.6205')

  // 切到重排：重排分 + 去向/原因
  await stageFlow.locator('[data-testid="evidence-stage-option"][data-stage-name="rerank"]').click()
  await expect(table).toHaveAttribute('data-stage-name', 'rerank')
  await expect(table).toContainText('重排分')
  const rerankRow = table.locator('[data-testid="evidence-candidate-row"]').first()
  await expect(rerankRow.getByTestId('candidate-disposition')).toContainText('已进入上下文')
  await expect(rerankRow.getByTestId('candidate-score')).toHaveText('0.9165')
  await rerankRow.getByTestId('candidate-toggle').click()
  await expect(table.getByTestId('candidate-disposition-code')).toContainText('in_context')

  // 上下文与配置
  const context = detail.getByTestId('evidence-context')
  await expect(context).toContainText('已进入上下文')
  await expect(context).toContainText('doc-a#0')
  await expect(context).toContainText('doc-b#4')
  const config = detail.getByTestId('evidence-config')
  await config.locator('summary').click()
  await expect(config).toContainText('KB_HYBRID_RERANK_TOP_K')
  await expect(config).toContainText('rerank_window_effective')
  await expect(config).toContainText('未记录')

  // 说明条、回答引用与基础时间线
  await expect(detail.getByTestId('evidence-disclaimer')).toContainText('仅展示请求观测事实')
  await expect(detail.getByTestId('evidence-disclaimer')).toContainText('不做根因归因')
  const answerRef = detail.getByTestId('evidence-answer-ref')
  await expect(answerRef).toContainText('186')
  await expect(answerRef).toContainText('4f2a9c1b7d0e8a63')
  const timeline = detail.getByTestId('trace-base-timeline')
  await expect(timeline).toContainText('知识库检索')
  await expect(timeline).toContainText('rerank_pairs')
  await expect(detail.locator('.el-timeline')).toBeVisible()

  // 深链直接打开详情
  await page.goto('/traces?trace_id=trace-t16')
  const deepDetail = page.getByTestId('trace-detail')
  await expect(deepDetail).toBeVisible()
  await expect(deepDetail).toContainText('管线知识库检索')
  const deepTargetRow = deepDetail.locator(
    `[data-testid="evidence-candidate-row"][data-candidate-id="${T16_TARGET}"]`
  )
  await expect(deepTargetRow).toHaveCount(1)
  await deepTargetRow.getByTestId('candidate-toggle').click()
  await expect(deepDetail.getByTestId('candidate-full-id')).toHaveText(T16_TARGET)
})

test('截断/降级/零分与缺分/未知码：证据裁剪与检索窗口淘汰分开显示', async ({ page }) => {
  await setupPage(page, 1440, 900)
  await installTraceRoutes(page)
  await page.goto('/traces?trace_id=trace-7a-degraded')
  const detail = page.getByTestId('trace-detail')
  await expect(detail).toBeVisible()

  // 调用回退状态与原因
  const callOption = detail.locator('[data-testid="evidence-call-option"][data-retrieval-id="r1"]')
  await expect(callOption).toContainText('已回退')
  await expect(callOption).toContainText('重排回退')

  // 顶层总大小裁剪提示
  const totalTrim = detail.getByTestId('evidence-trim-notice')
  await expect(totalTrim).toContainText('证据已被总大小裁剪')
  await expect(totalTrim).toContainText('65536 字节')

  // 默认阶段 dense_recall（首个有候选）：证据裁剪提示与窗口淘汰分开
  const table = detail.getByTestId('evidence-candidate-table')
  await expect(table).toHaveAttribute('data-stage-name', 'dense_recall')
  const trimNotice = detail.getByTestId('stage-trim-notice')
  await expect(trimNotice).toContainText('证据裁剪：省略 3 条')
  await expect(trimNotice).toContainText('阶段候选数达上限')
  await expect(trimNotice).toContainText('evidence_candidate_cap')
  await expect(trimNotice).not.toContainText('重排窗口外淘汰')
  const counts = detail.getByTestId('stage-counts')
  await expect(counts).toContainText('候选数 5')
  await expect(counts).toContainText('返回数 2')
  await expect(counts).toContainText('省略数 3')

  // 真实零分保留为 0（不是未记录）
  const zeroRow = table.locator('[data-testid="evidence-candidate-row"][data-candidate-id="doc-zero#0"]')
  await expect(zeroRow.getByTestId('candidate-score')).toHaveText('0')
  await expect(zeroRow.getByTestId('candidate-score')).toHaveAttribute('data-score-state', 'zero')
  await expect(zeroRow.getByTestId('candidate-score-type')).toContainText('BM25 分')
  await expect(zeroRow.getByTestId('candidate-disposition')).toContainText('已选中')

  // 缺失分数显示未记录；窗口淘汰写在去向列，不写成证据裁剪
  const missingRow = table.locator('[data-testid="evidence-candidate-row"][data-candidate-id="doc-null#9"]')
  await expect(missingRow.getByTestId('candidate-score')).toHaveText('未记录')
  await expect(missingRow.getByTestId('candidate-score')).toHaveAttribute('data-score-state', 'missing')
  const disposition = missingRow.getByTestId('candidate-disposition')
  await expect(disposition).toContainText('重排窗口外淘汰')
  await expect(disposition).not.toContainText('证据裁剪')
  await missingRow.getByTestId('candidate-toggle').click()
  const missingDetails = table.getByTestId('candidate-details')
  await expect(missingDetails.getByTestId('candidate-disposition-code')).toContainText(
    'dropped_rerank_window'
  )
  await expect(missingDetails.getByTestId('candidate-reason')).toContainText('重排窗口截断')
  await expect(missingDetails.getByTestId('candidate-reason')).toContainText(
    'rerank_window_truncation'
  )

  // fusion 阶段：状态回退、未知分数类型/去向/原因保留原码
  await detail.locator('[data-testid="evidence-stage-option"][data-stage-name="fusion"]').click()
  await expect(table).toHaveAttribute('data-stage-name', 'fusion')
  await expect(detail.getByTestId('stage-trim-notice')).toHaveCount(0)
  const unknownRow = table.locator('[data-testid="evidence-candidate-row"]').first()
  await expect(unknownRow.getByTestId('candidate-score')).toHaveText('0.000001')
  await expect(unknownRow.getByTestId('candidate-score-type')).toContainText('custom_score（未知类型）')
  await expect(unknownRow.getByTestId('candidate-disposition')).toContainText('mystery_disposition')
  await expect(unknownRow.getByTestId('candidate-disposition')).toContainText('未知去向')
  await unknownRow.getByTestId('candidate-toggle').click()
  await expect(table.getByTestId('candidate-details').getByTestId('candidate-reason')).toContainText(
    'weird_reason'
  )
  const stagePanel = detail.getByTestId('evidence-stage-panel')
  await expect(stagePanel).toContainText('已回退')
  await expect(stagePanel).toContainText('重排回退')
})

test('v1 仅请求级、非法/不支持版本降级提示、历史旧记录不残留上一请求证据', async ({ page }) => {
  await setupPage(page, 1440, 900)
  await installTraceRoutes(page)

  // v1：仅顶层 stages/context，不出现多调用选择
  await page.goto('/traces?trace_id=trace-7a-v1')
  let detail = page.getByTestId('trace-detail')
  await expect(detail).toBeVisible()
  await expect(detail.getByTestId('evidence-call-selector')).toHaveCount(0)
  await expect(detail.getByTestId('evidence-request-level')).toContainText('请求级阶段')
  const v1Flow = detail.getByTestId('evidence-stage-flow')
  await expect(v1Flow).toContainText('向量召回')
  await expect(v1Flow).toContainText('上下文组装')
  await expect(detail.getByTestId('evidence-candidate-table')).toContainText('doc-v1#0')
  const v1Context = detail.getByTestId('evidence-context')
  await expect(v1Context).toContainText('已进入上下文')
  await expect(v1Context).toContainText('doc-v1#0')
  await expect(detail.getByTestId('evidence-answer-ref')).toContainText('未记录回答引用')
  await expect(detail.getByTestId('trace-base-timeline')).toContainText('知识库检索')

  // 不支持 schema_version：保留基础追踪 + 明确提示，不崩溃
  await page.goto('/traces?trace_id=trace-7a-invalid')
  detail = page.getByTestId('trace-detail')
  const invalidNotice = detail.getByTestId('trace-evidence-invalid')
  await expect(invalidNotice).toBeVisible()
  await expect(invalidNotice).toContainText('schema_version=99')
  await expect(invalidNotice).toContainText('仅展示基础追踪')
  await expect(detail.getByTestId('trace-base-timeline')).toContainText('知识库检索')
  await expect(detail.locator('.el-timeline')).toBeVisible()
  await expect(detail.getByTestId('evidence-candidate-table')).toHaveCount(0)

  // stages 类型错的非法证据同样保留基础追踪
  const brokenDetail = {
    ...(VIS7A_ALL_TRACE_DETAILS['trace-7a-invalid'] as Record<string, unknown>),
    id: 'trace-7a-broken',
    retrieval_evidence: { schema_version: 2, stages: 'not-array' }
  }
  await page.route(/\/api\/traces\/trace-7a-broken$/, (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(brokenDetail) })
  )
  await page.goto('/traces?trace_id=trace-7a-broken')
  await expect(page.getByTestId('trace-evidence-invalid')).toContainText('stages 缺失或不是数组')
  await expect(page.getByTestId('trace-base-timeline')).toContainText('知识库检索')

  // 先打开 T16，再切到无证据旧记录：旧证据必须清空
  await page.goto('/traces')
  await page.getByTestId('trace-open-trace-t16').click()
  await expect(
    page.locator(`[data-testid="evidence-candidate-row"][data-candidate-id="${T16_TARGET}"]`)
  ).toHaveCount(1)
  await page.getByTestId('trace-open-trace-old-01').click()
  await expect(page).toHaveURL(/trace_id=trace-old-01/)
  detail = page.getByTestId('trace-detail')
  await expect(detail.getByTestId('trace-empty-evidence')).toContainText('无请求级检索证据（历史记录）')
  await expect(detail.getByTestId('trace-question')).toContainText('RAG 原理讨论中知识库命中了哪些内容？')
  await expect(detail).not.toContainText(T16_DOC_UUID)
  await expect(detail.getByTestId('evidence-candidate-table')).toHaveCount(0)
  await expect(detail.getByTestId('evidence-call-selector')).toHaveCount(0)
  await expect(detail.getByTestId('trace-base-timeline')).toContainText('知识库检索')
  await expect(detail.getByTestId('trace-base-timeline')).toContainText('rerank_pairs')
})

test('多调用按 retrieval_id 分开，同标题不同版本/切片不合并', async ({ page }) => {
  await setupPage(page, 1440, 900)
  await installTraceRoutes(page)
  await page.goto('/traces?trace_id=trace-7a-multi')
  const detail = page.getByTestId('trace-detail')
  await expect(detail).toBeVisible()

  const selector = detail.getByTestId('evidence-call-selector')
  await expect(selector).toContainText('共 3 次')
  const r1 = selector.locator('[data-testid="evidence-call-option"][data-retrieval-id="r1"]')
  const r2 = selector.locator('[data-testid="evidence-call-option"][data-retrieval-id="r2"]')
  const r3 = selector.locator('[data-testid="evidence-call-option"][data-retrieval-id="r3"]')
  await expect(r1).toHaveAttribute('aria-pressed', 'true')
  await expect(r1).toContainText('管线知识库检索')
  await expect(r2).toContainText('Agent 知识库检索')
  await expect(r2).toContainText('agent_step1_call1')
  await expect(r2).toContainText('第 1 轮')
  await expect(r2).toContainText('kb_search')
  await expect(r3).toContainText('agent_step2_call1')
  await expect(r3).toContainText('第 2 轮')

  // 默认 r1：只显示 r1 阶段，不混入 r2/r3 候选
  const flow = detail.getByTestId('evidence-stage-flow')
  await expect(flow.locator('[data-testid="evidence-stage-option"]')).toHaveCount(2)
  await expect(flow).toContainText('查询解析')
  const table = detail.getByTestId('evidence-candidate-table')
  await expect(table).toContainText('doc-pipeline#0')
  await expect(table).not.toContainText('same-doc#1')

  // 切到 r2：阶段按 order 排序（向量召回先于融合），同标题两行均保留
  await r2.click()
  await expect(r2).toHaveAttribute('aria-pressed', 'true')
  await expect(r1).toHaveAttribute('aria-pressed', 'false')
  await expect(flow.locator('[data-testid="evidence-stage-option"]')).toHaveCount(2)
  await expect(flow.locator('[data-testid="evidence-stage-option"]').nth(0)).toContainText('向量召回')
  await expect(flow.locator('[data-testid="evidence-stage-option"]').nth(1)).toContainText('融合')
  await expect(table).toHaveAttribute('data-stage-name', 'dense_recall')
  const rows = table.locator('[data-testid="evidence-candidate-row"]')
  await expect(rows).toHaveCount(2)
  // 同标题不同版本/切片默认保留两行简短身份，完整技术字段各自展开
  await rows.nth(0).getByTestId('candidate-toggle').click()
  await rows.nth(1).getByTestId('candidate-toggle').click()
  const details = table.getByTestId('candidate-details')
  await expect(details).toHaveCount(2)
  await expect(details.nth(0).getByTestId('candidate-vector-id')).toHaveText('vec-same-v1')
  await expect(details.nth(0).getByTestId('candidate-content-sha')).toContainText(
    'aaaa1111bbbb2222'
  )
  await expect(details.nth(1).getByTestId('candidate-vector-id')).toHaveText('vec-same-v2')
  await expect(details.nth(1).getByTestId('candidate-content-sha')).toContainText(
    'cccc3333dddd4444'
  )
  await expect(details.nth(0).getByTestId('candidate-heading')).toContainText('部署与恢复 > 恢复步骤')
  await expect(details.nth(1).getByTestId('candidate-heading')).toContainText('部署与恢复 > 恢复步骤')
  const callMeta = detail.getByTestId('evidence-call-meta')
  await expect(callMeta).toContainText('agent_step1_call1')
  await expect(callMeta).toContainText('校验通过')

  // 阶段选择在切换调用时重置：在 r2 选 fusion，切 r3 后回到其默认阶段
  await flow.locator('[data-testid="evidence-stage-option"][data-stage-name="fusion"]').click()
  await expect(table).toHaveAttribute('data-stage-name', 'fusion')
  await r3.click()
  await expect(r3).toHaveAttribute('aria-pressed', 'true')
  await expect(flow.locator('[data-testid="evidence-stage-option"]')).toHaveCount(1)
  await expect(
    flow.locator('[data-testid="evidence-stage-option"][data-stage-name="dense_recall"]')
  ).toHaveAttribute('aria-pressed', 'true')
  await expect(detail.getByTestId('evidence-no-candidates')).toBeVisible()
  await expect(detail.getByTestId('evidence-call-meta')).toContainText('agent_step2_call1')
  await expect(detail.getByTestId('evidence-context')).toContainText('无结果')
})

test('窄屏 390×844：列表 → 详情 → 返回恢复筛选/滚动/焦点，键盘可切换阶段与返回', async ({ page }) => {
  await setupPage(page, 390, 844)
  await installTraceRoutes(page, { list: buildLongTraceList(13) })
  await page.goto('/traces')

  const filter = page.getByPlaceholder('按会话 ID 过滤（可选）')
  await filter.fill('s-2')
  await page.getByRole('button', { name: '查询', exact: true }).click()
  const listPanel = page.getByTestId('trace-list-panel')
  await expect(listPanel).toBeVisible()

  const openButton = page.getByTestId('trace-mobile-open-trace-t16')
  // 手机端使用问题优先摘要卡片列表，不再被固定时间/操作列挤压
  await expect(page.getByTestId('trace-mobile-list')).toBeVisible()
  await expect(page.locator('.el-table')).toBeHidden()
  const mobileQuestion = openButton.getByTestId('trace-mobile-question')
  await expect(mobileQuestion).toContainText('重排窗口为什么没有包含目标片段？')
  expect(await mobileQuestion.evaluate((el) => el.getBoundingClientRect().width)).toBeGreaterThan(240)
  await expect(openButton).toContainText('含请求证据')
  await openButton.scrollIntoViewIfNeeded()
  const scrollRegion = page.getByTestId('trace-scroll-region')
  const scrollBefore = await scrollRegion.evaluate((el) => el.scrollTop)
  expect(scrollBefore).toBeGreaterThan(0)

  await openButton.click()
  const detail = page.getByTestId('trace-detail')
  await expect(detail).toBeVisible()
  await expect(listPanel).toBeHidden()
  await expect(page).toHaveURL(/trace_id=trace-t16/)
  await expect(detail).toBeFocused()
  expect(await page.evaluate(() => Math.max(0, document.documentElement.scrollWidth - window.innerWidth))).toBe(0)

  // 键盘切换阶段：聚焦 fusion 并按 Enter
  const fusionButton = detail.locator('[data-testid="evidence-stage-option"][data-stage-name="fusion"]')
  await fusionButton.focus()
  await page.keyboard.press('Enter')
  await expect(fusionButton).toHaveAttribute('aria-pressed', 'true')
  await expect(detail.getByTestId('evidence-candidate-table')).toHaveAttribute('data-stage-name', 'fusion')

  // 候选表在卡片内局部横向滚动，不撑破整页
  const scrollInfo = await detail
    .getByTestId('evidence-candidate-scroll')
    .evaluate((el) => ({ clientWidth: el.clientWidth, scrollWidth: el.scrollWidth }))
  expect(scrollInfo.scrollWidth).toBeGreaterThan(scrollInfo.clientWidth)
  expect(await page.evaluate(() => Math.max(0, document.documentElement.scrollWidth - window.innerWidth))).toBe(0)

  // 键盘返回列表
  const back = detail.getByTestId('trace-back-button')
  await back.focus()
  await page.keyboard.press('Enter')
  await expect(page.getByTestId('trace-detail')).toHaveCount(0)
  await expect(listPanel).toBeVisible()
  await expect(page).not.toHaveURL(/trace_id=/)

  // 恢复筛选、滚动位置与焦点
  await expect(filter).toHaveValue('s-2')
  await expect(openButton).toBeFocused()
  const scrollAfter = await scrollRegion.evaluate((el) => el.scrollTop)
  expect(Math.abs(scrollAfter - scrollBefore)).toBeLessThanOrEqual(2)
})

test('桌面分栏滚动后左侧列表保持可见，返回按钮固定在详情顶部', async ({ page }) => {
  await setupPage(page, 1440, 900)
  await installTraceRoutes(page)
  await page.goto('/traces?trace_id=trace-t16')
  const detail = page.getByTestId('trace-detail')
  await expect(detail).toBeVisible()
  const scroll = page.getByTestId('trace-scroll-region')
  await scroll.evaluate((el) => {
    el.scrollTop = 700
  })
  await page.evaluate(
    () => new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve())))
  )
  const geometry = await page.evaluate(() => {
    const list = document.querySelector('[data-testid="trace-list-panel"]')?.getBoundingClientRect()
    const back = document.querySelector('[data-testid="trace-back-button"]')?.getBoundingClientRect()
    return {
      scrollTop: (document.querySelector('[data-testid="trace-scroll-region"]') as HTMLElement | null)?.scrollTop ?? 0,
      listTop: list?.top ?? -999,
      listBottom: list?.bottom ?? -999,
      backTop: back?.top ?? -999,
      backBottom: back?.bottom ?? -999,
      vh: window.innerHeight
    }
  })
  expect(geometry.scrollTop).toBeGreaterThan(100)
  expect(geometry.listTop).toBeGreaterThanOrEqual(-1)
  expect(geometry.listBottom).toBeLessThanOrEqual(geometry.vh + 1)
  expect(geometry.backTop).toBeGreaterThanOrEqual(-1)
  expect(geometry.backBottom).toBeLessThanOrEqual(geometry.vh + 1)
  await expect(page.getByTestId('trace-back-button')).toBeVisible()
  await expect(page.getByTestId('trace-list-panel')).toBeVisible()
})

test('VIS-7D 桌面分栏左侧按实际容器宽度切换摘要行，列表单栏仍使用表格', async ({ page }) => {
  await setupPage(page, 1440, 900)
  await installTraceRoutes(page)
  await page.goto('/traces')
  const panel = page.getByTestId('trace-list-panel')
  await expect(panel).toHaveAttribute('data-list-mode', 'table')
  await expect(panel.getByTestId('trace-desktop-list')).toBeVisible()
  await expect(panel.getByTestId('trace-mobile-list')).toHaveCount(0)

  await page.getByTestId('trace-open-trace-t16').click()
  await expect(page.getByTestId('trace-detail')).toBeVisible()
  await expect(panel).toHaveAttribute('data-list-mode', 'compact')
  await expect(panel.getByTestId('trace-mobile-list')).toBeVisible()
  await expect(panel.getByTestId('trace-desktop-list')).toHaveCount(0)
  const splitWidth = await panel.evaluate((el) => el.getBoundingClientRect().width)
  expect(splitWidth).toBeLessThan(900)
  await expect(panel.getByTestId('trace-mobile-open-trace-t16')).toBeVisible()

  await page.getByTestId('trace-back-button').click()
  await expect(page.getByTestId('trace-detail')).toHaveCount(0)
  await expect(panel).toHaveAttribute('data-list-mode', 'table')
  await expect(panel.getByTestId('trace-desktop-list')).toBeVisible()
})

test('平板 768×1024：详情占满主内容区、候选表卡片内局部自适应、整页无横向溢出、返回列表', async ({ page }) => {
  await setupPage(page, 768, 1024)
  await installTraceRoutes(page)
  await page.goto('/traces')
  await expect(page.getByTestId('trace-list-panel')).toBeVisible()
  await page.getByTestId('trace-mobile-open-trace-t16').click()

  const detail = page.getByTestId('trace-detail')
  await expect(detail).toBeVisible()
  await expect(page.getByTestId('trace-list-panel')).toBeHidden()
  const widths = await page.evaluate(() => {
    const main = document.querySelector('main')
    const detailEl = document.querySelector('[data-testid="trace-detail"]')
    return {
      main: main?.getBoundingClientRect().width ?? 0,
      detail: detailEl?.getBoundingClientRect().width ?? 0
    }
  })
  expect(widths.detail).toBeGreaterThan(widths.main - 64)

  await detail.locator('[data-testid="evidence-stage-option"][data-stage-name="fusion"]').click()
  await expect(detail.getByTestId('evidence-candidate-table')).toHaveAttribute('data-stage-name', 'fusion')
  const layout = await detail
    .getByTestId('evidence-candidate-scroll')
    .evaluate((el) => ({
      clientWidth: el.clientWidth,
      scrollWidth: el.scrollWidth,
      overflowX: getComputedStyle(el).overflowX,
      tableWidth: el.querySelector('table')?.getBoundingClientRect().width ?? 0
    }))
  // 候选表始终位于卡片内 overflow-x-auto 容器：能放下则自适应，放不下则仅在容器内横滚
  expect(layout.overflowX).toBe('auto')
  expect(layout.tableWidth).toBeGreaterThan(0)
  expect(layout.scrollWidth).toBeGreaterThanOrEqual(layout.clientWidth)
  expect(layout.scrollWidth).toBeLessThanOrEqual(layout.clientWidth + 2)
  expect(await page.evaluate(() => Math.max(0, document.documentElement.scrollWidth - window.innerWidth))).toBe(0)

  await detail.getByTestId('trace-back-button').click()
  await expect(page.getByTestId('trace-list-panel')).toBeVisible()
  await expect(page.getByTestId('trace-detail')).toHaveCount(0)
})

test('404/403/身份不一致清空上一请求；慢响应期间不残留旧详情且迟到响应不覆盖新请求', async ({ page }) => {
  await setupPage(page, 1440, 900)
  const baseDetail = VISUAL_TRACE_DETAILS['trace-t16'] as Record<string, unknown>
  const details = {
    ...VIS7A_ALL_TRACE_DETAILS,
    'trace-403': baseDetail,
    'trace-404': baseDetail,
    'trace-mismatch': { ...baseDetail, id: 'trace-other' },
    'trace-slow': { ...baseDetail, id: 'trace-slow' }
  }
  const t16Summary = VISUAL_TRACES.items[1]
  const list = {
    total: VIS7A_TRACE_LIST.items.length + 4,
    items: [
      ...VIS7A_TRACE_LIST.items,
      { ...t16Summary, id: 'trace-403', question: '越权链路记录' },
      { ...t16Summary, id: 'trace-404', question: '不存在链路记录' },
      { ...t16Summary, id: 'trace-mismatch', question: '身份不一致链路记录' },
      { ...t16Summary, id: 'trace-slow', question: '慢响应链路记录' }
    ]
  }
  await installTraceRoutes(page, {
    list,
    details,
    statusById: { 'trace-403': 403, 'trace-404': 404 },
    delayMsById: { 'trace-slow': 900 }
  })
  await page.goto('/traces?trace_id=trace-t16')
  const detail = page.getByTestId('trace-detail')
  const t16RowSelector = `[data-testid="evidence-candidate-row"][data-candidate-id="${T16_TARGET}"]`
  await expect(detail.locator(t16RowSelector)).toHaveCount(1)

  // 403：无权限提示 + 清空上一请求数据
  await page.getByTestId('trace-open-trace-403').click()
  await expect(detail.getByTestId('trace-detail-error')).toContainText('无权限查看该链路')
  await expect(detail.locator(t16RowSelector)).toHaveCount(0)
  await expect(detail.getByTestId('evidence-candidate-table')).toHaveCount(0)

  // 404：不存在提示 + 清空
  await page.getByTestId('trace-open-trace-404').click()
  await expect(detail.getByTestId('trace-detail-error')).toContainText('链路记录不存在')
  await expect(detail.locator(t16RowSelector)).toHaveCount(0)

  // 身份不一致：不渲染错配数据
  await page.getByTestId('trace-open-trace-mismatch').click()
  await expect(detail.getByTestId('trace-detail-error')).toContainText('请求身份不一致')
  await expect(detail.locator(t16RowSelector)).toHaveCount(0)
  await expect(detail.getByTestId('trace-question')).toHaveCount(0)

  // 先回 T16，再点慢响应：立即进入加载态且不保留上一请求内容
  await page.getByTestId('trace-open-trace-t16').click()
  await expect(detail.locator(t16RowSelector)).toHaveCount(1)
  const slowResponse = page.waitForResponse(
    (response) => response.url().endsWith('/api/traces/trace-slow') && response.status() === 200
  )
  await page.getByTestId('trace-open-trace-slow').click()
  await expect(detail.getByTestId('trace-detail-loading')).toBeVisible()
  await expect(detail.locator(t16RowSelector)).toHaveCount(0)

  // 慢响应未返回前切回 T16：不显示慢请求，迟到响应返回后也不覆盖 T16
  await page.getByTestId('trace-open-trace-t16').click()
  await expect(detail.locator(t16RowSelector)).toHaveCount(1)
  await expect(detail.getByTestId('trace-detail-loading')).toHaveCount(0)
  await slowResponse
  await expect(detail.getByTestId('trace-question')).toContainText('重排窗口为什么没有包含目标片段？')
  await expect(detail.locator(t16RowSelector)).toHaveCount(1)
  await expect(page).toHaveURL(/trace_id=trace-t16/)

  // 错误态提供重试/返回；返回后清除 trace_id
  await page.getByTestId('trace-open-trace-403').click()
  await expect(detail.getByTestId('trace-detail-error')).toBeVisible()
  await expect(detail.getByTestId('trace-detail-retry')).toBeVisible()
  await detail.getByTestId('trace-detail-back').click()
  await expect(page.getByTestId('trace-detail')).toHaveCount(0)
  await expect(page).not.toHaveURL(/trace_id=/)
})
