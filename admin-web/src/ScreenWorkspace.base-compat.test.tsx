import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ScreenWorkspace, { ScreenView } from './ScreenWorkspace'
const api=vi.hoisted(()=>({mode:'api',read:vi.fn(),mutate:vi.fn()}))
vi.mock('./api',()=>({adminApi:api}))
const user={displayName:'基地查看者',roles:['VIEWER']}
it.each(['PLATFORM_SUPER_ADMIN','VIEWER'])('keeps the account/navigation actions for %s and preserves the original permission gates',async role=>{
 window.history.replaceState({},'','/screens/base/alpha')
 api.read.mockImplementation((path:string)=>Promise.resolve(path.endsWith('/bootstrap')?{screen:{station_name:'正式基地'},station:{station_id:'ordinary-base'},revision:{revision_id:'r',config:{title:'正式基地',modules:['metrics'],refresh_seconds:30,trend_hours:6}}}:{revision_id:'r',observations:[],alerts:[],module_status:{metrics:'NO_DATA',alerts:'NO_DATA'}}))
 const logout=vi.fn().mockResolvedValue(undefined)
 render(<ScreenWorkspace user={{displayName:'当前账号',roles:[role]}} onLogout={logout}/>)
 await screen.findByRole('heading',{name:'正式基地'})
 const nav=document.querySelector('.screens-nav')!
 expect(nav).toHaveTextContent('华海AI农业物联网 · 基地大屏目录')
 expect(nav).toHaveTextContent('当前账号')
 expect(nav).toHaveTextContent('更换手机号')
 expect(nav).toHaveTextContent('退出')
 for(const label of ['平台总屏','管理后台','新增网关接入'])expect(nav.textContent?.includes(label)).toBe(role==='PLATFORM_SUPER_ADMIN')
 fireEvent.click(screen.getByRole('button',{name:'更换手机号'}))
 expect(screen.getByRole('region',{name:'更换手机号'})).toBeVisible()
 fireEvent.click(screen.getByRole('button',{name:'关闭'}))
 expect(screen.queryByRole('region',{name:'更换手机号'})).not.toBeInTheDocument()
 fireEvent.click(screen.getByRole('button',{name:'退出'}))
 expect(logout).toHaveBeenCalledOnce()
})
it.each([[null,false],['+86139****1111',true]])('只能进大屏的账号：手机号 %s 时“更换手机号”显示 %s', async (phone,shown) => {
 window.history.replaceState({}, '', '/screens')
 api.read.mockImplementation((path:string)=>Promise.resolve(path==='/me'?{phone_masked:phone}:{ items: [], total: 0 }))
 render(<ScreenWorkspace user={{ displayName: '东平大厅屏', roles: ['VIEWER'],
  functionAccess: { surface_mode: 'SCREEN_ONLY', effective_permissions: ['screen:read', 'surface.screen.access'] } }} onLogout={vi.fn()} />)
 await waitFor(()=>expect(api.read).toHaveBeenCalledWith('/me'))
 if(shown)expect(await screen.findByRole('button', { name: '更换手机号' })).toBeInTheDocument()
 else expect(screen.queryByRole('button', { name: '更换手机号' })).not.toBeInTheDocument()
})
it('只有大屏授权时隐藏管理后台入口', async () => {
 window.history.replaceState({}, '', '/screens')
 api.read.mockResolvedValue({ items: [], total: 0 })
 render(<ScreenWorkspace user={{ displayName: '值班员', roles: ['ORG_ADMIN'],
  functionAccess: { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.screen.access'] } }} onLogout={vi.fn()} />)
 expect(screen.queryByRole('link', { name: '管理后台' })).not.toBeInTheDocument()
 expect(screen.queryByRole('link', { name: '新增网关接入' })).not.toBeInTheDocument()
})
it.each(['VIEWER','STATION_OPERATOR','ORG_ADMIN','PLATFORM_SUPER_ADMIN','AUDITOR','INSPECTOR','AI_ANALYST','REVIEWER','CONTROL_OPERATOR'])('获授权的 %s 都能看到公开商城入口，顶部来源说明替换为AI农贸市场',async(role)=>{
 window.history.replaceState({},'','/screens/base/alpha')
 api.read.mockImplementation((path:string)=>Promise.resolve(path.endsWith('/bootstrap')?{screen:{station_name:'授权基地'},station:{station_id:'ordinary-base',province:'广东省'},revision:{revision_id:'r',config:{title:'授权基地',modules:[],theme:'forest',font_size:'normal',layout:'standard',refresh_seconds:30,trend_hours:6}}}:{revision_id:'r',observations:[],alerts:[],module_status:{}}))
 render(<ScreenWorkspace user={{displayName:'用户',roles:[role]}} onLogout={vi.fn()}/>)
 const link=await screen.findByRole('link',{name:'爱买买（新标签打开）'})
 expect(link).toHaveAttribute('href','https://ai-maimai.com/explore?from=iot-screen')
 expect(link).toHaveAttribute('target','_blank')
 expect(link).toHaveAttribute('rel','noopener noreferrer')
 expect(link.closest('.command-brandbar')).not.toBeNull()
 const market=screen.getByRole('link',{name:'AI农贸市场（新标签打开）'})
 expect(market).toHaveAttribute('href','https://market.huahainongke.com/')
 expect(market).toHaveAttribute('target','_blank')
 expect(market).toHaveAttribute('rel','noopener noreferrer')
 expect(market.closest('.command-outbound-links')).not.toBeNull()
 expect(market.closest('.command-context')).toBeNull()
 expect(screen.getByText('当前查看').closest('.command-context')).toHaveTextContent('授权基地')
 expect(screen.getByText('当前查看').closest('.command-navigation')).toHaveTextContent('当前范围：仅 授权基地')
 expect(screen.getByText('当前查看').closest('.command-brandbar')).toBeNull()
 expect(screen.getByRole('button',{name:'农事知识库'})).toBeInTheDocument()
 expect(screen.queryByRole('link',{name:'进入公司网站'})).not.toBeInTheDocument()
 expect(api.read.mock.calls.every(([path])=>String(path).startsWith('/screens/alpha/'))).toBe(true)
})
it('基地大屏按实体探头去重计数，不把多个指标或旧版档案数当探头数',()=>{
 const channels=[{gateway_id:'g1',channel_id:'a',asset_id:'soil'},{gateway_id:'g1',channel_id:'b',asset_id:'soil'},{gateway_id:'g1',channel_id:'c',asset_id:'ph'},{gateway_id:'g1',channel_id:'d',asset_id:'ec'},{gateway_id:'g1',channel_id:'e',asset_id:'do'}]
 render(<ScreenView station="阳江" stationDetails={{sensor_count:2}} channels={channels} config={{schema_version:1,title:'阳江',company_name:'华海',footer:'',theme:'forest',font_size:'normal',layout:'standard',modules:[],metric_codes:[],refresh_seconds:30,trend_hours:6,channel_refs:[{gateway_id:'g1',channel_id:'a'}]}}/>)
 const card=screen.getByText('采集探头').closest('article')!
 expect(card).toHaveTextContent('4')
 expect(card).toHaveTextContent('已生效配置中的实体探头')
})
beforeEach(()=>{api.read.mockReset();window.history.replaceState({},'','/screens');vi.stubGlobal('fetch',vi.fn().mockResolvedValue({ok:true,json:async()=>({features:Array.from({length:34},(_,index)=>({properties:{name:`地区-${index}`},geometry:{type:'Polygon',coordinates:[[[110,20],[115,20],[115,25],[110,25],[110,20]]]}}))})}))})
afterEach(()=>{vi.useRealTimers();vi.unstubAllGlobals()})
it('keeps a weekly history selection through a temporary live snapshot failure, but clears it on lost access',async()=>{
 vi.useFakeTimers()
 window.history.replaceState({},'','/screens/base/alpha')
 let snapshots=0
 const start=Date.parse('2026-10-19T00:00:00Z')
 api.read.mockImplementation((path:string)=>{
  if(path.endsWith('/bootstrap'))return Promise.resolve({screen:{station_name:'甲基地'},station:{},revision:{revision_id:'r',config:{title:'甲基地',modules:['metrics','trends'],refresh_seconds:30,trend_hours:6}},metrics:[{code:41206,name:'溶解氧',unit:'mg/L'}]})
  if(path.endsWith('/snapshot')){
   snapshots+=1
   if(snapshots===2)return Promise.reject(new Error('ADMIN_HTTP_504'))
   if(snapshots===4)return Promise.reject(new Error('ROLE_FORBIDDEN'))
   return Promise.resolve({revision_id:'r',observations:[{gateway_id:'g1',channel_id:'c1',metric_code:41206,value:5.34,quality:'GOOD'}],alerts:[]})
  }
  if(path.includes('/series?'))return Promise.resolve({revision_id:'r',aggregated:true,sample_count:57,items:Array.from({length:48},(_,index)=>({bucket_index:index,time_from_ms:start+index*12600000,time_to_ms:start+(index+1)*12600000,value:4.5,quality:'GOOD',sample_count:1,latest_value:5.34,latest_observed_at_ms:start+(index+1)*12600000-1000,latest_quality:'GOOD'}))})
  return Promise.resolve({items:[]})
 })
 render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>)
 await act(async()=>{await vi.advanceTimersByTimeAsync(0)})
 fireEvent.click(screen.getByRole('button',{name:'全部指标与趋势'}))
 await act(async()=>{await vi.advanceTimersByTimeAsync(0)})
 fireEvent.change(screen.getByLabelText('趋势时间范围'),{target:{value:'168'}})
 fireEvent.click(screen.getByRole('button',{name:'查询历史'}))
 await act(async()=>{await vi.advanceTimersByTimeAsync(0)})
 expect(screen.getByLabelText('趋势时间范围')).toHaveValue('168')
 await act(async()=>{await vi.advanceTimersByTimeAsync(30000)})
 expect(screen.getByText(/实时数据刷新失败，当前保留上一次结果/)).toBeInTheDocument()
 expect(screen.getByRole('region',{name:'AI预警与处置'})).toHaveAttribute('data-level','unknown')
 expect(screen.queryByText('当前无待处置记录')).not.toBeInTheDocument()
 expect(screen.getByLabelText('趋势时间范围')).toHaveValue('168')
 expect(screen.getByRole('img',{name:'所选物理通道历史趋势'})).toBeInTheDocument()
 await act(async()=>{await vi.advanceTimersByTimeAsync(30000)})
 expect(screen.queryByText(/实时数据刷新失败/)).not.toBeInTheDocument()
 expect(screen.getByLabelText('趋势时间范围')).toHaveValue('168')
 await act(async()=>{await vi.advanceTimersByTimeAsync(30000)})
 expect(screen.getByRole('alert')).toHaveTextContent('当前账号没有此项权限')
 expect(screen.queryByRole('img',{name:'所选物理通道历史趋势'})).not.toBeInTheDocument()
})
describe('authorized screens',()=>{
 it('shows only server directory and no configuration controls for viewers',async()=>{api.read.mockResolvedValue({items:[{station_id:'one',station_name:'甲基地',slug:'alpha',status:'ACTIVE',published_revision_id:'r',source_type:'ADMIN_MANAGED'}],total:1});render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>);expect(await screen.findByRole('heading',{name:'甲基地',level:2})).toBeInTheDocument();expect(screen.queryByText('配置大屏')).not.toBeInTheDocument();expect(screen.getAllByText('打开基地大屏 →')[0]).toHaveAttribute('href','/screens/base/alpha');expect(screen.getByRole('navigation',{name:'当前页已发布基地快捷入口'}).querySelector('a')).toHaveAttribute('href','/screens/base/alpha');expect(screen.getByText(/管理建档/)).toBeInTheDocument()})
 it('does not offer a broken big-screen link before publication',async()=>{api.read.mockResolvedValue({items:[{station_id:'one',organization_id:'org-a',station_name:'待发布基地',slug:'alpha',status:'ACTIVE',can_configure:true}],total:1});render(<ScreenWorkspace user={{displayName:'公司管理员',roles:['ORG_ADMIN']}} onLogout={vi.fn()}/>);expect(await screen.findByRole('heading',{name:'待发布基地',level:2})).toBeInTheDocument();expect(screen.queryByText('打开基地大屏 →')).not.toBeInTheDocument();expect(screen.getByText('尚未发布，配置并发布后可打开大屏。')).toBeInTheDocument();expect(screen.getByText('配置大屏')).toHaveAttribute('href','/screen-settings/stations/one')})
 it('clears old directory before loading another page that fails',async()=>{api.read.mockResolvedValueOnce({items:[{status:'ACTIVE',station_id:'one',station_name:'甲基地',slug:'alpha'}],total:21}).mockRejectedValueOnce(new Error('ROLE_FORBIDDEN'));render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>);await screen.findByRole('heading',{name:'甲基地',level:2});fireEvent.click(screen.getByText('下一页'));await screen.findByRole('alert');expect(screen.queryAllByText('甲基地')).toHaveLength(0)})
 it('does not read shared legacy stream or admin snapshot for a fixed screen',async()=>{window.history.replaceState({},'','/screens/base/alpha');api.read.mockRejectedValue(new Error('SCREEN_NOT_FOUND'));render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>);await waitFor(()=>expect(screen.getByRole('alert')).toHaveTextContent('资料不存在或当前不可访问'));expect(api.read).toHaveBeenCalledTimes(1);expect(api.read).toHaveBeenCalledWith('/screens/alpha/bootstrap',expect.any(AbortSignal));expect(screen.queryByText('甲基地')).not.toBeInTheDocument()})
})

