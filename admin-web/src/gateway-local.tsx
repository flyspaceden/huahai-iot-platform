// 样式顺序与 main.tsx 相同：设计令牌 → 现有全局样式 → 全局兜底 → 基础组件 → 页面样式。
import './design/tokens.css'
import './styles.css'
import './admin-responsive.css'
import './design/base.css'
import './design/components.css'
import { StrictMode, type ReactNode } from 'react'
import { createRoot } from 'react-dom/client'
import type { AdminSnapshot, Station, Gateway, AuthenticatedUser, ProtocolMetric } from './types'
import { AssetWorkspace } from './AssetWorkspace'
import MqttWorkspace from './MqttWorkspace'
import GatewayApplicationWorkspace from './GatewayApplicationWorkspace'
import SensorInventoryWorkspace from './SensorInventoryWorkspace'
import SensorConfigurationWorkspace from './SensorConfigurationWorkspace'
import SensorOnboardingWorkspace from './SensorOnboardingWorkspace'
import GatewayOnboardingWorkspace from './GatewayOnboardingWorkspace'
import GatewayOnboardingPortal from './GatewayOnboardingPortal'
import { TemplateEditor } from './SensorTemplateWorkspace'
import { AdminPondScope } from './AdminPondContext'
import LocalShell from './test/LocalShell'
import type { AdminPage } from './AdminSidebar'
import AddProbeGuide from './deviceBoard/AddProbeGuide'
import SensorReadProbe from './SensorReadProbe'

