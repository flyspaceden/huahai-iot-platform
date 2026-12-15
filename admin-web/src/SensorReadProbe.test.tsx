import {renderPond as render,testPondQuery} from './test/pondScope'
import { act, fireEvent, screen, within } from '@testing-library/react'
import SensorReadProbe from './SensorReadProbe'
import { PermissionContext } from './PermissionContext'
import type { FunctionAccess } from './functionPermissions'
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
    path.split('?')[0].endsWith('/configuration')
      ? { desired_revision: 6, reported_revision: 6, payload: JSON.stringify({ buses: [{ bus_id: 'rs485-1' }] }) }
      : { request_id: 'req-1', status: 'OK', raw_frame_hex: frame, error_code: null, observed_at_ms: 1800000000000 },
  ))
  mutate.mockImplementation((path: string) => Promise.resolve(path.split('?')[0].endsWith('/preview')
    ? { values: { temperature: 25.8 } }
    : { request_id: 'req-1', status: 'PENDING' }))
  const onFrame = vi.fn()
  render(<SensorReadProbe block={block} gateways={[gateway]} candidate={candidate} metrics={[{
    code: '41301', name: '土壤温度', unit: '℃', version: '1', status: '生效', source: 'DEVICE',
  }]} onFrame={onFrame} />)
  fireEvent.change(screen.getByLabelText('采集盒子'), { target: { value: 'gateway-1' } })
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: '检查连接' }))
    await Promise.resolve()
    await Promise.resolve()
  })
  expect(mutate).toHaveBeenCalledWith(
    testPondQuery('/gateways/gateway-1/diagnostic-reads'), 'POST',
    expect.objectContaining({ bus_id: 'rs485-1', address: 1, function: 3, start: 0, count: 4 }),
  )
  expect(onFrame).not.toHaveBeenCalled()
  await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
  expect(screen.getByText(frame)).toBeInTheDocument()
  expect(screen.getByText('土壤温度')).toBeInTheDocument(); expect(screen.getByText(/25.8/)).toBeInTheDocument()
  expect(onFrame).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '采用这次读数' }))
  expect(onFrame).toHaveBeenCalledWith(expect.objectContaining({ raw: frame, requestId: 'req-1', gatewayId: 'gateway-1', address: 1 }))
})

it('超过单次试读上限的读取块不会提交', () => {
  render(<SensorReadProbe block={{ ...block, count: 17 }} gateways={[gateway]} candidate={candidate} onFrame={() => {}} />)
  fireEvent.change(screen.getByLabelText('采集盒子'), { target: { value: 'gateway-1' } })
  expect(screen.getByRole('button', { name: '检查连接' })).toBeDisabled()
  expect(mutate).not.toHaveBeenCalled()
})

it('uses the task gateway, bus and address without asking again; adoption feedback waits for evidence', async () => {
  vi.useFakeTimers()
  read.mockImplementation((path: string) => Promise.resolve(path.split('?')[0].endsWith('/configuration')
    ? { desired_revision: 1, reported_revision: 1, payload: JSON.stringify({ buses: [{ bus_id: 'other' }, { bus_id: 'rs485-1' }] }) }
    : { request_id: 'r7', status: 'OK', raw_frame_hex: '070306007b02bc00faaec0', observed_at_ms: 1800000000000 }))
  mutate.mockResolvedValue({ request_id: 'r7', values: { temperature: 25 } })
  let adopt!: () => void
  const onFrame = vi.fn(() => new Promise<void>(resolve => { adopt = resolve }))
  render(<SensorReadProbe block={block} gateways={[gateway]} candidate={candidate} connection={{ gatewayId: 'gateway-1', busId: 'rs485-1', address: 7 }} onFrame={onFrame} />)
  expect(screen.queryByLabelText('采集盒子')).not.toBeInTheDocument()
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '检查连接' })); await Promise.resolve() })
  expect(mutate.mock.calls[0][2]).toMatchObject({ bus_id: 'rs485-1', address: 7 })
  await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
  fireEvent.click(screen.getByRole('button', { name: '采用这次读数' }))
  expect(screen.getByRole('button', { name: '正在保留样例证据…' })).toBeDisabled()
  await act(async () => adopt())
  expect(screen.getByRole('button', { name: '已采用这次读数' })).toBeDisabled()
  expect(onFrame).toHaveBeenCalledWith(expect.objectContaining({ address: 7, gatewayId: 'gateway-1' }))
})

