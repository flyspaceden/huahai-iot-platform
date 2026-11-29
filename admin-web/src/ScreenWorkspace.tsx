import { uiError } from './uiError'
import { PermissionContext, usePermissionCheck } from './PermissionContext'
import { useContext, useEffect, useMemo, useState } from 'react'
import { adminApi } from './api'
import type { AuthenticatedUser } from './types'
import './screen-tokens.css'
import './screens.css'
import PhoneChange from './PhoneChange'
import ScreenMap, { geographicMapEnabled } from './ScreenMap'
import CommandScreen, { pondScreenEnabled } from './CommandScreen'
import ScreenOverview from './ScreenOverview'
import InsurerScreen from './insurerScreen/InsurerScreen'
import type { MappedStation } from './ScreenMap'

type Channel = {asset_id?:string;point_id?:string;gateway_id:string;channel_id:string;name?:string;point_name?:string|null;metric_code?:number;unit?:string}
type Config = { channel_refs?:Array<{gateway_id:string;channel_id:string}>; schema_version: number; title: string; company_name: string; footer: string; theme: string; font_size: string; layout: string; modules: string[]; metric_codes: number[]; refresh_seconds: number; trend_hours: number }
type Screen = {can_configure?:boolean;source_type?:string;data_truth?:string; station_id: string; organization_id: string; station_name: string; slug: string; status: string; version: number; published_revision_id?: string }
type Revision = { revision_id: string; revision_no: number; config: Config; published_at: string }
type Draft = { metrics?:Metric[]; available_channels?:Channel[]; screen: Screen; draft: { version: number; config: Config } }
type Metric = {code:number;name:string;unit:string}
type Snapshot = {layout_only?:boolean;mode?:string;selection_state?:string; devices?:Record<string,unknown>[]; revision_id?: string; observations: Record<string, unknown>[]; alerts: Record<string, unknown>[]; inspections?: Record<string, unknown>[]; advice?: Record<string, unknown>[]; module_status?:Record<string,string>; retrieved_at?:string; data_truth: string; truth_label: string }
const defaults: Config = { schema_version: 1, title: '', company_name: '', footer: '', theme: 'forest', font_size: 'normal', layout: 'standard', modules: ['overview', 'metrics', 'trends', 'devices', 'alerts'], metric_codes: [], refresh_seconds: 30, trend_hours: 6 }
const labels: Record<string,string> = { overview: '基地概况', metrics: '实时指标', trends: '历史趋势', devices: '设备状态', alerts: '基地告警', inspections: '检测记录', advice: '已批准建议' }
const display = (value: unknown) => value === null || value === undefined ? '未提供' : typeof value === 'object' ? JSON.stringify(value) : String(value)
const message = (e: unknown) => uiError(e, '读取失败，请重试')

