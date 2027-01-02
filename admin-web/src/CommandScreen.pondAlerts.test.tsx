import { act,fireEvent,render,screen,waitFor,within } from '@testing-library/react'
import CommandScreen from './CommandScreen'
import { PermissionContext } from './PermissionContext'
import type { FunctionAccess } from './functionPermissions'
import { pondCatalog,pondCritical,pondIds,pondSnapshot,pondLegacyAlert } from './screenPond.fixtures'
const api=vi.hoisted(()=>({mode:'api',request:vi.fn()}))
vi.mock('./api',()=>({adminApi:{get mode(){return api.mode}}}))
vi.mock('./api/http',()=>({request:api.request}))
vi.mock('./WaterMonitor',()=>({useWaterMonitor:()=>({snapshot:null,error:'',refresh:vi.fn()})}))
vi.mock('./CommandDiseasePreview',()=>({default:()=>null}))
vi.mock('./RemoteSensing',()=>({default:()=>null,useRemoteCatalog:()=>({items:[],jobs:[],status:'ready'})}))
vi.mock('./ScreenMap',()=>({default:()=>null}))
vi.mock('./ScreenCapabilities',()=>({default:()=>null}))
vi.mock('./PlatformTelemetry',async()=>({...await vi.importActual('./PlatformTelemetry'),default:()=>null}))
vi.mock('./PathogenKnowledge',()=>({default:()=>null}))
vi.mock('./AquaticFeedKnowledge',()=>({default:()=>null}))
vi.mock('./ScreenLunarCalendar',()=>({default:()=>null}))
const access:FunctionAccess={surface_mode:'SCREEN_ONLY',effective_permissions:['surface.screen.access','screen:read'],organization_permissions:[{organization_id:pondIds.organization,surface_mode:'SCREEN_ONLY',effective_permissions:['surface.screen.access','screen:read'],version:1,is_company_permission_owner:false}]}
const stations=[{station_id:pondIds.base,station_name:'滨海基地',organization_id:pondIds.organization,source_type:'DEVICE',published_revision_id:pondIds.revision}]
beforeEach(()=>{api.mode='api';window.localStorage.clear();api.request.mockReset();api.request.mockImplementation((path:string)=>Promise.resolve(path.endsWith('/ponds')?pondCatalog():path.includes('/snapshot')?pondSnapshot():pondCritical(new URLSearchParams(path.split('?')[1]).get('exclude_unit_id')??'')))})
afterEach(()=>{vi.unstubAllEnvs()})
it('只看大屏账号通过screen专用授权目录手选塘与受控预警，不调用Farm/旧忽略unit路由',async()=>{vi.stubEnv('VITE_ADMIN_MODE','api');render(<PermissionContext.Provider value={access}><CommandScreen account={{farmEnabled:true,displayName:"看屏人",roles:["VIEWER"]}} scope="base" title="塘口监测" stations={stations} selectedId={pondIds.base} data={null}/></PermissionContext.Provider>);await screen.findByRole('option',{name:'34号塘'});expect(screen.getByLabelText('选择塘口')).toHaveValue('');fireEvent.click(screen.getByRole('button',{name:/查看全部预警与处置/}));expect(await screen.findByRole('region',{name:'本基地紧急预警'})).toBeInTheDocument();fireEvent.click(screen.getByRole('button',{name:'关闭详情，返回大屏'}));fireEvent.change(screen.getByLabelText('选择塘口'),{target:{value:pondIds.a}});fireEvent.click(screen.getByRole('button',{name:/查看全部预警与处置/}));await waitFor(()=>expect(screen.getByRole('region',{name:'本基地其他紧急预警'})).toHaveTextContent('35号塘'));expect(within(screen.getByRole('region',{name:'塘口预警中心'})).getByText('34号塘')).toBeVisible();expect(api.request.mock.calls.some(([path])=>path==='/screens/'+pondIds.base+'/ponds/'+pondIds.a+'/snapshot?include_history=false')).toBe(true);expect(api.request.mock.calls.every(([path])=>String(path).startsWith('/screens/'+pondIds.base+'/'))).toBe(true);expect(api.request.mock.calls.every(([,options])=>!options?.method||options.method==='GET')).toBe(true);expect(screen.getByText('声音未开启')).toBeVisible();fireEvent.click(within(screen.getByRole('region',{name:'本基地其他紧急预警'})).getByRole('button',{name:'查看'}));expect(screen.queryByRole('dialog',{name:'AI预警与处置'})).not.toBeInTheDocument();fireEvent.change(screen.getByLabelText('选择塘口'),{target:{value:pondIds.a}});expect(screen.queryByRole('dialog',{name:'AI预警与处置'})).not.toBeInTheDocument()})
it('显式草稿预览和demo构建不启动现场塘目录或报警读取',async()=>{vi.stubEnv('VITE_ADMIN_MODE','api');const view=render(<PermissionContext.Provider value={access}><CommandScreen account={{farmEnabled:true,displayName:"看屏人",roles:["VIEWER"]}} scope="base" title="塘口监测" stations={stations} selectedId={pondIds.base} data={null} preview/></PermissionContext.Provider>);expect(screen.queryByText('塘口实时预警')).not.toBeInTheDocument();api.mode='demo';vi.stubEnv('VITE_ADMIN_MODE','demo');view.rerender(<PermissionContext.Provider value={access}><CommandScreen account={{farmEnabled:true,displayName:"看屏人",roles:["VIEWER"]}} scope="base" title="塘口监测" stations={stations} selectedId={pondIds.base} data={null}/></PermissionContext.Provider>);await act(async()=>{});expect(screen.queryByText('塘口实时预警')).not.toBeInTheDocument();expect(api.request).not.toHaveBeenCalled()})

