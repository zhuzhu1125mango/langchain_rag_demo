/**
 * VIS-7A 请求证据与阶段导航视觉归档（route mock，不依赖真实后端/模型/生产数据）。
 *
 * 普通 E2E（默认）：截图与 metrics.json 只写本测试独立的 `testInfo.outputPath(...)`；
 * 显式 `UI_VISUAL_ARCHIVE=1` 时，在各组合断言全部通过后通过 `commitArchiveScope` 排他复制到
 * `<archiveRoot>/<task>--<commit12>--<UTC>--<runId>/vis-7a-trace-evidence/<theme>/<viewport>/`。
 *
 * 覆盖：浅/深 × 桌面 1440×900 / 平板 768×1024 / 手机 390×844，关键状态：
 * 追踪列表、T16 详情（概览/阶段流程/候选表）、旧 Trace 无证据、截断降级（零分/缺分/未知码）、
 * 不支持版本提示、多调用（Agent r2）。
 */
import { expect, test, type Browser, type BrowserContext, type Page } from '@playwright/test'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  T16_DOC_UUID,
  VIS7A_TRACE_LIST,
  installTraceRoutes,
  installVisualMocks
} from './visual-fixtures'
import {
  FIXTURE_TIME_ISO,
  buildEnvironmentInfo,
  commitArchiveScope,
  ensureRunIdentityEnv,
  resolveArchivePlan,
  writeJsonExclusive
} from './visual-archive'

type Theme = 'light' | 'dark'
type ViewportName = 'desktop' | 'tablet' | 'mobile'

const VIEWPORTS: Record<ViewportName, { width: number; height: number }> = {
  desktop: { width: 1440, height: 900 },
  tablet: { width: 768, height: 1024 },
  mobile: { width: 390, height: 844 }
}

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..')
const TASK_LABEL = 'vis-7a-trace-evidence'
const FIXTURE_CLOCK = new Date(FIXTURE_TIME_ISO)
const T16_TARGET = `${T16_DOC_UUID}#3`

interface Shot {
  name: string
  /** 截图前把目标滚动到滚动容器顶部（仅使用块级对齐，不引入动画）。 */
  scrollTo?: string
}

interface Scenario {
  key: string
  prepare: (page: Page) => Promise<void>
  shots: Shot[]
}

