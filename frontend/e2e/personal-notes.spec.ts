/**
 * P1-02 个人随笔正式页面 E2E（route mock + 合成数据，不连接真实个人数据/模型）。
 *
 * 覆盖：手机首屏正文与保存易达、保存期间继续编辑保持未保存、标题/时间/标签渐进展开、
 * 底部面板 Esc 与焦点返回、桌面时间线/舒适阅读/来源定位/版本历史/冲突处理/删除状态、
 * 320/390/768/1024/1440 浅深主题无横向溢出与正式视觉归档（UI_VISUAL_ARCHIVE=1）。
 */
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { expect, test, type Page, type Route } from '@playwright/test'
import { installMocks } from './fixtures'
import {
  buildEnvironmentInfo,
  commitArchiveScope,
  ensureRunIdentityEnv,
  resolveArchivePlan
} from './visual-archive'

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..')

interface MockRevision {
  id: string
  note_id: string
  version: number
  parent_version: number | null
  title: string | null
  body: string
  event_time: string
  timezone: string
  tags: string[]
  source: string
  created_at: string
}

interface MockNote {
  id: string
  title: string | null
  event_time: string
  timezone: string
  tags: string[]
  current_version: number
  created_at: string
  updated_at: string
  delete_state: 'active' | 'pending_cleanup' | 'deleted'
  deleted_at: string | null
  revisions: MockRevision[]
}

interface MockState {
  notes: MockNote[]
  postDelayMs: number
  forceConflictOnce: boolean
  patchCalls: Array<Record<string, unknown>>
  deleteCalls: Array<Record<string, unknown>>
  listCalls: string[]
}

function makeRevision(note: MockNote, version: number, fields: Partial<MockRevision> = {}): MockRevision {
  return {
    id: `${note.id}-rev-${version}`,
    note_id: note.id,
    version,
    parent_version: version > 1 ? version - 1 : null,
    title: note.title,
    body: note.revisions.find((r) => r.version === version)?.body || '',
    event_time: note.event_time,
    timezone: note.timezone,
    tags: [...note.tags],
    source: version === 1 ? 'create' : 'edit',
    created_at: note.created_at,
    ...fields
  }
}

function createState(): MockState {
  const state: MockState = {
    notes: [],
    postDelayMs: 0,
    forceConflictOnce: false,
    patchCalls: [],
    deleteCalls: [],
    listCalls: []
  }
  const note1: MockNote = {
    id: 'note-1',
    title: '周日夜里',
    event_time: '2026-12-27T15:40:00.000Z',
    timezone: 'Asia/Shanghai',
    tags: ['周记', '复盘'],
    current_version: 2,
    created_at: '2026-12-27T15:41:00.000Z',
    updated_at: '2026-12-27T15:45:00.000Z',
    delete_state: 'active',
    deleted_at: null,
    revisions: [
      {
        id: 'note-1-rev-1',
        note_id: 'note-1',
        version: 1,
        parent_version: null,
        title: '周日夜里',
        body: '周日深夜记一段：这周把项目复盘写完了，下周想试着早起。\n\n先不急着写成文章，先把想到的碎片放在这里。',
        event_time: '2026-12-27T15:40:00.000Z',
        timezone: 'Asia/Shanghai',
        tags: ['周记'],
        source: 'create',
        created_at: '2026-12-27T15:41:00.000Z'
      },
      {
        id: 'note-1-rev-2',
        note_id: 'note-1',
        version: 2,
        parent_version: 1,
        title: '周日夜里',
        body: '周日深夜记一段：这周把项目复盘写完了，下周想试着早起。\n\n先不急着写成文章，先把想到的碎片放在这里，等周日再慢慢整理。',
        event_time: '2026-12-27T15:40:00.000Z',
        timezone: 'Asia/Shanghai',
        tags: ['周记', '复盘'],
        source: 'edit',
        created_at: '2026-12-27T15:45:00.000Z'
      }
    ]
  }
  const note2: MockNote = {
    id: 'note-2',
    title: '洛杉矶清晨',
    event_time: '2026-12-27T02:30:00.000Z',
    timezone: 'America/Los_Angeles',
    tags: ['时区'],
    current_version: 1,
    created_at: '2026-12-27T02:31:00.000Z',
    updated_at: '2026-12-27T02:31:00.000Z',
    delete_state: 'active',
    deleted_at: null,
    revisions: [
      {
        id: 'note-2-rev-1',
        note_id: 'note-2',
        version: 1,
        parent_version: null,
        title: '洛杉矶清晨',
        body: '洛杉矶时区记录：清晨整理书桌，把旧信封和车票收进同一个盒子。',
        event_time: '2026-12-27T02:30:00.000Z',
        timezone: 'America/Los_Angeles',
        tags: ['时区'],
        source: 'create',
        created_at: '2026-12-27T02:31:00.000Z'
      }
    ]
  }
  const notePending: MockNote = {
    id: 'note-pending',
    title: null,
    event_time: '2026-12-26T10:00:00.000Z',
    timezone: 'Asia/Shanghai',
    tags: [],
    current_version: 0,
    created_at: '2026-12-26T10:00:00.000Z',
    updated_at: '2026-12-27T09:00:00.000Z',
    delete_state: 'pending_cleanup',
    deleted_at: '2026-12-27T09:00:00.000Z',
    revisions: []
  }
  state.notes.push(note1, note2, notePending)
  return state
}

