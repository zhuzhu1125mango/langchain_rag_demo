import { onBeforeUnmount } from 'vue'
import { useRouter } from 'vue-router'
import { useQueryClient } from '@tanstack/vue-query'
import { useChatStore } from '@/stores/chat'
import type { MessageSource, ReasoningStep } from '@/queries/chat'
import { resolveChatApproval, stopChatRun } from '@/queries/chat'
import type ChatMessageList from '@/components/chat/ChatMessageList.vue'
import { getToken } from '@/utils/auth'
import { generateId } from '@/utils/id'
import { mergeReasoningSteps } from '@/utils/reasoning'
import type { Ref } from 'vue'

/**
 * 聊天 SSE 流式对话编排（从 ChatView.vue 抽取，行为不变）。
 *
 * 覆盖：消息发送、fetch 流式读取与 SSE 事件协议分发、reasoning 节流、
 * 在途流控制器（卸载/切换时 abort）、快捷发送与重新生成。
 */

/** 后端来源元数据的原始结构（SSE end 事件与会话历史加载共用）。 */
export interface RawSourceMeta {
  source?: string
  score?: number
  filename?: string
  url?: string
  title?: string
  source_type?: string
  content?: string
  page_content?: string
  document_id?: string
  chunk_index?: number
  total_chunks?: number
}

export interface UseChatStreamOptions {
  questionInput: Ref<string>
  selectedKBs: Ref<string[]>
  useWebSearch: Ref<boolean>
  deepThinking: Ref<boolean>
  /** 用户选择的模型 id（空串=用后端默认路由模型）；只在非空时进请求体 */
  selectedModelId: Ref<string>
  searchStatus: Ref<'idle' | 'searching' | 'done' | 'failed'>
  /** 发送成功后需要清空的输入辅助状态（如推荐问题列表） */
  suggestions: Ref<string[]>
  messageListRef: Ref<InstanceType<typeof ChatMessageList> | null>
}

/** AbortError 判定：主动停止/主动关闭都会触发，不能当成网络故障。 */
function isAbortError(error: unknown): boolean {
  return typeof error === 'object' && error !== null && (error as { name?: string }).name === 'AbortError'
}

/** 可中断的退避等待：停止/卸载触发 abort 后立刻结束，不再发起下一次续传请求。 */
function abortableDelay(ms: number, signal: AbortSignal): Promise<boolean> {
  return new Promise(resolve => {
    if (signal.aborted) {
      resolve(false)
      return
    }
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort)
      resolve(true)
    }, ms)
    const onAbort = () => {
      clearTimeout(timer)
      resolve(false)
    }
    signal.addEventListener('abort', onAbort, { once: true })
  })
}