const SCENARIOS: Scenario[] = [
  {
    key: 'trace-list',
    prepare: async (page) => {
      await page.goto('/traces')
      await expect(page.locator('.el-table__row')).toHaveCount(VIS7A_TRACE_LIST.total)
      await expect(page.getByTestId('trace-evidence-badge').first()).toContainText('含请求证据')
    },
    shots: [{ name: 'trace-list' }]
  },
  {
    key: 't16-detail',
    prepare: async (page) => {
      await page.goto('/traces?trace_id=trace-t16')
      const detail = page.getByTestId('trace-detail')
      await expect(detail).toBeVisible()
      await expect(detail.getByTestId('evidence-disclaimer')).toContainText('仅展示请求观测事实')
      await detail.locator('[data-testid="evidence-call-option"][data-retrieval-id="r1"]').click()
      await detail.locator('[data-testid="evidence-stage-option"][data-stage-name="fusion"]').click()
      await expect(
        detail.locator(`[data-testid="evidence-candidate-row"][data-candidate-id="${T16_TARGET}"]`)
      ).toHaveCount(1)
      await expect(detail.getByTestId('trace-base-timeline')).toContainText('rerank_pairs')
    },
    shots: [
      { name: 't16-detail-top' },
      { name: 't16-detail-evidence', scrollTo: '[data-testid="trace-evidence-section"]' },
      { name: 't16-detail-candidates', scrollTo: '[data-testid="evidence-stage-panel"]' }
    ]
  },
  {
    key: 'old-trace',
    prepare: async (page) => {
      await page.goto('/traces?trace_id=trace-old-01')
      const detail = page.getByTestId('trace-detail')
      await expect(detail).toBeVisible()
      await expect(detail.getByTestId('trace-empty-evidence')).toContainText('无请求级检索证据（历史记录）')
      await expect(detail.getByTestId('trace-base-timeline')).toContainText('知识库检索')
    },
    shots: [
      { name: 'old-trace-top' },
      { name: 'old-trace-no-evidence', scrollTo: '[data-testid="trace-evidence-section"]' }
    ]
  },
  {
    key: 'degraded-trim',
    prepare: async (page) => {
      await page.goto('/traces?trace_id=trace-7a-degraded')
      const detail = page.getByTestId('trace-detail')
      await expect(detail).toBeVisible()
      await expect(detail.getByTestId('evidence-trim-notice')).toContainText('证据已被总大小裁剪')
      await expect(detail.getByTestId('stage-trim-notice')).toContainText('证据裁剪：省略 3 条')
      await expect(detail.getByTestId('evidence-candidate-table')).toContainText('重排窗口外淘汰')
      await expect(detail.locator('[data-testid="evidence-candidate-row"][data-candidate-id="doc-zero#0"]')).toContainText('0')
    },
    shots: [{ name: 'degraded-trim', scrollTo: '[data-testid="evidence-stage-panel"]' }]
  },
  {
    key: 'invalid-evidence',
    prepare: async (page) => {
      await page.goto('/traces?trace_id=trace-7a-invalid')
      const detail = page.getByTestId('trace-detail')
      await expect(detail).toBeVisible()
      await expect(detail.getByTestId('trace-evidence-invalid')).toContainText('schema_version=99')
      await expect(detail.getByTestId('trace-base-timeline')).toContainText('知识库检索')
    },
    shots: [{ name: 'invalid-evidence', scrollTo: '[data-testid="trace-evidence-section"]' }]
  },
  {
    key: 'multi-call',
    prepare: async (page) => {
      await page.goto('/traces?trace_id=trace-7a-multi')
      const detail = page.getByTestId('trace-detail')
      await expect(detail).toBeVisible()
      await detail.locator('[data-testid="evidence-call-option"][data-retrieval-id="r2"]').click()
      await expect(detail.getByTestId('evidence-candidate-table')).toContainText('same-doc#1')
    },
    shots: [{ name: 'multi-call-r2', scrollTo: '[data-testid="trace-evidence-section"]' }]
  }
]

async function settleAnimations(page: Page): Promise<void> {
  await page.evaluate(async () => {
    const finite = document.getAnimations().filter((animation) => {
      const effect = animation.effect
      if (!effect || !('getTiming' in effect)) return false
      return (effect as KeyframeEffect).getTiming().iterations !== Infinity && animation.playState !== 'finished'
    })
    await Promise.all(finite.map((animation) => animation.finished.then(() => undefined, () => undefined)))
    await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()))
  })
}

async function collectProbe(page: Page) {
  return page.evaluate(() => {
    const round = (value: number) => Math.round(value * 10) / 10
    const visible = (el: Element) => {
      const style = getComputedStyle(el)
      const rect = el.getBoundingClientRect()
      return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0
    }
    const h1s = Array.from(document.querySelectorAll('main h1')).filter(visible)
    const detail = document.querySelector('[data-testid="trace-detail"]')
    const focusables = Array.from(
      document.querySelectorAll<HTMLElement>(
        'main button:not([disabled]), main a[href], main input:not([disabled]), main summary, main [tabindex]:not([tabindex="-1"])'
      )
    ).filter(visible)
    return {
      viewport: { width: window.innerWidth, height: window.innerHeight },
      darkClass: document.documentElement.classList.contains('dark'),
      reducedMotion: window.matchMedia('(prefers-reduced-motion: reduce)').matches,
      document: {
        scrollWidth: document.documentElement.scrollWidth,
        clientWidth: document.documentElement.clientWidth,
        overflowX: Math.max(0, document.documentElement.scrollWidth - window.innerWidth)
      },
      h1Texts: h1s.map((el) => (el.textContent || '').trim()),
      detail: detail ? { width: round(detail.getBoundingClientRect().width), visible: visible(detail) } : null,
      focusableCount: focusables.length,
      callOptions: document.querySelectorAll('[data-testid="evidence-call-option"]').length,
      stageOptions: document.querySelectorAll('[data-testid="evidence-stage-option"]').length,
      candidateRows: document.querySelectorAll('[data-testid="evidence-candidate-row"]').length,
      timestamps: document.querySelectorAll('.el-timeline-item').length
    }
  })
}

