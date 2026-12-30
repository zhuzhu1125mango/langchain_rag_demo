import { api } from '@/utils/axios'

/**
 * R4 环境标识与真实创作测试入口准入。
 *
 * 安全约束：
 * - 环境标识只能来自受信任服务端配置（GET /config/info），前端不得自行断言
 *   “数据库已隔离 / 私人实例隔离”；
 * - 服务端缺失或字段未知时 environment=null，UI 显示中性文案“当前账号与当前服务”；
 * - ?mode=real 属于测试/真实接口入口，仅在服务端显式核准（real_creation_enabled=true）
 *   或环境为明确的非生产环境（development/test/local）时放行；
 *   production/staging/unknown/请求失败一律禁用入口。
 */

export interface CreationEnvironmentInfo {
  /** 规范化后的环境名；无法识别时为 null。 */
  environment: string | null
  /** 服务端显式核准真实创作入口；缺失为 null（未知）。 */
  realCreationEnabled: boolean | null
  /** 原始响应，仅用于详情折叠展示，不直接渲染内部字段。 */
  raw: Record<string, unknown>
}

const ENVIRONMENT_ALIASES: Record<string, string> = {
  development: 'development',
  dev: 'development',
  test: 'test',
  testing: 'test',
  local: 'local',
  production: 'production',
  prod: 'production',
  staging: 'staging',
  stage: 'staging',
  preview: 'preview'
}

const KNOWN_ENVIRONMENTS = new Set(Object.keys(ENVIRONMENT_ALIASES))

/** 明确的非生产环境：即使没有显式开关也允许测试入口（仍不展示隔离断言）。 */
const APPROVED_NON_PRODUCTION = new Set(['development', 'dev', 'test', 'testing', 'local'])

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

function pickString(source: Record<string, unknown>, keys: string[]): string | null {
  for (const key of keys) {
    const value = source[key]
    if (typeof value === 'string' && value.trim()) return value.trim().toLowerCase()
  }
  return null
}

function pickBoolean(source: Record<string, unknown>, keys: string[]): boolean | null {
  for (const key of keys) {
    const value = source[key]
    if (typeof value === 'boolean') return value
    if (value === 'true') return true
    if (value === 'false') return false
  }
  return null
}

/** 从 /config/info 响应中容错提取环境与准入开关，兼容嵌套与旧后端缺字段。 */
export function normalizeCreationEnvironment(raw: unknown): CreationEnvironmentInfo {
  const root = asRecord(raw) ?? {}
  const nestedCandidates = [
    root,
    asRecord(root.deployment),
    asRecord(root.server),
    asRecord(root.environment_info),
    asRecord(root.creation)
  ].filter((x): x is Record<string, unknown> => x !== null)

  let environment: string | null = null
  let realCreationEnabled: boolean | null = null
  for (const candidate of nestedCandidates) {
    if (!environment) {
      const picked = pickString(candidate, [
        'environment',
        'env',
        'deploy_environment',
        'deployment_environment',
        'runtime_environment',
        'app_environment',
        'name'
      ])
      if (picked && KNOWN_ENVIRONMENTS.has(picked)) {
        environment = ENVIRONMENT_ALIASES[picked] ?? picked
      }
    }
    if (realCreationEnabled === null) {
      const flag = pickBoolean(candidate, [
        'real_creation_enabled',
        'creation_real_enabled',
        'real_mode_enabled',
        'allow_real_creation',
        'real_creation_allowed'
      ])
      if (flag !== null) realCreationEnabled = flag
    }
  }

  return { environment, realCreationEnabled, raw: root }
}

export async function getCreationEnvironment(signal?: AbortSignal): Promise<CreationEnvironmentInfo> {
  const data = await api.get<unknown>('/config/info', { signal })
  return normalizeCreationEnvironment(data)
}

/** 入口是否核准：显式开关优先；否则仅放行明确的非生产环境。 */
export function isRealCreationApproved(info: CreationEnvironmentInfo | null): boolean {
  if (!info) return false
  if (info.realCreationEnabled === true) return true
  if (info.realCreationEnabled === false) return false
  return info.environment !== null && APPROVED_NON_PRODUCTION.has(info.environment)
}

/** 面向普通视图的环境文案；未知时使用中性表述，不做隔离断言。 */
export function environmentLabel(info: CreationEnvironmentInfo | null): string {
  if (!info || !info.environment) return '当前账号与当前服务（服务端未提供可识别环境信息）'
  const labels: Record<string, string> = {
    development: '开发环境',
    dev: '开发环境',
    test: '测试环境',
    testing: '测试环境',
    local: '本地环境',
    staging: '预发环境',
    stage: '预发环境',
    preview: '预览环境',
    production: '生产环境',
    prod: '生产环境'
  }
  return labels[info.environment] ?? '当前账号与当前服务'
}
