// 设备列表：分三段、搜索、已报废的只在搜索时出现、按钮跟权限走、按塘成员没有“没装”。
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { FarmClient } from '../api/farm'
import { PermissionContext } from '../PermissionContext'
import type { useFarmCompany } from '../pondBoard/useFarmCompany'
import { allBoxes, boxRow, deviceBoard, equipmentAccess, ids, probeRow, reading, viewerAccess } from '../test/devicesMock'
import { DeviceList } from './DeviceList'
import type { DeviceAccess, DeviceBoard } from './devices.api'

let board: DeviceBoard
const request = vi.fn()
const param = (key: string) => new URLSearchParams(window.location.search).get(key)
function open(access: DeviceAccess = equipmentAccess(), query = '') {
  window.history.replaceState(null, '', '/?workspace=devices' + query)
  const company = { client: new FarmClient(), org: ids.org, permissions: access.farm } as unknown as ReturnType<typeof useFarmCompany>
  return render(<PermissionContext.Provider value={access.functions}><DeviceList client={company.client} org={ids.org} company={company} /></PermissionContext.Provider>)
}
const section = (name: string) => within(screen.getByRole('region', { name }))
const names = (name: string) => section(name).getAllByRole('listitem').map(item => item.querySelector('.devices-row__open')!.textContent)
const search = (value: string) => fireEvent.change(screen.getByRole('searchbox', { name: '搜索设备' }), { target: { value } })
const shown = () => screen.queryAllByRole('listitem').map(item => item.querySelector('.devices-row__open')!.textContent)

beforeEach(() => {
  board = deviceBoard()
  request.mockReset().mockImplementation(async (path: string) => path.includes('/device-work-orders') ? { items: [], scope: board.scope }
    : path.includes('include_scrapped=true') ? { ...board, items: [...board.items, boxRow('SCRAPPED'), probeRow({ device_id: ids.otherProbe, gateway_id: boxRow('SCRAPPED').device_id, name: '旧盒子上的探头', scrapped: true })] } : board)
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(request as never)
})
afterEach(() => { vi.restoreAllMocks(); window.history.replaceState(null, '', '/') })

it('分三段：要处理、正常、没装；点一行进盒子页', async () => {
  open()
  await screen.findByRole('region', { name: '要处理' })
  expect(names('要处理')).toEqual(allBoxes().filter(row => row.attention).map(row => row.name))
  expect(names('正常')).toEqual(['正常的盒子'])
  expect(names('没装')).toEqual(['没装的盒子'])
  fireEvent.click(screen.getByRole('button', { name: '正常的盒子' }))
  expect([param('workspace'), param('device_id')]).toEqual(['device', ids.box])
})

it('没有单位的指标不显示占位的“—”', async () => {
  board = deviceBoard([boxRow('NORMAL', { readings: [reading({ label: 'pH', value: 7.82, unit: '—' })] })])
  open()
  expect(await screen.findByText(/^pH/)).toHaveTextContent(/^pH 7\.82$/)
})

it('能搜盒子名、机身编号、探头名、塘名；已报废的只在搜索时出现', async () => {
  board = deviceBoard([boxRow('NORMAL'), boxRow('OFFLINE', { unit_name: '东边塘' }), probeRow({ name: '溶氧探头' }), probeRow({ device_id: ids.twoBusBox, name: '取下的探头', attached: false })])
  open()
  await screen.findByRole('region', { name: '正常' })
  expect(shown()).not.toContain('已报废的盒子')
  search('离线的'); expect(shown()).toEqual(['离线的盒子'])
  search('sn-test-1'); await waitFor(() => expect(shown()).toEqual(['正常的盒子', '已报废的盒子']))
  search('溶氧'); expect(shown()).toEqual(['正常的盒子'])
  search('取下的'); expect(shown()).toEqual([])
  search('旧盒子上'); expect(shown()).toEqual(['已报废的盒子'])
  search('东边塘'); expect(shown()).toEqual(['离线的盒子'])
  search('报废'); expect(shown()).toEqual(['已报废的盒子'])
  search(''); expect(shown()).not.toContain('已报废的盒子')
})

it('没有权限的按钮不显示', async () => {
  const { unmount } = open()
  await screen.findByRole('region', { name: '要处理' })
  for (const name of ['加盒子', /^接着装/, /^加探头/, /^当场读一次/, /^核对/, /^装到塘或地块/, /^查原因：离线/]) expect(screen.getByRole('button', { name })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /去接入排查/ })).toBeNull()
  unmount()
  open(viewerAccess())
  await screen.findByRole('region', { name: '要处理' })
  for (const name of ['加盒子', /^接着装/, /^加探头/, /^当场读一次/, /^核对/, /^装到塘或地块/]) expect(screen.queryByRole('button', { name })).toBeNull()
  expect(screen.getByRole('button', { name: /^查原因：离线/ })).toBeInTheDocument()
})

it('按塘成员没有“没装”一段', async () => {
  board = { ...deviceBoard(), scope: 'PONDS' }
  open()
  await screen.findByRole('region', { name: '正常' })
  expect(screen.queryByRole('region', { name: '没装' })).toBeNull()
})

it('地址栏带的基地当筛选', async () => {
  board = deviceBoard([boxRow('NORMAL'), boxRow('OFFLINE', { station_id: ids.otherStation, station_name: '另一个基地' })])
  open(undefined, '&device_station=' + ids.otherStation)
  await screen.findByRole('region', { name: '要处理' })
  expect(shown()).toEqual(['离线的盒子'])
  fireEvent.change(screen.getByRole('combobox', { name: '基地' }), { target: { value: '' } })
  expect(shown()).toEqual(['离线的盒子', '正常的盒子'])
  expect(param('device_station')).toBeNull()
})

it('查原因、核对、当场读一次：打开盒子页接着做那件事', async () => {
  for (const [name, act] of [[/^查原因：离线/, 'DIAGNOSE'], [/^核对/, 'REVIEW'], [/^当场读一次/, 'READ_NOW']] as const) {
    window.history.replaceState(null, '', '/?workspace=devices')
    const view = open()
    fireEvent.click(await screen.findByRole('button', { name }))
    expect([param('workspace'), param('act')]).toEqual(['device', act])
    view.unmount()
  }
})
