/**
 * VIS-5 前后对照共享截图场景（只使用未改版与改版后都存在的通用选择器）。
 * 目标：在基线提交（VIS-5 前）与 VIS-5 分支上用完全相同的操作序列、数据与视口各拍一套。
 */
import { expect, type Page } from '@playwright/test'
import { FULL_REPORT, installVisualMocks } from './visual-fixtures'

export type ShotTheme = 'light' | 'dark'
export type ShotViewport = 'desktop' | 'tablet' | 'mobile'

export const SHOT_VIEWPORTS: Record<ShotViewport, { width: number; height: number }> = {
  desktop: { width: 1440, height: 900 },
  tablet: { width: 768, height: 1024 },
  mobile: { width: 390, height: 844 },
}

export const SHOT_FIXTURE_TIME = new Date('2026-12-27T02:00:00Z')

export interface Vis5ShotScenario {
  key: string
  viewports: ShotViewport[]
  markers: string[]
  run: (page: Page) => Promise<void>
}

export const VIS5_SHOT_SCENARIOS: Vis5ShotScenario[] = [
  {
    key: 'date-picker-mobile',
    viewports: ['mobile'],
    markers: ['main'],
    run: async (page) => {
      await page.goto('/traces')
      const trigger = page.getByPlaceholder('开始日期')
      await expect(trigger).toBeVisible()
      await trigger.click()
      await expect(page.locator('.el-picker__popper').first()).toBeVisible()
    },
  },
  {
    key: 'shell-review',
    viewports: ['desktop', 'tablet', 'mobile'],
    markers: ['aside', 'main', '[data-testid="report-meta"]'],
    run: async (page) => {
      await page.goto('/project-review')
      await expect(page.getByTestId('empty-state')).toBeVisible()
      await page.getByTestId('report-file-input').setInputFiles({
        name: 'vis5-review-report.json',
        mimeType: 'application/json',
        buffer: Buffer.from(JSON.stringify(FULL_REPORT)),
      })
      await expect(page.getByTestId('report-meta')).toBeVisible()
      await expect(page.getByTestId('group-runtime')).toContainText('RUNTIME-CONFIG')
    },
  },
  {
    key: 'shell-chat',
    viewports: ['desktop', 'tablet', 'mobile'],
    markers: ['aside', 'main', '[role="log"]', 'textarea'],
    run: async (page) => {
      await page.goto('/?session=s-1')
      await expect(page.getByText('RAG 通过先检索后生成的方式回答问题。')).toBeVisible()
      await expect(page.getByText('参考来源')).toBeVisible()
      await expect(page.locator('textarea')).toBeVisible()
    },
  },
  {
    key: 'shell-drawer-open',
    viewports: ['mobile', 'tablet'],
    markers: ['aside', 'nav'],
    run: async (page) => {
      await page.goto('/project-review')
      await expect(page.getByTestId('report-meta')).toHaveCount(0)
      const openBtn = page.locator('button[aria-label="打开导航菜单"]').first()
      await expect(openBtn).toBeVisible()
      await openBtn.click()
      await expect(page.locator('aside').first()).toBeVisible()
      await expect(page.locator('button[aria-label="关闭导航菜单"]').first()).toBeVisible()
    },
  },
  {
    key: 'shell-collapsed',
    viewports: ['desktop'],
    markers: ['aside', 'main', '[data-testid="report-meta"]'],
    run: async (page) => {
      await page.goto('/project-review')
      await expect(page.getByTestId('empty-state')).toBeVisible()
      await page.getByTestId('report-file-input').setInputFiles({
        name: 'vis5-collapsed-report.json',
        mimeType: 'application/json',
        buffer: Buffer.from(JSON.stringify(FULL_REPORT)),
      })
      await expect(page.getByTestId('report-meta')).toBeVisible()
      const collapseBtn = page.locator('button[aria-label="收起侧边栏"]').first()
      await expect(collapseBtn).toBeVisible()
      await collapseBtn.click()
    },
  },
]

export async function prepareVis5ShotPage(
  context: import('@playwright/test').BrowserContext,
  theme: ShotTheme,
  viewport: ShotViewport
): Promise<Page> {
  const page = await context.newPage()
  await page.setViewportSize(SHOT_VIEWPORTS[viewport])
  await page.clock.setFixedTime(SHOT_FIXTURE_TIME)
  await installVisualMocks(page, theme)
  await page.evaluate(() => document.fonts.ready)
  return page
}

export async function settleVis5Animations(page: Page): Promise<void> {
  await page.evaluate(async () => {
    const finite = document.getAnimations().filter((animation) => {
      const effect = animation.effect
      if (!effect || !('getTiming' in effect)) return false
      return (effect as KeyframeEffect).getTiming().iterations !== Infinity && animation.playState !== 'finished'
    })
    await Promise.all(finite.map((animation) => animation.finished.then(() => undefined, () => undefined)))
  })
  // 等绘制一帧，保证最终计算样式已生效
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => resolve(null))))
}