function summaryOf(note: MockNote) {
  if (note.delete_state === 'pending_cleanup') {
    return {
      id: note.id,
      delete_state: 'pending_cleanup',
      deleted_at: note.deleted_at,
      version: 0
    }
  }
  return {
    id: note.id,
    space_key: 'personal',
    title: note.title,
    event_time: note.event_time,
    timezone: note.timezone,
    tags: note.tags,
    current_version: note.current_version,
    created_at: note.created_at,
    updated_at: note.updated_at,
    delete_state: note.delete_state
  }
}

function pendingDetail(note: MockNote) {
  return {
    note_id: note.id,
    delete_state: 'pending_cleanup',
    deleted_at: note.deleted_at,
    version: 0
  }
}

function activeDetail(note: MockNote) {
  const current = note.revisions.find((r) => r.version === note.current_version) as MockRevision
  return {
    note: {
      id: note.id,
      space_key: 'personal',
      current_version: note.current_version,
      created_at: note.created_at,
      updated_at: note.updated_at,
      delete_state: 'active'
    },
    current_revision: current,
    revisions: [...note.revisions]
      .sort((a, b) => b.version - a.version)
      .map((rev) => ({
        version: rev.version,
        parent_version: rev.parent_version,
        title: rev.title,
        event_time: rev.event_time,
        timezone: rev.timezone,
        tags: rev.tags,
        source: rev.source,
        created_at: rev.created_at,
        content_chars: rev.body.length
      }))
  }
}

