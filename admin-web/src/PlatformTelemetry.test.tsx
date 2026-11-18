import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import PlatformTelemetry, {buildReadings} from './PlatformTelemetry'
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
