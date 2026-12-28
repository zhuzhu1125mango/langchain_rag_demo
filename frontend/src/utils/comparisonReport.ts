/**
 * VIS-7C 单变量对照实验展示模型（纯前端分析，不执行模型/不改配置/Trace）。
 *
 * 支持三类输入：
 * 1. 结构化对照报告（固定题集/模型/索引 + 基线/对照实际生效开关 + 按题目与轮次对齐的 results）；
 * 2. 旧报告（legacy_reports_v1：未记录生效开关、分母不一致 → 明确拒绝因果归因，T19）；
 * 3. 配置调整逐题摘要（config_ab_v1：均分不变但逐题一升一降 → 展示逐题差异，T20）。
 *
 * 可信度分层（VIS-7Ca / M3-03b 整改）：
 * - 配置可比：固定配置完整且两侧一致，两侧生效开关键集完整且恰好一个实际值不同；
 * - 结果可比：存在至少一个两侧均有效执行且可配对的题目·轮次，无冲突/无效/计划外单元，
 *   且声明的分母与实际计划/执行记录一致；
 * - 归因证据完整：触发路径/回退/缓存/无触发/源报告 attribution/answer 开关无冲突；
 * - 支持真实实验归因：配置可比 && 结果可比 && 归因证据完整 && 报告未声明不可比
 *   && 来源为真实采集 && 固定配置已由两侧真实运行证据确认；
 * - 合成教学样例仅在样本内演示单变量算法，明确不代表真实效果；混合/未知/历史回放
 *   不给出真实实验归因结论；
 * - 实际有效分母为 0 或结果只覆盖有效子集时，只描述可解释范围，不夸大因果结论。
 */

export type ComparisonDelta =
  | 'improved'
  | 'regressed'
  | 'tied'
  | 'not_run'
  | 'reused'
  | 'skipped'
  | 'failed'
  | 'incomparable'
  | 'unexpected'

export const COMPARISON_DELTA_LABELS: Record<ComparisonDelta, string> = {
  improved: '改善',
  regressed: '退化',
  tied: '持平',
  not_run: '未运行',
  reused: '复用结果',
  skipped: '跳过',
  failed: '失败',
  incomparable: '不可比',
  unexpected: '计划外（不计入）'
}

/** 输入预算：在读取文件、展开计划笛卡尔积前拒绝超限，避免小输入导致大量分配。 */
export const COMPARISON_LIMITS = {
  maxReportBytes: 5 * 1024 * 1024,
  maxResultRows: 5000,
  maxQuestions: 1000,
  maxRounds: 100,
  maxPlannedCells: 10000
} as const

export const MAX_COMPARISON_REPORT_BYTES = COMPARISON_LIMITS.maxReportBytes

export interface ComparisonConfigField {
  key: string
  label: string
  value: string
  missing: boolean
}

export interface ComparisonUnit {
  key: string
  questionId: string
  round: number
  baselineOutcome: string
  variantOutcome: string
  delta: ComparisonDelta
  deltaLabel: string
  reason: string
  evidence: string
  /** 是否属于固定计划单元（false 表示计划外结果，单列且不计入计划分母/归因）。 */
  planned?: boolean
  /** 同一题目与轮次存在内容冲突的重复记录。 */
  conflict?: boolean
  /** 该侧是否实际执行出有效 hit/miss 结果（不含复用/跳过/失败/未运行/不可比）。 */
  baselineExecuted?: boolean
  variantExecuted?: boolean
}

export interface ComparisonCounts {
  improved: number
  regressed: number
  tied: number
  tiedHit: number
  tiedMiss: number
  notRun: number
  reused: number
  skipped: number
  failed: number
  incomparable: number
  /** 计划外结果单元（单列，不顶替计划缺项） */
  unexpected: number
  /** 冲突单元（同时计入 incomparable） */
  conflict: number
  /** 无效结果条目（缺少题目/非法轮次/非对象） */
  invalid: number
  /** 基线/对照两侧实际执行出有效结果的单元数（排除复用/跳过/失败/未运行/冲突/计划外） */
  baselineExecuted: number
  variantExecuted: number
  /** 对齐后两侧均有效执行（未复用/跳过/失败/未运行/不可比）的题目·轮次数 */
  actualDenominator: number
  planned: number
}

export interface LegacyComparisonSummary {
  answeredV1: string
  answeredV2: string
  skippedV1: string
  skippedV2: string
  denominatorIssue: boolean
  observedDifferencePp: string
  requiredNextStep: string
}

export type ComparisonSourceKind =
  | 'real'
  | 'synthetic'
  | 'historical_replay'
  | 'mixed'
  | 'unknown'

export const SOURCE_KIND_LABELS: Record<ComparisonSourceKind, string> = {
  real: '真实采集',
  synthetic: '合成数据',
  historical_replay: '历史回放',
  mixed: '混合来源',
  unknown: '未知来源'
}

export interface ComparisonReportView {
  reportId: string
  title: string
  synthetic: boolean
  /** 来源类型：真实 / 合成 / 历史回放 / 混合 / 未知（未知不默认真实） */
  sourceKind: ComparisonSourceKind
  sourceStatusLabel: string
  sourceDetails: string[]
  sourceMode: 'structured' | 'legacy-reports' | 'ab-summary'
  /** 兼容字段：等于 causalAttributionAllowed */
  comparable: boolean
  /** 配置可比：固定配置完整一致 + 生效开关完整且仅一个实际变量变化 */
  configComparable: boolean
  /** 结果可比：有实际有效配对结果且无冲突/无效/计划外/分母声明不一致 */
  resultsComparable: boolean
  /**
   * 支持真实实验因果归因：配置可比 && 结果可比 && 归因证据完整 && 报告未声明不可比
   * && 来源为真实采集 && 固定配置已由两侧真实运行证据确认。
   */
  causalAttributionAllowed: boolean
  /** 是否允许真实实验归因（与 causalAttributionAllowed 一致，语义更明确）。 */
  realExperimentAttributionAllowed: boolean
  /** 合成教学样例是否允许样本内单变量算法演示（明确不代表真实效果）。 */
  syntheticDemoAllowed: boolean
  /** 归因范围：real=真实实验可归因；synthetic_sample=仅合成样本内演示；none=不可归因。 */
  attributionScope: 'real' | 'synthetic_sample' | 'none'
  /** 固定配置证据级别：实测固定 / 仅人工声明 / 冲突 / 缺失。 */
  fixedVerification: 'verified' | 'declared_only' | 'conflict' | 'missing'
  fixedVerificationLabel: string
  fixedVerified: boolean
  /** 归因证据阻断项（触发路径/回退/无触发/来源/固定证据等，独立于配置与结果可比性）。 */
  attributionBlockers: string[]
  configStatusLabel: string
  resultsStatusLabel: string
  causalStatusLabel: string
  reasons: string[]
  warnings: string[]
  fixedFields: ComparisonConfigField[]
  fixedConsistent: boolean
  variableName: string
  variableBaseline: string
  variableVariant: string
  singleVariableOk: boolean
  countsAvailable: boolean
  counts: ComparisonCounts
  units: ComparisonUnit[]
  denominatorsText: string
  executionScopeText: string
  meanNote: string
  legacy?: LegacyComparisonSummary
  exportAvailable: false
  exportNote: string
}

export interface ComparisonBuildResult {
  view: ComparisonReportView | null
  error: string
}

const NOT_RECORDED = '未记录'

const OUTCOME_LABELS: Record<string, string> = {
  hit: '命中',
  miss: '未命中',
  skipped: '跳过',
  failed: '失败',
  not_run: '未运行',
  reused: '复用结果',
  '': NOT_RECORDED
}

