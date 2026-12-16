import { probeReferenceName } from './probeReference'
import { useState } from 'react'
import type { PlatformMetric } from './PlatformTelemetry'
import type { ScreenLegacyAdvice,ScreenLegacyAlert,ScreenLegacyInspection,ScreenLegacyObservation } from './screenPondData'
import './screen-pond-legacy.css'
const when=(value:string|null)=>value&&Number.isFinite(Date.parse(value))?new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}).format(new Date(value)):'时间未记录'
const source=(value:string)=>({DEVICE:'设备采集',TEST_GENERATOR:'合成测试数据',MANUAL:'人工记录',LAB:'实验室',AI_DERIVED:'AI分析',LEGACY_IMPORT:'历史导入',ADMIN_MANAGED:'管理建档'} as Record<string,string>)[value]??'来源待核实'
const state=(value?:string)=>({DISABLED:'本塘未启用此栏目',FORBIDDEN:'无权查看本塘这类资料',UNAVAILABLE:'历史资料暂时无法读取',NEEDS_REVIEW:'部分历史归属待核对',NO_DATA:'暂无已归档资料',OK:'暂无已归档资料'} as Record<string,string>)[value??'']??'历史资料状态尚未核实'
export function ScreenPondLegacyAlerts({rows,status}:{rows:ScreenLegacyAlert[];status?:string}){
 const[page,setPage]=useState(0)
 if(status==='DISABLED'||status==='NO_DATA')return null
 const ordered=[...rows].sort((a,b)=>Date.parse(b.triggered_at)-Date.parse(a.triggered_at)||a.alert_id.localeCompare(b.alert_id))
 const pages=Math.max(1,Math.ceil(rows.length/4)),current=Math.min(page,pages-1)
 const originalStatus={OPEN:'原系统未解除',ACKNOWLEDGED:'原系统已确认，尚未解除',RESOLVED:'原系统已解除',SUPPRESSED:'原系统已抑制'}
 return <section className="screen-legacy-readings screen-legacy-alerts" aria-label="历史预警"><details>
  <summary>历史预警{rows.length>0?'（'+rows.length+'条）':''}</summary>
  <p className="screen-legacy-tag">仅供追溯，不延续提醒</p>
  {status==='NEEDS_REVIEW'&&<p role="status">{state(status)}</p>}
  {ordered.length?<><div className="command-record-list">{ordered.slice(current*4,current*4+4).map(item=><article key={item.alert_id}>
   <strong>{item.title||'历史预警'}</strong>
   <p>{originalStatus[item.original_status]}</p><p>{when(item.triggered_at)}（北京） · {item.source_type===null?'来源未记录':source(item.source_type)}</p>
   <details><summary>查看历史依据</summary>
    <p>{item.message}</p>
    {item.original_status==='ACKNOWLEDGED'&&<p>原确认时间：{when(item.original_acknowledged_at)}</p>}
    {item.original_status==='RESOLVED'&&<p>原解除时间：{when(item.original_resolved_at)}</p>}
    {item.original_status==='SUPPRESSED'&&<p>原抑制时间：{when(item.original_suppressed_at)}</p>}
    <p>原等级：{({INFO:'提示',WARNING:'预警',LOW:'低',MEDIUM:'中',HIGH:'高',CRITICAL:'紧急'} as const)[item.severity]}</p>
    <p>归档时间：{when(item.archived_at)}</p><p>归属清单：{item.manifest_id}</p>
   </details>
  </article>)}</div><nav className="screen-legacy-pager" aria-label="历史预警分页"><button disabled={!current} onClick={()=>setPage(current-1)}>上一页</button><span>{current+1} / {pages}</span><button disabled={current+1>=pages} onClick={()=>setPage(current+1)}>下一页</button></nav></>:<p className="command-empty">{state(status)}</p>}
 </details></section>
}
export function ScreenPondInspections({rows,status}:{rows:ScreenLegacyInspection[];status?:string}){return <div className="command-record-list screen-legacy-records"><span className="screen-legacy-tag">历史品质记录</span>{status==='NEEDS_REVIEW'&&<p role="status">{state(status)}</p>}{rows.length?rows.slice(0,4).map(row=><article key={row.inspection_id}><strong>{({PASS:'检测通过',FAIL:'检测未通过',INCONCLUSIVE:'检测结论待定'} as Record<string,string>)[row.status]??'检测状态待核实'}</strong><p>{when(row.finalized_at)} · {source(row.source_type)}</p><details><summary>查看记录来源</summary><p>检测记录：{row.inspection_id}</p><p>关联批次：{row.batch_id}</p></details></article>):<p className="command-empty">{state(status)}</p>}</div>}
export function ScreenPondAdvice({rows,status}:{rows:ScreenLegacyAdvice[];status?:string}){return <div className="command-record-list screen-legacy-records"><span className="screen-legacy-tag">已审核历史建议</span>{status==='NEEDS_REVIEW'&&<p role="status">{state(status)}</p>}{rows.length?rows.slice(0,4).map(row=><article key={row.advice_id}><strong>{row.title}</strong><p>{row.content}</p><p>{row.valid_until?'有效至 '+when(row.valid_until):'有效期未记录'}</p></article>):<p className="command-empty">{state(status)}</p>}</div>}
export function ScreenPondLegacyReadings({rows,status,metrics=[]}:{rows:ScreenLegacyObservation[];status?:string;metrics?:PlatformMetric[]}){const[page,setPage]=useState(0),ordered=[...rows].sort((a,b)=>Date.parse(b.observed_at)-Date.parse(a.observed_at)||a.event_id.localeCompare(b.event_id)),pages=Math.max(1,Math.ceil(rows.length/4)),current=Math.min(page,pages-1);return <section className="screen-legacy-readings" aria-label="历史读数"><header><h2>历史读数</h2><span className="screen-legacy-tag">仅历史追溯</span></header>{status==='NEEDS_REVIEW'&&<p role="status">{state(status)}</p>}{ordered.length?<><div className="command-record-list">{ordered.slice(current*4,current*4+4).map(row=><article key={row.event_id}><strong>{probeReferenceName(row.metric_code,row.source_type)??metrics.find(metric=>metric.code===row.metric_code)?.name??'指标 '+row.metric_code} · {row.value_text}<span className="screen-legacy-unit">{row.unit===null?'单位未记录':row.unit||'未标单位'}</span></strong><p>{when(row.observed_at)}（北京） · {source(row.source_type)}</p><details><summary>查看历史依据</summary><p>入库时间：{when(row.received_at)}</p><p>原始质量标记：{({GOOD:'质量合格',SUSPECT:'质量存疑',BAD:'质量异常',MISSING:'数据缺失'} as Record<string,string>)[row.quality]??'待核实'}</p><p>记录编号：{row.event_id}</p><p>归属清单：{row.manifest_id}</p></details></article>)}</div><nav className="screen-legacy-pager" aria-label="历史读数分页"><button disabled={!current} onClick={()=>setPage(current-1)}>上一页</button><span>{current+1} / {pages}</span><button disabled={current+1>=pages} onClick={()=>setPage(current+1)}>下一页</button></nav></>:<p className="command-empty">{state(status)}</p>}</section>}
