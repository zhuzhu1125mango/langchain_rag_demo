/**
 * VIS-7A 请求级检索证据转换单测。
 *
 * 覆盖：v1/v2 分组与稳定排序、多调用/多查询 stage_key、真实零分 vs 未记录、证据裁剪 vs
 * 检索窗口淘汰、非法/不支持版本降级、未知字段与未知码容错/保留、同标题不同版本不合并、
 * 以及前端 T16 夹具与后端共享夹具（UUID/结构）一致性。
 */
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, it, expect } from 'vitest'
import {
  CALL_PATH_LABELS,
  CONTEXT_KEYS_DISPLAY_LIMIT,
  DISPOSITION_LABELS,
  EVIDENCE_STAGE_LABELS,
  NOT_RECORDED,
  OBSERVATION_DISCLAIMER,
  buildEvidenceConfigEntries,
  classifyEvidenceScore,
  convertRetrievalEvidence,
  describeCode,
  describeEvidenceStageName,
  describeScoreType,
  formatDetailEntries,
  formatEvidenceLatency,
  formatEvidenceScore
} from '@/utils/traceEvidence'
import {
  T16_DOC_UUID,
  T16_RETRIEVAL_EVIDENCE,
  VIS7A_DEGRADED_EVIDENCE,
  VIS7A_MULTI_EVIDENCE,
  VIS7A_V1_EVIDENCE
} from '../../../e2e/visual-fixtures'

const BACKEND_T16_FIXTURE = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  '../../../../backend/tests/fixtures/t16_evidence_v2.json'
)

describe('T16 前后端夹具一致性（UUID 契约）', () => {
  it('前端 T16 证据与后端共享夹具完全一致，目标候选为合法 UUID', () => {
    const backend = JSON.parse(fs.readFileSync(BACKEND_T16_FIXTURE, 'utf-8')) as unknown
    expect(T16_RETRIEVAL_EVIDENCE).toEqual(backend)
    expect(T16_DOC_UUID).toBe('11111111-2222-4333-8444-555555555555')
    const targetCandidateId = `${T16_DOC_UUID}#3`
    const view = convertRetrievalEvidence(T16_RETRIEVAL_EVIDENCE)
    const fusion = view.calls[0]?.stages.find((stage) => stage.nameCode === 'fusion')
    const rerank = view.calls[0]?.stages.find((stage) => stage.nameCode === 'rerank')
    const target = fusion?.candidates.find((candidate) => candidate.candidateId === targetCandidateId)
    expect(target).toBeDefined()
    expect(target?.rank).toBe('4')
    expect(target?.scoreType.label).toBe('RRF 融合分')
    expect(target?.scoreText).toBe('0.028169')
    expect(target?.documentId).toBe(T16_DOC_UUID)
    expect(target?.contentSha256Prefix).toBe(`sha-${T16_DOC_UUID}-3`)
    expect(rerank?.candidates.map((candidate) => candidate.candidateId)).not.toContain(targetCandidateId)
  })
})

