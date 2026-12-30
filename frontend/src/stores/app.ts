import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { api } from '@/utils/axios'
import {
  setToken,
  getToken,
  clearToken,
  markExplicitLogout,
  clearExplicitLogout,
} from '@/utils/auth'
import {
  authScope,
  authGeneration,
  setAuthScope,
} from '@/utils/authScope'
import { safeLocalStorage } from '@/utils/safeStorage'
import { useToast } from '@/composables/useToast'

/** 身份切换（登录/退出/换号）时的私有状态清理钩子（由 main.ts 注册 QueryClient 清理）。 */
type AuthResetHandler = () => void
const authResetHandlers = new Set<AuthResetHandler>()

export function registerAuthReset(handler: AuthResetHandler): () => void {
  authResetHandlers.add(handler)
  return () => authResetHandlers.delete(handler)
}

function runAuthReset(): void {
  for (const handler of authResetHandlers) {
    try {
      handler()
    } catch (error) {
      console.error('[auth-reset] 清理私有状态失败:', error)
    }
  }
}

export interface User {
  /** 用户唯一 ID。 */
  id: string
  /** 用户名。 */
  username: string
  /** 邮箱。 */
  email?: string
  /** 头像 URL。 */
  avatar?: string
  /** 是否管理员（来自 /auth/me）；管理入口与启动模型发现依赖它 */
  is_admin?: boolean
}

export interface AuthResponse {
  /** JWT access token。 */
  access_token: string
  /** token 类型，固定 "bearer"。 */
  token_type: string
  /** 用户 ID（即资源 owner_id）。 */
  user_id: string
}

const STORAGE_KEY = 'vueuse-dark'

/**
 * 全局应用状态管理。
 *
 * 负责主题模式（持久化）、当前用户、侧边栏折叠与全局加载状态。
 */
export const useAppStore = defineStore('app', () => {
  // 初始化时从 localStorage 或系统偏好读取主题设置
  const isDark = ref(false)

  const saved = safeLocalStorage.getItem(STORAGE_KEY)
  if (saved !== null) {
    isDark.value = saved === 'true'
  } else {
    isDark.value = window.matchMedia('(prefers-color-scheme: dark)').matches
  }

  if (isDark.value) {
    document.documentElement.classList.add('dark')
  } else {
    document.documentElement.classList.remove('dark')
  }

  const theme = computed(() => isDark.value ? 'dark' : 'light')

  /** 设置暗黑模式并同步到 localStorage 与 HTML class。 */
  function setDark(dark: boolean) {
    isDark.value = dark
    safeLocalStorage.setItem(STORAGE_KEY, String(dark))
    if (dark) {
      document.documentElement.classList.add('dark')
    } else {
      document.documentElement.classList.remove('dark')
    }
  }

  /** 切换暗黑/浅色模式（基于当前状态取反）。 */
  function toggleDark() {
    setDark(!isDark.value)
  }

  const currentUser = ref<User | null>(null)
  // 认证态是否已就绪：fetchMe 完成（含无 token 直接返回）后置 true，
  // 供 App.vue 等待「管理员身份确认后再做启动检查」，避免抢跑 401/403。
  const authReady = ref(false)
  const isLoading = ref(false)
  const sidebarCollapsed = ref(false)

  /** 应用身份变化：先更新当前用户与查询作用域，再清理旧账号缓存/在途响应。 */
  function applyIdentity(user: User | null): void {
    const nextScope = user?.id ?? null
    const scopeChanged = authScope.value !== nextScope
    currentUser.value = user
    if (scopeChanged) {
      setAuthScope(nextScope)
      runAuthReset()
    }
  }

  /** 设置当前登录用户，传 null 表示未登录。 */
  function setUser(user: User | null) {
    applyIdentity(user)
  }

  /** 登录：签发 JWT 并写入 sessionStorage（安全 W1-3：不落 localStorage）。 */
  async function login(username: string, password: string): Promise<User> {
    const data = await api.post<AuthResponse>('/auth/login', { username, password })
    clearExplicitLogout()
    setToken(data.access_token)
    const user: User = { id: data.user_id, username }
    applyIdentity(user)
    // 登录响应不含 is_admin，拉一次 /auth/me 补齐权限（App.vue 启动发现等依赖）
    await fetchMe()
    return currentUser.value ?? user
  }

  /** 注册新用户并直接登录。 */
  async function register(username: string, password: string): Promise<User> {
    const data = await api.post<AuthResponse>('/auth/register', { username, password })
    clearExplicitLogout()
    setToken(data.access_token)
    const user: User = { id: data.user_id, username }
    applyIdentity(user)
    await fetchMe()
    return currentUser.value ?? user
  }

  /** 拉取当前认证用户信息（无有效 token 时静默跳过）。 */
  async function fetchMe(): Promise<void> {
    const tokenAtStart = getToken()
    if (!tokenAtStart) {
      authReady.value = true
      return
    }
    const generationAtStart = authGeneration.value
    const isStale = () =>
      getToken() !== tokenAtStart || authGeneration.value !== generationAtStart
    try {
      const data = await api.get<{ user_id: string; username: string; is_admin?: boolean }>('/auth/me')
      if (isStale()) return
      clearExplicitLogout()
      applyIdentity({
        id: data.user_id,
        username: data.username,
        is_admin: Boolean(data.is_admin)
      })
    } catch (error) {
      // 迟到响应（已退出/已换号）直接丢弃，不能改写新身份状态或弹旧请求错误
      if (isStale()) return
      // W6 #40：区分 401 与网络错误。401 时拦截器已清 token 并跳登录页（会 toast），
      // 此处仅同步登出本地用户态；非 401（网络异常/服务不可用）不清登录态，只提示。
      const status = (error as { response?: { status?: number } })?.response?.status
      if (status === 401) {
        clearToken()
        applyIdentity(null)
      } else {
        useToast().error('获取用户信息失败', '请检查网络连接后重试')
      }
    } finally {
      authReady.value = true
    }
  }

  /**
   * 退出登录：同步清空本地身份/令牌/私有状态，再 best-effort 吊销服务端 token。
   *
   * 本地清理必须先于任何 await 完成，保证路由守卫与界面立即不再看到旧身份数据；
   * 服务端吊销失败、超时或慢响应都不阻断本地退出（显式携带旧 token 发送请求）。
   */
  async function logout(): Promise<void> {
    const token = getToken()
    clearToken()
    markExplicitLogout()
    applyIdentity(null)
    authReady.value = true
    if (!token) return
    try {
      await api.post('/auth/logout', null, {
        headers: { Authorization: `Bearer ${token}` },
        timeout: 5000
      })
    } catch {
      // 网络失败/服务端拒绝不阻断本地登出；token 到期后自然失效
    }
  }

  /** 切换侧边栏折叠状态。 */
  function toggleSidebar() {
    sidebarCollapsed.value = !sidebarCollapsed.value
  }

  /** 设置全局加载状态。 */
  function setLoading(loading: boolean) {
    isLoading.value = loading
  }

  return {
    isDark,
    toggleDark,
    setDark,
    theme,
    isLoading,
    sidebarCollapsed,
    toggleSidebar,
    setLoading,
    currentUser,
    authReady,
    setUser,
    login,
    register,
    fetchMe,
    logout
  }
})