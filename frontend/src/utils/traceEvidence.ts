/**
 * 请求级检索证据（M3-01 v1/v2）→ TraceView 视图模型（VIS-7A）。
 *
 * 边界：
 * - 纯函数、不抛异常、不调用诊断接口、不做根因归因或首次缺失推断；
 * - 只重新组织与中文化后端已记录的观测事实：未记录字段显示「未记录」，真实零分保留为 0；
 * - v2 按 retrieval_id 分开管线检索与 Agent 多次调用，组内按 order、stage_key、原始顺序稳定排序；
 * - 证据裁剪（stage.truncated/omitted_count/truncated_reason、顶层 trimmed/evidence_bytes）与
 *   检索窗口淘汰（候选 disposition，如 dropped_rerank_window）分开表达；
 * - 候选逐行保留，不凭标题合并同文档不同版本/切片，不做跨阶段去重。
 */
import type {
  TraceRetrievalAnswerRef,
  TraceRetrievalCall,
  TraceRetrievalCandidate,
  TraceRetrievalScope,
  TraceRetrievalStage
} from '@/queries/trace'

/** 证据说明固定文案（页面常驻，切换调用/阶段后仍可见）。 */
export const OBSERVATION_DISCLAIMER = '仅展示请求观测事实，不做根因归因；未记录字段不推断'

/** 能力键缺省时的占位文案。 */
export const NOT_RECORDED = '未记录'

/** 上下文 candidate_keys 列表最多直接展示的条数（超出标注总数）。 */
export const CONTEXT_KEYS_DISPLAY_LIMIT = 12

export const SCORE_TYPE_LABELS: Record<string, string> = {
  dense: '向量分',
  sparse: 'BM25 分',
  rrf: 'RRF 融合分',
  rerank: '重排分',
  identity: '身份索引'
}

export const EVIDENCE_STAGE_LABELS: Record<string, string> = {
  query_parse: '查询解析',
  retrieval_plan: '检索计划',
  dense_recall: '向量召回',
  sparse_recall: '稀疏召回',
  fusion: '融合',
  rerank: '重排',
  top_k_truncation: 'Top-K 截断',
  neighbor_expand: '邻块扩展',
  section_expand: '整节扩展',
  relevance_gate: '相关性门禁',
  context: '上下文组装',
  chunk_identity: '切片身份',
  answer: '回答'
}

export const DISPOSITION_LABELS: Record<string, string> = {
  selected: '已选中',
  in_rerank_window: '进入重排窗口',
  dropped_channel_limit: '通道上限淘汰',
  dropped_rerank_window: '重排窗口外淘汰',
  below_min_score: '低于重排阈值',
  outside_top_k: '超出 Top-K',
  gated_out: '被相关性门禁拦截',
  in_context: '已进入上下文',
  expanded: '扩展加入',
  dropped_top_k: 'Top-K 截断淘汰'
}

export const REASON_LABELS: Record<string, string> = {
  channel_limit: '通道上限',
  rerank_window_truncation: '重排窗口截断',
  rerank_disabled: '重排未启用',
  rerank_fallback: '重排回退',
  below_min_score: '低于重排阈值',
  outside_top_k: '超出 Top-K',
  top_k_truncation: 'Top-K 截断',
  relevance_gate_suppressed: '相关性门禁拦截',
  evidence_candidate_cap: '阶段候选数达上限',
  evidence_size_cap: '证据总大小超限',
  kb_access_denied: '知识库访问被拒绝',
  no_retrieval_results: '无检索结果',
  retrieval_failed: '检索失败',
  retrieval_exception: '检索异常',
  generation_failed: '生成失败',
  generation_incomplete: '生成未完成',
  retrieval_not_finished: '检索未完成',
  multi_query_disabled: '多查询未启用',
  rewrite_failed: '查询改写失败',
  hybrid_failed_dense_fallback: '混合检索回退向量',
  sparse_disabled: '稀疏检索未启用',
  rrf_window: '融合窗口截断',
  expand_disabled: '扩展未启用',
  no_neighbor_added: '未新增邻块',
  high_score_skip: '高分跳过扩展',
  no_section_added: '未新增整节',
  no_candidates: '无候选',
  score_fallback_unavailable: '分数回退不可用',
  gated_out: '被相关性门禁拦截',
  empty: '无结果',
  index_metadata: '身份索引元数据'
}

export const CONTEXT_STATUS_LABELS: Record<string, string> = {
  included: '已进入上下文',
  gated_out: '被相关性门禁拦截',
  empty: '无结果',
  not_attempted: '未尝试',
  unknown: '未知'
}

