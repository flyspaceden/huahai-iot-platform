// 盒子页：抬头和按钮跟状态走，提示条，探头展开后能看能改，没装、已报废、按塘成员各少了什么。
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { FarmClient } from '../api/farm'
import { boxDetail, boxInfo, boxNetwork, deviceAccess, equipmentAccess, ids, networkDetail, ownerAccess, probeDetail, twoBusDetail, viewerAccess, workOrder } from '../test/devicesMock'
import type { BoxDetail, BoxState, DeviceAccess } from './devices.api'
import type { BoxDialogProps } from './dialogs/dialogProps'
import { BoxPage } from './BoxPage'
import { appStatus } from './box/BoxCards'

const api = vi.hoisted(() => ({ mode: 'api', read: vi.fn(), mutate: vi.fn() }))
vi.mock('../api', () => ({ adminApi: api }))
// 弹窗内容另有测试，这里只看打开的是哪个、带了什么
const stub = vi.hoisted(() => (title: string) => ({ probe, order, onDone }: BoxDialogProps) => <div role="dialog" aria-label={title}>{[probe?.name, order?.title].filter(Boolean).join()}<button onClick={() => onDone('弹窗做完了')}>做完</button><button onClick={() => onDone('盒子上线后会收到', { pending: true })}>做完但没收到</button></div>)
vi.mock('./dialogs/RemoveProbe', () => ({ RemoveProbeDialog: stub('取下探头') }))
vi.mock('./dialogs/ReplaceBox', () => ({ ReplaceBoxDialog: stub('换一台新盒子') }))
vi.mock('./dialogs/BoxCamera', () => ({ BoxCameraDialog: ({ onDone }: BoxDialogProps) => <button onClick={() => onDone('已写进盒子', { pending: false, written: 4 })}>USB 写好</button> }))
vi.mock('./dialogs/Report', () => ({ ReportDialog: stub('报修') }))
vi.mock('./dialogs/Upgrade', () => ({ UpgradeDialog: stub('升级程序') }))

const request = vi.fn()
const client = { request, organizationPath: (org: string, path: string) => `/organizations/${org}${path}` } as unknown as FarmClient
let detail: BoxDetail, configuration: ReturnType<typeof config>, sent: Array<{ path: string; body: Record<string, any>; key: string }>

const template = { template_id: 'test-water-a', version: 1, source_ref: 'x', blocks: [{ block_id: 'b', function: 3, start: 0, count: 2 }], outputs: [{ channel_key: 'temp', metric_code: 1, unit: '℃', block_id: 'b', register_offset: 0, data_type: 'f', byte_order: 'ABCD', scale: 1, offset: 0, reject_negative: false }, { channel_key: 'do', metric_code: 2, unit: 'mg/L', block_id: 'b', register_offset: 1, data_type: 'f', byte_order: 'ABCD', scale: 1, offset: 0, reject_negative: false }] }
const device = (over = {}) => ({ asset_id: 'probe-water-1', point_id: 'p', bus_id: 'rs485-1', modbus_address: 1, interval_seconds: 60, enabled: true, template, channels: [{ channel_id: 'c1', channel_key: 'temp', binding_revision: 1, enabled: true }, { channel_id: 'c2', channel_key: 'do', binding_revision: 1, enabled: false }], ...over })
const config = (devices = [device()]) => ({ desired_revision: 4, reported_revision: 4, sync_status: 'APPLIED', node_id: 'n', binding_current: true, payload: JSON.stringify({ schema: 'x', revision: 4, node_id: 'n', buses: [{ bus_id: 'rs485-1', baudrate: 9600, data_bits: 8, parity: 'N', stop_bits: 1 }], devices }) })
const failure = (reasonCode: string, status: number) => Object.assign(new Error('x'), { reasonCode, status })
const withState = (state: BoxState, over: Partial<BoxDetail> = {}) => boxDetail({ box: boxInfo(state), ...over })
const missing = () => boxDetail({ box: boxInfo('NOT_INSTALLED'), unit: null, probes: [] })

beforeEach(() => {
  detail = boxDetail(); configuration = config(); sent = []
  window.history.replaceState(null, '', '/?workspace=device&device_id=' + ids.box)
  request.mockReset().mockImplementation(async (path: string, method = 'GET') => {
    if (method === 'GET' && path.includes('/device-board/')) return structuredClone(detail)
    if (path.endsWith('/configuration-syncs')) return { change_id: null, boxes: [{ gateway_id: ids.box, saved: true, pending_reason: null }] }
    throw failure('RESOURCE_NOT_FOUND', 404)
  })
  api.read.mockReset().mockImplementation(async (path: string) => {
    if (path.includes('/configuration')) return configuration
    if (path.includes('/gateway-install-bundles')) return [{ bundle_id: 'b', version: '2.2.0', latest: true, hardware: 'ED1-V2' }, { bundle_id: 'a', version: '2.1.0', latest: false, hardware: 'ED1-V2' }]
    if (path.includes('/diagnostic-reads/')) return { request_id: 'r', status: 'FAILED', error_code: 'SENSOR_RESPONSE_TIMEOUT', raw_frame_hex: null, observed_at_ms: null }
    throw failure('RESOURCE_NOT_FOUND', 404)
  })
  api.mutate.mockReset().mockImplementation(async (path: string, _method: string, body: Record<string, unknown>, options?: { idempotencyKey: string }) => {
    sent.push({ path, body, key: options?.idempotencyKey ?? '' })
    return path.includes('/diagnostic-reads') ? { request_id: 'r', status: 'SENT' } : {}
  })
})

async function open(access: DeviceAccess = ownerAccess()) {
  const view = render(<BoxPage client={client} org={ids.org} deviceId={ids.box} access={access} />)
  await screen.findByRole('heading', { level: 1 })
  return view
}
const button = (name: string | RegExp) => screen.queryByRole('button', { name })
const expand = (name = /^水质探头/) => fireEvent.click(screen.getByRole('button', { name }))

