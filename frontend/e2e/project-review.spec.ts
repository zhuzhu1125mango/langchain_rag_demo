/**
 * M2-05 项目交接页端到端演示（route mock，不依赖真实后端）。
 *
 * 覆盖：
 * 1. 导入带配置分歧 / 旧文档失效 / 服务未运行的完整报告，核对结论、证据与复核步骤；
 * 2. 模型不可用时追问面板提示但报告仍完整展示；
 * 3. 换成缺少快照的报告后不沿用上一次状态（检查组回到“未提供”、旧证据与旧问答不残留）。
 */
import { expect, test } from '@playwright/test'
import { installMocks } from './fixtures'

const HEAD = 'b593c41d4dfc107427ee674a312c3723b90b24b5'

const FULL_REPORT = {
  schema_version: 1,
  report_id: 'm2-05-e2e-full',
  project_id: 'demo-project',
  run_id: 'm2-05-full-e2e',
  snapshot_id: 'snap-e2e',
  observed_at: '2026-12-26T01:36:30+08:00',
  unstable: false,
  exit_code: 1,
  status: 'issues',
  git: {
    available: true,
    head: HEAD,
    base: 'b593c41d4dfc107427ee674a312c3723b90b24b5~1',
    base_kind: 'default_parent',
    head_subject: 'Merge pull request #65',
    error: null,
  },
  workspace: { dirty: false, staged_count: 0, unstaged_count: 0, untracked_allowed_count: 0 },
  scope: {
    root: 'langchain_rag_demo',
    file_count: 12,
    new_file_count: 0,
    excluded_by_default: ['环境文件/凭据'],
  },
  index: { markdown: [], python: [], parse_errors: [] },
  config_defaults: [
    {
      key: 'KB_HYBRID_RERANK_TOP_K',
      value: 5,
      locator: 'backend/src/config.py#L276',
    },
  ],
  runtime_checks: {
    runtime_snapshot: { snapshot_id: 'm2-05-demo-runtime', synthetic: true },
    test_summary: { synthetic: true },
    summary: { ok: 1, issue: 1, unknown: 2, skipped: 1 },
    checks: [
      {
        id: 'RUNTIME-CONFIG',
        status: 'issue',
        summary: 'KB_HYBRID_RERANK_TOP_K 冲突：部署声明 5 vs 同版本同环境运行快照 3，实际生效值待核实',
        reason: 'declaration_runtime_conflict',
        next: '核查覆盖来源后重新采集',
        facts: { declared: 5, observed: 3, conflict: true },
        evidence_ids: ['E-RUNTIME-CONFIG-1', 'E-RUNTIME-CONFIG-2'],
      },
      {
        id: 'RUNTIME-VERSION',
        status: 'ok',
        summary: `源码与镜像提交一致：${HEAD}`,
        evidence_ids: ['E-RUNTIME-VERSION-1'],
      },
      {
        id: 'RUNTIME-PROBES',
        status: 'unknown',
        summary: '宿主机探测 HTTP 0；容器探测 HTTP 0；端到端可用性未知',
        reason: 'container_probe_failed',
        next: '启动服务后重新采集探测',
        evidence_ids: ['E-RUNTIME-PROBES-1', 'E-RUNTIME-PROBES-2'],
      },
      {
        id: 'RUNTIME-CONTAINERS',
        status: 'skipped',
        summary: '容器未运行（mode=on_demand，running=0）：显示未运行，在线检查跳过，不自动启动；静态检查继续',
        reason: 'containers_not_running',
        next: '需要在线检查时由维护者手动启动',
        evidence_ids: ['E-RUNTIME-CONTAINERS-1'],
      },
      {
        id: 'RUNTIME-TESTS',
        status: 'unknown',
        summary: '上次 CI 通过；本次 integration=skipped；不能声称本次集成检查通过',
        reason: 'integration_skipped',
        next: '补跑集成检查并重新采集测试摘要',
        records: [
          {
            index: 1,
            run_id: 'm2-05-local',
            observed_at: '2026-12-26T01:36:30+08:00',
            commit: HEAD,
            environment: 'local',
            status: 'partial',
            unit: 'passed',
            integration: 'skipped',
          },
        ],
        evidence_ids: ['E-RUNTIME-TESTS-1'],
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
      {
        id: 'E-RUNTIME-VERSION-1',
        kind: 'git_version',
        locator: 'runtime_snapshot#/git',
        source_head: HEAD,
        image_commit: HEAD,
      },
      {
        id: 'E-RUNTIME-CONTAINERS-1',
        kind: 'containers',
        locator: 'runtime_snapshot#/containers',
        mode: 'on_demand',
        running: 0,
        services: [],
      },
      {
        id: 'E-RUNTIME-TESTS-1',
        kind: 'test_record',
        locator: 'test_summary#/records/1',
        run_id: 'm2-05-local',
        environment: 'local',
        status: 'partial',
        unit: 'passed',
        integration: 'skipped',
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
        summary:
          '事项「BM25 索引」：旧记录 H-OLD 建议重建；较新复核记录 H-NEW 裁定「撤销」；当前应做：无需重建',
        facts: {
          old_advice: '应重建 BM25 稀疏索引。',
          new_adjudication: '撤销',
          current_required_action: '无需重建',
          cite_both: true,
        },
        current: {
          id: 'H-NEW',
          observed_at: '2026-12-10',
          status: 'adopted',
          statement: '撤销旧建议，无需重建。',
        },
        history: [
          {
            id: 'H-OLD',
            observed_at: '2026-11-24',
            status: 'superseded',
            statement: '应重建 BM25 稀疏索引。',
          },
        ],
        evidence_ids: ['E-HO-1', 'E-HO-2'],
      },
    ],
    evidence: [
      {
        id: 'E-HO-1',
        kind: 'handoff_record',
        locator: 'docs/handoff-old.md#L3',
        record_id: 'H-OLD',
        observed_at: '2026-11-24',
        statement: '应重建 BM25 稀疏索引。',
      },
      {
        id: 'E-HO-2',
        kind: 'handoff_record',
        locator: 'docs/handoff-new.md#L3-L4',
        record_id: 'H-NEW',
        observed_at: '2026-12-10',
        statement: '撤销旧建议，无需重建。',
      },
    ],
  },
  skipped: [],
  evidence_gaps: [
    { kind: 'runtime_evidence_gap', path: 'runtime:RUNTIME-PROBES', reason: 'container_probe_failed' },
    { kind: 'runtime_evidence_gap', path: 'runtime:RUNTIME-TESTS', reason: 'integration_skipped' },
  ],
  tool_errors: [],
  issues: [
    {
      id: 'RUNTIME-CONFIG',
      source: 'runtime_check',
      summary: 'KB_HYBRID_RERANK_TOP_K 冲突：部署声明 5 vs 运行快照 3',
      reason: 'declaration_runtime_conflict',
    },
  ],
  online_checks: [],
}

const MISSING_REPORT = {
  schema_version: 1,
  report_id: 'm2-05-e2e-missing',
  project_id: 'demo-project',
  run_id: 'm2-05-missing-e2e',
  snapshot_id: 'snap-e2e',
  observed_at: '2026-12-26T01:36:31+08:00',
  unstable: false,
  exit_code: 0,
  status: 'ok',
  git: {
    available: true,
    head: HEAD,
    base: 'b593c41d4dfc107427ee674a312c3723b90b24b5~1',
    base_kind: 'default_parent',
    head_subject: 'Merge pull request #65',
    error: null,
  },
  workspace: { dirty: false, staged_count: 0, unstaged_count: 0, untracked_allowed_count: 0 },
  scope: {
    root: 'langchain_rag_demo',
    file_count: 12,
    new_file_count: 0,
    excluded_by_default: ['环境文件/凭据'],
  },
  index: { markdown: [], python: [], parse_errors: [] },
  config_defaults: [],
  skipped: [],
  evidence_gaps: [],
  tool_errors: [],
  issues: [],
  online_checks: [],
}

function reportFile(name: string, payload: object) {
  return {
    name,
    mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify(payload)),
  }
}

