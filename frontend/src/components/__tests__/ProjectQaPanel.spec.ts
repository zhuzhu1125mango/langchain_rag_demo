/**
 * ProjectQaPanel 单元测试（M2-04）。
 *
 * 覆盖：打开面板后读取本地模型目录、证据全选/清空、仅提交勾选的白名单证据、
 * 多轮复用会话与证据变化后新建会话、引用/拒绝/缺失提示、模型不可用与重试。
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

vi.mock('@/queries/projectQa', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/queries/projectQa')>()
  return {
    ...actual,
    fetchProjectQaModels: vi.fn(),
    createProjectQaConversation: vi.fn(),
    askProjectQaQuestion: vi.fn(),
  }
})

import ProjectQaPanel from '@/components/ProjectQaPanel.vue'
import {
  askProjectQaQuestion,
  createProjectQaConversation,
  fetchProjectQaModels,
} from '@/queries/projectQa'
import type { ProjectQaAnswer, ProjectQaModelsResponse } from '@/queries/projectQa'
import { buildReportView, parseProjectReportText } from '@/utils/projectReport'

const mockedFetch = vi.mocked(fetchProjectQaModels)
const mockedCreate = vi.mocked(createProjectQaConversation)
const mockedAsk = vi.mocked(askProjectQaQuestion)

const OPTIONS = [
  {
    id: 'E1',
    group: '配置核对',
    kind: 'config',
    locator: 'config_snapshot#/values/TOP_K',
    detail: 'TOP_K = 5（config_snapshot#/values/TOP_K）',
    payload: { id: 'E1', kind: 'config', locator: 'config_snapshot#/values/TOP_K', value: 5 },
  },
  {
    id: 'E2',
    group: '交接记录',
    kind: 'handoff_record',
    locator: 'docs/handoff-old.md#L3',
    detail: 'H-OLD：应重建索引',
    payload: {
      id: 'E2',
      kind: 'handoff_record',
      locator: 'docs/handoff-old.md#L3',
      statement: '应重建索引',
    },
  },
]

const MODELS: ProjectQaModelsResponse = {
  available: true,
  reason: null,
  default_model_id: 'local-chat',
  models: [
    { id: 'local-chat', display_name: '本地聊天', local: true, is_default: true },
    { id: 'local-backup', display_name: '本地备用', local: true },
  ],
  policy: { local_only: true, external_fallback_allowed: false },
}

function answerFixture(overrides: Partial<ProjectQaAnswer> = {}): ProjectQaAnswer {
  return {
    conversation_id: 'conv-1',
    turn_id: 'turn-1',
    sequence: 1,
    status: 'ok',
    answer: '源码默认值为 5 [E1]。',
    accepted: true,
    action: 'answer_with_citations',
    accept_unsupported_claims: false,
    preserve_verifiable_evidence: true,
    missing_evidence_hint: false,
    cited_ids: ['E1'],
    rejected_ids: [],
    citations: [
      {
        id: 'E1',
        kind: 'config',
        locator: 'config_snapshot#/values/TOP_K',
        key: 'TOP_K',
        value: 5,
      },
    ],
    evidence: OPTIONS.map((item) => item.payload),
    reason: null,
    model: { id: 'local-chat', display_name: '本地聊天', local: true },
    trace_id: 'trace-1',
    created_at: '2026-12-26T10:00:00+08:00',
    ...overrides,
  }
}

function mountPanel(overrides: Record<string, unknown> = {}) {
  return mount(ProjectQaPanel, {
    props: {
      projectId: 'proj-a',
      snapshotId: 'snap-1',
      reportId: 'run-1',
      evidenceOptions: OPTIONS,
      evidenceOptionsTotal: OPTIONS.length,
      ...overrides,
    },
    global: {
      stubs: {
        RouterLink: { template: '<a data-testid="router-link"><slot /></a>' },
      },
    },
  })
}

async function openPanel(wrapper: ReturnType<typeof mountPanel>) {
  await wrapper.find('[data-testid="open-qa-panel"]').trigger('click')
  await flushPromises()
}

beforeEach(() => {
  mockedFetch.mockReset()
  mockedCreate.mockReset()
  mockedAsk.mockReset()
  mockedFetch.mockResolvedValue(MODELS)
  mockedCreate.mockResolvedValue({
    conversation_id: 'conv-1',
    project_id: 'proj-a',
    snapshot_id: 'snap-1',
    report_id: 'run-1',
    evidence: OPTIONS.map((item) => item.payload),
    model: MODELS.models[0],
    policy: MODELS.policy,
    created_at: '2026-12-26T10:00:00+08:00',
  })
  mockedAsk.mockResolvedValue(answerFixture())
})

describe('ProjectQaPanel', () => {
  it('初始收起，点击后才读取本地模型目录并展示可勾选证据', async () => {
    const wrapper = mountPanel()
    expect(wrapper.find('[data-testid="qa-panel"]').exists()).toBe(false)
    expect(mockedFetch).not.toHaveBeenCalled()

    await openPanel(wrapper)
    expect(mockedFetch).toHaveBeenCalledTimes(1)
    const status = wrapper.find('[data-testid="qa-model-status"]').text()
    expect(status).toContain('仅允许本地模型')
    const select = wrapper.find('[data-testid="qa-model-select"]').element as HTMLSelectElement
    expect(select.value).toBe('local-chat')
    expect(wrapper.findAll('[data-testid="qa-model-select"] option')).toHaveLength(2)
    expect(wrapper.find('[data-testid="qa-evidence-list"]').text()).toContain('TOP_K = 5')
    const checkboxes = wrapper.findAll('input[type="checkbox"]')
    expect(checkboxes).toHaveLength(2)
    expect((checkboxes[0].element as HTMLInputElement).checked).toBe(true)
    expect((checkboxes[1].element as HTMLInputElement).checked).toBe(true)

    await wrapper.find('[data-testid="close-qa-panel"]').trigger('click')
    expect(wrapper.find('[data-testid="qa-panel"]').exists()).toBe(false)
  })

  it('提问只提交勾选的白名单证据，展示引用与链路入口并复用会话', async () => {
    const wrapper = mountPanel()
    await openPanel(wrapper)
    await wrapper.find('[data-testid="qa-question"]').setValue('默认值是多少？')
    await wrapper.find('[data-testid="qa-ask"]').trigger('click')
    await flushPromises()

    expect(mockedCreate).toHaveBeenCalledWith({
      project_id: 'proj-a',
      snapshot_id: 'snap-1',
      report_id: 'run-1',
      model_id: 'local-chat',
      evidence: OPTIONS.map((item) => item.payload),
    })
    expect(mockedAsk).toHaveBeenCalledWith('conv-1', { question: '默认值是多少？' })
    const answer = wrapper.find('[data-testid="qa-answer"]').text()
    expect(answer).toContain('源码默认值为 5 [E1]。')
    expect(answer).toContain('config_snapshot#/values/TOP_K')
    expect(answer).toContain('TOP_K = 5')
    expect(wrapper.find('[data-testid="qa-trace-link"]').text()).toContain('trace-1')
    expect(wrapper.find('[data-testid="router-link"]').exists()).toBe(true)
    expect((wrapper.find('[data-testid="qa-question"]').element as HTMLTextAreaElement).value).toBe('')

    // 同一选择下第二次提问复用会话，不重复创建
    mockedAsk.mockResolvedValueOnce(answerFixture({ turn_id: 'turn-2', sequence: 2 }))
    await wrapper.find('[data-testid="qa-question"]').setValue('第二个问题')
    await wrapper.find('[data-testid="qa-ask"]').trigger('click')
    await flushPromises()
    expect(mockedCreate).toHaveBeenCalledTimes(1)
    expect(mockedAsk).toHaveBeenLastCalledWith('conv-1', { question: '第二个问题' })
    expect(wrapper.findAll('[data-testid="qa-answer"]')).toHaveLength(2)
  })

  it('改变勾选证据后下一次提问新建会话，清空选择提交空证据', async () => {
    const wrapper = mountPanel()
    await openPanel(wrapper)
    await wrapper.find('[data-testid="qa-question"]').setValue('Q1')
    await wrapper.find('[data-testid="qa-ask"]').trigger('click')
    await flushPromises()
    expect(mockedCreate).toHaveBeenCalledTimes(1)

    // 清空全部证据
    await wrapper.find('[data-testid="qa-clear-selection"]').trigger('click')
    expect(wrapper.findAll('input[type="checkbox"]').every((box) => !(box.element as HTMLInputElement).checked)).toBe(true)
    mockedCreate.mockResolvedValueOnce({
      conversation_id: 'conv-2',
      project_id: 'proj-a',
      snapshot_id: 'snap-1',
      report_id: 'run-1',
      evidence: [],
      model: null,
      policy: MODELS.policy,
      created_at: '2026-12-26T10:01:00+08:00',
    })
    mockedAsk.mockResolvedValueOnce(
      answerFixture({
        conversation_id: 'conv-2',
        status: 'unknown',
        accepted: false,
        answer: '未知：未选择可核对的证据对象，无法回答。',
        cited_ids: [],
        citations: [],
        evidence: [],
        missing_evidence_hint: true,
        reason: 'no_selected_evidence',
        model: null,
      })
    )
    await wrapper.find('[data-testid="qa-question"]').setValue('没有证据')
    await wrapper.find('[data-testid="qa-ask"]').trigger('click')
    await flushPromises()
    expect(mockedCreate).toHaveBeenCalledTimes(2)
    expect(mockedCreate).toHaveBeenLastCalledWith(
      expect.objectContaining({ evidence: [] })
    )
    expect(wrapper.find('[data-testid="qa-missing-hint"]').exists()).toBe(true)

    // 全选后再次提问：选择变化，创建第三个会话
    await wrapper.find('[data-testid="qa-select-all"]').trigger('click')
    mockedCreate.mockResolvedValueOnce({
      conversation_id: 'conv-3',
      project_id: 'proj-a',
      snapshot_id: 'snap-1',
      report_id: 'run-1',
      evidence: OPTIONS.map((item) => item.payload),
      model: MODELS.models[0],
      policy: MODELS.policy,
      created_at: '2026-12-26T10:02:00+08:00',
    })
    await wrapper.find('[data-testid="qa-question"]').setValue('全选后')
    await wrapper.find('[data-testid="qa-ask"]').trigger('click')
    await flushPromises()
    expect(mockedCreate).toHaveBeenCalledTimes(3)
  })

  it('拒绝不存在的证据 ID 并显示缺失提示，答案不展示无依据结论', async () => {
    mockedAsk.mockResolvedValueOnce(
      answerFixture({
        status: 'unknown',
        accepted: false,
        action: 'reject_unsupported_claim_and_preserve_verified_evidence',
        answer: '未知：模型回答引用了未选中或不存在的证据 ID（E-404），已拒绝该结论。',
        cited_ids: ['E1'],
        rejected_ids: ['E404'],
        missing_evidence_hint: true,
      })
    )
    const wrapper = mountPanel()
    await openPanel(wrapper)
    await wrapper.find('[data-testid="qa-question"]').setValue('引用不存在 ID')
    await wrapper.find('[data-testid="qa-ask"]').trigger('click')
    await flushPromises()
    const answer = wrapper.find('[data-testid="qa-answer"]').text()
    expect(answer).toContain('未知')
    expect(wrapper.find('[data-testid="qa-rejected"]').text()).toContain('E404')
    expect(wrapper.find('[data-testid="qa-missing-hint"]').exists()).toBe(true)
  })

  it('模型不可用时保留面板并提示，重试可恢复', async () => {
    mockedFetch.mockRejectedValueOnce(new Error('模型服务不可用'))
    const wrapper = mountPanel()
    await openPanel(wrapper)
    const status = wrapper.find('[data-testid="qa-model-status"]').text()
    expect(status).toContain('模型服务不可用')
    expect(status).toContain('报告仍可查看')
    expect(wrapper.find('[data-testid="qa-evidence-list"]').exists()).toBe(true)

    mockedFetch.mockResolvedValueOnce(MODELS)
    await wrapper.find('[data-testid="qa-refresh-models"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="qa-model-status"]').text()).toContain('仅允许本地模型')
  })

  it('模型目录不可用（无本地模型）时展示原因，提问错误来自服务端', async () => {
    mockedFetch.mockResolvedValueOnce({
      available: false,
      reason: 'no_local_model',
      default_model_id: '',
      models: [],
      policy: { local_only: true, external_fallback_allowed: false },
    })
    mockedCreate.mockRejectedValueOnce({
      response: {
        status: 503,
        data: { detail: { code: 'no_local_model', message: '当前没有可用本地模型' } },
      },
    })
    const wrapper = mountPanel()
    await openPanel(wrapper)
    expect(wrapper.find('[data-testid="qa-model-status"]').text()).toContain('本地模型当前不可用')
    await wrapper.find('[data-testid="qa-question"]').setValue('模型不可用还能问吗')
    await wrapper.find('[data-testid="qa-ask"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="qa-error"]').text()).toContain('当前没有可用本地模型')
    expect(wrapper.find('[data-testid="qa-answers"]').exists()).toBe(false)
  })

  it('报告没有证据对象时提示将返回未知，仍可发起提问', async () => {
    mockedCreate.mockResolvedValueOnce({
      conversation_id: 'conv-empty',
      project_id: 'proj-a',
      snapshot_id: 'snap-1',
      report_id: 'run-1',
      evidence: [],
      model: null,
      policy: MODELS.policy,
      created_at: '2026-12-26T10:00:00+08:00',
    })
    mockedAsk.mockResolvedValueOnce(
      answerFixture({
        conversation_id: 'conv-empty',
        status: 'unknown',
        accepted: false,
        answer: '未知：未选择可核对的证据对象，无法回答。',
        cited_ids: [],
        citations: [],
        evidence: [],
        missing_evidence_hint: true,
        reason: 'no_selected_evidence',
        model: null,
      })
    )
    const wrapper = mountPanel({
      evidenceOptions: [],
      evidenceOptionsTotal: 0,
    })
    await openPanel(wrapper)
    expect(wrapper.find('[data-testid="qa-no-evidence"]').text()).toContain('返回“未知”')
    await wrapper.find('[data-testid="qa-question"]').setValue('没有证据')
    await wrapper.find('[data-testid="qa-ask"]').trigger('click')
    await flushPromises()
    expect(mockedCreate).toHaveBeenCalledWith(
      expect.objectContaining({ evidence: [] })
    )
    expect(wrapper.find('[data-testid="qa-answer"]').text()).toContain('未知')
  })

  it('超过展示上限时提示总数，且空问题不触发请求', async () => {
    const wrapper = mountPanel({ evidenceOptionsTotal: 25 })
    await openPanel(wrapper)
    expect(wrapper.find('[data-testid="qa-options-limit"]').text()).toContain('共 25 条')
    expect(wrapper.find('[data-testid="qa-options-limit"]').text()).toContain('最多选择 20 条')
    await wrapper.find('[data-testid="qa-ask"]').trigger('click')
    expect(mockedCreate).not.toHaveBeenCalled()
  })

  it('切换模型后下一次提问新建会话并使用新模型，不沿用旧会话', async () => {
    const wrapper = mountPanel()
    await openPanel(wrapper)
    await wrapper.find('[data-testid="qa-question"]').setValue('模型 A 的问题')
    await wrapper.find('[data-testid="qa-ask"]').trigger('click')
    await flushPromises()
    expect(mockedCreate).toHaveBeenCalledTimes(1)
    expect(mockedCreate).toHaveBeenLastCalledWith(
      expect.objectContaining({ model_id: 'local-chat' })
    )
    expect(mockedAsk).toHaveBeenLastCalledWith('conv-1', { question: '模型 A 的问题' })

    mockedCreate.mockResolvedValueOnce({
      conversation_id: 'conv-model-b',
      project_id: 'proj-a',
      snapshot_id: 'snap-1',
      report_id: 'run-1',
      evidence: OPTIONS.map((item) => item.payload),
      model: MODELS.models[1],
      policy: MODELS.policy,
      created_at: '2026-12-26T10:05:00+08:00',
    })
    await wrapper.find('[data-testid="qa-model-select"]').setValue('local-backup')
    await flushPromises()
    // 切换模型后旧会话轮次清空，下一次提问创建新会话
    expect(wrapper.findAll('[data-testid="qa-answer"]')).toHaveLength(0)
    await wrapper.find('[data-testid="qa-question"]').setValue('模型 B 的问题')
    await wrapper.find('[data-testid="qa-ask"]').trigger('click')
    await flushPromises()
    expect(mockedCreate).toHaveBeenCalledTimes(2)
    expect(mockedCreate).toHaveBeenLastCalledWith(
      expect.objectContaining({ model_id: 'local-backup' })
    )
    expect(mockedAsk).toHaveBeenLastCalledWith('conv-model-b', { question: '模型 B 的问题' })
  })

  it('真实报告夹具导入后，创建会话请求保留版本/容器/测试/配置关键字段', async () => {
    const fixturePath = resolve(
      process.cwd(),
      '../backend/tests/fixtures/project_assistant/report_evidence_contract.json'
    )
    const parsed = parseProjectReportText(readFileSync(fixturePath, 'utf8'))
    expect(parsed.ok).toBe(true)
    if (!parsed.ok) return
    const view = buildReportView(parsed.report)
    mockedCreate.mockResolvedValueOnce({
      conversation_id: 'conv-contract',
      project_id: 'langchain_rag_demo',
      snapshot_id: 'snap-contract-20261226',
      report_id: 'm2-05-contract-fixture',
      evidence: view.evidenceOptions.map((option) => option.payload),
      model: MODELS.models[0],
      policy: MODELS.policy,
      created_at: '2026-12-26T10:10:00+08:00',
    })
    const wrapper = mountPanel({
      projectId: 'langchain_rag_demo',
      snapshotId: 'snap-contract-20261226',
      reportId: 'm2-05-contract-fixture',
      evidenceOptions: view.evidenceOptions,
      evidenceOptionsTotal: view.evidenceOptionsTotal,
    })
    await openPanel(wrapper)
    await wrapper.find('[data-testid="qa-question"]').setValue('当前服务运行了吗？')
    await wrapper.find('[data-testid="qa-ask"]').trigger('click')
    await flushPromises()
    expect(mockedCreate).toHaveBeenCalledTimes(1)
    const request = mockedCreate.mock.calls[0]?.[0]
    expect(request).toBeTruthy()
    const byId = new Map((request?.evidence ?? []).map((item) => [String(item.id), item]))
    expect(byId.get('E-RUNTIME-VERSION-1')).toMatchObject({
      source_head: 'b593c41d4dfc107427ee674a312c3723b90b24b5',
      image_commit: 'b593c41d4dfc107427ee674a312c3723b90b24b5',
      synthetic: true,
    })
    expect(byId.get('E-RUNTIME-CONTAINERS-1')).toMatchObject({
      mode: 'on_demand',
      running: 0,
      services: '无',
      synthetic: true,
    })
    expect(byId.get('E-RUNTIME-TESTS-2')).toMatchObject({
      unit: 'passed',
      integration: 'skipped',
      synthetic: true,
    })
    expect(byId.get('E-CFG-TOP_K-2')).toMatchObject({
      key: 'TOP_K',
      value: 3,
      active: true,
    })
    expect(mockedAsk).toHaveBeenCalledWith('conv-contract', { question: '当前服务运行了吗？' })
  })

  it('超过 20 条时全部展示并允许自由勾选任意 20 条', async () => {
    const manyOptions = Array.from({ length: 22 }, (_, index) => ({
      id: `E-${index + 1}`,
      group: '运行证据',
      kind: 'runtime',
      locator: `runtime_snapshot#/items/${index}`,
      detail: `item ${index + 1}`,
      payload: { id: `E-${index + 1}`, kind: 'runtime', value: index },
    }))
    const wrapper = mountPanel({
      evidenceOptions: manyOptions,
      evidenceOptionsTotal: manyOptions.length,
    })
    await openPanel(wrapper)
    const checkboxes = wrapper.findAll('input[type="checkbox"]')
    expect(checkboxes).toHaveLength(22)
    expect(checkboxes.slice(0, 20).every((box) => (box.element as HTMLInputElement).checked)).toBe(
      true
    )
    expect((checkboxes[20].element as HTMLInputElement).disabled).toBe(true)
    expect((checkboxes[21].element as HTMLInputElement).disabled).toBe(true)

    // 取消勾选其中一条后可自由改选第 21 条，而不是只能选前 20 条
    await checkboxes[0].setValue(false)
    expect((checkboxes[20].element as HTMLInputElement).disabled).toBe(false)
    await checkboxes[20].setValue(true)
    const checkedCount = wrapper
      .findAll('input[type="checkbox"]')
      .filter((box) => (box.element as HTMLInputElement).checked).length
    expect(checkedCount).toBe(20)
    expect((wrapper.findAll('input[type="checkbox"]')[21].element as HTMLInputElement).disabled).toBe(
      true
    )
  })
})

describe('ProjectQaPanel VIS-6：勾选与查看分离、引用定位与异步隔离', () => {
  it('定位按钮只发出定位事件不改变勾选，已选条数与发送范围独立展示', async () => {
    const wrapper = mountPanel()
    await openPanel(wrapper)
    const boxes = wrapper.findAll('input[type="checkbox"]')
    expect((boxes[0].element as HTMLInputElement).checked).toBe(true)
    expect(wrapper.find('[data-testid="qa-selection-hint"]').text()).toContain('已选 2 条证据')
    expect(wrapper.find('[data-testid="qa-selected-ids"]').text()).toContain('E1')
    expect(wrapper.find('[data-testid="qa-selected-ids"]').text()).toContain('E2')

    // 取消第一项勾选后，已选条数与 ID 同步更新
    await boxes[0].setValue(false)
    expect(wrapper.find('[data-testid="qa-selection-hint"]').text()).toContain('已选 1 条证据')
    expect(wrapper.find('[data-testid="qa-selected-ids"]').text()).not.toContain('E1')
    expect(wrapper.find('[data-testid="qa-selected-ids"]').text()).toContain('E2')

    // 点击「定位」只触发事件，不改变勾选状态
    await wrapper.find('[data-testid="qa-view-evidence-0"]').trigger('click')
    const emitted = wrapper.emitted('locate-evidence')
    expect(emitted?.[0]?.[0]).toEqual({
      id: 'E1',
      locator: 'config_snapshot#/values/TOP_K',
    })
    expect((wrapper.findAll('input[type="checkbox"]')[0].element as HTMLInputElement).checked).toBe(
      false
    )
    expect(
      wrapper
        .findAll('input[type="checkbox"]')
        .filter((box) => (box.element as HTMLInputElement).checked)
    ).toHaveLength(1)

    // 提问后回答状态使用中文标签，引用可发起定位
    await wrapper.find('[data-testid="qa-question"]').setValue('问题')
    await wrapper.find('[data-testid="qa-ask"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="qa-answer"]').text()).toContain('已核实')
    await wrapper.find('[data-testid="qa-citation-locate-E1"]').trigger('click')
    const events = wrapper.emitted('locate-evidence')
    expect(events?.at(-1)?.[0]).toEqual({
      id: 'E1',
      locator: 'config_snapshot#/values/TOP_K',
    })
    // 定位后勾选仍保持原状
    expect((wrapper.findAll('input[type="checkbox"]')[0].element as HTMLInputElement).checked).toBe(
      false
    )
  })

  it('切换报告时清空旧问题/回答/勾选并丢弃迟到响应，新报告可正常追问', async () => {
    let resolveOldAsk!: (value: ProjectQaAnswer) => void
    mockedAsk.mockReturnValueOnce(
      new Promise<ProjectQaAnswer>((resolve) => {
        resolveOldAsk = resolve
      })
    )
    const wrapper = mountPanel()
    await openPanel(wrapper)
    await wrapper.find('[data-testid="qa-question"]').setValue('旧报告问题')
    await wrapper.find('[data-testid="qa-ask"]').trigger('click')
    await flushPromises()
    expect(mockedCreate).toHaveBeenCalledTimes(1)
    expect(mockedAsk).toHaveBeenCalledTimes(1)

    const newOptions = [
      {
        id: 'E9',
        group: '配置核对',
        kind: 'config',
        locator: 'config_snapshot#/values/X',
        detail: 'X = 1',
        payload: { id: 'E9', kind: 'config', locator: 'config_snapshot#/values/X', value: 1 },
      },
    ]
    await wrapper.setProps({
      projectId: 'proj-b',
      snapshotId: 'snap-2',
      reportId: 'run-2',
      evidenceOptions: newOptions,
      evidenceOptionsTotal: 1,
    })
    await flushPromises()
    expect((wrapper.find('[data-testid="qa-question"]').element as HTMLTextAreaElement).value).toBe(
      ''
    )
    expect(wrapper.findAll('[data-testid="qa-answer"]')).toHaveLength(0)
    expect(wrapper.find('[data-testid="qa-error"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="qa-selected-ids"]').text()).toContain('E9')
    expect(wrapper.find('[data-testid="qa-selected-ids"]').text()).not.toContain('E1')

    // 旧报告的回答迟到返回：不得写入新会话，也不得污染错误态
    resolveOldAsk(answerFixture({ answer: '旧回答 [E1]。' }))
    await flushPromises()
    expect(wrapper.findAll('[data-testid="qa-answer"]')).toHaveLength(0)
    expect(wrapper.find('[data-testid="qa-error"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="qa-question"]').text()).not.toContain('旧报告问题')

    // 新报告正常提问并携带新证据
    mockedCreate.mockResolvedValueOnce({
      conversation_id: 'conv-new',
      project_id: 'proj-b',
      snapshot_id: 'snap-2',
      report_id: 'run-2',
      evidence: newOptions.map((item) => item.payload),
      model: MODELS.models[0],
      policy: MODELS.policy,
      created_at: '2026-12-26T10:10:00+08:00',
    })
    mockedAsk.mockResolvedValueOnce(
      answerFixture({
        conversation_id: 'conv-new',
        answer: '新回答 [E9]。',
        cited_ids: ['E9'],
        citations: [{ id: 'E9', kind: 'config', locator: 'config_snapshot#/values/X' }],
      })
    )
    await wrapper.find('[data-testid="qa-question"]').setValue('新报告问题')
    await wrapper.find('[data-testid="qa-ask"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-testid="qa-answer"]').text()).toContain('新回答 [E9]。')
    expect(mockedCreate).toHaveBeenLastCalledWith(
      expect.objectContaining({
        project_id: 'proj-b',
        snapshot_id: 'snap-2',
        report_id: 'run-2',
        evidence: newOptions.map((item) => item.payload),
      })
    )
  })

  it('切换账号时清空回答/问题/勾选，丢弃旧账号迟到的模型目录响应', async () => {
    let resolveOldModels!: (value: ProjectQaModelsResponse) => void
    mockedFetch.mockReturnValueOnce(
      new Promise<ProjectQaModelsResponse>((resolve) => {
        resolveOldModels = resolve
      })
    )
    const wrapper = mountPanel({ accountKey: 'user-a' })
    await wrapper.find('[data-testid="open-qa-panel"]').trigger('click')
    await flushPromises()
    expect(mockedFetch).toHaveBeenCalledTimes(1)

    // 模型目录未返回时切换账号：重新读取目录
    mockedFetch.mockResolvedValueOnce(MODELS)
    await wrapper.setProps({ accountKey: 'user-b' })
    await flushPromises()
    expect(mockedFetch).toHaveBeenCalledTimes(2)
    // 旧账号迟到的模型目录不得覆盖新账号
    resolveOldModels({
      ...MODELS,
      default_model_id: 'stale-model',
      models: [{ id: 'stale-model', display_name: '旧账号模型', local: true }],
    })
    await flushPromises()
    const selectText = wrapper.find('[data-testid="qa-model-select"]').text()
    expect(selectText).toContain('本地聊天')
    expect(selectText).not.toContain('旧账号模型')

    // 新账号提问成功后再次切换账号：回答、草稿与勾选全部清空
    await wrapper.find('[data-testid="qa-question"]').setValue('问题 A')
    await wrapper.find('[data-testid="qa-ask"]').trigger('click')
    await flushPromises()
    expect(wrapper.findAll('[data-testid="qa-answer"]')).toHaveLength(1)
    await wrapper.find('[data-testid="qa-question"]').setValue('未发送草稿')
    mockedFetch.mockResolvedValueOnce(MODELS)
    await wrapper.setProps({ accountKey: 'user-c' })
    await flushPromises()
    expect(wrapper.findAll('[data-testid="qa-answer"]')).toHaveLength(0)
    expect((wrapper.find('[data-testid="qa-question"]').element as HTMLTextAreaElement).value).toBe(
      ''
    )
    expect(
      wrapper
        .findAll('input[type="checkbox"]')
        .every((box) => (box.element as HTMLInputElement).checked)
    ).toBe(true)
  })
})
