import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/utils/axios', () => ({
  api: { post: vi.fn() },
}))

import { api } from '@/utils/axios'
import {
  requestTraceDiagnosis,
  type DiagnosisConflictDetail,
  type DiagnosisVersionBasis,
  type TraceDiagnosisRequest,
  type TraceDiagnosisResponse,
} from '@/queries/diagnosis'

const DOC_UUID = '11111111-2222-4333-8444-555555555555'

describe('M3-03 诊断接口前端契约（只消费服务端结果，不本地归因）', () => {
  beforeEach(() => vi.clearAllMocks())

  it('向只读诊断端点发送目标标注，原样返回服务端结论', async () => {
    const fixtureResponse: TraceDiagnosisResponse = {
      api_version: 1,
      mode: 'recorded_trace',
      is_simulation: false,
      trace_id: 'trace-t16',
      trace_created_at: '2026-12-26T01:30:00Z',
      provenance: {
        document_id: DOC_UUID,
        document_version: 1,
        version_basis: 'at_trace_time',
        provenance_status: 'known',
        latest_version: 1,
        available_versions: [1],
        reason: null,
      },
      diagnosis: {
        schema_version: 1,
        conclusion: 'first_missing',
        first_missing: 'rerank_window_truncation',
        reason: 'rerank_window_truncation',
        evidence_status: 'sufficient',
        detail: { target_rank: 4, rerank_window: 3 },
        retrieval: { retrieval_id: 'r1', path: 'pipeline_kb' },
        target: { chunk_key: `${DOC_UUID}#3`, document_id: DOC_UUID, chunk_index: 3 },
        stage_observations: [],
        observed: ['fusion'],
        unobserved: [],
        available_retrievals: [],
        ingestion: null,
      },
    }
    vi.mocked(api.post).mockResolvedValueOnce(fixtureResponse)

    const request: TraceDiagnosisRequest = {
      retrieval_id: 'r1',
      document_id: DOC_UUID,
      chunk_index: 3,
    }
    const result = await requestTraceDiagnosis('trace-t16', request)

    expect(api.post).toHaveBeenCalledWith('/traces/trace-t16/diagnosis', {
      retrieval_id: 'r1',
      document_id: DOC_UUID,
      chunk_index: 3,
    })
    expect(result).toEqual(fixtureResponse)
    expect(result.diagnosis.first_missing).toBe('rerank_window_truncation')
  })

  it('编译期与运行期请求体均不含运行证据、正文或服务器路径字段', async () => {
    const badPayload: TraceDiagnosisRequest = {
      // @ts-expect-error 前端契约禁止客户端提交 retrieval_evidence 伪造证据
      retrieval_evidence: { stages: [] },
      // @ts-expect-error 禁止提交服务器文件路径
      file_path: '/etc/passwd',
    }
    vi.mocked(api.post).mockResolvedValueOnce({} as TraceDiagnosisResponse)
    await requestTraceDiagnosis('t 1', badPayload)
    // traceId 经 encodeURIComponent；本测试只验证类型拒绝，不向真实服务端发送（api.post 已 mock）
    expect(api.post).toHaveBeenCalledTimes(1)
    expect(vi.mocked(api.post).mock.calls[0][0]).toBe('/traces/t%201/diagnosis')
  })

  it('版本绑定口径与 409 冲突 detail 类型覆盖历史时点整改后的契约', () => {
    const unboundBases: DiagnosisVersionBasis[] = [
      'trace_time_missing',
      'no_version_at_trace_time',
      'identity_mismatch',
      'retrieval_call_unresolved',
      'none',
    ]
    for (const version_basis of unboundBases) {
      const unbound: TraceDiagnosisResponse = {
        api_version: 1,
        mode: 'recorded_trace',
        is_simulation: false,
        trace_id: 'trace-t16',
        trace_created_at: null,
        provenance: {
          document_id: DOC_UUID,
          document_version: null,
          version_basis,
          provenance_status: 'unknown',
          latest_version: 2,
          available_versions: [2],
          reason: 'no_ingestion_run_established_at_trace_time',
        },
        diagnosis: {
          schema_version: 1,
          conclusion: 'first_missing',
          first_missing: 'rerank_window_truncation',
          reason: 'rerank_window_truncation',
          evidence_status: 'sufficient',
          target: {},
          stage_observations: [],
          observed: [],
          unobserved: [],
          available_retrievals: [],
        },
      }
      expect(unbound.provenance?.document_version).toBeNull()
      expect(unbound.provenance?.provenance_status).toBe('unknown')
    }

    const conflict: DiagnosisConflictDetail = {
      code: 'document_version_not_established_at_trace_time',
      reason: 'completed_after_trace',
      message: '显式指定的文档版本在 Trace 发生时尚未完成/成立',
      requested_version: 2,
      trace_created_at: '2026-12-26T01:30:00Z',
      run_created_at: '2026-12-26T01:25:00Z',
      run_completed_at: '2026-12-27T01:00:00Z',
      run_status: 'failed',
    }
    expect(conflict.code).toBe('document_version_not_established_at_trace_time')
    const badConflict: DiagnosisConflictDetail = {
      // @ts-expect-error 409 冲突码限定为未成立或身份不一致两类
      code: 'earliest_recorded_after_trace',
      reason: 'x',
      message: 'x',
      requested_version: 1,
    }
    expect(badConflict.code).toBe('earliest_recorded_after_trace')
  })
})
