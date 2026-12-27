import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ProjectReviewView from '@/views/ProjectReviewView.vue'
import ProjectQaPanel from '@/components/ProjectQaPanel.vue'
import { MAX_REPORT_BYTES } from '@/utils/projectReport'

const VIEW_PATH = resolve(process.cwd(), 'src/views/ProjectReviewView.vue')
const UTILS_PATH = resolve(process.cwd(), 'src/utils/projectReport.ts')
const LIST_PATH = resolve(process.cwd(), 'src/components/project-review/ReportCheckList.vue')
const DETAIL_PATH = resolve(process.cwd(), 'src/components/project-review/ReportCheckDetail.vue')
const QA_PATH = resolve(process.cwd(), 'src/components/ProjectQaPanel.vue')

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

function selectedCheckKey(wrapper: ReturnType<typeof mount>): string | null {
  const item = wrapper.find('[data-selected="true"]')
  return item.exists() ? (item.attributes('data-check-key') ?? null) : null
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

  it('导入合法报告后首屏展示核心结论、中文状态与首个待处理事项', async () => {
    const wrapper = mount(ProjectReviewView)
    await importFile(wrapper, makeFile(JSON.stringify(reportFixture())))

    expect(wrapper.find('[data-testid="import-error"]').exists()).toBe(false)
    const meta = wrapper.find('[data-testid="report-meta"]').text()
    expect(meta).toContain('demo-project')
    expect(meta).toContain('退出码 1 · issues')
    expect(meta).toContain('存在已证实问题')
    expect(wrapper.find('[data-testid="synthetic-warning"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="synthetic-warning"]').text()).toContain('合成夹具')

    // 首屏核心结论：中文计数 + 首个待处理事项 + 中文异常原因
    const core = wrapper.find('[data-testid="core-conclusion"]')
    expect(core.find('[data-testid="core-conclusion-headline"]').text()).toBe(
      '1 项检查未通过，1 项证据不足'
    )
    const totals = wrapper.find('[data-testid="check-totals"]').text()
    expect(totals).toContain('已核实 1')
    expect(totals).toContain('存在分歧 1')
    expect(totals).toContain('未知 1')
    expect(totals).toContain('已跳过 1')
    const firstPending = wrapper.find('[data-testid="first-pending"]')
    expect(firstPending.text()).toContain('CFG-TOP_K')
    expect(firstPending.text()).toContain('存在分歧')
    expect(firstPending.find('[data-testid="first-pending-reason"]').text()).toContain(
      '部署声明值与快照观察值不一致'
    )
    expect(wrapper.find('[data-testid="report-meta"]').text()).toContain('合成快照')

    // 顺序：结论 → 证据 → 如何复核
    const html = wrapper.html()
    const conclusionAt = html.indexOf('data-testid="section-conclusion"')
    const evidenceAt = html.indexOf('data-testid="section-evidence"')
    const reviewAt = html.indexOf('data-testid="section-review"')
    expect(conclusionAt).toBeGreaterThan(-1)
    expect(evidenceAt).toBeGreaterThan(conclusionAt)
    expect(reviewAt).toBeGreaterThan(evidenceAt)

    // 结论：前三项建议、已证实问题、缺失项
    expect(wrapper.find('[data-testid="recommendations"]').text()).toContain('核查覆盖来源后重跑')
    const recommendations = wrapper.findAll('[data-testid="recommendations"] li')
    expect(recommendations.length).toBe(2)
    expect(recommendations[0].text()).toContain('CFG-TOP_K')
    expect(recommendations[1].text()).toContain('RUNTIME-TESTS')
    expect(wrapper.find('[data-testid="findings"]').text()).toContain('声明与观测冲突')
    expect(wrapper.find('[data-testid="gaps"]').text()).toContain('证据缺口 0')

    // 检查项列表使用中文状态标签（颜色/图标非唯一信号）
    const configItem = wrapper.find('[data-testid="check-item-config-CFG-TOP_K"]')
    expect(configItem.text()).toContain('存在分歧')
    expect(configItem.text()).toContain('声明与观测冲突')
    expect(wrapper.find('[data-testid="check-item-runtime-RUNTIME-TESTS"]').text()).toContain('未知')
    expect(wrapper.find('[data-testid="check-item-runtime-RUNTIME-CONTAINERS"]').text()).toContain(
      '已跳过'
    )
    expect(wrapper.find('[data-testid="check-item-handoff-HANDOFF-1"]').text()).toContain('已核实')

    // 默认选中首个待处理项 CFG-TOP_K，详情与证据联动
    expect(selectedCheckKey(wrapper)).toBe('config:CFG-TOP_K')
    const detail = wrapper.find('[data-testid="check-detail"]')
    expect(detail.find('[data-testid="detail-heading"]').text()).toContain('CFG-TOP_K')
    expect(detail.find('[data-testid="check-summary"]').text()).toContain('声明与观测冲突')
    const reason = detail.find('[data-testid="check-reason"]').text()
    expect(reason).toContain('部署声明值与快照观察值不一致')
    expect(reason).toContain('declared_vs_observed_conflict')
    const evidence = detail.find('[data-testid="evidence-list"]')
    expect(evidence.text()).toContain('E-CFG-1')
    expect(evidence.text()).toContain('config_snapshot#/values/TOP_K')
    expect(evidence.text()).toContain('TOP_K = 3')
    expect(evidence.text()).not.toContain('E-RT-1')
    expect(evidence.text()).not.toContain('E-HO-1')

    // 全部证据条目保留完整列表
    const allEvidence = wrapper.find('[data-testid="all-evidence"]').text()
    expect(allEvidence).toContain('E-CFG-1')
    expect(allEvidence).toContain('E-RT-1')
    expect(allEvidence).toContain('E-HO-1')
    expect(allEvidence).toContain('runtime_snapshot#/deployment_declaration')

    // 证据区保留扫描范围与版本身份
    const scope = wrapper.find('[data-testid="scope-card"]').text()
    expect(scope).toContain('abc123')
    expect(scope).toContain('def456')
    expect(scope).toContain('环境文件/凭据')
    expect(scope).toContain('.gitignore')
    expect(scope).toContain('共 8 个文件')

    // 如何复核：非 ok 检查项、下一步与定位
    const review = wrapper.find('[data-testid="review-steps"]').text()
    expect(review).toContain('CFG-TOP_K')
    expect(review).toContain('RUNTIME-TESTS')
    expect(review).toContain('RUNTIME-CONTAINERS')
    expect(review).toContain('补跑集成检查并重采')
    expect(review).toContain('python -m scripts.project_audit')
    expect(review).toContain('本次集成检查被跳过')
    expect(wrapper.find('[data-testid="export-report"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="export-report-bottom"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="import-report"]').text()).toBe('更换报告')
    // M2-04 追问入口随报告出现，默认收起（不自动发请求）
    expect(wrapper.find('[data-testid="qa-section"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="open-qa-panel"]').exists()).toBe(true)
  })

  it('点击检查项联动详情与证据，交接记录与测试记录在详情中可查', async () => {
    const wrapper = mount(ProjectReviewView)
    await importFile(wrapper, makeFile(JSON.stringify(reportFixture())))

    // 切到交接记录：详情显示当前/历史记录与关联证据
    await wrapper.find('[data-testid="check-item-handoff-HANDOFF-1"]').trigger('click')
    expect(selectedCheckKey(wrapper)).toBe('handoff:HANDOFF-1')
    const handoffDetail = wrapper.find('[data-testid="check-detail"]')
    expect(handoffDetail.find('[data-testid="check-summary"]').text()).toContain('无需重建')
    expect(handoffDetail.find('[data-testid="check-extra-lines"]').text()).toContain('当前记录 H-NEW')
    expect(handoffDetail.find('[data-testid="check-extra-lines"]').text()).toContain('历史记录 H-OLD')
    const handoffEvidence = handoffDetail.find('[data-testid="evidence-list"]').text()
    expect(handoffEvidence).toContain('E-HO-1')
    expect(handoffEvidence).toContain('docs/handoff-new.md#L3-L4')
    expect(handoffEvidence).toContain('H-NEW')

    // 切到测试记录：详情显示测试记录行；无关联证据时提示明确
    await wrapper.find('[data-testid="check-item-runtime-RUNTIME-TESTS"]').trigger('click')
    expect(selectedCheckKey(wrapper)).toBe('runtime:RUNTIME-TESTS')
    const testsDetail = wrapper.find('[data-testid="check-detail"]')
    expect(testsDetail.find('[data-testid="check-extra-lines"]').text()).toContain('测试记录 #0')
    expect(testsDetail.find('[data-testid="check-extra-lines"]').text()).toContain('local-current')
    expect(testsDetail.find('[data-testid="evidence-list"]').text()).toContain(
      '报告未包含检查证据条目'
    )
    expect(wrapper.find('[data-testid="check-detail"]').text()).not.toContain('E-CFG-1')
    // 交接记录 ok 只在结论/证据中展示，不进入复核步骤
    expect(wrapper.find('[data-testid="review-steps"]').text()).not.toContain('HANDOFF-1')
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
    const sources = [VIEW_PATH, UTILS_PATH, LIST_PATH, DETAIL_PATH, QA_PATH].map((path) =>
      readFileSync(path, 'utf8')
    )
    for (const source of sources) {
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
    const viewSource = readFileSync(VIEW_PATH, 'utf8')
    expect(viewSource).not.toMatch(/<iframe|<object|<embed|<img/)
  })
})

