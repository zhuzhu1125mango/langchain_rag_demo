import { beforeEach, describe, expect, it } from 'vitest'
import {
  MockCreationError,
  addExtraMatchingNoteForCounterexample,
  buildSyntheticOutline,
  confirmSyntheticOutline,
  exportSyntheticVersion,
  generateSyntheticVersions,
  getMockVersions,
  getSyntheticNotes,
  invalidateMockSource,
  lockMaterialSnapshot,
  previewMaterials,
  refreshOutlineDraft,
  resetMockCreationState,
  resolveMockSource,
  saveSyntheticVersion,
  setMockLatency
} from '../mockCreation'

describe('B1 合成创作 mock 契约反例', () => {
  beforeEach(() => resetMockCreationState())

  it('空选择与空列表拒绝，不扩为整库；预览后新增素材使旧指纹失效', async () => {
    await expect(lockMaterialSnapshot([], 'any')).rejects.toMatchObject({ code: 'empty_selection' })
    const preview = await previewMaterials(['syn-note-1'])
    expect(preview.item_count).toBe(1)
    expect(getSyntheticNotes()).toHaveLength(4)
    addExtraMatchingNoteForCounterexample()
    expect(getSyntheticNotes()).toHaveLength(5)
    await expect(lockMaterialSnapshot(['syn-note-1'], preview.selection_sha256)).rejects.toMatchObject({
      code: 'selection_changed'
    })
  })

  it('提纲确认绑定版本与摘要，改动后旧确认失效；模型不可用不会生成草稿', async () => {
    const preview = await previewMaterials(['syn-note-1', 'syn-note-2', 'syn-note-3'])
    const { snapshot, items } = await lockMaterialSnapshot(['syn-note-1', 'syn-note-2', 'syn-note-3'], preview.selection_sha256)
    const outline = buildSyntheticOutline(snapshot, items)
    await expect(confirmSyntheticOutline(outline, snapshot)).rejects.toMatchObject({ code: 'outline_unconfirmed' })
    for (const item of outline.items) item.checked = true
    const confirmation = await confirmSyntheticOutline(outline, snapshot)
    await expect(
      generateSyntheticVersions(outline, snapshot, confirmation, { modelUnavailable: true })
    ).rejects.toMatchObject({ code: 'model_unavailable' })

    const changedItems = outline.items.map((item) => ({
      ...item,
      text: item.id === 'o2' ? '想把每周三傍晚留给自己（仍是意向，尚未决定）。' : item.text
    }))
    const changed = refreshOutlineDraft(outline.version + 1, changedItems)
    await expect(generateSyntheticVersions(changed, snapshot, confirmation)).rejects.toMatchObject({
      code: 'outline_not_confirmed'
    })
  })

  it('双版本事实一致并保留意向不确定性；来源失效后不返回旧正文', async () => {
    const preview = await previewMaterials(['syn-note-1', 'syn-note-2', 'syn-note-3'])
    const { snapshot, items } = await lockMaterialSnapshot(['syn-note-1', 'syn-note-2', 'syn-note-3'], preview.selection_sha256)
    const outline = buildSyntheticOutline(snapshot, items)
    for (const item of outline.items) item.checked = true
    const confirmation = await confirmSyntheticOutline(outline, snapshot)
    const result = await generateSyntheticVersions(outline, snapshot, confirmation)
    expect(result.versions).toHaveLength(2)
    const [v1, v2] = result.versions
    const allText = [v1, v2].flatMap((v) => v.paragraphs.map((p) => p.text)).join('\n')
    expect(allText).not.toContain('决定每周')
    expect(allText).toContain('还没有决定')
    expect(allText).toContain('每周三')
    expect(allText).toContain('三个小修复')
    expect(v1.paragraphs.find((p) => p.text.includes('每周三'))?.source_ids).toEqual(['p-syn-note-1-v1-1'])
    expect(v2.paragraphs.find((p) => p.text.includes('每周三'))?.source_ids).toEqual(['p-syn-note-1-v1-1'])

    invalidateMockSource('p-syn-note-2-v1-0')
    const unavailable = resolveMockSource('p-syn-note-2-v1-0')
    expect(unavailable?.available).toBe(false)
    expect(unavailable?.quote).toBe('')
    expect(unavailable?.note_title).toBe('周三的书店')
  })

  it('保存版本冲突、空正文与导出来源附录', async () => {
    const preview = await previewMaterials(['syn-note-1', 'syn-note-2', 'syn-note-3'])
    const { snapshot, items } = await lockMaterialSnapshot(['syn-note-1', 'syn-note-2', 'syn-note-3'], preview.selection_sha256)
    const outline = buildSyntheticOutline(snapshot, items)
    for (const item of outline.items) item.checked = true
    const confirmation = await confirmSyntheticOutline(outline, snapshot)
    const { versions } = await generateSyntheticVersions(outline, snapshot, confirmation)
    const [v1] = versions
    await expect(saveSyntheticVersion(1, 99, 'x', v1.paragraphs)).rejects.toBeInstanceOf(MockCreationError)
    await expect(saveSyntheticVersion(1, 2, 'x', [{ ...v1.paragraphs[0], text: '   ' }])).rejects.toMatchObject({
      code: 'empty_content'
    })
    const saved = await saveSyntheticVersion(1, 2, '手改标题', v1.paragraphs)
    expect(saved.version).toBe(3)
    expect(saved.parent_version).toBe(1)
    const md = exportSyntheticVersion(saved, 'markdown')
    expect(md).toContain('# 手改标题')
    expect(md).toContain('来源附录')
    expect(md).toContain('p-syn-note-1-v1-0')
    const json = JSON.parse(exportSyntheticVersion(saved, 'json'))
    expect(json.simulated).toBe(true)
    expect(json.persisted).toBe(false)
  })

  it('覆盖四篇素材全部 15 种非空选择组合：提纲仅来自所选素材，第 4 篇有可用提纲并进入两版', async () => {
    const allIds = ['syn-note-1', 'syn-note-2', 'syn-note-3', 'syn-note-4']
    const seen: string[] = []
    for (let mask = 1; mask <= 15; mask += 1) {
      resetMockCreationState()
      const selected = allIds.filter((_, index) => (mask & (1 << index)) !== 0)
      seen.push(selected.join(','))
      const preview = await previewMaterials(selected)
      expect(preview.item_count).toBe(selected.length)
      const { snapshot, items } = await lockMaterialSnapshot(selected, preview.selection_sha256)
      const outline = buildSyntheticOutline(snapshot, items)
      const contentItems = outline.items.filter((item) => item.kind !== 'suggestion')
      expect(contentItems.length).toBeGreaterThan(0)
      for (const item of outline.items) {
        if (item.kind === 'suggestion') {
          expect(item.source_ids).toEqual([])
          continue
        }
        expect(item.source_ids.length).toBeGreaterThan(0)
        for (const sid of item.source_ids) {
          expect(selected.some((noteId) => sid.startsWith(`p-${noteId}-v1-`))).toBe(true)
        }
      }
      for (const noteId of selected) {
        expect(contentItems.some((item) => item.source_ids.some((sid) => sid.startsWith(`p-${noteId}-v1-`)))).toBe(true)
      }
      if (selected.includes('syn-note-4')) {
        expect(contentItems.some((item) => item.source_ids.includes('p-syn-note-4-v1-0'))).toBe(true)
      }
      for (const item of outline.items) item.checked = true
      const confirmation = await confirmSyntheticOutline(outline, snapshot)
      const result = await generateSyntheticVersions(outline, snapshot, confirmation)
      expect(result.versions).toHaveLength(2)
      const allText = result.versions.flatMap((v) => v.paragraphs.map((p) => p.text)).join('\n')
      if (selected.includes('syn-note-4')) {
        expect(allText).toContain('周六早上去买了菜')
        expect(result.used_note_ids).toContain('syn-note-4')
      } else {
        expect(allText).not.toContain('周六早上去买了菜')
      }
      expect(result.used_note_ids.sort()).toEqual([...selected].sort())
      expect(result.unselected_note_ids.sort()).toEqual(
        allIds.filter((id) => !selected.includes(id)).sort()
      )
      expect(result.unused_selected_note_ids).toEqual([])
      if (!selected.includes('syn-note-2')) {
        expect(contentItems.some((item) => item.source_ids.some((sid) => sid.includes('syn-note-2')))).toBe(false)
      }
    }
    expect(new Set(seen).size).toBe(15)
  })

  it('两版均使用确认后的修改提纲，保留意向不确定性且拒绝把意向写成决定', async () => {
    const selected = ['syn-note-1', 'syn-note-2', 'syn-note-3', 'syn-note-4']
    const preview = await previewMaterials(selected)
    const { snapshot, items } = await lockMaterialSnapshot(selected, preview.selection_sha256)
    const outline = buildSyntheticOutline(snapshot, items)
    for (const item of outline.items) item.checked = true
    const firstFact = outline.items.find((item) => item.kind === 'fact')
    const goal = outline.items.find((item) => item.kind === 'goal')
    expect(firstFact).toBeTruthy()
    expect(goal).toBeTruthy()
    if (!firstFact || !goal) throw new Error('missing synthetic outline item')
    firstFact.text = '合成用户确认后的修正提纲：复盘写完后心里踏实。'
    const revised = refreshOutlineDraft(outline.version + 1, outline.items)
    const confirmation = await confirmSyntheticOutline(revised, snapshot)
    const result = await generateSyntheticVersions(revised, snapshot, confirmation)
    for (const version of result.versions) {
      expect(version.paragraphs[0].text).toContain('合成用户确认后的修正提纲：复盘写完后心里踏实。')
      const goalParagraph = version.paragraphs.find((p) => p.source_ids.includes(goal.source_ids[0]))
      expect(goalParagraph?.text).toContain('还没有决定')
      expect(goalParagraph?.text).not.toMatch(/决定每周/)
    }

    goal.text = '决定每周三傍晚都去书店，不再犹豫。'
    const reversed = refreshOutlineDraft(revised.version + 1, revised.items)
    await expect(confirmSyntheticOutline(reversed, snapshot)).rejects.toMatchObject({ code: 'intention_reversed' })
    await expect(generateSyntheticVersions(reversed, snapshot, confirmation)).rejects.toMatchObject({
      code: 'outline_not_confirmed'
    })
  })

  it('来源失效后拒绝生成有效稿，旧来源不再返回原文', async () => {
    const selected = ['syn-note-1', 'syn-note-2', 'syn-note-3']
    const preview = await previewMaterials(selected)
    const { snapshot, items } = await lockMaterialSnapshot(selected, preview.selection_sha256)
    const outline = buildSyntheticOutline(snapshot, items)
    for (const item of outline.items) item.checked = true
    const confirmation = await confirmSyntheticOutline(outline, snapshot)
    invalidateMockSource('p-syn-note-2-v1-0')
    await expect(generateSyntheticVersions(outline, snapshot, confirmation)).rejects.toMatchObject({
      code: 'source_invalidated'
    })
    const unavailable = resolveMockSource('p-syn-note-2-v1-0')
    expect(unavailable?.available).toBe(false)
    expect(unavailable?.quote).toBe('')
  })

  it('区分已选但提纲未采用与未选择素材', async () => {
    const selected = ['syn-note-1', 'syn-note-2', 'syn-note-3']
    const preview = await previewMaterials(selected)
    const { snapshot, items } = await lockMaterialSnapshot(selected, preview.selection_sha256)
    const outline = buildSyntheticOutline(snapshot, items)
    const note1Items = outline.items.filter(
      (item) => item.kind === 'suggestion' || item.source_ids.every((sid) => sid.startsWith('p-syn-note-1-'))
    )
    for (const item of note1Items) item.checked = true
    const revised = refreshOutlineDraft(2, note1Items)
    const confirmation = await confirmSyntheticOutline(revised, snapshot)
    const result = await generateSyntheticVersions(revised, snapshot, confirmation)
    expect(result.used_note_ids).toEqual(['syn-note-1'])
    expect(result.unused_selected_note_ids.sort()).toEqual(['syn-note-2', 'syn-note-3'])
    expect(result.unselected_note_ids).toEqual(['syn-note-4'])
  })

  it('重置或账号切换后旧请求已过期，不再交付结果', async () => {
    const preview = await previewMaterials(['syn-note-1'])
    setMockLatency(20)
    const pendingPreview = previewMaterials(['syn-note-2'])
    const pendingLock = lockMaterialSnapshot(['syn-note-1'], preview.selection_sha256)
    resetMockCreationState()
    await expect(pendingPreview).rejects.toMatchObject({ code: 'stale_request' })
    await expect(pendingLock).rejects.toMatchObject({ code: 'stale_request' })
  })

  it('B1b 再次生成只追加新批次：人工版本、父子关系与 batch_id 全部保留', async () => {
    const preview = await previewMaterials(['syn-note-1', 'syn-note-2', 'syn-note-3'])
    const { snapshot, items } = await lockMaterialSnapshot(
      ['syn-note-1', 'syn-note-2', 'syn-note-3'],
      preview.selection_sha256
    )
    const outline = buildSyntheticOutline(snapshot, items)
    for (const item of outline.items) item.checked = true
    const confirmation = await confirmSyntheticOutline(outline, snapshot)

    const first = await generateSyntheticVersions(outline, snapshot, confirmation)
    expect(first.versions.map((v) => v.version)).toEqual([1, 2])
    expect(first.versions[0].batch_id).toBe(first.batch_id)
    expect(first.versions[1].batch_id).toBe(first.batch_id)

    // 人工保存 v3（父版本 v2），标题与正文不可被后续生成覆盖。
    const manual = await saveSyntheticVersion(2, 2, '人工保留标题', first.versions[1].paragraphs)
    expect(manual.version).toBe(3)
    expect(manual.parent_version).toBe(2)
    expect(manual.batch_id).toBe('manual-v3')

    // 再次生成：追加 v4/v5 新批次，而不是把版本库重置为 [1,2]。
    const second = await generateSyntheticVersions(outline, snapshot, confirmation)
    expect(second.versions.map((v) => v.version)).toEqual([4, 5])
    expect(second.batch_id).not.toBe(first.batch_id)

    const all = getMockVersions()
    expect(all.map((v) => v.version)).toEqual([1, 2, 3, 4, 5])
    const v1 = all.find((v) => v.version === 1)
    const v2 = all.find((v) => v.version === 2)
    const v3 = all.find((v) => v.version === 3)
    const v4 = all.find((v) => v.version === 4)
    const v5 = all.find((v) => v.version === 5)
    expect(v1?.batch_id).toBe(first.batch_id)
    expect(v2?.batch_id).toBe(first.batch_id)
    expect(v3?.title).toBe('人工保留标题')
    expect(v3?.variant).toBe('manual')
    expect(v3?.parent_version).toBe(2)
    expect(v4?.parent_version).toBeNull()
    expect(v5?.parent_version).toBe(4)
    expect(v4?.batch_id).toBe(second.batch_id)
    expect(v5?.batch_id).toBe(second.batch_id)
    // 旧版本内容仍可读且未被改写。
    expect(v1?.title).toBe(first.versions[0].title)
    expect(v1?.paragraphs).toHaveLength(first.versions[0].paragraphs.length)

    // 新批次之后仍可基于 v5 继续保存，版本号全局递增、父子链稳定。
    if (!v5) throw new Error('缺少新批次 v5')
    const v6 = await saveSyntheticVersion(5, 5, '基于新批次再保存', v5.paragraphs)
    expect(v6.version).toBe(6)
    expect(v6.parent_version).toBe(5)
    expect(getMockVersions().map((v) => v.version)).toEqual([1, 2, 3, 4, 5, 6])
  })

  it('B1b 保存请求在重置/账号切换后过期，不写入新会话版本库', async () => {
    const preview = await previewMaterials(['syn-note-1', 'syn-note-2', 'syn-note-3'])
    const { snapshot, items } = await lockMaterialSnapshot(
      ['syn-note-1', 'syn-note-2', 'syn-note-3'],
      preview.selection_sha256
    )
    const outline = buildSyntheticOutline(snapshot, items)
    for (const item of outline.items) item.checked = true
    const confirmation = await confirmSyntheticOutline(outline, snapshot)
    const { versions } = await generateSyntheticVersions(outline, snapshot, confirmation)

    setMockLatency(20)
    const pendingSave = saveSyntheticVersion(2, 2, '迟到保存', versions[1].paragraphs)
    resetMockCreationState()
    await expect(pendingSave).rejects.toMatchObject({ code: 'stale_request' })
    expect(getMockVersions()).toEqual([])
  })
})