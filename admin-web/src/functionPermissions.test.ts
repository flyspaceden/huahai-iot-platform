import { companyFunctionAccess, operationAllowed, type FunctionAccess } from './functionPermissions'
const access: FunctionAccess = { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'surface.screen.access', 'station:update'], route_permissions: [
  { path: '/api/iot/admin/v1/stations/{station_code}', method: 'PATCH', permission_code: 'station:update', surface: 'BACKEND' },
  { path: '/api/iot/admin/v1/sensors/{sensor_id}', method: 'PATCH', permission_code: 'sensor:update', surface: 'BACKEND' },
  { path: '/api/iot/admin/v1/screens', method: 'GET', permission_code: 'station:update', surface: 'SCREEN' },
] }
it('按服务器路由模板和方法覆盖旧角色，不相互扩大功能授权', () => {
  expect(operationAllowed(access, '/stations/S-1?source=test', 'PATCH', false)).toBe(true)
  expect(operationAllowed(access, '/sensors/S-1', 'PATCH', true)).toBe(false)
  expect(operationAllowed(access, '/stations/S-1', 'DELETE', true)).toBe(false)
  expect(operationAllowed(access, '/unregistered', 'POST', true)).toBe(false)
})
it('仅大屏会阻止后台动作，缺新元数据时保留旧行为', () => {
  const screenOnly: FunctionAccess = { ...access, surface_mode: 'SCREEN_ONLY' }
  expect(operationAllowed(screenOnly, '/stations/S-1', 'PATCH', true)).toBe(false)
  expect(operationAllowed(screenOnly, '/screens', 'GET')).toBe(true)
  expect(operationAllowed(undefined, '/stations/S-1', 'PATCH', false)).toBe(false)
  expect(operationAllowed({ ...access, route_permissions: undefined }, '/stations/S-1', 'PATCH', true)).toBe(true)
})

it('公司A的写权限不继承到只读公司B', () => {
  const multiple: FunctionAccess = { ...access, organization_permissions: [{ organization_id: 'A', surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'station:update'], version: 1, is_company_permission_owner: true }, { organization_id: 'B', surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access'], version: 1, is_company_permission_owner: false }] }
  expect(operationAllowed(companyFunctionAccess(multiple, 'A'), '/stations/station', 'PATCH')).toBe(true)
  expect(operationAllowed(companyFunctionAccess(multiple, 'B'), '/stations/station', 'PATCH', true)).toBe(false)
})
it('显式禁止界面入口时，仍保留的单项动作也不能放行', () => {
  expect(operationAllowed({ ...access, effective_permissions: ['station:update'] }, '/stations/station', 'PATCH', true)).toBe(false)
})
it('接入消息沿用遥测读取权，拒绝日志仍单独要求审计读取权', () => {
  const readAccess: FunctionAccess = { ...access, effective_permissions: ['surface.backend.access', 'telemetry:read'], route_permissions: [
    { path: '/api/iot/admin/v1/ingest/messages', method: 'GET', permission_code: 'telemetry:read', surface: 'BACKEND' },
    { path: '/api/iot/admin/v1/ingest/rejections', method: 'GET', permission_code: 'audit:read', surface: 'BACKEND' },
  ] }
  expect(operationAllowed(readAccess, '/ingest/messages')).toBe(true)
  expect(operationAllowed(readAccess, '/ingest/rejections')).toBe(false)
  expect(operationAllowed({ ...readAccess, effective_permissions: ['surface.backend.access', 'audit:read'] }, '/ingest/messages')).toBe(false)
  expect(operationAllowed({ ...readAccess, effective_permissions: ['surface.backend.access', 'audit:read'] }, '/ingest/rejections')).toBe(true)
})