export const CALL_PATH_LABELS: Record<string, string> = {
  pipeline_kb: '管线知识库检索',
  agent_kb_search: 'Agent 知识库检索'
}

export const PERMISSION_CHECK_LABELS: Record<string, string> = {
  pipeline_preauthorized: '管线预授权',
  passed: '校验通过',
  ok: '校验通过',
  failed: '校验失败',
  denied: '校验失败',
  skipped: '已跳过',
  not_checked: '未校验'
}

/** 证据配置快照中优先展示的关键键（缺失也列出并标「未记录」）。 */
export const EVIDENCE_CONFIG_KEYS = [
  'TOP_K',
  'KB_HYBRID_SEARCH_TOP_K',
  'KB_HYBRID_RERANK_TOP_K',
  'rerank_window_effective',
  'KB_RRF_K',
  'KB_RERANK_ENABLED',
  'KB_RERANK_MODEL',
  'KB_RERANK_MIN_SCORE',
  'KB_RELEVANCE_SCORE_THRESHOLD',
  'KB_TABLE_FOLD_ENABLED',
  'KB_MULTI_QUERY_ENABLED',
  'KB_NEIGHBOR_EXPAND_ENABLED',
  'KB_SECTION_EXPAND_ENABLED'
] as const

export interface EvidenceIssue {
  code: string
  message: string
}

export interface EvidenceCodeLabel {
  code: string
  label: string
  known: boolean
}

export interface EvidenceDetailEntry {
  key: string
  value: string
}

export interface EvidenceConfigEntry {
  key: string
  value: string
  /** 配置快照中未记录该键（仍列出并标「未记录」）。 */
  missing: boolean
}

export interface EvidenceCandidateView {
  key: string
  index: number
  candidateId: string
  candidateIdMissing: boolean
  documentId: string
  chunkIndexText: string
  chunkIdentity: string
  /** 默认候选列表使用的简短身份（保留末尾文档标识与切片序号；完整 ID 在技术字段展开）。 */
  shortIdentity: string
  vectorId: string
  rank: string
  rankMissing: boolean
  scoreType: EvidenceCodeLabel
  score: number | null
  scoreText: string
  scoreKind: 'zero' | 'value' | 'missing'
  scoreSource: string
  disposition: EvidenceCodeLabel | null
  reason: EvidenceCodeLabel | null
  headingPath: string
  structureKind: string
  contentChars: string
  contentSha256Prefix: string
}

export interface EvidenceStageView {
  key: string
  index: number
  nameCode: string
  nameLabel: string
  nameKnown: boolean
  stageKey: string
  order: number | null
  status: string
  latencyMs: number | null
  latencyText: string
  reason: EvidenceCodeLabel | null
  candidateCount: number | null
  returnedCount: number | null
  omittedCount: number | null
  candidateCountText: string
  returnedCountText: string
  omittedCountText: string
  countsSummary: string
  truncated: boolean
  truncatedReason: EvidenceCodeLabel | null
  /** 仅当阶段证据被裁剪/省略时生成；与候选的检索窗口淘汰无关。 */
  trimNotice: string | null
  candidates: EvidenceCandidateView[]
  detail: EvidenceDetailEntry[]
}

export interface EvidenceContextView {
  statusCode: string
  statusLabel: string
  statusKnown: boolean
  countText: string
  candidateKeys: string[]
  candidateKeyTotal: number
  candidateKeysTruncated: boolean
  reason: EvidenceCodeLabel | null
}

export interface EvidenceKbScopeView {
  kbCountText: string
  kbIds: string[]
  kbIdsText: string
  ownerScopedText: string
}

export interface EvidenceAnswerRefView {
  present: boolean
  field: string
  charsText: string
  sha256Prefix: string
  completed: string
  completedFlag: boolean | null
  reason: EvidenceCodeLabel | null
}

export interface EvidenceCallView {
  key: string
  retrievalId: string
  /** 展示用调用标识：v1 为「请求级」，未登记调用为「未登记检索调用」。 */
  retrievalIdText: string
  registered: boolean
  requestLevel: boolean
  pathCode: string
  pathLabel: string
  pathKnown: boolean
  callId: string
  round: number | null
  roundText: string
  toolName: string
  queryPreview: string
  statusCode: string
  reason: EvidenceCodeLabel | null
  errorType: string
  latencyMs: number | null
  latencyText: string
  stageCount: number
  stageCountText: string
  stages: EvidenceStageView[]
  context: EvidenceContextView | null
  kbScope: EvidenceKbScopeView | null
  permissionCheck: EvidenceCodeLabel | null
}

export type TraceEvidenceKind = 'none' | 'invalid' | 'v1' | 'v2'

