import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, nextTick } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter, type Router } from 'vue-router'
import { createPinia, setActivePinia, type Pinia } from 'pinia'
import { VueQueryPlugin, QueryClient } from '@tanstack/vue-query'

vi.mock('@/utils/axios', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
  },
}))
vi.mock('@/composables/useModelDiscovery', () => ({
  useModelDiscovery: () => ({ check: vi.fn().mockResolvedValue(undefined) }),
}))

import { api } from '@/utils/axios'
import App from '../../App.vue'
import AppSidebar from '../AppSidebar.vue'
import PageHeader from '../layout/PageHeader.vue'
import { useAppStore } from '@/stores/app'

let desktopMatch = false

function installMatchMediaStub() {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: query.includes('min-width: 1024px') ? desktopMatch : false,
    media: query,
    onchange: null,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    addListener: vi.fn(),
    removeListener: vi.fn(),
    dispatchEvent: vi.fn(),
  }))
}

const ROUTES = [
  { path: '/', name: 'Chat', component: { template: '<div class="view-root">对话视图</div>' } },
  { path: '/project-review', name: 'ProjectReview', component: { template: '<div class="view-root">项目交接视图</div>' } },
  { path: '/traces', name: 'Traces', component: { template: '<div class="view-root">链路追踪视图</div>' } },
  { path: '/history', name: 'History', component: { template: '<div class="view-root">历史对话</div>' } },
  { path: '/knowledge-base', name: 'KnowledgeBase', component: { template: '<div class="view-root">知识库</div>' } },
  { path: '/settings', name: 'Settings', meta: { title: '设置中心' }, component: { template: '<div class="view-root">设置视图</div>' } },
  { path: '/login', name: 'Login', meta: { title: '登录', public: true }, component: { template: '<div>登录</div>' } },
]

function makeRouter(initial = '/'): Router {
  const router = createRouter({ history: createMemoryHistory(), routes: ROUTES })
  router.push(initial)
  return router
}

function mountWithGlobals(comp: unknown, router: Router, pinia: Pinia, warnHandler?: (...args: unknown[]) => void) {
  return mount(comp as never, {
    global: {
      plugins: [pinia, router, [VueQueryPlugin, { queryClient: new QueryClient({ defaultOptions: { queries: { retry: false } } }) }]],
      config: warnHandler ? { warnHandler } : {},
    },
  })
}

