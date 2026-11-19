import Identifier from './Identifier'
import { timeZoneLabel } from './timeZoneLabel'
import { uiError } from './uiError'
import {useAdminPond,usePondApi} from './AdminPondContext'
import { PermissionContext, usePermissionCheck } from './PermissionContext'
import { useContext, useEffect, useId, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { adminApi } from './api'
import type { AdminSnapshot } from './types'
import { companyFunctionAccess, operationAllowed } from './functionPermissions'
import './asset-workspace.css'
import { Button, PageHeader, Select, Table, TextField, Toolbar, type TableColumn } from './design'
import StationAddressFields, {type Address} from './StationAddressFields'
import StationLocationPicker from './StationLocationPicker'
import StationStatusToggle from './StationStatusToggle'
import { defaultMonitoring, monitoringRequest, validMonitoring, type RemoteMonitoring } from './remoteMonitoring'

type Kind = 'stations' | 'gateways' | 'sensors' | 'batches'
type Option = { value: string; label: string }
type Field = { key: string; label: string; required?: boolean; type?: 'number' | 'datetime-local'; options?: Option[]; hint?: string; min?: number; max?: number; integer?: boolean }
type Item = { farmManaged?: boolean; remote?: RemoteMonitoring; status?: string; key: string; label: string; stationCode: string; version?: number; values: Record<string, string>; cells: string[] }
const labels: Record<Kind, string> = { stations: '基地', gateways: '网关', sensors: '传感器', batches: '生产批次' }
const states: Record<string, string> = { ACTIVE: '已启用', INACTIVE: '未启用', MAINTENANCE: '维护中', PENDING: '待激活', QUARANTINED: '已隔离', REVOKED: '已撤销', FAULT: '故障', CALIBRATION_DUE: '待标定' }
const sources: Record<string, string> = { DEVICE: '现场设备', TEST_GENERATOR: '测试生成数据', ADMIN_MANAGED: '管理建档', MANUAL: '人工录入', UNKNOWN: '来源待补充', UNAVAILABLE: '当前不适用', LAB: '实验室', LEGACY_IMPORT: '历史导入' }
const stationTypes = ['CROP', 'LIVESTOCK', 'POULTRY', 'AQUACULTURE', 'LAB', 'MIXED'].map((value, i) => ({ value, label: ['种植', '畜牧养殖', '禽类养殖', '水产养殖', '实验室', '综合基地'][i] }))
const speciesNames = new Map([['grass_carp', '草鱼'], ['silver_carp', '鲢鱼'], ['bighead_carp', '鳙鱼'], ['common_carp', '鲤鱼'], ['crucian_carp', '鲫鱼'], ['tilapia', '罗非鱼']])
const value = (v: unknown) => v === undefined || v === null ? '' : String(v)
const localDate = (v: string) => { const d = new Date(v); return Number.isNaN(d.getTime()) ? '' : new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16) }
const readableError = (error: unknown) => {
  const code = error && typeof error === 'object' && 'reasonCode' in error ? String(error.reasonCode) : ''
  if (code.startsWith('AUTH_SESSION_')) { window.dispatchEvent(new Event('huahai-admin-session-ended')); return '登录已失效，请重新登录；本次操作不会自动重试。' }
  if (code === 'GATEWAY_SERIAL_CONFLICT') return '该序列号已被其他盒子使用，请核对机身序列号。'
  if (/VERSION|CONFLICT|IF_MATCH/.test(code)) return '记录已被修改，请关闭编辑并刷新后重新核对。'
  if (/FORBIDDEN|SCOPE/.test(code)) return '你没有此对象的操作权限，请核对基地和授权范围。'
  if (/NETWORK/.test(code)) return '网络异常，结果尚待确认。请保留当前内容重试，不要另建一条记录。'
  return uiError(error, '保存失败，请检查填写内容或刷新后核对。')
}

function StationCode({code,name}:{code:string;name:string}){return <small className="asset-code">编号：<Identifier value={code} label={name+'的基地编号'} copyShort/></small>}