describe('ProjectReviewView 配置对照与状态语义', () => {
  function runtimeConfigReport(overrides: Record<string, unknown> = {}) {
    return reportFixture({
      config_checks: null,
      handoff_checks: null,
      issues: [
        {
          id: 'RUNTIME-CONFIG',
          source: 'runtime_check',
          summary: 'KB_HYBRID_RERANK_TOP_K 冲突',
          reason: 'declaration_runtime_conflict',
        },
      ],
      runtime_checks: {
        summary: { ok: 0, issue: 1, unknown: 0, skipped: 0 },
        checks: [
          {
            id: 'RUNTIME-CONFIG',
            status: 'issue',
            summary: 'KB_HYBRID_RERANK_TOP_K 冲突：部署声明 5 vs 运行快照 3，实际生效值待核实',
            reason: 'declaration_runtime_conflict',
            next: '核查覆盖来源后重新采集',
            facts: { declared: 5, observed: 3, conflict: true, comparison_scope: 'same_version_same_env' },
            version: { snapshot_id: 'rt-1', same_version: true, same_environment: true },
            evidence_ids: ['E-RUNTIME-CONFIG-1', 'E-RUNTIME-CONFIG-2'],
          },
        ],
        evidence: [
          {
            id: 'E-RUNTIME-CONFIG-1',
            kind: 'deployment_declaration',
            locator: 'runtime_snapshot#/deployment_declaration',
            value: 5,
            environment: 'prod',
          },
          {
            id: 'E-RUNTIME-CONFIG-2',
            kind: 'runtime_observation',
            locator: 'runtime_snapshot#/runtime_observation',
            value: 3,
            environment: 'prod',
          },
        ],
        ...overrides,
      },
    })
  }

  it('同版本同环境：两列对照展示声明 5 与观察 3，并说明实际生效值待核实', async () => {
    const wrapper = mount(ProjectReviewView)
    await importFile(wrapper, makeFile(JSON.stringify(runtimeConfigReport())))
    const comparison = wrapper.find('[data-testid="comparison"]')
    expect(comparison.exists()).toBe(true)
    expect(comparison.text()).toContain('配置声明与观察值对照')
    expect(comparison.find('[data-testid="comparison-declared"]').text()).toBe('5')
    expect(comparison.find('[data-testid="comparison-observed"]').text()).toBe('3')
    expect(comparison.text()).toContain('部署声明')
    expect(comparison.text()).toContain('运行观察')
    expect(comparison.find('[data-testid="comparison-result"]').text()).toContain(
      '两值不一致，实际生效值待核实'
    )
    expect(comparison.find('[data-testid="comparison-notice"]').exists()).toBe(false)
    const facts = wrapper.find('[data-testid="check-facts"]').text()
    expect(facts).toContain('部署声明值')
    expect(facts).toContain('版本一致')
    expect(facts).toContain('是')
  })

  it('版本或环境不一致时先说明不可直接比较，再分别展示两端数值', async () => {
    const report = runtimeConfigReport({
      summary: { ok: 0, issue: 0, unknown: 1, skipped: 0 },
      checks: [
        {
          id: 'RUNTIME-CONFIG',
          status: 'unknown',
          summary: '部署声明与运行观察不是同版本同环境，不能直接比较（仅分别展示）',
          reason: 'not_comparable_version_or_environment',
          next: '采集同版本、同环境后重跑',
          facts: { declared: 5, observed: 3, conflict: false, comparison_scope: 'not_comparable' },
          version: { snapshot_id: 'rt-1', same_version: false, same_environment: true },
          evidence_ids: ['E-RUNTIME-CONFIG-1', 'E-RUNTIME-CONFIG-2'],
        },
      ],
    })
    const wrapper = mount(ProjectReviewView)
    await importFile(wrapper, makeFile(JSON.stringify(report)))
    const comparison = wrapper.find('[data-testid="comparison"]')
    expect(comparison.find('[data-testid="comparison-notice"]').text()).toContain('不可直接比较')
    expect(comparison.find('[data-testid="comparison-result"]').exists()).toBe(false)
    expect(comparison.find('[data-testid="comparison-declared"]').text()).toBe('5')
    expect(comparison.find('[data-testid="comparison-observed"]').text()).toBe('3')
    // 不可比较时仍保留中文状态与原因
    expect(wrapper.find('[data-testid="check-detail"]').text()).toContain('未知')
    expect(wrapper.find('[data-testid="check-reason"]').text()).toContain(
      '部署声明与运行观察不是同版本同环境，不能直接比较'
    )
  })

  it('配置快照声明与观察值对照：已绑定可比较，未绑定当前版本先说明不可比较', async () => {
    const bound = reportFixture({
      config_checks: {
        summary: { ok: 0, issue: 1, unknown: 0, skipped: 0 },
        checks: [
          {
            id: 'CFG-TOP_K',
            key: 'TOP_K',
            status: 'issue',
            summary: '快照记录值 3 与部署声明值 5 冲突',
            reason: 'declared_vs_observed_conflict',
            next: '核查覆盖来源后重跑',
            snapshot: {
              declared_value: 5,
              value: 3,
              conflict: true,
              historical: false,
              source_kind: 'declared',
              environment: 'prod',
            },
            evidence_ids: ['E-CFG-1'],
          },
        ],
        evidence: [
          { id: 'E-CFG-1', kind: 'snapshot', locator: 'snapshot#values.TOP_K', key: 'TOP_K', value: 3 },
        ],
      },
    })
    const wrapper = mount(ProjectReviewView)
    await importFile(wrapper, makeFile(JSON.stringify(bound)))
    let comparison = wrapper.find('[data-testid="comparison"]')
    expect(comparison.find('[data-testid="comparison-declared"]').text()).toBe('5')
    expect(comparison.find('[data-testid="comparison-observed"]').text()).toBe('3')
    expect(comparison.find('[data-testid="comparison-result"]').text()).toContain('两值不一致')

    const unbound = reportFixture({
      config_checks: {
        summary: { ok: 0, issue: 0, unknown: 1, skipped: 0 },
        checks: [
          {
            id: 'CFG-TOP_K',
            key: 'TOP_K',
            status: 'unknown',
            summary: '快照仅历史/未绑定当前版本，当前生效值未知',
            reason: 'snapshot_commit_mismatch',
            next: '用当前 HEAD 重新采集',
            snapshot: {
              declared_value: 5,
              value: 3,
              conflict: false,
              historical: true,
              source_kind: 'declared',
            },
            evidence_ids: ['E-CFG-1'],
          },
        ],
        evidence: [
          { id: 'E-CFG-1', kind: 'snapshot', locator: 'snapshot#values.TOP_K', key: 'TOP_K', value: 3 },
        ],
      },
    })
    await importFile(wrapper, makeFile(JSON.stringify(unbound), 'unbound.json'))
    comparison = wrapper.find('[data-testid="comparison"]')
    expect(comparison.find('[data-testid="comparison-notice"]').text()).toContain(
      '快照未绑定当前版本或环境'
    )
    expect(comparison.find('[data-testid="comparison-notice"]').text()).toContain(
      '快照提交与当前版本不一致'
    )
    expect(comparison.find('[data-testid="comparison-result"]').exists()).toBe(false)
  })
})

