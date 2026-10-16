import { useEffect, useRef, useState } from 'react'
import { adminApi } from './api'
import { historyValue, type Pond, type PondHistory as History, type PondSample } from './ponds'

function Plot({samples,metric,title,unit}:{samples:PondSample[];metric:'area'|'chlorophyll'|'turbidity';title:string;unit:string}) {
  const rows=[...samples].sort((a,b)=>Date.parse(a.observed_at)-Date.parse(b.observed_at))
  const values=rows.map(p=>historyValue(p,metric)),good=values.filter((v):v is number=>v!==null)
  const low=Math.min(...good),high=Math.max(...good),pad=Math.max((high-low)*.1,.001)
  const first=Date.parse(rows[0]?.observed_at??''),last=Date.parse(rows.at(-1)?.observed_at??'')
  const x=(p:PondSample)=>48+(Date.parse(p.observed_at)-first)/Math.max(1,last-first)*230
  const y=(v:number)=>110-(v-low+pad)/Math.max(.001,high-low+pad*2)*88
  const segments:string[][]=[]
  rows.forEach((p,i)=>{const v=values[i];if(v===null){segments.push([]);return}if(!segments.length)segments.push([]);segments.at(-1)!.push(`${x(p)},${y(v)}`)})
  return <figure className="rs-history-plot"><figcaption>{title} <small>{unit}</small></figcaption>{good.length ? <svg viewBox="0 0 300 144" role="img" aria-label={`${title}历史趋势，缺测断线`}>
    <path d="M48 16 V112 H280" fill="none" stroke="currentColor" opacity=".35"/>
    {[high,low].map((v,i)=><text key={i} x="2" y={i?112:24} fill="currentColor" fontSize="10">{v.toFixed(metric==='chlorophyll'?3:2)}</text>)}
    {segments.filter(s=>s.length>1).map((s,i)=><polyline key={i} points={s.join(' ')} fill="none" stroke="var(--rs-cyan)" strokeWidth="1.5"/>)}
    {rows.map((p,i)=>values[i]!==null&&<circle key={p.dataset_id} cx={x(p)} cy={y(values[i]!)} r="3" tabIndex={0} fill={metric!=='area'&&p.water_quality?.[metric].status==='LOW_CONFIDENCE'?'var(--rs-amber)':'var(--rs-cyan)'} aria-label={`${p.observed_at.slice(0,10)} ${values[i]!.toFixed(3)} ${unit}`}><title>{p.observed_at.slice(0,10)} · {values[i]!.toFixed(3)} {unit}{metric!=='area'&&p.water_quality?.[metric].status==='LOW_CONFIDENCE'?' · 低可信初筛':''}</title></circle>)}
    <text x="48" y="135" fontSize="9" fill="currentColor">{rows[0].observed_at.slice(0,10)}</text><text x="220" y="135" fontSize="9" fill="currentColor">{rows.at(-1)!.observed_at.slice(0,10)}</text>
  </svg>:<p>数据不足，尚无该项可绘制观测。</p>}</figure>
}

export default function PondHistory({datasetId,stationId,pond}:{datasetId:string;stationId:string;pond:Pond}) {
  const [state,setState]=useState<History|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(false)
  const epoch=useRef(0)
  const load=async(cursor:string|null=null)=>{
    const generation=epoch.current
    setBusy(true);setError('')
    try{
      const next=await adminApi.read<History>(`/remote-sensing/${encodeURIComponent(datasetId)}/pond-history/${pond.pond_id}?limit=24${cursor?'&cursor='+encodeURIComponent(cursor):''}`)
      if(next.dataset_id!==datasetId||next.pond_id!==pond.pond_id||next.station_id!==stationId||!Array.isArray(next.items)||next.items.some(p=>!Number.isFinite(Date.parse(p.observed_at))))throw new Error('历史数据身份不匹配')
      if(generation===epoch.current)setState(old=>cursor&&old?{...next,items:[...old.items,...next.items],risk_notes:old.risk_notes}:next)
    }catch{if(generation===epoch.current)setError('历史读取失败，未将缺测显示为正常。')}
    finally{if(generation===epoch.current)setBusy(false)}
  }
  useEffect(()=>{epoch.current++;setState(null);setError('');void load();return()=>{epoch.current++}},[datasetId,stationId,pond.pond_id])
  const current=state?.dataset_id===datasetId&&state.pond_id===pond.pond_id&&state.station_id===stationId?state:null
  return <section className="rs-pond-history" aria-label="塘口历史观测"><h3>历史观测与变化</h3><p>按影像日期留存 · 低可信点为琥珀色 · 缺测留空断线</p>
    {error&&<p role="alert">{error}<button disabled={busy} onClick={()=>void load()}>重试历史查询</button></p>}
    {busy&&!current&&<p role="status">正在读取历史观测…</p>}
    {current&&<><div className="rs-risk-notes"><strong>遥感疑似风险提示</strong>{current.risk_notes.map(n=><p key={n}>{n}</p>)}</div><Plot samples={current.items} metric="area" title="可见水面" unit="亩"/><Plot samples={current.items} metric="chlorophyll" title="叶绿素相关指数" unit="NDCI，无量纲"/><Plot samples={current.items} metric="turbidity" title="浊度相关反射率" unit="%，非NTU"/>
      <details><summary>观测明细（{current.items.length}期）</summary><div className="rs-history-table"><table><thead><tr><th>影像日期</th><th>状态</th><th>水面/亩</th><th>NDCI</th><th>反射率/%</th></tr></thead><tbody>{current.items.map(row=><tr key={row.dataset_id}><td>{row.observed_at.slice(0,10)}</td><td>{row.status==='WATER_OBSERVED'?'有水':'本期未有效观测'}</td>{(['area','chlorophyll','turbidity'] as const).map(m=><td key={m}>{historyValue(row,m)?.toFixed(m==='chlorophyll'?3:2)??'—'}{m!=='area'&&row.water_quality?.[m].status==='LOW_CONFIDENCE'?'（低可信）':''}</td>)}</tr>)}</tbody></table></div></details>
      {current.next_cursor!==null&&<button disabled={busy} onClick={()=>void load(current.next_cursor!)}>{busy?'正在读取…':'读取更早观测'}</button>}
      {!current.items.length&&<p>该塘口尚无历史观测。人工补画不补造过去的数据。</p>}
    </>}
  </section>
}
