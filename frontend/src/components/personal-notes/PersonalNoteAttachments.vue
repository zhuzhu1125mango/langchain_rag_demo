<script setup lang="ts">
/**
 * P1-04 随笔图片附件区（正式随笔页面内使用）。
 *
 * 边界：只调用 /api/personal 附件接口；缩略图/原图均经授权 Blob 读取；
 * 上传、说明、排序、删除与清理重试均独立于正文保存状态；账号/随笔切换由父级
 * :key 重建并在组件内用身份代次丢弃迟到响应。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import {
  deletePersonalNoteAttachment,
  listPersonalNoteAttachments,
  patchPersonalNoteAttachment,
  reorderPersonalNoteAttachments,
  retryPersonalNoteAttachmentCleanup,
  uploadPersonalNoteAttachment,
  normalizePersonalNotesError,
  type PersonalNoteAttachment
} from '@/queries/personalNotes'
import {
  ATTACHMENT_MAX_CAPTION_LENGTH,
  createAttachmentRequestId,
  formatAttachmentBytes,
  moveAttachmentItems,
  normalizeAttachmentCaptionDraft,
  reorderAttachmentIdsAt,
  validateAttachmentFile
} from '@/utils/personalNotes'
import { authGeneration, authScope, captureAuthScope, isAuthScopeCurrent } from '@/utils/authScope'
import PersonalNoteAttachmentImage from './PersonalNoteAttachmentImage.vue'

const props = withDefaults(
  defineProps<{
    noteId: string
    editable?: boolean
    demoLabel?: string
  }>(),
  { editable: true, demoLabel: '' }
)

interface UploadDraft {
  localId: string
  file: File
  requestId: string
  caption: string
  progress: number
  status: 'uploading' | 'error'
  error: string
  controller: AbortController | null
}

interface CleanupRow {
  id: string
  status: 'pending_cleanup' | 'deleted'
  deletedAt?: string | null
  attempts: number
  error: string
}

const items = ref<PersonalNoteAttachment[]>([])
const loading = ref(false)
const listError = ref('')
const actionError = ref('')
const uploadDrafts = ref<UploadDraft[]>([])
const cleanupRows = ref<CleanupRow[]>([])
const captionDrafts = reactive<Record<string, string>>({})
const captionSavingId = ref<string | null>(null)
const reordering = ref(false)
const deleting = ref(false)
const deleteError = ref('')
const deleteTarget = ref<PersonalNoteAttachment | null>(null)
const previewId = ref<string | null>(null)
const previewCloseRef = ref<HTMLButtonElement | null>(null)
const fileInputRef = ref<HTMLInputElement | null>(null)
const dragIndex = ref<number | null>(null)
const dragOverIndex = ref<number | null>(null)

let listSeq = 0
let reorderSeq = 0
let sessionSeq = 0
let uploadQueueRunning = false
const captionTokens: Record<string, number> = {}
const captionSaveSeq = new Map<string, number>()

const itemCount = computed(() => items.value.length + uploadDrafts.value.length)
const previewItem = computed(() => items.value.find((item) => item.id === previewId.value) || null)
const deleteModalOpen = computed(() => Boolean(deleteTarget.value))
const canAddMore = computed(() => props.editable && itemCount.value < 20)

function isSessionCurrent(snapshot = captureAuthScope(), expectedSessionSeq = sessionSeq): boolean {
  return expectedSessionSeq === sessionSeq && isAuthScopeCurrent(snapshot)
}

function resetAttachmentState(): void {
  sessionSeq += 1
  listSeq += 1
  reorderSeq += 1
  for (const draft of uploadDrafts.value) draft.controller?.abort()
  items.value = []
  loading.value = false
  listError.value = ''
  actionError.value = ''
  uploadDrafts.value = []
  cleanupRows.value = []
  for (const key of Object.keys(captionDrafts)) delete captionDrafts[key]
  for (const key of Object.keys(captionTokens)) delete captionTokens[key]
  captionSaveSeq.clear()
  captionSavingId.value = null
  reordering.value = false
  deleting.value = false
  deleteError.value = ''
  deleteTarget.value = null
  previewId.value = null
  dragIndex.value = null
  dragOverIndex.value = null
}

function syncCaptionDrafts(): void {
  for (const item of items.value) {
    if (!(item.id in captionDrafts)) captionDrafts[item.id] = item.caption || ''
  }
}

async function loadAttachments(): Promise<void> {
  const requestSeq = ++listSeq
  const scopeSeq = sessionSeq
  const snapshot = captureAuthScope()
  loading.value = true
  listError.value = ''
  try {
    const result = await listPersonalNoteAttachments(props.noteId)
    if (!isSessionCurrent(snapshot, scopeSeq) || requestSeq !== listSeq) return
    items.value = result.items || []
    syncCaptionDrafts()
  } catch (error) {
    if (!isSessionCurrent(snapshot, scopeSeq) || requestSeq !== listSeq) return
    listError.value = normalizePersonalNotesError(error).message
  } finally {
    if (requestSeq === listSeq && isSessionCurrent(snapshot, scopeSeq)) {
      loading.value = false
    }
  }
}

function openFilePicker(): void {
  fileInputRef.value?.click()
}

async function handleFilesSelected(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  if (!files.length) return
  actionError.value = ''
  const rejected: string[] = []
  const accepted: File[] = []
  for (const file of files) {
    const validationError = validateAttachmentFile(file)
    if (validationError) rejected.push(`${file.name || '图片'}：${validationError}`)
    else accepted.push(file)
  }
  if (rejected.length) actionError.value = rejected.join('；')
  const capacity = 20 - itemCount.value
  if (capacity <= 0) {
    actionError.value = '单条随笔最多上传 20 张图片'
    return
  }
  for (const file of accepted.slice(0, capacity)) {
    const draft: UploadDraft = {
      localId: createAttachmentRequestId('up-local'),
      file,
      requestId: createAttachmentRequestId('up'),
      caption: '',
      progress: 0,
      status: 'uploading',
      error: '',
      controller: null
    }
    uploadDrafts.value.push(draft)
  }
  if (accepted.length > capacity) actionError.value = '已达到 20 张上限，仅加入前 20 张'
  void processUploadQueue()
}

async function processUploadQueue(): Promise<void> {
  if (uploadQueueRunning) return
  uploadQueueRunning = true
  try {
    while (true) {
      const draft = uploadDrafts.value.find((item) => item.status === 'uploading')
      if (!draft) break
      await uploadDraft(draft)
    }
  } finally {
    uploadQueueRunning = false
  }
}

async function uploadDraft(draft: UploadDraft): Promise<void> {
  const snapshot = captureAuthScope()
  const seq = sessionSeq
  draft.status = 'uploading'
  draft.error = ''
  draft.progress = 0
  const controller = new AbortController()
  draft.controller = controller
  try {
    const result = await uploadPersonalNoteAttachment(props.noteId, draft.file, {
      clientRequestId: draft.requestId,
      caption: draft.caption,
      signal: controller.signal,
      onUploadProgress: (event) => {
        if (event.total && event.total > 0) {
          draft.progress = Math.min(99, Math.round((event.loaded / event.total) * 100))
        } else {
          draft.progress = Math.min(99, draft.progress + 8)
        }
      }
    })
    if (!isSessionCurrent(snapshot, seq)) return
    const attachment = result.attachment
    if (!items.value.some((item) => item.id === attachment.id)) items.value.push(attachment)
    captionDrafts[attachment.id] = attachment.caption || ''
    uploadDrafts.value = uploadDrafts.value.filter((item) => item.localId !== draft.localId)
  } catch (error) {
    if (!isSessionCurrent(snapshot, seq)) return
    if ((error as { code?: string }).code === 'ERR_CANCELED' || controller.signal.aborted) {
      uploadDrafts.value = uploadDrafts.value.filter((item) => item.localId !== draft.localId)
      return
    }
    draft.status = 'error'
    draft.error = normalizePersonalNotesError(error).message
  } finally {
    if (draft.controller === controller) draft.controller = null
  }
}

function retryUpload(draft: UploadDraft): void {
  draft.status = 'uploading'
  draft.error = ''
  draft.progress = 0
  void processUploadQueue()
}

function cancelUpload(draft: UploadDraft): void {
  draft.controller?.abort()
  uploadDrafts.value = uploadDrafts.value.filter((item) => item.localId !== draft.localId)
}

function captionDirty(item: PersonalNoteAttachment): boolean {
  return (captionDrafts[item.id] || '').trim() !== (item.caption || '')
}

async function saveCaption(item: PersonalNoteAttachment): Promise<void> {
  const draftCaption = normalizeAttachmentCaptionDraft(captionDrafts[item.id] || '')
  if (draftCaption.trim() === (item.caption || '')) return
  const token = (captionTokens[item.id] || 0) + 1
  captionTokens[item.id] = token
  captionSaveSeq.set(item.id, token)
  captionSavingId.value = item.id
  actionError.value = ''
  const snapshot = captureAuthScope()
  const scopeSeq = sessionSeq
  try {
    const result = await patchPersonalNoteAttachment(item.id, {
      client_request_id: createAttachmentRequestId('cap'),
      expected_metadata_version: item.metadata_version,
      caption: draftCaption
    })
    if (!isSessionCurrent(snapshot, scopeSeq) || captionSaveSeq.get(item.id) !== token) return
    const index = items.value.findIndex((entry) => entry.id === item.id)
    if (index >= 0) items.value[index] = result.attachment
    const currentDraft = normalizeAttachmentCaptionDraft(captionDrafts[item.id] || '')
    if (currentDraft === draftCaption) {
      captionDrafts[item.id] = result.attachment.caption || ''
    }
  } catch (error) {
    if (!isSessionCurrent(snapshot, scopeSeq) || captionSaveSeq.get(item.id) !== token) return
    const normalized = normalizePersonalNotesError(error)
    actionError.value = normalized.status === 409 ? '说明已在其他窗口更新，请刷新后基于最新版本修改' : normalized.message
    await loadAttachments()
  } finally {
    if (captionSaveSeq.get(item.id) === token) captionSavingId.value = null
  }
}

async function persistOrder(nextIds: string[], optimisticItems: PersonalNoteAttachment[]): Promise<void> {
  const seq = ++reorderSeq
  const snapshot = captureAuthScope()
  reordering.value = true
  actionError.value = ''
  const previous = [...items.value]
  items.value = optimisticItems
  try {
    const result = await reorderPersonalNoteAttachments(props.noteId, nextIds, createAttachmentRequestId('ord'))
    if (!isSessionCurrent(snapshot) || seq !== reorderSeq) return
    items.value = result.items || optimisticItems
    syncCaptionDrafts()
  } catch (error) {
    if (!isSessionCurrent(snapshot) || seq !== reorderSeq) return
    items.value = previous
    actionError.value = `排序保存失败：${normalizePersonalNotesError(error).message}`
    await loadAttachments()
  } finally {
    if (seq === reorderSeq) reordering.value = false
  }
}

function moveItem(index: number, direction: 'up' | 'down'): void {
  const item = items.value[index]
  if (!item) return
  const nextItems = moveAttachmentItems(items.value, item.id, direction)
  if (!nextItems) return
  void persistOrder(nextItems.map((entry) => entry.id), nextItems)
}

function onDragStart(index: number, event: DragEvent): void {
  dragIndex.value = index
  if (event.dataTransfer) {
    event.dataTransfer.effectAllowed = 'move'
    event.dataTransfer.setData('text/plain', items.value[index]?.id || '')
  }
}

function onDragOver(index: number, event: DragEvent): void {
  if (dragIndex.value === null) return
  event.preventDefault()
  if (event.dataTransfer) event.dataTransfer.dropEffect = 'move'
  dragOverIndex.value = index
}

async function onDrop(index: number, event: DragEvent): Promise<void> {
  event.preventDefault()
  const from = dragIndex.value
  dragIndex.value = null
  dragOverIndex.value = null
  if (from === null || from === index || reordering.value) return
  const nextIds = reorderAttachmentIdsAt(
    items.value.map((item) => item.id),
    from,
    index
  )
  if (!nextIds) return
  const byId = new Map(items.value.map((item) => [item.id, item]))
  const nextItems = nextIds.map((id) => byId.get(id)).filter((item): item is PersonalNoteAttachment => Boolean(item))
  await persistOrder(nextIds, nextItems)
}

function onDragEnd(): void {
  dragIndex.value = null
  dragOverIndex.value = null
}

function openPreview(item: PersonalNoteAttachment): void {
  previewId.value = item.id
  void nextTick(() => previewCloseRef.value?.focus())
}

function closePreview(): void {
  previewId.value = null
}

function onPreviewKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') closePreview()
}

function askDelete(item: PersonalNoteAttachment): void {
  deleteTarget.value = item
  deleteError.value = ''
}

function closeDeleteModal(): void {
  if (deleting.value) return
  deleteTarget.value = null
  deleteError.value = ''
}

async function confirmDelete(): Promise<void> {
  const target = deleteTarget.value
  if (!target || deleting.value) return
  deleting.value = true
  deleteError.value = ''
  const snapshot = captureAuthScope()
  try {
    const result = await deletePersonalNoteAttachment(target.id, createAttachmentRequestId('del'))
    if (!isSessionCurrent(snapshot)) return
    items.value = items.value.filter((item) => item.id !== target.id)
    deleteTarget.value = null
    cleanupRows.value.push({
      id: result.attachment_id,
      status: result.status === 'deleted' ? 'deleted' : 'pending_cleanup',
      deletedAt: result.deleted_at,
      attempts: 0,
      error: ''
    })
    void runCleanup(result.attachment_id)
  } catch (error) {
    if (!isSessionCurrent(snapshot)) return
    deleteError.value = normalizePersonalNotesError(error).message
  } finally {
    deleting.value = false
  }
}

async function runCleanup(attachmentId: string): Promise<void> {
  const row = cleanupRows.value.find((entry) => entry.id === attachmentId)
  if (!row) return
  const snapshot = captureAuthScope()
  row.error = ''
  try {
    const result = await retryPersonalNoteAttachmentCleanup(attachmentId, createAttachmentRequestId('clean'))
    if (!isSessionCurrent(snapshot)) return
    if (result.status === 'deleted') {
      cleanupRows.value = cleanupRows.value.filter((entry) => entry.id !== attachmentId)
    } else {
      row.status = 'pending_cleanup'
      row.attempts = Number(result.cleanup_attempts || row.attempts + 1)
    }
  } catch (error) {
    if (!isSessionCurrent(snapshot)) return
    const normalized = normalizePersonalNotesError(error)
    row.status = 'pending_cleanup'
    row.attempts += 1
    row.error = normalized.message
  }
}

function previewAlt(item: PersonalNoteAttachment, index: number): string {
  return item.caption?.trim() ? `随笔图片：${item.caption.trim()}` : `随笔图片附件 ${index + 1}`
}

watch(
  [authScope, authGeneration, () => props.noteId],
  (next, old) => {
    if (!old) return
    const noteChanged = next[2] !== old[2]
    resetAttachmentState()
    if (noteChanged) void loadAttachments()
  }
)

onMounted(() => {
  sessionSeq += 1
  void loadAttachments()
})

onBeforeUnmount(() => {
  sessionSeq += 1
  listSeq += 1
  reorderSeq += 1
  for (const draft of uploadDrafts.value) draft.controller?.abort()
  uploadDrafts.value = []
  previewId.value = null
})
</script>

<template>
  <section
    class="min-w-0 rounded-2xl border border-line-subtle bg-surface-soft/60 p-3 sm:p-4"
    data-testid="personal-note-attachments"
    :data-editable="String(editable)"
    aria-labelledby="personal-note-attachments-title"
  >
    <div class="flex min-w-0 flex-wrap items-start justify-between gap-2">
      <div class="min-w-0">
        <h3 id="personal-note-attachments-title" class="flex flex-wrap items-center gap-2 text-sm font-semibold text-content">
          图片附件
          <span class="rounded-full bg-surface px-2 py-0.5 text-[11px] font-normal text-content-muted" data-testid="attachment-count">
            {{ items.length }}/20
          </span>
          <span
            v-if="demoLabel"
            class="rounded-full bg-warning-soft px-2 py-0.5 text-[11px] font-medium text-warning-content"
            data-testid="attachment-demo-badge"
          >
            {{ demoLabel }}
          </span>
        </h3>
        <p class="mt-1 text-[11px] leading-relaxed text-content-muted">
          仅本人登录后授权读取，不生成公开链接；图片与说明不会发送给模型。
        </p>
      </div>
      <button
        v-if="editable"
        type="button"
        class="inline-flex min-h-11 shrink-0 items-center justify-center gap-1.5 rounded-xl border border-primary-500/30 bg-primary-500/10 px-3 text-sm font-medium text-primary-600 hover:bg-primary-500/15 disabled:cursor-not-allowed disabled:opacity-50"
        data-testid="attachment-upload-button"
        :disabled="!canAddMore"
        @click="openFilePicker"
      >
        选择图片
      </button>
      <input
        ref="fileInputRef"
        type="file"
        accept="image/jpeg,image/png,image/webp"
        multiple
        class="hidden"
        data-testid="attachment-file-input"
        @change="handleFilesSelected"
      />
    </div>

    <p v-if="loading" class="mt-3 text-xs text-content-muted" role="status" data-testid="attachment-list-loading">
      正在读取图片附件…
    </p>
    <p v-else-if="listError" role="alert" class="mt-3 rounded-xl border border-danger/30 bg-danger-soft px-3 py-2 text-xs text-danger-content" data-testid="attachment-list-error">
      {{ listError }}
      <button type="button" class="ml-2 underline" data-testid="attachment-list-retry" @click="loadAttachments">重试</button>
    </p>
    <p v-if="actionError" role="alert" class="mt-2 rounded-xl border border-danger/30 bg-danger-soft px-3 py-2 text-xs text-danger-content" data-testid="attachment-action-error">
      {{ actionError }}
    </p>

    <div v-if="uploadDrafts.length" class="mt-3 grid gap-2" data-testid="attachment-upload-list">
      <article
        v-for="draft in uploadDrafts"
        :key="draft.localId"
        class="min-w-0 rounded-xl border border-line bg-surface p-3"
        data-testid="attachment-upload-draft"
        :data-status="draft.status"
      >
        <div class="flex min-w-0 items-start justify-between gap-2">
          <div class="min-w-0">
            <p class="truncate text-xs font-medium text-content">{{ draft.file.name || '合成图片' }}</p>
            <p class="mt-0.5 text-[11px] text-content-muted">{{ formatAttachmentBytes(draft.file.size) }}</p>
          </div>
          <button
            v-if="draft.status === 'uploading'"
            type="button"
            class="min-h-9 shrink-0 rounded-lg px-2 text-xs text-content-muted hover:bg-surface-hover"
            data-testid="attachment-upload-cancel"
            @click="cancelUpload(draft)"
          >
            取消
          </button>
        </div>
        <div v-if="draft.status === 'uploading'" class="mt-2 h-2 overflow-hidden rounded-full bg-surface-soft" role="progressbar" :aria-valuenow="draft.progress" aria-valuemin="0" aria-valuemax="100">
          <div class="h-full rounded-full bg-primary-500 transition-[width]" :style="{ width: `${draft.progress}%` }"></div>
        </div>
        <div v-else class="mt-2 flex flex-wrap items-center gap-2">
          <p class="min-w-0 flex-1 text-xs text-danger-content" data-testid="attachment-upload-error">{{ draft.error || '上传失败' }}</p>
          <button type="button" class="min-h-9 rounded-lg border border-line px-2.5 text-xs text-primary-600" data-testid="attachment-upload-retry" @click="retryUpload(draft)">
            重试上传
          </button>
        </div>
      </article>
    </div>

    <div v-if="items.length" class="mt-3 grid gap-3" data-testid="attachment-list">
      <article
        v-for="(item, index) in items"
        :key="item.id"
        class="min-w-0 rounded-2xl border border-line bg-surface p-2.5 sm:p-3"
        :class="{ 'opacity-60': dragIndex === index, 'ring-2 ring-primary-500/30': dragOverIndex === index }"
        :draggable="editable"
        data-testid="attachment-card"
        :data-attachment-id="item.id"
        @dragstart="onDragStart(index, $event)"
        @dragover="onDragOver(index, $event)"
        @drop="onDrop(index, $event)"
        @dragend="onDragEnd"
      >
        <div class="grid min-w-0 grid-cols-[88px_minmax(0,1fr)] gap-3 sm:grid-cols-[112px_minmax(0,1fr)]">
          <button
            type="button"
            class="h-20 w-20 min-w-0 overflow-hidden rounded-xl border border-line-subtle bg-surface-soft sm:h-28 sm:w-28"
            :aria-label="`预览图片：${item.caption || `附件 ${index + 1}`}`"
            data-testid="attachment-preview-open"
            @click="openPreview(item)"
          >
            <PersonalNoteAttachmentImage
              :attachment-id="item.id"
              variant="thumb"
              :alt="previewAlt(item, index)"
              compact
            />
          </button>

          <div class="grid min-w-0 gap-2">
            <div class="flex min-w-0 flex-wrap items-center gap-1.5 text-[11px] text-content-muted">
              <span class="rounded-full bg-surface-soft px-2 py-0.5">#{{ index + 1 }}</span>
              <span>{{ item.width && item.height ? `${item.width}×${item.height}` : '图片' }}</span>
              <span>{{ formatAttachmentBytes(item.byte_size) }}</span>
              <span v-if="item.status === 'pending_cleanup'" class="rounded-full bg-warning-soft px-2 py-0.5 text-warning-content">待清理</span>
            </div>

            <label v-if="editable" class="grid min-w-0 gap-1">
              <span class="text-[11px] font-medium text-content-secondary">图片说明（{{ (captionDrafts[item.id] || '').length }}/{{ ATTACHMENT_MAX_CAPTION_LENGTH }}）</span>
              <textarea
                v-model="captionDrafts[item.id]"
                rows="2"
                maxlength="200"
                class="min-h-16 w-full min-w-0 resize-y rounded-xl border border-line bg-paper px-2.5 py-2 text-sm text-content placeholder:text-content-muted/60 focus:border-primary-500 focus:outline-none"
                :placeholder="'为这张图片写一句说明（选填）'"
                :data-testid="`attachment-caption-input-${item.id}`"
                @input="captionDrafts[item.id] = normalizeAttachmentCaptionDraft(captionDrafts[item.id] || '')"
              ></textarea>
            </label>
            <p v-else-if="item.caption" class="min-w-0 break-words text-sm text-content-secondary" data-testid="attachment-caption-readonly">{{ item.caption }}</p>

            <div v-if="editable" class="flex min-w-0 flex-wrap items-center gap-1.5">
              <button
                type="button"
                class="inline-flex min-h-11 items-center rounded-lg border border-line px-2.5 text-xs text-content-secondary hover:bg-surface-hover disabled:opacity-40"
                :disabled="index === 0"
                :aria-label="`上移第 ${index + 1} 张图片`"
                data-testid="attachment-move-up"
                @click="moveItem(index, 'up')"
              >
                上移
              </button>
              <button
                type="button"
                class="inline-flex min-h-11 items-center rounded-lg border border-line px-2.5 text-xs text-content-secondary hover:bg-surface-hover disabled:opacity-40"
                :disabled="index === items.length - 1"
                :aria-label="`下移第 ${index + 1} 张图片`"
                data-testid="attachment-move-down"
                @click="moveItem(index, 'down')"
              >
                下移
              </button>
              <button
                v-if="captionDirty(item)"
                type="button"
                class="inline-flex min-h-11 items-center rounded-lg bg-primary-500 px-2.5 text-xs font-semibold text-white disabled:opacity-50"
                :disabled="captionSavingId === item.id"
                :data-testid="`attachment-caption-save-${item.id}`"
                @click="saveCaption(item)"
              >
                {{ captionSavingId === item.id ? '保存中…' : '保存说明' }}
              </button>
              <button
                type="button"
                class="inline-flex min-h-11 items-center rounded-lg border border-line px-2.5 text-xs text-content-secondary hover:bg-surface-hover"
                data-testid="attachment-preview-button"
                @click="openPreview(item)"
              >
                预览
              </button>
              <button
                type="button"
                class="inline-flex min-h-11 items-center rounded-lg border border-danger/30 bg-danger-soft px-2.5 text-xs text-danger-content hover:opacity-90"
                :data-testid="`attachment-delete-${item.id}`"
                @click="askDelete(item)"
              >
                彻底删除
              </button>
            </div>
            <button
              v-else
              type="button"
              class="inline-flex min-h-11 w-fit items-center rounded-lg border border-line px-2.5 text-xs text-content-secondary hover:bg-surface-hover"
              data-testid="attachment-preview-button"
              @click="openPreview(item)"
            >
              授权预览
            </button>
          </div>
        </div>
      </article>
    </div>

    <div v-else-if="!loading && !listError && !uploadDrafts.length" class="mt-3 rounded-2xl border border-dashed border-line px-4 py-6 text-center" data-testid="attachment-empty">
      <p class="text-sm text-content-muted">还没有图片。可选择 JPEG、PNG 或 WebP 合成图片，单张不超过 10 MiB。</p>
      <button v-if="editable" type="button" class="mt-3 inline-flex min-h-11 items-center rounded-xl bg-primary-500 px-4 text-sm font-semibold text-white" @click="openFilePicker">
        上传第一张图片
      </button>
    </div>

    <div v-if="cleanupRows.length" class="mt-3 grid gap-2" data-testid="attachment-cleanup-list">
      <div
        v-for="row in cleanupRows"
        :key="row.id"
        class="min-w-0 rounded-xl border border-warning/40 bg-warning-soft px-3 py-2 text-xs text-warning-content"
        data-testid="attachment-cleanup-row"
        :data-status="row.status"
      >
        <p class="font-medium">附件已进入彻底清理，旧授权链接已立即失效。</p>
        <p v-if="row.error" class="mt-1 break-words" data-testid="attachment-cleanup-error">清理失败：{{ row.error }}（第 {{ row.attempts }} 次尝试）</p>
        <p v-else class="mt-1">正在删除对象存储原件、缩略图与说明元数据…</p>
        <button
          v-if="row.error"
          type="button"
          class="mt-2 inline-flex min-h-10 items-center rounded-lg border border-warning/40 bg-surface px-3 font-medium"
          data-testid="attachment-cleanup-retry"
          @click="runCleanup(row.id)"
        >
          重试清理
        </button>
      </div>
    </div>

    <Teleport to="body">
      <div
        v-if="deleteModalOpen"
        class="fixed inset-0 z-[70] flex items-center justify-center bg-black/40 p-4"
        data-testid="attachment-delete-modal-backdrop"
        @click.self="closeDeleteModal"
      >
        <section
          role="dialog"
          aria-modal="true"
          aria-labelledby="attachment-delete-title"
          class="w-full max-w-[440px] rounded-2xl border border-line bg-surface p-4 shadow-2xl"
          data-testid="attachment-delete-modal"
        >
          <h2 id="attachment-delete-title" class="text-base font-semibold text-content">彻底删除这张图片？</h2>
          <p class="mt-2 text-sm leading-relaxed text-content-secondary">
            删除后旧的授权读取链接会立即失效，服务端将清理对象存储中的原图、缩略图以及说明元数据；已手动下载或导出的外部副本无法远程擦除。此操作不影响随笔正文和其他图片。
          </p>
          <p v-if="deleteError" role="alert" class="mt-2 rounded-lg bg-danger-soft px-3 py-2 text-xs text-danger-content" data-testid="attachment-delete-error">{{ deleteError }}</p>
          <div class="mt-4 flex flex-wrap justify-end gap-2">
            <button type="button" class="min-h-11 rounded-xl border border-line px-4 text-sm text-content-secondary" data-testid="attachment-delete-cancel" :disabled="deleting" @click="closeDeleteModal">
              取消
            </button>
            <button type="button" class="min-h-11 rounded-xl bg-danger px-4 text-sm font-semibold text-white disabled:opacity-50" data-testid="attachment-delete-confirm" :disabled="deleting" @click="confirmDelete">
              {{ deleting ? '删除中…' : '确认彻底删除' }}
            </button>
          </div>
        </section>
      </div>
    </Teleport>

    <Teleport to="body">
      <div
        v-if="previewItem"
        class="fixed inset-0 z-[71] flex items-center justify-center bg-black/70 p-3 sm:p-6"
        data-testid="attachment-preview-modal-backdrop"
        @click.self="closePreview"
        @keydown="onPreviewKeydown"
      >
        <section
          role="dialog"
          aria-modal="true"
          aria-labelledby="attachment-preview-title"
          class="flex max-h-[92vh] w-full max-w-[980px] min-w-0 flex-col overflow-hidden rounded-2xl bg-surface shadow-2xl"
          data-testid="attachment-preview-modal"
        >
          <div class="flex min-w-0 items-center justify-between gap-3 border-b border-line-subtle px-4 py-3">
            <h2 id="attachment-preview-title" class="min-w-0 break-words text-sm font-semibold text-content">
              {{ previewItem.caption || '图片授权预览' }}
            </h2>
            <button
              ref="previewCloseRef"
              type="button"
              class="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-xl text-content-muted hover:bg-surface-hover"
              aria-label="关闭图片预览"
              data-testid="attachment-preview-close"
              @click="closePreview"
            >
              ×
            </button>
          </div>
          <div class="flex min-h-0 flex-1 items-center justify-center overflow-auto bg-surface-soft p-3">
            <PersonalNoteAttachmentImage
              :attachment-id="previewItem.id"
              variant="original"
              :alt="previewAlt(previewItem, items.findIndex((item) => item.id === previewItem?.id))"
            />
          </div>
          <p class="border-t border-line-subtle px-4 py-2 text-[11px] text-content-muted">
            预览通过后端授权接口读取，未使用公开 URL；关闭后前端 Blob 地址会释放。
          </p>
        </section>
      </div>
    </Teleport>
  </section>
</template>
