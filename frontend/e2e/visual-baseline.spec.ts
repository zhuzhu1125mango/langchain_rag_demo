/**
 * VIS-4A 可重复页面场景与视觉归档（route mock，不依赖真实后端/模型）。
 *
 * 普通 E2E 运行（默认）：所有截图与 metrics.json 只写本测试独立的 `testInfo.outputPath(...)`，
 * 绝不覆盖任何历史目录；`UI_VISUAL_PHASE` 仅作为任务标签，不改变普通测试的输出位置。
 *
 * 正式归档（显式 `UI_VISUAL_ARCHIVE=1`）：在各组合断言全部通过后，把产物排他复制到
 * `<repo>/.local/project-assistant/ui/archives/<task>--<commit12>--<真实UTC>--<runId>/visual-baseline/<theme>/<viewport>/`
 * （可用绝对路径 `UI_VISUAL_ARCHIVE_ROOT` 指定归档根；禁止指向历史保护目录）。
 */
import { expect, test, type Browser, type BrowserContext, type Page } from '@playwright/test'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { FULL_REPORT, MISSING_REPORT, installVisualMocks } from './visual-fixtures'
import {
  FIXTURE_TIME_ISO,
  buildEnvironmentInfo,
  commitArchiveScope,
  ensureRunIdentityEnv,
  resolveArchivePlan,
  writeJsonExclusive,
} from './visual-archive'

type Theme = 'light' | 'dark'
type ViewportName = 'desktop' | 'mobile'

const VIEWPORTS: Record<ViewportName, { width: number; height: number }> = {
  desktop: { width: 1440, height: 900 },
  mobile: { width: 390, height: 844 },
}

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..')
const TASK_LABEL = process.env.UI_VISUAL_TASK || process.env.UI_VISUAL_PHASE || 'ui-visual-test'
const FIXTURE_CLOCK = new Date(FIXTURE_TIME_ISO)

interface Scenario {
  key: string
  /** 用于探测首屏关键信息是否进入视口的稳定选择器（当前版本 DOM）。 */
  markers: string[]
  /** 长页面关键区：首屏之后滚动到指定区块并另存截图（当前滚动容器在页面内部）。 */
  regions?: Array<{ key: string; selector: string }>
  run: (page: Page) => Promise<void>
}

function reportFile(name: string, payload: object) {
  return {
    name,
    mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify(payload)),
  }
}

