import { fireEvent, render, screen, within } from '@testing-library/react'
import CommandScreen from './CommandScreen'
import { PermissionContext } from './PermissionContext'
import type { FunctionAccess } from './functionPermissions'
import { okAnalysis, pondCatalog, pondCritical, pondIds, pondSnapshot } from './screenPond.fixtures'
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
beforeEach(()=>{api.mode='api';window.localStorage.clear();api.request.mockReset();api.request.mockImplementation((path:string)=>Promise.resolve(path.endsWith('/ponds')?pondCatalog():path.includes('/snapshot')?pondSnapshot(pondIds.a,okAnalysis):pondCritical(new URLSearchParams(path.split('?')[1]).get('exclude_unit_id')??'')))})
afterEach(()=>{vi.unstubAllEnvs()})

it('选塘后出现面板，点“查看依据”打开弹窗',async()=>{
 vi.stubEnv('VITE_ADMIN_MODE','api')
 render(<PermissionContext.Provider value={access}><CommandScreen account={{farmEnabled:true,displayName:'看屏人',roles:['VIEWER']}} scope="base" title="塘口监测" stations={stations} selectedId={pondIds.base} data={null}/></PermissionContext.Provider>)
 await screen.findByRole('option',{name:'34号塘'})
 expect(screen.queryByRole('region',{name:'AI 水质分析'})).toBeNull()
 fireEvent.change(screen.getByLabelText('选择塘口'),{target:{value:pondIds.a}})
 const panel=await screen.findByRole('region',{name:'AI 水质分析'})
 fireEvent.click(within(panel).getByRole('button',{name:'查看依据'}))
 const dialog=await screen.findByRole('dialog',{name:'AI 水质分析依据'})
 expect(within(dialog).getByRole('heading',{name:'AI 水质分析依据'})).toBeInTheDocument()
 expect(dialog).toHaveTextContent('不是探头实测')
 expect(dialog).toHaveTextContent('当前塘口：34号塘')
})
