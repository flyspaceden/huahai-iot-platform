import { cityChoices, districtChoices, normalizeArea, provinceKey, type Address } from './StationAddressFields'

export type LonLat = [number, number]
export type RegionGeometry = { type: 'Polygon'; coordinates: LonLat[][] } | { type: 'MultiPolygon'; coordinates: LonLat[][][] }
export type RegionMap = { code: string; name: string; center: LonLat; geometry: RegionGeometry }
export const validPosition = (longitude: unknown, latitude: unknown): boolean => typeof longitude === 'number' && typeof latitude === 'number' && Number.isFinite(longitude) && Number.isFinite(latitude) && Math.abs(longitude) <= 180 && Math.abs(latitude) <= 90
export function addressRegionCode(address: Address) {
  const district = districtChoices(address.province ?? '', address.city ?? '').find(r => normalizeArea(r.name) === normalizeArea(address.district))
  const city = cityChoices(address.province ?? '').find(r => normalizeArea(r.name) === normalizeArea(address.city))
  const code = district?.code || city?.code || provinceKey(address.province)
  return /^\d{2,6}$/.test(code) ? code.padEnd(6, '0') : ''
}
/** 地区选全了：选到区县，或这个城市下面没有区县可选。 */
export const regionReady = (address: Address) => Boolean(address.district?.trim() || address.city?.trim() && !districtChoices(address.province ?? '', address.city).length)
/** 依次可试的区域图：区县、市、省。 */
export const regionCodes = (address: Address) => [...new Set([address, { province: address.province, city: address.city }, { province: address.province }].map(addressRegionCode).filter(Boolean))]
export function geometryRings(geometry: RegionGeometry): LonLat[][] {
  return geometry.type === 'Polygon' ? geometry.coordinates : geometry.coordinates.flat()
}
export function pointInRegion(point: LonLat, geometry: RegionGeometry) {
  const ringContains = (ring: LonLat[]) => {
    let inside = false
    for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      const [x, y] = ring[i], [lastX, lastY] = ring[j]
      if ((y > point[1]) !== (lastY > point[1]) && point[0] < (lastX - x) * (point[1] - y) / (lastY - y) + x) inside = !inside
    }
    return inside
  }
  const polygons = geometry.type === 'Polygon' ? [geometry.coordinates] : geometry.coordinates
  return polygons.some(rings => ringContains(rings[0]) && !rings.slice(1).some(ringContains))
}
export async function loadRegionMap(code: string, signal: AbortSignal): Promise<RegionMap> {
  if (!/^\d{6}$/.test(code)) throw new Error('INVALID_REGION_CODE')
  // 公共区域图只发送行政区代码，禁止带管理会话、地址或基地坐标。
  const request = new AbortController()
  const abort = () => request.abort()
  signal.addEventListener('abort', abort, { once: true })
  if (signal.aborted) abort()
  const timer = setTimeout(abort, 8_000)
  try {
    const response = await fetch('https://geo.datav.aliyun.com/areas_v3/bound/' + code + '.json', { signal: request.signal, credentials: 'omit', redirect: 'error', referrerPolicy: 'no-referrer' })
    if (!response.ok) throw new Error('REGION_UNAVAILABLE')
    const raw = await response.text()
    if (new TextEncoder().encode(raw).byteLength > 2_000_000) throw new Error('REGION_TOO_LARGE')
    const data = JSON.parse(raw) as { features?: Array<{ properties: { adcode: number; name: string; center?: LonLat }; geometry: RegionGeometry }> }
    if (request.signal.aborted) throw new Error('REGION_REQUEST_ABORTED')
    const feature = data.features?.find(f => String(f.properties?.adcode) === code)
    if (!feature || typeof feature.properties.name !== 'string' || !['Polygon', 'MultiPolygon'].includes(feature.geometry?.type)) throw new Error('REGION_INVALID')
    const rings = geometryRings(feature.geometry)
    if (!rings.length || rings.some(r => r.length < 3 || r.some(p => !Array.isArray(p) || !validPosition(p[0], p[1])))) throw new Error('REGION_INVALID')
    const center = feature.properties.center
    if (!center || !validPosition(center[0], center[1]) || !pointInRegion(center, feature.geometry)) throw new Error('REGION_CENTER_INVALID')
    return { code, name: feature.properties.name, center, geometry: feature.geometry }
  } finally {
    clearTimeout(timer)
    signal.removeEventListener('abort', abort)
  }
}

// GCJ-02转换适配自MIT wandergis/coordtransform；许可证位于third-party/coordtransform-LICENSE.txt。
export function wgsToGcj([longitude, latitude]: LonLat): LonLat {
  if (!(longitude > 73.66 && longitude < 135.05 && latitude > 3.86 && latitude < 53.55)) return [longitude, latitude]
  const x = longitude - 105, y = latitude - 35, pi = Math.PI
  let dLat = -100 + 2 * x + 3 * y + .2 * y * y + .1 * x * y + .2 * Math.sqrt(Math.abs(x))
  let dLon = 300 + x + 2 * y + .1 * x * x + .1 * x * y + .1 * Math.sqrt(Math.abs(x))
  const common = (20 * Math.sin(6 * x * pi) + 20 * Math.sin(2 * x * pi)) * 2 / 3
  dLat += common + (20 * Math.sin(y * pi) + 40 * Math.sin(y / 3 * pi)) * 2 / 3 + (160 * Math.sin(y / 12 * pi) + 320 * Math.sin(y * pi / 30)) * 2 / 3
  dLon += common + (20 * Math.sin(x * pi) + 40 * Math.sin(x / 3 * pi)) * 2 / 3 + (150 * Math.sin(x / 12 * pi) + 300 * Math.sin(x / 30 * pi)) * 2 / 3
  const rad = latitude / 180 * pi, magic = 1 - .006693421622965943 * Math.sin(rad) ** 2, a = 6378245
  return [longitude + dLon * 180 / (a / Math.sqrt(magic) * Math.cos(rad) * pi), latitude + dLat * 180 / (a * (1 - .006693421622965943) / (magic * Math.sqrt(magic)) * pi)]
}
export function gcjToWgs(point: LonLat): LonLat {
  let value: LonLat = [...point]
  for (let i = 0; i < 3; i++) {
    const converted = wgsToGcj(value)
    value = [value[0] + point[0] - converted[0], value[1] + point[1] - converted[1]]
  }
  return value
}
