<script setup lang="ts">
/**
 * P1-03 素材选集预览/选集导出与七天试用自记面板。
 *
 * 一致性保证：预览参数或排除项变化立即标记 previewDirty 并防抖刷新预览；导出按钮在
 * previewDirty/预览中禁用，导出请求体直接复用「最后一次成功预览」的原始请求快照，
 * 确保界面看到的预览与导出的素材 100% 同一批次参数。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  downloadMaterialSelectionExport,
  normalizePersonalNotesError,
  previewPersonalNoteMaterials,
  type MaterialPreviewResponse,
  type MaterialSelectionExportParams,
  type MaterialSelectionParams
} from '@/queries/personalNotes'
import { authScope, captureAuthScope, isAuthScopeCurrent, type AuthScopeSnapshot } from '@/utils/authScope'
import {
  TRIAL_DROP_REASONS,
  TRIAL_JOURNAL_EVENT,
  buildTrialJournalCsv,
  buildTrialJournalExportJson,
  daySummary,
  isVolatileJournalStorage,
  loadTrialJournalMerged,
  localDateKey,
  resolveTrialJournalStorage,
  saveManualTrialDay,
  trialJournalKey,
  type TrialJournal
} from '@/utils/trialJournal' 

const emit = defineEmits<{
  (e: 'exported', payload: { scope: 'selection'; format: 'json' | 'markdown'; itemCount: number; selectionSha256: string }): void
}>()

const open = ref(false)
const activeTab = ref<'selection' | 'trial'>('selection')
const toggleBtnRef = ref<HTMLButtonElement | null>(null)
const panelHeadingRef = ref<HTMLHeadingElement | null>(null)
const exportStatusRef = ref<HTMLParagraphElement | null>(null)

// ---------------- 筛选状态 ----------------
function localDefaultTz(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'Asia/Shanghai'
  } catch {
    return 'Asia/Shanghai'
  }
}

const tzInput = ref(localDefaultTz())
const dateMode = ref<'all' | 'day' | 'range'>('all')
const dayDate = ref('')
const fromDate = ref('')
const toDate = ref('')
const tagDraft = ref('')
const filterTags = ref<string[]>([])
const tagMode = ref<'any' | 'all'>('any')
const qInput = ref('')
const excludedIds = ref<string[]>([])

// ---------------- 预览与一致性状态 ----------------
const preview = ref<MaterialPreviewResponse | null>(null)
const previewLoading = ref(false)
const previewDirty = ref(false)
const previewConfirmed = ref(false)
const previewError = ref('')
let lastPreviewBodyRaw = ''
let previewSeq = 0
let previewTimer: ReturnType<typeof setTimeout> | null = null
let previewAbort: AbortController | null = null
let unmounted = false

function nextDayDateStr(dateText: string): string | undefined {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(dateText)) return undefined
  // 9999-12-31 无次日可表示（Date.UTC 会溢出成 10000 年，slice 后是非法日期串）；
  // 与后端一致按开放上界处理：不传 to
  if (dateText === '9999-12-31') return undefined
  const [y = 0, m = 1, d = 1] = dateText.split('-').map(Number)
  const dt = new Date(Date.UTC(y, m - 1, d + 1))
  return dt.toISOString().slice(0, 10)
}

function buildRequestBody(): MaterialSelectionParams {
  const body: MaterialSelectionParams = {
    timezone: tzInput.value.trim() || 'UTC',
    order: 'asc'
  }
  if (dateMode.value === 'day' && dayDate.value) {
    body.date = dayDate.value
  } else if (dateMode.value === 'range') {
    if (fromDate.value) body.from = fromDate.value
    // 界面语义是「结束日期包含当天」→ 传次日 00:00 半开上界
    const endExclusive = nextDayDateStr(toDate.value)
    if (endExclusive) body.to = endExclusive
  }
  if (filterTags.value.length) {
    body.tags = [...filterTags.value]
    body.tag_mode = tagMode.value
  }
  if (qInput.value.trim()) body.q = qInput.value.trim()
  if (excludedIds.value.length) body.exclude_note_ids = [...excludedIds.value].sort()
  return body
}

function isPreviewCommitValid(seq: number, bodyRaw: string, authSnap: AuthScopeSnapshot): boolean {
  return (
    !unmounted &&
    open.value &&
    seq === previewSeq &&
    isAuthScopeCurrent(authSnap) &&
    JSON.stringify(buildRequestBody()) === bodyRaw
  )
}

async function loadPreviewNow(): Promise<void> {
  if (!open.value || unmounted) return
  if (previewTimer) {
    clearTimeout(previewTimer)
    previewTimer = null
  }
  const seq = ++previewSeq
  const body = buildRequestBody()
  const bodyRaw = JSON.stringify(body)
  const authSnap = captureAuthScope()
  if (previewAbort) previewAbort.abort()
  const ctrl = new AbortController()
  previewAbort = ctrl
  previewLoading.value = true
  previewError.value = ''
  previewDirty.value = true
  previewConfirmed.value = false
  try {
    const res = await previewPersonalNoteMaterials(body, ctrl.signal)
    if (!isPreviewCommitValid(seq, bodyRaw, authSnap)) return
    preview.value = res
    lastPreviewBodyRaw = bodyRaw
    previewDirty.value = false
    previewConfirmed.value = true
  } catch (error) {
    if (!isPreviewCommitValid(seq, bodyRaw, authSnap)) return
    previewError.value = normalizePersonalNotesError(error).message
    // 新预览失败：旧预览不得恢复可导出状态
    previewDirty.value = true
    previewConfirmed.value = false
  } finally {
    if (seq === previewSeq) previewLoading.value = false
    if (previewAbort === ctrl) previewAbort = null
  }
}

function schedulePreview(): void {
  // 条件变化当下立即失效在途请求与预览确认态（不等防抖计时器触发）
  previewSeq += 1
  previewDirty.value = true
  previewConfirmed.value = false
  previewError.value = ''
  selectionExportError.value = ''
  if (previewTimer) clearTimeout(previewTimer)
  if (previewAbort) {
    previewAbort.abort()
    previewAbort = null
  }
  if (!open.value) return
  previewTimer = setTimeout(() => {
    previewTimer = null
    void loadPreviewNow()
  }, 200)
}

function openPanel(): void {
  open.value = true
  refreshTodayKey(true)
  previewDirty.value = true
  previewConfirmed.value = false
  void nextTick(() => {
    panelHeadingRef.value?.focus()
    if (window.innerWidth < 768 && panelHeadingRef.value && typeof panelHeadingRef.value.scrollIntoView === 'function') {
      panelHeadingRef.value.scrollIntoView({ block: 'start', behavior: 'smooth' })
    }
  })
  void loadPreviewNow()
}

function closePanel(): void {
  open.value = false
  previewSeq += 1
  previewConfirmed.value = false
  if (previewTimer) {
    clearTimeout(previewTimer)
    previewTimer = null
  }
  if (previewAbort) {
    previewAbort.abort()
    previewAbort = null
  }
  // B2a：收起面板（按钮收起或 Esc）即结束本次导出上下文——旧导出令牌立即失效、
  // 中止在途请求并复位导出状态。迟到响应零下载、零成功提示、零 exported 事件
  abortAllExports()
  exportingSelection.value = false
  void nextTick(() => toggleBtnRef.value?.focus())
}

function onKeydown(e: KeyboardEvent): void {
  if (e.key === 'Escape' && open.value) {
    e.stopPropagation()
    closePanel()
  }
}

function onFieldFocus(e: FocusEvent): void {
  if (window.innerWidth >= 768) return
  const el = e.target as HTMLElement | null
  if (el && typeof el.scrollIntoView === 'function') {
    el.scrollIntoView({ block: 'center', behavior: 'smooth' })
  }
}

function addTag(): void {
  const t = tagDraft.value.trim()
  if (t && !filterTags.value.includes(t)) {
    filterTags.value = [...filterTags.value, t]
  }
  tagDraft.value = ''
  schedulePreview()
}

function removeTag(t: string): void {
  filterTags.value = filterTags.value.filter((x) => x !== t)
  schedulePreview()
}

function excludeNote(noteId: string): void {
  if (!excludedIds.value.includes(noteId)) {
    excludedIds.value = [...excludedIds.value, noteId]
  }
  schedulePreview()
}

function restoreNote(noteId: string): void {
  excludedIds.value = excludedIds.value.filter((x) => x !== noteId)
  schedulePreview()
}

function onFilterChanged(): void {
  schedulePreview()
}

// ---------------- 选集导出（与整库导出分离） ----------------
const exportingSelection = ref(false)
const exportStatus = ref('')
const selectionExportError = ref('')
let exportSeq = 0
const activeExportAborts = new Set<AbortController>()

const selectionExportDisabled = computed(() =>
  exportingSelection.value ||
  previewLoading.value ||
  previewDirty.value ||
  !previewConfirmed.value ||
  Boolean(previewError.value) ||
  !preview.value
)

function triggerBlobDownload(blob: Blob, filename: string): void {
  if (typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') {
    throw new Error('当前浏览器环境不支持文件下载')
  }
  const url = URL.createObjectURL(blob)
  try {
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = filename
    document.body.appendChild(anchor)
    try {
      anchor.click()
    } finally {
      anchor.remove()
    }
  } finally {
    URL.revokeObjectURL(url)
  }
}

function isExportContextValid(token: number, authSnap: AuthScopeSnapshot): boolean {
  // 面板收起后即便组件未卸载、账号未变，也不得再落盘下载或回写成功状态
  return open.value && !unmounted && token === exportSeq && isAuthScopeCurrent(authSnap)
}

function abortAllExports(): void {
  exportSeq += 1
  for (const ctrl of activeExportAborts) {
    try {
      ctrl.abort()
    } catch {
      // 忽略终止信号异常
    }
  }
  activeExportAborts.clear()
}

async function exportSelection(format: 'json' | 'markdown'): Promise<void> {
  selectionExportError.value = ''
  exportStatus.value = ''
  // 错误、过期、未确认、预览在途状态一律禁止导出
  if (selectionExportDisabled.value || !lastPreviewBodyRaw || !preview.value) {
    selectionExportError.value = '筛选或排除条件刚有变化或预览尚未确认，请先等待预览刷新完成再导出，确保预览与导出完全一致。'
    return
  }
  const baseBody: MaterialSelectionParams = JSON.parse(lastPreviewBodyRaw) as MaterialSelectionParams
  const snapSha = preview.value.selection_sha256
  const expectedCount = preview.value.item_count
  const frozenBody: MaterialSelectionExportParams = { ...baseBody, expected_selection_sha256: snapSha }
  const authSnap = captureAuthScope()
  const token = ++exportSeq
  const ctrl = new AbortController()
  activeExportAborts.add(ctrl)
  exportingSelection.value = true
  try {
    const blob = await downloadMaterialSelectionExport(format, frozenBody, ctrl.signal)
    // 退出/换号/同号重登/组件卸载/关闭面板后：零 createObjectURL、零点击下载、零提示、零成功事件
    if (!isExportContextValid(token, authSnap)) return
    const stamp = new Date().toISOString().replace(/[-:]/g, '').slice(0, 15)
    const filename = `zhilan-personal-selection-${stamp}.${format === 'json' ? 'json' : 'md'}`
    triggerBlobDownload(blob, filename)
    if (!isExportContextValid(token, authSnap)) return
    exportStatus.value = `已导出选集素材 ${expectedCount} 条（与预览指纹一致，非整库）：${filename}`
    emit('exported', { scope: 'selection', format, itemCount: expectedCount, selectionSha256: snapSha })
    await nextTick()
    if (!isExportContextValid(token, authSnap)) return
    exportStatusRef.value?.focus()
  } catch (error) {
    if (!isExportContextValid(token, authSnap)) return
    const norm = normalizePersonalNotesError(error)
    if (norm.status === 409 && norm.code === 'selection_changed') {
      // 后端拒绝：绝不自动重新提交导出；刷新只读预览让用户看到最新清单后手动确认导出
      selectionExportError.value = '选集素材在预览后已发生变化，已为你刷新最新预览，请核对清单后再次点击导出。'
      previewDirty.value = true
      previewConfirmed.value = false
      void loadPreviewNow()
    } else {
      selectionExportError.value = norm.message
    }
  } finally {
    activeExportAborts.delete(ctrl)
    if (token === exportSeq) exportingSelection.value = false
  }
}

function formatItemTime(iso: string, timezone: string): string {
  try {
    return new Date(iso).toLocaleString('zh-CN', { timeZone: timezone, hour12: false }) + `（${timezone}）`
  } catch {
    return iso
  }
}

// ---------------- 七天试用本地自记（本机 localStorage 优先；被拒绝访问时回退到稳定的会话内存存储，仍可导出） ----------------
// B2b：保存/重载/导出每次都走同一个 resolveTrialJournalStorage() 结果（localStorage 被禁时是同一个内存单例），
// 不再每次新建 Map；内存模式明确不可持久化，绝不误报"已保存到 localStorage"。
const journal = ref<TrialJournal>(
  loadTrialJournalMerged(resolveTrialJournalStorage().storage, trialJournalKey(authScope.value))
)
const todayKey = ref(localDateKey())
const dropReasonInput = ref('')
const willingnessInput = ref<number | null>(null)
const continueTomorrowInput = ref<boolean>(true)
const trialNoteInput = ref('')
const trialStatus = ref('')
const includeNoteInExport = ref(false)
let journalDayTimer: ReturnType<typeof setInterval> | null = null

function applyDayInputsToForm(): void {
  const today = journal.value.days[todayKey.value]
  dropReasonInput.value = today?.dropReason || ''
  willingnessInput.value = today?.willingness ?? null
  continueTomorrowInput.value = today?.continueTomorrow ?? true
  trialNoteInput.value = today?.note || ''
}

/** 跨午夜/窗口恢复/保存/导出前刷新本地日期；日期变化时切到新一天输入，避免覆盖昨日记录 */
function refreshTodayKey(resetFormOnDayChange = true): { dayKey: string; changed: boolean } {
  const nowKey = localDateKey()
  const changed = nowKey !== todayKey.value
  if (changed) {
    todayKey.value = nowKey
    if (resetFormOnDayChange) applyDayInputsToForm()
  }
  return { dayKey: nowKey, changed }
}