it('sends directory filters to one atomic endpoint and resets paging',async()=>{
 api.read.mockImplementation((_path:string)=>Promise.resolve({...{items:[],total:0,filters:{organizations:[{organization_id:'org-a',name:'甲公司'}],station_types:['CROP'],source_types:['DEVICE']}},overview:{station_count:0,test_station_count:0,field_station_count:0,gateway_count:0,sensor_count:0}}))
 render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>)
 await screen.findByText('甲公司')
 fireEvent.change(screen.getByLabelText('公司'),{target:{value:'org-a'}})
 await waitFor(()=>expect(api.read).toHaveBeenCalledWith('/screens?limit=20&offset=0&include_overview=true&organization_id=org-a',expect.any(AbortSignal)))
})
it('keeps V2 channels with the same metric separate in history requests',async()=>{
 window.history.replaceState({},'','/screens/base/alpha')
 api.read.mockImplementation((path:string)=>Promise.resolve(path.endsWith('/bootstrap')?{screen:{station_name:'甲基地'},station:{},revision:{revision_id:'r',config:{title:'甲基地',theme:'forest',font_size:'normal',layout:'standard',modules:['trends'],refresh_seconds:30,trend_hours:6}},metrics:[{code:41206,name:'溶解氧',unit:'mg/L'}]}:path.endsWith('/snapshot')?{revision_id:'r',observations:[{metric_code:41206,gateway_id:'g1',channel_id:'c1'},{metric_code:41206,gateway_id:'g2',channel_id:'c2'}],alerts:[]}: {revision_id:'r',items:[]}))
 render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>)
 fireEvent.click(await screen.findByRole('button',{name:'全部指标与趋势'}))
 const select=await screen.findByLabelText('本站通道')
 expect(select.querySelectorAll('option')).toHaveLength(3)
 expect(select.querySelectorAll('option')[1]).toHaveTextContent('溶解氧')
 fireEvent.change(select,{target:{value:'g2:c2'}})
 fireEvent.click(screen.getByText('查询历史'))
 await waitFor(()=>expect(api.read.mock.calls.some(([path])=>path.includes('/series?')&&path.includes('gateway_id=g2')&&path.includes('channel_id=c2')&&!path.includes('metric_code='))).toBe(true))
})

