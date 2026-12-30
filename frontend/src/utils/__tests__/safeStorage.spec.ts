/**
 * R6：存储不可用（SecurityError）时统一安全访问层降级到内存 Map。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  __resetSafeStorageForTest,
  safeLocalStorage,
  safeSessionStorage
} from '../safeStorage'

const STORAGE_NAMES = ['localStorage', 'sessionStorage'] as const
const originalDescriptors: Partial<Record<(typeof STORAGE_NAMES)[number], PropertyDescriptor>> = {}
const originalTargets = new Map<(typeof STORAGE_NAMES)[number], object>()

function blockAllStorage(): void {
  for (const name of STORAGE_NAMES) {
    const own = Object.getOwnPropertyDescriptor(window, name)
    const proto = Object.getOwnPropertyDescriptor(Window.prototype, name)
    if (own) {
      originalTargets.set(name, window)
      originalDescriptors[name] = own
    } else if (proto) {
      originalTargets.set(name, Window.prototype)
      originalDescriptors[name] = proto
    }
    Object.defineProperty(window, name, {
      configurable: true,
      get() {
        throw new DOMException(`${name} is unavailable`, 'SecurityError')
      }
    })
  }
}

function restoreAllStorage(): void {
  for (const name of STORAGE_NAMES) {
    delete (window as unknown as Record<string, unknown>)[name]
    const descriptor = originalDescriptors[name]
    const target = originalTargets.get(name)
    if (descriptor && target) {
      Object.defineProperty(target, name, descriptor)
    }
  }
}

describe('safeStorage 正常存储', () => {
  beforeEach(() => __resetSafeStorageForTest())
  afterEach(() => __resetSafeStorageForTest())

  it('原生可用时不降级，读写与 window.localStorage 是同一实例', () => {
    expect(safeLocalStorage.degraded).toBe(false)
    safeLocalStorage.setItem('r6-key', 'v1')
    expect(window.localStorage.getItem('r6-key')).toBe('v1')
    expect(safeLocalStorage.getItem('r6-key')).toBe('v1')
    expect(safeLocalStorage.length).toBe(window.localStorage.length)
    safeLocalStorage.removeItem('r6-key')
    expect(window.localStorage.getItem('r6-key')).toBeNull()
  })

  it('sessionStorage 同样透传原生实例', () => {
    expect(safeSessionStorage.degraded).toBe(false)
    safeSessionStorage.setItem('r6-s', 'x')
    expect(window.sessionStorage.getItem('r6-s')).toBe('x')
    safeSessionStorage.clear()
    expect(safeSessionStorage.length).toBe(0)
  })
})

describe('safeStorage SecurityError 降级', () => {
  beforeEach(() => {
    blockAllStorage()
    __resetSafeStorageForTest()
  })
  afterEach(() => {
    restoreAllStorage()
    __resetSafeStorageForTest()
  })

  it('两个存储 getter 均抛 SecurityError 时标记 degraded 且读写不抛异常', () => {
    expect(safeLocalStorage.degraded).toBe(true)
    expect(safeSessionStorage.degraded).toBe(true)

    expect(() => safeLocalStorage.setItem('a', '1')).not.toThrow()
    expect(safeLocalStorage.getItem('a')).toBe('1')
    expect(safeLocalStorage.length).toBe(1)
    expect(safeLocalStorage.key(0)).toBe('a')
    safeLocalStorage.removeItem('a')
    expect(safeLocalStorage.getItem('a')).toBeNull()
    safeLocalStorage.setItem('b', '2')
    safeLocalStorage.clear()
    expect(safeLocalStorage.length).toBe(0)
  })

  it('local/session 内存降级互相隔离', () => {
    safeLocalStorage.setItem('k', 'local')
    safeSessionStorage.setItem('k', 'session')
    expect(safeLocalStorage.getItem('k')).toBe('local')
    expect(safeSessionStorage.getItem('k')).toBe('session')
  })
})

describe('safeStorage 原生运行期写入失败', () => {
  beforeEach(() => __resetSafeStorageForTest())
  afterEach(() => __resetSafeStorageForTest())

  it('探测成功后 setItem 抛错则切换内存降级，后续读写不抛错', () => {
    // 先完成一次成功探测，缓存原生实例。
    expect(safeLocalStorage.degraded).toBe(false)
    safeLocalStorage.getItem('prime')

    const spy = vi.spyOn(Storage.prototype, 'setItem').mockImplementationOnce(() => {
      throw new DOMException('quota exceeded', 'QuotaExceededError')
    })
    try {
      expect(() => safeLocalStorage.setItem('q', '1')).not.toThrow()
      expect(safeLocalStorage.degraded).toBe(true)
      expect(safeLocalStorage.getItem('q')).toBe('1')
    } finally {
      spy.mockRestore()
    }
  })
})
