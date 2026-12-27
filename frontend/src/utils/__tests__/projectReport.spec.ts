import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  MAX_EVIDENCE_ITEMS,
  MAX_EVIDENCE_SELECTION,
  MAX_REPORT_CHARS,
  MAX_SKIPPED_PREVIEW,
  MAX_TEXT_LENGTH,
  buildExportFilename,
  buildCheckComparison,
  buildReportView,
  checkStatusTone,
  downloadProjectReport,
  parseProjectReportText,
  readProjectReportFile,
  reportStatusLabel,
  reportStatusTone,
  sanitizeEvidencePayload,
  truncateText,
  checkStatusLabel,
  displayValue,
  evidenceKindLabel,
  factLabel,
  reasonLabel,
} from '@/utils/projectReport'

function makeReport(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    schema_version: 1,
    report_id: 'demo-1',
    project_id: 'demo-project',
    run_id: 'run-1',
    snapshot_id: 'snap-1',
    observed_at: '2026-12-25T12:00:00+08:00',
    unstable: false,
    exit_code: 1,
    status: 'issues',
    git: {
      available: true,
      head: 'abc123',
      base: 'def456',
      base_kind: 'default_parent',
      head_subject: 'docs: test',
      error: null,
    },
    workspace: {
      dirty: true,
      staged_count: 1,
      unstaged_count: 2,
      untracked_allowed_count: 0,
    },
    scope: {
      root: 'demo',
      file_count: 12,
      new_file_count: 1,
      excluded_by_default: ['环境文件/凭据', '符号链接/越界路径'],
    },
    index: {
      markdown: [{ path: 'README.md', headings: [{ title: 'A' }, { title: 'B' }] }],
      python: [
        {
          path: 'a.py',
          definitions: [{ name: 'f' }, { name: 'g' }],
          calls: [{ callee: 'f' }, { callee: 'g' }, { callee: 'f' }],
          uncertain_calls: [{ kind: 'dynamic_lookup' }],
        },
      ],
      parse_errors: [],
    },
    config_defaults: [
      {
        key: 'KB_HYBRID_RERANK_TOP_K',
        value: 5,
        locator: 'backend/src/config.py#L276',
      },
    ],
    config_checks: {
      summary: { ok: 0, issue: 1, unknown: 0, skipped: 0 },
      checks: [
        {
          id: 'CFG-KB_HYBRID_RERANK_TOP_K',
          key: 'KB_HYBRID_RERANK_TOP_K',
          status: 'issue',
          summary: '声明与观测冲突',
          reason: 'declared_vs_observed_conflict',
          next: '核查覆盖来源后重跑',
          evidence_ids: ['E-CFG-TOP_K-1'],
        },
      ],
      evidence: [
        {
          id: 'E-CFG-TOP_K-1',
          kind: 'config',
          locator: 'config_snapshot#/values/KB_HYBRID_RERANK_TOP_K',
          key: 'KB_HYBRID_RERANK_TOP_K',
          value: 3,
        },
      ],
    },
    runtime_checks: {
      runtime_snapshot: { snapshot_id: 'runtime-v1', synthetic: true },
      test_summary: { record_count: 2 },
      summary: { ok: 0, issue: 2, unknown: 2, skipped: 1 },
      checks: [
        {
          id: 'RUNTIME-CONFIG',
          status: 'issue',
          summary: '部署声明 5 与运行快照 3 冲突',
          reason: 'declaration_runtime_conflict',
          next: '核查覆盖来源',
          facts: { declared: 5, observed: 3, conflict: true },
          version: { snapshot_id: 'runtime-v1', same_version: true },
          evidence_ids: ['E-RUNTIME-CONFIG-1'],
        },
        {
          id: 'RUNTIME-CONTAINERS',
          status: 'skipped',
          summary: '容器未运行，在线检查跳过',
          next: '需要在线检查时手动启动并重采',
          facts: { runtime_status: 'not_running', auto_start: false },
          evidence_ids: [],
        },
        {
          id: 'RUNTIME-TESTS',
          status: 'unknown',
          summary: '本次集成检查跳过',
          reason: 'integration_skipped',
          next: '补跑集成检查并重采',
          records: [
            {
              index: 0,
              run_id: 'ci-prev',
              commit: '5a475b7',
              environment: 'ci',
              status: 'passed',
              unit: 'passed',
              integration: 'passed',
            },
          ],
          evidence_ids: [],
        },
      ],
      evidence: [
        {
          id: 'E-RUNTIME-CONFIG-1',
          kind: 'deployment_declaration',
          locator: 'runtime_snapshot#/deployment_declaration',
          value: 5,
          environment: 'prod',
          commit: 'abc123',
        },
      ],
    },
    handoff_checks: {
      synthetic: true,
      summary: { ok: 1, issue: 0, unknown: 0, skipped: 0 },
      checks: [
        {
          id: 'HANDOFF-1',
          topic: 'BM25 索引',
          status: 'ok',
          summary: 'H-NEW 撤销 H-OLD',
          facts: {
            old_advice: '应重建 BM25 稀疏索引。',
            current_required_action: '无需重建',
            cite_both: true,
          },
          version: { old_record_date: '2026-11-24', new_record_date: '2026-12-10' },
          current: {
            id: 'H-NEW',
            observed_at: '2026-12-10',
            status: 'adopted',
            statement: '撤销旧建议',
          },
          history: [
            {
              id: 'H-OLD',
              observed_at: '2026-11-24',
              status: 'superseded',
              statement: '应重建 BM25 稀疏索引。',
            },
          ],
          evidence_ids: ['E-HANDOFF-1-1'],
        },
      ],
      evidence: [
        {
          id: 'E-HANDOFF-1-1',
          kind: 'handoff_record',
          locator: 'docs/handoff-new.md#L3-L4',
          record_id: 'H-NEW',
          observed_at: '2026-12-10',
          status: 'adopted',
          statement: '撤销旧建议',
        },
      ],
    },
    skipped: [
      { path: '.gitignore', reason: 'unsupported_type' },
      { path: 'frontend/.npmrc', reason: 'excluded_credential' },
    ],
    evidence_gaps: [
      {
        kind: 'config_evidence_gap',
        path: 'config:TOP_K',
        reason: 'snapshot_commit_mismatch',
      },
    ],
    tool_errors: [],
    issues: [
      {
        id: 'CFG-KB_HYBRID_RERANK_TOP_K',
        source: 'config_check',
        summary: '声明与观测冲突',
        reason: 'declared_vs_observed_conflict',
      },
    ],
    ...overrides,
  }
}

