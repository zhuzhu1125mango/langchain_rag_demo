/**
 * A1b（review-ea42911）：M3-04b 适配器 v3 版本化严格观测契约（m3-04b-strict-observation-contract-v3）输出导入 VIS-7C 的回归。
 * 夹具 m3-04b-comparison-v3-strict.json 由 a1b 适配器 build_comparison_report 直接生成（2 题 × 3 轮 × 2 臂脱敏合成题）。
 */
import { describe, expect, it } from 'vitest'
import { buildComparisonReport, type ComparisonReportView } from '@/utils/comparisonReport'
import cases from './fixtures/m3-04b-comparison-v3-strict.json'

function mustView(input: unknown): ComparisonReportView {
  const { view, error } = buildComparisonReport(input)
  expect(error).toBe('')
  expect(view).not.toBeNull()
  return view as ComparisonReportView
}

describe('M3-04b 适配器 v3 严格观测契约的 VIS-7C 导入', () => {
  it('干净 strict 报告：contract_version/view_mode 可读，允许真实归因、固定项已验证、计划分母 6', () => {
    const clean = cases.clean as Record<string, unknown>
    expect(clean.contract_version).toBe('m3-04b-strict-observation-contract-v3')
    expect(clean.view_mode).toBe('strict')
    expect((clean.conversion_metadata as Record<string, unknown>).is_clean_real).toBe(true)
    const v = mustView(cases.clean)
    expect(v.realExperimentAttributionAllowed).toBe(true)
    expect(v.causalAttributionAllowed).toBe(true)
    expect(v.fixedVerified).toBe(true)
    expect(v.counts.planned).toBe(6)
    expect(v.counts.baselineExecuted).toBe(6)
    expect(v.counts.variantExecuted).toBe(6)
    expect(v.sourceKind).toBe('real')
    expect(v.variableName).toBe('top_k')
    expect(v.variableBaseline).toBe('3')
    expect(v.variableVariant).toBe('6')
    expect(v.causalStatusLabel).toContain('支持归因')
  })

  it('整批缺失生效模板哈希（严格契约证据不足）：允许查看且结果仍可比，但拒绝真实归因', () => {
    const raw = cases.missing_eff_hash_batch as Record<string, unknown>
    expect((raw.conversion_metadata as Record<string, unknown>).is_clean_real).toBe(false)
    expect(Array.isArray(raw.incomparable_reason)).toBe(true)
    expect((raw.incomparable_reason as string[]).join('')).toContain('严格契约证据不足')
    const v = mustView(cases.missing_eff_hash_batch)
    expect(v.realExperimentAttributionAllowed).toBe(false)
    expect(v.causalAttributionAllowed).toBe(false)
    expect(v.resultsComparable).toBe(true)
    expect(v.counts.planned).toBe(6)
    expect(v.causalStatusLabel).toContain('拒绝因果归因')
    expect(v.reasons.join('')).toContain('严格契约证据不足')
  })

  it('运行模型 ID 无法经冻结注册表映射（冲突报告）：前端纵深防御同样拒绝真实归因', () => {
    const raw = cases.unmapped_model as Record<string, unknown>
    expect((raw.model_registry_verification as Record<string, unknown>).status).toBe('unmapped')
    expect((raw.attribution_conflicts as string[]).join('')).toContain('不在冻结注册表 models 中')
    const v = mustView(cases.unmapped_model)
    expect(v.realExperimentAttributionAllowed).toBe(false)
    expect(v.causalAttributionAllowed).toBe(false)
    expect(v.attributionBlockers.length).toBeGreaterThan(0)
  })

  it('历史查看模式（旧 A3 兼容）：is_clean_real=false 且前端拒绝真实归因', () => {
    const raw = cases.history_view as Record<string, unknown>
    expect(raw.contract_version).toBe('m3-04b-history-view-v2')
    expect(raw.view_mode).toBe('historical_view')
    expect((raw.conversion_metadata as Record<string, unknown>).is_clean_real).toBe(false)
    const v = mustView(cases.history_view)
    expect(v.realExperimentAttributionAllowed).toBe(false)
    expect(v.causalAttributionAllowed).toBe(false)
    expect(v.resultsComparable).toBe(true)
    expect(v.counts.planned).toBe(6)
    expect(v.reasons.join('')).toContain('历史查看模式')
  })
})