import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import ScreenTrend from './ScreenTrend'

const api=vi.hoisted(()=>({read:vi.fn()}))
vi.mock('./api',()=>({adminApi:api}))
const start=Date.parse('2026-10-22T02:32:22Z')
const rows=()=>Array.from({length:48},(_,index)=>({
  bucket_index:index,time_from_ms:start+index*1800000,time_to_ms:start+(index+1)*1800000,
  value:index===47?4.5025:index===45?2:null,
  minimum:index===47?3.69:index===45?0:null,maximum:index===47?5.35:index===45?4:null,
  quality:index===47?'SUSPECT':index===45?'GOOD':'MISSING',
  sample_count:index===47?57:index===45?2:0,excluded_count:0,source_types:index===47||index===45?['DEVICE']:[],
  latest_value:index===47?5.34:index===45?0:null,
  latest_observed_at_ms:index===47?Date.parse('2026-10-23T02:32:02Z'):index===45?start+46*1800000-1000:null,
  latest_quality:index===47?'SUSPECT':index===45?'GOOD':null,
  latest_source_type:index===47||index===45?'DEVICE':null,
}))
function show(items:Record<string,unknown>[],aggregated=true){
  api.read.mockResolvedValue({revision_id:'r',items,aggregated,sample_count:59})
  return render(<ScreenTrend slug="yangjiang" revision="r" hours={24} selectedKey="g1:c1" observations={[{gateway_id:'g1',channel_id:'c1',metric_code:41206,unit:'mg/L'}]}/> )
}
beforeEach(()=>api.read.mockReset())

it('switches the same table and chart between the screenshot mean and last sampled value without refetching',async()=>{
  show(rows())
  const toggle=await screen.findByRole('group',{name:'历史数值显示方式'})
  expect(within(toggle).getByRole('button',{name:'均值'})).toHaveAttribute('aria-pressed','true')
  expect(screen.getByLabelText('所选通道趋势统计')).toHaveTextContent('最近一段均值 4.50 mg/L')
  expect(screen.getByRole('columnheader',{name:'均值',hidden:true})).toBeInTheDocument()
  const table=document.querySelector('.trend-details table')!
  const chart=screen.getByRole('img',{name:'所选物理通道历史趋势'})
  const requests=api.read.mock.calls.length
  fireEvent.click(within(toggle).getByRole('button',{name:'瞬时值'}))
  expect(within(toggle).getByRole('button',{name:'瞬时值'})).toHaveAttribute('aria-pressed','true')
  expect(document.querySelector('.trend-details table')).toBe(table)
  expect(screen.getByRole('img',{name:'所选物理通道历史趋势'})).toBe(chart)
  expect(screen.getByLabelText('所选通道趋势统计')).toHaveTextContent('最新瞬时值 5.34 mg/L')
  expect(screen.getByRole('columnheader',{name:'瞬时值',hidden:true})).toBeInTheDocument()
  expect(table.querySelector('tbody tr')).toHaveTextContent('10/23 10:32:02')
  expect(table.querySelector('tbody tr')).toHaveTextContent('5.34')
  fireEvent.focus(document.querySelectorAll('.trend-point')[1])
  expect(document.querySelector('.trend-tooltip')).toHaveTextContent('采样 10/23 10:32:02')
  expect(document.querySelector('.trend-tooltip')).toHaveTextContent('瞬时值 5.34 mg/L')
  expect(document.querySelectorAll('.trend-point')).toHaveLength(2)
  expect(screen.getByLabelText('所选通道趋势统计')).toHaveTextContent('最低瞬时值 0.00 mg/L')
  expect(document.querySelectorAll('.trend-chart-line')).toHaveLength(0)
  fireEvent.click(within(toggle).getByRole('button',{name:'均值'}))
  expect(screen.getByLabelText('所选通道趋势统计')).toHaveTextContent('最近一段均值 4.50 mg/L')
  expect(document.querySelector('.trend-details table')).toBe(table)
  expect(api.read).toHaveBeenCalledTimes(requests)
})

it('does not label old backend means as instantaneous readings',async()=>{
  const items=rows().map(({latest_value,latest_observed_at_ms,latest_quality,latest_source_type,...mean})=>mean)
  show(items)
  expect(await screen.findByRole('button',{name:'瞬时值'})).toBeDisabled()
  expect(screen.getByText(/当前历史接口尚未提供瞬时值/)).toBeInTheDocument()
  expect(screen.getByLabelText('所选通道趋势统计')).toHaveTextContent('最近一段均值 4.50 mg/L')
})

it('preserves gaps in either mode when every bucket has no valid sample',async()=>{
  show(rows().map(row=>({...row,value:null,quality:'MISSING',sample_count:0,latest_value:null,latest_observed_at_ms:null,latest_quality:null,latest_source_type:null})))
  fireEvent.click(await screen.findByRole('button',{name:'瞬时值'}))
  expect(screen.getByText('尚无可绘制历史观测')).toBeInTheDocument()
  expect(screen.queryByRole('img',{name:'所选物理通道历史趋势'})).not.toBeInTheDocument()
  expect(document.querySelector('tbody tr')).toHaveTextContent('—未提供')
  expect(document.querySelector('tbody tr')).not.toHaveTextContent('1970')
})