it.each<[BoxState, string, string | null]>([
  ['OFFLINE', '2 天没有联系，先看电源和网络', '查原因'], ['NO_PROBE', '盒子已上线，还没有探头', '加探头'], ['NEEDS_REVIEW', '安装记录对不上', '核对'],
  ['INSTALLING', '上次做到“连上网络”', '接着装'], ['ACCESS_STOPPED', '平台停了这台盒子的接入，数据进不来，请联系平台', null],
])('抬头跟状态走：%s', async (state, text, action) => {
  detail = withState(state)
  await open()
  expect(screen.getByText(text)).toBeVisible()
  if (action) expect(within(screen.getByText(text).parentElement!).getByRole('button')).toHaveTextContent(action)
  else expect(button('去接入排查')).toBeNull()
})

it('接入凭据快到期：顶上提醒，平台人员能去接入排查；技术详情写到期日', async () => {
  const one = boxDetail()
  detail = { ...one, notices: [{ code: 'CREDENTIAL_EXPIRY', text: '接入凭据 1 月 8 日到期', action: 'TROUBLESHOOT' }], technical: { ...one.technical!, credential_state: 'EXPIRING', credential_expires_at: '2027-01-08T02:00:00Z' } }
  const view = await open()
  expect(screen.getByText('接入凭据 1 月 8 日到期')).toBeVisible()
  expect(screen.getByText('有效，2027 年 1 月 8 日到期')).toBeInTheDocument()
  expect(button('去接入排查')).toBeNull()
  view.unmount()
  await open(deviceAccess([], [], true))
  fireEvent.click(button('去接入排查')!)
  expect(new URLSearchParams(window.location.search).get('workspace')).toBe('access-check')
})

it('从基地页点按钮进来：直接打开那件事，只开一次；状态已经变了就不开', async () => {
  const link = () => window.history.replaceState(null, '', `/?workspace=device&device_id=${ids.box}&act=DIAGNOSE`)
  detail = withState('OFFLINE'); link()
  const view = await open()
  expect(await screen.findByRole('dialog')).toBeInTheDocument()
  expect(window.location.search).not.toContain('act=')
  view.unmount()
  detail = withState('NEEDS_REVIEW'); link()
  await open()
  expect(screen.queryByRole('dialog')).toBeNull()
})

it('点“查原因”进来时盒子已恢复：之后重读又离线了，也不自己弹', async () => {
  window.history.replaceState(null, '', `/?workspace=device&device_id=${ids.box}&act=DIAGNOSE`)
  await open()
  fireEvent.click(button('报修')!)
  detail = withState('OFFLINE')
  fireEvent.click(screen.getByRole('button', { name: '做完' }))
  expect(await screen.findByRole('button', { name: '查原因' })).toBeVisible()
  expect(screen.queryByRole('dialog')).toBeNull()
})

it('只能看的人没有按钮；平台人员能去接入排查', async () => {
  detail = withState('NEEDS_REVIEW')
  const view = await open(viewerAccess())
  expandAll()
  for (const name of ['核对', '报修', '加探头', '校准', '改地址', '停用', '取下', '当场读一次', '换地方', '拆回或报废', '改名称']) expect(button(name)).toBeNull()
  view.unmount()
  detail = withState('ACCESS_STOPPED')
  await open(deviceAccess([], [], true))
  expect(button('去接入排查')).toBeVisible()
  fireEvent.click(button('去接入排查')!)
  const asked = new URLSearchParams(window.location.search)
  expect([asked.get('workspace'), asked.get('q')]).toEqual(['access-check', detail.box.serial_no])
})
const expandAll = () => screen.getAllByRole('button', { expanded: false }).forEach(item => fireEvent.click(item))

it('提示条：再发一次直接发；取下带着探头，换新盒子带着维修单', async () => {
  detail = boxDetail({ notices: [
    { code: 'SETTINGS_REJECTED', text: '盒子没有接受最新设置', action: 'RESEND' },
    { code: 'ORDER_FOLLOW_UP', text: '探头写了报废，还没取下', action: 'REMOVE_PROBE', device_id: ids.probe, order_id: ids.order },
    { code: 'ORDER_FOLLOW_UP', text: '盒子写了换新', action: 'REPLACE_BOX', order_id: ids.order },
  ], orders: [workOrder()] })
  await open()
  fireEvent.click(button('取下探头')!)
  expect(screen.getByRole('dialog', { name: '取下探头' })).toHaveTextContent('水质探头,指示灯不亮')
  fireEvent.click(button('做完')!)
  expect(await screen.findByText('弹窗做完了')).toBeVisible()
  const notice = screen.getByText('盒子写了换新').parentElement!
  fireEvent.click(within(notice).getByRole('button', { name: '换一台新盒子' }))
  expect(screen.getByRole('dialog', { name: '换一台新盒子' })).toHaveTextContent('指示灯不亮')
  fireEvent.click(button('做完')!)
  fireEvent.click(button('再发一次')!)
  expect(await screen.findByText('设置已存好，盒子联网后会收到')).toBeVisible()
  expect(request.mock.calls.some(([path, method]) => method === 'POST' && path.endsWith(`/gateways/${ids.box}/configuration-syncs`))).toBe(true)
})

it('探头写了换新、旧的还没取下：取下后接着加新的，先选好旧的型号；盒子还没收到就先看提示', async () => {
  detail = boxDetail({ notices: [{ code: 'ORDER_FOLLOW_UP', text: '探头写了换新，旧的还没取下', action: 'REMOVE_PROBE', device_id: ids.probe, order_id: ids.order }], orders: [workOrder({ device_kind: 'SENSOR', device_id: ids.probe, resolution: 'REPLACED' })] })
  await open()
  fireEvent.click(button('取下探头')!)
  fireEvent.click(button('做完但没收到')!)
  fireEvent.click(await screen.findByRole('button', { name: '加新探头' }))
  const query = new URLSearchParams(window.location.search)
  expect([query.get('workspace'), query.get('device_id'), query.get('template')]).toEqual(['add-probe', ids.box, 'test-water-a@1'])
})

