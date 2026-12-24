<template>
  <AppDialog v-model="visible" title="发现未注册模型" width="560px">
    <div class="space-y-3">
      <p class="text-sm text-content-secondary">
        Provider 上有尚未注册到系统的模型。确认后会写入模型配置（能力按模型名保守推断为 chat+stream / embedding / rerank，可在模型列表中再调整），
        不会自动修改任务路由。
      </p>
      <div class="max-h-72 overflow-auto space-y-2">
        <div
          v-for="group in groups"
          :key="group.provider_id"
          class="rounded-xl border border-line bg-surface-subtle p-3"
        >
          <div class="flex items-center justify-between gap-2 mb-1">
            <span class="text-sm font-medium text-content">{{ group.provider_name }}</span>
            <button
              type="button"
              class="text-xs text-primary-600 hover:underline"
              @click="toggleGroup(group)"
            >
              {{ group.items.every(item => item.selected) ? '取消全选' : '全选' }}
            </button>
          </div>
          <label
            v-for="item in group.items"
            :key="item.model_name"
            class="flex items-center gap-2 py-1 text-sm text-content cursor-pointer"
          >
            <input v-model="item.selected" type="checkbox" class="rounded border-line-strong text-primary-600" />
            <span class="break-all">{{ item.model_name }}</span>
          </label>
        </div>
      </div>
      <p v-if="failedProviders.length" class="text-xs text-amber-600 dark:text-amber-400">
        以下 Provider 本次探测失败（其模型未列出）：{{ failedText }}
      </p>
    </div>
    <template #footer>
      <AppButton variant="secondary" size="sm" @click="visible = false">暂不注册</AppButton>
      <AppButton
        variant="primary"
        size="sm"
        :disabled="!selectedCount"
        :loading="registering"
        @click="confirmRegister"
      >
        确认注册（{{ selectedCount }}）
      </AppButton>
    </template>
  </AppDialog>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { AppButton, AppDialog } from '@/components/ui'
import { useModelDiscovery, type DiscoveryItem } from '@/composables/useModelDiscovery'

/**
 * 未注册模型确认弹窗。
 *
 * 应用启动时由 App.vue 静默触发一次发现，或由模型服务页「发现模型」按钮手动触发；
 * 只有存在未注册模型时才显示，用户确认后才写 DB（先提示、后确认）。
 */
const { visible, registering, providers, items, confirmRegister } = useModelDiscovery()

interface DiscoveryGroup {
  provider_id: string
  provider_name: string
  items: DiscoveryItem[]
}

const groups = computed<DiscoveryGroup[]>(() => {
  const map = new Map<string, DiscoveryGroup>()
  for (const item of items.value) {
    let group = map.get(item.provider_id)
    if (!group) {
      group = { provider_id: item.provider_id, provider_name: item.provider_name, items: [] }
      map.set(item.provider_id, group)
    }
    group.items.push(item)
  }
  return [...map.values()]
})

const selectedCount = computed(() => items.value.filter(item => item.selected).length)
const failedProviders = computed(() => providers.value.filter(p => !p.ok))
const failedText = computed(() =>
  failedProviders.value.map(p => `${p.provider_name}（${p.error || '连接失败'}）`).join('；')
)

function toggleGroup(group: DiscoveryGroup): void {
  const next = !group.items.every(item => item.selected)
  for (const item of group.items) item.selected = next
}
</script>