describe('VIS-5 AppSidebar：品牌、分组、选中态与折叠可访问名称', () => {
  let pinia: Pinia
  beforeEach(() => {
    desktopMatch = true
    installMatchMediaStub()
    pinia = createPinia()
    setActivePinia(pinia)
    const appStore = useAppStore(pinia)
    appStore.currentUser = { id: 'user-12345678', username: 'alice', is_admin: false } as never
    appStore.sidebarCollapsed = false
    vi.mocked(api.get).mockResolvedValue([
      { id: 's-1', title: '会话 A', created_at: '2026-12-20T00:00:00Z', updated_at: '2026-12-20T00:00:00Z' },
      { id: 's-2', title: '会话 B', created_at: '2026-12-21T00:00:00Z', updated_at: '2026-12-21T00:00:00Z' },
    ])
    vi.mocked(api.post).mockResolvedValue({ id: 's-new', title: '新会话' })
  })
  afterEach(() => vi.unstubAllGlobals())

  it('副标题为「本地项目助手」，按项目/知识/系统分组，且无工作台入口', async () => {
    const router = makeRouter('/')
    await router.isReady()
    const wrapper = mountWithGlobals(AppSidebar, router, pinia)
    await flushPromises()

    expect(wrapper.text()).toContain('本地项目助手')
    expect(wrapper.text()).not.toContain('企业知识问答')
    for (const key of ['project', 'knowledge', 'system']) {
      expect(wrapper.find(`[data-testid="nav-group-${key}"]`).exists()).toBe(true)
    }
    expect(wrapper.get('[data-testid="nav-group-project"]').text()).toContain('项目交接')
    expect(wrapper.get('[data-testid="nav-group-project"]').text()).toContain('链路追踪')
    expect(wrapper.get('[data-testid="nav-group-project"]').text()).not.toContain('工作台')
    expect(wrapper.get('[data-testid="nav-group-knowledge"]').text()).toContain('对话')
    expect(wrapper.get('[data-testid="nav-group-system"]').text()).toContain('设置中心')
  })

  it('子路由高亮父级设置入口；折叠后图标链接仍有可访问名称', async () => {
    const router = makeRouter('/settings')
    await router.isReady()
    const wrapper = mountWithGlobals(AppSidebar, router, pinia)
    await flushPromises()

    expect(wrapper.get('[data-testid="nav-item-settings"]').attributes('aria-current')).toBe('page')
    expect(wrapper.findAll('#app-sidebar nav a[aria-current="page"]')).toHaveLength(1)

    const appStore = useAppStore(pinia)
    appStore.toggleSidebar()
    await nextTick()
    // v-show 隐藏文字后通过 aria-label 保留可访问名称
    const reviewLink = wrapper.get('[data-testid="nav-item-project-review"]')
    expect(reviewLink.attributes('aria-label')).toBe('项目交接')
    expect(reviewLink.attributes('title')).toBe('项目交接')
  })

  it('对话页保留会话列表、切换与新建会话能力；非对话页不展示会话列表', async () => {
    const router = makeRouter('/')
    await router.isReady()
    const wrapper = mountWithGlobals(AppSidebar, router, pinia)
    await flushPromises()

    const sessionPanel = wrapper.get('[data-testid="sidebar-sessions"]')
    expect(sessionPanel.findAll('button').filter((b) => b.text().includes('会话'))).toHaveLength(2)

    const sessionBtn = wrapper.findAll('button').find((b) => b.text().includes('会话 B'))
    if (!sessionBtn) throw new Error('会话 B 按钮未找到')
    await sessionBtn.trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/')
    expect(router.currentRoute.value.query.session).toBe('s-2')

    await router.push('/traces')
    await nextTick()
    expect(wrapper.find('[data-testid="sidebar-sessions"]').exists()).toBe(false)
  })
})

describe('VIS-5 PageHeader 布局约定组件', () => {
  it('唯一 h1 标题、上下文按需显示、动作插槽与长文本换行类', () => {
    const bare = mount(PageHeader, { props: { title: '链路追踪' } })
    expect(bare.findAll('h1')).toHaveLength(1)
    expect(bare.find('[data-testid="app-page-header-context"]').exists()).toBe(false)
    expect(bare.find('[data-testid="app-page-header-actions"]').exists()).toBe(false)

    const full = mount(PageHeader, {
      props: { title: '项目交接', context: 'repo/very-long-name-' + 'x'.repeat(120) + '/src' },
      slots: { actions: '<button>导入报告</button>' },
    })
    expect(full.get('h1').text()).toBe('项目交接')
    const ctx = full.get('[data-testid="app-page-header-context"]')
    expect(ctx.classes()).toContain('app-page-header-context')
    expect(full.get('[data-testid="app-page-header-actions"]').find('button').exists()).toBe(true)
  })
})

