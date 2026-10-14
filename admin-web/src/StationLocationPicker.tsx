import { useEffect, useMemo, useState } from 'react'
import { useMapViewport } from './MapViewport'
import { addressRegionCode, gcjToWgs, geometryRings, loadRegionMap, pointInRegion, validPosition, wgsToGcj, type LonLat, type RegionMap } from './stationLocation'
import type { Address } from './StationAddressFields'
import './station-location.css'

type LocationValues = Address & { latitude?: string; longitude?: string }
export default function StationLocationPicker({ value, onChange, disabled = false }: { value: LocationValues; disabled?: boolean; onChange: (position: { latitude: string; longitude: string }) => void }) {
  const code = addressRegionCode(value)
  const [state, setState] = useState<{ code: string; map?: RegionMap; error?: string }>({ code: '' })
  const [retry, setRetry] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setState({ code })
    if (code) void loadRegionMap(code, controller.signal).then(map => { if (!controller.signal.aborted) setState({ code, map }) }).catch(() => { if (!controller.signal.aborted) setState({ code, error: '区域图暂时无法读取，请重试或重新选择地区。' }) })
    return () => controller.abort()
  }, [code, retry])
  const map = state.code === code ? state.map : undefined
  const saved = value.latitude?.trim() && value.longitude?.trim() && validPosition(Number(value.longitude), Number(value.latitude))
  return <section className="station-location" aria-label="基地地图定位"><header><div><h3>地图定位</h3><p>选好省市区后，点击地图确定位置，系统自动记录坐标。</p></div><span className={saved ? 'is-selected' : ''}>{saved ? '已选位置 · 待核验' : '尚未选定位置'}</span></header>
    {!code ? <p role="status">先选择省市区，再定位基地。</p> : state.error ? <p role="alert">{state.error}<button type="button" onClick={() => setRetry(n => n + 1)}>重新读取区域图</button></p> : !map ? <p role="status">正在读取地址所在区域…</p> : <LocationMap key={code} map={map} value={value} onChange={onChange} disabled={disabled} />}
    <small>行政区示意图不含道路和门牌。可以先使用区域定位，之后核验实际基地位置；详细地址用于描述基地，不能据此判定基地边界。</small>
  </section>
}
function LocationMap({ map, value, onChange, disabled }: { map: RegionMap; value: LocationValues; disabled: boolean; onChange: (position: { latitude: string; longitude: string }) => void }) {
  const view = useMapViewport(600, 320)
  const [error, setError] = useState('')
  const geometry = useMemo(() => {
    const rings = geometryRings(map.geometry), points = rings.flat(), factor = Math.cos(map.center[1] * Math.PI / 180)
    const left = Math.min(...points.map(p => p[0])), right = Math.max(...points.map(p => p[0])), bottom = Math.min(...points.map(p => p[1])), top = Math.max(...points.map(p => p[1]))
    const scale = Math.min(540 / Math.max((right - left) * factor, .00001), 260 / Math.max(top - bottom, .00001))
    const project = ([lon, lat]: LonLat) => [300 + (lon - (left + right) / 2) * factor * scale, 160 - (lat - (bottom + top) / 2) * scale] as LonLat
    return { project, inverse: ([x, y]: LonLat) => [(left + right) / 2 + (x - 300) / factor / scale, (bottom + top) / 2 - (y - 160) / scale] as LonLat, path: rings.map(r => r.map((p, i) => `${i ? 'L' : 'M'}${project(p).join(' ')}`).join(' ') + 'Z').join(' ') }
  }, [map])
  const saved = value.latitude?.trim() && value.longitude?.trim() && validPosition(Number(value.longitude), Number(value.latitude))
  const selected = saved ? wgsToGcj([Number(value.longitude), Number(value.latitude)]) : null
  const choose = (point: LonLat) => {
    if (disabled) return
    if (!pointInRegion(point, map.geometry)) { setError('请在所选地区范围内选择位置。'); return }
    const [lon, lat] = gcjToWgs(point)
    setError(''); onChange({ latitude: lat.toFixed(6), longitude: lon.toFixed(6) })
  }
  const pin = selected ? geometry.project(selected) : null
  return <><div className="station-location-toolbar"><strong>{map.name}</strong><button type="button" onClick={() => choose(map.center)}>使用区域定位（待核验）</button><button type="button" aria-label="缩小定位地图" onClick={() => view.zoomBy(.7)}>−</button><button type="button" aria-label="放大定位地图" onClick={() => view.zoomBy(1.4)}>＋</button><button type="button" onClick={view.reset}>全貌</button></div>
    <svg ref={view.svg} viewBox={view.viewBox} {...view.pointerEvents} role="application" aria-label="点击选择基地位置" aria-disabled={disabled} tabIndex={disabled ? -1 : 0} onClick={event => {
      if (disabled || view.gestured.current) return
      const matrix = event.currentTarget.getScreenCTM?.()
      if (!matrix || typeof DOMPoint === 'undefined') return
      const p = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse())
      choose(geometry.inverse([p.x, p.y]))
    }} onKeyDown={event => { if (disabled) return; if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Enter'].includes(event.key)) return; event.preventDefault(); const p: LonLat = [...(selected ?? map.center)]; if (event.key === 'ArrowLeft') p[0] -= .001; if (event.key === 'ArrowRight') p[0] += .001; if (event.key === 'ArrowUp') p[1] += .001; if (event.key === 'ArrowDown') p[1] -= .001; choose(p) }}><path d={geometry.path} fillRule="evenodd" className="station-location-boundary" vectorEffect="non-scaling-stroke" />{pin && <g className="station-location-pin" transform={`translate(${pin.join(' ')})`}><circle r={7 / view.zoom} vectorEffect="non-scaling-stroke" /><title>已选择的基地位置 · 待核验</title></g>}</svg>
    <p className="station-location-help">拖动／滚轮缩放，点击落点；键盘方向键可调整，回车选择区域参考点。<a href="https://datav.aliyun.com/portal/school/atlas/area_selector" target="_blank" rel="noopener noreferrer">区域图来源：DataV.GeoAtlas</a></p>{error && <p role="alert">{error}</p>}</>
}
