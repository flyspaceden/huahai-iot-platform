import {webcrypto} from 'node:crypto'
import {act,fireEvent,render,screen,waitFor,within} from '@testing-library/react'
import {afterEach,beforeEach,expect,it,vi} from 'vitest'
import Workspace from './SensorOnboardingWorkspace'
import {AdminPondContext,type AdminPondValue} from './AdminPondContext'
import {PermissionContext} from './PermissionContext'
import {initialModelKey} from './sensorInitialization'
import {configuredInitialJob,initialAccess,initialGateway,initialJob,initialModel,initialOptions,initialPoint,initialPond,initialPreview,initialScope,initialStation,completeInitialJob,initialSubmission} from './test/sensorInitializationFixtures'
import type {InitialJob,InitialOptions} from './sensorInitialization'
import type {FunctionAccess} from './functionPermissions'

it('明确拒绝不显示泛等待，本任务读取超时给出中文下一步且不开放整盒维护',async()=>{
 current={...clone(configuredInitialJob),configuration:{...configuredInitialJob.configuration,sync_status:'FAILED',application_state:'PENDING'},diagnostics:{checked_at:new Date().toISOString(),ack_status:'REJECTED',ack_error_code:'CONFIG_APPLY_REJECTED',channels:[{channel_key:'oxygen',status:'TIMEOUT',error_code:'SENSOR_RESPONSE_TIMEOUT',reported_at:new Date().toISOString()}]}}
 jobs=[current];render(tree());fireEvent.change(screen.getByLabelText('探头连接的盒子'),{target:{value:initialScope.gateway_id}})
 await screen.findByText('本人的接入任务');fireEvent.click(screen.getByText('本人的接入任务'));fireEvent.click(screen.getByRole('button',{name:'查看本次任务'}))
 expect(await screen.findByText('盒子拒绝了本次配置')).toBeInTheDocument()
 expect(screen.getByText(/探头没有回复，请核对供电、接线和实际地址/)).toBeInTheDocument()
 expect(screen.queryByText('设备状态待核对')).not.toBeInTheDocument()
 expect(screen.queryByText('硬件地址工具')).not.toBeInTheDocument()
 expect(api.mutate).not.toHaveBeenCalled()
})
it.each(['REJECTED','FAILED','ROLLED_BACK',null])('曾有应用确认后最新回执 %s，不抹去应用依据或伪装当前确认成功',async(status)=>{
 current={...clone(configuredInitialJob),acceptance:{...configuredInitialJob.acceptance,accepted_ack:true,ack_at:'2026-10-24T12:01:00Z'},configuration:{...configuredInitialJob.configuration,reported_revision:5,application_state:'APPLIED',sync_status:status?'APPLIED':'FAILED'},diagnostics:{checked_at:new Date().toISOString(),ack_status:status,ack_error_code:'CONFIG_APPLY_REJECTED',channels:[]}}
 jobs=[current];render(tree());fireEvent.change(screen.getByLabelText('探头连接的盒子'),{target:{value:initialScope.gateway_id}})
 await screen.findByText('本人的接入任务');fireEvent.click(screen.getByText('本人的接入任务'));fireEvent.click(screen.getByRole('button',{name:'查看本次任务'}))
 const progress=await screen.findByRole('list',{name:'本次接入进度'}),confirmation=within(progress).getByText('设备确认').closest('li')!
 expect(confirmation).toHaveTextContent('已有配置应用确认；')
 expect(confirmation).toHaveAttribute('data-done','false')
 expect(screen.getByRole('alert')).toHaveTextContent('本次配置曾有应用确认，但最新回执异常')
 expect(screen.queryByText(/本次配置未应用/)).not.toBeInTheDocument()
 expect(screen.queryByText('设备已确认',{exact:true})).not.toBeInTheDocument()
 expect(screen.queryByText(/盒子已确认配置，正在等待/)).not.toBeInTheDocument()
 expect(screen.getByText('等待本探头有效采样')).toBeInTheDocument()
 expect(screen.queryByText('本次首次接入已完成')).not.toBeInTheDocument()
 expect(api.mutate).not.toHaveBeenCalled()
})
it.each(['REJECTED','FAILED','ROLLED_BACK'])('仅有最新负回执 %s 不能当作有效应用确认',async(status)=>{
 current={...clone(configuredInitialJob),configuration:{...configuredInitialJob.configuration,sync_status:'FAILED'},diagnostics:{checked_at:new Date().toISOString(),ack_status:status,ack_error_code:'CONFIG_APPLY_REJECTED',channels:[]}}
 jobs=[current];render(tree());fireEvent.change(screen.getByLabelText('探头连接的盒子'),{target:{value:initialScope.gateway_id}})
 await screen.findByText('本人的接入任务');fireEvent.click(screen.getByText('本人的接入任务'));fireEvent.click(screen.getByRole('button',{name:'查看本次任务'}))
 const progress=await screen.findByRole('list',{name:'本次接入进度'})
 expect(within(progress).getByText('设备确认').closest('li')).toHaveAttribute('data-done','false')
 expect(screen.getByRole('alert')).toHaveTextContent('尚未取得本次配置的有效应用确认')
 expect(screen.queryByText(/已有配置应用确认/)).not.toBeInTheDocument()
 expect(screen.queryByText('设备已确认',{exact:true})).not.toBeInTheDocument()
 expect(api.mutate).not.toHaveBeenCalled()
})
it('完成后的负回执不抹去已冻结首样，最新失败仍与曾应用证据区分',async()=>{
 current={...clone(completeInitialJob),diagnostics:{checked_at:new Date().toISOString(),ack_status:'ROLLED_BACK',ack_error_code:'CONFIG_ROLLBACK',channels:[]},first_sample:{channel_key:'oxygen',metric_code:41206,value:5.2,unit:'mg/L',observed_at:completeInitialJob.acceptance.sample_observed_at!,quality:'GOOD',calibration_state:'AUTO_CHECKED',source_type:'TEST_GENERATOR',test_only:true}}
 jobs=[current];render(tree());fireEvent.change(screen.getByLabelText('探头连接的盒子'),{target:{value:initialScope.gateway_id}})
 await screen.findByText('本人的接入任务');fireEvent.click(screen.getByText('本人的接入任务'));fireEvent.click(screen.getByRole('button',{name:'查看本次任务'}))
 expect(await screen.findByRole('region',{name:'首次入库样本'})).toHaveTextContent('5.2 mg/L')
 expect(screen.getByText('本次首次接入已完成')).toBeInTheDocument()
 expect(screen.getByText(/已有配置应用确认；/)).toHaveTextContent('设备报告配置已回滚')
 expect(screen.queryByText(/本次配置未应用/)).not.toBeInTheDocument()
 expect(api.mutate).not.toHaveBeenCalled()
})
it('完成页显示首次固定样本真实零值，只有已有大屏权限才提供当前塘链接',async()=>{
 current={...clone(completeInitialJob),first_sample:{channel_key:'oxygen',metric_code:41206,value:0,unit:'mg/L',observed_at:completeInitialJob.acceptance.sample_observed_at!,quality:'SUSPECT',calibration_state:'AUTO_CHECKED',source_type:'TEST_GENERATOR',test_only:true}}
 jobs=[current];const first=render(tree());fireEvent.change(screen.getByLabelText('探头连接的盒子'),{target:{value:initialScope.gateway_id}})
 await screen.findByText('本人的接入任务');fireEvent.click(screen.getByText('本人的接入任务'));fireEvent.click(screen.getByRole('button',{name:'查看本次任务'}))
 expect(await screen.findByRole('region',{name:'首次入库样本'})).toHaveTextContent('0 mg/L')
 expect(screen.getByText(/此记录不会随实时数据刷新/)).toBeInTheDocument()
 expect(screen.queryByRole('link',{name:'查看本塘数据'})).not.toBeInTheDocument()
 first.unmount()
 const access={...initialAccess,effective_permissions:[...initialAccess.effective_permissions,'surface.screen.access','screen:read'],route_permissions:[...initialAccess.route_permissions!,{path:'/api/iot/admin/v1/screens/{id}/snapshot',method:'GET',permission_code:'screen:read',surface:'SCREEN'}]}
 render(tree(access));fireEvent.change(screen.getByLabelText('探头连接的盒子'),{target:{value:initialScope.gateway_id}})
 await screen.findByText('本人的接入任务');fireEvent.click(screen.getByText('本人的接入任务'));fireEvent.click(screen.getByRole('button',{name:'查看本次任务'}))
 const link=await screen.findByRole('link',{name:'查看本塘数据'})
 expect(link.getAttribute('href')).toBe('/screens/base/'+initialScope.station_id+'?unit_id='+initialScope.unit_id)
 expect(api.mutate).not.toHaveBeenCalled()
})
const api=vi.hoisted(()=>({read:vi.fn(),mutate:vi.fn()}))
vi.mock('./api',()=>({adminApi:{mode:'api',...api}}))
const clone=<T,>(value:T):T=>JSON.parse(JSON.stringify(value)) as T
let options:InitialOptions,current:InitialJob,jobs:InitialJob[]
const base=(path:string)=>path.split('?')[0]
const forbidden=(path:string)=>/configuration|channel-telemetry|runtime-status|sensor-model-templates|\/metrics|diagnostic|address-changes|alerts|subscription|mute/.test(base(path))
beforeEach(()=>{sessionStorage.clear();vi.stubGlobal('crypto',webcrypto);window.history.replaceState(null,'','/sensor-onboarding');options=clone(initialOptions);current=clone(initialJob);jobs=[]
 api.read.mockReset().mockImplementation(async(path:string)=>{if(base(path)==='/sensor-initialization-options')return options;if(base(path)==='/sensor-initializations')return {unit_id:options.unit_id,items:jobs,has_more:false,next_cursor:null};if(base(path)==='/sensor-initializations/'+initialJob.initialization_id)return current;throw new Error('Unexpected read '+path)})
 api.mutate.mockReset().mockImplementation(async(path:string,_method:string,body:Record<string,unknown>)=>{if(base(path)==='/sensor-initializations'){current={...initialJob,name:String(body.name),point:{point_id:String(body.point_id),name:initialPoint.name}};jobs=[current];return current}if(base(path).endsWith('/preview'))return {...initialPreview,expected_revision:body.expected_revision,revision:Number(body.expected_revision)+1,task_version:body.expected_task_version,new_device_config:{bus_id:body.bus_id,modbus_address:body.modbus_address,interval_seconds:body.interval_seconds,enabled_channel_keys:body.enabled_channel_keys}};if(base(path).endsWith('/save')){current={...configuredInitialJob,name:current.name,point:current.point,model:current.model,version:Number(body.expected_task_version)+1,new_device_config:{bus_id:String(body.bus_id),modbus_address:Number(body.modbus_address),interval_seconds:Number(body.interval_seconds),enabled_channel_keys:body.enabled_channel_keys as string[]},configuration:{...configuredInitialJob.configuration,base_revision:Number(body.expected_revision),target_revision:Number(body.expected_revision)+1}};jobs=[current];options={...options,can_create:false,readiness:{state:'BLOCKED',reason_code:'CONFIG_NOT_APPLIED'},configuration:{revision:Number(body.expected_revision)+1,reported_revision:4,sync_status:'WAITING_DEVICE'},buses:options.buses.map(bus=>bus.bus_id===body.bus_id?{...bus,occupied_addresses:Array.from(new Set([...bus.occupied_addresses,Number(body.modbus_address)]))}:bus)};return {job:current,replayed:false,submission:{expected_task_version:body.expected_task_version,expected_revision:body.expected_revision,task_version_after_save:Number(body.expected_task_version)+1,configuration_revision:Number(body.expected_revision)+1,payload_hash:initialPreview.payload_hash,new_device_config:current.new_device_config}}}if(base(path)==='/measurement-points')return {unit_id:initialScope.unit_id,point_id:'91000000-0000-4000-8000-000000000007',name:body.name};throw new Error('Unexpected mutate '+path)})
})
afterEach(()=>{vi.unstubAllGlobals();window.history.replaceState(null,'','/')})
function tree(access:FunctionAccess=initialAccess,pond:AdminPondValue=initialPond(),gateways=[initialGateway],accountId='initial-account',station=initialStation){return <PermissionContext.Provider value={access}><AdminPondContext.Provider value={pond}><Workspace accountId={accountId} station={station} gateways={gateways} metrics={[]} roles={['VIEWER']}/></AdminPondContext.Provider></PermissionContext.Provider>}
async function modelStep(){fireEvent.change(screen.getByLabelText('探头连接的盒子'),{target:{value:initialScope.gateway_id}});await screen.findByRole('option',{name:'合成厂家 · 溶氧水温探头（版本 2）'});fireEvent.change(screen.getByLabelText('探头型号'),{target:{value:initialModelKey(initialModel)}})}
async function draftStep(){await modelStep();fireEvent.change(screen.getByLabelText('新探头名称'),{target:{value:initialJob.name}});fireEvent.change(screen.getByLabelText('安装测点'),{target:{value:initialPoint.point_id}});await screen.findByLabelText('探头当前实际地址')}
function fields(){fireEvent.change(screen.getByLabelText('探头当前实际地址'),{target:{value:'5'}});fireEvent.change(screen.getByLabelText(/采样周期/),{target:{value:'30'}})}
async function checked(){fields();await waitFor(()=>expect(screen.getByRole('button',{name:'新增并下发'})).toBeEnabled())}

