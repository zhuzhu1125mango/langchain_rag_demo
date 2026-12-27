/**
 * 视觉归档防覆盖与历史基线保护回归（纯文件系统行为，不依赖真实后端/模型）。
 */
import { expect, test } from '@playwright/test'
import { createHash } from 'node:crypto'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import {
  FIXTURE_TIME_ISO,
  commitArchiveScope,
  createRunIdentity,
  resolveArchiveBaseRoot,
  resolveArchivePlan,
} from './visual-archive'

function sha256(filePath: string): string {
  return createHash('sha256').update(readFileSync(filePath)).digest('hex')
}

function makeTempDir(): string {
  return mkdtempSync(path.join(os.tmpdir(), 'zhilan-vis-guard-'))
}

test('普通 E2E 只写 testInfo.outputPath，忽略任务标签，禁止旧输出目录变量', async () => {
  const tmp = makeTempDir()
  try {
    const fakeRepo = path.join(tmp, 'repo')
    const testOut = path.join(tmp, 'test-results', 'case-1')
    mkdirSync(path.join(fakeRepo, '.local', 'project-assistant', 'ui', 'vis-4a-before'), { recursive: true })
    const sentinel = path.join(fakeRepo, '.local', 'project-assistant', 'ui', 'vis-4a-before', 'metrics.json')
    writeFileSync(sentinel, '{"sentinel":true}', 'utf-8')
    const beforeHash = sha256(sentinel)

    // 默认及仅设 UI_VISUAL_PHASE 时，都仍落 testInfo.outputPath
    for (const env of [{}, { UI_VISUAL_PHASE: 'vis-4a-before' }]) {
      const plan = resolveArchivePlan({
        repoRoot: fakeRepo,
        scope: ['visual-baseline', 'light', 'desktop'],
        testOutputDir: testOut,
        env,
      })
      expect(plan.mode).toBe('test-output')
      expect(plan.dir).toBe(testOut)
      const result = commitArchiveScope({
        plan,
        sourceDir: testOut,
        relativeFiles: [],
        metadata: {},
      })
      expect(result.archived).toBe(false)
    }
    expect(sha256(sentinel)).toBe(beforeHash)

    // 旧 UI_VISUAL_OUT / UI_SYSTEM_OUT 无论是否开归档都直接拒绝
    expect(() =>
      resolveArchivePlan({
        repoRoot: fakeRepo,
        scope: ['a'],
        testOutputDir: testOut,
        env: { UI_VISUAL_OUT: path.join(fakeRepo, '.local', 'project-assistant', 'ui', 'vis-4a-before') },
      })
    ).toThrow(/UI_VISUAL_OUT 已禁用/)
    expect(() =>
      resolveArchivePlan({
        repoRoot: fakeRepo,
        scope: ['a'],
        testOutputDir: testOut,
        env: { UI_VISUAL_ARCHIVE: '1', UI_SYSTEM_OUT: 'somewhere' },
      })
    ).toThrow(/UI_SYSTEM_OUT 已禁用/)

    // scope 路径穿越拒绝
    expect(() =>
      resolveArchivePlan({ repoRoot: fakeRepo, scope: ['..'], testOutputDir: testOut, env: {} })
    ).toThrow(/非法归档 scope/)
    expect(sha256(sentinel)).toBe(beforeHash)
  } finally {
    rmSync(tmp, { recursive: true, force: true })
  }
})

test('归档目录按任务/提交号/真实时间/runId 命名，禁止指向受保护历史目录', async () => {
  const tmp = makeTempDir()
  try {
    const fakeRepo = path.join(tmp, 'repo')
    const legacyUi = path.join(fakeRepo, '.local', 'project-assistant', 'ui')
    const identity = createRunIdentity({
      task: 'VIS 4B Review',
      gitCommit: '195004e29647ecb7c76cbb1e3c544c586c6b7bc9',
      startedAt: new Date('2026-12-27T04:05:06.789Z'),
      runId: 'ab12cd34',
    })
    expect(identity.dirName).toBe('vis-4b-review--195004e29647--20261227T040506789Z--ab12cd34')

    for (const badRoot of [
      path.join(legacyUi, 'vis-4a-before'),
      path.join(legacyUi, 'vis-4b-after'),
      path.join(legacyUi, 'vis-4b-compare', 'nested'),
    ]) {
      expect(() => resolveArchiveBaseRoot(fakeRepo, { UI_VISUAL_ARCHIVE_ROOT: badRoot })).toThrow(/受保护/)
    }
    expect(() => resolveArchiveBaseRoot(fakeRepo, { UI_VISUAL_ARCHIVE_ROOT: 'relative/dir' })).toThrow(/绝对路径/)

    const defaultRoot = resolveArchiveBaseRoot(fakeRepo, {})
    expect(defaultRoot.endsWith(path.join('ui', 'archives'))).toBe(true)
  } finally {
    rmSync(tmp, { recursive: true, force: true })
  }
})