it('does not draw an incomplete trend when the window exceeds the limit',async()=>{
 window.history.replaceState({},'','/screens/base/alpha')
 let seriesCalls=0
 api.read.mockImplementation((path:string)=>{
  if(path.endsWith('/bootstrap'))return Promise.resolve({screen:{station_name:'甲基地'},station:{},revision:{revision_id:'r',config:{title:'甲基地',theme:'forest',font_size:'normal',layout:'standard',modules:['trends'],refresh_seconds:30,trend_hours:6}},metrics:[{code:41206,name:'溶解氧',unit:'mg/L'}]})
  if(path.endsWith('/snapshot'))return Promise.resolve({revision_id:'r',observations:[{metric_code:41206,gateway_id:'g1',channel_id:'c1'}],alerts:[],module_status:{metrics:'OK'}})
  if(path.includes('/series?')){seriesCalls+=1;return seriesCalls===1?Promise.reject(new Error('TELEMETRY_RESULT_TOO_LARGE')):Promise.resolve({revision_id:'r',items:[{observed_at:'2026-09-23T01:00:00Z',value:6.1},{observed_at:'2026-09-23T01:30:00Z',value:6.3}]})}
  return Promise.reject(new Error('unexpected request'))
 })
 render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>)
 fireEvent.click(await screen.findByRole('button',{name:'全部指标与趋势'}))
 fireEvent.change(await screen.findByLabelText('本站通道'),{target:{value:'g1:c1'}})
 fireEvent.click(screen.getByText('查询历史'))
 expect(await screen.findByText('所选时间窗超过安全查询上限，未生成不完整趋势。')).toBeInTheDocument()
 expect(screen.queryByRole('img',{name:'所选物理通道历史趋势'})).not.toBeInTheDocument()
 fireEvent.click(screen.getByText('改查最近 1 小时'))
 await waitFor(()=>expect(seriesCalls).toBe(2))
 const retryPath=api.read.mock.calls.filter(([path])=>String(path).includes('/series?'))[1][0] as string
 const retryQuery=new URLSearchParams(retryPath.split('?')[1])
 expect((Date.parse(retryQuery.get('time_to')!)-Date.parse(retryQuery.get('time_from')!))/3600000).toBeCloseTo(1,2)
 expect(screen.getByLabelText('趋势时间范围')).toHaveValue('1')
 expect(screen.getByRole('img',{name:'所选物理通道历史趋势'})).toBeInTheDocument()
})

