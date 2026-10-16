import { httpAdapter } from './http'
const reply = (data: unknown, status = 200) => new Response(JSON.stringify(status === 200 ? { data } : { error: data }), { status, headers: { 'Content-Type': 'application/json' } })
afterEach(() => { httpAdapter.clearLocalSession(); vi.unstubAllGlobals() })
it('新权限元数据明确无权的模块不发请求，其他授权数据照常加载', async () => {
  const paths: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    paths.push(path)
    if (path.endsWith('/auth/session/bootstrap')) return reply({ csrf_token: 'csrf', user: { display_name: '张三', roles: ['VIEWER'], function_access: { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'station:read'], route_permissions: [{ path: '/api/iot/admin/v1/stations', method: 'GET', permission_code: 'station:read', surface: 'BACKEND' }, { path: '/api/iot/admin/v1/sensors', method: 'GET', permission_code: 'sensor:read', surface: 'BACKEND' }] } } })
    return reply([])
  }))
  await httpAdapter.restoreSession()
  const snapshot = await httpAdapter.getSnapshot()
  expect(paths.some(path => path.includes('/stations?'))).toBe(true)
  expect(paths.some(path => path.includes('/sensors'))).toBe(false)
  expect(snapshot.moduleAvailability.sensors).toBe(false)
  expect(snapshot.moduleReasons?.sensors).toBe('无权限')
})
it('权限在读取时变化返回FUNCTION_FORBIDDEN，不拖垮其它模块', async () => {
  vi.stubGlobal('fetch', vi.fn(async (path: string) => path.includes('/sensors?') ? reply({ reason_code: 'FUNCTION_FORBIDDEN' }, 403) : reply([])))
  const snapshot = await httpAdapter.getSnapshot()
  expect(snapshot.moduleAvailability.sensors).toBe(false)
  expect(snapshot.moduleAvailability.gateways).toBe(true)
})
it('仅有养殖预警读取权时翻完窄基地选项，不获取基地档案或伪造设备数量', async () => {
  const paths: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    paths.push(path)
    if (path.endsWith('/auth/session/bootstrap')) return reply({ csrf_token: 'csrf', user: { display_name: '预警只读成员', roles: ['VIEWER'], function_access: { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'alert:read'], route_permissions: [
      { path: '/api/iot/admin/v1/stations', method: 'GET', permission_code: 'station:read', surface: 'BACKEND' },
      { path: '/api/iot/admin/v1/aquaculture', method: 'GET', permission_code: 'alert:read', surface: 'BACKEND' },
    ] } } })
    if (path.includes('/resource-options/stations?')) return path.includes('cursor=next') ? reply({ items: [{ station_id: 'station-b', organization_id: 'org-b', name: 'B基地', station_type: 'AQUACULTURE', source_type: 'DEVICE', data_truth: 'FIELD_UNVERIFIED', status: 'ACTIVE' }], has_more: false, next_cursor: null }) : reply({ items: [{ station_id: 'station-a', organization_id: 'org-a', name: 'A基地', station_type: 'AQUACULTURE', source_type: 'TEST_GENERATOR', data_truth: 'TEST_ONLY', status: 'ACTIVE' }], has_more: true, next_cursor: 'next' })
    return reply([])
  }))
  await httpAdapter.restoreSession()
  const snapshot = await httpAdapter.getSnapshot()
  expect(paths.filter(path => path.includes('/resource-options/stations?'))).toEqual(['/api/iot/admin/v1/resource-options/stations?for_permission=alert%3Aread&limit=100', '/api/iot/admin/v1/resource-options/stations?for_permission=alert%3Aread&limit=100&cursor=next'])
  expect(paths.some(path => /^\/api\/iot\/admin\/v1\/stations(?:\?|$)/.test(path))).toBe(false)
  expect(snapshot.stations.map(station => [station.id, station.code, station.organizationId, station.name])).toEqual([['station-a', 'station-a', 'org-a', 'A基地'], ['station-b', 'station-b', 'org-b', 'B基地']])
  expect(snapshot.stations.every(station => station.gatewayCount === undefined && station.sensorCount === undefined && station.version === undefined)).toBe(true)
})
it('仅大屏模式不加载后台窄基地目录', async () => {
  const paths: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    paths.push(path)
    if (path.endsWith('/auth/session/bootstrap')) return reply({ csrf_token: 'csrf', user: { display_name: '只大屏', roles: ['ORG_ADMIN'], function_access: { surface_mode: 'SCREEN_ONLY', effective_permissions: ['surface.screen.access', 'alert:read'], route_permissions: [{ path: '/api/iot/admin/v1/aquaculture', method: 'GET', permission_code: 'alert:read', surface: 'BACKEND' }] } } })
    return reply([])
  }))
  await httpAdapter.restoreSession()
  const snapshot = await httpAdapter.getSnapshot()
  expect(snapshot.stations).toEqual([])
  expect(paths.some(path => path.includes('/resource-options/'))).toBe(false)
})
it.each([
  ['station:read', '/water-monitor'], ['gateway:read', '/gateways'], ['sensor:read', '/sensors'], ['batch:read', '/batches'],
  ['inspection:read', '/inspections'], ['advice:read', '/decision-advice'], ['feeding:read', '/feeding-plans'], ['telemetry:read', '/telemetry/latest'],
])('仅%s可见模块从对应窄目录取得基地选择', async (code, modulePath) => {
  const paths: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    paths.push(path)
    if (path.endsWith('/auth/session/bootstrap')) return reply({ csrf_token: 'csrf', user: { display_name: '模块成员', roles: ['VIEWER'], function_access: { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', code], route_permissions: [{ path: '/api/iot/admin/v1' + modulePath, method: 'GET', permission_code: code, surface: 'BACKEND' }] } } })
    if (path.includes('/resource-options/stations?')) return reply({ items: [{ station_id: 'station', organization_id: 'org', name: '授权基地', station_type: 'AQUACULTURE', source_type: 'DEVICE', data_truth: 'FIELD_UNVERIFIED', status: 'ACTIVE' }], has_more: false, next_cursor: null })
    return reply([])
  }))
  await httpAdapter.restoreSession()
  const snapshot = await httpAdapter.getSnapshot()
  expect(paths.filter(path => path.includes('/resource-options/'))).toEqual(['/api/iot/admin/v1/resource-options/stations?for_permission=' + encodeURIComponent(code) + '&limit=100'])
  expect(snapshot.stations[0]).toMatchObject({ id: 'station', code: 'station', name: '授权基地', organizationId: 'org' })
  expect(paths.some(path => /^\/api\/iot\/admin\/v1\/stations(?:\?|$)/.test(path))).toBe(false)
})
