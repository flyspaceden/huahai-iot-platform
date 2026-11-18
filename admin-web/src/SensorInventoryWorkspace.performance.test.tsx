import {useMemo} from 'react'
import {act,fireEvent,render,screen,waitFor} from '@testing-library/react'
import {afterEach,beforeEach,expect,it,vi} from 'vitest'
import SensorInventoryWorkspace from './SensorInventoryWorkspace'
import {AdminPondContext,type AdminPondValue} from './AdminPondContext'
import type {AdminSnapshot,Gateway,Station} from './types'
const api=vi.hoisted(()=>({mode:'api',read:vi.fn(),mutate:vi.fn(),editor:vi.fn()}))
vi.mock('./api',()=>({adminApi:api}))
vi.mock('./baseSampleTime',async()=>({...await vi.importActual<typeof import('./baseSampleTime')>('./baseSampleTime'),useBaseBusinessTimezone:()=> 'Asia/Shanghai'}))
vi.mock('./SensorConfigurationWorkspace',async()=>({...await vi.importActual<typeof import('./SensorConfigurationWorkspace')>('./SensorConfigurationWorkspace'),CollectionEditor:(props:Record<string,unknown>)=>{api.editor(props);return <p>编辑器已打开</p>}}))
const station:Station={id:'s1',code:'S1',organizationId:'o1',name:'基地',organization:'公司',status:'ACTIVE',source:'DEVICE',freshness:'',gatewayCount:1,sensorCount:1}
const gateway:Gateway={id:'g1',code:'G1',name:'盒子',stationId:'s1',stationCode:'S1',serialNo:'',status:'正常',firmware:'',lastSeen:'',source:'DEVICE'}
const template={template_id:'probe',version:1,source_ref:'manual',blocks:[{block_id:'main',function:3,start:0,count:1}],outputs:[{channel_key:'oxygen',metric_code:41206,unit:'mg/L',block_id:'main',register_offset:0,data_type:'u16',byte_order:'AB',scale:.1,offset:0,reject_negative:false}]}
const model={organization_id:'o1',model_name:'本公司型号',template},second={...model,model_name:'本公司第二型号',template:{...template,template_id:'probe-two',version:2}},foreign={...model,organization_id:'o2',model_name:'另一公司型号',template:{...template,template_id:'foreign'}}
const device={asset_id:'probe-1',point_id:'p1',bus_id:'rs485-1',modbus_address:20,interval_seconds:30,enabled:true,template,channels:[{channel_id:'oxygen',channel_key:'oxygen',binding_revision:1,enabled:true}]}
const config={node_id:'node',buses:[{bus_id:'rs485-1',baudrate:9600,data_bits:8,parity:'N',stop_bits:1}],devices:[device]}
const snapshot={payload:JSON.stringify(config),desired_revision:1,reported_revision:1,sync_status:'APPLIED',node_id:'node',binding_current:true}
const rows={channels:[]}
function reply(path:string){return path.startsWith('/sensor-model-templates')?{published:[model,second,foreign]}:path.startsWith('/measurement-points')?[{point_id:'p1',name:new URLSearchParams(path.split('?')[1]).get('unit_id')==='u2'?'二塘测点':'一塘测点'}]:path.split('?')[0].endsWith('/configuration')?snapshot:path.includes('/channel-telemetry')||path.includes('/channel-calibrations')?[]:rows}
function Driver({unit='u1',current=true,gateways=[gateway],loading=false,error='',unitStation='s1',unitCompany='o1'}:{unit?:string|null;current?:boolean;gateways?:Gateway[];loading?:boolean;error?:string;unitStation?:string;unitCompany?:string}){
 const scope=useMemo(()=>({unit,current,unitStation,unitCompany}),[unit,current,unitStation,unitCompany])
 const value:AdminPondValue={unit:unit?{unit_id:unit,station_id:unitStation,organization_id:unitCompany,code:'1',name:'塘',status:'ACTIVE'}:null,station,gateways,gatewaysLoading:loading,gatewaysError:error,canWrite:true,scope,scopeKey:JSON.stringify(scope),isCurrent:()=>current,refresh:()=>{}}
 const data={gateways,protocolMetrics:[{code:'41206',name:'溶氧',unit:'mg/L'}],sensors:[]} as unknown as AdminSnapshot
 return <AdminPondContext.Provider value={value}><SensorInventoryWorkspace station={station} data={data} roles={['PLATFORM_SUPER_ADMIN']} onRefresh={vi.fn()}/></AdminPondContext.Provider>
}
beforeEach(()=>{api.read.mockReset().mockImplementation((path:string)=>Promise.resolve(reply(path)));api.mutate.mockReset();api.editor.mockClear()})
afterEach(()=>{vi.useRealTimers();vi.restoreAllMocks()})
it.each([{unit:null},{current:false},{unitStation:'other'},{unitCompany:'other'}])('没有当前可读塘上下文%s时不发任何档案或型号请求',async value=>{
 render(<Driver {...value}/>);await act(async()=>{})
 expect(screen.getByText('请先选择塘口')).toBeVisible();expect(api.read).not.toHaveBeenCalled()
})
it('合法空塘没有盒子时不读无用目录，也不显示读取失败或持续加载',async()=>{
 vi.useFakeTimers();const view=render(<Driver gateways={[]}/>);
 await act(async()=>{vi.advanceTimersByTime(90000)})
 expect(api.read).not.toHaveBeenCalled();expect(screen.getByText('0 只当前探头')).toBeVisible();expect(screen.queryByRole('alert')).not.toBeInTheDocument();expect(screen.queryByText('正在读取…')).not.toBeInTheDocument();view.unmount()
})
it('盒子目录未到时不提前读catalog，到达后同公司summary只读一次',async()=>{
 const view=render(<Driver gateways={[]} loading/>);expect(api.read).not.toHaveBeenCalled()
 expect(screen.getByText('正在读取…')).toBeVisible()
 view.rerender(<Driver gateways={[gateway]}/>)
 await screen.findByText('1 只当前探头')
 expect(api.read.mock.calls.filter(([path])=>String(path).startsWith('/sensor-model-templates'))).toEqual([['/sensor-model-templates?organization_id=o1&summary=true',expect.any(AbortSignal)]])
 expect(api.read).toHaveBeenCalledTimes(6)
})
it('已取得盒子后父目录刷新loading切换不重启相同scope的6项读取',async()=>{
 const view=render(<Driver/>);await screen.findByText('1 只当前探头');expect(api.read).toHaveBeenCalledTimes(6)
 view.rerender(<Driver loading/>);view.rerender(<Driver/>);await act(async()=>{})
 expect(api.read).toHaveBeenCalledTimes(6)
})
it('离开页面取消型号、测点及四种配置读取的同一条signal',async()=>{
 api.read.mockImplementation(()=>new Promise(()=>{}))
 const view=render(<Driver/>);await waitFor(()=>expect(api.read).toHaveBeenCalledTimes(3))
 const signals=api.read.mock.calls.map(([,signal])=>signal as AbortSignal)
 expect(signals.every(signal=>signal instanceof AbortSignal)).toBe(true);expect(new Set(signals).size).toBe(1)
 view.unmount();expect(signals.every(signal=>signal.aborted)).toBe(true)
})
it.each(['resolve','reject'])('切塘取消旧请求，旧%s不覆盖新塘也不产生迟到错误',async outcome=>{
 let finish!:(value:unknown)=>void,fail!:(error:Error)=>void
 api.read.mockImplementation((path:string)=>path.startsWith('/gateways/g1/configuration')&&path.includes('unit_id=u1')?new Promise((resolve,reject)=>{finish=resolve;fail=reject}):Promise.resolve(reply(path)))
 const view=render(<Driver/>);await waitFor(()=>expect(finish).toBeTypeOf('function'))
 const old=api.read.mock.calls.map(([,signal])=>signal as AbortSignal)
 view.rerender(<Driver unit="u2"/>);await screen.findByText('二塘测点')
 expect(old.every(signal=>signal.aborted)).toBe(true)
 await act(async()=>{if(outcome==='resolve')finish(snapshot);else fail(new Error('late old failure'))})
 expect(screen.getByText('二塘测点')).toBeVisible();expect(screen.queryByText('一塘测点')).not.toBeInTheDocument();expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})
