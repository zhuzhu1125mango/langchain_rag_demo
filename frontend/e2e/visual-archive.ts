/**
 * 视觉证据输出与正式归档保护（参照 M2-06b 评测报告排他占位经验）。
 *
 * 核心原则：
 * 1. 普通 E2E（默认）只写 Playwright 每次测试独立的 `testInfo.outputPath(...)`，绝不写固定历史目录；
 * 2. 只有显式 `UI_VISUAL_ARCHIVE=1` 才归档到 `<repo>/.local/project-assistant/ui/archives/`（或绝对路径
 *    `UI_VISUAL_ARCHIVE_ROOT`）下的 `<task>--<commit12>--<真实UTC>--<runId>` 目录；
 * 3. 旧环境变量 `UI_VISUAL_OUT` / `UI_SYSTEM_OUT` 不再作为路径来源，传入即报错，避免误指历史目录；
 * 4. 目标叶子目录用 `mkdirSync(recursive=false)` 原子占位、文件用 `COPYFILE_EXCL` / flag `wx` 写入：
 *    重复或并发运行同一 scope 时第二个任务直接失败（EEXIST），绝不覆盖已有文件；
 * 5. `capturedAt` 始终取真实墙钟时间，`fixtureTime` 单独记录页面固定时钟；元数据记录浏览器、Node、
 *    pnpm、视口、主题与 Git 提交。
 */
import { execFileSync } from 'node:child_process'
import { randomBytes } from 'node:crypto'
import { constants, copyFileSync, existsSync, mkdirSync, writeFileSync } from 'node:fs'
import path from 'node:path'
import process from 'node:process'

export const FIXTURE_TIME_ISO = '2026-12-27T02:00:00Z'
export const PROTECTED_ARCHIVE_DIR_NAMES = new Set([
  'vis-4a-before',
  'vis-4b-after',
  'vis-4b-compare',
])
const LEGACY_OUT_ENV_KEYS = ['UI_VISUAL_OUT', 'UI_SYSTEM_OUT'] as const

export type EnvLike = Record<string, string | undefined>

export interface ArchiveRunIdentity {
  task: string
  gitCommit: string
  gitCommitShort: string
  startedAt: string
  runId: string
  dirName: string
}

export type ArchivePlan =
  | { mode: 'test-output'; dir: string }
  | { mode: 'archive'; dir: string; runDir: string; baseRoot: string; identity: ArchiveRunIdentity }

function isProtectedPath(candidate: string, repoRoot: string): boolean {
  const resolved = path.resolve(candidate)
  if (PROTECTED_ARCHIVE_DIR_NAMES.has(path.basename(resolved))) return true
  const legacyUiRoot = path.resolve(repoRoot, '.local', 'project-assistant', 'ui')
  for (const name of PROTECTED_ARCHIVE_DIR_NAMES) {
    const protectedDir = path.join(legacyUiRoot, name)
    const rel = path.relative(protectedDir, resolved)
    if (rel === '' || (!rel.startsWith('..') && !path.isAbsolute(rel))) return true
  }
  return false
}

export function isArchiveEnabled(env: EnvLike = process.env): boolean {
  return env.UI_VISUAL_ARCHIVE === '1' || env.UI_VISUAL_ARCHIVE === 'true'
}

function slugify(value: string, fallback: string, maxLength: number): string {
  const cleaned = value
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9-]+/g, '-')
    .replace(/-+/g, '-')
    .replace(/^-|-$/g, '')
    .slice(0, maxLength)
    .replace(/-+$/, '')
  return cleaned || fallback
}

export function compactUtcTimestamp(date: Date): string {
  if (Number.isNaN(date.getTime())) throw new Error('无效的归档时间')
  // 2026-12-27T12:00:35.123Z -> 20261227T120035123Z（含毫秒，降低同秒碰撞）
  return date.toISOString().replace(/[-:]/g, '').replace('.', '')
}

