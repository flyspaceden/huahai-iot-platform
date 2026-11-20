import { readFileSync } from 'node:fs'
import { deviceName, deviceTitle } from './api'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { FarmClient, FarmRequestError } from '../api/farm'
import DeviceBoardWorkspace from './DeviceBoardWorkspace'
import type { ReactElement } from 'react'
import { PermissionContext } from '../PermissionContext'
import type { AuthenticatedUser } from '../types'
import type { FunctionAccess } from '../functionPermissions'

// 加探头引导（另有完整测试）：这里只看设备中心带进去的盒子与模式
vi.mock('./AddProbeGuide', () => ({ default: ({ preset, onExit }: { preset?: { mode: string; gatewayId: string; unitId: string; stationId: string }; onExit?: () => void }) => (
  <section aria-label="加探头"><p>{preset ? `预设：${preset.mode}·${preset.stationId}·${preset.unitId}·${preset.gatewayId}` : '从选塘开始'}</p><button type="button" onClick={onExit}>返回设备中心</button></section>
) }))

const device = (over: Record<string, unknown>) => ({
  kind: 'GATEWAY', kind_label: '盒子', device_id: 'g1', gateway_id: 'g1', name: '1号盒', unit_id: 'u1', unit_name: '1号塘',
  station_id: 's1', installed: true, last_data_at: '2026-11-18T03:00:00Z', data_status: 'NORMAL', data_status_label: '正常',
  needs_review: false, open_orders: 0, can_move: true, expected: [{ kind: 'GATEWAY', id: 'g1', version: 1 }], ...over,
})
const board = {
  items: [
    device({ device_id: 'g2', gateway_id: 'g2', name: '2号盒', data_status: 'OFFLINE', data_status_label: '离线' }),
    device({}),
  ],
  summary: { NORMAL: 1, DELAYED: 0, OFFLINE: 1, NO_DATA: 0, NOT_INSTALLED: 0, open_orders: 0 },
  status_labels: {},
}
const order = { order_id: 'o1', device_kind: 'GATEWAY', device_id: 'g2', unit_id: 'u1', title: '不亮灯', detail: null, status: 'OPEN',
  status_label: '待处理', resolution: null, resolution_label: null, resolution_note: null, created_at: '2026-11-18T03:00:00Z', closed_at: null, version: 1 }

function mount(orders: unknown[] = [], permissions = ['collection.read', 'collection.deploy'], ui: ReactElement = <DeviceBoardWorkspace />) {
  const calls: Array<[string, string, unknown]> = []
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string, method = 'GET', body?: unknown) => {
    calls.push([path, method, body])
    if (path.startsWith('/me/companies')) return { items: [{ organization_id: 'o', name: '华海' }], has_more: false, next_cursor: null }
    if (path.endsWith('/bootstrap')) return { member: { permissions }, units: [{ unit_id: 'u1', name: '1号塘' }, { unit_id: 'u2', name: '2号塘' }], stations: [] }
    if (path.endsWith('/device-board')) return board
    if (path.includes('/device-work-orders?')) return { items: orders }
    return { order_id: 'new', version: 2 }
  })
  vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
  render(ui)
  return calls
}

afterEach(() => vi.restoreAllMocks())

it('有问题的设备排在前面，并显示概况', async () => {
  mount()
  const rows = await screen.findAllByRole('listitem')
  expect(rows[0]).toHaveTextContent('2号盒')
  expect(within(rows[0]).getByText('离线')).toBeInTheDocument()
  // 概况改为数字指标块：标签“离线”，大数字 1
  expect(within(screen.getByRole('group', { name: '离线' })).getByText('1')).toBeInTheDocument()
})

it('报修只需写一句哪里不对', async () => {
  const calls = mount()
  const rows = await screen.findAllByRole('listitem')
  fireEvent.click(within(rows[0]).getByRole('button', { name: '报修' }))
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('请写一句哪里不对')
  fireEvent.change(screen.getByLabelText('哪里不对'), { target: { value: '盒子不亮灯' } })
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('已报修：2号盒'))
  const post = calls.find(([path, method]) => method === 'POST' && path.endsWith('/device-work-orders'))
  expect(post?.[2]).toMatchObject({ device_kind: 'GATEWAY', device_id: 'g2', title: '盒子不亮灯' })
})

