/**
 * VIS-7B 诊断结果展示辅助（纯展示层，不复制后端归因逻辑）。
 *
 * 约束：
 * - 结论、首次缺失、原因、阶段观测、排名、窗口、版本绑定全部来自服务端响应；
 * - 本文件只做中文标签、格式化和「假设窗口资格」展示，不根据检索证据重新推断根因；
 * - 窗口模拟是纯函数，只读后端给出的 target_rank / rerank_window，不修改任何配置或 Trace。
 */
import type {
  DiagnosisProvenanceSummary,
  DiagnosisResult,
  TraceDiagnosisResponse,
} from '@/queries/diagnosis'

export const NOT_RECORDED = '未记录'

const CONCLUSION_LABELS: Record<string, string> = {
  first_missing: '存在首次缺失阶段',
  unknown: '无法确定根因',
  reached_context: '目标片段已进入上下文',
  no_retrieval_records: '无检索调用记录',
}

const FIRST_MISSING_LABELS: Record<string, string> = {
  rerank_window_truncation: '重排窗口截断',
  top_k_truncation: 'Top-K 截断',
  rerank_below_min_score: '重排低分过滤',
  rerank_outside_top_k: '重排后未进入最终 Top-K',
  context_omission: '上下文遗漏',
  answer_generation: '生成遗漏',
  parse_failed: '解析失败',
  chunk_missing: '切片缺失',
  embedding_missing: '向量化缺失',
  dense_miss: '稠密召回未命中',
  sparse_miss: '稀疏召回未命中',
  fusion_miss: '融合未命中',
  rerank_drop: '重排淘汰',
  context_trim: '上下文裁剪',
  generation_failed: '生成失败',
}

const EVIDENCE_STATUS_LABELS: Record<string, string> = {
  sufficient: '证据充分',
  partial: '证据不完整（partial）',
  insufficient: '证据不足',
  unknown: '证据状态未知',
}

const VERSION_BASIS_LABELS: Record<string, string> = {
  explicit: '显式指定版本',
  at_trace_time: 'Trace 时点已成立版本',
  trace_time_missing: 'Trace 缺少可靠时间',
  no_version_at_trace_time: 'Trace 时点没有已成立版本',
  identity_mismatch: '版本身份与 Trace 目标不一致',
  retrieval_call_unresolved: '检索调用未唯一解析，不绑定版本',
  none: '文档无摄入溯源记录',
}

const PROVENANCE_STATUS_LABELS: Record<string, string> = {
  known: '已知',
  partial: '部分已知',
  unknown: '未知',
}

const REASON_LABELS: Record<string, string> = {
  rerank_window_truncation: '目标排名在重排窗口之外',
  rrf_top_k_truncation: '关闭重排时按 RRF 分数取前 K，目标排名在 Top-K 之外',
  rerank_fallback_top_k: '重排回退后按 RRF 顺序取前 K，目标在 Top-K 之外',
  rerank_window_evidence_missing: '缺少重排阶段记录，无法区分 RRF Top-K 与真实重排窗口',
  answer_invalid: '最终回答无效、被截断或泄露生成过程，不能据此判定生成归因',
  final_context_evidence_missing: '缺少最终上下文正文，无法确认事实是否进入上下文',
  complex_fact_missing_in_answer_unverifiable: '复合事实未逐字出现在回答中，无法确认语义遗漏',
  complex_fact_missing_in_context_unverifiable: '复合事实未在上下文中逐字出现，无法确认上下文遗漏',
  complex_fact_not_verbatim_in_target_chunk: '复合事实未在原切片逐字出现，无法确认切片丢失',
  parse_failed: '摄入解析失败',
  ambiguous_retrieval_call: '多调用未指定，无法唯一确定诊断目标',
  retrieval_not_found: '指定 retrieval_id 不存在',
  retrieval_path_not_found: '指定检索路径不存在',
  retrieval_call_not_found: '指定 call_id 不存在',
  no_retrieval_records: '证据未记录检索调用',
  no_ingestion_provenance_record: '文档无摄入溯源记录',
  trace_created_at_missing: 'Trace 缺少可靠创建时间',
  no_ingestion_run_established_at_trace_time: 'Trace 时点没有已成立的摄入版本',
  no_established_version_matches_trace_identity: '已成立版本与目标切片身份不一致',
  completed_after_trace: '版本在 Trace 之后才完成',
  started_after_trace: '版本在 Trace 之后才启动',
  status_not_completed: '版本在 Trace 时尚未完成',
  vector_id_mismatch: '向量 ID 不一致',
  content_sha256_prefix_mismatch: '内容摘要前缀不一致',
  target_chunk_missing: '版本中缺少目标切片',
  ambiguous_trace_identity: 'Trace 内目标身份自相矛盾',
  identity_mismatch: '身份不一致',
}

