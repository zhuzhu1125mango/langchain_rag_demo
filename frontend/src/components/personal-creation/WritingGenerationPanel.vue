<script setup lang="ts">
/**
 * B2b-03 正式创作页 · 模拟生成与双版本对照面板。
 *
 * 安全与边界：
 * - 仅调用本服务 /personal/writings/{id}/generate* 接口，不直接调用任何模型；
 *   服务端开关默认关闭时返回 503 model_unavailable，面板明确提示未开放；
 * - 批次轮询按“账号代次 + 作品 ID + 本地 runSeq”隔离，切号/换作品/卸载立即停止；
 * - 只有两变体（original_voice / literary_prose）共同成功且草稿版本可读时才允许采纳；
 *   refused/partial/failed/cancelled/invalidated 不展示为可采纳成稿；
 * - 采纳只把段落写入父组件本地编辑底稿，保存仍走既有 R7/R10 双 ID 与乐观锁保护；
 * - 409 source_invalidated 向上抛出，由父组件打开既有 R7 决策面板。
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import {
  cancelGenerationBatch,
  generateWriting,
  getGenerationBatch,
  getWritingVersion,
  listGenerationBatches,
  newClientRequestId,
  normalizeWritingError,
  type GenerateBatch,
  type GenerateWritingPayload,
  type WritingParagraph,
  type WritingSourceLink,
  type WritingVersion,
  type WritingVersionSummary
} from '@/queries/personalWritings'
import {
  collectValidationErrors,
  validationErrorLabel,
  type SafeValidationErrors
} from '@/utils/generationValidation'
// P3c-B：文风卡离线体验（纯本地只读模块，不进入生成请求/批次/采纳状态机）。
import StyleCardExperience from './style-experience/StyleCardExperience.vue'

defineOptions({ name: 'WritingGenerationPanel' })

const props = defineProps<{
  writingId: string | null
  snapshotId: string | null
  outlineVersionId: string | null
  outlineSha256: string | null
  outlineConfirmed: boolean
  /** 账号代次（authScope），变化即清空全部批次缓存与在途响应。 */
  accountKey: string
  /** 服务端开关：true 开放；false 明确关闭；null 未知（提交后以 503 为准）。 */
  generationEnabled: boolean | null
  /** R15：提纲 dirty/保存中/确认中等门控原因，由父组件计算并展示。 */
  outlineBlockedHint?: string | null
  /** R15：提纲上下文指纹（版本/sha/dirty），生成后变化则旧批次视图标记过期。 */
  outlineContextKey?: string | null
}>()

const emit = defineEmits<{
  (
    e: 'adopt-paragraphs',
    payload: {
      paragraphs: WritingParagraph[]
      variant: string
      batchId?: string | null
      /** R20：本次点选变体对应的实际服务端草稿版本 ID/版本号（非最大版本号猜测）。 */
      sourceVersionId?: string | null
      sourceVersionNo?: number | null
    }
  ): void
  (
    e: 'edit-draft',
    version: WritingVersion,
    batchId?: string | null,
    sourceVersion?: { id: string | null; versionNo: number | null }
  ): void
  (e: 'source-invalidated', error: unknown): void
  /** R15：批次到达成功终态，父组件据此刷新作品详情/乐观锁最新版本号。 */
  (
    e: 'terminal',
    payload: { batch: GenerateBatch; versions_summary: WritingVersionSummary[] }
  ): void
}>()

type Phase =
  | 'idle'
  | 'submitting'
  | 'polling'
  | 'succeeded'
  | 'failed'
  | 'cancelled'
  | 'invalidated'
  | 'refused'
  | 'unavailable'

const VARIANTS = [
  { key: 'original_voice', label: '原创原声' },
  { key: 'literary_prose', label: '文艺散文' }
] as const

const phase = ref<Phase>('idle')
const batch = ref<GenerateBatch | null>(null)
const summaries = ref<WritingVersionSummary[]>([])
const draftVersions = ref<Record<string, WritingVersion>>({})
const activeVariant = ref<string>('original_voice')
const picked = ref<Record<string, boolean>>({})
const errorMessage = ref('')
const infoMessage = ref('')
const cancelBusy = ref(false)
const lastSubmitLost = ref(false)
/** R15：提交同步请求期间用户请求取消；批次一旦出现立即取消。 */
const cancelRequested = ref(false)
/** R15：同一批次的取消幂等键，取消响应丢失重试时必须复用，不生成新键。 */
const activeCancelRequestId = ref<string | null>(null)
/** R15：生成后提纲上下文发生变化，旧批次结果不得冒充当前提纲，隐藏采纳。 */
const outlineStale = ref(false)
/** 技术详情默认折叠，避免批次/版本内部字段占据主视觉。 */
const batchTechOpen = ref(false)
const versionTechOpen = ref(false)
/** B2b-02：三处 validation_errors 并集后的安全展示（白名单外内容只计数不渲染）。 */
const safeValidation = ref<SafeValidationErrors>({ codes: [], unsafeCount: 0 })

/** B2b-02：拒答/回收/终态冲突的固定安全文案，不展示 provider 原始消息。 */
const SAFE_REFUSED_MESSAGE =
  '模型拒答或返回空稿：素材不足或输出未通过严格校验，本次未创建草稿版本；可补充素材或核对提纲后以新请求重试。'
const SAFE_STALE_RECLAIMED_MESSAGE =
  '该批次已被服务端回收终止（状态过期或并发操作回收），未产生草稿版本；请以新请求重新生成。'
const SAFE_TERMINAL_CONFLICT_MESSAGE =
  '批次已处于终态，当前操作与最新状态冲突；已刷新批次状态，请勿重复提交。'

/** 从响应体/批次/progress 三处收集并归一化校验错误；轮询、重放、失败态共用。 */
function syncValidation(...containers: unknown[]): void {
  safeValidation.value = collectValidationErrors(...containers)
}

let runSeq = 0
let pollTimer: ReturnType<typeof setTimeout> | null = null
let pollAttempts = 0
let pollStartedAt = 0
let frozenIntent: { requestId: string; payload: GenerateWritingPayload; fingerprint: string } | null = null
let startedContextKey: string | null = null

const TERMINAL_STATUSES = new Set([
  'succeeded',
  'completed',
  'failed',
  'cancelled',
  'invalidated',
  'refused'
])

const closed = computed(() => props.generationEnabled === false)
const busy = computed(() => phase.value === 'submitting' || phase.value === 'polling')

