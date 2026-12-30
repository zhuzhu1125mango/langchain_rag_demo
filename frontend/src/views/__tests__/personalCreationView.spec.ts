import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { nextTick } from 'vue'
import { RouterView, createMemoryHistory, createRouter } from 'vue-router'

import { setAuthScope } from '@/utils/authScope'
import {
  addExtraMatchingNoteForCounterexample,
  invalidateMockSource,
  resetMockCreationState
} from '@/components/personal-creation/mockCreation'
import PersonalCreationView from '../PersonalCreationView.vue'

vi.mock('@/components/layout/PageHeader.vue', () => ({
  default: {
    props: ['title', 'context'],
    template: '<header><h1>{{ title }}</h1><p>{{ context }}</p><slot name="actions" /></header>'
  }
}))

function mountView() {
  return mount(PersonalCreationView, {
    attachTo: document.body,
    global: {
      stubs: {
        RouterLink: { template: '<a><slot /></a>' }
      }
    }
  })
}

async function mountViewWithRouter() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/personal/creation', component: PersonalCreationView },
      { path: '/personal/notes', component: { template: '<div data-testid="notes-page">notes</div>' } }
    ]
  })
  await router.push('/personal/creation')
  await router.isReady()
  const wrapper = mount(
    { components: { RouterView }, template: '<RouterView />' },
    { attachTo: document.body, global: { plugins: [router] } }
  )
  await flushPromises()
  return { wrapper, router }
}

async function selectThreeAndLock(wrapper: ReturnType<typeof mountView>) {
  await wrapper.get('[data-testid="creation-note-syn-note-1"] input').setValue(true)
  await wrapper.get('[data-testid="creation-note-syn-note-2"] input').setValue(true)
  await wrapper.get('[data-testid="creation-note-syn-note-3"] input').setValue(true)
  await wrapper.get('[data-testid="creation-preview-button"]').trigger('click')
  await flushPromises()
  expect(wrapper.get('[data-testid="creation-preview-panel"]').text()).toContain('预览：3 条')
  await wrapper.get('[data-testid="creation-lock-snapshot"]').trigger('click')
  await flushPromises()
  expect(wrapper.find('[data-testid="creation-outline-step"]').exists()).toBe(true)
}

async function confirmAllAndGenerate(wrapper: ReturnType<typeof mountView>) {
  for (const id of ['o1', 'o2', 'o3', 'o4', 'o5']) {
    await wrapper.get(`[data-testid="creation-outline-check-${id}"]`).setValue(true)
  }
  await wrapper.get('[data-testid="creation-confirm-outline"]').trigger('click')
  await flushPromises()
  expect(wrapper.find('[data-testid="creation-outline-confirmed"]').exists()).toBe(true)
  await wrapper.get('[data-testid="creation-generate"]').trigger('click')
  await flushPromises()
  expect(wrapper.find('[data-testid="creation-compare-step"]').exists()).toBe(true)
}

