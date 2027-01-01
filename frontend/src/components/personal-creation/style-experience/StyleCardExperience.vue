<script setup lang="ts">
/**
 * P3c-B 文风卡离线体验（选择 / 参数预览 / 版本对照）。
 *
 * 边界（与 PR 描述一致）：
 * - 纯本地静态数据 + 只读 provider 接缝，不调用模型、不访问网络、不读写 store/query；
 * - 不 emit 任何采纳/保存/生成事件，不修改 WritingGenerationPanel 的请求载荷与批次状态；
 * - 风格参数仅在本组件内预览，不进入 citation/provenance/quote_hash/review；
 * - 版本对照是“卡定义/参数版本”对照，不伪造模型生成正文，真实双版本契约在面板下方保留。
 *
 * P4 信息层级：
 * - 默认只展示一行选择、中文短摘要与“仅预览，暂不影响生成”提示；
 * - 完整参数预览、版本差异对照默认折叠，按需展开；
 * - P3b / variant / quote_hash / 开关名 / 内部状态码等技术字段仅在“技术详情”中出现。
 */
import { computed, onMounted, ref, watch } from 'vue'
import {
  CARD_DISPLAY_ORDER,
  STYLE_EXPERIENCE_BOUNDARY,
  compareStyleCards,
  createOfflineStyleProvider,
  getBuiltinCardVersions,
  listStyleCards,
  localParamsFingerprint,
  summarizeParameters,
  type StyleCardDefinition,
  type StyleCardProvider,
  type StyleCardVersionRef
} from './styleCardExperience'

defineOptions({ name: 'StyleCardExperience' })

const props = withDefaults(defineProps<{ provider?: StyleCardProvider }>(), {
  provider: undefined
})

const provider: StyleCardProvider = props.provider ?? createOfflineStyleProvider()

const cards = ref<StyleCardDefinition[]>(listStyleCards())
const loadError = ref(false)

// P4：三块内容均默认折叠，避免长参数页把生成入口挤到首屏之外。
const paramsOpen = ref(false)
const compareOpen = ref(false)
const techOpen = ref(false)

const selectedId = ref<string>('original_voice')
const selectedVersion = ref<string>('1.0.0')
const baseId = ref<string>('original_voice')
const baseVersion = ref<string>('1.0.0')
const otherId = ref<string>('literary_prose')
const otherVersion = ref<string>('1.0.0')
const onlyChanged = ref(false)

onMounted(async () => {
  try {
    cards.value = await provider.listCards()
  } catch {
    // 静态 provider 不会失败；保留内置同步数据并给出中性提示，不影响生成面板。
    loadError.value = true
  }
})

function cardById(id: string): StyleCardDefinition | undefined {
  return cards.value.find((card) => card.style_card_id === id)
}

const orderedCards = computed<StyleCardDefinition[]>(() => {
  const byId = new Map(cards.value.map((card) => [card.style_card_id, card]))
  const ordered = CARD_DISPLAY_ORDER.map((id) => byId.get(id)).filter(
    (card): card is StyleCardDefinition => card !== undefined
  )
  return ordered.length ? ordered : cards.value
})

const selectedCard = computed<StyleCardDefinition | null>(
  () => cardById(selectedId.value) ?? null
)
const selectedVersions = computed<StyleCardVersionRef[]>(() =>
  selectedCard.value ? getBuiltinCardVersions(selectedCard.value) : []
)
const paramGroups = computed(() =>
  selectedCard.value ? summarizeParameters(selectedCard.value) : []
)
const paramFingerprint = computed(() =>
  selectedCard.value
    ? localParamsFingerprint(selectedCard.value.parameter_profile.defaults)
    : ''
)

const baseCard = computed<StyleCardDefinition | null>(() => cardById(baseId.value) ?? null)
const otherCard = computed<StyleCardDefinition | null>(() => cardById(otherId.value) ?? null)
const baseVersions = computed<StyleCardVersionRef[]>(() =>
  baseCard.value ? getBuiltinCardVersions(baseCard.value) : []
)
const otherVersions = computed<StyleCardVersionRef[]>(() =>
  otherCard.value ? getBuiltinCardVersions(otherCard.value) : []
)

const comparison = computed(() => {
  if (!baseCard.value || !otherCard.value) return null
  return compareStyleCards(
    baseCard.value,
    otherCard.value,
    baseVersion.value,
    otherVersion.value
  )
})