it('纯新增权限完成本人新任务双CAS，仅传新探头参数且不接触旧配置/总线/读取/预警',async()=>{
 render(tree());await draftStep();expect(screen.queryByLabelText('波特率')).not.toBeInTheDocument();expect(screen.queryByRole('tab',{name:'型号与资料库'})).not.toBeInTheDocument();await checked();fireEvent.click(screen.getByRole('button',{name:/^(新增并下发|保存并同步)$/}));await screen.findByText(/等待设备同步/)
 expect(screen.getByText('等待本探头有效采样')).toBeInTheDocument();expect(screen.queryByText('已收到这只探头的新数据')).not.toBeInTheDocument();expect(screen.getByLabelText('探头当前实际地址')).toBeEnabled()
 const calls=api.mutate.mock.calls;expect(calls).toHaveLength(3);expect(Object.keys(calls[0][2]).sort()).toEqual(['gateway_id','name','point_id','template_id','template_version','unit_id']);expect(calls[0][2]).toEqual({unit_id:initialScope.unit_id,gateway_id:initialScope.gateway_id,point_id:initialPoint.point_id,name:initialJob.name,template_id:initialModel.template_id,template_version:2})
 for(const call of calls.slice(1)){expect(call[2]).toEqual({unit_id:initialScope.unit_id,expected_task_version:1,expected_revision:4,bus_id:'rs485-1',modbus_address:5,interval_seconds:30,enabled_channel_keys:['oxygen','water']});expect(call[2]).not.toHaveProperty('desired');expect(call[2]).not.toHaveProperty('buses');expect(call[2]).not.toHaveProperty('devices')}
 expect(api.read.mock.calls.every(([path])=>!forbidden(path))).toBe(true);expect(api.mutate.mock.calls.every(([path])=>!forbidden(path))).toBe(true)
 expect([...api.read.mock.calls,...api.mutate.mock.calls].every(([path])=>new URL(path,'http://local').searchParams.get('unit_id')===initialScope.unit_id)).toBe(true)
 current={...current,acceptance:{...current.acceptance,accepted_ack:true,ack_at:'2026-10-24T12:01:00Z'},configuration:{...current.configuration,reported_revision:5,application_state:'APPLIED',sync_status:'APPLIED'}};fireEvent.click(screen.getByRole('button',{name:'刷新本次同步状态'}));await screen.findByText(/设备已确认/);expect(screen.getByText('等待本探头有效采样')).toBeInTheDocument()
})
it('新塘一次新增串联建点、任务、检查和保存，不读完整测点目录',async()=>{
 options={...options,points:[]};render(tree());await modelStep();fireEvent.change(screen.getByLabelText('安装测点'),{target:{value:'new'}});fireEvent.change(screen.getByLabelText('新测点名称'),{target:{value:'新位置'}});fields()
 expect(api.mutate).not.toHaveBeenCalled();fireEvent.click(screen.getByRole('button',{name:'新增并下发'}));await screen.findByText(/等待设备同步/)
 expect(api.mutate.mock.calls.map(([path])=>base(path))).toEqual(['/measurement-points','/sensor-initializations','/sensor-initializations/'+initialJob.initialization_id+'/preview','/sensor-initializations/'+initialJob.initialization_id+'/save'])
 expect(api.mutate.mock.calls[0][2]).toEqual({unit_id:initialScope.unit_id,station_id:initialScope.station_id,name:'新位置'});expect(api.mutate.mock.calls[1][2]).toMatchObject({point_id:'91000000-0000-4000-8000-000000000007',name:'新位置 · '+initialModel.model_name});expect(api.read.mock.calls.some(([path])=>base(path)==='/measurement-points')).toBe(false)
})
it('未知保存回执保留相同内容/原key，禁止改参数和换盒子后另存',async()=>{const original=api.mutate.getMockImplementation()!;let failed=true;api.mutate.mockImplementation(async(...args)=>{if(base(args[0]).endsWith('/save')&&failed){failed=false;throw {reasonCode:'ADMIN_NETWORK_UNAVAILABLE'}}return original(...args)});render(tree());await draftStep();await checked();fireEvent.click(screen.getByRole('button',{name:/^(新增并下发|保存并同步)$/}));await screen.findByRole('button',{name:'重试确认保存结果'});expect(screen.getByLabelText('探头当前实际地址')).toBeDisabled();expect(screen.getByLabelText('探头连接的盒子')).toBeDisabled();expect(screen.getByRole('button',{name:'重新填写'})).toBeDisabled();fireEvent.click(screen.getByRole('button',{name:'重试确认保存结果'}));await screen.findByText(/等待设备同步/);const saves=api.mutate.mock.calls.filter(([path])=>base(path).endsWith('/save'));expect(saves).toHaveLength(2);expect(saves[1][2]).toEqual(saves[0][2]);expect(saves[1][3]).toEqual(saves[0][3])})
it('坏保存回执不能假装成功，仍用原key重试确认本人的同一实体',async()=>{const original=api.mutate.getMockImplementation()!;let failed=true;api.mutate.mockImplementation(async(...args)=>{const result=await original(...args);if(base(args[0]).endsWith('/save')&&failed){failed=false;return {job:{...configuredInitialJob,asset_id:'other-existing-probe'},replayed:false}}return result});render(tree());await draftStep();await checked();fireEvent.click(screen.getByRole('button',{name:/^(新增并下发|保存并同步)$/}));await screen.findByRole('button',{name:'重试确认保存结果'});expect(screen.queryByText(/等待设备同步/)).not.toBeInTheDocument();fireEvent.click(screen.getByRole('button',{name:'重试确认保存结果'}));await screen.findByText(/等待设备同步/);const saves=api.mutate.mock.calls.filter(([path])=>base(path).endsWith('/save'));expect(saves[1][3]).toEqual(saves[0][3])})
it('未知任务创建冻结已填参数并用原key重试，再继续同一任务下发',async()=>{
 const original=api.mutate.getMockImplementation()!;let failed=true;api.mutate.mockImplementation(async(...args)=>{if(base(args[0])==='/sensor-initializations'&&failed){failed=false;throw new Error('network')}return original(...args)})
 render(tree());await draftStep();fields();fireEvent.click(screen.getByRole('button',{name:'新增并下发'}));await screen.findByRole('button',{name:'重试确认接入任务'});expect(screen.getByLabelText('新探头名称')).toBeDisabled();expect(screen.getByLabelText('探头当前实际地址')).toBeDisabled();fireEvent.click(screen.getByRole('button',{name:'重试确认接入任务'}));await screen.findByText(/等待设备同步/)
 const creates=api.mutate.mock.calls.filter(([path])=>base(path)==='/sensor-initializations');expect(creates).toHaveLength(2);expect(creates[1][2]).toEqual(creates[0][2]);expect(creates[1][3]).toEqual(creates[0][3]);expect(api.mutate.mock.calls.filter(([path])=>base(path).endsWith('/save'))).toHaveLength(1)
})
it('配置CAS冲突保留任务和现场参数，重读版本后只继续本次增量下发',async()=>{
 const original=api.mutate.getMockImplementation()!;let conflict=true;api.mutate.mockImplementation(async(...args)=>{if(base(args[0]).endsWith('/preview')&&conflict){conflict=false;throw {reasonCode:'CONFIG_VERSION_CONFLICT'}}return original(...args)})
 render(tree());await draftStep();fields();fireEvent.click(screen.getByRole('button',{name:'新增并下发'}));await screen.findByRole('alert');expect(api.mutate.mock.calls.some(([path])=>base(path).endsWith('/save'))).toBe(false)
 options={...options,configuration:{revision:5,reported_revision:5,sync_status:'APPLIED'}};fireEvent.click(screen.getByRole('button',{name:'重新读取接入资料'}));await screen.findByLabelText('探头当前实际地址');expect(screen.getByLabelText('探头当前实际地址')).toHaveValue(5);fireEvent.click(screen.getByRole('button',{name:'新增并下发'}));await screen.findByText(/等待设备同步/)
 expect(api.mutate.mock.calls.filter(([path])=>base(path)==='/sensor-initializations')).toHaveLength(1);const previews=api.mutate.mock.calls.filter(([path])=>base(path).endsWith('/preview'));expect(previews).toHaveLength(2);expect(previews[1][2].expected_revision).toBe(5);expect(previews[1][3].idempotencyKey).not.toBe(previews[0][3].idempotencyKey)
})
it('盒子或公司上下文改变不接受旧options晚回包',async()=>{let finish!:(value:unknown)=>void;const original=api.read.getMockImplementation()!;const gateway2={...initialGateway,id:'91000000-0000-4000-8000-000000000044',name:'另一盒子'};api.read.mockImplementation(async(path:string)=>{if(base(path)==='/sensor-initialization-options'&&new URL(path,'http://local').searchParams.get('gateway_id')===initialGateway.id)return new Promise(resolve=>{finish=resolve});if(base(path)==='/sensor-initialization-options')return {...options,gateway_id:gateway2.id,models:[{...initialModel,model_name:'另一盒子的型号'}]};return original(path)});render(tree(initialAccess,initialPond(),[initialGateway,gateway2]));fireEvent.change(screen.getByLabelText('探头连接的盒子'),{target:{value:initialScope.gateway_id}});await waitFor(()=>expect(finish).toBeTypeOf('function'));fireEvent.change(screen.getByLabelText('探头连接的盒子'),{target:{value:gateway2.id}});await screen.findByRole('option',{name:'合成厂家 · 另一盒子的型号（版本 2）'});await act(async()=>finish({...initialOptions,models:[{...initialModel,model_name:'迟到的旧盒资料'}]}));expect(screen.queryByText(/迟到的旧盒资料/)).not.toBeInTheDocument();expect(api.mutate).not.toHaveBeenCalled()})
it('scope在建点回执前已失效，不得继续创建探头任务或应用旧回执',async()=>{let active=true,finish!:(value:unknown)=>void;const original=api.mutate.getMockImplementation()!;api.mutate.mockImplementation(async(...args)=>base(args[0])==='/measurement-points'?new Promise(resolve=>{finish=resolve}):original(...args));render(tree(initialAccess,initialPond({isCurrent:()=>active})));await modelStep();fireEvent.change(screen.getByLabelText('安装测点'),{target:{value:'new'}});fireEvent.change(screen.getByLabelText('新测点名称'),{target:{value:'新位置'}});fields();fireEvent.click(screen.getByRole('button',{name:'新增并下发'}));await waitFor(()=>expect(finish).toBeTypeOf('function'));active=false;await act(async()=>finish({unit_id:initialScope.unit_id,point_id:'91000000-0000-4000-8000-000000000007',name:'新位置'}));expect(screen.queryByRole('option',{name:'新位置'})).not.toBeInTheDocument();expect(api.mutate).toHaveBeenCalledOnce();expect(base(api.mutate.mock.calls[0][0])).toBe('/measurement-points')})
it('后端BLOCKED或停用塘没有可执行新增按钮，不造第一条总线',async()=>{options={...options,buses:[],can_create:false,readiness:{state:'BLOCKED',reason_code:'NO_BUS'}};render(tree());fireEvent.change(screen.getByLabelText('探头连接的盒子'),{target:{value:initialScope.gateway_id}});await screen.findByText('盒子尚无可用总线');fireEvent.change(screen.getByLabelText('探头型号'),{target:{value:initialModelKey(initialModel)}});expect(screen.getByRole('button',{name:'新增并下发'})).toBeDisabled();expect(screen.queryByLabelText('波特率')).not.toBeInTheDocument();expect(api.mutate).not.toHaveBeenCalled()})
it('已配置任务仅显示本人结果，无新探头地址编辑或旧探头维护入口',async()=>{current={...clone(configuredInitialJob),can_edit:false,read_only:true};jobs=[current];render(tree());fireEvent.change(screen.getByLabelText('探头连接的盒子'),{target:{value:initialScope.gateway_id}});await screen.findByText('本人的接入任务');fireEvent.click(screen.getByText('本人的接入任务'));fireEvent.click(screen.getByRole('button',{name:'查看本次任务'}));await screen.findByText(/等待设备同步/);expect(screen.queryByLabelText('探头当前实际地址')).not.toBeInTheDocument();expect(screen.queryByText('编辑采集配置')).not.toBeInTheDocument();expect(screen.getByText('等待本探头有效采样')).toBeInTheDocument();expect(api.mutate).not.toHaveBeenCalled()})
it('管理员显式initial链接也走窄流程；没有窄权限时不能降级完整配置',async()=>{window.history.replaceState(null,'','/sensor-onboarding?initial=true&gateway_id='+initialScope.gateway_id);const full={...initialAccess,effective_permissions:[...initialAccess.effective_permissions,'gateway:update','gateway:read','template.read','metric:read']};const view=render(tree(full));await screen.findByRole('option',{name:'合成厂家 · 溶氧水温探头（版本 2）'});expect(api.read.mock.calls.every(([path])=>!forbidden(path))).toBe(true);view.unmount();api.read.mockClear();render(tree({...full,effective_permissions:full.effective_permissions.filter(code=>code!=='sensor:create')}));expect(screen.getByText('当前账号无法使用新探头首次接入服务')).toBeInTheDocument();expect(api.read).not.toHaveBeenCalled()})
it('未知建点结果固定原名称和key重试，不自动造第二个测点',async()=>{
 options={...options,points:[]};const original=api.mutate.getMockImplementation()!;let first=true;api.mutate.mockImplementation(async(...args)=>{if(base(args[0])==='/measurement-points'&&first){first=false;throw new Error('offline')}return original(...args)})
 render(tree());await modelStep();fireEvent.change(screen.getByLabelText('安装测点'),{target:{value:'new'}});fireEvent.change(screen.getByLabelText('新测点名称'),{target:{value:'新位置'}});fields();fireEvent.click(screen.getByRole('button',{name:'新增并下发'}));await screen.findByRole('button',{name:'重试确认测点'});expect(screen.getByLabelText('新测点名称')).toBeDisabled();fireEvent.click(screen.getByRole('button',{name:'重试确认测点'}));await screen.findByText(/等待设备同步/)
 const points=api.mutate.mock.calls.filter(([path])=>base(path)==='/measurement-points');expect(points).toHaveLength(2);expect(points[1][2]).toEqual(points[0][2]);expect(points[1][3]).toEqual(points[0][3]);expect(api.mutate.mock.calls.find(([path])=>base(path)==='/sensor-initializations')![2].point_id).toBe('91000000-0000-4000-8000-000000000007')
})
it('停用塘只展示必要读取结果，不允许建立新任务',async()=>{render(tree(initialAccess,initialPond({canWrite:false,unit:{unit_id:initialScope.unit_id,station_id:initialScope.station_id,organization_id:initialScope.organization_id,code:'34',name:'34号塘',status:'INACTIVE'}})));fireEvent.change(screen.getByLabelText('探头连接的盒子'),{target:{value:initialScope.gateway_id}});await screen.findByText('该塘已停用，不能新增探头');fireEvent.change(screen.getByLabelText('探头型号'),{target:{value:initialModelKey(initialModel)}});expect(screen.getByRole('button',{name:'新增并下发'})).toBeDisabled();expect(api.mutate).not.toHaveBeenCalled()})
it('server继续允许本次设置时仅编辑同一新探头，不由前端以保存次数判定结束',async()=>{options={...options,configuration:{revision:5,reported_revision:5,sync_status:'APPLIED'}};current={...configuredInitialJob,can_edit:true,read_only:false};jobs=[current];render(tree());fireEvent.change(screen.getByLabelText('探头连接的盒子'),{target:{value:initialScope.gateway_id}});await screen.findByText('本人的接入任务');fireEvent.click(screen.getByText('本人的接入任务'));fireEvent.click(screen.getByRole('button',{name:'查看本次任务'}));expect(await screen.findByLabelText('探头当前实际地址')).toBeEnabled();expect(screen.getByLabelText('探头当前实际地址')).toHaveValue(5);expect(screen.queryByLabelText('波特率')).not.toBeInTheDocument();expect(screen.queryByRole('button',{name:'编辑采集配置'})).not.toBeInTheDocument();expect(api.mutate).not.toHaveBeenCalled()})
it('保存双击只发送一次事务，请求未返回前不允许另建或改地址',async()=>{let finish!:(value:unknown)=>void;const original=api.mutate.getMockImplementation()!;api.mutate.mockImplementation(async(...args)=>base(args[0]).endsWith('/save')?new Promise(resolve=>{finish=resolve}):original(...args));render(tree());await draftStep();await checked();const button=screen.getByRole('button',{name:/^(新增并下发|保存并同步)$/});act(()=>{fireEvent.click(button);fireEvent.click(button)});await waitFor(()=>expect(finish).toBeTypeOf('function'));expect(api.mutate.mock.calls.filter(([path])=>base(path).endsWith('/save'))).toHaveLength(1);expect(screen.getByLabelText('探头当前实际地址')).toBeDisabled();current=clone(configuredInitialJob);jobs=[current];options={...options,configuration:{revision:5,reported_revision:4,sync_status:'WAITING_DEVICE'}};await act(async()=>finish({job:configuredInitialJob,replayed:false,submission:initialSubmission}));await screen.findByText(/等待设备同步/)})
it('显式首次链接里的外塘盒子不能自动换成当前塘第一只盒子',async()=>{window.history.replaceState(null,'','/sensor-onboarding?initial=true&gateway_id=foreign');render(tree());expect(screen.getByLabelText('探头连接的盒子')).toHaveValue('');expect(api.read).not.toHaveBeenCalled();expect(api.mutate).not.toHaveBeenCalled()})
it('同任务两个同步读取乱序时，只显示最近一次请求的ACK摘要',async()=>{current=clone(configuredInitialJob);jobs=[current];render(tree());fireEvent.change(screen.getByLabelText('探头连接的盒子'),{target:{value:initialScope.gateway_id}});await screen.findByText('本人的接入任务');fireEvent.click(screen.getByText('本人的接入任务'));fireEvent.click(screen.getByRole('button',{name:'查看本次任务'}));await screen.findByText(/等待设备同步/);let finish!:(value:unknown)=>void,calls=0;const original=api.read.getMockImplementation()!;api.read.mockImplementation(async(path:string)=>{if(base(path)==='/sensor-initializations/'+initialJob.initialization_id){calls++;return calls===1?new Promise(resolve=>{finish=resolve}):{...configuredInitialJob,acceptance:{...configuredInitialJob.acceptance,accepted_ack:true,ack_at:'2026-10-24T12:01:00Z'},configuration:{...configuredInitialJob.configuration,reported_revision:5,application_state:'APPLIED',sync_status:'APPLIED'}}}return original(path)});fireEvent.click(screen.getByRole('button',{name:'刷新本次同步状态'}));await waitFor(()=>expect(finish).toBeTypeOf('function'));fireEvent.click(screen.getByRole('button',{name:'刷新本次同步状态'}));await screen.findByText(/设备已确认/);await act(async()=>finish(configuredInitialJob));expect(screen.getByText(/设备已确认/)).toBeInTheDocument();expect(screen.queryByText(/等待设备同步/)).not.toBeInTheDocument()})
it('重新读取与自动轮询交叉乱序时，旧load不能覆盖较新的ACK摘要',async()=>{
 let poll:(()=>void)|undefined,finish!:(value:unknown)=>void
 const timer=vi.spyOn(window,'setInterval').mockImplementation((handler,delay)=>{if(delay===10000&&typeof handler==='function')poll=()=>handler();return 456789})
 try{
  current=clone(configuredInitialJob);jobs=[current];render(tree());fireEvent.change(screen.getByLabelText('探头连接的盒子'),{target:{value:initialScope.gateway_id}});await screen.findByText('本人的接入任务');fireEvent.click(screen.getByText('本人的接入任务'));fireEvent.click(screen.getByRole('button',{name:'查看本次任务'}));await screen.findByText(/等待设备同步/);await waitFor(()=>expect(poll).toBeTypeOf('function'))
  let calls=0;const original=api.read.getMockImplementation()!;api.read.mockImplementation(async(path:string)=>{if(base(path)==='/sensor-initializations/'+initialJob.initialization_id){calls++;return calls===1?new Promise(resolve=>{finish=resolve}):{...configuredInitialJob,acceptance:{...configuredInitialJob.acceptance,accepted_ack:true,ack_at:'2026-10-24T12:01:00Z'},configuration:{...configuredInitialJob.configuration,reported_revision:5,application_state:'APPLIED',sync_status:'APPLIED'}}}return original(path)})
  fireEvent.click(screen.getByRole('button',{name:'重新读取接入资料'}));await waitFor(()=>expect(finish).toBeTypeOf('function'));act(()=>poll!());await waitFor(()=>expect(calls).toBe(2));await act(async()=>{await Promise.resolve()})
  await act(async()=>finish(configuredInitialJob));await screen.findByText(/设备已确认/);expect(screen.queryByText(/等待设备同步/)).not.toBeInTheDocument()
 }finally{timer.mockRestore()}
})
it('本人未接通任务按servercan_edit可修正，不被新建readiness阻挡',async()=>{options={...options,can_create:false,readiness:{state:'BLOCKED',reason_code:'CONFIG_NOT_APPLIED'},configuration:{revision:5,reported_revision:4,sync_status:'WAITING_DEVICE'}};current={...configuredInitialJob,can_edit:true,read_only:false};jobs=[current];render(tree());fireEvent.change(screen.getByLabelText('探头连接的盒子'),{target:{value:initialScope.gateway_id}});await screen.findByText('本人的接入任务');fireEvent.click(screen.getByText('本人的接入任务'));fireEvent.click(screen.getByRole('button',{name:'查看本次任务'}));expect(await screen.findByLabelText('探头当前实际地址')).toBeEnabled();expect(screen.getByText(/等待设备同步/)).toBeInTheDocument();fireEvent.change(screen.getByLabelText('探头当前实际地址'),{target:{value:'6'}});expect(screen.getByRole('button',{name:'检查本次调整'})).toBeEnabled();expect(api.mutate).not.toHaveBeenCalled()})
it('不同本人任务即使参数相同也不共用preview命令key',async()=>{
 const other={...initialJob,initialization_id:'91000000-0000-4000-8000-000000000099',asset_id:'another-own-new',name:'另一任务'};jobs=[other];const originalRead=api.read.getMockImplementation()!,originalWrite=api.mutate.getMockImplementation()!
 api.read.mockImplementation(async(path:string)=>base(path)==='/sensor-initializations/'+other.initialization_id?other:originalRead(path));api.mutate.mockImplementation(async(...args)=>{if(base(args[0]).endsWith('/save'))throw {reasonCode:'CONFIG_VERSION_CONFLICT'};const value=await originalWrite(...args);return base(args[0])==='/sensor-initializations/'+other.initialization_id+'/preview'?{...value,initialization_id:other.initialization_id}:value})
 render(tree());await draftStep();await checked();fireEvent.click(screen.getByRole('button',{name:'新增并下发'}));await screen.findByRole('alert');fireEvent.click(screen.getByText('本人的接入任务'));const row=screen.getByText('另一任务').closest<HTMLElement>('.onboarding-task-row')!;fireEvent.click(within(row).getByRole('button',{name:'查看本次任务'}));await screen.findByRole('heading',{name:'另一任务'});await checked();fireEvent.click(screen.getByRole('button',{name:'新增并下发'}));await screen.findByRole('alert')
 const calls=api.mutate.mock.calls.filter(([path])=>base(path).endsWith('/preview'));expect(calls).toHaveLength(2);expect(calls[0][2]).toEqual(calls[1][2]);expect(calls[0][0]).not.toBe(calls[1][0]);expect(calls[0][3].idempotencyKey).not.toBe(calls[1][3].idempotencyKey)
})
it('acceptedACK但无本probe合法采样时不结束首次权限，不把旧probe入库当完成',async()=>{current={...configuredInitialJob,acceptance:{...configuredInitialJob.acceptance,accepted_ack:true,ack_at:'2026-10-24T12:01:00Z'},configuration:{...configuredInitialJob.configuration,application_state:'APPLIED',reported_revision:5}};jobs=[current];render(tree());fireEvent.change(screen.getByLabelText('探头连接的盒子'),{target:{value:initialScope.gateway_id}});await screen.findByText('本人的接入任务');fireEvent.click(screen.getByText('本人的接入任务'));fireEvent.click(screen.getByRole('button',{name:'查看本次任务'}));await screen.findByText(/设备已确认/);expect(screen.queryByText('本次首次接入已完成')).not.toBeInTheDocument();expect(screen.getByLabelText('探头当前实际地址')).toBeEnabled();expect(screen.getByText('等待本探头有效采样')).toBeInTheDocument()})
it('完成同key保存回执允许额外完成版本，双证据完成后只读且不给水质数值',async()=>{const original=api.mutate.getMockImplementation()!;api.mutate.mockImplementation(async(...args)=>{if(base(args[0]).endsWith('/save')){current=clone(completeInitialJob);jobs=[current];options={...options,configuration:{revision:5,reported_revision:5,sync_status:'APPLIED'}};return {job:{...current,acceptance:{...current.acceptance,value:987654}},submission:initialSubmission,replayed:true}}return original(...args)});render(tree());await draftStep();await checked();fireEvent.click(screen.getByRole('button',{name:/^(新增并下发|保存并同步)$/}));await screen.findByText('本次首次接入已完成');expect(screen.queryByLabelText('探头当前实际地址')).not.toBeInTheDocument();expect(screen.getByText('本探头有效数据已入库')).toBeInTheDocument();expect(screen.getByText('本地测试接入记录')).toBeInTheDocument();expect(document.body).not.toHaveTextContent('987654');expect(api.read.mock.calls.every(([path])=>!forbidden(path))).toBe(true)})
it('本塘接入记录不需要当前盒子，移走的完成记录仅GET冻结信息、无B目录或水质',async()=>{jobs=[{...completeInitialJob,gateway_id:'91000000-0000-4000-8000-000000000077'}];current=jobs[0];render(tree(initialAccess,initialPond(),[]));fireEvent.click(screen.getByRole('tab',{name:'本塘接入记录'}));await screen.findByRole('button',{name:'查看接入记录'});expect(new URL(api.read.mock.calls[0][0],'http://local').searchParams.has('gateway_id')).toBe(false);fireEvent.click(screen.getByRole('button',{name:'查看接入记录'}));await screen.findByText('本次首次接入已完成');expect(screen.queryByLabelText('探头连接的盒子')).not.toBeInTheDocument();expect(screen.queryByLabelText('探头当前实际地址')).not.toBeInTheDocument();expect(screen.queryByRole('button',{name:'保存并同步'})).not.toBeInTheDocument();expect(api.mutate).not.toHaveBeenCalled();expect(api.read.mock.calls.every(([path])=>base(path)==='/sensor-initializations'||base(path)==='/sensor-initializations/'+initialJob.initialization_id)).toBe(true)})
it('历史详情即使server仍允许调试也不挂编辑器；超限失败不伪装成空记录',async()=>{jobs=[initialJob];render(tree(initialAccess,initialPond(),[]));fireEvent.click(screen.getByRole('tab',{name:'本塘接入记录'}));await screen.findByRole('button',{name:'查看接入记录'});fireEvent.click(screen.getByRole('button',{name:'查看接入记录'}));await screen.findByText('尚未保存');expect(screen.queryByLabelText('探头当前实际地址')).not.toBeInTheDocument();expect(screen.queryByRole('button',{name:'保存并同步'})).not.toBeInTheDocument();api.read.mockRejectedValueOnce({reasonCode:'SENSOR_INITIAL_LIST_TOO_LARGE'});fireEvent.click(screen.getByRole('button',{name:'重新读取记录'}));expect(await screen.findByRole('alert')).toHaveTextContent('超出读取上限');expect(screen.queryByText('本塘暂无本人的接入记录')).not.toBeInTheDocument();expect(api.mutate).not.toHaveBeenCalled()})
it('本塘历史分页明确仍有更多，不把第一页当全部',async()=>{const second={...initialJob,initialization_id:'91000000-0000-4000-8000-000000000088',asset_id:'another-record',gateway_id:'91000000-0000-4000-8000-000000000077',name:'另一条历史'};api.read.mockImplementation(async(path:string)=>{const cursor=new URL(path,'http://local').searchParams.get('cursor');return {unit_id:initialScope.unit_id,items:[cursor?second:initialJob],has_more:!cursor,next_cursor:cursor?null:initialJob.initialization_id}});render(tree(initialAccess,initialPond(),[]));fireEvent.click(screen.getByRole('tab',{name:'本塘接入记录'}));await screen.findByText('已读取 1 条，仍有更多记录');fireEvent.click(screen.getByRole('button',{name:'读取更多接入记录'}));await screen.findByText('另一条历史');expect(screen.getByText('已读取 2 条')).toBeInTheDocument();expect(screen.queryByRole('button',{name:'读取更多接入记录'})).not.toBeInTheDocument();expect(api.read.mock.calls.every(([path])=>!new URL(path,'http://local').searchParams.has('gateway_id'))).toBe(true)})
it('切换塘后丢弃旧塘历史列表晚回包，不能显示旧公司/塘的完成记录',async()=>{let finish!:(value:unknown)=>void;const nextUnit='91000000-0000-4000-8000-000000000055';api.read.mockImplementation(async(path:string)=>{const unit=new URL(path,'http://local').searchParams.get('unit_id');return unit===initialScope.unit_id?new Promise(resolve=>{finish=resolve}):{unit_id:nextUnit,items:[],has_more:false,next_cursor:null}});const view=render(tree(initialAccess,initialPond(),[]));fireEvent.click(screen.getByRole('tab',{name:'本塘接入记录'}));await waitFor(()=>expect(finish).toBeTypeOf('function'));view.rerender(tree(initialAccess,initialPond({unit:{unit_id:nextUnit,organization_id:initialScope.organization_id,station_id:initialScope.station_id,name:'35号塘',code:'35',status:'ACTIVE'},scope:{},scopeKey:'unit-next'}),[]));fireEvent.click(screen.getByRole('tab',{name:'本塘接入记录'}));await screen.findByText('本塘暂无本人的接入记录');await act(async()=>finish({unit_id:initialScope.unit_id,items:[{...completeInitialJob,name:'旧塘完成记录'}],has_more:false,next_cursor:null}));expect(screen.queryByText('旧塘完成记录')).not.toBeInTheDocument();expect(screen.queryByText('本次首次接入已完成')).not.toBeInTheDocument();expect(api.mutate).not.toHaveBeenCalled()})
it('保存回执迟到时新塘不能套入旧任务，也不能自动继续读旧盒状态',async()=>{let finish!:(value:unknown)=>void;const original=api.mutate.getMockImplementation()!;api.mutate.mockImplementation(async(...args)=>base(args[0]).endsWith('/save')?new Promise(resolve=>{finish=resolve}):original(...args));const view=render(tree());await draftStep();await checked();fireEvent.click(screen.getByRole('button',{name:/^(新增并下发|保存并同步)$/}));await waitFor(()=>expect(finish).toBeTypeOf('function'));const reads=api.read.mock.calls.length;view.rerender(tree(initialAccess,initialPond({unit:{unit_id:'91000000-0000-4000-8000-000000000055',organization_id:initialScope.organization_id,station_id:initialScope.station_id,name:'35号塘',code:'35',status:'ACTIVE'},scope:{},scopeKey:'saved-unit-next'}),[]));await act(async()=>finish({job:configuredInitialJob,submission:initialSubmission,replayed:false}));expect(screen.queryByText('东侧新探头')).not.toBeInTheDocument();expect(screen.queryByText('本次提交已保存')).not.toBeInTheDocument();expect(api.read).toHaveBeenCalledTimes(reads);expect(screen.getByText('本塘尚无已登记盒子')).toBeInTheDocument()})

