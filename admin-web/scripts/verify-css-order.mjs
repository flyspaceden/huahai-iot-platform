import { readFile } from 'node:fs/promises'
import { join } from 'node:path'

// 构建后检查入口 CSS 的层叠顺序：设计令牌 → styles.css → admin-responsive.css → 全局兜底 → 基础组件 → 页面样式。
// 顺序一乱（例如有人在 design/index.ts 里引入 CSS），styles.css 里较重的全局规则就会盖过基础组件。
// 用法：node scripts/verify-css-order.mjs [构建输出目录，默认 dist]
const outDir = process.argv[2] ?? 'dist'
const html = await readFile(join(outDir, 'index.html'), 'utf8')
const href = /<link[^>]+rel="stylesheet"[^>]+href="\/?([^"]+\.css)"/.exec(html)?.[1]
if (!href) throw new Error(`CSS_ORDER: ${outDir}/index.html 中没有入口样式表`)
const css = await readFile(join(outDir, href), 'utf8')
const markers = [
  ['design/tokens.css', '--accent-strong:'],
  ['styles.css', '.skip-link{'],
  ['admin-responsive.css', '.app-shell>.main-wrap'],
  ['design/base.css', ':where(.admin-app) select:not('],
  ['design/components.css', '.ds-visually-hidden{'],
  ['AdminSidebar.css（App 引入的页面样式）', '.admin-sidebar'],
  ['shell.css（外壳：顶栏、页面框架、登录页）', '.login-panel .login-brand'],
]
let previous = -1
for (const [name, marker] of markers) {
  const at = css.indexOf(marker)
  if (at < 0) throw new Error(`CSS_ORDER: 入口样式表中找不到 ${name} 的标记 ${marker}`)
  if (at <= previous) throw new Error(`CSS_ORDER: ${name} 出现在前一个样式之前（位置 ${at} ≤ ${previous}）`)
  previous = at
}
console.log(`CSS 顺序正确：${markers.map(([name]) => name).join(' → ')}`)