async function installPersonalNotesMock(page: Page, state: MockState = createState()): Promise<MockState> {
  await installMocks(page)
  await page.route(/\/api\/personal\/notes(?:\/[^?]*)?(?:\?.*)?$/, async (route: Route) => {
    const request = route.request()
    const method = request.method()
    const url = new URL(request.url())
    const tail = url.pathname.replace(/^\/api\/personal\/notes\/?/, '')
    const segments = tail ? tail.split('/') : []
    const json = (status: number, payload: unknown) =>
      route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(payload) })

    // 导出
    if (segments[0] === 'export' || url.pathname.endsWith('/export')) {
      const format = url.searchParams.get('format') || 'json'
      if (format === 'markdown') {
        return route.fulfill({ status: 200, contentType: 'text/markdown; charset=utf-8', body: '# 个人随笔导出\n\n- 合成样本\n' })
      }
      return json(200, { format: 'json', exported_at: '2026-12-28T00:00:00Z', user_id: 'user-1', notes: [] })
    }

    // 集合
    if (!segments.length) {
      if (method === 'GET') {
        state.listCalls.push(url.search)
        const q = (url.searchParams.get('q') || '').trim().toLowerCase()
        const tag = (url.searchParams.get('tag') || '').trim()
        const includeDeleted = url.searchParams.get('include_deleted') === 'true'
        const items = state.notes
          .filter((note) => note.delete_state === 'active' || includeDeleted)
          .filter((note) => {
            if (note.delete_state !== 'active') return true
            if (tag && !note.tags.includes(tag)) return false
            if (q) {
              const body = note.revisions.find((r) => r.version === note.current_version)?.body || ''
              return `${note.title || ''}\n${body}`.toLowerCase().includes(q)
            }
            return true
          })
          .map(summaryOf)
        return json(200, { items, next_cursor: null, tz: 'Asia/Shanghai', range: { from: null, to: null } })
      }
      if (method === 'POST') {
        const payload = (request.postDataJSON() || {}) as Record<string, unknown>
        if (state.postDelayMs > 0) await new Promise((resolve) => setTimeout(resolve, state.postDelayMs))
        const now = '2026-12-28T01:00:00.000Z'
        const note: MockNote = {
          id: `note-new-${state.notes.length + 1}`,
          title: (payload.title as string | null) || null,
          event_time: String(payload.event_time || now),
          timezone: String(payload.timezone || 'Asia/Shanghai'),
          tags: Array.isArray(payload.tags) ? (payload.tags as string[]) : [],
          current_version: 1,
          created_at: now,
          updated_at: now,
          delete_state: 'active',
          deleted_at: null,
          revisions: []
        }
        const rev: MockRevision = {
          id: `${note.id}-rev-1`,
          note_id: note.id,
          version: 1,
          parent_version: null,
          title: note.title,
          body: String(payload.body || ''),
          event_time: note.event_time,
          timezone: note.timezone,
          tags: [...note.tags],
          source: 'create',
          created_at: now
        }
        note.revisions.push(rev)
        state.notes.unshift(note)
        return json(201, { note: summaryOf(note), revision: rev })
      }
    }

    // 修订详情
    if (segments.length === 3 && segments[1] === 'revisions') {
      const note = state.notes.find((item) => item.id === segments[0])
      const version = Number(segments[2])
      const rev = note?.revisions.find((item) => item.version === version)
      if (!note || note.delete_state !== 'active' || !rev) {
        return json(404, { detail: { code: 'not_found', message: '随笔不存在' } })
      }
      return json(200, rev)
    }

    const note = state.notes.find((item) => item.id === segments[0])
    if (!note || note.delete_state === 'deleted') {
      return json(404, { detail: { code: 'not_found', message: '随笔不存在' } })
    }

    if (segments.length === 1) {
      if (method === 'GET') {
        return note.delete_state === 'pending_cleanup' ? json(200, pendingDetail(note)) : json(200, activeDetail(note))
      }
      if (method === 'PATCH') {
        const payload = (request.postDataJSON() || {}) as Record<string, unknown>
        state.patchCalls.push(payload)
        await new Promise((resolve) => setTimeout(resolve, 50))
        if (note.delete_state !== 'active') {
          return json(404, { detail: { code: 'not_found', message: '随笔不存在' } })
        }
        if (state.forceConflictOnce) {
          state.forceConflictOnce = false
          // 模拟另一个会话先写入了一版（服务端版本前进），当前提交基于旧版本 → 409
          const prev = note.revisions.find((r) => r.version === note.current_version) as MockRevision
          note.current_version += 1
          note.updated_at = '2026-12-28T01:08:00.000Z'
          note.revisions.push({
            ...prev,
            id: `${note.id}-rev-${note.current_version}`,
            version: note.current_version,
            parent_version: prev.version,
            created_at: note.updated_at
          })
          return json(409, {
            detail: {
              code: 'version_conflict',
              message: '随笔已有更新版本，请基于最新版本重试',
              current_version: note.current_version,
              updated_at: note.updated_at
            }
          })
        }
        if (payload.expected_version !== note.current_version) {
          return json(409, {
            detail: {
              code: 'version_conflict',
              message: '随笔已有更新版本，请基于最新版本重试',
              current_version: note.current_version,
              updated_at: note.updated_at
            }
          })
        }
        const now = '2026-12-28T01:05:00.000Z'
        const next = note.current_version + 1
        if ('title' in payload) note.title = (payload.title as string | null) || null
        if ('event_time' in payload) note.event_time = String(payload.event_time || note.event_time)
        if ('timezone' in payload) note.timezone = String(payload.timezone || note.timezone)
        if ('tags' in payload) note.tags = Array.isArray(payload.tags) ? (payload.tags as string[]) : note.tags
        const prev = note.revisions.find((r) => r.version === note.current_version) as MockRevision
        const rev: MockRevision = {
          id: `${note.id}-rev-${next}`,
          note_id: note.id,
          version: next,
          parent_version: note.current_version,
          title: note.title,
          body: 'body' in payload ? String(payload.body || '') : prev.body,
          event_time: note.event_time,
          timezone: note.timezone,
          tags: [...note.tags],
          source: 'edit',
          created_at: now
        }
        note.revisions.push(rev)
        note.current_version = next
        note.updated_at = now
        return json(200, { note: summaryOf(note), revision: rev })
      }
      if (method === 'DELETE') {
        const payload = (request.postDataJSON() || {}) as Record<string, unknown>
        state.deleteCalls.push(payload)
        const now = '2026-12-28T01:10:00.000Z'
        if (payload.permanent === true) {
          note.delete_state = 'deleted'
          note.deleted_at = now
          return json(200, { note_id: note.id, delete_state: 'deleted', purged: true, deleted_at: now })
        }
        note.delete_state = 'pending_cleanup'
        note.deleted_at = now
        return json(202, { note_id: note.id, delete_state: 'pending_cleanup', deleted_at: now })
      }
    }
    return json(404, { detail: { code: 'not_found', message: '未模拟的接口' } })
  })
  return state
}

