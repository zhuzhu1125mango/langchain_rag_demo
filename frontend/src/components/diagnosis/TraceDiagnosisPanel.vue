<script setup lang="ts">
/**
 * VIS-7B 失败定位面板。
 *
 * 只消费后端 POST /api/traces/{trace_id}/diagnosis：
 * - 前端不复制归因逻辑，结论/首次缺失/阶段排名/窗口/版本绑定全部来自响应；
 * - unknown、partial、多调用歧义、HTTP 409 与历史无证据记录均有明确展示；
 * - 窗口模拟只读后端 target_rank/rerank_window 展示假设资格，不写回配置或 Trace。
 */
import { computed, ref, watch } from 'vue'
import { AppBadge, AppButton } from '@/components/ui'
import {
  requestTraceDiagnosis,
  type DiagnosisConflictDetail,
  type DiagnosisResult,
  type RetrievalDescriptor,
  type TraceDiagnosisRequest,
  type TraceDiagnosisResponse,
} from '@/queries/diagnosis'
import {
  AuthScopeChangedError,
  authGeneration,
  authScope,
  captureAuthScope,
  ensureAuthScope,
} from '@/utils/authScope'
import type { EvidenceCallView } from '@/utils/traceEvidence'
import {
  NOT_RECORDED,
  buildConclusionView,
  buildEliminationView,
  buildEvidenceCompletenessView,
  buildFocusSummary,
  buildProvenanceView,
  buildRetrievalIdentityView,
  buildStageFlowRows,
  buildTargetView,
  compactIdentity,
  responseModeView,
  simulateRerankWindow,
} from '@/utils/diagnosisView'

const props = defineProps<{
  traceId: string
  calls: EvidenceCallView[]
  activeCallKey?: string | null
  hasEvidence: boolean
}>()

const emit = defineEmits<{
  (
    e: 'focus-stage',
    payload: { retrievalId?: string | null; callId?: string | null; stageKey: string }
  ): void
}>()

interface TargetOption {
  key: string
  candidateId: string
  label: string
  documentId: string
  chunkIndex: string
  stageLabel: string
  rankText: string
  callLabel: string
}

const selectedCallKey = ref<'auto' | string>('auto')
const selectedTargetKey = ref('')
const targetMode = ref<'candidate' | 'manual'>('candidate')
const manualModeExplicit = ref(false)
const versionInput = ref('')
const manualDocumentId = ref('')
const manualChunkIndex = ref('')
const manualChunkKey = ref('')
const manualFact = ref('')
const formError = ref('')
const loading = ref(false)
const response = ref<TraceDiagnosisResponse | null>(null)
const conflict = ref<DiagnosisConflictDetail | null>(null)
const errorMessage = ref('')
const simulatedWindowText = ref('')
const lastInvalidationReason = ref('')
let requestSequence = 0

const targetOptions = computed<TargetOption[]>(() => {
  const calls =
    selectedCallKey.value === 'auto'
      ? props.calls
      : props.calls.filter((call) => call.key === selectedCallKey.value)
  const seen = new Set<string>()
  const options: TargetOption[] = []
  for (const call of calls) {
    for (const stage of call.stages) {
      for (const candidate of stage.candidates) {
        if (!candidate.candidateId || candidate.candidateIdMissing) continue
        if (seen.has(candidate.candidateId)) continue
        seen.add(candidate.candidateId)
        const stageLabel = stage.nameLabel || stage.nameCode || NOT_RECORDED
        const rankText = candidate.rankMissing || candidate.rank === NOT_RECORDED
          ? '排名未记录'
          : `排名第 ${candidate.rank}`
        const callLabel = call.retrievalIdText || call.retrievalId || NOT_RECORDED
        options.push({
          key: candidate.candidateId,
          candidateId: candidate.candidateId,
          label: `${candidate.shortIdentity || candidate.candidateId} · ${callLabel} / ${stageLabel} ${rankText}`,
          documentId: candidate.documentId,
          chunkIndex: candidate.chunkIndexText,
          stageLabel,
          rankText,
          callLabel,
        })
      }
    }
  }
  return options
})

const conclusionView = computed(() =>
  response.value ? buildConclusionView(response.value.diagnosis) : null
)
const stageRows = computed(() => (response.value ? buildStageFlowRows(response.value.diagnosis) : []))
const eliminationView = computed(() =>
  response.value ? buildEliminationView(response.value.diagnosis) : null
)
const focusSummary = computed(() =>
  response.value ? buildFocusSummary(response.value.diagnosis) : null
)
const targetView = computed(() => (response.value ? buildTargetView(response.value.diagnosis) : null))
const retrievalIdentityView = computed(() =>
  response.value ? buildRetrievalIdentityView(response.value.diagnosis) : null
)
const provenanceView = computed(() => buildProvenanceView(response.value?.provenance))
const completenessView = computed(() =>
  response.value ? buildEvidenceCompletenessView(response.value.diagnosis) : null
)
const modeView = computed(() => (response.value ? responseModeView(response.value) : null))
const availableRetrievals = computed<RetrievalDescriptor[]>(() => {
  const list = response.value?.diagnosis.available_retrievals
  return Array.isArray(list) ? list : []
})
function inputText(value: unknown): string {
  return value === null || value === undefined ? '' : String(value).trim()
}