const missingPrerequisites = computed<string[]>(() => {
  const missing: string[] = []
  if (!props.writingId) missing.push('作品')
  if (!props.snapshotId) missing.push('本次素材快照')
  if (!props.outlineVersionId || !props.outlineSha256) missing.push('已确认提纲版本')
  if (!props.outlineConfirmed) missing.push('提纲确认')
  return missing
})

const canStart = computed(
  () =>
    !closed.value &&
    !busy.value &&
    missingPrerequisites.value.length === 0 &&
    !!props.writingId
)

const draftByVariant = computed<Record<string, WritingVersionSummary>>(() => {
  const map: Record<string, WritingVersionSummary> = {}
  for (const summary of summaries.value) {
    if (summary.kind !== 'draft') continue
    const variant = summary.variant || ''
    if (variant && !map[variant]) map[variant] = summary
  }
  // 兼容后端未在 summary 上回传 variant：按返回顺序补位两个变体。
  const drafts = summaries.value.filter((s) => s.kind === 'draft')
  VARIANTS.forEach((variant, index) => {
    if (!map[variant.key] && drafts[index]) map[variant.key] = drafts[index]
  })
  return map
})

/** 两变体共同成功且完整草稿可读，才允许采纳；提纲已变更的旧批次不得采纳。 */
const adoptable = computed(() => {
  if (outlineStale.value) return false
  if (phase.value !== 'succeeded' || batch.value?.status !== 'succeeded') return false
  return VARIANTS.every((variant) => {
    const summary = draftByVariant.value[variant.key]
    return !!summary && !!draftVersions.value[variant.key]
  })
})

const activeVersion = computed<WritingVersion | null>(
  () => draftVersions.value[activeVariant.value] ?? null
)
const activeParagraphs = computed<WritingParagraph[]>(() => activeVersion.value?.paragraphs ?? [])

const pickedCount = computed(
  () => Object.entries(picked.value).filter(([key, value]) => value && key.startsWith(`${activeVariant.value}:`)).length
)

const statusLabel = computed(() => {
  const status = batch.value?.status ?? ''
  const map: Record<string, string> = {
    pending: '排队中',
    running: '生成中',
    succeeded: '已完成',
    completed: '已完成',
    failed: '生成失败',
    cancelled: '已取消',
    invalidated: '来源已失效',
    refused: '素材不足，拒答'
  }
  return map[status] ?? (status || '空闲')
})

const progressText = computed(() => {
  const progress = batch.value?.progress
  if (!progress) return ''
  const done = progress.done ?? 0
  const total = progress.total ?? 0
  if (total > 0) return `${stageLabel(progress.stage)}（${done}/${total}）`
  return stageLabel(progress.stage)
})

/** P3C：段落角色普通视图中文化；原始 role 仅在段落技术详情中展示。 */
const PARAGRAPH_ROLE_LABELS: Record<string, string> = {
  heading: '标题',
  title: '标题',
  subtitle: '副标题',
  paragraph: '正文',
  quote: '引用',
  list_item: '列表项'
}
function paragraphRoleLabel(role?: string | null): string {
  if (!role) return '正文'
  return PARAGRAPH_ROLE_LABELS[role] ?? '段落'
}

/** P3C：来源标记普通视图中文化；未知枚举不直接外露，原始值进技术详情。 */
const PROVENANCE_LABELS: Record<string, string> = {
  auto_heading: '自动标题',
  auto_excerpt: '自动摘录',
  rewritten_pending_review: '改写待核对',
  user: '用户撰写',
  user_stated: '用户自述'
}
function provenanceLabel(value?: string | null): string {
  if (!value) return ''
  return PROVENANCE_LABELS[value] ?? '来源标记'
}

/** P3C：批次进度阶段中文化，原始 stage 保留在批次技术信息 JSON 中。 */
const STAGE_LABELS: Record<string, string> = {
  pending: '排队中',
  queued: '排队中',
  running: '生成中',
  generating: '生成中',
  done: '已完成',
  completed: '已完成',
  succeeded: '已完成',
  failed: '生成失败',
  refused: '已拒答',
  cancelled: '已取消'
}
function stageLabel(stage?: string | null): string {
  if (!stage) return '处理中'
  return STAGE_LABELS[stage] ?? '处理中'
}

function stopTimer(): void {
  if (pollTimer) {
    clearTimeout(pollTimer)
    pollTimer = null
  }
}

function isCurrent(seq: number): boolean {
  return seq === runSeq && !!props.writingId
}

function resetView(): void {
  stopTimer()
  runSeq += 1
  phase.value = 'idle'
  batch.value = null
  summaries.value = []
  draftVersions.value = {}
  activeVariant.value = 'original_voice'
  picked.value = {}
  errorMessage.value = ''
  infoMessage.value = ''
  cancelBusy.value = false
  lastSubmitLost.value = false
  cancelRequested.value = false
  activeCancelRequestId.value = null
  outlineStale.value = false
  batchTechOpen.value = false
  versionTechOpen.value = false
  safeValidation.value = { codes: [], unsafeCount: 0 }
  startedContextKey = null
  pollAttempts = 0
  frozenIntent = null
}

watch(
  () => [props.accountKey, props.writingId],
  () => resetView()
)

// R15：生成开始后提纲版本/sha/dirty 变化（用户改了提纲、保存或确认），旧批次标记过期。
watch(
  () => props.outlineContextKey,
  (nextKey) => {
    if (startedContextKey !== null && nextKey !== startedContextKey && phase.value !== 'idle') {
      outlineStale.value = true
    }
  }
)

onBeforeUnmount(() => {
  runSeq += 1
  stopTimer()
})

function fingerprintOf(input: {
  writingId: string
  snapshotId: string
  outlineVersionId: string
  outlineSha256: string
  variants: string[]
}): string {
  return JSON.stringify({
    writing_id: input.writingId,
    snapshot_id: input.snapshotId,
    outline_version_id: input.outlineVersionId,
    outline_sha256: input.outlineSha256,
    variants: input.variants
  })
}

