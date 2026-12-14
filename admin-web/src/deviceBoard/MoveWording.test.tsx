import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { FarmClient } from '../api/farm'
import { pondContextError } from '../AdminPondContext'
import BoxMoveDialog from './BoxMoveDialog'
import SensorMoveDialog from './SensorMoveDialog'
import type { Device } from './api'

const device = (over: Partial<Device>): Device => ({
  kind: 'GATEWAY', kind_label: '盒子', device_id: 'g1', gateway_id: 'g1', name: '1 号盒子', unit_id: 'p1', unit_name: '1 号塘', station_id: 's1', installed: true,
  last_data_at: null, data_status: 'ONLINE' as Device['data_status'], data_status_label: '在线', needs_review: false, open_orders: 0, can_move: true, expected: null, ...over,
})

it('塘口/地块错误文字和挪盒子的次要文字按单元类型说“塘”或“地块”', () => {
  const denied = { reasonCode: 'SCOPE_FORBIDDEN' }
  expect(pondContextError(denied)).toBe('当前塘口或设备已无权访问，请重新选择')
  expect(pondContextError(denied, 'FIELD')).toBe('当前地块或设备已无权访问，请重新选择')
  expect(pondContextError({ reasonCode: 'COLLECTION_TARGET_INACTIVE' }, 'FIELD')).toBe('该地块已停用，可查看历史，不能新增或修改设备')

  const probe = device({ kind: 'SENSOR', kind_label: '探头', device_id: 'x1', name: '溶氧探头' })
  render(<BoxMoveDialog client={{} as FarmClient} org="org" device={device({})} items={[probe]} canSync onClose={() => {}} onDone={() => {}}
    units={[{ unit_id: 'p1', name: '1 号塘', station_id: 's1', unit_type: 'POND' }, { unit_id: 'f1', name: '荔枝一区', station_id: 's1', unit_type: 'FIELD' }]} />)
  expect(screen.getByText('原塘没有别的盒子，探头只能跟着盒子走')).toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('搬到哪口塘或哪块地'), { target: { value: 'f1' } })
  expect(screen.getByText('这些探头会跟着盒子一起换到新地块')).toBeInTheDocument()
  expect(screen.getByText('这里只登记盒子已经搬到新地块，不会远程改设备配置。')).toBeInTheDocument()
})