it.each([[10,86400,30],[60,86400,60],[10,20,20]])('单盒子总线自动选择，30秒默认遵守服务范围 %i–%i',async(min,max,expected)=>{
 options={...options,limits:{min_interval_seconds:min,max_interval_seconds:max}};render(tree());await screen.findByRole('option',{name:'合成厂家 · 溶氧水温探头（版本 2）'})
 expect(screen.getByLabelText('探头连接的盒子')).toHaveValue(initialGateway.id);expect(screen.queryByLabelText('接在哪一路')).not.toBeInTheDocument();expect(screen.getByLabelText(/采样周期/)).toHaveValue(expected)
 fireEvent.change(screen.getByLabelText('探头型号'),{target:{value:initialModelKey(initialModel)}});fireEvent.change(screen.getByLabelText('安装测点'),{target:{value:initialPoint.point_id}});fireEvent.change(screen.getByLabelText('探头当前实际地址'),{target:{value:'5'}})
 expect(screen.getByLabelText('新探头名称')).toHaveValue(initialPoint.name+' · '+initialModel.model_name);expect(screen.getByText('高级设置').closest('details')).not.toHaveAttribute('open');expect(api.mutate).not.toHaveBeenCalled()
 fireEvent.click(screen.getByRole('button',{name:'新增并下发'}));await screen.findByText(/等待设备同步/);const save=api.mutate.mock.calls.find(([path])=>base(path).endsWith('/save'))!;expect(save[2]).toMatchObject({interval_seconds:expected,bus_id:'rs485-1',modbus_address:5,enabled_channel_keys:['oxygen','water']})
})
it('填入后重新填写不建立任务或更改配置，自定义名称可保留',async()=>{
 render(tree());await draftStep();fields();fireEvent.change(screen.getByLabelText('安装测点'),{target:{value:'new'}});fireEvent.change(screen.getByLabelText('新测点名称'),{target:{value:'另一个位置'}});expect(screen.getByLabelText('新探头名称')).toHaveValue(initialJob.name)
 fireEvent.click(screen.getByRole('button',{name:'重新填写'}));await screen.findByLabelText('探头型号');expect(screen.getByLabelText('探头型号')).toHaveValue('');expect(screen.getByLabelText('探头当前实际地址')).toHaveValue(null);expect(api.mutate).not.toHaveBeenCalled()
})
it('已占用实际地址不能创建任务或覆盖原探头',async()=>{
 render(tree());await draftStep();fireEvent.change(screen.getByLabelText('探头当前实际地址'),{target:{value:'1'}});expect(screen.getByText('该地址已被现有探头占用')).toBeInTheDocument();expect(screen.getByRole('button',{name:'新增并下发'})).toBeDisabled();expect(api.mutate).not.toHaveBeenCalled()
})
it.each([configuredInitialJob,completeInitialJob])('创建回放已进入 $phase 的本人任务时只恢复状态，不自动覆盖现有设置',async(replayed)=>{
 const original=api.mutate.getMockImplementation()!;let first=true;api.mutate.mockImplementation(async(...args)=>{if(base(args[0])==='/sensor-initializations'){if(first){first=false;throw new Error('network')}current=clone(replayed);return current}return original(...args)})
 render(tree());await draftStep();fields();fireEvent.click(screen.getByRole('button',{name:'新增并下发'}));await screen.findByRole('button',{name:'重试确认接入任务'});fireEvent.click(screen.getByRole('button',{name:'重试确认接入任务'}));await screen.findByText(replayed.phase==='COMPLETE'?'本次首次接入已完成':/等待设备同步/)
 expect(api.mutate.mock.calls.map(([path])=>base(path))).toEqual(['/sensor-initializations','/sensor-initializations']);expect(api.mutate.mock.calls[0][3]).toEqual(api.mutate.mock.calls[1][3]);if(replayed.phase==='COMPLETE')expect(screen.queryByLabelText('探头当前实际地址')).not.toBeInTheDocument()
})
it('已有本人草稿可直接复用任务，后台不允许继续编辑的草稿只读',async()=>{
 current={...initialJob,can_edit:false,read_only:true};jobs=[current];render(tree());await screen.findByText('本人的接入任务');fireEvent.click(screen.getByText('本人的接入任务'));fireEvent.click(screen.getByRole('button',{name:'查看本次任务'}));await screen.findByText('本次接入任务仅可查看');expect(screen.queryByLabelText('探头当前实际地址')).not.toBeInTheDocument();expect(screen.queryByRole('button',{name:'新增并下发'})).not.toBeInTheDocument();expect(api.mutate).not.toHaveBeenCalled()
})

