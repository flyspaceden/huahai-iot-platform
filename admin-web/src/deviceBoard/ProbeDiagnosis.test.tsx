// 当场读一次：进来只发一次；按“哪一路 + 地址”认探头；读到、没读到、盒子没接各怎么说。
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { StrictMode } from 'react'
import type { CollectionConfig, Snapshot } from '../collectionConfig'
import ProbeDiagnosis, { type ProbeTarget } from './ProbeDiagnosis'

const api = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('../AdminPondContext', () => ({ usePondApi: () => api }))

const template = { template_id: 't1', version: 1, source_ref: '', blocks: [{ block_id: 'b', function: 3, start: 0, count: 2 }], outputs: [{ channel_key: 'do', metric_code: 41206, unit: 'mg/L', block_id: 'b', register_offset: 0, data_type: 'f32', byte_order: 'ABCD', scale: 1, offset: 0, reject_negative: false }] }
const device = (asset: string, address: number, bus = 'rs485-1', enabled = true) => ({ asset_id: asset, point_id: 'p1', bus_id: bus, modbus_address: address, interval_seconds: 60, enabled, template, channels: [{ channel_id: 'c-' + asset, channel_key: 'do', binding_revision: 1, enabled: true }] })
const bus = (bus_id: string, baudrate = 9600) => ({ bus_id, baudrate, data_bits: 8, parity: 'N', stop_bits: 1 })
const one = { node_id: 'n', buses: [bus('rs485-1')], devices: [device('a1', 1), device('a2', 2)] }
const two = { node_id: 'n', buses: [bus('rs485-1'), bus('rs485-2', 4800)], devices: [device('a2', 2), device('b2', 2, 'rs485-2')] }
const applied = { desired_revision: 3, reported_revision: 3, sync_status: 'APPLIED', node_id: 'n', binding_current: true }
const WAITED = '盒子没有回应：可能不在线，或盒子当前没在处理检查请求'

/** 盒子对这次试读的回复。 */
let answer: Record<string, unknown>
beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  answer = { status: 'FAILED', error_code: 'SENSOR_RESPONSE_TIMEOUT' }
  api.read.mockReset().mockImplementation(async () => ({ request_id: 'r1', raw_frame_hex: null, error_code: null, observed_at_ms: null, ...answer }))
  api.mutate.mockReset().mockImplementation(async (path: string) => path.endsWith('/preview') ? { values: { do: 6.5 } } : { request_id: 'r1', status: 'PENDING' })
})
afterEach(() => { vi.useRealTimers() })

const reads = () => api.mutate.mock.calls.filter(([path]) => path === '/gateways/gw-1/diagnostic-reads')
const pass = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
const ui = (config: object = one, target: ProbeTarget = { busId: 'rs485-1', address: 2 }, over: Partial<Parameters<typeof ProbeDiagnosis>[0]> = {}, snapshot: object = applied) =>
  <ProbeDiagnosis gatewayId="gw-1" target={target} sensorName="溶氧探头" config={config as unknown as CollectionConfig} snapshot={{ ...snapshot, payload: JSON.stringify(config) } as unknown as Snapshot} metrics={[{ code: '41206', name: '溶解氧' }]} {...over} />
const region = () => within(screen.getByRole('region', { name: '当场读一次：溶氧探头' }))

it('读到了：说有回应、列出数值、原始报文收着；平台上已有数据就不提断电重启', async () => {
  answer = { status: 'OK', raw_frame_hex: '020304000040d0ab12' }
  const view = render(ui())
  await pass(2200)
  expect(await region().findByText('溶解氧：6.5 mg/L')).toBeInTheDocument()
  expect(region().getByText('探头有回应')).toBeInTheDocument()
  expect(reads()[0][2]).toMatchObject({ bus_id: 'rs485-1', address: 2, function: 3, start: 0, count: 2 })
  expect(region().getByText('020304000040d0ab12').closest('details')).not.toHaveAttribute('open')
  expect(region().getByText(/断电重启/)).toBeInTheDocument()
  view.rerender(ui(one, undefined, { hasData: true }))
  expect(region().queryByText(/断电重启/)).not.toBeInTheDocument()
})

