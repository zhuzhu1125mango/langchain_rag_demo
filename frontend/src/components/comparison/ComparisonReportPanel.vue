<script setup lang="ts">
/**
 * VIS-7C 单变量对照界面（可复用组件，与 M3-03 共用）。
 *
 * 只渲染 comparisonReport 视图模型：
 * - 明确实际分母、复用/跳过/失败/未运行/不可比原因；
 * - 按题目与轮次对齐展示改善/退化/持平；
 * - 不可比时拒绝因果归因，不输出任何归因结论；
 * - 导出动作在 M3-04 接入前不显示。
 */
import { computed } from 'vue'
import { AppBadge } from '@/components/ui'
import {
  outcomeLabel,
  type ComparisonDelta,
  type ComparisonReportView,
  type ComparisonUnit
} from '@/utils/comparisonReport'

const props = defineProps<{
  report: ComparisonReportView
}>()

const counts = computed(() => props.report.counts)

const countCards = computed(() => [
  { key: 'improved', label: '改善', value: counts.value.improved, testId: 'comparison-improved', tone: 'text-success-content' },
  { key: 'regressed', label: '退化', value: counts.value.regressed, testId: 'comparison-regressed', tone: 'text-danger-content' },
  { key: 'tied', label: '持平', value: counts.value.tied, testId: 'comparison-tied', tone: 'text-content' },
  { key: 'not_run', label: '未运行', value: counts.value.notRun, testId: 'comparison-not-run', tone: 'text-content-muted' }
])

function deltaVariant(delta: ComparisonDelta): 'success' | 'danger' | 'neutral' | 'warning' | 'info' {
  if (delta === 'improved') return 'success'
  if (delta === 'regressed') return 'danger'
  if (delta === 'tied') return 'neutral'
  if (delta === 'reused' || delta === 'incomparable' || delta === 'unexpected') return 'warning'
  return 'info'
}

function unitTestId(unit: ComparisonUnit): string {
  return `comparison-unit-${unit.questionId}-r${unit.round}`
}
</script>

