/**
 * P3c-B 离线文风卡纯逻辑测试：选择、参数摘要、版本对照、provider 与治理字段隔离。
 */
import { describe, expect, it, vi } from 'vitest'
import { BUILTIN_STYLE_CARDS } from '../styleCardsData'
import {
  CARD_DISPLAY_ORDER,
  GOVERNANCE_PROTECTED_FIELDS,
  STYLE_EXPERIENCE_STATE_FIELDS,
  assertExperienceStateIsClean,
  compareStyleCards,
  createOfflineStyleProvider,
  formatParamValue,
  getBuiltinCardVersions,
  getStyleCard,
  listStyleCards,
  localParamsFingerprint,
  resolveCardVersion,
  summarizeParameters
} from '../styleCardExperience'

describe('P3c-B 文风卡选择与只读 provider', () => {
  it('按展示顺序返回四张内置卡，ID/版本与 P3b 一致', () => {
    const cards = listStyleCards()
    expect(cards.map((card) => card.style_card_id)).toEqual([...CARD_DISPLAY_ORDER])
    expect(cards.map((card) => card.version)).toEqual(['1.0.0', '1.0.0', '0.1.0', '0.1.0'])
    expect(cards.map((card) => card.status)).toEqual([
      'active',
      'active',
      'candidate',
      'candidate'
    ])
  })

  it('getStyleCard 命中/未知返回 undefined，不抛网络错误', () => {
    expect(getStyleCard('literary_prose')?.display_name).toBe('文艺散文')
    expect(getStyleCard('not-exist')).toBeUndefined()
  })

  it('每张卡只有内置的一个版本，不伪造历史版本；未知版本抛错', () => {
    for (const card of BUILTIN_STYLE_CARDS) {
      const versions = getBuiltinCardVersions(card)
      expect(versions).toHaveLength(1)
      expect(versions[0]?.version).toBe(card.version)
      expect(versions[0]?.builtin).toBe(true)
      expect(resolveCardVersion(card).version).toBe(card.version)
    }
    expect(() => resolveCardVersion(getStyleCard('original_voice') as NonNullable<ReturnType<typeof getStyleCard>>, '9.9.9')).toThrow(
      'unknown_style_card_version'
    )
  })

  it('离线 provider 只读返回深拷贝，且不发起 fetch/网络请求', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => {
      throw new Error('offline provider must not call fetch')
    })
    const provider = createOfflineStyleProvider()
    expect(provider.kind).toBe('offline-static')
    const cards = await provider.listCards()
    expect(cards).toHaveLength(4)
    const ref = await provider.getCard('original_voice')
    expect(ref?.version).toBe('1.0.0')
    expect(await provider.getCard('missing')).toBeUndefined()
    // 修改返回值不得污染镜像。
    const firstCard = cards[0]
    if (!firstCard) throw new Error('expected first card')
    firstCard.display_name = '被测试改写'
    expect(listStyleCards()[0]?.display_name).not.toBe('被测试改写')
    expect(fetchSpy).not.toHaveBeenCalled()
    fetchSpy.mockRestore()
  })
})

describe('P3c-B 风格参数摘要', () => {
  it('摘要分组覆盖 defaults 的全部参数键，且都有中文标签与格式化值', () => {
    for (const card of BUILTIN_STYLE_CARDS) {
      const groups = summarizeParameters(card)
      const rows = groups.flatMap((group) => group.rows)
      const defaultKeys = Object.keys(card.parameter_profile.defaults)
      expect(rows).toHaveLength(defaultKeys.length)
      expect(new Set(rows.map((row) => row.key))).toEqual(new Set(defaultKeys))
      for (const row of rows) {
        expect(row.label.length).toBeGreaterThan(0)
        expect(String(row.value).length).toBeGreaterThan(0)
      }
    }
  })

  it('布尔/比例/枚举值按中文展示', () => {
    expect(formatParamValue('semicolon_allowed', true)).toBe('允许')
    expect(formatParamValue('semicolon_allowed', false)).toBe('不允许')
    expect(formatParamValue('short_sentence_ratio', 0.3)).toBe('30%')
    expect(formatParamValue('tone', 'reflective')).toBe('反思/抒情')
    expect(formatParamValue('paragraph_break_policy', 'source_faithful')).toBe('忠于原文分段')
    expect(formatParamValue('unknown_future_key', 'raw-value')).toBe('raw-value')
  })

  it('本地指纹稳定、为 16 位十六进制且随参数变化；明确不是服务端 digest', () => {
    const params = { a: 1, b: 'x' }
    const first = localParamsFingerprint(params)
    const second = localParamsFingerprint({ b: 'x', a: 1 })
    expect(first).toMatch(/^[0-9a-f]{16}$/)
    expect(first).toBe(second)
    expect(localParamsFingerprint({ a: 2, b: 'x' })).not.toBe(first)
  })
})