/** 对照表不直接展示的内部身份字段（原始值在“对照技术字段”中查看）。 */
const HIDDEN_COMPARE_FIELDS = new Set(['schema_version', 'prompt_profile_version'])

const visibleDiffRows = computed(() => {
  if (!comparison.value) return []
  const rows = onlyChanged.value
    ? comparison.value.rows.filter((row) => row.changed)
    : comparison.value.rows
  return rows.filter((row) => !HIDDEN_COMPARE_FIELDS.has(row.field))
})

watch(selectedId, (id) => {
  const card = cardById(id)
  if (card) selectedVersion.value = getBuiltinCardVersions(card)[0]?.version ?? ''
})
watch(baseId, (id) => {
  const card = cardById(id)
  if (card) baseVersion.value = getBuiltinCardVersions(card)[0]?.version ?? ''
})
watch(otherId, (id) => {
  const card = cardById(id)
  if (card) otherVersion.value = getBuiltinCardVersions(card)[0]?.version ?? ''
})

function statusLabel(card: StyleCardDefinition): string {
  return card.status === 'active' ? '正式卡 · 可对应现有生成版本' : '候选卡 · 仅离线预览'
}

function statusShort(card: StyleCardDefinition): string {
  return card.status === 'active' ? '正式卡' : '候选卡'
}

function statusTone(card: StyleCardDefinition): string {
  return card.status === 'active'
    ? 'bg-success-soft text-success-content'
    : 'bg-warning-soft text-warning-content'
}

/** 普通视图使用的 variant 中文名映射；原始枚举只在技术详情展示。 */
const VARIANT_DISPLAY_NAMES: Record<string, string> = {
  original_voice: '原创原声',
  literary_prose: '文艺散文',
  concise_notes: '简洁观察手记（候选，当前接口不支持）'
}

function variantDisplayName(raw: string): string {
  return VARIANT_DISPLAY_NAMES[raw] ?? '未映射的候选文风'
}

function compactVariantLabel(card: StyleCardDefinition): string {
  const mapping = card.variant_mapping
  if (mapping.current_api_supported) {
    return `对应现有生成版本：${variantDisplayName(mapping.target_variant)}`
  }
  return `候选文风：${variantDisplayName(mapping.target_variant)}，当前生成接口暂不支持`
}

/** 对照表身份行标签中文化（逻辑层 label 保留技术措辞，仅展示层替换）。 */
const COMPARE_LABEL_OVERRIDES: Record<string, string> = {
  target_variant: '对应生成版本',
  current_api_supported: '当前生成接口支持'
}

function formatCompareLabel(row: { kind: string; field: string; label: string }): string {
  if (row.kind === 'identity' && COMPARE_LABEL_OVERRIDES[row.field]) {
    return COMPARE_LABEL_OVERRIDES[row.field] as string
  }
  return row.label
}

/** 对照单元格的中文化展示；纯逻辑层仍保留原始值与 data-field 供测试/调试。 */
function formatCompareCell(
  row: { kind: string; field: string },
  value: string
): string {
  if (value === '' || value === null || value === undefined) return '—'
  if (row.kind !== 'identity') return String(value)
  switch (row.field) {
    case 'status':
      if (value === 'active') return '正式卡'
      if (value === 'candidate') return '候选卡'
      return String(value)
    case 'target_variant':
      return variantDisplayName(String(value))
    case 'current_api_supported':
      return String(value).startsWith('是') ? '支持（对应现有生成版本）' : '暂不支持（候选）'
    default:
      return String(value)
  }
}
</script>