it('协议字段变化后不接受旧请求回复作为新规则样例', async () => {
  vi.useFakeTimers()
  read.mockResolvedValue({ desired_revision: 1, reported_revision: 1, payload: JSON.stringify({ buses: [{ bus_id: 'rs485-1' }] }) })
  mutate.mockResolvedValue({ request_id: 'old-request', status: 'PENDING' })
  const onFrame = vi.fn()
  const { rerender } = render(<SensorReadProbe block={block} gateways={[gateway]} candidate={candidate} onFrame={onFrame} />)
  fireEvent.change(screen.getByLabelText('采集盒子'), { target: { value: 'gateway-1' } })
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '检查连接' })); await Promise.resolve(); await Promise.resolve() })
  rerender(<SensorReadProbe block={{ ...block, start: 2 }} gateways={[gateway]} candidate={{ ...candidate, blocks: [{ ...block, start: 2 }] }} onFrame={onFrame} />)
  await act(async () => { await vi.advanceTimersByTimeAsync(3000) })
  expect(screen.queryByRole('button', { name: '采用这次读数' })).not.toBeInTheDocument()
  expect(read.mock.calls.filter(call => call[0].includes('/diagnostic-reads/'))).toHaveLength(0)
  expect(onFrame).not.toHaveBeenCalled()
})

it('设备试读失败显示中文检查步骤，不把原诊断码当作用户提示或改写设备结果', async () => {
  vi.useFakeTimers()
  const diagnostic = { request_id: 'req-failed', status: 'FAILED', raw_frame_hex: null, error_code: 'UNHANDLED_DEVICE_FAULT', observed_at_ms: null }
  read.mockImplementation((path: string) => Promise.resolve(path.split('?')[0].endsWith('/configuration') ? { desired_revision: 1, reported_revision: 1, payload: JSON.stringify({ buses: [{ bus_id: 'rs485-1' }] }) } : diagnostic))
  mutate.mockResolvedValue({ request_id: diagnostic.request_id, status: 'PENDING' })
  const onFrame = vi.fn()
  render(<SensorReadProbe block={block} gateways={[gateway]} candidate={candidate} onFrame={onFrame} />)
  fireEvent.change(screen.getByLabelText('采集盒子'), { target: { value: gateway.id } })
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '检查连接' })); await Promise.resolve(); await Promise.resolve() })
  await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
  expect(screen.getByRole('status')).toHaveTextContent('试读失败，请检查盒子、探头供电、接线和实际地址。')
  expect(screen.queryByText('UNHANDLED_DEVICE_FAULT')).not.toBeInTheDocument(); expect(diagnostic.error_code).toBe('UNHANDLED_DEVICE_FAULT')
  expect(onFrame).not.toHaveBeenCalled(); expect(mutate).toHaveBeenCalledTimes(1)
})

