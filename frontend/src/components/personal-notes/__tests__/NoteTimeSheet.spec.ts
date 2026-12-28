import { afterEach, describe, expect, it } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import NoteTimeSheet from '../NoteTimeSheet.vue'

function mountSheet(open = true) {
  return mount(NoteTimeSheet, {
    props: {
      open,
      eventTimeIso: '2026-12-27T15:40:00.000Z',
      timezone: 'Asia/Shanghai',
      tags: ['周记', '复盘']
    },
    attachTo: document.body
  })
}

afterEach(() => {
  document.body.innerHTML = ''
})

describe('NoteTimeSheet 底部面板键盘可操作性', () => {
  it('打开后聚焦首个字段；Tab/Shift+Tab 在面板内循环', async () => {
    const wrapper = mountSheet(false)
    await wrapper.setProps({ open: true })
    await flushPromises()
    const timeInput = document.querySelector('[data-testid="note-time-sheet-time"]') as HTMLInputElement
    expect(document.activeElement).toBe(timeInput)
    expect(timeInput.value).toBe('2026-12-27T23:40')

    const sheet = document.querySelector('[data-testid="note-time-sheet"]') as HTMLElement
    const focusables = Array.from(
      sheet.querySelectorAll<HTMLElement>('button,input,select,textarea,[href]')
    )
    const last = focusables[focusables.length - 1]
    last.focus()
    sheet.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true }))
    expect(document.activeElement).toBe(focusables[0])
    sheet.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, bubbles: true }))
    expect(document.activeElement).toBe(last)
    wrapper.unmount()
  })

  it('Esc 关闭；关闭后焦点返回到打开前的触发按钮', async () => {
    const trigger = document.createElement('button')
    trigger.textContent = '打开面板'
    document.body.appendChild(trigger)
    trigger.focus()
    const wrapper = mountSheet(false)
    await wrapper.setProps({ open: true })
    await flushPromises()
    expect(document.activeElement).not.toBe(trigger)
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    expect(wrapper.emitted('close')).toBeTruthy()
    await wrapper.setProps({ open: false })
    await new Promise((resolve) => window.setTimeout(resolve, 10))
    expect(document.activeElement).toBe(trigger)
    wrapper.unmount()
  })

  it('应用时把墙钟时间按所选 IANA 时区转换为 UTC 瞬时并解析标签', async () => {
    const wrapper = mountSheet(true)
    await flushPromises()
    const timeInput = document.querySelector('[data-testid="note-time-sheet-time"]') as HTMLInputElement
    const tzSelect = document.querySelector('[data-testid="note-time-sheet-tz"]') as HTMLSelectElement
    const tagsInput = document.querySelector('[data-testid="note-time-sheet-tags"]') as HTMLInputElement
    timeInput.value = '2026-12-27T23:40'
    timeInput.dispatchEvent(new Event('input'))
    tzSelect.value = 'Asia/Shanghai'
    tzSelect.dispatchEvent(new Event('change'))
    tagsInput.value = '周记， 复盘、灵感'
    tagsInput.dispatchEvent(new Event('input'))
    await wrapper.vm.$nextTick()
    const applyBtn = document.querySelector('[data-testid="note-time-sheet-apply"]') as HTMLButtonElement
    applyBtn.click()
    const applied = wrapper.emitted('apply')
    expect(applied).toBeTruthy()
    expect(applied?.[0]?.[0]).toEqual({
      eventTimeIso: '2026-12-27T15:40:00.000Z',
      timezone: 'Asia/Shanghai',
      tags: ['周记', '复盘', '灵感']
    })
    wrapper.unmount()
  })
})