async function noHorizontalOverflow(page: Page): Promise<{ scrollWidth: number; clientWidth: number }> {
  const metrics = await page.evaluate(() => ({
    scrollWidth: Math.max(document.documentElement.scrollWidth, document.body.scrollWidth),
    clientWidth: Math.min(document.documentElement.clientWidth, window.innerWidth)
  }))
  expect(metrics.scrollWidth).toBeLessThanOrEqual(metrics.clientWidth + 1)
  return metrics
}

test.describe('P1-02 个人随笔交互回归（合成数据）', () => {
  test('手机首屏正文与保存易达；保存期间继续编辑保持未保存；底部面板 Esc 与焦点返回', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 })
    const state = await installPersonalNotesMock(page)
    state.postDelayMs = 450
    await page.goto('/personal/notes')
    await expect(page.getByTestId('personal-notes-view')).toBeVisible()
    await expect(page.getByTestId('note-body')).toBeVisible()
    await expect(page.getByTestId('note-body')).toHaveAttribute('placeholder', '此刻想记下什么？')
    await noHorizontalOverflow(page)

    // 保存操作在首屏可视区内，且正文占首屏核心
    const saveBox = await page.getByTestId('note-save').boundingBox()
    expect(saveBox).not.toBeNull()
    expect((saveBox?.y || 0) + (saveBox?.height || 0)).toBeLessThanOrEqual(844)
    const bodyBox = await page.getByTestId('note-body').boundingBox()
    expect(bodyBox?.height || 0).toBeGreaterThan(200)

    // 标题渐进展开（默认仅有选填入口）
    await expect(page.getByTestId('note-title-toggle')).toBeVisible()
    await page.getByTestId('note-title-toggle').click()
    await page.getByTestId('note-title-input').fill('周日夜里')
    await page.getByTestId('note-body').fill('周日深夜记一段：这周把项目复盘写完了。')
    await expect(page.getByTestId('note-save-status')).toContainText('未保存')

    // 底部面板：打开聚焦、Esc 关闭并返回触发按钮
    await page.getByTestId('note-time-open').click()
    await expect(page.getByTestId('note-time-sheet')).toBeVisible()
    await expect(page.getByTestId('note-time-sheet-time')).toBeFocused()
    await noHorizontalOverflow(page)
    await page.keyboard.press('Escape')
    await expect(page.getByTestId('note-time-sheet')).toHaveCount(0)
    await expect(page.getByTestId('note-time-open')).toBeFocused()

    // 保存中继续编辑：成功后仍为未保存（不覆盖新修改）
    await page.getByTestId('note-save').click()
    await expect(page.getByTestId('note-save')).toContainText('保存中')
    await page.getByTestId('note-body').fill('周日深夜记一段：这周把项目复盘写完了。\n\n保存期间继续写下的第二段。')
    await expect(page.getByTestId('note-save-status')).toContainText('保存中')
    await expect(page.getByTestId('note-save-bar')).toHaveAttribute('data-save-state', 'unsaved', { timeout: 8000 })
    await expect(page.getByTestId('note-save-status')).toContainText('未保存')
    await expect(page.getByTestId('note-body')).toHaveValue(/保存期间继续写下的第二段/)
    await expect(page.getByTestId('note-save')).toHaveText('保存修改')

    // 第二次保存基于服务端版本继续，成功后已保存
    await page.getByTestId('note-save').click()
    await expect(page.getByTestId('note-save-bar')).toHaveAttribute('data-save-state', 'saved', { timeout: 8000 })
    await expect(page.getByTestId('note-save-status')).toContainText('已保存')
    const createBody = state.notes.find((n) => n.id.startsWith('note-new-'))?.revisions[0]
    expect(createBody?.body).toContain('周日深夜记一段')
  })

  test('桌面阅读：来源定位、版本历史、冲突处理与待清理无正文', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 })
    const state = await installPersonalNotesMock(page)
    await page.goto('/personal/notes')
    await expect(page.getByTestId('note-timeline-panel')).toBeVisible()
    await expect(page.getByTestId('note-editor-panel')).toBeVisible()

    // 时间线稳定倒序（按事件时间）；点击进入舒适阅读
    const timelineTexts = await page.locator('[data-testid^="note-timeline-item-"]').allTextContents()
    expect(timelineTexts[0]).toContain('周日夜里')
    await page.getByTestId('note-timeline-item-note-1').click()
    await expect(page.getByTestId('note-reader-title')).toHaveText('周日夜里')
    await expect(page.getByTestId('note-paragraph-0')).toContainText('周日深夜记一段')
    await expect(page.getByTestId('note-tech-details')).not.toHaveAttribute('open', '')

    // 来源定位
    await page.getByTestId('note-source-chip-0').click()
    await expect(page.getByTestId('note-source-panel')).toContainText('note-1@v2')
    await expect(page.getByTestId('note-source-panel')).toContainText('字符范围')

    // 版本历史
    await page.getByTestId('note-version-history').locator('summary').click()
    await page.getByTestId('note-revision-item-1').click()
    await expect(page.getByTestId('note-history-banner')).toContainText('历史版本 v1')
    await expect(page.getByTestId('note-paragraph-0')).toContainText('周日深夜记一段')
    await page.getByTestId('note-history-back').click()

    // 编辑并触发一次版本冲突：草稿保留，显式基于最新版本保存
    await page.getByTestId('note-reader-edit').click()
    await page.getByTestId('note-body').fill('我的新修改，需要保留。')
    state.forceConflictOnce = true
    await page.getByTestId('note-save').click()
    await expect(page.getByTestId('note-conflict-banner')).toBeVisible()
    await expect(page.getByTestId('note-body')).toHaveValue('我的新修改，需要保留。')
    await page.getByTestId('note-conflict-keep').click()
    await page.getByTestId('note-save').click()
    await expect(page.getByTestId('note-save-bar')).toHaveAttribute('data-save-state', 'saved', { timeout: 8000 })
    expect(state.patchCalls.at(-1)?.expected_version).toBe(3)

    // 回到阅读并移入待清理：不再展示正文/标题/标签；来源定位显示不可用
    await page.getByTestId('note-timeline-item-note-1').click()
    await expect(page.getByTestId('note-reader-title')).toBeVisible()
    await page.getByTestId('note-source-chip-0').click()
    await page.getByTestId('note-reader-delete').click()
    await page.getByTestId('note-delete-soft').click()
    await expect(page.getByTestId('note-pending-state')).toBeVisible()
    await expect(page.getByTestId('note-reader')).not.toContainText('我的新修改')
    await expect(page.getByTestId('note-source-unavailable')).toBeVisible()
    await expect(page.getByTestId('note-timeline-item-note-1')).toContainText('删除待清理')
  })
})

