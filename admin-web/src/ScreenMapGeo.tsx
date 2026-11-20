import { uiError } from './uiError'
import { useEffect, useId, useMemo, useState } from 'react'
import mapAssetUrl from './assets/china-provinces.geojson?url'
import { clusterMapPoints, useMapViewport } from './MapViewport'
import './remote-sensing.css'
import type { RemoteArea } from './ScreenMap'

export type MappedStation = {
  organization_id?: string
  source_type?: string
  station_id: string
  station_name: string
  station_type?: string
  province?: string | null
  city?: string | null
  latitude?: number | null
  longitude?: number | null
  data_truth?: string
  slug?: string
  published_revision_id?: string | null
  screen_status?: string // 大屏配置状态，独立于基地档案状态。
}

type Point = [number, number]
type Geometry = { type: 'Polygon' | 'MultiPolygon'; coordinates: Point[][] | Point[][][] }
type Feature = { properties?: { name?: string }; geometry: Geometry }
const WIDTH = 800
const HEIGHT = 604
const PADDING = 20
const provinceKey = (name?: string | null) =>
  (name ?? '').replace(/壮族自治区|维吾尔自治区|回族自治区|特别行政区|自治区|省|市/g, '')
const hasCoordinates = (station: MappedStation) =>
  typeof station.latitude === 'number' && Number.isFinite(station.latitude) &&
  typeof station.longitude === 'number' && Number.isFinite(station.longitude) &&
  station.latitude >= -90 && station.latitude <= 90 &&
  station.longitude >= -180 && station.longitude <= 180
const truthText = (value?: string) => ({ TEST_ONLY: '仅测试数据', FIELD_VERIFIED: '现场来源已核验', FIELD_UNVERIFIED: '现场来源待核验' } as Record<string, string>)[value ?? ''] ?? '数据来源待核验'
const geometryPoints = (geometry: Geometry): Point[] =>
  geometry.type === 'Polygon'
    ? (geometry.coordinates as Point[][]).flat()
    : (geometry.coordinates as Point[][][]).flat(2)

function mapGeometry(geometry: Geometry, project: (point: Point) => Point) {
  const ring = (points: Point[]) => points.map((point, index) => {
    const [x, y] = project(point)
    return `${index ? 'L' : 'M'}${x.toFixed(2)} ${y.toFixed(2)}`
  }).join(' ') + ' Z'
  return geometry.type === 'Polygon'
    ? (geometry.coordinates as Point[][]).map(ring).join(' ')
    : (geometry.coordinates as Point[][][]).flatMap(polygon => polygon.map(ring)).join(' ')
}

function geography(features: Feature[]) {
  const points = features.flatMap(feature => geometryPoints(feature.geometry))
  if (!points.length) return null
  const meanLatitude = points.reduce((sum, point) => sum + point[1], 0) / points.length
  const longitudeFactor = Math.cos(meanLatitude * Math.PI / 180)
  let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity
  for (const [longitude, latitude] of points) {
    const x = longitude * longitudeFactor, y = -latitude
    minX = Math.min(minX, x); maxX = Math.max(maxX, x)
    minY = Math.min(minY, y); maxY = Math.max(maxY, y)
  }
  const scale = Math.min((WIDTH - PADDING * 2) / Math.max(maxX - minX, .0001), (HEIGHT - PADDING * 2) / Math.max(maxY - minY, .0001))
  const offsetX = (WIDTH - (maxX - minX) * scale) / 2
  const offsetY = (HEIGHT - (maxY - minY) * scale) / 2
  const project = ([longitude, latitude]: Point): Point => [
    offsetX + (longitude * longitudeFactor - minX) * scale,
    offsetY + (-latitude - minY) * scale,
  ]
  return { project, paths: features.map(feature => ({
    name: feature.properties?.name ?? '行政区划',
    d: mapGeometry(feature.geometry, project),
    points: geometryPoints(feature.geometry).map(project),
  })) }
}