const parsedSimulatedWindow = computed<number | null>(() => {
  const text = inputText(simulatedWindowText.value)
  if (!text) return null
  const parsed = Number(text)
  return Number.isFinite(parsed) ? parsed : null
})
const simulation = computed(() =>
  response.value ? simulateRerankWindow(response.value.diagnosis, parsedSimulatedWindow.value) : null
)

function descriptorLabel(item: RetrievalDescriptor): string {
  const parts: string[] = []
  if (item.retrieval_id) parts.push(`retrieval_id=${item.retrieval_id}`)
  if (item.path) parts.push(`path=${item.path}`)
  if (item.call_id) parts.push(`call_id=${item.call_id}`)
  if (!parts.length) parts.push('未登记调用')
  return parts.join(' · ')
}

/** 完整诊断身份：Trace + 调用 + 目标模式/目标 + 历史版本；任一项变化都立即失效旧结果/在途请求/模拟。 */
const diagnosisIdentityKey = computed(() =>
  JSON.stringify({
    traceId: props.traceId,
    callKey: selectedCallKey.value,
    targetMode: targetMode.value,
    targetKey: targetMode.value === 'candidate' ? selectedTargetKey.value : '',
    documentId: targetMode.value === 'manual' ? inputText(manualDocumentId.value) : '',
    chunkIndex: targetMode.value === 'manual' ? inputText(manualChunkIndex.value) : '',
    chunkKey: targetMode.value === 'manual' ? inputText(manualChunkKey.value) : '',
    fact: targetMode.value === 'manual' ? inputText(manualFact.value) : '',
    version: inputText(versionInput.value)
  })
)

function clearDiagnosisState(reason: string): void {
  requestSequence += 1
  loading.value = false
  response.value = null
  conflict.value = null
  errorMessage.value = ''
  formError.value = ''
  simulatedWindowText.value = ''
  lastInvalidationReason.value = reason
}

function resetForTrace(): void {
  requestSequence += 1
  selectedCallKey.value = 'auto'
  selectedTargetKey.value = ''
  targetMode.value = 'candidate'
  manualModeExplicit.value = false
  versionInput.value = ''
  manualDocumentId.value = ''
  manualChunkIndex.value = ''
  manualChunkKey.value = ''
  manualFact.value = ''
  formError.value = ''
  loading.value = false
  response.value = null
  conflict.value = null
  errorMessage.value = ''
  simulatedWindowText.value = ''
  lastInvalidationReason.value = ''
}

watch(() => props.traceId, resetForTrace)

watch(
  () => props.calls,
  (calls) => {
    if (selectedCallKey.value !== 'auto' && !calls.some((call) => call.key === selectedCallKey.value)) {
      selectedCallKey.value = 'auto'
    }
  }
)

watch(
  targetOptions,
  (options) => {
    if (!options.length) {
      targetMode.value = 'manual'
      selectedTargetKey.value = ''
      return
    }
    if (!options.some((option) => option.key === selectedTargetKey.value)) {
      selectedTargetKey.value = options[0]?.key ?? ''
    }
    if (targetMode.value === 'manual' && !manualModeExplicit.value) {
      targetMode.value = 'candidate'
    }
  },
  { immediate: true }
)

watch(targetMode, (mode) => {
  manualModeExplicit.value = mode === 'manual'
})

watch([manualDocumentId, manualChunkIndex, manualChunkKey], ([documentId, chunkIndex, chunkKey]) => {
  if (inputText(documentId) || inputText(chunkIndex) || inputText(chunkKey)) {
    manualModeExplicit.value = true
    targetMode.value = 'manual'
  }
})

watch(diagnosisIdentityKey, (next, previous) => {
  if (next === previous) return
  if (loading.value || response.value || conflict.value || errorMessage.value || formError.value) {
    clearDiagnosisState('identity-changed')
  }
})

// 跨账号：作用域/代次变化立即失效当前诊断结果与模拟状态，避免旧账号内容残留。
watch([authScope, authGeneration], () => {
  if (loading.value || response.value || conflict.value || errorMessage.value || formError.value) {
    clearDiagnosisState('auth-scope-changed')
  }
})

watch(response, (value) => {
  const detail = value?.diagnosis.detail
  const detailRecord =
    detail && typeof detail === 'object' && !Array.isArray(detail)
      ? (detail as Record<string, unknown>)
      : null
  const windowValue = detailRecord?.rerank_window
  simulatedWindowText.value =
    typeof windowValue === 'number' && Number.isFinite(windowValue) ? String(windowValue) : ''
})

