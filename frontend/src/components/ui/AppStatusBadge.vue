<template>
  <AppBadge
    :variant="meta.variant"
    :size="size"
    :title="meta.code ? `原始状态：${meta.code}` : '未提供状态码'"
    :data-status="meta.code"
    :data-status-domain="domain"
    :data-unknown="meta.unknown ? 'true' : undefined"
  >
    <component :is="iconComponent" class="w-3 h-3 shrink-0" aria-hidden="true" />
    <span>{{ meta.label }}</span>
    <code v-if="meta.unknown && meta.code" class="font-mono text-[11px] leading-none break-all">
      {{ meta.code }}
    </code>
  </AppBadge>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { Component } from 'vue'
import {
  CheckCircle2,
  XCircle,
  TriangleAlert,
  CircleHelp,
  CircleMinus,
  Ban,
  Clock3,
} from '@lucide/vue'
import AppBadge from './AppBadge.vue'
import { presentStatus, type StatusDomain, type StatusIconKey } from './status'

const props = withDefaults(defineProps<{
  status: unknown
  domain?: StatusDomain
  size?: 'sm' | 'md'
}>(), {
  domain: 'stage',
  size: 'sm',
})

const ICONS: Record<StatusIconKey, Component> = {
  'check-circle': CheckCircle2,
  'x-circle': XCircle,
  'alert-triangle': TriangleAlert,
  'help-circle': CircleHelp,
  'minus-circle': CircleMinus,
  'ban': Ban,
  'clock': Clock3,
}

const meta = computed(() => presentStatus(props.status, props.domain))
const iconComponent = computed(() => ICONS[meta.value.icon])
</script>
