import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import PlatformTelemetry, {buildReadings,readingTiming} from './PlatformTelemetry'
const read=vi.hoisted(()=>vi.fn())
vi.mock('./api',()=>({adminApi:{read}}))
const channels=[{gateway_id:'g',channel_id:'c1',point_id:'p1',point_name:'测点甲',metric_code:41301,name:'土壤温度',unit:'℃'},{gateway_id:'g',channel_id:'c2',point_id:'p1',point_name:'测点甲',metric_code:41302,name:'土壤湿度',unit:'%VWC'}]
const rows=channels.map((c,i)=>({...c,value:28+i,observed_at:new Date().toISOString(),quality:'SUSPECT'}))
const props={slug:'a',revision:'r',observations:rows,channels,metrics:[],trendEnabled:true}
beforeEach(()=>{read.mockReset();read.mockResolvedValue({revision_id:'r',items:[]})})
it('distinguishes two pH probes at the same point and queries only the chosen channel',async()=>{
 const probes=[
  {...channels[0],channel_id:'ph-single',metric_code:41202,name:'水质PH',unit:'—',asset_id:'single-probe',model_name:'独立pH探头',bus_id:'rs485-1',modbus_address:3},
  {...channels[0],channel_id:'ph-combo',metric_code:41202,name:'水质PH',unit:'—',asset_id:'combo-probe',model_name:'氨氮三合一',bus_id:'rs485-1',modbus_address:7},
 ]
 render(<PlatformTelemetry {...props} channels={probes} observations={probes.map((p,i)=>({...p,value:7.2+i*.3,observed_at:new Date().toISOString(),quality:'SUSPECT'}))}/> )
 expect(screen.getByRole('button',{name:/独立pH探头.*地址 03.*水质PH.*趋势/})).toBeInTheDocument()
 fireEvent.click(screen.getByRole('button',{name:/氨氮三合一.*地址 07.*水质PH.*更多细节/}))
 expect(screen.getByRole('dialog',{name:'读数详情'})).toHaveTextContent('ph-combo')
 await waitFor(()=>expect(read.mock.calls.some(([path])=>path.includes('channel_id=ph-combo'))).toBe(true))
 const options=screen.getByRole('combobox',{name:'本站通道'})
 expect(options).toHaveTextContent('独立pH探头')
 expect(options).toHaveTextContent('氨氮三合一')
})
it('groups by physical identity, never merges same-named points, and ignores sample arrival order',()=>{
 const catalog=[...channels,{...channels[0],channel_id:'c3',point_id:'p2'}]
 const values=[...rows,{...rows[0],channel_id:'c3'}]
 const a=buildReadings(values,[],catalog),b=buildReadings([...values].reverse(),[],catalog)
 expect(a.map(x=>x.key)).toEqual(b.map(x=>x.key))
 expect(new Set(a.map(x=>x.group)).size).toBe(2)
 expect(a.filter(x=>x.group==='g:point:p1')).toHaveLength(2)
})
it('selects a trend without opening details and opens only the explicit card details',async()=>{
 render(<PlatformTelemetry {...props}/>)
 expect(screen.queryByRole('dialog',{name:'读数详情'})).not.toBeInTheDocument()
 fireEvent.click(screen.getByRole('button',{name:'选择测点甲的土壤湿度趋势'}))
 expect(screen.queryByRole('dialog',{name:'读数详情'})).not.toBeInTheDocument()
 expect(screen.getByRole('button',{name:'选择测点甲的土壤湿度趋势'})).toHaveAttribute('aria-pressed','true')
 expect(screen.getByRole('button',{name:'选择测点甲的土壤湿度趋势'})).not.toHaveAttribute('aria-haspopup')
 await waitFor(()=>expect(read.mock.calls.some(([path])=>path.includes('channel_id=c2'))).toBe(true))
 fireEvent.click(screen.getByRole('button',{name:'查看测点甲的土壤湿度更多细节'}))
 expect(screen.getByRole('dialog',{name:'读数详情'})).toHaveTextContent('c2')
 fireEvent.keyDown(screen.getByRole('dialog',{name:'读数详情'}),{key:'Escape'})
 expect(screen.queryByRole('dialog',{name:'读数详情'})).not.toBeInTheDocument()
 expect(screen.getByRole('button',{name:'查看测点甲的土壤湿度更多细节'})).toHaveFocus()
 const temperatureDetails=screen.getByRole('button',{name:'查看测点甲的土壤温度更多细节'})
 fireEvent.click(temperatureDetails)
 expect(screen.getByRole('dialog',{name:'读数详情'})).toHaveTextContent('c1')
 expect(screen.getByRole('dialog',{name:'读数详情'})).not.toHaveTextContent('c2')
 expect(screen.getByRole('button',{name:'查看测点甲的土壤温度更多细节'}).closest('.telemetry-reading')).toBeNull()
 const card=temperatureDetails.closest('.telemetry-compactcard')!
 expect(card).toHaveAttribute('data-selected','true')
 expect(temperatureDetails.parentElement).toHaveClass('telemetry-card-footer')
 expect(temperatureDetails.parentElement?.querySelector('time')).not.toBeNull()
 expect(card.querySelector('button button')).toBeNull()
 const close=screen.getByRole('button',{name:'收起读数详情'})
 close.focus()
 fireEvent.click(close)
 expect(screen.queryByRole('dialog',{name:'读数详情'})).not.toBeInTheDocument()
 expect(temperatureDetails).toHaveFocus()
})
it('does not fetch history when the published module is disabled',()=>{
 render(<PlatformTelemetry {...props} trendEnabled={false}/>)
 fireEvent.click(screen.getByRole('button',{name:'选择测点甲的土壤温度趋势'}))
 expect(read).not.toHaveBeenCalled()
 expect(screen.getByText('当前基地未启用历史趋势')).toBeInTheDocument()
})
it('limits the wallboard to three compact cards and filters by stable point identity',()=>{
 const many=Array.from({length:10},(_,i)=>({...rows[0],channel_id:`c${i}`,point_id:`p${i}`,point_name:`测点${i}`}))
 render(<PlatformTelemetry {...props} observations={many} channels={[]} trendEnabled={false}/>)
 expect(document.querySelectorAll('.telemetry-compactcard')).toHaveLength(3)
 expect(screen.getAllByRole('button',{name:/更多细节/})).toHaveLength(3)
 fireEvent.click(screen.getByRole('button',{name:'下一页指标'}))
 expect(screen.getByRole('navigation',{name:'指标分页'})).toHaveTextContent('2 / 4')
 fireEvent.change(screen.getByRole('combobox',{name:'选择测点'}),{target:{value:'g:point:p9'}})
 expect(document.querySelectorAll('.telemetry-compactcard')).toHaveLength(1)
 expect(screen.getAllByRole('button',{name:/更多细节/})).toHaveLength(1)
 expect(screen.getByRole('button',{name:/选择测点9的.*趋势/})).toBeInTheDocument()
})
it('retains a same-channel curve during refresh but never while switching channels',async()=>{
 const t=Date.now()
 read.mockResolvedValueOnce({revision_id:'r',aggregated:true,items:[{time_from_ms:t-200,time_to_ms:t-100,value:28},{time_from_ms:t-100,time_to_ms:t,value:29}]})
 const view=render(<PlatformTelemetry {...props}/>)
 fireEvent.click(screen.getByRole('button',{name:'选择测点甲的土壤温度趋势'}))
 await screen.findByRole('img',{name:'所选物理通道历史趋势'})
 let finish:(x:unknown)=>void=()=>{}
 read.mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve}))
 fireEvent.click(screen.getByRole('button',{name:'查询历史'}))
 expect(screen.getByRole('img',{name:'所选物理通道历史趋势'})).toBeInTheDocument()
 expect(screen.getByRole('status')).toHaveTextContent('保留上次结果')
 fireEvent.click(screen.getByRole('button',{name:'选择测点甲的土壤湿度趋势'}))
 await waitFor(()=>expect(screen.queryByRole('img',{name:'所选物理通道历史趋势'})).not.toBeInTheDocument())
 finish({revision_id:'r',aggregated:true,items:[{time_from_ms:t,time_to_ms:t+1,value:999}]})
 await waitFor(()=>expect(within(view.container).queryByText('999')).not.toBeInTheDocument())
})
it('clears a previously displayed curve when the server reports a different revision',async()=>{
 const t=Date.now()
 read.mockResolvedValueOnce({revision_id:'r',aggregated:true,items:[{time_from_ms:t-1,time_to_ms:t,value:28}]})
 render(<PlatformTelemetry {...props}/>)
 fireEvent.click(screen.getByRole('button',{name:'选择测点甲的土壤温度趋势'}))
 await screen.findByRole('img',{name:'所选物理通道历史趋势'})
 read.mockResolvedValueOnce({revision_id:'changed',aggregated:true,items:[{time_from_ms:t,time_to_ms:t+1,value:999}]})
 fireEvent.click(screen.getByRole('button',{name:'查询历史'}))
 await screen.findByText('配置版本已变化，请重新读取')
 expect(screen.queryByRole('img',{name:'所选物理通道历史趋势'})).not.toBeInTheDocument()
})
it('retains the same-channel result on a transient failure with an explicit stale-result notice',async()=>{
 const t=Date.now()
 read.mockResolvedValueOnce({revision_id:'r',aggregated:true,items:[{time_from_ms:t-1,time_to_ms:t,value:28}]})
 render(<PlatformTelemetry {...props}/>)
 fireEvent.click(screen.getByRole('button',{name:'选择测点甲的土壤温度趋势'}))
 await screen.findByRole('img',{name:'所选物理通道历史趋势'})
 read.mockRejectedValueOnce(new Error('SCREEN_QUERY_BUSY'))
 fireEvent.click(screen.getByRole('button',{name:'查询历史'}))
 await waitFor(()=>expect(screen.getByRole('alert')).toHaveTextContent('当前显示上次结果'))
 expect(screen.getByRole('img',{name:'所选物理通道历史趋势'})).toBeInTheDocument()
})
it('only shows an empty message when there are no observations, while retaining partial-feed warnings',()=>{
 const {rerender}=render(<PlatformTelemetry {...props} trendEnabled={false} message="当前基地暂无观测"/>)
 expect(screen.queryByText('当前基地暂无观测')).not.toBeInTheDocument()
 rerender(<PlatformTelemetry {...props} trendEnabled={false} message="当前基地暂无观测" notice="部分观测暂不可用"/>)
 expect(screen.getByRole('status')).toHaveTextContent('部分观测暂不可用')
 expect(screen.getAllByRole('button',{name:/趋势/})).toHaveLength(2)
})


