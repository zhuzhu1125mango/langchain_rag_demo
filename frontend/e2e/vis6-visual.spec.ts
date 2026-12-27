/**
 * VIS-6 项目交接页视觉归档（route mock，固定时钟与合成夹具）。
 *
 * 普通运行：截图只写入 testInfo.outputPath(...)，不覆盖任何历史目录；
 * 正式归档：UI_VISUAL_ARCHIVE=1 UI_VISUAL_TASK=vis-6-project-review
 *   （可选 UI_VISUAL_ARCHIVE_ROOT=<绝对目录>）→ 排他复制到
 *   <archiveRoot>/<task>--<commit12>--<真实UTC>--<runId>/vis-6-project-review/<theme>/<viewport>/。
 */
import { expect, test, type Page } from '@playwright/test'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { FULL_REPORT, installVisualMocks } from './visual-fixtures'
import {
  FIXTURE_TIME_ISO,
  buildEnvironmentInfo,
  commitArchiveScope,
  ensureRunIdentityEnv,
  resolveArchivePlan,
  writeJsonExclusive,
} from './visual-archive'

type Theme = 'light' | 'dark'
type ViewportName = 'desktop' | 'tablet' | 'mobile'

const VIEWPORTS: Record<ViewportName, { width: number; height: number }> = {
  desktop: { width: 1440, height: 900 },
  tablet: { width: 768, height: 1024 },
  mobile: { width: 390, height: 844 },
}
const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..')
const FIXTURE_CLOCK = new Date(FIXTURE_TIME_ISO)

function reportFile(name: string, payload: object) {
  return { name, mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(payload)) }
}

async function settle(page: Page): Promise<void> {
  await page.evaluate(() => document.fonts.ready)
  await page.evaluate(async () => {
    const finite = document
      .getAnimations()
      .filter((animation) => {
        const effect = animation.effect
        if (!effect || !('getTiming' in effect)) return false
        const timing = (effect as KeyframeEffect).getTiming()
        return timing.iterations !== Infinity && animation.playState !== 'finished'
      })
    await Promise.all(finite.map((animation) => animation.finished.then(() => undefined, () => undefined)))
  })
}

async function importFullReport(page: Page): Promise<void> {
  await page.goto('/project-review')
  await expect(page.getByTestId('empty-state')).toBeVisible()
  await page.getByTestId('report-file-input').setInputFiles(reportFile('full-report.json', FULL_REPORT))
  await expect(page.getByTestId('report-meta')).toContainText('m2-05-full-e2e')
  await expect(page.getByTestId('core-conclusion')).toBeVisible()
}

async function probe(page: Page) {
  return page.evaluate(() => {
    const visible = (selector: string) => {
      const el = document.querySelector(selector) as HTMLElement | null
      if (!el) return false
      const style = getComputedStyle(el)
      const rect = el.getBoundingClientRect()
      return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0
    }
    const layout = document.querySelector('[data-layout]') as HTMLElement | null
    return {
      viewport: { width: window.innerWidth, height: window.innerHeight },
      documentOverflowX: Math.max(0, document.documentElement.scrollWidth - window.innerWidth),
      layout: layout?.getAttribute('data-layout') ?? null,
      mobileDetail: layout?.getAttribute('data-mobile-detail') ?? null,
      h1: (document.querySelector('main h1')?.textContent || '').trim(),
      coreConclusionVisible: visible('[data-testid="core-conclusion"]'),
      listVisible: visible('[data-testid="check-list-pane"]'),
      detailVisible: visible('[data-testid="check-detail-pane"]'),
      comparisonVisible: visible('[data-testid="comparison"]'),
      qaPanelVisible: visible('[data-testid="qa-panel"]'),
    }
  })
}

