import { act,fireEvent,render,screen,waitFor,within } from '@testing-library/react'
import { beforeEach,expect,it,vi } from 'vitest'
import { AdminPondContext,AdminPondScope,parsePondGateways,parsePonds,pondQuery,usePondApi,type AdminPondValue ,pondContextError} from './AdminPondContext'
import { PermissionContext } from './PermissionContext'
import type { Station } from './types'
const api=vi.hoisted(()=>({mode:'api',read:vi.fn(),mutate:vi.fn()}));vi.mock('./api',()=>({adminApi:api}))
const ids={base:'10000000-0000-4000-8000-000000000001',baseB:'10000000-0000-4000-8000-000000000002',org:'20000000-0000-4000-8000-000000000001',a:'30000000-0000-4000-8000-000000000001',b:'30000000-0000-4000-8000-000000000002',gateway:'40000000-0000-4000-8000-000000000001'}
const station:Station={id:ids.base,code:'甲基地编号',name:'本地甲基地',organizationId:ids.org,organization:'本地公司',status:'ACTIVE',source:'DEVICE',freshness:'',gatewayCount:0,sensorCount:0}
const units=[{unit_id:ids.a,station_id:ids.base,organization_id:ids.org,code:'测试1',name:'测试1塘',status:'ACTIVE'},{unit_id:ids.b,station_id:ids.base,organization_id:ids.org,code:'35',name:'35号塘',status:'INACTIVE'}]
const directory={items:units,station_id:ids.base,has_more:false,read_only:true}
const gateway={gateway_id:ids.gateway,station_id:ids.baseB,gateway_code:'本地盒子1',node_id:'本地节点',serial_no:'',firmware_version:'',auth_status:'ACTIVE',version:1,unit_id:ids.a,assignment_basis:'REGISTERED_PLAN',assignment_state:'WAITING_DATA',control_eligible:false}
function gatewayPacket(operation='gateways',unit=ids.a,items=[gateway]){const action=({gateways:'gateway.read',sensors:'sensor.read',telemetry:'telemetry.read',sensor_create:'sensor.create'} as Record<string,string>)[operation];return{items:action==='gateway.read'?items:items.map(({assignment_state:_state,...row})=>row),unit_id:unit,has_more:false,read_only:true,operation:action,minimal_relation:action!=='gateway.read'}}
function ScopeView(){const api=usePondApi();return<><p data-testid="gateways">{api.context?.gateways.map(g=>g.name+'|'+g.stationCode).join(',')}</p><button onClick={()=>{void api.read('/gateways/'+ids.gateway+'/configuration').catch(()=>{})}}>读配置</button><button onClick={()=>{void api.mutate('/gateways/'+ids.gateway+'/configuration','POST',{desired:{node_id:'node'},expected_revision:2},{idempotencyKey:'原命令'}).catch(()=>{})}}>写配置</button></>}
const owner={displayName:'同名账号',roles:['ORG_ADMIN']}
beforeEach(()=>{window.history.replaceState({},'','/');api.read.mockReset();api.mutate.mockReset();api.read.mockImplementation(path=>Promise.resolve(String(path).startsWith('/ponds?')?directory:gatewayPacket(new URLSearchParams(String(path).split('?')[1]).get('operation')??'gateways')));api.mutate.mockResolvedValue({ok:true})})
it('多个塘时先手选，未选不会读取盒子/配置或写配置',async()=>{api.read.mockResolvedValue(directory);render(<AdminPondScope station={station} operation="gateways" account={owner}>{()=> <ScopeView/>}</AdminPondScope>);await screen.findByRole('option',{name:'塘口 · 测试1塘'});expect(screen.getByLabelText('当前塘口或地块')).toHaveValue('');fireEvent.click(screen.getByText('读配置'));fireEvent.click(screen.getByText('写配置'));await act(async()=>{});expect(api.read).toHaveBeenCalledTimes(1);expect(api.mutate).not.toHaveBeenCalled()})
it('当前基地只有一个可访问塘时自动选中它，并写入地址栏',async()=>{api.read.mockImplementation(path=>Promise.resolve(String(path).startsWith('/ponds?')?{...directory,items:units.slice(0,1)}:gatewayPacket()));const changed=vi.fn();render(<AdminPondScope station={station} operation="gateways" account={owner} onUnitChange={changed}>{()=> <ScopeView/>}</AdminPondScope>);await waitFor(()=>expect(screen.getByLabelText('当前塘口或地块')).toHaveValue(ids.a));expect(changed).toHaveBeenCalledWith(ids.a);expect(new URLSearchParams(window.location.search).get('unit_id')).toBe(ids.a);await waitFor(()=>expect(screen.getByTestId('gateways')).toHaveTextContent('本地盒子1'))})
it('目录URL重验后才选塘，网关按业务assignment而非technical origin过滤',async()=>{window.history.replaceState({},'','/?unit_id='+ids.a);render(<AdminPondScope station={station} operation="sensors" account={owner}>{()=> <ScopeView/>}</AdminPondScope>);await waitFor(()=>expect(screen.getByTestId('gateways')).toHaveTextContent('本地盒子1|甲基地编号'));expect(api.read).toHaveBeenCalledWith('/ponds/'+ids.a+'/gateways?operation=sensors');fireEvent.click(screen.getByText('读配置'));await waitFor(()=>expect(api.read).toHaveBeenCalledWith('/gateways/'+ids.gateway+'/configuration?unit_id='+ids.a));expect(parsePondGateways(gatewayPacket(),units[0] as never,station)[0].technicalStationId).toBe(ids.baseB)})
it('停用塘可选历史但所有写被本地拦截，无安装时刻/DEPLOY提交',async()=>{api.read.mockImplementation(path=>Promise.resolve(String(path).startsWith('/ponds?')?directory:gatewayPacket('gateways',ids.b,[])));render(<AdminPondScope station={station} operation="gateways" account={owner}>{()=> <ScopeView/>}</AdminPondScope>);await screen.findByRole('option',{name:'塘口 · 35号塘（已停用）'});fireEvent.change(screen.getByLabelText('当前塘口或地块'),{target:{value:ids.b}});await act(async()=>{});fireEvent.click(screen.getByText('写配置'));await act(async()=>{});expect(api.mutate).not.toHaveBeenCalled();expect(screen.getByRole('status')).toHaveTextContent('可查看历史')})
it('配置/测点/接入body携unit，辅助维护仅query携unit且保留CAS和原key',async()=>{const scope={},context:AdminPondValue={scope,scopeKey:'local',unit:units[0] as never,station,gateways:[],gatewaysLoading:false,gatewaysError:'',canWrite:true,isCurrent:()=>true,refresh:vi.fn()};function Writes(){const p=usePondApi();return<button onClick={()=>{void(async()=>{await p.mutate('/gateways/g/configuration/preview','POST',{desired:{node_id:'n'},expected_revision:7},{version:7,idempotencyKey:'old'});await p.mutate('/measurement-points','POST',{station_id:ids.base,name:'水面'},{idempotencyKey:'point'});await p.mutate('/gateways/g/diagnostic-reads','POST',{version:7},{idempotencyKey:'diag'})})()}}>保存</button>}render(<AdminPondContext.Provider value={context}><Writes/></AdminPondContext.Provider>);fireEvent.click(screen.getByText('保存'));await waitFor(()=>expect(api.mutate).toHaveBeenCalledTimes(3));expect(api.mutate.mock.calls[0]).toEqual(['/gateways/g/configuration/preview','POST',{desired:{node_id:'n'},expected_revision:7,unit_id:ids.a},{version:7,idempotencyKey:'old'}]);expect(api.mutate.mock.calls[2]).toEqual(['/gateways/g/diagnostic-reads?unit_id='+ids.a,'POST',{version:7},{idempotencyKey:'diag'}])})
it('不接受错基地/部分目录/重复ID，拒把错塘设备当当前；不伪造在线',()=>{expect(()=>parsePonds({...directory,has_more:true},station)).toThrow();expect(()=>parsePonds({...directory,items:[units[0],units[0]]},station)).toThrow();expect(()=>parsePonds({...directory,station_id:ids.baseB},station)).toThrow();expect(()=>parsePondGateways({items:[{...gateway,unit_id:ids.b}],unit_id:ids.a,has_more:false,read_only:true},units[0] as never,station)).toThrow();const result=parsePondGateways(gatewayPacket(),units[0] as never,station)[0];expect(result.status).toBe('需关注');expect(result.assignmentState).toBe('WAITING_DATA');expect(result.controlEligible).toBe(false);expect(()=>pondQuery('/gateways/g?unit_id='+ids.b,ids.a)).toThrow()})
it('同名账号或基地切换立即清旧目录/设备，旧慢响应不能覆盖',async()=>{let finish!:(value:unknown)=>void;api.read.mockImplementation(path=>String(path).startsWith('/ponds?')?Promise.resolve(directory):new Promise(resolve=>{finish=resolve}));const view=render(<AdminPondScope station={station} operation="gateways" account={owner}>{()=> <ScopeView/>}</AdminPondScope>);await screen.findByRole('option',{name:'塘口 · 测试1塘'});fireEvent.change(screen.getByLabelText('当前塘口或地块'),{target:{value:ids.a}});await waitFor(()=>expect(finish).toBeTypeOf('function'));api.read.mockImplementation(()=>new Promise(()=>{}));view.rerender(<AdminPondScope station={{...station,id:ids.baseB}} operation="gateways" account={{...owner}}>{()=> <ScopeView/>}</AdminPondScope>);expect(screen.getByTestId('gateways')).toBeEmptyDOMElement();expect(screen.queryByRole('option',{name:'塘口 · 测试1塘'})).not.toBeInTheDocument();await act(async()=>finish(gatewayPacket()));expect(screen.getByTestId('gateways')).toBeEmptyDOMElement()})
it('切塘后旧异步链不能继续preview→save，即使稍后又回A；同scope背景刷新不误拒',async()=>{let finish!:(v:unknown)=>void;api.read.mockImplementation(()=>new Promise(resolve=>{finish=resolve}));const make=(scope:object,id:string):AdminPondValue=>({scope,scopeKey:id,unit:{...units[0],unit_id:id} as never,station,gateways:[],gatewaysLoading:false,gatewaysError:'',canWrite:true,isCurrent:()=>true,refresh:vi.fn()});function Chain(){const p=usePondApi();return<button onClick={()=>{void(async()=>{await p.read('/gateways/g/configuration');await p.mutate('/gateways/g/configuration','POST',{desired:{},expected_revision:1},{idempotencyKey:'same-key'})})().catch(()=>{})}}>连续操作</button>}const scope={},initial=make(scope,ids.a),view=render(<AdminPondContext.Provider value={initial}><Chain/></AdminPondContext.Provider>);fireEvent.click(screen.getByText('连续操作'));view.rerender(<AdminPondContext.Provider value={{...initial,gatewaysLoading:true}}><Chain/></AdminPondContext.Provider>);await act(async()=>finish({desired_revision:1}));expect(api.mutate).toHaveBeenCalledTimes(1);api.mutate.mockClear();fireEvent.click(screen.getByText('连续操作'));view.rerender(<AdminPondContext.Provider value={make({},ids.b)}><Chain/></AdminPondContext.Provider>);view.rerender(<AdminPondContext.Provider value={make({},ids.a)}><Chain/></AdminPondContext.Provider>);await act(async()=>finish({desired_revision:1}));expect(api.mutate).not.toHaveBeenCalled()})

