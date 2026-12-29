import { existsSync, readFileSync, writeFileSync } from 'node:fs'
import { randomUUID } from 'node:crypto'
import { expect, test, type APIRequestContext, type Page } from '@playwright/test'

/**
 * P1-03 B2 真实后端合成数据验收（只在显式 PN_TRIAL_LIVE=1 时运行）。
 * 运行前提：已用 scripts/start-trial.sh 启动 rag-trial 独立栈（与 dev/实验栈完全隔离）。
 * 隐私约束：全部账号与笔记均为合成标记文本；Playwright 配置关闭 screenshot/video；
 *           导出的文件仅读取 Playwright 临时下载路径，不写入仓库。
 */
const LIVE = process.env.PN_TRIAL_LIVE === '1'
const BACKEND = process.env.PN_TRIAL_BACKEND_URL || 'http://127.0.0.1:8012'

interface SyntheticUser {
  username: string
  password: string
  token: string
}

let api: APIRequestContext
let userA: SyntheticUser
let userB: SyntheticUser

const ids: Record<string, string> = {}

function authHeaders(user: SyntheticUser): Record<string, string> {
  return { Authorization: `Bearer ${user.token}` }
}

async function registerUser(prefix: string): Promise<SyntheticUser> {
  const username = `${prefix}_${Date.now().toString(36)}`
  const password = `Trial!${randomUUID().replace(/-/g, '')}A9`
  const resp = await api.post('/api/auth/register', { data: { username, password } })
  expect(resp.status(), `register failed: ${await resp.text()}`).toBe(201)
  const body = await resp.json() as { access_token: string }
  return { username, password, token: body.access_token }
}

async function createNote(
  user: SyntheticUser,
  input: { title: string; body: string; eventTime: string; timezone: string; tags: string[] },
): Promise<string> {
  const resp = await api.post('/api/personal/notes', {
    headers: authHeaders(user),
    data: {
      client_request_id: randomUUID(),
      title: input.title,
      body: input.body,
      event_time: input.eventTime,
      timezone: input.timezone,
      tags: input.tags,
      source: 'create',
    },
  })
  expect(resp.status(), `create note failed: ${await resp.text()}`).toBe(201)
  const payload = await resp.json() as { note?: { id: string }; id?: string }
  const noteId = payload.note?.id || payload.id
  if (!noteId) throw new Error(`create response missing note id: ${JSON.stringify(payload)}`)
  return noteId
}

async function previewIds(user: SyntheticUser, params: Record<string, unknown> = {}): Promise<string[]> {
  const resp = await api.post('/api/personal/notes/material-preview', {
    headers: authHeaders(user),
    data: params,
  })
  expect(resp.status()).toBe(200)
  const data = await resp.json() as { items: Array<{ note_id: string }> }
  return data.items.map((it) => it.note_id)
}

async function enterAsUser(page: Page, user: SyntheticUser): Promise<void> {
  // 直接携带注册时签发的真实 JWT（服务端鉴权完全一致），避免每个测试重复登录触发 5 次/窗口限流。
  // 只写入一次 sessionStorage（不用 addInitScript 反复覆盖，避免后续登录/跳转被旧 token 覆盖）。
  await page.goto('/login')
  await page.evaluate((token: string) => sessionStorage.setItem('token', token), user.token)
  await page.goto('/personal/notes')
  await expect(page.getByTestId('personal-notes-view')).toBeVisible()
}

async function openSelectionPanel(page: Page): Promise<void> {
  const toggle = page.getByTestId('material-panel-toggle')
  if ((await toggle.getAttribute('aria-expanded')) !== 'true') {
    await toggle.click()
  }
  await expect(page.getByTestId('material-panel')).toBeVisible()
  await expect(page.getByTestId('material-preview-panel')).toBeVisible()
}

async function expectPreviewSettled(page: Page): Promise<void> {
  await expect(page.getByTestId('material-preview-panel')).toHaveAttribute('data-preview-dirty', 'false')
}

