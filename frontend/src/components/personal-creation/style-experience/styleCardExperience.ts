/**
 * P3c-B 文风卡离线体验：选择、参数摘要、版本对照与只读 provider。
 *
 * 纯前端、纯函数、无网络：
 * - 数据来自 {@link BUILTIN_STYLE_CARDS}（P3b 后端 JSON 的只读镜像，对等测试守护）；
 * - 不导入 @/queries/*，不接触 axios/fetch，不向生成请求写入任何风格字段；
 * - 风格参数只用于本模块的预览与对照，不进入 citation/provenance/quote_hash/review/
 *   生成批次状态，也不参与采纳、保存、导出与来源校验。
 *
 * 版本对照的对象是“风格卡定义与参数版本”，不是模型生成正文或服务端草稿版本；
 * original_voice / literary_prose 的真实双版本展示契约仍由 WritingGenerationPanel 保留。
 */

import {
  BUILTIN_STYLE_CARDS,
  type StyleCardDefinition,
  type StyleParamMap,
  type StyleParamValue
} from './styleCardsData'

export type { StyleCardDefinition, StyleParamMap, StyleParamValue } from './styleCardsData'

/**
 * 离线体验固定边界文案（组件与测试共用，避免多处措辞漂移）。
 *
 * 信息层级（P4）：
 * - compact* / *FriendlyNotice 为普通视图文案，不出现 P3b、variant、quote_hash、开关名、状态码；
 * - title / notice / candidateNotice / activeNotice 为技术详情文案，仅在展开“技术详情”后渲染。
 */
export const STYLE_EXPERIENCE_BOUNDARY = {
  compactTitle: '文风卡离线预览',
  compactNotice:
    '仅预览，暂不影响生成：所选文风卡不会传给生成请求；本次生成仍只产出“原创原声 / 文艺散文”两个版本，也不会调用真实模型。',
  title: '技术详情：P3b 内置数据 · 离线体验（不调用模型）',
  offlineBadge: '仅预览 · 不影响生成',
  notice:
    '离线预览：仅预览内置风格卡的语言参数与卡版本差异，不改变真实性、来源、引用、quote_hash、审核状态或生成批次；不会调用真实模型，也不会开启默认生成（PERSONAL_WRITING_STYLE_CARDS_ENABLED 服务端默认 false 保持不变）。',
  compareNotice:
    '对照对象是风格卡定义、参数与卡版本（本地只读内置数据），不是模型生成正文或草稿版本；下方真实生成成功后的“原创原声 / 文艺散文”双版本对照、采纳、保存与导出契约保持不变。',
  candidateNotice:
    '候选卡（candidate）尚未进入当前 API 白名单，仅可离线预览；真实生成请求会被服务端拒绝（invalid_variants / candidate_only），不得视为可生成。',
  activeNotice:
    '正式卡（active）的 target_variant 与当前 API 枚举对齐；但真实生成开关仍默认关闭，当前 generate 在未配置模型时返回 503 model_unavailable。',
  candidateFriendlyNotice:
    '这是候选文风卡，目前仅支持离线预览：当前生成接口还不支持该文风，选择它不会改变本次生成，也不会传入请求。',
  activeFriendlyNotice:
    '这是正式文风卡，可离线查看完整参数；但所选文风不会传入生成请求，本次生成仍使用原有“原创原声 / 文艺散文”两个版本。'
} as const

/**
 * 治理字段：与后端 personal_style_cards.PROTECTED_PARAMETER_FIELDS 对齐的前端镜像。
 * 风格体验状态与参数摘要永远不得包含这些键。
 */
export const GOVERNANCE_PROTECTED_FIELDS = [
  'citations',
  'provenance',
  'review.status',
  'snapshot_id',
  'quote',
  'quote_hash',
  'status',
  'user_stated',
  'model_route',
  'model_name',
  'base_url',
  'endpoint',
  'api_key',
  'secret',
  'token'
] as const

/** 离线体验自身允许持有的 UI 状态字段（白名单）；任何治理字段都不得出现在其中。 */
export const STYLE_EXPERIENCE_STATE_FIELDS = [
  'mode',
  'selectedCardId',
  'selectedVersion',
  'compareBaseId',
  'compareBaseVersion',
  'compareOtherId',
  'compareOtherVersion'
] as const

