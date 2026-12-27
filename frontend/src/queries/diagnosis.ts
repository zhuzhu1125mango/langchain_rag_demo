import { api } from '@/utils/axios'

/**
 * M3-03 检索失败只读诊断 HTTP 契约类型与请求函数（后端 `src/schemas/diagnosis.py` 镜像）。
 *
 * 边界：
 * - 前端只负责发送调用选择/目标标注并渲染服务端 `diagnosis` 结论；
 * - 本文件不含任何根因判断算法，也不允许在请求里携带 `retrieval_evidence`/`stages`/`ingestion`/`file_path`；
 * - `POST` 是携带目标/fact 的只读计算接口：服务端只执行 SELECT，不改配置、不重建索引、不调用模型。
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

export interface DiagnosisProvenanceSummary {
  document_id: string
  document_version?: number | null
  version_basis: string
  provenance_status: string
  latest_version?: number | null
  available_versions: number[]
  reason?: string | null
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