function minimalReport(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    schema_version: 1,
    report_id: 'min-1',
    project_id: 'min-project',
    run_id: 'r1',
    snapshot_id: 's1',
    observed_at: '2026-12-25T00:00:00Z',
    exit_code: 0,
    status: 'ok',
    ...overrides,
  }
}

describe('parseProjectReportText', () => {
  it('接受合法的最小报告并保留原始文本', () => {
    const raw = JSON.stringify(minimalReport())
    const result = parseProjectReportText(raw)
    expect(result.ok).toBe(true)
    if (result.ok) {
      expect(result.rawText).toBe(raw)
      expect(result.report.report_id).toBe('min-1')
    }
  })

  it('接受带完整检查字段的报告', () => {
    const result = parseProjectReportText(JSON.stringify(makeReport()))
    expect(result.ok).toBe(true)
  })

  it.each([
    ['非字符串', null, '必须是文本'],
    ['空白文本', '   ', '内容为空'],
    ['非 JSON', '{bad', '不是有效的 JSON'],
    ['顶层数组', '[]', '顶层必须是 JSON 对象'],
    ['顶层字符串', '"text"', '顶层必须是 JSON 对象'],
    ['缺版本', JSON.stringify({ ...minimalReport(), schema_version: undefined }), '不支持的报告版本'],
    ['版本为2', JSON.stringify(minimalReport({ schema_version: 2 })), '不支持的报告版本'],
    ['版本为字符串', JSON.stringify(minimalReport({ schema_version: '1' })), '不支持的报告版本'],
    ['版本为对象', JSON.stringify(minimalReport({ schema_version: { v: 1 } })), '不支持的报告版本'],
    ['缺 report_id', JSON.stringify(minimalReport({ report_id: '' })), 'report_id'],
    ['缺 project_id', JSON.stringify({ ...minimalReport(), project_id: 123 }), 'project_id'],
    ['缺 run_id', JSON.stringify({ ...minimalReport(), run_id: undefined }), 'run_id'],
    ['缺 snapshot_id', JSON.stringify(minimalReport({ snapshot_id: '   ' })), 'snapshot_id'],
    ['缺 observed_at', JSON.stringify({ ...minimalReport(), observed_at: null }), 'observed_at'],
    ['缺 status', JSON.stringify({ ...minimalReport(), status: 3 }), 'status'],
    ['exit_code 为字符串', JSON.stringify(minimalReport({ exit_code: '1' })), 'exit_code'],
    ['exit_code 非整数', JSON.stringify(minimalReport({ exit_code: 1.5 })), 'exit_code'],
    ['exit_code 超范围', JSON.stringify(minimalReport({ exit_code: 4 })), 'exit_code'],
    ['exit_code 负数', JSON.stringify(minimalReport({ exit_code: -1 })), 'exit_code'],
    ['issues 非数组', JSON.stringify(minimalReport({ issues: {} })), 'issues'],
    ['evidence_gaps 非数组', JSON.stringify(minimalReport({ evidence_gaps: 'x' })), 'evidence_gaps'],
    ['git 非对象', JSON.stringify(minimalReport({ git: [] })), 'git'],
    ['runtime_checks 非对象', JSON.stringify(minimalReport({ runtime_checks: 'x' })), 'runtime_checks'],
  ])('拒绝 %s', (_name, input, expected) => {
    const result = parseProjectReportText(input)
    expect(result.ok).toBe(false)
    if (!result.ok) {
      expect(result.error).toContain(expected)
    }
  })

  it('拒绝超过上限的文本', () => {
    const huge = 'x'.repeat(MAX_REPORT_CHARS + 1)
    const result = parseProjectReportText(huge)
    expect(result.ok).toBe(false)
    if (!result.ok) {
      expect(result.error).toContain('20 MB')
    }
  })

  it('可选检查字段允许为 null 或缺失', () => {
    const result = parseProjectReportText(
      JSON.stringify(minimalReport({ config_checks: null, runtime_checks: null }))
    )
    expect(result.ok).toBe(true)
  })
})