/** 卡片展示顺序：两张正式卡在前，候选卡在后（与 P3b 设计包叙述顺序一致）。 */
export const CARD_DISPLAY_ORDER = [
  'original_voice',
  'literary_prose',
  'concise_field_notes',
  'reflective_essay'
] as const

export type StyleExperienceMode = 'browse' | 'compare'

export interface StyleCardVersionRef {
  style_card_id: string
  version: string
  status: StyleCardDefinition['status']
  prompt_profile_version: string
  /** 内置数据只包含一个已发布版本；不伪造历史版本。 */
  builtin: true
}

export interface StyleParamRow {
  key: string
  label: string
  value: string
  raw: StyleParamValue
}

export interface StyleParamGroup {
  group: string
  groupLabel: string
  rows: StyleParamRow[]
}

export interface StyleCardDiffRow {
  kind: 'identity' | 'parameter' | 'scenario' | 'safety'
  field: string
  label: string
  baseValue: string
  otherValue: string
  changed: boolean
}

export interface StyleCardComparison {
  base: StyleCardDefinition
  other: StyleCardDefinition
  baseVersion: StyleCardVersionRef
  otherVersion: StyleCardVersionRef
  rows: StyleCardDiffRow[]
  changedCount: number
  parameterChangedCount: number
}

export class StyleExperienceError extends Error {
  code: string

  constructor(code: string, message: string) {
    super(message)
    this.name = 'StyleExperienceError'
    this.code = code
  }
}

/** 只读离线 provider 接缝：当前实现为静态数据；未来若新增只读后端接口可替换实现，组件不变。 */
export interface StyleCardProvider {
  readonly kind: 'offline-static' | 'read-only-http'
  listCards(): Promise<StyleCardDefinition[]>
  getCard(styleCardId: string, version?: string): Promise<StyleCardVersionRef | undefined>
}

export function listStyleCards(): StyleCardDefinition[] {
  const byId = new Map(BUILTIN_STYLE_CARDS.map((card) => [card.style_card_id, card]))
  return CARD_DISPLAY_ORDER.map((id) => byId.get(id)).filter(
    (card): card is StyleCardDefinition => card !== undefined
  )
}

export function getStyleCard(styleCardId: string): StyleCardDefinition | undefined {
  return BUILTIN_STYLE_CARDS.find((card) => card.style_card_id === styleCardId)
}

/** 内置卡当前只有数据文件中的一个版本；显式不生成虚构历史版本。 */
export function getBuiltinCardVersions(card: StyleCardDefinition): StyleCardVersionRef[] {
  return [
    {
      style_card_id: card.style_card_id,
      version: card.version,
      status: card.status,
      prompt_profile_version: card.prompt_profile.prompt_profile_version,
      builtin: true
    }
  ]
}

export function resolveCardVersion(
  card: StyleCardDefinition,
  version?: string | null
): StyleCardVersionRef {
  const versions = getBuiltinCardVersions(card)
  const matched = version
    ? versions.find((item) => item.version === version)
    : versions[0]
  if (!matched) {
    throw new StyleExperienceError(
      'unknown_style_card_version',
      `unknown_style_card_version: 风格卡 ${card.style_card_id} 不存在内置版本 ${version ?? ''}`
    )
  }
  return matched
}

export function createOfflineStyleProvider(): StyleCardProvider {
  return {
    kind: 'offline-static',
    async listCards(): Promise<StyleCardDefinition[]> {
      // 深拷贝，避免组件或测试误改只读镜像。
      return JSON.parse(JSON.stringify(listStyleCards())) as StyleCardDefinition[]
    },
    async getCard(styleCardId: string, version?: string): Promise<StyleCardVersionRef | undefined> {
      const card = getStyleCard(styleCardId)
      if (!card) return undefined
      return resolveCardVersion(card, version)
    }
  }
}

// ---------------------------------------------------------------------------
// 参数中文摘要
// ---------------------------------------------------------------------------

const PARAM_GROUP_LABELS: Record<string, string> = {
  rhythm: '句段节奏',
  punctuation: '标点与语气',
  voice: '人称、语气与程度',
  rhetoric: '修辞、细节与衔接',
  structure: '结构与排版',
  other: '其他参数'
}