const SCENARIOS: Scenario[] = [
  {
    key: 'project-review-full',
    regions: [
      { key: 'evidence', selector: '[data-testid="section-evidence"]' },
      { key: 'review', selector: '[data-testid="section-review"]' },
    ],
    markers: [
      '[data-testid="report-meta"]',
      '[data-testid="synthetic-warning"]',
      '[data-testid="section-conclusion"]',
      '[data-testid="group-runtime"]',
      '[data-testid="section-evidence"]',
      '[data-testid="evidence-list"]',
      '[data-testid="section-review"]',
    ],
    run: async (page) => {
      await page.goto('/project-review')
      await expect(page.getByTestId('empty-state')).toBeVisible()
      await page.getByTestId('report-file-input').setInputFiles(reportFile('full-report.json', FULL_REPORT))
      await expect(page.getByTestId('report-meta')).toContainText('m2-05-full-e2e')
      await expect(page.getByTestId('synthetic-warning')).toBeVisible()
      await expect(page.getByTestId('group-runtime')).toContainText('RUNTIME-CONFIG')
      await expect(page.getByTestId('evidence-list')).toContainText('E-RUNTIME-CONFIG-1')
    },
  },
  {
    key: 'project-review-missing',
    regions: [{ key: 'evidence', selector: '[data-testid="section-evidence"]' }],
    markers: [
      '[data-testid="report-meta"]',
      '[data-testid="section-conclusion"]',
      '[data-testid="group-runtime"]',
      '[data-testid="group-handoff"]',
      '[data-testid="evidence-list"]',
    ],
    run: async (page) => {
      await page.goto('/project-review')
      await page.getByTestId('report-file-input').setInputFiles(reportFile('missing-report.json', MISSING_REPORT))
      await expect(page.getByTestId('report-meta')).toContainText('m2-05-missing-e2e')
      await expect(page.getByTestId('group-runtime')).toContainText('（未提供）')
      await expect(page.getByTestId('group-handoff')).toContainText('（未提供）')
    },
  },
  {
    key: 'trace-list',
    markers: ['header h1', '.el-table', '.el-pagination'],
    run: async (page) => {
      await page.goto('/traces')
      await expect(page.locator('.el-table__row')).toHaveCount(2)
      await expect(page.locator('.el-table')).toContainText('重排窗口为什么没有包含目标片段？')
      await expect(page.getByTestId('trace-evidence-badge').first()).toContainText('含请求证据')
    },
  },
  {
    key: 'trace-detail-t16',
    markers: ['header h1', '[data-testid="trace-detail"]', '.el-timeline'],
    run: async (page) => {
      // VIS-7A：详情由 55% 抽屉改为内主内容区（宽容器分栏、窄屏全主内容区），基础时间线保留
      await page.goto('/traces?trace_id=trace-t16')
      const detail = page.getByTestId('trace-detail')
      await expect(detail).toBeVisible()
      await expect(detail).toContainText('知识库检索')
      await expect(detail).toContainText('rerank_pairs')
      await expect(detail.locator('.el-timeline')).toBeVisible()
      await expect(detail.getByTestId('evidence-disclaimer')).toContainText('仅展示请求观测事实')
      await expect(
        detail.locator(
          '[data-testid="evidence-candidate-row"][data-candidate-id="11111111-2222-4333-8444-555555555555#3"]'
        )
      ).toHaveCount(1)
    },
  },
  {
    key: 'chat-with-sources',
    markers: ['header h1', '[role="log"]', 'textarea', 'button[aria-label], button'],
    run: async (page) => {
      await page.goto('/?session=s-1')
      await expect(page.getByText('RAG 通过先检索后生成的方式回答问题。')).toBeVisible()
      await expect(page.getByText('参考来源')).toBeVisible()
      await expect(page.getByText('rag.md').first()).toBeVisible()
      await expect(page.locator('textarea')).toBeVisible()
    },
  },
  {
    key: 'kb-list',
    markers: ['header h1', 'aside', 'table', 'thead'],
    run: async (page) => {
      await page.goto('/knowledge-base')
      await expect(page.getByRole('heading', { name: '产品手册' })).toBeVisible()
      await expect(page.locator('table')).toContainText('rag-architecture.md')
      await expect(page.locator('table')).toContainText('handoff-report.json')
      await expect(page.locator('table')).toContainText('api-notes.txt')
    },
  },
]

