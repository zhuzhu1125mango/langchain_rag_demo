import { computed, toValue, type MaybeRefOrGetter } from 'vue'
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'
import { api } from '@/utils/axios'
import { authScope, captureAuthScope, ensureAuthScope } from '@/utils/authScope'

/** P2 模型服务管理 API（仅管理员）。Key 只写不读，前端不持久化 Provider Key。 */

export interface AdminProvider {
  id: string
  name: string
  provider_type: string
  base_url?: string | null
  api_key_env?: string | null
  api_key_required: boolean
  has_api_key: boolean
  api_key_hint?: string
  headers: Record<string, string>
  timeout_s: number
  external: boolean
  enabled: boolean
}

export interface AdminModel {
  id: string
  provider_id: string
  model_name: string
  display_name: string
  capabilities: string[]
  context_window: number
  max_output_tokens: number
  embedding_dimension: number
  temperature?: number | null
  input_cost_per_1k?: number | null
  output_cost_per_1k?: number | null
  price_currency?: string
  enabled: boolean
  /** 是否允许终端用户在选择器里选它（管理员开启后才出现在 /api/models/available） */
  user_selectable: boolean
  /**
   * 思考能否用协议关掉：auto（按协议推断）/ switchable / always_on。
   * 「会思考」由 capabilities 里的 reasoning 表示，两者是不同的事实。
   */
  reasoning_control: string
}

export interface AdminRoute {
  task: string
  primary_model_id: string
  primary_model_name?: string
  fallback_model_ids: string[]
  fallback_model_names?: string[]
  reasoning: string
  temperature?: number | null
  max_output_tokens?: number | null
  timeout_s?: number | null
  allow_external_fallback: boolean
}

export interface AdminSnapshot {
  providers: AdminProvider[]
  models: AdminModel[]
  routes: AdminRoute[]
}

export interface ProviderPayload {
  name?: string
  provider_type?: string
  base_url?: string
  api_key?: string
  api_key_env?: string
  api_key_required?: boolean
  headers?: Record<string, string>
  timeout_s?: number
  external?: boolean
  enabled?: boolean
}

export interface ModelPayload {
  provider_id?: string
  model_name?: string
  display_name?: string
  capabilities?: string[]
  context_window?: number
  max_output_tokens?: number
  embedding_dimension?: number
  temperature?: number | null
  input_cost_per_1k?: number | null
  output_cost_per_1k?: number | null
  price_currency?: string
  enabled?: boolean
  user_selectable?: boolean
  reasoning_control?: string
}

export interface RoutePayload {
  task: string
  primary_model_id: string
  fallback_model_ids: string[]
  reasoning: string
  temperature?: number | null
  max_output_tokens?: number | null
  timeout_s?: number | null
  allow_external_fallback: boolean
}

export interface ConnectionTestResult {
  ok: boolean
  models: string[]
  status_code?: number
  error?: string
}

/** 单个 Provider 的模型发现结果：远端模型清单 vs 已注册部署的差异。 */
export interface ProviderDiscovery {
  provider_id: string
  provider_name: string
  provider_type: string
  ok: boolean
  models: string[]
  unregistered: string[]
  error?: string | null
}

/** 未注册模型（发现结果展示用，带 Provider 名称便于分组）。 */
export interface DiscoveredModel {
  provider_id: string
  provider_name: string
  model_name: string
}

/** 确认注册时提交的最小标识。 */
export interface DiscoveredModelRef {
  provider_id: string
  model_name: string
}

export interface DiscoveryReport {
  providers: ProviderDiscovery[]
  unregistered: DiscoveredModel[]
}

export interface RegisterDiscoveredResult {
  created: AdminModel[]
  created_count: number
  skipped: string[]
}

export interface ModelUsageRow {
  provider_id: string
  model_id: string
  model_name: string
  task: string
  currency: string
  calls: number
  errors: number
  input_tokens: number
  output_tokens: number
  avg_latency_ms: number
  priced_calls: number
  unpriced_calls: number
  estimated_cost: number
  last_error?: string
}

