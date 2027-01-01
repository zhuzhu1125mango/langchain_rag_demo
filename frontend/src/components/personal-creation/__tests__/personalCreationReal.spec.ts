import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount, flushPromises, type VueWrapper } from '@vue/test-utils'
import { nextTick } from 'vue'
import { RouterView, createMemoryHistory, createRouter, type Router } from 'vue-router'

import { setAuthScope } from '@/utils/authScope'
import { getToken } from '@/utils/auth'
import PersonalCreationReal from '../PersonalCreationReal.vue'

const writingsApi = vi.hoisted(() => ({
  listWritings: vi.fn(),
  getWritingDetail: vi.fn(),
  getWritingVersion: vi.fn(),
  saveWritingVersion: vi.fn(),
  saveWritingOutline: vi.fn(),
  confirmWritingOutline: vi.fn(),
  getWritingSourceMap: vi.fn(),
  getDerivedCleanupPreview: vi.fn(),
  decideDerivedCleanup: vi.fn(),
  retryDerivedCleanup: vi.fn(),
  recoverManualCleanup: vi.fn(),
  exportWriting: vi.fn(),
  createMaterialSnapshot: vi.fn(),
  createWriting: vi.fn(),
  generateWriting: vi.fn(),
  getGenerationBatch: vi.fn(),
  cancelGenerationBatch: vi.fn(),
  listGenerationBatches: vi.fn()
}))

const notesApi = vi.hoisted(() => ({
  listPersonalNotes: vi.fn(),
  getPersonalNote: vi.fn(),
  previewPersonalNoteMaterials: vi.fn()
}))

const envApi = vi.hoisted(() => ({ getCreationEnvironment: vi.fn() }))

vi.mock('@/queries/personalWritings', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/queries/personalWritings')>()
  return { ...actual, ...writingsApi }
})
vi.mock('@/queries/personalNotes', () => ({ ...notesApi }))
vi.mock('@/queries/creationEnvironment', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/queries/creationEnvironment')>()
  return { ...actual, ...envApi }
})
vi.mock('@/utils/auth', () => ({ getToken: vi.fn(() => 'token-a'), setToken: vi.fn() }))

import {
  decideDerivedCleanup,
  getDerivedCleanupPreview,
  getWritingDetail,
  getWritingVersion,
  listWritings,
  retryDerivedCleanup,
  saveWritingVersion
} from '@/queries/personalWritings'
import { getPersonalNote, listPersonalNotes } from '@/queries/personalNotes'
import { getCreationEnvironment } from '@/queries/creationEnvironment'

function version(no: number, kind: 'outline' | 'final' = 'final', title?: string) {
  return {
    id: `v${no}-id`,
    writing_id: 'w1',
    version: no,
    parent_version_id: no > 1 ? `v${no - 1}-id` : null,
    kind,
    variant: kind === 'outline' ? 'none' : 'manual',
    title: title ?? (kind === 'outline' ? `Outline ${no}` : `Final ${no}`),
    paragraphs: [{ paragraph_id: `p${no}`, role: 'paragraph', text: `text ${no}` }],
    content_sha256: `sha-${no}`
  }
}

function summary(v: ReturnType<typeof version>) {
  const { paragraphs, ...rest } = v
  return { ...rest, paragraph_count: paragraphs.length }
}

/** R7：构造后端 409 source_invalidated 响应（字段按并行后端契约，前端容错读取）。 */
function sourceLockError(actions: string[] = ['keep_independent', 'purge_auto', 'retry_cleanup', 'recover_manual_only']) {
  return {
    response: {
      status: 409,
      data: {
        detail: {
          code: 'source_invalidated',
          message: '来源已失效，无法写入旧稿',
          derived_cleanup_status: 'pending_decision',
          snapshot_valid: false,
          recovery_required: true,
          available_actions: actions
        }
      }
    }
  }
}

function detailFixture(over: Record<string, unknown> = {}) {
  const versions = [version(1, 'outline'), version(2, 'outline'), version(3, 'final', 'Final Three')]
  const { writing: writingOver, ...rest } = over as { writing?: Record<string, unknown> }
  return {
    writing: {
      id: 'w1',
      title: 'My Writing',
      status: 'ready',
      current_version: 3,
      derived_cleanup_status: 'none',
      preservation_decision: null,
      warning: null,
      ...(writingOver ?? {})
    },
    current_version: 3,
    current_version_detail: versions[2],
    versions_summary: versions.map(summary),
    confirmation: null,
    confirmation_status: { current: true, outline_version: 2, outline_version_id: 'v2-id' },
    snapshot_validity: { valid: true },
    ...rest
  }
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

let wrapper: VueWrapper | null = null
let router: Router

async function mountReal(): Promise<VueWrapper> {
  router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/personal/creation', component: PersonalCreationReal },
      { path: '/personal/notes', component: { template: '<div data-testid="notes-dest">notes</div>' } }
    ]
  })
  await router.push('/personal/creation?mode=real')
  await router.isReady()
  wrapper = mount(
    { components: { RouterView }, template: '<RouterView />' },
    {
      attachTo: document.body,
      global: {
        plugins: [router],
        stubs: {
          PageHeader: { template: '<header><slot name="actions" /></header>' },
          RouterLink: { template: '<a><slot /></a>' }
        }
      }
    }
  )
  await flushPromises()
  return wrapper
}

async function mountWithWriting(): Promise<VueWrapper> {
  sessionStorage.setItem('p3a-real-writing-id:user-a', 'w1')
  return mountReal()
}

async function goEdit(w: VueWrapper): Promise<void> {
  await w.get('[data-testid="creation-real-step-edit"]').trigger('click')
  await flushPromises()
  await nextTick()
}

