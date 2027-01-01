/**
 * P3c-B 文风卡离线体验接入 WritingGenerationPanel 的回归测试。
 *
 * 重点证明：
 * - 离线体验在生成开关关闭时仍可使用，且不触发任何生成/批次接口；
 * - 选择/对照文风卡不会向 generate 请求体混入 style_card/style_params；
 * - 文风卡交互不改变 citation / quote_hash / provenance / review、拒答与批次状态，
 *   也不改变既有采纳事件载荷契约（真实 original_voice/literary_prose 双版本流程保留）。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import WritingGenerationPanel from '../WritingGenerationPanel.vue'
import type {
  GenerateBatch,
  GenerateWritingPayload,
  WritingVersion
} from '@/queries/personalWritings'

const api = vi.hoisted(() => ({
  generateWriting: vi.fn(),
  getGenerationBatch: vi.fn(),
  cancelGenerationBatch: vi.fn(),
  getWritingVersion: vi.fn(),
  listGenerationBatches: vi.fn()
}))

vi.mock('@/queries/personalWritings', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/queries/personalWritings')>()
  return { ...actual, ...api }
})

const QUOTE_HASH = 'h'.repeat(64)

function draftVersion(variant: string, no: number): WritingVersion {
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
    paragraphs: [
      {
        paragraph_id: `p-${variant}-1`,
        role: 'paragraph',
        text: `${variant} 第一段正文`,
        provenance: 'rewritten_pending_review',
        review: { status: 'needs_verification', reason: 'quote_mismatch' },
        citations: [
          {
            note_id: 'n1',
            note_title: '合成笔记一',
            note_version: 1,
            char_start: 0,
            char_end: 12,
            quote: '这是服务端返回的只读引用原文。',
            quote_hash: QUOTE_HASH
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
  wrapper = mount(WritingGenerationPanel, { props: { ...baseProps, ...props } })
  await flushPromises()
  return wrapper
}

async function toggleDisclosure(w: VueWrapper, testid: string): Promise<void> {
  await w.get(`[data-testid="${testid}"]`).trigger('click')
  await flushPromises()
}

async function interactWithStyleExperience(w: VueWrapper): Promise<void> {
  // P4：默认折叠的参数/对照/技术详情均按需展开；选择与展开全程不得发起请求。
  await w.get('[data-testid="style-card-select"]').setValue('concise_field_notes')
  await flushPromises()
  await toggleDisclosure(w, 'style-params-toggle')
  await toggleDisclosure(w, 'style-compare-toggle')
  await w.get('[data-testid="style-compare-other-select"]').setValue('reflective_essay')
  await flushPromises()
  await w.get('[data-testid="style-compare-only-changed"]').setValue(true)
  await flushPromises()
  await toggleDisclosure(w, 'style-experience-tech-toggle')
  // 收起详情，模拟用户预览后回到生成入口再发起生成。
  await toggleDisclosure(w, 'style-experience-tech-toggle')
  await toggleDisclosure(w, 'style-compare-toggle')
  await toggleDisclosure(w, 'style-params-toggle')
  await flushPromises()
}

function lastPayload(): GenerateWritingPayload {
  const call = api.generateWriting.mock.calls.at(-1)
  if (!call) throw new Error('generateWriting not called')
  return call[1] as GenerateWritingPayload
}

describe('WritingGenerationPanel × P3c-B 文风卡离线体验', () => {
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

  it('生成开关关闭时：离线文风卡体验可用，但不调用任何生成/批次接口', async () => {
    const w = await mountPanel({ generationEnabled: false })

    expect(w.get('[data-testid="creation-real-gen-closed"]').exists()).toBe(true)
    expect(w.get('[data-testid="style-experience"]').exists()).toBe(true)
    await interactWithStyleExperience(w)

    expect(w.get('[data-testid="style-card-display-name"]').text()).toContain('简洁观察手记')
    expect(api.generateWriting).not.toHaveBeenCalled()
    expect(api.getGenerationBatch).not.toHaveBeenCalled()
    expect(api.getWritingVersion).not.toHaveBeenCalled()
    expect(api.listGenerationBatches).not.toHaveBeenCalled()
    expect(w.find('[data-testid="creation-real-gen-start"]').exists()).toBe(false)
  })

  it('文风卡交互后发起生成：请求载荷不含 style_card/style_params，变体契约不变', async () => {
    const w = await mountPanel()
    await interactWithStyleExperience(w)

    await w.get('[data-testid="creation-real-gen-start"]').trigger('click')
    await flushPromises()

    expect(api.generateWriting).toHaveBeenCalledTimes(1)
    const payload = lastPayload()
    expect(payload.variants).toEqual(['original_voice', 'literary_prose'])
    expect(payload.snapshot_id).toBe('snap1')
    expect(payload.outline_version_id).toBe('v2-id')
    expect(Object.keys(payload).sort()).toEqual(
      [
        'client_request_id',
        'idempotency_scope',
        'outline_sha256',
        'outline_version_id',
        'snapshot_id',
        'variants'
      ].sort()
    )
    expect(payload).not.toHaveProperty('style_card')
    expect(payload).not.toHaveProperty('style_card_id')
    expect(payload).not.toHaveProperty('style_params')
    expect(payload).not.toHaveProperty('style_card_version')
  })

  it('成功批次：文风卡交互不改变 citation/quote_hash/provenance/review，采纳事件完整保留', async () => {
    const w = await mountPanel()
    await interactWithStyleExperience(w)
    await w.get('[data-testid="creation-real-gen-start"]').trigger('click')
    await flushPromises()

    expect(w.get('[data-testid="creation-real-gen-status"]').attributes('data-status')).toBe('succeeded')
    // 真实双版本对照契约仍在。
    expect(w.get('[data-testid="creation-real-gen-compare"]').exists()).toBe(true)
    expect(w.get('[data-testid="creation-real-gen-tab-original_voice"]').text()).toContain('原创原声')
    expect(w.get('[data-testid="creation-real-gen-tab-literary_prose"]').text()).toContain('文艺散文')
    expect(w.get('[data-testid="creation-real-gen-citation-0-0"]').text()).toContain('只读引用原文')

    await w.get('[data-testid="creation-real-gen-pick-0"]').setValue(true)
    await w.get('[data-testid="creation-real-gen-adopt-selected"]').trigger('click')
    await flushPromises()

    const emitted = w.emitted('adopt-paragraphs')
    expect(emitted).toBeTruthy()
    const adopted = emitted?.[0]?.[0] as {
      variant: string
      paragraphs: Array<{
        provenance?: string
        review?: { status?: string }
        citations?: Array<{ quote_hash?: string; quote?: string }>
      }>
    }
    expect(adopted.variant).toBe('original_voice')
    const paragraph = adopted.paragraphs[0]
    expect(paragraph?.provenance).toBe('rewritten_pending_review')
    expect(paragraph?.review?.status).toBe('needs_verification')
    expect(paragraph?.citations).toHaveLength(1)
    expect(paragraph?.citations?.[0]?.quote_hash).toBe(QUOTE_HASH)
    expect(paragraph?.citations?.[0]?.quote).toBe('这是服务端返回的只读引用原文。')
  })

  it('拒答流程：文风卡选择不改变 refused 终态、固定文案与无采纳入口', async () => {
    api.generateWriting.mockRejectedValue({
      response: {
        status: 409,
        data: {
          detail: {
            code: 'model_refused',
            message: 'provider raw secret must not render',
            batch: batch({ status: 'refused', error_code: 'model_refused' })
          }
        }
      }
    })
    const w = await mountPanel()
    await interactWithStyleExperience(w)

    await w.get('[data-testid="creation-real-gen-start"]').trigger('click')
    await flushPromises()

    expect(w.get('[data-testid="creation-real-gen-status"]').attributes('data-status')).toBe('refused')
    const errorText = w.get('[data-testid="creation-real-gen-error"]').text()
    expect(errorText).toContain('拒答')
    expect(errorText).not.toContain('provider raw secret')
    expect(w.find('[data-testid="creation-real-gen-adopt-selected"]').exists()).toBe(false)
    expect(w.find('[data-testid="creation-real-gen-adopt-whole"]').exists()).toBe(false)
    // 离线体验仍可操作，且请求载荷依旧干净。
    expect(w.get('[data-testid="style-experience"]').exists()).toBe(true)
    expect(lastPayload()).not.toHaveProperty('style_params')
  })

  it('批次轮询状态不受文风卡对照切换影响（仍按批次接口推进）', async () => {
    vi.useFakeTimers()
    api.generateWriting.mockResolvedValue({ batch: batch({ status: 'pending', cancelable: true }) })
    api.getGenerationBatch.mockResolvedValueOnce({ batch: batch({ status: 'running', cancelable: true }) })
    api.getGenerationBatch.mockResolvedValue({ batch: batch({ status: 'succeeded' }) })

    const w = await mountPanel()
    await w.get('[data-testid="creation-real-gen-start"]').trigger('click')
    await flushPromises()
    // 首次轮询返回 running 后，在等待退避定时器期间展开文风卡对照并切换对照卡。
    await w.get('[data-testid="style-compare-toggle"]').trigger('click')
    await flushPromises()
    await w.get('[data-testid="style-compare-other-select"]').setValue('literary_prose')
    await flushPromises()

    expect(api.getGenerationBatch).toHaveBeenCalledWith('w1', 'b1')
    await vi.advanceTimersByTimeAsync(3000)
    await flushPromises()
    expect(w.get('[data-testid="creation-real-gen-status"]').attributes('data-status')).toBe('succeeded')
    vi.useRealTimers()
  })
})
