/**
 * M3-03b 跨层回归：使用 collector→converter 生成的链夹具，经前端分析函数断言。
 */
import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import ComparisonReportPanel from '@/components/comparison/ComparisonReportPanel.vue'
import {
  buildComparisonReport,
  type ComparisonReportView
} from '@/utils/comparisonReport'
import roundMisaligned from './fixtures/section-scores-chain-round-misaligned.json'
import midFailure from './fixtures/section-scores-chain-mid-failure.json'
import allFailed from './fixtures/section-scores-chain-all-failed.json'
import reused from './fixtures/section-scores-chain-reused.json'
import normal from './fixtures/section-scores-chain-normal.json'
import topkDrift from './fixtures/section-scores-chain-topk-drift.json'
import kbDrift from './fixtures/section-scores-chain-kb-drift.json'
import factsDrift from './fixtures/section-scores-chain-facts-drift.json'
import duplicateConflict from './fixtures/section-scores-chain-duplicate-conflict.json'
import sourceMixed from './fixtures/section-scores-chain-source-mixed.json'
import sourceUnknown from './fixtures/section-scores-chain-source-unknown.json'
import fixedActualConflict from './fixtures/section-scores-chain-fixed-actual-conflict.json'
import legacyUnknownPosition from './fixtures/section-scores-chain-legacy-unknown-position.json'
import invalidCoverage from './fixtures/section-scores-chain-invalid-coverage.json'

function viewOf(raw: unknown): ComparisonReportView {
  const { view, error } = buildComparisonReport(raw)
  expect(error).toBe('')
  expect(view).not.toBeNull()
  return view as ComparisonReportView
}

