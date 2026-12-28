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
    routes: [
      { path: '/personal/notes', name: 'PersonalNotes', component: PersonalNotesView },
      { path: '/other', name: 'Other', component: { template: '<div>other</div>' } }
    ]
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


function guardEl(): HTMLElement | null {
  return document.querySelector('[data-testid="note-leave-confirm"]')
}
function clickByTestId(testId: string): void {
  const el = document.querySelector(`[data-testid="${testId}"]`) as HTMLElement | null
  if (!el) throw new Error('missing element ' + testId)
  el.click()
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
  vi.resetAllMocks()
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

function listWithNoteOne() {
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
  }
}

function mockListAndDetail(detailOverrides: Record<string, unknown> = {}, revisionFetch?: Record<number, unknown>) {
  mockedGet.mockImplementation(async (url: string) => {
    if (url === '/personal/notes') return listWithNoteOne() as never
    if (url === '/personal/notes/note-1') return activeDetail(detailOverrides) as never
    const revMatch = url.match(/^\/personal\/notes\/note-1\/revisions\/(\d+)$/)
    if (revMatch && revisionFetch) {
      const rev = revisionFetch[Number(revMatch[1])]
      if (rev) return rev as never
    }
    throw new Error('unexpected get ' + url)
  })
}

describe('P1-02a 未保存草稿统一保护', () => {
  it('只读浏览不丢草稿；切换编辑出现确认，可继续编辑、放弃或先保存再切换', async () => {
    mockListAndDetail()
    const wrapper = mountView()
    await flushPromises()
    await wrapper.get('[data-testid="note-body"]').setValue('我的新草稿')

    // 只读浏览其他随笔：草稿仍在
    await wrapper.get('[data-testid="note-timeline-item-note-1"]').trigger('click')
    await flushPromises()
    expect((wrapper.get('[data-testid="note-body"]').element as HTMLTextAreaElement).value).toBe('我的新草稿')

    // 点击编辑：必须确认
    await wrapper.get('[data-testid="note-reader-edit"]').trigger('click')
    expect(guardEl()).toBeTruthy()
    // 继续编辑：保留原草稿并回到编辑区
    clickByTestId('note-leave-cancel'); await flushPromises()
    expect(guardEl()).toBeNull()
    expect((wrapper.get('[data-testid="note-body"]').element as HTMLTextAreaElement).value).toBe('我的新草稿')

    // 再次切换并放弃：载入目标随笔
    await wrapper.get('[data-testid="note-timeline-item-note-1"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="note-reader-edit"]').trigger('click')
    clickByTestId('note-leave-confirm-button'); await flushPromises()
    await flushPromises()
    expect((wrapper.get('[data-testid="note-body"]').element as HTMLTextAreaElement).value).toBe('第一段正文')
    expect(wrapper.get('[data-testid="note-save-bar"]').attributes('data-save-state')).toBe('saved')
    wrapper.unmount()
  })

  it('先保存再切换：新草稿保存成功后自动切到目标随笔编辑', async () => {
    mockListAndDetail()
    mockedPost.mockResolvedValueOnce({
      note: {
        id: 'note-new',
        space_key: 'personal',
        current_version: 1,
        created_at: '2026-12-27T15:41:00.000Z',
        updated_at: '2026-12-27T15:41:00.000Z',
        delete_state: 'active'
      },
      revision: revision({ id: 'rev-new', note_id: 'note-new', body: '先保存的新草稿' })
    } as never)
    const wrapper = mountView()
    await flushPromises()
    await wrapper.get('[data-testid="note-body"]').setValue('先保存的新草稿')
    await wrapper.get('[data-testid="note-timeline-item-note-1"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="note-reader-edit"]').trigger('click')
    clickByTestId('note-leave-save'); await flushPromises()
    await flushPromises()
    const payload = mockedPost.mock.calls[0][1] as Record<string, unknown>
    expect(payload.body).toBe('先保存的新草稿')
    expect((wrapper.get('[data-testid="note-body"]').element as HTMLTextAreaElement).value).toBe('第一段正文')
    expect(wrapper.find('[data-testid="note-save-error"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('编辑历史版本也受保护；仅修改标题同样触发保护', async () => {
    mockListAndDetail({}, { 1: revision({ id: 'rev-old', version: 1, body: '历史正文', source: 'edit' }) })
    mockedGet.mockImplementation(async (url: string) => {
      if (url === '/personal/notes') return listWithNoteOne() as never
      if (url === '/personal/notes/note-1') {
        const base = activeDetail({ id: 'rev-2', version: 2, body: '当前正文', parent_version: 1, source: 'edit' })
        base.note.current_version = 2
        base.revisions = [
          {
            version: 2,
            parent_version: 1,
            title: null,
            event_time: '2026-12-27T15:40:00.000Z',
            timezone: 'Asia/Shanghai',
            tags: [],
            source: 'edit',
            created_at: '2026-12-27T15:42:00.000Z',
            content_chars: 4
          },
          {
            version: 1,
            parent_version: null,
            title: null,
            event_time: '2026-12-27T15:40:00.000Z',
            timezone: 'Asia/Shanghai',
            tags: [],
            source: 'create',
            created_at: '2026-12-27T15:41:00.000Z',
            content_chars: 4
          }
        ]
        return base as never
      }
      if (url === '/personal/notes/note-1/revisions/1') {
        return revision({ id: 'rev-old', version: 1, body: '历史正文', source: 'edit' }) as never
      }
      throw new Error('unexpected get ' + url)
    })
    const wrapper = mountView()
    await flushPromises()
    // 新建草稿 -> 浏览 note-1 -> 查看历史版本 -> 作为草稿编辑：应确认
    await wrapper.get('[data-testid="note-body"]').setValue('未保存草稿A')
    await wrapper.get('[data-testid="note-timeline-item-note-1"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="note-revision-item-1"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="note-history-edit"]').trigger('click')
    expect(guardEl()).toBeTruthy()
    clickByTestId('note-leave-cancel'); await flushPromises()
    expect((wrapper.get('[data-testid="note-body"]').element as HTMLTextAreaElement).value).toBe('未保存草稿A')

    // 编辑同一随笔后取消回编辑区，草稿仍在
    await wrapper.get('[data-testid="note-reader-edit"]').trigger('click')
    clickByTestId('note-leave-confirm-button'); await flushPromises()
    await flushPromises()
    expect((wrapper.get('[data-testid="note-body"]').element as HTMLTextAreaElement).value).toBe('当前正文')
    // 仅修改标题：也视为未保存修改，点新建需确认
    await wrapper.get('[data-testid="note-title-toggle"]').trigger('click')
    await wrapper.get('[data-testid="note-title-input"]').setValue('只改标题')
    expect(wrapper.get('[data-testid="note-save-bar"]').attributes('data-save-state')).toBe('unsaved')
    await wrapper.get('[data-testid="note-new-button"]').trigger('click')
    expect(guardEl()).toBeTruthy()
    clickByTestId('note-leave-cancel'); await flushPromises()
    expect((wrapper.get('[data-testid="note-title-input"]').element as HTMLInputElement).value).toBe('只改标题')
    expect((wrapper.get('[data-testid="note-body"]').element as HTMLTextAreaElement).value).toBe('当前正文')
    wrapper.unmount()
  })

  it('保存期间切换目标：确认后等待保存完成再切换', async () => {
    mockListAndDetail()
    const postDeferred = deferred<unknown>()
    mockedPost.mockReturnValue(postDeferred.promise as never)
    const wrapper = mountView()
    await flushPromises()
    await wrapper.get('[data-testid="note-body"]').setValue('保存中的草稿')
    await wrapper.get('[data-testid="note-save"]').trigger('click')
    expect(wrapper.get('[data-testid="note-save-status"]').text()).toContain('保存中')
    await wrapper.get('[data-testid="note-timeline-item-note-1"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="note-reader-edit"]').trigger('click')
    expect(guardEl()).toBeTruthy()
    clickByTestId('note-leave-save'); await flushPromises()
    postDeferred.resolve({
      note: {
        id: 'note-new',
        space_key: 'personal',
        current_version: 1,
        created_at: '2026-12-27T15:41:00.000Z',
        updated_at: '2026-12-27T15:41:00.000Z',
        delete_state: 'active'
      },
      revision: revision({ id: 'rev-new', note_id: 'note-new', body: '保存中的草稿' })
    })
    await flushPromises()
    expect((wrapper.get('[data-testid="note-body"]').element as HTMLTextAreaElement).value).toBe('第一段正文')
    wrapper.unmount()
  })
})

describe('P1-02b 保存重试冻结请求身份与版本一致性', () => {
  it('自动时间首次失败后原样重试：复用相同载荷与 client_request_id；服务端已落库时仅产生一条', async () => {
    mockListAndDetail()
    const calls: Array<Record<string, unknown>> = []
    let stored: unknown = null
    mockedPost.mockImplementation(async (_url: string, payload: Record<string, unknown>) => {
      calls.push({ ...payload })
      if (!stored) {
        stored = {
          note: {
            id: 'note-new',
            space_key: 'personal',
            current_version: 1,
            created_at: '2026-12-27T15:41:00.000Z',
            updated_at: '2026-12-27T15:41:00.000Z',
            delete_state: 'active'
          },
          revision: revision({
            id: 'rev-new',
            note_id: 'note-new',
            body: String(payload.body),
            event_time: String(payload.event_time)
          })
        }
        // 服务端已落库，但客户端没收到响应（超时）
        throw { code: 'ECONNABORTED', message: 'timeout' }
      }
      return stored as never
    })
    const wrapper = mountView()
    await flushPromises()
    await wrapper.get('[data-testid="note-body"]').setValue('响应丢失的正文')
    await wrapper.get('[data-testid="note-save"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="note-save-error"]').exists()).toBe(true)
    expect((wrapper.get('[data-testid="note-body"]').element as HTMLTextAreaElement).value).toBe('响应丢失的正文')

    // 未改动直接重试：完整载荷与请求 ID 必须和首次完全相同
    await wrapper.get('[data-testid="note-save"]').trigger('click')
    await flushPromises()
    expect(calls).toHaveLength(2)
    expect(calls[1]).toEqual(calls[0])
    expect(calls[1].client_request_id).toBe(calls[0].client_request_id)
    expect(calls[1].event_time).toBe(calls[0].event_time)
    expect(wrapper.get('[data-testid="note-save-bar"]').attributes('data-save-state')).toBe('saved')
    expect(wrapper.get('[data-testid="note-save-status"]').text()).toContain('已保存')
    wrapper.unmount()
  })

  it('失败后修改内容再保存：生成新的请求身份与新载荷', async () => {
    mockListAndDetail()
    const calls: Array<Record<string, unknown>> = []
    let attempts = 0
    mockedPost.mockImplementation(async (_url: string, payload: Record<string, unknown>) => {
      calls.push({ ...payload })
      attempts += 1
      if (attempts === 1) throw { response: { status: 503, data: { detail: { code: 'unavailable', message: '服务暂不可用' } } } }
      return {
        note: {
          id: 'note-new',
          space_key: 'personal',
          current_version: 1,
          created_at: '2026-12-27T15:41:00.000Z',
          updated_at: '2026-12-27T15:41:00.000Z',
          delete_state: 'active'
        },
        revision: revision({ id: 'rev-new', note_id: 'note-new', body: String(payload.body) })
      } as never
    })
    const wrapper = mountView()
    await flushPromises()
    await wrapper.get('[data-testid="note-body"]').setValue('第一版内容')
    await wrapper.get('[data-testid="note-save"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="note-save-error"]').exists()).toBe(true)
    await wrapper.get('[data-testid="note-body"]').setValue('修改后的内容')
    await wrapper.get('[data-testid="note-save"]').trigger('click')
    await flushPromises()
    expect(calls).toHaveLength(2)
    expect(calls[1].body).toBe('修改后的内容')
    expect(calls[1].client_request_id).not.toBe(calls[0].client_request_id)
    wrapper.unmount()
  })
})