export interface ProviderHealthRow {
  provider_id: string
  state: string
  consecutive_failures: number
  total_calls: number
  total_failures: number
  total_skipped: number
  opened_at?: number | null
  last_failure_at?: number | null
  last_error?: string
}

export interface ModelUsageResponse {
  usage: ModelUsageRow[]
  health: ProviderHealthRow[]
  days: number
}

export interface IndexProfileInfo {
  profile_id: string
  provider_id?: string
  model_id?: string
  model_name: string
  display_name?: string
  dimension: number
}

export interface IndexStatus {
  collection: string
  indexed: IndexProfileInfo | null
  target: IndexProfileInfo
  in_sync: boolean
  needs_rebuild: boolean
  can_rollback: boolean
  status: string
  chunk_count: number
  backup_collection?: string | null
  last_error?: string
}

const ADMIN_KEY_STORAGE = 'rag_admin_key'

export function getAdminKey(): string {
  return sessionStorage.getItem(ADMIN_KEY_STORAGE) || ''
}

export function setAdminKey(value: string): void {
  if (value) sessionStorage.setItem(ADMIN_KEY_STORAGE, value)
  else sessionStorage.removeItem(ADMIN_KEY_STORAGE)
}

function adminHeaders(): Record<string, string> {
  const key = getAdminKey()
  return key ? { 'X-Admin-Key': key } : {}
}

const snapshotKey = computed(() => ['admin_model_snapshot', authScope.value] as const)
const indexStatusKey = computed(() => ['admin_model_index_status', authScope.value] as const)

export function useAdminModelSnapshot() {
  return useQuery({
    queryKey: snapshotKey,
    queryFn: async ({ signal }): Promise<AdminSnapshot> => {
      const snapshot = captureAuthScope()
      const res = await api.get<AdminSnapshot>('/admin/models/snapshot', {
        headers: adminHeaders(),
        signal
      })
      ensureAuthScope(snapshot)
      return res
    },
    enabled: computed(() => authScope.value !== null),
    staleTime: 10_000,
    retry: false
  })
}

function useInvalidate() {
  const queryClient = useQueryClient()
  return () => queryClient.invalidateQueries({ queryKey: ['admin_model_snapshot'] })
}

/** Embedding 索引画像：当前索引 vs 待应用配置、重建中状态。 */
export function useIndexStatus() {
  return useQuery({
    queryKey: indexStatusKey,
    queryFn: async ({ signal }): Promise<IndexStatus> => {
      const snapshot = captureAuthScope()
      const res = await api.get<IndexStatus>('/admin/models/index/status', {
        headers: adminHeaders(),
        signal
      })
      ensureAuthScope(snapshot)
      return res
    },
    enabled: computed(() => authScope.value !== null),
    staleTime: 5_000,
    retry: false,
    refetchInterval: query => (query.state.data?.status === 'rebuilding' ? 5_000 : false)
  })
}

function useIndexInvalidate() {
  const queryClient = useQueryClient()
  return () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: ['admin_model_index_status'] }),
      queryClient.invalidateQueries({ queryKey: ['admin_model_snapshot'] })
    ])
}

export function useRebuildIndex() {
  const invalidate = useIndexInvalidate()
  return useMutation({
    mutationFn: async (force: boolean) =>
      api.post('/admin/models/index/rebuild', {}, { params: { force }, headers: adminHeaders() }),
    onSuccess: invalidate
  })
}

export function useRollbackIndex() {
  const invalidate = useIndexInvalidate()
  return useMutation({
    mutationFn: async () =>
      api.post<IndexStatus>('/admin/models/index/rollback', {}, { headers: adminHeaders() }),
    onSuccess: invalidate
  })
}