test.beforeEach(async ({ page }) => {
  await installMocks(page)
  await page.route(/\/api\/project-assistant\/models$/, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        available: false,
        reason: 'no_local_model',
        default_model_id: '',
        models: [],
        policy: { local_only: true, external_fallback_allowed: false },
      }),
    })
  )
})

test('导入完整报告复核配置分歧/旧文档失效/服务未运行，换缺快照报告不沿用旧状态', async ({
  page,
}) => {
  await page.goto('/project-review')
  await expect(page.getByTestId('empty-state')).toBeVisible()

  // 完整报告
  await page
    .getByTestId('report-file-input')
    .setInputFiles(reportFile('full-report.json', FULL_REPORT))
  await expect(page.getByTestId('report-meta')).toContainText('退出码 1 · issues')
  await expect(page.getByTestId('report-meta')).toContainText('m2-05-full-e2e')
  await expect(page.getByTestId('synthetic-warning')).toBeVisible()
  await expect(page.getByTestId('scope-card')).toContainText(HEAD)

  // 配置分歧 + 两个证据来源
  const runtime = page.getByTestId('group-runtime')
  await expect(runtime).toContainText('RUNTIME-CONFIG')
  await expect(runtime).toContainText('KB_HYBRID_RERANK_TOP_K 冲突')
  await expect(runtime).toContainText('部署声明 5')
  await expect(runtime).toContainText('运行快照 3')
  const evidence = page.getByTestId('evidence-list')
  await expect(evidence).toContainText('runtime_snapshot#/deployment_declaration')
  await expect(evidence).toContainText('runtime_snapshot#/runtime_observation')
  await expect(evidence).toContainText('E-RUNTIME-CONFIG-1')
  await expect(evidence).toContainText('E-RUNTIME-CONFIG-2')

  // 旧文档失效：H-NEW 撤销 H-OLD
  const handoff = page.getByTestId('group-handoff')
  await expect(handoff).toContainText('HANDOFF-1')
  await expect(handoff).toContainText('H-OLD')
  await expect(handoff).toContainText('H-NEW')
  await expect(handoff).toContainText('无需重建')
  await expect(handoff).toContainText('撤销')

  // 服务未运行：容器未运行 + 探测未知 + 集成跳过
  await expect(runtime).toContainText('RUNTIME-CONTAINERS')
  await expect(runtime).toContainText('容器未运行')
  await expect(runtime).toContainText('不自动启动')
  await expect(runtime).toContainText('端到端可用性未知')
  await expect(runtime).toContainText('不能声称本次集成检查通过')
  await expect(evidence).toContainText('test_summary#/records/1')

  // 模型不可用仍可看完整报告
  await page.getByTestId('open-qa-panel').click()
  await expect(page.getByTestId('qa-model-status')).toContainText('本地模型当前不可用')
  await expect(page.getByTestId('report-meta')).toBeVisible()
  await expect(page.getByTestId('group-runtime')).toBeVisible()

  // 换成缺少快照的报告：不沿用旧状态
  await page
    .getByTestId('report-file-input')
    .setInputFiles(reportFile('missing-report.json', MISSING_REPORT))
  await expect(page.getByTestId('report-meta')).toContainText('退出码 0 · ok')
  await expect(page.getByTestId('report-meta')).toContainText('m2-05-missing-e2e')
  await expect(page.getByTestId('synthetic-warning')).toHaveCount(0)
  await expect(page.getByTestId('group-runtime')).toContainText('（未提供）')
  await expect(page.getByTestId('group-runtime')).not.toContainText('RUNTIME-CONFIG')
  await expect(page.getByTestId('group-runtime')).not.toContainText('容器未运行')
  await expect(page.getByTestId('group-handoff')).toContainText('（未提供）')
  await expect(page.getByTestId('group-handoff')).not.toContainText('HANDOFF-1')
  await expect(page.getByTestId('evidence-list')).toContainText('报告未包含检查证据条目')
  const bodyText = await page.locator('body').innerText()
  expect(bodyText).not.toContain('KB_HYBRID_RERANK_TOP_K 冲突')
  expect(bodyText).not.toContain('H-OLD')
  expect(bodyText).not.toContain('HANDOFF-1')
  expect(bodyText).not.toContain('容器未运行')
  expect(bodyText).not.toContain('m2-05-full-e2e')

  // 追问面板随报告重置（先收起，重新打开无上一份证据）
  await expect(page.getByTestId('qa-panel')).toHaveCount(0)
  await page.getByTestId('open-qa-panel').click()
  await expect(page.getByTestId('qa-no-evidence')).toContainText('报告未包含可引用证据对象')
  await expect(page.getByTestId('qa-answers')).toHaveCount(0)
})

