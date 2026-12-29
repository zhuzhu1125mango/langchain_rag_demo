/**
 * P1-03 七天试用本地自记（仅本机 localStorage，绝不上传服务端）。
 *
 * 隐私边界：只保存数字耗时（ms）、计数、固定原因代码、1–5 意愿分与用户手写的短备注；
 * 绝不保存 note_id、标题、正文、标签或导出内容。不同登录账号按 scope 分键隔离。
 */

export type SaveTrialOutcome = 'success' | 'failed' | 'conflict'

export interface TrialDayRecord {
  date: string
  durationsMs: number[]
  saveAttempts: number
  successCount: number
  dropReason: string
  willingness: number | null
  continueTomorrow: boolean | null
  note: string
  updatedAt: string
}

export interface TrialJournal {
  version: 1
  days: Record<string, TrialDayRecord>
}

const MAX_DURATIONS_PER_DAY = 200
const MAX_NOTE_LEN = 100

export const TRIAL_DROP_REASONS: Array<{ value: string; label: string }> = [
  { value: '', label: '无放弃（今天都在用）' },
  { value: 'hard_to_find', label: '找不到入口或功能不明显' },
  { value: 'keyboard_focus', label: '手机键盘遮挡或焦点跳动' },
  { value: 'save_failed', label: '保存失败、超时或网络不可用' },
  { value: 'conflict', label: '多设备/版本冲突不会处理' },
  { value: 'no_time_or_forgot', label: '忘记记录或当天时间不够' },
  { value: 'other', label: '其他（可在脱敏备注写现象）' }
]

export function trialJournalKey(scope: string | null | undefined): string {
  return `p1_03_trial_journal_v1:${scope || 'local'}`
}

export function localDateKey(now: Date = new Date()): string {
  const y = now.getFullYear()
  const m = String(now.getMonth() + 1).padStart(2, '0')
  const d = String(now.getDate()).padStart(2, '0')
  return `${y}-${m}-${d}`
}

function blankDay(date: string): TrialDayRecord {
  return {
    date,
    durationsMs: [],
    saveAttempts: 0,
    successCount: 0,
    dropReason: '',
    willingness: null,
    continueTomorrow: null,
    note: '',
    updatedAt: new Date().toISOString()
  }
}

export function emptyTrialJournal(): TrialJournal {
  return { version: 1, days: {} }
}

type ReadableStorage = Pick<Storage, 'getItem' | 'setItem'>

export function loadTrialJournal(storage: ReadableStorage, key: string): TrialJournal {
  try {
    const raw = storage.getItem(key)
    if (!raw) return emptyTrialJournal()
    const parsed = JSON.parse(raw) as Partial<TrialJournal>
    if (!parsed || typeof parsed !== 'object' || !parsed.days || typeof parsed.days !== 'object') {
      return emptyTrialJournal()
    }
    const clean: Record<string, TrialDayRecord> = {}
    for (const [dayKey, rawDay] of Object.entries(parsed.days)) {
      if (!rawDay || typeof rawDay !== 'object') continue
      const d = rawDay as Partial<TrialDayRecord>
      clean[dayKey] = {
        ...blankDay(dayKey),
        ...d,
        date: typeof d.date === 'string' ? d.date : dayKey,
        durationsMs: Array.isArray(d.durationsMs)
          ? d.durationsMs.filter((n) => typeof n === 'number' && Number.isFinite(n) && n >= 0).slice(0, MAX_DURATIONS_PER_DAY)
          : [],
        saveAttempts: typeof d.saveAttempts === 'number' && d.saveAttempts >= 0 ? d.saveAttempts : 0,
        successCount: typeof d.successCount === 'number' && d.successCount >= 0 ? d.successCount : 0,
        dropReason: typeof d.dropReason === 'string' ? d.dropReason : '',
        willingness: typeof d.willingness === 'number' && d.willingness >= 1 && d.willingness <= 5 ? d.willingness : null,
        continueTomorrow: typeof d.continueTomorrow === 'boolean' ? d.continueTomorrow : null,
        note: typeof d.note === 'string' ? d.note.slice(0, MAX_NOTE_LEN) : '',
        updatedAt: typeof d.updatedAt === 'string' ? d.updatedAt : new Date().toISOString()
      }
    }
    return { version: 1, days: clean }
  } catch {
    return emptyTrialJournal()
  }
}

