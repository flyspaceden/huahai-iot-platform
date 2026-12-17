// 放在哪：按基地列出在用的塘和地块。只有一个基地时直接展开，多个时点开再读。
import { useEffect, useState } from 'react'
import type { AdminPond } from '../../AdminPondContext'
import type { FarmClient } from '../../api/farm'
import { Button, EmptyState, ErrorState, Loading } from '../../design'
import { notFound, placesApi, type Base, type BaseDetail, type Unit } from '../../places/places.api'
import type { Station } from '../../types'
import './install.css'

/** 装在哪口塘、哪块地；形状就是塘上下文要的。 */
export type InstallPlace = { unit: AdminPond; station: Pick<Station, 'id' | 'code' | 'name' | 'organizationId' | 'status'> }
export const placeName = ({ unit }: InstallPlace) => unit.name || unit.code || (unit.unit_type === 'FIELD' ? '地块' : '塘')

const placeOf = (org: string, base: BaseDetail, unit: Unit): InstallPlace => ({
  unit: { unit_id: unit.unit_id, station_id: base.station_id, organization_id: org, code: unit.code, name: unit.name, status: unit.status, unit_type: unit.unit_type },
  station: { id: base.station_id, code: base.station_code, name: base.name, organizationId: org, status: base.status },
})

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

/** stationId：先展开这个基地；within：只列这个基地。 */
export function PickPlace({ client, org, stationId, within = false, onPick }: { client: FarmClient; org: string; stationId?: string | null; within?: boolean; onPick: (place: InstallPlace) => void }) {
  const [bases, setBases] = useState<Base[] | null>(null), [failed, setFailed] = useState(false), [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let live = true
    setFailed(false)
    placesApi.bases(client, org).then(
      result => { if (live) setBases(result.items.filter(base => base.status === 'ACTIVE' && base.pond_count + base.field_count > 0 && (!within || base.station_id === stationId))) },
      () => { if (live) setFailed(true) },
    )
    return () => { live = false }
  }, [client, org, stationId, within, attempt])
  if (failed) return <ErrorState title="基地没有读出来" compact onRetry={() => setAttempt(value => value + 1)} />
  if (!bases) return <Loading compact />
  if (!bases.length) return <EmptyState title="还没有塘或地块" compact action={<a className="ds-btn ds-btn--primary" href={'/?' + new URLSearchParams({ workspace: 'stations', company_id: org })}><span className="ds-btn__label">去建塘或地块</span></a>} />
  return <div className="add-box-bases">{bases.map(base => <BaseUnits key={base.station_id} client={client} org={org} base={base} only={bases.length === 1} near={base.station_id === stationId} onPick={onPick} />)}</div>
}

function BaseUnits({ client, org, base, only, near, onPick }: { client: FarmClient; org: string; base: Base; only: boolean; near: boolean; onPick: (place: InstallPlace) => void }) {
  const [open, setOpen] = useState(only || near), [detail, setDetail] = useState<BaseDetail | null>(null), [failed, setFailed] = useState(false), [attempt, setAttempt] = useState(0)
  useEffect(() => {
    if (!open) return
    let live = true
    setFailed(false)
    placesApi.base(client, org, base.station_id).then(result => { if (live) setDetail(result) }, () => { if (live) setFailed(true) })
    return () => { live = false }
  }, [client, org, base.station_id, open, attempt])
  const units = detail?.units.filter(unit => unit.status === 'ACTIVE')
  return <section>
    {only ? <h2 className="add-box-base">{base.name}</h2>
      : <Button variant="text" aria-expanded={open} onClick={() => setOpen(value => !value)}>{base.name}</Button>}
    {open && (failed ? <ErrorState title="塘和地块没有读出来" compact onRetry={() => setAttempt(value => value + 1)} />
      : !detail || !units ? <Loading compact />
        : !units.length ? <p className="add-box-none">没有在用的塘或地块</p>
          : <ul className="add-box-units">{units.map(unit => <li key={unit.unit_id}>
            <button type="button" className="add-box-unit" onClick={() => onPick(placeOf(org, detail, unit))}>
              <b>{unit.name || unit.code}</b>{!!unit.boxes?.length && <span>已有盒子</span>}
            </button>
          </li>)}</ul>)}
  </section>
}
