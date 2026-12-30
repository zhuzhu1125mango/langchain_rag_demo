import { beforeEach, describe, expect, it, vi } from 'vitest'

const apiMock = vi.hoisted(() => ({ get: vi.fn() }))
vi.mock('@/utils/axios', () => ({ api: apiMock }))

import {
  environmentLabel,
  getCreationEnvironment,
  isRealCreationApproved,
  normalizeCreationEnvironment
} from '../creationEnvironment'

describe('creationEnvironment 服务端环境标识与入口准入', () => {
  beforeEach(() => vi.clearAllMocks())

  it('缺失/未知字段时环境为 null，入口不放行，文案为中性表述', () => {
    const info = normalizeCreationEnvironment({ version: '1.0.0', features: [] })
    expect(info.environment).toBeNull()
    expect(info.realCreationEnabled).toBeNull()
    expect(isRealCreationApproved(info)).toBe(false)
    expect(environmentLabel(info)).toContain('当前账号与当前服务')

    const unknown = normalizeCreationEnvironment({ environment: 'mystery-env' })
    expect(unknown.environment).toBeNull()
    expect(isRealCreationApproved(unknown)).toBe(false)
  })

  it('识别常见环境字段与嵌套 deployment.environment', () => {
    expect(normalizeCreationEnvironment({ env: 'PROD' }).environment).toBe('production')
    expect(normalizeCreationEnvironment({ deployment: { environment: 'staging' } }).environment).toBe('staging')
    expect(normalizeCreationEnvironment({ runtime_environment: 'test' }).environment).toBe('test')
  })

  it('显式开关优先：production 下 real_creation_enabled=true 也放行；false 拒绝', () => {
    const approved = normalizeCreationEnvironment({ environment: 'production', real_creation_enabled: true })
    expect(isRealCreationApproved(approved)).toBe(true)

    const denied = normalizeCreationEnvironment({ environment: 'development', real_creation_enabled: false })
    expect(isRealCreationApproved(denied)).toBe(false)
  })

  it('明确非生产环境默认放行；production/staging 默认拒绝', () => {
    expect(isRealCreationApproved(normalizeCreationEnvironment({ environment: 'development' }))).toBe(true)
    expect(isRealCreationApproved(normalizeCreationEnvironment({ environment: 'local' }))).toBe(true)
    expect(isRealCreationApproved(normalizeCreationEnvironment({ environment: 'test' }))).toBe(true)
    expect(isRealCreationApproved(normalizeCreationEnvironment({ environment: 'production' }))).toBe(false)
    expect(isRealCreationApproved(normalizeCreationEnvironment({ environment: 'staging' }))).toBe(false)
    expect(isRealCreationApproved(null)).toBe(false)
  })

  it('getCreationEnvironment 请求 /config/info 并容错', async () => {
    apiMock.get.mockResolvedValue({ environment: 'test' })
    const info = await getCreationEnvironment()
    expect(apiMock.get).toHaveBeenCalledWith('/config/info', { signal: undefined })
    expect(info.environment).toBe('test')
  })

  it('环境文案映射中文', () => {
    expect(environmentLabel(normalizeCreationEnvironment({ environment: 'production' }))).toBe('生产环境')
    expect(environmentLabel(normalizeCreationEnvironment({ environment: 'development' }))).toBe('开发环境')
  })
})