it('演练历史来源用中文标记且不改变采样来源或数值', async () => {
  const history = [{ observed_at: '2026-10-25T00:00:00Z', value: 27, quality: 'GOOD', source_type: 'TEST_GENERATOR' }, { observed_at: '2026-10-25T01:00:00Z', value: 28, quality: 'GOOD', source_type: 'TEST_GENERATOR' }]
  read.mockResolvedValue({ revision_id: 'r', items: history })
  render(<PlatformTelemetry {...props} />)
  fireEvent.click(screen.getByRole('button', { name: '选择测点甲的土壤温度趋势' }))
  fireEvent.click(await screen.findByText('查看观测明细（2 条，最新在前）'))
  expect(screen.getAllByRole('cell', { name: '演练数据' })).toHaveLength(2)
  expect(history.map(row => row.source_type)).toEqual(['TEST_GENERATOR', 'TEST_GENERATOR']); expect(history.map(row => row.value)).toEqual([27, 28])
})

it('20分钟GOOD样本常显真实采样与年龄，不把聚合age或质量当新鲜度',()=>{
 const now=Date.parse('2026-11-13T08:00:00+08:00'),clock=vi.spyOn(Date,'now').mockReturnValue(now)
 try{
  const row={gateway_id:'g',channel_id:'c',metric_code:41201,value:22.6,quality:'GOOD',observed_at:'2026-11-13T07:40:00+08:00',freshness_seconds:0}
  const before=JSON.stringify(row)
  render(<PlatformTelemetry observations={[row]} channels={[]} metrics={[{code:41201,name:'水温',unit:'℃'}]} trendEnabled={false}/>)
  const card=document.querySelector('.telemetry-compactcard')!
  expect(card).toHaveTextContent('采样 07:40:00');expect(card).toHaveTextContent('距今20分0秒');expect(card).not.toHaveTextContent('时效未核');expect(card).toHaveTextContent('样本质量良好')
  expect(card.querySelector('time')).toHaveAttribute('datetime',row.observed_at);expect(JSON.stringify(row)).toBe(before)
 }finally{clock.mockRestore()}
})

