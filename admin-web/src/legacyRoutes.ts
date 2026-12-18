// 旧地址表：收藏夹和旧链接里的设备地址现在去哪一页。只算地址，不碰浏览器和接口。

/** 只给旧设备中心用的参数：新设备页不认。 */
const OLD_LIST_KEYS = ['station_id', 'unit_id', 'gateway_id', 'install', 'device_pond', 'device_status', 'device_type', 'device_q']
const OLD_PAGES = ['gateways', 'sensors', 'sensor-config', 'gateway-apps', 'mqtt', 'gateway-onboarding', 'sensor-templates']

/**
 * 返回要换成的地址参数（路径一律是 /）；已经是新地址时返回 null。
 * canAddBox、canAddProbe：只能看的人不送到加盒子、加探头，送到设备页或那台盒子。
 * 带 stationId 时地址里没有公司：外壳先查出这个基地属于哪家，再补上 company_id。
 */
export function legacyTarget(pathname: string, search: string, { platform, canAddBox, canAddProbe }: { platform: boolean; canAddBox: boolean; canAddProbe: boolean }): { search: string } | { stationId: string; search: string } | null {
  const old = new URLSearchParams(search)
  const page = pathname === '/gateway-onboarding' ? 'gateway-onboarding' : pathname === '/sensor-onboarding' ? 'sensor-templates' : pathname === '/' ? old.get('workspace') ?? '' : ''
  const get = (key: string) => old.get(key) ?? ''
  const company = get('company_id') || get('organization_id')
  const listStation = get('device_station') === 'none' ? '' : get('device_station')
  const station = get('station_id') || (page === 'devices' ? listStation : '')
  const unit = get('unit_id'), box = get('gateway_id')
  const result = (next: URLSearchParams) => {
    const value = '?' + next
    return company || !station ? { search: value } : { stationId: station, search: value }
  }
  const to = (workspace: string, params: Record<string, string> = {}) => {
    const next = new URLSearchParams({ workspace })
    if (company) next.set('company_id', company)
    for (const [key, value] of Object.entries(params)) if (value) next.set(key, value)
    return result(next)
  }
  // 盒子的实物编号就是 gateway_id；要看的那只探头按“第几路 + 地址”认，旧地址里没有它的实物编号
  const toBox = () => to('device', { device_id: box, ...(get('check') === '1' && get('sensor_address') ? { sensor_bus: get('sensor_bus'), sensor_address: get('sensor_address') } : {}) })
  // 地址里 unit_id 总是和 station_id 一起写；手写的只有 unit_id 时查不到基地
  const toPlace = () => unit && get('station_id') ? to('stations', { base_id: get('station_id') }) : to('devices')

  const toAddBox = () => canAddBox ? to('add-box', { station_id: get('station_id'), unit_id: unit }) : to('devices', { device_station: get('station_id') })

  if (page === 'devices') {
    if (box) return toBox()
    if (get('install') === '1') return toAddBox()
    if ((company || !station) && listStation === get('device_station') && !OLD_LIST_KEYS.some(key => old.has(key))) return null
    return to('devices', { device_station: listStation })
  }
  // 加盒子的地址没变，只是旧链接多半没有公司
  if (page === 'add-box') return !canAddBox ? toAddBox() : company || !station ? null : result(old)
  if ((page === 'add-probe' || page === 'add-weather') && !canAddProbe && !box) return get('device_id') ? to('device', { device_id: get('device_id') }) : to('devices')
  if (page === 'add-probe') return old.has('device_id') ? null : box ? toBox() : toPlace()
  if (!OLD_PAGES.includes(page)) return null
  if (box) return toBox()
  if (platform && (page === 'mqtt' || page === 'gateway-onboarding' && get('classic') === '1')) return { search: '?workspace=access-check' }
  if (page === 'gateway-onboarding') return toAddBox()
  return toPlace()
}
