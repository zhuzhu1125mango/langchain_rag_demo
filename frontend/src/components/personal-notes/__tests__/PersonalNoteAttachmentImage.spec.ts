import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import PersonalNoteAttachmentImage from '../PersonalNoteAttachmentImage.vue'
import { setAuthScope } from '@/utils/authScope'
import { fetchPersonalNoteAttachmentContent } from '@/queries/personalNotes'

vi.mock('@/queries/personalNotes', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/queries/personalNotes')>()
  return { ...actual, fetchPersonalNoteAttachmentContent: vi.fn() }
})

const mockedFetch = vi.mocked(fetchPersonalNoteAttachmentContent)

function mountImage(props: Record<string, unknown> = {}) {
  return mount(PersonalNoteAttachmentImage, {
    props: { attachmentId: 'att-1', alt: '合成图片', ...props }
  })
}

beforeEach(() => {
  vi.resetAllMocks()
  setAuthScope('user-a')
  Object.defineProperty(URL, 'createObjectURL', { value: vi.fn(() => 'blob:authorized'), configurable: true })
  Object.defineProperty(URL, 'revokeObjectURL', { value: vi.fn(), configurable: true })
  mockedFetch.mockResolvedValue(new Blob(['synthetic-image']))
})

afterEach(() => setAuthScope(null))

describe('PersonalNoteAttachmentImage 授权 Blob 生命周期', () => {
  it('通过授权接口取 Blob 并在卸载时 revoke，不使用公开 URL', async () => {
    const wrapper = mountImage()
    await flushPromises()
    expect(mockedFetch).toHaveBeenCalledWith('att-1', 'thumb')
    expect(wrapper.get('[data-testid="attachment-image-img"]').attributes('src')).toBe('blob:authorized')
    expect(wrapper.html()).not.toContain('http://')
    wrapper.unmount()
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:authorized')
  })

  it('加载失败显示重试，不展示浏览器默认坏图；重试成功后显示图片', async () => {
    mockedFetch.mockRejectedValueOnce({ response: { status: 404, data: { detail: { code: 'not_found', message: '附件不存在' } } } })
    const wrapper = mountImage()
    await flushPromises()
    expect(wrapper.find('[data-testid="attachment-image-img"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="attachment-image-error"]').text()).toContain('附件不存在')
    await wrapper.get('[data-testid="attachment-image-retry"]').trigger('click')
    await flushPromises()
    expect(mockedFetch).toHaveBeenCalledTimes(2)
    expect(wrapper.get('[data-testid="attachment-image-img"]').attributes('src')).toBe('blob:authorized')
    wrapper.unmount()
  })

  it('切换 variant 时释放旧 Blob 并重新授权读取', async () => {
    const wrapper = mountImage()
    await flushPromises()
    await wrapper.setProps({ variant: 'original' })
    await flushPromises()
    expect(mockedFetch).toHaveBeenLastCalledWith('att-1', 'original')
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:authorized')
    wrapper.unmount()
  })
})
