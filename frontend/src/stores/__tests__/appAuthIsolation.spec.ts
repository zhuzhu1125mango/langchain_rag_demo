/**
 * AUTH-01 账号隔离核心单测：退出顺序、身份作用域、迟到响应与缓存隔离。
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { mount, flushPromises } from '@vue/test-utils'
import { defineComponent, h, ref, toValue } from 'vue'
import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'

vi.mock('@/utils/axios', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
  },
}))

import { api } from '@/utils/axios'
import { useAppStore, registerAuthReset } from '@/stores/app'
import { useChatStore } from '@/stores/chat'
import { useKBStore } from '@/stores/kb'
import { useTraces, useTraceDetail } from '@/queries/trace'
import { authScope, authGeneration, setAuthScope } from '@/utils/authScope'

const mockedGet = vi.mocked(api.get)
const mockedPost = vi.mocked(api.post)

function requireResult<T>(value: T | undefined): T {
  if (value === undefined) throw new Error('composable 未返回值')
  return value
}

function tokenWithExp(secondsFromNow = 3600): string {
  const enc = (obj: object) =>
    btoa(JSON.stringify(obj)).replace(/=/g, '').replace(/\+/g, '-').replace(/\//g, '_')
  return `${enc({ alg: 'HS256' })}.${enc({ exp: Math.floor(Date.now() / 1000) + secondsFromNow })}.sig`
}

describe('AUTH-01 账号作用域与退出顺序', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    sessionStorage.clear()
    localStorage.clear()
    // 显式主题偏好，避免 jsdom 缺少 matchMedia
    localStorage.setItem('vueuse-dark', 'false')
    mockedGet.mockReset()
    mockedPost.mockReset()
    setAuthScope(null)
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('logout 在首个 await 前同步清空本地令牌、用户与私有状态，并携带旧令牌吊销', async () => {
    const appStore = useAppStore()
    const chatStore = useChatStore()
    const kbStore = useKBStore()
    appStore.setUser({ id: 'user-a', username: 'a' })
    const oldToken = tokenWithExp()
    sessionStorage.setItem('token', oldToken)
    chatStore.setCurrentSession({ id: 's-a', title: 'A', created_at: '', updated_at: '' })
    chatStore.addMessage({ id: 'm-a', role: 'user', content: 'secret' })
    kbStore.setCurrentKB({ id: 'kb-a', name: 'A', created_at: '', updated_at: '' })

    let resetCalls = 0
    const unregister = registerAuthReset(() => {
      resetCalls += 1
      chatStore.resetPrivateState()
      kbStore.resetPrivateState()
    })
    // 慢退出：服务端吊销 5s 后才返回
    let resolveLogout: (value: unknown) => void = () => {}
    mockedPost.mockImplementation(
      () => new Promise((resolve) => { resolveLogout = resolve })
    )

    const logoutPromise = appStore.logout()

    // 尚未等待服务端响应：本地身份/令牌/作用域已立即清空
    expect(appStore.currentUser).toBeNull()
    expect(sessionStorage.getItem('token')).toBeNull()
    expect(authScope.value).toBeNull()
    expect(resetCalls).toBe(1)
    expect(chatStore.currentSession).toBeNull()
    expect(chatStore.messages).toHaveLength(0)
    expect(kbStore.currentKB).toBeNull()
    // 吊销请求显式携带旧令牌（不依赖已清除的当前 token）
    expect(mockedPost).toHaveBeenCalledWith(
      '/auth/logout',
      null,
      expect.objectContaining({
        headers: { Authorization: `Bearer ${oldToken}` },
      })
    )

    resolveLogout({ ok: true })
    await logoutPromise
    unregister()
  })

  it('服务端吊销失败仍完成本地退出', async () => {
    const appStore = useAppStore()
    appStore.setUser({ id: 'user-a', username: 'a' })
    sessionStorage.setItem('token', tokenWithExp())
    mockedPost.mockRejectedValue(new Error('network down'))

    await expect(appStore.logout()).resolves.toBeUndefined()
    expect(appStore.currentUser).toBeNull()
    expect(sessionStorage.getItem('token')).toBeNull()
    expect(authScope.value).toBeNull()
  })

  it('fetchMe 迟到响应在退出/换号后被丢弃，不恢复旧身份', async () => {
    const appStore = useAppStore()
    sessionStorage.setItem('token', tokenWithExp())
    let resolveMe: (value: unknown) => void = () => {}
    mockedGet.mockImplementation(() => new Promise((resolve) => { resolveMe = resolve }))

    const pending = appStore.fetchMe()
    // 等待期间退出
    sessionStorage.removeItem('token')
    appStore.setUser(null)
    const genAfterLogout = authGeneration.value
    resolveMe({ user_id: 'user-a', username: 'a' })
    await pending

    expect(appStore.currentUser).toBeNull()
    expect(authScope.value).toBeNull()
    expect(authGeneration.value).toBe(genAfterLogout)
  })
})

describe('AUTH-01 查询缓存按身份隔离且丢弃迟到响应', () => {
  it('同一参数在 A 退出 B 登录后命中不同缓存键并独立请求', async () => {
    setActivePinia(createPinia())
    mockedGet.mockReset()
    setAuthScope('user-a')
    mockedGet.mockResolvedValueOnce({ total: 1, items: [{ id: 't-a', question: 'A 的问题' }] })

    const captured: { data?: unknown; result?: ReturnType<typeof useTraces> } = {}
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const Comp = defineComponent({
      setup() {
        const result = useTraces(() => ({ limit: 20 }))
        captured.result = result
        return () => h('div')
      },
    })
    const wrapper = mount(Comp, {
      global: { plugins: [[VueQueryPlugin, { queryClient: client }]] },
    })
    await flushPromises()
    expect(toValue(requireResult(captured.result).data)?.items[0]?.question).toBe('A 的问题')
    const callsAfterA = mockedGet.mock.calls.length

    // 身份切换：清空缓存并换号
    await client.cancelQueries()
    client.clear()
    setAuthScope(null)
    setAuthScope('user-b')
    mockedGet.mockResolvedValueOnce({ total: 1, items: [{ id: 't-b', question: 'B 的问题' }] })
    await flushPromises()

    expect(mockedGet.mock.calls.length).toBeGreaterThan(callsAfterA)
    expect(toValue(requireResult(captured.result).data)?.items[0]?.question).toBe('B 的问题')
    wrapper.unmount()
  })

  it('A 的详情请求迟到：换号后旧响应抛出作用域变更错误且不污染 B', async () => {
    setActivePinia(createPinia())
    mockedGet.mockReset()
    setAuthScope('user-a')
    let resolveA: (value: unknown) => void = () => {}
    mockedGet.mockImplementationOnce(() => new Promise((resolve) => { resolveA = resolve }))

    const id = ref<string | null>('trace-a')
    const captured: { result?: ReturnType<typeof useTraceDetail> } = {}
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const Comp = defineComponent({
      setup() {
        const result = useTraceDetail(id)
        captured.result = result
        return () => h('div')
      },
    })
    const wrapper = mount(Comp, {
      global: { plugins: [[VueQueryPlugin, { queryClient: client }]] },
    })
    await flushPromises()
    expect(mockedGet).toHaveBeenCalledTimes(1)

    // 退出并换 B：清缓存/取消在途
    setAuthScope(null)
    client.clear()
    setAuthScope('user-b')
    mockedGet.mockResolvedValueOnce({ id: 'trace-a', question: 'B 可见内容' })
    await flushPromises()

    // 旧 A 响应此时才返回，不得写入 B 的界面
    resolveA({ id: 'trace-a', question: 'SECRET A DETAIL' })
    await flushPromises()
    const text = JSON.stringify(toValue(requireResult(captured.result).data) ?? {})
    expect(text).not.toContain('SECRET A DETAIL')
    wrapper.unmount()
  })
})
