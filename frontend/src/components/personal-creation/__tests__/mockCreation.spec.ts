import { beforeEach, describe, expect, it } from 'vitest'
import {
  MockCreationError,
  addExtraMatchingNoteForCounterexample,
  buildSyntheticOutline,
  confirmSyntheticOutline,
  exportSyntheticVersion,
  generateSyntheticVersions,
  getSyntheticNotes,
  invalidateMockSource,
  lockMaterialSnapshot,
  previewMaterials,
  refreshOutlineDraft,
  resetMockCreationState,
  resolveMockSource,
  saveSyntheticVersion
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
})