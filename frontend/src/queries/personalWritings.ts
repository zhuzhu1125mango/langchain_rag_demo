import { api } from '@/utils/axios'

/**
 * P3a/B2a 个人写作持久化正式 API 客户端。
 *
 * 契约对应 backend/src/api/personal_writings.py 与 personal_memory.py：
 * - 仅使用个人 JWT（axios 拦截器对 /personal/ 路径只发 Bearer）；
 * - 所有写请求带 client_request_id 幂等键；
 * - 不调用模型：generate 在模型未开放时返回 503 model_unavailable，本模块不封装生成成功路径；
 * - 真实接口与 components/personal-creation/mockCreation.ts 的合成演示数据严格分离。
 */

export type WritingParagraphRole = 'heading' | 'paragraph' | 'list_item' | string

export interface WritingParagraph {
  paragraph_id?: string
  role: WritingParagraphRole
  text: string
  provenance?: 'auto_heading' | 'auto_excerpt' | 'rewritten_pending_review' | 'user' | 'user_stated' | string
  review?: { status?: string; reason?: string; evidence_detached?: boolean } | null
  source_links?: WritingSourceLink[]
  [key: string]: unknown
}

export interface WritingSourceLink {
  id?: string
  paragraph_id?: string | null
  paragraph_index?: number | null
  note_id?: string
  note_title?: string | null
  note_version?: number
  char_start?: number | null
  char_end?: number | null
  quote?: string | null
  quote_hash?: string | null
  available?: boolean
  invalid_reason?: string | null
  [key: string]: unknown
}

export interface WritingVersion {
  id: string
  writing_id: string
  version: number
  parent_version_id?: string | null
  kind: 'outline' | 'final' | string
  variant: 'none' | 'manual' | 'original' | 'prose' | string
  title?: string | null
  paragraphs: WritingParagraph[]
  content_sha256: string
  source_snapshot_id?: string | null
  generation_batch_id?: string | null
  created_at?: string
}

export interface WritingVersionSummary {
  id: string
  version: number
  parent_version_id?: string | null
  kind: string
  variant: string
  title?: string | null
  paragraph_count: number
  content_sha256: string
  created_at?: string
}

export interface WritingDetail {
  writing: {
    id: string
    title?: string | null
    status: string
    current_version: number
    source_snapshot_id?: string | null
    derived_cleanup_status?: string
    preservation_decision?: string | null
    warning?: string | null
    created_at?: string
    updated_at?: string
  }
  current_version: number
  current_version_detail: WritingVersion | null
  versions_summary: WritingVersionSummary[]
  confirmation: {
    id: string
    outline_version_id: string
    outline_version: number
    outline_sha256: string
    snapshot_id: string
    snapshot_sha256: string
    confirmed_at?: string
  } | null
  confirmation_status: {
    current: boolean
    reasons: string[]
    outline_version_id?: string | null
    outline_version?: number | null
  }
  snapshot_validity: {
    valid: boolean
    invalid_reason?: string | null
    [key: string]: unknown
  }
}

export interface WritingVersionResponse {
  version: WritingVersion
  warning?: string | null
  source_availability?: { total: number; available: number; unavailable: number }
}

export interface CreateWritingResponse {
  writing: WritingDetail['writing']
  version: WritingVersion
  outline: WritingVersion
  replay?: boolean
}

export interface SaveOutlinePayload {
  client_request_id: string
  expected_version: number
  title?: string
  parent_version_id?: string
  paragraphs: Array<Pick<WritingParagraph, 'paragraph_id' | 'role' | 'text'> & Record<string, unknown>>
}

export interface SaveVersionPayload {
  client_request_id: string
  expected_version: number
  title?: string
  parent_version_id?: string
  paragraphs: Array<Pick<WritingParagraph, 'paragraph_id' | 'role' | 'text'> & Record<string, unknown>>
}

export interface SnapshotCreatePayload {
  client_request_id: string
  purpose: 'writing' | 'memory_extraction' | 'selection_export'
  selection_mode: 'include_ids' | 'filters'
  selection: {
    include_note_ids?: string[]
    [key: string]: unknown
  }
  expected_selection_sha256: string
  include_paragraphs?: boolean
}

