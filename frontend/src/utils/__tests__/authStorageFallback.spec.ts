/**
 * R6：sessionStorage 被禁用时 token 与显式退出标记仍可在内存中工作，
 * 登录/路由链路不抛 SecurityError。
 */
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import {
  clearExplicitLogout,
  clearToken,
  getToken,
  isExplicitlyLoggedOut,
  markExplicitLogout,
  setToken
} from '../auth'
import { __resetSafeStorageForTest } from '../safeStorage'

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

describe('auth 存储不可用降级', () => {
  beforeEach(() => {
    blockStorage()
    __resetSafeStorageForTest()
  })

  afterEach(() => {
    clearToken()
    clearExplicitLogout()
    restoreStorage()
    __resetSafeStorageForTest()
  })

  it('token 读写/清除走内存降级且不抛异常', () => {
    expect(getToken()).toBeNull()
    expect(() => setToken('jwt-abc')).not.toThrow()
    expect(getToken()).toBe('jwt-abc')
    expect(() => clearToken()).not.toThrow()
    expect(getToken()).toBeNull()
  })

  it('显式退出标记在内存中保持语义，清除后恢复', () => {
    expect(isExplicitlyLoggedOut()).toBe(false)
    markExplicitLogout()
    expect(isExplicitlyLoggedOut()).toBe(true)
    clearExplicitLogout()
    expect(isExplicitlyLoggedOut()).toBe(false)
  })

  it('token 与退出标记在同一降级会话内共存', () => {
    setToken('jwt-x')
    markExplicitLogout()
    expect(getToken()).toBe('jwt-x')
    expect(isExplicitlyLoggedOut()).toBe(true)
  })
})