async function runCombo(
  context: BrowserContext,
  browser: Browser,
  theme: Theme,
  viewportName: ViewportName,
  outDir: string
): Promise<void> {
  const viewport = VIEWPORTS[viewportName]
  fs.mkdirSync(outDir, { recursive: true })
  const metrics: Record<string, unknown> = {}
  const relativeFiles: string[] = []

  for (const scenario of SCENARIOS) {
    const page = await context.newPage()
    await page.setViewportSize(viewport)
    await page.clock.setFixedTime(FIXTURE_CLOCK)
    await installVisualMocks(page, theme)
    await installTraceRoutes(page)
    const pageErrors: string[] = []
    page.on('pageerror', (error) => pageErrors.push(error.message))
    try {
      await scenario.prepare(page)
      await page.evaluate(() => document.fonts.ready)
      await settleAnimations(page)

      const shotFiles: string[] = []
      for (const shot of scenario.shots) {
        if (shot.scrollTo) {
          const target = page.locator(shot.scrollTo).first()
          await expect(target).toBeVisible()
          await target.evaluate((el) => el.scrollIntoView({ block: 'start' }))
          await settleAnimations(page)
        }
        const relName = `${shot.name}.png`
        await page.screenshot({ path: path.join(outDir, relName), fullPage: false })
        relativeFiles.push(relName)
        shotFiles.push(relName)
      }

      const probe = await collectProbe(page)
      metrics[scenario.key] = { shots: shotFiles, ...probe, pageErrors }
      expect(pageErrors, `${scenario.key} 不应产生未捕获页面错误`).toEqual([])
      expect(probe.document.overflowX, `${scenario.key} 不应有页面横向溢出`).toBe(0)
      expect(probe.h1Texts, `${scenario.key} 应仅有唯一主标题`).toEqual(['链路追踪'])
      expect(probe.darkClass).toBe(theme === 'dark')
      if (scenario.key === 't16-detail' || scenario.key === 'degraded-trim') {
        expect(probe.detail?.visible).toBe(true)
      }
    } finally {
      await page.close()
    }
  }

  const identity = ensureRunIdentityEnv(REPO_ROOT)
  const environment = buildEnvironmentInfo(browser.version(), viewport)
  writeJsonExclusive(path.join(outDir, 'metrics.json'), {
    schemaVersion: 1,
    phase: TASK_LABEL,
    theme,
    viewportName,
    viewport,
    capturedAt: new Date().toISOString(),
    fixtureTime: FIXTURE_TIME_ISO,
    git: { commit: identity.gitCommit, short: identity.gitCommitShort },
    environment,
    scenarios: metrics
  })
  relativeFiles.push('metrics.json')

  commitArchiveScope({
    plan: resolveArchivePlan({
      repoRoot: REPO_ROOT,
      scope: [TASK_LABEL, theme, viewportName],
      testOutputDir: outDir
    }),
    sourceDir: outDir,
    relativeFiles,
    metadata: {
      kind: 'vis-7a-trace-evidence',
      theme,
      viewportName,
      viewport,
      git: { commit: identity.gitCommit, short: identity.gitCommitShort },
      environment
    }
  })
}

for (const theme of ['light', 'dark'] as const) {
  for (const viewportName of ['desktop', 'tablet', 'mobile'] as const) {
    test(`VIS-7A 视觉归档：${theme} / ${viewportName}`, async ({ context, browser }, testInfo) => {
      const outDir = testInfo.outputPath('vis-7a-trace-evidence', theme, viewportName)
      await runCombo(context, browser, theme, viewportName, outDir)
      expect(fs.existsSync(path.join(outDir, 'metrics.json'))).toBe(true)
    })
  }
}