function asText(value: unknown): string {
  if (typeof value === 'string') return value.trim()
  if (typeof value === 'number' && Number.isFinite(value)) return String(value)
  if (typeof value === 'boolean') return value ? '是' : '否'
  return ''
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

function stableStringify(value: unknown): string {
  if (value === null || typeof value !== 'object') return JSON.stringify(value)
  if (Array.isArray(value)) return `[${value.map((item) => stableStringify(item)).join(',')}]`
  const record = value as Record<string, unknown>
  return `{${Object.keys(record)
    .sort()
    .map((key) => `${JSON.stringify(key)}:${stableStringify(record[key])}`)
    .join(',')}}`
}

function formatSwitchValue(value: unknown): string {
  if (value === undefined) return '未设置'
  if (value === null) return 'null'
  if (typeof value === 'string') return value === '' ? '""' : value
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  return stableStringify(value)
}

function isRecordedSwitchValue(value: unknown): boolean {
  return value !== undefined && value !== null
}

function formatFixedValue(value: unknown): string {
  if (value === undefined || value === null || value === '') return NOT_RECORDED
  if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') {
    return String(value)
  }
  const record = asRecord(value)
  if (record) {
    const id = asText(record.id) || asText(record.name) || asText(record.version)
    const version = asText(record.version)
    if (id && version && id !== version) return `${id}@${version}`
    if (id) return id
  }
  return stableStringify(value)
}

function normalizeOutcome(value: unknown): string {
  return asText(value).toLowerCase()
}

function normalizeSourceKind(value: unknown): ComparisonSourceKind {
  if (typeof value !== 'string') return 'unknown'
  const text = value.trim().toLowerCase()
  if (text === 'real' || text === 'collected' || text === 'live') return 'real'
  if (text === 'synthetic' || text === 'simulated' || text === 'mock' || text === 'fixture') {
    return 'synthetic'
  }
  if (text === 'historical_replay' || text === 'replay' || text === 'historical') {
    return 'historical_replay'
  }
  if (text === 'mixed') return 'mixed'
  return 'unknown'
}

function asStringList(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value.map((item) => asText(item)).filter(Boolean)
}

function deriveSourceInfo(raw: Record<string, unknown>): {
  kind: ComparisonSourceKind
  synthetic: boolean
  label: string
  details: string[]
} {
  const source = asRecord(raw.source)
  const baseKind = source && source.baseline !== undefined ? normalizeSourceKind(source.baseline) : null
  const variantKind =
    source && source.variant !== undefined ? normalizeSourceKind(source.variant) : null
  const combinedKind =
    source && (source.combined !== undefined || source.kind !== undefined)
      ? normalizeSourceKind(source.combined ?? source.kind)
      : null
  const topKind = raw.source_kind !== undefined ? normalizeSourceKind(raw.source_kind) : null
  const explicitSynthetic = raw.synthetic === true

  let kind: ComparisonSourceKind
  if (baseKind && variantKind) {
    if (combinedKind && combinedKind !== 'unknown') {
      kind = combinedKind
    } else if (baseKind === variantKind) {
      kind = baseKind
    } else if (baseKind === 'unknown' && variantKind === 'unknown') {
      kind = 'unknown'
    } else {
      kind = 'mixed'
    }
  } else if (combinedKind) {
    kind = combinedKind
  } else if (topKind) {
    kind = topKind
  } else if (explicitSynthetic) {
    kind = 'synthetic'
  } else {
    // 旧版 synthetic=false 不能推断为真实来源。
    kind = 'unknown'
  }

  const synthetic =
    explicitSynthetic ||
    kind === 'synthetic' ||
    baseKind === 'synthetic' ||
    variantKind === 'synthetic'
  const details: string[] = []
  if (baseKind && variantKind) {
    details.push(`baseline：${SOURCE_KIND_LABELS[baseKind]}`)
    details.push(`variant：${SOURCE_KIND_LABELS[variantKind]}`)
  }
  const baseLabel = SOURCE_KIND_LABELS[kind]
  const label =
    synthetic && kind !== 'synthetic' && kind !== 'mixed'
      ? `${baseLabel}（含合成）`
      : baseLabel
  return { kind, synthetic, label, details }
}

export function outcomeLabel(outcome: string): string {
  return OUTCOME_LABELS[outcome] ?? (outcome || NOT_RECORDED)
}

function emptyCounts(): ComparisonCounts {
  return {
    improved: 0,
    regressed: 0,
    tied: 0,
    tiedHit: 0,
    tiedMiss: 0,
    notRun: 0,
    reused: 0,
    skipped: 0,
    failed: 0,
    incomparable: 0,
    unexpected: 0,
    conflict: 0,
    invalid: 0,
    baselineExecuted: 0,
    variantExecuted: 0,
    actualDenominator: 0,
    planned: 0
  }
}

function buildDenominatorsText(counts: ComparisonCounts): string {
  const parts = [
    `计划 ${counts.planned} 题·轮`,
    `实际有效分母 ${counts.actualDenominator}`,
    `复用结果 ${counts.reused}`,
    `跳过 ${counts.skipped}`,
    `失败 ${counts.failed}`,
    `未运行 ${counts.notRun}`,
    `不可比 ${counts.incomparable}`
  ]
  if (counts.unexpected) parts.push(`计划外 ${counts.unexpected}`)
  if (counts.conflict) parts.push(`冲突 ${counts.conflict}`)
  if (counts.invalid) parts.push(`无效 ${counts.invalid}`)
  return parts.join('；')
}

function buildExecutionScopeText(counts: ComparisonCounts): string {
  const excluded = counts.reused + counts.skipped + counts.failed + counts.notRun + counts.incomparable + counts.unexpected + counts.invalid
  return [
    `可解释范围：仅对实际有效配对的 ${counts.actualDenominator} 个题目·轮次作描述`,
    `计划 ${counts.planned}`,
    `基线实际执行 ${counts.baselineExecuted}`,
    `对照实际执行 ${counts.variantExecuted}`,
    `配对有效 ${counts.actualDenominator}`,
    `排除 ${excluded}（复用 ${counts.reused} / 跳过 ${counts.skipped} / 失败 ${counts.failed} / 未运行 ${counts.notRun} / 不可比 ${counts.incomparable} / 计划外 ${counts.unexpected} / 无效 ${counts.invalid}）`
  ].join('；')
}

function extractFixedFields(
  fixedRaw: unknown
): { fields: ComparisonConfigField[]; missing: string[] } {
  const fixed = asRecord(fixedRaw)
  const fields: ComparisonConfigField[] = []
  const add = (key: string, label: string, value: unknown) => {
    const text = formatFixedValue(value)
    const missing = text === NOT_RECORDED
    fields.push({ key, label, value: text, missing })
  }
  add('dataset', '数据集', fixed?.dataset)
  add('model', '模型', fixed?.model)
  const indexRecord = asRecord(fixed?.index)
  add('index', '索引版本', indexRecord ? indexRecord.version ?? indexRecord.id ?? indexRecord.name : fixed?.index)
  add(
    'embedding_model',
    'Embedding 模型',
    fixed?.embedding_model ?? indexRecord?.embedding_model
  )
  add('rerank_model', '重排模型', fixed?.rerank_model ?? indexRecord?.rerank_model)
  const other = asRecord(fixed?.other)
  if (other) {
    for (const key of Object.keys(other).sort()) {
      add(`other.${key}`, `其他配置 ${key}`, other[key])
    }
  }
  const requiredKeys = ['dataset', 'model', 'index']
  const missing = fields
    .filter((field) => requiredKeys.includes(field.key) && field.missing)
    .map((field) => field.label)
  return { fields, missing }
}

function mergeFixed(
  topRaw: unknown,
  sideRaw: unknown
): { record: Record<string, unknown> | null; conflicts: string[] } {
  const top = asRecord(topRaw)
  const side = asRecord(sideRaw)
  if (!top && !side) return { record: null, conflicts: [] }
  const record: Record<string, unknown> = { ...(top ?? {}) }
  const conflicts: string[] = []
  if (side) {
    for (const key of Object.keys(side)) {
      if (top && Object.prototype.hasOwnProperty.call(top, key) && stableStringify(top[key]) !== stableStringify(side[key])) {
        conflicts.push(`${key}（顶层 ${formatFixedValue(top[key])} → 单侧 ${formatFixedValue(side[key])}）`)
      }
      record[key] = side[key]
    }
  }
  return { record, conflicts }
}