it('维修单完成时选择处理结果，并带版本号', async () => {
  const calls = mount([order])
  fireEvent.click(await screen.findByRole('tab', { name: '维修单（1）' }))
  fireEvent.click(screen.getByRole('button', { name: '完成维修' }))
  fireEvent.click(screen.getByLabelText('换了新设备'))
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('维修已完成'))
  const post = calls.find(([path]) => path.endsWith('/device-work-orders/o1/updates'))
  expect(post?.[2]).toMatchObject({ action: 'COMPLETE', resolution: 'REPLACED', expected_version: 1 })
})

it('没有维修权限时不显示开始/完成按钮', async () => {
  mount([order], ['collection.read'])
  fireEvent.click(await screen.findByRole('tab', { name: '维修单（1）' }))
  expect(screen.queryByRole('button', { name: '完成维修' })).not.toBeInTheDocument()
})

it('探头名不显示原始 UUID：名称 > 后端给的型号与地址 > 探头 #短编号，名称以“探头”开头时不重复前缀', () => {
  const uuid = '7f3c2a10-1b2c-4d5e-8f90-a1b2c3d4e5f6'
  expect(deviceTitle({ kind_label: '探头', device_id: uuid, name: '东区溶氧探头' })).toBe('探头 · 东区溶氧探头')
  expect(deviceTitle({ kind_label: '探头', device_id: uuid, name: 'RS485溶氧 · 地址3' })).toBe('探头 · RS485溶氧 · 地址3')
  expect(deviceTitle({ kind_label: '探头', device_id: uuid, name: '探头 · 地址3' })).toBe('探头 · 地址3')
  expect(deviceTitle({ kind_label: '探头', device_id: uuid, name: uuid })).toBe('探头 #7f3c2a')
  expect(deviceTitle({ kind_label: '探头', device_id: uuid, name: '' })).toBe('探头 #7f3c2a')
  expect(deviceName({ kind_label: '盒子', device_id: 'g1', name: '1号盒' })).toBe('1号盒')
})