export function createRunIdentity(params: {
  task: string
  gitCommit: string
  startedAt: Date | string
  runId: string
}): ArchiveRunIdentity {
  const started = params.startedAt instanceof Date ? params.startedAt : new Date(params.startedAt)
  if (Number.isNaN(started.getTime())) throw new Error(`无效 startedAt：${String(params.startedAt)}`)
  const gitCommit = params.gitCommit.trim() || 'unknown'
  const gitCommitShort = gitCommit.replace(/[^a-zA-Z0-9]/g, '').slice(0, 12) || 'nogit'
  const task = slugify(params.task, 'ui-visual', 48)
  const runId = params.runId.replace(/[^a-zA-Z0-9]/g, '').slice(0, 24) || randomBytes(8).toString('hex')
  const compact = compactUtcTimestamp(started)
  return {
    task,
    gitCommit,
    gitCommitShort,
    startedAt: started.toISOString(),
    runId,
    dirName: `${task}--${gitCommitShort}--${compact}--${runId}`,
  }
}

export function resolveGitCommit(repoRoot: string, env: EnvLike = process.env): string {
  try {
    return execFileSync('git', ['rev-parse', 'HEAD'], {
      cwd: repoRoot,
      encoding: 'utf-8',
      stdio: ['ignore', 'pipe', 'ignore'],
      timeout: 5000,
    }).trim()
  } catch {
    return env.GITHUB_SHA || 'unknown'
  }
}

/**
 * 在 Playwright config（主进程）调用一次，保证同一 CLI 调用的所有 worker 共享同一 runId/开始时间。
 */
export function ensureRunIdentityEnv(repoRoot: string, env: EnvLike = process.env): ArchiveRunIdentity {
  if (!env.UI_VISUAL_RUN_ID) env.UI_VISUAL_RUN_ID = randomBytes(6).toString('hex')
  if (!env.UI_VISUAL_RUN_STARTED_AT) env.UI_VISUAL_RUN_STARTED_AT = new Date().toISOString()
  if (!env.UI_VISUAL_RUN_TASK) env.UI_VISUAL_RUN_TASK = env.UI_VISUAL_TASK || env.UI_VISUAL_PHASE || 'ui-visual'
  return createRunIdentity({
    task: env.UI_VISUAL_RUN_TASK,
    gitCommit: resolveGitCommit(repoRoot, env),
    startedAt: env.UI_VISUAL_RUN_STARTED_AT,
    runId: env.UI_VISUAL_RUN_ID,
  })
}

export function resolveArchiveBaseRoot(repoRoot: string, env: EnvLike = process.env): string {
  const custom = env.UI_VISUAL_ARCHIVE_ROOT?.trim()
  if (custom && !path.isAbsolute(custom)) {
    throw new Error(`UI_VISUAL_ARCHIVE_ROOT 必须是绝对路径，收到：${custom}`)
  }
  const root = custom
    ? path.resolve(custom)
    : path.join(repoRoot, '.local', 'project-assistant', 'ui', 'archives')
  if (isProtectedPath(root, repoRoot)) {
    throw new Error(`禁止将正式归档根目录指向受保护的历史基线目录或其内部：${root}`)
  }
  return root
}

function validateScope(scope: string[]): void {
  if (!Array.isArray(scope) || scope.length === 0) {
    throw new Error('归档 scope 不能为空')
  }
  for (const segment of scope) {
    if (!/^[a-zA-Z0-9][a-zA-Z0-9_-]*$/.test(segment)) {
      throw new Error(`非法归档 scope 片段：${segment}`)
    }
  }
}

function validateLegacyEnv(env: EnvLike): void {
  for (const key of LEGACY_OUT_ENV_KEYS) {
    if (env[key]?.trim()) {
      throw new Error(
        `${key} 已禁用（旧用法会覆盖固定历史目录）。普通 E2E 请直接运行并写 testInfo.outputPath；` +
          '正式归档请使用 UI_VISUAL_ARCHIVE=1，可选 UI_VISUAL_ARCHIVE_ROOT=<绝对目录>、UI_VISUAL_TASK=<任务名>。'
      )
    }
  }
}