it('uses bounded V2 buckets and leaves an empty bucket as a line gap',async()=>{
 window.history.replaceState({},'','/screens/base/alpha')
 const start=Date.parse('2026-09-23T00:00:00Z')
 const items=Array.from({length:48},(_,index)=>({bucket_index:index,time_from_ms:start+index*450000,time_to_ms:start+(index+1)*450000,value:[0,1,3,4].includes(index)?20+index:null,quality:index===3?'SUSPECT':index===2?'MISSING':'GOOD',sample_count:[0,1,3,4].includes(index)?100:0,source_types:['DEVICE']}))
 api.read.mockImplementation((path:string)=>Promise.resolve(path.endsWith('/bootstrap')?{screen:{station_name:'甲基地'},station:{},revision:{revision_id:'r',config:{title:'甲基地',theme:'forest',font_size:'normal',layout:'standard',modules:['trends'],refresh_seconds:30,trend_hours:6}}}:path.endsWith('/snapshot')?{revision_id:'r',observations:[{metric_code:41206,gateway_id:'g1',channel_id:'c1'}],alerts:[]}:{revision_id:'r',items,aggregated:true,sample_count:400}))
 render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>)
 fireEvent.click(await screen.findByRole('button',{name:'全部指标与趋势'}))
 fireEvent.change(await screen.findByLabelText('本站通道'),{target:{value:'g1:c1'}})
 fireEvent.click(screen.getByText('查询历史'))
 await screen.findByText(/完整时间窗内 400 条有效观测/)
 const request=api.read.mock.calls.find(([path])=>String(path).includes('/series?'))?.[0] as string
 expect(request).toContain('buckets=48')
 expect(document.querySelectorAll('.trend-chart polyline')).toHaveLength(2)
 expect(document.querySelectorAll('.trend-chart circle')).toHaveLength(4)
 fireEvent.change(screen.getByLabelText('趋势时间范围'),{target:{value:'24'}})
 expect(screen.queryByRole('img',{name:'所选物理通道历史趋势'})).not.toBeInTheDocument()
 fireEvent.click(screen.getByText('查询历史'))
 await waitFor(()=>expect(api.read.mock.calls.filter(([path])=>String(path).includes('/series?'))).toHaveLength(2))
 const second=api.read.mock.calls.filter(([path])=>String(path).includes('/series?'))[1][0] as string
 const parameters=new URLSearchParams(second.split('?')[1])
 expect((Date.parse(parameters.get('time_to')!)-Date.parse(parameters.get('time_from')!))/3600000).toBeCloseTo(24,2)
 expect(parameters.get('buckets')).toBe('48')
})