async function runCombo(
  page: Page,
  theme: Theme,
  viewportName: ViewportName,
  outDir: string
): Promise<void> {
  fs.mkdirSync(outDir, { recursive: true })
  const files: string[] = []
  const shots: Record<string, string> = {}
  const shot = async (name: string) => {
    await settle(page)
    const rel = `${name}.png`
    await page.screenshot({ path: path.join(outDir, rel), fullPage: false })
    files.push(rel)
    shots[name] = rel
  }

  await page.clock.setFixedTime(FIXTURE_CLOCK)
  await page.setViewportSize(VIEWPORTS[viewportName])
  await installVisualMocks(page, theme)
  await importFullReport(page)

  if (viewportName === 'desktop') {
    // 1) 首屏核心结论与首个待处理事项
    await shot('desktop-summary')
    // 2) 检查项列表 + 详情（配置声明与观察值对照 + 关联证据）
    await page.getByTestId('section-evidence').scrollIntoViewIfNeeded()
    await expect(page.getByTestId('comparison')).toBeVisible()
    await shot('desktop-workspace-config')
    // 3) 切换交接记录：当前/历史记录与证据联动
    await page.getByTestId('check-item-handoff-HANDOFF-1').click()
    await expect(page.getByTestId('check-detail')).toContainText('当前记录 H-NEW')
    await page.getByTestId('check-detail').scrollIntoViewIfNeeded()
    await shot('desktop-workspace-handoff')
    // 4) 追问区域：模型不可用提示 + 独立证据勾选/发送范围提示
    await page.getByTestId('open-qa-panel').click()
    await expect(page.getByTestId('qa-model-status')).toContainText('本地模型当前不可用')
    await page.getByTestId('qa-section').scrollIntoViewIfNeeded()
    await shot('desktop-qa')
  } else {
    // 窄屏：首屏 → 检查项列表 → 详情
    await shot(`${viewportName}-list`)
    await page.getByTestId('section-evidence').scrollIntoViewIfNeeded()
    await expect(page.getByTestId('check-list-pane')).toBeVisible()
    await shot(`${viewportName}-list-workspace`)
    const detailCheck =
      viewportName === 'tablet' ? 'RUNTIME-CONFIG' : 'RUNTIME-TESTS'
    const item = page.getByTestId(`check-item-runtime-${detailCheck}`)
    await item.scrollIntoViewIfNeeded()
    await item.click()
    await expect(page.getByTestId('check-detail-pane')).toBeVisible()
    await expect(page.getByTestId('check-list-pane')).toBeHidden()
    await shot(`${viewportName}-detail`)
  }

  const metrics = await probe(page)
  writeJsonExclusive(path.join(outDir, 'metrics.json'), {
    schemaVersion: 1,
    kind: 'vis-6-project-review',
    theme,
    viewportName,
    capturedAt: new Date().toISOString(),
    fixtureTime: FIXTURE_TIME_ISO,
    shots,
    metrics,
  })
  files.push('metrics.json')

  const identity = ensureRunIdentityEnv(REPO_ROOT)
  commitArchiveScope({
    plan: resolveArchivePlan({
      repoRoot: REPO_ROOT,
      scope: ['vis-6-project-review', theme, viewportName],
      testOutputDir: outDir,
    }),
    sourceDir: outDir,
    relativeFiles: files,
    metadata: {
      kind: 'vis-6-project-review',
      theme,
      viewportName,
      viewport: VIEWPORTS[viewportName],
      git: { commit: identity.gitCommit, short: identity.gitCommitShort },
      environment: buildEnvironmentInfo(page.context().browser()?.version() || 'unknown', VIEWPORTS[viewportName]),
      metrics,
    },
  })
}

for (const theme of ['light', 'dark'] as const) {
  for (const viewportName of ['desktop', 'tablet', 'mobile'] as const) {
    test(`VIS-6 视觉归档 ${theme} ${viewportName}`, async ({ page }, testInfo) => {
      test.setTimeout(60_000)
      const outDir = testInfo.outputPath('vis-6', theme, viewportName)
      await runCombo(page, theme, viewportName, outDir)
      expect(fs.existsSync(path.join(outDir, 'metrics.json'))).toBe(true)
    })
  }
}
