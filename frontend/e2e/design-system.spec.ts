/**
 * VIS-4B 设计系统真实浏览器验证（route mock，不依赖真实后端/模型）。
 *
 * 覆盖：双主题色板与对比度运行态取值、悬停/键盘焦点（无 outline+ring 双框）、
 * EP 下拉浮层、AppDialog 键盘关闭与焦点返回、登录页、设置页主题切换、
 * 平板 768×1024 / 断点 1024×768 布局与横向溢出、正常/减少动效两套截图，以及涟漪三轮与停止行为。
 *
 * 输出保护：截图默认只写各测试独立的 `testInfo.outputPath('design-system')`；只有显式
 * `UI_VISUAL_ARCHIVE=1` 才排他归档到带任务/提交号/真实时间/runId 的唯一目录（默认禁止覆盖）。
 */
import { expect, test, type Locator, type Page, type TestInfo } from '@playwright/test'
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
} from './visual-archive'

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..')
const FIXTURE_CLOCK = new Date(FIXTURE_TIME_ISO)

function reportFile(name: string, payload: object) {
  return { name, mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(payload)) }
}

/** 生产构建的 CSS 压缩器会把 120ms 写成 .12s、0.01ms 写成 1e-5s，统一换算成毫秒比较。 */
function cssTimeToMs(value: string): number {
  const number = Number.parseFloat(value)
  return value.trim().endsWith('ms') ? number : number * 1000
}

function expectedLakeHex(theme: 'light' | 'dark'): string {
  return theme === 'dark' ? '#67e8f9' : '#0e7490'
}

function expectedFocusColorFor(theme: 'light' | 'dark'): string {
  return theme === 'dark' ? 'rgb(145, 186, 255)' : 'rgb(37, 99, 235)'
}

function themeSwitchTargetFor(theme: 'light' | 'dark'): string {
  return theme === 'dark' ? '浅色' : '深色'
}

async function settleFiniteAnimations(page: Page): Promise<void> {
  await page.evaluate(async () => {
    const finite = document.getAnimations().filter((animation) => {
      const effect = animation.effect
      if (!effect || !('getTiming' in effect)) return false
      return (effect as KeyframeEffect).getTiming().iterations !== Infinity && animation.playState !== 'finished'
    })
    await Promise.all(finite.map((animation) => animation.finished.then(() => undefined, () => undefined)))
  })
}