const initialRecoveryKey=`hh-sensor-initial:v1:initial-account:${initialScope.organization_id}:${initialScope.station_id}:${initialScope.unit_id}`
it('创建已提交但回执丢失后刷新，只能明确点击同key原请求，不建立第二条草稿',async()=>{
 const original=api.mutate.getMockImplementation()!;let first=true,created=0
 api.mutate.mockImplementation(async(...args)=>{if(base(args[0])==='/sensor-initializations'){if(first){first=false;created++;await original(...args);throw new Error('lost')}return current}return original(...args)})
 let view=render(tree());await draftStep();fields();fireEvent.click(screen.getByRole('button',{name:'新增并下发'}));await screen.findByRole('button',{name:'重试确认接入任务'});const request=api.mutate.mock.calls[0];expect(JSON.parse(sessionStorage.getItem(initialRecoveryKey)!).attempt.key).toBe(request[3].idempotencyKey)
 view.unmount();view=render(tree());await screen.findByRole('button',{name:'重试确认接入任务'});expect(api.mutate).toHaveBeenCalledTimes(1);expect(screen.getByLabelText('探头当前实际地址')).toHaveValue(5);expect(screen.getByLabelText('探头当前实际地址')).toBeDisabled();expect(screen.getByLabelText('探头连接的盒子')).toBeDisabled();expect(screen.getByRole('button',{name:'重新填写'})).toBeDisabled()
 fireEvent.click(screen.getByRole('button',{name:'重试确认接入任务'}));await screen.findByText(/等待设备同步/);expect(created).toBe(1);expect(api.mutate.mock.calls[1]).toEqual(request);expect(sessionStorage.getItem(initialRecoveryKey)).toBeNull()
})
it('请求尚在等待时刷新也保留原key，旧页面晚回执不能清除新的恢复记录',async()=>{
 const original=api.mutate.getMockImplementation()!;let finish!:(value:unknown)=>void,first=true
 api.mutate.mockImplementation(async(...args)=>{if(base(args[0])==='/sensor-initializations'&&first){first=false;const response=await original(...args);return new Promise(resolve=>{finish=()=>resolve(response)})}if(base(args[0])==='/sensor-initializations')return current;return original(...args)})
 let view=render(tree());await draftStep();fields();fireEvent.click(screen.getByRole('button',{name:'新增并下发'}));await waitFor(()=>expect(finish).toBeTypeOf('function'));const saved=sessionStorage.getItem(initialRecoveryKey);expect(saved).not.toBeNull();view.unmount();view=render(tree());await screen.findByRole('button',{name:'重试确认接入任务'});expect(api.mutate).toHaveBeenCalledTimes(1)
 await act(async()=>finish(current));expect(sessionStorage.getItem(initialRecoveryKey)).toBe(saved);fireEvent.click(screen.getByRole('button',{name:'重试确认接入任务'}));await screen.findByText(/等待设备同步/);expect(api.mutate.mock.calls[1]).toEqual(api.mutate.mock.calls[0]);expect(sessionStorage.getItem(initialRecoveryKey)).toBeNull()
})
it('新测点回执丢失并刷新后沿原key继续，不提前建立探头任务',async()=>{
 const original=api.mutate.getMockImplementation()!;let first=true;api.mutate.mockImplementation(async(...args)=>{if(base(args[0])==='/measurement-points'&&first){first=false;throw new Error('lost')}return original(...args)})
 let view=render(tree());await modelStep();fireEvent.change(screen.getByLabelText('安装测点'),{target:{value:'new'}});fireEvent.change(screen.getByLabelText('新测点名称'),{target:{value:'新位置'}});fields();fireEvent.click(screen.getByRole('button',{name:'新增并下发'}));await screen.findByRole('button',{name:'重试确认测点'});view.unmount();view=render(tree());await screen.findByRole('button',{name:'重试确认测点'});expect(api.mutate).toHaveBeenCalledTimes(1);expect(screen.getByLabelText('新测点名称')).toHaveValue('新位置')
 fireEvent.click(screen.getByRole('button',{name:'重试确认测点'}));await screen.findByText(/等待设备同步/);expect(api.mutate.mock.calls[1]).toEqual(api.mutate.mock.calls[0]);expect(api.mutate.mock.calls.filter(([path])=>base(path)==='/sensor-initializations')).toHaveLength(1);expect(sessionStorage.getItem(initialRecoveryKey)).toBeNull()
})
it('补回测点回执时原型号已停用，保留测点并可重选型号',async()=>{
 api.mutate.mockRejectedValueOnce(new Error('lost'))
 const view=render(tree());await modelStep();fireEvent.change(screen.getByLabelText('安装测点'),{target:{value:'new'}});fireEvent.change(screen.getByLabelText('新测点名称'),{target:{value:'新位置'}});fields()
 fireEvent.click(screen.getByRole('button',{name:'新增并下发'}));await screen.findByRole('button',{name:'重试确认测点'});view.unmount()
 options={...options,models:[]};render(tree())
 fireEvent.click(await screen.findByRole('button',{name:'重试确认测点'}))
 await screen.findByText('测点已保存。请选择已发布型号')
 expect(screen.getByLabelText('探头型号')).toBeEnabled()
 expect(screen.getByLabelText('安装测点')).toHaveValue('91000000-0000-4000-8000-000000000007')
 expect(api.mutate.mock.calls[1]).toEqual(api.mutate.mock.calls[0]);expect(api.mutate).toHaveBeenCalledTimes(2)
 expect(sessionStorage.getItem(initialRecoveryKey)).toBeNull()
})
it('保存已提交但丢回执后刷新，保留原任务、preview证明及原版本重放，不重新preview',async()=>{
 const original=api.mutate.getMockImplementation()!;let saved:unknown
 api.mutate.mockImplementation(async(...args)=>{if(base(args[0]).endsWith('/save')){if(!saved){saved=await original(...args);throw new Error('lost')}return saved}return original(...args)})
 let view=render(tree());await draftStep();fields();fireEvent.click(screen.getByRole('button',{name:'新增并下发'}));await screen.findByRole('button',{name:'重试确认保存结果'});const calls=api.mutate.mock.calls.length,request=api.mutate.mock.calls.at(-1);view.unmount();view=render(tree());await screen.findByRole('button',{name:'重试确认保存结果'});expect(api.mutate).toHaveBeenCalledTimes(calls);expect(screen.queryByText('本次提交已保存')).not.toBeInTheDocument()
 fireEvent.click(screen.getByRole('button',{name:'重试确认保存结果'}));await screen.findByText(/等待设备同步/);expect(api.mutate.mock.calls.at(-1)).toEqual(request);expect(api.mutate.mock.calls.filter(([path])=>base(path).endsWith('/preview'))).toHaveLength(1);expect(sessionStorage.getItem(initialRecoveryKey)).toBeNull()
})
it('恢复按账号和塘隔离，返回原账号原塘才提供原请求，不自动续交',async()=>{
 api.mutate.mockRejectedValueOnce(new Error('lost'));let view=render(tree());await draftStep();fields();fireEvent.click(screen.getByRole('button',{name:'新增并下发'}));await screen.findByRole('button',{name:'重试确认接入任务'});const saved=sessionStorage.getItem(initialRecoveryKey)
 view.unmount();view=render(tree(initialAccess,initialPond(),[initialGateway],'another-account'));await screen.findByLabelText('探头型号');expect(screen.queryByRole('button',{name:'重试确认接入任务'})).not.toBeInTheDocument();expect(screen.getByLabelText('新探头名称')).toHaveValue('');expect(api.mutate).toHaveBeenCalledTimes(1);expect(sessionStorage.getItem(initialRecoveryKey)).toBe(saved)
 const otherPond=initialPond({scopeKey:'another-pond',unit:{...initialPond().unit!,unit_id:'91000000-0000-4000-8000-000000000077'}});view.unmount();view=render(tree(initialAccess,otherPond,[]));expect(screen.queryByText('有一项接入结果待确认，请继续原请求')).not.toBeInTheDocument();expect(api.mutate).toHaveBeenCalledTimes(1)
 view.unmount();render(tree());await screen.findByRole('button',{name:'重试确认接入任务'});expect(api.mutate).toHaveBeenCalledTimes(1)
})
it('恢复时权限或塘状态变化仍不可提交，拒绝回执不能抹掉原先未知的请求',async()=>{
 api.mutate.mockRejectedValueOnce(new Error('lost'));let view=render(tree());await draftStep();fields();fireEvent.click(screen.getByRole('button',{name:'新增并下发'}));await screen.findByRole('button',{name:'重试确认接入任务'});const saved=sessionStorage.getItem(initialRecoveryKey)
 view.unmount();view=render(tree(initialAccess,initialPond({canWrite:false})));expect(await screen.findByRole('button',{name:'重试确认接入任务'})).toBeDisabled();expect(api.mutate).toHaveBeenCalledTimes(1)
 view.unmount();window.history.replaceState(null,'','/sensor-onboarding?initial=true');view=render(tree({...initialAccess,effective_permissions:initialAccess.effective_permissions.filter(code=>code!=='sensor:create')}));expect(screen.getByText('当前账号无法使用新探头首次接入服务')).toBeInTheDocument();expect(sessionStorage.getItem(initialRecoveryKey)).toBe(saved)
 view.unmount();view=render(tree());await screen.findByRole('button',{name:'重试确认接入任务'});api.mutate.mockRejectedValueOnce({reasonCode:'FUNCTION_FORBIDDEN'});fireEvent.click(screen.getByRole('button',{name:'重试确认接入任务'}));await screen.findByRole('alert');expect(sessionStorage.getItem(initialRecoveryKey)).toBe(saved);expect(screen.getByRole('button',{name:'重新填写'})).toBeDisabled()
})
it('恢复存储写入失败时不发起新操作，恢复可写后仅明确点击重试',async()=>{
 render(tree());await draftStep();fields();const write=vi.spyOn(Storage.prototype,'setItem').mockImplementation(()=>{throw new Error('quota')})
 try{fireEvent.click(screen.getByRole('button',{name:'新增并下发'}));await screen.findByText('无法保存本次接入恢复记录，请保持此页面并重试');expect(api.mutate).not.toHaveBeenCalled();expect(screen.getByLabelText('探头当前实际地址')).toBeDisabled()}finally{write.mockRestore()}
 fireEvent.click(screen.getByRole('button',{name:'重试确认接入任务'}));await screen.findByText(/等待设备同步/);expect(api.mutate.mock.calls.filter(([path])=>base(path)==='/sensor-initializations')).toHaveLength(1)
})
it('损坏的恢复记录不被静默丢弃后重新创建',async()=>{
 sessionStorage.setItem(initialRecoveryKey,'{broken');render(tree());await screen.findByText('本次接入恢复记录无法读取，请联系管理员核对');expect(screen.queryByRole('button',{name:'新增并下发'})).not.toBeInTheDocument();expect(api.mutate).not.toHaveBeenCalled();expect(sessionStorage.getItem(initialRecoveryKey)).toBe('{broken')
})

