/**
 * VIS-5 导航与响应式框架真实浏览器验收（route mock，不依赖真实后端/模型）。
 *
 * 验收重点（不只测 document overflowX=0）：
 * - 品牌副标题、项目/知识/系统分组、无「工作台」空入口、默认路由 / 不变、选中态浅底+位置标记；
 * - 桌面 256/64 折叠与图标可访问名称；子路由父菜单高亮；聊天会话列表/切换保留；
 * - 移动抽屉 inert 焦点隔离、Tab 循环、Esc/遮罩/路由关闭、焦点返回汉堡、断点 1023↔1024 自动处理；
 * - 控件/抽屉在窄屏（含 320px）视口内可见、弹层边界、文字换行、内部横向滚动容器可操作；
 * - Element Plus 中文日期选择器月份/星期、浅/深主题与键盘交互。
 */
import { expect, test, type Page } from '@playwright/test'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { FULL_REPORT, installVisualMocks } from './visual-fixtures'
import {
  SHOT_VIEWPORTS,
  VIS5_SHOT_SCENARIOS,
  collectDrawerDiagnostics,
  prepareVis5ShotPage,
  settleVis5Animations,
  waitForDrawerReady,
  type ShotTheme,
  type ShotViewport,
} from './vis5-scenarios'
import {
  buildEnvironmentInfo,
  commitArchiveScope,
  ensureRunIdentityEnv,
  resolveArchivePlan,
} from './visual-archive'

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..')

function hexToRgbString(hex: string): string {
  const clean = hex.trim().replace('#', '')
  const r = Number.parseInt(clean.slice(0, 2), 16)
  const g = Number.parseInt(clean.slice(2, 4), 16)
  const b = Number.parseInt(clean.slice(4, 6), 16)
  return `rgb(${r}, ${g}, ${b})`
}

/** 通用布局与内部裁切探测（纯返回数据，断言在 test 内直接写）。 */
async function probeShellLayout(page: Page, requireAsideInViewport = false) {
  return page.evaluate((needAsideFit: boolean) => {
    const vw = window.innerWidth
    const vh = window.innerHeight
    const aside = document.querySelector('#app-sidebar, aside')
    const main = document.querySelector('main')
    const asideRect = aside?.getBoundingClientRect() || null
    const mainRect = main?.getBoundingClientRect() || null

    // 找出视口外可交互控件：若被 overflow-x auto/scroll 容器包裹则属于「内部可滚动」，不算未保护裁切
    const interactive = Array.from(
      document.querySelectorAll<HTMLElement>('main button, main a[href], main input, main select, main textarea, aside button, aside a[href]')
    )
    const unprotectedOffscreen: string[] = []
    for (const el of interactive) {
      let visible = true
      let node: HTMLElement | null = el
      while (node) {
        const s = getComputedStyle(node)
        if (s.display === 'none' || s.visibility === 'hidden') visible = false
        node = node.parentElement
      }
      if (!visible || el.closest('[inert]')) continue
      const rect = el.getBoundingClientRect()
      if (rect.width === 0 || rect.height === 0) continue
      const outside = rect.left < -1 || rect.right > vw + 1
      if (!outside) continue
      let ancestor: HTMLElement | null = el.parentElement
      let hasScrollParent = false
      while (ancestor) {
        const ox = getComputedStyle(ancestor).overflowX
        if (ox === 'auto' || ox === 'scroll') {
          hasScrollParent = true
          break
        }
        ancestor = ancestor.parentElement
      }
      if (!hasScrollParent) unprotectedOffscreen.push(`${el.tagName}.${(el.className || '').toString().slice(0, 40)}`)
    }

    return {
      viewport: { width: vw, height: vh },
      documentOverflowX: Math.max(0, document.documentElement.scrollWidth - vw),
      bodyScrollHeight: document.documentElement.scrollHeight,
      aside: asideRect
        ? { left: asideRect.left, right: asideRect.right, width: asideRect.width, visibility: aside ? getComputedStyle(aside).visibility : '' }
        : null,
      main: mainRect ? { left: mainRect.left, right: mainRect.right, width: mainRect.width, overflowY: main ? getComputedStyle(main).overflowY : '' } : null,
      mobileTopbarVisible: (() => {
        const bar = document.querySelector('[data-testid="mobile-topbar"]')
        if (!bar) return false
        const s = getComputedStyle(bar)
        const r = bar.getBoundingClientRect()
        return s.display !== 'none' && s.visibility !== 'hidden' && r.height > 0
      })(),
      unprotectedOffscreen,
      asideInViewportOk: !needAsideFit || Boolean(asideRect && asideRect.left >= -1 && asideRect.right <= vw + 1),
    }
  }, requireAsideInViewport)
}

async function probeDatePicker(page: Page) {
  const popper = page.locator('.el-picker__popper').first()
  await expect(popper).toBeVisible()
  await settleVis5Animations(page)
  return popper.evaluate((el) => {
    const rect = el.getBoundingClientRect()
    const style = getComputedStyle(el)
    return {
      text: (el.textContent || '').slice(0, 300),
      weekHeaders: Array.from(el.querySelectorAll('.el-date-table th')).slice(0, 7).map((x) => x.textContent?.trim()),
      rect: { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom, width: rect.width, height: rect.height },
      viewport: { width: window.innerWidth, height: window.innerHeight },
      bg: style.backgroundColor,
    }
  })
}

// ---------------------------------------------------------------------------
async function prepareDrawerScreenshot(page: Page, scenarioKey: string): Promise<void> {
  if (scenarioKey === 'shell-drawer-open') {
    // 截图前再次确认抽屉稳定打开（焦点/aria-expanded/最终几何），避免拍到过渡中间帧
    await waitForDrawerReady(page)
  }
}

async function assertDrawerScreenshotGeometry(
  page: Page,
  scenarioKey: string,
  theme: string,
  viewportName: string,
  asideInViewportOk: boolean
): Promise<void> {
  if (scenarioKey === 'shell-drawer-open' && !asideInViewportOk) {
    const diagnostics = await collectDrawerDiagnostics(page)
    throw new Error(`抽屉截图前几何未就绪（${theme} ${viewportName}）：${JSON.stringify(diagnostics)}`)
  }
}

// ---------------------------------------------------------------------------
// 1. 共享截图场景（默认写 testInfo.outputPath，显式 UI_VISUAL_ARCHIVE=1 时正式归档）
// ---------------------------------------------------------------------------

