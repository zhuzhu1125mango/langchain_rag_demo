import { beforeEach, describe, expect, it, vi } from 'vitest'

/**
 * 模型发现 → 确认注册 composable 测试。
 *
 * 覆盖：启动静默检查（有未注册 → 弹窗；无 → 不打扰；403/网络错误 → 静默忽略）、
 * 手动检查（无未注册 / 部分 Provider 失败 → toast 反馈）、确认注册（只提交勾选项、
 * 幂等跳过提示、失败走统一错误处理）。
 */

const { fetchMock, mutateAsyncMock, toastMock, handleMutationErrorMock } = vi.hoisted(() => ({
  fetchMock: vi.fn(),
  mutateAsyncMock: vi.fn(),
  toastMock: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
  handleMutationErrorMock: vi.fn()
}))

vi.mock('@/queries/adminModels', () => ({
  fetchModelDiscoveries: fetchMock,
  useRegisterDiscoveredModels: () => ({ mutateAsync: mutateAsyncMock })
}))

vi.mock('@/composables/useToast', () => ({
  useToast: () => toastMock,
  handleMutationError: handleMutationErrorMock
}))

import { useModelDiscovery } from '@/composables/useModelDiscovery'

const state = useModelDiscovery()

const REPORT = {
  providers: [
    {
      provider_id: 'p1',
      provider_name: 'lm-studio',
      provider_type: 'openai_compatible',
      ok: true,
      models: ['qwen3.5-4b', 'qwen3.5-9b'],
      unregistered: ['qwen3.5-9b'],
      error: null
    }
  ],
  unregistered: [{ provider_id: 'p1', provider_name: 'lm-studio', model_name: 'qwen3.5-9b' }]
}

beforeEach(() => {
  vi.clearAllMocks()
  // 模块级单例状态：每个用例前复位
  state.visible.value = false
  state.items.value = []
  state.providers.value = []
})

describe('check：发现未注册模型', () => {
  it('存在未注册模型时打开弹窗，并默认全部勾选', async () => {
    fetchMock.mockResolvedValueOnce(REPORT)

    await state.check(true)

    expect(state.visible.value).toBe(true)
    expect(state.items.value).toEqual([
      { provider_id: 'p1', provider_name: 'lm-studio', model_name: 'qwen3.5-9b', selected: true }
    ])
    expect(toastMock.success).not.toHaveBeenCalled()
  })

  it('静默检查发现没有未注册模型时保持安静（不弹窗、不 toast）', async () => {
    fetchMock.mockResolvedValueOnce({ providers: [{ ...REPORT.providers[0], unregistered: [] }], unregistered: [] })

    await state.check(true)

    expect(state.visible.value).toBe(false)
    expect(toastMock.success).not.toHaveBeenCalled()
    expect(toastMock.warning).not.toHaveBeenCalled()
  })

  it('手动检查且无未注册模型时给出「已是最新」提示', async () => {
    fetchMock.mockResolvedValueOnce({ providers: [{ ...REPORT.providers[0], unregistered: [] }], unregistered: [] })

    await state.check(false)

    expect(state.visible.value).toBe(false)
    expect(toastMock.success).toHaveBeenCalledWith('模型已是最新', expect.any(String))
  })

  it('手动检查且有 Provider 探测失败时给出警告', async () => {
    fetchMock.mockResolvedValueOnce({
      providers: [{ ...REPORT.providers[0], ok: false, models: [], unregistered: [], error: 'connect refused' }],
      unregistered: []
    })

    await state.check(false)

    expect(toastMock.warning).toHaveBeenCalledWith('未发现未注册模型', expect.stringContaining('lm-studio'))
  })

  it('启动静默检查遇到 403 时忽略，不弹窗不报错', async () => {
    fetchMock.mockRejectedValueOnce({ response: { status: 403 } })

    await expect(state.check(true)).resolves.toBeUndefined()

    expect(state.visible.value).toBe(false)
    expect(toastMock.error).not.toHaveBeenCalled()
    expect(handleMutationErrorMock).not.toHaveBeenCalled()
  })

  it('手动检查遇到 403 时提示需要管理员权限', async () => {
    fetchMock.mockRejectedValueOnce({ response: { status: 403 } })

    await state.check(false)

    expect(toastMock.error).toHaveBeenCalledWith('需要管理员权限', expect.any(String))
  })

  it('手动检查遇到其它错误时走统一错误处理', async () => {
    const err = new Error('boom')
    fetchMock.mockRejectedValueOnce(err)

    await state.check(false)

    expect(handleMutationErrorMock).toHaveBeenCalledWith(err, '模型发现失败')
  })
})

describe('confirmRegister：确认注册', () => {
  it('只提交勾选的模型，成功后关闭弹窗并提示新增/跳过数量', async () => {
    fetchMock.mockResolvedValueOnce({
      providers: REPORT.providers,
      unregistered: [
        { provider_id: 'p1', provider_name: 'lm-studio', model_name: 'qwen3.5-9b' },
        { provider_id: 'p1', provider_name: 'lm-studio', model_name: 'qwen3.5-4b' }
      ]
    })
    await state.check(true)
    state.items.value[1].selected = false
    mutateAsyncMock.mockResolvedValueOnce({ created: [], created_count: 1, skipped: [] })

    await state.confirmRegister()

    expect(mutateAsyncMock).toHaveBeenCalledWith([{ provider_id: 'p1', model_name: 'qwen3.5-9b' }])
    expect(state.visible.value).toBe(false)
    expect(toastMock.success).toHaveBeenCalledWith('模型已注册', expect.stringContaining('新增 1 个模型'))
  })

  it('没有任何勾选时不发请求', async () => {
    fetchMock.mockResolvedValueOnce(REPORT)
    await state.check(true)
    state.items.value[0].selected = false

    await state.confirmRegister()

    expect(mutateAsyncMock).not.toHaveBeenCalled()
    expect(state.visible.value).toBe(true)
  })

  it('注册失败时保留弹窗并走统一错误处理', async () => {
    fetchMock.mockResolvedValueOnce(REPORT)
    await state.check(true)
    const err = new Error('conflict')
    mutateAsyncMock.mockRejectedValueOnce(err)

    await state.confirmRegister()

    expect(state.visible.value).toBe(true)
    expect(handleMutationErrorMock).toHaveBeenCalledWith(err, '注册模型失败')
  })
})
