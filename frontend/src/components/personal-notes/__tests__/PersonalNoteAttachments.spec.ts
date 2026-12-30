import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import PersonalNoteAttachments from '../PersonalNoteAttachments.vue'
import { setAuthScope } from '@/utils/authScope'
import {
  deletePersonalNoteAttachment,
  fetchPersonalNoteAttachmentContent,
  listPersonalNoteAttachments,
  patchPersonalNoteAttachment,
  reorderPersonalNoteAttachments,
  retryPersonalNoteAttachmentCleanup,
  uploadPersonalNoteAttachment
} from '@/queries/personalNotes'

vi.mock('@/queries/personalNotes', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/queries/personalNotes')>()
  return {
    ...actual,
    listPersonalNoteAttachments: vi.fn(),
    uploadPersonalNoteAttachment: vi.fn(),
    patchPersonalNoteAttachment: vi.fn(),
    reorderPersonalNoteAttachments: vi.fn(),
    deletePersonalNoteAttachment: vi.fn(),
    retryPersonalNoteAttachmentCleanup: vi.fn(),
    fetchPersonalNoteAttachmentContent: vi.fn()
  }
})

const mockedList = vi.mocked(listPersonalNoteAttachments)
const mockedUpload = vi.mocked(uploadPersonalNoteAttachment)
const mockedPatch = vi.mocked(patchPersonalNoteAttachment)
const mockedReorder = vi.mocked(reorderPersonalNoteAttachments)
const mockedDelete = vi.mocked(deletePersonalNoteAttachment)
const mockedCleanup = vi.mocked(retryPersonalNoteAttachmentCleanup)
const mockedFetchContent = vi.mocked(fetchPersonalNoteAttachmentContent)

function attachment(overrides: Record<string, unknown> = {}) {
  return {
    id: 'att-1',
    note_id: 'note-1',
    mime_type: 'image/png',
    byte_size: 1024,
    width: 64,
    height: 48,
    caption: '合成说明',
    sort_order: 0,
    metadata_version: 1,
    created_at: '2026-12-30T00:00:00Z',
    ...overrides
  }
}

function mountPanel(
  props: Record<string, unknown> = {},
  options: { stubs?: Record<string, unknown> } = {}
) {
  return mount(PersonalNoteAttachments, {
    props: { noteId: 'note-1', ...props },
    global: {
      stubs: {
        PersonalNoteAttachmentImage: {
          props: ['attachmentId', 'variant', 'alt', 'compact'],
          template: '<div data-testid="stub-authorized-image" :data-id="attachmentId" />'
        },
        ...options.stubs
      }
    }
  })
}

