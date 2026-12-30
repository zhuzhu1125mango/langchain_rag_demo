<template>
  <div class="flex h-full min-h-0 flex-col overflow-hidden bg-page" data-testid="creation-real-view">
    <div class="shrink-0 border-b border-line-subtle bg-surface/80 px-2 pb-1.5 pt-2 sm:px-6 sm:pb-2 sm:pt-3">
      <div class="mx-auto max-w-[1440px]">
        <PageHeader title="智能创作 · 真实 API" context="选材 → 快照 → 提纲持久化 → 版本恢复/定稿 → 导出">
          <template #actions>
            <RouterLink
              to="/personal/creation"
              class="inline-flex min-h-11 items-center rounded-xl border border-line px-2.5 text-xs text-content-secondary hover:bg-surface-hover sm:px-3 sm:text-sm"
              data-testid="creation-real-back-demo"
            >
              返回合成演示
            </RouterLink>
            <button
              type="button"
              data-testid="creation-real-reset"
              class="inline-flex min-h-11 items-center rounded-xl border border-line px-2.5 text-xs text-content-secondary hover:bg-surface-hover sm:px-3 sm:text-sm"
              @click="requestResetWriting"
            >
              新建写作
            </button>
          </template>
        </PageHeader>

        <div
          class="mt-1.5 flex flex-wrap items-center gap-2 rounded-xl border border-success/30 bg-success-soft px-2.5 py-1 text-xs text-success-content sm:mt-2 sm:px-3 sm:py-1.5"
          data-testid="creation-real-banner"
        >
          <span class="shrink-0 font-semibold">真实接口 · 隔离后端</span>
          <span class="min-w-0 flex-1">
            数据写入当前登录账号的隔离数据库；不调用模型，不读取 P1-03 私人数据。合成演示数据与本模式严格分开。
          </span>
          <span v-if="detail" class="shrink-0 break-all" data-testid="creation-real-writing-id">
            写作 {{ detail.writing.id.slice(0, 8) }} · v{{ detail.current_version }}
          </span>
        </div>

        <div
          v-if="detail?.writing.warning"
          class="mt-1.5 rounded-xl border border-warning/30 bg-warning-soft px-3 py-1.5 text-xs text-warning-content"
          data-testid="creation-real-warning"
        >
          {{ detail.writing.warning }}
        </div>

        <div class="mt-1.5 flex flex-wrap items-center gap-1.5 sm:mt-2" data-testid="creation-real-steps">
          <button
            v-for="step in steps"
            :key="step.key"
            type="button"
            :data-testid="`creation-real-step-${step.key}`"
            :disabled="!isStepAvailable(step.key)"
            class="inline-flex min-h-10 items-center rounded-full border px-3 text-xs font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-45"
            :class="currentStep === step.key ? 'border-primary-500/40 bg-info-soft text-primary-600' : 'border-line bg-surface text-content-muted hover:bg-surface-hover'"
            @click="requestStep(step.key)"
          >
            {{ step.label }}
          </button>
        </div>
      </div>
    </div>

    <div class="flex-1 min-h-0 overflow-hidden">
      <!-- 步骤 1：选材 + 预览 + 快照 + 创建写作 -->
      <section
        v-if="currentStep === 'materials'"
        class="mx-auto flex h-full max-w-[1180px] min-h-0 flex-col gap-2 p-2 sm:gap-3 sm:p-5"
        data-testid="creation-real-materials-step"
      >
        <div class="min-h-0 flex-1 overflow-y-auto rounded-2xl border border-line bg-surface p-3 sm:p-5">
          <div class="flex flex-wrap items-start justify-between gap-2">
            <div>
              <h2 class="text-base font-semibold text-content-strong">选择随笔并锁定素材快照</h2>
              <p class="mt-1 text-sm text-content-muted">
                勾选三排一等选择组合；先预览取得 selection_sha256，再凭指纹创建快照与写作。
              </p>
            </div>
            <span class="rounded-full border border-line bg-surface-muted px-2.5 py-1 text-xs text-content-muted" data-testid="creation-real-note-count">
              随笔 {{ notes.length }} 条
            </span>
          </div>

          <div v-if="notesLoading" class="mt-4 text-sm text-content-muted" data-testid="creation-real-notes-loading">加载随笔中…</div>
          <div v-else class="mt-4 grid gap-2" data-testid="creation-real-note-list">
            <label
              v-for="note in notes"
              :key="note.id"
              :data-testid="`creation-real-note-${note.id}`"
              class="flex cursor-pointer items-start gap-3 rounded-xl border p-3 transition-colors"
              :class="selectedIds.includes(note.id) ? 'border-primary-500/40 bg-info-soft/50' : 'border-line bg-paper hover:bg-surface-hover'"
            >
              <input
                type="checkbox"
                class="mt-1 h-5 w-5 shrink-0"
                :checked="selectedIds.includes(note.id)"
                :disabled="!!snapshot"
                @change="toggleNote(note.id)"
              />
              <span class="min-w-0 flex-1">
                <span class="flex flex-wrap items-center gap-2">
                  <span class="font-medium text-content">{{ note.title || '未命名随笔' }}</span>
                  <span class="text-xs text-content-muted">v{{ note.current_version ?? note.version ?? 1 }}</span>
                </span>
                <span class="mt-1 block whitespace-pre-wrap text-sm leading-6 text-content-secondary">{{ note.body }}</span>
              </span>
            </label>
          </div>

          <div v-if="preview" class="mt-4 rounded-xl border border-line bg-surface-muted p-3 text-sm" data-testid="creation-real-preview">
            <div class="flex flex-wrap items-center gap-2">
              <span class="font-medium text-content">预览：{{ preview.item_count }} 条</span>
              <code class="max-w-full truncate rounded bg-surface px-2 py-0.5 text-xs" data-testid="creation-real-preview-sha">{{ preview.selection_sha256 }}</code>
            </div>
          </div>

          <div v-if="snapshot" class="mt-4 rounded-xl border border-success/30 bg-success-soft p-3 text-sm text-success-content" data-testid="creation-real-snapshot-locked">
            <p class="font-semibold">快照已锁定并持久化</p>
            <p class="mt-1 break-all text-xs">snapshot_id：{{ snapshot.id }}</p>
            <p class="break-all text-xs">snapshot_sha256：{{ snapshot.snapshot_sha256 }}</p>
          </div>

          <div v-if="errorMessage" class="mt-3 rounded-xl border border-danger/30 bg-danger-soft px-3 py-2 text-sm text-danger-content" role="alert" data-testid="creation-real-error">
            {{ errorMessage }}
          </div>
        </div>

        <div class="shrink-0 rounded-2xl border border-line bg-surface p-3 sm:flex sm:items-center sm:gap-3">
          <p class="text-xs leading-5 text-content-muted">预览指纹变化会被服务端拒绝（409 selection_changed）。</p>
          <div class="mt-2 flex gap-2 sm:ml-auto sm:mt-0">
            <button type="button" data-testid="creation-real-preview-button" class="inline-flex min-h-11 items-center rounded-xl border border-line px-4 text-sm font-medium text-content hover:bg-surface-hover disabled:opacity-40" :disabled="busy || !selectedIds.length" @click="handlePreview">
              {{ previewLoading ? '预览中…' : '预览选择' }}
            </button>
            <button type="button" data-testid="creation-real-lock-button" class="inline-flex min-h-11 items-center rounded-xl bg-primary-500 px-4 text-sm font-semibold text-white hover:bg-primary-600 disabled:opacity-40" :disabled="busy || !preview || preview.item_count === 0" @click="handleLockAndCreate">
              {{ lockLoading ? '锁定并创建…' : '锁定快照并创建写作' }}
            </button>
          </div>
        </div>
      </section>

      <!-- 步骤 2：提纲编辑 / 保存 / 确认 -->
      <section
        v-else-if="currentStep === 'outline' && detail"
        class="mx-auto flex h-full max-w-[1180px] min-h-0 flex-col gap-3 p-3 sm:p-5"
        data-testid="creation-real-outline-step"
      >
        <div class="min-h-0 flex-1 overflow-y-auto rounded-2xl border border-line bg-paper p-4 sm:p-5">
          <div class="flex flex-wrap items-center gap-2">
            <h2 class="text-base font-semibold text-content-strong">事实提纲 · v{{ outlineVersionNo }}</h2>
            <span class="rounded-full bg-success-soft px-2 py-0.5 text-xs text-success-content">已持久化到隔离后端</span>
            <span v-if="outlineDirty" class="text-xs text-warning-content" data-testid="creation-real-outline-dirty">有未保存修改</span>
          </div>
          <p class="mt-1 text-sm text-content-muted">修改后保存为不可变新版本；确认绑定当前提纲版本，来源失效时确认与重放会被封存。</p>

          <div class="mt-4 grid gap-3" data-testid="creation-real-outline-list">
            <label v-for="(para, index) in outlineParagraphs" :key="para.paragraph_id || index" class="block rounded-xl border border-line bg-surface p-3 text-xs text-content-muted">
              <span class="flex flex-wrap items-center gap-2">
                第 {{ index + 1 }} 段 · {{ para.role }}
                <span v-if="para.provenance" class="rounded-full bg-surface-subtle px-2 py-0.5">{{ para.provenance }}</span>
                <span v-if="para.review?.status === 'pending_review'" class="rounded-full bg-warning-soft px-2 py-0.5 text-warning-content">由原文改写，待核对</span>
              </span>
              <textarea
                v-model="para.text"
                rows="2"
                class="mt-2 min-h-16 w-full resize-y rounded-lg border border-line-control bg-surface px-3 py-2 text-sm leading-6 text-content focus:outline-none focus:ring-2 focus:ring-focus/40"
                :data-testid="`creation-real-outline-text-${index}`"
                @input="outlineDirty = true"
              />
            </label>
          </div>

          <div v-if="confirmationMessage" class="mt-3 rounded-xl border border-success/30 bg-success-soft px-3 py-2 text-sm text-success-content" data-testid="creation-real-confirm-notice">{{ confirmationMessage }}</div>
          <div v-if="errorMessage" class="mt-3 rounded-xl border border-danger/30 bg-danger-soft px-3 py-2 text-sm text-danger-content" role="alert" data-testid="creation-real-error">{{ errorMessage }}</div>
        </div>

        <div class="shrink-0 rounded-2xl border border-line bg-surface p-3 sm:flex sm:items-center sm:gap-3">
          <p class="text-xs text-content-muted">保存使用 expected_version 乐观锁；刷新页面后可从服务端读回。</p>
          <div class="mt-2 flex flex-wrap gap-2 sm:ml-auto sm:mt-0">
            <button type="button" data-testid="creation-real-save-outline" class="inline-flex min-h-11 items-center rounded-xl border border-line px-4 text-sm font-medium text-content hover:bg-surface-hover disabled:opacity-40" :disabled="busy || !outlineDirty" @click="handleSaveOutline">
              {{ outlineSaving ? '保存中…' : '保存提纲新版本' }}
            </button>
            <button type="button" data-testid="creation-real-confirm-outline" class="inline-flex min-h-11 items-center rounded-xl bg-primary-500 px-4 text-sm font-semibold text-white hover:bg-primary-600 disabled:opacity-40" :disabled="busy || outlineDirty" @click="handleConfirmOutline">
              {{ confirming ? '确认中…' : `确认提纲 v${outlineVersionNo}` }}
            </button>
            <button type="button" data-testid="creation-real-go-edit" class="inline-flex min-h-11 items-center rounded-xl border border-line px-4 text-sm text-content hover:bg-surface-hover" @click="requestStep('edit')">
              编辑与导出
            </button>
          </div>
        </div>
      </section>

      <!-- 步骤 3：版本历史 / 手动定稿 / 导出 -->
      <section
        v-else-if="currentStep === 'edit' && detail"
        class="mx-auto flex h-full max-w-[1320px] min-h-0 flex-col gap-2 p-2 sm:gap-3 sm:p-5"
        data-testid="creation-real-edit-step"
      >
        <div class="min-h-0 flex-1 overflow-hidden">
          <div class="grid h-full min-h-0 gap-2 lg:grid-cols-[240px_minmax(0,1fr)]">
            <aside class="min-h-0 overflow-y-auto rounded-2xl border border-line bg-surface p-3" data-testid="creation-real-version-history">
              <h2 class="text-sm font-semibold text-content">版本历史（不可变）</h2>
              <p class="mt-1 text-xs text-content-muted">点击版本装载到编辑器；保存只追加新版本。</p>
              <div class="mt-3 grid gap-2">
                <button
                  v-for="summary in detail.versions_summary"
                  :key="summary.id"
                  type="button"
                  :data-testid="`creation-real-version-${summary.version}`"
                  class="min-h-11 rounded-xl border px-3 py-2 text-left text-xs"
                  :class="editVersionNo === summary.version ? 'border-primary-500/40 bg-info-soft text-primary-600' : 'border-line text-content-secondary'"
                  @click="loadVersionForEdit(summary.version)"
                >
                  <span class="font-semibold">v{{ summary.version }} · {{ summary.kind }}/{{ summary.variant }}</span>
                  <span class="mt-0.5 block text-content-muted">{{ summary.paragraph_count }} 段 · {{ formatDate(summary.created_at) }}</span>
                </button>
              </div>
            </aside>

            <div class="min-h-0 overflow-y-auto rounded-2xl border border-line bg-paper p-3 sm:p-5" data-testid="creation-real-edit-pane">
              <div class="flex flex-wrap items-center gap-2">
                <h2 class="text-base font-semibold text-content-strong">编辑定稿 · v{{ editVersionNo }}</h2>
                <span v-if="editDirty" class="text-xs text-warning-content" data-testid="creation-real-edit-dirty">有未保存修改</span>
              </div>
              <label class="mt-3 block text-xs text-content-muted">
                标题
                <input v-model="editTitle" class="mt-1 min-h-11 w-full rounded-xl border border-line-control bg-surface px-3 text-sm text-content" data-testid="creation-real-edit-title" @input="editDirty = true" />
              </label>
              <div class="mt-3 grid gap-3">
                <label v-for="(para, index) in editParagraphs" :key="para.paragraph_id || index" class="block text-xs text-content-muted">
                  第 {{ index + 1 }} 段（{{ para.role }}）
                  <textarea
                    v-model="para.text"
                    rows="3"
                    class="mt-1 w-full resize-y rounded-xl border border-line-control bg-surface px-3 py-2 text-sm leading-7 text-content"
                    :data-testid="`creation-real-edit-para-${index}`"
                    @input="editDirty = true"
                  />
                </label>
              </div>

              <div v-if="editNotice" class="mt-3 rounded-xl border border-success/30 bg-success-soft px-3 py-2 text-sm text-success-content" data-testid="creation-real-edit-notice">{{ editNotice }}</div>
              <div v-if="errorMessage" class="mt-3 rounded-xl border border-danger/30 bg-danger-soft px-3 py-2 text-sm text-danger-content" role="alert" data-testid="creation-real-error">{{ errorMessage }}</div>

              <div class="mt-3 flex flex-wrap gap-2">
                <button type="button" data-testid="creation-real-save-version" class="inline-flex min-h-11 items-center rounded-xl bg-primary-500 px-4 text-sm font-semibold text-white hover:bg-primary-600 disabled:opacity-40" :disabled="busy || !editDirty" @click="handleSaveVersion">
                  {{ versionSaving ? '保存中…' : '手动定稿 / 保存新版本' }}
                </button>
                <button type="button" data-testid="creation-real-export-md" class="inline-flex min-h-11 items-center rounded-xl border border-line px-3 text-sm text-content hover:bg-surface-hover" @click="handleExport('markdown')">导出 Markdown</button>
                <button type="button" data-testid="creation-real-export-json" class="inline-flex min-h-11 items-center rounded-xl border border-line px-3 text-sm text-content hover:bg-surface-hover" @click="handleExport('json')">导出 JSON</button>
              </div>
              <div v-if="exportNotice" class="mt-2 text-xs text-content-muted" data-testid="creation-real-export-notice">{{ exportNotice }}</div>
            </div>
          </div>
        </div>
      </section>

      <section v-else class="grid h-full place-items-center p-6 text-center text-sm text-content-muted" data-testid="creation-real-empty">
        <div>
          <p>当前没有可编辑的写作，请先选材创建。</p>
          <button type="button" class="mt-3 min-h-11 rounded-xl border border-line px-4" @click="currentStep = 'materials'">回到选材</button>
        </div>
      </section>
    </div>

    <div v-if="leaveGuardOpen" class="fixed inset-0 z-40 grid place-items-center bg-black/30 p-4" role="dialog" aria-modal="true" data-testid="creation-real-leave-guard">
      <div class="w-full max-w-sm rounded-2xl border border-line bg-surface p-4 shadow-xl">
        <h3 class="text-base font-semibold text-content">有未保存修改</h3>
        <p class="mt-1 text-sm text-content-secondary">离开本页会丢失当前未保存的提纲/定稿修改，是否继续？</p>
        <div class="mt-4 flex justify-end gap-2">
          <button type="button" class="min-h-11 rounded-xl border border-line px-3 text-sm" data-testid="creation-real-leave-cancel" @click="leaveGuardOpen = false">继续编辑</button>
          <button type="button" class="min-h-11 rounded-xl bg-danger px-3 text-sm text-white" data-testid="creation-real-leave-confirm" @click="confirmLeave">放弃并离开</button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { RouterLink, onBeforeRouteLeave, useRouter } from 'vue-router'
