/**
 * 检查项与诊断阶段状态 → 中文文案、图标键与语义色值的唯一映射（VIS-4B）。
 *
 * 规则：
 * - 已知枚举按域映射（避免把检查项的 issue 与检索阶段的 done 混淆）；
 * - 未知枚举统一回落为「未识别」，同时原样保留 `code`（trim 后为空则用原始字符串或空串），不伪造含义；
 * - 仅返回数据，不依赖组件上下文，供 AppStatusBadge 与后续交接/追踪页复用。
 */

export type StatusDomain = 'check' | 'stage'

export type StatusBadgeVariant = 'neutral' | 'primary' | 'success' | 'warning' | 'danger' | 'info'

export type StatusIconKey =
  | 'check-circle'
  | 'x-circle'
  | 'alert-triangle'
  | 'help-circle'
  | 'minus-circle'
  | 'ban'
  | 'clock'

export interface StatusMeta {
  /** 中文展示文案；未知枚举为「未识别」。 */
  label: string
  /** 映射到 AppBadge 的语义色。 */
  variant: StatusBadgeVariant
  /** 语义图标键（非颜色单一信号）。 */
  icon: StatusIconKey
  /** 原始状态码（原样保留，用于详情/tooltip/测试核对）。 */
  code: string
  /** 是否为未识别的枚举。 */
  unknown: boolean
}

type StatusTemplate = Omit<StatusMeta, 'code' | 'unknown'>

// 用 Map 而非普通对象，防止 constructor / __proto__ / toString 等继承属性被误判为已配置枚举。
const CHECK_STATUS = new Map<string, StatusTemplate>([
  ['ok', { label: '已核实', variant: 'success', icon: 'check-circle' }],
  // 配置分歧按方案 §3 属「警示」（感叹号+琥珀色），与执行失败（红叉）区分
  ['issue', { label: '存在分歧', variant: 'warning', icon: 'alert-triangle' }],
  // 证据不足/未核实统一走 unknown（问号），由调用方补充缺失原因
  ['unknown', { label: '未知', variant: 'warning', icon: 'help-circle' }],
  ['skipped', { label: '已跳过', variant: 'neutral', icon: 'minus-circle' }],
])

const STAGE_STATUS = new Map<string, StatusTemplate>([
  ['done', { label: '已完成', variant: 'success', icon: 'check-circle' }],
  ['skipped', { label: '已跳过', variant: 'neutral', icon: 'minus-circle' }],
  // 执行错误统一 danger + 叉号；已召回不等于回答正确
  ['error', { label: '执行失败', variant: 'danger', icon: 'x-circle' }],
  ['fallback', { label: '已回退', variant: 'warning', icon: 'alert-triangle' }],
  ['suppressed', { label: '已拦截', variant: 'warning', icon: 'ban' }],
  ['pending', { label: '待执行', variant: 'info', icon: 'clock' }],
  ['running', { label: '执行中', variant: 'primary', icon: 'clock' }],
  ['empty', { label: '无结果', variant: 'neutral', icon: 'minus-circle' }],
  ['denied', { label: '无权限', variant: 'danger', icon: 'ban' }],
  ['incomplete', { label: '未完成', variant: 'warning', icon: 'alert-triangle' }],
])

const MAPS = new Map<StatusDomain, ReadonlyMap<string, StatusTemplate>>([
  ['check', CHECK_STATUS],
  ['stage', STAGE_STATUS],
])

export function presentStatus(value: unknown, domain: StatusDomain = 'stage'): StatusMeta {
  const raw = value === null || value === undefined ? '' : String(value)
  const key = raw.trim().toLowerCase()
  // Object/Map 仅按自身显式注册的键匹配；domain 非法（含原型属性名）时同样回落未知
  const template = MAPS.get(domain)?.get(key)
  if (template) {
    return { ...template, code: raw, unknown: false }
  }
  return {
    label: '未识别',
    variant: 'neutral',
    icon: 'help-circle',
    code: raw,
    unknown: true,
  }
}
