import axios from 'axios'
import type { AxiosRequestConfig, AxiosInstance, AxiosResponse, InternalAxiosRequestConfig } from 'axios'
import { getToken, setToken, clearToken } from '@/utils/auth'
import { safeLocalStorage } from '@/utils/safeStorage'
import { useToast } from '@/composables/useToast'

const MAX_RETRIES = 3
const RETRY_DELAY = 2000

/**
 * 私人空间接口与整账号导出只接受个人 JWT 身份。
 *
 * 若浏览器同时存在 JWT 与手动配置的 API Key，后端认证会优先取 X-API-Key，
 * 导致合法个人登录被通用密钥覆盖并返回 403。这里对这些路径明确只发 JWT。
 */
export function isJwtOnlyRequest(url?: string): boolean {
  const path = (String(url || '').split('?')[0] || '')
    .replace(/^https?:\/\/[^/]+/i, '')
    .replace(/^\/api(?=\/|$)/i, '')
  return path.startsWith('/personal/') || path.startsWith('/auth/account/')
}

/**
 * 幂等方法（HTTP 语义）：重复执行结果等价，可安全重试。
 *
 * POST/PATCH 不在其中——服务端可能已处理但响应丢失（超时/5xx），重放会造成
 * 重复创建、重复删除或重复扣费（如 `/api/chat/stream` 建会话、批量删除）。
 */
const IDEMPOTENT_METHODS = new Set(['get', 'head', 'options', 'put', 'delete'])

/**
 * 是否重试一次失败请求（纯函数，便于单测）。
 *
 * 分流依据是「服务端是否可能已处理」：
 * - `ECONNREFUSED`：连接被拒绝，请求根本没到达服务端 → 任何方法都可重试；
 * - `ETIMEDOUT` / 5xx：服务端可能已受理，只有幂等方法才允许重试；
 * - 其余错误（4xx、业务错误）一律不重试。
 */
export function isRetryableRequest(params: {
  method?: string
  status?: number
  code?: string
  retryCount: number
}): boolean {
  const { method = 'get', status, code, retryCount } = params
  if (retryCount >= MAX_RETRIES) return false
  if (code === 'ECONNREFUSED') return true
  const ambiguousFailure = code === 'ETIMEDOUT' || (typeof status === 'number' && status >= 500)
  if (!ambiguousFailure) return false
  return IDEMPOTENT_METHODS.has(String(method).toLowerCase())
}

/**
 * 401 兜底跳转登录页（W6 #39）。
 *
 * 用动态 import 取 router 实例：axios 与 router 存在静态导入环
 * （router/index.ts import tryRefreshToken from '@/utils/axios'），
 * 动态加载打破循环且仅在 401 场景触发。整页 location.href 跳转会
 * 丢失 SPA 状态，改用 Vue Router 导航；已在登录页则不重复导航。
 */
async function redirectToLogin(): Promise<void> {
  useToast().error('登录已过期', '请重新登录')
  try {
    const { default: router } = await import('@/router')
    if (router.currentRoute.value.name !== 'Login') {
      await router.push({ name: 'Login' })
    }
  } catch {
    // router 加载失败时退回整页跳转，保证最终仍在登录页
    window.location.href = '/login'
  }
}

/**
 * 全局 Axios 实例。
 *
 * 封装了 baseURL、超时、JWT 认证注入、401 自动刷新（滑动窗口续期）、
 * 刷新失败跳转与服务端错误自动重试。
 */
const api = axios.create({
  baseURL: '/api',
  timeout: 60000,
  headers: {
    'Content-Type': 'application/json'
  }
}) as Omit<AxiosInstance, 'get' | 'post' | 'put' | 'delete'> & {
  <T = unknown>(config: AxiosRequestConfig): Promise<T>
  get<T = unknown>(url: string, config?: AxiosRequestConfig): Promise<T>
  post<T = unknown>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<T>
  put<T = unknown>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<T>
  delete<T = unknown>(url: string, config?: AxiosRequestConfig): Promise<T>
}

// 请求拦截器：自动附加 JWT Token（sessionStorage）；可选附加手动配置的 API Key
api.interceptors.request.use(
  (config) => {
    const token = getToken()
    // 显式传入的 Authorization（如退出时携带旧 token 吊销）不被当前身份覆盖
    if (token && !config.headers.Authorization) {
      config.headers.Authorization = `Bearer ${token}`
    }
    // 记录本次请求使用的身份令牌，响应/重试时核对是否已换号或退出
    ;(config as InternalAxiosRequestConfig & { _authToken?: string | null })._authToken =
      config.headers.Authorization ? String(config.headers.Authorization).replace(/^Bearer\s+/i, '') : token
    // 仅读 localStorage 中手动设置的 api_key（自托管 API-Key 模式）；
    // 不再回退 import.meta.env.VITE_API_KEY——VITE_ 变量会被打包进产物公开泄露
    const apiKey = safeLocalStorage.getItem('api_key')
    if (isJwtOnlyRequest(config.url)) {
      // 重试/复用 config 时也确保不残留通用密钥
      if ('X-API-Key' in config.headers) {
        delete (config.headers as Record<string, unknown>)['X-API-Key']
      }
    } else if (apiKey) {
      config.headers['X-API-Key'] = apiKey
    }
    return config
  },
  (error) => {
    return Promise.reject(error)
  }
)

