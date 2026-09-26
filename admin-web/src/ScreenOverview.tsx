import { useEffect, useState, type ReactNode } from 'react'
import { adminApi } from './api'
import ScreenMap, { type MappedStation } from './ScreenMap'
import { ScreenDisplayControls, useScreenDisplay } from './ScreenDisplayControls'
import ScreenCapabilities from './ScreenCapabilities'
import PlatformTelemetry, { type PlatformChannel, type PlatformMetric } from './PlatformTelemetry'
import './platform-command.css'

type Row = Record<string, unknown>
type Station = MappedStation & { organization_id?: string; can_configure?: boolean }
type DirectoryResult = { items: Station[]; total: number; filters?: { organizations: { organization_id: string; name: string }[] } }
type OverviewResult = { items: MappedStation[]; total: number; station_count: number; test_station_count: number; field_station_count: number; unknown_station_count: number; gateway_count: number; sensor_count: number }
type Bootstrap = { revision: { revision_id: string; config?: { modules?: string[]; channel_refs?: PlatformChannel[] } }; metrics?: PlatformMetric[]; available_channels?: PlatformChannel[] }
type Snapshot = { revision_id?: string; observations?: Row[]; alerts?: Row[]; inspections?: Row[]; advice?: Row[]; module_status?: Record<string, string>; retrieved_at?: string }
type SelectedData = { slug: string; boot: Bootstrap; snapshot: Snapshot; metrics: PlatformMetric[]; channels: PlatformChannel[] }
const clock = (date = new Date()) => new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false }).format(date)
const text = (value: unknown, fallback = '未提供') => typeof value === 'string' || typeof value === 'number' ? String(value) : fallback
const truth = (value?: string) => ({ TEST_ONLY: '测试数据', FIELD_VERIFIED: '现场来源已核验', FIELD_UNVERIFIED: '现场来源待核验' } as Record<string, string>)[value ?? ''] ?? '来源待核验'
function Panel({ eyebrow, title, children, extra, className = '' }: { eyebrow: string; title: string; children: ReactNode; extra?: ReactNode; className?: string }) {
  return <section className={'command-panel ' + className}><header><div><span>{eyebrow}</span><h2>{title}</h2></div>{extra}</header><div className="command-panel-body">{children}</div></section>
}