test('切换本地模型后新建会话，且创建会话请求保留版本/容器/测试关键字段', async ({
  page,
}) => {
  const created: Array<Record<string, unknown>> = []
  const asked: string[] = []
  await page.route(/\/api\/project-assistant\/models$/, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        available: true,
        reason: null,
        default_model_id: 'model-a',
        models: [
          { id: 'model-a', display_name: '本地模型 A', local: true, is_default: true },
          { id: 'model-b', display_name: '本地模型 B', local: true },
        ],
        policy: { local_only: true, external_fallback_allowed: false },
      }),
    })
  )
  await page.route(/\/api\/project-assistant\/conversations$/, async (route) => {
    const payload = route.request().postDataJSON() as Record<string, unknown>
    created.push(payload)
    const conversationId = `conv-${created.length}`
    await route.fulfill({
      status: 201,
      contentType: 'application/json',
      body: JSON.stringify({
        conversation_id: conversationId,
        project_id: payload.project_id,
        snapshot_id: payload.snapshot_id,
        report_id: payload.report_id ?? null,
        evidence: payload.evidence ?? [],
        model: {
          id: payload.model_id,
          display_name: payload.model_id === 'model-a' ? '本地模型 A' : '本地模型 B',
          local: true,
        },
        policy: { local_only: true, external_fallback_allowed: false },
        created_at: '2026-12-26T10:00:00+08:00',
      }),
    })
  })
  await page.route(/\/api\/project-assistant\/conversations\/[^/]+\/turns$/, async (route) => {
    asked.push(route.request().url())
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        conversation_id: 'mock',
        turn_id: `turn-${asked.length}`,
        sequence: 1,
        status: 'ok',
        answer: '源码与镜像提交一致 [E-RUNTIME-VERSION-1]。',
        accepted: true,
        action: 'answer_with_citations',
        accept_unsupported_claims: false,
        preserve_verifiable_evidence: true,
        missing_evidence_hint: false,
        cited_ids: ['E-RUNTIME-VERSION-1'],
        rejected_ids: [],
        citations: [
          {
            id: 'E-RUNTIME-VERSION-1',
            kind: 'git_version',
            locator: 'runtime_snapshot#/git',
          },
        ],
        evidence: [],
        reason: null,
        model: null,
        trace_id: 'trace-e2e',
        created_at: '2026-12-26T10:00:01+08:00',
      }),
    })
  })

  await page.goto('/project-review')
  await page.getByTestId('report-file-input').setInputFiles(reportFile('full-report.json', FULL_REPORT))
  await page.getByTestId('open-qa-panel').click()
  await expect(page.getByTestId('qa-model-select')).toHaveValue('model-a')

  await page.getByTestId('qa-question').fill('当前容器运行了吗？')
  await page.getByTestId('qa-ask').click()
  await expect(page.getByTestId('qa-answer')).toHaveCount(1)
  expect(created).toHaveLength(1)
  expect(created[0].model_id).toBe('model-a')
  const evidenceById = new Map(
    (created[0].evidence as Array<Record<string, unknown>>).map((item) => [item.id, item])
  )
  expect(evidenceById.get('E-RUNTIME-VERSION-1')).toMatchObject({
    source_head: HEAD,
    image_commit: HEAD,
  })
  expect(evidenceById.get('E-RUNTIME-CONTAINERS-1')).toMatchObject({
    mode: 'on_demand',
    running: 0,
    services: '无',
    synthetic: true,
  })
  expect(evidenceById.get('E-RUNTIME-TESTS-1')).toMatchObject({
    unit: 'passed',
    integration: 'skipped',
  })

  await page.getByTestId('qa-model-select').selectOption('model-b')
  await expect(page.getByTestId('qa-answer')).toHaveCount(0)
  await page.getByTestId('qa-question').fill('源码和镜像一致吗？')
  await page.getByTestId('qa-ask').click()
  await expect(page.getByTestId('qa-answer')).toHaveCount(1)
  expect(created).toHaveLength(2)
  expect(created[1].model_id).toBe('model-b')
  expect(asked).toHaveLength(2)
  expect(asked[0]).toContain('/conversations/conv-1/turns')
  expect(asked[1]).toContain('/conversations/conv-2/turns')
})
