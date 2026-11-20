// 样式顺序与 main.tsx 相同：设计令牌 → 现有全局样式 → 全局兜底 → 基础组件 → 页面样式。
import './design/tokens.css'
import './styles.css'
import './admin-responsive.css'
import './design/base.css'
import './design/components.css'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { farmLocalEnabled } from './api/farm'
import DeviceBoardWorkspace from './deviceBoard/DeviceBoardWorkspace'
import LocalShell from './test/LocalShell'
import { installFarmBoardMock } from './test/farmBoardMock'

// 仅本机开发演练入口：与 farm-local 相同的启用条件。
// 加 ?mock=1 时不连本机业务服务，改用超长名称的假数据（版面检查用）。
const mock = new URLSearchParams(window.location.search).has('mock')
if (mock && farmLocalEnabled()) installFarmBoardMock()
createRoot(document.getElementById('root')!).render(
  <StrictMode>
    {farmLocalEnabled()
      ? <LocalShell page="devices" title="设备中心"><DeviceBoardWorkspace local user={{ userId: 'me', displayName: '本机演练', roles: ['ORG_ADMIN'] }} /></LocalShell>
      : <main><h1>本地演练入口未启用</h1><p>此入口仅供显式启用的本机开发环境。</p></main>}
  </StrictMode>,
)