const STAGE_LABELS: Record<string, string> = {
  dense_recall: '稠密召回',
  sparse_recall: '稀疏召回',
  fusion: '融合',
  rerank: '重排',
  top_k: '截断 / Top-K',
  context: '上下文装配',
  generation: '生成',
}

const SCORE_TYPE_LABELS: Record<string, string> = {
  dense: '稠密向量分',
  sparse: '稀疏 / 关键词分',
  rrf: 'RRF 融合分',
  rerank: '重排分',
  cross_encoder: '重排分',
  custom_score: '自定义分数',
  unknown: '未知分数类型',
}

const STAGE_STATUS_LABELS: Record<string, string> = {
  done: '完成',
  completed: '完成',
  failed: '失败',
  error: '失败',
  skipped: '跳过',
  running: '运行中',
  unknown: '未记录',
}

export interface CodeLabel {
  code: string
  label: string
  known: boolean
}

export function asText(value: unknown): string {
  if (typeof value === 'string') return value.trim()
  if (typeof value === 'number' && Number.isFinite(value)) return String(value)
  if (typeof value === 'boolean') return value ? '是' : '否'
  return ''
}

function numberOrNull(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && value.trim() !== '') {
    const parsed = Number(value)
    if (Number.isFinite(parsed)) return parsed
  }
  return null
}

export function labelOf(map: Record<string, string>, code: unknown): CodeLabel {
  const text = asText(code)
  if (!text) return { code: '', label: NOT_RECORDED, known: false }
  const label = map[text]
  return label ? { code: text, label, known: true } : { code: text, label: text, known: false }
}

/** 长身份（UUID / chunk_key）的紧凑展示：仅用于默认折叠态，完整值仍保留在展开区。 */
export function compactIdentity(value: unknown, head = 8, tail = 4): string {
  const text = asText(value)
  if (!text) return NOT_RECORDED
  if (text.length <= head + tail + 3) return text
  return `${text.slice(0, head)}…${text.slice(-tail)}`
}

export function formatDetailValue(value: unknown): string {
  if (value === null || value === undefined) return NOT_RECORDED
  if (typeof value === 'string') return value || NOT_RECORDED
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  try {
    return JSON.stringify(value)
  } catch {
    return String(value)
  }
}

export function formatDetailEntries(detail: unknown): Array<{ key: string; value: string }> {
  if (!detail || typeof detail !== 'object' || Array.isArray(detail)) return []
  return Object.entries(detail as Record<string, unknown>).map(([key, value]) => ({
    key,
    value: formatDetailValue(value),
  }))
}

export interface ConclusionView {
  conclusionCode: string
  conclusionLabel: string
  conclusionKnown: boolean
  firstMissingCode: string | null
  firstMissingLabel: string
  reasonCode: string
  reasonLabel: string
  reasonKnown: boolean
  evidenceStatus: string
  evidenceStatusLabel: string
  isUnknown: boolean
  isPartial: boolean
  headline: string
  subline: string
  detailEntries: Array<{ key: string; value: string }>
}

