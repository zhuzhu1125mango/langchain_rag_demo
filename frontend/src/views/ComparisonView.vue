<script setup lang="ts">
/**
 * VIS-7C 单变量对照页：本地导入只读对照报告 JSON，复用 ComparisonReportPanel。
 * 不执行模型、不修改配置/索引/Trace；导出动作在 M3-04 接入前不显示。
 */
import { onBeforeUnmount, ref, watch } from 'vue'
import PageHeader from '@/components/layout/PageHeader.vue'
import ComparisonReportPanel from '@/components/comparison/ComparisonReportPanel.vue'
import { AppButton } from '@/components/ui'
import { authGeneration, authScope } from '@/utils/authScope'
import {
  buildComparisonReport,
  type ComparisonReportView
} from '@/utils/comparisonReport'

const MAX_COMPARISON_REPORT_BYTES = 5 * 1024 * 1024

interface ReportSourceEntry {
  label: string
  fileName: string
  script: string
  sha256: string
  bytes: number | null
  sourceKind: string
  collectedAt: string
  collectorVersion: string
  cellMode: string
  threshold: string
  executionStatus: string
  answered: string
}

interface ReportQuestionEntry {
  questionId: string
  question: string
  facts: string
  kbIds: string
}

interface ReportSourceMeta {
  model: string
  index: string
  dataset: string
  rounds: string
  questionCount: string
  sources: ReportSourceEntry[]
  questions: ReportQuestionEntry[]
  warnings: string[]
  configConflicts: string[]
  convertedAt: string
  converterVersion: string
  hasSourceMeta: boolean
}

function textOrUnknown(value: unknown): string {
  if (typeof value === 'string' && value.trim()) return value.trim()
  if (typeof value === 'number' && Number.isFinite(value)) return String(value)
  return '未记录（未知）'
}

function formatIndex(value: unknown): string {
  if (typeof value === 'string' && value.trim()) return value.trim()
  if (value && typeof value === 'object') {
    const record = value as Record<string, unknown>
    const id = textOrUnknown(record.version ?? record.id ?? record.name)
    if (id !== '未记录（未知）') return id
  }
  return '未记录（未知）'
}

function formatDataset(value: unknown): string {
  if (typeof value === 'string' && value.trim()) return value.trim()
  if (value && typeof value === 'object') {
    const record = value as Record<string, unknown>
    const id = textOrUnknown(record.id ?? record.name ?? record.dataset)
    if (id === '未记录（未知）') return id
    const version = textOrUnknown(record.version)
    return version === '未记录（未知）' ? id : `${id}@${version}`
  }
  return '未记录（未知）'
}

function formatList(value: unknown): string {
  if (Array.isArray(value) && value.length) {
    return value.map((item) => (typeof item === 'string' ? item : JSON.stringify(item))).join('、')
  }
  return '未记录（未知）'
}

