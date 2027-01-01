import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import ConfirmedMemoryPicker from '../ConfirmedMemoryPicker.vue'
import type { MemoryItem } from '@/queries/personalMemory'

const api = vi.hoisted(() => ({
  listMemoryItems: vi.fn(),
  getMemoryItem: vi.fn(),
  pauseMemoryItem: vi.fn(),
  resumeMemoryItem: vi.fn(),
  withdrawMemoryItem: vi.fn()
}))

vi.mock('@/queries/personalMemory', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/queries/personalMemory')>()
  return { ...actual, ...api }
})

function memoryItem(over: Partial<MemoryItem> = {}): MemoryItem {
  return {
    id: 'm1',
    kind: 'preference',
    status: 'active',
    current_version: {
      id: 'mv1',
      version: 1,
      statement: '用户偏好简洁的段落结构',
      valid_from: '2026-12-01T00:00:00Z',
      valid_to: null,
      event_time: null
    },
    source_candidate_id: 'c1',
    confirmed_at: '2026-12-20T00:00:00Z',
    created_at: '2026-12-20T00:00:00Z',
    updated_at: '2026-12-28T08:00:00Z',
    generation_eligible: true,
    eligibility_reasons: [],
    ...over
  }
}

const baseProps = { accountKey: 'user-a', enabled: null as boolean | null }
let wrapper: VueWrapper | null = null

async function mountPicker(props: Partial<typeof baseProps> = {}): Promise<VueWrapper> {
  wrapper = mount(ConfirmedMemoryPicker, { props: { ...baseProps, ...props } })
  await flushPromises()
  return wrapper
}

