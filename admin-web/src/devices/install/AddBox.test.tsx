// 加盒子三步：从哪进来、认盒子的每种结果、登记 → 检测 → 写入 → 等上线的先后、断开再接、别人在装、换新。
// 只有串口类和两头的请求是假的，中间的 useGatewayOnboarding 是真的。
import { webcrypto } from 'node:crypto'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { PermissionContext } from '../../PermissionContext'
import { boxDetail, boxInfo, deviceAccess, ids } from '../../test/devicesMock'
import { AddBox } from './AddBox'

const { read, mutate, choosePort, request, company, support } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn(), choosePort: vi.fn(), request: vi.fn(), company: { farm: [] as string[] }, support: { serial: true } }))
vi.mock('../../api', () => ({ adminApi: { mode: 'api', read, mutate } }))
vi.mock('../../gatewaySerial', () => ({ GatewaySerial: { supported: () => support.serial, choosePort } }))
vi.mock('../../pondBoard/useFarmCompany', async () => {
  const { useMemo } = await import('react')
  return { useFarmCompany: () => ({ client: useMemo(() => ({ request, organizationPath: (_: string, path: string) => path }), []), org: '20000000-0000-4000-8000-000000000001', error: '', permissions: useMemo(() => new Set(company.farm), []) }) }
})

const ED1 = { hardware: 'ED1-V2', vendor_firmware: '2.1.6', display_name: 'ED1 V2', network_mode: 'LTE', uid_source: 'UNIQUE_ID', bus_ids: ['rs485-1'], uname_machine: 'HaaS506-ED1 module V2.1.6 with ESP32S3', min_free_bytes: 524288 }
const ED2 = { ...ED1, hardware: 'ED2-V1', display_name: 'ED2 V1', network_mode: 'WIFI', uid_source: 'WIFI_MAC', uname_machine: 'ED2 TEST' }
const UID = 'abcdef123456', gateway = ids.box
let calls: string[], lookup: Record<string, unknown>, server: Record<string, unknown> | null, others: unknown[], bundles: unknown[], oneBase: boolean
let override: Record<string, (body: Record<string, unknown>) => unknown>
type Fake = { connected: boolean; onLost: (() => void) | null; [key: string]: unknown }
let serial: Fake

const session = (over: object = {}) => ({ id: ids.session, gateway_id: gateway, station_id: ids.station, unit_id: ids.unit, control_eligible: false, assignment_basis: 'REGISTERED_PLAN', initial_access: true, name: '1 号塘盒子', install_position: '', phase: 'DRAFT', version: 1, error_code: null, ready_at: null, ...over })
const move = (phase: string) => { server = { ...server!, phase, version: Number(server!.version) + 1 }; return { ...server } }
const unit = (id: string, name: string) => ({ unit_id: id, group_id: 'g', unit_type: 'POND', name, code: name, status: 'ACTIVE', boxes: [] })
const base = (id: string, name: string, units: unknown[]) => ({ station_id: id, station_code: 'S', name, status: 'ACTIVE', pond_count: units.length, field_count: 0, units })
const bases = () => [base(ids.station, '甲基地', [unit(ids.unit, '1 号塘')]), ...(oneBase ? [] : [base(ids.otherStation, '乙基地', [unit(ids.otherUnit, '2 号塘')])])]

