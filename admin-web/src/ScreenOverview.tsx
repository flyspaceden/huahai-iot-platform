import { uiError } from './uiError'
import { useEffect, useRef, useState } from 'react'
import { adminApi } from './api'
import type { MappedStation } from './ScreenMap'
import { unpublishedTelemetry } from './screenDemo'
import CommandScreen, { type CommandConfig, pondScreenEnabled } from './CommandScreen'
import { buildReadings, type PlatformChannel, type PlatformMetric } from './PlatformTelemetry'
import type { AuthenticatedUser } from './types'

type Row = Record<string, unknown>
type Station = MappedStation & { organization_id?: string; can_configure?: boolean; status?: string }
type DirectoryResult = { items: Station[]; total: number; filters?: { organizations: { organization_id: string; name: string }[] } }
type OverviewResult = { items: MappedStation[]; total: number; station_count: number; test_station_count: number; field_station_count: number; unknown_station_count: number; gateway_count: number; sensor_count: number }
type Bootstrap = { revision: { revision_id: string; config?: CommandConfig }; metrics?: PlatformMetric[]; available_channels?: PlatformChannel[] }
type Snapshot = { truth_label?: string; revision_id?: string; observations?: Row[]; alerts?: Row[]; inspections?: Row[]; advice?: Row[]; module_status?: Record<string, string>; retrieved_at?: string }
type SelectedData = { demo?: boolean; slug: string; boot: Bootstrap; snapshot: Snapshot; metrics: PlatformMetric[]; channels: PlatformChannel[] }
const temporaryFailure = (reason: unknown) => reason instanceof Error && /^(ADMIN_HTTP_50[234]|ADMIN_NETWORK_UNAVAILABLE)(?:\s|$)/.test(reason.message)
const capabilityKey = (station: Station, organization: string, offset: number) => JSON.stringify([organization, offset, station.station_id, station.slug, station.published_revision_id, station.screen_status])
export default function ScreenOverview({ organizationId, account }: { organizationId?: string; account?: AuthenticatedUser } = {}) {
  const [stations, setStations] = useState<Station[]>([])
  const [overviewValue, setOverview] = useState<OverviewResult | null>(null)
  const [overviewScope,setOverviewScope] = useState('')
  const [directoryFallback,setDirectoryFallback] = useState<{scope:string;value:DirectoryResult}|null>(null)
  const [organizations, setOrganizations] = useState<{ organization_id: string; name: string }[]>([])
  const [organization, setOrganization] = useState(organizationId ?? '')
  const [offset, setOffset] = useState(0)
  const [retry, setRetry] = useState(0)
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [selectedId, setSelectedId] = useState('')
  const directoryScope=JSON.stringify([organization,offset])
  const overview=overviewScope===directoryScope?overviewValue:null
  const pondMode=pondScreenEnabled(account)
  const [selectedData, setSelectedData] = useState<SelectedData | null>(null)
  const [selectedBusy, setSelectedBusy] = useState(false)
  const [selectedError, setSelectedError] = useState('')
  const capabilityCache = useRef(new Map<string, Snapshot>())
  const [capabilityState, setCapabilityState] = useState<{ key: string; snapshot: Snapshot | null } | null>(null)
  useEffect(() => {
    let active = true
    const controller = new AbortController()
    let directoryReady = false
    let denied = false
    let failures = 0
    let timer: ReturnType<typeof setTimeout> | undefined
    setDirectoryFallback(null); setStations([]); setOverview(null); setLoading(true); setError(''); setSelectedData(null); capabilityCache.current.clear(); setCapabilityState(null)
    const query = new URLSearchParams({ limit: '100', offset: String(offset) })
    if (organization) query.set('organization_id', organization)
    const failClosed = (reason: unknown): never => {
      if (active && !temporaryFailure(reason)) {
        denied = true; directoryReady = false; setStations([]); setOverview(null); setDirectoryFallback(null); setOrganizations([]); setTotal(0); setSelectedId(''); setSelectedData(null); capabilityCache.current.clear(); setCapabilityState(null); setLoading(false)
        setError(uiError(reason, '读取失败，请重试'))
      }
      throw reason
    }
    const loadDirectory = () => {
    if (!active) return
    if (document.visibilityState === 'hidden') { timer = setTimeout(loadDirectory, 30000); return }
    denied = false
    const directoryRead=adminApi.read<DirectoryResult>('/screens?' + query,controller.signal).then(value=>{
      if(!Array.isArray(value.items))throw new Error('ADMIN_RESPONSE_INVALID')
      if(active&&!denied){setDirectoryFallback({scope:directoryScope,value});setOrganizations(value.filters?.organizations??[]);setLoading(false)}
      return value
    }).catch(reason=>{
      if(active&&!denied&&temporaryFailure(reason)){setLoading(false);setError('服务暂未响应，正在自动重试。')}
      return failClosed(reason)
    })
    void Promise.allSettled([directoryRead, adminApi.read<OverviewResult>('/screen-overview?' + query,controller.signal).catch(failClosed)]).then(([directoryResult, summaryResult]) => {
      if (!active || denied) return
      if (directoryResult.status === 'rejected' || summaryResult.status === 'rejected') {
        const failures = [directoryResult, summaryResult].filter((result): result is PromiseRejectedResult => result.status === 'rejected')
        throw (failures.find(result => !temporaryFailure(result.reason)) ?? failures[0]).reason
      }
      const directory = directoryResult.value, summary = summaryResult.value
      if (directory.total !== summary.total) throw new Error('基地目录正在更新，请重试')
      const screens = new Map(directory.items.map(item => [item.station_id, item]))
      const authorized = summary.items.flatMap(station => { const item = screens.get(station.station_id); return item ? [{ ...station, source_type: item.source_type ?? station.source_type, slug: item.slug, screen_status: item.status, published_revision_id: item.status === 'ACTIVE' ? item.published_revision_id : undefined, organization_id: item.organization_id, can_configure: item.can_configure }] : [] })
      setStations(authorized); setOverviewScope(directoryScope); setOverview(summary); setTotal(directory.total)
      setOrganizations(directory.filters?.organizations ?? [])
      setSelectedId(current => authorized.some(item => item.station_id === current && item.screen_status === 'ACTIVE') ? current : authorized.find(item => item.screen_status === 'ACTIVE' && item.published_revision_id)?.station_id ?? authorized.find(item => item.screen_status === 'ACTIVE')?.station_id ?? '')
      directoryReady = true; failures = 0
      setError('')
    }).catch(reason => { if (active) {
      failures += 1
      if (!directoryReady || !temporaryFailure(reason)) { directoryReady = false; setStations([]); setOverview(null) }
      setError(temporaryFailure(reason) ? '服务暂未响应，正在自动重试。' : uiError(reason, '读取失败，请重试'))
    } }).finally(() => { if (active) { setLoading(false); timer = setTimeout(loadDirectory, failures ? Math.min(30000, 5000 * 2 ** Math.min(failures - 1, 3)) : 30000) } })
    }
    loadDirectory()
    return () => { active = false; controller.abort(); if (timer) clearTimeout(timer) }
  }, [organization, offset, retry])
  const selected = overview?stations.find(station => station.station_id === selectedId):undefined
  const selectedCapabilityKey = selected ? capabilityKey(selected, organization, offset) : ''
  useEffect(() => {
    let active = true
    const controller = new AbortController()
    let generation = 0
    let timer: ReturnType<typeof setTimeout> | undefined
    setSelectedData(null); setSelectedError(''); setSelectedBusy(false)
    if (!selected || selected.screen_status !== 'ACTIVE' || pondMode) return () => { active = false }
    const key = capabilityKey(selected, organization, offset)
    setCapabilityState({ key, snapshot: capabilityCache.current.get(key) ?? null })
    const failClosed = (reason: unknown): never => {
      if (active && !temporaryFailure(reason)) { capabilityCache.current.clear(); setCapabilityState({ key, snapshot: null }); setSelectedData(null) }
      throw reason
    }
    const rememberCapabilities = (snapshot: Snapshot) => {
      const sameRevision = snapshot.revision_id === selected.published_revision_id
      if (!sameRevision) capabilityCache.current.delete(key)
      const previous = sameRevision ? capabilityCache.current.get(key) : undefined
      const partial = ['UNAVAILABLE', 'PARTIAL_UNAVAILABLE'].includes(snapshot.module_status?.metrics ?? '')
      const readings = partial && previous ? [...new Map([
        ...buildReadings(previous.observations ?? [], [], []), ...buildReadings(snapshot.observations ?? [], [], []),
      ].map(entry => [entry.key, entry.row])).values()] : snapshot.observations
      const sensing = { ...snapshot, observations: readings }
      setCapabilityState({ key, snapshot: sensing })
      if (sameRevision) capabilityCache.current.set(key, sensing)
    }
    if (!selected.slug || !selected.published_revision_id) {
      setSelectedBusy(true)
      const loadUnpublished = async () => {
        if (!active) return
        if (document.visibilityState === 'hidden') { timer = setTimeout(() => { void loadUnpublished() }, 30000); return }
        try {
          const rows = await adminApi.read<Row[]>('/telemetry/latest?' + new URLSearchParams({ station_id:selected.station_id, limit:'200' }),controller.signal)
          if (!Array.isArray(rows) || rows.some(row=>row.station_id !== selected.station_id || !row.original || typeof row.original !== 'object' || typeof (row.original as Row).value_text !== 'string' || !Number.isFinite(Date.parse(String(row.observed_at))) || !Number.isInteger(Number(row.metric_code)))) throw new Error('ADMIN_RESPONSE_INVALID')
          const collected = rows.filter(row=>(row.original as Row).source_type !== 'TEST_GENERATOR')
          if (active) {
            const data = unpublishedTelemetry(selected,collected)
            const sensing = collected.length ? data.snapshot : { observations: [], module_status: { metrics: 'NO_DATA' } }
            setSelectedData(data); setCapabilityState({ key, snapshot: sensing }); capabilityCache.current.set(key, sensing); setSelectedError('')
          }
        } catch (reason) { if (active) { setSelectedData(null); if (!temporaryFailure(reason)) { capabilityCache.current.clear(); setCapabilityState({ key, snapshot: null }) } setSelectedError('本站采集状态暂不可用，请稍后重试。') } }
        finally { if (active) { setSelectedBusy(false); timer = setTimeout(() => { void loadUnpublished() },30000) } }
      }
      void loadUnpublished()
      return () => { active = false; controller.abort(); if (timer) clearTimeout(timer) }
    }
    setSelectedBusy(true)
    const load = async () => {
      if (!active) return
      if (document.visibilityState === 'hidden') { timer = setTimeout(() => { void load() }, 30000); return }
      const requestGeneration = ++generation
      const current = () => active && generation === requestGeneration
      let denied = false
      const checkedFailure = (reason: unknown): never => { if (!temporaryFailure(reason)) denied = true; return failClosed(reason) }
      try {
        const [boot, snapshot] = await Promise.all([
          adminApi.read<Bootstrap>(`/screens/${encodeURIComponent(selected.slug!)}/bootstrap`,controller.signal).catch(checkedFailure),
          adminApi.read<Snapshot>(`/screens/${encodeURIComponent(selected.slug!)}/snapshot`,controller.signal).then(snapshot => {
            if (snapshot.observations !== undefined && (!Array.isArray(snapshot.observations) || snapshot.observations.some(row => !row || typeof row !== 'object' || row.station_id !== undefined && row.station_id !== selected.station_id))) throw new Error('ADMIN_RESPONSE_INVALID')
            if (current() && !denied) {
              if (snapshot.revision_id === selected.published_revision_id) rememberCapabilities(snapshot)
              else if (snapshot.revision_id) { capabilityCache.current.delete(key); setCapabilityState({ key, snapshot: null }) }
            }
            return snapshot
          }).catch(checkedFailure),
        ])
        if (snapshot.revision_id && snapshot.revision_id !== boot.revision.revision_id) throw new Error('版本更新中')
        const refs = boot.revision.config?.channel_refs
        const channels = (boot.available_channels ?? []).filter(channel => !refs?.length || refs.some(ref => ref.gateway_id === channel.gateway_id && ref.channel_id === channel.channel_id))
        const metrics = [...(boot.metrics ?? [])]
        channels.forEach(channel => { if (channel.metric_code != null && !metrics.some(metric => metric.code === channel.metric_code)) metrics.push({ code: channel.metric_code, name: channel.name ?? String(channel.metric_code), unit: channel.unit ?? '' }) })
        if (current()) {
          rememberCapabilities(snapshot)
          setSelectedData({ slug: selected.slug!, boot, snapshot, metrics, channels })
          setSelectedError('')
        }
      } catch (reason) { if (current()) { setSelectedData(null); if (!temporaryFailure(reason)) { capabilityCache.current.clear(); setCapabilityState({ key, snapshot: null }) } setSelectedError('本站数据暂不可用，请稍后重试。') } }
      finally { if (current()) { setSelectedBusy(false); timer = setTimeout(() => { void load() }, 30000) } }
    }
    void load()
    return () => { active = false; controller.abort(); if (timer) clearTimeout(timer) }
  }, [selected?.station_id, selected?.slug, selected?.station_type, selected?.published_revision_id, selected?.screen_status, organization, offset, retry, pondMode])
  // Render only the selected base even before the effect clears an older response.
  const data = selected?.screen_status === 'ACTIVE' && selectedData?.slug === (selected?.slug ?? selected?.station_id) ? selectedData : null

  const capabilitySnapshot = selected?.screen_status === 'ACTIVE' ? capabilityState?.key === selectedCapabilityKey ? capabilityState.snapshot : capabilityCache.current.get(selectedCapabilityKey) ?? null : null
  const capabilityPending = Boolean(selected?.screen_status === 'ACTIVE' && !capabilitySnapshot && (capabilityState?.key !== selectedCapabilityKey || selectedBusy))
  const published = stations.filter(station => station.screen_status === 'ACTIVE' && station.published_revision_id)
  const unavailable = !selected ? '请选择一个授权基地' : selected.screen_status === 'INACTIVE' ? '该基地大屏已停用' : selected.screen_status !== 'ACTIVE' ? '大屏状态待核对' : selectedBusy ? '正在读取本站数据…' : selectedError || (!data ? '本站数据暂不可用' : '')
  const alertStatus = data?.snapshot.module_status?.alerts
  const companyId = organization || selected?.organization_id
  const stat = (label: string, value: string | number, detail: string) => <article><div><span>{label}</span><small>{detail}</small></div><strong>{value}</strong></article>
  const companyName = organizations.find(item=>item.organization_id===(organizationId || organization))?.name
  const partialDirectory=directoryFallback?.scope===directoryScope?directoryFallback.value:null
  if(!overview&&partialDirectory){
    const published=partialDirectory.items.filter(station=>station.status==='ACTIVE'&&station.slug&&station.published_revision_id)
    return <main className="screens-main">
      <header><h1>{organizationId?`${companyName??'本公司'} · 基地大屏`:'授权基地大屏'}</h1></header>
      <div className="screen-editor">{!organizationId&&<label>公司<select aria-label="筛选公司" value={organization} onChange={event=>{setOrganization(event.target.value);setOffset(0)}}><option value="">全部授权公司</option>{organizations.map(item=><option key={item.organization_id} value={item.organization_id}>{item.name}</option>)}</select></label>}<a href="/screens">基地目录 →</a><button onClick={()=>setRetry(value=>value+1)}>重新读取</button></div>
      <p role="status">{error?'总览暂未读取，可先进入基地大屏':'正在读取总览，可先进入基地大屏'}</p>
      <nav className="screen-directory-shortcuts" aria-label="已发布基地大屏快捷入口">{published.map(station=><a key={station.station_id} href={'/screens/base/'+encodeURIComponent(station.slug!)}>{station.station_name??'基地大屏'} ↗</a>)}{!published.length&&<span>当前页尚无已发布大屏</span>}</nav>
      {partialDirectory.total>100&&<nav className="screen-actions"><button disabled={!offset} onClick={()=>setOffset(Math.max(0,offset-100))}>上一页基地</button><span>第 {Math.floor(offset/100)+1} 页</span><button disabled={offset+100>=partialDirectory.total} onClick={()=>setOffset(offset+100)}>下一页基地</button></nav>}
    </main>
  }
  if (loading||!overview&&!error) return <main className="screens-main" role="status">正在读取授权基地…</main>
  if (error && !overview) return <main className="screens-main" role="alert">{error}<button onClick={()=>setRetry(value=>value+1)}>重新读取</button></main>
  return <CommandScreen scope={organizationId?'company':'platform'} title={organizationId ? `${companyName ?? '授权公司'} · 农业指挥大屏` : '华海AI农业指挥大屏'} stations={stations} selectedId={selectedId} onSelect={setSelectedId} account={account} data={pondMode ? null : data} config={data?.boot.revision.config} unavailable={unavailable} capabilitySnapshot={capabilitySnapshot} capabilityPending={capabilityPending} capabilityError={capabilityState?.key === selectedCapabilityKey && Boolean(capabilitySnapshot) && (Boolean(selectedError) || ['UNAVAILABLE', 'PARTIAL_UNAVAILABLE'].includes(capabilitySnapshot?.module_status?.metrics ?? ''))}
    navigation={<>{error&&<span role="status" className="command-refresh-warning">目录更新暂未成功，保留上次读取的目录；正在自动重试。<button onClick={()=>setRetry(value=>value+1)}>重新读取</button></span>}{!organizationId&&<label>公司<select aria-label="筛选公司" value={organization} onChange={event=>{setOrganization(event.target.value);setOffset(0)}}><option value="">全部授权公司</option>{organizations.map(item=><option key={item.organization_id} value={item.organization_id}>{item.name}</option>)}</select></label>}<a href="/screens">基地目录 →</a>{companyId&&<><a href={'/screens/company/'+encodeURIComponent(companyId)}>公司大屏 →</a><a href={'/screens?organization_id='+encodeURIComponent(companyId)}>公司基地目录 →</a></>}{selected?.screen_status==='ACTIVE'&&selected.slug&&selected.published_revision_id&&<a className="command-primary-link" href={'/screens/base/'+encodeURIComponent(selected.slug)}>进入当前基地大屏 ↗</a>}{selected?.can_configure===true&&<a href={'/screen-settings/stations/'+encodeURIComponent(selected.station_id)}>配置大屏</a>}<small>{organizationId?'公司授权范围':'平台授权范围'} · {pondMode ? '当前基地只展示所选塘数据' : '当前基地展示已采集数据'}</small></>}
    stats={overview&&<div className="command-kpis" aria-label={organizationId?'当前页公司基地统计':'当前页平台基地统计'}>{stat('授权基地',overview.station_count,`当前页 / 共 ${total} 个`)}{stat('已发布大屏',published.length,'可进入独立基地大屏')}{!pondMode && <>{stat('登记网关',overview.gateway_count ?? '—','登记数量，不代表在线')}{stat('登记传感器',overview.sensor_count ?? '—','当前页基地档案统计')}{stat('本站待处置提醒',unavailable||alertStatus==='UNAVAILABLE'?'—':alertStatus==='DISABLED'?'未启用':(data?.snapshot.alerts??[]).length,'仅当前选中基地')}</>}</div>}
    footer={<><nav className="command-base-links" aria-label="已发布基地大屏快捷入口"><strong>已发布基地</strong>{published.map(station=><a key={station.station_id} href={'/screens/base/'+encodeURIComponent(station.slug!)}>{station.station_name} ↗</a>)}{!published.length&&<span>当前页尚无已发布大屏</span>}</nav>{total>100&&<nav className="command-page"><button disabled={!offset} onClick={()=>setOffset(Math.max(0,offset-100))}>上一页基地</button><span>第 {Math.floor(offset/100)+1} 页 · 共 {total} 个</span><button disabled={offset+100>=total} onClick={()=>setOffset(offset+100)}>下一页基地</button></nav>}<span>当前页仅展示授权范围内基地，指标不跨基地汇总</span></>}/>
}
