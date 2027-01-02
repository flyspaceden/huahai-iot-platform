import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ScreenWorkspace from './ScreenWorkspace'
import { screenPondSeriesKey } from './screenPondData'
import { pondCatalog,pondCritical,pondIds,pondSnapshot } from './screenPond.fixtures'
const api=vi.hoisted(()=>({mode:'api',read:vi.fn(),mutate:vi.fn()}))
const http=vi.hoisted(()=>({request:vi.fn()}))
vi.mock('./api',()=>({adminApi:api}));vi.mock('./api/http',()=>({request:http.request}))
const user={farmEnabled:true,displayName:'基地查看者',roles:['VIEWER']}
let catalog=pondCatalog(),snapshot=pondSnapshot(),series:(path:string)=>Promise<unknown>
const second={gateway_id:'70000000-0000-4000-8000-000000000002',channel_id:'80000000-0000-4000-8000-000000000002',point_id:'60000000-0000-4000-8000-000000000002',asset_id:'90000000-0000-4000-8000-000000000002',physical_asset_id:'90000000-0000-4000-8000-000000000002'}
function seriesRows(items:Record<string,unknown>[],requested_identity:Record<string,unknown>={point_id:pondIds.point,gateway_id:pondIds.gateway,channel_id:pondIds.channel,metric_code:41206,output_unit:'mg/L',unregistered_source:false,physical_asset_id:pondIds.asset,asset_id:pondIds.asset}){return{...catalog,unit_id:pondIds.a,items,requested_identity,aggregated:false,module_status:'OK',aggregation_method:'LAST_OBSERVATION_PER_BUCKET',sampling:'LAST_OBSERVATION_PER_BUCKET'}}
function row(value:number,index:number,extra:Record<string,unknown>={}){return{...snapshot.observations[0],value,observed_at:new Date(Date.now()-60000+index*1000).toISOString(),...extra}}
async function base(){window.history.replaceState({},'','/screens/base/'+pondIds.base);render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>);await screen.findByRole('option',{name:'34号塘'});fireEvent.change(screen.getByLabelText('选择塘口'),{target:{value:pondIds.a}});await waitFor(()=>expect(http.request.mock.calls.some(([path])=>String(path).includes('/snapshot'))).toBe(true));await waitFor(()=>expect(screen.queryByText('正在读取本塘数据…')).not.toBeInTheDocument());fireEvent.click(screen.getByRole('button',{name:'全部指标与趋势'}))}
beforeEach(()=>{api.read.mockReset();http.request.mockReset();window.localStorage.clear();catalog=pondCatalog();snapshot=pondSnapshot();series=async(path)=>{const q=new URLSearchParams(path.split('?')[1]);return seriesRows([],{point_id:q.get('point_id'),gateway_id:q.get('gateway_id'),channel_id:q.get('channel_id'),metric_code:Number(q.get('metric_code')),output_unit:q.get('output_unit'),physical_asset_id:q.get('physical_asset_id'),asset_id:q.get('asset_id')})};http.request.mockImplementation((path:string)=>path.endsWith('/ponds')?Promise.resolve(catalog):path.includes('pond-critical-alerts')?Promise.resolve({...pondCritical(new URLSearchParams(path.split('?')[1]).get('exclude_unit_id')??''),items:[]}):path.includes('/snapshot')?Promise.resolve(snapshot):path.includes('/series?')?series(path):Promise.reject(new Error('unexpected request')));window.history.replaceState({},'','/screens');vi.stubEnv('VITE_ADMIN_MODE','api');vi.stubGlobal('fetch',vi.fn().mockResolvedValue({ok:true,json:async()=>({features:Array.from({length:34},(_,index)=>({properties:{name:`地区-${index}`},geometry:{type:'Polygon',coordinates:[[[110,20],[115,20],[115,25],[110,25],[110,20]]]}}))})}))})
afterEach(()=>{vi.useRealTimers();vi.unstubAllGlobals();vi.unstubAllEnvs()})
it.each(['VIEWER','STATION_OPERATOR','ORG_ADMIN','PLATFORM_SUPER_ADMIN','AUDITOR','INSPECTOR','AI_ANALYST','REVIEWER','CONTROL_OPERATOR'])('获授权的 %s 都能看到公开商城入口，顶部来源说明替换为AI农贸市场',async(role)=>{
 window.history.replaceState({},'','/screens/base/'+pondIds.base);render(<ScreenWorkspace user={{farmEnabled:true,displayName:'用户',roles:[role]}} onLogout={vi.fn()}/>);await screen.findByRole('heading',{name:'本地塘口监测'});const link=screen.getByRole('link',{name:'爱买买（新标签打开）'});expect(link).toHaveAttribute('href','https://ai-maimai.com/explore?from=iot-screen');expect(link).toHaveAttribute('target','_blank');expect(link).toHaveAttribute('rel','noopener noreferrer');expect(link.closest('.command-brandbar')).not.toBeNull();const market=screen.getByRole('link',{name:'AI农贸市场（新标签打开）'});expect(market).toHaveAttribute('href','https://market.huahainongke.com/');expect(market).toHaveAttribute('target','_blank');expect(market).toHaveAttribute('rel','noopener noreferrer');expect(screen.getByRole('navigation',{name:'大屏范围导航'})).toHaveTextContent('当前查看本地滨海基地');expect(market.closest('.command-brandbar')?.querySelector('em')).toBeNull();expect(screen.getByRole('button',{name:'农事知识库'})).toBeInTheDocument();expect(screen.queryByRole('link',{name:'进入公司网站'})).not.toBeInTheDocument();expect(api.read.mock.calls.every(([path])=>!String(path).includes('/bootstrap')&&!String(path).includes('/snapshot'))).toBe(true);expect(http.request.mock.calls.every(([path])=>String(path).startsWith('/screens/'+pondIds.base+'/'))).toBe(true)
})
it('基地大屏显示服务端当前塘的实体探头数量，不拿指标数或基地档案数代替',async()=>{snapshot.summary.sensor_count=4;snapshot.summary.channel_count=5;await base();const card=screen.getByLabelText('当前塘口监测概览');expect(card).toHaveTextContent('探头4');expect(card).toHaveTextContent('通道5');expect(screen.queryByText('登记传感器')).not.toBeInTheDocument()})
describe('authorized screens',()=>{
 it('shows only server directory and no configuration controls for viewers',async()=>{api.read.mockResolvedValue({items:[{station_id:'one',station_name:'甲基地',slug:'alpha',status:'ACTIVE',published_revision_id:'r',source_type:'ADMIN_MANAGED'}],total:1});render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>);expect(await screen.findByRole('heading',{name:'甲基地',level:2})).toBeInTheDocument();expect(screen.queryByText('配置大屏')).not.toBeInTheDocument();expect(screen.getAllByText('打开基地大屏 →')[0]).toHaveAttribute('href','/screens/base/alpha');expect(screen.getByRole('navigation',{name:'当前页已发布基地快捷入口'}).querySelector('a')).toHaveAttribute('href','/screens/base/alpha');expect(screen.getByText(/管理建档/)).toBeInTheDocument()})
 it('does not offer a broken big-screen link before publication',async()=>{api.read.mockResolvedValue({items:[{station_id:'one',organization_id:'org-a',station_name:'待发布基地',slug:'alpha',status:'ACTIVE',can_configure:true}],total:1});render(<ScreenWorkspace user={{displayName:'公司管理员',roles:['ORG_ADMIN']}} onLogout={vi.fn()}/>);expect(await screen.findByRole('heading',{name:'待发布基地',level:2})).toBeInTheDocument();expect(screen.queryByText('打开基地大屏 →')).not.toBeInTheDocument();expect(screen.getByText('尚未发布，配置并发布后可打开大屏。')).toBeInTheDocument();expect(screen.getByText('配置大屏')).toHaveAttribute('href','/screen-settings/stations/one')})
 it('clears old directory before loading another page that fails',async()=>{api.read.mockResolvedValueOnce({items:[{status:'ACTIVE',station_id:'one',station_name:'甲基地',slug:'alpha'}],total:21}).mockRejectedValueOnce(new Error('ROLE_FORBIDDEN'));render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>);await screen.findByRole('heading',{name:'甲基地',level:2});fireEvent.click(screen.getByText('下一页'));await screen.findByRole('alert');expect(screen.queryAllByText('甲基地')).toHaveLength(0)})
 it('does not read shared legacy stream or admin snapshot for a fixed screen',async()=>{window.history.replaceState({},'','/screens/base/'+pondIds.base);http.request.mockRejectedValue(new Error('SCREEN_NOT_FOUND'));render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>);await screen.findAllByText('读取暂未成功，请重试');expect(http.request).toHaveBeenCalledTimes(1);expect(http.request.mock.calls[0][0]).toBe('/screens/'+pondIds.base+'/ponds');expect(api.read).not.toHaveBeenCalled();expect(screen.queryByText('甲基地')).not.toBeInTheDocument()})
})
it('sends directory filters to one atomic endpoint and resets paging',async()=>{
 api.read.mockImplementation((_path:string)=>Promise.resolve({...{items:[],total:0,filters:{organizations:[{organization_id:'org-a',name:'甲公司'}],station_types:['CROP'],source_types:['DEVICE']}},overview:{station_count:0,test_station_count:0,field_station_count:0,gateway_count:0,sensor_count:0}}))
 render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>)
 await screen.findByText('甲公司')
 fireEvent.change(screen.getByLabelText('公司'),{target:{value:'org-a'}})
 await waitFor(()=>expect(api.read).toHaveBeenCalledWith('/screens?limit=20&offset=0&include_overview=true&organization_id=org-a',expect.any(AbortSignal)))
})
it('keeps V2 channels with the same metric separate in pond history requests',async()=>{snapshot.channels.push({...snapshot.channels[0],...second});snapshot.observations.push({...snapshot.observations[0],...second});catalog.config.modules=['trends'];await base();const select=await screen.findByLabelText('本站通道');expect(select.querySelectorAll('option')).toHaveLength(3);expect(select.querySelectorAll('option')[1]).toHaveTextContent('溶解氧');fireEvent.change(select,{target:{value:screenPondSeriesKey({...snapshot.channels[1]})}});fireEvent.click(screen.getByText('查询历史'));await waitFor(()=>expect(http.request.mock.calls.some(([path])=>String(path).includes('/series?')&&String(path).includes('gateway_id='+second.gateway_id)&&String(path).includes('channel_id='+second.channel_id)&&String(path).includes('point_id='+second.point_id)&&String(path).includes('metric_code=41206'))).toBe(true))})
it('does not draw an incomplete pond trend when the window exceeds the limit',async()=>{catalog.config.modules=['trends'];let calls=0;series=async()=>{calls++;if(calls===1)throw Error('TELEMETRY_RESULT_TOO_LARGE');return seriesRows([row(6.1,0),row(6.3,1)])};await base();fireEvent.change(await screen.findByLabelText('本站通道'),{target:{value:screenPondSeriesKey({...snapshot.channels[0]})}});fireEvent.click(screen.getByText('查询历史'));expect(await screen.findByText('所选时间窗超过安全查询上限，未生成不完整趋势。')).toBeVisible();expect(screen.queryByRole('img',{name:'所选物理通道历史趋势'})).not.toBeInTheDocument();fireEvent.click(screen.getByText('改查最近 1 小时'));await waitFor(()=>expect(calls).toBe(2));const path=String(http.request.mock.calls.filter(([p])=>String(p).includes('/series?'))[1][0]),query=new URLSearchParams(path.split('?')[1]);expect((Date.parse(query.get('time_to')!)-Date.parse(query.get('time_from')!))/3600000).toBeCloseTo(1,2);expect(screen.getByLabelText('趋势时间范围')).toHaveValue('1');expect(await screen.findByRole('img',{name:'所选物理通道历史趋势'})).toBeVisible()})
it('uses bounded last-observation pond buckets and leaves missing/bad samples as a line gap',async()=>{catalog.config.modules=['trends'];series=async()=>seriesRows([row(20,0),row(21,1),row(0,2,{value:null,quality:'MISSING'}),row(23,3),row(24,4)]);await base();fireEvent.change(await screen.findByLabelText('本站通道'),{target:{value:screenPondSeriesKey({...snapshot.channels[0]})}});fireEvent.click(screen.getByText('查询历史'));await screen.findByText('每时间桶保留末次实测，曲线缺口不补值。');await waitFor(()=>expect(document.querySelectorAll('.trend-chart circle')).toHaveLength(4));expect(document.querySelectorAll('.trend-chart polyline')).toHaveLength(2);expect(screen.queryByText(/取均值/)).not.toBeInTheDocument();const path=String(http.request.mock.calls.find(([p])=>String(p).includes('/series?'))![0]);expect(path).toContain('buckets=48');fireEvent.change(screen.getByLabelText('趋势时间范围'),{target:{value:'24'}});expect(screen.queryByRole('img',{name:'所选物理通道历史趋势'})).not.toBeInTheDocument();fireEvent.click(screen.getByText('查询历史'));await waitFor(()=>expect(http.request.mock.calls.filter(([p])=>String(p).includes('/series?'))).toHaveLength(2));const q=new URLSearchParams(String(http.request.mock.calls.filter(([p])=>String(p).includes('/series?'))[1][0]).split('?')[1]);expect((Date.parse(q.get('time_to')!)-Date.parse(q.get('time_from')!))/3600000).toBeCloseTo(24,2)})
it('can query a published pond channel even when latest has no reading',async()=>{catalog.config.modules=['trends'];snapshot.observations=[];await base();const choice=await screen.findByLabelText('本站通道');expect(choice).toHaveTextContent('溶解氧');fireEvent.change(choice,{target:{value:screenPondSeriesKey({...snapshot.channels[0]})}});fireEvent.click(screen.getByText('查询历史'));await waitFor(()=>expect(http.request.mock.calls.some(([path])=>String(path).includes('/series?')&&String(path).includes('channel_id='+pondIds.channel))).toBe(true))})
it('shows newest pond history first, pages detail rows, and reveals both hover guides',async()=>{catalog.config.modules=['trends'];series=async()=>seriesRows(Array.from({length:22},(_,i)=>row(i+1,i)));await base();fireEvent.change(await screen.findByLabelText('本站通道'),{target:{value:screenPondSeriesKey({...snapshot.channels[0]})}});fireEvent.click(screen.getByText('查询历史'));await screen.findAllByText('22.00 mg/L');const details=screen.getByText('查看观测明细（22 条，最新在前）');fireEvent.click(details);expect(document.querySelectorAll('.trend-details tbody tr')).toHaveLength(10);expect(document.querySelector('.trend-details tbody tr')).toHaveTextContent('22');expect(screen.queryByText('数值 / 均值')).not.toBeInTheDocument();const circles=document.querySelectorAll('.trend-point');fireEvent.mouseEnter(circles[0]);expect(document.querySelectorAll('.trend-crosshair')).toHaveLength(2);expect(document.querySelector('.trend-tooltip')).not.toBeNull();fireEvent.click(screen.getByRole('button',{name:'下一页'}));expect(document.querySelectorAll('.trend-details tbody tr')).toHaveLength(10)})
it('distinguishes unavailable pond metrics from a genuinely evaluated empty alert list',async()=>{
 snapshot={...snapshot,observations:[],channels:[],module_status:{...snapshot.module_status,metrics:'UNAVAILABLE',alerts:'OK'},alert_page:{...snapshot.alert_page!,health:{...snapshot.alert_page!.health,started_rule_count:1,pending_rule_count:0,unknown_rule_count:0},items:[]},alerts:[]}
 snapshot.summary.channel_count=null;snapshot.summary.active_alert_count=0;snapshot.summary.critical_alert_count=0
 await base()
 expect(screen.getByText('本塘传感器数据暂不可用')).toBeVisible()
 expect(screen.getByText('当前无待处置记录')).toBeVisible()
 expect(screen.getByRole('region',{name:'AI预警与处置'})).toHaveAttribute('data-level','quiet')
 expect(screen.getByLabelText('当前塘口监测概览')).toHaveTextContent('通道—')
})
it('does not show a healthy empty alert list when evaluation coverage fields are missing',async()=>{
 snapshot={...snapshot,alert_page:{...snapshot.alert_page!,items:[]},alerts:[]}
 snapshot.summary.active_alert_count=0;snapshot.summary.critical_alert_count=0
 await base()
 expect(screen.getAllByText('监测覆盖待核验').length).toBeGreaterThan(0)
 expect(screen.getByRole('region',{name:'AI预警与处置'})).toHaveAttribute('data-level','unknown')
 expect(screen.queryByText('当前无待处置记录')).not.toBeInTheDocument()
})
it('keeps stable pond metric order and marks old readings without claiming devices offline',async()=>{catalog.config.modules=['metrics'];snapshot.channels=[{...snapshot.channels[0],name:'旧测点',point_name:'1旧点',metric_code:1},{...snapshot.channels[0],...second,name:'新测点',point_name:'2新点',metric_code:2}];snapshot.metrics=[{code:1,name:'旧测点',unit:'℃'},{code:2,name:'新测点',unit:'℃'}];snapshot.observations=snapshot.channels.map((c,i)=>({...c,organization_id:catalog.organization_id,station_id:catalog.station_id,unit_id:pondIds.a,value:i+1,observed_at:new Date(Date.now()-(i?0:7200000)).toISOString(),quality:'GOOD',source_type:'DEVICE',test_only:false,control_eligible:false}));await base();await screen.findByRole('button',{name:/新测点趋势/});expect([...document.querySelectorAll('.telemetry-reading-name')].map(n=>n.textContent)).toEqual(['旧测点','新测点']);expect(document.querySelector('.telemetry-compactcards .reading-timing')).toHaveTextContent('距今2小时');expect(screen.queryByText('离线')).not.toBeInTheDocument()})
it('identifies each physical pond probe by reviewed point name, not metric/channel alone',async()=>{snapshot.channels=[{...snapshot.channels[0],point_name:'阳江旧温湿度探头',name:'土壤温度',metric_code:41301},{...snapshot.channels[0],...second,point_name:'阳江五插针桌面测点',name:'土壤温度',metric_code:41301}];snapshot.metrics=[{code:41301,name:'土壤温度',unit:'℃'}];snapshot.observations=snapshot.channels.map((c,i)=>({...c,organization_id:catalog.organization_id,station_id:catalog.station_id,unit_id:pondIds.a,value:i?25.9:26.7,observed_at:new Date().toISOString(),quality:'GOOD',source_type:'DEVICE',test_only:false,control_eligible:false}));await base();expect(await screen.findByRole('button',{name:/选择阳江五插针桌面测点.*土壤温度趋势/})).toHaveTextContent('25.9');expect(screen.getByRole('button',{name:/选择阳江旧温湿度探头.*土壤温度趋势/})).toHaveTextContent('26.7');expect(screen.getByLabelText('本站通道')).toHaveTextContent('阳江旧温湿度探头');expect(screen.getByLabelText('本站通道')).toHaveTextContent('阳江五插针桌面测点')})
it('传感器趋势详情移除未知设备状态栏，历史区域使用单列全宽',async()=>{catalog.config.modules=['devices'];snapshot.observations=[];snapshot.devices=[{...snapshot.devices[0],name:'网关一'},{...snapshot.devices[0],equipment_id:second.gateway_id,gateway_id:second.gateway_id,name:'网关二'}];await base();expect(screen.queryByText('设备状态')).not.toBeInTheDocument();expect(screen.queryByText('网关一')).not.toBeInTheDocument();expect(screen.queryByText('网关二')).not.toBeInTheDocument();expect(document.querySelector('.telemetry-device-panel')).toBeNull();expect(document.querySelector('.telemetry-lower')).toHaveClass('telemetry-lower--solo')})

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
 fireEvent.click(await screen.findByRole('button',{name:'全部指标与趋势'}));fireEvent.click(await screen.findByRole('button',{name:/土壤温度更多细节/}))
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

