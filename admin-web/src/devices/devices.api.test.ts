// 打开盒子页的地址栏读写，和按钮给不给的判断。
import { act, renderHook, waitFor } from '@testing-library/react'
import { canDo, openDevice, openInstall, useOpenDeviceId, type DeviceAccess } from './devices.api'

const A = '40000000-0000-4000-8000-00000000000a', B = '40000000-0000-4000-8000-00000000000b'
const orgA = '20000000-0000-4000-8000-00000000000a', orgB = '20000000-0000-4000-8000-00000000000b'
const param = (key: string) => new URLSearchParams(window.location.search).get(key)

it('打开盒子页：写地址栏、去掉别的页面的参数，前进后退跟着变', async () => {
  window.history.replaceState(null, '', `/?workspace=devices&company_id=${orgA}&station_id=s&unit_id=u&replace=r`)
  const { result } = renderHook(() => useOpenDeviceId())
  const pageChanged = vi.fn()
  window.addEventListener('popstate', pageChanged)
  expect(result.current).toBe('')
  act(() => openDevice(A))
  expect(result.current).toBe(A)
  expect([param('workspace'), param('company_id'), param('station_id'), param('unit_id'), param('replace')]).toEqual(['device', orgA, null, null, null])
  // 换了页才通知外壳；同一页里换一台不用
  expect(pageChanged).toHaveBeenCalledTimes(1)
  act(() => openDevice(B))
  expect(pageChanged).toHaveBeenCalledTimes(1)
  act(() => window.history.back())
  await waitFor(() => expect(result.current).toBe(A))
  act(() => window.history.back())
  await waitFor(() => expect(result.current).toBe(''))
  expect(param('workspace')).toBe('devices')
  act(() => window.history.forward())
  await waitFor(() => expect(result.current).toBe(A))
  const length = window.history.length
  act(() => openDevice(null, true))
  expect([result.current, param('workspace'), window.history.length]).toEqual(['', 'devices', length])
  window.removeEventListener('popstate', pageChanged)
})

it('去加盒子、加探头、加气象站：只带这一次的参数', () => {
  window.history.replaceState(null, '', `/?workspace=device&company_id=${orgA}&device_id=${A}`)
  act(() => openInstall('add-box', { station_id: 's', unit_id: 'u', replace: A, order_id: B }))
  expect(window.location.search).toBe(`?workspace=add-box&company_id=${orgA}&station_id=s&unit_id=u&replace=${A}&order_id=${B}`)
  act(() => openInstall('add-probe', { device_id: B }))
  expect(window.location.search).toBe(`?workspace=add-probe&company_id=${orgA}&device_id=${B}`)
  act(() => openInstall('add-weather', { station_id: 's' }))
  expect(window.location.search).toBe(`?workspace=add-weather&company_id=${orgA}&station_id=s`)
})

it('能做什么：后台权限只看这家公司的，农事权限看成员资料', () => {
  const surface = 'surface.backend.access'
  const access = (codes: string[], farm: string[] = []): DeviceAccess => ({
    functions: {
      surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: [surface, 'gateway:create', 'sensor:create', 'gateway:update'], route_permissions: [],
      organization_permissions: [{ organization_id: orgA, surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: [surface, ...codes], version: 1, is_company_permission_owner: false }],
    },
    farm: new Set(farm),
  })
  // 设备员：能加能换，改不了设置
  const equipment = access(['gateway:create', 'sensor:create'], ['collection.deploy', 'collection.transfer', 'repairs.report'])
  expect((['CHANGE_WIFI', 'RESUME_INSTALL', 'INSTALL', 'ADD_PROBE', 'READ_NOW', 'REMOVE_PROBE', 'REPLACE_BOX', 'REPORT', 'DIAGNOSE'] as const).filter(action => !canDo(equipment, orgA, action))).toEqual([])
  expect((['CONFIGURE', 'RENAME', 'UPGRADE', 'CALIBRATE', 'TROUBLESHOOT'] as const).filter(action => canDo(equipment, orgA, action))).toEqual([])
  // 别家公司能做的不算
  expect(canDo(equipment, orgB, 'ADD_PROBE')).toBe(false)
  // 换一台新盒子三样都要
  expect(canDo(access(['gateway:create'], ['collection.deploy']), orgA, 'REPLACE_BOX')).toBe(false)
  // 平台人员没有登记成这家公司的人，也有后台权限
  const platform = access([])
  platform.functions!.effective_permissions.push('admin_job:create')
  expect([canDo(platform, orgB, 'TROUBLESHOOT'), canDo(platform, orgB, 'CONFIGURE'), canDo(platform, orgB, 'MOVE_PROBE')]).toEqual([true, true, false])
  expect(canDo({ functions: { surface_mode: 'INSURER_SCREEN', effective_permissions: [] }, farm: new Set() }, orgA, 'CONFIGURE')).toBe(false)
})