it('原系统未解除的紧急记录只进历史区，不混当前预警中心或活动数量',async()=>{
 vi.stubEnv('VITE_ADMIN_MODE','api')
 const value=pondSnapshot();value.legacy_alerts=[pondLegacyAlert()];value.module_status.legacy_alerts='OK'
 value.alerts=[];value.alert_page!.items=[];value.summary.active_alert_count=0
 api.request.mockImplementation((path:string)=>Promise.resolve(path.endsWith('/ponds')?pondCatalog():path.includes('/snapshot')?value:{...pondCritical(pondIds.a),items:[]}))
 render(<PermissionContext.Provider value={access}><CommandScreen account={{farmEnabled:true,displayName:"看屏人",roles:["VIEWER"]}} scope="base" title="塘口监测" stations={stations} selectedId={pondIds.base} data={null}/></PermissionContext.Provider>)
 await screen.findByRole('option',{name:'34号塘'})
 fireEvent.change(screen.getByLabelText('选择塘口'),{target:{value:pondIds.a}})
 fireEvent.click(screen.getByRole('button',{name:/查看全部预警与处置/}));expect(await screen.findByText('历史预警（1条）')).toBeVisible()
 const current=screen.getByRole('region',{name:'塘口预警中心'})
 expect(within(current).queryByText('旧系统溶氧偏低')).not.toBeInTheDocument()
 expect(current).not.toHaveTextContent('原系统未解除')
 expect(screen.getByLabelText('当前塘口监测概览')).toHaveTextContent('活动预警0')
 expect(screen.getByText('声音未开启')).toBeVisible()
})

async function showPondOverview() {
 vi.stubEnv('VITE_ADMIN_MODE','api')
 render(<PermissionContext.Provider value={access}><CommandScreen account={{farmEnabled:true,displayName:'看屏人',roles:['VIEWER']}} scope="base" title="塘口监测" stations={stations} selectedId={pondIds.base} data={null}/></PermissionContext.Provider>)
 await screen.findByRole('option',{name:'34号塘'})
 fireEvent.change(screen.getByLabelText('选择塘口'),{target:{value:pondIds.a}})
}