test.describe.configure({ mode: 'serial' })
test.skip(!LIVE, '真实隔离栈验收仅在 PN_TRIAL_LIVE=1 时启用')

const CACHE_FILE = process.env.PN_TRIAL_STATE_CACHE || '../.local/trial/e2e-seed-cache.json'

test.beforeAll(async () => {
  const { request } = await import('@playwright/test')
  api = await request.newContext({ baseURL: BACKEND })
  // 复用同一次验收的 2 个合成账号（避免重复注册触发 3 次/窗口限流）；
  // 上轮测试 3 会吊销 A 的 token，若 401 则用缓存密码登录换新 token（每轮最多 1~2 次登录，低于 5 次上限）。
  let reused = false
  const ensureValidToken = async (u: SyntheticUser): Promise<SyntheticUser> => {
    const probe = await api.get('/api/personal/notes', { headers: authHeaders(u), params: { limit: 1 } })
    if (probe.status() === 200) return u
    const loginResp = await api.post('/api/auth/login', { data: { username: u.username, password: u.password } })
    expect(loginResp.status(), `re-login failed: ${await loginResp.text()}`).toBe(200)
    const data = await loginResp.json() as { access_token: string }
    return { ...u, token: data.access_token }
  }
  if (existsSync(CACHE_FILE)) {
    try {
      const cached = JSON.parse(readFileSync(CACHE_FILE, 'utf8')) as {
        userA: SyntheticUser; userB: SyntheticUser; ids: Record<string, string>
      }
      const checkB = await api.get(`/api/personal/notes/${cached.ids.bOnly}`, { headers: authHeaders(cached.userB) })
      if (checkB.status() === 200) {
        userB = cached.userB
        userA = await ensureValidToken(cached.userA)
        Object.assign(ids, cached.ids)
        reused = true
        writeFileSync(CACHE_FILE, JSON.stringify({ userA, userB, ids }, null, 2), 'utf8')
      }
    } catch {
      reused = false
    }
  }
  if (!reused) {
    userA = await registerUser('synth_pa')
    userB = await registerUser('synth_pb')

    ids.tzEdge = await createNote(userA, {
      title: '合成跨时区边界记录',
      body: '合成正文 TZ_EDGE_MARKER：UTC 2026-12-29 16:30，对应上海 2026-12-30 00:30。',
      eventTime: '2026-12-29T16:30:00Z',
      timezone: 'UTC',
      tags: ['跨时区', '工作'],
    })
    ids.alpha = await createNote(userA, {
      title: '合成工作素材Alpha',
      body: '合成正文 ALPHA_WORK_MARKER：2026-12-30 上午工作记录，用于选集与排除对照。',
      eventTime: '2026-12-30T02:00:00Z',
      timezone: 'UTC',
      tags: ['工作'],
    })
    ids.beta = await createNote(userA, {
      title: '合成生活素材Beta',
      body: '合成正文 BETA_LIFE_MARKER：2026-12-30 生活记录，将被选集排除但保留在整库。',
      eventTime: '2026-12-30T03:00:00Z',
      timezone: 'UTC',
      tags: ['生活'],
    })
    ids.bOnly = await createNote(userB, {
      title: '乙账号私有合成记录',
      body: '合成正文 USERB_ONLY_MARKER：只属于乙账号的正文标记。',
      eventTime: '2026-12-30T05:00:00Z',
      timezone: 'UTC',
      tags: ['乙账号标签'],
    })
    writeFileSync(CACHE_FILE, JSON.stringify({ userA, userB, ids }, null, 2), 'utf8')
  }
  // 清理前序中断运行遗留的未删测试笔记，避免干扰本轮标记断言
  const listResp = await api.get('/api/personal/notes', { headers: authHeaders(userA), params: { q: '合成待UI删除记录', limit: 50 } })
  if (listResp.status() === 200) {
    const listBody = await listResp.json() as { items: Array<{ id: string }> }
    for (const item of listBody.items) {
      await api.delete(`/api/personal/notes/${item.id}`, {
        headers: authHeaders(userA),
        data: { client_request_id: randomUUID(), permanent: true },
      })
    }
  }
  // 软删除用一条「今天」的新记录（带本轮唯一标记），走真实 UI 删除流程
  const delMarker = `UI_DELETE_MARKER_${randomUUID().slice(0, 8)}`
  ids.uiDeleteMarker = delMarker
  ids.uiDelete = await createNote(userA, {
    title: '合成待UI删除记录',
    body: `合成正文 ${delMarker}：软删除后绝不应出现在选集或导出。`,
    eventTime: new Date().toISOString(),
    timezone: 'UTC',
    tags: ['工作'],
  })
})

