import type { FunctionAccess } from '../functionPermissions'
import { canSyncConfig, deviceName, deviceTitle } from './api'

it('探头名不显示原始 UUID：名称 > 后端给的型号与地址 > 探头 #短编号，名称以“探头”开头时不重复前缀', () => {
  const uuid = '7f3c2a10-1b2c-4d5e-8f90-a1b2c3d4e5f6'
  expect(deviceTitle({ kind_label: '探头', device_id: uuid, name: '东区溶氧探头' })).toBe('探头 · 东区溶氧探头')
  expect(deviceTitle({ kind_label: '探头', device_id: uuid, name: 'RS485溶氧 · 地址3' })).toBe('探头 · RS485溶氧 · 地址3')
  expect(deviceTitle({ kind_label: '探头', device_id: uuid, name: '探头 · 地址3' })).toBe('探头 · 地址3')
  expect(deviceTitle({ kind_label: '探头', device_id: uuid, name: uuid })).toBe('探头 #7f3c2a')
  expect(deviceTitle({ kind_label: '探头', device_id: uuid, name: '' })).toBe('探头 #7f3c2a')
  expect(deviceName({ kind_label: '盒子', device_id: 'g1', name: '1号盒' })).toBe('1号盒')
})

it('能不能更新两台盒子的设置，和后台导入接口核的一样：gateway:update、sensor:update、sensor:create 都有才算；按所在公司算；没有权限表时放行', () => {
  const access = (codes: string[]) => ({ surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', ...codes], route_permissions: [] }) as unknown as FunctionAccess
  expect(canSyncConfig(undefined, 'o')).toBe(true)
  expect(canSyncConfig(access(['gateway:update', 'sensor:update', 'sensor:create']), 'o')).toBe(true)
  expect(canSyncConfig(access(['sensor:update']), 'o')).toBe(false)
  expect(canSyncConfig(access(['gateway:update', 'sensor:update']), 'o')).toBe(false)
  expect(canSyncConfig(access(['gateway:update', 'sensor:create']), 'o')).toBe(false)
  const multi = { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: [], route_permissions: [],
    organization_permissions: [{ organization_id: 'o', surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['gateway:update', 'sensor:update', 'sensor:create'], version: 1, is_company_permission_owner: false },
      { organization_id: 'p', surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['sensor:update'], version: 1, is_company_permission_owner: false }] } as unknown as FunctionAccess
  expect(canSyncConfig(multi, 'o')).toBe(true)
  expect(canSyncConfig(multi, 'p')).toBe(false)
})
