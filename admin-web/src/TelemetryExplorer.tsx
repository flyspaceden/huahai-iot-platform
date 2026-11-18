import {abbreviateIdentifier} from './identifierText'
import { timeZoneLabel } from './timeZoneLabel'
import {useAdminPond,usePondApi} from './AdminPondContext'
import PondTelemetryExplorer from './PondTelemetryExplorer'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { adminApi } from './api'
import type { ProtocolMetric, Station, TelemetryRecord } from './types'
import './TelemetryExplorer.css'

export interface TelemetryExplorerProps {
  stations: Station[]
  telemetry: TelemetryRecord[]
  metrics: ProtocolMetric[]
  currentStationCode?: string
}
interface HistoryRow {
  telemetry_id?: string
  observation_event_id?: string | null
  station_id: string
  sensor_id: string | null
  gateway_id?: string
  channel_id?: string
  point_name?: string
  gateway_name?: string
  bus_id?: string
  modbus_address?: number
  metric_code: number
  observed_at: string
  original: { value_text: string; source_type: string }
}
const localInput = (date: Date) => {
  const shifted = new Date(date.getTime() - date.getTimezoneOffset() * 60_000)
  return shifted.toISOString().slice(0, 16)
}
const timestamp = (value: string) => Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : value
const sourceLabel = (source: string) => ({ DEVICE: '设备采集', TEST_GENERATOR: '测试生成数据', MANUAL: '人工录入', LAB: '检测机构', AI_DERIVED: 'AI推导', LEGACY_IMPORT: '历史导入', ADMIN_MANAGED: '管理建档' }[source] ?? '来源待核验')
const probeLabel = (point: string | undefined, bus: string | undefined, address: number | undefined, fallback: string) => [point, bus && address !== undefined ? `${bus} / 地址 ${address}` : undefined].filter(Boolean).join(' · ') || fallback
const errorCode = (reason: unknown) => typeof reason === 'object' && reason !== null && 'reasonCode' in reason ? String(reason.reasonCode) : reason instanceof Error ? reason.message : ''
const errorText = (code: string) => ({
  TELEMETRY_RESULT_TOO_LARGE: '数据量超过查询上限，请缩短时间范围或选择一个指标后重试。',
  TELEMETRY_TIME_RANGE_TOO_LARGE: '查询时间范围不能超过31天。',
  TELEMETRY_TIME_RANGE_INVALID: '结束时间必须晚于开始时间。',
  TELEMETRY_QUERY_INVALID: '查询条件无效，请检查基地、指标和时间范围。',
  ROLE_FORBIDDEN: '当前账号没有该基地的数据查看权限。',
  SCOPE_FORBIDDEN: '该基地不在当前账号的授权范围内。',
  TELEMETRY_READ_UNAVAILABLE: '历史数据服务暂不可用，请稍后重试。',
  ADMIN_NETWORK_UNAVAILABLE: '网络连接失败，请检查网络后重试。',
}[code] ?? '历史数据查询失败，请稍后重试；如持续失败，请联系管理员。')

