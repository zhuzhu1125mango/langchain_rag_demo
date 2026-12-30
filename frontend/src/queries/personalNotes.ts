import { api } from '@/utils/axios'

/**
 * P1-02 个人随笔正式 API 客户端（契约见 docs/design/personal-notes.md 与 backend/src/api/personal_notes.py）。
 *
 * 仅使用独立个人 JWT 身份；不调用模型/向量/Redis；所有写请求必须带 client_request_id。
 */

export type PersonalNoteDeleteState = 'active' | 'pending_cleanup' | 'deleted'

export interface PersonalNoteSummary {
  id: string
  space_key?: string
  title?: string | null
  event_time?: string
  timezone?: string
  tags?: string[]
  current_version?: number
  version?: number
  created_at?: string
  updated_at?: string
  delete_state: PersonalNoteDeleteState
  deleted_at?: string | null
}

export interface PersonalNoteMeta {
  id: string
  space_key: string
  current_version: number
  created_at?: string
  updated_at?: string
  delete_state: PersonalNoteDeleteState
}

export interface PersonalNoteRevisionFull {
  id: string
  note_id: string
  version: number
  parent_version?: number | null
  title?: string | null
  body: string
  event_time: string
  timezone: string
  tags: string[]
  source: string
  created_at?: string
}

export interface PersonalNoteRevisionSummary {
  version: number
  parent_version?: number | null
  title?: string | null
  event_time: string
  timezone: string
  tags: string[]
  source: string
  created_at?: string
  content_chars: number
}

export interface PersonalNoteActiveDetail {
  note: PersonalNoteMeta & { delete_state: 'active' }
  current_revision: PersonalNoteRevisionFull
  revisions: PersonalNoteRevisionSummary[]
}

export interface PersonalNotePendingDetail {
  note_id: string
  delete_state: 'pending_cleanup'
  deleted_at?: string | null
  version: number
}

export type PersonalNoteDetail = PersonalNoteActiveDetail | PersonalNotePendingDetail

export function isPendingDetail(detail: PersonalNoteDetail | null | undefined): detail is PersonalNotePendingDetail {
  return Boolean(
    detail &&
      'delete_state' in detail &&
      (detail as { delete_state?: string }).delete_state === 'pending_cleanup'
  )
}

export interface PersonalNotesListParams {
  cursor?: string
  limit?: number
  from?: string
  to?: string
  tz?: string
  tag?: string
  q?: string
  include_deleted?: boolean
}

export interface PersonalNotesListResponse {
  items: PersonalNoteSummary[]
  next_cursor: string | null
  tz: string
  range: { from?: string | null; to?: string | null }
}

export interface CreatePersonalNotePayload {
  client_request_id: string
  title?: string | null
  body: string
  event_time: string
  timezone: string
  tags?: string[]
  source?: 'create' | 'edit' | 'import'
}

export interface UpdatePersonalNotePayload {
  client_request_id: string
  expected_version: number
  title?: string | null
  body?: string
  event_time?: string
  timezone?: string
  tags?: string[]
}

export interface DeletePersonalNotePayload {
  client_request_id: string
  expected_version?: number
  permanent?: boolean
}

export interface PersonalNoteWriteResponse {
  note: PersonalNoteMeta
  revision: PersonalNoteRevisionFull
}

export interface PersonalNoteDeleteResponse {
  note_id: string
  delete_state: Exclude<PersonalNoteDeleteState, 'active'>
  purged?: boolean
  deleted_at?: string | null
}

export interface PersonalNotesApiError {
  status: number
  code: string
  message: string
  extra: Record<string, unknown>
}

function cleanParams(params?: PersonalNotesListParams): Record<string, unknown> | undefined {
  if (!params) return undefined
  const out: Record<string, unknown> = {}
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue
    out[key] = value
  }
  return out
}

export async function listPersonalNotes(params?: PersonalNotesListParams): Promise<PersonalNotesListResponse> {
  return api.get<PersonalNotesListResponse>('/personal/notes', { params: cleanParams(params) })
}

export async function getPersonalNote(noteId: string): Promise<PersonalNoteDetail> {
  return api.get<PersonalNoteDetail>(`/personal/notes/${encodeURIComponent(noteId)}`)
}

export async function getPersonalNoteRevision(noteId: string, version: number): Promise<PersonalNoteRevisionFull> {
  return api.get<PersonalNoteRevisionFull>(
    `/personal/notes/${encodeURIComponent(noteId)}/revisions/${encodeURIComponent(String(version))}`
  )
}

export async function createPersonalNote(payload: CreatePersonalNotePayload): Promise<PersonalNoteWriteResponse> {
  return api.post<PersonalNoteWriteResponse>('/personal/notes', payload)
}