describe('ProjectReviewView 范围筛选、联动定位与返回', () => {
  it('切换待核实范围时选中项不可见则切到可见项，无待核实项进入空态', async () => {
    const wrapper = mount(ProjectReviewView)
    await importFile(wrapper, makeFile(JSON.stringify(reportFixture())))

    // 先选中 ok 的交接记录，再切到待核实：自动切换到第一个可见待核实项
    await wrapper.find('[data-testid="check-item-handoff-HANDOFF-1"]').trigger('click')
    expect(selectedCheckKey(wrapper)).toBe('handoff:HANDOFF-1')
    await wrapper.find('[data-testid="filter-pending"]').trigger('click')
    expect(wrapper.find('[data-testid="filter-pending"]').attributes('aria-pressed')).toBe('true')
    expect(wrapper.find('[data-testid="check-item-handoff-HANDOFF-1"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="group-handoff"]').text()).toContain('无待核实项')
    expect(selectedCheckKey(wrapper)).toBe('config:CFG-TOP_K')
    expect(wrapper.find('[data-testid="detail-heading"]').text()).toContain('CFG-TOP_K')
    // 切回全部后 ok 项重新可见
    await wrapper.find('[data-testid="filter-all"]').trigger('click')
    expect(wrapper.find('[data-testid="check-item-handoff-HANDOFF-1"]').exists()).toBe(true)

    // 只有 ok / skipped 的报告：待核实范围为空态
    const okOnly = reportFixture({
      config_checks: null,
      runtime_checks: {
        summary: { ok: 0, issue: 0, unknown: 0, skipped: 1 },
        checks: [{ id: 'RUNTIME-CONTAINERS', status: 'skipped', summary: '容器未运行', evidence_ids: [] }],
        evidence: [],
      },
      handoff_checks: {
        summary: { ok: 1, issue: 0, unknown: 0, skipped: 0 },
        checks: [{ id: 'HANDOFF-1', status: 'ok', summary: '无需重建', evidence_ids: [] }],
        evidence: [],
      },
      issues: [],
      exit_code: 0,
      status: 'ok',
    })
    await importFile(wrapper, makeFile(JSON.stringify(okOnly), 'ok-only.json'))
    expect(wrapper.find('[data-testid="core-conclusion-headline"]').text()).toContain(
      '未发现待核实事项'
    )
    expect(wrapper.find('[data-testid="no-pending"]').exists()).toBe(true)
    await wrapper.find('[data-testid="filter-pending"]').trigger('click')
    expect(wrapper.find('[data-testid="list-empty"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="detail-empty-title"]').text()).toBe('当前范围没有待核实项')
  })

  it('从结论查看证据、从追问引用定位证据，返回后恢复选中、筛选与焦点', async () => {
    const wrapper = mount(ProjectReviewView, { attachTo: document.body })
    try {
      await importFile(wrapper, makeFile(JSON.stringify(reportFixture())))

      // 1) 结论「查看证据」：选中首个待处理项并高亮其第一条证据
      const jumpBtn = wrapper.find('[data-testid="view-first-evidence"]')
      ;(jumpBtn.element as HTMLElement).focus()
      await jumpBtn.trigger('click')
      await flushPromises()
      expect(wrapper.find('[data-testid="evidence-item-E-CFG-1"]').attributes('data-located')).toBe(
        'true'
      )
      expect(wrapper.find('[data-testid="return-from-evidence"]').exists()).toBe(true)
      await wrapper.find('[data-testid="return-from-evidence"]').trigger('click')
      await flushPromises()
      expect(
        wrapper.find('[data-testid="evidence-item-E-CFG-1"]').attributes('data-located')
      ).toBeUndefined()
      expect(wrapper.find('[data-testid="return-from-evidence"]').exists()).toBe(false)
      expect((document.activeElement as HTMLElement | null)?.getAttribute('data-testid')).toBe(
        'view-first-evidence'
      )

      // 2) 待核实范围下从追问引用定位到被筛选隐藏的 ok 检查项
      await wrapper.find('[data-testid="filter-pending"]').trigger('click')
      expect(selectedCheckKey(wrapper)).toBe('config:CFG-TOP_K')
      const qa = wrapper.findComponent(ProjectQaPanel)
      qa.vm.$emit('locate-evidence', { id: 'E-HO-1', locator: 'docs/handoff-new.md#L3-L4' })
      await flushPromises()
      // 定位时自动切回全部以显示 ok 项，并高亮证据
      expect(wrapper.find('[data-testid="filter-all"]').attributes('aria-pressed')).toBe('true')
      expect(selectedCheckKey(wrapper)).toBe('handoff:HANDOFF-1')
      expect(wrapper.find('[data-testid="evidence-item-E-HO-1"]').attributes('data-located')).toBe(
        'true'
      )
      expect(wrapper.find('[data-testid="check-detail"]').text()).toContain('E-HO-1')
      // 返回恢复原筛选与选中项
      await wrapper.find('[data-testid="return-from-evidence"]').trigger('click')
      await flushPromises()
      expect(wrapper.find('[data-testid="filter-pending"]').attributes('aria-pressed')).toBe('true')
      expect(selectedCheckKey(wrapper)).toBe('config:CFG-TOP_K')
      expect(wrapper.find('[data-testid="evidence-item-E-HO-1"]').exists()).toBe(false)
      expect(wrapper.find('[data-testid="return-from-evidence"]').exists()).toBe(false)
    } finally {
      wrapper.unmount()
    }
  })

  it('切换报告时丢弃迟到的旧报告读取结果，不覆盖新报告或错误', async () => {
    const wrapper = mount(ProjectReviewView)
    let resolveSlow!: (value: string) => void
    const slow = makeFile('{}', 'slow.json', { text: false })
    Object.defineProperty(slow, 'text', {
      value: () => new Promise<string>((resolve) => (resolveSlow = resolve)),
    })
    const fastReport = reportFixture({
      report_id: 'fast-report',
      run_id: 'fast-run',
      status: 'issues',
      exit_code: 1,
    })

    // 开始读取慢报告，再导入快报告
    await importFile(wrapper, slow)
    await importFile(wrapper, makeFile(JSON.stringify(fastReport), 'fast.json'))
    expect(wrapper.find('[data-testid="report-meta"]').text()).toContain('fast-run')
    expect(wrapper.find('[data-testid="import-error"]').exists()).toBe(false)

    // 慢报告迟到完成：不得覆盖当前快报告
    resolveSlow(JSON.stringify(reportFixture({ report_id: 'slow-report', run_id: 'slow-run' })))
    await flushPromises()
    expect(wrapper.find('[data-testid="report-meta"]').text()).toContain('fast-run')
    expect(wrapper.find('[data-testid="report-meta"]').text()).not.toContain('slow-run')

    // 慢报告读取中又导入非法报告：迟到结果不得覆盖错误
    let resolveSlowInvalid!: (value: string) => void
    const slowInvalid = makeFile('{}', 'slow-invalid.json', { text: false })
    Object.defineProperty(slowInvalid, 'text', {
      value: () => new Promise<string>((resolve) => (resolveSlowInvalid = resolve)),
    })
    await importFile(wrapper, slowInvalid)
    await importFile(wrapper, makeFile('{bad-json', 'bad.json'))
    expect(wrapper.find('[data-testid="import-error"]').text()).toContain('不是有效的 JSON')
    expect(wrapper.find('[data-testid="empty-state"]').exists()).toBe(true)
    resolveSlowInvalid(JSON.stringify(reportFixture({ run_id: 'slow-again' })))
    await flushPromises()
    expect(wrapper.find('[data-testid="empty-state"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="import-error"]').text()).toContain('不是有效的 JSON')
    expect(wrapper.find('[data-testid="report-meta"]').exists()).toBe(false)
  })

  it('窄屏（主内容净宽 < 880px）列表进入详情，返回恢复筛选、滚动位置与焦点', async () => {
    const originalWidth = window.innerWidth
    Object.defineProperty(window, 'innerWidth', { value: 600, configurable: true })
    const wrapper = mount(ProjectReviewView, { attachTo: document.body })
    try {
      await importFile(wrapper, makeFile(JSON.stringify(reportFixture())))
      const workspace = wrapper.find('[data-layout]')
      expect(workspace.attributes('data-layout')).toBe('narrow')
      expect(wrapper.find('[data-testid="check-list-pane"]').attributes('style') ?? '').not.toContain(
        'display: none'
      )
      expect(wrapper.find('[data-testid="check-detail-pane"]').attributes('style')).toContain(
        'display: none'
      )

      const scroll = wrapper.find('[data-testid="review-scroll"]')
      let scrollTop = 140
      Object.defineProperty(scroll.element, 'scrollTop', {
        configurable: true,
        get: () => scrollTop,
        set: (value: number) => {
          scrollTop = value
        },
      })

      await wrapper.find('[data-testid="check-item-runtime-RUNTIME-TESTS"]').trigger('click')
      await flushPromises()
      expect(workspace.attributes('data-mobile-detail')).toBe('true')
      expect(wrapper.find('[data-testid="check-list-pane"]').attributes('style')).toContain(
        'display: none'
      )
      expect(
        wrapper.find('[data-testid="check-detail-pane"]').attributes('style') ?? ''
      ).not.toContain('display: none')
      expect(wrapper.find('[data-testid="detail-heading"]').text()).toContain('RUNTIME-TESTS')
      expect((document.activeElement as HTMLElement | null)?.getAttribute('data-testid')).toBe(
        'detail-heading'
      )

      await wrapper.find('[data-testid="back-to-list"]').trigger('click')
      await flushPromises()
      expect(workspace.attributes('data-mobile-detail')).toBe('false')
      expect(
        wrapper.find('[data-testid="check-list-pane"]').attributes('style') ?? ''
      ).not.toContain('display: none')
      expect(wrapper.find('[data-testid="check-detail-pane"]').attributes('style')).toContain(
        'display: none'
      )
      expect(scrollTop).toBe(140)
      expect(selectedCheckKey(wrapper)).toBe('runtime:RUNTIME-TESTS')
      expect((document.activeElement as HTMLElement | null)?.getAttribute('data-check-key')).toBe(
        'runtime:RUNTIME-TESTS'
      )
    } finally {
      wrapper.unmount()
      Object.defineProperty(window, 'innerWidth', { value: originalWidth, configurable: true })
    }
  })
})

