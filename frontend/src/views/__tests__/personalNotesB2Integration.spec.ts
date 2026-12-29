import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'

vi.mock('@/utils/axios', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() }
}))

import { api } from '@/utils/axios'
import PersonalNotesView from '../PersonalNotesView.vue'
import { setAuthScope } from '@/utils/authScope'
import { trialJournalKey } from '@/utils/trialJournal'

function mountView() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/personal/notes', name: 'PersonalNotes', component: PersonalNotesView }]
  })
  router.push('/personal/notes')
  return mount(PersonalNotesView, {
    global: { plugins: [router], stubs: { NoteTimeSheet: { template: '<div />' } } }
  })
}

describe('P1-03 B2 视图集成：整库/选集区分、保存耗时自记与账号隔离', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    localStorage.clear()
    setAuthScope('user-a')
    Object.defineProperty(URL, 'createObjectURL', { value: vi.fn(() => 'blob:mock'), configurable: true })
    Object.defineProperty(URL, 'revokeObjectURL', { value: vi.fn(), configurable: true })
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: false, media: query, onchange: null,
      addListener: () => {}, removeListener: () => {}, addEventListener: () => {}, removeEventListener: () => {}, dispatchEvent: () => false
    }))
    vi.mocked(api.get).mockImplementation((url: string) => {
      if (url === '/personal/notes') return Promise.resolve({ items: [], next_cursor: null, tz: 'Asia/Shanghai', range: { from: null, to: null } }) as never
      if (url === '/personal/notes/export') return Promise.resolve(new Blob(['{}'])) as never
      return Promise.resolve({}) as never
    })
  })

  afterEach(() => {
    vi.restoreAllMocks()
    localStorage.clear()
  })

  it('整库导出按钮显式传 scope=library，选集面板打开才请求预览', async () => {
    const detail = {
      note: { id: 'note-1', space_key: 'personal', current_version: 1, created_at: '2026-12-29T00:00:00Z', updated_at: '2026-12-29T00:00:00Z', delete_state: 'active' },
      current_revision: { id: 'r1', note_id: 'note-1', version: 1, parent_version: null, title: '合成标题', body: '合成正文', event_time: '2026-12-29T00:00:00Z', timezone: 'UTC', tags: [], source: 'create', created_at: '2026-12-29T00:00:00Z' },
      revisions: []
    }
    vi.mocked(api.get).mockImplementation((url: string) => {
      if (url === '/personal/notes') {
        return Promise.resolve({ items: [{ id: 'note-1', title: '合成标题', preview: '合成', event_time: '2026-12-29T00:00:00Z', timezone: 'UTC', tags: [], current_version: 1, created_at: '2026-12-29T00:00:00Z', updated_at: '2026-12-29T00:00:00Z' }], next_cursor: null, tz: 'UTC', range: { from: null, to: null } }) as never
      }
      if (url === '/personal/notes/note-1') return Promise.resolve(detail) as never
      if (url === '/personal/notes/export') return Promise.resolve(new Blob(['{}'])) as never
      return Promise.resolve({}) as never
    })
    const wrapper = mountView()
    await flushPromises()
    expect(vi.mocked(api.post)).not.toHaveBeenCalled()

    await wrapper.get('[data-testid="note-timeline-item-note-1"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="note-export-json"]').trigger('click')
    await flushPromises()
    const exportGet = vi.mocked(api.get).mock.calls.find((c) => c[0] === '/personal/notes/export')
    expect(exportGet).toBeTruthy()
    expect((exportGet?.[1] as { params: Record<string, unknown> }).params).toMatchObject({ format: 'json', scope: 'library' })

    // 打开选集面板才调预览接口，且走 /material-preview（不走 /export）
    await wrapper.get('[data-testid="material-panel-toggle"]').trigger('click')
    await flushPromises()
    expect(vi.mocked(api.post).mock.calls.some((c) => c[0] === '/personal/notes/material-preview')).toBe(true)
    wrapper.unmount()
  })

  it('保存成功自动记录本地保存耗时且 JSON 不含正文；切换账号重建选集面板清空旧预览', async () => {
    vi.mocked(api.post).mockImplementation((url: string) => {
      if (url === '/personal/notes') {
        return Promise.resolve({
          note: { id: 'note-new', space_key: 'personal', current_version: 1, delete_state: 'active' },
          revision: { id: 'r1', note_id: 'note-new', version: 1, parent_version: null, title: '合成', body: '敏感私人正文绝不应入库自记', event_time: '2026-12-29T01:00:00Z', timezone: 'UTC', tags: [], source: 'create' }
        }) as never
      }
      if (url === '/personal/notes/material-preview') {
        return Promise.resolve({
          export_scope: 'selection', filter_timezone: 'UTC', filters: {}, excluded_note_ids: [],
          item_count: 1, total_word_count: 4, total_char_count: 4, total_non_ws_char_count: 4,
          word_count_definition: 'x', selection_sha256: 'b'.repeat(64),
          items: [{ note_id: 'old-acc-note', title: '甲账号预览标题', body: '甲账号预览正文标记', version: 1, event_time: '2026-12-29T00:00:00Z', timezone: 'UTC', tags: [], word_count: 4, char_count: 4, non_ws_char_count: 4 }]
        }) as never
      }
      return Promise.resolve({}) as never
    })

    const wrapper = mountView()
    await flushPromises()
    await wrapper.get('[data-testid="note-body"]').setValue('敏感私人正文绝不应入库自记')
    await wrapper.get('[data-testid="note-save"]').trigger('click')
    await flushPromises()

    const rawA = localStorage.getItem(trialJournalKey('user-a')) || ''
    expect(rawA).not.toBe('')
    expect(rawA).not.toContain('敏感私人正文')
    const parsed = JSON.parse(rawA)
    const days = Object.values(parsed.days) as Array<{ saveAttempts: number; durationsMs: number[] }>
    expect(days[0].saveAttempts).toBe(1)
    expect(typeof days[0].durationsMs[0]).toBe('number')

    // 打开选集面板后预览出现甲的私有正文；切账号后立即重建并清空
    await wrapper.get('[data-testid="material-panel-toggle"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="material-preview-list"]').text()).toContain('甲账号预览正文标记')

    setAuthScope('user-b')
    await flushPromises()
    // 新面板因 :key 变化重建，默认收起且不含甲账号预览正文
    expect(wrapper.find('[data-testid="material-panel"]').exists()).toBe(false)
    expect(wrapper.html()).not.toContain('甲账号预览正文标记')
    expect(localStorage.getItem(trialJournalKey('user-b'))).toBeNull()
    wrapper.unmount()
  })
})