test('正式归档元数据区分 capturedAt 与 fixtureTime 并记录完整环境', async () => {
  const tmp = makeTempDir()
  try {
    const fakeRepo = path.join(tmp, 'repo')
    const outDir = path.join(tmp, 'out')
    mkdirSync(outDir, { recursive: true })
    writeFileSync(path.join(outDir, 'shot.png'), 'fake-png-bytes', 'utf-8')
    const identity = createRunIdentity({
      task: 'vis-4b-after',
      gitCommit: '195004e29647ecb7c76cbb1e3c544c586c6b7bc9',
      startedAt: new Date(),
      runId: 'meta001',
    })
    const plan = resolveArchivePlan({
      repoRoot: fakeRepo,
      scope: ['visual-baseline', 'dark', 'mobile'],
      testOutputDir: outDir,
      env: { UI_VISUAL_ARCHIVE: '1', UI_VISUAL_ARCHIVE_ROOT: path.join(tmp, 'archives') },
      identity,
    })
    const beforeWrite = Date.now()
    const res = commitArchiveScope({
      plan,
      sourceDir: outDir,
      relativeFiles: ['shot.png'],
      metadata: {
        kind: 'visual-baseline',
        theme: 'dark',
        environment: { browser: '156.0', node: 'v24.22.3', pnpm: '10.34.10', viewport: { width: 390, height: 844 } },
        git: { commit: identity.gitCommit, short: identity.gitCommitShort },
        // 即使调用方误传 fixtureTime/capturedAt 也不能伪造
        fixtureTime: '2099-01-01T00:00:00Z',
        capturedAt: '2099-01-01T00:00:00Z',
      },
    })
    expect(res.archived).toBe(true)
    const meta = JSON.parse(readFileSync(path.join(res.dir, 'metadata.json'), 'utf-8'))
    expect(meta.fixtureTime).toBe(FIXTURE_TIME_ISO)
    expect(Date.parse(meta.capturedAt)).toBeGreaterThanOrEqual(beforeWrite - 1000)
    expect(Date.parse(meta.capturedAt)).toBeLessThanOrEqual(Date.now() + 1000)
    expect(meta.theme).toBe('dark')
    expect(meta.environment).toMatchObject({ browser: '156.0', node: 'v24.22.3', pnpm: '10.34.10' })
    expect(meta.git.commit).toBe(identity.gitCommit)
    expect(meta.archiveIdentity.dirName).toBe(identity.dirName)
    expect(readFileSync(path.join(res.dir, 'shot.png'), 'utf-8')).toBe('fake-png-bytes')
  } finally {
    rmSync(tmp, { recursive: true, force: true })
  }
})

test('连续两次同身份同 scope 归档：第二次失败且首次文件哈希不变', async () => {
  const tmp = makeTempDir()
  try {
    const fakeRepo = path.join(tmp, 'repo')
    const outDir = path.join(tmp, 'out')
    mkdirSync(outDir, { recursive: true })
    writeFileSync(path.join(outDir, 'shot.png'), 'original-bytes', 'utf-8')
    const identity = createRunIdentity({
      task: 'repeat',
      gitCommit: 'abc123def456789',
      startedAt: new Date('2026-12-27T05:00:00Z'),
      runId: 'same-run-id',
    })
    const env = { UI_VISUAL_ARCHIVE: '1', UI_VISUAL_ARCHIVE_ROOT: path.join(tmp, 'archives') }
    const makePlan = () =>
      resolveArchivePlan({
        repoRoot: fakeRepo,
        scope: ['visual-baseline', 'light', 'desktop'],
        testOutputDir: outDir,
        env,
        identity,
      })
    const first = commitArchiveScope({ plan: makePlan(), sourceDir: outDir, relativeFiles: ['shot.png'], metadata: { run: 1 } })
    const hashAfterFirst = sha256(path.join(first.dir, 'shot.png'))
    const metaHashAfterFirst = sha256(path.join(first.dir, 'metadata.json'))

    writeFileSync(path.join(outDir, 'shot.png'), 'different-second-bytes', 'utf-8')
    expect(() =>
      commitArchiveScope({ plan: makePlan(), sourceDir: outDir, relativeFiles: ['shot.png'], metadata: { run: 2 } })
    ).toThrow(/EEXIST/)
    expect(sha256(path.join(first.dir, 'shot.png'))).toBe(hashAfterFirst)
    expect(sha256(path.join(first.dir, 'metadata.json'))).toBe(metaHashAfterFirst)
  } finally {
    rmSync(tmp, { recursive: true, force: true })
  }
})

