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
      // 等待 aria-expanded、焦点进入抽屉、抽屉几何与过渡动画全部稳定后再继续截图
      await waitForDrawerReady(page)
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

export interface DrawerDiagnostics {
  ready: boolean
  url: string
  ariaExpanded: string | null
  activeElement: { tag: string; testId: string | null; label: string | null; insideAside: boolean } | null
  aside: {
    visibility: string
    transform: string
    runningAnimations: number
    left: number
    right: number
    top: number
    bottom: number
    width: number
    height: number
  } | null
  closeButton: { left: number; right: number; top: number; bottom: number } | null
  viewport: { width: number; height: number }
}

/** 采集抽屉打开状态诊断（路由、活动元素、边界、动画），失败时写入错误信息。 */
export async function collectDrawerDiagnostics(page: Page): Promise<DrawerDiagnostics> {
  return page.evaluate(() => {
    const aside = document.getElementById('app-sidebar') as HTMLElement | null
    const openBtn = document.querySelector('[data-testid="mobile-nav-open"]') as HTMLElement | null
    const closeBtn = document.querySelector('[data-testid="sidebar-drawer-close"]') as HTMLElement | null
    const active = document.activeElement as HTMLElement | null
    const rect = aside?.getBoundingClientRect() ?? null
    const closeRect = closeBtn?.getBoundingClientRect() ?? null
    const style = aside ? getComputedStyle(aside) : null
    const runningAnimations = aside
      ? aside.getAnimations().filter((animation) => animation.playState === 'running').length
      : -1
    const vw = window.innerWidth
    const vh = window.innerHeight
    const asideInViewport = Boolean(
      rect &&
        style &&
        style.visibility === 'visible' &&
        rect.width > 0 &&
        rect.height > 0 &&
        rect.left >= -1 &&
        rect.right <= vw + 1 &&
        rect.top >= -1 &&
        rect.bottom <= vh + 1
    )
    const closeInViewport = Boolean(
      closeRect &&
        closeRect.width > 0 &&
        closeRect.height > 0 &&
        closeRect.left >= -1 &&
        closeRect.right <= vw + 1 &&
        closeRect.top >= -1 &&
        closeRect.bottom <= vh + 1
    )
    const activeInside = Boolean(active && aside && aside.contains(active))
    const ready = Boolean(
      openBtn?.getAttribute('aria-expanded') === 'true' &&
        asideInViewport &&
        closeInViewport &&
        activeInside &&
        runningAnimations === 0
    )
    return {
      ready,
      url: window.location.pathname + window.location.search,
      ariaExpanded: openBtn?.getAttribute('aria-expanded') ?? null,
      activeElement: active
        ? {
            tag: active.tagName.toLowerCase(),
            testId: active.getAttribute('data-testid'),
            label: active.getAttribute('aria-label'),
            insideAside: activeInside
          }
        : null,
      aside: rect && style
        ? {
            visibility: style.visibility,
            transform: style.transform,
            runningAnimations,
            left: rect.left,
            right: rect.right,
            top: rect.top,
            bottom: rect.bottom,
            width: rect.width,
            height: rect.height
          }
        : null,
      closeButton: closeRect
        ? { left: closeRect.left, right: closeRect.right, top: closeRect.top, bottom: closeRect.bottom }
        : null,
      viewport: { width: vw, height: vh }
    }
  })
}

/**
 * 等待移动抽屉真正稳定打开：aria-expanded=true、焦点进入抽屉、关闭按钮与抽屉均在视口内、
 * 过渡动画结束且连续两帧几何不再变化。超时抛出含路由/活动元素/边界的诊断。
 */
export async function waitForDrawerReady(page: Page, timeoutMs = 6000): Promise<void> {
  const deadline = Date.now() + timeoutMs
  let previous: DrawerDiagnostics | null = null
  let latest = await collectDrawerDiagnostics(page)
  while (Date.now() < deadline) {
    if (latest.ready && previous?.ready && previous.aside && latest.aside) {
      const stable =
        Math.abs(previous.aside.left - latest.aside.left) < 0.5 &&
        Math.abs(previous.aside.right - latest.aside.right) < 0.5 &&
        Math.abs(previous.aside.top - latest.aside.top) < 0.5 &&
        Math.abs(previous.aside.bottom - latest.aside.bottom) < 0.5
      if (stable) return
    }
    previous = latest
    await page.evaluate(
      () =>
        new Promise<void>((resolve) =>
          requestAnimationFrame(() => requestAnimationFrame(() => resolve()))
        )
    )
    latest = await collectDrawerDiagnostics(page)
  }
  throw new Error(`抽屉未在 ${timeoutMs}ms 内稳定打开：${JSON.stringify(latest)}`)
}