it('再发一次没存上、弹窗做完但盒子还没收到：都用提醒样式，原因说大白话', async () => {
  detail = boxDetail({ notices: [{ code: 'SETTINGS_REJECTED', text: '盒子没有接受最新设置', action: 'RESEND' }] })
  const respond = request.getMockImplementation()!
  request.mockImplementation(async (path, method) => path.endsWith('/configuration-syncs') ? { change_id: null, boxes: [{ gateway_id: ids.box, saved: false, pending_reason: 'MODBUS_ADDRESS_CONFLICT' }] } : respond(path, method))
  await open()
  fireEvent.click(button('再发一次')!)
  expect(await screen.findByText('设置还没存上：同一路上已经有探头用了这个地址，请先给其中一只改地址。')).toHaveAttribute('data-tone', 'warn')
  fireEvent.click(button('报修')!)
  fireEvent.click(button('做完但没收到')!)
  expect(await screen.findByText('盒子上线后会收到')).toHaveAttribute('data-tone', 'warn')
})

it('再发一次：这台存好了、只有探头原来的盒子没存上，不说这台没存上', async () => {
  detail = boxDetail({ notices: [{ code: 'SETTINGS_REJECTED', text: '盒子没有接受最新设置', action: 'RESEND' }] })
  const respond = request.getMockImplementation()!
  request.mockImplementation(async (path, method) => path.endsWith('/configuration-syncs') ? { change_id: null, boxes: [{ gateway_id: ids.box, saved: true, pending_reason: null }, { gateway_id: ids.order, saved: false, pending_reason: '盒子正忙，请稍后再发一次。' }] } : respond(path, method))
  await open()
  fireEvent.click(button('再发一次')!)
  expect(await screen.findByText('这台的设置已存好，探头原来的盒子还没存上：盒子正忙，请稍后再发一次。')).toHaveAttribute('data-tone', 'warn')
  expect(screen.queryByText(/^设置还没存上/)).toBeNull()
})

it('读得太勤存不上：说大白话；最近一次校准不合格写出来', async () => {
  const probe = probeDetail()
  detail = boxDetail({ probes: [{ ...probe, calibrations: [{ ...probe.calibrations[0], outcome: 'FAIL' }] }] })
  await open()
  expand()
  expect(screen.getByText('溶解氧不合格')).toBeVisible()
  api.mutate.mockRejectedValueOnce(Object.assign(new Error('采样计划超过总线通信预算，请延长周期或拆分到另一盒子。'), { reasonCode: 'BUS_CAPACITY_EXCEEDED', status: 409 }))
  fireEvent.change(screen.getByLabelText('多久读一次'), { target: { value: '30' } })
  expect(await screen.findByRole('alert')).toHaveTextContent('读得太勤，盒子忙不过来')
})

it('探头展开：读数、间隔、校准、接在哪；只有一路的不写第几路', async () => {
  const view = await open()
  expect(button('当场读一次')).toBeNull()
  expand()
  expect(screen.getByText('24.6 ℃')).toBeVisible()
  expect(screen.getByLabelText('多久读一次')).toHaveDisplayValue('1 分钟')
  expect(screen.getByText(/11-20$/)).toBeVisible()
  expect(screen.getByText('地址 1')).toBeVisible()
  expect(screen.queryByText(/第 1 路/)).toBeNull()
  view.unmount()
  detail = twoBusDetail()
  await open()
  expand(/^土壤探头/)
  expect(screen.getByText('第 2 路，地址 1')).toBeVisible()
})

it('改间隔：只改这一只的这一项；不确定存上没有时，用原编号、原内容再发', async () => {
  detail = boxDetail({ probes: [probeDetail({ interval_seconds: 45 })] })
  await open()
  expand()
  const select = screen.getByLabelText('多久读一次')
  expect(select).toHaveDisplayValue('45 秒')
  api.mutate.mockImplementationOnce(async (path, _method, body, options) => { sent.push({ path, body, key: options.idempotencyKey }); throw failure('NETWORK_UNAVAILABLE', 0) })
  fireEvent.change(select, { target: { value: '300' } })
  fireEvent.click(await screen.findByRole('button', { name: '再试一次' }))
  expect(await screen.findByText('水质探头改成每 5 分钟读一次')).toBeVisible()
  expect(sent).toHaveLength(2)
  expect(sent[1]).toEqual(sent[0])
  expect(sent[0].body).toMatchObject({ expected_revision: 4, unit_id: ids.unit })
  expect(sent[0].body.desired.devices).toEqual([device({ interval_seconds: 300 })])
})

it('有设置没发到盒子时改不了间隔：说先点“再发一次”', async () => {
  await open()
  expand()
  api.mutate.mockRejectedValueOnce(failure('PUBLISHED_TEMPLATE_UNTRUSTED', 422))
  fireEvent.change(screen.getByLabelText('多久读一次'), { target: { value: '300' } })
  expect(await screen.findByRole('alert')).toHaveTextContent('点“再发一次”')
})

it('停用只关探头这一级；以前按通道停用的，恢复时把通道打开', async () => {
  const view = await open()
  expand()
  fireEvent.click(button('停用')!)
  await screen.findByText('水质探头已停用，不再读')
  expect(sent[0].body.desired.devices).toEqual([device({ enabled: false })])
  view.unmount()
  const off = device().channels.map(channel => ({ ...channel, enabled: false }))
  configuration = config([device({ channels: off })])
  detail = boxDetail({ probes: [probeDetail({ state: 'DISABLED', state_label: '已停用' })] })
  await open()
  expand()
  expect(button('当场读一次')).toBeDisabled()
  fireEvent.click(button('恢复使用')!)
  await screen.findByText('水质探头已恢复使用')
  expect(sent[1].body.desired.devices[0].channels.map((channel: { enabled: boolean }) => channel.enabled)).toEqual([true, true])
})

