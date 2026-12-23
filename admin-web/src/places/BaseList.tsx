import { useEffect, useState } from 'react'
import type { FarmClient } from '../api/farm'
import { Button, EmptyState, ErrorState, Loading, PageHeader, Pill } from '../design'
import { plainError } from '../pondBoard/api'
import BaseDrawer from './BaseDrawer'
import { baseAddress, openBase, placesApi, type Base, type BaseListing } from './places.api'

const compact = (text: string) => text.replace(/\s/g, '').toLowerCase()
const forbidden = (reason: unknown) => Boolean(reason && typeof reason === 'object' && 'status' in reason && reason.status === 403)

export default function BaseList({ client, org, canCreate }: { client: FarmClient; org: { id: string; name: string }; canCreate: boolean }) {
  const [listing, setListing] = useState<BaseListing | null>(null)
  const [error, setError] = useState('')
  const [denied, setDenied] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const [query, setQuery] = useState('')
  const [showStopped, setShowStopped] = useState(false)
  const [creating, setCreating] = useState(false)
  useEffect(() => {
    let live = true
    setError(''); setDenied(false)
    void placesApi.bases(client, org.id).then(result => {
      if (!live) return
      // 设备中心、旧接入页等带 station_id 过来：是这家公司的就打开它，不是就留在列表
      const linked = new URLSearchParams(window.location.search).get('station_id')
      if (linked !== null) openBase(result.items.some(base => base.station_id === linked) ? linked : null, true)
      setListing(result)
    }, reason => {
      if (!live) return
      if (forbidden(reason)) setDenied(true)
      else setError(plainError(reason, '基地没有读取成功。'))
    })
    return () => { live = false }
  }, [client, org.id, attempt])

  const bases = listing?.items
  const wanted = compact(query)
  const found = (bases ?? []).filter(base => compact(base.name + baseAddress(base)).includes(wanted))
  const active = found.filter(base => base.status === 'ACTIVE'), stopped = found.filter(base => base.status !== 'ACTIVE')
  return <section className="places">
    <PageHeader title="基地" actions={<>
      {bases && bases.length > 0 && <div className="ds-field places-search"><input type="search" className="ds-control ds-input" aria-label="搜索基地" placeholder="搜索基地或地址" value={query} onChange={event => setQuery(event.target.value)} /></div>}
      {canCreate && listing?.whole_company && <Button variant="primary" onClick={() => setCreating(true)}>新建基地</Button>}
    </>} />
    {denied ? <EmptyState title={`你在“${org.name || '这家公司'}”没有查看基地的权限`} />
      : error ? <ErrorState message={error} onRetry={() => setAttempt(value => value + 1)} />
      : !bases ? <Loading />
      : <>
        {active.length > 0 ? <Rows bases={active} /> : <EmptyState title={wanted ? '没有找到这个基地' : bases.length ? '没有在用的基地' : '还没有基地'} />}
        {stopped.length > 0 && <div className="places-stopped">
          <Button variant="text" aria-expanded={showStopped} onClick={() => setShowStopped(value => !value)}>{`${showStopped ? '收起' : '看'}已停用的基地（${stopped.length}）`}</Button>
          {showStopped && <Rows bases={stopped} />}
        </div>}
      </>}
    {creating && <BaseDrawer base={null} org={org} onClose={() => setCreating(false)} onSaved={stationId => openBase(stationId)} />}
  </section>
}

function Rows({ bases }: { bases: Base[] }) {
  return <ul className="places-rows places-base-list">{bases.map(base => <li key={base.station_id} className="places-row">
    <div className="places-row__name">
      <button type="button" onClick={() => openBase(base.station_id)}>{base.name}</button>
      <span>{baseAddress(base)}</span>
    </div>
    <span className="places-row__count ds-num">{`${base.pond_count} 口塘 · ${base.field_count} 块地`}</span>
    <span className="places-row__state">{base.status !== 'ACTIVE' ? <Pill>已停用</Pill> : base.boxes && <Boxes {...base.boxes} />}</span>
    <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m9 6 6 6-6 6" /></svg>
  </li>)}</ul>
}

function Boxes({ total, attention }: { total: number; attention: number }) {
  if (!total) return <span className="places-muted">没有设备</span>
  return attention ? <Pill tone="crit">{`${attention} 台要处理`}</Pill> : <Pill tone="ok">正常</Pill>
}
