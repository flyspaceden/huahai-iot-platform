import { useEffect, useRef, useState } from 'react'
import { FarmClient, farmError } from './api/farm'
import type { FarmResource } from './farmTypes'
import { Button, ListFrame, timeValue, useListView } from './design'

interface WaterEvent {
  event_id: string; kind: string; label: string; message: string; status: string; triggered_at: string; resolved_at?: string | null
  evidence: { point_id?: string | null; gateway_id?: string | null; channel_id?: string | null; config_revision?: number | null; binding_revision?: number | null; association_basis?: string | null }
}
export interface FarmWaterSnapshot {
  state: 'AVAILABLE' | 'NOT_CONFIGURED'; reason_code?: string; unit_id: string | null; station_id: string
  source_type: 'DEVICE'; data_truth: 'FIELD_UNVERIFIED'; purpose: 'COMMISSIONING'; evaluation_mode: 'ON_REFRESH'; read_only: true
  config_version: number | null; state_version: number | null; saved_at: string | null; items: WaterEvent[]
  retention_limit: number; history_complete: false; has_more: false; next_cursor: null
}
const time = (value?: string | null) => value && Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString() : '未提供'
const statuses: Record<string, string> = { OPEN: '进行中', RESOLVED: '已恢复', CLOSED: '已结束', CLOSED_CONFIG_CHANGE: '配置变更后结束' }
const associationLabels: Record<string, string> = { FROZEN_CHANNEL_POINT: '事件发生时的通道与测点绑定', POINT_BINDING_AT_EVENT: '事件发生时的测点绑定', UNRESOLVED_POINT: '测点归属尚未确认' }
const reasons: Record<string, string> = { SOURCE_NOT_INSTALLED: '当前联调数据源尚未安装，未取得已保存状态。', MONITOR_NOT_CONFIGURED: '大屏尚未保存该基地的水质联调状态。' }

