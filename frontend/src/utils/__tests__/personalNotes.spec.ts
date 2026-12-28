import { describe, expect, it } from 'vitest'
import type { PersonalNoteSummary } from '@/queries/personalNotes'
import {
  formatInstant,
  groupNotesByEventTime,
  isoToWallTime,
  normalizeTagClient,
  parseTagsInput,
  snapshotsEqual,
  splitParagraphs,
  wallTimeToUtcIso
} from '../personalNotes'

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
