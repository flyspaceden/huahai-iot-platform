// 后台页面样式的间距（gap / padding / margin）一律走 --sp-* 令牌（清透数据设计底子）。
// 允许：0、1px 发丝线对齐、负值、函数（calc/clamp/min/max）内部、> 40px 的版面尺寸。大屏组件样式不在此列（另有 screen-tokens 约束）。
import { readFileSync } from 'node:fs'
import postcss from 'postcss'

const adminCss = [
  'styles.css', 'admin-responsive.css', 'AdminSidebar.css', 'shell.css', 'admin-pond.css', 'board.css',
  'asset-workspace.css', 'station-location.css', 'station-scope.css', 'sensor-configuration.css', 'sensor-onboarding.css', 'sensor-inventory.css', 'gateway-onboarding.css',
  'governance.css', 'TelemetryExplorer.css', 'quality-reports.css', 'batch-trace-detail.css',
  'permission-workspace.css', 'people-management.css', 'user-management.css', 'org-access.css', 'identifier.css', 'demo-capabilities.css',
  'farm-workspace.css', 'farm-files.css', 'mutation-panel.css', 'pondBoard/pondBoard.css', 'alerts/alerts.css', 'roles/roles.css',
]

function offScale(css: string) {
  const found: string[] = []
  postcss.parse(css).walkDecls(/^((row-|column-)?gap|padding.*|margin.*)$/, decl => {
    const raw = decl.value.replace(/[a-z-]+\((?:[^()]|\([^()]*\))*\)/g, '')
    for (const m of raw.matchAll(/(^|[\s,])(\d+(?:\.\d+)?)px\b/g)) {
      const n = Number(m[2])
      if (n > 1 && n <= 40) found.push(`${(decl.parent as postcss.Rule).selector} { ${decl.prop}: ${decl.value} }`)
    }
  })
  return found
}

it.each(adminCss)('%s 的间距只用 --sp-* 令牌', file => {
  expect(offScale(readFileSync(`src/${file}`, 'utf8'))).toEqual([])
})

it('检查本身能发现原始像素间距', () => {
  expect(offScale('.a { gap: 6px } .b { padding: 0 var(--sp-8) } .c { margin: -2px 1px } .d { padding: calc(var(--sp-4) - 1px) } .e { margin-top: 48px }')).toEqual(['.a { gap: 6px }'])
})