let screenAccountGeneration=0
export default function ScreenWorkspace(props:{user:AuthenticatedUser;onLogout:()=>Promise<void>}) {
 const access=useContext(PermissionContext),generation=useMemo(()=>++screenAccountGeneration,[props.user,JSON.stringify(access??props.user.functionAccess)])
 return <ScreenWorkspaceContent key={generation} {...props}/>
}
function ScreenWorkspaceContent({ user, onLogout }: { user: AuthenticatedUser; onLogout: () => Promise<void> }) {
  const [blocked,setBlocked]=useState(false)
  useEffect(()=>{const clear=()=>setBlocked(true);for(const event of ['huahai-screen-access-ended','huahai-admin-session-ended','huahai-permissions-changed'])window.addEventListener(event,clear);return()=>{for(const event of ['huahai-screen-access-ended','huahai-admin-session-ended','huahai-permissions-changed'])window.removeEventListener(event,clear)}},[])
  const [path,setPath] = useState(window.location.pathname)
  const base = path.match(/^\/screens\/base\/([^/]+)\/?$/)
  const company = path.match(/^\/screens\/company\/([^/]+)\/?$/)
  const settings = path.match(/^\/screen-settings\/(stations|organizations)\/([^/]+)\/?$/)
  const permission = usePermissionCheck()
  const access = useContext(PermissionContext) ?? user.functionAccess
  const hasManagementAccess = access
    ? access.surface_mode === 'BACKEND_AND_SCREEN' && access.effective_permissions.includes('surface.backend.access')
    : user.roles.some(role => role !== 'VIEWER' && role !== 'STATION_OPERATOR')
  // 只能进大屏的会话（办公室大屏幕账号、只看大屏的人）：读一次 /me，有手机号才显示“更换手机号”；
  // 大屏幕账号没有手机号。其他会话不多读，照旧显示。
  const screenOnly = access?.surface_mode === 'SCREEN_ONLY'
  const [hasPhone,setHasPhone]=useState(false)
  useEffect(()=>{if(!screenOnly||adminApi.mode!=='api')return;let active=true;void Promise.resolve(adminApi.read<{phone_masked?:string|null}>('/me')).then(me=>{if(active)setHasPhone(typeof me?.phone_masked==='string'&&me.phone_masked!=='')}).catch(()=>{});return()=>{active=false}},[screenOnly])
  // 保险大屏：保险电脑账号访问任何别的路径都改到 /screens/insurer；别人只有带 as_insurer（平台预览）才能打开，否则回到 /screens
  const insurerAccount = access?.surface_mode === 'INSURER_SCREEN'
  const insurerPath = /^\/screens\/insurer\/?$/.test(path)
  const preview = insurerPath && !insurerAccount && Boolean(new URLSearchParams(window.location.search).get('as_insurer'))
  useEffect(() => {
    if (insurerAccount && (path !== '/screens/insurer' || window.location.search || window.location.hash)) { window.history.replaceState(null, '', '/screens/insurer'); setPath('/screens/insurer') }
    else if (insurerPath && !insurerAccount && !preview) { window.history.replaceState(null, '', '/screens'); setPath('/screens') }
  }, [insurerAccount, insurerPath, preview, path])
  if (insurerAccount || preview) return <div className="screens-shell" data-appearance="dark"><InsurerScreen user={user} onLogout={onLogout} /></div>
  const globalRead=user.roles.some(role=>role==='PLATFORM_SUPER_ADMIN'||role==='AUDITOR')
  const needsHome = (path === '/' && !hasManagementAccess) || (path === '/screens/overview' && !globalRead && !pondScreenEnabled(user))
    || Boolean(settings && !user.roles.some(role => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN'].includes(role)))
  const openHome = (target: string) => { window.history.replaceState(null, '', target); setPath(target); setBlocked(false) }
  return <div className="screens-shell"><header className="screens-nav"><a href="/screens">华海AI农业物联网 · 基地大屏目录</a><span>{user.displayName}</span>{(!screenOnly||hasPhone)&&<PhoneChange />}{globalRead&&<a href="/screens/overview">平台总屏</a>}{hasManagementAccess&&<a href="/">管理后台</a>}{hasManagementAccess&&permission('/gateway-onboardings','POST',user.roles.some(r=>["PLATFORM_SUPER_ADMIN","ORG_ADMIN","STATION_OPERATOR"].includes(r)))&&<a href="/gateway-onboarding">新增网关接入</a>}<button onClick={() => { void onLogout() }}>退出</button></header>{blocked ? <main className="screens-main" role="alert">访问权限已变化或资源不可用，展示内容已清除。<a href="/screens">重新进入授权目录</a></main> : needsHome ? <AuthorizedScreenHome onOpen={openHome} /> : adminApi.mode !== 'api' ? <p role="alert">独立基地大屏需要在线管理服务。此演示环境不提供现场数据。</p> : path === '/screens/overview' ? (globalRead ? <ScreenOverview account={user}/> : <main className="screens-main" role="alert">当前账号无权查看平台总屏。</main>) : company ? <ScreenOverview key={company[1]} organizationId={decodeURIComponent(company[1])} account={user}/> : base ? <BaseScreen key={base[1]} slug={decodeURIComponent(base[1])} account={user} /> : settings ? <ScreenSettings kind={settings[1]} id={decodeURIComponent(settings[2])} /> : path === '/' || path === '/screens' || path === '/screens/' ? <Directory user={user} /> : <p role="alert">页面不存在</p>}</div>
}
function AuthorizedScreenHome({ onOpen }: { onOpen: (path: string) => void }) {
  const [error, setError] = useState('')
  useEffect(() => {
    let active = true
    adminApi.read<{items: Screen[]; total: number}>('/screens?limit=2&offset=0').then(result => {
      if (!active) return
      const only = result.total === 1 ? result.items[0] : null
      onOpen(only?.status === 'ACTIVE' && only.published_revision_id
        ? '/screens/base/' + encodeURIComponent(only.slug) : '/screens')
    }).catch(reason => { if (active) setError(message(reason)) })
    return () => { active = false }
  }, [])
  return <main className="screens-main" role={error ? 'alert' : 'status'}>{error
    ? <>无法读取当前账号的授权基地，请稍后重试或重新登录。</>
    : '正在打开当前账号有权限的页面…'}</main>
}
function Directory({ user }: { user: AuthenticatedUser }) {
  type Filters = {organizations:{organization_id:string;name:string}[];station_types:string[];source_types:string[]}
  type Overview = {items:MappedStation[];total:number;station_count:number;test_station_count:number;field_station_count:number;unknown_station_count?:number;gateway_count:number;sensor_count:number}
  const [items,setItems] = useState<Screen[]>([])
  const [total,setTotal] = useState<number|null>(null)
  const [retry,setRetry] = useState(0)
  const [offset,setOffset] = useState(0)
  const [error,setError] = useState('')
  const [loading,setLoading] = useState(true)
  const [organization,setOrganization] = useState(() => new URLSearchParams(window.location.search).get('organization_id') ?? '')
  const [stationType,setStationType] = useState('')
  const [source,setSource] = useState('')
  const [filters,setFilters] = useState<Filters>({organizations:[],station_types:[],source_types:[]})
  const [overview,setOverview] = useState<Overview|null>(null)
  useEffect(() => {
    let active = true
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    setItems([]);setOverview(null);setTotal(null);setLoading(true);setError('')
    const query=new URLSearchParams({limit:'20',offset:String(offset),include_overview:'true'})
    if(organization)query.set('organization_id',organization)
    if(stationType)query.set('station_type',stationType)
    if(source)query.set('source_type',source)
    const loadDirectory = () => {
    if (!active) return
    if (document.visibilityState === 'hidden') { timer=setTimeout(loadDirectory,30000);return }
    let denied = false
    const failed = (reason:unknown) => {
      if (!active) return
      if (!/ADMIN_HTTP_5\d\d|ADMIN_NETWORK_UNAVAILABLE|SCREEN_QUERY_BUSY|SCREEN_SUMMARY_TIMEOUT/.test(reason instanceof Error ? reason.message : '')) {
        denied = true;setItems([]);setOverview(null);setTotal(null)
        setFilters({organizations:[],station_types:[],source_types:[]})
      }
      setError(message(reason))
    }
    void adminApi.read<{items:Screen[];total:number;filters?:Filters;overview?:Overview}>(`/screens?${query}`,controller.signal)
      .then(r => {if(active&&!denied){setItems(r.items);setTotal(r.total);if(r.filters)setFilters(r.filters);setOverview(r.overview&&Array.isArray(r.overview.items)&&r.overview.total===r.total?r.overview:null);setError('')}})
      .catch(failed).finally(()=>{if(active){setLoading(false);timer=setTimeout(loadDirectory,30000)}})
    }
    loadDirectory()
    return ()=>{active=false;controller.abort();if(timer)clearTimeout(timer)}
  },[offset,organization,stationType,source,retry])
  const mappedStations=(overview?.items??[]).flatMap(station=>{
    const screen=items.find(item=>item.station_id===station.station_id)
    return screen?[{...station,slug:screen.slug,published_revision_id:screen.status==='ACTIVE'?screen.published_revision_id:undefined}]:[]
  })
  const mapScope=user.roles.some(role=>role==='PLATFORM_SUPER_ADMIN'||role==='AUDITOR')?'platform':'company'
  const publishedItems=items.filter(item=>item.status==='ACTIVE'&&item.published_revision_id)
  const orderedItems=[...items].sort((a,b)=>Number(b.status==='ACTIVE'&&Boolean(b.published_revision_id))-Number(a.status==='ACTIVE'&&Boolean(a.published_revision_id)))
  return <main className="screens-main">
    <header><p className="eyebrow">授权基地网络</p><h1>{mapScope==='platform'?'平台基地目录':'本公司基地目录'}</h1><p>这里列出当前账号获授权的基地。选择已发布基地进入大屏；有配置权限时，可从基地卡片进入配置或公司模板。</p></header>
    <div className="screen-editor">
      <label>公司<select value={organization} onChange={e=>{setOrganization(e.target.value);setOffset(0)}}><option value="">全部授权公司</option>{filters.organizations.map(o=><option key={o.organization_id} value={o.organization_id}>{o.name}</option>)}</select></label>
      <label>基地类型<select value={stationType} onChange={e=>{setStationType(e.target.value);setOffset(0)}}><option value="">全部类型</option>{filters.station_types.map(t=><option key={t} value={t}>{({CROP:'种植',AQUACULTURE:'水产',LIVESTOCK:'畜牧',POULTRY:'禽类',MIXED:'综合'} as Record<string,string>)[t]||t}</option>)}</select></label>
      <label>数据来源<select value={source} onChange={e=>{setSource(e.target.value);setOffset(0)}}><option value="">全部来源</option>{filters.source_types.map(t=><option key={t} value={t}>{sourceText(t)}</option>)}</select></label>
    </div>
    {loading&&<p role="status">正在读取基地…</p>}{error&&<p role="alert">{error} <button onClick={()=>setRetry(value=>value+1)}>重新读取</button></p>}
    {!loading&&!error&&<nav className="screen-directory-shortcuts" aria-label="当前页已发布基地快捷入口"><strong>已发布基地</strong>{publishedItems.length?publishedItems.map(item=><a key={item.station_id} href={`/screens/base/${encodeURIComponent(item.slug)}`}>{item.station_name} ↗</a>):<span>当前筛选页没有可进入的大屏</span>}</nav>}
    {overview&&<section className="screen-directory-map"><header><h2>{geographicMapEnabled?'授权基地地图':'授权基地地区档案'}</h2><p>{geographicMapEnabled?'地图与列表使用同一页服务端授权结果；没有坐标的基地只显示行政区域。':'地区与列表使用同一页服务端授权结果；地图底图尚待审核。'}</p></header><ScreenMap stations={mappedStations} scope={mapScope}/></section>}
    {overview&&<section aria-label="当前页授权基地统计"><p>以下统计仅覆盖当前页，基地总数见分页。</p><div className="screen-grid"><article>基地数 <strong>{overview.station_count??'未提供'}</strong></article><article>测试基地 <strong>{overview.test_station_count??'未提供'}</strong></article><article>已核验现场 <strong>{overview.field_station_count??'未提供'}</strong></article><article>待核验基地 <strong>{overview.unknown_station_count??'未提供'}</strong></article><article>网关 / 传感器 <strong>{overview.gateway_count??'未提供'} / {overview.sensor_count??'未提供'}</strong></article></div></section>}
    <div className="screen-grid">{orderedItems.map(s=><article key={s.station_id}><small>{s.status==='ACTIVE'?'已启用':s.status==='INACTIVE'?'已停用':'状态待核对'} · {s.published_revision_id?'已发布':'尚未发布'} · {s.source_type?sourceText(s.source_type):'来源待核验'} · {s.data_truth?sourceText(s.data_truth):'来源待核验'}</small><h2>{s.station_name}</h2>{s.status==='ACTIVE'&&s.published_revision_id?<a href={`/screens/base/${encodeURIComponent(s.slug)}`}>打开基地大屏 →</a>:<p>{s.status==='INACTIVE'?'大屏已停用。':s.status!=='ACTIVE'?'大屏状态待核对。':'尚未发布，配置并发布后可打开大屏。'}</p>}{s.organization_id&&<a href={'/screens/company/'+encodeURIComponent(s.organization_id)}>查看公司大屏 →</a>}{s.can_configure===true&&<div className="screen-actions"><a href={`/screen-settings/stations/${s.station_id}`}>配置大屏</a><a href={`/screen-settings/organizations/${s.organization_id}`}>公司模板</a></div>}</article>)}</div>
    {!loading&&!error&&!items.length&&<p>当前筛选没有获授权基地，请调整条件或联系管理员。</p>}
    <footer className="screen-actions"><button disabled={offset===0||loading} onClick={()=>setOffset(Math.max(0,offset-20))}>上一页</button><span>{total===null?'基地数量暂未读取':`共 ${total} 个授权基地`}</span><button disabled={total===null||offset+20>=total||loading} onClick={()=>setOffset(offset+20)}>下一页</button></footer>
  </main>
}
type Bootstrap = { metrics?:Metric[]; available_channels?:Channel[]; screen: Screen; station: Record<string, unknown>; revision: Revision }
function StationScreen({ slug }: {slug:string}) {
  const [boot,setBoot]=useState<Bootstrap|null>(null); const [snapshot,setSnapshot]=useState<Snapshot|null>(null); const [error,setError]=useState('')
  useEffect(()=>{let active=true;const controller=new AbortController();let timer:ReturnType<typeof setTimeout>; const load=async()=>{try{const b=await adminApi.read<Bootstrap>(`/screens/${encodeURIComponent(slug)}/bootstrap`,controller.signal);const s=await adminApi.read<Snapshot>(`/screens/${encodeURIComponent(slug)}/snapshot`,controller.signal);if(s.revision_id && s.revision_id!==b.revision.revision_id) throw new Error('配置版本更新中，请稍后刷新');if(active){setBoot(b);setSnapshot(s);setError('');timer=setTimeout(()=>{void load()},b.revision.config.refresh_seconds*1000)}}catch(e){if(active){const raw=e instanceof Error?e.message:'';const reason=message(e);if(!/ADMIN_HTTP_5\d\d|ADMIN_NETWORK_UNAVAILABLE|SCREEN_QUERY_BUSY|SCREEN_SUMMARY_TIMEOUT/.test(raw)){setBoot(null);setSnapshot(null)}setError(reason);timer=setTimeout(()=>{void load()},30000)}}};void load();return()=>{active=false;controller.abort();clearTimeout(timer)}},[slug])
  if(error&&(!boot||!snapshot))return <main className="screens-main" role="alert">基地大屏不可用：{error}</main>
  if(!boot||!snapshot)return <main className="screens-main" role="status">正在核验基地权限并读取数据…</main>
  return <ScreenView refreshError={error} config={boot.revision.config} station={boot.screen.station_name} snapshot={snapshot} slug={slug} stationDetails={boot.station} metrics={boot.metrics} channels={boot.available_channels} />
}
function BaseScreen({ slug, account }: {slug:string;account:AuthenticatedUser}) {
  if (!pondScreenEnabled(account)) return <StationScreen slug={slug}/>
  return <CommandScreen account={account} scope="base" title="基地大屏" stations={[{station_id:slug,station_name:'基地大屏',slug}]} selectedId={slug} data={null} navigation={<a href="/screens">切换授权基地 →</a>}/>
}

const sourceText=(v:unknown)=>({TEST_GENERATOR:'测试生成数据',DEVICE:'现场设备',MANUAL:'人工录入',LAB:'实验室',AI_DERIVED:'AI分析',ADMIN_MANAGED:'管理建档',LEGACY_IMPORT:'历史导入',UNAVAILABLE:'暂不可用',UNKNOWN:'来源待核验',TEST_ONLY:'仅测试数据',FIELD_UNVERIFIED:'现场来源待核验',FIELD_VERIFIED:'现场来源已核验'} as Record<string,string>)[String(v)]||display(v)
const shortIdentifier=(value:unknown)=>{const id=display(value);return /^[0-9a-f]{8}-[0-9a-f-]{20,}$/i.test(id)?`${id.slice(0,8)}…${id.slice(-4)}`:id}
const factValue=(status:unknown,count:number)=>status==='DISABLED'?'未启用':status==='UNAVAILABLE'?'不可用':String(count)
export function ScreenView({config,station,snapshot,preview=false,slug,stationDetails,metrics=[],channels=[],layoutOnly=false,refreshError=''}:{refreshError?:string;layoutOnly?:boolean;config:Config;station:string;snapshot?:Snapshot;preview?:boolean;slug?:string;stationDetails?:Record<string,unknown>;metrics?:Metric[];channels?:Channel[]}) {
  layoutOnly=preview&&(layoutOnly||snapshot?.layout_only===true)
  if(layoutOnly){snapshot={layout_only:true,mode:'LAYOUT_ONLY',selection_state:'POND_SELECTION_REQUIRED',observations:[],alerts:[],devices:[],inspections:[],advice:[],module_status:Object.fromEntries(config.modules.map(name=>[name,'POND_SELECTION_REQUIRED'])),data_truth:snapshot?.data_truth??'UNKNOWN',truth_label:'布局预览，选塘后查看数据'};metrics=[];channels=[]}
  const visibleChannels=channels.filter(c=>!config.channel_refs?.length||config.channel_refs.some(r=>r.gateway_id===c.gateway_id&&r.channel_id===c.channel_id))
  const mergedMetrics=[...metrics]
  visibleChannels.forEach(c=>{if(c.metric_code!=null&&!mergedMetrics.some(m=>m.code===c.metric_code))mergedMetrics.push({code:c.metric_code,name:c.name??String(c.metric_code),unit:c.unit??''})})
  const id=String(stationDetails?.station_id??slug??station)
  const mappedStation:MappedStation={organization_id:typeof stationDetails?.organization_id==='string'?stationDetails.organization_id:undefined,station_id:id,station_name:station,province:typeof stationDetails?.province==='string'?stationDetails.province:null,city:typeof stationDetails?.city==='string'?stationDetails.city:null,latitude:typeof stationDetails?.latitude==='number'?stationDetails.latitude:null,longitude:typeof stationDetails?.longitude==='number'?stationDetails.longitude:null,data_truth:typeof stationDetails?.data_truth==='string'?stationDetails.data_truth:undefined,source_type:typeof stationDetails?.source_type==='string'?stationDetails.source_type:undefined}
  const rows=snapshot?.observations??[],status=snapshot?.module_status??{}
  const recent=rows.filter(row=>Date.now()-Date.parse(String(row.observed_at))>=0&&Date.now()-Date.parse(String(row.observed_at))<3600000).length
  const earlier=rows.filter(row=>Date.now()-Date.parse(String(row.observed_at))>=3600000).length
  const needsReview=rows.filter(row=>row.invalidated===true||String(row.quality??row.quality_status)==='BAD').length
  const configuredProbes=new Set(channels.filter(c=>c.asset_id).map(c=>`${c.gateway_id}:${c.asset_id}`)).size
  const fact=(label:string,value:unknown,note:string)=><article><div><span>{label}</span><small>{note}</small></div><strong>{display(value)}</strong></article>
  return <CommandScreen scope="base" title={config.title||station} stations={[mappedStation]} selectedId={id} config={config} preview={preview}
    data={snapshot?{slug:preview?'':slug??'',boot:{revision:{revision_id:snapshot.revision_id??'',config}},snapshot,metrics:mergedMetrics,channels:visibleChannels}:null}
    navigation={!preview&&<>{refreshError&&<span className="command-refresh-warning" role="status">实时数据刷新失败，当前保留上一次结果；历史查询继续。{refreshError}</span>}<a href="/screens">切换授权基地 →</a><small>当前范围：仅 {station}</small></>}
    unavailable={layoutOnly?'布局预览，发布后选择塘口查看数据':refreshError}
    stats={layoutOnly?<div className="command-kpis" aria-label="当前塘口监测概览">{['测点','通道','网关','探头','活动预警'].map(label=><article key={label}><span>{label}</span><strong>—</strong></article>)}</div>:<div className="command-kpis" aria-label="当前基地运营概览">{fact('本站观测',factValue(status.metrics,rows.length),`${recent} 项近 1 小时 · ${earlier} 项较早读数`)}{fact('异常读数',factValue(status.metrics,needsReview),'仅统计明确异常或已作废观测')}{fact('登记网关',stationDetails?.gateway_count,'登记数量，不代表在线')}{fact(configuredProbes?'采集探头':'登记传感器',configuredProbes||stationDetails?.sensor_count,configuredProbes?'已生效配置中的实体探头':'旧版设备档案')}{fact('本站待处置提醒',factValue(status.alerts,snapshot?.alerts.length??0),'仅本站开放记录')}</div>}/>
}
type SelectionMode = 'all' | 'selected'
function ConfigEditor({value,onChange,channels=[],metrics=[],channelMode,metricMode,onChannelMode,onMetricMode}: {value:Config;onChange:(v:Config)=>void;channels?:Channel[];metrics?:Metric[];channelMode:SelectionMode;metricMode:SelectionMode;onChannelMode:(mode:SelectionMode)=>void;onMetricMode:(mode:SelectionMode)=>void}) {
  const field=(key:keyof Config,v:unknown)=>onChange({...value,[key]:v})
  return <div className="screen-config-editor">
    <section className="screen-config-panel" aria-labelledby="screen-config-basics">
      <h2 id="screen-config-basics">1 外观与刷新</h2>
      <div className="screen-config-fields">
        {(['title','company_name','footer'] as const).map((key,index)=><label key={key}>{['大屏标题','公司名称','页脚'][index]}<input value={value[key]} maxLength={200} onChange={event=>field(key,event.target.value)}/></label>)}
        <label>主题<select value={value.theme} onChange={event=>field('theme',event.target.value)}><option value="forest">田野绿</option><option value="ocean">海洋蓝</option><option value="slate">石墨灰</option></select></label>
        <label>字号<select value={value.font_size} onChange={event=>field('font_size',event.target.value)}><option value="normal">标准</option><option value="large">大字</option></select></label>
        <label>布局<select value={value.layout} onChange={event=>field('layout',event.target.value)}><option value="standard">标准</option><option value="wide">宽屏</option></select></label>
        <label>刷新间隔<select value={value.refresh_seconds} onChange={event=>field('refresh_seconds',Number(event.target.value))}>{[15,30,60].map(seconds=><option key={seconds} value={seconds}>{seconds} 秒</option>)}</select></label>
        <label>趋势时间窗<select value={value.trend_hours} onChange={event=>field('trend_hours',Number(event.target.value))}>{[1,6,24].map(hours=><option key={hours} value={hours}>{hours} 小时</option>)}</select></label>
      </div>
    </section>
    <section className="screen-config-panel" aria-labelledby="screen-config-content">
      <h2 id="screen-config-content">2 栏目与测点</h2>
      <div className="screen-config-choices">
        <fieldset><legend>展示栏目</legend><div className="screen-config-choice-list">{Object.entries(labels).map(([key,label])=><label key={key}><input type="checkbox" checked={value.modules.includes(key)} onChange={event=>field('modules',event.target.checked?[...value.modules,key]:value.modules.filter(module=>module!==key))}/>{label}</label>)}</div></fieldset>
        <fieldset><legend>播放顺序</legend><p className="screen-config-hint">上方勾选的栏目按此顺序展示。</p><div className="screen-config-order">{value.modules.map((module,index)=><div key={module}><span>{labels[module]||module}</span><button type="button" disabled={index===0} onClick={()=>{const modules=[...value.modules];[modules[index-1],modules[index]]=[modules[index],modules[index-1]];field('modules',modules)}}>上移</button></div>)}</div></fieldset>
        {channels.length>0&&<fieldset><legend>物理通道</legend><div className="screen-config-modes"><label><input type="radio" name="screen-channel-mode" checked={channelMode==='all'} onChange={()=>onChannelMode('all')}/>展示全部已应用通道</label><label><input type="radio" name="screen-channel-mode" checked={channelMode==='selected'} onChange={()=>onChannelMode('selected')}/>只展示所选通道</label></div>{channelMode==='selected'&&<><div className="screen-config-choice-list">{channels.map(channel=><label key={`${channel.gateway_id}:${channel.channel_id}`}><input type="checkbox" checked={value.channel_refs?.some(ref=>ref.gateway_id===channel.gateway_id&&ref.channel_id===channel.channel_id)??false} onChange={event=>field('channel_refs',event.target.checked?[...(value.channel_refs||[]),{gateway_id:channel.gateway_id,channel_id:channel.channel_id}]:(value.channel_refs||[]).filter(ref=>!(ref.gateway_id===channel.gateway_id&&ref.channel_id===channel.channel_id)))}/><span>{channel.point_name?.trim()?`${channel.point_name.trim()} · `:''}{channel.name||channel.channel_id} · {channel.metric_code} {channel.unit}<small>网关 {shortIdentifier(channel.gateway_id)}</small></span></label>)}</div>{!value.channel_refs?.length&&<p className="screen-config-warning" role="alert">请至少选择一条物理通道后保存。</p>}</>}</fieldset>}
        {metrics.length>0&&<fieldset><legend>传统传感器指标</legend><div className="screen-config-modes"><label><input type="radio" name="screen-metric-mode" checked={metricMode==='all'} onChange={()=>onMetricMode('all')}/>展示全部可用指标</label><label><input type="radio" name="screen-metric-mode" checked={metricMode==='selected'} onChange={()=>onMetricMode('selected')}/>只展示所选指标</label></div>{metricMode==='selected'&&<><div className="screen-config-choice-list">{metrics.map(metric=><label key={metric.code}><input type="checkbox" checked={value.metric_codes.includes(metric.code)} onChange={event=>field('metric_codes',event.target.checked?[...value.metric_codes,metric.code]:value.metric_codes.filter(code=>code!==metric.code))}/>{metric.name} · {metric.unit}</label>)}</div>{!value.metric_codes.length&&<p className="screen-config-warning" role="alert">请至少选择一项传统传感器指标后保存。</p>}</>}</fieldset>}
      </div>
    </section>
  </div>
}
const configFieldNames:Record<string,string>={title:'大屏标题',company_name:'公司名称',footer:'页脚',theme:'主题',font_size:'字号',layout:'布局',modules:'展示栏目',metric_codes:'传统传感器指标',channel_refs:'物理通道',refresh_seconds:'刷新间隔',trend_hours:'趋势时间窗',schema_version:'配置格式'}
const publishedTime=(value:string)=>Number.isFinite(Date.parse(value))?new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(value)):'时间待核验'
function configValueText(key:string,value:unknown) {
  if(key==='modules'&&Array.isArray(value))return value.map(module=>labels[String(module)]||String(module)).join('、')||'未启用'
  if(key==='channel_refs'&&Array.isArray(value))return value.length?value.length+' 条物理通道':'全部已应用通道'
  if(key==='metric_codes'&&Array.isArray(value))return value.length?value.length+' 项传统指标':'全部可用指标'
  if(key==='theme')return ({forest:'田野绿',ocean:'海洋蓝',slate:'石墨灰'} as Record<string,string>)[String(value)]||display(value)
  if(key==='font_size')return value==='large'?'大字':'标准'
  if(key==='layout')return value==='wide'?'宽屏':'标准'
  return display(value)
}
function ScreenSettings({kind,id}:{kind:string;id:string}) {
  const company=kind==='organizations'
  const prefix='/'+kind+'/'+encodeURIComponent(id)
  const endpoint=company?prefix+'/screen-profile':prefix+'/screen-draft'
  const [config,setConfig]=useState<Config>(defaults)
  const [record,setRecord]=useState<Draft|null>(null)
  const [version,setVersion]=useState(0)
  const [history,setHistory]=useState<Revision[]>([])
  const [error,setError]=useState('')
  const [notice,setNotice]=useState('')
  const [busy,setBusy]=useState(false)
  const [loaded,setLoaded]=useState(false)
  const [preview,setPreview]=useState<Config|null>(null)
  const [previewLayoutOnly,setPreviewLayoutOnly]=useState(false)
  const [previewData,setPreviewData]=useState<Snapshot|undefined>()
  const [previewStation,setPreviewStation]=useState<Record<string,unknown>|undefined>()
  const [reason,setReason]=useState('')
  const [saved,setSaved]=useState('')
  const [modes,setModes]=useState<{channels:SelectionMode;metrics:SelectionMode}>({channels:'all',metrics:'all'})

  const load=async()=>{
    setError('');setLoaded(false);setPreview(null);setPreviewLayoutOnly(false);setPreviewData(undefined);setPreviewStation(undefined)
    try{
      if(company){
        const result=await adminApi.read<{version:number;config:Config}>(endpoint)
        setRecord(null);setHistory([]);setConfig(result.config);setVersion(result.version);setSaved(JSON.stringify(result.config))
        setModes({channels:'all',metrics:'all'})
      }else{
        const result=await adminApi.read<Draft>(endpoint)
        const revisions=await adminApi.read<{items:Revision[]}>(prefix+'/screen-revisions')
        setRecord(result);setConfig(result.draft.config);setVersion(result.draft.version);setSaved(JSON.stringify(result.draft.config));setHistory(revisions.items)
        setModes({channels:result.draft.config.channel_refs?.length?'selected':'all',metrics:result.draft.config.metric_codes.length?'selected':'all'})
      }
      setLoaded(true)
    }catch(cause){setRecord(null);setHistory([]);setError(message(cause))}
  }
  useEffect(()=>{void load()},[endpoint])
  const action=async(task:()=>Promise<void>)=>{
    setBusy(true);setError('');setNotice('')
    try{await task()}catch(cause){setPreview(null);setError(message(cause))}finally{setBusy(false)}
  }
  const updateConfig=(next:Config)=>{setConfig(next);setPreview(null);setNotice('')}
  const updateMode=(which:'channels'|'metrics',mode:SelectionMode)=>{
    setModes(current=>({...current,[which]:mode}))
    if(mode==='all')updateConfig({...config,[which==='channels'?'channel_refs':'metric_codes']:[]})
    else setPreview(null)
  }
  const pendingChannels=modes.channels==='selected'&&Boolean(record?.available_channels?.length)&&!config.channel_refs?.length
  const pendingMetrics=modes.metrics==='selected'&&Boolean(record?.metrics?.length)&&!config.metric_codes.length
  const pendingSelection=pendingChannels||pendingMetrics
  const dirty=JSON.stringify(config)!==saved
  useEffect(()=>{
    if(!dirty&&!pendingSelection)return
    const warn=(event:BeforeUnloadEvent)=>{event.preventDefault();event.returnValue=''}
    window.addEventListener('beforeunload',warn)
    return()=>window.removeEventListener('beforeunload',warn)
  },[dirty,pendingSelection])
  const reread=()=>{if((dirty||pendingSelection)&&!window.confirm('重新读取会丢失尚未保存的修改，确定继续吗？'))return;void load()}
  const currentRevision=history.find(item=>item.revision_id===record?.screen.published_revision_id)
  const changedKeys=currentRevision?Object.keys(config).filter(key=>JSON.stringify(currentRevision.config[key as keyof Config])!==JSON.stringify(config[key as keyof Config])):[]
  const canSave=!busy&&!pendingSelection&&(dirty||version===0)
  const canPreview=!company&&!busy&&!pendingSelection&&!dirty&&version>0
  const canPublish=!busy&&!pendingSelection&&!dirty&&version>0&&Boolean(reason.trim())&&(company||Boolean(preview))

  return <main className="screens-main screen-settings-page">
    <header className="screen-settings-heading"><div><p className="eyebrow">{company?'公司默认模板':'独立基地大屏'}</p><h1>{company?'公司品牌与默认模板':'基地大屏配置'}</h1></div><div className="screen-settings-heading-actions"><a href="/screens">返回基地目录</a><button type="button" disabled={busy} onClick={reread}>重新读取</button></div></header>
    <p className="screen-config-intro">{company?'公司模板供基地采用，不是独立播放的公司大屏；模板发布不会自动覆盖各基地。':'修改草稿不会影响当前播放；保存后须预览，再填写原因发布。'}</p>
    {error&&<p role="alert">{error}</p>}{notice&&<p role="status">{notice}</p>}
    {loaded&&<>
      <div className="screen-settings-status" aria-label="大屏配置状态"><span>{company?'公司模板':currentRevision?'当前播放：第 '+currentRevision.revision_no+' 版':'尚未发布'}</span><span>草稿：第 {version} 版 · {pendingSelection?'测点选择未完成':dirty?'有未保存修改':'已保存'}</span>{!company&&<span>预览：{preview?'已完成':'待完成'}</span>}{currentRevision&&record?.screen.slug&&<a href={'/screens/base/'+encodeURIComponent(record.screen.slug)}>查看当前播放大屏</a>}</div>
      <ConfigEditor value={config} onChange={updateConfig} metrics={record?.metrics} channels={record?.available_channels} channelMode={modes.channels} metricMode={modes.metrics} onChannelMode={mode=>updateMode('channels',mode)} onMetricMode={mode=>updateMode('metrics',mode)}/>
      <section className="screen-config-panel screen-config-save" aria-labelledby="screen-config-save-title"><h2 id="screen-config-save-title">3 保存与预览</h2><p>先保存草稿；基地大屏预览只读取已保存的版本。</p>{pendingSelection&&<p className="screen-config-warning">请完成上方测点选择后保存。</p>}<div className="screen-config-actions"><button type="button" disabled={!canSave} onClick={()=>void action(async()=>{await adminApi.mutate(endpoint,'PATCH',{expected_version:version,config});await load();setNotice('草稿已保存')})}>保存草稿</button>{!company&&<button type="button" disabled={busy||dirty||pendingSelection} onClick={()=>void action(async()=>{const profile=await adminApi.read<{published_revision_id:string|null;revisions:Revision[]}>( '/organizations/'+record?.screen.organization_id+'/screen-profile');const revision=profile.revisions.find(item=>item.revision_id===profile.published_revision_id);if(!revision)throw new Error('公司尚未发布模板');const next={...revision.config,title:record?.screen.station_name||config.title,metric_codes:config.metric_codes,channel_refs:config.channel_refs||[]};updateConfig(next);setModes({channels:next.channel_refs.length?'selected':'all',metrics:next.metric_codes.length?'selected':'all'});setNotice('已载入公司模板，请核对、保存并预览后发布。')})}>采用公司已发布模板</button>}{!company&&<button type="button" disabled={!canPreview} onClick={()=>void action(async()=>{const result=await adminApi.mutate<Draft&{layout_only?:boolean;mode?:string;selection_state?:string;snapshot:Snapshot;station:Record<string,unknown>}>(prefix+'/screen-preview','POST',{});const marked=result.layout_only!==undefined||result.mode!==undefined||result.selection_state!==undefined||result.snapshot?.layout_only!==undefined||result.snapshot?.mode!==undefined||result.snapshot?.selection_state!==undefined;if(marked&&(result.layout_only!==true||result.mode!=='LAYOUT_ONLY'||result.selection_state!=='POND_SELECTION_REQUIRED'||result.snapshot?.layout_only!==true||result.snapshot?.mode!=='LAYOUT_ONLY'||result.snapshot?.selection_state!=='POND_SELECTION_REQUIRED'))throw new Error('布局预览范围未能核实，请重新读取');setPreviewLayoutOnly(marked);setPreview(result.draft.config);setPreviewData(result.snapshot);setPreviewStation(result.station)})}>预览已保存草稿</button>}</div></section>
      {preview&&<details className="screen-config-preview" open><summary>已保存草稿预览</summary><div className="screen-config-preview-window"><ScreenView config={preview} station={record?.screen.station_name||'当前基地'} snapshot={previewData} layoutOnly={previewLayoutOnly} stationDetails={previewStation} metrics={record?.metrics} channels={record?.available_channels} preview/></div></details>}
      <section className="screen-config-panel screen-config-publish" aria-labelledby="screen-config-publish-title"><h2 id="screen-config-publish-title">4 发布与回滚</h2><p>{company?'发布后，各基地仍需分别采用并发布。':'发布会把已保存草稿作为新版本；当前播放内容只在发布后改变。'}</p>{!company&&currentRevision&&<details><summary>与当前播放版本的差异（{changedKeys.length} 项）</summary>{changedKeys.length?<table><thead><tr><th>配置项</th><th>当前播放</th><th>草稿</th></tr></thead><tbody>{changedKeys.map(key=><tr key={key}><td>{configFieldNames[key]||key}</td><td>{configValueText(key,currentRevision.config[key as keyof Config])}</td><td>{configValueText(key,config[key as keyof Config])}</td></tr>)}</tbody></table>:<p>草稿与当前播放版本一致。</p>}</details>}<label className="screen-config-reason">发布或回滚原因<input value={reason} onChange={event=>setReason(event.target.value)} placeholder="简述此次修改的原因"/></label><button type="button" disabled={!canPublish} onClick={()=>void action(async()=>{await adminApi.mutate(company?endpoint+'/publish':prefix+'/screen-publish','POST',company?{expected_version:version,reason}:{expected_draft_version:version,expected_screen_version:record?.screen.version,reason});await load();setReason('');setNotice('配置已发布')})}>确认发布已保存配置</button>{!company&&!preview&&<small>基地大屏须先预览已保存草稿，发布按钮才会启用。</small>}</section>
      {!company&&<section className="screen-config-history" aria-labelledby="screen-config-history-title"><h2 id="screen-config-history-title">发布历史</h2><p>回滚会创建新的发布版本，不会改写旧版本。请先填写上方原因。</p><div>{[...history].sort((a,b)=>b.revision_no-a.revision_no).map(revision=><article key={revision.revision_id}><div><strong>第 {revision.revision_no} 版 {revision.revision_id===record?.screen.published_revision_id&&<span>当前播放</span>}</strong><small><time dateTime={revision.published_at}>{publishedTime(revision.published_at)}（北京）</time></small><p>{revision.config.title}</p></div><button type="button" disabled={busy||!reason.trim()} onClick={()=>void action(async()=>{await adminApi.mutate(prefix+'/screen-rollback','POST',{revision_id:revision.revision_id,expected_screen_version:record?.screen.version,reason});await load();setReason('');setNotice('已从历史内容创建新的发布版本')})}>回滚到此配置</button></article>)}</div></section>}
    </>}
  </main>
}