describe('convertRetrievalEvidence：T16 v2', () => {
  it('按 retrieval_id 成组、阶段按 order 排序、候选与上下文/配置/回答引用可读', () => {
    const view = convertRetrievalEvidence(T16_RETRIEVAL_EVIDENCE)
    expect(view.kind).toBe('v2')
    expect(view.schemaVersion).toBe(2)
    expect(view.schemaLabel).toBe('v2')
    expect(view.notice).toBeNull()
    expect(view.showCallSelector).toBe(true)
    expect(view.hasCallSelection).toBe(false)
    expect(view.calls).toHaveLength(1)
    expect(view.totalStages).toBe(8)

    const call = view.calls[0]
    expect(call?.retrievalId).toBe('r1')
    expect(call?.registered).toBe(true)
    expect(call?.requestLevel).toBe(false)
    expect(call?.pathLabel).toBe('管线知识库检索')
    expect(call?.statusCode).toBe('done')
    expect(call?.latencyText).toBe('1.41s')
    expect(call?.stageCount).toBe(8)
    expect(call?.permissionCheck?.label).toBe('管线预授权')
    expect(call?.kbScope?.kbCountText).toBe('1')
    expect(call?.kbScope?.kbIdsText).toBe('kb-1')
    expect(call?.kbScope?.ownerScopedText).toBe('仅本人范围')
    expect(call?.stages.map((stage) => stage.nameCode)).toEqual([
      'query_parse',
      'retrieval_plan',
      'dense_recall',
      'sparse_recall',
      'fusion',
      'rerank',
      'top_k_truncation',
      'context'
    ])
    expect(call?.stages.map((stage) => stage.nameLabel)).toEqual([
      '查询解析',
      '检索计划',
      '向量召回',
      '稀疏召回',
      '融合',
      '重排',
      'Top-K 截断',
      '上下文组装'
    ])

    const fusion = call?.stages.find((stage) => stage.nameCode === 'fusion')
    expect(fusion?.candidates).toHaveLength(5)
    const target = fusion?.candidates[3]
    expect(target?.candidateId).toBe(`${T16_DOC_UUID}#3`)
    expect(target?.chunkIdentity).toBe(`${T16_DOC_UUID}#3`)
    expect(target?.shortIdentity).toBe('…55555555#3')
    expect(target?.vectorId).toBe(NOT_RECORDED)
    expect(target?.rank).toBe('4')
    expect(target?.scoreType).toEqual({ code: 'rrf', label: 'RRF 融合分', known: true })
    expect(target?.scoreText).toBe('0.028169')
    expect(target?.scoreKind).toBe('value')
    expect(target?.disposition).toBeNull()
    expect(target?.headingPath).toBe(`${T16_DOC_UUID} > 章节 4`)
    expect(target?.contentChars).toBe('291')
    expect(target?.contentSha256Prefix).toBe(`sha-${T16_DOC_UUID}-3`)

    const rerank = call?.stages.find((stage) => stage.nameCode === 'rerank')
    expect(rerank?.detail).toContainEqual({ key: 'rerank_pairs', value: '3' })
    expect(rerank?.candidates[0]?.disposition).toEqual({
      code: 'in_context',
      label: '已进入上下文',
      known: true
    })
    expect(rerank?.candidates[0]?.scoreSource).toBe('rerank')

    expect(view.context?.statusLabel).toBe('已进入上下文')
    expect(view.context?.countText).toBe('3')
    expect(view.context?.candidateKeys).toEqual(['doc-a#0', 'doc-b#4', 'doc-c#1'])
    expect(view.context?.candidateKeysTruncated).toBe(false)

    const configMap = new Map(view.config.map((entry) => [entry.key, entry]))
    expect(configMap.get('TOP_K')).toEqual({ key: 'TOP_K', value: '3', missing: false })
    expect(configMap.get('KB_HYBRID_RERANK_TOP_K')?.value).toBe('3')
    expect(configMap.get('rerank_window_effective')).toEqual({
      key: 'rerank_window_effective',
      value: NOT_RECORDED,
      missing: true
    })

    expect(view.answerRef?.present).toBe(true)
    expect(view.answerRef?.charsText).toBe('186')
    expect(view.answerRef?.sha256Prefix).toBe('4f2a9c1b7d0e8a63')
    expect(view.answerRef?.completed).toBe('已完成')
    expect(view.trimmed).toBe(false)
    expect(view.trimmedNotice).toBeNull()
    expect(view.evidenceBytesText).toBe('5120 字节')
    expect(view.issues).toEqual([])
  })

  it('证据说明文案明确仅观测事实、不做归因', () => {
    expect(OBSERVATION_DISCLAIMER).toContain('仅展示请求观测事实')
    expect(OBSERVATION_DISCLAIMER).toContain('不做根因归因')
    expect(OBSERVATION_DISCLAIMER).toContain('未记录字段不推断')
  })
})

