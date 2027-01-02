import{act,cleanup,fireEvent,render,screen,waitFor}from'@testing-library/react'
import{afterEach,beforeEach,expect,it,vi}from'vitest'
import TelemetryExplorer from'./TelemetryExplorer'
import{AdminPondContext,type AdminPondValue}from'./AdminPondContext'
import type{Station}from'./types'
const{adminApi}=vi.hoisted(()=>({adminApi:{mode:'api',read:vi.fn(),readPage:vi.fn()}}));vi.mock('./api',()=>({adminApi}))
const station:Station={id:'base-a',organizationId:'org-a',code:'A',name:'甲基地',organization:'公司',status:'ACTIVE',source:'DEVICE',freshness:''},unit='unit-a',scope={}
const context:AdminPondValue={unit:{unit_id:unit,station_id:station.id!,organization_id:'org-a',code:'34',name:'34号塘',status:'ACTIVE'},station,gateways:[],gatewaysLoading:false,gatewaysError:'',canWrite:true,scope,scopeKey:'scope-a',isCurrent:()=>true,refresh:()=>{}}
const metrics=[{code:'41206',name:'溶解氧',unit:'错误默认单位',version:'2.1',status:'生效' as const,source:'DEVICE' as const}]
const identity={gateway_id:'box-a',channel_id:'oxygen',point_id:'point-a',physical_asset_id:'probe-a',asset_id:'asset-a',metric_code:41206,unit:'mg/L'},channel={...identity,name:'溶解氧',point_name:'塘底测点',first_observed_at:'2026-10-20T00:00:00Z',last_observed_at:'2026-10-20T01:00:00Z',source_types:['DEVICE']},row={...identity,station_id:'base-a',unit_id:unit,point_name:'塘底测点',observed_at:'2026-10-20T01:00:00Z',original:{value_text:'4.19000000000001',source_type:'DEVICE'}}
const catalog={items:[channel],complete:true,read_only:true}
const key=JSON.stringify([identity.gateway_id,identity.channel_id,identity.point_id,identity.metric_code,identity.physical_asset_id,identity.asset_id,identity.unit])
function ui(value:AdminPondValue|null=context){return <AdminPondContext.Provider value={value}><TelemetryExplorer stations={[station]} telemetry={[]} metrics={metrics}/></AdminPondContext.Provider>}
async function history(){fireEvent.click(screen.getByRole('button',{name:'历史查询'}));await screen.findByRole('option',{name:/塘底测点/});fireEvent.change(screen.getByLabelText('测点与探头'),{target:{value:key}})}
const request=(needle:string)=>adminApi.read.mock.calls.find(([p])=>p.startsWith(needle))?.[0]
beforeEach(()=>{
 adminApi.read.mockReset().mockImplementation((path:string)=>Promise.resolve(path.startsWith('/telemetry/channels')?catalog:[row]))
 adminApi.readPage.mockReset().mockImplementation(async(path:string)=>({data:await adminApi.read(path),nextCursor:null}))
});afterEach(()=>{cleanup();vi.useRealTimers()})
it('历史索引整理期间给出状态，重新读取后可以选择测点',async()=>{
 let pending=true
 adminApi.read.mockImplementation((path:string)=>path.startsWith('/telemetry/channels')&&pending
  ?Promise.reject({reasonCode:'HISTORY_INDEX_UPDATING'})
  :Promise.resolve(path.startsWith('/telemetry/channels')?catalog:[row]))
 render(ui())
 fireEvent.click(screen.getByRole('button',{name:'历史查询'}))
 expect(await screen.findByText('历史数据正在整理，请稍后重新读取。')).toBeVisible()
 expect(screen.queryByRole('option',{name:/塘底测点/})).toBeNull()
 pending=false
 fireEvent.click(screen.getByRole('button',{name:'重新读取'}))
 expect(await screen.findByRole('option',{name:/塘底测点/})).toBeVisible()
})
it('历史读数遇到网络中断后保留选定测点并能原范围重试', async () => {
 render(ui())
 await history()
 adminApi.readPage.mockRejectedValueOnce({ reasonCode: 'ADMIN_NETWORK_UNAVAILABLE' })
 const query = screen.getByRole('button', { name: '查询历史数据' })
 fireEvent.click(query)
 expect(await screen.findByRole('alert')).toHaveTextContent('数据暂时无法读取')
 expect(screen.getByLabelText('测点与探头')).toHaveValue(key)
 expect(screen.queryByText('4.19000000000001 mg/L')).not.toBeInTheDocument()

 fireEvent.click(query)
 expect(await screen.findByText('4.19000000000001 mg/L')).toBeVisible()
 expect(screen.queryByRole('alert')).not.toBeInTheDocument()
 expect(adminApi.readPage.mock.calls[1][0]).toEqual(adminApi.readPage.mock.calls[0][0])
})
it('未选塘不读取设备或历史数据，也不把基地快照当作当前塘',()=>{render(ui(null));expect(screen.getByText('请先选择塘口或地块')).toBeVisible();expect(adminApi.read).not.toHaveBeenCalled()})
it('最新数据按当前塘读取并保留实体来源与原始单位，不套当前指标默认单位',async()=>{render(ui());expect(await screen.findByText('4.19000000000001 mg/L')).toBeVisible();const q=new URL(request('/telemetry/latest'),'http://local').searchParams;expect(q.get('station_id')).toBe('base-a');expect(q.get('unit_id')).toBe(unit);expect(screen.getByText('塘底测点 · probe-a')).toBeVisible();expect(screen.queryByText(/错误默认单位/)).not.toBeInTheDocument();expect(screen.queryByRole('button',{name:/更正/})).not.toBeInTheDocument()})
it('没有当前读数仍用独立历史来源目录，完整物理/测点/通道/单位tuple查询',async()=>{adminApi.read.mockImplementation((path:string)=>Promise.resolve(path.startsWith('/telemetry/channels')?catalog:path.startsWith('/telemetry/latest')?[]:[row]));render(ui());await history();fireEvent.click(screen.getByRole('button',{name:'查询历史数据'}));expect(await screen.findByText('4.19000000000001 mg/L')).toBeVisible();const url=new URL(request('/telemetry/series'),'http://local'),q=url.searchParams;for(const[k,v]of Object.entries({...identity,output_unit:'mg/L',station_id:'base-a',unit_id:unit}))if(k!=='unit')expect(q.get(k)).toBe(String(v));expect(q.get('time_from')).toMatch(/Z$/);expect(q.get('limit')).toBe('20');expect(q.has('sensor_id')).toBe(false);expect(screen.getByText(/不计算平均值/)).toBeVisible()})
it('同指标不同单位/实体来源分开，不按名字合并或平均',async()=>{adminApi.read.mockImplementation((path:string)=>Promise.resolve(path.startsWith('/telemetry/channels')?{...catalog,items:[channel,{...channel,unit:'μg/L',physical_asset_id:'probe-b'}]}:[row,{...row,unit:'μg/L',physical_asset_id:'probe-b',original:{...row.original,value_text:'4190'}}]));render(ui());expect(await screen.findByText('4190 μg/L')).toBeVisible();fireEvent.click(screen.getByRole('button',{name:'历史查询'}));await waitFor(()=>expect(screen.getAllByRole('option',{name:/塘底测点/})).toHaveLength(2));expect(screen.getByRole('button',{name:'查询历史数据'})).toBeDisabled()})
it('没有内部基地ID时不以编码冒充，不能请求历史',async()=>{render(ui({...context,station:{...station,id:undefined}}));fireEvent.click(screen.getByRole('button',{name:'历史查询'}));expect(screen.getByRole('button',{name:'查询历史数据'})).toBeDisabled();expect(adminApi.read).not.toHaveBeenCalled()})
it('切换塘立刻清读数并拒绝前一个塘迟到响应',async()=>{let finish!:(v:unknown)=>void;adminApi.read.mockImplementation((path:string)=>path.includes('unit_id=unit-a')?new Promise(r=>{finish=r}):Promise.resolve([{...row,unit_id:'unit-b',original:{...row.original,value_text:'7.2'}}]));const view=render(ui());await waitFor(()=>expect(finish).toBeTypeOf('function'));const next={...context,unit:{...context.unit!,unit_id:'unit-b',name:'35号塘'},scope:{},scopeKey:'scope-b'};view.rerender(ui(next));expect(screen.queryByText('4.19000000000001 mg/L')).not.toBeInTheDocument();await act(async()=>finish([row]));expect(await screen.findByText('7.2 mg/L')).toBeVisible();expect(screen.queryByText('4.19000000000001 mg/L')).not.toBeInTheDocument()})
it('历史服务超量给出中文缩范围提示，并保留已选来源供重试',async()=>{render(ui());await history();adminApi.read.mockRejectedValueOnce({reasonCode:'TELEMETRY_RESULT_TOO_LARGE'});fireEvent.click(screen.getByRole('button',{name:'查询历史数据'}));expect(await screen.findByRole('alert')).toHaveTextContent('缩短时间范围');expect(screen.getByLabelText('测点与探头')).toHaveValue(key)})
it('失效会话通知统一登录流程',async()=>{const listener=vi.fn();window.addEventListener('huahai-admin-session-ended',listener);adminApi.read.mockRejectedValue({reasonCode:'AUTH_SESSION_REVOKED'});render(ui());await waitFor(()=>expect(listener).toHaveBeenCalled());window.removeEventListener('huahai-admin-session-ended',listener)})
it('超过31天不查历史，有续页时逐页读取完整数据',async()=>{
 render(ui());await history()
 fireEvent.change(screen.getByLabelText(/^开始时间/),{target:{value:'2026-01-01T00:00'}})
 fireEvent.change(screen.getByLabelText(/^结束时间/),{target:{value:'2026-03-01T00:00'}})
 expect(await screen.findByRole('alert')).toHaveTextContent('不能超过31天')
 expect(adminApi.readPage).not.toHaveBeenCalled()
 fireEvent.change(screen.getByLabelText(/^结束时间/),{target:{value:'2026-01-02T00:00'}})
 await screen.findByRole('option',{name:/塘底测点/})
 fireEvent.change(screen.getByLabelText('测点与探头'),{target:{value:key}})
 const first={data:Array.from({length:20},()=>row),nextCursor:'opaque-next'}
 adminApi.readPage.mockResolvedValueOnce(first).mockResolvedValueOnce({
  data:[{...row,original:{...row.original,value_text:'5.2'}}],nextCursor:null,
 }).mockResolvedValueOnce(first)
 fireEvent.click(screen.getByRole('button',{name:'查询历史数据'}))
 expect(await screen.findByText('第 1 页')).toBeVisible()
 expect(screen.getAllByRole('row')).toHaveLength(21)
 fireEvent.click(screen.getByRole('button',{name:'下一页'}))
 expect(await screen.findByText('第 2 页')).toBeVisible()
 expect(screen.getByText('5.2 mg/L')).toBeVisible()
 expect(screen.getByRole('button',{name:'下一页'})).toBeDisabled()
 const second=new URL(adminApi.readPage.mock.calls[1][0],'http://local').searchParams
 expect(second.get('cursor')).toBe('opaque-next')
 expect(second.get('unit_id')).toBe(unit)
 fireEvent.click(screen.getByRole('button',{name:'上一页'}))
 expect(await screen.findByText('第 1 页')).toBeVisible()
})
it('返回不匹配塘/基地/来源或原单位则拒绝显示；空结果单独说明',async()=>{render(ui());await history();for(const patch of[{unit_id:'unit-b'},{station_id:'base-b'},{unit:'μg/L'},{physical_asset_id:'probe-b'}]){adminApi.read.mockResolvedValueOnce([{...row,...patch}]);fireEvent.click(screen.getByRole('button',{name:'查询历史数据'}));expect(await screen.findByRole('alert')).toHaveTextContent('暂时无法读取');expect(screen.queryByText('4.19000000000001 mg/L')).not.toBeInTheDocument()}adminApi.read.mockResolvedValueOnce([]);fireEvent.click(screen.getByRole('button',{name:'查询历史数据'}));expect(await screen.findByText('当前条件下暂无读数；这不代表设备已在线。')).toBeVisible()})
it('时间窗口变更清空旧结果和来源并重新请求历史目录',async()=>{
 // 固定时钟：默认结束时间取“现在”，新开始时间 2026-10-19 必须落在 31 天内，测试不随运行日期变化
 vi.useFakeTimers({toFake:['Date'],now:new Date('2026-10-21T08:00:00+08:00')})
 render(ui());await history();fireEvent.click(screen.getByRole('button',{name:'查询历史数据'}));await screen.findByText('4.19000000000001 mg/L');fireEvent.change(screen.getByLabelText(/^开始时间/),{target:{value:'2026-10-19T00:00'}});expect(screen.queryByText('4.19000000000001 mg/L')).not.toBeInTheDocument();expect(screen.getByLabelText('测点与探头')).toHaveValue('');await waitFor(()=>expect(adminApi.read.mock.calls.filter(([p])=>p.startsWith('/telemetry/channels'))).toHaveLength(2))})
