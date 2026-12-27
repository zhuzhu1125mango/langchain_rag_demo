import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const css = readFileSync(resolve(process.cwd(), 'src/style.css'), 'utf-8')

function extractBalancedBlock(source: string, openBraceIndex: number): string {
  let depth = 0
  for (let i = openBraceIndex; i < source.length; i += 1) {
    if (source[i] === '{') depth += 1
    if (source[i] === '}') {
      depth -= 1
      if (depth === 0) return source.slice(openBraceIndex + 1, i)
    }
  }
  return ''
}

function collectBlocks(pattern: RegExp): string {
  return Array.from(css.matchAll(pattern))
    .map((match) => match[1])
    .join('\n')
}

function parseHexTokens(source: string): Record<string, string> {
  const result: Record<string, string> = {}
  for (const match of source.matchAll(/--(color-[\w-]+):\s*(#[0-9a-fA-F]{6})\b/g)) {
    result[match[1]] = match[2].toLowerCase()
  }
  return result
}

const lightColors = {
  ...parseHexTokens(collectBlocks(/@theme\s*{([^}]*)}/g)),
  ...parseHexTokens(collectBlocks(/:root\s*{([^}]*)}/g)),
}
const darkColors = {
  ...lightColors,
  ...parseHexTokens(collectBlocks(/\.dark\s*{([^}]*)}/g)),
}

function luminance(hex: string): number {
  const rgb = [0, 2, 4].map((i) => Number.parseInt(hex.slice(1).slice(i, i + 2), 16) / 255)
  const linear = rgb.map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4))
  return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]
}

function contrastRatio(foreground: string, background: string): number {
  const a = luminance(foreground)
  const b = luminance(background)
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05)
}

const TEXT_PAIRS: Array<[string, string]> = [
  ['color-content', 'color-surface'],
  ['color-content', 'color-page'],
  ['color-content-secondary', 'color-surface'],
  ['color-content-tertiary', 'color-surface'],
  ['color-content-tertiary', 'color-surface-strong'],
  ['color-content-muted', 'color-surface'],
  ['color-content-muted', 'color-page'],
  ['color-content-muted', 'color-surface-muted'],
  ['color-content-muted', 'color-surface-subtle'],
  ['color-content-subtle', 'color-surface'],
  ['color-content-subtle', 'color-page'],
  ['color-content-subtle', 'color-surface-subtle'],
  ['color-link', 'color-surface'],
  ['color-link', 'color-page'],
  ['color-lake-content', 'color-lake-soft'],
  ['color-info-content', 'color-info-soft'],
  ['color-info-content', 'color-info-hover'],
  ['color-success-content', 'color-success-soft'],
  ['color-warning-content', 'color-warning-soft'],
  ['color-danger-content', 'color-danger-soft'],
  ['color-on-accent', 'color-primary-500'],
  ['color-on-accent', 'color-primary-600'],
  ['color-on-accent', 'color-success'],
  ['color-on-accent', 'color-danger'],
]

const NON_TEXT_PAIRS: Array<[string, string]> = [
  ['color-focus', 'color-surface'],
  ['color-focus', 'color-page'],
  ['color-line-control', 'color-surface'],
  ['color-line-control', 'color-page'],
  ['color-line-control', 'color-surface-subtle'],
]

describe('VIS-4B 主题 token 与对比度', () => {
  for (const [name, colors] of [
    ['light', lightColors],
    ['dark', darkColors],
  ] as const) {
    it(`${name} 主题普通文字对比度均 ≥ 4.5:1`, () => {
      for (const [fg, bg] of TEXT_PAIRS) {
        expect(colors[fg], `${fg} 应已定义为 6 位 hex`).toBeTruthy()
        expect(colors[bg], `${bg} 应已定义为 6 位 hex`).toBeTruthy()
        const ratio = contrastRatio(colors[fg], colors[bg])
        expect(ratio, `${fg} (${colors[fg]}) on ${bg} (${colors[bg]})`).toBeGreaterThanOrEqual(4.5)
      }
    })

    it(`${name} 主题焦点环与交互控件边界对比度 ≥ 3:1`, () => {
      for (const [fg, bg] of NON_TEXT_PAIRS) {
        expect(contrastRatio(colors[fg], colors[bg]), `${fg} on ${bg}`).toBeGreaterThanOrEqual(3)
      }
    })

    it(`${name} 主题具备湖青对照色与蓝色品牌色`, () => {
      expect(colors['color-lake']).toBeTruthy()
      expect(colors['color-compare-base']).toBe(name === 'light' ? '#2563eb' : '#91baff')
      expect(colors['color-compare-variant']).toBeTruthy()
      expect(colors['color-compare-variant']).not.toBe(colors['color-compare-base'])
    })
  }

  it('动效时长语义与设计一致，且在减少动态效果媒体查询中归零', () => {
    for (const [token, expected] of [
      ['motion-fast', '120ms'],
      ['motion-base', '180ms'],
      ['motion-panel', '200ms'],
      ['motion-compare', '240ms'],
      ['motion-emphasis', '300ms'],
      ['motion-ripple', '1600ms'],
    ]) {
      expect(css).toContain(`--${token}: ${expected};`)
    }
    const reducedMatch = /@media \(prefers-reduced-motion: reduce\)/.exec(css)
    expect(reducedMatch).toBeTruthy()
    const reduced = reducedMatch
      ? extractBalancedBlock(css, reducedMatch.index + reducedMatch[0].length - 1)
      : ''
    for (const token of ['motion-fast', 'motion-base', 'motion-compare', 'motion-ripple']) {
      expect(reduced).toContain(`--${token}: 0.01ms;`)
    }
    expect(reduced).toContain('scroll-behavior: auto !important;')
  })
})

describe('涟漪动效上限', () => {
  it('.ripple-active 最多三轮（非 infinite）', () => {
    const match = /\.ripple-active\s*\{([^}]*)\}/.exec(css)
    expect(match).toBeTruthy()
    const body = match?.[1] || ''
    expect(body).toContain('var(--motion-ripple)')
    expect(body).toMatch(/var\(--ease-standard\)\s+3\s*;/)
    expect(body).not.toContain('infinite')
  })
})