describe('convertRetrievalEvidence：v1 与无证据/非法输入', () => {
  it('v1 只展示顶层 stages + context，不虚构 retrievals/调用选择', () => {
    const view = convertRetrievalEvidence(VIS7A_V1_EVIDENCE)
    expect(view.kind).toBe('v1')
    expect(view.schemaVersion).toBe(1)
    expect(view.showCallSelector).toBe(false)
    expect(view.hasCallSelection).toBe(false)
    expect(view.calls).toHaveLength(1)
    const call = view.calls[0]
    expect(call?.requestLevel).toBe(true)
    expect(call?.registered).toBe(false)
    expect(call?.retrievalIdText).toBe('请求级')
    expect(call?.pathLabel).toBe('请求级阶段')
    expect(call?.stages.map((stage) => stage.nameCode)).toEqual(['dense_recall', 'context'])
    expect(call?.context?.statusLabel).toBe('已进入上下文')
    expect(call?.context?.candidateKeys).toEqual(['doc-v1#0'])
    expect(view.context?.countText).toBe('1')
    expect(view.answerRef?.present).toBe(false)
    expect(view.answerRef?.charsText).toBe(NOT_RECORDED)
  })

  it('null/undefined 为无证据状态（不是错误）', () => {
    const fromNull = convertRetrievalEvidence(null)
    const fromUndefined = convertRetrievalEvidence(undefined)
    expect(fromNull.kind).toBe('none')
    expect(fromUndefined.kind).toBe('none')
    expect(fromNull.notice).toBeNull()
    expect(fromNull.calls).toEqual([])
    expect(fromNull.showCallSelector).toBe(false)
  })

  it.each([
    ['字符串', 'broken', 'not_object'],
    ['数组', [], 'not_object'],
    ['数字', 42, 'not_object'],
    ['缺少版本', { stages: [] }, 'invalid_schema_version'],
    ['缺少 stages', { schema_version: 2 }, 'invalid_stages'],
    ['stages 类型错', { schema_version: 2, stages: 'oops' }, 'invalid_stages'],
    ['stages 全非法条目', { schema_version: 2, stages: ['x', 1] }, 'invalid_stages']
  ])('非法输入（%s）返回 invalid + 明确提示且不抛异常', (_label, raw, code) => {
    const view = convertRetrievalEvidence(raw)
    expect(view.kind).toBe('invalid')
    expect(view.issues[0]?.code).toBe(code)
    expect(view.notice).toContain('仅展示基础追踪')
    expect(view.calls).toEqual([])
  })

  it('不支持 schema_version 返回 invalid 且提示保留版本号', () => {
    const view = convertRetrievalEvidence({ schema_version: 3, stages: [] })
    expect(view.kind).toBe('invalid')
    expect(view.schemaVersion).toBe(3)
    expect(view.issues[0]?.code).toBe('unsupported_schema_version')
    expect(view.notice).toContain('schema_version=3')
    expect(view.notice).toContain('仅展示基础追踪')
  })

  it('未知字段与可恢复类型错误容错，不丢阶段', () => {
    const view = convertRetrievalEvidence({
      schema_version: 2,
      trace_id: 'tolerant',
      unknown_top_level: { nested: true },
      retrievals: 'not-an-array',
      stages: [
        'bad-entry',
        {
          retrieval_id: 'r1',
          name: 'dense_recall',
          order: 20,
          candidates: { not: 'array' },
          future_field: 'keep'
        }
      ]
    })
    expect(view.kind).toBe('v2')
    expect(view.issues.map((issue) => issue.code)).toContain('invalid_retrievals')
    expect(view.issues.map((issue) => issue.code)).toContain('invalid_stage_entry')
    expect(view.issues.map((issue) => issue.code)).toContain('invalid_candidates')
    expect(view.calls).toHaveLength(1)
    expect(view.calls[0]?.registered).toBe(false)
    expect(view.calls[0]?.stages).toHaveLength(1)
    expect(view.calls[0]?.stages[0]?.candidates).toEqual([])
  })
})