/** 直接消费后端 conclusion / first_missing / reason / evidence_status，不做本地归因。 */
export function buildConclusionView(diagnosis: DiagnosisResult): ConclusionView {
  const conclusionCode = asText(diagnosis.conclusion) || 'unknown'
  const conclusion = labelOf(CONCLUSION_LABELS, conclusionCode)
  const firstMissingCode = asText(diagnosis.first_missing) || null
  const firstMissing = firstMissingCode ? labelOf(FIRST_MISSING_LABELS, firstMissingCode) : null
  const reason = labelOf(REASON_LABELS, diagnosis.reason)
  const evidenceStatus = asText(diagnosis.evidence_status) || 'unknown'
  const evidence = labelOf(EVIDENCE_STATUS_LABELS, evidenceStatus)

  let headline = ''
  if (conclusionCode === 'first_missing' && firstMissing) {
    headline = `首次缺失：${firstMissing.label}`
  } else if (conclusionCode === 'unknown') {
    headline = '无法确定根因（unknown）'
  } else {
    headline = conclusion.known ? conclusion.label : `后端结论：${conclusionCode}`
  }

  const sublineParts: string[] = []
  if (reason.code) {
    sublineParts.push(reason.known ? `${reason.label}（${reason.code}）` : `原因：${reason.code}`)
  }
  if (evidenceStatus === 'partial') {
    sublineParts.push('证据不完整（partial），结论仅覆盖已观测阶段')
  } else if (evidenceStatus === 'insufficient') {
    sublineParts.push('证据不足，不能作确定性归因')
  }

  return {
    conclusionCode,
    conclusionLabel: conclusion.label,
    conclusionKnown: conclusion.known,
    firstMissingCode,
    firstMissingLabel: firstMissing?.label ?? NOT_RECORDED,
    reasonCode: reason.code,
    reasonLabel: reason.label,
    reasonKnown: reason.known,
    evidenceStatus,
    evidenceStatusLabel: evidence.label,
    isUnknown: conclusionCode === 'unknown',
    isPartial: evidenceStatus === 'partial',
    headline,
    subline: sublineParts.join(' · '),
    detailEntries: formatDetailEntries(diagnosis.detail),
  }
}

export interface DiagnosisFocusSummary {
  failureReason: string
  failureCode: string
  fusionRank: number | null
  fusionRankText: string
  targetRank: number | null
  targetRankText: string
  window: number | null
  windowText: string
}

/**
 * 首屏聚焦摘要：只读取后端 conclusion / first_missing / reason / detail / stage_observations，
 * 用于在结论卡片内直接呈现失败原因、目标融合排名、目标排名与实际重排窗口；缺失保持未记录。
 */
export function buildFocusSummary(diagnosis: DiagnosisResult): DiagnosisFocusSummary {
  const conclusion = buildConclusionView(diagnosis)
  const detail =
    diagnosis.detail && typeof diagnosis.detail === 'object' && !Array.isArray(diagnosis.detail)
      ? (diagnosis.detail as Record<string, unknown>)
      : null
  const targetRank = numberOrNull(detail?.target_rank)
  const window = numberOrNull(detail?.rerank_window)
  const stages = Array.isArray(diagnosis.stage_observations) ? diagnosis.stage_observations : []
  let fusionRank: number | null = null
  for (const raw of stages) {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) continue
    const record = raw as Record<string, unknown>
    const stageName = asText(record.stage) || asText(record.name)
    if (stageName !== 'fusion') continue
    const rank = numberOrNull(record.rank)
    if (rank !== null) {
      fusionRank = rank
      break
    }
  }
  const failureCode =
    conclusion.firstMissingCode || conclusion.reasonCode || conclusion.conclusionCode
  let failureReason = conclusion.headline
  if (conclusion.firstMissingCode) {
    failureReason = `${conclusion.firstMissingLabel}（${conclusion.firstMissingCode}）`
    if (conclusion.reasonCode && conclusion.reasonCode !== conclusion.firstMissingCode) {
      failureReason += ` · 原因：${conclusion.reasonLabel}（${conclusion.reasonCode}）`
    }
  } else if (conclusion.reasonCode) {
    failureReason = `${conclusion.reasonLabel}（${conclusion.reasonCode}）`
  }
  return {
    failureReason,
    failureCode,
    fusionRank,
    fusionRankText: fusionRank === null ? NOT_RECORDED : `第 ${fusionRank} 名`,
    targetRank,
    targetRankText: targetRank === null ? NOT_RECORDED : `第 ${targetRank} 名`,
    window,
    windowText: window === null ? NOT_RECORDED : String(window)
  }
}

export interface StageFlowRow {
  index: number
  stageKey: string
  stageCode: string
  stageLabel: string
  stageKnown: boolean
  observed: boolean
  targetPresent: boolean | null
  statusCode: string
  statusLabel: string
  reasonCode: string
  reasonLabel: string
  reasonKnown: boolean
  candidateCountText: string
  rank: number | null
  rankText: string
  rankDelta: string
  rankDeltaKind: 'up' | 'down' | 'same' | 'none'
  scoreTypeCode: string
  scoreTypeLabel: string
  truncated: boolean
}

