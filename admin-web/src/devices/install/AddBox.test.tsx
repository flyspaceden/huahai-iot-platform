// 加盒子三步：从哪进来、认盒子的每种结果、登记 → 检测 → 写入 → 等上线的先后、断开再接、别人在装、换新。
// 只有串口类和两头的请求是假的，中间的 useGatewayOnboarding 是真的。
import { webcrypto } from 'node:crypto'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { PermissionContext } from '../../PermissionContext'
import { boxDetail, boxInfo, deviceAccess, ids, probeDetail } from '../../test/devicesMock'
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
const BASE_UNIT = '50000000-0000-4000-8000-0000000000aa'
const UID = 'abcdef123456', gateway = ids.box
let calls: string[], lookup: Record<string, unknown>, server: Record<string, unknown> | null, others: unknown[], bundles: unknown[], oneBase: boolean
let override: Record<string, (body: Record<string, unknown>) => unknown>
type Fake = { connected: boolean; onLost: (() => void) | null; [key: string]: unknown }
let serial: Fake

const session = (over: object = {}) => ({ id: ids.session, gateway_id: gateway, station_id: ids.station, unit_id: ids.unit, control_eligible: false, assignment_basis: 'REGISTERED_PLAN', initial_access: true, name: '1 号塘盒子', install_position: '', phase: 'DRAFT', version: 1, error_code: null, ready_at: null, ...over })
const move = (phase: string) => { server = { ...server!, phase, version: Number(server!.version) + 1 }; return { ...server } }
const unit = (id: string, name: string) => ({ unit_id: id, group_id: 'g', unit_type: 'POND', name, code: name, status: 'ACTIVE', boxes: [] })
const base = (id: string, name: string, units: unknown[]) => ({ station_id: id, station_code: 'S', name, status: 'ACTIVE', pond_count: units.length, field_count: 0, whole_station: true, station_boxes: [], units })
const bases = () => [base(ids.station, '甲基地', [unit(ids.unit, '1 号塘')]), ...(oneBase ? [] : [base(ids.otherStation, '乙基地', [unit(ids.otherUnit, '2 号塘')])])]