// 仅本机开发样张（vite dev，VITE_ADMIN_MODE=api，浏览器端 fetch 假数据，不连任何服务）：
// 用大量行、超长中文名称/地址/备注、超长序列号、混合状态检查 12b 各页版面。
const L = (n: number) => `阳江沿海超长名称水产养殖示范基地第${n}生产片区东南角备用塘口与设备机房`
const id = (kind: number, n: number) => `a1b2c3d4-${String(kind).padStart(4, '0')}-4000-8000-${String(n).padStart(12, '0')}`
const ORG = id(1, 1), ST = id(2, 1), UNIT = id(3, 1), N = 40
const SN = (n: number) => `SN-${n}-` + '0123456789ABCDEF'.repeat(3)
const api = (path: string, query: URLSearchParams): unknown => {
  const m = (re: RegExp) => path.match(re)
  if (path === '/ponds') return { station_id: ST, has_more: false, read_only: true, items: [1, 2, 3].map(n => ({ unit_id: id(3, n), station_id: ST, organization_id: ORG, code: String(n), name: `${n}号塘 ${L(n)}`, status: n === 3 ? 'INACTIVE' : 'ACTIVE' })) }
  if (m(/^\/ponds\/[^/]+\/gateways$/)) { const op = query.get('operation'), act = op === 'gateways' ? 'gateway.read' : op === 'sensor_create' ? 'sensor.create' : 'sensor.read'; return { operation: act, minimal_relation: act !== 'gateway.read', unit_id: m(/^\/ponds\/([^/]+)/)![1], has_more: false, read_only: true, items: gateways().map(g => ({ gateway_id: g.id, unit_id: m(/^\/ponds\/([^/]+)/)![1], station_id: ST, assignment_basis: 'ACTUAL_DEPLOYMENT', ...(act === 'gateway.read' ? { assignment_state: 'HAS_DATA' } : {}), control_eligible: false, node_id: g.nodeId, gateway_code: g.code, display_name: g.name, serial_no: g.serialNo, firmware_version: '2.1.6', auth_status: 'ACTIVE', version: 3, source_type: 'DEVICE' })) } }
  if (path === '/stations') return stations().map(s => ({ station_id: s.id, station_code: s.code, name: s.name, organization_id: s.organizationId, status: s.status, province: '广东省', city: '阳江市', district: '江城区', address_detail: L(1) + '道路与门牌号很长很长的详细地址' }))
  if (path === '/metrics') return metrics.map(x => ({ code: x.code, name: x.name, unit: x.unit, protocol_version: '1', registry_status: 'ACTIVE' }))
  if (m(/^\/mqtt\/stations\//)) return { unit_id: UNIT, actions: { request: true, review: true }, deployment_ready: true, endpoint: { host: 'mqtt.' + 'very-long-host-name.'.repeat(4) + 'example.com', port: 8883, tls: true }, direct_management: false,
    identities: gateways().map((g, n) => ({ gateway_id: g.id, gateway_code: g.code, node_id: 'node-' + '0123456789abcdef'.repeat(3) + n, status: ['ACTIVE', 'REVOKED', 'PENDING'][n % 3], sync_status: ['SYNCED', 'FAILED', 'NOT_CONFIGURED'][n % 3], credential_version: n + 1, expires_at: '2027-01-01T00:00:00Z', last_sync_error: n % 3 === 1 ? 'x' : null, latest_received_at: '2026-11-18T01:00:00Z', latest_stored_at: '2026-11-18T01:00:05Z' })),
    requests: Array.from({ length: 12 }, (_, n) => ({ id: id(9, n + 1), gateway_id: gateways()[n % 6].id, action: ['ENROLL', 'ROTATE', 'REVOKE'][n % 3], status: ['PENDING_REVIEW', 'APPROVED', 'REJECTED'][n % 3], created_at: '2026-11-1' + (n % 9) + 'T01:00:00Z', version: 1, can_review: n % 2 === 0, can_cancel: n % 2 === 1, migration_phase: n % 4 === 0 ? 'WAITING_DEVICE' : null })) }
  // 现场接探头样张：config=empty 新盒子还没有任何采集配置；diag=ok/silent/offline 配置已生效（可当场读），其余为待同步
  if (m(/\/configuration$/)) return page.get('config') === 'empty' ? { desired_revision: 0, reported_revision: null, sync_status: 'NOT_CONFIGURED', node_id: 'node-1', binding_current: true, payload: null }
    : ['ok', 'silent', 'offline', 'boxsilent'].includes(page.get('diag') ?? '') ? { desired_revision: 7, reported_revision: 7, sync_status: 'APPLIED', node_id: 'node-1', binding_current: true, payload: JSON.stringify(config(m(/^\/gateways\/([^/]+)/)![1])) }
    : { desired_revision: 7, reported_revision: 6, sync_status: 'WAITING_DEVICE', node_id: 'node-1', binding_current: true, payload: JSON.stringify(config(m(/^\/gateways\/([^/]+)/)![1])) }
  if (m(/\/diagnostic-reads\/[^/]+\/preview$/)) return { values: { ch0: 7.123456, ch1: 8.5, ch2: 12.25 } }
  if (m(/\/diagnostic-reads\/[^/]+$/)) { const d = page.get('diag'); return { request_id: id(15, 1), status: d === 'ok' ? 'OK' : d === 'offline' ? 'EXPIRED' : 'FAILED', raw_frame_hex: d === 'ok' ? '0103' + '10' + '40e3f0e140080000414400000000'.repeat(1) + 'abcd' : null, error_code: d === 'silent' ? 'SENSOR_RESPONSE_TIMEOUT' : null, observed_at_ms: Date.now() } }
  if (m(/\/diagnostic-reads$/)) return { request_id: id(15, 1), status: 'PENDING' }
  // 写操作前的会话引导（样张里只给一个本机用的假令牌）
  if (path === '/auth/session/bootstrap') return { csrf_token: 'local-sample' }
  if (m(/\/channel-telemetry$/)) return readings()
  if (m(/\/runtime-status$/)) return { app_version: '1.2.3', queue_pending: 0, clock_valid: true, reported_at: page.get('diag') && page.get('diag') !== 'boxsilent' ? new Date().toISOString() : '2026-11-18T01:00:00Z', channels: devices().flatMap(d => d.channels.map((c, k) => ({ channel_id: c.channel_id, status: ['OK', 'TIMEOUT', 'READ_ERROR'][k % 3], reported_at: '2026-11-18T01:00:00Z' }))) }
  if (m(/\/channel-calibrations$/)) return []
  if (path === '/sensor-model-templates') return { published: models(), drafts: Array.from({ length: 4 }, (_, n) => ({ draft_id: id(7, n + 1), organization_id: ORG, manufacturer: '超长厂家名称' + L(n), model_name: '超长型号名称' + L(n), status: 'DRAFT', unresolved_issues: ['量程待确认：' + L(n)] })) }
  if (path === '/measurement-points') return Array.from({ length: 12 }, (_, n) => ({ point_id: id(5, n + 1), name: `测点${n + 1} ${L(n)}`, unit_id: UNIT }))
  if (path === '/gateway-app-releases') return Array.from({ length: 6 }, (_, n) => ({ version: `1.${n}.0-超长版本说明`, target_hardware: 'ED1-V2-4G-' + 'X'.repeat(30), package_sha256: 'a'.repeat(64), registered_at: '2026-11-01T00:00:00Z' }))
  if (m(/\/application-state$/)) return { deployment_version: 2, deployment_id: id(8, 1), status: 'HEALTHY', active_version: '1.1.0-超长版本说明', previous_version: '1.0.0', desired_version: '1.1.0', local_health: 'OK', cloud_confirmation: true, capability_ready: true, hardware: 'ED1-V2', vendor_firmware: '2.1.6', launcher_version: '0.9' }
  if (path === '/gateway-onboardings') return Array.from({ length: query.get('initial') ? 0 : 15 }, (_, n) => ({ initial_access: false, unit_id: UNIT, control_eligible: false, assignment_basis: 'ACTUAL_DEPLOYMENT', id: id(6, n + 1), gateway_id: gateways()[n % 6].id, station_id: ST, phase: ['DRAFT', 'DETECTED', 'WAITING_DEVICE', 'READY', 'CANCELLED'][n % 5], version: 1, name: `接入网关${n + 1} ${L(n)}`, install_position: '塘边设备柜' + L(n), error_code: null, ready_at: null }))
  if (path === '/gateway-install-bundles') return [{ bundle_id: id(4, 1), hardware: 'ED1-V2', vendor_firmware: '2.1.6', version: '1.0.0' }]
  throw Object.assign(new Error('no fixture ' + path), { status: 404 })
}
const metrics: ProtocolMetric[] = Array.from({ length: 10 }, (_, n) => ({ code: String(n + 1), name: `超长指标名称${n + 1}（用于检查下拉省略）`, unit: 'mg/L', version: '1', status: '生效', source: 'UNKNOWN' }) as ProtocolMetric)
const outputs = (n: number) => Array.from({ length: 3 }, (_, k) => ({ channel_key: `ch${k}`, metric_code: ((n + k) % 10) + 1, unit: 'mg/L', block_id: 'b1', register_offset: k * 2, data_type: 'f32', byte_order: 'ABCD', scale: 1, offset: 0, reject_negative: false }))
const template = (n: number) => ({ template_id: id(4, n + 1), version: 1, source_ref: '说明书第2页 ' + L(n), blocks: [{ block_id: 'b1', function: 3, start: 0, count: 8 }], outputs: outputs(n) })
const models = () => Array.from({ length: 8 }, (_, n) => ({ organization_id: ORG, manufacturer: '超长厂家' + L(n), model_name: '超长型号名称' + L(n), template: template(n) }))
const devices = () => Array.from({ length: 12 }, (_, n) => ({ asset_id: id(10, n + 1), point_id: id(5, (n % 12) + 1), bus_id: 'rs485-' + '1'.repeat(20), modbus_address: n + 1, interval_seconds: 60, enabled: n % 5 !== 4, template: template(n % 8), channels: outputs(n).map((o, k) => ({ channel_id: id(11, n * 10 + k + 1), channel_key: o.channel_key, binding_revision: 1, enabled: n % 5 !== 4 })) }))
const config = (_gw: string) => ({ node_id: 'node-1', buses: [{ bus_id: 'rs485-' + '1'.repeat(20), baudrate: 9600, data_bits: 8, parity: 'N', stop_bits: 1 }], devices: devices() })
const readings = () => devices().flatMap(d => d.channels.map((c, k) => ({ channel_id: c.channel_id, point_id: d.point_id, asset_id: d.asset_id, value: 7.123456 + k, unit: 'mg/L', observed_at_ms: Date.now() - k * 60000, quality: ['GOOD', 'SUSPECT'][k % 2], calibration_state: ['AUTO_CHECKED', 'UNVERIFIED'][k % 2], config_revision: 6, binding_revision: 1 })))
const gateways = (): Gateway[] => Array.from({ length: 6 }, (_, n) => ({ id: id(12, n + 1), stationId: ST, unitId: UNIT, nodeId: 'node-' + n, code: 'GW-' + '0123456789'.repeat(3) + n, name: `采集网关${n + 1} ${L(n)}`, stationCode: 'ST1', serialNo: SN(n), firmware: '2.1.6', lastSeen: '', status: '需关注', rawStatus: ['ACTIVE', 'QUARANTINED', 'PENDING'][n % 3], version: 3, source: 'DEVICE' }) as Gateway)
const stations = (): Station[] => Array.from({ length: N }, (_, n) => ({ id: n === 0 ? ST : id(2, n + 1), organizationId: ORG, code: 'ST' + (n + 1), name: L(n + 1), organization: '超长经营主体名称' + L(n), status: (['ACTIVE', 'INACTIVE', 'MAINTENANCE'] as const)[n % 3], source: 'ADMIN_MANAGED', freshness: '刚刚', version: 2, province: '广东省', city: '阳江市', district: '江城区', addressDetail: L(n) + '道路与门牌号很长很长的详细地址', stationType: 'AQUACULTURE' }) as Station)

const page = new URLSearchParams(window.location.search)
// 现场接探头样张的起点（只在本机样张里）：
// resume=1 本机留着上次加探头的进度（停在“接收数据”）→ 进来先问继续还是加一只新探头；
// check=1&diag=… 从设备中心“查看为什么没数据”点进来（带盒子与探头）；probe-check 单独看“检查连接”的提示
if (page.get('p') === 'add-probe' && page.get('resume')) {
  const gw = gateways()[0]
  localStorage.setItem(`hh-add-probe-guide:v2:${encodeURIComponent(id(13, 1))}:${encodeURIComponent(ORG)}`, JSON.stringify({ at: Date.now(), value: { stage: 'probes', at: Date.now(), probe: { step: 3, modelName: '超长型号名称' + L(0) },
    ctx: { base: { id: ST, code: 'ST1', name: L(1), organizationId: ORG, status: 'ACTIVE' }, unitId: UNIT, unitName: '1号塘 ' + L(1), gatewayId: gw.id, gatewayName: gw.name } } }))
  if (!page.get('boxrow')) window.history.replaceState(null, '', `?p=add-probe&resume=1&company_id=${ORG}`)
}
// 看原因的探头按总线 + 地址给（与设备中心一致）；diag=boxsilent 盒子很久没报告运行状态
if (page.get('p') === 'add-probe' && page.get('check')) window.history.replaceState(null, '', `?p=add-probe&diag=${page.get('diag') ?? 'ok'}&company_id=${ORG}&station_id=${ST}&unit_id=${UNIT}&gateway_id=${gateways()[0].id}&check=1&sensor_bus=${config('').buses[0].bus_id}&sensor_address=2`)
// boxrow=1：从设备中心盒子行“加探头”带盒子进来（本机还留着上次的进度）
if (page.get('p') === 'add-probe' && page.get('resume') && page.get('boxrow')) window.history.replaceState(null, '', `?p=add-probe&resume=1&boxrow=1&company_id=${ORG}&station_id=${ST}&unit_id=${UNIT}&gateway_id=${gateways()[1].id}`)
if (page.get('p') === 'probe-check') window.history.replaceState(null, '', `?p=probe-check&config=${page.get('config') ?? 'empty'}&station_id=${ST}&unit_id=${UNIT}`)
// 选串口样张：浏览器串口选择窗口一律当作“取消了”（NotFoundError），看排查清单
if (page.get('p') === 'portal-gateway' && window.isSecureContext) Object.defineProperty(navigator, 'serial', { configurable: true, value: { requestPort: () => Promise.reject(new DOMException('No port selected by the user.', 'NotFoundError')) } })

const realFetch = window.fetch.bind(window)
window.fetch = async (input, init) => {
  const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
  const prefix = '/api/iot/admin/v1'
  if (!url.startsWith(prefix)) return realFetch(input, init)
  const [path, q] = url.slice(prefix.length).split('?')
  try { return new Response(JSON.stringify({ data: api(path, new URLSearchParams(q ?? '')), trace_id: 't' }), { status: 200, headers: { 'Content-Type': 'application/json' } }) }
  catch { return new Response(JSON.stringify({ error: { reason_code: 'NOT_FOUND' } }), { status: 404, headers: { 'Content-Type': 'application/json' } }) }
}

const pages: Record<string, AdminPage> = { stations: 'stations', gateways: 'gateways', mqtt: 'mqtt', sensors: 'sensors', 'sensor-config': 'sensor-config', 'sensor-templates': 'sensor-templates', 'gateway-apps': 'gateway-apps', 'gateway-onboarding': 'gateway-onboarding' }
const station = stations()[0], roles = ['PLATFORM_SUPER_ADMIN'], noop = () => undefined
const user: AuthenticatedUser = { userId: id(13, 1), displayName: '超长显示名称' + L(1), roles }
const snapshot = { organizations: [{ id: ORG, name: '超长经营主体名称' }], stations: stations(), gateways: gateways(), sensors: [], batches: [], protocolMetrics: metrics } as unknown as AdminSnapshot
const draft = { draft_id: id(7, 1), revision: 2, status: 'DRAFT', template_id: id(4, 1), organization_id: ORG, manufacturer: '超长厂家' + L(1), model_name: '超长型号' + L(1), source_ref: L(1), description: L(1), candidate: template(1), unresolved_issues: ['量程待确认：' + L(1), '页码待核对：' + L(2)], evidence: Array.from({ length: 6 }, (_, n) => ({ evidence_id: id(14, n + 1), kind: 'TEXT', source_ref: L(n), sha256: 'b'.repeat(64), locator: '第' + n + '页', excerpt: '原文摘录很长很长很长很长很长很长很长很长很长很长很长很长很长很长很长很长很长很长' })), sample_frames: [{ sample_id: 's1', block_id: 'b1', raw_hex: '01 03 10 ' + '00 '.repeat(40) }] }

function Page() {
  const which = new URLSearchParams(window.location.search).get('p') ?? 'stations'
  if (which === 'portal-gateway') return <GatewayOnboardingPortal user={user} onLogout={async () => undefined} />
  if (which === 'add-probe') return <LocalShell page="add-probe" title="加探头"><AddProbeGuide user={user} /></LocalShell>
  const device = (op: 'gateways' | 'sensors' | 'gateway_create' | 'sensor_create', render: (g: Gateway[]) => ReactNode, loadGateways = true) => <AdminPondScope station={{ id: ST, code: 'ST1', name: station.name, organizationId: ORG, status: 'ACTIVE' }} account={user} operation={op} loadGateways={loadGateways}>{pond => pond.unit ? render(pond.gateways) : <p>请先选择塘口</p>}</AdminPondScope>
  if (which === 'probe-check') return <LocalShell page="add-probe" title="检查连接">{device('sensor_create', g => g[0] ? <SensorReadProbe block={template(0).blocks[0]} gateways={g} candidate={template(0)} metrics={metrics} connection={{ gatewayId: g[0].id!, busId: config('').buses[0].bus_id, address: 3 }} onStart={noop} /> : <p>没有盒子</p>)}</LocalShell>
  return <LocalShell page={pages[which] ?? 'stations'} title={which}>
    {which === 'stations' && <AssetWorkspace kind="stations" data={snapshot} roles={roles} onRefresh={noop} />}
    {which === 'gateways' && <AssetWorkspace kind="gateways" data={snapshot} roles={roles} onRefresh={noop} maintenance={() => <p>维护</p>} />}
    {which === 'mqtt' && device('gateways', g => <MqttWorkspace station={station} gateways={g} roles={roles} />)}
    {which === 'sensors' && device('sensors', g => <SensorInventoryWorkspace station={station} data={{ ...snapshot, gateways: g }} roles={roles} onRefresh={noop} />)}
    {which === 'sensor-config' && device('sensors', g => <SensorConfigurationWorkspace station={station} gateways={g} roles={roles} metrics={metrics} />)}
    {which === 'sensor-templates' && device('sensor_create', g => <SensorOnboardingWorkspace accountId={user.userId} station={station} gateways={g} roles={roles} metrics={metrics} />)}
    {which === 'gateway-apps' && device('gateways', g => <GatewayApplicationWorkspace station={station} gateways={g} roles={roles} />)}
    {which === 'gateway-onboarding' && device('gateway_create', () => <GatewayOnboardingWorkspace accountId={user.userId} station={station} roles={roles} onReady={noop} />, false)}
    {which === 'template-editor' && <TemplateEditor inline organizationId={ORG} metrics={metrics} gateways={gateways()} draft={draft as never} onClose={noop} onDone={noop} onPublished={noop} />}
  </LocalShell>
}
createRoot(document.getElementById('root')!).render(<StrictMode><Page /></StrictMode>)