const PARAM_GROUP_BY_KEY: Record<string, string> = {
  sentence_length_target_chars: 'rhythm',
  sentence_length_spread_chars: 'rhythm',
  short_sentence_ratio: 'rhythm',
  long_sentence_ratio: 'rhythm',
  paragraph_sentence_min: 'rhythm',
  paragraph_sentence_max: 'rhythm',
  paragraph_length_target_chars: 'rhythm',
  paragraph_break_policy: 'rhythm',
  punctuation_per_100_chars: 'punctuation',
  comma_preference: 'punctuation',
  semicolon_allowed: 'punctuation',
  ellipsis_allowed: 'punctuation',
  exclamation_max_per_paragraph: 'punctuation',
  question_allowed: 'punctuation',
  emoji_allowed: 'punctuation',
  person: 'voice',
  perspective_lock: 'voice',
  address_reader: 'voice',
  tone: 'voice',
  formality_level: 'voice',
  colloquialism_level: 'voice',
  dialect_flavor_level: 'voice',
  hedging_level: 'voice',
  imagery_density: 'rhetoric',
  metaphor_density: 'rhetoric',
  rhetoric_level: 'rhetoric',
  abstraction_level: 'rhetoric',
  detail_density: 'rhetoric',
  transition_density: 'rhetoric',
  repetition_tolerance: 'rhetoric',
  title_style: 'structure',
  title_max_chars: 'structure',
  heading_style: 'structure',
  list_usage: 'structure',
  opening_style: 'structure',
  closing_style: 'structure',
  punctuation_profile: 'structure',
  quote_style: 'structure',
  paragraph_separator: 'structure'
}

export const PARAM_LABELS: Record<string, string> = {
  sentence_length_target_chars: '句长目标（字）',
  sentence_length_spread_chars: '句长浮动（字）',
  short_sentence_ratio: '短句占比',
  long_sentence_ratio: '长句占比',
  paragraph_sentence_min: '每段最少句数',
  paragraph_sentence_max: '每段最多句数',
  paragraph_length_target_chars: '段长目标（字）',
  paragraph_break_policy: '分段策略',
  punctuation_per_100_chars: '每百字标点密度',
  comma_preference: '逗号偏好',
  semicolon_allowed: '允许分号',
  ellipsis_allowed: '允许省略号',
  exclamation_max_per_paragraph: '每段感叹号上限',
  question_allowed: '允许问句',
  person: '人称',
  perspective_lock: '视角锁定',
  address_reader: '直接称呼读者',
  tone: '语气',
  formality_level: '正式度（0-100）',
  colloquialism_level: '口语化程度（0-100）',
  dialect_flavor_level: '方言色彩（0-100）',
  hedging_level: '保留/含糊程度（0-100）',
  imagery_density: '意象密度（0-100）',
  metaphor_density: '比喻密度（0-100）',
  rhetoric_level: '修辞强度（0-100）',
  abstraction_level: '抽象程度（0-100）',
  detail_density: '细节密度（0-100）',
  transition_density: '衔接密度（0-100）',
  repetition_tolerance: '重复容忍度（0-100）',
  emoji_allowed: '允许表情符号',
  title_style: '标题风格',
  title_max_chars: '标题最大字数',
  heading_style: '小标题风格',
  list_usage: '列表使用',
  opening_style: '开头方式',
  closing_style: '结尾方式',
  punctuation_profile: '标点体系',
  quote_style: '引用标点',
  paragraph_separator: '段落分隔'
}

const PARAM_VALUE_LABELS: Record<string, Record<string, string>> = {
  paragraph_break_policy: {
    source_faithful: '忠于原文分段',
    balanced: '均衡分段',
    short: '短段为主'
  },
  comma_preference: { balanced: '均衡', low: '少用逗号' },
  person: { first_singular: '第一人称单数（我）' },
  tone: { plain: '平实', reflective: '反思/抒情' },
  title_style: {
    faithful: '忠于原标题',
    literary: '文学化标题',
    minimal: '极简标题',
    descriptive: '描述性标题'
  },
  heading_style: {
    source_heading: '沿用来源标题',
    short_heading: '短小标题',
    numbered: '编号小标题'
  },
  list_usage: { sparingly: '少量使用', none: '不使用列表', structured: '结构化列表' },
  opening_style: { direct: '直接入题', scene: '场景切入', reflection: '反思切入' },
  closing_style: { plain_end: '平实收尾', reflection: '反思收尾', open_question: '开放问题收尾' },
  punctuation_profile: { chinese_fullwidth: '中文全角标点', conservative: '保守标点' },
  quote_style: { chinese_double: '中文双引号' },
  paragraph_separator: { blank_line: '空行分隔' }
}