/** 发起生成；reuseIntent=true 时复用冻结的 client_request_id 与载荷（响应丢失重试）。 */
async function startGeneration(reuseIntent = false): Promise<void> {
  if (!canStart.value || !props.writingId) return
  const seq = ++runSeq
  stopTimer()
  errorMessage.value = ''
  infoMessage.value = ''
  lastSubmitLost.value = false

  const business = {
    writingId: props.writingId,
    snapshotId: props.snapshotId as string,
    outlineVersionId: props.outlineVersionId as string,
    outlineSha256: props.outlineSha256 as string,
    variants: VARIANTS.map((v) => v.key)
  }
  const fingerprint = fingerprintOf(business)
  if (!reuseIntent || !frozenIntent || frozenIntent.fingerprint !== fingerprint) {
    const requestId = newClientRequestId('gen')
    frozenIntent = {
      requestId,
      payload: {
        client_request_id: requestId,
        snapshot_id: props.snapshotId as string,
        outline_version_id: props.outlineVersionId as string,
        outline_sha256: props.outlineSha256 as string,
        variants: VARIANTS.map((v) => v.key),
        idempotency_scope: 'writing_generation_v1'
      },
      fingerprint
    }
  }
  const payload = frozenIntent.payload
  phase.value = 'submitting'
  cancelRequested.value = false
  activeCancelRequestId.value = null
  outlineStale.value = false
  startedContextKey = props.outlineContextKey ?? null

  try {
    const res = await generateWriting(props.writingId, payload)
    if (!isCurrent(seq)) return
    // R15：同步 POST 在途期间已通过批次列表取消并进入终态时，迟到的成功响应不得覆盖取消结果。
    if (batch.value && TERMINAL_STATUSES.has(batch.value.status)) return
    await acceptBatch(res, seq)
  } catch (error) {
    if (!isCurrent(seq)) return
    await handleSubmitError(error, seq)
  }
}

/**
 * R15：同步 POST 提交中尚无批次号时，按当前请求身份查活跃批次并取消。
 * 若批次尚未落库，则登记 cancelRequested，acceptBatch 拿到批次后立即取消。
 */
async function requestCancelDuringSubmit(): Promise<void> {
  if (!props.writingId || cancelBusy.value) return
  cancelRequested.value = true
  try {
    const list = await listGenerationBatches(props.writingId)
    if (!isCurrent(runSeq)) return
    const items = list.items ?? []
    const matched =
      items.find(
        (item) =>
          ['pending', 'running'].includes(item.status) &&
          (!frozenIntent?.requestId || item.client_request_id === frozenIntent.requestId)
      ) ?? items.find((item) => ['pending', 'running'].includes(item.status))
    if (matched?.id) {
      batch.value = matched
      await doCancel(matched.id)
    } else {
      infoMessage.value = '请求仍在提交、批次尚未落库；已登记取消，批次创建后将立即取消，也可稍后在批次列表取消。'
    }
  } catch {
    if (!isCurrent(runSeq)) return
    infoMessage.value = '暂时无法查询在途批次；提交完成后可点击“取消生成”，取消请求会沿用同一取消键。'
  }
}

/** 从错误 detail（含 extra）中提取服务端批次摘要。 */
function batchFromError(detail: Record<string, unknown>): GenerateBatch | null {
  const extra =
    detail.extra && typeof detail.extra === 'object'
      ? (detail.extra as Record<string, unknown>)
      : {}
  const candidate =
    (detail.batch as GenerateBatch | undefined) ??
    (extra.batch as GenerateBatch | undefined) ??
    null
  return candidate && candidate.id ? candidate : null
}

async function handleSubmitError(error: unknown, seq: number): Promise<void> {
  const normalized = normalizeWritingError(error)
  const detail =
    normalized.rawDetail && typeof normalized.rawDetail === 'object'
      ? (normalized.rawDetail as Record<string, unknown>)
      : {}
  const errorBatch = batchFromError(detail)
  // B2b-02：错误响应体可能在顶层/批次/progress 三处携带 validation_errors，先安全归一化。
  syncValidation(detail, errorBatch, errorBatch?.progress)

  if (normalized.status === 409 && normalized.code === 'generation_in_progress') {
    const extra =
      detail.extra && typeof detail.extra === 'object'
        ? (detail.extra as Record<string, unknown>)
        : {}
    const batchId =
      (detail.batch_id as string) ||
      (extra.batch_id as string) ||
      errorBatch?.id
    if (batchId) {
      infoMessage.value = '该作品已有进行中的生成批次，已为你打开进度，不会重复生成。'
      await beginPolling(batchId, seq, errorBatch)
      return
    }
    // 竞态兜底（IntegrityError 分支可能不带 batch_id）：不引导同键重试，提示刷新批次。
    phase.value = 'failed'
    lastSubmitLost.value = false
    errorMessage.value = normalized.message || '该作品已有进行中的生成批次，请刷新作品详情查看进度，避免重复生成。'
    return
  }

  // B2b-01 三态路由：显式空白名单/未知外部路由在 ENABLED=true 时预检 400，不落批次。
  if (normalized.status === 400) {
    phase.value = 'failed'
    lastSubmitLost.value = false
    const allowed = Array.isArray(detail.allowed_routes)
      ? `（服务端允许路由：${(detail.allowed_routes as unknown[]).length
          ? (detail.allowed_routes as unknown[]).join('、')
          : '空集合，任何路由均不可用'}）`
      : ''
    errorMessage.value = `${normalized.message || '请求参数或模型路由不被允许'}${allowed}。请核对提纲/素材绑定，或联系管理员配置受信模型路由。`
    return
  }

  // 账号不存在/注销（B2b-01 实际返回 404 account_not_found，契约允许 403/404）与作品 404。
  if (normalized.status === 404 || normalized.code === 'account_not_found') {
    phase.value = 'failed'
    lastSubmitLost.value = false
    errorMessage.value =
      normalized.code === 'account_not_found'
        ? '账号不存在或已注销，请重新登录后再试。'
        : '作品或批次不存在（可能已被清理），请刷新作品详情后重试。'
    return
  }

  if (normalized.status === 409 && normalized.code === 'source_invalidated') {
    if (errorBatch) {
      batch.value = errorBatch
      summaries.value = []
    }
    phase.value = 'invalidated'
    errorMessage.value =
      normalized.message && normalized.message !== '请求失败'
        ? normalized.message
        : '来源已失效，无法写入旧稿；请在决策面板中选择独立保留、清理或重新载入。'
    emit('source-invalidated', error)
    return
  }

  // B2b-00a 边界：503 开关/路由类错误在批次创建后落 failed/model_unavailable 批次，
  // 响应 detail.extra.batch 带回批次摘要，同键重放返回同一批次。
  if (normalized.status === 503 || normalized.code === 'model_unavailable') {
    if (errorBatch) {
      batch.value = errorBatch
      summaries.value = errorBatch.versions_summary ?? []
    }
    phase.value = 'unavailable'
    lastSubmitLost.value = true
    errorMessage.value = normalized.message || '模拟生成服务当前未开放（服务端开关默认关闭），提纲、编辑与导出仍可正常使用。'
    return
  }

  // B2b-02：model_refused 即使响应未带批次摘要也展示固定拒答终态（无采纳入口、可新键重试）。
  if (normalized.status === 409 && normalized.code === 'model_refused') {
    phase.value = 'refused'
    errorMessage.value = SAFE_REFUSED_MESSAGE
    if (errorBatch) {
      batch.value = errorBatch
      summaries.value = errorBatch.versions_summary ?? []
    }
    return
  }

  // 执行期终态错误（批次已落 failed/invalidated/cancelled/refused，且无版本）。
  const terminalBatchCodes = new Set([
    'batch_invalidated',
    'batch_cancelled',
    'generation_refused',
    'model_refused',
    'stale_batch_reclaimed',
    'batch_terminal_conflict',
    'output_partial',
    'output_schema_invalid',
    'citation_invalid',
    'model_invalid_response',
    'model_timeout',
    'model_5xx'
  ])
  if (errorBatch && (terminalBatchCodes.has(normalized.code) || normalized.status === 409)) {
    batch.value = errorBatch
    summaries.value = errorBatch.versions_summary ?? []
    syncValidation(errorBatch, errorBatch.progress)
    if (TERMINAL_STATUSES.has(errorBatch.status)) {
      await applyTerminal(seq)
      return
    }
  }

  if (normalized.status === 429) {
    const retryAfter =
      (detail.retry_after_seconds as number | undefined) ??
      ((detail.extra as Record<string, unknown> | undefined)?.retry_after_seconds as number | undefined)
    phase.value = 'failed'
    errorMessage.value =
      normalized.code === 'generation_quota_exceeded'
        ? '今日生成配额已用尽，请稍后再试或联系管理员调整配额。'
        : `生成请求过于频繁${retryAfter ? `，建议 ${retryAfter} 秒后重试` : ''}。`
    return
  }

  if (normalized.status === 423 || normalized.code === 'account_locked') {
    phase.value = 'failed'
    errorMessage.value = '账号操作正在进行中（如注销流程），请稍后重试；如已注销请重新登录。'
    return
  }

  if (normalized.status === 403 || normalized.code === 'account_not_found') {
    phase.value = 'failed'
    errorMessage.value = '账号状态异常或已不存在，请重新登录后再试。'
    return
  }

  if (normalized.status === 409 && ['outline_stale', 'outline_not_confirmed', 'outline_not_current', 'snapshot_mismatch', 'snapshot_membership_denied'].includes(normalized.code)) {
    phase.value = 'failed'
    errorMessage.value = normalized.message || '提纲或素材快照已变化，请重新确认最新提纲并核对选材。'
    return
  }

  // 网络错误 / 响应丢失：保留冻结意图，允许同键重试（服务端幂等回放同一批次）。
  phase.value = 'failed'
  lastSubmitLost.value = true
  errorMessage.value = `${normalized.message || '生成请求失败'}。可使用“重试原请求”复用同一请求号，避免重复生成。`
}

