import { describe, expect, it } from 'vitest'
import {
  buildTrialJournalCsv,
  daySummary,
  emptyTrialJournal,
  loadTrialJournal,
  recordSaveTiming,
  recordSaveTimingSafe,
  saveManualTrialDay,
  trialJournalKey
} from '@/utils/trialJournal'

function fakeStorage(): Storage {
  const m = new Map<string, string>()
  return {
    get length() { return m.size },
    clear: () => m.clear(),
    getItem: (k: string) => (m.has(k) ? m.get(k) as string : null),
    key: (i: number) => Array.from(m.keys())[i] ?? null,
    removeItem: (k: string) => { m.delete(k) },
    setItem: (k: string, v: string) => { m.set(k, v) }
  }
}

describe('七天试用本地自记工具（仅数字与评分，不含正文）', () => {
  it('自动记录耗时只写数字与计数，JSON 结构白名单严格受限', () => {
    const s = fakeStorage()
    recordSaveTiming(s, 'k', 812.4, 'success', '2026-12-29')
    recordSaveTiming(s, 'k', 1234.6, 'failed', '2026-12-29')
    const raw = s.getItem('k') || ''
    const parsed = JSON.parse(raw)
    expect(Object.keys(parsed).sort()).toEqual(['days', 'version'])
    const day = parsed.days['2026-12-29']
    expect(day.saveAttempts).toBe(2)
    expect(day.successCount).toBe(1)
    expect(day.durationsMs).toEqual([812, 1235])
    // 存储中不允许出现任何正文/标题/note_id 字段名
    for (const banned of ['body', 'title', 'note_id', 'tags', 'content']) {
      expect(raw).not.toContain(`"${banned}"`)
    }
    const sum = daySummary(loadTrialJournal(s, 'k').days['2026-12-29'])
    expect(sum.avgMs).toBe(1024)
    expect(sum.maxMs).toBe(1235)
  })

  it('账号 key 隔离且意愿/备注边界收敛、CSV 正确转义', () => {
    const s = fakeStorage()
    expect(trialJournalKey('uA')).not.toBe(trialJournalKey('uB'))
    saveManualTrialDay(s, trialJournalKey('uA'), { willingness: 4, dropReason: 'keyboard_focus', note: '键盘, "遮挡"\n换行' }, '2026-12-29')
    saveManualTrialDay(s, trialJournalKey('uA'), { note: '长'.repeat(150) }, '2026-12-30')
    const j = loadTrialJournal(s, trialJournalKey('uA'))
    expect(j.days['2026-12-29'].note).toContain('"遮挡"')
    expect(j.days['2026-12-30'].note.length).toBe(100)
    expect(loadTrialJournal(s, trialJournalKey('uB')).days).toEqual({})
    const csv = buildTrialJournalCsv(j)
    expect(csv.charCodeAt(0)).toBe(0xfeff)
    expect(csv).toContain('"键盘, ""遮挡""\n换行"')
    expect(csv.split('\r\n')[0]).toContain('avg_save_ms')
  })

  it('损坏 JSON 或 localStorage 抛错不向外传播异常', () => {
    const s = fakeStorage()
    s.setItem('bad', '{not-json')
    expect(loadTrialJournal(s, 'bad')).toEqual(emptyTrialJournal())
    const broken = { getItem: () => { throw new Error('denied') }, setItem: () => { throw new Error('full') } }
    expect(loadTrialJournal(broken, 'x')).toEqual(emptyTrialJournal())
    expect(() => recordSaveTiming(broken, 'x', 100, 'success')).not.toThrow()
    expect(() => recordSaveTimingSafe(120, 'success', 'u')).not.toThrow()
  })
})
