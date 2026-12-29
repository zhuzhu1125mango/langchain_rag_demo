/**
 * A1（review-bcb6e37）：M3-04b 适配器 v2 输出导入 VIS-7C 的真实契约测试。
 * 夹具由 backend/scripts/convert_m3_04b_to_comparison.py 直接生成（脱敏合成题，不含私人数据）。
 */
import { describe, expect, it } from 'vitest'
import { buildComparisonReport, type ComparisonReportView } from '@/utils/comparisonReport'
import cases from './fixtures/m3-04b-comparison-v2.json'

function mustView(input: unknown): ComparisonReportView {
  const { view, error } = buildComparisonReport(input)
  expect(error).toBe('')
  expect(view).not.toBeNull()
  return view as ComparisonReportView
}

describe('M3-04b 适配器 v2 严格绑定后的 VIS-7C 导入', () => {
  it('干净对照：允许真实归因、固定项已验证、计划 6、单变量 top_k 3→6', () => {
    const v = mustView(cases.clean)
    expect(v.realExperimentAttributionAllowed).toBe(true)
    expect(v.fixedVerified).toBe(true)
    expect(v.counts.planned).toBe(6)
    expect(v.counts.baselineExecuted).toBe(6)
    expect(v.counts.variantExecuted).toBe(6)
    expect(v.sourceKind).toBe('real')
    expect(v.variableName).toBe('top_k')
    expect(v.variableBaseline).toBe('3')
    expect(v.variableVariant).toBe('6')
  })

  it('synthetic 来源混入：导入仅供诊断但拒绝真实归因且固定项未验证', () => {
    const v = mustView(cases.synthetic_source)
    expect(v.realExperimentAttributionAllowed).toBe(false)
    expect(v.fixedVerified).toBe(false)
    expect(v.sourceKind).not.toBe('real')
  })

  it('缺第 3 轮：保留原计划分母 6（不缩成 4），拒绝真实归因', () => {
    const v = mustView(cases.missing_round_3)
    expect(v.realExperimentAttributionAllowed).toBe(false)
    expect(v.counts.planned).toBe(6)
    expect(v.resultsComparable).toBe(false)
  })

  it('Trace 观测到两臂模型不同：拒绝归因', () => {
    const v = mustView(cases.observed_model_mismatch)
    expect(v.realExperimentAttributionAllowed).toBe(false)
  })

  it('A1a 缺运行时观测：允许导入查看历史（view 非空、固定项仍可核验），但拒绝真实归因', () => {
    const mutated = JSON.parse(JSON.stringify(cases.clean)) as Record<string, unknown>
    mutated.incomparable_reason = ['缺运行时观测：1 个计划单元缺少 runtime_observed']
    const v = mustView(mutated)
    expect(v.realExperimentAttributionAllowed).toBe(false)
    expect(v.counts.planned).toBe(6)
  })

  it('前端纵深防御：任何复用/哈希/跨批次冲突写入冲突字段均拒绝归因', () => {
    const mutations: Array<[string, string[]]> = [
      ['attribution_conflicts', ['Trace ID 被复用']],
      ['round_conflicts', ['计划轮次缺失']],
      ['config_conflicts', ['model_registry_sha256 不一致']],
      ['fixed_conflicts', ['固定模型注册表不一致']]
    ]
    for (const [field, value] of mutations) {
      const mutated = JSON.parse(JSON.stringify(cases.clean)) as Record<string, unknown>
      mutated[field] = value
      const v = mustView(mutated)
      expect(v.realExperimentAttributionAllowed, field).toBe(false)
      if (field === 'fixed_conflicts') expect(v.fixedVerified).toBe(false)
    }
  })
})
