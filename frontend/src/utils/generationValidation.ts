/**
 * B2b-02 生成校验错误的前端安全归一化。
 *
 * 后端（personal_generation_validation.py）只产出固定错误枚举 + 受控数字位置，
 * 且 validation_errors 会在响应顶层、batch.validation_errors、
 * batch.progress.validation_errors 三处冗余。前端必须再次白名单校验：
 * - 仅接受已知枚举与 `paragraph[i]` / `citation[j]` / `variant[k]` 受控位置；
 * - 未知键名、任意文本、provider 原始消息一律不原样渲染，只计数并替换为通用提示；
 * - 三处来源取并集去重，轮询/重放/失败态都走同一入口。
 */

export const GENERATION_PARAGRAPH_ROLES = ['heading', 'paragraph', 'quote'] as const
export type GenerationParagraphRole = (typeof GENERATION_PARAGRAPH_ROLES)[number]

export function isKnownGenerationRole(role: unknown): role is GenerationParagraphRole {
  return typeof role === 'string' && (GENERATION_PARAGRAPH_ROLES as readonly string[]).includes(role)
}

const INDEX = String.raw`\d{1,5}`
const PARAGRAPH = `paragraph\\[${INDEX}\\]`
const CITATION = `${PARAGRAPH}\\.citation\\[${INDEX}\\]`
/** 服务端多变体错误前缀，如 `variant[0]:paragraph[1]_fact_paragraph_without_citation`。 */
const VARIANT_PREFIX = `(?:variant\\[${INDEX}\\]:)?`

/** 顶层结构错误（validate_output_schema 裸码，可能带 variant 前缀）。 */
const TOP_LEVEL_CODES = [
  'output_not_object',
  'unknown_top_level_field',
  'missing_top_level_field',
  'bad_title',
  'bad_status',
  'bad_warnings',
  'bad_missing_points',
  'paragraphs_not_list'
] as const

/** paragraph[i]_<suffix> 固定枚举。 */
const PARAGRAPH_SUFFIXES = [
  'not_object',
  'unknown_field',
  'missing_field',
  'bad_paragraph_id',
  'duplicate_paragraph_id',
  'bad_role',
  'bad_provenance',
  'bad_text',
  'review_not_object',
  'review_unknown_field',
  'bad_review_status',
  'bad_review_reason',
  'citations_not_list',
  'auto_heading_not_server_derived',
  'auto_heading_must_not_cite',
  'user_stated_without_server_basis',
  'user_stated_must_not_cite',
  'fact_paragraph_without_citation',
  'rewritten_requires_needs_verification',
  'excerpt_text_not_grounded'
] as const

/** paragraph[i].citation[j]_<suffix> 固定枚举（结构 + 权威核对）。 */
const CITATION_SUFFIXES = [
  'not_object',
  'unknown_field',
  'missing_field',
  'bad_snapshot_id',
  'bad_note_id',
  'bad_note_version',
  'bad_range_type',
  'bad_range',
  'bad_quote',
  'bad_quote_hash',
  'bad_paragraph_id_ref',
  'snapshot_identity_mismatch',
  'note_not_in_snapshot',
  'note_unavailable',
  'range_out_of_bounds',
  'quote_range_mismatch',
  'quote_hash_mismatch',
  'snapshot_membership_denied',
  'snapshot_member_hash_mismatch',
  'paragraph_identity_mismatch',
  'not_bound_to_outline_paragraph'
] as const

const SAFE_CODE_PATTERNS: RegExp[] = [
  new RegExp(`^${VARIANT_PREFIX}(?:${TOP_LEVEL_CODES.join('|')})$`),
  new RegExp(`^${VARIANT_PREFIX}(?:${PARAGRAPH})_(?:${PARAGRAPH_SUFFIXES.join('|')})$`),
  new RegExp(`^${VARIANT_PREFIX}(?:${CITATION})_(?:${CITATION_SUFFIXES.join('|')})$`),
  // paragraph[i]_missing_outline_binding:<note_id>:<note_version>，key 为受控 ID 字符。
  new RegExp(
    `^${VARIANT_PREFIX}${PARAGRAPH}_missing_outline_binding:[A-Za-z0-9_.:-]{1,128}:\\d{1,6}$`
  ),
  // 变体级业务错误（无冒号前缀形式）。
  new RegExp(`^variant\\[${INDEX}\\]_missing_output$`),
  new RegExp(`^variant\\[${INDEX}\\]:(?:partial_output_not_allowed|model_refused_or_empty)$`)
]

