import { readFileSync } from 'node:fs'
import postcss from 'postcss'

// 大屏亮 / 暗两套令牌：结构一致、状态色与后台一致、承载文字的颜色对比度 ≥ 4.5:1，大屏样式不再写死颜色。
const screenCss = readFileSync('src/screen-tokens.css', 'utf8')
const adminCss = readFileSync('src/design/tokens.css', 'utf8')
const declarations = (css: string, match: (selector: string) => boolean) => {
  const values: Record<string, string> = {}
  postcss.parse(css).walkRules(rule => {
    if (rule.parent?.type === 'atrule' || !rule.selectors.some(match)) return
    rule.walkDecls(decl => { if (decl.prop.startsWith('--')) values[decl.prop] = decl.value })
  })
  return values
}
const light = declarations(screenCss, selector => selector === '.screens-shell .appearance-light')
const dark = declarations(screenCss, selector => selector === '.screens-shell .appearance-dark')
const admin = declarations(adminCss, selector => selector === ':root')
const channel = (value: number) => { const c = value / 255; return c <= .03928 ? c / 12.92 : ((c + .055) / 1.055) ** 2.4 }
const luminance = (hex: string) => { const [r, g, b] = [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16)); return .2126 * channel(r) + .7152 * channel(g) + .0722 * channel(b) }
const contrast = (a: string, b: string) => { const [x, y] = [luminance(a), luminance(b)].sort((m, n) => n - m); return (x + .05) / (y + .05) }
const textPairs: Array<[string, string]> = [
  ['--sc-ink', '--sc-bg'], ['--sc-ink', '--sc-surface'], ['--sc-ink', '--sc-raised'], ['--sc-ink', '--sc-accent-weak'],
  ['--sc-muted', '--sc-bg'], ['--sc-muted', '--sc-surface'], ['--sc-muted', '--sc-raised'], ['--sc-muted', '--sc-neutral-weak'],
  ['--sc-accent-strong', '--sc-surface'], ['--sc-accent-strong', '--sc-raised'], ['--sc-accent-strong', '--sc-accent-weak'], ['--sc-on-accent', '--sc-accent-strong'],
  ['--sc-crit-ink', '--sc-surface'], ['--sc-crit-ink', '--sc-raised'], ['--sc-crit-ink', '--sc-crit-weak'],
  ['--sc-warn-ink', '--sc-surface'], ['--sc-warn-ink', '--sc-raised'], ['--sc-warn-ink', '--sc-warn-weak'],
  ['--sc-ok-ink', '--sc-surface'], ['--sc-ok-ink', '--sc-raised'], ['--sc-ok-ink', '--sc-ok-weak'], ['--sc-info', '--sc-surface'],
]

