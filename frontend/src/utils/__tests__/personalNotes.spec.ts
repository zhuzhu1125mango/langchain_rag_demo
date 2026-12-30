import { describe, expect, it, vi } from 'vitest'
import type { PersonalNoteSummary } from '@/queries/personalNotes'
import {
  AttachmentBlobUrlManager,
  attachmentCaptionChanged,
  createAttachmentRequestId,
  formatAttachmentBytes,
  formatInstant,
  groupNotesByEventTime,
  isoToWallTime,
  moveAttachmentIds,
  moveAttachmentItems,
  normalizeAttachmentCaptionDraft,
  normalizeTagClient,
  parseTagsInput,
  reorderAttachmentIdsAt,
  snapshotsEqual,
  splitParagraphs,
  validateAttachmentFile,
  wallTimeToUtcIso
} from '../personalNotes'
import type { PersonalNoteAttachment } from '@/queries/personalNotes'

describe('personalNotes 纯函数', () => {
  it('标签规范化与后端一致：NFKC、去空白、小写、去重、最多 32 个', () => {
    expect(normalizeTagClient(' 周记 ')).toBe('周记')
    expect(normalizeTagClient('Alpha BETA')).toBe('alphabeta')
    expect(parseTagsInput('周记, 复盘，周记、灵感')).toEqual(['周记', '复盘', '灵感'])
  })

  it('时区 wall time 转 UTC 与反向可往返（含跨日/夏令时地区）', () => {
    const iso = wallTimeToUtcIso('2026-12-27T23:40', 'Asia/Shanghai')
    expect(iso).toBe('2026-12-27T15:40:00.000Z')
    expect(isoToWallTime(iso, 'Asia/Shanghai')).toBe('2026-12-27T23:40')
    const laSummer = wallTimeToUtcIso('2026-07-01T12:00', 'America/Los_Angeles')
    expect(isoToWallTime(laSummer, 'America/Los_Angeles')).toBe('2026-07-01T12:00')
    const laWinter = wallTimeToUtcIso('2026-12-01T12:00', 'America/Los_Angeles')
    expect(Math.abs(new Date(laSummer).getTime() - new Date(laWinter).getTime())).toBeGreaterThan(140 * 24 * 3600 * 1000)
  })

  it('时间线按实际事件时间稳定倒序，并按展示时区分组', () => {
    const items: PersonalNoteSummary[] = [
      { id: 'b', delete_state: 'active', event_time: '2026-12-27T22:10:00+08:00', timezone: 'Asia/Shanghai', title: 'B' },
      { id: 'a', delete_state: 'active', event_time: '2026-12-27T22:10:00+08:00', timezone: 'Asia/Shanghai', title: 'A' },
      { id: 'c', delete_state: 'active', event_time: '2026-12-27T23:40:00+08:00', timezone: 'Asia/Shanghai', title: 'C' },
      { id: 'la', delete_state: 'active', event_time: '2026-12-27T02:30:00+08:00', timezone: 'America/Los_Angeles', title: 'LA' }
    ]
    const groups = groupNotesByEventTime(items, 'Asia/Shanghai')
    const ordered = groups.flatMap((g) => g.items.map((i) => i.id))
    expect(ordered).toEqual(['c', 'b', 'a', 'la'])
    expect(groups[0].dateKey).toBe('2026-12-27')
    // 在洛杉矶时区查看：LA 的记录落到 12-26
    const groupsLa = groupNotesByEventTime(items, 'America/Los_Angeles')
    expect(groupsLa.some((g) => g.dateKey === '2026-12-26' && g.items.some((i) => i.id === 'la'))).toBe(true)
  })

  it('待清理条目按删除时间参与分组且无正文依赖', () => {
    const items: PersonalNoteSummary[] = [
      { id: 'p', delete_state: 'pending_cleanup', deleted_at: '2026-12-28T10:00:00+08:00', version: 2 },
      { id: 'a', delete_state: 'active', event_time: '2026-12-27T20:00:00+08:00', timezone: 'Asia/Shanghai' }
    ]
    const groups = groupNotesByEventTime(items, 'Asia/Shanghai')
    expect(groups[0].items[0].id).toBe('p')
    expect(groups[0].dateKey).toBe('2026-12-28')
    expect(groupNotesByEventTime(items, 'Asia/Shanghai', false).flatMap((g) => g.items).map((i) => i.id)).toEqual(['a'])
  })

  it('段落拆分保留原文字符范围用于来源定位', () => {
    const body = '第一段第一行\n第一段第二行\n\n第二段 😀 内容\n\n\n第三段'
    const parts = splitParagraphs(body)
    expect(parts.map((p) => p.text)).toEqual(['第一段第一行\n第一段第二行', '第二段 😀 内容', '第三段'])
    for (const part of parts) expect(body.slice(part.start, part.end)).toBe(part.text)
  })

  it('快照比较忽略时间毫秒内微小差异，可识别保存期间的新编辑', () => {
    const a = { title: '标题', body: '正文', event_time: '2026-12-27T15:40:00.000Z', timezone: 'Asia/Shanghai', tags: ['周记'] }
    const b = { ...a, event_time: '2026-12-27T15:40:00.800Z' }
    const c = { ...a, body: '正文 + 保存期间继续写' }
    expect(snapshotsEqual(a, b)).toBe(true)
    expect(snapshotsEqual(a, c)).toBe(false)
  })

  it('格式化展示时间', () => {
    expect(formatInstant('2026-12-27T15:40:00Z', 'Asia/Shanghai')).toContain('2026/12/27')
    expect(formatInstant(null, 'Asia/Shanghai')).toBe('未记录')
  })
})

