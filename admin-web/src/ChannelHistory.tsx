import { probeReferenceName } from './probeReference'
import { baseSampleTime, sampleInstant } from './baseSampleTime'
import { usePondApi } from './AdminPondContext'
import { useEffect, useState } from 'react'
import { AssetDialog } from './AssetWorkspace'
import type { ProtocolMetric } from './types'
import { Button } from './design'

type RecordRow = { event_id: string; channel_id: string; metric_code: number; point_id: string; value: number; unit: string; observed_at_ms: number; config_revision: number; binding_revision: number; quality: string; source_type: string }
const qualityText:Record<string,string>={GOOD:'正常',SUSPECT:'待核实',BAD:'异常',UNVERIFIED:'未核验'}
const sourceText:Record<string,string>={DEVICE:'设备采集',TEST_GENERATOR:'联调模拟',IMPORT:'导入资料',MANUAL:'人工记录',LAB:'机构检测'}
const localInput = (time: number) => new Date(time - new Date(time).getTimezoneOffset() * 60000).toISOString().slice(0, 16)

export default function ChannelHistory({ gatewayId, channelId, metrics, pointName, onClose, timeZone }: { timeZone?: string | null; gatewayId: string; channelId?: string; metrics: ProtocolMetric[]; pointName: (id: string) => string; onClose: () => void }) {
  const pondApi=usePondApi()
  const [start, setStart] = useState(() => localInput(Date.now() - 6 * 3600000))
  const [end, setEnd] = useState(() => localInput(Date.now() + 60000))
  const [selected, setSelected] = useState(channelId ?? '')
  const [query, setQuery] = useState(() => ({ start, end, channel: channelId ?? '', revision: 0 }))
  const [rows, setRows] = useState<RecordRow[]>([])
  const [known, setKnown] = useState<Record<string, RecordRow>>({})
  const [busy, setBusy] = useState(true)
  const [error, setError] = useState('')
  useEffect(() => {
    let active = true
    const since = new Date(query.start).getTime(); const until = new Date(query.end).getTime()
    if (!Number.isFinite(since) || !Number.isFinite(until) || since > until) { setError('请填写有效的开始和结束时间。'); setBusy(false); return }
    setBusy(true); setError('')
    const parameters = new URLSearchParams({ since_ms: String(since), until_ms: String(until), limit: '1000' })
    if (query.channel) parameters.set('channel_id', query.channel)
    pondApi.read<RecordRow[]>(`/gateways/${encodeURIComponent(gatewayId)}/channel-telemetry?${parameters}`)
      .then(value => { if (active) { setRows(value); setKnown(current => ({ ...current, ...Object.fromEntries(value.map(row => [row.channel_id, row])) })) } })
      .catch(() => { if (active) {setRows([]);setError('历史查询暂不可用；没有用模拟数据补齐。')} })
      .finally(() => { if (active) setBusy(false) })
    return () => { active = false }
  }, [gatewayId, query])
  const metricName = (code: number, source: string) => probeReferenceName(code, source) ?? metrics.find(metric => Number(metric.code) === code)?.name ?? `指标 ${code}`
  return <AssetDialog title="通道原始历史" onClose={onClose}>
    <p className="boundary-note">按浏览器本地时区查询；配置改变不会重新解释旧数值。最多显示区间内最新1000条，达到上限请缩小区间或选择单通道。</p>
    <fieldset className="collection-fields" disabled={busy}><label>历史开始时间<input type="datetime-local" value={start} onChange={e => setStart(e.target.value)} /></label><label>历史结束时间<input type="datetime-local" value={end} onChange={e => setEnd(e.target.value)} /></label>
      <label>历史通道<select value={selected} onChange={e => setSelected(e.target.value)}><option value="">全部通道（含已停用）</option>{channelId && !known[channelId] && <option value={channelId}>当前选中通道</option>}{Object.values(known).map(row => <option key={row.channel_id} value={row.channel_id}>{pointName(row.point_id)} · {metricName(row.metric_code, row.source_type)} · {row.channel_id.slice(-6)}</option>)}</select></label>
      <Button onClick={() => setQuery({ start, end, channel: selected, revision: query.revision + 1 })}>查询历史</Button>
    </fieldset>
    {busy && <p role="status">正在读取历史…</p>}{error && <p role="alert" className="form-error">{error}</p>}
    {!busy && !error && <p>本次显示 {rows.length} 条{rows.length === 1000 ? '，已达到展示上限' : ''}。</p>}
    {!busy && !error && <div className="table-frame"><table><thead><tr><th>采样时间</th><th>采样测点 / 指标</th><th>原始工程值</th><th>配置 / 绑定版本</th><th>来源 / 质量</th></tr></thead><tbody>{rows.map(row => <tr key={row.event_id}><td><time dateTime={sampleInstant(row.observed_at_ms)} title={sampleInstant(row.observed_at_ms)}>{baseSampleTime(row.observed_at_ms, timeZone)}</time></td><td>{pointName(row.point_id)} · {metricName(row.metric_code, row.source_type)}</td><td>{row.value} {row.unit}</td><td>版本{row.config_revision} / 版本{row.binding_revision}</td><td><span title={'原始来源标记：'+row.source_type}>{sourceText[row.source_type]??'来源待核对'}</span> · <span title={'原始质量标记：'+row.quality}>{qualityText[row.quality]??'状态待核对'}</span></td></tr>)}</tbody></table></div>}
  </AssetDialog>
}
