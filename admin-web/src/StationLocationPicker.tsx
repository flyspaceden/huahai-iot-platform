import { useEffect, useMemo, useRef, useState } from 'react'
import { useMapViewport } from './MapViewport'
import { addressRegionCode, gcjToWgs, geometryRings, loadRegionMap, pointInRegion, regionCodes, regionReady, validPosition, wgsToGcj, type LonLat, type RegionMap } from './stationLocation'
import type { Address } from './StationAddressFields'
import RemoteRangeOverlay from './RemoteRangeOverlay'
import { defaultMonitoring, monitoringSize, resizeMonitoring, type RemoteMonitoring } from './remoteMonitoring'
import './station-location.css'

type LocationValues = Address & { latitude?: string; longitude?: string }
type MonitoringProps = { monitoring?: RemoteMonitoring; onMonitoringChange?: (value: RemoteMonitoring) => void; canConfirm?: boolean }
type Position = { latitude: string; longitude: string }
const positionOf = (point: LonLat): Position => { const [lon, lat] = gcjToWgs(point); return { latitude: lat.toFixed(6), longitude: lon.toFixed(6) } }
const AUTO_LIMIT_MS = 8_000
/**
 * autoCenter：地区选全后自动放在地区中心（onChange 的 auto 为 true），区、市、省的图依次试；一共最多等 8 秒；读不出来就不定位，不拦保存。
 * positionRequired：没有位置就不能保存，读不出来时不说“可以先保存”。
 * onLocating：正在自动定位时为 true。
 */