it('采样日期跨日保留日期，缺失或无时区的时刻不猜测，未来时间明确标出',()=>{
 const now=Date.parse('2026-11-13T08:00:00+08:00')
 expect(readingTiming('2026-11-12T23:59:01+08:00',now).sample).toBe('采样 2026-11-12 23:59:01')
 for(const value of [null,undefined,'not-a-time','2026-11-13T07:40:00'])expect(readingTiming(value,now)).toMatchObject({sample:'采样时间待核验',age:'距今未知',uncertainTime:true})
 expect(readingTiming('2026-11-13T08:01:00+08:00',now)).toMatchObject({age:'时间超前1分0秒',uncertainTime:true})
})
it('相对年龄每15秒更新，固定采样秒和原始观测不变化且不新增读取',async()=>{
 vi.useFakeTimers();vi.setSystemTime(new Date('2026-11-13T08:00:00+08:00'))
 try{
  const row={gateway_id:'g',channel_id:'c',metric_code:41201,value:22.6,quality:'GOOD',observed_at:'2026-11-13T07:40:00+08:00'}
  render(<PlatformTelemetry observations={[row]} channels={[]} metrics={[]} trendEnabled={false}/>)
  expect(screen.getByText('距今20分0秒')).toBeVisible();const calls=read.mock.calls.length
  await act(async()=>{await vi.advanceTimersByTimeAsync(14000)});expect(screen.getByText('距今20分0秒')).toBeVisible()
  await act(async()=>{await vi.advanceTimersByTimeAsync(1000)});expect(screen.getByText('距今20分15秒')).toBeVisible();expect(screen.getByText('采样 07:40:00')).toBeVisible();expect(read).toHaveBeenCalledTimes(calls)
 }finally{vi.useRealTimers()}
})

