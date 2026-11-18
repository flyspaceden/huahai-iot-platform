import {useMemo} from 'react'
import {act,fireEvent,render,screen,waitFor} from '@testing-library/react'
import {afterEach,beforeEach,expect,it,vi} from 'vitest'
import SensorConfigurationWorkspace from './SensorConfigurationWorkspace'
import {AdminPondContext,type AdminPondValue} from './AdminPondContext'
import type {Gateway,Station} from './types'
const api=vi.hoisted(()=>({mode:'api',read:vi.fn(),mutate:vi.fn()}))
vi.mock('./api',()=>({adminApi:api}))
const station:Station={id:'s1',code:'S1',organizationId:'o1',name:'基地',organization:'公司',status:'ACTIVE',source:'DEVICE',freshness:'',gatewayCount:1,sensorCount:1}
const gateway:Gateway={id:'g1',code:'G1',name:'盒子',stationId:'s1',stationCode:'S1',serialNo:'',status:'正常',firmware:'',lastSeen:'',source:'DEVICE'}
const template={template_id:'probe',version:1,source_ref:'manual',blocks:[{block_id:'main',function:3,start:0,count:1}],outputs:[{channel_key:'oxygen',metric_code:41206,unit:'mg/L',block_id:'main',register_offset:0,data_type:'u16',byte_order:'AB',scale:.1,offset:0,reject_negative:false}]}
const model={organization_id:'o1',model_name:'本公司型号',template},foreign={...model,organization_id:'o2',model_name:'别家公司型号',template:{...template,template_id:'foreign'}}
const device={asset_id:'probe-1',point_id:'p1',bus_id:'rs485-1',modbus_address:20,interval_seconds:30,enabled:true,template,channels:[{channel_id:'oxygen',channel_key:'oxygen',binding_revision:1,enabled:true}]}
const config={node_id:'node',buses:[{bus_id:'rs485-1',baudrate:9600,data_bits:8,parity:'N',stop_bits:1}],devices:[device]}
const snapshot={payload:JSON.stringify(config),desired_revision:1,reported_revision:1,sync_status:'APPLIED',node_id:'node',binding_current:true}
function reply(path:string){return path.startsWith('/sensor-model-templates')?{published:[model,foreign]}:path.startsWith('/measurement-points')?[{point_id:'p1',name:'一塘测点'}]:path.split('?')[0].endsWith('/configuration')?snapshot:path.includes('/channel-telemetry')?[]:{channels:[]}}
function Driver({unit='u1',current=true,unitStation='s1',unitCompany='o1',gateways=[gateway]}:{unit?:string|null;current?:boolean;unitStation?:string;unitCompany?:string;gateways?:Gateway[]}){
 const scope=useMemo(()=>({unit,current,unitStation,unitCompany}),[unit,current,unitStation,unitCompany])
 const value:AdminPondValue={unit:unit?{unit_id:unit,station_id:unitStation,organization_id:unitCompany,code:'1',name:'塘',status:'ACTIVE'}:null,station,gateways,gatewaysLoading:false,gatewaysError:'',canWrite:true,scope,scopeKey:JSON.stringify(scope),isCurrent:()=>current,refresh:()=>{}}
 if(value.unit)Object.assign(value.unit,{business_timezone:'Asia/Shanghai'})
 return <AdminPondContext.Provider value={value}><SensorConfigurationWorkspace station={station} gateways={gateways} roles={['PLATFORM_SUPER_ADMIN']}/></AdminPondContext.Provider>
}
const choose=()=>fireEvent.change(screen.getByLabelText('采集盒子'),{target:{value:'g1'}})
beforeEach(()=>{api.read.mockReset().mockImplementation((path:string)=>Promise.resolve(reply(path)));api.mutate.mockReset()})
afterEach(()=>{vi.useRealTimers();vi.restoreAllMocks()})
it.each([{unit:null},{current:false},{unitStation:'other'},{unitCompany:'other'}])('上下文未就绪%s时不读取型号、测点或配置',async value=>{
 render(<Driver {...value}/>);await act(async()=>{})
 expect(screen.getByText('请先选择塘口')).toBeVisible();expect(api.read).not.toHaveBeenCalled()
})
it('先选盒子再读同公司summary，完整模板仍可编辑；旧权限元数据缺省行为保持',async()=>{
 const view=render(<Driver/>);await act(async()=>{});expect(api.read).not.toHaveBeenCalled()
 choose();await waitFor(()=>expect(api.read).toHaveBeenCalledTimes(5))
 const modelCall=api.read.mock.calls.find(([path])=>String(path).startsWith('/sensor-model-templates'))!
 expect(modelCall[0]).toBe('/sensor-model-templates?organization_id=o1&summary=true')
 const signal=modelCall[1] as AbortSignal
 expect(signal).toBeInstanceOf(AbortSignal)
 expect(api.read.mock.calls.every(([,requestSignal])=>requestSignal===signal)).toBe(true)
 expect(api.read.mock.calls.filter(([path])=>!String(path).startsWith('/sensor-model')).every(([path])=>String(path).includes('unit_id=u1'))).toBe(true)
 fireEvent.click(await screen.findByRole('button',{name:'编辑此探头'}))
 expect(await screen.findByLabelText('已发布型号')).toHaveTextContent('本公司型号')
 expect(screen.getByLabelText('已发布型号')).not.toHaveTextContent('别家公司型号')
 expect(api.mutate).not.toHaveBeenCalled()
 view.unmount();expect(signal.aborted).toBe(true)
})
it('慢读取跨多个轮询周期时不叠加，离开页面取消所有同批读取',async()=>{
 vi.useFakeTimers();api.read.mockImplementation(()=>new Promise(()=>{}))
 const view=render(<Driver/>);choose();await act(async()=>{})
 expect(api.read).toHaveBeenCalledTimes(3)
 const signals=api.read.mock.calls.map(([,signal])=>signal as AbortSignal)
 await act(async()=>{await vi.advanceTimersByTimeAsync(90000)})
 expect(api.read).toHaveBeenCalledTimes(3)
 view.unmount();expect(signals.every(signal=>signal.aborted)).toBe(true)
})
it('隐藏页面不读取；恢复可见后读取一次，隐藏期间不轮询',async()=>{
 vi.useFakeTimers();let visible=false
 vi.spyOn(document,'visibilityState','get').mockImplementation(()=>visible?'visible':'hidden')
 const view=render(<Driver/>);choose();await act(async()=>{})
 expect(api.read).not.toHaveBeenCalled()
 visible=true;await act(async()=>{document.dispatchEvent(new Event('visibilitychange'))})
 expect(api.read).toHaveBeenCalledTimes(5)
 visible=false;await act(async()=>{await vi.advanceTimersByTimeAsync(90000)})
 expect(api.read).toHaveBeenCalledTimes(5);view.unmount()
})
it('换塘立即取消旧读取，旧响应不再追加样本读取或恢复旧页面',async()=>{
 const pending:Array<{resolve:(value:unknown)=>void;path:string;signal:AbortSignal}>=[]
 api.read.mockImplementation((path:string,signal:AbortSignal)=>new Promise(resolve=>pending.push({resolve,path,signal})))
 const view=render(<Driver/>);choose();await act(async()=>{})
 expect(pending).toHaveLength(3)
 view.rerender(<Driver unit="u2"/>);expect(pending.every(request=>request.signal.aborted)).toBe(true)
 await act(async()=>{pending.forEach(request=>request.resolve(reply(request.path)))})
 expect(api.read).toHaveBeenCalledTimes(3)
 expect(screen.queryByText('后台目标版本')).not.toBeInTheDocument()
 expect(screen.getByLabelText('采集盒子')).toHaveValue('')
 view.unmount()
})

