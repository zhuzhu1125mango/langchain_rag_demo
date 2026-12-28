<template>
  <aside
    id="app-sidebar"
    ref="panelEl"
    data-testid="app-sidebar"
    :role="isMobileDrawer ? 'dialog' : undefined"
    :aria-modal="isMobileDrawer ? 'true' : undefined"
    :aria-label="isMobileDrawer ? '导航菜单' : '侧边导航'"
    :inert="sidebarInert"
    :aria-hidden="sidebarInert || undefined"
    :class="[
      'fixed lg:static inset-y-0 left-0 z-50 flex flex-col h-full shrink-0',
      'w-72 max-w-[85vw] lg:max-w-none',
      'overflow-y-auto overscroll-contain lg:overflow-hidden',
      appStore.sidebarCollapsed ? 'lg:w-16' : 'lg:w-64',
      mobileOpen ? 'translate-x-0 visible' : '-translate-x-full invisible lg:visible lg:translate-x-0',
      'transition-transform duration-[var(--motion-panel)] ease-[var(--ease-standard)] lg:transition-none',
      'glass-chrome border-r border-line'
    ]"
  >
    <!-- 品牌区：移动抽屉内吸顶，低高度/横屏滚动时关闭入口始终可见 -->
    <div class="sticky top-0 z-10 flex items-center justify-between h-16 px-4 shrink-0 border-b border-line-subtle bg-surface/95 backdrop-blur">
      <div class="flex items-center gap-3 overflow-hidden min-w-0">
        <BrandMark class="w-8 h-8 flex-shrink-0" />
        <div v-show="showLabels" class="flex flex-col min-w-0 leading-tight">
          <span class="font-semibold tracking-tight text-content text-[15px] truncate">知澜</span>
          <span class="text-[11px] text-content-muted tracking-wide truncate mt-0.5">本地项目助手</span>
        </div>
      </div>
      <!-- 移动端抽屉关闭按钮（触屏热区 44×44，图标不放大） -->
      <AppButton
        variant="ghost"
        size="icon"
        class="lg:hidden w-11 h-11 -mr-1"
        data-drawer-close
        data-testid="sidebar-drawer-close"
        aria-label="关闭导航菜单"
        @click="emit('close', 'drawer-close')"
      >
        <X class="w-5 h-5" />
      </AppButton>
    </div>

    <!-- 分组主导航：项目 / 知识 / 系统（无真实功能的工作台不加入） -->
    <nav class="py-2 shrink-0" aria-label="主导航">
      <div
        v-for="group in navGroups"
        :key="group.key"
        role="group"
        :aria-label="group.label"
        :data-testid="`nav-group-${group.key}`"
        class="mb-1"
      >
        <p
          v-if="showLabels"
          :id="`nav-group-label-${group.key}`"
          class="px-4 pt-2 pb-1 text-[11px] font-semibold tracking-wider text-content-muted select-none"
        >
          {{ group.label }}
        </p>
        <div v-else class="mx-auto my-1.5 h-px w-6 bg-line" aria-hidden="true"></div>
        <ul class="space-y-0.5 px-2.5" role="list">
          <li v-for="item in group.items" :key="item.name">
            <router-link
              :to="item.path"
              :data-testid="`nav-item-${item.name}`"
              :title="item.label"
              :aria-label="!showLabels ? item.label : undefined"
              :aria-current="isItemActive(item) ? 'page' : undefined"
              :class="[
                'group relative flex items-center gap-3 rounded-[10px] text-sm transition-colors duration-[var(--motion-fast)] ease-[var(--ease-standard)] scroll-mt-20 max-lg:min-h-11',
                showLabels ? 'px-3 py-2' : 'px-2 py-2.5 justify-center',
                isItemActive(item)
                  ? 'bg-info-soft text-info-content font-semibold'
                  : 'text-content-secondary font-medium hover:bg-sidebar-hover hover:text-content'
              ]"
              @click="emit('close', 'nav-link')"
            >
              <span
                v-if="isItemActive(item)"
                class="absolute left-0 top-2 bottom-2 w-[3px] rounded-r bg-primary-500"
                aria-hidden="true"
              ></span>
              <component
                :is="item.icon"
                class="w-5 h-5 flex-shrink-0"
                :class="isItemActive(item) ? 'text-link' : 'text-content-muted group-hover:text-content-secondary'"
                aria-hidden="true"
              />
              <span v-show="showLabels" class="truncate">{{ item.label }}</span>
            </router-link>
          </li>
        </ul>
      </div>
    </nav>

    <!-- 会话历史（仅对话页展示，保留原会话列表与切换能力） -->
    <div
      v-if="isChatRoute && showLabels"
      class="flex-1 min-h-0 flex flex-col border-t border-line-subtle max-lg:flex-none"
      data-testid="sidebar-sessions"
    >
      <div class="px-4 pt-3 pb-2 flex items-center justify-between shrink-0 gap-2">
        <span class="text-[11px] font-medium tracking-wider text-content-muted">最近对话</span>
        <AppButton
          variant="ghost"
          size="xs"
          class="text-content-tertiary hover:text-link max-lg:min-h-11 max-lg:scroll-mt-20"
          @click="handleNewSession(); emit('close', 'new-session')"
        >
          <Plus class="w-3 h-3" />
          新对话
        </AppButton>
      </div>
      <div class="flex-1 overflow-y-auto px-2.5 pb-2 space-y-0.5 max-lg:flex-none max-lg:overflow-visible" aria-label="对话历史列表">
        <button
          v-for="session in sessions"
          :key="session.id"
          type="button"
          class="w-full flex items-center gap-2 px-2.5 py-2 rounded-lg text-left text-sm transition-colors duration-[var(--motion-fast)] scroll-mt-20 max-lg:min-h-11"
          :class="[
            chatStore.currentSession?.id === session.id
              ? 'bg-info-soft text-info-content font-medium'
              : 'text-content-secondary hover:bg-sidebar-hover hover:text-content'
          ]"
          :aria-current="chatStore.currentSession?.id === session.id ? 'page' : undefined"
          :title="session.title || '未命名对话'"
          @click="switchSession(session); emit('close', 'session-switch')"
        >
          <MessageSquare
            class="w-3.5 h-3.5 flex-shrink-0"
            :class="chatStore.currentSession?.id === session.id ? 'text-link' : 'text-content-subtle'"
          />
          <span class="text-[13px] truncate flex-1">{{ session.title || '未命名对话' }}</span>
        </button>
        <p v-if="!sessions?.length" class="text-xs text-content-muted text-center py-4">
          暂无会话
        </p>
      </div>
    </div>
    <!-- 折叠态对话页保留新对话图标入口；非对话页弹性占位（移动抽屉内不参与弹性收缩） -->
    <div v-else class="flex-1 min-h-0 flex flex-col items-center pt-3 max-lg:flex-none">
      <button
        v-if="isChatRoute && !showLabels"
        type="button"
        class="p-2 rounded-lg text-content-tertiary hover:bg-sidebar-hover hover:text-link transition-colors duration-[var(--motion-fast)]"
        title="新对话"
        aria-label="新对话"
        @click="handleNewSession"
      >
        <Plus class="w-4 h-4" />
      </button>
    </div>

    <!-- 底部：设置快捷入口、账号与主题/折叠控制 -->
    <div class="p-3 border-t border-line shrink-0" data-testid="sidebar-footer">
      <div class="flex items-center gap-3 px-1 py-1" :class="!showLabels ? 'justify-center' : ''">
        <div
          class="w-8 h-8 rounded-full bg-surface-subtle flex items-center justify-center text-content-secondary flex-shrink-0 ring-1 ring-line"
          :title="appStore.currentUser?.username || '未登录'"
        >
          <User class="w-4 h-4" />
        </div>
        <div v-show="showLabels" class="flex-1 min-w-0">
          <p class="text-sm font-medium text-content truncate">
            {{ appStore.currentUser?.username || '未登录' }}
          </p>
          <p class="text-xs text-content-muted truncate">{{ userSubtitle }}</p>
        </div>
        <AppButton
          v-show="showLabels && !!appStore.currentUser"
          variant="ghost"
          size="icon"
          class="flex-shrink-0 max-lg:min-w-11 max-lg:min-h-11 max-lg:scroll-mt-20"
          title="退出登录"
          aria-label="退出登录"
          :disabled="loggingOut"
          @click="handleLogout"
        >
          <LogOut class="w-4 h-4" />
        </AppButton>
      </div>

      <!-- 折叠态（桌面 64px）改为纵向排列，两个按钮各占满 40px 宽、36px 高，热区不重叠 -->
      <div class="mt-3 flex gap-2" :class="!showLabels ? 'flex-col' : ''" data-testid="sidebar-bottom-actions">
        <button
          type="button"
          data-testid="sidebar-theme-toggle"
          class="h-9 rounded-[10px] border border-line bg-surface-subtle text-content-tertiary hover:bg-surface-hover-strong hover:text-content transition-colors duration-[var(--motion-fast)] scroll-mt-20 max-lg:h-11"
          :class="!showLabels ? 'w-full' : 'flex-1'"
          :title="appStore.isDark ? '切换到浅色模式' : '切换到深色模式'"
          :aria-label="appStore.isDark ? '切换到浅色模式' : '切换到深色模式'"
          :aria-pressed="appStore.isDark"
          @click="appStore.toggleDark"
        >
          <Sun v-if="!appStore.isDark" class="w-4 h-4 mx-auto" />
          <Moon v-else class="w-4 h-4 mx-auto" />
        </button>
        <button
          type="button"
          data-testid="sidebar-collapse-toggle"
          class="hidden lg:block h-9 rounded-[10px] border border-line bg-surface-subtle text-content-tertiary hover:bg-surface-hover-strong hover:text-content transition-colors duration-[var(--motion-fast)] scroll-mt-20"
          :class="!showLabels ? 'w-full' : 'flex-1'"
          :title="appStore.sidebarCollapsed ? '展开侧边栏' : '收起侧边栏'"
          :aria-label="appStore.sidebarCollapsed ? '展开侧边栏' : '收起侧边栏'"
          :aria-expanded="!appStore.sidebarCollapsed"
          @click="appStore.toggleSidebar"
        >
          <ChevronLeft v-if="!appStore.sidebarCollapsed" class="w-4 h-4 mx-auto" />
          <ChevronRight v-else class="w-4 h-4 mx-auto" />
        </button>
      </div>
    </div>
  </aside>
