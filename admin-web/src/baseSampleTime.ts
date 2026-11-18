import { useEffect, useState } from 'react'
import { useAdminPond } from './AdminPondContext'
import { FarmClient } from './api/farm'

export function sampleInstant(value: number | string | null | undefined): string | undefined {
  if (typeof value !== 'number' && (typeof value !== 'string' || !/(?:Z|[+-]\d{2}:\d{2})$/i.test(value))) return undefined
  try { return new Date(value).toISOString() } catch { return undefined }
}

export function baseSampleTime(value: number | string | null | undefined, timeZone?: string | null): string {
  const instant = sampleInstant(value)
  if (!instant || !timeZone || timeZone === 'UNKNOWN') return '时间待核对'
  try {
    const parts = new Intl.DateTimeFormat('zh-CN', { timeZone, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' }).formatToParts(new Date(instant))
    const p = Object.fromEntries(parts.map(part => [part.type, part.value]))
    return `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute}:${p.second}`
  } catch { return '时间待核对' }
}

function knownZone(value: unknown): string | null {
  if (typeof value !== 'string' || !value.trim() || value === 'UNKNOWN') return null
  try { new Intl.DateTimeFormat('zh-CN', { timeZone: value }).format(0); return value } catch { return null }
}

/** 只读当前授权基地的时区；缺失或无查看权限不影响采样和首次接通状态。 */
export function useBaseBusinessTimezone(): string | null {
  const pond = useAdminPond(), unit = pond?.unit
  const supplied = knownZone(unit && 'business_timezone' in unit ? unit.business_timezone : undefined)
  const organization = unit?.organization_id, station = unit?.station_id
  const key = JSON.stringify([organization, station, pond?.scopeKey])
  const [client] = useState(() => new FarmClient())
  const [state, setState] = useState<{ key: string; zone: string | null } | null>(null)
  useEffect(() => {
    if (supplied || !organization || !station) return
    let active = true
    const controller = new AbortController()
    void client.request<{ organization_id: string; station_id: string; business_timezone: string | null }>(client.organizationPath(organization, `/stations/${encodeURIComponent(station)}/settings`), 'GET', undefined, controller.signal)
      .then(value => { if (active) setState({ key, zone: value?.organization_id === organization && value.station_id === station ? knownZone(value.business_timezone) : null }) })
      .catch(() => { if (active) setState({ key, zone: null }) })
    return () => { active = false; controller.abort() }
  }, [client, organization, station, key, supplied])
  return supplied || (state?.key === key ? state.zone : null)
}