it('leaves legacy raw observations instantaneous and does not offer a fabricated mean',async()=>{
  api.read.mockResolvedValue({revision_id:'r',items:[{observed_at:'2026-10-23T02:32:02Z',value:5.34,quality:'GOOD',source_type:'DEVICE'}],aggregated:false})
  render(<ScreenTrend slug="yangjiang" revision="r" hours={24} selectedKey="s1:41206" observations={[{sensor_id:'s1',metric_code:41206,unit:'mg/L'}]}/> )
  await waitFor(()=>expect(screen.getByLabelText('所选通道趋势统计')).toHaveTextContent('最新瞬时值 5.34 mg/L'))
  expect(screen.queryByRole('group',{name:'历史数值显示方式'})).not.toBeInTheDocument()
  expect(screen.getByRole('option',{name:'最近1周'})).toBeDisabled()
})

it('queries a complete week and keeps mean/instant switching in the same chart and table',async()=>{
  show(rows())
  await screen.findByRole('group',{name:'历史数值显示方式'})
  const weekly=rows().map((row,index)=>({...row,time_from_ms:start+index*12600000,time_to_ms:start+(index+1)*12600000,latest_observed_at_ms:row.latest_value==null?null:start+(index+1)*12600000-20000}))
  let complete:((value:unknown)=>void)|undefined
  api.read.mockImplementationOnce(()=>new Promise(resolve=>{complete=resolve}))
  fireEvent.change(screen.getByLabelText('趋势时间范围'),{target:{value:'168'}})
  expect(screen.queryByRole('img',{name:'所选物理通道历史趋势'})).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button',{name:'查询历史'}))
  expect(await screen.findByRole('button',{name:'正在读取1周…'})).toBeDisabled()
  expect(screen.getByText('正在读取最近1周数据…')).toBeInTheDocument()
  await waitFor(()=>expect(complete).toBeTypeOf('function'))
  complete!({revision_id:'r',items:weekly,aggregated:true,sample_count:59})
  await screen.findByText('每3.5小时内有效采样的平均值，不是某一次采样的瞬时值。')
  const path=api.read.mock.calls.at(-1)![0] as string
  const query=new URLSearchParams(path.split('?')[1])
  expect(Date.parse(query.get('time_to')!)-Date.parse(query.get('time_from')!)).toBe(7*24*3600000)
  expect(query.get('buckets')).toBe('48')
  const table=document.querySelector('.trend-details table')
  expect(screen.getByLabelText('所选通道趋势统计')).toHaveTextContent('最近一段均值 4.50 mg/L')
  fireEvent.click(screen.getByRole('button',{name:'瞬时值'}))
  expect(screen.getByText('每3.5小时取最后一条有效采样，不做平均；图表和明细显示实际采样时间。')).toBeInTheDocument()
  expect(screen.getByLabelText('所选通道趋势统计')).toHaveTextContent('最新瞬时值 5.34 mg/L')
  expect(document.querySelector('.trend-details table')).toBe(table)
  expect(api.read).toHaveBeenCalledTimes(2)
})
it('旧基地趋势忙碌时切时段也取消HTTP并释放单槽，不等旧查询结束',async()=>{
 let signal:AbortSignal|undefined
 api.read.mockImplementation((_path:string,current?:AbortSignal)=>new Promise((_resolve,reject)=>{signal=current;current?.addEventListener('abort',()=>reject(new DOMException('aborted','AbortError')),{once:true})}))
 render(<ScreenTrend slug="yangjiang" revision="r" hours={6} selectedKey="g1:c1" observations={[{gateway_id:'g1',channel_id:'c1',metric_code:41206,unit:'mg/L'}]}/>)
 await waitFor(()=>expect(signal).toBeInstanceOf(AbortSignal))
 expect(screen.getByLabelText('趋势时间范围')).toBeEnabled()
 fireEvent.change(screen.getByLabelText('趋势时间范围'),{target:{value:'1'}})
 expect(signal!.aborted).toBe(true)
 api.read.mockResolvedValue({revision_id:'r',items:[{observed_at:new Date().toISOString(),value:7,quality:'GOOD',source_type:'DEVICE'}],aggregated:false})
 fireEvent.click(screen.getByRole('button',{name:'查询历史'}))
 await screen.findByRole('img',{name:'所选物理通道历史趋势'})
 expect(api.read).toHaveBeenCalledTimes(2)
 const query=new URLSearchParams(String(api.read.mock.calls[1][0]).split('?')[1])
 expect(Date.parse(query.get('time_to')!)-Date.parse(query.get('time_from')!)).toBe(3600000)
})
