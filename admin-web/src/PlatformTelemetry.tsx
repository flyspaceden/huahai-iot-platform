import { useEffect, useState } from 'react'
import { adminApi } from './api'
import { ReadQueue } from './api/readQueue'
// Leave capacity for the snapshot poll under the server's two-query base limit.
const trendQueue = new ReadQueue(1)

export type PlatformMetric = { code: number; name: string; unit: string }
export type PlatformChannel = { gateway_id: string; channel_id: string; point_name?: string | null; name?: string; metric_code?: number; unit?: string }
type Row = Record<string, unknown>
type Entry = { key: string; row: Row; name: string; point: string; unit: string }
type Series = { key: string; label: string; unit: string; rows: Row[]; error: boolean }
const time = (value: number) => Number.isFinite(value) ? new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', hour12: false }).format(value) : '时间待核验'
const sampledAt = (value: unknown) => { const timestamp = Date.parse(String(value)); return Number.isFinite(timestamp) ? new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }).format(timestamp) : '时间待核验' }
const quality = (row: Row) => row.invalidated ? '观测已作废' : ({ GOOD: '质量标记良好', SUSPECT: '质量存疑', BAD: '质量异常', MISSING: '观测缺失' } as Record<string, string>)[String(row.quality ?? row.quality_status)] ?? '质量待核验'

function History({ slug, revision, entries, enabled }: { slug: string; revision: string; entries: Entry[]; enabled: boolean }) {
  const [series, setSeries] = useState<Series[]>([])
  const [busy, setBusy] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const [range, setRange] = useState<[number, number]>([0, 1])
  const [hover, setHover] = useState<{ key: string; t: number; value: number; x: number; y: number } | null>(null)
  const candidates = entries.filter(entry => entry.row.gateway_id && entry.row.channel_id)
  const signature = candidates.map(entry => entry.key).join('|')
  useEffect(() => { if (!enabled || !signature) return; const timer = setInterval(() => { if (document.visibilityState !== 'hidden') setRefresh(value => value + 1) }, 60000); return () => clearInterval(timer) }, [enabled, signature])
  useEffect(() => {
    let active = true
    setSeries([]); setHover(null); setBusy(false)
    if (!enabled || !signature) return () => { active = false }
    const end = Date.now(), start = end - 6 * 3600000
    setRange([start, end]); setBusy(true)
    void Promise.all(candidates.map(entry => trendQueue.run(async () => {
      if (!active) return { key: entry.key, label: entry.name, unit: entry.unit, rows: [], error: true }
      const query = new URLSearchParams({ time_from: new Date(start).toISOString(), time_to: new Date(end).toISOString(), gateway_id: String(entry.row.gateway_id), channel_id: String(entry.row.channel_id), buckets: '48' })
      try {
        const response = await adminApi.read<{ revision_id: string; items: Row[] }>('/screens/' + encodeURIComponent(slug) + '/series?' + query)
        if (response.revision_id !== revision) throw new Error('revision changed')
        return { key: entry.key, label: [entry.point, entry.name].filter(Boolean).join(' · '), unit: entry.unit, rows: response.items, error: false }
      } catch { return { key: entry.key, label: [entry.point, entry.name].filter(Boolean).join(' · '), unit: entry.unit, rows: [], error: true } }
    }))).then(result => { if (active) setSeries(result) }).finally(() => { if (active) setBusy(false) })
    return () => { active = false }
  }, [slug, revision, signature, enabled, refresh])
  const plots = series.map(item => {
    const points = item.rows.map(row => ({ t: (Number(row.time_from_ms) + Number(row.time_to_ms)) / 2, value: row.value == null || row.value === '' || row.invalidated === true || ['BAD', 'MISSING'].includes(String(row.quality)) ? NaN : Number(row.value) })).filter(point => Number.isFinite(point.t)).sort((a, b) => a.t - b.t)
    const numeric = points.filter(point => Number.isFinite(point.value))
    const lo = Math.min(...numeric.map(point => point.value)), hi = Math.max(...numeric.map(point => point.value))
    const pad = Math.max((hi - lo) * .1, Math.abs(hi) * .0001, .01)
    const paths: string[][] = []
    const positioned = points.map(point => ({ ...point, x: 35 + (point.t - range[0]) / (range[1] - range[0]) * 650, y: 132 - (point.value - lo + pad) / (hi - lo + 2 * pad) * 105 }))
    for (const point of positioned) { if (!Number.isFinite(point.value)) { paths.push([]); continue }; if (!paths.length) paths.push([]); paths[paths.length - 1].push(point.x + ',' + point.y) }
    return { ...item, numeric, positioned, paths }
  })
  const hasData = plots.some(item => item.numeric.length)
  const currentHover = plots.find(item => item.key === hover?.key)
  return <div className="command-history">
    <div className="command-history-heading"><strong>近 6 小时趋势</strong><span>48 桶均值 · 各通道独立量程</span><button type="button" disabled={busy || !enabled || !signature} onClick={() => setRefresh(value => value + 1)}>刷新趋势</button></div>
    {hasData ? <div className="command-chart-wrap" onMouseLeave={() => setHover(null)}>
      <svg viewBox="0 0 720 165" role="img" aria-label="当前基地六小时物理通道趋势">
        {[27, 79, 132].map(y => <line key={y} x1="35" x2="685" y1={y} y2={y} className="command-chart-grid" />)}
        {plots.map((item, index) => <g key={item.key} className={'command-series series-' + index}>{item.paths.filter(path => path.length > 1).map((path, i) => <polyline key={i} points={path.join(' ')} />)}{item.positioned.filter(point => Number.isFinite(point.value)).map((point, i) => <circle key={i} cx={point.x} cy={point.y} r="3" tabIndex={0} aria-label={item.label + ' ' + time(point.t) + ' ' + point.value.toFixed(2) + ' ' + item.unit} onMouseEnter={() => setHover({ key: item.key, ...point })} onFocus={() => setHover({ key: item.key, ...point })} onBlur={() => setHover(null)} />)}</g>)}
        {hover && <g className="command-crosshair"><line x1={hover.x} x2={hover.x} y1="22" y2="136"/><line x1="35" x2="685" y1={hover.y} y2={hover.y}/></g>}
        <text x="35" y="157">{time(range[0])}</text><text x="655" y="157">{time(range[1])}</text>
      </svg>
      {hover && currentHover && <div className="command-chart-tooltip"><strong>{currentHover.label}</strong><span>{time(hover.t)}（北京） · {hover.value.toFixed(2)} {currentHover.unit}</span></div>}
    </div> : <p className="command-chart-empty">{busy ? '正在读取本站历史…' : !enabled ? '当前基地未启用历史趋势' : !signature ? '当前没有可查询的物理通道' : series.some(item => item.error) ? '历史暂不可用，请重试' : '时间窗内暂无可绘制观测'}</p>}
    <div className="command-chart-legend">{plots.map((item, index) => <span key={item.key} className={'series-' + index}>{item.label}（{item.unit || '无单位'}）{item.numeric.length ? ` · ${Math.min(...item.numeric.map(point => point.value)).toFixed(2)}–${Math.max(...item.numeric.map(point => point.value)).toFixed(2)}` : ''}{item.error ? ' · 读取失败' : ''}</span>)}</div>
  </div>
}

