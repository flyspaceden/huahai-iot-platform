import { probeReferenceName } from './probeReference'
import Identifier from './Identifier'
import { useEffect, useMemo, useRef, useState } from 'react'
import { screenPondSeriesKey, type ScreenPondFrame } from './screenPondData'
import ScreenTrend from './ScreenTrend'
import { metricSourceName, sensorIdentity, type ChannelIdentity } from './channelIdentity'
export type PlatformMetric = { code:number; name:string; unit:string }
export type PlatformChannel = ChannelIdentity & { gateway_id:string; channel_id:string; point_id?:string; point_name?:string|null; name?:string; metric_code?:number; unit?:string }
type Row=Record<string,unknown>
type Props={focusKey?:string;historyChannels?:PlatformChannel[];deviceMessage?:string;screenPond?:{frame:ScreenPondFrame;unit_id:string;onScopeChanged?:(fingerprint:string)=>void};demoStationId?:string;devices?:Row[];showDevices?:boolean;slug?:string;revision?:string;observations:Row[];metrics:PlatformMetric[];channels:PlatformChannel[];trendEnabled:boolean;showMetrics?:boolean;hours?:number;message?:string;notice?:string}
const time=(value:unknown)=>{const t=typeof value==='string'&&/T.*(?:Z|[+-]\d{2}:\d{2})$/i.test(value)?Date.parse(value):NaN;return Number.isFinite(t)?new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}).format(t):'时间待核验'}
const quality=(row:Row)=>{
  if(row.invalidated===true)return '观测已作废'
  const value=String(row.quality??row.quality_status)
  if(value==='SUSPECT')return ''
  return ({GOOD:'样本质量良好',BAD:'质量异常',MISSING:'观测缺失'} as Record<string,string>)[value]??'质量待核验'
}
const source=(value:unknown)=>({DEVICE:'现场设备',TEST_GENERATOR:'合成测试数据',MANUAL:'人工录入',LAB:'实验室',AI_DERIVED:'AI 分析'} as Record<string,string>)[String(value)]??'来源待核验'
const short=(value:unknown)=>{const text=String(value??'未登记');return text.length>20?text.slice(0,8)+'…'+text.slice(-4):text}
const valueText=(value:unknown)=>value==null||value===''?'—':typeof value==='number'?new Intl.NumberFormat('zh-CN',{maximumFractionDigits:6,useGrouping:false}).format(value):String(value)
// 只呈现本条采样年龄；当前DTO没有逐条有效期，不用规则阈值或聚合年龄代替。
const sampleTimeFormatter = new Intl.DateTimeFormat('zh-CN', { timeZone:'Asia/Shanghai', year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', second:'2-digit', hourCycle:'h23' })
export function readingTiming(value: unknown, now = Date.now()) {
  const raw = typeof value === 'string' ? value : ''
  const at = /T.*(?:Z|[+-]\d{2}:\d{2})$/i.test(raw) ? Date.parse(raw) : NaN
  if (!Number.isFinite(at)) return { raw, sample: '采样时间待核验', age: '距今未知', uncertainTime: true }
  const parts = (instant: number) => Object.fromEntries(sampleTimeFormatter.formatToParts(new Date(instant)).map(part=>[part.type,part.value]))
  const date = parts(at), today = parts(now), dateText = `${date.year}-${date.month}-${date.day}`
  const stamp = `${date.hour}:${date.minute}:${date.second}`, sameDay = dateText === `${today.year}-${today.month}-${today.day}`
  const delta = now - at, seconds = Math.floor(Math.abs(delta) / 1000)
  const duration = seconds < 60 ? `${seconds}秒` : seconds < 3600 ? `${Math.floor(seconds/60)}分${seconds%60}秒` : seconds < 86400 ? `${Math.floor(seconds/3600)}小时${Math.floor(seconds%3600/60)}分` : `${Math.floor(seconds/86400)}天${Math.floor(seconds%86400/3600)}小时`
  return { raw, sample: '采样 ' + (sameDay ? stamp : dateText + ' ' + stamp), age: (delta < 0 ? '时间超前' : '距今') + duration, uncertainTime: delta < 0 }
}
export function ReadingTiming({ timing }: { timing: ReturnType<typeof readingTiming> }) {
  return <small className="reading-timing" style={{display:'block',whiteSpace:'normal'}}><time dateTime={timing.sample === '采样时间待核验' ? undefined : timing.raw} title={timing.raw || undefined} style={{display:'block'}}>{timing.sample}</time><span>{timing.age}{timing.uncertainTime && timing.sample !== '采样时间待核验' ? ' · 时间待核验' : ''}</span></small>
}
export function useReadingClock() {
  const [now,setNow] = useState(Date.now)
  useEffect(()=>{const timer=window.setInterval(()=>setNow(Date.now()),15000);return()=>window.clearInterval(timer)},[])
  return now
}
export function buildReadings(observations:Row[],metrics:PlatformMetric[],channels:PlatformChannel[],now = Date.now()) {
  const busesOf=(gateway:unknown)=>channels.filter(c=>c.gateway_id===gateway).map(c=>c.bus_id)
  return observations.map(row=>{
    const channel=channels.find(c=>c.gateway_id===row.gateway_id&&c.channel_id===row.channel_id)
    const metric=metrics.find(m=>m.code===Number(row.metric_code))
    const key=row.channel_id?`${row.gateway_id}:${row.channel_id}`:`${row.sensor_id}:${row.metric_code}`
    // A display name is never an identity. Unnamed/unbound channels remain separate.
    const pointId=channel?.point_id??row.point_id
    const group=pointId?`${row.gateway_id}:point:${pointId}`:row.sensor_id?`${row.gateway_id}:sensor:${row.sensor_id}`:`channel:${key}`
    const point=String(channel?.point_name??row.point_name??(row.sensor_id?'传感器 '+short(row.sensor_id):'测点未命名 · '+short(row.channel_id)))
    const timing = readingTiming(row.observed_at, now)
    const rawUnit=String(row.unit??channel?.unit??metric?.unit??'')
    const qualityValue=String(row.quality??row.quality_status)
    const buses = busesOf(row.gateway_id)
    const sensor = sensorIdentity({...row, ...channel},buses)
    const metricName=probeReferenceName(row.metric_code,row.source_type)??channel?.name??metric?.name??String(row.metric_name??row.metric_code??'未命名指标')
    return {row,key,group,point,timing,sensor,metricName,name:metricSourceName(metricName,{...row,...channel},buses),unit:['—','-'].includes(rawUnit)?'':rawUnit,attention:timing.uncertainTime||row.invalidated===true||!['GOOD','SUSPECT'].includes(qualityValue)}
  }).sort((a,b)=>a.point.localeCompare(b.point,'zh-CN')||a.group.localeCompare(b.group)||Number(a.row.metric_code)-Number(b.row.metric_code)||a.key.localeCompare(b.key))
}
export default function PlatformTelemetry(props:Props){return <Telemetry key={`${props.slug??'preview'}:${props.revision??''}:${props.screenPond?.unit_id??''}:${props.screenPond?.frame.scope_fingerprint??''}`} {...props}/>}
function Telemetry({focusKey,historyChannels=[],deviceMessage,screenPond,demoStationId,devices=[],showDevices=false,slug,revision,observations,metrics,channels,trendEnabled,showMetrics=true,hours=6,message,notice}:Props){
  // 从大屏读数卡点进来时（focusKey）先翻到这一项所在页并选中它
  const [page,setPage]=useState(()=>{const index=focusKey?buildReadings(observations,metrics,channels).findIndex(entry=>entry.key===focusKey):-1;return index<0?0:Math.floor(index/3)}),[search,setSearch]=useState(''),[metric,setMetric]=useState(''),[attentionOnly,setAttentionOnly]=useState(false)
  const [selectedKey,setSelectedKey]=useState(focusKey??''),[detailsOpen,setDetailsOpen]=useState(false)
  const [point,setPoint]=useState('')
  const now = useReadingClock()
  const entries=useMemo(()=>buildReadings(observations,metrics,channels),[observations,metrics,channels,now])
  const points=[...new Map(entries.map(entry=>[entry.group,entry.point])).entries()]
  const filtered=entries.filter(entry=>(!point||entry.group===point)&&(!metric||String(entry.row.metric_code)===metric)&&(!attentionOnly||entry.attention)&&`${entry.point} ${entry.sensor} ${entry.name}`.toLowerCase().includes(search.trim().toLowerCase()))
  const pages=Math.max(1,Math.ceil(filtered.length/3)),current=Math.min(page,pages-1),shown=filtered.slice(current*3,current*3+3)
  const selected=showMetrics?(shown.find(entry=>entry.key===selectedKey)??shown[0]):undefined
  const metricOptions=[...new Map(entries.map(entry=>[String(entry.row.metric_code),entry.metricName])).entries()]
  return <div className="telemetry-workspace" onKeyDown={event=>{if(event.key==='Escape')setDetailsOpen(false)}}>
    {showMetrics&&<>
      {notice&&<p role="status" className="telemetry-partial">{notice}</p>}
      <div className="telemetry-compactbar" title="样本质量只描述该次采样，不代表当前安全；请结合采样时间和现行预警规则判断。"><label>测点<select aria-label="选择测点" value={point} onChange={event=>{setPoint(event.target.value);setPage(0);setDetailsOpen(false)}}><option value="">全部测点 · {entries.length} 项</option>{points.map(([id,name])=><option key={id} value={id}>{name}{points.filter(([,n])=>n===name).length>1?' · '+short(id):''}</option>)}</select></label><details className="telemetry-filters"><summary>筛选{search||metric||attentionOnly?' · 已启用':''}</summary><div className="telemetry-toolbar"><label>查找测点<input aria-label="查找测点或指标" placeholder="测点名称或指标" value={search} onChange={event=>{setSearch(event.target.value);setPage(0)}}/></label><label>指标<select value={metric} onChange={event=>{setMetric(event.target.value);setPage(0)}}><option value="">全部指标</option>{metricOptions.map(([code,name])=><option key={code} value={code}>{name}</option>)}</select></label><label className="telemetry-attention"><input type="checkbox" checked={attentionOnly} onChange={event=>{setAttentionOnly(event.target.checked);setPage(0)}}/>只看需核验</label></div></details><nav className="telemetry-pager" aria-label="指标分页"><span>{current+1} / {pages}</span><button aria-label="上一页指标" disabled={!current} onClick={()=>{setPage(current-1);setDetailsOpen(false)}}>‹</button><button aria-label="下一页指标" disabled={current+1>=pages} onClick={()=>{setPage(current+1);setDetailsOpen(false)}}>›</button></nav></div>
      <div className="telemetry-compactcards">{shown.map((entry,index)=><article className={'telemetry-compactcard series-'+index} data-selected={selected?.key===entry.key} key={entry.key}><button type="button" className="telemetry-reading" aria-pressed={selected?.key===entry.key} aria-label={`选择${entry.point}${entry.sensor ? " · " + entry.sensor : ""}的${entry.name}趋势`} onClick={()=>setSelectedKey(entry.key)}><small className="telemetry-card-point">{entry.point}</small>{entry.sensor&&<small className="telemetry-sensor-source">{entry.sensor}</small>}<span className="telemetry-reading-name">{entry.name}</span><strong>{valueText(entry.row.value??entry.row.value_text)} <small>{entry.unit}</small></strong>{quality(entry.row)&&<span className="telemetry-quality" data-quality={entry.row.invalidated===true?'BAD':String(entry.row.quality??entry.row.quality_status??'UNKNOWN')}>{quality(entry.row)}</span>}<span className="telemetry-peek" role="tooltip"><b>{entry.point} · {entry.name}</b><span>采样 {time(entry.row.observed_at)}（北京）</span><span>{[source(entry.row.source_type),quality(entry.row)].filter(Boolean).join(' · ')}</span><span>点击卡片切换趋势，更多细节查看通道与核验信息</span></span></button><div className="telemetry-card-footer"><ReadingTiming timing={entry.timing}/><button type="button" className="telemetry-details-button" aria-haspopup="dialog" aria-label={`查看${entry.point}${entry.sensor ? " · " + entry.sensor : ""}的${entry.name}更多细节`} onClick={event=>{event.currentTarget.focus({preventScroll:true});setSelectedKey(entry.key);setDetailsOpen(true)}}>更多细节</button></div></article>)}</div>
      {!filtered.length&&<p className="command-empty">{entries.length?'没有符合筛选条件的读数':message??'当前基地暂无可展示观测'}</p>}
      {selected&&detailsOpen&&<ReadingDetails selected={selected} onClose={()=>setDetailsOpen(false)}/>}
    </>}
    <div className={showDevices?"telemetry-lower":"telemetry-lower telemetry-lower--solo"}>{trendEnabled ? slug ? <div className="telemetry-history telemetry-history-compact"><h3>{screenPond ? '本塘历史趋势' : selected?`${selected.point} · ${selected.sensor ? selected.sensor + " · " : ""}${selected.name}`:'历史趋势'}</h3><ScreenTrend screenPond={screenPond} demoStationId={demoStationId} slug={slug} revision={revision} hours={hours} observations={observations} metrics={metrics} channels={channels} historyChannels={historyChannels} compact={showMetrics&&Boolean(selected)} selectedKey={screenPond&&selected?screenPondSeriesKey({...selected.row,...channels.find(channel=>channel.gateway_id===selected.row.gateway_id&&channel.channel_id===selected.row.channel_id)}):selected?.key} onSelectionChange={showMetrics?key=>{const entry=screenPond?entries.find(item=>screenPondSeriesKey({...item.row,...channels.find(channel=>channel.gateway_id===item.row.gateway_id&&channel.channel_id===item.row.channel_id)})===key):entries.find(item=>item.key===key);if(entry)setSelectedKey(entry.key);setDetailsOpen(false)}:undefined}/></div>:<p className="command-empty">保存发布后可查询本站通道趋势。预览保持草稿数据隔离。</p> : <p className="command-empty">{screenPond ? '本塘未启用历史趋势' : '当前基地未启用历史趋势'}</p>}{showDevices&&<section className="telemetry-device-panel"><header><span>接入设备</span><h3>设备状态</h3></header><div className="command-device-list">{devices.length?devices.map((row,index)=><article key={String(row.kind??'GATEWAY')+':'+String(row.equipment_id??row.gateway_id??index)}><strong>{String(row.name??row.gateway_code??'设备未命名')}</strong><span>{({ONLINE:'在线',OFFLINE:'离线',UNKNOWN:'状态未知'} as Record<string,string>)[String(row.online_status)]??'状态未知'}</span><small>最近通信 {typeof row.last_seen_at==='string'&&Number.isFinite(Date.parse(row.last_seen_at))?time(row.last_seen_at):'时间待核验'}</small><details><summary>已应用通道，不代表网关在线</summary>{channels.filter(channel=>channel.gateway_id===row.gateway_id && (row.kind!=='SENSOR' || channel.asset_id===row.physical_asset_id)).map(channel=><p key={channel.channel_id}>{channel.point_name?channel.point_name+' · ':''}{sensorIdentity(channel) ? sensorIdentity(channel)+' · ':''}{channel.name??channel.channel_id} <small>{channel.unit} · <Identifier value={String(channel.channel_id??'—')}/></small></p>)}</details></article>):<p className="command-empty">{deviceMessage || '当前没有可展示设备'}</p>}</div></section>}</div>
  </div>
}

function ReadingDetails({selected,onClose}:{selected:ReturnType<typeof buildReadings>[number];onClose:()=>void}){
  const ref=useRef<HTMLDialogElement>(null)
  useEffect(()=>{const dialog=ref.current;if(!dialog)return;const previous=document.body.style.overflow,opener=document.activeElement;document.body.style.overflow='hidden';if(dialog.showModal)dialog.showModal();else dialog.setAttribute('open','');return()=>{dialog.close?.();document.body.style.overflow=previous;if(opener instanceof HTMLElement&&opener.isConnected)opener.focus({preventScroll:true})}},[])
  return <dialog ref={ref} className="telemetry-detail telemetry-detail-overlay" aria-label="读数详情" onCancel={event=>{event.preventDefault();onClose()}} onClick={event=>{if(event.target===event.currentTarget)onClose()}}><header><div><small>{selected.point}</small><h3>{selected.name} · {valueText(selected.row.value??selected.row.value_text)} {selected.unit}</h3></div><button onClick={()=>onClose()} aria-label="收起读数详情">×</button></header><dl>{selected.sensor&&<div><dt>传感器来源</dt><dd>{selected.sensor}</dd></div>}{quality(selected.row)&&<div><dt>质量状态</dt><dd>{quality(selected.row)}</dd></div>}<div><dt>采样时间（北京）</dt><dd>{time(selected.row.observed_at)}</dd></div><div><dt>数据来源</dt><dd>{source(selected.row.source_type)}</dd></div><div><dt>现场核验</dt><dd>{selected.row.field_verified===true?'已核验':'待核验'}</dd></div><div><dt>网关标识</dt><dd>{String(selected.row.gateway_id??'未登记')}</dd></div><div><dt>{selected.row.channel_id?'采集通道':'传感器标识'}</dt><dd>{String(selected.row.channel_id??selected.row.sensor_id??'未登记')}</dd></div></dl>{selected.row.invalidated===true&&<p role="alert">观测已作废，请勿用作判断依据。</p>}</dialog>
}