it('can query a published applied channel even when the latest snapshot has no reading',async()=>{
 window.history.replaceState({},'','/screens/base/alpha')
 api.read.mockImplementation((path:string)=>Promise.resolve(path.endsWith('/bootstrap')?{screen:{station_name:'甲基地'},station:{},revision:{revision_id:'r',config:{title:'甲基地',theme:'forest',font_size:'normal',layout:'standard',modules:['trends'],refresh_seconds:30,trend_hours:6}},available_channels:[{gateway_id:'g1',channel_id:'c1',metric_code:41301,name:'土壤温度'}]}:path.endsWith('/snapshot')?{revision_id:'r',observations:[],alerts:[],module_status:{metrics:'NO_DATA'}}:{revision_id:'r',items:[],aggregated:true,sample_count:0}))
 render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>)
 fireEvent.click(await screen.findByRole('button',{name:'全部指标与趋势'}))
 const selector=await screen.findByLabelText('本站通道')
 expect(selector).toHaveTextContent('土壤温度')
 fireEvent.change(selector,{target:{value:'g1:c1'}})
 fireEvent.click(screen.getByText('查询历史'))
 await waitFor(()=>expect(api.read.mock.calls.some(([path])=>String(path).includes('/series?')&&String(path).includes('buckets=48')&&String(path).includes('channel_id=c1'))).toBe(true))
})

it('shows newest history first, pages detail rows, and reveals both hover guides',async()=>{
 window.history.replaceState({},'','/screens/base/alpha')
 const start=Date.parse('2026-09-23T00:00:00Z')
 const items=Array.from({length:22},(_,index)=>({time_from_ms:start+index*900000,time_to_ms:start+(index+1)*900000,value:index+1,minimum:index,maximum:index+2,quality:'GOOD',sample_count:3,source_types:['DEVICE']}))
 api.read.mockImplementation((path:string)=>Promise.resolve(path.endsWith('/bootstrap')?{screen:{station_name:'甲基地'},station:{},revision:{revision_id:'r',config:{title:'甲基地',theme:'forest',font_size:'normal',layout:'standard',modules:['trends'],refresh_seconds:30,trend_hours:6}},available_channels:[{gateway_id:'g1',channel_id:'c1',name:'土壤温度',unit:'℃'}]}:path.endsWith('/snapshot')?{revision_id:'r',observations:[],alerts:[]}:{revision_id:'r',items,aggregated:true,sample_count:66}))
 render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>)
 fireEvent.click(await screen.findByRole('button',{name:'全部指标与趋势'}))
 fireEvent.change(await screen.findByLabelText('本站通道'),{target:{value:'g1:c1'}})
 fireEvent.click(screen.getByText('查询历史'))
 const summary=await screen.findByText('查看观测明细（22 条，最新在前）')
 fireEvent.click(summary)
 const detail=summary.closest('details')!
 expect(detail.querySelectorAll('tbody tr')).toHaveLength(10)
 expect(detail.querySelector('tbody tr:first-child td')).toHaveTextContent('13:15')
 fireEvent.click(screen.getByRole('button',{name:'下一页'}))
 expect(detail.querySelector('tbody tr:first-child td')).toHaveTextContent('10:45')
 expect(detail).toHaveTextContent('第 2 / 3 页')
 const point=document.querySelector('.trend-point')!
 fireEvent.mouseEnter(point)
 expect(document.querySelectorAll('.trend-crosshair')).toHaveLength(2)
 expect(document.querySelector('.trend-tooltip')).toHaveTextContent('样本 3')
 fireEvent.mouseLeave(document.querySelector('.trend-chart-wrap')!)
 expect(document.querySelectorAll('.trend-crosshair')).toHaveLength(0)
})

it('distinguishes an unavailable metric feed from a genuine empty alert list',async()=>{
 window.history.replaceState({},'','/screens/base/alpha')
 api.read.mockImplementation((path:string)=>Promise.resolve(path.endsWith('/bootstrap')?{screen:{station_name:'甲基地'},station:{gateway_count:1},revision:{revision_id:'r',config:{title:'甲基地',theme:'forest',font_size:'normal',layout:'standard',modules:['metrics','alerts'],refresh_seconds:30,trend_hours:6}}}:{revision_id:'r',observations:[],alerts:[],module_status:{metrics:'UNAVAILABLE',alerts:'NO_DATA',inspections:'DISABLED'},data_truth:'FIELD_UNVERIFIED'}))
 render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>)
 expect(await screen.findByText('数据暂不可用，请稍后重试')).toBeInTheDocument()
 expect(screen.getByText('当前无待处置记录')).toBeInTheDocument()
 expect(screen.getByText('本站观测').closest('article')?.querySelector('strong')).toHaveTextContent('不可用')
 fireEvent.click(screen.getByRole('button',{name:'品质与安全检测'}))
 expect(screen.getByText('本基地未启用此栏目')).toBeInTheDocument()
})

