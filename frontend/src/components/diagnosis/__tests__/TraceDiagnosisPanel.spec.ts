/**
 * VIS-7B 失败定位面板单测：真实 Trace 首屏结论、阶段点击、T16 模拟、unknown/partial/409/历史与迟到响应。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import type { TraceDiagnosisResponse } from '@/queries/diagnosis'
import type { EvidenceCallView } from '@/utils/traceEvidence'
import { setAuthScope } from '@/utils/authScope'

vi.mock('@/queries/diagnosis', () => ({
  requestTraceDiagnosis: vi.fn(),
}))

import { requestTraceDiagnosis } from '@/queries/diagnosis'
import TraceDiagnosisPanel from '@/components/diagnosis/TraceDiagnosisPanel.vue'

const mockedRequest = vi.mocked(requestTraceDiagnosis)
const DOC_UUID = '11111111-2222-4333-8444-555555555555'
const TARGET = `${DOC_UUID}#3`

function makeCalls(): EvidenceCallView[] {
  const candidate = {
    key: 'c1',
    index: 0,
    candidateId: TARGET,
    candidateIdMissing: false,
    documentId: DOC_UUID,
    chunkIndexText: '3',
    chunkIdentity: TARGET,
    shortIdentity: '…55555555#3',
    vectorId: 'vec-3',
    rank: '4',
    rankMissing: false,
    scoreType: { code: 'rrf', label: 'RRF 融合分', known: true },
    score: 0.02,
    scoreText: '0.02',
    scoreKind: 'value',
    scoreSource: 'rrf',
    disposition: null,
    reason: null,
    headingPath: '未记录',
    structureKind: '未记录',
    contentChars: '10',
    contentSha256Prefix: '3333333333333333'
  }
  return [
    {
      key: 'call-r1',
      retrievalId: 'r1',
      retrievalIdText: 'r1',
      registered: true,
      requestLevel: false,
      pathCode: 'pipeline_kb',
      pathLabel: '管线知识库检索',
      pathKnown: true,
      callId: '',
      round: null,
      roundText: '未记录',
      toolName: '',
      queryPreview: '重排窗口为什么没有包含目标片段？',
      statusCode: 'done',
      reason: null,
      errorType: '',
      latencyMs: 100,
      latencyText: '100ms',
      stageCount: 1,
      stageCountText: '1',
      stages: [
        {
          key: 'call-r1::s0',
          index: 0,
          nameCode: 'fusion',
          nameLabel: '融合',
          nameKnown: true,
          stageKey: 'q0_fusion',
          order: 0,
          status: 'done',
          latencyMs: 10,
          latencyText: '10ms',
          reason: null,
          candidateCount: 5,
          returnedCount: 5,
          omittedCount: 0,
          candidateCountText: '5',
          returnedCountText: '5',
          omittedCountText: '0',
          countsSummary: '候选 5 · 返回 5 · 省略 0',
          truncated: false,
          truncatedReason: null,
          trimNotice: null,
          candidates: [candidate],
          detail: []
        }
      ],
      context: null,
      kbScope: null,
      permissionCheck: null
    } as unknown as EvidenceCallView
  ]
}

function t16Response(): TraceDiagnosisResponse {
  return {
    api_version: 1,
    mode: 'recorded_trace',
    is_simulation: false,
    trace_id: 'trace-t16',
    trace_created_at: '2026-12-26T01:30:00+00:00',
    provenance: {
      document_id: DOC_UUID,
      document_version: 1,
      version_basis: 'at_trace_time',
      provenance_status: 'known',
      latest_version: 1,
      available_versions: [1],
      reason: null
    },
    diagnosis: {
      schema_version: 1,
      conclusion: 'first_missing',
      first_missing: 'rerank_window_truncation',
      reason: 'rerank_window_truncation',
      evidence_status: 'sufficient',
      detail: { target_rank: 4, rerank_window: 3, dropped_by_rerank_window: null },
      retrieval: {
        retrieval_id: 'r1',
        path: 'pipeline_kb',
        call_id: null,
        round: null,
        tool_name: null,
        query_preview: '重排窗口为什么没有包含目标片段？',
        status: 'done',
        reason: null
      },
      target: { chunk_key: TARGET, document_id: DOC_UUID, chunk_index: 3 },
      stage_observations: [
        { stage: 'dense_recall', stage_key: 'q0_dense', observed: true, target_present: true, status: 'done', reason: null, candidate_count: 5, truncated: false, rank: 4, score_type: 'dense' },
        { stage: 'sparse_recall', stage_key: 'q0_sparse', observed: true, target_present: true, status: 'done', reason: null, candidate_count: 5, truncated: false, rank: 4, score_type: 'sparse' },
        { stage: 'fusion', stage_key: 'q0_fusion', observed: true, target_present: true, status: 'done', reason: null, candidate_count: 5, truncated: false, rank: 4, score_type: 'rrf' }
      ],
      observed: ['q0_dense', 'q0_sparse', 'q0_fusion'],
      unobserved: [],
      available_retrievals: [],
      ingestion: { provenance_status: 'known', document_version: 1, status: 'completed', parse_status: 'parsed', chunk_status: 'completed', vector_write_status: 'written', truncated: false }
    }
  }
}

function mountPanel(overrides: Record<string, unknown> = {}) {
  return mount(TraceDiagnosisPanel, {
    props: {
      traceId: 'trace-t16',
      calls: makeCalls(),
      activeCallKey: 'call-r1',
      hasEvidence: true,
      ...overrides
    }
  })
}

describe('VIS-7B TraceDiagnosisPanel', () => {
  beforeEach(() => {
    mockedRequest.mockReset()
    setAuthScope('user-test')
  })

  it('T16：后端首次缺失结论置于面板顶部，展示四类元信息、阶段点击与窗口模拟', async () => {
    mockedRequest.mockResolvedValueOnce(t16Response())
    const wrapper = mountPanel()
    await wrapper.get('[data-testid="diagnosis-call-select"]').setValue('call-r1')
    await wrapper.get('[data-testid="diagnosis-target-select"]').setValue(TARGET)
    await wrapper.get('[data-testid="diagnosis-run"]').trigger('click')
    await flushPromises()

    expect(mockedRequest).toHaveBeenCalledWith('trace-t16', {
      retrieval_id: 'r1',
      document_id: DOC_UUID,
      chunk_index: 3
    })
    const conclusion = wrapper.get('[data-testid="diagnosis-conclusion"]')
    expect(conclusion.attributes('data-conclusion')).toBe('first_missing')
    expect(conclusion.attributes('data-evidence-status')).toBe('sufficient')
    expect(wrapper.get('[data-testid="diagnosis-conclusion-headline"]').text()).toBe(
      '首次缺失：重排窗口截断'
    )
    expect(wrapper.get('[data-testid="diagnosis-mode"]').text()).toContain('真实 Trace 记录')
    // VIS-7D：首屏结论卡片直接给出失败原因、目标融合排名、目标排名与实际窗口
    const focus = wrapper.get('[data-testid="diagnosis-focus-summary"]')
    expect(focus.get('[data-testid="diagnosis-focus-reason"]').text()).toContain('重排窗口截断')
    expect(focus.get('[data-testid="diagnosis-focus-fusion-rank"]').text()).toContain('第 4 名')
    expect(focus.get('[data-testid="diagnosis-focus-target-rank"]').text()).toContain('第 4 名')
    expect(focus.get('[data-testid="diagnosis-focus-window"]').text()).toContain('3')
    // 长 UUID 默认紧凑展示，展开区保留完整技术字段
    expect(wrapper.get('[data-testid="diagnosis-target-compact"]').text()).toBe('11111111…5555#3')
    expect(wrapper.get('[data-testid="diagnosis-target-details"]').text()).toContain(TARGET)
    expect(wrapper.get('[data-testid="diagnosis-target-details"]').text()).toContain(DOC_UUID)
    expect(wrapper.get('[data-testid="diagnosis-target-details"]').attributes('open')).toBeUndefined()
    expect(wrapper.get('[data-testid="diagnosis-call-details"]').text()).toContain('r1')
    expect(wrapper.get('[data-testid="diagnosis-call-details"]').text()).toContain('pipeline_kb')
    expect(wrapper.get('[data-testid="diagnosis-trace-details"]').text()).toContain('trace-t16')
    expect(wrapper.get('[data-testid="diagnosis-target"]').text()).toContain(TARGET)
    expect(wrapper.get('[data-testid="diagnosis-call-identity"]').text()).toContain('r1')
    expect(wrapper.get('[data-testid="diagnosis-call-identity"]').text()).toContain('pipeline_kb')
    expect(wrapper.get('[data-testid="diagnosis-provenance"]').text()).toContain('v1')
    expect(wrapper.get('[data-testid="diagnosis-provenance"]').text()).toContain('Trace 时点已成立版本')
    expect(wrapper.get('[data-testid="diagnosis-completeness"]').text()).toContain('证据充分')
    expect(wrapper.get('[data-testid="diagnosis-elimination"]').text()).toContain('target_rank')
    expect(wrapper.findAll('[data-testid^="diagnosis-stage-q0_"]')).toHaveLength(3)
    expect(wrapper.get('[data-testid="diagnosis-stage-q0_dense"]').text()).toContain('第 4 名')
    expect(wrapper.get('[data-testid="diagnosis-stage-q0_fusion"]').text()).toContain('持平（4）')

    // 点击阶段：通知父组件选中对应证据阶段
    await wrapper.get('[data-testid="diagnosis-stage-q0_fusion"]').trigger('click')
    expect(wrapper.emitted('focus-stage')?.[0]).toEqual([
      { retrievalId: 'r1', callId: null, stageKey: 'q0_fusion' }
    ])

    // T16 窗口模拟：默认 3 不合资格；改为 5 仅展示资格变化，不再次请求后端
    const simulation = wrapper.get('[data-testid="diagnosis-simulation"]')
    expect(simulation.text()).toContain('假设模拟')
    expect(wrapper.get('[data-testid="diagnosis-simulation-result"]').attributes('data-eligible')).toBe('false')
    await wrapper.get('[data-testid="diagnosis-simulation-input"]').setValue('5')
    expect(wrapper.get('[data-testid="diagnosis-simulation-result"]').attributes('data-eligible')).toBe('true')
    expect(wrapper.get('[data-testid="diagnosis-simulation-result"]').text()).toContain('进入重排资格范围')
    expect(wrapper.get('[data-testid="diagnosis-simulation-result"]').text()).not.toContain('答案改善')
    expect(wrapper.get('[data-testid="diagnosis-simulation-caveat"]').text()).toContain(
      '不修改实际配置或 Trace'
    )
    expect(mockedRequest).toHaveBeenCalledTimes(1)
  })

  it('多调用未选择：展示 unknown 歧义与后端可用调用，可点选调用身份', async () => {
    const calls = makeCalls()
    const second = JSON.parse(JSON.stringify(calls[0])) as EvidenceCallView
    second.key = 'call-r2'
    second.retrievalId = 'r2'
    second.retrievalIdText = 'r2'
    second.pathCode = 'agent_kb_search'
    second.pathLabel = 'Agent 知识库检索'
    second.stages[0].candidates = [
      { ...second.stages[0].candidates[0], candidateId: `${DOC_UUID}#9`, shortIdentity: '…55555555#9', chunkIndexText: '9', key: 'c2' }
    ]
    mockedRequest.mockResolvedValueOnce({
      ...t16Response(),
      provenance: {
        document_id: DOC_UUID,
        document_version: null,
        version_basis: 'retrieval_call_unresolved',
        provenance_status: 'unknown',
        latest_version: 2,
        available_versions: [1, 2],
        reason: 'ambiguous_retrieval_call'
      },
      diagnosis: {
        ...t16Response().diagnosis,
        conclusion: 'unknown',
        first_missing: null,
        reason: 'ambiguous_retrieval_call',
        evidence_status: 'insufficient',
        detail: null,
        retrieval: null,
        stage_observations: [],
        available_retrievals: [
          { retrieval_id: 'r1', path: 'pipeline_kb' },
          { retrieval_id: 'r2', path: 'agent_kb_search' }
        ]
      }
    })
    const wrapper = mountPanel({ calls: [calls[0], second] })
    await wrapper.get('[data-testid="diagnosis-run"]').trigger('click')
    await flushPromises()
    expect(mockedRequest).toHaveBeenCalledWith('trace-t16', {
      document_id: DOC_UUID,
      chunk_index: 3
    })
    expect(wrapper.get('[data-testid="diagnosis-conclusion"]').attributes('data-conclusion')).toBe('unknown')
    expect(wrapper.get('[data-testid="diagnosis-conclusion-headline"]').text()).toBe(
      '无法确定根因（unknown）'
    )
    expect(wrapper.get('[data-testid="diagnosis-conclusion-subline"]').text()).toContain('多调用未指定')
    expect(wrapper.get('[data-testid="diagnosis-provenance"]').text()).toContain('未绑定历史版本')
    expect(wrapper.get('[data-testid="diagnosis-provenance"]').text()).toContain('检索调用未唯一解析')
    expect(wrapper.get('[data-testid="diagnosis-stage-flow"]').text()).toContain('后端未返回阶段观测记录')
    const buttons = wrapper.findAll('[data-testid="diagnosis-available-retrieval"]')
    expect(buttons).toHaveLength(2)
    await buttons[1].trigger('click')
    expect((wrapper.get('[data-testid="diagnosis-call-select"]').element as HTMLSelectElement).value).toBe(
      'call-r2'
    )
  })

  it('partial 证据不完整与历史无证据记录的手动目标请求', async () => {
    mockedRequest.mockResolvedValueOnce({
      ...t16Response(),
      diagnosis: {
        ...t16Response().diagnosis,
        evidence_status: 'partial',
        unobserved: ['q0_rerank']
      }
    })
    const partialWrapper = mountPanel()
    await partialWrapper.get('[data-testid="diagnosis-run"]').trigger('click')
    await flushPromises()
    expect(partialWrapper.get('[data-testid="diagnosis-conclusion"]').attributes('data-evidence-status')).toBe('partial')
    expect(partialWrapper.text()).toContain('证据不完整（partial）')
    expect(partialWrapper.get('[data-testid="diagnosis-completeness"]').text()).toContain('q0_rerank')

    mockedRequest.mockReset()
    mockedRequest.mockResolvedValueOnce({
      api_version: 1,
      mode: 'recorded_trace',
      is_simulation: false,
      trace_id: 'trace-old',
      trace_created_at: '2026-12-20T00:00:00+00:00',
      provenance: null,
      diagnosis: {
        schema_version: 1,
        conclusion: 'unknown',
        first_missing: null,
        reason: 'no_retrieval_records',
        evidence_status: 'insufficient',
        detail: null,
        retrieval: null,
        target: { document_id: 'doc-old' },
        stage_observations: [],
        observed: [],
        unobserved: ['retrieval_evidence'],
        available_retrievals: []
      }
    })
    const oldWrapper = mountPanel({ traceId: 'trace-old', calls: [], hasEvidence: false })
    expect(oldWrapper.get('[data-testid="diagnosis-manual-target"]').text()).toContain('历史记录')
    await oldWrapper.get('[data-testid="diagnosis-run"]').trigger('click')
    expect(oldWrapper.get('[data-testid="diagnosis-form-error"]').text()).toContain('请选择检索目标')
    expect(mockedRequest).not.toHaveBeenCalled()
    await oldWrapper.get('[data-testid="diagnosis-document-id"]').setValue('doc-old')
    await oldWrapper.get('[data-testid="diagnosis-chunk-key"]').setValue('doc-old#0')
    await oldWrapper.get('[data-testid="diagnosis-run"]').trigger('click')
    await flushPromises()
    expect(mockedRequest).toHaveBeenCalledWith('trace-old', {
      document_id: 'doc-old',
      chunk_key: 'doc-old#0'
    })
    expect(oldWrapper.get('[data-testid="diagnosis-conclusion"]').attributes('data-conclusion')).toBe('unknown')
    expect(oldWrapper.get('[data-testid="diagnosis-completeness"]').text()).toContain('证据不足')
    expect(oldWrapper.get('[data-testid="diagnosis-stage-flow"]').text()).toContain('后端未返回阶段观测记录')
  })

  it('HTTP 409：展示服务端冲突详情且不展示任何历史归因结论', async () => {
    mockedRequest.mockRejectedValueOnce({
      response: {
        status: 409,
        data: {
          detail: {
            code: 'document_version_not_established_at_trace_time',
            reason: 'completed_after_trace',
            message: '显式指定的文档版本在 Trace 发生时尚未完成/成立',
            requested_version: 2,
            trace_created_at: '2026-12-26T01:30:00Z',
            run_created_at: '2026-12-26T01:25:00Z',
            run_completed_at: '2026-12-27T01:00:00Z',
            run_status: 'failed'
          }
        }
      }
    })
    const wrapper = mountPanel()
    await wrapper.get('[data-testid="diagnosis-version-input"]').setValue('2')
    await wrapper.get('[data-testid="diagnosis-run"]').trigger('click')
    await flushPromises()
    expect(mockedRequest).toHaveBeenCalledWith('trace-t16', {
      document_id: DOC_UUID,
      chunk_index: 3,
      document_version: 2
    })
    const conflict = wrapper.get('[data-testid="diagnosis-conflict"]')
    expect(conflict.text()).toContain('HTTP 409')
    expect(conflict.text()).toContain('document_version_not_established_at_trace_time')
    expect(conflict.text()).toContain('completed_after_trace')
    expect(conflict.text()).toContain('v2')
    expect(conflict.text()).toContain('未执行历史归因')
    expect(wrapper.find('[data-testid="diagnosis-conclusion"]').exists()).toBe(false)

    // 清空版本后可正常重新诊断
    mockedRequest.mockResolvedValueOnce(t16Response())
    await wrapper.get('[data-testid="diagnosis-version-input"]').setValue('')
    await wrapper.get('[data-testid="diagnosis-run"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="diagnosis-conflict"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="diagnosis-conclusion"]').attributes('data-conclusion')).toBe(
      'first_missing'
    )
  })

  it('迟到响应与身份切换：切换 Trace 或退出后丢弃旧诊断结果', async () => {
    let resolvePending: (value: TraceDiagnosisResponse) => void = () => {}
    mockedRequest.mockImplementationOnce(
      () => new Promise<TraceDiagnosisResponse>((resolve) => { resolvePending = resolve })
    )
    const wrapper = mountPanel()
    await wrapper.get('[data-testid="diagnosis-run"]').trigger('click')
    expect(wrapper.find('[data-testid="diagnosis-loading"]').exists()).toBe(true)
    await wrapper.setProps({ traceId: 'trace-other' })
    resolvePending(t16Response())
    await flushPromises()
    expect(wrapper.find('[data-testid="diagnosis-conclusion"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="diagnosis-error"]').exists()).toBe(false)

    // 身份切换：作用域变化后旧响应丢弃
    let resolveAuthPending: (value: TraceDiagnosisResponse) => void = () => {}
    mockedRequest.mockImplementationOnce(
      () => new Promise<TraceDiagnosisResponse>((resolve) => { resolveAuthPending = resolve })
    )
    await wrapper.get('[data-testid="diagnosis-run"]').trigger('click')
    setAuthScope('user-other')
    resolveAuthPending(t16Response())
    await flushPromises()
    expect(wrapper.find('[data-testid="diagnosis-conclusion"]').exists()).toBe(false)
  })

  it('VIS-7Ba：结果返回后切换调用/目标/版本立即失效旧诊断与模拟状态，A→B→A 不复活', async () => {
    const calls = makeCalls()
    const second = JSON.parse(JSON.stringify(calls[0])) as EvidenceCallView
    second.key = 'call-r2'
    second.retrievalId = 'r2'
    second.retrievalIdText = 'r2'
    second.pathCode = 'agent_kb_search'
    second.pathLabel = 'Agent 知识库检索'
    const secondCandidate = {
      ...second.stages[0].candidates[0],
      key: 'c2',
      candidateId: `${DOC_UUID}#9`,
      shortIdentity: '…55555555#9',
      chunkIndexText: '9',
      rank: '7'
    }
    second.stages[0].candidates = [secondCandidate]
    calls[0].stages[0].candidates.push({ ...secondCandidate, key: 'c3' })
    mockedRequest.mockResolvedValueOnce(t16Response())
    const wrapper = mountPanel({ calls: [calls[0], second] })
    await wrapper.get('[data-testid="diagnosis-run"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="diagnosis-conclusion"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="diagnosis-simulation"]').exists()).toBe(true)

    // 结果返回后切换调用：立即清空结论与模拟，切回 A 也不复活
    await wrapper.get('[data-testid="diagnosis-call-select"]').setValue('call-r2')
    expect(wrapper.find('[data-testid="diagnosis-conclusion"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="diagnosis-simulation"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="diagnosis-panel"]').attributes('data-invalidation-reason')).toBe(
      'identity-changed'
    )
    await wrapper.get('[data-testid="diagnosis-call-select"]').setValue('call-r1')
    expect(wrapper.find('[data-testid="diagnosis-conclusion"]').exists()).toBe(false)

    // 重新诊断后切换版本：立即失效
    mockedRequest.mockResolvedValueOnce(t16Response())
    await wrapper.get('[data-testid="diagnosis-run"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="diagnosis-conclusion"]').exists()).toBe(true)
    await wrapper.get('[data-testid="diagnosis-version-input"]').setValue('2')
    expect(wrapper.find('[data-testid="diagnosis-conclusion"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="diagnosis-simulation"]').exists()).toBe(false)

    // 重新诊断后切换目标：立即失效
    await wrapper.get('[data-testid="diagnosis-version-input"]').setValue('')
    mockedRequest.mockResolvedValueOnce(t16Response())
    await wrapper.get('[data-testid="diagnosis-run"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="diagnosis-conclusion"]').exists()).toBe(true)
    const targetSelect = wrapper.get('[data-testid="diagnosis-target-select"]')
    const optionValues = targetSelect.findAll('option').map((option) => option.attributes('value'))
    expect(optionValues.length).toBeGreaterThan(1)
    const currentTarget = (targetSelect.element as HTMLSelectElement).value
    const otherTarget = optionValues.find((value) => value && value !== currentTarget)
    expect(otherTarget).toBeTruthy()
    await targetSelect.setValue(otherTarget as string)
    expect(wrapper.find('[data-testid="diagnosis-conclusion"]').exists()).toBe(false)
  })

  it('VIS-7Ba：请求中切换调用/目标/版本，迟到结果不得覆盖当前选择（含 A→B→A）', async () => {
    const calls = makeCalls()
    const second = JSON.parse(JSON.stringify(calls[0])) as EvidenceCallView
    second.key = 'call-r2'
    second.retrievalId = 'r2'
    second.retrievalIdText = 'r2'
    second.pathCode = 'agent_kb_search'
    second.pathLabel = 'Agent 知识库检索'
    const secondCandidate = {
      ...second.stages[0].candidates[0],
      key: 'c2',
      candidateId: `${DOC_UUID}#9`,
      shortIdentity: '…55555555#9',
      chunkIndexText: '9',
      rank: '7'
    }
    second.stages[0].candidates = [secondCandidate]
    let resolvePending: (value: TraceDiagnosisResponse) => void = () => {}
    mockedRequest.mockImplementationOnce(
      () => new Promise<TraceDiagnosisResponse>((resolve) => { resolvePending = resolve })
    )
    const wrapper = mountPanel({ calls: [calls[0], second] })
    await wrapper.get('[data-testid="diagnosis-run"]').trigger('click')
    expect(wrapper.find('[data-testid="diagnosis-loading"]').exists()).toBe(true)
    await wrapper.get('[data-testid="diagnosis-call-select"]').setValue('call-r2')
    await wrapper.get('[data-testid="diagnosis-call-select"]').setValue('call-r1')
    resolvePending(t16Response())
    await flushPromises()
    expect(wrapper.find('[data-testid="diagnosis-conclusion"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="diagnosis-error"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="diagnosis-loading"]').exists()).toBe(false)

    // 请求中切换目标（r1 下两个候选）
    const twoCandidateCalls = JSON.parse(JSON.stringify(calls)) as EvidenceCallView[]
    twoCandidateCalls[0].stages[0].candidates.push({
      ...twoCandidateCalls[0].stages[0].candidates[0],
      key: 'c3',
      candidateId: `${DOC_UUID}#9`,
      shortIdentity: '…55555555#9',
      chunkIndexText: '9',
      rank: '7'
    })
    let resolveTargetPending: (value: TraceDiagnosisResponse) => void = () => {}
    mockedRequest.mockImplementationOnce(
      () => new Promise<TraceDiagnosisResponse>((resolve) => { resolveTargetPending = resolve })
    )
    const targetWrapper = mountPanel({ calls: twoCandidateCalls })
    await targetWrapper.get('[data-testid="diagnosis-run"]').trigger('click')
    const targetSelect = targetWrapper.get('[data-testid="diagnosis-target-select"]')
    const values = targetSelect.findAll('option').map((option) => option.attributes('value'))
    await targetSelect.setValue(values[1])
    resolveTargetPending(t16Response())
    await flushPromises()
    expect(targetWrapper.find('[data-testid="diagnosis-conclusion"]').exists()).toBe(false)

    // 请求中切换版本
    let resolveVersionPending: (value: TraceDiagnosisResponse) => void = () => {}
    mockedRequest.mockImplementationOnce(
      () => new Promise<TraceDiagnosisResponse>((resolve) => { resolveVersionPending = resolve })
    )
    const versionWrapper = mountPanel()
    await versionWrapper.get('[data-testid="diagnosis-run"]').trigger('click')
    await versionWrapper.get('[data-testid="diagnosis-version-input"]').setValue('2')
    resolveVersionPending(t16Response())
    await flushPromises()
    expect(versionWrapper.find('[data-testid="diagnosis-conclusion"]').exists()).toBe(false)
  })

  it('VIS-7Ba：候选标签标明排名所属阶段，同时提供手动未召回目标入口', async () => {
    mockedRequest.mockResolvedValueOnce(t16Response())
    const wrapper = mountPanel()
    const targetSelect = wrapper.get('[data-testid="diagnosis-target-select"]')
    const optionText = targetSelect.find('option').text()
    expect(optionText).toContain('融合')
    expect(optionText).toContain('排名第 4')
    expect(optionText).toContain('r1')
    // 即使已有候选，也可切换为手动目标输入未召回目标
    await wrapper.get('[data-testid="diagnosis-target-mode"]').setValue('manual')
    expect(wrapper.find('[data-testid="diagnosis-target-select"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="diagnosis-manual-target"]').exists()).toBe(true)
    await wrapper.get('[data-testid="diagnosis-document-id"]').setValue('unrecalled-doc')
    await wrapper.get('[data-testid="diagnosis-chunk-key"]').setValue('unrecalled-doc#7')
    await wrapper.get('[data-testid="diagnosis-run"]').trigger('click')
    await flushPromises()
    expect(mockedRequest).toHaveBeenCalledWith('trace-t16', {
      document_id: 'unrecalled-doc',
      chunk_key: 'unrecalled-doc#7'
    })
    expect(wrapper.find('[data-testid="diagnosis-conclusion"]').exists()).toBe(true)
  })

  it('VIS-7Ba：跨账号切换立即清空已展示诊断，并区分原始记录/历史回放/后端诊断', async () => {
    mockedRequest.mockResolvedValueOnce(t16Response())
    const wrapper = mountPanel()
    await wrapper.get('[data-testid="diagnosis-run"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="diagnosis-conclusion"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="diagnosis-source-kind"]').text()).toBe('原始记录')
    expect(wrapper.get('[data-testid="diagnosis-backend-source"]').text()).toContain('后端只读诊断')
    setAuthScope('user-other')
    await flushPromises()
    expect(wrapper.find('[data-testid="diagnosis-conclusion"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="diagnosis-panel"]').attributes('data-invalidation-reason')).toBe(
      'auth-scope-changed'
    )

    mockedRequest.mockResolvedValueOnce({ ...t16Response(), mode: 'historical_replay' })
    await wrapper.get('[data-testid="diagnosis-run"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="diagnosis-source-kind"]').text()).toBe('历史回放')
    expect(wrapper.get('[data-testid="diagnosis-mode"]').text()).toContain('历史回放')
  })

  it('M3-04a：手动目标可附带目标事实与版本，请求体按契约固定切片与事实', async () => {
    mockedRequest.mockResolvedValueOnce(t16Response())
    const wrapper = mountPanel()
    await wrapper.get('[data-testid="diagnosis-target-mode"]').setValue('manual')
    await wrapper.get('[data-testid="diagnosis-document-id"]').setValue(DOC_UUID)
    await wrapper.get('[data-testid="diagnosis-chunk-index"]').setValue('1')
    await wrapper.get('[data-testid="diagnosis-fact-input"]').setValue('用一周真实随笔完成一篇本人愿意保留的文章')
    await wrapper.get('[data-testid="diagnosis-version-input"]').setValue('1')
    await wrapper.get('[data-testid="diagnosis-run"]').trigger('click')
    await flushPromises()
    expect(mockedRequest).toHaveBeenCalledWith('trace-t16', {
      document_id: DOC_UUID,
      chunk_index: 1,
      fact: '用一周真实随笔完成一篇本人愿意保留的文章',
      document_version: 1
    })
  })

  it('HTTP 500 错误只展示失败态，不展示本地推断结论', async () => {
    mockedRequest.mockRejectedValueOnce({ response: { status: 500, data: { detail: 'boom' } } })
    const wrapper = mountPanel()
    await wrapper.get('[data-testid="diagnosis-run"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="diagnosis-error"]').text()).toContain('HTTP 500')
    expect(wrapper.find('[data-testid="diagnosis-conclusion"]').exists()).toBe(false)
  })
})