describe('P2 阅读页去重与沉浸阅读', () => {
  it('时区只展示一次；沉浸阅读隐藏次要信息并可退出', async () => {
    mockedGet.mockImplementation(async (url: string) => {
      if (url === '/personal/notes') return listWithNoteOne() as never
      if (url === '/personal/notes/note-1') return activeDetail() as never
      throw new Error('unexpected get ' + url)
    })
    const wrapper = mountView()
    await flushPromises()
    await wrapper.get('[data-testid="note-timeline-item-note-1"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="note-reader-time"]').text()).toBe('事件时间 2026/12/27 23:40')
    expect(wrapper.get('[data-testid="note-reader"]').text().match(/Asia\/Shanghai/g)?.length).toBe(1)

    await wrapper.get('[data-testid="note-immersive-toggle"]').trigger('click')
    expect(wrapper.get('[data-testid="note-reader"]').attributes('data-immersive')).toBe('true')
    expect(wrapper.find('[data-testid="note-reader-time"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="note-source-chip-0"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="note-version-history"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="note-reader-title"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="note-immersive-toggle"]').text()).toContain('退出沉浸')
    await wrapper.get('[data-testid="note-immersive-toggle"]').trigger('click')
    expect(wrapper.get('[data-testid="note-immersive-toggle"]').text()).toContain('沉浸阅读')
    expect(wrapper.find('[data-testid="note-source-chip-0"]').exists()).toBe(true)
    wrapper.unmount()
  })
})