describe('VIS-5 App.vue：ErrorBoundary fallthrough 警告修复与移动抽屉交互', () => {
  let pinia: Pinia
  beforeEach(() => {
    installMatchMediaStub()
    pinia = createPinia()
    setActivePinia(pinia)
    const appStore = useAppStore(pinia)
    appStore.currentUser = { id: 'user-12345678', username: 'alice', is_admin: false } as never
    appStore.sidebarCollapsed = false
    vi.mocked(api.get).mockResolvedValue([])
    vi.mocked(api.post).mockResolvedValue({ id: 's-new', title: '新会话' })
  })
  afterEach(() => vi.unstubAllGlobals())

  it('ErrorBoundary 不接收 class 属性：无 fallthrough class 警告', async () => {
    desktopMatch = true
    installMatchMediaStub()
    const warns: string[] = []
    const router = makeRouter('/')
    await router.isReady()
    const wrapper = mount(App, {
      global: {
        plugins: [pinia, router, [VueQueryPlugin, { queryClient: new QueryClient() }]],
        config: { warnHandler: (msg: string) => warns.push(msg) },
        stubs: { ToastNotification: true, ModelDiscoveryDialog: true },
      },
    })
    await flushPromises()
    expect(wrapper.get('[data-testid="workspace-error-slot"]').exists()).toBe(true)
    expect(warns.filter((w) => w.includes('Extraneous non-props attributes') || w.includes('ErrorBoundary'))).toEqual([])
    wrapper.unmount()
  })

  it('移动抽屉：Esc 关闭、焦点返回汉堡按钮、离页/路由变化后焦点不留在隐藏菜单', async () => {
    desktopMatch = false
    installMatchMediaStub()
    const router = makeRouter('/traces')
    await router.isReady()
    const wrapper = mount(App, {
      attachTo: document.body,
      global: {
        plugins: [pinia, router, [VueQueryPlugin, { queryClient: new QueryClient() }]],
        stubs: { ToastNotification: true, ModelDiscoveryDialog: true },
      },
    })
    await flushPromises()

    const openBtn = wrapper.get('[data-testid="mobile-nav-open"]')
    expect(openBtn.attributes('aria-expanded')).toBe('false')
    expect(document.body.style.overflow).not.toBe('hidden')

    await openBtn.trigger('click')
    await new Promise((resolve) => setTimeout(resolve, 30))
    await flushPromises()
    expect(openBtn.attributes('aria-expanded')).toBe('true')
    expect(document.body.style.overflow).toBe('hidden')
    const sidebarEl = wrapper.get('#app-sidebar').element as HTMLElement
    expect(sidebarEl.contains(document.activeElement)).toBe(true)

    // Esc 关闭
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    await flushPromises()
    expect(openBtn.attributes('aria-expanded')).toBe('false')
    expect(document.body.style.overflow).toBe('')
    expect(document.activeElement).toBe(openBtn.element)

    // 查询串变化（如对话页 replace ?session=）不应关闭已打开的抽屉
    await openBtn.trigger('click')
    await new Promise((resolve) => setTimeout(resolve, 30))
    await flushPromises()
    await router.replace({ path: '/traces', query: { session: 's-9' } })
    await flushPromises()
    expect(openBtn.attributes('aria-expanded')).toBe('true')
    expect(sidebarEl.contains(document.activeElement)).toBe(true)

    // 真正跨页路径变化自动关闭，焦点不在隐藏抽屉里
    await router.push('/project-review')
    await flushPromises()
    expect(openBtn.attributes('aria-expanded')).toBe('false')
    expect(sidebarEl.contains(document.activeElement)).toBe(false)
    expect(document.body.style.overflow).toBe('')

    wrapper.unmount()
    expect(document.body.style.overflow).toBe('')
  })

  it('VIS-5a 移动顶栏方案 B：仅菜单键 + 品牌标识 + 知澜，无重复标题与副标题；侧栏保留副标题', async () => {
    desktopMatch = false
    installMatchMediaStub()
    const router = makeRouter('/project-review')
    await router.isReady()
    const wrapper = mount(App, {
      global: {
        plugins: [pinia, router, [VueQueryPlugin, { queryClient: new QueryClient() }]],
        stubs: { ToastNotification: true, ModelDiscoveryDialog: true },
      },
    })
    await flushPromises()

    const topbar = wrapper.get('[data-testid="mobile-topbar"]')
    expect(topbar.text().trim()).toBe('知澜')
    expect(topbar.find('[data-testid="mobile-page-title"]').exists()).toBe(false)
    expect(topbar.text()).not.toContain('本地项目助手')
    expect(topbar.text()).not.toContain('项目交接')
    const brand = topbar.get('[data-testid="mobile-brand"]')
    expect(brand.find('svg').exists()).toBe(true)
    expect(topbar.get('[data-testid="mobile-nav-open"]').classes()).toEqual(
      expect.arrayContaining(['w-11', 'h-11'])
    )
    // 副标题只留在侧栏
    expect(wrapper.get('#app-sidebar').text()).toContain('本地项目助手')
    wrapper.unmount()

    // 登录页豁免：无顶栏、无侧栏
    const loginRouter = makeRouter('/login')
    await loginRouter.isReady()
    const loginWrapper = mount(App, {
      global: {
        plugins: [pinia, loginRouter, [VueQueryPlugin, { queryClient: new QueryClient() }]],
        stubs: { ToastNotification: true, ModelDiscoveryDialog: true },
      },
    })
    await flushPromises()
    expect(loginWrapper.find('[data-testid="mobile-topbar"]').exists()).toBe(false)
    expect(loginWrapper.find('#app-sidebar').exists()).toBe(false)
    loginWrapper.unmount()
  })

  it('VIS-5a 抽屉可纵向滚动：吸顶品牌区、关闭热区 44、内容区不参与弹性收缩', async () => {
    desktopMatch = false
    installMatchMediaStub()
    const router = makeRouter('/project-review')
    await router.isReady()
    const wrapper = mount(App, {
      attachTo: document.body,
      global: {
        plugins: [pinia, router, [VueQueryPlugin, { queryClient: new QueryClient() }]],
        stubs: { ToastNotification: true, ModelDiscoveryDialog: true },
      },
    })
    await flushPromises()

    await wrapper.get('[data-testid="mobile-nav-open"]').trigger('click')
    await flushPromises()

    const sidebar = wrapper.get('#app-sidebar')
    expect(sidebar.classes()).toEqual(
      expect.arrayContaining(['overflow-y-auto', 'overscroll-contain', 'lg:overflow-hidden'])
    )
    const header = sidebar.find('div')
    expect(header.classes()).toEqual(expect.arrayContaining(['sticky', 'top-0', 'z-10']))
    const closeBtn = wrapper.get('[data-testid="sidebar-drawer-close"]')
    expect(closeBtn.classes()).toEqual(expect.arrayContaining(['w-11', 'h-11']))
    // 导航链接与底部操作在移动端达到 44px 高度；折叠态隐藏的展开键不参与
    for (const link of wrapper.findAll('#app-sidebar nav a[href]')) {
      expect(link.classes()).toContain('max-lg:min-h-11')
    }
    expect(wrapper.get('[data-testid="sidebar-theme-toggle"]').classes()).toContain('max-lg:h-11')
    const logout = wrapper.find('button[aria-label="退出登录"]')
    expect(logout.exists()).toBe(true)
    expect(logout.classes()).toEqual(expect.arrayContaining(['max-lg:min-w-11', 'max-lg:min-h-11']))
    wrapper.unmount()
  })

  it('VIS-5a 桌面折叠态：底部主题与展开按钮纵向排列，各占满 40px 宽且热区 ≥36', async () => {
    desktopMatch = true
    installMatchMediaStub()
    const router = makeRouter('/project-review')
    await router.isReady()
    const appStore = useAppStore(pinia)
    appStore.sidebarCollapsed = true
    const wrapper = mountWithGlobals(AppSidebar, router, pinia)
    await flushPromises()

    const actions = wrapper.get('[data-testid="sidebar-bottom-actions"]')
    expect(actions.classes()).toEqual(expect.arrayContaining(['flex-col']))
    const theme = wrapper.get('[data-testid="sidebar-theme-toggle"]')
    const collapse = wrapper.get('[data-testid="sidebar-collapse-toggle"]')
    for (const btn of [theme, collapse]) {
      expect(btn.classes()).toEqual(expect.arrayContaining(['w-full', 'h-9']))
      expect(btn.classes()).not.toContain('flex-1')
    }
    wrapper.unmount()
  })
})