for (const theme of ['light', 'dark'] as const) {
  for (const viewportName of ['desktop', 'tablet', 'mobile'] as const) {
    test(`VIS-5 视觉交付截图与控件裁切探测（${theme} ${viewportName}）`, async ({ browser }, testInfo) => {
      const outDir = testInfo.outputPath('vis-5-shots', theme, viewportName)
      fs.mkdirSync(outDir, { recursive: true })
      const relativeFiles: string[] = []
      const metrics: Record<string, unknown> = {}
      const scenarios = VIS5_SHOT_SCENARIOS.filter((s) => s.viewports.includes(viewportName))

      for (const scenario of scenarios) {
        const context = await browser.newContext({ viewport: SHOT_VIEWPORTS[viewportName] })
        try {
          const page = await prepareVis5ShotPage(context, theme, viewportName)
          await scenario.run(page)
          await settleVis5Animations(page)
          await prepareDrawerScreenshot(page, scenario.key)
          const relName = `${scenario.key}.png`
          await page.screenshot({ path: path.join(outDir, relName), fullPage: false })
          relativeFiles.push(relName)
          const probe = await probeShellLayout(page, scenario.key === 'shell-drawer-open')
          await assertDrawerScreenshotGeometry(
            page,
            scenario.key,
            theme,
            viewportName,
            probe.asideInViewportOk
          )
          metrics[scenario.key] = probe
          expect(probe.documentOverflowX).toBe(0)
          expect(probe.unprotectedOffscreen).toEqual([])
          expect(probe.main?.width || 0).toBeGreaterThan(0)
          expect(probe.asideInViewportOk).toBe(true)
        } finally {
          await context.close()
        }
      }

      const identity = ensureRunIdentityEnv(REPO_ROOT)
      fs.writeFileSync(
        path.join(outDir, 'vis5-metrics.json'),
        JSON.stringify(
          {
            theme,
            viewportName,
            viewport: SHOT_VIEWPORTS[viewportName],
            capturedAt: new Date().toISOString(),
            fixtureTime: '2026-12-27T02:00:00Z',
            git: { commit: identity.gitCommit, short: identity.gitCommitShort },
            scenarios: metrics,
          },
          null,
          2
        ) + '\n',
        'utf-8'
      )
      relativeFiles.push('vis5-metrics.json')

      commitArchiveScope({
        plan: resolveArchivePlan({
          repoRoot: REPO_ROOT,
          scope: ['vis-5-navigation', theme, viewportName],
          testOutputDir: outDir,
        }),
        sourceDir: outDir,
        relativeFiles,
        metadata: {
          kind: 'vis-5-navigation-shell',
          theme,
          viewportName,
          viewport: SHOT_VIEWPORTS[viewportName],
          git: { commit: identity.gitCommit, short: identity.gitCommitShort },
          environment: buildEnvironmentInfo(browser.version(), SHOT_VIEWPORTS[viewportName]),
        },
      })
    })
  }
}

// ---------------------------------------------------------------------------
// 2. 导航分组、默认路由、选中态、折叠与桌面框架几何
// ---------------------------------------------------------------------------

for (const theme of ['light', 'dark'] as const) {
  test(`VIS-5 ${theme}：品牌/分组/默认路由/选中色与图标色来自 token、折叠宽度 256↔64`, async ({ page }) => {
    await page.clock.setFixedTime('2026-12-27T02:00:00Z')
    await installVisualMocks(page, theme)
    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto('/')
    await settleVis5Animations(page)

    // 默认路由 / 不变；副标题更新；三个分组存在；无工作台入口
    expect(new URL(page.url()).pathname).toBe('/')
    const sidebar = page.locator('#app-sidebar')
    await expect(sidebar).toContainText('本地项目助手')
    await expect(sidebar).not.toContainText('企业知识问答')
    await expect(page.locator('[data-testid="nav-group-project"]')).toContainText('项目')
    await expect(page.locator('[data-testid="nav-group-knowledge"]')).toContainText('知识')
    await expect(page.locator('[data-testid="nav-group-system"]')).toContainText('系统')
    await expect(sidebar.getByRole('link', { name: '工作台' })).toHaveCount(0)

    // 选中态计算色直接对齐 CSS token（证明 text-link / bg-info-soft 等工具类真实存在且生效）
    const activeLink = page.locator('[data-testid="nav-item-chat"]')
    await expect(activeLink).toHaveAttribute('aria-current', 'page')
    const colors = await activeLink.evaluate((el) => {
      const root = getComputedStyle(document.documentElement)
      const icon = el.querySelector('svg')
      return {
        bg: getComputedStyle(el).backgroundColor,
        tokenSoft: root.getPropertyValue('--color-info-soft').trim(),
        iconColor: icon ? getComputedStyle(icon).color : '',
        tokenLink: root.getPropertyValue('--color-link').trim(),
        indicator: Boolean(el.querySelector('span.bg-primary-500')),
      }
    })
    expect(colors.bg).toBe(hexToRgbString(colors.tokenSoft))
    expect(colors.iconColor).toBe(hexToRgbString(colors.tokenLink))
    expect(colors.indicator).toBe(true)

    // 子路由高亮父级「设置中心」；侧栏内 nav 只有一个 aria-current=page
    await page.goto('/settings/models')
    await expect(page.getByTestId('nav-item-settings')).toHaveAttribute('aria-current', 'page')
    await expect(page.locator('#app-sidebar nav a[aria-current="page"]')).toHaveCount(1)
    // 模型服务 mock 契约完整：不得落入 ErrorBoundary 或留下未预期运行错误
    await expect(page.getByRole('heading', { name: 'Provider' })).toBeVisible()
    await expect(page.getByTestId('error-boundary')).toHaveCount(0)
    expect(
      await page.evaluate(
        () => (window as unknown as { __appRuntimeErrors?: string[] }).__appRuntimeErrors || []
      )
    ).toEqual([])

    // 折叠/展开宽度 64 / 256 且 main 紧挨侧栏右侧、图标链接保留可访问名称
    const expandedLayout = await probeShellLayout(page)
    expect(Math.round(expandedLayout.aside?.width || 0)).toBe(256)
    expect(Math.round((expandedLayout.main?.left || 0) - (expandedLayout.aside?.right || 0))).toBe(0)

    await page.getByTestId('sidebar-collapse-toggle').click()
    await expect(page.getByTestId('sidebar-collapse-toggle')).toBeVisible()
    await expect.poll(async () => Math.round((await probeShellLayout(page)).aside?.width || 0)).toBe(64)
    const collapsedLink = page.getByRole('link', { name: '项目交接', exact: true })
    await expect(collapsedLink).toBeVisible()
    // 桌面折叠态主内容仍然完整可见、无未保护控件出界
    const collapsedProbe = await probeShellLayout(page)
    expect(collapsedProbe.documentOverflowX).toBe(0)
    expect(collapsedProbe.unprotectedOffscreen).toEqual([])

    await page.getByTestId('sidebar-collapse-toggle').click()
    await expect.poll(async () => Math.round((await probeShellLayout(page)).aside?.width || 0)).toBe(256)
  })
}

test('VIS-5 聊天页会话列表在桌面与移动抽屉中均可切换', async ({ page }) => {
  await installVisualMocks(page, 'light')
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/?session=s-1')
  await expect(page.getByText('RAG 通过先检索后生成的方式回答问题。')).toBeVisible()
  await expect(page.locator('[aria-label="对话历史列表"]').first()).toBeVisible()
  await expect(page.locator('#app-sidebar').getByRole('button', { name: /Milvus 调优/ }).first()).toBeVisible()

  // 移动抽屉内切换会话
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByTestId('mobile-nav-open').click()
  const drawerList = page.locator('#app-sidebar [aria-label="对话历史列表"]')
  await expect(drawerList).toBeVisible()
  await page.locator('#app-sidebar').getByRole('button', { name: /Milvus 调优/ }).first().click()
  await expect(page).toHaveURL(/session=s-2/)
  await expect(page.getByTestId('mobile-nav-open')).toHaveAttribute('aria-expanded', 'false')
  const activeInSidebar = await page.evaluate(() => Boolean(document.querySelector('#app-sidebar')?.contains(document.activeElement)))
  expect(activeInSidebar).toBe(false)
})

