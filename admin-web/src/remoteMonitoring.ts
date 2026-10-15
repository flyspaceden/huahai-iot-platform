export type RemoteMonitoring = {
  enabled: boolean; bbox_wgs84: [number, number, number, number]; ownership_status: 'CONFIRMED' | 'UNCONFIRMED';
  revision?: number; updated_at?: string;
}
export type RangeCorner = 'sw' | 'se' | 'ne' | 'nw'
export function parseMonitoring(raw: unknown): RemoteMonitoring | undefined {
  if (!raw || typeof raw !== 'object') return undefined
  const value=raw as RemoteMonitoring
  return typeof value.enabled==='boolean' && ['CONFIRMED','UNCONFIRMED'].includes(value.ownership_status) && Array.isArray(value.bbox_wgs84) && value.bbox_wgs84.length===4 && value.bbox_wgs84.every(Number.isFinite) && Number.isInteger(value.revision) && Number(value.revision)>0 && Number.isFinite(Date.parse(value.updated_at??'')) ? value : undefined
}
const metre = 111320
export const monitoringRequest = (value: RemoteMonitoring) => ({ enabled: value.enabled, bbox_wgs84: value.bbox_wgs84, ownership_status: value.ownership_status })
export function defaultMonitoring(longitude: number, latitude: number): RemoteMonitoring {
  const dy = 1000 / metre, dx = dy / Math.cos(latitude * Math.PI / 180)
  return { enabled: true, bbox_wgs84: [longitude - dx, latitude - dy, longitude + dx, latitude + dy], ownership_status: 'UNCONFIRMED' }
}
export function monitoringSize(value: RemoteMonitoring) {
  const [w,s,e,n] = value.bbox_wgs84
  return [(e-w)*metre*Math.cos((s+n)*Math.PI/360)/1000, (n-s)*metre/1000] as const
}
export function validMonitoring(value: RemoteMonitoring, longitude: number, latitude: number) {
  const [w,s,e,n] = value.bbox_wgs84, [width,height] = monitoringSize(value)
  return value.bbox_wgs84.every(Number.isFinite) && w >= -180 && e <= 180 && s >= -55 && n <= 83 && w < e && s < n && w <= longitude && longitude <= e && s <= latitude && latitude <= n && width >= .199 && width <= 20.001 && height >= .199 && height <= 20.001
}
export function resizeMonitoring(value: RemoteMonitoring, width: number, height: number, longitude: number, latitude: number): RemoteMonitoring {
  const [w,s,e,n] = value.bbox_wgs84, dy = Math.max(.2,Math.min(20,height))*1000/metre
  const cy = Math.max(latitude-dy/2,Math.min(latitude+dy/2,(s+n)/2))
  const dx = Math.max(.2,Math.min(20,width))*1000/metre/Math.cos(cy*Math.PI/180)
  const cx = Math.max(longitude-dx/2,Math.min(longitude+dx/2,(w+e)/2))
  return {...value,bbox_wgs84:[Math.min(longitude,cx-dx/2),Math.min(latitude,cy-dy/2),Math.max(longitude,cx+dx/2),Math.max(latitude,cy+dy/2)],ownership_status:'UNCONFIRMED'}
}
export function moveMonitoring(value: RemoteMonitoring, dx: number, dy: number, longitude: number, latitude: number): RemoteMonitoring {
  const [w,s,e,n] = value.bbox_wgs84
  dy=Math.max(latitude-n,-55-s,Math.min(latitude-s,83-n,dy))
  const span=(e-w)*Math.cos((s+n)*Math.PI/360)/Math.cos((s+n+2*dy)*Math.PI/360)
  const center=Math.max(longitude-span/2,Math.min(longitude+span/2,(w+e)/2+dx))
  const next={...value,bbox_wgs84:[Math.min(longitude,center-span/2),Math.min(latitude,s+dy),Math.max(longitude,center+span/2),Math.max(latitude,n+dy)] as RemoteMonitoring['bbox_wgs84'],ownership_status:'UNCONFIRMED' as const}
  return validMonitoring(next,longitude,latitude) ? next : value
}
export function cornerMonitoring(value: RemoteMonitoring, corner: RangeCorner, longitude: number, latitude: number, baseLongitude: number, baseLatitude: number): RemoteMonitoring {
  const [w,s,e,n] = value.bbox_wgs84, latMin=200/metre, lonMin=latMin/Math.cos(baseLatitude*Math.PI/180)
  const bbox: RemoteMonitoring['bbox_wgs84'] = [corner.includes('w') ? Math.min(baseLongitude,e-lonMin,longitude) : w,
    corner.includes('s') ? Math.min(baseLatitude,n-latMin,latitude) : s,
    corner.includes('e') ? Math.max(baseLongitude,w+lonMin,longitude) : e,
    corner.includes('n') ? Math.max(baseLatitude,s+latMin,latitude) : n]
  const candidate={...value,bbox_wgs84:bbox,ownership_status:'UNCONFIRMED' as const}
  return validMonitoring(candidate,baseLongitude,baseLatitude) ? candidate : value
}