import PageHeader from '@/components/layout/PageHeader.vue'
import { captureAuthScope, isAuthScopeCurrent } from '@/utils/authScope'
import { getToken } from '@/utils/auth'
import {
  getPersonalNote,
  listPersonalNotes,
  previewPersonalNoteMaterials,
  type PersonalNoteSummary,
  type MaterialPreviewResponse
} from '@/queries/personalNotes'

type RealNoteSummary = PersonalNoteSummary & { body?: string }
import {
  confirmWritingOutline,
  createMaterialSnapshot,
  createWriting,
  exportWriting,
  getWritingDetail,
  getWritingVersion,
  newClientRequestId,
  normalizeWritingError,
  saveWritingOutline,
  saveWritingVersion,
  type MaterialSnapshot,
  type WritingDetail,
  type WritingParagraph,
  type WritingVersion
} from '@/queries/personalWritings'

const STORAGE_KEY = 'p3a-real-writing-id'

type StepKey = 'materials' | 'outline' | 'edit'
const steps: Array<{ key: StepKey; label: string }> = [
  { key: 'materials', label: '1 选材快照' },
  { key: 'outline', label: '2 提纲保存/确认' },
  { key: 'edit', label: '3 版本定稿/导出' }
]

const router = useRouter()
const currentStep = ref<StepKey>('materials')
const notes = ref<RealNoteSummary[]>([])
const notesLoading = ref(false)
const selectedIds = ref<string[]>([])
const preview = ref<MaterialPreviewResponse | null>(null)
const previewLoading = ref(false)
const lockLoading = ref(false)
const snapshot = ref<MaterialSnapshot | null>(null)

