<template>
  <AppCard padding="md" data-testid="qa-section">
    <div class="flex flex-wrap items-start justify-between gap-2">
      <div>
        <p class="text-sm font-medium text-content">带引用的追问（本地模型）</p>
        <p class="text-xs text-content-muted mt-0.5">
          只把你勾选的脱敏证据对象发送到后端；服务端校验引用 ID，缺证据时显示未知
        </p>
      </div>
      <AppButton
        v-if="!panelOpen"
        variant="primary-soft"
        size="sm"
        data-testid="open-qa-panel"
        @click="openPanel"
      >
        打开追问
      </AppButton>
      <AppButton
        v-else
        variant="secondary"
        size="sm"
        data-testid="close-qa-panel"
        @click="panelOpen = false"
      >
        收起
      </AppButton>
    </div>

    <div v-if="panelOpen" class="mt-4 space-y-3" data-testid="qa-panel">
      <div
        class="rounded-control border px-3 py-2 text-xs flex items-start justify-between gap-2"
        :class="
          modelStatusTone === 'ok'
            ? 'border-success-content/30 bg-success-soft text-success-content'
            : modelStatusTone === 'loading'
              ? 'border-line bg-surface-subtle text-content-muted'
              : 'border-warning-content/30 bg-warning-soft text-warning-content'
        "
        data-testid="qa-model-status"
      >
        <span class="break-words">
          <template v-if="modelsLoading">正在读取本地模型目录…</template>
          <template v-else-if="modelsError">
            {{ modelsError }}（报告仍可查看；模型恢复后可重试）
          </template>
          <template v-else-if="modelsData && !modelsData.available">
            本地模型当前不可用：{{ modelsData.reason || 'no_local_model' }}（报告仍可查看，追问已暂停）
          </template>
          <template v-else-if="modelsData">
            仅允许本地模型，禁止外部降级；可选 {{ modelsData.models.length }} 个本地模型
          </template>
        </span>
        <AppButton
          v-if="!modelsLoading"
          variant="secondary"
          size="xs"
          data-testid="qa-refresh-models"
          @click="loadModels"
        >
          重试
        </AppButton>
      </div>

      <div v-if="modelsData?.models?.length" class="flex flex-wrap items-center gap-2 text-xs">
        <label class="text-content-muted" for="qa-model-select">本地模型</label>
        <select
          id="qa-model-select"
          v-model="selectedModelId"
          class="rounded-control border border-line bg-surface px-2 py-1 text-xs text-content-secondary"
          data-testid="qa-model-select"
        >
          <option v-for="model in modelsData.models" :key="model.id" :value="model.id">
            {{ model.display_name || model.id }}{{ model.is_default ? '（默认）' : '' }}
          </option>
        </select>
      </div>

      <div>
        <div class="flex flex-wrap items-center justify-between gap-2 mb-1">
          <p class="text-xs text-content-muted">
            选择用于回答的证据（{{ selectedIds.length }} / {{ evidenceOptions.length }} 项）
            <span v-if="evidenceOptionsTotal > MAX_EVIDENCE_SELECTION" data-testid="qa-options-limit">
              · 报告共 {{ evidenceOptionsTotal }} 条，每次最多选择 {{ MAX_EVIDENCE_SELECTION }} 条
            </span>
          </p>
          <div v-if="evidenceOptions.length" class="flex gap-1.5">
            <AppButton variant="secondary" size="xs" data-testid="qa-select-all" @click="selectAll">
              全选
            </AppButton>
            <AppButton variant="secondary" size="xs" data-testid="qa-clear-selection" @click="clearSelection">
              清空
            </AppButton>
          </div>
        </div>
        <p class="mb-1.5 text-[11px] text-content-muted break-words" data-testid="qa-selection-hint">
          已选 {{ selectedIds.length }} 条证据，仅随下一次提问发送所勾选的脱敏字段；查看或选中检查项不会自动加入发送范围。
          <span v-if="selectedIds.length" class="block break-all" data-testid="qa-selected-ids"
            >已选 ID：{{ selectedIds.join('、') }}</span
          >
        </p>
        <ul
          v-if="evidenceOptions.length"
          class="space-y-1 max-h-64 overflow-auto border border-line rounded-control p-1.5"
          data-testid="qa-evidence-list"
        >
          <li
            v-for="(option, index) in evidenceOptions"
            :key="option.id"
            class="text-xs flex items-start gap-2 rounded-control px-1 py-1"
          >
            <input
              :id="`qa-evidence-${index}`"
              v-model="selectedIds"
              type="checkbox"
              :value="option.id"
              :disabled="
                selectedIds.length >= MAX_EVIDENCE_SELECTION && !selectedIds.includes(option.id)
              "
              class="mt-1 w-4 h-4"
              :data-testid="`qa-evidence-checkbox-${index}`"
              @change="invalidatePendingAsk"
            />
            <label :for="`qa-evidence-${index}`" class="min-w-0 flex-1 cursor-pointer py-0.5">
              <span class="flex flex-wrap items-center gap-1.5">
                <AppBadge variant="info">{{ option.group }}</AppBadge>
                <span class="font-medium text-content-secondary break-all">{{ option.id }}</span>
                <span class="text-content-muted">{{ option.kind }}</span>
                <code
                  v-if="option.locator"
                  class="text-[11px] text-content-muted bg-surface-subtle px-1 py-0.5 rounded break-all"
                  >{{ option.locator }}</code
                >
              </span>
              <span class="block text-content-muted mt-0.5 break-words">{{ option.detail }}</span>
            </label>
            <AppButton
              variant="ghost"
              size="xs"
              class="shrink-0"
              :data-testid="`qa-view-evidence-${index}`"
              :aria-label="`定位证据 ${option.id}`"
              @click="emit('locate-evidence', { id: option.id, locator: option.locator })"
            >
              定位
            </AppButton>
          </li>
        </ul>
        <p v-else class="text-xs text-content-muted" data-testid="qa-no-evidence">
          报告未包含可引用证据对象；此时提问会返回“未知”，不会调用模型。
        </p>
      </div>

      <div class="space-y-2">
        <label class="text-xs text-content-muted block" for="qa-question-input">追问内容</label>
        <textarea
          id="qa-question-input"
          v-model="question"
          rows="2"
          maxlength="2000"
          placeholder="例如：源码默认值与历史记录冲突时，现在应如何回答？"
          class="w-full rounded-control border border-line bg-surface px-3 py-2 text-sm text-content resize-y"
          data-testid="qa-question"
          @keydown.ctrl.enter.prevent="submitQuestion"
        />
        <div class="flex flex-wrap items-center justify-between gap-2">
          <p class="text-[11px] text-content-muted">
            仅依据所选证据作答；引用不存在的证据 ID 会被服务端拒绝
          </p>
          <AppButton
            variant="primary"
            size="sm"
            :loading="asking"
            :disabled="asking || !question.trim()"
            data-testid="qa-ask"
            @click="submitQuestion"
          >
            提问
          </AppButton>
        </div>
      </div>

      <div
        v-if="errorMessage"
        role="alert"
        class="rounded-control border border-danger-content/30 bg-danger-soft px-3 py-2 text-xs text-danger-content break-words"
        data-testid="qa-error"
      >
        {{ errorMessage }}
      </div>

      <div v-if="turns.length" class="space-y-2" data-testid="qa-answers">
        <div
          v-for="(turn, index) in turns"
          :key="`${turn.turn_id}-${index}`"
          class="border border-line rounded-control p-3 text-xs space-y-1.5"
          data-testid="qa-answer"
        >
          <div class="flex flex-wrap items-center gap-1.5">
            <AppStatusBadge :status="turn.status" domain="check" />
            <span class="text-content-muted">第 {{ turn.sequence }} 轮</span>
            <span v-if="turn.model" class="text-content-muted"
              >模型 {{ turn.model.display_name || turn.model.id }}（本地）</span
            >
          </div>
          <p class="text-content-muted break-words">问：{{ turn.question }}</p>
          <p class="text-content whitespace-pre-wrap break-words" data-testid="qa-answer-text">
            {{ turn.answer }}
          </p>
          <div v-if="turn.citations.length" data-testid="qa-citations">
            <p class="text-content-muted mb-0.5">已核实引用：</p>
            <ul class="space-y-1">
              <li
                v-for="citation in turn.citations"
                :key="`${turn.turn_id}-${citation.id}-${citation.locator || ''}`"
                class="text-content-secondary break-all flex flex-wrap items-center gap-1.5"
              >
                <span class="min-w-0">
                  <span class="font-medium">{{ citation.id }}</span>
                  <span class="text-content-muted">（{{ citation.kind }}）</span>
                  <code
                    v-if="citation.locator"
                    class="text-[11px] bg-surface-subtle px-1 py-0.5 rounded"
                    >{{ citation.locator }}</code
                  >
                  <span v-if="citation.key !== undefined" class="text-content-muted">
                    · {{ citation.key }} = {{ citation.value ?? '（无值）' }}
                  </span>
                </span>
                <AppButton
                  variant="ghost"
                  size="xs"
                  class="shrink-0"
                  :data-testid="`qa-citation-locate-${citation.id}`"
                  :aria-label="`定位引用证据 ${citation.id}`"
                  @click="emit('locate-evidence', { id: citation.id, locator: citation.locator })"
                >
                  定位证据
                </AppButton>
              </li>
            </ul>
          </div>
          <p
            v-if="turn.rejected_ids.length"
            class="text-danger-content break-words"
            data-testid="qa-rejected"
          >
            已拒绝不存在的引用 ID：{{ turn.rejected_ids.join('、') }}
          </p>
          <p
            v-if="turn.missing_evidence_hint"
            class="text-warning-content break-words"
            data-testid="qa-missing-hint"
          >
            证据不足或引用无效，请核对已选证据或补充缺失证据后重试。
          </p>
          <p
            v-if="turn.trace_id"
            class="text-content-muted"
            data-testid="qa-trace-link"
          >
            链路追踪：
            <RouterLink
              :to="{ path: '/traces', query: { trace_id: turn.trace_id } }"
              class="text-primary-600 dark:text-primary-400 underline"
              >{{ turn.trace_id }}</RouterLink
            >
          </p>
        </div>
      </div>
    </div>
  </AppCard>