it('旧未登记来源physical=null时显式传unregistered_source，不误查后来的已登记探头',async()=>{const old={...channel,physical_asset_id:null},oldKey=JSON.stringify([old.gateway_id,old.channel_id,old.point_id,old.metric_code,null,old.asset_id,old.unit]);adminApi.read.mockImplementation((path:string)=>Promise.resolve(path.startsWith('/telemetry/channels')?{...catalog,items:[old,channel]}:path.startsWith('/telemetry/latest')?[]:[{...row,physical_asset_id:null}]));render(ui());fireEvent.click(screen.getByRole('button',{name:'历史查询'}));await waitFor(()=>expect(screen.getAllByRole('option',{name:/塘底测点/})).toHaveLength(2));fireEvent.change(screen.getByLabelText('测点与探头'),{target:{value:oldKey}});fireEvent.click(screen.getByRole('button',{name:'查询历史数据'}));await screen.findByText('4.19000000000001 mg/L');const q=new URL(request('/telemetry/series'),'http://local').searchParams;expect(q.get('unregistered_source')).toBe('true');expect(q.has('physical_asset_id')).toBe(false);expect(q.get('asset_id')).toBe('asset-a');expect(q.get('output_unit')).toBe('mg/L')})
it('遥测能力未启用准确说明配置状态，不误导为临时网络失败或空读数',async()=>{
 adminApi.read.mockRejectedValue({reasonCode:'ADMIN_CAPABILITY_DISABLED'});render(ui());expect(await screen.findByRole('alert')).toHaveTextContent('遥测服务尚未启用');expect(screen.queryByText('数据暂时无法读取，请重试')).not.toBeInTheDocument();expect(screen.queryByText('当前条件下暂无读数；这不代表设备已在线。')).not.toBeInTheDocument()
})