function makeSerial(machine = ED1.uname_machine, model: { hardware: string } = ED1): Fake {
  const fake: Fake = { connected: true, onLost: null }
  Object.assign(fake, {
    activate: vi.fn(async () => fake), identify: vi.fn(async () => machine), tryWifi: vi.fn(async () => 'OK'),
    probe: vi.fn(async () => ({ hardware: model.hardware, vendor_firmware: '2.1.6', uid: UID, free_bytes: 1_000_000, existing_identity: false, marker: null, identity_session: null })),
    install: vi.fn(async () => { calls.push('write') }), close: vi.fn(async () => { fake.connected = false }),
  })
  return fake
}
beforeEach(() => {
  vi.stubGlobal('crypto', webcrypto); sessionStorage.clear()
  calls = []; lookup = { state: 'NEW' }; server = null; others = []; oneBase = true; override = {}; support.serial = true
  bundles = [{ ...ED1, bundle_id: 'old', version: '2.1.0', latest: false }, { ...ED1, bundle_id: 'new', version: '2.2.0', latest: true }, { ...ED2, bundle_id: 'ed2', version: '2.2.0', latest: true }]
  company.farm = ['collection.deploy', 'collection.transfer']
  serial = makeSerial(); choosePort.mockReset().mockImplementation(async () => serial)
  read.mockReset().mockImplementation(async (path: string) => {
    if (path.startsWith('/gateway-install-bundles')) return bundles
    if (path.startsWith('/gateway-onboardings/')) return { ...server }
    return [...(server ? [{ ...server }] : []), ...(path.includes('others=true') ? others : [])]
  })
  mutate.mockReset().mockImplementation(async (path: string, _method: string, body: Record<string, unknown>) => {
    const step = path.split('?')[0].split('/').at(-1)!
    if (step !== 'lookup') calls.push(step)
    if (override[step]) return override[step](body)
    if (step === 'lookup') return lookup
    if (step === 'gateway-onboardings') return server = session({ name: body.name })
    if (step === 'restart') return server = session({ id: 'session-2', name: body.display_name })
    if (step === 'probe') return move('DETECTED')
    if (step === 'prepare') return move('INSTALL_READY')
    if (step === 'delivery') return { session: move('INSTALLING'), installation: {} }
    if (step === 'cancel') return move('CANCEL_PENDING')
    return move('WAITING_DEVICE')
  })
  request.mockReset().mockImplementation(async (path: string, method = 'GET') => {
    if (path === '/bases') return { items: bases() }
    if (path.startsWith('/bases/')) return bases().find(item => path.endsWith(item.station_id)) ?? Promise.reject({ status: 404, reasonCode: 'RESOURCE_NOT_FOUND' })
    if (path.startsWith('/device-board/')) return boxDetail({ box: boxInfo('NORMAL', { name: '旧盒子名' }) })
    if (method === 'POST' && path.endsWith('/deployment-moves')) return { change_id: 'c' }
    if (path === '/device-replacements') return { replacement_id: 'r', state: 'DONE', steps: [], blocked: null }
    throw new Error(path)
  })
})
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })

const inPond = `&station_id=${ids.station}&unit_id=${ids.unit}`
function open(query = inPond) {
  window.history.replaceState(null, '', '/?workspace=add-box' + query)
  const route = (method: string) => ({ path: '/api/iot/admin/v1/gateway-onboardings', method, permission_code: 'gateway:create', surface: 'BACKEND' })
  const access = { ...deviceAccess(['gateway:create', 'sensor:create'], []).functions!, route_permissions: [route('GET'), route('POST')] }
  return render(<PermissionContext.Provider value={access}><AddBox user={{ userId: 'u', roles: [] } as never} /></PermissionContext.Provider>)
}
const button = (name: string) => screen.findByRole('button', { name })
const connect = async (name = '连接盒子') => fireEvent.click(await button(name))
const current = () => document.querySelector('[aria-label="步骤"] [aria-current]')?.textContent
const params = () => new URLSearchParams(window.location.search)

