/**
 * 统一存储安全访问层（R6 最终联合验收）。
 *
 * 背景：部分浏览器/隐私模式/嵌入 WebView 中，访问 `window.localStorage`
 * 或 `window.sessionStorage` 的 getter 本身就会抛 `SecurityError`，
 * 或 `setItem` 因配额/策略失败。裸访问会让 auth、路由守卫、axios 拦截器
 * 与全局 store 在模块初始化/导航阶段抛异常，导致 `/login` 白屏。
 *
 * 策略：
 * - 原生存储可用时行为与直接访问完全一致（同一 Storage 实例，不包一层持久化）；
 * - 探测或读写失败时降级为模块内内存 Map（仅当前标签页生命周期，不持久化），
 *   保证 token/退出标记/api_key/主题等读写不抛异常；
 * - 业务组件仍可按需使用本层；本模块只收口认证、路由、请求与全局主题等
 *   启动关键路径，不扩大到无关业务存储。
 */

export type SafeStorageKind = 'local' | 'session'

export interface SafeStorage extends Storage {
  /** 当前是否处于内存降级模式（true 表示数据不会持久化，刷新即丢失）。 */
  readonly degraded: boolean
}

/** 内存降级实现：语义对齐 Storage（含 length/key/clear）。 */
class MemoryStorage implements Storage {
  private readonly map = new Map<string, string>()

  get length(): number {
    return this.map.size
  }

  clear(): void {
    this.map.clear()
  }

  getItem(key: string): string | null {
    return this.map.has(key) ? (this.map.get(key) as string) : null
  }

  key(index: number): string | null {
    return Array.from(this.map.keys())[index] ?? null
  }

  removeItem(key: string): void {
    this.map.delete(key)
  }

  setItem(key: string, value: string): void {
    this.map.set(key, String(value))
  }
}

type NativeStorage = Storage | null

const nativeCache: Record<SafeStorageKind, NativeStorage | undefined> = {
  local: undefined,
  session: undefined
}

const memoryStorage: Record<SafeStorageKind, MemoryStorage> = {
  local: new MemoryStorage(),
  session: new MemoryStorage()
}

/**
 * 探测原生存储是否可访问且可写。
 * 属性 getter 抛 SecurityError、setItem 抛错、SSR 无 window 均视为不可用。
 */
function probeNativeStorage(kind: SafeStorageKind): NativeStorage {
  try {
    const storage = kind === 'local' ? window.localStorage : window.sessionStorage
    if (!storage) return null
    const probeKey = `__safe_storage_probe_${kind}__`
    storage.setItem(probeKey, '1')
    storage.removeItem(probeKey)
    return storage
  } catch {
    return null
  }
}

class SafeStorageImpl implements SafeStorage {
  constructor(private readonly kind: SafeStorageKind) {}

  /** 原生实例（懒探测并缓存）；不可用时返回内存降级实例。 */
  private resolve(): Storage {
    if (nativeCache[this.kind] === undefined) {
      nativeCache[this.kind] = probeNativeStorage(this.kind)
    }
    return nativeCache[this.kind] ?? memoryStorage[this.kind]
  }

  /** 运行期原生存储失败（如配额/策略突变）：切换到内存降级。 */
  private degrade(): Storage {
    nativeCache[this.kind] = null
    return memoryStorage[this.kind]
  }

  get degraded(): boolean {
    if (nativeCache[this.kind] === undefined) {
      nativeCache[this.kind] = probeNativeStorage(this.kind)
    }
    return nativeCache[this.kind] === null
  }

  get length(): number {
    try {
      return this.resolve().length
    } catch {
      return this.degrade().length
    }
  }

  clear(): void {
    try {
      this.resolve().clear()
    } catch {
      this.degrade().clear()
    }
  }

  getItem(key: string): string | null {
    try {
      return this.resolve().getItem(key)
    } catch {
      return this.degrade().getItem(key)
    }
  }

  key(index: number): string | null {
    try {
      return this.resolve().key(index)
    } catch {
      return this.degrade().key(index)
    }
  }

  removeItem(key: string): void {
    try {
      this.resolve().removeItem(key)
    } catch {
      this.degrade().removeItem(key)
    }
  }

  setItem(key: string, value: string): void {
    try {
      this.resolve().setItem(key, value)
    } catch {
      this.degrade().setItem(key, String(value))
    }
  }
}

export const safeLocalStorage: SafeStorage = new SafeStorageImpl('local')
export const safeSessionStorage: SafeStorage = new SafeStorageImpl('session')

/** 仅供测试：清空探测缓存与内存降级数据，重新模拟浏览器存储状态。 */
export function __resetSafeStorageForTest(): void {
  nativeCache.local = undefined
  nativeCache.session = undefined
  memoryStorage.local.clear()
  memoryStorage.session.clear()
}
