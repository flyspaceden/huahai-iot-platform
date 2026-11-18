import {act,fireEvent,render,screen,waitFor} from '@testing-library/react'
import {beforeEach,expect,it,vi} from 'vitest'
import PlatformTelemetry from './PlatformTelemetry'
import {pondCatalog,pondIds,pondSnapshot} from './screenPond.fixtures'
import {screenPondSeriesKey} from './screenPondData'
const api=vi.hoisted(()=>({request:vi.fn()}))
vi.mock('./api/http',()=>({request:api.request}))
vi.mock('./api',()=>({adminApi:{read:vi.fn()}}))
const frame=pondCatalog(),snapshot=pondSnapshot()
const props=()=>({slug:pondIds.base,revision:pondIds.revision,screenPond:{frame,unit_id:pondIds.a},observations:snapshot.observations,channels:snapshot.channels,metrics:snapshot.metrics,trendEnabled:true})
function directory(path:string,items=snapshot.channels){const q=new URLSearchParams(path.split('?')[1]);return {...frame,unit_id:pondIds.a,time_from:q.get('time_from'),time_to:q.get('time_to'),retrieved_at:new Date().toISOString(),items,complete:true,read_only:true,module_status:items.length?'OK':'NO_DATA'}}
function series(path:string){const q=new URLSearchParams(path.split('?')[1]);const end=Date.parse(q.get('time_to')!);return {...frame,unit_id:pondIds.a,requested_identity:{point_id:pondIds.point,gateway_id:pondIds.gateway,channel_id:pondIds.channel,metric_code:41206,output_unit:'mg/L',unregistered_source:false,physical_asset_id:pondIds.asset,asset_id:pondIds.asset},items:[{...snapshot.observations[0],observed_at:new Date(end-1000).toISOString(),value:7},{...snapshot.observations[0],observed_at:new Date(end).toISOString(),value:8}],aggregated:false,module_status:'OK',aggregation_method:'LAST_OBSERVATION_PER_BUCKET',sampling:'LAST_OBSERVATION_PER_BUCKET'}}
beforeEach(()=>{api.request.mockReset();api.request.mockImplementation(path=>Promise.resolve(String(path).includes('/history-channels?')?directory(String(path)):series(String(path))))})
it('同范围已确认来源后重复查询只发曲线，不重复读取来源目录',async()=>{
 render(<PlatformTelemetry {...props()}/>)
 await screen.findByRole('img',{name:'所选物理通道历史趋势'})
 await waitFor(()=>expect(screen.queryByText('正在读取历史来源…')).not.toBeInTheDocument())
 const before=api.request.mock.calls.filter(([path])=>String(path).includes('/history-channels?')).length
 fireEvent.click(screen.getByRole('button',{name:'查询历史'}))
 await screen.findByRole('img',{name:'所选物理通道历史趋势'})
 expect(api.request.mock.calls.filter(([path])=>String(path).includes('/history-channels?'))).toHaveLength(before)
 expect(api.request.mock.calls.filter(([path])=>String(path).includes('/series?'))).toHaveLength(2)
})
it.each([1,24,168])('切至%s小时明确未查询与读取状态，不把准备过程显示成无数据',async hours=>{
 render(<PlatformTelemetry {...props()}/>)
 await screen.findByRole('img',{name:'所选物理通道历史趋势'})
 let finish!:(value:unknown)=>void,path=''
 api.request.mockImplementation(url=>String(url).includes('/history-channels?')?new Promise(()=>{}):new Promise(resolve=>{finish=resolve;path=String(url)}))
 fireEvent.change(screen.getByLabelText('趋势时间范围'),{target:{value:String(hours)}})
 expect(screen.getByText('点击“查询历史”查看所选时段')).toBeVisible()
 expect(screen.queryByText('尚无可绘制历史观测')).not.toBeInTheDocument()
 fireEvent.click(screen.getByRole('button',{name:'查询历史'}))
 await waitFor(()=>expect(finish).toBeTypeOf('function'))
 expect(screen.getByText(hours===168?'正在读取最近1周数据…':'正在读取历史…')).toBeVisible()
 expect(screen.queryByText('尚无可绘制历史观测')).not.toBeInTheDocument()
 await act(async()=>finish(series(path)))
 expect(await screen.findByRole('img',{name:'所选物理通道历史趋势'})).toBeVisible()
 const q=new URLSearchParams(path.split('?')[1]);expect(Date.parse(q.get('time_to')!)-Date.parse(q.get('time_from')!)).toBe(hours*3600000)
})
it('历史探头切范围等待来源确认时，只显示准备中，不显示暂无观测',async()=>{
 const old={...snapshot.channels[0],physical_asset_id:null,asset_id:'old-only'}
 api.request.mockImplementation(url=>String(url).includes('/history-channels?')?Promise.resolve(directory(String(url),[old])):Promise.resolve(series(String(url))))
 render(<PlatformTelemetry {...props()} observations={[]} channels={[]}/>)
 await screen.findByRole('option',{name:/old-only/})
 fireEvent.change(screen.getByLabelText('本站通道'),{target:{value:screenPondSeriesKey(old)}})
 api.request.mockImplementation(()=>new Promise(()=>{}))
 fireEvent.change(screen.getByLabelText('趋势时间范围'),{target:{value:'24'}})
 expect(await screen.findByText('正在准备历史查询…')).toBeVisible()
 expect(screen.queryByText('尚无可绘制历史观测')).not.toBeInTheDocument()
 expect(screen.getByRole('button',{name:'查询历史'})).toBeDisabled()
})
it('快速切换时间范围取消旧来源请求，最后范围准备中不误显示空数据',async()=>{
 render(<PlatformTelemetry {...props()}/>)
 await screen.findByRole('img',{name:'所选物理通道历史趋势'})
 const signals:AbortSignal[]=[]
 api.request.mockImplementation((path,init)=>{if(String(path).includes('/history-channels?'))signals.push(init.signal);return new Promise(()=>{})})
 for(const hours of [1,24,168])fireEvent.change(screen.getByLabelText('趋势时间范围'),{target:{value:String(hours)}})
 await waitFor(()=>expect(signals).toHaveLength(3))
 expect(signals.slice(0,2).every(signal=>signal.aborted)).toBe(true)
 expect(signals[2].aborted).toBe(false)
 expect(screen.getByText('点击“查询历史”查看所选时段')).toBeVisible()
 expect(screen.queryByText('尚无可绘制历史观测')).not.toBeInTheDocument()
})
it('读取期间可直接切换时段并取消旧查询，迟到数据不覆盖新曲线',async()=>{
 let finishOld!:(value:unknown)=>void,oldPath=''
 api.request.mockImplementation(path=>String(path).includes('/history-channels?')?Promise.resolve(directory(String(path))):new Promise(resolve=>{finishOld=resolve;oldPath=String(path)}))
 render(<PlatformTelemetry {...props()}/>)
 await waitFor(()=>expect(finishOld).toBeTypeOf('function'))
 expect(screen.getByLabelText('趋势时间范围')).toBeEnabled()
 expect(screen.getByLabelText('本站通道')).toBeEnabled()
 fireEvent.change(screen.getByLabelText('趋势时间范围'),{target:{value:'1'}})
 expect(screen.getByRole('button',{name:'查询历史'})).toBeEnabled()
 expect(screen.getByText('点击“查询历史”查看所选时段')).toBeVisible()
 api.request.mockImplementation(path=>Promise.resolve(String(path).includes('/history-channels?')?directory(String(path)):series(String(path))))
 fireEvent.click(screen.getByRole('button',{name:'查询历史'}))
 await screen.findByRole('img',{name:'所选物理通道历史趋势'})
 const stale=series(oldPath);stale.items=stale.items.map(row=>({...row,value:999}))
 await act(async()=>finishOld(stale))
 expect(screen.queryByText('999.00 mg/L')).not.toBeInTheDocument()
 expect(screen.getByLabelText('趋势时间范围')).toHaveValue('1')
})
it('读取期间可清除通道选择，不留下旧曲线或一直读取的状态',async()=>{
 let finish!:(value:unknown)=>void,path=''
 api.request.mockImplementation(url=>String(url).includes('/history-channels?')?Promise.resolve(directory(String(url))):new Promise(resolve=>{finish=resolve;path=String(url)}))
 render(<PlatformTelemetry {...props()}/>)
 await waitFor(()=>expect(finish).toBeTypeOf('function'))
 fireEvent.change(screen.getByLabelText('本站通道'),{target:{value:''}})
 expect(screen.getByLabelText('本站通道')).toHaveValue('')
 expect(screen.getByRole('button',{name:'查询历史'})).toBeDisabled()
 expect(screen.queryByText('正在读取历史…')).not.toBeInTheDocument()
 await act(async()=>finish(series(path)))
 expect(screen.queryByRole('img',{name:'所选物理通道历史趋势'})).not.toBeInTheDocument()
})
