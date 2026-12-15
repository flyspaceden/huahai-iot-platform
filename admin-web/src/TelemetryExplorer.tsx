import { probeReferenceName } from './probeReference'
import { busCountFrom, busName } from './busName'
import {abbreviateIdentifier} from './identifierText'
import { timeZoneLabel } from './timeZoneLabel'
import {useAdminPond,usePondApi} from './AdminPondContext'
import PondTelemetryExplorer from './PondTelemetryExplorer'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { adminApi } from './api'
import type { ProtocolMetric, Station, TelemetryRecord } from './types'
import { Button, PageHeader, Select, Table, TextField } from './design'
import './governance.css'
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
const probeLabel = (point: string | undefined, bus: string | undefined, seen: unknown[], address: number | undefined, fallback: string) => [point, bus && address !== undefined ? `${busName(bus, busCountFrom(bus, seen))} / 地址 ${address}` : undefined].filter(Boolean).join(' · ') || fallback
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
  const busesOf = (gatewayId?: string) => [...telemetry.filter(item => item.gatewayId === gatewayId).map(item => item.busId), ...rows.filter(row => row.gateway_id === gatewayId).map(row => row.bus_id)]
  const channelOptions = telemetry.filter(item => item.stationCode === stationCode && item.gatewayId && item.channelId)
  const latest = telemetry.filter(item => item.stationCode === stationCode && (!metric || String(item.metricCode) === metric || item.metric === metric || item.metric.startsWith(`${metric} ·`)) && (!channel || `${item.gatewayId}|${item.channelId}` === channel))
  const count = mode === 'latest' ? latest.length : rows.length
  const pageCount = Math.max(1, Math.ceil(count / 20))
  const visiblePage = Math.min(page, pageCount - 1)
  const pageStart = visiblePage * 20
  const tableRows = mode === 'latest'
    ? latest.slice(pageStart, pageStart + 20).map((item, index) => ({ key: `${item.id}-${index}`, probe: probeLabel(item.pointName, item.busId, busesOf(item.gatewayId), item.modbusAddress, item.sensorCode), metric: probeReferenceName(item.metricCode, item.source) ?? item.metric, value: String(item.value), observedAt: item.observedAt, source: item.source }))
    : rows.slice(pageStart, pageStart + 20).map((item, index) => { const definition = metrics.find(entry => entry.code === String(item.metric_code)); return { key: `${item.telemetry_id ?? item.observation_event_id ?? ''}-${index}`, probe: probeLabel(item.point_name, item.bus_id, busesOf(item.gateway_id), item.modbus_address, item.sensor_id ?? '未命名测点'), metric: probeReferenceName(item.metric_code, item.original.source_type) ?? definition?.name ?? `指标 ${item.metric_code}`, value: `${item.original.value_text} ${definition?.unit ?? ''}`, observedAt: item.observed_at, source: item.original.source_type } })
  return <section className="workspace-block telemetry-explorer" aria-label="实时与历史遥测">
    <PageHeader title="实时与历史遥测" description="查看基地读数和采样时间。历史视图展示原始读数，不在此修改测量事实。" />
    {mode === 'latest' && adminApi.mode === 'api' && <p className="gov-note">页面每30秒自动刷新；采样时间来自设备，刷新不会生成新读数。</p>}
    <div className="telemetry-modes" role="group" aria-label="数据视图">
      <Button variant={mode === 'latest' ? 'primary' : 'secondary'} aria-pressed={mode === 'latest'} onClick={() => { setMode('latest'); clearQuery() }}>最新数据</Button>
      <Button variant={mode === 'history' ? 'primary' : 'secondary'} aria-pressed={mode === 'history'} onClick={() => { setMode('history'); clearQuery() }}>历史查询</Button>
    </div>
    <form onSubmit={query} className="telemetry-filters">
      <Select label="查询基地" value={stationCode} options={stations.map(item => ({ value: item.code, label: item.name }))} onChange={event => { setStationCode(event.target.value); setChannel(''); clearQuery() }} />
      <Select label="查询指标" value={metric} placeholder="全部指标" options={metrics.map(item => ({ value: item.code, label: `${item.name}（${abbreviateIdentifier(String(item.code ?? '—'))}）${item.unit}` }))} onChange={event => { setMetric(event.target.value); clearQuery() }} />
      {channelOptions.length > 0 && <Select label="测点与通道" value={channel} placeholder="全部测点与通道" options={channelOptions.map(item => ({ value: `${item.gatewayId}|${item.channelId}`, label: `${probeLabel(item.pointName, item.busId, busesOf(item.gatewayId), item.modbusAddress, item.sensorCode)} · ${item.metric}` }))} onChange={event => { setChannel(event.target.value); clearQuery() }} />}
      {mode === 'history' && <><TextField label="开始时间" required type="datetime-local" value={from} onChange={event => { setFrom(event.target.value); clearQuery() }} /><TextField label="结束时间" required type="datetime-local" value={to} onChange={event => { setTo(event.target.value); clearQuery() }} /><div className="telemetry-submit"><Button type="submit" variant="primary" disabled={busy || !station?.id || adminApi.mode !== 'api'}>{busy ? '正在查询…' : '查询历史数据'}</Button></div></>}
    </form>
    <p className="help">时间按当前浏览器时区显示：{timeZoneLabel(zone)}。{mode === 'history' && '查询包含开始时间，不包含结束时间；最长31天，单次展示最多200条。'}</p>
    {mode === 'history' && !station?.id && <p role="status">该基地缺少内部关联信息，暂时无法查询历史，请刷新页面或联系管理员。</p>}
    {mode === 'history' && adminApi.mode !== 'api' && <p role="status">离线演示不连接历史数据库，请在在线管理模式查询。</p>}
    {error && <p role="alert">{error}</p>}
    {mode === 'history' && !queried && !busy && !error && <p role="status">选择基地、指标和时间范围后查询历史数据。</p>}
    {mode === 'history' && queried && rows.length >= 200 && <p role="status">已展示200条，可能还有更多记录；这不是完整历史总数，请缩短时间范围后查询。</p>}
    {(mode === 'latest' || queried) && <><p role="status">{mode === 'latest' ? '当前最新数据' : '本次查询返回'}：{mode === 'latest' ? latest.length : rows.length} 条。</p><Table caption="读数表格" rows={tableRows} rowKey="key" state="ready" columns={[
      { key: 'station', title: '基地', minWidth: 140, render: () => station?.name },
      { key: 'probe', title: '测点 / 探头', minWidth: 200, render: row => row.probe },
      { key: 'metric', title: '指标', minWidth: 140, render: row => row.metric },
      { key: 'value', title: mode === 'history' ? '原始读数' : '当前读数', minWidth: 130, align: 'right', render: row => row.value },
      { key: 'at', title: '采样时间', minWidth: 170, render: row => timestamp(row.observedAt) },
      { key: 'source', title: '数据来源', minWidth: 130, render: row => sourceLabel(row.source) },
    ]} />{count === 0 && <p>当前条件下暂无读数；这不代表设备已在线。</p>}{pageCount > 1 && <nav className="gov-pager" aria-label="已加载读数分页"><Button size="sm" disabled={visiblePage === 0} onClick={() => setPage(visiblePage - 1)}>上一页</Button><span>已加载结果 第{visiblePage + 1}/{pageCount}页，每页20条</span><Button size="sm" disabled={visiblePage === pageCount - 1} onClick={() => setPage(visiblePage + 1)}>下一页</Button></nav>}</>}
  </section>
}
