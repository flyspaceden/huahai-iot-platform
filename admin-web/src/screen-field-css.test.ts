import { readFileSync } from 'node:fs'
import postcss from 'postcss'
import { expect, it } from 'vitest'

// 地块画面在 1100px 以下改成单列：地图和 AI 预警高度要随内容，不能沿用宽屏“平分剩余高度”的规则被压扁截掉。
it('单列时地图和预警块不再按剩余高度压缩', () => {
  const root = postcss.parse(readFileSync('src/screen-field.css', 'utf8'))
  const found: Record<string, Record<string, string>> = {}
  root.walkAtRules('media', media => {
    if (!media.params.replace(/\s/g, '').includes('max-width:1100px')) return
    media.walkRules(rule => {
      for (const selector of rule.selectors) {
        const decls: Record<string, string> = {}
        rule.walkDecls(decl => { decls[decl.prop] = decl.value })
        found[selector] = decls
      }
    })
  })
  for (const panel of ['command-map-panel', 'command-alert-overview']) {
    expect(found[`.screens-shell .command-single-viewport .sf-column>.${panel}`]).toEqual({ flex: 'none', 'min-height': '0' })
  }
})
