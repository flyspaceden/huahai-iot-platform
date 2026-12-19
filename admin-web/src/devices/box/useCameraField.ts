// 盒子页“相机”卡片取相机用哪块地：盒子在用的地块上就用那块，否则用基地第一块在用地块。
// 相机按基地登记，用基地里哪块地取到的盒子和相机都一样。只有塘、或看不到基地时为 null，不显示卡片。
import { useEffect, useState } from 'react'
import type { FarmClient } from '../../api/farm'
import { placesApi } from '../../places/places.api'
import type { BoxDetail } from '../devices.api'

export function useCameraField(client: FarmClient, org: string, detail: BoxDetail | null): string | null {
  const own = detail?.unit?.unit_type === 'FIELD' && detail.unit.status === 'ACTIVE' ? detail.unit.unit_id : null
  const stationId = own ? null : detail?.station.station_id ?? null
  const [found, setFound] = useState<{ stationId: string; unitId: string | null } | null>(null)
  useEffect(() => {
    if (!stationId) return
    let live = true
    placesApi.base(client, org, stationId).then(base => {
      const fields = base.units.filter(unit => unit.unit_type === 'FIELD' && unit.status === 'ACTIVE')
        .sort((a, b) => a.name.localeCompare(b.name, 'zh-CN', { numeric: true }) || (a.unit_id < b.unit_id ? -1 : 1))
      if (live) setFound({ stationId, unitId: fields[0]?.unit_id ?? null })
    }, () => { if (live) setFound({ stationId, unitId: null }) })
    return () => { live = false }
  }, [client, org, stationId])
  return own ?? (found && found.stationId === stationId ? found.unitId : null)
}