// ---------------------------------------------------------------------------
// 3. 移动抽屉焦点、Esc、遮罩、窄屏 320px、1023/1024 断点
// ---------------------------------------------------------------------------

test('VIS-5 移动抽屉：焦点闭环、Esc/遮罩关闭、焦点返回、320px 内控件可见', async ({ page }) => {
  await installVisualMocks(page, 'light')
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/project-review')
  const openBtn = page.getByTestId('mobile-nav-open')
  const sidebar = page.locator('#app-sidebar')
  await expect(openBtn).toHaveAttribute('aria-expanded', 'false')
  await expect(sidebar).toHaveAttribute('inert', '')

  // 打开：焦点进入抽屉（关闭按钮），body 锁定，main inert
  await openBtn.click()
  await expect(sidebar).toHaveAttribute('role', 'dialog')
  await expect(sidebar).toHaveAttribute('aria-modal', 'true')
  await expect(openBtn).toHaveAttribute('aria-expanded', 'true')
  await expect(page.getByTestId('sidebar-drawer-close')).toBeFocused()
  const openState = await page.evaluate(() => ({
    bodyOverflow: document.body.style.overflow,
    mainInert: document.querySelector('main')?.hasAttribute('inert') ?? false,
  }))
  expect(openState).toEqual({ bodyOverflow: 'hidden', mainInert: true })

  // Tab 循环：从最后一个可聚焦项 Tab 回到抽屉内，不逃逸到背景内容
  await page.evaluate(() => {
    const panel = document.getElementById('app-sidebar')
    const focusables = Array.from(panel?.querySelectorAll<HTMLElement>('a[href], button:not([disabled])') || []).filter(
      (el) => getComputedStyle(el).display !== 'none' && el.offsetParent !== null
    )
    focusables[focusables.length - 1]?.focus()
  })
  await page.keyboard.press('Tab')
  const focusStayedInside = await page.evaluate(() => Boolean(document.getElementById('app-sidebar')?.contains(document.activeElement)))
  expect(focusStayedInside).toBe(true)

  // Esc 关闭：焦点返回汉堡按钮，抽屉 inert，main 可交互
  await page.keyboard.press('Escape')
  await expect(openBtn).toHaveAttribute('aria-expanded', 'false')
  await expect(openBtn).toBeFocused()
  await expect(sidebar).toHaveAttribute('inert', '')
  const closedState = await page.evaluate(() => ({
    bodyOverflow: document.body.style.overflow,
    mainInert: document.querySelector('main')?.hasAttribute('inert') ?? false,
    visibility: (() => { const n = document.getElementById('app-sidebar'); return n ? getComputedStyle(n).visibility : null })(),
  }))
  expect(closedState).toEqual({ bodyOverflow: '', mainInert: false, visibility: 'hidden' })

  // 遮罩点击关闭
  await openBtn.click()
  await expect(openBtn).toHaveAttribute('aria-expanded', 'true')
  await page.mouse.click(380, 400)
  await expect(openBtn).toHaveAttribute('aria-expanded', 'false')
  await expect(openBtn).toBeFocused()

  // 320px 窄屏：抽屉宽度不超过 85vw，关闭按钮与所有导航链接均在视口内
  await page.setViewportSize({ width: 320, height: 720 })
  await openBtn.click()
  await expect(sidebar).toBeVisible()
  await settleVis5Animations(page)
  const narrowFit = await page.evaluate(() => {
    const aside = document.getElementById('app-sidebar')
    const closeBtn = document.querySelector('[data-testid="sidebar-drawer-close"]')
    const links = Array.from(aside?.querySelectorAll('nav a[href]') || [])
    const rects = [aside?.getBoundingClientRect(), closeBtn?.getBoundingClientRect(), ...links.map((l) => l.getBoundingClientRect())]
    return {
      vw: window.innerWidth,
      widths: rects.map((r) => r?.width || 0),
      maxRight: Math.max(...rects.map((r) => r?.right || 0)),
      minLeft: Math.min(...rects.map((r) => r?.left || 0)),
    }
  })
  expect(narrowFit.widths[0]).toBeLessThanOrEqual(0.85 * narrowFit.vw + 1)
  expect(narrowFit.maxRight).toBeLessThanOrEqual(narrowFit.vw + 1)
  expect(narrowFit.minLeft).toBeGreaterThanOrEqual(-1)
})

test('VIS-5 对话页减少动态模式下抽屉打开/Esc 焦点稳定（防查询串竞态回归）', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await installVisualMocks(page, 'dark')
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/?session=s-1')
  await expect(page.getByText('RAG 通过先检索后生成的方式回答问题。')).toBeVisible()

  const openBtn = page.getByTestId('mobile-nav-open')
  await openBtn.click()
  await expect(openBtn).toHaveAttribute('aria-expanded', 'true')
  await expect(page.getByTestId('sidebar-drawer-close')).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(openBtn).toHaveAttribute('aria-expanded', 'false')
  await expect(openBtn).toBeFocused()
})

test('VIS-5 断点 1023↔1024：不重复顶栏、切桌面自动解锁并收束移动抽屉', async ({ page }) => {
  await installVisualMocks(page, 'light')
  await page.setViewportSize({ width: 1023, height: 768 })
  await page.goto('/traces')
  await expect(page.getByTestId('mobile-topbar')).toBeVisible()
  await expect(page.locator('header h1').first()).toBeVisible()

  await page.getByTestId('mobile-nav-open').click()
  await expect(page.getByTestId('mobile-nav-open')).toHaveAttribute('aria-expanded', 'true')

  // 切到 1024：抽屉关闭、main 解锁、移动顶栏隐藏、桌面静态侧栏可见、焦点不在隐藏菜单按钮上
  await page.setViewportSize({ width: 1024, height: 768 })
  await expect(page.getByTestId('mobile-nav-open')).toHaveAttribute('aria-expanded', 'false')
  await expect(page.getByTestId('mobile-topbar')).toBeHidden()
  const desktopState = await page.evaluate(() => {
    const main = document.querySelector('main')
    const aside = document.getElementById('app-sidebar')
    const menuBtn = document.querySelector('[data-testid="mobile-nav-open"]') as HTMLElement | null
    return {
      bodyOverflow: document.body.style.overflow,
      mainInert: main?.hasAttribute('inert') ?? false,
      asideVisibility: aside ? getComputedStyle(aside).visibility : null,
      menuBtnVisible: menuBtn ? getComputedStyle(menuBtn).display !== 'none' && menuBtn.getBoundingClientRect().width > 0 : false,
      docOverflowX: Math.max(0, document.documentElement.scrollWidth - window.innerWidth),
      docOuterVerticalScrollbar: document.documentElement.scrollHeight > window.innerHeight + 1,
      focusInHiddenMenu: menuBtn ? menuBtn.contains(document.activeElement) : false,
    }
  })
  expect(desktopState).toEqual({
    bodyOverflow: '',
    mainInert: false,
    asideVisibility: 'visible',
    menuBtnVisible: false,
    docOverflowX: 0,
    docOuterVerticalScrollbar: false,
    focusInHiddenMenu: false,
  })

  // 深链直接刷新 / 后退：侧栏选中态与路由一致
  await page.goto('/project-review')
  await expect(page.getByTestId('nav-item-project-review')).toHaveAttribute('aria-current', 'page')
  await page.goBack()
  await expect(page.getByTestId('nav-item-traces')).toHaveAttribute('aria-current', 'page')
})