describe('PersonalCreationReal R1/R3/R4/R5 正式创作页', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    setAuthScope('user-a')
    envApi.getCreationEnvironment.mockResolvedValue({ environment: 'test', realCreationEnabled: null, raw: {} })
    writingsApi.listWritings.mockResolvedValue({ items: [], next_cursor: null })
    notesApi.listPersonalNotes.mockResolvedValue({ items: [], next_cursor: null, tz: 'Asia/Shanghai', range: {} })
    writingsApi.getWritingDetail.mockResolvedValue(detailFixture())
    writingsApi.getWritingVersion.mockImplementation(async (_id: string, no: number) => ({ version: version(no, no <= 2 ? 'outline' : 'final') }))
    writingsApi.getWritingSourceMap.mockResolvedValue({ version: 3, items: [] })
    writingsApi.getDerivedCleanupPreview.mockResolvedValue({
      writing_id: 'w1',
      counts: { versions: 3, auto_paragraphs: 0, handwritten_paragraphs: 1, source_links: 0 }
    })
    writingsApi.saveWritingVersion.mockResolvedValue({ version: version(4, 'final', 'Saved') })
    writingsApi.saveWritingOutline.mockResolvedValue({ version: version(4, 'outline') })
    writingsApi.confirmWritingOutline.mockResolvedValue({ confirmation: { id: 'c1' } })
    writingsApi.decideDerivedCleanup.mockResolvedValue({ writing: { id: 'w1', derived_cleanup_status: 'cleaned' } })
    writingsApi.retryDerivedCleanup.mockResolvedValue({ writing: { id: 'w1', derived_cleanup_status: 'cleaned' } })
    writingsApi.generateWriting.mockResolvedValue({ batch: { id: 'b1', status: 'pending' } })
    writingsApi.getGenerationBatch.mockResolvedValue({ batch: { id: 'b1', status: 'succeeded' } })
    writingsApi.cancelGenerationBatch.mockResolvedValue({ batch: { id: 'b1', status: 'cancelled' } })
    writingsApi.listGenerationBatches.mockResolvedValue({ items: [] })
    notesApi.getPersonalNote.mockResolvedValue({ current_revision: { body: 'NOTE BODY' } })
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:mock')
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  })

  afterEach(() => {
    wrapper?.unmount()
    wrapper = null
    setAuthScope(null)
    document.body.innerHTML = ''
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('R4 首屏拉作品列表而非笔记详情；列表可打开作品', async () => {
    writingsApi.listWritings.mockResolvedValueOnce({
      items: [{ id: 'w1', title: '我的文章', status: 'ready', current_version: 3, updated_at: '2026-12-30T10:00:00Z' }],
      next_cursor: null
    })
    const w = await mountReal()
    expect(listWritings).toHaveBeenCalled()
    expect(listPersonalNotes).not.toHaveBeenCalled()
    expect(w.get('[data-testid="creation-real-writing-list"]').text()).toContain('我的文章')

    await w.get('[data-testid="creation-real-writing-open-w1"]').trigger('click')
    await flushPromises()
    expect(getWritingDetail).toHaveBeenCalledWith('w1')
    expect(w.find('[data-testid="creation-real-outline-step"]').exists()).toBe(true)
  })

  it('R4 状态过滤与搜索参数透传，搜索框有防抖', async () => {
    const w = await mountReal()
    await w.get('[data-testid="creation-real-writing-status-filter"]').setValue('ready')
    await flushPromises()
    expect(listWritings).toHaveBeenLastCalledWith(expect.objectContaining({ status: 'ready' }))

    vi.useFakeTimers()
    await w.get('[data-testid="creation-real-writing-search"]').setValue('周报')
    await vi.advanceTimersByTimeAsync(400)
    await flushPromises()
    expect(listWritings).toHaveBeenLastCalledWith(expect.objectContaining({ q: '周报' }))
  })

  it('R4 作品列表分页加载更多携带 cursor', async () => {
    writingsApi.listWritings
      .mockResolvedValueOnce({ items: [{ id: 'w1', title: 'A', status: 'draft', current_version: 1 }], next_cursor: '20' })
      .mockResolvedValueOnce({ items: [{ id: 'w2', title: 'B', status: 'draft', current_version: 1 }], next_cursor: null })
    const w = await mountReal()
    expect(w.find('[data-testid="creation-real-writing-load-more"]').exists()).toBe(true)
    await w.get('[data-testid="creation-real-writing-load-more"]').trigger('click')
    await flushPromises()
    expect(listWritings).toHaveBeenLastCalledWith(expect.objectContaining({ cursor: '20' }))
    expect(w.text()).toContain('B')
  })

  it('R4 禁用 sessionStorage 时作品列表仍可用', async () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('blocked')
    })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('blocked')
    })
    const w = await mountReal()
    await flushPromises()
    expect(listWritings).toHaveBeenCalled()
    expect(w.find('[data-testid="creation-real-works-step"]').exists()).toBe(true)
  })

  it('#154 作品列表排序与定稿过滤参数透传', async () => {
    const w = await mountReal()
    await w.get('[data-testid="creation-real-writing-sort"]').setValue('title_asc')
    await flushPromises()
    expect(listWritings).toHaveBeenLastCalledWith(expect.objectContaining({ sort: 'title_asc' }))

    await w.get('[data-testid="creation-real-writing-final-filter"]').setValue('true')
    await flushPromises()
    expect(listWritings).toHaveBeenLastCalledWith(expect.objectContaining({ has_final: true }))

    await w.get('[data-testid="creation-real-writing-final-filter"]').setValue('false')
    await flushPromises()
    expect(listWritings).toHaveBeenLastCalledWith(expect.objectContaining({ has_final: false }))
  })

  it('#154 环境说明原样展示服务端 isolation_notice 与隔离模式', async () => {
    envApi.getCreationEnvironment.mockResolvedValueOnce({
      environment: 'test',
      realCreationEnabled: null,
      isProduction: false,
      isolationNotice: '服务端通知ABC：隔离由部署配置决定',
      databaseIsolation: 'server_managed',
      serverTime: '2026-12-30T10:00:00Z',
      raw: {}
    })
    const w = await mountReal()
    await flushPromises()
    expect(w.get('[data-testid="creation-real-env-notice"]').text()).toContain('服务端通知ABC')
    expect(w.get('[data-testid="creation-real-env-label"]').text()).toContain('server_managed')
  })

  it('#154 清理影响预览渲染计数与独立保留风险警示', async () => {
    writingsApi.getWritingDetail.mockResolvedValueOnce(
      detailFixture({ writing: { derived_cleanup_status: 'pending_decision' } })
    )
    writingsApi.getDerivedCleanupPreview.mockResolvedValueOnce({
      writing_id: 'w1',
      counts: { versions: 3, auto_paragraphs: 2, handwritten_paragraphs: 1, source_links: 4 },
      preserved_with_risk_warning: true,
      warning: '独立保留后将解除来源链接，风险自担'
    })
    const w = await mountWithWriting()
    await goEdit(w)
    await flushPromises()

    const preview = w.get('[data-testid="creation-real-cleanup-preview"]')
    expect(preview.text()).toContain('自动段落：2')
    expect(preview.text()).toContain('手写段落：1')
    expect(preview.text()).toContain('来源链接：4')
    expect(w.get('[data-testid="creation-real-cleanup-keep-warning"]').text()).toContain('风险自担')
  })

  it('R1 恢复旧版 v1 保存时 expected_version=最新3 且 parent_version_id=v1-id', async () => {
    const w = await mountWithWriting()
    await goEdit(w)
    await w.get('[data-testid="creation-real-version-1"]').trigger('click')
    await flushPromises()
    expect((w.get('[data-testid="creation-real-edit-title"]').element as HTMLInputElement).value).toBe('Outline 1')

    await w.get('[data-testid="creation-real-edit-title"]').setValue('FIRST')
    await w.get('[data-testid="creation-real-save-version"]').trigger('click')
    await flushPromises()

    expect(saveWritingVersion).toHaveBeenCalledWith(
      'w1',
      expect.objectContaining({ expected_version: 3, parent_version_id: 'v1-id', title: 'FIRST' })
    )
  })

  it('R3 保存中继续输入：返回后保留 SECOND/dirty/按钮可用，再保存父版本推进到 v4', async () => {
    const w = await mountWithWriting()
    await goEdit(w)
    await w.get('[data-testid="creation-real-version-1"]').trigger('click')
    await flushPromises()
    await w.get('[data-testid="creation-real-edit-title"]').setValue('FIRST')

    const save = deferred<{ version: ReturnType<typeof version> }>()
    writingsApi.saveWritingVersion.mockReturnValueOnce(save.promise)
    await w.get('[data-testid="creation-real-save-version"]').trigger('click')
    await flushPromises()

    await w.get('[data-testid="creation-real-edit-title"]').setValue('SECOND')
    writingsApi.getWritingDetail.mockResolvedValueOnce(
      detailFixture({
        current_version: 4,
        current_version_detail: version(4, 'final', 'FIRST'),
        versions_summary: [1, 2, 3, 4].map((n) => summary(version(n, n <= 2 ? 'outline' : 'final', n === 4 ? 'FIRST' : undefined)))
      })
    )
    save.resolve({ version: version(4, 'final', 'FIRST') })
    await flushPromises()

    const titleInput = w.get('[data-testid="creation-real-edit-title"]').element as HTMLInputElement
    expect(titleInput.value).toBe('SECOND')
    expect(w.find('[data-testid="creation-real-edit-dirty"]').exists()).toBe(true)
    const saveBtn = w.get('[data-testid="creation-real-save-version"]').element as HTMLButtonElement
    expect(saveBtn.disabled).toBe(false)

    writingsApi.saveWritingVersion.mockResolvedValueOnce({ version: version(5, 'final', 'SECOND') })
    writingsApi.getWritingDetail.mockResolvedValueOnce(detailFixture({ current_version: 5 }))
    await w.get('[data-testid="creation-real-save-version"]').trigger('click')
    await flushPromises()
    expect(saveWritingVersion).toHaveBeenLastCalledWith(
      'w1',
      expect.objectContaining({ expected_version: 4, parent_version_id: 'v4-id', title: 'SECOND' })
    )
  })

  it('R3 同版本重复点击不重新请求、不丢弃修改', async () => {
    const w = await mountWithWriting()
    await goEdit(w)
    await w.get('[data-testid="creation-real-version-1"]').trigger('click')
    await flushPromises()
    const callsAfterFirst = getWritingVersion.mock.calls.filter((c) => c[1] === 1).length
    expect(callsAfterFirst).toBe(1)

    await w.get('[data-testid="creation-real-edit-title"]').setValue('KEEP')
    await w.get('[data-testid="creation-real-version-1"]').trigger('click')
    await flushPromises()
    expect(getWritingVersion.mock.calls.filter((c) => c[1] === 1)).toHaveLength(callsAfterFirst)
    expect((w.get('[data-testid="creation-real-edit-title"]').element as HTMLInputElement).value).toBe('KEEP')
    expect(w.find('[data-testid="creation-real-edit-dirty"]').exists()).toBe(true)
  })

  it('R3 路由更新拦截：取消保留内容，确认抵达真实目的地', async () => {
    const w = await mountWithWriting()
    await goEdit(w)
    await w.get('[data-testid="creation-real-edit-title"]').setValue('UNSAVED')

    await router.push('/personal/creation')
    await flushPromises()
    expect(w.find('[data-testid="creation-real-leave-guard"]').exists()).toBe(true)
    await w.get('[data-testid="creation-real-leave-cancel"]').trigger('click')
    await flushPromises()
    expect(w.find('[data-testid="creation-real-leave-guard"]').exists()).toBe(false)
    expect((w.get('[data-testid="creation-real-edit-title"]').element as HTMLInputElement).value).toBe('UNSAVED')
    expect(router.currentRoute.value.fullPath).toContain('mode=real')

    await router.push('/personal/creation')
    await flushPromises()
    await w.get('[data-testid="creation-real-leave-confirm"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/personal/creation')
    expect(router.currentRoute.value.query.mode).toBeUndefined()
  })

  it('R3 路由离开拦截：确认后到达 /personal/notes', async () => {
    const w = await mountWithWriting()
    await goEdit(w)
    await w.get('[data-testid="creation-real-edit-title"]').setValue('UNSAVED')
    await router.push('/personal/notes')
    await flushPromises()
    expect(w.find('[data-testid="creation-real-leave-guard"]').exists()).toBe(true)
    await w.get('[data-testid="creation-real-leave-confirm"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/personal/notes')
    expect(document.body.textContent).toContain('notes')
  })

  it('R3 账号切换清空状态且迟到保存响应不应用到新账号', async () => {
    const w = await mountWithWriting()
    await goEdit(w)
    await w.get('[data-testid="creation-real-version-1"]').trigger('click')
    await flushPromises()
    await w.get('[data-testid="creation-real-edit-title"]').setValue('FIRST')
    const save = deferred<{ version: ReturnType<typeof version> }>()
    writingsApi.saveWritingVersion.mockReturnValueOnce(save.promise)
    await w.get('[data-testid="creation-real-save-version"]').trigger('click')
    await flushPromises()

    const detailCallsBeforeLate = getWritingDetail.mock.calls.length
    setAuthScope('user-b')
    await flushPromises()
    expect(w.find('[data-testid="creation-real-works-step"]').exists()).toBe(true)
    expect(w.find('[data-testid="creation-real-edit-title"]').exists()).toBe(false)

    save.resolve({ version: version(4, 'final', 'FIRST') })
    await flushPromises()
    expect(getWritingDetail.mock.calls.length).toBe(detailCallsBeforeLate)
    expect(listWritings).toHaveBeenCalled()
  })

  it('R3 最新定稿与最新提纲分开载入：提纲面板显示服务端 v2 而非 v1/0 段', async () => {
    const w = await mountWithWriting()
    await flushPromises()
    expect(w.find('[data-testid="creation-real-outline-step"]').exists()).toBe(true)
    expect(w.get('[data-testid="creation-real-outline-step"] h2').text()).toContain('v2')
    expect(w.findAll('[data-testid^="creation-real-outline-text-"]')).toHaveLength(1)
    expect((w.get('[data-testid="creation-real-outline-text-0"]').element as HTMLTextAreaElement).value).toBe('text 2')
    expect(w.find('[data-testid="creation-real-outline-empty"]').exists()).toBe(false)

    const outlineStep = w.get('[data-testid="creation-real-outline-step"]')
    expect(outlineStep.attributes('data-responsive-layout')).toBe('single-column-stack')
    expect(w.get('[data-testid="creation-real-memory-host"]').attributes('data-responsive-layout')).toBe('mobile-stack')
    expect(w.get('[data-testid="creation-real-gen-host"]').attributes('data-responsive-layout')).toBe('mobile-stack')
    expect(w.get('[data-testid="creation-real-outline-text-0"]').classes()).toContain('w-full')
  })

  it('P3C 提纲段落普通视图显示中文角色/来源，技术枚举收进默认折叠详情', async () => {
    writingsApi.getWritingVersion.mockImplementation(async (_id: string, no: number) => {
      if (no === 2) {
        return {
          version: {
            ...version(2, 'outline'),
            paragraphs: [
              { paragraph_id: 'oh1', role: 'heading', text: '提纲标题段', provenance: 'auto_heading' },
              {
                paragraph_id: 'op1',
                role: 'paragraph',
                text: '提纲正文段',
                provenance: 'rewritten_pending_review',
                review: { status: 'rewritten_pending_review' }
              }
            ]
          }
        }
      }
      return { version: version(no, no <= 2 ? 'outline' : 'final') }
    })
    const w = await mountWithWriting()
    await flushPromises()

    const outline = w.get('[data-testid="creation-real-outline-step"]')
    const headingChip = outline.get('[data-testid="creation-real-outline-role-chip-0"]')
    const bodyChip = outline.get('[data-testid="creation-real-outline-role-chip-1"]')
    expect(headingChip.text()).toContain('标题')
    expect(bodyChip.text()).toContain('正文')
    expect(headingChip.text()).not.toContain('heading')
    expect(bodyChip.text()).not.toContain('paragraph')
    expect(outline.text()).toContain('改写待核对')

    const headingTech = outline.get('[data-testid="creation-real-outline-para-tech-0"]')
    const bodyTech = outline.get('[data-testid="creation-real-outline-para-tech-1"]')
    expect(headingTech.attributes('open')).toBeUndefined()
    expect(bodyTech.attributes('open')).toBeUndefined()
    expect(headingTech.text()).toContain('heading')
    expect(headingTech.text()).toContain('auto_heading')
    expect(bodyTech.text()).toContain('paragraph')
    expect(bodyTech.text()).toContain('rewritten_pending_review')
    expect(bodyTech.text()).toContain('op1')

    await bodyTech.get('summary').trigger('click')
    expect(bodyTech.attributes('open')).toBeDefined()
  })

  it('P3C 移动端压缩头部保留关键 testid 与步骤切换契约，步骤条单行横滑', async () => {
    const w = await mountWithWriting()
    await flushPromises()

    const header = w.get('[data-testid="creation-real-header"]')
    expect(header.attributes('data-mobile-compact')).toBe('true')
    const steps = w.get('[data-testid="creation-real-steps"]')
    expect(steps.attributes('data-mobile-steps')).toBe('compact')
    for (const key of ['works', 'materials', 'outline', 'edit'] as const) {
      expect(w.find(`[data-testid="creation-real-step-${key}"]`).exists()).toBe(true)
    }
    // 首屏核心区域 testid 全部保留。
    expect(w.find('[data-testid="creation-real-outline-step"]').exists()).toBe(true)
    expect(w.find('[data-testid="creation-real-memory-host"]').exists()).toBe(true)
    expect(w.find('[data-testid="creation-real-memory-panel"]').exists()).toBe(true)
    expect(w.find('[data-testid="creation-real-gen-host"]').exists()).toBe(true)
    expect(w.find('[data-testid="creation-real-gen-panel"]').exists()).toBe(true)
    expect(w.find('[data-testid="creation-real-outline-text-0"]').exists()).toBe(true)

    // 步骤切换契约不被压缩改造破坏。
    await w.get('[data-testid="creation-real-step-materials"]').trigger('click')
    await flushPromises()
    expect(w.find('[data-testid="creation-real-materials-step"]').exists()).toBe(true)
    await w.get('[data-testid="creation-real-step-outline"]').trigger('click')
    await flushPromises()
    expect(w.find('[data-testid="creation-real-outline-step"]').exists()).toBe(true)
  })

  it('R3 定稿保存失败后按钮恢复可用，可原样重试并成功', async () => {
    const w = await mountWithWriting()
    await goEdit(w)
    await w.get('[data-testid="creation-real-edit-title"]').setValue('RETRY-ME')

    writingsApi.saveWritingVersion.mockRejectedValueOnce(new Error('network down'))
    await w.get('[data-testid="creation-real-save-version"]').trigger('click')
    await flushPromises()

    expect(w.find('[data-testid="creation-real-error"]').exists()).toBe(true)
    const saveBtn = w.get('[data-testid="creation-real-save-version"]').element as HTMLButtonElement
    expect(saveBtn.disabled).toBe(false)
    expect(w.find('[data-testid="creation-real-edit-dirty"]').exists()).toBe(true)

    writingsApi.saveWritingVersion.mockResolvedValueOnce({ version: version(4, 'final', 'RETRY-ME') })
    writingsApi.getWritingDetail.mockResolvedValueOnce(detailFixture({ current_version: 4 }))
    await w.get('[data-testid="creation-real-save-version"]').trigger('click')
    await flushPromises()

    expect(saveWritingVersion).toHaveBeenCalledTimes(2)
    const secondCall = saveWritingVersion.mock.calls[1]
    expect(secondCall[1]).toEqual(expect.objectContaining({ title: 'RETRY-ME', expected_version: 3 }))
    expect((w.get('[data-testid="creation-real-edit-title"]').element as HTMLInputElement).value).toBe('RETRY-ME')
    expect(w.find('[data-testid="creation-real-edit-dirty"]').exists()).toBe(false)
  })

  it('R3 提纲确认后重新拉取详情与最新提纲，不回退到定稿冒充', async () => {
    const w = await mountWithWriting()
    await flushPromises()
    const detailCallsBefore = getWritingDetail.mock.calls.length
    const versionCallsBefore = getWritingVersion.mock.calls.length

    await w.get('[data-testid="creation-real-confirm-outline"]').trigger('click')
    await flushPromises()

    expect(writingsApi.confirmWritingOutline).toHaveBeenCalledWith('w1', 2, expect.any(String))
    expect(getWritingDetail.mock.calls.length).toBe(detailCallsBefore + 1)
    expect(getWritingVersion.mock.calls.length).toBeGreaterThan(versionCallsBefore)
    expect(w.get('[data-testid="creation-real-outline-step"] h2').text()).toContain('v2')
    expect(w.findAll('[data-testid^="creation-real-outline-text-"]')).toHaveLength(1)
  })

  it('R3 导出期间切号：迟到 Blob 不触发下载', async () => {
    const w = await mountWithWriting()
    await goEdit(w)
    const exportDeferred = deferred<Blob>()
    writingsApi.exportWriting.mockReturnValueOnce(exportDeferred.promise)
    await w.get('[data-testid="creation-real-export-md"]').trigger('click')
    await flushPromises()

    setAuthScope('user-b')
    await flushPromises()
    exportDeferred.resolve(new Blob(['x']))
    await flushPromises()
    expect(URL.createObjectURL).not.toHaveBeenCalled()
    expect(HTMLAnchorElement.prototype.click).not.toHaveBeenCalled()
  })

  it('R3 提纲保存中继续编辑：晚到响应保留新输入与 dirty', async () => {
    const w = await mountWithWriting()
    await flushPromises()
    const area = w.get('[data-testid="creation-real-outline-text-0"]')
    await area.setValue('OUTLINE-EDIT')
    const save = deferred<{ version: ReturnType<typeof version> }>()
    writingsApi.saveWritingOutline.mockReturnValueOnce(save.promise)
    await w.get('[data-testid="creation-real-save-outline"]').trigger('click')
    await flushPromises()
    await area.setValue('OUTLINE-SECOND')
    writingsApi.getWritingDetail.mockResolvedValueOnce(detailFixture({ current_version: 4 }))
    save.resolve({ version: version(4, 'outline', 'Outline Two') })
    await flushPromises()
    expect((w.get('[data-testid="creation-real-outline-text-0"]').element as HTMLTextAreaElement).value).toBe('OUTLINE-SECOND')
    expect(w.find('[data-testid="creation-real-outline-dirty"]').exists()).toBe(true)
  })

  it('R5 素材摘要分页：可加载第 51 篇，列表阶段不拉详情，按需预览正文', async () => {
    listPersonalNotes.mockImplementation(async (params?: { cursor?: string }) => {
      const page = params?.cursor ? Number(params.cursor) : 0
      const items = Array.from({ length: 20 }, (_, i) => {
        const idx = page * 20 + i
        return { id: `note${idx}`, title: `Note ${idx}`, delete_state: 'active', current_version: 1 }
      })
      return { items, next_cursor: page < 2 ? String(page + 1) : null, tz: 'Asia/Shanghai', range: {} }
    })
    const w = await mountReal()
    await w.get('[data-testid="creation-real-step-materials"]').trigger('click')
    await flushPromises()
    expect(listPersonalNotes).toHaveBeenCalledTimes(1)
    expect(getPersonalNote).not.toHaveBeenCalled()

    await w.get('[data-testid="creation-real-notes-load-more"]').trigger('click')
    await flushPromises()
    await w.get('[data-testid="creation-real-notes-load-more"]').trigger('click')
    await flushPromises()
    expect(listPersonalNotes).toHaveBeenCalledTimes(3)
    expect(w.find('[data-testid="creation-real-note-note50"]').exists()).toBe(true)

    await w.get('[data-testid="creation-real-note-note50"] input').setValue(true)
    await w.get('[data-testid="creation-real-note-preview-note50"]').trigger('click')
    await flushPromises()
    expect(getPersonalNote).toHaveBeenCalledWith('note50')
    expect(w.get('[data-testid="creation-real-note-body-note50"]').text()).toContain('NOTE BODY')
  })

  it('R5 来源面板展示失效链接，清理决策调用 purge_auto', async () => {
    writingsApi.getWritingSourceMap.mockResolvedValue({
      version: 3,
      items: [
        {
          paragraph_index: 0,
          paragraph_id: 'p3',
          source_links: [
            { id: 'l1', note_id: 'n1', note_title: '随笔 A', available: false, invalid_reason: 'note_deleted', quote_hash: 'h1' }
          ]
        }
      ]
    })
    writingsApi.getWritingDetail.mockResolvedValue(
      detailFixture({ writing: { id: 'w1', status: 'ready', current_version: 3, derived_cleanup_status: 'pending_decision' } })
    )
    const w = await mountWithWriting()
    await goEdit(w)
    await flushPromises()

    expect(w.get('[data-testid="creation-real-source-panel"]').text()).toContain('随笔 A')
    expect(w.find('[data-testid="creation-real-source-invalid"]').exists()).toBe(true)
    expect(w.get('[data-testid="creation-real-cleanup-panel"]').text()).toContain('待决定')

    await w.get('[data-testid="creation-real-cleanup-purge"]').trigger('click')
    await w.get('[data-testid="creation-real-cleanup-confirm"]').trigger('click')
    await flushPromises()
    expect(decideDerivedCleanup).toHaveBeenCalledWith(
      'w1',
      expect.objectContaining({ decision: 'purge_auto', client_request_id: expect.stringContaining('cleanup-') })
    )
  })

  it('R5 清理失败显示重试并调用 retry 接口', async () => {
    writingsApi.getWritingDetail.mockResolvedValue(
      detailFixture({ writing: { id: 'w1', status: 'ready', current_version: 3, derived_cleanup_status: 'failed', derived_cleanup_last_error: 'db down' } })
    )
    const w = await mountWithWriting()
    await goEdit(w)
    await flushPromises()
    expect(w.find('[data-testid="creation-real-cleanup-retry"]').exists()).toBe(true)
    await w.get('[data-testid="creation-real-cleanup-retry"]').trigger('click')
    await flushPromises()
    expect(retryDerivedCleanup).toHaveBeenCalledWith('w1')
  })

  it('R4 生产环境且未显式核准：禁用真实入口且不请求作品列表', async () => {
    envApi.getCreationEnvironment.mockResolvedValue({ environment: 'production', realCreationEnabled: null, raw: {} })
    const w = await mountReal()
    expect(w.find('[data-testid="creation-real-env-blocked"]').exists()).toBe(true)
    expect(w.get('[data-testid="creation-real-env-detail"]').text()).toContain('生产环境')
    expect(listWritings).not.toHaveBeenCalled()
    expect(w.find('[data-testid="creation-real-works-step"]').exists()).toBe(false)
  })

  // -------------------------------------------------------------------------
  // R10 四项反例（由 review-08cdc5a/extra-tests.txt 迁入，断言不弱化）
  // -------------------------------------------------------------------------
  it('R10-1 跨步骤放弃与单独放弃走同一底稿恢复：确认后标题/段落/dirty 回到已保存值，DISCARDED 不残留', async () => {
    const w = await mountWithWriting()
    await goEdit(w)
    await flushPromises()
    const before = (w.get('[data-testid="creation-real-edit-title"]').element as HTMLInputElement).value
    expect(before).toBe('Final Three')
    // 恢复底稿时版本接口返回与详情一致的 v3 标题（默认 mock 的通用标题为 Final 3）。
    writingsApi.getWritingVersion.mockImplementation(async (_id: string, no: number) => ({
      version: version(no, no <= 2 ? 'outline' : 'final', no === 3 ? 'Final Three' : undefined)
    }))

    await w.get('[data-testid="creation-real-edit-title"]').setValue('DISCARDED')
    await w.get('[data-testid="creation-real-step-outline"]').trigger('click')
    await flushPromises()
    expect(w.find('[data-testid="creation-real-leave-guard"]').exists()).toBe(true)
    await w.get('[data-testid="creation-real-leave-confirm"]').trigger('click')
    await flushPromises()

    // 已切换到提纲步骤；再回到编辑步骤，输入框必须是服务端底稿值而非 DISCARDED。
    await goEdit(w)
    await flushPromises()
    expect((w.get('[data-testid="creation-real-edit-title"]').element as HTMLInputElement).value).toBe('Final Three')
    expect(w.find('[data-testid="creation-real-edit-dirty"]').exists()).toBe(false)
  })

  it('R10-2 提纲确认请求期间继续输入：AFTER_CLICK 保留且 dirty 不清零，确认不覆盖新输入', async () => {
    const w = await mountWithWriting()
    await goEdit(w)
    await flushPromises()
    await w.get('[data-testid="creation-real-step-outline"]').trigger('click')
    await flushPromises()

    const confirmD = deferred<{ confirmation: { id: string } }>()
    writingsApi.confirmWritingOutline.mockReturnValueOnce(confirmD.promise)
    await w.get('[data-testid="creation-real-confirm-outline"]').trigger('click')
    await flushPromises()

    await w.get('[data-testid="creation-real-outline-text-0"]').setValue('AFTER_CLICK')
    await flushPromises()
    confirmD.resolve({ confirmation: { id: 'c2' } })
    await flushPromises()

    expect((w.get('[data-testid="creation-real-outline-text-0"]').element as HTMLTextAreaElement).value).toBe('AFTER_CLICK')
    expect(w.find('[data-testid="creation-real-outline-dirty"]').exists()).toBe(true)
  })

  it('R10-3 保存响应丢失后同意图重试复用同一 client_request_id 与冻结载荷；内容变更才换新号', async () => {
    const w = await mountWithWriting()
    await goEdit(w)
    await flushPromises()
    await w.get('[data-testid="creation-real-edit-title"]').setValue('RETRY')

    writingsApi.saveWritingVersion.mockRejectedValueOnce(new Error('lost response'))
    await w.get('[data-testid="creation-real-save-version"]').trigger('click')
    await flushPromises()
    expect(w.find('[data-testid="creation-real-save-version"]').attributes('disabled')).toBeUndefined()

    await w.get('[data-testid="creation-real-save-version"]').trigger('click')
    await flushPromises()
    const calls = writingsApi.saveWritingVersion.mock.calls
    expect(calls).toHaveLength(2)
    expect(calls[0][1].client_request_id).toBe(calls[1][1].client_request_id)
    expect(calls[1][1].title).toBe('RETRY')

    // 内容变更后重试必须换新请求号。
    await w.get('[data-testid="creation-real-edit-title"]').setValue('CHANGED')
    writingsApi.saveWritingVersion.mockRejectedValueOnce(new Error('again lost'))
    await w.get('[data-testid="creation-real-save-version"]').trigger('click')
    await flushPromises()
    const callsAfterChange = writingsApi.saveWritingVersion.mock.calls
    expect(callsAfterChange).toHaveLength(3)
    expect(callsAfterChange[2][1].client_request_id).not.toBe(calls[0][1].client_request_id)
  })

  it('R10-4 同账号 token 续期与保存晚到：结束在途状态且保存按钮不被锁死；换号仍丢弃旧响应', async () => {
    vi.mocked(getToken).mockReturnValue('token-a')
    const w = await mountWithWriting()
    await goEdit(w)
    await flushPromises()
    await w.get('[data-testid="creation-real-edit-title"]').setValue('TOKEN')

    const saveD = deferred<{ version: ReturnType<typeof version> }>()
    writingsApi.saveWritingVersion.mockReturnValueOnce(saveD.promise)
    await w.get('[data-testid="creation-real-save-version"]').trigger('click')
    await flushPromises()

    // 同账号 token 轮换（刷新续期），账号代次不变。
    vi.mocked(getToken).mockReturnValue('refreshed-token-a')
    saveD.resolve({ version: version(4, 'final', 'TOKEN') })
    await flushPromises()

    await w.get('[data-testid="creation-real-edit-title"]').setValue('AFTER REFRESH')
    await flushPromises()
    const btn = w.get('[data-testid="creation-real-save-version"]')
    expect(btn.attributes('disabled')).toBeUndefined()
    vi.mocked(getToken).mockReturnValue('token-a')
  })

  it('R10-4b 真正换号时晚到保存响应不得落入新账号页面或触发写入', async () => {
    const w = await mountWithWriting()
    await goEdit(w)
    await flushPromises()
    await w.get('[data-testid="creation-real-edit-title"]').setValue('USER A DRAFT')

    const saveD = deferred<{ version: ReturnType<typeof version> }>()
    writingsApi.saveWritingVersion.mockReturnValueOnce(saveD.promise)
    await w.get('[data-testid="creation-real-save-version"]').trigger('click')
    await flushPromises()

    setAuthScope('user-b')
    await flushPromises()
    saveD.resolve({ version: version(9, 'final', 'LATE') })
    await flushPromises()
    expect(w.find('[data-testid="creation-real-edit-title"]').exists()).toBe(false)
    expect(w.find('[data-testid="creation-real-works-step"]').exists()).toBe(true)
  })

  // -------------------------------------------------------------------------
  // R7 409 source_invalidated 决策流
  // -------------------------------------------------------------------------
  it('R7 保存遇 409 source_invalidated：弹决策面板、保留输入；keep_independent 带 acknowledge_risk', async () => {
    const w = await mountWithWriting()
    await goEdit(w)
    await flushPromises()
    await w.get('[data-testid="creation-real-edit-title"]').setValue('LOCKED DRAFT')

    writingsApi.saveWritingVersion.mockRejectedValueOnce(sourceLockError())
    await w.get('[data-testid="creation-real-save-version"]').trigger('click')
    await flushPromises()

    const dialog = w.get('[data-testid="creation-real-source-lock-dialog"]')
    expect(dialog.text()).toContain('来源已失效')
    expect((w.get('[data-testid="creation-real-source-lock-draft"]').element as HTMLTextAreaElement).value).toContain('LOCKED DRAFT')
    expect((w.get('[data-testid="creation-real-edit-title"]').element as HTMLInputElement).value).toBe('LOCKED DRAFT')

    await w.get('[data-testid="creation-real-source-lock-keep"]').trigger('click')
    expect(w.find('[data-testid="creation-real-source-lock-keep-confirm-box"]').exists()).toBe(true)
    writingsApi.decideDerivedCleanup.mockResolvedValueOnce({
      writing: { id: 'w1', derived_cleanup_status: 'preserved', preservation_decision: 'keep_independent' }
    })
    await w.get('[data-testid="creation-real-source-lock-keep-confirm"]').trigger('click')
    await flushPromises()

    expect(decideDerivedCleanup).toHaveBeenCalledWith(
      'w1',
      expect.objectContaining({
        decision: 'keep_independent',
        acknowledge_risk: true,
        client_request_id: expect.stringContaining('cleanup-')
      })
    )
    expect(w.find('[data-testid="creation-real-source-lock-dialog"]').exists()).toBe(false)
    expect(w.find('[data-testid="creation-real-independent-banner"]').exists()).toBe(true)
  })

  it('R7 recover_manual_only：确认后切换到返回的新独立手稿、清空旧草稿并提示原来源未带入', async () => {
    writingsApi.getWritingDetail.mockImplementation(async (id: string) => {
      if (id === 'w2') {
        return {
          ...detailFixture(),
          writing: { id: 'w2', title: '独立手稿', status: 'draft', current_version: 1, derived_cleanup_status: 'cleaned' },
          current_version: 1,
          current_version_detail: version(1, 'final', 'MANUAL')
        }
      }
      return detailFixture()
    })
    const w = await mountWithWriting()
    await goEdit(w)
    await flushPromises()
    await w.get('[data-testid="creation-real-edit-title"]').setValue('OLD DRAFT')

    writingsApi.saveWritingVersion.mockRejectedValueOnce(sourceLockError(['recover_manual_only']))
    writingsApi.recoverManualCleanup.mockResolvedValueOnce({
      writing: { id: 'w2', title: '独立手稿', status: 'draft', current_version: 1, derived_cleanup_status: 'cleaned' },
      version: version(1, 'final', 'MANUAL')
    })
    await w.get('[data-testid="creation-real-save-version"]').trigger('click')
    await flushPromises()

    expect(w.find('[data-testid="creation-real-source-lock-recover"]').exists()).toBe(true)
    await w.get('[data-testid="creation-real-source-lock-recover"]').trigger('click')
    await w.get('[data-testid="creation-real-source-lock-recover-confirm"]').trigger('click')
    await flushPromises()

    expect(writingsApi.recoverManualCleanup).toHaveBeenCalledWith(
      'w1',
      expect.objectContaining({ confirm: true, client_request_id: expect.any(String) })
    )
    expect(writingsApi.getWritingDetail).toHaveBeenCalledWith('w2')
    expect(w.get('[data-testid="creation-real-edit-notice"]').text()).toContain('原来源正文未带入')
    expect((w.get('[data-testid="creation-real-edit-title"]').element as HTMLInputElement).value).toBe('MANUAL')
  })

  it('R7 重新载入已清理版本需二次确认，确认后重新拉取详情并关闭决策面板', async () => {
    const w = await mountWithWriting()
    await goEdit(w)
    await flushPromises()
    await w.get('[data-testid="creation-real-edit-title"]').setValue('LOCAL DRAFT')
    writingsApi.saveWritingVersion.mockRejectedValueOnce(sourceLockError(['purge_auto']))
    await w.get('[data-testid="creation-real-save-version"]').trigger('click')
    await flushPromises()

    await w.get('[data-testid="creation-real-source-lock-reload"]').trigger('click')
    expect(w.find('[data-testid="creation-real-source-lock-reload-confirm-box"]').exists()).toBe(true)
    const detailCallsBefore = writingsApi.getWritingDetail.mock.calls.length
    await w.get('[data-testid="creation-real-source-lock-reload-confirm"]').trigger('click')
    await flushPromises()

    expect(writingsApi.getWritingDetail.mock.calls.length).toBeGreaterThan(detailCallsBefore)
    expect(w.find('[data-testid="creation-real-source-lock-dialog"]').exists()).toBe(false)
  })

  // -------------------------------------------------------------------------
  // R9 谱系徽标 + VIS-P3 技术词折叠
  // -------------------------------------------------------------------------
  it('R9 来源 lineage_status=needs_review 显示“待核对”徽标，hash 仅存在于折叠详情', async () => {
    writingsApi.getWritingSourceMap.mockResolvedValueOnce({
      version: 3,
      items: [
        {
          paragraph_index: 0,
          paragraph_id: 'p3',
          source_links: [
            {
              id: 'l1',
              note_id: 'n1',
              note_title: '随笔一',
              available: true,
              lineage_status: 'needs_review',
              quote_hash: 'secret-hash-value'
            }
          ]
        }
      ]
    })
    const w = await mountWithWriting()
    await goEdit(w)
    await flushPromises()

    const badge = w.get('[data-testid="creation-real-source-lineage-review"]')
    expect(badge.text()).toContain('待核对')
    const panel = w.get('[data-testid="creation-real-source-panel"]')
    const details = panel.find('details')
    expect(details.exists()).toBe(true)
    expect(details.text()).toContain('secret-hash-value')
  })

  it('VIS-P3 技术词收入折叠详情，普通视图展示保存状态与正式创作标识', async () => {
    envApi.getCreationEnvironment.mockResolvedValue({
      environment: 'test',
      realCreationEnabled: null,
      isProduction: false,
      isolationNotice: '服务端声明：当前为测试环境，隔离由服务端管理',
      databaseIsolation: 'server_managed',
      serverTime: null,
      raw: {}
    })
    const w = await mountWithWriting()
    await goEdit(w)
    await flushPromises()

    const tech = w.get('[data-testid="creation-real-tech-details"]')
    expect(tech.element.tagName).toBe('DETAILS')
    expect(tech.text()).toContain('server_managed')
    expect(tech.text()).toContain('expected_version')
    expect(tech.text()).toContain('服务端声明')

    const editTech = w.get('[data-testid="creation-real-edit-tech"]')
    expect(editTech.element.tagName).toBe('DETAILS')
    expect(editTech.text()).toContain('parent_version_id')

    expect(w.get('[data-testid="creation-real-save-status"]').text()).toContain('已保存')
    expect(w.get('[data-testid="creation-real-mode-label"]').text()).toContain('正式创作')
  })

  // -------------------------------------------------------------------------
  // B2b-03 生成面板与主组件集成：invalidated 联动 R7、逐段采纳进入编辑底稿
  // -------------------------------------------------------------------------
  it('B2b-03 生成面板 emit source-invalidated 时打开既有 R7 决策面板', async () => {
    const w = await mountWithWriting()
    await flushPromises()
    const panel = w.findComponent({ name: 'WritingGenerationPanel' })
    expect(panel.exists()).toBe(true)

    panel.vm.$emit('source-invalidated', sourceLockError())
    await flushPromises()

    const dialog = w.get('[data-testid="creation-real-source-lock-dialog"]')
    expect(dialog.text()).toContain('来源已失效')
    expect(w.find('[data-testid="creation-real-gen-panel"]').exists()).toBe(true)
  })

  it('B2b-03 逐段采纳追加到编辑底稿并切到编辑步骤，不自动保存', async () => {
    const w = await mountWithWriting()
    await flushPromises()
    const panel = w.findComponent({ name: 'WritingGenerationPanel' })

    panel.vm.$emit('adopt-paragraphs', {
      variant: 'original_voice',
      paragraphs: [
        { paragraph_id: 'g1', role: 'paragraph', text: '采纳的生成段落 A' },
        { paragraph_id: 'g2', role: 'paragraph', text: '采纳的生成段落 B' }
      ]
    })
    await flushPromises()

    expect(w.find('[data-testid="creation-real-edit-step"]').exists()).toBe(true)
    const editValues = w
      .findAll('textarea[data-testid^="creation-real-edit-para-"]')
      .map((node) => (node.element as HTMLTextAreaElement).value)
      .join('\n')
    expect(editValues).toContain('采纳的生成段落 A')
    expect(editValues).toContain('采纳的生成段落 B')
    // 仅进入本地草稿，未调用保存接口；保存仍由用户显式触发并走 R7/R10 契约。
    expect(saveWritingVersion).not.toHaveBeenCalled()
    expect(w.get('[data-testid="creation-real-save-version"]').attributes('disabled')).toBeUndefined()
  })

  it('B2b-03 开关显式关闭时主页面板展示未开放且不发起生成', async () => {
    envApi.getCreationEnvironment.mockResolvedValue({
      environment: 'test',
      realCreationEnabled: null,
      raw: { environment: { personal_writing_generation_enabled: false } }
    })
    const w = await mountWithWriting()
    await flushPromises()
    expect(w.get('[data-testid="creation-real-gen-closed"]').text()).toContain('未开放')
    expect(w.find('[data-testid="creation-real-gen-start"]').exists()).toBe(false)
    expect(writingsApi.generateWriting).not.toHaveBeenCalled()
  })

  // -------------------------------------------------------------------------
  // R15：生成后版本对账（expected_version vs parent_version_id）、提纲门控、409 保留
  // -------------------------------------------------------------------------
  function draftVersion(no: number, variant: string) {
    return { ...version(no, 'final', `Draft ${variant}`), kind: 'draft', variant, parent_version_id: 'v3-id' }
  }

  function detailWithDrafts(current = 5) {
    const d4 = draftVersion(4, 'original_voice')
    const d5 = draftVersion(5, 'literary_prose')
    return detailFixture({
      current_version: current,
      writing: { current_version: current },
      current_version_detail: d5,
      versions_summary: [
        summary(version(1, 'outline')),
        summary(version(2, 'outline')),
        summary(version(3, 'final')),
        summary(d4),
        summary(d5)
      ]
    })
  }

  async function mountWithDrafts(): Promise<VueWrapper> {
    const initial = detailFixture()
    const latest = detailWithDrafts(5)
    writingsApi.getWritingDetail.mockReset()
    writingsApi.getWritingDetail.mockResolvedValueOnce(initial).mockResolvedValue(latest)
    writingsApi.saveWritingVersion.mockResolvedValue({ version: version(6, 'final', 'Saved Six') })
    const w = await mountWithWriting()
    await flushPromises()
    return w
  }

  it('R15 提纲有未保存修改时禁用生成并提示先保存确认（ui-probe 反例）', async () => {
    const w = await mountWithWriting()
    await flushPromises()
    await w.get('[data-testid="creation-real-outline-text-0"]').setValue('合成修改')
    await flushPromises()
    const panel = w.findComponent({ name: 'WritingGenerationPanel' })
    expect(panel.props('outlineConfirmed')).toBe(false)
    expect(w.get('[data-testid="creation-real-gen-outline-blocked"]').text()).toContain('未保存')
    expect(w.get('[data-testid="creation-real-gen-start"]').attributes('disabled')).toBeDefined()
    expect(writingsApi.generateWriting).not.toHaveBeenCalled()
  })

  it('R15 逐段采纳后保存：expected_version=最新5、parent 仍为 v3，重复段去重，201 后刷新', async () => {
    const w = await mountWithDrafts()
    const panel = w.findComponent({ name: 'WritingGenerationPanel' })
    const drafts = [summary(draftVersion(4, 'original_voice')), summary(draftVersion(5, 'literary_prose'))]

    panel.vm.$emit('terminal', { batch: { id: 'gen', status: 'succeeded' }, versions_summary: drafts })
    await flushPromises()
    // 连续两次采纳（真实 UI 中第二次需返回提纲步重新挂载面板；这里同 tick 验证去重台账）。
    panel.vm.$emit('adopt-paragraphs', {
      variant: 'original_voice',
      paragraphs: [
        { paragraph_id: 'g1', role: 'paragraph', text: '采纳段一' },
        { paragraph_id: 'g2', role: 'paragraph', text: '采纳段二' }
      ]
    })
    panel.vm.$emit('adopt-paragraphs', {
      variant: 'literary_prose',
      paragraphs: [
        { paragraph_id: 'g1', role: 'paragraph', text: '重复的同 ID 段' },
        { paragraph_id: 'g3', role: 'paragraph', text: '采纳段三' }
      ]
    })
    await flushPromises()

    expect(w.find('[data-testid="creation-real-edit-step"]').exists()).toBe(true)
    await w.get('[data-testid="creation-real-save-version"]').trigger('click')
    await flushPromises()

    expect(saveWritingVersion).toHaveBeenCalledTimes(1)
    const payload = saveWritingVersion.mock.calls[0][1]
    expect(payload.expected_version).toBe(5)
    expect(payload.parent_version_id).toBe('v3-id')
    expect(payload.paragraphs.map((p: { paragraph_id?: string }) => p.paragraph_id)).toEqual(['p3', 'g1', 'g2', 'g3'])
    // 保存成功后刷新详情读回最新版本。
    expect(getWritingDetail).toHaveBeenCalled()
  })

  it('R15 整版采纳以草稿 v4 为 parent，但乐观锁 expected_version 仍为最新 5', async () => {
    const w = await mountWithDrafts()
    const panel = w.findComponent({ name: 'WritingGenerationPanel' })
    panel.vm.$emit('terminal', {
      batch: { id: 'gen', status: 'succeeded' },
      versions_summary: [summary(draftVersion(4, 'original_voice')), summary(draftVersion(5, 'literary_prose'))]
    })
    await flushPromises()
    panel.vm.$emit('edit-draft', draftVersion(4, 'original_voice'))
    await flushPromises()

    await w.get('[data-testid="creation-real-save-version"]').trigger('click')
    await flushPromises()
    const payload = saveWritingVersion.mock.calls[0][1]
    expect(payload.expected_version).toBe(5)
    expect(payload.parent_version_id).toBe('v4-id')
  })

  it('B2b-02 采纳 heading/quote/paragraph 角色：保存载荷原样往返，201 读回角色不变', async () => {
    const w = await mountWithDrafts()
    const panel = w.findComponent({ name: 'WritingGenerationPanel' })
    panel.vm.$emit('terminal', {
      batch: { id: 'gen', status: 'succeeded' },
      versions_summary: [summary(draftVersion(4, 'original_voice')), summary(draftVersion(5, 'literary_prose'))]
    })
    await flushPromises()
    const adopted = [
      { paragraph_id: 'h1', role: 'heading', text: '采纳标题段' },
      { paragraph_id: 'q1', role: 'quote', text: '采纳引用段' },
      { paragraph_id: 'g1', role: 'paragraph', text: '采纳正文段' }
    ]
    panel.vm.$emit('adopt-paragraphs', { variant: 'original_voice', paragraphs: adopted })
    await flushPromises()

    const savedParagraphs = [
      { paragraph_id: 'p3', role: 'paragraph', text: 'text 3' },
      ...adopted
    ]
    writingsApi.saveWritingVersion.mockResolvedValueOnce({
      version: { ...version(6, 'final', 'Saved Roles'), paragraphs: savedParagraphs }
    })

    await w.get('[data-testid="creation-real-save-version"]').trigger('click')
    await flushPromises()

    expect(saveWritingVersion).toHaveBeenCalledTimes(1)
    const payload = saveWritingVersion.mock.calls[0][1]
    expect(payload.paragraphs.map((p: { paragraph_id?: string; role: string }) => [p.paragraph_id, p.role])).toEqual([
      ['p3', 'paragraph'],
      ['h1', 'heading'],
      ['q1', 'quote'],
      ['g1', 'paragraph']
    ])
    // 201 读回并 applyEditVersion 后，编辑步角色普通视图中文化，原始枚举收进折叠详情。
    const editStep = w.get('[data-testid="creation-real-edit-step"]')
    expect(editStep.get('[data-testid="creation-real-edit-role-chip-0"]').text()).toContain('正文')
    expect(editStep.get('[data-testid="creation-real-edit-role-chip-1"]').text()).toContain('标题')
    expect(editStep.get('[data-testid="creation-real-edit-role-chip-2"]').text()).toContain('引用')
    expect(editStep.get('[data-testid="creation-real-edit-role-chip-3"]').text()).toContain('正文')
    expect(editStep.get('[data-testid="creation-real-edit-role-chip-1"]').text()).not.toContain('heading')
    expect(editStep.get('[data-testid="creation-real-edit-role-chip-2"]').text()).not.toContain('quote')
    expect(editStep.get('[data-testid="creation-real-edit-role-chip-3"]').text()).not.toContain('paragraph')

    const headingTech = editStep.get('[data-testid="creation-real-edit-para-tech-1"]')
    const quoteTech = editStep.get('[data-testid="creation-real-edit-para-tech-2"]')
    expect(headingTech.attributes('open')).toBeUndefined()
    expect(quoteTech.attributes('open')).toBeUndefined()
    expect(headingTech.text()).toContain('heading')
    expect(quoteTech.text()).toContain('quote')
    await headingTech.get('summary').trigger('click')
    expect(headingTech.attributes('open')).toBeDefined()
  })

  it('R15 保存遇 409 version_conflict：保留编辑输入、提示冲突，刷新锁后可继续', async () => {
    const w = await mountWithDrafts()
    const panel = w.findComponent({ name: 'WritingGenerationPanel' })
    panel.vm.$emit('terminal', {
      batch: { id: 'gen', status: 'succeeded' },
      versions_summary: [summary(draftVersion(4, 'original_voice')), summary(draftVersion(5, 'literary_prose'))]
    })
    await flushPromises()
    panel.vm.$emit('adopt-paragraphs', {
      variant: 'original_voice',
      paragraphs: [{ paragraph_id: 'g1', role: 'paragraph', text: '冲突前保留的采纳段' }]
    })
    await flushPromises()

    writingsApi.saveWritingVersion.mockRejectedValueOnce({
      response: { status: 409, data: { detail: { code: 'version_conflict', message: '版本已被其他会话更新' } } }
    })
    await w.get('[data-testid="creation-real-save-version"]').trigger('click')
    await flushPromises()

    expect(w.get('[data-testid="creation-real-version-conflict"]').text()).toContain('版本已被其他会话更新')
    const editValues = w
      .findAll('textarea[data-testid^="creation-real-edit-para-"]')
      .map((node) => (node.element as HTMLTextAreaElement).value)
      .join('\n')
    expect(editValues).toContain('冲突前保留的采纳段')

    await w.get('[data-testid="creation-real-version-conflict-reload"]').trigger('click')
    await flushPromises()
    expect(w.find('[data-testid="creation-real-version-conflict"]').exists()).toBe(false)
    const afterReload = w
      .findAll('textarea[data-testid^="creation-real-edit-para-"]')
      .map((node) => (node.element as HTMLTextAreaElement).value)
      .join('\n')
    expect(afterReload).toContain('冲突前保留的采纳段')
  })

  // -------------------------------------------------------------------------
  // R19：采纳动作迟到竞态（复核 main-probe 4 反例正式回归）
  // -------------------------------------------------------------------------
  async function setupR19Generation() {
    const initial = detailFixture({
      writing: { source_snapshot_id: 's1' },
      confirmation: { outline_version_id: 'v2-id', outline_sha256: 'sha-2' }
    })
    writingsApi.getWritingDetail.mockReset().mockResolvedValue(initial)
    const drafts = ['original_voice', 'literary_prose'].map((variant, i) => ({
      ...version(4 + i, 'final', `Draft ${variant}`),
      kind: 'draft' as const,
      variant,
      paragraphs: [{ paragraph_id: `q${i}`, role: 'paragraph' as const, text: 'SYNTH_FROM_W1' }]
    }))
    writingsApi.generateWriting.mockImplementation(async () => {
      writingsApi.getWritingDetail.mockResolvedValue({ ...initial, current_version: 5 })
      return { batch: { id: 'gen', status: 'succeeded' }, versions_summary: drafts.map(summary) }
    })
    // 面板采纳的段落来自 getWritingVersion 草稿详情，夹具必须在详情层同样携带旧稿标记。
    writingsApi.getWritingVersion.mockImplementation(async (_id: string, no: number) => {
      if (no === 4 || no === 5) {
        const i = no - 4
        return {
          version: {
            ...version(no, 'final', `Draft ${i === 0 ? 'original_voice' : 'literary_prose'}`),
            kind: 'draft',
            variant: i === 0 ? 'original_voice' : 'literary_prose',
            paragraphs: [{ paragraph_id: `q${i}`, role: 'paragraph', text: 'SYNTH_FROM_W1' }]
          }
        }
      }
      return { version: version(no, no <= 2 ? 'outline' : 'final') }
    })
    const w = await mountWithWriting()
    await flushPromises()
    await w.get('[data-testid="creation-real-gen-start"]').trigger('click')
    await flushPromises()
    return { w, initial, drafts }
  }

  async function pendingAdoptDetail(): Promise<{
    promise: Promise<unknown>
    resolve: (value: unknown) => void
    reject: (reason?: unknown) => void
  }> {
    const slow = deferred<unknown>()
    writingsApi.getWritingDetail.mockReturnValueOnce(slow.promise)
    return slow
  }

  async function editorText(w: VueWrapper): Promise<string> {
    return w
      .findAll('textarea[data-testid^="creation-real-edit-para-"]')
      .map((node) => (node.element as HTMLTextAreaElement).value)
      .join('\n')
  }

  it.each([
    ['adopt-selected', 'selected', false],
    ['adopt-whole', 'whole', false],
    ['scope-selected', 'selected', true],
    ['scope-whole', 'whole', true]
  ] as const)(
    'R19 采纳等待详情刷新时切换（%s）：旧稿不进新作品/账号编辑器与保存载荷，提示可重试且保留当前输入',
    async (_label, kind, scope) => {
      const second = { id: 'w2', title: 'Only B', status: 'ready', current_version: 3 }
      writingsApi.listWritings.mockResolvedValue({ items: [second], next_cursor: null })
      const { w, initial } = await setupR19Generation()
      const slow = await pendingAdoptDetail()

      if (kind === 'selected') {
        await w.get('[data-testid="creation-real-gen-pick-0"]').setValue(true)
      }
      await w.get(`[data-testid="creation-real-gen-adopt-${kind}"]`).trigger('click')
      await flushPromises()

      if (scope) {
        vi.mocked(getToken).mockReturnValue('token-b')
        setAuthScope('user-b')
        await flushPromises()
      } else {
        await w.get('[data-testid="creation-real-step-works"]').trigger('click')
        await flushPromises()
      }

      writingsApi.getWritingDetail.mockResolvedValue(detailFixture({ writing: second }))
      await w.get('[data-testid="creation-real-writing-open-w2"]').trigger('click')
      await flushPromises()
      await w.get('[data-testid="creation-real-go-edit"]').trigger('click')
      await flushPromises()
      expect(await editorText(w)).toContain('text 3')
      await w.get('textarea[data-testid="creation-real-edit-para-0"]').setValue('W2_KEEP_INPUT')
      await flushPromises()

      slow.resolve({ ...initial, current_version: 5 })
      await flushPromises()

      // 作品二编辑器不得出现作品一旧稿原文，当前输入保留。
      const text = await editorText(w)
      expect(text).not.toContain('SYNTH_FROM_W1')
      expect(text).toContain('W2_KEEP_INPUT')

      if (scope) {
        // 切号：旧异步回调不得写新账号状态；由账号代次 watcher 给中性提示。
        expect(w.get('[data-testid="creation-real-scope-notice"]').text()).toContain('账号已切换')
        expect(w.find('[data-testid="creation-real-gen-adopt-notice"]').exists()).toBe(false)
      } else {
        const notice = w.get('[data-testid="creation-real-gen-adopt-notice"]')
        expect(notice.attributes('data-retryable')).toBe('true')
        expect(notice.text()).toContain('切换到其他作品')
      }

      // 保存查询函数收到的作品二载荷不得包含旧正文。
      await w.get('[data-testid="creation-real-save-version"]').trigger('click')
      await flushPromises()
      expect(saveWritingVersion).toHaveBeenCalledTimes(1)
      const [target, body] = saveWritingVersion.mock.calls[0]
      expect(target).toBe('w2')
      expect(JSON.stringify(body)).not.toContain('SYNTH_FROM_W1')
      expect(JSON.stringify(body)).toContain('W2_KEEP_INPUT')
    }
  )

  it('R19 整版采纳等待期间用户输入不被覆盖：作废装载、保留输入并提示重试', async () => {
    const { w, initial } = await setupR19Generation()
    const slow = await pendingAdoptDetail()

    await w.get('[data-testid="creation-real-gen-adopt-whole"]').trigger('click')
    await flushPromises()
    await w.get('[data-testid="creation-real-go-edit"]').trigger('click')
    await flushPromises()
    await w.get('textarea[data-testid="creation-real-edit-para-0"]').setValue('USER_KEEP_DURING_WAIT')
    await flushPromises()

    slow.resolve({ ...initial, current_version: 5 })
    await flushPromises()

    const text = await editorText(w)
    expect(text).toContain('USER_KEEP_DURING_WAIT')
    expect(text).not.toContain('SYNTH_FROM_W1')
    const notice = w.get('[data-testid="creation-real-gen-adopt-notice"]')
    expect(notice.attributes('data-retryable')).toBe('true')
    expect(notice.text()).toContain('正在编辑')
    expect(saveWritingVersion).not.toHaveBeenCalled()
  })

  it('R19 同作品离开后再进入：旧采纳响应按编辑会话作废，不写入重新载入的编辑器', async () => {
    writingsApi.listWritings.mockResolvedValue({
      items: [{ id: 'w1', title: 'My Writing', status: 'ready', current_version: 3 }],
      next_cursor: null
    })
    const { w, initial } = await setupR19Generation()
    const slow = await pendingAdoptDetail()

    await w.get('[data-testid="creation-real-gen-pick-0"]').setValue(true)
    await w.get('[data-testid="creation-real-gen-adopt-selected"]').trigger('click')
    await flushPromises()

    await w.get('[data-testid="creation-real-step-works"]').trigger('click')
    await flushPromises()
    writingsApi.getWritingDetail.mockResolvedValue(detailFixture())
    await w.get('[data-testid="creation-real-writing-open-w1"]').trigger('click')
    await flushPromises()
    await w.get('[data-testid="creation-real-go-edit"]').trigger('click')
    await flushPromises()
    expect(await editorText(w)).toContain('text 3')

    slow.resolve({ ...initial, current_version: 5 })
    await flushPromises()

    expect(await editorText(w)).not.toContain('SYNTH_FROM_W1')
    expect(w.get('[data-testid="creation-real-gen-adopt-notice"]').text()).toContain('重新进入')
  })

  it('R19 采纳前详情刷新失败：保留当前输入、可重试提示，不隐式套用旧稿', async () => {
    const { w } = await setupR19Generation()
    writingsApi.getWritingDetail.mockRejectedValueOnce(new Error('network down'))

    await w.get('[data-testid="creation-real-gen-pick-0"]').setValue(true)
    await w.get('[data-testid="creation-real-gen-adopt-selected"]').trigger('click')
    await flushPromises()

    const notice = w.get('[data-testid="creation-real-gen-adopt-notice"]')
    expect(notice.attributes('data-retryable')).toBe('true')
    expect(notice.text()).toContain('刷新作品版本失败')

    await w.get('[data-testid="creation-real-go-edit"]').trigger('click')
    await flushPromises()
    const text = await editorText(w)
    expect(text).toContain('text 3')
    expect(text).not.toContain('SYNTH_FROM_W1')
    expect(saveWritingVersion).not.toHaveBeenCalled()
  })

  it('R19 同账号 token 续期（账号代次不变）不使采纳失效：成功追加并 201 保存', async () => {
    const { w, initial } = await setupR19Generation()
    const slow = await pendingAdoptDetail()
    vi.mocked(getToken).mockReturnValue('token-renewed')

    await w.get('[data-testid="creation-real-gen-pick-0"]').setValue(true)
    await w.get('[data-testid="creation-real-gen-adopt-selected"]').trigger('click')
    await flushPromises()
    slow.resolve({ ...initial, current_version: 5 })
    await flushPromises()

    // 成功采纳后父组件直接进入编辑步。
    expect(await editorText(w)).toContain('SYNTH_FROM_W1')
    await w.get('[data-testid="creation-real-save-version"]').trigger('click')
    await flushPromises()

    expect(saveWritingVersion).toHaveBeenCalledTimes(1)
    const [target, body] = saveWritingVersion.mock.calls[0]
    expect(target).toBe('w1')
    expect(body.expected_version).toBe(5)
    expect(body.parent_version_id).toBe('v3-id')
    expect(JSON.stringify(body)).toContain('SYNTH_FROM_W1')
  })

  it('R19 采纳等待期间生成批次更新：旧批次采纳按批次身份作废', async () => {
    const { w, initial } = await setupR19Generation()
    const slow = await pendingAdoptDetail()

    await w.get('[data-testid="creation-real-gen-pick-0"]').setValue(true)
    await w.get('[data-testid="creation-real-gen-adopt-selected"]').trigger('click')
    await flushPromises()

    const panel = w.findComponent({ name: 'WritingGenerationPanel' })
    panel.vm.$emit('terminal', { batch: { id: 'gen-2', status: 'succeeded' }, versions_summary: [] })
    await flushPromises()

    slow.resolve({ ...initial, current_version: 5 })
    await flushPromises()

    expect(w.get('[data-testid="creation-real-gen-adopt-notice"]').text()).toContain('批次已更新')
    await w.get('[data-testid="creation-real-go-edit"]').trigger('click')
    await flushPromises()
    expect(await editorText(w)).not.toContain('SYNTH_FROM_W1')
  })

  // -------------------------------------------------------------------------
  // R19 追加：采纳期间来源失效/清理完成；R20：source_version_id 精确来源定位
  // （迁移 review-8ebcbe3/ui-more.txt 4 反例并扩展）
  // -------------------------------------------------------------------------
  async function setupUiMoreGeneration() {
    const initial = detailFixture({
      writing: { source_snapshot_id: 's1' },
      confirmation: { outline_version_id: 'v2-id', outline_sha256: 'sha-2' }
    })
    writingsApi.getWritingDetail.mockReset().mockResolvedValue(initial)
    const drafts = ['original_voice', 'literary_prose'].map((variant, i) => ({
      ...version(4 + i),
      kind: 'draft' as const,
      variant,
      paragraphs: [
        {
          paragraph_id: 'shared-para',
          role: 'paragraph' as const,
          text: `SYNTH_REWRITE_${i}`,
          provenance: 'rewritten_pending_review',
          review: { status: 'needs_verification' },
          citations: [{ note_id: 'n1', note_version: 1 }]
        }
      ]
    }))
    const current = {
      ...initial,
      current_version: 5,
      versions_summary: [...initial.versions_summary, ...drafts.map(summary)]
    }
    writingsApi.generateWriting.mockImplementation(async () => {
      writingsApi.getWritingDetail.mockResolvedValue(current)
      return { batch: { id: 'gen', status: 'succeeded' }, versions_summary: drafts.map(summary) }
    })
    writingsApi.getWritingVersion.mockImplementation(async (_id: string, no: number) =>
      no > 3
        ? { version: drafts[no - 4] }
        : { version: { ...version(no, no <= 2 ? 'outline' : 'final'), writing_id: _id } }
    )
    const w = await mountWithWriting()
    await flushPromises()
    await w.get('[data-testid="creation-real-gen-start"]').trigger('click')
    await flushPromises()
    return { w, initial, current, drafts }
  }

  function invalidSourceDetail(current: Record<string, unknown>, initial: Record<string, unknown>) {
    return {
      ...current,
      writing: { ...(initial.writing as Record<string, unknown>), derived_cleanup_status: 'cleaned' },
      snapshot_validity: { valid: false, invalid_reason: 'source_deleted' }
    }
  }

  it.each([
    ['invalid-selected', 'selected', true],
    ['invalid-whole', 'whole', true],
    ['valid-selected', 'selected', false],
    ['valid-whole', 'whole', false]
  ] as const)(
    'R19/R20 ui-more 反例 %s：失效不装入旧稿；有效采纳携带精确 source_version_id',
    async (_label, kind, invalid) => {
      const { w, initial, current } = await setupUiMoreGeneration()

      if (invalid) {
        writingsApi.getWritingDetail.mockResolvedValue(invalidSourceDetail(current, initial))
      }

      if (kind === 'selected') {
        await w.get('[data-testid="creation-real-gen-pick-0"]').setValue(true)
      }
      await w.get(`[data-testid="creation-real-gen-adopt-${kind}"]`).trigger('click')
      await flushPromises()

      if (invalid) {
        const notice = w.get('[data-testid="creation-real-gen-adopt-notice"]')
        expect(notice.attributes('data-retryable')).toBe('true')
        expect(notice.text()).toContain('来源')
        await w.get('[data-testid="creation-real-go-edit"]').trigger('click')
        await flushPromises()
        const text = await editorText(w)
        expect(text).not.toContain('SYNTH_REWRITE_')
        // 原有手工/已保存底稿段落保留。
        expect(text).toContain('text 3')
        expect(saveWritingVersion).not.toHaveBeenCalled()
        return
      }

      // 有效路径：逐段末段来源为实际所选 original_voice 草稿 v4-id；整版 parent 为 v4-id。
      expect(await editorText(w)).toContain('SYNTH_REWRITE_0')
      await w.get('[data-testid="creation-real-save-version"]').trigger('click')
      await flushPromises()
      expect(saveWritingVersion).toHaveBeenCalledTimes(1)
      const [target, body] = saveWritingVersion.mock.calls[0]
      expect(target).toBe('w1')
      if (kind === 'selected') {
        expect(body.paragraphs.at(-1).source_version_id).toBe('v4-id')
        expect(body.parent_version_id).toBe('v3-id')
      } else {
        expect(body.parent_version_id).toBe('v4-id')
        expect(body.paragraphs.at(-1).source_version_id).toBe('v4-id')
      }
    }
  )

  it('R19 双标签页：A 采纳等待中 B 删除笔记/撤回授权，A 详情返回失效后不装入旧稿且保留原输入', async () => {
    const { w, initial, current } = await setupUiMoreGeneration()
    const slow = deferred<unknown>()
    writingsApi.getWritingDetail.mockReturnValueOnce(slow.promise)

    await w.get('[data-testid="creation-real-gen-pick-0"]').setValue(true)
    await w.get('[data-testid="creation-real-gen-adopt-selected"]').trigger('click')
    await flushPromises()

    // 标签页 B 的删除/撤回已在服务端提交；A 的在途详情随后读到失效+清理完成状态。
    slow.resolve(invalidSourceDetail(current, initial))
    await flushPromises()

    const notice = w.get('[data-testid="creation-real-gen-adopt-notice"]')
    expect(notice.attributes('data-retryable')).toBe('true')
    expect(notice.text()).toContain('来源')

    await w.get('[data-testid="creation-real-go-edit"]').trigger('click')
    await flushPromises()
    const text = await editorText(w)
    expect(text).toContain('text 3')
    expect(text).not.toContain('SYNTH_REWRITE_')

    // 失效后编辑器仍可继续手工输入，且不会因旧采纳触发保存。
    await w.get('textarea[data-testid="creation-real-edit-para-0"]').setValue('TAB_A_MANUAL_KEEP')
    await flushPromises()
    expect(await editorText(w)).toContain('TAB_A_MANUAL_KEEP')
    expect(saveWritingVersion).not.toHaveBeenCalled()
  })

  it.each([
    ['cleanup-failed', { derived_cleanup_status: 'failed' }, false],
    ['cleanup-pending', { derived_cleanup_status: 'pending' }, false],
    ['cleanup-pending-decision', { derived_cleanup_status: 'pending_decision' }, false],
    [
      'keep-independent-allowed',
      { derived_cleanup_status: 'pending_decision', preservation_decision: 'keep_independent' },
      true
    ]
  ] as const)(
    'R19 清理状态门控 %s：未授权阻断；明确 keep_independent 且快照有效时放行',
    async (_label, writingOver, allowed) => {
      const { w, initial, current } = await setupUiMoreGeneration()
      writingsApi.getWritingDetail.mockResolvedValue({
        ...current,
        writing: { ...(initial.writing as Record<string, unknown>), ...writingOver },
        snapshot_validity: { valid: true }
      })

      await w.get('[data-testid="creation-real-gen-pick-0"]').setValue(true)
      await w.get('[data-testid="creation-real-gen-adopt-selected"]').trigger('click')
      await flushPromises()

      if (allowed) {
        expect(await editorText(w)).toContain('SYNTH_REWRITE_0')
      } else {
        expect(w.get('[data-testid="creation-real-gen-adopt-notice"]').exists()).toBe(true)
        await w.get('[data-testid="creation-real-go-edit"]').trigger('click')
        await flushPromises()
        expect(await editorText(w)).not.toContain('SYNTH_REWRITE_')
      }
    }
  )

  it('R20 两变体同 paragraph_id：选择 literary_prose 时 source_version_id 为 v5-id，不按最大号盲猜', async () => {
    const { w } = await setupUiMoreGeneration()
    await w.get('[data-testid="creation-real-gen-tab-literary_prose"]').trigger('click')
    await flushPromises()
    await w.get('[data-testid="creation-real-gen-pick-0"]').setValue(true)
    await w.get('[data-testid="creation-real-gen-adopt-selected"]').trigger('click')
    await flushPromises()

    expect(await editorText(w)).toContain('SYNTH_REWRITE_1')
    await w.get('[data-testid="creation-real-save-version"]').trigger('click')
    await flushPromises()
    const [, body] = saveWritingVersion.mock.calls[0]
    expect(body.paragraphs.at(-1).source_version_id).toBe('v5-id')
  })

  it('R20 重复采纳同 pid 去重，保存载荷仅一段且保留实际来源 v4-id', async () => {
    const { w } = await setupUiMoreGeneration()
    const panel = w.findComponent({ name: 'WritingGenerationPanel' })
    const payload = {
      variant: 'original_voice',
      batchId: 'gen',
      sourceVersionId: 'v4-id',
      sourceVersionNo: 4,
      paragraphs: [
        { paragraph_id: 'shared-para', role: 'paragraph' as const, text: 'SYNTH_REWRITE_0', source_version_id: 'v4-id' }
      ]
    }
    panel.vm.$emit('adopt-paragraphs', payload)
    await flushPromises()
    panel.vm.$emit('adopt-paragraphs', payload)
    await flushPromises()

    await w.get('[data-testid="creation-real-save-version"]').trigger('click')
    await flushPromises()
    const [, body] = saveWritingVersion.mock.calls[0]
    const ids = body.paragraphs.map((p: { paragraph_id?: string }) => p.paragraph_id)
    expect(ids).toEqual(['p3', 'shared-para'])
    expect(body.paragraphs.at(-1).source_version_id).toBe('v4-id')
  })

  it('R20 保存失败重试：同一 client_request_id 与 source_version_id 在两次载荷中保持', async () => {
    const { w } = await setupUiMoreGeneration()
    await w.get('[data-testid="creation-real-gen-pick-0"]').setValue(true)
    await w.get('[data-testid="creation-real-gen-adopt-selected"]').trigger('click')
    await flushPromises()

    writingsApi.saveWritingVersion.mockRejectedValueOnce(new Error('network down'))
    await w.get('[data-testid="creation-real-save-version"]').trigger('click')
    await flushPromises()
    expect(saveWritingVersion).toHaveBeenCalledTimes(1)

    await w.get('[data-testid="creation-real-save-version"]').trigger('click')
    await flushPromises()
    expect(saveWritingVersion).toHaveBeenCalledTimes(2)

    const first = saveWritingVersion.mock.calls[0][1]
    const second = saveWritingVersion.mock.calls[1][1]
    expect(first.client_request_id).toBe(second.client_request_id)
    expect(first.paragraphs.at(-1).source_version_id).toBe('v4-id')
    expect(second.paragraphs.at(-1).source_version_id).toBe('v4-id')
  })
})