export interface TraceEvidenceView {
  kind: TraceEvidenceKind
  schemaVersion: number | null
  schemaLabel: string
  /** 非法/不支持版本时的明确提示（none/v1/v2 为 null）。 */
  notice: string | null
  issues: EvidenceIssue[]
  calls: EvidenceCallView[]
  /** v2 展示调用选择器；v1 不展示。 */
  showCallSelector: boolean
  hasCallSelection: boolean
  context: EvidenceContextView | null
  config: EvidenceConfigEntry[]
  answerRef: EvidenceAnswerRefView | null
  evidenceBytes: number | null
  evidenceBytesText: string
  trimmed: boolean
  /** 顶层证据被总大小裁剪时的提示（与阶段裁剪分开）。 */
  trimmedNotice: string | null
  totalStages: number
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function readText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function readNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function lookupLabel(labels: Record<string, string>, code: string): string | null {
  if (!code) return null
  if (!Object.prototype.hasOwnProperty.call(labels, code)) return null
  const label = labels[code]
  return typeof label === 'string' ? label : null
}

/** 把技术码映射为中文；未知码原样保留并标记 known=false。 */
export function describeCode(labels: Record<string, string>, value: unknown): EvidenceCodeLabel | null {
  const code = readText(value)
  if (!code) return null
  const label = lookupLabel(labels, code)
  if (label) return { code, label, known: true }
  return { code, label: code, known: false }
}

/** 分数类型：未知码保留原码并标「未知类型」；缺失为「未记录」。 */
export function describeScoreType(value: unknown): EvidenceCodeLabel {
  const code = readText(value)
  if (!code) return { code: '', label: NOT_RECORDED, known: false }
  const label = lookupLabel(SCORE_TYPE_LABELS, code)
  if (label) return { code, label, known: true }
  return { code, label: `${code}（未知类型）`, known: false }
}

/** 阶段名：已知映射中文，未知保留原码。 */
export function describeEvidenceStageName(value: unknown): EvidenceCodeLabel {
  const code = readText(value)
  if (!code) return { code: '', label: NOT_RECORDED, known: false }
  const label = lookupLabel(EVIDENCE_STAGE_LABELS, code)
  if (label) return { code, label, known: true }
  return { code, label: code, known: false }
}

/**
 * 分数文本：保留最多 6 位小数；真实 0 显示为 "0"；null/undefined/非数值显示「未记录」；
 * 非零小数不因四舍五入变成 0（如 0.000001 保留；更小值回退为原值字符串）。
 */
export function formatEvidenceScore(value: unknown): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return NOT_RECORDED
  if (value === 0) return '0'
  const fixed = value.toFixed(6)
  const trimmed = fixed.includes('.') ? fixed.replace(/\.?0+$/, '') : fixed
  if (Number(trimmed) === 0) return String(value)
  return trimmed
}

/** 候选分数状态：区分真实零分、非零数值与缺失（缺失绝不当 0）。 */
export function classifyEvidenceScore(value: unknown): 'zero' | 'value' | 'missing' {
  if (typeof value !== 'number' || !Number.isFinite(value)) return 'missing'
  return value === 0 ? 'zero' : 'value'
}

export function formatEvidenceLatency(ms: unknown): string {
  const value = readNumber(ms)
  if (value === null) return NOT_RECORDED
  return value >= 1000 ? `${(value / 1000).toFixed(2)}s` : `${value}ms`
}

function formatCount(value: unknown): string {
  const number = readNumber(value)
  return number === null ? NOT_RECORDED : String(number)
}

function stringifyComplex(value: unknown, limit = 200): string {
  try {
    const text = JSON.stringify(value)
    if (typeof text !== 'string') return NOT_RECORDED
    return text.length > limit ? `${text.slice(0, limit)}…` : text
  } catch {
    return NOT_RECORDED
  }
}

function formatScalar(value: unknown): string {
  if (value === null || value === undefined) return NOT_RECORDED
  if (typeof value === 'boolean') return value ? 'true' : 'false'
  if (typeof value === 'number') return Number.isFinite(value) ? String(value) : NOT_RECORDED
  if (typeof value === 'string') {
    const text = value.trim()
    return text || NOT_RECORDED
  }
  if (Array.isArray(value)) {
    if (value.every((item) => item === null || ['string', 'number', 'boolean'].includes(typeof item))) {
      const joined = value.map((item) => formatScalar(item)).join('、')
      return joined.length > 240 ? `${joined.slice(0, 240)}…` : joined
    }
    return stringifyComplex(value)
  }
  return stringifyComplex(value)
}