function compareFixedObjects(
  baselineFixed: Record<string, unknown> | null,
  variantFixed: Record<string, unknown> | null
): string[] {
  if (!baselineFixed || !variantFixed) return []
  const keys = Array.from(new Set([...Object.keys(baselineFixed), ...Object.keys(variantFixed)])).sort()
  const diffs: string[] = []
  for (const key of keys) {
    if (stableStringify(baselineFixed[key]) !== stableStringify(variantFixed[key])) {
      diffs.push(`${key}（${formatFixedValue(baselineFixed[key])} → ${formatFixedValue(variantFixed[key])}）`)
    }
  }
  return diffs
}

const REQUIRED_FIXED_KEYS = ['dataset', 'model', 'index'] as const

const FIXED_VERIFICATION_LABELS: Record<
  ComparisonReportView['fixedVerification'],
  string
> = {
  verified: '实测固定（两侧运行证据确认）',
  declared_only: '仅人工声明（未经实测确认）',
  conflict: '固定配置冲突',
  missing: '固定配置缺失'
}

function fixedFieldPresent(value: unknown): boolean {
  return formatFixedValue(value) !== NOT_RECORDED
}

function comparableFixedValue(key: string, value: unknown): unknown {
  const record = asRecord(value)
  if (!record) return value
  if (key === 'index') {
    return record.version ?? record.id ?? record.name ?? value
  }
  if (key === 'dataset') {
    return {
      id: record.id ?? record.name ?? null,
      version: record.version ?? null
    }
  }
  return value
}

function deriveFixedVerification(
  configEvidence: Record<string, unknown> | null,
  baseline: Record<string, unknown> | null,
  variant: Record<string, unknown> | null,
  topFixed: unknown,
  baseFixed: Record<string, unknown> | null,
  variantFixed: Record<string, unknown> | null,
  fixedConsistent: boolean,
  hasFixedConflict: boolean
): { status: ComparisonReportView['fixedVerification']; verified: boolean; reasons: string[] } {
  const reasons: string[] = []
  const baseEvidence = asRecord(configEvidence?.baseline)
  const variantEvidence = asRecord(configEvidence?.variant)
  const baseActual =
    asRecord(baseEvidence?.actual_fixed_evidence) ??
    asRecord(baseline?.actual_fixed_evidence)
  const variantActual =
    asRecord(variantEvidence?.actual_fixed_evidence) ??
    asRecord(variant?.actual_fixed_evidence)
  const effectiveBase = baseFixed ?? variantFixed ?? asRecord(topFixed)
  const effectiveVariant = variantFixed ?? baseFixed ?? asRecord(topFixed)

  if (hasFixedConflict) {
    reasons.push('固定配置存在冲突，不能确认固定条件')
    return { status: 'conflict', verified: false, reasons }
  }
  if (!fixedConsistent) {
    return { status: 'missing', verified: false, reasons }
  }
  const hasAnyFixed =
    Object.keys(asRecord(topFixed) ?? {}).length > 0 ||
    Object.keys(baseFixed ?? {}).length > 0 ||
    Object.keys(variantFixed ?? {}).length > 0 ||
    Object.keys(baseActual ?? {}).length > 0 ||
    Object.keys(variantActual ?? {}).length > 0
  if (!hasAnyFixed) {
    reasons.push('固定配置缺失，无法确认模型/索引/题集固定')
    return { status: 'missing', verified: false, reasons }
  }
  const actualConfirmed =
    baseActual !== null &&
    variantActual !== null &&
    REQUIRED_FIXED_KEYS.every(
      (key) =>
        fixedFieldPresent(baseActual[key]) &&
        fixedFieldPresent(variantActual[key]) &&
        fixedFieldPresent(effectiveBase?.[key]) &&
        fixedFieldPresent(effectiveVariant?.[key]) &&
        stableStringify(comparableFixedValue(key, baseActual[key])) ===
          stableStringify(comparableFixedValue(key, effectiveBase?.[key])) &&
        stableStringify(comparableFixedValue(key, variantActual[key])) ===
          stableStringify(comparableFixedValue(key, effectiveVariant?.[key]))
    )
  if (actualConfirmed && fixedConsistent) {
    return { status: 'verified', verified: true, reasons }
  }
  const missingActual = REQUIRED_FIXED_KEYS.filter(
    (key) =>
      !baseActual ||
      !variantActual ||
      !fixedFieldPresent(baseActual[key]) ||
      !fixedFieldPresent(variantActual[key])
  )
  reasons.push(
    missingActual.length
      ? `固定配置仅人工声明，两侧真实运行证据缺少实测确认：${missingActual.join('、')}`
      : '固定配置仅人工声明，未经两侧真实运行证据确认'
  )
  return { status: 'declared_only', verified: false, reasons }
}

function classifySide(
  outcome: string,
  status: string,
  flags: { reused?: unknown; skipped?: unknown; failed?: unknown }
): 'valid' | 'reused' | 'skipped' | 'failed' | 'not_run' | 'incomparable' {
  if (flags.reused === true || status === 'reused' || outcome === 'reused') return 'reused'
  if (flags.skipped === true || status === 'skipped' || outcome === 'skipped') return 'skipped'
  if (flags.failed === true || status === 'failed' || status === 'error' || outcome === 'failed') {
    return 'failed'
  }
  if (status === 'incomparable') return 'incomparable'
  if (status === 'not_run' || outcome === 'not_run' || outcome === '') return 'not_run'
  if (outcome === 'hit' || outcome === 'miss') return 'valid'
  return 'incomparable'
}

function makeUnit(
  questionId: string,
  round: number,
  baselineOutcome: string,
  variantOutcome: string,
  delta: ComparisonDelta,
  reason: string,
  evidence: string,
  extras: Partial<ComparisonUnit> = {}
): ComparisonUnit {
  return {
    key: `${questionId}::r${round}`,
    questionId,
    round,
    baselineOutcome: baselineOutcome || NOT_RECORDED,
    variantOutcome: variantOutcome || NOT_RECORDED,
    delta,
    deltaLabel: COMPARISON_DELTA_LABELS[delta],
    reason,
    evidence,
    ...extras
  }
}

interface ParsedRow {
  unit: ComparisonUnit | null
  invalidReason: string
  signature: string
}