test.afterAll(async () => {
  // 隔离环境数据卷在验收脚本结束后统一销毁，这里只关闭 API 上下文
  await api.dispose()
})

test('1. 跨时区日期筛选与标签筛选、字数统计准确', async ({ page }) => {
  await enterAsUser(page, userA)
  await openSelectionPanel(page)

  await page.getByTestId('material-tz').fill('Asia/Shanghai')
  await page.getByTestId('material-date-mode').selectOption('day')
  await page.getByTestId('material-date').fill('2026-12-30')
  await expectPreviewSettled(page)
  // 上海时区 2026-12-30：16:30Z 跨零点记录属于 12-30，且当天共 3 条非删除工作/生活记录（uiDelete 是今天）
  await expect(page.getByTestId(`material-preview-item-${ids.tzEdge}`)).toBeVisible()
  await expect(page.getByTestId(`material-preview-item-${ids.alpha}`)).toBeVisible()
  await expect(page.getByTestId(`material-preview-item-${ids.beta}`)).toBeVisible()
  await expect(page.getByTestId('material-preview-summary')).toContainText('时区 Asia/Shanghai')
  await expect(page.getByTestId(`material-item-words-${ids.alpha}`)).toContainText('字')

  // 同一日期切到 UTC：16:30Z 记录属于 12-29，必须从 12-30 结果消失
  await page.getByTestId('material-tz').fill('UTC')
  await expectPreviewSettled(page)
  await expect(page.getByTestId(`material-preview-item-${ids.tzEdge}`)).toHaveCount(0)
  await expect(page.getByTestId(`material-preview-item-${ids.alpha}`)).toBeVisible()

  // 标签筛选「生活」：只剩 Beta，不含 Alpha
  await page.getByTestId('material-tag-input').fill('生活')
  await page.getByTestId('material-tag-add').click()
  await expectPreviewSettled(page)
  await expect(page.getByTestId(`material-preview-item-${ids.beta}`)).toBeVisible()
  await expect(page.getByTestId(`material-preview-item-${ids.alpha}`)).toHaveCount(0)
  await expect(page.getByTestId('material-preview-summary')).toContainText('选集 1 条')
})

