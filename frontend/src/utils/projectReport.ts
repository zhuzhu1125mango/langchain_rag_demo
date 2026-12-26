/**
 * 项目交接报告（M2-03）的本地解析、校验与只读视图模型。
 *
 * 安全边界：
 * - 报告由用户在浏览器本地选择并读取，不按报告内容访问任意本地路径或网络地址；
 * - 校验失败返回明确错误，不把畸形对象传给页面渲染；
 * - 视图模型只输出纯文本字段，页面用文本插值展示（禁用 v-html）；
 * - 限制证据/跳过项/文本长度与总大小，避免超大报告拖垮页面。
 */

export const SUPPORTED_REPORT_SCHEMA_VERSION = 1
export const MAX_REPORT_BYTES = 20 * 1024 * 1024
export const MAX_REPORT_CHARS = 20 * 1024 * 1024
export const MAX_TEXT_LENGTH = 300
export const MAX_EVIDENCE_ITEMS = 100
export const MAX_SKIPPED_PREVIEW = 20
export const MAX_REVIEW_STEPS = 30
export const MAX_RECOMMENDATIONS = 3
export const MAX_CHECK_EXTRA_LINES = 1000
export const MAX_EVIDENCE_SELECTION = 20

export type JsonRecord = Record<string, unknown>

export type BadgeTone = 'neutral' | 'primary' | 'success' | 'warning' | 'danger' | 'info'

export interface ProjectReportParseSuccess {
  ok: true
  report: JsonRecord
  rawText: string
}

export interface ProjectReportParseFailure {
  ok: false
  error: string
}

export type ProjectReportParseResult = ProjectReportParseSuccess | ProjectReportParseFailure

export interface KeyValueFact {
  label: string
  value: string
}

export interface ReportCheckItem {
  group: string
  id: string
  title: string
  status: string
  tone: BadgeTone
  summary: string
  reason: string
  next: string
  facts: KeyValueFact[]
  versionFacts: KeyValueFact[]
  locators: string[]
  extraLines: string[]
  extraTotal: number
}

export interface ReportCheckGroup {
  key: 'config' | 'runtime' | 'handoff'
  label: string
  provided: boolean
  summary: { ok: number; issue: number; unknown: number; skipped: number }
  checks: ReportCheckItem[]
}

export interface ReportEvidenceItem {
  group: string
  id: string
  kind: string
  locator: string
  detail: string
}

/** 可在带引用追问中勾选的脱敏证据对象（只含白名单标量字段）。 */
export interface SelectableEvidenceOption {
  id: string
  group: string
  kind: string
  locator: string
  detail: string
  payload: JsonRecord
}

export interface ReportFinding {
  id: string
  source: string
  summary: string
  reason: string
}

export interface ReportGap {
  kind: string
  path: string
  reason: string
  line: string
}

export interface ToolErrorItem {
  tool: string
  command: string
  reason: string
}

export interface SkippedPreview {
  path: string
  reason: string
}

export interface ReportRecommendation {
  label: string
  text: string
  priority: number
}

export interface ReviewStep {
  id: string
  label: string
  status: string
  tone: BadgeTone
  reason: string
  next: string
  locator: string
}

export interface ProjectReportView {
  meta: {
    reportId: string
    projectId: string
    runId: string
    snapshotId: string
    observedAt: string
    exitCode: number
    status: string
    statusLabel: string
    statusTone: BadgeTone
    unstable: boolean
  }
  synthetic: boolean
  version: {
    available: boolean
    head: string
    base: string
    baseKind: string
    headSubject: string
    error: string
  }
  workspace: {
    dirty: boolean
    stagedCount: number
    unstagedCount: number
    untrackedAllowedCount: number
  }
  scope: {
    root: string
    fileCount: number
    newFileCount: number
    excludedByDefault: string[]
    skippedTotal: number
    skippedPreview: SkippedPreview[]
    markdownFiles: number
    headingCount: number
    pythonModules: number
    definitionCount: number
    directCallCount: number
    uncertainCallCount: number
    parseErrorCount: number
  }
  configDefaults: { key: string; value: string; locator: string }[]
  checks: ReportCheckGroup[]
  checkTotals: { ok: number; issue: number; unknown: number; skipped: number }
  findings: ReportFinding[]
  gaps: ReportGap[]
  toolErrors: ToolErrorItem[]
  evidence: ReportEvidenceItem[]
  evidenceTotal: number
  evidenceOptions: SelectableEvidenceOption[]
  evidenceOptionsTotal: number
  reviewSteps: ReviewStep[]
  recommendations: ReportRecommendation[]
}

function isRecord(value: unknown): value is JsonRecord {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function asString(value: unknown, fallback = ''): string {
  if (typeof value === 'string') return value
  if (typeof value === 'number' && Number.isFinite(value)) return String(value)
  if (typeof value === 'boolean') return value ? 'true' : 'false'
  return fallback
}

function asNumber(value: unknown, fallback = 0): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback
}

function asArray(value: unknown): unknown[] {
  return Array.isArray(value) ? value : []
}

function asBoolean(value: unknown, fallback = false): boolean {
  return typeof value === 'boolean' ? value : fallback
}