it('从塘那一行进来直接到第 2 步，能换地方', async () => {
  open()
  await button('连接盒子')
  expect(current()).toBe('连接盒子')
  expect(screen.getByText('甲基地 / 1 号塘')).toBeVisible()
  fireEvent.click(await button('换'))
  expect(await button('1 号塘')).toBeVisible()
  expect(current()).toBe('放在哪')
})
it('从设备页进来：一个基地直接展开，多个基地点开再读', async () => {
  const first = open('')
  fireEvent.click(await button('1 号塘'))
  await button('连接盒子')
  expect(params().get('unit_id')).toBe(ids.unit)
  first.unmount(); oneBase = false; request.mockClear()
  open('')
  const other = await button('乙基地')
  expect(request.mock.calls.map(([path]) => path)).toEqual(['/bases'])
  fireEvent.click(other)
  expect(await button('2 号塘')).toBeVisible()
})
it('点安装依次登记、检测、写入、等上线；用最新的安装包；上线后去加探头', async () => {
  open(); await connect()
  expect(await screen.findByLabelText(/盒子名称/)).toHaveValue('1 号塘盒子')
  expect(screen.getByText(UID)).toBeVisible()
  expect(calls).toEqual([])
  fireEvent.click(await button('安装'))
  await waitFor(() => expect(screen.getByText('连上网络')).toHaveAttribute('data-state', 'current'))
  expect(calls).toEqual(['gateway-onboardings', 'probe', 'prepare', 'delivery', 'write', 'installation-report'])
  expect(mutate.mock.calls.find(([path]) => path.includes('/prepare'))![2]).toMatchObject({ bundle_id: 'new' })
  expect(screen.queryByRole('button', { name: '换' })).not.toBeInTheDocument()
  move('READY')
  fireEvent.click(await screen.findByRole('button', { name: '加探头' }, { timeout: 7000 }))
  expect(params().get('workspace')).toBe('add-probe')
  expect(params().get('device_id')).toBe(gateway)
}, 12000)
it.each([
  [{ state: 'INSTALLED', gateway_id: ids.otherBox, name: '二号', place: '甲基地 · 2 号塘' }, '这台是“二号”，在甲基地 · 2 号塘', '打开这台盒子'],
  [{ state: 'SCRAPPED' }, '这台盒子已报废，不能再装。', null],
  [{ state: 'REGISTERED' }, '这台盒子已经登记过，请联系平台。', null],
  [{ state: 'DETACHED_OTHER_BASE', name: '二号', station_name: '乙基地' }, '“二号”属于乙基地，不能装到这里。', null],
  [{ state: 'DETACHED_SAME_BASE', gateway_id: ids.otherBox, name: '二号' }, '这台是拆回来的“二号”', '装到这里'],
  [{ state: 'IN_PROGRESS_OTHER', actor_name: '安装员甲', expires_at: '2099-01-01T00:00:00Z' }, '安装员甲正在装', null],
  [{ state: 'IN_PROGRESS_OTHER', actor_name: '安装员甲', expires_at: '2020-01-01T00:00:00Z' }, '正在收尾', null],
  [{ state: 'RESTARTABLE', session_id: 's', name: '二号', unit_id: ids.otherUnit, unit_name: '2 号塘' }, '这台盒子上次是给2 号塘装的', '去2 号塘接着装'],
])('认出来是 %o', async (value, text, action) => {
  lookup = value
  open(); await connect()
  expect(await screen.findByText(text)).toBeVisible()
  if (action) expect(await button(action)).toBeEnabled()
  expect(screen.queryByRole('button', { name: '安装' })).not.toBeInTheDocument()
  expect(serial.close).toHaveBeenCalled()
  expect(calls).toEqual([])
})
it('有旧身份但读不出会话编号时告诉后台；有编号就带编号', async () => {
  const body = () => mutate.mock.calls.filter(([path]) => path.includes('/lookup')).at(-1)![2]
  lookup = { state: 'REGISTERED' }
  const probe = serial.probe as ReturnType<typeof vi.fn>, found = await probe()
  probe.mockResolvedValue({ ...found, existing_identity: true, identity_session: '' })
  open(); await connect(); await screen.findByText(/已经登记过/)
  expect(body()).toEqual({ uid: UID, model: 'ED1-V2', existing_identity: true })
  serial = makeSerial(); (serial.probe as typeof probe).mockResolvedValue({ ...found, existing_identity: true, identity_session: ids.session })
  await connect('重新连接'); await waitFor(() => expect(body()).toMatchObject({ session_id: ids.session }))
})
it('过期或取消的在原来那口塘重新开始，名称照旧', async () => {
  lookup = { state: 'RESTARTABLE', session_id: ids.session, name: '老名字', unit_id: ids.unit, unit_name: '1 号塘' }
  open(); await connect()
  expect(await screen.findByLabelText(/盒子名称/)).toHaveValue('老名字')
  fireEvent.click(await button('接着装'))
  await waitFor(() => expect(calls).toEqual(['restart', 'probe', 'prepare', 'delivery', 'write', 'installation-report']))
  expect(mutate.mock.calls.find(([path]) => path.includes('/restart'))![0]).toBe(`/gateway-onboardings/${ids.session}/restart?initial=true&unit_id=${ids.unit}`)
})
it('没有安装包和不认识的盒子分开说', async () => {
  bundles = [{ ...ED2, bundle_id: 'ed2', version: '1', latest: true }]
  const first = open(); await connect()
  expect(await screen.findByText('这个型号还没有安装程序，请联系平台。')).toBeVisible()
  first.unmount(); serial = makeSerial('别的板子')
  open(); await connect()
  expect(await screen.findByText(/型号或厂家固件还没有核对过/)).toBeVisible()
  expect(calls).toEqual([])
})
it('USB 中途断开：名称还在、密码清空，接上后从原来那一步继续，不再登记', async () => {
  serial = makeSerial(ED2.uname_machine, ED2)
  ;(serial.install as ReturnType<typeof vi.fn>).mockImplementation(async () => { serial.connected = false; serial.onLost?.(); throw new Error('盒子连接已中断') })
  open(); await connect()
  fireEvent.change(await screen.findByLabelText(/盒子名称/), { target: { value: '泵房盒子' } })
  act(() => { serial.connected = false; serial.onLost!() })
  expect(await screen.findByText('盒子连接已中断，请重新连接盒子。')).toBeVisible()
  serial.connected = true; await connect()
  expect(await screen.findByLabelText(/盒子名称/)).toHaveValue('泵房盒子')
  const fill = () => { fireEvent.change(screen.getByLabelText(/WiFi 名称/), { target: { value: 'farm' } }); fireEvent.change(screen.getByLabelText(/WiFi 密码/), { target: { value: 'test-only-1' } }) }
  fill(); fireEvent.click(await button('安装'))
  expect(await screen.findByText('盒子连接已中断')).toBeVisible()
  await waitFor(() => expect(current()).toBe('连接盒子'))
  serial = makeSerial(ED2.uname_machine, ED2); calls = []
  lookup = { state: 'IN_PROGRESS_MINE', session_id: ids.session, unit_id: ids.unit, unit_name: '1 号塘' }
  await connect()
  expect(await screen.findByLabelText(/盒子名称/)).toHaveValue('泵房盒子')
  expect(screen.getByLabelText(/WiFi 密码/)).toHaveValue('')
  fill(); fireEvent.click(await button('接着装'))
  await waitFor(() => expect(calls).toEqual(['delivery', 'write', 'installation-report']))
})
it('等太久给“重新连接”；接上的不是那台就不写', async () => {
  open(); await connect()
  vi.useFakeTimers({ shouldAdvanceTime: true })
  fireEvent.click(await button('安装'))
  await waitFor(() => expect(calls.at(-1)).toBe('installation-report'))
  await waitFor(() => expect(screen.getByText('连上网络')).toHaveAttribute('data-state', 'current'))
  expect(screen.queryByRole('button', { name: '重新连接' })).not.toBeInTheDocument()
  await act(() => vi.advanceTimersByTimeAsync(181_000))
  serial = makeSerial(); lookup = { state: 'NEW' }; calls = []
  await connect('重新连接')
  expect(await screen.findByText('这不是刚才那台盒子，请接上“1 号塘盒子”。')).toBeVisible()
  expect(calls).toEqual([])
})
it('取消后写“正在收尾”，收完给“重新开始”', async () => {
  server = session({ phase: 'DETECTED', version: 2 })
  lookup = { state: 'IN_PROGRESS_MINE', session_id: ids.session, unit_id: ids.unit, unit_name: '1 号塘' }
  open()
  expect(await screen.findByText(/上次做到“写入程序”/)).toBeVisible()
  await connect(); fireEvent.click(await button('取消安装'))
  expect(await screen.findByText('正在收尾')).toBeVisible()
  move('CANCELLED')
  fireEvent.click(await screen.findByRole('button', { name: '重新开始' }, { timeout: 7000 }))
  expect(await button('连接盒子')).toBeVisible()
}, 12000)
it('手机上写要在电脑里做；别人在装写姓名', async () => {
  support.serial = false
  others = [{ actor_name: '安装员甲', display_name: '二号', phase: 'INSTALLING', expires_at: '2099-01-01T00:00:00Z', restartable: false }]
  open()
  expect(await screen.findByText('装盒子要在电脑的 Chrome 或 Edge 里做')).toBeVisible()
  expect(await screen.findByText('安装员甲正在装“二号”')).toBeVisible()
  expect(screen.queryByRole('button', { name: '连接盒子' })).not.toBeInTheDocument()
})
it('拆回的盒子装回不写程序；没有换地方权限的不能装回', async () => {
  lookup = { state: 'DETACHED_SAME_BASE', gateway_id: ids.otherBox, name: '二号' }
  const first = open(); await connect(); fireEvent.click(await button('装到这里'))
  expect(await button('加探头')).toBeVisible()
  expect(request.mock.calls.find(([, method]) => method === 'POST')).toEqual([`/collection/gateways/${ids.otherBox}/deployment-moves`, 'POST', expect.objectContaining({ target_unit_id: ids.unit })])
  expect(calls).toEqual([])
  first.unmount(); company.farm = []; serial = makeSerial()
  open(); await connect()
  expect(await screen.findByText('这台盒子要由能换地方的人装回')).toBeVisible()
})
it('没装完就拆回的先装回原来那口塘，再认一次走重新开始', async () => {
  oneBase = false
  lookup = { state: 'DETACHED_SAME_BASE', gateway_id: ids.otherBox, name: '二号', unfinished: true, unit_id: ids.otherUnit, unit_name: '2 号塘' }
  open(); await connect()
  expect(await screen.findByText('这台盒子上次没装完，要先装回「2 号塘」再接着装')).toBeVisible()
  fireEvent.click(await button('装回并接着装'))
  expect(await screen.findByText('乙基地 / 2 号塘')).toBeVisible()
  expect(await screen.findByText(/已经装回“2 号塘”/)).toBeVisible()
  expect(request.mock.calls.find(([, method]) => method === 'POST')![2]).toMatchObject({ target_unit_id: ids.otherUnit })
  serial = makeSerial(); lookup = { state: 'RESTARTABLE', session_id: ids.session, name: '二号', unit_id: ids.otherUnit, unit_name: '2 号塘' }
  await connect()
  expect(await button('接着装')).toBeVisible()
})
it('换新：装在旧盒子那口塘，上线后建换新单并带上维修单', async () => {
  open(`&replace=${ids.box}&order_id=${ids.order}`)
  await connect()
  expect(await screen.findByLabelText(/盒子名称/)).toHaveValue('旧盒子名')
  expect(screen.queryByRole('button', { name: '换' })).not.toBeInTheDocument()
  override['gateway-onboardings'] = body => server = session({ gateway_id: ids.otherBox, name: body.name })
  fireEvent.click(await button('安装'))
  await waitFor(() => expect(calls.at(-1)).toBe('installation-report'))
  move('READY')
  expect(await screen.findByRole('button', { name: '看新盒子' }, { timeout: 7000 })).toBeVisible()
  expect(request).toHaveBeenCalledWith('/device-replacements', 'POST', expect.objectContaining({ old_gateway_id: ids.box, new_gateway_id: ids.otherBox, old_disposition: 'DETACHED', order_id: ids.order }))
}, 12000)
