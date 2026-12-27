/**
 * 活动涟漪生命周期管理（方案 §4：1.6s 一周期、最多三轮，取消/完成/失败/离页立即停止）。
 *
 * 双层保障：
 * - CSS `.ripple-active` 自身限定 `animation-iteration-count: 3`，动画最多跑三轮即停；
 * - 本控制器/组合式函数把 `.ripple-active` 与真实活动状态绑定：状态结束、取消、错误、路由离开、
 *   组件卸载或减少动态效果开启时立即移除类，并兜底在 3 周期结束后切回静态状态。
 */
import { getCurrentScope, inject, onScopeDispose, readonly, ref, watch, type Ref } from 'vue'
import { routeLocationKey } from 'vue-router'

export const RIPPLE_CYCLE_MS = 1600
export const RIPPLE_MAX_CYCLES = 3

export type RippleStopReason =
  | 'completed'
  | 'cancelled'
  | 'failed'
  | 'navigated'
  | 'disposed'
  | 'reduced-motion'
  | 'stopped'

type TimerHandle = ReturnType<typeof setTimeout>

export interface ActivityRippleOptions {
  cycleMs?: number
  maxCycles?: number
  reducedMotion?: () => boolean
}

/**
 * 纯状态机（不依赖 Vue 组件实例，便于 fake timer 单测与业务层显式调用）。
 */
export function createActivityRippleController(options: ActivityRippleOptions = {}) {
  const cycleMs = options.cycleMs ?? RIPPLE_CYCLE_MS
  const maxCycles = options.maxCycles ?? RIPPLE_MAX_CYCLES
  const isReducedMotion = options.reducedMotion ?? (() => false)

  let active = false
  let reason: RippleStopReason | null = null
  let timer: TimerHandle | null = null
  const listeners = new Set<(active: boolean, reason: RippleStopReason | null) => void>()

  function clearTimer() {
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
  }

  function emit() {
    for (const listener of listeners) listener(active, reason)
  }

  function stop(nextReason: RippleStopReason = 'stopped') {
    clearTimer()
    const changed = active || reason !== nextReason
    active = false
    reason = nextReason
    if (changed) emit()
  }

  function start(): boolean {
    clearTimer()
    if (isReducedMotion()) {
      active = false
      reason = 'reduced-motion'
      emit()
      return false
    }
    active = true
    reason = null
    emit()
    timer = setTimeout(() => {
      stop('completed')
    }, cycleMs * maxCycles)
    return true
  }

  return {
    isActive: () => active,
    getReason: () => reason,
    start,
    stop,
    onChange(listener: (active: boolean, reason: RippleStopReason | null) => void) {
      listeners.add(listener)
      return () => {
        listeners.delete(listener)
      }
    },
  }
}

/**
 * Vue 组合式函数：
 * - 传入 `source` 时，true→开始、false→取消停止；
 * - 路由 fullPath 变化自动按 `navigated` 停止；
 * - 组件卸载自动按 `disposed` 停止并清理监听；
 * - 系统减少动态效果开启时不启动，运行中开启立即停。
 */
export function useActivityRipple(source?: Ref<boolean>, cycleMs?: number) {
  const media =
    typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia('(prefers-reduced-motion: reduce)')
      : null

  const controller = createActivityRippleController({
    cycleMs,
    reducedMotion: () => Boolean(media?.matches),
  })

  const rippleActive = ref(false)
  const lastStopReason = ref<RippleStopReason | null>(null)

  const unsubscribe = controller.onChange((active, reason) => {
    rippleActive.value = active
    lastStopReason.value = reason
  })

  const onMediaChange = () => {
    if (media?.matches && controller.isActive()) controller.stop('reduced-motion')
  }
  media?.addEventListener?.('change', onMediaChange)

  if (source) {
    watch(
      source,
      (value) => {
        if (value) controller.start()
        else controller.stop('cancelled')
      },
      { immediate: true }
    )
  }

  // 无路由环境（单测/纯组件挂载）下 inject 返回 undefined，不报警告
  const route = inject(routeLocationKey, undefined)
  if (route) {
    watch(
      () => route.fullPath,
      () => {
        if (controller.isActive()) controller.stop('navigated')
      }
    )
  }

  if (getCurrentScope()) {
    onScopeDispose(() => {
      // 先停止并通知订阅者（同步刷新 rippleActive/lastStopReason），再退订与释放资源
      controller.stop('disposed')
      unsubscribe()
      media?.removeEventListener?.('change', onMediaChange)
    })
  }

  return {
    rippleActive: readonly(rippleActive),
    lastStopReason: readonly(lastStopReason),
    start: () => controller.start(),
    stop: (reason: RippleStopReason = 'stopped') => controller.stop(reason),
  }
}
