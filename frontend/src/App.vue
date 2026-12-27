<template>
  <div
    class="min-h-screen transition-colors duration-[var(--motion-base)]"
    data-testid="app-shell"
    :data-nav-open="mobileNavOpen ? 'true' : 'false'"
    :data-nav-close-reason="lastCloseReason || 'none'"
    :data-nav-desktop="isDesktop ? 'true' : 'false'"
    :data-nav-route="route.path"
  >
    <div class="app-ambient" aria-hidden="true"></div>
    <!-- UX-3：键盘用户首个 Tab 可跳过导航直达主内容 -->
    <a href="#main-content" class="skip-link">跳到主要内容</a>
    <div class="flex h-screen overflow-hidden">
      <AppSidebar
        v-if="!isLoginPage"
        :mobile-open="mobileNavOpen"
        @close="closeMobileNav"
      />
      <!-- 移动端导航遮罩：点击关闭抽屉 -->
      <Transition name="backdrop-fade">
        <div
          v-if="!isLoginPage && mobileNavOpen"
          class="fixed inset-0 z-40 bg-black/50 lg:hidden"
          data-testid="mobile-nav-backdrop"
          aria-hidden="true"
          @click="closeMobileNav('backdrop')"
        ></div>
      </Transition>
      <main
        id="main-content"
        tabindex="-1"
        class="flex-1 flex flex-col overflow-hidden min-w-0 min-h-0"
        :inert="mobileNavOpen || undefined"
        data-testid="app-main"
      >
        <!-- 移动端顶栏（<1024px）：汉堡菜单 + 品牌标识 + 知澜；页面内容区以唯一 h1 表达当前位置，不再重复标题与副标题 -->
        <div
          v-if="!isLoginPage"
          class="lg:hidden flex items-center gap-2 h-14 px-3 border-b border-line glass-chrome shrink-0"
          data-testid="mobile-topbar"
        >
          <button
            ref="menuButtonRef"
            type="button"
            class="inline-flex items-center justify-center w-11 h-11 -ml-2 rounded-lg text-content-secondary hover:bg-surface-hover transition-colors duration-[var(--motion-fast)]"
            aria-label="打开导航菜单"
            aria-controls="app-sidebar"
            :aria-expanded="mobileNavOpen"
            data-testid="mobile-nav-open"
            @click="openMobileNav"
          >
            <Menu class="w-5 h-5" aria-hidden="true" />
          </button>
          <span class="inline-flex items-center gap-2 min-w-0" data-testid="mobile-brand">
            <BrandMark class="w-7 h-7 flex-shrink-0" aria-hidden="true" />
            <span class="font-semibold tracking-tight text-[15px] text-content truncate">知澜</span>
          </span>
        </div>
        <!-- W6 #42：错误边界包住页面渲染树，单视图崩溃不再整页白屏。
             布局 class 放到真实外层 div，避免传给多根/插槽根 ErrorBoundary 触发 fallthrough 警告 -->
        <div class="flex-1 min-h-0 flex flex-col overflow-hidden" data-testid="workspace-error-slot">
          <ErrorBoundary>
            <router-view />
          </ErrorBoundary>
        </div>
      </main>
    </div>
    <ToastNotification />
    <!-- 每次应用启动时静默发现未注册模型，有则弹窗请管理员确认注册 -->
    <ModelDiscoveryDialog />
  </div>
</template>