it('探头没数据：当场读一次展开那只，没读到按顺序列出要看的；离线时不能读', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  try {
    detail = withState('PROBE_NO_DATA')
    const view = await open()
    fireEvent.click(button('当场读一次')!)
    await waitFor(() => expect(sent).toHaveLength(1))
    expect(sent[0].body).toMatchObject({ bus_id: 'rs485-1', address: 1 })
    expect(screen.getAllByRole('button', { name: '当场读一次' }).every(item => (item as HTMLButtonElement).disabled)).toBe(true)
    await act(async () => { await vi.advanceTimersByTimeAsync(2100) })
    const list = await screen.findByRole('list', { name: '排查清单' })
    expect(within(list).getAllByRole('listitem').map(item => item.textContent!.split('：')[0])).toEqual(['供电', 'A/B 线', '共地', '地址', '波特率'])
    view.unmount()
    detail = withState('OFFLINE')
    await open()
    expand()
    expect(button('当场读一次')).toBeDisabled()
  } finally { vi.useRealTimers() }
})

it('查原因：按型号说 WiFi 或天线；再看看只是重读，没恢复就还是离线', async () => {
  detail = withState('OFFLINE')
  await open()
  fireEvent.click(button('查原因')!)
  const drawer = screen.getByRole('dialog', { name: '查原因' })
  expect(drawer).toHaveTextContent('天线和 SIM 卡')
  expect(drawer).not.toHaveTextContent('WiFi')
  expect(drawer).toHaveTextContent('等两分钟，看有没有连回来')
  fireEvent.click(within(drawer).getByRole('button', { name: '重启好了，再看看' }))
  expect(await screen.findByText('盒子还没有联系上。')).toBeVisible()
  detail = boxDetail()
  fireEvent.click(within(drawer).getByRole('button', { name: '重启好了，再看看' }))
  expect(await screen.findByText('盒子联系上了')).toBeVisible()
  expect(screen.queryByRole('dialog')).toBeNull()
})

it.each([['ACCESS_STOPPED', /平台停了这台盒子的接入/], ['NOT_INSTALLED', /盒子现在是“没装”/]] as const)('再看看：状态变成 %s 不算联系上', async (state, text) => {
  detail = withState('OFFLINE')
  await open()
  fireEvent.click(button('查原因')!)
  const drawer = screen.getByRole('dialog', { name: '查原因' })
  detail = withState(state)
  fireEvent.click(within(drawer).getByRole('button', { name: '重启好了，再看看' }))
  expect(await within(drawer).findByText(text)).toBeVisible()
  expect(screen.queryByText('盒子联系上了')).toBeNull()
})

it('WiFi 盒子：没有改 WiFi 权限的人不显示空的一行', async () => {
  detail = twoBusDetail()
  const view = await open(viewerAccess())
  expect(screen.getByText('型号')).toBeVisible()
  expect(screen.queryByText('WiFi')).toBeNull()
  view.unmount()
  await open()
  expect(screen.getByText('WiFi')).toBeVisible()
})

it('WiFi 名称没有改 WiFi 权限的人也能看，但没有“改”', async () => {
  const one = twoBusDetail()
  detail = { ...one, settings: { ...one.settings, wifi_ssid_hex: 'e69e9ce59bad2d322e3447' } }
  await open(viewerAccess())
  const row = screen.getByText('WiFi').closest('.box-line') as HTMLElement
  expect(row).toHaveTextContent('果园-2.4G')
  expect(within(row).queryByRole('button', { name: '改 WiFi' })).toBeNull()
})

it('wifi row shows the name with edit', async () => {
  const one = twoBusDetail()
  detail = { ...one, settings: { ...one.settings, wifi_ssid_hex: 'e69e9ce59bad2d322e3447' } }
  await open()
  const row = screen.getByText('WiFi').closest('.box-line') as HTMLElement
  expect(row).toHaveTextContent('果园-2.4G')
  expect(within(row).getByRole('button', { name: '改 WiFi' })).toBeVisible()
})

it('wifi row without name shows only edit', async () => {
  detail = twoBusDetail()
  await open()
  const row = screen.getByText('WiFi').closest('.box-line') as HTMLElement
  expect(row.querySelector('.box-line__value')).toBeEmptyDOMElement()
  expect(within(row).getByRole('button', { name: '改 WiFi' })).toBeVisible()
})

it('有新程序才提示升级', async () => {
  await open()
  fireEvent.click(await screen.findByRole('button', { name: '升级到 2.2.0' }))
  expect(screen.getByRole('dialog', { name: '升级程序' })).toBeVisible()
})

it('升级时自己更新：盒子做完就显示新程序，开始时那句话收起来', async () => {
  const one = boxDetail()
  await open()
  fireEvent.click(await screen.findByRole('button', { name: '升级到 2.2.0' }))
  vi.useFakeTimers()
  try {
    detail = { ...one, settings: { ...one.settings, app: { ...one.settings.app!, status: 'PENDING_RELEASE' } } }
    fireEvent.click(screen.getByRole('button', { name: '做完' }))
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(screen.getByText('正在升级，约 3 分钟')).toBeVisible()
    expect(screen.queryByRole('button', { name: '升级到 2.2.0' })).toBeNull()
    for (const state of ['DELAYED', 'OFFLINE'] as const) expect(appStatus('PENDING_RELEASE', state)).toBe('等盒子联网后升级')
    expect(screen.getByText('弹窗做完了')).toBeVisible()
    detail = { ...one, settings: { ...one.settings, app: { ...one.settings.app!, status: 'HEALTHY', active_version: '2.2.0' } } }
    await act(async () => { await vi.advanceTimersByTimeAsync(10_000) })
    expect(within(screen.getByRole('region', { name: '设置' })).getByText('2.2.0')).toBeVisible()
    expect(screen.queryByText('弹窗做完了')).toBeNull()
    const reads = request.mock.calls.length
    await act(async () => { await vi.advanceTimersByTimeAsync(30_000) })
    expect(request.mock.calls).toHaveLength(reads)
  } finally { vi.useRealTimers() }
})

