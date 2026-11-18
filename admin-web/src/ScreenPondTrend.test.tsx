import { act,fireEvent,render,screen,waitFor } from '@testing-library/react'
import { beforeEach,expect,it,vi } from 'vitest'
import { screenPondSeriesKey } from './screenPondData'
import PlatformTelemetry from './PlatformTelemetry'
import { pondCatalog,pondIds,pondSnapshot } from './screenPond.fixtures'
const api=vi.hoisted(()=>({request:vi.fn()}));vi.mock('./api/http',()=>({request:api.request}));vi.mock('./api',()=>({adminApi:{read:vi.fn()}}))
const frame=pondCatalog(),s=pondSnapshot(),identity={point_id:pondIds.point,gateway_id:pondIds.gateway,channel_id:pondIds.channel,metric_code:41206,output_unit:'mg/L',unregistered_source:false}
const result=(unit=pondIds.a,value=7)=>({...frame,unit_id:unit,requested_identity:{...identity,physical_asset_id:pondIds.asset,asset_id:pondIds.asset},items:[{...s.observations[0],unit_id:unit,value,observed_at:new Date(Date.now()-1000).toISOString()},{...s.observations[0],unit_id:unit,value:value+1,observed_at:new Date().toISOString()}],aggregated:false,module_status:'OK',aggregation_method:'LAST_OBSERVATION_PER_BUCKET',sampling:'LAST_OBSERVATION_PER_BUCKET'})
const directory=(path:string,items:Array<typeof s.channels[number]&{physical_asset_id?:string|null}>=s.channels,unit=pondIds.a)=>{const q=new URLSearchParams(path.split('?')[1]);return {...frame,unit_id:unit,retrieved_at:new Date().toISOString(),time_from:q.get('time_from'),time_to:q.get('time_to'),items,complete:true,read_only:true,module_status:items.length?'OK':'NO_DATA'}}
const props=(unit=pondIds.a)=>({slug:pondIds.base,revision:pondIds.revision,screenPond:{frame,unit_id:unit},observations:s.observations,channels:s.channels,metrics:s.metrics,trendEnabled:true})
beforeEach(()=>{api.request.mockReset();api.request.mockImplementation(path=>Promise.resolve(String(path).includes('/history-channels?')?directory(String(path)):result()))})
it('当前读数存在时仍可选择旧实物历史，历史值不替换当前卡片',async()=>{
  const old={...s.channels[0],physical_asset_id:null}
  api.request.mockImplementation(path=>{
    const historical=new URLSearchParams(String(path).split('?')[1]).get('unregistered_source')==='true'
    return Promise.resolve(historical?{...result(),requested_identity:{...identity,unregistered_source:true,physical_asset_id:null,asset_id:pondIds.asset},items:result().items.map(row=>({...row,physical_asset_id:null,value:4.2}))}:result())
  })
  const view=render(<PlatformTelemetry {...props()} historyChannels={[old,s.channels[0]]}/>)
  await screen.findByRole('img',{name:'所选物理通道历史趋势'})
  expect(view.container.querySelector('.trend-compact')).toBeNull()
  expect(screen.getByRole('option',{name:/未登记实物/})).toHaveValue(screenPondSeriesKey({...old}))
  const currentCard=view.container.querySelector('.telemetry-compactcard')!
  const currentValue=currentCard.textContent
  fireEvent.change(screen.getByLabelText('本站通道'),{target:{value:screenPondSeriesKey({...old})}})
  fireEvent.click(screen.getByRole('button',{name:'查询历史'}))
  await screen.findAllByText('4.20 mg/L')
  expect(currentCard.textContent).toBe(currentValue)
  expect(new URLSearchParams(String(api.request.mock.calls.at(-1)![0]).split('?')[1]).get('unregistered_source')).toBe('true')
})
it('塘趋势携带塘和显式四重身份，末次实测不标均值/总采样数',async()=>{render(<PlatformTelemetry {...props()}/>);await waitFor(()=>expect(api.request).toHaveBeenCalled());const path=String(api.request.mock.calls.find(([path])=>String(path).includes('/series?'))![0]),query=new URLSearchParams(path.split('?')[1]);expect(path).toContain('/screens/'+pondIds.base+'/ponds/'+pondIds.a+'/series?');for(const[key,value]of Object.entries(identity))expect(query.get(key)).toBe(String(value));expect(query.get('buckets')).toBe('48');expect(await screen.findByText('每时间桶保留末次实测，曲线缺口不补值。')).toBeVisible();expect(screen.queryByText(/取均值|总采样/)).not.toBeInTheDocument();expect(screen.getByRole('img',{name:'所选物理通道历史趋势'})).toBeVisible()})
it('同一通道移塘后立即清A趋势；A迟到结果不能覆盖B',async()=>{let finish!:(value:unknown)=>void;api.request.mockImplementation(path=>String(path).includes('/history-channels?')?Promise.resolve(directory(String(path),s.channels,String(path).includes('/'+pondIds.a+'/')?pondIds.a:pondIds.b)):String(path).includes('/'+pondIds.a+'/series?')?new Promise(resolve=>{finish=resolve}):Promise.resolve(result(pondIds.b,15)));const view=render(<PlatformTelemetry {...props()}/>);await waitFor(()=>expect(finish).toBeTypeOf('function'));view.rerender(<PlatformTelemetry {...props(pondIds.b)}/>);await screen.findByRole('img',{name:'所选物理通道历史趋势'});await act(async()=>finish(result(pondIds.a,999)));expect(screen.queryByText('999.00 mg/L')).not.toBeInTheDocument();expect(screen.getAllByText('16.00 mg/L').length).toBeGreaterThan(0);expect(api.request.mock.calls.some(([path])=>String(path).includes('/'+pondIds.b+'/series?'))).toBe(true)})
it('scope错配清曲线并显示中文，不沿用旧结果或泄露内部reason',async()=>{const view=render(<PlatformTelemetry {...props()}/>);await screen.findByRole('img',{name:'所选物理通道历史趋势'});api.request.mockImplementation(path=>Promise.resolve(String(path).includes('/history-channels?')?directory(String(path)):{...result(),scope_fingerprint:'b'.repeat(64)}));fireEvent.click(screen.getByRole('button',{name:'查询历史'}));await waitFor(()=>expect(screen.queryByRole('img',{name:'所选物理通道历史趋势'})).not.toBeInTheDocument());expect(screen.getByRole('alert')).toHaveTextContent('权限或配置已变化');expect(view.container).not.toHaveTextContent('SCREEN_POND_SCOPE_CHANGED')})
it('移出本塘的历史探头仍可选；同点同通道多实物按来源分开，不变成当前值',async()=>{const one={...s.channels[0]},two={...one,asset_id:'90000000-0000-4000-8000-000000000002',physical_asset_id:'90000000-0000-4000-8000-000000000002'};api.request.mockImplementation(path=>{const physical=new URLSearchParams(String(path).split('?')[1]).get('physical_asset_id');return Promise.resolve({...result(),requested_identity:{...identity,physical_asset_id:physical,asset_id:physical},items:result().items.map(row=>({...row,physical_asset_id:physical,asset_id:physical}))})});render(<PlatformTelemetry {...props()} observations={[]} channels={[]} historyChannels={[one,two]}/>);expect(document.querySelectorAll('.telemetry-compactcard')).toHaveLength(0);const select=screen.getByLabelText('本站通道');expect(select.querySelectorAll('option')).toHaveLength(3);fireEvent.change(select,{target:{value:screenPondSeriesKey({...two})}});fireEvent.click(screen.getByRole('button',{name:'查询历史'}));await screen.findByRole('img',{name:'所选物理通道历史趋势'});expect(String(api.request.mock.calls[0][0])).toContain('physical_asset_id='+two.physical_asset_id);expect(select).toHaveTextContent('探头 90000000…0002');expect(document.querySelectorAll('.telemetry-compactcard')).toHaveLength(0)})
it('legacy资产来源显式提交asset_id，不猜UUID或选择同通道首个探头',async()=>{const legacy={...s.channels[0],physical_asset_id:null,asset_id:'legacy-oxygen'};api.request.mockResolvedValue({...result(),requested_identity:{...identity,unregistered_source:true,physical_asset_id:null,asset_id:'legacy-oxygen'},items:result().items.map(row=>({...row,physical_asset_id:null,asset_id:'legacy-oxygen'}))});render(<PlatformTelemetry {...props()} observations={[]} channels={[]} historyChannels={[legacy]}/>);fireEvent.change(screen.getByLabelText('本站通道'),{target:{value:screenPondSeriesKey({...legacy})}});fireEvent.click(screen.getByRole('button',{name:'查询历史'}));await screen.findByRole('img',{name:'所选物理通道历史趋势'});const path=String(api.request.mock.calls[0][0]);expect(path).toContain('asset_id=legacy-oxygen');expect(path).not.toContain('physical_asset_id=');expect(new URLSearchParams(path.split('?')[1]).get('unregistered_source')).toBe('true')})
it.each([['FORBIDDEN','无权查看本塘历史趋势'],['DISABLED','本塘历史趋势栏目未启用'],['NOT_PUBLISHED','该历史通道尚未加入大屏配置']])('series模块%s空态有具体原因且没有曲线',async(module_status,label)=>{api.request.mockImplementation(path=>Promise.resolve(String(path).includes('/history-channels?')?directory(String(path)):{...result(),items:[],module_status}));render(<PlatformTelemetry {...props()}/>);expect(await screen.findByText(label)).toBeVisible();expect(screen.queryByRole('img',{name:'所选物理通道历史趋势'})).not.toBeInTheDocument()})
it('同指标不同原单位列为独立历史来源，原样传单位且拒错单位回包',async()=>{const first={...s.channels[0],unit:'mg/L'},second={...s.channels[0],unit:'µg/L'};api.request.mockImplementation(path=>{const q=new URLSearchParams(String(path).split('?')[1]),unit=q.get('output_unit');return Promise.resolve({...result(),requested_identity:{...identity,physical_asset_id:pondIds.asset,asset_id:pondIds.asset,output_unit:unit},items:result().items.map(row=>({...row,unit}))})});render(<PlatformTelemetry {...props()} observations={[]} channels={[]} historyChannels={[first,second]}/>);const select=screen.getByLabelText('本站通道');expect(select.querySelectorAll('option')).toHaveLength(3);expect(select).toHaveTextContent('µg/L');fireEvent.change(select,{target:{value:screenPondSeriesKey({...second})}});fireEvent.click(screen.getByRole('button',{name:'查询历史'}));await screen.findByRole('img',{name:'所选物理通道历史趋势'});expect(new URLSearchParams(String(api.request.mock.calls[0][0]).split('?')[1]).get('output_unit')).toBe('µg/L');api.request.mockResolvedValue(result());fireEvent.click(screen.getByRole('button',{name:'查询历史'}));await waitFor(()=>expect(screen.queryByRole('img',{name:'所选物理通道历史趋势'})).not.toBeInTheDocument());expect(screen.getByRole('alert')).toHaveTextContent('数据核验未通过')})
it('同资产同通道的历史null与已登记实物分别选，明确发送true或false不把null当通配符',async()=>{const old={...s.channels[0],physical_asset_id:null},known={...s.channels[0],physical_asset_id:pondIds.asset};api.request.mockImplementation(path=>{const q=new URLSearchParams(String(path).split('?')[1]),legacy=q.get('unregistered_source')==='true',physical=legacy?null:q.get('physical_asset_id');return Promise.resolve({...result(),requested_identity:{...identity,unregistered_source:legacy,physical_asset_id:physical,asset_id:pondIds.asset},items:result().items.map(row=>({...row,physical_asset_id:physical}))})});render(<PlatformTelemetry {...props()} observations={[]} channels={[]} historyChannels={[old,known]}/>);const select=screen.getByLabelText('本站通道');expect(select.querySelectorAll('option')).toHaveLength(3);for(const item of[old,known]){fireEvent.change(select,{target:{value:screenPondSeriesKey({...item})}});fireEvent.click(screen.getByRole('button',{name:'查询历史'}));await screen.findByRole('img',{name:'所选物理通道历史趋势'});const q=new URLSearchParams(String(api.request.mock.calls.at(-1)![0]).split('?')[1]);expect(q.get('unregistered_source')).toBe(item.physical_asset_id===null?'true':'false');expect(q.get('physical_asset_id')).toBe(item.physical_asset_id);expect(q.get('asset_id')).toBe(pondIds.asset)}})