function extractSourceMeta(parsed: unknown): ReportSourceMeta {
  const record =
    parsed && typeof parsed === 'object' && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : {}
  const fixed =
    record.fixed && typeof record.fixed === 'object' && !Array.isArray(record.fixed)
      ? (record.fixed as Record<string, unknown>)
      : {}
  const sourcesRaw =
    record.source_reports && typeof record.source_reports === 'object' && !Array.isArray(record.source_reports)
      ? (record.source_reports as Record<string, unknown>)
      : null
  const sources: ReportSourceEntry[] = []
  if (sourcesRaw) {
    for (const label of Object.keys(sourcesRaw)) {
      const entry = sourcesRaw[label]
      if (!entry || typeof entry !== 'object' || Array.isArray(entry)) continue
      const item = entry as Record<string, unknown>
      const status =
        item.execution_status && typeof item.execution_status === 'object' && !Array.isArray(item.execution_status)
          ? (item.execution_status as Record<string, unknown>)
          : {}
      sources.push({
        label,
        fileName: textOrUnknown(item.file_name),
        script: textOrUnknown(item.script),
        sha256: textOrUnknown(item.sha256),
        bytes: typeof item.bytes === 'number' ? item.bytes : null,
        sourceKind: textOrUnknown(item.source_kind),
        collectedAt: textOrUnknown(item.collected_at),
        collectorVersion: textOrUnknown(item.collector_version),
        cellMode: textOrUnknown(item.cell_mode),
        threshold: item.threshold === null || item.threshold === undefined ? '不适用' : String(item.threshold),
        executionStatus: textOrUnknown(status.execution_status ?? status.status),
        answered:
          status.answered_questions !== undefined && status.question_count !== undefined
            ? `${String(status.answered_questions)}/${String(status.question_count)}`
            : '未记录（未知）'
      })
    }
  }
  const questionsRaw = Array.isArray(record.question_set) ? record.question_set : []
  const questions: ReportQuestionEntry[] = []
  questionsRaw.forEach((item, index) => {
    if (typeof item === 'string') {
      questions.push({ questionId: `Q${index + 1}`, question: item, facts: '未记录（未知）', kbIds: '未记录（未知）' })
      return
    }
    if (!item || typeof item !== 'object' || Array.isArray(item)) return
    const entry = item as Record<string, unknown>
    questions.push({
      questionId: textOrUnknown(entry.question_id ?? `Q${index + 1}`),
      question: textOrUnknown(entry.question),
      facts: formatList(entry.facts),
      kbIds: formatList(entry.kb_ids)
    })
  })
  const contract =
    record.conversion_contract &&
    typeof record.conversion_contract === 'object' &&
    !Array.isArray(record.conversion_contract)
      ? (record.conversion_contract as Record<string, unknown>)
      : {}
  const warnings = Array.isArray(contract.source_warnings)
    ? contract.source_warnings.map((item) => String(item)).filter(Boolean)
    : []
  const conflictList = [
    ...(Array.isArray(record.config_conflicts) ? record.config_conflicts : []),
    ...(Array.isArray(record.question_conflicts) ? record.question_conflicts : []),
    ...(Array.isArray(record.fixed_conflicts) ? record.fixed_conflicts : [])
  ]
    .map((item) => String(item))
    .filter(Boolean)
  const metadata =
    record.conversion_metadata &&
    typeof record.conversion_metadata === 'object' &&
    !Array.isArray(record.conversion_metadata)
      ? (record.conversion_metadata as Record<string, unknown>)
      : {}
  const executionStatuses =
    record.execution_status && typeof record.execution_status === 'object' && !Array.isArray(record.execution_status)
      ? record.execution_status
      : null
  const hasSourceMeta =
    Boolean(sourcesRaw) ||
    questions.length > 0 ||
    Boolean(executionStatuses) ||
    record.model !== undefined ||
    record.index !== undefined ||
    record.dataset !== undefined ||
    record.rounds_planned !== undefined ||
    Object.keys(metadata).length > 0 ||
    conflictList.length > 0
  return {
    model: textOrUnknown(record.model ?? fixed.model),
    index: formatIndex(record.index ?? fixed.index),
    dataset: formatDataset(record.dataset ?? fixed.dataset),
    rounds: textOrUnknown(record.rounds_planned ?? record.rounds),
    questionCount: questions.length ? String(questions.length) : textOrUnknown(record.questions),
    sources,
    questions,
    warnings,
    configConflicts: Array.from(new Set(conflictList)),
    convertedAt: textOrUnknown(metadata.converted_at),
    converterVersion: textOrUnknown(metadata.converter_version),
    hasSourceMeta
  }
}

const fileInputRef = ref<HTMLInputElement | null>(null)
const reportView = ref<ComparisonReportView | null>(null)
const reportMeta = ref<ReportSourceMeta | null>(null)
const errorMessage = ref('')
const fileName = ref('')
const importing = ref(false)
let importSequence = 0

function invalidatePendingImport(): void {
  importSequence += 1
  importing.value = false
}

function openPicker(): void {
  fileInputRef.value?.click()
}

async function onFileChange(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  const sequence = ++importSequence
  errorMessage.value = ''
  if (file.size > MAX_COMPARISON_REPORT_BYTES) {
    reportView.value = null
    reportMeta.value = null
    fileName.value = ''
    importing.value = false
    errorMessage.value = `报告文件过大（${file.size} 字节 > ${MAX_COMPARISON_REPORT_BYTES} 字节上限），未读取。`
    return
  }
  importing.value = true
  try {
    const text = await file.text()
    if (sequence !== importSequence) return
    const parsed: unknown = JSON.parse(text)
    if (sequence !== importSequence) return
    const { view, error } = buildComparisonReport(parsed)
    if (sequence !== importSequence) return
    if (!view) {
      reportView.value = null
      reportMeta.value = null
      fileName.value = ''
      errorMessage.value = error || '无法解析对照报告。'
      return
    }
    reportView.value = view
    reportMeta.value = extractSourceMeta(parsed)
    fileName.value = file.name
  } catch (error) {
    if (sequence !== importSequence) return
    reportView.value = null
    reportMeta.value = null
    fileName.value = ''
    errorMessage.value =
      error instanceof SyntaxError ? '文件不是有效的 JSON，请检查报告格式。' : '读取对照报告失败。'
  } finally {
    if (sequence === importSequence) importing.value = false
  }
}

