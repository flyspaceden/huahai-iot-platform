import { readFileSync } from 'node:fs'
import { deviceName, deviceTitle } from './api'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { FarmClient } from '../api/farm'
import DeviceBoardWorkspace from './DeviceBoardWorkspace'
import type { ReactElement } from 'react'
import { PermissionContext } from '../PermissionContext'
import type { AuthenticatedUser } from '../types'
import type { FunctionAccess } from '../functionPermissions'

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
    const open = await screen.findByRole('button', { name: '安装新盒子' })
    fireEvent.click(open)
    expect(await screen.findByRole('region', { name: '安装新盒子' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '返回设备中心' }))
    expect(await screen.findByRole('heading', { name: '设备中心' })).toBeInTheDocument()
  })

  it('地址带 install=1（旧“新增网关接入”入口）时直接打开向导', async () => {
    window.history.replaceState(null, '', '/?workspace=devices&install=1')
    mount([], undefined, <DeviceBoardWorkspace user={installer} />)
    expect(await screen.findByRole('region', { name: '安装新盒子' })).toBeInTheDocument()
  })

  it('没有登录账号信息或没有新增盒子权限时不显示入口', async () => {
    mount()
    await screen.findByRole('heading', { name: '设备中心' })
    expect(screen.queryByRole('button', { name: '安装新盒子' })).not.toBeInTheDocument()
    const denied = { surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access'], route_permissions: [{ path: '/api/iot/admin/v1/overview', method: 'GET', permission_code: 'overview:read', surface: 'BACKEND' }] } as unknown as FunctionAccess
    mount([], undefined, <PermissionContext.Provider value={denied}><DeviceBoardWorkspace user={installer} /></PermissionContext.Provider>)
    await waitFor(() => expect(screen.getAllByRole('heading', { name: '设备中心' })).toHaveLength(2))
    expect(screen.queryByRole('button', { name: '安装新盒子' })).not.toBeInTheDocument()
  })
})
