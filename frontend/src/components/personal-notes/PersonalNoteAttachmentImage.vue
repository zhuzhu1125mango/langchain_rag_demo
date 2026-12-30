<script setup lang="ts">
/**
 * P1-04 授权图片加载器：只通过带 JWT 的后端 content 接口取 Blob，
 * 不拼接公开 URL；切换附件、关闭预览或卸载时释放 ObjectURL。
 */
import { onBeforeUnmount, ref, watch } from 'vue'
import { fetchPersonalNoteAttachmentContent, normalizePersonalNotesError } from '@/queries/personalNotes'
import { captureAuthScope, isAuthScopeCurrent } from '@/utils/authScope'

const props = withDefaults(
  defineProps<{
    attachmentId: string
    variant?: 'original' | 'thumb'
    alt: string
    compact?: boolean
  }>(),
  { variant: 'thumb', compact: false }
)

const url = ref('')
const loading = ref(true)
const error = ref('')
let requestSeq = 0
let activeUrl = ''
let disposed = false

function revokeUrl(): void {
  if (activeUrl) {
    URL.revokeObjectURL(activeUrl)
    activeUrl = ''
  }
  url.value = ''
}

async function load(): Promise<void> {
  const seq = ++requestSeq
  const authSnap = captureAuthScope()
  loading.value = true
  error.value = ''
  revokeUrl()
  try {
    const blob = await fetchPersonalNoteAttachmentContent(props.attachmentId, props.variant)
    if (disposed || seq !== requestSeq || !isAuthScopeCurrent(authSnap)) {
      return
    }
    const nextUrl = URL.createObjectURL(blob)
    activeUrl = nextUrl
    url.value = nextUrl
  } catch (caught) {
    if (disposed || seq !== requestSeq || !isAuthScopeCurrent(authSnap)) return
    error.value = normalizePersonalNotesError(caught).message
  } finally {
    if (!disposed && seq === requestSeq) loading.value = false
  }
}

function handleImageError(): void {
  revokeUrl()
  error.value = '图片预览加载失败，请重试'
  loading.value = false
}

watch(
  () => [props.attachmentId, props.variant],
  () => void load(),
  { immediate: true }
)

onBeforeUnmount(() => {
  disposed = true
  requestSeq += 1
  revokeUrl()
})
</script>

<template>
  <span
    class="attachment-image-root inline-flex min-w-0 items-center justify-center overflow-hidden rounded-xl bg-surface-soft"
    :class="compact ? 'h-20 w-20' : 'h-full w-full'"
    data-testid="attachment-authorized-image"
  >
    <img
      v-if="url && !error"
      :src="url"
      :alt="alt"
      class="max-h-full max-w-full object-contain"
      :class="compact ? 'h-20 w-20 object-cover' : 'h-auto w-auto'"
      loading="lazy"
      decoding="async"
      data-testid="attachment-image-img"
      @error="handleImageError"
    />
    <span
      v-else-if="loading"
      class="px-2 text-center text-[11px] text-content-muted"
      data-testid="attachment-image-loading"
      role="status"
    >
      授权加载中…
    </span>
    <span v-else class="flex min-w-0 flex-col items-center gap-1 px-2 text-center" data-testid="attachment-image-error">
      <span class="text-[11px] leading-snug text-danger-content">{{ error || '图片不可读' }}</span>
      <button
        type="button"
        class="min-h-8 rounded-lg border border-line bg-surface px-2 text-[11px] text-primary-600"
        data-testid="attachment-image-retry"
        @click="load"
      >
        重试
      </button>
    </span>
  </span>
</template>
