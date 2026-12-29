/**
 * B0-1 / B0-3 回归：退出/换号/同号重登/卸载后的旧导出响应零下载零事件；
 * 防抖窗口内旧预览响应不得恢复可导出状态，新预览失败一律禁用导出。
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
const SHA_B = 'b'.repeat(64)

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
  for (let i = 0; i < 6; i++) await Promise.resolve()
}

async function mountOpenPanel(): Promise<VueWrapper> {
  const wrapper = mount(PersonalNoteMaterialPanel, { attachTo: document.body })
  await wrapper.get('[data-testid="material-panel-toggle"]').trigger('click')
  await settle()
  return wrapper
}

describe('B0-1 选集导出账号与卸载隔离（JSON / Markdown / 同号重登 / 卸载）', () => {
  let clickSpy: ReturnType<typeof vi.spyOn>
  let urlSpy: ReturnType<typeof vi.fn>

  beforeEach(() => {
    vi.useFakeTimers()
    vi.mocked(api.post).mockClear()
    setAuthScope('user-a')
    localStorage.clear()
    clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    urlSpy = vi.fn(() => 'blob:b0')
    Object.defineProperty(URL, 'createObjectURL', { value: urlSpy, configurable: true })
    Object.defineProperty(URL, 'revokeObjectURL', { value: vi.fn(), configurable: true })
    vi.mocked(api.post).mockImplementation(((url: string) => {
      if (url === '/personal/notes/material-preview') {
        return Promise.resolve(previewPayload([item('n1')], SHA_A))
      }
      return Promise.resolve(new Blob(['{"ok":true}'], { type: 'application/json' }))
    }) as never)
  })

  afterEach(() => {
    setAuthScope(null)
    vi.useRealTimers()
    vi.restoreAllMocks()
    localStorage.clear()
  })

  it.each(['json', 'markdown'] as const)('%s：发起导出后退出登录（URL 已跳转）才释放成功响应 → 零下载零事件', async (fmt) => {
    const d = deferred<Blob>()
    vi.mocked(api.post).mockImplementation(((url: string) => {
      if (url === '/personal/notes/material-preview') return Promise.resolve(previewPayload([item('n1')]))
      if (String(url).startsWith('/personal/notes/material-export')) return d.promise
      return Promise.reject(new Error('unexpected'))
    }) as never)

    const wrapper = await mountOpenPanel()
    const testid = fmt === 'json' ? 'export-selection-json' : 'export-selection-md'
    await wrapper.get(`[data-testid="${testid}"]`).trigger('click')
    await settle()
    expect(vi.mocked(api.post).mock.calls.some((c) => String(c[0]).includes('material-export'))).toBe(true)

    // 模拟退出登录跳转 /login（authScope 变 null，authGeneration 递增）
    setAuthScope(null)
    d.resolve(new Blob(['secret-export'], { type: 'application/json' }))
    await settle()

    expect(urlSpy).not.toHaveBeenCalled()
    expect(clickSpy).not.toHaveBeenCalled()
    expect(wrapper.emitted('exported')).toBeUndefined()
    expect(wrapper.get('[data-testid="export-selection-status"]').text()).toBe('')
    wrapper.unmount()
  })

  it('A→B 切换后旧响应丢弃；组件卸载后旧响应丢弃并中止请求信号', async () => {
    const dA = deferred<Blob>()
    const dB = deferred<Blob>()
    let exportCall = 0
    const signals: Array<AbortSignal | undefined> = []
    vi.mocked(api.post).mockImplementation(((url: string, _b?: unknown, cfg?: { signal?: AbortSignal }) => {
      if (url === '/personal/notes/material-preview') return Promise.resolve(previewPayload([item('n1')]))
      exportCall += 1
      signals.push(cfg?.signal)
      return exportCall === 1 ? dA.promise : dB.promise
    }) as never)

    const w1 = await mountOpenPanel()
    await w1.get('[data-testid="export-selection-json"]').trigger('click')
    await settle()
    setAuthScope('user-b')
    dA.resolve(new Blob(['a-only']))
    await settle()
    expect(clickSpy).not.toHaveBeenCalled()
    expect(w1.emitted('exported')).toBeUndefined()
    w1.unmount()
    expect(signals[0]?.aborted).toBe(false) // 已完成的请求不在在途集合中

    // 组件直接卸载（不改 authScope）：仍在途的请求被中止且响应丢弃
    const w2 = await mountOpenPanel()
    await w2.get('[data-testid="export-selection-json"]').trigger('click')
    await settle()
    w2.unmount()
    expect(signals[1]?.aborted).toBe(true)
    dB.resolve(new Blob(['after-unmount']))
    await settle()
    expect(clickSpy).not.toHaveBeenCalled()
  })

  it('A→退出→A（同账号重新登录）后，首次会话的迟到导出响应仍不得下载', async () => {
    const d = deferred<Blob>()
    vi.mocked(api.post).mockImplementation(((url: string) => {
      if (url === '/personal/notes/material-preview') return Promise.resolve(previewPayload([item('n1')]))
      return d.promise
    }) as never)

    // 不卸载组件（模拟父级 key 未变场景下的直接 authScope 往返），靠 authGeneration 代次拦截
    const wrapper = await mountOpenPanel()
    await wrapper.get('[data-testid="export-selection-json"]').trigger('click')
    await settle()
    setAuthScope(null)
    setAuthScope('user-a') // 同一账号 ID，但代次已递增
    d.resolve(new Blob(['first-session-export']))
    await settle()

    expect(urlSpy).not.toHaveBeenCalled()
    expect(clickSpy).not.toHaveBeenCalled()
    expect(wrapper.emitted('exported')).toBeUndefined()
    wrapper.unmount()
  })

  it('正常成功对照：身份未变时 JSON 与 Markdown 正常下载并发出成功事件，且携带预览指纹', async () => {
    const wrapper = await mountOpenPanel()
    for (const [testid, fmt] of [['export-selection-json', 'json'], ['export-selection-md', 'markdown']] as const) {
      await wrapper.get(`[data-testid="${testid}"]`).trigger('click')
      await settle()
      expect(wrapper.emitted('exported')?.at(-1)?.[0]).toMatchObject({ scope: 'selection', format: fmt, itemCount: 1, selectionSha256: SHA_A })
      const exportCalls = vi.mocked(api.post).mock.calls.filter((c) => String(c[0]).includes('material-export'))
      const last = exportCalls[exportCalls.length - 1]
      expect((last?.[1] as Record<string, unknown>).expected_selection_sha256).toBe(SHA_A)
    }
    expect(clickSpy).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('后端返回 409 selection_changed（responseType=blob 的 Blob 错误体）：不触发下载、不自动重提导出、刷新预览供确认', async () => {
    let previewCount = 0
    let exportCount = 0
    vi.mocked(api.post).mockImplementation(((url: string) => {
      if (url === '/personal/notes/material-preview') {
        previewCount += 1
        return Promise.resolve(previewPayload(previewCount === 1 ? [item('n1')] : [item('n1'), item('n2')], previewCount === 1 ? SHA_A : SHA_B))
      }
      exportCount += 1
      const body = new Blob([JSON.stringify({ detail: { code: 'selection_changed', message: '选集已变化' } })], { type: 'application/json' })
      return Promise.reject({ response: { status: 409, data: body } })
    }) as never)

    const wrapper = await mountOpenPanel()
    await wrapper.get('[data-testid="export-selection-json"]').trigger('click')
    await settle()

    expect(clickSpy).not.toHaveBeenCalled()
    expect(wrapper.emitted('exported')).toBeUndefined()
    expect(exportCount).toBe(1) // 严禁自动重新提交导出
    expect(previewCount).toBe(2) // 自动刷新只读预览供用户核对
    expect(wrapper.find('[data-testid="material-preview-list"]').text()).toContain('标题-n2')
    wrapper.unmount()
  })
})

describe('B0-3 防抖窗口与失败预览竞态（对应 review-40f2312/preview.ps1）', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.mocked(api.post).mockClear()
    setAuthScope(null)
    localStorage.clear()
    Object.defineProperty(URL, 'createObjectURL', { value: vi.fn(() => 'blob:x'), configurable: true })
    Object.defineProperty(URL, 'revokeObjectURL', { value: vi.fn(), configurable: true })
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('在途旧预览在防抖窗口内返回 → 导出保持禁用；随后新预览 503 → 报错可见且导出仍禁用', async () => {
    const firstInflight = deferred<Record<string, unknown>>()
    let previewCalls = 0
    vi.mocked(api.post).mockImplementation(((url: string, body?: Record<string, unknown>) => {
      if (url !== '/personal/notes/material-preview') {
        return Promise.resolve(new Blob(['{}']))
      }
      previewCalls += 1
      const q = String(body?.q || '')
      if (previewCalls === 1) {
        // 首次打开先给一个干净基线预览
        return Promise.resolve(previewPayload([item('n1', '基线正文')], SHA_A))
      }
      if (previewCalls === 2 && q === '') {
        // 或者由刷新触发在途请求（下面用防抖前窗口控制）
      }
      if (q === 'hold-q') return firstInflight.promise
      if (q === 'no-match') return Promise.reject({ response: { status: 503, data: { detail: 'synthetic unavailable' } } })
      return Promise.resolve(previewPayload([item('n1')], SHA_B))
    }) as never)

    const wrapper = mount(PersonalNoteMaterialPanel, { attachTo: document.body })
    await wrapper.get('[data-testid="material-panel-toggle"]').trigger('click')
    await settle()
    expect(wrapper.get('[data-testid="material-preview-panel"]').attributes('data-preview-dirty')).toBe('false')

    // 第一步：发起 hold-q 并推进防抖让它在途
    await wrapper.get('[data-testid="material-q"]').setValue('hold-q')
    await settle(210)
    expect(previewCalls).toBe(2)
    expect((wrapper.get('[data-testid="export-selection-json"]').element as HTMLButtonElement).disabled).toBe(true)

    // 第二步：防抖窗口内（<200ms）改关键词为 no-match，立即失效 hold-q 请求
    await wrapper.get('[data-testid="material-q"]').setValue('no-match')
    expect(wrapper.get('[data-testid="material-preview-panel"]').attributes('data-preview-dirty')).toBe('true')

    // 第三步：防抖结束前释放旧请求成功响应（对应复核脚本时序）
    firstInflight.resolve(previewPayload([item('old', '旧预览正文不应恢复可导出')], SHA_A))
    await settle(65)
    expect(wrapper.get('[data-testid="material-preview-panel"]').attributes('data-preview-dirty')).toBe('true')
    expect((wrapper.get('[data-testid="export-selection-json"]').element as HTMLButtonElement).disabled).toBe(true)
    expect(wrapper.find('[data-testid="material-preview-list"]').text()).not.toContain('旧预览正文不应恢复可导出')

    // 第四步：防抖到点发出新预览 no-match → 503 失败
    await settle(300)
    expect(previewCalls).toBe(3)
    expect(wrapper.get('[data-testid="material-error"]').isVisible()).toBe(true)
    expect(wrapper.get('[data-testid="material-preview-panel"]').attributes('data-preview-dirty')).toBe('true')
    expect((wrapper.get('[data-testid="export-selection-json"]').element as HTMLButtonElement).disabled).toBe(true)
    expect((wrapper.get('[data-testid="export-selection-md"]').element as HTMLButtonElement).disabled).toBe(true)

    // 点击导出也不发出任何 material-export 请求
    await wrapper.get('[data-testid="export-selection-json"]').trigger('click')
    await settle()
    expect(vi.mocked(api.post).mock.calls.filter((c) => String(c[0]).includes('material-export')).length).toBe(0)
    wrapper.unmount()
  })

  it('在途预览期间用户又输入（即使新防抖尚未触发），旧响应的筛选签名不匹配也绝不提交', async () => {
    const slow = deferred<Record<string, unknown>>()
    let call = 0
    vi.mocked(api.post).mockImplementation(((url: string, body?: Record<string, unknown>) => {
      if (url !== '/personal/notes/material-preview') return Promise.resolve(new Blob(['{}']))
      call += 1
      if (call === 1) return Promise.resolve(previewPayload([item('n1', '初始预览内容')], SHA_A))
      if (body?.q === 'slow') return slow.promise
      return Promise.resolve(previewPayload([item('n2', '新条件内容')], SHA_B))
    }) as never)

    const wrapper = await mountOpenPanel()
    await wrapper.get('[data-testid="material-q"]').setValue('slow')
    await settle(210) // slow 已发出且在途
    await wrapper.get('[data-testid="material-q"]').setValue('faster') // 新防抖 200ms 未到期
    slow.resolve(previewPayload([item('n9', 'slow 条件结果')], SHA_A))
    await settle(10) // 仍未到 faster 防抖点
    expect(wrapper.get('[data-testid="material-preview-panel"]').attributes('data-preview-dirty')).toBe('true')
    expect(wrapper.find('[data-testid="material-preview-list"]').text()).toContain('初始预览内容')
    expect(wrapper.find('[data-testid="material-preview-list"]').text()).not.toContain('slow 条件结果')
    await settle(250) // faster 预览完成
    expect(wrapper.find('[data-testid="material-preview-list"]').text()).toContain('新条件内容')
    expect(wrapper.get('[data-testid="material-preview-panel"]').attributes('data-preview-dirty')).toBe('false')
    wrapper.unmount()
  })
})