/** 盒子停在“等待升级”，走 ms 毫秒，看重读了几次。 */
const PENDING = (one: BoxDetail): BoxDetail => ({ ...one, settings: { ...one.settings, app: { ...boxDetail().settings.app!, status: 'PENDING_RELEASE' } } })
const readsIn = async (ms: number) => { const before = request.mock.calls.length; await act(async () => { await vi.advanceTimersByTimeAsync(ms) }); return request.mock.calls.length - before }

it('升级做完只收起升级那句：取下旧探头后的“加新探头”还在', async () => {
  const one = boxDetail()
  detail = PENDING(boxDetail({ notices: [{ code: 'ORDER_FOLLOW_UP', text: '探头写了换新，旧的还没取下', action: 'REMOVE_PROBE', device_id: ids.probe, order_id: ids.order }], orders: [workOrder({ device_kind: 'SENSOR', device_id: ids.probe, resolution: 'REPLACED' })] }))
  await open()
  vi.useFakeTimers()
  try {
    fireEvent.click(button('取下探头')!); fireEvent.click(button('做完但没收到')!)
    expect(button('加新探头')).toBeVisible()
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    detail = { ...one, settings: { ...one.settings, app: { ...one.settings.app!, status: 'HEALTHY', active_version: '2.2.0' } } }
    expect(await readsIn(10_000)).toBeGreaterThan(0)
    expect(within(screen.getByRole('region', { name: '设置' })).getByText('2.2.0')).toBeVisible()
    expect(button('加新探头')).toBeVisible()
  } finally { vi.useRealTimers() }
})

it.each([['没装', () => missing()], ['已报废', () => boxDetail({ box: boxInfo('SCRAPPED'), unit: null, probes: [] })]])('%s的盒子停在等待升级：不自己刷', async (_name, make) => {
  detail = PENDING(make())
  vi.useFakeTimers()
  try {
    render(<BoxPage client={client} org={ids.org} deviceId={ids.box} access={ownerAccess()} />)
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(screen.getByRole('heading', { level: 1 })).toBeVisible()
    expect(await readsIn(60_000)).toBe(0)
  } finally { vi.useRealTimers() }
})

it('页面在后台时不刷，回到前台马上读一次', async () => {
  detail = PENDING(boxDetail())
  const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
  vi.useFakeTimers()
  try {
    render(<BoxPage client={client} org={ids.org} deviceId={ids.box} access={ownerAccess()} />)
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(await readsIn(10_000)).toBe(1)
    hidden.mockReturnValue(true); fireEvent(document, new Event('visibilitychange'))
    expect(await readsIn(60_000)).toBe(0)
    const before = request.mock.calls.length
    hidden.mockReturnValue(false); fireEvent(document, new Event('visibilitychange'))
    expect(request.mock.calls.length - before).toBe(1)
    expect(await readsIn(10_000)).toBe(1)
  } finally { vi.useRealTimers(); hidden.mockRestore() }
})

it('联网方式：盒子程序太旧时，能改的人也从这里进；别人看到的和原来一样', async () => {
  const one = twoBusDetail(), wifi_ssid_hex = 'e7a4bae4be8be69e9ce59bad'
  const settings = (network?: ReturnType<typeof boxNetwork>) => ({ ...one, settings: { ...one.settings, wifi_ssid_hex, network } })
  const html = () => screen.getByRole('region', { name: '设置' }).innerHTML
  detail = settings()
  const view = await open(viewerAccess()), before = html()
  view.unmount()
  detail = settings(boxNetwork({ support: 'UNSUPPORTED', seal_key: null, desired: null, reported: null }))
  const again = await open(viewerAccess())
  expect(html()).toBe(before)
  again.unmount()
  await open()
  expect(screen.getByText('联网方式').closest('.box-line')).toHaveTextContent('WiFi：示例果园')
  expect(button('改 WiFi')).toBeNull()
  fireEvent.click(button('改联网方式')!)
  expect(screen.getByRole('dialog', { name: '联网方式' })).toBeVisible()
})

it('联网方式：旧程序改成只用 WiFi，盒子报上来的就是这个 WiFi 时，不再等 USB', async () => {
  const one = twoBusDetail(), hex = 'e7a4bae4be8be69e9ce59bad'
  const show = async (primary: 'WIFI' | 'LTE', wifi_ssid_hex: string) => {
    detail = { ...one, settings: { ...one.settings, wifi_ssid_hex, network: boxNetwork({ support: 'UNSUPPORTED', reported: null, desired: { ...boxNetwork().desired!, primary, backup: false, wifi_ssid_hex: primary === 'WIFI' ? hex : null, via: 'USB', status: 'PENDING' } }) } }
    const view = await open(), text = screen.getByText('联网方式').closest('.box-line')!.textContent
    view.unmount()
    return text
  }
  expect(await show('WIFI', hex)).toContain('WiFi：示例果园')
  expect(await show('WIFI', 'e7a4ba')).toContain('等现场用 USB 写入')
  expect(await show('LTE', hex)).toContain('等现场用 USB 写入')
})

it('用 USB 换程序：两项权限都有才给，ED1 没有', async () => {
  detail = twoBusDetail()
  const farm = ['collection.read', 'collection.deploy']
  for (const [codes, shown] of [[['gateway:create', 'gateway:update'], true], [['gateway:create'], false], [['gateway:update'], false]] as const) {
    const view = await open(deviceAccess([...codes], farm))
    expect(!!button('用 USB 换程序')).toBe(shown)
    view.unmount()
  }
  // 升级卡住时要能用 USB 救
  detail = PENDING(detail)
  const stuck = await open(deviceAccess(['gateway:create', 'gateway:update'], farm))
  expect(button('用 USB 换程序')).toBeVisible()
  stuck.unmount()
  detail = boxDetail()
  await open()
  expect(button('用 USB 换程序')).toBeNull()
})