describe('盒子配置三种状态（现场：新盒子第一次加探头点“检查连接”）', () => {
  const configOf = (config: object) => (path: string) => Promise.resolve(path.split('?')[0].endsWith('/configuration') ? config
    : { request_id: 'req-ok', status: 'OK', raw_frame_hex: '01030400fa0064bbcc', error_code: null, observed_at_ms: 1800000000000 })
  const connection = { gatewayId: 'gateway-1', busId: 'rs485-1', address: 2 }
  async function check() {
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '检查连接' })); await Promise.resolve(); await Promise.resolve() })
  }

  it('目标版本 0（还没有任何采集配置）：不当错误，给中性提示并把“开始接入”作为下一步；不发起试读、不自动提交', async () => {
    read.mockImplementation(configOf({ desired_revision: 0, reported_revision: null, payload: null }))
    const onStart = vi.fn()
    render(<SensorReadProbe block={block} gateways={[gateway]} candidate={candidate} connection={connection} onStart={onStart} />)
    await check()
    const notice = screen.getByRole('status', { name: '还不能检查连接' })
    expect(notice).toHaveTextContent('这台盒子还没有任何采集配置，暂时不能单独检查连接。第一次接探头请直接点“开始接入”')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(mutate).not.toHaveBeenCalled()
    expect(onStart).not.toHaveBeenCalled()
    fireEvent.click(within(notice).getByRole('button', { name: '开始接入' }))
    expect(onStart).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('button', { name: '检查连接' })).toBeEnabled()
  })

  it('已有配置但还没同步：可读提示（不是报错）+“传感器采集配置”入口（新标签页，带基地与塘）', async () => {
    window.history.replaceState(null, '', '/?workspace=add-probe&station_id=st-1&unit_id=u-1')
    read.mockImplementation(configOf({ desired_revision: 4, reported_revision: 3, payload: JSON.stringify({ buses: [{ bus_id: 'rs485-1' }] }) }))
    // 有“传感器采集配置”页面权限才给链接
    const access = { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', 'gateway:read'], route_permissions: [
      { path: '/api/iot/admin/v1/gateways/{gateway_id}/configuration', method: 'GET', permission_code: 'gateway:read', surface: 'BACKEND' }] } as unknown as FunctionAccess
    render(<PermissionContext.Provider value={access}><SensorReadProbe block={block} gateways={[gateway]} candidate={candidate} connection={connection} onStart={vi.fn()} /></PermissionContext.Provider>)
    await check()
    const notice = screen.getByRole('status', { name: '还不能检查连接' })
    expect(notice).toHaveTextContent('盒子还没有应用当前的采集配置')
    expect(within(notice).queryByRole('button', { name: '开始接入' })).not.toBeInTheDocument()
    const link = within(notice).getByRole('link', { name: '到“传感器采集配置”查看同步状态' })
    expect(link).toHaveAttribute('target', '_blank')
    const href = new URL(link.getAttribute('href')!, 'http://x')
    expect([href.searchParams.get('workspace'), href.searchParams.get('station_id'), href.searchParams.get('unit_id')]).toEqual(['sensor-config', 'st-1', 'u-1'])
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(mutate).not.toHaveBeenCalled()
    window.history.replaceState(null, '', '/')
  })

  it('不知道有没有“传感器采集配置”页面权限时只给文字，不给链接', async () => {
    read.mockImplementation(configOf({ desired_revision: 4, reported_revision: 3, payload: JSON.stringify({ buses: [{ bus_id: 'rs485-1' }] }) }))
    render(<SensorReadProbe block={block} gateways={[gateway]} candidate={candidate} connection={connection} />)
    await check()
    const notice = screen.getByRole('status', { name: '还不能检查连接' })
    expect(within(notice).queryByRole('link')).not.toBeInTheDocument()
    expect(notice).toHaveTextContent('有采集配置权限的同事')
  })

  it('服务端认为配置还没应用（DIAGNOSTIC_DEVICE_NOT_READY）时同样给同步提示，不显示原始报错', async () => {
    read.mockImplementation(configOf({ desired_revision: 4, reported_revision: 4, payload: JSON.stringify({ buses: [{ bus_id: 'rs485-1' }] }) }))
    mutate.mockRejectedValue(Object.assign(new Error('试读未完成，请核对盒子状态或权限。'), { reasonCode: 'DIAGNOSTIC_DEVICE_NOT_READY' }))
    render(<SensorReadProbe block={block} gateways={[gateway]} candidate={candidate} connection={connection} />)
    await check()
    await act(async () => { await Promise.resolve() })
    expect(screen.getByRole('status', { name: '还不能检查连接' })).toHaveTextContent('盒子还没有应用当前的采集配置')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('盒子正在做另一次试读（DIAGNOSTIC_ALREADY_PENDING）：给大白话提示，不当报错', async () => {
    read.mockImplementation(configOf({ desired_revision: 4, reported_revision: 4, payload: JSON.stringify({ buses: [{ bus_id: 'rs485-1' }] }) }))
    mutate.mockRejectedValue(Object.assign(new Error('试读未完成，请核对盒子状态或权限。'), { reasonCode: 'DIAGNOSTIC_ALREADY_PENDING' }))
    render(<SensorReadProbe block={block} gateways={[gateway]} candidate={candidate} connection={connection} />)
    await check()
    await act(async () => { await Promise.resolve() })
    expect(screen.getByRole('status')).toHaveTextContent('这台盒子正在检查另一只探头，稍等片刻')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('已同步：照常发起试读，没有“还不能检查连接”提示', async () => {
    vi.useFakeTimers()
    read.mockImplementation(configOf({ desired_revision: 4, reported_revision: 4, payload: JSON.stringify({ buses: [{ bus_id: 'rs485-1' }] }) }))
    mutate.mockResolvedValue({ request_id: 'req-ok', status: 'PENDING' })
    render(<SensorReadProbe block={block} gateways={[gateway]} candidate={candidate} connection={connection} onStart={vi.fn()} />)
    await check()
    expect(mutate.mock.calls[0][2]).toMatchObject({ bus_id: 'rs485-1', address: 2 })
    await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
    expect(screen.getByText('探头有回复，请核对读数。')).toBeInTheDocument()
    expect(screen.queryByRole('status', { name: '还不能检查连接' })).not.toBeInTheDocument()
  })
})

it('没有带是哪一路、盒子有两路：先让用户选，选好才能检查', async () => {
  read.mockResolvedValue({ desired_revision: 1, reported_revision: 1, payload: JSON.stringify({ buses: [{ bus_id: 'rs485-1' }, { bus_id: 'rs485-2' }] }) })
  mutate.mockReturnValue(new Promise(() => {}))
  render(<SensorReadProbe block={block} gateways={[gateway]} candidate={candidate} onFrame={() => {}} />)
  fireEvent.change(screen.getByLabelText('采集盒子'), { target: { value: 'gateway-1' } })
  const port = await screen.findByLabelText('接在哪一路')
  expect(port).toHaveValue('')
  expect(screen.getByRole('button', { name: '检查连接' })).toBeDisabled()
  fireEvent.change(port, { target: { value: 'rs485-2' } })
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '检查连接' })) })
  expect(mutate.mock.calls[0][2]).toMatchObject({ bus_id: 'rs485-2', address: 1 })
})