export function isSafeValidationCode(code: unknown): code is string {
  return typeof code === 'string' && code.length <= 200 && SAFE_CODE_PATTERNS.some((re) => re.test(code))
}

export interface SafeValidationErrors {
  /** 去重后的白名单错误码（可安全展示，仅含枚举与数字位置）。 */
  codes: string[]
  /** 被丢弃的非白名单/非字符串条目数（不保留原文）。 */
  unsafeCount: number
}

/**
 * 从任意响应/批次容器中收集 validation_errors。
 * 每个容器可以是：错误码数组、含 validation_errors 的对象（响应体/batch），
 * 或含 progress.validation_errors 的 batch 对象；多层来源自动并集。
 */
export function collectValidationErrors(...containers: unknown[]): SafeValidationErrors {
  const raw: unknown[] = []
  const pushFromObject = (obj: Record<string, unknown>): void => {
    if (Array.isArray(obj.validation_errors)) raw.push(...obj.validation_errors)
    const progress = obj.progress
    if (progress && typeof progress === 'object' && !Array.isArray(progress)) {
      const progressRecord = progress as Record<string, unknown>
      if (Array.isArray(progressRecord.validation_errors)) {
        raw.push(...progressRecord.validation_errors)
      }
    }
  }
  for (const container of containers) {
    if (Array.isArray(container)) {
      raw.push(...container)
    } else if (container && typeof container === 'object') {
      pushFromObject(container as Record<string, unknown>)
    }
  }

  const codes: string[] = []
  const seen = new Set<string>()
  let unsafeCount = 0
  for (const item of raw) {
    if (!isSafeValidationCode(item)) {
      unsafeCount += 1
      continue
    }
    if (!seen.has(item)) {
      seen.add(item)
      codes.push(item)
    }
  }
  return { codes, unsafeCount }
}

/** 常见错误码的中文安全标签；未命中时直接展示白名单码本身（仍是固定枚举）。 */
const CODE_LABELS: Record<string, string> = {
  model_refused: '模型拒答或返回空稿',
  output_schema_invalid: '输出未通过结构校验',
  citation_invalid: '来源引用核对未通过',
  output_partial: '仅返回部分变体',
  fact_paragraph_without_citation: '事实段缺少有效引用',
  missing_top_level_field: '缺少必填顶层字段',
  unknown_top_level_field: '存在未知顶层字段（名称已隐藏）',
  bad_role: '段落角色非法',
  bad_provenance: '段落来源标记非法',
  bad_text: '段落正文非法',
  duplicate_paragraph_id: '段落 ID 重复',
  auto_heading_not_server_derived: '标题段非服务端提纲派生',
  auto_heading_must_not_cite: '自动标题不得携带引用',
  user_stated_without_server_basis: '用户陈述缺少服务端依据',
  user_stated_must_not_cite: '用户陈述段不得携带引用',
  rewritten_requires_needs_verification: '改写段缺少待复核标记',
  excerpt_text_not_grounded: '摘录正文与引用原文不一致',
  note_not_in_snapshot: '引用来源不在本次快照',
  note_unavailable: '引用来源已不可用',
  quote_range_mismatch: '引用字符范围与原文不一致',
  quote_hash_mismatch: '引用哈希校验失败',
  snapshot_membership_denied: '引用位置不属于快照成员段落',
  not_bound_to_outline_paragraph: '引用未绑定到对应提纲段落',
  missing_outline_binding: '提纲来源定位未完整覆盖',
  partial_output_not_allowed: '不允许部分变体输出',
  model_refused_or_empty: '变体被拒答或输出为空',
  missing_output: '缺少变体输出'
}

export function validationErrorLabel(code: string): string {
  // 去掉 variant 前缀与受控位置，按固定枚举后缀匹配中文标签。
  const stripped = code.replace(/^variant\[\d+\]:/, '')
  if (stripped.startsWith('paragraph[') && stripped.includes('_missing_outline_binding:')) {
    return CODE_LABELS.missing_outline_binding ?? '提纲来源定位未完整覆盖'
  }
  const suffixMatch = stripped.match(/(?:paragraph\[\d+\](?:\.citation\[\d+\])?)_(.+)$/)
  const suffix = suffixMatch?.[1]
  if (suffix && CODE_LABELS[suffix]) return CODE_LABELS[suffix]
  if (CODE_LABELS[stripped]) return CODE_LABELS[stripped]
  return '生成结果未通过安全校验'
}
