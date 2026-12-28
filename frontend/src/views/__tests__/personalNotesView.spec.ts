import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import { defineComponent } from 'vue'

vi.mock('@/utils/axios', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn()
  }
}))

import { api } from '@/utils/axios'
import PersonalNotesView from '../PersonalNotesView.vue'
import { setAuthScope } from '@/utils/authScope'

const mockedGet = vi.mocked(api.get)
const mockedPost = vi.mocked(api.post)
const mockedPatch = vi.mocked(api.patch)
const mockedDelete = vi.mocked(api.delete)

function revision(overrides: Record<string, unknown> = {}) {
  return {
    id: 'rev-1',
    note_id: 'note-1',
    version: 1,
    parent_version: null,
    title: null,
    body: '第一段正文',
    event_time: '2026-12-27T15:40:00.000Z',
    timezone: 'Asia/Shanghai',
    tags: [],
    source: 'create',
    created_at: '2026-12-27T15:41:00.000Z',
    ...overrides
  }
}

function activeDetail(overrides: Record<string, unknown> = {}) {
  const rev = revision(overrides)
  return {
    note: {
      id: 'note-1',
      space_key: 'personal',
      current_version: 1,
      created_at: '2026-12-27T15:41:00.000Z',
      updated_at: '2026-12-27T15:41:00.000Z',
      delete_state: 'active'
    },
    current_revision: rev,
    revisions: [
      {
        version: rev.version,
        parent_version: null,
        title: rev.title,
        event_time: rev.event_time,
        timezone: rev.timezone,
        tags: rev.tags,
        source: rev.source,
        created_at: rev.created_at,
        content_chars: rev.body.length
      }
    ]
  }
}

function emptyList() {
  return { items: [], next_cursor: null, tz: 'Asia/Shanghai', range: { from: null, to: null } }
}

function mountView() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/personal/notes', name: 'PersonalNotes', component: PersonalNotesView }]
  })
  router.push('/personal/notes')
  return mount(PersonalNotesView, {
    global: {
      plugins: [router],
      stubs: {
        NoteTimeSheet: {
          props: ['open', 'eventTimeIso', 'timezone', 'tags'],
          template: '<div data-testid="stub-time-sheet" :data-open="String(open)"></div>'
        }
      }
    }
  })
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

