import { act, fireEvent, render, screen } from '@testing-library/react'
import SensorReadProbe from './SensorReadProbe'
import type { Gateway } from './types'
import type { SensorTemplate } from './SensorConfigurationWorkspace'

const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read, mutate } }))

const gateway: Gateway = { id: 'gateway-1', code: 'ED1', name: '阳江盒子', stationCode: 'YJ', serialNo: '', status: '正常', firmware: '', lastSeen: '', source: 'DEVICE' }
const block = { block_id: 'read-1', function: 3, start: 0, count: 4 }
const candidate: SensorTemplate = {
  template_id: 'soil5', version: 3, source_ref: 'reviewed-manual', blocks: [block],
  outputs: [{ channel_key: 'temperature', metric_code: 41301, unit: '℃', block_id: block.block_id,
    register_offset: 1, data_type: 's16', byte_order: 'AB', scale: 0.1, offset: 0, reject_negative: false }],
}

afterEach(() => {
  vi.useRealTimers()
  read.mockReset()
  mutate.mockReset()
})

it('只读试采返回后由管理员明确选择填入样例', async () => {
  vi.useFakeTimers()
  const frame = '05030803e80117006800331ce7'
  read.mockImplementation((path: string) => Promise.resolve(
    path.endsWith('/configuration')
      ? { desired_revision: 6, reported_revision: 6, payload: JSON.stringify({ buses: [{ bus_id: 'rs485-1' }] }) }
      : { request_id: 'req-1', status: 'OK', raw_frame_hex: frame, error_code: null, observed_at_ms: 1800000000000 },
  ))
  mutate.mockImplementation((path: string) => Promise.resolve(path.endsWith('/preview')
    ? { values: { temperature: 25.8 } }
    : { request_id: 'req-1', status: 'PENDING' }))
  const onFrame = vi.fn()
  render(<SensorReadProbe block={block} gateways={[gateway]} candidate={candidate} metrics={[{
    code: '41301', name: '土壤温度', unit: '℃', version: '1', status: '生效', source: 'DEVICE',
  }]} onFrame={onFrame} />)
  fireEvent.change(screen.getByLabelText('采集盒子'), { target: { value: 'gateway-1' } })
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: '只读试采一次' }))
    await Promise.resolve()
    await Promise.resolve()
  })
  expect(mutate).toHaveBeenCalledWith(
    '/gateways/gateway-1/diagnostic-reads', 'POST',
    expect.objectContaining({ bus_id: 'rs485-1', address: 1, function: 3, start: 0, count: 4 }),
  )
  expect(onFrame).not.toHaveBeenCalled()
  await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
  expect(screen.getByText(frame)).toBeInTheDocument()
  expect(screen.getByText(/土壤温度：25.8 ℃/)).toBeInTheDocument()
  expect(onFrame).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '核对后填入样例' }))
  expect(onFrame).toHaveBeenCalledWith(expect.objectContaining({ raw: frame, requestId: 'req-1', gatewayId: 'gateway-1', address: 1 }))
})

it('超过单次试读上限的读取块不会提交', () => {
  render(<SensorReadProbe block={{ ...block, count: 17 }} gateways={[gateway]} candidate={candidate} onFrame={() => {}} />)
  fireEvent.change(screen.getByLabelText('采集盒子'), { target: { value: 'gateway-1' } })
  expect(screen.getByRole('button', { name: '只读试采一次' })).toBeDisabled()
  expect(mutate).not.toHaveBeenCalled()
})

it('uses the task gateway, bus and address without asking again; adoption feedback waits for evidence', async () => {
  vi.useFakeTimers()
  read.mockImplementation((path: string) => Promise.resolve(path.endsWith('/configuration')
    ? { desired_revision: 1, reported_revision: 1, payload: JSON.stringify({ buses: [{ bus_id: 'other' }, { bus_id: 'rs485-1' }] }) }
    : { request_id: 'r7', status: 'OK', raw_frame_hex: '070306007b02bc00faaec0', observed_at_ms: 1800000000000 }))
  mutate.mockResolvedValue({ request_id: 'r7', values: { temperature: 25 } })
  let adopt!: () => void
  const onFrame = vi.fn(() => new Promise<void>(resolve => { adopt = resolve }))
  render(<SensorReadProbe block={block} gateways={[gateway]} candidate={candidate} connection={{ gatewayId: 'gateway-1', busId: 'rs485-1', address: 7 }} onFrame={onFrame} />)
  expect(screen.queryByLabelText('采集盒子')).not.toBeInTheDocument()
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '只读试采一次' })); await Promise.resolve() })
  expect(mutate.mock.calls[0][2]).toMatchObject({ bus_id: 'rs485-1', address: 7 })
  await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
  fireEvent.click(screen.getByRole('button', { name: '核对后填入样例' }))
  expect(screen.getByRole('button', { name: '正在保留样例证据…' })).toBeDisabled()
  await act(async () => adopt())
  expect(screen.getByRole('button', { name: '已采用此样例，请保存草稿' })).toBeDisabled()
  expect(onFrame).toHaveBeenCalledWith(expect.objectContaining({ address: 7, gatewayId: 'gateway-1' }))
})

it('协议字段变化后不接受旧请求回复作为新规则样例', async () => {
  vi.useFakeTimers()
  read.mockResolvedValue({ desired_revision: 1, reported_revision: 1, payload: JSON.stringify({ buses: [{ bus_id: 'rs485-1' }] }) })
  mutate.mockResolvedValue({ request_id: 'old-request', status: 'PENDING' })
  const onFrame = vi.fn()
  const { rerender } = render(<SensorReadProbe block={block} gateways={[gateway]} candidate={candidate} onFrame={onFrame} />)
  fireEvent.change(screen.getByLabelText('采集盒子'), { target: { value: 'gateway-1' } })
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '只读试采一次' })); await Promise.resolve(); await Promise.resolve() })
  rerender(<SensorReadProbe block={{ ...block, start: 2 }} gateways={[gateway]} candidate={{ ...candidate, blocks: [{ ...block, start: 2 }] }} onFrame={onFrame} />)
  await act(async () => { await vi.advanceTimersByTimeAsync(3000) })
  expect(screen.queryByRole('button', { name: '核对后填入样例' })).not.toBeInTheDocument()
  expect(read.mock.calls.filter(call => call[0].includes('/diagnostic-reads/'))).toHaveLength(0)
  expect(onFrame).not.toHaveBeenCalled()
})