</template>

<script setup lang="ts">
/**
 * 项目交接页 · 带引用的追问面板（M2-04）。
 *
 * - 默认收起，用户点击「打开追问」后才读取本地模型目录；
 * - 只提交勾选的脱敏证据对象（payload 已白名单清洗），不发送整份报告；
 * - 模型不可用时仅提示，不影响报告本身展示；
 * - 所有回答与引用按纯文本插值，不使用 v-html 或外链自动加载。
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { AppBadge, AppButton, AppCard, AppStatusBadge } from '@/components/ui'
import {
  askProjectQaQuestion,
  createProjectQaConversation,
  fetchProjectQaModels,
  parseProjectQaError,
  type ProjectQaAnswer,
  type ProjectQaModelsResponse,
} from '@/queries/projectQa'
import {
  MAX_EVIDENCE_SELECTION,
  type SelectableEvidenceOption,
} from '@/utils/projectReport'

interface QaTurn extends ProjectQaAnswer {
  question: string
}

const props = withDefaults(
  defineProps<{
    projectId: string
    snapshotId: string
    reportId: string
    evidenceOptions: SelectableEvidenceOption[]
    evidenceOptionsTotal: number
    accountKey?: string
  }>(),
  { accountKey: '' }
)

const emit = defineEmits<{
  (e: 'locate-evidence', payload: { id: string; locator?: string }): void
}>()

const panelOpen = ref(false)
const modelsLoading = ref(false)
const modelsError = ref('')
const modelsData = ref<ProjectQaModelsResponse | null>(null)
const selectedModelId = ref('')
const selectedIds = ref<string[]>([])
const question = ref('')
const asking = ref(false)
const errorMessage = ref('')
const turns = ref<QaTurn[]>([])
const conversationId = ref<string | null>(null)
const conversationSelectionKey = ref('')

// 会话代次：报告/模型/账号/证据集合变化时递增；迟到响应代次不匹配即丢弃
let sessionGeneration = 0
// 模型目录代次：账号切换或重新加载时递增
let modelsGeneration = 0
let unmounted = false

const modelStatusTone = computed(() => {
  if (modelsLoading.value) return 'loading'
  if (modelsError.value) return 'error'
  if (!modelsData.value || !modelsData.value.available) return 'error'
  return 'ok'
})

function resetConversation(): void {
  sessionGeneration += 1
  asking.value = false
  conversationId.value = null
  conversationSelectionKey.value = ''
  turns.value = []
  errorMessage.value = ''
}

/** 证据勾选变化会让下一次提问进入新会话；同时丢弃旧会话仍在途的响应。 */
function invalidatePendingAsk(): void {
  sessionGeneration += 1
  asking.value = false
}