/** 把 detail/config 对象转成可读 key=value 列表（不裸出大段 JSON）。 */
export function formatDetailEntries(detail: unknown): EvidenceDetailEntry[] {
  if (!isRecord(detail)) return []
  const entries: EvidenceDetailEntry[] = []
  for (const key of Object.keys(detail).slice(0, 40)) {
    entries.push({ key, value: formatScalar(detail[key]) })
  }
  return entries
}

/** 配置快照：优先列出关键键（缺失标「未记录」），其余已记录键追加在后。 */
export function buildEvidenceConfigEntries(config: unknown): EvidenceConfigEntry[] {
  const record = isRecord(config) ? config : null
  const entries: EvidenceConfigEntry[] = []
  const seen = new Set<string>()
  for (const key of EVIDENCE_CONFIG_KEYS) {
    seen.add(key)
    const present = Boolean(record && Object.prototype.hasOwnProperty.call(record, key))
    if (present && record) {
      const raw = record[key]
      entries.push({ key, value: formatScalar(raw), missing: raw === null || raw === undefined })
    } else {
      entries.push({ key, value: NOT_RECORDED, missing: true })
    }
  }
  if (record) {
    for (const key of Object.keys(record)) {
      if (seen.has(key)) continue
      entries.push({ key, value: formatScalar(record[key]), missing: record[key] === null || record[key] === undefined })
    }
  }
  return entries
}

function mapContext(raw: unknown): EvidenceContextView | null {
  if (!isRecord(raw)) return null
  const statusCode = readText(raw.status)
  const statusLabel = statusCode ? lookupLabel(CONTEXT_STATUS_LABELS, statusCode) ?? statusCode : NOT_RECORDED
  const keysRaw = Array.isArray(raw.candidate_keys) ? raw.candidate_keys : []
  const keys: string[] = []
  for (const item of keysRaw) {
    if (typeof item !== 'string') continue
    const text = item.trim()
    if (text) keys.push(text)
  }
  return {
    statusCode: statusCode || 'unknown',
    statusLabel,
    statusKnown: Boolean(statusCode && lookupLabel(CONTEXT_STATUS_LABELS, statusCode)),
    countText: formatCount(raw.count),
    candidateKeys: keys.slice(0, CONTEXT_KEYS_DISPLAY_LIMIT),
    candidateKeyTotal: keys.length,
    candidateKeysTruncated: keys.length > CONTEXT_KEYS_DISPLAY_LIMIT,
    reason: describeCode(REASON_LABELS, raw.reason)
  }
}

function mapKbScope(raw: unknown): EvidenceKbScopeView | null {
  if (!isRecord(raw)) return null
  const scope = raw as TraceRetrievalScope
  const ids = Array.isArray(scope.kb_ids)
    ? scope.kb_ids.filter((item): item is string => typeof item === 'string' && item.trim().length > 0)
    : []
  const kbCount = readNumber(scope.kb_count)
  const kbCountText = kbCount !== null ? String(kbCount) : Array.isArray(scope.kb_ids) ? String(ids.length) : NOT_RECORDED
  const ownerScoped = scope.owner_scoped
  const ownerScopedText = typeof ownerScoped === 'boolean' ? (ownerScoped ? '仅本人范围' : '非仅本人范围') : NOT_RECORDED
  return {
    kbCountText,
    kbIds: ids,
    kbIdsText: ids.length ? ids.join('、') : NOT_RECORDED,
    ownerScopedText
  }
}

function mapAnswerRef(raw: unknown): EvidenceAnswerRefView {
  const record = isRecord(raw) ? (raw as TraceRetrievalAnswerRef) : null
  const completedFlag = typeof record?.completed === 'boolean' ? record.completed : null
  const completed = completedFlag === null ? NOT_RECORDED : completedFlag ? '已完成' : '未完成'
  return {
    present: Boolean(record),
    field: readText(record?.field) || NOT_RECORDED,
    charsText: formatCount(record?.chars),
    sha256Prefix: readText(record?.sha256_prefix) || NOT_RECORDED,
    completed,
    completedFlag,
    reason: describeCode(REASON_LABELS, record?.reason)
  }
}

function describePermission(value: unknown): EvidenceCodeLabel | null {
  return describeCode(PERMISSION_CHECK_LABELS, value)
}

/** 默认列表的简短候选身份：文档 ID 较长时保留末 8 位，避免 UUID 撑爆窄屏列宽。 */
export function shortCandidateIdentity(
  documentId: string,
  chunkIndexText: string,
  candidateId: string
): string {
  const doc =
    documentId && documentId !== NOT_RECORDED
      ? documentId
      : candidateId && candidateId !== NOT_RECORDED && candidateId.includes('#')
        ? candidateId.split('#')[0] ?? ''
        : ''
  if (doc) {
    const shortDoc = doc.length > 12 ? `…${doc.slice(-8)}` : doc
    return chunkIndexText !== NOT_RECORDED ? `${shortDoc}#${chunkIndexText}` : shortDoc
  }
  if (candidateId && candidateId !== NOT_RECORDED) {
    return candidateId.length > 18 ? `…${candidateId.slice(-12)}` : candidateId
  }
  return NOT_RECORDED
}

