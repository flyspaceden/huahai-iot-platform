import { act, fireEvent, render, screen } from '@testing-library/react'
import SensorAddressMaintenance from './SensorAddressMaintenance'
import type { CollectionConfig } from './SensorConfigurationWorkspace'

const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read, mutate } }))

const configuration: CollectionConfig = {
  node_id: 'ed1-yangjiang-01',
  buses: [{ bus_id: 'rs485-1', baudrate: 9600, data_bits: 8, parity: 'N', stop_bits: 1 }],
  devices: [],
}

afterEach(() => {
  vi.useRealTimers()
  read.mockReset()
  mutate.mockReset()
})

it('only sends a reviewed address change after explicit single-probe confirmation', async () => {
  vi.useFakeTimers()
  read.mockImplementation((path: string) => Promise.resolve(path.endsWith('/address-changes') ? null : {
    request_id: 'req-1', status: 'APPLIED', new_address: 3,
    before_hex: 'fa030200019c50', write_echo_hex: 'fa06006400039d9f',
    after_hex: 'fa030200031d91', probe_hex: '030302011e0b2c',
  }))
  mutate.mockResolvedValue({ request_id: 'req-1', status: 'PENDING' })
  const onApplied = vi.fn()
  render(<SensorAddressMaintenance gatewayId="gateway-1" configuration={configuration}
    ready onApplied={onApplied} />)
  await act(async () => { await Promise.resolve() })
  const action = screen.getByRole('button', { name: '执行一次硬件改地址并核验' })
  expect(action).toBeDisabled()
  fireEvent.change(screen.getByLabelText('改后硬件地址'), { target: { value: '3' } })
  fireEvent.click(screen.getByRole('checkbox'))
  await act(async () => { fireEvent.click(action); await Promise.resolve() })
  expect(mutate).toHaveBeenCalledWith('/gateways/gateway-1/address-changes', 'POST',
    expect.objectContaining({ profile_id: 'LD758C_ID_0064_V1', old_address: 1,
      new_address: 3, isolation_confirmed: true }))
  expect(onApplied).not.toHaveBeenCalled()
  await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
  expect(screen.getByText('fa06006400039d9f')).toBeInTheDocument()
  expect(onApplied).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '用新地址新增采样配置' }))
  expect(onApplied).toHaveBeenCalledWith(3)
})

it('disables a target address already occupied by an enabled device', async () => {
  read.mockResolvedValue(null)
  const occupied = { ...configuration, devices: [{
    asset_id: 'existing', point_id: 'point', bus_id: 'rs485-1', modbus_address: 2,
    interval_seconds: 30, enabled: true, template: {
      template_id: 'existing', version: 1, source_ref: 'manual', blocks: [], outputs: [],
    }, channels: [],
  }] }
  render(<SensorAddressMaintenance gatewayId="gateway-1" configuration={occupied}
    ready onApplied={() => {}} />)
  await act(async () => { await Promise.resolve() })
  fireEvent.click(screen.getByRole('checkbox'))
  expect(screen.getByRole('button', { name: '执行一次硬件改地址并核验' })).toBeDisabled()
  expect(mutate).not.toHaveBeenCalled()
})

it('offers only the corrected LD764C current-address profile for new EC jobs', async () => {
  vi.useFakeTimers()
  read.mockResolvedValue(null)
  mutate.mockResolvedValue({ request_id: 'ec-job', status: 'PENDING' })
  render(<SensorAddressMaintenance gatewayId="gateway-1" configuration={configuration}
    ready onApplied={() => {}} />)
  await act(async () => { await Promise.resolve() })
  const selector = screen.getByLabelText('改地址规则（支持的型号）')
  expect(screen.getByRole('option', { name: /LD764C EC 变送器/ })).toHaveValue('LD764C_ID_0064_V2')
  expect(screen.queryByRole('option', { name: /LD764C_ID_0064_V1/ })).not.toBeInTheDocument()
  fireEvent.change(selector, { target: { value: 'LD764C_ID_0064_V2' } })
  fireEvent.click(screen.getByRole('checkbox'))
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '执行一次硬件改地址并核验' })); await Promise.resolve() })
  expect(mutate).toHaveBeenCalledWith('/gateways/gateway-1/address-changes', 'POST',
    expect.objectContaining({ profile_id: 'LD764C_ID_0064_V2', old_address: 1,
      new_address: 2, isolation_confirmed: true }))
})

it('restores an uncertain previous job and refuses a blind second write', async () => {
  read.mockResolvedValue({ request_id: 'old-job', status: 'UNCERTAIN', new_address: 3 })
  render(<SensorAddressMaintenance gatewayId="gateway-1" configuration={configuration}
    ready onApplied={() => {}} />)
  await act(async () => { await Promise.resolve() })
  fireEvent.change(screen.getByLabelText('改后硬件地址'), { target: { value: '4' } })
  fireEvent.click(screen.getByRole('checkbox'))
  expect(screen.getByRole('button', { name: '执行一次硬件改地址并核验' })).toBeDisabled()
  expect(screen.getByText(/保持只有目标探头接线/)).toBeInTheDocument()
  expect(mutate).not.toHaveBeenCalled()
})

it('requires old and new read-only evidence before reconciling uncertainty', async () => {
  vi.useFakeTimers()
  let reconciled = false
  read.mockImplementation((path: string) => Promise.resolve(
    path.endsWith('/address-changes')
      ? { request_id: 'address-job', status: 'UNCERTAIN', bus_id: 'rs485-1',
          old_address: 1, new_address: 3, reconciled_address: reconciled ? 3 : null }
      : path.endsWith('/old-probe')
        ? { request_id: 'old-probe', status: 'FAILED', error_code: 'SENSOR_RESPONSE_TIMEOUT' }
        : { request_id: 'new-probe', status: 'OK', raw_frame_hex: '030302011e0b2c' },
  ))
  mutate.mockImplementation((path: string, _method: string, body: Record<string, unknown>) => {
    if (path.endsWith('/reconcile')) { reconciled = true; return Promise.resolve({ status: 'UNCERTAIN' }) }
    return Promise.resolve({ request_id: body.address === 1 ? 'old-probe' : 'new-probe', status: 'PENDING' })
  })
  const onApplied = vi.fn()
  render(<SensorAddressMaintenance gatewayId="gateway-1" configuration={configuration}
    ready onApplied={onApplied} />)
  await act(async () => { await Promise.resolve() })
  fireEvent.click(screen.getByRole('checkbox'))
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: '只读核对旧地址 1' }))
    await Promise.resolve()
    await vi.advanceTimersByTimeAsync(2000)
  })
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: '只读核对新地址 3' }))
    await Promise.resolve()
    await vi.advanceTimersByTimeAsync(2000)
  })
  expect(screen.getByRole('button', { name: '提交只读证据并解除不确定状态' })).toBeEnabled()
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: '提交只读证据并解除不确定状态' }))
    await Promise.resolve()
    await Promise.resolve()
  })
  expect(mutate).toHaveBeenCalledWith(
    '/gateways/gateway-1/address-changes/address-job/reconcile', 'POST',
    { old_probe_id: 'old-probe', new_probe_id: 'new-probe', isolation_confirmed: true },
  )
  expect(screen.getByText(/目标探头当前地址为 3/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '用核对后的地址新增采样配置' }))
  expect(onApplied).toHaveBeenCalledWith(3)
})
