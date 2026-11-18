import { baseSampleTime, sampleInstant, useBaseBusinessTimezone } from './baseSampleTime'
import { timeZoneLabel } from './timeZoneLabel'
import { uiError } from './uiError'
import { HISTORY_FOCUS_EVENT } from './api/readQueue'
import {useEffect,useRef,useState,type FormEvent} from 'react'
import {useAdminPond,usePondApi,pondContextError} from './AdminPondContext'
import type{ProtocolMetric,Station}from'./types'
import './TelemetryExplorer.css'
type Row={station_id:string;unit_id:string;gateway_id:string;channel_id:string;point_id:string;physical_asset_id:string|null;asset_id:string|null;metric_code:number;unit:string;point_name?:string|null;name?:string;observed_at:string;original:{value_text:string;source_type:string};effective_overlay?:{display_value:string}|null}
type Channel=Pick<Row,'gateway_id'|'channel_id'|'point_id'|'physical_asset_id'|'asset_id'|'metric_code'|'unit'|'point_name'>&{name:string;first_observed_at:string;last_observed_at:string;source_types:string[]}
const key=(r:Channel|Row)=>JSON.stringify([r.gateway_id,r.channel_id,r.point_id,r.metric_code,r.physical_asset_id,r.asset_id,r.unit])
const local=(d:Date)=>new Date(d.getTime()-d.getTimezoneOffset()*60000).toISOString().slice(0,16)
const code=(e:unknown)=>e&&typeof e==='object'&&'reasonCode'in e?String(e.reasonCode):e instanceof Error?e.message:''
const message=(e:unknown)=>{
 const reason=code(e)
 if(reason==='HISTORY_INDEX_UPDATING')return '历史数据正在整理，请稍后重新读取。'
 if(reason==='HISTORY_INDEX_UNAVAILABLE')return '历史数据暂不可用，请稍后重试。'
 return /AUTH_SESSION/.test(reason)?'登录已失效，请重新登录':reason==='ADMIN_CAPABILITY_DISABLED'?'遥测服务尚未启用':/POND|SCOPE|FORBIDDEN|RESOURCE_NOT_FOUND/.test(reason)?pondContextError(e):/SCREEN_SOURCE_IDENTITY_REQUIRED/.test(reason)?'请明确选择探头、测点和原始单位':/TOO_LARGE/.test(reason)?'请缩短时间范围后重新查询':'数据暂时无法读取，请重试'
}
const source=(s:string)=>({DEVICE:'设备采集',TEST_GENERATOR:'合成测试数据',MANUAL:'人工记录',LAB:'实验室',AI_DERIVED:'AI分析',LEGACY_IMPORT:'历史导入'}as Record<string,string>)[s]??'来源待核实'
const validIdentity=(r:Record<string,unknown>)=>['gateway_id','channel_id','point_id','unit'].every(k=>typeof r[k]==='string'&&((k==='unit')||!!r[k]))&&Number.isInteger(r.metric_code)&&(r.physical_asset_id===null||typeof r.physical_asset_id==='string')&&(r.asset_id===null||typeof r.asset_id==='string')
function parseRows(value:unknown,station:string,unit:string,selected?:Channel){if(!Array.isArray(value)||value.length>10000||!value.every(r=>r&&typeof r==='object'&&validIdentity(r)&&r.station_id===station&&r.unit_id===unit&&typeof r.original?.value_text==='string'&&typeof r.original?.source_type==='string'&&Number.isFinite(Date.parse(r.observed_at))&&(!selected||key(r)===key(selected))))throw new Error('ADMIN_RESPONSE_INVALID');return value as Row[]}
export default function PondTelemetryExplorer({station,metrics}:{station?:Station;metrics:ProtocolMetric[]}){const pond=useAdminPond();if(!pond?.unit)return <p className="boundary-note">请先选择塘口</p>;return <Content key={pond.scopeKey} station={station} metrics={metrics}/>}
function Content({station,metrics}:{station?:Station;metrics:ProtocolMetric[]}){
 const businessTimezone=useBaseBusinessTimezone()
 const [historyCursors,setHistoryCursors]=useState<(string|null)[]>([null])
 const api=usePondApi(),pond=api.context!,[mode,setMode]=useState<'latest'|'history'>('latest'),[latest,setLatest]=useState<Row[]>([]),[rows,setRows]=useState<Row[]>([]),[channels,setChannels]=useState<Channel[]>([]),[selected,setSelected]=useState(''),[metric,setMetric]=useState(''),[from,setFrom]=useState(()=>local(new Date(Date.now()-6*3600000))),[to,setTo]=useState(()=>local(new Date())),[error,setError]=useState(''),[catalogError,setCatalogError]=useState(''),[busy,setBusy]=useState(false),[catalogBusy,setCatalogBusy]=useState(false),[queried,setQueried]=useState(false),[page,setPage]=useState(0),[reload,setReload]=useState(0)
 const historyRequest=useRef<AbortController|null>(null)
 const serial=useRef(0),catalogSerial=useRef(0),alive=useRef(true);useEffect(()=>{alive.current=true;return()=>{alive.current=false;historyRequest.current?.abort();serial.current++;catalogSerial.current++}},[])
 useEffect(()=>{
  if(mode!=='history')return
  window.dispatchEvent(new CustomEvent(HISTORY_FOCUS_EVENT,{detail:true}))
  return()=>{window.dispatchEvent(new CustomEvent(HISTORY_FOCUS_EVENT,{detail:false}))}
 },[mode])
 const fail=(e:unknown)=>{if(/AUTH_SESSION/.test(code(e)))window.dispatchEvent(new Event('huahai-admin-session-ended'));setError(message(e))}
 useEffect(()=>{
  const controller=new AbortController()
  let running=false
  setLatest([])
  setError('')
  if(mode!=='latest'||!station?.id)return
  const stationId=station.id
  async function load(){
   if(running)return
   running=true
   setBusy(true)
   try{
    const query=new URLSearchParams({station_id:stationId,limit:'200'})
    const value=await api.read<unknown>('/telemetry/latest?'+query,controller.signal)
    if(!controller.signal.aborted)setLatest(parseRows(value,stationId,pond.unit!.unit_id))
   }catch(error){
    if(!controller.signal.aborted){setLatest([]);fail(error)}
   }finally{
    running=false
    if(!controller.signal.aborted)setBusy(false)
   }
  }
  void load()
  const timer=setInterval(()=>void load(),30000)
  return()=>{controller.abort();clearInterval(timer)}
 },[mode,station?.id,reload])
 const range=()=>{const start=new Date(from),end=new Date(to);if(!Number.isFinite(start.getTime())||!Number.isFinite(end.getTime())||end<=start)throw new Error('请选择有效时间，结束时间必须晚于开始时间');if(end.getTime()-start.getTime()>31*86400000)throw new Error('查询时间范围不能超过31天');return{time_from:start.toISOString(),time_to:end.toISOString()}}
 useEffect(()=>{
  const request=++catalogSerial.current
  serial.current++
  historyRequest.current?.abort()
  setChannels([])
  setSelected('')
  setRows([])
  setQueried(false)
  setPage(0)
  setHistoryCursors([null])
  if(mode==='history')setBusy(false)
  setCatalogError('')
  setError('')
  setCatalogBusy(false)
  if(mode!=='history'||!station?.id)return
  let period
  try{period=range()}catch(error){setCatalogError(uiError(error));return}
  const controller=new AbortController()
  const current=()=>alive.current&&request===catalogSerial.current&&!controller.signal.aborted
  const query=new URLSearchParams({station_id:station.id,...period})
  setCatalogBusy(true)
  // Date controls can emit several values while the operator is editing.
  const timer=setTimeout(async()=>{
   try{
    const value=await api.read<{items:unknown[];complete:boolean;read_only:boolean}>('/telemetry/channels?'+query,controller.signal)
    if(!current())return
    if(value.complete!==true||value.read_only!==true||!Array.isArray(value.items)||value.items.length>1000
       ||!value.items.every(row=>row&&typeof row==='object'&&validIdentity(row as Record<string,unknown>)))
     throw new Error('ADMIN_RESPONSE_INVALID')
    const found=value.items as Channel[]
    if(new Set(found.map(key)).size!==found.length)throw new Error('ADMIN_RESPONSE_INVALID')
    setChannels(found)
   }catch(error){
    if(current())setCatalogError(message(error))
   }finally{
    if(current())setCatalogBusy(false)
   }
  },300)
  return()=>{clearTimeout(timer);controller.abort()}
 },[mode,from,to,station?.id,reload])
 const options=channels.filter(c=>!metric||String(c.metric_code)===metric),chosen=options.find(c=>key(c)===selected)
 const clear=()=>{historyRequest.current?.abort();serial.current++;setRows([]);setError('');setQueried(false);setBusy(false);setPage(0);setHistoryCursors([null])}
 async function loadHistory(targetPage:number,cursor:string|null){
  if(!station?.id||!pond.unit||!chosen)return
  let period
  try{period=range()}catch(e){setError(uiError(e));return}
  historyRequest.current?.abort()
  const controller=new AbortController();historyRequest.current=controller
  const request=++serial.current
  const q=new URLSearchParams({station_id:station.id,...period,metric_code:String(chosen.metric_code),
   gateway_id:chosen.gateway_id,channel_id:chosen.channel_id,point_id:chosen.point_id,
   output_unit:chosen.unit,unregistered_source:String(chosen.physical_asset_id===null),limit:'20'})
  if(chosen.physical_asset_id)q.set('physical_asset_id',chosen.physical_asset_id)
  if(chosen.asset_id)q.set('asset_id',chosen.asset_id)
  if(cursor)q.set('cursor',cursor)
  setError('')
  setBusy(true)
  try{
   const result=await api.readPage<unknown>('/telemetry/series?'+q,controller.signal)
   if(!alive.current||request!==serial.current)return
   const parsed=parseRows(result.data,station.id,pond.unit.unit_id,chosen)
   if(parsed.length>20||result.nextCursor&&(parsed.length!==20||result.nextCursor===cursor))
    throw new Error('ADMIN_RESPONSE_INVALID')
   setRows(parsed)
   setQueried(true)
   setPage(targetPage)
   setHistoryCursors(previous=>{
    const current=[...previous.slice(0,targetPage),cursor]
    return result.nextCursor?[...current,result.nextCursor]:current
   })
  }catch(e){if(alive.current&&request===serial.current)fail(e)}
  finally{if(alive.current&&request===serial.current)setBusy(false)}
 }
 function query(e:FormEvent){e.preventDefault();clear();void loadHistory(0,null)}
 const values=(mode==='latest'?latest:rows).filter(r=>!metric||String(r.metric_code)===metric)
 const pages=Math.max(1,Math.ceil(values.length/20))
 const current=mode==='latest'?Math.min(page,pages-1):page
 const displayed=mode==='latest'?values.slice(current*20,current*20+20):values
 return <section className="workspace-block telemetry-explorer"><header className="section-heading"><h1>{pond.unit?.name} · 实时与历史数据</h1><button className="secondary" onClick={()=>{clear();setReload(r=>r+1)}}>重新读取</button></header>{station?.source==='TEST_GENERATOR'&&<p role="status">本地合成数据，不代表现场测量</p>}<div className="telemetry-modes"><button className={mode==='latest'?'primary':'secondary'} onClick={()=>{clear();setMode('latest')}}>最新数据</button><button className={mode==='history'?'primary':'secondary'} onClick={()=>{clear();setMode('history')}}>历史查询</button></div><form className="telemetry-filters" onSubmit={query}><label>查询指标<select value={metric} onChange={e=>{clear();setMetric(e.target.value);setSelected('')}}><option value="">全部指标</option>{metrics.map(m=><option key={m.code} value={m.code}>{m.name}</option>)}</select></label>{mode==='history'&&<><label>开始时间<input type="datetime-local" required value={from} onChange={e=>setFrom(e.target.value)}/></label><label>结束时间<input type="datetime-local" required value={to} onChange={e=>setTo(e.target.value)}/></label><label>测点与探头<select value={selected} disabled={catalogBusy||!!catalogError} onChange={e=>{clear();setSelected(e.target.value)}}><option value="">{catalogBusy?'正在读取历史来源…':'请选择历史来源'}</option>{options.map(c=><option key={key(c)} value={key(c)}>{c.point_name||'测点'} · {c.name} · {c.unit||'未标单位'} · {(c.physical_asset_id||c.asset_id||c.point_id).slice(-8)}</option>)}</select></label><button className="primary" disabled={busy||!chosen||!!catalogError||catalogBusy||!station?.id}>查询历史数据</button></>}</form><p className="help">{mode==='latest'?'每30秒读取，按探头分别显示。':<>查询输入使用{timeZoneLabel(Intl.DateTimeFormat().resolvedOptions().timeZone)}。每个时间段保留最后一条原始采样，不计算平均值；最长31天。</>}</p>{error&&<p role="alert">{error}</p>}{catalogError&&<p role="alert">{catalogError}</p>}{busy&&<p role="status">正在读取…</p>}{mode==='history'&&!catalogBusy&&!catalogError&&!options.length&&<p>所选时间内暂无可查看的探头来源</p>}{(mode==='latest'||queried)&&<><div className="table-frame"><table><thead><tr><th>测点 / 探头</th><th>指标</th><th>{mode==='latest'?'当前读数':'原始读数'}</th><th>采样时间</th><th>来源</th></tr></thead><tbody>{displayed.map((r,i)=><tr key={key(r)+r.observed_at+i}><td>{r.point_name||'测点'} · {(r.physical_asset_id||r.asset_id||r.point_id).slice(-8)}</td><td>{metrics.find(m=>m.code===String(r.metric_code))?.name??'指标 '+r.metric_code}</td><td>{mode==='latest'?(r.effective_overlay?.display_value??r.original.value_text):r.original.value_text} {r.unit}{mode==='latest'&&r.effective_overlay?.display_value!=null&&<details><summary>已更正 · 查看原值</summary><p>原始读数：{r.original.value_text} {r.unit}</p></details>}</td><td><time dateTime={sampleInstant(r.observed_at)} title={r.observed_at}>{baseSampleTime(r.observed_at,businessTimezone)}</time></td><td>{source(r.original.source_type)}</td></tr>)}</tbody></table></div>{!values.length&&!busy&&!error&&<p>当前条件下暂无读数；这不代表设备已在线。</p>}{mode==='history'&&(page>0||historyCursors.length>1)&&<nav className="telemetry-modes">
 <button disabled={busy||page===0} onClick={()=>void loadHistory(page-1,historyCursors[page-1])}>上一页</button>
 <span>第{page+1}页</span>
 <button disabled={busy||!historyCursors[page+1]} onClick={()=>void loadHistory(page+1,historyCursors[page+1])}>下一页</button>
 </nav>}{mode==='latest'&&pages>1&&<nav className="telemetry-modes"><button disabled={!current} onClick={()=>setPage(current-1)}>上一页</button><span>第{current+1}/{pages}页</span><button disabled={current+1>=pages} onClick={()=>setPage(current+1)}>下一页</button></nav>}</>}</section>
}
