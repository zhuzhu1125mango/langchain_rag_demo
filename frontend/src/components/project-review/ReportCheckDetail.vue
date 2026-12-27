<template>
  <AppCard padding="md" data-testid="check-detail" class="min-w-0">
    <template v-if="!check">
      <div class="flex flex-wrap items-start justify-between gap-2">
        <div class="min-w-0">
          <p class="text-sm font-medium text-content" data-testid="detail-empty-title">
            {{ emptyMessage }}
          </p>
          <p class="mt-1 text-xs text-content-muted">
            报告中的检查项会在这里展示结论、对照值与关联证据。
          </p>
        </div>
        <AppButton
          v-if="isNarrow"
          variant="secondary"
          size="sm"
          data-testid="back-to-list"
          @click="emit('back')"
        >
          返回检查项
        </AppButton>
      </div>
      <section class="mt-4" data-testid="evidence-list">
        <p class="text-xs font-medium text-content-secondary">本项证据</p>
        <p class="mt-1.5 text-sm text-content-muted">报告未包含检查证据条目</p>
      </section>
    </template>

    <template v-else>
      <div class="flex flex-wrap items-start justify-between gap-2">
        <div class="min-w-0">
          <div class="flex flex-wrap items-center gap-2">
            <AppStatusBadge :status="check.status" domain="check" />
            <span class="text-xs text-content-muted">{{ check.group }}</span>
          </div>
          <h3
            tabindex="-1"
            class="mt-1 text-base font-semibold text-content break-all focus:outline-none"
            data-testid="detail-heading"
          >
            {{ check.id
            }}<span v-if="check.title" class="font-medium text-content-secondary"
              >「{{ check.title }}」</span
            >
          </h3>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <AppButton
            v-if="canReturn"
            variant="secondary"
            size="sm"
            data-testid="return-from-evidence"
            @click="emit('return')"
          >
            返回上一位置
          </AppButton>
          <AppButton
            v-if="isNarrow"
            variant="secondary"
            size="sm"
            data-testid="back-to-list"
            @click="emit('back')"
          >
            返回检查项
          </AppButton>
        </div>
      </div>

      <section class="mt-4 space-y-2" data-testid="check-conclusion">
        <p class="text-xs text-content-muted">当前结论</p>
        <p class="text-sm text-content break-words" data-testid="check-summary">
          {{ check.summary }}
        </p>
        <p
          v-if="check.reason"
          class="text-xs text-warning-content break-words"
          data-testid="check-reason"
        >
          异常原因：{{ check.reasonLabel }}
          <code
            v-if="check.reasonLabel !== check.reason"
            class="ml-1 text-[11px] bg-surface-subtle text-content-muted px-1 py-0.5 rounded break-all"
            >{{ check.reason }}</code
          >
        </p>
        <p
          v-if="check.next"
          class="text-xs text-content-secondary break-words"
          data-testid="check-next"
        >
          下一步：{{ check.next }}
        </p>

        <div v-if="check.extraLines.length" class="pt-1">
          <ul class="space-y-0.5" data-testid="check-extra-lines">
            <li
              v-for="(line, lineIndex) in visibleExtraLines"
              :key="`${lineIndex}-${line}`"
              class="text-xs text-content-muted break-words"
            >
              {{ line }}
            </li>
          </ul>
          <div
            v-if="check.extraTotal > EXTRA_PAGE_SIZE"
            class="mt-1.5 flex flex-wrap items-center gap-2 text-xs text-content-muted"
            data-testid="extra-pager"
          >
            <AppButton
              variant="secondary"
              size="sm"
              :disabled="extraPage <= 0"
              data-testid="extra-prev"
              @click="emit('change-extra-page', -1)"
            >
              上一页
            </AppButton>
            <span>
              第 {{ extraPage + 1 }} / {{ extraPageCount }} 页（共 {{ check.extraTotal }} 条）
            </span>
            <AppButton
              variant="secondary"
              size="sm"
              :disabled="extraPage >= extraPageCount - 1"
              data-testid="extra-next"
              @click="emit('change-extra-page', 1)"
            >
              下一页
            </AppButton>
          </div>
        </div>
      </section>

      <section
        v-if="check.comparison"
        class="mt-4 rounded-control border border-line bg-surface px-3 py-3"
        data-testid="comparison"
      >
        <p class="text-xs font-medium text-content-secondary">{{ check.comparison.title }}</p>
        <p
          v-if="check.comparison.comparable !== true"
          class="mt-1 text-xs text-warning-content break-words"
          data-testid="comparison-notice"
        >
          {{ check.comparison.notice }}
        </p>
        <dl class="mt-2 grid grid-cols-1 sm:grid-cols-2 gap-2">
          <div class="rounded-control bg-surface-subtle px-3 py-2">
            <dt class="text-[11px] text-content-muted">{{ check.comparison.declaredLabel }}</dt>
            <dd
              class="mt-0.5 text-sm font-semibold text-content tabular-nums break-all"
              data-testid="comparison-declared"
            >
              {{ check.comparison.declaredValue }}
            </dd>
          </div>
          <div class="rounded-control bg-surface-subtle px-3 py-2">
            <dt class="text-[11px] text-content-muted">{{ check.comparison.observedLabel }}</dt>
            <dd
              class="mt-0.5 text-sm font-semibold text-content tabular-nums break-all"
              data-testid="comparison-observed"
            >
              {{ check.comparison.observedValue }}
            </dd>
          </div>
        </dl>
        <p
          v-if="check.comparison.comparable === true"
          class="mt-2 text-xs break-words"
          :class="check.comparison.conflict ? 'text-warning-content' : 'text-success-content'"
          data-testid="comparison-result"
        >
          {{ check.comparison.notice }}
        </p>
      </section>

      <section
        v-if="check.facts.length || check.versionFacts.length"
        class="mt-4"
        data-testid="check-facts"
      >
        <p class="mb-1.5 text-xs font-medium text-content-secondary">关键事实</p>
        <dl class="grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-1.5 text-xs">
          <div
            v-for="fact in check.facts"
            :key="`f-${fact.label}`"
            class="flex flex-wrap gap-1 min-w-0"
          >
            <dt class="text-content-muted">{{ factLabel(fact.label) }}</dt>
            <dd class="text-content-secondary break-all">{{ displayValue(fact.value) }}</dd>
          </div>
          <div
            v-for="fact in check.versionFacts"
            :key="`v-${fact.label}`"
            class="flex flex-wrap gap-1 min-w-0"
          >
            <dt class="text-content-muted">{{ factLabel(fact.label) }}</dt>
            <dd class="text-content-secondary break-all">{{ displayValue(fact.value) }}</dd>
          </div>
        </dl>
      </section>

      <section class="mt-4" data-testid="evidence-list">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <p class="text-xs font-medium text-content-secondary">
            本项证据（第 {{ evidencePage + 1 }} / {{ evidencePageCount }} 页，共
            {{ check.evidenceTotal }} 条）
          </p>
          <div
            v-if="evidencePageCount > 1"
            class="flex flex-wrap items-center gap-2 text-xs text-content-muted"
            data-testid="evidence-pager"
          >
            <AppButton
              variant="secondary"
              size="sm"
              :disabled="evidencePage <= 0"
              data-testid="evidence-prev"
              @click="emit('change-evidence-page', -1)"
            >
              上一页
            </AppButton>
            <AppButton
              variant="secondary"
              size="sm"
              :disabled="evidencePage >= evidencePageCount - 1"
              data-testid="evidence-next"
              @click="emit('change-evidence-page', 1)"
            >
              下一页
            </AppButton>
          </div>
        </div>
        <ul v-if="visibleEvidence.length" class="mt-2 space-y-2">
          <li
            v-for="item in visibleEvidence"
            :key="item.id"
            :id="`evidence-item-${item.id}`"
            :data-testid="`evidence-item-${item.id}`"
            :data-evidence-id="item.id"
            :data-located="locatedEvidenceId === item.id ? 'true' : undefined"
            class="rounded-control border px-3 py-2 text-xs transition-colors duration-[var(--motion-base)]"
            :class="
              locatedEvidenceId === item.id
                ? 'evidence-located border-primary-500 bg-info-soft'
                : 'border-line-subtle bg-surface-subtle/40'
            "
          >
            <div class="flex flex-wrap items-center gap-1.5">
              <AppBadge variant="info">{{ evidenceKindLabel(item.kind) }}</AppBadge>
              <span class="font-medium text-content-secondary break-all">{{ item.id }}</span>
              <code class="text-[11px] text-content-muted bg-surface-subtle px-1 py-0.5 rounded break-all">{{
                item.locator
              }}</code>
              <AppButton
                variant="ghost"
                size="xs"
                class="ml-auto"
                :data-testid="`locate-evidence-${item.id}`"
                :aria-label="`定位证据 ${item.id}`"
                @click="emit('locate', { id: item.id })"
              >
                定位
              </AppButton>
            </div>
            <p class="mt-1 text-content-secondary break-words">{{ item.detail }}</p>
          </li>
        </ul>
        <p v-else class="mt-1.5 text-sm text-content-muted">报告未包含检查证据条目</p>
      </section>
    </template>
  </AppCard>