export function paramLabel(key: string): string {
  return PARAM_LABELS[key] ?? key
}

export function formatParamValue(key: string, value: StyleParamValue): string {
  if (typeof value === 'boolean') {
    if (key.endsWith('_allowed')) return value ? '允许' : '不允许'
    if (key === 'perspective_lock') return value ? '锁定' : '不锁定'
    if (key === 'address_reader') return value ? '是' : '否'
    return value ? '是' : '否'
  }
  if (typeof value === 'number') {
    if (key.endsWith('_ratio')) return `${Math.round(value * 100)}%`
    return String(value)
  }
  return PARAM_VALUE_LABELS[key]?.[value] ?? value
}

/** 按固定分组把卡片默认参数整理成中文摘要；遍历实际 defaults，保证不丢字段。 */
export function summarizeParameters(card: StyleCardDefinition): StyleParamGroup[] {
  const groups = new Map<string, StyleParamGroup>()
  for (const [key, raw] of Object.entries(card.parameter_profile.defaults)) {
    const groupKey = PARAM_GROUP_BY_KEY[key] ?? 'other'
    let group = groups.get(groupKey)
    if (!group) {
      group = { group: groupKey, groupLabel: PARAM_GROUP_LABELS[groupKey] ?? groupKey, rows: [] }
      groups.set(groupKey, group)
    }
    group.rows.push({ key, label: paramLabel(key), value: formatParamValue(key, raw), raw })
  }
  const order = ['rhythm', 'punctuation', 'voice', 'rhetoric', 'structure', 'other']
  return order
    .filter((key) => groups.has(key))
    .map((key) => groups.get(key) as StyleParamGroup)
}

/**
 * 仅用于离线预览的稳定短指纹（非服务端 style_params_digest，不进入任何审计/批次状态）。
 * FNV-1a 32bit 双轮，输出 16 位十六进制。
 */
export function localParamsFingerprint(params: StyleParamMap): string {
  const canonical = JSON.stringify(
    Object.keys(params)
      .sort()
      .reduce<Record<string, StyleParamValue>>((acc, key) => {
        const value = params[key]
        if (value !== undefined) acc[key] = value
        return acc
      }, {})
  )
  let h1 = 0x811c9dc5
  let h2 = 0x9e3779b9
  for (let round = 0; round < 2; round += 1) {
    for (let i = 0; i < canonical.length; i += 1) {
      const code = canonical.charCodeAt(i) + round * 31
      h1 = Math.imul(h1 ^ code, 0x01000193)
      h2 = Math.imul(h2 ^ (code + i), 0x85ebca6b)
    }
  }
  return (
    (h1 >>> 0).toString(16).padStart(8, '0') + (h2 >>> 0).toString(16).padStart(8, '0')
  )
}

// ---------------------------------------------------------------------------
// 版本/卡片对照
// ---------------------------------------------------------------------------

function displayIdentityRows(card: StyleCardDefinition): Array<Omit<StyleCardDiffRow, 'changed'>> {
  return [
    { kind: 'identity', field: 'display_name', label: '中文名称', baseValue: card.display_name, otherValue: '' },
    { kind: 'identity', field: 'version', label: '卡版本', baseValue: card.version, otherValue: '' },
    { kind: 'identity', field: 'status', label: '状态', baseValue: card.status, otherValue: '' },
    {
      kind: 'identity',
      field: 'target_variant',
      label: '目标 variant',
      baseValue: card.variant_mapping.target_variant,
      otherValue: ''
    },
    {
      kind: 'identity',
      field: 'current_api_supported',
      label: '当前 API 支持',
      baseValue: card.variant_mapping.current_api_supported ? '是' : '否（候选）',
      otherValue: ''
    },
    {
      kind: 'identity',
      field: 'prompt_profile_version',
      label: '提示词配置版本',
      baseValue: card.prompt_profile.prompt_profile_version,
      otherValue: ''
    },
    {
      kind: 'identity',
      field: 'schema_version',
      label: 'Schema 版本',
      baseValue: card.schema_version,
      otherValue: ''
    }
  ]
}

function joinList(items: string[]): string {
  return items.length ? items.join('；') : '（无）'
}