// ---------------------------------------------------------------------------
// 4. EP 中文日期选择器、弹层边界、内部横向滚动容器与文字换行
// ---------------------------------------------------------------------------

for (const theme of ['light', 'dark'] as const) {
  test(`VIS-5 ${theme}：EP 中文日期选择器月份/星期与弹层边界`, async ({ page }) => {
    await installVisualMocks(page, theme)
    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto('/traces')
    await page.getByPlaceholder('开始日期').click()
    const desktop = await probeDatePicker(page)
    expect(desktop.text).toMatch(/\d{4}\s*年\s*\d{1,2}\s*月/)
    expect(desktop.text).not.toMatch(/Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Oct|Nov|Dec/i)
    expect(desktop.weekHeaders).toEqual(['日', '一', '二', '三', '四', '五', '六'])
    expect(desktop.rect.left).toBeGreaterThanOrEqual(0)
    expect(desktop.rect.right).toBeLessThanOrEqual(desktop.viewport.width + 1)
    expect(desktop.rect.bottom).toBeLessThanOrEqual(desktop.viewport.height + 1)
    expect(desktop.bg).not.toBe('rgba(0, 0, 0, 0)')

    await page.keyboard.press('Escape')
    const popper = page.locator('.el-picker__popper').first()
    await expect(popper).toBeHidden()
    const focusInPopper = await page.evaluate(() => Boolean(document.activeElement?.closest('.el-picker__popper')))
    expect(focusInPopper).toBe(false)
  })
}

test('VIS-5 移动端 390px：日期范围弹层不超出视口且可键盘关闭', async ({ page }) => {
  await installVisualMocks(page, 'dark')
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/traces')
  await page.getByPlaceholder('开始日期').click()
  const mobile = await probeDatePicker(page)
  expect(mobile.weekHeaders).toEqual(['日', '一', '二', '三', '四', '五', '六'])
  expect(mobile.text).toMatch(/\d{4}\s*年\s*\d{1,2}\s*月/)
  expect(mobile.rect.left).toBeGreaterThanOrEqual(0)
  expect(mobile.rect.right).toBeLessThanOrEqual(mobile.viewport.width + 1)
  expect(mobile.rect.top).toBeGreaterThanOrEqual(0)
  expect(mobile.rect.bottom).toBeLessThanOrEqual(mobile.viewport.height + 1)
  expect(Math.max(0, await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth))).toBe(0)

  await page.keyboard.press('Escape')
  await expect(page.locator('.el-picker__popper').first()).toBeHidden()
})

test('VIS-5 知识库表格内部横向滚动可操作、长路径/文本换行不被裁切', async ({ page }) => {
  await installVisualMocks(page, 'light')
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/knowledge-base')
  await expect(page.getByText('rag-architecture.md').first()).toBeVisible()

  const scrollProof = await page.evaluate(() => {
    const btn = document.querySelector<HTMLElement>('button[aria-label="预览文档"]')
    if (!btn) return null
    // 找横向滚动祖先
    let cont: HTMLElement | null = btn.parentElement
    while (cont) {
      const ox = getComputedStyle(cont).overflowX
      if (ox === 'auto' || ox === 'scroll') break
      cont = cont.parentElement
    }
    if (!cont) return null
    const beforeCont = cont.getBoundingClientRect()
    const beforeBtn = btn.getBoundingClientRect()
    const initialOverflowRight = beforeBtn.right - beforeCont.right
    // 在内部容器内横滚到最右，按钮应完整落入可视容器内
    cont.scrollLeft = cont.scrollWidth
    const afterCont = cont.getBoundingClientRect()
    const afterBtn = btn.getBoundingClientRect()
    return {
      initialOverflowRight,
      canScrollX: cont.scrollWidth > cont.clientWidth,
      afterLeftOk: afterBtn.left >= afterCont.left - 1,
      afterRightOk: afterBtn.right <= afterCont.right + 1,
      documentOverflowX: Math.max(0, document.documentElement.scrollWidth - window.innerWidth),
    }
  })
  expect(scrollProof).not.toBeNull()
  expect(scrollProof?.canScrollX).toBe(true)
  expect(scrollProof?.initialOverflowRight || 0).toBeGreaterThan(0)
  expect(scrollProof?.afterLeftOk).toBe(true)
  expect(scrollProof?.afterRightOk).toBe(true)
  expect(scrollProof?.documentOverflowX).toBe(0)

  // 交接页长提交号/路径换行后文本容器不横向撑破主区
  await page.goto('/project-review')
  await page.getByTestId('report-file-input').setInputFiles({
    name: 'full-report.json',
    mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify(FULL_REPORT)),
  })
  await expect(page.getByTestId('report-meta')).toBeVisible()
  await expect(page.getByTestId('group-runtime')).toContainText('RUNTIME-CONFIG')
  const mainFit = await probeShellLayout(page)
  expect(mainFit.documentOverflowX).toBe(0)
  expect(mainFit.unprotectedOffscreen).toEqual([])
})

// ---------------------------------------------------------------------------
// 5. VIS-5a：移动顶栏方案 B、低高度/横屏抽屉、热区与桌面折叠操作区
// ---------------------------------------------------------------------------

async function visibleMainH1Texts(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const visible = (el: Element) => {
      const style = getComputedStyle(el)
      const rect = el.getBoundingClientRect()
      return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0
    }
    return Array.from(document.querySelectorAll('main h1'))
      .filter(visible)
      .map((el) => (el.textContent || '').trim())
  })
}

async function drawerSnapshot(page: Page) {
  return page.evaluate(() => {
    const aside = document.getElementById('app-sidebar') as HTMLElement
    const header = aside.firstElementChild as HTMLElement
    const asideRect = aside.getBoundingClientRect()
    const headerRect = header.getBoundingClientRect()
    const focusables = Array.from(
      aside.querySelectorAll<HTMLElement>('a[href], button:not([disabled])')
    ).filter((el) => {
      const style = getComputedStyle(el)
      return style.display !== 'none' && style.visibility !== 'hidden' && el.getBoundingClientRect().width > 0
    })
    return {
      vw: window.innerWidth,
      vh: window.innerHeight,
      overflowY: getComputedStyle(aside).overflowY,
      clientHeight: aside.clientHeight,
      scrollHeight: aside.scrollHeight,
      scrollTop: aside.scrollTop,
      asideRect: { left: asideRect.left, right: asideRect.right, top: asideRect.top, bottom: asideRect.bottom },
      headerRect: { top: headerRect.top, bottom: headerRect.bottom },
      focusableCount: focusables.length,
      bodyOverflow: document.body.style.overflow,
      mainScrollTop: (document.querySelector('main') as HTMLElement | null)?.scrollTop ?? 0,
    }
  })
}