function parseStructuredRow(raw: unknown): ParsedRow {
  const record = asRecord(raw)
  if (!record) return { unit: null, invalidReason: '结果条目不是对象', signature: '' }
  const questionId = asText(record.question_id) || asText(record.questionId) || asText(record.id)
  if (!questionId) return { unit: null, invalidReason: '结果条目缺少 question_id', signature: '' }

  let round = 1
  if (record.round !== undefined && record.round !== null) {
    const roundNumber = Number(record.round)
    if (!Number.isInteger(roundNumber) || roundNumber < 1) {
      return { unit: null, invalidReason: `非法轮次：${String(record.round)}`, signature: '' }
    }
    round = roundNumber
  }

  const baseline = normalizeOutcome(record.baseline ?? record.before ?? record.baseline_outcome)
  const variant = normalizeOutcome(record.variant ?? record.after ?? record.variant_outcome)
  const baselineStatus = asText(record.baseline_status).toLowerCase()
  const variantStatus = asText(record.variant_status).toLowerCase()
  const evidence = asText(record.evidence)
  const incomparableReason = asText(record.incomparable_reason) || asText(record.incomparableReason)
  const baseState = classifySide(baseline, baselineStatus, {
    reused: record.reused === true ? true : undefined,
    skipped: record.baseline_skipped ?? record.skipped,
    failed: record.baseline_failed ?? record.failed
  })
  const variantState = classifySide(variant, variantStatus, {
    reused: record.reused === true ? true : undefined,
    skipped: record.variant_skipped ?? record.skipped,
    failed: record.variant_failed ?? record.failed
  })
  const baselineExecuted = baseState === 'valid'
  const variantExecuted = variantState === 'valid'
  const signature = stableStringify({
    baseline,
    variant,
    baselineStatus,
    variantStatus,
    reused: record.reused === true,
    baselineSkipped: record.baseline_skipped ?? record.skipped ?? null,
    variantSkipped: record.variant_skipped ?? record.skipped ?? null,
    baselineFailed: record.baseline_failed ?? record.failed ?? null,
    variantFailed: record.variant_failed ?? record.failed ?? null,
    incomparableReason,
    reason: asText(record.reason)
  })
  const conflictFlag = record.conflict === true || record.round_conflict === true
  const extras: Partial<ComparisonUnit> = {
    baselineExecuted,
    variantExecuted,
    ...(conflictFlag ? { conflict: true, baselineExecuted: false, variantExecuted: false } : {})
  }

  const explicitReused = record.reused === true
  const sideState =
    baseState === 'reused' || variantState === 'reused' || explicitReused
      ? 'reused'
      : baseState === 'skipped' || variantState === 'skipped'
        ? 'skipped'
        : baseState === 'failed' || variantState === 'failed'
          ? 'failed'
          : baseState === 'not_run' || variantState === 'not_run'
            ? 'not_run'
            : baseState === 'incomparable' || variantState === 'incomparable'
              ? 'incomparable'
              : 'valid'

  let unit: ComparisonUnit
  if (incomparableReason || conflictFlag) {
    unit = makeUnit(
      questionId,
      round,
      baseline,
      variant,
      'incomparable',
      incomparableReason || asText(record.reason) || '同一题目与轮次存在冲突记录，标记为不可比',
      evidence,
      extras
    )
  } else if (sideState === 'reused') {
    unit = makeUnit(
      questionId,
      round,
      baseline,
      variant,
      'reused',
      asText(record.reason) || '结果复用，未重新执行（不计入实际有效分母）',
      evidence,
      extras
    )
  } else if (sideState === 'skipped') {
    unit = makeUnit(
      questionId,
      round,
      baseline,
      variant,
      'skipped',
      asText(record.reason) || '运行被跳过（不计入实际有效分母）',
      evidence,
      extras
    )
  } else if (sideState === 'failed') {
    unit = makeUnit(
      questionId,
      round,
      baseline,
      variant,
      'failed',
      asText(record.reason) || '运行失败（不计入实际有效分母）',
      evidence,
      extras
    )
  } else if (sideState === 'not_run') {
    unit = makeUnit(
      questionId,
      round,
      baseline,
      variant,
      'not_run',
      asText(record.reason) || '未运行或缺少结果（不计入实际有效分母）',
      evidence,
      extras
    )
  } else if (sideState === 'incomparable') {
    unit = makeUnit(
      questionId,
      round,
      baseline,
      variant,
      'incomparable',
      asText(record.reason) ||
        `无法识别的结果值（baseline=${baseline || '空'}，variant=${variant || '空'}）`,
      evidence,
      extras
    )
  } else if (baseline === 'miss' && variant === 'hit') {
    unit = makeUnit(questionId, round, baseline, variant, 'improved', '基线未命中 → 对照命中', evidence, extras)
  } else if (baseline === 'hit' && variant === 'miss') {
    unit = makeUnit(questionId, round, baseline, variant, 'regressed', '基线命中 → 对照未命中', evidence, extras)
  } else {
    unit = makeUnit(
      questionId,
      round,
      baseline,
      variant,
      'tied',
      baseline === 'hit' ? '两侧均命中' : '两侧均未命中',
      evidence,
      extras
    )
  }
  return { unit, invalidReason: '', signature }
}

function tallyUnits(counts: ComparisonCounts, units: ComparisonUnit[]): void {
  for (const unit of units) {
    if (unit.delta !== 'unexpected' && !unit.conflict && unit.planned !== false) {
      if (unit.baselineExecuted) counts.baselineExecuted += 1
      if (unit.variantExecuted) counts.variantExecuted += 1
    }
    switch (unit.delta) {
      case 'improved':
        counts.improved += 1
        counts.actualDenominator += 1
        break
      case 'regressed':
        counts.regressed += 1
        counts.actualDenominator += 1
        break
      case 'tied':
        counts.tied += 1
        counts.actualDenominator += 1
        if (unit.baselineOutcome === 'hit' && unit.variantOutcome === 'hit') counts.tiedHit += 1
        else counts.tiedMiss += 1
        break
      case 'not_run':
        counts.notRun += 1
        break
      case 'reused':
        counts.reused += 1
        break
      case 'skipped':
        counts.skipped += 1
        break
      case 'failed':
        counts.failed += 1
        break
      case 'unexpected':
        counts.unexpected += 1
        break
      case 'incomparable':
        counts.incomparable += 1
        if (unit.conflict) counts.conflict += 1
        break
    }
  }
}

function buildLegacyReports(raw: Record<string, unknown>): ComparisonBuildResult {
  const reports = Array.isArray(raw.reports) ? raw.reports.map(asRecord).filter(Boolean) : []
  if (reports.length < 2) {
    return { view: null, error: '旧报告对照至少需要两份报告（reports[0] / reports[1]）。' }
  }
  const first = reports[0] as Record<string, unknown>
  const second = reports[1] as Record<string, unknown>
  const answered1 = Number(first.answered ?? 0)
  const answered2 = Number(second.answered ?? 0)
  const skipped1 = Number(first.skipped ?? 0)
  const skipped2 = Number(second.skipped ?? 0)
  const denom1 = answered1 + skipped1
  const denom2 = answered2 + skipped2
  const recorded1 = first.recorded_effective_switches !== false
  const recorded2 = second.recorded_effective_switches !== false
  const denominatorIssue =
    answered1 !== answered2 ||
    skipped1 !== skipped2 ||
    denom1 !== denom2 ||
    /未跳过|分母/.test(asText(first.coverage_note) + asText(second.coverage_note))
  const reasons: string[] = []
  if (!recorded1 || !recorded2) {
    reasons.push('两份旧报告均未记录实际生效开关（recorded_effective_switches=false），无法确认单变量变化')
  }
  if (denominatorIssue) {
    reasons.push(
      `实际分母不一致且只统计部分题：v1 已答 ${answered1}/${denom1}（跳过 ${skipped1}），v2 已答 ${answered2}/${denom2}（跳过 ${skipped2}）`
    )
  }
  reasons.push('缺少固定题集、模型与索引版本记录，无法确认其他配置保持一致')
  if (raw.causal_attribution_supported === false) {
    reasons.push('报告自身声明不支持因果归因（causal_attribution_supported=false）')
  }
  const counts = emptyCounts()
  const legacy: LegacyComparisonSummary = {
    answeredV1: `${answered1}/${denom1}`,
    answeredV2: `${answered2}/${denom2}`,
    skippedV1: String(skipped1),
    skippedV2: String(skipped2),
    denominatorIssue,
    observedDifferencePp: asText(raw.observed_difference_pp),
    requiredNextStep: asText(raw.required_next_step)
  }
  const reportId = asText(raw.report_id) || `legacy-reports-${asText(raw.fixture) || 'v1'}`
  const sourceInfo = deriveSourceInfo(raw)
  const view: ComparisonReportView = {
    reportId,
    title: '旧报告对照（未记录生效开关 / 分母不可比）',
    synthetic: sourceInfo.synthetic,
    sourceKind: sourceInfo.kind,
    sourceStatusLabel: sourceInfo.label,
    sourceDetails: sourceInfo.details,
    sourceMode: 'legacy-reports',
    comparable: false,
    configComparable: false,
    resultsComparable: false,
    causalAttributionAllowed: false,
    realExperimentAttributionAllowed: false,
    syntheticDemoAllowed: false,
    attributionScope: 'none',
    fixedVerification: 'missing',
    fixedVerificationLabel: FIXED_VERIFICATION_LABELS.missing,
    fixedVerified: false,
    attributionBlockers: [],
    configStatusLabel: '配置不可比：旧报告缺少固定配置与实际生效开关',
    resultsStatusLabel: '结果不可比：旧报告未提供逐题/轮次对齐结果',
    causalStatusLabel: '不可比 / 拒绝因果归因：旧报告缺少实际生效开关与一致分母，不能把观测差异归因于任何变量',
    reasons,
    warnings: ['旧报告未提供逐题/轮次结果，无法计算改善/退化/持平；仅展示已答数与分母问题。'],
    fixedFields: extractFixedFields(raw.fixed).fields,
    fixedConsistent: false,
    variableName: NOT_RECORDED,
    variableBaseline: NOT_RECORDED,
    variableVariant: NOT_RECORDED,
    singleVariableOk: false,
    countsAvailable: false,
    counts,
    units: [],
    denominatorsText: `已答：v1 ${answered1}/${denom1}，v2 ${answered2}/${denom2}；跳过：v1 ${skipped1}，v2 ${skipped2}；无逐题对齐单元`,
    executionScopeText: '可解释范围：无逐题/轮次对齐单元，仅展示旧报告已答分母问题',
    meanNote: '',
    legacy,
    exportAvailable: false,
    exportNote:
      '回归样本的人工确认、脱敏与导出将与 M3-04 共用同一实现；当前未接入导出动作（界面不显示导出按钮）。'
  }
  return { view, error: '' }
}