<template>
  <div class="space-y-4" data-testid="comparison-report">
    <!-- 结论 / 可比性 -->
    <section
      data-testid="comparison-status"
      :data-comparable="report.comparable ? 'true' : 'false'"
      class="rounded-card border p-4 space-y-2"
      :class="
        report.comparable
          ? 'border-success-content/30 bg-success-soft/40'
          : 'border-warning-content/40 bg-warning-soft/60'
      "
    >
      <div class="flex flex-wrap items-center gap-2">
        <h2 class="text-base font-semibold text-content">{{ report.title }}</h2>
        <AppBadge size="sm" variant="neutral">{{ report.reportId }}</AppBadge>
        <AppBadge
          size="sm"
          :variant="report.sourceKind === 'real' ? 'info' : 'warning'"
          data-testid="comparison-source-kind"
          :data-source-kind="report.sourceKind"
        >
          {{ report.sourceStatusLabel }}
        </AppBadge>
        <AppBadge
          v-if="report.synthetic"
          size="sm"
          variant="warning"
          data-testid="comparison-synthetic-badge"
        >
          合成数据（不代表真实效果）
        </AppBadge>
        <AppBadge
          size="sm"
          :variant="
            report.attributionScope === 'real'
              ? 'success'
              : report.attributionScope === 'synthetic_sample'
                ? 'info'
                : 'warning'
          "
          data-testid="comparison-attribution-scope"
          :data-scope="report.attributionScope"
        >
          {{
            report.attributionScope === 'real'
              ? '支持单变量归因'
              : report.attributionScope === 'synthetic_sample'
                ? '仅合成样本内演示'
                : '拒绝因果归因'
          }}
        </AppBadge>
      </div>
      <p
        v-if="report.sourceDetails.length"
        class="text-xs text-content-secondary break-words"
        data-testid="comparison-source-details"
      >
        来源：{{ report.sourceDetails.join('；') }}
      </p>
      <div class="flex flex-wrap items-center gap-2 text-xs" data-testid="comparison-levels">
        <AppBadge
          size="sm"
          :variant="report.configComparable ? 'success' : 'warning'"
          data-testid="comparison-config-level"
          :data-comparable="report.configComparable ? 'true' : 'false'"
        >
          配置可比：{{ report.configComparable ? '是' : '否' }}
        </AppBadge>
        <AppBadge
          size="sm"
          :variant="report.resultsComparable ? 'success' : 'warning'"
          data-testid="comparison-results-level"
          :data-comparable="report.resultsComparable ? 'true' : 'false'"
        >
          结果可比：{{ report.resultsComparable ? '是' : '否' }}
        </AppBadge>
        <AppBadge
          size="sm"
          :variant="report.causalAttributionAllowed ? 'success' : 'warning'"
          data-testid="comparison-attribution-level"
          :data-comparable="report.causalAttributionAllowed ? 'true' : 'false'"
        >
          支持归因：{{ report.causalAttributionAllowed ? '是' : '否' }}
        </AppBadge>
      </div>
      <div class="grid gap-1 text-xs text-content-secondary" data-testid="comparison-level-labels">
        <p data-testid="comparison-config-status">{{ report.configStatusLabel }}</p>
        <p data-testid="comparison-results-status">{{ report.resultsStatusLabel }}</p>
      </div>
      <p
        class="text-sm break-words"
        :class="report.causalAttributionAllowed ? 'text-success-content' : 'text-warning-content'"
        data-testid="comparison-causal-status"
      >
        {{ report.causalStatusLabel }}
      </p>
      <div v-if="report.reasons.length" data-testid="comparison-reasons" class="space-y-1">
        <p class="text-xs font-medium text-content">不可比 / 不可归因原因：</p>
        <ul class="list-disc pl-5 text-xs text-warning-content space-y-0.5">
          <li v-for="(reason, index) in report.reasons" :key="index" class="break-words">{{ reason }}</li>
        </ul>
      </div>
      <div v-if="report.attributionBlockers.length" data-testid="comparison-attribution-blockers" class="space-y-1">
        <p class="text-xs font-medium text-content">归因证据阻断项：</p>
        <ul class="list-disc pl-5 text-xs text-warning-content space-y-0.5">
          <li v-for="(blocker, index) in report.attributionBlockers" :key="index" class="break-words">
            {{ blocker }}
          </li>
        </ul>
      </div>
      <div v-if="report.warnings.length" data-testid="comparison-warnings" class="space-y-1">
        <p class="text-xs font-medium text-content-secondary">数据提示：</p>
        <ul class="list-disc pl-5 text-xs text-content-muted space-y-0.5">
          <li v-for="(warning, index) in report.warnings" :key="index" class="break-words">{{ warning }}</li>
        </ul>
      </div>
    </section>

    <!-- 结果计数与分母 -->
    <section class="rounded-card border border-line bg-surface p-4 space-y-3" data-testid="comparison-counts">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <h3 class="text-sm font-semibold text-content">逐题对齐结果（按题目 + 轮次）</h3>
        <span class="text-xs text-content-muted">改善 / 退化 / 持平仅统计实际有效执行的对齐单元</span>
      </div>
      <div class="grid grid-cols-2 sm:grid-cols-4 gap-2">
        <div
          v-for="card in countCards"
          :key="card.key"
          class="rounded-control border border-line bg-surface-muted/50 p-3"
          :data-testid="card.testId"
          :data-count="report.countsAvailable ? card.value : ''"
        >
          <p class="text-xs text-content-muted">{{ card.label }}</p>
          <p class="text-xl font-semibold font-mono" :class="card.tone">
            {{ report.countsAvailable ? card.value : '—' }}
          </p>
        </div>
      </div>
      <div class="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
        <div class="rounded-control border border-line-subtle px-3 py-2" data-testid="comparison-reused">
          <span class="text-content-muted">复用结果：</span>
          <span class="font-mono font-medium">{{ counts.reused }}</span>
        </div>
        <div class="rounded-control border border-line-subtle px-3 py-2" data-testid="comparison-skipped">
          <span class="text-content-muted">跳过：</span>
          <span class="font-mono font-medium">{{ counts.skipped }}</span>
        </div>
        <div class="rounded-control border border-line-subtle px-3 py-2" data-testid="comparison-failed">
          <span class="text-content-muted">失败：</span>
          <span class="font-mono font-medium">{{ counts.failed }}</span>
        </div>
        <div class="rounded-control border border-line-subtle px-3 py-2" data-testid="comparison-incomparable">
          <span class="text-content-muted">不可比：</span>
          <span class="font-mono font-medium">{{ counts.incomparable }}</span>
        </div>
        <div class="rounded-control border border-line-subtle px-3 py-2" data-testid="comparison-unexpected">
          <span class="text-content-muted">计划外：</span>
          <span class="font-mono font-medium">{{ counts.unexpected }}</span>
        </div>
        <div class="rounded-control border border-line-subtle px-3 py-2" data-testid="comparison-conflict">
          <span class="text-content-muted">冲突记录：</span>
          <span class="font-mono font-medium">{{ counts.conflict }}</span>
        </div>
        <div class="rounded-control border border-line-subtle px-3 py-2" data-testid="comparison-invalid">
          <span class="text-content-muted">无效结果：</span>
          <span class="font-mono font-medium">{{ counts.invalid }}</span>
        </div>
      </div>
      <p class="text-xs text-content-secondary break-words" data-testid="comparison-denominators">
        {{ report.denominatorsText }}
      </p>
      <div class="flex flex-wrap gap-3 text-xs">
        <span data-testid="comparison-actual-denominator">
          实际有效分母：<span class="font-mono font-semibold">{{ counts.actualDenominator }}</span>
        </span>
        <span data-testid="comparison-planned">
          计划对齐单元：<span class="font-mono font-semibold">{{ counts.planned }}</span>
        </span>
        <span data-testid="comparison-baseline-executed">
          基线实际执行：<span class="font-mono font-semibold">{{ counts.baselineExecuted }}</span>
        </span>
        <span data-testid="comparison-variant-executed">
          对照实际执行：<span class="font-mono font-semibold">{{ counts.variantExecuted }}</span>
        </span>
        <span v-if="counts.tied" class="text-content-muted">
          （持平明细：均命中 {{ counts.tiedHit }} · 均未命中 {{ counts.tiedMiss }}）
        </span>
      </div>
      <p class="text-xs text-content-secondary break-words" data-testid="comparison-scope">
        {{ report.executionScopeText }}
      </p>
      <p v-if="!report.countsAvailable" class="text-xs text-warning-content" data-testid="comparison-counts-unavailable">
        该报告未提供逐题/轮次结果，无法计算改善/退化/持平；仅展示已答数与分母问题。
      </p>
      <p v-if="report.meanNote" class="text-xs text-content-secondary" data-testid="comparison-mean-note">
        {{ report.meanNote }}
      </p>
    </section>

    <!-- 固定配置与单变量 -->
    <section class="rounded-card border border-line bg-surface p-4 space-y-3" data-testid="comparison-config">
      <div class="flex flex-wrap items-center gap-2">
        <h3 class="text-sm font-semibold text-content">固定配置与单变量核对</h3>
        <AppBadge size="sm" :variant="report.singleVariableOk ? 'success' : 'warning'">
          {{ report.singleVariableOk ? '单次仅改变一个实际生效变量' : '未满足单变量对照' }}
        </AppBadge>
        <AppBadge size="sm" :variant="report.fixedConsistent ? 'info' : 'warning'">
          {{ report.fixedConsistent ? '固定配置一致' : '固定配置不一致或缺失' }}
        </AppBadge>
        <AppBadge
          size="sm"
          :variant="report.fixedVerified ? 'success' : 'warning'"
          data-testid="comparison-fixed-verification"
          :data-status="report.fixedVerification"
        >
          固定证据：{{ report.fixedVerificationLabel }}
        </AppBadge>
      </div>
      <dl class="grid gap-2 sm:grid-cols-2 lg:grid-cols-3 text-xs">
        <div
          v-for="field in report.fixedFields"
          :key="field.key"
          class="rounded-control border border-line-subtle bg-surface-muted/40 px-3 py-2"
          :data-testid="`comparison-fixed-${field.key}`"
        >
          <dt class="text-content-muted">{{ field.label }}</dt>
          <dd class="font-mono break-all" :class="field.missing ? 'text-warning-content' : 'text-content'">
            {{ field.value }}
          </dd>
        </div>
      </dl>
      <div class="rounded-control border border-line bg-surface-muted/50 px-3 py-2 text-xs" data-testid="comparison-variable">
        <p class="text-content-muted">实际生效变量</p>
        <p class="mt-0.5 break-all">
          <span class="font-mono font-medium text-content">{{ report.variableName }}</span>
          <span class="mx-1 text-content-muted">：</span>
          <span class="font-mono">{{ report.variableBaseline }}</span>
          <span class="mx-1 text-content-muted">→</span>
          <span class="font-mono">{{ report.variableVariant }}</span>
        </p>
      </div>
    </section>

    <!-- 旧报告分母问题摘要（T19） -->
    <section
      v-if="report.legacy"
      class="rounded-card border border-warning-content/40 bg-warning-soft/60 p-4 space-y-2"
      data-testid="comparison-legacy-summary"
    >
      <h3 class="text-sm font-semibold text-content">旧报告分母与开关核查</h3>
      <div class="grid gap-2 sm:grid-cols-3 text-xs">
        <div class="rounded-control border border-line-subtle bg-surface/60 px-3 py-2" data-testid="comparison-legacy-answered-v1">
          <p class="text-content-muted">v1 已答 / 有效分母</p>
          <p class="font-mono font-semibold">{{ report.legacy.answeredV1 }}</p>
          <p class="text-content-muted">跳过 {{ report.legacy.skippedV1 }}</p>
        </div>
        <div class="rounded-control border border-line-subtle bg-surface/60 px-3 py-2" data-testid="comparison-legacy-answered-v2">
          <p class="text-content-muted">v2 已答 / 有效分母</p>
          <p class="font-mono font-semibold">{{ report.legacy.answeredV2 }}</p>
          <p class="text-content-muted">跳过 {{ report.legacy.skippedV2 }}</p>
        </div>
        <div class="rounded-control border border-line-subtle bg-surface/60 px-3 py-2" data-testid="comparison-legacy-difference">
          <p class="text-content-muted">观测差异（仅记录，不归因）</p>
          <p class="font-mono font-semibold">{{ report.legacy.observedDifferencePp || '未记录' }}pp</p>
          <p class="text-content-muted">因果归因：拒绝</p>
        </div>
      </div>
      <p class="text-xs text-warning-content" data-testid="comparison-legacy-denominator-issue">
        {{ report.legacy.denominatorIssue ? '分母问题：存在（只统计未跳过题，已答数与跳过数不一致）' : '分母问题：未发现' }}
      </p>
      <p v-if="report.legacy.requiredNextStep" class="text-xs text-content-secondary" data-testid="comparison-legacy-next-step">
        后续要求：{{ report.legacy.requiredNextStep }}
      </p>
    </section>

    <!-- 逐题对齐明细 -->
    <section class="rounded-card border border-line bg-surface p-4 space-y-3" data-testid="comparison-units">
      <h3 class="text-sm font-semibold text-content">逐题 / 轮次对齐明细</h3>
      <div v-if="report.units.length" class="overflow-x-auto">
        <table class="min-w-[720px] w-full text-left text-xs">
          <thead class="bg-surface-muted text-content-muted">
            <tr>
              <th scope="col" class="px-2 py-2 font-medium">题目</th>
              <th scope="col" class="px-2 py-2 font-medium whitespace-nowrap">轮次</th>
              <th scope="col" class="px-2 py-2 font-medium">基线结果</th>
              <th scope="col" class="px-2 py-2 font-medium">对照结果</th>
              <th scope="col" class="px-2 py-2 font-medium">差异</th>
              <th scope="col" class="px-2 py-2 font-medium">原因 / 说明</th>
              <th scope="col" class="px-2 py-2 font-medium">证据</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="unit in report.units"
              :key="unit.key"
              class="border-t border-line align-top"
              :class="unit.conflict || unit.delta === 'unexpected' ? 'bg-warning-soft/40' : ''"
              :data-testid="unitTestId(unit)"
              :data-question-id="unit.questionId"
              :data-round="unit.round"
              :data-delta="unit.delta"
              :data-conflict="unit.conflict ? 'true' : undefined"
              :data-planned="unit.planned === false ? 'false' : undefined"
            >
              <td class="px-2 py-2 font-mono break-all">{{ unit.questionId }}</td>
              <td class="px-2 py-2 font-mono whitespace-nowrap">第 {{ unit.round }} 轮</td>
              <td class="px-2 py-2">{{ outcomeLabel(unit.baselineOutcome) }}</td>
              <td class="px-2 py-2">{{ outcomeLabel(unit.variantOutcome) }}</td>
              <td class="px-2 py-2">
                <AppBadge size="sm" :variant="deltaVariant(unit.delta)">{{ unit.deltaLabel }}</AppBadge>
              </td>
              <td class="px-2 py-2 break-words text-content-secondary">{{ unit.reason }}</td>
              <td class="px-2 py-2 font-mono break-all text-content-muted">{{ unit.evidence || '未记录' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else class="text-sm text-content-muted" data-testid="comparison-units-empty">
        {{ report.sourceMode === 'legacy-reports'
          ? '旧报告未提供逐题/轮次结果，无法对齐；已拒绝因果归因。'
          : '报告未包含可对齐的逐题结果。' }}
      </p>
    </section>

    <p class="text-[11px] text-content-muted" data-testid="comparison-export-note">
      {{ report.exportNote }}
    </p>
  </div>
</template>
