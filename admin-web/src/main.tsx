// 样式顺序（必须先于 App 引入，design.test.tsx 与 scripts/verify-css-order.mjs 会检查）：
// 设计令牌 → 现有全局样式 → 全局兜底 → 基础组件 → App 及各页面自己的样式。
import './design/tokens.css'
import './styles.css'
import './admin-responsive.css'
import './design/base.css'
import './design/components.css'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import App from './App'

createRoot(document.getElementById('root')!).render(<StrictMode><App /></StrictMode>)