async function activeFocusInfo(page: Page) {
  return page.evaluate(() => {
    const aside = document.getElementById('app-sidebar') as HTMLElement
    const header = aside.firstElementChild as HTMLElement
    const active = document.activeElement as HTMLElement | null
    if (!active) return null
    const rect = active.getBoundingClientRect()
    const headerRect = header.getBoundingClientRect()
    const style = getComputedStyle(active)
    return {
      insideAside: aside.contains(active),
      label: active.getAttribute('data-testid') || active.getAttribute('aria-label') || (active.textContent || '').trim().slice(0, 16),
      rect: { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom },
      inViewport:
        rect.left >= -1 &&
        rect.right <= window.innerWidth + 1 &&
        rect.top >= -1 &&
        rect.bottom <= window.innerHeight + 1,
      inHeader: header.contains(active),
      notObscuredByHeader: header.contains(active) || rect.top >= headerRect.bottom - 1,
      outlineVisible:
        (style.outlineStyle !== 'none' && Number.parseFloat(style.outlineWidth || '0') >= 1) ||
        (style.boxShadow !== 'none' && style.boxShadow !== ''),
    }
  })
}

async function hitTestSelector(page: Page, selector: string) {
  return page.evaluate((sel) => {
    const el = document.querySelector(sel) as HTMLElement | null
    if (!el) return null
    const rect = el.getBoundingClientRect()
    const x = rect.left + rect.width / 2
    const y = rect.top + rect.height / 2
    const hit = document.elementFromPoint(x, y)
    return {
      width: rect.width,
      height: rect.height,
      left: rect.left,
      right: rect.right,
      top: rect.top,
      bottom: rect.bottom,
      inViewport:
        rect.left >= -1 &&
        rect.right <= window.innerWidth + 1 &&
        rect.top >= -1 &&
        rect.bottom <= window.innerHeight + 1,
      hitSelf: Boolean(hit && (hit === el || el.contains(hit))),
    }
  }, selector)
}

test('VIS-5a 移动顶栏方案 B：<1024 仅菜单键 + 品牌标识 + 知澜，内容区唯一 h1，1024 隐藏，登录页豁免', async ({
  page,
  browser,
}) => {
  test.setTimeout(60_000)
  await installVisualMocks(page, 'light')
  const targets = [
    { path: '/project-review', expected: '项目交接' },
    { path: '/traces', expected: '链路追踪' },
    { path: '/?session=s-1', expected: 'RAG 原理讨论' },
    { path: '/knowledge-base', expected: '产品手册' },
  ]
  for (const width of [320, 390, 768, 1023]) {
    await page.setViewportSize({ width, height: 844 })
    for (const item of targets) {
      await page.goto(item.path)
      const topbar = page.getByTestId('mobile-topbar')
      await expect(topbar).toBeVisible()
      await expect(topbar).toHaveText('知澜')
      await expect(topbar.getByTestId('mobile-nav-open')).toBeVisible()
      await expect(topbar.getByTestId('mobile-brand').locator('svg')).toBeVisible()
      await expect(topbar.getByTestId('mobile-page-title')).toHaveCount(0)
      await expect(topbar).not.toContainText('本地项目助手')
      // 路由视图为异步组件（对话页标题还依赖会话加载）：等内容区 h1 稳定后再核对唯一主标题
      const mainH1 = page.locator('main h1').first()
      await expect(mainH1).toBeVisible()
      await expect(mainH1).toHaveText(item.expected)
      const h1s = await visibleMainH1Texts(page)
      expect(h1s, `${width}px ${item.path} 应有唯一可见 h1`).toHaveLength(1)
      expect(h1s[0]).toBe(item.expected)
    }
  }

  // 1024：移动顶栏隐藏，标题仍由内容区 h1 承担
  await page.setViewportSize({ width: 1024, height: 768 })
  await page.goto('/project-review')
  await expect(page.getByTestId('mobile-topbar')).toBeHidden()
  await expect(page.locator('main h1').first()).toHaveText('项目交接')
  expect(await visibleMainH1Texts(page)).toEqual(['项目交接'])

  // 登录页豁免：无顶栏、无侧栏，登录页自身 h1 保留
  const context = await browser.newContext({ viewport: { width: 390, height: 844 } })
  try {
    const loginPage = await context.newPage()
    await loginPage.route(/\/api\//, (route) =>
      route.fulfill({ status: 200, contentType: 'application/json', body: '{}' })
    )
    await loginPage.goto('/login')
    await expect(loginPage.getByRole('heading', { name: '知澜' })).toBeVisible()
    await expect(loginPage.getByTestId('mobile-topbar')).toHaveCount(0)
    await expect(loginPage.locator('#app-sidebar')).toHaveCount(0)
  } finally {
    await context.close()
  }
})