it('联网方式：一行代替原来的 WiFi；没有改 WiFi 权限的人只能看，也不能再试', async () => {
  const one = boxNetwork()
  detail = networkDetail({ desired: { ...one.desired!, status: 'FAILED', reason_code: 'WIFI_AUTH_FAILED', can_retry: true } })
  const view = await open(viewerAccess())
  const row = () => screen.getByText('联网方式').closest('.box-line') as HTMLElement
  expect(row()).toHaveTextContent('没换成，仍在用 4G：密码不对')
  expect(within(row()).queryByRole('button')).toBeNull()
  expect(screen.queryByText('WiFi')).toBeNull()
  view.unmount()
  await open()
  const respond = request.getMockImplementation()!
  request.mockImplementation(async (path, method, body) => path.endsWith('/network-settings/retries') ? boxNetwork() : respond(path, method, body))
  fireEvent.click(within(row()).getByRole('button', { name: '再试一次' }))
  expect(await screen.findByText('已让盒子再试一次')).toBeVisible()
  fireEvent.click(within(row()).getByRole('button', { name: '改联网方式' }))
  expect(screen.getByRole('dialog', { name: '联网方式' })).toBeVisible()
})

it.each([['只有加盒子', ['gateway:create'], ['collection.read']], ['只有农事的装盒子', [], ['collection.read', 'collection.deploy']]])('联网方式：%s权限的人没有“改”和“再试一次”', async (_name, backend, farm) => {
  const one = boxNetwork()
  detail = networkDetail({ desired: { ...one.desired!, status: 'FAILED', reason_code: 'LTE_NO_SIM', can_retry: true } })
  await open(deviceAccess(backend, farm))
  expect(within(screen.getByText('联网方式').closest('.box-line') as HTMLElement).queryByRole('button')).toBeNull()
})

it('盒子不支持时，旧的“改 WiFi”仍只看加盒子权限', async () => {
  detail = twoBusDetail()
  await open(deviceAccess(['gateway:create'], ['collection.read']))
  expect(button('改 WiFi')).toBeVisible()
})

it.each([['LTE', '天线和 SIM 卡', 'WiFi 换了名字'], ['WIFI', 'WiFi 换了名字', '天线和 SIM 卡']] as const)('查原因：盒子报过联网情况就按实际在用的 %s 说', async (link, said, unsaid) => {
  const one = networkDetail({ reported: { ...boxNetwork().reported!, link } })
  detail = { ...one, box: boxInfo('OFFLINE') }
  await open()
  fireEvent.click(button('查原因')!)
  const drawer = screen.getByRole('dialog', { name: '查原因' })
  expect(drawer).toHaveTextContent(said)
  expect(drawer).not.toHaveTextContent(unsaid)
})

it.each([['NETWORK_RETRY_UNAVAILABLE', '现在不能再试，请重新填写后保存'], ['NETWORK_SWITCH_UNSUPPORTED', '这台盒子的程序还不支持，请先升级或用 USB 改']])('再试一次被拒绝（%s）：说清楚并重读，不说“还不确定”', async (code, text) => {
  const one = boxNetwork()
  detail = networkDetail({ desired: { ...one.desired!, status: 'FAILED', reason_code: 'LTE_NO_SIM', can_retry: true } })
  await open()
  const respond = request.getMockImplementation()!
  request.mockImplementation(async (path, method, body) => { if (path.endsWith('/network-settings/retries')) throw failure(code, 409); return respond(path, method, body) })
  detail = networkDetail()
  fireEvent.click(button('再试一次')!)
  expect(await screen.findByText(text)).toHaveAttribute('data-tone', 'warn')
  expect(await screen.findByText('4G，信号好')).toBeVisible()
  expect(screen.queryByText(/还不确定/)).toBeNull()
})

it.each(['ACCESS_STOPPED', 'NOT_INSTALLED', 'SCRAPPED'] as const)('联网方式：%s 的盒子不拿旧报告说“信号好”“等盒子来取”', async state => {
  for (const status of ['APPLIED', 'PENDING'] as const) {
    detail = { ...networkDetail({ desired: { ...boxNetwork().desired!, status } }), box: boxInfo(state) }
    const view = await open()
    expect(screen.getByText('离线前用 4G')).toBeVisible()
    view.unmount()
  }
})

it.each([['离线', 'OFFLINE', 'REMOTE'], ['等 USB', 'NORMAL', 'USB'], ['接入已停', 'ACCESS_STOPPED', 'REMOTE']] as const)('联网方式：%s时不自己刷', async (_name, state, via) => {
  detail = { ...networkDetail({ desired: { ...boxNetwork().desired!, status: 'PENDING', via } }), box: boxInfo(state) }
  vi.useFakeTimers()
  try {
    render(<BoxPage client={client} org={ids.org} deviceId={ids.box} access={ownerAccess()} />)
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(await readsIn(60_000)).toBe(0)
  } finally { vi.useRealTimers() }
})

it('联网方式：USB 写好以后接着刷，盒子报上来就停；10 分钟还没报也停', async () => {
  detail = networkDetail({ desired: { ...boxNetwork().desired!, status: 'PENDING', via: 'USB' } })
  detail.box = boxInfo('OFFLINE')
  vi.useFakeTimers()
  try {
    render(<BoxPage client={client} org={ids.org} deviceId={ids.box} access={ownerAccess()} />)
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    const write = async () => { fireEvent.click(button('改相机设置')!); fireEvent.click(button('USB 写好')!); await act(async () => { await vi.advanceTimersByTimeAsync(0) }) }
    await write()
    expect(screen.getByText('已写进盒子，等它重启后报上来')).toBeVisible()
    expect(await readsIn(30_000)).toBe(3)
    detail = networkDetail()
    expect(await readsIn(10_000)).toBe(1)
    expect(screen.getByText('4G，信号好')).toBeVisible()
    expect(await readsIn(60_000)).toBe(0)
    detail = networkDetail({ desired: { ...boxNetwork().desired!, status: 'PENDING', via: 'USB' } })
    await write()
    await readsIn(10 * 60_000)
    expect(await readsIn(60_000)).toBe(0)
    expect(screen.getByText('已写进盒子，还没联系上')).toBeVisible()
    // 写好以后又存了新的一版：写进去的不是这一版
    detail = networkDetail({ desired: { ...boxNetwork().desired!, version: 5, status: 'PENDING', via: 'USB' } })
    await write()
    expect(screen.getByText('等现场用 USB 写入')).toBeVisible()
    expect(await readsIn(30_000)).toBe(0)
  } finally { vi.useRealTimers() }
})