describe('M3-03b 采集器→转换器→前端分析完整链路', () => {
  it('首轮失败与第二轮失败错位：零改善、零有效配对、禁止归因，保留单边执行数', () => {
    const view = viewOf(roundMisaligned)
    expect(view.configComparable).toBe(true)
    expect(view.resultsComparable).toBe(false)
    expect(view.causalAttributionAllowed).toBe(false)
    expect(view.counts.improved).toBe(0)
    expect(view.counts.regressed).toBe(0)
    expect(view.counts.actualDenominator).toBe(0)
    expect(view.counts.failed).toBe(2)
    expect(view.counts.baselineExecuted).toBe(1)
    expect(view.counts.variantExecuted).toBe(1)
    const byKey = new Map(view.units.map((unit) => [unit.key, unit]))
    expect(byKey.get('Q1::r1')?.delta).toBe('failed')
    expect(byKey.get('Q1::r1')?.reason).toContain('第 1 轮失败')
    expect(byKey.get('Q1::r2')?.delta).toBe('failed')
    expect(byKey.get('Q1::r2')?.reason).toContain('第 2 轮失败')
    expect(view.reasons.join(' ')).toContain('实际有效分母为 0')
  })

  it('中途失败保留真实轮号，仅对有效配对子集计数', () => {
    const view = viewOf(midFailure)
    expect(view.configComparable).toBe(true)
    expect(view.resultsComparable).toBe(true)
    expect(view.counts.actualDenominator).toBe(1)
    expect(view.counts.tied).toBe(1)
    expect(view.counts.failed).toBe(2)
    expect(view.counts.baselineExecuted).toBe(2)
    expect(view.counts.variantExecuted).toBe(2)
    const byKey = new Map(view.units.map((unit) => [unit.key, unit]))
    expect(byKey.get('Q1::r1')?.delta).toBe('tied')
    expect(byKey.get('Q1::r2')?.delta).toBe('failed')
    expect(byKey.get('Q1::r3')?.delta).toBe('failed')
  })

  it('全失败与结果复用均无有效配对且拒绝归因', () => {
    const failed = viewOf(allFailed)
    expect(failed.configComparable).toBe(true)
    expect(failed.resultsComparable).toBe(false)
    expect(failed.causalAttributionAllowed).toBe(false)
    expect(failed.counts.actualDenominator).toBe(0)
    expect(failed.counts.failed).toBe(2)
    expect(failed.counts.baselineExecuted).toBe(0)
    expect(failed.counts.variantExecuted).toBe(0)

    const reusedView = viewOf(reused)
    expect(reusedView.configComparable).toBe(true)
    expect(reusedView.resultsComparable).toBe(false)
    expect(reusedView.causalAttributionAllowed).toBe(false)
    expect(reusedView.counts.actualDenominator).toBe(0)
    expect(reusedView.counts.reused).toBe(2)
    expect(reusedView.units.every((unit) => unit.delta === 'reused')).toBe(true)
  })

  it('正常成功：固定配置一致、单变量有效、支持归因且来源为真实采集', () => {
    const view = viewOf(normal)
    expect(view.configComparable).toBe(true)
    expect(view.resultsComparable).toBe(true)
    expect(view.causalAttributionAllowed).toBe(true)
    expect(view.counts.actualDenominator).toBe(4)
    expect(view.counts.improved).toBe(1)
    expect(view.counts.regressed).toBe(0)
    expect(view.counts.tied).toBe(3)
    expect(view.variableName).toBe('kb_rerank_enabled')
    expect(view.sourceKind).toBe('real')
    expect(view.synthetic).toBe(false)
    expect(view.sourceStatusLabel).toBe('真实采集')
  })

  it('第二轮 top_k 漂移 / 更换知识库 / 改变预期事实：配置不可比、拒绝归因', () => {
    const topk = viewOf(topkDrift)
    expect(topk.configComparable).toBe(false)
    expect(topk.resultsComparable).toBe(true)
    expect(topk.causalAttributionAllowed).toBe(false)
    expect(topk.reasons.join(' ')).toContain('实际生效配置 top_k 与侧配置不一致')
    expect(topk.reasons.join(' ')).toContain('99')

    const kb = viewOf(kbDrift)
    expect(kb.configComparable).toBe(false)
    expect(kb.resultsComparable).toBe(true)
    expect(kb.causalAttributionAllowed).toBe(false)
    expect(kb.reasons.join(' ')).toContain('知识库范围不一致')

    const facts = viewOf(factsDrift)
    expect(facts.configComparable).toBe(false)
    expect(facts.resultsComparable).toBe(true)
    expect(facts.causalAttributionAllowed).toBe(false)
    expect(facts.reasons.join(' ')).toContain('预期事实不一致')
  })

  it('同名冲突结果不丢弃：前端标记冲突并阻断归因', () => {
    const view = viewOf(duplicateConflict)
    expect(view.configComparable).toBe(false)
    expect(view.resultsComparable).toBe(false)
    expect(view.causalAttributionAllowed).toBe(false)
    expect(view.counts.conflict).toBe(1)
    expect(view.counts.actualDenominator).toBe(0)
    expect(view.reasons.join(' ')).toContain('重复出现 2 条记录')
    expect(view.reasons.join(' ')).toContain('冲突结果单元')
  })

  it('人工固定字段与真实运行证据冲突：真实证据优先且阻断归因', () => {
    const view = viewOf(fixedActualConflict)
    expect(view.configComparable).toBe(false)
    expect(view.resultsComparable).toBe(true)
    expect(view.causalAttributionAllowed).toBe(false)
    expect(view.fixedConsistent).toBe(false)
    expect(view.reasons.join(' ')).toContain('固定配置 model 与真实运行证据冲突')
    expect(view.fixedFields.find((field) => field.key === 'model')?.value).toBe(
      'local-model-explicit'
    )
  })

  it('来源标记：混合来源全局合成提示，未知来源不默认真实', () => {
    const mixed = viewOf(sourceMixed)
    expect(mixed.synthetic).toBe(true)
    expect(mixed.sourceKind).toBe('mixed')
    expect(mixed.sourceStatusLabel).toBe('混合来源')
    expect(mixed.sourceDetails).toEqual(['baseline：真实采集', 'variant：合成数据'])
    expect(mixed.warnings.join(' ')).toContain('不代表真实效果')

    const wrapper = mount(ComparisonReportPanel, { props: { report: mixed } })
    expect(wrapper.get('[data-testid="comparison-source-kind"]').attributes('data-source-kind')).toBe(
      'mixed'
    )
    expect(wrapper.get('[data-testid="comparison-synthetic-badge"]').text()).toContain(
      '合成数据（不代表真实效果）'
    )
    expect(wrapper.get('[data-testid="comparison-source-details"]').text()).toContain(
      'variant：合成数据'
    )

    const unknown = viewOf(sourceUnknown)
    expect(unknown.synthetic).toBe(false)
    expect(unknown.sourceKind).toBe('unknown')
    expect(unknown.sourceStatusLabel).toBe('未知来源')
    expect(unknown.warnings.join(' ')).toContain('不默认为真实来源')
  })

  it('旧报告缺少失败轮次位置与非法覆盖率保持未知/不可比，不伪造 hit/miss', () => {
    const legacy = viewOf(legacyUnknownPosition)
    expect(legacy.resultsComparable).toBe(false)
    expect(legacy.causalAttributionAllowed).toBe(false)
    expect(legacy.counts.actualDenominator).toBe(0)
    expect(legacy.counts.incomparable).toBe(2)
    expect(legacy.units.every((unit) => unit.delta === 'incomparable')).toBe(true)
    expect(legacy.units[0].reason).toContain('缺少失败轮次位置')

    const invalid = viewOf(invalidCoverage)
    expect(invalid.resultsComparable).toBe(false)
    expect(invalid.causalAttributionAllowed).toBe(false)
    expect(invalid.counts.actualDenominator).toBe(0)
    expect(invalid.counts.incomparable).toBe(2)
    expect(invalid.counts.baselineExecuted).toBe(2)
    expect(invalid.counts.variantExecuted).toBe(0)
    expect(invalid.units[0].reason).toContain('覆盖率非法')
  })
})
