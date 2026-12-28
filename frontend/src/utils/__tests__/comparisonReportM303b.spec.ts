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
import roundDuplicateConflict from './fixtures/section-scores-chain-round-duplicate-conflict.json'
import roundDuplicateConflictReversed from './fixtures/section-scores-chain-round-duplicate-conflict-reversed.json'
import roundDuplicateIdentical from './fixtures/section-scores-chain-round-duplicate-identical.json'
import roundInvalidOutOfPlan from './fixtures/section-scores-chain-round-invalid-out-of-plan.json'
import triggerFallback from './fixtures/section-scores-chain-trigger-fallback.json'
import triggerPathNull from './fixtures/section-scores-chain-trigger-path-null.json'
import sourceAttributionNotReady from './fixtures/section-scores-chain-source-attribution-not-ready.json'
import answerDisabledCoverage from './fixtures/section-scores-chain-answer-disabled-coverage.json'
import sourceSynthetic from './fixtures/section-scores-chain-source-synthetic.json'
import sourceHistoricalReplay from './fixtures/section-scores-chain-source-historical-replay.json'
import fixedDeclaredOnly from './fixtures/section-scores-chain-fixed-declared-only.json'
import triggerMultiqueryNotTriggered from './fixtures/section-scores-chain-trigger-multiquery-not-triggered.json'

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
    expect(view.attributionScope).toBe('real')
    expect(view.fixedVerification).toBe('verified')
    expect(view.fixedVerified).toBe(true)
    expect(view.attributionBlockers).toEqual([])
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
    expect(mixed.causalAttributionAllowed).toBe(false)
    expect(mixed.syntheticDemoAllowed).toBe(false)
    expect(mixed.attributionScope).toBe('none')
    expect(mixed.reasons.join(' ')).toContain('混合来源')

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
    expect(wrapper.get('[data-testid="comparison-attribution-scope"]').attributes('data-scope')).toBe(
      'none'
    )

    const unknown = viewOf(sourceUnknown)
    expect(unknown.synthetic).toBe(false)
    expect(unknown.sourceKind).toBe('unknown')
    expect(unknown.sourceStatusLabel).toBe('未知来源')
    expect(unknown.warnings.join(' ')).toContain('不默认为真实来源')
    expect(unknown.causalAttributionAllowed).toBe(false)
    expect(unknown.attributionScope).toBe('none')
    expect(unknown.reasons.join(' ')).toContain('来源未知')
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

  it('同轮相反结果冲突：正序/倒序输出稳定、标冲突、排除有效分母且禁止归因', () => {
    const forward = viewOf(roundDuplicateConflict)
    const reversed = viewOf(roundDuplicateConflictReversed)
    for (const view of [forward, reversed]) {
      expect(view.configComparable).toBe(true)
      expect(view.resultsComparable).toBe(false)
      expect(view.causalAttributionAllowed).toBe(false)
      expect(view.counts.improved).toBe(0)
      expect(view.counts.regressed).toBe(0)
      expect(view.counts.actualDenominator).toBe(0)
      expect(view.counts.conflict).toBe(1)
      expect(view.counts.incomparable).toBe(1)
      expect(view.reasons.join(' ')).toContain('冲突的重复逐轮记录')
    }
    expect(forward.counts).toEqual(reversed.counts)
    expect(forward.units).toEqual(reversed.units)
    expect(forward.reasons).toEqual(reversed.reasons)
  })

  it('同轮完全重复：显式告警但不当作冲突，正常归因仍成立', () => {
    const view = viewOf(roundDuplicateIdentical)
    expect(view.causalAttributionAllowed).toBe(true)
    expect(view.counts.improved).toBe(1)
    expect(view.counts.conflict).toBe(0)
    expect(view.counts.actualDenominator).toBe(1)
    expect(view.warnings.join(' ')).toContain('完全重复')
  })

  it('非法与计划外轮号：不忽略、不扩充计划、阻断归因', () => {
    const view = viewOf(roundInvalidOutOfPlan)
    expect(view.counts.planned).toBe(1)
    expect(view.units).toHaveLength(1)
    expect(view.resultsComparable).toBe(false)
    expect(view.causalAttributionAllowed).toBe(false)
    expect(view.reasons.join(' ')).toContain('非法轮号')
    expect(view.reasons.join(' ')).toContain('计划外轮号 5')
  })

  it('触发证据不足：回退/零候选/仅 dense/null/未触发均阻断归因但保留可描述结果', () => {
    const fallback = viewOf(triggerFallback)
    expect(fallback.configComparable).toBe(true)
    expect(fallback.resultsComparable).toBe(true)
    expect(fallback.causalAttributionAllowed).toBe(false)
    expect(fallback.attributionScope).toBe('none')
    expect(fallback.counts.improved).toBe(1)
    expect(fallback.counts.actualDenominator).toBe(1)
    const fallbackText = fallback.attributionBlockers.join(' ')
    expect(fallbackText).toContain('重排回退')
    expect(fallbackText).toContain('重排候选数')
    expect(fallbackText).toContain('分数来源')
    expect(fallback.reasons.join(' ')).toContain('重排回退')

    const wrapper = mount(ComparisonReportPanel, { props: { report: fallback } })
    expect(wrapper.get('[data-testid="comparison-attribution-blockers"]').text()).toContain(
      '重排回退'
    )

    const pathNull = viewOf(triggerPathNull)
    expect(pathNull.resultsComparable).toBe(true)
    expect(pathNull.causalAttributionAllowed).toBe(false)
    expect(pathNull.attributionBlockers.join(' ')).toContain('rerank_candidates')
    expect(pathNull.attributionBlockers.join(' ')).toContain('rerank_branch')
    expect(pathNull.attributionBlockers.join(' ')).toContain('null')

    const multiquery = viewOf(triggerMultiqueryNotTriggered)
    expect(multiquery.resultsComparable).toBe(true)
    expect(multiquery.causalAttributionAllowed).toBe(false)
    expect(multiquery.attributionBlockers.join(' ')).toContain('未实际尝试改写')
  })

  it('源报告 attribution 未就绪与 answer 开关矛盾均阻断归因', () => {
    const notReady = viewOf(sourceAttributionNotReady)
    expect(notReady.configComparable).toBe(true)
    expect(notReady.resultsComparable).toBe(true)
    expect(notReady.causalAttributionAllowed).toBe(false)
    expect(notReady.attributionBlockers.join(' ')).toContain('attribution.ready=false')
    expect(notReady.attributionBlockers.join(' ')).toContain('triggered_rounds=0')

    const answerDisabled = viewOf(answerDisabledCoverage)
    expect(answerDisabled.configComparable).toBe(true)
    expect(answerDisabled.resultsComparable).toBe(true)
    expect(answerDisabled.causalAttributionAllowed).toBe(false)
    expect(answerDisabled.attributionBlockers.join(' ')).toContain('answer_enabled=false')
  })

  it('合成来源仅样本内演示；历史回放不得作为真实实验结论', () => {
    const synthetic = viewOf(sourceSynthetic)
    expect(synthetic.sourceKind).toBe('synthetic')
    expect(synthetic.synthetic).toBe(true)
    expect(synthetic.causalAttributionAllowed).toBe(false)
    expect(synthetic.realExperimentAttributionAllowed).toBe(false)
    expect(synthetic.syntheticDemoAllowed).toBe(true)
    expect(synthetic.attributionScope).toBe('synthetic_sample')
    expect(synthetic.causalStatusLabel).toContain('仅合成样本内演示')
    expect(synthetic.causalStatusLabel).toContain('不得作为真实实验结论')
    const wrapper = mount(ComparisonReportPanel, { props: { report: synthetic } })
    expect(wrapper.get('[data-testid="comparison-attribution-scope"]').text()).toContain(
      '仅合成样本内演示'
    )

    const replay = viewOf(sourceHistoricalReplay)
    expect(replay.sourceKind).toBe('historical_replay')
    expect(replay.causalAttributionAllowed).toBe(false)
    expect(replay.syntheticDemoAllowed).toBe(false)
    expect(replay.attributionScope).toBe('none')
    expect(replay.reasons.join(' ')).toContain('历史回放')
  })

  it('固定配置仅人工声明时区分声明与实测确认并阻断真实归因', () => {
    const view = viewOf(fixedDeclaredOnly)
    expect(view.configComparable).toBe(true)
    expect(view.resultsComparable).toBe(true)
    expect(view.fixedVerification).toBe('declared_only')
    expect(view.fixedVerified).toBe(false)
    expect(view.causalAttributionAllowed).toBe(false)
    expect(view.reasons.join(' ')).toContain('仅人工声明')
    expect(view.causalStatusLabel).toContain('拒绝因果归因')
    const wrapper = mount(ComparisonReportPanel, { props: { report: view } })
    expect(
      wrapper.get('[data-testid="comparison-fixed-verification"]').attributes('data-status')
    ).toBe('declared_only')
    expect(wrapper.get('[data-testid="comparison-fixed-verification"]').text()).toContain(
      '仅人工声明'
    )

    const normalWrapper = mount(ComparisonReportPanel, { props: { report: viewOf(normal) } })
    expect(
      normalWrapper.get('[data-testid="comparison-fixed-verification"]').attributes('data-status')
    ).toBe('verified')
  })
})