it('联网方式：等盒子来取时自己刷新，换好就停', async () => {
  const one = boxNetwork()
  detail = networkDetail({ desired: { ...one.desired!, status: 'PENDING' } })
  vi.useFakeTimers()
  try {
    render(<BoxPage client={client} org={ids.org} deviceId={ids.box} access={ownerAccess()} />)
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(screen.getByText('等盒子来取（1 到 10 分钟）')).toBeVisible()
    detail = networkDetail()
    expect(await readsIn(10_000)).toBe(1)
    expect(screen.getByText('4G，信号好')).toBeVisible()
    expect(await readsIn(30_000)).toBe(0)
  } finally { vi.useRealTimers() }
})

it('没装的盒子：能装上和报废，没有当场读、改地址、校准、升级', async () => {
  detail = { ...missing(), probes: [probeDetail()] }
  await open()
  expand()
  expect(button('装到塘或地块')).toBeVisible()
  expect(button('报废')).toBeVisible()
  for (const name of ['当场读一次', '改地址', '校准', '停用', /^升级到/, '换一台新盒子', '改通信参数']) expect(button(name)).toBeNull()
  expect(api.read).not.toHaveBeenCalled()
})

it('已报废的只能看', async () => {
  detail = boxDetail({ box: boxInfo('SCRAPPED'), unit: null, probes: [] })
  await open()
  expect(screen.getAllByRole('button').map(item => item.textContent)).toEqual(['‹ 设备'])
})

it('已报废的盒子上还有探头：只能取下', async () => {
  detail = boxDetail({ box: boxInfo('SCRAPPED'), unit: null, probes: [probeDetail()] })
  await open()
  const before = screen.getAllByRole('button').length
  expand()
  expect(screen.getAllByRole('button')).toHaveLength(before + 1)
  fireEvent.click(button('取下')!)
  expect(screen.getByRole('dialog', { name: '取下探头' })).toBeVisible()
})

it('没有这台设备，或者看不到', async () => {
  request.mockRejectedValue(failure('RESOURCE_NOT_FOUND', 404))
  render(<BoxPage client={client} org={ids.org} deviceId={ids.box} access={ownerAccess()} />)
  expect(await screen.findByText('没有这台设备，或者你看不到它')).toBeVisible()
})

it('从维修单进来的，点“‹ 维修单”回维修单', async () => {
  window.history.replaceState(null, '', `/?workspace=device&device_id=${ids.box}&device_view=orders`)
  await open()
  fireEvent.click(button('返回维修单')!)
  expect(window.location.search).toBe('?workspace=devices&device_view=orders')
})

it('按塘成员没有技术详情', async () => {
  const view = await open()
  expect(screen.getByText('技术详情')).toBeVisible()
  view.unmount()
  detail = boxDetail({ scope: 'PONDS', technical: null })
  await open(equipmentAccess())
  expect(screen.queryByText('技术详情')).toBeNull()
})

it('旧地址指着一只探头：展开那只，用过的参数从地址栏去掉', async () => {
  detail = twoBusDetail()
  window.history.replaceState(null, '', `/?workspace=device&device_id=${ids.box}&check=1&sensor_bus=rs485-2&sensor_address=1`)
  await open()
  expect(screen.getByRole('button', { name: /^土壤探头/ })).toHaveAttribute('aria-expanded', 'true')
  expect(screen.getByRole('button', { name: /^水质探头/ })).toHaveAttribute('aria-expanded', 'false')
  expect(window.location.search).toBe(`?workspace=device&device_id=${ids.box}`)
})

it('权限变了：提示重新读取，读过以后恢复', async () => {
  await open()
  act(() => { window.dispatchEvent(new Event('huahai-permissions-changed')) })
  fireEvent.click(button('重新读取')!)
  await waitFor(() => expect(button('重新读取')).toBeNull())
})