describe('buildReportView', () => {
  it('整理报告元信息、扫描范围与检查项', () => {
    const view = buildReportView(makeReport())
    expect(view.meta.reportId).toBe('demo-1')
    expect(view.meta.exitCode).toBe(1)
    expect(view.meta.statusLabel).toBe('存在已证实问题')
    expect(view.meta.statusTone).toBe('danger')
    expect(view.synthetic).toBe(true)
    expect(view.version.head).toBe('abc123')
    expect(view.version.base).toBe('def456')
    expect(view.workspace).toEqual({
      dirty: true,
      stagedCount: 1,
      unstagedCount: 2,
      untrackedAllowedCount: 0,
    })
    expect(view.scope).toMatchObject({
      root: 'demo',
      fileCount: 12,
      newFileCount: 1,
      excludedByDefault: ['环境文件/凭据', '符号链接/越界路径'],
      skippedTotal: 2,
      markdownFiles: 1,
      headingCount: 2,
      pythonModules: 1,
      definitionCount: 2,
      directCallCount: 3,
      uncertainCallCount: 1,
      parseErrorCount: 0,
    })
    expect(view.scope.skippedPreview).toHaveLength(2)
    expect(view.configDefaults).toHaveLength(1)
    expect(view.checkTotals).toEqual({ ok: 1, issue: 2, unknown: 1, skipped: 1 })
    expect(view.checks.map((group) => [group.key, group.provided])).toEqual([
      ['config', true],
      ['runtime', true],
      ['handoff', true],
    ])

    const runtimeGroup = view.checks.find((group) => group.key === 'runtime')
    const runtimeConfig = runtimeGroup?.checks.find((check) => check.id === 'RUNTIME-CONFIG')
    expect(runtimeConfig?.status).toBe('issue')
    expect(runtimeConfig?.tone).toBe('danger')
    expect(runtimeConfig?.facts).toEqual([
      { label: 'declared', value: '5' },
      { label: 'observed', value: '3' },
      { label: 'conflict', value: 'true' },
    ])
    expect(runtimeConfig?.versionFacts).toEqual([
      { label: 'snapshot_id', value: 'runtime-v1' },
      { label: 'same_version', value: 'true' },
    ])
    expect(runtimeConfig?.locators).toEqual(['runtime_snapshot#/deployment_declaration'])

    const runtimeTests = runtimeGroup?.checks.find((check) => check.id === 'RUNTIME-TESTS')
    expect(runtimeTests?.extraLines[0]).toContain('测试记录 #0')
    expect(runtimeTests?.extraLines[0]).toContain('ci-prev')

    const handoffCheck = view.checks.find((group) => group.key === 'handoff')?.checks[0]
    expect(handoffCheck?.title).toBe('BM25 索引')
    expect(handoffCheck?.extraLines[0]).toContain('当前记录 H-NEW')
    expect(handoffCheck?.extraLines[1]).toContain('历史记录 H-OLD')
  })

  it('收集证据条目并把详情整理为纯文本', () => {
    const view = buildReportView(makeReport())
    expect(view.evidenceTotal).toBe(3)
    expect(view.evidence).toHaveLength(3)
    const config = view.evidence.find((item) => item.group === '配置核对')
    expect(config?.locator).toBe('config_snapshot#/values/KB_HYBRID_RERANK_TOP_K')
    expect(config?.detail).toContain('KB_HYBRID_RERANK_TOP_K = 3')
    const runtime = view.evidence.find((item) => item.group === '运行证据')
    expect(runtime?.detail).toContain('value=5')
    expect(runtime?.detail).toContain('environment=prod')
    const handoff = view.evidence.find((item) => item.group === '交接记录')
    expect(handoff?.detail).toContain('H-NEW')
    expect(handoff?.detail).toContain('撤销旧建议')
  })

  it('生成前三项建议：issue 优先于 unknown，最多三条', () => {
    const view = buildReportView(makeReport())
    expect(view.recommendations).toHaveLength(3)
    expect(view.recommendations[0].label).toContain('配置核对')
    expect(view.recommendations[0].text).toContain('核查覆盖来源')
    expect(view.recommendations[1].label).toContain('运行证据')
    expect(view.recommendations[2].label).toContain('RUNTIME-TESTS')
    expect(view.recommendations[2].text).toContain('补跑集成检查')
  })

  it('如何复核步骤覆盖非 ok 检查、证据缺口与工具错误', () => {
    const view = buildReportView(
      makeReport({ tool_errors: [{ tool: 'git', command: 'git diff', reason: 'git 不可用' }] })
    )
    const ids = view.reviewSteps.map((step) => step.id)
    expect(ids).toContain('工具错误 · git')
    expect(ids.some((id) => id.includes('CFG-KB_HYBRID_RERANK_TOP_K'))).toBe(true)
    expect(ids.some((id) => id.includes('RUNTIME-CONFIG'))).toBe(true)
    expect(ids.some((id) => id.includes('RUNTIME-CONTAINERS'))).toBe(true)
    expect(ids.some((id) => id.includes('RUNTIME-TESTS'))).toBe(true)
    // 交接记录 ok 不进入复核步骤
    expect(ids.some((id) => id.includes('HANDOFF-1'))).toBe(false)
    // 证据缺口进入复核步骤
    expect(ids.some((id) => id.includes('config:TOP_K'))).toBe(true)
    expect(view.toolErrors[0].reason).toBe('git 不可用')
  })

  it('兼容旧报告：无检查组、只有 issues / evidence_gaps', () => {
    const view = buildReportView(
      minimalReport({
        exit_code: 3,
        status: 'missing_evidence',
        issues: [{ id: 'M1-1', source: 'report', summary: '缺少解析文件' }],
        evidence_gaps: [{ kind: 'file_unparsable', path: 'a.py', reason: 'unparsable_python' }],
      })
    )
    expect(view.synthetic).toBe(false)
    expect(view.checks.every((group) => !group.provided)).toBe(true)
    expect(view.checkTotals).toEqual({ ok: 0, issue: 0, unknown: 0, skipped: 0 })
    expect(view.evidence).toEqual([])
    expect(view.evidenceTotal).toBe(0)
    expect(view.recommendations[0].label).toContain('已证实问题 · M1-1')
    expect(view.recommendations[1].label).toContain('证据缺口')
    expect(view.reviewSteps.some((step) => step.id.includes('M1-1'))).toBe(true)
    expect(view.reviewSteps.some((step) => step.id.includes('a.py'))).toBe(true)
  })

  it('证据缺口与检查项对应时不重复生成建议', () => {
    const view = buildReportView(
      makeReport({
        config_checks: null,
        issues: [],
        handoff_checks: null,
        runtime_checks: {
          summary: { ok: 0, issue: 0, unknown: 1, skipped: 0 },
          checks: [
            {
              id: 'RUNTIME-TESTS',
              status: 'unknown',
              summary: '集成跳过',
              next: '补跑集成',
              evidence_ids: [],
            },
          ],
          evidence: [],
        },
        evidence_gaps: [
          {
            kind: 'runtime_evidence_gap',
            path: 'runtime:RUNTIME-TESTS',
            reason: 'integration_skipped',
          },
        ],
      })
    )
    const labels = view.recommendations.map((item) => item.label)
    expect(labels).toHaveLength(1)
    expect(labels[0]).toContain('RUNTIME-TESTS')
  })

  it('对畸形内部字段容错且不抛异常', () => {
    const view = buildReportView(
      minimalReport({
        config_checks: { checks: 'bad', evidence: 'bad', summary: 3 },
        runtime_checks: { checks: [null, 123, { id: 5, status: 9 }], evidence: [null] },
        handoff_checks: { checks: [{ id: 'H', current: 'bad', history: 'x' }], evidence: [] },
        issues: [null, 123, { id: 'X', summary: '<script>alert(1)</script>' }],
        tool_errors: [{}, null],
        evidence_gaps: [{}, { path: 123 }],
        skipped: [null, { path: 123, reason: 'x' }],
        scope: { files: 'x', excluded_by_default: 'x' },
        index: { markdown: 'x', python: [{ definitions: 'x', calls: null }], parse_errors: 'x' },
        git: { head: { nested: true } },
        workspace: { dirty: 'yes', staged_count: '3' },
        config_defaults: 'bad',
      })
    )
    expect(view.version.head).toBe('')
    expect(view.workspace.dirty).toBe(false)
    expect(view.workspace.stagedCount).toBe(0)
    expect(view.scope.fileCount).toBe(0)
    expect(view.findings).toHaveLength(1)
    // 报告文本按数据保留（页面用插值转义显示，不当作 HTML）
    expect(view.findings[0].summary).toBe('<script>alert(1)</script>')
    expect(view.toolErrors).toHaveLength(1)
    expect(view.scope.skippedTotal).toBe(1)
    expect(view.checks.find((group) => group.key === 'config')?.provided).toBe(true)
  })

  it('截断超长文本、证据与跳过项数量', () => {
    const longText = '长'.repeat(1000)
    const manyEvidence = Array.from({ length: MAX_EVIDENCE_ITEMS + 20 }, (_, index) => ({
      id: `E-${index}`,
      kind: 'probe',
      locator: `locator-${index}-${longText}`,
      value: longText,
    }))
    const manySkipped = Array.from({ length: MAX_SKIPPED_PREVIEW + 10 }, (_, index) => ({
      path: `file-${index}.bin`,
      reason: 'unsupported_type',
    }))
    const manyChecks = Array.from({ length: 40 }, (_, index) => ({
      id: `CHECK-${index}`,
      status: 'unknown',
      summary: longText,
      next: longText,
    }))
    const view = buildReportView(
      minimalReport({
        runtime_checks: { checks: manyChecks, evidence: manyEvidence, summary: {} },
        skipped: manySkipped,
        evidence_gaps: Array.from({ length: 120 }, (_, index) => ({
          kind: 'gap',
          path: `p-${index}`,
          reason: longText,
        })),
      })
    )
    // 保留完整证据索引（不再按 100 条截断）；页面按 MAX_EVIDENCE_ITEMS 分页展示
    expect(view.evidence).toHaveLength(MAX_EVIDENCE_ITEMS + 20)
    expect(view.evidenceTotal).toBe(MAX_EVIDENCE_ITEMS + 20)
    expect(view.evidence[0].detail.length).toBeLessThanOrEqual(220)
    expect(view.evidence[0].locator.length).toBeLessThanOrEqual(200)
    expect(view.scope.skippedPreview).toHaveLength(MAX_SKIPPED_PREVIEW)
    expect(view.scope.skippedTotal).toBe(MAX_SKIPPED_PREVIEW + 10)
    expect(view.gaps).toHaveLength(100)
    expect(view.reviewSteps.length).toBeLessThanOrEqual(30)
    expect(view.checks.find((group) => group.key === 'runtime')?.checks[0].summary.length).toBeLessThanOrEqual(400)
    expect(view.recommendations).toHaveLength(3)
  })
})

