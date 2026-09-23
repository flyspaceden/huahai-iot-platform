import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ScreenWorkspace from './ScreenWorkspace'
const api=vi.hoisted(()=>({mode:'api',read:vi.fn(),mutate:vi.fn()}))
vi.mock('./api',()=>({adminApi:api}))
const user={displayName:'基地查看者',roles:['VIEWER']}
beforeEach(()=>{api.read.mockReset();window.history.replaceState({},'','/screens');vi.stubGlobal('fetch',vi.fn().mockResolvedValue({ok:true,json:async()=>({features:Array.from({length:34},(_,index)=>({properties:{name:`地区-${index}`},geometry:{type:'Polygon',coordinates:[[[110,20],[115,20],[115,25],[110,25],[110,20]]]}}))})}))})
afterEach(()=>{vi.useRealTimers();vi.unstubAllGlobals()})
describe('authorized screens',()=>{
 it('shows only server directory and no configuration controls for viewers',async()=>{api.read.mockResolvedValue({items:[{station_id:'one',station_name:'甲基地',slug:'alpha',status:'ACTIVE',published_revision_id:'r'}],total:1});render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>);expect(await screen.findByRole('heading',{name:'甲基地',level:2})).toBeInTheDocument();expect(screen.queryByText('配置大屏')).not.toBeInTheDocument();expect(screen.getAllByText('打开基地大屏 →')[0]).toHaveAttribute('href','/screens/base/alpha')})
 it('does not offer a broken big-screen link before publication',async()=>{api.read.mockResolvedValue({items:[{station_id:'one',organization_id:'org-a',station_name:'待发布基地',slug:'alpha',status:'ACTIVE',can_configure:true}],total:1});render(<ScreenWorkspace user={{displayName:'公司管理员',roles:['ORG_ADMIN']}} onLogout={vi.fn()}/>);expect(await screen.findByRole('heading',{name:'待发布基地',level:2})).toBeInTheDocument();expect(screen.queryByText('打开基地大屏 →')).not.toBeInTheDocument();expect(screen.getByText('尚未发布，配置并发布后可打开大屏。')).toBeInTheDocument();expect(screen.getByText('配置大屏')).toHaveAttribute('href','/screen-settings/stations/one')})
 it('clears old directory before loading another page that fails',async()=>{api.read.mockResolvedValueOnce({items:[{station_id:'one',station_name:'甲基地',slug:'alpha'}],total:21}).mockResolvedValueOnce({station_count:1}).mockRejectedValueOnce(new Error('ROLE_FORBIDDEN')).mockRejectedValueOnce(new Error('ROLE_FORBIDDEN'));render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>);await screen.findByRole('heading',{name:'甲基地',level:2});fireEvent.click(screen.getByText('下一页'));await screen.findByRole('alert');expect(screen.queryAllByText('甲基地')).toHaveLength(0)})
 it('does not read shared legacy stream or admin snapshot for a fixed screen',async()=>{window.history.replaceState({},'','/screens/base/alpha');api.read.mockRejectedValue(new Error('SCREEN_NOT_FOUND'));render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>);await waitFor(()=>expect(screen.getByRole('alert')).toHaveTextContent('SCREEN_NOT_FOUND'));expect(api.read).toHaveBeenCalledTimes(1);expect(api.read).toHaveBeenCalledWith('/screens/alpha/bootstrap');expect(screen.queryByText('甲基地')).not.toBeInTheDocument()})
})

