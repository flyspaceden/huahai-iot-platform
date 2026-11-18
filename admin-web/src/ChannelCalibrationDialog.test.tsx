import { fireEvent, screen, waitFor } from '@testing-library/react'
import { renderPond, testUnit } from './test/pondScope'
import { ChannelCalibrationDialog } from './ChannelCalibrationDialog'
const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read, mutate } }))
const target = { gatewayId: 'gateway', channelId: 'do', title: '一号塘溶氧' }
const value = { gateway_id: 'gateway', channel_id: 'do', unit_id: testUnit, version: 0, binding: { channel_instance_id: 'physical', binding_revision: 1 }, binding_revision: 1, state: 'UNVERIFIED', water_quality: true, items: [], has_more: false }
beforeEach(() => { read.mockReset().mockResolvedValue(value); mutate.mockReset() })
function fill() {
  fireEvent.change(screen.getByLabelText('校准人员或机构'), { target: { value: '厂家' } })
  fireEvent.change(screen.getByLabelText('校准时间'), { target: { value: '2026-01-01T10:00' } })
  fireEvent.change(screen.getByLabelText('校准结果'), { target: { value: 'PASS' } })
  fireEvent.click(screen.getByLabelText('资料未注明有效期'))
  fireEvent.change(screen.getByLabelText('结果说明'), { target: { value: '出厂校准通过' } })
}
it('首次校准直接保存，不依赖旧传感器档案或另一人审批', async () => {
  mutate.mockResolvedValue({ record: { calibration_id: 'saved', version: 1 } })
  renderPond(<ChannelCalibrationDialog target={target} canWrite onClose={vi.fn()} onSaved={vi.fn()} />)
  await screen.findByText('尚无人工校准记录')
  fill()
  fireEvent.submit(screen.getByRole('button', { name: '保存并生效' }).closest('form')!)
  await screen.findByText('校准记录已生效')
  expect(mutate).toHaveBeenCalledTimes(1)
  expect(mutate.mock.calls[0][0]).toContain('/gateways/gateway/channel-calibrations/do')
  expect(mutate.mock.calls[0][2]).toMatchObject({ source_type: 'FACTORY', outcome: 'PASS', due_at: null, expected_version: 0 })
  expect(screen.queryByRole('button', { name: '保存并生效' })).not.toBeInTheDocument()
})
it('断网未知结果锁原内容，继续保存使用同一编号', async () => {
  mutate.mockRejectedValueOnce({ reasonCode: 'ADMIN_NETWORK_UNAVAILABLE' }).mockResolvedValueOnce({ record: { calibration_id: 'saved', version: 1 } })
  renderPond(<ChannelCalibrationDialog target={target} canWrite onClose={vi.fn()} onSaved={vi.fn()} />)
  await screen.findByText('尚无人工校准记录'); fill()
  fireEvent.submit(screen.getByRole('button', { name: '保存并生效' }).closest('form')!)
  await screen.findByRole('button', { name: '继续本次保存' })
  expect(screen.getByLabelText('校准结果')).toBeDisabled()
  expect(screen.getByRole('button', { name: '关闭编辑' })).toBeDisabled()
  fireEvent.submit(screen.getByRole('button', { name: '继续本次保存' }).closest('form')!)
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(2))
  expect(mutate.mock.calls[0]).toEqual(mutate.mock.calls[1])
})
it('只有查看权限时可看状态和历史，不能登记', async () => {
  renderPond(<ChannelCalibrationDialog target={target} canWrite={false} onClose={vi.fn()} onSaved={vi.fn()} />)
  await screen.findByText('尚无人工校准记录')
  expect(screen.queryByLabelText('校准结果')).not.toBeInTheDocument()
  expect(mutate).not.toHaveBeenCalled()
})
it('未来校准时间准确指出需更正的字段，保留填写内容且不提交',async()=>{
 renderPond(<ChannelCalibrationDialog target={target} canWrite onClose={vi.fn()} onSaved={vi.fn()}/>);await screen.findByText('尚无人工校准记录');fill();fireEvent.change(screen.getByLabelText('校准时间'),{target:{value:'2099-01-01T10:00'}});fireEvent.submit(screen.getByRole('button',{name:'保存并生效'}).closest('form')!);expect(await screen.findByRole('alert')).toHaveTextContent('校准时间不能晚于当前时间');expect(screen.getByLabelText('校准时间')).toHaveValue('2099-01-01T10:00');expect(mutate).not.toHaveBeenCalled()
})
it('有效期早于校准时间准确反馈，不能保存',async()=>{
 renderPond(<ChannelCalibrationDialog target={target} canWrite onClose={vi.fn()} onSaved={vi.fn()}/>);await screen.findByText('尚无人工校准记录');fill();fireEvent.click(screen.getByLabelText('资料未注明有效期'));fireEvent.change(screen.getByLabelText('有效期至'),{target:{value:'2025-01-01T10:00'}});fireEvent.submit(screen.getByRole('button',{name:'保存并生效'}).closest('form')!);expect(await screen.findByRole('alert')).toHaveTextContent('有效期必须晚于校准时间');expect(mutate).not.toHaveBeenCalled()
})
