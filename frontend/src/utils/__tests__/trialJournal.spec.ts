import { afterEach, describe, expect, it } from 'vitest'
import {
  buildTrialJournalCsv,
  daySummary,
  emptyTrialJournal,
  isVolatileJournalStorage,
  loadTrialJournal,
  loadTrialJournalMerged,
  buildTrialJournalExportJson,
  recordSaveTiming,
  recordSaveTimingSafe,
  resolveTrialJournalStorage,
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
    // 默认 CSV 不含任何手动备注内容，两类耗时列分开命名
    const csv = buildTrialJournalCsv(j)
    expect(csv.charCodeAt(0)).toBe(0xfeff)
    expect(csv).not.toContain('键盘')
    expect(csv.split('\r\n')[0]).toContain('avg_save_request_ms')
    expect(csv.split('\r\n')[0]).toContain('avg_open_to_save_ms')
    // 显式选择才纳入备注
    const csvWithNote = buildTrialJournalCsv(j, { includeNote: true })
    expect(csvWithNote).toContain('"键盘, ""遮挡""\n换行"')
  })

  it('损坏 JSON 或 localStorage 抛错不向外传播异常', () => {
    const s = fakeStorage()
    s.setItem('bad', '{not-json')
    expect(loadTrialJournal(s, 'bad')).toEqual(emptyTrialJournal())
    const broken = { getItem: () => { throw new Error('denied') }, setItem: () => { throw new Error('full') } }
    expect(loadTrialJournal(broken, 'x')).toEqual(emptyTrialJournal())
    let r: { persisted: boolean } | undefined
    expect(() => { r = recordSaveTiming(broken, 'x', 100, 'success') }).not.toThrow()
    expect(r?.persisted).toBe(false)
    expect(() => recordSaveTimingSafe(120, 'success', 'u')).not.toThrow()
  })

  it('B1 存储写入失败：返回 persisted=false、保留会话内存记录可导出，且不报已持久化', () => {
    const memDisk = new Map<string, string>()
    const flaky = {
      getItem: (k: string) => (memDisk.get(k) ?? null),
      setItem: (k: string, v: string) => { memDisk.set(k, v) }
    }
    const key = trialJournalKey('u-storage')
    const first = saveManualTrialDay(flaky, key, { note: '已落盘', willingness: 4 }, '2026-12-28')
    expect(first.persisted).toBe(true)

    // 模拟 setItem 拒绝写入
    const origSet = flaky.setItem
    flaky.setItem = () => { throw new Error('QuotaExceededError') }
    const failRes = saveManualTrialDay(flaky, key, { note: '未落盘的内存备注' }, '2026-12-28')
    expect(failRes.persisted).toBe(false)
    expect(failRes.journal.days['2026-12-28'].note).toBe('未落盘的内存备注')
    // 磁盘仍是旧值（不含新备注），但合并镜像能读到新记录
    expect(flaky.getItem(key)).not.toContain('未落盘的内存备注')
    expect(loadTrialJournalMerged(flaky, key).days['2026-12-28'].note).toBe('未落盘的内存备注')
    expect(buildTrialJournalCsv(failRes.journal)).toContain('2026-12-28')
    flaky.setItem = origSet
  })

  it('B1 默认 JSON 导出剔除 note 字段，显式 includeNote=true 才保留；两类耗时分开统计', () => {
    const s = fakeStorage()
    recordSaveTiming(s, 'k', 800, 'success', '2026-12-29', 65000)
    saveManualTrialDay(s, 'k', { note: '手动敏感备注XYZ' }, '2026-12-29')
    const j = loadTrialJournal(s, 'k')
    expect(j.days['2026-12-29'].durationsMs).toEqual([800])
    expect(j.days['2026-12-29'].openToSaveDurationsMs).toEqual([65000])
    const sum = daySummary(j.days['2026-12-29'])
    expect(sum.avgMs).toBe(800)
    expect(sum.openToSaveAvgMs).toBe(65000)
    expect(JSON.stringify(buildTrialJournalExportJson(j))).not.toContain('手动敏感备注XYZ')
    expect(JSON.stringify(buildTrialJournalExportJson(j, { includeNote: true }))).toContain('手动敏感备注XYZ')
  })

  it('B1 迟到保存按指定发起日期与发起 scope 归属（不写入响应结束时的账号/次日）', () => {
    const s = fakeStorage()
    // 模拟 23:59:59 发起，00:00:02 完成：传入发起日 2026-12-28 与发起账号 scopeA
    const r = recordSaveTiming(s, trialJournalKey('scopeA'), 3000, 'success', '2026-12-28', 12000)
    expect(r.persisted).toBe(true)
    expect(r.journal.days['2026-12-28'].saveAttempts).toBe(1)
    expect(r.journal.days['2026-12-29']).toBeUndefined()
    expect(s.getItem(trialJournalKey('scopeB'))).toBeNull()
  })
})

describe('B2b 浏览器完全拒绝 localStorage 时的稳定会话存储', () => {
  const original = Object.getOwnPropertyDescriptor(window, 'localStorage')
  afterEach(() => {
    if (original) Object.defineProperty(window, 'localStorage', original)
    else delete (window as unknown as Record<string, unknown>).localStorage
  })

  it('resolveTrialJournalStorage 返回同一稳定的内存单例并标记不可持久化，保存→合并读取一致且按账号隔离', () => {
    Object.defineProperty(window, 'localStorage', {
      configurable: true,
      get() { throw new DOMException('Storage blocked', 'SecurityError') }
    })
    const r1 = resolveTrialJournalStorage()
    const r2 = resolveTrialJournalStorage()
    expect(r1.persistent).toBe(false)
    expect(r1.storage).toBe(r2.storage) // 稳定单例：不再每次新建 Map
    expect(isVolatileJournalStorage(r1.storage)).toBe(true)

    const keyA = trialJournalKey('b2b-unit-a')
    const keyB = trialJournalKey('b2b-unit-b')
    const saved = saveManualTrialDay(r1.storage, keyA, { willingness: 4, note: '内存备注' }, '2026-12-28')
    expect(saved.persisted).toBe(false) // 读回一致也不得报已持久化
    expect(loadTrialJournalMerged(r2.storage, keyA).days['2026-12-28'].note).toBe('内存备注')
    expect(loadTrialJournalMerged(r2.storage, keyB).days).toEqual({})

    // 自动耗时记录同样落到同一份内存存储
    expect(recordSaveTimingSafe(321, 'success', 'b2b-unit-a', { dateStr: '2026-12-28' })).toBe(false)
    const merged = loadTrialJournalMerged(resolveTrialJournalStorage().storage, keyA)
    expect(merged.days['2026-12-28'].durationsMs).toEqual([321])
    expect(merged.days['2026-12-28'].note).toBe('内存备注')
    expect(buildTrialJournalExportJson(merged).days['2026-12-28']).not.toHaveProperty('note')
    expect(buildTrialJournalCsv(merged)).toContain('2026-12-28')
  })

  it('正常可访问时返回真实 localStorage 且 persistent=true，普通对象存储不被误判为内存降级', () => {
    const r = resolveTrialJournalStorage()
    expect(r.persistent).toBe(true)
    expect(r.storage).toBe(localStorage)
    expect(isVolatileJournalStorage(fakeStorage())).toBe(false)
  })
})
