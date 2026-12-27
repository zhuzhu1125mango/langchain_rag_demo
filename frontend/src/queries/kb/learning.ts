import { computed } from 'vue'
import { useQuery, useMutation, useQueryClient } from '@tanstack/vue-query'
import { api } from '@/utils/axios'
import { authScope, captureAuthScope, ensureAuthScope } from '@/utils/authScope'

export interface LearningStats {
  total_executions: number
  successful_learnings: number
  misclassification_count: number
  avg_confidence: number
}

export interface LearningConfig {
  enabled: boolean
  learning_interval_hours: number
  last_learning_time?: string
}

export interface MisclassificationCase {
  id: string
  question: string
  actual_decision: boolean
  correct_decision: boolean
  confidence: number
  created_at: string
}

/** 获取学习统计信息。 */

export function useLearningStats() {
  return useQuery({
    queryKey: computed(() => ['learning_stats', authScope.value]),
    queryFn: async ({ signal }): Promise<LearningStats> => {
      const snapshot = captureAuthScope()
      const data = await api.get<{ success: boolean; data: LearningStats }>('/learning/stats', { signal })
      ensureAuthScope(snapshot)
      return data.data
    },
    enabled: computed(() => authScope.value !== null),
    staleTime: 5 * 60 * 1000
  })
}

/** 获取学习功能配置。 */

export function useLearningConfig() {
  return useQuery({
    queryKey: computed(() => ['learning_config', authScope.value]),
    queryFn: async ({ signal }): Promise<LearningConfig> => {
      const snapshot = captureAuthScope()
      const data = await api.get<{ success: boolean; data: LearningConfig }>('/learning/config', { signal })
      ensureAuthScope(snapshot)
      return data.data
    },
    enabled: computed(() => authScope.value !== null),
    staleTime: 0,
    refetchOnWindowFocus: true
  })
}

/** 获取误判分析案例列表。 */

export function useMisclassificationAnalysis(limit: number = 50) {
  return useQuery({
    queryKey: computed(() => ['misclassification', authScope.value, limit]),
    queryFn: async ({ signal }): Promise<MisclassificationCase[]> => {
      const snapshot = captureAuthScope()
      const data = await api.get<{ success: boolean; data: MisclassificationCase[] }>(
        '/learning/misclassification',
        { params: { limit }, signal }
      )
      ensureAuthScope(snapshot)
      return data.data
    },
    enabled: computed(() => authScope.value !== null),
    staleTime: 10 * 60 * 1000
  })
}

/** 触发学习流程。 */

export function useTriggerLearning() {
  return useMutation({
    mutationFn: async (): Promise<unknown> => {
      const data = await api.post<{ success: boolean; data: unknown }>('/learning/trigger')
      return data.data
    }
  })
}

/** 更新学习功能配置。 */

export function useUpdateLearningConfig() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (data: Partial<{ enabled: boolean; learning_interval_hours: number }>) => {
      const res = await api.put('/learning/config', data)
      return res
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['learning_config'] })
    }
  })
}
