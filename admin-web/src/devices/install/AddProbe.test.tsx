// 加探头、加气象站的页面：选型号、接线、地址撞了、等盒子、看数；两类账号各走一遍。
import { webcrypto } from 'node:crypto'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { PermissionContext } from '../../PermissionContext'
import { boxDetail, boxInfo, boxRow, deviceAccess, deviceBoard, equipmentAccess, FARM_DEVICE_CODES, ids, ownerAccess, twoBusDetail } from '../../test/devicesMock'
import { probeServer } from '../../test/probeInstallServer'
import { openDevice, type DeviceAccess } from '../devices.api'
import { AddProbe } from './AddProbe'
import { AddWeather } from './AddWeather'

const { api, request } = vi.hoisted(() => ({ api: { read: vi.fn(), mutate: vi.fn() }, request: vi.fn() }))
vi.mock('../../api', () => ({ adminApi: { mode: 'api', ...api } }))
vi.mock('../../pondBoard/useFarmCompany', async () => {
  const { useMemo } = await import('react'), { FARM_DEVICE_CODES: codes } = await import('../../test/devicesMock')
  return { useFarmCompany: () => ({ client: useMemo(() => ({ request, organizationPath: (_: string, path: string) => path }), []), org: '20000000-0000-4000-8000-000000000001', error: '', permissions: useMemo(() => new Set(codes), []) }) }
})
let server: ReturnType<typeof probeServer>, whole = true
function use(next: ReturnType<typeof probeServer>) {
  server = next
  api.read.mockReset().mockImplementation(server.read); api.mutate.mockReset().mockImplementation(server.mutate)
  request.mockReset().mockImplementation(async (path: string) => {
    if (path.startsWith('/device-board/')) return server.answers()
    if (path.startsWith('/device-board')) return deviceBoard([boxRow('NORMAL'), boxRow('INSTALLING'), boxRow('NOT_INSTALLED'), boxRow('OFFLINE', { station_id: ids.otherStation })])
    if (path === '/bases') return { items: [ids.station, ids.otherStation].map((id, n) => ({ station_id: id, station_code: 'S', name: ['示例基地', '另一个基地'][n], status: 'ACTIVE', pond_count: 1, field_count: 0 })) }
    if (path.startsWith('/bases/')) return { station_id: ids.station, station_code: 'S', name: '示例基地', status: 'ACTIVE', whole_station: whole, pond_count: 1, field_count: 0, units: [{ unit_id: ids.unit, group_id: 'g', unit_type: 'POND', name: '1 号塘', code: '1', status: 'ACTIVE', boxes: [] }] }
    return {}
  })
}
beforeEach(() => { vi.stubGlobal('crypto', webcrypto); use(probeServer()) })
afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); window.history.replaceState(null, '', '/') })

const user = {} as never
function open(access: DeviceAccess = ownerAccess(), query = '', page = <AddProbe user={user} />) {
  window.history.replaceState(null, '', `/?workspace=add-probe&device_id=${server.state.detail.box.gateway_id}${query}`)
  return render(<PermissionContext.Provider value={access.functions}>{page}</PermissionContext.Provider>)
}
const press = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }))
const pick = async (name: RegExp) => fireEvent.click(await screen.findByRole('button', { name, hidden: true }))
const address = () => screen.getByLabelText('探头标签上的地址') as HTMLInputElement
const param = (key: string) => new URLSearchParams(window.location.search).get(key)

it('塘先列水质，地块先列土壤，加气象站先列气象；带了型号就不用再选', async () => {
  const first = async () => (await screen.findAllByRole('region', { hidden: true }))[0]
  open()
  expect(within(await first()).getByRole('button', { name: /水质四合一/ })).toBeInTheDocument()
  expect(await first()).toHaveAccessibleName('水质')
  cleanup()
  const field = boxDetail()
  use(probeServer({ ...field, unit: { ...field.unit!, unit_type: 'FIELD' } }))
  open(); expect(await first()).toHaveAccessibleName('土壤')
  cleanup(); open(ownerAccess(), '&template=WEATHER'); expect(await first()).toHaveAccessibleName('气象')
  cleanup(); open(ownerAccess(), '&template=soil-c@1')
  expect(await screen.findByLabelText('探头标签上的地址')).toHaveValue('5')
  press('换'); expect(await first()).toHaveAccessibleName('土壤')
  // 旧探头的型号出了新版本：用新版本
  cleanup(); open(ownerAccess(), '&template=soil-c@0')
  expect(await screen.findByLabelText('探头标签上的地址')).toHaveValue('5')
  // 同一型号留着几个版本：取最大的
  cleanup()
  const { read } = server
  use({ ...server, read: vi.fn(async (path: string) => {
    const value = await read(path) as { published: Array<{ template_id: string; template: object }> }
    const version = (item: typeof value.published[number], number: number, display_name: string) => ({ ...item, display_name, version: number, template: { ...item.template, version: number } })
    if (path.startsWith('/sensor-model-templates')) value.published.push(...value.published.filter(item => item.template_id === 'soil-c').flatMap(item => [version(item, 10, '新版土壤'), version(item, 9, '土壤五合一')]))
    return value
  }) })
  open(ownerAccess(), '&template=soil-c@0')
  expect(await screen.findByText(/新版土壤/)).toBeVisible()
})