test('并发不同运行互不冲突；并发同身份同 scope 只有一个能写入', async () => {
  const tmp = makeTempDir()
  try {
    const fakeRepo = path.join(tmp, 'repo')
    const archiveRoot = path.join(tmp, 'archives')
    const baseEnv = { UI_VISUAL_ARCHIVE: '1', UI_VISUAL_ARCHIVE_ROOT: archiveRoot }

    // 1) 并发不同 runId、相同 scope/文件名 → 各自目录完整
    const parallelResults = await Promise.all(
      Array.from({ length: 8 }, (_, i) => {
        const outDir = path.join(tmp, `parallel-${i}`)
        mkdirSync(outDir, { recursive: true })
        writeFileSync(path.join(outDir, 'm.txt'), `run-${i}`, 'utf-8')
        const identity = createRunIdentity({
          task: 'parallel',
          gitCommit: '195004e29647',
          startedAt: new Date(),
          runId: `run-${i}-abc`,
        })
        const plan = resolveArchivePlan({
          repoRoot: fakeRepo,
          scope: ['visual-baseline', 'light', 'desktop'],
          testOutputDir: outDir,
          env: baseEnv,
          identity,
        })
        return commitArchiveScope({ plan, sourceDir: outDir, relativeFiles: ['m.txt'], metadata: { i } })
      })
    )
    expect(new Set(parallelResults.map((r) => r.dir)).size).toBe(8)
    for (const [i, r] of parallelResults.entries()) {
      expect(readFileSync(path.join(r.dir, 'm.txt'), 'utf-8')).toBe(`run-${i}`)
    }

    // 2) 并发同一 runId/同一 scope：原子占位保证恰好 1 个成功，其余 EEXIST 且不写任何文件
    const sharedIdentity = createRunIdentity({
      task: 'race',
      gitCommit: '195004e29647',
      startedAt: new Date('2026-12-27T06:00:00Z'),
      runId: 'race-id',
    })
    const contenders = await Promise.allSettled(
      Array.from({ length: 12 }, (_, i) =>
        Promise.resolve().then(() => {
          const outDir = path.join(tmp, `race-${i}`)
          mkdirSync(outDir, { recursive: true })
          writeFileSync(path.join(outDir, 'm.txt'), `contender-${i}`, 'utf-8')
          const plan = resolveArchivePlan({
            repoRoot: fakeRepo,
            scope: ['design-system', 'tokens-light'],
            testOutputDir: outDir,
            env: baseEnv,
            identity: sharedIdentity,
          })
          return commitArchiveScope({ plan, sourceDir: outDir, relativeFiles: ['m.txt'], metadata: { winner: i } })
        })
      )
    )
    const fulfilled = contenders.filter((c) => c.status === 'fulfilled')
    const rejected = contenders.filter((c) => c.status === 'rejected')
    expect(fulfilled).toHaveLength(1)
    expect(rejected).toHaveLength(11)
    for (const itemJson of rejected.map((item) => JSON.stringify(item))) expect(itemJson).toContain('EEXIST')
    const winnerEntry = fulfilled[0] as PromiseFulfilledResult<{ dir: string }>
    const winnerDir = winnerEntry.value.dir
    const winnerText = readFileSync(path.join(winnerDir, 'm.txt'), 'utf-8')
    const winnerIndex = Number(winnerText.split('-')[1])
    const meta = JSON.parse(readFileSync(path.join(winnerDir, 'metadata.json'), 'utf-8'))
    expect(meta.winner).toBe(winnerIndex)
    expect(existsSync(path.join(winnerDir, 'm.txt'))).toBe(true)
  } finally {
    rmSync(tmp, { recursive: true, force: true })
  }
})
