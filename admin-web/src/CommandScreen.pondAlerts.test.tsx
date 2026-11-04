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
it('只看大屏账号通过screen专用授权目录手选塘与受控预警，不调用Farm/旧忽略unit路由',async()=>{vi.stubEnv('VITE_ADMIN_MODE','api');render(<PermissionContext.Provider value={access}><CommandScreen account={{farmEnabled:true,displayName:"看屏人",roles:["VIEWER"]}} scope="base" title="塘口监测" stations={stations} selectedId={pondIds.base} data={null}/></PermissionContext.Provider>);await screen.findByRole('option',{name:'34号塘'});expect(screen.getByLabelText('选择塘口')).toHaveValue('');fireEvent.click(screen.getByRole('button',{name:/查看全部预警与处置/}));expect(await screen.findByRole('region',{name:'本基地紧急预警'})).toBeInTheDocument();fireEvent.click(screen.getByRole('button',{name:'关闭详情，返回大屏'}));fireEvent.change(screen.getByLabelText('选择塘口'),{target:{value:pondIds.a}});fireEvent.click(screen.getByRole('button',{name:/查看全部预警与处置/}));await waitFor(()=>expect(screen.getByRole('region',{name:'本基地其他塘紧急预警'})).toHaveTextContent('35号塘'));expect(within(screen.getByRole('region',{name:'塘口预警中心'})).getByText('34号塘')).toBeVisible();expect(api.request.mock.calls.some(([path])=>path==='/screens/'+pondIds.base+'/ponds/'+pondIds.a+'/snapshot')).toBe(true);expect(api.request.mock.calls.every(([path])=>String(path).startsWith('/screens/'+pondIds.base+'/'))).toBe(true);expect(api.request.mock.calls.every(([,options])=>!options?.method||options.method==='GET')).toBe(true);expect(screen.getByText('声音未开启')).toBeVisible();fireEvent.click(within(screen.getByRole('region',{name:'本基地其他塘紧急预警'})).getByRole('button',{name:'查看该塘'}));expect(screen.queryByRole('dialog',{name:'预警与处置'})).not.toBeInTheDocument();fireEvent.change(screen.getByLabelText('选择塘口'),{target:{value:pondIds.a}});expect(screen.queryByRole('dialog',{name:'预警与处置'})).not.toBeInTheDocument()})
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