describe('v2 分组：多调用、多查询 stage_key、未登记调用与稳定排序', () => {
  const raw = {
    schema_version: 2,
    trace_id: 'multi-sort',
    retrievals: [
      { retrieval_id: 'r1', path: 'pipeline_kb', status: 'done', latency_ms: 100, stage_count: 4 },
      {
        retrieval_id: 'r2',
        path: 'agent_kb_search',
        call_id: 'agent_step1_call2',
        round: 1,
        tool_name: 'kb_search',
        query_preview: 'Agent 查询',
        status: 'done',
        latency_ms: 90,
        stage_count: 2
      }
    ],
    stages: [
      { retrieval_id: 'r1', name: 'fusion', stage_key: 'q0_fusion', order: 40, candidates: [] },
      { retrieval_id: 'r1', name: 'dense_recall', stage_key: 'q1_dense', order: 20, candidates: [] },
      { retrieval_id: 'r1', name: 'dense_recall', stage_key: 'q0_dense', order: 20, candidates: [] },
      {
        retrieval_id: 'r1',
        name: 'dense_recall',
        stage_key: 'q0_dense',
        order: 20,
        candidates: [{ candidate_id: 'same-stage-key#1', score: 0.5 }]
      },
      {
        retrieval_id: 'r2',
        name: 'dense_recall',
        stage_key: 'q0_dense',
        order: 20,
        candidates: [{ candidate_id: 'r2#0', score: 0.4 }]
      },
      {
        retrieval_id: 'r9',
        name: 'sparse_recall',
        stage_key: 'q0_sparse',
        order: 30,
        candidates: [{ candidate_id: 'r9#0', score_type: 'sparse', score: 0 }]
      },
      { name: 'context', stage_key: 'q0', order: 100, candidates: [{ candidate_id: 'root#0' }] }
    ],
    context: null
  }

  it('按 retrieval_id 分开 r1/r2、未登记 r9 与无 retrieval_id 阶段，均不丢阶段', () => {
    const view = convertRetrievalEvidence(raw)
    expect(view.kind).toBe('v2')
    expect(view.hasCallSelection).toBe(true)
    expect(view.calls.map((call) => call.key)).toEqual([
      'call:r1',
      'call:r2',
      'call:unregistered:r9',
      'call:unregistered:__unregistered__'
    ])
    expect(view.calls[0]?.stages).toHaveLength(4)
    expect(view.calls[1]?.stages).toHaveLength(1)

    const r2 = view.calls[1]
    expect(r2?.pathLabel).toBe('Agent 知识库检索')
    expect(r2?.callId).toBe('agent_step1_call2')
    expect(r2?.roundText).toBe('1')
    expect(r2?.toolName).toBe('kb_search')
    expect(r2?.queryPreview).toBe('Agent 查询')

    const r9 = view.calls[2]
    expect(r9?.registered).toBe(false)
    expect(r9?.retrievalId).toBe('r9')
    expect(r9?.retrievalIdText).toBe('未登记检索调用')
    expect(r9?.pathLabel).toBe('未登记检索调用')
    expect(r9?.stages.map((stage) => stage.nameCode)).toEqual(['sparse_recall'])

    const root = view.calls[3]
    expect(root?.registered).toBe(false)
    expect(root?.retrievalId).toBe('')
    expect(root?.retrievalIdText).toBe('未登记检索调用')
    expect(root?.stages.map((stage) => stage.nameCode)).toEqual(['context'])
  })

  it('组内按 order → stage_key → 原始顺序稳定排序，相同阶段名不同 stage_key 分别保留', () => {
    const view = convertRetrievalEvidence(raw)
    const r1Stages = view.calls[0]?.stages ?? []
    expect(r1Stages.map((stage) => `${stage.nameCode}:${stage.stageKey}`)).toEqual([
      'dense_recall:q0_dense',
      'dense_recall:q0_dense',
      'dense_recall:q1_dense',
      'fusion:q0_fusion'
    ])
    // 相同 stage_key 的两条按原始顺序保留，且候选各自独立不合并
    expect(r1Stages[0]?.candidates).toEqual([])
    expect(r1Stages[1]?.candidates.map((candidate) => candidate.candidateId)).toEqual(['same-stage-key#1'])
    // 阶段 key 唯一
    expect(new Set(r1Stages.map((stage) => stage.key)).size).toBe(r1Stages.length)
  })

  it('未知 path 保留原码并标记未知', () => {
    const view = convertRetrievalEvidence({
      schema_version: 2,
      retrievals: [{ retrieval_id: 'r1', path: 'mystery_path', status: 'done' }],
      stages: []
    })
    expect(view.calls[0]?.pathCode).toBe('mystery_path')
    expect(view.calls[0]?.pathLabel).toBe('mystery_path')
    expect(view.calls[0]?.pathKnown).toBe(false)
  })
})