async function acceptBatch(res: { batch: GenerateBatch; versions_summary?: WritingVersionSummary[]; validation_errors?: string[] }, seq: number): Promise<void> {
  batch.value = res.batch
  summaries.value = res.versions_summary ?? []
  syncValidation(res, res.batch, res.batch.progress)
  // R15：提交中已点取消，批次刚创建且仍活跃时立即取消（沿用同一取消键）。
  if (cancelRequested.value && !TERMINAL_STATUSES.has(res.batch.status) && res.batch.cancelable !== false) {
    await doCancel(res.batch.id, seq)
    return
  }
  if (TERMINAL_STATUSES.has(res.batch.status)) {
    await applyTerminal(seq)
    return
  }
  await beginPolling(res.batch.id, seq, res.batch)
}

async function beginPolling(batchId: string, seq: number, initial?: GenerateBatch | null): Promise<void> {
  stopTimer()
  phase.value = 'polling'
  pollAttempts = 0
  pollStartedAt = Date.now()
  if (initial) {
    batch.value = initial
  } else if (!batch.value || batch.value.id !== batchId) {
    batch.value = { id: batchId, status: 'pending' } as GenerateBatch
  }
  // 立即查询一次，之后按退避调度。
  await pollTick(seq)
}

function schedulePoll(delayMs: number, seq: number): void {
  stopTimer()
  pollTimer = setTimeout(() => {
    void pollTick(seq)
  }, delayMs)
}

async function pollTick(seq: number): Promise<void> {
  if (!isCurrent(seq) || !props.writingId || !batch.value) return
  const batchId = batch.value.id
  try {
    const res = await getGenerationBatch(props.writingId, batchId)
    if (!isCurrent(seq)) return
    batch.value = res.batch
    summaries.value = res.versions_summary ?? []
    syncValidation(res, res.batch, res.batch.progress)
    if (TERMINAL_STATUSES.has(res.batch.status)) {
      await applyTerminal(seq)
      return
    }
    pollAttempts += 1
    // 2s 起步指数退避至 10s；最长约 10 分钟。
    if (Date.now() - pollStartedAt > 10 * 60 * 1000) {
      phase.value = 'failed'
      errorMessage.value = '生成等待超时，可稍后重试或在作品详情中刷新批次状态。'
      return
    }
    const delay = Math.min(10000, 2000 * Math.pow(1.5, Math.min(pollAttempts, 5)))
    schedulePoll(delay, seq)
  } catch (error) {
    if (!isCurrent(seq)) return
    const normalized = normalizeWritingError(error)
    if (normalized.status === 404) {
      phase.value = 'failed'
      errorMessage.value = '批次不存在或已被清理，请刷新作品详情后重试。'
      return
    }
    pollAttempts += 1
    const delay = Math.min(10000, 2000 * Math.pow(1.5, Math.min(pollAttempts, 5)))
    schedulePoll(delay, seq)
  }
}