async function installUnauthenticatedMocks(page: Page, theme: 'light' | 'dark'): Promise<void> {
  await page.addInitScript((dark: boolean) => {
    localStorage.setItem('vueuse-dark', dark ? 'true' : 'false')
    sessionStorage.removeItem('token')
    localStorage.removeItem('api_key')
  }, theme === 'dark')
  await page.route(/\/api\//, route =>
    route.fulfill({ status: 200, contentType: 'application/json', body: '{}' })
  )
  await page.routeWebSocket(/\/api\/ws\//, () => {})
}

/** 测试独立输出目录下的截图记录器，保证归档时不漏文件、也不引用其他测试路径。 */
function createRecorder(testInfo: TestInfo) {
  const outDir = testInfo.outputPath('design-system')
  const relativeFiles: string[] = []
  return {
    outDir,
    relativeFiles,
    async shot(target: Page | Locator, relPath: string) {
      const abs = path.join(outDir, relPath)
      fs.mkdirSync(path.dirname(abs), { recursive: true })
      await target.screenshot({ path: abs })
      relativeFiles.push(relPath)
    },
  }
}

function finalizeArchive(params: {
  testInfo: TestInfo
  outDir: string
  relativeFiles: string[]
  scope: string[]
  browserVersion: string
  extra: Record<string, unknown>
}) {
  const identity = ensureRunIdentityEnv(REPO_ROOT)
  commitArchiveScope({
    plan: resolveArchivePlan({
      repoRoot: REPO_ROOT,
      scope: ['design-system', ...params.scope],
      testOutputDir: params.outDir,
    }),
    sourceDir: params.outDir,
    relativeFiles: params.relativeFiles,
    metadata: {
      kind: 'design-system',
      scope: params.scope,
      git: { commit: identity.gitCommit, short: identity.gitCommitShort },
      environment: buildEnvironmentInfo(params.browserVersion),
      ...params.extra,
    },
  })
}

for (const theme of ['light', 'dark'] as const) {
  test(`VIS-4B ${theme}：品牌色板、焦点单环、悬停与减少动效变量`, async ({ page, browser }, testInfo) => {
    const rec = createRecorder(testInfo)
    await page.clock.setFixedTime(FIXTURE_CLOCK)
    await page.setViewportSize({ width: 1440, height: 900 })
    await installVisualMocks(page, theme)
    await page.goto('/project-review')
    await page.getByTestId('report-file-input').setInputFiles(reportFile('full-report.json', FULL_REPORT))
    await expect(page.getByTestId('report-meta')).toBeVisible()

    const tokens = await page.evaluate(() => {
      const root = getComputedStyle(document.documentElement)
      return {
        pageBg: getComputedStyle(document.body).backgroundColor,
        surface: root.getPropertyValue('--color-surface').trim(),
        lake: root.getPropertyValue('--color-lake').trim(),
        focus: root.getPropertyValue('--color-focus').trim(),
        motionFast: root.getPropertyValue('--motion-fast').trim(),
        darkClass: document.documentElement.classList.contains('dark'),
      }
    })
    expect(tokens.darkClass).toBe(theme === 'dark')
    expect(tokens.lake.toLowerCase()).toBe(expectedLakeHex(theme))
    expect(cssTimeToMs(tokens.motionFast)).toBeCloseTo(120, 5)
    expect(tokens.pageBg).not.toBe('rgba(0, 0, 0, 0)')

    const importButton = page.getByTestId('import-report')
    const beforeHover = await importButton.evaluate((el) => getComputedStyle(el).backgroundColor)
    await importButton.hover()
    await expect
      .poll(() => importButton.evaluate((el) => getComputedStyle(el).backgroundColor))
      .not.toBe(beforeHover)

    // 键盘模态下聚焦，检查使用全局 outline 且无额外 ring box-shadow
    await page.keyboard.press('Tab')
    await importButton.focus()
    const expectedFocusColor = expectedFocusColorFor(theme)
    await expect
      .poll(() => importButton.evaluate((el) => getComputedStyle(el).outlineColor))
      .toBe(expectedFocusColor)
    const settledFocusStyle = await importButton.evaluate((el) => {
      const style = getComputedStyle(el)
      return {
        outlineStyle: style.outlineStyle,
        outlineWidth: style.outlineWidth,
        boxShadow: style.boxShadow,
      }
    })
    expect(settledFocusStyle.outlineStyle).toBe('solid')
    expect(settledFocusStyle.outlineWidth).toBe('2px')
    expect(settledFocusStyle.boxShadow).toBe('none')

    await settleFiniteAnimations(page)
    await rec.shot(page, `${theme}/desktop/project-review-hover-focus.png`)

    // 减少动态效果：时长变量与计算样式同步归零，并拍一张代表截图
    await page.emulateMedia({ reducedMotion: 'reduce' })
    const reducedMotionFast = await page.evaluate(() =>
      getComputedStyle(document.documentElement).getPropertyValue('--motion-fast').trim()
    )
    expect(cssTimeToMs(reducedMotionFast)).toBeCloseTo(0.01, 5)
    await rec.shot(page, `${theme}/desktop/project-review-reduced-motion.png`)

    finalizeArchive({
      testInfo,
      outDir: rec.outDir,
      relativeFiles: rec.relativeFiles,
      scope: [`tokens-${theme}`],
      browserVersion: browser.version(),
      extra: { theme },
    })
  })

  test(`VIS-4B ${theme}：EP 日期下拉浮层与 AppDialog 键盘交互`, async ({ page, browser }, testInfo) => {
    const rec = createRecorder(testInfo)
    await page.clock.setFixedTime(FIXTURE_CLOCK)
    await page.setViewportSize({ width: 1440, height: 900 })
    await installVisualMocks(page, theme)

    // 下拉浮层挂在 body 下（不在 Vue 树内），主题变量同样生效
    await page.goto('/traces')
    const dateTrigger = page.getByPlaceholder('开始日期')
    await dateTrigger.click()
    const popper = page.locator('.el-picker__popper').first()
    await expect(popper).toBeVisible()
    await settleFiniteAnimations(page)
    const popperStyle = await popper.evaluate((el) => {
      const style = getComputedStyle(el)
      return { backgroundColor: style.backgroundColor, borderColor: style.borderTopColor }
    })
    expect(popperStyle.backgroundColor).not.toBe('rgba(0, 0, 0, 0)')
    await rec.shot(popper, `${theme}/desktop/overlay-date-picker.png`)
    await page.keyboard.press('Escape')
    await expect(popper).toBeHidden()
    const focusInClosedPopper = await page.evaluate(() => Boolean(document.activeElement?.closest('.el-picker__popper')))
    expect(focusInClosedPopper).toBe(false)

    // AppDialog：键盘 Esc 关闭与焦点返回触发按钮
    await page.goto('/knowledge-base')
    await expect(page.getByRole('heading', { name: '产品手册' })).toBeVisible()
    const createTrigger = page.getByRole('button', { name: '新建知识库' })
    await createTrigger.click()
    const dialog = page.locator('.el-dialog', { hasText: '创建知识库' })
    await expect(dialog).toBeVisible()
    await settleFiniteAnimations(page)
    await rec.shot(page, `${theme}/desktop/overlay-dialog.png`)
    await page.keyboard.press('Escape')
    await expect(dialog).toBeHidden()
    await expect(createTrigger).toBeFocused()

    // 移动视口下 AppDialog（上传弹窗由移动顶栏按钮触发）受 max-width 约束，无页面横向溢出
    await page.setViewportSize({ width: 390, height: 844 })
    await page.locator('button[title="上传文档"]').click()
    const uploadDialog = page.locator('.el-dialog', { hasText: '上传文档' })
    await expect(uploadDialog).toBeVisible()
    await settleFiniteAnimations(page)
    const dialogFit = await uploadDialog.evaluate((el) => ({
      overflowX: Math.max(0, document.documentElement.scrollWidth - window.innerWidth),
      dialogRight: el.getBoundingClientRect().right,
      width: window.innerWidth,
    }))
    expect(dialogFit.overflowX).toBe(0)
    expect(dialogFit.dialogRight).toBeLessThanOrEqual(dialogFit.width)
    await rec.shot(page, `${theme}/mobile/overlay-dialog.png`)

    finalizeArchive({
      testInfo,
      outDir: rec.outDir,
      relativeFiles: rec.relativeFiles,
      scope: [`overlays-${theme}`],
      browserVersion: browser.version(),
      extra: { theme },
    })
  })

  test(`VIS-4B ${theme}：登录页与设置页切换主题无退化`, async ({ browser }, testInfo) => {
    const rec = createRecorder(testInfo)
    const context = await browser.newContext()
    try {
      const loginPage = await context.newPage()
      await loginPage.setViewportSize({ width: 390, height: 844 })
      await installUnauthenticatedMocks(loginPage, theme)
      await loginPage.goto('/login')
      await expect(loginPage.getByRole('heading', { name: '知澜' })).toBeVisible()
      await expect(loginPage.getByPlaceholder('3-64 位字母、数字、下划线或短横线').first()).toBeVisible()
      const loginOverflow = await loginPage.evaluate(() =>
        Math.max(0, document.documentElement.scrollWidth - window.innerWidth)
      )
      expect(loginOverflow).toBe(0)
      await rec.shot(loginPage, `${theme}/mobile/login.png`)
      await loginPage.close()

      const settingsPage = await context.newPage()
      await settingsPage.clock.setFixedTime(FIXTURE_CLOCK)
      await settingsPage.setViewportSize({ width: 768, height: 1024 })
      await installVisualMocks(settingsPage, theme)
      await settingsPage.goto('/settings')
      await expect(settingsPage.getByRole('heading', { name: '常规设置' })).toBeVisible()
      await rec.shot(settingsPage, `${theme}/tablet/settings-initial.png`)

      const targetButtonName = themeSwitchTargetFor(theme)
      await settingsPage.getByRole('button', { name: targetButtonName, exact: true }).click()
      const expectedDarkAfterSwitch = targetButtonName === '深色'
      await expect
        .poll(() => settingsPage.evaluate(() => document.documentElement.classList.contains('dark')))
        .toBe(expectedDarkAfterSwitch)
      const afterSwitchTheme = await settingsPage.evaluate(() => ({
        dark: document.documentElement.classList.contains('dark'),
        overflowX: Math.max(0, document.documentElement.scrollWidth - window.innerWidth),
      }))
      expect(afterSwitchTheme.dark).toBe(expectedDarkAfterSwitch)
      expect(afterSwitchTheme.overflowX).toBe(0)
      await settleFiniteAnimations(settingsPage)
      await rec.shot(settingsPage, `${theme}/tablet/settings-switched.png`)
    } finally {
      await context.close()
    }

    finalizeArchive({
      testInfo,
      outDir: rec.outDir,
      relativeFiles: rec.relativeFiles,
      scope: [`auth-settings-${theme}`],
      browserVersion: browser.version(),
      extra: { theme },
    })
  })
}

test('VIS-4B 平板与断点宽度布局：768×1024 与 1024×768 无页面横向溢出', async ({ browser }, testInfo) => {
  const rec = createRecorder(testInfo)
  for (const [label, viewport] of [
    ['tablet-768', { width: 768, height: 1024 }],
    ['breakpoint-1024', { width: 1024, height: 768 }],
  ] as const) {
    const context = await browser.newContext({ viewport })
    try {
      const page = await context.newPage()
      await page.clock.setFixedTime(FIXTURE_CLOCK)
      await installVisualMocks(page, 'light')

      await page.goto('/project-review')
      await page.getByTestId('report-file-input').setInputFiles(reportFile('full-report.json', FULL_REPORT))
      await expect(page.getByTestId('report-meta')).toBeVisible()
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(viewport.width)
      await settleFiniteAnimations(page)
      await rec.shot(page, `light/${label}/project-review.png`)

      await page.goto('/?session=s-1')
      await expect(page.getByText('参考来源')).toBeVisible()
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(viewport.width)
      await rec.shot(page, `light/${label}/chat-with-sources.png`)
    } finally {
      await context.close()
    }
  }

  finalizeArchive({
    testInfo,
    outDir: rec.outDir,
    relativeFiles: rec.relativeFiles,
    scope: ['tablet-breakpoint'],
    browserVersion: browser.version(),
    extra: { theme: 'light' },
  })
})

test('VIS-4B 涟漪最多三轮、取消即停止且尊重减少动态效果', async ({ browser }) => {
  for (const reducedMotion of ['no-preference', 'reduce'] as const) {
    const context = await browser.newContext({ reducedMotion, viewport: { width: 1280, height: 800 } })
    try {
      const page = await context.newPage()
      await page.goto('/login')
      await page.evaluate(() => document.fonts.ready)
      const probe = await page.evaluate(async () => {
        const host = document.createElement('div')
        host.id = 'ripple-probe'
        host.className = 'ripple-active'
        host.style.width = '40px'
        host.style.height = '40px'
        document.body.appendChild(host)
        // 先强制样式计算并等下一帧，确保新插入元素的 CSS 动画 timing 已解析
        const style = getComputedStyle(host)
        const cssIterations = style.animationIterationCount
        await new Promise((resolve) => requestAnimationFrame(() => resolve(null)))
        const running = host.getAnimations()
        const beforeCancel = {
          count: running.length,
          cssIterations,
          iterations: running.map((a) => a.effect?.getTiming().iterations),
          duration: getComputedStyle(host).animationDuration,
          reducedMotion: window.matchMedia('(prefers-reduced-motion: reduce)').matches,
        }
        // 模拟取消/完成/离页：移除类后动画立即停止，不残留后台动画
        host.classList.remove('ripple-active')
        const afterCancelCount = host.getAnimations().length
        host.remove()
        return { beforeCancel, afterCancelCount }
      })
      expect(probe.beforeCancel.count).toBe(1)
      // 正常模式固定 3 轮；减少动态模式全局规则更严格（1 次、0.01ms），二者都绝不无限循环
      const expectedIterations = { 'no-preference': ['3', [3]], reduce: ['1', [1]] } as const
      expect(probe.beforeCancel.cssIterations).toBe(expectedIterations[reducedMotion][0])
      expect(probe.beforeCancel.iterations).toEqual(expectedIterations[reducedMotion][1])
      expect(probe.afterCancelCount).toBe(0)
      expect(probe.beforeCancel.reducedMotion).toBe(reducedMotion === 'reduce')
      const durationMs = cssTimeToMs(probe.beforeCancel.duration)
      const bounds = { 'no-preference': [1599, 1601], reduce: [0, 0.02] } as const
      expect(durationMs).toBeGreaterThanOrEqual(bounds[reducedMotion][0])
      expect(durationMs).toBeLessThanOrEqual(bounds[reducedMotion][1])
    } finally {
      await context.close()
    }
  }
})
