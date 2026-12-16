import { readFileSync } from 'node:fs'
import { canSyncConfig, deviceName, deviceTitle, isUncertain } from './api'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { FarmClient, FarmRequestError } from '../api/farm'
import DeviceBoardWorkspace from './DeviceBoardWorkspace'
import { shortTime } from '../pondBoard/time'
import type { ReactElement } from 'react'
import { PermissionContext } from '../PermissionContext'
import type { AuthenticatedUser } from '../types'
import type { FunctionAccess } from '../functionPermissions'
import { openCompany } from '../test/farmCompany'

// 加探头引导（另有完整测试）：这里只看设备中心带进去的盒子与模式
vi.mock('./AddProbeGuide', () => ({ default: ({ preset, onExit }: { preset?: { mode: string; gatewayId: string; unitId: string; stationId: string; sensorBus?: string; sensorAddress?: number; sensorName?: string }; onExit?: () => void }) => (
  <section aria-label="加探头"><p>{preset ? `预设：${preset.mode}·${preset.stationId}·${preset.unitId}·${preset.gatewayId}` : '从选塘开始'}</p>{preset?.sensorAddress && <p>{`看这只探头：${preset.sensorBus}·地址${preset.sensorAddress}·${preset.sensorName}`}</p>}<button type="button" onClick={onExit}>返回设备中心</button></section>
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

beforeEach(() => openCompany('o'))
afterEach(() => { vi.restoreAllMocks(); window.history.replaceState(null, '', '/') })

it('有问题的设备排在前面，并显示概况', async () => {
  mount()
  const rows = within(await screen.findByRole('list', { name: '设备列表' })).getAllByRole('group')
  expect(rows[0]).toHaveTextContent('2号盒')
  expect(within(rows[0]).getByText('离线')).toBeInTheDocument()
  // 概况是可点的状态卡：“离线 1”
  expect(screen.getByRole('button', { name: '离线 1' })).toHaveAttribute('aria-pressed', 'false')
})

it('报修只需写一句哪里不对', async () => {
  const calls = mount()
  fireEvent.click(within(await screen.findByRole('group', { name: '盒子 · 2号盒' })).getByRole('button', { name: '报修' }))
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
    window.history.replaceState(null, '', '/?workspace=devices&company_id=o&install=1')
    mount([], undefined, <DeviceBoardWorkspace user={installer} />)
    expect(await screen.findByRole('region', { name: '加盒子' })).toBeInTheDocument()
  })

  it('能加盒子的人在盒子“更多”里有“改 WiFi”，没有拆回权限时也能用', async () => {
    mount([], undefined, <DeviceBoardWorkspace user={installer} />)
    fireEvent.click(await screen.findByRole('button', { name: '更多操作：盒子 · 1号盒' }))
    expect(screen.getAllByRole('menuitem').map(item => item.textContent)).toEqual(['改 WiFi'])
    fireEvent.click(screen.getByRole('menuitem', { name: '改 WiFi' }))
    expect(await screen.findByRole('dialog', { name: '改 WiFi · 1号盒' })).toBeInTheDocument()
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

  it('后台里加盒子 / 加探头切到对应页面（侧栏跟着高亮）：地址栏带上当前公司与盒子，看原因带 check=1', async () => {
    const calls: string[] = []
    vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string) => {
      if (path.startsWith('/me/companies')) return { items: [{ organization_id: 'o', name: '华海' }], has_more: false, next_cursor: null }
      if (path.endsWith('/bootstrap')) return { member: { permissions: ['collection.read', 'collection.deploy'] }, units: [], stations: [] }
      if (path.endsWith('/device-board')) return { ...board, items: [device({}), sensor({ data_status: 'NO_DATA', data_status_label: '从未收到数据', address: 2, bus_id: 'rs485-1' })] }
      return { items: [] }
    })
    vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
    window.history.replaceState(null, '', '/?workspace=devices&company_id=o')
    const onOpen = vi.fn((page: string) => { calls.push(page + '?' + new URLSearchParams(window.location.search).toString()) })
    render(<DeviceBoardWorkspace user={installer} onOpen={onOpen} />)
    const header = (await screen.findByRole('heading', { name: '设备中心' })).closest('header') as HTMLElement
    fireEvent.click(within(header).getByRole('button', { name: '加探头' }))
    fireEvent.click(within(header).getByRole('button', { name: '加盒子' }))
    const list = await screen.findByRole('list', { name: '设备列表' })
    fireEvent.click(within(list).getByRole('button', { name: /^加探头：/ }))
    fireEvent.click(within(list).getByRole('button', { name: /^查看为什么没数据：/ }))
    expect(screen.queryByRole('region', { name: '加探头' })).not.toBeInTheDocument()
    const parsed = calls.map(c => { const [page, query] = c.split('?'); return [page, Object.fromEntries(new URLSearchParams(query))] })
    expect(parsed[0]).toEqual(['add-probe', expect.objectContaining({ company_id: 'o' })])
    expect(parsed[0][1]).not.toHaveProperty('gateway_id')
    expect(parsed[1]).toEqual(['add-box', expect.objectContaining({ company_id: 'o' })])
    expect(parsed[2]).toEqual(['add-probe', expect.objectContaining({ company_id: 'o', station_id: 's1', unit_id: 'u1', gateway_id: 'g1' })])
    expect(parsed[2][1]).not.toHaveProperty('check')
    // 看原因带上点的那只探头（按总线 + 地址认，不用看板的实物编号）：进去就让盒子对它当场读一次
    expect(parsed[3]).toEqual(['add-probe', expect.objectContaining({ gateway_id: 'g1', check: '1', sensor_bus: 'rs485-1', sensor_address: '2' })])
    expect(parsed[3][1]).not.toHaveProperty('sensor_id')
  })

  it('页头两个并列主按钮：加盒子、加探头；加探头从选塘开始', async () => {
    mountBoard([device({})])
    const header = (await screen.findByRole('heading', { name: '设备中心' })).closest('header') as HTMLElement
    expect(within(header).getByRole('button', { name: '加盒子' })).toHaveClass('ds-btn--primary')
    expect(within(header).getByRole('button', { name: '加探头' })).toHaveClass('ds-btn--primary')
    fireEvent.click(within(header).getByRole('button', { name: '加探头' }))
    expect(await screen.findByText('从选塘开始')).toBeInTheDocument()
  })

  it('盒子行“加探头”带上这台盒子；没有探头的盒子行上提示；探头从未收到数据时“查看为什么没数据”', async () => {
    mountBoard([device({}), device({ device_id: 'g2', gateway_id: 'g2', name: '2号盒' }), sensor({ data_status: 'NO_DATA', data_status_label: '从未收到数据', address: 2, bus_id: 'rs485-1' })])
    const box2 = await screen.findByRole('group', { name: '盒子 · 2号盒' })
    expect(box2).toHaveTextContent('还没有探头')
    const box1 = screen.getByRole('group', { name: '盒子 · 1号盒' })
    expect(box1).not.toHaveTextContent('还没有探头')
    fireEvent.click(within(box1).getByRole('button', { name: /^加探头：/ }))
    expect(await screen.findByText('预设：probes·s1·u1·g1')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '返回设备中心' }))
    const probeRow = await screen.findByRole('group', { name: '探头 · 溶氧探头' })
    fireEvent.click(within(probeRow).getByRole('button', { name: /^查看为什么没数据：/ }))
    expect(await screen.findByText('预设：check·s1·u1·g1')).toBeInTheDocument()
    expect(screen.getByText('看这只探头：rs485-1·地址2·溶氧探头')).toBeInTheDocument()
  })

  it('没有探头也没有过读数的盒子：分清“还没装好”和“已上线，待加探头”，状态卡按行上的状态归类', async () => {
    const bare = (id: string, over: Record<string, unknown>) => device({ device_id: 'id-' + id, gateway_id: 'id-' + id, name: id, last_data_at: null, data_status: 'NO_DATA', data_status_label: '从未收到数据', can_retire: true, ...over })
    mountBoard([
      bare('空记录', { board_status: 'NOT_INSTALLED', link_state: 'NOT_SET_UP', link_state_label: '还没装好', last_contact_at: null }),
      bare('新盒', { board_status: 'NORMAL', link_state: 'ONLINE', link_state_label: '已上线，待加探头', last_contact_at: '2026-11-18T03:00:00Z' }),
      bare('断联', { board_status: 'DELAYED', link_state: 'CONTACT_LOST', link_state_label: '联系中断', last_contact_at: '2026-11-18T03:00:00Z' }),
      bare('老盒', {}), // 旧后端：没有新字段
    ])
    const row = async (name: string) => screen.findByRole('group', { name: `盒子 · ${name}` })
    const draft = await row('空记录'), online = await row('新盒'), lost = await row('断联'), old = await row('老盒')
    expect(within(draft).getByText('还没装好').closest('[data-tone]')).toHaveAttribute('data-tone', 'warn')
    expect(draft).not.toHaveTextContent(/还没有探头|从未收到数据/)
    expect(within(draft).getAllByRole('button').map(b => b.textContent)).toEqual(['报修', '换塘', '更多'])
    expect(within(online).getByText('已上线，待加探头').closest('[data-tone]')).toHaveAttribute('data-tone', 'ok')
    expect(online).toHaveTextContent(`最近联系 ${shortTime('2026-11-18T03:00:00Z')}`)
    expect(within(online).getByRole('button', { name: /^加探头：/ })).toBeInTheDocument()
    expect(lost).toHaveTextContent('联系中断')
    expect(lost).toHaveTextContent('最近联系')
    expect(old).toHaveTextContent('还没有探头')
    expect(old).toHaveTextContent('从未收到数据')
    for (const name of ['离线 0', '从未收到数据 1', '数据延迟 1', '正常 1', '未安装 1']) expect(screen.getByRole('button', { name })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '从未收到数据 1' }))
    expect(within(screen.getByRole('list', { name: '设备列表' })).getAllByRole('group').map(g => g.getAttribute('aria-label'))).toEqual(['盒子 · 老盒'])
  })

  it('探头换塘：只列同一基地的其他塘和目标塘里的盒子，单总线自动选，提交 TRANSFER 后更新两个盒子的采集配置', async () => {
    const options = {
      kind: 'TRANSFER', source_id: 's1', expected: [{ kind: 'SENSOR', id: 's1', version: 2 }, { kind: 'GATEWAY', id: 'g1', version: 5 }],
      source: { config_revision: 7, current_installation: { gateway_id: 'g1' } },
      units: [{ unit_id: 'u1', station_id: 's1', station_name: '示例基地', name: '1号塘', code: '1' }, { unit_id: 'u2', station_id: 's1', station_name: '示例基地', name: '2号塘', code: '2' }, { unit_id: 'u9', station_id: 's9', station_name: '别的基地', name: '外基地塘', code: '9' }],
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
    const probeRow = await screen.findByRole('group', { name: '探头 · 溶氧探头' })
    fireEvent.click(within(probeRow).getByRole('button', { name: /^换塘：/ }))
    const dialog = await screen.findByRole('dialog', { name: /换塘/ })
    const unitSelect = await within(dialog).findByLabelText(/^换到哪口塘/)
    expect(within(unitSelect).queryByRole('option', { name: '外基地塘' })).not.toBeInTheDocument()
    expect(within(unitSelect).queryByRole('option', { name: '1号塘' })).not.toBeInTheDocument()
    fireEvent.change(unitSelect, { target: { value: 'u2' } })
    expect(within(dialog).getByLabelText(/^接到哪个盒子/)).toHaveValue('g3')
    expect(within(dialog).queryByLabelText(/^接在哪一路/)).not.toBeInTheDocument()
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
      units: [{ unit_id: 'u2', station_id: 's1', station_name: '示例基地', name: '2号塘', code: '2' }, { unit_id: 'u3', station_id: 's1', station_name: '示例基地', name: '3号塘', code: '3' }],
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

describe('盒子换塘：探头跟着盒子走；不跟着走的先留在原塘，再换盒子', () => {
  const probe = (over: Record<string, unknown>) => device({ kind: 'SENSOR', kind_label: '探头', can_move: false, ...over })
  const g1 = device({})
  const g2 = device({ device_id: 'g2', gateway_id: 'g2', name: '2号盒' })
  const s1 = probe({ device_id: 's1', gateway_id: 'g1', name: '溶氧探头', address: 3, bus_id: 'rs485-2' })
  const s2 = probe({ device_id: 's2', gateway_id: 'g1', name: 'pH探头', address: 5, bus_id: 'rs485-1' })
  const units = [{ unit_id: 'u1', station_id: 's1', name: '1号塘' }, { unit_id: 'u2', station_id: 's1', name: '2号塘' }, { unit_id: 'u9', station_id: 's9', name: '外基地塘' }]
  const options = (source: string) => ({
    kind: 'TRANSFER', source_id: source, expected: [{ kind: 'SENSOR', id: source, version: 2 }, { kind: 'GATEWAY', id: 'g1', version: 1 }],
    source: { config_revision: 7, current_installation: { gateway_id: 'g1' } }, units: [],
    gateways: [{ gateway_id: 'g1', name: '1号盒', version: 1, config_revision: 7, buses: [{ bus_id: 'rs485-1' }], current_deployment: { unit_id: 'u1' } },
      { gateway_id: 'g2', name: '2号盒', version: 4, config_revision: 9, buses: [{ bus_id: 'rs485-1' }, { bus_id: 'rs485-2' }], current_deployment: { unit_id: 'u1' } }],
  })
  const plan = { change_id: 'ch-1', source: { gateway_id: 'g1', expected_config_revision: 7, plan_hash: 'a'.repeat(64), requires_point_creation: false }, target: { gateway_id: 'g2', expected_config_revision: 9, plan_hash: 'b'.repeat(64), requires_point_creation: false } }
  type Handler = (path: string, method: string, body: unknown) => unknown
  function mountMove(items: () => unknown[], handler: Handler = () => undefined, access?: FunctionAccess) {
    const calls: Array<[string, string, unknown]> = []
    vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string, method = 'GET', body?: unknown) => {
      calls.push([path, method, body])
      const custom = handler(path, method, body)
      if (custom instanceof Error) throw custom
      if (custom !== undefined) return custom
      if (path.startsWith('/me/companies')) return { items: [{ organization_id: 'o', name: '华海' }], has_more: false, next_cursor: null }
      if (path.endsWith('/bootstrap')) return { member: { permissions: ['collection.read', 'collection.deploy'] }, units, stations: [] }
      if (path.endsWith('/device-board')) return { ...board, items: items() }
      if (path.includes('/device-work-orders?')) return { items: [] }
      if (path.includes('/collection/options?')) return options(new URLSearchParams(path.split('?')[1]).get('source_id')!)
      if (method === 'POST' && path.endsWith('/transfers')) return { change_id: 'ch-1', review_status: 'EXEMPT', configuration_plan: null }
      if (method === 'GET' && path.endsWith('/configuration-plan')) return plan
      return { receipt_id: 'r' }
    })
    vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
    render(access ? <PermissionContext.Provider value={access}><DeviceBoardWorkspace /></PermissionContext.Provider> : <DeviceBoardWorkspace />)
    return calls
  }
  async function openBoxMove() {
    const list = await screen.findByRole('list', { name: '设备列表' })
    fireEvent.click(within(list).getByRole('button', { name: '换塘：盒子 · 1号盒' }))
    return screen.findByRole('dialog', { name: /换塘/ })
  }
  const posts = (calls: Array<[string, string, unknown]>) => calls.filter(([, method]) => method === 'POST').map(([path, , body]) => [path.split('/').slice(-1)[0], body as Record<string, unknown>] as const)

  it('列出盒子上的探头，默认全部跟着走；只列同一基地的其他塘；确认后只登记盒子换塘', async () => {
    const calls = mountMove(() => [g1, g2, s1, s2])
    const dialog = await openBoxMove()
    expect(within(dialog).getByText('这些探头会跟着盒子一起换到新塘')).toBeInTheDocument()
    expect(within(dialog).getByRole('checkbox', { name: '探头 · 溶氧探头' })).toBeChecked()
    expect(within(dialog).getByRole('checkbox', { name: '探头 · pH探头' })).toBeChecked()
    const unit = within(dialog).getByLabelText(/^搬到哪口塘/)
    expect(within(unit).queryByRole('option', { name: '外基地塘' })).not.toBeInTheDocument()
    expect(within(unit).queryByRole('option', { name: '1号塘' })).not.toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: '确认换塘' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('请选择搬到哪口塘')
    fireEvent.change(unit, { target: { value: 'u2' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '确认换塘' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('已换塘：1号盒 → 2号塘，2 只探头跟着一起换过去'))
    const sent = posts(calls)
    expect(sent.map(([kind]) => kind)).toEqual(['deployment-moves'])
    expect(calls.find(([path]) => path.endsWith('/deployment-moves'))![0]).toBe('/organizations/o/collection/gateways/g1/deployment-moves')
    expect(sent[0][1]).toMatchObject({ target_unit_id: 'u2', reason: '设备中心换塘', expected: [{ kind: 'GATEWAY', id: 'g1', version: 1 }] })
  })

  it('原塘没有别的盒子时不能取消勾选，并说明探头只能跟着盒子走', async () => {
    mountMove(() => [g1, s1])
    const dialog = await openBoxMove()
    expect(within(dialog).getByText('原塘没有别的盒子，探头只能跟着盒子走')).toBeInTheDocument()
    const check = within(dialog).getByRole('checkbox', { name: '探头 · 溶氧探头' })
    expect(check).toBeChecked()
    expect(check).toBeDisabled()
  })

  it('取消勾选的探头先留在原塘（预填现在的地址，接在哪一路要选），登记成功并更新采集配置后才换盒子，盒子用最新版本', async () => {
    let moved = false
    const calls = mountMove(() => [moved ? device({ expected: [{ kind: 'GATEWAY', id: 'g1', version: 3 }] }) : g1, g2, s1, s2], (path, method) => {
      if (method === 'POST' && path.endsWith('/transfers')) { moved = true; return undefined }
      return undefined
    })
    const dialog = await openBoxMove()
    fireEvent.change(within(dialog).getByLabelText(/^搬到哪口塘/), { target: { value: 'u2' } })
    fireEvent.click(within(dialog).getByRole('checkbox', { name: '探头 · 溶氧探头' }))
    const stay = within(dialog).getByRole('group', { name: '探头 · 溶氧探头 留在原塘' })
    expect(within(stay).getByLabelText(/^留在原塘：接到哪个盒子/)).toHaveValue('g2')
    expect(within(stay).getByLabelText(/^探头地址/)).toHaveValue('3')
    expect(await within(stay).findByLabelText(/^接在哪一路/)).toHaveValue('')
    fireEvent.change(within(stay).getByLabelText(/^接在哪一路/), { target: { value: 'rs485-2' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '确认换塘' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('已换塘：1号盒 → 2号塘，1 只探头跟着一起换过去；1 只探头留在原塘'))
    const sent = posts(calls)
    expect(sent.map(([kind, body]) => kind === 'imports' ? `imports:${body.side}` : kind)).toEqual(['transfers', 'imports:SOURCE', 'imports:TARGET', 'deployment-moves'])
    expect(calls.find(([path, method]) => method === 'POST' && path.endsWith('/transfers'))![0]).toBe('/organizations/o/collection/sensor-assets/s1/transfers')
    expect(sent[0][1]).toMatchObject({ target_gateway_id: 'g2', target_bus_id: 'rs485-2', target_modbus_address: 3, source_config_revision: 7, target_config_revision: 9, reason: '设备中心换塘',
      expected: [{ kind: 'SENSOR', id: 's1', version: 2 }, { kind: 'GATEWAY', id: 'g1', version: 1 }, { kind: 'GATEWAY', id: 'g2', version: 4 }] })
    // 留下的探头比盒子早一秒：时间线上先留在原塘，再搬盒子
    expect(Date.parse(sent[3][1].occurred_at as string) - Date.parse(sent[0][1].occurred_at as string)).toBe(1000)
    expect(sent[3][1]).toMatchObject({ target_unit_id: 'u2', expected: [{ kind: 'GATEWAY', id: 'g1', version: 3 }] })
  })

  it('留下探头这一步结果不明时停下、不换盒子；重试用原操作编号原内容，接着做完', async () => {
    let attempts = 0
    const calls = mountMove(() => [g1, g2, s1, s2], (path, method) => {
      if (method === 'POST' && path.endsWith('/transfers') && (attempts += 1) === 1) return new FarmRequestError('HTTP_500', '服务暂时不可用', 500)
      return undefined
    })
    const dialog = await openBoxMove()
    fireEvent.change(within(dialog).getByLabelText(/^搬到哪口塘/), { target: { value: 'u2' } })
    fireEvent.click(within(dialog).getByRole('checkbox', { name: '探头 · 溶氧探头' }))
    fireEvent.change(await within(dialog).findByLabelText(/^接在哪一路/), { target: { value: 'rs485-2' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '确认换塘' }))
    const progress = await within(dialog).findByRole('list', { name: '换塘进度' })
    await waitFor(() => expect(within(dialog).getByRole('status')).toHaveTextContent('第 1 步没成功，后面的步骤还没做'))
    const items = within(progress).getAllByRole('listitem')
    expect(items).toHaveLength(3)
    expect(items[0]).toHaveTextContent('探头 · 溶氧探头 留在原塘，接到 2号盒')
    expect(items[0]).toHaveTextContent('没成功')
    expect(within(items[0]).getByRole('alert')).toHaveTextContent('服务暂时不可用')
    expect(items[2]).toHaveTextContent('1号盒 换到 2号塘，1 只探头跟着一起换过去')
    expect(items[2]).toHaveTextContent('待做')
    expect(posts(calls).some(([kind]) => kind === 'deployment-moves')).toBe(false)
    fireEvent.click(within(dialog).getByRole('button', { name: '重试剩下的步骤' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('已换塘：1号盒 → 2号塘'))
    const transfers = posts(calls).filter(([kind]) => kind === 'transfers').map(([, body]) => body)
    expect(transfers).toHaveLength(2)
    expect(transfers[1]).toEqual(transfers[0])
    expect(transfers[0].client_command_id).toEqual(expect.any(String))
    expect(posts(calls).map(([kind]) => kind).slice(-1)).toEqual(['deployment-moves'])
  })

  it('换盒子被拒（版本冲突）时已完成的步骤不重做；重试重读最新版本、换新操作编号；关闭时说明做到哪一步', async () => {
    const calls = mountMove(() => [g1, g2, s1, s2], (path, method) => (method === 'POST' && path.endsWith('/deployment-moves') ? new FarmRequestError('VERSION_CONFLICT', '版本冲突', 409) : undefined))
    const dialog = await openBoxMove()
    fireEvent.change(within(dialog).getByLabelText(/^搬到哪口塘/), { target: { value: 'u2' } })
    fireEvent.click(within(dialog).getByRole('checkbox', { name: '探头 · 溶氧探头' }))
    fireEvent.change(await within(dialog).findByLabelText(/^接在哪一路/), { target: { value: 'rs485-2' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '确认换塘' }))
    await waitFor(() => expect(within(dialog).getByRole('status')).toHaveTextContent('第 3 步没成功'))
    const items = within(within(dialog).getByRole('list', { name: '换塘进度' })).getAllByRole('listitem')
    expect(items[0]).toHaveTextContent('已完成')
    expect(items[1]).toHaveTextContent('已完成')
    expect(within(items[2]).getByRole('alert')).toHaveTextContent('设备刚被别人改过')
    const boardReads = () => calls.filter(([path]) => path.endsWith('/device-board')).length
    const before = boardReads()
    fireEvent.click(within(dialog).getByRole('button', { name: '重试剩下的步骤' }))
    await waitFor(() => expect(posts(calls).filter(([kind]) => kind === 'deployment-moves')).toHaveLength(2))
    await waitFor(() => expect(within(dialog).getByRole('status')).toHaveTextContent('第 3 步没成功'))
    expect(boardReads()).toBe(before + 1)
    const moves = posts(calls).filter(([kind]) => kind === 'deployment-moves').map(([, body]) => body.client_command_id)
    expect(moves[0]).not.toEqual(moves[1])
    expect(posts(calls).filter(([kind]) => kind === 'transfers')).toHaveLength(1)
    fireEvent.click(within(dialog.querySelector('.ds-overlay__foot') as HTMLElement).getByRole('button', { name: '关闭' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('换塘没有做完：盒子还在原塘（已完成 2 步）。可以再点“换塘”接着做'))
  })

  // 没有采集配置权限（sensor:update）的后台账号
  const noConfig = { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access'], route_permissions: [{ path: '/api/iot/admin/v1/overview', method: 'GET', permission_code: 'overview:read', surface: 'BACKEND' }] } as unknown as FunctionAccess
  const pendingOf = (plan: 'SOURCE' | 'TARGET', gateway: string) => ({ change_id: 'ch-9', plan, gateway_id: gateway })

  it('没有采集配置权限也可以把探头留在原塘：只登记、不导入配置，完成提示写明配置待同步', async () => {
    const calls = mountMove(() => [g1, g2, s1, s2], undefined, noConfig)
    const dialog = await openBoxMove()
    fireEvent.change(within(dialog).getByLabelText(/^搬到哪口塘/), { target: { value: 'u2' } })
    const check = within(dialog).getByRole('checkbox', { name: '探头 · 溶氧探头' })
    expect(check).toBeEnabled()
    fireEvent.click(check)
    expect(within(dialog).getByText(/你没有采集配置权限：留下的探头的采集配置要由有权限的人在设备中心点“同步配置”/)).toBeInTheDocument()
    fireEvent.change(await within(dialog).findByLabelText(/^接在哪一路/), { target: { value: 'rs485-2' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '确认换塘' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('1 只探头留在原塘（采集配置待同步'))
    expect(posts(calls).map(([kind]) => kind)).toEqual(['transfers', 'deployment-moves'])
  })

  it('没有权限时中途关闭：照实说哪只探头已接到原塘的盒子、配置还没同步', async () => {
    mountMove(() => [g1, g2, s1, s2], (path, method) => (method === 'POST' && path.endsWith('/deployment-moves') ? new FarmRequestError('VERSION_CONFLICT', '版本冲突', 409) : undefined), noConfig)
    const dialog = await openBoxMove()
    fireEvent.change(within(dialog).getByLabelText(/^搬到哪口塘/), { target: { value: 'u2' } })
    fireEvent.click(within(dialog).getByRole('checkbox', { name: '探头 · 溶氧探头' }))
    fireEvent.change(await within(dialog).findByLabelText(/^接在哪一路/), { target: { value: 'rs485-2' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '确认换塘' }))
    await waitFor(() => expect(within(dialog).getByRole('status')).toHaveTextContent('第 2 步没成功'))
    fireEvent.click(within(dialog.querySelector('.ds-overlay__foot') as HTMLElement).getByRole('button', { name: '关闭' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('探头 · 溶氧探头 已接到原塘的盒子，但采集配置还没同步，同步前不会出数据；设备中心会标“配置待同步”，请有采集配置权限的人点“同步配置”'))
  })

  it('重开换塘时明确列出上次没同步的换盒配置；有权限时先同步（两侧都导入）再换盒子', async () => {
    const box = device({ config_pending: true, pending_changes: [pendingOf('SOURCE', 'g1')] })
    const other = device({ device_id: 'g2', gateway_id: 'g2', name: '2号盒', config_pending: true, pending_changes: [pendingOf('TARGET', 'g2')] })
    const left = probe({ device_id: 's3', gateway_id: 'g2', name: '留下的探头', config_pending: true, pending_changes: [pendingOf('SOURCE', 'g1'), pendingOf('TARGET', 'g2')] })
    const calls = mountMove(() => [box, other, left], (path, method) => (method === 'GET' && path.endsWith('/changes/ch-9/configuration-plan') ? { ...plan, change_id: 'ch-9' } : undefined))
    const list = await screen.findByRole('list', { name: '设备列表' })
    const leftRow = within(list).getAllByRole('listitem').find(li => li.textContent?.includes('留下的探头'))!
    expect(leftRow).toHaveTextContent('配置待同步')
    const dialog = await openBoxMove()
    expect(within(dialog).getByRole('note')).toHaveTextContent('这个盒子还有 1 份换盒后的采集配置没同步（探头 · 留下的探头），同步前这些探头不会出数据。确认换塘时会先把它们同步好')
    fireEvent.change(within(dialog).getByLabelText(/^搬到哪口塘/), { target: { value: 'u2' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '确认换塘' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('已换塘：1号盒 → 2号塘'))
    expect(posts(calls).map(([kind, body]) => kind === 'imports' ? `imports:${body.side}` : kind)).toEqual(['imports:SOURCE', 'imports:TARGET', 'deployment-moves'])
    expect(calls.filter(([path]) => path.includes('/changes/ch-9/configuration-plan/imports')).every(([, , body]) => typeof (body as { client_command_id?: string }).client_command_id === 'string')).toBe(true)
  })

  it('没有权限时重开换塘：说明有配置待同步、请有权限的人同步，不挡换塘', async () => {
    const box = device({ config_pending: true, pending_changes: [pendingOf('SOURCE', 'g1')] })
    const left = probe({ device_id: 's3', gateway_id: 'g2', name: '留下的探头', config_pending: true, pending_changes: [pendingOf('SOURCE', 'g1'), pendingOf('TARGET', 'g2')] })
    const calls = mountMove(() => [box, g2, left], undefined, noConfig)
    const dialog = await openBoxMove()
    expect(within(dialog).getByRole('note')).toHaveTextContent('你没有采集配置权限，请有权限的人在设备中心点“同步配置”；不影响这次换塘')
    fireEvent.change(within(dialog).getByLabelText(/^搬到哪口塘/), { target: { value: 'u2' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '确认换塘' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('已换塘'))
    expect(posts(calls).map(([kind]) => kind)).toEqual(['deployment-moves'])
    expect(screen.queryByRole('button', { name: /^同步配置：/ })).not.toBeInTheDocument()
  })

  it('只有 sensor:update（缺盒子的 gateway:update）按没有权限处理：只标“配置待同步”、不显示同步按钮，换塘不先同步', async () => {
    const partial = { ...noConfig, effective_permissions: ['surface.backend.access', 'sensor:update', 'sensor:create'] } as unknown as FunctionAccess
    const box = device({ config_pending: true, pending_changes: [pendingOf('SOURCE', 'g1')] })
    const left = probe({ device_id: 's3', gateway_id: 'g2', name: '留下的探头', config_pending: true, pending_changes: [pendingOf('SOURCE', 'g1'), pendingOf('TARGET', 'g2')] })
    const calls = mountMove(() => [box, g2, left], undefined, partial)
    const list = await screen.findByRole('list', { name: '设备列表' })
    expect(within(list).getAllByText('配置待同步').length).toBeGreaterThan(0)
    expect(screen.queryByRole('button', { name: /^同步配置：/ })).not.toBeInTheDocument()
    const dialog = await openBoxMove()
    expect(within(dialog).getByRole('note')).toHaveTextContent('你没有采集配置权限')
    fireEvent.change(within(dialog).getByLabelText(/^搬到哪口塘/), { target: { value: 'u2' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '确认换塘' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('已换塘'))
    expect(posts(calls).map(([kind]) => kind)).toEqual(['deployment-moves'])
  })

  it('设备中心“同步配置”：有权限才显示；只导入还没导入的那一侧，成功后刷新', async () => {
    const left = probe({ device_id: 's3', gateway_id: 'g2', name: '留下的探头', config_pending: true, pending_changes: [pendingOf('SOURCE', 'g1'), pendingOf('TARGET', 'g2')] })
    const calls = mountMove(() => [g1, g2, left], (path, method) => (method === 'GET' && path.endsWith('/changes/ch-9/configuration-plan')
      ? { ...plan, change_id: 'ch-9', source: { ...plan.source, already_configured: true } } : undefined))
    fireEvent.click(await screen.findByRole('button', { name: '同步配置：探头 · 留下的探头' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('已同步配置：留下的探头'))
    expect(posts(calls).map(([kind, body]) => `${kind}:${body.side}`)).toEqual(['imports:TARGET'])
    expect(calls.find(([, method]) => method === 'POST')![0]).toBe('/organizations/o/collection/changes/ch-9/configuration-plan/imports')
  })

})

it('探头换塘：设备清单给了现在的地址时预填，接在哪一路不预填', async () => {
  const options = { kind: 'TRANSFER', source_id: 's1', expected: [{ kind: 'SENSOR', id: 's1', version: 2 }], source: { config_revision: 7, current_installation: { gateway_id: 'g1' } },
    units: [{ unit_id: 'u2', station_id: 's1', station_name: '示例基地', name: '2号塘', code: '2' }],
    gateways: [{ gateway_id: 'g3', name: '2号塘盒子', version: 3, config_revision: 4, buses: [{ bus_id: 'rs485-1' }, { bus_id: 'rs485-2' }], current_deployment: { unit_id: 'u2' } }] }
  const probe = device({ kind: 'SENSOR', kind_label: '探头', device_id: 's1', name: '溶氧探头', can_move: false, address: 7, bus_id: 'rs485-2', expected: [{ kind: 'SENSOR', id: 's1', version: 2 }] })
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string) => {
    if (path.startsWith('/me/companies')) return { items: [{ organization_id: 'o', name: '华海' }], has_more: false, next_cursor: null }
    if (path.endsWith('/bootstrap')) return { member: { permissions: ['collection.read', 'collection.deploy'] }, units: [], stations: [] }
    if (path.endsWith('/device-board')) return { ...board, items: [probe] }
    if (path.includes('/collection/options?')) return options
    return { items: [] }
  })
  vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
  render(<DeviceBoardWorkspace />)
  fireEvent.click(await screen.findByRole('button', { name: '换塘：探头 · 溶氧探头' }))
  const dialog = await screen.findByRole('dialog', { name: /换塘/ })
  fireEvent.change(await within(dialog).findByLabelText(/^换到哪口塘/), { target: { value: 'u2' } })
  expect(within(dialog).getByLabelText(/^接在哪一路/)).toHaveValue('')
  expect(within(dialog).getByLabelText(/^探头地址/)).toHaveValue('7')
  expect(within(dialog).getByText(/已按探头现在的地址填好/)).toBeInTheDocument()
})

it('探头换塘：结果不明时锁住表单，只能按原内容重试（沿用原操作编号）；明确被拒后解锁', async () => {
  const options = { kind: 'TRANSFER', source_id: 's1', expected: [{ kind: 'SENSOR', id: 's1', version: 2 }], source: { config_revision: 7, current_installation: { gateway_id: 'g1' } },
    units: [{ unit_id: 'u2', station_id: 's1', station_name: '示例基地', name: '2号塘', code: '2' }],
    gateways: [{ gateway_id: 'g3', name: '2号塘盒子', version: 3, config_revision: 4, buses: [{ bus_id: 'rs485-1' }], current_deployment: { unit_id: 'u2' } }] }
  const probe = device({ kind: 'SENSOR', kind_label: '探头', device_id: 's1', name: '溶氧探头', can_move: false, address: 7, bus_id: 'rs485-1', expected: [{ kind: 'SENSOR', id: 's1', version: 2 }] })
  const bodies: Array<Record<string, unknown>> = []
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string, method = 'GET', body?: unknown) => {
    if (path.startsWith('/me/companies')) return { items: [{ organization_id: 'o', name: '华海' }], has_more: false, next_cursor: null }
    if (path.endsWith('/bootstrap')) return { member: { permissions: ['collection.read', 'collection.deploy'] }, units: [], stations: [] }
    if (path.endsWith('/device-board')) return { ...board, items: [probe] }
    if (path.includes('/collection/options?')) return options
    if (method === 'POST' && path.endsWith('/transfers')) {
      bodies.push(body as Record<string, unknown>)
      if (bodies.length === 1) throw new FarmRequestError('ADMIN_RESPONSE_INVALID', '响应读不出', 200)
      if (bodies.length === 2) throw new FarmRequestError('COLLECTION_ADDRESS_CONFLICT', '地址冲突', 409)
      return { change_id: 'ch-1', review_status: 'EXEMPT', configuration_plan: null }
    }
    return { items: [] }
  })
  vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
  render(<DeviceBoardWorkspace />)
  fireEvent.click(await screen.findByRole('button', { name: '换塘：探头 · 溶氧探头' }))
  const dialog = await screen.findByRole('dialog', { name: /换塘/ })
  fireEvent.change(await within(dialog).findByLabelText(/^换到哪口塘/), { target: { value: 'u2' } })
  fireEvent.click(within(dialog).getByRole('button', { name: '确认换塘' }))
  expect(await within(dialog).findByRole('alert')).toHaveTextContent('结果还不确定：已锁住填写的内容')
  // 锁住：不能改塘、地址、说明，只能按原内容重试
  expect(within(dialog).getByLabelText(/^换到哪口塘/)).toBeDisabled()
  expect(within(dialog).getByLabelText(/^探头地址/)).toBeDisabled()
  expect(within(dialog).getByLabelText(/^说明/)).toBeDisabled()
  expect(within(dialog).queryByRole('button', { name: '确认换塘' })).not.toBeInTheDocument()
  fireEvent.click(within(dialog).getByRole('button', { name: '按原内容重试' }))
  // 明确被拒（地址冲突）：确认没做成，解锁可以改地址
  expect(await within(dialog).findByRole('alert')).toHaveTextContent('这个地址已经有探头了')
  expect(bodies[1]).toEqual(bodies[0])
  expect(within(dialog).getByLabelText(/^探头地址/)).toBeEnabled()
  fireEvent.change(within(dialog).getByLabelText(/^探头地址/), { target: { value: '8' } })
  fireEvent.click(within(dialog).getByRole('button', { name: '确认换塘' }))
  await screen.findByText(/换塘已登记/)
  expect(bodies).toHaveLength(3)
  expect(bodies[2].client_command_id).not.toEqual(bodies[0].client_command_id)
  expect(bodies[2].target_modbus_address).toBe(8)
})

it('“同步配置”权限与导入接口一致：gateway:update、sensor:update、sensor:create 都有才算；按所在公司算；本地演练放行', () => {
  const access = (codes: string[]) => ({ surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', ...codes], route_permissions: [] }) as unknown as FunctionAccess
  expect(canSyncConfig(undefined, 'o')).toBe(true)
  expect(canSyncConfig(access(['gateway:update', 'sensor:update', 'sensor:create']), 'o')).toBe(true)
  expect(canSyncConfig(access(['sensor:update']), 'o')).toBe(false)
  expect(canSyncConfig(access(['gateway:update', 'sensor:update']), 'o')).toBe(false)
  expect(canSyncConfig(access(['gateway:update', 'sensor:create']), 'o')).toBe(false)
  const multi = { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: [], route_permissions: [],
    organization_permissions: [{ organization_id: 'o', surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['gateway:update', 'sensor:update', 'sensor:create'], version: 1, is_company_permission_owner: false },
      { organization_id: 'p', surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['sensor:update'], version: 1, is_company_permission_owner: false }] } as unknown as FunctionAccess
  expect(canSyncConfig(multi, 'o')).toBe(true)
  expect(canSyncConfig(multi, 'p')).toBe(false)
})

it('结果不明的判断：网络断开、5xx、响应读不出、请求被中止', () => {
  expect(isUncertain(new FarmRequestError('NETWORK_UNAVAILABLE', 'x'))).toBe(true)
  expect(isUncertain(new FarmRequestError('ADMIN_HTTP_503', 'x', 503))).toBe(true)
  expect(isUncertain(new FarmRequestError('ADMIN_RESPONSE_INVALID', 'x', 200))).toBe(true)
  expect(isUncertain(Object.assign(new Error('aborted'), { name: 'AbortError' }))).toBe(true)
  expect(isUncertain(new FarmRequestError('VERSION_CONFLICT', 'x', 409))).toBe(false)
})

it('回到设备中心时去掉只给加盒子 / 加探头用的参数（replaceState），保留公司', async () => {
  window.history.replaceState(null, '', '/?workspace=devices&company_id=o&station_id=s1&unit_id=u1&gateway_id=g1&check=1')
  const length = window.history.length
  mount()
  await screen.findByRole('heading', { name: '设备中心' })
  const q = new URLSearchParams(window.location.search)
  expect(Object.fromEntries(q)).toEqual({ workspace: 'devices', company_id: 'o' })
  expect(window.history.length).toBe(length)
  window.history.replaceState(null, '', '/')
})

describe('盒子拆回 / 报废', () => {
  const retireBoard = {
    items: [
      device({ can_retire: true, open_orders: 1 }),
      device({ device_id: 'g3', gateway_id: 'g3', name: '3号盒', unit_id: null, unit_name: null, installed: false, data_status: 'NOT_INSTALLED', data_status_label: '未安装',
        can_retire: true, retirement: { disposition: 'DETACHED', label: '已拆回', occurred_at: '2026-11-20T03:00:00Z' }, expected: [{ kind: 'GATEWAY', id: 'g3', version: 4 }] }),
    ],
    summary: { NORMAL: 1, DELAYED: 0, OFFLINE: 0, NO_DATA: 0, NOT_INSTALLED: 1, open_orders: 1, scrapped: 2 },
    status_labels: {},
  }
  function mountRetire() {
    const calls = mount()
    const real = FarmClient.prototype.request as unknown as { getMockImplementation: () => (p: string, m?: string, b?: unknown) => Promise<unknown> }
    const base = real.getMockImplementation()
    vi.mocked(FarmClient.prototype.request).mockImplementation(async (path: string, method = 'GET', body?: unknown) => {
      if (path.includes('/device-board')) { calls.push([path, method, body]); return retireBoard }
      if (method === 'POST' && /\/(scraps|detachments)$/.test(path)) { calls.push([path, method, body]); return { change_id: 'c1', closed_alerts: 1, quarantined: true } }
      return base(path, method, body)
    })
    return calls
  }

  it('“更多 → 报废”要写原因并勾选确认，按盒子版本提交到报废接口', async () => {
    const calls = mountRetire()
    const row = (await screen.findAllByRole('listitem')).find(r => r.textContent?.includes('1号盒'))!
    fireEvent.click(within(row).getByRole('button', { name: '更多操作：盒子 · 1号盒' }))
    fireEvent.click(within(row).getByRole('menuitem', { name: '报废' }))
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('报废后不能在这里恢复')
    expect(dialog).toHaveTextContent('还有 1 张未完成的维修单')
    fireEvent.change(within(dialog).getByLabelText('为什么报废'), { target: { value: '盒子烧坏' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '确认报废' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('我确认这个盒子不再使用')
    fireEvent.click(within(dialog).getByLabelText('我确认这个盒子不再使用'))
    fireEvent.click(within(dialog).getByRole('button', { name: '确认报废' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('已报废：1号盒，1 条离线预警已关闭'))
    const post = calls.find(([path, method]) => method === 'POST' && path.endsWith('/collection/gateways/g1/scraps'))
    expect(post?.[2]).toMatchObject({ reason: '盒子烧坏', expected: [{ kind: 'GATEWAY', id: 'g1', version: 1 }] })
  })

  it('已拆回的盒子显示“装到塘”、菜单里只有报废；可以打开“显示已报废”', async () => {
    const calls = mountRetire()
    const row = (await screen.findAllByRole('listitem')).find(r => r.textContent?.includes('3号盒'))!
    expect(row).toHaveTextContent('已拆回')
    expect(within(row).getByRole('button', { name: '装到塘：盒子 · 3号盒' })).toBeInTheDocument()
    fireEvent.click(within(row).getByRole('button', { name: '更多操作：盒子 · 3号盒' }))
    expect(within(row).queryByRole('menuitem', { name: '拆回' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByLabelText('显示已报废（2）'))
    await waitFor(() => expect(calls.some(([path]) => path.endsWith('/device-board?include_scrapped=true'))).toBe(true))
  })
})

describe('筛选与按盒子归组', () => {
  const probe = (over: Record<string, unknown>) => device({ kind: 'SENSOR', kind_label: '探头', can_move: false, ...over })
  const items = [
    device({ device_id: 'g2', gateway_id: 'g2', name: '2号盒', unit_id: 'u2', unit_name: '2号塘', data_status: 'OFFLINE', data_status_label: '离线' }),
    probe({ device_id: 's1', gateway_id: 'g1', name: '溶氧探头 · 地址3', address: 3, data_status: 'OFFLINE', data_status_label: '离线' }),
    device({}),
    probe({ device_id: 's2', gateway_id: 'g1', name: '气象站 · 地址6', address: 6 }),
    device({ device_id: 'g3', gateway_id: 'g3', name: '3号盒', station_id: 's2', unit_id: 'u3', unit_name: '3号塘' }),
    device({ device_id: 'g4', gateway_id: 'g4', name: '备用盒', installed: false, unit_id: null, unit_name: null, data_status: 'NOT_INSTALLED', data_status_label: '未安装' }),
    device({ device_id: 'g5', gateway_id: 'g5', name: '旧盒', station_id: null, installed: false, unit_id: null, unit_name: null, data_status: 'NOT_INSTALLED', data_status_label: '未安装' }),
  ]
  function mountFilters(search = '') {
    window.history.replaceState(null, '', '/?workspace=devices&company_id=o' + search)
    vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path: string) => {
      if (path.startsWith('/me/companies')) return { items: [{ organization_id: 'o', name: '华海' }], has_more: false, next_cursor: null }
      if (path.endsWith('/bootstrap')) return { member: { permissions: ['collection.read', 'collection.deploy'] }, units: [], stations: [{ station_id: 's1', name: '示例基地' }, { station_id: 's2', name: '河口' }] }
      if (path.endsWith('/device-board')) return { ...board, items }
      return { items: [] }
    })
    vi.spyOn(FarmClient.prototype, 'companyContext').mockResolvedValue({} as never)
    render(<DeviceBoardWorkspace />)
    return screen.findByRole('list', { name: '设备列表' })
  }
  const headings = () => screen.queryAllByRole('heading', { level: 2 }).map(h => h.textContent)
  const rowNames = () => within(screen.getByRole('list', { name: '设备列表' })).getAllByRole('group').map(g => g.getAttribute('aria-label'))
  afterEach(() => window.history.replaceState(null, '', '/'))

  it('探头归到所在盒子下，卡片按塘口分组；未安装的按基地归组，没有基地的归“未分配基地”', async () => {
    await mountFilters()
    expect(headings()).toEqual(['示例基地 · 2号塘', '示例基地 · 1号塘', '河口 · 3号塘', '示例基地 · 未安装', '未分配基地'])
    const probes = screen.getByRole('list', { name: '盒子 · 1号盒上的探头' })
    expect(within(probes).getAllByRole('group').map(g => g.getAttribute('aria-label'))).toEqual(['探头 · 溶氧探头 · 地址3', '探头 · 气象站 · 地址6'])
  })

  it('先选基地再选塘口：只显示那里的设备，状态卡数字跟着变，写进地址栏', async () => {
    await mountFilters()
    expect(screen.getByLabelText('塘口')).toBeDisabled()
    fireEvent.change(screen.getByLabelText('基地'), { target: { value: 's1' } })
    expect(headings()).toEqual(['2号塘', '1号塘', '未安装'])
    expect(screen.getByRole('button', { name: '正常 2' })).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('塘口'), { target: { value: 'u2' } })
    expect(rowNames()).toEqual(['盒子 · 2号盒'])
    expect(screen.getByRole('button', { name: '离线 1' })).toBeInTheDocument()
    expect(Object.fromEntries(new URLSearchParams(window.location.search))).toMatchObject({ device_station: 's1', device_pond: 'u2' })
  })

  it('点状态卡只看这个状态：命中探头时仍显示所在盒子、卡内只列命中的探头；再点取消；刷新后从地址栏恢复', async () => {
    await mountFilters()
    fireEvent.click(screen.getByRole('button', { name: '离线 2' }))
    expect(screen.getByRole('button', { name: '离线 2' })).toHaveAttribute('aria-pressed', 'true')
    expect(rowNames()).toEqual(['盒子 · 2号盒', '盒子 · 1号盒', '探头 · 溶氧探头 · 地址3'])
    expect(new URLSearchParams(window.location.search).get('device_status')).toBe('OFFLINE')
    fireEvent.click(screen.getByRole('button', { name: '离线 2' }))
    expect(rowNames()).toHaveLength(7)
    cleanup()
    await mountFilters('&device_status=NOT_INSTALLED')
    expect(rowNames()).toEqual(['盒子 · 备用盒', '盒子 · 旧盒'])
  })

  it('类型只看探头：只列有探头的盒子卡和它的探头', async () => {
    await mountFilters()
    fireEvent.click(screen.getByRole('radio', { name: '探头' }))
    expect(rowNames()).toEqual(['盒子 · 1号盒', '探头 · 溶氧探头 · 地址3', '探头 · 气象站 · 地址6'])
  })

  it('搜索按名称 / 型号 / 地址模糊匹配；没有结果时给“清除筛选”', async () => {
    await mountFilters()
    fireEvent.change(screen.getByLabelText('搜索'), { target: { value: '地址 6' } })
    expect(rowNames()).toEqual(['盒子 · 1号盒', '探头 · 气象站 · 地址6'])
    fireEvent.change(screen.getByLabelText('搜索'), { target: { value: '没有这个' } })
    expect(screen.getByText('没有符合条件的设备')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '清除筛选' }))
    expect(await screen.findByRole('list', { name: '设备列表' })).toBeInTheDocument()
    expect(screen.getByLabelText('搜索')).toHaveValue('')
  })
})
