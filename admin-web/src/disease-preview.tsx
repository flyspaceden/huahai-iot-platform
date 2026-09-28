import { createRoot } from 'react-dom/client'
import DiseaseDemoControls from './DiseaseDemoControls'
import './disease-demo-controls.css'

const root = document.getElementById('disease-preview-root')
if (root && ['localhost', '127.0.0.1'].includes(location.hostname)) createRoot(root).render(<DiseaseDemoControls />)
