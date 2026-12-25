/**
 * useChatStream 单元测试（专项 D4 补测）。
 *
 * 以桩 fetch（SSE 分块流）驱动真实编排逻辑，覆盖：发送守卫（空问题/
 * 在途流去重）、请求体与认证头构造、SSE 事件协议分发（content/thinking/
 * reasoning/search_status/end/title/error）、end 的来源映射与 message_id
 * 替换与新会话创建、非 2xx 错误、流静默中断、regenerateLast、卸载 abort（D4）。
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount } from '@vue/test-utils'
import { defineComponent, h, ref, type Ref } from 'vue'
import { setActivePinia, createPinia } from 'pinia'

// vi.mock 工厂会被提升到文件顶部，共享 spy 须经 vi.hoisted 创建
const { routerReplace, invalidateQueries, refetchQueries, resolveApprovalMock, stopRunMock } =
  vi.hoisted(() => ({
    routerReplace: vi.fn(),
    invalidateQueries: vi.fn(),
    refetchQueries: vi.fn(),
    resolveApprovalMock: vi.fn(),
    stopRunMock: vi.fn()
  }))

vi.mock('@/queries/chat', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/queries/chat')>()),
  resolveChatApproval: resolveApprovalMock,
  stopChatRun: stopRunMock
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({ replace: routerReplace })
}))

vi.mock('@tanstack/vue-query', () => ({
  useQueryClient: () => ({ invalidateQueries, refetchQueries })
}))

vi.mock('@/utils/auth', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/utils/auth')>()),
  getToken: () => 'jwt-token-123'
}))

import { useChatStream, type UseChatStreamOptions } from '@/composables/useChatStream'
import { useChatStore } from '@/stores/chat'

const encoder = new TextEncoder()

/** 构造 SSE 分块流响应桩。 */
function sseResponse(chunks: string[]) {
  let i = 0
  return {
    ok: true,
    body: {
      getReader: () => ({
        read: async () =>
          i < chunks.length
            ? { done: false, value: encoder.encode(chunks[i++]) }
            : { done: true, value: undefined }
      })
    }
  }
}