it('keeps a stable metric order and marks old readings without claiming devices are offline',async()=>{
 window.history.replaceState({},'','/screens/base/alpha')
 const old=new Date(Date.now()-2*3600000).toISOString(),recent=new Date().toISOString()
 api.read.mockImplementation((path:string)=>Promise.resolve(path.endsWith('/bootstrap')?{screen:{station_name:'甲基地'},station:{},revision:{revision_id:'r',config:{title:'甲基地',theme:'forest',font_size:'normal',layout:'standard',modules:['metrics'],refresh_seconds:30,trend_hours:6}},metrics:[{code:1,name:'旧测点',unit:'℃'},{code:2,name:'新测点',unit:'℃'}]}:{revision_id:'r',observations:[{metric_code:1,value:1,observed_at:old,quality:'SUSPECT'},{metric_code:2,value:2,observed_at:recent,quality:'SUSPECT'}],alerts:[],module_status:{metrics:'OK'}}))
 render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>)
 fireEvent.click(await screen.findByRole('button',{name:'全部指标与趋势'}))
 await screen.findByRole('button',{name:/新测点趋势/})
 expect([...document.querySelectorAll('.telemetry-reading-name')].map(node=>node.textContent)).toEqual(['旧测点','新测点'])
 expect(document.querySelector('.telemetry-compactcard')).toHaveTextContent('距今2小时')
 expect(screen.getAllByText(/^采样 /).length).toBeGreaterThan(0)
 expect(screen.getByLabelText('当前基地运营概览')).toHaveTextContent('1 项近 1 小时 · 1 项较早读数')
})

it('identifies each physical probe by its reviewed point name, not by metric or channel ID alone',async()=>{
 window.history.replaceState({},'','/screens/base/alpha')
 const now=new Date().toISOString()
 const channels=[
  {gateway_id:'g1',channel_id:'old-temp',point_name:'阳江旧温湿度探头',name:'土壤温度',metric_code:41301,unit:'℃'},
  {gateway_id:'g1',channel_id:'new-temp',point_name:'阳江五插针桌面测点',name:'土壤温度',metric_code:41301,unit:'℃'},
 ]
 api.read.mockImplementation((path:string)=>Promise.resolve(path.endsWith('/bootstrap')?{
  screen:{station_name:'阳江设备联调点'},station:{},revision:{revision_id:'r',config:{title:'阳江设备联调点',theme:'ocean',font_size:'normal',layout:'standard',modules:['metrics','trends'],refresh_seconds:30,trend_hours:6}},available_channels:channels,metrics:[{code:41301,name:'土壤温度',unit:'℃'}]
 }:path.endsWith('/snapshot')?{
  revision_id:'r',observations:[{gateway_id:'g1',channel_id:'old-temp',metric_code:41301,value:26.7,observed_at:now},{gateway_id:'g1',channel_id:'new-temp',metric_code:41301,value:25.9,observed_at:now}],alerts:[],module_status:{metrics:'OK'}
 }:{revision_id:'r',items:[]}))
 render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>)
 fireEvent.click(await screen.findByRole('button',{name:'全部指标与趋势'}))
 await screen.findByRole('button',{name:'选择阳江五插针桌面测点的土壤温度趋势'})
 expect(screen.getByRole('button',{name:'选择阳江旧温湿度探头的土壤温度趋势'})).toHaveTextContent('26.7')
 expect(screen.getByRole('button',{name:'选择阳江五插针桌面测点的土壤温度趋势'})).toHaveTextContent('25.9')
 expect(screen.getByLabelText('本站通道')).toHaveTextContent('阳江旧温湿度探头 · 土壤温度')
 expect(screen.getByLabelText('本站通道')).toHaveTextContent('阳江五插针桌面测点 · 土壤温度')
})

it('omits device status from sensor history while preserving the published screen',async()=>{
 window.history.replaceState({},'','/screens/base/alpha')
 api.read.mockImplementation((path:string)=>Promise.resolve(path.endsWith('/bootstrap')?{screen:{station_name:'甲基地'},station:{gateway_count:2},revision:{revision_id:'r',config:{title:'甲基地',theme:'forest',font_size:'normal',layout:'standard',modules:['devices'],channel_refs:[{gateway_id:'g1',channel_id:'c1'}],refresh_seconds:30,trend_hours:6}},available_channels:[{gateway_id:'g1',channel_id:'c1',name:'土壤温度',unit:'℃'},{gateway_id:'g2',channel_id:'c2',name:'其他通道'}]}:{revision_id:'r',observations:[],alerts:[],devices:[{gateway_id:'g1',gateway_code:'网关一',online_status:'UNKNOWN'},{gateway_id:'g2',gateway_code:'网关二',online_status:'UNKNOWN'}],module_status:{devices:'OK'}}))
 render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>)
 fireEvent.click(await screen.findByRole('button',{name:'全部指标与趋势'}))
 const modal=screen.getByRole('dialog')
 expect(modal.querySelector('.telemetry-device-panel')).toBeNull()
 expect(modal.querySelector('.telemetry-lower')).toHaveClass('telemetry-lower--solo')
 expect(screen.queryByText('网关一')).not.toBeInTheDocument()
 expect(screen.queryByText('其他通道')).not.toBeInTheDocument()
 expect(screen.queryByText('已应用通道，不代表网关在线')).not.toBeInTheDocument()
})

