/**
 * B1 面板七天自记回归：跨午夜归属、localStorage 写入失败诚实提示与内存导出、默认导出不含备注。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount, type VueWrapper } from '@vue/test-utils'

vi.mock('@/utils/axios', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() }
}))

import { api } from '@/utils/axios'
import PersonalNoteMaterialPanel from '../PersonalNoteMaterialPanel.vue'

const previewFixture = {
  mode: 'material_preview', export_scope: 'selection', filter_timezone: 'UTC',
  filters: { timezone: 'UTC', tags: [], tag_mode: 'any', q: '' },
  excluded_note_ids: [], item_count: 0, total_word_count: 0, total_char_count: 0, total_non_ws_char_count: 0,
  word_count_definition: '定义', selection_sha256: 'c'.repeat(64), items: []
}

const downloadedBlobs: Blob[] = []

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

describe('B1 七天自记面板可靠性', () => {
  beforeEach(() => {
    downloadedBlobs.length = 0
    vi.useFakeTimers()
    vi.setSystemTime(new Date(2026, 11, 28, 23, 58, 0))
    localStorage.clear()
    vi.mocked(api.post).mockReset()
    vi.mocked(api.post).mockImplementation(((url: string) => {
      if (url === '/personal/notes/material-preview') return Promise.resolve(previewFixture)
      return Promise.resolve(new Blob(['{}']))
    }) as never)
    Object.defineProperty(URL, 'createObjectURL', {
      value: vi.fn((b: Blob) => { downloadedBlobs.push(b); return 'blob:j' }), configurable: true
    })
    Object.defineProperty(URL, 'revokeObjectURL', { value: vi.fn(), configurable: true })
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  })

  afterEach(() => {
    vi.restoreAllMocks()
    vi.useRealTimers()
    localStorage.clear()
  })

  it('跨午夜后手动保存写入新日期（29 日）而非组件挂载时的昨日（28 日），且窗口 focus 刷新当天显示并重置表单', async () => {
    const wrapper = await openTrialTab()
    expect(wrapper.get('[data-testid="trial-today-key"]').text()).toBe('2026-12-28')
    await wrapper.get('[data-testid="trial-note"]').setValue('昨日草稿输入')
    // 直接跨到 29 日（未触发 focus），点击保存也不覆盖 28 日
    vi.setSystemTime(new Date(2026, 11, 29, 0, 1, 0))
    await wrapper.get('[data-testid="trial-note"]').setValue('29日凌晨备注')
    await wrapper.get('[data-testid="trial-save-today"]').trigger('click')
    expect(wrapper.get('[data-testid="trial-today-key"]').text()).toBe('2026-12-29')
    expect(wrapper.get('[data-testid="trial-status"]').text()).toContain('（2026-12-29）')
    const raw = localStorage.getItem('p1_03_trial_journal_v1:local') || ''
    const parsed = JSON.parse(raw)
    expect(parsed.days['2026-12-28']).toBeUndefined()
    expect(parsed.days['2026-12-29'].note).toBe('29日凌晨备注')

    // 再改输入后跨到次日并触发 focus（窗口恢复）：自动重置当日输入避免把前日备注带过去覆盖
    await wrapper.get('[data-testid="trial-note"]').setValue('29日临时未存文字')
    vi.setSystemTime(new Date(2026, 11, 30, 0, 5, 0))
    window.dispatchEvent(new Event('focus'))
    await settle()
    expect(wrapper.get('[data-testid="trial-today-key"]').text()).toBe('2026-12-30')
    expect((wrapper.get('[data-testid="trial-note"]').element as HTMLTextAreaElement).value).toBe('')
    wrapper.unmount()
  })

  it('localStorage.setItem 拒绝写入：显示明确未持久化告警而非“已保存”，保留输入且可导出当前内存记录', async () => {
    const wrapper = await openTrialTab()
    await wrapper.get('[data-testid="trial-willing-4"]').trigger('click')
    await wrapper.get('[data-testid="trial-drop-reason"]').setValue('keyboard_focus')
    await wrapper.get('[data-testid="trial-note"]').setValue('synthetic-storage-fail-note')

    vi.spyOn(Storage.prototype, 'setItem').mockImplementation((k: string) => {
      if (k.startsWith('p1_03_trial_journal')) throw new Error('test unavailable')
    })
    await wrapper.get('[data-testid="trial-save-today"]').trigger('click')

    expect(wrapper.get('[data-testid="trial-status"]').text()).toContain('本机存储写入失败')
    expect(wrapper.get('[data-testid="trial-status"]').text()).toContain('未持久化')
    expect(wrapper.get('[data-testid="trial-status"]').text()).not.toContain('已保存在本机')
    expect((wrapper.get('[data-testid="trial-note"]').element as HTMLTextAreaElement).value).toBe('synthetic-storage-fail-note')
    expect(localStorage.getItem('p1_03_trial_journal_v1:local')).toBeNull()

    // 默认导出：导出内存镜像统计，但不含自由备注
    await wrapper.get('[data-testid="trial-export-csv"]').trigger('click')
    const csvBlob = downloadedBlobs[downloadedBlobs.length - 1]
    const csvText = await csvBlob.text()
    expect(csvText).toContain('2026-12-28')
    expect(csvText).toContain('keyboard_focus')
    expect(csvText).not.toContain('synthetic-storage-fail-note')

    // 显式勾选包含备注后才出现备注内容
    await wrapper.get('[data-testid="trial-include-note"]').setValue(true)
    await wrapper.get('[data-testid="trial-export-csv"]').trigger('click')
    const csv2 = await downloadedBlobs[downloadedBlobs.length - 1].text()
    expect(csv2).toContain('synthetic-storage-fail-note')
    wrapper.unmount()
  })
})