test('2. 真实 UI 软删除、排除/恢复与脏预览禁导出；选集 JSON/MD 与预览一致且区别于整库', async ({ page }) => {
  await enterAsUser(page, userA)

  // 在真实 UI 时间线选中并软删除 uiDelete
  await page.getByTestId(`note-timeline-item-${ids.uiDelete}`).click()
  await expect(page.getByTestId('note-reader-delete')).toBeVisible()
  await page.getByTestId('note-reader-delete').click()
  await expect(page.getByTestId('note-delete-modal')).toBeVisible()
  await page.getByTestId('note-delete-soft').click()
  await expect(page.getByTestId('note-delete-modal')).toBeHidden({ timeout: 20_000 })
  await expect(page.getByTestId(`note-timeline-item-${ids.uiDelete}`)).toHaveCount(0)

  await openSelectionPanel(page)
  await page.getByTestId('material-date-mode').selectOption('all')
  await page.getByTestId('material-tz').fill('UTC')
  await expectPreviewSettled(page)

  // 软删除记录不在预览
  await expect(page.getByTestId(`material-preview-item-${ids.uiDelete}`)).toHaveCount(0)

  // 排除 Beta：条目消失、排除条出现；改筛选后防抖未完成时导出按钮立即禁用
  await page.getByTestId(`material-exclude-${ids.beta}`).click()
  await expect(page.getByTestId(`material-preview-item-${ids.beta}`)).toHaveCount(0)
  await expect(page.getByTestId(`material-restore-${ids.beta}`)).toBeVisible()
  await expectPreviewSettled(page)

  await page.getByTestId('material-q').fill('跨时区')
  await expect(page.getByTestId('export-selection-json')).toBeDisabled()
  await page.getByTestId('material-q').fill('')
  await expectPreviewSettled(page)

  const expectedIds = [
    ids.tzEdge,
    ids.alpha,
  ]
  for (const id of expectedIds) {
    await expect(page.getByTestId(`material-preview-item-${id}`)).toBeVisible()
  }
  const previewDomIds = await page.getByTestId('material-preview-list').locator('li[data-testid^="material-preview-item-"]').evaluateAll(
    (els) => els.map((el) => (el.getAttribute('data-testid') || '').replace('material-preview-item-', '')),
  )
  const sha = await page.getByTestId('material-preview-sha').getAttribute('title')
  expect(sha).toMatch(/^[0-9a-f]{64}$/)

  // JSON 选集导出：与预览逐项一致，不含被排除/已软删项
  const [jsonDl] = await Promise.all([
    page.waitForEvent('download'),
    page.getByTestId('export-selection-json').click(),
  ])
  expect(jsonDl.suggestedFilename()).toContain('selection')
  const jsonPath = await jsonDl.path()
  if (!jsonPath) throw new Error('missing downloaded json path')
  const jsonData = JSON.parse(readFileSync(jsonPath, 'utf8')) as {
    export_scope: string
    revisions_mode: string
    selection_sha256: string
    item_count: number
    excluded_note_ids: string[]
    items: Array<{ note_id: string; body: string; word_count: number }>
  }
  expect(jsonData.export_scope).toBe('selection')
  expect(jsonData.revisions_mode).toBe('current_only')
  expect(jsonData.selection_sha256).toBe(sha)
  expect(jsonData.items.map((it) => it.note_id)).toEqual(previewDomIds)
  expect(jsonData.item_count).toBe(previewDomIds.length)
  expect(jsonData.excluded_note_ids).toContain(ids.beta)
  const jsonRaw = readFileSync(jsonPath, 'utf8')
  expect(jsonRaw).not.toContain(ids.uiDeleteMarker)
  expect(jsonRaw).not.toContain('BETA_LIFE_MARKER')
  expect(jsonData.items.every((it) => it.word_count > 0)).toBe(true)

  // Markdown 选集导出：与 JSON 同指纹、含选中正文、不含排除与软删正文
  const [mdDl] = await Promise.all([
    page.waitForEvent('download'),
    page.getByTestId('export-selection-md').click(),
  ])
  expect(mdDl.suggestedFilename()).toMatch(/\.md$/)
  const mdPath = await mdDl.path()
  if (!mdPath) throw new Error('missing downloaded md path')
  const mdText = readFileSync(mdPath, 'utf8')
  expect(mdText).toContain('导出范围：选集（非整库；仅当前修订正文）')
  expect(mdText).toContain(sha || '')
  expect(mdText).toContain('TZ_EDGE_MARKER')
  expect(mdText).not.toContain('BETA_LIFE_MARKER')
  expect(mdText).not.toContain(ids.uiDeleteMarker)

  // 恢复排除：Beta 重新进入预览
  await page.getByTestId(`material-restore-${ids.beta}`).click()
  await expectPreviewSettled(page)
  await expect(page.getByTestId(`material-preview-item-${ids.beta}`)).toBeVisible()

  // 整库导出明确为 library，且包含曾被排除的 Beta（与选集区分）
  await expect(page.getByTestId(`note-timeline-item-${ids.alpha}`)).toBeVisible()
  await page.getByTestId(`note-timeline-item-${ids.alpha}`).click()
  await page.getByTestId('note-tech-details').locator('summary').click()
  await expect(page.getByTestId('note-export-json')).toBeVisible()
  const [libDl] = await Promise.all([
    page.waitForEvent('download'),
    page.getByTestId('note-export-json').click(),
  ])
  expect(libDl.suggestedFilename()).toContain('library')
  const libPath = await libDl.path()
  if (!libPath) throw new Error('missing library export path')
  const libRaw = readFileSync(libPath, 'utf8')
  const libJson = JSON.parse(libRaw) as { export_scope: string }
  expect(libJson.export_scope).toBe('library')
  expect(libRaw).toContain('BETA_LIFE_MARKER')

  // 本机七天自记 localStorage 不含任何私人正文标记
  const lsDump = await page.evaluate(() => JSON.stringify(localStorage))
  expect(lsDump).not.toContain('BETA_LIFE_MARKER')
  expect(lsDump).not.toContain('TZ_EDGE_MARKER')
  expect(lsDump).not.toContain('UI_DELETE_MARKER')
})

