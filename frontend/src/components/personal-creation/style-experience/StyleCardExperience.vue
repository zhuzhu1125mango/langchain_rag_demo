<script setup lang="ts">
/**
 * P3c-B 文风卡离线体验（选择 / 参数预览 / 版本对照）。
 *
 * 边界（与 PR 描述一致）：
 * - 纯本地静态数据 + 只读 provider 接缝，不调用模型、不访问网络、不读写 store/query；
 * - 不 emit 任何采纳/保存/生成事件，不修改 WritingGenerationPanel 的请求载荷与批次状态；
 * - 风格参数仅在本组件内预览，不进入 citation/provenance/quote_hash/review；
 * - 版本对照是“卡定义/参数版本”对照，不伪造模型生成正文，真实双版本契约在面板下方保留。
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
  type StyleCardVersionRef,
  type StyleExperienceMode
} from './styleCardExperience'

defineOptions({ name: 'StyleCardExperience' })

const props = withDefaults(defineProps<{ provider?: StyleCardProvider }>(), {
  provider: undefined
})

const provider: StyleCardProvider = props.provider ?? createOfflineStyleProvider()

const cards = ref<StyleCardDefinition[]>(listStyleCards())
const loadError = ref(false)
const mode = ref<StyleExperienceMode>('browse')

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

const visibleDiffRows = computed(() => {
  if (!comparison.value) return []
  return onlyChanged.value
    ? comparison.value.rows.filter((row) => row.changed)
    : comparison.value.rows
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
  return card.status === 'active' ? '正式卡 · 当前 API 已映射' : '候选卡 · 仅离线预览'
}

function statusTone(card: StyleCardDefinition): string {
  return card.status === 'active'
    ? 'bg-success-soft text-success-content'
    : 'bg-warning-soft text-warning-content'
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
        {{ STYLE_EXPERIENCE_BOUNDARY.title }}
      </h4>
      <span
        class="rounded-full bg-info-soft px-2 py-0.5 text-[11px] text-primary-700"
        data-testid="style-experience-badge"
      >
        {{ STYLE_EXPERIENCE_BOUNDARY.offlineBadge }}
      </span>
      <span class="text-[11px] text-content-muted">P3b 内置数据 · 只读镜像 · 不进入生成请求</span>
    </div>

    <p
      class="mt-2 rounded-xl border border-line bg-surface px-3 py-2 leading-5"
      data-testid="style-experience-boundary"
    >
      {{ STYLE_EXPERIENCE_BOUNDARY.notice }}
    </p>
    <p v-if="loadError" class="mt-1 text-[11px] text-warning-content" data-testid="style-experience-load-error">
      离线数据加载异常，已使用内置镜像继续展示；不会发起网络请求。
    </p>

    <div class="mt-2 flex flex-wrap gap-2" role="group" aria-label="文风卡体验视图切换">
      <button
        type="button"
        class="min-h-9 rounded-xl border px-3 text-xs font-semibold"
        :class="mode === 'browse' ? 'border-primary-500 bg-primary-500 text-white' : 'border-line bg-surface text-content hover:bg-surface-hover'"
        data-testid="style-experience-mode-browse"
        :aria-pressed="mode === 'browse'"
        @click="mode = 'browse'"
      >
        卡片选择与参数预览
      </button>
      <button
        type="button"
        class="min-h-9 rounded-xl border px-3 text-xs font-semibold"
        :class="mode === 'compare' ? 'border-primary-500 bg-primary-500 text-white' : 'border-line bg-surface text-content hover:bg-surface-hover'"
        data-testid="style-experience-mode-compare"
        :aria-pressed="mode === 'compare'"
        @click="mode = 'compare'"
      >
        卡版本对照
      </button>
    </div>

    <!-- 模式一：选卡 + 中文说明 + 参数摘要 -->
    <div v-if="mode === 'browse'" class="mt-3" data-testid="style-experience-browse">
      <div class="flex flex-wrap items-center gap-2">
        <label for="style-card-select" class="font-semibold text-content-strong">选择文风卡</label>
        <select
          id="style-card-select"
          v-model="selectedId"
          class="min-h-10 min-w-56 flex-1 rounded-xl border border-line bg-surface px-2 text-xs text-content"
          data-testid="style-card-select"
        >
          <option
            v-for="card in orderedCards"
            :key="card.style_card_id"
            :value="card.style_card_id"
            data-testid="style-card-option"
          >
            {{ card.display_name }}（{{ card.style_card_id }} v{{ card.version }} · {{ card.status }}）
          </option>
        </select>
        <label class="flex items-center gap-1 text-[11px] text-content-muted">
          卡版本
          <select
            v-model="selectedVersion"
            class="min-h-9 rounded-lg border border-line bg-surface px-2"
            data-testid="style-card-version-select"
            :disabled="selectedVersions.length <= 1"
          >
            <option v-for="version in selectedVersions" :key="version.version" :value="version.version">
              v{{ version.version }}（内置）
            </option>
          </select>
        </label>
      </div>

      <div v-if="selectedCard" class="mt-2 grid gap-2" data-testid="style-card-detail">
        <div class="flex flex-wrap items-center gap-2">
          <h5 class="text-sm font-semibold text-content-strong" data-testid="style-card-display-name">
            {{ selectedCard.display_name }}
            <span class="ml-1 text-[11px] font-normal text-content-muted">
              {{ selectedCard.style_card_id }} · v{{ selectedCard.version }}
            </span>
          </h5>
          <span
            class="rounded-full px-2 py-0.5 text-[11px]"
            :class="statusTone(selectedCard)"
            data-testid="style-card-status"
            :data-status="selectedCard.status"
          >
            {{ statusLabel(selectedCard) }}
          </span>
          <span
            class="rounded-full bg-surface-subtle px-2 py-0.5 text-[11px] text-content-secondary"
            data-testid="style-card-variant"
          >
            目标 variant：{{ selectedCard.variant_mapping.target_variant }} ·
            {{ selectedCard.variant_mapping.current_api_supported ? '当前 API 已映射' : '当前 API 不支持' }}
          </span>
        </div>
        <p class="leading-5" data-testid="style-card-tagline">{{ selectedCard.tagline }}</p>
        <p class="leading-5">{{ selectedCard.description }}</p>

        <p
          v-if="selectedCard.status === 'candidate'"
          class="rounded-lg border border-warning/40 bg-warning-soft px-2 py-1.5 text-warning-content"
          data-testid="style-card-candidate-notice"
        >
          {{ STYLE_EXPERIENCE_BOUNDARY.candidateNotice }}
        </p>
        <p
          v-else
          class="rounded-lg border border-line bg-surface px-2 py-1.5 text-content-secondary"
          data-testid="style-card-active-notice"
        >
          {{ STYLE_EXPERIENCE_BOUNDARY.activeNotice }}
        </p>

        <div class="grid gap-2 sm:grid-cols-2">
          <div class="rounded-xl border border-line bg-surface p-2">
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

        <div class="rounded-xl border border-line bg-surface p-2">
          <p class="font-semibold text-content-strong">安全边界（风格参数不可覆盖）</p>
          <ul class="mt-1 list-disc pl-4 leading-5" data-testid="style-card-safety">
            <li v-for="item in selectedCard.safety_boundaries" :key="item">{{ item }}</li>
          </ul>
        </div>

        <!-- 参数摘要：仅展示，不写回任何请求/批次状态 -->
        <div class="rounded-xl border border-line bg-surface p-2" data-testid="style-param-summary">
          <div class="flex flex-wrap items-center gap-2">
            <p class="font-semibold text-content-strong">风格维度 / 参数摘要（只读）</p>
            <span class="text-[11px] text-content-muted">
              提示词配置 {{ selectedCard.prompt_profile.prompt_profile_version }} ·
              本地预览指纹
              <code class="ml-1" data-testid="style-param-fingerprint">{{ paramFingerprint }}</code>
              （非服务端审计 digest，不进入批次）
            </span>
          </div>
          <div class="mt-2 grid gap-2 md:grid-cols-2">
            <div
              v-for="group in paramGroups"
              :key="group.group"
              class="rounded-lg border border-line bg-surface-muted p-2"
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
    </div>

    <!-- 模式二：两卡 / 版本对照 -->
    <div v-else class="mt-3" data-testid="style-experience-compare">
      <p class="rounded-lg border border-line bg-surface px-2 py-1.5 leading-5" data-testid="style-compare-notice">
        {{ STYLE_EXPERIENCE_BOUNDARY.compareNotice }}
      </p>

      <div class="mt-2 grid gap-2 md:grid-cols-2">
        <div class="rounded-xl border border-line bg-surface p-2">
          <label for="style-compare-base-select" class="font-semibold text-content-strong">基准卡 / 版本</label>
          <select
            id="style-compare-base-select"
            v-model="baseId"
            class="mt-1 min-h-10 w-full rounded-xl border border-line bg-surface px-2 text-xs"
            data-testid="style-compare-base-select"
          >
            <option v-for="card in orderedCards" :key="`base-${card.style_card_id}`" :value="card.style_card_id">
              {{ card.display_name }}（{{ card.style_card_id }}）
            </option>
          </select>
          <select
            v-model="baseVersion"
            class="mt-1 min-h-9 w-full rounded-lg border border-line bg-surface px-2"
            data-testid="style-compare-base-version"
            :disabled="baseVersions.length <= 1"
          >
            <option v-for="version in baseVersions" :key="`base-v-${version.version}`" :value="version.version">
              v{{ version.version }}（内置 · {{ version.status }}）
            </option>
          </select>
        </div>
        <div class="rounded-xl border border-line bg-surface p-2">
          <label for="style-compare-other-select" class="font-semibold text-content-strong">对照卡 / 版本</label>
          <select
            id="style-compare-other-select"
            v-model="otherId"
            class="mt-1 min-h-10 w-full rounded-xl border border-line bg-surface px-2 text-xs"
            data-testid="style-compare-other-select"
          >
            <option v-for="card in orderedCards" :key="`other-${card.style_card_id}`" :value="card.style_card_id">
              {{ card.display_name }}（{{ card.style_card_id }}）
            </option>
          </select>
          <select
            v-model="otherVersion"
            class="mt-1 min-h-9 w-full rounded-lg border border-line bg-surface px-2"
            data-testid="style-compare-other-version"
            :disabled="otherVersions.length <= 1"
          >
            <option v-for="version in otherVersions" :key="`other-v-${version.version}`" :value="version.version">
              v{{ version.version }}（内置 · {{ version.status }}）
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
          >
            <span class="min-w-0 break-words font-medium text-content">
              {{ row.label }}
              <code class="ml-1 text-[10px] text-content-muted">{{ row.field }}</code>
            </span>
            <span class="min-w-0 break-words text-content-secondary">{{ row.baseValue }}</span>
            <span class="min-w-0 break-words text-content-secondary">{{ row.otherValue }}</span>
          </div>
          <p v-if="!visibleDiffRows.length" class="px-2 py-3 text-center text-content-muted">
            两张卡的所选版本在当前对照维度上没有差异。
          </p>
        </div>
      </div>
    </div>
  </section>
</template>
