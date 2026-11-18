import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { farmLocalEnabled } from './api/farm'
import PondBoardWorkspace from './pondBoard/PondBoardWorkspace'
import './styles.css'

// 仅本机开发演练入口：与 farm-local 相同的启用条件（DEV + VITE_FARM_LOCAL_TEST + 本机地址）。
createRoot(document.getElementById('root')!).render(
  <StrictMode>
    {farmLocalEnabled()
      ? <main style={{ maxWidth: 1440, margin: '0 auto' }}><PondBoardWorkspace local /></main>
      : <main><h1>本地演练入口未启用</h1><p>此入口仅供显式启用的本机开发环境。</p></main>}
  </StrictMode>,
)