/** 单行化并截断任意展示文本，避免超长内容或换行破坏布局。 */
export function truncateText(value: string, maxLength = MAX_TEXT_LENGTH): string {
  const singleLine = value.replace(/\s+/g, ' ').trim()
  if (singleLine.length <= maxLength) return singleLine
  return `${singleLine.slice(0, Math.max(0, maxLength - 1))}…`
}

export function checkStatusTone(status: string): BadgeTone {
  switch (status) {
    case 'ok':
      return 'success'
    case 'issue':
      return 'danger'
    case 'unknown':
      return 'warning'
    case 'skipped':
      return 'neutral'
    default:
      return 'neutral'
  }
}

export function reportStatusLabel(status: string): string {
  switch (status) {
    case 'ok':
      return '检查完成，未发现已证实问题'
    case 'issues':
      return '存在已证实问题'
    case 'missing_evidence':
      return '必要证据缺失'
    case 'tool_error':
      return '工具错误（输入或工具失败）'
    default:
      return status ? `未知状态（${truncateText(status, 40)}）` : '未知状态'
  }
}

export function reportStatusTone(status: string): BadgeTone {
  switch (status) {
    case 'ok':
      return 'success'
    case 'issues':
      return 'danger'
    case 'missing_evidence':
      return 'warning'
    case 'tool_error':
      return 'danger'
    default:
      return 'neutral'
  }
}

/** 只保留安全文件名字符，防止 report_id 中的路径/特殊字符进入下载文件名。 */
export function buildExportFilename(reportId: string): string {
  const raw = asString(reportId).trim()
  // 只取路径最后一段，避免 ../ 等字符进入下载文件名
  const base = raw.split(/[\\/]/).pop() ?? raw
  const safe = base
    .replace(/[^A-Za-z0-9._\-\u4e00-\u9fff]+/g, '_')
    .replace(/\.{2,}/g, '_')
    .replace(/^\.+/, '')
    .slice(0, 80)
  return `project-report-${safe || 'unknown'}.json`
}

function describeSchemaValue(value: unknown): string {
  if (value === undefined) return '缺失'
  if (value === null) return 'null'
  if (Array.isArray(value)) return '数组'
  if (typeof value === 'object') return '对象'
  return truncateText(String(value), 20)
}

/**
 * 校验并解析报告文本（不访问文件系统/网络）。
 * 必需字段：schema_version=1、report_id、project_id、run_id、snapshot_id、
 * observed_at、exit_code（0–3 整数）、status。
 */
export function parseProjectReportText(text: unknown): ProjectReportParseResult {
  if (typeof text !== 'string') {
    return { ok: false, error: '报告内容必须是文本' }
  }
  if (text.length > MAX_REPORT_CHARS) {
    return { ok: false, error: '报告文件过大（上限 20 MB），请只导入 project_audit 生成的 report.json' }
  }
  const trimmed = text.trim()
  if (!trimmed) {
    return { ok: false, error: '报告文件内容为空' }
  }
  let parsed: unknown
  try {
    parsed = JSON.parse(trimmed)
  } catch {
    return { ok: false, error: '报告文件不是有效的 JSON' }
  }
  if (!isRecord(parsed)) {
    return { ok: false, error: '报告格式不符合要求：顶层必须是 JSON 对象' }
  }
  if (parsed.schema_version !== SUPPORTED_REPORT_SCHEMA_VERSION) {
    return {
      ok: false,
      error: `不支持的报告版本：需要 schema_version=${SUPPORTED_REPORT_SCHEMA_VERSION}（实际为 ${describeSchemaValue(parsed.schema_version)}）`,
    }
  }
  const requiredStrings = ['report_id', 'project_id', 'run_id', 'snapshot_id', 'observed_at', 'status'] as const
  for (const field of requiredStrings) {
    const value = parsed[field]
    if (typeof value !== 'string' || !value.trim()) {
      return { ok: false, error: `报告缺少或非法字段：${field}` }
    }
  }
  const exitCode = parsed.exit_code
  if (typeof exitCode !== 'number' || !Number.isInteger(exitCode) || exitCode < 0 || exitCode > 3) {
    return { ok: false, error: '报告字段 exit_code 必须是 0–3 的整数' }
  }
  const statusByExit: Record<number, string> = {
    0: 'ok',
    1: 'issues',
    2: 'tool_error',
    3: 'missing_evidence',
  }
  if (parsed.status !== statusByExit[exitCode]) {
    return {
      ok: false,
      error: `报告状态与退出码不一致：exit_code=${exitCode} 应为 status=${statusByExit[exitCode]}，实际为 ${describeSchemaValue(parsed.status)}`,
    }
  }
  const arrayFields = [
    'issues',
    'evidence_gaps',
    'tool_errors',
    'skipped',
    'config_defaults',
    'online_checks',
  ]
  for (const field of arrayFields) {
    if (parsed[field] !== undefined && !Array.isArray(parsed[field])) {
      return { ok: false, error: `报告字段 ${field} 必须是数组` }
    }
  }
  const objectFields = [
    'git',
    'workspace',
    'scope',
    'changes',
    'index',
    'config_checks',
    'runtime_checks',
    'handoff_checks',
  ]
  for (const field of objectFields) {
    const value = parsed[field]
    if (value !== undefined && value !== null && !isRecord(value)) {
      return { ok: false, error: `报告字段 ${field} 必须是对象` }
    }
  }
  // status=ok / exit_code=0 不能同时带已证实问题、证据缺口或 issue/unknown 检查项
  if (exitCode === 0) {
    for (const field of ['issues', 'tool_errors', 'evidence_gaps'] as const) {
      if (Array.isArray(parsed[field]) && parsed[field].length > 0) {
        return {
          ok: false,
          error: `报告状态不一致：exit_code=0/status=ok 但 ${field} 含 ${parsed[field].length} 项`,
        }
      }
    }
    for (const groupField of ['config_checks', 'runtime_checks', 'handoff_checks'] as const) {
      const container = parsed[groupField]
      if (!isRecord(container)) continue
      const badChecks = asArray(container.checks).filter(
        (item) => isRecord(item) && !['ok', 'skipped'].includes(asString(item.status))
      )
      if (badChecks.length > 0) {
        return {
          ok: false,
          error: `报告状态不一致：exit_code=0/status=ok 但 ${groupField} 含 issue/unknown 检查项`,
        }
      }
    }
  }
  return { ok: true, report: parsed, rawText: text }
}