</template>

<script setup lang="ts">
/**
 * 应用侧边栏导航组件（VIS-5）
 *
 * - 品牌副标题「本地项目助手」；主导航按「项目 / 知识 / 系统」分组；
 * - 桌面展开 256px / 折叠 64px（宽度直接切换不引起长列表抖动，平移动画 200ms）；
 * - 选中态：浅蓝底 + 左侧 3px 位置标记 + 字重/湖蓝图标（非颜色单一信号）；
 * - 移动抽屉（<1024px）：打开时 role=dialog aria-modal，关闭时 inert + invisible；
 * - 保留对话页最近会话列表/切换/新对话、主题切换与账号操作。
 */
import { computed, ref } from 'vue'
import type { Component } from 'vue'
import { useMediaQuery } from '@vueuse/core'
import { useRoute, useRouter } from 'vue-router'
import { useAppStore } from '@/stores/app'
import { useChatStore } from '@/stores/chat'
import { useSessions } from '@/queries/chat'
import type { Session } from '@/queries/chat'
import { api } from '@/utils/axios'
import { useToast } from '@/composables/useToast'
import { AppButton } from '@/components/ui'
import BrandMark from '@/components/BrandMark.vue'
import {
  MessageCircle,
  FolderOpen,
  Settings,
  User,
  Sun,
  Moon,
  ChevronLeft,
  ChevronRight,
  Clock,
  LogOut,
  Activity,
  MessageSquare,
  Plus,
  X,
  ClipboardCheck,
  GitCompare,
  NotebookPen,
} from '@lucide/vue'

