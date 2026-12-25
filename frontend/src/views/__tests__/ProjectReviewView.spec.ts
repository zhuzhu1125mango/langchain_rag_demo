import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ProjectReviewView from '@/views/ProjectReviewView.vue'
import { MAX_REPORT_BYTES } from '@/utils/projectReport'

const VIEW_PATH = resolve(process.cwd(), 'src/views/ProjectReviewView.vue')
const UTILS_PATH = resolve(process.cwd(), 'src/utils/projectReport.ts')

function reportFixture(overrides: Record<string, unknown> = {}): Record<string, unknown> {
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
    workspace: { dirty: false, staged_count: 0, unstaged_count: 0, untracked_allowed_count: 0 },
    scope: {
      root: 'demo',
      file_count: 8,
      new_file_count: 0,
      excluded_by_default: ['环境文件/凭据'],
    },
    index: { markdown: [], python: [], parse_errors: [] },
    config_defaults: [],
    config_checks: {
      summary: { ok: 0, issue: 1, unknown: 0, skipped: 0 },
      checks: [
        {
          id: 'CFG-TOP_K',
          key: 'TOP_K',
          status: 'issue',
          summary: '声明与观测冲突（5 vs 3）',
          reason: 'declared_vs_observed_conflict',
          next: '核查覆盖来源后重跑',
          evidence_ids: ['E-CFG-1'],
        },
      ],
      evidence: [
        {
          id: 'E-CFG-1',
          kind: 'config',
          locator: 'config_snapshot#/values/TOP_K',
          key: 'TOP_K',
          value: 3,
        },
      ],
    },
    runtime_checks: {
      runtime_snapshot: { snapshot_id: 'runtime-v1', synthetic: true },
      test_summary: { record_count: 1 },
      summary: { ok: 0, issue: 0, unknown: 1, skipped: 1 },
      checks: [
        {
          id: 'RUNTIME-TESTS',
          status: 'unknown',
          summary: '本次集成检查跳过',
          reason: 'integration_skipped',
          next: '补跑集成检查并重采',
          records: [
            {
              index: 0,
              run_id: 'local-current',
              commit: '4541ff5',
              environment: 'local',
              status: 'partial',
              unit: 'passed',
              integration: 'skipped',
            },
          ],
          evidence_ids: [],
        },
        {
          id: 'RUNTIME-CONTAINERS',
          status: 'skipped',
          summary: '容器未运行',
          next: '需要在线检查时手动启动并重采',
          evidence_ids: [],
        },
      ],
      evidence: [
        {
          id: 'E-RT-1',
          kind: 'deployment_declaration',
          locator: 'runtime_snapshot#/deployment_declaration',
          value: 5,
          environment: 'prod',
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
          summary: 'H-NEW 撤销 H-OLD，无需重建',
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
          evidence_ids: ['E-HO-1'],
        },
      ],
      evidence: [
        {
          id: 'E-HO-1',
          kind: 'handoff_record',
          locator: 'docs/handoff-new.md#L3-L4',
          record_id: 'H-NEW',
          observed_at: '2026-12-10',
          status: 'adopted',
          statement: '撤销旧建议',
        },
      ],
    },
    skipped: [{ path: '.gitignore', reason: 'unsupported_type' }],
    evidence_gaps: [],
    tool_errors: [],
    issues: [
      {
        id: 'CFG-TOP_K',
        source: 'config_check',
        summary: '声明与观测冲突（5 vs 3）',
        reason: 'declared_vs_observed_conflict',
      },
    ],
    ...overrides,
  }
}

function makeFile(content: string, name = 'report.json', options: { text?: boolean } = {}): File {
  const file = new File([content], name, { type: 'application/json' })
  if (options.text !== false) {
    Object.defineProperty(file, 'text', { value: () => Promise.resolve(content) })
  }
  return file
}

