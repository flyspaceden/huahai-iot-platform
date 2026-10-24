import { useEffect, useState } from 'react'
import { adminApi } from './api'
import type { MappedStation } from './ScreenMap'
import CommandScreen from './CommandScreen'
import type { AuthenticatedUser } from './types'

type Station = MappedStation & { organization_id?: string; can_configure?: boolean }
type DirectoryResult = { items: Station[]; total: number; filters?: { organizations: { organization_id: string; name: string }[] } }
type OverviewResult = { items: MappedStation[]; total: number; station_count: number; test_station_count: number; field_station_count: number; unknown_station_count: number; gateway_count: number; sensor_count: number }
const temporaryFailure = (reason: unknown) => reason instanceof Error && /^(ADMIN_HTTP_50[234]|ADMIN_NETWORK_UNAVAILABLE)(?:\s|$)/.test(reason.message)
export default function ScreenOverview({ organizationId, account }: { organizationId?: string; account?: AuthenticatedUser } = {}) {
  const [stations, setStations] = useState<Station[]>([])
  const [overview, setOverview] = useState<OverviewResult | null>(null)
  const [organizations, setOrganizations] = useState<{ organization_id: string; name: string }[]>([])
  const [organization, setOrganization] = useState(organizationId ?? '')
  const [offset, setOffset] = useState(0)
  const [retry, setRetry] = useState(0)
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [selectedId, setSelectedId] = useState('')
  useEffect(() => {
    let active = true
    let directoryReady = false
    let failures = 0
    let timer: ReturnType<typeof setTimeout> | undefined
    setStations([]); setOverview(null); setLoading(true); setError('')
    const query = new URLSearchParams({ limit: '100', offset: String(offset) })
    if (organization) query.set('organization_id', organization)
    const failClosed = (reason: unknown): never => {
      if (active && !temporaryFailure(reason)) {
        directoryReady = false; setStations([]); setOverview(null)
        setError(reason instanceof Error ? reason.message : '读取失败，请重试')
      }
      throw reason
    }
    const loadDirectory = () => {
    if (!active) return
    if (document.visibilityState === 'hidden') { timer = setTimeout(loadDirectory, 30000); return }
    void Promise.allSettled([adminApi.read<DirectoryResult>('/screens?' + query).catch(failClosed), adminApi.read<OverviewResult>('/screen-overview?' + query).catch(failClosed)]).then(([directoryResult, summaryResult]) => {
      if (!active) return
      if (directoryResult.status === 'rejected' || summaryResult.status === 'rejected') {
        const failures = [directoryResult, summaryResult].filter((result): result is PromiseRejectedResult => result.status === 'rejected')
        throw (failures.find(result => !temporaryFailure(result.reason)) ?? failures[0]).reason
      }
      const directory = directoryResult.value, summary = summaryResult.value
      if (directory.total !== summary.total) throw new Error('基地目录正在更新，请重试')
      const screens = new Map(directory.items.map(item => [item.station_id, item]))
      const authorized = summary.items.flatMap(station => { const item = screens.get(station.station_id); return item ? [{ ...station, source_type: item.source_type ?? station.source_type, slug: item.slug, published_revision_id: item.published_revision_id, organization_id: item.organization_id, can_configure: item.can_configure }] : [] })
      setStations(authorized); setOverview(summary); setTotal(directory.total)
      setOrganizations(directory.filters?.organizations ?? [])
      setSelectedId(current => authorized.some(item => item.station_id === current) ? current : authorized.find(item => item.published_revision_id)?.station_id ?? authorized[0]?.station_id ?? '')
      directoryReady = true; failures = 0
      setError('')
    }).catch(reason => { if (active) {
      failures += 1
      if (!directoryReady || !temporaryFailure(reason)) { directoryReady = false; setStations([]); setOverview(null) }
      setError(temporaryFailure(reason) ? '服务暂未响应，正在自动重试。' : reason instanceof Error ? reason.message : '读取失败，请重试')
    } }).finally(() => { if (active) { setLoading(false); timer = setTimeout(loadDirectory, failures ? Math.min(30000, 5000 * 2 ** Math.min(failures - 1, 3)) : 30000) } })
    }
    loadDirectory()
    return () => { active = false; if (timer) clearTimeout(timer) }
  }, [organization, offset, retry])
  const selected = stations.find(station => station.station_id === selectedId)
  const published = stations.filter(station => station.published_revision_id)
  const companyId = organization || selected?.organization_id
  const stat = (label: string, value: string | number, detail: string) => <article><div><span>{label}</span><small>{detail}</small></div><strong>{value}</strong></article>
  const companyName = organizations.find(item=>item.organization_id===(organizationId || organization))?.name
  if (loading) return <main className="screens-main" role="status">正在读取授权基地…</main>
  if (error && !overview) return <main className="screens-main" role="alert">{error}<button onClick={()=>setRetry(value=>value+1)}>重新读取</button></main>
  return <CommandScreen scope={organizationId?'company':'platform'} title={organizationId ? `${companyName ?? '授权公司'} · 农业指挥大屏` : '华海AI农业指挥大屏'} stations={stations} selectedId={selectedId} onSelect={setSelectedId} account={account} data={null}
    navigation={<>{error&&<span role="status" className="command-refresh-warning">目录更新暂未成功，保留上次读取的目录；正在自动重试。<button onClick={()=>setRetry(value=>value+1)}>重新读取</button></span>}{!organizationId&&<label>公司<select aria-label="筛选公司" value={organization} onChange={event=>{setOrganization(event.target.value);setOffset(0)}}><option value="">全部授权公司</option>{organizations.map(item=><option key={item.organization_id} value={item.organization_id}>{item.name}</option>)}</select></label>}<a href="/screens">基地目录 →</a>{companyId&&<><a href={'/screens/company/'+encodeURIComponent(companyId)}>公司大屏 →</a><a href={'/screens?organization_id='+encodeURIComponent(companyId)}>公司基地目录 →</a></>}{selected?.slug&&selected.published_revision_id&&<a className="command-primary-link" href={'/screens/base/'+encodeURIComponent(selected.slug)}>进入当前基地大屏 ↗</a>}<small>{organizationId?'公司授权范围':'平台授权范围'} · 当前基地只展示所选塘数据</small></>}
    stats={overview&&<div className="command-kpis" aria-label={organizationId?'当前页公司基地统计':'当前页平台基地统计'}>{stat('授权基地',overview.station_count,`当前页 / 共 ${total} 个`)}{stat('已发布大屏',published.length,'可进入独立基地大屏')}</div>}
    footer={<><nav className="command-base-links" aria-label="已发布基地大屏快捷入口"><strong>已发布基地</strong>{published.map(station=><a key={station.station_id} href={'/screens/base/'+encodeURIComponent(station.slug!)}>{station.station_name} ↗</a>)}{!published.length&&<span>当前页尚无已发布大屏</span>}</nav>{total>100&&<nav className="command-page"><button disabled={!offset} onClick={()=>setOffset(Math.max(0,offset-100))}>上一页基地</button><span>第 {Math.floor(offset/100)+1} 页 · 共 {total} 个</span><button disabled={offset+100>=total} onClick={()=>setOffset(offset+100)}>下一页基地</button></nav>}<span>当前页仅展示授权范围内基地，指标不跨基地汇总</span></>}/>
}