describe('分数、候选与未知码', () => {
  it('真实零分保留为 0，缺失/非数值显示未记录，非零小数不四舍五入成 0', () => {
    expect(formatEvidenceScore(0)).toBe('0')
    expect(formatEvidenceScore(-0)).toBe('0')
    expect(formatEvidenceScore(0.000001)).toBe('0.000001')
    expect(formatEvidenceScore(0.032786)).toBe('0.032786')
    expect(formatEvidenceScore(0.5)).toBe('0.5')
    expect(formatEvidenceScore(1.2345678)).toBe('1.234568')
    expect(formatEvidenceScore(1e-7)).not.toBe('0')
    expect(formatEvidenceScore(1e-7)).not.toBe(NOT_RECORDED)
    expect(formatEvidenceScore(null)).toBe(NOT_RECORDED)
    expect(formatEvidenceScore(undefined)).toBe(NOT_RECORDED)
    expect(formatEvidenceScore('0.5')).toBe(NOT_RECORDED)
    expect(formatEvidenceScore(Number.NaN)).toBe(NOT_RECORDED)
    expect(formatEvidenceScore(true)).toBe(NOT_RECORDED)

    expect(classifyEvidenceScore(0)).toBe('zero')
    expect(classifyEvidenceScore(-0)).toBe('zero')
    expect(classifyEvidenceScore(0.1)).toBe('value')
    expect(classifyEvidenceScore(null)).toBe('missing')
    expect(classifyEvidenceScore('0')).toBe('missing')
    expect(classifyEvidenceScore(Number.POSITIVE_INFINITY)).toBe('missing')
  })

  it('阶段误差中的零分/缺分/窗口淘汰/未知码映射正确', () => {
    const view = convertRetrievalEvidence(VIS7A_DEGRADED_EVIDENCE)
    const call = view.calls[0]
    expect(call?.statusCode).toBe('fallback')
    expect(call?.reason).toEqual({ code: 'rerank_fallback', label: '重排回退', known: true })
    expect(call?.errorType).toBe('RuntimeError')
    expect(call?.permissionCheck?.label).toBe('管线预授权')

    const dense = call?.stages.find((stage) => stage.nameCode === 'dense_recall')
    expect(dense?.candidates).toHaveLength(2)
    const zero = dense?.candidates[0]
    expect(zero?.scoreText).toBe('0')
    expect(zero?.scoreKind).toBe('zero')
    expect(zero?.scoreType.label).toBe('BM25 分')
    expect(zero?.disposition?.label).toBe('已选中')

    const missing = dense?.candidates[1]
    expect(missing?.scoreText).toBe(NOT_RECORDED)
    expect(missing?.scoreKind).toBe('missing')
    expect(missing?.disposition).toEqual({ code: 'dropped_rerank_window', label: '重排窗口外淘汰', known: true })
    expect(missing?.reason).toEqual({ code: 'rerank_window_truncation', label: '重排窗口截断', known: true })

    const fusion = call?.stages.find((stage) => stage.nameCode === 'fusion')
    expect(fusion?.status).toBe('fallback')
    expect(fusion?.reason?.label).toBe('重排回退')
    const unknown = fusion?.candidates[0]
    expect(unknown?.scoreText).toBe('0.000001')
    expect(unknown?.scoreType).toEqual({ code: 'custom_score', label: 'custom_score（未知类型）', known: false })
    expect(unknown?.disposition).toEqual({ code: 'mystery_disposition', label: 'mystery_disposition', known: false })
    expect(unknown?.reason).toEqual({ code: 'weird_reason', label: 'weird_reason', known: false })
  })

  it('候选缺字段不伪造：名次/身份/向量 ID/sha 前缀等缺失显示未记录', () => {
    const view = convertRetrievalEvidence({
      schema_version: 2,
      retrievals: [{ retrieval_id: 'r1', path: 'pipeline_kb' }],
      stages: [
        {
          retrieval_id: 'r1',
          name: 'mystery_stage',
          order: 1,
          candidates: [
            { document_id: 'doc-only', chunk_index: 2 },
            { candidate_id: 'cand-only#0', score: undefined, score_type: null, rank: null }
          ]
        }
      ]
    })
    const stage = view.calls[0]?.stages[0]
    expect(stage?.nameCode).toBe('mystery_stage')
    expect(stage?.nameLabel).toBe('mystery_stage')
    expect(stage?.nameKnown).toBe(false)
    const first = stage?.candidates[0]
    expect(first?.candidateId).toBe(NOT_RECORDED)
    expect(first?.candidateIdMissing).toBe(true)
    expect(first?.chunkIdentity).toBe('doc-only#2')
    expect(first?.rank).toBe(NOT_RECORDED)
    expect(first?.rankMissing).toBe(true)
    expect(first?.vectorId).toBe(NOT_RECORDED)
    expect(first?.headingPath).toBe(NOT_RECORDED)
    expect(first?.contentSha256Prefix).toBe(NOT_RECORDED)
    expect(first?.scoreType.label).toBe(NOT_RECORDED)
    expect(first?.scoreText).toBe(NOT_RECORDED)
    const second = stage?.candidates[1]
    expect(second?.candidateId).toBe('cand-only#0')
    expect(second?.chunkIdentity).toBe('cand-only#0')
    expect(second?.scoreText).toBe(NOT_RECORDED)
  })

  it('相同文档标题的不同版本/切片不合并，不同阶段各自保留候选', () => {
    const view = convertRetrievalEvidence(VIS7A_MULTI_EVIDENCE)
    const r2 = view.calls.find((call) => call.retrievalId === 'r2')
    const dense = r2?.stages.find((stage) => stage.nameCode === 'dense_recall')
    expect(r2?.stages.map((stage) => stage.nameCode)).toEqual(['dense_recall', 'fusion'])
    expect(dense?.candidates).toHaveLength(2)
    expect(dense?.candidates.map((candidate) => candidate.candidateId)).toEqual(['same-doc#0', 'same-doc#1'])
    expect(dense?.candidates.map((candidate) => candidate.headingPath)).toEqual([
      '部署与恢复 > 恢复步骤',
      '部署与恢复 > 恢复步骤'
    ])
    expect(dense?.candidates.map((candidate) => candidate.vectorId)).toEqual(['vec-same-v1', 'vec-same-v2'])
    expect(dense?.candidates.map((candidate) => candidate.contentSha256Prefix)).toEqual([
      'aaaa1111bbbb2222',
      'cccc3333dddd4444'
    ])
    const fusion = r2?.stages.find((stage) => stage.nameCode === 'fusion')
    // 同一候选在不同阶段各有一份，不做跨阶段合并去重
    expect(fusion?.candidates.map((candidate) => candidate.candidateId)).toEqual(['same-doc#0', 'same-doc#1'])
    // 管线 r1 与 Agent r2/r3 各自独立成组
    expect(view.calls.map((call) => call.retrievalId)).toEqual(['r1', 'r2', 'r3'])
    expect(view.calls[0]?.pathLabel).toBe('管线知识库检索')
    expect(view.calls[1]?.pathLabel).toBe('Agent 知识库检索')
    expect(view.calls[1]?.callId).toBe('agent_step1_call1')
    expect(view.calls[2]?.roundText).toBe('2')
    expect(view.calls[2]?.toolName).toBe('kb_search')
  })
})