const props = defineProps<{
  /** 移动端抽屉是否展开（桌面端忽略） */
  mobileOpen?: boolean
}>()

const emit = defineEmits<{
  (e: 'close', reason?: string): void
}>()

const appStore = useAppStore()
const chatStore = useChatStore()
const route = useRoute()
const router = useRouter()
const toast = useToast()

const isDesktop = useMediaQuery('(min-width: 1024px)')
const showLabels = computed(() => Boolean(props.mobileOpen) || !appStore.sidebarCollapsed)
const isMobileDrawer = computed(() => !isDesktop.value && Boolean(props.mobileOpen))
const sidebarInert = computed(() => !isDesktop.value && !props.mobileOpen)

// 与 ChatView 共享同一 vue-query 缓存（queryKey: ['sessions']）
const { data: sessions } = useSessions()

const userSubtitle = computed(() =>
  appStore.currentUser ? `ID: ${appStore.currentUser.id.slice(0, 8)}` : '本地模式'
)

const isChatRoute = computed(() => route.path === '/')

const loggingOut = ref(false)

/**
 * 退出登录（AUTH-01）：
 * 先同步清空本地身份/令牌/私有缓存（appStore.logout 在首个 await 前完成），
 * 再等待路由跳转到登录页；服务端吊销异步 best-effort，慢/失败不阻断退出。
 */