test('VIS-5a 低高度/横屏抽屉：844×390、667×375、320×568 两页均可滚动到达账号/主题，焦点可见且 Tab 双向闭环', async ({
  page,
}) => {
  test.setTimeout(120_000)
  await installVisualMocks(page, 'light')
  const viewports = [
    { width: 844, height: 390 },
    { width: 667, height: 375 },
    { width: 320, height: 568 },
  ]
  const pages = [
    { path: '/project-review', h1: '项目交接' },
    { path: '/?session=s-1', h1: 'RAG 原理讨论' },
  ]

  for (const viewport of viewports) {
    for (const item of pages) {
      const path = item.path
      await page.setViewportSize(viewport)
      await page.goto(path)
      await expect(page.locator('main h1').first()).toHaveText(item.h1)
      const openBtn = page.getByTestId('mobile-nav-open')
      await openBtn.click()
      await expect(openBtn).toHaveAttribute('aria-expanded', 'true')
      await expect(page.getByTestId('sidebar-drawer-close')).toBeFocused()
      await settleVis5Animations(page)
      await expect.poll(async () => (await drawerSnapshot(page)).asideRect.left).toBeGreaterThanOrEqual(-1)

      const geometry = await drawerSnapshot(page)
      expect(['auto', 'scroll']).toContain(geometry.overflowY)
      expect(geometry.asideRect.top).toBeGreaterThanOrEqual(-1)
      expect(geometry.asideRect.bottom).toBeLessThanOrEqual(viewport.height + 1)
      expect(geometry.asideRect.left).toBeGreaterThanOrEqual(-1)
      expect(geometry.asideRect.right).toBeLessThanOrEqual(viewport.width + 1)
      expect(geometry.bodyOverflow).toBe('hidden')
      expect(geometry.mainScrollTop).toBe(0)

      // 关闭入口始终在视口内且可命中（吸顶品牌区）
      const closeHit = await hitTestSelector(page, '[data-testid="sidebar-drawer-close"]')
      expect(closeHit?.inViewport).toBe(true)
      expect(closeHit?.hitSelf).toBe(true)
      expect(closeHit?.width || 0).toBeGreaterThanOrEqual(44)
      expect(closeHit?.height || 0).toBeGreaterThanOrEqual(44)

      // 抽屉内容可纵向滚动；滚轮滚动不带动背景
      const asideBox = geometry.asideRect
      await page.mouse.move(asideBox.left + 40, Math.min(viewport.height - 20, asideBox.top + 120))
      await page.mouse.wheel(0, 600)
      await expect
        .poll(async () => (await drawerSnapshot(page)).scrollTop)
        .toBeGreaterThanOrEqual(0)
      const afterWheel = await drawerSnapshot(page)
      expect(afterWheel.mainScrollTop).toBe(0)
      expect(await page.evaluate(() => document.scrollingElement?.scrollTop ?? 0)).toBe(0)

      // 滚动到底部：账号、退出登录、主题切换均在视口内并可命中
      await page.evaluate(() => {
        const aside = document.getElementById('app-sidebar') as HTMLElement
        aside.scrollTop = aside.scrollHeight
      })
      await expect.poll(async () => (await hitTestSelector(page, '[data-testid="sidebar-theme-toggle"]'))?.inViewport).toBe(true)
      const themeHit = await hitTestSelector(page, '[data-testid="sidebar-theme-toggle"]')
      expect(themeHit?.hitSelf).toBe(true)
      expect(themeHit?.height || 0).toBeGreaterThanOrEqual(44)
      const logoutHit = await hitTestSelector(page, 'button[aria-label="退出登录"]')
      expect(logoutHit?.inViewport).toBe(true)
      expect(logoutHit?.hitSelf).toBe(true)
      expect(logoutHit?.width || 0).toBeGreaterThanOrEqual(44)
      expect(logoutHit?.height || 0).toBeGreaterThanOrEqual(44)
      const accountVisible = await page.evaluate(() => {
        const aside = document.getElementById('app-sidebar') as HTMLElement
        const el = Array.from(aside.querySelectorAll('p')).find((p) => p.textContent?.trim() === 'tester')
        if (!el) return false
        const rect = el.getBoundingClientRect()
        return rect.top >= 0 && rect.bottom <= window.innerHeight
      })
      expect(accountVisible).toBe(true)

      // 主题切换可真实点击生效
      const themeBefore = await page.getByTestId('sidebar-theme-toggle').getAttribute('aria-pressed')
      await page.getByTestId('sidebar-theme-toggle').click()
      await expect(page.getByTestId('sidebar-theme-toggle')).toHaveAttribute(
        'aria-pressed',
        themeBefore === 'true' ? 'false' : 'true'
      )

      // Tab 正向遍历：每一步焦点都在抽屉内、视口内、不被吸顶品牌区遮挡，且焦点环可见
      await page.evaluate(() => {
        ;(document.querySelector('[data-drawer-close]') as HTMLElement).focus()
      })
      const total = (await drawerSnapshot(page)).focusableCount
      for (let step = 0; step < total + 1; step += 1) {
        await page.keyboard.press('Tab')
        const focus = await activeFocusInfo(page)
        expect(focus, `${viewport.width}×${viewport.height} ${path} Tab 第 ${step + 1} 步焦点丢失`).not.toBeNull()
        expect(focus?.insideAside).toBe(true)
        expect(focus?.inViewport, `${focus?.label} 焦点不在视口内`).toBe(true)
        expect(focus?.notObscuredByHeader, `${focus?.label} 被吸顶品牌区遮挡`).toBe(true)
        expect(focus?.outlineVisible, `${focus?.label} 焦点环不可见`).toBe(true)
      }

      // 反向闭环：首项 Shift+Tab → 末项；末项 Tab → 首项
      await page.evaluate(() => {
        ;(document.querySelector('[data-drawer-close]') as HTMLElement).focus()
      })
      await page.keyboard.press('Shift+Tab')
      const lastFocus = await activeFocusInfo(page)
      expect(lastFocus?.insideAside).toBe(true)
      expect(lastFocus?.inViewport).toBe(true)
      expect(lastFocus?.label).toBe('sidebar-theme-toggle')
      await page.keyboard.press('Tab')
      const firstFocus = await activeFocusInfo(page)
      expect(firstFocus?.label).toBe('sidebar-drawer-close')

      // Esc 关闭并返回触发键
      await page.keyboard.press('Escape')
      await expect(openBtn).toHaveAttribute('aria-expanded', 'false')
      await expect(openBtn).toBeFocused()
      await expect.poll(async () => page.evaluate(() => document.body.style.overflow)).toBe('')

      // 遮罩关闭并返回触发键
      await openBtn.click()
      await expect(openBtn).toHaveAttribute('aria-expanded', 'true')
      await settleVis5Animations(page)
      await page.mouse.click(viewport.width - 6, Math.floor(viewport.height / 2))
      await expect(openBtn).toHaveAttribute('aria-expanded', 'false')
      await expect(openBtn).toBeFocused()
    }
  }
})

test('VIS-5a 打开抽屉后旋转屏幕：390×844 ↔ 844×390 保持可操作、焦点可见、关闭返回', async ({ page }) => {
  test.setTimeout(60_000)
  await installVisualMocks(page, 'light')
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/project-review')
  const openBtn = page.getByTestId('mobile-nav-open')
  await openBtn.click()
  await expect(openBtn).toHaveAttribute('aria-expanded', 'true')
  await expect(page.getByTestId('sidebar-drawer-close')).toBeFocused()
  const openedDiag = await page.evaluate(
    () => (window as unknown as { __vis5NavDiagnostics?: Record<string, unknown> }).__vis5NavDiagnostics
  )
  expect(openedDiag).toMatchObject({
    open: true,
    route: '/project-review',
    desktop: false,
    mediaMatches: false,
    closeReason: ''
  })

  // 竖屏 → 横屏
  await page.setViewportSize({ width: 844, height: 390 })
  await settleVis5Animations(page)
  await expect(openBtn).toHaveAttribute('aria-expanded', 'true')
  await expect(page.getByTestId('sidebar-drawer-close')).toBeFocused()
  const rotatedDiag = await page.evaluate(
    () => (window as unknown as { __vis5NavDiagnostics?: Record<string, unknown> }).__vis5NavDiagnostics
  )
  expect(rotatedDiag).toMatchObject({ open: true, desktop: false, mediaMatches: false, closeReason: '' })
  await expect(page.getByTestId('app-shell')).toHaveAttribute('data-nav-open', 'true')
  const landscape = await drawerSnapshot(page)
  expect(['auto', 'scroll']).toContain(landscape.overflowY)
  expect(landscape.asideRect.bottom).toBeLessThanOrEqual(391)
  const closeHit = await hitTestSelector(page, '[data-testid="sidebar-drawer-close"]')
  expect(closeHit?.inViewport).toBe(true)
  expect(closeHit?.hitSelf).toBe(true)
  await page.evaluate(() => {
    const aside = document.getElementById('app-sidebar') as HTMLElement
    aside.scrollTop = aside.scrollHeight
  })
  await expect.poll(async () => (await hitTestSelector(page, '[data-testid="sidebar-theme-toggle"]'))?.inViewport).toBe(true)
  const themeHit = await hitTestSelector(page, '[data-testid="sidebar-theme-toggle"]')
  expect(themeHit?.hitSelf).toBe(true)
  expect(themeHit?.height || 0).toBeGreaterThanOrEqual(44)

  // 焦点仍在抽屉内且 Tab 后可见
  await page.keyboard.press('Tab')
  const focus = await activeFocusInfo(page)
  expect(focus?.insideAside).toBe(true)
  expect(focus?.inViewport).toBe(true)

  // 横屏 → 竖屏（保持打开）
  await page.setViewportSize({ width: 390, height: 844 })
  await settleVis5Animations(page)
  await expect(openBtn).toHaveAttribute('aria-expanded', 'true')
  await page.evaluate(() => {
    const aside = document.getElementById('app-sidebar') as HTMLElement
    aside.scrollTop = aside.scrollHeight
  })
  await expect.poll(async () => (await hitTestSelector(page, '[data-testid="sidebar-theme-toggle"]'))?.inViewport).toBe(true)
  await page.keyboard.press('Escape')
  await expect(openBtn).toHaveAttribute('aria-expanded', 'false')
  await expect(openBtn).toBeFocused()
  await expect(page.getByTestId('app-shell')).toHaveAttribute('data-nav-close-reason', 'escape')
  expect(
    await page.evaluate(
      () => (window as unknown as { __vis5NavDiagnostics?: Record<string, unknown> }).__vis5NavDiagnostics
    )
  ).toMatchObject({ open: false, closeReason: 'escape', activeElement: 'mobile-nav-open' })
})

