import {renderPond as render,testPondQuery} from './test/pondScope'
import { act, fireEvent, screen } from '@testing-library/react'
import SensorAddressMaintenance from './SensorAddressMaintenance'
import type { CollectionConfig } from './collectionConfig'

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

it('HK requires power cycling before old/new readback and never treats the echo as applied', async () => {
  vi.useFakeTimers()
  let reconciled = false
  const hkJob = {
    request_id: 'hk-job', status: 'UNCERTAIN', profile_id: 'HK_TH_ID_000A_V1',
    bus_id: 'rs485-1', old_address: 1, new_address: 4,
    error_code: 'ADDRESS_POWER_CYCLE_REQUIRED', write_echo_hex: '0106000a0004a80b',
    expires_at: new Date(Date.now() - 1000).toISOString(),
  }
  read.mockImplementation((path: string) => Promise.resolve(path.split('?')[0].endsWith('/address-changes')
    ? { ...hkJob, reconciled_address: reconciled ? 4 : null }
    : path.split('?')[0].endsWith('/old-hk-probe')
      ? { request_id: 'old-hk-probe', status: 'FAILED', error_code: 'SENSOR_RESPONSE_TIMEOUT' }
      : { request_id: 'new-hk-probe', status: 'OK', raw_frame_hex: '0403020112' }))
  mutate.mockImplementation((path: string, _method: string, body: { address?: number }) => {
    if (path.split('?')[0].endsWith('/reconcile')) { reconciled = true; return Promise.resolve({ reconciled_address: 4 }) }
    return Promise.resolve({ request_id: body.address === 1 ? 'old-hk-probe' : 'new-hk-probe' })
  })
  const onApplied = vi.fn()
  render(<SensorAddressMaintenance gatewayId="gateway-1" configuration={configuration} ready onApplied={onApplied} />)
  await act(async () => { await Promise.resolve() })
  expect(screen.getByText(/地址写入已有回显，等待重新上电核对/)).toBeInTheDocument()
  expect(screen.queryByText(/ADDRESS_POWER_CYCLE_REQUIRED/)).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '用新地址新增采样配置' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByLabelText(/我已现场确认/))
  expect(screen.getByRole('button', { name: '只读核对旧地址 1' })).toBeDisabled()
  expect(mutate).not.toHaveBeenCalled()
  fireEvent.click(screen.getByLabelText(/我已给目标汇控探头断电并重新上电/))
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: '只读核对旧地址 1' }))
    await vi.advanceTimersByTimeAsync(2000)
  })
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: '只读核对新地址 4' }))
    await vi.advanceTimersByTimeAsync(2000)
  })
  expect(onApplied).not.toHaveBeenCalled()
  expect(screen.getByText('旧地址：未收到探头回复')).toBeInTheDocument()
  expect(screen.getByText('新地址：已收到有效回复')).toBeInTheDocument()
  expect(screen.queryByText(/SENSOR_RESPONSE_TIMEOUT/)).not.toBeInTheDocument()
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: '提交只读证据并解除不确定状态' }))
    await Promise.resolve()
  })
  expect(mutate).toHaveBeenCalledWith(testPondQuery('/gateways/gateway-1/address-changes/hk-job/reconcile'), 'POST',
    { old_probe_id: 'old-hk-probe', new_probe_id: 'new-hk-probe', isolation_confirmed: true })
  expect(screen.getByText(/目标探头当前地址为 4/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '用核对后的地址新增采样配置' }))
  expect(onApplied).toHaveBeenCalledWith(4, 'rs485-1', expect.any(String))
})

it('HK readback remains disabled until the original command window has ended', async () => {
  vi.useFakeTimers()
  read.mockResolvedValue({
    request_id: 'hk-window', status: 'UNCERTAIN', profile_id: 'HK_TH_ID_000A_V1',
    bus_id: 'rs485-1', old_address: 1, new_address: 4,
    error_code: 'ADDRESS_POWER_CYCLE_REQUIRED', expires_at: new Date(Date.now() + 20000).toISOString(),
  })
  render(<SensorAddressMaintenance gatewayId="gateway-1" configuration={configuration} ready onApplied={vi.fn()} />)
  await act(async () => { await Promise.resolve() })
  fireEvent.click(screen.getByLabelText(/我已现场确认/))
  fireEvent.click(screen.getByLabelText(/我已给目标汇控探头断电并重新上电/))
  expect(screen.getByRole('button', { name: '只读核对旧地址 1' })).toBeDisabled()
  await act(async () => { await vi.advanceTimersByTimeAsync(21000) })
  expect(screen.getByRole('button', { name: '只读核对旧地址 1' })).toBeEnabled()
  expect(mutate).not.toHaveBeenCalled()
})

it('selecting HK defaults to 04 but does not write until single-probe confirmation', async () => {
  read.mockResolvedValue(null)
  render(<SensorAddressMaintenance gatewayId="gateway-1" configuration={configuration} ready onApplied={vi.fn()} />)
  await act(async () => { await Promise.resolve() })
  fireEvent.change(screen.getByLabelText('改地址规则（支持的型号）'), { target: { value: 'HK_TH_ID_000A_V1' } })
  expect(screen.getByLabelText('改后硬件地址')).toHaveValue(4)
  expect(screen.getByRole('button', { name: '写入一次地址，随后重新上电核对' })).toBeDisabled()
  expect(mutate).not.toHaveBeenCalled()
})

