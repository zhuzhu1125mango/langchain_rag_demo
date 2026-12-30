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

  it('#154 environment 对象：解析 app_env/隔离说明/服务端时间，非生产放行', () => {
    const info = normalizeCreationEnvironment({
      environment: {
        app_env: 'test',
        is_production: false,
        in_docker: true,
        database_driver: 'postgresql+asyncpg',
        database_isolation: 'server_managed',
        isolation_notice: '数据库隔离状态由服务端部署配置决定；前端不得自行声称数据库已隔离。',
        server_time: '2026-12-30T10:00:00Z'
      }
    })
    expect(info.environment).toBe('test')
    expect(info.isProduction).toBe(false)
    expect(info.databaseIsolation).toBe('server_managed')
    expect(info.isolationNotice).toContain('服务端部署配置')
    expect(info.serverTime).toBe('2026-12-30T10:00:00Z')
    expect(isRealCreationApproved(info)).toBe(true)
  })

  it('#154 is_production=true 即使 app_env=test 也按生产禁用；显式开关仍可核准', () => {
    const prod = normalizeCreationEnvironment({
      environment: { app_env: 'test', is_production: true, isolation_notice: 'x' }
    })
    expect(prod.environment).toBe('production')
    expect(prod.isProduction).toBe(true)
    expect(isRealCreationApproved(prod)).toBe(false)

    const explicitlyApproved = normalizeCreationEnvironment({
      environment: { app_env: 'production', is_production: true },
      real_creation_enabled: true
    })
    expect(isRealCreationApproved(explicitlyApproved)).toBe(true)
  })

  it('#154 旧版字符串 environment 与缺失 notice 仍兼容', () => {
    const legacy = normalizeCreationEnvironment({ environment: 'dev' })
    expect(legacy.environment).toBe('development')
    expect(legacy.isolationNotice).toBeNull()
    expect(legacy.databaseIsolation).toBeNull()
  })
})