it('当前采集配置明确请求实时值，历史与校准接口不改',async()=>{
 render(<Driver/>);choose();await waitFor(()=>expect(api.read.mock.calls.some(([path])=>String(path).includes('/channel-telemetry?'))).toBe(true))
 const path=String(api.read.mock.calls.find(([path])=>String(path).includes('/channel-telemetry?'))![0])
 expect(new URLSearchParams(path.split('?')[1]).get('latest_only')).toBe('true')
 expect(new URLSearchParams(path.split('?')[1]).get('since_ms')).toBeNull()
})

it('配置先显示，型号与读数并行；目录就绪才允许编辑，失败保留配置并明确提示',async()=>{
 const pending:Array<{path:string;resolve:(value:unknown)=>void;reject:(error:Error)=>void}>=[]
 api.read.mockImplementation((path:string)=>path.includes('/configuration?')?Promise.resolve(snapshot):new Promise((resolve,reject)=>pending.push({path,resolve,reject})))
 render(<Driver/>);choose()
 await screen.findByText('后台目标版本')
 expect(screen.getByText('rs485-1 / 20')).toBeVisible()
 expect(screen.getByRole('button',{name:'编辑此探头'})).toBeDisabled()
 expect(screen.getByText('指标 41206：正在读取当前读数…')).toBeVisible()
 expect(pending).toHaveLength(4)
 await act(async()=>pending.filter(item=>/sensor-model|measurement-points/.test(item.path)).forEach(item=>item.resolve(reply(item.path))))
 expect(screen.getByRole('button',{name:'编辑此探头'})).toBeEnabled()
 expect(screen.getByText('指标 41206：正在读取当前读数…')).toBeVisible()
 await act(async()=>pending.filter(item=>/channel-telemetry|runtime-status/.test(item.path)).forEach(item=>item.reject(new Error('read failed'))))
 expect(screen.getByText('后台目标版本')).toBeVisible()
 expect(screen.getByText('读数或运行回报暂未读取，仍可核对采集配置。')).toBeVisible()
 expect(screen.getByText('指标 41206：读数待核对')).toBeVisible()
 expect(api.mutate).not.toHaveBeenCalled()
})
