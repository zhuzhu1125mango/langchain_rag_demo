import { api } from '@/utils/axios'

/**
 * P3a/B2a 个人写作持久化正式 API 客户端。
 *
 * 契约对应 backend/src/api/personal_writings.py 与 personal_memory.py：
 * - 仅使用个人 JWT（axios 拦截器对 /personal/ 路径只发 Bearer）；
 * - 所有写请求带 client_request_id 幂等键；
 * - B2b-03 封装生成批次提交/轮询/取消（离线 mock 单测，真实模型调用由后端开关与 B2a 联调控制）；
 * - 真实接口与 components/personal-creation/mockCreation.ts 的合成演示数据严格分离。
 */

/** B2b-02 角色白名单：heading / paragraph / quote；保留 string 兼容后端扩展字段。 */
export type WritingParagraphRole = 'heading' | 'paragraph' | 'quote' | (string & {})

export interface WritingParagraph {
  paragraph_id?: string
  role: WritingParagraphRole
  text: string
  provenance?: 'auto_heading' | 'auto_excerpt' | 'rewritten_pending_review' | 'user' | 'user_stated' | string
  review?: { status?: string; reason?: string; evidence_detached?: boolean } | null
  source_links?: WritingSourceLink[]
  /** B2b：生成草稿段落自带的引用（结构同 source link，含只读 quote）。 */
  citations?: WritingSourceLink[]
  /**
   * R20：逐段采纳时实际所选草稿版本的服务端版本 ID（权威来源定位）。
   * 由面板按用户点选的变体/草稿行写入，禁止用 parent_version_id 或最大版本号猜测。
   * 仅随保存载荷的段落对象发送；不发送客户端 quote/citation 作为权威。
   */
  source_version_id?: string | null
  /** R20：来源草稿版本号（仅本地台账/展示，不进入保存载荷）。 */
  source_version_no?: number | null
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
  /** 兼容旧后端/拦截响应可能使用 version_id 字段。 */
  version_id?: string | null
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
  /** B2b 生成稿顶层状态（ok/partial/refused）与缺失要点/警告。 */
  status?: string | null
  warnings?: string[]
  missing_points?: string[]
  created_at?: string
}

