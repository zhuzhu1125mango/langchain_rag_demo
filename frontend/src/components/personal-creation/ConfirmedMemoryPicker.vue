<script setup lang="ts">
/**
 * B2b-04 已确认个人记忆 · 显式选择预览 / 范围预览 / 暂停与撤回联动。
 *
 * R16 收窄口径（重要）：
 * - 当前版本“仅预览与管理”：生成接口白名单尚不接收记忆 ID，勾选不会进入本次生成请求，
 *   页面任何文案都不得承诺勾选记忆会被本次生成使用；显式接入在独立后续 PR 完成
 *   （用户显式 ID+版本、幂等摘要、服务端归属/有效期/状态复核、提交前撤回复核）；
 * - 默认不勾选任何记忆；未勾选条目、paused/withdrawn 条目、未确认候选均不展示为已选；
 * - generation_eligible=false 的条目禁止勾选（禁用复选框并说明原因）；
 * - 暂停/撤回以服务端响应 + 重新拉取为准，成功后立即移出选择并标记不可用；
 * - 按账号代次 + 作品 ID 隔离：切号/换作品/卸载使在途响应失效并清空选择与预览；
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
  /** R16：当前作品 ID；变化即清空选择/预览并重新加载（父组件也可用 :key 强制重挂载）。 */
  writingId?: string | null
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
/** 用户手动展开/收起偏好；未操作时按当前实际记忆与确认项是否为空决定默认态。 */
const userCollapsed = ref<boolean | null>(null)

let loadSeq = 0
let disposed = false

const closed = computed(() => props.enabled === false)
const isEmptyMemoryState = computed(
  () =>
    !loading.value &&
    !errorMessage.value &&
    items.value.length === 0 &&
    Object.keys(unavailable.value).length === 0 &&
    selectedIds.value.length === 0
)
const isCollapsed = computed(() => userCollapsed.value ?? isEmptyMemoryState.value)

function togglePanel(): void {
  userCollapsed.value = !isCollapsed.value
}

/** R16：generation_eligible=false（或等价不可用标记）的条目禁止勾选，不能只提示。 */
function isEligible(item: MemoryItem): boolean {
  return item.generation_eligible !== false
}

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
  userCollapsed.value = null
  emitSelection()
}

watch(
  () => props.accountKey,
  () => {
    resetState()
    void loadItems()
  }
)

