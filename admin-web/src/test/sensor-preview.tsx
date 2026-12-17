// DEV-only visual evidence. Never imported by the production entrypoint.
import { useState } from 'react'
import { createRoot } from 'react-dom/client'
import { adminApi } from '../api'
import SensorConfigurationWorkspace from '../SensorConfigurationWorkspace'
import type { CollectionConfig, SensorTemplate } from '../collectionConfig'
import SensorTemplateWorkspace from '../SensorTemplateWorkspace'
import GatewayApplicationWorkspace from '../GatewayApplicationWorkspace'
import type { Gateway, Station } from '../types'
import '../styles.css'

if (!import.meta.env.DEV || !['127.0.0.1', 'localhost'].includes(location.hostname)) throw new Error('LOCAL_QA_ONLY')
const station: Station = { id: 'qa-station', organizationId: 'qa-org', code: 'QA', name: '阳江配置界面验收', organization: '本地模拟', status: 'ACTIVE', source: 'TEST_GENERATOR', freshness: '', gatewayCount: 1, sensorCount: 2 }
const gateway: Gateway = { id: 'qa-gateway', nodeId: 'qa-node', stationCode: 'QA', code: 'ED1-QA', name: 'ED1 采集盒子（本地模拟）', serialNo: '', status: '正常', firmware: 'V1', lastSeen: '', source: 'TEST_GENERATOR' }
const template: SensorTemplate = { template_id: 'soil-qa', version: 1, source_ref: '本地模拟说明书', blocks: [{ block_id: 'soil', function: 3, start: 0, count: 2 }], outputs: [
  { channel_key: 'temperature', metric_code: 41301, unit: '℃', block_id: 'soil', register_offset: 0, data_type: 'u16', byte_order: 'AB', scale: 0.1, offset: 0, reject_negative: false },
  { channel_key: 'moisture', metric_code: 41302, unit: '%VWC', block_id: 'soil', register_offset: 1, data_type: 'u16', byte_order: 'AB', scale: 0.1, offset: 0, reject_negative: false },
] }
const desired: CollectionConfig = { node_id: 'qa-node', buses: [{ bus_id: 'rs485-1', baudrate: 9600, data_bits: 8, parity: 'N', stop_bits: 1 }], devices: [{ asset_id: 'probe-1', point_id: 'point-1', bus_id: 'rs485-1', modbus_address: 1, interval_seconds: 30, enabled: true, template, channels: template.outputs.map((o, i) => ({ channel_id: `channel-${i}`, channel_key: o.channel_key, binding_revision: 1, enabled: true })) }] }
Object.assign(adminApi, { mode: 'api', read: async (path: string) => {
  if (path.includes('/configuration')) return { node_id: desired.node_id, desired_revision: 6, reported_revision: 5, sync_status: 'WAITING_DEVICE', binding_current: true, payload: JSON.stringify({ schema: 'HH-CONFIG-v1', revision: 6, ...desired }) }
  if (path.includes('sensor-model-templates')) return { published: [{ organization_id: 'qa-org', manufacturer: '示例厂家', model_name: '土壤温湿度探头', template }], drafts: [] }
  if (path.includes('measurement-points')) return [{ point_id: 'point-1', name: '一号棚东侧' }, { point_id: 'point-2', name: '二号棚入口' }]
  if (path.includes('channel-telemetry')) return template.outputs.map((o, i) => ({ channel_id: `channel-${i}`, point_id: 'point-1', asset_id: 'probe-1', value: i ? 42.5 : 28.6, unit: o.unit, observed_at_ms: Date.now(), quality: 'SUSPECT', calibration_state: 'UNVERIFIED', config_revision: 5, binding_revision: 1 }))
  if (path.includes('sensor-document')) return []
  if (path.includes('runtime-status')) return { channels: [], queue_pending: 0, reported_at: new Date().toISOString() }
  if (path.includes('gateway-app-releases')) return [{ version: '2.0.1', target_hardware: 'ED1-V1' }]
  if (path.includes('application-state')) return { deployment_version: 2, deployment_id: 'qa-deployment', active_version: '2.0.0', previous_version: '1.9.0', desired_version: '2.0.0', status: 'HEALTHY', capability_ready: true, hardware: 'ED1-V1', vendor_firmware: '1.0.9', launcher_version: '1.0.0', local_health: 'HEALTHY', cloud_confirmation: false }
  throw new Error('LOCAL_QA_ROUTE_UNAVAILABLE')
}, mutate: async () => { throw new Error('本地界面验收禁止提交') } })
function Preview() {
  const [tab, setTab] = useState('configuration')
  return <main><p className="boundary-note">本地界面验收：全部为模拟资料，不连接云端或真实盒子。</p><div className="mutation-footer"><button className="secondary" onClick={() => setTab('configuration')}>采集配置页面</button><button className="secondary" onClick={() => setTab('templates')}>型号模板页面</button><button className="secondary" onClick={() => setTab('upgrades')}>采集升级页面</button></div>{tab === 'configuration' ? <SensorConfigurationWorkspace station={station} gateways={[gateway]} roles={['PLATFORM_SUPER_ADMIN']} /> : tab === 'upgrades' ? <GatewayApplicationWorkspace station={station} gateways={[gateway]} roles={['PLATFORM_SUPER_ADMIN']} /> : <SensorTemplateWorkspace station={station} roles={['PLATFORM_SUPER_ADMIN']} metrics={[{ code: '41301', name: '土壤温度', unit: '℃', version: '2.1', status: '生效', source: 'TEST_GENERATOR' }, { code: '41302', name: '土壤湿度', unit: '%VWC', version: '2.1', status: '生效', source: 'TEST_GENERATOR' }]} />}</main>
}
createRoot(document.getElementById('root')!).render(<Preview />)