function reloadJournal(event?: Event): void {
  const detail = (event as CustomEvent<{ scope?: string }> | undefined)?.detail
  const currentScope = authScope.value || 'local'
  if (detail?.scope && detail.scope !== currentScope) return
  journal.value = loadTrialJournalMerged(resolveTrialJournalStorage().storage, trialJournalKey(authScope.value))
  const r = refreshTodayKey(true)
  if (r.changed) applyDayInputsToForm()
}

const todayStats = computed(() => daySummary(journal.value.days[todayKey.value]))

function saveTrialToday(): void {
  // 保存时用当前本地日期归属但不重置正在填写的表单，避免跨午夜点击瞬间丢失刚输入的内容
  const dayKey = refreshTodayKey(false).dayKey
  const scopeKey = trialJournalKey(authScope.value)
  const { storage } = resolveTrialJournalStorage()
  const res = saveManualTrialDay(
    storage,
    scopeKey,
    {
      dropReason: dropReasonInput.value,
      willingness: willingnessInput.value,
      continueTomorrow: continueTomorrowInput.value,
      note: trialNoteInput.value
    },
    dayKey,
    journal.value
  )
  journal.value = res.journal
  if (res.persisted) {
    trialStatus.value = `已保存在本机浏览器 localStorage（${dayKey}）：不写入任何笔记正文，账号隔离。`
  } else if (isVolatileJournalStorage(storage)) {
    // 浏览器完全禁止站点存储（读取 localStorage 即抛 SecurityError）：记录只在本会话内存里，
    // 明确告知未持久化（刷新或关闭页面会丢失），同时本次会话内仍可立即导出备份
    trialStatus.value = `当前浏览器禁止访问本机存储（localStorage 不可用）：记录仅保存在本次会话内存中，未持久化（刷新或关闭页面会丢失），请立即点击下方导出备份（${dayKey}）；输入已保留，随笔正文保存不受影响。`
  } else {
    // 存储拒绝写入：绝不谎报成功；保留输入与内存镜像记录，用户可立即导出备份，随笔保存不受影响
    trialStatus.value = `本机存储写入失败（${dayKey}）：记录暂未持久化到 localStorage，输入已保留且当前内存记录可导出备份（刷新页面可能丢失）；随笔正文保存不受影响。`
  }
}

