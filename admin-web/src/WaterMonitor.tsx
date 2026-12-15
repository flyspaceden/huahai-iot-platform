import { useEffect, useState } from 'react'
import { adminApi } from './api'
import { uiError } from './uiError'
import { channelIdentity, waterChannels, type ChannelIdentity } from './channelIdentity'
import type { AerationAdvice } from './AerationAdviceCard'
import type { KnowledgeAssessment } from './PathogenKnowledge'
import './screen-tokens.css'
import './disease-workbench.css'

type Metric = ChannelIdentity & {key:string;label:string;unit:string;value:number|null;observed_at:string|null;quality:string;calibration_state:string;status:string;detail:string;rule:WaterRule;point_name?:string;history:{at:string;value:number;quality:string;gap_before:boolean}[]}
type Binding = ChannelIdentity & { gateway_id: string; channel_id: string; metric_code: number; unit: string; config_revision: number; binding_revision: number }
export type WaterRule = { metric_code: number; channel_id: string; minimum: number | null; maximum: number | null; duration_seconds: number; recovery_seconds: number; freshness_seconds: number; max_gap_seconds: number; min_samples: number; hysteresis: number; binding?: Binding }
type Config = { enabled: boolean; unit_name: string; note: string; rules: WaterRule[] }
type Reading = ChannelIdentity & { channel_id: string; metric_code: number; label: string; unit: string; value: number | null; observed_at: string | null; quality: string; calibration_state: string }
type SavedEvent = ChannelIdentity & { id: string; key: string; kind: string; label: string; detail: string; context?: string; status: string; first_seen_at: string; resolved_at?: string }
export type WaterSnapshot = {
  aeration_advice?: AerationAdvice | null; knowledge_assessment?: KnowledgeAssessment; station_id: string; source_type: 'DEVICE'; data_truth: 'FIELD_UNVERIFIED'; purpose: 'COMMISSIONING'
  version: number; state_version: number; config: Config | null; candidates: Binding[]; metrics: Metric[]; readings?: Reading[]; events: SavedEvent[]
  checked_at: string | null; retrieved_at?: string; evaluation_mode: 'HISTORICAL_ONLY' | 'ON_REFRESH'; read_only?: true; current_evaluation_enabled?: false; poll_seconds: number; history_has_more?: boolean
}
type HistoricalWaterSnapshot = WaterSnapshot & {
  readings: Reading[]; checked_at: null; retrieved_at: string; evaluation_mode: 'HISTORICAL_ONLY'
  read_only: true; current_evaluation_enabled: false
}
const names: Record<number, string> = { 41201: '水温', 41206: '溶解氧', 41202: '水体pH', 41204: '水体EC', 41207: '氨氮', 41208: '亚硝酸盐', 41209: '蓝绿藻浓度' }
const time = (at?: string | null) => at && Number.isFinite(Date.parse(at)) ? new Date(at).toLocaleString('zh-CN', { hour12: false, timeZone: 'Asia/Shanghai' }) : '时间未确认'
const quality = (value: string) => value === 'GOOD' ? '采样质量有效' : value === 'SUSPECT' ? '采样质量待核验' : value === 'MISSING' ? '暂无有效读数' : value === 'BAD' ? '采样质量异常' : '采样质量待核对'
const originalStatus = (status: string) => status === 'OPEN' ? '原未恢复' : status === 'RESOLVED' ? '原已恢复' : status === 'CLOSED_CONFIG_CHANGE' ? '原配置变更结束' : '原状态待核对'

export function verifyWaterSnapshot(value: WaterSnapshot, stationId: string): HistoricalWaterSnapshot {
  if (!value || value.station_id !== stationId || value.source_type !== 'DEVICE'
    || value.data_truth !== 'FIELD_UNVERIFIED' || value.purpose !== 'COMMISSIONING'
    || value.evaluation_mode !== 'HISTORICAL_ONLY' || value.read_only !== true
    || value.current_evaluation_enabled !== false || value.checked_at !== null
    || !Number.isInteger(value.version) || !Number.isInteger(value.state_version)
    || !Number.isFinite(Date.parse(value.retrieved_at ?? '')) || !Array.isArray(value.candidates)
    || !Array.isArray(value.metrics) || value.metrics.length !== 0 || !Array.isArray(value.readings)
    || !Array.isArray(value.events) || value.readings.some(row => !row || !Number.isInteger(row.metric_code) || !names[row.metric_code]
      || typeof row.channel_id !== 'string' || typeof row.label !== 'string' || typeof row.unit !== 'string'
      || typeof row.quality !== 'string' || typeof row.calibration_state !== 'string'
      || (row.value !== null && (typeof row.value !== 'number' || !Number.isFinite(row.value)))
      || (row.observed_at !== null && !Number.isFinite(Date.parse(row.observed_at))))) {
    throw new Error('水体观测与历史的来源、范围或格式无效')
  }
  if (value.knowledge_assessment) throw new Error('旧联调历史不提供当前病害判断')
  return value as HistoricalWaterSnapshot
}