it('历史目录慢或失败不阻塞实时卡片和当前通道曲线，可在来源区重试',async()=>{
  let rejectDirectory!:(reason:Error)=>void
  api.request.mockImplementation(path=>String(path).includes('/history-channels?')?new Promise((_,reject)=>{rejectDirectory=reject}):Promise.resolve(result()))
  const view=render(<PlatformTelemetry {...props()}/>)
  await screen.findByRole('img',{name:'所选物理通道历史趋势'})
  const card=view.container.querySelector('.telemetry-compactcard')!,reading=card.textContent
  expect(screen.getByText('正在读取历史来源…')).toBeVisible()
  await act(async()=>rejectDirectory(new Error('ADMIN_NETWORK_UNAVAILABLE')))
  expect(await screen.findByRole('button',{name:'重试历史来源'})).toBeVisible()
  expect(card.textContent).toBe(reading)
  expect(screen.getByRole('img',{name:'所选物理通道历史趋势'})).toBeVisible()
  const old={...s.channels[0],physical_asset_id:null,asset_id:'old-source'}
  api.request.mockImplementation(path=>Promise.resolve(String(path).includes('/history-channels?')?directory(String(path),[...s.channels,old]):result()))
  fireEvent.click(screen.getByRole('button',{name:'重试历史来源'}))
  expect(await screen.findByRole('option',{name:/old-source/})).toBeVisible()
  expect(screen.queryByRole('button',{name:'重试历史来源'})).not.toBeInTheDocument()
  expect(card.textContent).toBe(reading)
})
it('独立历史目录完整保留移出来源；切塘后迟到目录不串入新塘',async()=>{
  let finishA!:(value:unknown)=>void,aPath=''
  const old={...s.channels[0],physical_asset_id:null,asset_id:'only-A-history'}
  api.request.mockImplementation(path=>{
    const text=String(path)
    if(text.includes('/history-channels?')){
      if(text.includes('/'+pondIds.a+'/')){aPath=text;return new Promise(resolve=>{finishA=resolve})}
      return Promise.resolve(directory(text,[{...s.channels[0],physical_asset_id:null,asset_id:'only-B-history'}],pondIds.b))
    }
    return Promise.resolve(result(text.includes('/'+pondIds.a+'/')?pondIds.a:pondIds.b))
  })
  const view=render(<PlatformTelemetry {...props()}/>)
  await waitFor(()=>expect(finishA).toBeTypeOf('function'))
  view.rerender(<PlatformTelemetry {...props(pondIds.b)}/>)
  expect(await screen.findByRole('option',{name:/only-B-history/})).toBeVisible()
  await act(async()=>finishA(directory(aPath,[old])))
  expect(screen.queryByRole('option',{name:/only-A-history/})).not.toBeInTheDocument()
})
it.each(['account','revision','membership'])('历史目录在%s变化后丢弃旧结果',async(kind)=>{
  let finish!:(value:unknown)=>void,oldPath=''
  api.request.mockImplementation(path=>{
    if(String(path).includes('/history-channels?')){oldPath=String(path);return new Promise(resolve=>{finish=resolve})}
    return Promise.resolve(result())
  })
  const view=render(<PlatformTelemetry {...props()}/>)
  await waitFor(()=>expect(finish).toBeTypeOf('function'))
  const previous=finish,path=oldPath,nextFrame={...frame,...(kind==='account'?{viewer_id:pondIds.viewerB}:kind==='revision'?{revision_id:'50000000-0000-4000-8000-000000000002'}:{membership_version:2})}
  view.rerender(<PlatformTelemetry {...props()} screenPond={{frame:nextFrame,unit_id:pondIds.a}}/>)
  await act(async()=>previous(directory(path,[{...s.channels[0],asset_id:'stale-private-source'}])))
  expect(screen.queryByRole('option',{name:/stale-private-source/})).not.toBeInTheDocument()
})