/** 对照两张风格卡（可指定各自内置版本）；只比较卡定义/参数，不生成任何正文。 */
export function compareStyleCards(
  baseCard: StyleCardDefinition,
  otherCard: StyleCardDefinition,
  baseVersion?: string | null,
  otherVersion?: string | null
): StyleCardComparison {
  const baseRef = resolveCardVersion(baseCard, baseVersion)
  const otherRef = resolveCardVersion(otherCard, otherVersion)
  const rows: StyleCardDiffRow[] = []

  for (const identity of displayIdentityRows(baseCard)) {
    const otherValue =
      identity.field === 'display_name'
        ? otherCard.display_name
        : identity.field === 'version'
          ? otherRef.version
          : identity.field === 'status'
            ? otherCard.status
            : identity.field === 'target_variant'
              ? otherCard.variant_mapping.target_variant
              : identity.field === 'current_api_supported'
                ? otherCard.variant_mapping.current_api_supported
                  ? '是'
                  : '否（候选）'
                : identity.field === 'prompt_profile_version'
                  ? otherCard.prompt_profile.prompt_profile_version
                  : otherCard.schema_version
    rows.push({ ...identity, otherValue, changed: identity.baseValue !== otherValue })
  }

  const baseParams = baseCard.parameter_profile.defaults
  const otherParams = otherCard.parameter_profile.defaults
  const keys = Array.from(new Set([...Object.keys(baseParams), ...Object.keys(otherParams)])).sort()
  let parameterChangedCount = 0
  for (const key of keys) {
    const baseRaw = baseParams[key]
    const otherRaw = otherParams[key]
    const baseValue = baseRaw === undefined ? '（本卡无此参数）' : formatParamValue(key, baseRaw)
    const otherValue = otherRaw === undefined ? '（本卡无此参数）' : formatParamValue(key, otherRaw)
    const changed = baseValue !== otherValue
    if (changed) parameterChangedCount += 1
    rows.push({
      kind: 'parameter',
      field: key,
      label: paramLabel(key),
      baseValue,
      otherValue,
      changed
    })
  }

  const scenarioPairs: Array<{ field: string; label: string; base: string[]; other: string[] }> = [
    {
      field: 'applicable_scenarios',
      label: '适用场景',
      base: baseCard.applicable_scenarios,
      other: otherCard.applicable_scenarios
    },
    {
      field: 'non_applicable_scenarios',
      label: '风险/不适用限制',
      base: baseCard.non_applicable_scenarios,
      other: otherCard.non_applicable_scenarios
    },
    {
      field: 'safety_boundaries',
      label: '安全边界',
      base: baseCard.safety_boundaries,
      other: otherCard.safety_boundaries
    }
  ]
  for (const pair of scenarioPairs) {
    const baseValue = joinList(pair.base)
    const otherValue = joinList(pair.other)
    rows.push({
      kind: pair.field === 'safety_boundaries' ? 'safety' : 'scenario',
      field: pair.field,
      label: pair.label,
      baseValue,
      otherValue,
      changed: baseValue !== otherValue
    })
  }

  return {
    base: baseCard,
    other: otherCard,
    baseVersion: baseRef,
    otherVersion: otherRef,
    rows,
    changedCount: rows.filter((row) => row.changed).length,
    parameterChangedCount
  }
}

/** 校验离线体验 UI 状态白名单：治理字段不得混入（供单测与未来接入复用）。 */
export function assertExperienceStateIsClean(state: Record<string, unknown>): void {
  const keys = Object.keys(state)
  const leaked = keys.filter(
    (key) =>
      (GOVERNANCE_PROTECTED_FIELDS as readonly string[]).includes(key) ||
      key.includes('quote_hash') ||
      key === 'citations' ||
      key === 'review'
  )
  if (leaked.length) {
    throw new StyleExperienceError(
      'style_experience_state_touches_governance',
      `style_experience_state_touches_governance: ${leaked.join(',')}`
    )
  }
  const unknown = keys.filter(
    (key) => !(STYLE_EXPERIENCE_STATE_FIELDS as readonly string[]).includes(key)
  )
  if (unknown.length) {
    throw new StyleExperienceError(
      'style_experience_unknown_state_field',
      `style_experience_unknown_state_field: ${unknown.join(',')}`
    )
  }
}
