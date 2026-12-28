/**
 * VIS-7B 诊断展示辅助单测：只验证标签/格式化/假设模拟，不包含本地归因。
 */
import { describe, expect, it } from 'vitest'
import type { DiagnosisResult, TraceDiagnosisResponse } from '@/queries/diagnosis'
import {
  NOT_RECORDED,
  buildConclusionView,
  buildEliminationView,
  buildEvidenceCompletenessView,
  buildFocusSummary,
  buildProvenanceView,
  buildRetrievalIdentityView,
  buildStageFlowRows,
  buildTargetView,
  compactIdentity,
  responseModeView,
  simulateRerankWindow,
} from '@/utils/diagnosisView'

const DOC_UUID = '11111111-2222-4333-8444-555555555555'

function t16Diagnosis(overrides: Partial<DiagnosisResult> = {}): DiagnosisResult {
  return {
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
      reason: null,
    },
    target: { chunk_key: `${DOC_UUID}#3`, document_id: DOC_UUID, chunk_index: 3 },
    stage_observations: [
      {
        stage: 'dense_recall',
        stage_key: 'q0_dense',
        observed: true,
        target_present: true,
        status: 'done',
        reason: null,
        candidate_count: 5,
        truncated: false,
        rank: 4,
        score_type: 'dense',
      },
      {
        stage: 'sparse_recall',
        stage_key: 'q0_sparse',
        observed: true,
        target_present: true,
        status: 'done',
        reason: null,
        candidate_count: 5,
        truncated: false,
        rank: 4,
        score_type: 'sparse',
      },
      {
        stage: 'fusion',
        stage_key: 'q0_fusion',
        observed: true,
        target_present: true,
        status: 'done',
        reason: null,
        candidate_count: 5,
        truncated: false,
        rank: 4,
        score_type: 'rrf',
      },
    ],
    observed: ['q0_dense', 'q0_sparse', 'q0_fusion'],
    unobserved: [],
    available_retrievals: [],
    ingestion: {
      provenance_status: 'known',
      document_version: 1,
      status: 'completed',
      parse_status: 'parsed',
      chunk_status: 'completed',
      vector_write_status: 'written',
      truncated: false,
    },
    ...overrides,
  }
}