/** 读取用户选择的本地报告文件（仅读取该 File 对象，不访问其他路径）。 */
export function readProjectReportFile(file: File): Promise<string> {
  if (file.size > MAX_REPORT_BYTES) {
    return Promise.reject(
      new Error('报告文件过大（上限 20 MB），请只导入 project_audit 生成的 report.json')
    )
  }
  if (typeof file.text === 'function') {
    return file.text()
  }
  return new Promise<string>((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(typeof reader.result === 'string' ? reader.result : '')
    reader.onerror = () => reject(new Error('读取报告文件失败'))
    reader.readAsText(file)
  })
}

/** 导出当前导入的原始报告（纯本地 Blob 下载，不经过服务器）。 */
export function downloadProjectReport(rawText: string, reportId: string): void {
  const blob = new Blob([rawText], { type: 'application/json;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = buildExportFilename(reportId)
  link.rel = 'noopener'
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(url), 10_000)
}

function mapFacts(value: unknown, maxItems = 12): KeyValueFact[] {
  if (!isRecord(value)) return []
  return Object.entries(value)
    .slice(0, maxItems)
    .map(([label, raw]) => ({
      label: truncateText(label, 60),
      value: truncateText(raw === null || raw === undefined ? 'unknown' : asString(raw, '（复杂值）'), 120),
    }))
}

function evidenceDetail(groupKey: 'config' | 'runtime' | 'handoff', item: JsonRecord): string {
  if (groupKey === 'handoff') {
    const recordId = asString(item.record_id, '记录')
    const observedAt = asString(item.observed_at, '日期未知')
    const status = asString(item.status, '未知')
    const statement = asString(item.statement)
    return truncateText(`${recordId}（${observedAt}，${status}）：${statement}`, 260)
  }
  if (groupKey === 'config') {
    const key = asString(item.key)
    const value = asString(item.value)
    return truncateText(key ? `${key} = ${value || '（无值）'}` : asString(item.kind, '配置证据'), 200)
  }
  const parts: string[] = []
  const value = item.value
  if (value !== undefined && value !== null) parts.push(`value=${asString(value)}`)
  for (const field of [
    'environment',
    'commit',
    'source_head',
    'image_commit',
    'mode',
    'running',
    'services',
    'unit',
    'integration',
    'location',
    'observed_at',
    'target',
    'http_code',
    'curl_exit',
  ]) {
    const fieldValue = field === 'services' ? summarizeServices(item[field]) : item[field]
    if (fieldValue !== undefined && fieldValue !== null && fieldValue !== '') {
      parts.push(`${field}=${asString(fieldValue)}`)
    }
  }
  return truncateText(parts.join('，') || asString(item.kind, '运行证据'), 220)
}

interface GroupRaw {
  key: 'config' | 'runtime' | 'handoff'
  label: string
}

const CHECK_GROUPS: GroupRaw[] = [
  { key: 'config', label: '配置核对' },
  { key: 'runtime', label: '运行证据' },
  { key: 'handoff', label: '交接记录' },
]

function configLooksSynthetic(config: JsonRecord): boolean {
  const meta = isRecord(config.snapshot_meta) ? config.snapshot_meta : null
  if (meta) {
    if (asString(meta.source_kind).toLowerCase() === 'synthetic') return true
    const source = asString(meta.source)
    if (
      /\b(?:synthetic|fixture|mock|fake|sample|test)\b/i.test(source) ||
      /合成|示例|测试/.test(source)
    ) {
      return true
    }
  }
  const configChecks = asArray(config.checks).filter(isRecord)
  if (configChecks.some((item) => asString(item.reason).includes('snapshot_source_synthetic'))) {
    return true
  }
  const configUnknowns = asArray(config.unknowns).filter(isRecord)
  return configUnknowns.some((item) =>
    asString(item.reason).includes('snapshot_source_synthetic')
  )
}

function runtimeEvidenceSynthetic(runtime: JsonRecord, kind: string): boolean {
  const runtimeSnapshot = isRecord(runtime.runtime_snapshot) ? runtime.runtime_snapshot : null
  const testSummary = isRecord(runtime.test_summary) ? runtime.test_summary : null
  const sourceRecord = kind === 'test_record' ? testSummary : runtimeSnapshot
  return asBoolean(sourceRecord?.synthetic)
}

function detectSynthetic(report: JsonRecord): boolean {
  const runtime = isRecord(report.runtime_checks) ? report.runtime_checks : null
  if (runtime) {
    const rs = isRecord(runtime.runtime_snapshot) ? runtime.runtime_snapshot : null
    const ts = isRecord(runtime.test_summary) ? runtime.test_summary : null
    if (asBoolean(rs?.synthetic) || asBoolean(ts?.synthetic)) return true
  }
  const handoff = isRecord(report.handoff_checks) ? report.handoff_checks : null
  if (handoff && asBoolean(handoff.synthetic)) return true
  const config = isRecord(report.config_checks) ? report.config_checks : null
  return config ? configLooksSynthetic(config) : false
}

function recordTimestamp(record: JsonRecord): number {
  const raw = asString(record.observed_at)
  if (!raw) return Number.NEGATIVE_INFINITY
  const parsed = Date.parse(raw)
  return Number.isNaN(parsed) ? Number.NEGATIVE_INFINITY : parsed
}

function recordLooksFailed(record: JsonRecord): boolean {
  const status = asString(record.status).toLowerCase()
  const unit = asString(record.unit).toLowerCase()
  const integration = asString(record.integration).toLowerCase()
  return (
    ['failed', 'failure', 'error'].includes(status) || unit === 'failed' || integration === 'failed'
  )
}

function recordIsCi(record: JsonRecord): boolean {
  const env = asString(record.environment).trim().toLowerCase().replace(/_/g, '-')
  return ['ci', 'github-actions', 'githubactions', 'pipeline', 'continuous-integration'].includes(env)
}

/** 测试记录优先展示「决定最终结论」的失败/CI/最新记录，其余再按时间倒序分页。 */
export function sortRuntimeRecords(records: unknown[]): JsonRecord[] {
  return records
    .filter(isRecord)
    .map((record, index) => ({ record, index }))
    .sort((a, b) => {
      const aFailed = recordLooksFailed(a.record)
      const bFailed = recordLooksFailed(b.record)
      if (aFailed !== bFailed) return aFailed ? -1 : 1
      const aCi = recordIsCi(a.record)
      const bCi = recordIsCi(b.record)
      if (aCi !== bCi) return aCi ? -1 : 1
      const aTime = recordTimestamp(a.record)
      const bTime = recordTimestamp(b.record)
      if (aTime !== bTime) return bTime - aTime
      return b.index - a.index
    })
    .map((entry) => entry.record)
}

const EVIDENCE_ID_PATTERN = /^[A-Za-z][A-Za-z0-9_.:-]{0,63}$/
const EVIDENCE_TEXT_LIMITS: Record<string, number> = {
  kind: 40,
  locator: 240,
  key: 120,
  environment: 60,
  commit: 120,
  observed_at: 80,
  run_id: 120,
  record_id: 120,
  status: 40,
  topic: 120,
  statement: 500,
  source: 120,
  summary: 500,
  location: 80,
  target: 200,
  project: 120,
  source_head: 120,
  image_commit: 120,
  current_head: 120,
  mode: 40,
  unit: 40,
  integration: 40,
  services: 300,
}
const EVIDENCE_NUMERIC_FIELDS = ['http_code', 'curl_exit', 'running'] as const
const EVIDENCE_BOOLEAN_FIELDS = ['synthetic', 'active', 'historical'] as const
const EVIDENCE_VALUE_LIMIT = 300
const MAX_SERVICE_ITEMS = 20
const MAX_SERVICE_ITEM_CHARS = 80

function clipText(value: string, limit: number): string {
  const cleaned = value.replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, '').trim()
  if (cleaned.length <= limit) return cleaned
  return `${cleaned.slice(0, Math.max(0, limit - 1))}…`
}

