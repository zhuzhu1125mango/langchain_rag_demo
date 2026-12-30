/**
 * B1 合成数据创作契约 mock。
 *
 * - 全部笔记、提纲、草稿与来源均为合成夹具，不调用任何真实 API/模型，不写数据库；
 * - 接口形状对齐 A1/B2a 设计契约，便于后续替换为真实 query/service；
 * - 保留可注入的过期指纹、来源失效、模型不可用与延迟，用于反例测试。
 */

export type CreationStep = 'materials' | 'outline' | 'compare' | 'edit'

export interface SyntheticNote {
  id: string
  title: string
  body: string
  event_time: string
  timezone: string
  tags: string[]
  version: number
}

export interface SnapshotParagraph {
  paragraph_id: string
  paragraph_index: number
  char_start: number
  char_end: number
  quote_hash: string
  quote: string
}

export interface SnapshotItem {
  item_index: number
  note_id: string
  note_version: number
  valid: boolean
  title: string
  event_time: string
  event_timezone: string
  paragraphs: SnapshotParagraph[]
}

export interface MaterialSnapshot {
  id: string
  purpose: 'writing'
  selection_mode: 'include_ids'
  selection_sha256: string
  snapshot_sha256: string
  item_count: number
  created_at: string
  validity: { valid: boolean; invalid_items: Array<{ note_id: string; reason: string }> }
  simulated: true
  persisted: false
}

export interface OutlineItem {
  id: string
  text: string
  kind: 'fact' | 'goal' | 'suggestion'
  checked: boolean
  relation: 'quote' | 'suggestion' | 'none'
  source_ids: string[]
}

export interface OutlineDraft {
  version: number
  items: OutlineItem[]
  sha256: string
  simulated: true
  persisted: false
}

export interface OutlineConfirmation {
  outline_version: number
  outline_sha256: string
  snapshot_sha256: string
  confirmed_at: string
  simulated: true
  persisted: false
}

export interface DraftParagraph {
  id: string
  paragraph_index: number
  text: string
  source_ids: string[]
}

export interface WritingVersion {
  version: number
  variant: 'original' | 'prose' | 'manual'
  title: string
  paragraphs: DraftParagraph[]
  parent_version: number | null
  /** 生成批次 ID；人工保存版本使用独立的 manual-vN 批次标识。 */
  batch_id: string
  created_at: string
  simulated: true
  persisted: false
}

export interface SourceInfo {
  paragraph_id: string
  note_id: string
  note_version: number
  note_title: string
  event_time: string
  char_start: number
  char_end: number
  quote_hash: string
  quote: string
  available: boolean
  reason?: string
  relation: 'quote'
}

export interface GenerationResult {
  batch_id: string
  status: 'completed' | 'invalidated'
  versions: WritingVersion[]
  used_note_ids: string[]
  unused_selected_note_ids: string[]
  unselected_note_ids: string[]
  simulated: true
  persisted: false
}

export class MockCreationError extends Error {
  code: string
  constructor(code: string, message: string) {
    super(message)
    this.name = 'MockCreationError'
    this.code = code
  }
}

const SYNTHETIC_NOTES: SyntheticNote[] = [
  {
    id: 'syn-note-1',
    title: '周日夜里',
    body: '周日夜里，我把这一周的项目复盘写完了。窗外风很大，但心里踏实了一些。\n\n我一直在想把每周三的傍晚空出来，去书店坐一会儿。',
    event_time: '2026-12-27T23:40:00+08:00',
    timezone: 'Asia/Shanghai',
    tags: ['周记', '复盘'],
    version: 1
  },
  {
    id: 'syn-note-2',
    title: '周三的书店',
    body: '上周三傍晚，我去了街角书店。买了一本诗集，没看成书，倒是在窗边坐了一小时。',
    event_time: '2026-12-24T20:10:00+08:00',
    timezone: 'Asia/Shanghai',
    tags: ['生活'],
    version: 1
  },
  {
    id: 'syn-note-3',
    title: '这周的三个修复',
    body: '这周我完成了三个小修复，也承认自己有点急。',
    event_time: '2026-12-26T18:30:00+08:00',
    timezone: 'Asia/Shanghai',
    tags: ['工作'],
    version: 1
  },
  {
    id: 'syn-note-4',
    title: '周末买菜',
    body: '周六早上去买了菜，午睡了半小时。',
    event_time: '2026-12-28T09:15:00+08:00',
    timezone: 'Asia/Shanghai',
    tags: ['生活'],
    version: 1
  }
]