function bodyElement(testId: string): HTMLElement {
  const element = document.body.querySelector(`[data-testid="${testId}"]`)
  if (!element) throw new Error(`missing teleported element ${testId}`)
  return element as HTMLElement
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

async function selectFile(wrapper: ReturnType<typeof mountPanel>, file: File) {
  const input = wrapper.get('[data-testid="attachment-file-input"]').element as HTMLInputElement
  Object.defineProperty(input, 'files', { value: [file], configurable: true })
  await input.dispatchEvent(new Event('change', { bubbles: true }))
  await flushPromises()
}

beforeEach(() => {
  vi.resetAllMocks()
  setAuthScope('user-a')
  Object.defineProperty(URL, 'createObjectURL', { value: vi.fn(() => 'blob:mock'), configurable: true })
  Object.defineProperty(URL, 'revokeObjectURL', { value: vi.fn(), configurable: true })
  mockedList.mockResolvedValue({ items: [] })
  mockedFetchContent.mockResolvedValue(new Blob(['synthetic-image'], { type: 'image/png' }))
  mockedUpload.mockResolvedValue({ attachment: attachment() })
  mockedPatch.mockImplementation(async (_id, payload) => ({
    attachment: attachment({ caption: payload.caption, metadata_version: 2 })
  }))
  mockedReorder.mockImplementation(async (_noteId, ids) => ({
    items: ids.map((id, index) => attachment({ id, sort_order: index, metadata_version: index + 2 }))
  }))
  mockedDelete.mockResolvedValue({ attachment_id: 'att-1', status: 'pending_cleanup', deleted_at: '2026-12-30T00:01:00Z' })
  mockedCleanup.mockResolvedValue({ attachment_id: 'att-1', status: 'deleted', purged_at: '2026-12-30T00:01:01Z' })
})

afterEach(() => {
  setAuthScope(null)
})

describe('PersonalNoteAttachments 正式页面图片区', () => {
  it('加载附件列表并通过授权图片组件展示，不渲染公开 URL', async () => {
    mockedList.mockResolvedValue({
      items: [attachment(), attachment({ id: 'att-2', caption: '第二张', sort_order: 1 })]
    })
    const wrapper = mountPanel()
    await flushPromises()
    expect(mockedList).toHaveBeenCalledWith('note-1')
    expect(wrapper.findAll('[data-testid="attachment-card"]')).toHaveLength(2)
    const captionInput = wrapper.get('[data-testid="attachment-caption-input-att-1"]').element as HTMLTextAreaElement
    expect(captionInput.value).toBe('合成说明')
    expect(wrapper.html()).not.toContain('http://')
    expect(wrapper.html()).not.toContain('https://')
    wrapper.unmount()
  })

  it('review: a successful retry actually repopulates the list', async () => {
    mockedList
      .mockRejectedValueOnce(new Error('synthetic list outage'))
      .mockResolvedValueOnce({ items: [attachment()] })
    const wrapper = mountPanel()
    await flushPromises()
    expect(mockedList).toHaveBeenCalledTimes(1)
    expect(wrapper.find('[data-testid="attachment-card"]').exists()).toBe(false)

    await wrapper.get('[data-testid="attachment-list-retry"]').trigger('click')
    await flushPromises()

    expect(mockedList).toHaveBeenCalledTimes(2)
    expect(wrapper.findAll('[data-testid="attachment-card"]')).toHaveLength(1)
    wrapper.unmount()
  })

  it('首次列表失败后连续两次重试成功才渲染卡片', async () => {
    mockedList
      .mockRejectedValueOnce({ response: { status: 503, data: { detail: { message: 'synthetic outage 1' } } } })
      .mockRejectedValueOnce({ response: { status: 503, data: { detail: { message: 'synthetic outage 2' } } } })
      .mockResolvedValueOnce({ items: [attachment()] })
    const wrapper = mountPanel()
    await flushPromises()
    expect(wrapper.get('[data-testid="attachment-list-error"]').text()).toContain('synthetic outage 1')

    await wrapper.get('[data-testid="attachment-list-retry"]').trigger('click')
    await flushPromises()
    expect(mockedList).toHaveBeenCalledTimes(2)
    expect(wrapper.get('[data-testid="attachment-list-error"]').text()).toContain('synthetic outage 2')
    expect(wrapper.find('[data-testid="attachment-card"]').exists()).toBe(false)

    await wrapper.get('[data-testid="attachment-list-retry"]').trigger('click')
    await flushPromises()
    expect(mockedList).toHaveBeenCalledTimes(3)
    expect(wrapper.findAll('[data-testid="attachment-card"]')).toHaveLength(1)
    wrapper.unmount()
  })

  it('review: retain text entered after clicking save and allow continuing save', async () => {
    mockedList.mockResolvedValue({ items: [attachment()] })
    const pending = deferred<{ attachment: ReturnType<typeof attachment> }>()
    mockedPatch.mockReturnValueOnce(pending.promise)
    const wrapper = mountPanel()
    await flushPromises()

    const field = wrapper.get('[data-testid="attachment-caption-input-att-1"]')
    await field.setValue('FIRST')
    await wrapper.get('[data-testid="attachment-caption-save-att-1"]').trigger('click')
    await field.setValue('SECOND')

    pending.resolve({ attachment: attachment({ caption: 'FIRST', metadata_version: 2 }) })
    await flushPromises()

    expect((field.element as HTMLTextAreaElement).value).toBe('SECOND')
    expect(wrapper.get('[data-testid="attachment-caption-save-att-1"]').exists()).toBe(true)

    await wrapper.get('[data-testid="attachment-caption-save-att-1"]').trigger('click')
    await flushPromises()
    expect(mockedPatch).toHaveBeenCalledTimes(2)
    expect(mockedPatch.mock.calls[1]?.[0]).toBe('att-1')
    expect(mockedPatch.mock.calls[1]?.[1]).toMatchObject({
      caption: 'SECOND',
      expected_metadata_version: 2
    })
    expect((field.element as HTMLTextAreaElement).value).toBe('SECOND')
    expect(wrapper.find('[data-testid="attachment-caption-save-att-1"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('选择多张合成图片后上传，显示进度并在成功后加入列表', async () => {
    const wrapper = mountPanel()
    await flushPromises()
    const file = new File([new Uint8Array([1, 2, 3])], 'synthetic.png', { type: 'image/png' })
    await selectFile(wrapper, file)
    expect(mockedUpload).toHaveBeenCalledTimes(1)
    const [noteId, uploadFile, options] = mockedUpload.mock.calls[0]
    expect(noteId).toBe('note-1')
    expect(uploadFile).toBe(file)
    expect(options.clientRequestId).toMatch(/^up-/)
    expect(wrapper.find('[data-testid="attachment-upload-draft"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="attachment-card"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it('上传失败保留草稿与错误，点击重试复用请求并成功', async () => {
    mockedUpload.mockRejectedValueOnce({ response: { status: 503, data: { detail: { code: 'storage_unavailable', message: '存储暂不可用' } } } })
    const wrapper = mountPanel()
    await flushPromises()
    const file = new File([new Uint8Array([1])], 'bad.png', { type: 'image/png' })
    await selectFile(wrapper, file)
    expect(wrapper.get('[data-testid="attachment-upload-error"]').text()).toContain('存储暂不可用')
    expect(mockedUpload).toHaveBeenCalledTimes(1)
    const requestId = mockedUpload.mock.calls[0]?.[2].clientRequestId

    await wrapper.get('[data-testid="attachment-upload-retry"]').trigger('click')
    await flushPromises()
    expect(mockedUpload).toHaveBeenCalledTimes(2)
    expect(mockedUpload.mock.calls[1]?.[2].clientRequestId).toBe(requestId)
    expect(wrapper.find('[data-testid="attachment-upload-draft"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('保存 caption 走 PATCH 乐观版本，失败冲突时刷新列表', async () => {
    mockedList.mockResolvedValue({ items: [attachment()] })
    const wrapper = mountPanel()
    await flushPromises()
    await wrapper.get('[data-testid="attachment-caption-input-att-1"]').setValue('新的合成说明')
    await wrapper.get('[data-testid="attachment-caption-save-att-1"]').trigger('click')
    await flushPromises()
    expect(mockedPatch).toHaveBeenCalledWith('att-1', expect.objectContaining({
      expected_metadata_version: 1,
      caption: '新的合成说明'
    }))
    expect(wrapper.get('[data-testid="attachment-caption-input-att-1"]').element.value).toBe('新的合成说明')

    mockedPatch.mockRejectedValueOnce({ response: { status: 409, data: { detail: { code: 'version_conflict', message: '版本冲突', current_metadata_version: 3 } } } })
    await wrapper.get('[data-testid="attachment-caption-input-att-1"]').setValue('再次修改')
    await wrapper.get('[data-testid="attachment-caption-save-att-1"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="attachment-action-error"]').text()).toContain('刷新')
    expect(mockedList).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('上移调用原子重排；乱序旧响应不能覆盖较新顺序', async () => {
    mockedList.mockResolvedValue({
      items: [attachment({ id: 'a', sort_order: 0 }), attachment({ id: 'b', sort_order: 1, metadata_version: 1 })]
    })
    const wrapper = mountPanel()
    await flushPromises()
    const oldOrder = deferred<{ items: Array<{ id: string; sort_order: number; metadata_version: number }> }>()
    const newOrder = deferred<{ items: Array<{ id: string; sort_order: number; metadata_version: number }> }>()
    mockedReorder.mockImplementationOnce(() => oldOrder.promise)
    mockedReorder.mockImplementationOnce(() => newOrder.promise)

    await wrapper.findAll('[data-testid="attachment-move-up"]')[1]?.trigger('click')
    await wrapper.findAll('[data-testid="attachment-move-down"]')[0]?.trigger('click')
    expect(mockedReorder).toHaveBeenNthCalledWith(1, 'note-1', ['b', 'a'], expect.stringMatching(/^ord-/))
    expect(mockedReorder).toHaveBeenNthCalledWith(2, 'note-1', ['a', 'b'], expect.stringMatching(/^ord-/))

    newOrder.resolve({ items: [attachment({ id: 'a', sort_order: 0, metadata_version: 3 }), attachment({ id: 'b', sort_order: 1, metadata_version: 3 })] })
    await flushPromises()
    oldOrder.resolve({ items: [attachment({ id: 'b', sort_order: 0, metadata_version: 2 }), attachment({ id: 'a', sort_order: 1, metadata_version: 2 })] })
    await flushPromises()
    expect(wrapper.findAll('[data-testid="attachment-card"]').map((card) => card.attributes('data-attachment-id'))).toEqual(['a', 'b'])
    wrapper.unmount()
  })

  it('授权预览打开弹层，关闭后卸载授权图片组件', async () => {
    mockedList.mockResolvedValue({ items: [attachment()] })
    const wrapper = mountPanel()
    await flushPromises()
    await wrapper.get('[data-testid="attachment-preview-open"]').trigger('click')
    expect(bodyElement('attachment-preview-modal')).toBeTruthy()
    expect(document.body.querySelector('[data-testid="stub-authorized-image"]')?.getAttribute('data-id')).toBe('att-1')
    bodyElement('attachment-preview-close').click()
    await flushPromises()
    expect(document.body.querySelector('[data-testid="attachment-preview-modal"]')).toBeNull()
    wrapper.unmount()
  })

  it('删除需确认；DELETE 后立即移除卡片并自动清理成功', async () => {
    mockedList.mockResolvedValue({ items: [attachment()] })
    const wrapper = mountPanel()
    await flushPromises()
    await wrapper.get('[data-testid="attachment-delete-att-1"]').trigger('click')
    expect(bodyElement('attachment-delete-modal')).toBeTruthy()
    bodyElement('attachment-delete-confirm').click()
    await flushPromises()
    expect(mockedDelete).toHaveBeenCalledWith('att-1', expect.stringMatching(/^del-/))
    expect(wrapper.find('[data-testid="attachment-card"]').exists()).toBe(false)
    expect(mockedCleanup).toHaveBeenCalledWith('att-1', expect.stringMatching(/^clean-/))
    expect(wrapper.find('[data-testid="attachment-cleanup-row"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('清理失败显示待重试，重试成功后移除提示', async () => {
    mockedList.mockResolvedValue({ items: [attachment()] })
    mockedCleanup.mockRejectedValueOnce({ response: { status: 503, data: { detail: { code: 'cleanup_failed', message: '对象清理失败', cleanup_attempts: 1 } } } })
    const wrapper = mountPanel()
    await flushPromises()
    await wrapper.get('[data-testid="attachment-delete-att-1"]').trigger('click')
    bodyElement('attachment-delete-confirm').click()
    await flushPromises()
    expect(wrapper.get('[data-testid="attachment-cleanup-row"]').attributes('data-status')).toBe('pending_cleanup')
    expect(wrapper.get('[data-testid="attachment-cleanup-error"]').text()).toContain('对象清理失败')
    await wrapper.get('[data-testid="attachment-cleanup-retry"]').trigger('click')
    await flushPromises()
    expect(mockedCleanup).toHaveBeenCalledTimes(2)
    expect(wrapper.find('[data-testid="attachment-cleanup-row"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('账号切换后迟到列表响应被丢弃，不写入新账号界面', async () => {
    const pending = deferred<{ items: unknown[] }>()
    mockedList.mockReturnValue(pending.promise)
    const wrapper = mountPanel()
    await flushPromises()
    setAuthScope('user-b')
    pending.resolve({ items: [attachment()] })
    await flushPromises()
    expect(wrapper.find('[data-testid="attachment-card"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="attachment-list-error"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('账号切换清空列表、上传草稿和临时预览，并释放授权 Blob', async () => {
    const pendingUpload = deferred<{ attachment: ReturnType<typeof attachment> }>()
    mockedUpload.mockReturnValueOnce(pendingUpload.promise)
    mockedList.mockResolvedValue({ items: [attachment()] })
    const revokeSpy = vi.mocked(URL.revokeObjectURL)
    revokeSpy.mockClear()

    const wrapper = mountPanel({}, { stubs: { PersonalNoteAttachmentImage: false } })
    await flushPromises()
    await wrapper.get('[data-testid="attachment-preview-open"]').trigger('click')
    await flushPromises()
    expect(bodyElement('attachment-preview-modal')).toBeTruthy()

    const file = new File([new Uint8Array([1, 2])], 'switch-synthetic.png', { type: 'image/png' })
    await selectFile(wrapper, file)
    expect(wrapper.find('[data-testid="attachment-upload-draft"]').exists()).toBe(true)

    setAuthScope('user-b')
    await flushPromises()

    expect(wrapper.findAll('[data-testid="attachment-card"]')).toHaveLength(0)
    expect(wrapper.find('[data-testid="attachment-upload-draft"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="attachment-preview-modal"]').exists()).toBe(false)
    expect(document.body.querySelector('[data-testid="attachment-preview-modal"]')).toBeNull()
    expect(revokeSpy).toHaveBeenCalled()

    pendingUpload.resolve({ attachment: attachment({ id: 'late-upload-att' }) })
    await flushPromises()
    expect(wrapper.find('[data-testid="attachment-card"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('跨笔记切换后旧笔记迟到列表响应不渲染', async () => {
    const oldNoteList = deferred<{ items: ReturnType<typeof attachment>[] }>()
    const newNoteList = deferred<{ items: ReturnType<typeof attachment>[] }>()
    mockedList.mockImplementation((noteId: string) => {
      if (noteId === 'note-1') return oldNoteList.promise
      return newNoteList.promise
    })

    const wrapper = mountPanel()
    await flushPromises()
    await wrapper.setProps({ noteId: 'note-2' })
    await flushPromises()
    expect(mockedList).toHaveBeenLastCalledWith('note-2')

    newNoteList.resolve({ items: [attachment({ id: 'att-note-2', note_id: 'note-2' })] })
    await flushPromises()
    expect(wrapper.findAll('[data-testid="attachment-card"]').map((card) => card.attributes('data-attachment-id'))).toEqual(['att-note-2'])

    oldNoteList.resolve({ items: [attachment({ id: 'att-note-1', note_id: 'note-1' })] })
    await flushPromises()
    expect(wrapper.findAll('[data-testid="attachment-card"]').map((card) => card.attributes('data-attachment-id'))).toEqual(['att-note-2'])
    wrapper.unmount()
  })

  it('排序冲突刷新后按服务端顺序重建，并保留未保存 caption 草稿', async () => {
    mockedList
      .mockResolvedValueOnce({
        items: [attachment({ id: 'a', sort_order: 0 }), attachment({ id: 'b', sort_order: 1 })]
      })
      .mockResolvedValueOnce({
        items: [
          attachment({ id: 'b', sort_order: 0, metadata_version: 3 }),
          attachment({ id: 'a', sort_order: 1, metadata_version: 3 })
        ]
      })
    mockedReorder.mockRejectedValueOnce({
      response: { status: 409, data: { detail: { code: 'order_conflict', message: '排序版本冲突' } } }
    })
    const wrapper = mountPanel()
    await flushPromises()

    await wrapper.get('[data-testid="attachment-caption-input-a"]').setValue('未保存的说明草稿')
    await wrapper.findAll('[data-testid="attachment-move-up"]')[1]?.trigger('click')
    await flushPromises()

    expect(wrapper.findAll('[data-testid="attachment-card"]').map((card) => card.attributes('data-attachment-id'))).toEqual(['b', 'a'])
    expect(wrapper.get('[data-testid="attachment-action-error"]').text()).toContain('排序保存失败')
    expect((wrapper.get('[data-testid="attachment-caption-input-a"]').element as HTMLTextAreaElement).value).toBe('未保存的说明草稿')
    wrapper.unmount()
  })

  it('390px 窄屏使用 min-w-0 网格和 44px 触控按钮，不使用固定宽布局', async () => {
    window.innerWidth = 390
    mockedList.mockResolvedValue({ items: [attachment()] })
    const wrapper = mountPanel()
    await flushPromises()
    const root = wrapper.get('[data-testid="personal-note-attachments"]')
    expect(root.classes()).toContain('min-w-0')
    expect(wrapper.get('[data-testid="attachment-card"]').classes().join(' ')).toContain('min-w-0')
    for (const testid of ['attachment-move-up', 'attachment-move-down', 'attachment-delete-att-1']) {
      expect(wrapper.get(`[data-testid="${testid}"]`).classes().join(' ')).toContain('min-h-11')
    }
    wrapper.unmount()
  })
})
