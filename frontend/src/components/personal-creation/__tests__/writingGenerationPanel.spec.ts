import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import WritingGenerationPanel from '../WritingGenerationPanel.vue'
import type { GenerateBatch, GenerateWritingPayload, WritingVersion } from '@/queries/personalWritings'

function generatePayload(callIndex = 0): GenerateWritingPayload {
  const payload = api.generateWriting.mock.calls[callIndex]?.[1] as GenerateWritingPayload | undefined
  if (!payload) throw new Error(`generateWriting call #${callIndex} missing`)
  return payload
}

const api = vi.hoisted(() => ({
  generateWriting: vi.fn(),
  getGenerationBatch: vi.fn(),
  cancelGenerationBatch: vi.fn(),
  getWritingVersion: vi.fn(),
  listGenerationBatches: vi.fn()
}))

vi.mock('@/queries/personalWritings', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/queries/personalWritings')>()
  return {
    ...actual,
    ...api
  }
})

function draftVersion(variant: string, no: number, paragraphs?: WritingVersion['paragraphs']): WritingVersion {
  return {
    id: `v-${variant}-${no}`,
    writing_id: 'w1',
    version: no,
    parent_version_id: 'v2-id',
    kind: 'draft',
    variant,
    title: `Draft ${variant}`,
    content_sha256: `sha-${variant}-${no}`,
    generation_batch_id: 'b1',
    paragraphs:
      paragraphs ?? [
        {
          paragraph_id: `p-${variant}-1`,
          role: 'paragraph',
          text: `${variant} 第一段正文`,
          provenance: 'auto_excerpt',
          review: { status: 'ok' },
          citations: [
            {
              note_id: 'n1',
              note_title: '合成笔记一',
              note_version: 1,
              char_start: 0,
              char_end: 12,
              quote: '这是服务端返回的只读引用原文。',
              quote_hash: 'h'.repeat(64)
            }
          ]
        }
      ]
  }
}

function batch(over: Partial<GenerateBatch> = {}): GenerateBatch {
  return {
    id: 'b1',
    writing_id: 'w1',
    status: 'succeeded',
    status_alias: 'completed',
    variants: ['original_voice', 'literary_prose'],
    cancelable: false,
    progress: { stage: 'done', done: 2, total: 2 },
    ...over
  }
}

function successResponse() {
  return {
    batch: batch(),
    versions_summary: [
      {
        id: 'v-ov-4',
        version: 4,
        parent_version_id: 'v2-id',
        kind: 'draft',
        variant: 'original_voice',
        title: 'Original',
        paragraph_count: 1,
        content_sha256: 'sha-ov-4'
      },
      {
        id: 'v-lp-5',
        version: 5,
        parent_version_id: 'v2-id',
        kind: 'draft',
        variant: 'literary_prose',
        title: 'Prose',
        paragraph_count: 1,
        content_sha256: 'sha-lp-5'
      }
    ]
  }
}

const baseProps = {
  writingId: 'w1',
  snapshotId: 'snap1',
  outlineVersionId: 'v2-id',
  outlineSha256: 'a'.repeat(64),
  outlineConfirmed: true,
  accountKey: 'user-a',
  generationEnabled: null as boolean | null
}

let wrapper: VueWrapper | null = null

async function mountPanel(props: Partial<typeof baseProps> = {}): Promise<VueWrapper> {
  wrapper = mount(WritingGenerationPanel, {
    props: { ...baseProps, ...props }
  })
  await flushPromises()
  return wrapper
}

async function clickStart(w: VueWrapper): Promise<void> {
  await w.get('[data-testid="creation-real-gen-start"]').trigger('click')
  await flushPromises()
}

