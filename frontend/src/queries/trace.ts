import { computed, toValue, type MaybeRefOrGetter } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api } from '@/utils/axios'
import { authScope, captureAuthScope, ensureAuthScope } from '@/utils/authScope'

/**
 * 链路追踪 API Query 封装（P1-2 全链路 Trace 可视化）。
 *
 * 基于后端 /traces 接口查询当前用户的单次问答链路记录，
 * 支持按会话/时间范围过滤与分页，详情含分阶段耗时与 token 用量。
 */

/** kb_retrieval 等阶段的细分耗时明细（已知键来自 search_hybrid 五步计时）。 */
export interface TraceStageDetail {
  embed_ms?: number
  dense_ms?: number
  sparse_ms?: number
  rrf_ms?: number
  rerank_ms?: number
  rerank_pairs?: number
  rerank_skipped?: boolean
  [key: string]: number | string | boolean | undefined
}

/** 分阶段耗时明细条目。 */
export interface TraceStage {
  /** 阶段标识，如 intent_route / kb_retrieval / generate。 */
  name: string
  /** 状态：done / error。 */
  status: string
  /** 耗时（毫秒）。 */
  latency_ms: number
  /** 阶段附加信息（可选）。 */
  detail?: TraceStageDetail
}

/** 意图决策摘要（后端 DecisionResult 序列化，未知键经索引签名透传）。 */
export interface TraceIntentDecision {
  primary_mode?: string
  should_use_kb?: boolean
  rule_hit?: boolean
  reasoning?: string
  suggested_tools?: string[]
  [key: string]: unknown
}

/** 工具调用记录（tool_name / name 两种历史形态并存）。 */
export interface TraceToolCall {
  tool_name?: string
  name?: string
  output?: string
  success?: boolean
  duration_ms?: number
  error?: string
  [key: string]: unknown
}

/** 检索召回片段（dense/sparse/RRF/rerank 多通道分数并存）。 */
export interface TraceRetrievedChunk {
  content?: string
  page_content?: string
  document_id?: string
  kb_id?: string
  source?: string
  chunk_index?: number
  heading_path?: string
  score?: number
  dense_score?: number
  sparse_score?: number
  rrf_score?: number
  rerank_score?: number
  [key: string]: unknown
}

/** token 用量（estimated=true 时为字符估算值）。 */
export interface TraceTokenUsage {
  prompt_tokens?: number | null
  completion_tokens?: number | null
  estimated?: boolean
}

/** 请求级检索证据候选（M3-01 v1/v2；只含身份、分数与去向，不含正文）。 */
export interface TraceRetrievalCandidate {
  candidate_id?: string | null
  document_id?: string | null
  chunk_index?: number | string | null
  vector_id?: string | null
  rank?: number | null
  score_type?: string | null
  score?: number | null
  dense_score?: number | null
  sparse_score?: number | null
  rrf_score?: number | null
  rerank_score?: number | null
  score_source?: string | null
  disposition?: string | null
  reason?: string | null
  heading_path?: string | null
  structure_kind?: string | null
  content_chars?: number | null
  content_sha256_prefix?: string | null
  [key: string]: unknown
}

/** 请求级检索证据阶段（v2 带 retrieval_id；同阶段名可因 stage_key 出现多次）。 */
export interface TraceRetrievalStage {
  retrieval_id?: string | null
  name?: string | null
  stage_key?: string | null
  order?: number | null
  status?: string | null
  latency_ms?: number | null
  reason?: string | null
  candidate_count?: number | null
  returned_count?: number | null
  omitted_count?: number | null
  truncated?: boolean | null
  truncated_reason?: string | null
  candidates?: TraceRetrievalCandidate[] | null
  detail?: Record<string, unknown> | null
  [key: string]: unknown
}

/** 检索进入上下文的摘要。 */
export interface TraceRetrievalContext {
  status?: string | null
  count?: number | null
  candidate_keys?: string[] | null
  reason?: string | null
  [key: string]: unknown
}

/** 检索调用的知识库范围。 */
export interface TraceRetrievalScope {
  kb_ids?: string[] | null
  kb_count?: number | null
  owner_scoped?: boolean | null
  [key: string]: unknown
}

/** 请求级检索证据的调用身份（v2 retrievals[]；v1 无此数组）。 */
export interface TraceRetrievalCall {
  retrieval_id?: string | null
  path?: string | null
  call_id?: string | null
  round?: number | null
  tool_name?: string | null
  query_preview?: string | null
  kb_scope?: TraceRetrievalScope | null
  permission_check?: string | null
  status?: string | null
  reason?: string | null
  error_type?: string | null
  latency_ms?: number | null
  stage_count?: number | null
  context?: TraceRetrievalContext | null
  detail?: Record<string, unknown> | null
  [key: string]: unknown
}