export function AssetWorkspace({ kind, data, currentStationCode, roles, onRefresh, maintenance, historical = false, createAction, organizationId, onCompanyClear, onStructure }: {
  kind: Kind; data: AdminSnapshot; currentStationCode?: string; roles: string[]; onRefresh: () => void;
  maintenance?: (key: string) => ReactNode;
  historical?: boolean;
  createAction?:()=>void;
  organizationId?:string;
  onStructure?:(company:string,station:string)=>void;
  onCompanyClear?:()=>void;
}) {
  const pond=useAdminPond(),managed=!!pond&&['gateways','sensors'].includes(kind)
  const [query, setQuery] = useState('')
  const [page, setPage] = useState(0)
  const [allStations, setAllStations] = useState(false)
  const [companyFilter,setCompanyFilter]=useState(organizationId)
  useEffect(()=>setCompanyFilter(organizationId),[organizationId])
  const [editing, setEditing] = useState<Item | 'new' | null>(null)
  const [advanced, setAdvanced] = useState<string | null>(null)
  const [notice, setNotice] = useState('')
  const permission = usePermissionCheck()
  const structureAccess=useContext(PermissionContext)
  const readOnlyArchive = managed && kind === 'sensors'
  const canManage = (!managed||pond?.canWrite===true) && adminApi.mode === 'api' && permission(`/${kind}/object`, 'PATCH', roles.some(r => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR'].includes(r)))
  const companyUnavailable=kind==='stations'&&Boolean(companyFilter)&&!data.organizations.some(row=>row.id===companyFilter)
  // 公司筛选：外壳按合并权限放行，这家公司没有基地查看权限时只在下方提示，筛选（“查看全部授权基地”）仍可用
  const companyDenied=kind==='stations'&&Boolean(companyFilter)&&!companyUnavailable&&!roles.includes('PLATFORM_SUPER_ADMIN')&&Boolean(structureAccess?.route_permissions)&&!operationAllowed(companyFunctionAccess(structureAccess,companyFilter),'/stations')
  const createLegacy = canManage && (kind !== 'stations' || roles.some(r => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN'].includes(r)))
  // 基地页按公司筛选时，“新建基地”只看这家公司能否新建（合并权限里别家公司能建不算）；不筛选时沿用合并权限
  const createInCompany = kind === 'stations' && companyFilter && !roles.includes('PLATFORM_SUPER_ADMIN') && structureAccess?.route_permissions
    ? operationAllowed(companyFunctionAccess(structureAccess, companyFilter), '/stations', 'POST', createLegacy)
    : permission(`/${kind}`, 'POST', createLegacy)
  const canCreate = !companyUnavailable && !companyDenied && (!managed||!!createAction) && !historical && adminApi.mode === 'api' && createInCompany
  const stationName = (code: string) => data.stations.find(s => s.code === code)?.name ?? code
  const items: Item[] = kind === 'stations' ? data.stations.map(s => ({ remote:s.remoteMonitoring, key: s.code, label: s.name, status: s.status, stationCode: s.code, version: s.version,
    values: { organization_id: value(s.organizationId), name: s.name, station_type: value(s.stationType), subtype: value(s.subtype), province: value(s.province), city: value(s.city), district: value(s.district), address_detail: value(s.addressDetail), latitude: value(s.latitude), longitude: value(s.longitude) },
    cells: [s.organization, [s.province, s.city, s.district, s.addressDetail].filter(Boolean).join(' / ') || '地址未填写', states[s.status] ?? s.status, sources[s.source] ?? '来源待补充'] })) : kind === 'gateways' ? data.gateways.map(g => ({ key: g.code, label: g.name || g.code, stationCode: g.stationCode, version: g.version,
    values: { station_id: value(g.stationId), serial_no: g.serialNo === '—' ? '' : g.serialNo },
    cells: [stationName(g.stationCode), g.serialNo, states[g.rawStatus ?? ''] ?? '状态待核验', sources[g.source] ?? '来源待补充'] })) : kind === 'sensors' ? data.sensors.map(s => ({ key: s.code, label: s.metric, stationCode: s.stationCode, version: s.version,
    values: { gateway_id: value(s.gatewayId), metric_code: value(s.metricCode), modbus_address: value(s.modbusAddress), install_position: value(s.installPosition) },
    cells: [stationName(s.stationCode), historical ? `${s.value}（最后采样：${s.freshness && !Number.isNaN(Date.parse(s.freshness)) ? new Date(s.freshness).toLocaleString() : s.freshness || '时间未记录'}）` : s.value, historical && s.rawStatus === 'INACTIVE' ? '已停用' : states[s.rawStatus ?? ''] ?? s.status, sources[s.source] ?? '来源待补充'] })) : data.batches.map(b => ({ farmManaged: b.farmManaged, key: b.id, label: b.name, stationCode: b.stationCode, version: b.version,
    values: { station_id: value(data.stations.find(s => s.code === b.stationCode)?.id), commodity: b.species, planned_started_at: localDate(b.startedAt) }, cells: [stationName(b.stationCode), speciesNames.get(b.species) ?? b.species, b.status, sources[b.source] ?? '来源待补充'] }))
  const company=kind==='stations'&&companyFilter?data.organizations.find(row=>row.id===companyFilter):undefined
  const companyData=company?{...data,organizations:[company],stations:data.stations.filter(row=>row.organizationId===company.id)}:data
  const filtered = items.filter(i => !companyUnavailable&&!companyDenied&&(!company||i.values.organization_id===company.id)&&(Boolean(company)||allStations || !currentStationCode || i.stationCode === currentStationCode) && `${i.label} ${i.key} ${i.cells.join(' ')}`.toLowerCase().includes(query.toLowerCase()))
  const maxPage = Math.max(0, Math.ceil(filtered.length / 15) - 1)
  const shownPage = Math.min(page, maxPage)
  useEffect(() => { setEditing(null); setAdvanced(null); setQuery(''); setPage(0); setNotice('') }, [currentStationCode, kind, organizationId, pond?.scopeKey])
  const structureTarget=(code:string)=>{
    if(kind!=='stations'||adminApi.mode!=='api')return undefined
    const station=data.stations.find(row=>row.code===code)
    if(!station?.id||!station.organizationId)return undefined
    const owner=roles.includes('PLATFORM_SUPER_ADMIN')||structureAccess?.organization_permissions?.some(row=>row.organization_id===station.organizationId&&row.is_company_permission_owner)||structureAccess?.organization_id===station.organizationId&&structureAccess.is_company_permission_owner
    if(!owner)return undefined
    return {company:station.organizationId,station:station.id,href:'/?'+new URLSearchParams({workspace:'farm',company_id:station.organizationId,station_id:station.id,'farm-section':'structure'})}
  }
  const headers = kind === 'stations' ? ['经营主体', '基地地址', '档案状态', '来源'] : kind === 'gateways' ? ['基地', '设备序列号', '档案状态', '来源'] : kind === 'sensors' ? ['基地', historical ? '历史记录值' : '当前值', '档案状态', '来源'] : ['基地', '品种', '状态', '来源']
  const pageRows = filtered.slice(shownPage * 15, shownPage * 15 + 15)
  const columns: TableColumn<Item>[] = [
    { key: 'label', title: labels[kind], minWidth: 180, render: i => <>{i.label}{kind === 'stations' ? <StationCode code={i.key} name={i.label} /> : kind !== 'batches' && <small className="asset-code"><Identifier value={i.key}/></small>}</> },
    ...headers.map((h, n) => ({ key: `c${n}`, title: h, minWidth: n === 1 && kind === 'stations' ? 220 : 140, render: (i: Item) => kind === 'stations' && n === 2 ? <StationStatusToggle code={i.key} name={i.label} status={i.status ?? ''} version={i.version} allowed={canManage} onRefresh={onRefresh} /> : kind === 'gateways' && n === 1 ? <Identifier value={i.cells[n]} label="设备序列号"/> : i.cells[n] })),
    { key: 'actions', title: '操作', minWidth: 240, render: i => { const structure = structureTarget(i.key); return <div className="asset-actions">{structure&&<a className="secondary" href={structure.href} onClick={onStructure?event=>{if(!event.ctrlKey&&!event.metaKey&&!event.shiftKey&&!event.altKey){event.preventDefault();onStructure(structure.company,structure.station)}}:undefined}>塘口/地块</a>}{!readOnlyArchive && <Button disabled={!canManage || !i.version || i.farmManaged} onClick={() => { if (!i.farmManaged) setEditing(i) }}>{managed && kind === 'gateways' ? '更正序列号' : '编辑'}</Button>}{maintenance && <Button variant="text" disabled={i.farmManaged} onClick={() => { if (!i.farmManaged) setAdvanced(i.key) }}>状态与高级维护</Button>}{i.farmManaged && <p className="boundary-note">由生产工作台的塘期与作业管理。<a href="/?workspace=farm&amp;farm-section=production">打开批次与作业</a></p>}</div> } },
  ]
  return <section className="page-section asset-workspace">
    <PageHeader title={historical ? '旧版传感器档案' : labels[kind]} description={historical ? '保留旧版建档记录。档案状态与当前通用采集配置分别记录。' : '选择名称办理业务，内部编号由系统关联。档案启用不代表设备已经在线。'} actions={canCreate && <Button variant="primary" onClick={() => { setNotice(''); if(createAction)createAction();else setEditing('new') }}>新建{labels[kind]}</Button>} />
    <Toolbar end={<span className="asset-count">当前已加载 {filtered.length} 条</span>}>{(company||companyUnavailable)&&<div className="asset-company"><span title={company?.name??'公司资料未读取'}>{company?.name??'公司资料未读取'}</span><Button variant="text" onClick={()=>{setCompanyFilter(undefined);onCompanyClear?.();setAllStations(true);setPage(0);const url=new URL(window.location.href);url.searchParams.delete('company_id');window.history.replaceState(window.history.state,'',url.pathname+url.search)}}>查看全部授权基地</Button></div>}<TextField label={`搜索${labels[kind]}`} value={query} placeholder={kind === 'stations' ? '基地名称、省市区或详细地址' : '名称、编号或状态'} onChange={e => { setQuery(e.target.value); setPage(0) }} /><Select label="查看范围" disabled={managed||Boolean(company)||companyUnavailable} value={allStations ? 'all' : 'current'} onChange={e => { setAllStations(e.target.value === 'all'); setPage(0) }} options={[{ value: 'current', label: company?'本公司基地':'当前基地' }, { value: 'all', label: '全部授权基地' }]} /></Toolbar>
    {companyUnavailable&&<p role="alert">当前公司未加载或访问范围已变化，请重新选择公司。</p>}
    {companyDenied&&<p role="alert">你在“{company?.name ?? '这家公司'}”没有查看基地的权限。可点“查看全部授权基地”查看其他公司的基地，或联系这家公司的负责人开通。</p>}
    {notice && <p role="status" className="success-copy">{notice}</p>}
    <Table columns={columns} rows={pageRows} rowKey="key" emptyText={`当前范围没有匹配的${labels[kind]}。可以调整筛选；有权限的人员可新建档案。`} />
    <div className="asset-pagination"><Button disabled={shownPage === 0} onClick={() => setPage(shownPage - 1)}>上一页</Button><span>第 {shownPage + 1} / {maxPage + 1} 页</span><Button disabled={shownPage === maxPage} onClick={() => setPage(shownPage + 1)}>下一页</Button></div>
    {editing && !companyUnavailable && !readOnlyArchive && <AssetEditor canConfirm={roles.includes('PLATFORM_SUPER_ADMIN')} kind={kind} item={editing} data={companyData} currentStationCode={currentStationCode} onClose={() => setEditing(null)} onSaved={message => { setNotice(message); if (editing === 'new') { setQuery(''); setPage(0); if (kind === 'stations') setAllStations(true) } setEditing(null); if (managed) pond?.refresh(); onRefresh() }} />}
    {advanced && maintenance && <AssetDialog title="状态与高级维护" onClose={() => setAdvanced(null)}><p>以下仅针对当前选中对象。认证、标定及审批规则保持不变。</p>{maintenance(advanced)}</AssetDialog>}
  </section>
}

export function AssetDialog({ title, onClose, children, closeDisabled = false }: { title: string; onClose: () => void; children: ReactNode; closeDisabled?: boolean }) {
  const ref = useRef<HTMLElement>(null)
  const close = useRef(onClose); close.current = () => { if (!closeDisabled) onClose() }
  useEffect(() => { if (!closeDisabled) return; const preventLoss = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }; window.addEventListener('beforeunload', preventLoss); return () => window.removeEventListener('beforeunload', preventLoss) }, [closeDisabled])
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null
    const overflow = document.body.style.overflow; document.body.style.overflow = 'hidden'
    ref.current?.focus()
    const keydown = (event: KeyboardEvent) => {
      // Only the topmost dialog owns keyboard navigation.
      if (Array.from(document.querySelectorAll('[role="dialog"]')).at(-1) !== ref.current) return
      if (event.key === 'Escape') { event.preventDefault(); event.stopImmediatePropagation(); close.current(); return }
      if (event.key !== 'Tab') return
      const focusable = Array.from(ref.current?.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), a[href]:not([tabindex="-1"]), summary, [tabindex="0"]') ?? []).filter(el => !el.closest('[hidden]') && (!el.closest('details:not([open])') || el.tagName === 'SUMMARY'))
      const first = focusable[0], last = focusable.at(-1)
      if (!first) { event.preventDefault(); return }
      if (event.shiftKey && (document.activeElement === first || document.activeElement === ref.current)) { event.preventDefault(); last?.focus() }
      else if (!event.shiftKey && (document.activeElement === last || document.activeElement === ref.current)) { event.preventDefault(); first.focus() }
    }
    document.addEventListener('keydown', keydown, true)
    return () => { document.removeEventListener('keydown', keydown, true); document.body.style.overflow = overflow; if (previous?.isConnected) previous.focus() }
  }, [])
  return <div className="drawer-layer"><aside ref={ref} tabIndex={-1} className="evidence-drawer asset-editor" role="dialog" aria-modal="true" aria-label={title}><header className="drawer-head"><h2>{title}</h2><button type="button" className="icon-button" aria-label="关闭编辑" disabled={closeDisabled} onClick={() => close.current()}>×</button></header>{children}</aside></div>
}

function AssetEditor({ kind, item, data, currentStationCode, onClose, onSaved, canConfirm = false }: { kind: Kind; item: Item | 'new'; data: AdminSnapshot; currentStationCode?: string; onClose: () => void; onSaved: (message: string) => void; canConfirm?: boolean }) {
  const pondApi=usePondApi(),managed=!!pondApi.context&&['gateways','sensors'].includes(kind)
  const addressListId = useId()
  const [manualAddress, setManualAddress] = useState(false)
  const creating = item === 'new'
  const [monitoring,setMonitoring]=useState<RemoteMonitoring|undefined>(creating ? undefined : item.remote)
  const [monitoringRequested,setMonitoringRequested]=useState(creating || Boolean(item.remote))
  const initial = creating ? { station_id: value(data.stations.find(s => s.code === currentStationCode)?.id), organization_id: data.organizations.length === 1 ? data.organizations[0].id : '' } : item.values
  const [values, setValues] = useState<Record<string, string>>(initial)
  const [dirty, setDirty] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [uncertain, setUncertain] = useState(false)
  const locked = useRef(false)
  const alive = useRef(true)
  const retry = useRef<{ body: string; key: string } | null>(null)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  const stations = data.stations.filter(s => s.id).map(s => ({ value: s.id!, label: s.name }))
  const gatewayOptions = data.gateways.filter(g => g.id && g.stationId === values.station_id).map(g => ({ value: g.id!, label: `${g.code}（${g.serialNo}）` }))
  const selectedMetric = data.protocolMetrics.find(m => m.code === values.metric_code)
  const changeAddress=(address:Address)=>{
    setDirty(true)
    const next={...values,...address},keys=['province','city','district','address_detail'] as const
    if(keys.every(key=>(next[key]??'').trim()===(values[key]??'').trim())){setValues(next);return}
    const restored=!creating && keys.every(key=>(next[key]??'').trim()===(item.values[key]??'').trim())
    setMonitoring(restored?item.remote:undefined)
    setValues({...next,latitude:restored?item.values.latitude??'':'',longitude:restored?item.values.longitude??'':''})
  }
  const addressValues = (key: 'province' | 'city' | 'district') => Array.from(new Set(data.stations.filter(s => (key === 'province' || s.province === values.province) && (key !== 'district' || s.city === values.city)).map(s => s[key]).filter((v): v is string => Boolean(v))))
  const fields: Field[] = kind === 'stations' ? [
    ...(creating ? [{ key: 'organization_id', label: '经营主体', required: true, options: data.organizations.map(o => ({ value: o.id, label: o.name })) }] : []),
    { key: 'name', label: '基地名称', required: true }, { key: 'station_type', label: '基地类型', required: true, options: stationTypes },
    { key: 'subtype', label: '具体用途' }, { key: 'province', label: '省份' }, { key: 'city', label: '城市' }, { key: 'district', label: '区县' }, { key: 'address_detail', label: '详细地址' },
    { key: 'latitude', label: '现场纬度', type: 'number', min: -90, max: 90, hint: '按实际测点填写；没有定位资料可暂留空。' }, { key: 'longitude', label: '现场经度', type: 'number', min: -180, max: 180 },
  ] : kind === 'gateways' ? [
    ...(creating ? [{ key: 'station_id', label: '所属基地', required: true, options: stations }] : []),
    { key: 'serial_no', label: '设备序列号', hint: '填写机身真实 SN，不使用演示序列号。' },
    ...(creating ? [{ key: 'node_id', label: '已有设备节点编号（选填）', hint: '仅已有采集程序需要绑定时填写。新设备留空由系统生成，之后需写入设备配置。' }] : []),
  ] : kind === 'sensors' ? [
    ...(creating ? [{ key: 'station_id', label: '所属基地', required: true, options: stations }, { key: 'gateway_id', label: '采集网关', required: true, options: gatewayOptions, hint: '只显示当前基地且具有完整档案标识的网关。' }] : []),
    { key: 'metric_code', label: '监测指标', required: true, options: data.protocolMetrics.map(m => ({ value: m.code, label: `${m.name}（${m.unit} · ${m.code}）` })), hint: selectedMetric ? `单位：${selectedMetric.unit}。指标适用性由服务器再次校验。` : '从已登记协议指标中选择，不自行编造编码。' },
    { key: 'modbus_address', label: '设备通信地址', type: 'number', min: 0, max: 247, integer: true, hint: '按设备说明书和实际配置填写；这不是服务器 IP。' }, { key: 'install_position', label: '安装位置' },
  ] : [ ...(creating ? [{ key: 'station_id', label: '所属基地', required: true, options: stations }] : []), { key: 'commodity', label: '养殖或种植品种', required: true }, { key: 'planned_started_at', label: '计划开始时间', type: 'datetime-local', hint: `使用电脑时区：${timeZoneLabel(Intl.DateTimeFormat().resolvedOptions().timeZone)}` } ]
  const dismiss = () => { if (locked.current) return; if (!dirty || window.confirm('还有未保存的内容，确定放弃吗？')) onClose() }
  const submit = async (event: React.FormEvent) => {
    event.preventDefault(); if (!creating && item.farmManaged) { setError('由生产工作台的塘期与作业管理。'); return }; if (locked.current) return; setError('')
    const payload: Record<string, unknown> = {}
    if (kind === 'stations') {
      const addressChanged = !creating && ['province','city','district','address_detail'].some(key => (values[key] ?? '').trim() !== (item.values[key] ?? '').trim())
      if (creating && ['province','city','district','address_detail'].some(key => !values[key]?.trim())) { setError('请选择省市区并填写详细地址。'); return }
      if ((creating || addressChanged) && (!values.latitude?.trim() || !values.longitude?.trim())) { setError('请在地图上选择位置，或确认使用区域定位。'); return }
    }
    for (const f of fields) {
      const v = (values[f.key] ?? '').trim()
      if (f.required && !v) { setError(`请选择或填写${f.label}`); return }
      if (v && f.options && !f.options.some(o => o.value === v)) { setError(`${f.label}已不可选，请重新选择`); return }
      if (!creating && v === (item.values[f.key] ?? '')) continue
      // Empty edited values are explicit nulls; creation omits absent optional fields.
      if (!v) { if (!creating) payload[f.key] = null; continue }
      if (f.type === 'number' || f.key === 'metric_code') {
        const n = Number(v)
        if (!Number.isFinite(n) || (f.integer && !Number.isInteger(n)) || (f.min !== undefined && n < f.min) || (f.max !== undefined && n > f.max)) { setError(`${f.label}数值不正确`); return }
        payload[f.key] = n
      } else if (f.type === 'datetime-local') {
        const date = new Date(v); if (Number.isNaN(date.getTime())) { setError(`${f.label}格式不正确`); return }; payload[f.key] = date.toISOString()
      } else payload[f.key] = v
    }
    if (kind === 'stations' && monitoring) {
      if (!values.latitude?.trim() || !values.longitude?.trim() || !validMonitoring(monitoring,Number(values.longitude),Number(values.latitude))) {setError('请调整监测范围：需包含基地位置，东西和南北跨度均为0.2至20公里。');return}
      if (creating || !item.remote || JSON.stringify(monitoringRequest(monitoring))!==JSON.stringify(monitoringRequest(item.remote))) payload.remote_monitoring=monitoringRequest(monitoring)
    }
    if (kind === 'sensors') delete payload.station_id
    if (!creating && !Object.keys(payload).length) { setError('没有需要保存的修改'); return }
    if (!creating && !item.version) { setError('对象版本不可用，请刷新'); return }
    if (!creating) payload.version = item.version
    const body = JSON.stringify(payload)
    if (!retry.current || retry.current.body !== body) retry.current = { body, key: crypto.randomUUID() }
    locked.current = true; setBusy(true)
    try {
      const result = await (managed?pondApi:adminApi).mutate<Record<string, unknown>>(creating ? `/${kind}` : `/${kind}/${encodeURIComponent(item.key)}`, creating ? 'POST' : 'PATCH', payload, { version: creating ? undefined : item.version, idempotencyKey: retry.current.key })
      if (!alive.current) return
      const generated = result.station_code ?? result.gateway_code ?? result.sensor_code ?? result.batch_code
      onSaved(creating ? kind === 'stations' ? `基地“${String(payload.name)}”已创建，可在列表启用后接入设备。` : `${labels[kind]}档案已创建${generated ? `（${String(generated)}）` : ''}。${kind === 'gateways' ? '待配置与激活，尚不代表设备在线。' : '请核对后续状态和设备关联。'}` : '修改已保存')
    } catch (reason) { if (alive.current) { setError(readableError(reason)); const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''; setUncertain(/NETWORK|HTTP_5|RESPONSE_INVALID/.test(code)) } }
    finally { locked.current = false; if (alive.current) setBusy(false) }
  }
  return <AssetDialog title={`${creating ? '新建' : '编辑'}${labels[kind]}`} onClose={dismiss}>
    {kind === 'gateways' && <p className="boundary-note">在线状态以设备回报为准。</p>}
    {uncertain && <p role="status">上次保存结果尚未确认，已暂时锁定内容。请用相同内容重试，或关闭后先核对列表。</p>}
    <form onSubmit={submit}><fieldset disabled={busy || uncertain} className="asset-fields"><div className="mutation-grid">{fields.filter(f => kind !== 'stations' || !['province','city','district','address_detail','latitude','longitude'].includes(f.key)).map(f => <label key={f.key}>{f.label}{f.required ? ' *' : ''}{f.options ? <select aria-label={f.label} required={f.required} value={values[f.key] ?? ''} onChange={e => { setDirty(true); setValues(v => ({ ...v, [f.key]: e.target.value, ...(f.key === 'station_id' ? { gateway_id: '' } : {}) })) }}><option value="">请选择</option>{f.options.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}</select> : <input aria-label={f.label} list={['province','city','district'].includes(f.key) ? `${addressListId}-${f.key}` : undefined} required={f.required} type={f.type ?? 'text'} step={f.integer ? 1 : 'any'} min={f.min} max={f.max} value={values[f.key] ?? ''} onChange={e => { setDirty(true); setValues(v => ({ ...v, [f.key]: e.target.value, ...(f.key === 'province' ? { city: '', district: '' } : f.key === 'city' ? { district: '' } : {}) })) }} />}{f.hint && <small>{f.hint}</small>}</label>)}</div>{kind === 'stations' && <StationAddressFields value={values} onChange={changeAddress} manual={manualAddress} onManualChange={setManualAddress} required={creating} />}{kind === 'stations' && <StationLocationPicker disabled={busy || uncertain} value={values} monitoring={monitoring} canConfirm={canConfirm} onMonitoringChange={next=>{setDirty(true);setMonitoringRequested(true);setMonitoring(next)}} onChange={position => { setDirty(true); setValues(v => ({ ...v, ...position }));setMonitoring(previous=>monitoringRequested ? {...defaultMonitoring(Number(position.longitude),Number(position.latitude)),enabled:previous?.enabled??true} : undefined) }} />}{kind === 'stations' && (['province','city','district'] as const).map(key => <datalist key={key} id={`${addressListId}-${key}`}>{addressValues(key).map(address => <option key={address} value={address} />)}</datalist>)}</fieldset>
    {error && <p role="alert" className="form-error">{error}</p>}<div className="drawer-actions"><button type="button" className="secondary" disabled={busy} onClick={dismiss}>取消</button><button className="primary" disabled={busy} type="submit">{busy ? '正在保存…' : creating ? '创建档案' : '保存修改'}</button></div></form>
  </AssetDialog>
}