export async function updatePersonalNote(
  noteId: string,
  payload: UpdatePersonalNotePayload
): Promise<PersonalNoteWriteResponse> {
  const response = await api.patch<PersonalNoteWriteResponse>(
    `/personal/notes/${encodeURIComponent(noteId)}`,
    payload
  )
  return response as unknown as PersonalNoteWriteResponse
}

export async function deletePersonalNote(
  noteId: string,
  payload: DeletePersonalNotePayload
): Promise<PersonalNoteDeleteResponse> {
  return api.delete<PersonalNoteDeleteResponse>(`/personal/notes/${encodeURIComponent(noteId)}`, {
    data: payload
  })
}

export type PersonalNoteAttachmentStatus = 'uploading' | 'active' | 'pending_cleanup' | 'deleted'

export interface PersonalNoteAttachment {
  id: string
  note_id: string
  status?: PersonalNoteAttachmentStatus
  mime_type?: string | null
  byte_size?: number | null
  thumb_byte_size?: number | null
  width?: number | null
  height?: number | null
  caption: string
  sort_order: number
  metadata_version: number
  created_at?: string | null
  updated_at?: string | null
  deleted_at?: string | null
}

export interface PersonalNoteAttachmentListResponse {
  items: PersonalNoteAttachment[]
}

export interface PersonalNoteAttachmentMutationResponse {
  attachment: PersonalNoteAttachment
}

export interface PersonalNoteAttachmentDeleteResponse {
  attachment_id: string
  status: 'pending_cleanup' | 'deleted'
  deleted_at?: string | null
  purged_at?: string | null
}

export interface PersonalNoteAttachmentCleanupResponse {
  attachment_id: string
  status: 'deleted' | 'pending_cleanup'
  purged_at?: string | null
  cleanup_attempts?: number
}

export interface UploadPersonalNoteAttachmentOptions {
  caption?: string
  clientRequestId: string
  signal?: AbortSignal
  onUploadProgress?: (progressEvent: { loaded: number; total?: number }) => void
}

export async function listPersonalNoteAttachments(
  noteId: string
): Promise<PersonalNoteAttachmentListResponse> {
  return api.get<PersonalNoteAttachmentListResponse>(
    `/personal/notes/${encodeURIComponent(noteId)}/attachments`
  )
}

export async function uploadPersonalNoteAttachment(
  noteId: string,
  file: File,
  options: UploadPersonalNoteAttachmentOptions
): Promise<PersonalNoteAttachmentMutationResponse> {
  const form = new FormData()
  form.append('file', file)
  form.append('client_request_id', options.clientRequestId)
  if (options.caption && options.caption.trim()) form.append('caption', options.caption.trim())
  return api.post<PersonalNoteAttachmentMutationResponse>(
    `/personal/notes/${encodeURIComponent(noteId)}/attachments`,
    form,
    {
      headers: { 'Content-Type': 'multipart/form-data' },
      signal: options.signal,
      onUploadProgress: options.onUploadProgress
    }
  )
}

export async function patchPersonalNoteAttachment(
  attachmentId: string,
  payload: {
    client_request_id: string
    expected_metadata_version: number
    caption?: string
    sort_order?: number
  }
): Promise<PersonalNoteAttachmentMutationResponse> {
  return api.patch<PersonalNoteAttachmentMutationResponse>(
    `/personal/attachments/${encodeURIComponent(attachmentId)}`,
    payload
  ) as unknown as PersonalNoteAttachmentMutationResponse
}

export async function reorderPersonalNoteAttachments(
  noteId: string,
  attachmentIds: string[],
  clientRequestId: string
): Promise<PersonalNoteAttachmentListResponse> {
  return api.post<PersonalNoteAttachmentListResponse>(
    `/personal/notes/${encodeURIComponent(noteId)}/attachments/reorder`,
    { client_request_id: clientRequestId, attachment_ids: attachmentIds }
  )
}

export async function deletePersonalNoteAttachment(
  attachmentId: string,
  clientRequestId: string
): Promise<PersonalNoteAttachmentDeleteResponse> {
  return api.delete<PersonalNoteAttachmentDeleteResponse>(
    `/personal/attachments/${encodeURIComponent(attachmentId)}`,
    { data: { client_request_id: clientRequestId } }
  )
}

export async function retryPersonalNoteAttachmentCleanup(
  attachmentId: string,
  clientRequestId: string
): Promise<PersonalNoteAttachmentCleanupResponse> {
  return api.post<PersonalNoteAttachmentCleanupResponse>(
    `/personal/attachments/${encodeURIComponent(attachmentId)}/cleanup/retry`,
    { client_request_id: clientRequestId }
  )
}

export async function fetchPersonalNoteAttachmentContent(
  attachmentId: string,
  variant: 'original' | 'thumb' = 'thumb',
  signal?: AbortSignal
): Promise<Blob> {
  return api.get<Blob>(`/personal/attachments/${encodeURIComponent(attachmentId)}/content`, {
    params: { variant },
    responseType: 'blob',
    signal
  })
}

