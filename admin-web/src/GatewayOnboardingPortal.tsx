import { useEffect, useState } from 'react'
import GatewayOnboardingWorkspace from './GatewayOnboardingWorkspace'
import SensorConfigurationWorkspace from './SensorConfigurationWorkspace'
import { adminApi } from './api'
import { readAuthorizedCollection } from './api/http'
import type { AuthenticatedUser, Gateway, ProtocolMetric, Station } from './types'

type StationContext = Pick<Station, 'id' | 'code' | 'name' | 'organizationId'>
type Row = Record<string, unknown>
const text = (v: unknown) => typeof v === 'string' ? v : ''

export default function GatewayOnboardingPortal({ user, onLogout }: { user: AuthenticatedUser; onLogout: () => Promise<void> }) {
  const allowed = user.roles.some(r => ['PLATFORM_SUPER_ADMIN','ORG_ADMIN','STATION_OPERATOR'].includes(r))
  const [stations, setStations] = useState<StationContext[]>([]), [selected, setSelected] = useState('')
  const [configure, setConfigure] = useState(false), [gateways, setGateways] = useState<Gateway[]>([]), [metrics, setMetrics] = useState<ProtocolMetric[]>([])
  const [error, setError] = useState(''), [loading, setLoading] = useState(true)
  const station = stations.find(s => s.id === selected)
  useEffect(() => {
    let live = true
    if (!allowed || adminApi.mode !== 'api') { setLoading(false); return }
    void readAuthorizedCollection<Row>('/stations').then(rows => {
      if (!live) return
      const values = rows.map(r => ({ id: text(r.station_id), code: text(r.station_code), name: text(r.name), organizationId: text(r.organization_id) }))
      setStations(values); setSelected(values[0]?.id ?? '')
    }).catch(() => { if (live) setError('授权基地暂时无法读取，请刷新页面重试。') }).finally(() => { if (live) setLoading(false) })
    return () => { live = false }
  }, [allowed])
  useEffect(() => {
    let live = true
    setGateways([]); setMetrics([]); setError('')
    if (!configure || !station?.id) return
    void Promise.all([readAuthorizedCollection<Row>('/gateways'), readAuthorizedCollection<Row>('/metrics')]).then(([g, m]) => {
      if (!live) return
      setGateways(g.filter(r => r.station_id === station.id).map(r => ({ id: text(r.gateway_id), stationId: station.id, nodeId: text(r.node_id), code: text(r.gateway_code), name: text(r.display_name ?? r.gateway_code), stationCode: station.code, serialNo: text(r.serial_no), status: '离线', rawStatus: text(r.auth_status), firmware: text(r.firmware_version), lastSeen: '', source: 'UNKNOWN' })))
      setMetrics(m.map(r => ({ code: text(r.code), name: text(r.name), unit: text(r.unit), version: text(r.protocol_version), status: r.registry_status === 'ACTIVE' ? '生效' : '待变更', source: 'UNKNOWN' })))
    }).catch(() => { if (live) setError('采集配置所需资料暂不可用，请返回接入页重试。') })
    return () => { live = false }
  }, [configure, station?.id])
  return <main className="page-section" style={{ maxWidth: 1200, margin: '0 auto' }}>
    <header className="page-title"><a href="/screens">返回基地大屏目录</a><span>{user.displayName}</span><button className="secondary" onClick={() => void onLogout()}>退出</button></header>
    {!allowed ? <p role="alert">当前账号没有新增网关权限。</p> : <>
      {loading && <p role="status">正在读取授权基地…</p>}
      {error && <p role="alert">{error}</p>}
      {!!stations.length && <label>所属基地<select value={selected} onChange={e => { setConfigure(false); setSelected(e.target.value) }}>{stations.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label>}
      {!loading && !stations.length && !error && <p>当前没有可管理的授权基地。</p>}
      {station && (configure ? <><button className="secondary" onClick={() => setConfigure(false)}>返回网关接入</button><SensorConfigurationWorkspace key={station.id} station={station} gateways={gateways} roles={user.roles} metrics={metrics} /></> : <GatewayOnboardingWorkspace station={station} roles={user.roles} onReady={() => setConfigure(true)} />)}
    </>}
  </main>
}