<script setup lang="ts">
/**
 * 应用根组件（VIS-5 页面框架）
 *
 * - 登录页豁免侧栏与顶栏；保留跳转主内容链接、错误边界、全局 Toast 与模型发现弹窗；
 * - 移动抽屉（<1024px）：打开后焦点进入抽屉并限制在内部 Tab 循环，主内容 inert 且锁定 body 滚动；
 *   Esc、遮罩点击、关闭按钮、导航跳转均关闭抽屉；关闭后焦点返回汉堡按钮（断点切到桌面则不聚焦隐藏按钮）。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useMediaQuery } from '@vueuse/core'
import { Menu } from '@lucide/vue'
import AppSidebar from '@/components/AppSidebar.vue'
import BrandMark from '@/components/BrandMark.vue'
import ErrorBoundary from '@/components/ErrorBoundary.vue'
import ModelDiscoveryDialog from '@/components/ModelDiscoveryDialog.vue'
import ToastNotification from '@/components/ToastNotification.vue'
import { useModelDiscovery } from '@/composables/useModelDiscovery'
import { useAppStore } from '@/stores/app'

const route = useRoute()
const appStore = useAppStore()
const isLoginPage = computed(() => route.name === 'Login')
const isDesktop = useMediaQuery('(min-width: 1024px)')
const mobileNavOpen = ref(false)
const lastCloseReason = ref('')
const menuButtonRef = ref<HTMLButtonElement | null>(null)

declare global {
  interface Window {
    __vis5NavDiagnostics?: {
      open: boolean
      route: string
      desktop: boolean
      mediaMatches: boolean
      closeReason: string
      activeElement: string
    }
  }
}

function updateNavDiagnostics() {
  if (typeof window === 'undefined') return
  const active = document.activeElement as HTMLElement | null
  window.__vis5NavDiagnostics = {
    open: mobileNavOpen.value,
    route: route.path,
    desktop: isDesktop.value,
    mediaMatches:
      typeof window.matchMedia === 'function'
        ? window.matchMedia('(min-width: 1024px)').matches
        : false,
    closeReason: lastCloseReason.value,
    activeElement: active
      ? active.getAttribute('data-testid') || active.tagName.toLowerCase()
      : 'none'
  }
}

let previousBodyOverflow: string | null = null

function lockBodyScroll() {
  if (typeof document === 'undefined' || previousBodyOverflow !== null) return
  previousBodyOverflow = document.body.style.overflow
  document.body.style.overflow = 'hidden'
}

function unlockBodyScroll() {
  if (typeof document === 'undefined' || previousBodyOverflow === null) return
  document.body.style.overflow = previousBodyOverflow
  previousBodyOverflow = null
}

function getPanelEl(): HTMLElement | null {
  return typeof document === 'undefined' ? null : document.getElementById('app-sidebar')
}

function isFocusableVisible(el: HTMLElement, panel: HTMLElement): boolean {
  let node: HTMLElement | null = el
  while (node) {
    const style = getComputedStyle(node)
    if (style.display === 'none' || style.visibility === 'hidden') return false
    if (node === panel) break
    node = node.parentElement
  }
  return true
}

function getFocusableItems(panel: HTMLElement): HTMLElement[] {
  const selector = 'a[href], button:not([disabled]), input:not([disabled]), [tabindex]:not([tabindex="-1"])'
  return Array.from(panel.querySelectorAll<HTMLElement>(selector)).filter(
    (el) => isFocusableVisible(el, panel) && !el.closest('[inert]')
  )
}

let focusLoopToken = 0

/** 有界 rAF 重试：等待抽屉 inert/visibility 在浏览器侧稳定后落入焦点，最多 8 帧，关闭即失效。 */
async function focusInitialDrawerItem() {
  const token = ++focusLoopToken
  for (let attempt = 0; attempt < 8; attempt += 1) {
    if (!mobileNavOpen.value || token !== focusLoopToken) return
    const panel = getPanelEl()
    const closeBtn = panel?.querySelector<HTMLElement>('[data-drawer-close]') || null
    const target = closeBtn || (panel ? getFocusableItems(panel)[0] : undefined)
    if (target) {
      // inert 状态下浏览器会忽略 focus()；以实际 activeElement 为准判断是否成功
      target.focus({ preventScroll: true })
      if (document.activeElement === target) return
    }
    await new Promise<void>((resolve) => {
      if (typeof requestAnimationFrame === 'function') requestAnimationFrame(() => resolve())
      else setTimeout(resolve, 0)
    })
  }
}