/** 从版本对象中取稳定版本 ID，兼容 id / version_id / versionId 三种字段；空串视为缺失。 */
export function pickVersionId(version: Partial<WritingVersion> | null | undefined): string | null {
  if (!version) return null
  const candidates = [
    version.id,
    version.version_id,
    (version as { versionId?: string }).versionId
  ]
  for (const candidate of candidates) {
    if (typeof candidate === 'string' && candidate.trim()) return candidate
    if (typeof candidate === 'number' && Number.isFinite(candidate)) return String(candidate)
  }
  return null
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
    derived_cleanup_attempts?: number
    derived_cleanup_last_error?: string | null
    derived_cleaned_at?: string | null
    derived_cleanup_detail?: Record<string, unknown> | null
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
  /** B2b：详情接口可能返回最近非终态生成批次，便于刷新恢复。 */
  active_batch?: GenerateBatch | null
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

export interface WritingListItem {
  id: string
  title?: string | null
  status: string
  current_version: number
  latest_outline_version?: number | null
  /** #154：最近人工定稿版本号与行 ID（可能为 null）。 */
  latest_final_version?: number | null
  latest_final_version_id?: string | null
  has_final?: boolean
  has_confirmation?: boolean
  derived_cleanup_status?: string
  preservation_decision?: string | null
  warning?: string | null
  created_at?: string
  updated_at?: string
  [key: string]: unknown
}

export interface WritingListResponse {
  items: WritingListItem[]
  next_cursor: string | null
  page?: { limit?: number; cursor?: string | null; next_cursor?: string | null }
  filters?: Record<string, unknown>
}

export type WritingListSort = 'updated_desc' | 'created_desc' | 'title_asc'

export interface ListWritingsParams {
  cursor?: string
  limit?: number
  status?: 'draft' | 'ready' | 'archived' | string
  /** 标题搜索（#154 服务端已支持，最长 100 字符）。 */
  q?: string
  sort?: WritingListSort
  /** 是否存在 final 版本：true 仅定稿、false 仅草稿。 */
  has_final?: boolean
}

export async function listWritings(params?: ListWritingsParams): Promise<WritingListResponse> {
  const query: Record<string, unknown> = {}
  if (params?.cursor) query.cursor = params.cursor
  if (params?.limit !== undefined) query.limit = params.limit
  if (params?.status) query.status = params.status
  if (params?.q) query.q = params.q
  if (params?.sort) query.sort = params.sort
  if (params?.has_final !== undefined) query.has_final = params.has_final
  return api.get<WritingListResponse>('/personal/writings', { params: query })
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

export interface WritingSourceMapItem {
  paragraph_index?: number
  paragraph_id?: string | null
  source_links: WritingSourceLink[]
}

export interface WritingSourceMapResponse {
  version?: number
  items: WritingSourceMapItem[]
}

export async function getWritingSourceMap(
  writingId: string,
  version?: number
): Promise<WritingSourceMapResponse> {
  return api.get<WritingSourceMapResponse>(
    `/personal/writings/${encodeURIComponent(writingId)}/source-map`,
    {
      params: version === undefined ? {} : { version }
    }
  )
}

export type DerivedCleanupDecision = 'purge_auto' | 'keep_independent'

export interface DerivedCleanupResponse {
  writing: WritingDetail['writing']
  decision?: DerivedCleanupDecision
  replay?: boolean
}

/** 来源失效后的派生内容处理：purge_auto 清除自动摘录；keep_independent 显式保留为独立稿。 */
export async function decideDerivedCleanup(
  writingId: string,
  payload: {
    decision: DerivedCleanupDecision
    client_request_id: string
    /** keep_independent 必须显式确认风险警示（R7 契约）。 */
    acknowledge_risk?: boolean
  }
): Promise<DerivedCleanupResponse> {
  return api.post<DerivedCleanupResponse>(
    `/personal/writings/${encodeURIComponent(writingId)}/derived-cleanup`,
    payload
  )
}

/**
 * R7：来源失效且服务端允许时，仅以用户手写内容创建独立手稿，
 * 原来源正文不带入新稿。响应字段做容错（writing / writing_id / version）。
 */
export interface RecoverManualResponse {
  writing?: WritingDetail['writing']
  writing_id?: string
  version?: WritingVersion
  version_id?: string
  replay?: boolean
  notice?: string
}

export async function recoverManualCleanup(
  writingId: string,
  payload: { client_request_id: string; confirm: true }
): Promise<RecoverManualResponse> {
  return api.post<RecoverManualResponse>(
    `/personal/writings/${encodeURIComponent(writingId)}/derived-cleanup/recover-manual`,
    payload
  )
}

/** 清理任务失败后重试（服务端在提交后执行最小清理）。 */
export async function retryDerivedCleanup(writingId: string): Promise<DerivedCleanupResponse> {
  return api.post<DerivedCleanupResponse>(
    `/personal/writings/${encodeURIComponent(writingId)}/derived-cleanup/retry`,
    {}
  )
}

/** #154：清理影响预览（只读，不触发写入）。 */
export interface DerivedCleanupPreview {
  writing_id: string
  status?: string
  source_valid?: boolean
  invalid_reason?: string | null
  preservation_decision?: string | null
  preserved_with_risk_warning?: boolean
  warning?: string | null
  counts?: {
    versions?: number
    auto_paragraphs?: number
    handwritten_paragraphs?: number
    source_links?: number
  }
  requires_explicit_decision?: boolean
  available_actions?: Array<'retry' | 'purge_auto' | 'keep_independent' | string>
}

export async function getDerivedCleanupPreview(writingId: string): Promise<DerivedCleanupPreview> {
  return api.get<DerivedCleanupPreview>(
    `/personal/writings/${encodeURIComponent(writingId)}/derived-cleanup/preview`
  )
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

// ---------------------------------------------------------------------------
// B2b-03 模拟生成批次（默认关闭；仅合成环境，不调用真实模型）
// 契约：.local/project-assistant/v2-next/b2b00/API-CONTRACT.md
// ---------------------------------------------------------------------------

export type GenerateVariant = 'original_voice' | 'literary_prose' | string

export type GenerateBatchStatus =
  | 'pending'
  | 'running'
  | 'succeeded'
  | 'failed'
  | 'cancelled'
  | 'invalidated'
  | 'refused'
  | string

export interface GenerateProgress {
  stage?: string
  done?: number
  total?: number
  message_code?: string
  [key: string]: unknown
}

export interface GenerateBatch {
  id: string
  writing_id?: string
  client_request_id?: string
  status: GenerateBatchStatus
  /** 服务端别名，如 succeeded -> completed。 */
  status_alias?: string | null
  snapshot_id?: string | null
  outline_version_id?: string | null
  outline_sha256?: string | null
  variants?: GenerateVariant[]
  model_route_id?: string | null
  cancelable?: boolean
  progress?: GenerateProgress | null
  attempt_count?: number
  error_code?: string | null
  error_message?: string | null
  retry_after_seconds?: number | null
  token_usage?: Record<string, number> | null
  started_at?: string | null
  completed_at?: string | null
  created_at?: string | null
  cancel_requested_at?: string | null
  cancelled_at?: string | null
  /** 409 generation_in_progress 时可能随错误 detail 返回。 */
  poll_url?: string | null
  /** 终态批次摘要可能内嵌 versions_summary（建批后错误，如 503 failed 批次）。 */
  versions_summary?: WritingVersionSummary[]
  /** B2b-01：输出校验错误字段名/枚举（PR1 恒为空数组，PR2 填充，前端不依赖其非空）。 */
  validation_errors?: string[]
  [key: string]: unknown
}

export interface GenerationBatchResponse {
  batch: GenerateBatch
  versions_summary?: WritingVersionSummary[]
  source_availability?: { total: number; available: number; unavailable: number } | null
  replay?: boolean
  /** B2b-02：响应顶层冗余的安全校验错误码（与 batch/progress 三处并集）。 */
  validation_errors?: string[]
}

export interface GenerateWritingPayload {
  client_request_id: string
  snapshot_id: string
  outline_version_id: string
  outline_sha256: string
  variants?: GenerateVariant[]
  model_route?: string
  idempotency_scope?: string
  estimated_max_tokens?: number
}

export async function generateWriting(
  writingId: string,
  payload: GenerateWritingPayload
): Promise<GenerationBatchResponse> {
  return api.post<GenerationBatchResponse>(
    `/personal/writings/${encodeURIComponent(writingId)}/generate`,
    payload
  )
}

/** 轮询批次：优先规范化路径，旧后端兼容 /generate/{batchId} 别名（仅 404 时回退）。 */
export async function getGenerationBatch(
  writingId: string,
  batchId: string
): Promise<GenerationBatchResponse> {
  const base = `/personal/writings/${encodeURIComponent(writingId)}/generation-batches/${encodeURIComponent(batchId)}`
  try {
    return await api.get<GenerationBatchResponse>(base)
  } catch (error) {
    const status = (error as { response?: { status?: number } })?.response?.status
    if (status !== 404) throw error
    return api.get<GenerationBatchResponse>(
      `/personal/writings/${encodeURIComponent(writingId)}/generate/${encodeURIComponent(batchId)}`
    )
  }
}

export async function listGenerationBatches(
  writingId: string
): Promise<{ items: GenerateBatch[]; next_cursor?: string | null; limit?: number; count?: number }> {
  return api.get(`/personal/writings/${encodeURIComponent(writingId)}/generation-batches`)
}

export async function cancelGenerationBatch(
  writingId: string,
  batchId: string,
  clientRequestId: string,
  reason = 'user_requested'
): Promise<GenerationBatchResponse> {
  return api.post<GenerationBatchResponse>(
    `/personal/writings/${encodeURIComponent(writingId)}/generation-batches/${encodeURIComponent(batchId)}/cancel`,
    { client_request_id: clientRequestId, reason }
  )
}

/** 从 axios 错误中提取后端稳定错误码与中文消息；rawDetail 保留 409 决策载荷。 */
export function normalizeWritingError(error: unknown): {
  code: string
  message: string
  status?: number
  rawDetail?: unknown
} {
  const err = error as {
    response?: { status?: number; data?: { detail?: { code?: string; message?: string } | string } }
    message?: string
  }
  const status = err?.response?.status
  const detail = err?.response?.data?.detail
  if (detail && typeof detail === 'object') {
    const detailObject = detail as { code?: string; message?: string }
    return {
      status,
      code: detailObject.code || 'request_failed',
      message: detailObject.message || '请求失败',
      rawDetail: detail
    }
  }
  if (typeof detail === 'string' && detail) {
    return { status, code: 'request_failed', message: detail, rawDetail: detail }
  }
  return { status, code: 'network_error', message: err?.message || '网络错误，请确认当前服务已启动' }
}
