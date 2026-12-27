import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, nextTick, ref, type Ref } from 'vue'
import { mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import {
  RIPPLE_CYCLE_MS,
  RIPPLE_MAX_CYCLES,
  createActivityRippleController,
  useActivityRipple,
} from '../useActivityRipple'

describe('活动涟漪控制器：最多三轮与立即终止', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  it('三轮周期结束后自动转为静态停止态，不进入第四轮', () => {
    const controller = createActivityRippleController()
    expect(controller.start()).toBe(true)
    expect(controller.isActive()).toBe(true)
    vi.advanceTimersByTime(RIPPLE_CYCLE_MS * RIPPLE_MAX_CYCLES - 1)
    expect(controller.isActive()).toBe(true)
    vi.advanceTimersByTime(1)
    expect(controller.isActive()).toBe(false)
    expect(controller.getReason()).toBe('completed')
    vi.advanceTimersByTime(10000)
    expect(controller.isActive()).toBe(false)
  })

  it('取消、失败、离页、显式停止均立即清掉动画并取消定时器', () => {
    for (const reason of ['cancelled', 'failed', 'navigated', 'stopped'] as const) {
      const controller = createActivityRippleController()
      controller.start()
      vi.advanceTimersByTime(500)
      controller.stop(reason)
      expect(controller.isActive()).toBe(false)
      expect(controller.getReason()).toBe(reason)
      vi.advanceTimersByTime(10000)
      expect(controller.isActive()).toBe(false)
    }
  })

  it('重复启动重置三轮计时；减少动态效果下不启动', () => {
    const controller = createActivityRippleController()
    controller.start()
    vi.advanceTimersByTime(4000)
    controller.start()
    vi.advanceTimersByTime(4500)
    expect(controller.isActive()).toBe(true)
    vi.advanceTimersByTime(300)
    expect(controller.isActive()).toBe(false)

    let reduced = true
    const reducedController = createActivityRippleController({ reducedMotion: () => reduced })
    expect(reducedController.start()).toBe(false)
    expect(reducedController.isActive()).toBe(false)
    expect(reducedController.getReason()).toBe('reduced-motion')
    reduced = false
    expect(reducedController.start()).toBe(true)
    reduced = true
    reducedController.stop('reduced-motion')
    expect(reducedController.isActive()).toBe(false)
  })
})

describe('useActivityRipple：组件卸载、路由切换与源状态联动', () => {
  it('source 变 false、切换路由、组件卸载都会停止涟漪', async () => {
    const source = ref(true)
    let api: ReturnType<typeof useActivityRipple> | undefined
    const requireApi = () => {
      if (!api) throw new Error('useActivityRipple 未初始化')
      return api
    }

    const routes = [
      { path: '/', component: { template: '<div />' } },
      { path: '/other', component: { template: '<div />' } },
    ]
    const router = createRouter({ history: createMemoryHistory(), routes })
    await router.push('/')
    await router.isReady()

    const Harness = defineComponent({
      setup() {
        api = useActivityRipple(source as Ref<boolean>)
        return () => null
      },
    })
    const wrapper = mount(Harness, { global: { plugins: [router] } })
    expect(requireApi().rippleActive.value).toBe(true)

    source.value = false
    await nextTick()
    expect(requireApi().rippleActive.value).toBe(false)
    expect(requireApi().lastStopReason.value).toBe('cancelled')

    source.value = true
    await nextTick()
    expect(requireApi().rippleActive.value).toBe(true)
    await router.push('/other')
    await nextTick()
    expect(requireApi().rippleActive.value).toBe(false)
    expect(requireApi().lastStopReason.value).toBe('navigated')

    // 模拟新一轮活动启动后再卸载组件
    source.value = false
    await nextTick()
    source.value = true
    await nextTick()
    expect(requireApi().rippleActive.value).toBe(true)
    wrapper.unmount()
    expect(requireApi().rippleActive.value).toBe(false)
    expect(requireApi().lastStopReason.value).toBe('disposed')
  })
})