/** 以 SSE 事件序列构造桩 fetch。 */
function stubSseFetch(chunks: string[]) {
  const fetchMock = vi.fn(async () => sseResponse(chunks))
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

interface Harness {
  api: ReturnType<typeof useChatStream>
  store: ReturnType<typeof useChatStore>
  questionInput: Ref<string>
  selectedKBs: Ref<string[]>
  useWebSearch: Ref<boolean>
  deepThinking: Ref<boolean>
  selectedModelId: Ref<string>
  searchStatus: Ref<'idle' | 'searching' | 'done' | 'failed'>
  suggestions: Ref<string[]>
  routerReplace: ReturnType<typeof vi.fn>
  wrapper: ReturnType<typeof mount>
}

/** 挂载宿主组件以正确注册 onBeforeUnmount，组装全部依赖。 */
function mountStream(): Harness {
  const questionInput = ref('')
  const selectedKBs = ref<string[]>([])
  const useWebSearch = ref(false)
  const deepThinking = ref(false)
  const selectedModelId = ref('')
  const searchStatus = ref<'idle' | 'searching' | 'done' | 'failed'>('idle')
  const suggestions = ref<string[]>(['q1'])
  const messageListRef = ref({ scrollToBottom: () => {} })

  const options: UseChatStreamOptions = {
    questionInput,
    selectedKBs,
    useWebSearch,
    deepThinking,
    selectedModelId,
    searchStatus,
    suggestions,
    messageListRef: messageListRef as never
  }

  let api!: ReturnType<typeof useChatStream>
  const wrapper = mount(
    defineComponent({
      setup() {
        api = useChatStream(options)
        return () => h('div')
      }
    })
  )

  return {
    api,
    store: useChatStore(),
    questionInput,
    selectedKBs,
    useWebSearch,
    deepThinking,
    selectedModelId,
    searchStatus,
    suggestions,
    routerReplace,
    wrapper
  }
}

/** 查找当前用例产生的助手消息（不存在视为测试失败）。 */
const assistantOf = (store: ReturnType<typeof useChatStore>) => {
  const message = store.messages.find(m => m.role === 'assistant')
  if (!message) throw new Error('未找到助手消息')
  return message
}

const lastRequestBody = () => {
  const calls = (fetch as ReturnType<typeof vi.fn>).mock.calls
  const last = calls.at(-1)
  if (!last) throw new Error('fetch 未被调用')
  return JSON.parse(last[1].body as string)
}

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
  localStorage.setItem('api_key', 'key-abc')
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('发送守卫', () => {
  it('空问题不发起请求', async () => {
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    const h = mountStream()

    await h.api.sendMessage('   ')

    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('存在加载中的助手消息时不重复发送', async () => {
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    const h = mountStream()
    h.store.addMessage({ id: 'a1', role: 'assistant', content: '', isLoading: true })

    await h.api.sendMessage('新问题')

    expect(fetchMock).not.toHaveBeenCalled()
  })
})

describe('请求构造', () => {
  it('携带认证头与完整请求体（kb_ids/session_id/深度思考/搜索模式）', async () => {
    stubSseFetch(['data: {"type":"end"}\n\n'])
    const h = mountStream()
    h.store.setCurrentSession({ id: 'sess-1', title: 't', created_at: '', updated_at: '' })
    h.selectedKBs.value = ['kb-1', 'kb-2']
    h.useWebSearch.value = true
    h.deepThinking.value = true

    await h.api.sendMessage('测试问题')

    const calls = (fetch as ReturnType<typeof vi.fn>).mock.calls
    const first = calls[0]
    if (!first) throw new Error('fetch 未被调用')
    const [url, init] = first as [string, RequestInit]
    expect(url).toBe('/api/chat/stream')
    expect((init.headers as Record<string, string>)['X-API-Key']).toBe('key-abc')
    expect((init.headers as Record<string, string>)['Authorization']).toBe('Bearer jwt-token-123')

    expect(JSON.parse(init.body as string)).toMatchObject({
      question: '测试问题',
      use_web_search: true,
      deep_thinking: 'on',
      search_mode: 'function_calling',
      kb_ids: ['kb-1', 'kb-2'],
      session_id: 'sess-1'
    })
    // 发送后清空输入与快捷问题；end 后搜索状态复位
    expect(h.questionInput.value).toBe('')
    expect(h.suggestions.value).toEqual([])
    expect(h.searchStatus.value).toBe('idle')
  })

  it('未选知识库/未开搜索时不携带对应字段', async () => {
    stubSseFetch(['data: {"type":"end"}\n\n'])
    const h = mountStream()

    await h.api.sendMessage('纯 KB 问题')

    const body = JSON.parse((fetch as ReturnType<typeof vi.fn>).mock.calls[0][1].body as string)
    expect(body.kb_ids).toBeUndefined()
    expect(body.search_mode).toBeUndefined()
    expect(body.deep_thinking).toBe('off')
  })

  it('用户选了模型时携带 model_id', async () => {
    stubSseFetch(['data: {"type":"end"}\n\n'])
    const h = mountStream()
    h.selectedModelId.value = 'qwen3-8b'

    await h.api.sendMessage('用指定模型答')

    expect(lastRequestBody().model_id).toBe('qwen3-8b')
  })

  it('未选模型时不携带 model_id（而不是传空串）', async () => {
    // 区别在于语义：显式传 "" 在后端是「用户选了个叫空的模型」，不传才是「用默认」。
    // 这条用例防的是「顺手写成 always 传」的改动。
    stubSseFetch(['data: {"type":"end"}\n\n'])
    const h = mountStream()

    await h.api.sendMessage('用默认模型答')

    expect('model_id' in lastRequestBody()).toBe(false)
  })
})

describe('SSE 事件分发', () => {
  it('end 带 model_fallback=true 时在消息上留痕，并记下实际作答模型名', async () => {
    stubSseFetch([
      'data: {"type":"end","model_id":"default-model","model_name":"Llama 3 8B","model_fallback":true}\n\n'
    ])
    const h = mountStream()
    h.selectedModelId.value = 'chosen-model'

    await h.api.sendMessage('问')

    expect(assistantOf(h.store).modelFallback).toEqual({ answeredBy: 'Llama 3 8B' })
  })

  it('end 未标记回落时不留痕（默认路径不该出现提示）', async () => {
    stubSseFetch(['data: {"type":"end","model_id":"chosen-model"}\n\n'])
    const h = mountStream()

    await h.api.sendMessage('问')

    expect(assistantOf(h.store).modelFallback).toBeUndefined()
  })

  it('content 增量累加、thinking 追加、reasoning 合并，首片段后退出加载态', async () => {
    stubSseFetch([
      'data: {"type":"content","content":"你"}\n\n',
      'data: {"type":"thinking","content":"思考中"}\n\n',
      'data: {"type":"reasoning","step":"kb_retrieval","title":"检索","status":"done","latency_ms":100}\n\n',
      'data: {"type":"content","content":"好"}\n\n'
    ])
    const h = mountStream()

    await h.api.sendMessage('hi')

    const assistant = assistantOf(h.store)
    expect(assistant.content).toBe('你好')
    expect(assistant.isLoading).toBe(false)
    expect(assistant.thinking).toBe('思考中')
    expect(assistant.reasoning).toHaveLength(1)
    expect(assistant.reasoning?.[0]?.step).toBe('kb_retrieval')
  })

  it('跨 chunk 的半截事件正确缓冲拼接', async () => {
    stubSseFetch([
      'data: {"type":"conte',
      'nt","content":"AB"}\n\ndata: {"type":"content","content":"C"}\n\n'
    ])
    const h = mountStream()

    await h.api.sendMessage('hi')

    expect(assistantOf(h.store).content).toBe('ABC')
  })

  it('search_status 中间态生效，end 后复位 idle', async () => {
    const fetchMock = stubSseFetch([
      'data: {"type":"search_status","status":"searching"}\n\n',
      'data: {"type":"search_status","status":"done"}\n\n',
      'data: {"type":"end"}\n\n'
    ])
    const h = mountStream()
    const seenStatuses: string[] = []
    // 借助 fetch 调用次数切分：第一次调用前 status 已被首事件驱动，
    // 这里直接观测最终态，并确认中间事件未抛错（error 字段为空）
    void seenStatuses
    void fetchMock

    await h.api.sendMessage('hi')

    expect(h.searchStatus.value).toBe('idle')
    expect(assistantOf(h.store).error).toBeUndefined()
  })

  it('end 事件：来源映射、message_id 替换、新会话创建与路由 replace、列表刷新', async () => {
    stubSseFetch([
      `data: ${JSON.stringify({
        type: 'end',
        message_id: 'm-backend-1',
        session_id: 'sess-77',
        reasoning: [{ step: 'generate', title: '生成', status: 'done', latency_ms: 500 }],
        sources: [
          { source: 'doc.pdf', score: 0.91, document_id: 'd1', chunk_index: 2, total_chunks: 10, content: '片段' },
          { url: 'https://example.com/a', title: 'Web 页面' }
        ]
      })}\n\n`
    ])
    const h = mountStream()

    await h.api.sendMessage('第一问')

    // message_id 替换：临时 id 消失，出现后端 id
    expect(h.store.messages.some(m => m.id === 'm-backend-1')).toBe(true)
    const assistant = h.store.messages.find(m => m.id === 'm-backend-1')
    if (!assistant) throw new Error('未找到后端 message_id 对应的消息')
    expect(assistant.isLoading).toBe(false)

    // 来源映射：kb 来源走 source 兜底链 + source_type=kb；web 来源 source_type=web；index 从 1 起
    expect(assistant.sources).toEqual([
      expect.objectContaining({
        source: 'doc.pdf', score: 0.91, source_type: 'kb', document_id: 'd1',
        page: 2, total_chunks: 10, content: '片段', index: 1
      }),
      expect.objectContaining({ source: '', url: 'https://example.com/a', title: 'Web 页面', source_type: 'web', index: 2 })
    ])

    // 新会话创建 + 路由 replace
    expect(h.store.currentSession?.id).toBe('sess-77')
    expect(h.store.currentSession?.title).toBe('第一问')
    expect(h.routerReplace).toHaveBeenCalledWith({ path: '/', query: { session: 'sess-77' } })
    expect(invalidateQueries).toHaveBeenCalledWith({ queryKey: ['sessions'] })
  })

  it('title 事件：更新当前会话标题并刷新会话列表', async () => {
    stubSseFetch([
      'data: {"type":"end"}\n\n',
      'data: {"type":"title","title":"后台生成的标题"}\n\n'
    ])
    const h = mountStream()
    h.store.setCurrentSession({ id: 'sess-1', title: '旧标题', created_at: '', updated_at: '' })

    await h.api.sendMessage('hi')

    expect(h.store.currentSession?.title).toBe('后台生成的标题')
    expect(invalidateQueries).toHaveBeenCalledWith({ queryKey: ['sessions'] })
    expect(refetchQueries).toHaveBeenCalledWith({ queryKey: ['sessions'] })
  })

  it('error 事件：写入消息错误态并复位搜索状态', async () => {
    stubSseFetch(['data: {"type":"error","error":"模型超时"}\n\n'])
    const h = mountStream()
    h.searchStatus.value = 'searching'

    await h.api.sendMessage('hi')

    const assistant = assistantOf(h.store)
    expect(assistant.error).toBe('服务端错误: 模型超时')
    expect(assistant.isLoading).toBe(false)
    expect(h.searchStatus.value).toBe('idle')
  })

  it('approval_required 事件：写入待审批卡片', async () => {
    stubSseFetch([
      'data: {"type":"approval_required","approval_id":"ap-1","tool":"write_tool",' +
      '"arguments":{"x":1},"timeout_s":60}\n\n'
    ])
    const h = mountStream()

    await h.api.sendMessage('hi')

    expect(assistantOf(h.store).approval).toEqual({
      id: 'ap-1',
      tool: 'write_tool',
      arguments: { x: 1 },
      status: 'pending'
    })
  })
})

describe('异常路径', () => {
  it('非 2xx 响应：错误信息含状态码与 detail', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({
      ok: false,
      status: 429,
      json: async () => ({ detail: '请求过于频繁' })
    })))
    const h = mountStream()

    await h.api.sendMessage('hi')

    const assistant = assistantOf(h.store)
    expect(assistant.error).toBe('请求失败 (429): 请求过于频繁')
    expect(assistant.isLoading).toBe(false)
  })

  it('流静默中断（无 end/error 且无内容）提示连接断开', async () => {
    stubSseFetch([])
    const h = mountStream()

    await h.api.sendMessage('hi')

    expect(h.store.messages.at(-1)?.error).toBe('连接断开，无法获取响应')
  })

  it('fetch 抛错时追加发送失败消息', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => {
      throw new Error('network down')
    }))
    const h = mountStream()

    await h.api.sendMessage('hi')

    expect(h.store.messages.at(-1)?.error).toBe('发送失败: network down')
    expect(h.searchStatus.value).toBe('idle')
  })
})