export function resolveArchivePlan(params: {
  repoRoot: string
  scope: string[]
  testOutputDir: string
  env?: EnvLike
  identity?: ArchiveRunIdentity
}): ArchivePlan {
  const env = params.env || process.env
  validateLegacyEnv(env)
  validateScope(params.scope)

  if (!isArchiveEnabled(env)) {
    return { mode: 'test-output', dir: path.resolve(params.testOutputDir) }
  }

  const baseRoot = resolveArchiveBaseRoot(params.repoRoot, env)
  const identity =
    params.identity ||
    ensureRunIdentityEnv(params.repoRoot, env)
  const runDir = path.join(baseRoot, identity.dirName)
  const targetDir = path.join(runDir, ...params.scope)
  if (isProtectedPath(targetDir, params.repoRoot)) {
    throw new Error(`归档目标落在受保护目录内：${targetDir}`)
  }
  return { mode: 'archive', dir: targetDir, runDir, baseRoot, identity }
}

function assertSafeRelativeFile(sourceDir: string, relativeFile: string): string {
  if (!relativeFile || path.isAbsolute(relativeFile) || relativeFile.split(/[\\/]/).includes('..')) {
    throw new Error(`非法相对文件路径：${relativeFile}`)
  }
  const resolved = path.resolve(sourceDir, relativeFile)
  const rel = path.relative(path.resolve(sourceDir), resolved)
  if (rel.startsWith('..') || path.isAbsolute(rel)) throw new Error(`文件越界：${relativeFile}`)
  if (!existsSync(resolved)) throw new Error(`待归档文件不存在：${resolved}`)
  return resolved
}

/**
 * 原子占位写入 JSON：flag 'wx' 已存在即抛 EEXIST，绝不覆盖。
 */
export function writeJsonExclusive(filePath: string, data: unknown): void {
  mkdirSync(path.dirname(filePath), { recursive: true })
  writeFileSync(filePath, JSON.stringify(data, null, 2) + '\n', { encoding: 'utf-8', flag: 'wx' })
}

export function buildEnvironmentInfo(browserVersion: string, viewport?: { width: number; height: number }) {
  const ua = process.env.npm_config_user_agent || ''
  const pnpmMatch = /pnpm\/([^\s]+)/.exec(ua)
  return {
    browser: browserVersion || 'unknown',
    node: process.version,
    pnpm: pnpmMatch ? pnpmMatch[1] : process.env.npm_config_user_agent || 'unknown',
    platform: `${process.platform}-${process.arch}`,
    viewport: viewport || null,
  }
}

/**
 * 若开启正式归档，把本测试在 `sourceDir` 中的产物排他复制到归档目录并写 metadata.json。
 * 普通 E2E 模式不复制任何文件（产物已在 testInfo.outputPath）。
 */
export function commitArchiveScope(params: {
  plan: ArchivePlan
  sourceDir: string
  relativeFiles: string[]
  metadata: Record<string, unknown>
}): { archived: boolean; dir: string } {
  if (params.plan.mode === 'test-output') {
    return { archived: false, dir: params.plan.dir }
  }
  const { dir } = params.plan
  // 原子叶子目录占位：同一 scope 在同一 runDir 下第二次执行（或并发碰撞）直接 EEXIST，原文件不动
  mkdirSync(path.dirname(dir), { recursive: true })
  mkdirSync(dir)

  const sources = params.relativeFiles.map((rel) => ({
    rel,
    abs: assertSafeRelativeFile(params.sourceDir, rel),
  }))
  for (const item of sources) {
    const dest = path.join(dir, item.rel)
    mkdirSync(path.dirname(dest), { recursive: true })
    copyFileSync(item.abs, dest, constants.COPYFILE_EXCL)
  }
  writeJsonExclusive(path.join(dir, 'metadata.json'), {
    ...params.metadata,
    mode: 'formal-archive',
    fixtureTime: FIXTURE_TIME_ISO,
    capturedAt: new Date().toISOString(),
    archiveIdentity: params.plan.identity,
  })
  return { archived: true, dir }
}