describe('辅助函数', () => {
  it('truncateText 折叠换行并截断', () => {
    expect(truncateText('a\n\nb\tc')).toBe('a b c')
    const text = truncateText('x'.repeat(50), 10)
    expect(text).toHaveLength(10)
    expect(text.endsWith('…')).toBe(true)
    expect(truncateText('short', 10)).toBe('short')
    expect(truncateText('x'.repeat(MAX_TEXT_LENGTH + 5)).length).toBeLessThanOrEqual(MAX_TEXT_LENGTH)
  })

  it('状态映射到徽章颜色与中文说明', () => {
    expect(checkStatusTone('ok')).toBe('success')
    expect(checkStatusTone('issue')).toBe('danger')
    expect(checkStatusTone('unknown')).toBe('warning')
    expect(checkStatusTone('skipped')).toBe('neutral')
    expect(checkStatusTone('other')).toBe('neutral')
    expect(reportStatusLabel('ok')).toContain('检查完成')
    expect(reportStatusLabel('issues')).toContain('已证实问题')
    expect(reportStatusLabel('missing_evidence')).toContain('证据缺失')
    expect(reportStatusLabel('tool_error')).toContain('工具错误')
    expect(reportStatusLabel('custom')).toContain('未知状态')
    expect(reportStatusLabel('')).toBe('未知状态')
    expect(reportStatusTone('ok')).toBe('success')
    expect(reportStatusTone('issues')).toBe('danger')
    expect(reportStatusTone('missing_evidence')).toBe('warning')
    expect(reportStatusTone('tool_error')).toBe('danger')
    expect(reportStatusTone('other')).toBe('neutral')
  })

  it('导出文件名清洗路径与特殊字符', () => {
    expect(buildExportFilename('demo-1')).toBe('project-report-demo-1.json')
    expect(buildExportFilename('中文_报告-1')).toBe('project-report-中文_报告-1.json')
    const evil = buildExportFilename('../../evil<script>.json')
    expect(evil.startsWith('project-report-')).toBe(true)
    expect(evil.endsWith('.json')).toBe(true)
    expect(evil).not.toContain('/')
    expect(evil).not.toContain('..')
    expect(evil).not.toContain('<')
    expect(buildExportFilename('')).toBe('project-report-unknown.json')
    expect(buildExportFilename('x'.repeat(200)).length).toBeLessThanOrEqual('project-report-'.length + 80 + 5)
  })

  it('readProjectReportFile 拒绝过大文件并读取正常文本', async () => {
    const big = new File(['x'], 'big.json', { type: 'application/json' })
    Object.defineProperty(big, 'size', { value: 20 * 1024 * 1024 + 1 })
    await expect(readProjectReportFile(big)).rejects.toThrow('报告文件过大')

    const normal = new File(['{"schema_version":1}'], 'report.json', {
      type: 'application/json',
    })
    Object.defineProperty(normal, 'text', { value: () => Promise.resolve('{"schema_version":1}') })
    await expect(readProjectReportFile(normal)).resolves.toBe('{"schema_version":1}')
  })

  it('readProjectReportFile 在无 text() 时使用 FileReader 回退', async () => {
    const file = new File(['{"schema_version":1}'], 'report.json', {
      type: 'application/json',
    })
    Object.defineProperty(file, 'text', { value: undefined })
    await expect(readProjectReportFile(file)).resolves.toContain('schema_version')
  })
})