describe('VIS-7B diagnosisView 展示层', () => {
  it('首次缺失结论直接消费后端字段并格式化 detail', () => {
    const view = buildConclusionView(t16Diagnosis())
    expect(view.conclusionCode).toBe('first_missing')
    expect(view.headline).toBe('首次缺失：重排窗口截断')
    expect(view.subline).toContain('目标排名在重排窗口之外')
    expect(view.evidenceStatusLabel).toBe('证据充分')
    expect(view.detailEntries).toEqual([
      { key: 'target_rank', value: '4' },
      { key: 'rerank_window', value: '3' },
      { key: 'dropped_by_rerank_window', value: NOT_RECORDED },
    ])
    const elimination = buildEliminationView(t16Diagnosis())
    expect(elimination.hasElimination).toBe(true)
    expect(elimination.title).toContain('rerank_window_truncation')
    expect(elimination.detailEntries).toHaveLength(3)
  })

  it('unknown / partial / 多调用歧义只展示后端原因，不补推根因', () => {
    const unknown = buildConclusionView(
      t16Diagnosis({
        conclusion: 'unknown',
        first_missing: null,
        reason: 'ambiguous_retrieval_call',
        evidence_status: 'insufficient',
        detail: null,
        retrieval: null,
        available_retrievals: [
          { retrieval_id: 'r1', path: 'pipeline_kb' },
          { retrieval_id: 'r2', path: 'agent_kb_search' },
        ],
      })
    )
    expect(unknown.isUnknown).toBe(true)
    expect(unknown.headline).toBe('无法确定根因（unknown）')
    expect(unknown.subline).toContain('多调用未指定')
    expect(unknown.subline).toContain('证据不足')
    expect(unknown.detailEntries).toEqual([])
    expect(buildEliminationView(t16Diagnosis({
      conclusion: 'unknown',
      first_missing: null,
      reason: 'ambiguous_retrieval_call',
      evidence_status: 'insufficient',
      detail: null,
    })).title).toBe('后端未给出首次缺失结论（unknown）')

    const partial = buildConclusionView(
      t16Diagnosis({ evidence_status: 'partial', unobserved: ['rerank'] })
    )
    expect(partial.isPartial).toBe(true)
    expect(partial.subline).toContain('证据不完整（partial）')
  })

  it('阶段流程与排名变化只基于后端 stage_observations', () => {
    const rows = buildStageFlowRows(
      t16Diagnosis({
        stage_observations: [
          { stage: 'dense_recall', stage_key: 'q0_dense', rank: 4, score_type: 'dense', observed: true, target_present: true, status: 'done', candidate_count: 5 },
          { stage: 'sparse_recall', stage_key: 'q0_sparse', rank: 4, score_type: 'sparse', observed: true, target_present: true, status: 'done', candidate_count: 5 },
          { stage: 'fusion', stage_key: 'q0_fusion', rank: 2, score_type: 'rrf', observed: true, target_present: true, status: 'done', candidate_count: 5, truncated: true },
          { stage: 'rerank', stage_key: 'q0_rerank', rank: 6, score_type: 'rerank', observed: true, target_present: false, status: 'done', reason: 'rerank_window_truncation', candidate_count: 3 },
          { stage: 'unknown_stage', stage_key: 'q0_custom', rank: null, observed: false, status: 'skipped', reason: null },
        ],
      })
    )
    expect(rows).toHaveLength(5)
    expect(rows[0]).toMatchObject({ stageLabel: '稠密召回', rankText: '第 4 名', rankDelta: NOT_RECORDED, rankDeltaKind: 'none' })
    expect(rows[1]).toMatchObject({ rankDeltaKind: 'same', rankDelta: '持平（4）' })
    expect(rows[2]).toMatchObject({ rankDeltaKind: 'up', rankDelta: '上升 2 位（4 → 2）', truncated: true })
    expect(rows[3]).toMatchObject({ rankDeltaKind: 'down', targetPresent: false, reasonCode: 'rerank_window_truncation' })
    expect(rows[4]).toMatchObject({ stageCode: 'unknown_stage', rank: null, rankText: NOT_RECORDED, observed: false, statusLabel: '跳过' })
  })

  it('检索目标、调用身份、版本绑定与证据完整性展示保留未知/未绑定语义', () => {
    const diagnosis = t16Diagnosis()
    expect(buildTargetView(diagnosis)).toMatchObject({
      present: true,
      chunkKey: `${DOC_UUID}#3`,
      documentId: DOC_UUID,
      chunkIndexText: '3',
    })
    expect(buildRetrievalIdentityView(diagnosis)).toMatchObject({
      present: true,
      retrievalId: 'r1',
      path: 'pipeline_kb',
      queryPreview: '重排窗口为什么没有包含目标片段？',
    })
    expect(buildRetrievalIdentityView(t16Diagnosis({ retrieval: null })).summary).toBe('未唯一解析检索调用')

    const bound = buildProvenanceView({
      document_id: DOC_UUID,
      document_version: 1,
      version_basis: 'at_trace_time',
      provenance_status: 'known',
      latest_version: 1,
      available_versions: [1],
      reason: null,
    })
    expect(bound).toMatchObject({ bound: true, versionText: 'v1', versionBasisLabel: 'Trace 时点已成立版本', provenanceStatusLabel: '已知' })

    const unresolved = buildProvenanceView({
      document_id: DOC_UUID,
      document_version: null,
      version_basis: 'retrieval_call_unresolved',
      provenance_status: 'unknown',
      latest_version: 2,
      available_versions: [1, 2],
      reason: 'ambiguous_retrieval_call',
    })
    expect(unresolved.bound).toBe(false)
    expect(unresolved.versionText).toBe('未绑定历史版本')
    expect(unresolved.versionBasisLabel).toBe('检索调用未唯一解析，不绑定版本')
    expect(unresolved.reasonLabel).toContain('多调用未指定')
    expect(unresolved.availableVersionsText).toBe('v1、v2')

    expect(buildProvenanceView(null).present).toBe(false)
    const completeness = buildEvidenceCompletenessView(t16Diagnosis({ evidence_status: 'partial', unobserved: ['q0_rerank'] }))
    expect(completeness.statusLabel).toBe('证据不完整（partial）')
    expect(completeness.unobservedText).toBe('q0_rerank')
    expect(completeness.ingestionStatusText).toContain('已知')
    expect(completeness.ingestionDetailText).toContain('版本 v1')
    expect(completeness.note).toContain('不推断')
  })

  it('首屏聚焦摘要直接读取后端失败原因、融合排名、目标排名与实际窗口，缺失保持未记录', () => {
    const focus = buildFocusSummary(t16Diagnosis())
    expect(focus.failureCode).toBe('rerank_window_truncation')
    expect(focus.failureReason).toContain('重排窗口截断')
    expect(focus.failureReason).toContain('rerank_window_truncation')
    expect(focus.fusionRank).toBe(4)
    expect(focus.fusionRankText).toBe('第 4 名')
    expect(focus.targetRank).toBe(4)
    expect(focus.targetRankText).toBe('第 4 名')
    expect(focus.window).toBe(3)
    expect(focus.windowText).toBe('3')

    const unknown = buildFocusSummary(
      t16Diagnosis({
        conclusion: 'unknown',
        first_missing: null,
        reason: 'ambiguous_retrieval_call',
        detail: null,
        stage_observations: [],
      })
    )
    expect(unknown.failureReason).toContain('多调用未指定')
    expect(unknown.fusionRankText).toBe(NOT_RECORDED)
    expect(unknown.targetRankText).toBe(NOT_RECORDED)
    expect(unknown.windowText).toBe(NOT_RECORDED)
  })

  it('长身份默认紧凑展示，短值与完整值保留', () => {
    expect(compactIdentity(DOC_UUID, 8, 4)).toBe('11111111…5555')
    expect(compactIdentity(`${DOC_UUID}#3`, 8, 6)).toBe('11111111…5555#3')
    expect(compactIdentity('r1')).toBe('r1')
    expect(compactIdentity('')).toBe(NOT_RECORDED)
  })

  it('T16 窗口模拟：只改变假设资格展示，不修改配置/Trace，不宣称答案改善', () => {
    const diagnosis = Object.freeze(t16Diagnosis())
    const snapshot = JSON.stringify(diagnosis)
    const at3 = simulateRerankWindow(diagnosis, 3)
    expect(at3).toMatchObject({ supported: true, targetRank: 4, originalWindow: 3, simulatedWindow: 3, eligible: false })
    expect(at3.summary).toContain('仍在窗口外')
    expect(at3.caveat).toContain('不修改实际配置或 Trace')
    expect(at3.caveat).toContain('不代表答案改善')

    const at5 = simulateRerankWindow(diagnosis, 5)
    expect(at5).toMatchObject({ supported: true, simulatedWindow: 5, eligible: true })
    expect(at5.summary).toContain('进入重排资格范围')
    expect(at5.summary).toContain('仅资格变化')
    expect(at5.summary).not.toContain('答案改善')

    // 空输入回退后端实际窗口；非法输入不越界
    expect(simulateRerankWindow(diagnosis, null)).toMatchObject({ simulatedWindow: 3, eligible: false })
    expect(simulateRerankWindow(diagnosis, 0)).toMatchObject({ simulatedWindow: 3, eligible: false })
    // 纯函数，不修改输入
    expect(JSON.stringify(diagnosis)).toBe(snapshot)

    // 非窗口截断 / 缺少 detail 时不提供模拟，避免前端补推
    const unsupported = simulateRerankWindow(
      t16Diagnosis({ conclusion: 'unknown', first_missing: null, reason: 'ambiguous_retrieval_call', detail: null }),
      5
    )
    expect(unsupported.supported).toBe(false)
    expect(unsupported.reason).toContain('无法进行窗口假设模拟')
  })

  it('响应模式区分真实 Trace 与模拟', () => {
    const base: TraceDiagnosisResponse = {
      api_version: 1,
      mode: 'recorded_trace',
      is_simulation: false,
      trace_id: 'trace-t16',
      diagnosis: t16Diagnosis(),
    }
    expect(responseModeView(base)).toMatchObject({
      isSimulation: false,
      isHistoricalReplay: false,
      sourceKind: 'raw_trace',
      sourceLabel: '原始记录',
      backendLabel: '后端只读诊断'
    })
    expect(responseModeView(base).label).toContain('真实 Trace 记录')
    const replay = responseModeView({ ...base, mode: 'historical_replay' })
    expect(replay).toMatchObject({
      isSimulation: false,
      isHistoricalReplay: true,
      sourceKind: 'historical_replay',
      sourceLabel: '历史回放'
    })
    expect(replay.label).toContain('历史回放')
    const simulation = responseModeView({ ...base, mode: 'window_simulation', is_simulation: true })
    expect(simulation).toMatchObject({ sourceKind: 'simulation', sourceLabel: '假设模拟' })
    expect(simulation.label).toContain('非真实 Trace')
  })
})