export default function ScreenOverview() {
  const display = useScreenDisplay()
  const [stations, setStations] = useState<Station[]>([])
  const [overview, setOverview] = useState<OverviewResult | null>(null)
  const [organizations, setOrganizations] = useState<{ organization_id: string; name: string }[]>([])
  const [organization, setOrganization] = useState('')
  const [offset, setOffset] = useState(0)
  const [retry, setRetry] = useState(0)
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [selectedId, setSelectedId] = useState('')
  const [selectedData, setSelectedData] = useState<SelectedData | null>(null)
  const [selectedBusy, setSelectedBusy] = useState(false)
  const [selectedError, setSelectedError] = useState('')
  const [now, setNow] = useState(clock)
  useEffect(() => { const timer = setInterval(() => setNow(clock()), 1000); return () => clearInterval(timer) }, [])
  useEffect(() => {
    let active = true
    setStations([]); setOverview(null); setLoading(true); setError(''); setSelectedData(null)
    const query = new URLSearchParams({ limit: '100', offset: String(offset) })
    if (organization) query.set('organization_id', organization)
    void Promise.all([adminApi.read<DirectoryResult>('/screens?' + query), adminApi.read<OverviewResult>('/screen-overview?' + query)]).then(([directory, summary]) => {
      if (!active) return
      if (directory.total !== summary.total) throw new Error('基地目录正在更新，请重试')
      const screens = new Map(directory.items.map(item => [item.station_id, item]))
      const authorized = summary.items.flatMap(station => { const item = screens.get(station.station_id); return item ? [{ ...station, slug: item.slug, published_revision_id: item.published_revision_id, organization_id: item.organization_id, can_configure: item.can_configure }] : [] })
      setStations(authorized); setOverview(summary); setTotal(directory.total)
      setOrganizations(directory.filters?.organizations ?? [])
      setSelectedId(current => authorized.some(item => item.station_id === current) ? current : authorized.find(item => item.published_revision_id)?.station_id ?? authorized[0]?.station_id ?? '')
    }).catch(reason => { if (active) { setStations([]); setOverview(null); setError(reason instanceof Error ? reason.message : '读取失败，请重试') } }).finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [organization, offset, retry])
  const selected = stations.find(station => station.station_id === selectedId)
  useEffect(() => {
    let active = true
    let timer: ReturnType<typeof setTimeout> | undefined
    setSelectedData(null); setSelectedError(''); setSelectedBusy(false)
    if (!selected?.slug || !selected.published_revision_id) return () => { active = false }
    setSelectedBusy(true)
    const load = async () => {
      if (!active) return
      if (document.visibilityState === 'hidden') { timer = setTimeout(() => { void load() }, 30000); return }
      try {
        const boot = await adminApi.read<Bootstrap>(`/screens/${encodeURIComponent(selected.slug!)}/bootstrap`)
        const snapshot = await adminApi.read<Snapshot>(`/screens/${encodeURIComponent(selected.slug!)}/snapshot`)
        if (snapshot.revision_id && snapshot.revision_id !== boot.revision.revision_id) throw new Error('版本更新中')
        const refs = boot.revision.config?.channel_refs
        const channels = (boot.available_channels ?? []).filter(channel => !refs?.length || refs.some(ref => ref.gateway_id === channel.gateway_id && ref.channel_id === channel.channel_id))
        const metrics = [...(boot.metrics ?? [])]
        channels.forEach(channel => { if (channel.metric_code != null && !metrics.some(metric => metric.code === channel.metric_code)) metrics.push({ code: channel.metric_code, name: channel.name ?? String(channel.metric_code), unit: channel.unit ?? '' }) })
        if (active) { setSelectedData({ slug: selected.slug!, boot, snapshot, metrics, channels }); setSelectedError('') }
      } catch { if (active) { setSelectedData(null); setSelectedError('本站数据暂不可用，请稍后重试。') } }
      finally { if (active) { setSelectedBusy(false); timer = setTimeout(() => { void load() }, 30000) } }
    }
    void load()
    return () => { active = false; if (timer) clearTimeout(timer) }
  }, [selected?.slug, selected?.published_revision_id, retry])
  // Render only the selected base even before the effect clears an older response.
  const data = selectedData?.slug === selected?.slug ? selectedData : null
  const snapshot = data?.snapshot
  const status = snapshot?.module_status ?? {}
  const observations = snapshot?.observations ?? []
  const published = stations.filter(station => station.published_revision_id)
  const unavailable = !selected ? '请选择一个授权基地' : !selected.published_revision_id ? '该基地大屏尚未发布；不读取本站观测。' : selectedBusy ? '正在读取本站数据…' : selectedError || (!data ? '本站数据暂不可用' : '')
  const moduleMessage = (module: string, empty: string) => unavailable || (status[module] === 'DISABLED' ? '本基地未启用此栏目' : ['UNAVAILABLE', 'PARTIAL_UNAVAILABLE'].includes(status[module]) ? '数据暂不可用，请稍后重试' : empty)
  const companyId = organization || selected?.organization_id
  const stat = (label: string, value: string | number, detail: string) => <article><div><span>{label}</span><small>{detail}</small></div><strong>{value}</strong></article>
  return <main className={`screens-main platform-command appearance-${display.appearance}`}>
    <header className="command-brandbar"><div className="command-brand"><svg viewBox="0 0 48 48" aria-hidden="true"><circle cx="24" cy="24" r="21"/><path d="M12 29c8-1 14-6 19-14 2 9-2 17-12 21M18 31c5-7 10-11 17-14"/></svg><div><p>华海农科 <span>HUAHAI AGRI-TECH</span></p><h1>华海AI农业指挥大屏</h1></div></div><div className="command-context"><span>当前查看</span><strong>{selected?.station_name ?? '授权基地网络'}</strong><em>{selected ? truth(selected.data_truth) : '平台总屏'}</em></div><div className="command-clock"><span>北京时间</span><time>{now}</time><ScreenDisplayControls fullscreen={display.fullscreen} appearance={display.appearance} onFullscreen={() => { void display.toggleFullscreen() }} onAppearance={display.toggleAppearance}/></div></header>
    <nav className="command-navigation" aria-label="平台与公司基地导航"><label>公司<select aria-label="筛选公司" value={organization} onChange={event => { setOrganization(event.target.value); setOffset(0) }}><option value="">全部授权公司</option>{organizations.map(item => <option key={item.organization_id} value={item.organization_id}>{item.name}</option>)}</select></label><a href="/screens">基地目录 →</a>{companyId && <a href={'/screens?organization_id=' + encodeURIComponent(companyId)}>公司基地目录 →</a>}{selected?.slug && selected.published_revision_id && <a className="command-primary-link" href={'/screens/base/' + encodeURIComponent(selected.slug)}>进入当前基地大屏 ↗</a>}<small>平台概览 · 切换基地查看本站业务数据</small></nav>
    {loading && <p role="status">正在读取授权基地…</p>}{error && <p role="alert">{error} <button onClick={() => setRetry(value => value + 1)}>重新读取</button></p>}
    {overview && <>
      <div className="command-kpis" aria-label="当前页平台基地统计">{stat('授权基地', overview.station_count, `当前页 / 共 ${total} 个`)}{stat('已发布大屏', published.length, '可进入独立基地大屏')}{stat('登记网关', overview.gateway_count, '登记数量，不代表在线')}{stat('登记传感器', overview.sensor_count, '当前页基地档案统计')}{stat('本站待处置提醒', unavailable || status.alerts === 'UNAVAILABLE' ? '—' : status.alerts === 'DISABLED' ? '未启用' : (snapshot?.alerts ?? []).length, '仅当前选中基地')}</div>
      <div className="command-columns">
        <div className="command-column command-left"><Panel eyebrow="感知覆盖" title="当前基地感知能力"><ScreenCapabilities compact key={selected?.station_id ?? 'none'} observations={observations} metrics={data?.metrics} status={status.metrics} unavailableReason={unavailable || undefined}/></Panel><Panel eyebrow="批次可信档案" title="品质与安全检测"><div className="command-record-list">{snapshot?.inspections?.length ? snapshot.inspections.slice(0, 4).map((row, index) => <article key={text(row.inspection_id, String(index))}><strong>检测批次 {text(row.batch_id)}</strong><p>{({ PASS: '检测通过', FAIL: '检测未通过', INCONCLUSIVE: '结论待定' } as Record<string, string>)[text(row.status)] ?? text(row.status)}</p></article>) : <div className="command-empty"><span className="command-empty-icon">◇</span><strong>{moduleMessage('inspections', '暂无已完成检测记录')}</strong><p>检测建档后展示批次、检测状态与结论。</p></div>}</div><div className="command-tags">{['病毒病菌', '动物 DNA', '植物 DNA', '无抗', '药残'].map(label => <span key={label}>{label}</span>)}</div><small>检测方向展示 · 不代表已取得对应检测结果</small></Panel></div>
        <div className="command-column command-center"><Panel eyebrow="基地网络" title="中国AI农业基地运营地图" className="command-map-panel" extra={<label className="command-base-select">选择基地<select aria-label="选择基地" value={selectedId} onChange={event => setSelectedId(event.target.value)}>{stations.map(station => <option key={station.station_id} value={station.station_id}>{station.station_name}{station.published_revision_id ? '' : ' · 未发布'}</option>)}</select></label>}><ScreenMap stations={stations} scope="platform" selectedStationId={selectedId} onSelect={setSelectedId}/></Panel><Panel eyebrow="原始观测" title="当前基地关键指标与趋势" extra={<small>{snapshot?.retrieved_at && Number.isFinite(Date.parse(snapshot.retrieved_at)) ? `读取 ${clock(new Date(snapshot.retrieved_at))}` : '每 30 秒核验'} </small>}><PlatformTelemetry key={selected?.slug ?? 'none'} slug={data?.slug} revision={data?.boot.revision.revision_id} observations={observations} metrics={data?.metrics ?? []} channels={data?.channels ?? []} trendEnabled={Boolean(data?.boot.revision.config?.modules?.includes('trends'))} message={unavailable || moduleMessage('metrics', '当前基地暂无观测')}/></Panel></div>
        <div className="command-column command-right"><Panel eyebrow="决策与处置" title="已审核决策建议" extra={<small>仅展示有效建议</small>}><div className="command-record-list">{snapshot?.advice?.length ? snapshot.advice.slice(0, 4).map((row, index) => <article key={text(row.advice_id, String(index))}><strong>{text(row.title)}</strong><p>{text(row.content)}</p></article>) : <div className="command-empty"><span className="command-empty-icon">◇</span><strong>{moduleMessage('advice', '暂无已审核建议')}</strong><p>原始观测独立展示；建议审核通过后才会显示。</p></div>}</div></Panel><Panel eyebrow="智能投喂" title="投喂建议与执行状态"><div className="command-feeding"><span>建议投喂量</span><strong>—</strong><p>投喂数据尚未接入此总屏</p></div><dl className="command-feeding-status"><div><dt>安全校验</dt><dd>暂无可展示记录</dd></div><div><dt>审核状态</dt><dd>暂无可展示记录</dd></div><div><dt>命令状态</dt><dd>待接入</dd></div><div><dt>设备回执</dt><dd>待接入</dd></div></dl></Panel><Panel eyebrow="当班工作" title="告警与处置"><div className="command-record-list">{snapshot?.alerts?.length ? snapshot.alerts.slice(0, 5).map((row, index) => <article key={text(row.alert_id, String(index))}><strong>{text(row.title, text(row.message, '基地告警'))}</strong><p>{text(row.severity)} · {text(row.status)}</p></article>) : <div className="command-empty"><span className="command-empty-icon">◇</span><strong>{moduleMessage('alerts', '当前无待处置提醒')}</strong><p>只展示当前基地开放中的告警。</p></div>}</div></Panel></div>
      </div>
      <nav className="command-base-links" aria-label="已发布基地大屏快捷入口"><strong>已发布基地</strong>{published.map(station => <a key={station.station_id} href={'/screens/base/' + encodeURIComponent(station.slug!)}>{station.station_name} ↗</a>)}{!published.length && <span>当前页尚无已发布大屏</span>}</nav>
      {total > 100 && <nav className="command-page"><button disabled={!offset} onClick={() => setOffset(Math.max(0, offset - 100))}>上一页基地</button><span>第 {Math.floor(offset / 100) + 1} 页 · 共 {total} 个</span><button disabled={offset + 100 >= total} onClick={() => setOffset(offset + 100)}>下一页基地</button></nav>}
      <footer className="command-footer"><span>当前授权页：{overview.test_station_count} 个测试基地 · {overview.field_station_count} 个现场来源已核验 · {overview.unknown_station_count} 个来源待核验</span><span>指标、检测、建议和告警均来自当前选中基地</span></footer>
    </>}
  </main>
}