it('主动刷新取消前一代signal，重新读同公司当前塘并保持读取可用',async()=>{
 render(<Driver/>);await screen.findByText('1 只当前探头')
 const old=api.read.mock.calls.map(([,signal])=>signal as AbortSignal)
 fireEvent.click(screen.getByRole('button',{name:'刷新传感器'}));await waitFor(()=>expect(api.read).toHaveBeenCalledTimes(12));await screen.findByText('1 只当前探头')
 expect(old.every(signal=>signal.aborted)).toBe(true)
 expect(api.read.mock.calls.slice(6).every(([,signal])=>!(signal as AbortSignal).aborted)).toBe(true)
})
it('隐藏页面不轮询，返回立即读取且未完成的批次不并发重读',async()=>{
 vi.useFakeTimers();const visibility=vi.spyOn(document,'visibilityState','get').mockReturnValue('hidden')
 let finish!:(value:unknown)=>void
 api.read.mockImplementation((path:string)=>path.startsWith('/gateways/g1/configuration')?new Promise(resolve=>{finish=resolve}):Promise.resolve(reply(path)))
 const view=render(<Driver/>)
 try{
  await act(async()=>{vi.advanceTimersByTime(60000)});expect(api.read).not.toHaveBeenCalled()
  visibility.mockReturnValue('visible');fireEvent(document,new Event('visibilitychange'))
  await act(async()=>{});expect(api.read).toHaveBeenCalledTimes(3)
  await act(async()=>{vi.advanceTimersByTime(90000)});expect(api.read).toHaveBeenCalledTimes(3)
  await act(async()=>finish(snapshot));expect(screen.getByText('1 只当前探头')).toBeVisible()
  visibility.mockReturnValue('hidden');await act(async()=>{vi.advanceTimersByTime(30000)});expect(api.read).toHaveBeenCalledTimes(6)
  visibility.mockReturnValue('visible');fireEvent(document,new Event('visibilitychange'));await act(async()=>{})
  expect(api.read).toHaveBeenCalledTimes(9)
  await act(async()=>finish(snapshot));expect(api.read).toHaveBeenCalledTimes(12)
 }finally{view.unmount();vi.useRealTimers()}
})
it('公司summary保留编辑所需完整模板，只提供同公司的型号',async()=>{
 render(<Driver/>);fireEvent.click(await screen.findByRole('button',{name:'编辑采集配置'}))
 expect(await screen.findByText('编辑器已打开')).toBeVisible()
 const edit=api.editor.mock.calls.at(-1)![0]
 expect(edit.models).toEqual([model,second]);expect(edit.models[0].template.blocks).toEqual(template.blocks);expect(edit.models[0].template.outputs).toEqual(template.outputs);expect(edit.models[0].template.source_ref).toBe('manual')
 expect(edit.edit.configuration).toEqual(config);expect(edit.edit.revision).toBe(1);expect(api.mutate).not.toHaveBeenCalled()
})