test('VIS-5b 已加载后打开抽屉并旋转：保持打开、关闭来源与路由/媒体查询诊断可追踪', async ({ page }) => {
  test.setTimeout(60_000)
  await installVisualMocks(page, 'light')
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/')
  await expect(page.getByTestId('mobile-nav-open')).toBeVisible()
  await page.getByTestId('mobile-nav-open').click()
  await expect(page.getByTestId('mobile-nav-open')).toHaveAttribute('aria-expanded', 'true')
  // 已加载后通过抽屉导航到另一路由：关闭来源必须是 nav-link
  await page.getByTestId('nav-item-traces').click()
  await expect(page).toHaveURL(/\/traces$/)
  await expect(page.getByTestId('app-shell')).toHaveAttribute('data-nav-close-reason', 'nav-link')
  await expect(page.getByTestId('mobile-nav-open')).toHaveAttribute('aria-expanded', 'false')

  // 已加载路由上再次打开并旋转，抽屉保持打开
  await page.getByTestId('mobile-nav-open').click()
  await expect(page.getByTestId('mobile-nav-open')).toHaveAttribute('aria-expanded', 'true')
  await page.setViewportSize({ width: 844, height: 390 })
  await settleVis5Animations(page)
  await expect(page.getByTestId('mobile-nav-open')).toHaveAttribute('aria-expanded', 'true')
  const diag = await page.evaluate(
    () => (window as unknown as { __vis5NavDiagnostics?: Record<string, unknown> }).__vis5NavDiagnostics
  )
  expect(diag).toMatchObject({ open: true, route: '/traces', desktop: false, mediaMatches: false, closeReason: '' })
  await page.setViewportSize({ width: 390, height: 844 })
  await settleVis5Animations(page)
  await page.getByTestId('sidebar-drawer-close').click()
  await expect(page.getByTestId('app-shell')).toHaveAttribute('data-nav-close-reason', 'drawer-close')
  await expect(page.getByTestId('mobile-nav-open')).toBeFocused()
})

test('VIS-5b 平板横屏抽屉稳定打开：媒体查询、焦点与关闭来源正确', async ({ page }) => {
  test.setTimeout(60_000)
  await installVisualMocks(page, 'light')
  await page.setViewportSize({ width: 844, height: 390 })
  await page.goto('/traces')
  const openBtn = page.getByTestId('mobile-nav-open')
  await expect(openBtn).toBeVisible()
  await openBtn.click()
  await expect(openBtn).toHaveAttribute('aria-expanded', 'true')
  await expect(page.getByTestId('sidebar-drawer-close')).toBeFocused()
  await settleVis5Animations(page)
  await expect(openBtn).toHaveAttribute('aria-expanded', 'true')
  const openHit = await hitTestSelector(page, '[data-testid="sidebar-drawer-close"]')
  expect(openHit?.inViewport).toBe(true)
  expect(openHit?.hitSelf).toBe(true)
  const diag = await page.evaluate(
    () => (window as unknown as { __vis5NavDiagnostics?: Record<string, unknown> }).__vis5NavDiagnostics
  )
  expect(diag).toMatchObject({ open: true, route: '/traces', desktop: false, mediaMatches: false })
  // 遮罩点击关闭，来源为 backdrop
  await page.mouse.click(844 - 6, Math.floor(390 / 2))
  await expect(openBtn).toHaveAttribute('aria-expanded', 'false')
  await expect(page.getByTestId('app-shell')).toHaveAttribute('data-nav-close-reason', 'backdrop')
  await expect(openBtn).toBeFocused()
})

test('VIS-5b 模型服务页 mock 契约完整：不触发 ErrorBoundary、无未预期运行错误', async ({ page }) => {
  const pageErrors: string[] = []
  page.on('pageerror', (error) => pageErrors.push(error.message))
  await installVisualMocks(page, 'light')
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/settings/models')
  await expect(page.getByRole('heading', { name: 'Provider' })).toBeVisible()
  await expect(page.getByTestId('error-boundary')).toHaveCount(0)
  await expect(page.getByText('暂无 Provider')).toBeVisible()
  await expect(page.getByText('暂无模型')).toBeVisible()
  await expect
    .poll(async () =>
      page.evaluate(
        () => (window as unknown as { __appRuntimeErrors?: string[] }).__appRuntimeErrors?.length ?? 0
      )
    )
    .toBe(0)
  expect(pageErrors).toEqual([])
})

