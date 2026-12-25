import { describe, expect, it } from 'vitest'
import router from '@/router'

describe('路由：项目交接页（M2-03）', () => {
  it('/project-review 指向 ProjectReview 懒加载页面并设置标题', () => {
    const resolved = router.resolve('/project-review')
    expect(resolved.name).toBe('ProjectReview')
    expect(resolved.meta.title).toBe('项目交接')
    expect(resolved.matched).toHaveLength(1)
    expect(typeof resolved.matched[0].components?.default).toBe('function')
    expect(resolved.matched[0].meta.public).toBeUndefined()
  })
})