export function useWaterMonitor(stationId?: string, enabled = true, surface: 'backend' | 'screen' = 'backend') {
  const [snapshot, setSnapshot] = useState<HistoricalWaterSnapshot | null>(null), [error, setError] = useState(''), [reload, setReload] = useState(0)
  useEffect(() => {
    let active = true, loading = false
    setSnapshot(null); setError('')
    if (!enabled || !stationId || adminApi.mode !== 'api') return
    const read = async () => {
      if (loading || document.hidden) return
      loading = true
      try {
        const next = verifyWaterSnapshot(await adminApi.read<WaterSnapshot>((surface === 'screen' ? '/screen-overview/water-monitor' : '/water-monitor') + '?station_id=' + encodeURIComponent(stationId)), stationId)
        if (active) { setSnapshot(next); setError('') }
      } catch (reason) { if (active) setError(uiError(reason, '水体观测与历史读取失败')) }
      finally { loading = false }
    }
    void read()
    const timer = setInterval(() => void read(), 15000)
    return () => { active = false; clearInterval(timer) }
  }, [stationId, enabled, surface, reload])
  return { snapshot, error, refresh: () => setReload(value => value + 1) }
}

export default function WaterMonitorWorkbench({ snapshot, error, refresh, embedded = false }: { embedded?: boolean; stationId: string; snapshot: WaterSnapshot | null; error: string; refresh: () => void; roles?: string[] }) {
  const readings = error ? [] : snapshot?.readings ?? []
  const events = error ? [] : snapshot?.events ?? []
  const rows = waterChannels(snapshot)
  return <div className="disease-workbench water-monitor"><div className="app-shell">
    <header className="masthead"><div className="identity"><div className="brand-mark">华</div><div><strong>华海农科</strong><small>水体观测与历史</small></div></div><span className="simulation-label">只读</span></header>
    <div className="body-layout"><aside className="control-shelf">
      <p className="shelf-title">旧联调评价已停用</p><p className="helper-copy">当前预警请在预警设置中查看。</p>
      <button className="outline-button" onClick={refresh}>刷新观测与历史</button>
      <details><summary>历史配置</summary>{snapshot?.config ? <><p>{snapshot.config.unit_name}</p><p>{snapshot.config.note}</p><div className="rule-list">{snapshot.config.rules.map(rule => <article key={rule.channel_id}><strong>{names[rule.metric_code] ?? '指标待核对'}</strong><p>{channelIdentity(rule.binding ?? { channel_id: rule.channel_id }, rows)}</p><p>{rule.minimum ?? '未设下限'} ～ {rule.maximum ?? '未设上限'}</p></article>)}</div></> : <p>没有保存的旧联调配置。</p>}</details>
    </aside><main className="workbench-main">
      <section className="overview-strip"><div>{embedded ? <h2>探头读数与历史</h2> : <h1>水体观测与历史</h1>}<p className="subcopy">原关联探头的最近读数 · 不作当前预警判断</p></div><div className="overview-state insufficient"><strong>{error ? '读取失败' : !snapshot ? '正在读取' : '历史只读'}</strong><span>读取 {time(snapshot?.retrieved_at)}</span></div></section>
      {error && <p className="error-banner" role="alert">{error}</p>}
      <section className="signal-section"><div className="section-heading"><h2>探头最近读数</h2><span>{readings.length} 路</span></div>
        <div className="metric-grid aquaculture">{readings.map(row => <article key={row.channel_id} className="metric real-status-unconfigured"><small>{row.label}</small><strong>{row.value ?? '—'}</strong><span className="unit">{row.unit === '—' ? '' : row.unit}</span><small>采样 {time(row.observed_at)}</small><small>{channelIdentity(row, rows)}</small><small>{row.value === null ? '暂无有效读数' : quality(row.quality)}</small><small>标定 {row.calibration_state === 'VERIFIED' ? '已核验' : '待核验'}</small></article>)}</div>
        {!readings.length && !error && snapshot && <p className="empty-copy">暂无原关联探头的可用观测。</p>}
      </section>
    </main><aside className="incident-rail"><header className="rail-heading"><h2>旧联调事件</h2><span>{events.length} 条保存记录</span></header>
      <div className="event-list">{[...events].reverse().map(event => <article key={event.id} className="event resolved"><header><strong>{event.label}</strong><small>{originalStatus(event.status)}</small></header><small>{channelIdentity(event, rows)}</small><p>{event.detail}</p>{event.context && <p>{event.context}</p>}<time>原开始 {time(event.first_seen_at)}</time>{event.resolved_at && <p>原结束 {time(event.resolved_at)}</p>}</article>)}</div>
      {!events.length && !error && snapshot && <p className="empty-copy">没有保存的旧联调事件。</p>}
      {snapshot?.history_has_more && <p className="helper-copy">这里只显示最近保存的历史，完整记录请按塘查询。</p>}
    </aside></div><footer className="site-footer"><span>探头事实与历史原状态分别展示</span><span>历史事件不代表当前塘口风险</span></footer>
  </div></div>
}

