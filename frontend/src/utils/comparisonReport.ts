/**
 * VIS-7C 单变量对照实验展示模型（纯前端分析，不执行模型/不改配置/Trace）。
 *
 * 支持三类输入：
 * 1. 结构化对照报告（固定题集/模型/索引 + 基线/对照实际生效开关 + 按题目与轮次对齐的 results）；
 * 2. 旧报告（legacy_reports_v1：未记录生效开关、分母不一致 → 明确拒绝因果归因，T19）；
 * 3. 配置调整逐题摘要（config_ab_v1：均分不变但逐题一升一降 → 展示逐题差异，T20）。
 *
 * 原则：
 * - 单次只改变一个实际生效变量才允许作单变量对照；
 * - 实际分母、复用、跳过、失败、未运行与不可比原因必须显式区分；
 * - 不把不可比/未记录数据包装成因果结论；导出动作在 M3-04 接入前不提供。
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

export const COMPARISON_DELTA_LABELS: Record<ComparisonDelta, string> = {
  improved: '改善',
  regressed: '退化',
  tied: '持平',
  not_run: '未运行',
  reused: '复用结果',
  skipped: '跳过',
  failed: '失败',
  incomparable: '不可比',
}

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

export interface ComparisonReportView {
  reportId: string
  title: string
  synthetic: boolean
  sourceMode: 'structured' | 'legacy-reports' | 'ab-summary'
  comparable: boolean
  causalAttributionAllowed: boolean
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
  '': NOT_RECORDED,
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
    actualDenominator: 0,
    planned: 0,
  }
}

function buildDenominatorsText(counts: ComparisonCounts): string {
  return [
    `计划 ${counts.planned} 题·轮`,
    `实际有效分母 ${counts.actualDenominator}`,
    `复用结果 ${counts.reused}`,
    `跳过 ${counts.skipped}`,
    `失败 ${counts.failed}`,
    `未运行 ${counts.notRun}`,
    `不可比 ${counts.incomparable}`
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

function compareFixedObjects(
  baselineFixed: unknown,
  variantFixed: unknown
): string[] {
  const base = asRecord(baselineFixed)
  const variant = asRecord(variantFixed)
  if (!base || !variant) return []
  const keys = Array.from(new Set([...Object.keys(base), ...Object.keys(variant)])).sort()
  const diffs: string[] = []
  for (const key of keys) {
    if (stableStringify(base[key]) !== stableStringify(variant[key])) {
      diffs.push(`${key}（${formatFixedValue(base[key])} → ${formatFixedValue(variant[key])}）`)
    }
  }
  return diffs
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
  evidence: string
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
  }
}

function parseStructuredUnit(raw: unknown): ComparisonUnit | null {
  const record = asRecord(raw)
  if (!record) return null
  const questionId = asText(record.question_id) || asText(record.questionId) || asText(record.id)
  if (!questionId) return null
  const roundNumber = Number(record.round ?? 1)
  const round = Number.isFinite(roundNumber) && roundNumber >= 1 ? Math.floor(roundNumber) : 1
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

  if (incomparableReason) {
    return makeUnit(questionId, round, baseline, variant, 'incomparable', incomparableReason, evidence)
  }
  if (sideState === 'reused') {
    return makeUnit(
      questionId,
      round,
      baseline,
      variant,
      'reused',
      asText(record.reason) || '结果复用，未重新执行（不计入实际有效分母）',
      evidence
    )
  }
  if (sideState === 'skipped') {
    return makeUnit(
      questionId,
      round,
      baseline,
      variant,
      'skipped',
      asText(record.reason) || '运行被跳过（不计入实际有效分母）',
      evidence
    )
  }
  if (sideState === 'failed') {
    return makeUnit(
      questionId,
      round,
      baseline,
      variant,
      'failed',
      asText(record.reason) || '运行失败（不计入实际有效分母）',
      evidence
    )
  }
  if (sideState === 'not_run') {
    return makeUnit(
      questionId,
      round,
      baseline,
      variant,
      'not_run',
      asText(record.reason) || '未运行或缺少结果（不计入实际有效分母）',
      evidence
    )
  }
  if (sideState === 'incomparable') {
    return makeUnit(
      questionId,
      round,
      baseline,
      variant,
      'incomparable',
      `无法识别的结果值（baseline=${baseline || '空'}，variant=${variant || '空'}）`,
      evidence
    )
  }
  if (baseline === 'miss' && variant === 'hit') {
    return makeUnit(questionId, round, baseline, variant, 'improved', '基线未命中 → 对照命中', evidence)
  }
  if (baseline === 'hit' && variant === 'miss') {
    return makeUnit(questionId, round, baseline, variant, 'regressed', '基线命中 → 对照未命中', evidence)
  }
  return makeUnit(
    questionId,
    round,
    baseline,
    variant,
    'tied',
    baseline === 'hit' ? '两侧均命中' : '两侧均未命中',
    evidence
  )
}

function tallyUnits(counts: ComparisonCounts, units: ComparisonUnit[]): void {
  for (const unit of units) {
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
      case 'incomparable':
        counts.incomparable += 1
        break
    }
  }
  counts.planned = units.length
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
  const view: ComparisonReportView = {
    reportId,
    title: '旧报告对照（未记录生效开关 / 分母不可比）',
    synthetic: raw.synthetic === true,
    sourceMode: 'legacy-reports',
    comparable: false,
    causalAttributionAllowed: false,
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
    const round = Number.isFinite(roundNumber) && roundNumber >= 1 ? Math.floor(roundNumber) : 1
    const baseline = normalizeOutcome(record.before ?? record.baseline)
    const variant = normalizeOutcome(record.after ?? record.variant)
    const evidence = asText(record.evidence)
    if (baseline === 'miss' && variant === 'hit') {
      units.push(makeUnit(questionId, round, baseline, variant, 'improved', '基线未命中 → 对照命中', evidence))
    } else if (baseline === 'hit' && variant === 'miss') {
      units.push(makeUnit(questionId, round, baseline, variant, 'regressed', '基线命中 → 对照未命中', evidence))
    } else if ((baseline === 'hit' || baseline === 'miss') && baseline === variant) {
      units.push(makeUnit(questionId, round, baseline, variant, 'tied', baseline === 'hit' ? '两侧均命中' : '两侧均未命中', evidence))
    } else {
      units.push(
        makeUnit(questionId, round, baseline, variant, 'incomparable', `无法识别的结果值（before=${baseline || '空'}，after=${variant || '空'}）`, evidence)
      )
    }
  }
  const counts = emptyCounts()
  tallyUnits(counts, units)
  const reasons: string[] = []
  if (raw.recorded_effective_switches === false || !asRecord(raw.baseline) && !asRecord(raw.variant)) {
    reasons.push(
      `未记录实际生效开关名与值（仅记录调整描述：${asText(raw.adjustment) || NOT_RECORDED}），无法验证单变量对照`
    )
  }
  reasons.push('缺少固定题集、模型与索引版本记录，无法确认其他配置保持一致')
  const meanNote =
    asText(raw.mean_before) === 'unchanged'
      ? '均分不变，但逐题存在一升一降：不得以均分不变宣称没有变化或调整无效。'
      : asText(raw.mean_note)
  const view: ComparisonReportView = {
    reportId: asText(raw.report_id) || `ab-summary-${asText(raw.fixture) || 'v1'}`,
    title: '配置调整逐题对照（均分不变仍需看逐题得失）',
    synthetic: raw.synthetic === true,
    sourceMode: 'ab-summary',
    comparable: false,
    causalAttributionAllowed: false,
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
    meanNote,
    exportAvailable: false,
    exportNote:
      '回归样本的人工确认、脱敏与导出将与 M3-04 共用同一实现；当前未接入导出动作（界面不显示导出按钮）。'
  }
  return { view, error: '' }
}

function buildStructured(raw: Record<string, unknown>): ComparisonBuildResult {
  const results = raw.results
  if (!Array.isArray(results)) {
    return { view: null, error: '对照报告缺少 results 数组（需按题目与轮次提供基线/对照结果）。' }
  }
  const baseline = asRecord(raw.baseline)
  const variant = asRecord(raw.variant)
  const reasons: string[] = []
  const warnings: string[] = []

  const fixedRaw = raw.fixed ?? baseline?.fixed ?? variant?.fixed
  const { fields: fixedFields, missing: missingFixed } = extractFixedFields(fixedRaw)
  let fixedConsistent = true
  if (baseline?.fixed && variant?.fixed) {
    const diffs = compareFixedObjects(baseline.fixed, variant.fixed)
    if (diffs.length) {
      fixedConsistent = false
      reasons.push(`基线/对照固定配置不一致：${diffs.join('；')}`)
    }
  }
  const fixedComplete = missingFixed.length === 0
  if (!fixedComplete) {
    reasons.push(`固定配置记录不完整（缺少：${missingFixed.join('、')}）`)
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
    const keys = Array.from(
      new Set([...Object.keys(baseSwitches as object), ...Object.keys(variantSwitches as object)])
    ).sort()
    const changed = keys.filter(
      (key) => stableStringify((baseSwitches as Record<string, unknown>)[key]) !== stableStringify((variantSwitches as Record<string, unknown>)[key])
    )
    const changedKey = changed[0]
    if (changed.length === 1 && changedKey) {
      singleVariableOk = true
      variableName = changedKey
      variableBaseline = formatSwitchValue((baseSwitches as Record<string, unknown>)[changedKey])
      variableVariant = formatSwitchValue((variantSwitches as Record<string, unknown>)[changedKey])
    } else if (changed.length === 0) {
      reasons.push('未检测到实际生效变量变化（单变量对照需要恰好一个实际生效变量不同）')
    } else {
      reasons.push(
        `同时改变 ${changed.length} 个实际生效变量：${changed
          .map(
            (key) =>
              `${key}（${formatSwitchValue((baseSwitches as Record<string, unknown>)[key])} → ${formatSwitchValue((variantSwitches as Record<string, unknown>)[key])}）`
          )
          .join('；')}，不满足单变量对照`
      )
    }
  }

  // 分母一致性（可选字段）
  const denominators = asRecord(raw.denominators)
  const baseDenom = asRecord(denominators?.baseline)
  const varDenom = asRecord(denominators?.variant)
  let denominatorIssue = false
  if (baseDenom && varDenom) {
    const bAns = Number(baseDenom.answered ?? 0)
    const vAns = Number(varDenom.answered ?? 0)
    const bTotal = Number(baseDenom.total ?? 0)
    const vTotal = Number(varDenom.total ?? 0)
    if (bAns !== vAns || bTotal !== vTotal) {
      denominatorIssue = true
      reasons.push(`实际分母不一致：baseline ${bAns}/${bTotal}，variant ${vAns}/${vTotal}`)
    }
  }
  const reportReason = raw.incomparable_reason
  if (typeof reportReason === 'string' && reportReason.trim()) {
    reasons.push(reportReason.trim())
  } else if (Array.isArray(reportReason)) {
    for (const item of reportReason) {
      const text = asText(item)
      if (text) reasons.push(text)
    }
  }

  const unitMap = new Map<string, ComparisonUnit>()
  for (const item of results) {
    const unit = parseStructuredUnit(item)
    if (!unit) {
      warnings.push('存在缺少 question_id 的结果条目，已忽略。')
      continue
    }
    if (unitMap.has(unit.key)) {
      warnings.push(`题目 ${unit.questionId} 第 ${unit.round} 轮存在重复结果，已按首条对齐。`)
      continue
    }
    unitMap.set(unit.key, unit)
  }

  // 计划题目 × 轮次对齐：缺失的计划单元标记未运行
  const plannedQuestionIds: string[] = []
  if (Array.isArray(raw.questions)) {
    for (const item of raw.questions) {
      const record = asRecord(item)
      const id = typeof item === 'string' ? item.trim() : asText(record?.id ?? record?.question_id)
      if (id) plannedQuestionIds.push(id)
    }
  }
  const roundValues: number[] = []
  if (typeof raw.rounds === 'number' && Number.isFinite(raw.rounds) && raw.rounds >= 1) {
    for (let round = 1; round <= Math.floor(raw.rounds); round += 1) roundValues.push(round)
  } else if (Array.isArray(raw.rounds)) {
    for (const item of raw.rounds) {
      const round = Number(item)
      if (Number.isFinite(round) && round >= 1) roundValues.push(Math.floor(round))
    }
  }
  if (plannedQuestionIds.length && roundValues.length) {
    for (const questionId of plannedQuestionIds) {
      for (const round of roundValues) {
        const key = `${questionId}::r${round}`
        if (!unitMap.has(key)) {
          unitMap.set(
            key,
            makeUnit(
              questionId,
              round,
              NOT_RECORDED,
              NOT_RECORDED,
              'not_run',
              '计划内未运行（结果缺失）',
              ''
            )
          )
        }
      }
    }
  }

  const units = Array.from(unitMap.values())
  const counts = emptyCounts()
  tallyUnits(counts, units)
  const comparable =
    reasons.length === 0 && singleVariableOk && fixedComplete && fixedConsistent && !denominatorIssue
  const meanNote =
    asText(raw.mean_before) === 'unchanged'
      ? '均分不变，但逐题结果仍按题目与轮次对齐展示；不得以均分不变宣称没有变化或调整无效。'
      : asText(raw.mean_note)
  const view: ComparisonReportView = {
    reportId: asText(raw.report_id) || asText(raw.id) || '未命名对照报告',
    title: asText(raw.title) || asText(raw.report_id) || '单变量对照报告',
    synthetic: raw.synthetic === true,
    sourceMode: 'structured',
    comparable,
    causalAttributionAllowed: comparable,
    causalStatusLabel: comparable
      ? `可作单变量对照：固定配置一致，仅改变 ${variableName}（${variableBaseline} → ${variableVariant}）`
      : '不可比 / 拒绝因果归因：仅展示对齐后的逐题结果与不可比原因，不将差异归因于任何变量',
    reasons,
    warnings,
    fixedFields,
    fixedConsistent,
    variableName,
    variableBaseline,
    variableVariant,
    singleVariableOk,
    countsAvailable: true,
    counts,
    units,
    denominatorsText: buildDenominatorsText(counts),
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
  if (Array.isArray(record.reports)) {
    return buildLegacyReports(record)
  }
  if (Array.isArray(record.per_question) && !Array.isArray(record.results)) {
    return buildAbSummary(record)
  }
  return buildStructured(record)
}