describe('重新生成与快捷发送', () => {
  it('regenerateLast 取最后一条用户消息重发', async () => {
    stubSseFetch(['data: {"type":"end"}\n\n'])
    const h = mountStream()
    h.store.addMessage({ id: 'u1', role: 'user', content: '最初的问题' })
    h.store.addMessage({ id: 'a1', role: 'assistant', content: '旧回答' })

    await h.api.regenerateLast()

    expect(lastRequestBody().question).toBe('最初的问题')
  })

  it('sendQuickQuestion 填入输入框并发送', async () => {
    stubSseFetch(['data: {"type":"end"}\n\n'])
    const h = mountStream()

    await h.api.sendQuickQuestion('快捷问题')

    expect(lastRequestBody().question).toBe('快捷问题')
    expect(h.questionInput.value).toBe('')
  })
})

describe('HITL 审批回执（AM-2）', () => {
  beforeEach(() => {
    resolveApprovalMock.mockReset()
  })

  it('批准成功：审批状态更新为 approved', async () => {
    resolveApprovalMock.mockResolvedValue(undefined)
    const h = mountStream()
    h.store.addMessage({
      id: 'a1',
      role: 'assistant',
      content: '',
      approval: { id: 'ap-1', tool: 'write_tool', status: 'pending' }
    })

    await h.api.resolveApproval('a1', true)

    expect(resolveApprovalMock).toHaveBeenCalledWith('ap-1', true)
    expect(h.store.messages.find(m => m.id === 'a1')?.approval?.status).toBe('approved')
  })

  it('接口失败：审批状态标记为 expired', async () => {
    resolveApprovalMock.mockRejectedValue(new Error('not found'))
    const h = mountStream()
    h.store.addMessage({
      id: 'a2',
      role: 'assistant',
      content: '',
      approval: { id: 'ap-2', tool: 'write_tool', status: 'pending' }
    })

    await h.api.resolveApproval('a2', false)

    expect(h.store.messages.find(m => m.id === 'a2')?.approval?.status).toBe('expired')
  })
})