export default function TelemetryExplorer(props:TelemetryExplorerProps){const pond=useAdminPond();if(adminApi.mode==='api')return <PondTelemetryExplorer station={pond?.station as Station|undefined} metrics={props.metrics}/>;return <LegacyTelemetryExplorer {...props}/>}
function LegacyTelemetryExplorer({ stations, telemetry, metrics, currentStationCode }: TelemetryExplorerProps) {
  const pondApi=usePondApi()
  const [mode, setMode] = useState<'latest' | 'history'>('latest')
  const [stationCode, setStationCode] = useState(currentStationCode ?? stations[0]?.code ?? '')
  const [metric, setMetric] = useState('')
  const [channel, setChannel] = useState('')
  const [from, setFrom] = useState(() => localInput(new Date(Date.now() - 6 * 3600_000)))
  const [to, setTo] = useState(() => localInput(new Date()))
  const [rows, setRows] = useState<HistoryRow[]>([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [queried, setQueried] = useState(false)
  const [page, setPage] = useState(0)
  const serial = useRef(0)
  const station = stations.find(item => item.code === stationCode)
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone
  const clearQuery = () => { serial.current += 1; setRows([]); setError(''); setBusy(false); setQueried(false); setPage(0) }
  useEffect(() => {
    if (currentStationCode !== undefined) { setStationCode(currentStationCode); setChannel(''); clearQuery() }
  }, [currentStationCode])
  useEffect(() => {
    if (!stations.some(item => item.code === stationCode)) { setStationCode(stations[0]?.code ?? ''); setChannel(''); clearQuery() }
  }, [stations, stationCode])
  useEffect(() => () => { serial.current += 1 }, [])
  async function query(event: FormEvent) {
    event.preventDefault()
    clearQuery()
    if (!station?.id || adminApi.mode !== 'api') return
    const start = new Date(from), end = new Date(to)
    if (!Number.isFinite(start.getTime()) || !Number.isFinite(end.getTime()) || end <= start) { setError('请选择有效时间，结束时间必须晚于开始时间。'); return }
    if (end.getTime() - start.getTime() > 31 * 86400_000) { setError('查询时间范围不能超过31天。'); return }
    const requestId = serial.current
    const requestedStation = station.id
    const parameters = new URLSearchParams({ station_id: requestedStation, time_from: start.toISOString(), time_to: end.toISOString(), limit: '200' })
    if (metric) parameters.set('metric_code', metric)
    const selectedChannel = channelOptions.find(item => `${item.gatewayId}|${item.channelId}` === channel)
    if (channel && !selectedChannel) { setError('所选通道已变化，请重新选择。'); return }
    if (selectedChannel?.gatewayId && selectedChannel.channelId) {
      parameters.set('gateway_id', selectedChannel.gatewayId); parameters.set('channel_id', selectedChannel.channelId)
    }
    setBusy(true)
    try {
      const data = await pondApi.read<HistoryRow[]>(`/telemetry/series?${parameters}`)
      if (requestId !== serial.current) return
      if (!Array.isArray(data) || data.length > 200 || data.some(row => row.station_id !== requestedStation || !row.original || typeof row.original.value_text !== 'string' || !Number.isFinite(Date.parse(row.observed_at)) || (metric && String(row.metric_code) !== metric) || (selectedChannel && (row.gateway_id !== selectedChannel.gatewayId || row.channel_id !== selectedChannel.channelId)))) throw new Error('ADMIN_RESPONSE_INVALID')
      setRows(data); setQueried(true)
    } catch (reason) {
      const code = errorCode(reason)
      if (/^AUTH_SESSION_/.test(code)) { window.dispatchEvent(new Event('huahai-admin-session-ended')); return }
      if (requestId === serial.current) setError(errorText(code))
    } finally { if (requestId === serial.current) setBusy(false) }
  }
  const channelOptions = telemetry.filter(item => item.stationCode === stationCode && item.gatewayId && item.channelId)
  const latest = telemetry.filter(item => item.stationCode === stationCode && (!metric || String(item.metricCode) === metric || item.metric === metric || item.metric.startsWith(`${metric} ·`)) && (!channel || `${item.gatewayId}|${item.channelId}` === channel))
  const count = mode === 'latest' ? latest.length : rows.length
  const pageCount = Math.max(1, Math.ceil(count / 20))
  const visiblePage = Math.min(page, pageCount - 1)
  return <section className="workspace-block telemetry-explorer" aria-labelledby="telemetry-heading">
    <div className="section-heading"><div><h1 id="telemetry-heading">实时与历史遥测</h1><p>查看基地读数和采样时间。历史视图展示原始读数，不在此修改测量事实。</p></div></div>
    {mode === 'latest' && adminApi.mode === 'api' && <p>页面每30秒自动刷新；采样时间来自设备，刷新不会生成新读数。</p>}
    <div className="telemetry-modes" role="group" aria-label="数据视图">
      <button className={mode === 'latest' ? 'primary' : 'secondary'} aria-pressed={mode === 'latest'} onClick={() => { setMode('latest'); clearQuery() }}>最新数据</button>
      <button className={mode === 'history' ? 'primary' : 'secondary'} aria-pressed={mode === 'history'} onClick={() => { setMode('history'); clearQuery() }}>历史查询</button>
    </div>
    <form onSubmit={query} className="telemetry-filters">
      <label>查询基地<select value={stationCode} onChange={event => { setStationCode(event.target.value); setChannel(''); clearQuery() }}>{stations.map(item => <option key={item.code} value={item.code}>{item.name}</option>)}</select></label>
      <label>查询指标<select value={metric} onChange={event => { setMetric(event.target.value); clearQuery() }}><option value="">全部指标</option>{metrics.map(item => <option key={item.code} value={item.code}>{item.name}（{abbreviateIdentifier(String(item.code??'—'))}）{item.unit}</option>)}</select></label>
      {channelOptions.length > 0 && <label>测点与通道<select value={channel} onChange={event => { setChannel(event.target.value); clearQuery() }}><option value="">全部测点与通道</option>{channelOptions.map(item => <option key={`${item.gatewayId}|${item.channelId}`} value={`${item.gatewayId}|${item.channelId}`}>{probeLabel(item.pointName, item.busId, item.modbusAddress, item.sensorCode)} · {item.metric}</option>)}</select></label>}
      {mode === 'history' && <><label>开始时间<input required type="datetime-local" value={from} onChange={event => { setFrom(event.target.value); clearQuery() }} /></label><label>结束时间<input required type="datetime-local" value={to} onChange={event => { setTo(event.target.value); clearQuery() }} /></label><button type="submit" className="primary" disabled={busy || !station?.id || adminApi.mode !== 'api'}>{busy ? '正在查询…' : '查询历史数据'}</button></>}
    </form>
    <p className="help">时间按当前浏览器时区显示：{timeZoneLabel(zone)}。{mode === 'history' && '查询包含开始时间，不包含结束时间；最长31天，单次展示最多200条。'}</p>
    {mode === 'history' && !station?.id && <p role="status">该基地缺少内部关联信息，暂时无法查询历史，请刷新页面或联系管理员。</p>}
    {mode === 'history' && adminApi.mode !== 'api' && <p role="status">离线演示不连接历史数据库，请在在线管理模式查询。</p>}
    {error && <p role="alert">{error}</p>}
    {mode === 'history' && !queried && !busy && !error && <p role="status">选择基地、指标和时间范围后查询历史数据。</p>}
    {mode === 'history' && queried && rows.length >= 200 && <p role="status">已展示200条，可能还有更多记录；这不是完整历史总数，请缩短时间范围后查询。</p>}
    {(mode === 'latest' || queried) && <><p role="status">{mode === 'latest' ? '当前最新数据' : '本次查询返回'}：{mode === 'latest' ? latest.length : rows.length} 条。</p><div className="table-frame" tabIndex={0} aria-label="读数表格，可横向滚动"><table><thead><tr><th>基地</th><th>测点 / 探头</th><th>指标</th><th>{mode === 'history' ? '原始读数' : '当前读数'}</th><th>采样时间</th><th>数据来源</th></tr></thead><tbody>
      {mode === 'latest' ? latest.slice(visiblePage * 20, (visiblePage + 1) * 20).map((item, index) => <tr key={`${item.id}-${index}`}><td>{station?.name}</td><td>{probeLabel(item.pointName, item.busId, item.modbusAddress, item.sensorCode)}</td><td>{item.metric}</td><td>{item.value}</td><td>{timestamp(item.observedAt)}</td><td>{sourceLabel(item.source)}</td></tr>) : rows.slice(visiblePage * 20, (visiblePage + 1) * 20).map((item, index) => { const definition = metrics.find(entry => entry.code === String(item.metric_code)); return <tr key={`${item.telemetry_id ?? item.observation_event_id ?? ''}-${index}`}><td>{station?.name}</td><td>{probeLabel(item.point_name, item.bus_id, item.modbus_address, item.sensor_id ?? '未命名测点')}</td><td>{definition?.name ?? `指标 ${item.metric_code}`}</td><td>{item.original.value_text} {definition?.unit ?? ''}</td><td>{timestamp(item.observed_at)}</td><td>{sourceLabel(item.original.source_type)}</td></tr> })}
    </tbody></table></div>{count === 0 && <p>当前条件下暂无读数；这不代表设备已在线。</p>}{pageCount > 1 && <nav className="telemetry-modes" aria-label="已加载读数分页"><button type="button" className="secondary" disabled={visiblePage === 0} onClick={() => setPage(visiblePage - 1)}>上一页</button><span>已加载结果 第{visiblePage + 1}/{pageCount}页，每页20条</span><button type="button" className="secondary" disabled={visiblePage === pageCount - 1} onClick={() => setPage(visiblePage + 1)}>下一页</button></nav>}</>}
  </section>
}