it('另一公司同号塘不恢复原公司请求，待确认时新链接也不能替换原盒子',async()=>{
 api.mutate.mockRejectedValueOnce(new Error('lost'));let view=render(tree());await draftStep();fields();fireEvent.click(screen.getByRole('button',{name:'新增并下发'}));await screen.findByRole('button',{name:'重试确认接入任务'});const saved=sessionStorage.getItem(initialRecoveryKey)
 const otherStation={...initialStation,organizationId:'91000000-0000-4000-8000-000000000088'};view.unmount();view=render(tree(initialAccess,initialPond(),[],'initial-account',otherStation));expect(screen.queryByText('有一项接入结果待确认，请继续原请求')).not.toBeInTheDocument();expect(sessionStorage.getItem(initialRecoveryKey)).toBe(saved)
 view.unmount();const otherGateway={...initialGateway,id:'91000000-0000-4000-8000-000000000044',name:'另一盒子'};window.history.replaceState(null,'','/sensor-onboarding?initial=true&gateway_id='+otherGateway.id);render(tree(initialAccess,initialPond(),[initialGateway,otherGateway]));await screen.findByRole('button',{name:'重试确认接入任务'});expect(screen.getByLabelText('探头连接的盒子')).toHaveValue(initialGateway.id);expect(screen.getByLabelText('探头连接的盒子')).toBeDisabled();expect(api.mutate).toHaveBeenCalledTimes(1)
})
it('正常确认清理恢复记录，刷新不重放已知完成的新增',async()=>{
 let view=render(tree());await draftStep();fields();fireEvent.click(screen.getByRole('button',{name:'新增并下发'}));await screen.findByText(/等待设备同步/);expect(sessionStorage.getItem(initialRecoveryKey)).toBeNull();const calls=api.mutate.mock.calls.length;view.unmount();view=render(tree());await screen.findByLabelText('探头型号');expect(screen.queryByText('有一项接入结果待确认，请继续原请求')).not.toBeInTheDocument();expect(api.mutate).toHaveBeenCalledTimes(calls)
})
it('同页权限收回再恢复，以及同塘新scopeKey，均保留待确认原操作',async()=>{
 window.history.replaceState(null,'','/sensor-onboarding?initial=true');api.mutate.mockRejectedValueOnce(new Error('lost'));const view=render(tree());await draftStep();fields();fireEvent.click(screen.getByRole('button',{name:'新增并下发'}));await screen.findByRole('button',{name:'重试确认接入任务'});const saved=sessionStorage.getItem(initialRecoveryKey)
 view.rerender(tree({...initialAccess,effective_permissions:initialAccess.effective_permissions.filter(code=>code!=='sensor:create')}));expect(screen.getByText('当前账号无法使用新探头首次接入服务')).toBeInTheDocument();view.rerender(tree(initialAccess,initialPond({scopeKey:'same-unit-new-serial'})));await screen.findByRole('button',{name:'重试确认接入任务'});expect(api.mutate).toHaveBeenCalledTimes(1);expect(sessionStorage.getItem(initialRecoveryKey)).toBe(saved);expect(screen.getByLabelText('探头当前实际地址')).toHaveValue(5)
})
it('确认后会话记录清理失败仍诚实显示结果，刷新仅同key确认保存',async()=>{
 let view=render(tree());await draftStep();fields();const remove=vi.spyOn(Storage.prototype,'removeItem').mockImplementation(()=>{throw new Error('disabled')})
 try{fireEvent.click(screen.getByRole('button',{name:'新增并下发'}));await screen.findByText(/等待设备同步/);expect(screen.getByText('结果已确认，但恢复记录尚未清理，请保持此页面')).toBeInTheDocument();expect(sessionStorage.getItem(initialRecoveryKey)).not.toBeNull()}finally{remove.mockRestore()}
 const last=api.mutate.mock.calls.at(-1),count=api.mutate.mock.calls.length;view.unmount();view=render(tree());await screen.findByRole('button',{name:'重试确认保存结果'});expect(api.mutate).toHaveBeenCalledTimes(count);fireEvent.click(screen.getByRole('button',{name:'重试确认保存结果'}));await screen.findByText(/等待设备同步/);expect(api.mutate.mock.calls.at(-1)).toEqual(last);expect(sessionStorage.getItem(initialRecoveryKey)).toBeNull()
})