export function WaterMonitorAdmin({ stationId, roles }: { stationId: string; roles: string[] }) {
  const { snapshot, error, refresh } = useWaterMonitor(stationId)
  return <section className="water-monitor-admin screens-shell" data-appearance="light"><div className="platform-command appearance-light"><WaterMonitorWorkbench embedded stationId={stationId} snapshot={snapshot} error={error} refresh={refresh} roles={roles} /></div></section>
}

function RealChart({metric,channels}:{metric?:Metric;channels?:ChannelIdentity[]}){
  const rows=metric?.history??[],values=rows.map(r=>r.value),low=Math.min(0,...values),high=Math.max(1,...values,metric?.rule.maximum??0,metric?.rule.minimum??0)*1.1
  const width=680,height=180,left=45,right=15,top=15,bottom=30
  const start=rows.length?Date.parse(rows[0].at):0,end=rows.length?Date.parse(rows[rows.length-1].at):1
  const x=(at:string)=>left+(Date.parse(at)-start)/Math.max(1,end-start)*(width-left-right)
  const y=(v:number)=>top+(high-v)/(high-low)*(height-top-bottom)
  const segments:string[]=[];let points:string[]=[]
  for(const r of rows){if(r.gap_before&&points.length){segments.push(points.join(' '));points=[]}points.push(x(r.at)+','+y(r.value))}if(points.length)segments.push(points.join(' '))
  return <section className="trace-section"><div className="section-heading"><div><h2>真实采样曲线 · {metric?.label??'待选择'}</h2>{metric&&<p className="section-caption">{channelIdentity(metric,channels)}</p>}<p className="section-caption">实际采样时间 · 待标定原始读数 · 中断不补值</p></div><span>{rows.length} 个独立样本</span></div><div className="chart-wrap">{rows.length?<svg role="img" aria-label="真实水体采样曲线" viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none"><line x1={left} x2={width-right} y1={y(low)} y2={y(low)} stroke="var(--line)"/><text x="0" y={top+10}>{high.toFixed(1)}</text><text x="0" y={y(low)}>{low.toFixed(1)}</text>{[metric?.rule.minimum,metric?.rule.maximum].filter((v):v is number=>typeof v==='number').map((v,i)=><g key={i}><line x1={left} x2={width-right} y1={y(v)} y2={y(v)} stroke="var(--amber)" strokeDasharray="5 5"/><text x={width-right} y={y(v)-4} textAnchor="end">{v}</text></g>)}{segments.map((p,i)=><polyline key={i} points={p} fill="none" stroke="var(--teal)" strokeWidth="2.8"/>)}{rows.length===1&&<circle cx={x(rows[0].at)} cy={y(rows[0].value)} r="3" fill="var(--teal)"/>}<text x={left} y={height-3}>{new Date(start).toLocaleTimeString('zh-CN',{timeZone:'Asia/Shanghai'})}</text><text x={width-right} y={height-3} textAnchor="end">{new Date(end).toLocaleTimeString('zh-CN',{timeZone:'Asia/Shanghai'})}</text></svg>:<p className="empty-copy">从本次联调规则启用后的真实样本开始记录。</p>}</div></section>
}



const statuses: Record<string,string> = {normal:'未触发联调阈值',pending:'越界待确认',breach:'持续越界',recovering:'恢复观察',quality:'数据待核对',stale:'数据过期'}
export { RealChart, statuses as waterStatuses, time as waterTime }
