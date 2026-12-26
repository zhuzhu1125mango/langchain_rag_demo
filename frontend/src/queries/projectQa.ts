/**
 * 项目助手带引用追问 API 封装（M2-04 / M2-06）。
 *
 * 只提交用户勾选的脱敏证据对象；不提交整份报告或服务器路径。
 * 模型目录不可用时返回结构化原因，页面据此保留报告并提示追问不可用。
 */
import { api } from '@/utils/axios'

export interface ProjectQaModel {
  id: string
  display_name: string
  local: boolean
  is_default?: boolean
}

export interface ProjectQaModelsResponse {
  available: boolean
  reason: string | null
  default_model_id: string
  models: ProjectQaModel[]
  policy: { local_only: boolean; external_fallback_allowed: boolean }
}

export interface ProjectQaCitation {
  id: string
  kind: string
  locator?: string
  key?: string
  value?: string | number | boolean | null
  environment?: string
  observed_at?: string
  record_id?: string
  statement?: string
  source_head?: string
  image_commit?: string
  current_head?: string
}

export interface ProjectQaAnswer {
  conversation_id: string
  turn_id: string
  sequence: number
  status: 'ok' | 'unknown' | string
  answer: string
  accepted: boolean
  action: string
  accept_unsupported_claims: boolean
  preserve_verifiable_evidence: boolean
  certainty_checked?: boolean
  certainty_action?:
    | 'none'
    | 'intercepted'
    | 'skipped_citation_rejected'
    | 'observed_not_enforced'
    | string
  certainty_status?:
    | 'intercepted'
    | 'detected_unenforced'
    | 'no_key_fact_violation'
    | 'not_checked'
    | string
  certainty_scope?: string
  certainty_violations?: Array<{
    code: string
    label?: string
    evidence_ids?: string[]
  }>
  raw_unsupported_claims?: boolean
  missing_evidence_hint: boolean
  cited_ids: string[]
  rejected_ids: string[]
  citations: ProjectQaCitation[]
  evidence: Record<string, unknown>[]
  reason: string | null
  model: ProjectQaModel | null
  trace_id: string | null
  created_at: string | null
}

export interface CreateConversationPayload {
  project_id: string
  snapshot_id: string
  report_id?: string
  model_id?: string
  evidence: Record<string, unknown>[]
}

export interface ProjectQaConversation {
  conversation_id: string
  project_id: string
  snapshot_id: string
  report_id: string | null
  evidence: Record<string, unknown>[]
  model: ProjectQaModel | null
  policy: { local_only: boolean; external_fallback_allowed: boolean }
  created_at: string | null
}

export interface AskQuestionPayload {
  question: string
  evidence_ids?: string[]
}

export interface ProjectQaApiError {
  code: string
  message: string
  traceId?: string
}

/** 解析后端错误（FastAPI detail 对象 / 字符串 / 网络异常）。 */
export function parseProjectQaError(error: unknown): ProjectQaApiError {
  const response = (error as { response?: { status?: number; data?: { detail?: unknown } } } | null)
    ?.response
  const detail = response?.data?.detail
  if (detail && typeof detail === 'object') {
    const record = detail as Record<string, unknown>
    const code = typeof record.code === 'string' ? record.code : 'request_failed'
    const message =
      typeof record.message === 'string' && record.message.trim()
        ? record.message
        : '项目追问请求失败'
    return {
      code,
      message,
      traceId: typeof record.trace_id === 'string' ? record.trace_id : undefined
    }
  }
  if (typeof detail === 'string' && detail.trim()) {
    return { code: 'request_failed', message: detail }
  }
  if (response?.status) {
    return { code: 'request_failed', message: `请求失败（HTTP ${response.status}）` }
  }
  return {
    code: 'network_error',
    message: error instanceof Error && error.message ? error.message : '无法连接项目追问服务'
  }
}

export function fetchProjectQaModels(): Promise<ProjectQaModelsResponse> {
  return api.get<ProjectQaModelsResponse>('/project-assistant/models')
}

export function createProjectQaConversation(
  payload: CreateConversationPayload
): Promise<ProjectQaConversation> {
  return api.post<ProjectQaConversation>('/project-assistant/conversations', payload)
}

export function askProjectQaQuestion(
  conversationId: string,
  payload: AskQuestionPayload
): Promise<ProjectQaAnswer> {
  return api.post<ProjectQaAnswer>(
    `/project-assistant/conversations/${encodeURIComponent(conversationId)}/turns`,
    payload
  )
}
