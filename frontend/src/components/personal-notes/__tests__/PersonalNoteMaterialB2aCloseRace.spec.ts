/**
 * B2a 回归（review-ea42911）：收起选集面板（按钮收起 / Esc）后，先前已确认导出的迟到响应
 * 不得再触发下载、成功提示或 exported 事件；同时中止在途请求并复位导出状态，
 * 关闭后立即重开、以及下一次正常导出（JSON / Markdown）不受影响。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount, type VueWrapper } from '@vue/test-utils'

vi.mock('@/utils/axios', () => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn(), delete: vi.fn() }
}))

import { api } from '@/utils/axios'
import { setAuthScope } from '@/utils/authScope'
import PersonalNoteMaterialPanel from '../PersonalNoteMaterialPanel.vue'

const SHA_A = 'a'.repeat(64)

function item(id: string, body = '正文'): Record<string, unknown> {
  return {
    note_id: id, title: `标题-${id}`, body, event_time: '2026-12-28T00:00:00Z',
    timezone: 'UTC', tags: ['shared'], version: 1, word_count: 2, char_count: body.length, non_ws_char_count: body.length
  }
}

function previewPayload(items: Array<Record<string, unknown>>, sha = SHA_A): Record<string, unknown> {
  return {
    mode: 'material_preview', export_scope: 'selection', filter_timezone: 'UTC',
    filters: { timezone: 'UTC', tags: [], tag_mode: 'any', q: '' },
    excluded_note_ids: [], item_count: items.length,
    total_word_count: items.length * 2, total_char_count: 10, total_non_ws_char_count: 10,
    word_count_definition: '定义', selection_sha256: sha, items
  }
}

function deferred<T>() {
  let resolve!: (v: T) => void
  let reject!: (e: unknown) => void
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

async function settle(ms = 0): Promise<void> {
  await vi.advanceTimersByTimeAsync(ms)
  for (let i = 0; i < 8; i++) await Promise.resolve()
}

async function mountAndOpen(): Promise<VueWrapper> {
  const wrapper = mount(PersonalNoteMaterialPanel, { attachTo: document.body })
  await wrapper.get('[data-testid="material-panel-toggle"]').trigger('click')
  await settle()
  return wrapper
}

describe('B2a 收起面板后迟到导出响应零下载（按钮收起 / Esc / 关闭重开 / 下次导出正常）', () => {
  let clickSpy: ReturnType<typeof vi.spyOn>
  let urlSpy: ReturnType<typeof vi.fn>

  beforeEach(() => {
    vi.useFakeTimers()
    vi.mocked(api.post).mockClear()
    setAuthScope('user-a')
    localStorage.clear()
    clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    urlSpy = vi.fn(() => 'blob:b2a')
    Object.defineProperty(URL, 'createObjectURL', { value: urlSpy, configurable: true })
    Object.defineProperty(URL, 'revokeObjectURL', { value: vi.fn(), configurable: true })
  })

  afterEach(() => {
    setAuthScope(null)
    vi.useRealTimers()
    vi.restoreAllMocks()
    localStorage.clear()
  })

  it.each(['json', 'markdown'] as const)('%s：导出在途时点击按钮收起面板 → 请求被中止、迟到成功响应零下载；重开后下一次导出正常', async (fmt) => {
    const d = deferred<Blob>()
    const signals: Array<AbortSignal | undefined> = []
    let exportCalls = 0
    vi.mocked(api.post).mockImplementation(((url: string, _b?: unknown, cfg?: { signal?: AbortSignal }) => {
      if (url === '/personal/notes/material-preview') return Promise.resolve(previewPayload([item('n1')]))
      exportCalls += 1
      signals.push(cfg?.signal)
      if (exportCalls === 1) return d.promise
      return Promise.resolve(new Blob(['{"ok":true}'], { type: 'application/json' }))
    }) as never)

    const wrapper = await mountAndOpen()
    const testid = fmt === 'json' ? 'export-selection-json' : 'export-selection-md'
    const otherTestid = fmt === 'json' ? 'export-selection-md' : 'export-selection-json'
    await wrapper.get(`[data-testid="${testid}"]`).trigger('click')
    await settle()
    expect(exportCalls).toBe(1)
    // 导出在途时两个导出按钮均禁用
    expect((wrapper.get(`[data-testid="${otherTestid}"]`).element as HTMLButtonElement).disabled).toBe(true)

    // 收起面板：面板不可见、在途请求被中止
    await wrapper.get('[data-testid="material-panel-toggle"]').trigger('click')
    expect(wrapper.find('[data-testid="material-panel"]').exists()).toBe(false)
    expect(signals[0]?.aborted).toBe(true)

    // 释放迟到的成功响应：零 createObjectURL、零点击下载、零 exported 事件、零成功提示
    d.resolve(new Blob(['late-selection-export'], { type: 'application/json' }))
    await settle()
    expect(urlSpy).not.toHaveBeenCalled()
    expect(clickSpy).not.toHaveBeenCalled()
    expect(wrapper.emitted('exported')).toBeUndefined()
    expect(wrapper.find('[data-testid="material-error"]').exists()).toBe(false)

    // 重新打开：预览重新加载完成、导出状态已复位、下一次导出正常
    await wrapper.get('[data-testid="material-panel-toggle"]').trigger('click')
    await settle()
    expect(wrapper.get('[data-testid="material-panel"]').isVisible()).toBe(true)
    expect(wrapper.find('[data-testid="material-error"]').exists()).toBe(false)
    expect((wrapper.get(`[data-testid="${testid}"]`).element as HTMLButtonElement).disabled).toBe(false)
    await wrapper.get(`[data-testid="${testid}"]`).trigger('click')
    await settle()
    expect(exportCalls).toBe(2)
    expect(urlSpy).toHaveBeenCalledTimes(1)
    expect(clickSpy).toHaveBeenCalledTimes(1)
    expect(wrapper.emitted('exported')?.at(-1)?.[0]).toMatchObject({ scope: 'selection', format: fmt, itemCount: 1, selectionSha256: SHA_A })
    expect(wrapper.get('[data-testid="export-selection-status"]').text()).toContain('已导出选集素材 1 条')
    wrapper.unmount()
  })

  it('Esc 收起：导出在途时按 Esc → 面板关闭、请求中止、迟到响应零下载；重开后可正常导出', async () => {
    const d = deferred<Blob>()
    const signals: Array<AbortSignal | undefined> = []
    let exportCalls = 0
    vi.mocked(api.post).mockImplementation(((url: string, _b?: unknown, cfg?: { signal?: AbortSignal }) => {
      if (url === '/personal/notes/material-preview') return Promise.resolve(previewPayload([item('n1')]))
      exportCalls += 1
      signals.push(cfg?.signal)
      if (exportCalls === 1) return d.promise
      return Promise.resolve(new Blob(['ok']))
    }) as never)

    const wrapper = await mountAndOpen()
    await wrapper.get('[data-testid="export-selection-md"]').trigger('click')
    await settle()
    expect(exportCalls).toBe(1)

    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await settle()
    expect(wrapper.find('[data-testid="material-panel"]').exists()).toBe(false)
    expect(signals[0]?.aborted).toBe(true)

    d.resolve(new Blob(['late-after-esc']))
    await settle()
    expect(urlSpy).not.toHaveBeenCalled()
    expect(clickSpy).not.toHaveBeenCalled()
    expect(wrapper.emitted('exported')).toBeUndefined()

    await wrapper.get('[data-testid="material-panel-toggle"]').trigger('click')
    await settle()
    await wrapper.get('[data-testid="export-selection-md"]').trigger('click')
    await settle()
    expect(exportCalls).toBe(2)
    expect(urlSpy).toHaveBeenCalledTimes(1)
    expect(clickSpy).toHaveBeenCalledTimes(1)
    expect(wrapper.emitted('exported')?.at(-1)?.[0]).toMatchObject({ scope: 'selection', format: 'markdown' })
    wrapper.unmount()
  })

  it('关闭后立即重开：旧请求在重开后才返回 → 仍按旧令牌丢弃，不污染新会话的成功提示', async () => {
    const oldReq = deferred<Blob>()
    let exportCalls = 0
    vi.mocked(api.post).mockImplementation(((url: string) => {
      if (url === '/personal/notes/material-preview') return Promise.resolve(previewPayload([item('n1')]))
      exportCalls += 1
      if (exportCalls === 1) return oldReq.promise
      return Promise.resolve(new Blob(['new-ok']))
    }) as never)

    const wrapper = await mountAndOpen()
    await wrapper.get('[data-testid="export-selection-json"]').trigger('click')
    await settle()
    expect(exportCalls).toBe(1)

    // 收起后立即重开（未等旧响应返回）
    await wrapper.get('[data-testid="material-panel-toggle"]').trigger('click')
    await wrapper.get('[data-testid="material-panel-toggle"]').trigger('click')
    await settle()
    expect(wrapper.get('[data-testid="material-panel"]').isVisible()).toBe(true)

    // 旧请求此时才返回成功
    oldReq.resolve(new Blob(['stale-response-after-reopen']))
    await settle()
    expect(urlSpy).not.toHaveBeenCalled()
    expect(clickSpy).not.toHaveBeenCalled()
    expect(wrapper.emitted('exported')).toBeUndefined()
    expect(wrapper.get('[data-testid="export-selection-status"]').text()).toBe('')
    expect(wrapper.find('[data-testid="material-error"]').exists()).toBe(false)

    // 新会话的导出正常且只触发一次下载
    await wrapper.get('[data-testid="export-selection-json"]').trigger('click')
    await settle()
    expect(exportCalls).toBe(2)
    expect(urlSpy).toHaveBeenCalledTimes(1)
    expect(clickSpy).toHaveBeenCalledTimes(1)
    expect(wrapper.emitted('exported')).toHaveLength(1)
    expect(wrapper.emitted('exported')?.[0]?.[0]).toMatchObject({ scope: 'selection', format: 'json' })
    wrapper.unmount()
  })

  it('收起时若在途导出随后以错误返回：不显示错误提示、不自动重试、重开后仍可手动导出', async () => {
    const d = deferred<Blob>()
    let exportCalls = 0
    vi.mocked(api.post).mockImplementation(((url: string) => {
      if (url === '/personal/notes/material-preview') return Promise.resolve(previewPayload([item('n1')]))
      exportCalls += 1
      if (exportCalls === 1) return d.promise
      return Promise.resolve(new Blob(['ok']))
    }) as never)

    const wrapper = await mountAndOpen()
    await wrapper.get('[data-testid="export-selection-json"]').trigger('click')
    await settle()
    await wrapper.get('[data-testid="material-panel-toggle"]').trigger('click')
    d.reject(new Error('canceled after close'))
    await settle()
    expect(wrapper.find('[data-testid="material-error"]').exists()).toBe(false)

    await wrapper.get('[data-testid="material-panel-toggle"]').trigger('click')
    await settle()
    expect(wrapper.find('[data-testid="material-error"]').exists()).toBe(false)
    await wrapper.get('[data-testid="export-selection-json"]').trigger('click')
    await settle()
    expect(exportCalls).toBe(2)
    expect(clickSpy).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })
})