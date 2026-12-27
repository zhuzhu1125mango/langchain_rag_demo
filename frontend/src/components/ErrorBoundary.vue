<template>
  <slot v-if="!hasError" />
  <div v-else class="h-full min-h-screen flex items-center justify-center p-6" data-testid="error-boundary">
    <div class="max-w-md w-full bg-surface border border-red-200 dark:border-red-800 rounded-2xl p-6 text-center shadow-lg" role="alert">
      <AlertOctagon class="w-10 h-10 text-red-500 mx-auto mb-3" />
      <h2 class="text-base font-semibold text-content mb-1">页面出现异常</h2>
      <p class="text-xs text-content-muted mb-3">
        渲染过程发生未预期错误，该区域已停止工作。可尝试重置恢复；若反复出现请刷新页面。
      </p>
      <pre class="text-left text-xs text-content-tertiary bg-surface-muted rounded-lg p-2 mb-4 overflow-auto max-h-32 whitespace-pre-wrap">{{ errorMessage }}</pre>
      <AppButton variant="primary" @click="reset">
        尝试恢复
      </AppButton>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 全局错误边界（W6 #42）。
 *
 * onErrorCaptured 捕获子树（router-view 渲染的页面组件树）的渲染/生命周期
 * 错误，替换为兜底 UI，避免单个视图崩溃导致整页白屏；「尝试恢复」仅清除
 * 错误态重新渲染，不回滚已产生的副作用。事件处理器内未捕获的异步错误
 * 不经过此边界，由 main.ts 的 app.config.errorHandler 全局兜底。
 */
import { ref, onErrorCaptured } from 'vue'
import { AlertOctagon } from '@lucide/vue'
import { AppButton } from '@/components/ui'

declare global {
  interface Window {
    __appRuntimeErrors?: string[]
  }
}

const hasError = ref(false)
const errorMessage = ref('')

onErrorCaptured((err, _instance, info) => {
  hasError.value = true
  errorMessage.value = `${err instanceof Error ? err.message : String(err)}\n[hook: ${info}]`
  // 不静默：展示兜底 UI、记录到全局错误账本并输出完整堆栈供排障/测试门禁检查
  window.__appRuntimeErrors?.push(`[ErrorBoundary] ${errorMessage.value}`)
  console.error('[ErrorBoundary] 捕获子树错误:', err, info)
  // 返回 false 阻止错误继续向上传播（避免重复触发 app.config.errorHandler）
  return false
})

function reset(): void {
  hasError.value = false
  errorMessage.value = ''
}
</script>