it('同名任务以总线地址区分，刷新完成后列表同步显示真实状态',async()=>{
 current=clone(configuredInitialJob);jobs=[current,{...clone(configuredInitialJob),initialization_id:'91000000-0000-4000-8000-000000000088',asset_id:'second-probe',new_device_config:{...configuredInitialJob.new_device_config!,modbus_address:6}}]
 render(tree());fireEvent.change(screen.getByLabelText('探头连接的盒子'),{target:{value:initialScope.gateway_id}})
 await screen.findByText('本人的接入任务');fireEvent.click(screen.getByText('本人的接入任务'))
 expect(screen.getByText('485 · 地址 5')).toBeInTheDocument();expect(screen.getByText('485 · 地址 6')).toBeInTheDocument()
 const first=screen.getByText('485 · 地址 5').closest<HTMLElement>('.onboarding-task-row')!
 fireEvent.click(within(first).getByRole('button',{name:'查看本次任务'}));await screen.findByText(/等待设备同步/)
 current={...clone(completeInitialJob),version:current.version+1};fireEvent.click(screen.getByRole('button',{name:'刷新本次同步状态'}))
 await screen.findByText('本次首次接入已完成')
 expect(within(first).getByText(/首次接入完成/)).toBeInTheDocument();expect(within(first).queryByText(/尚未完成/)).not.toBeInTheDocument()
 expect(api.mutate).not.toHaveBeenCalled()
})
it('已有任务离开编辑明确为接入另一只，不暗示清空已保存配置',async()=>{
 current=clone(configuredInitialJob);jobs=[current];render(tree());fireEvent.change(screen.getByLabelText('探头连接的盒子'),{target:{value:initialScope.gateway_id}})
 await screen.findByText('本人的接入任务');fireEvent.click(screen.getByText('本人的接入任务'));fireEvent.click(screen.getByRole('button',{name:'查看本次任务'}));await screen.findByText(/等待设备同步/)
 expect(screen.queryByRole('button',{name:'重新填写'})).not.toBeInTheDocument();fireEvent.click(screen.getByRole('button',{name:'接入另一只探头'}));await screen.findByLabelText('探头型号');expect(api.mutate).not.toHaveBeenCalled()
})
it('本塘历史同名探头展示各自原接入地址',async()=>{
 jobs=[clone(configuredInitialJob),{...clone(configuredInitialJob),initialization_id:'91000000-0000-4000-8000-000000000088',asset_id:'second-probe',new_device_config:{...configuredInitialJob.new_device_config!,modbus_address:6}}]
 render(tree());fireEvent.click(screen.getByRole('tab',{name:'本塘接入记录'}));await screen.findByText('已读取 2 条')
 expect(screen.getByRole('columnheader',{name:'接入地址'})).toBeInTheDocument();expect(screen.getByRole('cell',{name:'485 · 地址 5'})).toBeInTheDocument();expect(screen.getByRole('cell',{name:'485 · 地址 6'})).toBeInTheDocument();expect(api.mutate).not.toHaveBeenCalled()
})