export default function ScreenMap({ stations, scope, selectedStationId, onSelect, onOpenRemote, remoteStationIds, remotePendingStationIds, remoteAreas = [], onOpenRemoteArea }: { stations: MappedStation[]; scope: 'platform' | 'company' | 'base'; selectedStationId?: string; onSelect?: (id: string) => void; onOpenRemote?: (id: string) => void; remoteStationIds?: Set<string>; remotePendingStationIds?: Set<string>; remoteAreas?: RemoteArea[]; onOpenRemoteArea?: (id: string) => void }) {
  const [features, setFeatures] = useState<Feature[]>([])
  const [error, setError] = useState('')
  const viewport = useMapViewport(WIDTH, HEIGHT, {allowFullViewPan:true})
  const [pickedIds, setPickedIds] = useState<string[]>([])
  const [internalId, setInternalId] = useState(stations[0]?.station_id ?? '')
  const selectedId = selectedStationId ?? internalId
  // 信息卡：全国视图展开；放大或拖动后自动收成右上角小标签（点开可再看），回到全国视图恢复展开
  const [cardOpen, setCardOpen] = useState<boolean | null>(null)
  const cardId = useId()
  useEffect(() => setCardOpen(null), [viewport.isDefault])
  // default：跟随版面（全国视图展开；矮屏大屏由 CSS 显示为小标签）；open/collapsed：用户点过，或放大拖动后自动收起
  const cardState = cardOpen === true ? 'open' : cardOpen === false || !viewport.isDefault ? 'collapsed' : 'default'
  useEffect(() => {
    const controller = new AbortController()
    void fetch(mapAssetUrl, { signal: controller.signal }).then(async response => {
      if (!response.ok) throw new Error('地图边界文件不可用')
      const data = await response.json() as { features?: Feature[] }
      if (!Array.isArray(data.features) || data.features.length < 34) throw new Error('地图边界文件不完整')
      setFeatures(data.features)
    }).catch(reason => { if (!controller.signal.aborted) setError(uiError(reason, '地图不可用')) })
    return () => controller.abort()
  }, [])
  useEffect(() => { if (selectedStationId === undefined && !stations.some(station => station.station_id === internalId)) setInternalId(stations[0]?.station_id ?? '') }, [stations, internalId, selectedStationId])
  const select = (id: string) => { if (selectedStationId === undefined) setInternalId(id); setPickedIds([]); onSelect?.(id); onOpenRemote?.(id) }
  const selected = stations.find(station => station.station_id === selectedId) ?? stations[0]
  const map = useMemo(() => geography(features), [features])
  const regions = new Set(stations.map(station => provinceKey(station.province)).filter(Boolean))
  const rect = viewport.svg.current?.getBoundingClientRect()
  // 4K 大屏按 CSS zoom 等比放大；点位大小与聚合半径按放大前的 CSS 像素计算，与 1920 下观感一致
  const cssZoom = (viewport.svg.current as (SVGSVGElement & { currentCSSZoom?: number }) | null)?.currentCSSZoom || 1
  const pixelScale = Math.min((rect?.width || 600 * cssZoom) / WIDTH, (rect?.height || 453 * cssZoom) / HEIGHT) / cssZoom * viewport.zoom
  const points = map ? stations.filter(hasCoordinates).map(station => { const [x, y] = map.project([station.longitude!, station.latitude!]); return { x, y, station } }) : []
  const groups = clusterMapPoints(points, 22 / pixelScale)
  const picked = stations.filter(station => pickedIds.includes(station.station_id))
  const unlocated = stations.filter(station => !hasCoordinates(station)).length
  const title = scope === 'platform' ? '当前页 · 全国授权基地' : scope === 'company' ? '当前页 · 本公司授权基地' : '本基地位置'
  return <div className={`screen-map screen-map--${scope}`} data-card={cardState}>
    <div className="screen-map-stage">
      {error ? <p role="status">{error}，右侧基地列表仍可使用。</p> : !map ? <p role="status">正在加载地图…</p> :
        <svg ref={viewport.svg} className="rs-national-map" viewBox={viewport.viewBox} {...viewport.pointerEvents} preserveAspectRatio="xMidYMid meet" role="img" aria-label={`${title}行政区划地图；仅标记有档案坐标的授权基地`}>
          <title>{title}</title>
          <desc>黄色表示当前选中基地或所在省份；其他点仅为授权基地档案坐标。没有坐标时不放置虚构点位。</desc>
          {map.paths.map(path => <path key={path.name} d={path.d} className={['screen-map-region', regions.has(provinceKey(path.name)) ? 'is-authorized' : '', selected && provinceKey(path.name) === provinceKey(selected.province) ? 'is-selected' : ''].filter(Boolean).join(' ')} vectorEffect="non-scaling-stroke" />)}
          {groups.map(group => {
            if (group.length > 1) {
              const x = group.reduce((sum, point) => sum + point.x, 0) / group.length, y = group.reduce((sum, point) => sum + point.y, 0) / group.length
              const open = () => { viewport.focus(group); setPickedIds(group.map(point => point.station.station_id)) }
              return <g key={group.map(point => point.station.station_id).join(',')} className="rs-map-cluster" role="button" tabIndex={0} aria-label={`放大并选择此处 ${group.length} 个授权基地`} onClick={() => { if (!viewport.gestured.current) open() }} onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); open() } }}><circle cx={x} cy={y} r={15 / pixelScale} vectorEffect="non-scaling-stroke" /><text x={x} y={y} textAnchor="middle" dominantBaseline="central" fontSize={13 / pixelScale}>{group.length}</text><title>{group.length} 个基地 · 点击局部放大与选择</title></g>
            }
            const { x, y, station } = group[0]
            return <g key={station.station_id} className={`screen-map-marker ${station.data_truth === 'TEST_ONLY' ? 'is-test' : station.data_truth === 'FIELD_VERIFIED' ? 'is-verified' : 'is-unverified'} ${station.station_id === selected?.station_id ? 'is-selected' : ''}`} role="button" tabIndex={0} aria-label={`查看${station.station_name}位置档案`} onClick={() => { if (!viewport.gestured.current) select(station.station_id) }} onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); select(station.station_id) } }}>
              {remoteStationIds?.has(station.station_id) && <circle className="rs-remote-ring" cx={x} cy={y} r={13 / pixelScale} vectorEffect="non-scaling-stroke" />}
              <circle cx={x} cy={y} r={(station.station_id === selected?.station_id ? 7 : 5) / pixelScale} vectorEffect="non-scaling-stroke" /><title>{station.station_name} · 档案坐标，精度待核验</title>
            </g>
          })}
          {remoteAreas.map(area => { const [left, bottom, right, top] = area.bbox_wgs84, [x, y] = map.project([(left+right)/2, (bottom+top)/2]), r = 8/pixelScale
            return <g key={area.dataset_id} className="rs-map-area" role="button" tabIndex={0} aria-label={`查看${area.name}区域遥感`} onClick={() => { if (!viewport.gestured.current) onOpenRemoteArea?.(area.dataset_id) }} onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onOpenRemoteArea?.(area.dataset_id) } }}><path d={`M${x},${y-r} L${x+r},${y} L${x},${y+r} L${x-r},${y} Z`} vectorEffect="non-scaling-stroke" /><title>{area.name} · 未绑定基地的区域样区</title></g>
          })}
        </svg>}
      {picked.length > 0 && <div className="rs-base-picker" role="region" aria-label="重叠基地选择"><header><strong>选择基地 <small>{picked.length} 个授权点位</small></strong><button onClick={() => setPickedIds([])} aria-label="收起重叠基地列表">×</button></header><p>已局部放大；相同坐标仍可逐个选择。</p>{picked.map(station => <button key={station.station_id} onClick={() => select(station.station_id)}><strong>{station.station_name}</strong><small>{[station.province, station.city].filter(Boolean).join(' · ')}{remoteStationIds?.has(station.station_id) ? ' · 真实遥感可查看' : remotePendingStationIds?.has(station.station_id) ? ' · 遥感任务已接入' : ' · 遥感未接入'}</small></button>)}</div>}
      {map&&<div className="screen-map-zoom-controls" aria-label="地图缩放"><button type="button" disabled={viewport.zoom<=1} onClick={()=>viewport.zoomBy(.7)} aria-label="缩小地图">−</button><button type="button" disabled={viewport.zoom>=256} onClick={()=>viewport.zoomBy(1.4)} aria-label="放大地图">＋</button><button type="button" disabled={viewport.isDefault} onClick={()=>{viewport.reset();setPickedIds([])}} aria-label="重置地图缩放">返回全国</button></div>}
      <div className="screen-map-caption">{selected ? `当前：${selected.station_name} · 黄色${hasCoordinates(selected) ? '点位' : '省份'}高亮` : '请选择基地'}</div>
    </div>
    <button type="button" className="screen-map-detail-chip" aria-expanded={false} aria-controls={cardId} aria-label={`展开基地信息：${selected?.station_name ?? '暂无授权基地'}`} title={selected?.station_name} onClick={() => setCardOpen(true)}><span>{selected?.station_name ?? '基地信息'}</span><small aria-hidden="true">展开</small></button>
    <div className="screen-map-detail" id={cardId}>
      <p className="screen-map-scope">{title} <strong>{stations.length}</strong></p>
      {selected && onOpenRemote && <button className="rs-open-remote" type="button" onClick={() => onOpenRemote(selected.station_id)}>查看基地遥感</button>}
      {selected ? <><h3>{selected.station_name}</h3><p>{[selected.province, selected.city].filter(Boolean).join(' · ') || '地区未登记'}</p><p>{truthText(selected.data_truth)}</p><p>{hasCoordinates(selected) ? '有档案坐标，尚未核实是否为基地精确位置' : '仅显示行政区域，基地坐标未登记'}</p>{selected.slug && selected.published_revision_id && scope !== 'base' && <a href={`/screens/base/${encodeURIComponent(selected.slug)}`}>打开基地大屏 →</a>}</> : <p>暂无授权基地</p>}
      {scope !== 'base' && <div className="screen-map-list" aria-label="地图基地列表">{stations.map(station => <button key={station.station_id} type="button" aria-pressed={station.station_id === selected?.station_id} onClick={() => select(station.station_id)}>{station.station_name}<small>{[station.province, station.city].filter(Boolean).join(' · ') || '地区未登记'}{!hasCoordinates(station) && ' · 待定位'}</small></button>)}</div>}
      {/* 单基地大屏上一行“仅显示行政区域，基地坐标未登记”已说明，不再重复一条计数说明（卡片高度有限） */}
      {unlocated > 0 && scope !== 'base' && <p className="screen-map-note">{unlocated} 个基地未登记坐标，未在地图上放置点位。</p>}
      <button type="button" className="screen-map-detail-collapse" aria-expanded={true} aria-controls={cardId} onClick={() => setCardOpen(false)}>收起信息卡</button>
    </div>
  </div>
}