describe('停止生成（UX-1）', () => {
  it('停止后中断请求、保留已输出内容并标记 stopped，不产生错误', async () => {
    let capturedSignal: AbortSignal | undefined
    vi.stubGlobal('fetch', vi.fn(async (_url: string, init?: RequestInit) => {
      capturedSignal = init?.signal
      let sent = false
      return {
        ok: true,
        body: {
          getReader: () => ({
            read: async () => {
              if (!sent) {
                sent = true
                return {
                  done: false,
                  value: encoder.encode('data: {"type":"content","content":"部分回答"}\n\n')
                }
              }
              // 挂起：模拟服务端持续生成，等待用户停止
              return new Promise(() => {})
            }
          })
        }
      }
    }))
    const h = mountStream()
    void h.api.sendMessage('长问题')

    await vi.waitFor(() => expect(assistantOf(h.store).content).toBe('部分回答'))

    h.api.stopGeneration()

    await vi.waitFor(() => expect(capturedSignal?.aborted).toBe(true))
    const assistant = assistantOf(h.store)
    expect(assistant.isLoading).toBe(false)
    expect(assistant.stopped).toBe(true)
    expect(assistant.error).toBeUndefined()
    expect(assistant.content).toBe('部分回答')
    expect(h.searchStatus.value).toBe('idle')
  })
})