function mapCandidate(raw: Record<string, unknown>, stageKey: string, index: number): EvidenceCandidateView {
  const candidate = raw as TraceRetrievalCandidate
  const candidateId = readText(candidate.candidate_id)
  const documentId = readText(candidate.document_id)
  const chunkIndexRaw = candidate.chunk_index
  const chunkIndexText =
    typeof chunkIndexRaw === 'number' && Number.isFinite(chunkIndexRaw)
      ? String(chunkIndexRaw)
      : readText(chunkIndexRaw) || NOT_RECORDED
  const chunkIdentity =
    documentId && chunkIndexText !== NOT_RECORDED
      ? `${documentId}#${chunkIndexText}`
      : candidateId || NOT_RECORDED
  const rankValue = readNumber(candidate.rank)
  const scoreValue = readNumber(candidate.score)
  return {
    key: `${stageKey}::c${index}`,
    index,
    candidateId: candidateId || NOT_RECORDED,
    candidateIdMissing: !candidateId,
    documentId: documentId || NOT_RECORDED,
    chunkIndexText,
    chunkIdentity,
    shortIdentity: shortCandidateIdentity(
      documentId || NOT_RECORDED,
      chunkIndexText,
      candidateId || NOT_RECORDED
    ),
    vectorId: readText(candidate.vector_id) || NOT_RECORDED,
    rank: rankValue === null ? NOT_RECORDED : String(rankValue),
    rankMissing: rankValue === null,
    scoreType: describeScoreType(candidate.score_type),
    score: scoreValue,
    scoreText: formatEvidenceScore(candidate.score),
    scoreKind: classifyEvidenceScore(candidate.score),
    scoreSource: readText(candidate.score_source) || NOT_RECORDED,
    disposition: describeCode(DISPOSITION_LABELS, candidate.disposition),
    reason: describeCode(REASON_LABELS, candidate.reason),
    headingPath: readText(candidate.heading_path) || NOT_RECORDED,
    structureKind: readText(candidate.structure_kind) || NOT_RECORDED,
    contentChars: formatCount(candidate.content_chars),
    contentSha256Prefix: readText(candidate.content_sha256_prefix) || NOT_RECORDED
  }
}

function buildStageView(
  rawStage: TraceRetrievalStage,
  stageKey: string,
  index: number,
  issues: EvidenceIssue[]
): EvidenceStageView {
  const name = describeEvidenceStageName(rawStage.name)
  const stageKeyText = readText(rawStage.stage_key) || name.code || 'unknown'
  const reason = describeCode(REASON_LABELS, rawStage.reason)
  const candidateCount = readNumber(rawStage.candidate_count)
  const returnedCount = readNumber(rawStage.returned_count)
  const omittedCount = readNumber(rawStage.omitted_count)
  const truncated = rawStage.truncated === true
  const truncatedReason = describeCode(REASON_LABELS, rawStage.truncated_reason)

  const candidatesRaw = rawStage.candidates
  const candidates: EvidenceCandidateView[] = []
  if (Array.isArray(candidatesRaw)) {
    candidatesRaw.forEach((entry, candidateIndex) => {
      if (isRecord(entry)) {
        candidates.push(mapCandidate(entry, stageKey, candidateIndex))
      } else {
        issues.push({
          code: 'invalid_candidate_entry',
          message: `阶段 ${stageKeyText} 的 candidates[${candidateIndex}] 不是对象，已忽略`
        })
      }
    })
  } else if (candidatesRaw !== undefined && candidatesRaw !== null) {
    issues.push({
      code: 'invalid_candidates',
      message: `阶段 ${stageKeyText} 的 candidates 不是数组，按空候选展示`
    })
  }

  const derivedOmitted =
    omittedCount ?? (candidateCount !== null && returnedCount !== null ? Math.max(candidateCount - returnedCount, 0) : null)
  const hasTrim = truncated || (omittedCount !== null && omittedCount > 0) || Boolean(truncatedReason)
  let trimNotice: string | null = null
  if (hasTrim) {
    const omittedText = derivedOmitted === null ? NOT_RECORDED : String(derivedOmitted)
    const reasonText = truncatedReason
      ? truncatedReason.known
        ? `${truncatedReason.label} ${truncatedReason.code}`
        : truncatedReason.code
      : null
    trimNotice = `证据裁剪：省略 ${omittedText} 条${reasonText ? `（${reasonText}）` : ''}`
  }

  const detail = formatDetailEntries(rawStage.detail)

  return {
    key: stageKey,
    index,
    nameCode: name.code || 'unknown',
    nameLabel: name.label,
    nameKnown: name.known,
    stageKey: stageKeyText,
    order: readNumber(rawStage.order),
    status: readText(rawStage.status) || 'unknown',
    latencyMs: readNumber(rawStage.latency_ms),
    latencyText: formatEvidenceLatency(rawStage.latency_ms),
    reason,
    candidateCount,
    returnedCount,
    omittedCount,
    candidateCountText: formatCount(candidateCount),
    returnedCountText: formatCount(returnedCount),
    omittedCountText: formatCount(omittedCount),
    countsSummary: `候选 ${formatCount(candidateCount)} · 返回 ${formatCount(returnedCount)} · 省略 ${formatCount(omittedCount)}`,
    truncated,
    truncatedReason,
    trimNotice,
    candidates,
    detail
  }
}

