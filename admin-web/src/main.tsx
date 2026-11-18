import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import App from './App'
// 样式顺序：设计令牌 → 现有页面样式 → 全局兜底 → 基础组件（后加载者在同权重时胜出）
import './design/tokens.css'
import './styles.css'
import './admin-responsive.css'
import './design/base.css'
import './design/components.css'

createRoot(document.getElementById('root')!).render(<StrictMode><App /></StrictMode>)