it.each([
  ['加探头带来的那一路', ['rs485-1', 'rs485-2'], { gatewayId: 'gateway-1', busId: 'rs485-2', address: 1, busCount: 2 }, 'rs485-2'],
  ['只有一路的盒子', ['rs485'], undefined, 'rs485'],
  ['两路的盒子里选的那一路', ['rs485-1', 'rs485-2'], undefined, 'rs485-2'],
])('采用读数时带上实际读的那一路：%s', async (_, buses, connection, expected) => {
  vi.useFakeTimers()
  read.mockImplementation((path: string) => Promise.resolve(path.split('?')[0].endsWith('/configuration')
    ? { desired_revision: 1, reported_revision: 1, payload: JSON.stringify({ buses: buses.map(bus_id => ({ bus_id })) }) }
    : { request_id: 'req-1', status: 'OK', raw_frame_hex: '05030803e80117006800331ce7', error_code: null, observed_at_ms: 1 }))
  mutate.mockImplementation((path: string) => Promise.resolve(path.split('?')[0].endsWith('/preview') ? { values: { temperature: 25.8 } } : { request_id: 'req-1', status: 'PENDING' }))
  const onFrame = vi.fn()
  render(<SensorReadProbe block={block} gateways={[gateway]} candidate={candidate} connection={connection} onFrame={onFrame} />)
  if (!connection) await act(async () => { fireEvent.change(screen.getByLabelText('采集盒子'), { target: { value: 'gateway-1' } }) })
  if (!connection && buses.length > 1) fireEvent.change(screen.getByLabelText('接在哪一路'), { target: { value: expected } })
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '检查连接' })) })
  await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
  fireEvent.click(screen.getByRole('button', { name: '采用这次读数' }))
  expect(mutate.mock.calls[0][2]).toMatchObject({ bus_id: expected })
  expect(onFrame).toHaveBeenCalledWith(expect.objectContaining({ busId: expected }))
})