function sortRawStages(
  entries: Array<{ raw: Record<string, unknown>; index: number }>,
  sortByStageKey: boolean
): Array<{ raw: Record<string, unknown>; index: number }> {
  return [...entries].sort((a, b) => {
    const orderA = readNumber(a.raw.order)
    const orderB = readNumber(b.raw.order)
    if (orderA !== orderB) {
      if (orderA === null) return 1
      if (orderB === null) return -1
      return orderA - orderB
    }
    if (sortByStageKey) {
      const keyA = readText(a.raw.stage_key) || readText(a.raw.name)
      const keyB = readText(b.raw.stage_key) || readText(b.raw.name)
      if (keyA !== keyB) return keyA < keyB ? -1 : 1
    }
    return a.index - b.index
  })
}

function buildCallView(params: {
  key: string
  retrievalId: string
  requestLevel: boolean
  registered: boolean
  meta: Record<string, unknown> | null
  rawStages: Array<{ raw: Record<string, unknown>; index: number }>
  sortByStageKey: boolean
  issues: EvidenceIssue[]
}): EvidenceCallView {
  const { key, retrievalId, requestLevel, registered, meta, issues } = params
  const sorted = sortRawStages(params.rawStages, params.sortByStageKey)
  const stages = sorted.map((entry, stageIndex) =>
    buildStageView(entry.raw as TraceRetrievalStage, `${key}::s${stageIndex}`, stageIndex, issues)
  )

  if (requestLevel) {
    const context = mapContext(meta?.context)
    return {
      key,
      retrievalId: '',
      retrievalIdText: '请求级',
      registered: false,
      requestLevel: true,
      pathCode: 'request_level',
      pathLabel: '请求级阶段',
      pathKnown: true,
      callId: '',
      round: null,
      roundText: NOT_RECORDED,
      toolName: '',
      queryPreview: '',
      statusCode: '',
      reason: null,
      errorType: '',
      latencyMs: null,
      latencyText: NOT_RECORDED,
      stageCount: stages.length,
      stageCountText: String(stages.length),
      stages,
      context,
      kbScope: null,
      permissionCheck: null
    }
  }

  if (!registered) {
    const context = mapContext(meta?.context)
    const stageCount = stages.length
    return {
      key,
      retrievalId,
      retrievalIdText: '未登记检索调用',
      registered: false,
      requestLevel: false,
      pathCode: 'unregistered',
      pathLabel: '未登记检索调用',
      pathKnown: false,
      callId: readText(meta?.call_id),
      round: readNumber(meta?.round),
      roundText: formatCount(meta?.round),
      toolName: readText(meta?.tool_name),
      queryPreview: readText(meta?.query_preview),
      statusCode: readText(meta?.status) || 'unknown',
      reason: describeCode(REASON_LABELS, meta?.reason),
      errorType: readText(meta?.error_type),
      latencyMs: readNumber(meta?.latency_ms),
      latencyText: formatEvidenceLatency(meta?.latency_ms),
      stageCount,
      stageCountText: String(stageCount),
      stages,
      context,
      kbScope: mapKbScope(meta?.kb_scope),
      permissionCheck: describePermission(meta?.permission_check)
    }
  }

  const pathCode = readText(meta?.path) || 'unknown'
  const pathKnown = Boolean(lookupLabel(CALL_PATH_LABELS, pathCode))
  const pathLabel = lookupLabel(CALL_PATH_LABELS, pathCode) ?? (pathCode === 'unknown' ? NOT_RECORDED : pathCode)
  const recordedStageCount = readNumber(meta?.stage_count)
  const stageCount = recordedStageCount ?? stages.length
  return {
    key,
    retrievalId,
    retrievalIdText: retrievalId || '未登记检索调用',
    registered: true,
    requestLevel: false,
    pathCode,
    pathLabel,
    pathKnown,
    callId: readText(meta?.call_id),
    round: readNumber(meta?.round),
    roundText: formatCount(meta?.round),
    toolName: readText(meta?.tool_name),
    queryPreview: readText(meta?.query_preview),
    statusCode: readText(meta?.status) || 'unknown',
    reason: describeCode(REASON_LABELS, meta?.reason),
    errorType: readText(meta?.error_type),
    latencyMs: readNumber(meta?.latency_ms),
    latencyText: formatEvidenceLatency(meta?.latency_ms),
    stageCount,
    stageCountText: String(stageCount),
    stages,
    context: mapContext(meta?.context),
    kbScope: mapKbScope(meta?.kb_scope),
    permissionCheck: describePermission(meta?.permission_check)
  }
}

