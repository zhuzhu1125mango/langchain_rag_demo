/**
 * P3c-B 文风卡静态镜像与 P3b 后端数据的深度对等测试。
 *
 * 前端不新增运行时接口，而是提交后端 JSON 的只读 TS 镜像；本测试直接读取
 * backend/src/services/personal_style_cards_data/style-card-*.json，
 * 守护 ID / 版本 / 中文文案 / 参数默认值 / 安全映射不发生漂移。
 */
import { existsSync, readdirSync, readFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import { BUILTIN_STYLE_CARDS, STYLE_CARDS_MIRROR_META } from '../styleCardsData'

function findBackendDataDir(): string {
  let dir = dirname(fileURLToPath(import.meta.url))
  for (let i = 0; i < 10; i += 1) {
    const candidate = join(
      dir,
      'backend',
      'src',
      'services',
      'personal_style_cards_data'
    )
    if (existsSync(candidate)) return candidate
    const parent = dirname(dir)
    if (parent === dir) break
    dir = parent
  }
  throw new Error('未找到 backend/src/services/personal_style_cards_data（请在完整仓库检出中运行）')
}

const DATA_DIR = findBackendDataDir()

function readBackendCards(): Array<Record<string, unknown>> {
  const files = readdirSync(DATA_DIR)
    .filter((name) => /^style-card-.+\.json$/.test(name))
    .sort()
  return files.map((name) => JSON.parse(readFileSync(join(DATA_DIR, name), 'utf8')) as Record<string, unknown>)
}

describe('P3c-B 文风卡镜像与 P3b 后端 JSON 对等', () => {
  it('镜像恰好包含四张内置卡，ID/版本/状态与后端一致', () => {
    const backendCards = readBackendCards()
    expect(backendCards).toHaveLength(4)
    expect(BUILTIN_STYLE_CARDS).toHaveLength(4)

    const backendById = new Map(backendCards.map((card) => [card.style_card_id as string, card]))
    for (const mirror of BUILTIN_STYLE_CARDS) {
      const backend = backendById.get(mirror.style_card_id)
      expect(backend, `后端缺少卡片 ${mirror.style_card_id}`).toBeDefined()
      expect(mirror.version).toBe(backend?.version)
      expect(mirror.status).toBe(backend?.status)
      expect(mirror.display_name).toBe(backend?.display_name)
      expect(mirror.schema_version).toBe(backend?.schema_version)
    }
    expect(BUILTIN_STYLE_CARDS.map((card) => card.style_card_id).sort()).toEqual(
      ['concise_field_notes', 'literary_prose', 'original_voice', 'reflective_essay'].sort()
    )
  })

  it('每张卡的完整定义（含参数默认值、场景、安全边界、审计字段）深度等于后端 JSON', () => {
    const backendById = new Map(readBackendCards().map((card) => [card.style_card_id as string, card]))
    for (const mirror of BUILTIN_STYLE_CARDS) {
      const backend = backendById.get(mirror.style_card_id)
      // toEqual 对对象键顺序不敏感；镜像必须是后端 JSON 的完整副本（无字段裁剪）。
      expect(mirror).toEqual(backend)
    }
  })

  it('四张卡的参数默认值均不含治理字段，且 output_mapping 明确不影响来源/引用/事实校验', () => {
    const protectedKeys = [
      'citations',
      'provenance',
      'review.status',
      'snapshot_id',
      'quote',
      'quote_hash',
      'status',
      'user_stated'
    ]
    for (const card of BUILTIN_STYLE_CARDS) {
      const defaults = card.parameter_profile.defaults
      for (const key of Object.keys(defaults)) {
        expect(protectedKeys).not.toContain(key)
      }
      expect(card.output_mapping.affects_provenance).toBe(false)
      expect(card.output_mapping.affects_citations).toBe(false)
      expect(card.output_mapping.affects_fact_validation).toBe(false)
      expect(card.output_mapping.audit_fields).toEqual(
        expect.arrayContaining([
          'style_card_id',
          'style_card_version',
          'style_params_digest',
          'prompt_profile_version'
        ])
      )
    }
  })

  it('镜像元数据声明离线、无模型调用且基线提交为 557c1416', () => {
    expect(STYLE_CARDS_MIRROR_META.runtime_network).toBe(false)
    expect(STYLE_CARDS_MIRROR_META.model_call).toBe(false)
    expect(STYLE_CARDS_MIRROR_META.mirror_baseline_commit).toBe(
      '557c1416c5e1732ae5b71b21c5eba61254090ce3'
    )
    expect(resolve(DATA_DIR)).toContain(join('backend', 'src', 'services'))
  })
})
