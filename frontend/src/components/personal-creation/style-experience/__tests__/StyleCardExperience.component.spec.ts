/**
 * P3c-B StyleCardExperience 组件测试：
 * 四卡选择、中文场景/风险、参数预览、版本对照切换、无事件/无网络副作用。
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

describe('StyleCardExperience 离线文风卡体验', () => {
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

  it('展示离线边界声明与四张卡选项（中文名/ID/版本/状态）', async () => {
    const w = await mountExperience()
    const boundary = w.get('[data-testid="style-experience-boundary"]').text()
    expect(boundary).toContain('离线预览')
    expect(boundary).toContain('quote_hash')
    expect(boundary).toContain('不改变真实性')
    expect(boundary).toContain('来源')
    expect(boundary).toContain('不会调用真实模型')

    const options = w.findAll('[data-testid="style-card-option"]')
    expect(options).toHaveLength(4)
    const optionText = options.map((option) => option.text()).join('|')
    expect(optionText).toContain('原创原声')
    expect(optionText).toContain('文艺散文')
    expect(optionText).toContain('简洁观察手记')
    expect(optionText).toContain('思辨随笔')
    expect(optionText).toContain('original_voice v1.0.0')
    expect(optionText).toContain('concise_field_notes v0.1.0')
  })

  it('默认展示原创原声的场景、风险限制、安全边界与全部参数摘要', async () => {
    const w = await mountExperience()
    expect(w.get('[data-testid="style-card-display-name"]').text()).toContain('原创原声')
    expect(w.get('[data-testid="style-card-scenarios"]').text()).toContain('个人日记')
    expect(w.get('[data-testid="style-card-risks"]').text()).toContain('正式报告')
    expect(w.get('[data-testid="style-card-safety"]').text()).toContain('citation')
    expect(w.get('[data-testid="style-card-status"]').attributes('data-status')).toBe('active')
    expect(w.get('[data-testid="style-card-variant"]').text()).toContain('original_voice')

    const paramRows = w.findAll('[data-testid="style-param-row"]')
    // 与 P3b original_voice defaults 键数一致（39）。
    expect(paramRows).toHaveLength(39)
    const keys = paramRows.map((row) => row.attributes('data-param-key'))
    expect(keys).toContain('sentence_length_target_chars')
    expect(keys).toContain('quote_style')
    expect(w.get('[data-testid="style-param-fingerprint"]').text()).toMatch(/^[0-9a-f]{16}$/)
  })

  it('切换到候选卡：展示候选限制与候选参数，且明确当前 API 不支持', async () => {
    const w = await mountExperience()
    await w.get('[data-testid="style-card-select"]').setValue('concise_field_notes')
    await flushPromises()

    expect(w.get('[data-testid="style-card-display-name"]').text()).toContain('简洁观察手记')
    expect(w.get('[data-testid="style-card-status"]').attributes('data-status')).toBe('candidate')
    expect(w.get('[data-testid="style-card-candidate-notice"]').text()).toContain('候选卡')
    expect(w.get('[data-testid="style-card-variant"]').text()).toContain('concise_notes')
    expect(w.get('[data-testid="style-card-variant"]').text()).toContain('不支持')
    const sentenceRow = w
      .findAll('[data-testid="style-param-row"]')
      .find((row) => row.attributes('data-param-key') === 'sentence_length_target_chars')
    expect(sentenceRow?.text()).toContain('14')
  })

  it('切换到版本对照：默认两正式卡差异行渲染，可切换对照卡与仅看差异', async () => {
    const w = await mountExperience()
    await w.get('[data-testid="style-experience-mode-compare"]').trigger('click')
    expect(w.find('[data-testid="style-experience-compare"]').exists()).toBe(true)
    expect(w.get('[data-testid="style-compare-notice"]').text()).toContain('不是模型生成正文')

    const summary = w.get('[data-testid="style-compare-summary"]').text()
    expect(summary).toContain('原创原声')
    expect(summary).toContain('文艺散文')
    expect(summary).toContain('项差异')

    const diffRows = w.findAll('[data-testid="style-diff-row"]')
    expect(diffRows.length).toBeGreaterThan(10)
    const changedRows = diffRows.filter((row) => row.attributes('data-changed') === 'true')
    expect(changedRows.length).toBeGreaterThan(0)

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
  })

  it('基准/对照版本下拉只提供内置版本，不伪造历史版本', async () => {
    const w = await mountExperience()
    await w.get('[data-testid="style-experience-mode-compare"]').trigger('click')
    expect(w.get('[data-testid="style-compare-base-version"]').findAll('option')).toHaveLength(1)
    expect(w.get('[data-testid="style-compare-other-version"]').findAll('option')).toHaveLength(1)
  })

  it('任何选择/切换都不向父组件 emit 业务事件，也不发起 fetch', async () => {
    const w = await mountExperience()
    // VTU 的 emitted() 会记录 select/checkbox 的原生 DOM 事件；这里直接 spy 组件 $emit
    // 以证明没有任何组件事件（采纳/保存/生成/来源等）发往父组件。
    const emitSpy = vi.spyOn(
      w.vm as unknown as { $emit: (...args: unknown[]) => void },
      '$emit'
    )
    await w.get('[data-testid="style-card-select"]').setValue('reflective_essay')
    await flushPromises()
    await w.get('[data-testid="style-experience-mode-compare"]').trigger('click')
    await w.get('[data-testid="style-compare-other-select"]').setValue('concise_field_notes')
    await flushPromises()
    await w.get('[data-testid="style-compare-only-changed"]').setValue(true)
    await flushPromises()

    expect(emitSpy).not.toHaveBeenCalled()
    const businessEvents = Object.keys(w.emitted()).filter((name) =>
      ['adopt-paragraphs', 'edit-draft', 'terminal', 'source-invalidated'].includes(name)
    )
    expect(businessEvents).toEqual([])
    expect(globalThis.fetch).not.toHaveBeenCalled()
  })
})