const historicalProbe={...s.channels[0],physical_asset_id:null,asset_id:'historical-probe'}
function requestedSeries(path:string,value=7){
 const q=new URLSearchParams(path.split('?')[1]),legacy=q.get('unregistered_source')==='true',physical=legacy?null:q.get('physical_asset_id'),asset=q.get('asset_id')
 return {...result(),requested_identity:{...identity,unregistered_source:legacy,physical_asset_id:physical,asset_id:asset},items:result().items.map(row=>({...row,physical_asset_id:physical,asset_id:asset,value}))}
}
it.each([true,false])('历史探头换范围保留选择待目录确认，来源仍存在=%s',async(remains)=>{
 let finish!:(value:unknown)=>void,pendingPath=''
 api.request.mockImplementation(path=>{
  const text=String(path)
  if(text.includes('/history-channels?')){
   const q=new URLSearchParams(text.split('?')[1]),hours=(Date.parse(q.get('time_to')!)-Date.parse(q.get('time_from')!))/3600000
   if(hours===24){pendingPath=text;return new Promise(resolve=>{finish=resolve})}
   return Promise.resolve(directory(text,[historicalProbe]))
  }
  return Promise.resolve(requestedSeries(text))
 })
 render(<PlatformTelemetry {...props()} observations={[]} channels={[]}/>)
 await screen.findByRole('option',{name:/historical-probe/})
 const select=screen.getByLabelText('本站通道'),key=screenPondSeriesKey(historicalProbe)
 fireEvent.change(select,{target:{value:key}})
 fireEvent.click(screen.getByRole('button',{name:'查询历史'}))
 await screen.findByRole('img',{name:'所选物理通道历史趋势'})
 fireEvent.change(screen.getByLabelText('趋势时间范围'),{target:{value:'24'}})
 await waitFor(()=>expect(finish).toBeTypeOf('function'))
 expect(select).toHaveValue(key)
 const before=api.request.mock.calls.filter(([path])=>String(path).includes('/series?')).length
 expect(screen.getByRole('button',{name:'查询历史'})).toBeDisabled()
 fireEvent.click(screen.getByRole('button',{name:'查询历史'}))
 expect(api.request.mock.calls.filter(([path])=>String(path).includes('/series?'))).toHaveLength(before)
 await act(async()=>finish(directory(pendingPath,remains?[historicalProbe]:[])))
 if(!remains){expect(select).toHaveValue('');expect(screen.getByRole('button',{name:'查询历史'})).toBeDisabled();return}
 expect(select).toHaveValue(key)
 expect(screen.getByRole('button',{name:'查询历史'})).toBeEnabled()
 fireEvent.click(screen.getByRole('button',{name:'查询历史'}))
 await screen.findByRole('img',{name:'所选物理通道历史趋势'})
 expect(api.request.mock.calls.filter(([path])=>String(path).includes('/series?'))).toHaveLength(before+1)
})
it('同范围目录仍在读取时查询当前探头只查曲线，不重启昂贵目录',async()=>{
 let finish!:(value:unknown)=>void
 api.request.mockImplementation(path=>{
  const text=String(path)
  if(text.includes('/history-channels?')){
   const q=new URLSearchParams(text.split('?')[1]),hours=(Date.parse(q.get('time_to')!)-Date.parse(q.get('time_from')!))/3600000
   return hours===24?new Promise(resolve=>{finish=resolve}):Promise.resolve(directory(text))
  }
  return Promise.resolve(result())
 })
 render(<PlatformTelemetry {...props()}/>)
 await screen.findByRole('img',{name:'所选物理通道历史趋势'})
 fireEvent.change(screen.getByLabelText('趋势时间范围'),{target:{value:'24'}})
 await waitFor(()=>expect(finish).toBeTypeOf('function'))
 const count=api.request.mock.calls.filter(([path])=>String(path).includes('/history-channels?')).length
 fireEvent.click(screen.getByRole('button',{name:'查询历史'}))
 await screen.findByRole('img',{name:'所选物理通道历史趋势'})
 fireEvent.click(screen.getByRole('button',{name:'查询历史'}))
 await screen.findByRole('img',{name:'所选物理通道历史趋势'})
 expect(api.request.mock.calls.filter(([path])=>String(path).includes('/history-channels?'))).toHaveLength(count)
})
it('服务端目录先换frame时立即清旧来源与曲线、取消迟到曲线并只通知父级一次',async()=>{
 let finishDirectory!:(value:unknown)=>void,finishSeries!:(value:unknown)=>void,pendingPath='',phase=0
 const onScopeChanged=vi.fn()
 api.request.mockImplementation(path=>{
  const text=String(path)
  if(text.includes('/history-channels?'))return phase?new Promise(resolve=>{pendingPath=text;finishDirectory=resolve}):Promise.resolve(directory(text,[...s.channels,historicalProbe]))
  return phase?new Promise(resolve=>{finishSeries=resolve}):Promise.resolve(result())
 })
 render(<PlatformTelemetry {...props()} screenPond={{frame,unit_id:pondIds.a,onScopeChanged}}/>)
 await screen.findByRole('img',{name:'所选物理通道历史趋势'})
 await screen.findByRole('option',{name:/historical-probe/})
 phase=1
 fireEvent.change(screen.getByLabelText('趋势时间范围'),{target:{value:'24'}})
 fireEvent.click(screen.getByRole('button',{name:'查询历史'}))
 await waitFor(()=>expect(finishDirectory).toBeTypeOf('function'))
 await waitFor(()=>expect(finishSeries).toBeTypeOf('function'))
 await act(async()=>finishDirectory({...directory(pendingPath),scope_fingerprint:'b'.repeat(64)}))
 expect(onScopeChanged).toHaveBeenCalledExactlyOnceWith(frame.scope_fingerprint)
 const seriesRequest=api.request.mock.calls.filter(([path])=>String(path).includes('/series?')).at(-1)!
 expect(seriesRequest[1].signal.aborted).toBe(true)
 expect(screen.queryByRole('option',{name:/historical-probe/})).not.toBeInTheDocument()
 expect(screen.queryByRole('img',{name:'所选物理通道历史趋势'})).not.toBeInTheDocument()
 await act(async()=>finishSeries(result(pondIds.a,999)))
 expect(screen.queryByText('999.00 mg/L')).not.toBeInTheDocument()
 expect(onScopeChanged).toHaveBeenCalledTimes(1)
})
it('父回调引用及实时快照渲染变化不重启历史目录',async()=>{
 const view=render(<PlatformTelemetry {...props()} screenPond={{frame,unit_id:pondIds.a,onScopeChanged:vi.fn()}}/>)
 await screen.findByRole('img',{name:'所选物理通道历史趋势'})
 const count=api.request.mock.calls.filter(([path])=>String(path).includes('/history-channels?')).length
 view.rerender(<PlatformTelemetry {...props()} observations={[...s.observations]} screenPond={{frame:{...frame,scope_checked_at:new Date().toISOString()},unit_id:pondIds.a,onScopeChanged:vi.fn()}}/>)
 await act(async()=>{})
 expect(api.request.mock.calls.filter(([path])=>String(path).includes('/history-channels?'))).toHaveLength(count)
})
it('塘口最近一周提交完整168小时范围，日期轴显示跨日边界',async()=>{
 api.request.mockImplementation(path=>{
  const text=String(path)
  if(text.includes('/history-channels?'))return Promise.resolve(directory(text))
  const q=new URLSearchParams(text.split('?')[1]),start=Date.parse(q.get('time_from')!),end=Date.parse(q.get('time_to')!)
  return Promise.resolve({...result(),items:[{...s.observations[0],observed_at:new Date(start+1000).toISOString(),value:6},{...s.observations[0],observed_at:new Date(end-1000).toISOString(),value:7}]})
 })
 render(<PlatformTelemetry {...props()}/>)
 await screen.findByRole('img',{name:'所选物理通道历史趋势'})
 fireEvent.change(screen.getByLabelText('趋势时间范围'),{target:{value:'168'}})
 fireEvent.click(screen.getByRole('button',{name:'查询历史'}))
 const chart=await screen.findByRole('img',{name:'所选物理通道历史趋势'})
 const path=String(api.request.mock.calls.filter(([path])=>String(path).includes('/series?')).at(-1)![0]),q=new URLSearchParams(path.split('?')[1])
 expect(Date.parse(q.get('time_to')!)-Date.parse(q.get('time_from')!)).toBe(168*3600000)
 const dates=Array.from(chart.querySelectorAll('text')).map(text=>text.textContent).filter(text=>/\d{2}\/\d{2}/.test(text??''))
 expect(dates).toHaveLength(3)
 expect(dates[0]?.slice(0,5)).not.toBe(dates.at(-1)?.slice(0,5))
})

