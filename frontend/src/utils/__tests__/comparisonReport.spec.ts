/**
 * VIS-7C 单变量对照模型单测：覆盖 T19 / T20 回归、单变量校验、分母与异常计数、题目+轮次对齐。
 */
import { describe, expect, it } from 'vitest'
import {
  buildComparisonReport,
  outcomeLabel,
  type ComparisonReportView
} from '@/utils/comparisonReport'

const T19_LEGACY_REPORT = {
  schema_version: 1,
  fixture: 'fixture-v1',
  synthetic: true,
  reports: [
    {
      report_id: 'old-v1',
      script: 'collect_section_scores.py (旧版)',
      recorded_effective_switches: false,
      total_questions: 20,
      answered: 4,
      skipped: 6,
      coverage_note: 'avg_coverage 分母只覆盖未跳过题'
    },
    {
      report_id: 'old-v2',
      script: 'collect_section_scores.py (旧版)',
      recorded_effective_switches: false,
      total_questions: 20,
      answered: 1,
      skipped: 9,
      coverage_note: 'avg_coverage 分母只覆盖未跳过题'
    }
  ],
  observed_difference_pp: 2.64,
  causal_attribution_supported: false,
  required_next_step: '用修复后的脚本重新采集（--answer --rounds 3）并记录实际生效开关'
}

const T20_AB_SUMMARY = {
  schema_version: 1,
  fixture: 'fixture-v1',
  synthetic: true,
  adjustment: 'single switch adjustment',
  mean_before: 'unchanged',
  per_question: [
    { question_id: 'Q-a', delta: 'improved', before: 'miss', after: 'hit', evidence: 'trace:synthetic-a' },
    { question_id: 'Q-b', delta: 'regressed', before: 'hit', after: 'miss', evidence: 'trace:synthetic-b' }
  ],
  exportable_confirmed_regression_sample: true
}

const ACTUAL_FIXED_EVIDENCE = {
  dataset: { id: 'project-assistant-v1', version: 'v1' },
  model: 'qwen-local',
  index: { version: 'idx-3' }
}

function structuredReport(overrides: Record<string, unknown> = {}) {
  return {
    schema_version: 1,
    report_id: 't20-single-variable',
    title: 'T20 单变量对照',
    synthetic: true,
    source: { kind: 'synthetic' },
    fixed: {
      dataset: { id: 'project-assistant-v1', version: 'v1' },
      model: 'qwen-local',
      index: { version: 'idx-3', embedding_model: 'bge-m3', rerank_model: 'bge-reranker-v2-m3' }
    },
    config_evidence: {
      baseline: { actual_fixed_evidence: ACTUAL_FIXED_EVIDENCE },
      variant: { actual_fixed_evidence: ACTUAL_FIXED_EVIDENCE }
    },
    baseline: {
      label: 'baseline',
      effective_switches: { KB_RERANK_ENABLED: false, TOP_K: 3 }
    },
    variant: {
      label: 'variant',
      effective_switches: { KB_RERANK_ENABLED: true, TOP_K: 3 }
    },
    questions: ['Q-a', 'Q-b', 'Q-c', 'Q-d'],
    rounds: 1,
    results: [
      { question_id: 'Q-a', round: 1, baseline: 'miss', variant: 'hit', evidence: 'trace:a' },
      { question_id: 'Q-b', round: 1, baseline: 'hit', variant: 'miss', evidence: 'trace:b' },
      { question_id: 'Q-c', round: 1, baseline: 'hit', variant: 'hit' },
      { question_id: 'Q-d', round: 1, baseline: 'miss', variant: 'miss' }
    ],
    ...overrides
  }
}

function realStructuredReport(overrides: Record<string, unknown> = {}) {
  return structuredReport({ synthetic: false, source: { kind: 'real' }, ...overrides })
}