function buildAbSummary(raw: Record<string, unknown>): ComparisonBuildResult {
  const perQuestion = Array.isArray(raw.per_question) ? raw.per_question : []
  const units: ComparisonUnit[] = []
  for (const item of perQuestion) {
    const record = asRecord(item)
    if (!record) continue
    const questionId = asText(record.question_id) || asText(record.id)
    if (!questionId) continue
    const roundNumber = Number(record.round ?? 1)
    const round = Number.isInteger(roundNumber) && roundNumber >= 1 ? roundNumber : 1
    const baseline = normalizeOutcome(record.before ?? record.baseline)
    const variant = normalizeOutcome(record.after ?? record.variant)
    const evidence = asText(record.evidence)
    const extras = { baselineExecuted: baseline === 'hit' || baseline === 'miss', variantExecuted: variant === 'hit' || variant === 'miss' }
    if (baseline === 'miss' && variant === 'hit') {
      units.push(makeUnit(questionId, round, baseline, variant, 'improved', '基线未命中 → 对照命中', evidence, extras))
    } else if (baseline === 'hit' && variant === 'miss') {
      units.push(makeUnit(questionId, round, baseline, variant, 'regressed', '基线命中 → 对照未命中', evidence, extras))
    } else if ((baseline === 'hit' || baseline === 'miss') && baseline === variant) {
      units.push(makeUnit(questionId, round, baseline, variant, 'tied', baseline === 'hit' ? '两侧均命中' : '两侧均未命中', evidence, extras))
    } else {
      units.push(
        makeUnit(questionId, round, baseline, variant, 'incomparable', `无法识别的结果值（before=${baseline || '空'}，after=${variant || '空'}）`, evidence, extras)
      )
    }
  }
  const counts = emptyCounts()
  tallyUnits(counts, units)
  counts.planned = units.length
  const reasons: string[] = []
  if (raw.recorded_effective_switches === false || (!asRecord(raw.baseline) && !asRecord(raw.variant))) {
    reasons.push(
      `未记录实际生效开关名与值（仅记录调整描述：${asText(raw.adjustment) || NOT_RECORDED}），无法验证单变量对照`
    )
  }
  reasons.push('缺少固定题集、模型与索引版本记录，无法确认其他配置保持一致')
  const meanNote =
    asText(raw.mean_before) === 'unchanged'
      ? '均分不变，但逐题存在一升一降：不得以均分不变宣称没有变化或调整无效。'
      : asText(raw.mean_note)
  const resultsComparable = counts.actualDenominator > 0 && counts.conflict === 0 && counts.invalid === 0
  const sourceInfo = deriveSourceInfo(raw)
  const view: ComparisonReportView = {
    reportId: asText(raw.report_id) || `ab-summary-${asText(raw.fixture) || 'v1'}`,
    title: '配置调整逐题对照（均分不变仍需看逐题得失）',
    synthetic: sourceInfo.synthetic,
    sourceKind: sourceInfo.kind,
    sourceStatusLabel: sourceInfo.label,
    sourceDetails: sourceInfo.details,
    sourceMode: 'ab-summary',
    comparable: false,
    configComparable: false,
    resultsComparable,
    causalAttributionAllowed: false,
    realExperimentAttributionAllowed: false,
    syntheticDemoAllowed: false,
    attributionScope: 'none',
    fixedVerification: 'missing',
    fixedVerificationLabel: FIXED_VERIFICATION_LABELS.missing,
    fixedVerified: false,
    attributionBlockers: [],
    configStatusLabel: '配置不可比：缺少实际生效开关与固定配置记录',
    resultsStatusLabel: resultsComparable
      ? `结果可描述：实际有效配对 ${counts.actualDenominator} 题·轮（仅逐题差异，不支持归因）`
      : '结果不可比：无有效配对结果',
    causalStatusLabel: '不可比 / 拒绝因果归因：缺少实际生效开关与固定配置记录，仅展示逐题结果差异',
    reasons,
    warnings: ['仅有调整描述与逐题前后结果，未记录具体开关名/值及固定题集、模型、索引。'],
    fixedFields: extractFixedFields(raw.fixed).fields,
    fixedConsistent: false,
    variableName: asText(raw.adjustment) || NOT_RECORDED,
    variableBaseline: NOT_RECORDED,
    variableVariant: NOT_RECORDED,
    singleVariableOk: false,
    countsAvailable: true,
    counts,
    units,
    denominatorsText: buildDenominatorsText(counts),
    executionScopeText: buildExecutionScopeText(counts),
    meanNote,
    exportAvailable: false,
    exportNote:
      '回归样本的人工确认、脱敏与导出将与 M3-04 共用同一实现；当前未接入导出动作（界面不显示导出按钮）。'
  }
  return { view, error: '' }
}

function extractPlanQuestions(rawQuestions: unknown): { questions: string[]; warnings: string[]; error: string } {
  if (rawQuestions === undefined || rawQuestions === null) return { questions: [], warnings: [], error: '' }
  if (!Array.isArray(rawQuestions)) return { questions: [], warnings: [], error: '对照报告的 questions 必须是数组。' }
  if (rawQuestions.length > COMPARISON_LIMITS.maxQuestions) {
    return {
      questions: [],
      warnings: [],
      error: `计划题目数量超过上限（${rawQuestions.length} > ${COMPARISON_LIMITS.maxQuestions}）。`
    }
  }
  const questions: string[] = []
  const seen = new Set<string>()
  const warnings: string[] = []
  for (const item of rawQuestions) {
    const record = asRecord(item)
    const id = typeof item === 'string' ? item.trim() : asText(record?.id ?? record?.question_id)
    if (!id) {
      warnings.push('计划题目中存在空/无效条目，已忽略。')
      continue
    }
    if (seen.has(id)) {
      warnings.push(`计划题目 ${id} 重复出现，已去重。`)
      continue
    }
    seen.add(id)
    questions.push(id)
  }
  return { questions, warnings, error: '' }
}

