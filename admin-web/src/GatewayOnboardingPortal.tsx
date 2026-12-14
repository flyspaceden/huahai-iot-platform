import { PermissionContext } from './PermissionContext'
import AdminSidebar, { adminPageAllowed } from './AdminSidebar'
import { companyFunctionAccess, operationAllowed } from './functionPermissions'
import { useEffect, useMemo, useRef, useState } from 'react'
import { AdminPondScope } from './AdminPondContext'
import GatewayOnboardingWorkspace from './GatewayOnboardingWorkspace'
import InstallWizard from './deviceBoard/InstallWizard'
import SensorConfigurationWorkspace from './SensorConfigurationWorkspace'
import GatewayStationCreate from './GatewayStationCreate'
import GatewayStationPicker from './GatewayStationPicker'
import type { GatewayStation } from './GatewayStationCreate'
import { addressText, cityChoices, districtChoices, normalizeArea, provinceChoices, provinceKey } from './StationAddressFields'
import { adminApi } from './api'
import { readAuthorizedCollection, readOnboardingStations } from './api/http'
import type { AuthenticatedUser, ProtocolMetric } from './types'
import { Button, PageHeader, Pill, Select, TextField } from './design'
import AdminTopbar from './AdminTopbar'
import { accessibleCompanyIds, isPlatformAdmin, soleCompanyOf, topbarCompany, useCompanyNames } from './companyContext'

type StationContext = GatewayStation
type Row = Record<string, unknown>
const text = (v: unknown) => typeof v === 'string' ? v : ''

let portalScope=0
export default function GatewayOnboardingPortal(props:{user:AuthenticatedUser;onLogout:()=>Promise<void>}){const scope=useMemo(()=>++portalScope,[props.user,JSON.stringify(props.user.functionAccess)]);return <GatewayPortalContent key={scope} {...props}/>}
function GatewayPortalContent({ user, onLogout }: { user: AuthenticatedUser; onLogout: () => Promise<void> }) {
  // 默认是“加盒子”向导；?classic=1 是原技术接入页面（运维处理向导覆盖不了的情况）
  const classic = new URLSearchParams(window.location.search).get('classic') === '1'
  if (!classic) return <WizardPortal user={user} onLogout={onLogout} />
  return <ClassicPortal user={user} onLogout={onLogout} />
}

function WizardPortal({ user, onLogout }: { user: AuthenticatedUser; onLogout: () => Promise<void> }) {
  const names = useCompanyNames()
  const current = topbarCompany({ page: 'gateway-onboarding', platformAdmin: isPlatformAdmin(user.roles), station: null, names, soleCompanyId: soleCompanyOf(user.roles, user.functionAccess), allowedCompanyIds: accessibleCompanyIds(user.functionAccess) })
  const context = current.name
  const access = user.functionAccess
  const allowed = operationAllowed(access, '/gateway-onboardings', 'POST', user.roles.some(r => ['PLATFORM_SUPER_ADMIN','ORG_ADMIN','STATION_OPERATOR'].includes(r))) || operationAllowed(access, '/gateway-onboardings', 'GET', true)
  return <PermissionContext.Provider value={access}><div className="app-shell admin-app"><a className="skip-link" href="#main">跳到主内容</a><AdminSidebar userId={user.userId} page="gateway-onboarding" ready={allowed} /><div className="main-wrap"><AdminTopbar user={user} context={context} companyId={current.id} platformAdmin={isPlatformAdmin(user.roles)} onLogout={onLogout} onPasswordChanged={() => { void onLogout().catch(() => { /* 会话已在服务端结束，本页随后回到登录页。 */ }) }} /><main id="main" tabIndex={-1} className="page-section">
    <div className="gateway-portal-bar"><a href="/?workspace=devices">返回设备中心</a></div>
    {!allowed ? <p role="alert">当前账号没有查看或新增盒子接入记录的权限。</p> : <InstallWizard user={user} onBoxReady={adminPageAllowed('add-probe', access) ? ready => {
      // 可选的“接着给这个盒子加探头”：到后台的“加探头”，带上基地 / 塘 / 盒子
      window.location.assign('/?' + new URLSearchParams({ workspace: 'add-probe', station_id: ready.base.id, unit_id: ready.unitId, gateway_id: ready.gatewayId }))
    } : undefined} />}
  </main></div></div></PermissionContext.Provider>
}