describe('B1 智能创作前端框架（合成数据，独立来源/版本/账号边界）', () => {
  beforeEach(() => {
    localStorage.clear()
    resetMockCreationState()
    setAuthScope('synthetic-user-a')
  })

  afterEach(() => {
    vi.restoreAllMocks()
    setAuthScope(null)
    resetMockCreationState()
    document.body.innerHTML = ''
  })

  it('默认不勾选素材；选三条排除一条，预览指纹锁定后进入提纲', async () => {
    const wrapper = mountView()
    const checkboxes = wrapper.findAll('[data-testid="creation-note-list"] input[type="checkbox"]')
    expect(checkboxes).toHaveLength(4)
    expect(checkboxes.every((cb) => !(cb.element as HTMLInputElement).checked)).toBe(true)

    await wrapper.get('[data-testid="creation-note-syn-note-1"] input').setValue(true)
    await wrapper.get('[data-testid="creation-note-syn-note-2"] input').setValue(true)
    await wrapper.get('[data-testid="creation-note-syn-note-3"] input').setValue(true)
    await wrapper.get('[data-testid="creation-preview-button"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="creation-preview-panel"]').text()).toContain('预览：3 条')
    expect(wrapper.get('[data-testid="creation-preview-panel"]').text()).not.toContain('周末买菜')
    await wrapper.get('[data-testid="creation-lock-snapshot"]').trigger('click')
    await flushPromises()
    const outlineText = wrapper.get('[data-testid="creation-outline-step"]').text()
    expect(outlineText).toContain('意向 · 尚未决定')
    expect((wrapper.get('[data-testid="creation-outline-text-o2"]').element as HTMLTextAreaElement).value).toContain(
      '把每周三的傍晚空出来'
    )
    const allOutlineValues = wrapper
      .findAll('[data-testid^="creation-outline-text-"]')
      .map((el) => (el.element as HTMLTextAreaElement).value)
      .join('\n')
    expect(allOutlineValues).toContain('把每周三的傍晚空出来')
    expect(allOutlineValues).not.toContain('决定每周')
    expect(wrapper.get('[data-testid="creation-outline-item-o5"]').text()).toContain('无来源建议')
    // 手机触控目标 ≥44px（min-h-11）
    expect(wrapper.findAll('ol button').every((btn) => btn.classes().includes('min-h-11'))).toBe(true)
    expect(wrapper.findAll('[data-testid="creation-materials-step"] button').every((btn) => btn.classes().includes('min-h-11'))).toBe(true)
  })

  it('预览后新增匹配笔记 -> 锁定快照 409 selection_changed，要求重新预览', async () => {
    const wrapper = mountView()
    await wrapper.get('[data-testid="creation-note-syn-note-1"] input').setValue(true)
    await wrapper.get('[data-testid="creation-preview-button"]').trigger('click')
    await flushPromises()
    addExtraMatchingNoteForCounterexample()
    await wrapper.get('[data-testid="creation-lock-snapshot"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="creation-error"]').text()).toContain('已发生变化')
    expect(wrapper.find('[data-testid="creation-materials-step"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="creation-outline-step"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="creation-preview-panel"]').exists()).toBe(false)
  })

  it('空选择不扩为整库；模型不可用时保留可编辑提纲且不产生草稿', async () => {
    const wrapper = mountView()
    await wrapper.get('[data-testid="creation-preview-button"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="creation-error"]').text()).toContain('至少选择一条素材')
    expect(wrapper.find('[data-testid="creation-preview-panel"]').exists()).toBe(false)

    await selectThreeAndLock(wrapper)
    await wrapper.get('[data-testid="creation-simulate-unavailable"]').setValue(true)
    for (const id of ['o1', 'o2', 'o3', 'o4', 'o5']) {
      await wrapper.get(`[data-testid="creation-outline-check-${id}"]`).setValue(true)
    }
    await wrapper.get('[data-testid="creation-confirm-outline"]').trigger('click')
    await flushPromises()
    await wrapper.get('[data-testid="creation-generate"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="creation-error"]').text()).toContain('模型暂不可用')
    expect(wrapper.find('[data-testid="creation-outline-step"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="creation-compare-step"]').exists()).toBe(false)
    // 提纲仍可编辑
    await wrapper.get('[data-testid="creation-outline-text-o1"]').setValue('周日夜里写完复盘，心里踏实。')
    expect((wrapper.get('[data-testid="creation-outline-text-o1"]').element as HTMLTextAreaElement).value).toContain('踏实')
  })

  it('确认后改提纲使旧确认失效，生成按钮禁用，要求重新确认', async () => {
    const wrapper = mountView()
    await selectThreeAndLock(wrapper)
    for (const id of ['o1', 'o2', 'o3', 'o4', 'o5']) {
      await wrapper.get(`[data-testid="creation-outline-check-${id}"]`).setValue(true)
    }
    await wrapper.get('[data-testid="creation-confirm-outline"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="creation-outline-confirmed"]').exists()).toBe(true)
    await wrapper.get('[data-testid="creation-outline-text-o2"]').setValue('想把每周三傍晚留给自己（仍是意向）。')
    expect(wrapper.find('[data-testid="creation-outline-confirmed"]').exists()).toBe(false)
    expect(wrapper.get('[data-testid="creation-outline-notice"]').text()).toContain('失效')
    expect((wrapper.get('[data-testid="creation-generate"]').element as HTMLButtonElement).disabled).toBe(true)
    // 提纲内点击来源即可在侧边卡片定位，无需先进入生成
    await wrapper.get('[data-testid="creation-outline-source-o2-p-syn-note-1-v1-1"]').trigger('click')
    await nextTick()
    expect(wrapper.get('[data-testid="creation-outline-source-panel"]').text()).toContain('把每周三的傍晚空出来')
  })

  it('来源面板按稳定 ID 渲染：1→2→3→1、重复点击、切换版本清空、关闭恢复焦点和滚动', async () => {
    const wrapper = mountView()
    await selectThreeAndLock(wrapper)
    await confirmAllAndGenerate(wrapper)

    const readingPane = wrapper.get('[data-testid="creation-reading-pane"]').element as HTMLElement
    readingPane.scrollTop = 180
    const chip1 = wrapper.get('[data-testid="creation-source-chip-original-0-p-syn-note-1-v1-0"]')
    const chip2 = wrapper.get('[data-testid="creation-source-chip-original-1-p-syn-note-1-v1-1"]')
    const chip3 = wrapper.get('[data-testid="creation-source-chip-original-2-p-syn-note-2-v1-0"]')

    await chip1.trigger('click')
    await nextTick()
    let panel = wrapper.get('[data-testid="creation-source-panel-desktop"]')
    expect(panel.get('[data-testid="creation-source-title"]').text()).toBe('周日夜里')
    expect(panel.text()).toContain('[0, 34)')
    expect(panel.text()).toContain('周日夜里，我把这一周的项目复盘写完了')

    await chip2.trigger('click')
    panel = wrapper.get('[data-testid="creation-source-panel-desktop"]')
    expect(panel.get('[data-testid="creation-source-title"]').text()).toBe('周日夜里')
    expect(panel.text()).toContain('我一直在想把每周三的傍晚空出来')
    expect(panel.text()).not.toContain('周日夜里，我把这一周的项目复盘写完了')

    await chip3.trigger('click')
    panel = wrapper.get('[data-testid="creation-source-panel-desktop"]')
    expect(panel.get('[data-testid="creation-source-title"]').text()).toBe('周三的书店')
    expect(panel.text()).toContain('上周三傍晚，我去了街角书店')
    expect(panel.text()).not.toContain('我一直在想')

    await chip1.trigger('click')
    panel = wrapper.get('[data-testid="creation-source-panel-desktop"]')
    expect(panel.get('[data-testid="creation-source-title"]').text()).toBe('周日夜里')
    expect(panel.text()).toContain('周日夜里，我把这一周的项目复盘写完了')
    // 重复点击同一来源保持稳定
    await chip1.trigger('click')
    expect(wrapper.get('[data-testid="creation-source-panel-desktop"]').text()).toContain('[0, 34)')

    // 关闭后恢复焦点与阅读位置
    await wrapper.get('[data-testid="creation-source-close"]').trigger('click')
    await nextTick()
    expect(wrapper.find('[data-testid="creation-source-panel-content"]').exists()).toBe(false)
    expect(document.activeElement).toBe(chip1.element)
    expect(readingPane.scrollTop).toBe(180)

    // 切换版本清空旧面板
    await chip3.trigger('click')
    expect(wrapper.find('[data-testid="creation-source-panel-content"]').exists()).toBe(true)
    await wrapper.get('[data-testid="creation-reader-tab-prose"]').trigger('click')
    await nextTick()
    expect(wrapper.find('[data-testid="creation-source-panel-content"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('还没有决定')
  })

  it('无来源建议不能当作原文证据；来源失效后不展示旧正文', async () => {
    const wrapper = mountView()
    await selectThreeAndLock(wrapper)
    await wrapper.get('[data-testid="creation-outline-suggestion-o5"]').trigger('click')
    await nextTick()
    const suggestion = wrapper.get('[data-testid="creation-outline-suggestion-panel"]').text()
    expect(suggestion).toContain('无来源建议')
    expect(suggestion).toContain('不能作为事实或来源引用')
    expect(wrapper.find('[data-testid="creation-outline-source-panel"]').exists()).toBe(false)

    await confirmAllAndGenerate(wrapper)
    invalidateMockSource('p-syn-note-2-v1-0')
    await wrapper.get('[data-testid="creation-source-chip-original-2-p-syn-note-2-v1-0"]').trigger('click')
    await nextTick()
    const panel = wrapper.get('[data-testid="creation-source-panel-desktop"]').text()
    expect(panel).toContain('来源已失效')
    expect(panel).not.toContain('街角书店')
  })

  it('编辑保存新版本保留旧版本；未保存切换触发离开保护；账号切换清空全部私有状态', async () => {
    const wrapper = mountView()
    await selectThreeAndLock(wrapper)
    await confirmAllAndGenerate(wrapper)
    await wrapper.get('[data-testid="creation-go-edit"]').trigger('click')
    await nextTick()
    expect(wrapper.find('[data-testid="creation-edit-step"]').exists()).toBe(true)

    await wrapper.get('[data-testid="creation-edit-para-0"]').setValue('周日夜里，风很大；复盘写完后心里踏实。')
    expect(wrapper.find('[data-testid="creation-edit-dirty"]').exists()).toBe(true)
    await wrapper.get('[data-testid="creation-step-compare"]').trigger('click')
    await nextTick()
    expect(wrapper.find('[data-testid="creation-leave-guard"]').exists()).toBe(true)
    await wrapper.get('[data-testid="creation-leave-cancel"]').trigger('click')

    await wrapper.get('[data-testid="creation-save-version"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="creation-version-3"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="creation-edit-notice"]').text()).toContain('v3')
    expect(wrapper.get('[data-testid="creation-version-1"]').exists()).toBe(true)
    expect(wrapper.get('[data-testid="creation-version-2"]').exists()).toBe(true)
    expect(wrapper.findAll('[data-testid^="creation-version-"]').length).toBeGreaterThanOrEqual(3)

    const createObjectURL = vi.fn(() => 'blob:mock-export')
    const revokeObjectURL = vi.fn()
    Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: createObjectURL })
    Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: revokeObjectURL })
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    await wrapper.get('[data-testid="creation-export-markdown"]').trigger('click')
    expect(clickSpy).toHaveBeenCalled()
    expect(wrapper.get('[data-testid="creation-export-notice"]').text()).toContain('演示导出文件 v3')
    expect(createObjectURL).toHaveBeenCalled()

    // 账号切换立即回到素材选择并清空草稿/版本/来源
    setAuthScope('synthetic-user-b')
    await nextTick()
    expect(wrapper.find('[data-testid="creation-materials-step"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="creation-edit-step"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="creation-source-panel-content"]').exists()).toBe(false)
  })

  it('统一离开保护：站内路由、重置、切版本均需确认，取消后保留内容', async () => {
    const { wrapper, router } = await mountViewWithRouter()
    await selectThreeAndLock(wrapper)
    await confirmAllAndGenerate(wrapper)
    await wrapper.get('[data-testid="creation-go-edit"]').trigger('click')
    await nextTick()
    await wrapper.get('[data-testid="creation-edit-title"]').setValue('未保存标题')
    await wrapper.get('[data-testid="creation-edit-para-0"]').setValue('未保存正文内容。')

    // 站内路由（返回随笔/侧栏/浏览器后退共用路由守卫）
    const nav = router.push('/personal/notes')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/personal/creation')
    expect(wrapper.find('[data-testid="creation-leave-guard"]').exists()).toBe(true)
    await wrapper.get('[data-testid="creation-leave-cancel"]').trigger('click')
    await nav
    expect((wrapper.get('[data-testid="creation-edit-title"]').element as HTMLInputElement).value).toBe('未保存标题')
    expect((wrapper.get('[data-testid="creation-edit-para-0"]').element as HTMLTextAreaElement).value).toBe('未保存正文内容。')

    router.push('/personal/notes')
    await flushPromises()
    await wrapper.get('[data-testid="creation-leave-confirm"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/personal/notes')
    wrapper.unmount()
  })

  it('重置、切版本与提纲编辑离开保护；取消保留，确认后执行对应操作', async () => {
    const wrapper = mountView()
    await selectThreeAndLock(wrapper)
    await confirmAllAndGenerate(wrapper)
    await wrapper.get('[data-testid="creation-go-edit"]').trigger('click')
    await nextTick()
    await wrapper.get('[data-testid="creation-edit-para-0"]').setValue('保存为第三版的正文。')
    await wrapper.get('[data-testid="creation-save-version"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="creation-version-3"]').exists()).toBe(true)
    await wrapper.get('[data-testid="creation-edit-para-0"]').setValue('未保存的第二版正文。')
    // 切版本前：取消保留
    await wrapper.get('[data-testid="creation-version-2"]').trigger('click')
    expect(wrapper.find('[data-testid="creation-leave-guard"]').exists()).toBe(true)
    await wrapper.get('[data-testid="creation-leave-cancel"]').trigger('click')
    expect((wrapper.get('[data-testid="creation-edit-para-0"]').element as HTMLTextAreaElement).value).toBe('未保存的第二版正文。')
    // 切版本确认
    await wrapper.get('[data-testid="creation-version-2"]').trigger('click')
    await wrapper.get('[data-testid="creation-leave-confirm"]').trigger('click')
    expect((wrapper.get('[data-testid="creation-edit-para-0"]').element as HTMLTextAreaElement).value).not.toBe('未保存的第二版正文。')
    expect(wrapper.find('[data-testid="creation-edit-dirty"]').exists()).toBe(false)

    // 重置确认清空
    await wrapper.get('[data-testid="creation-edit-para-0"]').setValue('再次修改。')
    await wrapper.get('[data-testid="creation-reset"]').trigger('click')
    expect(wrapper.find('[data-testid="creation-leave-guard"]').exists()).toBe(true)
    await wrapper.get('[data-testid="creation-leave-confirm"]').trigger('click')
    expect(wrapper.find('[data-testid="creation-materials-step"]').exists()).toBe(true)

    // 提纲编辑离开保护：取消保留编辑文本
    await selectThreeAndLock(wrapper)
    await wrapper.get('[data-testid="creation-outline-text-o1"]').setValue('用户修改后的提纲。')
    await wrapper.get('[data-testid="creation-step-materials"]').trigger('click')
    expect(wrapper.find('[data-testid="creation-leave-guard"]').exists()).toBe(true)
    await wrapper.get('[data-testid="creation-leave-cancel"]').trigger('click')
    expect(wrapper.find('[data-testid="creation-outline-step"]').exists()).toBe(true)
    expect((wrapper.get('[data-testid="creation-outline-text-o1"]').element as HTMLTextAreaElement).value).toBe('用户修改后的提纲。')
    await wrapper.get('[data-testid="creation-step-materials"]').trigger('click')
    await wrapper.get('[data-testid="creation-leave-confirm"]').trigger('click')
    expect(wrapper.find('[data-testid="creation-materials-step"]').exists()).toBe(true)
  })
})