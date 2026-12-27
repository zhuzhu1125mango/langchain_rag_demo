<template>
  <header class="app-page-header" data-testid="app-page-header">
    <div class="app-page-header-main">
      <h1 class="app-page-header-title" data-testid="app-page-header-title">{{ title }}</h1>
      <p v-if="context" class="app-page-header-context" data-testid="app-page-header-context">{{ context }}</p>
      <slot name="meta" />
    </div>
    <div v-if="$slots.actions" class="app-page-header-actions" data-testid="app-page-header-actions">
      <slot name="actions" />
    </div>
  </header>
</template>

<script setup lang="ts">
/**
 * 统一页头约定组件（VIS-5 提供，VIS-6/7 逐页接入）：
 * - 第一行：主标题（22/30 桌面、20/28 手机）+ 右侧动作区（最多一个高强调主操作由调用方自律）；
 * - 上下文行：只放当前任务范围（如仓库、短提交号、采集时间），长值自动换行（anywhere）；
 * - 没有上下文时省略第二行，不伪造当前 HEAD 或项目标识。
 */
withDefaults(
  defineProps<{
    title: string
    context?: string
  }>(),
  {
    context: '',
  }
)
</script>