async function applyTerminal(seq: number): Promise<void> {
  stopTimer()
  const current = batch.value
  if (!current) return
  if (current.status === 'succeeded' || current.status === 'completed') {
    phase.value = 'succeeded'
    await loadDraftVersions(seq)
    if (!isCurrent(seq)) return
    // R15：通知父组件批次已产生新版本，刷新详情/乐观锁最新版本号，避免保存仍发旧 expected_version。
    emit('terminal', { batch: current, versions_summary: summaries.value })
    if (!adoptable.value) {
      errorMessage.value = '本次生成未同时产出两个可用版本（可能为 partial），暂不展示为可采纳成稿；请查看批次状态后重试。'
    }
    return
  }
  if (current.status === 'cancelled') {
    phase.value = 'cancelled'
    return
  }
  if (current.status === 'invalidated') {
    phase.value = 'invalidated'
    const detail = {
      code: current.error_code || 'source_invalidated',
      message: current.error_message || '素材已失效，批次被中止，未产生草稿版本。',
      derived_cleanup_status: current.status,
      snapshot_valid: false,
      recovery_required: true,
      available_actions: ['keep_independent', 'purge_auto', 'retry_cleanup', 'recover_manual_only']
    }
    emit('source-invalidated', { response: { status: 409, data: { detail } } })
    return
  }
  if (current.status === 'refused') {
    phase.value = 'refused'
    errorMessage.value =
      current.error_code === 'model_refused'
        ? SAFE_REFUSED_MESSAGE
        : current.error_message || '现有素材不足以支撑提纲要点，模型拒绝生成成稿；请补充素材后重试。'
    return
  }
  // B2b-02：#164 拒答/空稿以 failed + error_code=model_refused 落库，
  // 统一展示固定安全拒答文案（不渲染 provider 原始消息），且不进入采纳区。
  if (current.error_code === 'model_refused' || current.progress?.stage === 'refused') {
    phase.value = 'refused'
    errorMessage.value = SAFE_REFUSED_MESSAGE
    return
  }
  phase.value = 'failed'
  if (current.error_code === 'source_invalidated') {
    emit('source-invalidated', {
      response: {
        status: 409,
        data: { detail: { code: 'source_invalidated', message: current.error_message } }
      }
    })
  }
  if (current.error_code === 'stale_batch_reclaimed') {
    errorMessage.value = SAFE_STALE_RECLAIMED_MESSAGE
    return
  }
  if (current.error_code === 'batch_terminal_conflict') {
    errorMessage.value = SAFE_TERMINAL_CONFLICT_MESSAGE
    return
  }
  errorMessage.value = current.error_message || `生成未成功（${current.error_code || current.status}），可使用新请求重试。`
}

async function loadDraftVersions(seq: number): Promise<void> {
  const drafts = summaries.value.filter((s) => s.kind === 'draft')
  const loaded: Record<string, WritingVersion> = {}
  await Promise.all(
    drafts.map(async (summary) => {
      if (!props.writingId) return
      try {
        const res = await getWritingVersion(props.writingId, summary.version)
        if (!isCurrent(seq)) return
        const variant =
          summary.variant ||
          (VARIANTS.find((v) => !loaded[v.key])?.key ?? `draft-${summary.version}`)
        loaded[variant] = res.version
      } catch {
        // 单个草稿版本读取失败：adoptable 计算会因缺版本而关闭采纳入口。
      }
    })
  )
  if (isCurrent(seq)) draftVersions.value = loaded
}

async function cancelBatch(): Promise<void> {
  if (!batch.value?.id || cancelBusy.value || !props.writingId) return
  await doCancel(batch.value.id)
}

/**
 * 取消批次。cancelRequestId 按批次持久化：取消响应丢失后再次点击必须复用同一幂等键，
 * 服务端同键重放不会产生第二个取消操作；只有重新生成（resetView）才换新键。
 */
async function doCancel(batchId: string, seq: number = runSeq): Promise<void> {
  if (!props.writingId || cancelBusy.value) return
  if (!activeCancelRequestId.value) activeCancelRequestId.value = newClientRequestId('cancel')
  const cancelRequestId = activeCancelRequestId.value
  cancelBusy.value = true
  try {
    const res = await cancelGenerationBatch(props.writingId, batchId, cancelRequestId)
    if (!isCurrent(seq)) return
    cancelRequested.value = false
    batch.value = res.batch
    summaries.value = res.versions_summary ?? []
    syncValidation(res, res.batch, res.batch.progress)
    if (TERMINAL_STATUSES.has(res.batch.status)) {
      await applyTerminal(seq)
    } else {
      await beginPolling(batchId, seq, res.batch)
    }
  } catch (error) {
    if (!isCurrent(seq)) return
    const normalized = normalizeWritingError(error)
    const detail =
      normalized.rawDetail && typeof normalized.rawDetail === 'object'
        ? (normalized.rawDetail as Record<string, unknown>)
        : {}
    const conflictBatch = batchFromError(detail)
    syncValidation(detail, conflictBatch, conflictBatch?.progress)
    if (normalized.code === 'batch_not_cancelable' || normalized.status === 409) {
      if (conflictBatch) {
        batch.value = conflictBatch
        summaries.value = conflictBatch.versions_summary ?? []
        if (TERMINAL_STATUSES.has(conflictBatch.status)) {
          await applyTerminal(seq)
          return
        }
      }
      if (normalized.code === 'batch_terminal_conflict') {
        infoMessage.value = SAFE_TERMINAL_CONFLICT_MESSAGE
      } else {
        infoMessage.value = '批次已进入终态，无法取消；已刷新批次状态。'
      }
      await pollTick(seq)
    } else {
      // 网络/响应丢失：保留 activeCancelRequestId，按钮重试沿用同键。
      errorMessage.value = `${normalized.message || '取消请求失败'}；可再次点击“取消生成”重试（沿用同一取消键）。`
    }
  } finally {
    if (isCurrent(seq)) cancelBusy.value = false
  }
}

function restartWithNewIntent(): void {
  resetView()
  void startGeneration(false)
}

function retrySameIntent(): void {
  void startGeneration(true)
}

function paraKey(index: number): string {
  return `${activeVariant.value}:${activeParagraphs.value[index]?.paragraph_id || index}`
}

function togglePick(index: number): void {
  const key = paraKey(index)
  picked.value = { ...picked.value, [key]: !picked.value[key] }
}

function isPicked(index: number): boolean {
  return !!picked.value[paraKey(index)]
}

function citationsOf(paragraph: WritingParagraph): WritingSourceLink[] {
  if (Array.isArray(paragraph.citations) && paragraph.citations.length) return paragraph.citations
  if (Array.isArray(paragraph.source_links)) return paragraph.source_links
  return []
}

function lineageNeedsReview(link: WritingSourceLink): boolean {
  const raw =
    (link as { lineage_status?: unknown }).lineage_status ??
    (link as { lineageState?: unknown }).lineageState ??
    (link as { lineage_state?: unknown }).lineage_state ??
    (link as { lineage?: { status?: unknown } }).lineage?.status
  return raw === 'needs_review'
}