describe('downloadProjectReport', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.stubGlobal('URL', {
      createObjectURL: vi.fn(() => 'blob:report'),
      revokeObjectURL: vi.fn(),
    })
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('以 Blob 触发本地下载并延迟回收对象 URL', () => {
    let downloadedName = ''
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement
    ) {
      downloadedName = this.download
    })
    downloadProjectReport('{"schema_version":1}', '../../evil')
    expect(URL.createObjectURL).toHaveBeenCalledTimes(1)
    expect(downloadedName).toBe('project-report-evil.json')
    expect(downloadedName).not.toContain('/')
    vi.advanceTimersByTime(10_000)
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:report')
  })
})

describe('第三轮复核修复：证据优先与状态校验', () => {
  it('201 条测试记录中最新失败进入详情首屏与证据列表', () => {
    const records = Array.from({ length: 201 }, (_, index) => ({
      index,
      run_id: `run-${index}`,
      observed_at: `2026-12-24T10:${String(index % 60).padStart(2, '0')}:00+08:00`,
      commit: 'abc123',
      environment: index === 200 ? 'ci' : 'dev',
      status: index === 200 ? 'failed' : 'passed',
      unit: index === 200 ? 'failed' : 'passed',
      integration: index === 200 ? 'failed' : 'passed',
    }))
    const evidence = records.map((record) => ({
      id: `E-RT-${record.index + 1}`,
      kind: 'test_record',
      locator: `test_summary#/records/${record.index}`,
      run_id: record.run_id,
      commit: record.commit,
      environment: record.environment,
      status: record.status,
    }))
    const report = makeReport({
      runtime_checks: {
        runtime_snapshot: { snapshot_id: 'rt', synthetic: false },
        test_summary: { record_count: 201, synthetic: false },
        summary: { ok: 0, issue: 1, unknown: 0, skipped: 0 },
        checks: [
          {
            id: 'RUNTIME-TESTS',
            status: 'issue',
            summary: '最新集成检查失败',
            reason: 'integration_failed',
            next: '修复失败测试后重跑',
            records,
            evidence_ids: evidence.map((item) => item.id),
          },
        ],
        evidence,
      },
    })
    const view = buildReportView(report)
    const check = view.checks
      .find((group) => group.key === 'runtime')
      ?.checks.find((item) => item.id === 'RUNTIME-TESTS')
    expect(check?.extraTotal).toBe(201)
    expect(check?.extraLines).toHaveLength(201)
    expect(check?.extraLines[0]).toContain('测试记录 #200')
    expect(check?.extraLines[0]).toContain('integration=failed')
    expect(check?.locators[0]).toBe('test_summary#/records/200')
    expect(view.evidenceTotal).toBe(203)
    expect(view.evidence).toHaveLength(203)
    expect(view.evidence[0].locator).toBe('test_summary#/records/200')
  })

  it('仅配置快照为合成数据时也显示合成警告', () => {
    const bySourceKind = buildReportView(
      makeReport({
        runtime_checks: null,
        handoff_checks: null,
        config_checks: {
          summary: { ok: 0, issue: 1, unknown: 0, skipped: 0 },
          checks: [],
          evidence: [],
          snapshot_meta: { source_kind: 'synthetic' },
        },
      })
    )
    expect(bySourceKind.synthetic).toBe(true)

    const byReason = buildReportView(
      makeReport({
        runtime_checks: null,
        handoff_checks: null,
        config_checks: {
          summary: { ok: 0, issue: 0, unknown: 1, skipped: 0 },
          checks: [{ id: 'CFG-TOP_K', status: 'unknown', reason: 'snapshot_source_synthetic' }],
          evidence: [],
          snapshot_meta: { source: 'demo fixture' },
        },
      })
    )
    expect(byReason.synthetic).toBe(true)
  })

  it('拒绝 status 与 exit_code 或失败项矛盾的报告', () => {
    const mismatch = parseProjectReportText(
      JSON.stringify(minimalReport({ exit_code: 1, status: 'ok' }))
    )
    expect(mismatch.ok).toBe(false)
    if (!mismatch.ok) expect(mismatch.error).toContain('状态与退出码不一致')

    const withIssues = parseProjectReportText(
      JSON.stringify(
        minimalReport({
          exit_code: 0,
          status: 'ok',
          issues: [{ id: 'X', summary: '失败项' }],
        })
      )
    )
    expect(withIssues.ok).toBe(false)
    if (!withIssues.ok) expect(withIssues.error).toContain('状态不一致')

    const withCheck = parseProjectReportText(
      JSON.stringify(
        minimalReport({
          exit_code: 0,
          status: 'ok',
          runtime_checks: {
            summary: { ok: 0, issue: 1, unknown: 0, skipped: 0 },
            checks: [{ id: 'RUNTIME-TESTS', status: 'issue' }],
            evidence: [],
          },
        })
      )
    )
    expect(withCheck.ok).toBe(false)
    if (!withCheck.ok) expect(withCheck.error).toContain('状态不一致')
  })
})