describe('相机卡片', () => {
  const cameraBox = (cameras: unknown[] = []) => ({ gateway_id: ids.box, name: '中间杆盒子', auth_status: 'ACTIVE', schedule: null, cameras, rounds_today: [] })
  const section = (cameras: unknown[] = []) => ({ unit: {}, can_edit: true, boxes: [{ gateway_id: ids.otherBox, name: '别的盒子', auth_status: 'ACTIVE', schedule: null, cameras: [], rounds_today: [] }, cameraBox(cameras)], views: [], sample_trees: [] })
  const field = (unit_id: string, name: string, status = 'ACTIVE') => ({ unit_id, name, unit_type: 'FIELD', status })
  const editor = () => deviceAccess(['gateway:create', 'sensor:create'], [...FARM_CODES, 'structure.unit.read', 'structure.unit.update'])
  const reader = () => deviceAccess(['gateway:create', 'sensor:create'], [...FARM_CODES, 'structure.unit.read'])
  const onField = () => boxDetail({ unit: { ...boxDetail().unit!, unit_type: 'FIELD', name: '一号地' } })
  const cameraReads = () => request.mock.calls.filter(([path, method = 'GET']) => method === 'GET' && String(path).endsWith('/cameras')).length
  const FARM_CODES = ['repairs.report', 'collection.read', 'collection.deploy', 'collection.transfer']
  /** routes：路径结尾 → 回答（写入在前面加“POST ”）；其余照旧。 */
  function answer(routes: Record<string, () => unknown>) {
    const before = request.getMockImplementation()!
    request.mockImplementation(async (path: string, method = 'GET', body?: unknown) => {
      const hit = Object.keys(routes).find(key => key.startsWith('POST ') ? method === 'POST' && path.endsWith(key.slice(5)) : key.startsWith('PUT ') ? method === 'PUT' && path.endsWith(key.slice(4)) : method === 'GET' && path.endsWith(key))
      return hit ? routes[hit]() : before(path, method, body)
    })
  }
  const card = () => screen.queryByRole('region', { name: '相机' })

  it('盒子在地块上：列出这台的相机、标出掉线；登记时盒子定成这台', async () => {
    detail = boxDetail({ unit: { ...boxDetail().unit!, unit_type: 'FIELD', name: '一号地' } })
    answer({ [`/units/${ids.unit}/cameras`]: () => section([
      { camera_id: 'c1', slot_no: 1, kind: 'BULLET', model: '示例枪机', lan_address: '192.168.50.101', status: 'ACTIVE', version: 1, last_photo_at: null, offline: false },
      { camera_id: 'c2', slot_no: 2, kind: 'PTZ', model: '示例球机', lan_address: '192.168.50.105', status: 'ACTIVE', version: 1, last_photo_at: null, offline: true },
    ]), [`POST /units/${ids.unit}/cameras`]: () => ({}), 'PUT /cameras/c1': () => ({}) })
    await open(editor())
    expect(await screen.findByText('1号 枪机')).toBeInTheDocument()
    const region = within(card()!)
    expect(region.getByText('192.168.50.101')).toBeInTheDocument()
    expect(within(region.getByText('2号 球机').parentElement!).getByText('掉线')).toBeInTheDocument()
    expect(request.mock.calls.some(([path]) => String(path).includes('/bases/'))).toBe(false)
    fireEvent.click(region.getByRole('button', { name: '登记相机' }))
    const dialog = within(await screen.findByRole('dialog', { name: '登记相机' }))
    const pickBox = dialog.getByRole('combobox', { name: '盒子' })
    expect(pickBox).toHaveValue(ids.box)
    expect(pickBox).toBeDisabled()
    expect(dialog.getByRole('combobox', { name: '相机编号' })).toHaveValue('3')
    const reads = () => request.mock.calls.filter(([path, method = 'GET']) => method === 'GET' && String(path).endsWith('/cameras')).length
    const first = reads()
    fireEvent.change(dialog.getByRole('textbox', { name: '型号' }), { target: { value: '示例枪机' } })
    fireEvent.change(dialog.getByRole('textbox', { name: '局域网地址' }), { target: { value: '192.168.50.103' } })
    fireEvent.click(dialog.getByRole('button', { name: '保存' }))
    await waitFor(() => expect(screen.queryByRole('dialog', { name: '登记相机' })).toBeNull())
    const post = request.mock.calls.find(([, method]) => method === 'POST')!
    expect(post[2]).toMatchObject({ gateway_id: ids.box, slot_no: 3, kind: 'BULLET', lan_address: '192.168.50.103' })
    await waitFor(() => expect(reads()).toBe(first + 1))

    fireEvent.click(region.getByRole('button', { name: '删除1号相机' }))
    fireEvent.click(within(await screen.findByRole('alertdialog', { name: '删除1号枪机？' })).getByRole('button', { name: '删除' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    const put = request.mock.calls.find(([, method]) => method === 'PUT')!
    expect(put[0]).toMatch(/\/cameras\/c1$/)
    expect(put[2]).toMatchObject({ expected_version: 1, status: 'REMOVED', lan_address: '192.168.50.101' })
  })

  it('盒子在塘上、基地有地块：用基地第一块在用地块取；没有相机时只有按钮和一句话；没权限不给按钮', async () => {
    answer({
      [`/bases/${ids.station}`]: () => ({ units: [field('f2', '2号地'), field('f0', '0号地', 'INACTIVE'), field('f1', '1号地'), { unit_id: ids.unit, name: '1 号塘', unit_type: 'POND', status: 'ACTIVE' }] }),
      '/units/f1/cameras': () => section(),
    })
    const view = await open(editor())
    expect(await screen.findByText('还没有登记相机')).toBeInTheDocument()
    expect(within(card()!).getByRole('button', { name: '登记相机' })).toBeInTheDocument()
    view.unmount()
    await open(reader())
    expect(await screen.findByText('还没有登记相机')).toBeInTheDocument()
    expect(within(card()!).queryByRole('button', { name: '登记相机' })).toBeNull()
  })

  it('只有塘的基地：没有相机卡片，也不取相机', async () => {
    answer({ [`/bases/${ids.station}`]: () => ({ units: [{ unit_id: ids.unit, name: '1 号塘', unit_type: 'POND', status: 'ACTIVE' }] }) })
    await open(editor())
    await waitFor(() => expect(request.mock.calls.some(([path]) => String(path).includes('/bases/'))).toBe(true))
    await act(async () => {})
    expect(card()).toBeNull()
    expect(request.mock.calls.some(([path]) => String(path).endsWith('/cameras'))).toBe(false)
  })

  it('没有地块读权限：不挂相机卡片，也不取相机', async () => {
    detail = onField()
    await open(ownerAccess())
    await act(async () => {})
    expect(card()).toBeNull()
    expect(cameraReads()).toBe(0)
  })

  it('读相机回 403：整张卡不显示，不当错误', async () => {
    detail = onField()
    answer({ [`/units/${ids.unit}/cameras`]: () => { throw failure('SCOPE_FORBIDDEN', 403) } })
    await open(editor())
    await waitFor(() => expect(cameraReads()).toBe(1))
    await waitFor(() => expect(card()).toBeNull())
    expect(screen.queryByText('相机没有读取成功')).toBeNull()
  })

  it('平台停了接入的盒子：相机照常列出，不给登记', async () => {
    detail = { ...onField(), box: boxInfo('ACCESS_STOPPED', { device_id: ids.box, gateway_id: ids.box }) }
    answer({ [`/units/${ids.unit}/cameras`]: () => section([{ camera_id: 'c1', slot_no: 1, kind: 'BULLET', model: null, lan_address: '192.168.50.101', status: 'ACTIVE', version: 1, last_photo_at: null, offline: false }]) })
    await open(editor())
    expect(await screen.findByText('1号 枪机')).toBeInTheDocument()
    expect(within(card()!).queryByRole('button', { name: '登记相机' })).toBeNull()
  })
})