function persistJournal(storage: ReadableStorage, key: string, journal: TrialJournal): void {
  try {
    storage.setItem(key, JSON.stringify(journal))
  } catch {
    // 存储满或被禁用时本地自记静默降级，不影响调用方
  }
}

export function recordSaveTiming(
  storage: ReadableStorage,
  key: string,
  durationMs: number,
  outcome: SaveTrialOutcome,
  dateStr: string = localDateKey()
): TrialJournal {
  const journal = loadTrialJournal(storage, key)
  const day = journal.days[dateStr] || blankDay(dateStr)
  const rounded = Math.max(0, Math.round(durationMs))
  day.durationsMs = [...day.durationsMs.slice(-(MAX_DURATIONS_PER_DAY - 1)), rounded]
  day.saveAttempts += 1
  if (outcome === 'success') day.successCount += 1
  day.updatedAt = new Date().toISOString()
  journal.days[dateStr] = day
  persistJournal(storage, key, journal)
  return journal
}

export interface ManualTrialPatch {
  dropReason?: string
  willingness?: number | null
  continueTomorrow?: boolean | null
  note?: string
}

export function saveManualTrialDay(
  storage: ReadableStorage,
  key: string,
  patch: ManualTrialPatch,
  dateStr: string = localDateKey()
): TrialJournal {
  const journal = loadTrialJournal(storage, key)
  const day = journal.days[dateStr] || blankDay(dateStr)
  if (patch.dropReason !== undefined) day.dropReason = patch.dropReason.slice(0, 40)
  if (patch.willingness !== undefined) {
    const w = patch.willingness
    day.willingness = w !== null && w >= 1 && w <= 5 ? Math.round(w) : null
  }
  if (patch.continueTomorrow !== undefined) day.continueTomorrow = patch.continueTomorrow
  if (patch.note !== undefined) day.note = patch.note.slice(0, MAX_NOTE_LEN)
  day.updatedAt = new Date().toISOString()
  journal.days[dateStr] = day
  persistJournal(storage, key, journal)
  return journal
}

export function daySummary(day: TrialDayRecord | undefined): {
  count: number
  successCount: number
  avgMs: number | null
  maxMs: number | null
} {
  if (!day || !day.durationsMs.length) {
    return { count: day?.saveAttempts || 0, successCount: day?.successCount || 0, avgMs: null, maxMs: null }
  }
  const sum = day.durationsMs.reduce((a, b) => a + b, 0)
  return {
    count: day.saveAttempts,
    successCount: day.successCount,
    avgMs: Math.round(sum / day.durationsMs.length),
    maxMs: Math.max(...day.durationsMs)
  }
}

function csvCell(value: string | number | boolean | null): string {
  if (value === null || value === undefined) return ''
  const s = String(value)
  return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s
}

export function buildTrialJournalCsv(journal: TrialJournal): string {
  const header = [
    'date', 'save_attempts', 'save_successes', 'avg_save_ms', 'max_save_ms',
    'drop_reason', 'willingness_1_to_5', 'continue_tomorrow', 'note_redacted_only'
  ]
  const rows = Object.values(journal.days)
    .sort((a, b) => a.date.localeCompare(b.date))
    .map((d) => {
      const s = daySummary(d)
      return [d.date, s.count, s.successCount, s.avgMs, s.maxMs, d.dropReason, d.willingness, d.continueTomorrow, d.note].map(csvCell).join(',')
    })
  return '\uFEFF' + [header.join(','), ...rows].join('\r\n') + '\r\n'
}

export const TRIAL_JOURNAL_EVENT = 'pn-trial-journal-changed'

/** 供 handleSave finally 调用的防异常包装：绝不把存储异常带进保存流程。 */
export function recordSaveTimingSafe(
  durationMs: number,
  outcome: SaveTrialOutcome,
  scope: string | null | undefined
): void {
  try {
    if (typeof localStorage === 'undefined' || !Number.isFinite(durationMs) || durationMs < 0) return
    recordSaveTiming(localStorage, trialJournalKey(scope), durationMs, outcome)
    if (typeof window !== 'undefined') {
      window.dispatchEvent(new CustomEvent(TRIAL_JOURNAL_EVENT))
    }
  } catch {
    // localStorage 满或被禁用时静默跳过自记，不影响正常保存
  }
}
