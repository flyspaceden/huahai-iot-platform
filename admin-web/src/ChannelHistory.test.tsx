import {renderPond as render} from './test/pondScope'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import ChannelHistory from './ChannelHistory'
const { read } = vi.hoisted(() => ({ read: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read } }))
beforeEach(() => { read.mockReset() })
it('按采样时间区间和通道读取历史，并保留原绑定与质量', async () => {
  read.mockResolvedValue([{ event_id: 'e1', channel_id: 'c1', metric_code: 41301, point_id: 'old-point', value: 28.2, unit: '℃', observed_at_ms: Date.now() - 3600000, config_revision: 1, binding_revision: 1, quality: 'SUSPECT', source_type: 'DEVICE' }])
  render(<ChannelHistory gatewayId="g1" metrics={[]} pointName={() => '原测点'} onClose={() => {}} />)
  await screen.findByText('28.2 ℃')
  expect(screen.getByText('版本1 / 版本1')).toBeInTheDocument()
  expect(screen.getByText('设备采集')).toBeInTheDocument()
  const query = new URLSearchParams(read.mock.calls[0][0].split('?')[1])
  expect(Number(query.get('until_ms'))).toBeGreaterThan(Number(query.get('since_ms')))
  fireEvent.change(screen.getByLabelText('历史通道'), { target: { value: 'c1' } })
  fireEvent.click(screen.getByRole('button', { name: '查询历史' }))
  await waitFor(() => expect(read.mock.calls).toHaveLength(2))
  expect(read.mock.calls[1][0]).toContain('channel_id=c1')
})
it('查询失败明确显示不可用，不补模拟数值', async () => {
  read.mockRejectedValue(new Error('offline'))
  render(<ChannelHistory gatewayId="g1" metrics={[]} pointName={id => id} onClose={() => {}} />)
  expect(await screen.findByRole('alert')).toHaveTextContent('没有用模拟数据补齐')
  expect(screen.queryByRole('table')).not.toBeInTheDocument()
})
it.each([['BAD','异常'],['SUSPECT','待核实'],['GOOD','正常'],['UNVERIFIED','未核验'],['FUTURE_QUALITY','状态待核对']])('质量标记%s用中文显示且保留原始标记供核对',async(quality,copy)=>{
 read.mockResolvedValue([{event_id:'q1',channel_id:'c1',metric_code:41301,point_id:'p1',value:6500,unit:'mg/L',observed_at_ms:Date.now(),config_revision:3,binding_revision:1,quality,source_type:'TEST_GENERATOR'}])
 render(<ChannelHistory gatewayId="g1" metrics={[]} pointName={()=>'测点'} onClose={()=>{}}/>);await screen.findByText('6500 mg/L');expect(screen.getByText(copy)).toHaveAttribute('title','原始质量标记：'+quality);expect(screen.getByText('联调模拟')).toBeInTheDocument();expect(screen.queryByText(quality,{exact:true})).not.toBeInTheDocument()
})