it('别家公司的盒子：说没有这台盒子，不给追踪号', async () => {
  request.mockRejectedValue(Object.assign(new Error('资源不存在或不可访问 · trace_id=abc123'), { reasonCode: 'RESOURCE_NOT_FOUND', status: 404 }))
  open()
  expect(await screen.findByText('没有这台盒子')).toBeVisible()
  expect(screen.queryByText(/trace_id|没有读出来|加载失败/)).not.toBeInTheDocument()
  press('去选盒子'); expect(param('workspace')).toBe('devices')
})
it('找不到型号：平台人员去新增，别人请平台加', async () => {
  open(deviceAccess(['sensor:create'], FARM_DEVICE_CODES, true))
  await pick(/新增探头型号/)
  expect(param('workspace')).toBe('probe-models')
  cleanup(); open(equipmentAccess())
  await pick(/请平台加上这个型号/)
  press('发给平台'); expect(screen.getByText('请填型号')).toBeInTheDocument()
  fireEvent.change(screen.getByLabelText(/探头上写的型号/), { target: { value: 'ABC-1' } })
  press('发给平台'); await screen.findByText('已经发给平台')
  expect(api.mutate).toHaveBeenCalledExactlyOnceWith('/sensor-model-requests', 'POST', { organization_id: ids.org, model_name: 'ABC-1' }, { idempotencyKey: expect.any(String) })
})

it.each([['有设置权限', ownerAccess], ['只能加探头', equipmentAccess]])('%s：接好了先存再看数，页面一样', async (_, access) => {
  open(access()); await pick(/水质四合一/)
  expect(screen.queryByRole('radiogroup', { name: '接在哪一路' })).not.toBeInTheDocument()
  expect(address()).toHaveValue('5')
  expect(screen.getByRole('img', { name: /A 接盒子的 A/ })).toBeInTheDocument()
  expect(document.body.textContent).not.toMatch(/总线|寄存器|Modbus|从站/)
  vi.useFakeTimers()
  press('接好了'); await act(() => vi.advanceTimersByTimeAsync(0))
  expect(server.state.devices).toHaveLength(2)
  expect(screen.getByText('盒子收到设置').closest('li')).toHaveAttribute('aria-current', 'step')
  server.apply(); server.state.timeoutAt = '2026-12-16T02:01:00Z'
  await act(() => vi.advanceTimersByTimeAsync(5000))
  expect(screen.getAllByRole('listitem').slice(-4).map(item => item.textContent)).toEqual(['探头单独接了 10–30V 电源', 'A 接 A、B 接 B，读不到就对调再试', '探头电源的负极和盒子的地接在一起', '探头标签上的地址是 5。地址填错了，到盒子页取下，再加一次'])
  // 再读一次：同一条旧的失败不算
  press('弄好了，再读一次'); await act(() => vi.advanceTimersByTimeAsync(5000))
  expect(screen.queryByText('探头没有回应，按顺序看')).not.toBeInTheDocument()
  server.state.values = true; await act(() => vi.advanceTimersByTimeAsync(5000))
  expect(screen.getByText('25.1')).toBeInTheDocument()
  press('再加一只'); await act(() => vi.advanceTimersByTimeAsync(0))
  expect(screen.getByRole('region', { name: '水质' })).toBeInTheDocument()
})

it('一直没读到，可以先这样离开', async () => {
  open(); await pick(/水质四合一/)
  vi.useFakeTimers(); press('接好了'); await act(() => vi.advanceTimersByTimeAsync(0))
  server.apply(); await act(() => vi.advanceTimersByTimeAsync(5000))
  expect(screen.queryByRole('button', { name: '先这样，以后再查' })).not.toBeInTheDocument()
  await act(() => vi.advanceTimersByTimeAsync(90_000))
  press('先这样，以后再查')
  expect([param('workspace'), param('device_id')]).toEqual(['device', ids.box])
})

