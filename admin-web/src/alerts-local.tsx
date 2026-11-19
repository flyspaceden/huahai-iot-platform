// 样式顺序与 main.tsx 相同：设计令牌 → 现有全局样式 → 全局兜底 → 基础组件 → 页面样式。
import './design/tokens.css'
import './styles.css'
import './admin-responsive.css'
import './design/base.css'
import './design/components.css'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { farmLocalEnabled } from './api/farm'
import AlertList from './alerts/AlertList'
import AlertSettings from './alerts/AlertSettings'
import LocalShell from './test/LocalShell'
import { installAlertsMock } from './test/alertsMock'

// 仅本机开发演练入口：与 pond-local 相同的启用条件（DEV + VITE_FARM_LOCAL_TEST + 本机地址）。
// ?mock=1 用超长名称的假数据（版面检查用）；?page=settings 打开“提醒设置”，否则“预警列表”。
const query = new URLSearchParams(window.location.search)
if (query.has('mock') && farmLocalEnabled()) installAlertsMock()
const settings = query.get('page') === 'settings'
createRoot(document.getElementById('root')!).render(
  <StrictMode>
    {farmLocalEnabled()
      ? (settings
        ? <LocalShell page="alert-settings" title="提醒设置" badges={{ alerts: 4 }}><AlertSettings local /></LocalShell>
        : <LocalShell page="alerts" title="预警列表" badges={{ alerts: 4 }}><AlertList local /></LocalShell>)
      : <main><h1>本地演练入口未启用</h1><p>此入口仅供显式启用的本机开发环境。</p></main>}
  </StrictMode>,
)
