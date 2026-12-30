/**
 * R6：localStorage/sessionStorage 均抛 SecurityError 时，路由守卫
 * （含 api_key 读取与显式退出标记）不得抛异常或白屏。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// 避免懒加载完整视图（含 Pinia/devtools 等测试环境副作用），本用例只验证守卫决策。
vi.mock('@/views/ChatView.vue', () => ({
  default: { name: 'ChatViewStub', template: '<div />' }
}))
vi.mock('@/views/LoginView.vue', () => ({
  default: { name: 'LoginViewStub', template: '<div />' }
}))

import router from '@/router'
import { clearExplicitLogout, markExplicitLogout } from '@/utils/auth'
import { __resetSafeStorageForTest, safeLocalStorage } from '@/utils/safeStorage'

const STORAGE_NAMES = ['localStorage', 'sessionStorage'] as const
const originals: Partial<Record<(typeof STORAGE_NAMES)[number], PropertyDescriptor>> = {}

function blockStorage(): void {
  for (const name of STORAGE_NAMES) {
    originals[name] =
      Object.getOwnPropertyDescriptor(window, name) ??
      Object.getOwnPropertyDescriptor(Window.prototype, name)
    Object.defineProperty(window, name, {
      configurable: true,
      get() {
        throw new DOMException(`${name} unavailable`, 'SecurityError')
      }
    })
  }
}

function restoreStorage(): void {
  for (const name of STORAGE_NAMES) {
    delete (window as unknown as Record<string, unknown>)[name]
    const descriptor = originals[name]
    if (descriptor) {
      const target = Object.getOwnPropertyDescriptor(window, name) ? window : Window.prototype
      Object.defineProperty(target, name, descriptor)
    }
  }
}

describe('路由守卫存储不可用降级', () => {
  beforeEach(() => {
    blockStorage()
    __resetSafeStorageForTest()
    clearExplicitLogout()
    safeLocalStorage.clear()
  })

  afterEach(() => {
    clearExplicitLogout()
    safeLocalStorage.clear()
    restoreStorage()
    __resetSafeStorageForTest()
  })

  it('公开登录页可进入；无 token/api_key 时受保护路由重定向 Login 且不抛错', async () => {
    await router.push('/login')
    expect(router.currentRoute.value.name).toBe('Login')

    await router.push('/')
    expect(router.currentRoute.value.name).toBe('Login')
  })

  it('内存降级中的 api_key 可放行；显式退出标记优先拦截，清除后恢复', async () => {
    safeLocalStorage.setItem('api_key', 'memory-api-key')

    await router.push('/')
    expect(router.currentRoute.value.name).toBe('Chat')

    markExplicitLogout()
    await router.push('/knowledge-base')
    expect(router.currentRoute.value.name).toBe('Login')

    clearExplicitLogout()
    await router.push('/')
    expect(router.currentRoute.value.name).toBe('Chat')
  })
})