test('3. 同标签页账号切换隔离：A 退出→B 登录，预览/导出不含 A 数据，跨账号指定 ID 返回 404', async ({ page }) => {
  await enterAsUser(page, userA)
  await openSelectionPanel(page)
  await expect(page.getByTestId(`material-preview-item-${ids.alpha}`)).toBeVisible()

  // 真实退出按钮 → 登录页 → B 账号 UI 登录
  await page.locator('button[aria-label="退出登录"]').first().click()
  await expect(page).toHaveURL(/\/login/)
  await page.locator('input[placeholder="3-64 位字母、数字、下划线或短横线"]:visible').fill(userB.username)
  await page.locator('input[placeholder="请输入密码"]:visible').fill(userB.password)
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await expect(page).not.toHaveURL(/\/login/)

  await page.goto('/personal/notes')
  await openSelectionPanel(page)
  await expectPreviewSettled(page)
  await expect(page.getByTestId(`material-preview-item-${ids.bOnly}`)).toBeVisible()
  for (const k of ['tzEdge', 'alpha', 'beta', 'uiDelete']) {
    await expect(page.getByTestId(`material-preview-item-${ids[k]}`)).toHaveCount(0)
  }

  const [bJsonDl] = await Promise.all([
    page.waitForEvent('download'),
    page.getByTestId('export-selection-json').click(),
  ])
  const bPath = await bJsonDl.path()
  if (!bPath) throw new Error('missing B json export path')
  const bRaw = readFileSync(bPath, 'utf8')
  expect(bRaw).toContain('USERB_ONLY_MARKER')
  expect(bRaw).not.toContain('ALPHA_WORK_MARKER')
  expect(bRaw).not.toContain('BETA_LIFE_MARKER')
  expect(bRaw).not.toContain('TZ_EDGE_MARKER')

  // 越权指定 A 的 note_id：服务端统一 404，不泄露存在性
  const crossPreview = await api.post('/api/personal/notes/material-preview', {
    headers: authHeaders(userB),
    data: { include_note_ids: [ids.alpha] },
  })
  expect(crossPreview.status()).toBe(404)
  const crossGet = await api.get(`/api/personal/notes/${ids.alpha}`, { headers: authHeaders(userB) })
  expect(crossGet.status()).toBe(404)

  // 正常 API 层面确认 B 的预览只含自己的记录
  expect(await previewIds(userB, { tags: ['乙账号标签'] })).toEqual([ids.bOnly])
})

