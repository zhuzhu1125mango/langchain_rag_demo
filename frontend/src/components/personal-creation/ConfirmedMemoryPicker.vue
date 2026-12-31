<script setup lang="ts">
/**
 * B2b-04 已确认个人记忆 · 显式选择 / 使用范围预览 / 暂停与撤回联动。
 *
 * 关键口径：
 * - 默认不勾选任何记忆；只有用户显式勾选的 active 条目会进入本次生成范围；
 * - 未勾选条目、paused/withdrawn 条目、未确认候选均不会被带入；
 * - 暂停/撤回以服务端响应 + 重新拉取为准，成功后立即移出选择并标记不可用；
 * - 按账号代次隔离：切号/卸载使在途响应失效并清空选择与预览；
 * - 不声称数据库隔离；隐私与环境状态以服务端 /config/info 为准。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  getMemoryItem,
  listMemoryItems,
  memoryStatement,
  memoryVersionNumber,
  pauseMemoryItem,
  resumeMemoryItem,
  withdrawMemoryItem,
  normalizeMemoryError,
  type MemoryItem
} from '@/queries/personalMemory'

defineOptions({ name: 'ConfirmedMemoryPicker' })

const props = defineProps<{
  accountKey: string
  /** 服务端开关：false 明确关闭；null/true 可用（接口本身为真实 API）。 */
  enabled?: boolean | null
}>()

const emit = defineEmits<{
  (e: 'selection-change', items: MemoryItem[]): void
}>()

const items = ref<MemoryItem[]>([])
const detailsById = ref<Record<string, MemoryItem>>({})
const selectedIds = ref<string[]>([])
/** 本次会话内已暂停/撤回的条目（重新拉取的 active 列表不再包含它们）。 */
const unavailable = ref<Record<string, { status: string; message: string; item?: MemoryItem }>>({})
const loading = ref(false)
const actionBusyId = ref<string | null>(null)
const confirmingWithdrawId = ref<string | null>(null)
const errorMessage = ref('')
const actionMessage = ref('')

let loadSeq = 0
let disposed = false

const closed = computed(() => props.enabled === false)
const selectedItems = computed<MemoryItem[]>(() =>
  selectedIds.value
    .map((id) => detailsById.value[id] ?? items.value.find((item) => item.id === id))
    .filter((item): item is MemoryItem => !!item)
)

function emitSelection(): void {
  emit('selection-change', selectedItems.value.map((item) => JSON.parse(JSON.stringify(item)) as MemoryItem))
}

function resetState(): void {
  loadSeq += 1
  items.value = []
  detailsById.value = {}
  selectedIds.value = []
  unavailable.value = {}
  errorMessage.value = ''
  actionMessage.value = ''
  actionBusyId.value = null
  confirmingWithdrawId.value = null
  emitSelection()
}

watch(
  () => props.accountKey,
  () => {
    resetState()
    void loadItems()
  }
)

onBeforeUnmount(() => {
  disposed = true
  loadSeq += 1
})

async function loadItems(): Promise<void> {
  if (closed.value) return
  const seq = ++loadSeq
  loading.value = true
  errorMessage.value = ''
  try {
    const res = await listMemoryItems({ status: 'active', limit: 100 })
    if (disposed || seq !== loadSeq) return
    items.value = res.items
    const activeIds = new Set(res.items.map((item) => item.id))
    // 重新拉取校验：已不在 active 列表的选择（被暂停/撤回/他端变更）立即移除。
    selectedIds.value = selectedIds.value.filter((id) => activeIds.has(id))
    // 每次成功加载后同步一次选择（首次加载即向父组件明确 emit 空数组）。
    emitSelection()
  } catch (error) {
    if (disposed || seq !== loadSeq) return
    errorMessage.value = normalizeMemoryError(error).message || '已确认记忆加载失败，可稍后重试。'
  } finally {
    if (!disposed && seq === loadSeq) loading.value = false
  }
}

onMounted(loadItems)

async function ensureDetail(item: MemoryItem): Promise<void> {
  if (detailsById.value[item.id]) return
  try {
    const detail = await getMemoryItem(item.id)
    if (disposed) return
    detailsById.value = { ...detailsById.value, [item.id]: detail }
  } catch {
    // 详情（来源状态）失败不阻塞选择；列表摘要仍可展示。
  }
}