it('本塘已有三条紧急预警时仍单独列出其他塘紧急，不混入本塘计数',async()=>{
 const snapshot=pondSnapshot()
 snapshot.alerts=[1,2,3].map(index=>({...snapshot.alerts[0],alert_id:`00000000-0000-4000-8000-00000000000${index}`,severity:'CRITICAL'}))
 snapshot.alert_page!.items=snapshot.alerts
 api.request.mockImplementation((path:string)=>Promise.resolve(path.endsWith('/ponds')?pondCatalog():path.includes('/snapshot')?snapshot:pondCritical(new URLSearchParams(path.split('?')[1]).get('exclude_unit_id')??'')))
 await showPondOverview()
 const other=await screen.findByRole('region',{name:'本基地其他位置紧急摘要'})
 await waitFor(()=>expect(other).toHaveTextContent('35号塘'))
 expect(screen.getByLabelText('本塘预警数量')).toHaveTextContent('3')
 expect(screen.getByLabelText('本基地其他位置紧急预警数量')).toHaveTextContent('1')
})

it.each(['snapshot','pond-critical-alerts'])('一路 %s 暂不可用仍显示另一路有效摘要',async failed=>{
 api.request.mockImplementation((path:string)=>path.includes(failed)?Promise.reject(new Error('ADMIN_NETWORK_UNAVAILABLE')):Promise.resolve(path.endsWith('/ponds')?pondCatalog():path.includes('/snapshot')?pondSnapshot():pondCritical(new URLSearchParams(path.split('?')[1]).get('exclude_unit_id')??'')))
 await showPondOverview()
 const primary=await screen.findByRole('region',{name:'本塘预警摘要'}),other=screen.getByRole('region',{name:'本基地其他位置紧急摘要'})
 if(failed==='snapshot') {
  await waitFor(()=>expect(primary).toHaveTextContent('本塘预警暂不可用'))
  await waitFor(()=>expect(other).toHaveTextContent('35号塘'))
  expect(screen.getByLabelText('本塘预警数量')).toHaveTextContent('—')
 } else {
  await waitFor(()=>expect(other).toHaveTextContent('本基地其他紧急预警读取失败'))
  await waitFor(()=>expect(primary).toHaveTextContent('34号塘'))
  expect(screen.getByLabelText('本基地其他位置紧急预警数量')).toHaveTextContent('—')
 }
})

it('预警总览使用真实塘health，未设置不会冒充持续监测且保留实时读数',async()=>{
 const value=pondSnapshot()
 value.alerts=[];value.alert_page!.items=[]
 value.alert_page!.health={evaluation_state:'NOT_STARTED',last_evaluated_at:null,monitored_units:0,units_without_sensors:0,unknown_sensor_units:1,unconfigured_units:1,stale_units:0,rule_count:0,started_rule_count:0,pending_rule_count:0,unknown_rule_count:0,standard_incomplete_units:1,standard_conflict_units:0}
 api.request.mockImplementation((path:string)=>Promise.resolve(path.endsWith('/ponds')?pondCatalog():path.includes('/snapshot')?value:{...pondCritical(pondIds.a),items:[]}))
 await showPondOverview()
 const overview=await screen.findByRole('region',{name:'AI预警与处置'})
 await waitFor(()=>expect(overview).toHaveAttribute('data-level','unknown'))
 expect(overview).toHaveTextContent('预警未设置')
 expect(overview).not.toHaveTextContent('持续监测')
 expect(screen.getByRole('region',{name:'传感器最近读数'})).toHaveTextContent('6.25')
})
it('预警权限未知不清实时读数、不把缺失health解释成正常',async()=>{
 const value=pondSnapshot();value.module_status.alerts='FORBIDDEN';value.alert_page=null;value.alerts=[]
 api.request.mockImplementation((path:string)=>Promise.resolve(path.endsWith('/ponds')?pondCatalog():path.includes('/snapshot')?value:{...pondCritical(pondIds.a),items:[],module_status:'FORBIDDEN'}))
 await showPondOverview()
 const overview=await screen.findByRole('region',{name:'AI预警与处置'})
 await waitFor(()=>expect(overview).toHaveAttribute('data-level','unknown'))
 expect(overview).toHaveTextContent('当前无权查看此栏目')
 expect(overview).not.toHaveTextContent('持续监测')
 expect(screen.getByRole('region',{name:'传感器最近读数'})).toHaveTextContent('6.25')
})

