import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import FarmWorkspace from './FarmWorkspace'
import { farmLocalEnabled } from './api/farm'
import './styles.css'

createRoot(document.getElementById('root')!).render(<StrictMode>{farmLocalEnabled() ? <main style={{ maxWidth: 1440, margin: '0 auto', padding: 24 }}><FarmWorkspace local /></main> : <main><h1>本地演练入口未启用</h1><p>此入口仅供显式启用的本机开发环境。</p></main>}</StrictMode>)