it('权限事件立即清目录和设备，不继续使用旧编辑；网络未知不会调用失权清理',async()=>{window.history.replaceState({},'','/?unit_id='+ids.a);render(<AdminPondScope station={station} operation="gateways" account={owner}>{()=> <ScopeView/>}</AdminPondScope>);await waitFor(()=>expect(screen.getByTestId('gateways')).not.toBeEmptyDOMElement());act(()=>window.dispatchEvent(new Event('huahai-permissions-changed')));expect(screen.getByTestId('gateways')).toBeEmptyDOMElement();expect(screen.getByLabelText('当前塘口或地块')).toHaveValue('');fireEvent.click(screen.getByText('写配置'));await act(async()=>{});expect(api.mutate).not.toHaveBeenCalled()})
it('实际403撤权清掉当前编辑范围；未知网络错误保留同key供原内容重试',async()=>{const invalidate=vi.fn(),scope={},context:AdminPondValue={scope,scopeKey:'same',unit:units[0] as never,station,gateways:[],gatewaysLoading:false,gatewaysError:'',canWrite:true,isCurrent:()=>true,refresh:vi.fn(),invalidate};function Request(){const p=usePondApi();return<button onClick={()=>{void p.mutate('/gateways/g/configuration','POST',{desired:{},expected_revision:7},{version:7,idempotencyKey:'original-key'}).catch(()=>{})}}>重试</button>}render(<AdminPondContext.Provider value={context}><Request/></AdminPondContext.Provider>);api.mutate.mockRejectedValueOnce({reasonCode:'ADMIN_NETWORK_UNAVAILABLE'});fireEvent.click(screen.getByText('重试'));await act(async()=>{});expect(invalidate).not.toHaveBeenCalled();api.mutate.mockRejectedValueOnce({reasonCode:'FUNCTION_FORBIDDEN'});fireEvent.click(screen.getByText('重试'));await waitFor(()=>expect(invalidate).toHaveBeenCalledOnce());expect(api.mutate.mock.calls[1]).toEqual(api.mutate.mock.calls[0])})
it('纯新增权限只读取对应窄塘目录与盒子关系，不请求盒子全档案',async()=>{render(<AdminPondScope station={station} operation="sensor_create" account={owner}>{()=> <ScopeView/>}</AdminPondScope>);await screen.findByRole('option',{name:'塘口 · 测试1塘'});expect(api.read.mock.calls[0][0]).toContain('operation=sensor_create');fireEvent.change(screen.getByLabelText('当前塘口或地块'),{target:{value:ids.a}});await waitFor(()=>expect(api.read).toHaveBeenCalledWith('/ponds/'+ids.a+'/gateways?operation=sensor_create'));expect(api.read.mock.calls.some(([path])=>String(path).startsWith('/gateways?'))).toBe(false)})
it('接入单会话的查询与每个后续动作也必须携带当前塘，原body/CAS/key保持',async()=>{const scope={},context:AdminPondValue={scope,scopeKey:'local-session',unit:units[0] as never,station,gateways:[],gatewaysLoading:false,gatewaysError:'',canWrite:true,isCurrent:()=>true,refresh:vi.fn()};api.read.mockResolvedValue({unit_id:ids.a});function Session(){const p=usePondApi();return<button onClick={()=>{void(async()=>{await p.read('/gateway-onboardings/session');await p.mutate('/gateway-onboardings/session/cancel','POST',{expected_version:8},{version:8,idempotencyKey:'existing-session-key'})})()}}>取消接入</button>}render(<AdminPondContext.Provider value={context}><Session/></AdminPondContext.Provider>);fireEvent.click(screen.getByText('取消接入'));await waitFor(()=>expect(api.mutate).toHaveBeenCalledOnce());expect(api.read).toHaveBeenCalledWith('/gateway-onboardings/session?unit_id='+ids.a);expect(api.mutate.mock.calls[0]).toEqual(['/gateway-onboardings/session/cancel?unit_id='+ids.a,'POST',{expected_version:8},{version:8,idempotencyKey:'existing-session-key'}])})
it('撤权事件同一批次内到达时已同步阻断旧读→写链，不等下一次React渲染',async()=>{let finish!:(v:unknown)=>void;function Chain(){const p=usePondApi();return<button onClick={()=>{void(async()=>{await p.read('/gateways/g/configuration');await p.mutate('/gateways/g/configuration','POST',{desired:{},expected_revision:1},{idempotencyKey:'held'})})().catch(()=>{})}}>连续写</button>}api.read.mockImplementation(path=>String(path).startsWith('/ponds?')?Promise.resolve(directory):String(path).startsWith('/ponds/')?Promise.resolve(gatewayPacket()):new Promise(resolve=>{finish=resolve}));window.history.replaceState({},'','/?unit_id='+ids.a);render(<AdminPondScope station={station} operation="gateways" account={owner}>{()=> <Chain/>}</AdminPondScope>);await waitFor(()=>expect(screen.getByLabelText('当前塘口或地块')).toHaveValue(ids.a));fireEvent.click(screen.getByText('连续写'));await waitFor(()=>expect(finish).toBeTypeOf('function'));await act(async()=>{window.dispatchEvent(new Event('huahai-permissions-changed'));finish({desired_revision:1});await Promise.resolve()});expect(api.mutate).not.toHaveBeenCalled()})

