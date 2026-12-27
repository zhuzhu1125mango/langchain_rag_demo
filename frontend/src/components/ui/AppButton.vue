<template>
  <button
    :type="type"
    :disabled="disabled || loading"
    :aria-busy="loading || undefined"
    :class="classes"
  >
    <Loader2 v-if="loading" class="w-4 h-4 animate-spin" aria-hidden="true" />
    <slot />
  </button>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { Loader2 } from '@lucide/vue'

type ButtonVariant =
  | 'primary'
  | 'primary-soft'
  | 'primary-ghost'
  | 'secondary'
  | 'ghost'
  | 'outline'
  | 'danger'
  | 'danger-ghost'
  | 'success'
type ButtonSize = 'xs' | 'sm' | 'md' | 'lg' | 'nav' | 'icon'

const props = withDefaults(defineProps<{
  variant?: ButtonVariant
  size?: ButtonSize
  type?: 'button' | 'submit' | 'reset'
  disabled?: boolean
  loading?: boolean
  block?: boolean
}>(), {
  variant: 'secondary',
  size: 'md',
  type: 'button',
  disabled: false,
  loading: false,
  block: false,
})

const SIZES: Record<ButtonSize, string> = {
  xs: 'px-2 py-1 text-xs',
  sm: 'px-3 py-1.5 text-xs',
  md: 'px-4 py-2 text-sm',
  lg: 'px-5 py-2.5 text-sm',
  nav: 'px-2 sm:px-3 py-2 text-sm',
  icon: 'p-1.5',
}

const VARIANTS: Record<ButtonVariant, string> = {
  primary: 'bg-primary-500 text-on-accent enabled:hover:bg-primary-600',
  'primary-soft': 'bg-info-soft text-info-content enabled:hover:bg-info-hover',
  'primary-ghost': 'text-link enabled:hover:bg-info-soft',
  secondary: 'bg-surface-subtle text-content-secondary enabled:hover:bg-surface-hover-strong',
  ghost: 'text-content-tertiary enabled:hover:bg-surface-hover enabled:hover:text-content',
  outline:
    'border border-line-control bg-surface text-content-secondary enabled:hover:bg-surface-hover enabled:hover:border-primary-500',
  danger: 'bg-danger text-on-accent enabled:hover:bg-danger-hover',
  'danger-ghost': 'text-danger-content enabled:hover:bg-danger-soft',
  success: 'bg-success text-on-accent enabled:hover:bg-success-hover',
}

const classes = computed(() => [
  'inline-flex items-center justify-center gap-2 font-medium rounded-control',
  'transition-colors duration-[var(--motion-fast)] ease-[var(--ease-standard)]',
  // 焦点环统一由全局 :focus-visible 提供，避免 outline 与 ring 叠加成「双框」
  'focus:outline-none',
  'disabled:opacity-50 disabled:cursor-not-allowed',
  SIZES[props.size],
  VARIANTS[props.variant],
  props.block ? 'w-full' : '',
])
</script>