function extractPlanRounds(rawRounds: unknown): { rounds: number[]; error: string } {
  if (rawRounds === undefined || rawRounds === null) return { rounds: [], error: '' }
  const rounds: number[] = []
  const add = (value: unknown): string => {
    const round = Number(value)
    if (!Number.isInteger(round) || round < 1) return `轮次配置非法：${String(value)}`
    if (round > COMPARISON_LIMITS.maxRounds) {
      return `轮次数量超过上限（${round} > ${COMPARISON_LIMITS.maxRounds}）。`
    }
    if (!rounds.includes(round)) rounds.push(round)
    return ''
  }
  if (typeof rawRounds === 'number') {
    if (!Number.isInteger(rawRounds) || rawRounds < 1) {
      return { rounds: [], error: `轮次配置非法：${String(rawRounds)}` }
    }
    if (rawRounds > COMPARISON_LIMITS.maxRounds) {
      return { rounds: [], error: `轮次数量超过上限（${rawRounds} > ${COMPARISON_LIMITS.maxRounds}）。` }
    }
    for (let round = 1; round <= rawRounds; round += 1) rounds.push(round)
    return { rounds, error: '' }
  }
  if (Array.isArray(rawRounds)) {
    if (rawRounds.length > COMPARISON_LIMITS.maxRounds) {
      return { rounds: [], error: `轮次数组长度超过上限（${rawRounds.length} > ${COMPARISON_LIMITS.maxRounds}）。` }
    }
    for (const item of rawRounds) {
      const error = add(item)
      if (error) return { rounds: [], error }
    }
    return { rounds, error: '' }
  }
  return { rounds: [], error: `轮次配置非法：${String(rawRounds)}` }
}