it('切塘后被取消的旧目录返回新frame不能要求新塘刷新',async()=>{
 let finish!:(value:unknown)=>void,pathA=''
 const refresh=vi.fn()
 api.request.mockImplementation(path=>{
  const text=String(path),unit=text.includes('/'+pondIds.a+'/')?pondIds.a:pondIds.b
  if(text.includes('/history-channels?')){
   if(unit===pondIds.a){pathA=text;return new Promise(resolve=>{finish=resolve})}
   return Promise.resolve(directory(text,s.channels,unit))
  }
  return Promise.resolve(result(unit))
 })
 const view=render(<PlatformTelemetry {...props()} screenPond={{frame,unit_id:pondIds.a,onScopeChanged:refresh}}/>)
 await waitFor(()=>expect(finish).toBeTypeOf('function'))
 view.rerender(<PlatformTelemetry {...props(pondIds.b)} screenPond={{frame,unit_id:pondIds.b,onScopeChanged:refresh}}/>)
 await screen.findByRole('img',{name:'所选物理通道历史趋势'})
 await act(async()=>finish({...directory(pathA),scope_fingerprint:'b'.repeat(64)}))
 expect(refresh).not.toHaveBeenCalled()
 expect(screen.getByRole('img',{name:'所选物理通道历史趋势'})).toBeVisible()
})