function buildRequest(): TraceDiagnosisRequest {
  const request: TraceDiagnosisRequest = {}
  if (selectedCallKey.value !== 'auto') {
    const call = props.calls.find((item) => item.key === selectedCallKey.value)
    if (call) {
      if (call.retrievalId) request.retrieval_id = call.retrievalId
      else if (call.callId) request.call_id = call.callId
      else if (call.pathCode && call.pathCode !== 'request_level' && call.pathCode !== 'unregistered') {
        request.path = call.pathCode
      }
    }
  }
  const target =
    targetMode.value === 'candidate'
      ? targetOptions.value.find((option) => option.key === selectedTargetKey.value)
      : undefined
  if (target) {
    if (target.documentId && target.documentId !== NOT_RECORDED) {
      request.document_id = target.documentId
      if (/^\d+$/.test(target.chunkIndex)) {
        request.chunk_index = Number(target.chunkIndex)
      } else {
        request.chunk_key = target.candidateId
      }
    } else {
      request.chunk_key = target.candidateId
    }
  } else {
    const documentId = inputText(manualDocumentId.value)
    const chunkKey = inputText(manualChunkKey.value)
    const chunkIndex = inputText(manualChunkIndex.value)
    if (documentId) request.document_id = documentId
    if (/^\d+$/.test(chunkIndex)) request.chunk_index = Number(chunkIndex)
    if (chunkKey) request.chunk_key = chunkKey
  }
  const fact = inputText(manualFact.value)
  if (fact) request.fact = fact
  const version = inputText(versionInput.value)
  if (/^\d+$/.test(version) && Number(version) >= 1) {
    request.document_version = Number(version)
  }
  return request
}

function hasTarget(request: TraceDiagnosisRequest): boolean {
  return Boolean(request.document_id || request.chunk_key || request.chunk_index !== undefined)
}

function extractConflict(data: unknown): DiagnosisConflictDetail | null {
  if (!data || typeof data !== 'object') return null
  const wrapped = (data as { detail?: unknown }).detail
  const candidate = wrapped && typeof wrapped === 'object' ? wrapped : data
  if (
    candidate &&
    typeof candidate === 'object' &&
    typeof (candidate as { code?: unknown }).code === 'string'
  ) {
    return candidate as DiagnosisConflictDetail
  }
  return null
}

async function runDiagnosis(): Promise<void> {
  const request = buildRequest()
  if (!hasTarget(request)) {
    formError.value = '请选择检索目标，或填写 document_id / chunk_key / chunk_index 后再诊断。'
    return
  }
  formError.value = ''
  const identityAtStart = diagnosisIdentityKey.value
  const sequence = ++requestSequence
  const traceAtStart = props.traceId
  const snapshot = captureAuthScope()
  loading.value = true
  response.value = null
  conflict.value = null
  errorMessage.value = ''
  simulatedWindowText.value = ''
  lastInvalidationReason.value = ''
  const isStale = () =>
    sequence !== requestSequence ||
    props.traceId !== traceAtStart ||
    diagnosisIdentityKey.value !== identityAtStart
  try {
    const result = await requestTraceDiagnosis(traceAtStart, request)
    if (isStale()) return
    ensureAuthScope(snapshot)
    if (result.trace_id && result.trace_id !== traceAtStart) {
      errorMessage.value = '服务端返回的 trace_id 与当前请求不一致，已丢弃结果。'
      return
    }
    response.value = result
  } catch (error) {
    if (isStale()) return
    if (error instanceof AuthScopeChangedError) return
    const status = (error as { response?: { status?: number; data?: unknown } })?.response?.status
    const data = (error as { response?: { data?: unknown } })?.response?.data
    if (status === 409) {
      const detail = extractConflict(data)
      if (detail) {
        conflict.value = detail
        return
      }
    }
    errorMessage.value = status
      ? `诊断请求失败（HTTP ${status}），未展示任何本地推断结果。`
      : '诊断请求失败：网络或服务不可用，未展示任何本地推断结果。'
  } finally {
    if (sequence === requestSequence) loading.value = false
  }
}

function selectAvailableRetrieval(item: RetrievalDescriptor): void {
  const match = props.calls.find(
    (call) =>
      (item.retrieval_id && call.retrievalId === String(item.retrieval_id)) ||
      (item.call_id && call.callId === String(item.call_id)) ||
      (item.path && call.pathCode === String(item.path))
  )
  if (match) {
    selectedCallKey.value = match.key
    formError.value = ''
    return
  }
  formError.value = '该调用未出现在当前请求证据中，无法在界面选择。'
}

function focusStage(row: { stageKey: string }): void {
  const diagnosis: DiagnosisResult | undefined = response.value?.diagnosis
  const retrieval = diagnosis?.retrieval
  emit('focus-stage', {
    retrievalId: typeof retrieval?.retrieval_id === 'string' ? retrieval.retrieval_id : null,
    callId: typeof retrieval?.call_id === 'string' ? retrieval.call_id : null,
    stageKey: row.stageKey,
  })
}