async function toggleSelect(item: MemoryItem, checked: boolean): Promise<void> {
  if (checked) {
    if (!selectedIds.value.includes(item.id)) selectedIds.value = [...selectedIds.value, item.id]
    void ensureDetail(item)
  } else {
    selectedIds.value = selectedIds.value.filter((id) => id !== item.id)
  }
  emitSelection()
}

function isSelected(id: string): boolean {
  return selectedIds.value.includes(id)
}

function sourcesOf(item: MemoryItem) {
  const detail = detailsById.value[item.id]
  return detail?.sources ?? item.sources ?? []
}

function formatTime(value?: string | null): string {
  if (!value) return '—'
  try {
    return new Date(value).toLocaleString('zh-CN', { hour12: false })
  } catch {
    return value
  }
}

function rangeText(item: MemoryItem): string {
  const version = item.current_version && typeof item.current_version === 'object' ? item.current_version : null
  if (!version) return '范围以服务端记录为准'
  const parts: string[] = []
  if (version.valid_from) parts.push(`生效自 ${formatTime(version.valid_from)}`)
  if (version.valid_to) parts.push(`至 ${formatTime(version.valid_to)}`)
  if (version.event_time) parts.push(`事件时间 ${formatTime(version.event_time)}`)
  return parts.length ? parts.join('；') : '未设置明确有效期'
}

async function runMutation(
  item: MemoryItem,
  kind: 'pause' | 'withdraw' | 'resume'
): Promise<void> {
  if (actionBusyId.value) return
  actionBusyId.value = item.id
  actionMessage.value = ''
  errorMessage.value = ''
  let targetItem = item
  // 恢复入口来自“不可用”区的精简记录；先拉详情取得权威 current_version，避免乐观锁 409。
  if (kind === 'resume' && memoryVersionNumber(targetItem) === null) {
    try {
      targetItem = await getMemoryItem(item.id)
    } catch {
      // 详情失败时仍尝试用现有信息提交，由后端 409/错误提示兜底。
    }
  }
  const expectedVersion = memoryVersionNumber(targetItem)
  try {
    let updated: MemoryItem
    if (kind === 'pause') {
      updated = await pauseMemoryItem(targetItem.id, { expectedVersion })
    } else if (kind === 'resume') {
      updated = await resumeMemoryItem(targetItem.id, { expectedVersion })
    } else {
      updated = await withdrawMemoryItem(targetItem.id, { expectedVersion, reason: 'user_requested' })
    }
    const status = updated.status || (kind === 'withdraw' ? 'withdrawn' : kind === 'pause' ? 'paused' : 'active')
    if (kind === 'resume') {
      const next = { ...unavailable.value }
      delete next[targetItem.id]
      unavailable.value = next
      actionMessage.value = '记忆已恢复为可用。'
    } else {
      unavailable.value = {
        ...unavailable.value,
        [targetItem.id]: {
          status,
          item: targetItem,
          message: kind === 'withdraw' ? '已撤回：本次选择已移除，后续生成不会使用该记忆。' : '已暂停：本次选择已移除，可在下方恢复。'
        }
      }
      selectedIds.value = selectedIds.value.filter((id) => id !== targetItem.id)
      actionMessage.value = kind === 'withdraw' ? '已撤回该记忆并从本次选择移除。' : '已暂停该记忆并从本次选择移除。'
    }
    confirmingWithdrawId.value = null
    emitSelection()
    // 重新拉取 active 列表，与服务端状态对齐。
    await loadItems()
  } catch (error) {
    errorMessage.value = normalizeMemoryError(error).message || '操作失败，请稍后重试。'
  } finally {
    actionBusyId.value = null
  }
}

function confirmWithdraw(item: MemoryItem): void {
  confirmingWithdrawId.value = item.id
}

function cancelWithdraw(): void {
  confirmingWithdrawId.value = null
}
</script>