</template>

<script setup lang="ts">
/**
 * 项目交接 · 检查项详情（VIS-6A/B）。
 *
 * - 当前结论、异常原因（中文 + 原始码）、下一步、记录分页；
 * - 配置声明与观察值两列对照（不可直接比较时先说明原因）；
 * - 本项关联证据保留完整索引并按 20 条/页分页展示（定位目标自动翻到所在页并高亮）；
 * - 证据条目支持「定位」高亮；支持返回检查项列表或返回上一跳转位置。
 */
import { AppBadge, AppButton, AppCard, AppStatusBadge } from '@/components/ui'
import {
  EXTRA_PAGE_SIZE,
  displayValue,
  evidenceKindLabel,
  factLabel,
  type ReportCheckItem,
  type ReportEvidenceItem,
} from '@/utils/projectReport'

defineProps<{
  check: ReportCheckItem | null
  emptyMessage: string
  isNarrow: boolean
  locatedEvidenceId: string
  canReturn: boolean
  extraPage: number
  extraPageCount: number
  visibleExtraLines: string[]
  visibleEvidence: ReportEvidenceItem[]
  evidencePage: number
  evidencePageCount: number
}>()

const emit = defineEmits<{
  (e: 'back'): void
  (e: 'change-extra-page', delta: number): void
  (e: 'change-evidence-page', delta: number): void
  (e: 'locate', payload: { id: string }): void
  (e: 'return'): void
}>()
</script>
