import { useEffect, useMemo, useState } from 'react'
import mapAssetUrl from './assets/china-provinces.geojson?url'

export type MappedStation = {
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

export default function ScreenMap({ stations, scope, selectedStationId, onSelect }: { stations: MappedStation[]; scope: 'platform' | 'company' | 'base'; selectedStationId?: string; onSelect?: (id: string) => void }) {
  const [features, setFeatures] = useState<Feature[]>([])
  const [error, setError] = useState('')
  const [zoom, setZoom] = useState(1)
  const [internalId, setInternalId] = useState(stations[0]?.station_id ?? '')
  const selectedId = selectedStationId ?? internalId
  useEffect(() => {
    const controller = new AbortController()
    void fetch(mapAssetUrl, { signal: controller.signal }).then(async response => {
      if (!response.ok) throw new Error('地图边界文件不可用')
      const data = await response.json() as { features?: Feature[] }
      if (!Array.isArray(data.features) || data.features.length < 34) throw new Error('地图边界文件不完整')
      setFeatures(data.features)
    }).catch(reason => { if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : '地图不可用') })
    return () => controller.abort()
  }, [])
  useEffect(() => { if (selectedStationId === undefined && !stations.some(station => station.station_id === internalId)) setInternalId(stations[0]?.station_id ?? '') }, [stations, internalId, selectedStationId])
  const select = (id: string) => { if (selectedStationId === undefined) setInternalId(id); onSelect?.(id) }
  const selected = stations.find(station => station.station_id === selectedId) ?? stations[0]
  const map = useMemo(() => geography(features), [features])
  const regions = new Set(stations.map(station => provinceKey(station.province)).filter(Boolean))
  const focusPoints = map?.paths.filter(path => regions.has(provinceKey(path.name))).flatMap(path => path.points) ?? []
  const viewBox = (() => {
    if (scope !== 'company' || !focusPoints.length) return `0 0 ${WIDTH} ${HEIGHT}`
    let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity
    for (const [x, y] of focusPoints) { x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y) }
    const width = Math.max(120, x1 - x0), height = Math.max(110, y1 - y0)
    const pad = .26
    return `${(x0 - width * pad).toFixed(1)} ${(y0 - height * pad).toFixed(1)} ${(width * (1 + pad * 2)).toFixed(1)} ${(height * (1 + pad * 2)).toFixed(1)}`
  })()
  const [viewX, viewY, viewWidth, viewHeight] = viewBox.split(' ').map(Number)
  const zoomedViewBox = `${(viewX + viewWidth * (1 - 1 / zoom) / 2).toFixed(1)} ${(viewY + viewHeight * (1 - 1 / zoom) / 2).toFixed(1)} ${(viewWidth / zoom).toFixed(1)} ${(viewHeight / zoom).toFixed(1)}`
  const unlocated = stations.filter(station => !hasCoordinates(station)).length
  const title = scope === 'platform' ? '当前页 · 全国授权基地' : scope === 'company' ? '当前页 · 本公司授权基地' : '本基地位置'
  return <div className={`screen-map screen-map--${scope}`}>
    <div className="screen-map-stage">
      {error ? <p role="status">{error}，右侧基地列表仍可使用。</p> : !map ? <p role="status">正在加载地图…</p> :
        <svg viewBox={zoomedViewBox} preserveAspectRatio="xMidYMid meet" role="img" aria-label={`${title}行政区划地图；仅标记有档案坐标的授权基地`}>
          <title>{title}</title>
          <desc>高亮当前账号可见基地所在省份；没有档案坐标的基地不放置虚构点位。</desc>
          {map.paths.map(path => <path key={path.name} d={path.d} className={regions.has(provinceKey(path.name)) ? 'screen-map-region is-authorized' : 'screen-map-region'} vectorEffect="non-scaling-stroke" />)}
          {stations.filter(hasCoordinates).map(station => {
            const [x, y] = map.project([station.longitude!, station.latitude!])
            return <g key={station.station_id} className={`screen-map-marker ${station.data_truth === 'TEST_ONLY' ? 'is-test' : station.data_truth === 'FIELD_VERIFIED' ? 'is-verified' : 'is-unverified'} ${station.station_id === selected?.station_id ? 'is-selected' : ''}`} role="button" tabIndex={0} aria-label={`查看${station.station_name}位置档案`} onClick={() => select(station.station_id)} onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); select(station.station_id) } }}>
              <circle cx={x} cy={y} r={station.station_id === selected?.station_id ? 7 : 5} /><title>{station.station_name} · 档案坐标，精度待核验</title>
            </g>
          })}
        </svg>}
      {map&&<div className="screen-map-zoom-controls" aria-label="地图缩放"><button type="button" disabled={zoom<=1} onClick={()=>setZoom(value=>Math.max(1,Number((value/1.4).toFixed(2))))} aria-label="缩小地图">−</button><button type="button" disabled={zoom>=4} onClick={()=>setZoom(value=>Math.min(4,Number((value*1.4).toFixed(2))))} aria-label="放大地图">＋</button><button type="button" disabled={zoom===1} onClick={()=>setZoom(1)} aria-label="重置地图缩放">重置</button></div>}
      <div className="screen-map-caption">{scope === 'base' ? '全国底图 · 仅本基地信息' : '省级行政区划 · 档案坐标精度待核验'}</div>
    </div>
    <div className="screen-map-detail">
      <p className="screen-map-scope">{title} <strong>{stations.length}</strong></p>
      {selected ? <><h3>{selected.station_name}</h3><p>{[selected.province, selected.city].filter(Boolean).join(' · ') || '地区未登记'}</p><p>{truthText(selected.data_truth)}</p><p>{hasCoordinates(selected) ? '有档案坐标，尚未核实是否为基地精确位置' : '仅显示行政区域，基地坐标未登记'}</p>{selected.slug && selected.published_revision_id && scope !== 'base' && <a href={`/screens/base/${encodeURIComponent(selected.slug)}`}>打开基地大屏 →</a>}</> : <p>暂无授权基地</p>}
      {scope !== 'base' && <div className="screen-map-list" aria-label="地图基地列表">{stations.map(station => <button key={station.station_id} type="button" aria-pressed={station.station_id === selected?.station_id} onClick={() => select(station.station_id)}>{station.station_name}<small>{[station.province, station.city].filter(Boolean).join(' · ') || '地区未登记'}{!hasCoordinates(station) && ' · 待定位'}</small></button>)}</div>}
      {unlocated > 0 && <p className="screen-map-note">{unlocated} 个基地未登记坐标，未在地图上放置点位。</p>}
    </div>
  </div>
}