/** 模型用量与成本（持久化最近 N 天 + 当前进程未落库增量）。 */
export function useModelUsage(days: MaybeRefOrGetter<number> = 7) {
  return useQuery({
    queryKey: computed(() => ['admin_model_usage', authScope.value, toValue(days)]),
    queryFn: async ({ signal }): Promise<ModelUsageResponse> => {
      const snapshot = captureAuthScope()
      const res = await api.get<ModelUsageResponse>('/admin/models/usage', {
        params: { days: toValue(days) },
        headers: adminHeaders(),
        signal
      })
      ensureAuthScope(snapshot)
      return res
    },
    enabled: computed(() => authScope.value !== null),
    staleTime: 15_000,
    retry: false
  })
}

export function useCreateProvider() {
  const invalidate = useInvalidate()
  return useMutation({
    mutationFn: async (payload: ProviderPayload) =>
      api.post<AdminProvider>('/admin/models/providers', payload, { headers: adminHeaders() }),
    onSuccess: invalidate
  })
}

export function useUpdateProvider() {
  const invalidate = useInvalidate()
  return useMutation({
    mutationFn: async ({ id, payload }: { id: string; payload: ProviderPayload }) =>
      api.patch<AdminProvider>(`/admin/models/providers/${id}`, payload, { headers: adminHeaders() }),
    onSuccess: invalidate
  })
}

export function useDeleteProvider() {
  const invalidate = useInvalidate()
  return useMutation({
    mutationFn: async (id: string) => api.delete(`/admin/models/providers/${id}`, { headers: adminHeaders() }),
    onSuccess: invalidate
  })
}

export function useTestProvider() {
  return useMutation({
    mutationFn: async (payload: ProviderPayload): Promise<ConnectionTestResult> =>
      api.post<ConnectionTestResult>('/admin/models/providers/test', payload, { headers: adminHeaders() })
  })
}

export function useTestSavedProvider() {
  return useMutation({
    mutationFn: async (id: string): Promise<ConnectionTestResult> =>
      api.post<ConnectionTestResult>(`/admin/models/providers/${id}/test`, {}, { headers: adminHeaders() })
  })
}

/** 对全部已启用 Provider 做模型发现（只读），返回未注册模型差异。 */
export async function fetchModelDiscoveries(): Promise<DiscoveryReport> {
  return api.get<DiscoveryReport>('/admin/models/discoveries', { headers: adminHeaders() })
}

/** 把管理员确认过的未注册模型批量落库（幂等，已存在的跳过）。 */
export function useRegisterDiscoveredModels() {
  const invalidate = useInvalidate()
  return useMutation({
    mutationFn: async (models: DiscoveredModelRef[]): Promise<RegisterDiscoveredResult> =>
      api.post<RegisterDiscoveredResult>(
        '/admin/models/discoveries/register',
        { models },
        { headers: adminHeaders() }
      ),
    onSuccess: invalidate
  })
}

export function useCreateModel() {
  const invalidate = useInvalidate()
  return useMutation({
    mutationFn: async (payload: ModelPayload) =>
      api.post<AdminModel>('/admin/models/deployments', payload, { headers: adminHeaders() }),
    onSuccess: invalidate
  })
}

export function useUpdateModel() {
  const invalidate = useInvalidate()
  return useMutation({
    mutationFn: async ({ id, payload }: { id: string; payload: ModelPayload }) =>
      api.patch<AdminModel>(`/admin/models/deployments/${id}`, payload, { headers: adminHeaders() }),
    onSuccess: invalidate
  })
}

export function useDeleteModel() {
  const invalidate = useInvalidate()
  return useMutation({
    mutationFn: async (id: string) => api.delete(`/admin/models/deployments/${id}`, { headers: adminHeaders() }),
    onSuccess: invalidate
  })
}

export function useSaveRoutes() {
  const invalidate = useInvalidate()
  return useMutation({
    mutationFn: async (routes: RoutePayload[]) =>
      api.put<AdminSnapshot>('/admin/models/routes', routes, { headers: adminHeaders() }),
    onSuccess: invalidate
  })
}

export function useApplyRegistry() {
  const invalidate = useInvalidate()
  return useMutation({
    mutationFn: async () =>
      api.post<{ source: string; providers: number; models: number; routes: number }>(
        '/admin/models/apply',
        {},
        { headers: adminHeaders() }
      ),
    onSuccess: invalidate
  })
}
