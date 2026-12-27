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
import { registerAuthReset } from '@/stores/app'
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
app.config.errorHandler = (err, _instance, info) => {
  console.error(`[GlobalErrorHandler] ${info}:`, err)
}

app.use(pinia)
app.use(router)
app.use(ElementPlus, { locale: zhCn })
app.use(VueQueryPlugin, { queryClient })

app.mount('#app')
