/**
 * B2b 回归（review-ea42911）：浏览器完全拒绝访问 localStorage（读取 window.localStorage 属性即抛
 * SecurityError）时——保存必须诚实提示"仅会话内存、未持久化"，保存与导出的记录必须是同一份
 * （刚保存/勾选的备注当天、跨日、跨账号均能导出），且默认导出仍不含手动备注与私人正文。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount, type VueWrapper } from '@vue/test-utils'

vi.mock('@/utils/axios', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() }
}))

import { api } from '@/utils/axios'
import { setAuthScope } from '@/utils/authScope'
import PersonalNoteMaterialPanel from '../PersonalNoteMaterialPanel.vue'

const PRIVATE_BODY = '私人随笔正文-绝不可出现在自记导出里'
const PRIVATE_TITLE = '私人标题-也不可导出'

const previewFixture = {
  mode: 'material_preview', export_scope: 'selection', filter_timezone: 'UTC',
  filters: { timezone: 'UTC', tags: [], tag_mode: 'any', q: '' },
  excluded_note_ids: [], item_count: 1, total_word_count: 10, total_char_count: 30, total_non_ws_char_count: 28,
  word_count_definition: '定义', selection_sha256: 'c'.repeat(64),
  items: [{
    note_id: 'n-secret', title: PRIVATE_TITLE, body: PRIVATE_BODY, event_time: '2026-12-28T00:00:00Z',
    timezone: 'UTC', tags: ['secret-tag'], version: 1, word_count: 10, char_count: 30, non_ws_char_count: 28
  }]
}

const downloadedBlobs: Blob[] = []
const originalLocalStorageDescriptor = Object.getOwnPropertyDescriptor(window, 'localStorage')

function blockLocalStorage(): void {
  Object.defineProperty(window, 'localStorage', {
    configurable: true,
    get() {
      throw new DOMException('Storage blocked', 'SecurityError')
    }
  })
}

function restoreLocalStorage(): void {
  if (originalLocalStorageDescriptor) {
    Object.defineProperty(window, 'localStorage', originalLocalStorageDescriptor)
  } else {
    delete (window as unknown as Record<string, unknown>).localStorage
  }
}

async function settle(): Promise<void> {
  await vi.advanceTimersByTimeAsync(0)
  for (let i = 0; i < 6; i++) await Promise.resolve()
}

async function openTrialTab(): Promise<VueWrapper> {
  const wrapper = mount(PersonalNoteMaterialPanel, { attachTo: document.body })
  await wrapper.get('[data-testid="material-panel-toggle"]').trigger('click')
  await settle()
  await wrapper.get('[data-testid="material-tab-trial"]').trigger('click')
  await settle()
  return wrapper
}

interface ExportedDay {
  note?: string
  willingness?: number | null
  dropReason?: string
  [key: string]: unknown
}

interface ExportedJournal {
  note_policy: string
  days: Record<string, ExportedDay>
}

async function latestExportJson(wrapper: VueWrapper): Promise<ExportedJournal> {
  await wrapper.get('[data-testid="trial-export-json"]').trigger('click')
  const blob = downloadedBlobs[downloadedBlobs.length - 1]
  return JSON.parse(await blob.text()) as ExportedJournal
}

describe('B2b 浏览器完全拒绝 localStorage 时的自记与导出', () => {
  beforeEach(() => {
    downloadedBlobs.length = 0
    vi.useFakeTimers()
    vi.setSystemTime(new Date(2026, 11, 28, 12, 0, 0))
    localStorage.clear()
    vi.mocked(api.post).mockReset()
    vi.mocked(api.post).mockImplementation(((url: string) => {
      if (url === '/personal/notes/material-preview') return Promise.resolve(previewFixture)
      return Promise.resolve(new Blob(['{}']))
    }) as never)
    Object.defineProperty(URL, 'createObjectURL', {
      value: vi.fn((b: Blob) => { downloadedBlobs.push(b); return 'blob:b2b' }), configurable: true
    })
    Object.defineProperty(URL, 'revokeObjectURL', { value: vi.fn(), configurable: true })
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  })

  afterEach(() => {
    restoreLocalStorage()
    setAuthScope(null)
    vi.restoreAllMocks()
    vi.useRealTimers()
  })

  it('完全拒绝访问：保存不再谎报成功；勾选备注后导出 JSON 含当天记录与备注；默认导出不含备注与正文', async () => {
    setAuthScope('b2b-case1')
    blockLocalStorage()
    const wrapper = await openTrialTab()
    await wrapper.get('[data-testid="trial-willing-4"]').trigger('click')
    await wrapper.get('[data-testid="trial-drop-reason"]').setValue('keyboard_focus')
    await wrapper.get('[data-testid="trial-note"]').setValue('synthetic-blocked-note')
    await wrapper.get('[data-testid="trial-save-today"]').trigger('click')
    await settle()

    const status = wrapper.get('[data-testid="trial-status"]').text()
    expect(status).toContain('未持久化')
    expect(status).toContain('会话内存')
    expect(status).not.toContain('已保存在本机')
    expect(status).toContain('（2026-12-28）')
    // 表单输入保留
    expect((wrapper.get('[data-testid="trial-note"]').element as HTMLTextAreaElement).value).toBe('synthetic-blocked-note')

    // 默认导出 JSON：days 与设置一致，但不含自由备注；也不含私人笔记正文/标题
    const def = await latestExportJson(wrapper)
    expect(Object.keys(def.days)).toEqual(['2026-12-28'])
    expect(def.note_policy).toBe('excluded_by_default')
    expect(def.days['2026-12-28'].willingness).toBe(4)
    expect(def.days['2026-12-28'].dropReason).toBe('keyboard_focus')
    expect(def.days['2026-12-28'].note).toBeUndefined()
    const defText = JSON.stringify(def)
    expect(defText).not.toContain('synthetic-blocked-note')
    expect(defText).not.toContain(PRIVATE_BODY)
    expect(defText).not.toContain(PRIVATE_TITLE)

    // 显式勾选备注后导出：同一份内存记录完整带出当天 note
    await wrapper.get('[data-testid="trial-include-note"]').setValue(true)
    const withNote = await latestExportJson(wrapper)
    expect(withNote.note_policy).toBe('include_manual_note_unredacted')
    expect(Object.keys(withNote.days)).toEqual(['2026-12-28'])
    expect(withNote.days['2026-12-28'].note).toBe('synthetic-blocked-note')
    expect(JSON.stringify(withNote)).not.toContain(PRIVATE_BODY)

    // CSV 导出同样来自同一份记录（默认不含备注）
    await wrapper.get('[data-testid="trial-include-note"]').setValue(false)
    await wrapper.get('[data-testid="trial-export-csv"]').trigger('click')
    const csvText = await downloadedBlobs[downloadedBlobs.length - 1].text()
    expect(csvText).toContain('2026-12-28')
    expect(csvText).toContain('keyboard_focus')
    expect(csvText).not.toContain('synthetic-blocked-note')
    wrapper.unmount()
  })

  it('完全拒绝访问 + 跨日：第一天的记录不会因第二天再次保存而丢失', async () => {
    setAuthScope('b2b-case2')
    blockLocalStorage()
    const wrapper = await openTrialTab()
    await wrapper.get('[data-testid="trial-note"]').setValue('d28-note')
    await wrapper.get('[data-testid="trial-save-today"]').trigger('click')
    await settle()

    vi.setSystemTime(new Date(2026, 11, 29, 0, 2, 0))
    window.dispatchEvent(new Event('focus'))
    await settle()
    expect(wrapper.get('[data-testid="trial-today-key"]').text()).toBe('2026-12-29')
    await wrapper.get('[data-testid="trial-note"]').setValue('d29-note')
    await wrapper.get('[data-testid="trial-save-today"]').trigger('click')
    await settle()
    expect(wrapper.get('[data-testid="trial-status"]').text()).toContain('（2026-12-29）')

    await wrapper.get('[data-testid="trial-include-note"]').setValue(true)
    const out = await latestExportJson(wrapper)
    expect(Object.keys(out.days).sort()).toEqual(['2026-12-28', '2026-12-29'])
    expect(out.days['2026-12-28'].note).toBe('d28-note')
    expect(out.days['2026-12-29'].note).toBe('d29-note')
    wrapper.unmount()
  })

  it('完全拒绝访问 + 跨账号：会话内存按账号隔离，换号后看不到上一账号记录，切回仍各自独立', async () => {
    setAuthScope('b2b-case3-a')
    blockLocalStorage()
    const wA = await openTrialTab()
    await wA.get('[data-testid="trial-willing-5"]').trigger('click')
    await wA.get('[data-testid="trial-note"]').setValue('user-a-note')
    await wA.get('[data-testid="trial-save-today"]').trigger('click')
    await settle()
    wA.unmount()

    setAuthScope('b2b-case3-b')
    const wB = await openTrialTab()
    // B 未保存前导出为空
    const emptyB = await latestExportJson(wB)
    expect(emptyB.days).toEqual({})
    await wB.get('[data-testid="trial-willing-3"]').trigger('click')
    await wB.get('[data-testid="trial-note"]').setValue('user-b-note')
    await wB.get('[data-testid="trial-save-today"]').trigger('click')
    await settle()
    await wB.get('[data-testid="trial-include-note"]').setValue(true)
    const outB = await latestExportJson(wB)
    expect(Object.keys(outB.days)).toEqual(['2026-12-28'])
    expect(outB.days['2026-12-28'].note).toBe('user-b-note')
    expect(outB.days['2026-12-28'].willingness).toBe(3)
    expect(JSON.stringify(outB)).not.toContain('user-a-note')
    wB.unmount()

    // 切回账号 A：记录仍在且只有 A 的内容
    setAuthScope('b2b-case3-a')
    const wA2 = await openTrialTab()
    await wA2.get('[data-testid="trial-include-note"]').setValue(true)
    const outA = await latestExportJson(wA2)
    expect(Object.keys(outA.days)).toEqual(['2026-12-28'])
    expect(outA.days['2026-12-28'].note).toBe('user-a-note')
    expect(outA.days['2026-12-28'].willingness).toBe(5)
    expect(JSON.stringify(outA)).not.toContain('user-b-note')
    wA2.unmount()
  })

  it('正常模式回归：可持久化时仍显示已保存在本机 localStorage，并写入对应账号键', async () => {
    setAuthScope('b2b-case4')
    const wrapper = await openTrialTab()
    await wrapper.get('[data-testid="trial-note"]').setValue('normal-note')
    await wrapper.get('[data-testid="trial-save-today"]').trigger('click')
    await settle()
    expect(wrapper.get('[data-testid="trial-status"]').text()).toContain('已保存在本机浏览器 localStorage')
    const raw = localStorage.getItem('p1_03_trial_journal_v1:b2b-case4') || ''
    expect(raw).toContain('normal-note')
    await wrapper.get('[data-testid="trial-include-note"]').setValue(true)
    const out = await latestExportJson(wrapper)
    expect(out.days['2026-12-28'].note).toBe('normal-note')
    wrapper.unmount()
  })
})