it('only sends a reviewed address change after explicit single-probe confirmation', async () => {
  vi.useFakeTimers()
  read.mockImplementation((path: string) => Promise.resolve(path.split('?')[0].endsWith('/address-changes') ? null : {
    request_id: 'req-1', status: 'APPLIED', new_address: 3, bus_id: 'rs485-1',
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
  expect(mutate).toHaveBeenCalledWith(testPondQuery('/gateways/gateway-1/address-changes'), 'POST',
    expect.objectContaining({ profile_id: 'LD758C_ID_0064_V1', old_address: 1,
      new_address: 3, isolation_confirmed: true }))
  expect(onApplied).not.toHaveBeenCalled()
  await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
  expect(screen.getByText('fa06006400039d9f')).toBeInTheDocument()
  expect(onApplied).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '用新地址新增采样配置' }))
  expect(onApplied).toHaveBeenCalledWith(3, 'rs485-1', expect.any(String))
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
  expect(mutate).toHaveBeenCalledWith(testPondQuery('/gateways/gateway-1/address-changes'), 'POST',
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
    path.split('?')[0].endsWith('/address-changes')
      ? { request_id: 'address-job', status: 'UNCERTAIN', bus_id: 'rs485-1',
          old_address: 1, new_address: 3, reconciled_address: reconciled ? 3 : null }
      : path.split('?')[0].endsWith('/old-probe')
        ? { request_id: 'old-probe', status: 'FAILED', error_code: 'SENSOR_RESPONSE_TIMEOUT' }
        : { request_id: 'new-probe', status: 'OK', raw_frame_hex: '030302011e0b2c' },
  ))
  mutate.mockImplementation((path: string, _method: string, body: Record<string, unknown>) => {
    if (path.split('?')[0].endsWith('/reconcile')) { reconciled = true; return Promise.resolve({ status: 'UNCERTAIN' }) }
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
    testPondQuery('/gateways/gateway-1/address-changes/address-job/reconcile'), 'POST',
    { old_probe_id: 'old-probe', new_probe_id: 'new-probe', isolation_confirmed: true },
  )
  expect(screen.getByText(/目标探头当前地址为 3/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '用核对后的地址新增采样配置' }))
  expect(onApplied).toHaveBeenCalledWith(3, 'rs485-1', expect.any(String))
})

it('两路的盒子改地址不替用户选路：上一笔失败的任务也不带出它那一路，没选不能写入', async () => {
  const two = { ...configuration, buses: [configuration.buses[0], { ...configuration.buses[0], bus_id: 'rs485-2' }] }
  read.mockResolvedValue({ request_id: 'old', status: 'FAILED', profile_id: 'LD758C_ID_0064_V1', bus_id: 'rs485-1', old_address: 1, new_address: 5 })
  mutate.mockReturnValue(new Promise(() => {}))
  render(<SensorAddressMaintenance gatewayId="gateway-1" configuration={two} ready onApplied={vi.fn()} />)
  await screen.findByText(/写入前失败/)
  const write = screen.getByRole('button', { name: '执行一次硬件改地址并核验' })
  expect(screen.getByLabelText('接在哪一路')).toHaveValue('')
  fireEvent.click(screen.getByLabelText(/我已现场确认/))
  expect(write).toBeDisabled()
  expect(screen.getByText('请选择接在哪一路')).toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('接在哪一路'), { target: { value: 'rs485-2' } })
  fireEvent.change(screen.getByLabelText('改地址规则（支持的型号）'), { target: { value: 'SOIL5_ID_07D0_V1' } })
  expect(screen.getByLabelText('接在哪一路')).toHaveValue('')
  fireEvent.change(screen.getByLabelText('接在哪一路'), { target: { value: 'rs485-2' } })
  fireEvent.click(screen.getByLabelText(/我已现场确认/))
  fireEvent.click(write)
  expect(mutate.mock.calls[0][2]).toMatchObject({ bus_id: 'rs485-2', old_address: 1 })
})

it('只有一路时不问接在哪一路', async () => {
  read.mockResolvedValue(null)
  render(<SensorAddressMaintenance gatewayId="gateway-1" configuration={configuration} ready onApplied={vi.fn()} />)
  await act(async () => { await Promise.resolve() })
  expect(screen.queryByLabelText('接在哪一路')).not.toBeInTheDocument()
  fireEvent.click(screen.getByLabelText(/我已现场确认/))
  expect(screen.getByRole('button', { name: '执行一次硬件改地址并核验' })).toBeEnabled()
})

it('换一台盒子后要重新选接在哪一路', async () => {
  const two = { ...configuration, buses: [configuration.buses[0], { ...configuration.buses[0], bus_id: 'rs485-2' }] }
  read.mockResolvedValue(null)
  const props = { configuration: two, ready: true, onApplied: vi.fn() }
  const view = render(<SensorAddressMaintenance gatewayId="gateway-1" {...props} />)
  await act(async () => { await Promise.resolve() })
  fireEvent.change(screen.getByLabelText('接在哪一路'), { target: { value: 'rs485-2' } })
  view.rerender(<SensorAddressMaintenance gatewayId="gateway-2" {...props} />)
  await act(async () => { await Promise.resolve() })
  expect(screen.getByLabelText('接在哪一路')).toHaveValue('')
})