function exportJournal(format: 'csv' | 'json'): void {
  refreshTodayKey(false)
  // 与保存共用同一份解析后的存储：localStorage 被禁时为同一个会话内存单例，刚保存的记录可导出
  const fresh = loadTrialJournalMerged(resolveTrialJournalStorage().storage, trialJournalKey(authScope.value))
  const opts = { includeNote: includeNoteInExport.value }
  const blob =
    format === 'csv'
      ? new Blob([buildTrialJournalCsv(fresh, opts)], { type: 'text/csv;charset=utf-8' })
      : new Blob([JSON.stringify(buildTrialJournalExportJson(fresh, opts), null, 2)], { type: 'application/json;charset=utf-8' })
  triggerBlobDownload(blob, `p103-trial-stats-${todayKey.value}.${format}`)
  trialStatus.value = includeNoteInExport.value
    ? `已导出 ${format.toUpperCase()}（已按勾选包含手动备注：备注未经自动脱敏，分享前请自行核对）。`
    : `已导出 ${format.toUpperCase()}（默认不含自由备注，仅日期、保存请求/打开至保存耗时、原因代码与意愿评分）。`
}

function onVisibilityOrFocus(): void {
  refreshTodayKey(true)
}

onMounted(() => {
  unmounted = false
  window.addEventListener('keydown', onKeydown)
  window.addEventListener(TRIAL_JOURNAL_EVENT, reloadJournal)
  window.addEventListener('focus', onVisibilityOrFocus)
  document.addEventListener('visibilitychange', onVisibilityOrFocus)
  journalDayTimer = setInterval(() => { refreshTodayKey(true) }, 30000)
  reloadJournal()
})