async function importFile(wrapper: ReturnType<typeof mount>, file: File): Promise<void> {
  const input = wrapper.find('[data-testid="report-file-input"]')
  Object.defineProperty(input.element, 'files', {
    value: [file],
    configurable: true,
  })
  await input.trigger('change')
  await flushPromises()
}

describe('ProjectReviewView', () => {
  it('初始展示空状态、导入入口与安全边界说明', () => {
    const wrapper = mount(ProjectReviewView)
    expect(wrapper.find('[data-testid="empty-state"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="empty-state"]').text()).toContain('尚未导入报告')
    expect(wrapper.find('[data-testid="import-report"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="export-report"]').exists()).toBe(false)
    const notes = wrapper.find('[data-testid="security-notes"]').text()
    expect(notes).toContain('不上传到服务器')
    expect(notes).toContain('不执行报告内的任意脚本')
    expect(notes).toContain('不自动加载报告内的外链')
    expect(notes).toContain('不打开任意本地路径')
  })

  it('导入合法报告后按结论→证据→如何复核展示，并标出合成夹具', async () => {
    const wrapper = mount(ProjectReviewView)
    await importFile(wrapper, makeFile(JSON.stringify(reportFixture())))

    expect(wrapper.find('[data-testid="import-error"]').exists()).toBe(false)
    const meta = wrapper.find('[data-testid="report-meta"]').text()
    expect(meta).toContain('demo-project')
    expect(meta).toContain('退出码 1 · issues')
    expect(meta).toContain('存在已证实问题')
    expect(wrapper.find('[data-testid="synthetic-warning"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="synthetic-warning"]').text()).toContain('合成夹具')

    // 顺序：结论 → 证据 → 如何复核
    const html = wrapper.html()
    const conclusionAt = html.indexOf('data-testid="section-conclusion"')
    const evidenceAt = html.indexOf('data-testid="section-evidence"')
    const reviewAt = html.indexOf('data-testid="section-review"')
    expect(conclusionAt).toBeGreaterThan(-1)
    expect(evidenceAt).toBeGreaterThan(conclusionAt)
    expect(reviewAt).toBeGreaterThan(evidenceAt)

    // 结论：检查汇总、前三项建议、已证实问题、缺失项
    expect(wrapper.find('[data-testid="recommendations"]').text()).toContain('核查覆盖来源后重跑')
    const recommendations = wrapper.findAll('[data-testid="recommendations"] li')
    expect(recommendations.length).toBe(2)
    expect(recommendations[0].text()).toContain('CFG-TOP_K')
    expect(recommendations[1].text()).toContain('RUNTIME-TESTS')
    expect(wrapper.find('[data-testid="findings"]').text()).toContain('声明与观测冲突')
    expect(wrapper.find('[data-testid="gaps"]').text()).toContain('证据缺口 0')

    // 证据：扫描范围、默认排除、跳过项、证据条目与定位
    const scope = wrapper.find('[data-testid="scope-card"]').text()
    expect(scope).toContain('abc123')
    expect(scope).toContain('def456')
    expect(scope).toContain('环境文件/凭据')
    expect(scope).toContain('.gitignore')
    expect(scope).toContain('共 8 个文件')
    const evidence = wrapper.find('[data-testid="evidence-list"]').text()
    expect(evidence).toContain('config_snapshot#/values/TOP_K')
    expect(evidence).toContain('runtime_snapshot#/deployment_declaration')
    expect(evidence).toContain('docs/handoff-new.md#L3-L4')
    expect(evidence).toContain('TOP_K = 3')

    // 如何复核：非 ok 检查项、记录行、下一步与定位
    const review = wrapper.find('[data-testid="review-steps"]').text()
    expect(review).toContain('CFG-TOP_K')
    expect(review).toContain('RUNTIME-TESTS')
    expect(review).toContain('RUNTIME-CONTAINERS')
    expect(review).toContain('补跑集成检查并重采')
    expect(review).toContain('python -m scripts.project_audit')
    expect(wrapper.find('[data-testid="export-report"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="export-report-bottom"]').exists()).toBe(true)
    // M2-04 追问入口随报告出现，默认收起（不自动发请求）
    expect(wrapper.find('[data-testid="qa-section"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="open-qa-panel"]').exists()).toBe(true)

    // 交接记录 ok 只在结论中展示，不进入复核步骤
    expect(wrapper.find('[data-testid="group-handoff"]').text()).toContain('HANDOFF-1')
    expect(review).not.toContain('HANDOFF-1')
  })

  it('交接记录当前/历史记录进入证据详情，测试记录行进入检查项', async () => {
    const wrapper = mount(ProjectReviewView)
    await importFile(wrapper, makeFile(JSON.stringify(reportFixture())))
    const html = wrapper.html()
    expect(html).toContain('测试记录 #0')
    expect(html).toContain('local-current')
    expect(html).toContain('当前记录 H-NEW')
    expect(html).toContain('历史记录 H-OLD')
  })

  it('非法 JSON 显示错误并清空上一次报告', async () => {
    const wrapper = mount(ProjectReviewView)
    await importFile(wrapper, makeFile(JSON.stringify(reportFixture())))
    expect(wrapper.find('[data-testid="report-meta"]').exists()).toBe(true)

    await importFile(wrapper, makeFile('{not-json', 'bad.json'))
    expect(wrapper.find('[data-testid="report-meta"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="empty-state"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="import-error"]').text()).toContain('不是有效的 JSON')
  })

  it('版本不支持或缺少必需字段时提示具体原因', async () => {
    const wrapper = mount(ProjectReviewView)
    await importFile(wrapper, makeFile(JSON.stringify(reportFixture({ schema_version: 2 }))))
    expect(wrapper.find('[data-testid="import-error"]').text()).toContain(
      '不支持的报告版本：需要 schema_version=1'
    )
    await importFile(
      wrapper,
      makeFile(JSON.stringify({ ...reportFixture(), report_id: '' }), 'bad.json')
    )
    expect(wrapper.find('[data-testid="import-error"]').text()).toContain('report_id')
    expect(wrapper.find('[data-testid="synthetic-warning"]').exists()).toBe(false)
  })

  it('报告文件过大时拒绝读取并提示', async () => {
    const wrapper = mount(ProjectReviewView)
    const file = makeFile('{}', 'huge.json', { text: false })
    Object.defineProperty(file, 'size', { value: MAX_REPORT_BYTES + 1 })
    await importFile(wrapper, file)
    expect(wrapper.find('[data-testid="import-error"]').text()).toContain('报告文件过大')
    expect(wrapper.find('[data-testid="report-meta"]').exists()).toBe(false)
  })

  it('报告中的 HTML/脚本只作为纯文本转义显示，不生成可执行标签', async () => {
    const wrapper = mount(ProjectReviewView)
    const payload = reportFixture({
      project_id: '<script>alert(1)</script>',
      evidence_gaps: [
        {
          kind: '<img src=x onerror=alert(1)>',
          path: '<script>evil()</script>',
          reason: '<b>bold</b>',
        },
      ],
    })
    await importFile(wrapper, makeFile(JSON.stringify(payload)))
    expect(wrapper.find('script').exists()).toBe(false)
    expect(wrapper.find('img').exists()).toBe(false)
    expect(wrapper.find('iframe').exists()).toBe(false)
    const metaHtml = wrapper.find('[data-testid="report-meta"]').html()
    expect(metaHtml).toContain('&lt;script&gt;alert(1)&lt;/script&gt;')
    expect(metaHtml).not.toContain('<script>alert(1)</script>')
    const gapsText = wrapper.find('[data-testid="gaps"]').text()
    expect(gapsText).toContain('<script>evil()</script>')
    expect(gapsText).toContain('<b>bold</b>')
  })

  it('导出按钮下载原始报告并对文件名做安全清洗', async () => {
    const createObjectURL = vi.fn(() => 'blob:report')
    const revokeObjectURL = vi.fn()
    vi.stubGlobal('URL', { createObjectURL, revokeObjectURL })
    let downloaded = ''
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement
    ) {
      downloaded = this.download
    })
    try {
      const wrapper = mount(ProjectReviewView)
      await importFile(
        wrapper,
        makeFile(JSON.stringify(reportFixture({ report_id: '../../evil' })))
      )
      await wrapper.find('[data-testid="export-report"]').trigger('click')
      expect(createObjectURL).toHaveBeenCalledTimes(1)
      expect(downloaded).toBe('project-report-evil.json')
      expect(downloaded).not.toContain('/')
      expect(downloaded).not.toContain('..')
    } finally {
      vi.unstubAllGlobals()
      vi.restoreAllMocks()
    }
  })

  it('组件与工具源码不使用 v-html / 动态执行 / 网络请求', () => {
    const viewSource = readFileSync(VIEW_PATH, 'utf8')
    const utilsSource = readFileSync(UTILS_PATH, 'utf8')
    for (const source of [viewSource, utilsSource]) {
      expect(source).not.toMatch(/v-html\s*=/)
      expect(source).not.toMatch(/\.innerHTML\s*=/)
      expect(source).not.toMatch(/\.outerHTML\s*=/)
      expect(source).not.toMatch(/eval\s*\(/)
      expect(source).not.toMatch(/new Function/)
      expect(source).not.toMatch(/fetch\s*\(/)
      expect(source).not.toMatch(/XMLHttpRequest/)
      expect(source).not.toMatch(/window\.open/)
      expect(source).not.toMatch(/location\.href/)
    }
    expect(viewSource).not.toMatch(/<iframe|<object|<embed|<img/)
  })
})

