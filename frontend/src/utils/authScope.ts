/**
 * 账号查询作用域与身份代次（AUTH-01）。
 *
 * - `authScope`：当前登录账号标识（用户 ID）；未认证/已退出为 null。
 *   所有用户私有 Vue Query 缓存键都带上它，切换身份后天然命中不同缓存。
 * - `authGeneration`：每次作用域变化（登录/退出/换号）递增；
 *   在途请求返回前后比对代次，迟到响应直接丢弃，不写入界面或缓存。
 */
import { ref } from 'vue'

export const authScope = ref<string | null>(null)
export const authGeneration = ref(0)

export interface AuthScopeSnapshot {
  scope: string | null
  generation: number
}

/** 设置当前账号作用域；值变化时递增身份代次。 */
export function setAuthScope(scope: string | null): void {
  if (authScope.value === scope) return
  authScope.value = scope
  authGeneration.value += 1
}

/** 发起请求前捕获身份快照。 */
export function captureAuthScope(): AuthScopeSnapshot {
  return { scope: authScope.value, generation: authGeneration.value }
}

/** 响应返回后核对身份是否仍为同一代。 */
export function isAuthScopeCurrent(snapshot: AuthScopeSnapshot): boolean {
  return snapshot.scope === authScope.value && snapshot.generation === authGeneration.value
}

/** 迟到响应专用错误：不重试、不进入用户可见错误态。 */
export class AuthScopeChangedError extends Error {
  constructor() {
    super('auth_scope_changed')
    this.name = 'AuthScopeChangedError'
  }
}

/** 身份已切换则抛出，由调用方/查询层丢弃该响应。 */
export function ensureAuthScope(snapshot: AuthScopeSnapshot): void {
  if (!isAuthScopeCurrent(snapshot)) {
    throw new AuthScopeChangedError()
  }
}