it('combined global-reader/company-admin identity sees configuration only for server-approved bases',async()=>{
 api.read.mockImplementation((_path:string)=>Promise.resolve({...{items:[{status:'ACTIVE',station_id:'own',organization_id:'own-org',station_name:'本公司基地',slug:'own',can_configure:true},{status:'ACTIVE',station_id:'other',organization_id:'other-org',station_name:'其他公司基地',slug:'other',can_configure:false}],total:2},overview:{station_count:2}}))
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
 fireEvent.click(await screen.findByRole('button',{name:'全部指标与趋势'}))
 fireEvent.click(await screen.findByRole('button',{name:/土壤温度更多细节/}))
 expect(screen.queryByRole('heading',{name:'41301'})).not.toBeInTheDocument()
 expect(screen.getByText('sensor-a').closest('dd')).toHaveTextContent('sensor-a')
 expect(screen.queryByText(/质量存疑/)).not.toBeInTheDocument()
})

it('requires an explicit physical channel before saving selected-only mode',async()=>{
 window.history.replaceState({},'','/screen-settings/stations/base-a')
 const config={...{schema_version:1,title:'甲基地',company_name:'甲公司',footer:'',theme:'forest',font_size:'normal',layout:'standard',modules:['metrics'],metric_codes:[],channel_refs:[],refresh_seconds:30,trend_hours:6}}
 api.read.mockImplementation((path:string)=>Promise.resolve(path.endsWith('/screen-draft')?{screen:{station_name:'甲基地',organization_id:'org-a',version:1},draft:{version:1,config},available_channels:[{gateway_id:'g1',channel_id:'c1',name:'土壤温度',unit:'℃'}],metrics:[]}: {items:[]}))
 api.mutate.mockReset();api.mutate.mockResolvedValue({})
 render(<ScreenWorkspace user={{displayName:'管理员',roles:['PLATFORM_SUPER_ADMIN']}} onLogout={vi.fn()}/>)
 expect(await screen.findByRole('radio',{name:'展示全部已应用通道'})).toBeChecked()
 fireEvent.click(screen.getByRole('radio',{name:'只展示所选通道'}))
 expect(screen.getByText('请至少选择一条物理通道后保存。')).toBeInTheDocument()
 expect(screen.getByRole('button',{name:'保存草稿'})).toBeDisabled()
 expect(screen.getByRole('button',{name:'预览已保存草稿'})).toBeDisabled()
 fireEvent.click(screen.getByRole('checkbox',{name:/土壤温度 ·/}))
 expect(screen.getByRole('button',{name:'保存草稿'})).toBeEnabled()
 fireEvent.click(screen.getByRole('button',{name:'保存草稿'}))
 await waitFor(()=>expect(api.mutate).toHaveBeenCalledWith('/stations/base-a/screen-draft','PATCH',expect.objectContaining({config:expect.objectContaining({channel_refs:[{gateway_id:'g1',channel_id:'c1'}]})})))
})

it('loads existing selected channels and can explicitly restore all-channel mode',async()=>{
 window.history.replaceState({},'','/screen-settings/stations/base-a')
 const config={schema_version:1,title:'甲基地',company_name:'甲公司',footer:'',theme:'forest',font_size:'normal',layout:'standard',modules:['metrics'],metric_codes:[],channel_refs:[{gateway_id:'g1',channel_id:'c1'}],refresh_seconds:30,trend_hours:6}
 api.read.mockImplementation((path:string)=>Promise.resolve(path.endsWith('/screen-draft')?{screen:{station_name:'甲基地',organization_id:'org-a',version:1,published_revision_id:'r2',slug:'base-a'},draft:{version:2,config},available_channels:[{gateway_id:'g1',channel_id:'c1',name:'土壤温度'}],metrics:[]}: {items:[{revision_id:'r1',revision_no:1,config,published_at:'2026-09-23T00:00:00Z'},{revision_id:'r2',revision_no:2,config,published_at:'2026-09-24T04:00:00Z'}]}))
 api.mutate.mockReset();api.mutate.mockResolvedValue({})
 render(<ScreenWorkspace user={{displayName:'管理员',roles:['PLATFORM_SUPER_ADMIN']}} onLogout={vi.fn()}/>)
 expect(await screen.findByRole('radio',{name:'只展示所选通道'})).toBeChecked()
 expect(screen.getByLabelText('大屏配置状态')).toHaveTextContent('当前播放：第 2 版')
 expect(screen.getByText(/2026\/09\/24 12:00/)).toBeInTheDocument()
 fireEvent.click(screen.getByRole('radio',{name:'展示全部已应用通道'}))
 expect(screen.getByRole('button',{name:'保存草稿'})).toBeEnabled()
 fireEvent.click(screen.getByRole('button',{name:'保存草稿'}))
 await waitFor(()=>expect(api.mutate).toHaveBeenCalledWith('/stations/base-a/screen-draft','PATCH',expect.objectContaining({config:expect.objectContaining({channel_refs:[]})})))
})