<template>
  <section
    class="mt-3 rounded-2xl border border-line bg-surface-muted p-3 text-xs text-content-secondary"
    data-testid="style-experience"
    aria-label="文风卡离线预览与版本对照"
  >
    <div class="flex flex-wrap items-center gap-2">
      <h4 class="text-sm font-semibold text-content-strong" data-testid="style-experience-title">
        {{ STYLE_EXPERIENCE_BOUNDARY.compactTitle }}
      </h4>
      <span
        class="rounded-full bg-info-soft px-2 py-0.5 text-[11px] text-primary-700"
        data-testid="style-experience-badge"
      >
        {{ STYLE_EXPERIENCE_BOUNDARY.offlineBadge }}
      </span>
      <button
        type="button"
        class="ml-auto inline-flex min-h-9 items-center rounded-xl border border-line bg-surface px-3 text-[11px] font-semibold text-content-secondary hover:bg-surface-hover"
        data-testid="style-experience-tech-toggle"
        :aria-expanded="techOpen"
        @click.prevent="techOpen = !techOpen"
      >
        {{ techOpen ? '收起技术详情' : '技术详情' }}
      </button>
    </div>

    <!-- 常驻短提示：普通视图不出现 quote_hash / 开关名 / P3b 等技术字段。 -->
    <p
      class="mt-2 rounded-xl border border-line bg-surface px-3 py-2 leading-5"
      data-testid="style-experience-boundary"
    >
      {{ STYLE_EXPERIENCE_BOUNDARY.compactNotice }}
    </p>
    <p v-if="loadError" class="mt-1 text-[11px] text-warning-content" data-testid="style-experience-load-error">
      离线数据加载异常，已使用内置镜像继续展示；不会发起网络请求。
    </p>

    <!-- 默认视图：一行选择 + 短摘要；参数与对照按需展开。 -->
    <div class="mt-2 grid gap-2" data-testid="style-experience-browse">
      <div class="flex flex-wrap items-center gap-2">
        <label for="style-card-select" class="font-semibold text-content-strong">选择文风卡</label>
        <select
          id="style-card-select"
          v-model="selectedId"
          class="min-h-10 min-w-0 flex-1 rounded-xl border border-line bg-surface px-2 text-xs text-content"
          data-testid="style-card-select"
        >
          <option
            v-for="card in orderedCards"
            :key="card.style_card_id"
            :value="card.style_card_id"
            data-testid="style-card-option"
          >
            {{ card.display_name }}（{{ statusShort(card) }}）
          </option>
        </select>
        <span
          v-if="selectedCard"
          class="rounded-full px-2 py-0.5 text-[11px]"
          :class="statusTone(selectedCard)"
          data-testid="style-card-status"
          :data-status="selectedCard.status"
        >
          {{ statusLabel(selectedCard) }}
        </span>
      </div>

      <div v-if="selectedCard" class="grid gap-1" data-testid="style-card-summary">
        <div class="flex flex-wrap items-center gap-x-2 gap-y-1">
          <h5 class="text-sm font-semibold text-content-strong" data-testid="style-card-display-name">
            {{ selectedCard.display_name }}
          </h5>
          <span
            class="rounded-full bg-surface-subtle px-2 py-0.5 text-[11px] text-content-secondary"
            data-testid="style-card-variant"
            :data-variant="selectedCard.variant_mapping.target_variant"
          >
            {{ compactVariantLabel(selectedCard) }}
          </span>
        </div>
        <p class="leading-5" data-testid="style-card-tagline">{{ selectedCard.tagline }}</p>
        <p
          class="rounded-lg border px-2 py-1.5 leading-5"
          :class="
            selectedCard.status === 'candidate'
              ? 'border-warning/40 bg-warning-soft text-warning-content'
              : 'border-line bg-surface text-content-secondary'
          "
          data-testid="style-card-hint"
        >
          {{
            selectedCard.status === 'candidate'
              ? STYLE_EXPERIENCE_BOUNDARY.candidateFriendlyNotice
              : STYLE_EXPERIENCE_BOUNDARY.activeFriendlyNotice
          }}
        </p>
      </div>

      <!-- 完整参数预览：默认折叠。 -->
      <details
        class="rounded-xl border border-line bg-surface"
        :open="paramsOpen"
        data-testid="style-params-details"
      >
        <summary
          class="flex min-h-10 cursor-pointer list-none items-center justify-between gap-2 px-3 py-2 font-semibold text-content-strong"
          data-testid="style-params-toggle"
          @click.prevent="paramsOpen = !paramsOpen"
        >
          <span>完整参数预览与适用范围（只读）</span>
          <span class="text-[11px] font-normal text-content-muted">
            {{ paramsOpen ? '收起' : '展开' }}
          </span>
        </summary>

        <div
          v-if="paramsOpen && selectedCard"
          class="grid gap-2 border-t border-line p-2"
          data-testid="style-card-detail"
        >
          <p class="leading-5">{{ selectedCard.description }}</p>

          <p
            v-if="selectedCard.status === 'candidate'"
            class="rounded-lg border border-warning/40 bg-warning-soft px-2 py-1.5 text-warning-content"
            data-testid="style-card-candidate-notice"
          >
            {{ STYLE_EXPERIENCE_BOUNDARY.candidateFriendlyNotice }}
          </p>
          <p
            v-else
            class="rounded-lg border border-line bg-surface px-2 py-1.5 text-content-secondary"
            data-testid="style-card-active-notice"
          >
            {{ STYLE_EXPERIENCE_BOUNDARY.activeFriendlyNotice }}
          </p>

          <div class="grid gap-2 sm:grid-cols-2">
            <div class="rounded-xl border border-line bg-surface-muted p-2">
              <p class="font-semibold text-content-strong">适用场景</p>
              <ul class="mt-1 list-disc pl-4 leading-5" data-testid="style-card-scenarios">
                <li v-for="item in selectedCard.applicable_scenarios" :key="item" data-testid="style-card-scenario">
                  {{ item }}
                </li>
              </ul>
            </div>
            <div class="rounded-xl border border-warning/30 bg-warning-soft/40 p-2">
              <p class="font-semibold text-warning-content">风险 / 不适用限制</p>
              <ul class="mt-1 list-disc pl-4 leading-5" data-testid="style-card-risks">
                <li v-for="item in selectedCard.non_applicable_scenarios" :key="item" data-testid="style-card-risk">
                  {{ item }}
                </li>
              </ul>
            </div>
          </div>

          <div class="rounded-xl border border-line bg-surface-muted p-2">
            <p class="font-semibold text-content-strong">安全边界（风格参数不可覆盖）</p>
            <ul class="mt-1 list-disc pl-4 leading-5" data-testid="style-card-safety">
              <li v-for="item in selectedCard.safety_boundaries" :key="item">{{ item }}</li>
            </ul>
          </div>

          <!-- 参数摘要：仅展示，不写回任何请求/批次状态；原始参数键保留在 data-param-key。 -->
          <div class="rounded-xl border border-line bg-surface-muted p-2" data-testid="style-param-summary">
            <p class="font-semibold text-content-strong">风格维度 / 参数摘要（只读）</p>
            <div class="mt-2 grid gap-2 md:grid-cols-2">
              <div
                v-for="group in paramGroups"
                :key="group.group"
                class="rounded-lg border border-line bg-surface p-2"
                data-testid="style-param-group"
                :data-group="group.group"
              >
                <p class="text-[11px] font-semibold text-content-secondary">{{ group.groupLabel }}</p>
                <dl class="mt-1 grid grid-cols-[minmax(0,1fr)_auto] gap-x-2 gap-y-1">
                  <template v-for="row in group.rows" :key="row.key">
                    <dt class="min-w-0 truncate text-content-muted" :title="row.key">{{ row.label }}</dt>
                    <dd
                      class="text-right font-medium text-content"
                      data-testid="style-param-row"
                      :data-param-key="row.key"
                    >
                      {{ row.value }}
                    </dd>
                  </template>
                </dl>
              </div>
            </div>
          </div>
        </div>
      </details>

      <!-- 版本/卡片对照：默认折叠。 -->
      <details
        class="rounded-xl border border-line bg-surface"
        :open="compareOpen"
        data-testid="style-compare-details"
      >
        <summary
          class="flex min-h-10 cursor-pointer list-none items-center justify-between gap-2 px-3 py-2 font-semibold text-content-strong"
          data-testid="style-compare-toggle"
          @click.prevent="compareOpen = !compareOpen"
        >
          <span>展开卡版本差异对照</span>
          <span class="text-[11px] font-normal text-content-muted">
            {{ compareOpen ? '收起' : '展开' }}
          </span>
        </summary>

        <div v-if="compareOpen" class="grid gap-2 border-t border-line p-2" data-testid="style-experience-compare">
          <p class="rounded-lg border border-line bg-surface-muted px-2 py-1.5 leading-5" data-testid="style-compare-notice">
            {{ STYLE_EXPERIENCE_BOUNDARY.compareNotice }}
          </p>

          <div class="grid gap-2 md:grid-cols-2">
            <div class="rounded-xl border border-line bg-surface-muted p-2">
              <label for="style-compare-base-select" class="font-semibold text-content-strong">基准卡 / 版本</label>
              <select
                id="style-compare-base-select"
                v-model="baseId"
                class="mt-1 min-h-10 w-full rounded-xl border border-line bg-surface px-2 text-xs"
                data-testid="style-compare-base-select"
              >
                <option v-for="card in orderedCards" :key="`base-${card.style_card_id}`" :value="card.style_card_id">
                  {{ card.display_name }}（{{ statusShort(card) }}）
                </option>
              </select>
              <select
                v-model="baseVersion"
                class="mt-1 min-h-9 w-full rounded-lg border border-line bg-surface px-2"
                data-testid="style-compare-base-version"
                :disabled="baseVersions.length <= 1"
              >
                <option v-for="version in baseVersions" :key="`base-v-${version.version}`" :value="version.version">
                  v{{ version.version }}（内置）
                </option>
              </select>
            </div>
            <div class="rounded-xl border border-line bg-surface-muted p-2">
              <label for="style-compare-other-select" class="font-semibold text-content-strong">对照卡 / 版本</label>
              <select
                id="style-compare-other-select"
                v-model="otherId"
                class="mt-1 min-h-10 w-full rounded-xl border border-line bg-surface px-2 text-xs"
                data-testid="style-compare-other-select"
              >
                <option v-for="card in orderedCards" :key="`other-${card.style_card_id}`" :value="card.style_card_id">
                  {{ card.display_name }}（{{ statusShort(card) }}）
                </option>
              </select>
              <select
                v-model="otherVersion"
                class="mt-1 min-h-9 w-full rounded-lg border border-line bg-surface px-2"
                data-testid="style-compare-other-version"
                :disabled="otherVersions.length <= 1"
              >
                <option v-for="version in otherVersions" :key="`other-v-${version.version}`" :value="version.version">
                  v{{ version.version }}（内置）
                </option>
              </select>
            </div>
          </div>

          <div v-if="comparison" class="mt-2">
            <div class="flex flex-wrap items-center gap-2">
              <p class="font-semibold text-content-strong" data-testid="style-compare-summary">
                {{ comparison.base.display_name }} v{{ comparison.baseVersion.version }}
                对照 {{ comparison.other.display_name }} v{{ comparison.otherVersion.version }}：
                {{ comparison.changedCount }} 项差异（其中参数 {{ comparison.parameterChangedCount }} 项）
              </p>
              <label class="ml-auto flex items-center gap-1 text-[11px] text-content-muted">
                <input v-model="onlyChanged" type="checkbox" data-testid="style-compare-only-changed" />
                仅看差异
              </label>
            </div>

            <div class="mt-2 overflow-hidden rounded-xl border border-line" data-testid="style-compare-diff">
              <div
                class="grid grid-cols-[minmax(0,1.1fr)_minmax(0,1fr)_minmax(0,1fr)] gap-2 border-b border-line bg-surface-subtle px-2 py-1.5 text-[11px] font-semibold text-content-secondary"
              >
                <span>维度</span>
                <span>{{ comparison.base.display_name }}</span>
                <span>{{ comparison.other.display_name }}</span>
              </div>
              <div
                v-for="row in visibleDiffRows"
                :key="`${row.kind}-${row.field}`"
                class="grid grid-cols-[minmax(0,1.1fr)_minmax(0,1fr)_minmax(0,1fr)] gap-2 border-b border-line px-2 py-1.5 last:border-b-0"
                :class="row.changed ? 'bg-warning-soft/40' : 'bg-surface'"
                data-testid="style-diff-row"
                :data-changed="row.changed"
                :data-kind="row.kind"
                :data-field="row.field"
              >
                <span class="min-w-0 break-words font-medium text-content">
                  {{ formatCompareLabel(row) }}
                </span>
                <span class="min-w-0 break-words text-content-secondary">
                  {{ formatCompareCell(row, row.baseValue) }}
                </span>
                <span class="min-w-0 break-words text-content-secondary">
                  {{ formatCompareCell(row, row.otherValue) }}
                </span>
              </div>
              <p v-if="!visibleDiffRows.length" class="px-2 py-3 text-center text-content-muted">
                两张卡的所选版本在当前对照维度上没有差异。
              </p>
            </div>

            <!-- 对照原始技术字段：默认收起，需要时查看 ID / 状态码 / variant。 -->
            <details
              class="mt-2 rounded-xl border border-line bg-surface-muted p-2 text-[11px] leading-5"
              data-testid="style-compare-tech"
            >
              <summary class="cursor-pointer font-semibold text-content-secondary">
                对照技术字段（原始 ID / 状态码 / variant）
              </summary>
              <template v-if="baseCard && otherCard">
                <p class="mt-1 break-all">
                  base：<code>{{ baseCard.style_card_id }}@{{ baseVersion }}</code>
                  status=<code>{{ baseCard.status }}</code>
                  variant=<code>{{ baseCard.variant_mapping.target_variant }}</code>
                </p>
                <p class="break-all">
                  other：<code>{{ otherCard.style_card_id }}@{{ otherVersion }}</code>
                  status=<code>{{ otherCard.status }}</code>
                  variant=<code>{{ otherCard.variant_mapping.target_variant }}</code>
                </p>
              </template>
            </details>
          </div>
        </div>
      </details>
    </div>

    <!-- 技术详情：P3b / quote_hash / 开关名 / 原始枚举 / 指纹等，默认折叠。 -->
    <details
      class="mt-2 rounded-xl border border-line bg-surface-muted"
      :open="techOpen"
      data-testid="style-experience-tech"
    >
      <summary
        class="flex min-h-10 cursor-pointer list-none items-center justify-between gap-2 px-3 py-2 font-semibold text-content-strong"
        data-testid="style-experience-tech-summary"
        @click.prevent="techOpen = !techOpen"
      >
        <span>技术详情（数据来源、内部字段与开关）</span>
        <span class="text-[11px] font-normal text-content-muted">{{ techOpen ? '收起' : '展开' }}</span>
      </summary>
      <div v-if="techOpen" class="grid gap-1 border-t border-line px-3 py-2 text-[11px] leading-5" data-testid="style-experience-tech-body">
        <p class="font-semibold text-content-strong">{{ STYLE_EXPERIENCE_BOUNDARY.title }}</p>
        <p class="break-all" data-testid="style-experience-tech-notice">
          {{ STYLE_EXPERIENCE_BOUNDARY.notice }}
        </p>
        <p
          v-if="selectedCard && selectedCard.status === 'candidate'"
          class="break-all rounded-lg border border-warning/40 bg-warning-soft px-2 py-1.5 text-warning-content"
          data-testid="style-card-tech-notice"
        >
          {{ STYLE_EXPERIENCE_BOUNDARY.candidateNotice }}
        </p>
        <p
          v-else-if="selectedCard"
          class="break-all rounded-lg border border-line bg-surface px-2 py-1.5"
          data-testid="style-card-tech-notice"
        >
          {{ STYLE_EXPERIENCE_BOUNDARY.activeNotice }}
        </p>
        <template v-if="selectedCard">
          <p class="break-all">
            style_card_id：<code>{{ selectedCard.style_card_id }}</code>；
            version：<code>{{ selectedCard.version }}</code>；
            status：<code>{{ selectedCard.status }}</code>；
            schema_version：<code>{{ selectedCard.schema_version }}</code>
          </p>
          <p class="break-all">
            target_variant：<code>{{ selectedCard.variant_mapping.target_variant }}</code>；
            current_api_supported：<code>{{ String(selectedCard.variant_mapping.current_api_supported) }}</code>；
            current_allowed_variants：<code>{{ selectedCard.variant_mapping.current_allowed_variants.join(', ') }}</code>
          </p>
          <p class="break-all">mapping_note：{{ selectedCard.variant_mapping.mapping_note }}</p>
          <p class="break-all">
            prompt_profile_version：<code>{{ selectedCard.prompt_profile.prompt_profile_version }}</code>
          </p>
          <p class="break-all">
            本地参数指纹（非服务端审计 digest，不进入批次）：
            <code data-testid="style-param-fingerprint">{{ paramFingerprint }}</code>
          </p>
          <label class="flex flex-wrap items-center gap-1">
            卡版本（内置，只读）
            <select
              v-model="selectedVersion"
              class="min-h-9 rounded-lg border border-line bg-surface px-2"
              data-testid="style-card-version-select"
              :disabled="selectedVersions.length <= 1"
            >
              <option v-for="version in selectedVersions" :key="version.version" :value="version.version">
                v{{ version.version }}（内置 · {{ version.status }}）
              </option>
            </select>
          </label>
        </template>
      </div>
    </details>
  </section>
</template>