it('大屏列表打开完整原因并可返回，保留本次静音，切塘后关闭旧原因',async()=>{
 const value=pondSnapshot(),event=value.alert_page!.items[0]
 const old=api.request.getMockImplementation()!
 api.request.mockImplementation((path:string)=>path.endsWith('/explanation')?Promise.resolve({alert_id:event.alert_id,unit_id:pondIds.a,station_id:pondIds.base,read_only:true,alert:{alert_id:event.alert_id,title:'氨氮相关预警',severity:'WARNING',status:'ACTIVE',handling:'NONE',threshold_text:'冻结氨风险依据',value:null,unit:null,triggered_at:'2026-11-19T01:00:00Z',recovered_at:null},logs:[{at:'2026-11-19T01:00:00Z',kind:'OPENED',measure_labels:[]}]}):old(path))
 await showPondOverview();fireEvent.click(screen.getByRole('button',{name:/查看全部预警与处置/}))
 const list=await screen.findByRole('region',{name:'塘口预警中心'})
 fireEvent.click(within(list).getAllByRole('button',{name:'关闭本次声音'}).at(-1)!)
 fireEvent.click(within(list).getByRole('button',{name:'查看原因'}))
 expect(await screen.findByText('冻结氨风险依据')).toBeVisible()
 expect(api.request.mock.calls.some(([path])=>path===`/screens/${pondIds.base}/ponds/${pondIds.a}/alerts/${event.alert_id}/explanation`)).toBe(true)
 fireEvent.click(screen.getByRole('button',{name:'返回预警列表'}))
 expect(within(list).getByText('本浏览器本次声音已关闭')).toBeVisible()
 fireEvent.click(within(list).getByRole('button',{name:'查看原因'}));await screen.findByText('冻结氨风险依据')
 fireEvent.change(screen.getByLabelText('选择塘口'),{target:{value:pondIds.b}})
 expect(screen.queryByText('冻结氨风险依据')).toBeNull()
 expect(api.request.mock.calls.every(([path])=>!String(path).includes('/organizations/'))).toBe(true)
})

it('线上形状（预警行带 display_state/handling、可疑读数、通道带总线地址、设备带 config_pending）照常出读数与预警，不停在“正在读取本塘数据”',async()=>{
 const value=pondSnapshot()
 const alert={...value.alert_page!.items[0],display_state:'CLAIMED',handling:'CLAIMED'}
 value.alerts=[alert];value.alert_page!.items=[alert]
 value.channels=value.channels.map(channel=>({...channel,bus_id:'rs485-1',modbus_address:3}))
 value.observations=value.observations.map(row=>({...row,quality:'SUSPECT'}))
 value.devices=value.devices.map(device=>({...device,config_pending:true}))
 api.request.mockImplementation((path:string)=>Promise.resolve(path.endsWith('/ponds')?pondCatalog():path.includes('/snapshot')?value:pondCritical(new URLSearchParams(path.split('?')[1]).get('exclude_unit_id')??'')))
 await showPondOverview()
 await waitFor(()=>expect(screen.getByRole('region',{name:'传感器最近读数'})).toHaveTextContent('6.25'))
 expect(screen.queryByText('正在读取本塘数据…')).not.toBeInTheDocument()
 expect(screen.getByRole('region',{name:'传感器最近读数'})).toHaveTextContent('（地址3）')
 expect(screen.getByRole('region',{name:'本塘预警摘要'})).toHaveTextContent('处理中')
 expect(screen.getByLabelText('当前塘口监测概览')).not.toHaveTextContent('—')
 // 读到数据后不再反复请求塘口目录（目录轮询间隔 30 秒）
 expect(api.request.mock.calls.filter(([path])=>String(path).endsWith('/ponds'))).toHaveLength(1)
})
