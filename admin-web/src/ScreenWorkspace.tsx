import { useEffect, useRef, useState } from 'react'
import { adminApi } from './api'
import type { AuthenticatedUser } from './types'
import './screens.css'
import PhoneChange from './PhoneChange'
import ScreenMap, { geographicMapEnabled } from './ScreenMap'
import ScreenCapabilities from './ScreenCapabilities'
import ScreenOverview from './ScreenOverview'
import { ScreenDisplayControls, useScreenDisplay } from './ScreenDisplayControls'
import type { MappedStation } from './ScreenMap'

type Channel = {gateway_id:string;channel_id:string;name?:string;point_name?:string|null;metric_code?:number;unit?:string}
type Config = { channel_refs?:Array<{gateway_id:string;channel_id:string}>; schema_version: number; title: string; company_name: string; footer: string; theme: string; font_size: string; layout: string; modules: string[]; metric_codes: number[]; refresh_seconds: number; trend_hours: number }
type Screen = {can_configure?:boolean;source_type?:string;data_truth?:string; station_id: string; organization_id: string; station_name: string; slug: string; status: string; version: number; published_revision_id?: string }
type Revision = { revision_id: string; revision_no: number; config: Config; published_at: string }
type Draft = { metrics?:Metric[]; available_channels?:Channel[]; screen: Screen; draft: { version: number; config: Config } }
type Metric = {code:number;name:string;unit:string}
type Bootstrap = { metrics?:Metric[]; available_channels?:Channel[]; screen: Screen; station: Record<string, unknown>; revision: Revision }
type Snapshot = { devices?:Record<string,unknown>[]; revision_id?: string; observations: Record<string, unknown>[]; alerts: Record<string, unknown>[]; inspections?: Record<string, unknown>[]; advice?: Record<string, unknown>[]; module_status?:Record<string,string>; retrieved_at?:string; data_truth: string; truth_label: string }
const defaults: Config = { schema_version: 1, title: '', company_name: '', footer: '', theme: 'forest', font_size: 'normal', layout: 'standard', modules: ['overview', 'metrics', 'trends', 'devices', 'alerts'], metric_codes: [], refresh_seconds: 30, trend_hours: 6 }
const labels: Record<string,string> = { overview: '基地概况', metrics: '实时指标', trends: '历史趋势', devices: '设备状态', alerts: '基地告警', inspections: '检测记录', advice: '已批准建议' }
const display = (value: unknown) => value === null || value === undefined ? '未提供' : typeof value === 'object' ? JSON.stringify(value) : String(value)
const message = (e: unknown) => e instanceof Error ? e.message : '读取失败，请重试'

