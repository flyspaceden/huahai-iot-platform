import { httpAdapter, readStationOptions } from './http'
import type { FunctionAccess } from '../functionPermissions'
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
it('总览只读授权基地选项和当前模块，进入基地管理仍读取完整档案', async () => {
  const paths: string[] = []
  const station = { station_id: 'station-1', organization_id: 'org-1', name: '授权基地', station_type: 'AQUACULTURE', source_type: 'DEVICE', status: 'ACTIVE' }
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    paths.push(path)
    if (path.endsWith('/auth/session/bootstrap')) return reply({
      csrf_token: 'csrf',
      user: { display_name: '管理员', roles: ['ORG_ADMIN'], function_access: {
        surface_mode: 'BACKEND_AND_SCREEN',
        effective_permissions: ['surface.backend.access', 'station:read', 'advice:read', 'audit:read'],
        route_permissions: [['stations', 'station:read'], ['decision-advice', 'advice:read'], ['audit-logs', 'audit:read']]
          .map(([route, permission_code]) => ({ path: '/api/iot/admin/v1/' + route, permission_code, method: 'GET', surface: 'BACKEND' })),
      } },
    })
    if (path.includes('/resource-options/stations?')) return reply({ items: [station], has_more: false })
    if (path.includes('/stations?')) return reply([{ ...station, station_code: 'S-1', version: 3 }])
    return reply([])
  }))
  await httpAdapter.restoreSession()
  const home = await httpAdapter.getSnapshot({ modules: ['advice'], stationDetails: false })
  expect(paths.slice(1).map(path => path.replace('/api/iot/admin/v1', '')).sort()).toEqual([
    '/decision-advice?limit=200', '/resource-options/stations?for_permission=station%3Aread&limit=100',
  ])
  expect(home.stations[0]).toMatchObject({ id: 'station-1', name: '授权基地' })
  expect(home.stations[0].version).toBeUndefined()

  const directory = await httpAdapter.getSnapshot({ modules: [], stationDetails: true })
  expect(directory.stations[0]).toMatchObject({ id: 'station-1', code: 'S-1', version: 3 })
})

it.each([
  ['none', ['health'], ['/system/health?limit=200']],
  ['organizations', [], ['/organizations?limit=200']],
] as const)('全局页面的目录模式 %s 仅请求本页资料', async (directory, modules, expected) => {
  const paths: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    paths.push(path.replace('/api/iot/admin/v1', ''))
    return reply([])
  }))
  await httpAdapter.getSnapshot({ directory, modules: [...modules] })
  expect(paths).toEqual(expected)
})

it('审批只补读取人员名称，接入消息保留原基地标识且不读取全局拒绝汇总', async () => {
  const paths: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string) => {
    paths.push(path.replace('/api/iot/admin/v1', ''))
    if (path.includes('/ingest/messages?')) return reply([{ message_id: 'message-1', station_id: 'station-id', station_code: 'S-1' }])
    if (path.includes('/change-requests?')) return reply([{ action: 'batch.cancel' }])
    return reply([])
  }))
  await httpAdapter.getSnapshot({ directory: 'none', modules: ['approvals', 'batches'], includeUserNames: true })
  expect(paths.sort()).toEqual(['/batches?limit=200', '/change-requests?limit=200', '/users?limit=200'])
  paths.length = 0
  const result = await httpAdapter.getSnapshot({ directory: 'none', modules: ['ingress'], scopedIngress: true })
  expect(paths).toEqual(['/ingest/messages?limit=200'])
  expect(result.ingressMessages[0]).toMatchObject({ stationId: 'station-id', stationCode: 'S-1' })
  expect(result.moduleAvailability.ingress).toBe(true)
})