test('4. 手机端模拟验收：390 视口、焦点/Esc 归还、触控按钮高度与模拟软键盘 visualViewport 缩放', async ({ browser }) => {
  const context = await browser.newContext({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
    deviceScaleFactor: 2,
  })
  await context.addInitScript((token: string) => {
    if (!sessionStorage.getItem('token')) sessionStorage.setItem('token', token)
  }, userA.token)
  const page = await context.newPage()
  await page.goto('/personal/notes')

  const toggle = page.getByTestId('material-panel-toggle')
  await expect(toggle).toBeVisible()
  const toggleBox = await toggle.boundingBox()
  expect(toggleBox?.height || 0).toBeGreaterThanOrEqual(44)

  await toggle.tap()
  await expect(page.getByTestId('material-panel')).toBeVisible()
  // 打开后焦点进入面板（sr-only 标题被程序化聚焦）
  await expect.poll(() => page.evaluate(() => {
    const panel = document.querySelector('[data-testid="material-panel"]')
    return Boolean(panel && document.activeElement && panel.contains(document.activeElement))
  })).toBe(true)

  // 聚焦筛选输入框并输入：模拟移动端键盘弹出时的焦点滚动与 visualViewport resize
  const searchInput = page.getByTestId('material-q')
  await searchInput.focus()
  await expect(searchInput).toBeFocused()
  await searchInput.pressSequentially('合成')
  await page.evaluate(() => {
    window.dispatchEvent(new Event('resize'))
    window.visualViewport?.dispatchEvent(new Event('resize'))
  })
  await expect(searchInput).toBeFocused()
  await expect(page.getByTestId('export-selection-md')).toHaveCSS('min-height', '44px')
  const exportBox = await page.getByTestId('export-selection-json').boundingBox()
  expect(exportBox?.height || 0).toBeGreaterThanOrEqual(44)

  // 无横向溢出（除滚动条微小误差）
  const noOverflow = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)
  expect(noOverflow).toBe(true)

  // Esc 关闭并把焦点归还给开关按钮
  await searchInput.press('Escape')
  await expect(page.getByTestId('material-panel')).toHaveCount(0)
  await expect(toggle).toBeFocused()

  await context.close()
})

test('5. 真实保存自动记录耗时、七天试用自记与脱敏 CSV 导出（不含标题或正文）', async ({ page }) => {
  // userA 原 token 在测试 3 的真实退出中已被服务端吊销，这里用未被吊销的 userB token
  await enterAsUser(page, userB)

  const privateTitle = `合成保存耗时标题_${randomUUID().slice(0, 6)}`
  const privateBody = `合成保存耗时正文_${randomUUID().slice(0, 8)} 绝不应写入本机自记`
  await page.getByTestId('note-body').fill(privateBody)
  const titleToggle = page.getByTestId('note-title-toggle')
  if (await titleToggle.isVisible()) {
    await titleToggle.click()
    const titleInput = page.getByTestId('note-title-input')
    if (await titleInput.isVisible()) await titleInput.fill(privateTitle)
  }
  const [saveResp] = await Promise.all([
    page.waitForResponse((r) => r.url().includes('/api/personal/notes') && r.request().method() === 'POST' && !r.url().includes('material-')),
    page.getByTestId('note-save').click(),
  ])
  expect(saveResp.status()).toBe(201)

  await openSelectionPanel(page)
  await page.getByTestId('material-tab-trial').click()
  await expect(page.getByTestId('material-trial-tab')).toBeVisible()
  const saveCount = Number((await page.getByTestId('trial-save-count').textContent()) || '0')
  expect(saveCount).toBeGreaterThanOrEqual(1)
  await expect(page.getByTestId('trial-avg-ms')).not.toHaveText('—')

  await page.getByTestId('trial-drop-reason').selectOption('keyboard_focus')
  await page.getByTestId('trial-willing-4').click()
  await page.getByTestId('trial-note').fill('合成脱敏现象备注：无私人内容')
  await page.getByTestId('trial-save-today').click()
  await expect(page.getByTestId('trial-status')).toContainText('已保存在本机浏览器')

  const [csvDl] = await Promise.all([
    page.waitForEvent('download'),
    page.getByTestId('trial-export-csv').click(),
  ])
  const csvPath = await csvDl.path()
  if (!csvPath) throw new Error('missing csv path')
  const csvText = readFileSync(csvPath, 'utf8')
  expect(csvText).toContain('date,save_attempts,save_successes,avg_save_request_ms,max_save_request_ms,avg_open_to_save_ms')
  expect(csvText).toContain('keyboard_focus')
  expect(csvText).not.toContain('合成脱敏现象备注')
  expect(csvText).not.toContain(privateBody)
  expect(csvText).not.toContain(privateTitle)

  // 默认 JSON 导出也不含手动备注；显式勾选后才包含备注
  const [jsonDl] = await Promise.all([
    page.waitForEvent('download'),
    page.getByTestId('trial-export-json').click(),
  ])
  const jsonPath = await jsonDl.path()
  if (!jsonPath) throw new Error('missing json path')
  const jsonText = readFileSync(jsonPath, 'utf8')
  expect(jsonText).not.toContain('合成脱敏现象备注')
  await page.getByTestId('trial-include-note').check()
  const [csvDl2] = await Promise.all([
    page.waitForEvent('download'),
    page.getByTestId('trial-export-csv').click(),
  ])
  const csvPath2 = await csvDl2.path()
  if (!csvPath2) throw new Error('missing csv path 2')
  expect(readFileSync(csvPath2, 'utf8')).toContain('合成脱敏现象备注')
  await expect(page.getByTestId('trial-open-to-save-avg')).not.toHaveText('—')
})