it('renders a fixed base with shared command layout and only screen pond API, never a multi-base catalog',async()=>{catalog.config.title='自定义基地屏';await base();expect(screen.getByRole('heading',{name:'自定义基地屏'})).toBeVisible();expect(document.querySelector('.platform-command')).toHaveClass('command-scope-base');expect(screen.getByText('基地公共地图与遥感')).toBeVisible();expect(api.read.mock.calls.every(([path])=>!String(path).startsWith('/screens?')&&!String(path).startsWith('/screen-overview?'))).toBe(true);expect(http.request.mock.calls.every(([path])=>String(path).startsWith('/screens/'+pondIds.base+'/'))).toBe(true)})

const layoutConfig={schema_version:1,title:'塘口布局预览',company_name:'本地公司',footer:'',theme:'forest',font_size:'normal',layout:'standard',modules:['metrics','trends','devices','alerts','inspections','advice'],metric_codes:[],channel_refs:[],refresh_seconds:30,trend_hours:6}
function prepareLayoutPreview(){window.history.replaceState({},'','/screen-settings/stations/base-a');api.read.mockImplementation((path:string)=>Promise.resolve(path.endsWith('/screen-draft')?{screen:{station_name:'甲基地',organization_id:'org-a',version:1},draft:{version:1,config:layoutConfig},metrics:[],available_channels:[],candidate_state:'POND_SELECTION_REQUIRED'}:{items:[]}));api.mutate.mockReset();return{draft:{config:layoutConfig},layout_only:true,mode:'LAYOUT_ONLY',selection_state:'POND_SELECTION_REQUIRED',snapshot:{layout_only:true,mode:'LAYOUT_ONLY',selection_state:'POND_SELECTION_REQUIRED',observations:[],devices:[],alerts:[],inspections:[],advice:[],data_truth:'TEST_ONLY',truth_label:'布局预览，选塘或地块后查看数据'},station:{station_id:'base-a',organization_id:'org-a',gateway_count:99,sensor_count:88}}}
it('Farm草稿只预览布局：塘口五卡全部—，不把基地计数或任何业务数组带入画面',async()=>{const result=prepareLayoutPreview();api.mutate.mockResolvedValue({...result,snapshot:{...result.snapshot,observations:[{metric_code:41206,value:'B塘私密读数',source_type:'DEVICE'}],devices:[{name:'B塘私密盒子'}],alerts:[{title:'B塘私密预警'}],inspections:[{inspection_id:'B塘私密检测'}],advice:[{title:'B塘私密建议',content:'不能泄露'}]}});render(<ScreenWorkspace user={{displayName:'配置员',roles:['PLATFORM_SUPER_ADMIN']}} onLogout={vi.fn()}/>);fireEvent.click(await screen.findByText('预览已保存草稿'));expect(await screen.findByRole('heading',{name:'指标与趋势'})).toBeVisible();const cards=screen.getByLabelText('当前塘口监测概览');expect(Array.from(cards.querySelectorAll('strong')).map(n=>n.textContent)).toEqual(['—','—','—','—','—']);expect(cards).toHaveTextContent('测点');expect(cards).toHaveTextContent('活动预警');expect(screen.queryByLabelText('当前基地运营概览')).not.toBeInTheDocument();expect(document.querySelector('.screen-preview')).not.toHaveTextContent('B塘私密');expect(document.querySelector('.screen-preview')).not.toHaveTextContent('99');expect(screen.getAllByText('布局预览，发布后选择塘口或地块查看数据').length).toBeGreaterThan(0);expect(api.read.mock.calls.every(([path])=>!String(path).match(/bootstrap|snapshot|telemetry|water-monitor/))).toBe(true);expect(http.request).not.toHaveBeenCalled()})
it('Farm布局范围标志必须顶层与snapshot一致，未知回包清预览，不退回基地数据',async()=>{const result=prepareLayoutPreview();api.mutate.mockResolvedValue({...result,snapshot:{...result.snapshot,mode:'LIVE_BASE',observations:[{value:'不应显示的基地值'}]}});render(<ScreenWorkspace user={{displayName:'配置员',roles:['PLATFORM_SUPER_ADMIN']}} onLogout={vi.fn()}/>);fireEvent.click(await screen.findByText('预览已保存草稿'));expect(await screen.findByRole('alert')).toHaveTextContent('布局预览范围未能核实');expect(document.querySelector('.screen-preview')).toBeNull();expect(screen.queryByText('不应显示的基地值')).not.toBeInTheDocument()})