/** 把后端 stage_observations 转为流程行；排名变化仅基于相邻后端 rank，不自行推断。 */
export function buildStageFlowRows(diagnosis: DiagnosisResult): StageFlowRow[] {
  const rawRows = Array.isArray(diagnosis.stage_observations) ? diagnosis.stage_observations : []
  const rows: StageFlowRow[] = []
  let previousRank: number | null = null
  rawRows.forEach((raw, index) => {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return
    const record = raw as Record<string, unknown>
    const stageCode = asText(record.stage) || asText(record.name) || 'unknown'
    const stage = labelOf(STAGE_LABELS, stageCode)
    const stageKey = asText(record.stage_key) || `${stageCode}#${index}`
    const rank = numberOrNull(record.rank)
    const observed = record.observed !== false
    let rankDelta = NOT_RECORDED
    let rankDeltaKind: StageFlowRow['rankDeltaKind'] = 'none'
    if (rank !== null && previousRank !== null) {
      if (rank < previousRank) {
        rankDelta = `上升 ${previousRank - rank} 位（${previousRank} → ${rank}）`
        rankDeltaKind = 'up'
      } else if (rank > previousRank) {
        rankDelta = `下降 ${rank - previousRank} 位（${previousRank} → ${rank}）`
        rankDeltaKind = 'down'
      } else {
        rankDelta = `持平（${rank}）`
        rankDeltaKind = 'same'
      }
    }
    if (rank !== null) previousRank = rank
    const scoreTypeCode = asText(record.score_type)
    const scoreType = labelOf(SCORE_TYPE_LABELS, scoreTypeCode)
    const statusCode = asText(record.status) || 'unknown'
    const status = labelOf(STAGE_STATUS_LABELS, statusCode)
    const reason = labelOf(REASON_LABELS, record.reason)
    const targetPresent =
      typeof record.target_present === 'boolean' ? record.target_present : null
    const candidateCount = numberOrNull(record.candidate_count)
    rows.push({
      index,
      stageKey,
      stageCode,
      stageLabel: stage.label,
      stageKnown: stage.known,
      observed,
      targetPresent,
      statusCode,
      statusLabel: status.label,
      reasonCode: reason.code,
      reasonLabel: reason.label,
      reasonKnown: reason.known,
      candidateCountText: candidateCount === null ? NOT_RECORDED : String(candidateCount),
      rank,
      rankText: rank === null ? NOT_RECORDED : `第 ${rank} 名`,
      rankDelta,
      rankDeltaKind,
      scoreTypeCode,
      scoreTypeLabel: scoreType.label,
      truncated: record.truncated === true,
    })
  })
  return rows
}

export interface EliminationView {
  hasElimination: boolean
  title: string
  reasonCode: string
  reasonLabel: string
  detailEntries: Array<{ key: string; value: string }>
  note: string
}

/** 淘汰/缺失说明只引用后端 first_missing / reason / detail。 */
export function buildEliminationView(diagnosis: DiagnosisResult): EliminationView {
  const conclusion = buildConclusionView(diagnosis)
  const detailEntries = conclusion.detailEntries
  if (conclusion.conclusionCode === 'first_missing' && conclusion.firstMissingCode) {
    return {
      hasElimination: true,
      title: `首次缺失阶段：${conclusion.firstMissingLabel}（${conclusion.firstMissingCode}）`,
      reasonCode: conclusion.reasonCode,
      reasonLabel: conclusion.reasonLabel,
      detailEntries,
      note: '淘汰原因与首次缺失由后端诊断给出；前端不重新推断。',
    }
  }
  if (conclusion.conclusionCode === 'unknown') {
    return {
      hasElimination: false,
      title: '后端未给出首次缺失结论（unknown）',
      reasonCode: conclusion.reasonCode,
      reasonLabel: conclusion.reasonLabel,
      detailEntries,
      note: '证据不足或存在歧义时只展示后端原因，不补推根因。',
    }
  }
  return {
    hasElimination: false,
    title: '后端未报告首次缺失阶段',
    reasonCode: conclusion.reasonCode,
    reasonLabel: conclusion.reasonLabel,
    detailEntries,
    note: '仅展示后端返回的结论与观测。',
  }
}

export interface TargetView {
  present: boolean
  chunkKey: string
  documentId: string
  chunkIndexText: string
  summary: string
}

