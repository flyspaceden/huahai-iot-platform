// 放在哪：按基地列出在用的塘和地块，最后一项是直接装在基地上。只有一个基地时直接展开，多个时点开再读；塘很多时能搜，搜的时候各基地都读出来找。
import { useEffect, useState } from 'react'
import type { AdminPond } from '../../AdminPondContext'
import type { FarmClient } from '../../api/farm'
import { Button, compareValues, EmptyState, ErrorState, Loading } from '../../design'
import { devicesApi } from '../devices.api'
import { notFound, placesApi, type Base, type BaseDetail, type Unit } from '../../places/places.api'
import type { Station } from '../../types'
import { MANY, matches, PickSearch } from '../PickList'
import './install.css'

/** 装在哪口塘、哪块地；形状就是塘上下文要的。 */
export type InstallPlace = { unit: AdminPond; station: Pick<Station, 'id' | 'code' | 'name' | 'organizationId' | 'status'> }
export const placeName = ({ unit }: InstallPlace) => unit.name || unit.code || (unit.unit_type === 'FIELD' ? '地块' : '塘')

const placeOf = (org: string, base: BaseDetail, unit: Unit): InstallPlace => ({
  unit: { unit_id: unit.unit_id, station_id: base.station_id, organization_id: org, code: unit.code, name: unit.name, status: unit.status, unit_type: unit.unit_type },
  station: { id: base.station_id, code: base.station_code, name: base.name, organizationId: org, status: base.status },
})

export const ON_BASE = '基地气象站'
/** 直接装在基地上，不在哪口塘里。 */
export const onBase = (place: InstallPlace) => place.unit.unit_type === 'STATION'
export async function basePlace(client: FarmClient, org: string, stationId: string): Promise<InstallPlace> {
  const [base, { unit_id }] = await Promise.all([placesApi.base(client, org, stationId), devicesApi.stationPlace(stationId)])
  return {
    unit: { unit_id, station_id: stationId, organization_id: org, code: null, name: ON_BASE, status: 'ACTIVE', unit_type: 'STATION' },
    station: { id: stationId, code: base.station_code, name: base.name, organizationId: org, status: base.status },
  }
}

/** 按编号找一口塘：先看说好的那个基地，没有再一个个找；找不到返回 null。 */
export async function findPlace(client: FarmClient, org: string, unitId: string, stationId?: string | null): Promise<InstallPlace | null> {
  const look = async (id: string) => {
    const base = await placesApi.base(client, org, id).catch(error => { if (notFound(error)) return null; throw error })
    const unit = base?.units.find(item => item.unit_id === unitId)
    return base && unit ? placeOf(org, base, unit) : null
  }
  const first = stationId ? await look(stationId) : null
  if (first) return first
  for (const base of (await placesApi.bases(client, org)).items) {
    const found = base.station_id === stationId ? null : await look(base.station_id)
    if (found) return found
  }
  return null
}

/** stationId：先展开这个基地；within：只列这个基地；onBase：可以选直接装在基地上（要管整个基地）。 */
export function PickPlace({ client, org, stationId, within = false, onPick, onBase }: { client: FarmClient; org: string; stationId?: string | null; within?: boolean; onPick: (place: InstallPlace) => void; onBase?: (stationId: string) => void }) {
  const [bases, setBases] = useState<Base[] | null>(null), [failed, setFailed] = useState(false), [attempt, setAttempt] = useState(0), [query, setQuery] = useState('')
  useEffect(() => {
    let live = true
    setFailed(false)
    placesApi.bases(client, org).then(
      result => { if (live) setBases(result.items.filter(base => base.status === 'ACTIVE' && (base.pond_count + base.field_count > 0 || !!onBase && base.whole_station) && (!within || base.station_id === stationId))) },
      () => { if (live) setFailed(true) },
    )
    return () => { live = false }
  }, [client, org, stationId, within, !onBase, attempt])
  if (failed) return <ErrorState title="基地没有读出来" compact onRetry={() => setAttempt(value => value + 1)} />
  if (!bases) return <Loading compact />
  if (!bases.length) return <EmptyState title="还没有塘或地块" compact action={<a className="ds-btn ds-btn--primary" href={'/?' + new URLSearchParams({ workspace: 'stations', company_id: org })}><span className="ds-btn__label">去建塘或地块</span></a>} />
  const all = <div className="add-box-bases">{bases.map(base => <BaseUnits key={base.station_id} client={client} org={org} base={base} query={query.trim()} only={bases.length === 1} near={base.station_id === stationId} onPick={onPick} onBase={onBase} />)}
    {query.trim() && <p role="status" className="add-box-none pick-list__none">没有找到</p>}</div>
  if (bases.length <= MANY && bases.reduce((sum, base) => sum + base.pond_count + base.field_count, 0) <= MANY) return all
  return <div className="pick-list"><PickSearch label={bases.length > 1 ? '塘、地块、基地' : '塘或地块'} value={query} onChange={setQuery} /><div className="pick-list__scroll">{all}</div></div>
}

function BaseUnits({ client, org, base, query, only, near, onPick, onBase }: { client: FarmClient; org: string; base: Base; query: string; only: boolean; near: boolean; onPick: (place: InstallPlace) => void; onBase?: (stationId: string) => void }) {
  const [picked, setOpen] = useState(only || near), open = picked || !!query, [detail, setDetail] = useState<BaseDetail | null>(null), [failed, setFailed] = useState(false), [attempt, setAttempt] = useState(0)
  useEffect(() => {
    if (!open) return
    let live = true
    setFailed(false)
    placesApi.base(client, org, base.station_id).then(result => { if (live) setDetail(result) }, () => { if (live) setFailed(true) })
    return () => { live = false }
  }, [client, org, base.station_id, open, attempt])
  // 搜的是基地名时，这个基地的全列
  const hit = (...texts: Array<string | null>) => !query || matches(query, [base.name, ...texts])
  const units = detail?.units.filter(unit => unit.status === 'ACTIVE' && hit(unit.name, unit.code)).sort((a, b) => compareValues(a.name || a.code, b.name || b.code, 'asc'))
  const canBase = !!onBase && !!detail?.whole_station && hit(ON_BASE)
  if (query && units && !failed && !units.length && !canBase) return null
  return <section>
    {only ? <h2 className="add-box-base">{base.name}</h2>
      : <Button variant="text" aria-expanded={open} disabled={!!query} onClick={() => setOpen(value => !value)}>{base.name}</Button>}
    {open && (failed ? <ErrorState title="塘和地块没有读出来" compact onRetry={() => setAttempt(value => value + 1)} />
      : !detail || !units ? <Loading compact />
        : !units.length && !canBase ? <p className="add-box-none">没有在用的塘或地块</p>
          : <ul className="add-box-units">{units.map(unit => <li key={unit.unit_id}>
            <button type="button" className="add-box-unit" onClick={() => onPick(placeOf(org, detail, unit))}>
              <b>{unit.name || unit.code}</b>{!!unit.boxes?.length && <span>已有盒子</span>}
            </button>
          </li>)}
            {canBase && <li><button type="button" className="add-box-unit" onClick={() => onBase(base.station_id)}><b>{ON_BASE}</b>{!!detail.station_boxes?.length && <span>已有盒子</span>}</button></li>}
          </ul>)}
  </section>
}