const detail = ref<WritingDetail | null>(null)
const outlineVersionNo = ref(1)
const outlineParagraphs = ref<WritingParagraph[]>([])
const outlineDirty = ref(false)
const outlineSaving = ref(false)
const confirming = ref(false)
const confirmationMessage = ref('')

const editVersionNo = ref(1)
const editTitle = ref('')
const editParagraphs = ref<WritingParagraph[]>([])
const editDirty = ref(false)
const versionSaving = ref(false)
const editNotice = ref('')
const exportNotice = ref('')

const errorMessage = ref('')
const busy = computed(
  () => previewLoading.value || lockLoading.value || outlineSaving.value || confirming.value || versionSaving.value
)
const leaveGuardOpen = ref(false)
let pendingLeave: (() => void) | null = null
let allowLeaveOnce = false

const isDirty = computed(() => outlineDirty.value || editDirty.value)

function formatDate(value?: string): string {
  if (!value) return ''
  try {
    return new Intl.DateTimeFormat('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }).format(new Date(value))
  } catch {
    return value
  }
}

function identityStillCurrent(tokenBefore: string | null, authSnap: ReturnType<typeof captureAuthScope>): boolean {
  return isAuthScopeCurrent(authSnap) && getToken() === tokenBefore
}

function showError(err: unknown): void {
  const normalized = normalizeWritingError(err)
  errorMessage.value = `[${normalized.code}] ${normalized.message}`
}

async function loadNotes(): Promise<void> {
  notesLoading.value = true
  try {
    const res = await listPersonalNotes({ limit: 50 })
    const summaries = res.items ?? []
    // 列表摘要不含正文；选材页需要预览正文，并发拉取当前修订详情（失败不阻塞勾选）。
    const detailed = await Promise.all(
      summaries.map(async (note) => {
        try {
          const detail = await getPersonalNote(note.id)
          if ('current_revision' in detail) {
            return { ...note, body: detail.current_revision.body }
          }
        } catch {
          // 单条详情失败时保留摘要，正文区显示为空，不影响快照选择。
        }
        return note
      })
    )
    notes.value = detailed
  } catch (err) {
    showError(err)
  } finally {
    notesLoading.value = false
  }
}

function toggleNote(id: string): void {
  if (snapshot.value) return
  if (selectedIds.value.includes(id)) selectedIds.value = selectedIds.value.filter((x) => x !== id)
  else selectedIds.value = [...selectedIds.value, id]
  preview.value = null
  errorMessage.value = ''
}

async function handlePreview(): Promise<void> {
  if (!selectedIds.value.length) {
    errorMessage.value = '至少选择一条素材，空选择不会扩为整库'
    return
  }
  errorMessage.value = ''
  const tokenBefore = getToken()
  const authSnap = captureAuthScope()
  previewLoading.value = true
  try {
    const res = await previewPersonalNoteMaterials({ include_note_ids: [...selectedIds.value], order: 'asc' })
    if (!identityStillCurrent(tokenBefore, authSnap)) return
    preview.value = res
  } catch (err) {
    if (identityStillCurrent(tokenBefore, authSnap)) showError(err)
  } finally {
    if (identityStillCurrent(tokenBefore, authSnap)) previewLoading.value = false
  }
}

function paragraphsFromVersion(version: WritingVersion): WritingParagraph[] {
  return (version.paragraphs ?? []).map((p) => ({ ...p }))
}

async function handleLockAndCreate(): Promise<void> {
  if (!preview.value) return
  errorMessage.value = ''
  const tokenBefore = getToken()
  const authSnap = captureAuthScope()
  lockLoading.value = true
  try {
    const snapRes = await createMaterialSnapshot({
      client_request_id: newClientRequestId('snap'),
      purpose: 'writing',
      selection_mode: 'include_ids',
      selection: { include_note_ids: [...selectedIds.value] },
      expected_selection_sha256: preview.value.selection_sha256
    })
    if (!identityStillCurrent(tokenBefore, authSnap)) return
    snapshot.value = snapRes.snapshot

    const created = await createWriting({
      client_request_id: newClientRequestId('write'),
      snapshot_id: snapRes.snapshot.id,
      title: `真实创作 ${new Date().toLocaleString('zh-CN', { hour12: false })}`
    })
    if (!identityStillCurrent(tokenBefore, authSnap)) return
    sessionStorage.setItem(STORAGE_KEY, created.writing.id)
    await loadDetail(created.writing.id)
    outlineVersionNo.value = created.version.version
    outlineParagraphs.value = paragraphsFromVersion(created.version)
    outlineDirty.value = false
    currentStep.value = 'outline'
  } catch (err) {
    if (identityStillCurrent(tokenBefore, authSnap)) showError(err)
  } finally {
    if (identityStillCurrent(tokenBefore, authSnap)) lockLoading.value = false
  }
}

async function loadDetail(writingId: string): Promise<void> {
  const detailRes = await getWritingDetail(writingId)
  detail.value = detailRes
  if (detailRes.current_version_detail) {
    const v = detailRes.current_version_detail
    if (v.kind === 'outline') {
      outlineVersionNo.value = v.version
      outlineParagraphs.value = paragraphsFromVersion(v)
      outlineDirty.value = false
    }
    editVersionNo.value = v.version
    editTitle.value = v.title ?? detailRes.writing.title ?? ''
    editParagraphs.value = paragraphsFromVersion(v)
    editDirty.value = false
  }
}

async function handleSaveOutline(): Promise<void> {
  if (!detail.value || !outlineDirty.value) return
  errorMessage.value = ''
  const tokenBefore = getToken()
  const authSnap = captureAuthScope()
  outlineSaving.value = true
  try {
    const saved = await saveWritingOutline(detail.value.writing.id, {
      client_request_id: newClientRequestId('outline'),
      expected_version: detail.value.current_version,
      title: detail.value.writing.title ?? undefined,
      paragraphs: outlineParagraphs.value.map((p) => ({
        paragraph_id: p.paragraph_id,
        role: p.role,
        text: p.text
      }))
    })
    if (!identityStillCurrent(tokenBefore, authSnap)) return
    await loadDetail(detail.value.writing.id)
    outlineVersionNo.value = saved.version.version
    outlineParagraphs.value = paragraphsFromVersion(saved.version)
    outlineDirty.value = false
    confirmationMessage.value = `提纲 v${saved.version.version} 已保存并持久化；修改后需重新确认。`
  } catch (err) {
    if (identityStillCurrent(tokenBefore, authSnap)) showError(err)
  } finally {
    if (identityStillCurrent(tokenBefore, authSnap)) outlineSaving.value = false
  }
}

async function handleConfirmOutline(): Promise<void> {
  if (!detail.value) return
  errorMessage.value = ''
  const tokenBefore = getToken()
  const authSnap = captureAuthScope()
  confirming.value = true
  try {
    await confirmWritingOutline(detail.value.writing.id, outlineVersionNo.value, newClientRequestId('conf'))
    if (!identityStillCurrent(tokenBefore, authSnap)) return
    await loadDetail(detail.value.writing.id)
    confirmationMessage.value = `提纲 v${outlineVersionNo.value} 已确认（服务端幂等记录）。`
  } catch (err) {
    if (identityStillCurrent(tokenBefore, authSnap)) showError(err)
  } finally {
    if (identityStillCurrent(tokenBefore, authSnap)) confirming.value = false
  }
}

async function loadVersionForEdit(versionNo: number): Promise<void> {
  if (!detail.value) return
  if (editDirty.value && versionNo !== editVersionNo.value) {
    openLeaveGuard('切换版本会丢弃当前未保存修改，是否继续？', () => {
      void applyVersion(versionNo)
    })
    return
  }
  await applyVersion(versionNo)
}

async function applyVersion(versionNo: number): Promise<void> {
  if (!detail.value) return
  const tokenBefore = getToken()
  const authSnap = captureAuthScope()
  const res = await getWritingVersion(detail.value.writing.id, versionNo)
  if (!identityStillCurrent(tokenBefore, authSnap)) return
  editVersionNo.value = res.version.version
  editTitle.value = res.version.title ?? detail.value.writing.title ?? ''
  editParagraphs.value = paragraphsFromVersion(res.version)
  editDirty.value = false
  editNotice.value = `已装载 v${versionNo}（只读历史可作为恢复底稿，保存将追加新版本）。`
}

async function handleSaveVersion(): Promise<void> {
  if (!detail.value || !editDirty.value) return
  errorMessage.value = ''
  editNotice.value = ''
  const tokenBefore = getToken()
  const authSnap = captureAuthScope()
  versionSaving.value = true
  try {
    const saved = await saveWritingVersion(detail.value.writing.id, {
      client_request_id: newClientRequestId('final'),
      expected_version: detail.value.current_version,
      title: editTitle.value,
      paragraphs: editParagraphs.value.map((p) => ({
        paragraph_id: p.paragraph_id,
        role: p.role,
        text: p.text
      }))
    })
    if (!identityStillCurrent(tokenBefore, authSnap)) return
    await loadDetail(detail.value.writing.id)
    editVersionNo.value = saved.version.version
    editTitle.value = saved.version.title ?? editTitle.value
    editParagraphs.value = paragraphsFromVersion(saved.version)
    editDirty.value = false
    editNotice.value = `已手动定稿并追加 v${saved.version.version}；历史版本保持不可变。`
  } catch (err) {
    if (identityStillCurrent(tokenBefore, authSnap)) showError(err)
  } finally {
    if (identityStillCurrent(tokenBefore, authSnap)) versionSaving.value = false
  }
}

async function handleExport(format: 'markdown' | 'json'): Promise<void> {
  if (!detail.value) return
  errorMessage.value = ''
  exportNotice.value = ''
  try {
    const blob = await exportWriting(detail.value.writing.id, format, editVersionNo.value)
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = `zhilan-writing-real-v${editVersionNo.value}.${format === 'json' ? 'json' : 'md'}`
    anchor.click()
    URL.revokeObjectURL(url)
    exportNotice.value = `已从服务端导出 v${editVersionNo.value} 的 ${format.toUpperCase()}（含失效脱敏语义）。`
  } catch (err) {
    showError(err)
  }
}

function isStepAvailable(step: StepKey): boolean {
  if (step === 'materials') return true
  return !!detail.value
}

function requestStep(step: StepKey): void {
  if (step === currentStep.value || !isStepAvailable(step)) return
  if (isDirty.value) {
    openLeaveGuard('切换步骤会丢失未保存修改，是否继续？', () => {
      outlineDirty.value = false
      editDirty.value = false
      currentStep.value = step
    })
    return
  }
  currentStep.value = step
}

function openLeaveGuard(message: string, action: () => void): void {
  leaveGuardOpen.value = true
  pendingLeave = action
  void message
}

function confirmLeave(): void {
  const action = pendingLeave
  leaveGuardOpen.value = false
  pendingLeave = null
  action?.()
}

function requestResetWriting(): void {
  const reset = () => {
    sessionStorage.removeItem(STORAGE_KEY)
    detail.value = null
    snapshot.value = null
    preview.value = null
    selectedIds.value = []
    outlineParagraphs.value = []
    editParagraphs.value = []
    outlineDirty.value = false
    editDirty.value = false
    confirmationMessage.value = ''
    editNotice.value = ''
    errorMessage.value = ''
    currentStep.value = 'materials'
    void loadNotes()
  }
  if (isDirty.value) openLeaveGuard('新建写作会清空当前未保存修改，是否继续？', reset)
  else reset()
}

function handleBeforeUnload(event: BeforeUnloadEvent): void {
  if (isDirty.value) {
    event.preventDefault()
    event.returnValue = ''
  }
}

onBeforeRouteLeave(() => {
  if (allowLeaveOnce) {
    allowLeaveOnce = false
    return true
  }
  if (!isDirty.value) return true
  openLeaveGuard('离开创作页会丢失未保存修改，是否继续？', () => {
    outlineDirty.value = false
    editDirty.value = false
    allowLeaveOnce = true
    void router.push('/personal/creation').catch(() => {
      allowLeaveOnce = false
    })
  })
  return false
})

onMounted(async () => {
  window.addEventListener('beforeunload', handleBeforeUnload)
  await loadNotes()
  const writingId = sessionStorage.getItem(STORAGE_KEY)
  if (writingId) {
    try {
      await loadDetail(writingId)
      currentStep.value = detail.value?.current_version_detail?.kind === 'outline' ? 'outline' : 'edit'
    } catch {
      sessionStorage.removeItem(STORAGE_KEY)
    }
  }
})

onBeforeUnmount(() => {
  window.removeEventListener('beforeunload', handleBeforeUnload)
})
</script>