export default function PlatformTelemetry({ slug, revision, observations, metrics, channels, trendEnabled, message }: { slug?: string; revision?: string; observations: Row[]; metrics: PlatformMetric[]; channels: PlatformChannel[]; trendEnabled: boolean; message?: string }) {
  const [page, setPage] = useState(0)
  useEffect(() => { setPage(0) }, [slug, revision])
  const entries = observations.map(row => {
    const channel = channels.find(channel => channel.gateway_id === row.gateway_id && channel.channel_id === row.channel_id)
    const metric = metrics.find(metric => metric.code === Number(row.metric_code))
    return { row, key: row.channel_id ? String(row.gateway_id) + ':' + row.channel_id : String(row.sensor_id) + ':' + row.metric_code, name: channel?.name ?? metric?.name ?? String(row.metric_name ?? row.metric_code ?? '未命名指标'), point: String(row.point_name ?? channel?.point_name ?? ''), unit: String(row.unit ?? channel?.unit ?? metric?.unit ?? '') }
  }).sort((a, b) => (Date.parse(String(b.row.observed_at)) || 0) - (Date.parse(String(a.row.observed_at)) || 0))
  const pages = Math.max(1, Math.ceil(entries.length / 3)), currentPage = Math.min(page, pages - 1)
  const shown = entries.slice(currentPage * 3, currentPage * 3 + 3)
  return <>
    {entries.length > 3 && <nav className="command-metric-pager" aria-label="关键指标分页"><span>第 {currentPage + 1} / {pages} 组</span><button disabled={currentPage === 0} onClick={() => setPage(currentPage - 1)}>上一组</button><button disabled={currentPage + 1 === pages} onClick={() => setPage(currentPage + 1)}>下一组</button></nav>}
    {shown.length ? <div className="command-metrics">{shown.map((entry, index) => <article key={entry.key} className={'series-' + index}><small>{entry.point || '本站测点'}</small><h3>{entry.name}</h3><strong>{String(entry.row.value ?? entry.row.value_text ?? '—')} <small>{entry.unit}</small></strong><p>{quality(entry.row)} · {entry.row.source_type === 'TEST_GENERATOR' ? '测试生成' : entry.row.source_type === 'DEVICE' ? '现场设备' : '来源待核验'}</p><span>采样 {sampledAt(entry.row.observed_at)}（北京）</span></article>)}</div> : <p className="command-empty">{message ?? '当前基地暂无可展示观测'}</p>}
    {slug && revision && <History slug={slug} revision={revision} entries={shown} enabled={trendEnabled}/>}
  </>
}