it('目录不等待附加概览，公司和基地读取成功后即可进入',async()=>{
 api.read.mockImplementation((path:string)=>path.startsWith('/screens?')?Promise.resolve({items:[{station_id:'one',organization_id:'huahai',station_name:'示例基地',slug:'one',status:'ACTIVE',published_revision_id:'r'}],total:1,filters:{organizations:[{organization_id:'huahai',name:'华海公司'}],station_types:[],source_types:[]}}):new Promise(()=>{}))
 render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>)
 expect(await screen.findByRole('heading',{name:'示例基地',level:2})).toBeVisible()
 expect(screen.getByLabelText('公司')).toHaveTextContent('华海公司')
 expect(screen.getByText('共 1 个授权基地')).toBeVisible()
})
it('目录失败不显示零基地，并可直接重新读取',async()=>{
 let failed=true
 api.read.mockImplementation((path:string)=>path.startsWith('/screens?')?(failed?Promise.reject(new Error('ADMIN_HTTP_504')):Promise.resolve({items:[{status:'ACTIVE',station_id:'one',station_name:'恢复基地',slug:'one'}],total:1})):Promise.resolve({items:[],station_count:0}))
 render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>)
 await screen.findByRole('alert')
 expect(screen.queryByText('共 0 个授权基地')).not.toBeInTheDocument()
 failed=false;fireEvent.click(screen.getByRole('button',{name:'重新读取'}))
 expect(await screen.findByRole('heading',{name:'恢复基地',level:2})).toBeVisible()
})
it('原子目录拒绝后不恢复基地资料或公司选项',async()=>{
 api.read.mockRejectedValue(new Error('ROLE_FORBIDDEN'))
 render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>)
 expect(await screen.findByRole('alert')).toHaveTextContent('当前账号没有此项权限')
 expect(screen.queryByText('无权基地')).not.toBeInTheDocument()
 expect(screen.getByLabelText('公司')).not.toHaveTextContent('无权公司')
 expect(api.read.mock.calls.some(([path])=>String(path).startsWith('/screen-overview?'))).toBe(false)
})

it('基地目录一次读取已授权列表和同页概览，不再发独立概览请求',async()=>{
 api.read.mockResolvedValue({items:[{station_id:'one',station_name:'甲基地',slug:'one',status:'ACTIVE',published_revision_id:'r'}],total:1,overview:{items:[{station_id:'one',station_name:'甲基地',province:'广东省'}],total:1,station_count:1,test_station_count:0,field_station_count:0,gateway_count:1,sensor_count:2}})
 render(<ScreenWorkspace user={user} onLogout={vi.fn()}/>)
 expect(await screen.findByRole('heading',{name:'甲基地',level:2})).toBeVisible()
 expect(api.read).toHaveBeenCalledTimes(1)
 expect(api.read).toHaveBeenCalledWith('/screens?limit=20&offset=0&include_overview=true',expect.any(AbortSignal))
 expect(api.read.mock.calls.some(([path])=>String(path).startsWith('/screen-overview?'))).toBe(false)
})
