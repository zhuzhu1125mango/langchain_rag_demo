import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'

async function settle(): Promise<void> {
  await vi.advanceTimersByTimeAsync(0)
  await Promise.resolve()
}

vi.mock('@/utils/axios', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() }
}))

import { api } from '@/utils/axios'
import PersonalNoteMaterialPanel from '../PersonalNoteMaterialPanel.vue'

const corpus = [
  { note_id: 'n-shanghai', title: '跨零点素材', body: '上海29日凌晨正文', event_time: '2026-12-28T16:30:00Z', timezone: 'Asia/Shanghai', tags: ['素材'], version: 1 },
  { note_id: 'n-work', title: '工作素材', body: '工作复盘正文内容', event_time: '2026-12-27T09:00:00+08:00', timezone: 'Asia/Shanghai', tags: ['工作'], version: 1 }
]

function wordCount(t: string): number {
  return t.replace(/\s+/g, '').length
}

function fakeBackendSelection(body: Record<string, unknown>) {
  let items = corpus.map((c) => ({ ...c, char_count: c.body.length, non_ws_char_count: c.body.length, word_count: wordCount(c.body) }))
  const tags = (body.tags as string[] | undefined) || []
  if (tags.length) items = items.filter((i) => tags.some((t) => i.tags.includes(t)))
  const ex = (body.exclude_note_ids as string[] | undefined) || []
  items = items.filter((i) => !ex.includes(i.note_id))
  return {
    export_scope: 'selection', filter_timezone: String(body.timezone || 'UTC'),
    filters: { date: body.date || null, from: body.from || null, to: body.to || null, timezone: String(body.timezone || 'UTC'), tags, tag_mode: body.tag_mode || 'any', q: body.q || '' },
    excluded_note_ids: ex, item_count: items.length,
    total_word_count: items.reduce((a, b) => a + b.word_count, 0),
    total_char_count: items.reduce((a, b) => a + b.char_count, 0),
    total_non_ws_char_count: items.reduce((a, b) => a + b.non_ws_char_count, 0),
    word_count_definition: '字数 = 汉字字符数 + 英文/数字词数',
    selection_sha256: 'a1b2c3d4e5f6' + '0'.repeat(52),
    items
  }
}

