import { PermissionContext } from './PermissionContext'
import { companyFunctionAccess,operationAllowed } from './functionPermissions'
import { useEffect, useMemo, useState } from 'react'
import { AdminPondScope } from './AdminPondContext'
import { readAuthorizedCollection, readOnboardingStations } from './api/http'
import SensorOnboardingWorkspace from './SensorOnboardingWorkspace'
import AdminSidebar,{adminPageHref} from './AdminSidebar'
import type { AuthenticatedUser, ProtocolMetric, SourceType, Station } from './types'
import { Button, Select } from './design'
import AdminTopbar from './AdminTopbar'
import { accessibleCompanyIds, isPlatformAdmin, soleCompanyOf, topbarCompany, useCompanyNames } from './companyContext'
import { ScopeBar } from './stationScope'

type Row = Record<string, unknown>
const text = (value: unknown) => typeof value === 'string' ? value : typeof value === 'number' ? String(value) : ''
const source = (value: unknown): SourceType => ['DEVICE', 'TEST_GENERATOR', 'MANUAL', 'LAB', 'AI_DERIVED', 'ADMIN_MANAGED', 'LEGACY_IMPORT'].includes(text(value)) ? value as SourceType : 'UNKNOWN'

/** Authenticated lightweight entry. Unrelated history, audit, system health or
 * bulk latest-telemetry reads must never prevent commissioning a sensor. */
let portalScope=0
export default function SensorOnboardingPortal(props:{user:AuthenticatedUser;onLogout:()=>Promise<void>}){const scope=useMemo(()=>++portalScope,[props.user,JSON.stringify(props.user.functionAccess)]);return <SensorPortalContent key={scope} {...props}/>}
function SensorPortalContent({ user, onLogout }: { user: AuthenticatedUser; onLogout: () => Promise<void> }) {
  const [stations, setStations] = useState<Station[]>([])
  const [selectedId, setSelectedId] = useState(''),[unitId,setUnitId]=useState('')
  const [metrics, setMetrics] = useState<ProtocolMetric[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  useEffect(() => {
    let active = true
    setLoading(true); setError(''); setStations([]); setSelectedId(''); setMetrics([])
    void Promise.all([readOnboardingStations(user.functionAccess, 'sensor:create'), operationAllowed(user.functionAccess, '/metrics') ? readAuthorizedCollection<Row>('/metrics') : Promise.resolve<Row[]>([])]).then(([s, m]) => {
      if (!active) return
      const values: Station[] = s.filter(row => text(row.station_id) && text(row.station_code) && text(row.organization_id)).map(row => ({ id: text(row.station_id), code: text(row.station_code), organizationId: text(row.organization_id), name: text(row.name), organization: '', status: row.status === 'ACTIVE' ? 'ACTIVE' : row.status === 'MAINTENANCE' ? 'MAINTENANCE' : 'INACTIVE', source: source(row.source_type), freshness: '', gatewayCount: row.selection_only ? undefined : Number(row.gateway_count ?? 0), sensorCount: row.selection_only ? undefined : Number(row.sensor_count ?? 0) }))
      const query = new URLSearchParams(window.location.search),requested = query.get('station_id'),requestedOrganization=query.get('organization_id')
      setStations(values); setSelectedId(prior => values.some(s => s.id === prior) ? prior : requested ? values.some(s => s.id === requested&&(!requestedOrganization||s.organizationId===requestedOrganization)) ? requested : '' : values.length === 1 ? values[0].id! : '')

      setMetrics(m.map(row => ({ code: text(row.code), name: text(row.name), unit: text(row.unit), version: text(row.protocol_version), status: row.registry_status === 'ACTIVE' ? '生效' : '待变更', source: 'UNKNOWN' })))
    }).catch(() => { if (active) setError('接入所需的授权基地或指标暂时无法读取。请重试；没有修改现有采集配置。') }).finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [refresh, user])
  const station = stations.find(s => s.id === selectedId),access=companyFunctionAccess(user.functionAccess,station?.organizationId)
  const names = useCompanyNames()
  const current = topbarCompany({ page: 'sensor-templates', platformAdmin: isPlatformAdmin(user.roles), station: station ? { organizationId: station.organizationId } : null, names, soleCompanyId: soleCompanyOf(user.roles, user.functionAccess), allowedCompanyIds: accessibleCompanyIds(user.functionAccess) })
  const context = current.name
  const stationSelect = <Select fieldClassName="onboarding-portal-station" label="探头所属基地" value={selectedId} onChange={event => { setSelectedId(event.target.value);setUnitId(''); window.history.replaceState(null, '', '/sensor-onboarding' + (event.target.value ? '?station_id=' + encodeURIComponent(event.target.value) : '')) }} placeholder="请选择基地" options={stations.map(s => ({ value: s.id!, label: s.name }))} />
  return <PermissionContext.Provider value={access}><div className="app-shell admin-app"><a className="skip-link" href="#main">跳到主内容</a><AdminSidebar userId={user.userId} page="sensor-templates" stationId={station?.id} unitId={unitId} ready={!loading && !error} /><div className="main-wrap">
    <AdminTopbar user={user} context={context} companyId={current.id} platformAdmin={isPlatformAdmin(user.roles)} onLogout={onLogout} onPasswordChanged={() => { void onLogout().catch(() => setError('退出未完成，请重试。')) }} onNotice={() => setError('退出未完成，请重试。')} />
    <main id="main" tabIndex={-1} className="sensor-onboarding-portal">
    <p className="onboarding-portal-back"><a href={adminPageHref(operationAllowed(access, '/sensors') ? 'sensors' : 'overview', station?.id, unitId)}>返回管理后台</a></p>
    {error && <p className="form-error" role="alert">{error}<Button onClick={() => setRefresh(v => v + 1)}>重新读取接入资料</Button></p>}
    {loading ? <p role="status">正在读取接入所需资料…</p> : error ? null : <>
      {!station && <ScopeBar>{stationSelect}</ScopeBar>}
      {station?.source === 'TEST_GENERATOR' && <p className="help">测试基地</p>}
      {station ? <AdminPondScope leading={stationSelect} station={station} account={user} operation={operationAllowed(access,'/sensors')?'sensors':'sensor_create'} onUnitChange={setUnitId}>{pond=><><SensorOnboardingWorkspace accountId={user.userId} key={pond.scopeKey} station={station} gateways={pond.gateways} metrics={metrics} roles={user.roles} />{pond.gatewaysError&&<p role="alert">{pond.gatewaysError}</p>}</>}</AdminPondScope> : <p className="boundary-note">{stations.length ? '先选择基地与塘口。' : '当前账号没有可见基地。请联系管理员核对基地授权。'}</p>}
    </>}
  </main></div></div></PermissionContext.Provider>
}
