// Local Vite-only visual fixture. Not imported by the production entrypoint.
import { StrictMode, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { AssetWorkspace } from '../AssetWorkspace'
import { UserWorkspace } from '../UserWorkspace'
import ProtocolWorkspace from '../ProtocolWorkspace'
import { CalibrationWorkspace } from '../CalibrationWorkspace'
import ApprovalWorkspace from '../ApprovalWorkspace'
import { AlertWorkspace } from '../AlertWorkspace'
import { adminApi } from '../api'
import { demoAdapter } from '../api/demo'
import '../styles.css'

async function start() {
  if (!import.meta.env.DEV || !['localhost', '127.0.0.1'].includes(location.hostname)) throw new Error('Local QA only')
  const data = await demoAdapter.getSnapshot()
  data.stations = data.stations.map((s, i) => ({ ...s, id: `qa-station-${i}`, organizationId: data.organizations[0].id, stationType: 'AQUACULTURE', version: 1 }))
  data.gateways = data.gateways.map((g, i) => ({ ...g, id: `qa-gateway-${i}`, stationId: data.stations.find(s => s.code === g.stationCode)?.id, version: 1 }))
  data.approvals = data.approvals.map(a => ({ ...a, action: 'gateway.activate', rawStatus: 'PENDING_REVIEW' }))
  Object.assign(adminApi, { mode: 'api', mutate: async () => { throw new Error('本地视觉验收不提交数据') }, read: async (path: string) => {
    const id = path.split('/').at(-1)
    if (path === '/me') return { user_id: 'QA-current-admin' }
    if (path === '/roles') return [{ role_code: 'VIEWER', name: '只读用户', status: 'ACTIVE', is_system: true }, { role_code: 'REVIEWER', name: '审核人员', status: 'ACTIVE', is_system: true }]
    if (path.startsWith('/users/')) return { user_id: id, login_name: 'qa-user', display_name: '本地测试人员', status: 'ACTIVE', version: 1, roles: ['VIEWER'], organization_scopes: [data.organizations[0].id], station_scopes: [data.stations[0].id] }
    if (path.includes('/calibrations')) return []
    if (path.startsWith('/metrics/')) return [{ code: Number(path.split('/')[2]), version_no: 1, effective: true, direction_domain: 'STATION_REPORT', name: '本地水温示例', unit: '℃', value_type: 'NUMBER', recommended_interval_seconds: 600, display_interval_seconds: 300, valid_min: 0, valid_max: 50, allowed_station_types: ['AQUACULTURE'], registry_status: 'ACTIVE', protocol_version: '2.1', metadata: {}, source_document_ref: '本地视觉夹具，不作为正式协议资料', compatibility_plan: null }]
    if (path.startsWith('/change-requests/')) return { request_id: id, action: 'gateway.activate', object_id: data.gateways[0]?.code, object_type: 'gateway', status: 'PENDING_REVIEW', payload: { target_status: 'ACTIVE', reason: '本地界面演示，非真实网关激活' }, payload_hash: 'a'.repeat(64), created_by: 'QA演示申请人', expires_at: '2099-01-01T00:00:00Z', version: 1 }
    if (path.startsWith('/alerts/')) return { alert_id: id, message: '本地测试告警', status: 'OPEN', version: 1 }
    throw new Error('QA route not supported')
  } })
  function Preview() {
    const [kind, setKind] = useState<'stations' | 'gateways' | 'sensors' | 'batches' | 'users' | 'approvals' | 'alerts' | 'protocol' | 'calibration'>('gateways')
    return <StrictMode><main style={{ padding: 28 }}><p role="status">本地视觉验收 · 全部为假数据 · 不连接服务器、不保存档案</p><label>验收页面<select value={kind} onChange={e => setKind(e.target.value as typeof kind)}><option value="stations">基地</option><option value="gateways">网关</option><option value="sensors">传感器</option><option value="batches">生产批次</option><option value="users">用户维护</option><option value="approvals">审批</option><option value="alerts">告警</option><option value="protocol">协议目录</option><option value="calibration">标定资料</option></select></label>{kind === 'users' ? <UserWorkspace data={data} roles={['PLATFORM_SUPER_ADMIN']} onRefresh={() => {}} /> : kind === 'protocol' ? <ProtocolWorkspace data={data} roles={['PLATFORM_SUPER_ADMIN']} onRefresh={() => {}} /> : kind === 'calibration' ? <CalibrationWorkspace sensor={data.sensors[0]} roles={['PLATFORM_SUPER_ADMIN']} onRefresh={() => {}} /> : kind === 'approvals' ? <ApprovalWorkspace data={data} roles={['PLATFORM_SUPER_ADMIN']} onRefresh={() => {}} /> : kind === 'alerts' ? <AlertWorkspace alerts={data.securityAlerts} roles={['PLATFORM_SUPER_ADMIN']} onRefresh={() => {}} /> : <AssetWorkspace key={kind} kind={kind} data={data} currentStationCode={data.stations[0]?.code} roles={['PLATFORM_SUPER_ADMIN']} onRefresh={() => {}} />}</main></StrictMode>
  }
  createRoot(document.getElementById('root')!).render(<Preview />)
}
void start()
