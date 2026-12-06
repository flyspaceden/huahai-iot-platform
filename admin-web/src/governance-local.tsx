// 仅本机开发样张：用超长中文名称/备注、大量行的假数据渲染 12d 迁移的页面，供 layout_audit 版面审计。
// 访问 governance-local.html?view=approvals|advice|corrections|protocol|telemetry|pond-telemetry。不进入生产构建。
// 样式顺序与 main.tsx 相同：设计令牌 → 现有全局样式 → 全局兜底 → 基础组件。
import './design/tokens.css'
import './styles.css'
import './admin-responsive.css'
import './design/base.css'
import './design/components.css'
import { StrictMode, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { adminApi } from './api'
import { AdminPondContext, type AdminPondValue } from './AdminPondContext'
import ApprovalWorkspace from './ApprovalWorkspace'
import { ReviewWorkspace } from './ReviewWorkspace'
import ProtocolWorkspace from './ProtocolWorkspace'
import TelemetryExplorer from './TelemetryExplorer'
import PondTelemetryExplorer from './PondTelemetryExplorer'
import { AdvicePage, CorrectionPage, InspectionPage, IngressPage, ProtocolPage } from './GovernancePages'
import type { AdminSnapshot } from './types'

const uid = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const NOTE = '下午投喂时发现塘边增氧机二号叶轮有异响，已通知维修班，投喂量比计划少了约百分之十五，请夜班继续观察溶氧变化并及时记录。'
const LONG_STATION = '永兴基地东区高位养殖区（含三号育苗车间与循环水处理站）'
const LONG_POND = '永兴基地东区三号高位养殖塘（南美白对虾标粗池，2026 年春季第二批）'
const iso = (m: number) => new Date(Date.now() - m * 60_000).toISOString()
const statusRaw = ['PENDING_REVIEW', 'APPROVED', 'REJECTED', 'APPLIED', 'DRAFT', 'EXPIRED']
const N = 36

const stations = [{ id: uid(11), code: 'YX-E', name: LONG_STATION, organizationId: uid(1), status: 'ACTIVE', source: 'DEVICE' }]
const approvals = Array.from({ length: N }, (_, i) => ({
  id: `req-${String(i).padStart(4, '0')}`, type: '设备变更', action: ['gateway.activate', 'inspection.finalize', 'iam.role.assign', 'batch.cancel', 'sensor.calibrate'][i % 5],
  target: `${LONG_STATION}第${i + 1}号网关`, objectId: `obj-${i}`, applicant: i % 2 ? '示例负责人（东区高位池夜班负责人兼设备维护）' : '陈小红', submittedAt: iso(i * 30), policy: '双人审批',
  status: '待审批', rawStatus: statusRaw[i % statusRaw.length], source: 'DEVICE',
}))
const advice = Array.from({ length: N }, (_, i) => ({ id: `adv-${i}`, title: `${LONG_POND}溶氧偏低预警后的增氧机开启建议（第${i + 1}条，建议提前三十分钟开启二号叶轮增氧机）`, stationCode: 'YX-E', generatedBy: 'AI', validUntil: iso(-60), reviewStatus: '待审批', rawStatus: statusRaw[i % 3], source: 'AI_DERIVED', evidence: [] }))
const corrections = Array.from({ length: N }, (_, i) => ({ id: `cor-${i}`, stationCode: 'YX-E', telemetryId: `tel-${i}`, originalValue: `${5 + i / 10} mg/L（传感器二号探头异常高值）`, proposedValue: `${4 + i / 10} mg/L`, reason: NOTE, applicant: '陈小红', status: '待审批', rawStatus: statusRaw[i % 3], source: 'MANUAL' }))
const metrics = Array.from({ length: N }, (_, i) => ({ code: String(41200 + i), name: `溶解氧饱和度（东区高位池循环水处理站出水端在线分析仪二号通道第${i + 1}号）`, unit: i % 4 ? 'mg/L' : '', version: '2.1', status: '生效', source: 'MANUAL', versionNumber: 1 }))
const protocolChanges = Array.from({ length: N }, (_, i) => ({ id: `mcr-${i}`, title: `修改指标 41${200 + i}：${'兼容性说明很长'.repeat(6)}`, fromVersion: '1', toVersion: '2', status: '待审批', rawStatus: statusRaw[i % 3], source: 'MANUAL' }))

const data = {
  stations, organizations: [{ id: uid(1), name: '阳江永兴水产养殖专业合作社（东区高位池与育苗车间联合运营公司）' }], gateways: [], sensors: [], batches: [],
  identityUsers: [{ id: uid(5), name: '示例负责人（东区高位池夜班负责人兼设备维护）' }], approvals, advice, telemetryCorrections: corrections, feedingPlans: [], protocolMetrics: metrics, protocolChanges,
  moduleAvailability: { approvals: true, advice: true, corrections: true, protocol: true, telemetry: true },
} as unknown as AdminSnapshot

const telemetryRows = Array.from({ length: 24 }, (_, i) => ({
  station_id: uid(11), unit_id: uid(31), gateway_id: uid(60 + i), channel_id: uid(80 + i), point_id: uid(100 + i), physical_asset_id: uid(120 + i), asset_id: null, metric_code: 41200 + (i % N), unit: 'mg/L',
  point_name: `${LONG_POND}西南角深水区二号溶氧探头`, name: '溶解氧', observed_at: iso(i), original: { value_text: String(5.5 + i / 10), source_type: 'DEVICE' }, effective_overlay: i % 5 === 0 ? { display_value: '5.0' } : null,
}))
const legacyTelemetry = Array.from({ length: 45 }, (_, i) => ({ id: `t-${i}`, stationCode: 'YX-E', sensorCode: `SN-${i}`, pointName: `${LONG_POND}西南角深水区二号溶氧探头`, busId: 'RS485-1', modbusAddress: i + 1, metric: '溶解氧', metricCode: 41200, value: `${5.5 + i / 10} mg/L`, observedAt: iso(i), kind: '实时', source: 'DEVICE', gatewayId: uid(60 + (i % 3)), channelId: uid(80 + i) }))
const inspections = Array.from({ length: N }, (_, i) => ({ id: `insp-${String(i).padStart(4, '0')}-0000-4000-8000-000000000001`, stationCode: 'YX-E', batchId: uid(400 + i), item: `水质检测与药物残留联合检测（东区高位池第${i + 1}批南美白对虾出池前抽检）`, status: ['待复核', '已定稿', '未通过', '结论不确定', '已取消', '已隔离'][i % 6], rawStatus: 'PENDING_REVIEW', attachment: i % 3 ? `检测报告-${LONG_POND}-第${i + 1}号.pdf` : '尚未上传报告文件', quarantine: ['扫描通过', '隔离中', '已拒绝'][i % 3], source: 'LAB' }))
const ingressRows = Array.from({ length: 20 }, (_, i) => ({ message_id: uid(700 + i), station_id: uid(11), station_code: 'YX-E', gateway_code: `GW-${LONG_STATION}-${i + 1}`, received_at: iso(i), status: ['PROCESSED', 'REJECTED', 'RETRY', 'RECEIVED'][i % 4], reason_code: i % 4 === 1 ? 'MQTT_PAYLOAD_SIGNATURE_MISMATCH_FOR_UNREGISTERED_GATEWAY_NODE' : 'OK', scope_binding: 'BOUND', source: 'DEVICE' }))
const detailFor = (path: string) => {
  const id = decodeURIComponent(path.split('?')[0].split('/').pop() ?? '')
  if (path.startsWith('/change-requests/')) return { request_id: id, action: 'iam.access.maintain', object_id: uid(5), object_type: 'admin_user_access', status: 'PENDING_REVIEW', payload: { operation: 'REPLACE_SCOPES', reason: NOTE, scope: LONG_STATION }, payload_hash: 'a'.repeat(64), created_by: uid(5), expires_at: new Date(Date.now() + 86400_000).toISOString(), version: 2, reviews: [{ reviewer_id: uid(5), decision: 'APPROVE', reviewed_at: iso(5) }] }
  if (path.startsWith('/decision-advice/')) return { advice_id: id, version: 1, title: advice[0].title, content: NOTE.repeat(3), review_status: 'PENDING_REVIEW', evidence_set_hash: 'b'.repeat(64), evidence: [{ source_type: 'DEVICE', value: '4.2', unit: 'mg/L', observed_at: iso(3) }] }
  if (path.startsWith('/telemetry-corrections/')) return { correction_id: id, version: 1, status: 'PENDING_REVIEW', original_value: '5.5', corrected_value: '5.0', reason: NOTE, payload_hash: 'a'.repeat(64), target_object_hash: 'b'.repeat(64), scope_hash: 'c'.repeat(64), submitted_leaf_hash: 'd'.repeat(64) }
  return undefined
}
const version = (n: number) => ({ code: 41200, version_no: n, effective: true, direction_domain: 'DISPLAY', name: metrics[0].name, unit: 'mg/L', value_type: 'NUMBER', recommended_interval_seconds: 60, display_interval_seconds: 30, valid_min: 0, valid_max: 20, allowed_station_types: ['AQUACULTURE'], registry_status: 'ACTIVE', protocol_version: '2.1', metadata: { note: NOTE }, source_document_ref: '权威协议文档第三章第二节' + '很长的引用'.repeat(8), compatibility_plan: NOTE })
const patch = adminApi as unknown as Record<string, unknown>
patch.mode = new URLSearchParams(window.location.search).get('view') === 'telemetry' ? 'demo' : 'api'
patch.read = async (path: string) => {
  if (path.startsWith('/telemetry/latest')) return telemetryRows
  if (path.startsWith('/telemetry/channels')) return { items: telemetryRows.slice(0, 6).map(({ station_id, unit_id, observed_at, original, effective_overlay, ...channel }) => ({ ...channel, first_observed_at: iso(60), last_observed_at: iso(1), source_types: ['DEVICE'] })), complete: true, read_only: true }
  if (path.startsWith('/metrics/')) return [version(1)]
  if (path.startsWith('/metric-change-requests/')) return { request_id: 'mcr-0', action: 'CHANGE', code: 41200, status: 'PENDING_REVIEW', version: 1, base_version: 1, payload_hash: 'a'.repeat(64), object_hash: 'b'.repeat(64), scope_hash: 'c'.repeat(64), proposed_version: version(2) }
  return detailFor(path)
}
patch.readPage = async (path: string) => path.startsWith('/ingest/messages') ? ({ data: ingressRows, nextCursor: 'next' }) : ({ data: telemetryRows.slice(0, 20), nextCursor: null })
patch.mutate = async () => ({})

const pond = { unit: { unit_id: uid(31), station_id: uid(11), organization_id: uid(1), code: 'YX-E-03', name: LONG_POND, status: 'ACTIVE' }, station: stations[0], gateways: [], gatewaysLoading: false, gatewaysError: '', canWrite: true, scope: {}, scopeKey: 'k', isCurrent: () => true, refresh() {}, invalidate() {} } as unknown as AdminPondValue
const roles = ['PLATFORM_SUPER_ADMIN']

function Page() {
  const view = new URLSearchParams(window.location.search).get('view') ?? 'approvals'
  const [, bump] = useState(0)
  const refresh = () => bump(n => n + 1)
  return <AdminPondContext.Provider value={pond}>
    {view === 'approvals' && <ApprovalWorkspace data={data} roles={roles} onRefresh={refresh} />}
    {view === 'advice' && <ReviewWorkspace kind="advice" data={data} roles={roles} onRefresh={refresh} />}
    {view === 'corrections' && <ReviewWorkspace kind="corrections" data={data} roles={roles} onRefresh={refresh} />}
    {view === 'protocol' && <ProtocolWorkspace data={data} roles={roles} onRefresh={refresh} />}
    {view === 'telemetry' && <TelemetryExplorer stations={stations as never} telemetry={legacyTelemetry as never} metrics={metrics as never} currentStationCode="YX-E" />}
    {view === 'inspections' && <InspectionPage records={inspections as never} roles={['PLATFORM_SUPER_ADMIN']} onRefresh={refresh} onDetail={() => {}} />}
    {view === 'ingress' && <IngressPage stationId={uid(11)} messages={[]} onDetail={() => {}} />}
    {view === 'advice-demo' && <AdvicePage advice={advice as never} roles={roles} onRefresh={refresh} onDetail={() => {}} />}
    {view === 'corrections-demo' && <CorrectionPage corrections={corrections as never} roles={roles} onRefresh={refresh} onDetail={() => {}} />}
    {view === 'protocol-demo' && <ProtocolPage metrics={metrics as never} changes={protocolChanges as never} roles={roles} onRefresh={refresh} onDetail={() => {}} />}
    {view === 'pond-telemetry' && <PondTelemetryExplorer station={stations[0] as never} metrics={metrics as never} />}
  </AdminPondContext.Provider>
}
createRoot(document.getElementById('root')!).render(<StrictMode><div className="admin-app" style={{ maxWidth: 1440, margin: '0 auto', padding: 24 }}><Page /></div></StrictMode>)
