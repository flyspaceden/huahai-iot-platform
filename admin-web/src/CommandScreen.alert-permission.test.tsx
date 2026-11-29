import {act,render,screen} from '@testing-library/react'
import {expect,it,vi} from 'vitest'
vi.hoisted(()=>{vi.stubEnv('VITE_ADMIN_MODE','api')})
import CommandScreen from './CommandScreen'
import {PermissionContext} from './PermissionContext'
import {pondCatalog,pondIds,pondSnapshot} from './screenPond.fixtures'
vi.mock('./useScreenPond',()=>({useScreenPond:()=>{
 const catalog=pondCatalog(),snapshot=pondSnapshot();snapshot.alerts=[];snapshot.alert_page=null;snapshot.module_status.alerts='FORBIDDEN';snapshot.summary.active_alert_count=null
 return {catalog,selected:pondIds.a,snapshot,critical:null,criticalError:'',message:'',catalogBusy:false,select:vi.fn(),refresh:vi.fn(),scope:{epoch:1}}
}}))
vi.mock('./WaterMonitor',()=>({useWaterMonitor:()=>({snapshot:null,error:'',refresh:vi.fn()})}))
vi.mock('./RemoteSensing',()=>({default:()=>null,useRemoteCatalog:()=>({items:[],jobs:[],status:'ready'})}))
vi.mock('./ScreenMap',()=>({default:()=>null}))
vi.mock('./ScreenCapabilities',()=>({default:()=>null}))
vi.mock('./PlatformTelemetry',async()=>({...await vi.importActual('./PlatformTelemetry'),default:()=>null}))
vi.mock('./PathogenKnowledge',()=>({default:()=>null}))
vi.mock('./AquaticFeedKnowledge',()=>({default:()=>null}))
vi.mock('./ScreenLunarCalendar',()=>({default:()=>null}))
vi.mock('./PondAlertCenter',()=>({default:()=>null,PondAlertCenter:()=>null}))
it('无预警查看权限时摘要不能声称没有提醒',async()=>{
 vi.stubEnv('VITE_ADMIN_MODE','api')
 render(<PermissionContext.Provider value={{surface_mode:'SCREEN_ONLY',effective_permissions:['surface.screen.access'],route_permissions:[]}}><CommandScreen account={{farmEnabled:true,displayName:'看屏人',roles:['VIEWER']}} scope="base" title="塘口" stations={[{station_id:pondIds.base,organization_id:pondIds.organization,station_name:'甲基地'}]} selectedId={pondIds.base} data={null}/></PermissionContext.Provider>)
 await act(async()=>{})
 expect(screen.getByRole('region',{name:'AI预警与处置'})).toBeVisible()
 expect(screen.queryByText('当前无待处置提醒')).not.toBeInTheDocument();expect(screen.getByRole('region',{name:'AI预警与处置'})).toHaveTextContent('当前无权查看此栏目')
 vi.unstubAllEnvs()
})
