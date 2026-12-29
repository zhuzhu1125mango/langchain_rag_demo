/**
 * P1-03 七天试用本地自记（仅本机 localStorage，绝不上传服务端）。
 *
 * 隐私与可靠性边界（review-40f2312 B1）：
 * - 只保存数字耗时（ms）、计数、固定原因代码、1–5 意愿分与用户手写的短备注；
 *   绝不保存 note_id、标题、正文或标签。不同登录账号按 scope 分键隔离。
 * - 区分两类耗时：`durationsMs` 为「保存请求耗时」（点击保存到请求结束），
 *   `openToSaveDurationsMs` 为「打开至保存耗时」（进入当前草稿会话到点击保存）。
 * - `persistJournal` 不再静默吞错：写入异常或读回不一致返回 `persisted=false`，同时更新本页
 *   内存镜像，保证未持久化记录在本次会话内仍可见、可导出；`saveManualTrialDay` / `recordSaveTiming`
 *   以 `{ journal, persisted }` 明确告知调用方，由 UI 给出诚实提示。
 * - 手动备注不具备自动脱敏能力：默认 CSV/JSON 导出**不包含** `note`，仅显式 `includeNote=true` 时纳入。
 */

export type SaveTrialOutcome = 'success' | 'failed' | 'conflict'