function resetSelectionToAllOptions(): void {
  selectedIds.value = props.evidenceOptions
    .slice(0, MAX_EVIDENCE_SELECTION)
    .map((item) => item.id)
}

function buildConversationKey(): string {
  return JSON.stringify({
    project_id: props.projectId,
    snapshot_id: props.snapshotId,
    report_id: props.reportId,
    account_id: props.accountKey,
    model_id: selectedModelId.value,
    evidence_ids: [...selectedIds.value].sort(),
  })
}

// 报告切换或证据选项变化时，重置勾选（最多选上限数量），避免沿用旧报告的选择
watch(
  () => props.evidenceOptions.map((item) => item.id).join('|'),
  () => {
    resetSelectionToAllOptions()
    resetConversation()
  },
  { immediate: true }
)

// 报告上下文变化也属于新会话：清空旧问题、回答与过期请求
watch(
  () => [props.projectId, props.snapshotId, props.reportId].join('|'),
  () => {
    question.value = ''
    resetSelectionToAllOptions()
    resetConversation()
  }
)

// 账号切换：清空关联选择、回答、模型目录与在途响应
watch(
  () => props.accountKey,
  () => {
    modelsGeneration += 1
    modelsData.value = null
    modelsError.value = ''
    modelsLoading.value = false
    selectedModelId.value = ''
    question.value = ''
    resetSelectionToAllOptions()
    resetConversation()
    if (panelOpen.value) void loadModels()
  }
)