describe('P3c-B 版本/卡片对照', () => {
  it('original_voice 与 literary_prose 对照包含身份/参数/场景差异', () => {
    const base = getStyleCard('original_voice')
    const other = getStyleCard('literary_prose')
    if (!base || !other) throw new Error('fixture cards missing')
    const comparison = compareStyleCards(base, other)
    expect(comparison.baseVersion.version).toBe('1.0.0')
    expect(comparison.otherVersion.version).toBe('1.0.0')

    const changedFields = comparison.rows.filter((row) => row.changed).map((row) => row.field)
    expect(changedFields).toContain('display_name')
    expect(changedFields).toContain('sentence_length_target_chars')
    expect(changedFields).toContain('imagery_density')
    expect(changedFields).toContain('applicable_scenarios')
    // 身份行：两张正式卡 API 均支持。
    const supportRow = comparison.rows.find((row) => row.field === 'current_api_supported')
    expect(supportRow?.changed).toBe(false)
    expect(supportRow?.baseValue).toContain('是')
    expect(comparison.parameterChangedCount).toBeGreaterThan(0)
  })

  it('正式卡与候选卡对照能识别 API 支持状态与版本差异', () => {
    const active = getStyleCard('original_voice')
    const candidate = getStyleCard('concise_field_notes')
    if (!active || !candidate) throw new Error('fixture cards missing')
    const comparison = compareStyleCards(active, candidate)
    const supportRow = comparison.rows.find((row) => row.field === 'current_api_supported')
    expect(supportRow?.changed).toBe(true)
    expect(supportRow?.otherValue).toContain('候选')
    const versionRow = comparison.rows.find((row) => row.field === 'version')
    expect(versionRow?.baseValue).toBe('1.0.0')
    expect(versionRow?.otherValue).toBe('0.1.0')
  })

  it('同卡同版本对照无差异行；参数行仍完整输出', () => {
    const card = getStyleCard('reflective_essay')
    if (!card) throw new Error('fixture card missing')
    const comparison = compareStyleCards(card, card)
    expect(comparison.changedCount).toBe(0)
    expect(comparison.rows.some((row) => row.kind === 'parameter')).toBe(true)
  })
})

describe('P3c-B 风格体验状态与治理字段隔离', () => {
  it('UI 状态白名单与 quote_hash/citations/review 等治理字段不相交', () => {
    for (const field of STYLE_EXPERIENCE_STATE_FIELDS) {
      expect(GOVERNANCE_PROTECTED_FIELDS).not.toContain(field)
    }
    expect(GOVERNANCE_PROTECTED_FIELDS).toEqual(
      expect.arrayContaining(['citations', 'provenance', 'review.status', 'quote_hash', 'status'])
    )
  })

  it('干净的体验状态通过校验；混入治理字段或未知字段直接拒绝', () => {
    expect(() =>
      assertExperienceStateIsClean({
        mode: 'compare',
        selectedCardId: 'original_voice',
        selectedVersion: '1.0.0',
        compareBaseId: 'original_voice',
        compareBaseVersion: '1.0.0',
        compareOtherId: 'literary_prose',
        compareOtherVersion: '1.0.0'
      })
    ).not.toThrow()

    expect(() =>
      assertExperienceStateIsClean({ mode: 'browse', quote_hash: 'x'.repeat(64) })
    ).toThrow('style_experience_state_touches_governance')
    expect(() =>
      assertExperienceStateIsClean({ mode: 'browse', citations: [] })
    ).toThrow('style_experience_state_touches_governance')
    expect(() =>
      assertExperienceStateIsClean({ mode: 'browse', review: { status: 'ok' } })
    ).toThrow('style_experience_state_touches_governance')
    expect(() => assertExperienceStateIsClean({ mode: 'browse', unknownUiField: 1 })).toThrow(
      'style_experience_unknown_state_field'
    )
  })
})