function buildStructured(raw: Record<string, unknown>): ComparisonBuildResult {
  const results = raw.results
  if (!Array.isArray(results)) {
    return { view: null, error: '对照报告缺少 results 数组（需按题目与轮次提供基线/对照结果）。' }
  }
  if (results.length > COMPARISON_LIMITS.maxResultRows) {
    return {
      view: null,
      error: `结果条目数量超过上限（${results.length} > ${COMPARISON_LIMITS.maxResultRows}）。`
    }
  }

  const baseline = asRecord(raw.baseline)
  const variant = asRecord(raw.variant)
  const reasons: string[] = []
  const warnings: string[] = []
  const sourceInfo = deriveSourceInfo(raw)
  const configEvidence = asRecord(raw.config_evidence)
  const externalConfigConflicts = Array.from(
    new Set([
      ...asStringList(raw.config_conflicts),
      ...asStringList(raw.question_conflicts),
      ...asStringList(raw.fixed_conflicts),
      ...asStringList(configEvidence?.conflicts),
      ...asStringList(configEvidence?.fixed_conflicts),
      ...asStringList(configEvidence?.question_conflicts)
    ])
  )
  for (const conflict of externalConfigConflicts) reasons.push(conflict)
  const roundConflicts = Array.from(
    new Set([
      ...asStringList(raw.round_conflicts),
      ...asStringList(configEvidence?.round_conflicts)
    ])
  )
  const roundWarnings = Array.from(
    new Set([
      ...asStringList(raw.round_warnings),
      ...asStringList(configEvidence?.round_warnings)
    ])
  )
  const attributionConflicts = Array.from(
    new Set([
      ...asStringList(raw.attribution_conflicts),
      ...asStringList(configEvidence?.attribution_conflicts)
    ])
  )
  for (const conflict of roundConflicts) reasons.push(conflict)
  warnings.push(...roundWarnings)
  const attributionBlockers: string[] = []
  for (const conflict of attributionConflicts) {
    attributionBlockers.push(conflict)
    reasons.push(conflict)
  }
  const rawAttribution = asRecord(raw.attribution)
  if (rawAttribution) {
    if (
      rawAttribution.ready === false &&
      !attributionBlockers.some((text) => text.includes('attribution.ready=false'))
    ) {
      const text = '源报告 attribution.ready=false（实际问答路径归因证据不完整），不支持归因'
      attributionBlockers.push(text)
      reasons.push(text)
    }
    if (
      typeof rawAttribution.triggered_rounds === 'number' &&
      rawAttribution.triggered_rounds <= 0 &&
      !attributionBlockers.some((text) => text.includes('triggered_rounds=0'))
    ) {
      const text = '源报告 attribution.triggered_rounds=0（实验未实际触发），不支持归因'
      attributionBlockers.push(text)
      reasons.push(text)
    }
  }
  if (sourceInfo.kind === 'unknown') {
    warnings.push('来源状态未记录或未知，按未知处理，不默认为真实来源。')
  } else if (sourceInfo.kind !== 'real') {
    warnings.push('报告包含合成/历史回放/混合来源，结果仅用于计算展示，不代表真实效果。')
  }

  // 固定配置：顶层 fixed 与单侧 fixed 都必须参与解析与冲突核对，不能只比较两侧显式 fixed。
  const topFixed = raw.fixed
  const baseMerged = mergeFixed(topFixed, baseline?.fixed)
  const variantMerged = mergeFixed(topFixed, variant?.fixed)
  const baseFixed = baseMerged.record
  const variantFixed = variantMerged.record
  const fixedConflicts = [...baseMerged.conflicts, ...variantMerged.conflicts]
  if (fixedConflicts.length) {
    reasons.push(`固定配置不一致：${fixedConflicts.join('；')}`)
  }
  const fixedDiffs = compareFixedObjects(baseFixed, variantFixed)
  if (fixedDiffs.length) {
    reasons.push(`固定配置不一致：${fixedDiffs.join('；')}`)
  }
  const displayFixed = baseFixed ?? variantFixed ?? topFixed
  const baseFixedCheck = extractFixedFields(baseFixed)
  const variantFixedCheck = extractFixedFields(variantFixed)
  const missingFixed = Array.from(new Set([...baseFixedCheck.missing, ...variantFixedCheck.missing]))
  const fixedComplete = missingFixed.length === 0
  if (!fixedComplete) {
    reasons.push(`固定配置记录不完整（缺少：${missingFixed.join('、')}）`)
  }
  const fixedConsistent =
    fixedComplete &&
    fixedConflicts.length === 0 &&
    fixedDiffs.length === 0 &&
    asStringList(raw.fixed_conflicts).length === 0
  const fixedVerificationResult = deriveFixedVerification(
    configEvidence,
    baseline,
    variant,
    topFixed,
    baseFixed,
    variantFixed,
    fixedConsistent,
    fixedConflicts.length > 0 ||
      fixedDiffs.length > 0 ||
      asStringList(raw.fixed_conflicts).length > 0
  )
  if (!fixedVerificationResult.verified) {
    for (const reason of fixedVerificationResult.reasons) {
      if (!reasons.includes(reason)) reasons.push(reason)
    }
  }

  const baseSwitches = asRecord(baseline?.effective_switches)
  const variantSwitches = asRecord(variant?.effective_switches)
  const recorded =
    raw.recorded_effective_switches !== false &&
    baseline?.recorded_effective_switches !== false &&
    variant?.recorded_effective_switches !== false &&
    baseSwitches !== null &&
    variantSwitches !== null
  let singleVariableOk = false
  let variableName = NOT_RECORDED
  let variableBaseline = NOT_RECORDED
  let variableVariant = NOT_RECORDED
  if (!recorded) {
    reasons.push('未记录实际生效开关（需要 baseline/variant 的 effective_switches 且未标记 recorded_effective_switches=false）')
  } else {
    const baseRecord = baseSwitches as Record<string, unknown>
    const variantRecord = variantSwitches as Record<string, unknown>
    const keys = Array.from(new Set([...Object.keys(baseRecord), ...Object.keys(variantRecord)])).sort()
    const missingBase = keys.filter((key) => !Object.prototype.hasOwnProperty.call(baseRecord, key) || !isRecordedSwitchValue(baseRecord[key]))
    const missingVariant = keys.filter(
      (key) => !Object.prototype.hasOwnProperty.call(variantRecord, key) || !isRecordedSwitchValue(variantRecord[key])
    )
    if (missingBase.length || missingVariant.length) {
      const parts: string[] = []
      if (missingBase.length) parts.push(`baseline 缺少 ${missingBase.join('、')}`)
      if (missingVariant.length) parts.push(`variant 缺少 ${missingVariant.join('、')}`)
      reasons.push(`实际生效开关键集/有效值不完整（${parts.join('；')}），缺值不可认作变量变化`)
    } else {
      const changed = keys.filter(
        (key) => stableStringify(baseRecord[key]) !== stableStringify(variantRecord[key])
      )
      const changedKey = changed[0]
      if (changed.length === 1 && changedKey) {
        singleVariableOk = true
        variableName = changedKey
        variableBaseline = formatSwitchValue(baseRecord[changedKey])
        variableVariant = formatSwitchValue(variantRecord[changedKey])
      } else if (changed.length === 0) {
        reasons.push('未检测到实际生效变量变化（单变量对照需要恰好一个实际生效变量不同）')
      } else {
        reasons.push(
          `同时改变 ${changed.length} 个实际生效变量：${changed
            .map(
              (key) =>
                `${key}（${formatSwitchValue(baseRecord[key])} → ${formatSwitchValue(variantRecord[key])}）`
            )
            .join('；')}，不满足单变量对照`
        )
      }
    }
  }

  const reportReason = raw.incomparable_reason
  const reportReasons: string[] = []
  if (typeof reportReason === 'string' && reportReason.trim()) {
    reportReasons.push(reportReason.trim())
  } else if (Array.isArray(reportReason)) {
    for (const item of reportReason) {
      const text = asText(item)
      if (text) reportReasons.push(text)
    }
  }
  reasons.push(...reportReasons)

  // 计划分母：questions × rounds 先校验预算，再锁定网格；结果中计划外单元单列，不能顶替缺项。
  const questionPlan = extractPlanQuestions(raw.questions)
  const roundPlan = extractPlanRounds(raw.rounds)
  if (questionPlan.error) return { view: null, error: questionPlan.error }
  if (roundPlan.error) return { view: null, error: roundPlan.error }
  warnings.push(...questionPlan.warnings)
  const plannedQuestionIds = questionPlan.questions
  const roundValues = roundPlan.rounds
  const hasPlan = plannedQuestionIds.length > 0 && roundValues.length > 0
  const plannedKeys = new Set<string>()
  const planOrder: string[] = []
  if (hasPlan) {
    const cellCount = plannedQuestionIds.length * roundValues.length
    if (cellCount > COMPARISON_LIMITS.maxPlannedCells) {
      return {
        view: null,
        error: `计划展开总量超过上限（${plannedQuestionIds.length} 题 × ${roundValues.length} 轮 = ${cellCount} > ${COMPARISON_LIMITS.maxPlannedCells}）。`
      }
    }
    for (const questionId of plannedQuestionIds) {
      for (const round of roundValues) {
        const key = `${questionId}::r${round}`
        plannedKeys.add(key)
        planOrder.push(key)
      }
    }
  }

  // 解析结果并按题目+轮次分组：重复且内容冲突的单元整体标记不可比，输入顺序不影响结论。
  const rowsByKey = new Map<string, ParsedRow[]>()
  const keyOrder: string[] = []
  let invalidCount = 0
  const invalidReasons = new Set<string>()
  for (const item of results) {
    const parsed = parseStructuredRow(item)
    if (!parsed.unit) {
      invalidCount += 1
      if (parsed.invalidReason) invalidReasons.add(parsed.invalidReason)
      continue
    }
    const key = parsed.unit.key
    if (!rowsByKey.has(key)) {
      rowsByKey.set(key, [])
      keyOrder.push(key)
    }
    rowsByKey.get(key)?.push(parsed)
  }
  if (invalidCount > 0) {
    const detail = invalidReasons.size ? `：${Array.from(invalidReasons).join('；')}` : ''
    warnings.push(`存在 ${invalidCount} 条无效结果条目${detail}，已排除且不支持归因。`)
  }

  const unitMap = new Map<string, ComparisonUnit>()
  for (const key of keyOrder) {
    const rows = rowsByKey.get(key) ?? []
    const first = rows[0]
    if (!first?.unit) continue
    let unit = first.unit
    if (rows.length > 1) {
      const signatures = new Set(rows.map((row) => row.signature))
      if (signatures.size > 1) {
        warnings.push(`题目 ${unit.questionId} 第 ${unit.round} 轮存在重复结果且内容冲突，已标记不可比。`)
        unit = makeUnit(
          unit.questionId,
          unit.round,
          unit.baselineOutcome,
          unit.variantOutcome,
          'incomparable',
          `同一题目与轮次存在冲突记录（${rows.length} 条），标记为不可比，不计入实际有效分母`,
          unit.evidence,
          { conflict: true, baselineExecuted: false, variantExecuted: false }
        )
      } else {
        warnings.push(`题目 ${unit.questionId} 第 ${unit.round} 轮存在重复结果，内容一致，已去重。`)
      }
    }
    if (hasPlan && !plannedKeys.has(key)) {
      unit = makeUnit(
        unit.questionId,
        unit.round,
        unit.baselineOutcome,
        unit.variantOutcome,
        'unexpected',
        '计划外单元（不在固定题集/轮次内），单列且不计入计划分母与归因',
        unit.evidence,
        { planned: false, baselineExecuted: false, variantExecuted: false }
      )
    } else {
      unit = { ...unit, planned: true }
    }
    unitMap.set(key, unit)
  }

  if (hasPlan) {
    for (const key of planOrder) {
      if (!unitMap.has(key)) {
        const questionId = plannedQuestionIds.find((id) => key.startsWith(`${id}::r`)) ?? ''
        const round = Number(key.slice(key.lastIndexOf('::r') + 3))
        unitMap.set(
          key,
          makeUnit(
            questionId,
            Number.isFinite(round) && round >= 1 ? round : 1,
            NOT_RECORDED,
            NOT_RECORDED,
            'not_run',
            '计划内未运行（结果缺失）',
            '',
            { planned: true, baselineExecuted: false, variantExecuted: false }
          )
        )
      }
    }
  }

  const units = Array.from(unitMap.values())
  const counts = emptyCounts()
  counts.invalid = invalidCount
  tallyUnits(counts, units)
  counts.planned = hasPlan ? plannedKeys.size : units.length
  if (counts.unexpected > 0) {
    reasons.push(`存在 ${counts.unexpected} 个计划外结果单元，单列且不顶替计划缺项，不支持归因`)
  }
  if (counts.conflict > 0) {
    reasons.push(`存在 ${counts.conflict} 个冲突结果单元（同一题目与轮次记录不一致），结果不可归因`)
  }
  if (counts.invalid > 0) {
    reasons.push(`存在 ${counts.invalid} 条无效结果（缺少题目/非法轮次/非对象），结果不可归因`)
  }
  if (counts.actualDenominator === 0) {
    reasons.push('实际有效分母为 0（没有两侧均有效执行且可配对的题目·轮次），结果不可归因')
  }

  // 声明分母核对：与同一口径的实际计划/执行记录比较；缺失时明确标注，不猜测。
  const denominators = asRecord(raw.denominators)
  let denominatorMismatch = false
  if (denominators) {
    const baseDenom = asRecord(denominators.baseline)
    const varDenom = asRecord(denominators.variant)
    if (!baseDenom || !varDenom) {
      denominatorMismatch = true
      reasons.push('分母声明不完整：需要同时提供 baseline/variant 的 answered 与 total')
    } else {
      const bAns = Number(baseDenom.answered)
      const vAns = Number(varDenom.answered)
      const bTotal = Number(baseDenom.total)
      const vTotal = Number(varDenom.total)
      if (![bAns, vAns, bTotal, vTotal].every((value) => Number.isFinite(value) && value >= 0)) {
        denominatorMismatch = true
        reasons.push('分母声明非法：answered/total 必须是非负数字')
      } else {
        const actualConsistent =
          bTotal === counts.planned &&
          vTotal === counts.planned &&
          bAns === counts.baselineExecuted &&
          vAns === counts.variantExecuted
        if (bAns !== vAns || bTotal !== vTotal) {
          if (actualConsistent) {
            warnings.push(
              `两侧声明已答分母不同（baseline ${bAns}/${bTotal}，variant ${vAns}/${vTotal}），与各自实际执行记录一致；差异来自复用/跳过/失败/未运行，不计入实际有效分母。`
            )
          } else {
            denominatorMismatch = true
            reasons.push(`实际分母不一致：baseline ${bAns}/${bTotal}，variant ${vAns}/${vTotal}`)
          }
        }
        if (!actualConsistent) {
          denominatorMismatch = true
          reasons.push(
            `声明分母与实际执行记录不一致：声明 baseline ${bAns}/${bTotal}、variant ${vAns}/${vTotal}；实际计划 ${counts.planned} 题·轮，实际执行 baseline ${counts.baselineExecuted}、variant ${counts.variantExecuted}`
          )
        }
      }
    }
  } else {
    warnings.push('未声明各侧执行分母（denominators），按结果记录计算实际执行数；缺失声明不猜测。')
  }

  if (
    raw.answer_enabled === false &&
    (counts.baselineExecuted > 0 || counts.variantExecuted > 0) &&
    !attributionBlockers.some((text) => text.includes('answer_enabled=false'))
  ) {
    const text =
      '源报告未启用回答评测（answer_enabled=false）但存在覆盖率/回答记录，证据矛盾，不支持归因'
    attributionBlockers.push(text)
    reasons.push(text)
  }
  const sourceKind = sourceInfo.kind
  const sourceRestrictionText =
    sourceKind === 'synthetic'
      ? '合成数据仅用于样本内单变量算法演示，不代表真实效果，不得作为真实实验结论'
      : sourceKind === 'mixed'
        ? '混合来源（含合成/真实混合）不能作为真实实验结论'
        : sourceKind === 'historical_replay'
          ? '历史回放数据不能作为当前真实实验结论'
          : sourceKind === 'unknown'
            ? '来源未知，未核实为真实采集，不能作为真实实验结论'
            : ''
  if (sourceRestrictionText) {
    if (sourceKind === 'synthetic') {
      warnings.push(sourceRestrictionText)
    } else {
      attributionBlockers.push(sourceRestrictionText)
      reasons.push(sourceRestrictionText)
    }
  }

  const configComparable =
    fixedConsistent && singleVariableOk && externalConfigConflicts.length === 0
  const resultsComparable =
    counts.actualDenominator > 0 &&
    counts.conflict === 0 &&
    counts.invalid === 0 &&
    counts.unexpected === 0 &&
    roundConflicts.length === 0 &&
    !denominatorMismatch
  const reportBlocked = reportReasons.length > 0
  const attributionEvidenceOk = attributionBlockers.length === 0
  const realAttributionAllowed =
    configComparable &&
    resultsComparable &&
    !reportBlocked &&
    attributionEvidenceOk &&
    sourceKind === 'real' &&
    fixedVerificationResult.verified
  const syntheticDemoAllowed =
    configComparable &&
    resultsComparable &&
    !reportBlocked &&
    attributionEvidenceOk &&
    sourceKind === 'synthetic'
  const causalAttributionAllowed = realAttributionAllowed
  const attributionScope: ComparisonReportView['attributionScope'] = realAttributionAllowed
    ? 'real'
    : syntheticDemoAllowed
      ? 'synthetic_sample'
      : 'none'
  const configStatusLabel = configComparable
    ? '配置可比：固定配置一致，仅改变一个实际生效变量'
    : '配置不可比：固定配置或实际生效开关不满足单变量要求'
  const resultsStatusLabel = resultsComparable
    ? `结果可比：实际有效配对 ${counts.actualDenominator} 题·轮`
    : '结果不可比：无有效配对结果，或存在冲突/无效/计划外单元/分母声明不一致'
  let causalStatusLabel: string
  if (realAttributionAllowed) {
    causalStatusLabel = `可作单变量对照并支持归因：固定配置一致，仅改变 ${variableName}（${variableBaseline} → ${variableVariant}）；实际有效分母 ${counts.actualDenominator} 题·轮`
  } else if (syntheticDemoAllowed) {
    causalStatusLabel = `仅合成样本内演示：配置与结果在样本内可比，仅改变 ${variableName}（${variableBaseline} → ${variableVariant}）；合成数据不代表真实效果，不得作为真实实验结论`
  } else if (configComparable && resultsComparable) {
    const blockers = Array.from(
      new Set([
        ...attributionBlockers,
        ...(sourceKind !== 'real' && sourceRestrictionText ? [sourceRestrictionText] : []),
        ...(sourceKind === 'real' && !fixedVerificationResult.verified
          ? fixedVerificationResult.reasons
          : [])
      ])
    ).filter(Boolean)
    causalStatusLabel = `配置与结果可比，但拒绝因果归因：${blockers.length ? blockers.join('；') : '归因证据或来源条件不足'}`
  } else if (configComparable && !resultsComparable) {
    causalStatusLabel = `仅配置可比，拒绝因果归因：结果不可比（实际有效分母 ${counts.actualDenominator} 题·轮），仅展示对齐后的逐题结果与排除原因`
  } else if (!configComparable && resultsComparable) {
    causalStatusLabel = `仅结果可描述，拒绝因果归因：配置不可比（固定配置或实际生效开关不满足单变量要求），仅描述实际有效配对的 ${counts.actualDenominator} 个题目·轮次`
  } else {
    causalStatusLabel = '不可比 / 拒绝因果归因：仅展示对齐后的逐题结果与不可比原因，不将差异归因于任何变量'
  }
  const meanNote =
    asText(raw.mean_before) === 'unchanged'
      ? '均分不变，但逐题结果仍按题目与轮次对齐展示；不得以均分不变宣称没有变化或调整无效。'
      : asText(raw.mean_note)
  const view: ComparisonReportView = {
    reportId: asText(raw.report_id) || asText(raw.id) || '未命名对照报告',
    title: asText(raw.title) || asText(raw.report_id) || '单变量对照报告',
    synthetic: sourceInfo.synthetic,
    sourceKind: sourceInfo.kind,
    sourceStatusLabel: sourceInfo.label,
    sourceDetails: sourceInfo.details,
    sourceMode: 'structured',
    comparable: causalAttributionAllowed,
    configComparable,
    resultsComparable,
    causalAttributionAllowed,
    realExperimentAttributionAllowed: realAttributionAllowed,
    syntheticDemoAllowed,
    attributionScope,
    fixedVerification: fixedVerificationResult.status,
    fixedVerificationLabel: FIXED_VERIFICATION_LABELS[fixedVerificationResult.status],
    fixedVerified: fixedVerificationResult.verified,
    attributionBlockers,
    configStatusLabel,
    resultsStatusLabel,
    causalStatusLabel,
    reasons,
    warnings,
    fixedFields: extractFixedFields(displayFixed).fields,
    fixedConsistent,
    variableName,
    variableBaseline,
    variableVariant,
    singleVariableOk,
    countsAvailable: true,
    counts,
    units,
    denominatorsText: buildDenominatorsText(counts),
    executionScopeText: buildExecutionScopeText(counts),
    meanNote,
    exportAvailable: false,
    exportNote:
      '回归样本的人工确认、脱敏与导出将与 M3-04 共用同一实现；当前未接入导出动作（界面不显示导出按钮）。'
  }
  return { view, error: '' }
}

export function buildComparisonReport(raw: unknown): ComparisonBuildResult {
  const record = asRecord(raw)
  if (!record) return { view: null, error: '报告不是有效的 JSON 对象。' }
  if (record.schema_version !== undefined && record.schema_version !== 1) {
    return {
      view: null,
      error: `不支持的报告 schema_version：${String(record.schema_version)}（仅支持 schema_version=1）。`
    }
  }
  if (Array.isArray(record.reports)) {
    return buildLegacyReports(record)
  }
  if (Array.isArray(record.per_question) && !Array.isArray(record.results)) {
    return buildAbSummary(record)
  }
  return buildStructured(record)
}