async function handleLogout(): Promise<void> {
  if (loggingOut.value) return
  loggingOut.value = true
  const revoke = appStore.logout()
  try {
    await router.replace({ name: 'Login' })
  } finally {
    loggingOut.value = false
  }
  void revoke
}

/** 切换会话：仅更新路由，由 ChatView 监听 query.session 完成历史加载。 */
function switchSession(session: Session): void {
  if (chatStore.currentSession?.id === session.id) return
  router.replace({ path: '/', query: { session: session.id } })
}

/** 新建会话并切换到该会话。 */
async function handleNewSession(): Promise<void> {
  try {
    const res = await api.post<{ id: string; title: string }>('/sessions/', { title: '新会话' })
    if (res && res.id) {
      chatStore.setCurrentSession({
        id: res.id,
        title: res.title,
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString()
      })
      chatStore.clearMessages()
      router.replace({ path: '/', query: { session: res.id } })
    }
  } catch (error) {
    console.error('创建会话失败:', error)
    toast.error('创建会话失败', '请稍后重试')
  }
}

interface MenuItem {
  name: string
  path: string
  label: string
  icon: Component
}

interface NavGroup {
  key: string
  label: string
  items: MenuItem[]
}

/** 分组约定：不添加无实际功能的「工作台」入口。 */
const navGroups: NavGroup[] = [
  {
    key: 'project',
    label: '项目',
    items: [
      { name: 'project-review', path: '/project-review', label: '项目交接', icon: ClipboardCheck },
      { name: 'traces', path: '/traces', label: '链路追踪', icon: Activity },
      { name: 'comparison', path: '/comparison', label: '单变量对照', icon: GitCompare },
    ],
  },
  {
    key: 'knowledge',
    label: '知识',
    items: [
      { name: 'chat', path: '/', label: '对话', icon: MessageCircle },
      { name: 'history', path: '/history', label: '历史对话', icon: Clock },
      { name: 'knowledge-base', path: '/knowledge-base', label: '知识库管理', icon: FolderOpen },
      { name: 'personal-notes', path: '/personal/notes', label: '随笔', icon: NotebookPen },
    ],
  },
  {
    key: 'system',
    label: '系统',
    items: [
      { name: 'settings', path: '/settings', label: '设置中心', icon: Settings },
    ],
  },
]

function isItemActive(item: MenuItem): boolean {
  if (item.path === '/') return route.path === '/'
  return route.path === item.path || route.path.startsWith(`${item.path}/`)
}
</script>
