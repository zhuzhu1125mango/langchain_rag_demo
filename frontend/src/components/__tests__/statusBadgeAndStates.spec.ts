import { nextTick } from 'vue'
import { describe, expect, it, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import AppStatusBadge from '../ui/AppStatusBadge.vue'
import AppButton from '../ui/AppButton.vue'
import AppInput from '../ui/AppInput.vue'
import AppSelect from '../ui/AppSelect.vue'
import AppStateView from '../ui/AppStateView.vue'
import AppDialog from '../ui/AppDialog.vue'
import { presentStatus } from '../ui/status'

describe('VIS-4B 状态映射（检查项与诊断阶段）', () => {
  it('检查项状态按 check 域映射中文、图标与色值', () => {
    expect(presentStatus('ok', 'check')).toMatchObject({
      label: '已核实',
      variant: 'success',
      icon: 'check-circle',
      unknown: false,
    })
    expect(presentStatus('issue', 'check')).toMatchObject({
      label: '存在分歧',
      variant: 'warning',
      icon: 'alert-triangle',
    })
    expect(presentStatus('unknown', 'check')).toMatchObject({ label: '未知', icon: 'help-circle', variant: 'warning' })
    expect(presentStatus('skipped', 'check')).toMatchObject({ label: '已跳过', icon: 'minus-circle', variant: 'neutral' })
  })

  it('诊断阶段状态按 stage 域映射，不与检查项串用', () => {
    expect(presentStatus('done', 'stage')).toMatchObject({ label: '已完成', variant: 'success' })
    expect(presentStatus('fallback', 'stage')).toMatchObject({ label: '已回退', icon: 'alert-triangle' })
    expect(presentStatus('suppressed', 'stage')).toMatchObject({ label: '已拦截', icon: 'ban' })
    expect(presentStatus('error', 'stage')).toMatchObject({ label: '执行失败', variant: 'danger' })
    expect(presentStatus('denied', 'stage')).toMatchObject({ label: '无权限', variant: 'danger' })
    expect(presentStatus('running', 'stage')).toMatchObject({ label: '执行中', variant: 'primary' })
  })

  it('原型继承属性名在两域均按未知枚举处理，不错误命中（标签/图标/原码回退）', () => {
    const prototypeNames = [
      'constructor',
      '__proto__',
      'prototype',
      'toString',
      'valueOf',
      'hasOwnProperty',
      '__defineGetter__',
    ]
    for (const domain of ['check', 'stage'] as const) {
      for (const name of prototypeNames) {
        const meta = presentStatus(name, domain)
        expect(meta).toEqual({
          label: '未识别',
          variant: 'neutral',
          icon: 'help-circle',
          code: name,
          unknown: true,
        })
      }
    }
    // 非法 domain（含原型属性名）同样安全回落，不抛错也不误判
    for (const badDomain of ['constructor', '__proto__', 'bogus']) {
      expect(presentStatus('ok', badDomain as never)).toMatchObject({
        label: '未识别',
        icon: 'help-circle',
        unknown: true,
      })
    }
  })

  it('组件层面对原型属性名展示「未识别」、help 图标与原码', () => {
    for (const domain of ['check', 'stage'] as const) {
      for (const name of ['constructor', '__proto__']) {
        const wrapper = mount(AppStatusBadge, { props: { status: name, domain } })
        expect(wrapper.attributes('data-unknown')).toBe('true')
        expect(wrapper.find('svg').exists()).toBe(true)
        expect(wrapper.text()).toContain('未识别')
        expect(wrapper.get('code').text()).toBe(name)
      }
    }
  })

  it('未知枚举回落「未识别」并原样保留原码', () => {
    const meta = presentStatus(' Custom_Status-9 ', 'stage')
    expect(meta).toMatchObject({
      label: '未识别',
      variant: 'neutral',
      icon: 'help-circle',
      unknown: true,
      code: ' Custom_Status-9 ',
    })
    expect(presentStatus('', 'check').unknown).toBe(true)
    expect(presentStatus(null, 'stage')).toMatchObject({ label: '未识别', code: '', unknown: true })
  })
})

describe('VIS-4B AppStatusBadge', () => {
  it('已知状态显示图标与中文，不冗余展示英文码', () => {
    const wrapper = mount(AppStatusBadge, { props: { status: 'fallback', domain: 'stage' } })
    expect(wrapper.text()).toContain('已回退')
    expect(wrapper.find('code').exists()).toBe(false)
    expect(wrapper.find('svg').exists()).toBe(true)
    expect(wrapper.attributes('data-status')).toBe('fallback')
    expect(wrapper.attributes('data-unknown')).toBeUndefined()
  })

  it('未知状态同时展示「未识别」与原码，并带 title 说明', () => {
    const wrapper = mount(AppStatusBadge, {
      props: { status: 'subquery_quota_exceeded', domain: 'stage' },
    })
    expect(wrapper.text()).toContain('未识别')
    expect(wrapper.get('code').text()).toBe('subquery_quota_exceeded')
    expect(wrapper.attributes('data-unknown')).toBe('true')
    expect(wrapper.attributes('title')).toContain('subquery_quota_exceeded')
  })
})

describe('VIS-4B 基础组件可访问性与主题 token', () => {
  it('AppButton loading 设置 aria-busy 且禁用，不叠加 ring 与全局 outline', () => {
    const wrapper = mount(AppButton, { props: { loading: true } })
    const button = wrapper.get('button')
    expect(button.attributes('disabled')).toBeDefined()
    expect(button.attributes('aria-busy')).toBe('true')
    expect(button.classes()).not.toContain('focus-visible:ring-2')
  })

  it('AppInput / AppSelect 使用交互边界 token 与 focus token', () => {
    const input = mount(AppInput)
    const select = mount(AppSelect)
    expect(input.get('input').classes()).toContain('border-line-control')
    expect(input.get('input').classes()).toContain('focus:ring-focus')
    expect(select.get('select').classes()).toContain('border-line-control')
    expect(select.get('select').classes()).toContain('focus:ring-focus')
  })

  it('AppStateView loading 提供屏幕阅读器文本与 aria-busy，error 可重试', async () => {
    const loading = mount(AppStateView, { props: { state: 'loading', skeletonRows: 2 } })
    expect(loading.attributes('aria-busy')).toBe('true')
    expect(loading.get('.sr-only').text()).toBe('加载中')

    const error = mount(AppStateView, { props: { state: 'error', description: '网络中断' } })
    await error.get('button').trigger('click')
    expect(error.emitted('retry')).toHaveLength(1)
  })
})

describe('VIS-4B AppDialog', () => {
  afterEach(() => {
    document.body.innerHTML = ''
  })

  it('挂载 Element Plus 弹层：标题/正文/底部插槽渲染，关闭事件透传', async () => {
    const wrapper = mount(AppDialog, {
      props: { modelValue: true, title: '确认操作' },
      slots: {
        default: '<p class="dialog-body-slot">正文内容</p>',
        footer: '<button class="dialog-footer-btn">确认</button>',
      },
      global: { plugins: [ElementPlus] },
      attachTo: document.body,
    })
    await nextTick()
    await flushPromises()

    expect(document.body.querySelector('.el-dialog')).toBeTruthy()
    expect(document.body.textContent).toContain('确认操作')
    expect(document.body.querySelector('.dialog-body-slot')?.textContent).toBe('正文内容')
    expect(document.body.querySelector('.dialog-footer-btn')?.textContent).toBe('确认')

    const dialog = wrapper.findComponent({ name: 'ElDialog' })
    dialog.vm.$emit('update:modelValue', false)
    expect(wrapper.emitted('update:modelValue')?.[0]).toEqual([false])

    await wrapper.setProps({ modelValue: false })
    wrapper.unmount()
  })
})
