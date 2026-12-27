/**
 * VIS-4B 设计系统真实浏览器验证（route mock，不依赖真实后端/模型）。
 *
 * 覆盖：双主题色板与对比度运行态取值、悬停/键盘焦点（无 outline+ring 双框）、
 * EP 下拉浮层、AppDialog 键盘关闭与焦点返回、登录页、设置页主题切换、
 * 平板 768×1024 / 断点 1024×768 布局与横向溢出，以及正常/减少动效两套截图。
 */
import { expect, test, type Page } from '@playwright/test'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { FULL_REPORT, installVisualMocks } from './visual-fixtures'

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..')
const PHASE = process.env.UI_VISUAL_PHASE || 'vis-4b-after'
const OUT_DIR = process.env.UI_SYSTEM_OUT || path.join(REPO_ROOT, '.local', 'project-assistant', 'ui', PHASE, 'design-system')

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

for (const theme of ['light', 'dark'] as const) {
  test(`VIS-4B ${theme}：品牌色板、焦点单环、悬停与减少动效变量`, async ({ page }) => {
    await page.clock.setFixedTime(new Date('2026-12-27T02:00:00Z'))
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

    const dir = path.join(OUT_DIR, theme, 'desktop')
    fs.mkdirSync(dir, { recursive: true })
    await settleFiniteAnimations(page)
    await page.screenshot({ path: path.join(dir, 'project-review-hover-focus.png') })

    // 减少动态效果：时长变量与计算样式同步归零，并拍一张代表截图
    await page.emulateMedia({ reducedMotion: 'reduce' })
    const reducedMotionFast = await page.evaluate(() =>
      getComputedStyle(document.documentElement).getPropertyValue('--motion-fast').trim()
    )
    expect(cssTimeToMs(reducedMotionFast)).toBeCloseTo(0.01, 5)
    await page.screenshot({ path: path.join(dir, 'project-review-reduced-motion.png') })
  })

  test(`VIS-4B ${theme}：EP 日期下拉浮层与 AppDialog 键盘交互`, async ({ page }) => {
    await page.clock.setFixedTime(new Date('2026-12-27T02:00:00Z'))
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
    fs.mkdirSync(path.join(OUT_DIR, theme, 'desktop'), { recursive: true })
    await popper.screenshot({ path: path.join(OUT_DIR, theme, 'desktop', 'overlay-date-picker.png') })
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
    await page.screenshot({ path: path.join(OUT_DIR, theme, 'desktop', 'overlay-dialog.png') })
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
    fs.mkdirSync(path.join(OUT_DIR, theme, 'mobile'), { recursive: true })
    await page.screenshot({ path: path.join(OUT_DIR, theme, 'mobile', 'overlay-dialog.png') })
  })

  test(`VIS-4B ${theme}：登录页与设置页切换主题无退化`, async ({ browser }) => {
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
      fs.mkdirSync(path.join(OUT_DIR, theme, 'mobile'), { recursive: true })
      await loginPage.screenshot({ path: path.join(OUT_DIR, theme, 'mobile', 'login.png') })
      await loginPage.close()

      const settingsPage = await context.newPage()
      await settingsPage.clock.setFixedTime(new Date('2026-12-27T02:00:00Z'))
      await settingsPage.setViewportSize({ width: 768, height: 1024 })
      await installVisualMocks(settingsPage, theme)
      await settingsPage.goto('/settings')
      await expect(settingsPage.getByRole('heading', { name: '常规设置' })).toBeVisible()
      fs.mkdirSync(path.join(OUT_DIR, theme, 'tablet'), { recursive: true })
      await settingsPage.screenshot({ path: path.join(OUT_DIR, theme, 'tablet', 'settings-initial.png') })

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
      await settingsPage.screenshot({
        path: path.join(OUT_DIR, theme, 'tablet', 'settings-switched.png'),
      })
    } finally {
      await context.close()
    }
  })
}

test('VIS-4B 平板与断点宽度布局：768×1024 与 1024×768 无页面横向溢出', async ({ browser }) => {
  for (const [label, viewport] of [
    ['tablet-768', { width: 768, height: 1024 }],
    ['breakpoint-1024', { width: 1024, height: 768 }],
  ] as const) {
    const context = await browser.newContext({ viewport })
    try {
      const page = await context.newPage()
      await page.clock.setFixedTime(new Date('2026-12-27T02:00:00Z'))
      await installVisualMocks(page, 'light')
      const dir = path.join(OUT_DIR, 'light', label)
      fs.mkdirSync(dir, { recursive: true })

      await page.goto('/project-review')
      await page.getByTestId('report-file-input').setInputFiles(reportFile('full-report.json', FULL_REPORT))
      await expect(page.getByTestId('report-meta')).toBeVisible()
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(viewport.width)
      await settleFiniteAnimations(page)
      await page.screenshot({ path: path.join(dir, 'project-review.png') })

      await page.goto('/?session=s-1')
      await expect(page.getByText('参考来源')).toBeVisible()
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(viewport.width)
      await page.screenshot({ path: path.join(dir, 'chat-with-sources.png') })
    } finally {
      await context.close()
    }
  }
})