vi.mock('./baseSampleTime', async () => ({ ...await vi.importActual<typeof import('./baseSampleTime')>('./baseSampleTime'), useBaseBusinessTimezone: () => 'Asia/Shanghai' }))

it('保存后自动跟进同一任务直到有效采样，轮询不重发保存且完成后停止',async()=>{
 let poll:(()=>void)|undefined
 const timer=vi.spyOn(window,'setInterval').mockImplementation(handler=>{poll=handler as ()=>void;return 731}),clear=vi.spyOn(window,'clearInterval')
 try{
  current=clone(configuredInitialJob);jobs=[current];render(tree());fireEvent.change(screen.getByLabelText('探头连接的盒子'),{target:{value:initialScope.gateway_id}})
  await screen.findByText('本人的接入任务');fireEvent.click(screen.getByText('本人的接入任务'));fireEvent.click(screen.getByRole('button',{name:'查看本次任务'}));await screen.findByText(/等待设备同步/)
  current={...clone(completeInitialJob),version:current.version+1}
  await act(async()=>{poll!();await Promise.resolve()})
  expect(await screen.findByText('本次首次接入已完成')).toBeInTheDocument();expect(api.mutate).not.toHaveBeenCalled();expect(clear).toHaveBeenCalledWith(731)
 }finally{timer.mockRestore();clear.mockRestore()}
})