describe('截断/省略 vs 检索窗口淘汰严格区分', () => {
  it('阶段裁剪与顶层总大小裁剪生成独立提示，不把窗口淘汰写成证据裁剪', () => {
    const view = convertRetrievalEvidence(VIS7A_DEGRADED_EVIDENCE)
    expect(view.trimmed).toBe(true)
    expect(view.evidenceBytesText).toBe('65536 字节')
    expect(view.trimmedNotice).toContain('证据已被总大小裁剪')
    expect(view.trimmedNotice).toContain('65536 字节')

    const dense = view.calls[0]?.stages.find((stage) => stage.nameCode === 'dense_recall')
    expect(dense?.candidateCountText).toBe('5')
    expect(dense?.returnedCountText).toBe('2')
    expect(dense?.omittedCountText).toBe('3')
    expect(dense?.truncated).toBe(true)
    expect(dense?.truncatedReason).toEqual({
      code: 'evidence_candidate_cap',
      label: '阶段候选数达上限',
      known: true
    })
    expect(dense?.trimNotice).toBe('证据裁剪：省略 3 条（阶段候选数达上限 evidence_candidate_cap）')
    expect(dense?.trimNotice).not.toContain('重排窗口外淘汰')

    const dropped = dense?.candidates[1]
    expect(dropped?.disposition?.label).toBe('重排窗口外淘汰')
    expect(dropped?.disposition?.code).toBe('dropped_rerank_window')
    expect(dropped?.reason?.label).toBe('重排窗口截断')

    const fusion = view.calls[0]?.stages.find((stage) => stage.nameCode === 'fusion')
    expect(fusion?.truncated).toBe(false)
    expect(fusion?.trimNotice).toBeNull()
  })

  it('省略数缺失时按候选数-返回数推导；未标记截断且无省略不生成裁剪提示', () => {
    const view = convertRetrievalEvidence({
      schema_version: 2,
      retrievals: [{ retrieval_id: 'r1', path: 'pipeline_kb' }],
      stages: [
        { retrieval_id: 'r1', name: 'dense_recall', order: 20, candidate_count: 4, returned_count: 2, truncated: true, candidates: [] },
        { retrieval_id: 'r1', name: 'fusion', order: 40, candidate_count: 2, returned_count: 2, omitted_count: 0, truncated: false, candidates: [] }
      ]
    })
    const [dense, fusion] = view.calls[0]?.stages ?? []
    expect(dense?.omittedCountText).toBe(NOT_RECORDED)
    expect(dense?.trimNotice).toBe('证据裁剪：省略 2 条')
    expect(fusion?.trimNotice).toBeNull()
  })
})