describe('M3-04a 纠偏：RRF Top-K 与真实重排窗口区分', () => {
  it('关闭重排的 RRF Top-K 截断不提供重排窗口模拟', () => {
    const diagnosis = {
      conclusion: 'first_missing',
      first_missing: 'top_k_truncation',
      reason: 'rrf_top_k_truncation',
      evidence_status: 'sufficient',
      detail: {
        target_rank: 4,
        rrf_top_k: 3,
        dropped_by_rrf_top_k: 1,
        selection: 'rrf_top_k',
        rerank_applied: false,
      },
    } as unknown as Parameters<typeof simulateRerankWindow>[0]
    const sim = simulateRerankWindow(diagnosis, 5)
    expect(sim.supported).toBe(false)
    expect(sim.reason).toContain('RRF Top-K')
    expect(sim.reason).not.toContain('重排窗口假设模拟（通过）')
    expect(sim.eligible).toBeNull()
    expect(sim.summary).toBe('')
    expect(sim.caveat).toContain('RRF Top-K=3')
    const focus = buildFocusSummary(diagnosis)
    expect(focus.failureCode).toBe('top_k_truncation')
    expect(focus.failureReason).toContain('Top-K 截断')
    expect(focus.failureReason).toContain('RRF')
  })

  it('真实重排窗口截断仍支持窗口资格模拟', () => {
    const diagnosis = {
      conclusion: 'first_missing',
      first_missing: 'rerank_window_truncation',
      reason: 'rerank_window_truncation',
      evidence_status: 'sufficient',
      detail: { target_rank: 4, rerank_window: 3, dropped_by_rerank_window: 1 },
    } as unknown as Parameters<typeof simulateRerankWindow>[0]
    const sim = simulateRerankWindow(diagnosis, 5)
    expect(sim.supported).toBe(true)
    expect(sim.eligible).toBe(true)
  })

  it('回答无效/复合事实不可核实等新原因有中文标签而非未知', () => {
    for (const code of [
      'answer_invalid',
      'final_context_evidence_missing',
      'complex_fact_missing_in_answer_unverifiable',
      'complex_fact_not_verbatim_in_target_chunk',
      'rerank_fallback_top_k',
    ]) {
      const view = buildConclusionView({
        conclusion: 'unknown',
        first_missing: null,
        reason: code,
        evidence_status: 'insufficient',
      } as unknown as Parameters<typeof buildConclusionView>[0])
      expect(view.reasonLabel).not.toBe('未知原因（未登记）')
      expect(view.reasonLabel).not.toContain('未登记')
    }
  })
})
