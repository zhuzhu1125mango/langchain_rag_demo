<template>
  <div class="flex flex-col gap-3" data-testid="report-check-list">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div
        class="inline-flex rounded-control bg-surface-subtle p-0.5"
        role="group"
        aria-label="检查项范围"
        data-testid="scope-filter"
      >
        <button
          type="button"
          class="min-h-9 sm:min-h-8 px-3 rounded-control text-xs font-medium transition-colors duration-[var(--motion-fast)] focus:outline-none"
          :class="
            filter === 'all'
              ? 'bg-surface text-content shadow-card'
              : 'text-content-muted hover:text-content'
          "
          :aria-pressed="filter === 'all'"
          data-testid="filter-all"
          @click="emit('update:filter', 'all')"
        >
          全部 {{ totalCount }}
        </button>
        <button
          type="button"
          class="min-h-9 sm:min-h-8 px-3 rounded-control text-xs font-medium transition-colors duration-[var(--motion-fast)] focus:outline-none"
          :class="
            filter === 'pending'
              ? 'bg-surface text-content shadow-card'
              : 'text-content-muted hover:text-content'
          "
          :aria-pressed="filter === 'pending'"
          data-testid="filter-pending"
          @click="emit('update:filter', 'pending')"
        >
          待核实 {{ pendingCount }}
        </button>
      </div>
      <p class="text-[11px] text-content-muted" data-testid="list-summary">
        共 {{ totalCount }} 项 · 存在分歧 {{ totals.issue }} · 未知 {{ totals.unknown }}
      </p>
    </div>

    <p
      v-if="!hasVisibleCheck"
      class="rounded-control border border-line bg-surface-subtle px-3 py-4 text-sm text-content-muted"
      data-testid="list-empty"
    >
      当前范围没有检查项，可切换到「全部」查看全部检查结果。
    </p>

    <div
      v-for="group in visibleGroups"
      :key="group.key"
      class="rounded-control border border-line-subtle px-3 py-2.5"
      :data-testid="`group-${group.key}`"
    >
      <div class="flex flex-wrap items-center justify-between gap-1.5">
        <p class="text-xs font-medium text-content-secondary">
          {{ group.label
          }}<span v-if="!group.provided" class="text-content-muted">（未提供）</span>
        </p>
        <span v-if="group.provided" class="text-[11px] text-content-muted">
          {{ groupCountsText(group.summary) }}
        </span>
      </div>

      <p v-if="!group.provided" class="mt-1 text-xs text-content-muted">（未提供）</p>
      <ul v-else-if="group.visibleChecks.length" class="mt-1.5 space-y-1">
        <li v-for="check in group.visibleChecks" :key="check.key">
          <button
            type="button"
            class="w-full text-left rounded-control border px-2.5 py-2 min-h-11 transition-colors duration-[var(--motion-fast)] focus:outline-none"
            :class="
              selectedKey === check.key
                ? 'border-primary-500 bg-info-soft'
                : 'border-transparent hover:bg-surface-hover'
            "
            :data-testid="`check-item-${group.key}-${check.id}`"
            :data-check-key="check.key"
            :data-selected="selectedKey === check.key ? 'true' : 'false'"
            :aria-current="selectedKey === check.key ? 'true' : undefined"
            @click="emit('select', check)"
          >
            <span class="flex flex-wrap items-center gap-1.5">
              <AppStatusBadge :status="check.status" domain="check" />
              <span class="text-sm font-medium text-content break-all">{{ check.id }}</span>
              <span v-if="check.title" class="text-xs text-content-muted break-all"
                >「{{ check.title }}」</span
              >
            </span>
            <span class="mt-1 block text-xs text-content-secondary break-words">{{
              check.summary
            }}</span>
          </button>
        </li>
      </ul>
      <p
        v-else-if="filter === 'pending'"
        class="mt-1 text-xs text-content-muted"
        data-testid="group-no-pending"
      >
        无待核实项
      </p>
      <p v-else class="mt-1 text-xs text-content-muted">（无检查项）</p>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 项目交接 · 检查项列表（VIS-6A）。
 *
 * - 展示「全部 / 待核实」两种范围；待核实 = issue + unknown；
 * - 每个检查项是真实按钮，点击后由父级按「报告身份 + 检查标识」更新右侧详情；
 * - 状态使用 AppStatusBadge（中文标签 + 图标，颜色非唯一信号）；
 * - 未提供的检查组保留分组占位（如运行证据 / 交接记录缺失）。
 */
import { computed } from 'vue'
import { AppStatusBadge } from '@/components/ui'
import type { ReportCheckGroup, ReportCheckItem } from '@/utils/projectReport'

type ScopeFilter = 'all' | 'pending'

const props = defineProps<{
  groups: ReportCheckGroup[]
  filter: ScopeFilter
  selectedKey: string
  totals: { ok: number; issue: number; unknown: number; skipped: number }
  pendingCount: number
}>()

const emit = defineEmits<{
  (e: 'select', check: ReportCheckItem): void
  (e: 'update:filter', value: ScopeFilter): void
}>()

function isPending(check: ReportCheckItem): boolean {
  return check.status === 'issue' || check.status === 'unknown'
}

const totalCount = computed(() =>
  props.groups.reduce((sum, group) => sum + group.checks.length, 0)
)

const visibleGroups = computed(() =>
  props.groups.map((group) => ({
    ...group,
    visibleChecks:
      props.filter === 'pending' ? group.checks.filter(isPending) : group.checks,
  }))
)

const hasVisibleCheck = computed(() =>
  visibleGroups.value.some((group) => group.visibleChecks.length > 0)
)

function groupCountsText(summary: ReportCheckGroup['summary']): string {
  const parts: string[] = []
  if (summary.issue) parts.push(`存在分歧 ${summary.issue}`)
  if (summary.unknown) parts.push(`未知 ${summary.unknown}`)
  if (summary.skipped) parts.push(`已跳过 ${summary.skipped}`)
  if (summary.ok) parts.push(`已核实 ${summary.ok}`)
  return parts.length ? parts.join(' · ') : '无检查项'
}
</script>