it('最近一周只有末尾一小时数据时仍显示完整查询日期，不把空白时段压掉',async()=>{
 api.request.mockImplementation(path=>{
  const text=String(path)
  if(text.includes('/history-channels?'))return Promise.resolve(directory(text))
  const q=new URLSearchParams(text.split('?')[1]),end=Date.parse(q.get('time_to')!)
  return Promise.resolve({...result(),items:[{...s.observations[0],observed_at:new Date(end-3600000).toISOString(),value:6},{...s.observations[0],observed_at:new Date(end-1000).toISOString(),value:7}]})
 })
 render(<PlatformTelemetry {...props()}/>);await screen.findByRole('img',{name:'所选物理通道历史趋势'})
 fireEvent.change(screen.getByLabelText('趋势时间范围'),{target:{value:'168'}})
 fireEvent.click(screen.getByRole('button',{name:'查询历史'}))
 const chart=await screen.findByRole('img',{name:'所选物理通道历史趋势'})
 const dates=Array.from(chart.querySelectorAll('text')).map(text=>text.textContent).filter(text=>/\d{2}\/\d{2}/.test(text??''))
 expect(dates).toHaveLength(3)
 expect(dates[0]?.slice(0,5)).not.toBe(dates.at(-1)?.slice(0,5))
 expect(Array.from(chart.querySelectorAll('circle')).every(point=>Number(point.getAttribute('cx'))>580)).toBe(true)
})