it('093最小关系目录按功能证明读取，不假填采样状态；完整盒子目录仍严格要求状态',()=>{const minimal=gatewayPacket('sensors'),result=parsePondGateways(minimal,units[0] as never,station,'sensors')[0];expect(result.assignmentState).toBeUndefined();expect(result.status).toBe('需关注');expect(result.controlEligible).toBe(false);expect(()=>parsePondGateways(minimal,units[0] as never,station,'gateways')).toThrow();expect(()=>parsePondGateways({...minimal,minimal_relation:false},units[0] as never,station,'sensors')).toThrow();expect(()=>parsePondGateways({...gatewayPacket(),items:minimal.items},units[0] as never,station,'gateways')).toThrow();expect(parsePondGateways(gatewayPacket('sensor_create'),units[0] as never,station,'sensor_create')[0].assignmentState).toBeUndefined()})

it('合法空编号塘保留null并按已有塘名手选，撤权仍清除范围',async()=>{
 const unnamedCode={...units[0],code:null,name:'未编塘号的塘'}
 api.read.mockResolvedValue({...directory,items:[unnamedCode]})
 render(<AdminPondScope station={station} operation="telemetry" account={owner}>{value=><output data-testid="null-code-scope">{value.unit?JSON.stringify({unit_id:value.unit.unit_id,code:value.unit.code,name:value.unit.name}):''}</output>}</AdminPondScope>)
 await screen.findByRole('option',{name:'塘口 · 未编塘号的塘'})
 // 只有一个可访问塘：自动选中
 await waitFor(()=>expect(screen.getByLabelText('当前塘口或地块')).toHaveValue(ids.a))
 expect(screen.getByTestId('null-code-scope')).toHaveTextContent(JSON.stringify({unit_id:ids.a,code:null,name:'未编塘号的塘'}))
 expect(api.read).toHaveBeenCalledTimes(1)
 act(()=>window.dispatchEvent(new Event('huahai-permissions-changed')))
 expect(screen.getByLabelText('当前塘口或地块')).toBeDisabled()
 expect(screen.getByTestId('null-code-scope')).toBeEmptyDOMElement()
})
it('目录仅兼容显式null编号，缺字段和非字符串编号仍拒绝',()=>{
 const payload={...directory,items:[{...units[0],code:null}]}
 expect(parsePonds(payload,station)[0].code).toBeNull()
 expect(payload.items[0].code).toBeNull()
 for(const code of [undefined,35,false,{}])expect(()=>parsePonds({...payload,items:[{...payload.items[0],code}]},station)).toThrow()
})
it('空编号不能绕过塘身份、公司、基地、状态、完整目录及重复校验',()=>{
 const unit={...units[0],code:null}
 for(const change of [{unit_id:'invalid'},{organization_id:ids.baseB},{station_id:ids.baseB},{status:'UNKNOWN'}])expect(()=>parsePonds({...directory,items:[{...unit,...change}]},station)).toThrow()
 expect(()=>parsePonds({...directory,items:[unit,unit]},station)).toThrow()
 expect(()=>parsePonds({...directory,items:[unit],read_only:false},station)).toThrow()
 expect(()=>parsePonds({...directory,items:[unit],has_more:true},station)).toThrow()
})
it('唯一的塘已停用时不自动选中，仍需手选（只读查看历史）',async()=>{api.read.mockResolvedValue({...directory,items:units.slice(1)});render(<AdminPondScope station={station} operation="gateways" account={owner}>{()=> <ScopeView/>}</AdminPondScope>);await screen.findByRole('option',{name:'塘口 · 35号塘（已停用）'});await act(async()=>{});expect(screen.getByLabelText('当前塘口或地块')).toHaveValue('');expect(new URLSearchParams(window.location.search).get('unit_id')).toBeNull()})