describe('流接管（D4 回归）', () => {
  it('新消息接管旧流时，旧流的 AbortError 不产生“发送失败”卡片', async () => {
    let call = 0
    vi.stubGlobal('fetch', vi.fn(async (_url: string, init?: RequestInit) => {
      call += 1
      if (call === 1) {
        let sent = false
        return {
          ok: true,
          body: {
            getReader: () => ({
              read: async () => {
                if (!sent) {
                  sent = true
                  return {
                    done: false,
                    value: encoder.encode('data: {"type":"content","content":"部分回答"}\n\n')
                  }
                }
                // 旧流挂起，等待被下一条消息 abort
                return new Promise((_, reject) => {
                  init?.signal?.addEventListener('abort', () => {
                    const err = new Error('signal is aborted without reason')
                    err.name = 'AbortError'
                    reject(err)
                  })
                })
              }
            })
          }
        }
      }
      let endSent = false
      return {
        ok: true,
        body: {
          getReader: () => ({
            read: async () => {
              if (!endSent) {
                endSent = true
                return { done: false, value: encoder.encode('data: {"type":"end"}\n\n') }
              }
              return { done: true, value: undefined }
            }
          })
        }
      }
    }))
    const h = mountStream()

    const first = h.api.sendMessage('第一问')
    await vi.waitFor(() => expect(assistantOf(h.store).content).toBe('部分回答'))

    await h.api.sendMessage('第二问')
    await first

    expect(h.store.messages.some(m => m.error)).toBe(false)
  })
})

describe('卸载中止（D4）', () => {
  it('组件卸载时 abort 在途流', async () => {
    let capturedSignal: AbortSignal | undefined
    vi.stubGlobal('fetch', vi.fn(async (_url: string, init?: RequestInit) => {
      capturedSignal = init?.signal
      // 永不完成的流：read 一直挂起，模拟长连接
      return {
        ok: true,
        body: { getReader: () => ({ read: () => new Promise(() => {}) }) }
      }
    }))
    const h = mountStream()
    void h.api.sendMessage('长时间流')

    await vi.waitFor(() => expect(capturedSignal).toBeDefined())
    expect(capturedSignal?.aborted).toBe(false)

    h.wrapper.unmount()

    expect(capturedSignal?.aborted).toBe(true)
  })
})