it('sends directory filters to both protected endpoints and resets paging',async()=>{
 api.read.mockImplementation((path:string)=>Promise.resolve(path.startsWith('/screens?')?{items:[],total:0,filters:{organizations:[{organization_id:'org-a',name:'甲公司'}],station_types:['CROP'],source_types:['DEVICE']}}:{station_count:0,test_station_count:0,field_station_count:0,gateway_count:0,sensor_count:0}))
 render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>)
 await screen.findByText('甲公司')
 fireEvent.change(screen.getByLabelText('公司'),{target:{value:'org-a'}})
 await waitFor(()=>expect(api.read).toHaveBeenCalledWith('/screens?limit=20&offset=0&organization_id=org-a'))
 expect(api.read).toHaveBeenCalledWith('/screen-overview?limit=20&offset=0&organization_id=org-a')
})
it('keeps V2 channels with the same metric separate in history requests',async()=>{
 window.history.replaceState({},'','/screens/base/alpha')
 api.read.mockImplementation((path:string)=>Promise.resolve(path.endsWith('/bootstrap')?{screen:{station_name:'甲基地'},station:{},revision:{revision_id:'r',config:{title:'甲基地',theme:'forest',font_size:'normal',layout:'standard',modules:['trends'],refresh_seconds:30,trend_hours:6}},metrics:[{code:41206,name:'溶解氧',unit:'mg/L'}]}:path.endsWith('/snapshot')?{revision_id:'r',observations:[{metric_code:41206,gateway_id:'g1',channel_id:'c1'},{metric_code:41206,gateway_id:'g2',channel_id:'c2'}],alerts:[]}: {revision_id:'r',items:[]}))
 render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>)
 const select=await screen.findByLabelText('本站通道')
 expect(select.querySelectorAll('option')).toHaveLength(3)
 expect(select.querySelectorAll('option')[1]).toHaveTextContent('溶解氧')
 fireEvent.change(select,{target:{value:'g2:c2'}})
 fireEvent.click(screen.getByText('查询历史'))
 await waitFor(()=>expect(api.read.mock.calls.some(([path])=>path.includes('/series?')&&path.includes('gateway_id=g2')&&path.includes('channel_id=c2')&&!path.includes('metric_code='))).toBe(true))
})

it('combined global-reader/company-admin identity sees configuration only for server-approved bases',async()=>{
 api.read.mockImplementation((path:string)=>Promise.resolve(path.startsWith('/screens?')?{items:[{station_id:'own',organization_id:'own-org',station_name:'本公司基地',slug:'own',can_configure:true},{station_id:'other',organization_id:'other-org',station_name:'其他公司基地',slug:'other',can_configure:false}],total:2}:{station_count:2}))
 render(<ScreenWorkspace user={{displayName:'组合身份',roles:['ORG_ADMIN','AUDITOR']}} onLogout={vi.fn()}/>)
 await screen.findByRole('heading',{name:'其他公司基地',level:2})
 expect(screen.getAllByText('配置大屏')).toHaveLength(1)
 expect(screen.getByText('配置大屏')).toHaveAttribute('href','/screen-settings/stations/own')
 expect(screen.getAllByText('公司模板')).toHaveLength(1)
 expect(screen.getByText('公司模板')).toHaveAttribute('href','/screen-settings/organizations/own-org')
})

it('labels V2 observations in the saved draft preview using metric metadata',async()=>{
 window.history.replaceState({},'','/screen-settings/stations/base-a')
 const config={schema_version:1,title:'阳江设备联调点',company_name:'华海AI农业物联网',footer:'现场数据待核验',theme:'ocean',font_size:'normal',layout:'standard',modules:['metrics'],metric_codes:[],refresh_seconds:30,trend_hours:24}
 api.read.mockImplementation((path:string)=>Promise.resolve(path.endsWith('/screen-draft')?{screen:{station_name:'阳江设备联调点',organization_id:'org-a',version:1},draft:{version:1,config},metrics:[{code:41301,name:'土壤温度',unit:'℃'}],available_channels:[]}: {items:[]}))
 api.mutate.mockReset()
 api.mutate.mockResolvedValue({draft:{config},snapshot:{observations:[{metric_code:41301,sensor_id:'sensor-a',value:28.5,quality:'SUSPECT'}],alerts:[]},station:{gateway_count:1,sensor_count:2}})
 render(<ScreenWorkspace user={{displayName:'平台管理员',roles:['PLATFORM_SUPER_ADMIN']}} onLogout={vi.fn()}/>)
 fireEvent.click(await screen.findByText('预览已保存草稿'))
 expect(await screen.findByRole('heading',{name:'土壤温度'})).toBeInTheDocument()
 expect(screen.queryByRole('heading',{name:'41301'})).not.toBeInTheDocument()
 expect(screen.getByText('传感器 sensor-a')).toBeInTheDocument()
})