function clearReport(): void {
  invalidatePendingImport()
  reportView.value = null
  reportMeta.value = null
  errorMessage.value = ''
  fileName.value = ''
}

watch([authScope, authGeneration], () => {
  if (reportView.value || reportMeta.value || importing.value || fileName.value) {
    clearReport()
  }
})

onBeforeUnmount(() => {
  invalidatePendingImport()
})
</script>

<template>
  <div class="flex-1 flex flex-col min-h-0 bg-page overflow-hidden" data-testid="comparison-view">
    <PageHeader
      title="单变量对照"
      context="固定题集 / 模型 / 索引 · 单次仅改变一个实际生效变量 · 只读展示，不执行模型"
    >
      <template #actions>
        <AppButton variant="primary-soft" size="sm" data-testid="comparison-import-button" @click="openPicker">
          {{ reportView ? '更换对照报告' : '导入对照报告' }}
        </AppButton>
        <AppButton
          v-if="reportView"
          variant="secondary"
          size="sm"
          data-testid="comparison-clear-button"
          @click="clearReport"
        >
          清空
        </AppButton>
      </template>
    </PageHeader>

    <div class="flex-1 min-h-0 overflow-y-auto overflow-x-hidden p-4 sm:p-6">
      <div class="mx-auto w-full max-w-6xl space-y-4">
        <input
          ref="fileInputRef"
          type="file"
          accept="application/json,.json"
          class="hidden"
          data-testid="comparison-file-input"
          @change="onFileChange"
        />

        <div
          v-if="errorMessage"
          role="alert"
          data-testid="comparison-error"
          class="rounded-card border border-danger-content/30 bg-danger-soft px-4 py-3 text-sm text-danger-content"
        >
          {{ errorMessage }}
        </div>

        <div
          v-if="!reportView"
          data-testid="comparison-empty"
          class="rounded-card border border-line bg-surface p-5 space-y-3 text-sm text-content-secondary"
        >
          <p class="font-medium text-content">导入只读对照报告 JSON</p>
          <p>
            报告需按题目与轮次提供 baseline / variant 结果，并记录固定题集、模型、索引与实际生效开关；
            单次仅改变一个实际生效变量才允许作单变量对照。
          </p>
          <ul class="list-disc pl-5 text-xs text-content-muted space-y-1">
            <li>结构化报告：<code class="font-mono">fixed</code> + <code class="font-mono">baseline/variant.effective_switches</code> + <code class="font-mono">results[]</code>（可含 questions × rounds 计划单元）。</li>
            <li>真实评测适配：可用 <code class="font-mono">backend/scripts/convert_section_scores_reports.py</code> 将两份 <code class="font-mono">collect_section_scores.py</code> 报告转换为统一对照报告；模型/索引/题集等缺失证据保持未知，不猜测。</li>
            <li>M3-04b 预实验：<code class="font-mono">backend/scripts/convert_m3_04b_to_comparison.py</code> 将更正报告 + 两份原始 evidence + Trace 转储转换为统一对照报告；生效开关由 Trace 实际配置推导，缺失/冲突保持未知、不手填。</li>
            <li>旧报告 / 配置调整摘要：缺少实际生效开关或分母不一致时，界面会明确拒绝因果归因，仅展示对齐结果与原因。</li>
            <li>本页不执行模型或修改配置、索引、Trace；回归样本导出将在 M3-04 接入后提供。</li>
          </ul>
        </div>

        <template v-else>
          <p class="text-xs text-content-muted" data-testid="comparison-file-name">
            当前报告文件：<code class="font-mono">{{ fileName }}</code>
          </p>
          <p v-if="importing" class="text-xs text-info-content" data-testid="comparison-importing">
            正在读取新报告，旧的读取请求已失效…
          </p>
          <section
            v-if="reportMeta?.hasSourceMeta"
            data-testid="comparison-source-meta"
            class="rounded-card border border-line bg-surface p-3 sm:p-4 space-y-3 text-xs"
          >
            <div class="flex flex-wrap items-center gap-2">
              <h2 class="text-sm font-semibold text-content">源报告与实验证据</h2>
              <span class="text-content-muted">缺失字段保持未知，不猜测模型 / 索引 / 轮次</span>
            </div>
            <dl class="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
              <div>
                <dt class="text-content-muted">模型</dt>
                <dd class="text-content break-all" data-testid="comparison-meta-model">{{ reportMeta.model }}</dd>
              </div>
              <div>
                <dt class="text-content-muted">索引</dt>
                <dd class="text-content break-all" data-testid="comparison-meta-index">{{ reportMeta.index }}</dd>
              </div>
              <div>
                <dt class="text-content-muted">数据集 / 题集</dt>
                <dd class="text-content break-all" data-testid="comparison-meta-dataset">{{ reportMeta.dataset }}</dd>
              </div>
              <div>
                <dt class="text-content-muted">轮次 / 题目数</dt>
                <dd class="text-content" data-testid="comparison-meta-rounds">
                  {{ reportMeta.rounds }} 轮 · {{ reportMeta.questionCount }} 题
                </dd>
              </div>
            </dl>
            <div v-if="reportMeta.sources.length" class="space-y-2" data-testid="comparison-meta-sources">
              <h3 class="font-medium text-content-secondary">源报告哈希与执行状态</h3>
              <div
                v-for="source in reportMeta.sources"
                :key="source.label"
                class="rounded-control border border-line-subtle px-3 py-2 space-y-1"
                :data-testid="`comparison-source-${source.label}`"
                :data-sha256="source.sha256"
              >
                <p class="font-medium text-content break-all">
                  {{ source.label }}：{{ source.fileName }}
                  <span v-if="source.bytes !== null" class="text-content-muted">（{{ source.bytes }} 字节）</span>
                </p>
                <p class="text-content-muted break-all">来源脚本：{{ source.script }} · 来源类型：{{ source.sourceKind }} · 采集器版本：{{ source.collectorVersion }}</p>
                <p class="font-mono text-[11px] text-content-muted break-all">SHA-256：{{ source.sha256 }}</p>
                <p class="text-content-muted break-all">采集时间：{{ source.collectedAt }}</p>
                <p class="text-content-secondary break-words">
                  单元：{{ source.cellMode }} · 阈值：{{ source.threshold }} · 执行：{{ source.executionStatus }} ·
                  已答：{{ source.answered }}
                </p>
              </div>
            </div>
            <div v-if="reportMeta.questions.length" class="space-y-1" data-testid="comparison-meta-questions">
              <h3 class="font-medium text-content-secondary">题集（{{ reportMeta.questions.length }} 题）</h3>
              <ul class="space-y-1">
                <li
                  v-for="question in reportMeta.questions"
                  :key="question.questionId"
                  class="rounded-control border border-line-subtle px-3 py-1.5 break-words"
                  :data-testid="`comparison-question-${question.questionId}`"
                >
                  <span class="font-mono text-content-muted">{{ question.questionId }}</span>
                  <span class="text-content"> {{ question.question }}</span>
                  <span class="block text-content-muted">facts：{{ question.facts }} · kb_ids：{{ question.kbIds }}</span>
                </li>
              </ul>
            </div>
            <div v-if="reportMeta.warnings.length" class="space-y-1" data-testid="comparison-meta-warnings">
              <h3 class="font-medium text-warning-content">转换提示</h3>
              <ul class="list-disc pl-5 text-warning-content space-y-0.5">
                <li v-for="(warning, index) in reportMeta.warnings" :key="index" class="break-words">
                  {{ warning }}
                </li>
              </ul>
            </div>
            <div v-if="reportMeta.configConflicts.length" class="space-y-1" data-testid="comparison-meta-conflicts">
              <h3 class="font-medium text-warning-content">配置与题目冲突</h3>
              <ul class="list-disc pl-5 text-warning-content space-y-0.5">
                <li v-for="(conflict, index) in reportMeta.configConflicts" :key="index" class="break-words">
                  {{ conflict }}
                </li>
              </ul>
            </div>
            <p class="text-content-muted break-all" data-testid="comparison-meta-conversion">
              转换时间：{{ reportMeta.convertedAt }} · 转换器版本：{{ reportMeta.converterVersion }}
            </p>
          </section>
          <ComparisonReportPanel :report="reportView" />
        </template>
      </div>
    </div>
  </div>
</template>
