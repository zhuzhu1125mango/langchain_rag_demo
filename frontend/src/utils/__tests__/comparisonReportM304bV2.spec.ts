/**
 * A1（review-bcb6e37）：M3-04b 适配器 v2 输出导入 VIS-7C 的真实契约测试。
 * 夹具由 backend/scripts/convert_m3_04b_to_comparison.py 直接生成（脱敏合成题，不含私人数据）。
 */
import { describe, expect, it } from 'vitest'
import { buildComparisonReport } from '@/utils/comparisonReport'
import cases from './fixtures/m3-04b-comparison-v2.json'

describe('M3-04b 适配器 v2 严格绑定后的 VIS-7C 导入', () => {
  it('干净对照：允许真实归因、固定项已验证、计划 6、单变量 top_k 3→6', () => {
    const { view, error } = buildComparisonReport(cases.clean)
    expect(error).toBe('')
    expect(view).not.toBeNull()
    expect(view!.realExperimentAttributionAllowed).toBe(true)
    expect(view!.fixedVerified).toBe(true)
    expect(view!.counts.planned).toBe(6)
    expect(view!.counts.baselineExecuted).toBe(6)
    expect(view!.counts.variantExecuted).toBe(6)
    expect(view!.sourceKind).toBe('real')
    expect(view!.variableName).toBe('top_k')
    expect(view!.variableBaseline).toBe('3')
    expect(view!.variableVariant).toBe('6')
  })

  it('synthetic 来源混入：导入仅供诊断但拒绝真实归因且固定项未验证', () => {
    const { view, error } = buildComparisonReport(cases.synthetic_source)
    expect(error).toBe('')
    expect(view).not.toBeNull()
    expect(view!.realExperimentAttributionAllowed).toBe(false)
    expect(view!.fixedVerified).toBe(false)
    expect(view!.sourceKind).not.toBe('real')
  })

  it('缺第 3 轮：保留原计划分母 6（不缩成 4），拒绝真实归因', () => {
    const { view, error } = buildComparisonReport(cases.missing_round_3)
    expect(error).toBe('')
    expect(view).not.toBeNull()
    expect(view!.realExperimentAttributionAllowed).toBe(false)
    expect(view!.counts.planned).toBe(6)
    expect(view!.resultsComparable).toBe(false)
  })

  it('Trace 观测到两臂模型不同：拒绝归因', () => {
    const { view } = buildComparisonReport(cases.observed_model_mismatch)
    expect(view).not.toBeNull()
    expect(view!.realExperimentAttributionAllowed).toBe(false)
  })

  it('前端纵深防御：任何复用/哈希/跨批次冲突写入冲突字段均拒绝归因', () => {
    for (const [field, value] of [
      ['attribution_conflicts', ['Trace ID 被复用']],
      ['round_conflicts', ['计划轮次缺失']],
      ['config_conflicts', ['model_registry_sha256 不一致']],
      ['fixed_conflicts', ['固定模型注册表不一致']]
    ] as const) {
      const mutated = JSON.parse(JSON.stringify(cases.clean))
      mutated[field] = value
      const { view } = buildComparisonReport(mutated)
      expect(view, field).not.toBeNull()
      expect(view!.realExperimentAttributionAllowed, field).toBe(false)
      if (field === 'fixed_conflicts') expect(view!.fixedVerified).toBe(false)
    }
  })
})