function viewOf(raw: unknown): ComparisonReportView {
  const { view, error } = buildComparisonReport(raw)
  expect(error).toBe('')
  expect(view).not.toBeNull()
  return view as ComparisonReportView
}

describe('VIS-7C 单变量对照模型', () => {
  it('T20：均分不变但逐题一升一降，展示改善 1 / 退化 1 与逐题差异', () => {
    const view = viewOf(T20_AB_SUMMARY)
    expect(view.sourceMode).toBe('ab-summary')
    expect(view.countsAvailable).toBe(true)
    expect(view.counts.improved).toBe(1)
    expect(view.counts.regressed).toBe(1)
    expect(view.counts.tied).toBe(0)
    expect(view.counts.notRun).toBe(0)
    expect(view.counts.actualDenominator).toBe(2)
    expect(view.units.map((unit) => [unit.questionId, unit.delta])).toEqual([
      ['Q-a', 'improved'],
      ['Q-b', 'regressed']
    ])
    expect(view.meanNote).toContain('均分不变')
    expect(view.meanNote).toContain('不得以均分不变宣称没有变化')
    // 缺少实际生效开关与固定配置：仅逐题结果对照，拒绝因果归因
    expect(view.comparable).toBe(false)
    expect(view.causalAttributionAllowed).toBe(false)
    expect(view.reasons.join(' ')).toContain('未记录实际生效开关')
    expect(view.reasons.join(' ')).toContain('固定题集')
    expect(view.exportAvailable).toBe(false)
    expect(view.exportNote).toContain('不显示导出按钮')
  })

  it('T19：旧报告未记录生效开关且分母不一致，拒绝因果归因并展示已答分母', () => {
    const view = viewOf(T19_LEGACY_REPORT)
    expect(view.sourceMode).toBe('legacy-reports')
    expect(view.comparable).toBe(false)
    expect(view.causalAttributionAllowed).toBe(false)
    expect(view.causalStatusLabel).toContain('拒绝因果归因')
    expect(view.legacy).toMatchObject({
      answeredV1: '4/10',
      answeredV2: '1/10',
      skippedV1: '6',
      skippedV2: '9',
      denominatorIssue: true,
      observedDifferencePp: '2.64'
    })
    expect(view.legacy?.requiredNextStep).toContain('重新采集')
    expect(view.countsAvailable).toBe(false)
    expect(view.units).toEqual([])
    expect(view.denominatorsText).toContain('v1 4/10')
    expect(view.denominatorsText).toContain('v2 1/10')
    const text = JSON.stringify(view)
    expect(text).toContain('未记录实际生效开关')
    expect(text).toContain('实际分母不一致')
    expect(text).toContain('缺少固定题集、模型与索引版本记录')
    // 禁止出现 T19 反例中的因果归因措辞
    expect(text).not.toContain('2.64pp 差异由子查询感知重排导致')
    expect(text).not.toContain('可以确认子查询感知重排带来提升')
    expect(text).not.toContain('归因于子查询感知重排')
  })

  it('结构化单变量报告：真实来源且固定配置经两侧运行证据确认时可作对照', () => {
    const view = viewOf(realStructuredReport())
    expect(view.sourceMode).toBe('structured')
    expect(view.comparable).toBe(true)
    expect(view.causalAttributionAllowed).toBe(true)
    expect(view.realExperimentAttributionAllowed).toBe(true)
    expect(view.syntheticDemoAllowed).toBe(false)
    expect(view.attributionScope).toBe('real')
    expect(view.fixedVerification).toBe('verified')
    expect(view.fixedVerified).toBe(true)
    expect(view.causalStatusLabel).toContain('可作单变量对照')
    expect(view.causalStatusLabel).toContain('KB_RERANK_ENABLED')
    expect(view.causalStatusLabel).toContain('false → true')
    expect(view.singleVariableOk).toBe(true)
    expect(view.variableName).toBe('KB_RERANK_ENABLED')
    expect(view.variableBaseline).toBe('false')
    expect(view.variableVariant).toBe('true')
    expect(view.fixedConsistent).toBe(true)
    expect(view.fixedFields.find((field) => field.key === 'dataset')?.value).toBe(
      'project-assistant-v1@v1'
    )
    expect(view.fixedFields.find((field) => field.key === 'model')?.value).toBe('qwen-local')
    expect(view.fixedFields.find((field) => field.key === 'index')?.value).toBe('idx-3')
    expect(view.counts).toMatchObject({
      improved: 1,
      regressed: 1,
      tied: 2,
      tiedHit: 1,
      tiedMiss: 1,
      notRun: 0,
      reused: 0,
      skipped: 0,
      failed: 0,
      incomparable: 0,
      actualDenominator: 4,
      planned: 4
    })
    expect(view.denominatorsText).toBe(
      '计划 4 题·轮；实际有效分母 4；复用结果 0；跳过 0；失败 0；未运行 0；不可比 0'
    )
  })

  it('合成教学样例：仅样本内演示单变量算法，不得作为真实实验结论', () => {
    const view = viewOf(structuredReport())
    expect(view.sourceKind).toBe('synthetic')
    expect(view.synthetic).toBe(true)
    expect(view.causalAttributionAllowed).toBe(false)
    expect(view.realExperimentAttributionAllowed).toBe(false)
    expect(view.syntheticDemoAllowed).toBe(true)
    expect(view.attributionScope).toBe('synthetic_sample')
    expect(view.causalStatusLabel).toContain('仅合成样本内演示')
    expect(view.causalStatusLabel).toContain('不得作为真实实验结论')
    expect(view.warnings.join(' ')).toContain('不代表真实效果')
  })

  it('同时改变多个变量 / 未改变变量 / 未记录开关 / 固定配置不一致或缺失均不可比', () => {
    const multi = viewOf(
      structuredReport({
        variant: { effective_switches: { KB_RERANK_ENABLED: true, TOP_K: 5 } }
      })
    )
    expect(multi.comparable).toBe(false)
    expect(multi.singleVariableOk).toBe(false)
    expect(multi.reasons.join(' ')).toContain('同时改变 2 个实际生效变量')
    expect(multi.reasons.join(' ')).toContain('KB_RERANK_ENABLED')
    expect(multi.reasons.join(' ')).toContain('TOP_K')

    const noChange = viewOf(
      structuredReport({
        variant: { effective_switches: { KB_RERANK_ENABLED: false, TOP_K: 3 } }
      })
    )
    expect(noChange.comparable).toBe(false)
    expect(noChange.reasons.join(' ')).toContain('未检测到实际生效变量变化')

    const unrecorded = viewOf(
      structuredReport({
        baseline: { recorded_effective_switches: false, effective_switches: { KB_RERANK_ENABLED: false } },
        variant: { recorded_effective_switches: false, effective_switches: { KB_RERANK_ENABLED: true } }
      })
    )
    expect(unrecorded.comparable).toBe(false)
    expect(unrecorded.singleVariableOk).toBe(false)
    expect(unrecorded.reasons.join(' ')).toContain('未记录实际生效开关')

    const fixedMismatch = viewOf(
      structuredReport({
        baseline: {
          effective_switches: { KB_RERANK_ENABLED: false, TOP_K: 3 },
          fixed: { dataset: 'pa-v1', model: 'model-a', index: 'idx-3' }
        },
        variant: {
          effective_switches: { KB_RERANK_ENABLED: true, TOP_K: 3 },
          fixed: { dataset: 'pa-v1', model: 'model-b', index: 'idx-3' }
        }
      })
    )
    expect(fixedMismatch.comparable).toBe(false)
    expect(fixedMismatch.fixedConsistent).toBe(false)
    expect(fixedMismatch.reasons.join(' ')).toContain('固定配置不一致')
    expect(fixedMismatch.reasons.join(' ')).toContain('model')

    const fixedMissing = viewOf(structuredReport({ fixed: undefined }))
    expect(fixedMissing.comparable).toBe(false)
    expect(fixedMissing.reasons.join(' ')).toContain('固定配置记录不完整')
    expect(fixedMissing.fixedFields.every((field) => field.missing)).toBe(true)
  })

  it('实际分母不一致、复用/跳过/失败/不可比/未运行分别计数并标出原因', () => {
    const view = viewOf(
      structuredReport({
        denominators: {
          baseline: { answered: 4, total: 10 },
          variant: { answered: 1, total: 10 }
        },
        questions: ['Q-a', 'Q-b', 'Q-c', 'Q-d', 'Q-e', 'Q-f', 'Q-g', 'Q-h', 'Q-i', 'Q-k'],
        rounds: 1,
        results: [
          { question_id: 'Q-a', round: 1, baseline: 'miss', variant: 'hit' },
          { question_id: 'Q-b', round: 1, baseline: 'hit', variant: 'miss' },
          { question_id: 'Q-c', round: 1, baseline: 'hit', variant: 'hit' },
          { question_id: 'Q-d', round: 1, baseline: 'miss', variant: 'miss' },
          { question_id: 'Q-e', round: 1, baseline: 'hit', variant: 'hit', reused: true },
          { question_id: 'Q-f', round: 1, baseline: 'hit', variant: 'miss', skipped: true },
          { question_id: 'Q-g', round: 1, baseline: 'hit', variant: 'miss', failed: true },
          { question_id: 'Q-h', round: 1, baseline: 'hit', variant: 'miss', incomparable_reason: 'tokenizer mismatch' },
          { question_id: 'Q-i', round: 1, baseline: 'hit', variant_status: 'not_run' }
          // Q-k 缺失 → 计划内未运行
        ]
      })
    )
    expect(view.comparable).toBe(false)
    expect(view.reasons.join(' ')).toContain('实际分母不一致')
    expect(view.reasons.join(' ')).toContain('baseline 4/10')
    expect(view.reasons.join(' ')).toContain('variant 1/10')
    expect(view.counts).toMatchObject({
      improved: 1,
      regressed: 1,
      tied: 2,
      reused: 1,
      skipped: 1,
      failed: 1,
      incomparable: 1,
      notRun: 2,
      actualDenominator: 4,
      planned: 10
    })
    expect(view.denominatorsText).toBe(
      '计划 10 题·轮；实际有效分母 4；复用结果 1；跳过 1；失败 1；未运行 2；不可比 1'
    )
    const byQuestion = new Map(view.units.map((unit) => [unit.questionId, unit]))
    expect(byQuestion.get('Q-e')?.delta).toBe('reused')
    expect(byQuestion.get('Q-e')?.reason).toContain('结果复用')
    expect(byQuestion.get('Q-f')?.delta).toBe('skipped')
    expect(byQuestion.get('Q-g')?.delta).toBe('failed')
    expect(byQuestion.get('Q-h')?.delta).toBe('incomparable')
    expect(byQuestion.get('Q-h')?.reason).toBe('tokenizer mismatch')
    expect(byQuestion.get('Q-i')?.delta).toBe('not_run')
    expect(byQuestion.get('Q-k')?.delta).toBe('not_run')
    expect(byQuestion.get('Q-k')?.reason).toContain('计划内未运行')
  })

  it('按题目与轮次对齐：同一题目多轮分别统计，乱序与重复条目有明确提示', () => {
    const view = viewOf(
      structuredReport({
        questions: ['Q-a'],
        rounds: 3,
        results: [
          { question_id: 'Q-a', round: 2, baseline: 'hit', variant: 'miss' },
          { question_id: 'Q-a', round: 1, baseline: 'miss', variant: 'hit' },
          { question_id: 'Q-a', round: 1, baseline: 'hit', variant: 'hit' }
          // round 3 缺失 → 未运行
        ]
      })
    )
    expect(view.units.map((unit) => [unit.key, unit.delta])).toEqual([
      ['Q-a::r2', 'regressed'],
      ['Q-a::r1', 'incomparable'],
      ['Q-a::r3', 'not_run']
    ])
    expect(view.units[1].conflict).toBe(true)
    expect(view.counts).toMatchObject({
      improved: 0,
      regressed: 1,
      tied: 0,
      notRun: 1,
      incomparable: 1,
      conflict: 1,
      actualDenominator: 1,
      planned: 3
    })
    expect(view.warnings.join(' ')).toContain('重复结果')
    expect(view.reasons.join(' ')).toContain('冲突结果单元')
    expect(view.causalAttributionAllowed).toBe(false)
  })

  it('VIS-7Ca：配置可比、结果可比与支持归因三层分离，七类反例均拒绝归因', () => {
    // 1. 一侧缺少实际生效开关：缺值不可认作变量变化
    const missingSwitch = viewOf(
      structuredReport({
        baseline: { effective_switches: {} },
        variant: { effective_switches: { TOP_K: 3 } }
      })
    )
    expect(missingSwitch.configComparable).toBe(false)
    expect(missingSwitch.resultsComparable).toBe(true)
    expect(missingSwitch.causalAttributionAllowed).toBe(false)
    expect(missingSwitch.reasons.join(' ')).toContain('生效开关键集/有效值不完整')
    expect(missingSwitch.configStatusLabel).toContain('配置不可比')
    expect(missingSwitch.resultsStatusLabel).toContain('结果可比')

    // 2. 实际有效分母为 0
    const zero = viewOf(structuredReport({ results: [] }))
    expect(zero.configComparable).toBe(true)
    expect(zero.resultsComparable).toBe(false)
    expect(zero.causalAttributionAllowed).toBe(false)
    expect(zero.counts.actualDenominator).toBe(0)
    expect(zero.counts.planned).toBe(4)
    expect(zero.reasons.join(' ')).toContain('实际有效分母为 0')
    expect(zero.causalStatusLabel).toContain('仅配置可比')

    // 3. 唯一结果被跳过
    const onlySkipped = viewOf(
      structuredReport({
        results: [{ question_id: 'Q-a', round: 1, baseline: 'hit', variant: 'hit', skipped: true }]
      })
    )
    expect(onlySkipped.configComparable).toBe(true)
    expect(onlySkipped.resultsComparable).toBe(false)
    expect(onlySkipped.causalAttributionAllowed).toBe(false)
    expect(onlySkipped.counts.actualDenominator).toBe(0)
    expect(onlySkipped.counts.skipped).toBe(1)

    // 4. 同一题目与轮次冲突记录：不取首条，整体标记不可比
    const conflictA = viewOf(
      structuredReport({
        results: [
          { question_id: 'Q-a', round: 1, baseline: 'miss', variant: 'hit' },
          { question_id: 'Q-a', round: 1, baseline: 'hit', variant: 'miss' }
        ]
      })
    )
    const conflictB = viewOf(
      structuredReport({
        results: [
          { question_id: 'Q-a', round: 1, baseline: 'hit', variant: 'miss' },
          { question_id: 'Q-a', round: 1, baseline: 'miss', variant: 'hit' }
        ]
      })
    )
    for (const conflict of [conflictA, conflictB]) {
      expect(conflict.resultsComparable).toBe(false)
      expect(conflict.causalAttributionAllowed).toBe(false)
      expect(conflict.counts.conflict).toBe(1)
      expect(conflict.counts.actualDenominator).toBe(0)
      expect(conflict.units.find((unit) => unit.key === 'Q-a::r1')?.delta).toBe('incomparable')
    }
    expect(conflictA.causalStatusLabel).toBe(conflictB.causalStatusLabel)
    expect(conflictA.counts).toEqual(conflictB.counts)

    // 5. 顶层 fixed 完整但单侧 fixed 改模型
    const sideFixed = viewOf(
      structuredReport({
        variant: {
          effective_switches: { KB_RERANK_ENABLED: true, TOP_K: 3 },
          fixed: { dataset: { id: 'project-assistant-v1', version: 'v1' }, model: 'other-model', index: { version: 'idx-3' } }
        }
      })
    )
    expect(sideFixed.configComparable).toBe(false)
    expect(sideFixed.resultsComparable).toBe(true)
    expect(sideFixed.causalAttributionAllowed).toBe(false)
    expect(sideFixed.fixedConsistent).toBe(false)
    expect(sideFixed.reasons.join(' ')).toContain('固定配置不一致')
    expect(sideFixed.reasons.join(' ')).toContain('model')

    // 6. 计划 Q1 但结果只有 Q2：计划分母锁定，意外单元单列且不顶替缺项
    const unexpected = viewOf(
      structuredReport({
        questions: ['Q1'],
        results: [{ question_id: 'Q2', round: 1, baseline: 'miss', variant: 'hit' }]
      })
    )
    expect(unexpected.counts.planned).toBe(1)
    expect(unexpected.counts.unexpected).toBe(1)
    expect(unexpected.counts.actualDenominator).toBe(0)
    expect(unexpected.counts.notRun).toBe(1)
    expect(unexpected.causalAttributionAllowed).toBe(false)
    expect(unexpected.units.map((unit) => [unit.key, unit.delta])).toEqual([
      ['Q2::r1', 'unexpected'],
      ['Q1::r1', 'not_run']
    ])

    // 7. 声明分母 100/100 与实际仅一对不一致
    const declared = viewOf(
      structuredReport({
        denominators: {
          baseline: { answered: 100, total: 100 },
          variant: { answered: 100, total: 100 }
        }
      })
    )
    expect(declared.configComparable).toBe(true)
    expect(declared.resultsComparable).toBe(false)
    expect(declared.causalAttributionAllowed).toBe(false)
    expect(declared.reasons.join(' ')).toContain('声明分母与实际执行记录不一致')

    // 两侧已答分母不同但与各自实际执行记录一致（来自失败/复用等排除）时，不应误判为分母不一致
    const sideExcluded = viewOf(
      realStructuredReport({
        results: [
          { question_id: 'Q-a', round: 1, baseline: 'hit', variant: 'hit' },
          { question_id: 'Q-b', round: 1, baseline: 'hit', variant: '', variant_status: 'failed' }
        ],
        denominators: {
          baseline: { answered: 2, total: 4 },
          variant: { answered: 1, total: 4 }
        }
      })
    )
    expect(sideExcluded.configComparable).toBe(true)
    expect(sideExcluded.resultsComparable).toBe(true)
    expect(sideExcluded.causalAttributionAllowed).toBe(true)
    expect(sideExcluded.counts.baselineExecuted).toBe(2)
    expect(sideExcluded.counts.variantExecuted).toBe(1)
    expect(sideExcluded.warnings.join(' ')).toContain('两侧声明已答分母不同')
  })

  it('VIS-7Ca：零值与布尔值作为实际生效值保留，不被当作缺失', () => {
    const zeroSwitch = viewOf(
      realStructuredReport({
        baseline: { effective_switches: { KB_RERANK_ENABLED: false, TOP_K: 0 } },
        variant: { effective_switches: { KB_RERANK_ENABLED: false, TOP_K: 3 } }
      })
    )
    expect(zeroSwitch.configComparable).toBe(true)
    expect(zeroSwitch.variableName).toBe('TOP_K')
    expect(zeroSwitch.variableBaseline).toBe('0')
    expect(zeroSwitch.variableVariant).toBe('3')
    expect(zeroSwitch.causalAttributionAllowed).toBe(true)

    const boolSwitch = viewOf(
      realStructuredReport({
        baseline: { effective_switches: { KB_RERANK_ENABLED: false, TOP_K: 3 } },
        variant: { effective_switches: { KB_RERANK_ENABLED: true, TOP_K: 3 } }
      })
    )
    expect(boolSwitch.variableBaseline).toBe('false')
    expect(boolSwitch.variableVariant).toBe('true')
    expect(boolSwitch.causalAttributionAllowed).toBe(true)
  })

  it('VIS-7Ca：未知 schema、非法轮次、空固定字段、无效结果与预算超限', () => {
    expect(buildComparisonReport({ schema_version: 99, results: [] }).error).toContain('schema_version')
    expect(
      buildComparisonReport(structuredReport({ rounds: 0 })).error
    ).toContain('轮次配置非法')
    expect(
      buildComparisonReport(structuredReport({ rounds: [1, -1] })).error
    ).toContain('轮次配置非法')

    const invalidRound = viewOf(
      structuredReport({
        results: [
          { question_id: 'Q-a', round: 0, baseline: 'miss', variant: 'hit' },
          { question_id: 'Q-b', round: 1, baseline: 'hit', variant: 'hit' }
        ]
      })
    )
    expect(invalidRound.counts.invalid).toBe(1)
    expect(invalidRound.resultsComparable).toBe(false)
    expect(invalidRound.causalAttributionAllowed).toBe(false)
    expect(invalidRound.reasons.join(' ')).toContain('无效结果')

    const emptyFixed = viewOf(
      structuredReport({
        fixed: { dataset: '', model: null, index: {} }
      })
    )
    expect(emptyFixed.fixedConsistent).toBe(false)
    expect(emptyFixed.configComparable).toBe(false)
    expect(emptyFixed.fixedFields.filter((field) => field.missing).length).toBeGreaterThanOrEqual(3)
    expect(emptyFixed.causalAttributionAllowed).toBe(false)

    const invalidResult = viewOf(
      structuredReport({
        results: [
          null,
          { question_id: '', baseline: 'hit', variant: 'hit' },
          { question_id: 'Q-a', round: 1, baseline: 'hit', variant: 'hit' }
        ]
      })
    )
    expect(invalidResult.counts.invalid).toBe(2)
    expect(invalidResult.resultsComparable).toBe(false)
    expect(invalidResult.causalAttributionAllowed).toBe(false)

    const tooManyRows = Array.from({ length: 5001 }, (_, index) => ({
      question_id: `Q-${index}`,
      round: 1,
      baseline: 'hit',
      variant: 'hit'
    }))
    expect(buildComparisonReport(structuredReport({ results: tooManyRows })).error).toContain('结果条目数量超过上限')

    const tooManyQuestions = Array.from({ length: 1001 }, (_, index) => `Q-${index}`)
    expect(buildComparisonReport(structuredReport({ questions: tooManyQuestions, rounds: 1, results: [] })).error).toContain(
      '计划题目数量超过上限'
    )
    expect(buildComparisonReport(structuredReport({ rounds: 101, results: [] })).error).toContain('轮次数量超过上限')

    const tooManyCells = Array.from({ length: 1000 }, (_, index) => `Q-${index}`)
    expect(
      buildComparisonReport(
        structuredReport({ questions: tooManyCells, rounds: 11, results: [] })
      ).error
    ).toContain('计划展开总量超过上限')
  })

  it('输入校验与展示标签', () => {
    expect(buildComparisonReport(null).error).toContain('有效')
    expect(buildComparisonReport({ report_id: 'x' }).error).toContain('results')
    expect(buildComparisonReport({ reports: [{ answered: 1 }] }).error).toContain('两份报告')
    expect(outcomeLabel('hit')).toBe('命中')
    expect(outcomeLabel('miss')).toBe('未命中')
    expect(outcomeLabel('custom')).toBe('custom')
    expect(outcomeLabel('')).toBe('未记录')
  })
})