async function collectProbe(page: Page, scenario: Scenario) {
  return page.evaluate((markers: string[]) => {
    const viewport = { width: window.innerWidth, height: window.innerHeight }
    const round = (value: number) => Math.round(value * 10) / 10
    const markerProbes = markers.map((selector) => {
      const elements = Array.from(document.querySelectorAll(selector))
      const visibleElements = elements.filter((el) => {
        const rect = el.getBoundingClientRect()
        const style = getComputedStyle(el)
        return rect.width > 0 && rect.height > 0 && style.visibility !== 'hidden' && style.display !== 'none'
      })
      const el = visibleElements[0]
      if (!el) {
        return {
          selector,
          found: elements.length > 0,
          visible: false,
          top: null,
          bottom: null,
          inFirstScreen: false,
          width: null,
          height: null,
        }
      }
      const rect = el.getBoundingClientRect()
      return {
        selector,
        found: true,
        visible: true,
        top: round(rect.top),
        bottom: round(rect.bottom),
        inFirstScreen: rect.top < viewport.height && rect.bottom > 0,
        width: round(rect.width),
        height: round(rect.height),
      }
    })

    const focusableSelector =
      'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
    const focusables = Array.from(document.querySelectorAll(focusableSelector)).filter((el) => {
      const rect = el.getBoundingClientRect()
      const style = getComputedStyle(el)
      return rect.width > 0 && rect.height > 0 && style.visibility !== 'hidden' && style.display !== 'none'
    })
    const drawer = document.querySelector('.el-drawer')
    const drawerRect = drawer ? drawer.getBoundingClientRect() : null
    const overflowingElements = Array.from(document.querySelectorAll('body *'))
      .filter((el) => {
        const rect = el.getBoundingClientRect()
        return rect.width > 0 && (rect.right > viewport.width + 1 || rect.left < -1)
      })
      .slice(0, 12)
      .map((el) => {
        const rect = el.getBoundingClientRect()
        return {
          tag: el.tagName.toLowerCase(),
          testId: el.getAttribute('data-testid') || null,
          cls: (el.getAttribute('class') || '').slice(0, 80),
          left: round(rect.left),
          right: round(rect.right),
        }
      })

    const log = document.querySelector('[role="log"]')
    const tableWrap = document.querySelector('.overflow-x-auto')

    return {
      viewport,
      darkClass: document.documentElement.classList.contains('dark'),
      reducedMotion: window.matchMedia('(prefers-reduced-motion: reduce)').matches,
      document: {
        scrollWidth: document.documentElement.scrollWidth,
        clientWidth: document.documentElement.clientWidth,
        scrollHeight: document.documentElement.scrollHeight,
        overflowX: Math.max(0, document.documentElement.scrollWidth - window.innerWidth),
      },
      markers: markerProbes,
      focusableCount: focusables.length,
      drawer: drawerRect
        ? { width: round(drawerRect.width), ratio: round(drawerRect.width / viewport.width) }
        : null,
      inPageSectionLinks: document.querySelectorAll('a[href="#conclusion"], a[href="#evidence"], a[href="#review"]').length,
      scrollRegions: {
        log: log ? { clientHeight: log.clientHeight, scrollHeight: log.scrollHeight } : null,
        table: tableWrap
          ? { clientWidth: tableWrap.clientWidth, scrollWidth: tableWrap.scrollWidth }
          : null,
      },
      overflowingElements,
    }
  }, scenario.markers)
}

/** 等待有限 CSS 过渡/动画自然结束（不用固定 sleep），避免抽屉滑入途中截到半屏。 */
async function settleFiniteAnimations(page: Page): Promise<void> {
  await page.evaluate(async () => {
    const finite = document.getAnimations().filter((animation) => {
      const effect = animation.effect
      if (!effect || !('getTiming' in effect)) return false
      const timing = (effect as KeyframeEffect).getTiming()
      return timing.iterations !== Infinity && animation.playState !== 'finished'
    })
    await Promise.all(finite.map((animation) => animation.finished.then(() => undefined, () => undefined)))
  })
}

