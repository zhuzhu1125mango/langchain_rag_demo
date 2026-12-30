import { beforeEach, describe, expect, it, vi } from 'vitest'

const apiMock = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn()
}))

vi.mock('@/utils/axios', () => ({ api: apiMock }))

import {
  confirmWritingOutline,
  createMaterialSnapshot,
  createWriting,
  exportWriting,
  getWritingDetail,
  getWritingVersion,
  newClientRequestId,
  saveWritingOutline,
  saveWritingVersion
} from '../personalWritings'

describe('personalWritings query 模块', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('newClientRequestId 带前缀且唯一', () => {
    const a = newClientRequestId('outline')
    const b = newClientRequestId('outline')
    expect(a.startsWith('outline-')).toBe(true)
    expect(a).not.toBe(b)
  })

  it('创建快照携带选择指纹与 include_ids', async () => {
    apiMock.post.mockResolvedValue({ snapshot: { id: 'snap-1' } })
    await createMaterialSnapshot({
      client_request_id: 'snap-1',
      purpose: 'writing',
      selection_mode: 'include_ids',
      selection: { include_note_ids: ['n1', 'n2', 'n3'] },
      expected_selection_sha256: 'a'.repeat(64)
    })
    expect(apiMock.post).toHaveBeenCalledWith('/personal/materials/snapshots', expect.objectContaining({
      purpose: 'writing',
      selection_mode: 'include_ids',
      expected_selection_sha256: 'a'.repeat(64),
      selection: { include_note_ids: ['n1', 'n2', 'n3'] }
    }))
  })

  it('创建写作绑定快照', async () => {
    apiMock.post.mockResolvedValue({ writing: { id: 'w1' } })
    await createWriting({ client_request_id: 'w-req', snapshot_id: 'snap-1', title: 't' })
    expect(apiMock.post).toHaveBeenCalledWith('/personal/writings', {
      client_request_id: 'w-req',
      snapshot_id: 'snap-1',
      title: 't'
    })
  })

  it('保存提纲/定稿携带 expected_version 与段落', async () => {
    apiMock.post.mockResolvedValue({ version: { version: 2 } })
    await saveWritingOutline('w1', {
      client_request_id: 'o1',
      expected_version: 1,
      paragraphs: [{ paragraph_id: 'p1', role: 'paragraph', text: 'x' }]
    })
    expect(apiMock.post).toHaveBeenCalledWith('/personal/writings/w1/outline', expect.objectContaining({
      expected_version: 1,
      paragraphs: [{ paragraph_id: 'p1', role: 'paragraph', text: 'x' }]
    }))

    await saveWritingVersion('w1', {
      client_request_id: 'v1',
      expected_version: 2,
      paragraphs: [{ role: 'paragraph', text: 'manual' }]
    })
    expect(apiMock.post).toHaveBeenCalledWith('/personal/writings/w1/versions', expect.objectContaining({
      expected_version: 2
    }))
  })

  it('确认提纲走版本路径并带幂等键', async () => {
    apiMock.post.mockResolvedValue({ confirmation: { id: 'c1' } })
    await confirmWritingOutline('w1', 2, 'conf-1')
    expect(apiMock.post).toHaveBeenCalledWith('/personal/writings/w1/outline/2/confirm', {
      client_request_id: 'conf-1'
    })
  })

  it('详情/版本读取与导出 blob 参数正确', async () => {
    apiMock.get.mockResolvedValue({})
    await getWritingDetail('w1')
    expect(apiMock.get).toHaveBeenCalledWith('/personal/writings/w1')

    await getWritingVersion('w1', 3)
    expect(apiMock.get).toHaveBeenCalledWith('/personal/writings/w1/versions/3')

    await exportWriting('w1', 'markdown', 3)
    expect(apiMock.get).toHaveBeenCalledWith('/personal/writings/w1/export', {
      params: { format: 'markdown', version: 3 },
      responseType: 'blob',
      timeout: 120000
    })

    await exportWriting('w1', 'json')
    expect(apiMock.get).toHaveBeenCalledWith('/personal/writings/w1/export', {
      params: { format: 'json' },
      responseType: 'blob',
      timeout: 120000
    })
  })
})
