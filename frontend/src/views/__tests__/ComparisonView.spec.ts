import { describe, expect, it, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ComparisonView from '@/views/ComparisonView.vue'
import { setAuthScope } from '@/utils/authScope'
import convertedExplicit from '@/utils/__tests__/fixtures/section-scores-converted.json'
import convertedUnknown from '@/utils/__tests__/fixtures/section-scores-converted-unknown.json'

function mountView() {
  return mount(ComparisonView, {
    global: {
      stubs: {
        PageHeader: {
          props: ['title'],
          template: '<div data-testid="stub-page-header"><slot name="actions" /></div>'
        },
        AppButton: {
          inheritAttrs: true,
          template: '<button v-bind="$attrs" @click="$emit(\'click\')"><slot /></button>'
        },
        ComparisonReportPanel: {
          props: ['report'],
          template: '<div data-testid="stub-panel">{{ report.reportId }}</div>'
        }
      }
    }
  })
}

function fakeFile(name: string, content: string | (() => Promise<string>), size?: number) {
  return {
    name,
    size: size ?? (typeof content === 'string' ? new TextEncoder().encode(content).length : 100),
    text: typeof content === 'string' ? () => Promise.resolve(content) : content
  }
}

async function chooseFile(wrapper: ReturnType<typeof mountView>, file: unknown) {
  const input = wrapper.get('[data-testid="comparison-file-input"]')
  Object.defineProperty(input.element, 'files', { value: [file], configurable: true })
  await input.trigger('change')
}

describe('ComparisonView 导入隔离与真实评测适配', () => {
  beforeEach(() => {
    setAuthScope('user-a')
  })

  it('旧文件读取迟到不得覆盖新文件，清空/卸载使旧请求失效', async () => {
    const wrapper = mountView()
    let resolveSlow: (text: string) => void = () => {}
    const slow = fakeFile(
      'slow.json',
      () => new Promise<string>((resolve) => { resolveSlow = resolve })
    )
    const fast = fakeFile(
      'new.json',
      JSON.stringify({ schema_version: 1, report_id: 'new-report', title: 'new', results: [] })
    )
    await chooseFile(wrapper, slow)
    await chooseFile(wrapper, fast)
    await flushPromises()
    expect(wrapper.get('[data-testid="comparison-file-name"]').text()).toContain('new.json')
    expect(wrapper.get('[data-testid="stub-panel"]').text()).toBe('new-report')

    resolveSlow(JSON.stringify({ schema_version: 1, report_id: 'slow-report', title: 'slow', results: [] }))
    await flushPromises()
    expect(wrapper.get('[data-testid="comparison-file-name"]').text()).toContain('new.json')
    expect(wrapper.get('[data-testid="stub-panel"]').text()).toBe('new-report')

    // 清空使正在读取的旧文件失效
    let resolveAfterClear: (text: string) => void = () => {}
    await chooseFile(
      wrapper,
      fakeFile('pending-clear.json', () => new Promise<string>((resolve) => { resolveAfterClear = resolve }))
    )
    await wrapper.get('[data-testid="comparison-clear-button"]').trigger('click')
    expect(wrapper.find('[data-testid="comparison-file-name"]').exists()).toBe(false)
    resolveAfterClear(JSON.stringify({ schema_version: 1, report_id: 'after-clear', results: [] }))
    await flushPromises()
    expect(wrapper.find('[data-testid="stub-panel"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="comparison-error"]').exists()).toBe(false)

    // 卸载使正在读取的请求失效（不产生未处理错误/不再更新）
    const wrapper2 = mountView()
    let resolveAfterUnmount: (text: string) => void = () => {}
    await chooseFile(
      wrapper2,
      fakeFile('pending-unmount.json', () => new Promise<string>((resolve) => { resolveAfterUnmount = resolve }))
    )
    wrapper2.unmount()
    resolveAfterUnmount(JSON.stringify({ schema_version: 1, report_id: 'after-unmount', results: [] }))
    await flushPromises()
    expect(wrapper2.find('[data-testid="stub-panel"]').exists()).toBe(false)
  })

  it('身份变化使在途导入失效并清空旧报告', async () => {
    const wrapper = mountView()
    let resolveSlow: (text: string) => void = () => {}
    await chooseFile(
      wrapper,
      fakeFile('slow-account.json', () => new Promise<string>((resolve) => { resolveSlow = resolve }))
    )
    setAuthScope('user-b')
    await flushPromises()
    resolveSlow(JSON.stringify({ schema_version: 1, report_id: 'old-account', results: [] }))
    await flushPromises()
    expect(wrapper.find('[data-testid="stub-panel"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="comparison-file-name"]').exists()).toBe(false)
  })

  it('超过报告字节预算时拒绝读取', async () => {
    const wrapper = mountView()
    const text = vi.fn(() => Promise.resolve('{}'))
    const huge = { name: 'huge.json', size: 5 * 1024 * 1024 + 1, text }
    await chooseFile(wrapper, huge)
    await flushPromises()
    expect(text).not.toHaveBeenCalled()
    expect(wrapper.get('[data-testid="comparison-error"]').text()).toContain('报告文件过大')
    expect(wrapper.find('[data-testid="stub-panel"]').exists()).toBe(false)
  })

  it('导入真实 collect_section_scores 结构转换报告：展示源哈希、题集、模型/索引/轮次与执行状态', async () => {
    const wrapper = mountView()
    await chooseFile(
      wrapper,
      fakeFile('section-scores-converted.json', JSON.stringify(convertedExplicit))
    )
    await flushPromises()
    expect(wrapper.get('[data-testid="comparison-file-name"]').text()).toContain('section-scores-converted.json')
    expect(wrapper.get('[data-testid="stub-panel"]').text()).toContain('section-scores-')
    expect(wrapper.get('[data-testid="comparison-source-meta"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="comparison-meta-model"]').text()).toBe('local-model-explicit')
    expect(wrapper.get('[data-testid="comparison-meta-index"]').text()).toBe('idx-desensitized')
    expect(wrapper.get('[data-testid="comparison-meta-dataset"]').text()).toContain('desensitized-ds')
    expect(wrapper.get('[data-testid="comparison-meta-rounds"]').text()).toContain('2 轮 · 5 题')
    const baseline = wrapper.get('[data-testid="comparison-source-baseline"]')
    expect(baseline.attributes('data-sha256')).toBe(convertedExplicit.source_reports.baseline.sha256)
    expect(baseline.text()).toContain('baseline_report.json')
    expect(baseline.text()).toContain('collect_section_scores')
    expect(baseline.text()).toContain('completed')
    const variant = wrapper.get('[data-testid="comparison-source-variant"]')
    expect(variant.text()).toContain('partial')
    expect(wrapper.findAll('[data-testid^="comparison-question-"]').length).toBe(5)
    expect(wrapper.get('[data-testid="comparison-question-Q1"]').text()).toContain('示例问题一')
  })

  it('缺失固定配置时保留未知，不猜测模型/索引/数据集', async () => {
    const wrapper = mountView()
    await chooseFile(
      wrapper,
      fakeFile('section-scores-unknown.json', JSON.stringify(convertedUnknown))
    )
    await flushPromises()
    expect(wrapper.get('[data-testid="stub-panel"]').text()).toContain('section-scores-')
    expect(wrapper.get('[data-testid="comparison-meta-model"]').text()).toBe('未记录（未知）')
    expect(wrapper.get('[data-testid="comparison-meta-index"]').text()).toBe('未记录（未知）')
    expect(wrapper.get('[data-testid="comparison-meta-dataset"]').text()).toBe('未记录（未知）')
    expect(convertedUnknown.fixed).toEqual({})
    expect(convertedUnknown.model).toBeNull()
    expect(convertedUnknown.index).toBeNull()
  })
})
