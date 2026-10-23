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
  show([{observed_at:'2026-10-23T02:32:02Z',value:5.34,quality:'GOOD',source_type:'DEVICE'}],false)
  await waitFor(()=>expect(screen.getByLabelText('所选通道趋势统计')).toHaveTextContent('最新瞬时值 5.34 mg/L'))
  expect(screen.queryByRole('group',{name:'历史数值显示方式'})).not.toBeInTheDocument()
})