describe('ProjectReviewView VIS-6a 结论与证据定位整改', () => {
  const handoffOnly = reportFixture().handoff_checks

  it('工具错误与证据缺口优先于检查项统计，不再误报未发现待核实事项', async () => {
    const toolErrorReport = reportFixture({
      config_checks: null,
      runtime_checks: null,
      handoff_checks: handoffOnly,
      exit_code: 2,
      status: 'tool_error',
      tool_errors: [
        { tool: 'git', command: 'git diff', reason: 'git 不可用' },
        { tool: 'pytest', command: 'pytest', reason: '执行失败' },
      ],
      evidence_gaps: [],
      issues: [],
      skipped: [],
    })
    const wrapper = mount(ProjectReviewView)
    await importFile(wrapper, makeFile(JSON.stringify(toolErrorReport)))
    const headline = wrapper.find('[data-testid="core-conclusion-headline"]').text()
    expect(headline).toContain('工具错误 2 项')
    expect(headline).not.toContain('未发现待核实事项')

    const gapReport = reportFixture({
      config_checks: null,
      runtime_checks: null,
      handoff_checks: handoffOnly,
      exit_code: 3,
      status: 'missing_evidence',
      tool_errors: [],
      evidence_gaps: [
        { kind: 'runtime_evidence_gap', path: 'runtime:RUNTIME-PROBES', reason: 'container_probe_failed' },
        { kind: 'runtime_evidence_gap', path: 'runtime:RUNTIME-TESTS', reason: 'integration_skipped' },
        { kind: 'runtime_evidence_gap', path: 'runtime:RUNTIME-VERSION', reason: 'git_version_missing' },
      ],
      issues: [],
      skipped: [],
    })
    await importFile(wrapper, makeFile(JSON.stringify(gapReport), 'gap.json'))
    const gapHeadline = wrapper.find('[data-testid="core-conclusion-headline"]').text()
    expect(gapHeadline).toContain('证据缺口 3 项')
    expect(gapHeadline).not.toContain('未发现待核实事项')
  })

  it('无检查项、全跳过与普通失败均给出准确首屏结论', async () => {
    const wrapper = mount(ProjectReviewView)
    const noChecksOk = reportFixture({
      config_checks: null,
      runtime_checks: null,
      handoff_checks: null,
      exit_code: 0,
      status: 'ok',
      issues: [],
      evidence_gaps: [],
      tool_errors: [],
      skipped: [],
    })
    await importFile(wrapper, makeFile(JSON.stringify(noChecksOk), 'empty.json'))
    expect(wrapper.find('[data-testid="core-conclusion-headline"]').text()).toBe('报告未提供检查项')

    const noChecksToolError = reportFixture({
      config_checks: null,
      runtime_checks: null,
      handoff_checks: null,
      exit_code: 2,
      status: 'tool_error',
      tool_errors: [{ tool: 'git', command: 'git diff', reason: 'git 不可用' }],
      evidence_gaps: [],
      issues: [],
      skipped: [],
    })
    await importFile(wrapper, makeFile(JSON.stringify(noChecksToolError), 'empty-tool.json'))
    expect(wrapper.find('[data-testid="core-conclusion-headline"]').text()).toBe(
      '工具错误 1 项（报告未提供检查项）'
    )

    const allSkipped = reportFixture({
      config_checks: null,
      handoff_checks: null,
      runtime_checks: {
        summary: { ok: 0, issue: 0, unknown: 0, skipped: 1 },
        checks: [{ id: 'RUNTIME-CONTAINERS', status: 'skipped', summary: '容器未运行', evidence_ids: [] }],
        evidence: [],
      },
      exit_code: 0,
      status: 'ok',
      issues: [],
      evidence_gaps: [],
      tool_errors: [],
      skipped: [],
    })
    await importFile(wrapper, makeFile(JSON.stringify(allSkipped), 'skipped.json'))
    expect(wrapper.find('[data-testid="core-conclusion-headline"]').text()).toBe(
      '未发现待核实事项（已跳过 1 项）'
    )

    const plainFailure = reportFixture({
      config_checks: null,
      runtime_checks: null,
      handoff_checks: null,
      exit_code: 1,
      status: 'issues',
      issues: [{ id: 'RUN-FAIL', source: 'runtime', summary: '普通失败', reason: 'run_failed' }],
      evidence_gaps: [],
      tool_errors: [],
      skipped: [],
    })
    await importFile(wrapper, makeFile(JSON.stringify(plainFailure), 'plain-fail.json'))
    const plainHeadline = wrapper.find('[data-testid="core-conclusion-headline"]').text()
    expect(plainHeadline).toBe('已证实问题 1 项（报告未提供检查项）')
    expect(plainHeadline).not.toContain('未发现待核实事项')

    const okCheckButFailedReport = reportFixture({
      config_checks: null,
      runtime_checks: null,
      handoff_checks: handoffOnly,
      exit_code: 1,
      status: 'issues',
      issues: [{ id: 'OTHER', source: 'runtime', summary: '报告级失败', reason: 'run_failed' }],
      evidence_gaps: [],
      tool_errors: [],
      skipped: [],
    })
    await importFile(wrapper, makeFile(JSON.stringify(okCheckButFailedReport), 'report-fail.json'))
    const reportFailHeadline = wrapper.find('[data-testid="core-conclusion-headline"]').text()
    expect(reportFailHeadline).toContain('已证实问题 1 项')
    expect(reportFailHeadline).not.toContain('未发现待核实事项')
  })

  function manyEvidenceReport(count = 201, extraEvidence: Record<string, unknown>[] = []) {
    const evidence = Array.from({ length: count }, (_, index) => ({
      id: `E-${index + 1}`,
      kind: 'config',
      locator: `config_snapshot#/values/K${index + 1}`,
      key: `K${index + 1}`,
      value: index + 1,
    }))
    evidence.push(...extraEvidence)
    return reportFixture({
      config_checks: {
        summary: { ok: 1, issue: 1, unknown: 0, skipped: 0 },
        checks: [
          {
            id: 'CFG-ORIGIN',
            status: 'ok',
            summary: '已核实的对照项',
            evidence_ids: [],
          },
          {
            id: 'CFG-ALL',
            status: 'issue',
            summary: '201 条证据的检查项',
            reason: 'declared_vs_observed_conflict',
            evidence_ids: Array.from({ length: count }, (_, index) => `E-${index + 1}`),
          },
        ],
        evidence,
      },
      runtime_checks: null,
      handoff_checks: null,
      issues: [],
      skipped: [],
    })
  }

  it('第 21、101、201 条证据可从追问引用定位：自动翻页、高亮、返回恢复原页与筛选', async () => {
    const wrapper = mount(ProjectReviewView)
    await importFile(wrapper, makeFile(JSON.stringify(manyEvidenceReport())))
    expect(selectedCheckKey(wrapper)).toBe('config:CFG-ALL')
    const detail = wrapper.find('[data-testid="check-detail"]')
    expect(detail.find('[data-testid="evidence-list"]').text()).toContain(
      '本项证据（第 1 / 11 页，共 201 条）'
    )
    expect(detail.find('[data-testid="evidence-item-E-1"]').exists()).toBe(true)
    expect(detail.find('[data-testid="evidence-item-E-21"]').exists()).toBe(false)

    // 详情分页按钮：准确翻到第 2 页再返回
    await detail.find('[data-testid="evidence-next"]').trigger('click')
    expect(detail.find('[data-testid="evidence-list"]').text()).toContain('第 2 / 11 页')
    expect(detail.find('[data-testid="evidence-item-E-21"]').exists()).toBe(true)
    await detail.find('[data-testid="evidence-prev"]').trigger('click')
    expect(detail.find('[data-testid="evidence-list"]').text()).toContain('第 1 / 11 页')

    // 先手动翻到第 3 页作为跳转前位置
    await detail.find('[data-testid="evidence-next"]').trigger('click')
    await detail.find('[data-testid="evidence-next"]').trigger('click')
    expect(detail.find('[data-testid="evidence-list"]').text()).toContain('第 3 / 11 页')

    const qa = wrapper.findComponent(ProjectQaPanel)
    for (const [id, pageText] of [
      ['E-21', '第 2 / 11 页'],
      ['E-101', '第 6 / 11 页'],
      ['E-201', '第 11 / 11 页'],
    ] as const) {
      qa.vm.$emit('locate-evidence', { id, locator: '' })
      await flushPromises()
      const list = wrapper.find('[data-testid="evidence-list"]')
      expect(list.text()).toContain(pageText)
      const target = wrapper.find(`[data-testid="evidence-item-${id}"]`)
      expect(target.exists()).toBe(true)
      expect(target.attributes('data-located')).toBe('true')
      expect(wrapper.findAll('[data-testid^="evidence-item-"][data-located="true"]')).toHaveLength(1)
      expect(wrapper.find('[data-testid="return-from-evidence"]').exists()).toBe(true)
    }

    // 返回恢复跳转前的页（第 3 页）、选中项与高亮清除
    await wrapper.find('[data-testid="return-from-evidence"]').trigger('click')
    await flushPromises()
    expect(selectedCheckKey(wrapper)).toBe('config:CFG-ALL')
    expect(wrapper.find('[data-testid="evidence-list"]').text()).toContain('第 3 / 11 页')
    expect(wrapper.find('[data-testid="evidence-item-E-201"]').exists()).toBe(false)
    expect(wrapper.find('[data-located="true"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="return-from-evidence"]').exists()).toBe(false)
  })

  it('全部证据分页展示 101/201 条，未关联检查的证据定位到全局列表并可返回', async () => {
    const extra = {
      id: 'E-UNLINKED',
      kind: 'config',
      locator: 'config_snapshot#/values/UNLINKED',
      key: 'UNLINKED',
      value: 9,
    }
    const wrapper = mount(ProjectReviewView)
    await importFile(wrapper, makeFile(JSON.stringify(manyEvidenceReport(201, [extra]))))
    const allCard = wrapper.find('[data-testid="all-evidence"]')
    expect(allCard.text()).toContain('第 1 / 3 页，共 202 条')
    expect(allCard.find('[data-testid="all-evidence-item-E-100"]').exists()).toBe(true)
    expect(allCard.find('[data-testid="all-evidence-item-E-101"]').exists()).toBe(false)

    await allCard.find('[data-testid="all-evidence-next"]').trigger('click')
    expect(allCard.text()).toContain('第 2 / 3 页')
    expect(allCard.find('[data-testid="all-evidence-item-E-101"]').exists()).toBe(true)
    expect(allCard.find('[data-testid="all-evidence-item-E-200"]').exists()).toBe(true)
    await allCard.find('[data-testid="all-evidence-next"]').trigger('click')
    expect(allCard.text()).toContain('第 3 / 3 页')
    expect(allCard.find('[data-testid="all-evidence-item-E-201"]').exists()).toBe(true)
    expect(allCard.find('[data-testid="all-evidence-item-E-UNLINKED"]').exists()).toBe(true)

    // 回到第一页后从追问定位未关联检查的证据：自动翻到全局第 3 页并高亮
    await allCard.find('[data-testid="all-evidence-prev"]').trigger('click')
    await allCard.find('[data-testid="all-evidence-prev"]').trigger('click')
    expect(allCard.text()).toContain('第 1 / 3 页')
    const qa = wrapper.findComponent(ProjectQaPanel)
    qa.vm.$emit('locate-evidence', { id: 'E-UNLINKED', locator: extra.locator })
    await flushPromises()
    expect(wrapper.find('[data-testid="all-evidence"]').text()).toContain('第 3 / 3 页')
    expect(wrapper.find('[data-testid="all-evidence-item-E-UNLINKED"]').attributes('data-located')).toBe(
      'true'
    )
    expect(wrapper.find('[data-testid="return-from-evidence"]').exists()).toBe(true)
    await wrapper.find('[data-testid="return-from-evidence"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="all-evidence"]').text()).toContain('第 1 / 3 页')
    expect(selectedCheckKey(wrapper)).toBe('config:CFG-ALL')
    expect(wrapper.find('[data-testid="all-evidence-item-E-UNLINKED"]').exists()).toBe(false)
  })

  it('64 字符长 ID、相同前缀、重复与缺失 ID：完整保留索引并可定位且不破坏勾选', async () => {
    const prefix = `E-${'X'.repeat(58)}`
    const idA = `${prefix}0001`
    const idB = `${prefix}0002`
    expect(idA).toHaveLength(64)
    expect(idB).toHaveLength(64)
    expect(idA.slice(0, 60)).toBe(idB.slice(0, 60))
    const report = reportFixture({
      config_checks: {
        summary: { ok: 0, issue: 1, unknown: 0, skipped: 0 },
        checks: [
          {
            id: 'CFG-LONG',
            status: 'issue',
            summary: '长 ID 与重复/缺失证据',
            reason: 'declared_vs_observed_conflict',
            evidence_ids: [idA, idB, 'E-MISSING', 'E-DUP', 'E-DUP'],
          },
        ],
        evidence: [
          { id: idA, kind: 'config', locator: 'doc#L1', key: 'A', value: 1 },
          { id: idB, kind: 'config', locator: 'doc#L2', key: 'B', value: 2 },
          { id: idB, kind: 'config', locator: 'doc#L2-dup', key: 'B', value: 3 },
          { id: 'E-DUP', kind: 'config', locator: 'doc#L3', key: 'C', value: 4 },
          { id: 'E-DUP', kind: 'config', locator: 'doc#L4', key: 'C', value: 5 },
        ],
      },
      runtime_checks: null,
      handoff_checks: null,
      issues: [],
      skipped: [],
    })
    const wrapper = mount(ProjectReviewView)
    await importFile(wrapper, makeFile(JSON.stringify(report)))
    const detail = wrapper.find('[data-testid="check-detail"]')
    const items = detail.findAll('[data-testid^="evidence-item-"]')
    expect(items).toHaveLength(3)
    expect(detail.text()).toContain(idA)
    expect(detail.text()).toContain(idB)
    expect(detail.text()).not.toContain('…')

    const qa = wrapper.findComponent(ProjectQaPanel)
    const options = qa.props('evidenceOptions') as Array<{ id: string }>
    const optionIds = options.map((item) => item.id)
    expect(optionIds).toContain(idA)
    expect(optionIds).toContain(idB)
    expect(optionIds.filter((id) => id === 'E-DUP')).toHaveLength(1)
    expect(optionIds).not.toContain('E-MISSING')

    qa.vm.$emit('locate-evidence', { id: idB, locator: 'doc#L2' })
    await flushPromises()
    expect(wrapper.find(`[data-testid="evidence-item-${idB}"]`).attributes('data-located')).toBe('true')
    expect(wrapper.find(`[data-testid="evidence-item-${idA}"]`).attributes('data-located')).toBeUndefined()

    // 重复 ID 定位到唯一保留条目
    qa.vm.$emit('locate-evidence', { id: 'E-DUP', locator: 'doc#L3' })
    await flushPromises()
    expect(wrapper.findAll('[data-testid="evidence-item-E-DUP"]')).toHaveLength(1)
    expect(wrapper.find('[data-testid="evidence-item-E-DUP"]').attributes('data-located')).toBe('true')

    // 缺失 ID 不崩溃、不高亮，返回仍可用
    qa.vm.$emit('locate-evidence', { id: 'E-MISSING', locator: '' })
    await flushPromises()
    expect(wrapper.find('[data-testid="evidence-item-E-MISSING"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="check-detail"]').find('[data-located="true"]').exists()).toBe(false)
    await wrapper.find('[data-testid="return-from-evidence"]').trigger('click')
    await flushPromises()
    expect(selectedCheckKey(wrapper)).toBe('config:CFG-LONG')
  })
})

