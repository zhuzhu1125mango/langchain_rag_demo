import { describe, expect, it } from 'vitest'
import {
  collectValidationErrors,
  isKnownGenerationRole,
  validationErrorLabel
} from '@/utils/generationValidation'

describe('generationValidation 安全错误归一化', () => {
  it('从顶层/batch/progress 三处收集并集去重', () => {
    const result = collectValidationErrors(
      { validation_errors: ['variant[0]:paragraph[1]_fact_paragraph_without_citation'] },
      {
        validation_errors: [
          'variant[0]:paragraph[1]_fact_paragraph_without_citation',
          'paragraph[0]_bad_role'
        ],
        progress: { validation_errors: ['paragraph[2].citation[0]_quote_hash_mismatch'] }
      },
      { progress: { validation_errors: ['paragraph[0]_bad_role'] } }
    )
    expect(result.codes).toEqual([
      'variant[0]:paragraph[1]_fact_paragraph_without_citation',
      'paragraph[0]_bad_role',
      'paragraph[2].citation[0]_quote_hash_mismatch'
    ])
    expect(result.unsafeCount).toBe(0)
  })

  it('接受受控位置与变体前缀的全部已知模式', () => {
    const codes = [
      'missing_top_level_field',
      'variant[1]:unknown_top_level_field',
      'paragraph[3]_duplicate_paragraph_id',
      'paragraph[0].citation[2]_not_bound_to_outline_paragraph',
      'variant[0]:paragraph[1]_missing_outline_binding:note-42:3',
      'variant[0]_missing_output',
      'variant[1]:partial_output_not_allowed',
      'variant[0]:model_refused_or_empty'
    ]
    const result = collectValidationErrors(codes)
    expect(result.codes).toEqual(codes)
    expect(result.unsafeCount).toBe(0)
  })

  it('白名单外字符串、非字符串与注入文本只计数且不保留原文', () => {
    const malicious = [
      'paragraph[1]_fact_paragraph_without_citation; DROP TABLE',
      '{"unknown_key":"provider raw message secret"}',
      '<script>alert(1)</script>',
      42,
      null,
      { code: 'x' },
      'paragraph[99999]_bad_role' // 受控数字位置（1–5 位）合法
    ]
    const result = collectValidationErrors(malicious, {
      validation_errors: ['some free text from provider: sk-abcdef']
    })
    // 除最后一个合法形态外均丢弃；最后一个为白名单码。
    expect(result.codes).toEqual(['paragraph[99999]_bad_role'])
    expect(result.unsafeCount).toBe(7)
    expect(JSON.stringify(result)).not.toContain('DROP TABLE')
    expect(JSON.stringify(result)).not.toContain('sk-abcdef')
    expect(JSON.stringify(result)).not.toContain('<script>')
  })

  it('非数组容器与缺失字段安全忽略', () => {
    expect(collectValidationErrors(null, undefined, 'x', 42)).toEqual({ codes: [], unsafeCount: 0 })
    expect(collectValidationErrors({ progress: null })).toEqual({ codes: [], unsafeCount: 0 })
  })

  it('中文标签按枚举后缀映射，未知但合法的码回退通用标签', () => {
    expect(validationErrorLabel('variant[0]:paragraph[1]_fact_paragraph_without_citation')).toContain(
      '引用'
    )
    expect(validationErrorLabel('paragraph[0].citation[1]_quote_hash_mismatch')).toContain('哈希')
    expect(validationErrorLabel('paragraph[2]_missing_outline_binding:n1:1')).toContain('提纲')
    expect(validationErrorLabel('paragraph[0]_some_future_enum')).toBe('生成结果未通过安全校验')
  })

  it('角色白名单仅 heading/paragraph/quote', () => {
    expect(isKnownGenerationRole('heading')).toBe(true)
    expect(isKnownGenerationRole('paragraph')).toBe(true)
    expect(isKnownGenerationRole('quote')).toBe(true)
    expect(isKnownGenerationRole('list_item')).toBe(false)
    expect(isKnownGenerationRole(undefined)).toBe(false)
  })
})