it('没有单位的指标只写数值', async () => {
  open(); await pick(/水质四合一/)
  vi.useFakeTimers(); press('接好了'); await act(() => vi.advanceTimersByTimeAsync(0))
  server.apply(); server.state.values = true; server.state.unit = '—'
  await act(() => vi.advanceTimersByTimeAsync(5000))
  expect(screen.getByText('25.1')).toHaveTextContent(/^25\.1$/)
})

it('读到了但数值不合格：算读到，数值写“—”', async () => {
  open(); await pick(/水质四合一/)
  vi.useFakeTimers(); press('接好了'); await act(() => vi.advanceTimersByTimeAsync(0))
  server.apply(); server.state.values = server.state.poor = true
  await act(() => vi.advanceTimersByTimeAsync(100_000))
  expect(screen.queryByText('探头没有回应，按顺序看')).not.toBeInTheDocument()
  expect(screen.getByText('读到数值').closest('li')).toHaveAttribute('data-state', 'done')
  expect(screen.getByText('—')).toBeInTheDocument()
})

it('没读到时，地址填错了能直接去盒子页', async () => {
  open(); await pick(/水质四合一/)
  vi.useFakeTimers(); press('接好了'); await act(() => vi.advanceTimersByTimeAsync(0))
  server.apply(); server.state.timeoutAt = '2026-12-16T02:01:00Z'
  await act(() => vi.advanceTimersByTimeAsync(5000))
  press('到盒子页')
  expect([param('workspace'), param('device_id')]).toEqual(['device', ids.box])
})

it('地址被占：说清是谁，两路时先选第几路，可以接到另一路', async () => {
  const two = twoBusDetail()
  use(probeServer({ ...two, probes: [two.probes[0]] }, ['rs485-1', 'rs485-2']))
  open(); await pick(/水质四合一/)
  expect(screen.getByRole('button', { name: '接好了' })).toBeDisabled()
  fireEvent.click(screen.getByRole('radio', { name: '第 1 路' }))
  fireEvent.change(address(), { target: { value: '1' } })
  expect(screen.getByRole('alert')).toHaveTextContent('第 1 路上地址 1 已经被“水质探头”用了。')
  // 这种型号不能改地址
  expect(screen.queryByRole('button', { name: /改成地址/ })).not.toBeInTheDocument()
  press('接到第 2 路')
  expect(screen.getByRole('radio', { name: '第 2 路' })).toBeChecked()
  press('接好了'); await waitFor(() => expect(server.state.devices.at(-1)).toMatchObject({ bus_id: 'rs485-2', modbus_address: 1 }))
})

it('能改地址的型号给空地址；盒子还没收到设置时不给', async () => {
  open(); await pick(/pH 电极/)
  expect(screen.getByRole('alert')).toHaveTextContent('地址 1 已经被“水质探头”用了。')
  press('把新探头改成地址 2')
  expect(await screen.findByRole('dialog', { name: '改新探头的地址' })).toBeInTheDocument()
  cleanup(); server.state.sync = 'WAITING_DEVICE'
  open(); await pick(/pH 电极/)
  expect(screen.queryByRole('button', { name: /改成地址/ })).not.toBeInTheDocument()
})

it('汇控的原地址还在用、这一路不是 9600，都不给改地址', async () => {
  open(); await pick(/温湿度/)
  expect(screen.getByRole('alert')).toHaveTextContent('地址 1 已经被“水质探头”用了。')
  expect(screen.queryByRole('button', { name: /改成地址/ })).not.toBeInTheDocument()
  cleanup(); use(probeServer(boxDetail(), ['rs485-1'], 4800))
  open(); await pick(/pH 电极/)
  expect(screen.getByRole('alert')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /改成地址/ })).not.toBeInTheDocument()
})

it('上一只的设置还没收到就等着，收到了自动能点', async () => {
  server.state.sync = 'WAITING_DEVICE'; server.state.reported = 3
  open(); await pick(/水质四合一/)
  expect(screen.getByText('等盒子收到上一只的设置')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '接好了' })).toBeDisabled()
  server.apply()
  await waitFor(() => expect(screen.getByRole('button', { name: '接好了' })).toBeEnabled(), { timeout: 7000 })
}, 10_000)