function ClassicPortal({ user, onLogout }: { user: AuthenticatedUser; onLogout: () => Promise<void> }) {
  const [stations, setStations] = useState<StationContext[]>([]), [selected, setSelected] = useState('')
  const [unitId, setUnitId] = useState('')
  const [configure, setConfigure] = useState(false), [metrics, setMetrics] = useState<ProtocolMetric[]>([])
  const [error, setError] = useState(''), [loading, setLoading] = useState(true)
  const [configurationError, setConfigurationError] = useState('')
  const [creating, setCreating] = useState(false), [notice, setNotice] = useState('')
  const [addressLoading, setAddressLoading] = useState(false)
  const alive=useRef(true)
  useEffect(()=>{alive.current=true;return()=>{alive.current=false}},[])
  const [province, setProvince] = useState(''), [city, setCity] = useState(''), [district, setDistrict] = useState(''), [query, setQuery] = useState('')
  const station = stations.find(s => s.id === selected)
  const access = companyFunctionAccess(user.functionAccess, station?.organizationId)
  const names = useCompanyNames()
  const current = topbarCompany({ page: 'gateway-onboarding', platformAdmin: isPlatformAdmin(user.roles), station: station ? { organizationId: station.organizationId } : null, names, soleCompanyId: soleCompanyOf(user.roles, user.functionAccess), allowedCompanyIds: accessibleCompanyIds(user.functionAccess) })
  const context = current.name
  const canStart = operationAllowed(access, '/gateway-onboardings', 'POST', user.roles.some(r => ['PLATFORM_SUPER_ADMIN','ORG_ADMIN','STATION_OPERATOR'].includes(r)))
  const allowed = canStart || operationAllowed(access, '/gateway-onboardings', 'GET', true)
  const canCreate = operationAllowed(access, '/stations', 'POST', user.roles.some(r => ['PLATFORM_SUPER_ADMIN','ORG_ADMIN'].includes(r)))
  const inProvince = stations.filter(s => !province || provinceKey(s.province) === provinceKey(province))
  const inCity = inProvince.filter(s => !city || normalizeArea(s.city) === normalizeArea(city))
  const visible = inCity.filter(s => (!district || normalizeArea(s.district) === normalizeArea(district)) && (!query.trim() || `${s.name} ${s.code} ${addressText(s)}`.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase())))
  const extra = (known: string[], candidates: Array<string | undefined>, key = normalizeArea) => Array.from(new Set(candidates.filter((v): v is string => Boolean(v)))).filter(v => !known.some(k => key(k) === key(v)))
  const cities = cityChoices(province), districts = districtChoices(province, city)
  useEffect(() => {
    let live = true
    if (!allowed || adminApi.mode !== 'api') { setLoading(false); return }
    void readOnboardingStations(user.functionAccess, 'gateway:create').then(rows => {
      if (!live) return
      const values = rows.map(r => ({ id: text(r.station_id), code: text(r.station_code), name: text(r.name), organizationId: text(r.organization_id), status: text(r.status), selectionOnly: r.selection_only === true, province: text(r.province), city: text(r.city), district: text(r.district), address_detail: text(r.address_detail) }))
      const requested = new URLSearchParams(window.location.search).get('station_id')
      setStations(values); setSelected(values.some(s => s.id === requested) ? requested! : values.length === 1 ? values[0].id : '')
    }).catch(() => { if (live) setError('授权基地暂时无法读取，请刷新页面重试。') }).finally(() => { if (live) setLoading(false) })
    return () => { live = false }
  }, [allowed])
  useEffect(() => {
    let live = true
    setMetrics([]); setConfigurationError('')
    if (!configure || !station?.id) return
    void readAuthorizedCollection<Row>('/metrics').then(m => {
      if (!live) return
      setMetrics(m.map(r => ({ code: text(r.code), name: text(r.name), unit: text(r.unit), version: text(r.protocol_version), status: r.registry_status === 'ACTIVE' ? '生效' : '待变更', source: 'UNKNOWN' })))
    }).catch(() => { if (live) setConfigurationError('采集配置所需资料暂不可用，请返回接入页重试。') })
    return () => { live = false }
  }, [configure, station?.id])
  const select = (id: string) => { setConfigure(false); setSelected(id); if(id!==selected)setUnitId('');const q=new URLSearchParams(window.location.search);if(id!==selected||!unitId)q.delete('unit_id');if(id)q.set('station_id',id);else q.delete('station_id');window.history.replaceState(null,'',window.location.pathname+(q.size?'?'+q:'')) }
  const filter = (kind: 'province' | 'city' | 'district', value: string) => {
    select('')
    if (kind === 'province') { setProvince(value); setCity(''); setDistrict('') }
    else if (kind === 'city') { setCity(value); setDistrict('') }
    else setDistrict(value)
  }
  const loadAddresses = async () => {
    if (addressLoading) return
    setAddressLoading(true)
    try {
      const rows = await readOnboardingStations(user.functionAccess, 'gateway:create', true)
      if(!alive.current)return
      setStations(current => current.map(option => {
        const row = rows.find(row => row.station_id === option.id && row.organization_id === option.organizationId)
        return row && !row.selection_only ? { ...option, selectionOnly:false, province:text(row.province), city:text(row.city), district:text(row.district), address_detail:text(row.address_detail) } : option
      }))
      setNotice(rows.some(row => !row.selection_only) ? '地址已读取，可按地址查找基地。' : '详细地址暂未读取，仍可按基地名称选择。')
    } catch { if(alive.current)setNotice('详细地址暂未读取，仍可按基地名称选择。') }
    finally { if(alive.current)setAddressLoading(false) }
  }
  return <PermissionContext.Provider value={access}><div className="app-shell admin-app"><a className="skip-link" href="#main">跳到主内容</a><AdminSidebar userId={user.userId} page="gateway-onboarding" stationId={station?.id} unitId={unitId} ready={!loading && allowed && !error} /><div className="main-wrap"><AdminTopbar user={user} context={context} companyId={current.id} platformAdmin={isPlatformAdmin(user.roles)} onLogout={onLogout} onPasswordChanged={() => { void onLogout().catch(() => { /* 会话已在服务端结束，本页随后回到登录页。 */ }) }} /><main id="main" tabIndex={-1} className="page-section" style={{ maxWidth: 1200, margin: '0 auto' }}>
    <div className="gateway-portal-bar"><a href="/screens">返回基地大屏目录</a></div>
    {!allowed ? <p role="alert">当前账号没有查看或新增盒子接入记录的权限。</p> : <>
      {loading && <p role="status">正在读取授权基地…</p>}
      {error && <p role="alert">{error}</p>}
      {configurationError && <p role="alert">{configurationError}</p>}
      <section className="gateway-base-picker" aria-label="选择所属基地">
        <PageHeader title="选择基地与塘口" actions={canCreate && <Button onClick={() => setCreating(true)}>新建基地</Button>} />
        {!loading && stations.some(row => row.selectionOnly) && operationAllowed(user.functionAccess,'/stations') && <Button disabled={addressLoading} onClick={() => { void loadAddresses() }}>{addressLoading ? '正在读取详细地址…' : '按详细地址查找（选填）'}</Button>}
        {!!stations.length && <><div className="gateway-base-filters">{stations.some(s => !s.selectionOnly) && <>
          <Select label="按省份筛选" value={province} onChange={e => filter('province', e.target.value)} placeholder="全部省份" options={[...provinceChoices.map(p => ({ value: p.name, label: p.name })), ...extra(provinceChoices.map(p => p.name), stations.map(s => s.province), provinceKey).map(p => ({ value: p, label: p }))]} />
          <Select label="按地级市筛选" disabled={!province} value={city} onChange={e => filter('city', e.target.value)} placeholder="全部城市" options={[...cities.map(c => ({ value: c.name, label: c.name })), ...extra(cities.map(c => c.name), inProvince.map(s => s.city)).map(c => ({ value: c, label: c }))]} />
          <Select label="按区县筛选" disabled={!city} value={district} onChange={e => filter('district', e.target.value)} placeholder="全部区县" options={[...districts.map(d => ({ value: d.name, label: d.name })), ...extra(districts.map(d => d.name), inCity.map(s => s.district)).map(d => ({ value: d, label: d }))]} />
          </>}<TextField label={stations.every(s => s.selectionOnly) ? '搜索基地' : '搜索基地或地址'} value={query} placeholder={stations.every(s => s.selectionOnly) ? '基地名称' : '基地名称、村名、道路或门牌'} onChange={e => { setQuery(e.target.value); select('') }} />
        </div><GatewayStationPicker stations={visible} selected={station} onSelect={select} /><p>找到 {visible.length} 个授权基地。</p></>}
      </section>
      {station && <section className="gateway-selected-base" aria-label="当前选中基地"><div><small>当前选中基地</small><h2>{station.name}</h2>{!station.selectionOnly && <p>{addressText(station) || '地址未填写'}</p>}</div><Pill tone={station.status === 'ACTIVE' ? 'ok' : station.status === 'INACTIVE' || station.status === 'MAINTENANCE' ? 'warn' : 'neutral'}>{({ ACTIVE: '已启用', INACTIVE: '未启用', MAINTENANCE: '维护中' } as Record<string, string>)[station.status ?? ''] ?? '状态待核对'}</Pill></section>}
      {notice && <p role="status">{notice}</p>}
      {!loading && !stations.length && !error && <p>当前没有可管理的授权基地。</p>}
      {station && <section className="boundary-note" aria-label="盒子接入方式"><strong>新盒子尚未安装程序</strong><p>首次需用电脑通过USB连接，选择盒子并确认一次安装；后台会准备独立身份并自动跟进上线。</p><strong>盒子已预装或已在使用</strong><p>先核对现有接入记录。已有可用盒子新增同型号探头，只需选型号、测点和实际地址，无需重新安装盒子程序。</p>{unitId && operationAllowed(access,'/sensors','POST') && <a className="ds-btn ds-btn--primary" href={'/sensor-onboarding?'+new URLSearchParams({initial:'true',organization_id:station.organizationId!,station_id:station.id!,unit_id:unitId})}><span className="ds-btn__label">为现有盒子添加探头</span></a>}</section>}
      {station && <AdminPondScope station={{...station,status:station.status==='ACTIVE'?'ACTIVE':station.status==='MAINTENANCE'?'MAINTENANCE':'INACTIVE'}} account={user} operation={configure?'sensors':canStart?'gateway_create':'gateways'} loadGateways={configure} onUnitChange={setUnitId}>{pond=>!pond.unit?<p className="boundary-note">请选择塘口，再接入盒子</p>:configure ? <><Button onClick={() => setConfigure(false)}>返回网关接入</Button><SensorConfigurationWorkspace key={station.id} station={station} gateways={pond.gateways} roles={user.roles} metrics={metrics} /></> : <GatewayOnboardingWorkspace accountId={user.userId} station={station} roles={user.roles} onReady={() => {setConfigure(true);pond.refresh()}} />}</AdminPondScope>}
      {creating && <GatewayStationCreate roles={user.roles} preferredOrganization={station?.organizationId} onClose={() => setCreating(false)} onCreated={created => { setStations(rows => [...rows.filter(s => s.id !== created.id), created]); setProvince(''); setCity(''); setDistrict(''); setQuery(''); select(created.id); setCreating(false); setNotice(`基地“${created.name}”已创建并选中。`) }} />}
    </>}
  </main></div></div></PermissionContext.Provider>
}