function emptyView(kind: 'none' | 'invalid', params: {
  schemaVersion?: number | null
  notice?: string | null
  issues?: EvidenceIssue[]
} = {}): TraceEvidenceView {
  return {
    kind,
    schemaVersion: params.schemaVersion ?? null,
    schemaLabel: params.schemaVersion === 1 ? 'v1' : params.schemaVersion === 2 ? 'v2' : '未知',
    notice: params.notice ?? null,
    issues: params.issues ?? [],
    calls: [],
    showCallSelector: false,
    hasCallSelection: false,
    context: null,
    config: [],
    answerRef: null,
    evidenceBytes: null,
    evidenceBytesText: NOT_RECORDED,
    trimmed: false,
    trimmedNotice: null,
    totalStages: 0
  }
}

function invalidView(
  issues: EvidenceIssue[],
  schemaVersion: number | null = null,
  noticeOverride?: string
): TraceEvidenceView {
  const first = issues[0]?.message || '格式非法'
  const notice = noticeOverride ?? `请求级检索证据无法解析（${first}），仅展示基础追踪与耗时时间线`
  return emptyView('invalid', { schemaVersion, notice, issues })
}

function parseSchemaVersion(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && /^\d+$/.test(value.trim())) return Number.parseInt(value.trim(), 10)
  return null
}

