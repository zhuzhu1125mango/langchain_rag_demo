import type { PersonalNoteAttachment, PersonalNoteSummary } from '@/queries/personalNotes'
import { generateId } from '@/utils/id'

/** P1-02 个人随笔展示与状态辅助（纯函数，便于单测；不复制后端归因/权限）。 */

export const ATTACHMENT_MAX_BYTES = 10 * 1024 * 1024
export const ATTACHMENT_MAX_CAPTION_LENGTH = 200
export const ATTACHMENT_ACCEPTED_MIME_TYPES = ['image/jpeg', 'image/png', 'image/webp'] as const

export interface AttachmentFileLike {
  name?: string
  type: string
  size: number
}

/** 客户端前置校验；服务端仍会做魔数、像素、解码和大小复核。 */
export function validateAttachmentFile(file: AttachmentFileLike): string | null {
  if (!file || file.size <= 0) return '图片文件为空，请重新选择'
  if (file.size > ATTACHMENT_MAX_BYTES) return '图片不能超过 10 MiB'
  if (!ATTACHMENT_ACCEPTED_MIME_TYPES.includes(file.type as (typeof ATTACHMENT_ACCEPTED_MIME_TYPES)[number])) {
    return '仅支持 JPEG、PNG、WebP 静态图片'
  }
  return null
}