vi.mock('./baseSampleTime', async () => ({ ...await vi.importActual<typeof import('./baseSampleTime')>('./baseSampleTime'), useBaseBusinessTimezone: () => 'Asia/Shanghai' }))

it('最新更正值不冒充原始，展开原值保全精度；历史始终保留原始读数',async()=>{
 const corrected={...row,effective_overlay:{display_value:'5.20'}};adminApi.read.mockImplementation((path:string)=>Promise.resolve(path.startsWith('/telemetry/channels')?catalog:[corrected]));render(ui());await screen.findByText('5.20 mg/L');expect(screen.getByRole('columnheader',{name:'当前读数'})).toBeVisible();expect(screen.getByText('2026-10-20 09:00:00')).toHaveAttribute('title',row.observed_at);fireEvent.click(screen.getByText('已更正 · 查看原值'));expect(screen.getByText('原始读数：4.19000000000001 mg/L')).toBeVisible();await history();fireEvent.click(screen.getByRole('button',{name:'查询历史数据'}));expect(await screen.findByText('4.19000000000001 mg/L')).toBeVisible();expect(screen.getByRole('columnheader',{name:'原始读数'})).toBeVisible();expect(screen.queryByText('5.20 mg/L')).not.toBeInTheDocument();expect(screen.queryByText('已更正 · 查看原值')).not.toBeInTheDocument()
})