it('设备名换行显示不省略；窄屏时操作按钮换到名称下方', () => {
  const css = readFileSync('src/deviceBoard/deviceBoard.css', 'utf8')
  expect(css).toMatch(/\.device-rows \.device-row__name \{[^}]*overflow-wrap: anywhere/)
  expect(css).toMatch(/@media \(max-width: 1100px\) \{[\s\S]*\.device-rows \.board-row__actions \{ grid-column: 1 \/ -1; \}/)
})

describe('安装新盒子入口（向导）', () => {
  const installer = { userId: 'u-1', displayName: '安装员', roles: ['STATION_OPERATOR'] } as unknown as AuthenticatedUser
  afterEach(() => window.history.replaceState(null, '', '/'))

  it('有新增盒子权限时页头有“安装新盒子”，空列表提示也指向它；点开显示向导，返回后回到设备列表', async () => {
    mount([], undefined, <DeviceBoardWorkspace user={installer} />)
    const open = await screen.findByRole('button', { name: '加盒子' })
    fireEvent.click(open)
    expect(await screen.findByRole('region', { name: '加盒子' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '返回设备中心' }))
    expect(await screen.findByRole('heading', { name: '设备中心' })).toBeInTheDocument()
  })

  it('地址带 install=1（旧“新增网关接入”入口）时直接打开向导', async () => {
    window.history.replaceState(null, '', '/?workspace=devices&install=1')
    mount([], undefined, <DeviceBoardWorkspace user={installer} />)
    expect(await screen.findByRole('region', { name: '加盒子' })).toBeInTheDocument()
  })

  it('没有登录账号信息或没有新增盒子权限时不显示入口', async () => {
    mount()
    await screen.findByRole('heading', { name: '设备中心' })
    expect(screen.queryByRole('button', { name: '加盒子' })).not.toBeInTheDocument()
    const denied = { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access'], route_permissions: [{ path: '/api/iot/admin/v1/overview', method: 'GET', permission_code: 'overview:read', surface: 'BACKEND' }] } as unknown as FunctionAccess
    mount([], undefined, <PermissionContext.Provider value={denied}><DeviceBoardWorkspace user={installer} /></PermissionContext.Provider>)
    await waitFor(() => expect(screen.getAllByRole('heading', { name: '设备中心' })).toHaveLength(2))
    expect(screen.queryByRole('button', { name: '加盒子' })).not.toBeInTheDocument()
  })
})

describe('加盒子 / 加探头 与行上的快捷入口、探头换塘', () => {
  const installer = { userId: 'u-1', displayName: '安装员', roles: ['STATION_OPERATOR'] } as unknown as AuthenticatedUser
  afterEach(() => window.history.replaceState(null, '', '/'))
  const sensor = (over: Record<string, unknown>) => device({ kind: 'SENSOR', kind_label: '探头', device_id: 's1', gateway_id: 'g1', name: '溶氧探头', can_move: false, expected: [{ kind: 'SENSOR', id: 's1', version: 2 }, { kind: 'GATEWAY', id: 'g1', version: 5 }], ...over })
  function mountBoard(items: unknown[], handler: (path: string, method: string, body: unknown) => unknown = () => undefined) {
    const calls: Array<[string, string, unknown]> = []
    vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string, method = 'GET', body?: unknown) => {
      calls.push([path, method, body])
      const custom = handler(path, method, body)
      if (custom instanceof Error) throw custom
      if (custom !== undefined) return custom
      if (path.startsWith('/me/companies')) return { items: [{ organization_id: 'o', name: '华海' }], has_more: false, next_cursor: null }
      if (path.endsWith('/bootstrap')) return { member: { permissions: ['collection.read', 'collection.deploy'] }, units: [{ unit_id: 'u1', name: '1号塘' }, { unit_id: 'u2', name: '2号塘' }], stations: [] }
      if (path.endsWith('/device-board')) return { ...board, items }
      if (path.includes('/device-work-orders?')) return { items: [] }
      return {}
    })
    vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
    render(<DeviceBoardWorkspace user={installer} />)
    return calls
  }

  it('页头两个并列主按钮：加盒子、加探头；加探头从选塘开始', async () => {
    mountBoard([device({})])
    const header = (await screen.findByRole('heading', { name: '设备中心' })).closest('header') as HTMLElement
    expect(within(header).getByRole('button', { name: '加盒子' })).toHaveClass('ds-btn--primary')
    expect(within(header).getByRole('button', { name: '加探头' })).toHaveClass('ds-btn--primary')
    fireEvent.click(within(header).getByRole('button', { name: '加探头' }))
    expect(await screen.findByText('从选塘开始')).toBeInTheDocument()
  })

  it('盒子行“加探头”带上这台盒子；没有探头的盒子行上提示；探头从未收到数据时“查看为什么没数据”', async () => {
    mountBoard([device({}), device({ device_id: 'g2', gateway_id: 'g2', name: '2号盒' }), sensor({ data_status: 'NO_DATA', data_status_label: '从未收到数据' })])
    const rows = within(await screen.findByRole('list', { name: '设备列表' })).getAllByRole('listitem')
    const box2 = rows.find(li => li.textContent?.includes('2号盒'))!
    expect(box2).toHaveTextContent('还没有探头')
    const box1 = rows.find(li => li.textContent?.includes('1号盒'))!
    expect(box1).not.toHaveTextContent('还没有探头')
    fireEvent.click(within(box1).getByRole('button', { name: /^加探头：/ }))
    expect(await screen.findByText('预设：probes·s1·u1·g1')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '返回设备中心' }))
    const probeRow = within(await screen.findByRole('list', { name: '设备列表' })).getAllByRole('listitem').find(li => li.textContent?.includes('溶氧探头'))!
    fireEvent.click(within(probeRow).getByRole('button', { name: /^查看为什么没数据：/ }))
    expect(await screen.findByText('预设：check·s1·u1·g1')).toBeInTheDocument()
  })

  it('探头换塘：只列同一基地的其他塘和目标塘里的盒子，单总线自动选，提交 TRANSFER 后更新两个盒子的采集配置', async () => {
    const options = {
      kind: 'TRANSFER', source_id: 's1', expected: [{ kind: 'SENSOR', id: 's1', version: 2 }, { kind: 'GATEWAY', id: 'g1', version: 5 }],
      source: { config_revision: 7, current_installation: { gateway_id: 'g1' } },
      units: [{ unit_id: 'u1', station_id: 's1', station_name: '永兴', name: '1号塘', code: '1' }, { unit_id: 'u2', station_id: 's1', station_name: '永兴', name: '2号塘', code: '2' }, { unit_id: 'u9', station_id: 's9', station_name: '别的基地', name: '外基地塘', code: '9' }],
      gateways: [{ gateway_id: 'g1', name: '1号盒', version: 5, config_revision: 7, buses: [{ bus_id: 'rs485-1' }], current_deployment: { unit_id: 'u1' } },
        { gateway_id: 'g3', name: '2号塘盒子', version: 3, config_revision: 4, buses: [{ bus_id: 'rs485-1' }], current_deployment: { unit_id: 'u2' } }],
    }
    const plan = { change_id: 'ch-1', source: { gateway_id: 'g1', expected_config_revision: 7, plan_hash: 'a'.repeat(64), requires_point_creation: false }, target: { gateway_id: 'g3', expected_config_revision: 4, plan_hash: 'b'.repeat(64), requires_point_creation: false } }
    const calls = mountBoard([device({}), sensor({})], (path, method) => {
      if (path.includes('/collection/options?')) return options
      if (method === 'POST' && path.endsWith('/transfers')) return { change_id: 'ch-1', review_status: 'EXEMPT', configuration_plan: { already_configured: false, target_gateway_id: 'g3' } }
      if (method === 'GET' && path.endsWith('/configuration-plan')) return plan
      if (method === 'POST' && path.endsWith('/imports')) return { receipt_id: 'r' }
      return undefined
    })
    const probeRow = within(await screen.findByRole('list', { name: '设备列表' })).getAllByRole('listitem').find(li => li.textContent?.includes('溶氧探头'))!
    fireEvent.click(within(probeRow).getByRole('button', { name: /^换塘：/ }))
    const dialog = await screen.findByRole('dialog', { name: /换塘/ })
    const unitSelect = await within(dialog).findByLabelText(/^换到哪口塘/)
    expect(within(unitSelect).queryByRole('option', { name: '外基地塘' })).not.toBeInTheDocument()
    expect(within(unitSelect).queryByRole('option', { name: '1号塘' })).not.toBeInTheDocument()
    fireEvent.change(unitSelect, { target: { value: 'u2' } })
    expect(within(dialog).getByLabelText(/^接到哪个盒子/)).toHaveValue('g3')
    expect(within(dialog).queryByLabelText(/^接在哪条总线/)).not.toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: '确认换塘' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('请填写探头地址')
    fireEvent.change(within(dialog).getByLabelText(/^探头地址/), { target: { value: '3' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '确认换塘' }))
    await screen.findByText(/换塘已登记/)
    const transfer = calls.find(([path, method]) => method === 'POST' && path.endsWith('/transfers'))!
    expect(transfer[0]).toBe('/organizations/o/collection/sensor-assets/s1/transfers')
    expect(transfer[2]).toMatchObject({ target_gateway_id: 'g3', target_bus_id: 'rs485-1', target_modbus_address: 3, source_config_revision: 7, target_config_revision: 4, reason: '设备中心换塘',
      expected: [{ kind: 'SENSOR', id: 's1', version: 2 }, { kind: 'GATEWAY', id: 'g1', version: 5 }, { kind: 'GATEWAY', id: 'g3', version: 3 }] })
    fireEvent.click(screen.getByRole('button', { name: '更新采集配置' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('采集配置已更新'))
    const imports = calls.filter(([path, method]) => method === 'POST' && path.endsWith('/imports')).map(([, , body]) => (body as { side: string }).side)
    expect(imports).toEqual(['SOURCE', 'TARGET'])
  })

  it('探头换塘：目标塘没有盒子时提示先加盒子；接口错误码给出可读说明', async () => {
    const options = { kind: 'TRANSFER', source_id: 's1', expected: [{ kind: 'SENSOR', id: 's1', version: 2 }], source: { config_revision: 7, current_installation: { gateway_id: 'g1' } },
      units: [{ unit_id: 'u2', station_id: 's1', station_name: '永兴', name: '2号塘', code: '2' }, { unit_id: 'u3', station_id: 's1', station_name: '永兴', name: '3号塘', code: '3' }],
      gateways: [{ gateway_id: 'g3', name: '2号塘盒子', version: 3, config_revision: 4, buses: [{ bus_id: 'rs485-1' }], current_deployment: { unit_id: 'u2' } }] }
    mountBoard([sensor({})], (path, method) => {
      if (path.includes('/collection/options?')) return options
      if (method === 'POST' && path.endsWith('/transfers')) return new FarmRequestError('COLLECTION_INSTALLATION_UNPROVEN', '该时刻尚无明确探头接入关系', 409)
      return undefined
    })
    const probeRow = within(await screen.findByRole('list', { name: '设备列表' })).getAllByRole('listitem')[0]
    fireEvent.click(within(probeRow).getByRole('button', { name: /^换塘：/ }))
    const dialog = await screen.findByRole('dialog', { name: /换塘/ })
    fireEvent.change(await within(dialog).findByLabelText(/^换到哪口塘/), { target: { value: 'u3' } })
    expect(within(dialog).getByText(/这口塘还没有盒子，探头要接在盒子上/)).toBeInTheDocument()
    fireEvent.change(within(dialog).getByLabelText(/^换到哪口塘/), { target: { value: 'u2' } })
    fireEvent.change(within(dialog).getByLabelText(/^探头地址/), { target: { value: '3' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '确认换塘' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('还没有明确记录')
  })
})
