import { createRoot } from 'react-dom/client'
import { adminApi } from '../api'
import { TemplateEditor } from '../SensorTemplateWorkspace'
import AdminSidebar from '../AdminSidebar'
import ScreenCapabilities from '../ScreenCapabilities'
import { phec5Draft, phec5Metrics } from './phec5-fixture'
import '../styles.css'
import '../sensor-onboarding.css'
if (!import.meta.env.DEV || !['127.0.0.1', 'localhost'].includes(location.hostname)) throw new Error('LOCAL_QA_ONLY')
Object.assign(adminApi, { mode: 'api', read: async () => { throw new Error('LOCAL_QA_NO_NETWORK') }, mutate: async () => { throw new Error('LOCAL_QA_NO_WRITES') } })
createRoot(document.getElementById('root')!).render(<div className="app-shell"><AdminSidebar page="sensor-templates" /><div className="main-wrap"><main className="sensor-onboarding-portal sensor-onboarding"><p className="boundary-note">LOCAL_QA_ONLY · 仅验证界面和离线候选；不连接云端或真实盒子，不代表现场已选量程、已采样或已标定。</p><h1>RS-PHEC5 五要素接入核对</h1><p>目标通信参数：9600 / 8N1，地址 09。实物 K 值仍待确认。</p><TemplateEditor inline organizationId="test-org" draft={phec5Draft()} metrics={phec5Metrics} gateways={[]} onClose={() => {}} onDone={() => {}} onPublished={() => {}} /><h2>大屏水体分类 · 测试观测示例</h2><ScreenCapabilities observations={[{ metric_code: 41210, value: 223, unit: 'ppm', observed_at: new Date().toISOString(), source_type: 'TEST_GENERATOR', quality: 'SUSPECT' }, { metric_code: 41211, value: 245, unit: 'ppm', observed_at: new Date().toISOString(), source_type: 'TEST_GENERATOR', quality: 'SUSPECT' }]} metrics={phec5Metrics.map(m => ({ code: Number(m.code), name: m.name, unit: m.unit }))} /></main></div></div>)