describe('大屏亮 / 暗令牌', () => {
  it('两套令牌名称完全一致', () => {
    expect(Object.keys(dark).sort()).toEqual(Object.keys(light).sort())
    expect(Object.keys(light).length).toBeGreaterThan(30)
  })

  it('亮色沿用后台“清透数据”原值，状态色两种模式都与后台一致', () => {
    const same: Array<[string, string]> = [['--sc-bg', '--bg'], ['--sc-surface', '--surface'], ['--sc-line', '--line'], ['--sc-ink', '--ink'], ['--sc-muted', '--muted'], ['--sc-accent', '--accent'], ['--sc-accent-weak', '--accent-weak'], ['--sc-accent-strong', '--accent-strong'], ['--sc-crit-ink', '--crit-ink'], ['--sc-warn-ink', '--warn-ink'], ['--sc-ok-ink', '--ok-ink']]
    for (const [screen, base] of same) expect({ screen, value: light[screen].toUpperCase() }).toEqual({ screen, value: admin[base].toUpperCase() })
    for (const status of ['crit', 'warn', 'ok']) {
      expect(light[`--sc-${status}`].toUpperCase()).toBe(admin[`--${status}`].toUpperCase())
      expect(dark[`--sc-${status}`].toUpperCase()).toBe(admin[`--${status}`].toUpperCase())
    }
  })

  it('承载文字的颜色对比度 ≥ 4.5:1（亮色、暗色与两种暗色配色方案）', () => {
    const themes = ['ocean', 'slate'].map(name => ({ ...dark, ...declarations(screenCss, selector => selector === `.screens-shell .appearance-dark.command-theme-${name}`) }))
    for (const [mode, tokens] of [['light', light], ['dark', dark], ['ocean', themes[0]], ['slate', themes[1]]] as const) {
      for (const [fg, bg] of textPairs) {
        expect({ mode, pair: `${fg} on ${bg}`, ok: contrast(tokens[fg], tokens[bg]) >= 4.5 }).toEqual({ mode, pair: `${fg} on ${bg}`, ok: true })
      }
    }
  })

  it('大屏样式只引用令牌，不再写死颜色或页面私有的字号 / 字重', () => {
    const color = /#[0-9a-fA-F]{3,8}\b|rgba?\(/
    for (const file of ['platform-command', 'command-viewport', 'screens', 'screen-alert-details', 'screen-alert-explanation', 'screen-pond-documents', 'screen-pond-legacy']) {
      postcss.parse(readFileSync(`src/${file}.css`, 'utf8')).walkDecls(decl => {
        const where = `${file}: ${decl.parent && 'selector' in decl.parent ? decl.parent.selector : ''} { ${decl.prop}: ${decl.value} }`
        expect({ where, color: color.test(decl.value) }).toEqual({ where, color: false })
        if (decl.prop === 'font-size') expect({ where, token: /^var\(--/.test(decl.value) || decl.value === 'inherit' }).toEqual({ where, token: true })
        if (decl.prop === 'font-weight') expect({ where, token: /^var\(--fw-/.test(decl.value) || ['inherit', 'normal'].includes(decl.value) }).toEqual({ where, token: true })
      })
    }
  })

  it('大屏里渲染的组件样式：颜色都走 --sc-* 令牌，原值只作为大屏外的兜底', () => {
    // 大屏外（后台页面）--sc-* 未定义，回落到原值，外观不变；大屏内随亮 / 暗切换
    const stripFallbacks = (value: string) => { let previous = ''; let next = value; while (previous !== next) { previous = next; next = next.replace(/var\(--[\w-]+,[^()]*(?:\([^()]*\)[^()]*)*\)/g, 'X') } return next }
    const color = /#[0-9a-fA-F]{3,8}\b|rgba?\(/
    for (const file of ['alert-rule-center', 'pond-alerts', 'risk-presentation', 'remote-sensing', 'disease-workbench', 'pathogen-knowledge', 'command-disease-preview', 'identifier', 'aeration-advice']) {
      const css = readFileSync(`src/${file}.css`, 'utf8')
      expect({ file, modeOverrides: /appearance-dark|kb-dark/.test(css) }).toEqual({ file, modeOverrides: false })
      postcss.parse(css).walkDecls(decl => {
        const where = `${file}: ${decl.parent && 'selector' in decl.parent ? decl.parent.selector : ''} { ${decl.prop}: ${decl.value} }`
        expect({ where, literal: color.test(stripFallbacks(decl.value)) }).toEqual({ where, literal: false })
      })
    }
  })

  it('大屏样式里同一条规则同时设定文字色与底色时，亮 / 暗两种模式对比度都 ≥ 4.5', () => {
    const files = ['platform-command', 'command-viewport', 'screens', 'screen-alert-details', 'screen-alert-explanation', 'screen-pond-documents', 'screen-pond-legacy',
      'alert-rule-center', 'pond-alerts', 'risk-presentation', 'remote-sensing', 'disease-workbench', 'pathogen-knowledge', 'command-disease-preview', 'identifier', 'aeration-advice']
    const roots = files.map(file => ({ file, root: postcss.parse(readFileSync(`src/${file}.css`, 'utf8')) }))
    // 旧变量（--pc-* / --screen-* / --kb-* …）→ 指向的 --sc-* 令牌
    const alias: Record<string, string> = {}
    for (const { root } of roots) root.walkDecls(decl => { const m = decl.prop.startsWith('--') && decl.value.match(/^var\((--[\w-]+)/); if (m && !decl.prop.startsWith('--sc-')) alias[decl.prop] = m[1] })
    const token = (value: string) => { let name = value.match(/^var\((--[\w-]+)(?:,[^()]*(?:\([^()]*\))?[^()]*)?\)$/)?.[1]; for (let i = 0; name && !name.startsWith('--sc-') && i < 6; i += 1) name = alias[name]; return name?.startsWith('--sc-') ? name : undefined }
    let checked = 0
    for (const { file, root } of roots) root.walkRules(rule => {
      let fg: string | undefined, bg: string | undefined
      rule.each(node => { if (node.type !== 'decl') return; if (node.prop === 'color') fg = token(node.value); if (node.prop === 'background' || node.prop === 'background-color') bg = token(node.value) })
      if (!fg || !bg) return
      checked += 1
      for (const [mode, tokens] of [['light', light], ['dark', dark]] as const) {
        const where = `${file}: ${rule.selector} (${mode}: ${fg} on ${bg})`
        expect({ where, ok: contrast(tokens[fg], tokens[bg]) >= 4.5 }).toEqual({ where, ok: true })
      }
    })
    expect(checked).toBeGreaterThan(20)
  })
})