describe('ProjectReviewView 分页与一致性提示', () => {
  it('201 条测试记录时详情优先展示决定性失败记录并可分页', async () => {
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
      config_checks: null,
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
    // 首屏核心结论直接指出关键失败，默认选中该检查项
    expect(wrapper.find('[data-testid="core-conclusion-headline"]').text()).toContain('1 项检查未通过')
    expect(selectedCheckKey(wrapper)).toBe('runtime:RUNTIME-TESTS')
    const pager = wrapper.find('[data-testid="extra-pager"]')
    expect(pager.exists()).toBe(true)
    expect(pager.text()).toContain('共 201 条')
    const firstPage = wrapper.find('[data-testid="check-extra-lines"]').text()
    expect(firstPage).toContain('测试记录 #200')
    expect(firstPage).toContain('run-200')
    expect(firstPage).not.toContain('测试记录 #0：')
    // 证据详情按 20 条/页展示并标明页码与总数，第一页为决定性失败记录
    const evidenceList = wrapper.find('[data-testid="evidence-list"]')
    expect(evidenceList.text()).toContain('本项证据（第 1 / 11 页，共 201 条）')
    expect(evidenceList.find('[data-testid="evidence-pager"]').exists()).toBe(true)
    expect(evidenceList.find('[data-testid="evidence-item-E-RT-201"]').text()).toContain(
      'test_summary#/records/200'
    )
    expect(evidenceList.find('[data-testid="evidence-item-E-RT-1"]').exists()).toBe(false)
    // 全部证据列表同样决定性记录优先
    expect(wrapper.find('[data-testid="all-evidence"]').text()).toContain(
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