export default function StationLocationPicker({ value, onChange, disabled = false, autoCenter = false, positionRequired = false, onLocating, ...monitoring }: { value: LocationValues; disabled?: boolean; autoCenter?: boolean; positionRequired?: boolean; onLocating?: (busy: boolean) => void; onChange: (position: Position, auto?: boolean) => void } & MonitoringProps) {
  const code = autoCenter ? regionReady(value) ? regionCodes(value).join() : '' : addressRegionCode(value)
  const [state, setState] = useState<{ code: string; map?: RegionMap; error?: string }>({ code: '' })
  const [retry, setRetry] = useState(0)
  const latest = useRef({ value, onChange, onLocating })
  latest.current = { value, onChange, onLocating }
  useEffect(() => {
    const controller = new AbortController(), { signal } = controller
    setState({ code })
    const empty = () => !latest.current.value.latitude?.trim() || !latest.current.value.longitude?.trim()
    latest.current.onLocating?.(autoCenter && Boolean(code) && empty())
    const giveUp = () => {
      controller.abort()
      setState({ code, error: autoCenter ? '地图暂时读不出来' : '区域图暂时无法读取，请重试或重新选择地区。' })
      latest.current.onLocating?.(false)
    }
    const limit = autoCenter && code ? setTimeout(giveUp, AUTO_LIMIT_MS) : undefined
    if (code) void (async () => {
      for (const each of code.split(',')) {
        try {
          const map = await loadRegionMap(each, signal)
          if (signal.aborted) return
          clearTimeout(limit)
          setState({ code, map })
          if (autoCenter && empty()) latest.current.onChange(positionOf(map.center), true)
          latest.current.onLocating?.(false)
          return
        } catch { if (signal.aborted) return }
      }
      clearTimeout(limit)
      giveUp()
    })()
    return () => { clearTimeout(limit); controller.abort() }
  }, [code, retry, autoCenter])
  const map = state.code === code ? state.map : undefined
  const saved = value.latitude?.trim() && value.longitude?.trim() && validPosition(Number(value.longitude), Number(value.latitude))
  if (autoCenter) return !code ? null : <section className="station-location station-location--auto" aria-label="地图位置"><h3>地图位置</h3>
    {state.error && state.code === code ? <p role="alert">{state.error}{positionRequired ? '。' : '，可以先保存。'}<button type="button" disabled={disabled} onClick={() => setRetry(n => n + 1)}>重新读取</button></p> : !map ? <p role="status">正在读取地图…</p> : <LocationMap key={code} auto map={map} value={value} onChange={onChange} disabled={disabled} {...monitoring} />}
  </section>
  return <section className="station-location" aria-label="基地地图定位"><header><div><h3>地图定位</h3><p>选好省市区后，点击地图确定位置，系统自动记录坐标。</p></div><span className={saved ? 'is-selected' : ''}>{saved ? '已选位置 · 待核验' : '尚未选定位置'}</span></header>
    {!code ? <p role="status">先选择省市区，再定位基地。</p> : state.error ? <p role="alert">{state.error}<button type="button" disabled={disabled} onClick={() => setRetry(n => n + 1)}>重新读取区域图</button></p> : !map ? <p role="status">正在读取地址所在区域…</p> : <LocationMap key={code} map={map} value={value} onChange={onChange} disabled={disabled} {...monitoring} />}
    <details><summary>定位说明</summary><small>行政区示意图不含道路和门牌。可以先使用区域定位，之后核验实际基地位置；详细地址用于描述基地，不能据此判定基地边界。</small></details>
  </section>
}
function LocationMap({ auto = false, map, value, onChange, disabled, monitoring, onMonitoringChange, canConfirm }: { auto?: boolean; map: RegionMap; value: LocationValues; disabled: boolean; onChange: (position: Position) => void } & MonitoringProps) {
  const view = useMapViewport(600, 320)
  // 只调监测范围：位置不能改
  const fixed = auto && Boolean(onMonitoringChange)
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
    if (disabled || fixed) return
    if (!pointInRegion(point, map.geometry)) { setError('请在所选地区范围内选择位置。'); return }
    setError(''); onChange(positionOf(point))
  }
  const pin = selected ? geometry.project(selected) : null
  const focusMonitoring = () => {
    if (!monitoring) return
    const [w,s,e,n]=monitoring.bbox_wgs84
    view.focus([[w,s],[e,n]].map(point=>{const [x,y]=geometry.project(wgsToGcj(point as LonLat));return {x,y}}))
  }
  const hasMonitoring=Boolean(monitoring)
  useEffect(()=>{if(hasMonitoring)focusMonitoring()},[hasMonitoring,geometry])
  const size=monitoring ? monitoringSize(monitoring) : null
  return <><div className="station-location-toolbar"><strong>{map.name}</strong>{!auto && <button type="button" onClick={() => choose(map.center)}>使用区域定位（待核验）</button>}<button type="button" aria-label="缩小定位地图" onClick={() => view.zoomBy(.7)}>−</button><button type="button" aria-label="放大定位地图" onClick={() => view.zoomBy(1.4)}>＋</button><button type="button" onClick={view.reset}>全貌</button></div>
    {saved && onMonitoringChange && <div className="station-monitor-head"><strong>遥感监测范围</strong>{monitoring ? <button type="button" disabled={disabled} onClick={focusMonitoring}>查看范围</button> : <button type="button" disabled={disabled} onClick={()=>onMonitoringChange(defaultMonitoring(Number(value.longitude),Number(value.latitude)))}>设置监测范围</button>}</div>}
    <svg ref={view.svg} viewBox={view.viewBox} {...view.pointerEvents} role="application" aria-label="点击选择基地位置" aria-disabled={disabled} tabIndex={disabled ? -1 : 0} onClick={event => {
      if (disabled || view.gestured.current) return
      const matrix = event.currentTarget.getScreenCTM?.()
      if (!matrix || typeof DOMPoint === 'undefined') return
      const p = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse())
      choose(geometry.inverse([p.x, p.y]))
    }} onKeyDown={event => { if (disabled || event.target !== event.currentTarget) return; if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Enter'].includes(event.key)) return; event.preventDefault(); const p: LonLat = [...(selected ?? map.center)]; if (event.key === 'ArrowLeft') p[0] -= .001; if (event.key === 'ArrowRight') p[0] += .001; if (event.key === 'ArrowUp') p[1] += .001; if (event.key === 'ArrowDown') p[1] -= .001; choose(p) }}><path d={geometry.path} fillRule="evenodd" className="station-location-boundary" vectorEffect="non-scaling-stroke" />{monitoring && onMonitoringChange && saved && <RemoteRangeOverlay value={monitoring} onChange={onMonitoringChange} geometry={geometry} zoom={view.zoom} longitude={Number(value.longitude)} latitude={Number(value.latitude)} disabled={disabled}/>} {pin && <g className="station-location-pin" transform={`translate(${pin.join(' ')})`}><circle r={7 / view.zoom} vectorEffect="non-scaling-stroke" /><title>已选择的基地位置 · 待核验</title></g>}</svg>
    {monitoring && size && onMonitoringChange && saved && <div className="station-monitor-controls"><label><span>东西跨度 <strong>{size[0].toFixed(1)} 公里</strong></span><input aria-label="监测范围宽度（公里）" type="range" min="0.2" max="20" step="0.2" disabled={disabled} value={size[0].toFixed(1)} onChange={event=>onMonitoringChange(resizeMonitoring(monitoring,Number(event.target.value),size[1],Number(value.longitude),Number(value.latitude)))}/></label><label><span>南北跨度 <strong>{size[1].toFixed(1)} 公里</strong></span><input aria-label="监测范围高度（公里）" type="range" min="0.2" max="20" step="0.2" disabled={disabled} value={size[1].toFixed(1)} onChange={event=>onMonitoringChange(resizeMonitoring(monitoring,size[0],Number(event.target.value),Number(value.longitude),Number(value.latitude)))}/></label><div className="station-monitor-options"><label><input type="checkbox" disabled={disabled} checked={monitoring.enabled} onChange={event=>onMonitoringChange({...monitoring,enabled:event.target.checked})}/>保存后自动获取，每五天更新</label>{canConfirm ? <label><input type="checkbox" disabled={disabled} checked={monitoring.ownership_status==='CONFIRMED'} onChange={event=>onMonitoringChange({...monitoring,ownership_status:event.target.checked?'CONFIRMED':'UNCONFIRMED'})}/>已核实此范围归属本基地</label> : <span>{monitoring.ownership_status==='CONFIRMED'?'范围归属已确认':'归属待平台确认，结果仅管理员可见'}</span>}</div><small>拖动蓝色方框移动范围，拖动四角调整边界；也可用方向键。范围须包含基地位置。改范围后重新核验归属，不将邻近塘口自动归为本基地。</small></div>}
    <p className="station-location-help">{fixed ? '' : auto ? '点地图可以改位置。' : '拖动／滚轮缩放，点击落点；键盘方向键可调整，回车选择区域参考点。'}<a href="https://datav.aliyun.com/portal/school/atlas/area_selector" target="_blank" rel="noopener noreferrer">区域图来源：DataV.GeoAtlas</a></p>{error && <p role="alert">{error}</p>}</>
}