describe('上下文、配置与辅助映射', () => {
  it('上下文状态中文、candidate_keys 截断并标注总数、未知状态保留原码', () => {
    const keys = Array.from({ length: CONTEXT_KEYS_DISPLAY_LIMIT + 3 }, (_, index) => `doc#${index}`)
    const view = convertRetrievalEvidence({
      schema_version: 2,
      retrievals: [
        {
          retrieval_id: 'r1',
          path: 'pipeline_kb',
          status: 'empty',
          permission_check: 'failed',
          reason: 'no_retrieval_results',
          context: { status: 'not_attempted', count: 0, candidate_keys: keys, reason: 'relevance_gate_suppressed' }
        },
        { retrieval_id: 'r2', path: 'agent_kb_search', status: 'denied', context: { status: 'mystery_status', count: null } }
      ],
      stages: []
    })
    const r1Context = view.calls[0]?.context
    expect(r1Context?.statusLabel).toBe('未尝试')
    expect(r1Context?.statusKnown).toBe(true)
    expect(r1Context?.countText).toBe('0')
    expect(r1Context?.candidateKeys).toHaveLength(CONTEXT_KEYS_DISPLAY_LIMIT)
    expect(r1Context?.candidateKeyTotal).toBe(keys.length)
    expect(r1Context?.candidateKeysTruncated).toBe(true)
    expect(r1Context?.reason).toEqual({ code: 'relevance_gate_suppressed', label: '相关性门禁拦截', known: true })
    expect(view.calls[0]?.permissionCheck).toEqual({ code: 'failed', label: '校验失败', known: true })
    expect(view.calls[0]?.statusCode).toBe('empty')
    expect(view.calls[0]?.reason?.label).toBe('无检索结果')

    const r2Context = view.calls[1]?.context
    expect(r2Context?.statusCode).toBe('mystery_status')
    expect(r2Context?.statusLabel).toBe('mystery_status')
    expect(r2Context?.statusKnown).toBe(false)
    expect(r2Context?.countText).toBe(NOT_RECORDED)
    expect(view.calls[1]?.statusCode).toBe('denied')
  })

  it('配置快照缺键标未记录，额外键保留；detail 转可读 key=value', () => {
    const entries = buildEvidenceConfigEntries({ TOP_K: 5, CUSTOM_FLAG: false, EMPTY: null })
    const byKey = new Map(entries.map((entry) => [entry.key, entry]))
    expect(byKey.get('TOP_K')).toEqual({ key: 'TOP_K', value: '5', missing: false })
    expect(byKey.get('KB_HYBRID_RERANK_TOP_K')).toEqual({
      key: 'KB_HYBRID_RERANK_TOP_K',
      value: NOT_RECORDED,
      missing: true
    })
    expect(byKey.get('CUSTOM_FLAG')).toEqual({ key: 'CUSTOM_FLAG', value: 'false', missing: false })
    expect(byKey.get('EMPTY')).toEqual({ key: 'EMPTY', value: NOT_RECORDED, missing: true })
    expect(entries.every((entry) => typeof entry.value === 'string')).toBe(true)

    const emptyConfig = buildEvidenceConfigEntries(null)
    expect(emptyConfig.length).toBeGreaterThan(0)
    expect(emptyConfig.every((entry) => entry.missing && entry.value === NOT_RECORDED)).toBe(true)

    expect(formatDetailEntries({ rerank_pairs: 3, branch: 'single', queries: ['a', 'b'], nested: { a: 1 }, none: null })).toEqual([
      { key: 'rerank_pairs', value: '3' },
      { key: 'branch', value: 'single' },
      { key: 'queries', value: 'a、b' },
      { key: 'nested', value: '{"a":1}' },
      { key: 'none', value: NOT_RECORDED }
    ])
    expect(formatDetailEntries(null)).toEqual([])
  })

  it('回答引用与耗时格式化', () => {
    const view = convertRetrievalEvidence({
      schema_version: 2,
      retrievals: [],
      stages: [],
      answer_ref: { field: 'final_answer', chars: 0, sha256_prefix: null, completed: false, reason: 'generation_incomplete' }
    })
    expect(view.answerRef?.present).toBe(true)
    expect(view.answerRef?.charsText).toBe('0')
    expect(view.answerRef?.sha256Prefix).toBe(NOT_RECORDED)
    expect(view.answerRef?.completed).toBe('未完成')
    expect(view.answerRef?.reason).toEqual({ code: 'generation_incomplete', label: '生成未完成', known: true })

    expect(formatEvidenceLatency(1410)).toBe('1.41s')
    expect(formatEvidenceLatency(34)).toBe('34ms')
    expect(formatEvidenceLatency(0)).toBe('0ms')
    expect(formatEvidenceLatency(null)).toBe(NOT_RECORDED)
  })

  it('映射表导出键齐全且全部为中文，未知码原样保留', () => {
    expect(EVIDENCE_STAGE_LABELS.dense_recall).toBe('向量召回')
    expect(EVIDENCE_STAGE_LABELS.rerank).toBe('重排')
    expect(DISPOSITION_LABELS.dropped_rerank_window).toBe('重排窗口外淘汰')
    expect(CALL_PATH_LABELS.agent_kb_search).toBe('Agent 知识库检索')
    for (const value of [
      ...Object.values(EVIDENCE_STAGE_LABELS),
      ...Object.values(DISPOSITION_LABELS),
      ...Object.values(CALL_PATH_LABELS)
    ]) {
      expect(value.length).toBeGreaterThan(0)
    }
    expect(describeCode(DISPOSITION_LABELS, 'unknown_disp')).toEqual({
      code: 'unknown_disp',
      label: 'unknown_disp',
      known: false
    })
    expect(describeCode(DISPOSITION_LABELS, null)).toBeNull()
    expect(describeEvidenceStageName('constructor')).toEqual({ code: 'constructor', label: 'constructor', known: false })
    expect(describeScoreType('toString')).toEqual({ code: 'toString', label: 'toString（未知类型）', known: false })
  })
})