it('两路的盒子：要选接在哪一路，不预选，没选不能下发；两路可以都有地址 1',async()=>{
 options={...options,buses:[{...options.buses[0],occupied_addresses:[1]},{...options.buses[0],bus_id:'rs485-2',occupied_addresses:[]}]}
 render(tree());await draftStep();fireEvent.change(screen.getByLabelText('探头当前实际地址'),{target:{value:'1'}})
 const port=screen.getByLabelText('接在哪一路') as HTMLSelectElement,submit=screen.getByRole('button',{name:'新增并下发'})
 expect(port).toHaveValue('');expect(port).toBeVisible();expect([...port.options].slice(1).map(item=>item.textContent)).toEqual(['485 第 1 路（A1/B1）','485 第 2 路（A2/B2）'])
 expect(screen.getByText('请选择接在哪一路')).toBeInTheDocument();expect(submit).toBeDisabled()
 fireEvent.change(port,{target:{value:'rs485-1'}});expect(screen.getByText('该地址已被现有探头占用')).toBeInTheDocument();expect(submit).toBeDisabled()
 fireEvent.change(port,{target:{value:'rs485-2'}});expect(submit).toBeEnabled();fireEvent.click(submit);await screen.findByText(/等待设备同步/)
 expect(api.mutate.mock.calls.find(([path])=>base(path).endsWith('/save'))![2]).toMatchObject({bus_id:'rs485-2',modbus_address:1})
})