const VISUAL_COMBOS = [
  { name: '320-light', width: 320, height: 720, theme: 'light' as const },
  { name: '390-light', width: 390, height: 844, theme: 'light' as const },
  { name: '390-dark', width: 390, height: 844, theme: 'dark' as const },
  { name: '768-light', width: 768, height: 1024, theme: 'light' as const },
  { name: '1024-light', width: 1024, height: 768, theme: 'light' as const },
  { name: '1440-light', width: 1440, height: 900, theme: 'light' as const },
  { name: '1440-dark', width: 1440, height: 900, theme: 'dark' as const }
]

for (const combo of VISUAL_COMBOS) {
  test(`P1-02 视觉与响应式归档 ${combo.name}`, async ({ page }, testInfo) => {
    test.setTimeout(90_000)
    const identity = ensureRunIdentityEnv(REPO_ROOT)
    const outDir = testInfo.outputPath('p1-02', combo.name)
    fs.mkdirSync(outDir, { recursive: true })
    await page.addInitScript((dark: boolean) => {
      localStorage.setItem('vueuse-dark', dark ? 'true' : 'false')
    }, combo.theme === 'dark')
    await page.setViewportSize({ width: combo.width, height: combo.height })
    await installPersonalNotesMock(page)
    await page.goto('/personal/notes')
    await expect(page.getByTestId('personal-notes-view')).toBeVisible()

    // 合成草稿fill（仅写入本地输入，不提交）
    await page.getByTestId('note-body').fill(
      '周日深夜记一段：这周把项目复盘写完了，下周想试着早起。\n\n先不急着写成文章，先把想到的碎片放在这里。'
    )
    await page.waitForTimeout(150)
    const writeMetrics = await noHorizontalOverflow(page)
    const saveBox = await page.getByTestId('note-save').boundingBox()
    expect(saveBox, '保存按钮应可见').not.toBeNull()
    expect((saveBox?.y || 0) + (saveBox?.height || 0)).toBeLessThanOrEqual(combo.height + 1)
    const writeShot = path.join(outDir, 'write.png')
    await page.screenshot({ path: writeShot })

    // 进入阅读截图：桌面直接点击时间线；移动端切到时间线 tab 再点击
    if (combo.width < 1024) {
      await page.getByTestId('note-mobile-tab-timeline').click()
    }
    await page.getByTestId('note-timeline-item-note-1').click()
    await expect(page.getByTestId('note-reader-title')).toHaveText('周日夜里')
    await page.getByTestId('note-paragraph-0').waitFor()
    await page.waitForTimeout(150)
    const readMetrics = await noHorizontalOverflow(page)
    const readShot = path.join(outDir, 'read.png')
    await page.screenshot({ path: readShot })

    const metrics = {
      combo: combo.name,
      theme: combo.theme,
      viewport: { width: combo.width, height: combo.height },
      write: { ...writeMetrics, saveButtonBottom: (saveBox?.y || 0) + (saveBox?.height || 0) },
      read: readMetrics
    }
    fs.writeFileSync(path.join(outDir, 'metrics.json'), JSON.stringify(metrics, null, 2) + '\n', 'utf-8')

    commitArchiveScope({
      plan: resolveArchivePlan({
        repoRoot: REPO_ROOT,
        scope: ['p1-02-personal-notes', combo.name],
        testOutputDir: outDir
      }),
      sourceDir: outDir,
      relativeFiles: ['write.png', 'read.png', 'metrics.json'],
      metadata: {
        kind: 'p1-02-personal-notes',
        ...metrics,
        git: { commit: identity.gitCommit, short: identity.gitCommitShort },
        environment: buildEnvironmentInfo(page.context().browser()?.version() || 'unknown', {
          width: combo.width,
          height: combo.height
        })
      }
    })
  })
}
