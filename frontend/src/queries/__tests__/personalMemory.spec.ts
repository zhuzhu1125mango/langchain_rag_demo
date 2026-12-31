import { beforeEach, describe, expect, it, vi } from 'vitest'

const apiMock = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn()
}))

vi.mock('@/utils/axios', () => ({ api: apiMock }))

import {
  getMemoryItem,
  listMemoryItems,
  memoryStatement,
  memoryVersionNumber,
  pauseMemoryItem,
  resumeMemoryItem,
  withdrawMemoryItem
} from '../personalMemory'

describe('personalMemory query 模块（B2b-04 真实 API 形状）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('列表透传 status/limit/cursor 并归一化 items 与 next_cursor', async () => {
    apiMock.get.mockResolvedValue({
      items: [{ id: 'm1', status: 'active', current_version: { version: 1, statement: '偏好简洁' } }],
      next_cursor: 'cur-2'
    })
    const res = await listMemoryItems({ status: 'active', limit: 100, cursor: 'cur-1' })
    expect(apiMock.get).toHaveBeenCalledWith('/personal/memory/items', {
      params: { status: 'active', limit: 100, cursor: 'cur-1' }
    })
    expect(res.items).toHaveLength(1)
    expect(res.next_cursor).toBe('cur-2')
  })

  it('详情兼容扁平体与 {item} 包装，并把 versions[].sources 归一化到顶层', async () => {
    apiMock.get.mockResolvedValue({
      id: 'm1',
      status: 'active',
      current_version: { version: 2, statement: '最新陈述' },
      versions: [
        { version: 1, statement: '旧陈述', sources: [{ note_id: 'n-old' }] },
        {
          version: 2,
          statement: '最新陈述',
          sources: [{ note_id: 'n1', note_title: '合成笔记', lineage_status: 'needs_review' }]
        }
      ]
    })
    const item = await getMemoryItem('m1')
    expect(item.id).toBe('m1')
    expect(item.sources).toHaveLength(1)
    expect(item.sources?.[0]).toMatchObject({ note_id: 'n1', lineage_status: 'needs_review' })
    expect(memoryStatement(item)).toBe('最新陈述')
    expect(memoryVersionNumber(item)).toBe(2)
  })

  it('详情为 {item} 包装时正确解包', async () => {
    apiMock.get.mockResolvedValue({ item: { id: 'm9', status: 'paused', current_version: 3 } })
    const item = await getMemoryItem('m9')
    expect(item.id).toBe('m9')
    expect(memoryVersionNumber(item)).toBe(3)
  })

  it('暂停/恢复/撤回均带幂等键与 expected_version，撤回带 reason', async () => {
    apiMock.post.mockResolvedValue({ item: { id: 'm1', status: 'paused' } })
    await pauseMemoryItem('m1', { expectedVersion: 1 })
    expect(apiMock.post).toHaveBeenCalledWith(
      '/personal/memory/items/m1/pause',
      expect.objectContaining({ client_request_id: expect.stringContaining('mem-pause-'), expected_version: 1 })
    )

    apiMock.post.mockResolvedValue({ item: { id: 'm1', status: 'active' } })
    await resumeMemoryItem('m1', { expectedVersion: 2 })
    expect(apiMock.post).toHaveBeenCalledWith(
      '/personal/memory/items/m1/resume',
      expect.objectContaining({ expected_version: 2 })
    )

    apiMock.post.mockResolvedValue({ item: { id: 'm1', status: 'withdrawn' } })
    await withdrawMemoryItem('m1', { expectedVersion: 2, reason: 'user_requested' })
    expect(apiMock.post).toHaveBeenCalledWith(
      '/personal/memory/items/m1/withdraw',
      expect.objectContaining({ expected_version: 2, reason: 'user_requested' })
    )
  })

  it('current_version 为数字或对象时版本号/正文提取容错', () => {
    expect(memoryVersionNumber({ id: 'a', status: 'active', current_version: 4 })).toBe(4)
    expect(memoryVersionNumber({ id: 'b', status: 'active', current_version: { version: 5 } })).toBe(5)
    expect(memoryStatement({ id: 'c', status: 'active', current_version: null })).toContain('暂无正文')
  })
})
