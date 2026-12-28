/**
 * M3-04b 真实实验报告 → VIS-7C 导入契约回归（由 backend/scripts/convert_m3_04b_to_comparison.py 生成）。
 * 夹具仅含公开路线图题目/切片编号与评分，不含私人数据或回答全文。
 */
import { describe, expect, it } from 'vitest'
import { buildComparisonReport, type ComparisonReportView } from '@/utils/comparisonReport'
import report from './fixtures/m3-04b-comparison.json'

describe('M3-04b 对照报告导入 VIS-7C', () => {
  it('导入成功：真实来源、固定配置已验证、单变量 top_k 3→6、两臂各 15 次且分母/耗时一致', () => {
    const { view, error } = buildComparisonReport(report)
    expect(error).toBe('')
    expect(view).not.toBeNull()
    const v = view as ComparisonReportView
    expect(v.sourceMode).toBe('structured')
    expect(v.sourceKind).toBe('real')
    expect(v.synthetic).toBe(false)
    expect(v.fixedVerified).toBe(true)
    expect(v.fixedVerification).toBe('verified')
    expect(v.configComparable).toBe(true)
    expect(v.resultsComparable).toBe(true)
    expect(v.causalAttributionAllowed).toBe(true)
    expect(v.realExperimentAttributionAllowed).toBe(true)
    expect(v.variableName).toBe('top_k')
    expect(v.variableBaseline).toBe('3')
    expect(v.variableVariant).toBe('6')
    expect(v.singleVariableOk).toBe(true)
    expect(v.counts.planned).toBe(15)
    expect(v.counts.actualDenominator).toBe(15)
    expect(v.counts.baselineExecuted).toBe(15)
    expect(v.counts.variantExecuted).toBe(15)
    expect(v.counts.improved).toBe(2)
    expect(v.counts.regressed).toBe(0)
    expect(v.counts.tied).toBe(13)
    expect(v.counts.tiedHit).toBe(9)
    expect(v.counts.tiedMiss).toBe(4)
    expect(v.counts.incomparable).toBe(0)
    expect(v.counts.invalid).toBe(0)
    expect(v.counts.unexpected).toBe(0)
    expect(v.counts.conflict).toBe(0)
    expect(v.units).toHaveLength(15)
    // 固定配置包含问题集/模型/索引/嵌入模型，且两侧一致
    const keys = v.fixedFields.map((f) => f.key)
    expect(keys).toEqual(expect.arrayContaining(['dataset', 'model', 'index', 'embedding_model']))
    expect(v.fixedFields.find((f) => f.key === 'index')?.value).toContain('@v1')
    // Q4 目标切片更正不影响答案判定；所有 15 个配对单元均有 delta
    expect(v.units.every((u) => ['improved', 'regressed', 'tied'].includes(u.delta))).toBe(true)
    expect(v.units.filter((u) => u.delta === 'improved').map((u) => u.key).sort()).toEqual(['Q2::r1', 'Q2::r2'])
    expect(v.reasons).toEqual([])
    // 来源元信息可从报告读取
    expect(v.denominatorsText).toContain('计划 15 题·轮')
    expect(v.executionScopeText).toContain('配对有效 15')
    expect(v.executionScopeText).toContain('基线实际执行 15')
    expect(v.executionScopeText).toContain('对照实际执行 15')
  })
})
