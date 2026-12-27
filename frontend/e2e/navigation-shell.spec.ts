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
  prepareVis5ShotPage,
  settleVis5Animations,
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
          const relName = `${scenario.key}.png`
          await page.screenshot({ path: path.join(outDir, relName), fullPage: false })
          relativeFiles.push(relName)
          const probe = await probeShellLayout(page, scenario.key === 'shell-drawer-open')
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