it('权限在读取时变化返回FUNCTION_FORBIDDEN，不拖垮其它模块', async () => {
  vi.stubGlobal('fetch', vi.fn(async (path: string) => path.includes('/sensors?') ? reply({ reason_code: 'FUNCTION_FORBIDDEN' }, 403) : reply([])))
  const snapshot = await httpAdapter.getSnapshot()
  expect(snapshot.moduleAvailability.sensors).toBe(false)
  expect(snapshot.moduleAvailability.gateways).toBe(false)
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

const creatorAccess=(permission:'gateway:create'|'sensor:create',full=false):FunctionAccess=>({surface_mode:'BACKEND_AND_SCREEN',effective_permissions:['surface.backend.access',permission,...full?['station:read']:[]],route_permissions:[{path:'/api/iot/admin/v1/'+(permission==='gateway:create'?'gateway-onboardings':'sensors'),method:'POST',permission_code:permission,surface:'BACKEND'},...full?[{path:'/api/iot/admin/v1/stations',method:'GET',permission_code:'station:read',surface:'BACKEND'}]:[]]})
const optionStation={station_id:'station-a',organization_id:'org-a',name:'甲基地',station_type:'AQUACULTURE',source_type:'DEVICE',data_truth:'FIELD_UNVERIFIED',status:'ACTIVE'}
it.each(['gateway:create','sensor:create'] as const)('仅%s从对应窄目录选基地，翻页不授基地或设备读取权',async permission=>{
  const paths:string[]=[],access=creatorAccess(permission)
  vi.stubGlobal('fetch',vi.fn(async(path:string)=>{paths.push(path);if(path.endsWith('/auth/session/bootstrap'))return reply({csrf_token:'csrf',user:{display_name:'首次接入',roles:['VIEWER'],function_access:access}});if(path.includes('/resource-options/stations?'))return reply({items:[optionStation],has_more:false,next_cursor:null});return reply([])}))
  await httpAdapter.restoreSession()
  const snapshot=await httpAdapter.getSnapshot()
  expect(paths.filter(path=>path.includes('/resource-options/'))).toEqual(['/api/iot/admin/v1/resource-options/stations?for_permission='+encodeURIComponent(permission)+'&limit=100'])
  expect(paths.some(path=>/^\/api\/iot\/admin\/v1\/(stations|gateways|sensors)(?:\?|$)/.test(path))).toBe(false)
  expect(snapshot.stations[0]).toMatchObject({id:'station-a',organizationId:'org-a',name:'甲基地',gatewayCount:undefined,sensorCount:undefined})
})
it('窄创建目录检测分页循环和跨页公司身份冲突，不返回部分授权集合',async()=>{
  const fetcher=vi.fn().mockImplementation(async()=>reply({items:[optionStation],has_more:true,next_cursor:'again'}));vi.stubGlobal('fetch',fetcher)
  await expect(readStationOptions('gateway:create')).rejects.toMatchObject({reasonCode:'ADMIN_PAGINATION_LOOP'})
  expect(fetcher).toHaveBeenCalledTimes(2)
  fetcher.mockReset().mockResolvedValueOnce(reply({items:[optionStation],has_more:true,next_cursor:'next'})).mockResolvedValueOnce(reply({items:[{...optionStation,organization_id:'wrong-org'}],has_more:false,next_cursor:null}))
  await expect(readStationOptions('gateway:create')).rejects.toMatchObject({reasonCode:'ADMIN_RESPONSE_INVALID'})
})
it('有基地查看权且另公司只可新增时，主后台基地目录保留两类交集来源但不读取设备',async()=>{
  const paths:string[]=[],access=creatorAccess('gateway:create',true)
  vi.stubGlobal('fetch',vi.fn(async(path:string)=>{paths.push(path);if(path.endsWith('/auth/session/bootstrap'))return reply({csrf_token:'csrf',user:{display_name:'跨公司',roles:[],function_access:access}});if(path.includes('/resource-options/'))return reply({items:[{...optionStation,station_id:'station-b',organization_id:'org-b',name:'乙基地'}],has_more:false,next_cursor:null});if(/\/stations\?/.test(path))return reply([{...optionStation,station_code:'A',gateway_count:3}]);return reply([])}))
  await httpAdapter.restoreSession();const snapshot=await httpAdapter.getSnapshot()
  expect(snapshot.stations.map(row=>row.id)).toEqual(['station-a','station-b'])
  expect(snapshot.stations[1].gatewayCount).toBeUndefined()
  expect(paths.some(path=>/\/gateways(?:\?|$)/.test(path))).toBe(false)
})
it('轻量基地元数据保留既有测试场景，不回退读取整基地数量',async()=>{
 const paths:string[]=[]
 vi.stubGlobal('fetch',vi.fn(async(path:string)=>{
  paths.push(path)
  if(path.endsWith('/auth/session/bootstrap'))return reply({csrf_token:'csrf',user:{display_name:'测试管理员',roles:['PLATFORM_SUPER_ADMIN'],function_access:{surface_mode:'BACKEND_AND_SCREEN',effective_permissions:['surface.backend.access','station:read'],route_permissions:[{path:'/api/iot/admin/v1/stations',method:'GET',permission_code:'station:read',surface:'BACKEND'}]}}})
  if(path.includes('/resource-options/stations?'))return reply({items:[{station_id:'s',organization_id:'o',station_code:'local',name:'测试基地',status:'ACTIVE',source_type:'TEST_GENERATOR',demo_capabilities:[{category:'water',source_type:'TEST_GENERATOR',data_truth:'TEST_ONLY',scenario_only:true,fields:[]}]}],has_more:false})
  return reply([])
 }))
 await httpAdapter.restoreSession()
 const snapshot=await httpAdapter.getSnapshot({modules:[],stationDetails:'management'})
 expect(snapshot.stations[0].demoCapabilities?.[0].category).toBe('water')
 expect(paths.some(path=>path.includes('details=true'))).toBe(true)
 expect(paths.some(path=>/\/stations\?/.test(path)&&!path.includes('/resource-options/'))).toBe(false)
})

it('平台运维接口的中文原因带到页面上', async () => {
  vi.stubGlobal('fetch', vi.fn(async (path: string) => path.endsWith('/auth/session/bootstrap') ? reply({ csrf_token: 'csrf' }) : reply({ reason_code: 'DEVICE_OFFLINE', message: '盒子离线，要到现场插电脑处理。' }, 409)))
  await expect(httpAdapter.mutate('/device-platform/gateways/g/actions', 'POST', {})).rejects.toMatchObject({ reasonCode: 'DEVICE_OFFLINE', status: 409, message: '盒子离线，要到现场插电脑处理。' })
})
