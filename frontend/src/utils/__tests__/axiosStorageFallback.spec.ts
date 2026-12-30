/**
 * R6：存储被禁时 axios 请求拦截器不抛异常；api_key/token 走内存降级。
 */
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { api } from '../axios'
import { clearToken, setToken } from '../auth'
import { __resetSafeStorageForTest, safeLocalStorage } from '../safeStorage'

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

function captureAdapter(seen: Array<Record<string, unknown>>) {
  return async (config: { headers: Record<string, unknown> }) => {
    seen.push({ ...config.headers })
    return { data: {}, status: 200, statusText: 'OK', headers: {}, config }
  }
}

describe('axios 拦截器存储不可用降级', () => {
  beforeEach(() => {
    blockStorage()
    __resetSafeStorageForTest()
    clearToken()
    safeLocalStorage.clear()
  })

  afterEach(() => {
    clearToken()
    safeLocalStorage.clear()
    restoreStorage()
    __resetSafeStorageForTest()
  })

  it('无凭据时请求正常发出且拦截器不抛 SecurityError', async () => {
    const seen: Array<Record<string, unknown>> = []
    await expect(api.get('/documents/', { adapter: captureAdapter(seen) as never })).resolves.toBeDefined()
    expect(seen).toHaveLength(1)
    expect(seen[0].Authorization).toBeUndefined()
    expect(seen[0]['X-API-Key']).toBeUndefined()
  })

  it('内存 token 与 api_key 仍按分流规则附加', async () => {
    setToken('jwt-memory')
    safeLocalStorage.setItem('api_key', 'key-memory')
    const seen: Array<Record<string, unknown>> = []

    await api.get('/personal/notes', { adapter: captureAdapter(seen) as never })
    await api.get('/documents/', { adapter: captureAdapter(seen) as never })

    expect(seen[0].Authorization).toBe('Bearer jwt-memory')
    expect(seen[0]['X-API-Key']).toBeUndefined()
    expect(seen[1].Authorization).toBe('Bearer jwt-memory')
    expect(seen[1]['X-API-Key']).toBe('key-memory')
  })
})