// 滑动窗口续期（W2-10）：access token 过期触发 401 时，用原始 axios
// （不走本实例拦截器）调用 /auth/refresh 换发新 token。并发 401 共享
// 同一次在途刷新，避免重复换发；成功存新 token 并重放原请求一次。
let refreshInFlight: Promise<string> | null = null

function refreshAccessToken(currentToken: string): Promise<string> {
  if (!refreshInFlight) {
    refreshInFlight = axios
      .post('/api/auth/refresh', null, {
        headers: { Authorization: `Bearer ${currentToken}` },
        timeout: 15000
      })
      .then((resp) => {
        const newToken = (resp.data as { access_token?: string })?.access_token
        if (!newToken) {
          throw new Error('refresh response missing access_token')
        }
        // 续期期间身份已退出/换号：不能把旧账号的新令牌写回当前会话
        if (getToken() !== currentToken) {
          throw new Error('auth identity changed during token refresh')
        }
        setToken(newToken)
        return newToken
      })
      .finally(() => {
        refreshInFlight = null
      })
  }
  return refreshInFlight
}

/** 供路由守卫等外部调用的续期入口：持有 token 则尝试滑动窗口续期，成功返回 true。 */
export async function tryRefreshToken(): Promise<boolean> {
  const token = getToken()
  if (!token) return false
  try {
    await refreshAccessToken(token)
    return true
  } catch {
    return false
  }
}

// 请求级开关：默认拦截器把响应解包成 data（现有调用方都按 `const res = await api.get<T>()` 写）。
// 少数场景（下载文件要读 Content-Disposition 里的文件名）需要完整响应，用这个开关显式索取。
declare module 'axios' {
  export interface AxiosRequestConfig {
    rawResponse?: boolean
  }
}

// 响应拦截器：提取 data、处理 401 与网络错误重试
api.interceptors.response.use(
  (response: AxiosResponse) => {
    if (response.config?.rawResponse) return response
    return response.data
  },
  async (error) => {
    const { config, response, code } = error

    // 身份已切换/退出：旧身份的响应（含 401、5xx）不得续期、重试、清当前令牌或跳登录
    const requestToken =
      (config as (InternalAxiosRequestConfig & { _authToken?: string | null }) | undefined)?._authToken ?? null
    const identityChanged = Boolean(config) && requestToken !== getToken()

    if (response?.status === 401) {
      const url: string = config?.url || ''
      // 登录/注册/刷新/退出接口自身的 401 不触发续期与跳转
      const isAuthEndpoint =
        url.startsWith('/auth/login') ||
        url.startsWith('/auth/register') ||
        url.startsWith('/auth/refresh') ||
        url.startsWith('/auth/logout')
      if (!isAuthEndpoint && !identityChanged) {
        const cfg = config as InternalAxiosRequestConfig & { _tokenRefreshed?: boolean }
        const currentToken = getToken()
        // 每个请求只尝试一次续期，防止刷新后仍 401 时死循环
        if (!cfg._tokenRefreshed && currentToken) {
          cfg._tokenRefreshed = true
          try {
            await refreshAccessToken(currentToken)
            return api(cfg)
          } catch {
            // 刷新失败（过期/超窗口/服务端拒绝）→ 走清 token 跳登录
          }
        }
        clearToken()
        void redirectToLogin()
      }
      return Promise.reject(error)
    }

    if (identityChanged) {
      return Promise.reject(error)
    }

    // 重试条件：连接被拒绝（ECONNREFUSED，请求未到达服务端）任何方法都可重试；
    // 连接超时（ETIMEDOUT）或服务端 5xx 存在「已处理但响应丢失」的可能，仅幂等方法
    // 重试，避免 POST/PATCH 重复写入（CODE 残项：axios 5xx 非幂等重试）。
    // 重试次数上限由 _retryCount 与 MAX_RETRIES 共同控制：首次失败时 _retryCount
    // 为 0/undefined，仍在限定次数内即可重试（D7 修正：此前用 !config._retryCount
    // 导致首次重试后即为 1，后续失败恒不重试，MAX_RETRIES=3 不可达）。
    const currentRetry = (config as { _retryCount?: number } | undefined)?._retryCount ?? 0
    const shouldRetry = Boolean(
      config &&
        isRetryableRequest({
          method: config.method,
          status: response?.status,
          code,
          retryCount: currentRetry,
        })
    )

    if (shouldRetry) {
      // 延迟递增策略：第 n 次重试等待 RETRY_DELAY * n 毫秒（2s/4s/6s），
      // 最多重试 MAX_RETRIES 次，超过后抛出原错误。
      config._retryCount = (config._retryCount || 0) + 1
      await new Promise(resolve => setTimeout(resolve, RETRY_DELAY * config._retryCount))
      return api(config)
    }

    return Promise.reject(error)
  }
)

export { api }