export default function FarmWaterMonitor({ client, company, units, stations, allowed }: { client: FarmClient; company: string; units: FarmResource[]; stations: FarmResource[]; allowed: boolean }) {
  const [mode, setMode] = useState<'unit' | 'station'>('unit'), [unitId, setUnitId] = useState(''), [stationId, setStationId] = useState(''), [refresh, setRefresh] = useState(0)
  const [snapshot, setSnapshot] = useState<FarmWaterSnapshot | null>(null), [loading, setLoading] = useState(false), [error, setError] = useState('')
  const sequence = useRef(0), selected = mode === 'unit' ? unitId : stationId
  const exists = (mode === 'unit' ? units : stations).some(resource => String(resource[mode === 'unit' ? 'unit_id' : 'station_id']) === selected)
  // 还在进行的在前，同状态新的在前
  const events = snapshot && [...snapshot.items].sort((a, b) => Number(a.status !== 'OPEN') - Number(b.status !== 'OPEN') || (timeValue(b.triggered_at) ?? 0) - (timeValue(a.triggered_at) ?? 0))
  const list = useListView(events, {
    id: 'farm.water-events', scope: [company, mode, selected].join('|'), size: 10, natural: '进行中的在前',
    filters: {
      kind: { all: '全部类型', of: row => row.kind, text: kind => snapshot?.items.find(row => row.kind === kind)?.label || '其他联调事件' },
      time: { all: '全部时间', kind: 'time', of: row => row.triggered_at },
    },
    sorts: { triggered_at: { label: '发生时间', of: row => timeValue(row.triggered_at), first: 'desc' } },
  })
  useEffect(() => {
    const ticket = ++sequence.current, controller = new AbortController(); setSnapshot(null); setError(''); setLoading(false)
    if (!allowed || !selected || !exists) return () => controller.abort()
    setLoading(true)
    const path = client.organizationPath(company, `/${mode === 'unit' ? 'units' : 'stations'}/${encodeURIComponent(selected)}/water-monitor`)
    client.request<FarmWaterSnapshot>(path, 'GET', undefined, controller.signal).then(result => {
      if (controller.signal.aborted || ticket !== sequence.current) return
      if ((mode === 'unit' ? result.unit_id !== selected || result.station_id !== String(units.find(unit => String(unit.unit_id) === selected)?.station_id) : result.unit_id !== null || result.station_id !== selected) || result.source_type !== 'DEVICE' || result.data_truth !== 'FIELD_UNVERIFIED' || result.purpose !== 'COMMISSIONING' || result.evaluation_mode !== 'ON_REFRESH' || result.has_more !== false || result.next_cursor !== null || !['AVAILABLE', 'NOT_CONFIGURED'].includes(result.state) || !Array.isArray(result.items) || result.read_only !== true || result.history_complete !== false || !Number.isInteger(result.retention_limit) || result.retention_limit < 1 || result.retention_limit > 100 || result.items.length > 100) throw new Error('水质联调状态回执不完整，未展示为正常，请重新读取。')
      setSnapshot(result)
    }).catch(reason => { if (!controller.signal.aborted && ticket === sequence.current) setError(farmError(reason)) }).finally(() => { if (!controller.signal.aborted && ticket === sequence.current) setLoading(false) })
    return () => { controller.abort(); sequence.current += 1 }
  }, [client, company, mode, selected, exists, allowed, refresh])
  if (!allowed) return <p>当前账号没有物联网预警查看权限。</p>
  return <section className="farm-section"><h2>大屏已保存的水质联调事件</h2><p className="boundary-note">只读展示大屏最后保存的联调状态，不触发新评估或初始化。现场来源尚未核验；大屏侧仅在页面刷新时评估，并非后台持续实时评估。最多保留100条事件，历史不完整。</p><div className="farm-form-grid"><label>查看范围<select aria-label="水质联调查看范围" value={mode} onChange={event => setMode(event.target.value as typeof mode)}><option value="unit">按生产单元</option><option value="station">按基地（需全基地授权）</option></select></label>{mode === 'unit' ? <label>生产单元<select aria-label="水质联调生产单元" value={unitId} onChange={event => setUnitId(event.target.value)}><option value="">请选择授权生产单元</option>{units.map(unit => <option value={String(unit.unit_id)} key={String(unit.unit_id)}>{String(unit.name)}</option>)}</select></label> : <label>基地<select aria-label="水质联调基地" value={stationId} onChange={event => setStationId(event.target.value)}><option value="">请选择全基地授权范围</option>{stations.map(station => <option value={String(station.station_id)} key={String(station.station_id)}>{String(station.name)}</option>)}</select></label>}</div><Button disabled={loading || !selected || !exists} onClick={() => setRefresh(value => value + 1)}>读取最新已保存状态</Button>{!selected && <p>请选择生产单元或基地，读取其已保存联调事件。</p>}{mode === 'unit' && <p className="boundary-note">仅显示能按事件发生时的测点绑定证明属于所选单元的事件。</p>}{loading && <p role="status">正在读取已保存的水质联调状态…</p>}{error && <p role="alert" className="form-error">{error}</p>}{snapshot && <><dl className="farm-facts"><div><dt>数据来源</dt><dd>现场设备，现场未核验</dd></div><div><dt>用途与评估</dt><dd>水质联调；大屏刷新时评估</dd></div><div><dt>最后保存时间（本机时区）</dt><dd>{snapshot.saved_at ? time(snapshot.saved_at) : '未保存'}</dd></div><div><dt>配置／保存状态版本</dt><dd>{snapshot.config_version ?? '未提供'} ／ {snapshot.state_version ?? '未提供'}</dd></div><div><dt>保留范围</dt><dd>最多{snapshot.retention_limit}条；历史不完整，不提供完整历史分页。</dd></div></dl>{snapshot.state === 'NOT_CONFIGURED' ? <p role="status" className="boundary-note">{reasons[snapshot.reason_code ?? ''] ?? '未取得大屏已保存的联调状态。'}未保存不代表水质正常或没有报警。</p> : <><p>本次授权返回 {snapshot.items.length} 条已保存事件。列表为空不代表当前水质正常或没有报警。</p><ListFrame list={list} label="联调事件" sortable>{list.rows.map(event => <article className="farm-section" key={event.event_id}><h3>{event.label || '水质联调事件'}</h3><p>{event.message}</p><dl className="farm-facts"><div><dt>保存的事件状态</dt><dd>{statuses[event.status] ?? '事件状态待核对'}</dd></div><div><dt>发生时间</dt><dd>{time(event.triggered_at)}</dd></div><div><dt>结束时间</dt><dd>{time(event.resolved_at)}</dd></div></dl><details className="farm-audit"><summary>关联证据（只读）</summary><dl className="farm-facts"><div><dt>测点</dt><dd>{event.evidence?.point_id ?? '未提供'}</dd></div><div><dt>网关／通道</dt><dd>{event.evidence?.gateway_id ?? '未提供'} ／ {event.evidence?.channel_id ?? '未提供'}</dd></div><div><dt>配置／绑定版本</dt><dd>{event.evidence?.config_revision ?? '未提供'} ／ {event.evidence?.binding_revision ?? '未提供'}</dd></div><div><dt>关联依据</dt><dd>{event.evidence?.association_basis ? associationLabels[event.evidence.association_basis] ?? '关联依据待核对' : '未提供'}</dd></div></dl></details></article>)}</ListFrame></>}</>}</section>
}