describe('可勾选证据（M2-04 追问输入边界）', () => {
  it('从三组检查与顶层证据提取可勾选对象，并丢弃未知/复杂字段', () => {
    const report = makeReport({
      evidence: [
        { id: 'E-TOP', kind: 'source', locator: 'backend/src/config.py#L276', value: 5 },
      ],
    })
    const view = buildReportView(report)
    const ids = view.evidenceOptions.map((item) => item.id)
    expect(ids).toContain('E-CFG-TOP_K-1')
    expect(ids).toContain('E-TOP')
    const option = view.evidenceOptions.find((item) => item.id === 'E-TOP')
    expect(option?.payload).toEqual({
      id: 'E-TOP',
      kind: 'source',
      locator: 'backend/src/config.py#L276',
      value: 5,
    })
    expect(option?.detail).toContain('value=5')
    expect(view.evidenceOptionsTotal).toBeGreaterThanOrEqual(ids.length)
  })

  it('sanitizeEvidencePayload 只保留白名单标量并截断超长文本', () => {
    const payload = sanitizeEvidencePayload({
      id: 'E-1',
      kind: 'config',
      locator: 'x'.repeat(500),
      key: 'TOP_K',
      value: 5,
      statement: 's'.repeat(800),
      http_code: 200,
      environment: 'prod',
      source_head: 'abc123',
      image_commit: 'def456',
      mode: 'on_demand',
      running: 0,
      services: ['api', 'worker'],
      unit: 'passed',
      integration: 'skipped',
      synthetic: true,
      active: true,
      historical: false,
      nested: { a: 1 },
      secret_token: 'sk-should-not-export',
    })
    expect(payload).not.toBeNull()
    expect(payload?.id).toBe('E-1')
    expect(payload?.nested).toBeUndefined()
    expect(payload?.secret_token).toBeUndefined()
    expect(String(payload?.locator).length).toBeLessThanOrEqual(240)
    expect(String(payload?.statement).length).toBeLessThanOrEqual(500)
    expect(payload?.http_code).toBe(200)
    expect(payload?.source_head).toBe('abc123')
    expect(payload?.image_commit).toBe('def456')
    expect(payload?.mode).toBe('on_demand')
    expect(payload?.running).toBe(0)
    expect(payload?.services).toBe('api、worker')
    expect(payload?.unit).toBe('passed')
    expect(payload?.integration).toBe('skipped')
    expect(payload?.synthetic).toBe(true)
    expect(payload?.active).toBe(true)
    expect(payload?.historical).toBe(false)
    expect(sanitizeEvidencePayload({ id: 'E-4', services: [] })?.services).toBe('无')
    expect(sanitizeEvidencePayload({ id: 'E-5', services: { nested: true } })?.services).toBeUndefined()
    expect(sanitizeEvidencePayload({ id: 'bad id' })).toBeNull()
    expect(sanitizeEvidencePayload({ id: 'E-2', value: { nested: true } })?.value).toBeUndefined()
    expect(sanitizeEvidencePayload({ id: 'E-3', value: null })?.value).toBeNull()
    expect(sanitizeEvidencePayload('not-object')).toBeNull()
  })

  it('可勾选证据保留全部选项，选择上限只由面板限制为 20 条', () => {
    const many = Array.from({ length: MAX_EVIDENCE_SELECTION + 3 }, (_, index) => ({
      id: `E-${index + 1}`,
      kind: 'runtime',
      locator: `runtime_snapshot#/items/${index}`,
      value: index,
    }))
    const view = buildReportView(
      makeReport({ config_checks: null, handoff_checks: null, runtime_checks: { evidence: many, checks: [] } })
    )
    expect(view.evidenceOptions).toHaveLength(MAX_EVIDENCE_SELECTION + 3)
    expect(view.evidenceOptionsTotal).toBe(MAX_EVIDENCE_SELECTION + 3)
    expect(view.evidenceOptions.map((item) => item.id)).toContain(
      `E-${MAX_EVIDENCE_SELECTION + 3}`
    )
  })

  it('真实报告结构夹具：版本/容器/测试/配置字段与合成来源全部进入请求 payload', () => {
    const fixturePath = resolve(
      process.cwd(),
      '../backend/tests/fixtures/project_assistant/report_evidence_contract.json'
    )
    const parsed = parseProjectReportText(readFileSync(fixturePath, 'utf8'))
    expect(parsed.ok).toBe(true)
    if (!parsed.ok) return
    const view = buildReportView(parsed.report)
    const byId = new Map(view.evidenceOptions.map((option) => [option.id, option]))

    const version = byId.get('E-RUNTIME-VERSION-1')
    expect(version?.payload.source_head).toBe('b593c41d4dfc107427ee674a312c3723b90b24b5')
    expect(version?.payload.image_commit).toBe('b593c41d4dfc107427ee674a312c3723b90b24b5')
    expect(version?.payload.synthetic).toBe(true)

    const containers = byId.get('E-RUNTIME-CONTAINERS-1')
    expect(containers?.payload).toMatchObject({
      mode: 'on_demand',
      running: 0,
      services: '无',
      synthetic: true,
    })
    expect(containers?.detail).toContain('running=0')
    expect(containers?.detail).toContain('（合成材料）')

    const localTests = byId.get('E-RUNTIME-TESTS-2')
    expect(localTests?.payload).toMatchObject({
      unit: 'passed',
      integration: 'skipped',
      synthetic: true,
    })
    expect(byId.get('E-RUNTIME-TESTS-1')?.payload.integration).toBe('passed')

    const configTemplate = byId.get('E-CFG-TOP_K-2')
    expect(configTemplate?.payload).toMatchObject({
      key: 'TOP_K',
      value: 3,
      active: true,
      synthetic: true,
    })
    expect(byId.get('E-CFG-TOP_K-3')?.payload.historical).toBe(false)
    expect(byId.get('E-HANDOFF-1-1')?.payload).toMatchObject({
      record_id: 'H-NEW',
      synthetic: true,
    })
  })
})

