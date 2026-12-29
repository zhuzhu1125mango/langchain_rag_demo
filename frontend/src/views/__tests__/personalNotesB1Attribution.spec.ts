/**
 * B1 迟到保存统计归属回归：用发起时身份快照与发起日期，不写入响应结束时的账号或次日。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'

vi.mock('@/utils/axios', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() }
}))

import { api } from '@/utils/axios'
import { setAuthScope } from '@/utils/authScope'
import { trialJournalKey } from '@/utils/trialJournal'
import PersonalNotesView from '../PersonalNotesView.vue'

function deferred<T>() {
  let resolve!: (v: T) => void
  const promise = new Promise<T>((res) => { resolve = res })
  return { promise, resolve }
}

describe('B1 迟到保存统计归属', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date(2026, 11, 28, 23, 59, 58))
    localStorage.clear()
    vi.mocked(api.get).mockReset()
    vi.mocked(api.post).mockReset()
    setAuthScope('user-a')
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: query.includes('min-width: 1024px'), media: query, onchange: null,
      addEventListener: vi.fn(), removeEventListener: vi.fn(),
      addListener: vi.fn(), removeListener: vi.fn(), dispatchEvent: vi.fn()
    }))
    vi.mocked(api.get).mockImplementation(async (url: string) => {
      if (url === '/personal/notes') return { items: [], next_cursor: null, tz: 'Asia/Shanghai', range: { from: null, to: null } } as never
      throw new Error('unexpected get ' + url)
    })
  })

  afterEach(() => {
    setAuthScope(null)
    vi.restoreAllMocks()
    vi.useRealTimers()
    localStorage.clear()
  })

  it('A 发起保存→中途切到 B 且跨午夜→A 的迟到成功只记入 A 的发起日（12-28），不进 B 也不进 12-29，两类耗时均记录', async () => {
    const saveD = deferred<unknown>()
    vi.mocked(api.post).mockImplementation(((url: string) => {
      if (url === '/personal/notes') return saveD.promise
      return Promise.resolve({} as never)
    }) as never)

    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/personal/notes', component: PersonalNotesView }, { path: '/other', component: { template: '<div />' } }]
    })
    await router.push('/personal/notes')
    const wrapper = mount(PersonalNotesView, {
      global: { plugins: [router], stubs: { NoteTimeSheet: true, PersonalNoteMaterialPanel: true } }
    })
    await flushPromises()

    await wrapper.get('[data-testid="note-body"]').setValue('跨午夜归属测试正文')
    await wrapper.get('[data-testid="note-save"]').trigger('click')
    await vi.advanceTimersByTimeAsync(10)

    // 保存请求在途期间切账号并跨过午夜
    setAuthScope('user-b')
    vi.setSystemTime(new Date(2026, 11, 29, 0, 0, 3))
    saveD.resolve({
      note: { id: 'n-late', current_version: 1, created_at: '2026-12-28T15:59:58Z', updated_at: '2026-12-28T16:00:03Z', event_time: '2026-12-28T15:59:58Z', timezone: 'Asia/Shanghai', tags: [], space_key: 'personal', delete_state: 'active' },
      revision: { id: 'r-late', note_id: 'n-late', version: 1, parent_version: null, title: null, body: '跨午夜归属测试正文', event_time: '2026-12-28T15:59:58Z', timezone: 'Asia/Shanghai', tags: [], source: 'create', created_at: '2026-12-28T15:59:58Z' }
    })
    await flushPromises()

    const keyA = trialJournalKey('user-a')
    const rawA = localStorage.getItem(keyA)
    expect(rawA).toBeTruthy()
    const dayA = JSON.parse(rawA as string).days['2026-12-28']
    expect(dayA).toBeTruthy()
    expect(dayA.saveAttempts).toBe(1)
    expect(dayA.successCount).toBe(1)
    expect(dayA.durationsMs.length).toBe(1)
    expect(dayA.openToSaveDurationsMs.length).toBe(1)
    expect(JSON.parse(rawA as string).days['2026-12-29']).toBeUndefined()
    expect(localStorage.getItem(trialJournalKey('user-b'))).toBeNull()
    wrapper.unmount()
  })
})
