import { createApp } from 'vue'
import { createPinia } from 'pinia'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import ElementPlus from 'element-plus'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import 'element-plus/dist/index.css'
// EP 暗色模式变量：配合 html.dark 使 el-* 组件跟随全局主题切换
import 'element-plus/theme-chalk/dark/css-vars.css'
import 'highlight.js/styles/github.css'

import App from './App.vue'
import router from './router'
import { registerAuthReset, useAppStore } from '@/stores/app'
import { useChatStore } from '@/stores/chat'
import { useKBStore } from '@/stores/kb'
import { resetModelDiscovery } from '@/composables/useModelDiscovery'

import './style.css'

const app = createApp(App)
const pinia = createPinia()

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 5 * 60 * 1000,
      refetchOnWindowFocus: false,
      retry: 1
    }
  }
})

// AUTH-01：身份切换（登录/退出/换号）时取消在途查询、清空全部私有缓存与用户态
registerAuthReset(() => {
  void queryClient.cancelQueries()
  queryClient.clear()
  useChatStore(pinia).resetPrivateState()
  useKBStore(pinia).resetPrivateState()
  resetModelDiscovery()
})

// W6 #42：全局错误兜底——事件处理器内未捕获的异步错误不走 ErrorBoundary
//（onErrorCaptured 只捕获渲染/生命周期），此处统一记录，不让错误静默丢失
declare global {
  interface Window {
    __appRuntimeErrors?: string[]
  }
}
window.__appRuntimeErrors = []
app.config.errorHandler = (err, _instance, info) => {
  const message = `${info}: ${err instanceof Error ? err.message : String(err)}`
  window.__appRuntimeErrors?.push(`[GlobalErrorHandler] ${message}`)
  console.error(`[GlobalErrorHandler] ${info}:`, err)
}

app.use(pinia)
app.use(router)
app.use(ElementPlus, { locale: zhCn })
app.use(VueQueryPlugin, { queryClient })

// VIS-5b：等待初始路由解析完成后再挂载，避免冷启动时异步路由落定触发
// App.vue 的 route.path watcher 把刚打开的移动抽屉关闭（旋转/平板抽屉偶发失败根因）。
// 同时先完成身份初始化，避免首个页面（如对话页）加载完私有数据后又被
// null → user 的首次 authScope 变化触发 auth reset 清空。
const appStore = useAppStore(pinia)
void Promise.all([router.isReady(), appStore.fetchMe()]).then(() => {
  app.mount('#app')
})