function savedCreate(body: string, version = 1) {
  return {
    note: {
      id: 'note-new',
      space_key: 'personal',
      current_version: version,
      created_at: '2026-12-27T15:41:00.000Z',
      updated_at: '2026-12-27T15:41:00.000Z',
      delete_state: 'active'
    },
    revision: revision({
      id: `rev-new-${version}`,
      note_id: 'note-new',
      version,
      parent_version: version > 1 ? version - 1 : null,
      body,
      source: version > 1 ? 'edit' : 'create'
    })
  }
}

describe('P0 835f4dd 保存完成与离开分离（保存期间继续编辑不自动切换）', () => {
  it('先保存再新建：保存期间改为 B，放行后 B 保留在编辑器并重新确认，不自动切换', async () => {
    mockListAndDetail()
    const postDeferred = deferred<unknown>()
    mockedPost.mockReturnValueOnce(postDeferred.promise as never)
    const wrapper = mountView()
    await flushPromises()
    await wrapper.get('[data-testid="note-body"]').setValue('sample A')
    await wrapper.get('[data-testid="note-new-button"]').trigger('click')
    expect(guardEl()).toBeTruthy()
    clickByTestId('note-leave-save')
    await flushPromises()
    await wrapper.get('[data-testid="note-body"]').setValue('sample B')
    postDeferred.resolve(savedCreate('sample A'))
    await flushPromises()

    expect((wrapper.get('[data-testid="note-body"]').element as HTMLTextAreaElement).value).toBe('sample B')
    expect(wrapper.get('[data-testid="note-save-status"]').text()).toContain('未保存')
    expect(guardEl()).toBeTruthy()
    expect(guardEl()?.textContent).toContain('仍有未保存的修改')
    expect(wrapper.find('[data-testid="note-save-error"]').exists()).toBe(false)
    expect(mockedPost).toHaveBeenCalledTimes(1)
    expect((mockedPost.mock.calls[0][1] as Record<string, unknown>).body).toBe('sample A')

    // 继续编辑：留在当前草稿，保存按钮可用
    clickByTestId('note-leave-cancel')
    await flushPromises()
    expect(guardEl()).toBeNull()
    expect((wrapper.get('[data-testid="note-save"]').element as HTMLButtonElement).disabled).toBe(false)
    wrapper.unmount()
  })

  it('保存途中改为 B 后点新建并等待：B 不丢失，保存结束不残留保存中，可再次保存 B', async () => {
    mockListAndDetail()
    const postDeferred = deferred<unknown>()
    mockedPost.mockReturnValueOnce(postDeferred.promise as never)
    mockedPatch.mockResolvedValueOnce(savedCreate('sample B', 2) as never)
    const wrapper = mountView()
    await flushPromises()
    await wrapper.get('[data-testid="note-body"]').setValue('sample A')
    await wrapper.get('[data-testid="note-save"]').trigger('click')
    await wrapper.get('[data-testid="note-body"]').setValue('sample B')
    await wrapper.get('[data-testid="note-new-button"]').trigger('click')
    expect(guardEl()).toBeTruthy()
    clickByTestId('note-leave-save')
    await flushPromises()
    postDeferred.resolve(savedCreate('sample A'))
    await flushPromises()

    expect((wrapper.get('[data-testid="note-body"]').element as HTMLTextAreaElement).value).toBe('sample B')
    expect(wrapper.get('[data-testid="note-save-status"]').text()).not.toContain('保存中')
    expect(guardEl()).toBeTruthy()
    // 再次确认保存：以 B 为内容提交更新，成功后继续新建
    clickByTestId('note-leave-save')
    await flushPromises()
    expect(mockedPatch).toHaveBeenCalledTimes(1)
    expect((mockedPatch.mock.calls[0][1] as Record<string, unknown>).body).toBe('sample B')
    expect((wrapper.get('[data-testid="note-body"]').element as HTMLTextAreaElement).value).toBe('')
    expect(wrapper.get('[data-testid="note-save-status"]').text()).toBe('尚未填写')
    wrapper.unmount()
  })

  it('无新增编辑：等待保存完成后继续新建，页面不残留保存中，输入 C 可直接保存', async () => {
    mockListAndDetail()
    const postDeferred = deferred<unknown>()
    mockedPost.mockReturnValueOnce(postDeferred.promise as never)
    mockedPost.mockImplementationOnce(async (_url: string, payload: Record<string, unknown>) => savedCreate(String(payload.body)) as never)
    const wrapper = mountView()
    await flushPromises()
    await wrapper.get('[data-testid="note-body"]').setValue('sample A')
    await wrapper.get('[data-testid="note-save"]').trigger('click')
    await wrapper.get('[data-testid="note-new-button"]').trigger('click')
    expect(guardEl()).toBeTruthy()
    clickByTestId('note-leave-save')
    await flushPromises()
    postDeferred.resolve(savedCreate('sample A'))
    await flushPromises()

    expect((wrapper.get('[data-testid="note-body"]').element as HTMLTextAreaElement).value).toBe('')
    expect(wrapper.get('[data-testid="note-save-status"]').text()).toBe('尚未填写')
    expect(guardEl()).toBeNull()
    await wrapper.get('[data-testid="note-body"]').setValue('sample C')
    const saveButton = wrapper.get('[data-testid="note-save"]').element as HTMLButtonElement
    expect(saveButton.disabled).toBe(false)
    expect(wrapper.get('[data-testid="note-save-status"]').text()).not.toContain('保存中')
    await wrapper.get('[data-testid="note-save"]').trigger('click')
    await flushPromises()
    expect(mockedPost).toHaveBeenCalledTimes(2)
    expect((mockedPost.mock.calls[1][1] as Record<string, unknown>).body).toBe('sample C')
    expect(wrapper.get('[data-testid="note-save-bar"]').attributes('data-save-state')).toBe('saved')
    wrapper.unmount()
  })

  it('保存并继续失败或冲突：留在草稿并显示错误/冲突，不自动切换', async () => {
    mockListAndDetail()
    mockedPost.mockRejectedValueOnce({
      response: { status: 503, data: { detail: { code: 'unavailable', message: '服务暂不可用' } } }
    } as never)
    const wrapper = mountView()
    await flushPromises()
    await wrapper.get('[data-testid="note-body"]').setValue('失败草稿')
    await wrapper.get('[data-testid="note-new-button"]').trigger('click')
    clickByTestId('note-leave-save')
    await flushPromises()
    expect(guardEl()).toBeNull()
    expect(wrapper.find('[data-testid="note-save-error"]').exists()).toBe(true)
    expect((wrapper.get('[data-testid="note-body"]').element as HTMLTextAreaElement).value).toBe('失败草稿')
    expect(wrapper.get('[data-testid="note-save-status"]').text()).not.toContain('保存中')

    mockedPost.mockRejectedValueOnce({
      response: { status: 409, data: { detail: { code: 'version_conflict', message: '版本冲突', current_version: 2 } } }
    } as never)
    await wrapper.get('[data-testid="note-new-button"]').trigger('click')
    clickByTestId('note-leave-save')
    await flushPromises()
    expect(wrapper.get('[data-testid="note-save-status"]').text()).toContain('版本冲突')
    expect((wrapper.get('[data-testid="note-body"]').element as HTMLTextAreaElement).value).toBe('失败草稿')
    expect(guardEl()).toBeNull()
    wrapper.unmount()
  })

  it('保存期间切换账号：清空草稿，旧响应不复活也不残留保存中', async () => {
    mockListAndDetail()
    const postDeferred = deferred<unknown>()
    mockedPost.mockReturnValueOnce(postDeferred.promise as never)
    const wrapper = mountView()
    await flushPromises()
    await wrapper.get('[data-testid="note-body"]').setValue('甲账号草稿')
    await wrapper.get('[data-testid="note-save"]').trigger('click')
    await wrapper.get('[data-testid="note-new-button"]').trigger('click')
    clickByTestId('note-leave-save')
    await flushPromises()
    setAuthScope('user-b')
    await flushPromises()
    postDeferred.resolve(savedCreate('甲账号草稿'))
    await flushPromises()
    expect((wrapper.get('[data-testid="note-body"]').element as HTMLTextAreaElement).value).toBe('')
    expect(wrapper.get('[data-testid="note-save-status"]').text()).not.toContain('保存中')
    expect(wrapper.get('[data-testid="note-save-status"]').text()).toBe('尚未填写')
    wrapper.unmount()
  })

  it('离页：保存期间新增修改时不自动离开，重新确认后放弃才导航', async () => {
    mockListAndDetail()
    const postDeferred = deferred<unknown>()
    mockedPost.mockReturnValueOnce(postDeferred.promise as never)
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/personal/notes', name: 'PersonalNotes', component: PersonalNotesView },
        { path: '/other', name: 'Other', component: { template: '<div>other</div>' } }
      ]
    })
    router.push('/personal/notes')
    await router.isReady()
    const wrapper = mount({ template: '<RouterView />' }, {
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
    await flushPromises()
    await wrapper.get('[data-testid="note-body"]').setValue('sample A')
    await wrapper.get('[data-testid="note-save"]').trigger('click')
    const nav = router.push('/other')
    await flushPromises()
    expect(guardEl()).toBeTruthy()
    clickByTestId('note-leave-save')
    await flushPromises()
    await wrapper.get('[data-testid="note-body"]').setValue('sample B')
    postDeferred.resolve(savedCreate('sample A'))
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/personal/notes')
    expect((wrapper.get('[data-testid="note-body"]').element as HTMLTextAreaElement).value).toBe('sample B')
    expect(guardEl()?.textContent).toContain('仍有未保存的修改')
    // 明确放弃后才导航
    clickByTestId('note-leave-confirm-button')
    await nav
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/other')
    wrapper.unmount()
  })
})