it('当前传感器清单明确读取实时值，不走默认最近历史扫描',async()=>{
 render(<Driver/>);await waitFor(()=>expect(api.read.mock.calls.some(([path])=>String(path).includes('/channel-telemetry?'))).toBe(true))
 const path=String(api.read.mock.calls.find(([path])=>String(path).includes('/channel-telemetry?'))![0])
 expect(new URLSearchParams(path.split('?')[1]).get('latest_only')).toBe('true')
 expect(api.read.mock.calls.filter(([path])=>String(path).includes('/channel-telemetry?'))).toHaveLength(1)
})

it('当前配置先显示，慢读数与运行回报不阻塞探头列表或编辑',async()=>{
 const pending:Array<{path:string;resolve:(value:unknown)=>void;reject:(error:Error)=>void}>=[]
 api.read.mockImplementation((path:string)=>/channel-telemetry|runtime-status|channel-calibrations/.test(path)?new Promise((resolve,reject)=>pending.push({path,resolve,reject})):Promise.resolve(reply(path)))
 render(<Driver/>);await screen.findByText('1 只当前探头')
 expect(screen.getByText('一塘测点')).toBeVisible()
 await waitFor(()=>expect(screen.getByRole('button',{name:'编辑采集配置'})).toBeEnabled())
 expect(screen.getByText('溶氧：正在读取当前读数…')).toBeVisible()
 expect(screen.queryByText('溶氧：尚无当前绑定读数')).not.toBeInTheDocument()
 expect(pending).toHaveLength(3)
 await act(async()=>pending.forEach(item=>item.path.includes('runtime-status')?item.reject(new Error('read failed')):item.resolve([])))
 expect(screen.getByText('1 只当前探头')).toBeVisible()
 expect(screen.getByRole('alert')).toHaveTextContent('部分读数、运行或校准状态暂未读取')
 expect(screen.getByText('溶氧：当前读数待核对')).toBeVisible()
 expect(api.mutate).not.toHaveBeenCalled()
})
it('型号或测点未完成时保留真实配置，编辑等待目录且失败明确显示',async()=>{
 let reject!:(error:Error)=>void
 api.read.mockImplementation((path:string)=>path.startsWith('/sensor-model-templates')?new Promise((_,fail)=>{reject=fail}):Promise.resolve(reply(path)))
 render(<Driver/>);await screen.findByText('1 只当前探头')
 expect(screen.getByRole('button',{name:'编辑采集配置'})).toBeDisabled()
 expect(screen.getByText(/型号资料读取中/)).toBeVisible()
 await act(async()=>reject(new Error('catalog failed')))
 expect(screen.getByText('1 只当前探头')).toBeVisible()
 expect(screen.getByRole('button',{name:'编辑采集配置'})).toBeDisabled()
 expect(screen.getByRole('alert')).toHaveTextContent('测点或型号资料暂时无法读取')
})
