import { useRef, type PointerEvent } from 'react'
import { cornerMonitoring, monitoringSize, moveMonitoring, type RangeCorner, type RemoteMonitoring } from './remoteMonitoring'
import { gcjToWgs, wgsToGcj, type LonLat } from './stationLocation'

type Projection = { project: (point: LonLat) => LonLat; inverse: (point: LonLat) => LonLat }
export default function RemoteRangeOverlay({ value, onChange, geometry, zoom, longitude, latitude, disabled }: {
  value: RemoteMonitoring; onChange: (value: RemoteMonitoring) => void; geometry: Projection; zoom: number;
  longitude: number; latitude: number; disabled: boolean;
}) {
  const drag=useRef<{pointer: number; corner?:RangeCorner; start:LonLat; original:RemoteMonitoring}|null>(null)
  const [w,s,e,n]=value.bbox_wgs84
  const point=(p:LonLat)=>geometry.project(wgsToGcj(p))
  const sw=point([w,s]),ne=point([e,n])
  const eventPoint=(event:PointerEvent<SVGGElement>)=>{
    const matrix=event.currentTarget.ownerSVGElement?.getScreenCTM?.()
    if(!matrix||typeof DOMPoint==='undefined')return null
    const p=new DOMPoint(event.clientX,event.clientY).matrixTransform(matrix.inverse())
    return gcjToWgs(geometry.inverse([p.x,p.y]))
  }
  const start=(event:PointerEvent<SVGGElement>,corner?:RangeCorner)=>{
    event.stopPropagation();if(disabled||event.button!==0)return
    const p=eventPoint(event);if(!p)return
    event.preventDefault();event.currentTarget.setPointerCapture?.(event.pointerId)
    drag.current={pointer:event.pointerId,corner,start:p,original:value}
  }
  const move=(event:PointerEvent<SVGGElement>)=>{
    event.stopPropagation();const active=drag.current
    if(disabled||!active||active.pointer!==event.pointerId)return
    const p=eventPoint(event);if(!p)return
    onChange(active.corner ? cornerMonitoring(active.original,active.corner,p[0],p[1],longitude,latitude) : moveMonitoring(active.original,p[0]-active.start[0],p[1]-active.start[1],longitude,latitude))
  }
  const end=(event:PointerEvent<SVGGElement>)=>{event.stopPropagation();drag.current=null}
  const keyboard=(event:React.KeyboardEvent<SVGGElement>,corner?:RangeCorner)=>{
    if(disabled||!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(event.key))return
    event.preventDefault();event.stopPropagation()
    const dx=(e-w)*(event.shiftKey ? .2 : .05),dy=(n-s)*(event.shiftKey ? .2 : .05)
    const x=event.key==='ArrowLeft'?-dx:event.key==='ArrowRight'?dx:0,y=event.key==='ArrowDown'?-dy:event.key==='ArrowUp'?dy:0
    if(!corner){onChange(moveMonitoring(value,x,y,longitude,latitude));return}
    onChange(cornerMonitoring(value,corner,(corner.includes('w')?w:e)+x,(corner.includes('s')?s:n)+y,longitude,latitude))
  }
  const [width,height]=monitoringSize(value)
  return <g onClick={event=>event.stopPropagation()} className="station-monitor-overlay">
    <g role="button" tabIndex={disabled?-1:0} aria-disabled={disabled} aria-label={`移动遥感监测范围，${width.toFixed(1)}乘${height.toFixed(1)}公里，方向键调整`} onPointerDown={event=>start(event)} onPointerMove={move} onPointerUp={end} onPointerCancel={end} onLostPointerCapture={end} onKeyDown={event=>keyboard(event)}><rect x={Math.min(sw[0],ne[0])} y={Math.min(sw[1],ne[1])} width={Math.abs(ne[0]-sw[0])} height={Math.abs(ne[1]-sw[1])} className="station-monitor-range" vectorEffect="non-scaling-stroke"/></g>
    {(['sw','se','ne','nw'] as RangeCorner[]).map(corner=>{const p=point([corner.includes('w')?w:e,corner.includes('s')?s:n]);return <g key={corner} transform={`translate(${p.join(' ')})`} role="button" tabIndex={disabled?-1:0} aria-disabled={disabled} aria-label={`调整监测范围${{sw:'西南',se:'东南',ne:'东北',nw:'西北'}[corner]}角，方向键调整`} onPointerDown={event=>start(event,corner)} onPointerMove={move} onPointerUp={end} onPointerCancel={end} onLostPointerCapture={end} onKeyDown={event=>keyboard(event,corner)}><circle r={20/zoom} fill="transparent"/><circle r={5/zoom} className="station-monitor-handle" vectorEffect="non-scaling-stroke"/></g>})}
  </g>
}