export function buildTargetView(diagnosis: DiagnosisResult): TargetView {
  const target =
    diagnosis.target && typeof diagnosis.target === 'object' && !Array.isArray(diagnosis.target)
      ? (diagnosis.target as Record<string, unknown>)
      : {}
  const chunkKey = asText(target.chunk_key)
  const documentId = asText(target.document_id)
  const chunkIndex = numberOrNull(target.chunk_index)
  const chunkIndexText = chunkIndex === null ? NOT_RECORDED : String(chunkIndex)
  const present = Boolean(chunkKey || documentId || chunkIndex !== null)
  const summary = present
    ? chunkKey || `${documentId || NOT_RECORDED}#${chunkIndexText}`
    : NOT_RECORDED
  return { present, chunkKey: chunkKey || NOT_RECORDED, documentId: documentId || NOT_RECORDED, chunkIndexText, summary }
}

export interface RetrievalIdentityView {
  present: boolean
  retrievalId: string
  path: string
  callId: string
  roundText: string
  toolName: string
  queryPreview: string
  status: string
  reason: string
  summary: string
}

export function buildRetrievalIdentityView(diagnosis: DiagnosisResult): RetrievalIdentityView {
  const retrieval =
    diagnosis.retrieval && typeof diagnosis.retrieval === 'object' && !Array.isArray(diagnosis.retrieval)
      ? (diagnosis.retrieval as Record<string, unknown>)
      : null
  if (!retrieval) {
    return {
      present: false,
      retrievalId: NOT_RECORDED,
      path: NOT_RECORDED,
      callId: NOT_RECORDED,
      roundText: NOT_RECORDED,
      toolName: NOT_RECORDED,
      queryPreview: NOT_RECORDED,
      status: NOT_RECORDED,
      reason: NOT_RECORDED,
      summary: '未唯一解析检索调用',
    }
  }
  const retrievalId = asText(retrieval.retrieval_id) || NOT_RECORDED
  const path = asText(retrieval.path) || NOT_RECORDED
  const callId = asText(retrieval.call_id) || NOT_RECORDED
  const round = numberOrNull(retrieval.round)
  const roundText = round === null ? NOT_RECORDED : `第 ${round} 轮`
  const toolName = asText(retrieval.tool_name) || NOT_RECORDED
  const queryPreview = asText(retrieval.query_preview) || NOT_RECORDED
  const status = asText(retrieval.status) || NOT_RECORDED
  const reason = asText(retrieval.reason) || NOT_RECORDED
  return {
    present: true,
    retrievalId,
    path,
    callId,
    roundText,
    toolName,
    queryPreview,
    status,
    reason,
    summary: `${retrievalId} · ${path}`,
  }
}

export interface ProvenanceView {
  present: boolean
  documentId: string
  bound: boolean
  versionText: string
  versionBasisCode: string
  versionBasisLabel: string
  versionBasisKnown: boolean
  provenanceStatus: string
  provenanceStatusLabel: string
  latestVersionText: string
  availableVersionsText: string
  reasonCode: string
  reasonLabel: string
  reasonKnown: boolean
  summary: string
}

export function buildProvenanceView(
  provenance?: DiagnosisProvenanceSummary | null
): ProvenanceView {
  if (!provenance) {
    return {
      present: false,
      documentId: NOT_RECORDED,
      bound: false,
      versionText: '未返回文档版本信息',
      versionBasisCode: '',
      versionBasisLabel: NOT_RECORDED,
      versionBasisKnown: false,
      provenanceStatus: 'unknown',
      provenanceStatusLabel: '未知',
      latestVersionText: NOT_RECORDED,
      availableVersionsText: NOT_RECORDED,
      reasonCode: '',
      reasonLabel: NOT_RECORDED,
      reasonKnown: false,
      summary: '无文档版本绑定信息',
    }
  }
  const basis = labelOf(VERSION_BASIS_LABELS, provenance.version_basis)
  const status = labelOf(PROVENANCE_STATUS_LABELS, provenance.provenance_status)
  const bound =
    provenance.document_version !== null &&
    provenance.document_version !== undefined &&
    (provenance.version_basis === 'explicit' || provenance.version_basis === 'at_trace_time')
  const versionText =
    provenance.document_version !== null && provenance.document_version !== undefined
      ? `v${provenance.document_version}`
      : '未绑定历史版本'
  const reason = labelOf(REASON_LABELS, provenance.reason)
  const availableVersions = Array.isArray(provenance.available_versions)
    ? provenance.available_versions
    : []
  const availableVersionsText = availableVersions.length
    ? availableVersions.map((version) => `v${version}`).join('、')
    : NOT_RECORDED
  const latestVersionText =
    provenance.latest_version !== null && provenance.latest_version !== undefined
      ? `v${provenance.latest_version}`
      : NOT_RECORDED
  return {
    present: true,
    documentId: provenance.document_id || NOT_RECORDED,
    bound,
    versionText,
    versionBasisCode: basis.code,
    versionBasisLabel: basis.label,
    versionBasisKnown: basis.known,
    provenanceStatus: provenance.provenance_status || 'unknown',
    provenanceStatusLabel: status.label,
    latestVersionText,
    availableVersionsText,
    reasonCode: reason.code,
    reasonLabel: reason.label,
    reasonKnown: reason.known,
    summary: bound ? `${versionText} · ${basis.label}` : `未绑定 · ${basis.label}`,
  }
}