it('探头没回应：地址和波特率写这一只的；可以再读，同一台盒子在读别的时先不能点', async () => {
  const view = render(ui(two, { busId: 'rs485-2', address: 2 }))
  await pass(2200)
  const list = await region().findByRole('list', { name: '排查清单' })
  expect(reads()[0][2]).toMatchObject({ bus_id: 'rs485-2', address: 2 })
  expect(list).toHaveTextContent('地址 2 一致')
  expect(list).toHaveTextContent('这里是 4800')
  expect(document.body).not.toHaveTextContent('SENSOR_RESPONSE_TIMEOUT')
  view.rerender(ui(two, { busId: 'rs485-2', address: 2 }, { blocked: true }))
  expect(region().getByRole('button', { name: '再读一次' })).toBeDisabled()
  view.rerender(ui(two, { busId: 'rs485-2', address: 2 }))
  fireEvent.click(region().getByRole('button', { name: '再读一次' }))
  await waitFor(() => expect(reads()).toHaveLength(2))
})

it('两路都有这个地址、又不知道是哪一路：让人选，选好才读', async () => {
  render(ui(two, { address: 2 }))
  const button = await region().findByRole('button', { name: '当场读一次' })
  expect(button).toBeDisabled()
  expect(reads()).toHaveLength(0)
  fireEvent.change(region().getByLabelText('接在哪一路'), { target: { value: 'rs485-2' } })
  fireEvent.click(region().getByRole('button', { name: '当场读一次' }))
  await waitFor(() => expect(reads()).toHaveLength(1))
  expect(reads()[0][2]).toMatchObject({ bus_id: 'rs485-2', address: 2 })
})

it('开发环境重复挂载也只发一次', async () => {
  answer = { status: 'SENT' }
  render(<StrictMode>{ui()}</StrictMode>)
  await pass(200)
  expect(reads()).toHaveLength(1)
})

it.each([['盒子还没收到新设置', one, { ...applied, desired_revision: 4, sync_status: 'WAITING_DEVICE' }, /还没收到最新设置/], ['探头停用了', { ...one, devices: [device('a2', 2, 'rs485-1', false)] }, applied, /停用了/], ['设置里没有这只', { ...one, devices: [device('a1', 1)] }, applied, /没有这只探头/]])('%s：说明原因，不去读', async (_, config, snapshot, text) => {
  render(ui(config, undefined, {}, snapshot))
  expect(await region().findByText(text)).toBeInTheDocument()
  expect(api.mutate).not.toHaveBeenCalled()
})

it('后端说没人接：写盒子没有回应，按上网方式说看什么', async () => {
  answer = { status: 'EXPIRED' }
  render(ui(one, undefined, { network: 'LTE' }))
  await pass(2200)
  expect(await region().findByText(WAITED)).toBeInTheDocument()
  expect(region().getByRole('list', { name: '盒子排查清单' })).toHaveTextContent('看天线和 SIM 卡')
})

it('后端一直没结论：等过它约 1.5 分钟的过期时间才停', async () => {
  answer = { status: 'SENT' }
  const onRunning = vi.fn()
  render(ui(one, undefined, { onRunning }))
  await pass(2200)
  await pass(120_000)
  expect(region().queryByText(WAITED)).not.toBeInTheDocument()
  expect(onRunning).toHaveBeenLastCalledWith(true)
  await pass(12_000)
  expect(await region().findByText(WAITED)).toBeInTheDocument()
  expect(onRunning).toHaveBeenLastCalledWith(false)
})

it('后端说这台盒子正在读另一只：请稍等，不当报错', async () => {
  api.mutate.mockRejectedValue(Object.assign(new Error('试读未完成'), { reasonCode: 'DIAGNOSTIC_ALREADY_PENDING' }))
  render(ui())
  expect(await region().findByText('这台盒子正在检查另一只探头，稍等片刻')).toBeInTheDocument()
  expect(region().getByRole('button', { name: '再读一次' })).toBeEnabled()
})