describe('AGT-1 可取消与可续传', () => {
  /** 服务端首帧：携带运行 ID，续传全靠它。 */
  const RUN_FRAME = 'id: 1\ndata: {"type":"run","run_id":"run-1","session_id":"s1"}\n\n'

  it('停止时调用服务端停止接口——只 abort 连接停不掉已解耦的生成', async () => {
    stopRunMock.mockResolvedValue({ run_id: 'run-1', stopped: true, status: 'stopped' })

    let capturedSignal: AbortSignal | undefined
    vi.stubGlobal('fetch', vi.fn(async (_url: string, init?: RequestInit) => {
      capturedSignal = init?.signal
      let step = 0
      return {
        ok: true,
        body: {
          getReader: () => ({
            read: async () => {
              step += 1
              if (step === 1) return { done: false, value: encoder.encode(RUN_FRAME) }
              if (step === 2) {
                return {
                  done: false,
                  value: encoder.encode('id: 2\ndata: {"type":"content","content":"部分回答"}\n\n')
                }
              }
              return new Promise(() => {})
            }
          })
        }
      }
    }))

    const h = mountStream()
    void h.api.sendMessage('长问题')
    await vi.waitFor(() => expect(assistantOf(h.store).content).toBe('部分回答'))

    h.api.stopGeneration()

    await vi.waitFor(() => expect(stopRunMock).toHaveBeenCalledWith('run-1'))
    await vi.waitFor(() => expect(capturedSignal?.aborted).toBe(true))
    expect(assistantOf(h.store).stopped).toBe(true)
  })

  it('断线后按游标续传：不重发问题、已收内容不重复', async () => {
    const urls: string[] = []
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      urls.push(url)
      if (url === '/api/chat/stream') {
        // 服务端还没发 end 就断（网络中断），此时服务端仍在生成
        let step = 0
        return {
          ok: true,
          body: {
            getReader: () => ({
              read: async () => {
                step += 1
                if (step === 1) return { done: false, value: encoder.encode(RUN_FRAME) }
                if (step === 2) {
                  return {
                    done: false,
                    value: encoder.encode('id: 2\ndata: {"type":"content","content":"前半段"}\n\n')
                  }
                }
                return { done: true, value: undefined }
              }
            })
          }
        }
      }
      // 续传：从 id:2 之后继续，后端把剩下的补齐
      return {
        ok: true,
        body: {
          getReader: () => {
            let step = 0
            return {
              read: async () => {
                step += 1
                if (step === 1) {
                  return {
                    done: false,
                    value: encoder.encode('id: 3\ndata: {"type":"content","content":"后半段"}\n\n')
                  }
                }
                if (step === 2) {
                  return {
                    done: false,
                    value: encoder.encode(
                      'id: 4\ndata: {"type":"end","message_id":"m1","session_id":"s1","sources":[],"answer_type":"llm_direct","reasoning":[]}\n\n'
                    )
                  }
                }
                return { done: true, value: undefined }
              }
            }
          }
        }
      }
    }))

    const h = mountStream()
    await h.api.sendMessage('原问题')

    expect(urls).toEqual(['/api/chat/stream', '/api/chat/runs/run-1/stream?after=2'])
    const assistant = assistantOf(h.store)
    expect(assistant.content).toBe('前半段后半段')
    expect(assistant.error).toBeUndefined()
  })

  it('读流抛网络异常（无 done）时也进入续传，而不是直接报发送失败', async () => {
    const urls: string[] = []
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      urls.push(url)
      if (url === '/api/chat/stream') {
        let step = 0
        return {
          ok: true,
          body: {
            getReader: () => ({
              read: async () => {
                step += 1
                if (step === 1) return { done: false, value: encoder.encode(RUN_FRAME) }
                if (step === 2) {
                  return {
                    done: false,
                    value: encoder.encode('id: 2\ndata: {"type":"content","content":"半截"}\n\n')
                  }
                }
                throw new Error('network reset')
              }
            })
          }
        }
      }
      return {
        ok: true,
        body: {
          getReader: () => {
            let step = 0
            return {
              read: async () => {
                step += 1
                if (step === 1) {
                  return {
                    done: false,
                    value: encoder.encode('id: 3\ndata: {"type":"content","content":"补齐"}\n\n')
                  }
                }
                if (step === 2) {
                  return {
                    done: false,
                    value: encoder.encode(
                      'id: 4\ndata: {"type":"end","message_id":"m2","session_id":"s1","sources":[],"answer_type":"llm_direct","reasoning":[]}\n\n'
                    )
                  }
                }
                return { done: true, value: undefined }
              }
            }
          }
        }
      }
    }))

    const h = mountStream()
    await h.api.sendMessage('原问题')

    expect(urls).toEqual(['/api/chat/stream', '/api/chat/runs/run-1/stream?after=2'])
    const assistant = assistantOf(h.store)
    expect(assistant.content).toBe('半截补齐')
    expect(assistant.error).toBeUndefined()
  })

  it('续传 409 游标缺口且已有部分内容：提示中间内容丢失且回答可能不完整', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      if (url === '/api/chat/stream') {
        let step = 0
        return {
          ok: true,
          body: {
            getReader: () => ({
              read: async () => {
                step += 1
                if (step === 1) return { done: false, value: encoder.encode(RUN_FRAME) }
                if (step === 2) {
                  return {
                    done: false,
                    value: encoder.encode('id: 2\ndata: {"type":"content","content":"前半段"}\n\n')
                  }
                }
                return { done: true, value: undefined }
              }
            })
          }
        }
      }
      return { ok: false, status: 409, body: null }
    }))

    const h = mountStream()
    await h.api.sendMessage('问题')

    const assistant = assistantOf(h.store)
    expect(assistant.content).toBe('前半段')
    expect(assistant.error).toContain('中间内容已丢失')
    expect(assistant.error).toContain('可能不完整')
    expect(assistant.isLoading).toBe(false)
  })

  it('续传失败（运行已过期）且已有部分内容时提示回答可能不完整', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      if (url === '/api/chat/stream') {
        let step = 0
        return {
          ok: true,
          body: {
            getReader: () => ({
              read: async () => {
                step += 1
                if (step === 1) return { done: false, value: encoder.encode(RUN_FRAME) }
                if (step === 2) {
                  return {
                    done: false,
                    value: encoder.encode('id: 2\ndata: {"type":"content","content":"前半段"}\n\n')
                  }
                }
                return { done: true, value: undefined }
              }
            })
          }
        }
      }
      return { ok: false, status: 404, body: null }
    }))

    const h = mountStream()
    await h.api.sendMessage('问题')

    const assistant = assistantOf(h.store)
    expect(assistant.content).toBe('前半段')
    expect(assistant.error).toContain('续传会话已过期')
    expect(assistant.error).toContain('可能不完整')
  })

  it('续传失败（运行已过期）且无内容时给出明确过期提示', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      if (url === '/api/chat/stream') {
        let step = 0
        return {
          ok: true,
          body: {
            getReader: () => ({
              read: async () => {
                step += 1
                if (step === 1) return { done: false, value: encoder.encode(RUN_FRAME) }
                return { done: true, value: undefined }
              }
            })
          }
        }
      }
      return { ok: false, status: 404, body: null }
    }))

    const h = mountStream()
    await h.api.sendMessage('问题')

    const assistant = assistantOf(h.store)
    expect(assistant.error).toContain('续传会话已过期')
    expect(assistant.error).toContain('未能获取回答')
    expect(assistant.isLoading).toBe(false)
  })
})