test('VIS-5a 操作热区：移动端主要操作 ≥44×44，桌面折叠态主题/展开 ≥36×36 且纵向不重叠', async ({ page }) => {
  test.setTimeout(60_000)
  await installVisualMocks(page, 'light')

  // 移动端 390×844
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/project-review')
  await expect(page.getByTestId('mobile-nav-open')).toBeVisible()
  const openHit = await hitTestSelector(page, '[data-testid="mobile-nav-open"]')
  expect(openHit?.width || 0).toBeGreaterThanOrEqual(44)
  expect(openHit?.height || 0).toBeGreaterThanOrEqual(44)
  expect(openHit?.hitSelf).toBe(true)

  await page.getByTestId('mobile-nav-open').click()
  await expect(page.getByTestId('sidebar-drawer-close')).toBeFocused()
  await settleVis5Animations(page)
  const mobileTargets = [
    '[data-testid="sidebar-drawer-close"]',
    '[data-testid="nav-item-project-review"]',
    '[data-testid="nav-item-chat"]',
    '[data-testid="sidebar-theme-toggle"]',
    'button[aria-label="退出登录"]',
  ]
  for (const selector of mobileTargets) {
    await page.locator(selector).scrollIntoViewIfNeeded()
    const hit = await hitTestSelector(page, selector)
    expect(hit, `${selector} 未找到`).not.toBeNull()
    expect(hit?.height || 0, `${selector} 高度不足 44`).toBeGreaterThanOrEqual(44)
    expect(hit?.width || 0, `${selector} 宽度不足 44`).toBeGreaterThanOrEqual(44)
    expect(hit?.hitSelf, `${selector} 被遮挡`).toBe(true)
  }
  // 底部操作不重叠
  const overlap = await page.evaluate(() => {
    const themeEl = document.querySelector('[data-testid="sidebar-theme-toggle"]')
    const logoutEl = document.querySelector('button[aria-label="退出登录"]')
    if (!themeEl || !logoutEl) return true
    const a = themeEl.getBoundingClientRect()
    const b = logoutEl.getBoundingClientRect()
    return !(a.right <= b.left || b.right <= a.left || a.bottom <= b.top || b.bottom <= a.top)
  })
  expect(overlap).toBe(false)
  await page.keyboard.press('Escape')

  // 桌面折叠态 64px
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/project-review')
  await page.getByTestId('sidebar-collapse-toggle').click()
  await expect.poll(async () => Math.round((await probeShellLayout(page)).aside?.width || 0)).toBe(64)
  const collapsed = await page.evaluate(() => {
    const themeEl = document.querySelector('[data-testid="sidebar-theme-toggle"]')
    const collapseEl = document.querySelector('[data-testid="sidebar-collapse-toggle"]')
    const asideEl = document.getElementById('app-sidebar')
    if (!themeEl || !collapseEl || !asideEl) return null
    const theme = themeEl.getBoundingClientRect()
    const collapse = collapseEl.getBoundingClientRect()
    const aside = asideEl.getBoundingClientRect()
    const overlaps = !(
      theme.right <= collapse.left ||
      collapse.right <= theme.left ||
      theme.bottom <= collapse.top ||
      collapse.bottom <= theme.top
    )
    return {
      theme: { width: theme.width, height: theme.height, top: theme.top, bottom: theme.bottom },
      collapse: { width: collapse.width, height: collapse.height, top: collapse.top, bottom: collapse.bottom },
      stackedVertically: theme.bottom <= collapse.top,
      overlaps,
      insideAside:
        theme.left >= aside.left - 1 &&
        theme.right <= aside.right + 1 &&
        collapse.left >= aside.left - 1 &&
        collapse.right <= aside.right + 1,
    }
  })
  expect(collapsed?.theme.width ?? 0).toBeGreaterThanOrEqual(36)
  expect(collapsed?.theme.height ?? 0).toBeGreaterThanOrEqual(36)
  expect(collapsed?.collapse.width ?? 0).toBeGreaterThanOrEqual(36)
  expect(collapsed?.collapse.height ?? 0).toBeGreaterThanOrEqual(36)
  expect(collapsed?.stackedVertically ?? false).toBe(true)
  expect(collapsed?.overlaps ?? true).toBe(false)
  expect(collapsed?.insideAside ?? false).toBe(true)
  for (const selector of ['[data-testid="sidebar-theme-toggle"]', '[data-testid="sidebar-collapse-toggle"]']) {
    const hit = await hitTestSelector(page, selector)
    expect(hit?.hitSelf, `${selector} 折叠态被遮挡`).toBe(true)
  }
  // 折叠态按钮仍可操作
  const pressedBefore = await page.getByTestId('sidebar-theme-toggle').getAttribute('aria-pressed')
  await page.getByTestId('sidebar-theme-toggle').click()
  await expect(page.getByTestId('sidebar-theme-toggle')).toHaveAttribute(
    'aria-pressed',
    pressedBefore === 'true' ? 'false' : 'true'
  )
  await page.getByTestId('sidebar-collapse-toggle').click()
  await expect.poll(async () => Math.round((await probeShellLayout(page)).aside?.width || 0)).toBe(256)
})

// ---------------------------------------------------------------------------
// 6. VIS-5a 视觉证据（默认写 testInfo.outputPath；UI_VISUAL_ARCHIVE=1 时按任务/提交/时间/runId 归档）
// ---------------------------------------------------------------------------

for (const theme of ['light', 'dark'] as const) {
  test(`VIS-5a 视觉归档：横屏抽屉、移动顶栏方案 B 与桌面折叠操作区（${theme}）`, async ({ browser }, testInfo) => {
    test.setTimeout(60_000)
    const outDir = testInfo.outputPath('vis-5a-shots', theme)
    fs.mkdirSync(outDir, { recursive: true })
    const relativeFiles: string[] = []

    const landscapeContext = await browser.newContext({ viewport: { width: 844, height: 390 } })
    try {
      const page = await prepareVis5ShotPage(landscapeContext, theme, 'mobile')
      await page.setViewportSize({ width: 844, height: 390 })
      await page.goto('/project-review')
      await expect(page.locator('main h1').first()).toHaveText('项目交接')
      await page.getByTestId('mobile-nav-open').click()
      await expect(page.getByTestId('sidebar-drawer-close')).toBeFocused()
      await settleVis5Animations(page)
      await page.screenshot({ path: path.join(outDir, 'landscape-844x390-drawer-top.png') })
      relativeFiles.push('landscape-844x390-drawer-top.png')
      await page.evaluate(() => {
        const aside = document.getElementById('app-sidebar') as HTMLElement
        aside.scrollTop = aside.scrollHeight
      })
      await expect
        .poll(async () => (await hitTestSelector(page, '[data-testid="sidebar-theme-toggle"]'))?.inViewport)
        .toBe(true)
      await page.screenshot({ path: path.join(outDir, 'landscape-844x390-drawer-bottom.png') })
      relativeFiles.push('landscape-844x390-drawer-bottom.png')
    } finally {
      await landscapeContext.close()
    }

    const mobileContext = await browser.newContext({ viewport: { width: 390, height: 844 } })
    try {
      const page = await prepareVis5ShotPage(mobileContext, theme, 'mobile')
      await page.goto('/project-review')
      await expect(page.locator('main h1').first()).toHaveText('项目交接')
      await settleVis5Animations(page)
      await page.screenshot({ path: path.join(outDir, 'mobile-390x844-topbar-b.png') })
      relativeFiles.push('mobile-390x844-topbar-b.png')
      await page.setViewportSize({ width: 1440, height: 900 })
      await page.getByTestId('sidebar-collapse-toggle').click()
      await expect.poll(async () => Math.round((await probeShellLayout(page)).aside?.width || 0)).toBe(64)
      await settleVis5Animations(page)
      await page.screenshot({ path: path.join(outDir, 'desktop-1440x900-collapsed-actions.png') })
      relativeFiles.push('desktop-1440x900-collapsed-actions.png')
    } finally {
      await mobileContext.close()
    }

    const identity = ensureRunIdentityEnv(REPO_ROOT)
    commitArchiveScope({
      plan: resolveArchivePlan({
        repoRoot: REPO_ROOT,
        scope: ['vis-5a-remediation', theme],
        testOutputDir: outDir,
      }),
      sourceDir: outDir,
      relativeFiles,
      metadata: {
        kind: 'vis-5a-remediation',
        theme,
        git: { commit: identity.gitCommit, short: identity.gitCommitShort },
        environment: buildEnvironmentInfo(browser.version(), { width: 844, height: 390 }),
      },
    })
  })
}