export function formatAttachmentBytes(bytes?: number | null): string {
  const value = Number(bytes || 0)
  if (!Number.isFinite(value) || value <= 0) return '未知大小'
  if (value < 1024) return `${value} B`
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KiB`
  return `${(value / (1024 * 1024)).toFixed(1)} MiB`
}

export function createAttachmentRequestId(prefix = 'att'): string {
  return `${prefix}-${generateId()}`.slice(0, 64)
}

/** 计算上移/下移后的完整 ID 顺序；边界或未知 ID 返回 null，不修改原数组。 */
export function moveAttachmentIds(ids: readonly string[], attachmentId: string, direction: 'up' | 'down'): string[] | null {
  const index = ids.indexOf(attachmentId)
  if (index < 0) return null
  const target = direction === 'up' ? index - 1 : index + 1
  if (target < 0 || target >= ids.length) return null
  const next = [...ids]
  const [current] = next.splice(index, 1)
  if (current === undefined) return null
  next.splice(target, 0, current)
  return next
}

export function moveAttachmentItems(
  items: readonly PersonalNoteAttachment[],
  attachmentId: string,
  direction: 'up' | 'down'
): PersonalNoteAttachment[] | null {
  const ids = items.map((item) => item.id)
  const nextIds = moveAttachmentIds(ids, attachmentId, direction)
  if (!nextIds) return null
  const byId = new Map(items.map((item) => [item.id, item]))
  return nextIds.map((id) => byId.get(id)).filter((item): item is PersonalNoteAttachment => Boolean(item))
}

export function reorderAttachmentIdsAt(
  ids: readonly string[],
  fromIndex: number,
  toIndex: number
): string[] | null {
  if (
    !Number.isInteger(fromIndex) ||
    !Number.isInteger(toIndex) ||
    fromIndex < 0 ||
    toIndex < 0 ||
    fromIndex >= ids.length ||
    toIndex >= ids.length ||
    fromIndex === toIndex
  ) {
    return null
  }
  const next = [...ids]
  const [moved] = next.splice(fromIndex, 1)
  if (moved === undefined) return null
  next.splice(toIndex, 0, moved)
  return next
}

export function attachmentCaptionChanged(item: PersonalNoteAttachment, draft: string): boolean {
  return (draft || '').trim() !== (item.caption || '')
}

export function normalizeAttachmentCaptionDraft(value: string): string {
  return value.slice(0, ATTACHMENT_MAX_CAPTION_LENGTH)
}

/** 统一管理授权 Blob URL，确保切号、关闭预览、离页时释放。 */
export class AttachmentBlobUrlManager {
  private readonly urls = new Map<string, string>()

  acquire(key: string, blob: Blob): string {
    this.revoke(key)
    const url = URL.createObjectURL(blob)
    this.urls.set(key, url)
    return url
  }

  revoke(key: string): void {
    const url = this.urls.get(key)
    if (url) {
      URL.revokeObjectURL(url)
      this.urls.delete(key)
    }
  }

  revokeAll(): void {
    for (const url of this.urls.values()) URL.revokeObjectURL(url)
    this.urls.clear()
  }

  get size(): number {
    return this.urls.size
  }
}

/** P1-02 个人随笔展示与状态辅助（纯函数，便于单测；不复制后端归因/权限）。 */

export interface DraftSnapshot {
  title: string | null
  body: string
  event_time: string
  timezone: string
  tags: string[]
}

export function deviceTimezone(): string {
  try {
    const tz = Intl.DateTimeFormat().resolvedOptions().timeZone
    return tz || 'UTC'
  } catch {
    return 'UTC'
  }
}

export function normalizeTagClient(value: string): string {
  return value.normalize('NFKC').replace(/\s+/g, '').toLowerCase().slice(0, 32)
}

export function parseTagsInput(input: string): string[] {
  const result: string[] = []
  for (const raw of input.split(/[,，、\n]/)) {
    const tag = normalizeTagClient(raw)
    if (tag && !result.includes(tag)) result.push(tag)
    if (result.length >= 32) break
  }
  return result
}

export function formatTagsInput(tags: string[] | undefined | null): string {
  return (tags || []).join(', ')
}

function tzOffsetMs(date: Date, timeZone: string): number {
  const formatter = new Intl.DateTimeFormat('en-US', {
    timeZone,
    hourCycle: 'h23',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit'
  })
  const parts: Record<string, string> = {}
  for (const part of formatter.formatToParts(date)) {
    if (part.type !== 'literal') parts[part.type] = part.value
  }
  const asUtc = Date.UTC(
    Number(parts.year),
    Number(parts.month) - 1,
    Number(parts.day),
    Number(parts.hour),
    Number(parts.minute),
    Number(parts.second)
  )
  return asUtc - date.getTime()
}

/** 将某时区的本地 wall time（YYYY-MM-DDTHH:mm）转为 UTC ISO 瞬时；处理夏令时切换。 */
export function wallTimeToUtcIso(wall: string, timeZone: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(wall.trim())
  if (!match) return new Date().toISOString()
  const [, y, mo, d, h, mi] = match
  const guess = Date.UTC(Number(y), Number(mo) - 1, Number(d), Number(h), Number(mi), 0)
  try {
    const offset1 = tzOffsetMs(new Date(guess), timeZone)
    let ts = guess - offset1
    const offset2 = tzOffsetMs(new Date(ts), timeZone)
    if (offset2 !== offset1) ts = guess - offset2
    return new Date(ts).toISOString()
  } catch {
    return new Date(guess).toISOString()
  }
}

export function isoToWallTime(iso: string | null | undefined, timeZone: string): string {
  const date = iso ? new Date(iso) : new Date()
  if (Number.isNaN(date.getTime())) return ''
  try {
    const formatter = new Intl.DateTimeFormat('en-CA', {
      timeZone,
      hourCycle: 'h23',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit'
    })
    const parts: Record<string, string> = {}
    for (const part of formatter.formatToParts(date)) {
      if (part.type !== 'literal') parts[part.type] = part.value
    }
    return `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}`
  } catch {
    const pad = (n: number) => String(n).padStart(2, '0')
    return `${date.getUTCFullYear()}-${pad(date.getUTCMonth() + 1)}-${pad(date.getUTCDate())}T${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}`
  }
}

export function formatInstant(
  iso: string | null | undefined,
  timeZone: string,
  options: Intl.DateTimeFormatOptions = {}
): string {
  const date = iso ? new Date(iso) : null
  if (!date || Number.isNaN(date.getTime())) return '未记录'
  try {
    return new Intl.DateTimeFormat('zh-CN', {
      timeZone,
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      hourCycle: 'h23',
      ...options
    }).format(date)
  } catch {
    return date.toISOString()
  }
}

export function formatDateKey(iso: string, timeZone: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return 'unknown'
  try {
    const parts = new Intl.DateTimeFormat('en-CA', {
      timeZone,
      year: 'numeric',
      month: '2-digit',
      day: '2-digit'
    }).formatToParts(date)
    const map: Record<string, string> = {}
    for (const part of parts) if (part.type !== 'literal') map[part.type] = part.value
    return `${map.year}-${map.month}-${map.day}`
  } catch {
    return date.toISOString().slice(0, 10)
  }
}

export function formatDateLabel(dateKey: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dateKey)
  if (!match) return dateKey
  return `${Number(match[1])} 年 ${Number(match[2])} 月 ${Number(match[3])} 日`
}

export interface TimelineGroup {
  dateKey: string
  label: string
  items: PersonalNoteSummary[]
}

/** 按实际事件时间稳定倒序（时间相同按 id 倒序，与后端一致），再按展示时区分组。 */
export function groupNotesByEventTime(
  items: PersonalNoteSummary[],
  timeZone: string,
  includePending = true
): TimelineGroup[] {
  const usable = items.filter((item) => {
    if (item.delete_state === 'pending_cleanup') {
      if (!includePending) return false
      const fallback = item.deleted_at || item.updated_at || item.event_time
      return Boolean(fallback)
    }
    return typeof item.event_time === 'string' && item.event_time.length > 0
  })
  const sorted = [...usable].sort((a, b) => {
    const aTime = new Date(
      a.delete_state === 'pending_cleanup' ? a.deleted_at || a.updated_at || '' : a.event_time || ''
    ).getTime()
    const bTime = new Date(
      b.delete_state === 'pending_cleanup' ? b.deleted_at || b.updated_at || '' : b.event_time || ''
    ).getTime()
    const diff = (Number.isNaN(bTime) ? 0 : bTime) - (Number.isNaN(aTime) ? 0 : aTime)
    if (diff !== 0) return diff
    return b.id.localeCompare(a.id)
  })
  const groups: TimelineGroup[] = []
  for (const item of sorted) {
    const anchor =
      item.delete_state === 'pending_cleanup'
        ? item.deleted_at || item.updated_at || new Date().toISOString()
        : (item.event_time as string)
    const dateKey = formatDateKey(anchor, timeZone)
    let group = groups.find((entry) => entry.dateKey === dateKey)
    if (!group) {
      group = { dateKey, label: formatDateLabel(dateKey), items: [] }
      groups.push(group)
    }
    group.items.push(item)
  }
  return groups
}

export interface ParagraphSlice {
  index: number
  text: string
  start: number
  end: number
}

/** 拆分阅读段落并保留原文中的字符范围，用于来源定位（note_id@version + 字符范围）。 */
export function splitParagraphs(body: string): ParagraphSlice[] {
  const slices: ParagraphSlice[] = []
  const regex = /[^\n]+(?:\n(?![ \t]*\n)[^\n]+)*/g
  let match: RegExpExecArray | null
  let index = 0
  while ((match = regex.exec(body)) !== null) {
    const raw = match[0]
    const leading = raw.length - raw.trimStart().length
    const trimmed = raw.trim()
    if (!trimmed) continue
    const start = match.index + leading
    slices.push({ index, text: trimmed, start, end: start + trimmed.length })
    index += 1
  }
  return slices
}

export function snapshotsEqual(a: DraftSnapshot | null, b: DraftSnapshot | null): boolean {
  if (!a && !b) return true
  if (!a || !b) return false
  return (
    (a.title || null) === (b.title || null) &&
    a.body === b.body &&
    Math.abs(new Date(a.event_time).getTime() - new Date(b.event_time).getTime()) < 1000 &&
    a.timezone === b.timezone &&
    a.tags.length === b.tags.length &&
    a.tags.every((tag, idx) => tag === b.tags[idx])
  )
}