const EXTRA_NOTE: SyntheticNote = {
  id: 'syn-note-5',
  title: '新补记：周三',
  body: '又想起周三傍晚的书店，窗外有一点风。',
  event_time: '2026-12-29T19:00:00+08:00',
  timezone: 'Asia/Shanghai',
  tags: ['周记'],
  version: 1
}

let extraNoteAdded = false
let latencyMs = 0
let snapshotState: { snapshot: MaterialSnapshot; items: SnapshotItem[] } | null = null
const unavailableParagraphs = new Set<string>()
let versionCounter = 0
let versionStore: WritingVersion[] = []
let batchSequence = 0
let stateEpoch = 0
let outlineMutationEpoch = 0

function wait(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

async function maybeDelay(): Promise<void> {
  if (latencyMs > 0) await wait(latencyMs)
}

function ensureEpoch(expected: number): void {
  if (expected !== stateEpoch) {
    throw new MockCreationError('stale_request', '账号或创作上下文已切换，旧请求结果已丢弃')
  }
}

export function getMockStateEpoch(): number {
  return stateEpoch
}

export function setMockLatency(ms: number): void {
  latencyMs = Math.max(0, ms)
}

export function resetMockCreationState(): void {
  stateEpoch += 1
  outlineMutationEpoch += 1
  extraNoteAdded = false
  latencyMs = 0
  snapshotState = null
  unavailableParagraphs.clear()
  versionCounter = 0
  versionStore = []
  batchSequence = 0
}

/** 仅用于反例：预览后新增匹配素材，使旧指纹失效。 */
export function addExtraMatchingNoteForCounterexample(): void {
  extraNoteAdded = true
}

/** 仅用于反例：模拟源段落被删除/失效。 */
export function invalidateMockSource(paragraphId: string): void {
  unavailableParagraphs.add(paragraphId)
}

export function getSyntheticNotes(): SyntheticNote[] {
  return (extraNoteAdded ? [...SYNTHETIC_NOTES, EXTRA_NOTE] : [...SYNTHETIC_NOTES]).map((n) => ({
    ...n,
    tags: [...n.tags]
  }))
}

function stableHash(input: string): string {
  let h1 = 0x811c9dc5
  let h2 = 0x9e3779b9
  let h3 = 0x85ebca6b
  let h4 = 0xc2b2ae35
  for (let i = 0; i < input.length; i += 1) {
    const c = input.charCodeAt(i)
    h1 = Math.imul(h1 ^ c, 0x01000193)
    h2 = Math.imul(h2 ^ c, 0x27d4eb2f)
    h3 = Math.imul(h3 ^ c, 0x165667b1)
    h4 = Math.imul(h4 ^ c, 0x9e3779b1)
  }
  const parts = [h1, h2, h3, h4].map((n) => (n >>> 0).toString(16).padStart(8, '0'))
  return (parts.join('') + parts.join('') + parts.join('') + parts.join('')).slice(0, 64)
}

function splitParagraphs(body: string): Array<{ start: number; end: number; quote: string; hash: string }> {
  const lines = body.split(/\r?\n/)
  const groups: string[][] = []
  let current: string[] = []
  let cursor = 0
  const starts: number[] = []
  let currentStart = 0
  for (const line of lines) {
    const lineStart = cursor
    cursor += line.length + 1
    if (!line.trim()) {
      if (current.length) {
        groups.push(current)
        starts.push(currentStart)
        current = []
      }
      continue
    }
    if (!current.length) currentStart = lineStart
    current.push(line)
  }
  if (current.length) {
    groups.push(current)
    starts.push(currentStart)
  }
  return groups.map((group, index) => {
    const raw = group.join('\n')
    const quote = raw.trim()
    const leading = raw.length - raw.trimStart().length
    const start = (starts[index] ?? 0) + leading
    return { start, end: start + quote.length, quote, hash: stableHash(quote.replace(/\r\n/g, '\n').trim()) }
  })
}

function paragraphId(noteId: string, version: number, paragraphIndex: number): string {
  return `p-${noteId}-v${version}-${paragraphIndex}`
}

function buildSnapshotItems(selectedIds: string[]): SnapshotItem[] {
  const notes = getSyntheticNotes()
  const items: SnapshotItem[] = []
  let itemIndex = 0
  for (const note of notes) {
    if (!selectedIds.includes(note.id)) continue
    const paragraphs = splitParagraphs(note.body).map((p, index) => ({
      paragraph_id: paragraphId(note.id, note.version, index),
      paragraph_index: index,
      char_start: p.start,
      char_end: p.end,
      quote_hash: p.hash,
      quote: p.quote
    }))
    items.push({
      item_index: itemIndex,
      note_id: note.id,
      note_version: note.version,
      valid: true,
      title: note.title,
      event_time: note.event_time,
      event_timezone: note.timezone,
      paragraphs
    })
    itemIndex += 1
  }
  return items
}

export interface MaterialPreview {
  mode: 'material_preview'
  selection_mode: 'include_ids'
  selected_ids: string[]
  selection_sha256: string
  item_count: number
  items: Array<{ note_id: string; title: string; version: number; event_time: string; tags: string[] }>
  simulated: true
}

export function computePreview(selectedIds: string[]): MaterialPreview {
  const normalized = [...selectedIds].sort()
  const items = buildSnapshotItems(normalized)
  const canonical = items.map((item) => ({
    note_id: item.note_id,
    version: item.note_version,
    event_time: item.event_time,
    title: item.title,
    paragraphs: item.paragraphs.map((p) => ({ index: p.paragraph_index, hash: p.quote_hash }))
  }))
  // 预览指纹覆盖“当前可选素材池”的变化：即使新素材尚未勾选，新增匹配笔记也会让旧指纹失效。
  const poolRevision = extraNoteAdded
    ? [{ note_id: EXTRA_NOTE.id, version: EXTRA_NOTE.version, body_hash: stableHash(EXTRA_NOTE.body) }]
    : []
  const sha = stableHash(JSON.stringify({ canonical, poolRevision }))
  return {
    mode: 'material_preview',
    selection_mode: 'include_ids',
    selected_ids: normalized,
    selection_sha256: sha,
    item_count: items.length,
    items: items.map((item) => ({
      note_id: item.note_id,
      title: item.title,
      version: item.note_version,
      event_time: item.event_time,
      tags: getSyntheticNotes().find((n) => n.id === item.note_id)?.tags || []
    })),
    simulated: true
  }
}

export async function previewMaterials(selectedIds: string[]): Promise<MaterialPreview> {
  const epoch = stateEpoch
  await maybeDelay()
  ensureEpoch(epoch)
  return computePreview(selectedIds)
}

export async function lockMaterialSnapshot(
  selectedIds: string[],
  expectedSelectionSha256: string
): Promise<{ snapshot: MaterialSnapshot; items: SnapshotItem[] }> {
  const epoch = stateEpoch
  await maybeDelay()
  ensureEpoch(epoch)
  if (!selectedIds.length) {
    throw new MockCreationError('empty_selection', '至少选择一条素材，不能静默扩为整库')
  }
  const current = computePreview(selectedIds)
  if (current.selection_sha256 !== expectedSelectionSha256) {
    throw new MockCreationError('selection_changed', '素材自预览后已发生变化，请重新预览确认')
  }
  const items = buildSnapshotItems([...selectedIds].sort())
  const snapshotSha = stableHash(
    JSON.stringify(
      items.map((it) => ({
        note_id: it.note_id,
        note_version: it.note_version,
        paragraphs: it.paragraphs.map((p) => ({
          paragraph_id: p.paragraph_id,
          paragraph_index: p.paragraph_index,
          char_start: p.char_start,
          char_end: p.char_end,
          quote_hash: p.quote_hash
        }))
      }))
    )
  )
  const snapshot: MaterialSnapshot = {
    id: `syn-snapshot-${stableHash(current.selection_sha256 + snapshotSha).slice(0, 8)}`,
    purpose: 'writing',
    selection_mode: 'include_ids',
    selection_sha256: current.selection_sha256,
    snapshot_sha256: snapshotSha,
    item_count: items.length,
    created_at: new Date().toISOString(),
    validity: { valid: true, invalid_items: [] },
    simulated: true,
    persisted: false
  }
  snapshotState = { snapshot, items }
  return {
    snapshot,
    items: items.map((item) => ({
      ...item,
      paragraphs: item.paragraphs.map((p) => ({ ...p }))
    }))
  }
}

const UNCERTAIN_GOAL_RE = /(尚未决定|还没有决定|还没决定|没有决定|未决定|仍是意向|只是想法|意向)/
const POSITIVE_DECISION_RE = /决定/

function assertsDecision(text: string): boolean {
  const withoutNegated = text.replace(/(尚未|还没有|还没|没有|未|不)决定/g, '')
  return POSITIVE_DECISION_RE.test(withoutNegated)
}

function syntheticOutlineForParagraph(
  item: SnapshotItem,
  paragraphIndex: number,
  paragraph: SnapshotParagraph
): { text: string; kind: 'fact' | 'goal' } {
  const key = `${item.note_id}:${paragraphIndex}`
  const known: Record<string, { text: string; kind: 'fact' | 'goal' }> = {
    'syn-note-1:0': { text: '周日夜里写完了本周的项目复盘，心里踏实了一些。', kind: 'fact' },
    'syn-note-1:1': {
      text: '一直想把每周三的傍晚空出来，去书店坐一会儿（这是意向，还没有决定）。',
      kind: 'goal'
    },
    'syn-note-2:0': { text: '上周三傍晚去了街角书店，在窗边坐了一小时。', kind: 'fact' },
    'syn-note-3:0': { text: '这周完成了三个小修复，也承认自己有点急。', kind: 'fact' },
    'syn-note-4:0': { text: '周六早上去买了菜，午睡了半小时。', kind: 'fact' },
    'syn-note-5:0': { text: '又想起周三傍晚的书店，窗外有一点风。', kind: 'fact' }
  }
  if (known[key]) return known[key]
  const quote = paragraph.quote.trim().replace(/\s+/g, ' ')
  const isGoal = /(想把|一直想|意向|打算|希望能)/.test(quote)
  if (isGoal) {
    return {
      text: UNCERTAIN_GOAL_RE.test(quote) ? quote : `${quote}（这是意向，还没有决定）`,
      kind: 'goal'
    }
  }
  return {
    text: quote.length > 80 ? `${quote.slice(0, 80)}…` : quote,
    kind: 'fact'
  }
}

export function buildSyntheticOutline(snapshot: MaterialSnapshot, items: SnapshotItem[]): OutlineDraft {
  if (!snapshotState || snapshotState.snapshot.snapshot_sha256 !== snapshot.snapshot_sha256) {
    throw new MockCreationError('source_invalidated', '素材快照已失效或已切换，请重新选择素材')
  }
  if (!items.length) {
    throw new MockCreationError('empty_selection', '当前快照没有可用素材')
  }
  const sortedItems = [...items].sort((a, b) => a.item_index - b.item_index)
  const content: OutlineItem[] = []
  for (const item of sortedItems) {
    for (const paragraph of item.paragraphs) {
      const derived = syntheticOutlineForParagraph(item, paragraph.paragraph_index, paragraph)
      content.push({
        id: `o${content.length + 1}`,
        text: derived.text,
        kind: derived.kind,
        checked: false,
        relation: 'quote',
        source_ids: [paragraph.paragraph_id]
      })
    }
  }
  if (!content.length) {
    throw new MockCreationError('empty_selection', '所选素材没有可生成提纲的段落')
  }
  const firstTitle = sortedItems[0]?.title || '合成素材'
  content.push({
    id: `o${content.length + 1}`,
    text: `可以把「${firstTitle}」里的具体场景与当时的心情放在一起写。`,
    kind: 'suggestion',
    checked: false,
    relation: 'suggestion',
    source_ids: []
  })
  const outline = {
    version: 1,
    items: content,
    sha256: '',
    simulated: true as const,
    persisted: false as const
  }
  outline.sha256 = stableHash(JSON.stringify(content.map(({ id, text, kind, source_ids }) => ({ id, text, kind, source_ids }))))
  return outline
}

function outlineSha(items: OutlineItem[]): string {
  return stableHash(JSON.stringify(items.map(({ id, text, kind, source_ids }) => ({ id, text, kind, source_ids }))))
}

export function refreshOutlineDraft(version: number, items: OutlineItem[]): OutlineDraft {
  outlineMutationEpoch += 1
  return { version, items, sha256: outlineSha(items), simulated: true, persisted: false }
}

function snapshotSourceMap(items: SnapshotItem[]): Map<string, { item: SnapshotItem; paragraph: SnapshotParagraph }> {
  const map = new Map<string, { item: SnapshotItem; paragraph: SnapshotParagraph }>()
  for (const item of items) {
    if (!item.valid) continue
    for (const paragraph of item.paragraphs) {
      map.set(paragraph.paragraph_id, { item, paragraph })
    }
  }
  return map
}

function validateOutlineUsable(outline: OutlineDraft, snapshot: MaterialSnapshot): Map<string, { item: SnapshotItem; paragraph: SnapshotParagraph }> {
  if (!snapshotState || snapshotState.snapshot.snapshot_sha256 !== snapshot.snapshot_sha256) {
    throw new MockCreationError('source_invalidated', '素材来源已失效或快照已切换，请重新选择素材并确认提纲')
  }
  if (!snapshot.validity.valid || !snapshotState.snapshot.validity.valid) {
    throw new MockCreationError('source_invalidated', '素材来源已失效，请重新选择素材并确认提纲')
  }
  const sourceMap = snapshotSourceMap(snapshotState.items)
  for (const item of outline.items) {
    if (!item.checked) {
      throw new MockCreationError('outline_unconfirmed', '仍有提纲点未核对确认')
    }
    if ((item.kind === 'fact' || item.kind === 'goal') && item.source_ids.length === 0) {
      throw new MockCreationError('unverified_outline_item', '事实/意向提纲点必须关联来源，无来源内容只能作为创作建议')
    }
    if (item.kind === 'goal' && assertsDecision(item.text)) {
      throw new MockCreationError('intention_reversed', '意向提纲点不能写成已经决定，请保留不确定表述')
    }
    for (const sourceId of item.source_ids) {
      if (!sourceMap.has(sourceId) || unavailableParagraphs.has(sourceId)) {
        throw new MockCreationError('source_invalidated', '提纲引用的来源段落已失效，请重新确认提纲')
      }
    }
  }
  return sourceMap
}

export async function confirmSyntheticOutline(
  outline: OutlineDraft,
  snapshot: MaterialSnapshot
): Promise<OutlineConfirmation> {
  const epoch = stateEpoch
  const outlineEpoch = outlineMutationEpoch
  await maybeDelay()
  ensureEpoch(epoch)
  if (outlineEpoch !== outlineMutationEpoch) {
    throw new MockCreationError('outline_modified', '提纲在确认期间已修改，请重新确认')
  }
  if (outline.sha256 !== outlineSha(outline.items)) {
    throw new MockCreationError('outline_modified', '提纲内容与摘要不一致，请刷新后重新确认')
  }
  validateOutlineUsable(outline, snapshot)
  return {
    outline_version: outline.version,
    outline_sha256: outline.sha256,
    snapshot_sha256: snapshot.snapshot_sha256,
    confirmed_at: new Date().toISOString(),
    simulated: true,
    persisted: false
  }
}

export function isConfirmationCurrent(
  confirmation: OutlineConfirmation | null,
  outline: OutlineDraft,
  snapshot: MaterialSnapshot
): boolean {
  return (
    !!confirmation &&
    outline.sha256 === outlineSha(outline.items) &&
    confirmation.outline_version === outline.version &&
    confirmation.outline_sha256 === outline.sha256 &&
    confirmation.snapshot_sha256 === snapshot.snapshot_sha256
  )
}

function derivedVariantText(item: OutlineItem, variant: 'original' | 'prose'): string {
  let text = item.text.trim()
  if (item.kind === 'goal') {
    if (assertsDecision(text)) {
      throw new MockCreationError('intention_reversed', '意向提纲点不能写成已经决定，请保留不确定表述')
    }
    if (!UNCERTAIN_GOAL_RE.test(text)) {
      text = `${text}（这只是想法，还没有决定）`
    }
    return variant === 'original' ? text : `我还想着：${text}`
  }
  if (item.kind === 'suggestion') {
    return text
  }
  return variant === 'original' ? text : `换个说法，${text}`
}

export async function generateSyntheticVersions(
  outline: OutlineDraft,
  snapshot: MaterialSnapshot,
  confirmation: OutlineConfirmation | null,
  options: { modelUnavailable?: boolean } = {}
): Promise<GenerationResult> {
  const epoch = stateEpoch
  const outlineEpoch = outlineMutationEpoch
  await maybeDelay()
  ensureEpoch(epoch)
  if (outlineEpoch !== outlineMutationEpoch) {
    throw new MockCreationError('outline_not_confirmed', '提纲已修改，旧确认已失效，请重新确认后再生成')
  }
  if (options.modelUnavailable) {
    throw new MockCreationError('model_unavailable', '本地模型暂不可用，提纲与编辑内容已保留')
  }
  if (!isConfirmationCurrent(confirmation, outline, snapshot)) {
    throw new MockCreationError('outline_not_confirmed', '提纲已修改或尚未确认，请重新确认后再生成')
  }
  if (!snapshotState || snapshotState.snapshot.snapshot_sha256 !== snapshot.snapshot_sha256) {
    throw new MockCreationError('stale_request', '素材快照已切换，请重新确认后再生成')
  }
  if (!snapshot.validity.valid) {
    throw new MockCreationError('source_invalidated', '素材来源已失效，请重新选择素材并确认提纲')
  }
  const sourceMap = validateOutlineUsable(outline, snapshot)
  const confirmedItems = outline.items
    .filter((item) => item.checked)
    .sort((a, b) => Number(a.id.replace(/^o/, '')) - Number(b.id.replace(/^o/, '')))
  const buildParagraphs = (variant: 'original' | 'prose'): DraftParagraph[] =>
    confirmedItems.map((item, idx) => ({
      id: `para-${idx + 1}-${stableHash(`${variant}-${item.text}`).slice(0, 6)}`,
      paragraph_index: idx,
      text: derivedVariantText(item, variant),
      source_ids: item.source_ids.filter((sourceId) => sourceMap.has(sourceId))
    }))

  const originalParagraphs = buildParagraphs('original')
  const proseParagraphs = buildParagraphs('prose')
  if (!originalParagraphs.length || !proseParagraphs.length) {
    throw new MockCreationError('source_invalidated', '当前快照缺少可用来源，无法生成')
  }
  const selectedNoteIds = [...new Set(snapshotState.items.map((item) => item.note_id))]
  const usedIds = new Set<string>()
  for (const paragraph of originalParagraphs) {
    for (const sourceId of paragraph.source_ids) {
      const entry = sourceMap.get(sourceId)
      if (entry) usedIds.add(entry.item.note_id)
    }
  }
  const usedNoteIds = selectedNoteIds.filter((id) => usedIds.has(id))
  const unusedSelectedNoteIds = selectedNoteIds.filter((id) => !usedIds.has(id))
  const unselectedNoteIds = getSyntheticNotes()
    .map((note) => note.id)
    .filter((id) => !selectedNoteIds.includes(id))
  const now = new Date().toISOString()
  const firstTitle = snapshotState.items[0]?.title || '合成素材'
  const title = `合成创作：${firstTitle}`
  // B1b：再次生成只追加新批次，版本号在全局单调递增；不得重置 versionStore，
  // 否则已保存的人工版本及其父子关系会被抹掉。
  batchSequence += 1
  const firstVersionNumber = versionCounter + 1
  const secondVersionNumber = firstVersionNumber + 1
  const batchId = `syn-batch-${String(batchSequence).padStart(3, '0')}-${stableHash(
    now + snapshot.snapshot_sha256 + String(firstVersionNumber)
  ).slice(0, 10)}`
  const v1: WritingVersion = {
    version: firstVersionNumber,
    variant: 'original',
    title,
    paragraphs: originalParagraphs,
    parent_version: null,
    batch_id: batchId,
    created_at: now,
    simulated: true,
    persisted: false
  }
  const v2: WritingVersion = {
    version: secondVersionNumber,
    variant: 'prose',
    title,
    paragraphs: proseParagraphs,
    parent_version: firstVersionNumber,
    batch_id: batchId,
    created_at: now,
    simulated: true,
    persisted: false
  }
  versionCounter = secondVersionNumber
  versionStore = [...versionStore, v1, v2]
  return {
    batch_id: batchId,
    status: 'completed',
    versions: [v1, v2],
    used_note_ids: usedNoteIds,
    unused_selected_note_ids: unusedSelectedNoteIds,
    unselected_note_ids: unselectedNoteIds,
    simulated: true,
    persisted: false
  }
}

export function resolveMockSource(paragraphId: string): SourceInfo | null {
  if (!snapshotState) return null
  if (unavailableParagraphs.has(paragraphId)) {
    for (const item of snapshotState.items) {
      const paragraph = item.paragraphs.find((p) => p.paragraph_id === paragraphId)
      if (paragraph) {
        return {
          paragraph_id: paragraphId,
          note_id: item.note_id,
          note_version: item.note_version,
          note_title: item.title,
          event_time: item.event_time,
          char_start: paragraph.char_start,
          char_end: paragraph.char_end,
          quote_hash: paragraph.quote_hash,
          quote: '',
          available: false,
          reason: 'source_deleted',
          relation: 'quote'
        }
      }
    }
  }
  for (const item of snapshotState.items) {
    const paragraph = item.paragraphs.find((p) => p.paragraph_id === paragraphId)
    if (!paragraph) continue
    return {
      paragraph_id: paragraph.paragraph_id,
      note_id: item.note_id,
      note_version: item.note_version,
      note_title: item.title,
      event_time: item.event_time,
      char_start: paragraph.char_start,
      char_end: paragraph.char_end,
      quote_hash: paragraph.quote_hash,
      quote: paragraph.quote,
      available: true,
      relation: 'quote'
    }
  }
  return null
}

export async function saveSyntheticVersion(
  parentVersion: number,
  expectedCurrentVersion: number,
  title: string,
  paragraphs: DraftParagraph[]
): Promise<WritingVersion> {
  const epoch = stateEpoch
  await maybeDelay()
  ensureEpoch(epoch)
  if (expectedCurrentVersion !== versionCounter) {
    throw new MockCreationError('version_conflict', `当前已是 v${versionCounter}，请基于最新版本保存`)
  }
  if (!paragraphs.some((p) => p.text.trim())) {
    throw new MockCreationError('empty_content', '正文不能为空')
  }
  versionCounter += 1
  const saved: WritingVersion = {
    version: versionCounter,
    variant: 'manual',
    title: title.trim() || '未命名文章',
    paragraphs: paragraphs.map((p, idx) => ({
      id: `para-${idx + 1}-${stableHash(p.text).slice(0, 6)}`,
      paragraph_index: idx,
      text: p.text,
      source_ids: [...p.source_ids]
    })),
    parent_version: parentVersion,
    batch_id: `manual-v${versionCounter}`,
    created_at: new Date().toISOString(),
    simulated: true,
    persisted: false
  }
  versionStore = [...versionStore, saved]
  return saved
}

export function getMockVersions(): WritingVersion[] {
  return versionStore.map((v) => ({ ...v, paragraphs: v.paragraphs.map((p) => ({ ...p })) }))
}

export function exportSyntheticVersion(version: WritingVersion, format: 'markdown' | 'json'): string {
  if (format === 'json') {
    return JSON.stringify(
      {
        format: 'json',
        simulated: true,
        persisted: false,
        version: version.version,
        variant: version.variant,
        title: version.title,
        paragraphs: version.paragraphs,
        source_ids: version.paragraphs.flatMap((p) => p.source_ids)
      },
      null,
      2
    )
  }
  const body = version.paragraphs.map((p) => p.text).join('\n\n')
  const refs = [...new Set(version.paragraphs.flatMap((p) => p.source_ids))]
  return `# ${version.title}\n\n> 合成数据演示稿 · 非真实个人数据\n\n${body}\n\n## 来源附录\n\n${refs.map((id) => `- ${id}`).join('\n')}\n`
}