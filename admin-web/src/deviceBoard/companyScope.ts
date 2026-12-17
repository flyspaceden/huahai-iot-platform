import { useEffect, useState } from 'react'
import { adminApi } from '../api'
import { readStationOptions } from '../api/http'

/** 外壳用：地址里只有基地、没有公司时，读出那个基地属于哪家；基地编号为空时不读。读不到就按平常的规则选公司。 */
export function useStationCompany(requested: string): { pending: boolean; companyId?: string } {
  const [read, setRead] = useState<{ stationId: string; companyId?: string } | null>(null)
  const stationId = adminApi.mode === 'api' ? requested : ''
  useEffect(() => {
    if (!stationId) return
    const controller = new AbortController()
    const done = (companyId?: string) => { if (!controller.signal.aborted) setRead({ stationId, companyId }) }
    // 已停用的基地也要找得到
    readStationOptions('station:read', controller.signal, true).then(rows => {
      const owner = rows.find(row => row.station_id === stationId)?.organization_id
      done(typeof owner === 'string' ? owner : undefined)
    }, () => done())
    return () => controller.abort()
  }, [stationId])
  const found = stationId && read?.stationId === stationId ? read : null
  return { pending: Boolean(stationId) && !found, companyId: found?.companyId }
}
