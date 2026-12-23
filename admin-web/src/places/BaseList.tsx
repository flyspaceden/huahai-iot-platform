import { useEffect, useState } from 'react'
import type { FarmClient } from '../api/farm'
import { Button, EmptyState, ErrorState, ListFrame, Loading, PageHeader, Pill, useListView } from '../design'
import { matches } from '../devices/PickList'
import { plainError } from '../pondBoard/api'
import BaseDrawer from './BaseDrawer'
import { baseAddress, openBase, placesApi, type Base, type BaseListing } from './places.api'
import Stopped from './Stopped'

const searched = (base: Base) => [base.name, baseAddress(base)]
const forbidden = (reason: unknown) => Boolean(reason && typeof reason === 'object' && 'status' in reason && reason.status === 403)

export default function BaseList({ client, org, canCreate }: { client: FarmClient; org: { id: string; name: string }; canCreate: boolean }) {
  const [listing, setListing] = useState<BaseListing | null>(null)
  const [error, setError] = useState('')
  const [denied, setDenied] = useState(false)
  const [attempt, setAttempt] = useState(0)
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
  const list = useListView(bases?.filter(base => base.status === 'ACTIVE'), {
    id: 'bases', scope: org.id, text: searched, natural: '先建的在前',
    sorts: { name: { label: '名称', of: base => base.name }, attention: { label: '要处理的设备', of: base => base.boxes?.attention, first: 'desc' } },
  })
  // 停用的跟着同一个搜索框
  const stopped = bases?.filter(base => base.status !== 'ACTIVE' && matches(list.query.trim(), searched(base))) ?? []
  return <section className="places">
    <PageHeader title="基地" actions={<>
      {canCreate && listing?.whole_company && <Button variant="primary" onClick={() => setCreating(true)}>新建基地</Button>}
    </>} />
    {denied ? <EmptyState title={`你在“${org.name || '这家公司'}”没有查看基地的权限`} />
      : error ? <ErrorState message={error} onRetry={() => setAttempt(value => value + 1)} />
      : !bases ? <Loading />
      : <>
        <ListFrame list={list} label="基地" unit="个" search="基地名、地址" sortable empty={bases.length ? '没有在用的基地' : '还没有基地'}><ul className="places-rows">{list.rows.map(row)}</ul></ListFrame>
        <Stopped id="bases.stopped" scope={org.id} name="已停用的基地" unit="个" items={stopped}>{items => items.map(row)}</Stopped>
      </>}
    {creating && <BaseDrawer base={null} org={org} onClose={() => setCreating(false)} onSaved={stationId => openBase(stationId)} />}
  </section>
}

function row(base: Base) {
  return <li key={base.station_id} className="places-row">
    <div className="places-row__name">
      <button type="button" onClick={() => openBase(base.station_id)}>{base.name}</button>
      <span>{baseAddress(base)}</span>
    </div>
    <span className="places-row__count ds-num">{`${base.pond_count} 口塘 · ${base.field_count} 块地`}</span>
    <span className="places-row__state">{base.status !== 'ACTIVE' ? <Pill>已停用</Pill> : base.boxes && <Boxes {...base.boxes} />}</span>
    <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m9 6 6 6-6 6" /></svg>
  </li>
}

function Boxes({ total, attention }: { total: number; attention: number }) {
  if (!total) return <span className="places-muted">没有设备</span>
  return attention ? <Pill tone="crit">{`${attention} 台要处理`}</Pill> : <Pill tone="ok">正常</Pill>
}