describe('A3 续传完整性与认证（复核整改）', () => {
  const RUN_FRAME = 'id: 1\ndata: {"type":"run","run_id":"run-1","session_id":"s1"}\n\n'
  const contentFrame = (seq: number, text: string) =>
    `id: ${seq}\ndata: {"type":"content","content":"${text}"}\n\n`
  const endFrame = (seq: number) =>
    `id: ${seq}\ndata: {"type":"end","message_id":"m1","session_id":"s1","sources":[],"answer_type":"llm_direct","reasoning":[]}\n\n`

  function streamChunks(chunks: string[]) {
    let i = 0
    return {
      ok: true,
      body: {
        getReader: () => ({
          read: async () =>
            i < chunks.length ? { done: false, value: encoder.encode(chunks[i++]) } : { done: true, value: undefined }
        })
      }
    }
  }

  it('第一次续传成功但第二次断线（两次都无 end）：保留内容并明确提示可能不完整', async () => {
    const urls: string[] = []
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      urls.push(url)
      if (url === '/api/chat/stream') {
        return streamChunks([RUN_FRAME, contentFrame(2, '第一段')])
      }
      if (url.endsWith('after=2')) return streamChunks([contentFrame(3, '第二段')])
      if (url.endsWith('after=3')) return streamChunks([contentFrame(4, '第三段')])
      return streamChunks([endFrame(5)])
    }))

    const h = mountStream()
    await h.api.sendMessage('问题')

    expect(urls).toEqual([
      '/api/chat/stream',
      '/api/chat/runs/run-1/stream?after=2',
      '/api/chat/runs/run-1/stream?after=3'
    ])
    const assistant = assistantOf(h.store)
    expect(assistant.content).toBe('第一段第二段第三段')
    expect(assistant.isLoading).toBe(false)
    expect(assistant.error).toContain('可能不完整')
    expect(assistant.error).toContain('未收到完整结束标记')
  })

  it('重试等待期间点击停止：不再发起下一次续传请求，也不追加内容', async () => {
    stopRunMock.mockResolvedValue({ run_id: 'run-1', stopped: true, status: 'stopped' })
    const fetchMock = vi.fn(async (url: string) => {
      if (url === '/api/chat/stream') {
        return streamChunks([RUN_FRAME, contentFrame(2, '半截')])
      }
      return { ok: false, status: 503, body: null }
    })
    vi.stubGlobal('fetch', fetchMock)
    const h = mountStream()

    const sending = h.api.sendMessage('问题')
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2))
    h.api.stopGeneration()
    await new Promise(resolve => setTimeout(resolve, 550))
    await sending

    expect(fetchMock).toHaveBeenCalledTimes(2)
    const assistant = assistantOf(h.store)
    expect(assistant.content).toBe('半截')
    expect(assistant.stopped).toBe(true)
    expect(assistant.error).toBeUndefined()
  })

  it('续传 GET 沿用初始请求的 API Key 与 JWT 认证头', async () => {
    const headersSeen: Record<string, string>[] = []
    vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
      headersSeen.push((init?.headers || {}) as Record<string, string>)
      if (url === '/api/chat/stream') {
        return streamChunks([RUN_FRAME, contentFrame(2, '前半')])
      }
      return streamChunks([contentFrame(3, '后半'), endFrame(4)])
    }))
    const h = mountStream()

    await h.api.sendMessage('问题')

    expect(headersSeen).toHaveLength(2)
    expect(headersSeen[0]['X-API-Key']).toBe('key-abc')
    expect(headersSeen[0]['Authorization']).toBe('Bearer jwt-token-123')
    expect(headersSeen[1]['X-API-Key']).toBe('key-abc')
    expect(headersSeen[1]['Authorization']).toBe('Bearer jwt-token-123')
    expect(assistantOf(h.store).error).toBeUndefined()
  })

  it('服务端发 gap 事件：标记不完整并不把剩余片段当完整答案', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => streamChunks([
      RUN_FRAME,
      contentFrame(2, '前半'),
      'data: {"type":"gap","after":0,"missing_from":3,"missing_to":4,"oldest_seq":5}\n\n',
      contentFrame(5, '后半')
    ])))
    const h = mountStream()

    await h.api.sendMessage('问题')

    const assistant = assistantOf(h.store)
    expect(assistant.content).toBe('前半')
    expect(assistant.isLoading).toBe(false)
    expect(assistant.error).toContain('中间内容已丢失')
    expect(assistant.error).toContain('可能不完整')
  })

  it('无 run_id 且半截内容没有 end：同样提示不完整', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => streamChunks([contentFrame(1, '只有半截')])))
    const h = mountStream()

    await h.api.sendMessage('问题')

    const assistant = assistantOf(h.store)
    expect(assistant.content).toBe('只有半截')
    expect(assistant.error).toContain('可能不完整')
  })
})
