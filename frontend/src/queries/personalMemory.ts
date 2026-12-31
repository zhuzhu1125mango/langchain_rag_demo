/**
 * B2b-04 已确认个人记忆（显式选择 / 使用范围预览 / 暂停 / 撤回）。
 *
 * 后端：backend/src/api/personal_memory_confirm.py，前缀 /personal/memory。
 * 安全边界：
 * - 只访问当前账号的已确认记忆条目（/items，默认 status=active）；
 * - 前端默认不勾选任何记忆，是否带入生成完全由用户显式选择；
 * - 撤回/暂停成功后以服务端返回与重新拉取为准，已撤回条目立即移出本次选择；
 * - 不声称数据库隔离，环境与隔离状态以 /api/config/info 服务端下发为准。
 */
import { api } from '@/utils/axios'
import { newClientRequestId, normalizeWritingError } from './personalWritings'

export type MemoryItemStatus = 'active' | 'paused' | 'withdrawn' | 'superseded' | string

export interface MemoryVersion {
  id?: string
  item_id?: string
  version?: number
  statement?: string
  event_time?: string | null
  valid_from?: string | null
  valid_to?: string | null
  confirmation_source?: string | null
  created_at?: string | null
  [key: string]: unknown
}

export interface MemorySourceState {
  note_id?: string
  note_title?: string
  note_version?: number | null
  available?: boolean
  lineage_status?: string
  quote?: string | null
  char_start?: number | null
  char_end?: number | null
  [key: string]: unknown
}

export interface MemoryItem {
  id: string
  kind?: string
  status: MemoryItemStatus
  /** 列表/详情中 current_version 可能是版本对象（服务端汇总），也可能是版本号。 */
  current_version?: number | MemoryVersion | null
  source_candidate_id?: string | null
  confirmed_at?: string | null
  withdrawn_at?: string | null
  created_at?: string | null
  updated_at?: string | null
  generation_eligible?: boolean
  eligibility_reasons?: string[]
  /** 仅详情接口返回来源状态。 */
  sources?: MemorySourceState[]
  [key: string]: unknown
}

export interface MemoryListResponse {
  items: MemoryItem[]
  next_cursor?: string | null
  as_of?: string | null
}

export interface MemoryListParams {
  status?: MemoryItemStatus
  cursor?: string | null
  limit?: number
  as_of?: string | null
}

export interface MemoryMutationOptions {
  clientRequestId?: string
  expectedVersion?: number | null
  reason?: string
}

function unwrapItem(data: unknown): MemoryItem {
  if (data && typeof data === 'object') {
    const record = data as Record<string, unknown>
    if (record.item && typeof record.item === 'object') return record.item as MemoryItem
    if (record.id) return record as MemoryItem
  }
  throw new Error('记忆条目响应格式无法识别')
}

/** 从条目中取当前版本对象（兼容 current_version 为数字的旧形态）。 */
export function memoryCurrentVersion(item: MemoryItem): MemoryVersion | null {
  const current = item.current_version
  if (current && typeof current === 'object') return current as MemoryVersion
  return null
}

export function memoryStatement(item: MemoryItem): string {
  return memoryCurrentVersion(item)?.statement?.trim() || '（该记忆条目暂无正文摘要）'
}

export function memoryVersionNumber(item: MemoryItem): number | null {
  const current = item.current_version
  if (current && typeof current === 'object') {
    return typeof current.version === 'number' ? current.version : null
  }
  return typeof current === 'number' ? current : null
}

export async function listMemoryItems(params: MemoryListParams = {}): Promise<MemoryListResponse> {
  const query: Record<string, string | number> = {}
  if (params.status) query.status = params.status
  if (params.cursor) query.cursor = params.cursor
  if (params.limit) query.limit = params.limit
  if (params.as_of) query.as_of = params.as_of
  const data = await api.get<MemoryListResponse>('/personal/memory/items', { params: query })
  return {
    items: Array.isArray(data?.items) ? data.items : [],
    next_cursor: data?.next_cursor ?? null,
    as_of: data?.as_of ?? null
  }
}

export async function getMemoryItem(itemId: string): Promise<MemoryItem> {
  const data = await api.get<unknown>(`/personal/memory/items/${encodeURIComponent(itemId)}`)
  const item = unwrapItem(data)
  // 后端详情（_item_detail）把来源状态放在 versions[].sources（当前版本），
  // 列表摘要不含 sources；这里归一化到顶层 sources 供面板直接展示。
  if (!Array.isArray(item.sources) && Array.isArray(item.versions)) {
    const versions = item.versions as Array<MemoryVersion & { sources?: MemorySourceState[] }>
    const currentNumber = memoryVersionNumber(item)
    const current =
      versions.find((version) => version.version === currentNumber) ?? versions[versions.length - 1]
    if (Array.isArray(current?.sources)) item.sources = current.sources
  }
  return item
}

export async function pauseMemoryItem(itemId: string, options: MemoryMutationOptions = {}): Promise<MemoryItem> {
  const data = await api.post<unknown>(`/personal/memory/items/${encodeURIComponent(itemId)}/pause`, {
    client_request_id: options.clientRequestId ?? newClientRequestId('mem-pause'),
    ...(options.expectedVersion != null ? { expected_version: options.expectedVersion } : {}),
    ...(options.reason ? { reason: options.reason } : {})
  })
  return unwrapItem(data)
}

export async function resumeMemoryItem(itemId: string, options: MemoryMutationOptions = {}): Promise<MemoryItem> {
  const data = await api.post<unknown>(`/personal/memory/items/${encodeURIComponent(itemId)}/resume`, {
    client_request_id: options.clientRequestId ?? newClientRequestId('mem-resume'),
    ...(options.expectedVersion != null ? { expected_version: options.expectedVersion } : {})
  })
  return unwrapItem(data)
}

export async function withdrawMemoryItem(itemId: string, options: MemoryMutationOptions = {}): Promise<MemoryItem> {
  const data = await api.post<unknown>(`/personal/memory/items/${encodeURIComponent(itemId)}/withdraw`, {
    client_request_id: options.clientRequestId ?? newClientRequestId('mem-withdraw'),
    ...(options.expectedVersion != null ? { expected_version: options.expectedVersion } : {}),
    ...(options.reason ? { reason: options.reason } : {})
  })
  return unwrapItem(data)
}

export { normalizeWritingError as normalizeMemoryError }
