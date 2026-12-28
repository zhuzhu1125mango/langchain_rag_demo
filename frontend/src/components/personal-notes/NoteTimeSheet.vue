<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="fixed inset-0 z-[60] flex items-end justify-center bg-black/35 p-0 sm:p-4"
      data-testid="note-time-sheet-backdrop"
      @click.self="requestClose"
    >
      <section
        ref="sheetEl"
        role="dialog"
        aria-modal="true"
        aria-labelledby="note-time-sheet-title"
        data-testid="note-time-sheet"
        tabindex="-1"
        class="w-full max-w-[520px] max-h-[86vh] overflow-y-auto rounded-t-[22px] sm:rounded-2xl border border-line bg-surface p-4 sm:p-5 shadow-2xl"
        @keydown="onSheetKeydown"
      >
        <div class="flex items-center justify-between gap-3 mb-3">
          <h2 id="note-time-sheet-title" class="text-base font-semibold text-content">时间、时区与标签</h2>
          <button
            type="button"
            class="inline-flex min-h-11 items-center rounded-lg px-3 text-sm text-content-secondary hover:bg-surface-hover"
            data-testid="note-time-sheet-close"
            @click="requestClose"
          >
            完成
          </button>
        </div>
        <div class="grid gap-3 sm:grid-cols-2">
          <label class="grid gap-1.5 text-xs text-content-muted">
            事件时间（{{ timezone }}）
            <input
              ref="firstFieldRef"
              v-model="wallTime"
              type="datetime-local"
              data-testid="note-time-sheet-time"
              class="min-h-11 w-full min-w-0 rounded-xl border border-line-control bg-surface px-3 py-2 text-sm text-content focus:outline-none focus:ring-2 focus:ring-focus/40"
            />
          </label>
          <label class="grid gap-1.5 text-xs text-content-muted">
            IANA 时区
            <select
              v-model="tz"
              data-testid="note-time-sheet-tz"
              class="min-h-11 w-full min-w-0 rounded-xl border border-line-control bg-surface px-3 py-2 text-sm text-content focus:outline-none focus:ring-2 focus:ring-focus/40"
            >
              <option v-for="zone in timezoneList" :key="zone" :value="zone">{{ zone }}</option>
            </select>
          </label>
        </div>
        <label class="mt-3 grid gap-1.5 text-xs text-content-muted">
          标签（可选，逗号分隔）
          <input
            v-model="tagsInput"
            type="text"
            maxlength="600"
            placeholder="例如：周记, 复盘"
            data-testid="note-time-sheet-tags"
            class="min-h-11 w-full min-w-0 rounded-xl border border-line-control bg-surface px-3 py-2 text-sm text-content focus:outline-none focus:ring-2 focus:ring-focus/40"
          />
        </label>
        <p class="mt-3 text-xs leading-relaxed text-content-muted">
          默认自动使用当前时刻与设备时区；补记只修改事件时间，不会改动写入时间。Esc 关闭并返回原位置。
        </p>
        <div class="mt-4 flex flex-wrap items-center justify-end gap-2">
          <button
            type="button"
            class="inline-flex min-h-11 items-center rounded-xl border border-line px-4 text-sm text-content-secondary hover:bg-surface-hover"
            data-testid="note-time-sheet-cancel"
            @click="requestClose"
          >
            取消
          </button>
          <button
            type="button"
            class="inline-flex min-h-11 items-center rounded-xl bg-primary-500 px-4 text-sm font-semibold text-white hover:opacity-95"
            data-testid="note-time-sheet-apply"
            @click="apply"
          >
            应用时间设置
          </button>
        </div>
      </section>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
/**
 * 底部面板（时间/时区/标签）：键盘可操作、Tab 焦点圈定、Esc 关闭、关闭后焦点返回触发按钮。
 * 不直接保存随笔；仅把用户选择的墙钟时间 + IANA 时区转换为 UTC 瞬时后回传父组件。
 */
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { formatTagsInput, isoToWallTime, parseTagsInput, wallTimeToUtcIso } from '@/utils/personalNotes'

const props = defineProps<{
  open: boolean
  eventTimeIso: string
  timezone: string
  tags: string[]
}>()

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'apply', value: { eventTimeIso: string; timezone: string; tags: string[] }): void
}>()

const sheetEl = ref<HTMLElement | null>(null)
const firstFieldRef = ref<HTMLInputElement | null>(null)
const wallTime = ref('')
const tz = ref('UTC')
const tagsInput = ref('')
let previousFocus: HTMLElement | null = null
let previousOverflow = ''

const BASE_TIMEZONES = [
  'Asia/Shanghai',
  'America/Los_Angeles',
  'America/New_York',
  'Europe/London',
  'Asia/Tokyo',
  'UTC'
]
const timezoneList = computed(() => {
  const selected = tz.value
  return selected && !BASE_TIMEZONES.includes(selected) ? [selected, ...BASE_TIMEZONES] : BASE_TIMEZONES
})

function focusableNodes(): HTMLElement[] {
  const root = sheetEl.value
  if (!root) return []
  return Array.from(
    root.querySelectorAll<HTMLElement>(
      'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [href], [tabindex]:not([tabindex="-1"])'
    )
  ).filter((el) => {
    const style = window.getComputedStyle(el)
    return style.display !== 'none' && style.visibility !== 'hidden'
  })
}

function requestClose(): void {
  emit('close')
}

function apply(): void {
  const iso = wallTime.value ? wallTimeToUtcIso(wallTime.value, tz.value) : props.eventTimeIso
  emit('apply', { eventTimeIso: iso, timezone: tz.value, tags: parseTagsInput(tagsInput.value) })
  emit('close')
}

function onSheetKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    event.preventDefault()
    event.stopPropagation()
    requestClose()
    return
  }
  if (event.key !== 'Tab') return
  const nodes = focusableNodes()
  if (!nodes.length) {
    event.preventDefault()
    sheetEl.value?.focus()
    return
  }
  const first = nodes[0] as HTMLElement
  const last = nodes[nodes.length - 1] as HTMLElement
  if (!first || !last) {
    event.preventDefault()
    return
  }
  const active = document.activeElement as HTMLElement | null
  if (event.shiftKey) {
    if (active === first || !sheetEl.value?.contains(active)) {
      event.preventDefault()
      last.focus()
    }
  } else if (active === last) {
    event.preventDefault()
    first.focus()
  }
}

function onDocumentKeydown(event: KeyboardEvent): void {
  if (!props.open) return
  if (event.key === 'Escape') {
    event.preventDefault()
    requestClose()
  }
}

watch(
  () => props.open,
  async (open) => {
    if (open) {
      previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null
      previousOverflow = document.body.style.overflow
      document.body.style.overflow = 'hidden'
      wallTime.value = isoToWallTime(props.eventTimeIso, props.timezone)
      tz.value = props.timezone || 'UTC'
      tagsInput.value = formatTagsInput(props.tags)
      document.addEventListener('keydown', onDocumentKeydown)
      await nextTick()
      firstFieldRef.value?.focus()
    } else {
      document.removeEventListener('keydown', onDocumentKeydown)
      document.body.style.overflow = previousOverflow
      const target = previousFocus
      previousFocus = null
      window.setTimeout(() => {
        if (target && document.contains(target)) target.focus()
      }, 0)
    }
  },
  { immediate: true }
)

onBeforeUnmount(() => {
  document.removeEventListener('keydown', onDocumentKeydown)
  if (props.open) document.body.style.overflow = previousOverflow
})
</script>