it('不确定存上没有：不能改也不能走，再点一次原样重发', async () => {
  server.state.fail.save = { error: { reasonCode: 'ADMIN_NETWORK_UNAVAILABLE' } }
  open(); await pick(/水质四合一/); press('接好了')
  await screen.findByText('还不确定有没有保存成功，请再点一次。')
  expect(address()).toBeDisabled()
  expect(screen.queryByRole('button', { name: '换' })).not.toBeInTheDocument()
  press('接好了'); await screen.findByText('设置已存好')
  const saves = server.state.calls.filter(call => call.step === 'save')
  expect(saves).toHaveLength(2); expect(saves[1]).toEqual(saves[0])
})

it('存上后断网两次：认得出是刚加的这只，接着往下走', async () => {
  server.state.fail.save = { error: { reasonCode: 'ADMIN_NETWORK_UNAVAILABLE' }, after: true }
  open(); await pick(/水质四合一/); press('接好了')
  await screen.findByText('还不确定有没有保存成功，请再点一次。')
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })
  api.read.mockRejectedValueOnce({ reasonCode: 'ADMIN_NETWORK_UNAVAILABLE' })
  press('接好了')
  expect(await screen.findByText('设置已存好')).toBeInTheDocument()
  expect(screen.queryByText(/另一只探头/)).not.toBeInTheDocument()
  expect(server.state.devices).toHaveLength(2)
})

it('换了盒子，旧盒子迟到的资料和回应都不算', async () => {
  let finish!: () => void
  api.mutate.mockImplementation(async (...args: Parameters<typeof server.mutate>) => {
    const value = await server.mutate(...args)
    if (args[0].split('?')[0] === '/measurement-points') await new Promise<void>(resolve => { finish = resolve })
    return value
  })
  open(); await pick(/水质四合一/); press('接好了')
  await waitFor(() => expect(finish).toBeTypeOf('function'))
  server.state.detail = boxDetail({ box: boxInfo('NORMAL', { device_id: ids.otherBox, gateway_id: ids.otherBox, name: '另一台盒子' }) })
  act(() => openDevice(ids.otherBox, true))
  await screen.findByText(/另一台盒子/)
  await act(async () => finish())
  expect(server.state.calls.map(call => call.step)).toEqual(['point'])
  expect(screen.queryByText('设置已存好')).not.toBeInTheDocument()
})

it('加气象站：先问接在哪台盒子；新装一台可以单独装在基地上，也可以先选塘或地块', async () => {
  const weather = () => { open(ownerAccess(), '', <AddWeather user={user} />); cleanup(); window.history.replaceState(null, '', `/?workspace=add-weather&station_id=${ids.station}`); render(<PermissionContext.Provider value={ownerAccess().functions}><AddWeather user={user} /></PermissionContext.Provider>) }
  weather()
  fireEvent.click(await screen.findByRole('button', { name: /正常的盒子/ }))
  expect([param('workspace'), param('device_id'), param('template')]).toEqual(['add-probe', ids.box, 'WEATHER'])
  cleanup(); weather()
  await screen.findByRole('button', { name: '放在塘或地块' })
  // 没装好的、没装的、别的基地的不列
  expect(screen.getAllByRole('listitem')).toHaveLength(3)
  press('单独一台盒子，装在基地上')
  expect([param('workspace'), param('station_id'), param('place'), param('template')]).toEqual(['add-box', ids.station, 'STATION', 'WEATHER'])
  cleanup(); weather()
  await screen.findByRole('button', { name: '放在塘或地块' })
  press('放在塘或地块')
  fireEvent.click(await screen.findByRole('button', { name: /1 号塘/ }))
  expect(screen.queryByText('另一个基地')).not.toBeInTheDocument()
  expect([param('workspace'), param('unit_id'), param('template')]).toEqual(['add-box', ids.unit, 'WEATHER'])
  // 只管一部分塘的人没有这一项
  cleanup(); whole = false; weather()
  await screen.findByRole('button', { name: '放在塘或地块' })
  expect(screen.queryByRole('button', { name: /装在基地上/ })).toBeNull()
  whole = true
})
it('装在基地上的盒子只列气象类的型号', async () => {
  server.state.detail.unit = { ...server.state.detail.unit!, unit_type: 'STATION', name: '基地气象站' }
  open()
  expect(await screen.findByRole('region', { name: '气象' })).toBeVisible()
  expect(screen.queryByRole('region', { name: '水质', hidden: true })).toBeNull()
  expect(screen.queryByRole('region', { name: '土壤', hidden: true })).toBeNull()
})
