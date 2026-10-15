import { lazy, Suspense, useEffect, useState } from 'react'
import type { MappedStation } from './ScreenMapGeo'

export type { MappedStation } from './ScreenMapGeo'

// Restore the existing map presentation; station metadata remains server-authorized.
export const geographicMapEnabled = true

const GeographicMap = geographicMapEnabled ? lazy(() => import('./ScreenMapGeo')) : null

const truthText = (value?: string) => ({
  TEST_ONLY: '仅测试数据',
  FIELD_VERIFIED: '现场来源已核验',
  FIELD_UNVERIFIED: '现场来源待核验',
} as Record<string, string>)[value ?? ''] ?? '数据来源待核验'
const hasCoordinates = (station: MappedStation) =>
  typeof station.latitude === 'number' && Number.isFinite(station.latitude) &&
  typeof station.longitude === 'number' && Number.isFinite(station.longitude) &&
  station.latitude >= -90 && station.latitude <= 90 &&
  station.longitude >= -180 && station.longitude <= 180
const provinceKey = (name: string) =>
  name.replace(/壮族自治区|维吾尔自治区|回族自治区|特别行政区|自治区|省|市/g, '')

export type RemoteArea = { dataset_id: string; name: string; bbox_wgs84: number[] }
type MapProps = { stations: MappedStation[]; scope: 'platform' | 'company' | 'base'; selectedStationId?: string; onSelect?: (id: string) => void; onOpenRemote?: (id: string) => void; remoteStationIds?: Set<string>; remotePendingStationIds?: Set<string>; remoteAreas?: RemoteArea[]; onOpenRemoteArea?: (id: string) => void }

export function RegionDirectory({ stations, scope, selectedStationId, onSelect }: MapProps) {
  const [internalId, setInternalId] = useState(stations[0]?.station_id ?? '')
  const selectedId = selectedStationId ?? internalId
  useEffect(() => {
    if (selectedStationId === undefined && !stations.some(station => station.station_id === internalId)) setInternalId(stations[0]?.station_id ?? '')
  }, [stations, internalId, selectedStationId])
  const select = (id: string) => { if (selectedStationId === undefined) setInternalId(id); onSelect?.(id) }
  const selected = stations.find(station => station.station_id === selectedId) ?? stations[0]
  const provinces = [...stations.reduce((regions, station) => {
    const province = station.province?.trim()
    if (!province) return regions
    const key = provinceKey(province)
    const current = regions.get(key)
    regions.set(key, { label: current && current.label.length > province.length ? current.label : province, count: (current?.count ?? 0) + 1 })
    return regions
  }, new Map<string, { label: string; count: number }>()).values()].sort((a, b) => a.label.localeCompare(b.label, 'zh-CN'))
  const title = scope === 'platform' ? '当前页 · 全国授权基地' : scope === 'company' ? '当前页 · 本公司授权基地' : '本基地位置'
  return <div className={`screen-map screen-map--${scope} screen-map--region-directory`}>
    <div className="screen-map-stage screen-region-stage" role="group" aria-label="授权基地地区档案">
      {scope === 'base' ? <>
        <div className="screen-region-heading"><p className="screen-region-label">基地档案位置</p><h3>{[selected?.province, selected?.city].filter(Boolean).join(' · ') || '地区待登记'}</h3><p>当前显示基地登记的行政区域。</p></div>
        <p className="screen-region-foot">地图底图尚未公开启用；行政区域不能代表设备或基地的精确位置。</p>
      </> : <>
        <div className="screen-region-heading"><h3>授权基地覆盖省份</h3><p>仅统计当前页、当前账号可查看的基地。</p></div>
        <div className="screen-region-visual"><div className="screen-region-total"><strong>{provinces.length}</strong><span>个已登记省份</span></div><div className="screen-region-list">{provinces.length
          ? provinces.map(province => <span key={province.label}>{province.label}<strong>{province.count} 个基地</strong></span>)
          : <p>当前授权基地尚未登记省份。</p>}</div></div>
        <p className="screen-region-foot">地图底图尚未公开启用；地区信息不代表设备位置或现场核验。</p>
      </>}
    </div>
    <div className="screen-map-detail">
      <p className="screen-map-scope">{title} <strong>{stations.length}</strong></p>
      {selected ? <><h3>{selected.station_name}</h3><p>{[selected.province, selected.city].filter(Boolean).join(' · ') || '地区未登记'}</p><p>{truthText(selected.data_truth)}</p><p>{hasCoordinates(selected) ? '有档案坐标，尚未核实是否为基地精确位置' : '基地坐标未登记，不放置虚构点位'}</p>{selected.slug && selected.published_revision_id && scope !== 'base' && <a className="screen-map-primary-link" href={`/screens/base/${encodeURIComponent(selected.slug)}`}>打开当前基地大屏</a>}</> : <p>暂无授权基地</p>}
      {scope !== 'base' && <div className="screen-map-list" aria-label="地区基地列表">{stations.map(station => <div className="screen-map-list-row" key={station.station_id}><button type="button" aria-pressed={station.station_id === selected?.station_id} onClick={() => select(station.station_id)}>{station.station_name}<small>{[station.province, station.city].filter(Boolean).join(' · ') || '地区未登记'}</small></button>{station.slug && station.published_revision_id ? <a href={`/screens/base/${encodeURIComponent(station.slug)}`} aria-label={`打开${station.station_name}大屏`}>进入大屏</a> : <span>未发布</span>}</div>)}</div>}
    </div>
  </div>
}

export default function ScreenMap({ stations, scope, selectedStationId, onSelect, onOpenRemote, remoteStationIds, remotePendingStationIds, remoteAreas, onOpenRemoteArea }: MapProps) {
  return GeographicMap
    ? <Suspense fallback={<p role="status">正在加载授权基地地图…</p>}><GeographicMap stations={stations} scope={scope} selectedStationId={selectedStationId} onSelect={onSelect} onOpenRemote={onOpenRemote} remoteStationIds={remoteStationIds} remotePendingStationIds={remotePendingStationIds} remoteAreas={remoteAreas} onOpenRemoteArea={onOpenRemoteArea} /></Suspense>
    : <RegionDirectory stations={stations} scope={scope} selectedStationId={selectedStationId} onSelect={onSelect} />
}