it('does not discard an unsaved draft when reread is cancelled',async()=>{
 window.history.replaceState({},'','/screen-settings/stations/base-a')
 const config={schema_version:1,title:'甲基地',company_name:'甲公司',footer:'',theme:'forest',font_size:'normal',layout:'standard',modules:['metrics'],metric_codes:[],channel_refs:[],refresh_seconds:30,trend_hours:6}
 api.read.mockImplementation((path:string)=>Promise.resolve(path.endsWith('/screen-draft')?{screen:{station_name:'甲基地',organization_id:'org-a',version:1},draft:{version:1,config},available_channels:[],metrics:[]}: {items:[]}))
 const confirm=vi.fn().mockReturnValue(false);vi.stubGlobal('confirm',confirm)
 render(<ScreenWorkspace user={{displayName:'管理员',roles:['PLATFORM_SUPER_ADMIN']}} onLogout={vi.fn()}/>)
 fireEvent.change(await screen.findByRole('textbox',{name:'大屏标题'}),{target:{value:'未保存的新标题'}})
 fireEvent.click(screen.getByRole('button',{name:'重新读取'}))
 expect(confirm).toHaveBeenCalledOnce()
 expect(api.read).toHaveBeenCalledTimes(2)
 expect(screen.getByRole('textbox',{name:'大屏标题'})).toHaveValue('未保存的新标题')
})

it('renders a fixed base with the shared command layout and never loads a multi-base catalog',async()=>{
 window.history.replaceState({},'','/screens/base/alpha')
 api.read.mockImplementation((path:string)=>Promise.resolve(path.endsWith('/bootstrap')?{screen:{station_name:'独立基地'},station:{station_id:'a',province:'广东省'},revision:{revision_id:'r',config:{title:'自定义基地屏',company_name:'甲公司',theme:'slate',font_size:'large',layout:'wide',modules:['metrics'],refresh_seconds:60,trend_hours:24}}}:{revision_id:'r',observations:[],alerts:[],module_status:{metrics:'NO_DATA'}}))
 render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>)
 await screen.findByRole('heading',{name:'自定义基地屏'})
 expect(document.querySelector('.command-scope-base.command-theme-slate.command-font-large.command-layout-wide')).toBeInTheDocument()
 expect(screen.queryByRole('combobox',{name:'选择基地'})).not.toBeInTheDocument()
 expect(api.read.mock.calls.every(([path])=>String(path).startsWith('/screens/alpha/'))).toBe(true)
 fireEvent.click(screen.getByRole('button',{name:'全部指标与趋势'}))
 expect(screen.getByText('当前基地未启用历史趋势')).toBeInTheDocument()
})

const configFixtureForLanding = { title: '自己的基地', modules: [], theme: 'forest', font_size: 'normal', layout: 'standard', refresh_seconds: 30, trend_hours: 6 }
it.each(['/', '/screens/overview'])('旧账号停留在 %s 时只读用户自动进入自己唯一已发布的大屏', async path => {
 window.history.replaceState({}, '', path)
 api.read.mockImplementation((route: string) => Promise.resolve(route === '/screens?limit=2&offset=0'
  ? { total: 1, items: [{ station_id: 'own', organization_id: 'org', station_name: '自己的基地', slug: 'own', status: 'ACTIVE', published_revision_id: 'r' }] }
  : route.endsWith('/bootstrap') ? { screen: { station_name: '自己的基地' }, station: { station_id: 'own' }, revision: { revision_id: 'r', config: configFixtureForLanding } }
  : { revision_id: 'r', observations: [], alerts: [], module_status: {} }))
 render(<ScreenWorkspace user={user} onLogout={vi.fn()} />)
 await waitFor(() => expect(window.location.pathname).toBe('/screens/base/own'))
 expect(await screen.findByRole('link', { name: '爱买买（新标签打开）' })).toBeInTheDocument()
 expect(screen.queryByText('当前账号无权查看平台总屏。')).not.toBeInTheDocument()
 expect(api.read.mock.calls.some(([route]) => String(route).includes('/screen-overview'))).toBe(false)
})
it('没有已发布基地时落到授权目录，不继续保留平台总屏错误页', async () => {
 window.history.replaceState({}, '', '/screens/overview')
 api.read.mockResolvedValue({ total: 0, items: [] })
 render(<ScreenWorkspace user={user} onLogout={vi.fn()} />)
 await waitFor(() => expect(window.location.pathname).toBe('/screens'))
 expect(await screen.findByRole('heading', { name: '本公司基地目录' })).toBeInTheDocument()
 expect(screen.queryByText('当前账号无权查看平台总屏。')).not.toBeInTheDocument()
})
it('账号离开后忽略迟到的授权目录结果，不能跳入上一账号基地', async () => {
 let finish!: (value: unknown) => void
 window.history.replaceState({}, '', '/screens/overview')
 api.read.mockImplementationOnce(() => new Promise(done => { finish = done }))
 const view = render(<ScreenWorkspace user={user} onLogout={vi.fn()} />)
 view.unmount(); window.history.replaceState({}, '', '/')
 const { act } = await import('@testing-library/react')
 await act(async () => finish({ total: 1, items: [{ slug: 'old', status: 'ACTIVE', published_revision_id: 'r' }] }))
 expect(window.location.pathname).toBe('/')
})
