/**
 * VIS-7D 视觉收口断言与归档截图（route mock；设置 VIS7D_SCREENSHOT_DIR 时保存 PNG）。
 */
import { mkdirSync } from 'node:fs'
import { resolve } from 'node:path'
import { expect, test, type Page } from '@playwright/test'
import {
  STRUCTURED_SINGLE_VARIABLE,
  T16_TARGET,
  installT16DiagnosisRoute,
  importComparisonReport
} from './vis7d-helpers'
import { VISUAL_TRACES, installTraceRoutes, installVisualMocks } from './visual-fixtures'

const SHOT_DIR = process.env.VIS7D_SCREENSHOT_DIR

async function shot(page: Page, name: string, fullPage = false): Promise<void> {
  if (!SHOT_DIR) return
  mkdirSync(SHOT_DIR, { recursive: true })
  await page.screenshot({ path: resolve(SHOT_DIR, name), fullPage })
}

test('VIS-7D 诊断首屏聚焦摘要、长 UUID 折叠与卡片可读性', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await installVisualMocks(page, 'light')
  await installT16DiagnosisRoute(page)
  await installTraceRoutes(page, { list: VISUAL_TRACES })
  await page.goto('/traces?trace_id=trace-t16')

  const panel = page.getByTestId('diagnosis-panel')
  await panel.getByTestId('diagnosis-call-select').selectOption('call:r1')
  await panel.getByTestId('diagnosis-target-select').selectOption(T16_TARGET)
  await panel.getByTestId('diagnosis-run').click()

  const focus = panel.getByTestId('diagnosis-focus-summary')
  await expect(focus).toBeVisible()
  await expect(focus).toBeInViewport()
  await expect(panel.getByTestId('diagnosis-focus-reason')).toContainText('重排窗口截断')
  await expect(panel.getByTestId('diagnosis-focus-fusion-rank')).toContainText('第 4 名')
  await expect(panel.getByTestId('diagnosis-focus-window')).toContainText('3')
  await expect(panel.getByTestId('diagnosis-target-compact')).toHaveText('11111111…5555#3')

  // 卡片正文与阶段流程按钮提升到 14px；详情折叠区保持 12px；面板无横向溢出
  const metrics = await panel.evaluate((el) => {
    const font = (selector: string) => {
      const node = el.querySelector(selector)
      return node ? parseFloat(getComputedStyle(node).fontSize) : 0
    }
    return {
      targetFont: font('[data-testid="diagnosis-target"] > p:nth-of-type(2)'),
      stageFont: font('[data-testid="diagnosis-stage-flow"] button'),
      focusFont: font('[data-testid="diagnosis-focus-reason"] p:nth-of-type(2)'),
      detailFont: font('[data-testid="diagnosis-target-details"]'),
      overflow: el.scrollWidth - el.clientWidth
    }
  })
  expect(metrics.targetFont).toBeGreaterThanOrEqual(14)
  expect(metrics.stageFont).toBeGreaterThanOrEqual(14)
  expect(metrics.focusFont).toBeGreaterThanOrEqual(14)
  expect(metrics.detailFont).toBeGreaterThanOrEqual(12)
  expect(metrics.overflow).toBeLessThanOrEqual(1)
  await shot(page, 'vis7d-t16-focus-summary.png')

  // 技术字段与长 UUID 默认折叠、可展开
  const fullTarget = panel
    .getByTestId('diagnosis-target-details')
    .locator('p', { hasText: T16_TARGET })
  await expect(fullTarget).toBeHidden()
  await panel.getByTestId('diagnosis-target-details').locator('summary').click()
  await expect(fullTarget).toBeVisible()
  await shot(page, 'vis7d-t16-technical-details.png')

  // 桌面分栏左侧按容器宽度使用摘要行，而不是挤压多列表格
  const listPanel = page.getByTestId('trace-list-panel')
  await expect(listPanel).toHaveAttribute('data-list-mode', 'compact')
  await expect(listPanel.getByTestId('trace-mobile-list')).toBeVisible()
  await expect(listPanel.getByTestId('trace-desktop-list')).not.toBeVisible()
  await shot(page, 'vis7d-desktop-split-compact-list.png')
})

test('VIS-7D 单变量对照三层可信度与真实转换报告可读性', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await installVisualMocks(page, 'light')
  await page.goto('/comparison')

  const convertedPath = resolve(
    process.cwd(),
    'src/utils/__tests__/fixtures/section-scores-converted.json'
  )
  await page.getByTestId('comparison-file-input').setInputFiles(convertedPath)
  await expect(page.getByTestId('comparison-source-meta')).toBeVisible()
  await expect(page.getByTestId('comparison-config-level')).toContainText('配置可比：否')
  await expect(page.getByTestId('comparison-results-level')).toContainText('结果可比：是')
  await expect(page.getByTestId('comparison-attribution-level')).toContainText('支持归因：否')
  await expect(page.getByTestId('comparison-actual-denominator')).toContainText('8')
  const overflow = await page.evaluate(() => {
    const view = document.querySelector('[data-testid="comparison-view"]') as HTMLElement | null
    return view ? view.scrollWidth - view.clientWidth : 0
  })
  expect(overflow).toBeLessThanOrEqual(1)
  await shot(page, 'vis7d-comparison-converted-trust-levels.png')

  await importComparisonReport(page, 't20-structured.json', STRUCTURED_SINGLE_VARIABLE)
  await expect(page.getByTestId('comparison-causal-status')).toContainText('仅合成样本内演示')
  await expect(page.getByTestId('comparison-improved')).toHaveAttribute('data-count', '1')
  await expect(page.getByTestId('comparison-regressed')).toHaveAttribute('data-count', '1')
  await shot(page, 'vis7d-comparison-single-variable.png')
})