it.each([true,false])('48桶之间存在空桶时断开曲线，不补造观测：有空桶=%s',async(gap)=>{
 api.request.mockImplementation(path=>{
  const text=String(path)
  if(text.includes('/history-channels?'))return Promise.resolve(directory(text))
  const q=new URLSearchParams(text.split('?')[1]),start=Date.parse(q.get('time_from')!),end=Date.parse(q.get('time_to')!),width=Math.ceil((end-start)/48)
  return Promise.resolve({...result(),items:[.5,gap?12.5:1.5].map((offset,i)=>({...s.observations[0],observed_at:new Date(start+offset*width).toISOString(),value:6+i}))})
 })
 render(<PlatformTelemetry {...props()}/>);await screen.findByRole('img',{name:'所选物理通道历史趋势'})
 fireEvent.change(screen.getByLabelText('趋势时间范围'),{target:{value:'168'}})
 fireEvent.click(screen.getByRole('button',{name:'查询历史'}))
 const chart=await screen.findByRole('img',{name:'所选物理通道历史趋势'})
 expect(chart.querySelectorAll('circle')).toHaveLength(2)
 expect(chart.querySelectorAll('polyline')).toHaveLength(gap?0:1)
})

it('首次索引更新保留历史探头选择并自动重试，完成后才展示曲线',async()=>{
 let catalogAttempts=0,seriesAttempts=0
 api.request.mockImplementation(path=>{
  const text=String(path),q=new URLSearchParams(text.split('?')[1]),weekly=Date.parse(q.get('time_to')!)-Date.parse(q.get('time_from')!)===168*3600000
  if(text.includes('/history-channels?'))return Promise.resolve(weekly&&++catalogAttempts===1?{...directory(text,[]),module_status:'UPDATING',complete:false}:directory(text,[historicalProbe]))
  return Promise.resolve(weekly&&++seriesAttempts===1?{...requestedSeries(text),items:[],module_status:'UPDATING',complete:false}:requestedSeries(text))
 })
 const view=render(<PlatformTelemetry {...props()} observations={[]} channels={[]}/>)
 await screen.findByRole('option',{name:/historical-probe/})
 const select=screen.getByLabelText('本站通道'),key=screenPondSeriesKey(historicalProbe)
 fireEvent.change(select,{target:{value:key}})
 fireEvent.change(screen.getByLabelText('趋势时间范围'),{target:{value:'168'}})
 expect(await screen.findByText('正在整理历史来源…')).toBeVisible()
 expect(select).toHaveValue(key)
 expect(screen.getByRole('button',{name:'查询历史'})).toBeDisabled()
 await waitFor(()=>expect(screen.getByRole('button',{name:'查询历史'})).toBeEnabled(),{timeout:4500})
 fireEvent.click(screen.getByRole('button',{name:'查询历史'}))
 expect(await screen.findByText('历史资料更新中…')).toBeVisible()
 expect(screen.queryByRole('img',{name:'所选物理通道历史趋势'})).not.toBeInTheDocument()
 expect(view.container).not.toHaveTextContent('尚无可绘制历史观测')
 expect(await screen.findByRole('img',{name:'所选物理通道历史趋势'},{timeout:4500})).toBeVisible()
 expect(catalogAttempts).toBeGreaterThanOrEqual(2)
 expect(seriesAttempts).toBe(2)
 const weekly=api.request.mock.calls.map(([path])=>String(path)).filter(path=>{const q=new URLSearchParams(path.split('?')[1]);return Date.parse(q.get('time_to')!)-Date.parse(q.get('time_from')!)===168*3600000})
 // 只比较本次UPDATING的自动重试；用户完成后手动刷新可以开启新窗口。
 for(const endpoint of ['/history-channels?','/series?'])expect(new Set(weekly.filter(path=>path.includes(endpoint)).slice(0,2)).size).toBe(1)
},10000)