function conclusionTone(conclusion: string | undefined, evidenceStatus: string | undefined): string {
  if (conclusion === 'unknown' || evidenceStatus === 'insufficient') {
    return 'border-warning-content/40 bg-warning-soft text-warning-content'
  }
  if (evidenceStatus === 'partial') {
    return 'border-warning-content/30 bg-warning-soft/60 text-content'
  }
  if (conclusion === 'first_missing') {
    return 'border-danger-content/30 bg-danger-soft/60 text-content'
  }
  return 'border-success-content/30 bg-success-soft/50 text-content'
}
</script>

<template>
  <section
    data-testid="diagnosis-panel"
    aria-labelledby="diagnosis-heading"
    :data-invalidation-reason="lastInvalidationReason || 'none'"
    class="rounded-card border border-line bg-surface p-4 space-y-3 min-w-0"
  >
    <div class="flex flex-wrap items-center gap-2">
      <h2 id="diagnosis-heading" class="text-base font-semibold text-content">失败定位</h2>
      <AppBadge size="sm" variant="info" data-testid="diagnosis-backend-source">
        {{ modeView?.backendLabel || '后端只读诊断' }}
      </AppBadge>
      <AppBadge
        v-if="modeView"
        size="sm"
        :variant="modeView.isSimulation ? 'warning' : 'neutral'"
        data-testid="diagnosis-source-kind"
      >
        {{ modeView.sourceLabel }}
      </AppBadge>
      <AppBadge
        v-if="modeView"
        size="sm"
        :variant="modeView.isSimulation ? 'warning' : 'neutral'"
        data-testid="diagnosis-mode"
      >
        {{ modeView.label }}
      </AppBadge>
      <span class="text-xs text-content-muted">结论、排名与淘汰原因均来自服务端；前端不复制归因逻辑。</span>
    </div>

    <div class="grid gap-2 sm:grid-cols-2 lg:grid-cols-4 items-end" data-testid="diagnosis-form">
      <label class="flex flex-col gap-1 text-xs text-content-secondary min-w-0">
        <span>调用身份</span>
        <select
          v-model="selectedCallKey"
          data-testid="diagnosis-call-select"
          class="w-full rounded-control border border-line-control bg-surface px-2 py-1.5 text-xs text-content"
        >
          <option value="auto">
            自动（不指定调用{{ calls.length > 1 ? '：多调用将由后端返回歧义' : '' }}）
          </option>
          <option v-for="call in calls" :key="call.key" :value="call.key">
            {{ call.retrievalIdText || call.retrievalId || '未登记调用' }} · {{ call.pathLabel
            }}{{ call.callId ? ` · ${call.callId}` : '' }}
          </option>
        </select>
      </label>

      <label class="flex flex-col gap-1 text-xs text-content-secondary min-w-0">
        <span>检索目标</span>
        <select
          v-model="targetMode"
          data-testid="diagnosis-target-mode"
          class="w-full rounded-control border border-line-control bg-surface px-2 py-1.5 text-xs text-content"
        >
          <option value="candidate" :disabled="!targetOptions.length">
            候选目标（已召回{{ targetOptions.length ? ` ${targetOptions.length} 个` : '：无' }}）
          </option>
          <option value="manual">手动目标（支持未召回）</option>
        </select>
        <select
          v-if="targetMode === 'candidate' && targetOptions.length"
          v-model="selectedTargetKey"
          data-testid="diagnosis-target-select"
          class="w-full rounded-control border border-line-control bg-surface px-2 py-1.5 text-xs text-content"
        >
          <option v-for="option in targetOptions" :key="option.key" :value="option.key">
            {{ option.label }}
          </option>
        </select>
        <span
          v-else-if="targetMode === 'candidate'"
          class="rounded-control border border-line bg-surface-muted px-2 py-1.5 text-xs text-content-muted"
        >
          当前证据无候选，请使用手动目标
        </span>
        <span v-else class="text-[11px] text-content-muted">候选标签包含调用 / 排名所属阶段 / 排名</span>
      </label>

      <label class="flex flex-col gap-1 text-xs text-content-secondary min-w-0">
        <span>历史版本（可选）</span>
        <input
          v-model="versionInput"
          data-testid="diagnosis-version-input"
          type="number"
          min="1"
          step="1"
          placeholder="自动（Trace 时点）"
          class="w-full rounded-control border border-line-control bg-surface px-2 py-1.5 text-xs text-content"
        />
      </label>

      <div class="flex flex-wrap items-center gap-2">
        <AppButton
          variant="primary"
          size="sm"
          data-testid="diagnosis-run"
          :loading="loading"
          :disabled="loading"
          @click="runDiagnosis"
        >
          {{ response || conflict ? '重新诊断' : '开始诊断' }}
        </AppButton>
      </div>
    </div>

    <div
      v-if="targetMode === 'manual' || !targetOptions.length"
      class="grid gap-2 sm:grid-cols-3 rounded-control border border-line bg-surface-muted/60 p-2.5"
      data-testid="diagnosis-manual-target"
    >
      <p v-if="!hasEvidence" class="sm:col-span-3 text-xs text-content-muted">
        该记录为历史记录或未保存请求级检索证据；可手动填写目标请求后端诊断，后端可能返回 unknown。
      </p>
      <p v-else class="sm:col-span-3 text-xs text-content-muted">
        手动目标用于未召回或不在候选列表中的目标；只填写已知身份，缺失字段保持未知。
      </p>
      <label class="flex flex-col gap-1 text-xs text-content-secondary">
        <span>document_id</span>
        <input
          v-model="manualDocumentId"
          data-testid="diagnosis-document-id"
          type="text"
          placeholder="文档 ID"
          class="w-full rounded-control border border-line-control bg-surface px-2 py-1.5 text-xs text-content"
        />
      </label>
      <label class="flex flex-col gap-1 text-xs text-content-secondary">
        <span>chunk_index</span>
        <input
          v-model="manualChunkIndex"
          data-testid="diagnosis-chunk-index"
          type="text"
          inputmode="numeric"
          placeholder="切片序号（可选）"
          class="w-full rounded-control border border-line-control bg-surface px-2 py-1.5 text-xs text-content"
        />
      </label>
      <label class="flex flex-col gap-1 text-xs text-content-secondary">
        <span>chunk_key</span>
        <input
          v-model="manualChunkKey"
          data-testid="diagnosis-chunk-key"
          type="text"
          placeholder="候选键（可选）"
          class="w-full rounded-control border border-line-control bg-surface px-2 py-1.5 text-xs text-content"
        />
      </label>
      <label class="flex flex-col gap-1 text-xs text-content-secondary sm:col-span-3">
        <span>目标事实（可选，仅作为标注；服务端只读诊断，不调用模型）</span>
        <input
          v-model="manualFact"
          data-testid="diagnosis-fact-input"
          type="text"
          placeholder="填写用于判断回答是否采用的目标事实"
          class="w-full rounded-control border border-line-control bg-surface px-2 py-1.5 text-xs text-content"
        />
      </label>
    </div>

    <p
      v-if="formError"
      role="alert"
      data-testid="diagnosis-form-error"
      class="rounded-control border border-warning-content/30 bg-warning-soft px-3 py-2 text-xs text-warning-content"
    >
      {{ formError }}
    </p>

    <p v-if="loading" data-testid="diagnosis-loading" class="text-xs text-content-muted">
      正在请求后端诊断，不展示本地推断结果…
    </p>

    <div
      v-if="errorMessage"
      role="alert"
      data-testid="diagnosis-error"
      class="rounded-control border border-danger-content/30 bg-danger-soft px-3 py-2 text-xs text-danger-content flex flex-wrap items-center gap-2"
    >
      <span>{{ errorMessage }}</span>
      <AppButton variant="secondary" size="xs" @click="runDiagnosis">重试</AppButton>
    </div>

    <div
      v-if="conflict"
      role="alert"
      data-testid="diagnosis-conflict"
      class="rounded-control border border-warning-content/40 bg-warning-soft px-3 py-2.5 text-xs text-warning-content space-y-1.5"
    >
      <p class="text-sm font-semibold">服务端拒绝该历史版本绑定（HTTP 409）</p>
      <p>{{ conflict.message }}</p>
      <dl class="grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-1">
        <div><dt class="inline text-content-muted">冲突码：</dt><dd class="inline font-mono break-all">{{ conflict.code }}</dd></div>
        <div><dt class="inline text-content-muted">原因：</dt><dd class="inline font-mono break-all">{{ conflict.reason }}</dd></div>
        <div><dt class="inline text-content-muted">请求版本：</dt><dd class="inline font-mono">v{{ conflict.requested_version }}</dd></div>
        <div><dt class="inline text-content-muted">Trace 时间：</dt><dd class="inline font-mono break-all">{{ conflict.trace_created_at || NOT_RECORDED }}</dd></div>
        <div v-if="conflict.run_created_at"><dt class="inline text-content-muted">版本启动：</dt><dd class="inline font-mono break-all">{{ conflict.run_created_at }}</dd></div>
        <div v-if="conflict.run_completed_at"><dt class="inline text-content-muted">版本完成：</dt><dd class="inline font-mono break-all">{{ conflict.run_completed_at }}</dd></div>
        <div v-if="conflict.run_status"><dt class="inline text-content-muted">版本状态：</dt><dd class="inline font-mono break-all">{{ conflict.run_status }}</dd></div>
      </dl>
      <p>服务端未执行历史归因；请改为自动版本或不指定历史版本后重试。</p>
    </div>

    <template v-if="response && conclusionView && completenessView && targetView && retrievalIdentityView && eliminationView">
      <div
        data-testid="diagnosis-conclusion"
        :data-conclusion="conclusionView.conclusionCode"
        :data-evidence-status="conclusionView.evidenceStatus"
        class="rounded-control border px-3 py-2.5"
        :class="conclusionTone(conclusionView.conclusionCode, conclusionView.evidenceStatus)"
      >
        <p class="text-base font-semibold" data-testid="diagnosis-conclusion-headline">
          {{ conclusionView.headline }}
        </p>
        <p class="mt-1 text-sm break-words" data-testid="diagnosis-conclusion-subline">
          {{ conclusionView.subline }}
        </p>
        <div
          v-if="focusSummary"
          class="mt-3 grid gap-2 sm:grid-cols-3 text-sm"
          data-testid="diagnosis-focus-summary"
        >
          <div
            class="rounded-control border border-line bg-surface/70 px-3 py-2 min-w-0 sm:col-span-3"
            data-testid="diagnosis-focus-reason"
          >
            <p class="text-xs text-content-secondary">失败原因</p>
            <p class="mt-1 font-semibold text-content break-words">{{ focusSummary.failureReason }}</p>
          </div>
          <div class="rounded-control border border-line bg-surface/70 px-3 py-2 min-w-0" data-testid="diagnosis-focus-fusion-rank">
            <p class="text-xs text-content-secondary">目标融合排名</p>
            <p class="mt-1 font-mono text-base font-semibold text-content">{{ focusSummary.fusionRankText }}</p>
          </div>
          <div class="rounded-control border border-line bg-surface/70 px-3 py-2 min-w-0" data-testid="diagnosis-focus-target-rank">
            <p class="text-xs text-content-secondary">目标排名（后端 detail）</p>
            <p class="mt-1 font-mono text-base font-semibold text-content">{{ focusSummary.targetRankText }}</p>
          </div>
          <div class="rounded-control border border-line bg-surface/70 px-3 py-2 min-w-0" data-testid="diagnosis-focus-window">
            <p class="text-xs text-content-secondary">实际重排窗口</p>
            <p class="mt-1 font-mono text-base font-semibold text-content">{{ focusSummary.windowText }}</p>
          </div>
        </div>
        <div class="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1.5">
          <AppBadge
            size="sm"
            :variant="
              conclusionView.evidenceStatus === 'sufficient'
                ? 'success'
                : conclusionView.evidenceStatus === 'partial'
                  ? 'warning'
                  : 'danger'
            "
            data-testid="diagnosis-evidence-status"
          >
            {{ completenessView.statusLabel }}
          </AppBadge>
          <AppBadge v-if="conclusionView.isPartial" size="sm" variant="warning">证据不完整（partial）</AppBadge>
          <AppBadge v-if="conclusionView.isUnknown" size="sm" variant="warning">unknown · 不补推根因</AppBadge>
        </div>
        <div class="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-content-muted">
          <span>
            trace：<code class="font-mono">{{ compactIdentity(response.trace_id, 8, 4) }}</code>
          </span>
          <span>记录时间：{{ response.trace_created_at || NOT_RECORDED }}</span>
          <details data-testid="diagnosis-trace-details">
            <summary class="cursor-pointer text-link">展开完整 trace id</summary>
            <code class="mt-1 block font-mono break-all">{{ response.trace_id }}</code>
          </details>
        </div>
      </div>

      <div class="grid gap-3 md:grid-cols-2 text-sm">
        <div class="rounded-control border border-line bg-surface-muted/50 p-3 space-y-2 min-w-0" data-testid="diagnosis-target">
          <p class="font-medium text-content">检索目标</p>
          <p class="font-mono break-all" data-testid="diagnosis-target-compact">{{ compactIdentity(targetView.summary, 8, 6) }}</p>
          <p class="text-xs text-content-muted">chunk_index：{{ targetView.chunkIndexText }}</p>
          <details class="text-xs" data-testid="diagnosis-target-details">
            <summary class="cursor-pointer text-link">展开完整技术字段</summary>
            <div class="mt-1.5 space-y-1 font-mono break-all text-content-secondary">
              <p>chunk_key：{{ targetView.chunkKey }}</p>
              <p>document_id：{{ targetView.documentId }}</p>
              <p>chunk_index：{{ targetView.chunkIndexText }}</p>
            </div>
          </details>
        </div>

        <div class="rounded-control border border-line bg-surface-muted/50 p-3 space-y-2 min-w-0" data-testid="diagnosis-call-identity">
          <p class="font-medium text-content">调用身份</p>
          <p class="break-all">
            retrieval_id：<code class="font-mono">{{ compactIdentity(retrievalIdentityView.retrievalId, 8, 4) }}</code>
          </p>
          <p class="break-all">path：<code class="font-mono">{{ retrievalIdentityView.path }}</code></p>
          <p class="break-all">call_id：<code class="font-mono">{{ compactIdentity(retrievalIdentityView.callId, 8, 4) }}</code></p>
          <p class="text-xs text-content-muted">{{ retrievalIdentityView.roundText }} · {{ retrievalIdentityView.toolName }} · {{ retrievalIdentityView.status }}</p>
          <p v-if="retrievalIdentityView.reason !== NOT_RECORDED" class="text-warning-content break-all">
            原因：{{ retrievalIdentityView.reason }}
          </p>
          <p class="text-content-secondary break-words">查询：{{ retrievalIdentityView.queryPreview }}</p>
          <details class="text-xs" data-testid="diagnosis-call-details">
            <summary class="cursor-pointer text-link">展开完整调用身份</summary>
            <div class="mt-1.5 space-y-1 font-mono break-all text-content-secondary">
              <p>retrieval_id：{{ retrievalIdentityView.retrievalId }}</p>
              <p>path：{{ retrievalIdentityView.path }}</p>
              <p>call_id：{{ retrievalIdentityView.callId }}</p>
            </div>
          </details>
        </div>

        <div class="rounded-control border border-line bg-surface-muted/50 p-3 space-y-2 min-w-0" data-testid="diagnosis-provenance">
          <p class="font-medium text-content">文档版本</p>
          <p class="font-mono">{{ provenanceView.versionText }}</p>
          <p class="break-all">
            {{ provenanceView.versionBasisLabel }}
            <code v-if="provenanceView.versionBasisCode" class="font-mono">{{ provenanceView.versionBasisCode }}</code>
          </p>
          <p class="text-xs text-content-muted">溯源状态：{{ provenanceView.provenanceStatusLabel }}（{{ provenanceView.provenanceStatus }}）</p>
          <p v-if="!provenanceView.bound" class="text-warning-content">
            未绑定历史版本，诊断仅依据请求自身证据。
          </p>
          <details class="text-xs" data-testid="diagnosis-provenance-details">
            <summary class="cursor-pointer text-link">展开版本溯源字段</summary>
            <div class="mt-1.5 space-y-1 text-content-secondary">
              <p class="font-mono break-all">document_id：{{ provenanceView.documentId }}</p>
              <p>最新：{{ provenanceView.latestVersionText }} · 可用：{{ provenanceView.availableVersionsText }}</p>
              <p v-if="provenanceView.reasonCode" class="text-warning-content break-all">
                未绑定原因：{{ provenanceView.reasonLabel }} <code class="font-mono">{{ provenanceView.reasonCode }}</code>
              </p>
            </div>
          </details>
        </div>

        <div class="rounded-control border border-line bg-surface-muted/50 p-3 space-y-2 min-w-0" data-testid="diagnosis-completeness">
          <p class="font-medium text-content">证据完整性</p>
          <p>
            <span data-testid="diagnosis-completeness-status">{{ completenessView.statusLabel }}</span>
            <code class="font-mono ml-1 text-xs">{{ completenessView.status }}</code>
          </p>
          <p class="break-all">已观测阶段 {{ completenessView.observedCount }}：{{ completenessView.observedText }}</p>
          <p class="break-all">未观测 {{ completenessView.unobservedCount }}：{{ completenessView.unobservedText }}</p>
          <details class="text-xs" data-testid="diagnosis-completeness-details">
            <summary class="cursor-pointer text-link">展开摄入与阶段说明</summary>
            <div class="mt-1.5 space-y-1 text-content-muted">
              <p>阶段观测 {{ completenessView.stageCount }} 条</p>
              <p class="break-all">摄入溯源：{{ completenessView.ingestionStatusText }}</p>
              <p class="break-all">{{ completenessView.ingestionDetailText }}</p>
              <p>{{ completenessView.note }}</p>
            </div>
          </details>
        </div>
      </div>

      <div
        data-testid="diagnosis-elimination"
        class="rounded-control border border-line bg-surface-muted/40 px-3 py-3 text-sm space-y-2"
      >
        <p class="font-medium text-content" data-testid="diagnosis-elimination-title">
          {{ eliminationView.title }}
        </p>
        <p v-if="eliminationView.reasonCode" class="break-all">
          原因：{{ eliminationView.reasonLabel }}
          <code class="font-mono">{{ eliminationView.reasonCode }}</code>
        </p>
        <details class="text-xs" data-testid="diagnosis-elimination-details">
          <summary class="cursor-pointer text-link">展开原始 detail 字段与说明</summary>
          <div class="mt-1.5 space-y-1.5">
            <dl v-if="eliminationView.detailEntries.length" class="flex flex-wrap gap-x-3 gap-y-1 text-content-muted">
              <div v-for="entry in eliminationView.detailEntries" :key="entry.key" class="inline-flex gap-1 break-all">
                <dt class="font-mono">{{ entry.key }}</dt>
                <dd class="font-mono">={{ entry.value }}</dd>
              </div>
            </dl>
            <p class="text-content-muted">{{ eliminationView.note }}</p>
          </div>
        </details>
      </div>

      <div data-testid="diagnosis-stage-flow" class="space-y-3">
        <p class="text-sm font-medium text-content-secondary">阶段流程与排名变化（点击阶段查看对应证据）</p>
        <div v-if="stageRows.length" class="grid gap-3 md:grid-cols-2 2xl:grid-cols-3">
          <button
            v-for="(row, index) in stageRows"
            :key="`${row.stageKey}-${index}`"
            type="button"
            class="w-full min-w-0 text-left rounded-control border border-line bg-surface px-3.5 py-3 text-sm space-y-1.5 hover:bg-surface-hover transition-colors duration-[var(--motion-fast)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary-500"
            :data-testid="`diagnosis-stage-${row.stageKey}`"
            :data-stage-key="row.stageKey"
            :data-rank="row.rank ?? ''"
            :data-rank-delta="row.rankDeltaKind"
            @click="focusStage(row)"
          >
            <span class="flex flex-wrap items-center gap-1.5">
              <span class="font-semibold text-content">{{ index + 1 }}. {{ row.stageLabel }}</span>
              <code class="font-mono text-xs text-content-muted">{{ row.stageCode }}</code>
              <AppBadge size="sm" :variant="row.observed ? 'info' : 'warning'">
                {{ row.observed ? '已观测' : '未观测' }}
              </AppBadge>
            </span>
            <span class="block">
              目标排名：<span class="font-mono font-medium" data-testid="diagnosis-stage-rank">{{ row.rankText }}</span>
              · 分数类型：{{ row.scoreTypeLabel }}
            </span>
            <span class="block">
              排名变化：<span class="font-medium" data-testid="diagnosis-stage-delta">{{ row.rankDelta }}</span>
            </span>
            <span class="block text-content-muted">
              候选 {{ row.candidateCountText }} · 状态 {{ row.statusLabel }}
              <span v-if="row.truncated" class="text-warning-content"> · 已截断</span>
              <span v-if="row.targetPresent === false" class="text-warning-content"> · 目标未出现</span>
              <span v-else-if="row.targetPresent === true"> · 目标出现</span>
            </span>
            <span v-if="row.reasonCode" class="block text-warning-content break-all">
              阶段原因：{{ row.reasonLabel }} <code class="font-mono">{{ row.reasonCode }}</code>
            </span>
            <span class="block font-medium text-link">查看该阶段证据 →</span>
          </button>
        </div>
        <p v-else class="text-sm text-content-muted">后端未返回阶段观测记录。</p>
        <p v-if="completenessView.unobservedCount" class="text-xs text-content-muted break-all">
          后端标记未观测：{{ completenessView.unobservedText }}
        </p>
      </div>

      <div
        v-if="simulation && simulation.supported"
        data-testid="diagnosis-simulation"
        class="rounded-control border border-dashed border-primary-400/60 bg-info-soft/40 p-3 space-y-2"
      >
        <div class="flex flex-wrap items-center gap-2">
          <p class="text-sm font-semibold text-content">重排窗口假设模拟（T16）</p>
          <AppBadge size="sm" variant="warning">假设模拟 · 不写回配置或 Trace</AppBadge>
        </div>
        <p class="text-sm text-content-secondary">
          实际窗口：{{ simulation.originalWindow }} · 目标排名：{{ simulation.targetRank }}（均来自后端诊断 detail）
        </p>
        <label class="inline-flex flex-wrap items-center gap-2 text-sm text-content-secondary">
          假设窗口大小
          <input
            v-model="simulatedWindowText"
            data-testid="diagnosis-simulation-input"
            type="number"
            min="1"
            step="1"
            class="w-20 rounded-control border border-line-control bg-surface px-2 py-1 text-xs text-content"
          />
        </label>
        <p
          class="text-sm font-medium"
          :class="simulation.eligible ? 'text-success-content' : 'text-warning-content'"
          data-testid="diagnosis-simulation-result"
          :data-eligible="simulation.eligible ? 'true' : 'false'"
        >
          {{ simulation.summary }}
        </p>
        <p class="text-xs text-content-muted" data-testid="diagnosis-simulation-caveat">
          {{ simulation.caveat }}
        </p>
      </div>

      <div
        v-if="conclusionView.isUnknown && availableRetrievals.length"
        data-testid="diagnosis-available-retrievals"
        class="rounded-control border border-line bg-surface-muted/50 px-3 py-2.5 text-sm space-y-2"
      >
        <p class="font-medium text-content">后端可用检索调用（请选择后重试）</p>
        <div class="flex flex-wrap gap-2">
          <button
            v-for="(item, index) in availableRetrievals"
            :key="index"
            type="button"
            class="rounded-control border border-line-control bg-surface px-2.5 py-1.5 text-xs font-mono hover:bg-surface-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary-500"
            data-testid="diagnosis-available-retrieval"
            @click="selectAvailableRetrieval(item)"
          >
            {{ descriptorLabel(item) }}
          </button>
        </div>
      </div>
    </template>
  </section>
</template>