it('选塘的下拉也列出地块，并带类型',async()=>{
 const field='30000000-0000-4000-8000-000000000003'
 api.read.mockResolvedValue({...directory,items:[{...units[0],unit_type:'POND',name:'1 号塘'},{...units[0],unit_id:field,unit_type:'FIELD',code:null,name:'荔枝一区'}]})
 render(<AdminPondScope station={station} operation="gateway_create" account={owner}>{()=> <ScopeView/>}</AdminPondScope>)
 const select=await screen.findByLabelText('当前塘口或地块')
 expect(await within(select).findByRole('option',{name:'地块 · 荔枝一区'})).toBeInTheDocument()
 expect(within(select).getByRole('option',{name:'塘口 · 1 号塘'})).toBeInTheDocument()
 expect(()=>parsePonds({...directory,items:[{...units[0],unit_type:'COOP'}]},station)).toThrow()
})
it('基地里没有塘口也没有地块时如实说明',async()=>{
 api.read.mockResolvedValue({...directory,items:[]})
 render(<AdminPondScope station={station} operation="gateway_create" account={owner}>{()=> <ScopeView/>}</AdminPondScope>)
 expect(await screen.findByText('这个基地还没有塘口或地块')).toBeInTheDocument()
 expect(screen.getByRole('button',{name:'重新读取'})).toBeEnabled()
})
it('空基地给出“去建”；不在用的基地、看不了基地页的人不给',async()=>{
 api.read.mockResolvedValue({...directory,items:[]})
 const access=(codes:string[])=>({surface_mode:'BACKEND_AND_SCREEN' as const,effective_permissions:['surface.backend.access','station:read'],route_permissions:[{path:'/api/iot/admin/v1/stations',method:'GET',permission_code:'station:read',surface:'BACKEND'}],organization_permissions:[{organization_id:ids.org,surface_mode:'BACKEND_AND_SCREEN' as const,effective_permissions:['surface.backend.access',...codes],version:1,is_company_permission_owner:false}]})
 const show=(codes:string[],change:Partial<Station>={})=>render(<PermissionContext.Provider value={access(codes)}><AdminPondScope station={{...station,...change}} operation="gateway_create" account={owner}>{()=> <ScopeView/>}</AdminPondScope></PermissionContext.Provider>)
 const allowed=show(['station:read'])
 expect(await screen.findByRole('link',{name:'去建'})).toHaveAttribute('href','/?workspace=stations&company_id='+ids.org+'&base_id='+ids.base)
 allowed.unmount()
 for(const [codes,change] of [[[],{}],[['station:read'],{status:'INACTIVE'}],[['station:read'],{status:'MAINTENANCE'}]] as Array<[string[],Partial<Station>]>){
  const view=show(codes,change)
  await screen.findByText('这个基地还没有塘口或地块')
  expect(screen.queryByRole('link',{name:'去建'})).toBeNull()
  view.unmount()
 }
})
it('一口塘加地块时仍自动选中这口塘；只有地块时不自动选，要手选',async()=>{
 const field={...units[0],unit_id:'30000000-0000-4000-8000-000000000003',unit_type:'FIELD',code:null,name:'荔枝一区'}
 api.read.mockImplementation(path=>Promise.resolve(String(path).startsWith('/ponds?')?{...directory,items:[{...units[0],unit_type:'POND'},field]}:gatewayPacket()))
 const view=render(<AdminPondScope station={station} operation="gateways" account={owner}>{()=> <ScopeView/>}</AdminPondScope>)
 await waitFor(()=>expect(screen.getByLabelText('当前塘口或地块')).toHaveValue(ids.a))
 view.unmount();window.history.replaceState({},'','/')
 api.read.mockImplementation(path=>Promise.resolve(String(path).startsWith('/ponds?')?{...directory,items:[field]}:gatewayPacket()))
 render(<AdminPondScope station={station} operation="gateways" account={owner}>{()=> <ScopeView/>}</AdminPondScope>)
 await screen.findByRole('option',{name:'地块 · 荔枝一区'});await act(async()=>{})
 expect(screen.getByLabelText('当前塘口或地块')).toHaveValue('')
})

it('没权限、已停用的说法按塘口还是地块分开',()=>{
 const said=(reasonCode:string,type?:string)=>pondContextError(Object.assign(new Error('x'),{reasonCode}),type)
 expect(said('SCOPE_FORBIDDEN')).toBe('当前塘口或设备已无权访问，请重新选择')
 expect(said('SCOPE_FORBIDDEN','FIELD')).toBe('当前地块或设备已无权访问，请重新选择')
 expect(said('COLLECTION_TARGET_INACTIVE')).toMatch(/^该塘已停用/)
 expect(said('COLLECTION_TARGET_INACTIVE','FIELD')).toMatch(/^该地块已停用/)
})