export interface EvidenceCompletenessView {
  status: string
  statusLabel: string
  statusKnown: boolean
  observedText: string
  unobservedText: string
  observedCount: number
  unobservedCount: number
  stageCount: number
  ingestionStatusText: string
  ingestionDetailText: string
  note: string
}

export function buildEvidenceCompletenessView(diagnosis: DiagnosisResult): EvidenceCompletenessView {
  const status = asText(diagnosis.evidence_status) || 'unknown'
  const statusInfo = labelOf(EVIDENCE_STATUS_LABELS, status)
  const observed = Array.isArray(diagnosis.observed) ? diagnosis.observed.map((item) => asText(item)).filter(Boolean) : []
  const unobserved = Array.isArray(diagnosis.unobserved) ? diagnosis.unobserved.map((item) => asText(item)).filter(Boolean) : []
  const stages = Array.isArray(diagnosis.stage_observations) ? diagnosis.stage_observations : []
  const ingestion =
    diagnosis.ingestion && typeof diagnosis.ingestion === 'object' && !Array.isArray(diagnosis.ingestion)
      ? (diagnosis.ingestion as Record<string, unknown>)
      : null
  const ingestionStatus = asText(ingestion?.provenance_status)
  const ingestionStatusText = ingestionStatus
    ? `${labelOf(PROVENANCE_STATUS_LABELS, ingestionStatus).label}（${ingestionStatus}）`
    : NOT_RECORDED
  const ingestionParts: string[] = []
  if (ingestion) {
    const version = numberOrNull(ingestion.document_version)
    if (version !== null) ingestionParts.push(`版本 v${version}`)
    const runStatus = asText(ingestion.status)
    if (runStatus) ingestionParts.push(`摄入状态 ${runStatus}`)
    const parseStatus = asText(ingestion.parse_status)
    if (parseStatus) ingestionParts.push(`解析 ${parseStatus}`)
    const chunkStatus = asText(ingestion.chunk_status)
    if (chunkStatus) ingestionParts.push(`切片 ${chunkStatus}`)
    const vectorStatus = asText(ingestion.vector_write_status)
    if (vectorStatus) ingestionParts.push(`向量 ${vectorStatus}`)
    if (ingestion.truncated === true) ingestionParts.push('摄入结果已截断')
  }
  let note = ''
  if (status === 'partial') note = '证据不完整（partial）：仅报告已观测阶段，未观测阶段不推断。'
  else if (status === 'insufficient') note = '证据不足（insufficient）：不得据此作确定性归因。'
  else if (status === 'sufficient') note = '后端判定证据充分；结论仍只基于服务端诊断。'
  else note = '证据完整性状态未识别，按未记录展示。'
  return {
    status,
    statusLabel: statusInfo.label,
    statusKnown: statusInfo.known,
    observedText: observed.length ? observed.join('、') : NOT_RECORDED,
    unobservedText: unobserved.length ? unobserved.join('、') : '无',
    observedCount: observed.length,
    unobservedCount: unobserved.length,
    stageCount: stages.length,
    ingestionStatusText,
    ingestionDetailText: ingestionParts.length ? ingestionParts.join(' · ') : NOT_RECORDED,
    note,
  }
}

export interface RerankWindowSimulation {
  supported: boolean
  reason: string
  targetRank: number | null
  originalWindow: number | null
  simulatedWindow: number | null
  eligible: boolean | null
  summary: string
  caveat: string
}