onBeforeUnmount(() => {
  unmounted = true
  window.removeEventListener('keydown', onKeydown)
  window.removeEventListener(TRIAL_JOURNAL_EVENT, reloadJournal)
  window.removeEventListener('focus', onVisibilityOrFocus)
  document.removeEventListener('visibilitychange', onVisibilityOrFocus)
  if (journalDayTimer) clearInterval(journalDayTimer)
  if (previewTimer) clearTimeout(previewTimer)
  previewSeq += 1
  if (previewAbort) previewAbort.abort()
  abortAllExports()
})
</script>

<template>
  <section class="mx-auto mt-2 w-full max-w-[1440px] rounded-2xl border border-line bg-surface p-3 sm:p-4" data-testid="material-section">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div class="min-w-0">
        <h2 class="text-base font-semibold text-content">素材选集与试用工具</h2>
        <p class="mt-0.5 text-xs leading-relaxed text-content-muted">
          用于写作的「选集素材包」：按日期/标签筛选、排除条目、预览后导出；与上方「整库备份」完全分开。
        </p>
      </div>
      <button
        ref="toggleBtnRef"
        type="button"
        data-testid="material-panel-toggle"
        :aria-expanded="open"
        class="min-h-[44px] shrink-0 rounded-xl border border-primary-500/40 bg-primary-500 px-4 text-sm font-medium text-white"
        @click="open ? closePanel() : openPanel()"
      >
        {{ open ? '收起选集工具' : '整理素材 / 选集导出' }}
      </button>
    </div>

    <div v-if="open" class="mt-4 max-h-[58vh] space-y-4 overflow-y-auto pr-1" data-testid="material-panel">
      <h3 ref="panelHeadingRef" tabindex="-1" class="sr-only">素材选集与七天试用工具面板</h3>
      <div class="flex flex-wrap gap-2 border-b border-line pb-2" role="tablist" aria-label="选集与试用工具">
        <button
          type="button"
          role="tab"
          data-testid="material-tab-selection"
          :aria-selected="activeTab === 'selection'"
          class="min-h-[44px] rounded-xl px-4 text-sm font-medium"
          :class="activeTab === 'selection' ? 'bg-info-soft text-primary-600' : 'text-content-secondary hover:bg-surface-hover'"
          @click="activeTab = 'selection'"
        >
          选集预览与导出
        </button>
        <button
          type="button"
          role="tab"
          data-testid="material-tab-trial"
          :aria-selected="activeTab === 'trial'"
          class="min-h-[44px] rounded-xl px-4 text-sm font-medium"
          :class="activeTab === 'trial' ? 'bg-info-soft text-primary-600' : 'text-content-secondary hover:bg-surface-hover'"
          @click="activeTab = 'trial'"
        >
          七天试用记录（仅本机）
        </button>
      </div>

      <!-- 选集 tab -->
      <div v-if="activeTab === 'selection'" class="space-y-4" data-testid="material-selection-tab">
        <div class="rounded-xl border border-line-subtle bg-surface-soft p-3 space-y-3">
          <p class="text-xs font-medium text-content-secondary">筛选条件（选择器变化后自动更新预览；导出严格按最后预览范围）</p>
          <div class="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
            <label class="block text-xs text-content-muted">
              筛选时区（IANA）
              <input
                v-model="tzInput"
                type="text"
                data-testid="material-tz"
                class="mt-1 min-h-[44px] w-full rounded-xl border border-line bg-surface px-3 text-sm text-content"
                placeholder="Asia/Shanghai"
                @focus="onFieldFocus"
                @input="onFilterChanged"
                @change="onFilterChanged"
              />
            </label>
            <label class="block text-xs text-content-muted">
              日期模式
              <select
                v-model="dateMode"
                data-testid="material-date-mode"
                class="mt-1 min-h-[44px] w-full rounded-xl border border-line bg-surface px-2 text-sm text-content"
                @change="onFilterChanged"
              >
                <option value="all">全部日期</option>
                <option value="day">单日（按所选时区）</option>
                <option value="range">日期区间（含结束日）</option>
              </select>
            </label>
            <label v-if="dateMode === 'day'" class="block text-xs text-content-muted">
              选择日期
              <input
                v-model="dayDate"
                type="date"
                data-testid="material-date"
                class="mt-1 min-h-[44px] w-full rounded-xl border border-line bg-surface px-3 text-sm text-content"
                @focus="onFieldFocus"
                @change="onFilterChanged"
              />
            </label>
            <template v-if="dateMode === 'range'">
              <label class="block text-xs text-content-muted">
                开始日期（含）
                <input v-model="fromDate" type="date" data-testid="material-from" class="mt-1 min-h-[44px] w-full rounded-xl border border-line bg-surface px-3 text-sm text-content" @focus="onFieldFocus" @change="onFilterChanged" />
              </label>
              <label class="block text-xs text-content-muted">
                结束日期（含当天）
                <input v-model="toDate" type="date" data-testid="material-to" class="mt-1 min-h-[44px] w-full rounded-xl border border-line bg-surface px-3 text-sm text-content" @focus="onFieldFocus" @change="onFilterChanged" />
              </label>
            </template>
          </div>

          <div class="flex flex-wrap items-end gap-2">
            <label class="min-w-[160px] flex-1 text-xs text-content-muted">
              添加标签筛选
              <input
                v-model="tagDraft"
                type="text"
                data-testid="material-tag-input"
                enterkeyhint="done"
                class="mt-1 min-h-[44px] w-full rounded-xl border border-line bg-surface px-3 text-sm text-content"
                placeholder="输入标签后回车或点添加"
                @focus="onFieldFocus"
                @keydown.enter.prevent="addTag"
              />
            </label>
            <button type="button" data-testid="material-tag-add" class="min-h-[44px] rounded-xl border border-line bg-surface px-4 text-xs text-content" @click="addTag">添加标签</button>
            <label class="text-xs text-content-muted">
              多标签关系
              <select v-model="tagMode" data-testid="material-tag-mode" class="mt-1 block min-h-[44px] rounded-xl border border-line bg-surface px-2 text-xs text-content" @change="onFilterChanged">
                <option value="any">包含任一标签</option>
                <option value="all">同时包含全部标签</option>
              </select>
            </label>
          </div>
          <div v-if="filterTags.length" class="flex flex-wrap gap-2" data-testid="material-tags">
            <button
              v-for="t in filterTags"
              :key="t"
              type="button"
              :data-testid="`material-tag-remove-${t}`"
              class="min-h-[36px] rounded-full border border-line bg-surface px-3 text-xs text-content-secondary"
              :aria-label="`移除筛选标签 ${t}`"
              @click="removeTag(t)"
            >
              {{ t }} ×
            </button>
          </div>

          <label class="block text-xs text-content-muted">
            标题或正文关键词（可选）
            <input v-model="qInput" type="search" data-testid="material-q" enterkeyhint="search" class="mt-1 min-h-[44px] w-full rounded-xl border border-line bg-surface px-3 text-sm text-content" placeholder="可选关键词" @focus="onFieldFocus" @input="onFilterChanged" />
          </label>

          <div class="flex flex-wrap items-center gap-2">
            <button
              type="button"
              data-testid="material-preview-refresh"
              class="min-h-[44px] rounded-xl border border-line bg-surface px-4 text-xs font-medium text-content hover:bg-surface-hover disabled:opacity-50"
              :disabled="previewLoading"
              @click="loadPreviewNow"
            >
              {{ previewLoading ? '正在刷新预览…' : '刷新素材预览' }}
            </button>
            <span v-if="previewDirty && !previewLoading" class="text-xs text-warning-content" data-testid="material-preview-stale">条件已变更，正在更新预览…</span>
          </div>
        </div>

        <p v-if="previewError || selectionExportError" role="alert" class="rounded-xl border border-danger/30 bg-danger-soft p-3 text-xs text-danger-content" data-testid="material-error">
          {{ previewError || selectionExportError }}
        </p>

        <!-- 已排除列表（仅显示 ID 尾号或标题映射） -->
        <div v-if="excludedIds.length" class="rounded-xl border border-dashed border-line p-3" data-testid="material-excluded-bar">
          <p class="text-xs text-content-muted">已手动排除 {{ excludedIds.length }} 条（正文不会出现在预览与导出中）：</p>
          <div class="mt-2 flex flex-wrap gap-2">
            <button
              v-for="id in excludedIds"
              :key="id"
              type="button"
              :data-testid="`material-restore-${id}`"
              class="min-h-[44px] rounded-xl border border-line bg-surface px-3 text-xs text-content-secondary"
              @click="restoreNote(id)"
            >
              恢复 {{ id.slice(-6) }}
            </button>
          </div>
        </div>

        <div class="rounded-xl border border-line-subtle p-3" data-testid="material-preview-panel" :data-preview-dirty="previewDirty ? 'true' : 'false'">
          <template v-if="preview">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <p class="text-sm font-medium text-content" data-testid="material-preview-summary">
                选集 {{ preview.item_count }} 条｜总字数 {{ preview.total_word_count }}｜去空白字符 {{ preview.total_non_ws_char_count }}｜时区 {{ preview.filter_timezone }}
              </p>
              <span class="text-[11px] font-mono text-content-muted" data-testid="material-preview-sha" :title="preview.selection_sha256">
                指纹 {{ preview.selection_sha256.slice(0, 12) }}
              </span>
            </div>
            <p class="mt-1 text-[11px] text-content-muted" data-testid="material-word-def">{{ preview.word_count_definition }}</p>

            <ul class="mt-3 space-y-3" data-testid="material-preview-list">
              <li
                v-for="item in preview.items"
                :key="item.note_id"
                class="rounded-xl border border-line-subtle bg-surface p-3"
                :data-testid="`material-preview-item-${item.note_id}`"
              >
                <div class="flex flex-wrap items-start justify-between gap-2">
                  <div class="min-w-0">
                    <p class="text-sm font-semibold text-content">{{ item.title || '未命名随笔' }}</p>
                    <p class="mt-0.5 text-[11px] text-content-muted">{{ formatItemTime(item.event_time, item.timezone) }} · v{{ item.version }}</p>
                  </div>
                  <button
                    type="button"
                    :data-testid="`material-exclude-${item.note_id}`"
                    class="min-h-[44px] shrink-0 rounded-xl border border-danger/30 px-3 text-xs text-danger-content hover:bg-danger-soft"
                    @click="excludeNote(item.note_id)"
                  >
                    从选集排除
                  </button>
                </div>
                <p class="mt-2 whitespace-pre-wrap text-sm leading-relaxed text-content-secondary">{{ item.body }}</p>
                <div class="mt-2 flex flex-wrap items-center gap-2 text-[11px] text-content-muted">
                  <span :data-testid="`material-item-words-${item.note_id}`">字数 {{ item.word_count }}（去空白 {{ item.non_ws_char_count }}）</span>
                  <span v-for="t in item.tags" :key="t" class="rounded-full bg-surface-soft px-2 py-0.5">{{ t }}</span>
                </div>
              </li>
            </ul>
            <p v-if="preview.item_count === 0" class="mt-3 text-xs text-content-muted" data-testid="material-empty">当前选集为空（无符合条件或未排除的素材）。</p>
          </template>
          <p v-else class="text-xs text-content-muted">{{ previewLoading ? '正在加载素材预览…' : '尚未加载预览。' }}</p>
        </div>

        <div class="rounded-xl border border-primary-500/25 bg-info-soft/40 p-3 space-y-2" data-testid="material-export-box">
          <p class="text-xs font-semibold text-primary-600">选集导出（仅当前预览中的选中素材，不含排除项）</p>
          <p class="text-[11px] leading-relaxed text-content-muted">
            这里只导出选中条目的当前修订正文；上方「导出整库」则包含全部活动随笔与历史版本。导出前若筛选刚变，请先等预览刷新完。
          </p>
          <div class="flex flex-wrap gap-2">
            <button
              type="button"
              data-testid="export-selection-md"
              class="min-h-[44px] flex-1 rounded-xl bg-primary-500 px-4 text-sm font-medium text-white disabled:opacity-50"
              :disabled="selectionExportDisabled"
              @click="exportSelection('markdown')"
            >
              导出选中素材 Markdown
            </button>
            <button
              type="button"
              data-testid="export-selection-json"
              class="min-h-[44px] flex-1 rounded-xl border border-primary-500/40 bg-surface px-4 text-sm font-medium text-primary-600 disabled:opacity-50"
              :disabled="selectionExportDisabled"
              @click="exportSelection('json')"
            >
              导出选中素材 JSON
            </button>
          </div>
          <p ref="exportStatusRef" tabindex="-1" role="status" class="text-xs text-content-secondary outline-none" data-testid="export-selection-status">{{ exportStatus }}</p>
        </div>
      </div>

      <!-- 七天自记 tab -->
      <div v-else class="space-y-4" data-testid="material-trial-tab">
        <div class="rounded-xl border border-line-subtle bg-surface-soft p-3 text-xs leading-relaxed text-content-muted">
          <p class="font-medium text-content-secondary">隐私承诺：只在你当前浏览器记录数字与评分，绝不上传</p>
          <p class="mt-1">
            保存随笔时自动测量本地耗时（毫秒）。本机只保存耗时数字、保存次数、放弃原因分类、1–5 意愿评分与你自己写的短备注；<strong>不保存笔记 ID、标题、正文或标签</strong>，换账号后按账号分开存放。
          </p>
        </div>

        <div class="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5" data-testid="trial-auto-stats">
          <div class="rounded-xl border border-line p-3"><p class="text-[11px] text-content-muted">今日日期（本地）</p><p class="mt-1 text-sm font-medium" data-testid="trial-today-key">{{ todayKey }}</p></div>
          <div class="rounded-xl border border-line p-3"><p class="text-[11px] text-content-muted">保存尝试次数</p><p class="mt-1 text-lg font-semibold" data-testid="trial-save-count">{{ todayStats.count }}</p></div>
          <div class="rounded-xl border border-line p-3"><p class="text-[11px] text-content-muted">保存请求平均耗时</p><p class="mt-1 text-lg font-semibold" data-testid="trial-avg-ms">{{ todayStats.avgMs ?? '—' }}<span v-if="todayStats.avgMs !== null" class="text-xs font-normal"> ms</span></p></div>
          <div class="rounded-xl border border-line p-3"><p class="text-[11px] text-content-muted">保存请求最大耗时</p><p class="mt-1 text-lg font-semibold" data-testid="trial-max-ms">{{ todayStats.maxMs ?? '—' }}<span v-if="todayStats.maxMs !== null" class="text-xs font-normal"> ms</span></p></div>
          <div class="rounded-xl border border-line p-3"><p class="text-[11px] text-content-muted">打开至保存平均耗时</p><p class="mt-1 text-lg font-semibold" data-testid="trial-open-to-save-avg">{{ todayStats.openToSaveAvgMs ?? '—' }}<span v-if="todayStats.openToSaveAvgMs !== null" class="text-xs font-normal"> ms</span></p></div>
        </div>
        <p class="text-[11px] leading-relaxed text-content-muted">
          口径说明：保存请求耗时 = 点击保存到服务端响应结束；打开至保存耗时 = 进入当前草稿会话（新建或载入笔记）到点击保存。两者均不归因于响应结束时的登录账号（迟到统计归入发起账号与发起日期）。
        </p>

        <div class="space-y-3 rounded-xl border border-line-subtle p-3">
          <label class="block text-xs text-content-muted">
            今天是否有放弃使用的情况？主要原因（没有则保持默认）
            <select v-model="dropReasonInput" data-testid="trial-drop-reason" class="mt-1 min-h-[44px] w-full rounded-xl border border-line bg-surface px-3 text-sm text-content" @focus="onFieldFocus">
              <option v-for="opt in TRIAL_DROP_REASONS" :key="opt.value" :value="opt.value">{{ opt.label }}</option>
            </select>
          </label>

          <div>
            <p class="text-xs text-content-muted">继续使用意愿（1 最不愿意，5 最愿意）</p>
            <div class="mt-2 flex flex-wrap gap-2" role="radiogroup" aria-label="继续使用意愿评分">
              <button
                v-for="score in [1, 2, 3, 4, 5]"
                :key="score"
                type="button"
                :data-testid="`trial-willing-${score}`"
                :aria-pressed="willingnessInput === score"
                class="min-h-[44px] min-w-[44px] rounded-xl border text-sm font-medium"
                :class="willingnessInput === score ? 'border-primary-500 bg-primary-500 text-white' : 'border-line bg-surface text-content'"
                @click="willingnessInput = score"
              >
                {{ score }} 分
              </button>
            </div>
          </div>

          <label class="flex min-h-[44px] items-center gap-2 text-sm text-content">
            <input v-model="continueTomorrowInput" type="checkbox" data-testid="trial-continue-tomorrow" class="h-4 w-4" />
            明天仍愿意继续使用个人随笔
          </label>

          <label class="block text-xs text-content-muted">
            脱敏现象备注（最多 100 字；只写现象，<strong>不要写私人正文</strong>）
            <textarea v-model="trialNoteInput" rows="2" maxlength="100" data-testid="trial-note" class="mt-1 w-full rounded-xl border border-line bg-surface px-3 py-2 text-sm text-content" placeholder="例如：软键盘弹出后需要下滑一点才能点到保存" @focus="onFieldFocus"></textarea>
          </label>
          <div class="flex flex-wrap items-center justify-between gap-2 text-[11px] text-content-muted">
            <span>{{ trialNoteInput.length }}/100</span>
            <button type="button" data-testid="trial-save-today" class="min-h-[44px] rounded-xl bg-primary-500 px-4 text-sm font-medium text-white" @click="saveTrialToday">保存今日自记（存本机）</button>
          </div>
          <p data-testid="trial-status" role="status" class="text-xs text-content-secondary">{{ trialStatus }}</p>

          <label class="flex min-h-[44px] items-center gap-2 text-xs text-content-muted">
            <input v-model="includeNoteInExport" type="checkbox" data-testid="trial-include-note" class="h-4 w-4" />
            导出时手动备注也纳入（默认不包含；备注未经自动脱敏，仅在你自行核对后加入）
          </label>
          <div class="flex flex-wrap gap-2 border-t border-line-subtle pt-3">
            <button type="button" data-testid="trial-export-csv" class="min-h-[44px] flex-1 rounded-xl border border-line px-3 text-xs text-content-secondary hover:bg-surface-hover" @click="exportJournal('csv')">导出脱敏试用 CSV</button>
            <button type="button" data-testid="trial-export-json" class="min-h-[44px] flex-1 rounded-xl border border-line px-3 text-xs text-content-secondary hover:bg-surface-hover" @click="exportJournal('json')">导出脱敏试用 JSON</button>
          </div>
        </div>
      </div>
    </div>
  </section>
</template>
