import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import { api } from '@/utils/axios'
import { setToken, getToken, clearToken } from '@/utils/auth'
import { useToast } from '@/composables/useToast'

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

  const saved = localStorage.getItem(STORAGE_KEY)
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
    localStorage.setItem(STORAGE_KEY, String(dark))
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

  /** 设置当前登录用户，传 null 表示未登录。 */
  function setUser(user: User | null) {
    currentUser.value = user
  }

  /** 登录：签发 JWT 并写入 sessionStorage（安全 W1-3：不落 localStorage）。 */
  async function login(username: string, password: string): Promise<User> {
    const data = await api.post<AuthResponse>('/auth/login', { username, password })
    setToken(data.access_token)
    const user: User = { id: data.user_id, username }
    currentUser.value = user
    // 登录响应不含 is_admin，拉一次 /auth/me 补齐权限（App.vue 启动发现等依赖）
    await fetchMe()
    return currentUser.value ?? user
  }

  /** 注册新用户并直接登录。 */
  async function register(username: string, password: string): Promise<User> {
    const data = await api.post<AuthResponse>('/auth/register', { username, password })
    setToken(data.access_token)
    const user: User = { id: data.user_id, username }
    currentUser.value = user
    await fetchMe()
    return currentUser.value ?? user
  }

  /** 拉取当前认证用户信息（无有效 token 时静默跳过）。 */
  async function fetchMe(): Promise<void> {
    if (!getToken()) {
      authReady.value = true
      return
    }
    try {
      const data = await api.get<{ user_id: string; username: string; is_admin?: boolean }>('/auth/me')
      currentUser.value = {
        id: data.user_id,
        username: data.username,
        is_admin: Boolean(data.is_admin)
      }
    } catch (error) {
      // W6 #40：区分 401 与网络错误。401 时拦截器已清 token 并跳登录页（会 toast），
      // 此处仅同步登出本地用户态；非 401（网络异常/服务不可用）不清登录态，只提示。
      const status = (error as { response?: { status?: number } })?.response?.status
      if (status === 401) {
        currentUser.value = null
        clearToken()
      } else {
        useToast().error('获取用户信息失败', '请检查网络连接后重试')
      }
    } finally {
      authReady.value = true
    }
  }

  /** 退出登录：先吊销服务端 token（best-effort），再清空本地状态。 */
  async function logout(): Promise<void> {
    if (getToken()) {
      try {
        await api.post('/auth/logout')
      } catch {
        // 网络失败不阻断本地登出；token 到期后自然失效
      }
    }
    currentUser.value = null
    clearToken()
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