function issueLabels(paragraph: WritingParagraph): string[] {
  const labels: string[] = []
  const reviewStatus = paragraph.review?.status
  if (reviewStatus === 'needs_verification') labels.push('待人工核对')
  if (reviewStatus === 'insufficient_evidence') labels.push('素材不足')
  if (paragraph.provenance === 'rewritten_pending_review') labels.push('改写内容待复核')
  if (paragraph.provenance === 'user_stated') labels.push('用户陈述（无引用）')
  if (citationsOf(paragraph).some(lineageNeedsReview)) labels.push('来源谱系待核对')
  return labels
}

function adoptSelected(): void {
  if (!adoptable.value || !activeVersion.value) return
  const sourceVersion = activeVersion.value
  const selected = activeParagraphs.value.filter((_, index) => isPicked(index))
  if (!selected.length) return
  const sourceVersionId = sourceVersion.id ?? null
  const sourceVersionNo = sourceVersion.version ?? null
  emit('adopt-paragraphs', {
    // R20：每段都打上用户实际点选草稿行的服务端版本定位（同 pid 跨变体时由所选变体决定）。
    paragraphs: selected.map((paragraph) => {
      const cloned = JSON.parse(JSON.stringify(paragraph)) as WritingParagraph
      cloned.source_version_id = sourceVersionId
      cloned.source_version_no = sourceVersionNo
      return cloned
    }),
    variant: activeVariant.value,
    batchId: batch.value?.id ?? null,
    sourceVersionId,
    sourceVersionNo
  })
  infoMessage.value = `已采纳 ${selected.length} 段到编辑底稿（未采纳段落不会写入）；请在“编辑与导出”中确认并保存新版本。`
}

function adoptWholeVersion(): void {
  if (!adoptable.value || !activeVersion.value) return
  const sourceVersion = activeVersion.value
  const clonedVersion = JSON.parse(JSON.stringify(sourceVersion)) as WritingVersion
  // R20：整版以该草稿版本为 parent_version_id；段落同时带版本定位，便于后端逐段校验来源。
  const sourceVersionId = sourceVersion.id ?? null
  for (const paragraph of clonedVersion.paragraphs ?? []) {
    paragraph.source_version_id = sourceVersionId
    paragraph.source_version_no = sourceVersion.version ?? null
  }
  emit(
    'edit-draft',
    clonedVersion,
    batch.value?.id ?? null,
    { id: sourceVersionId, versionNo: sourceVersion.version ?? null }
  )
}
</script>