describe('素材选集面板（预览/排除/导出一致性与手机焦点）', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    localStorage.clear()
    Object.defineProperty(URL, 'createObjectURL', { value: vi.fn(() => 'blob:mock'), configurable: true })
    Object.defineProperty(URL, 'revokeObjectURL', { value: vi.fn(), configurable: true })
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    const postMock = vi.mocked(api.post)
    postMock.mockImplementation((url: string, body?: unknown) => {
      const b = (body || {}) as Record<string, unknown>
      if (url === '/personal/notes/material-preview') {
        return Promise.resolve(fakeBackendSelection(b)) as never
      }
      if (String(url).startsWith('/personal/notes/material-export')) {
        const sel = fakeBackendSelection(b)
        if (String(url).includes('markdown')) return Promise.resolve(`选集 Markdown sha=${sel.selection_sha256} ${sel.items.map((i) => i.body).join('|')}`) as never
        return Promise.resolve({ format: 'json', mode: 'material_selection', ...sel }) as never
      }
      return Promise.reject(new Error(`unexpected url ${url}`)) as never
    })
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
    localStorage.clear()
  })

  async function openPanel(wrapper: ReturnType<typeof mount>) {
    await wrapper.get('[data-testid="material-panel-toggle"]').trigger('click')
    await settle()
  }

  it('预览展示筛选结果与字数；排除后条目正文消失；导出与最后成功预览参数完全一致', async () => {
    const wrapper = mount(PersonalNoteMaterialPanel, { attachTo: document.body })
    await openPanel(wrapper)

    expect(wrapper.find('[data-testid="material-preview-panel"]').text()).toContain('上海29日凌晨正文')
    expect(wrapper.find('[data-testid="material-preview-panel"]').text()).toContain('工作复盘正文内容')

    // 排除 n-work：防抖未跑时导出按钮立即禁用且点击不发导出请求
    await wrapper.get('[data-testid="material-exclude-n-work"]').trigger('click')
    expect((wrapper.get('[data-testid="export-selection-md"]').element as HTMLButtonElement).disabled).toBe(true)
    await wrapper.get('[data-testid="export-selection-md"]').trigger('click')
    const exportCallsBefore = vi.mocked(api.post).mock.calls.filter((c) => String(c[0]).includes('material-export'))
    expect(exportCallsBefore.length).toBe(0)

    await vi.advanceTimersByTimeAsync(250)
    await settle()
    expect(wrapper.find('[data-testid="material-preview-list"]').text()).not.toContain('工作复盘正文内容')
    expect(wrapper.find('[data-testid="material-preview-list"]').text()).toContain('上海29日凌晨正文')

    // 导出 Markdown：请求 body 必须与最后一次 preview 调用 body 完全一致
    const previewCalls = vi.mocked(api.post).mock.calls.filter((c) => c[0] === '/personal/notes/material-preview')
    const lastPreviewBody = previewCalls[previewCalls.length - 1][1]
    await wrapper.get('[data-testid="export-selection-md"]').trigger('click')
    await settle()
    const exportCalls = vi.mocked(api.post).mock.calls.filter((c) => String(c[0]).startsWith('/personal/notes/material-export'))
    expect(exportCalls.length).toBe(1)
    expect(exportCalls[0][1]).toEqual({
      ...(lastPreviewBody as Record<string, unknown>),
      expected_selection_sha256: 'a1b2c3d4e5f6' + '0'.repeat(52)
    })
    expect(String(exportCalls[0][0])).toContain('format=markdown')
    expect(wrapper.get('[data-testid="export-selection-status"]').text()).toContain('已导出选集素材 1 条')
    expect(wrapper.emitted('exported')?.[0]?.[0]).toMatchObject({ scope: 'selection', format: 'markdown', itemCount: 1 })

    // 恢复排除项后预览重新包含
    await wrapper.get('[data-testid="material-restore-n-work"]').trigger('click')
    await vi.advanceTimersByTimeAsync(250)
    await settle()
    expect(wrapper.find('[data-testid="material-preview-list"]').text()).toContain('工作复盘正文内容')
    wrapper.unmount()
  })

  it('手机触控高度 ≥44px、打开聚焦面板标题、Esc 关闭归还开关焦点；标签筛选触发刷新', async () => {
    const wrapper = mount(PersonalNoteMaterialPanel, { attachTo: document.body })
    const toggle = wrapper.get('[data-testid="material-panel-toggle"]')
    await toggle.trigger('click')
    await settle()
    expect(document.activeElement?.getAttribute('tabindex')).toBe('-1')
    for (const id of ['material-preview-refresh', 'export-selection-md', 'export-selection-json', 'material-tag-add']) {
      expect(wrapper.get(`[data-testid="${id}"]`).classes()).toContain('min-h-[44px]')
    }
    // 添加标签触发筛选预览
    await wrapper.get('[data-testid="material-tag-input"]').setValue('工作')
    await wrapper.get('[data-testid="material-tag-add"]').trigger('click')
    await vi.advanceTimersByTimeAsync(250)
    await settle()
    expect(wrapper.find('[data-testid="material-preview-list"]').text()).toContain('工作复盘正文内容')
    expect(wrapper.find('[data-testid="material-preview-list"]').text()).not.toContain('上海29日凌晨正文')

    // Esc 关闭面板归还焦点到开关
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await settle()
    expect(wrapper.find('[data-testid="material-panel"]').exists()).toBe(false)
    expect(document.activeElement?.getAttribute('data-testid')).toBe('material-panel-toggle')
    wrapper.unmount()
  })

  it('B2c 日期上界：to=9999-12-31 不生成溢出日期串（10000 年），按开放上界不传 to', async () => {
    const wrapper = mount(PersonalNoteMaterialPanel, { attachTo: document.body })
    await openPanel(wrapper)

    await wrapper.get('[data-testid="material-date-mode"]').setValue('range')
    await settle()
    const fromInput = wrapper.get('[data-testid="material-from"]')
    const toInput = wrapper.get('[data-testid="material-to"]')
    await fromInput.setValue('9999-12-30')
    await fromInput.trigger('change')
    await toInput.setValue('9999-12-31')
    await toInput.trigger('change')
    await vi.advanceTimersByTimeAsync(250)
    await settle()

    const calls = vi.mocked(api.post).mock.calls.filter((c) => c[0] === '/personal/notes/material-preview')
    const lastBody = calls[calls.length - 1][1] as Record<string, unknown>
    expect(lastBody.from).toBe('9999-12-30')
    expect(lastBody.to).toBeUndefined()
    expect(JSON.stringify(lastBody)).not.toContain('10000')
    expect(wrapper.find('[data-testid="material-error"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('七天自记 tab：切换只存数字与评分、不写正文；自动耗时事件同步刷新显示', async () => {
    const wrapper = mount(PersonalNoteMaterialPanel, { attachTo: document.body })
    await openPanel(wrapper)
    await wrapper.get('[data-testid="material-tab-trial"]').trigger('click')

    // 模拟 handleSave 埋点写入一次本地耗时
    const { recordSaveTiming, trialJournalKey } = await import('@/utils/trialJournal')
    recordSaveTiming(localStorage, trialJournalKey(null), 950, 'success')
    window.dispatchEvent(new CustomEvent('pn-trial-journal-changed'))
    await settle()
    expect(wrapper.get('[data-testid="trial-save-count"]').text()).toBe('1')
    expect(wrapper.get('[data-testid="trial-avg-ms"]').text()).toContain('950')

    await wrapper.get('[data-testid="trial-willing-4"]').trigger('click')
    await wrapper.get('[data-testid="trial-drop-reason"]').setValue('keyboard_focus')
    await wrapper.get('[data-testid="trial-note"]').setValue('软键盘需要下滑')
    await wrapper.get('[data-testid="trial-save-today"]').trigger('click')
    expect(wrapper.get('[data-testid="trial-status"]').text()).toContain('已保存在本机浏览器')
    const stored = Object.values(localStorage).join('|')
    expect(stored).toContain('keyboard_focus')
    expect(stored).not.toContain('上海29日凌晨正文')
    wrapper.unmount()
  })
})
