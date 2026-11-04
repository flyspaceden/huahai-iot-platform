import { httpAdapter, readOnboardingStations, readStationOptions } from './http'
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
it('新增目录是权威集合，完整地址只补同ID同公司的授权项，不漏另一公司的纯新增基地',async()=>{
  const paths:string[]=[],access=creatorAccess('gateway:create',true)
  vi.stubGlobal('fetch',vi.fn(async(path:string)=>{paths.push(path);if(path.includes('/resource-options/'))return reply({items:[optionStation,{...optionStation,station_id:'station-b',organization_id:'org-b',name:'乙基地'}],has_more:false,next_cursor:null});return reply([{...optionStation,station_code:'A',address_detail:'甲地址'},{...optionStation,station_id:'station-c',name:'只能看不能新增'}, {...optionStation,station_id:'station-b',organization_id:'wrong-org',name:'不应覆盖'}])}))
  const rows=await readOnboardingStations(access,'gateway:create')
  expect(rows.map(row=>row.station_id)).toEqual(['station-a','station-b'])
  expect(rows[0]).toMatchObject({address_detail:'甲地址',station_code:'A'})
  expect(rows[1]).toMatchObject({organization_id:'org-b',name:'乙基地',selection_only:true})
  expect(rows[1].address_detail).toBeUndefined()
  expect(paths).toHaveLength(2)
})
it('创建目录失败不回退完整基地档案；地址补充短故障仅省略地址，不猜未填写',async()=>{
  const fetcher=vi.fn().mockResolvedValueOnce(reply({reason_code:'FUNCTION_FORBIDDEN'},403));vi.stubGlobal('fetch',fetcher)
  await expect(readOnboardingStations(creatorAccess('gateway:create',true),'gateway:create')).rejects.toMatchObject({reasonCode:'FUNCTION_FORBIDDEN'})
  expect(fetcher).toHaveBeenCalledTimes(1)
  fetcher.mockReset().mockResolvedValueOnce(reply({items:[optionStation],has_more:false,next_cursor:null})).mockRejectedValueOnce(new Error('offline'))
  expect(await readOnboardingStations(creatorAccess('gateway:create',true),'gateway:create')).toEqual([expect.objectContaining({selection_only:true,station_id:'station-a'})])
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
it('新增与查看基地目录按动作取并集，选中公司的权限不从另一公司继承',async()=>{
  const access=creatorAccess('gateway:create');access.effective_permissions.push('gateway:read');access.route_permissions!.push({path:'/api/iot/admin/v1/gateway-onboardings',method:'GET',permission_code:'gateway:read',surface:'BACKEND'})
  const paths:string[]=[]
  vi.stubGlobal('fetch',vi.fn(async(path:string)=>{paths.push(path);const isRead=path.includes('gateway%3Aread');return reply({items:[{...optionStation,station_id:isRead?'read-base':'create-base',organization_id:isRead?'read-org':'create-org'}],has_more:false,next_cursor:null})}))
  const rows=await readOnboardingStations(access,'gateway:create')
  expect(rows.map(row=>row.station_id)).toEqual(['create-base','read-base'])
  expect(paths.some(path=>/^\/api\/iot\/admin\/v1\/stations(?:\?|$)/.test(path))).toBe(false)
  const readOnly={...access,effective_permissions:['surface.backend.access','gateway:read']}
  paths.length=0;expect((await readOnboardingStations(readOnly,'gateway:create')).map(row=>row.station_id)).toEqual(['read-base'])
  expect(paths).toHaveLength(1);expect(paths[0]).toContain('for_permission=gateway%3Aread')
})