export async function downloadPersonalNotesExport(
  format: 'json' | 'markdown',
  scope: 'library' = 'library'
): Promise<Blob> {
  // 整库导出显式声明 scope=library（后端拒绝在此接口导出选集）
  return api.get<Blob>('/personal/notes/export', {
    params: { format, scope },
    responseType: 'blob',
    timeout: 120000
  })
}

export interface MaterialSelectionParams {
  from?: string
  to?: string
  date?: string
  timezone?: string
  tags?: string[]
  tag_mode?: 'any' | 'all'
  q?: string
  include_note_ids?: string[]
  exclude_note_ids?: string[]
  order?: 'asc' | 'desc'
}

export interface MaterialItem {
  note_id: string
  title?: string | null
  body: string
  version: number
  event_time: string
  timezone: string
  tags: string[]
  word_count: number
  char_count: number
  non_ws_char_count: number
}

export interface MaterialPreviewResponse {
  mode: string
  export_scope: 'selection'
  filter_timezone: string
  filters: {
    date?: string | null
    from?: string | null
    to?: string | null
    timezone: string
    tags: string[]
    tag_mode: string
    q: string
  }
  excluded_note_ids: string[]
  item_count: number
  total_word_count: number
  total_char_count: number
  total_non_ws_char_count: number
  word_count_definition: string
  selection_sha256: string
  items: MaterialItem[]
}

export interface MaterialSelectionExportJson extends MaterialPreviewResponse {
  format: 'json'
  mode: 'material_selection'
  revisions_mode: 'current_only'
  exported_at: string
  user_id: string
}

export async function previewPersonalNoteMaterials(
  body: MaterialSelectionParams,
  signal?: AbortSignal
): Promise<MaterialPreviewResponse> {
  return api.post<MaterialPreviewResponse>('/personal/notes/material-preview', body, signal ? { signal } : undefined)
}

export interface MaterialSelectionExportParams extends MaterialSelectionParams {
  /** 必填：与上次成功预览返回的 selection_sha256 一致；服务端不一致返回 409 selection_changed。 */
  expected_selection_sha256: string
}

export async function downloadMaterialSelectionExport(
  format: 'json' | 'markdown',
  body: MaterialSelectionExportParams,
  signal?: AbortSignal
): Promise<Blob> {
  try {
    return await api.post<Blob>(`/personal/notes/material-export?format=${encodeURIComponent(format)}`, body, {
      responseType: 'blob',
      timeout: 120000,
      ...(signal ? { signal } : {})
    })
  } catch (error) {
    // responseType='blob' 时后端 JSON 错误体也是 Blob；解析回普通对象以便 normalizePersonalNotesError 读取 code/message
    const err = error as { response?: { status?: number; data?: unknown } }
    const data = err?.response?.data
    if (data instanceof Blob && typeof data.text === 'function') {
      try {
        const text = await data.text()
        const parsed = JSON.parse(text) as unknown
        const wrapped = new Error('material export request failed') as Error & {
          response?: { status?: number; data?: unknown }
        }
        wrapped.response = { status: err.response?.status, data: parsed }
        throw wrapped
      } catch (parseError) {
        if (parseError instanceof Error && parseError.message === 'material export request failed') {
          throw parseError
        }
      }
    }
    throw error
  }
}

/** 把 axios 错误归一为稳定的个人随笔错误结构（保留 409 冲突里的 current_version/updated_at）。 */
export function normalizePersonalNotesError(error: unknown): PersonalNotesApiError {
  const err = error as {
    response?: { status?: number; data?: { detail?: unknown } }
    message?: string
    code?: string
  }
  const status = Number(err?.response?.status || 0)
  const detailRaw = err?.response?.data?.detail
  let detail: Record<string, unknown> = {}
  if (detailRaw && typeof detailRaw === 'object' && !Array.isArray(detailRaw)) {
    detail = detailRaw as Record<string, unknown>
  } else if (typeof detailRaw === 'string') {
    detail = { message: detailRaw }
  }
  const code = typeof detail.code === 'string' && detail.code ? detail.code : status ? `http_${status}` : 'network_error'
  let message =
    typeof detail.message === 'string' && detail.message
      ? detail.message
      : status
        ? `请求失败（HTTP ${status}）`
        : err?.code === 'ECONNABORTED'
          ? '请求超时，请检查网络后重试'
          : '网络不可用，输入已保留，请稍后重试'
  if (status === 404 && !detail.message) message = '随笔不存在或已被彻底删除'
  if (status === 403) message = '个人随笔需要独立个人账号登录（JWT）；当前身份不可访问'
  if (status === 401) message = '登录状态已失效，请重新登录个人账号'
  const extra = { ...detail }
  delete extra.code
  delete extra.message
  return { status, code, message, extra }
}