export default function ScreenWorkspace({ user, onLogout }: { user: AuthenticatedUser; onLogout: () => Promise<void> }) {
  const [blocked,setBlocked]=useState(false)
  useEffect(()=>{const clear=()=>setBlocked(true);window.addEventListener('huahai-screen-access-ended',clear);return()=>window.removeEventListener('huahai-screen-access-ended',clear)},[])
  const path = window.location.pathname
  const base = path.match(/^\/screens\/base\/([^/]+)\/?$/)
  const settings = path.match(/^\/screen-settings\/(stations|organizations)\/([^/]+)\/?$/)
  const hasManagementAccess=user.roles.some(role=>role!=='VIEWER'&&role!=='STATION_OPERATOR')
  const globalRead=user.roles.some(role=>role==='PLATFORM_SUPER_ADMIN'||role==='AUDITOR')
  return <div className="screens-shell"><header className="screens-nav"><a href="/screens">华海农业 · 基地大屏目录</a><span>{user.displayName}</span><PhoneChange />{globalRead&&<a href="/screens/overview">平台总屏</a>}{hasManagementAccess&&<a href="/">管理后台</a>}<button onClick={() => { void onLogout() }}>退出</button></header>{blocked ? <main className="screens-main" role="alert">访问权限已变化或资源不可用，展示内容已清除。<a href="/screens">重新进入授权目录</a></main> : adminApi.mode !== 'api' ? <p role="alert">独立基地大屏需要在线管理服务。此演示环境不提供现场数据。</p> : path === '/screens/overview' ? (globalRead ? <ScreenOverview/> : <main className="screens-main" role="alert">当前账号无权查看平台总屏。</main>) : base ? <BaseScreen key={base[1]} slug={decodeURIComponent(base[1])} /> : settings ? <ScreenSettings kind={settings[1]} id={decodeURIComponent(settings[2])} /> : path === '/' || path === '/screens' || path === '/screens/' ? <Directory user={user} /> : <p role="alert">页面不存在</p>}</div>
}
function Directory({ user }: { user: AuthenticatedUser }) {
  type Filters = {organizations:{organization_id:string;name:string}[];station_types:string[];source_types:string[]}
  type Overview = {items:MappedStation[];station_count:number;test_station_count:number;field_station_count:number;unknown_station_count?:number;gateway_count:number;sensor_count:number}
  const [items,setItems] = useState<Screen[]>([])
  const [total,setTotal] = useState(0)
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
    setItems([]);setOverview(null);setLoading(true);setError('')
    const query=new URLSearchParams({limit:'20',offset:String(offset)})
    if(organization)query.set('organization_id',organization)
    if(stationType)query.set('station_type',stationType)
    if(source)query.set('source_type',source)
    void Promise.all([
      adminApi.read<{items:Screen[];total:number;filters?:Filters}>(`/screens?${query}`),
      adminApi.read<Overview>(`/screen-overview?${query}`),
    ]).then(([r,summary]) => {
      if(active){setItems(r.items);setTotal(r.total);if(r.filters)setFilters(r.filters);setOverview(summary)}
    }).catch(e=>{if(active)setError(message(e))}).finally(()=>{if(active)setLoading(false)})
    return ()=>{active=false}
  },[offset,organization,stationType,source])
  const mappedStations=(overview?.items??[]).flatMap(station=>{
    const screen=items.find(item=>item.station_id===station.station_id)
    return screen?[{...station,slug:screen.slug,published_revision_id:screen.published_revision_id}]:[]
  })
  const mapScope=user.roles.some(role=>role==='PLATFORM_SUPER_ADMIN'||role==='AUDITOR')?'platform':'company'
  const publishedItems=items.filter(item=>item.published_revision_id)
  const orderedItems=[...items].sort((a,b)=>Number(Boolean(b.published_revision_id))-Number(Boolean(a.published_revision_id)))
  return <main className="screens-main">
    <header><p className="eyebrow">授权基地网络</p><h1>{mapScope==='platform'?'平台基地目录':'本公司基地目录'}</h1><p>这里列出当前账号获授权的基地。选择已发布基地进入大屏；有配置权限时，可从基地卡片进入配置或公司模板。</p></header>
    <div className="screen-editor">
      <label>公司<select value={organization} onChange={e=>{setOrganization(e.target.value);setOffset(0)}}><option value="">全部授权公司</option>{filters.organizations.map(o=><option key={o.organization_id} value={o.organization_id}>{o.name}</option>)}</select></label>
      <label>基地类型<select value={stationType} onChange={e=>{setStationType(e.target.value);setOffset(0)}}><option value="">全部类型</option>{filters.station_types.map(t=><option key={t} value={t}>{({CROP:'种植',AQUACULTURE:'水产',LIVESTOCK:'畜牧',POULTRY:'禽类',MIXED:'综合'} as Record<string,string>)[t]||t}</option>)}</select></label>
      <label>数据来源<select value={source} onChange={e=>{setSource(e.target.value);setOffset(0)}}><option value="">全部来源</option>{filters.source_types.map(t=><option key={t} value={t}>{sourceText(t)}</option>)}</select></label>
    </div>
    {loading&&<p role="status">正在读取基地…</p>}{error&&<p role="alert">{error}</p>}
    {!loading&&!error&&<nav className="screen-directory-shortcuts" aria-label="当前页已发布基地快捷入口"><strong>已发布基地</strong>{publishedItems.length?publishedItems.map(item=><a key={item.station_id} href={`/screens/base/${encodeURIComponent(item.slug)}`}>{item.station_name} ↗</a>):<span>当前筛选页没有可进入的大屏</span>}</nav>}
    {overview&&<section className="screen-directory-map"><header><h2>{geographicMapEnabled?'授权基地地图':'授权基地地区档案'}</h2><p>{geographicMapEnabled?'地图与列表使用同一页服务端授权结果；没有坐标的基地只显示行政区域。':'地区与列表使用同一页服务端授权结果；地图底图尚待审核。'}</p></header><ScreenMap stations={mappedStations} scope={mapScope}/></section>}
    {overview&&<section aria-label="当前页授权基地统计"><p>以下统计仅覆盖当前页，基地总数见分页。</p><div className="screen-grid"><article>基地数 <strong>{overview.station_count??'未提供'}</strong></article><article>测试基地 <strong>{overview.test_station_count??'未提供'}</strong></article><article>已核验现场 <strong>{overview.field_station_count??'未提供'}</strong></article><article>待核验基地 <strong>{overview.unknown_station_count??'未提供'}</strong></article><article>网关 / 传感器 <strong>{overview.gateway_count??'未提供'} / {overview.sensor_count??'未提供'}</strong></article></div></section>}
    <div className="screen-grid">{orderedItems.map(s=><article key={s.station_id}><small>{s.status==='ACTIVE'?'已启用':'未启用'} · {s.published_revision_id?'已发布':'尚未发布'} · {s.source_type?sourceText(s.source_type):'来源待核验'} · {s.data_truth?sourceText(s.data_truth):'来源待核验'}</small><h2>{s.station_name}</h2>{s.published_revision_id?<a href={`/screens/base/${encodeURIComponent(s.slug)}`}>打开基地大屏 →</a>:<p>尚未发布，配置并发布后可打开大屏。</p>}{s.can_configure===true&&<div className="screen-actions"><a href={`/screen-settings/stations/${s.station_id}`}>配置大屏</a><a href={`/screen-settings/organizations/${s.organization_id}`}>公司模板</a></div>}</article>)}</div>
    {!loading&&!error&&!items.length&&<p>当前筛选没有获授权基地，请调整条件或联系管理员。</p>}
    <footer className="screen-actions"><button disabled={offset===0||loading} onClick={()=>setOffset(Math.max(0,offset-20))}>上一页</button><span>共 {total} 个授权基地</span><button disabled={offset+20>=total||loading} onClick={()=>setOffset(offset+20)}>下一页</button></footer>
  </main>
}
function BaseScreen({ slug }: {slug:string}) {
  const [boot,setBoot]=useState<Bootstrap|null>(null); const [snapshot,setSnapshot]=useState<Snapshot|null>(null); const [error,setError]=useState('')
  useEffect(()=>{let active=true;let timer:ReturnType<typeof setTimeout>; const load=async()=>{try{const b=await adminApi.read<Bootstrap>(`/screens/${encodeURIComponent(slug)}/bootstrap`);const s=await adminApi.read<Snapshot>(`/screens/${encodeURIComponent(slug)}/snapshot`);if(s.revision_id && s.revision_id!==b.revision.revision_id) throw new Error('配置版本更新中，请稍后刷新');if(active){setBoot(b);setSnapshot(s);setError('');timer=setTimeout(()=>{void load()},b.revision.config.refresh_seconds*1000)}}catch(e){if(active){setBoot(null);setSnapshot(null);setError(message(e));timer=setTimeout(()=>{void load()},30000)}}};void load();return()=>{active=false;clearTimeout(timer)}},[slug])
  if(error)return <main className="screens-main" role="alert">基地大屏不可用：{error}</main>
  if(!boot||!snapshot)return <main className="screens-main" role="status">正在核验基地权限并读取数据…</main>
  return <ScreenView config={boot.revision.config} station={boot.screen.station_name} snapshot={snapshot} slug={slug} stationDetails={boot.station} metrics={boot.metrics} channels={boot.available_channels} />
}
const sourceText=(v:unknown)=>({TEST_GENERATOR:'测试生成数据',DEVICE:'现场设备',MANUAL:'人工录入',LAB:'实验室',AI_DERIVED:'AI分析',ADMIN_MANAGED:'管理建档',LEGACY_IMPORT:'历史导入',UNAVAILABLE:'暂不可用',UNKNOWN:'来源待核验',TEST_ONLY:'仅测试数据',FIELD_UNVERIFIED:'现场来源待核验',FIELD_VERIFIED:'现场来源已核验'} as Record<string,string>)[String(v)]||display(v)
const qualityText=(v:unknown)=>({GOOD:'质量标记良好',SUSPECT:'质量存疑',BAD:'质量异常',MISSING:'观测缺失',UNKNOWN:'质量未知'} as Record<string,string>)[String(v)]||'质量待核验'
const shortIdentifier=(value:unknown)=>{const id=display(value);return /^[0-9a-f]{8}-[0-9a-f-]{20,}$/i.test(id)?`${id.slice(0,8)}…${id.slice(-4)}`:id}
const onlineText=(v:unknown)=>({ONLINE:'在线',OFFLINE:'离线',UNKNOWN:'状态未知'} as Record<string,string>)[String(v)]||'状态未知'
const moduleEmpty=(status:unknown,empty:string)=>status==='UNAVAILABLE'||status==='PARTIAL_UNAVAILABLE'?'数据暂不可用，请稍后重试。':status==='DISABLED'?'本基地未启用此栏目。':empty
const factValue=(status:unknown,count:number)=>status==='DISABLED'?'未启用':status==='UNAVAILABLE'?'不可用':String(count)
const localTime=(v:unknown)=>{
  if(typeof v!=='string'||!Number.isFinite(Date.parse(v)))return '时间待核验'
  return new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(v))
}
export function ScreenView({config,station,snapshot,preview=false,slug,stationDetails,metrics,channels=[]}:{config:Config;station:string;snapshot?:Snapshot;preview?:boolean;slug?:string;stationDetails?:Record<string,unknown>;metrics?:Metric[];channels?:Channel[]}) {
  const displayControls = useScreenDisplay()
  const modules=config.modules
  const visibleChannels=channels.filter(c=>!config.channel_refs?.length||config.channel_refs.some(r=>r.gateway_id===c.gateway_id&&r.channel_id===c.channel_id))
  const status=snapshot?.module_status??{}
  const observations=snapshot?.observations??[]
  const recentCount=observations.filter(o=>typeof o.observed_at==='string'&&Number.isFinite(Date.parse(o.observed_at))&&Date.now()-Date.parse(o.observed_at)>=0&&Date.now()-Date.parse(o.observed_at)<3600000).length
  const earlierCount=observations.filter(o=>typeof o.observed_at==='string'&&Number.isFinite(Date.parse(o.observed_at))&&Date.now()-Date.parse(o.observed_at)>=3600000).length
  const sortedObservations=[...observations].sort((a,b)=>(Date.parse(String(b.observed_at))||0)-(Date.parse(String(a.observed_at))||0))
  const suspectCount=observations.filter(o=>o.invalidated===true||['SUSPECT','BAD'].includes(String(o.quality??o.quality_status))).length
  const observedNames=[...new Set(observations.map(o=>String(metrics?.find(m=>m.code===Number(o.metric_code))?.name??visibleChannels.find(c=>c.gateway_id===o.gateway_id&&c.channel_id===o.channel_id)?.name??o.metric_name??o.metric_code??'未知指标')))]
  const fact=(label:string,value:string,note:string)=><article key={label}><span>{label}</span><strong>{value}</strong><small>{note}</small></article>
  const mappedStation:MappedStation={station_id:String(stationDetails?.station_id??slug??station),station_name:station,province:typeof stationDetails?.province==='string'?stationDetails.province:null,city:typeof stationDetails?.city==='string'?stationDetails.city:null,latitude:typeof stationDetails?.latitude==='number'?stationDetails.latitude:null,longitude:typeof stationDetails?.longitude==='number'?stationDetails.longitude:null,data_truth:typeof stationDetails?.data_truth==='string'?stationDetails.data_truth:undefined}
  const latestSample=snapshot?.observations.reduce<string|null>((latest,o)=>{
    const sampled=typeof o.observed_at==='string'&&Number.isFinite(Date.parse(o.observed_at))?o.observed_at:null
    return sampled&&(!latest||Date.parse(sampled)>Date.parse(latest))?sampled:latest
  },null)
  const section=(id:string,children:React.ReactNode)=><section key={id} data-module={id}><div className="screen-module-heading"><h2>{id==='capabilities'?'当前基地感知能力':labels[id]}</h2><span>{({overview:'基地档案',capabilities:'八类感知',metrics:'本站观测',trends:'物理通道',devices:'接入设备',alerts:'事件记录',inspections:'检测结果',advice:'审核内容'} as Record<string,string>)[id]}</span></div><div className="screen-module-content">{children}</div></section>
  const capabilities=section('capabilities',<ScreenCapabilities observations={observations} metrics={metrics} status={status.metrics}/>)
  const content:Record<string,React.ReactNode>={
    overview:<><ScreenMap stations={[mappedStation]} scope="base"/><div className="base-overview-foot"><div className="base-counts"><p><strong>{display(stationDetails?.gateway_count)}</strong><span>登记网关</span></p><p><strong>{display(stationDetails?.sensor_count)}</strong><span>登记传感器</span></p></div><p className="base-coverage"><strong>已观测指标</strong>{observedNames.length?observedNames.slice(0,5).join(' / ')+(observedNames.length>5?` 等 ${observedNames.length} 项`:''):moduleEmpty(status.metrics,'暂无可展示观测')}</p></div></>,
    metrics:<>{status.metrics==='PARTIAL_UNAVAILABLE'&&<p role="status" className="partial-data">部分观测暂不可用；以下仅展示成功读取的指标。</p>}{snapshot?.observations.some(o=>String(o.quality??o.quality_status)==='SUSPECT')&&<p className="reading-quality-help">“质量存疑”表示已收到读数，但测量质量尚待核验，例如设备未标定或标定过期。它不等于设备离线，也不能当作已验证的准确读数；具体原因请在管理后台核查。</p>}<div className="screen-grid">{sortedObservations.map((o,i)=>{
      const unit=o.unit??metrics?.find(m=>m.code===o.metric_code)?.unit??''
      const channel=visibleChannels.find(c=>c.gateway_id===o.gateway_id&&c.channel_id===o.channel_id)
      const elapsed=typeof o.observed_at==='string'?Date.now()-Date.parse(o.observed_at):NaN
      const age=Number.isFinite(elapsed)&&elapsed>=0?Math.floor(elapsed/60000):NaN
      return <article className="reading" key={String(o.channel_id?`${o.gateway_id}:${o.channel_id}`:`${o.sensor_id}:${o.metric_code}:${i}`)}>
        {Boolean(o.channel_id)&&<p className="reading-point-name">{channel?.point_name?.trim()||'测点名称未登记'}</p>}
        <h3>{display(metrics?.find(m=>m.code===o.metric_code)?.name??visibleChannels.find(c=>c.gateway_id===o.gateway_id&&c.channel_id===o.channel_id)?.name??o.metric_name??o.metric_code)}</h3>
        <strong className="observation-value">{display(o.value??o.value_text)} <small>{display(unit)}</small></strong>
        <p className="reading-quality" data-quality={String(o.quality??o.quality_status??'UNKNOWN')}>{qualityText(o.quality??o.quality_status)}</p>
        {age>=60&&<p className="reading-freshness">较早读数 · 超过 1 小时未更新，不代表设备离线</p>}
        <dl className="reading-meta"><dt>数据来源</dt><dd>{sourceText(o.source_type??o.data_truth)}</dd><dt>现场核验</dt><dd>{o.field_verified===true?'已核验':'待核验'}</dd><dt>{o.channel_id?'采集通道':'测点'}</dt><dd>{o.channel_id?'通道':'传感器'} <code title={display(o.channel_id??o.sensor_id)}>{shortIdentifier(o.channel_id??o.sensor_id)}</code></dd><dt>采样时间</dt><dd>{localTime(o.observed_at)}（北京）{Number.isFinite(age)?` · ${age} 分钟前`:''}</dd></dl>
        {o.invalidated===true&&<p role="alert">观测已作废，请勿用作判断依据</p>}
      </article>
    })}</div>{!snapshot?.observations.length&&<p>{moduleEmpty(status.metrics,'当前没有可展示观测，不使用演示值补齐。')}</p>}</>,
    trends:slug&&snapshot?<Trend slug={slug} hours={config.trend_hours} revision={snapshot.revision_id} observations={snapshot.observations} metrics={metrics} channels={visibleChannels}/>:<p>保存发布后可查询本站通道趋势。预览保持草稿数据隔离。</p>,
    devices:<>{snapshot?.devices?.map((d,i)=><article className="device-row" key={i}><div className="device-main"><div><strong>{display(d.gateway_code)}</strong><small>最近通信 {localTime(d.last_seen_at)}</small></div><span data-status={String(d.online_status??'UNKNOWN')}>{onlineText(d.online_status)}</span></div>{visibleChannels.filter(c=>c.gateway_id===d.gateway_id).length>0&&<div className="device-channels"><p>已应用通道，不代表网关在线</p>{visibleChannels.filter(c=>c.gateway_id===d.gateway_id).map(c=><div key={`${c.gateway_id}:${c.channel_id}`}><strong>{c.point_name?.trim()?`${c.point_name.trim()} · `:''}{c.name||metrics?.find(m=>m.code===c.metric_code)?.name||c.channel_id}</strong><small>{c.unit||metrics?.find(m=>m.code===c.metric_code)?.unit||''} · {c.channel_id}</small></div>)}</div>}</article>)}{!snapshot?.devices?.length&&<p className="module-empty">{moduleEmpty(status.devices,'当前没有可展示设备。')}</p>}</>,
    alerts:<>{snapshot?.alerts.map((a,i)=><article className="alert-row" key={i}><strong>{display(a.message??a.title)}</strong><span>{({OPEN:'待处理',ACKNOWLEDGED:'已确认',RESOLVED:'已解除'} as Record<string,string>)[String(a.status)]||display(a.status)}</span></article>)}{!snapshot?.alerts.length&&<p className="module-empty">{moduleEmpty(status.alerts,'当前无可展示告警记录。')}</p>}</>,
    inspections:<>{snapshot?.inspections?.map((r,i)=><article className="business-row" key={i}><strong>{({PASS:'检测通过',FAIL:'检测未通过',INCONCLUSIVE:'结论不确定'} as Record<string,string>)[String(r.status)]||display(r.status)}</strong><span>批次 {display(r.batch_id)} · 完成于 {localTime(r.finalized_at)}（北京时间）</span></article>)}{!snapshot?.inspections?.length&&<p className="module-empty">{moduleEmpty(status.inspections,'当前无可展示检测记录。')}</p>}</>,
    advice:<>{snapshot?.advice?.map((r,i)=><article className="business-row" key={i}><strong>{display(r.title)}</strong><p>{display(r.content)}</p><span>仅展示已批准建议 · {r.valid_until?`有效期至 ${localTime(r.valid_until)}（北京时间）`:'未设截止时间'}</span></article>)}{!snapshot?.advice?.length&&<p className="module-empty">{moduleEmpty(status.advice,'当前无有效且已批准的建议。')}</p>}</>,
  }
  return <main className={`screens-main screen-view ${preview?'screen-preview':'live-screen'} theme-${config.theme} font-${config.font_size} layout-${config.layout} appearance-${displayControls.appearance}`} data-truth={snapshot?.data_truth??'UNKNOWN'}>
    <header className="screen-head"><div className="screen-head-top"><span className="screen-brand">{config.company_name||'华海农业物联网'}</span><span>{preview?'草稿预览 · 尚未发布':'独立基地大屏'}</span>{!preview&&<a href="/screens">基地目录</a>}<span>每 {config.refresh_seconds} 秒核验数据</span></div><div className="screen-head-main"><div><p className="screen-kicker">{preview?'正在预览配置':'当前基地'}</p><h1>{config.title||station}</h1></div>{!preview&&<ScreenDisplayControls fullscreen={displayControls.fullscreen} appearance={displayControls.appearance} onFullscreen={()=>{void displayControls.toggleFullscreen()}} onAppearance={displayControls.toggleAppearance}/>}</div><div className="screen-status"><span className="screen-truth">{snapshot?.truth_label||sourceText(snapshot?.data_truth)}</span><span>{snapshot?.observations.length??0} 项最新观测</span><span>最近采样（北京时间）：{latestSample?localTime(latestSample):'暂无可用采样'}</span>{snapshot?.retrieved_at&&<span>本次读取：{localTime(snapshot.retrieved_at)}</span>}</div></header>
    <div className="screen-facts" aria-label="当前基地运营概览">
      {fact('本站观测',factValue(status.metrics,observations.length),status.metrics==='PARTIAL_UNAVAILABLE'?'部分数据暂不可用':`${recentCount} 项近 1 小时 · ${earlierCount} 项较早读数`)}
      {fact('质量存疑或异常',factValue(status.metrics,suspectCount),'不包含未知质量')}
      {fact('登记网关',display(stationDetails?.gateway_count),'不代表设备在线')}
      {fact('待处置告警',factValue(status.alerts,snapshot?.alerts.length??0),'仅本站开放记录')}
      {fact('检测档案',factValue(status.inspections,snapshot?.inspections?.length??0),'仅已完成检测')}
    </div>
    <div className="screen-stage">{!modules.includes('overview')&&<section data-module="map"><div className="screen-module-heading"><h2>基地位置</h2><span>仅当前基地</span></div><div className="screen-module-content"><ScreenMap stations={[mappedStation]} scope="base"/></div></section>}{!modules.includes('overview')&&capabilities}{modules.flatMap(m=>m==='overview'?[section(m,content[m]),capabilities]:[section(m,content[m])])}</div><footer><span>{config.footer}</span><span>仅展示当前基地获授权数据</span></footer>
  </main>
}
function Trend({slug,hours,observations,revision,metrics=[],channels=[]}:{slug:string;hours:number;observations:Record<string,unknown>[];revision?:string;metrics?:Metric[];channels?:Channel[]}) {
  const [selection,setSelection]=useState(''),[rows,setRows]=useState<Record<string,unknown>[]>([]),[error,setError]=useState(''),[busy,setBusy]=useState(false),[windowHours,setWindowHours]=useState(hours),[tooLarge,setTooLarge]=useState(false),[aggregated,setAggregated]=useState(false),[sampleCount,setSampleCount]=useState(0)
  const [page,setPage]=useState(1),[hoveredIndex,setHoveredIndex]=useState<number|null>(null)
  const generation=useRef(0)
  const key=(o:Record<string,unknown>)=>o.channel_id?`${o.gateway_id}:${o.channel_id}`:`${o.sensor_id}:${o.metric_code}`
  const channelOptions:[string,Record<string,unknown>][]=channels.map(c=>[`${c.gateway_id}:${c.channel_id}`,{...c}])
  const optionMap=new Map<string,Record<string,unknown>>(channelOptions)
  observations.forEach(o=>{const id=key(o);optionMap.set(id,{...optionMap.get(id),...o})})
  const options=[...optionMap.entries()]
  const optionSignature=options.map(([id])=>id).join('|')
  const selectedValid=options.some(([id])=>id===selection)
  useEffect(()=>{generation.current+=1;setRows([]);setError('');setBusy(false);setSelection('');setWindowHours(hours);setTooLarge(false);setAggregated(false);setSampleCount(0);setPage(1);setHoveredIndex(null);return()=>{generation.current+=1}},[slug,revision,hours])
  useEffect(()=>{if(selection&&!selectedValid){generation.current+=1;setRows([]);setBusy(false);setSelection('');setError('');setTooLarge(false);setAggregated(false);setSampleCount(0);setPage(1);setHoveredIndex(null)}},[optionSignature,selection,selectedValid])
  const load=async(queryHours=windowHours)=>{
    const chosen=options.find(([id])=>id===selection)?.[1];if(!chosen)return
    const epoch=++generation.current;setRows([]);setBusy(true);setError('');setTooLarge(false);setWindowHours(queryHours);setAggregated(false);setSampleCount(0);setPage(1);setHoveredIndex(null)
    try{
      const end=new Date(),query=new URLSearchParams({time_from:new Date(end.getTime()-queryHours*3600000).toISOString(),time_to:end.toISOString()})
      if(chosen.channel_id){query.set('gateway_id',String(chosen.gateway_id));query.set('channel_id',String(chosen.channel_id));query.set('buckets','48')}else{query.set('metric_code',String(chosen.metric_code));if(chosen.sensor_id)query.set('sensor_id',String(chosen.sensor_id))}
      const r=await adminApi.read<{items:Record<string,unknown>[];revision_id:string;aggregated?:boolean;sample_count?:number}>(`/screens/${encodeURIComponent(slug)}/series?${query}`)
      if(revision&&r.revision_id!==revision)throw new Error('配置版本已变化，请重新读取')
      if(epoch===generation.current){setRows(r.items);setAggregated(r.aggregated===true);setSampleCount(Number(r.sample_count??r.items.length))}
    }catch(e){if(epoch===generation.current){const reason=message(e),large=reason.includes('TELEMETRY_RESULT_TOO_LARGE'),timeout=reason.includes('SCREEN_SUMMARY_TIMEOUT');setTooLarge(large||timeout);setError(timeout?'完整时间窗的汇总查询超时，请缩短时间或稍后重试。':large?'所选时间窗超过安全查询上限，未生成不完整趋势。':reason)}}finally{if(epoch===generation.current)setBusy(false)}
  }
  const plotted=(selectedValid?rows:[]).map(r=>({
    t:aggregated?(Number(r.time_from_ms)+Number(r.time_to_ms))/2:Date.parse(String(r.observed_at)),
    v:r.invalidated===true||['BAD','MISSING'].includes(String(r.quality))||r.value==null||r.value===''?NaN:Number(r.value),
    quality:String(r.quality??'UNKNOWN'),
    row:r,
  })).filter(p=>Number.isFinite(p.t)).sort((a,b)=>a.t-b.t)
  const numeric=plotted.filter(p=>Number.isFinite(p.v))
  const excludedCount=aggregated?rows.reduce((sum,row)=>sum+Number(row.excluded_count??0),0):0
  const minV=Math.min(...numeric.map(p=>p.v)),maxV=Math.max(...numeric.map(p=>p.v))
  const padding=numeric.length?Math.max((maxV-minV)*.1,Math.abs(maxV)*.0001,.001):1
  const axisMin=minV-padding,axisMax=maxV+padding
  const first=aggregated?Math.min(...rows.map(r=>Number(r.time_from_ms)).filter(Number.isFinite)):numeric[0]?.t??0
  const last=aggregated?Math.max(...rows.map(r=>Number(r.time_to_ms)).filter(Number.isFinite)):numeric.at(-1)?.t??1
  const chartX=(t:number)=>62+(t-first)/Math.max(1,last-first)*530
  const chartY=(v:number)=>188-(v-axisMin)/Math.max(.001,axisMax-axisMin)*160
  const hovered=hoveredIndex===null?null:numeric[hoveredIndex]??null
  const selected=options.find(([id])=>id===selection)?.[1]
  const unit=String(selected?.unit??metrics.find(m=>m.code===Number(selected?.metric_code))?.unit??'')
  const rowTime=(r:Record<string,unknown>)=>typeof r.time_from_ms==='number'?r.time_from_ms:Date.parse(String(r.observed_at))||0
  const newestFirst=[...rows].sort((a,b)=>rowTime(b)-rowTime(a))
  const pageSize=10,pageCount=Math.max(1,Math.ceil(newestFirst.length/pageSize))
  const visibleRows=newestFirst.slice((page-1)*pageSize,page*pageSize)
  const segments:string[][]=[]
  for(const point of plotted){if(!Number.isFinite(point.v)){segments.push([]);continue}if(!segments.length)segments.push([]);segments[segments.length-1].push(`${chartX(point.t)},${chartY(point.v)}`)}
  return <div className="trend-content">
    <div className="trend-toolbar">
      <label>本站通道<select disabled={busy} value={selection} onChange={e=>{generation.current+=1;setBusy(false);setRows([]);setSelection(e.target.value);setError('');setTooLarge(false);setAggregated(false);setSampleCount(0);setPage(1);setHoveredIndex(null)}}><option value="">选择通道</option>{options.map(([id,o])=><option key={id} value={id}>{o.channel_id&&typeof o.point_name==='string'&&o.point_name.trim()?`${o.point_name.trim()} · `:''}{display(metrics.find(m=>m.code===Number(o.metric_code))?.name??o.name??o.metric_name??o.metric_code)} · {o.channel_id?'通道':'传感器'} {shortIdentifier(o.channel_id??o.sensor_id)}</option>)}</select></label>
      <label>趋势时间范围<select disabled={busy} value={windowHours} onChange={e=>{generation.current+=1;setRows([]);setError('');setTooLarge(false);setAggregated(false);setSampleCount(0);setWindowHours(Number(e.target.value));setPage(1);setHoveredIndex(null)}}>{[1,6,24].map(value=><option key={value} value={value}>最近 {value} 小时</option>)}</select></label>
      <button disabled={busy||!selectedValid} onClick={()=>{void load()}}>查询历史</button>
    </div>
    {error&&<p role="alert">{error}</p>}
    {tooLarge&&windowHours>1&&<button disabled={busy} onClick={()=>{void load(1)}}>改查最近 1 小时</button>}
    {aggregated&&rows.length>0&&<p className="trend-note">完整时间窗内 {sampleCount} 条有效观测，按 {rows.length} 个时间桶取均值；排除 {excludedCount} 条异常或非数值记录，缺口断线，存疑桶以金色标记。</p>}
    {numeric.length>0?<><div className="trend-stats" aria-label="所选通道趋势统计"><span>最新 <strong>{numeric.at(-1)!.v.toFixed(2)} {unit}</strong></span><span>最低 <strong>{minV.toFixed(2)} {unit}</strong></span><span>最高 <strong>{maxV.toFixed(2)} {unit}</strong></span><span>{aggregated?'有效样本':'可绘制观测'} <strong>{aggregated?sampleCount:numeric.length}</strong></span></div><div className="trend-chart-wrap" onMouseLeave={()=>setHoveredIndex(null)}><svg className="trend-chart" viewBox="0 0 620 240" role="img" aria-label="所选物理通道历史趋势">
      {[axisMax,(axisMax+axisMin)/2,axisMin].map((tick,index)=><g key={index}><line className="trend-chart-grid" x1="62" x2="592" y1={28+index*80} y2={28+index*80}/><text x="4" y={32+index*80} fill="currentColor" fontSize="11">{tick.toFixed(2)}</text></g>)}
      <path d="M62 28 V188 H592" stroke="currentColor" fill="none" opacity=".35"/>
      {segments.filter(segment=>segment.length>1).map((segment,index)=><polyline className="trend-chart-line" key={index} points={segment.join(' ')}/>)}
      {hovered&&<><line className="trend-crosshair" x1={chartX(hovered.t)} x2={chartX(hovered.t)} y1="28" y2="188"/><line className="trend-crosshair" x1="62" x2={chartX(hovered.t)} y1={chartY(hovered.v)} y2={chartY(hovered.v)}/></>}
      {numeric.map((point,index)=><circle className="trend-point" data-quality={point.quality} key={`${point.t}-${index}`} cx={chartX(point.t)} cy={chartY(point.v)} r={hoveredIndex===index?7:4.5} tabIndex={0} aria-label={`${aggregated?localTime(new Date(Number(point.row.time_from_ms)).toISOString()):localTime(new Date(point.t).toISOString())}，${point.v.toFixed(2)} ${unit}，${qualityText(point.quality)}`} onMouseEnter={()=>setHoveredIndex(index)} onFocus={()=>setHoveredIndex(index)} onBlur={()=>setHoveredIndex(null)}/>)}
      <text x="62" y="222" fill="currentColor" fontSize="11">{localTime(new Date(first).toISOString())}</text><text x="490" y="222" fill="currentColor" fontSize="11">{localTime(new Date(last).toISOString())}</text>
    </svg>{hovered&&<div className="trend-tooltip" style={chartX(hovered.t)>365?{left:12}:{right:12}}><strong>{aggregated?`时间桶 ${localTime(new Date(Number(hovered.row.time_from_ms)).toISOString())}–${localTime(new Date(Number(hovered.row.time_to_ms)).toISOString())}`:`采样 ${localTime(new Date(hovered.t).toISOString())}`}</strong><strong>{hovered.v.toFixed(2)} {unit}</strong><span>{qualityText(hovered.quality)} · {Array.isArray(hovered.row.source_types)?hovered.row.source_types.map(sourceText).join('、'):sourceText(hovered.row.source_type)}</span>{aggregated&&<span>样本 {display(hovered.row.sample_count)} · 区间 {display(hovered.row.minimum)}–{display(hovered.row.maximum)} {unit}</span>}</div>}</div></>:<div className="trend-empty">{busy?'正在读取历史…':selection?'尚无可绘制历史观测':'选择一个本站通道查看趋势'}<small>异常或作废观测不会绘入曲线；缺失值不补造</small></div>}
    {selectedValid&&rows.length>0&&<details className="trend-details"><summary>查看观测明细（{rows.length} 条，最新在前）</summary><table><thead><tr><th>采样或桶起始（北京时间）</th><th>数值 / 均值</th><th>桶内最小 / 最大</th><th>样本数</th><th>质量</th><th>来源</th></tr></thead><tbody>{visibleRows.map((r,i)=><tr key={`${rowTime(r)}-${i}`}><td>{typeof r.time_from_ms==='number'?localTime(new Date(r.time_from_ms).toISOString()):localTime(r.observed_at)}</td><td>{display(r.value)}</td><td>{r.minimum!=null||r.maximum!=null?`${display(r.minimum)} / ${display(r.maximum)}`:'—'}</td><td>{display(r.sample_count??1)}</td><td>{qualityText(r.quality)}</td><td>{Array.isArray(r.source_types)?r.source_types.map(sourceText).join('、')||'无有效观测':sourceText(r.source_type)}</td></tr>)}</tbody></table><div className="trend-pagination"><span>第 {page} / {pageCount} 页 · 每页 {pageSize} 条</span><button type="button" disabled={page===1} onClick={()=>setPage(p=>p-1)}>上一页</button><button type="button" disabled={page===pageCount} onClick={()=>setPage(p=>p+1)}>下一页</button></div></details>}
  </div>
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
  const [previewData,setPreviewData]=useState<Snapshot|undefined>()
  const [previewStation,setPreviewStation]=useState<Record<string,unknown>|undefined>()
  const [reason,setReason]=useState('')
  const [saved,setSaved]=useState('')
  const [modes,setModes]=useState<{channels:SelectionMode;metrics:SelectionMode}>({channels:'all',metrics:'all'})

  const load=async()=>{
    setError('');setLoaded(false);setPreview(null);setPreviewData(undefined);setPreviewStation(undefined)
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
      <section className="screen-config-panel screen-config-save" aria-labelledby="screen-config-save-title"><h2 id="screen-config-save-title">3 保存与预览</h2><p>先保存草稿；基地大屏预览只读取已保存的版本。</p>{pendingSelection&&<p className="screen-config-warning">请完成上方测点选择后保存。</p>}<div className="screen-config-actions"><button type="button" disabled={!canSave} onClick={()=>void action(async()=>{await adminApi.mutate(endpoint,'PATCH',{expected_version:version,config});await load();setNotice('草稿已保存')})}>保存草稿</button>{!company&&<button type="button" disabled={busy||dirty||pendingSelection} onClick={()=>void action(async()=>{const profile=await adminApi.read<{published_revision_id:string|null;revisions:Revision[]}>( '/organizations/'+record?.screen.organization_id+'/screen-profile');const revision=profile.revisions.find(item=>item.revision_id===profile.published_revision_id);if(!revision)throw new Error('公司尚未发布模板');const next={...revision.config,title:record?.screen.station_name||config.title,metric_codes:config.metric_codes,channel_refs:config.channel_refs||[]};updateConfig(next);setModes({channels:next.channel_refs.length?'selected':'all',metrics:next.metric_codes.length?'selected':'all'});setNotice('已载入公司模板，请核对、保存并预览后发布。')})}>采用公司已发布模板</button>}{!company&&<button type="button" disabled={!canPreview} onClick={()=>void action(async()=>{const result=await adminApi.mutate<Draft&{snapshot:Snapshot;station:Record<string,unknown>}>(prefix+'/screen-preview','POST',{});setPreview(result.draft.config);setPreviewData(result.snapshot);setPreviewStation(result.station)})}>预览已保存草稿</button>}</div></section>
      {preview&&<details className="screen-config-preview" open><summary>已保存草稿预览</summary><div className="screen-config-preview-window"><ScreenView config={preview} station={record?.screen.station_name||'当前基地'} snapshot={previewData} stationDetails={previewStation} metrics={record?.metrics} channels={record?.available_channels} preview/></div></details>}
      <section className="screen-config-panel screen-config-publish" aria-labelledby="screen-config-publish-title"><h2 id="screen-config-publish-title">4 发布与回滚</h2><p>{company?'发布后，各基地仍需分别采用并发布。':'发布会把已保存草稿作为新版本；当前播放内容只在发布后改变。'}</p>{!company&&currentRevision&&<details><summary>与当前播放版本的差异（{changedKeys.length} 项）</summary>{changedKeys.length?<table><thead><tr><th>配置项</th><th>当前播放</th><th>草稿</th></tr></thead><tbody>{changedKeys.map(key=><tr key={key}><td>{configFieldNames[key]||key}</td><td>{configValueText(key,currentRevision.config[key as keyof Config])}</td><td>{configValueText(key,config[key as keyof Config])}</td></tr>)}</tbody></table>:<p>草稿与当前播放版本一致。</p>}</details>}<label className="screen-config-reason">发布或回滚原因<input value={reason} onChange={event=>setReason(event.target.value)} placeholder="简述此次修改的原因"/></label><button type="button" disabled={!canPublish} onClick={()=>void action(async()=>{await adminApi.mutate(company?endpoint+'/publish':prefix+'/screen-publish','POST',company?{expected_version:version,reason}:{expected_draft_version:version,expected_screen_version:record?.screen.version,reason});await load();setReason('');setNotice('配置已发布')})}>确认发布已保存配置</button>{!company&&!preview&&<small>基地大屏须先预览已保存草稿，发布按钮才会启用。</small>}</section>
      {!company&&<section className="screen-config-history" aria-labelledby="screen-config-history-title"><h2 id="screen-config-history-title">发布历史</h2><p>回滚会创建新的发布版本，不会改写旧版本。请先填写上方原因。</p><div>{[...history].sort((a,b)=>b.revision_no-a.revision_no).map(revision=><article key={revision.revision_id}><div><strong>第 {revision.revision_no} 版 {revision.revision_id===record?.screen.published_revision_id&&<span>当前播放</span>}</strong><small><time dateTime={revision.published_at}>{publishedTime(revision.published_at)}（北京）</time></small><p>{revision.config.title}</p></div><button type="button" disabled={busy||!reason.trim()} onClick={()=>void action(async()=>{await adminApi.mutate(prefix+'/screen-rollback','POST',{revision_id:revision.revision_id,expected_screen_version:record?.screen.version,reason});await load();setReason('');setNotice('已从历史内容创建新的发布版本')})}>回滚到此配置</button></article>)}</div></section>}
    </>}
  </main>
}