test('6. B0 真实后端契约：旧指纹导出 JSON/MD 返回 409 不泄正文、缺指纹 400、非法日历日期 400', async () => {
  const tag = 'b0-live-fp'
  const first = await createNote(userB, {
    title: 'B0指纹预览内条目', body: 'B0_FP_APPROVED_BODY_MARKER', eventTime: '2026-12-28T10:00:00Z', timezone: 'UTC', tags: [tag]
  })
  expect(first).toBeTruthy()
  const q = { tags: [tag], timezone: 'UTC' }
  const pre = await api.post('/api/personal/notes/material-preview', { headers: authHeaders(userB), data: q })
  expect(pre.status()).toBe(200)
  const preJson = await pre.json()
  const oldSha = String(preJson.selection_sha256)

  // 预览后同标签新增一条从未预览过的笔记
  await createNote(userB, {
    title: 'B0指纹预览外新条目', body: 'B0_FP_NEVER_PREVIEWED_BODY_MARKER', eventTime: '2026-12-28T11:00:00Z', timezone: 'UTC', tags: [tag]
  })

  for (const fmt of ['json', 'markdown']) {
    const r = await api.post(`/api/personal/notes/material-export?format=${fmt}`, {
      headers: authHeaders(userB), data: { ...q, expected_selection_sha256: oldSha }
    })
    expect(r.status()).toBe(409)
    const txt = await r.text()
    expect(txt).toContain('selection_changed')
    expect(txt).not.toContain('B0_FP_APPROVED_BODY_MARKER')
    expect(txt).not.toContain('B0_FP_NEVER_PREVIEWED_BODY_MARKER')
  }
  const missing = await api.post('/api/personal/notes/material-export?format=json', { headers: authHeaders(userB), data: q })
  expect(missing.status()).toBe(400)
  const badDate = await api.post('/api/personal/notes/material-preview', { headers: authHeaders(userB), data: { date: '2026-02-30' } })
  expect(badDate.status()).toBe(400)

  // 重新预览后携带新指纹导出 200，内容与最新预览一致
  const pre2 = await (await api.post('/api/personal/notes/material-preview', { headers: authHeaders(userB), data: q })).json()
  const ok = await api.post('/api/personal/notes/material-export?format=json', {
    headers: authHeaders(userB), data: { ...q, expected_selection_sha256: pre2.selection_sha256 }
  })
  expect(ok.status()).toBe(200)
  const okJson = await ok.json()
  expect(okJson.selection_sha256).toBe(pre2.selection_sha256)
  expect(okJson.item_count).toBe(2)
})