/** 把服务清单转换为有限标量摘要（与后端 evidence.py 规则保持一致）。 */
export function summarizeServices(raw: unknown): string | undefined {
  if (typeof raw === 'string') return clipText(raw, EVIDENCE_TEXT_LIMITS.services ?? 300)
  if (!Array.isArray(raw)) return undefined
  const names: string[] = []
  for (const entry of raw.slice(0, MAX_SERVICE_ITEMS)) {
    if (typeof entry !== 'string') continue
    const name = clipText(entry, MAX_SERVICE_ITEM_CHARS)
    if (name) names.push(name)
  }
  return clipText(names.length ? names.join('、') : '无', EVIDENCE_TEXT_LIMITS.services ?? 300)
}

/** 只保留后端白名单内的标量字段并截断超长文本，避免整份报告或复杂对象外发。 */
export function sanitizeEvidencePayload(item: unknown): JsonRecord | null {
  if (!isRecord(item)) return null
  const id = clipText(asString(item.id), 64)
  if (!EVIDENCE_ID_PATTERN.test(id)) return null
  const payload: JsonRecord = { id }
  for (const [field, limit] of Object.entries(EVIDENCE_TEXT_LIMITS)) {
    if (field === 'kind' || field === 'services') continue
    const raw = item[field]
    if (typeof raw === 'string') {
      payload[field] = clipText(raw, limit)
    }
  }
  const kind =
    typeof item.kind === 'string' ? clipText(item.kind, EVIDENCE_TEXT_LIMITS.kind ?? 40) : 'evidence'
  payload.kind = kind || 'evidence'
  const services = summarizeServices(item.services)
  if (services !== undefined) payload.services = services
  if (item.value === null || typeof item.value === 'boolean' || typeof item.value === 'number') {
    if (typeof item.value !== 'number' || Number.isFinite(item.value)) payload.value = item.value
  } else if (typeof item.value === 'string') {
    payload.value = clipText(item.value, EVIDENCE_VALUE_LIMIT)
  }
  for (const field of EVIDENCE_NUMERIC_FIELDS) {
    const raw = item[field]
    if (typeof raw === 'number' && Number.isFinite(raw)) payload[field] = raw
  }
  for (const field of EVIDENCE_BOOLEAN_FIELDS) {
    const raw = item[field]
    if (typeof raw === 'boolean') payload[field] = raw
  }
  return payload
}