describe('WritingGenerationPanel B2b-03 模拟生成', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.useRealTimers()
    api.generateWriting.mockResolvedValue(successResponse())
    api.getGenerationBatch.mockResolvedValue(successResponse())
    api.cancelGenerationBatch.mockResolvedValue({
      batch: batch({ status: 'cancelled', status_alias: 'cancelled', cancelable: false })
    })
    api.getWritingVersion.mockImplementation(async (_id: string, no: number) => {
      if (no === 4) return { version: draftVersion('original_voice', 4) }
      if (no === 5) return { version: draftVersion('literary_prose', 5) }
      return { version: draftVersion('original_voice', no) }
    })
    api.listGenerationBatches.mockResolvedValue({ items: [] })
  })

  afterEach(() => {
    wrapper?.unmount()
    wrapper = null
    vi.useRealTimers()
  })

  it('开关显式关闭时显示未开放提示，且不调用生成接口', async () => {
    const w = await mountPanel({ generationEnabled: false })
    expect(w.get('[data-testid="creation-real-gen-closed"]').text()).toContain('未开放')
    expect(w.find('[data-testid="creation-real-gen-start"]').exists()).toBe(false)
    expect(api.generateWriting).not.toHaveBeenCalled()
  })

  it('提纲未确认/缺快照时禁用生成并提示前置条件', async () => {
    const w = await mountPanel({ outlineConfirmed: false, snapshotId: null })
    expect(w.get('[data-testid="creation-real-gen-prereq"]').text()).toContain('提纲确认')
    expect(w.get('[data-testid="creation-real-gen-start"]').attributes('disabled')).toBeDefined()
    expect(api.generateWriting).not.toHaveBeenCalled()
  })

  it('两变体共同成功：拉取草稿版本、展示双版本 tab、出处引用与 provenance', async () => {
    const w = await mountPanel()
    await clickStart(w)
    expect(api.generateWriting).toHaveBeenCalledTimes(1)
    const payload = generatePayload(0)
    expect(payload.variants).toEqual(['original_voice', 'literary_prose'])
    expect(payload.snapshot_id).toBe('snap1')
    expect(payload.outline_version_id).toBe('v2-id')
    expect(payload.client_request_id).toMatch(/^gen-/)

    expect(w.get('[data-testid="creation-real-gen-compare"]').exists()).toBe(true)
    // B2a 同步内联执行：201/200 直接返回 succeeded 批次时不得强制轮询。
    expect(api.getGenerationBatch).not.toHaveBeenCalled()
    expect(w.get('[data-testid="creation-real-gen-tab-original_voice"]').text()).toContain('原创原声')
    expect(w.get('[data-testid="creation-real-gen-tab-literary_prose"]').text()).toContain('文艺散文')
    expect(w.get('[data-testid="creation-real-gen-paragraph-0"]').text()).toContain('第一段正文')
    expect(w.get('[data-testid="creation-real-gen-citation-0-0"]').text()).toContain('只读引用原文')
    expect(w.get('[data-testid="creation-real-gen-adopt-selected"]').attributes('disabled')).toBeDefined()
  })

  it('技术详情默认折叠且可展开，版本区具备窄屏单列结构与 tab 可访问属性', async () => {
    const w = await mountPanel()
    await clickStart(w)

    const batchTech = w.get('[data-testid="creation-real-gen-tech"]')
    const versionTech = w.get('[data-testid="creation-real-gen-version-tech"]')
    expect(batchTech.attributes('open')).toBeUndefined()
    expect(versionTech.attributes('open')).toBeUndefined()
    expect(batchTech.text()).toContain('b1')
    expect(versionTech.text()).toContain('v-original_voice-4')
    expect(versionTech.text()).toContain('v2-id')
    expect(versionTech.text()).toContain('sha-original_voice-4')

    await batchTech.get('summary').trigger('click')
    await versionTech.get('summary').trigger('click')
    expect(batchTech.attributes('open')).toBeDefined()
    expect(versionTech.attributes('open')).toBeDefined()

    const compare = w.get('[data-testid="creation-real-gen-compare"]')
    expect(compare.attributes('data-responsive-layout')).toBe('single-column-stack')
    const tablist = w.get('[role="tablist"]')
    expect(tablist.attributes('data-responsive-layout')).toBe('stack-on-mobile')
    const originalTab = w.get('[data-testid="creation-real-gen-tab-original_voice"]')
    expect(originalTab.attributes('role')).toBe('tab')
    expect(originalTab.attributes('aria-selected')).toBe('true')
    expect(originalTab.attributes('aria-controls')).toBe('creation-real-gen-version-panel-original_voice')
    const versionList = w.get('[data-testid="creation-real-gen-version-list"]')
    expect(versionList.attributes('data-responsive-layout')).toBe('single-column-stack')
    expect(versionList.classes()).toContain('grid')

    await w.get('[data-testid="creation-real-gen-tab-literary_prose"]').trigger('click')
    const literaryTab = w.get('[data-testid="creation-real-gen-tab-literary_prose"]')
    expect(literaryTab.attributes('aria-selected')).toBe('true')
    expect(w.get('[data-testid="creation-real-gen-active-version-title"]').text()).toContain('文艺散文')
    expect(w.get('[data-testid="creation-real-gen-paragraph-0"]').text()).toContain('literary_prose 第一段正文')
  })

  it('逐段勾选采纳：只把勾选段落通过事件交给父组件', async () => {
    const w = await mountPanel()
    await clickStart(w)
    await w.get('[data-testid="creation-real-gen-pick-0"]').setValue(true)
    expect(w.get('[data-testid="creation-real-gen-adopt-selected"]').attributes('disabled')).toBeUndefined()
    await w.get('[data-testid="creation-real-gen-adopt-selected"]').trigger('click')
    const emitted = w.emitted('adopt-paragraphs')
    expect(emitted).toBeTruthy()
    const payload = emitted?.[0]?.[0] as { paragraphs: unknown[]; variant: string } | undefined
    if (!payload) throw new Error('adopt-paragraphs payload missing')
    expect(payload.variant).toBe('original_voice')
    expect(payload.paragraphs).toHaveLength(1)
  })

  it('整版作为底稿：emit edit-draft 完整服务器草稿版本', async () => {
    const w = await mountPanel()
    await clickStart(w)
    await w.get('[data-testid="creation-real-gen-adopt-whole"]').trigger('click')
    const emitted = w.emitted('edit-draft')
    expect(emitted).toBeTruthy()
    const version = emitted?.[0]?.[0] as WritingVersion | undefined
    if (!version) throw new Error('edit-draft payload missing')
    expect(version.id).toBe('v-original_voice-4')
    expect(version.paragraphs).toHaveLength(1)
  })

  it('事实差异：needs_verification/改写待复核/缺失要点与待核对谱系均提示但不改写正文', async () => {
    api.getWritingVersion.mockImplementation(async (_id: string, no: number) => {
      if (no === 4) {
        const version = draftVersion('original_voice', 4, [
          {
            paragraph_id: 'p-ov-1',
            role: 'paragraph',
            text: '待核对改写段',
            provenance: 'rewritten_pending_review',
            review: { status: 'needs_verification', reason: 'quote_mismatch' },
            citations: [
              { note_id: 'n2', quote: '候选引用', lineage_status: 'needs_review' }
            ]
          }
        ])
        version.missing_points = ['缺少结尾行动建议']
        return { version }
      }
      return { version: draftVersion('literary_prose', 5) }
    })
    const w = await mountPanel()
    await clickStart(w)
    expect(w.text()).toContain('待人工核对')
    expect(w.text()).toContain('改写内容待复核')
    expect(w.get('[data-testid="creation-real-gen-lineage-review"]').text()).toContain('待核对')
    expect(w.get('[data-testid="creation-real-gen-missing"]').text()).toContain('缺少结尾行动建议')
  })

  it('仅一个变体成功（partial）时不展示采纳入口并说明原因', async () => {
    const onlySummary = successResponse().versions_summary?.[0]
    if (!onlySummary) throw new Error('fixture summary missing')
    api.generateWriting.mockResolvedValue({
      batch: batch({ status: 'succeeded' }),
      versions_summary: [onlySummary]
    })
    const w = await mountPanel()
    await clickStart(w)
    expect(w.get('[data-testid="creation-real-gen-no-adopt"]').text()).toMatch(/两个.*草稿版本/)
    expect(w.find('[data-testid="creation-real-gen-adopt-selected"]').exists()).toBe(false)
    expect(w.find('[data-testid="creation-real-gen-adopt-whole"]').exists()).toBe(false)
  })

  it('批次 failed（超时）展示错误与新键重试，不展示成稿', async () => {
    api.generateWriting.mockResolvedValue({
      batch: batch({ status: 'failed', error_code: 'model_timeout', error_message: '模型超时' })
    })
    const w = await mountPanel()
    await clickStart(w)
    expect(w.get('[data-testid="creation-real-gen-error"]').text()).toContain('模型超时')
    expect(w.find('[data-testid="creation-real-gen-adopt-selected"]').exists()).toBe(false)
    expect(w.get('[data-testid="creation-real-gen-retry-new"]').exists()).toBe(true)

    await w.get('[data-testid="creation-real-gen-retry-new"]').trigger('click')
    await flushPromises()
    expect(api.generateWriting).toHaveBeenCalledTimes(2)
    const firstId = generatePayload(0).client_request_id
    const secondId = generatePayload(1).client_request_id
    expect(secondId).not.toBe(firstId)
  })

  it('refused 拒答不展示采纳，给出补充素材引导', async () => {
    api.generateWriting.mockResolvedValue({
      batch: batch({ status: 'refused', error_code: 'insufficient_material', error_message: '素材不足' })
    })
    const w = await mountPanel()
    await clickStart(w)
    expect(w.get('[data-testid="creation-real-gen-error"]').text()).toContain('素材不足')
    expect(w.find('[data-testid="creation-real-gen-adopt-selected"]').exists()).toBe(false)
  })

  it('503 model_unavailable 明确提示未开放、落 failed 批次摘要且同键可重放', async () => {
    const failedBatch = batch({
      id: 'bat-503',
      status: 'failed',
      error_code: 'model_unavailable',
      error_message: '生成未开放',
      versions_summary: []
    })
    api.generateWriting.mockRejectedValue({
      response: {
        status: 503,
        data: {
          detail: {
            code: 'model_unavailable',
            message: '生成未开放',
            extra: { batch: failedBatch }
          }
        }
      }
    })
    const w = await mountPanel()
    await clickStart(w)
    expect(w.get('[data-testid="creation-real-gen-unavailable"]').text()).toContain('未开放')
    expect(w.find('[data-testid="creation-real-gen-adopt-selected"]').exists()).toBe(false)
    // B2b-00a：503 批次已持久化，前端保留批次摘要供同键重放。
    expect(w.get('[data-testid="creation-real-gen-tech"]').text()).toContain('bat-503')

    const firstId = generatePayload(0).client_request_id
    await w.get('[data-testid="creation-real-gen-retry-same"]').trigger('click')
    await flushPromises()
    expect(api.generateWriting).toHaveBeenCalledTimes(2)
    expect(generatePayload(1).client_request_id).toBe(firstId)
  })

  it('429 限流展示 retry_after 提示且不产生采纳区', async () => {
    api.generateWriting.mockRejectedValue({
      response: {
        status: 429,
        data: { detail: { code: 'generation_rate_limited', message: '过于频繁', retry_after_seconds: 30 } }
      }
    })
    const w = await mountPanel()
    await clickStart(w)
    expect(w.get('[data-testid="creation-real-gen-error"]').text()).toContain('30 秒')
    expect(w.find('[data-testid="creation-real-gen-adopt-selected"]').exists()).toBe(false)
  })

  it('响应丢失后同键重试复用 client_request_id 与冻结载荷，且按同一批次轮询', async () => {
    const networkError = new Error('network lost')
    api.generateWriting.mockRejectedValueOnce(networkError)
    api.generateWriting.mockResolvedValueOnce(successResponse())
    const w = await mountPanel()
    await clickStart(w)
    expect(w.get('[data-testid="creation-real-gen-retry-same"]').exists()).toBe(true)
    const firstPayload = generatePayload(0)

    await w.get('[data-testid="creation-real-gen-retry-same"]').trigger('click')
    await flushPromises()
    expect(api.generateWriting).toHaveBeenCalledTimes(2)
    const secondPayload = generatePayload(1)
    expect(secondPayload.client_request_id).toBe(firstPayload.client_request_id)
    expect(secondPayload.snapshot_id).toBe(firstPayload.snapshot_id)
    expect(secondPayload.outline_sha256).toBe(firstPayload.outline_sha256)
    // 第二次返回同批次成功，进入对照而不是新建批次流程
    expect(w.get('[data-testid="creation-real-gen-compare"]').exists()).toBe(true)
  })

  it('409 generation_in_progress 自动打开返回批次的轮询，不重复提交', async () => {
    api.generateWriting.mockRejectedValue({
      response: {
        status: 409,
        data: {
          detail: {
            code: 'generation_in_progress',
            message: '已有进行中批次',
            batch_id: 'bat-existing'
          }
        }
      }
    })
    api.getGenerationBatch.mockResolvedValue({
      batch: batch({ id: 'bat-existing', status: 'succeeded' }),
      versions_summary: successResponse().versions_summary
    })
    const w = await mountPanel()
    await clickStart(w)
    expect(api.generateWriting).toHaveBeenCalledTimes(1)
    expect(api.getGenerationBatch).toHaveBeenCalledWith('w1', 'bat-existing')
    expect(w.get('[data-testid="creation-real-gen-compare"]').exists()).toBe(true)
  })

  it('409 source_invalidated 向上 emit 供父组件打开 R7 决策面板', async () => {
    const err = {
      response: {
        status: 409,
        data: {
          detail: {
            code: 'source_invalidated',
            message: '来源已失效，无法写入旧稿',
            derived_cleanup_status: 'pending_decision',
            snapshot_valid: false,
            recovery_required: true,
            available_actions: ['keep_independent', 'purge_auto']
          }
        }
      }
    }
    api.generateWriting.mockRejectedValue(err)
    const w = await mountPanel()
    await clickStart(w)
    expect(w.emitted('source-invalidated')).toBeTruthy()
    expect(w.get('[data-testid="creation-real-gen-error"]').text()).toContain('失效')
  })

  it('轮询中取消：调用 cancel 并在 cancelled 终态停止，不展示采纳', async () => {
    vi.useFakeTimers()
    api.generateWriting.mockResolvedValue({ batch: batch({ status: 'pending', cancelable: true }) })
    api.getGenerationBatch.mockResolvedValue({ batch: batch({ status: 'running', cancelable: true }) })
    const w = await mountPanel()
    await clickStart(w)
    expect(w.get('[data-testid="creation-real-gen-cancel"]').exists()).toBe(true)

    await w.get('[data-testid="creation-real-gen-cancel"]').trigger('click')
    await flushPromises()
    expect(api.cancelGenerationBatch).toHaveBeenCalledTimes(1)
    const cancelPayload = api.cancelGenerationBatch.mock.calls[0]
    expect(cancelPayload[0]).toBe('w1')
    expect(cancelPayload[1]).toBe('b1')
    expect(cancelPayload[2]).toMatch(/^cancel-/)
    expect(w.find('[data-testid="creation-real-gen-error"]').exists()).toBe(false)
    // cancelled 终态：无采纳入口，可新键重试
    expect(w.find('[data-testid="creation-real-gen-adopt-selected"]').exists()).toBe(false)
    expect(w.get('[data-testid="creation-real-gen-retry-new"]').exists()).toBe(true)
    vi.useRealTimers()
  })

  it('切号后旧轮询定时器被清理，迟到响应不落入新账号面板', async () => {
    vi.useFakeTimers()
    api.generateWriting.mockResolvedValue({ batch: batch({ status: 'running', cancelable: true }) })
    const w = await mountPanel()
    await clickStart(w)
    // 首次立即轮询已发生；清空调用记录后验证切号会取消后续定时器。
    api.getGenerationBatch.mockClear()

    await w.setProps({ accountKey: 'user-b' })
    await flushPromises()
    // 切号重置：回到空闲，旧定时器已清除
    expect(w.find('[data-testid="creation-real-gen-status"]').attributes('data-status')).toBe('idle')
    await vi.advanceTimersByTimeAsync(10000)
    expect(api.getGenerationBatch).not.toHaveBeenCalled()
    vi.useRealTimers()
  })

  it('400 路由白名单（显式空集合）预检拒绝：提示且不提供同键重试', async () => {
    api.generateWriting.mockRejectedValue({
      response: {
        status: 400,
        data: {
          detail: {
            code: 'external_provider_not_allowed',
            message: '当前模型路由不在服务端白名单内；显式空白名单下任何路由均不可用',
            allowed_routes: []
          }
        }
      }
    })
    const w = await mountPanel()
    await clickStart(w)
    expect(w.get('[data-testid="creation-real-gen-error"]').text()).toContain('空集合')
    expect(w.find('[data-testid="creation-real-gen-retry-same"]').exists()).toBe(false)
    expect(w.find('[data-testid="creation-real-gen-adopt-selected"]').exists()).toBe(false)
  })

  it('404 account_not_found（账号注销）引导重新登录且不重试', async () => {
    api.generateWriting.mockRejectedValue({
      response: { status: 404, data: { detail: { code: 'account_not_found', message: '账号不存在' } } }
    })
    const w = await mountPanel()
    await clickStart(w)
    expect(w.get('[data-testid="creation-real-gen-error"]').text()).toContain('重新登录')
    expect(w.find('[data-testid="creation-real-gen-retry-same"]').exists()).toBe(false)
  })

  it('keep_independent 无快照的 source_invalidated 走 R7 事件且不建批次', async () => {
    api.generateWriting.mockRejectedValue({
      response: {
        status: 409,
        data: {
          detail: {
            code: 'source_invalidated',
            message: '独立保留稿未绑定有效素材快照，不能发起生成',
            reason: 'keep_independent_without_snapshot',
            available_actions: ['create_writing_from_valid_snapshot']
          }
        }
      }
    })
    const w = await mountPanel()
    await clickStart(w)
    const emitted = w.emitted('source-invalidated')
    expect(emitted).toBeTruthy()
    const errorArg = emitted?.[0]?.[0] as { response?: { data?: { detail?: { reason?: string } } } }
    expect(errorArg.response?.data?.detail?.reason).toBe('keep_independent_without_snapshot')
  })

  it('卸载后停止轮询，不再发起批次查询', async () => {
    vi.useFakeTimers()
    api.generateWriting.mockResolvedValue({ batch: batch({ status: 'running', cancelable: true }) })
    const w = await mountPanel()
    await clickStart(w)
    api.getGenerationBatch.mockClear()
    w.unmount()
    await vi.advanceTimersByTimeAsync(10000)
    expect(api.getGenerationBatch).not.toHaveBeenCalled()
    vi.useRealTimers()
  })

  it('R15 提纲未保存/保存中门控：展示原因且禁用生成按钮', async () => {
    const w = await mountPanel({
      outlineConfirmed: false,
      outlineBlockedHint: '提纲有未保存修改：请先保存并重新确认。'
    })
    expect(w.get('[data-testid="creation-real-gen-outline-blocked"]').text()).toContain('未保存')
    expect(w.get('[data-testid="creation-real-gen-start"]').attributes('disabled')).toBeDefined()
    expect(api.generateWriting).not.toHaveBeenCalled()
  })

  it('R15 生成后提纲上下文变化：旧批次标记过期并隐藏采纳区', async () => {
    const w = await mountPanel({ outlineContextKey: 'ctx-v2-clean' })
    await clickStart(w)
    expect(w.find('[data-testid="creation-real-gen-compare"]').exists()).toBe(true)
    await w.setProps({ outlineContextKey: 'ctx-v2-dirty-true' })
    await flushPromises()
    expect(w.get('[data-testid="creation-real-gen-outline-stale"]').text()).toContain('旧提纲')
    expect(w.find('[data-testid="creation-real-gen-compare"]').exists()).toBe(false)
    expect(w.find('[data-testid="creation-real-gen-adopt-selected"]').exists()).toBe(false)
  })

  it('R15 同步提交中可查活跃批次并取消；迟到成功响应不覆盖取消终态', async () => {
    let resolveGenerate!: (value: unknown) => void
    api.generateWriting.mockImplementation(
      () => new Promise((resolve) => { resolveGenerate = resolve })
    )
    api.listGenerationBatches.mockResolvedValue({
      items: [batch({ id: 'b-active', status: 'running', cancelable: true })]
    })
    api.cancelGenerationBatch.mockResolvedValue({
      batch: batch({ id: 'b-active', status: 'cancelled', cancelable: false })
    })
    const w = await mountPanel()
    await w.get('[data-testid="creation-real-gen-start"]').trigger('click')
    await flushPromises()
    expect(w.get('[data-testid="creation-real-gen-cancel"]').text()).toContain('取消提交')

    await w.get('[data-testid="creation-real-gen-cancel"]').trigger('click')
    await flushPromises()
    expect(api.listGenerationBatches).toHaveBeenCalledWith('w1')
    expect(api.cancelGenerationBatch).toHaveBeenCalledTimes(1)
    expect(api.cancelGenerationBatch.mock.calls[0][1]).toBe('b-active')
    const cancelKey = api.cancelGenerationBatch.mock.calls[0][2] as string
    expect(cancelKey).toMatch(/^cancel-/)

    // 同步 POST 迟到的成功响应不得把已取消批次改回成功。
    resolveGenerate(successResponse())
    await flushPromises()
    expect(w.find('[data-testid="creation-real-gen-compare"]').exists()).toBe(false)
    expect(w.get('[data-testid="creation-real-gen-status"]').attributes('data-status')).toBe('cancelled')
    expect(api.cancelGenerationBatch).toHaveBeenCalledTimes(1)
  })

  it('R15 取消响应丢失后重试沿用同一取消键，不生成新键', async () => {
    api.generateWriting.mockResolvedValue({ batch: batch({ id: 'b1', status: 'running', cancelable: true }) })
    api.getGenerationBatch.mockResolvedValue({ batch: batch({ id: 'b1', status: 'running', cancelable: true }) })
    api.cancelGenerationBatch
      .mockRejectedValueOnce({ response: { status: 500, data: { detail: { code: 'network_error', message: '网络中断' } } } })
      .mockResolvedValueOnce({ batch: batch({ id: 'b1', status: 'cancelled', cancelable: false }) })
    const w = await mountPanel()
    await clickStart(w)
    expect(w.get('[data-testid="creation-real-gen-cancel"]').exists()).toBe(true)

    await w.get('[data-testid="creation-real-gen-cancel"]').trigger('click')
    await flushPromises()
    expect(api.cancelGenerationBatch).toHaveBeenCalledTimes(1)
    const firstKey = api.cancelGenerationBatch.mock.calls[0][2] as string

    await w.get('[data-testid="creation-real-gen-cancel"]').trigger('click')
    await flushPromises()
    expect(api.cancelGenerationBatch).toHaveBeenCalledTimes(2)
    expect(api.cancelGenerationBatch.mock.calls[1][2]).toBe(firstKey)
    expect(w.get('[data-testid="creation-real-gen-status"]').attributes('data-status')).toBe('cancelled')
  })

  it('B2b-02 model_refused 409：固定拒答文案、无采纳入口，三处 validation_errors 并集安全渲染', async () => {
    const failedBatch = batch({
      id: 'b-refused',
      status: 'failed',
      error_code: 'model_refused',
      error_message: 'provider raw secret must not render',
      validation_errors: ['paragraph[0]_bad_role'],
      progress: {
        stage: 'refused',
        validation_errors: [
          'variant[0]:paragraph[1]_fact_paragraph_without_citation',
          'provider free text leak xyz'
        ]
      }
    })
    api.generateWriting.mockRejectedValue({
      response: {
        status: 409,
        data: {
          detail: {
            code: 'model_refused',
            message: 'provider raw message must not render',
            validation_errors: [
              'variant[0]:paragraph[1]_fact_paragraph_without_citation'
            ],
            batch: failedBatch
          }
        }
      }
    })
    const w = await mountPanel()
    await clickStart(w)

    expect(w.get('[data-testid="creation-real-gen-status"]').attributes('data-status')).toBe('refused')
    const errorText = w.get('[data-testid="creation-real-gen-error"]').text()
    expect(errorText).toContain('拒答')
    expect(errorText).not.toContain('provider raw')
    expect(w.find('[data-testid="creation-real-gen-compare"]').exists()).toBe(false)
    expect(w.find('[data-testid="creation-real-gen-adopt-selected"]').exists()).toBe(false)
    expect(w.get('[data-testid="creation-real-gen-retry-new"]').exists()).toBe(true)

    const validation = w.get('[data-testid="creation-real-gen-validation"]')
    const validationText = validation.text()
    expect(validationText).toContain('fact_paragraph_without_citation')
    expect(validationText).toContain('paragraph[0]_bad_role')
    expect(validationText).toContain('条')
    // 未知/自由文本绝不原样渲染。
    expect(validationText).not.toContain('provider free text leak')
    expect(validationText).not.toContain('provider raw')
  })

  it('B2b-02 failed/stale_batch_reclaimed 展示固定回收文案且不展示成稿', async () => {
    api.generateWriting.mockResolvedValue({
      batch: batch({
        status: 'failed',
        error_code: 'stale_batch_reclaimed',
        error_message: 'internal raw reclaim detail'
      })
    })
    const w = await mountPanel()
    await clickStart(w)
    expect(w.get('[data-testid="creation-real-gen-error"]').text()).toContain('回收')
    expect(w.get('[data-testid="creation-real-gen-error"]').text()).not.toContain('internal raw')
    expect(w.find('[data-testid="creation-real-gen-adopt-selected"]').exists()).toBe(false)
    expect(w.get('[data-testid="creation-real-gen-retry-new"]').exists()).toBe(true)
  })

  it('B2b-02 failed/batch_terminal_conflict 展示终态冲突提示', async () => {
    api.generateWriting.mockResolvedValue({
      batch: batch({
        status: 'failed',
        error_code: 'batch_terminal_conflict',
        error_message: 'raw conflict'
      })
    })
    const w = await mountPanel()
    await clickStart(w)
    expect(w.get('[data-testid="creation-real-gen-error"]').text()).toContain('终态')
    expect(w.find('[data-testid="creation-real-gen-adopt-selected"]').exists()).toBe(false)
  })

  it('P3C 成功草稿角色普通视图显示中文，原始枚举收进默认折叠的段落技术详情', async () => {
    api.getWritingVersion.mockImplementation(async (_id: string, no: number) => {
      if (no === 4) {
        return {
          version: draftVersion('original_voice', 4, [
            { paragraph_id: 'h1', role: 'heading', text: '提纲标题', provenance: 'auto_heading' },
            { paragraph_id: 'q1', role: 'quote', text: '引用原句', citations: [] },
            { paragraph_id: 'p1', role: 'paragraph', text: '正文段落', provenance: 'rewritten_pending_review', review: { status: 'rewritten_pending_review' } }
          ])
        }
      }
      return { version: draftVersion('literary_prose', 5) }
    })
    const w = await mountPanel()
    await clickStart(w)
    const compare = w.get('[data-testid="creation-real-gen-compare"]')

    // 普通视图：角色与来源均为中文，芯片本身不直接暴露技术枚举。
    expect(compare.get('[data-testid="creation-real-gen-role-chip-0"]').text()).toContain('标题')
    expect(compare.get('[data-testid="creation-real-gen-role-chip-1"]').text()).toContain('引用')
    expect(compare.get('[data-testid="creation-real-gen-role-chip-2"]').text()).toContain('正文')
    expect(compare.get('[data-testid="creation-real-gen-role-chip-0"]').text()).not.toContain('heading')
    expect(compare.get('[data-testid="creation-real-gen-role-chip-1"]').text()).not.toContain('quote')
    expect(compare.get('[data-testid="creation-real-gen-role-chip-2"]').text()).not.toContain('paragraph')
    expect(compare.get('[data-testid="creation-real-gen-provenance-chip-0"]').text()).toContain('自动标题')
    expect(compare.get('[data-testid="creation-real-gen-provenance-chip-2"]').text()).toContain('改写待核对')
    expect(compare.get('[data-testid="creation-real-gen-provenance-chip-2"]').text()).not.toContain('rewritten_pending_review')

    // 原始技术字段保留在默认折叠的段落详情中，展开后可查看。
    const headingTech = w.get('[data-testid="creation-real-gen-paragraph-tech-0"]')
    const bodyTech = w.get('[data-testid="creation-real-gen-paragraph-tech-2"]')
    expect(headingTech.attributes('open')).toBeUndefined()
    expect(bodyTech.attributes('open')).toBeUndefined()
    expect(headingTech.text()).toContain('heading')
    expect(bodyTech.text()).toContain('paragraph')
    expect(bodyTech.text()).toContain('rewritten_pending_review')
    expect(bodyTech.text()).toContain('p1')
    await bodyTech.get('summary').trigger('click')
    expect(bodyTech.attributes('open')).toBeDefined()

    // 版本标题普通视图不暴露 variant 枚举；原始 variant 在版本技术详情 JSON 中。
    const title = w.get('[data-testid="creation-real-gen-active-version-title"]')
    expect(title.text()).toContain('原创原声实际版本')
    expect(title.text()).not.toContain('original_voice')
    const versionTech = w.get('[data-testid="creation-real-gen-version-tech"]')
    expect(versionTech.attributes('open')).toBeUndefined()
    expect(versionTech.text()).toContain('original_voice')
  })
})
