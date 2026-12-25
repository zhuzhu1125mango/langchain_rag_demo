/**
 * queries/projectQa.ts 单元测试（M2-04）。
 * 覆盖：模型目录/创建会话/提问请求路径与载荷透传、错误详情解析各分支。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/utils/axios', () => ({
  api: { get: vi.fn(), post: vi.fn() },
}))

import { api } from '@/utils/axios'
import {
  askProjectQaQuestion,
  createProjectQaConversation,
  fetchProjectQaModels,
  parseProjectQaError,
} from '@/queries/projectQa'

const mockedGet = vi.mocked(api.get)
const mockedPost = vi.mocked(api.post)

beforeEach(() => {
  mockedGet.mockReset()
  mockedPost.mockReset()
})

describe('projectQa API 封装', () => {
  it('读取本地模型目录', async () => {
    const payload = {
      available: true,
      reason: null,
      default_model_id: 'local-chat',
      models: [{ id: 'local-chat', display_name: '本地', local: true, is_default: true }],
      policy: { local_only: true, external_fallback_allowed: false },
    }
    mockedGet.mockResolvedValue(payload)
    await expect(fetchProjectQaModels()).resolves.toEqual(payload)
    expect(mockedGet).toHaveBeenCalledWith('/project-assistant/models')
  })

  it('创建会话与追问使用正确路径和载荷', async () => {
    mockedPost.mockResolvedValueOnce({ conversation_id: 'conv-1' })
    const createPayload = {
      project_id: 'proj',
      snapshot_id: 'snap',
      report_id: 'run',
      model_id: 'local-chat',
      evidence: [{ id: 'E1', kind: 'config', locator: 'a#L1', value: 5 }],
    }
    await expect(createProjectQaConversation(createPayload)).resolves.toEqual({
      conversation_id: 'conv-1',
    })
    expect(mockedPost).toHaveBeenCalledWith('/project-assistant/conversations', createPayload)

    mockedPost.mockResolvedValueOnce({ turn_id: 't1', status: 'ok' })
    await expect(
      askProjectQaQuestion('conv/1', { question: '问？', evidence_ids: ['E1'] })
    ).resolves.toEqual({ turn_id: 't1', status: 'ok' })
    expect(mockedPost).toHaveBeenLastCalledWith(
      '/project-assistant/conversations/conv%2F1/turns',
      { question: '问？', evidence_ids: ['E1'] }
    )
  })
})

describe('parseProjectQaError', () => {
  it('解析 FastAPI detail 对象与 trace_id', () => {
    const parsed = parseProjectQaError({
      response: {
        status: 503,
        data: {
          detail: {
            code: 'model_invocation_failed',
            message: '本地模型暂时不可用',
            trace_id: 'trace-9',
          },
        },
      },
    })
    expect(parsed).toEqual({
      code: 'model_invocation_failed',
      message: '本地模型暂时不可用',
      traceId: 'trace-9',
    })
  })

  it('detail 对象缺 message 时给默认文案，缺字段按 request_failed', () => {
    expect(parseProjectQaError({ response: { data: { detail: {} } } })).toEqual({
      code: 'request_failed',
      message: '项目追问请求失败',
      traceId: undefined,
    })
    expect(parseProjectQaError({ response: { status: 403, data: { detail: '禁止' } } })).toEqual({
      code: 'request_failed',
      message: '禁止',
    })
  })

  it('仅状态码、普通 Error 与未知值分别兜底', () => {
    expect(parseProjectQaError({ response: { status: 502, data: {} } })).toEqual({
      code: 'request_failed',
      message: '请求失败（HTTP 502）',
    })
    expect(parseProjectQaError(new Error('Network Error'))).toEqual({
      code: 'network_error',
      message: 'Network Error',
    })
    expect(parseProjectQaError(null)).toEqual({
      code: 'network_error',
      message: '无法连接项目追问服务',
    })
    expect(parseProjectQaError({ response: { data: { detail: '   ' } } }).message).toBe(
      '无法连接项目追问服务'
    )
  })
})