describe('换到有两路 485 的盒子：不预选接在哪一路', () => {
  const buses = [{ bus_id: 'rs485-1' }, { bus_id: 'rs485-2' }]
  const probe = device({ kind: 'SENSOR', kind_label: '探头', device_id: 'x1', name: '溶氧探头', address: 1, bus_id: 'rs485-2' })
  const box = (gateway_id: string, unit_id: string, ports = buses) => ({ gateway_id, name: gateway_id, version: 1, config_revision: 2, buses: ports, current_deployment: { unit_id } })
  const options = {
    kind: 'TRANSFER', source_id: 'x1', expected: [], source: { config_revision: 1, current_installation: { gateway_id: 'g1' } },
    units: [{ unit_id: 'p2', station_id: 's1', station_name: '', name: '2 号塘', code: '' }],
    gateways: [box('g2', 'p1'), box('g3', 'p2'), box('g4', 'p2'), box('g5', 'p2', [{ bus_id: 'rs485' }]), box('g6', 'p2', []), box('g7', 'p1', [])],
  }
  const client = () => {
    const request = vi.fn(async (path: string, _method?: string, _body?: unknown): Promise<unknown> => path.includes('/options') ? options : { change_id: 'c', review_status: 'EXEMPT', configuration_plan: null })
    return { request, value: { request, organizationPath: (_org: string, path: string) => path } as unknown as FarmClient }
  }
  const port = () => screen.getByLabelText(/^接在哪一路/) as HTMLSelectElement

  it('探头换盒子：换一台盒子要重选；没选时提示，不提交', async () => {
    const c = client()
    render(<SensorMoveDialog client={c.value} org="org" device={probe} onClose={() => {}} onDone={() => {}} />)
    fireEvent.change(await screen.findByLabelText(/^换到哪口塘/), { target: { value: 'p2' } })
    const choose = (id: string) => fireEvent.change(screen.getByLabelText(/^接到哪个盒子/), { target: { value: id } })
    choose('g3')
    expect(port()).toHaveValue('')
    expect([...port().options].map(o => o.textContent).slice(1)).toEqual(['485 第 1 路（A1/B1）', '485 第 2 路（A2/B2）'])
    fireEvent.click(screen.getByRole('button', { name: '确认换塘' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('请选择接在哪一路')
    fireEvent.change(port(), { target: { value: 'rs485-2' } })
    choose('g4')
    expect(port()).toHaveValue('')
    choose('g5')
    expect(screen.queryByLabelText(/^接在哪一路/)).not.toBeInTheDocument()
    choose('g3')
    fireEvent.change(port(), { target: { value: 'rs485-1' } })
    expect(c.request.mock.calls.filter(call => call[1] === 'POST')).toHaveLength(0)
    fireEvent.click(screen.getByRole('button', { name: '确认换塘' }))
    await waitFor(() => expect(c.request.mock.calls.find(call => call[1] === 'POST')?.[2]).toMatchObject({ target_gateway_id: 'g3', target_bus_id: 'rs485-1', target_modbus_address: 1 }))
  })

  it('盒子换塘：留在原塘的探头同样要选', async () => {
    const c = client()
    render(<BoxMoveDialog client={c.value} org="org" device={device({})} items={[probe, device({ device_id: 'g2', gateway_id: 'g2', name: '2 号盒子' })]} canSync onClose={() => {}} onDone={() => {}}
      units={[{ unit_id: 'p1', name: '1 号塘', station_id: 's1' }, { unit_id: 'p2', name: '2 号塘', station_id: 's1' }]} />)
    fireEvent.change(screen.getByLabelText('搬到哪口塘或哪块地'), { target: { value: 'p2' } })
    fireEvent.click(screen.getByRole('checkbox', { name: /溶氧探头/ }))
    expect(await screen.findByLabelText(/^接在哪一路/)).toHaveValue('')
    fireEvent.click(screen.getByRole('button', { name: '确认换塘' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('接在哪一路')
    expect(c.request.mock.calls.filter(call => call[1] === 'POST')).toHaveLength(0)
  })

  it('目标盒子还没有采集配置：照实说怎么办，不提交', async () => {
    const c = client()
    const view = render(<SensorMoveDialog client={c.value} org="org" device={probe} onClose={() => {}} onDone={() => {}} />)
    fireEvent.change(await screen.findByLabelText(/^换到哪口塘/), { target: { value: 'p2' } })
    fireEvent.change(screen.getByLabelText(/^接到哪个盒子/), { target: { value: 'g6' } })
    fireEvent.click(screen.getByRole('button', { name: '确认换塘' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('还没有采集配置')
    expect(screen.getByRole('alert')).toHaveTextContent('设置总线通信参数')
    view.unmount()
    render(<BoxMoveDialog client={c.value} org="org" device={device({})} items={[probe, device({ device_id: 'g7', gateway_id: 'g7', name: '7 号盒子' })]} canSync onClose={() => {}} onDone={() => {}}
      units={[{ unit_id: 'p1', name: '1 号塘', station_id: 's1' }, { unit_id: 'p2', name: '2 号塘', station_id: 's1' }]} />)
    fireEvent.change(screen.getByLabelText('搬到哪口塘或哪块地'), { target: { value: 'p2' } })
    fireEvent.click(screen.getByRole('checkbox', { name: /溶氧探头/ }))
    await waitFor(() => expect(c.request.mock.calls.filter(call => call[0].includes('/options'))).toHaveLength(2))
    fireEvent.click(screen.getByRole('button', { name: '确认换塘' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('还没有采集配置')
    expect(c.request.mock.calls.filter(call => call[1] === 'POST')).toHaveLength(0)
  })
})
