import { probeReferenceName } from './probeReference'
import { uiError } from './uiError'
import { channelIdentity } from './channelIdentity'
import { useEffect,useRef,useState } from 'react'
import { demoSeries } from './screenDemo'
import { screenPondError } from './useScreenPond'
import { parseScreenFieldWeatherSeries, parseScreenPondHistoryChannels, parseScreenPondSeries, screenPondSeriesKey, type ScreenPondFrame } from './screenPondData'
import { request } from './api/http'
import { adminApi } from './api'
import { ReadQueue } from './api/readQueue'
const historyQueue=new ReadQueue(1)
function cancellablePondRead(path:string,signal:AbortSignal):Promise<unknown>{return new Promise((resolve,reject)=>{const cancel=()=>reject(new Error('SCREEN_QUERY_CANCELLED'));if(signal.aborted){cancel();return}signal.addEventListener('abort',cancel,{once:true});void request<unknown>(path,{signal}).then(resolve,reject).finally(()=>signal.removeEventListener('abort',cancel))})}
import type { PlatformChannel as Channel, PlatformMetric as Metric } from './PlatformTelemetry'
const display=(value:unknown)=>value==null?'未提供':typeof value==='object'?JSON.stringify(value):String(value)
const message=(e:unknown)=>e instanceof Error?e.message:'读取失败，请重试'
// 只在历史里有的通道没有 source_type，后端给的是 source_types 数组
const trendSource=(o:Record<string,unknown>)=>o.source_type??(Array.isArray(o.source_types)&&o.source_types.length>0&&o.source_types.every(v=>v==='DEVICE')?'DEVICE':undefined)
const sourceText=(v:unknown)=>({TEST_GENERATOR:'演练数据',DEVICE:'现场设备',MANUAL:'人工录入',LAB:'实验室',AI_DERIVED:'AI分析',ADMIN_MANAGED:'管理建档',LEGACY_IMPORT:'历史导入',UNAVAILABLE:'暂不可用',UNKNOWN:'来源待核验',TEST_ONLY:'仅测试数据',FIELD_UNVERIFIED:'现场来源待核验',FIELD_VERIFIED:'现场来源已核验'} as Record<string,string>)[String(v)]||display(v)
const qualityText=(v:unknown)=>String(v)==='SUSPECT'?'':({GOOD:'质量标记良好',BAD:'质量异常',MISSING:'观测缺失',UNKNOWN:'质量未知'} as Record<string,string>)[String(v)]||'质量待核验'
const shortIdentifier=(value:unknown)=>{const id=display(value);return /^[0-9a-f]{8}-[0-9a-f-]{20,}$/i.test(id)?`${id.slice(0,8)}…${id.slice(-4)}`:id}
const localTime=(v:unknown,seconds=false)=>{
  if(typeof v!=='string'||!Number.isFinite(Date.parse(v)))return '时间待核验'
  return new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:seconds?'2-digit':undefined,hour12:false}).format(new Date(v))
}
export default function Trend({screenPond,demoStationId,slug,hours,observations,revision,metrics=[],channels=[],historyChannels=[],selectedKey,onSelectionChange,compact=false,focus,focusTick=0,onFocusChange,weather}:{screenPond?:{frame:ScreenPondFrame;unit_id:string;onScopeChanged?:(fingerprint:string)=>void};demoStationId?:string;slug:string;hours:number;observations:Record<string,unknown>[];revision?:string;metrics?:Metric[];channels?:Channel[];historyChannels?:Channel[];selectedKey?:string;onSelectionChange?:(key:string)=>void;compact?:boolean
  // 地块画面（2026-12-19）：focus 为“metric:指标编码”或“weather:气象项”，打开时先选中它；
  // weather 为本基地气象站各项，作为另一种来源列进选项，走 weather-series；excludeMetrics 里的探头通道不再重复列出
  // focusTick：再点同一格时加 1，让已手动换过通道的图重新选回这一格；onFocusChange：手动换通道时把对应格子告诉外面
  focus?:string;focusTick?:number;onFocusChange?:(focus:string)=>void;weather?:{items:{code:string;label:string;unit?:string|null}[];excludeMetrics:number[]}}) {
  const [historyDirectory,setHistoryDirectory]=useState<{scope:string;authScope:string;items:Channel[];status:string}|null>(null)
  const [historyFailure,setHistoryFailure]=useState<{scope:string;message:string}|null>(null)
  const [historyPending,setHistoryPending]=useState(''),[historyRetry,setHistoryRetry]=useState(0)
  const [selection,setSelection]=useState(''),[rows,setRows]=useState<Record<string,unknown>[]>([]),[error,setError]=useState(''),[busy,setBusy]=useState(false),[windowHours,setWindowHours]=useState(hours),[tooLarge,setTooLarge]=useState(false),[aggregated,setAggregated]=useState(false),[sampleCount,setSampleCount]=useState(0)
  const [page,setPage]=useState(1),[hoveredIndex,setHoveredIndex]=useState<number|null>(null)
  const [valueMode,setValueMode]=useState<'mean'|'latest'>('mean')
  const generation=useRef(0), requestAbort=useRef<AbortController|null>(null)
  const pendingDirectoryWindow=useRef<{scope:string;start:string;end:string}|null>(null),pendingSeriesWindow=useRef<{scope:string;start:string;end:string}|null>(null)
  const lastIdentity=useRef(''),invalidatedScope=useRef(''),scopeChange=useRef(screenPond?.onScopeChanged)
  scopeChange.current=screenPond?.onScopeChanged
  const [invalidScope,setInvalidScope]=useState('')
  const [updatedAt,setUpdatedAt]=useState(''),[seriesStatus,setSeriesStatus]=useState('')
  const [queriedWindow,setQueriedWindow]=useState<{start:number;end:number}|null>(null)
  const authScope=JSON.stringify([slug,revision,screenPond?.unit_id,screenPond?.frame.viewer_id,screenPond?.frame.organization_id,screenPond?.frame.station_id,screenPond?.frame.revision_id,screenPond?.frame.membership_version,screenPond?.frame.scope_fingerprint,screenPond?.frame.data_truth,screenPond?.frame.source_type,screenPond?.frame.test_only])
  const historyScope=JSON.stringify([authScope,windowHours]),scopeInvalid=invalidScope===authScope
  const invalidateScope=()=>{
    if(invalidatedScope.current===authScope)return
    invalidatedScope.current=authScope;generation.current+=1;requestAbort.current?.abort()
    setInvalidScope(authScope);setHistoryDirectory(null);setHistoryFailure(null);setHistoryPending('');setRows([]);setQueriedWindow(null);setSelection('');setBusy(false);setSeriesStatus('')
    scopeChange.current?.(screenPond!.frame.scope_fingerprint)
  }
  const needsHistory=Boolean(screenPond)&&historyChannels.length===0
  useEffect(()=>{
    if(!screenPond||!needsHistory||scopeInvalid)return
    let active=true
    const controller=new AbortController(),end=new Date(),window=pendingDirectoryWindow.current?.scope===historyScope?pendingDirectoryWindow.current:{scope:historyScope,start:new Date(end.getTime()-windowHours*3600000).toISOString(),end:end.toISOString()}
    pendingDirectoryWindow.current=window
    setHistoryFailure(null);setHistoryPending(historyScope)
    const query=new URLSearchParams({time_from:window.start,time_to:window.end})
    void cancellablePondRead(`/screens/${encodeURIComponent(screenPond.frame.station_id)}/ponds/${encodeURIComponent(screenPond.unit_id)}/history-channels?${query}`,controller.signal)
      .then(value=>parseScreenPondHistoryChannels(value,screenPond.frame,screenPond.unit_id,window))
      .then(value=>{if(active){if(value.complete)pendingDirectoryWindow.current=null;setHistoryDirectory(previous=>({scope:historyScope,authScope,items:value.complete?value.items:previous?.authScope===authScope?previous.items:[],status:value.module_status}))}})
      .catch(error=>{if(active){if(error instanceof Error&&error.message==='SCREEN_POND_SCOPE_CHANGED'){invalidateScope();setError(screenPondError(error))}else setHistoryFailure({scope:historyScope,message:screenPondError(error)})}})
      .finally(()=>{if(active)setHistoryPending('')})
    return()=>{active=false;controller.abort()}
  },[historyScope,needsHistory,historyRetry,scopeInvalid])
  const loadedHistory=historyDirectory?.scope===historyScope?historyDirectory:null
  useEffect(()=>{
    if(!needsHistory||loadedHistory?.status!=='UPDATING'||scopeInvalid||historyPending===historyScope)return
    const timer=setInterval(()=>{if(!document.hidden)setHistoryRetry(value=>value+1)},3000)
    return()=>clearInterval(timer)
  },[historyDirectory,needsHistory,scopeInvalid,historyPending,historyScope])
  const directoryError=historyFailure?.scope===historyScope?historyFailure.message:''
  const availableHistory=scopeInvalid?[]:historyChannels.length?historyChannels:historyDirectory?.authScope===authScope?historyDirectory.items:[]
  const key=(o:Record<string,unknown>)=>screenPond?screenPondSeriesKey(o):o.channel_id?`${o.gateway_id}:${o.channel_id}`:`${o.sensor_id}:${o.metric_code}`
  const excluded=new Set(weather?.items.length?weather.excludeMetrics:[])
  const channelOptions:[string,Record<string,unknown>][]=(scopeInvalid?[]:[...channels,...(screenPond?availableHistory:[])]).filter(c=>!excluded.has(Number(c.metric_code))).map(c=>[key({...c}),{...c}])
  const optionMap=new Map<string,Record<string,unknown>>()
  const remember=(id:string,row:Record<string,unknown>)=>{const prior=optionMap.get(id);optionMap.set(id,{...prior,...row,point_name:typeof row.point_name==='string'&&row.point_name.trim()?row.point_name:prior?.point_name})}
  channelOptions.forEach(([id,row])=>remember(id,row))
  if(!scopeInvalid)observations.forEach(row=>remember(key(row),row))
  if(!scopeInvalid&&screenPond)weather?.items.forEach(item=>optionMap.set('weather:'+item.code,{weather_item:item.code,name:item.label,unit:item.unit??''}))
  const options=[...optionMap.entries()]
  const allChannels=options.map(([,row])=>row)
  const optionSignature=options.map(([id])=>id).join('|')
  const selectedValid=options.some(([id])=>id===selection)
  const confirmedSource=(id:string)=>id.startsWith('weather:')||!screenPond||!needsHistory||[...channels,...observations].some(value=>key({...value})===id)||Boolean(loadedHistory?.status==='OK'&&loadedHistory.items.some(value=>key({...value})===id))
  const sourceConfirmed=confirmedSource(selection)
  useEffect(()=>{generation.current+=1;requestAbort.current?.abort();setRows([]);setQueriedWindow(null);setError('');setSeriesStatus('');setBusy(false);setSelection('');setWindowHours(hours);setTooLarge(false);setAggregated(false);setSampleCount(0);setPage(1);setHoveredIndex(null);return()=>{generation.current+=1;requestAbort.current?.abort()}},[authScope,hours])
  useEffect(()=>{if(selection&&!selectedValid){generation.current+=1;requestAbort.current?.abort();setRows([]);setQueriedWindow(null);setBusy(false);setSelection('');setError('');setTooLarge(false);setAggregated(false);setSampleCount(0);setPage(1);setHoveredIndex(null)}},[optionSignature,selection,selectedValid])
  const load=async(queryHours=windowHours, chosenKey=selection)=>{
    const chosen=options.find(([id])=>id===chosenKey)?.[1];if(!chosen||scopeInvalid||!confirmedSource(chosenKey))return
    const identity=[slug,revision,screenPond?.unit_id,screenPond?.frame.scope_fingerprint,chosenKey,queryHours].join('|');const retain=lastIdentity.current===identity
    requestAbort.current?.abort();const controller=new AbortController();requestAbort.current=controller;const epoch=++generation.current;if(!retain){setRows([]);setQueriedWindow(null);setAggregated(false);setSampleCount(0);setPage(1)}setBusy(true);setError('');setTooLarge(false);setWindowHours(queryHours);setHoveredIndex(null)
    try{
      if(queryHours>24&&!chosen.channel_id&&!chosen.weather_item&&!demoStationId)throw new Error('旧版原始通道最多查询24小时，请选择更短的时间范围。')
      const end=new Date(),window=pendingSeriesWindow.current?.scope===identity?pendingSeriesWindow.current:{scope:identity,start:new Date(end.getTime()-queryHours*3600000).toISOString(),end:end.toISOString()},query=new URLSearchParams({time_from:window.start,time_to:window.end})
      if(chosen.channel_id){query.set('gateway_id',String(chosen.gateway_id));query.set('channel_id',String(chosen.channel_id));query.set('buckets','48')}else{query.set('metric_code',String(chosen.metric_code));if(chosen.sensor_id)query.set('sensor_id',String(chosen.sensor_id))}
      const r=screenPond&&chosen.weather_item ? await historyQueue.run(async()=>{if(epoch!==generation.current)throw new Error('SCREEN_QUERY_CANCELLED');const item=String(chosen.weather_item),weatherQuery=new URLSearchParams({time_from:window.start,time_to:window.end,item,buckets:'48'});return parseScreenFieldWeatherSeries(await cancellablePondRead(`/screens/${encodeURIComponent(screenPond.frame.station_id)}/ponds/${encodeURIComponent(screenPond.unit_id)}/weather-series?${weatherQuery}`,controller.signal),screenPond.frame,screenPond.unit_id,item)}) : screenPond ? await historyQueue.run(async()=>{if(epoch!==generation.current)throw new Error('SCREEN_QUERY_CANCELLED');const identity={point_id:String(chosen.point_id??''),gateway_id:String(chosen.gateway_id??''),channel_id:String(chosen.channel_id??''),metric_code:Number(chosen.metric_code),output_unit:String(chosen.unit??''),unregistered_source:chosen.physical_asset_id===null,physical_asset_id:typeof chosen.physical_asset_id==='string'?chosen.physical_asset_id:undefined,asset_id:typeof chosen.asset_id==='string'?chosen.asset_id:undefined};query.set('unregistered_source',String(identity.unregistered_source));if(identity.physical_asset_id)query.set('physical_asset_id',identity.physical_asset_id);if(identity.asset_id)query.set('asset_id',identity.asset_id);query.set('output_unit',identity.output_unit);query.set('point_id',identity.point_id);query.set('metric_code',String(identity.metric_code));return parseScreenPondSeries(await cancellablePondRead(`/screens/${encodeURIComponent(screenPond.frame.station_id)}/ponds/${encodeURIComponent(screenPond.unit_id)}/series?${query}`,controller.signal),screenPond.frame,screenPond.unit_id,identity)}) : demoStationId ? { items:demoSeries(demoStationId,Number(chosen.metric_code),queryHours), revision_id:revision ?? '', aggregated:false, sample_count:49 } : await historyQueue.run(async()=>{if(epoch!==generation.current)throw new Error('SCREEN_QUERY_CANCELLED');return adminApi.read<{items:Record<string,unknown>[];revision_id:string;aggregated?:boolean;sample_count?:number}>(`/screens/${encodeURIComponent(slug)}/series?${query}`,controller.signal)})
      if(revision&&r.revision_id!==revision)throw new Error('配置版本已变化，请重新读取')
      if(epoch===generation.current){lastIdentity.current=identity;pendingSeriesWindow.current='module_status' in r&&r.module_status==='UPDATING'?window:null;setQueriedWindow({start:Date.parse(window.start),end:Date.parse(window.end)});setSeriesStatus('module_status' in r?String(r.module_status):'');setUpdatedAt(localTime(new Date().toISOString()));setRows(r.items);setAggregated(r.aggregated===true);setSampleCount(Number(('sample_count' in r?r.sample_count:undefined)??r.items.length))}
    }catch(e){if(epoch===generation.current){if(screenPond&&e instanceof Error&&e.message==='SCREEN_POND_SCOPE_CHANGED'){invalidateScope();setError(screenPondError(e));return}const rawReason=message(e),reason=screenPond&&!/TELEMETRY_RESULT_TOO_LARGE|SCREEN_SUMMARY_TIMEOUT/.test(rawReason)?screenPondError(e):rawReason;if(screenPond||!/ADMIN_HTTP_5|SCREEN_QUERY_BUSY|SCREEN_SUMMARY_TIMEOUT|NETWORK|Failed to fetch/i.test(rawReason)){setRows([]);lastIdentity.current=''}const large=reason.includes('TELEMETRY_RESULT_TOO_LARGE'),timeout=reason.includes('SCREEN_SUMMARY_TIMEOUT');setTooLarge(large||timeout);setError(timeout?'完整时间窗的汇总查询超时，请缩短时间或稍后重试。':large?'所选时间窗超过安全查询上限，未生成不完整趋势。':uiError(reason, '读取失败，请重试'))}}finally{if(epoch===generation.current)setBusy(false)}
  }
  useEffect(()=>{if(selectedKey&&options.some(([id])=>id===selectedKey)){setSelection(selectedKey);void load(windowHours,selectedKey)}},[selectedKey,authScope])
  const appliedFocus=useRef('')
  const [focusMissing,setFocusMissing]=useState('')
  useEffect(()=>{
    if(!focus||appliedFocus.current===focus+'|'+authScope+'|'+focusTick)return
    const hit=focus.startsWith('weather:')?options.find(([id])=>id===focus):options.filter(([,o])=>!o.weather_item&&'metric:'+String(o.metric_code)===focus).sort(([,a],[,b])=>String(b.last_observed_at??'').localeCompare(String(a.last_observed_at??'')))[0]
    if(!hit){if(loadedHistory&&loadedHistory.status!=='UPDATING'){setFocusMissing(focus);setSelection('');setRows([])}return}
    if(!confirmedSource(hit[0]))return
    appliedFocus.current=focus+'|'+authScope+'|'+focusTick;setFocusMissing('');setSelection(hit[0]);void load(windowHours,hit[0])
  },[focus,focusTick,optionSignature,authScope,loadedHistory?.status])
  const loader=useRef(load);loader.current=load
  useEffect(()=>{
    if(seriesStatus!=='UPDATING'||!selection||!sourceConfirmed||scopeInvalid||busy)return
    const timer=setInterval(()=>{if(!document.hidden)void loader.current()},3000)
    return()=>clearInterval(timer)
  },[seriesStatus,selection,sourceConfirmed,scopeInvalid,busy])
  // 气象走势超过 24 小时要按天查原始读数，改成 10 分钟刷新一次（审查 2026-12-19）
  useEffect(()=>{if(!selection)return;const timer=setInterval(()=>{if(document.visibilityState!=='hidden')void loader.current()},selection.startsWith('weather:')&&windowHours>24?600000:60000);return()=>clearInterval(timer)},[selection,windowHours])
  const instant=aggregated&&(Boolean(screenPond)||valueMode==='latest')
  const latestAvailable=rows.length>0&&rows.every(row=>'latest_value' in row)
  const rowValue=(row:Record<string,unknown>)=>instant&&!screenPond?row.latest_value:row.value
  const rowQuality=(row:Record<string,unknown>)=>instant&&!screenPond?row.latest_quality??'MISSING':row.quality
  const rowSources=(row:Record<string,unknown>)=>instant&&!screenPond?(row.latest_source_type?sourceText(row.latest_source_type):'无有效观测'):Array.isArray(row.source_types)?row.source_types.map(sourceText).join('、')||'无有效观测':sourceText(row.source_type)
  const sampleTime=(row:Record<string,unknown>)=>typeof row.latest_observed_at_ms==='number'?localTime(new Date(row.latest_observed_at_ms).toISOString(),true):'—'
  const bucketMinutes=rows.length?(Number(rows[0].time_to_ms)-Number(rows[0].time_from_ms))/60000:0
  const bucketLabel=Number.isFinite(bucketMinutes)&&bucketMinutes>=0.01?bucketMinutes>=60?`${Number((bucketMinutes/60).toFixed(2))}小时`:`${Number(bucketMinutes.toFixed(2))}分钟`:'段'
  const plotted=(selectedValid?rows:[]).map(r=>({
    t:aggregated?(instant&&typeof r.latest_observed_at_ms==='number'?r.latest_observed_at_ms:(Number(r.time_from_ms)+Number(r.time_to_ms))/2):Date.parse(String(r.observed_at)),
    v:r.invalidated===true||['BAD','MISSING'].includes(String(rowQuality(r)))||rowValue(r)==null||rowValue(r)===''?NaN:Number(rowValue(r)),
    quality:String(rowQuality(r)??'UNKNOWN'),
    row:r,
  })).filter(p=>Number.isFinite(p.t)).sort((a,b)=>a.t-b.t)
  const numeric=plotted.filter(p=>Number.isFinite(p.v))
  const excludedCount=aggregated?rows.reduce((sum,row)=>sum+Number(row.excluded_count??0),0):0
  const minV=Math.min(...numeric.map(p=>p.v)),maxV=Math.max(...numeric.map(p=>p.v))
  const padding=numeric.length?Math.max((maxV-minV)*.1,Math.abs(maxV)*.0001,.001):1
  const axisMin=minV-padding,axisMax=maxV+padding
  const first=screenPond&&queriedWindow?queriedWindow.start:aggregated?Math.min(...rows.map(r=>Number(r.time_from_ms)).filter(Number.isFinite)):numeric[0]?.t??0
  const last=screenPond&&queriedWindow?queriedWindow.end:aggregated?Math.max(...rows.map(r=>Number(r.time_to_ms)).filter(Number.isFinite)):numeric.at(-1)?.t??1
  const chartX=(t:number)=>62+(t-first)/Math.max(1,last-first)*530
  const chartY=(v:number)=>188-(v-axisMin)/Math.max(.001,axisMax-axisMin)*160
  const hovered=hoveredIndex===null?null:numeric[hoveredIndex]??null
  const selected=options.find(([id])=>id===selection)?.[1]
  const rain=selected?.weather_item==='rain_24h'
  const rawUnit=String(selected?.unit??metrics.find(m=>m.code===Number(selected?.metric_code))?.unit??'');const unit=['—','-'].includes(rawUnit)?'':rawUnit
  const rowTime=(r:Record<string,unknown>)=>typeof r.time_from_ms==='number'?r.time_from_ms:Date.parse(String(r.observed_at))||0
  const newestFirst=[...rows].sort((a,b)=>rowTime(b)-rowTime(a))
  const pageSize=10,pageCount=Math.max(1,Math.ceil(newestFirst.length/pageSize))
  const visibleRows=newestFirst.slice((page-1)*pageSize,page*pageSize)
  const showQualityColumn=newestFirst.some(row=>qualityText(rowQuality(row))!=='')
  const segments:string[][]=[]
  let previousBucket:number|null=null
  for(const point of plotted){
    if(!Number.isFinite(point.v)){segments.push([]);previousBucket=null;continue}
    const bucket=screenPond&&queriedWindow?Math.floor((point.t-first)/Math.max(1,Math.ceil((last-first)/48))):null
    if(!segments.length||(bucket!==null&&previousBucket!==null&&bucket>previousBucket+1))segments.push([])
    segments[segments.length-1].push(`${chartX(point.t)},${chartY(point.v)}`)
    previousBucket=bucket
  }
  const preparingHistory=needsHistory&&!sourceConfirmed&&(historyPending===historyScope||loadedHistory?.status==='UPDATING')
  const emptyMessage=scopeInvalid?'权限或配置已变化，请重新读取':seriesStatus==='UPDATING'?'历史资料更新中…':busy?windowHours===168?'正在读取最近1周数据…':'正在读取历史…':preparingHistory?'正在准备历史查询…':directoryError&&!sourceConfirmed?'历史来源读取失败，请重试':!selection?(focusMissing&&focusMissing===focus?'所选时段没有这项读数':'选择一个本站通道查看趋势'):error?'历史读取失败，请重试':seriesStatus&&!['OK','NO_DATA'].includes(seriesStatus)?'历史趋势暂不可用':!queriedWindow?'点击“查询历史”查看所选时段':'尚无可绘制历史观测'
  return <div aria-busy={busy||preparingHistory} className={`trend-content ${compact&&(!screenPond||options.length<=1)?'trend-compact':''}`}>
    {needsHistory&&<div className="trend-history-sources" aria-label="历史来源状态">
      {historyPending===historyScope&&<span role="status">正在读取历史来源…</span>}
      {directoryError&&<><span role="alert">历史来源读取失败：{directoryError}</span><button type="button" onClick={()=>setHistoryRetry(value=>value+1)}>重试历史来源</button></>}
      {loadedHistory&&loadedHistory.status!=='OK'&&<span role="status">{({UPDATING:'正在整理历史来源…',NO_DATA:'所选时段暂无历史来源',FORBIDDEN:'无权查看本塘历史来源',DISABLED:'本塘历史趋势栏目未启用',NOT_PUBLISHED:'历史来源尚未加入大屏配置'} as Record<string,string>)[loadedHistory.status]??'历史来源状态待核对'}</span>}
    </div>}
    <div className="trend-toolbar">
      <label>本站通道<select value={selection} onChange={e=>{generation.current+=1;requestAbort.current?.abort();pendingDirectoryWindow.current=null;pendingSeriesWindow.current=null;setBusy(false);setRows([]);setQueriedWindow(null);setSeriesStatus('');setSelection(e.target.value);onSelectionChange?.(e.target.value);{const o=options.find(([id])=>id===e.target.value)?.[1],k=o?(o.weather_item?'weather:'+String(o.weather_item):'metric:'+String(o.metric_code)):'';setFocusMissing('');if(k&&onFocusChange){appliedFocus.current=k+'|'+authScope+'|'+focusTick;onFocusChange(k)}}setError('');setTooLarge(false);setAggregated(false);setSampleCount(0);setPage(1);setHoveredIndex(null)}}><option value="">选择通道</option>{options.map(([id,o])=><option key={id} value={id}>{o.weather_item ? '气象站 · '+String(o.name)+(o.unit?' · '+String(o.unit):'') : screenPond ? String(o.point_name??'测点待命名')+' · '+String(probeReferenceName(o.metric_code,trendSource(o))??metrics.find(m=>m.code===Number(o.metric_code))?.name??o.name??o.metric_code)+' · '+(o.physical_asset_id?'探头 '+shortIdentifier(o.physical_asset_id):o.asset_id?'探头 '+shortIdentifier(o.asset_id):'来源待核对')+(o.physical_asset_id?'':'（未登记实物）')+' · '+(typeof o.unit==='string'&&o.unit?o.unit:'单位未标') : o.channel_id&&channelIdentity(o,allChannels)?`${channelIdentity(o,allChannels)} · `:''}{!screenPond&&<>{display(probeReferenceName(o.metric_code,trendSource(o))??metrics.find(m=>m.code===Number(o.metric_code))?.name??o.name??o.metric_name??o.metric_code)} · {o.channel_id?'通道':'传感器'} {shortIdentifier(o.channel_id??o.sensor_id)}</>}</option>)}</select></label>
      <label>趋势时间范围<select value={windowHours} onChange={e=>{generation.current+=1;requestAbort.current?.abort();pendingDirectoryWindow.current=null;pendingSeriesWindow.current=null;setBusy(false);setRows([]);setQueriedWindow(null);setSeriesStatus('');setError('');setTooLarge(false);setAggregated(false);setSampleCount(0);setWindowHours(Number(e.target.value));setPage(1);setHoveredIndex(null)}}>{[1,6,24,168].map(value=><option key={value} value={value} disabled={value===168&&!screenPond&&!selected?.channel_id&&!demoStationId}>{value===168?'最近1周':`最近 ${value} 小时`}</option>)}</select></label>
      <button disabled={busy||!selectedValid||!sourceConfirmed||scopeInvalid} onClick={()=>{void load()}}>{busy && windowHours===168 ? '正在读取1周…' : '查询历史'}</button>
    </div>
    {!screenPond&&aggregated&&rows.length>0&&<><div className="trend-value-mode" role="group" aria-label="历史数值显示方式"><span>显示方式</span><button type="button" aria-pressed={!instant} onClick={()=>{setValueMode('mean');setHoveredIndex(null)}}>均值</button><button type="button" aria-pressed={instant} disabled={!latestAvailable} onClick={()=>{setValueMode('latest');setHoveredIndex(null)}}>瞬时值</button></div><p className="trend-note" aria-live="polite">{instant?`每${bucketLabel}取最后一条有效采样，不做平均；图表和明细显示实际采样时间。`:`每${bucketLabel}内有效采样的平均值，不是某一次采样的瞬时值。`}{!latestAvailable&&' 当前历史接口尚未提供瞬时值。'}</p></>}
    {busy&&rows.length>0&&<p role="status">正在更新趋势 · 保留上次结果（{updatedAt}）</p>}{error&&<p role="alert">{error}{rows.length>0&&` · 当前显示上次结果（${updatedAt}）`}</p>}
    {seriesStatus&&!['OK','NO_DATA','UPDATING'].includes(seriesStatus)&&<p role="status">{({FORBIDDEN:'无权查看本塘历史趋势',DISABLED:'本塘历史趋势栏目未启用',NOT_PUBLISHED:'该历史通道尚未加入大屏配置',UNAVAILABLE:'本塘历史趋势暂不可用'} as Record<string,string>)[seriesStatus]??'历史趋势状态待核对'}</p>}
    {tooLarge&&windowHours>1&&<button disabled={busy} onClick={()=>{void load(1)}}>改查最近 1 小时</button>}
    {screenPond&&<p className="trend-note">{selected?.weather_item==='rain_24h'?'每段画这一段下的雨量，曲线缺口不补值。':'每时间桶保留末次实测，曲线缺口不补值。'}</p>}
    {aggregated&&rows.length>0&&<details className="trend-method" open={!compact}><summary hidden={!compact}>数据说明 · {sampleCount} 条有效观测</summary><p className="trend-note">完整时间窗内 {sampleCount} 条有效观测，按 {rows.length} 个时间段{instant?'各取最后一条有效采样':'取均值'}；排除 {excludedCount} 条异常或非数值记录，缺口断线。</p></details>}
    {numeric.length>0?<><div className="trend-stats" aria-label="所选通道趋势统计"><span>{aggregated&&!instant?'最近一段均值':(rain?'最近一段雨量':'最新瞬时值')} <strong>{numeric.at(-1)!.v.toFixed(2)} {unit}</strong></span><span>{aggregated&&!instant?'最低均值':(rain?'最少一段雨量':'最低瞬时值')} <strong>{minV.toFixed(2)} {unit}</strong></span><span>{aggregated&&!instant?'最高均值':(rain?'最多一段雨量':'最高瞬时值')} <strong>{maxV.toFixed(2)} {unit}</strong></span><span>{aggregated?'有效样本':'可绘制观测'} <strong>{aggregated?sampleCount:numeric.length}</strong></span></div><div className="trend-chart-wrap" onMouseLeave={()=>setHoveredIndex(null)}><svg className="trend-chart" viewBox="0 0 620 240" role="img" aria-label="所选物理通道历史趋势">
      {[axisMax,(axisMax+axisMin)/2,axisMin].map((tick,index)=><g key={index}><line className="trend-chart-grid" x1="62" x2="592" y1={28+index*80} y2={28+index*80}/><text x="4" y={32+index*80} fill="currentColor" fontSize="11">{tick.toFixed(2)}</text></g>)}
      <path d="M62 28 V188 H592" stroke="currentColor" fill="none" opacity=".35"/>
      {segments.filter(segment=>segment.length>1).map((segment,index)=><polyline className="trend-chart-line" key={index} points={segment.join(' ')}/>)}
      {hovered&&<><line className="trend-crosshair" x1={chartX(hovered.t)} x2={chartX(hovered.t)} y1="28" y2="188"/><line className="trend-crosshair" x1="62" x2={chartX(hovered.t)} y1={chartY(hovered.v)} y2={chartY(hovered.v)}/></>}
      {numeric.map((point,index)=><circle className="trend-point" data-quality={point.quality==='SUSPECT'?undefined:point.quality} key={`${point.t}-${index}`} cx={chartX(point.t)} cy={chartY(point.v)} r={hoveredIndex===index?7:4.5} tabIndex={0} aria-label={[aggregated&&!instant?localTime(new Date(Number(point.row.time_from_ms)).toISOString()):localTime(new Date(point.t).toISOString(),true),point.v.toFixed(2)+' '+unit,qualityText(point.quality)].filter(Boolean).join('，')} onMouseEnter={()=>setHoveredIndex(index)} onFocus={()=>setHoveredIndex(index)} onBlur={()=>setHoveredIndex(null)}/>)}
      {hovered&&(()=>{const x=chartX(hovered.t),y=chartY(hovered.v),timeX=Math.min(Math.max(x,106),548),stamp=localTime(new Date(aggregated&&!instant?Number(hovered.row.time_from_ms):hovered.t).toISOString());return <g className="trend-axis-marks" aria-hidden="true"><rect x="2" y={y-9} width="58" height="18" rx="3"/><text x="31" y={y+4} textAnchor="middle">{hovered.v.toFixed(2)}</text><rect x={timeX-44} y="193" width="88" height="18" rx="3"/><text x={timeX} y="206" textAnchor="middle">{stamp}</text></g>})()}
      {windowHours>24&&<text x="327" y="222" textAnchor="middle" fill="currentColor" fontSize="11">{localTime(new Date((first+last)/2).toISOString())}</text>}<text x="62" y="222" fill="currentColor" fontSize="11">{localTime(new Date(first).toISOString())}</text><text x="490" y="222" fill="currentColor" fontSize="11">{localTime(new Date(last).toISOString())}</text>
    </svg>{hovered&&<div className="trend-tooltip" style={chartX(hovered.t)>365?{left:12}:{right:12}}><strong>{aggregated&&!instant?`时间段 ${localTime(new Date(Number(hovered.row.time_from_ms)).toISOString())}–${localTime(new Date(Number(hovered.row.time_to_ms)).toISOString())}`:`采样 ${localTime(new Date(hovered.t).toISOString(),true)}`}</strong><strong>{aggregated&&!instant?'均值':rain?'这一段雨量':'瞬时值'} {hovered.v.toFixed(2)} {unit}</strong><span>{[qualityText(hovered.quality),rowSources(hovered.row)].filter(Boolean).join(' · ')}</span>{aggregated&&<span>段内样本 {display(hovered.row.sample_count)} · 区间 {display(hovered.row.minimum)}–{display(hovered.row.maximum)} {unit}</span>}</div>}</div></>:<div className="trend-empty" role={busy||preparingHistory||seriesStatus==='UPDATING'?'status':undefined}>{emptyMessage}{queriedWindow&&!busy&&!preparingHistory&&!error&&['OK','NO_DATA',''].includes(seriesStatus)&&<small>异常或作废观测不会绘入曲线；缺失值不补造</small>}</div>}
    {selectedValid&&rows.length>0&&<details className="trend-details"><summary>查看观测明细（{rows.length} 条，最新在前）</summary><table><thead><tr><th>{aggregated&&!instant?'时间段（北京时间）':'采样时间（北京时间）'}</th><th>{aggregated&&!instant?'均值':rain?'这一段雨量':'瞬时值'}</th><th>段内最小 / 最大</th><th>{aggregated?'段内有效样本':'样本数'}</th>{showQualityColumn&&<th>质量</th>}<th>来源</th></tr></thead><tbody>{visibleRows.map((r,i)=><tr key={`${rowTime(r)}-${i}`}><td>{aggregated?instant?sampleTime(r):`${localTime(new Date(Number(r.time_from_ms)).toISOString())}–${localTime(new Date(Number(r.time_to_ms)).toISOString())}`:localTime(r.observed_at,true)}</td><td>{display(rowValue(r))}</td><td>{r.minimum!=null||r.maximum!=null?`${display(r.minimum)} / ${display(r.maximum)}`:'—'}</td><td>{display(r.sample_count??1)}</td>{showQualityColumn&&<td>{qualityText(rowQuality(r))}</td>}<td>{rowSources(r)}</td></tr>)}</tbody></table><div className="trend-pagination"><span>第 {page} / {pageCount} 页 · 每页 {pageSize} 条</span><button type="button" disabled={page===1} onClick={()=>setPage(p=>p-1)}>上一页</button><button type="button" disabled={page===pageCount} onClick={()=>setPage(p=>p+1)}>下一页</button></div></details>}
  </div>
}