<template>
  <section
    class="rounded-2xl border border-line bg-surface p-3 sm:p-4"
    data-testid="creation-real-memory-panel"
  >
    <div class="flex flex-wrap items-center gap-2">
      <h3 class="text-sm font-semibold text-content-strong">本次创作使用的已确认记忆（显式选择）</h3>
      <button
        v-if="!closed"
        type="button"
        class="ml-auto inline-flex min-h-9 items-center rounded-lg border border-line px-3 text-xs text-content hover:bg-surface-hover"
        data-testid="creation-real-memory-refresh"
        :disabled="loading"
        @click="loadItems"
      >
        {{ loading ? '加载中…' : '刷新记忆' }}
      </button>
    </div>

    <!-- 开关关闭 -->
    <div
      v-if="closed"
      class="mt-2 rounded-xl border border-dashed border-line bg-surface-muted px-3 py-3 text-xs text-content-secondary"
      data-testid="creation-real-memory-closed"
    >
      已确认记忆选择当前未开放（服务端开关关闭）。本次创作不会使用任何记忆，提纲、编辑与导出不受影响。
    </div>

    <template v-else>
      <p class="mt-1 text-[11px] leading-5 text-content-muted" data-testid="creation-real-memory-privacy">
        默认不勾选任何记忆；只有你显式勾选的已确认条目会进入本次生成范围。未勾选条目、已暂停/撤回条目以及未确认候选均不会被带入。记忆来源、更新时间与使用范围以服务端记录为准；前端不声明数据库隔离。
      </p>

      <p v-if="errorMessage" class="mt-2 rounded-xl border border-danger/30 bg-danger-soft px-3 py-2 text-xs text-danger-content" role="alert" data-testid="creation-real-memory-error">
        {{ errorMessage }}
      </p>
      <p v-if="actionMessage" class="mt-2 rounded-xl bg-info-soft px-3 py-2 text-xs text-primary-700" data-testid="creation-real-memory-action-message">
        {{ actionMessage }}
      </p>

      <div v-if="loading && items.length === 0" class="mt-3 text-xs text-content-muted" data-testid="creation-real-memory-loading">
        正在加载已确认记忆…
      </div>
      <div v-else-if="items.length === 0 && Object.keys(unavailable).length === 0" class="mt-3 rounded-xl border border-dashed border-line px-3 py-4 text-center text-xs text-content-muted" data-testid="creation-real-memory-empty">
        当前账号暂无已确认且可用的记忆条目；可先在记忆确认流程中确认候选事实。
      </div>

      <!-- 可选记忆列表 -->
      <div v-if="items.length" class="mt-3 grid gap-2" data-testid="creation-real-memory-list">
        <article
          v-for="item in items"
          :key="item.id"
          class="rounded-xl border border-line bg-paper p-3"
          :data-testid="`creation-real-memory-item-${item.id}`"
        >
          <div class="flex flex-wrap items-start gap-2">
            <label class="flex items-start gap-2 text-sm">
              <input
                type="checkbox"
                class="mt-1"
                :checked="isSelected(item.id)"
                :data-testid="`creation-real-memory-check-${item.id}`"
                :disabled="actionBusyId === item.id"
                @change="toggleSelect(item, ($event.target as HTMLInputElement).checked)"
              />
              <span class="min-w-0 flex-1">
                <span class="block font-medium text-content">{{ memoryStatement(item) }}</span>
                <span class="mt-1 block text-[11px] text-content-muted">
                  类型：{{ item.kind || 'memory' }} · 更新：{{ formatTime(item.updated_at) }} · 确认：{{ formatTime(item.confirmed_at) }}
                </span>
                <span class="mt-0.5 block text-[11px] text-content-muted">范围：{{ rangeText(item) }}</span>
                <span v-if="item.generation_eligible === false" class="mt-1 inline-block rounded-full bg-warning-soft px-2 py-0.5 text-[11px] text-warning-content" data-testid="creation-real-memory-ineligible">
                  当前不满足生成使用条件（{{ (item.eligibility_reasons || []).join('；') || '来源/有效期校验未通过' }}），仍可查看与管理
                </span>
                <span v-if="sourcesOf(item).length" class="mt-1 block text-[11px] text-content-secondary">
                  来源：
                  <span v-for="(source, index) in sourcesOf(item)" :key="index" class="mr-2">
                    {{ source.note_title || source.note_id || '未知来源' }}
                    <span v-if="source.lineage_status === 'needs_review'" class="rounded-full bg-warning-soft px-1.5 py-0.5 text-warning-content">待核对</span>
                  </span>
                </span>
              </span>
            </label>
          </div>

          <div class="mt-2 flex flex-wrap items-center gap-2 pl-7">
            <button
              type="button"
              class="inline-flex min-h-9 items-center rounded-lg border border-line px-3 text-xs text-content hover:bg-surface-hover disabled:opacity-40"
              :data-testid="`creation-real-memory-pause-${item.id}`"
              :disabled="actionBusyId === item.id"
              @click="runMutation(item, 'pause')"
            >暂停使用</button>
            <template v-if="confirmingWithdrawId === item.id">
              <button
                type="button"
                class="inline-flex min-h-9 items-center rounded-lg bg-danger px-3 text-xs font-semibold text-white disabled:opacity-40"
                :data-testid="`creation-real-memory-withdraw-confirm-${item.id}`"
                :disabled="actionBusyId === item.id"
                @click="runMutation(item, 'withdraw')"
              >确认撤回（本次选择移除）</button>
              <button
                type="button"
                class="inline-flex min-h-9 items-center rounded-lg border border-line px-3 text-xs text-content hover:bg-surface-hover"
                :data-testid="`creation-real-memory-withdraw-cancel-${item.id}`"
                @click="cancelWithdraw"
              >取消</button>
            </template>
            <button
              v-else
              type="button"
              class="inline-flex min-h-9 items-center rounded-lg border border-danger/50 px-3 text-xs text-danger-content hover:bg-danger-soft disabled:opacity-40"
              :data-testid="`creation-real-memory-withdraw-${item.id}`"
              :disabled="actionBusyId === item.id"
              @click="confirmWithdraw(item)"
            >撤回</button>
          </div>
        </article>
      </div>

      <!-- 本次已暂停/撤回（不可再选） -->
      <div v-if="Object.keys(unavailable).length" class="mt-3 grid gap-2" data-testid="creation-real-memory-unavailable">
        <article
          v-for="(info, id) in unavailable"
          :key="id"
          class="flex flex-wrap items-center gap-2 rounded-xl border border-dashed border-line bg-surface-muted px-3 py-2 text-xs text-content-secondary"
          :data-testid="`creation-real-memory-unavailable-item-${id}`"
        >
          <span class="rounded-full bg-surface-subtle px-2 py-0.5">{{ info.status === 'withdrawn' ? '已撤回' : '已暂停' }}</span>
          <span class="flex-1">{{ info.message }}</span>
          <button
            v-if="info.status === 'paused'"
            type="button"
            class="inline-flex min-h-8 items-center rounded-lg border border-line px-2 text-xs text-content hover:bg-surface-hover"
            :data-testid="`creation-real-memory-resume-${id}`"
            :disabled="actionBusyId === id"
            @click="runMutation(info.item ?? ({ id } as MemoryItem), 'resume')"
          >恢复</button>
        </article>
      </div>

      <!-- 使用范围预览 -->
      <div class="mt-3 rounded-xl border border-primary/30 bg-primary-50/40 p-3" data-testid="creation-real-memory-preview">
        <div class="flex items-center gap-2 text-sm font-semibold text-content-strong">
          本次使用范围预览
          <span class="rounded-full bg-surface-subtle px-2 py-0.5 text-xs text-content-secondary" data-testid="creation-real-memory-count">{{ selectedItems.length }} 条</span>
        </div>
        <p v-if="selectedItems.length === 0" class="mt-1 text-xs text-content-muted" data-testid="creation-real-memory-preview-empty">
          尚未选择任何记忆：本次生成不会使用记忆内容，也不会使用未确认候选。
        </p>
        <ul v-else class="mt-2 grid gap-1.5">
          <li
            v-for="item in selectedItems"
            :key="item.id"
            class="rounded-lg bg-surface px-2 py-1.5 text-xs"
            :data-testid="`creation-real-memory-preview-item-${item.id}`"
          >
            <span class="font-medium text-content">{{ memoryStatement(item) }}</span>
            <span class="mt-0.5 block text-[11px] text-content-muted">
              更新 {{ formatTime(item.updated_at) }} · {{ rangeText(item) }}
              <template v-if="sourcesOf(item).length">
                · 来源 {{ sourcesOf(item).map((s) => s.note_title || s.note_id || '未知').join('、') }}
              </template>
            </span>
          </li>
        </ul>
        <p class="mt-2 text-[11px] text-content-muted">
          仅以上显式勾选条目会进入本次生成；未勾选条目、未确认候选与已撤回/暂停条目均不使用。撤回或暂停后会立即从本预览移除。
        </p>
      </div>
    </template>
  </section>
</template>