/** 回答引用摘要（不保存回答正文副本）。 */
export interface TraceRetrievalAnswerRef {
  field?: string | null
  chars?: number | null
  sha256_prefix?: string | null
  completed?: boolean | null
  reason?: string | null
  [key: string]: unknown
}

/**
 * 请求级检索证据原始结构（后端 retrieval_evidence.py；schema v1/v2）。
 * 保留索引签名以容忍后端后续新增字段，前端只展示观测事实、不做归因。
 */
export interface TraceRetrievalEvidence {
  schema_version?: number | string | null
  trace_id?: string | null
  config?: Record<string, unknown> | null
  retrievals?: TraceRetrievalCall[] | null
  stages?: TraceRetrievalStage[] | null
  context?: TraceRetrievalContext | null
  answer_ref?: TraceRetrievalAnswerRef | null
  evidence_bytes?: number | null
  trimmed?: boolean | null
  [key: string]: unknown
}

/** 列表摘要条目（不含大体积 JSON）。 */
export interface TraceSummary {
  id: string
  session_id?: string | null
  question: string
  primary_mode?: string | null
  fallback_triggered: boolean
  total_latency_ms?: number | null
  stage_count: number
  /** 列表接口标记该记录是否带请求级检索证据（旧记录可能缺省）。 */
  has_retrieval_evidence?: boolean
  token_usage?: TraceTokenUsage | null
  created_at?: string | null
}

/** 链路详情（含分阶段耗时与中间产物）。 */
export interface TraceDetail extends TraceSummary {
  user_id?: string | null
  resolved_question?: string | null
  intent_decision?: TraceIntentDecision | null
  tool_calls?: TraceToolCall[] | null
  search_results?: TraceRetrievedChunk[] | null
  kb_results?: TraceRetrievedChunk[] | null
  stages?: TraceStage[] | null
  retrieval_evidence?: TraceRetrievalEvidence | null
  fallback_reason?: string | null
  output_pollution_detected?: boolean
  final_answer?: string | null
}

export interface TraceListParams {
  session_id?: string
  start?: string
  end?: string
  limit?: number
  offset?: number
}

export interface TraceListResponse {
  total: number
  items: TraceSummary[]
}

/** 阶段标识 → 中文展示名。 */
export const STAGE_LABELS: Record<string, string> = {
  context_enhance: '上下文增强',
  datetime_tool: '时间工具',
  intent_route: '意图路由',
  tool_first: '工具调用',
  kb_decision: '知识库决策',
  agent_mode: 'Agent 模式',
  web_search: '联网搜索',
  kb_retrieval: '知识库检索',
  generate: '生成回答',
  project_evidence_select: '项目证据选择',
  project_qa_generate: '项目追问生成',
  project_citation_validate: '项目引用校验'
}

/** 查询链路追踪列表（分页 + 过滤；AUTH-01：按账号作用域隔离缓存）。 */
export function useTraces(params: MaybeRefOrGetter<TraceListParams>) {
  return useQuery({
    // W6 #33：params 可能是 getter/对象引用，用 toValue 求值后进 key，保证缓存键为纯数据
    queryKey: computed(() => ['traces', authScope.value, toValue(params)]),
    queryFn: async ({ signal }): Promise<TraceListResponse> => {
      const snapshot = captureAuthScope()
      const res = await api.get<TraceListResponse>('/traces/', {
        params: toValue(params),
        signal
      })
      ensureAuthScope(snapshot)
      return res
    },
    enabled: computed(() => authScope.value !== null),
    // 仅在同一账号作用域内保留上一页数据；禁止跨身份复用旧账号列表
    placeholderData: (prev, prevQuery) =>
      prevQuery?.queryKey?.[1] === authScope.value ? prev : undefined
  })
}

/** 查询单条链路详情（404/403 等确定性失败不自动重试，由页面提供显式重试）。 */
export function useTraceDetail(id: MaybeRefOrGetter<string | null>) {
  const enabled = computed(() => !!toValue(id) && authScope.value !== null)
  return useQuery({
    queryKey: computed(() => ['trace', authScope.value, toValue(id)]),
    queryFn: async (): Promise<TraceDetail> => {
      const snapshot = captureAuthScope()
      // 不把 TanStack 的 query-key 级 signal 传给详情请求：切换查看其他链路时旧请求可自然完成，
      // 由 ensureAuthScope/缓存键隔离丢弃迟到响应；登出/换号时 queryClient.cancelQueries + clear 生效。
      const res = await api.get<TraceDetail>(`/traces/${toValue(id)}`)
      ensureAuthScope(snapshot)
      return res
    },
    enabled,
    retry: false
  })
}
