// 样式顺序与 main.tsx 相同：设计令牌 → 现有全局样式 → 全局兜底 → 基础组件。
import './design/tokens.css'
import './styles.css'
import './admin-responsive.css'
import './design/base.css'
import './design/components.css'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import FarmWorkspace from './FarmWorkspace'
import { farmLocalEnabled } from './api/farm'
import { installFarmWorkspaceMock } from './test/farmWorkspaceMock'

// 加 ?mock=1 时不连本机业务服务，改用超长名称的假数据（版面检查用）。
if (new URLSearchParams(window.location.search).has('mock') && farmLocalEnabled()) installFarmWorkspaceMock()

createRoot(document.getElementById('root')!).render(<StrictMode>{farmLocalEnabled() ? <main className="admin-app" style={{ maxWidth: 1440, margin: '0 auto', padding: 24 }}><FarmWorkspace local /></main> : <main><h1>本地演练入口未启用</h1><p>此入口仅供显式启用的本机开发环境。</p></main>}</StrictMode>)