describe('P1-04 图片附件纯函数', () => {
  it('校验客户端文件类型、空文件和 10MiB 上限', () => {
    expect(validateAttachmentFile({ type: 'image/png', size: 1024 })).toBeNull()
    expect(validateAttachmentFile({ type: 'image/jpeg', size: 10 * 1024 * 1024 })).toBeNull()
    expect(validateAttachmentFile({ type: 'image/gif', size: 10 })).toContain('JPEG')
    expect(validateAttachmentFile({ type: 'image/png', size: 0 })).toContain('为空')
    expect(validateAttachmentFile({ type: 'image/png', size: 10 * 1024 * 1024 + 1 })).toContain('10 MiB')
  })

  it('格式化字节并生成带前缀的幂等请求 ID', () => {
    expect(formatAttachmentBytes(0)).toBe('未知大小')
    expect(formatAttachmentBytes(2048)).toBe('2.0 KiB')
    expect(formatAttachmentBytes(2 * 1024 * 1024)).toBe('2.0 MiB')
    expect(createAttachmentRequestId('up')).toMatch(/^up-/)
  })

  it('上移/下移完整 ID 顺序，边界和未知 ID 返回 null 且不改原数组', () => {
    const ids = ['a', 'b', 'c']
    expect(moveAttachmentIds(ids, 'b', 'up')).toEqual(['b', 'a', 'c'])
    expect(moveAttachmentIds(ids, 'b', 'down')).toEqual(['a', 'c', 'b'])
    expect(moveAttachmentIds(ids, 'a', 'up')).toBeNull()
    expect(moveAttachmentIds(ids, 'c', 'down')).toBeNull()
    expect(moveAttachmentIds(ids, 'missing', 'up')).toBeNull()
    expect(ids).toEqual(['a', 'b', 'c'])
  })

  it('按附件对象移动并保持对象引用，支持拖拽重排', () => {
    const items: PersonalNoteAttachment[] = [
      { id: 'a', note_id: 'n1', caption: 'A', sort_order: 0, metadata_version: 1 },
      { id: 'b', note_id: 'n1', caption: 'B', sort_order: 1, metadata_version: 1 },
      { id: 'c', note_id: 'n1', caption: 'C', sort_order: 2, metadata_version: 1 }
    ]
    const moved = moveAttachmentItems(items, 'c', 'up')
    expect(moved?.map((item) => item.id)).toEqual(['a', 'c', 'b'])
    expect(moved?.[1]).toBe(items[2])
    expect(reorderAttachmentIdsAt(['a', 'b', 'c'], 0, 2)).toEqual(['b', 'c', 'a'])
    expect(reorderAttachmentIdsAt(['a', 'b', 'c'], 1, 1)).toBeNull()
  })

  it('caption 脏检查会 trim，草稿截断到 200 字符', () => {
    const item = { id: 'a', caption: '说明' } as PersonalNoteAttachment
    expect(attachmentCaptionChanged(item, '  说明  ')).toBe(false)
    expect(attachmentCaptionChanged(item, '新说明')).toBe(true)
    expect(normalizeAttachmentCaptionDraft('x'.repeat(240))).toHaveLength(200)
  })

  it('Blob URL 管理器在替换和全部释放时 revoke', () => {
    const createSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:test')
    const revokeSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    const manager = new AttachmentBlobUrlManager()
    const blob = new Blob(['synthetic'])
    manager.acquire('thumb-1', blob)
    manager.acquire('thumb-1', blob)
    expect(createSpy).toHaveBeenCalledTimes(2)
    expect(revokeSpy).toHaveBeenCalledTimes(1)
    manager.acquire('thumb-2', blob)
    manager.revokeAll()
    expect(revokeSpy).toHaveBeenCalledTimes(3)
    expect(manager.size).toBe(0)
    createSpy.mockRestore()
    revokeSpy.mockRestore()
  })
})
