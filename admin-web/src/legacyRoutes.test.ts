import { describe, expect, it } from 'vitest'
import { legacyTarget } from './legacyRoutes'

const go = (path: string, platform = false, canAddBox = true, canAddProbe = true) => {
  const url = new URL(path, 'https://admin.test')
  const target = legacyTarget(url.pathname, url.search, { platform, canAddBox, canAddProbe })
  return target && { ...target, search: Object.fromEntries(new URLSearchParams(target.search)) }
}
const co = 'company_id=o1'

describe('旧地址去哪', () => {
  it.each<[string, string, Record<string, string>]>([
    ['设备中心带 install=1 → 加盒子', `/?workspace=devices&${co}&install=1`, { workspace: 'add-box', company_id: 'o1' }],
    ['设备中心只留基地筛选', `/?workspace=devices&${co}&device_station=s1&device_pond=u1&device_status=OFFLINE&device_q=a`, { workspace: 'devices', company_id: 'o1', device_station: 's1' }],
    ['加探头带盒子 → 盒子页', `/?workspace=add-probe&${co}&station_id=s1&unit_id=u1&gateway_id=g1`, { workspace: 'device', company_id: 'o1', device_id: 'g1' }],
    ['加探头 check=1 → 盒子页并指明那只探头', `/?workspace=add-probe&${co}&station_id=s1&unit_id=u1&gateway_id=g1&check=1&sensor_bus=rs485-1&sensor_address=2`, { workspace: 'device', company_id: 'o1', device_id: 'g1', sensor_bus: 'rs485-1', sensor_address: '2' }],
    ['加探头只带塘 → 基地页', `/?workspace=add-probe&${co}&station_id=s1&unit_id=u1`, { workspace: 'stations', company_id: 'o1', base_id: 's1' }],
    ...['gateways', 'sensors', 'sensor-config', 'gateway-apps', 'mqtt'].flatMap<[string, string, Record<string, string>]>(page => [
      [`${page} 带塘 → 基地页`, `/?workspace=${page}&${co}&station_id=s1&unit_id=u1`, { workspace: 'stations', company_id: 'o1', base_id: 's1' }],
      [`${page} 其余 → 设备页`, `/?workspace=${page}&${co}&station_id=s1`, { workspace: 'devices', company_id: 'o1' }],
    ]),
    ['只有塘没有基地 → 设备页', `/?workspace=gateways&${co}&unit_id=u1`, { workspace: 'devices', company_id: 'o1' }],
    ['网关带盒子 → 盒子页', `/?workspace=gateways&${co}&gateway_id=g1`, { workspace: 'device', company_id: 'o1', device_id: 'g1' }],
    ['/gateway-onboarding → 加盒子，带上地方', `/gateway-onboarding?${co}&station_id=s1&unit_id=u1`, { workspace: 'add-box', company_id: 'o1', station_id: 's1', unit_id: 'u1' }],
    ['公司人员的 classic=1 → 加盒子', `/gateway-onboarding?${co}&classic=1`, { workspace: 'add-box', company_id: 'o1' }],
    ['/sensor-onboarding 带盒子 → 盒子页', '/sensor-onboarding?organization_id=o1&station_id=s1&unit_id=u1&gateway_id=g1&initial=1&address=2&bus_id=rs485-1&template=t1', { workspace: 'device', company_id: 'o1', device_id: 'g1' }],
    ['/sensor-onboarding 带塘 → 基地页', '/sensor-onboarding?organization_id=o1&station_id=s1&unit_id=u1', { workspace: 'stations', company_id: 'o1', base_id: 's1' }],
  ])('%s', (_name, path, search) => { expect(go(path)).toEqual({ search }) })

  it('平台人员的 mqtt、classic=1 → 接入排查', () => {
    expect(go('/?workspace=mqtt&station_id=s1&unit_id=u1', true)).toEqual({ search: { workspace: 'access-check' } })
    expect(go('/gateway-onboarding?classic=1&station_id=s1', true)).toEqual({ search: { workspace: 'access-check' } })
  })

  it('不能加盒子的人 → 设备页', () => {
    const devices = { search: { workspace: 'devices', company_id: 'o1', device_station: 's1' } }
    for (const path of [`/gateway-onboarding?${co}&station_id=s1&unit_id=u1`, `/?workspace=devices&${co}&station_id=s1&install=1`, `/?workspace=add-box&${co}&station_id=s1`]) expect(go(path, false, false)).toEqual(devices)
    expect(go('/gateway-onboarding?station_id=s1', false, false)).toEqual({ stationId: 's1', search: { workspace: 'devices', device_station: 's1' } })
  })

  it('不能加探头的人 → 那台盒子，没有盒子就到设备页', () => {
    expect(go(`/?workspace=add-probe&${co}&device_id=g1`, false, true, false)).toEqual({ search: { workspace: 'device', company_id: 'o1', device_id: 'g1' } })
    expect(go(`/?workspace=add-weather&${co}`, false, true, false)).toEqual({ search: { workspace: 'devices', company_id: 'o1' } })
  })

  it('只有基地、没有公司 → 交回基地编号，由外壳查公司', () => {
    expect(go('/?workspace=sensors&station_id=s1')).toEqual({ stationId: 's1', search: { workspace: 'devices' } })
    expect(go('/?workspace=sensors&station_id=s1&unit_id=u1')).toEqual({ stationId: 's1', search: { workspace: 'stations', base_id: 's1' } })
    expect(go('/?workspace=devices&device_station=s1')).toEqual({ stationId: 's1', search: { workspace: 'devices', device_station: 's1' } })
    expect(go('/?workspace=add-box&station_id=s1&unit_id=u1')).toEqual({ stationId: 's1', search: { workspace: 'add-box', station_id: 's1', unit_id: 'u1' } })
    expect(go('/sensor-onboarding?station_id=s1&gateway_id=g1')).toEqual({ stationId: 's1', search: { workspace: 'device', device_id: 'g1' } })
  })

  it('已经是新地址的不动', () => {
    for (const path of ['/', '/?workspace=ponds&station_id=s1', `/?workspace=devices&${co}`, `/?workspace=devices&${co}&device_station=s1`, `/?workspace=device&${co}&device_id=g1`,
      `/?workspace=add-box&${co}&station_id=s1&unit_id=u1`, `/?workspace=add-probe&${co}&device_id=g1`, '/?workspace=access-check', '/screens?station_id=s1']) expect(go(path)).toBeNull()
  })
})
