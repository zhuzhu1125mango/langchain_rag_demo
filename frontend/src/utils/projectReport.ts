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

type JsonRecord = Record<string, unknown>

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
  for (const field of ['environment', 'commit', 'location', 'observed_at', 'target', 'http_code', 'curl_exit']) {
    const fieldValue = item[field]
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
  const meta = config && isRecord(config.snapshot_meta) ? config.snapshot_meta : null
  if (meta && asString(meta.source_kind) === 'synthetic') return true
  return false
}

function collectEvidenceAndChecks(
  report: JsonRecord
): {
  groups: ReportCheckGroup[]
  evidence: ReportEvidenceItem[]
  evidenceTotal: number
} {
  const groups: ReportCheckGroup[] = []
  const evidence: ReportEvidenceItem[] = []
  let evidenceTotal = 0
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
    for (const item of evidenceItems) {
      const id = asString(item.id)
      const locator = truncateText(asString(item.locator), 200)
      if (id) evidenceMap.set(id, locator)
      if (evidence.length < MAX_EVIDENCE_ITEMS) {
        evidence.push({
          group: group.label,
          id: truncateText(id, 60),
          kind: truncateText(asString(item.kind, '证据'), 60),
          locator,
          detail: evidenceDetail(group.key, item),
        })
      }
    }
    evidenceTotal += evidenceItems.length

    const checks: ReportCheckItem[] = []
    for (const raw of asArray(container.checks)) {
      if (!isRecord(raw)) continue
      const id = truncateText(asString(raw.id) || '检查项', 80)
      const title = truncateText(asString(raw.topic) || asString(raw.key), 120)
      const status = asString(raw.status, 'unknown')
      const locators = asArray(raw.evidence_ids)
        .map((item) => evidenceMap.get(asString(item)) || '')
        .filter((value) => Boolean(value))
        .slice(0, 10)
      const extraLines: string[] = []
      if (group.key === 'runtime') {
        for (const record of asArray(raw.records).filter(isRecord).slice(0, 10)) {
          const line = truncateText(
            `测试记录 #${asString(record.index, '?')}：run_id=${asString(record.run_id, '未知')}，commit=${asString(record.commit, '未知')}，environment=${asString(record.environment, '未知')}，status=${asString(record.status, '未知')}，unit=${asString(record.unit, '未知')}，integration=${asString(record.integration, '未知')}`,
            260
          )
          extraLines.push(line)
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
        for (const item of asArray(raw.history).slice(0, 8)) addRecord('历史记录', item)
        for (const item of asArray(raw.candidates).slice(0, 8)) addRecord('候选记录（未决）', item)
      }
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
        extraLines: extraLines.slice(0, 15),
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
  return { groups, evidence, evidenceTotal }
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
    reviewSteps: reviewSteps.slice(0, MAX_REVIEW_STEPS),
    recommendations,
  }
}
