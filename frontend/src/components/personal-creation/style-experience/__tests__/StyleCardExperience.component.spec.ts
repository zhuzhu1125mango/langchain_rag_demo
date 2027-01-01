/**
 * P4 StyleCardExperience 组件测试（信息层级优化）：
 * - 默认仅一行选择 + 中文短摘要 + “仅预览，暂不影响生成”提示；
 * - 完整参数预览 / 版本对照 / 技术详情默认折叠，按需展开；
 * - P3b、variant、quote_hash、开关名、内部状态码只在技术详情出现；
 * - 四卡可切换、无事件/无网络副作用，参数与对照契约保留。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import StyleCardExperience from '../StyleCardExperience.vue'
import { createOfflineStyleProvider } from '../styleCardExperience'

let wrapper: VueWrapper | null = null

async function mountExperience(): Promise<VueWrapper> {
  wrapper = mount(StyleCardExperience, {
    props: { provider: createOfflineStyleProvider() }
  })
  await flushPromises()
  return wrapper
}

async function toggle(w: VueWrapper, testid: string): Promise<void> {
  await w.get(`[data-testid="${testid}"]`).trigger('click')
  await flushPromises()
}

describe('StyleCardExperience 离线文风卡体验（P4 信息层级）', () => {
  beforeEach(() => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => {
      throw new Error('offline experience must not call fetch')
    })
  })

  afterEach(() => {
    wrapper?.unmount()
    wrapper = null
    vi.restoreAllMocks()
  })

  it('默认视图：中文短提示与四卡中文选项，技术字段不外露，详情默认折叠', async () => {
    const w = await mountExperience()

    const boundary = w.get('[data-testid="style-experience-boundary"]').text()
    expect(boundary).toContain('仅预览')
    expect(boundary).toContain('不会传给生成请求')
    expect(boundary).toContain('原创原声')
    expect(boundary).toContain('文艺散文')
    // 普通视图不得直接暴露内部技术字段。
    expect(boundary).not.toContain('quote_hash')
    expect(boundary).not.toContain('P3b')
    expect(boundary).not.toContain('PERSONAL_WRITING_STYLE_CARDS_ENABLED')

    const options = w.findAll('[data-testid="style-card-option"]')
    expect(options).toHaveLength(4)
    const optionText = options.map((option) => option.text()).join('|')
    expect(optionText).toContain('原创原声')
    expect(optionText).toContain('文艺散文')
    expect(optionText).toContain('简洁观察手记')
    expect(optionText).toContain('思辨随笔')
    // 选项可见文本不含裸 ID / 版本 / 状态码；原始 ID 仅保留在 value 属性。
    expect(optionText).not.toContain('original_voice')
    expect(optionText).not.toContain('concise_field_notes')
    expect(optionText).not.toContain('v1.0.0')
    expect(optionText).not.toContain('candidate')
    expect(options[0]?.attributes('value')).toBe('original_voice')

    // 三块详情默认折叠，内部内容未渲染。
    expect(w.get('[data-testid="style-params-details"]').attributes('open')).toBeUndefined()
    expect(w.get('[data-testid="style-compare-details"]').attributes('open')).toBeUndefined()
    expect(w.get('[data-testid="style-experience-tech"]').attributes('open')).toBeUndefined()
    expect(w.find('[data-testid="style-card-detail"]').exists()).toBe(false)
    expect(w.find('[data-testid="style-experience-compare"]').exists()).toBe(false)
    expect(w.find('[data-testid="style-experience-tech-body"]').exists()).toBe(false)
    expect(w.find('[data-testid="style-param-row"]').exists()).toBe(false)
    expect(w.find('[data-testid="style-card-scenarios"]').exists()).toBe(false)
  })

  it('默认摘要：卡名/短摘要/中文状态与 variant 提示可见，且明确不影响生成', async () => {
    const w = await mountExperience()

    expect(w.get('[data-testid="style-card-display-name"]').text()).toContain('原创原声')
    expect(w.get('[data-testid="style-card-tagline"]').text().length).toBeGreaterThan(0)
    expect(w.get('[data-testid="style-card-status"]').attributes('data-status')).toBe('active')
    expect(w.get('[data-testid="style-card-status"]').text()).toContain('正式卡')

    const variantChip = w.get('[data-testid="style-card-variant"]')
    expect(variantChip.text()).toContain('原创原声')
    expect(variantChip.text()).not.toContain('original_voice')
    expect(variantChip.attributes('data-variant')).toBe('original_voice')

    const hint = w.get('[data-testid="style-card-hint"]').text()
    expect(hint).toContain('不会传入生成请求')
    expect(hint).toContain('原创原声')
    expect(hint).toContain('文艺散文')
  })

  it('展开参数预览：场景/风险/安全边界与全部参数行渲染，技术指纹移入技术详情', async () => {
    const w = await mountExperience()
    await toggle(w, 'style-params-toggle')

    expect(w.get('[data-testid="style-params-details"]').attributes('open')).toBeDefined()
    expect(w.get('[data-testid="style-card-scenarios"]').text()).toContain('个人日记')
    expect(w.get('[data-testid="style-card-risks"]').text()).toContain('正式报告')
    expect(w.get('[data-testid="style-card-safety"]').text()).toContain('citation')
    expect(w.find('[data-testid="style-card-candidate-notice"]').exists()).toBe(false)
    expect(w.get('[data-testid="style-card-active-notice"]').text()).toContain('不会传入生成请求')

    const paramRows = w.findAll('[data-testid="style-param-row"]')
    // 与 P3b original_voice defaults 键数一致（39）。
    expect(paramRows).toHaveLength(39)
    const keys = paramRows.map((row) => row.attributes('data-param-key'))
    expect(keys).toContain('sentence_length_target_chars')
    expect(keys).toContain('quote_style')
    // 指纹不在参数区，而在技术详情。
    expect(w.find('[data-testid="style-param-fingerprint"]').exists()).toBe(false)
  })

  it('切换候选卡：普通视图中文提示“不支持”，原始 variant/错误码仅在技术详情', async () => {
    const w = await mountExperience()
    await w.get('[data-testid="style-card-select"]').setValue('concise_field_notes')
    await flushPromises()

    expect(w.get('[data-testid="style-card-display-name"]').text()).toContain('简洁观察手记')
    expect(w.get('[data-testid="style-card-status"]').attributes('data-status')).toBe('candidate')
    expect(w.get('[data-testid="style-card-status"]').text()).toContain('候选卡')

    const chip = w.get('[data-testid="style-card-variant"]')
    expect(chip.text()).toContain('简洁观察手记')
    expect(chip.text()).toContain('不支持')
    expect(chip.text()).not.toContain('concise_notes')
    expect(chip.attributes('data-variant')).toBe('concise_notes')

    // 折叠态即可见的友好提示，不含内部错误码。
    const hint = w.get('[data-testid="style-card-hint"]').text()
    expect(hint).toContain('候选')
    expect(hint).not.toContain('invalid_variants')

    await toggle(w, 'style-params-toggle')
    expect(w.get('[data-testid="style-card-candidate-notice"]').text()).toContain('候选文风卡')
    expect(w.get('[data-testid="style-card-candidate-notice"]').text()).not.toContain('invalid_variants')
    const sentenceRow = w
      .findAll('[data-testid="style-param-row"]')
      .find((row) => row.attributes('data-param-key') === 'sentence_length_target_chars')
    expect(sentenceRow?.text()).toContain('14')

    // 技术详情展开后才能看到原始 variant、状态码与服务端错误码。
    expect(w.find('[data-testid="style-experience-tech-body"]').exists()).toBe(false)
    await toggle(w, 'style-experience-tech-toggle')
    const tech = w.get('[data-testid="style-experience-tech-body"]').text()
    expect(tech).toContain('concise_field_notes')
    expect(tech).toContain('concise_notes')
    expect(tech).toContain('candidate')
    expect(tech).toContain('invalid_variants')
    expect(tech).toContain('quote_hash')
    expect(tech).toContain('P3b')
    expect(tech).toContain('PERSONAL_WRITING_STYLE_CARDS_ENABLED')
    expect(w.get('[data-testid="style-param-fingerprint"]').text()).toMatch(/^[0-9a-f]{16}$/)
  })

  it('四卡均可切换，且每张卡默认摘要与状态正确', async () => {
    const w = await mountExperience()
    const cases = [
      { id: 'original_voice', name: '原创原声', status: 'active' },
      { id: 'literary_prose', name: '文艺散文', status: 'active' },
      { id: 'concise_field_notes', name: '简洁观察手记', status: 'candidate' },
      { id: 'reflective_essay', name: '思辨随笔', status: 'candidate' }
    ] as const
    for (const item of cases) {
      await w.get('[data-testid="style-card-select"]').setValue(item.id)
      await flushPromises()
      expect(w.get('[data-testid="style-card-display-name"]').text()).toContain(item.name)
      expect(w.get('[data-testid="style-card-status"]').attributes('data-status')).toBe(item.status)
      expect(w.get('[data-testid="style-card-tagline"]').text().length).toBeGreaterThan(0)
      expect(w.get('[data-testid="style-card-hint"]').text().length).toBeGreaterThan(0)
    }
  })

  it('展开版本对照：中文摘要/差异行，原始字段名与枚举不直接外露，可切卡与仅看差异', async () => {
    const w = await mountExperience()
    await toggle(w, 'style-compare-toggle')
    expect(w.get('[data-testid="style-compare-details"]').attributes('open')).toBeDefined()
    expect(w.get('[data-testid="style-experience-compare"]').exists()).toBe(true)
    expect(w.get('[data-testid="style-compare-notice"]').text()).toContain('不是模型生成正文')

    const summary = w.get('[data-testid="style-compare-summary"]').text()
    expect(summary).toContain('原创原声')
    expect(summary).toContain('文艺散文')
    expect(summary).toContain('项差异')

    const diff = w.get('[data-testid="style-compare-diff"]')
    const diffRows = w.findAll('[data-testid="style-diff-row"]')
    expect(diffRows.length).toBeGreaterThan(10)
    const changedRows = diffRows.filter((row) => row.attributes('data-changed') === 'true')
    expect(changedRows.length).toBeGreaterThan(0)

    // 普通对照表不直接出现技术字段 code / 内部枚举。
    const diffText = diff.text()
    expect(diffText).not.toContain('target_variant')
    expect(diffText).not.toContain('schema_version')
    expect(diffText).not.toContain('prompt_profile_version')
    expect(diffText).not.toContain('sentence_length_target_chars')
    expect(diffText).not.toContain('original_voice')
    expect(diffText).not.toContain('candidate')
    // 原始 field 仍保留在 data 属性供调试/测试。
    expect(diffRows[0]?.attributes('data-field')).toBeTruthy()

    // 切换对照卡为候选卡，版本下拉只有内置版本且显示 0.1.0。
    await w.get('[data-testid="style-compare-other-select"]').setValue('reflective_essay')
    await flushPromises()
    expect(w.get('[data-testid="style-compare-other-version"]').text()).toContain('v0.1.0')
    expect(w.get('[data-testid="style-compare-other-version"]').findAll('option')).toHaveLength(1)
    expect(w.get('[data-testid="style-compare-summary"]').text()).toContain('思辨随笔')

    // 仅看差异：所有可见行均为 changed=true。
    await w.get('[data-testid="style-compare-only-changed"]').setValue(true)
    await flushPromises()
    const visibleRows = w.findAll('[data-testid="style-diff-row"]')
    expect(visibleRows.length).toBeGreaterThan(0)
    expect(visibleRows.every((row) => row.attributes('data-changed') === 'true')).toBe(true)

    // 对照技术字段折叠区可查看原始 ID / 状态码 / variant。
    expect(w.find('[data-testid="style-compare-tech"]').exists()).toBe(true)
    const compareTech = w.get('[data-testid="style-compare-tech"]')
    expect(compareTech.attributes('open')).toBeUndefined()
    await compareTech.get('summary').trigger('click')
    await flushPromises()
    expect(compareTech.attributes('open')).toBeDefined()
    expect(compareTech.text()).toContain('reflective_essay')
    expect(compareTech.text()).toContain('candidate')
  })

  it('基准/对照版本下拉只提供内置版本，不伪造历史版本', async () => {
    const w = await mountExperience()
    await toggle(w, 'style-compare-toggle')
    expect(w.get('[data-testid="style-compare-base-version"]').findAll('option')).toHaveLength(1)
    expect(w.get('[data-testid="style-compare-other-version"]').findAll('option')).toHaveLength(1)
  })

  it('任何选择/展开/切换都不向父组件 emit 业务事件，也不发起 fetch', async () => {
    const w = await mountExperience()
    // VTU 的 emitted() 会记录 select/checkbox 的原生 DOM 事件；这里直接 spy 组件 $emit
    // 以证明没有任何组件事件（采纳/保存/生成/来源等）发往父组件。
    const emitSpy = vi.spyOn(
      w.vm as unknown as { $emit: (...args: unknown[]) => void },
      '$emit'
    )
    await w.get('[data-testid="style-card-select"]').setValue('reflective_essay')
    await flushPromises()
    await toggle(w, 'style-params-toggle')
    await toggle(w, 'style-compare-toggle')
    await w.get('[data-testid="style-compare-other-select"]').setValue('concise_field_notes')
    await flushPromises()
    await w.get('[data-testid="style-compare-only-changed"]').setValue(true)
    await flushPromises()
    await toggle(w, 'style-experience-tech-toggle')

    expect(emitSpy).not.toHaveBeenCalled()
    const businessEvents = Object.keys(w.emitted()).filter((name) =>
      ['adopt-paragraphs', 'edit-draft', 'terminal', 'source-invalidated'].includes(name)
    )
    expect(businessEvents).toEqual([])
    expect(globalThis.fetch).not.toHaveBeenCalled()
  })
})
