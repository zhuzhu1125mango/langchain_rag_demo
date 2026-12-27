<script setup lang="ts">
/**
 * VIS-7C 单变量对照页：本地导入只读对照报告 JSON，复用 ComparisonReportPanel。
 * 不执行模型、不修改配置/索引/Trace；导出动作在 M3-04 接入前不显示。
 */
import { ref } from 'vue'
import PageHeader from '@/components/layout/PageHeader.vue'
import ComparisonReportPanel from '@/components/comparison/ComparisonReportPanel.vue'
import { AppButton } from '@/components/ui'
import {
  buildComparisonReport,
  type ComparisonReportView
} from '@/utils/comparisonReport'

const fileInputRef = ref<HTMLInputElement | null>(null)
const reportView = ref<ComparisonReportView | null>(null)
const errorMessage = ref('')
const fileName = ref('')

function openPicker(): void {
  fileInputRef.value?.click()
}

async function onFileChange(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  errorMessage.value = ''
  try {
    const text = await file.text()
    const parsed: unknown = JSON.parse(text)
    const { view, error } = buildComparisonReport(parsed)
    if (!view) {
      reportView.value = null
      fileName.value = ''
      errorMessage.value = error || '无法解析对照报告。'
      return
    }
    reportView.value = view
    fileName.value = file.name
  } catch (error) {
    reportView.value = null
    fileName.value = ''
    errorMessage.value =
      error instanceof SyntaxError ? '文件不是有效的 JSON，请检查报告格式。' : '读取对照报告失败。'
  }
}

function clearReport(): void {
  reportView.value = null
  errorMessage.value = ''
  fileName.value = ''
}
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
            <li>旧报告 / 配置调整摘要：缺少实际生效开关或分母不一致时，界面会明确拒绝因果归因，仅展示对齐结果与原因。</li>
            <li>本页不执行模型或修改配置、索引、Trace；回归样本导出将在 M3-04 接入后提供。</li>
          </ul>
        </div>

        <template v-else>
          <p class="text-xs text-content-muted" data-testid="comparison-file-name">
            当前报告文件：<code class="font-mono">{{ fileName }}</code>
          </p>
          <ComparisonReportPanel :report="reportView" />
        </template>
      </div>
    </div>
  </div>
</template>