/**
 * T16 重排窗口假设模拟：只读后端 detail 中的 target_rank / rerank_window，
 * 仅展示「假设窗口变化后目标是否获得进入重排的资格」，不代表答案改善，也不写回任何配置/Trace。
 */
export function simulateRerankWindow(
  diagnosis: DiagnosisResult,
  simulatedWindowInput: number | null
): RerankWindowSimulation {
  const caveat =
    '仅展示假设条件下的资格变化；不修改实际配置或 Trace，不重跑重排/生成，不代表答案改善。'
  const detail =
    diagnosis.detail && typeof diagnosis.detail === 'object' && !Array.isArray(diagnosis.detail)
      ? (diagnosis.detail as Record<string, unknown>)
      : null
  const targetRank = numberOrNull(detail?.target_rank)
  const originalWindow = numberOrNull(detail?.rerank_window)
  const rrfTopK = numberOrNull(detail?.rrf_top_k)
  const selection = asText(detail?.selection)
  const rerankApplied = detail?.rerank_applied
  const isRrfTopK =
    selection === 'rrf_top_k' ||
    rerankApplied === false ||
    asText(diagnosis.reason) === 'rrf_top_k_truncation' ||
    asText(diagnosis.first_missing) === 'top_k_truncation'
  const supported =
    !isRrfTopK &&
    asText(diagnosis.conclusion) === 'first_missing' &&
    asText(diagnosis.first_missing) === 'rerank_window_truncation' &&
    targetRank !== null &&
    originalWindow !== null
  if (!supported) {
    const reason = isRrfTopK
      ? '当前为关闭重排后的 RRF Top-K 截断（未执行重排），不提供重排窗口假设模拟'
      : '后端结论不是真实重排窗口截断或未提供目标排名/窗口，无法进行窗口假设模拟'
    return {
      supported: false,
      reason,
      targetRank,
      originalWindow,
      simulatedWindow: null,
      eligible: null,
      summary: '',
      caveat: rrfTopK !== null ? `${caveat} 当前 RRF Top-K=${rrfTopK}。` : caveat,
    }
  }
  const simulated =
    simulatedWindowInput !== null && Number.isFinite(simulatedWindowInput) && simulatedWindowInput >= 1
      ? Math.floor(simulatedWindowInput)
      : originalWindow
  const eligible = targetRank <= simulated
  const summary = eligible
    ? `假设重排窗口 = ${simulated}（实际 ${originalWindow}）：目标排名第 ${targetRank} 名进入重排资格范围；仅资格变化，后续重排与生成未重跑。`
    : `假设重排窗口 = ${simulated}（实际 ${originalWindow}）：目标排名第 ${targetRank} 名仍在窗口外，资格不变。`
  return {
    supported: true,
    reason: '',
    targetRank,
    originalWindow,
    simulatedWindow: simulated,
    eligible,
    summary,
    caveat,
  }
}

/** 诊断响应模式标识（原始记录 / 历史回放 / 后端诊断 / 假设模拟），避免把模拟结果当成真实记录。 */
export function responseModeView(response: TraceDiagnosisResponse): {
  mode: string
  isSimulation: boolean
  isHistoricalReplay: boolean
  sourceKind: 'raw_trace' | 'historical_replay' | 'simulation'
  sourceLabel: string
  backendLabel: string
  label: string
} {
  const mode = asText(response.mode) || 'unknown'
  const isSimulation = response.is_simulation === true
  const lower = mode.toLowerCase()
  const isHistoricalReplay =
    !isSimulation &&
    (lower.includes('replay') || lower.includes('historical') || lower.includes('history'))
  const sourceKind = isSimulation
    ? 'simulation'
    : isHistoricalReplay
      ? 'historical_replay'
      : 'raw_trace'
  const sourceLabel = isSimulation ? '假设模拟' : isHistoricalReplay ? '历史回放' : '原始记录'
  const backendLabel = '后端只读诊断'
  const label = isSimulation
    ? `模拟模式（${mode}）· 非真实 Trace`
    : isHistoricalReplay
      ? `历史回放（${mode}）· 非实时 Trace`
      : `真实 Trace 记录（${mode}）· 非模拟`
  return {
    mode,
    isSimulation,
    isHistoricalReplay,
    sourceKind,
    sourceLabel,
    backendLabel,
    label,
  }
}
