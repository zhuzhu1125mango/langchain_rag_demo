import { api } from '@/utils/axios'

/**
 * M3-03 检索失败只读诊断 HTTP 契约类型与请求函数（后端 `src/schemas/diagnosis.py` 镜像）。
 *
 * 边界：
 * - 前端只负责发送调用选择/目标标注并渲染服务端 `diagnosis` 结论；
 * - 本文件不含任何根因判断算法，也不允许在请求里携带 `retrieval_evidence`/`stages`/`ingestion`/`file_path`；
 * - `POST` 是携带目标/fact 的只读计算接口：服务端只执行 SELECT，不改配置、不重建索引、不调用模型；
 * - 显式 `document_version` 仅接受 Trace 时已成立且身份一致的历史版本，否则服务端返回 409
 *   （`detail` 结构见 `DiagnosisConflictDetail`）；前端不得补推因果或把无法绑定的版本展示为历史事实。
 */

export interface TraceDiagnosisRequest {
  retrieval_id?: string
  call_id?: string
  path?: string
  document_id?: string
  document_version?: number
  chunk_index?: number
  chunk_key?: string
  fact?: string
}

export interface RetrievalDescriptor {
  retrieval_id?: string | null
  path?: string | null
  call_id?: string | null
  round?: number | null
  tool_name?: string | null
  query_preview?: string | null
  status?: string | null
  reason?: string | null
  [key: string]: unknown
}

export interface DiagnosisResult {
  schema_version: number
  conclusion: string
  first_missing?: string | null
  reason: string
  evidence_status: string
  detail?: unknown
  retrieval?: RetrievalDescriptor | null
  target: Record<string, unknown>
  stage_observations: Array<Record<string, unknown>>
  observed: string[]
  unobserved: string[]
  available_retrievals: RetrievalDescriptor[]
  ingestion?: Record<string, unknown> | null
  [key: string]: unknown
}

/**
 * 摄入版本与 Trace 的绑定口径（后端 `VersionBasis` 镜像）：
 * - `explicit` / `at_trace_time`：该版本在 Trace 发生时已成立且与 Trace 中目标切片身份一致，摄入结果可参与历史归因；
 * - `trace_time_missing` / `no_version_at_trace_time` / `identity_mismatch` / `retrieval_call_unresolved` / `none`：
 *   无法绑定历史版本，`document_version` 为 null、`provenance_status` 为 unknown，诊断只依据请求自身检索证据。
 *   `retrieval_call_unresolved` 表示多调用未唯一解析或指定调用不存在，不默认首条、不跨调用拼接身份。
 */
export type DiagnosisVersionBasis =
  | 'explicit'
  | 'at_trace_time'
  | 'trace_time_missing'
  | 'no_version_at_trace_time'
  | 'identity_mismatch'
  | 'retrieval_call_unresolved'
  | 'none'

export interface DiagnosisProvenanceSummary {
  document_id: string
  document_version?: number | null
  version_basis: DiagnosisVersionBasis
  provenance_status: string
  latest_version?: number | null
  available_versions: number[]
  /** 无法绑定历史版本时的机器可读原因；绑定成功时为 null */
  reason?: string | null
}

/** 409 冲突响应 detail.code（显式跨版本/未成立版本/身份不一致被拒绝） */
export type DiagnosisConflictCode =
  | 'document_version_not_established_at_trace_time'
  | 'document_version_identity_mismatch'

export interface DiagnosisConflictDetail {
  code: DiagnosisConflictCode
  reason: string
  message: string
  requested_version: number
  trace_created_at?: string | null
  run_created_at?: string | null
  run_completed_at?: string | null
  run_status?: string | null
}

export interface TraceDiagnosisResponse {
  api_version: number
  /** 固定 recorded_trace：基于真实 Trace 证据诊断，非参数模拟 */
  mode: string
  is_simulation: boolean
  trace_id: string
  trace_created_at?: string | null
  provenance?: DiagnosisProvenanceSummary | null
  diagnosis: DiagnosisResult
}

/** 请求服务端对指定 Trace 执行一次只读确定性诊断。 */
export async function requestTraceDiagnosis(
  traceId: string,
  request: TraceDiagnosisRequest
): Promise<TraceDiagnosisResponse> {
  const response = await api.post<TraceDiagnosisResponse>(
    `/traces/${encodeURIComponent(traceId)}/diagnosis`,
    request
  )
  // axios 响应拦截器已解包 data；返回结构由后端 response_model 保证
  return response
}