// 模型切换必须新建会话，后端会话冻结了创建时选择的模型
watch(selectedModelId, () => {
  resetConversation()
})

function selectAll(): void {
  selectedIds.value = props.evidenceOptions
    .slice(0, MAX_EVIDENCE_SELECTION)
    .map((item) => item.id)
  invalidatePendingAsk()
}

function clearSelection(): void {
  selectedIds.value = []
  invalidatePendingAsk()
}

function openPanel(): void {
  panelOpen.value = true
  if (!modelsData.value && !modelsLoading.value) void loadModels()
}

async function loadModels(): Promise<void> {
  const token = ++modelsGeneration
  modelsLoading.value = true
  modelsError.value = ''
  try {
    const data = await fetchProjectQaModels()
    if (token !== modelsGeneration || unmounted) return
    modelsData.value = data
    const firstModel = data.models[0]
    if (data.available && data.models.length && firstModel) {
      const preferred = data.default_model_id || firstModel.id
      selectedModelId.value = data.models.some((item) => item.id === preferred)
        ? preferred
        : firstModel.id
    } else {
      selectedModelId.value = ''
    }
  } catch (error) {
    if (token !== modelsGeneration || unmounted) return
    modelsData.value = null
    modelsError.value = parseProjectQaError(error).message
  } finally {
    if (token === modelsGeneration) modelsLoading.value = false
  }
}

async function submitQuestion(): Promise<void> {
  const text = question.value.trim()
  if (!text || asking.value) return
  errorMessage.value = ''
  asking.value = true
  const generation = sessionGeneration
  const evidencePayload = props.evidenceOptions
    .filter((option) => selectedIds.value.includes(option.id))
    .map((option) => option.payload)
  const selectionKey = buildConversationKey()
  try {
    let conversation = conversationId.value
    if (!conversation || conversationSelectionKey.value !== selectionKey) {
      const created = await createProjectQaConversation({
        project_id: props.projectId,
        snapshot_id: props.snapshotId,
        report_id: props.reportId || undefined,
        model_id: selectedModelId.value || undefined,
        evidence: evidencePayload,
      })
      // 报告/模型/账号/勾选已变化：丢弃旧会话的迟到创建响应
      if (generation !== sessionGeneration || unmounted) return
      conversation = created.conversation_id
      conversationId.value = conversation
      conversationSelectionKey.value = selectionKey
      turns.value = []
    }
    const answer = await askProjectQaQuestion(conversation, { question: text })
    if (generation !== sessionGeneration || unmounted) return
    turns.value.push({ ...answer, question: text })
    question.value = ''
  } catch (error) {
    if (generation !== sessionGeneration || unmounted) return
    const parsed = parseProjectQaError(error)
    errorMessage.value = parsed.message
  } finally {
    if (generation === sessionGeneration) asking.value = false
  }
}

onBeforeUnmount(() => {
  unmounted = true
  sessionGeneration += 1
  modelsGeneration += 1
})

// 供测试/调试读取当前模型（不参与渲染）
defineExpose({ selectedModelId, selectedIds })
</script>