export function useChatStream(options: UseChatStreamOptions) {
  const { questionInput, selectedKBs, useWebSearch, deepThinking, selectedModelId, searchStatus, suggestions, messageListRef } = options
  const chatStore = useChatStore()
  const queryClient = useQueryClient()
  const router = useRouter()

  // 当前活动的 SSE 流控制器（D4）：提升到组合函数作用域，组件卸载时统一 abort，
  // 避免切页/卸载后流仍在后台写入已销毁的消息。
  let activeStreamController: AbortController | null = null
  // UX-1：用户主动停止生成（区别于网络异常，停止不应展示错误卡片）
  let stopRequested = false
  // 当前流式回答对应的助手消息 ID（内容到达后 isLoading 即变为 false，
  // 停止时不能只靠 isLoading 定位目标消息）
  let activeAssistantMessageId: string | null = null
  // AGT-1：服务端运行 ID 与已收到的最后一个事件序号。生成已与连接解耦，
  // 断线后凭这两个值续传，不必重问一遍、也不会重复渲染已收到的内容。
  let activeRunId: string | null = null
  let lastEventSeq = 0

  // SSE reasoning 事件节流：同一帧内多次 reasoning 更新合并为一次状态提交，
  // 避免高频时间线更新导致渲染抖动。
  let reasoningRafId: number | null = null

  /** 取消挂起的 reasoning 节流更新。 */
  function cancelReasoningRaf(): void {
    if (reasoningRafId !== null) {
      cancelAnimationFrame(reasoningRafId)
      reasoningRafId = null
    }
  }

  /** 认证头：初始 POST 与续传 GET 必须使用同一套凭据（API Key 与 JWT 都可能存在）。 */
  function buildAuthHeaders(): Record<string, string> {
    const headers: Record<string, string> = {}
    const apiKey = localStorage.getItem('api_key')
    if (apiKey) headers['X-API-Key'] = apiKey
    const token = getToken()
    if (token) headers['Authorization'] = `Bearer ${token}`
    return headers
  }

  /**
   * AGT-1：断线续传。凭 run_id + 已收序号重新挂上服务端仍在跑的生成，
   * 从断点继续接收，不重发问题、也不重复渲染已收内容。
   *
   * 返回值交给调用方决定提示：
   * - resumed：成功挂上并读到流结束（是否收到 end 由 processEvent 记录）
   * - expired：404 运行已过期/重启，无法续传
   * - gap：409 游标早于缓冲最旧帧，中间事件已丢
   * - failed：网络持续不通或其它拒绝
   * - aborted：用户停止/组件卸载
   */
  async function resumeActiveRun(
    pump: (body: ReadableStream<Uint8Array>) => Promise<void>,
    outerController: AbortController
  ): Promise<'resumed' | 'expired' | 'gap' | 'failed' | 'aborted'> {
    const runId = activeRunId
    if (!runId) return 'failed'

    for (let attempt = 0; attempt < 2; attempt++) {
      if (stopRequested || outerController.signal.aborted || !activeRunId) return 'aborted'
      const controller = new AbortController()
      activeStreamController = controller
      try {
        const response = await fetch(`/api/chat/runs/${runId}/stream?after=${lastEventSeq}`, {
          headers: buildAuthHeaders(),
          signal: controller.signal
        })
        if (!response.ok || !response.body) {
          if (response.status === 404) return 'expired'
          if (response.status === 409) return 'gap'
          if (response.status >= 400 && response.status < 500) return 'failed'
          // 5xx/网关抖动：退避重试一次；等待可被停止/卸载立即打断
          if (attempt === 1) return 'failed'
          const waited = await abortableDelay(400 * (attempt + 1), controller.signal)
          if (!waited || stopRequested) return 'aborted'
          continue
        }
        try {
          await pump(response.body)
          return 'resumed'
        } catch (error) {
          if (isAbortError(error) || stopRequested) return 'aborted'
          if (attempt === 1) return 'failed'
          const waited = await abortableDelay(400 * (attempt + 1), controller.signal)
          if (!waited || stopRequested) return 'aborted'
        }
      } catch (error) {
        if (isAbortError(error) || stopRequested) return 'aborted'
        if (attempt === 1) return 'failed'
        const waited = await abortableDelay(400 * (attempt + 1), controller.signal)
        if (!waited || stopRequested) return 'aborted'
      } finally {
        // 交还控制权：停止/卸载仍作用于原控制器
        if (activeStreamController === controller) activeStreamController = outerController
      }
    }
    return 'failed'
  }

  /** 发送用户问题，通过 SSE 接收流式回答；传入 overrideQuestion 用于重新生成场景。 */
  async function sendMessage(overrideQuestion?: string): Promise<void> {
    const question = (overrideQuestion ?? questionInput.value).trim()
    if (!question) return

    const hasLoadingMessage = chatStore.messages.some(m => m.role === 'assistant' && m.isLoading)
    if (hasLoadingMessage) return

    stopRequested = false
    activeRunId = null
    lastEventSeq = 0
    chatStore.setTyping(true)

    if (useWebSearch.value) {
      searchStatus.value = 'searching'
    }

    questionInput.value = ''

    chatStore.addMessage({
      id: generateId(),
      role: 'user',
      content: question
    })

    chatStore.addQuestionToHistory(question)

    suggestions.value = []

    messageListRef.value?.scrollToBottom()

    // 本次调用的控制器快照：用于在 finally 中判断“我是否仍是在途流”，
    // 避免旧流被新消息接管后把新流的 typing 状态误置为 false。
    let invocationController: AbortController | null = null
    // 跨 try/catch 使用：主动关闭标记与 AbortError 判定（catch 中需忽略）。
    let streamEnded = false

    try {
      let assistantMsgId = generateId()
      activeAssistantMessageId = assistantMsgId
      chatStore.addMessage({
        id: assistantMsgId,
        role: 'assistant',
        content: '',
        sources: [],
        isLoading: true
      })

      messageListRef.value?.scrollToBottom()

      // 改用 POST + fetch 流式读取（替代 EventSource）：
      //   - question 不再走 URL query，避免进入 nginx 访问日志与浏览器历史
      //   - EventSource 无法携带自定义头，POST 可统一走 X-API-Key 认证
      const requestHeaders: Record<string, string> = {
        'Content-Type': 'application/json',
        ...buildAuthHeaders()
      }

      const requestBody: Record<string, unknown> = {
        question,
        use_web_search: useWebSearch.value,
        deep_thinking: deepThinking.value ? 'on' : 'off'
      }

      // 只在用户明确选了模型时携带：空串交给后端走任务路由默认模型。
      // 不要传 model_id: '' —— 后端虽有校验器兜住，但「显式传空」和「不传」在
      // 请求日志里是两种语义，排查时会误导。
      if (selectedModelId.value) {
        requestBody.model_id = selectedModelId.value
      }

      if (useWebSearch.value) {
        requestBody.search_mode = 'function_calling'
      }

      if (selectedKBs.value.length > 0) {
        requestBody.kb_ids = selectedKBs.value
      }

      if (chatStore.currentSession?.id) {
        requestBody.session_id = chatStore.currentSession.id
      }

      const controller = new AbortController()
      invocationController = controller
      activeStreamController?.abort()
      activeStreamController = controller
      let receivedContent = false
      let receivedEnd = false
      // streamEnded 同时表示“本端主动关闭”：此后 reader 抛出的 AbortError
      // 属于预期行为，不能再走网络异常分支追加错误卡片。
      const closeStream = () => {
        if (!streamEnded) {
          streamEnded = true
          controller.abort()
        }
      }

      // SSE 事件协议：
      //   - content：data.content 为增量文本片段，累加到助手消息内容上
      //              （B2-3：事实校验警告也可能在 end 之后补发，仍按增量追加）
      //   - thinking：模型原始思考增量（深度思考开启时），累加到助手消息 thinking 上
      //   - reasoning：搜索/思考过程结构化数据，供前端折叠面板展示
      //   - search_status：向后兼容，映射为 reasoning 步骤并更新搜索按钮状态
      //   - end：回答结束，data.sources 为来源列表，data.message_id 为后端正式消息 ID，
      //          data.session_id 用于新会话创建，data.reasoning 为完整推理过程；
      //          收到 end 后不主动断开，等待后端补发 title 事件后由服务端关闭连接
      //   - title：后台生成的会话标题（C7：end 先发、标题后补），更新侧栏会话标题
      //   - error：data.error 为错误描述，展示后关闭连接
      const processEvent = (eventData: string) => {
        try {
          const data = JSON.parse(eventData)
          // D4 修复：由此前动态取最后一条改为按本次流创建的目标消息 id 定位。
          // 流式期间若发生会话切换/消息清空，动态取 last 会把增量错写到别的消息上；
          // 用 assistantMsgId 精确定位（end 前的 message_id 替换不影响流期内写入）。
          const lastMsg = chatStore.messages.find(m => m.id === assistantMsgId)
          if (!lastMsg) return

          // AGT-1：首帧携带服务端运行 ID。断线后凭它续传；没有它就只能判「连接断开」
          if (data.type === 'run') {
            if (typeof data.run_id === 'string' && data.run_id) {
              activeRunId = data.run_id
            }
            return
          }

          if (data.type === 'search_status') {
            searchStatus.value = data.status || 'idle'
            return
          }

          if (data.type === 'thinking') {
            if (data.content) {
              const updatedThinking = (lastMsg.thinking || '') + data.content
              chatStore.updateMessage(lastMsg.id, { thinking: updatedThinking })
              messageListRef.value?.scrollToBottom()
            }
            return
          }

          if (data.type === 'reasoning') {
            const step = data as ReasoningStep
            const current = lastMsg.reasoning || []
            const merged = mergeReasoningSteps(current, [step])
            chatStore.updateMessage(lastMsg.id, { reasoning: merged })
            return
          }

          // AM-2 HITL：高危工具执行前审批，渲染审批卡片等待用户回执
          if (data.type === 'approval_required') {
            chatStore.updateMessage(lastMsg.id, {
              approval: {
                id: data.approval_id,
                tool: data.tool,
                arguments: data.arguments,
                status: 'pending'
              }
            })
            messageListRef.value?.scrollToBottom()
            return
          }

          if (data.type === 'title') {
            // C7：end 先发，标题后台生成完成后补发；更新当前会话标题并刷新侧栏列表
            if (data.title && chatStore.currentSession) {
              chatStore.updateCurrentSessionTitle(data.title)
            }
            queryClient.invalidateQueries({ queryKey: ['sessions'] })
            queryClient.refetchQueries({ queryKey: ['sessions'] })
            return
          }

          // A3：流已开始后服务端缓冲溢出，明确告知中间帧缺失，绝不把剩下片段当完整答案
          if (data.type === 'gap') {
            cancelReasoningRaf()
            searchStatus.value = 'idle'
            closeStream()
            chatStore.updateMessage(lastMsg.id, {
              error: receivedContent
                ? '连接中断（中间内容已丢失），当前回答可能不完整，请重新加载会话历史或重新生成'
                : '连接中断（中间内容已丢失），未能获取完整回答，请重新加载会话历史',
              isLoading: false
            })
            return
          }

          if (data.type === 'content') {
            if (data.content) {
              receivedContent = true
              const updatedContent = (lastMsg.content || '') + data.content
              chatStore.updateMessage(lastMsg.id, { content: updatedContent, isLoading: false })
              messageListRef.value?.scrollToBottom()
            }
          } else if (data.type === 'end') {
            receivedEnd = true
            // 强制 flush 可能挂起的 reasoning 更新
            cancelReasoningRaf()
            if (data.reasoning && Array.isArray(data.reasoning)) {
              const finalReasoning = data.reasoning as ReasoningStep[]
              const current = lastMsg.reasoning || []
              chatStore.updateMessage(lastMsg.id, { reasoning: mergeReasoningSteps(current, finalReasoning) })
            }
            if (data.sources) {
              const mappedSources: MessageSource[] = data.sources.map((s: RawSourceMeta, idx: number) => ({
                source: s.source || s.document_id || s.filename || '',
                score: s.score || 0,
                document_name: s.filename,
                page: s.chunk_index,
                url: s.url,
                title: s.title || s.filename,
                source_type: s.source_type || (s.url ? 'web' : 'kb'),
                content: s.content,
                document_id: s.document_id,
                chunk_index: s.chunk_index,
                total_chunks: s.total_chunks,
                index: idx + 1
              }))
              chatStore.updateMessage(lastMsg.id, { sources: mappedSources })
            }
            // 确保 isLoading 被设置为 false，避免消息一直处于加载状态
            chatStore.updateMessage(lastMsg.id, { isLoading: false })
            // 用户选了模型、但该模型在生成时失败、由 fallback 接手：把这件事挂到
            // 这条消息上。不提示的话，用户会以为自己在用 A，实际是 B 答的。
            if (data.model_fallback === true) {
              chatStore.updateMessage(lastMsg.id, {
                modelFallback: {
                  answeredBy: typeof data.model_name === 'string' ? data.model_name : undefined
                }
              })
            }
            // 后端 message_id 同步替换前端临时 id：前端先用临时 id 占位渲染，
            // 流结束后用后端正式 ID 替换，确保后续反馈/关联操作能定位到真实消息。
            if (data.message_id && lastMsg.id !== data.message_id) {
              const oldId = lastMsg.id
              const index = chatStore.messages.findIndex(m => m.id === oldId)
              if (index !== -1 && chatStore.messages[index]) {
                chatStore.messages[index].id = data.message_id
              }
              // B2-3：同步更新定位用 id，否则 end 之后补发的 content（事实校验警告）
              // 事件会因 assistantMsgId 指向已替换的临时 id 而找不到消息被丢弃。
              assistantMsgId = data.message_id
            }
            // 新会话创建：首条消息触发后端创建新会话，写入当前会话并 replace 路由 query。
            // 直接赋值，避免 setCurrentSession 清空已渲染的流式消息；
            // 标题先用问题截断占位，后台生成完成后由 title 事件更新。
            if (data.session_id && !chatStore.currentSession) {
              chatStore.currentSession = {
                id: data.session_id,
                title: question.slice(0, 50),
                created_at: new Date().toISOString(),
                updated_at: new Date().toISOString()
              }
              router.replace({ path: '/', query: { session: data.session_id } })
            }
            // 刷新会话列表，确保新会话或更新后的会话出现在左侧列表
            queryClient.invalidateQueries({ queryKey: ['sessions'] })
            queryClient.refetchQueries({ queryKey: ['sessions'] })
            searchStatus.value = 'idle'
            // 注意：此处不调用 closeStream()——后端 end 后还会补发 title 事件再关流，
            // 提前 abort 会丢失标题更新
          } else if (data.type === 'error') {
            cancelReasoningRaf()
            searchStatus.value = 'idle'
            closeStream()
            chatStore.updateMessage(lastMsg.id, { error: `服务端错误: ${data.error}`, isLoading: false })
          }
        } catch {
          cancelReasoningRaf()
          searchStatus.value = 'idle'
          closeStream()
          if (!receivedContent) {
            const lastMsg = chatStore.messages[chatStore.messages.length - 1]
            if (lastMsg) {
              chatStore.updateMessage(lastMsg.id, { error: '服务端响应解析失败', isLoading: false })
            }
          }
        }
      }

      const response = await fetch('/api/chat/stream', {
        method: 'POST',
        headers: requestHeaders,
        body: JSON.stringify(requestBody),
        signal: controller.signal
      })

      if (!response.ok) {
        closeStream()
        searchStatus.value = 'idle'
        let detail = ''
        try {
          const err = await response.json()
          detail = typeof err?.detail === 'string' ? `: ${err.detail}` : ''
        } catch {
          // 非 JSON 错误体，忽略
        }
        chatStore.updateMessage(assistantMsgId, {
          error: `请求失败 (${response.status})${detail}`,
          isLoading: false
        })
        return
      }

      if (!response.body) {
        closeStream()
        searchStatus.value = 'idle'
        chatStore.updateMessage(assistantMsgId, { error: '服务端不支持流式响应', isLoading: false })
        return
      }

      // 逐块读取 SSE 流：按空行（\n\n）切分事件，提取 "data: " 行
      // 逐块读取 SSE 流：按空行（\n\n）切分事件，取 id: 记录游标、data: 分发。
      // 抽成函数是因为「续传」要走同一套解析（processEvent 在同一作用域内）。
      const pump = async (body: ReadableStream<Uint8Array>): Promise<void> => {
        const reader = body.getReader()
        const decoder = new TextDecoder()
        let buffer = ''

        while (!streamEnded) {
          const { done, value } = await reader.read()
          if (done) break
          buffer += decoder.decode(value, { stream: true })

          const events = buffer.split('\n\n')
          buffer = events.pop() || ''

          for (const event of events) {
            if (streamEnded) break
            const lines = event.split('\n')
            // id: 是续传游标——丢了它重连只能从头重放，已收到的内容会重复渲染
            const idLine = lines.find(line => line.startsWith('id:'))
            if (idLine) {
              const seq = Number(idLine.slice(3).trim())
              if (Number.isFinite(seq) && seq > lastEventSeq) lastEventSeq = seq
            }
            const dataLine = lines.find(line => line.startsWith('data:'))
            if (!dataLine) continue
            processEvent(dataLine.slice(5).trim())
          }
        }
      }

      let resumeOutcome: 'resumed' | 'expired' | 'gap' | 'failed' | 'aborted' | null = null
      let streamReadError: unknown = null
      try {
        try {
          await pump(response.body)
        } catch (error) {
          // reader.read() 抛网络异常时，此前直接跳到外层 catch 变成「发送失败」，
          // 根本没机会凭 run_id 续传。这里先接住，交给下面统一的续传分支。
          if (isAbortError(error) || stopRequested || streamEnded) throw error
          streamReadError = error
        }

        // 服务端没发 end 就断了（含读流抛网络异常）= 静默中断。只要服务端生成
        // 仍在跑（有 run_id）就先续上；续传后再次半截结束也继续重挂（最多 2 轮回），
        // 仍无 end 则下方按「不完整」提示，绝不把半截片段当完整答案。
        if (!streamEnded && !receivedEnd && !stopRequested) {
          if (activeRunId) {
            for (let round = 0; round < 2 && !streamEnded && !receivedEnd && !stopRequested && activeRunId; round++) {
              resumeOutcome = await resumeActiveRun(pump, controller)
              if (resumeOutcome !== 'resumed') break
            }
          } else if (streamReadError) {
            throw streamReadError
          }
        }
      } finally {
        // 释放底层连接（服务端正常结束或中途退出均安全）
        controller.abort()
        if (activeStreamController === controller) {
          activeStreamController = null
          activeAssistantMessageId = null
          invocationController = null
        }
      }

      // 用户主动停止：保留已生成内容，标记 stopped，不走“连接断开”错误分支
      if (stopRequested) {
        cancelReasoningRaf()
        if (activeAssistantMessageId) {
          chatStore.updateMessage(activeAssistantMessageId, { isLoading: false, stopped: true })
        }
        searchStatus.value = 'idle'
        return
      }

      // 续传失败：按结局给出明确原因（过期/缺口/网络），不能与普通网络失败混成
      // 一句「连接断开」。已有部分内容时保留展示并明确告知「可能不完整」，
      // 避免用户把半截答案当成完整结果；没有内容时也提示可重新生成。
      if (
        !receivedEnd &&
        (resumeOutcome === 'expired' || resumeOutcome === 'gap' || resumeOutcome === 'failed')
      ) {
        cancelReasoningRaf()
        searchStatus.value = 'idle'
        const reason =
          resumeOutcome === 'gap'
            ? '中间内容已丢失'
            : resumeOutcome === 'expired'
              ? '续传会话已过期'
              : '网络仍未恢复'
        const target = chatStore.messages.find(m => m.id === assistantMsgId)
        if (target) {
          chatStore.updateMessage(target.id, {
            error: receivedContent
              ? `连接中断（${reason}），当前回答可能不完整，请重新生成`
              : `连接中断（${reason}），未能获取回答，请重新生成`,
            isLoading: false
          })
        }
        return
      }

      // 流结束但未收到 end/明确终态：无内容给旧提示；已有半截内容也必须标不完整
      if (!streamEnded && !receivedEnd && !stopRequested) {
        cancelReasoningRaf()
        searchStatus.value = 'idle'
        // finally 已清理 activeAssistantMessageId，这里用本次闭包持有的消息 id 定位
        const target =
          chatStore.messages.find(m => m.id === assistantMsgId) ||
          chatStore.messages[chatStore.messages.length - 1]
        if (target) {
          chatStore.updateMessage(target.id, {
            error: receivedContent
              ? '连接中断（未收到完整结束标记），当前回答可能不完整，请重新生成'
              : '连接断开，无法获取响应',
            isLoading: false
          })
        }
      }
    } catch (error) {
      searchStatus.value = 'idle'
      // 主动停止 / 主动关闭（收到 error 事件、重新发送、切页）都会触发
      // AbortError；它不是网络故障，也不能覆盖已经渲染的错误卡片。
      if (stopRequested || streamEnded || isAbortError(error)) return
      const message = `发送失败: ${error instanceof Error ? error.message : '未知错误'}`
      const target = chatStore.messages.find(m => m.id === activeAssistantMessageId)
      if (target) {
        chatStore.updateMessage(target.id, { error: message, isLoading: false })
      } else {
        chatStore.addMessage({
          id: generateId(),
          role: 'assistant',
          content: '',
          error: message
        })
      }
    } finally {
      // 仅当本次流仍是活动流（或被新流接管前的网络异常）时才结束生成态；
      // 已被新消息取代的旧流不能把新流的 typing 置为 false。
      if (invocationController === null || activeStreamController === invocationController) {
        chatStore.setTyping(false)
        // 本次流已收尾：清掉运行句柄，避免下次「停止」误打到上一轮已结束的运行
        activeRunId = null
        lastEventSeq = 0
      }
    }
  }

  /** 停止当前流式生成（UX-1）：保留已输出内容并结束加载态。 */
  function stopGeneration(): void {
    if (!activeStreamController) return
    stopRequested = true
    searchStatus.value = 'idle'
    chatStore.setTyping(false)
    if (activeAssistantMessageId) {
      chatStore.updateMessage(activeAssistantMessageId, { isLoading: false, stopped: true })
    }
    // 先停服务端：生成已与连接解耦，只 abort 本地连接的话服务端会继续生成
    // （白烧一次 LLM，用户回到会话还能看到回答继续变长）。失败不阻塞本地停止。
    const runId = activeRunId
    if (runId) {
      void stopChatRun(runId).catch(() => {
        /* 网络不通时仅本地 abort 兜底，服务端会因空闲超时回收 */
      })
    }
    activeRunId = null
    activeStreamController.abort()
  }

  /** 点击快捷问题时填入输入框并发送。 */
  function sendQuickQuestion(question: string): void {
    questionInput.value = question
    sendMessage()
  }

  /** 重新生成最后一条回答：取最后一条用户问题重发。 */
  function regenerateLast(): void {
    if (chatStore.isTyping) return
    const hasLoadingMessage = chatStore.messages.some(m => m.role === 'assistant' && m.isLoading)
    if (hasLoadingMessage) return
    const lastUser = [...chatStore.messages].reverse().find(m => m.role === 'user')
    if (lastUser) void sendMessage(lastUser.content)
  }

  /** 回执高危工具审批（AM-2）；接口失败按过期处理，避免卡片一直挂起。 */
  async function resolveApproval(messageId: string, approved: boolean): Promise<void> {
    const message = chatStore.messages.find(m => m.id === messageId)
    const approval = message?.approval
    if (!approval || approval.status !== 'pending') return
    try {
      await resolveChatApproval(approval.id, approved)
      chatStore.updateMessage(messageId, {
        approval: { ...approval, status: approved ? 'approved' : 'rejected' }
      })
    } catch {
      chatStore.updateMessage(messageId, {
        approval: { ...approval, status: 'expired' }
      })
    }
  }

  onBeforeUnmount(() => {
    // D4：组件卸载时中止仍在进行的 SSE 流，避免后台继续写入已销毁的响应式消息
    activeStreamController?.abort()
    activeStreamController = null
    activeAssistantMessageId = null
    chatStore.setTyping(false)
    cancelReasoningRaf()
  })

  return {
    sendMessage,
    sendQuickQuestion,
    regenerateLast,
    resolveApproval,
    stopGeneration
  }
}