function describeSelectableEvidence(groupKey: string, item: JsonRecord): string {
  if (groupKey === 'config' || groupKey === 'runtime' || groupKey === 'handoff') {
    return evidenceDetail(groupKey, item)
  }
  const key = asString(item.key)
  const value = item.value === null || item.value === undefined ? '' : asString(item.value)
  const parts: string[] = []
  if (key) parts.push(`${key} = ${value || '（无值）'}`)
  else if (value) parts.push(`value=${value}`)
  const statement = asString(item.statement)
  const summary = asString(item.summary)
  if (statement) parts.push(statement)
  else if (summary) parts.push(summary)
  if (!parts.length) parts.push(asString(item.locator) || '证据对象')
  return truncateText(parts.join('；'), 200)
}

function candidateSynthetic(
  groupKey: string,
  container: JsonRecord | null,
  item: JsonRecord
): boolean {
  if (asBoolean(item.synthetic)) return true
  if (!container) return false
  if (groupKey === 'config') return configLooksSynthetic(container)
  if (groupKey === 'runtime') return runtimeEvidenceSynthetic(container, asString(item.kind))
  if (groupKey === 'handoff') return asBoolean(container.synthetic)
  return false
}

function collectSelectableEvidence(
  report: JsonRecord
): { options: SelectableEvidenceOption[]; total: number } {
  const candidates: {
    groupKey: string
    groupLabel: string
    item: JsonRecord
    container: JsonRecord | null
  }[] = []
  const pushItem = (
    groupKey: string,
    groupLabel: string,
    raw: unknown,
    container: JsonRecord | null = null
  ) => {
    if (isRecord(raw)) candidates.push({ groupKey, groupLabel, item: raw, container })
  }
  for (const raw of asArray(report.evidence)) pushItem('report', '报告证据', raw)
  for (const group of CHECK_GROUPS) {
    const rawContainer = report[`${group.key}_checks`]
    if (!isRecord(rawContainer)) continue
    for (const raw of asArray(rawContainer.evidence)) {
      pushItem(group.key, group.label, raw, rawContainer)
    }
  }
  const seen = new Set<string>()
  const options: SelectableEvidenceOption[] = []
  let total = 0
  for (const candidate of candidates) {
    const payload = sanitizeEvidencePayload(candidate.item)
    if (!payload) continue
    const id = asString(payload.id)
    if (seen.has(id)) continue
    seen.add(id)
    total += 1
    const synthetic = candidateSynthetic(candidate.groupKey, candidate.container, candidate.item)
    if (synthetic) payload.synthetic = true
    const kind = asString(payload.kind, 'evidence')
    const locator = asString(payload.locator)
    const detail = describeSelectableEvidence(candidate.groupKey, candidate.item)
    options.push({
      id,
      group: candidate.groupLabel,
      kind,
      locator,
      detail: synthetic ? `${detail}（合成材料）` : detail,
      payload,
    })
  }
  return { options, total }
}

