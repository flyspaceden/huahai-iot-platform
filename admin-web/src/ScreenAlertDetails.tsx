import { useRef, useState, type ReactNode } from 'react'
import type { ScreenRow } from './CommandScreen'
import { channelIdentity, waterChannels } from './channelIdentity'
import { RealChart, waterStatuses, waterTime, type WaterSnapshot } from './WaterMonitor'
import './screen-alert-details.css'

type View = 'overview' | 'events' | 'rules' | 'analysis' | 'channel' | 'trend' | 'event' | 'rule'
const show = (value: unknown, fallback = '未提供') => typeof value === 'string' || typeof value === 'number' ? String(value) : fallback
const unit = (value: string) => value === '—' ? '' : value
const eventState = (status: string) => status === 'OPEN' ? '进行中' : status === 'CLOSED_CONFIG_CHANGE' ? '配置变更结束' : '已恢复'

export default function ScreenAlertDetails({ stationId, snapshot, error, refresh, monitoringEnabled, alerts, alertsAvailable, alertMessage, analysis }: {
  stationId: string; snapshot: WaterSnapshot | null; error: string; refresh: () => void; monitoringEnabled: boolean
  alerts: ScreenRow[]; alertsAvailable: boolean; alertMessage: string; analysis: ReactNode
}) {
  const [view, setView] = useState<View>('overview'), [selectedKey, setSelectedKey] = useState('')
  const [selectedEvent, setSelectedEvent] = useState(''), [page, setPage] = useState(0), [allEvents, setAllEvents] = useState(false)
  const root = useRef<HTMLDivElement>(null)
  const water = monitoringEnabled && snapshot?.station_id === stationId ? snapshot : null
  const channels = waterChannels(water)
  const historical = water?.evaluation_mode === 'HISTORICAL_ONLY'
  const readings = historical && !error ? water?.readings ?? [] : []
  const metrics = error ? [] : water?.metrics ?? []
  const selected = metrics.find(metric => metric.key === selectedKey)
  const records = [
    ...alerts.map((row, index) => ({ id: 'alert-' + show(row.alert_id, String(index)), title: show(row.title, show(row.message, '基地告警')), detail: show(row.message, show(row.content, '请核对告警记录')), state: show(row.status), source: '基地告警', open: true, at: show(row.first_seen_at, ''), ended: '', context: show(row.severity, ''), identity: '' })),
    ...[...(water?.events ?? [])].reverse().map(row => ({ id: 'water-' + row.id, title: row.label, detail: row.detail, state: historical ? (row.status === 'OPEN' ? '原未恢复' : row.status === 'RESOLVED' ? '原已恢复' : '原状态待核对') : eventState(row.status), source: historical ? '环境历史记录' : '环境联调记录', open: !historical && row.status === 'OPEN', at: row.first_seen_at, ended: row.resolved_at ?? '', context: row.context ?? '', identity: channelIdentity(row, channels) })),
  ]
  const filtered = records.filter(row => allEvents || row.open)
  const event = records.find(row => row.id === selectedEvent)
  const itemsPerPage = view === 'events' ? 2 : 4
  const count = view === 'events' ? filtered.length : metrics.length
  const pages = Math.max(1, Math.ceil(count / itemsPerPage)), current = Math.min(page, pages - 1)
  const shownMetrics = metrics.slice(current * 4, current * 4 + 4)
  const navigate = (next: View) => {
    setView(next); setPage(0)
    const scroller = root.current?.closest('.command-detail-content')
    if (scroller) scroller.scrollTop = 0
  }
  const openMetric = (key: string, next: View) => { setSelectedKey(key); navigate(next) }
  const group = ['channel', 'trend'].includes(view) ? 'overview' : view === 'event' ? 'events' : view === 'rule' ? 'rules' : view
  const pager = pages > 1 && <nav className="screen-alert-pagination" aria-label="预警内容分页"><button disabled={!current} onClick={() => setPage(current - 1)}>上一页</button><span>{current + 1} / {pages}</span><button disabled={current + 1 === pages} onClick={() => setPage(current + 1)}>下一页</button></nav>

  return <div ref={root} className="screen-alert-details">
    <nav className="screen-alert-tabs" aria-label="预警详情页面">{([['overview', '预警总览'], ['events', '事件记录'], ['rules', '参考规则'], ['analysis', '病害分析']] as const).map(([key, label]) => <button key={key} type="button" aria-pressed={group === key} onClick={() => navigate(key)}>{label}</button>)}{monitoringEnabled && <button className="screen-alert-refresh" onClick={refresh}>刷新监测数据</button>}</nav>
    {error && <p className="screen-alert-caution" role="alert">{error}；保留事件记录，当前读数与状态待复核。</p>}
    {!alertsAvailable && <p className="screen-alert-caution" role="status">基地告警：{alertMessage}</p>}
    {!water && !error && <p className="screen-alert-caution" role="status">{monitoringEnabled ? '正在读取当前基地的环境监测数据；未取得数据前不判断正常。' : '当前暂无可展示的真实水体监测数据，可查看基地告警与病害分析。'}</p>}

    {view === 'overview' && <>
      <div className="screen-alert-summary"><button onClick={() => navigate('events')}><strong>{alertsAvailable ? alerts.length : '—'}</strong><span>未恢复预警</span></button><button onClick={() => navigate('events')}><strong>{!error && water ? (historical ? water.events.length : water.events.filter(row => row.status === 'OPEN').length) : '—'}</strong><span>{historical ? '环境历史记录' : '进行中环境记录'}</span></button><div><strong>{error || !water ? '—' : metrics.filter(metric => ['breach', 'pending', 'quality', 'stale', 'recovering'].includes(metric.status)).length}</strong><span>需复核通道</span></div></div>
      <header className="screen-alert-section-heading"><h3>水体监测</h3><small>{historical ? readings.length : metrics.length} 项通道</small></header>
      <div className="screen-alert-metrics">{shownMetrics.map(metric => <article key={metric.key} data-status={metric.status}><header><h3>{metric.label}</h3><span>{waterStatuses[metric.status] ?? metric.status}</span></header><strong>{metric.value ?? '—'} <small>{unit(metric.unit)}</small></strong><p className="screen-alert-point" title={channelIdentity(metric, channels)}>{metric.point_name ?? '测点待登记'}</p><div><button aria-label={'查看' + channelIdentity(metric, channels) + '的' + metric.label + '通道详情'} onClick={() => openMetric(metric.key, 'channel')}>通道详情</button><button aria-label={'查看' + channelIdentity(metric, channels) + '的' + metric.label + '曲线'} onClick={() => openMetric(metric.key, 'trend')}>查看曲线</button></div></article>)}</div>
      {historical && readings.length>0 && <div className="screen-alert-metrics">{readings.slice(0,4).map(reading=><article key={reading.channel_id}><h3>{reading.label}</h3><strong>{reading.value ?? '—'} <small>{unit(reading.unit)}</small></strong><p>{show(reading.point_name, '测点待登记')}</p><small>{waterTime(reading.observed_at)}</small></article>)}</div>}
      {!metrics.length && !readings.length && <p className="command-empty">{error ? '当前无法核对监测读数' : water?.config ? '当前没有可展示的监测通道' : '待接入水体探头或选择监测通道'}</p>}
      {pager}
      <p className="screen-alert-footnote">环境参考，标定状态以通道详情为准；不作感染诊断或设备控制。</p>
    </>}

    {view === 'events' && <>
      <div className="screen-alert-filter"><button aria-pressed={!allEvents} onClick={() => { setAllEvents(false); setPage(0) }}>进行中（{records.filter(row => row.open).length}）</button><button aria-pressed={allEvents} onClick={() => { setAllEvents(true); setPage(0) }}>全部记录（{records.length}）</button></div>
      <div className="screen-alert-records">{filtered.slice(current * 2, current * 2 + 2).map(row => <article key={row.id}><header><div><small>{row.source}</small><h3>{row.title}</h3></div><span>{row.state}</span></header><p>{row.detail}</p><button onClick={() => { setSelectedEvent(row.id); navigate('event') }}>查看记录详情</button></article>)}</div>
      {!filtered.length && <p className="command-empty">{alertsAvailable ? '当前无相应记录' : alertMessage}</p>}{pager}
    </>}

    {view === 'rules' && <>
      <header className="screen-alert-section-heading"><h3>当前参考规则</h3><small>仅显示后台已有配置</small></header>
      <div className="screen-alert-metrics">{shownMetrics.map(metric => <article key={metric.key}><h3>{metric.label}</h3><p>{metric.rule.minimum ?? '未设下限'} ～ {metric.rule.maximum ?? '未设上限'} {unit(metric.unit)}</p><p className="screen-alert-point" title={channelIdentity(metric, channels)}>{metric.point_name ?? '测点待登记'}</p><button onClick={() => openMetric(metric.key, 'rule')}>查看完整依据</button></article>)}</div>
      {!metrics.length && <p className="command-empty">当前无可核对的参考规则</p>}{pager}
      <p className="screen-alert-footnote">参考规则不作标准符合性结论；此页面不修改阈值或设备配置。</p>
    </>}

    {['channel', 'trend', 'rule'].includes(view) && <>
      <button className="screen-alert-back" onClick={() => navigate(view === 'rule' ? 'rules' : 'overview')}>{view === 'rule' ? '返回参考规则' : '返回预警总览'}</button>
      {selected ? <section className="screen-alert-evidence"><header><h3>{selected.label}</h3><p>{selected.point_name}</p><strong>{selected.value ?? '—'} {unit(selected.unit)}</strong></header>
        {view === 'trend' ? <RealChart metric={selected} channels={channels}/> : <><p>{selected.detail}</p><dl><div><dt>物理来源</dt><dd>{channelIdentity(selected, channels)}</dd></div><div><dt>采集通道</dt><dd>{show(selected.channel_id)}</dd></div><div><dt>采样（北京时间）</dt><dd>{waterTime(selected.observed_at)}</dd></div><div><dt>读数质量</dt><dd>{selected.quality}</dd></div><div><dt>标定</dt><dd>{selected.calibration_state === 'VERIFIED' ? '已核验' : '待核验'}</dd></div>{view === 'rule' && <><div><dt>范围</dt><dd>{selected.rule.minimum ?? '未设下限'} ～ {selected.rule.maximum ?? '未设上限'} {unit(selected.unit)}</dd></div><div><dt>确认条件</dt><dd>持续 {selected.rule.duration_seconds} 秒，至少 {selected.rule.min_samples} 个独立样本</dd></div><div><dt>恢复条件</dt><dd>持续 {selected.rule.recovery_seconds} 秒，恢复余量 {selected.rule.hysteresis}</dd></div><div><dt>新鲜度</dt><dd>{selected.rule.freshness_seconds} 秒，最大采样间隔 {selected.rule.max_gap_seconds} 秒</dd></div><div><dt>配置说明</dt><dd>{water?.config?.note ?? '尚无配置说明'}</dd></div></>}</dl></>}
      </section> : <p className="command-empty">该通道当前不可用，请返回总览核对。</p>}
    </>}

    {view === 'event' && <><button className="screen-alert-back" onClick={() => navigate('events')}>返回事件记录</button>{event ? <section className="screen-alert-evidence"><header><small>{event.source}</small><h3>{event.title}</h3></header><p>{event.detail}</p><dl><div><dt>状态</dt><dd>{event.state}</dd></div>{event.identity && <div><dt>物理来源</dt><dd>{event.identity}</dd></div>}{event.at && <div><dt>开始（北京时间）</dt><dd>{waterTime(event.at)}</dd></div>}{event.ended && <div><dt>结束（北京时间）</dt><dd>{waterTime(event.ended)}</dd></div>}{event.context && <div><dt>依据与上下文</dt><dd>{event.context}</dd></div>}</dl></section> : <p className="command-empty">该记录已更新，请返回事件记录核对。</p>}</>}
    {view === 'analysis' && analysis}
  </div>
}
