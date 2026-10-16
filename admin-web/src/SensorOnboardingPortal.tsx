import { PermissionContext } from './PermissionContext'
import { companyFunctionAccess } from './functionPermissions'
import { useEffect, useState } from 'react'
import { readAuthorizedCollection } from './api/http'
import SensorOnboardingWorkspace from './SensorOnboardingWorkspace'
import AdminSidebar from './AdminSidebar'
import type { AuthenticatedUser, Gateway, ProtocolMetric, SourceType, Station } from './types'

type Row = Record<string, unknown>
const text = (value: unknown) => typeof value === 'string' ? value : typeof value === 'number' ? String(value) : ''
const source = (value: unknown): SourceType => ['DEVICE', 'TEST_GENERATOR', 'MANUAL', 'LAB', 'AI_DERIVED', 'ADMIN_MANAGED', 'LEGACY_IMPORT'].includes(text(value)) ? value as SourceType : 'UNKNOWN'

/** Authenticated lightweight entry. Unrelated history, audit, system health or
 * bulk latest-telemetry reads must never prevent commissioning a sensor. */
export default function SensorOnboardingPortal({ user, onLogout }: { user: AuthenticatedUser; onLogout: () => Promise<void> }) {
  const [stations, setStations] = useState<Station[]>([])
  const [selectedId, setSelectedId] = useState('')
  const [gateways, setGateways] = useState<Gateway[]>([])
  const [metrics, setMetrics] = useState<ProtocolMetric[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  useEffect(() => {
    let active = true
    setLoading(true); setError(''); setStations([]); setGateways([]); setMetrics([])
    void Promise.all([readAuthorizedCollection<Row>('/stations'), readAuthorizedCollection<Row>('/gateways'), readAuthorizedCollection<Row>('/metrics')]).then(([s, g, m]) => {
      if (!active) return
      const values: Station[] = s.filter(row => text(row.station_id) && text(row.station_code) && text(row.organization_id)).map(row => ({ id: text(row.station_id), code: text(row.station_code), organizationId: text(row.organization_id), name: text(row.name), organization: '', status: row.status === 'ACTIVE' ? 'ACTIVE' : row.status === 'MAINTENANCE' ? 'MAINTENANCE' : 'INACTIVE', source: source(row.source_type), freshness: '', gatewayCount: Number(row.gateway_count ?? 0), sensorCount: Number(row.sensor_count ?? 0) }))
      const requested = new URLSearchParams(window.location.search).get('station_id')
      setStations(values); setSelectedId(prior => values.some(s => s.id === prior) ? prior : requested ? values.some(s => s.id === requested) ? requested : '' : values.length === 1 ? values[0].id! : '')
      setGateways(g.filter(row => text(row.gateway_id) && values.some(s => s.id === row.station_id)).map(row => ({ id: text(row.gateway_id), stationId: text(row.station_id), nodeId: text(row.node_id), stationCode: values.find(s => s.id === row.station_id)!.code, code: text(row.gateway_code), name: text(row.display_name || row.gateway_code), serialNo: text(row.serial_no), status: '需关注', rawStatus: text(row.auth_status), firmware: text(row.firmware_version), lastSeen: '', source: source(row.source_type) })))
      setMetrics(m.map(row => ({ code: text(row.code), name: text(row.name), unit: text(row.unit), version: text(row.protocol_version), status: row.registry_status === 'ACTIVE' ? '生效' : '待变更', source: 'UNKNOWN' })))
    }).catch(() => { if (active) setError('接入所需的授权基地、盒子或指标暂时无法读取。请重试；没有修改现有采集配置。') }).finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [refresh, user.roles.join('|')])
  const station = stations.find(s => s.id === selectedId)
  return <PermissionContext.Provider value={companyFunctionAccess(user.functionAccess, station?.organizationId)}><div className="app-shell"><a className="skip-link" href="#main">跳到主内容</a><AdminSidebar page="sensor-templates" stationId={station?.id} /><div className="main-wrap"><main id="main" tabIndex={-1} className="sensor-onboarding-portal">
    <header className="onboarding-portal-head"><a href="/">华海AI农业物联网</a><div><span>{user.displayName}</span><a href="/gateway-onboarding">新增网关接入</a><a href="/">返回管理后台</a><button className="text-button" onClick={() => { void onLogout().catch(() => setError('退出未完成，请重试。')) }}>退出</button></div></header>
    {error && <p className="form-error" role="alert">{error}<button className="secondary" onClick={() => setRefresh(v => v + 1)}>重新读取接入资料</button></p>}
    {loading ? <p role="status">正在读取接入所需资料…</p> : error ? null : <>
      <label className="onboarding-portal-station">探头所属基地<select value={selectedId} onChange={event => { setSelectedId(event.target.value); window.history.replaceState(null, '', '/sensor-onboarding' + (event.target.value ? '?station_id=' + encodeURIComponent(event.target.value) : '')) }}><option value="">请选择基地</option>{stations.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label>
      {station && <p className="help">{station.source === 'TEST_GENERATOR' ? '测试生成资料，不代表现场设备接入。' : station.source === 'DEVICE' ? '现场设备资料；接入结果以设备回执和当前新读数为准。' : '基地档案不代表设备已联网，实际状态以设备回执和新读数为准。'}</p>}
      {station ? <SensorOnboardingWorkspace key={station.id} station={station} gateways={gateways} metrics={metrics} roles={user.roles} /> : <p className="boundary-note">{stations.length ? '先选择探头所属基地，再上传说明书或使用已有型号。' : '当前账号没有可见基地。请联系管理员核对基地授权。'}</p>}
    </>}
  </main></div></div></PermissionContext.Provider>
}
