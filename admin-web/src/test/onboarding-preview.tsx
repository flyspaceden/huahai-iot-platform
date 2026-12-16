// Local-only UI fixture. This entry is not in the production build. No cloud,
// model provider or physical gateway request can leave this mock API boundary.
import { createRoot } from 'react-dom/client'
import { adminApi } from '../api'
import SensorOnboardingWorkspace from '../SensorOnboardingWorkspace'
import type { CollectionConfig, Reading } from '../SensorConfigurationWorkspace'
import type { Draft } from '../SensorTemplateWorkspace'
import type { Station, Gateway, ProtocolMetric } from '../types'
import '../styles.css'
if (!import.meta.env.DEV || !['127.0.0.1', 'localhost'].includes(location.hostname)) throw new Error('LOCAL_QA_ONLY')
const station: Station = { id: 'qa-station', organizationId: 'qa-org', code: 'QA', name: '示例基地（本地模拟）', organization: '华海', status: 'ACTIVE', source: 'TEST_GENERATOR', freshness: '', gatewayCount: 1, sensorCount: 0 }
const gateway: Gateway = { id: 'qa-gateway', stationCode: 'QA', code: 'QA-ED1', name: '示例 ED1-V2（本地模拟）', serialNo: '', status: '正常', firmware: '1.1.1', lastSeen: '', source: 'TEST_GENERATOR' }
const metrics: ProtocolMetric[] = [{ code: '41101', name: '空气温度', unit: '℃', version: '2.1', status: '生效', source: 'TEST_GENERATOR' }, { code: '41102', name: '相对湿度', unit: '%', version: '2.1', status: '生效', source: 'TEST_GENERATOR' }]
const template = { template_id: 'qa-air', version: 1, source_ref: '本地模拟说明书', blocks: [{ block_id: 'air', function: 3, start: 0, count: 2 }], outputs: metrics.map((metric, index) => ({ channel_key: `air-${index}`, metric_code: Number(metric.code), unit: metric.unit, block_id: 'air', register_offset: index, data_type: 'u16', byte_order: 'AB', scale: 0.1, offset: 0, reject_negative: false })) }
let draft: Draft = { draft_id: 'qa-draft', template_id: template.template_id, revision: 1, status: 'DRAFT', organization_id: 'qa-org', manufacturer: '示例厂家（本地模拟）', model_name: '空气温湿度探头', source_ref: template.source_ref, description: '', candidate: template, unresolved_issues: [], evidence: [], sample_frames: [{ sample_id: 'sample-air', block_id: 'air', raw_hex: '0103040112022adb75' }], sample_preview: [{ status: 'DECODED', values: { 'air-0': 27.4, 'air-1': 55.4 } }] }
const model = { organization_id: 'qa-org', manufacturer: draft.manufacturer, model_name: draft.model_name, template }
let config: CollectionConfig = { node_id: 'qa-node', buses: [{ bus_id: 'rs485-1', baudrate: 9600, data_bits: 8, parity: 'N', stop_bits: 1 }], devices: [] }
let revision = 0, applied = false, postSaveReads = 0
const points = [{ point_id: 'qa-point', name: '一号棚东侧' }]
const mockSensorApi = () => Object.assign(adminApi, { mode: 'api', read: async (path: string) => {
  if (path.includes('/drafts/')) return draft
  if (path.includes('sensor-model-templates')) return { published: [model], drafts: draft.status === 'DRAFT' ? [draft] : [] }
  if (path.endsWith('/configuration')) { if (revision && ++postSaveReads > 1) applied = true; return { desired_revision: revision, reported_revision: applied ? revision : null, sync_status: applied ? 'APPLIED' : revision ? 'WAITING_DEVICE' : 'NOT_CONFIGURED', node_id: config.node_id, binding_current: true, payload: JSON.stringify(config) } }
  if (path.includes('measurement-points')) return points
  if (path.includes('channel-telemetry')) return applied ? config.devices.flatMap(device => device.channels.map((c, index): Reading => ({ channel_id: c.channel_id, point_id: device.point_id, asset_id: device.asset_id, value: index ? 55.4 : 27.4, unit: metrics[index].unit, observed_at_ms: Date.now(), quality: 'SUSPECT', calibration_state: 'UNVERIFIED', config_revision: revision, binding_revision: c.binding_revision }))) : []
  if (path.includes('runtime-status')) return { app_version: '1.1.1', reported_at: new Date().toISOString(), channels: [], clock_valid: true, queue_pending: 0 }
  if (path.includes('sensor-documents') || path.includes('sensor-document-batches')) return []
  throw new Error('LOCAL_QA_ROUTE_UNAVAILABLE')
}, mutate: async (path: string, _method: string, body: Record<string, unknown>) => {
  if (path.endsWith('/configuration/preview')) return { added: ['qa-probe'], changed: [], removed: [] }
  if (path.endsWith('/configuration')) { config = body.desired as CollectionConfig; revision++; return { desired_revision: revision } }
  if (path === '/measurement-points') { const point = { point_id: crypto.randomUUID(), name: String(body.name) }; points.push(point); return point }
  if (path.endsWith('/publish')) { draft = { ...draft, status: 'PUBLISHED' }; return { template_id: template.template_id, version: template.version } }
  if (path.includes('/drafts/')) { draft = { ...draft, ...body, revision: draft.revision + 1 } as Draft; return draft }
  throw new Error('LOCAL_QA_MUTATION_NOT_IMPLEMENTED')
} })
const root = createRoot(document.getElementById('root')!)
// ?box=ED1 / ?box=ED2 看加盒子向导；接口仍走 adminApi 原来的实现，由样张自己的假 fetch 回答
if (new URLSearchParams(location.search).has('box')) { const { default: BoxInstallPreview } = await import('./box-install-preview'); root.render(<BoxInstallPreview />) }
else {
  mockSensorApi()
  root.render(<main style={{ maxWidth: 1120, margin: '24px auto', padding: '0 16px' }}><p className="boundary-note">本地界面验收 · 全部为模拟资料，不连接云端、模型服务或真实盒子。</p><SensorOnboardingWorkspace station={station} gateways={[gateway]} metrics={metrics} roles={['PLATFORM_SUPER_ADMIN']} /></main>)
}