describe('ConfirmedMemoryPicker B2b-04 显式记忆选择', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.listMemoryItems.mockResolvedValue({ items: [memoryItem()], next_cursor: null })
    api.getMemoryItem.mockResolvedValue(memoryItem({ sources: [{ note_id: 'n1', note_title: '合成笔记' }] }))
    api.pauseMemoryItem.mockImplementation(async (id: string) => memoryItem({ id, status: 'paused' }))
    api.resumeMemoryItem.mockImplementation(async (id: string) => memoryItem({ id, status: 'active' }))
    api.withdrawMemoryItem.mockImplementation(async (id: string) => memoryItem({ id, status: 'withdrawn' }))
  })

  afterEach(() => {
    wrapper?.unmount()
    wrapper = null
  })

  it('默认不选择任何记忆，预览为空并 emit 空数组', async () => {
    const w = await mountPicker()
    expect(api.listMemoryItems).toHaveBeenCalledWith(expect.objectContaining({ status: 'active' }))
    expect(w.find('[data-testid="creation-real-memory-preview-empty"]').exists()).toBe(true)
    expect(w.find('[data-testid="creation-real-memory-check-m1"]').attributes('checked')).toBeUndefined()
    expect(w.emitted('selection-change')?.at(-1)?.[0]).toEqual([])
  })

  it('无可用记忆/确认项时默认折叠，头部保留“仅预览，不参与生成”，展开后仍可查看空状态', async () => {
    api.listMemoryItems.mockResolvedValue({ items: [], next_cursor: null })
    const w = await mountPicker()

    const toggle = w.get('[data-testid="creation-real-memory-toggle"]')
    expect(toggle.attributes('aria-expanded')).toBe('false')
    expect(w.get('[data-testid="creation-real-memory-header-hint"]').text()).toBe('仅预览，不参与生成')
    expect(w.find('[data-testid="creation-real-memory-body"]').exists()).toBe(false)

    await toggle.trigger('click')
    expect(toggle.attributes('aria-expanded')).toBe('true')
    expect(w.get('[data-testid="creation-real-memory-body"]').isVisible()).toBe(true)
    expect(w.get('[data-testid="creation-real-memory-empty"]').text()).toContain('暂无已确认且可用的记忆条目')
  })

  it('P3C 空记忆默认折叠且头部常驻提示在折叠态可见，移动端结构钩子保留', async () => {
    api.listMemoryItems.mockResolvedValue({ items: [], next_cursor: null })
    const w = await mountPicker()

    const panel = w.get('[data-testid="creation-real-memory-panel"]')
    expect(panel.attributes('data-mobile-compact')).toBe('true')
    const toggle = w.get('[data-testid="creation-real-memory-toggle"]')
    const hint = w.get('[data-testid="creation-real-memory-header-hint"]')
    expect(toggle.attributes('aria-expanded')).toBe('false')
    expect(hint.isVisible()).toBe(true)
    expect(hint.text()).toBe('仅预览，不参与生成')
    expect(w.find('[data-testid="creation-real-memory-body"]').exists()).toBe(false)
  })

  it('P3C 记忆类型普通视图显示中文，不直接暴露 kind 枚举', async () => {
    const w = await mountPicker()
    const panel = w.get('[data-testid="creation-real-memory-panel"]')
    expect(panel.text()).toContain('类型：偏好')
    // kind 原始值不出现在头部/条目普通文本中（技术字段仅在接口数据中保留）。
    expect(panel.get('[data-testid="creation-real-memory-item-m1"]').text()).not.toContain('preference')
  })

  it('存在可选记忆时默认展开，可收起并重新展开，勾选交互保持可用', async () => {
    const w = await mountPicker()
    const toggle = w.get('[data-testid="creation-real-memory-toggle"]')

    expect(toggle.attributes('aria-expanded')).toBe('true')
    expect(w.get('[data-testid="creation-real-memory-body"]').isVisible()).toBe(true)
    await w.get('[data-testid="creation-real-memory-check-m1"]').setValue(true)
    await flushPromises()
    expect(w.get('[data-testid="creation-real-memory-count"]').text()).toContain('1')

    await toggle.trigger('click')
    expect(toggle.attributes('aria-expanded')).toBe('false')
    expect(w.find('[data-testid="creation-real-memory-body"]').exists()).toBe(false)

    await toggle.trigger('click')
    expect(toggle.attributes('aria-expanded')).toBe('true')
    expect(w.get('[data-testid="creation-real-memory-check-m1"]').exists()).toBe(true)
  })

  it('显式勾选后进入范围预览（正文/来源/时间/范围）并 emit 选择', async () => {
    const w = await mountPicker()
    await w.get('[data-testid="creation-real-memory-check-m1"]').setValue(true)
    await flushPromises()

    expect(w.get('[data-testid="creation-real-memory-preview-item-m1"]').text()).toContain('简洁的段落结构')
    expect(w.get('[data-testid="creation-real-memory-preview"]').text()).toContain('合成笔记')
    expect(w.get('[data-testid="creation-real-memory-preview"]').text()).toContain('生效自')
    expect(api.getMemoryItem).toHaveBeenCalledWith('m1')
    const emitted = w.emitted('selection-change')?.at(-1)?.[0] as MemoryItem[]
    expect(emitted.map((i) => i.id)).toEqual(['m1'])
  })

  it('多条记忆时只预览显式勾选条目，未选条目不进入范围', async () => {
    api.listMemoryItems.mockResolvedValue({
      items: [memoryItem({ id: 'm1' }), memoryItem({ id: 'm2', current_version: { version: 1, statement: '第二条记忆' } })],
      next_cursor: null
    })
    const w = await mountPicker()
    await w.get('[data-testid="creation-real-memory-check-m1"]').setValue(true)
    await flushPromises()
    expect(w.find('[data-testid="creation-real-memory-preview-item-m1"]').exists()).toBe(true)
    expect(w.find('[data-testid="creation-real-memory-preview-item-m2"]').exists()).toBe(false)
    expect(w.get('[data-testid="creation-real-memory-preview"]').text()).toContain('未勾选条目')
  })

  it('暂停：调用 pause（带 expected_version），重新拉取后移出选择并标记不可用', async () => {
    const w = await mountPicker()
    await w.get('[data-testid="creation-real-memory-check-m1"]').setValue(true)
    await flushPromises()

    // 暂停后 active 列表不再包含 m1
    api.listMemoryItems.mockResolvedValueOnce({ items: [], next_cursor: null })
    await w.get('[data-testid="creation-real-memory-pause-m1"]').trigger('click')
    await flushPromises()

    expect(api.pauseMemoryItem).toHaveBeenCalledWith('m1', expect.objectContaining({ expectedVersion: 1 }))
    expect(w.find('[data-testid="creation-real-memory-preview-item-m1"]').exists()).toBe(false)
    expect(w.get('[data-testid="creation-real-memory-unavailable-item-m1"]').text()).toContain('已暂停')
    expect(w.emitted('selection-change')?.at(-1)?.[0]).toEqual([])
    expect(api.listMemoryItems).toHaveBeenCalledTimes(2)
  })

  it('撤回：二次确认后调用 withdraw，条目移除并标记已撤回不可选', async () => {
    const w = await mountPicker()
    await w.get('[data-testid="creation-real-memory-check-m1"]').setValue(true)
    await flushPromises()

    await w.get('[data-testid="creation-real-memory-withdraw-m1"]').trigger('click')
    expect(w.find('[data-testid="creation-real-memory-withdraw-confirm-m1"]').exists()).toBe(true)
    api.listMemoryItems.mockResolvedValueOnce({ items: [], next_cursor: null })
    await w.get('[data-testid="creation-real-memory-withdraw-confirm-m1"]').trigger('click')
    await flushPromises()

    expect(api.withdrawMemoryItem).toHaveBeenCalledWith(
      'm1',
      expect.objectContaining({ expectedVersion: 1, reason: 'user_requested' })
    )
    expect(w.get('[data-testid="creation-real-memory-unavailable-item-m1"]').text()).toContain('已撤回')
    // 撤回条目没有恢复按钮，也不再出现在可选列表
    expect(w.find('[data-testid="creation-real-memory-resume-m1"]').exists()).toBe(false)
    expect(w.find('[data-testid="creation-real-memory-check-m1"]').exists()).toBe(false)
    expect(w.emitted('selection-change')?.at(-1)?.[0]).toEqual([])
  })

  it('暂停后可恢复：调用 resume 并重新出现在 active 列表', async () => {
    const w = await mountPicker()
    api.listMemoryItems.mockResolvedValueOnce({ items: [], next_cursor: null })
    await w.get('[data-testid="creation-real-memory-pause-m1"]').trigger('click')
    await flushPromises()
    expect(w.find('[data-testid="creation-real-memory-resume-m1"]').exists()).toBe(true)

    api.listMemoryItems.mockResolvedValueOnce({ items: [memoryItem()], next_cursor: null })
    await w.get('[data-testid="creation-real-memory-resume-m1"]').trigger('click')
    await flushPromises()
    expect(api.resumeMemoryItem).toHaveBeenCalledWith('m1', expect.objectContaining({ expectedVersion: 1 }))
    expect(w.find('[data-testid="creation-real-memory-item-m1"]').exists()).toBe(true)
  })

  it('切号清空选择与预览，旧账号迟到列表响应被丢弃', async () => {
    let resolveList: (value: { items: MemoryItem[] }) => void = () => {}
    api.listMemoryItems.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveList = resolve
        })
    )
    const w = await mountPicker()
    expect(w.find('[data-testid="creation-real-memory-loading"]').exists()).toBe(true)

    await w.setProps({ accountKey: 'user-b' })
    await flushPromises()
    // 新账号会重新加载；先让旧账号的在途响应晚到
    resolveList({ items: [memoryItem({ id: 'old-account-item' })] })
    await flushPromises()

    expect(w.find('[data-testid="creation-real-memory-item-old-account-item"]').exists()).toBe(false)
    expect(w.find('[data-testid="creation-real-memory-preview-empty"]').exists()).toBe(true)
    expect(w.emitted('selection-change')?.at(-1)?.[0]).toEqual([])
  })

  it('开关显式关闭时展示不可用提示且不请求记忆接口', async () => {
    const w = await mountPicker({ enabled: false })
    expect(w.get('[data-testid="creation-real-memory-closed"]').text()).toContain('未开放')
    expect(api.listMemoryItems).not.toHaveBeenCalled()
  })

  it('R16 收窄文案：明确仅预览、勾选不会进入本次生成，不承诺生成使用记忆', async () => {
    const w = await mountPicker()
    const panelText = w.get('[data-testid="creation-real-memory-panel"]').text()
    expect(panelText).toContain('仅预览')
    expect(panelText).toContain('不会进入本次生成请求')
    expect(panelText).not.toContain('会进入本次生成范围')
    expect(w.get('[data-testid="creation-real-memory-preview-disclaimer"]').text()).toContain('不会进入本次生成请求')
  })

  it('R16 generation_eligible=false 条目复选框禁用且不可勾选，仅可管理', async () => {
    api.listMemoryItems.mockResolvedValue({
      items: [memoryItem({ id: 'm-bad', generation_eligible: false, eligibility_reasons: ['来源已失效'] })],
      next_cursor: null
    })
    const w = await mountPicker()
    const checkbox = w.get('[data-testid="creation-real-memory-check-m-bad"]')
    expect(checkbox.attributes('disabled')).toBeDefined()
    expect(w.get('[data-testid="creation-real-memory-ineligible"]').text()).toContain('不可勾选')
    expect(w.get('[data-testid="creation-real-memory-ineligible"]').text()).toContain('来源已失效')

    await checkbox.setValue(true)
    await flushPromises()
    expect(w.find('[data-testid="creation-real-memory-preview-item-m-bad"]').exists()).toBe(false)
    expect(w.emitted('selection-change')?.at(-1)?.[0]).toEqual([])
  })

  it('R16 切换作品清空选择与预览并按新作品重新加载', async () => {
    const w = await mountPicker({ writingId: 'w1' })
    await w.get('[data-testid="creation-real-memory-check-m1"]').setValue(true)
    await flushPromises()
    expect(w.get('[data-testid="creation-real-memory-count"]').text()).toContain('1')

    await w.setProps({ writingId: 'w2' })
    await flushPromises()
    expect(w.find('[data-testid="creation-real-memory-preview-item-m1"]').exists()).toBe(false)
    expect(w.get('[data-testid="creation-real-memory-preview-empty"]').exists()).toBe(true)
    expect(w.emitted('selection-change')?.at(-1)?.[0]).toEqual([])
    expect(api.listMemoryItems).toHaveBeenCalledTimes(2)
  })

  it('R16 换作品时旧作品在途列表响应被丢弃，不残留到新作品', async () => {
    let resolveList: (value: { items: MemoryItem[] }) => void = () => {}
    api.listMemoryItems.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveList = resolve
        })
    )
    const w = await mountPicker({ writingId: 'w1' })
    await w.setProps({ writingId: 'w2' })
    await flushPromises()
    resolveList({ items: [memoryItem({ id: 'old-writing-item' })] })
    await flushPromises()
    expect(w.find('[data-testid="creation-real-memory-item-old-writing-item"]').exists()).toBe(false)
  })

  it('加载失败展示错误并可重试', async () => {
    api.listMemoryItems.mockRejectedValueOnce(new Error('network down'))
    const w = await mountPicker()
    expect(w.get('[data-testid="creation-real-memory-error"]').text()).toContain('network down')
    api.listMemoryItems.mockResolvedValueOnce({ items: [memoryItem()], next_cursor: null })
    await w.get('[data-testid="creation-real-memory-refresh"]').trigger('click')
    await flushPromises()
    expect(w.find('[data-testid="creation-real-memory-item-m1"]').exists()).toBe(true)
  })
})