it('索引更新后的目录请求超过重试间隔时仍等待原请求，不反复取消',async()=>{
 let attempts=0,finish!:(value:unknown)=>void,path='',signal:AbortSignal|undefined
 api.request.mockImplementation((url,options)=>{
  const text=String(url)
  if(!text.includes('/history-channels?'))return Promise.resolve(result())
  if(++attempts===1)return Promise.resolve({...directory(text,[]),module_status:'UPDATING',complete:false})
  path=text;signal=options.signal
  return new Promise(resolve=>{finish=resolve})
 })
 render(<PlatformTelemetry {...props()} observations={[]} channels={[]}/>)
 expect(await screen.findByText('正在整理历史来源…')).toBeVisible()
 await waitFor(()=>expect(finish).toBeTypeOf('function'),{timeout:4500})
 await act(async()=>{await new Promise(resolve=>setTimeout(resolve,3200))})
 expect(attempts).toBe(2)
 expect(signal?.aborted).toBe(false)
 await act(async()=>finish(directory(path,[historicalProbe])))
 expect(await screen.findByRole('option',{name:/historical-probe/})).toBeVisible()
},10000)
it.each([null,'','观测保留的原测点名'])('当前观测名称%s不覆盖同一物理来源已有名称，非空原观测优先',async(name)=>{
 const channel={...s.channels[0],point_name:'已登记测点'},observation={...s.observations[0],point_name:name}
 render(<PlatformTelemetry {...props()} channels={[channel]} historyChannels={[channel]} observations={[observation]}/>);
 const option=await screen.findByRole('option',{name:new RegExp((name||'已登记测点')+' · 溶解氧')});expect(option).toHaveValue(screenPondSeriesKey({...observation}));expect(screen.queryByRole('option',{name:/测点待命名/})).not.toBeInTheDocument()
})
it('同身份历史目录空名不覆盖当前通道名称，不借用另一实物名称',async()=>{
 const channel={...s.channels[0],point_name:'已登记测点'},other={...channel,asset_id:'another-probe',physical_asset_id:'90000000-0000-4000-8000-000000000099',point_name:null}
 render(<PlatformTelemetry {...props()} channels={[channel]} historyChannels={[{...channel,point_name:null},other]} observations={[{...s.observations[0],point_name:null}]}/>);
 expect(await screen.findByRole('option',{name:/已登记测点 · 溶解氧/})).toHaveValue(screenPondSeriesKey({...channel}));expect(screen.getByRole('option',{name:/测点待命名.*00000099|测点待命名.*0099/})).toHaveValue(screenPondSeriesKey({...other}))
})