function collectEvidenceAndChecks(
  report: JsonRecord
): {
  groups: ReportCheckGroup[]
  evidence: ReportEvidenceItem[]
  evidenceTotal: number
} {
  const groups: ReportCheckGroup[] = []
  const allEvidence: ReportEvidenceItem[] = []
  const priorityOrder = new Map<ReportEvidenceItem, number>()
  let priorityCounter = 0
  let evidenceTotal = 0
  const markPriority = (item: ReportEvidenceItem | undefined) => {
    if (!item || priorityOrder.has(item)) return
    priorityOrder.set(item, priorityCounter++)
  }

  for (const group of CHECK_GROUPS) {
    const container = isRecord(report[`${group.key}_checks`])
      ? (report[`${group.key}_checks`] as JsonRecord)
      : null
    if (!container) {
      groups.push({
        key: group.key,
        label: group.label,
        provided: false,
        summary: { ok: 0, issue: 0, unknown: 0, skipped: 0 },
        checks: [],
      })
      continue
    }
    const evidenceItems = asArray(container.evidence).filter(isRecord)
    const evidenceMap = new Map<string, string>()
    const evidenceByRecordIndex = new Map<number, ReportEvidenceItem>()
    for (const item of evidenceItems) {
      const id = asString(item.id)
      const locator = truncateText(asString(item.locator), 200)
      const entry: ReportEvidenceItem = {
        group: group.label,
        id: truncateText(id, 60),
        kind: truncateText(asString(item.kind, '证据'), 60),
        locator,
        detail: evidenceDetail(group.key, item),
      }
      if (id) evidenceMap.set(id, locator)
      allEvidence.push(entry)
      const recordLocator = locator.match(/#\/records\/(\d+)/)
      if (recordLocator) {
        const recordIndex = Number.parseInt(recordLocator[1] ?? '', 10)
        if (Number.isInteger(recordIndex) && !evidenceByRecordIndex.has(recordIndex)) {
          evidenceByRecordIndex.set(recordIndex, entry)
        }
      }
    }
    evidenceTotal += evidenceItems.length

    const checks: ReportCheckItem[] = []
    for (const raw of asArray(container.checks)) {
      if (!isRecord(raw)) continue
      const id = truncateText(asString(raw.id) || '检查项', 80)
      const title = truncateText(asString(raw.topic) || asString(raw.key), 120)
      const status = asString(raw.status, 'unknown')
      const rawEvidenceIds = asArray(raw.evidence_ids).map((value) => asString(value)).filter(Boolean)
      const extraLines: string[] = []
      let prioritizedRecords: JsonRecord[] = []
      if (group.key === 'runtime') {
        const records = asArray(raw.records).filter(isRecord)
        prioritizedRecords = sortRuntimeRecords(records)
        for (const record of prioritizedRecords.slice(0, MAX_CHECK_EXTRA_LINES)) {
          extraLines.push(
            truncateText(
              `测试记录 #${asString(record.index, '?')}：run_id=${asString(record.run_id, '未知')}，commit=${asString(record.commit, '未知')}，environment=${asString(record.environment, '未知')}，status=${asString(record.status, '未知')}，unit=${asString(record.unit, '未知')}，integration=${asString(record.integration, '未知')}`,
              260
            )
          )
        }
      }
      if (group.key === 'handoff') {
        const addRecord = (prefix: string, value: unknown) => {
          if (!isRecord(value)) return
          extraLines.push(
            truncateText(
              `${prefix} ${asString(value.id, '记录')}（${asString(value.observed_at, '日期未知')}，status=${asString(value.status, '未知')}）：${asString(value.statement)}`,
              260
            )
          )
        }
        addRecord('当前记录', raw.current)
        for (const item of asArray(raw.history)) addRecord('历史记录', item)
        for (const item of asArray(raw.candidates)) addRecord('候选记录（未决）', item)
      }

      // 证据定位同样先放决定结论的记录证据，再放其余引用（不再只看前 10 条）
      const prioritizedLocators: string[] = []
      if (group.key === 'runtime') {
        for (const record of prioritizedRecords) {
          const recordIndex = asNumber(record.index, -1)
          let entry = evidenceByRecordIndex.get(recordIndex)
          if (!entry && recordIndex >= 0 && rawEvidenceIds[recordIndex]) {
            const locator = evidenceMap.get(rawEvidenceIds[recordIndex])
            if (locator) {
              entry = {
                group: group.label,
                id: rawEvidenceIds[recordIndex],
                kind: 'test_record',
                locator,
                detail: '',
              }
            }
          }
          if (entry) {
            markPriority(entry)
            if (!prioritizedLocators.includes(entry.locator)) {
              prioritizedLocators.push(entry.locator)
            }
          }
        }
      }
      for (const evidenceId of rawEvidenceIds) {
        const locator = evidenceMap.get(evidenceId)
        if (locator && !prioritizedLocators.includes(locator)) {
          prioritizedLocators.push(locator)
        }
      }
      // 非 runtime 检查保持原顺序；runtime 已按决定性记录优先排序
      const locators = prioritizedLocators.slice(0, 10)
      checks.push({
        group: group.label,
        id,
        title,
        status,
        tone: checkStatusTone(status),
        summary: truncateText(asString(raw.summary), 400),
        reason: truncateText(asString(raw.reason), 120),
        next: truncateText(asString(raw.next), 400),
        facts: mapFacts(raw.facts),
        versionFacts: mapFacts(raw.version),
        locators,
        extraLines,
        extraTotal: extraLines.length,
      })
    }
    const summaryRaw = isRecord(container.summary) ? container.summary : {}
    const summary = {
      ok: asNumber(summaryRaw.ok),
      issue: asNumber(summaryRaw.issue),
      unknown: asNumber(summaryRaw.unknown),
      skipped: asNumber(summaryRaw.skipped),
    }
    groups.push({
      key: group.key,
      label: group.label,
      provided: true,
      summary,
      checks,
    })
  }

  const prioritized = allEvidence
    .map((item, index) => ({ item, index }))
    .sort((a, b) => {
      const aPriority = priorityOrder.get(a.item)
      const bPriority = priorityOrder.get(b.item)
      if (aPriority !== undefined && bPriority !== undefined) return aPriority - bPriority
      if (aPriority !== undefined) return -1
      if (bPriority !== undefined) return 1
      return a.index - b.index
    })
    .map((entry) => entry.item)
  return { groups, evidence: prioritized.slice(0, MAX_EVIDENCE_ITEMS), evidenceTotal }
}

/**
 * 把已校验报告整理为页面使用的只读视图模型。
 * 所有字段都按纯文本处理并截断；畸形内部结构不抛异常。
 */
export function buildReportView(report: JsonRecord): ProjectReportView {
  const git = isRecord(report.git) ? report.git : {}
  const workspace = isRecord(report.workspace) ? report.workspace : {}
  const scope = isRecord(report.scope) ? report.scope : {}
  const index = isRecord(report.index) ? report.index : {}

  const skipped = asArray(report.skipped).filter(isRecord)
  const skippedPreview: SkippedPreview[] = skipped.slice(0, MAX_SKIPPED_PREVIEW).map((item) => ({
    path: truncateText(asString(item.path, '（未知路径）'), 200),
    reason: truncateText(asString(item.reason, 'unknown'), 80),
  }))

  const markdownItems = asArray(index.markdown).filter(isRecord)
  const pythonItems = asArray(index.python).filter(isRecord)
  let headingCount = 0
  for (const item of markdownItems.slice(0, 1000)) {
    headingCount += asArray(item.headings).length
  }
  let definitionCount = 0
  let directCallCount = 0
  let uncertainCallCount = 0
  for (const item of pythonItems.slice(0, 2000)) {
    definitionCount += asArray(item.definitions).length
    directCallCount += asArray(item.calls).length
    uncertainCallCount += asArray(item.uncertain_calls).length
  }

  const configDefaults = asArray(report.config_defaults)
    .filter(isRecord)
    .slice(0, 20)
    .map((item) => ({
      key: truncateText(asString(item.key), 80),
      value: truncateText(asString(item.value), 80),
      locator: truncateText(asString(item.locator), 160),
    }))

  const { groups, evidence, evidenceTotal } = collectEvidenceAndChecks(report)
  const { options: evidenceOptions, total: evidenceOptionsTotal } = collectSelectableEvidence(report)
  const checkTotals = { ok: 0, issue: 0, unknown: 0, skipped: 0 }
  for (const group of groups) {
    for (const check of group.checks) {
      if (check.status in checkTotals) {
        checkTotals[check.status as keyof typeof checkTotals] += 1
      }
    }
  }

  const findings: ReportFinding[] = asArray(report.issues)
    .filter(isRecord)
    .slice(0, 50)
    .map((item) => ({
      id: truncateText(asString(item.id, '问题'), 80),
      source: truncateText(asString(item.source, 'report'), 80),
      summary: truncateText(asString(item.summary, '（无摘要）'), 400),
      reason: truncateText(asString(item.reason), 120),
    }))
  const toolErrors: ToolErrorItem[] = asArray(report.tool_errors)
    .filter(isRecord)
    .slice(0, 50)
    .map((item) => ({
      tool: truncateText(asString(item.tool, '工具'), 80),
      command: truncateText(asString(item.command), 200),
      reason: truncateText(asString(item.reason, '工具执行失败'), 300),
    }))
  const gaps: ReportGap[] = asArray(report.evidence_gaps)
    .filter(isRecord)
    .slice(0, 100)
    .map((item) => ({
      kind: truncateText(asString(item.kind, 'evidence_gap'), 80),
      path: truncateText(asString(item.path), 240),
      reason: truncateText(asString(item.reason, '必要证据缺失'), 200),
      line: truncateText(asString(item.line), 40),
    }))

  const status = asString(report.status, 'unknown')
  const exitCode = asNumber(report.exit_code)

  // 前三项建议：issue/tool_error 优先，其次 unknown/证据缺口；至少三条不足则按实际数量。
  const candidates: ReportRecommendation[] = []
  for (const group of groups) {
    for (const check of group.checks) {
      if (check.status === 'issue') {
        candidates.push({
          label: `${group.label} · ${check.id}${check.title ? `「${check.title}」` : ''}`,
          text: check.next || check.summary || '核对已证实问题',
          priority: 0,
        })
      } else if (check.status === 'unknown') {
        candidates.push({
          label: `${group.label} · ${check.id}${check.title ? `「${check.title}」` : ''}`,
          text: check.next || check.summary || '补充必要证据',
          priority: 1,
        })
      }
    }
  }
  const checkSourcedIds = new Set(
    groups.flatMap((group) => group.checks.map((check) => check.id))
  )
  for (const error of toolErrors) {
    candidates.push({
      label: `工具错误 · ${error.tool}`,
      text: `修复输入或工具错误后重新运行：${error.reason}`,
      priority: 0,
    })
  }
  for (const finding of findings) {
    if (checkSourcedIds.has(finding.id)) continue
    candidates.push({
      label: `已证实问题 · ${finding.id}`,
      text: `核对并处理：${finding.summary}`,
      priority: 0,
    })
  }
  for (const gap of gaps) {
    const gapId = gap.path || gap.kind
    if (
      checkSourcedIds.has(gap.path.replace(/^(config|runtime|handoff):/, '')) &&
      (gap.kind === 'config_evidence_gap' ||
        gap.kind === 'runtime_evidence_gap' ||
        gap.kind === 'handoff_evidence_gap')
    ) {
      continue
    }
    candidates.push({
      label: `证据缺口 · ${gapId}`,
      text: `补充必要证据后重新运行：${gap.reason}`,
      priority: 1,
    })
  }
  candidates.sort((a, b) => a.priority - b.priority)
  const seenRecommendations = new Set<string>()
  const recommendations: ReportRecommendation[] = []
  for (const item of candidates) {
    const key = `${item.label}|${item.text}`
    if (seenRecommendations.has(key)) continue
    seenRecommendations.add(key)
    recommendations.push(item)
    if (recommendations.length >= MAX_RECOMMENDATIONS) break
  }

  const reviewSteps: ReviewStep[] = []
  const seenSteps = new Set<string>()
  const addStep = (step: ReviewStep) => {
    const key = `${step.id}|${step.status}|${step.reason}|${step.next.slice(0, 60)}`
    if (seenSteps.has(key)) return
    seenSteps.add(key)
    reviewSteps.push(step)
  }
  for (const error of toolErrors) {
    addStep({
      id: `工具错误 · ${error.tool}`,
      label: '工具错误（退出码 2）',
      status: 'tool_error',
      tone: 'danger',
      reason: error.reason,
      next: '修复输入路径或工具错误后重新运行 project_audit 并导入新报告',
      locator: error.command,
    })
  }
  for (const group of groups) {
    for (const check of group.checks) {
      if (check.status === 'ok') continue
      addStep({
        id: `${group.label} · ${check.id}${check.title ? `「${check.title}」` : ''}`,
        label: group.label,
        status: check.status,
        tone: check.tone,
        reason: check.reason || check.summary,
        next: check.next || '核对本项证据后重新运行 project_audit 并导入新报告',
        locator: check.locators.join('；'),
      })
    }
  }
  for (const finding of findings) {
    if (checkSourcedIds.has(finding.id)) continue
    addStep({
      id: `问题 · ${finding.id}`,
      label: '已证实问题',
      status: 'issue',
      tone: 'danger',
      reason: finding.reason || finding.summary,
      next: `核对并处理：${finding.summary}`,
      locator: '',
    })
  }
  for (const gap of gaps) {
    addStep({
      id: `证据缺口 · ${gap.path || gap.kind}`,
      label: '证据缺口',
      status: 'unknown',
      tone: 'warning',
      reason: gap.reason,
      next: '补充对应证据后重新运行 project_audit 并导入新报告',
      locator: gap.line ? `${gap.path}（L${gap.line}）` : gap.path,
    })
  }

  return {
    meta: {
      reportId: truncateText(asString(report.report_id), 120),
      projectId: truncateText(asString(report.project_id), 120),
      runId: truncateText(asString(report.run_id), 120),
      snapshotId: truncateText(asString(report.snapshot_id), 120),
      observedAt: truncateText(asString(report.observed_at), 80),
      exitCode,
      status,
      statusLabel: reportStatusLabel(status),
      statusTone: reportStatusTone(status),
      unstable: asBoolean(report.unstable),
    },
    synthetic: detectSynthetic(report),
    version: {
      available: asBoolean(git.available),
      head: truncateText(asString(git.head), 80),
      base: truncateText(asString(git.base), 80),
      baseKind: truncateText(asString(git.base_kind), 60),
      headSubject: truncateText(asString(git.head_subject), 200),
      error: truncateText(asString(git.error), 200),
    },
    workspace: {
      dirty: asBoolean(workspace.dirty),
      stagedCount: asNumber(workspace.staged_count),
      unstagedCount: asNumber(workspace.unstaged_count),
      untrackedAllowedCount: asNumber(workspace.untracked_allowed_count),
    },
    scope: {
      root: truncateText(asString(scope.root, '（未知）'), 120),
      fileCount: asNumber(scope.file_count),
      newFileCount: asNumber(scope.new_file_count),
      excludedByDefault: asArray(scope.excluded_by_default)
        .slice(0, 20)
        .map((item) => truncateText(asString(item), 80))
        .filter((item) => Boolean(item)),
      skippedTotal: skipped.length,
      skippedPreview,
      markdownFiles: markdownItems.length,
      headingCount,
      pythonModules: pythonItems.length,
      definitionCount,
      directCallCount,
      uncertainCallCount,
      parseErrorCount: asArray(index.parse_errors).length,
    },
    configDefaults,
    checks: groups,
    checkTotals,
    findings,
    gaps,
    toolErrors,
    evidence,
    evidenceTotal,
    evidenceOptions,
    evidenceOptionsTotal,
    reviewSteps: reviewSteps.slice(0, MAX_REVIEW_STEPS),
    recommendations,
  }
}