async function runCombo(
  context: BrowserContext,
  browser: Browser,
  theme: Theme,
  viewportName: ViewportName,
  testOutputDir: string
) {
  const viewport = VIEWPORTS[viewportName]
  const dir = testOutputDir
  fs.mkdirSync(dir, { recursive: true })
  const metrics: Record<string, unknown> = {}
  const relativeFiles: string[] = []

  for (const scenario of SCENARIOS) {
    const page = await context.newPage()
    await page.setViewportSize(viewport)
    await page.clock.setFixedTime(FIXTURE_CLOCK)
    await installVisualMocks(page, theme)
    const consoleErrors: string[] = []
    page.on('pageerror', (error) => consoleErrors.push(error.message))
    try {
      await scenario.run(page)
      await page.evaluate(() => document.fonts.ready)
      await settleFiniteAnimations(page)

      const firstScreenPath = path.join(dir, `${scenario.key}.png`)
      await page.screenshot({ path: firstScreenPath, fullPage: false })
      const probe = await collectProbe(page, scenario)
      relativeFiles.push(`${scenario.key}.png`)
      const regions: Record<string, string> = {}
      for (const region of scenario.regions || []) {
        const target = page.locator(region.selector).first()
        await target.scrollIntoViewIfNeeded()
        await expect(target).toBeInViewport()
        await settleFiniteAnimations(page)
        const relName = `${scenario.key}-${region.key}.png`
        const regionPath = path.join(dir, relName)
        await page.screenshot({ path: regionPath, fullPage: false })
        relativeFiles.push(relName)
        regions[region.key] = relName
      }
      metrics[scenario.key] = {
        screenshot: `${scenario.key}.png`,
        regions,
        ...probe,
        pageErrors: consoleErrors,
      }
      expect(consoleErrors, `${scenario.key} 不应产生未捕获页面错误`).toEqual([])
    } finally {
      await page.close()
    }
  }

  const identity = ensureRunIdentityEnv(REPO_ROOT)
  const environment = buildEnvironmentInfo(browser.version(), viewport)
  writeJsonExclusive(path.join(dir, 'metrics.json'), {
    schemaVersion: 2,
    phase: TASK_LABEL,
    theme,
    viewportName,
    viewport,
    // 真实采集时间与页面固定时钟分开记录
    capturedAt: new Date().toISOString(),
    fixtureTime: FIXTURE_TIME_ISO,
    git: { commit: identity.gitCommit, short: identity.gitCommitShort },
    environment,
    scenarios: metrics,
  })
  relativeFiles.push('metrics.json')

  // 全部断言通过后才尝试正式归档；默认模式不复制任何文件
  commitArchiveScope({
    plan: resolveArchivePlan({
      repoRoot: REPO_ROOT,
      scope: ['visual-baseline', theme, viewportName],
      testOutputDir: dir,
    }),
    sourceDir: dir,
    relativeFiles,
    metadata: {
      kind: 'visual-baseline',
      theme,
      viewportName,
      viewport,
      git: { commit: identity.gitCommit, short: identity.gitCommitShort },
      environment,
    },
  })
}

function durationToMs(value?: string): number {
  if (!value) return Number.NaN
  return value.endsWith('ms') ? Number.parseFloat(value) : Number.parseFloat(value) * 1000
}

for (const theme of ['light', 'dark'] as const) {
  for (const viewportName of ['desktop', 'mobile'] as const) {
    test.describe(`${theme} / ${viewportName}`, () => {
      test.use({ viewport: VIEWPORTS[viewportName] })

      test(`VIS-4A 基线场景与截图（${theme} ${viewportName}）`, async ({ context, browser }, testInfo) => {
        const outputDir = testInfo.outputPath('visual-baseline', theme, viewportName)
        await runCombo(context, browser, theme, viewportName, outputDir)
        expect(fs.existsSync(path.join(outputDir, 'metrics.json'))).toBe(true)
      })
    })
  }
}

test('VIS-4A 减少动态效果：全局动画与过渡被压缩', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await installVisualMocks(page, 'light')
  await page.goto('/project-review')
  await page.getByTestId('report-file-input').setInputFiles(reportFile('full-report.json', FULL_REPORT))
  await expect(page.getByTestId('report-meta')).toBeVisible()
  const durations = await page.evaluate(() => {
    const sample = document.querySelector('[data-testid="report-meta"]') as HTMLElement | null
    if (!sample) return null
    const style = getComputedStyle(sample)
    return {
      animationDuration: style.animationDuration,
      transitionDuration: style.transitionDuration,
      reducedMotion: window.matchMedia('(prefers-reduced-motion: reduce)').matches,
    }
  })
  expect(durations?.reducedMotion).toBe(true)
  expect(durationToMs(durations?.transitionDuration)).toBeLessThanOrEqual(0.02)
  expect(durationToMs(durations?.animationDuration)).toBeLessThanOrEqual(0.02)
})

test('VIS-4A 键盘基线：首 Tab 可跳过导航进入主内容，当前路由唯一标记', async ({ page }) => {
  await page.clock.setFixedTime(FIXTURE_CLOCK)
  await installVisualMocks(page, 'light')
  await page.goto('/traces')
  await expect(page.locator('a[aria-current="page"]')).toHaveCount(1)
  await expect(page.locator('a[aria-current="page"]')).toContainText('链路追踪')
  await page.keyboard.press('Tab')
  await expect(page.locator('.skip-link')).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(page.locator('#main-content')).toBeFocused()
})
