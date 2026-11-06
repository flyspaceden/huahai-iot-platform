import { createRoot } from 'react-dom/client'
import { adminApi } from '../api'
import SensorOnboardingWorkspace from '../SensorOnboardingWorkspace'
import AdminSidebar from '../AdminSidebar'
import { sensorFlowFixture } from './sensor-flow-fixture'
import '../styles.css'

if (!import.meta.env.DEV || !['127.0.0.1', 'localhost'].includes(location.hostname)) throw new Error('LOCAL_QA_ONLY')
const params = new URLSearchParams(location.search)
const fixture = sensorFlowFixture(params.has('known'))
fixture.props.accountId = 'local-preview-' + (params.has('mobile') ? 'mobile' : 'desktop') + (params.has('known') ? '-known' : '')
Object.assign(adminApi, fixture.api)
createRoot(document.getElementById('root')!).render(<div className="app-shell"><AdminSidebar page="sensor-templates" /><div className="main-wrap"><main className="sensor-onboarding-portal"><p className="boundary-note">LOCAL_QA_ONLY · 本地模拟，不连接云端或真实盒子。测试量程不代表现场实物。</p><SensorOnboardingWorkspace {...fixture.props} /><div className="mutation-footer"><button onClick={() => fixture.acknowledge()}>模拟设备 ACK</button><button onClick={() => fixture.store()}>模拟当前绑定新入库</button></div></main></div></div>)
