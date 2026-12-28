/**
 * P1-00 原型正式验收反例：直接加载 docs/design/personal-notes-prototypes.html 执行内联脚本。
 * 覆盖：保存期间继续输入、切账号后素材/手机/时间线清理、待清理素材不展示私人正文。
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { JSDOM } from 'jsdom'
import { describe, expect, it } from 'vitest'

const htmlPath = resolve(__dirname, '../../../../docs/design/personal-notes-prototypes.html')

function loadPrototype(): JSDOM {
  const html = readFileSync(htmlPath, 'utf-8')
  return new JSDOM(html, {
    runScripts: 'dangerously',
    pretendToBeVisual: true,
    url: 'http://localhost/'
  })
}

function wait(ms: number): Promise<void> {
  return new Promise((resolvePromise) => setTimeout(resolvePromise, ms))
}

function fireInput(dom: JSDOM, element: HTMLElement): void {
  element.dispatchEvent(new dom.window.Event('input', { bubbles: true }))
}

describe('P1-00 个人随笔原型验收反例', () => {
  it('保存期间继续输入：旧请求返回不把最新内容标为已保存，且生成新请求标识', async () => {
    const dom = loadPrototype()
    const doc = dom.window.document
    const body = doc.getElementById('m-body') as HTMLTextAreaElement
    const saveButton = doc.getElementById('m-save') as HTMLButtonElement
    const state = doc.getElementById('m-state') as HTMLElement
    const feedback = doc.getElementById('m-feedback') as HTMLElement
    const savedList = doc.getElementById('m-saved-list') as HTMLElement

    body.value = '第一稿'
    fireInput(dom, body)
    expect(state.dataset.state).toBe('unsaved')
    saveButton.click()
    expect(state.dataset.state).toBe('saving')
    await wait(50)

    body.value = '第二稿'
    fireInput(dom, body)
    expect(state.dataset.state).toBe('unsaved')
    expect(feedback.textContent).toContain('已生成新请求标识')

    await wait(450)
    expect(state.dataset.state).toBe('unsaved')
    expect(state.textContent).toContain('未保存')
    expect(body.value).toBe('第二稿')
    expect(savedList.textContent).toContain('第一稿')
    expect(savedList.textContent).not.toContain('第二稿')
    expect(feedback.textContent).toContain('旧请求已保存')
    expect(feedback.textContent).toContain('保存期间有新改动')

    // 再次点击保存必须使用新请求标识，不能被当作旧请求重放
    saveButton.click()
    await wait(450)
    expect(savedList.textContent).toContain('第二稿')
    expect(feedback.textContent).not.toContain('幂等重放')
  })

  it('切换账号后素材默认不勾选、只显示新账号数据，手机草稿与预览快照全部清空', () => {
    const dom = loadPrototype()
    const doc = dom.window.document

    expect(doc.getElementById('mat-summary')?.textContent).toContain('未选择素材')
    expect(doc.querySelectorAll('#mat-list input[type=checkbox]:checked').length).toBe(0)

    const switcher = doc.getElementById('account-switch') as HTMLSelectElement
    switcher.value = 'user-b'
    switcher.dispatchEvent(new dom.window.Event('change', { bubbles: true }))

    expect(doc.getElementById('mobile-user')?.textContent).toContain('虚构用户乙')
    expect((doc.getElementById('m-body') as HTMLTextAreaElement).value).toBe('')
    expect((doc.getElementById('m-title') as HTMLInputElement).value).toBe('')
    expect(doc.getElementById('m-state')?.dataset.state).toBe('idle')

    expect(doc.getElementById('mat-summary')?.textContent).toContain('未选择素材')
    const materialIds = Array.from(doc.querySelectorAll('#mat-list .material-item')).map((item) =>
      item.getAttribute('data-id')
    )
    expect(materialIds).toEqual(['note-user-b-001'])
    expect(doc.querySelectorAll('#mat-list input[type=checkbox]:checked').length).toBe(0)
    expect(doc.getElementById('mat-selected')?.textContent).toBe('')
    expect(doc.getElementById('mat-snapshot')?.textContent).toContain('尚未生成快照')
    expect(doc.getElementById('mat-paragraphs')?.textContent).toContain('选择素材后显示段落来源示例')

    const timelineIds = Array.from(doc.querySelectorAll('#t-list .timeline-entry')).map((item) =>
      item.getAttribute('data-id')
    )
    expect(timelineIds).toEqual(['note-user-b-001'])
    expect(doc.getElementById('t-detail')?.textContent).toContain('选择左侧随笔')
  })

  it('待清理素材与时间线详情不展示私人正文/标题/标签', () => {
    const dom = loadPrototype()
    const doc = dom.window.document

    const pendingMaterial = doc.querySelector('.material-item[data-id="note-delete-001"]')
    expect(pendingMaterial).not.toBeNull()
    expect(pendingMaterial?.textContent).toContain('无正文状态')
    expect(pendingMaterial?.textContent).not.toContain('这是一条合成测试记录')
    expect(pendingMaterial?.textContent).not.toContain('待清理合成草稿')

    const pendingEntry = doc.querySelector(
      '#t-list .timeline-entry[data-id="note-delete-001"]'
    ) as HTMLButtonElement
    expect(pendingEntry).not.toBeNull()
    expect(pendingEntry.textContent).not.toContain('这是一条合成测试记录')
    expect(pendingEntry.textContent).not.toContain('待清理合成草稿')
    pendingEntry.click()
    const detail = doc.getElementById('t-detail') as HTMLElement
    expect(detail.textContent).toContain('无正文状态')
    expect(detail.textContent).not.toContain('这是一条合成测试记录')
    expect(detail.textContent).not.toContain('待清理合成草稿')
  })

  it('切账号后旧账号迟到保存响应作废，不写入新账号界面', async () => {
    const dom = loadPrototype()
    const doc = dom.window.document
    const body = doc.getElementById('m-body') as HTMLTextAreaElement
    const saveButton = doc.getElementById('m-save') as HTMLButtonElement
    const savedList = doc.getElementById('m-saved-list') as HTMLElement

    body.value = '甲的待保存草稿'
    fireInput(dom, body)
    saveButton.click()
    await wait(50)
    const switcher = doc.getElementById('account-switch') as HTMLSelectElement
    switcher.value = 'user-b'
    switcher.dispatchEvent(new dom.window.Event('change', { bubbles: true }))
    await wait(450)
    expect(savedList.textContent).not.toContain('甲的待保存草稿')
    expect(savedList.textContent).toContain('尚未新增保存')
    expect((doc.getElementById('m-body') as HTMLTextAreaElement).value).toBe('')
    expect(doc.getElementById('m-state')?.dataset.state).toBe('idle')
  })
})
