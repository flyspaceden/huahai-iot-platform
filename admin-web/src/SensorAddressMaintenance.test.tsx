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

const at = (profile: string, newAddress: number, busId = 'rs485-1') => ({ preset: { profile, busId, oldAddress: 1, newAddress } })
const PH = 'LD758C_ID_0064_V1', HK = 'HK_TH_ID_000A_V1'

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
  render(<SensorAddressMaintenance gatewayId="gateway-1" configuration={configuration} ready onApplied={onApplied} {...at(HK, 4)} />)
  await act(async () => { await Promise.resolve() })
  expect(screen.getByText('可能已经改了，核对好以前不要再改。')).toBeInTheDocument()
  expect(screen.queryByText(/ADDRESS_POWER_CYCLE_REQUIRED/)).not.toBeInTheDocument()
  fireEvent.click(screen.getByLabelText(/我已现场确认/))
  expect(screen.getByRole('button', { name: '读旧地址 1' })).toBeDisabled()
  expect(mutate).not.toHaveBeenCalled()
  fireEvent.click(screen.getByLabelText(/已经断电再通电/))
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: '读旧地址 1' }))
    await vi.advanceTimersByTimeAsync(2000)
  })
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: '读新地址 4' }))
    await vi.advanceTimersByTimeAsync(2000)
  })
  expect(onApplied).not.toHaveBeenCalled()
  expect(screen.getByText('旧地址：没有回应')).toBeInTheDocument()
  expect(screen.getByText('新地址：读通了')).toBeInTheDocument()
  expect(screen.queryByText(/SENSOR_RESPONSE_TIMEOUT/)).not.toBeInTheDocument()
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: '确认核对结果' }))
    await Promise.resolve()
  })
  expect(mutate).toHaveBeenCalledWith(testPondQuery('/gateways/gateway-1/address-changes/hk-job/reconcile'), 'POST',
    { old_probe_id: 'old-hk-probe', new_probe_id: 'new-hk-probe', isolation_confirmed: true })
  expect(screen.getByText('核对好了，探头现在是地址 4。')).toBeInTheDocument()
  expect(onApplied).toHaveBeenCalledWith(4, 'rs485-1', expect.any(String))
})

it('HK readback remains disabled until the original command window has ended', async () => {
  vi.useFakeTimers()
  read.mockResolvedValue({
    request_id: 'hk-window', status: 'UNCERTAIN', profile_id: 'HK_TH_ID_000A_V1',
    bus_id: 'rs485-1', old_address: 1, new_address: 4,
    error_code: 'ADDRESS_POWER_CYCLE_REQUIRED', expires_at: new Date(Date.now() + 20000).toISOString(),
  })
  render(<SensorAddressMaintenance gatewayId="gateway-1" configuration={configuration} ready onApplied={vi.fn()} {...at(HK, 4)} />)
  await act(async () => { await Promise.resolve() })
  fireEvent.click(screen.getByLabelText(/我已现场确认/))
  fireEvent.click(screen.getByLabelText(/已经断电再通电/))
  expect(screen.getByRole('button', { name: '读旧地址 1' })).toBeDisabled()
  await act(async () => { await vi.advanceTimersByTimeAsync(21000) })
  expect(screen.getByRole('button', { name: '读旧地址 1' })).toBeEnabled()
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
    ready onApplied={onApplied} {...at(PH, 3)} />)
  await act(async () => { await Promise.resolve() })
  const action = screen.getByRole('button', { name: '改地址' })
  expect(action).toBeDisabled()
  fireEvent.click(screen.getByRole('checkbox'))
  await act(async () => { fireEvent.click(action); await Promise.resolve() })
  expect(mutate).toHaveBeenCalledWith(testPondQuery('/gateways/gateway-1/address-changes'), 'POST',
    expect.objectContaining({ profile_id: 'LD758C_ID_0064_V1', old_address: 1,
      new_address: 3, isolation_confirmed: true }))
  expect(onApplied).not.toHaveBeenCalled()
  await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
  expect(screen.getByText('fa06006400039d9f').closest('details')).not.toHaveAttribute('open')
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
    ready onApplied={() => {}} {...at(PH, 2)} />)
  await act(async () => { await Promise.resolve() })
  fireEvent.click(screen.getByRole('checkbox'))
  expect(screen.getByRole('button', { name: '改地址' })).toBeDisabled()
  expect(mutate).not.toHaveBeenCalled()
})

it('restores an uncertain previous job and refuses a blind second write', async () => {
  read.mockResolvedValue({ request_id: 'old-job', status: 'UNCERTAIN', new_address: 3 })
  render(<SensorAddressMaintenance gatewayId="gateway-1" configuration={configuration}
    ready onApplied={() => {}} {...at(PH, 2)} />)
  await act(async () => { await Promise.resolve() })
  fireEvent.click(screen.getByRole('checkbox'))
  expect(screen.getByRole('button', { name: '改地址' })).toBeDisabled()
  expect(screen.getByText(/把两个地址各读一次/)).toBeInTheDocument()
  expect(mutate).not.toHaveBeenCalled()
})

it('requires old and new read-only evidence before reconciling uncertainty', async () => {
  vi.useFakeTimers()
  let reconciled = false
  read.mockImplementation((path: string) => Promise.resolve(
    path.split('?')[0].endsWith('/address-changes')
      ? { request_id: 'address-job', status: 'UNCERTAIN', bus_id: 'rs485-1', profile_id: PH,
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
    ready onApplied={onApplied} {...at(PH, 3)} />)
  await act(async () => { await Promise.resolve() })
  fireEvent.click(screen.getByRole('checkbox'))
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: '读旧地址 1' }))
    await Promise.resolve()
    await vi.advanceTimersByTimeAsync(2000)
  })
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: '读新地址 3' }))
    await Promise.resolve()
    await vi.advanceTimersByTimeAsync(2000)
  })
  expect(screen.getByRole('button', { name: '确认核对结果' })).toBeEnabled()
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: '确认核对结果' }))
    await Promise.resolve()
    await Promise.resolve()
  })
  expect(mutate).toHaveBeenCalledWith(
    testPondQuery('/gateways/gateway-1/address-changes/address-job/reconcile'), 'POST',
    { old_probe_id: 'old-probe', new_probe_id: 'new-probe', isolation_confirmed: true },
  )
  expect(screen.getByText('核对好了，探头现在是地址 3。')).toBeInTheDocument()
  expect(onApplied).toHaveBeenCalledWith(3, 'rs485-1', expect.any(String))
})

it('两路的盒子写明是第几路，写到定好的那一路', async () => {
  const two = { ...configuration, buses: [configuration.buses[0], { ...configuration.buses[0], bus_id: 'rs485-2' }] }
  read.mockResolvedValue(null)
  mutate.mockReturnValue(new Promise(() => {}))
  render(<SensorAddressMaintenance gatewayId="gateway-1" configuration={two} ready onApplied={vi.fn()} {...at(PH, 3, 'rs485-2')} />)
  await act(async () => { await Promise.resolve() })
  expect(screen.getByLabelText('接在哪一路')).toHaveValue('第 2 路')
  fireEvent.click(screen.getByRole('checkbox'))
  fireEvent.click(screen.getByRole('button', { name: '改地址' }))
  expect(mutate.mock.calls[0][2]).toMatchObject({ bus_id: 'rs485-2', old_address: 1, new_address: 3 })
})