function convertUnsafe(raw: unknown): TraceEvidenceView {
  if (raw === null || raw === undefined) {
    return emptyView('none')
  }
  if (!isRecord(raw)) {
    return invalidView([{ code: 'not_object', message: '不是对象' }])
  }

  const version = parseSchemaVersion(raw.schema_version)
  if (version === null) {
    return invalidView([{ code: 'invalid_schema_version', message: '缺少可识别的 schema_version' }])
  }
  if (version !== 1 && version !== 2) {
    return invalidView(
      [{ code: 'unsupported_schema_version', message: `不支持的证据版本 schema_version=${String(raw.schema_version)}` }],
      version,
      `不支持的请求级检索证据版本 schema_version=${String(raw.schema_version)}（仅支持 v1/v2），仅展示基础追踪与耗时时间线`
    )
  }

  const stagesRaw = raw.stages
  if (!Array.isArray(stagesRaw)) {
    return invalidView(
      [{ code: 'invalid_stages', message: 'stages 缺失或不是数组' }],
      version
    )
  }

  const issues: EvidenceIssue[] = []
  const stageEntries: Array<{ raw: Record<string, unknown>; index: number }> = []
  stagesRaw.forEach((entry, index) => {
    if (isRecord(entry)) {
      stageEntries.push({ raw: entry, index })
    } else {
      issues.push({ code: 'invalid_stage_entry', message: `stages[${index}] 不是对象，已忽略` })
    }
  })
  if (stagesRaw.length > 0 && stageEntries.length === 0) {
    return invalidView(
      [{ code: 'invalid_stages', message: 'stages 中没有任何有效阶段记录' }, ...issues],
      version
    )
  }

  const evidenceBytes = readNumber(raw.evidence_bytes)
  const evidenceBytesText = evidenceBytes !== null ? `${evidenceBytes} 字节` : NOT_RECORDED
  const trimmed = raw.trimmed === true
  const trimmedNotice = trimmed
    ? `证据已被总大小裁剪（trimmed=true，evidence_bytes=${evidenceBytesText}）；被裁剪的候选明细不完整，阶段骨架仍保留`
    : null

  const topContext = mapContext(raw.context)
  const config = buildEvidenceConfigEntries(raw.config)
  const answerRef = mapAnswerRef(raw.answer_ref)

  if (version === 1) {
    const call = buildCallView({
      key: 'request',
      retrievalId: '',
      requestLevel: true,
      registered: false,
      meta: { context: raw.context },
      rawStages: stageEntries,
      sortByStageKey: false,
      issues
    })
    return {
      kind: 'v1',
      schemaVersion: 1,
      schemaLabel: 'v1',
      notice: null,
      issues,
      calls: [call],
      showCallSelector: false,
      hasCallSelection: false,
      context: topContext,
      config,
      answerRef,
      evidenceBytes,
      evidenceBytesText,
      trimmed,
      trimmedNotice,
      totalStages: stageEntries.length
    }
  }

  // ---- v2：按 retrieval_id 分开管线检索与 Agent 多次调用 ----
  const UNREGISTERED_KEY = '__unregistered__'
  const metaByKey = new Map<string, Record<string, unknown>>()
  const registeredKeys: string[] = []
  const retrievalsRaw = raw.retrievals
  if (retrievalsRaw !== undefined && retrievalsRaw !== null) {
    if (!Array.isArray(retrievalsRaw)) {
      issues.push({ code: 'invalid_retrievals', message: 'retrievals 不是数组，已按阶段 retrieval_id 分组展示' })
    } else {
      retrievalsRaw.forEach((entry, index) => {
        if (!isRecord(entry)) {
          issues.push({ code: 'invalid_retrieval_entry', message: `retrievals[${index}] 不是对象，已忽略` })
          return
        }
        const call = entry as TraceRetrievalCall
        const rid = readText(call.retrieval_id)
        if (!rid) {
          issues.push({ code: 'missing_retrieval_id', message: `retrievals[${index}] 缺少 retrieval_id，已忽略` })
          return
        }
        if (metaByKey.has(rid)) {
          issues.push({ code: 'duplicate_retrieval_id', message: `重复的 retrieval_id=${rid}，仅使用首次登记条目` })
          return
        }
        metaByKey.set(rid, entry)
        registeredKeys.push(rid)
      })
    }
  }

  const stageGroups = new Map<string, Array<{ raw: Record<string, unknown>; index: number }>>()
  const stageGroupOrder: string[] = []
  for (const entry of stageEntries) {
    const rid = readText(entry.raw.retrieval_id)
    const groupKey = rid || UNREGISTERED_KEY
    const existing = stageGroups.get(groupKey)
    if (existing) {
      existing.push(entry)
    } else {
      stageGroups.set(groupKey, [entry])
      stageGroupOrder.push(groupKey)
    }
  }

  const calls: EvidenceCallView[] = []
  for (const rid of registeredKeys) {
    calls.push(
      buildCallView({
        key: `call:${rid}`,
        retrievalId: rid,
        requestLevel: false,
        registered: true,
        meta: metaByKey.get(rid) ?? null,
        rawStages: stageGroups.get(rid) ?? [],
        sortByStageKey: true,
        issues
      })
    )
  }
  for (const groupKey of stageGroupOrder) {
    if (metaByKey.has(groupKey)) continue
    const rid = groupKey === UNREGISTERED_KEY ? '' : groupKey
    calls.push(
      buildCallView({
        key: `call:unregistered:${groupKey}`,
        retrievalId: rid,
        requestLevel: false,
        registered: false,
        meta: null,
        rawStages: stageGroups.get(groupKey) ?? [],
        sortByStageKey: true,
        issues
      })
    )
  }

  return {
    kind: 'v2',
    schemaVersion: 2,
    schemaLabel: 'v2',
    notice: null,
    issues,
    calls,
    showCallSelector: true,
    hasCallSelection: calls.length > 1,
    context: topContext,
    config,
    answerRef,
    evidenceBytes,
    evidenceBytesText,
    trimmed,
    trimmedNotice,
    totalStages: stageEntries.length
  }
}

/**
 * 把原始 retrieval_evidence 转成页面视图模型。
 * - null/undefined → kind='none'（历史无证据，不是错误）；
 * - 非对象/缺 stages/类型错/未知或不支持版本 → kind='invalid' + notice/issues；
 * - v1 → 单一请求级分组（showCallSelector=false）；v2 → 按 retrieval_id 分组（未登记调用单列）。
 * 任何内部异常都降级为 invalid，绝不向页面抛错。
 */
export function convertRetrievalEvidence(raw: unknown): TraceEvidenceView {
  try {
    return convertUnsafe(raw)
  } catch (error) {
    const message = error instanceof Error ? error.message : '未知错误'
    return invalidView([{ code: 'unexpected_error', message: `证据转换异常：${message}` }])
  }
}