it('从大屏读数卡进入时翻到该项所在页并选中它，未知定位退回第一页',()=>{
 const many=Array.from({length:10},(_,i)=>({...rows[0],channel_id:`c${i}`,point_id:`p${i}`,point_name:`测点${i}`}))
 const first=render(<PlatformTelemetry {...props} observations={many} channels={[]} trendEnabled={false} focusKey="g:c7"/>)
 expect(screen.getByRole('navigation',{name:'指标分页'})).toHaveTextContent('3 / 4')
 expect(screen.getByRole('button',{name:/选择测点7的.*趋势/})).toHaveAttribute('aria-pressed','true')
 first.unmount()
 render(<PlatformTelemetry {...props} observations={many} channels={[]} trendEnabled={false} focusKey="g:missing"/>)
 expect(screen.getByRole('navigation',{name:'指标分页'})).toHaveTextContent('1 / 4')
 expect(screen.getByRole('button',{name:/选择测点0的.*趋势/})).toHaveAttribute('aria-pressed','true')
})
it('两个显示tick之间到达的正常新样本使用当前时间，不误报未来',async()=>{
 vi.useFakeTimers();vi.setSystemTime(new Date('2026-11-13T08:00:00+08:00'))
 try{
  const row={gateway_id:'g',channel_id:'c',metric_code:41201,value:22.6,quality:'GOOD',observed_at:'2026-11-13T07:59:00+08:00'}
  const ui=render(<PlatformTelemetry observations={[row]} channels={[]} metrics={[]} trendEnabled={false}/>)
  await act(async()=>{await vi.advanceTimersByTimeAsync(8000)})
  ui.rerender(<PlatformTelemetry observations={[{...row,observed_at:'2026-11-13T08:00:07+08:00'}]} channels={[]} metrics={[]} trendEnabled={false}/>)
  expect(screen.getByText('距今1秒')).toBeVisible();expect(screen.queryByText(/时间超前/)).not.toBeInTheDocument()
 }finally{vi.useRealTimers()}
})
