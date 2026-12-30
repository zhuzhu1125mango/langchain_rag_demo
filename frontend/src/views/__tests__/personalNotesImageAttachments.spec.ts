import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'

vi.mock('@/utils/axios', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() }
}))

import { api } from '@/utils/axios'
import PersonalNotesView from '../PersonalNotesView.vue'
import { setAuthScope } from '@/utils/authScope'

const mockedGet = vi.mocked(api.get)
const mockedPost = vi.mocked(api.post)
const mockedPatch = vi.mocked(api.patch)

function detail() {
  return {
    note: {
      id: 'note-1',
      space_key: 'personal',
      current_version: 1,
      created_at: '2026-12-30T00:00:00Z',
      updated_at: '2026-12-30T00:00:00Z',
      delete_state: 'active'
    },
    current_revision: {
      id: 'rev-1',
      note_id: 'note-1',
      version: 1,
      parent_version: null,
      title: '合成随笔',
      body: '正文必须独立保存',
      event_time: '2026-12-30T00:00:00Z',
      timezone: 'Asia/Shanghai',
      tags: [],
      source: 'create',
      created_at: '2026-12-30T00:00:00Z'
    },
    revisions: []
  }
}

function list() {
  return {
    items: [{
      id: 'note-1',
      title: '合成随笔',
      event_time: '2026-12-30T00:00:00Z',
      timezone: 'Asia/Shanghai',
      tags: [],
      current_version: 1,
      delete_state: 'active'
    }],
    next_cursor: null,
    tz: 'Asia/Shanghai',
    range: { from: null, to: null }
  }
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
      stubs: { NoteTimeSheet: { template: '<div />' } }
    }
  })
}

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((res) => {
    resolve = res
  })
  return { promise, resolve }
}

beforeEach(() => {
  vi.resetAllMocks()
  setAuthScope('user-a')
  Object.defineProperty(URL, 'createObjectURL', { value: vi.fn(() => 'blob:mock'), configurable: true })
  Object.defineProperty(URL, 'revokeObjectURL', { value: vi.fn(), configurable: true })
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: query.includes('min-width: 1024px'),
    media: query,
    onchange: null,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    addListener: vi.fn(),
    removeListener: vi.fn(),
    dispatchEvent: vi.fn()
  }))
  mockedGet.mockImplementation(async (url: string) => {
    if (url === '/personal/notes') return list() as never
    if (url === '/personal/notes/note-1') return detail() as never
    if (url === '/personal/notes/note-1/attachments') return { items: [] } as never
    throw new Error(`unexpected GET ${url}`)
  })
  mockedPatch.mockResolvedValue({
    note: detail().note,
    revision: { ...detail().current_revision, version: 2, body: '正文必须独立保存 + 新修改' }
  } as never)
})

afterEach(() => {
  vi.unstubAllGlobals()
  setAuthScope(null)
})

describe('P1-04 正式随笔页面集成', () => {
  it('打开随笔编辑页后在正式 Vue 页面加载图片区', async () => {
    const wrapper = mountView()
    await flushPromises()
    await wrapper.get('[data-testid="note-timeline-item-note-1"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="note-reader-edit"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="personal-note-attachments"]').exists()).toBe(true)
    expect(mockedGet).toHaveBeenCalledWith('/personal/notes/note-1/attachments')
    wrapper.unmount()
  })

  it('图片上传失败不阻塞正文保存，正文仍可成功保存', async () => {
    mockedPost.mockRejectedValueOnce({
      response: { status: 503, data: { detail: { code: 'storage_unavailable', message: '图片存储暂不可用' } } }
    })
    const wrapper = mountView()
    await flushPromises()
    await wrapper.get('[data-testid="note-timeline-item-note-1"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="note-reader-edit"]').trigger('click')
    await flushPromises()

    const input = wrapper.get('[data-testid="attachment-file-input"]').element as HTMLInputElement
    Object.defineProperty(input, 'files', {
      value: [new File([new Uint8Array([1])], 'synthetic.png', { type: 'image/png' })],
      configurable: true
    })
    await input.dispatchEvent(new Event('change', { bubbles: true }))
    await flushPromises()
    expect(wrapper.get('[data-testid="attachment-upload-error"]').text()).toContain('图片存储暂不可用')

    await wrapper.get('[data-testid="note-body"]').setValue('正文必须独立保存 + 新修改')
    await wrapper.get('[data-testid="note-save"]').trigger('click')
    await flushPromises()
    expect(mockedPatch).toHaveBeenCalledWith('/personal/notes/note-1', expect.objectContaining({
      expected_version: 1,
      body: '正文必须独立保存 + 新修改'
    }))
    expect(wrapper.get('[data-testid="note-save-status"]').text()).toContain('已保存')
    expect(wrapper.find('[data-testid="attachment-upload-error"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="attachment-upload-retry"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('切号时父页面清空附件区，旧账号迟到附件列表响应被丢弃', async () => {
    const pendingAttachments = deferred<{ items: unknown[] }>()
    mockedGet.mockImplementation(async (url: string) => {
      if (url === '/personal/notes') return list() as never
      if (url === '/personal/notes/note-1') return detail() as never
      if (url === '/personal/notes/note-1/attachments') return pendingAttachments.promise as never
      throw new Error(`unexpected GET ${url}`)
    })
    const wrapper = mountView()
    await flushPromises()
    await wrapper.get('[data-testid="note-timeline-item-note-1"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="note-reader-edit"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="personal-note-attachments"]').exists()).toBe(true)

    setAuthScope('user-b')
    await flushPromises()
    expect(wrapper.find('[data-testid="personal-note-attachments"]').exists()).toBe(false)
    pendingAttachments.resolve({ items: [{ id: 'old-att', caption: '旧账号合成图片' }] })
    await flushPromises()
    expect(wrapper.html()).not.toContain('旧账号合成图片')
    wrapper.unmount()
  })
})