<template>
  <div
    class="rounded-2xl border border-line bg-surface p-3 sm:p-4"
    data-testid="creation-real-gen-panel"
  >
    <div class="flex flex-wrap items-center gap-2">
      <h3 class="text-sm font-semibold text-content-strong">模拟生成初稿（双版本对照）</h3>
      <span
        class="rounded-full px-2 py-0.5 text-xs"
        :class="busy ? 'bg-info-soft text-primary-700' : 'bg-surface-subtle text-content-secondary'"
        data-testid="creation-real-gen-status"
        :data-status="phase"
      >{{ statusLabel }}</span>
      <span class="text-[11px] text-content-muted">仅向本服务发起请求，模型可用性由服务端开关控制，默认关闭</span>
    </div>

    <!-- P3c-B 文风卡离线选择/参数预览/版本对照：独立只读区块，不改变下方生成、采纳、保存、导出与来源校验逻辑 -->
    <StyleCardExperience />

    <!-- 开关明确关闭 -->
    <div
      v-if="closed"
      class="mt-2 rounded-xl border border-dashed border-line bg-surface-muted px-3 py-3 text-xs text-content-secondary"
      data-testid="creation-real-gen-closed"
    >
      模拟生成当前未开放（服务端生成开关默认关闭，或未配置受信模型路由）。提纲保存/确认、手动编辑、来源核对与导出仍可正常使用；不会调用任何真实模型。
    </div>

    <template v-else>
      <!-- 前置条件 -->
      <p
        v-if="missingPrerequisites.length"
        class="mt-2 rounded-xl border border-warning/30 bg-warning-soft px-3 py-2 text-xs text-warning-content"
        data-testid="creation-real-gen-prereq"
      >
        生成前需要先完成：{{ missingPrerequisites.join('、') }}。请先保存并确认最新提纲，且本次已选定素材快照。
      </p>
      <p
        v-if="outlineBlockedHint"
        class="mt-2 rounded-xl border border-warning/40 bg-warning-soft px-3 py-2 text-xs text-warning-content"
        data-testid="creation-real-gen-outline-blocked"
      >
        {{ outlineBlockedHint }}
      </p>

      <!-- 操作行 -->
      <div class="mt-2 flex flex-wrap items-center gap-2">
        <button
          type="button"
          class="inline-flex min-h-10 items-center rounded-xl bg-primary-500 px-4 text-sm font-semibold text-white hover:bg-primary-600 disabled:opacity-40"
          data-testid="creation-real-gen-start"
          :disabled="!canStart"
          @click="startGeneration(false)"
        >
          {{ phase === 'submitting' ? '提交中…' : '按当前提纲与本次素材生成双版本' }}
        </button>
        <button
          v-if="(phase === 'polling' && batch?.cancelable) || phase === 'submitting'"
          type="button"
          class="inline-flex min-h-10 items-center rounded-xl border border-danger/50 px-3 text-sm text-danger-content hover:bg-danger-soft disabled:opacity-40"
          data-testid="creation-real-gen-cancel"
          :disabled="cancelBusy"
          @click="phase === 'submitting' ? requestCancelDuringSubmit() : cancelBatch()"
        >
          {{ cancelBusy ? '取消中…' : phase === 'submitting' ? '取消提交（查找在途批次）' : '取消生成' }}
        </button>
        <button
          v-if="lastSubmitLost"
          type="button"
          class="inline-flex min-h-10 items-center rounded-xl border border-line px-3 text-sm text-content hover:bg-surface-hover"
          data-testid="creation-real-gen-retry-same"
          @click="retrySameIntent"
        >
          重试原请求（同请求号）
        </button>
        <button
          v-if="['failed', 'cancelled', 'refused', 'invalidated', 'unavailable'].includes(phase)"
          type="button"
          class="inline-flex min-h-10 items-center rounded-xl border border-line px-3 text-sm text-content hover:bg-surface-hover"
          data-testid="creation-real-gen-retry-new"
          @click="restartWithNewIntent"
        >
          以新请求重新生成
        </button>
      </div>

      <p v-if="progressText" class="mt-1 text-xs text-content-muted" data-testid="creation-real-gen-progress">{{ progressText }}</p>
      <p v-if="infoMessage" class="mt-2 rounded-xl bg-info-soft px-3 py-2 text-xs text-primary-700" data-testid="creation-real-gen-info">{{ infoMessage }}</p>
      <p
        v-if="errorMessage && phase !== 'succeeded'"
        class="mt-2 rounded-xl border border-danger/30 bg-danger-soft px-3 py-2 text-xs text-danger-content"
        role="alert"
        data-testid="creation-real-gen-error"
      >{{ errorMessage }}</p>
      <p
        v-if="phase === 'unavailable'"
        class="mt-2 rounded-xl border border-warning/30 bg-warning-soft px-3 py-2 text-xs text-warning-content"
        data-testid="creation-real-gen-unavailable"
      >
        服务端返回 503 model_unavailable：生成能力未开放，本次不会产生草稿版本；可继续使用手动创作。
      </p>

      <!-- B2b-02：validation_errors 安全渲染（白名单枚举+受控位置；未知内容只提示不回显） -->
      <div
        v-if="safeValidation.codes.length || safeValidation.unsafeCount"
        class="mt-2 rounded-xl border border-warning/40 bg-warning-soft px-3 py-2 text-xs text-warning-content"
        data-testid="creation-real-gen-validation"
      >
        <p class="font-semibold">服务端输出校验未通过（仅展示固定错误码与位置，不含正文或提供方原始信息）：</p>
        <ul v-if="safeValidation.codes.length" class="mt-1 flex flex-wrap gap-1">
          <li
            v-for="code in safeValidation.codes"
            :key="code"
            class="inline-flex items-center rounded-full bg-surface px-2 py-0.5"
            data-testid="creation-real-gen-validation-code"
          >
            {{ validationErrorLabel(code) }}
            <details class="ml-1 inline-flex">
              <summary class="cursor-pointer select-none text-[10px] text-content-muted underline">技术码</summary>
              <code class="ml-1 text-[10px] opacity-70">{{ code }}</code>
            </details>
          </li>
        </ul>
        <p
          v-if="safeValidation.unsafeCount"
          class="mt-1"
          data-testid="creation-real-gen-validation-unsafe"
        >
          另有 {{ safeValidation.unsafeCount }} 条错误信息不在允许的安全枚举内，已隐藏原始内容并按通用校验失败处理。
        </p>
      </div>

      <!-- 批次技术信息（折叠） -->
      <details
        v-if="batch"
        :open="batchTechOpen"
        class="mt-2 text-[11px] text-content-muted"
        data-testid="creation-real-gen-tech"
      >
        <summary class="cursor-pointer select-none" @click.prevent="batchTechOpen = !batchTechOpen">批次技术信息（batch_id / 错误码 / 用量）</summary>
        <pre class="mt-1 max-h-32 overflow-auto whitespace-pre-wrap break-all">{{ JSON.stringify({
          id: batch.id,
          status: batch.status,
          alias: batch.status_alias,
          error_code: batch.error_code,
          retry_after_seconds: batch.retry_after_seconds,
          token_usage: batch.token_usage,
          progress: batch.progress,
          client_request_id: batch.client_request_id
        }, null, 2) }}</pre>
      </details>

      <!-- R15：生成后提纲被修改/保存/确认，旧批次结果过期，不得冒充当前提纲采纳 -->
      <div
        v-if="phase === 'succeeded' && outlineStale"
        class="mt-3 rounded-xl border border-warning/40 bg-warning-soft px-3 py-3 text-xs text-warning-content"
        data-testid="creation-real-gen-outline-stale"
      >
        提纲在本次生成后发生了变化（未保存修改、保存或重新确认）。该批次结果对应旧提纲，已隐藏采纳入口；请重新保存并确认最新提纲后再生成，避免把旧结果写入新提纲底稿。
      </div>

      <!-- 双版本对照：仅共同成功且可读、且提纲未过期时展示采纳区 -->
      <div
        v-if="phase === 'succeeded' && !outlineStale"
        class="mt-3 min-w-0"
        data-testid="creation-real-gen-compare"
        data-responsive-layout="single-column-stack"
      >
        <div
          v-if="!adoptable"
          class="rounded-xl border border-warning/40 bg-warning-soft px-3 py-3 text-xs text-warning-content"
          data-testid="creation-real-gen-no-adopt"
        >
          当前批次未同时产出两个通过校验的草稿版本（可能为 partial / 单版本失败 / 校验未通过），不能作为成稿采纳；请查看批次原因后重试，或继续手动编辑。
        </div>

        <template v-else>
          <div
            class="grid grid-cols-2 gap-2 sm:flex sm:flex-wrap"
            role="tablist"
            aria-label="生成版本对照"
            data-responsive-layout="stack-on-mobile"
          >
            <button
              v-for="variant in VARIANTS"
              :key="variant.key"
              type="button"
              role="tab"
              :id="`creation-real-gen-tab-${variant.key}`"
              :aria-selected="activeVariant === variant.key"
              :aria-controls="`creation-real-gen-version-panel-${variant.key}`"
              class="min-h-10 w-full rounded-xl border px-3 text-sm sm:w-auto"
              :class="activeVariant === variant.key ? 'border-primary-500 bg-primary-500 text-white' : 'border-line text-content hover:bg-surface-hover'"
              :data-testid="`creation-real-gen-tab-${variant.key}`"
              @click="activeVariant = variant.key"
            >
              {{ variant.label }}
            </button>
          </div>

          <div class="mt-2 grid grid-cols-1 gap-2 sm:flex sm:flex-wrap sm:items-center">
            <button
              type="button"
              class="inline-flex min-h-10 w-full items-center justify-center rounded-xl bg-primary-500 px-3 text-sm font-semibold text-white hover:bg-primary-600 disabled:opacity-40 sm:w-auto"
              data-testid="creation-real-gen-adopt-selected"
              :disabled="pickedCount === 0"
              @click="adoptSelected"
            >
              采纳勾选段落（{{ pickedCount }}）到编辑底稿
            </button>
            <button
              type="button"
              class="inline-flex min-h-10 w-full items-center justify-center rounded-xl border border-line px-3 text-sm text-content hover:bg-surface-hover sm:w-auto"
              data-testid="creation-real-gen-adopt-whole"
              @click="adoptWholeVersion"
            >
              整版作为底稿编辑
            </button>
            <span class="min-w-0 text-[11px] leading-5 text-content-muted">未勾选的段落不会写入；采纳后仍需在编辑步骤保存为新版本（带乐观锁与父版本）。</span>
          </div>

          <div class="mt-3 flex min-w-0 flex-wrap items-center gap-2">
            <h4 class="min-w-0 text-sm font-semibold text-content-strong" data-testid="creation-real-gen-active-version-title">
              {{ activeVariant === 'literary_prose' ? '文艺散文实际版本' : '原创原声实际版本' }}
            </h4>
            <span class="rounded-full bg-success-soft px-2 py-0.5 text-[11px] text-success-content">状态：{{ statusLabel }}</span>
            <details
              :open="versionTechOpen"
              class="ml-auto min-w-0 max-w-full text-[11px] text-content-muted"
              data-testid="creation-real-gen-version-tech"
            >
              <summary class="cursor-pointer select-none" @click.prevent="versionTechOpen = !versionTechOpen">版本技术详情（版本 ID / 父版本 / 哈希）</summary>
              <pre class="mt-1 max-h-32 overflow-auto whitespace-pre-wrap break-all rounded-lg bg-surface-muted p-2">{{ JSON.stringify({
                variant: activeVersion?.variant ?? activeVariant,
                version_id: activeVersion?.id ?? null,
                version_no: activeVersion?.version ?? null,
                parent_version_id: activeVersion?.parent_version_id ?? null,
                content_sha256: activeVersion?.content_sha256 ?? null,
                generation_batch_id: activeVersion?.generation_batch_id ?? batch?.id ?? null
              }, null, 2) }}</pre>
            </details>
          </div>

          <div
            :id="`creation-real-gen-version-panel-${activeVariant}`"
            role="tabpanel"
            :aria-labelledby="`creation-real-gen-tab-${activeVariant}`"
            class="mt-3 grid min-w-0 gap-3"
            data-testid="creation-real-gen-version-list"
            data-responsive-layout="single-column-stack"
          >
            <article
              v-for="(paragraph, index) in activeParagraphs"
              :key="paraKey(index)"
              class="min-w-0 rounded-xl border border-line bg-paper p-3"
              :data-testid="`creation-real-gen-paragraph-${index}`"
            >
              <div class="flex flex-wrap items-center gap-2">
                <label class="flex items-center gap-1 text-xs text-content-secondary">
                  <input
                    type="checkbox"
                    :checked="isPicked(index)"
                    :data-testid="`creation-real-gen-pick-${index}`"
                    @change="togglePick(index)"
                  />
                  采纳此段
                </label>
                <span
                  class="rounded-full bg-surface-subtle px-2 py-0.5 text-[11px] text-content-secondary"
                  :data-testid="`creation-real-gen-role-chip-${index}`"
                >
                  {{ paragraphRoleLabel(paragraph.role) }}
                </span>
                <span
                  v-if="paragraph.provenance"
                  class="rounded-full bg-surface-subtle px-2 py-0.5 text-[11px] text-content-secondary"
                  :data-testid="`creation-real-gen-provenance-chip-${index}`"
                >
                  {{ provenanceLabel(paragraph.provenance) }}
                </span>
                <span
                  v-for="issue in issueLabels(paragraph)"
                  :key="issue"
                  class="rounded-full bg-warning-soft px-2 py-0.5 text-[11px] text-warning-content"
                  data-testid="creation-real-gen-issue"
                >{{ issue }}</span>
              </div>
              <p class="mt-2 min-w-0 whitespace-pre-wrap break-words text-sm leading-6 text-content [overflow-wrap:anywhere]">{{ paragraph.text }}</p>

              <!-- 事实差异 / 缺失要点 -->
              <p
                v-if="activeVersion?.missing_points?.length"
                class="mt-2 rounded-lg bg-warning-soft px-2 py-1 text-xs text-warning-content"
                data-testid="creation-real-gen-missing"
              >
                缺失要点：{{ activeVersion.missing_points.join('；') }}
              </p>
              <p
                v-if="activeVersion?.warnings?.length"
                class="mt-1 text-[11px] text-content-muted"
                data-testid="creation-real-gen-warnings"
              >
                生成提示：{{ activeVersion.warnings.join('；') }}
              </p>

              <!-- 出处引用（服务端返回 quote，只读） -->
              <div v-if="citationsOf(paragraph).length" class="mt-2 grid gap-1">
                <div
                  v-for="(citation, cIndex) in citationsOf(paragraph)"
                  :key="`${citation.note_id || 'src'}-${cIndex}`"
                  class="rounded-lg border border-line bg-surface-muted px-2 py-1 text-[11px] text-content-secondary"
                  :data-testid="`creation-real-gen-citation-${index}-${cIndex}`"
                >
                  <div class="flex flex-wrap items-center gap-2">
                    <span>来源：{{ citation.note_title || citation.note_id || '未知笔记' }}</span>
                    <span v-if="citation.note_version != null">v{{ citation.note_version }}</span>
                    <span v-if="citation.char_start != null && citation.char_end != null">
                      字符 {{ citation.char_start }}–{{ citation.char_end }}
                    </span>
                    <span
                      v-if="lineageNeedsReview(citation)"
                      class="rounded-full bg-warning-soft px-2 py-0.5 text-warning-content"
                      data-testid="creation-real-gen-lineage-review"
                    >待核对</span>
                  </div>
                  <blockquote v-if="citation.quote" class="mt-1 border-l-2 border-line pl-2 italic text-content-muted">
                    {{ citation.quote }}
                  </blockquote>
                </div>
              </div>

              <!-- P3C：段落原始技术字段默认折叠，普通视图只显示中文标签 -->
              <details
                class="mt-2 text-[11px] text-content-muted"
                :data-testid="`creation-real-gen-paragraph-tech-${index}`"
              >
                <summary class="cursor-pointer select-none rounded-lg border border-line bg-surface px-2 py-0.5 text-content-secondary hover:bg-surface-hover">段落技术详情（角色 / 来源 / 核对状态）</summary>
                <div class="mt-1 grid gap-0.5 break-all rounded-lg bg-surface-muted p-2 leading-5">
                  <p>role：<code>{{ paragraph.role || 'paragraph' }}</code></p>
                  <p v-if="paragraph.provenance">provenance：<code>{{ paragraph.provenance }}</code></p>
                  <p v-if="paragraph.review?.status">review.status：<code>{{ paragraph.review.status }}</code></p>
                  <p v-if="paragraph.paragraph_id">paragraph_id：<code>{{ paragraph.paragraph_id }}</code></p>
                </div>
              </details>
            </article>
          </div>
        </template>
      </div>
    </template>
  </div>
</template>