function openMobileNav() {
  // 抽屉每次打开从顶部开始；低高度/横屏下内容由抽屉自身纵向滚动到达
  const panel = getPanelEl()
  if (panel) panel.scrollTop = 0
  lastCloseReason.value = ''
  mobileNavOpen.value = true
  nextTick(updateNavDiagnostics)
}

function closeMobileNav(reason = 'sidebar') {
  if (mobileNavOpen.value) {
    lastCloseReason.value = reason || 'sidebar'
    mobileNavOpen.value = false
    nextTick(updateNavDiagnostics)
  }
}

function onWindowKeydown(event: KeyboardEvent) {
  if (!mobileNavOpen.value) return
  if (event.key === 'Escape') {
    event.preventDefault()
    closeMobileNav('escape')
    return
  }
  if (event.key !== 'Tab') return
  const panel = getPanelEl()
  if (!panel) return
  const items = getFocusableItems(panel)
  if (!items.length) return
  const first = items[0]
  const last = items[items.length - 1]
  const active = document.activeElement as HTMLElement | null
  if (!active || !panel.contains(active)) {
    event.preventDefault()
    ;(event.shiftKey ? last : first)?.focus()
    return
  }
  if (event.shiftKey && active === first && last) {
    event.preventDefault()
    last.focus()
  } else if (!event.shiftKey && active === last && first) {
    event.preventDefault()
    first.focus()
  }
}

watch(mobileNavOpen, async (open, prev) => {
  focusLoopToken += 1 // 状态切换立即使上一轮的聚焦循环失效
  if (open) {
    lockBodyScroll()
    await nextTick()
    focusInitialDrawerItem()
  } else {
    unlockBodyScroll()
    await nextTick()
    // 断点切到桌面或进入登录页时不聚焦隐藏的汉堡按钮
    if (prev && !isDesktop.value && !isLoginPage.value) {
      menuButtonRef.value?.focus()
    }
  }
})

watch(isDesktop, (desktop) => {
  if (desktop && mobileNavOpen.value) closeMobileNav('desktop')
})

// 只在页面路径变化时自动关闭抽屉；忽略同页 ?session= 等查询串更新（否则对话页异步 replace 会把刚打开的抽屉关掉）
watch(
  () => route.path,
  () => {
    if (mobileNavOpen.value) closeMobileNav('route')
  }
)

watch(isLoginPage, (loginPage) => {
  if (loginPage && mobileNavOpen.value) closeMobileNav('login')
})

watch([mobileNavOpen, () => route.path, isDesktop, lastCloseReason], () => {
  void nextTick(updateNavDiagnostics)
})

onMounted(() => {
  window.addEventListener('keydown', onWindowKeydown)
  document.addEventListener('focusin', updateNavDiagnostics)
  updateNavDiagnostics()
  void appStore.fetchMe()
})

onBeforeUnmount(() => {
  focusLoopToken += 1
  window.removeEventListener('keydown', onWindowKeydown)
  document.removeEventListener('focusin', updateNavDiagnostics)
  delete window.__vis5NavDiagnostics
  unlockBodyScroll()
})

// 启动检查：必须等认证态就绪且确认当前用户是管理员后再触发，否则会在
// fetchMe 完成前抢跑（401/403）并因「只检查一次」永久漏检；管理员登录成功
// 或切换账号后 currentUser/is_admin 变化会重新检查。无管理员权限或后端未就绪
// 时静默失败，不打扰普通用户。
const { check: checkModelDiscovery } = useModelDiscovery()
let lastDiscoveryUserId: string | null = null
watch(
  [
    () => appStore.authReady,
    () => appStore.currentUser?.id,
    () => appStore.currentUser?.is_admin,
    isLoginPage
  ],
  ([ready, userId, isAdmin, loginPage]) => {
    if (!userId) lastDiscoveryUserId = null
    if (!ready || loginPage || !isAdmin || !userId) return
    if (lastDiscoveryUserId === userId) return
    lastDiscoveryUserId = userId
    void checkModelDiscovery(true)
  },
  { immediate: true }
)
</script>