beforeEach(() => {
  vi.clearAllMocks()
  setAuthScope('user-a')
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: query.includes('min-width: 1024px') ? true : false,
    media: query,
    onchange: null,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    addListener: vi.fn(),
    removeListener: vi.fn(),
    dispatchEvent: vi.fn()
  }))
  mockedGet.mockImplementation(async (url: string) => {
    if (url === '/personal/notes') return emptyList() as never
    throw new Error('unexpected get ' + url)
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('PersonalNotesView 保存状态机与隐私保护', () => {
  it('保存期间继续编辑：旧请求成功后新修改仍保持未保存，不误标已保存', async () => {
    const wrapper = mountView()
    await flushPromises()
    await wrapper.get('[data-testid="note-body"]').setValue('第一段正文')
    expect(wrapper.get('[data-testid="note-save-status"]').text()).toContain('未保存')

    const createDeferred = deferred<unknown>()
    mockedPost.mockReturnValue(createDeferred.promise as never)
    await wrapper.get('[data-testid="note-save"]').trigger('click')
    expect(wrapper.get('[data-testid="note-save-status"]').text()).toContain('保存中')
    const postCall = mockedPost.mock.calls[0]
    expect(postCall[0]).toBe('/personal/notes')
    const payload = postCall[1] as Record<string, unknown>
    expect(payload.body).toBe('第一段正文')
    expect(String(payload.client_request_id)).toMatch(/^pn-/)

    // 保存尚未返回时继续写
    await wrapper.get('[data-testid="note-body"]').setValue('第一段正文 + 保存期间继续写的第二段')
    expect(wrapper.get('[data-testid="note-save-status"]').text()).toContain('保存中')

    // 服务端成功落盘旧快照
    mockedPost.mockResolvedValueOnce(undefined as never)
    createDeferred.resolve({
      note: {
        id: 'note-1',
        space_key: 'personal',
        current_version: 1,
        created_at: '2026-12-27T15:41:00.000Z',
        updated_at: '2026-12-27T15:41:00.000Z',
        delete_state: 'active'
      },
      revision: revision({ body: '第一段正文' })
    })
    await flushPromises()
    expect(wrapper.get('[data-testid="note-save-bar"]').attributes('data-save-state')).toBe('unsaved')
    expect(wrapper.get('[data-testid="note-save-status"]').text()).toContain('未保存')
    expect((wrapper.get('[data-testid="note-body"]').element as HTMLTextAreaElement).value).toBe(
      '第一段正文 + 保存期间继续写的第二段'
    )
    // 再次保存使用新的请求标识 + 基于服务端版本 1 的 PATCH
    const patchDeferred = deferred<unknown>()
    mockedPatch.mockReturnValue(patchDeferred.promise as never)
    await wrapper.get('[data-testid="note-save"]').trigger('click')
    const patchCall = mockedPatch.mock.calls[0]
    expect(patchCall[0]).toBe('/personal/notes/note-1')
    const patchPayload = patchCall[1] as Record<string, unknown>
    expect(patchPayload.expected_version).toBe(1)
    expect(patchPayload.body).toBe('第一段正文 + 保存期间继续写的第二段')
    expect(patchPayload.client_request_id).not.toBe(payload.client_request_id)
    patchDeferred.resolve({
      note: {
        id: 'note-1',
        space_key: 'personal',
        current_version: 2,
        created_at: '2026-12-27T15:41:00.000Z',
        updated_at: '2026-12-27T15:42:00.000Z',
        delete_state: 'active'
      },
      revision: revision({ id: 'rev-2', version: 2, parent_version: 1, body: '第一段正文 + 保存期间继续写的第二段' })
    })
    await flushPromises()
    expect(wrapper.get('[data-testid="note-save-bar"]').attributes('data-save-state')).toBe('saved')
    wrapper.unmount()
  })

  it('版本冲突：保留草稿并基于服务端最新版本显式重试', async () => {
    mockedGet.mockImplementation(async (url: string) => {
      if (url === '/personal/notes') {
        return {
          items: [
            {
              id: 'note-1',
              title: null,
              event_time: '2026-12-27T15:40:00.000Z',
              timezone: 'Asia/Shanghai',
              tags: [],
              current_version: 1,
              delete_state: 'active'
            }
          ],
          next_cursor: null,
          tz: 'Asia/Shanghai',
          range: { from: null, to: null }
        } as never
      }
      if (url === '/personal/notes/note-1') return activeDetail() as never
      throw new Error('unexpected ' + url)
    })
    const wrapper = mountView()
    await flushPromises()
    await wrapper.get('[data-testid="note-timeline-item-note-1"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="note-reader-edit"]').trigger('click')
    await wrapper.get('[data-testid="note-body"]').setValue('我的新修改')
    mockedPatch.mockRejectedValueOnce({
      response: { status: 409, data: { detail: { code: 'version_conflict', current_version: 2, updated_at: '2026-12-27T16:00:00Z' } } }
    })
    await wrapper.get('[data-testid="note-save"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="note-conflict-banner"]').exists()).toBe(true)
    expect((wrapper.get('[data-testid="note-body"]').element as HTMLTextAreaElement).value).toBe('我的新修改')
    await wrapper.get('[data-testid="note-conflict-keep"]').trigger('click')
    expect(wrapper.find('[data-testid="note-conflict-banner"]').exists()).toBe(false)

    const patchDeferred = deferred<unknown>()
    mockedPatch.mockReturnValue(patchDeferred.promise as never)
    await wrapper.get('[data-testid="note-save"]').trigger('click')
    const payload = mockedPatch.mock.calls.at(-1)?.[1] as Record<string, unknown>
    expect(payload.expected_version).toBe(2)
    expect(payload.body).toBe('我的新修改')
    patchDeferred.resolve({
      note: {
        id: 'note-1',
        space_key: 'personal',
        current_version: 3,
        created_at: '2026-12-27T15:41:00.000Z',
        updated_at: '2026-12-27T16:01:00.000Z',
        delete_state: 'active'
      },
      revision: revision({ id: 'rev-3', version: 3, parent_version: 2, body: '我的新修改' })
    })
    await flushPromises()
    wrapper.unmount()
  })

  it('彻底删除后来源定位显示不可用，正文不再展示', async () => {
    mockedGet.mockImplementation(async (url: string) => {
      if (url === '/personal/notes') {
        return {
          items: [
            {
              id: 'note-1',
              title: '标题',
              event_time: '2026-12-27T15:40:00.000Z',
              timezone: 'Asia/Shanghai',
              tags: ['周记'],
              current_version: 1,
              delete_state: 'active'
            }
          ],
          next_cursor: null,
          tz: 'Asia/Shanghai',
          range: { from: null, to: null }
        } as never
      }
      if (url === '/personal/notes/note-1') {
        return activeDetail({ title: '标题', tags: ['周记'] }) as never
      }
      throw new Error('unexpected ' + url)
    })
    const wrapper = mountView()
    await flushPromises()
    await wrapper.get('[data-testid="note-timeline-item-note-1"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="note-source-chip-0"]').trigger('click')
    expect(wrapper.find('[data-testid="note-source-panel"]').exists()).toBe(true)

    mockedDelete.mockResolvedValueOnce({ note_id: 'note-1', delete_state: 'deleted', purged: true } as never)
    await wrapper.get('[data-testid="note-reader-delete"]').trigger('click')
    await flushPromises()
    const permanentButton = document.querySelector('[data-testid="note-delete-permanent"]') as HTMLButtonElement
    expect(permanentButton).toBeTruthy()
    permanentButton.click()
    await flushPromises()
    expect(wrapper.find('[data-testid="note-missing-state"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="note-source-unavailable"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="note-reader"]').text()).not.toContain('第一段正文')
    wrapper.unmount()
  })

  it('账号切换立即清空草稿/列表并丢弃旧账号迟到响应', async () => {
    const oldListDeferred = deferred<unknown>()
    mockedGet.mockReturnValueOnce(oldListDeferred.promise as never)
    const wrapper = mountView()
    await flushPromises()
    await wrapper.get('[data-testid="note-body"]').setValue('甲账号的未保存正文')

    // 甲的列表请求仍在途时切换到乙：清空草稿与列表，并发出乙的新请求
    setAuthScope('user-b')
    await flushPromises()
    expect((wrapper.get('[data-testid="note-body"]').element as HTMLTextAreaElement).value).toBe('')
    expect(wrapper.findAll('[data-testid^="note-timeline-item-"]').length).toBe(0)

    // 甲账号迟到响应不得回填到乙账号
    oldListDeferred.resolve({
      items: [
        { id: 'a-note', title: '甲的随笔', event_time: '2026-12-27T15:40:00.000Z', timezone: 'Asia/Shanghai', tags: [], current_version: 1, delete_state: 'active' }
      ],
      next_cursor: null,
      tz: 'Asia/Shanghai',
      range: { from: null, to: null }
    })
    await flushPromises()
    expect(wrapper.findAll('[data-testid^="note-timeline-item-"]').length).toBe(0)
    wrapper.unmount()
  })
})