function makeSerial(machine = ED1.uname_machine, model: { hardware: string } = ED1): Fake {
  const fake: Fake = { connected: true, onLost: null }
  Object.assign(fake, {
    activate: vi.fn(async () => fake), identify: vi.fn(async () => machine), tryWifi: vi.fn(async () => 'OK'), tryLte: vi.fn(async () => 'OK'),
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
    if (step === 'station-place') return { unit_id: BASE_UNIT, station_id: body.station_id }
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
it('塘很多时能搜：没点开的基地也找得到', async () => {
  oneBase = false
  const many = [base(ids.station, '甲基地', Array.from({ length: 14 }, (_, index) => unit('m' + index, `甲${index + 1} 号塘`))), base(ids.otherStation, '乙基地', [unit(ids.otherUnit, '2 号塘')])]
  request.mockImplementation(async (path: string) => path === '/bases' ? { items: many } : many.find(item => path.endsWith(item.station_id)))
  open('')
  fireEvent.change(await screen.findByRole('searchbox'), { target: { value: '乙基地 2号' } })
  expect(await button('2 号塘')).toBeVisible()
  await waitFor(() => expect(screen.queryByRole('button', { name: '甲基地' })).toBeNull())
})
it('直接装在基地上：选“基地气象站”，登记带着基地那个编号；刷新还在；装好去加气象站', async () => {
  const first = open('&template=WEATHER')
  fireEvent.click(await button('基地气象站'))
  await button('连接盒子')
  expect(screen.getByText('甲基地 / 基地气象站')).toBeVisible()
  expect([params().get('place'), params().get('station_id'), params().get('unit_id')]).toEqual(['STATION', ids.station, null])
  first.unmount()
  override['gateway-onboardings'] = body => server = session({ name: body.name, unit_id: BASE_UNIT })
  open('&place=STATION&template=WEATHER&station_id=' + ids.station); await connect()
  fireEvent.click(await button('安装'))
  await waitFor(() => expect(screen.getByText('连上网络')).toHaveAttribute('data-state', 'current'))
  const begin = mutate.mock.calls.find(([path]) => /gateway-onboardings(\?|$)/.test(path))!
  expect(JSON.stringify(begin)).toContain(BASE_UNIT)
  move('READY')
  fireEvent.click(await screen.findByRole('button', { name: '加探头' }, { timeout: 7000 }))
  expect([params().get('workspace'), params().get('device_id'), params().get('template'), params().get('place')]).toEqual(['add-probe', gateway, 'WEATHER', null])
}, 12000)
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
it('ED2 能选 4G 或 WiFi：选 4G 不用填 WiFi，没试通写明原因、不写盒子；ED1 没有这一项', async () => {
  serial = makeSerial(ED2.uname_machine, ED2)
  open(); await connect()
  expect(await screen.findByLabelText(/WiFi 名称/)).toBeVisible()
  fireEvent.click(screen.getByRole('radio', { name: '4G' }))
  expect(screen.queryByLabelText(/WiFi 名称/)).not.toBeInTheDocument()
  vi.mocked(serial.tryLte as () => Promise<string>).mockResolvedValueOnce('NO_SIM')
  fireEvent.click(await button('安装'))
  expect(await screen.findByText(/没读到 SIM 卡/)).toBeVisible()
  expect(calls).not.toContain('write')
  fireEvent.click(await button('接着装'))
  await waitFor(() => expect(calls).toContain('installation-report'))
  expect(serial.tryWifi).not.toHaveBeenCalled()
  expect((serial.install as unknown as { mock: { calls: unknown[][] } }).mock.calls[0][2]).toMatchObject({ lteApn: '', wifi: undefined })
  cleanup(); serial = makeSerial()
  server = null; open(); await connect()
  await button('安装')
  expect(screen.queryByText('联网方式')).not.toBeInTheDocument()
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
  expect(await screen.findByText('插的不是“1 号塘盒子”')).toBeVisible()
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
it('装回到基地上：带着水质探头的不行，只带气象站的可以', async () => {
  lookup = { state: 'DETACHED_SAME_BASE', gateway_id: ids.otherBox, name: '二号' }
  const page = request.getMockImplementation()!, at = '&place=STATION&station_id=' + ids.station
  let use_kind: 'WATER' | 'WEATHER' = 'WATER'
  request.mockImplementation(async (path: string, ...rest: unknown[]) => path.startsWith('/device-board/') ? boxDetail({ probes: [probeDetail({ use_kind })] }) : page(path, ...rest))
  const posts = () => request.mock.calls.filter(([, method]) => method === 'POST')
  const first = open(at); await connect(); fireEvent.click(await button('装到这里'))
  expect(await screen.findByText('水质和土壤探头要装在塘或地块的盒子上')).toBeVisible()
  expect(posts()).toEqual([])
  first.unmount(); use_kind = 'WEATHER'; serial = makeSerial()
  open(at); await connect(); fireEvent.click(await button('装到这里'))
  await waitFor(() => expect(posts()[0][2]).toMatchObject({ target_unit_id: BASE_UNIT }))
})
it('基地里还没有塘：管整个基地的人照样能选“基地气象站”，别人看不到这个基地', async () => {
  const page = request.getMockImplementation()!
  let whole_station = true
  const empty = () => ({ ...base(ids.station, '甲基地', []), whole_station })
  request.mockImplementation(async (path: string, ...rest: unknown[]) => path === '/bases' ? { items: [empty()], whole_company: false } : path.startsWith('/bases/') ? empty() : page(path, ...rest))
  const first = open('')
  expect(await button('基地气象站')).toBeVisible()
  first.unmount(); whole_station = false
  open('')
  expect(await screen.findByText('还没有塘或地块')).toBeVisible()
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
/** 两份名单分开给：普通那份有这口塘所有人的，initial 那份只有本人的。 */
const lists = (all: object[], mine: object[]) => {
  const before = read.getMockImplementation()!
  read.mockImplementation(async (path: string) => path.startsWith('/gateway-onboardings?') && !path.includes('others=true') ? path.includes('initial=true') ? mine : all : before(path))
}
it('别人正在装的不当成自己的：不给默认名称，不说能接着装，也不能拿来接着换', async () => {
  const { initial_access: _, ...foreign } = session({ name: '甲的盒子' })
  lists([foreign, { ...foreign, id: 'ready', gateway_id: ids.otherBox, phase: 'READY' }], [])
  others = [{ actor_name: '安装员甲', display_name: '甲的盒子', phase: 'DRAFT', expires_at: '2099-01-01T00:00:00Z', restartable: false }]
  const first = open()
  expect(await screen.findByText('安装员甲正在装“甲的盒子”')).toBeVisible()
  expect(screen.queryByText(/就能接着装/)).not.toBeInTheDocument()
  await connect()
  expect(await screen.findByLabelText(/盒子名称/)).toHaveValue('1 号塘盒子')
  first.unmount(); serial = makeSerial(); lookup = { state: 'INSTALLED', gateway_id: ids.otherBox, name: '甲的盒子', place: '甲基地 · 1 号塘' }
  open(`&replace=${ids.box}`); await connect()
  expect(await button('打开这台盒子')).toBeVisible()
  expect(screen.queryByRole('button', { name: '接着换' })).not.toBeInTheDocument()
})
it('从列表接着装甲却插了乙：先停下，点“改装这一台”才按新盒子装', async () => {
  server = session({ name: '甲盒子', phase: 'INSTALLING', version: 5 })
  open(inPond + `&device_id=${gateway}`)
  expect(await screen.findByText(/“甲盒子”要装到1 号塘，上次做到“写入程序”/)).toBeVisible()
  await connect()
  expect(await screen.findByText('插的不是“甲盒子”')).toBeVisible()
  expect(await button('换一台插上')).toBeEnabled()
  expect(serial.close).toHaveBeenCalled()
  expect(calls).toEqual([])
  serial = makeSerial()
  fireEvent.click(await button('改装这一台'))
  expect(await screen.findByLabelText(/盒子名称/)).toHaveValue('1 号塘盒子')
  expect(params().get('device_id')).toBeNull()
  expect(calls).toEqual([])
  fireEvent.click(await button('安装'))
  await waitFor(() => expect(calls).toEqual(['gateway-onboardings', 'probe', 'prepare', 'delivery', 'write', 'installation-report']))
})
it('从列表接着装别人没装完的甲：插的是它就能重新开始，插了另一台可重新开始的就停下', async () => {
  request.mockImplementation(async (path: string) => path === '/bases' ? { items: bases() } : path.startsWith('/bases/') ? bases()[0]
    : boxDetail({ box: boxInfo('INSTALLING', { name: '甲盒子', gateway_id: gateway, device_id: gateway }) }))
  lookup = { state: 'RESTARTABLE', session_id: 'other', name: '乙盒子', unit_id: ids.unit, unit_name: '1 号塘' }
  open(inPond + `&device_id=${gateway}`); await connect()
  expect(await screen.findByText('插的不是“甲盒子”')).toBeVisible()
  serial = makeSerial(); lookup = { ...lookup, session_id: ids.session, name: '甲盒子' }
  await connect('换一台插上')
  expect(await screen.findByLabelText(/盒子名称/)).toHaveValue('甲盒子')
})
it('等上线时重新连接失败，“重新连接”和“取消安装”还在', async () => {
  open(); await connect()
  vi.useFakeTimers({ shouldAdvanceTime: true })
  fireEvent.click(await button('安装'))
  await waitFor(() => expect(calls.at(-1)).toBe('installation-report'))
  await waitFor(() => expect(screen.getByText('连上网络')).toHaveAttribute('data-state', 'current'))
  await act(() => vi.advanceTimersByTimeAsync(181_000))
  serial = makeSerial(); (serial.activate as ReturnType<typeof vi.fn>).mockRejectedValue(new Error('盒子没有应答'))
  await connect('重新连接')
  expect(await screen.findByText('盒子没有应答')).toBeVisible()
  expect(await button('重新连接')).toBeEnabled()
  expect(await button('取消安装')).toBeEnabled()
})
it('刷新以后接回等上线那一步；没写完的写明是哪台，不插盒子也能取消', async () => {
  server = session({ name: '甲盒子', phase: 'WAITING_DEVICE', version: 6 })
  // 每次画面变动都看一眼：步骤条和内容要一起换，不先闪一下“连接盒子”
  const flashed: string[] = [], watch = new MutationObserver(() => {
    if (screen.queryByText('接上电源')) flashed.push('连接盒子的画面')
    if (screen.queryByText('连上网络') && current() !== '安装') flashed.push('步骤条还在' + current())
  })
  watch.observe(document.body, { childList: true, subtree: true, attributes: true })
  const first = open()
  await waitFor(() => expect(screen.getByText('连上网络')).toHaveAttribute('data-state', 'current'))
  watch.disconnect()
  expect(flashed).toEqual([])
  expect(current()).toBe('安装')
  expect(screen.queryByRole('button', { name: '连接盒子' })).not.toBeInTheDocument()
  expect(await button('取消安装')).toBeEnabled()
  move('READY')
  expect(await screen.findByRole('button', { name: '加探头' }, { timeout: 7000 })).toBeVisible()
  first.unmount(); server = session({ name: '甲盒子', phase: 'DRAFT' }); support.serial = false
  open()
  expect(await screen.findByText(/“甲盒子”要装到1 号塘/)).toBeVisible()
  fireEvent.click(await button('取消安装'))
  expect(await screen.findByText('正在收尾')).toBeVisible()
  expect(calls).toEqual(['cancel'])
  expect(choosePort).not.toHaveBeenCalled()
}, 12000)
it('上次登记结果不明，换成另一台可重新开始的盒子：用它自己的名称', async () => {
  open(); await connect()
  fireEvent.change(await screen.findByLabelText(/盒子名称/), { target: { value: '甲盒子' } })
  override['gateway-onboardings'] = () => { throw new Error('网络断了') }
  fireEvent.click(await button('安装'))
  await waitFor(() => expect(calls).toEqual(['gateway-onboardings']))
  act(() => { serial.connected = false; serial.onLost!() })
  serial = makeSerial(); const found = await (serial.probe as () => Promise<object>)()
  ;(serial.probe as ReturnType<typeof vi.fn>).mockResolvedValue({ ...found, uid: 'fedcba654321' })
  lookup = { state: 'RESTARTABLE', session_id: ids.session, name: '乙盒子', unit_id: ids.unit, unit_name: '1 号塘' }
  await connect()
  expect(await screen.findByLabelText(/盒子名称/)).toHaveValue('乙盒子')
  fireEvent.click(await button('接着装'))
  await waitFor(() => expect(mutate.mock.calls.find(([path]) => path.includes('/restart'))?.[2]).toMatchObject({ display_name: '乙盒子' }))
})
it('换新并报废旧盒子：接回来的先问一次再换，写明不能恢复，显示还没收到设置，收到后那句话自己消失', async () => {
  server = session({ gateway_id: ids.otherBox, name: '新盒子', phase: 'WAITING_DEVICE', version: 6 })
  const before = request.getMockImplementation()!
  let received = false
  request.mockImplementation(async (path: string, ...rest) => path.startsWith('/device-replacements') ? { replacement_id: 'r', state: 'DONE', steps: [], blocked: null, pending_reason: received ? null : '新盒子还没收到设置' } : before(path, ...rest))
  open(`&replace=${ids.box}&old_disposition=SCRAPPED`)
  await waitFor(() => expect(screen.getByText('连上网络')).toHaveAttribute('data-state', 'current'))
  move('READY')
  const go = await screen.findByRole('button', { name: '用这台换' }, { timeout: 7000 })
  expect(screen.getByText('旧盒子会报废，不能恢复')).toBeVisible()
  expect(request.mock.calls.some(([path]) => path === '/device-replacements')).toBe(false)
  fireEvent.click(go)
  expect(await screen.findByText('新盒子还没收到设置')).toBeVisible()
  expect(request).toHaveBeenCalledWith('/device-replacements', 'POST', expect.objectContaining({ new_gateway_id: ids.otherBox, old_disposition: 'SCRAPPED' }))
  // 页面在后台时不读，回到前台马上读
  const reads = () => request.mock.calls.filter(([path, method]) => path.startsWith('/device-replacements/') && method !== 'POST').length
  const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true)
  fireEvent(document, new Event('visibilitychange'))
  const before5 = reads()
  await act(() => new Promise(resolve => setTimeout(resolve, 5500)))
  expect(reads()).toBe(before5)
  received = true
  hidden.mockReturnValue(false); fireEvent(document, new Event('visibilitychange'))
  await waitFor(() => expect(screen.queryByText('新盒子还没收到设置')).not.toBeInTheDocument(), { timeout: 1000 })
  hidden.mockRestore()
}, 20000)
it('换好后新盒子又没装了：不再一直读', async () => {
  server = session({ gateway_id: ids.otherBox, name: '新盒子', phase: 'WAITING_DEVICE', version: 6 })
  const before = request.getMockImplementation()!
  request.mockImplementation(async (path: string, ...rest) => path.startsWith('/device-replacements') ? { replacement_id: 'r', state: 'DONE', steps: [], blocked: null, pending_reason: '新盒子还没收到设置', new_place: null } : before(path, ...rest))
  open(`&replace=${ids.box}&old_disposition=SCRAPPED`)
  await waitFor(() => expect(screen.getByText('连上网络')).toHaveAttribute('data-state', 'current'))
  move('READY')
  fireEvent.click(await screen.findByRole('button', { name: '用这台换' }, { timeout: 7000 }))
  expect(await screen.findByText('新盒子还没收到设置')).toBeVisible()
  await act(() => new Promise(resolve => setTimeout(resolve, 5500)))
  expect(request.mock.calls.filter(([path]) => path.startsWith('/device-replacements/'))).toHaveLength(0)
}, 20000)
it('甲在等上线时再装一台：重新选塘，乙登记成新的，甲的没被动；换新没有这个按钮', async () => {
  const first = session({ id: 'session-a', name: '甲盒子', phase: 'WAITING_DEVICE', version: 6 })
  const before = read.getMockImplementation()!
  read.mockImplementation(async (path: string) => path.startsWith('/gateway-onboardings?') && !path.includes('others=true') ? [first, ...(server ? [{ ...server }] : [])] : before(path))
  oneBase = false
  const page = open(`&replace=${ids.box}`)
  await waitFor(() => expect(screen.getByText('连上网络')).toHaveAttribute('data-state', 'current'))
  expect(screen.queryByRole('button', { name: '再装一台' })).not.toBeInTheDocument()
  page.unmount(); open()
  fireEvent.click(await button('再装一台'))
  expect(current()).toBe('放在哪')
  expect(params().get('station_id')).toBe(ids.station)
  fireEvent.click(await button('1 号塘'))
  await connect()
  override['gateway-onboardings'] = body => server = session({ id: 'session-b', gateway_id: ids.otherBox, name: body.name })
  fireEvent.change(await screen.findByLabelText(/盒子名称/), { target: { value: '乙盒子' } })
  fireEvent.click(await button('安装'))
  await waitFor(() => expect(calls).toEqual(['gateway-onboardings', 'probe', 'prepare', 'delivery', 'write', 'installation-report']))
  const sent = mutate.mock.calls.map(([path]) => path as string)
  expect(sent.filter(path => path.includes('/session-b/'))).toHaveLength(4)
  expect(sent.some(path => path.includes('/session-a'))).toBe(false)
})
it('名单没读到、插上正在等上线的盒子，它自己上线了：没点过按钮就不换', async () => {
  server = session({ gateway_id: ids.otherBox, name: '新盒子', phase: 'WAITING_DEVICE', version: 6 })
  lookup = { state: 'IN_PROGRESS_MINE', session_id: ids.session, unit_id: ids.unit, unit_name: '1 号塘' }
  const before = read.getMockImplementation()!
  let offline = true
  read.mockImplementation(async (path: string) => { if (offline && path.startsWith('/gateway-onboardings?')) throw new Error('断网'); return before(path) })
  open(`&replace=${ids.box}&old_disposition=SCRAPPED`); await connect()
  expect(await button('接着装')).toBeVisible()
  move('READY'); offline = false
  const go = await screen.findByRole('button', { name: '用这台换' }, { timeout: 7000 })
  expect(screen.getByText('旧盒子会报废，不能恢复')).toBeVisible()
  expect(request.mock.calls.some(([path]) => path === '/device-replacements')).toBe(false)
  fireEvent.click(go)
  await waitFor(() => expect(request).toHaveBeenCalledWith('/device-replacements', 'POST', expect.objectContaining({ old_disposition: 'SCRAPPED' })))
}, 12000)
it('名单外的旧 ED1：存储不够在登记前就说；后台没核对通过也不说成插错，不多登记', async () => {
  serial = makeSerial('HaaS506-ED1 module V2.9.9 with ESP32S3')
  const probe = serial.probe as ReturnType<typeof vi.fn>, found = await probe()
  probe.mockResolvedValue({ ...found, free_bytes: 1000 })
  const first = open(); await connect()
  expect(await screen.findByText('盒子剩余存储不够，不能安装。')).toBeVisible()
  expect(calls).toEqual([])
  first.unmount(); serial = makeSerial('HaaS506-ED1 module V2.9.9 with ESP32S3')
  override.probe = () => { throw Object.assign(new Error(), { reasonCode: 'ONBOARDING_DEVICE_NOT_COMPATIBLE' }) }
  open(); await connect(); fireEvent.click(await button('安装'))
  expect(await screen.findByText('盒子的型号或剩余存储没有通过核对，不能安装，请联系平台。')).toBeVisible()
  expect(screen.queryByRole('button', { name: '改装这一台' })).not.toBeInTheDocument()
  fireEvent.click(await button('接着装'))
  await waitFor(() => expect(calls).toEqual(['gateway-onboardings', 'probe', 'probe']))
  expect(await screen.findByText(/没有通过核对/)).toBeVisible()
})