export interface TrialDayRecord {
  date: string
  /** 保存请求耗时（ms）序列 */
  durationsMs: number[]
  /** 打开至保存耗时（ms）序列（老版本本地记录可能为空数组） */
  openToSaveDurationsMs: number[]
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

export interface JournalPersistResult {
  journal: TrialJournal
  persisted: boolean
}

export interface ExportJournalOptions {
  /** 默认 false：不包含手动自由备注（备注未经自动脱敏） */
  includeNote?: boolean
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
    openToSaveDurationsMs: [],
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

/** 每个 storage 实例对应的会话内内存镜像：用于在 localStorage 拒绝写入时保住未持久化记录 */
const memoryMirrors = new WeakMap<object, Map<string, TrialJournal>>()

/**
 * 内存降级存储（B2b review-ea42911）：浏览器完全拒绝访问 localStorage（读取 window.localStorage
 * 属性本身抛 SecurityError）时使用。必须是稳定的模块级单例——保存、重载与导出共用同一对象，
 * 按 trialJournalKey(scope) 分键实现账号隔离；且标记为不可持久化，读回成功不代表已落盘。
 */
const volatileJournalStorages = new WeakSet<object>()
let fallbackVolatileStorage: ReadableStorage | null = null

function createVolatileStorage(): ReadableStorage {
  const mem = new Map<string, string>()
  const storage: ReadableStorage = {
    getItem: (k: string) => (mem.has(k) ? (mem.get(k) as string) : null),
    setItem: (k: string, val: string) => { mem.set(k, String(val)) }
  }
  volatileJournalStorages.add(storage)
  return storage
}

export function isVolatileJournalStorage(storage: ReadableStorage): boolean {
  try {
    return volatileJournalStorages.has(storage as object)
  } catch {
    return false
  }
}

/**
 * 解析七天自记使用的存储：
 * - 正常：真实 localStorage，`persistent=true`；
 * - 浏览器拒绝访问（读属性或 getItem 抛错）：回退到稳定的会话内存单例，`persistent=false`。
 *   内存模式刷新/关页即丢，UI 必须如实提示未持久化；数据仍可在本次会话内导出。
 */
export function resolveTrialJournalStorage(): { storage: ReadableStorage; persistent: boolean } {
  try {
    if (typeof localStorage !== 'undefined' && localStorage !== null) {
      localStorage.getItem('__p1_03_trial_journal_storage_probe__')
      return { storage: localStorage, persistent: true }
    }
  } catch {
    // 访问被拒绝 → 使用稳定的会话内存存储
  }
  if (!fallbackVolatileStorage) fallbackVolatileStorage = createVolatileStorage()
  return { storage: fallbackVolatileStorage, persistent: false }
}

function mirrorMapFor(storage: ReadableStorage): Map<string, TrialJournal> | null {
  try {
    if ((typeof storage !== 'object' || storage === null) && typeof storage !== 'function') return null
    let m = memoryMirrors.get(storage as object)
    if (!m) {
      m = new Map<string, TrialJournal>()
      memoryMirrors.set(storage as object, m)
    }
    return m
  } catch {
    return null
  }
}

function normalizeNumberArray(v: unknown): number[] {
  return Array.isArray(v)
    ? v.filter((n) => typeof n === 'number' && Number.isFinite(n) && n >= 0).slice(0, MAX_DURATIONS_PER_DAY).map((n) => Math.round(n))
    : []
}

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
        date: typeof d.date === 'string' ? d.date : dayKey,
        durationsMs: normalizeNumberArray(d.durationsMs),
        openToSaveDurationsMs: normalizeNumberArray(d.openToSaveDurationsMs),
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

/** 合并磁盘记录与本会话内存镜像：同日取 updatedAt 较新的版本（内存新写入的未持久化修改优先保留） */
export function loadTrialJournalMerged(storage: ReadableStorage, key: string): TrialJournal {
  const disk = loadTrialJournal(storage, key)
  const mem = mirrorMapFor(storage)?.get(key)
  if (!mem) return disk
  const merged: TrialJournal = { version: 1, days: { ...disk.days } }
  for (const [dayKey, day] of Object.entries(mem.days)) {
    const existing = merged.days[dayKey]
    if (!existing || day.updatedAt >= existing.updatedAt) {
      merged.days[dayKey] = { ...day, durationsMs: [...day.durationsMs], openToSaveDurationsMs: [...day.openToSaveDurationsMs] }
    }
  }
  return merged
}

function persistJournal(storage: ReadableStorage, key: string, journal: TrialJournal): boolean {
  let ok = false
  try {
    const raw = JSON.stringify(journal)
    storage.setItem(key, raw)
    ok = storage.getItem(key) === raw
  } catch {
    ok = false
  }
  try {
    mirrorMapFor(storage)?.set(key, journal)
  } catch {
    // 内存镜像更新失败不影响主流程
  }
  // 内存降级存储的 setItem→getItem 读回虽一致，但刷新即丢：绝不能报告为已持久化
  return ok && !isVolatileJournalStorage(storage)
}

export function recordSaveTiming(
  storage: ReadableStorage,
  key: string,
  durationMs: number,
  outcome: SaveTrialOutcome,
  dateStr: string = localDateKey(),
  openToSaveMs?: number | null,
  base?: TrialJournal
): JournalPersistResult {
  const journal = base ? { version: 1 as const, days: { ...base.days } } : loadTrialJournalMerged(storage, key)
  const existing = journal.days[dateStr]
  const day = existing
    ? { ...existing, durationsMs: [...existing.durationsMs], openToSaveDurationsMs: [...existing.openToSaveDurationsMs] }
    : blankDay(dateStr)
  const rounded = Math.max(0, Math.round(durationMs))
  day.durationsMs = [...day.durationsMs.slice(-(MAX_DURATIONS_PER_DAY - 1)), rounded]
  if (typeof openToSaveMs === 'number' && Number.isFinite(openToSaveMs) && openToSaveMs >= 0) {
    day.openToSaveDurationsMs = [...day.openToSaveDurationsMs.slice(-(MAX_DURATIONS_PER_DAY - 1)), Math.round(openToSaveMs)]
  }
  day.saveAttempts += 1
  if (outcome === 'success') day.successCount += 1
  day.updatedAt = new Date().toISOString()
  journal.days[dateStr] = day
  const persisted = persistJournal(storage, key, journal)
  return { journal, persisted }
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
  dateStr: string = localDateKey(),
  base?: TrialJournal
): JournalPersistResult {
  const journal = base ? { version: 1 as const, days: { ...base.days } } : loadTrialJournalMerged(storage, key)
  const existing = journal.days[dateStr]
  const day = existing
    ? { ...existing, durationsMs: [...existing.durationsMs], openToSaveDurationsMs: [...existing.openToSaveDurationsMs] }
    : blankDay(dateStr)
  if (patch.dropReason !== undefined) day.dropReason = patch.dropReason.slice(0, 40)
  if (patch.willingness !== undefined) {
    const w = patch.willingness
    day.willingness = w !== null && w >= 1 && w <= 5 ? Math.round(w) : null
  }
  if (patch.continueTomorrow !== undefined) day.continueTomorrow = patch.continueTomorrow
  if (patch.note !== undefined) day.note = patch.note.slice(0, MAX_NOTE_LEN)
  day.updatedAt = new Date().toISOString()
  journal.days[dateStr] = day
  const persisted = persistJournal(storage, key, journal)
  return { journal, persisted }
}

export function daySummary(day: TrialDayRecord | undefined): {
  count: number
  successCount: number
  avgMs: number | null
  maxMs: number | null
  openToSaveCount: number
  openToSaveAvgMs: number | null
  openToSaveMaxMs: number | null
} {
  const base = {
    count: day?.saveAttempts || 0,
    successCount: day?.successCount || 0,
    avgMs: null as number | null,
    maxMs: null as number | null,
    openToSaveCount: 0,
    openToSaveAvgMs: null as number | null,
    openToSaveMaxMs: null as number | null
  }
  if (!day) return base
  if (day.durationsMs.length) {
    const sum = day.durationsMs.reduce((a, b) => a + b, 0)
    base.avgMs = Math.round(sum / day.durationsMs.length)
    base.maxMs = Math.max(...day.durationsMs)
  }
  const openArr = day.openToSaveDurationsMs || []
  if (openArr.length) {
    const sum = openArr.reduce((a, b) => a + b, 0)
    base.openToSaveCount = openArr.length
    base.openToSaveAvgMs = Math.round(sum / openArr.length)
    base.openToSaveMaxMs = Math.max(...openArr)
  }
  return base
}

function csvCell(value: string | number | boolean | null): string {
  if (value === null || value === undefined) return ''
  const s = String(value)
  return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s
}

export function buildTrialJournalCsv(journal: TrialJournal, options: ExportJournalOptions = {}): string {
  const includeNote = options.includeNote === true
  const header = [
    'date', 'save_attempts', 'save_successes', 'avg_save_request_ms', 'max_save_request_ms',
    'avg_open_to_save_ms', 'max_open_to_save_ms',
    'drop_reason', 'willingness_1_to_5', 'continue_tomorrow'
  ]
  if (includeNote) header.push('note_manual_unredacted')
  const rows = Object.values(journal.days)
    .sort((a, b) => a.date.localeCompare(b.date))
    .map((d) => {
      const s = daySummary(d)
      const cols: Array<string | number | boolean | null> = [
        d.date, s.count, s.successCount, s.avgMs, s.maxMs, s.openToSaveAvgMs, s.openToSaveMaxMs,
        d.dropReason, d.willingness, d.continueTomorrow
      ]
      if (includeNote) cols.push(d.note)
      return cols.map(csvCell).join(',')
    })
  return '\uFEFF' + [header.join(','), ...rows].join('\r\n') + '\r\n'
}

/** JSON 导出默认剔除 note 字段（手动备注未经自动脱敏），仅显式 includeNote=true 时保留。 */
export function buildTrialJournalExportJson(journal: TrialJournal, options: ExportJournalOptions = {}): Record<string, unknown> {
  const includeNote = options.includeNote === true
  const days: Record<string, Record<string, unknown>> = {}
  for (const [k, d] of Object.entries(journal.days)) {
    const row: Record<string, unknown> = { ...d }
    if (!includeNote) delete row.note
    days[k] = row
  }
  return {
    version: journal.version,
    note_policy: includeNote ? 'include_manual_note_unredacted' : 'excluded_by_default',
    days
  }
}

export const TRIAL_JOURNAL_EVENT = 'pn-trial-journal-changed'

export interface SafeTimingOptions {
  openToSaveMs?: number
  /** 发起保存时的本地日期（跨午夜迟到响应仍归入发起当日） */
  dateStr?: string
}

/** 供 handleSave finally 调用的防异常包装：绝不把存储异常带进保存流程，并返回是否真正持久化。 */
export function recordSaveTimingSafe(
  durationMs: number,
  outcome: SaveTrialOutcome,
  scope: string | null | undefined,
  options: SafeTimingOptions = {}
): boolean {
  let persisted = false
  try {
    if (Number.isFinite(durationMs) && durationMs >= 0) {
      const key = trialJournalKey(scope)
      // 与面板保存/导出共用同一份解析后的存储（localStorage 被拒时即同一个会话内存单例）
      const { storage } = resolveTrialJournalStorage()
      const result = recordSaveTiming(
        storage, key, durationMs, outcome,
        options.dateStr || localDateKey(), options.openToSaveMs
      )
      persisted = result.persisted
    }
  } catch {
    persisted = false
  }
  try {
    if (typeof window !== 'undefined') {
      window.dispatchEvent(new CustomEvent(TRIAL_JOURNAL_EVENT, { detail: { scope: scope || 'local', persisted } }))
    }
  } catch {
    // 忽略事件派发失败
  }
  return persisted
}