describe('ProjectReviewView 分页与一致性提示', () => {
  it('201 条测试记录时首屏展示决定性失败记录并可分页', async () => {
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
    const report = reportFixture({
      runtime_checks: {
        checks: [
          {
            id: 'RUNTIME-TESTS',
            status: 'issue',
            summary: '最新集成失败',
            next: '修复失败测试后重跑',
            records,
            evidence_ids: evidence.map((item) => item.id),
          },
        ],
        evidence,
        summary: { ok: 0, issue: 1, unknown: 0, skipped: 0 },
      },
    })
    const wrapper = mount(ProjectReviewView)
    await importFile(wrapper, makeFile(JSON.stringify(report)))
    const pager = wrapper.find('[data-testid="extra-pager"]')
    expect(pager.exists()).toBe(true)
    expect(pager.text()).toContain('共 201 条')
    const firstPage = wrapper.find('[data-testid="check-extra-lines"]').text()
    expect(firstPage).toContain('测试记录 #200')
    expect(firstPage).toContain('run-200')
    expect(firstPage).not.toContain('测试记录 #0：')
    expect(wrapper.find('[data-testid="evidence-list"]').text()).toContain(
      'test_summary#/records/200'
    )
    await wrapper.find('[data-testid="extra-next"]').trigger('click')
    expect(wrapper.find('[data-testid="check-extra-lines"]').text()).toContain('测试记录 #')
    expect(wrapper.find('[data-testid="extra-pager"]').text()).toContain('第 2 / 21 页')
  })

  it('拒绝状态与退出码矛盾的报告并展示错误', async () => {
    const wrapper = mount(ProjectReviewView)
    await importFile(
      wrapper,
      makeFile(JSON.stringify(reportFixture({ exit_code: 1, status: 'ok' })))
    )
    expect(wrapper.find('[data-testid="import-error"]').text()).toContain('状态与退出码不一致')
    expect(wrapper.find('[data-testid="report-meta"]').exists()).toBe(false)
  })
})