describe('VIS-6 检查项联动、中文语义与配置对照', () => {
  it('检查项带唯一 key、中文原因与关联证据，按 issue→unknown→skipped→ok 排序', () => {
    const view = buildReportView(makeReport())
    expect(view.meta.identity).toBe('demo-1::snap-1::run-1')
    const runtime = view.checks.find((group) => group.key === 'runtime')
    expect(runtime?.checks.map((check) => check.status)).toEqual([
      'issue',
      'unknown',
      'skipped',
    ])
    const runtimeConfig = runtime?.checks.find((check) => check.id === 'RUNTIME-CONFIG')
    expect(runtimeConfig?.groupKey).toBe('runtime')
    expect(runtimeConfig?.key).toBe('runtime:RUNTIME-CONFIG')
    expect(runtimeConfig?.reasonLabel).toBe('部署声明值与运行观察值不一致')
    expect(runtimeConfig?.evidence.map((item) => item.id)).toEqual(['E-RUNTIME-CONFIG-1'])
    expect(runtimeConfig?.evidenceIds).toEqual(['E-RUNTIME-CONFIG-1'])
    expect(runtimeConfig?.evidenceTotal).toBe(1)
    // 运行时配置对照：同版本同环境可直接比较，5 vs 3 冲突
    expect(runtimeConfig?.comparison).toMatchObject({
      declaredLabel: '部署声明',
      declaredValue: '5',
      observedLabel: '运行观察',
      observedValue: '3',
      comparable: true,
      conflict: true,
    })
    expect(runtimeConfig?.comparison?.notice).toContain('两值不一致，实际生效值待核实')

    const handoff = view.checks.find((group) => group.key === 'handoff')?.checks[0]
    expect(handoff?.key).toBe('handoff:HANDOFF-1')
    expect(handoff?.evidence.map((item) => item.id)).toEqual(['E-HANDOFF-1-1'])
    // 工具错误步骤使用 stage 域 error 状态
    const toolView = buildReportView(
      makeReport({ tool_errors: [{ tool: 'git', command: 'git diff', reason: 'git 不可用' }] })
    )
    const toolStep = toolView.reviewSteps.find((step) => step.id === '工具错误 · git')
    expect(toolStep?.status).toBe('error')
    expect(toolStep?.domain).toBe('stage')
  })

  it('中文状态、原因、事实标签与证据类型映射（未知码原样保留）', () => {
    expect(checkStatusLabel('ok')).toBe('已核实')
    expect(checkStatusLabel('issue')).toBe('存在分歧')
    expect(checkStatusLabel('unknown')).toBe('未知')
    expect(checkStatusLabel('skipped')).toBe('已跳过')
    expect(checkStatusLabel('weird')).toBe('未识别')
    expect(reasonLabel('declaration_runtime_conflict')).toBe('部署声明值与运行观察值不一致')
    expect(reasonLabel('snapshot_commit_mismatch,snapshot_meta_incomplete')).toBe(
      '快照提交与当前版本不一致；快照缺少版本/环境/采集时间元数据'
    )
    expect(reasonLabel('custom_reason')).toBe('custom_reason')
    expect(reasonLabel('')).toBe('')
    expect(factLabel('declared')).toBe('部署声明值')
    expect(factLabel('unknown_key')).toBe('unknown_key')
    expect(displayValue('true')).toBe('是')
    expect(displayValue('false')).toBe('否')
    expect(displayValue('unknown')).toBe('未知')
    expect(displayValue('')).toBe('未记录')
    expect(displayValue('5')).toBe('5')
    expect(evidenceKindLabel('deployment_declaration')).toBe('部署声明')
    expect(evidenceKindLabel('runtime_observation')).toBe('运行观察')
    expect(evidenceKindLabel('custom_kind')).toBe('custom_kind')
    expect(evidenceKindLabel('')).toBe('证据')
  })

  it('运行配置不可直接比较时先说明原因，仍保留两端数值', () => {
    const report = makeReport({
      runtime_checks: {
        summary: { ok: 0, issue: 0, unknown: 1, skipped: 0 },
        checks: [
          {
            id: 'RUNTIME-CONFIG',
            status: 'unknown',
            summary: '部署声明与运行观察不是同版本同环境，不能直接比较（仅分别展示）',
            reason: 'not_comparable_version_or_environment',
            facts: { declared: 5, observed: 3, conflict: false, comparison_scope: 'not_comparable' },
            version: { snapshot_id: 'rt', same_version: false, same_environment: true },
            evidence_ids: [],
          },
        ],
        evidence: [],
      },
    })
    const view = buildReportView(report)
    const check = view.checks.find((group) => group.key === 'runtime')?.checks[0]
    expect(check?.comparison).toMatchObject({
      comparable: false,
      conflict: null,
      declaredValue: '5',
      observedValue: '3',
    })
    expect(check?.comparison?.notice).toContain('版本或环境不一致')
    expect(check?.comparison?.notice).toContain('不可直接比较')
  })

  it('VIS-6a 比较依据互相矛盾或显式负面时优先降级，不得由摘要字段覆盖', () => {
    const contradictions: Array<[Record<string, unknown>, string]> = [
      [
        {
          reason: 'declaration_runtime_conflict',
          facts: { declared: 5, observed: 3, conflict: true, comparison_scope: 'same_version_same_env' },
          version: { snapshot_id: 'rt', same_version: false, same_environment: true },
        },
        'same_version=false 与 scope 矛盾',
      ],
      [
        {
          reason: 'declaration_runtime_conflict',
          facts: { declared: 5, observed: 3, conflict: true, comparison_scope: 'same_version_same_env' },
          version: { snapshot_id: 'rt', same_version: true, same_environment: false },
        },
        'same_environment=false 与 scope 矛盾',
      ],
      [
        {
          reason: 'not_comparable_version_or_environment',
          facts: { declared: 5, observed: 3, conflict: false, comparison_scope: 'not_comparable' },
          version: { snapshot_id: 'rt', same_version: true, same_environment: true },
        },
        'scope=not_comparable 与显式一致字段矛盾',
      ],
      [
        {
          reason: 'declaration_runtime_conflict',
          facts: { declared: 5, observed: 3, conflict: true },
          version: { snapshot_id: 'rt', same_version: false, same_environment: true },
        },
        'conflict=true 与显式 false 矛盾',
      ],
    ]
    for (const [raw, label] of contradictions) {
      const comparison = buildCheckComparison('runtime', raw)
      expect(comparison, label).not.toBeNull()
      expect(comparison?.comparable, label).toBe(false)
      expect(comparison?.conflict, label).toBeNull()
      expect(comparison?.notice, label).toContain('不可直接比较')
      expect(comparison?.notice, label).not.toContain('版本与环境一致')
    }

    // scope 声称同版本同环境但缺少显式绑定字段 → 未知而非可直接比较
    const missingBinding = buildCheckComparison('runtime', {
      facts: { declared: 5, observed: 3, comparison_scope: 'same_version_same_env' },
    })
    expect(missingBinding?.comparable).toBeNull()
    expect(missingBinding?.notice).toContain('缺少版本或环境')

    // 一致值、真实零与 false 保留，不因 falsy 被当作缺失
    const zeroComparison = buildCheckComparison('runtime', {
      facts: { declared: 0, observed: 0, conflict: false, comparison_scope: 'same_version_same_env' },
      version: { snapshot_id: 'rt', same_version: true, same_environment: true },
    })
    expect(zeroComparison).toMatchObject({
      declaredValue: '0',
      observedValue: '0',
      comparable: true,
      conflict: false,
    })
    const falseComparison = buildCheckComparison('runtime', {
      facts: { declared: false, observed: false, conflict: false, comparison_scope: 'same_version_same_env' },
      version: { snapshot_id: 'rt', same_version: true, same_environment: true },
    })
    expect(falseComparison).toMatchObject({
      declaredValue: '否',
      observedValue: '否',
      comparable: true,
      conflict: false,
    })
  })

  it('缺少比较依据时标记为未知而非冲突', () => {
    const report = makeReport({
      runtime_checks: {
        summary: { ok: 0, issue: 0, unknown: 1, skipped: 0 },
        checks: [
          {
            id: 'RUNTIME-CONFIG',
            status: 'unknown',
            summary: '缺少版本或环境是否一致的依据，不能直接比较声明与运行观察',
            reason: 'comparison_basis_missing',
            facts: { declared: 5, observed: 3, conflict: false, comparison_scope: 'not_comparable' },
            version: { snapshot_id: 'rt', same_version: null, same_environment: null },
            evidence_ids: [],
          },
        ],
        evidence: [],
      },
    })
    const view = buildReportView(report)
    const check = view.checks.find((group) => group.key === 'runtime')?.checks[0]
    expect(check?.comparison?.comparable).toBeNull()
    expect(check?.comparison?.conflict).toBeNull()
    expect(check?.comparison?.notice).toContain('缺少版本或环境是否一致的依据')
  })

  it('配置快照：声明值与观察值冲突可对照，未绑定当前版本时明确不可比较', () => {
    const bound = buildReportView(
      makeReport({
        config_checks: {
          summary: { ok: 0, issue: 1, unknown: 0, skipped: 0 },
          checks: [
            {
              id: 'CFG-TOP_K',
              key: 'TOP_K',
              status: 'issue',
              summary: '冲突',
              reason: 'declared_vs_observed_conflict',
              definition: { value: 5, locator: 'config.py#L1' },
              snapshot: {
                declared_value: 5,
                value: 3,
                conflict: true,
                historical: false,
                source_kind: 'declared',
              },
              evidence_ids: [],
            },
          ],
          evidence: [],
        },
      })
    )
    const boundCheck = bound.checks.find((group) => group.key === 'config')?.checks[0]
    expect(boundCheck?.comparison).toMatchObject({
      declaredLabel: '部署声明',
      declaredValue: '5',
      observedLabel: '配置快照观察值',
      observedValue: '3',
      comparable: true,
      conflict: true,
    })
    expect(boundCheck?.comparison?.notice).toContain('两值不一致，实际生效值待核实')
    // 配置事实从 definition / snapshot 汇总为中文标签
    const labels = boundCheck?.facts.map((fact) => fact.label) ?? []
    expect(labels).toContain('源码默认值')
    expect(labels).toContain('部署声明值')
    expect(labels).toContain('配置快照记录值')

    const unbound = buildReportView(
      makeReport({
        config_checks: {
          summary: { ok: 0, issue: 0, unknown: 1, skipped: 0 },
          checks: [
            {
              id: 'CFG-TOP_K',
              key: 'TOP_K',
              status: 'unknown',
              summary: '快照仅历史/未绑定当前版本',
              reason: 'snapshot_commit_mismatch',
              snapshot: {
                declared_value: 5,
                value: 3,
                conflict: false,
                historical: true,
                source_kind: 'declared',
              },
              evidence_ids: [],
            },
          ],
          evidence: [],
        },
      })
    )
    const unboundCheck = unbound.checks.find((group) => group.key === 'config')?.checks[0]
    expect(unboundCheck?.comparison?.comparable).toBe(false)
    expect(unboundCheck?.comparison?.notice).toContain('快照未绑定当前版本或环境')
    expect(unboundCheck?.comparison?.notice).toContain('快照提交与当前版本不一致')
    expect(unboundCheck?.facts.some((fact) => fact.label === '快照是否历史/未绑定')).toBe(true)
  })

  it('201 条记录：检查项保留完整证据索引与 ID 列表，页面按 20 条分页展示', () => {
    const records = Array.from({ length: 201 }, (_, index) => ({
      index,
      run_id: `run-${index}`,
      observed_at: `2026-12-24T10:${String(index % 60).padStart(2, '0')}:00+08:00`,
      commit: 'abc123',
      environment: index === 200 ? 'ci' : 'dev',
      status: index === 200 ? 'failed' : 'passed',
      unit: index === 200 ? 'failed' : 'passed',
      integration: index === 200 ? 'failed' : 'passed',
    }))
    const evidence = records.map((record) => ({
      id: `E-RT-${record.index + 1}`,
      kind: 'test_record',
      locator: `test_summary#/records/${record.index}`,
      run_id: record.run_id,
      status: record.status,
    }))
    const view = buildReportView(
      makeReport({
        config_checks: null,
        handoff_checks: null,
        runtime_checks: {
          summary: { ok: 0, issue: 1, unknown: 0, skipped: 0 },
          checks: [
            {
              id: 'RUNTIME-TESTS',
              status: 'issue',
              summary: '最新集成检查失败',
              records,
              evidence_ids: evidence.map((item) => item.id),
            },
          ],
          evidence,
        },
      })
    )
    const check = view.checks.find((group) => group.key === 'runtime')?.checks[0]
    expect(check?.evidence).toHaveLength(201)
    expect(check?.evidenceTotal).toBe(201)
    expect(check?.evidenceIds).toHaveLength(201)
    expect(check?.evidence[0].id).toBe('E-RT-201')
    expect(check?.evidence[0].locator).toBe('test_summary#/records/200')
    expect(check?.evidenceIds).toContain('E-RT-1')
    expect(check?.evidenceIds).toContain('E-RT-201')
  })
})
