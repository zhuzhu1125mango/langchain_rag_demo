<template>
  <div class="min-h-screen transition-colors duration-300">
    <div class="app-ambient" aria-hidden="true"></div>
    <!-- UX-3：键盘用户首个 Tab 可跳过导航直达主内容 -->
    <a href="#main-content" class="skip-link">跳到主要内容</a>
    <div class="flex h-screen">
      <AppSidebar
        v-if="!isLoginPage"
        :mobile-open="mobileNavOpen"
        @close="mobileNavOpen = false"
      />
      <!-- 移动端导航遮罩：点击关闭抽屉 -->
      <div
        v-if="!isLoginPage && mobileNavOpen"
        class="fixed inset-0 z-40 bg-black/50 lg:hidden"
        aria-hidden="true"
        @click="mobileNavOpen = false"
      ></div>
      <main id="main-content" tabindex="-1" class="flex-1 flex flex-col overflow-hidden min-w-0">
        <!-- 移动端顶栏：汉堡菜单（桌面端隐藏） -->
        <div
          v-if="!isLoginPage"
          class="lg:hidden flex items-center gap-2 h-12 px-3 border-b glass-chrome shrink-0"
        >
          <button
            @click="mobileNavOpen = true"
            class="-ml-1 p-2 rounded-lg text-content-tertiary hover:bg-surface-hover transition-colors"
            aria-label="打开导航菜单"
          >
            <Menu class="w-5 h-5" />
          </button>
          <span class="font-semibold text-sm text-content">知澜</span>
        </div>
        <!-- W6 #42：错误边界包住页面渲染树，单视图崩溃不再整页白屏 -->
        <ErrorBoundary class="flex-1 flex flex-col overflow-hidden">
          <router-view />
        </ErrorBoundary>
      </main>
    </div>
    <ToastNotification />
    <!-- 每次应用启动时静默发现未注册模型，有则弹窗请管理员确认注册 -->
    <ModelDiscoveryDialog />
  </div>
</template>

<script setup lang="ts">
/**
 * 应用根组件。
 *
 * 组合左侧导航栏（AppSidebar）、主内容区（router-view，外包错误边界）与
 * 全局 Toast 通知，构建整体布局；登录/注册页不渲染侧边栏。
 * 移动端（<lg）：侧栏改为抽屉 + 顶栏汉堡菜单，主区不再被固定宽度挤压。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { Menu } from '@lucide/vue'
import AppSidebar from '@/components/AppSidebar.vue'
import ErrorBoundary from '@/components/ErrorBoundary.vue'
import ModelDiscoveryDialog from '@/components/ModelDiscoveryDialog.vue'
import ToastNotification from '@/components/ToastNotification.vue'
import { useModelDiscovery } from '@/composables/useModelDiscovery'
import { useAppStore } from '@/stores/app'

const route = useRoute()
const appStore = useAppStore()
const isLoginPage = computed(() => route.name === 'Login')
// 移动端抽屉开关（桌面端不生效）
const mobileNavOpen = ref(false)

onMounted(() => {
  void appStore.fetchMe()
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