// R16：切换作品清空选择/预览并按新作品重新加载（记忆本身是账号级，列表可复用但选择不跨作品残留）。
watch(
  () => props.writingId,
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
    const eligibleIds = new Set(res.items.filter((item) => isEligible(item)).map((item) => item.id))
    // 重新拉取校验：已不在 active 列表（暂停/撤回/他端变更）或变为不可用的选择立即移除。
    selectedIds.value = selectedIds.value.filter((id) => activeIds.has(id) && eligibleIds.has(id))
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
  // R16：不可用条目（generation_eligible=false）即使被程序化触发也不得选中。
  if (checked && !isEligible(item)) return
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

/** P3C：记忆类型普通视图中文化；原始 kind 仅在条目技术详情中展示。 */
function memoryKindLabel(value?: string | null): string {
  const labels: Record<string, string> = {
    preference: '偏好',
    fact: '事实',
    event: '事件',
    summary: '摘要',
    note: '笔记'
  }
  if (!value) return '记忆'
  return labels[value] ?? '记忆'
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
          message: kind === 'withdraw' ? '已撤回：已从本次选择预览移除（当前版本仅预览，不会带入生成）。' : '已暂停：已从本次选择预览移除，可在下方恢复。'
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
    class="rounded-2xl border border-line bg-surface p-2.5 sm:p-4"
    data-testid="creation-real-memory-panel"
    data-mobile-compact="true"
  >
    <div class="flex flex-wrap items-start gap-2">
      <button
        v-if="!closed"
        type="button"
        class="inline-flex min-h-9 shrink-0 items-center rounded-lg border border-line px-2.5 text-xs text-content hover:bg-surface-hover"
        data-testid="creation-real-memory-toggle"
        :aria-expanded="!isCollapsed"
        aria-controls="creation-real-memory-body"
        @click="togglePanel"
      >
        <span aria-hidden="true">{{ isCollapsed ? '展开' : '收起' }}</span>
      </button>
      <div class="min-w-0 flex-1">
        <h3 class="text-sm font-semibold text-content-strong">已确认记忆 · 选择范围预览</h3>
        <p class="mt-0.5 text-xs font-medium text-content-secondary" data-testid="creation-real-memory-header-hint">
          仅预览，不参与生成
        </p>
      </div>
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
      已确认记忆选择预览当前未开放（服务端开关关闭）。当前版本生成接口本就不接收记忆参数，提纲、编辑与导出不受影响。
    </div>

    <div
      v-if="!closed && !isCollapsed"
      id="creation-real-memory-body"
      data-testid="creation-real-memory-body"
      data-responsive-layout="collapsible-stack"
    >
      <p class="mt-1 text-[11px] leading-5 text-content-muted" data-testid="creation-real-memory-privacy">
        <strong>当前版本仅提供记忆管理与选择范围预览，本次模拟生成不会使用任何记忆：</strong>生成请求参数尚不包含记忆 ID，勾选结果不会提交给生成接口，也不会影响生成内容；显式选择接入将在后续版本开放（届时以服务端归属、有效期、状态与撤回复核为准）。默认不勾选任何记忆；未勾选条目、已暂停/撤回条目以及未确认候选均不会被带入。记忆来源、更新时间与使用范围以服务端记录为准；前端不声明数据库隔离。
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
                :disabled="actionBusyId === item.id || !isEligible(item)"
                :title="isEligible(item) ? '' : '该记忆当前不满足生成使用条件，不可勾选'"
                @change="toggleSelect(item, ($event.target as HTMLInputElement).checked)"
              />
              <span class="min-w-0 flex-1">
                <span class="block font-medium text-content">{{ memoryStatement(item) }}</span>
                <span class="mt-1 block text-[11px] text-content-muted">
                  类型：{{ memoryKindLabel(item.kind) }} · 更新：{{ formatTime(item.updated_at) }} · 确认：{{ formatTime(item.confirmed_at) }}
                </span>
                <span class="mt-0.5 block text-[11px] text-content-muted">范围：{{ rangeText(item) }}</span>
                <span v-if="item.generation_eligible === false" class="mt-1 inline-block rounded-full bg-warning-soft px-2 py-0.5 text-[11px] text-warning-content" data-testid="creation-real-memory-ineligible">
                  不可勾选：当前不满足生成使用条件（{{ (item.eligibility_reasons || []).join('；') || '来源/有效期校验未通过' }}）；仍可查看、暂停或撤回管理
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

      <!-- 选择范围预览（R16：仅预览，不进入本次生成） -->
      <div class="mt-3 rounded-xl border border-primary/30 bg-primary-50/40 p-3" data-testid="creation-real-memory-preview">
        <div class="flex items-center gap-2 text-sm font-semibold text-content-strong">
          选择范围预览（仅预览，不会用于本次生成）
          <span class="rounded-full bg-surface-subtle px-2 py-0.5 text-xs text-content-secondary" data-testid="creation-real-memory-count">{{ selectedItems.length }} 条</span>
        </div>
        <p v-if="selectedItems.length === 0" class="mt-1 text-xs text-content-muted" data-testid="creation-real-memory-preview-empty">
          尚未勾选任何记忆。当前版本仅提供预览：本次生成不会使用记忆内容，也不会使用未确认候选。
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
        <p class="mt-2 text-[11px] text-content-muted" data-testid="creation-real-memory-preview-disclaimer">
          以上勾选仅用于本地选择范围预览与管理，<strong>不会进入本次生成请求</strong>（生成接口当前不接收记忆 ID）；未勾选条目、未确认候选与已撤回/暂停条目均不使用。撤回或暂停后会立即从本预览移除。后续版本接入时将以服务端复核结果为准。
        </p>
      </div>
    </div>
  </section>
</template>
