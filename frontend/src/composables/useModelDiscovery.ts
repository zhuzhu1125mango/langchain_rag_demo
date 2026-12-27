import { ref } from 'vue'
import {
  fetchModelDiscoveries,
  useRegisterDiscoveredModels,
  type DiscoveredModel,
  type ProviderDiscovery
} from '@/queries/adminModels'
import { handleMutationError, useToast } from '@/composables/useToast'

export interface DiscoveryItem extends DiscoveredModel {
  selected: boolean
}

/**
 * 「模型发现 → 确认注册」的共享状态。
 *
 * 状态放在模块级（单例）：App.vue 挂载唯一的确认弹窗，应用启动时静默检查一次；
 * 模型服务页的「发现模型」按钮调用同一个 check()，两处共用弹窗，不会出现两个弹窗。
 */
const visible = ref(false)
const checking = ref(false)
const registering = ref(false)
const providers = ref<ProviderDiscovery[]>([])
const items = ref<DiscoveryItem[]>([])
// AUTH-01：身份切换时递增，丢弃上一账号在途的发现结果
let discoveryGeneration = 0

/** AUTH-01：退出/换号时清空模型发现弹窗状态并作废在途请求。 */
export function resetModelDiscovery(): void {
  discoveryGeneration += 1
  visible.value = false
  checking.value = false
  registering.value = false
  providers.value = []
  items.value = []
}

export function useModelDiscovery() {
  const toast = useToast()
  const registerMutation = useRegisterDiscoveredModels()

  /**
   * 发现未注册模型；有则打开确认弹窗。
   * @param silent true = 启动时静默检查：无权限/网络失败直接忽略，不打扰用户
   */
  async function check(silent: boolean): Promise<void> {
    if (checking.value || registering.value) return
    const generation = discoveryGeneration
    checking.value = true
    try {
      const report = await fetchModelDiscoveries()
      if (generation !== discoveryGeneration) return
      providers.value = report.providers
      items.value = report.unregistered.map(model => ({ ...model, selected: true }))
      if (items.value.length) {
        visible.value = true
        return
      }
      if (!silent) {
        const failed = report.providers.filter(p => !p.ok)
        if (failed.length) {
          toast.warning(
            '未发现未注册模型',
            `以下 Provider 探测失败：${failed.map(p => p.provider_name).join('、')}`
          )
        } else {
          toast.success('模型已是最新', '所有已启用 Provider 上的模型都已注册')
        }
      }
    } catch (err) {
      if (generation !== discoveryGeneration) return
      // 启动时的静默检查：未登录 / 无管理员权限 / 后端未就绪都直接忽略
      if (silent) return
      const status = (err as { response?: { status?: number } })?.response?.status
      if (status === 403) {
        toast.error('需要管理员权限', '请登录管理员账号，或在模型服务页输入 ADMIN_KEY')
      } else {
        handleMutationError(err, '模型发现失败')
      }
    } finally {
      if (generation === discoveryGeneration) checking.value = false
    }
  }

  /** 把勾选的模型注册到 DB（幂等，已存在的跳过）。 */
  async function confirmRegister(): Promise<void> {
    const chosen = items.value.filter(item => item.selected)
    if (!chosen.length || registering.value) return
    registering.value = true
    try {
      const result = await registerMutation.mutateAsync(
        chosen.map(({ provider_id, model_name }) => ({ provider_id, model_name }))
      )
      visible.value = false
      const skipped = result.skipped.length ? `，跳过已注册 ${result.skipped.length} 个` : ''
      toast.success('模型已注册', `新增 ${result.created_count} 个模型${skipped}，可在任务路由中选用`)
    } catch (err) {
      handleMutationError(err, '注册模型失败')
    } finally {
      registering.value = false
    }
  }

  return { visible, checking, registering, providers, items, check, confirmRegister }
}