export interface MaterialSnapshot {
  id: string
  purpose: string
  selection_mode: string
  selection_sha256: string
  snapshot_sha256: string
  item_count: number
  created_at?: string
  invalidated_at?: string | null
  invalid_reason?: string | null
}

export interface SnapshotCreateResponse {
  snapshot: MaterialSnapshot
  items: unknown[]
  validity: { valid: boolean; invalid_reason?: string | null }
}

export function newClientRequestId(prefix = 'web'): string {
  const rand =
    typeof crypto !== 'undefined' && 'randomUUID' in crypto
      ? crypto.randomUUID().replace(/-/g, '')
      : `${Date.now().toString(16)}${Math.random().toString(16).slice(2, 12)}`
  return `${prefix}-${rand}`
}

export async function createMaterialSnapshot(payload: SnapshotCreatePayload): Promise<SnapshotCreateResponse> {
  return api.post<SnapshotCreateResponse>('/personal/materials/snapshots', payload)
}

export async function getMaterialSnapshot(snapshotId: string): Promise<SnapshotCreateResponse> {
  return api.get<SnapshotCreateResponse>(`/personal/materials/snapshots/${encodeURIComponent(snapshotId)}`)
}

export async function createWriting(payload: {
  client_request_id: string
  snapshot_id: string
  title?: string
}): Promise<CreateWritingResponse> {
  return api.post<CreateWritingResponse>('/personal/writings', payload)
}

export async function getWritingDetail(writingId: string): Promise<WritingDetail> {
  return api.get<WritingDetail>(`/personal/writings/${encodeURIComponent(writingId)}`)
}

export async function getWritingVersion(
  writingId: string,
  version: number
): Promise<WritingVersionResponse> {
  return api.get<WritingVersionResponse>(
    `/personal/writings/${encodeURIComponent(writingId)}/versions/${version}`
  )
}

export async function saveWritingOutline(
  writingId: string,
  payload: SaveOutlinePayload
): Promise<{ version: WritingVersion; replay?: boolean }> {
  return api.post(`/personal/writings/${encodeURIComponent(writingId)}/outline`, payload)
}

export async function confirmWritingOutline(
  writingId: string,
  version: number,
  clientRequestId: string
): Promise<{ confirmation: WritingDetail['confirmation']; replay?: boolean }> {
  return api.post(
    `/personal/writings/${encodeURIComponent(writingId)}/outline/${version}/confirm`,
    { client_request_id: clientRequestId }
  )
}

export async function saveWritingVersion(
  writingId: string,
  payload: SaveVersionPayload
): Promise<{ version: WritingVersion; replay?: boolean }> {
  return api.post(`/personal/writings/${encodeURIComponent(writingId)}/versions`, payload)
}

export async function getWritingSourceMap(
  writingId: string,
  version?: number
): Promise<{ items: Array<{ paragraph_id?: string | null; source_links: WritingSourceLink[] }> }> {
  return api.get(`/personal/writings/${encodeURIComponent(writingId)}/source-map`, {
    params: version === undefined ? {} : { version }
  })
}

export async function exportWriting(
  writingId: string,
  format: 'markdown' | 'json',
  version?: number
): Promise<Blob> {
  return api.get<Blob>(`/personal/writings/${encodeURIComponent(writingId)}/export`, {
    params: { format, ...(version === undefined ? {} : { version }) },
    responseType: 'blob',
    timeout: 120000
  })
}

/** 从 axios 错误中提取后端稳定错误码与中文消息。 */
export function normalizeWritingError(error: unknown): { code: string; message: string; status?: number } {
  const err = error as {
    response?: { status?: number; data?: { detail?: { code?: string; message?: string } | string } }
    message?: string
  }
  const status = err?.response?.status
  const detail = err?.response?.data?.detail
  if (detail && typeof detail === 'object') {
    return {
      status,
      code: detail.code || 'request_failed',
      message: detail.message || '请求失败'
    }
  }
  if (typeof detail === 'string' && detail) {
    return { status, code: 'request_failed', message: detail }
  }
  return { status, code: 'network_error', message: err?.message || '网络错误，请确认隔离后端已启动' }
}
